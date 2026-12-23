"""Local JSON storage for the Smart Download Queue."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

from .queue_models import (
    AUTO_MANAGER,
    HISTORY_LIMIT,
    MANAGER_NAMES,
    MANAGER_ORDER,
    MAX_QUEUE_ITEMS,
    NOTIFICATION_LIMIT,
    QueueError,
    QueueItem,
    ROUTING_PREFERENCES,
    QueueSettings,
    HistoryEntry,
    Notification,
    default_download_dir,
    sanitize_speed_limit_kib,
)

log = logging.getLogger(__name__)


def queue_data_dir() -> Path:
    """Return the folder for queue state, settings, history and notifications."""
    override = os.environ.get("VIKINGFILE_RESOLVER_QUEUE_DIR")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "Universal Download Link Resolver" / "queue"
    return Path.home() / ".vikingfile-download-resolver" / "queue"


def _choice_int(value: object, options: tuple[int, ...], default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    if number in options:
        return number
    return default


def _choice_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    return default


def _sanitize_settings(raw: object) -> QueueSettings:
    data = raw if isinstance(raw, dict) else {}
    defaults = QueueSettings()
    download_dir = data.get("download_dir")
    if not isinstance(download_dir, str) or not download_dir.strip():
        download_dir = default_download_dir()
    else:
        download_dir = download_dir.strip()

    mode = str(data.get("mode") or defaults.mode).strip().lower()
    if mode not in {"parallel", "sequential"}:
        mode = defaults.mode

    manager = str(data.get("default_manager") or defaults.default_manager).strip().lower()
    allowed_managers = set(MANAGER_NAMES) | {AUTO_MANAGER}
    if manager not in allowed_managers:
        manager = defaults.default_manager

    routing_preference = (
        str(data.get("routing_preference") or defaults.routing_preference).strip().lower()
    )
    if routing_preference not in ROUTING_PREFERENCES:
        routing_preference = defaults.routing_preference

    retry_interval = data.get("retry_interval_seconds", defaults.retry_interval_seconds)
    if isinstance(retry_interval, bool) or not isinstance(retry_interval, (int, float)):
        retry_interval = defaults.retry_interval_seconds
    retry_interval = max(0.05, min(300.0, float(retry_interval)))

    theme = str(data.get("theme") or defaults.theme).strip().lower()
    if theme not in {"light", "dark"}:
        theme = "light"

    global_speed_limit = sanitize_speed_limit_kib(data.get("global_speed_limit_kib"))
    raw_manager_limits = data.get("manager_speed_limits_kib")
    manager_speed_limits: dict[str, int] = {}
    if isinstance(raw_manager_limits, dict):
        for manager_id in MANAGER_ORDER:
            limit = sanitize_speed_limit_kib(raw_manager_limits.get(manager_id))
            if limit > 0:
                manager_speed_limits[manager_id] = limit

    return QueueSettings(
        download_dir=download_dir,
        max_simultaneous=_choice_int(
            data.get("max_simultaneous"), (1, 2, 3, 4, 5, 6, 8), defaults.max_simultaneous
        ),
        connections_per_download=_choice_int(
            data.get("connections_per_download"),
            (1, 2, 4, 8, 16),
            defaults.connections_per_download,
        ),
        mode=mode,
        max_per_host=_choice_int(data.get("max_per_host"), (1, 2, 3), defaults.max_per_host),
        auto_retry=_choice_bool(data.get("auto_retry"), defaults.auto_retry),
        retry_limit=_choice_int(data.get("retry_limit"), (0, 1, 2, 3, 5), defaults.retry_limit),
        retry_interval_seconds=round(retry_interval, 3),
        organize_by_provider=_choice_bool(
            data.get("organize_by_provider"), defaults.organize_by_provider
        ),
        delete_temp_on_cancel=_choice_bool(
            data.get("delete_temp_on_cancel"), defaults.delete_temp_on_cancel
        ),
        default_manager=manager,
        routing_preference=routing_preference,
        global_speed_limit_kib=global_speed_limit,
        manager_speed_limits_kib=manager_speed_limits,
        notify_started=_choice_bool(data.get("notify_started"), True),
        notify_completed=_choice_bool(data.get("notify_completed"), True),
        notify_failed=_choice_bool(data.get("notify_failed"), True),
        notify_interrupted=_choice_bool(data.get("notify_interrupted"), True),
        notify_resumed=_choice_bool(data.get("notify_resumed"), True),
        notify_queue_completed=_choice_bool(data.get("notify_queue_completed"), True),
        theme=theme,
    )


class QueueStore:
    """Atomic local storage for the queue."""

    def __init__(self, root: str | os.PathLike[str] | None = None):
        self.root = Path(root) if root is not None else queue_data_dir()
        self.state_path = self.root / "state.json"
        self.settings_path = self.root / "settings.json"
        self.history_path = self.root / "history.json"
        self.notifications_path = self.root / "notifications.json"

    def _atomic_write(self, target: Path, payload: object) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            text = json.dumps(payload, ensure_ascii=False, indent=1)
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{target.name}.", suffix=".tmp", dir=str(self.root)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(text)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_name, target)
            except Exception:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise QueueError(
                f"The queue file could not be saved: {target.name}.",
                code="store_error",
            ) from exc

    def _read_json(self, path: Path, *, label: str) -> object | None:
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError:
            log.warning("Queue %s could not be read.", label)
            return None
        try:
            return json.loads(text)
        except (ValueError, TypeError):
            log.warning("Queue %s file is not valid JSON; ignoring it.", label)
            return None

    # ------------------------------------------------------------- settings
    def load_settings(self) -> QueueSettings:
        data = self._read_json(self.settings_path, label="settings")
        return _sanitize_settings(data)

    def save_settings(self, settings: QueueSettings | dict[str, object]) -> QueueSettings:
        if isinstance(settings, QueueSettings):
            raw: dict[str, object] = settings.__dict__.copy()
        elif isinstance(settings, dict):
            raw = settings
        else:
            raw = {}
        sanitized = _sanitize_settings(raw)
        payload = sanitized.__dict__.copy()
        self._atomic_write(self.settings_path, payload)
        return sanitized

    # ---------------------------------------------------------------- items
    def load_state(self) -> list[QueueItem]:
        data = self._read_json(self.state_path, label="state")
        raw_items: object
        if isinstance(data, dict):
            raw_items = data.get("items", [])
        else:
            raw_items = data if isinstance(data, list) else []
        if not isinstance(raw_items, list):
            return []
        items: list[QueueItem] = []
        seen: set[str] = set()
        for raw in raw_items[:MAX_QUEUE_ITEMS]:
            if not isinstance(raw, dict):
                continue
            try:
                item = QueueItem.from_dict(raw)
            except Exception:
                continue
            if item.id in seen:
                continue
            seen.add(item.id)
            items.append(item)
        return items

    def save_state(self, items: list[QueueItem]) -> None:
        payload = {
            "version": 1,
            "items": [item.to_dict() for item in items[:MAX_QUEUE_ITEMS]],
        }
        self._atomic_write(self.state_path, payload)

    # -------------------------------------------------------------- history
    def load_history(self) -> list[HistoryEntry]:
        data = self._read_json(self.history_path, label="history")
        raw_entries: object
        if isinstance(data, dict):
            raw_entries = data.get("entries", [])
        elif isinstance(data, list):
            raw_entries = data
        else:
            raw_entries = []
        if not isinstance(raw_entries, list):
            return []
        entries: list[HistoryEntry] = []
        for raw in raw_entries[:HISTORY_LIMIT]:
            if not isinstance(raw, dict):
                continue
            entry = HistoryEntry.from_dict(raw)
            if entry is not None:
                entries.append(entry)
        return entries

    def save_history(self, entries: list[HistoryEntry]) -> None:
        payload = {
            "version": 1,
            "entries": [entry.to_dict() for entry in entries[:HISTORY_LIMIT]],
        }
        self._atomic_write(self.history_path, payload)

    # -------------------------------------------------------- notifications
    def load_notifications(self) -> list[Notification]:
        data = self._read_json(self.notifications_path, label="notifications")
        raw_entries: object
        if isinstance(data, dict):
            raw_entries = data.get("notifications", [])
        elif isinstance(data, list):
            raw_entries = data
        else:
            raw_entries = []
        if not isinstance(raw_entries, list):
            return []
        notifications: list[Notification] = []
        for raw in raw_entries[:NOTIFICATION_LIMIT]:
            if not isinstance(raw, dict):
                continue
            notification = Notification.from_dict(raw)
            if notification is not None:
                notifications.append(notification)
        return notifications

    def save_notifications(self, notifications: list[Notification]) -> None:
        payload = {
            "version": 1,
            "notifications": [
                notification.to_dict() for notification in notifications[:NOTIFICATION_LIMIT]
            ],
        }
        self._atomic_write(self.notifications_path, payload)
