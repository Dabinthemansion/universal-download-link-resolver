"""Data types and small helpers for the Smart Download Queue."""

from __future__ import annotations

import copy
import math
import os
import stat
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .download_managers import get_manager, manager_ids
from .download_managers.base import ManagerError, sanitize_filename

QUEUE_STATUSES = (
    "Waiting",
    "Resolving",
    "Downloading",
    "Paused",
    "Completed",
    "Failed",
    "Cancelled",
)
ACTIVE_STATUSES = {"Resolving", "Downloading"}
PENDING_STATUSES = {"Waiting", "Resolving", "Downloading"}
TERMINAL_STATUSES = {"Completed", "Failed", "Cancelled"}
PRIORITY_ORDER = ("High", "Normal", "Low")
PRIORITY_RANK = {"High": 0, "Normal": 1, "Low": 2}
AUTO_MANAGER = "auto"
ROUTING_PREFERENCES = ("balanced", "speed", "resume")
MANAGER_ORDER = tuple(
    manager_id
    for manager_id in manager_ids()
    if get_manager(manager_id).capabilities.handoff
)
MANAGER_NAMES = {
    manager_id: get_manager(manager_id).name for manager_id in MANAGER_ORDER
}
# Managers whose external program receives the URL and never reports progress
# or completion through this app. The queue keeps their planned output paths
# reserved after a cancel or failure while the item stays listed.
UNTRACKED_MANAGERS = frozenset(
    {
        "fdm",
        "gopeed",
        "abdm",
        "rayburst",
        "brisk",
        "plexo",
        "varia",
        "surge",
        "cyberdrop",
    }
)
NOTIFICATION_KINDS = (
    "started",
    "completed",
    "failed",
    "interrupted",
    "resumed",
    "queue_completed",
)
NOTIFICATION_LABELS = {
    "started": "Download started",
    "completed": "Download completed",
    "failed": "Download failed",
    "interrupted": "Download interrupted",
    "resumed": "Download resumed",
    "queue_completed": "Queue completed",
}
HISTORY_LIMIT = 100
NOTIFICATION_LIMIT = 60
MAX_QUEUE_ITEMS = 500
SPEED_LIMIT_OPTIONS_KIB = (0, 256, 512, 1024, 2048, 4096, 8192, 16384)
SPEED_LIMIT_MAX_KIB = 1_048_576


class QueueError(Exception):
    """A user-facing queue configuration or storage error."""

    def __init__(self, message: str, *, hint: str | None = None, code: str = "queue_error"):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.code = code


def default_download_dir() -> str:
    downloads = Path.home() / "Downloads"
    return str(downloads if downloads.is_dir() else Path.home())


def overall_progress_display(progress: float, *, total: int, completed: int) -> tuple[float, str]:
    """Return the bar fraction and label for the queue-wide progress.

    Only a queue whose items are all completed shows 100%. Other queues are
    capped at 99%, so a failed or running item never looks finished.
    """
    value = max(0.0, min(100.0, float(progress or 0.0)))
    if total > 0 and completed >= total:
        return 1.0, "100%"
    value = min(value, 99.0)
    return value / 100.0, f"{int(value)}%"


