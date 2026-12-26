"""Queue engine: scheduling, live status, recovery, persistence and notifications.

The engine owns all queue state. Worker threads never call Tk; the UI reads
copies through ``snapshot()`` on the Tk main loop. Every manager launch uses the
documented interfaces in ``queue_drivers.py`` and a child environment with
provider tokens removed.
"""

from __future__ import annotations

import logging
import os
import queue
import re
import threading
import time
import uuid
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Sequence
from urllib.parse import urlparse

from .child_env import clean_child_environment
from .download_managers import ManagerError, get_manager, get_manager_info
from .download_managers.base import measure_downloaded_bytes, sanitize_error_text, validate_download_url
from .duplicates import (
    DuplicateFinding,
    DuplicateReport,
    find_duplicates,
    hash_file_sha256,
    url_fingerprint,
)
from .host_health import HostHealthReport, HostHealthStore
from .models import ResolveResult, ResolveState, ResolverError
from .queue_drivers import create_queue_driver
from .queue_models import (
    AUTO_MANAGER,
    HISTORY_LIMIT,
    MANAGER_NAMES,
    MANAGER_ORDER,
    MAX_QUEUE_ITEMS,
    NOTIFICATION_KINDS,
    NOTIFICATION_LIMIT,
    PRIORITY_ORDER,
    PRIORITY_RANK,
    QueueError,
    QueueItem,
    QueueSettings,
    QueueView,
    HistoryEntry,
    Notification,
    cleanup_partial_files,
    format_size,
    format_speed_limit_kib,
    sanitize_provider_folder,
    sanitize_speed_limit_kib,
    safe_filename,
    unique_output_path,
    validate_download_directory,
)
from .queue_store import QueueStore, _sanitize_settings
from .resolver import Resolver, host_from_url, redact_url
from .routing import recommend_manager

log = logging.getLogger(__name__)


# --------------------------------------------------------------- error helpers
_MANAGER_CODES = {
    "manager_unavailable",
    "bad_directory",
    "bad_filename",
    "invalid_url",
    "launch_failed",
    "already_started",
    "motrix_node_missing",
    "motrix_cli_missing",
    "motrix_cli_unresolved",
    "motrix_missing",
    "motrix_usage",
    "motrix_auth",
    "motrix_task_id_missing",
    "motrix_bad_list",
    "crawljob_write_failed",
    "header_error",
    "bad_connections",
    "duplicate_filename",
}
_TEMPORARY_WORDS = (
    "timed out",
    "timeout",
    "connection reset",
    "connection refused",
    "connection aborted",
    "broken pipe",
    "remote end closed",
    "network",
    "temporarily",
    "temporary failure",
    "try again",
    "unreachable",
    "server overloaded",
    "no route to host",
    "name resolution",
)
_RATE_WORDS = ("429", "too many requests", "rate limit", "rate-limit", "slow down")
_EXPIRED_WORDS = (
    "expired",
    "expire",
    "forbidden",
    "unauthorized",
    "gone",
    "resource not found",
    "not found",
    "no such file",
    "link is invalid",
    "download link is invalid",
    "signed url",
)
_DISK_WORDS = (
    "disk full",
    "no space",
    "not enough disk",
    "not writable",
    "permission denied",
    "access is denied",
    "read-only",
    "read only file system",
)
_INTEGRITY_WORDS = ("checksum", "hash mismatch", "wrong size", "size mismatch", "incorrect size")
_AUTH_WORDS = ("authentication", "login", "sign in", "password", "cookie")


def classify_error(message: str, *, code: str = "", details: str = "") -> tuple[str, bool, bool]:
    """Classify a failure as (kind, temporary, manual_action_required).

    Kinds: ``manager``, ``expired``, ``temporary``, ``rate_limit``, ``disk``,
    ``integrity``, ``auth`` and ``permanent``.
    """
    text = f"{message or ''} {details or ''}".strip()
    lower = text.lower()
    code_l = (code or "").strip().lower()

    if code_l in _MANAGER_CODES:
        return "manager", False, True
    if code_l in {"needs_action", "resolve_action", "auth", "permission"}:
        return ("auth" if code_l == "auth" else "permanent"), False, True
    if code_l in {"network", "timeout", "temporary", "http_5xx", "rate_limited", "rate_limit"}:
        if code_l in {"rate_limited", "rate_limit"}:
            return "rate_limit", True, False
        return "temporary", True, False
    if code_l in {"expired", "http_404", "http_410"}:
        return "expired", False, False
    if code_l in {"checksum", "integrity"}:
        return "integrity", False, True

    exit_code: int | None = None
    match = re.search(r"exited with code\s+(\d+)", lower)
    if match:
        try:
            exit_code = int(match.group(1))
        except ValueError:
            exit_code = None
    if exit_code is not None:
        if exit_code in {2, 6, 7, 29}:
            return "temporary", True, False
        if exit_code in {3, 22, 24, 28}:
            return "expired", False, False
        if exit_code in {9, 17}:
            return "disk", False, True
        if exit_code in {8, 11, 12, 13, 14, 15, 16, 18, 19, 20, 21, 23, 25, 26, 27, 31, 32}:
            return "permanent", False, True

    if any(word in lower for word in _DISK_WORDS):
        return "disk", False, True
    if any(word in lower for word in _INTEGRITY_WORDS):
        return "integrity", False, True
    if any(word in lower for word in _RATE_WORDS):
        return "rate_limit", True, False
    if any(word in lower for word in _EXPIRED_WORDS) or re.search(r"\b(401|403|404|410)\b", lower):
        return "expired", False, False
    if any(word in lower for word in _TEMPORARY_WORDS) or re.search(r"\b(408|425|500|502|503|504)\b", lower):
        return "temporary", True, False
    if any(word in lower for word in _AUTH_WORDS):
        return "auth", False, True
    return "permanent", False, True


def _friendly_kind(kind: str) -> str:
    return {
        "manager": "download manager",
        "expired": "expired download link",
        "temporary": "temporary error",
        "rate_limit": "rate limit",
        "disk": "folder or disk problem",
        "integrity": "file check",
        "auth": "sign-in required",
        "permanent": "error",
        "needs_action": "action needed",
        "cancelled": "cancelled",
    }.get(kind, "error")


def _clean_queue_urls(urls: str | Sequence[str]) -> list[str]:
    if isinstance(urls, str):
        lines = urls.splitlines()
    elif isinstance(urls, (list, tuple)):
        lines = [str(value) for value in urls]
    elif urls is None:
        lines = []
    else:
        lines = [str(urls)]
    cleaned: list[str] = []
    for line in lines:
        for part in str(line).split():
            text = part.strip()
            if text:
                cleaned.append(text)
    if not cleaned:
        raise QueueError("Paste at least one link first.", code="empty_links")
    checked: list[str] = []
    for raw in cleaned:
        try:
            checked.append(validate_download_url(raw))
        except ManagerError as exc:
            raise QueueError(
                f"One link is not valid: {exc.message}",
                hint="Use an http:// or https:// link without a username or password.",
                code="invalid_url",
            ) from exc
    return checked


@dataclass
class AddLinksResult:
    """What happened when a group of links was offered to the queue."""

    added: list[QueueItem]
    skipped: list[DuplicateFinding]
    flagged: list[DuplicateFinding]

    @property
    def skipped_count(self) -> int:
        return len(self.skipped)

    @property
    def flagged_count(self) -> int:
        return len(self.flagged)


@dataclass
class _ActiveTransfer:
    driver: object
    manager_id: str
    started_at: float
    last_time: float
    last_bytes: int = 0
    samples: deque = field(default_factory=lambda: deque(maxlen=30))
    full_since: float | None = None
    last_change: float = 0.0
    last_raw: int = 0
    last_bytes_update: float = 0.0
    last_file_sig: tuple[int, int] | None = None
    preallocated: bool = False