def sanitize_speed_limit_kib(value: object) -> int:
    """Return a bounded speed limit in KiB/s; 0 means unlimited."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(number) or number <= 0:
        return 0
    return max(0, min(SPEED_LIMIT_MAX_KIB, int(number)))


def format_speed_limit_kib(value: int | float | None) -> str:
    """Format a KiB/s limit for the interface."""
    limit = sanitize_speed_limit_kib(value)
    if limit <= 0:
        return "Unlimited"
    if limit >= 1024:
        mib = limit / 1024.0
        if abs(mib - round(mib)) < 0.005:
            return f"{int(round(mib))} MiB/s"
        return f"{mib:.2f} MiB/s"
    return f"{limit} KiB/s"


@dataclass
class QueueSettings:
    download_dir: str = field(default_factory=default_download_dir)
    max_simultaneous: int = 2
    connections_per_download: int = 4
    mode: str = "parallel"
    max_per_host: int = 1
    auto_retry: bool = True
    retry_limit: int = 2
    retry_interval_seconds: float = 10.0
    organize_by_provider: bool = False
    delete_temp_on_cancel: bool = True
    default_manager: str = AUTO_MANAGER
    routing_preference: str = "balanced"
    global_speed_limit_kib: int = 0
    manager_speed_limits_kib: dict[str, int] = field(default_factory=dict)
    notify_started: bool = True
    notify_completed: bool = True
    notify_failed: bool = True
    notify_interrupted: bool = True
    notify_resumed: bool = True
    notify_queue_completed: bool = True
    theme: str = "light"

    @property
    def effective_concurrency(self) -> int:
        if self.mode == "sequential":
            return 1
        return max(1, int(self.max_simultaneous))

    def notify_enabled(self, kind: str) -> bool:
        return bool(getattr(self, f"notify_{kind}", True))


@dataclass
class QueueItem:
    id: str
    name: str
    filename: str
    original_url: str
    resolved_url: str = ""
    provider: str = ""
    host: str = ""
    manager_id: str = "aria2"
    size_bytes: int | None = None
    downloaded_bytes: int = 0
    speed_mib_s: float = 0.0
    peak_speed_mib_s: float = 0.0
    attempt_start_bytes: int = 0
    eta_seconds: float | None = None
    status: str = "Waiting"
    priority: str = "Normal"
    error: str = ""
    error_kind: str = ""
    manual_action_required: bool = False
    notes: list[str] = field(default_factory=list)
    attempts: int = 0
    retry_count: int = 0
    next_attempt_at: float = 0.0
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    target_dir: str = ""
    output_path: str = ""
    source_filename: str = ""
    tracking: bool = True
    status_detail: str = ""
    needs_resolve: bool = True
    manager_task_id: str = ""
    pause_requested: bool = False
    cancel_requested: bool = False
    remove_requested: bool = False

    @property
    def progress_percent(self) -> float | None:
        if self.status == "Completed":
            return 100.0
        if self.size_bytes and self.size_bytes > 0:
            return max(0.0, min(99.9, self.downloaded_bytes / self.size_bytes * 100.0))
        return None

    def clone(self) -> "QueueItem":
        item = copy.copy(self)
        item.notes = list(self.notes)
        return item

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "filename": self.filename,
            "original_url": self.original_url,
            "resolved_url": self.resolved_url,
            "provider": self.provider,
            "host": self.host,
            "manager_id": self.manager_id,
            "size_bytes": self.size_bytes,
            "downloaded_bytes": self.downloaded_bytes,
            "speed_mib_s": self.speed_mib_s,
            "peak_speed_mib_s": self.peak_speed_mib_s,
            "attempt_start_bytes": self.attempt_start_bytes,
            "eta_seconds": self.eta_seconds,
            "status": self.status,
            "priority": self.priority,
            "error": self.error,
            "error_kind": self.error_kind,
            "manual_action_required": self.manual_action_required,
            "notes": list(self.notes),
            "attempts": self.attempts,
            "retry_count": self.retry_count,
            "next_attempt_at": self.next_attempt_at,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "target_dir": self.target_dir,
            "output_path": self.output_path,
            "source_filename": self.source_filename,
            "tracking": self.tracking,
            "status_detail": self.status_detail,
            "needs_resolve": self.needs_resolve,
            "manager_task_id": self.manager_task_id,
            "progress_percent": self.progress_percent,
        }

    @classmethod
    def from_dict(cls, data: object) -> "QueueItem":
        raw = data if isinstance(data, dict) else {}
        item_id = str(raw.get("id") or "").strip()
        if not item_id:
            item_id = uuid.uuid4().hex[:12]

        def text(key: str, default: str = "") -> str:
            value = raw.get(key, default)
            return str(value) if value is not None else default

        def integer(key: str) -> int | None:
            value = raw.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            return int(value)

        def number(key: str, default: float = 0.0) -> float:
            value = raw.get(key, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return default
            return float(value)

        def optional_number(key: str) -> float | None:
            value = raw.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            return float(value)

        status = text("status", "Waiting")
        if status not in QUEUE_STATUSES:
            status = "Waiting"
        priority = text("priority", "Normal")
        if priority not in PRIORITY_ORDER:
            priority = "Normal"
        manager_id = text("manager_id", "aria2").lower()
        if manager_id not in MANAGER_NAMES:
            manager_id = "aria2"
        notes_raw = raw.get("notes")
        notes = [str(item) for item in notes_raw][:30] if isinstance(notes_raw, list) else []
        size = integer("size_bytes")
        if size is not None and size < 0:
            size = None
        item = cls(
            id=item_id,
            name=text("name") or "Download",
            filename=text("filename") or "download.bin",
            original_url=text("original_url"),
            resolved_url=text("resolved_url"),
            provider=text("provider"),
            host=text("host"),
            manager_id=manager_id,
            size_bytes=size,
            downloaded_bytes=max(0, integer("downloaded_bytes") or 0),
            speed_mib_s=0.0,
            peak_speed_mib_s=max(0.0, min(100000.0, number("peak_speed_mib_s", 0.0))),
            attempt_start_bytes=max(0, integer("attempt_start_bytes") or 0),
            eta_seconds=None,
            status=status,
            priority=priority,
            error=text("error")[:500],
            error_kind=text("error_kind"),
            manual_action_required=bool(raw.get("manual_action_required", False)),
            notes=notes,
            attempts=max(0, integer("attempts") or 0),
            retry_count=max(0, integer("retry_count") or 0),
            next_attempt_at=max(0.0, number("next_attempt_at", 0.0)),
            created_at=number("created_at", time.time()) or time.time(),
            started_at=optional_number("started_at"),
            finished_at=optional_number("finished_at"),
            target_dir=text("target_dir"),
            output_path=text("output_path"),
            source_filename=text("source_filename"),
            tracking=bool(raw.get("tracking", True)),
            status_detail=text("status_detail"),
            needs_resolve=bool(raw.get("needs_resolve", not bool(raw.get("resolved_url")))),
            manager_task_id=text("manager_task_id"),
        )
        return item


@dataclass
class Notification:
    id: str
    kind: str
    title: str
    message: str
    item_id: str = ""
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "message": self.message,
            "item_id": self.item_id,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, data: object) -> "Notification | None":
        raw = data if isinstance(data, dict) else {}
        kind = str(raw.get("kind") or "")
        title = str(raw.get("title") or "")
        if kind not in NOTIFICATION_KINDS or not title:
            return None
        return cls(
            id=str(raw.get("id") or uuid.uuid4().hex[:12]),
            kind=kind,
            title=title[:140],
            message=str(raw.get("message") or "")[:500],
            item_id=str(raw.get("item_id") or ""),
            created_at=float(raw.get("created_at") or time.time()),
        )


@dataclass
class HistoryEntry:
    id: str
    item_id: str
    name: str
    filename: str
    provider: str
    host: str
    manager_id: str
    size_bytes: int | None
    status: str
    error: str = ""
    output_path: str = ""
    attempts: int = 0
    finished_at: float = field(default_factory=time.time)
    started_at: float | None = None
    duration_seconds: float | None = None
    average_speed_mib_s: float | None = None
    peak_speed_mib_s: float | None = None
    url_hash: str = ""
    sha256: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "item_id": self.item_id,
            "name": self.name,
            "filename": self.filename,
            "provider": self.provider,
            "host": self.host,
            "manager_id": self.manager_id,
            "size_bytes": self.size_bytes,
            "status": self.status,
            "error": self.error,
            "output_path": self.output_path,
            "attempts": self.attempts,
            "finished_at": self.finished_at,
            "started_at": self.started_at,
            "duration_seconds": self.duration_seconds,
            "average_speed_mib_s": self.average_speed_mib_s,
            "peak_speed_mib_s": self.peak_speed_mib_s,
            "url_hash": self.url_hash,
            "sha256": self.sha256,
        }

    @classmethod
    def from_dict(cls, data: object) -> "HistoryEntry | None":
        raw = data if isinstance(data, dict) else {}
        item_id = str(raw.get("item_id") or "")
        name = str(raw.get("name") or "")
        if not item_id and not name:
            return None
        status = str(raw.get("status") or "")
        if status not in {"Completed", "Failed", "Cancelled"}:
            status = "Failed"
        size = raw.get("size_bytes")
        if isinstance(size, bool) or not isinstance(size, (int, float)):
            size = None

        def positive_number(key: str, cap: float | None = None) -> float | None:
            value = raw.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            number = float(value)
            if not math.isfinite(number) or number <= 0:
                return None
            if cap is not None:
                number = min(number, cap)
            return number

        finished = raw.get("finished_at")
        if isinstance(finished, bool) or not isinstance(finished, (int, float)):
            finished_at = time.time()
        else:
            finished_at = float(finished) if math.isfinite(float(finished)) else time.time()
        return cls(
            id=str(raw.get("id") or uuid.uuid4().hex[:12]),
            item_id=item_id,
            name=name[:200],
            filename=str(raw.get("filename") or "")[:220],
            provider=str(raw.get("provider") or "")[:120],
            host=str(raw.get("host") or "")[:160],
            manager_id=str(raw.get("manager_id") or "")[:30],
            size_bytes=int(size) if size is not None else None,
            status=status,
            error=str(raw.get("error") or "")[:400],
            output_path=str(raw.get("output_path") or ""),
            attempts=max(0, int(raw.get("attempts") or 0)) if isinstance(raw.get("attempts"), (int, float)) else 0,
            finished_at=finished_at,
            started_at=positive_number("started_at"),
            duration_seconds=positive_number("duration_seconds"),
            average_speed_mib_s=positive_number("average_speed_mib_s", 100000.0),
            peak_speed_mib_s=positive_number("peak_speed_mib_s", 100000.0),
            url_hash=valid_sha256_field(raw.get("url_hash")),
            sha256=valid_sha256_field(raw.get("sha256")),
        )


def valid_sha256_field(value: object) -> str:
    text = str(value or "").strip().lower()
    if len(text) != 64:
        return ""
    try:
        int(text, 16)
    except ValueError:
        return ""
    return text


@dataclass
class QueueView:
    items: list[QueueItem]
    settings: QueueSettings
    history: list[HistoryEntry]
    notifications: list[Notification]
    active_count: int = 0
    waiting_count: int = 0
    paused_count: int = 0
    completed_count: int = 0
    failed_count: int = 0
    cancelled_count: int = 0
    resolving_count: int = 0
    overall_progress: float = 0.0
    overall_speed_mib_s: float = 0.0
    overall_eta_seconds: float | None = None

    @property
    def total_count(self) -> int:
        return len(self.items)


def safe_filename(value: str, fallback: str = "download.bin") -> str:
    """Sanitize a download filename without path parts."""
    try:
        return sanitize_filename(value)
    except ManagerError:
        try:
            return sanitize_filename(fallback)
        except ManagerError:
            return "download.bin"


def sanitize_provider_folder(provider: str) -> str:
    text = (provider or "Other sites").strip() or "Other sites"
    cleaned = "".join(
        "_" if (ch in '<>:"/\\|?*' or ord(ch) < 32 or ord(ch) == 127) else ch
        for ch in text
    ).strip(" .")
    return cleaned[:60] or "Other sites"


def validate_download_directory(path: str | os.PathLike[str]) -> Path:
    """Create and validate a download destination directory."""
    raw = str(path or "").strip()
    if not raw:
        raise QueueError(
            "Choose a download folder first.",
            hint="Set the download folder in Queue settings.",
            code="bad_directory",
        )
    try:
        directory = Path(raw).expanduser().resolve()
        directory.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as exc:
        raise QueueError(
            "The download folder could not be created or opened.",
            hint="Choose a folder that you can write to, then try again.",
            code="bad_directory",
        ) from exc
    if not directory.is_dir():
        raise QueueError(
            "The download folder is not a directory.",
            hint="Choose another folder, then try again.",
            code="bad_directory",
        )
    # Confirm the directory is writable without leaving a file behind.
    probe = directory / f".ulr_write_test_{uuid.uuid4().hex[:8]}"
    try:
        with probe.open("wb") as handle:
            handle.write(b"")
        probe.unlink(missing_ok=True)
    except OSError as exc:
        raise QueueError(
            "The download folder is not writable.",
            hint="Choose another folder, or fix its permissions, then try again.",
            code="bad_directory",
        ) from exc
    return directory


def unique_output_path(
    directory: Path,
    filename: str,
    *,
    reserved: Iterable[str] = (),
) -> tuple[Path, str, bool]:
    """Return a non-existing output path inside *directory*.

    The function never overwrites an existing file. A duplicate name becomes
    ``name (1).ext``, ``name (2).ext`` and so on.
    """
    root = directory.resolve()
    safe = safe_filename(filename)
    path = Path(safe)
    stem = path.stem or "download"
    suffix = path.suffix
    reserved_keys = {os.path.normcase(str(Path(item))) for item in reserved if item}
    for index in range(0, 10000):
        candidate_name = safe if index == 0 else f"{stem} ({index}){suffix}"
        candidate = root / candidate_name
        try:
            resolved = candidate.resolve(strict=False)
            resolved.relative_to(root)
        except (OSError, ValueError):
            continue
        key = os.path.normcase(str(resolved))
        if key in reserved_keys:
            continue
        try:
            if candidate.exists():
                continue
        except OSError:
            continue
        return candidate, candidate_name, index > 0
    raise QueueError(
        "A unique filename could not be created for this download.",
        hint="Remove old files or choose another download folder.",
        code="duplicate_filename",
    )


def cleanup_partial_files(output_path: str | os.PathLike[str] | None, *, remove_target: bool = False) -> list[str]:
    """Remove safe partial/control files for *output_path*.

    Completed target files are kept unless *remove_target* is true. Files that
    do not belong to the target name are never touched.
    """
    if not output_path:
        return []
    target = Path(output_path)
    removed: list[str] = []
    suffixes = (
        ".part",
        ".tmp",
        ".download",
        ".crdownload",
        ".partial",
        ".downloading",
        ".filepart",
        ".aria2",
    )
    candidates: list[Path] = []
    for suffix in suffixes:
        candidates.append(Path(str(target) + suffix))
    seen: set[str] = set()
    for candidate in candidates:
        key = os.path.normcase(str(candidate))
        if key in seen:
            continue
        seen.add(key)
        try:
            if candidate.is_file():
                candidate.unlink()
                removed.append(str(candidate))
        except OSError:
            continue
    if remove_target:
        try:
            if target.is_file():
                target.unlink()
                removed.append(str(target))
        except OSError:
            pass
    return removed


def format_size(value: int | None) -> str:
    if value is None:
        return "Unknown size"
    size = float(max(0, value))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            if unit == "B":
                return f"{int(size)} B"
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{value} B"


def format_speed(value: float | None) -> str:
    if value is None or value <= 0:
        return "0.00 MiB/s"
    if value >= 1.0:
        return f"{value:.2f} MiB/s"
    return f"{value * 1024:.0f} KiB/s"


def format_eta(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "—"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} s"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {sec:02d} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes:02d} min"


def format_time(timestamp: float | None) -> str:
    if not timestamp:
        return "—"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(timestamp))