class DownloadQueue:
    """Thread-safe Smart Download Queue engine."""

    def __init__(
        self,
        store: QueueStore | None = None,
        *,
        resolver_factory: Callable[[], object] | None = None,
        driver_factory: Callable[..., object] | None = None,
        manager_info_factory: Callable[[str], object] | None = None,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
        manual_paths: Mapping[str, str] | None = None,
        poll_interval: float = 0.15,
        stable_seconds: float = 0.65,
        full_grace_seconds: float = 2.5,
        preallocated_stable_seconds: float = 2.5,
        stall_timeout: float = 300.0,
        benchmark_history_provider: Callable[[], Sequence[object]] | None = None,
        autostart: bool = True,
    ):
        self.store = store or QueueStore()
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._resolver_thread: threading.Thread | None = None
        self._resolver_results: "queue.Queue[tuple[str, bool, object, object]]" = queue.Queue()
        self._resolving_ids: set[str] = set()
        self._starting_ids: set[str] = set()
        self._active: dict[str, _ActiveTransfer] = {}
        self._paused_drivers: dict[str, object] = {}
        self._shutdown_done = False
        self._closed = False

        self._resolver_factory = resolver_factory or (lambda: Resolver())
        self._driver_factory = driver_factory or create_queue_driver
        self._manager_info_factory = manager_info_factory
        self._benchmark_history_provider = benchmark_history_provider
        self.env = dict(os.environ if env is None else env)
        self.use_registry = bool(use_registry)
        self.manual_paths: dict[str, str] = {
            str(key).lower(): str(value)
            for key, value in dict(manual_paths or {}).items()
            if value
        }
        self.poll_interval = max(0.01, float(poll_interval))
        self.stable_seconds = max(0.01, float(stable_seconds))
        self.full_grace_seconds = max(0.05, float(full_grace_seconds))
        self.preallocated_stable_seconds = max(self.stable_seconds, float(preallocated_stable_seconds))
        self.stall_timeout = max(0.5, float(stall_timeout))

        self.settings: QueueSettings = self.store.load_settings()
        self.items: list[QueueItem] = self.store.load_state()
        self.history: list[HistoryEntry] = self.store.load_history()
        self.notifications: list[Notification] = self.store.load_notifications()
        self.health = HostHealthStore(self.store.root)
        self._queue_complete_armed = False

        interrupted: list[str] = []
        with self._lock:
            for item in self.items:
                item.pause_requested = False
                item.cancel_requested = False
                item.remove_requested = False
                item.speed_mib_s = 0.0
                item.eta_seconds = None
                if item.status == "Resolving":
                    item.status = "Waiting"
                    item.needs_resolve = True
                    self._append_note(item, "Interrupted while resolving. The link will be resolved again.")
                    interrupted.append(item.name)
                elif item.status == "Downloading":
                    item.status = "Paused"
                    item.status_detail = "Interrupted when the app closed."
                    self._append_note(
                        item,
                        "Interrupted when the app closed. Partial files are kept; select Resume to continue.",
                    )
                    item.pause_requested = False
                    interrupted.append(item.name)
                elif item.status == "Waiting":
                    self._queue_complete_armed = True
                elif item.status == "Paused":
                    self._queue_complete_armed = True
            if interrupted:
                self._notify_locked(
                    "interrupted",
                    "Download interrupted",
                    f"{len(interrupted)} download(s) were interrupted when the app closed and are paused or waiting.",
                    "",
                )
                self._save_state_locked()
        if autostart:
            self.start()

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._closed = False
            self._stop.clear()
            self._shutdown_done = False
            self._thread = threading.Thread(
                target=self._run,
                daemon=True,
                name="ulr-download-queue",
            )
            self._thread.start()
        self._wake.set()

    def shutdown(self, timeout: float = 10.0) -> None:
        """Stop the worker, preserve partial files and save queue state."""
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
            if thread.is_alive():
                log.warning("Queue worker did not stop within %.1f seconds.", timeout)
        resolver = self._resolver_thread
        if resolver is not None and resolver.is_alive():
            resolver.join(timeout=0.8)
        with self._lock:
            if not self._shutdown_done:
                self._shutdown_cleanup_locked()
            self._closed = True
            self._save_state_locked()
        self._thread = None

    @property
    def closed(self) -> bool:
        return self._closed

    def wake(self) -> None:
        self._wake.set()

    # ------------------------------------------------------------- snapshots
    def host_health_report(self) -> HostHealthReport:
        """Return passive host health totals recorded from queue resolutions."""
        return self.health.report()

    def clear_host_health(self) -> None:
        self.health.clear()

    def snapshot(self) -> QueueView:
        with self._lock:
            items = [item.clone() for item in self.items]
            settings = QueueSettings(**self.settings.__dict__)
            settings.manager_speed_limits_kib = dict(self.settings.manager_speed_limits_kib)
            history = list(self.history)
            notifications = list(self.notifications)
        counts = Counter(item.status for item in items)
        active = [item for item in items if item.status == "Downloading"]
        overall_speed = sum(max(0.0, item.speed_mib_s) for item in active)

        known_weight = 0
        known_progress = 0.0
        unknown_count = 0
        unknown_progress = 0.0
        for item in items:
            if item.size_bytes and item.size_bytes > 0:
                known_weight += item.size_bytes
                if item.status == "Completed":
                    known_progress += item.size_bytes
                elif item.status != "Failed":
                    # A failed item never counts toward overall completion.
                    known_progress += min(max(0, item.downloaded_bytes), item.size_bytes)
            else:
                unknown_count += 1
                if item.status == "Completed":
                    unknown_progress += 1.0
                elif item.status == "Downloading":
                    unknown_progress += 0.5
        if known_weight > 0:
            unit = known_weight / max(1, len(items) - unknown_count) if unknown_count else 0.0
            total_weight = known_weight + unknown_count * max(1.0, unit)
            total_progress = known_progress + unknown_count * max(1.0, unit) * unknown_progress / max(1, unknown_count)
            overall = (total_progress / total_weight * 100.0) if total_weight > 0 else 0.0
        elif unknown_count:
            overall = unknown_progress / unknown_count * 100.0
        else:
            overall = 0.0

        remaining = 0
        unknown_remaining = False
        for item in items:
            if item.status in {"Completed", "Failed", "Cancelled"}:
                continue
            if item.size_bytes and item.size_bytes > 0:
                remaining += max(0, item.size_bytes - item.downloaded_bytes)
            else:
                unknown_remaining = True
        eta: float | None = None
        if overall_speed > 0 and remaining > 0 and not unknown_remaining:
            eta = remaining / (overall_speed * 1024 * 1024)
        elif overall_speed > 0 and remaining == 0 and active and all(item.size_bytes for item in active):
            eta = 0.0

        return QueueView(
            items=items,
            settings=settings,
            history=history,
            notifications=notifications,
            active_count=len(active),
            waiting_count=counts.get("Waiting", 0),
            paused_count=counts.get("Paused", 0),
            completed_count=counts.get("Completed", 0),
            failed_count=counts.get("Failed", 0),
            cancelled_count=counts.get("Cancelled", 0),
            resolving_count=counts.get("Resolving", 0),
            overall_progress=max(0.0, min(100.0, overall)),
            overall_speed_mib_s=overall_speed,
            overall_eta_seconds=eta,
        )

    def get_item(self, item_id: str) -> QueueItem | None:
        with self._lock:
            _, item = self._find_locked(item_id)
            return item.clone() if item is not None else None

    def wait_until(self, predicate: Callable[[QueueView], bool], timeout: float = 10.0) -> QueueView:
        deadline = time.monotonic() + timeout
        view = self.snapshot()
        while not predicate(view) and time.monotonic() < deadline:
            time.sleep(0.02)
            view = self.snapshot()
        return view

    # -------------------------------------------------------------- settings
    def update_settings(self, changes: Mapping[str, object] | QueueSettings) -> QueueSettings:
        with self._lock:
            if isinstance(changes, QueueSettings):
                raw = changes.__dict__.copy()
                raw["manager_speed_limits_kib"] = dict(changes.manager_speed_limits_kib)
                validate_dir = True
            else:
                raw = self.settings.__dict__.copy()
                change_map = dict(changes or {})
                raw.update(change_map)
                validate_dir = "download_dir" in change_map
            if validate_dir:
                raw["download_dir"] = str(validate_download_directory(raw.get("download_dir", "")))
            sanitized = self.store.save_settings(_sanitize_settings(raw).__dict__)
            self.settings = sanitized
        self._wake.set()
        return sanitized

    def set_manual_paths(self, paths: Mapping[str, str] | None) -> None:
        with self._lock:
            self.manual_paths = {
                str(key).lower(): str(value)
                for key, value in dict(paths or {}).items()
                if value
            }
        self._wake.set()

    def available_managers(self) -> list[object]:
        from .download_managers import list_manager_info

        try:
            return list_manager_info(
                manual_paths=self.manual_paths,
                env=self.env,
                use_registry=self.use_registry,
            )
        except Exception:
            log.exception("Queue manager detection failed")
            return []

    def _routing_manager_infos(self) -> list[object]:
        if self._manager_info_factory is None:
            return self.available_managers()
        infos: list[object] = []
        for manager_id in MANAGER_ORDER:
            try:
                infos.append(self._manager_info(manager_id))
            except Exception:
                log.debug("Routing manager info failed for %s", manager_id, exc_info=True)
        return infos

    def _benchmark_sessions(self) -> list[object]:
        if self._benchmark_history_provider is not None:
            try:
                return list(self._benchmark_history_provider())
            except Exception:
                log.debug("Routing benchmark history provider failed", exc_info=True)
                return []
        try:
            from .benchmark_store import BenchmarkStore

            return list(BenchmarkStore().load_history())
        except Exception:
            log.debug("Routing benchmark history could not be read", exc_info=True)
            return []

    @staticmethod
    def _routing_provider(url: str) -> str:
        try:
            from .providers import detect_provider

            provider = detect_provider(url)
            if provider is not None:
                return str(getattr(provider, "name", "") or "")
        except Exception:
            log.debug("Local provider detection failed for routing", exc_info=True)
        return ""

    def recommend_manager(
        self,
        *,
        provider: str = "",
        host: str = "",
        manager_infos: Sequence[object] | None = None,
    ):
        """Return an automatic routing recommendation from current local data."""
        infos = list(manager_infos) if manager_infos is not None else self._routing_manager_infos()
        sessions = self._benchmark_sessions()
        with self._lock:
            return recommend_manager(
                provider=provider,
                host=host,
                manager_infos=infos,  # type: ignore[arg-type]
                queue_items=list(self.items),
                history=list(self.history),
                sessions=sessions,  # type: ignore[arg-type]
                preference=self.settings.routing_preference,
            )

    def _choose_manager_locked(
        self,
        *,
        provider: str = "",
        host: str = "",
        manager_infos: Sequence[object] | None = None,
        sessions: Sequence[object] | None = None,
    ) -> tuple[str, str]:
        """Return (manager_id, note) for an automatic choice. Caller holds the lock."""
        recommendation = recommend_manager(
            provider=provider,
            host=host,
            manager_infos=(
                manager_infos if manager_infos is not None else self._routing_manager_infos()
            ),  # type: ignore[arg-type]
            queue_items=self.items,
            history=self.history,
            sessions=(
                sessions if sessions is not None else self._benchmark_sessions()
            ),  # type: ignore[arg-type]
            preference=self.settings.routing_preference,
        )
        if recommendation.manager_id:
            return (
                recommendation.manager_id,
                f"Auto routing selected {recommendation.manager_name}. {recommendation.reason}.",
            )
        return (
            "aria2",
            "Auto routing found no ready download manager. Queued for aria2c; "
            "set a program path or select a manager.",
        )

    # ---------------------------------------------------------------- adding
    def check_duplicates(self, urls: str | list[str] | tuple[str, ...]) -> DuplicateReport:
        """Check links against duplicates, the queue and completed history."""
        checked = _clean_queue_urls(urls)
        with self._lock:
            return find_duplicates(
                checked,
                queue_items=list(self.items),
                history=list(self.history),
            )

    def add_links_with_report(
        self,
        urls: str | list[str] | tuple[str, ...],
        *,
        manager_id: str | None = None,
        priority: str = "Normal",
    ) -> AddLinksResult:
        """Add links and report skipped duplicates and previous-file warnings."""
        checked = _clean_queue_urls(urls)
        return self._add_validated_links(
            [(url, manager_id, priority) for url in checked]
        )

    def add_collection_links(
        self, entries: Sequence[tuple[str, str, str]]
    ) -> AddLinksResult:
        """Restore collection entries (url, manager_id, priority) in one batched add."""
        validated: list[tuple[str, str, str]] = []
        for raw_url, raw_manager, raw_priority in entries:
            try:
                checked = validate_download_url(str(raw_url or ""))
            except ManagerError as exc:
                raise QueueError(
                    f"One link is not valid: {exc.message}",
                    hint="Use an http:// or https:// link without a username or password.",
                    code="invalid_url",
                ) from exc
            validated.append((checked, str(raw_manager or ""), str(raw_priority or "")))
        return self._add_validated_links(validated)

    def _add_validated_links(
        self, entries: Sequence[tuple[str, object, object]]
    ) -> AddLinksResult:
        urls = [url for url, _manager, _priority in entries]
        added: list[QueueItem] = []
        with self._lock:
            report = find_duplicates(
                urls,
                queue_items=list(self.items),
                history=list(self.history),
            )
            skip_lines = {finding.line for finding in report.findings if finding.skip}
            flagged_by_line = {
                finding.line: finding for finding in report.findings if not finding.skip
            }
            skipped = list(report.skipped)
            flagged = list(report.flagged)
            new_entries = [
                (index, url, raw_manager, raw_priority)
                for index, (url, raw_manager, raw_priority) in enumerate(entries, start=1)
                if index not in skip_lines
            ]
            if new_entries:
                room = MAX_QUEUE_ITEMS - len(self.items)
                if room <= 0:
                    raise QueueError(
                        f"The queue is full ({MAX_QUEUE_ITEMS} downloads). Remove some downloads first.",
                        code="queue_full",
                    )
                limited = new_entries[:room]
                needs_auto = False
                for _index, _url, raw_manager, _raw_priority in limited:
                    candidate = (
                        str(raw_manager)
                        if raw_manager is not None
                        else (self.settings.default_manager or AUTO_MANAGER)
                    ).strip().lower()
                    if candidate not in MANAGER_NAMES and candidate != AUTO_MANAGER:
                        candidate = self.settings.default_manager
                    if candidate == AUTO_MANAGER:
                        needs_auto = True
                        break
                routing_infos = self._routing_manager_infos() if needs_auto else []
                routing_sessions = self._benchmark_sessions() if needs_auto else []
                for _index, url, raw_manager, raw_priority in limited:
                    manager = (
                        str(raw_manager)
                        if raw_manager is not None
                        else (self.settings.default_manager or AUTO_MANAGER)
                    ).strip().lower()
                    if manager not in MANAGER_NAMES and manager != AUTO_MANAGER:
                        manager = self.settings.default_manager
                    auto = manager == AUTO_MANAGER
                    chosen_priority = raw_priority if raw_priority in PRIORITY_ORDER else "Normal"
                    host = urlparse(url).netloc
                    label = Path(urlparse(url).path).name or host or "Download"
                    selected_manager = manager
                    auto_note = ""
                    if auto:
                        selected_manager, auto_note = self._choose_manager_locked(
                            provider=self._routing_provider(url),
                            host=host,
                            manager_infos=routing_infos,
                            sessions=routing_sessions,
                        )
                    item = QueueItem(
                        id=uuid.uuid4().hex[:12],
                        name=safe_filename(label, "Download") if label else "Download",
                        filename="Resolving...",
                        original_url=url,
                        provider="Resolving",
                        host=host,
                        manager_id=selected_manager,
                        priority=chosen_priority,
                        status="Waiting",
                        needs_resolve=True,
                        source_filename="",
                    )
                    finding = flagged_by_line.get(_index)
                    if finding is not None:
                        self._append_note(item, "Duplicate check: " + finding.message)
                    if auto_note:
                        self._append_note(item, auto_note)
                    self.items.append(item)
                    added.append(item.clone())
                if added:
                    self._queue_complete_armed = True
                    self._save_state_locked()
        if added:
            self._wake.set()
        return AddLinksResult(added=added, skipped=skipped, flagged=flagged)

    def add_links(
        self,
        urls: str | list[str] | tuple[str, ...],
        *,
        manager_id: str | None = None,
        priority: str = "Normal",
    ) -> list[QueueItem]:
        return self.add_links_with_report(
            urls, manager_id=manager_id, priority=priority
        ).added

    def add_resolved(
        self,
        result: ResolveResult,
        *,
        manager_id: str | None = None,
        priority: str = "Normal",
    ) -> QueueItem:
        if result is None or result.state is not ResolveState.READY or not result.final_url:
            raise QueueError(
                "Only a ready direct file link can be added to the queue.",
                hint="Resolve a link first, or paste links in the Queue tab.",
                code="not_ready",
            )
        try:
            resolved_url = validate_download_url(result.final_url)
        except ManagerError as exc:
            raise QueueError(exc.message, code=exc.code) from exc
        final_path = Path(urlparse(resolved_url).path).name
        source_name = safe_filename(result.filename or final_path or "download.bin")
        original_url = result.input_url or resolved_url
        with self._lock:
            candidates = [original_url]
            if url_fingerprint(resolved_url) != url_fingerprint(original_url):
                candidates.append(resolved_url)
            duplicate_report = find_duplicates(
                candidates, queue_items=list(self.items), history=list(self.history)
            )
            blocking = [finding for finding in duplicate_report.findings if finding.skip]
            if blocking:
                finding = blocking[0]
                raise QueueError(
                    finding.message,
                    hint="This link is already in the queue or was downloaded before. Use Download Tools to review duplicates.",
                    code="duplicate",
                )
            if len(self.items) >= MAX_QUEUE_ITEMS:
                raise QueueError(
                    f"The queue is full ({MAX_QUEUE_ITEMS} downloads). Remove some downloads first.",
                    code="queue_full",
                )
            manager = (manager_id or self.settings.default_manager or AUTO_MANAGER).strip().lower()
            if manager not in MANAGER_NAMES and manager != AUTO_MANAGER:
                manager = self.settings.default_manager
            auto = manager == AUTO_MANAGER
            chosen_priority = priority if priority in PRIORITY_ORDER else "Normal"
            host = result.host or urlparse(resolved_url).netloc
            selected_manager = manager
            auto_note = ""
            if auto:
                selected_manager, auto_note = self._choose_manager_locked(
                    provider=result.provider_name or "", host=host
                )
            item = QueueItem(
                id=uuid.uuid4().hex[:12],
                name=Path(source_name).stem or source_name,
                filename=source_name,
                source_filename=source_name,
                original_url=original_url,
                resolved_url=resolved_url,
                provider=result.provider_name or host or "Other sites",
                host=host,
                manager_id=selected_manager,
                size_bytes=result.size_bytes if result.size_bytes and result.size_bytes > 0 else None,
                priority=chosen_priority,
                status="Waiting",
                needs_resolve=False,
            )
            for finding in duplicate_report.findings:
                if not finding.skip:
                    self._append_note(item, "Duplicate check: " + finding.message)
            if auto_note:
                self._append_note(item, auto_note)
            self.items.append(item)
            self._queue_complete_armed = True
            self._save_state_locked()
            cloned = item.clone()
        self._wake.set()
        return cloned

    # ------------------------------------------------------- queue management
    def pause_item(self, item_id: str) -> str | None:
        with self._lock:
            _, item = self._find_locked(item_id)
            if item is None:
                return "The download is no longer in the queue."
            if item.status == "Paused":
                return None
            if item.status in {"Waiting", "Resolving"}:
                item.status = "Paused"
                item.speed_mib_s = 0.0
                item.eta_seconds = None
                item.pause_requested = False
                item.status_detail = "Paused by user."
                self._append_note(item, "Paused by user.")
                self._save_state_locked()
                self._wake.set()
                return None
            if item.status == "Downloading":
                active = self._active.get(item_id)
                driver = active.driver if active is not None else None
                if driver is None or not getattr(driver, "supports_pause", False):
                    name = MANAGER_NAMES.get(item.manager_id, item.manager_id)
                    message = f"{name} does not support pause. The download is left running."
                    self._append_note(item, message)
                    self._save_state_locked()
                    return message
                item.pause_requested = True
                self._wake.set()
                return None
            return "Only waiting or downloading downloads can be paused."

    def resume_item(self, item_id: str) -> str | None:
        with self._lock:
            _, item = self._find_locked(item_id)
            if item is None:
                return "The download is no longer in the queue."
            if item.status != "Paused":
                return "Only paused downloads can be resumed."
            item.status = "Waiting"
            item.pause_requested = False
            item.cancel_requested = False
            item.next_attempt_at = 0.0
            item.status_detail = "Queued to resume."
            if item.error_kind == "cancelled":
                item.error = ""
                item.error_kind = ""
            self._append_note(item, "Resumed by user.")
            self._queue_complete_armed = True
            self._notify_locked(
                "resumed",
                "Download resumed",
                f"{item.name} was resumed.",
                item.id,
            )
            self._save_state_locked()
        self._wake.set()
        return None

    def pause_all(self) -> str | None:
        unsupported = 0
        with self._lock:
            for item in self.items:
                if item.status in {"Waiting", "Resolving"}:
                    item.status = "Paused"
                    item.speed_mib_s = 0.0
                    item.eta_seconds = None
                    item.status_detail = "Paused by user."
                    self._append_note(item, "Paused by user.")
                elif item.status == "Downloading":
                    active = self._active.get(item.id)
                    driver = active.driver if active is not None else None
                    if driver is not None and getattr(driver, "supports_pause", False):
                        item.pause_requested = True
                    else:
                        unsupported += 1
                        self._append_note(
                            item,
                            f"{MANAGER_NAMES.get(item.manager_id, item.manager_id)} does not support pause; left running.",
                        )
            self._save_state_locked()
        self._wake.set()
        if unsupported:
            return f"{unsupported} download(s) cannot be paused by their manager and were left running."
        return None

    def resume_all(self) -> str | None:
        resumed = 0
        with self._lock:
            for item in self.items:
                if item.status != "Paused":
                    continue
                item.status = "Waiting"
                item.pause_requested = False
                item.cancel_requested = False
                item.next_attempt_at = 0.0
                item.status_detail = "Queued to resume."
                if item.error_kind == "cancelled":
                    item.error = ""
                    item.error_kind = ""
                self._append_note(item, "Resumed by user.")
                resumed += 1
            if resumed:
                self._queue_complete_armed = True
                self._notify_locked(
                    "resumed",
                    "Download resumed",
                    f"{resumed} download(s) resumed.",
                    "",
                )
                self._save_state_locked()
        self._wake.set()
        return None

    def cancel_item(self, item_id: str) -> str | None:
        fast_cancel = False
        with self._lock:
            _, item = self._find_locked(item_id)
            if item is None:
                return "The download is no longer in the queue."
            if item.status == "Downloading" or item_id in self._active:
                item.cancel_requested = True
                fast_cancel = True
            elif item.status == "Paused":
                if item_id in self._paused_drivers:
                    item.cancel_requested = True
                    fast_cancel = True
                else:
                    self._mark_cancelled_locked(item, cleanup=True)
            elif item.status in {"Waiting", "Resolving"}:
                self._mark_cancelled_locked(item, cleanup=True)
            elif item.status in {"Completed", "Failed", "Cancelled"}:
                return "Only active, waiting or paused downloads can be cancelled."
        if fast_cancel:
            self._wake.set()
        return None

    def remove_item(self, item_id: str) -> str | None:
        removed_active = False
        with self._lock:
            index, item = self._find_locked(item_id)
            if item is None:
                return None
            if item_id in self._active or item_id in self._paused_drivers or item_id in self._starting_ids:
                item.remove_requested = True
                item.cancel_requested = True
                removed_active = True
            else:
                self.items.pop(index)
                if item.status != "Completed":
                    self._cleanup_owned_partials_locked(
                        item, remove_target=item.status in {"Failed", "Paused", "Cancelled"}
                    )
                self._save_state_locked()
                self._check_queue_completed_locked()
        if removed_active:
            self._wake.set()
        return None

    def retry_item(self, item_id: str) -> str | None:
        with self._lock:
            _, item = self._find_locked(item_id)
            if item is None:
                return "The download is no longer in the queue."
            if item.status != "Failed":
                return "Only failed downloads can be retried."
            old_kind = item.error_kind
            if old_kind == "integrity" or old_kind == "manager":
                if old_kind == "integrity" and item.output_path:
                    self._cleanup_owned_partials_locked(item, remove_target=True)
                    item.output_path = ""
                    item.target_dir = ""
                    item.filename = item.source_filename or item.filename
            item.status = "Waiting"
            item.error = ""
            item.error_kind = ""
            item.manual_action_required = False
            item.retry_count = 0
            item.attempts = 0
            item.next_attempt_at = 0.0
            item.finished_at = None
            item.speed_mib_s = 0.0
            item.eta_seconds = None
            item.cancel_requested = False
            item.pause_requested = False
            item.status_detail = "Queued for manual retry."
            item.needs_resolve = bool(
                item.needs_resolve
                or not item.resolved_url
                or old_kind in {"expired", "auth", "needs_action"}
            )
            self._append_note(item, "Manual retry requested.")
            self._queue_complete_armed = True
            self._save_state_locked()
        self._wake.set()
        return None

    def restart_item(self, item_id: str) -> str | None:
        with self._lock:
            _, item = self._find_locked(item_id)
            if item is None:
                return "The download is no longer in the queue."
            if item.status != "Completed":
                return "Only completed downloads can be restarted."
            item.status = "Waiting"
            item.downloaded_bytes = 0
            item.speed_mib_s = 0.0
            item.eta_seconds = None
            item.error = ""
            item.error_kind = ""
            item.manual_action_required = False
            item.retry_count = 0
            item.attempts = 0
            item.next_attempt_at = 0.0
            item.finished_at = None
            item.output_path = ""
            item.target_dir = ""
            item.filename = item.source_filename or item.filename
            item.tracking = True
            item.status_detail = "Queued to restart."
            item.manager_task_id = ""
            item.needs_resolve = not bool(item.resolved_url)
            self._append_note(item, "Restart requested; a new unique filename will be used.")
            self._queue_complete_armed = True
            self._save_state_locked()
        self._wake.set()
        return None

    def clear_completed(self) -> int:
        with self._lock:
            keep = [item for item in self.items if item.status != "Completed"]
            removed = len(self.items) - len(keep)
            if removed:
                self.items = keep
                self._save_state_locked()
        return removed

    def mark_completed(self, item_id: str) -> str | None:
        """Let the user confirm completion for a manager that cannot report it.

        Only active downloads whose manager is known to be untracked (FDM or
        JDownloader LinkGrabber) can be marked completed. Tracked downloads must
        finish through their own manager or file check.
        """
        driver = None
        with self._lock:
            _, item = self._find_locked(item_id)
            if item is None:
                return "The download is no longer in the queue."
            active = self._active.get(item_id)
            if item.status != "Downloading" or active is None:
                return "Only an active download can be marked completed."
            driver = active.driver
            untracked = bool(getattr(driver, "untracked", False)) or not item.tracking
            if not untracked:
                return "Mark completed is available only when the manager does not report completion."
            self._active.pop(item_id, None)
            self._paused_drivers.pop(item_id, None)
            item.status = "Completed"
            if item.size_bytes and item.size_bytes > 0:
                item.downloaded_bytes = item.size_bytes
            item.speed_mib_s = 0.0
            item.eta_seconds = 0.0
            item.finished_at = time.time()
            item.error = ""
            item.error_kind = ""
            item.manual_action_required = False
            item.pause_requested = False
            item.cancel_requested = False
            item.remove_requested = False
            item.status_detail = "Marked completed by user."
            item.needs_resolve = False
            item.manager_task_id = ""
            manager_name = MANAGER_NAMES.get(item.manager_id, item.manager_id)
            self._append_note(
                item,
                f"Marked completed by you. {manager_name} does not report completion, so the queue did not verify the file.",
            )
            self._notify_locked(
                "completed",
                "Download completed",
                f"{item.name} was marked completed by you.",
                item.id,
            )
            # An untracked handoff shows a planned path only; never hash a file
            # there because the app did not verify that the manager wrote it.
            self._add_completed_history_locked(item, "")
            self._save_state_locked()
            self._check_queue_completed_locked()
            log.info("Queue item %s was marked completed by the user.", item.id)
        if driver is not None:
            try:
                driver.close()
            except Exception:
                pass
        return None

    def move_item(self, item_id: str, new_index: int) -> bool:
        with self._lock:
            index, item = self._find_locked(item_id)
            if item is None:
                return False
            moved = self.items.pop(index)
            target = max(0, min(len(self.items), int(new_index)))
            self.items.insert(target, moved)
            self._save_state_locked()
        return True

    def set_priority(self, item_id: str, priority: str) -> str | None:
        if priority not in PRIORITY_ORDER:
            return "The selected priority is not valid."
        with self._lock:
            _, item = self._find_locked(item_id)
            if item is None:
                return "The download is no longer in the queue."
            if item.priority != priority:
                item.priority = priority
                self._append_note(item, f"Priority set to {priority}.")
                self._save_state_locked()
        self._wake.set()
        return None

    def set_manager(self, item_id: str, manager_id: str) -> str | None:
        key = (manager_id or "").strip().lower()
        if key not in MANAGER_NAMES:
            return "The selected download manager is not supported."
        with self._lock:
            _, item = self._find_locked(item_id)
            if item is None:
                return "The download is no longer in the queue."
            if item.status not in {"Waiting", "Failed", "Cancelled"}:
                return "The manager can be changed only for waiting, failed or cancelled downloads."
            if item.manager_id == key:
                return None
            old_kind = item.error_kind
            if item.status in {"Failed", "Cancelled"}:
                if item.output_path:
                    self._cleanup_owned_partials_locked(item, remove_target=item.status == "Cancelled")
                item.output_path = ""
                item.target_dir = ""
                item.filename = item.source_filename or item.filename
                item.status = "Waiting"
                item.error = ""
                item.error_kind = ""
                item.manual_action_required = False
                item.retry_count = 0
                item.attempts = 0
                item.finished_at = None
                item.next_attempt_at = 0.0
                item.needs_resolve = bool(
                    item.needs_resolve
                    or not item.resolved_url
                    or old_kind in {"expired", "auth", "needs_action"}
                )
                self._queue_complete_armed = True
            item.manager_id = key
            self._append_note(item, f"Download manager changed to {MANAGER_NAMES[key]}.")
            self._save_state_locked()
        self._wake.set()
        return None

    def clear_history(self) -> None:
        with self._lock:
            self.history = []
            try:
                self.store.save_history([])
            except QueueError:
                log.warning("Queue history could not be saved.", exc_info=True)

    def clear_notifications(self) -> None:
        with self._lock:
            self.notifications = []
            try:
                self.store.save_notifications([])
            except QueueError:
                log.warning("Queue notifications could not be saved.", exc_info=True)

    # ------------------------------------------------------------- internals
    def _find_locked(self, item_id: str) -> tuple[int, QueueItem | None]:
        for index, item in enumerate(self.items):
            if item.id == item_id:
                return index, item
        return -1, None

    def _cleanup_owned_partials_locked(
        self, item: QueueItem, *, remove_target: bool
    ) -> None:
        """Remove temporary files only for managers whose process the queue controls.

        IDM, JDownloader and FDM run outside the app and may still be writing their
        own files, so the queue never deletes their partial files.
        """
        if not self.settings.delete_temp_on_cancel or not item.output_path:
            return
        if item.manager_id not in {"aria2", "motrix"}:
            return
        if item.manager_id == "motrix" and item.manager_task_id:
            # A paused Motrix task still exists in Motrix; keep its partial file.
            return
        cleanup_partial_files(item.output_path, remove_target=remove_target)

    @staticmethod
    def _append_note(item: QueueItem, note: str) -> bool:
        cleaned = sanitize_error_text(note, limit=260)
        if cleaned and cleaned not in item.notes:
            item.notes.append(cleaned)
            if len(item.notes) > 30:
                del item.notes[:-30]
            return True
        return False

    def _sync_driver_notes_locked(self, item: QueueItem, driver: object) -> bool:
        """Copy new driver notes to the queue item. Caller holds the lock."""
        changed = False
        for note in getattr(driver, "notes", lambda: ())():
            if self._append_note(item, note):
                changed = True
        return changed

    def _save_state_locked(self) -> None:
        try:
            self.store.save_state(self.items)
        except QueueError:
            log.warning("Queue state could not be saved.", exc_info=True)

    def _save_history_locked(self) -> None:
        try:
            self.store.save_history(self.history)
        except QueueError:
            log.warning("Queue history could not be saved.", exc_info=True)

    def _save_notifications_locked(self) -> None:
        try:
            self.store.save_notifications(self.notifications)
        except QueueError:
            log.warning("Queue notifications could not be saved.", exc_info=True)

    def _notify_locked(self, kind: str, title: str, message: str, item_id: str = "") -> None:
        if kind not in NOTIFICATION_KINDS or not self.settings.notify_enabled(kind):
            return
        notification = Notification(
            id=uuid.uuid4().hex[:12],
            kind=kind,
            title=sanitize_error_text(title, limit=140),
            message=sanitize_error_text(message, limit=440),
            item_id=item_id,
        )
        self.notifications.insert(0, notification)
        del self.notifications[NOTIFICATION_LIMIT:]
        self._save_notifications_locked()

    def _add_completed_history_locked(self, item: QueueItem, content_hash: str) -> None:
        if content_hash:
            prior = next(
                (
                    entry
                    for entry in self.history
                    if entry.status == "Completed"
                    and entry.sha256 == content_hash
                    and entry.output_path
                    and os.path.normcase(entry.output_path) != os.path.normcase(item.output_path)
                ),
                None,
            )
            if prior is not None:
                self._append_note(
                    item,
                    f"Duplicate content: SHA-256 matches the earlier download “{prior.filename}”.",
                )
        self._add_history_locked(item, "Completed", sha256=content_hash or "")

    def _add_history_locked(
        self, item: QueueItem, status: str, error: str = "", *, sha256: str = ""
    ) -> None:
        finished_at = item.finished_at or time.time()
        # Unreported, manually confirmed handoffs have no reliable transfer timing.
        tracked = bool(item.tracking)
        started_at = item.started_at if tracked else None
        duration_seconds: float | None = None
        if tracked and started_at is not None and started_at > 0 and finished_at > started_at:
            duration_seconds = finished_at - started_at
        average_speed_mib_s: float | None = None
        peak_speed_mib_s: float | None = None
        if status == "Completed" and tracked:
            baseline = max(0, int(item.attempt_start_bytes))
            bytes_done = max(0, int(item.downloaded_bytes) - baseline)
            if duration_seconds is not None and duration_seconds > 0 and bytes_done > 0:
                average_speed_mib_s = bytes_done / duration_seconds / (1024 * 1024)
            if item.peak_speed_mib_s > 0:
                peak_speed_mib_s = item.peak_speed_mib_s
        entry = HistoryEntry(
            id=uuid.uuid4().hex[:12],
            item_id=item.id,
            name=item.name,
            filename=item.filename,
            provider=item.provider,
            host=item.host,
            manager_id=item.manager_id,
            size_bytes=item.size_bytes,
            status=status,
            error=sanitize_error_text(error, limit=300),
            output_path=item.output_path,
            attempts=item.attempts,
            finished_at=finished_at,
            started_at=started_at,
            duration_seconds=duration_seconds,
            average_speed_mib_s=average_speed_mib_s,
            peak_speed_mib_s=peak_speed_mib_s,
            url_hash=url_fingerprint(item.original_url),
            sha256=sha256 if status == "Completed" else "",
        )
        self.history.insert(0, entry)
        del self.history[HISTORY_LIMIT:]
        self._save_history_locked()

    def _mark_cancelled_locked(self, item: QueueItem, *, cleanup: bool) -> None:
        item.status = "Cancelled"
        item.error = "Cancelled by user."
        item.error_kind = "cancelled"
        item.manual_action_required = False
        item.speed_mib_s = 0.0
        item.eta_seconds = None
        item.finished_at = time.time()
        item.status_detail = "Cancelled by user."
        item.pause_requested = False
        item.cancel_requested = False
        item.remove_requested = False
        if cleanup and self.settings.delete_temp_on_cancel and item.output_path:
            self._cleanup_owned_partials_locked(item, remove_target=True)
            if item.manager_id == "motrix" and item.manager_task_id:
                self._append_note(
                    item,
                    "The paused Motrix task may still be listed in Motrix; remove it there if needed.",
                )
        item.manager_task_id = ""
        self._append_note(item, "Cancelled by user.")
        self._add_history_locked(item, "Cancelled", item.error)
        self._save_state_locked()
        self._check_queue_completed_locked()

    # --------------------------------------------------------------- worker
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._work()
            except Exception:
                log.exception("Queue worker error")
            if self._stop.is_set():
                break
            self._wake.wait(self.poll_interval)
            self._wake.clear()
        with self._lock:
            if not self._shutdown_done:
                self._shutdown_cleanup_locked()
                self._save_state_locked()

    def _work(self) -> None:
        self._process_resolver_results()
        self._handle_paused_flags()
        self._handle_active()
        if self._stop.is_set():
            return
        self._schedule()
        with self._lock:
            self._check_queue_completed_locked()

    # ---------------------------------------------------------- resolvers
    def _record_host_health(
        self,
        host: str,
        provider: str,
        outcome: str,
        duration_ms: float,
        error: str = "",
    ) -> None:
        try:
            self.health.record(host, provider, outcome, duration_ms, error=error)
        except Exception:
            log.debug("Host health could not be recorded", exc_info=True)

    def _resolve_worker(self, item_id: str, url: str) -> None:
        started = time.monotonic()
        host = host_from_url(url)
        try:
            resolver = self._resolver_factory()
            result = resolver.resolve(url)
            elapsed_ms = (time.monotonic() - started) * 1000.0
            if isinstance(result, ResolveResult):
                report_host = result.host or host_from_url(result.final_url) or host
                if result.state is ResolveState.READY:
                    outcome = "ready"
                elif result.state is ResolveState.NEEDS_ACTION:
                    outcome = "action"
                else:
                    outcome = "failed"
                self._record_host_health(
                    report_host or host,
                    result.provider_name or "",
                    outcome,
                    elapsed_ms,
                    result.message if outcome == "failed" else "",
                )
            else:
                self._record_host_health(
                    host, "", "failed", elapsed_ms, "The resolver returned an invalid result."
                )
            self._resolver_results.put((item_id, True, result, None))
        except ResolverError as exc:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            self._record_host_health(host, "", "failed", elapsed_ms, exc.message)
            self._resolver_results.put(
                (item_id, False, None, ("resolver", exc.message, exc.hint, exc.code))
            )
        except Exception:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            self._record_host_health(host, "", "failed", elapsed_ms, "Unexpected resolver error.")
            log.exception("Queue resolver error")
            self._resolver_results.put(
                (
                    item_id,
                    False,
                    None,
                    (
                        "resolver",
                        "Something went wrong while resolving this link.",
                        "Try again later, or resolve the link in the Resolve link tab.",
                        "unexpected",
                    ),
                )
            )
        self._wake.set()

    def _process_resolver_results(self) -> None:
        while True:
            try:
                item_id, ok, payload, error = self._resolver_results.get_nowait()
            except queue.Empty:
                break
            with self._lock:
                self._resolving_ids.discard(item_id)
                _, item = self._find_locked(item_id)
                if item is None or item.status in {"Cancelled", "Completed"} or item.remove_requested:
                    continue
                if item.status == "Paused":
                    if ok and payload is not None:
                        try:
                            self._apply_resolve_result_locked(item, payload)
                            item.status_detail = "Paused by user."
                            self._save_state_locked()
                        except Exception:
                            pass
                    continue
                if ok and payload is not None:
                    self._handle_resolve_result_locked(item, payload)
                else:
                    kind, message, hint, code = error
                    self._handle_resolution_problem_locked(
                        item, message, hint=hint or "", code=code or ""
                    )

    def _apply_resolve_result_locked(self, item: QueueItem, result: ResolveResult) -> None:
        if not result.final_url:
            raise ValueError("A ready result needs a final URL.")
        was_paused = item.status == "Paused"
        item.original_url = result.input_url or item.original_url
        item.resolved_url = result.final_url
        item.provider = result.provider_name or result.host or "Other sites"
        item.host = result.host or urlparse(result.final_url).netloc
        item.size_bytes = result.size_bytes if result.size_bytes and result.size_bytes > 0 else None
        final_path = Path(urlparse(result.final_url).path).name
        source_name = safe_filename(result.filename or final_path or item.source_filename or "download.bin")
        item.source_filename = source_name
        item.filename = source_name
        item.name = Path(source_name).stem or source_name
        previous_file = next(
            (
                entry
                for entry in self.history
                if entry.status == "Completed"
                and entry.filename
                and entry.filename.casefold() == source_name.casefold()
                and entry.output_path
                and Path(entry.output_path).is_file()
                and (
                    entry.size_bytes is None
                    or item.size_bytes is None
                    or entry.size_bytes == item.size_bytes
                )
            ),
            None,
        )
        if previous_file is not None:
            note = (
                f"Duplicate check: a file named “{previous_file.filename}” from a previous download "
                "exists. A new copy gets a unique name unless the link was already downloaded."
            )
            if previous_file.sha256:
                note += " SHA-256 will be compared after download."
            self._append_note(item, note)
        item.needs_resolve = False
        item.manual_action_required = False
        item.error = ""
        item.error_kind = ""
        item.next_attempt_at = 0.0
        item.finished_at = None
        item.status = "Paused" if was_paused else "Waiting"
        item.status_detail = (
            "Paused by user." if was_paused else "Resolved. Waiting for a download slot."
        )
        if result.signed_expiry is not None:
            self._append_note(item, "The resolved link has a limited lifetime. The queue will resolve it again if it expires.")
        self._save_state_locked()

    def _handle_resolve_result_locked(self, item: QueueItem, result: ResolveResult) -> None:
        if result.state is ResolveState.READY and result.final_url:
            self._apply_resolve_result_locked(item, result)
            log.info(
                "Queue resolved %s (%s) via %s",
                item.filename,
                format_size(item.size_bytes),
                redact_url(result.final_url),
            )
            return
        message = result.message or result.hint or "The link did not resolve to a direct file."
        hint = result.hint or ""
        if result.state is ResolveState.NEEDS_ACTION:
            self._handle_resolution_problem_locked(
                item, message, hint=hint, code="needs_action"
            )
        else:
            self._handle_resolution_problem_locked(item, message, hint=hint, code="resolve_failed")

    def _handle_resolution_problem_locked(
        self,
        item: QueueItem,
        message: str,
        *,
        hint: str = "",
        code: str = "",
    ) -> None:
        summary = sanitize_error_text(message or "The link could not be resolved.", limit=300)
        hint_clean = sanitize_error_text(hint, limit=280)
        kind, temporary, _manual = classify_error(summary + " " + hint_clean, code=code)
        if code == "needs_action" or kind in {"auth", "expired", "permanent", "manager", "disk"}:
            temporary = False
        now = time.time()
        item.error = summary
        item.error_kind = kind if not temporary else kind
        item.needs_resolve = True
        item.finished_at = now
        if temporary and self.settings.auto_retry and item.retry_count < self.settings.retry_limit:
            item.retry_count += 1
            delay = self.settings.retry_interval_seconds * (2.0 if kind == "rate_limit" else 1.0)
            delay = max(0.05, min(300.0, delay))
            item.status = "Waiting"
            item.next_attempt_at = now + delay
            item.manual_action_required = False
            item.status_detail = f"Retry {item.retry_count}/{self.settings.retry_limit} in {delay:g} s."
            self._append_note(
                item,
                f"Temporary error while resolving: {summary} Retry {item.retry_count}/{self.settings.retry_limit} in {delay:g} s.",
            )
            self._notify_locked(
                "interrupted",
                "Download interrupted",
                f"{item.name}: temporary error while resolving. Retry {item.retry_count}/{self.settings.retry_limit} in {delay:g} s.",
                item.id,
            )
            self._save_state_locked()
            return
        item.status = "Failed"
        item.manual_action_required = True
        item.status_detail = "Action needed" if code == "needs_action" else "Failed while resolving"
        full_error = summary
        if hint_clean:
            full_error += " " + hint_clean
        if code == "needs_action":
            item.error_kind = "needs_action"
        elif kind == "expired":
            item.error_kind = "expired"
        elif temporary:
            item.error_kind = kind
            full_error += " Retry limit reached."
        item.error = sanitize_error_text(full_error, limit=440)
        self._append_note(item, "Resolving failed: " + item.error)
        self._active.pop(item.id, None)
        self._notify_locked(
            "failed",
            "Download failed - action needed",
            f"{item.name}: {item.error}",
            item.id,
        )
        self._add_history_locked(item, "Failed", item.error)
        self._save_state_locked()
        self._check_queue_completed_locked()
        log.warning("Queue could not resolve %s: %s", item.id, item.error)

    # ------------------------------------------------------------ scheduling
    def _schedule(self) -> None:
        if self._stop.is_set():
            return
        now = time.time()
        resolve_id: str | None = None
        start_id: str | None = None
        with self._lock:
            # Resolve one waiting item at a time, in priority order.
            resolver_busy = bool(self._resolving_ids) or (
                self._resolver_thread is not None and self._resolver_thread.is_alive()
            )
            if not resolver_busy:
                candidates = [
                    (index, item)
                    for index, item in enumerate(self.items)
                    if item.status == "Waiting"
                    and item.needs_resolve
                    and item.next_attempt_at <= now
                    and item.id not in self._resolving_ids
                    and item.id not in self._starting_ids
                    and not item.remove_requested
                    and not item.cancel_requested
                ]
                candidates.sort(key=lambda pair: (PRIORITY_RANK.get(pair[1].priority, 1), pair[0]))
                if candidates:
                    _, chosen = candidates[0]
                    chosen.status = "Resolving"
                    chosen.status_detail = "Resolving the download link..."
                    chosen.speed_mib_s = 0.0
                    chosen.eta_seconds = None
                    self._resolving_ids.add(chosen.id)
                    resolve_id = chosen.id
                    resolve_url = chosen.original_url
                    self._save_state_locked()

            limit = self.settings.effective_concurrency
            if len(self._active) < limit and len(self._starting_ids) == 0:
                active_hosts = Counter()
                for active_id, active in self._active.items():
                    _, active_item = self._find_locked(active_id)
                    if active_item is not None:
                        active_hosts[(active_item.host or "").lower()] += 1
                waiting = [
                    (index, item)
                    for index, item in enumerate(self.items)
                    if item.status == "Waiting"
                    and not item.needs_resolve
                    and bool(item.resolved_url)
                    and item.next_attempt_at <= now
                    and item.id not in self._starting_ids
                    and item.id not in self._active
                    and not item.remove_requested
                    and not item.cancel_requested
                    and not item.pause_requested
                ]
                waiting.sort(key=lambda pair: (PRIORITY_RANK.get(pair[1].priority, 1), pair[0]))
                max_per_host = max(1, int(self.settings.max_per_host))
                for _, candidate in waiting:
                    host_key = (candidate.host or "").lower()
                    if active_hosts.get(host_key, 0) >= max_per_host:
                        continue
                    self._starting_ids.add(candidate.id)
                    start_id = candidate.id
                    break

        if resolve_id is not None:
            thread = threading.Thread(
                target=self._resolve_worker,
                args=(resolve_id, resolve_url),
                daemon=True,
                name=f"ulr-queue-resolve-{resolve_id}",
            )
            with self._lock:
                self._resolver_thread = thread
            thread.start()
        if start_id is not None:
            try:
                self._start_item(start_id)
            except Exception:
                log.exception("Queue start error")
            finally:
                with self._lock:
                    self._starting_ids.discard(start_id)
                self._wake.set()

    def _reserved_outputs_locked(self, exclude_id: str) -> set[str]:
        reserved: set[str] = set()
        for other in self.items:
            if other.id == exclude_id or not other.output_path:
                continue
            if other.status in {"Waiting", "Resolving", "Downloading", "Paused", "Completed"}:
                reserved.add(other.output_path)
            elif other.manager_id in {"idm", "jdownloader", "fdm"} and other.status in {"Failed", "Cancelled"}:
                # These managers run outside the app and may still be writing
                # or may have created the file later. Keep the planned path
                # reserved while the item stays listed.
                reserved.add(other.output_path)
        return reserved

    def _prepare_output_locked(self, item: QueueItem, base_dir: Path) -> tuple[Path, Path, bool]:
        """Return (target_dir, output_path, renamed) inside *base_dir*."""
        target_dir = base_dir
        if self.settings.organize_by_provider:
            folder = sanitize_provider_folder(item.provider)
            candidate_dir = base_dir / folder
            try:
                candidate_dir.mkdir(parents=True, exist_ok=True)
                resolved_dir = candidate_dir.resolve()
                resolved_dir.relative_to(base_dir.resolve())
            except (OSError, ValueError) as exc:
                raise QueueError(
                    "The provider folder could not be created inside the download folder.",
                    hint="Choose another download folder, or turn off provider folders.",
                    code="bad_directory",
                ) from exc
            target_dir = resolved_dir

        existing_path = item.output_path
        if existing_path:
            try:
                existing = Path(existing_path).resolve(strict=False)
                existing.parent.relative_to(base_dir.resolve())
                if existing.parent.is_dir():
                    return existing.parent, existing, False
            except (OSError, ValueError):
                pass
            item.output_path = ""
            item.target_dir = ""

        source_name = item.source_filename or item.filename or "download.bin"
        reserved = self._reserved_outputs_locked(item.id)
        output_path, chosen_name, renamed = unique_output_path(
            target_dir, source_name, reserved=reserved
        )
        if renamed:
            self._append_note(
                item,
                f"Filename already exists; saved as “{chosen_name}” to avoid overwriting a file.",
            )
        item.filename = chosen_name
        item.name = Path(chosen_name).stem or chosen_name
        item.target_dir = str(target_dir)
        item.output_path = str(output_path)
        return target_dir, output_path, renamed

    def _manager_info(self, manager_id: str):
        if self._manager_info_factory is not None:
            return self._manager_info_factory(manager_id)
        return get_manager_info(
            manager_id,
            manual_path=self.manual_paths.get(manager_id),
            env=self.env,
            use_registry=self.use_registry,
        )

    @staticmethod
    def _manager_supports_speed_limit(manager_id: str) -> bool:
        try:
            return bool(get_manager(manager_id).capabilities.speed_limit)
        except Exception:
            return manager_id == "aria2"

    def _speed_limit_for_new_locked(self, manager_id: str) -> int:
        """Return the aria2c per-task limit in KiB/s for a new start.

        A global limit is split across active limited downloads at start time;
        running downloads keep the limit they started with. Managers whose
        documented CLI cannot set a speed limit are not limited by this app.
        """
        if not self._manager_supports_speed_limit(manager_id):
            return 0
        global_kib = sanitize_speed_limit_kib(self.settings.global_speed_limit_kib)
        manager_kib = sanitize_speed_limit_kib(
            (self.settings.manager_speed_limits_kib or {}).get(manager_id, 0)
        )
        if global_kib <= 0 and manager_kib <= 0:
            return 0
        limit = manager_kib
        if global_kib > 0:
            active_limited = 0
            for active_id in self._active:
                _, other = self._find_locked(active_id)
                if (
                    other is not None
                    and other.status == "Downloading"
                    and self._manager_supports_speed_limit(other.manager_id)
                ):
                    active_limited += 1
            share = max(1, (global_kib + active_limited) // (active_limited + 1))
            limit = share if limit <= 0 else min(limit, share)
        return max(1, limit)

    def _start_item(self, item_id: str) -> None:
        with self._lock:
            _, item = self._find_locked(item_id)
            if item is None or item.status != "Waiting" or item.remove_requested or item.cancel_requested:
                return
            settings = QueueSettings(**self.settings.__dict__)
            url = item.resolved_url
            manager_id = item.manager_id
            item.attempts += 1
        driver = None
        speed_limit_kib = 0
        try:
            checked_url = validate_download_url(url)
            base_dir = validate_download_directory(settings.download_dir)
            parked = None
            with self._lock:
                parked = self._paused_drivers.pop(item_id, None)
            if parked is not None and getattr(parked, "manager_id", "") == manager_id:
                # Resume a parked manager task (Motrix) with its existing task id.
                with self._lock:
                    _, current = self._find_locked(item_id)
                    if current is None or current.remove_requested or current.cancel_requested:
                        try:
                            parked.close()
                        except Exception:
                            pass
                        return
                    output_path = Path(current.output_path) if current.output_path else base_dir / current.filename
                    target_dir = Path(current.target_dir) if current.target_dir else base_dir
                    filename = current.filename
                parked.resume()
                driver = parked
                output_path = Path(getattr(driver, "output_path", None) or output_path)
            else:
                with self._lock:
                    _, current = self._find_locked(item_id)
                    if current is None or current.remove_requested or current.cancel_requested:
                        return
                    target_dir, output_path, _renamed = self._prepare_output_locked(current, base_dir)
                    filename = current.filename
                    existing_task_id = current.manager_task_id
                    if manager_id == "fdm":
                        self._append_note(
                            current,
                            "Free Download Manager chooses its own folder and filename; the shown path is a plan only.",
                        )
                    speed_limit_kib = self._speed_limit_for_new_locked(manager_id)
                    if speed_limit_kib > 0:
                        self._append_note(
                            current,
                            f"Speed limit {format_speed_limit_kib(speed_limit_kib)} applied by aria2c when this download started.",
                        )
                    self._save_state_locked()
                info = self._manager_info(manager_id)
                if not info.ready or info.executable is None:
                    message = info.message or f"{MANAGER_NAMES.get(manager_id, manager_id)} is not available."
                    raise ManagerError(
                        message,
                        hint=info.note or "Install the download manager or set its program path in the Benchmark tab.",
                        code="manager_unavailable",
                    )
                child_env = clean_child_environment(self.env)
                driver_options: dict[str, object] = {
                    "executable": info.executable,
                    "url": checked_url,
                    "output_path": output_path,
                    "download_dir": target_dir,
                    "filename": filename,
                    "connections": settings.connections_per_download,
                    "env": child_env,
                    "existing_task_id": existing_task_id,
                    "use_registry": self.use_registry,
                }
                if speed_limit_kib > 0:
                    driver_options["max_download_limit_kib"] = speed_limit_kib
                driver = self._driver_factory(manager_id, **driver_options)
                driver.start()

            with self._lock:
                _, current = self._find_locked(item_id)
                if current is None or current.remove_requested or current.cancel_requested:
                    try:
                        if getattr(driver, "supports_cancel", False):
                            driver.cancel()
                        driver.close()
                    except Exception:
                        pass
                    if current is not None and current.cancel_requested and not current.remove_requested:
                        self._mark_cancelled_locked(current, cleanup=bool(getattr(driver, "cleanup_on_cancel", False)))
                    return
                now_mono = time.monotonic()
                untracked = bool(getattr(driver, "untracked", False))
                current.status = "Downloading"
                current.tracking = not untracked
                current.error = ""
                current.error_kind = ""
                current.manual_action_required = False
                current.speed_mib_s = 0.0
                current.eta_seconds = None
                current.next_attempt_at = 0.0
                current.finished_at = None
                current.cancel_requested = False
                current.pause_requested = False
                # Each start is a measured attempt. Retry and resume can carry
                # partial bytes, so keep the starting byte count for history.
                current.started_at = time.time()
                current.peak_speed_mib_s = 0.0
                current.attempt_start_bytes = max(0, int(current.downloaded_bytes))
                task_id = str(getattr(driver, "task_id", "") or "")
                if task_id:
                    current.manager_task_id = task_id
                self._sync_driver_notes_locked(current, driver)
                if untracked:
                    current.status_detail = (
                        "Manager handoff sent; progress and completion are not tracked. "
                        "Check the manager, then select Mark done when the file is complete."
                    )
                else:
                    current.status_detail = "Downloading..."
                self._active[item_id] = _ActiveTransfer(
                    driver=driver,
                    manager_id=manager_id,
                    started_at=now_mono,
                    last_time=now_mono,
                    last_change=now_mono,
                )
                self._queue_complete_armed = True
                manager_name = MANAGER_NAMES.get(manager_id, manager_id)
                message = f"{current.name} started with {manager_name}."
                if untracked:
                    message += " This manager does not report progress or completion."
                self._notify_locked("started", "Download started", message, item_id)
                self._save_state_locked()
                log.info(
                    "Queue started %s with %s: %s",
                    current.filename,
                    manager_id,
                    redact_url(checked_url),
                )
        except (ManagerError, QueueError) as exc:
            if driver is not None:
                try:
                    driver.close()
                except Exception:
                    pass
            self._fail_start(item_id, exc.message, code=getattr(exc, "code", ""), hint=getattr(exc, "hint", "") or "")
        except Exception as exc:
            if driver is not None:
                try:
                    driver.close()
                except Exception:
                    pass
            log.exception("Unexpected queue start error")
            self._fail_start(
                item_id,
                f"The download could not be started: {type(exc).__name__}",
                code="unexpected",
            )

    def _fail_start(self, item_id: str, message: str, *, code: str = "", hint: str = "") -> None:
        with self._lock:
            _, item = self._find_locked(item_id)
            if item is None or item.status in {"Cancelled", "Completed"} or item.remove_requested:
                return
            if item.cancel_requested:
                self._mark_cancelled_locked(item, cleanup=False)
                return
            detail = sanitize_error_text(message, limit=300)
            if hint:
                detail += " " + sanitize_error_text(hint, limit=280)
            self._handle_failure_locked(item, detail, code=code)

    # -------------------------------------------------------------- active
    def _handle_active(self) -> None:
        with self._lock:
            active_ids = list(self._active.keys())
        for item_id in active_ids:
            with self._lock:
                active = self._active.get(item_id)
                _, item = self._find_locked(item_id)
                if active is None or item is None:
                    self._active.pop(item_id, None)
                    continue
                remove_flag = item.remove_requested
                cancel_flag = item.cancel_requested
                pause_flag = item.pause_requested
                driver = active.driver
                manager_id = item.manager_id
            if remove_flag:
                self._remove_active(item_id, active)
                continue
            if cancel_flag:
                self._cancel_active(item_id, active)
                continue
            if pause_flag:
                self._pause_active(item_id, active)
                continue

            driver_state = "running"
            driver_message = ""
            try:
                state, message = driver.poll()
                driver_state = str(state or "running")
                driver_message = str(message or "")
            except ManagerError as exc:
                driver_state, driver_message = "failed", f"{exc.message} {exc.hint or ''}".strip()
            except Exception as exc:
                driver_state, driver_message = "failed", f"The download manager status check failed ({type(exc).__name__})."

            with self._lock:
                active = self._active.get(item_id)
                _, item = self._find_locked(item_id)
                if active is None or item is None:
                    continue
                if item.remove_requested:
                    remove_now = True
                else:
                    remove_now = False
                if not remove_now:
                    if item.cancel_requested:
                        control_now = "cancel"
                    elif item.pause_requested:
                        control_now = "pause"
                    else:
                        control_now = ""
                else:
                    control_now = "remove"
            if control_now == "remove":
                self._remove_active(item_id, active)
                continue
            if control_now == "cancel":
                self._cancel_active(item_id, active)
                continue
            if control_now == "pause":
                self._pause_active(item_id, active)
                continue

            now_mono = time.monotonic()
            tracking = bool(getattr(driver, "tracks_progress", True)) and not bool(getattr(driver, "untracked", False))
            output_path: Path | None = None
            expected: int | None = None
            delete_on_cancel_setting = False
            with self._lock:
                _, item = self._find_locked(item_id)
                if item is None:
                    continue
                if self._sync_driver_notes_locked(item, driver):
                    self._save_state_locked()
                output_path = Path(item.output_path) if item.output_path else None
                expected = item.size_bytes if item.size_bytes and item.size_bytes > 0 else None
                delete_on_cancel_setting = self.settings.delete_temp_on_cancel

            raw = 0
            if tracking and output_path is not None:
                try:
                    raw = measure_downloaded_bytes(output_path)
                except Exception:
                    raw = 0

            if driver_state == "failed":
                self._fail_active(item_id, active, driver_message or "The download failed.", code="")
                continue

            if tracking and output_path is not None:
                if raw > active.last_raw:
                    active.last_change = now_mono
                active.last_raw = max(active.last_raw, raw)

            file_size = 0
            file_exists = False
            mtime_ns = 0
            if tracking and output_path is not None:
                try:
                    if output_path.is_file():
                        stat_result = output_path.stat()
                        file_size = stat_result.st_size
                        mtime_ns = stat_result.st_mtime_ns
                        file_exists = True
                except OSError:
                    file_exists = False
            file_ok = file_exists and (expected is None or file_size == expected)
            file_sig = (file_size, mtime_ns) if file_exists else None
            with self._lock:
                active = self._active.get(item_id)
                if active is not None:
                    if active.last_file_sig is None:
                        active.last_file_sig = file_sig
                        active.preallocated = bool(expected and file_exists and file_size >= expected)
                    elif file_sig != active.last_file_sig:
                        active.last_file_sig = file_sig
                        active.full_since = None
            driver_completed = driver_state == "completed"
            expects_state = bool(getattr(driver, "requires_completion_state", False))
            file_monitored = (
                tracking and not expects_state and bool(getattr(driver, "tracks_completion", False))
            )

            with self._lock:
                active = self._active.get(item_id)
                _, item = self._find_locked(item_id)
                if active is None or item is None:
                    continue
                display_bytes = raw
                if expected and raw >= expected:
                    display_bytes = max(0, expected - 1)
                if not tracking:
                    display_bytes = item.downloaded_bytes
                item.downloaded_bytes = max(0, int(display_bytes))
                if tracking and driver_state == "running":
                    active.samples.append((now_mono, item.downloaded_bytes))
                    while len(active.samples) > 2 and active.samples[1][0] < now_mono - 2.0:
                        active.samples.popleft()
                    if len(active.samples) >= 2:
                        first_t, first_bytes = active.samples[0]
                        last_t, last_bytes = active.samples[-1]
                        dt = max(1e-6, last_t - first_t)
                        delta = max(0, last_bytes - first_bytes)
                        speed = delta / dt / (1024 * 1024)
                        item.speed_mib_s = max(0.0, min(speed, 100000.0))
                        if item.speed_mib_s > item.peak_speed_mib_s:
                            item.peak_speed_mib_s = item.speed_mib_s
                    else:
                        item.speed_mib_s = 0.0
                elif not tracking:
                    item.speed_mib_s = 0.0
                if item.speed_mib_s > 0 and expected:
                    remaining = max(0, expected - item.downloaded_bytes)
                    item.eta_seconds = remaining / (item.speed_mib_s * 1024 * 1024)
                elif item.status == "Downloading" and not tracking:
                    item.eta_seconds = None
                if not tracking:
                    item.status_detail = (
                        "Manager handoff sent; progress and completion are not tracked. "
                        "Check the manager, then select Mark done when the file is complete."
                    )
                elif driver_completed and not file_ok:
                    item.status_detail = "Manager reported completion; checking the file..."
                else:
                    percent = item.progress_percent
                    item.status_detail = f"Downloading{(' · ' + str(int(percent)) + '%') if percent is not None else ''}"
                active.last_time = now_mono
                active.last_bytes = item.downloaded_bytes

            # Completion and failure decisions.
            if driver_completed:
                if file_ok:
                    if active.full_since is None:
                        active.full_since = now_mono
                    grace = min(0.25, max(0.05, self.stable_seconds))
                    if now_mono - active.full_since >= grace:
                        self._complete_active(item_id, active, file_size, expected, output_path, delete_on_cancel_setting)
                        continue
                else:
                    if active.full_since is None:
                        active.full_since = now_mono
                    if now_mono - active.full_since >= self.full_grace_seconds:
                        self._fail_active(
                            item_id,
                            active,
                            "The manager reported completion, but the downloaded file is missing or has the wrong size.",
                            code="integrity",
                        )
                        continue
            elif file_monitored:
                if file_ok:
                    if active.full_since is None:
                        active.full_since = now_mono
                    stable_needed = self.stable_seconds if expected is not None else max(self.stable_seconds, 5.0)
                    if active.preallocated:
                        # A file that is already full size may be preallocated.
                        # Size plus a stable modification time over a longer window
                        # are needed before it can count as complete.
                        stable_needed = max(stable_needed, self.preallocated_stable_seconds)
                    if now_mono - active.full_since >= stable_needed:
                        self._complete_active(item_id, active, file_size, expected, output_path, delete_on_cancel_setting)
                        continue
                else:
                    active.full_since = None

            # Inactivity timeout for tracked file progress. Preallocated files
            # (already at full size) are exempt because size cannot show progress.
            preallocated = bool(expected and raw >= expected)
            if tracking and not preallocated and self.stall_timeout > 0:
                if now_mono - active.last_change >= self.stall_timeout and now_mono - active.started_at >= self.stall_timeout:
                    seconds = f"{self.stall_timeout:g}"
                    if file_monitored:
                        # IDM and JDownloader cannot report HTTP errors. A stalled
                        # file monitor may mean the link expired, so use the
                        # bounded re-resolution path instead of assuming a
                        # temporary network error.
                        self._fail_active(
                            item_id,
                            active,
                            f"Download stopped making progress for {seconds} seconds. The download link may have expired.",
                            code="expired",
                        )
                    else:
                        self._fail_active(
                            item_id,
                            active,
                            f"Download stopped making progress for {seconds} seconds.",
                            code="temporary",
                        )
                    continue

    # ------------------------------------------------------ active outcomes
    def _complete_active(
        self,
        item_id: str,
        active: _ActiveTransfer,
        file_size: int,
        expected: int | None,
        output_path: Path | None,
        delete_setting: bool,
    ) -> None:
        driver = active.driver
        if output_path is not None:
            cleanup_partial_files(output_path, remove_target=False)
        try:
            driver.close()
        except Exception:
            pass
        _ = delete_setting
        content_hash = hash_file_sha256(output_path) if output_path is not None else None
        with self._lock:
            self._active.pop(item_id, None)
            self._paused_drivers.pop(item_id, None)
            _, item = self._find_locked(item_id)
            if item is None or item.status != "Downloading":
                return
            item.status = "Completed"
            item.downloaded_bytes = expected if expected else file_size
            item.speed_mib_s = 0.0
            item.eta_seconds = 0.0
            item.finished_at = time.time()
            item.error = ""
            item.error_kind = ""
            item.manual_action_required = False
            item.pause_requested = False
            item.cancel_requested = False
            item.status_detail = "Completed"
            item.needs_resolve = False
            item.tracking = True
            self._sync_driver_notes_locked(item, driver)
            if expected is None:
                self._append_note(item, "Completion verified from a stable file because the size was unknown.")
            manager_name = MANAGER_NAMES.get(item.manager_id, item.manager_id)
            self._append_note(item, f"Saved as “{item.filename}” with {manager_name}.")
            self._notify_locked(
                "completed",
                "Download completed",
                f"{item.name} finished with {manager_name}.",
                item.id,
            )
            self._add_completed_history_locked(item, content_hash or "")
            self._save_state_locked()
            self._check_queue_completed_locked()
            log.info("Queue completed %s (%s).", item.filename, manager_name)

    def _fail_active(self, item_id: str, active: _ActiveTransfer, message: str, *, code: str = "") -> None:
        driver = active.driver
        try:
            driver.close()
        except Exception:
            pass
        with self._lock:
            self._active.pop(item_id, None)
            _, item = self._find_locked(item_id)
            if item is None or item.status != "Downloading":
                return
            if item.remove_requested:
                return
            if item.cancel_requested:
                self._mark_cancelled_locked(item, cleanup=False)
                return
            item.manager_task_id = ""
            detail = sanitize_error_text(message, limit=300)
            self._sync_driver_notes_locked(item, driver)
            self._handle_failure_locked(item, detail, code=code)
            self._check_queue_completed_locked()

    def _cancel_active(self, item_id: str, active: _ActiveTransfer) -> None:
        driver = active.driver
        manager_id = active.manager_id
        supports_cancel = bool(getattr(driver, "supports_cancel", False))
        cleanup_ok = bool(getattr(driver, "cleanup_on_cancel", False))
        try:
            if supports_cancel:
                driver.cancel()
            else:
                driver.close()
        except ManagerError as exc:
            active_note = f"Cancel note: {exc.message}"
            with self._lock:
                _, item = self._find_locked(item_id)
                if item is not None:
                    self._append_note(item, active_note)
        except Exception:
            pass
        with self._lock:
            self._active.pop(item_id, None)
            self._paused_drivers.pop(item_id, None)
            index, item = self._find_locked(item_id)
            if item is None:
                return
            remove_requested = item.remove_requested
            output_path = item.output_path
            delete_setting = self.settings.delete_temp_on_cancel
            item.manager_task_id = ""
            self._sync_driver_notes_locked(item, driver)
            if not supports_cancel:
                name = MANAGER_NAMES.get(manager_id, manager_id)
                self._append_note(
                    item,
                    f"{name} does not support command-line cancel. The manager may still finish this download; remove it there if needed.",
                )
            if remove_requested:
                if index >= 0:
                    self.items.pop(index)
                if cleanup_ok and delete_setting and output_path:
                    cleanup_partial_files(output_path, remove_target=True)
                self._save_state_locked()
                return
            if cleanup_ok and delete_setting and output_path:
                cleanup_partial_files(output_path, remove_target=True)
            self._mark_cancelled_locked(item, cleanup=False)
            log.info("Queue cancelled %s.", item.name)

    def _pause_active(self, item_id: str, active: _ActiveTransfer) -> None:
        driver = active.driver
        supports_pause = bool(getattr(driver, "supports_pause", False))
        if not supports_pause:
            with self._lock:
                _, item = self._find_locked(item_id)
                if item is not None:
                    item.pause_requested = False
                    name = MANAGER_NAMES.get(item.manager_id, item.manager_id)
                    self._append_note(item, f"{name} does not support pause; the download is left running.")
                    self._save_state_locked()
            return
        try:
            driver.pause()
        except ManagerError as exc:
            with self._lock:
                _, item = self._find_locked(item_id)
                if item is not None:
                    item.pause_requested = False
                    self._append_note(item, f"Pause failed: {exc.message}")
                    self._save_state_locked()
            return
        except Exception as exc:
            with self._lock:
                _, item = self._find_locked(item_id)
                if item is not None:
                    item.pause_requested = False
                    self._append_note(item, f"Pause failed ({type(exc).__name__}).")
                    self._save_state_locked()
            return
        with self._lock:
            self._active.pop(item_id, None)
            _, item = self._find_locked(item_id)
            if item is None:
                try:
                    driver.close()
                except Exception:
                    pass
                return
            item.status = "Paused"
            item.speed_mib_s = 0.0
            item.eta_seconds = None
            item.pause_requested = False
            item.status_detail = "Paused by user."
            task_id = str(getattr(driver, "task_id", "") or "")
            if task_id:
                item.manager_task_id = task_id
            self._append_note(item, "Paused by user.")
            if getattr(driver, "manager_id", "") == "motrix":
                try:
                    driver.add_note("Paused in Motrix. Resume continues the same task.")
                except Exception:
                    pass
                self._paused_drivers[item_id] = driver
            else:
                try:
                    driver.close()
                except Exception:
                    pass
            self._notify_locked(
                "interrupted",
                "Download interrupted",
                f"{item.name} was paused. Select Resume to continue.",
                item_id,
            )
            self._save_state_locked()
            log.info("Queue paused %s.", item.name)

    def _remove_active(self, item_id: str, active: _ActiveTransfer) -> None:
        driver = active.driver
        supports_cancel = bool(getattr(driver, "supports_cancel", False))
        cleanup_ok = bool(getattr(driver, "cleanup_on_cancel", False))
        try:
            if supports_cancel:
                driver.cancel()
            driver.close()
        except Exception:
            pass
        with self._lock:
            self._active.pop(item_id, None)
            self._paused_drivers.pop(item_id, None)
            index, item = self._find_locked(item_id)
            if item is None:
                return
            output_path = item.output_path
            delete_setting = self.settings.delete_temp_on_cancel
            if index >= 0:
                self.items.pop(index)
            if cleanup_ok and delete_setting and output_path:
                cleanup_partial_files(output_path, remove_target=True)
            elif not supports_cancel:
                log.info("Removed %s from queue; manager %s may still run.", item.name, active.manager_id)
            self._save_state_locked()

    # ------------------------------------------------------------ paused flags
    def _handle_paused_flags(self) -> None:
        with self._lock:
            ids = list(self._paused_drivers.keys())
        for item_id in ids:
            with self._lock:
                driver = self._paused_drivers.get(item_id)
                index, item = self._find_locked(item_id)
                if driver is None:
                    continue
                if item is None:
                    self._paused_drivers.pop(item_id, None)
                    try:
                        if getattr(driver, "supports_cancel", False):
                            driver.cancel()
                        driver.close()
                    except Exception:
                        pass
                    continue
                remove_flag = item.remove_requested
                cancel_flag = item.cancel_requested
            if not remove_flag and not cancel_flag:
                continue
            with self._lock:
                self._paused_drivers.pop(item_id, None)
            supports_cancel = bool(getattr(driver, "supports_cancel", False))
            cleanup_ok = bool(getattr(driver, "cleanup_on_cancel", False))
            try:
                if supports_cancel:
                    driver.cancel()
                driver.close()
            except Exception:
                pass
            with self._lock:
                index, item = self._find_locked(item_id)
                if item is None:
                    continue
                output_path = item.output_path
                delete_setting = self.settings.delete_temp_on_cancel
                if item.remove_requested:
                    if index >= 0:
                        self.items.pop(index)
                    if cleanup_ok and delete_setting and output_path:
                        cleanup_partial_files(output_path, remove_target=True)
                    self._save_state_locked()
                elif item.cancel_requested:
                    if cleanup_ok and delete_setting and output_path:
                        cleanup_partial_files(output_path, remove_target=True)
                    self._mark_cancelled_locked(item, cleanup=False)

    # ------------------------------------------------------ failure handling
    def _handle_failure_locked(self, item: QueueItem, message: str, *, code: str = "") -> None:
        summary = sanitize_error_text(message or "The download failed.", limit=320)
        kind, temporary, _manual = classify_error(summary, code=code)
        now = time.time()
        item.manager_task_id = ""
        item.speed_mib_s = 0.0
        item.eta_seconds = None
        item.cancel_requested = False
        item.pause_requested = False
        item.error_kind = kind
        item.error = summary
        self._append_note(item, f"Error: {summary}")

        # Expired links: resolve the original link again, within the retry budget.
        if kind == "expired":
            if self.settings.auto_retry and item.retry_count < self.settings.retry_limit:
                item.retry_count += 1
                delay = max(0.05, min(300.0, self.settings.retry_interval_seconds))
                item.status = "Waiting"
                item.next_attempt_at = now + delay
                item.needs_resolve = True
                item.manual_action_required = False
                item.finished_at = None
                item.status_detail = f"Link may be expired. Re-resolving (retry {item.retry_count}/{self.settings.retry_limit})."
                note = (
                    f"Download link was rejected (may be expired). The original link will be resolved "
                    f"again in {delay:g} s. Retry {item.retry_count}/{self.settings.retry_limit}."
                )
                self._append_note(item, note)
                self._notify_locked(
                    "interrupted",
                    "Download interrupted",
                    f"{item.name}: the download link may have expired. Re-resolving; retry {item.retry_count}/{self.settings.retry_limit} in {delay:g} s.",
                    item.id,
                )
                self._save_state_locked()
                return
            tail = " Use Retry to resolve the original link again." if not self.settings.auto_retry else " Retry limit reached."
            item.status = "Failed"
            item.error = sanitize_error_text(summary + tail, limit=440)
            item.error_kind = "expired"
            item.manual_action_required = True
            item.needs_resolve = True
            item.finished_at = now
            item.status_detail = "Failed - download link may be expired"
            self._notify_locked(
                "failed",
                "Download failed - action needed",
                f"{item.name}: {item.error}",
                item.id,
            )
            self._add_history_locked(item, "Failed", item.error)
            self._save_state_locked()
            log.warning("Queue failed (expired link) %s: %s", item.id, item.error)
            return

        if temporary and kind in {"temporary", "rate_limit"}:
            if self.settings.auto_retry and item.retry_count < self.settings.retry_limit:
                item.retry_count += 1
                delay = self.settings.retry_interval_seconds * (2.0 if kind == "rate_limit" else 1.0)
                delay = max(0.05, min(300.0, delay))
                item.status = "Waiting"
                item.next_attempt_at = now + delay
                item.manual_action_required = False
                item.finished_at = None
                item.status_detail = f"Retry {item.retry_count}/{self.settings.retry_limit} in {delay:g} s."
                self._append_note(
                    item,
                    f"Temporary failure: {summary} Retry {item.retry_count}/{self.settings.retry_limit} in {delay:g} s.",
                )
                self._notify_locked(
                    "interrupted",
                    "Download interrupted",
                    f"{item.name}: temporary failure. Retry {item.retry_count}/{self.settings.retry_limit} in {delay:g} s.",
                    item.id,
                )
                self._save_state_locked()
                log.info("Queue scheduled retry %s/%s for %s in %.2f s.", item.retry_count, self.settings.retry_limit, item.id, delay)
                return
            suffix = (
                f" Retry limit reached ({self.settings.retry_limit})."
                if self.settings.auto_retry
                else " Automatic retry is off."
            )
            item.status = "Failed"
            item.error = sanitize_error_text(summary + suffix, limit=440)
            item.error_kind = kind
            item.manual_action_required = True
            item.finished_at = now
            item.status_detail = f"Failed - {_friendly_kind(kind)}"
            self._notify_locked(
                "failed",
                "Download failed - action needed",
                f"{item.name}: {item.error}",
                item.id,
            )
            self._add_history_locked(item, "Failed", item.error)
            self._save_state_locked()
            log.warning("Queue failed %s: %s", item.id, item.error)
            return

        # Permanent, missing-manager, disk, integrity and sign-in failures.
        extra = ""
        if kind == "manager":
            extra = " Fix the manager path or choose another manager, then select Retry."
        elif kind == "disk":
            extra = " Check the download folder and free space, then select Retry."
        elif kind == "integrity":
            extra = " The file did not pass the size check. Select Retry to download it again."
        elif kind == "auth":
            extra = " Sign-in or browser verification is needed. Resolve the link in the Resolve link tab, then add it again."
        item.status = "Failed"
        item.error = sanitize_error_text(summary + extra, limit=460)
        item.error_kind = kind
        item.manual_action_required = True
        item.finished_at = now
        item.needs_resolve = not bool(item.resolved_url) or kind in {"auth", "expired"}
        item.status_detail = f"Failed - {_friendly_kind(kind)}"
        self._notify_locked(
            "failed",
            "Download failed - action needed",
            f"{item.name}: {item.error}",
            item.id,
        )
        self._add_history_locked(item, "Failed", item.error)
        self._save_state_locked()
        log.warning("Queue failed (%s) %s: %s", kind, item.id, item.error)

    # -------------------------------------------------------- queue completion
    def _check_queue_completed_locked(self) -> None:
        if not self.items:
            self._queue_complete_armed = False
            return
        pending = [item for item in self.items if item.status in {"Waiting", "Resolving", "Downloading", "Paused"}]
        if pending:
            self._queue_complete_armed = True
            return
        if not self._queue_complete_armed:
            return
        self._queue_complete_armed = False
        completed = sum(1 for item in self.items if item.status == "Completed")
        failed = sum(1 for item in self.items if item.status == "Failed")
        cancelled = sum(1 for item in self.items if item.status == "Cancelled")
        self._notify_locked(
            "queue_completed",
            "Queue completed",
            f"{completed} completed, {failed} failed, {cancelled} cancelled.",
            "",
        )
        self._save_notifications_locked()

    # ---------------------------------------------------------- shutdown work
    def _shutdown_cleanup_locked(self) -> None:
        self._shutdown_done = True
        for item_id, active in list(self._active.items()):
            driver = active.driver
            _, item = self._find_locked(item_id)
            supports_pause = bool(getattr(driver, "supports_pause", False))
            try:
                if supports_pause:
                    driver.pause()
                else:
                    driver.close()
            except Exception:
                try:
                    driver.close()
                except Exception:
                    pass
            if item is not None and item.status == "Downloading":
                item.status = "Paused"
                item.speed_mib_s = 0.0
                item.eta_seconds = None
                item.pause_requested = False
                item.cancel_requested = False
                item.remove_requested = False
                task_id = str(getattr(driver, "task_id", "") or "")
                if task_id:
                    item.manager_task_id = task_id
                name = MANAGER_NAMES.get(item.manager_id, item.manager_id)
                if supports_pause:
                    item.status_detail = "Interrupted when the app closed."
                    self._append_note(
                        item,
                        "Paused when the app closed. Partial files are kept; select Resume to continue.",
                    )
                else:
                    item.status_detail = "Interrupted when the app closed."
                    self._append_note(
                        item,
                        f"The app closed while {name} was handling this download. The manager task may still run; select Resume to continue tracking or Retry to send it again.",
                    )
        self._active.clear()
        for item_id, driver in list(self._paused_drivers.items()):
            try:
                driver.close()
            except Exception:
                pass
            _, item = self._find_locked(item_id)
            if item is not None and item.status == "Paused":
                task_id = str(getattr(driver, "task_id", "") or "")
                if task_id:
                    item.manager_task_id = task_id
                item.status_detail = "Paused when the app closed."
                self._append_note(
                    item,
                    "Paused when the app closed. Select Resume to continue the same manager task.",
                )
        self._paused_drivers.clear()
        for item in self.items:
            if item.status == "Resolving":
                item.status = "Waiting"
                item.needs_resolve = True
                item.status_detail = "Interrupted while resolving."
                self._append_note(item, "Interrupted while resolving. The link will be resolved again.")
            item.pause_requested = False
            item.cancel_requested = False
            item.remove_requested = False
            item.speed_mib_s = 0.0
            item.eta_seconds = None
        self._save_state_locked()
