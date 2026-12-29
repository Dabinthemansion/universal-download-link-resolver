"""Queue engine: state, public API, persistence and notifications.

The engine owns all queue state. Worker threads never call Tk; the UI reads
copies through ``snapshot()`` on the Tk main loop. The background worker,
retries and shutdown cleanup live in ``QueueWorkerMixin`` ("queue_worker.py"),
active-transfer tracking and outcomes live in ``QueueActiveMixin``
("queue_active.py"), link resolution lives in ``QueueResolverMixin``
("queue_resolver.py") and failure classification lives in ``queue_errors.py``.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence
from urllib.parse import urlparse

from .download_managers import ManagerError
from .download_managers.base import sanitize_error_text, validate_download_url
from .download_managers.rules import (
    DEFAULT_QUEUE_MANAGER,
    manager_cleans_partials,
    manager_queue_pause_keeps_task,
    manager_supports_queue_pause,
)
from .duplicates import (
    DuplicateFinding,
    DuplicateReport,
    find_duplicates,
    url_fingerprint,
)
from .host_health import HostHealthReport, HostHealthStore
from .models import ContentKind, ResolveResult, ResolveState
from .queue_active import _ActiveTransfer
from .queue_drivers import create_queue_driver
from .queue_errors import classify_error as classify_error, clean_queue_urls  # noqa: F401 - classify_error re-exported for callers
from .queue_models import (
    AUTO_MANAGER,
    HISTORY_LIMIT,
    MANAGER_NAMES,
    MANAGER_ORDER,
    MAX_QUEUE_ITEMS,
    NOTIFICATION_KINDS,
    NOTIFICATION_LIMIT,
    PRIORITY_ORDER,
    QueueError,
    QueueItem,
    QueueSettings,
    QueueView,
    HistoryEntry,
    Notification,
    cleanup_partial_files,
    safe_filename,
    validate_download_directory,
)
from .queue_resolver import QueueResolverMixin
from .queue_store import QueueStore, _sanitize_settings
from .queue_worker import QueueWorkerMixin
from .resolver import Resolver
from .routing import recommend_manager

log = logging.getLogger(__name__)

# How long one manager detection result is shared by every panel. Manual path
# changes and forced refreshes clear the cache before this time runs out.
MANAGER_DETECTION_TTL_S = 1.0


def _normalize_manual_paths(paths: Mapping[str, str] | None) -> dict[str, str]:
    """Return lower-case manager keys with empty paths dropped."""
    return {
        str(key).lower(): str(value)
        for key, value in dict(paths or {}).items()
        if value
    }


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


class DownloadQueue(QueueWorkerMixin, QueueResolverMixin):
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
        self._start_done = threading.Condition(self._lock)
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
        # One manager detection cache shared by the Overview, Managers, Queue
        # and Benchmark panels: (paths key, detected at, infos).
        self._manager_cache: tuple[tuple[tuple[str, str], ...], float, list[object]] | None = None
        self._benchmark_history_provider = benchmark_history_provider
        self.env = dict(os.environ if env is None else env)
        self.use_registry = bool(use_registry)
        self.manual_paths: dict[str, str] = _normalize_manual_paths(manual_paths)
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
        normalized = _normalize_manual_paths(paths)
        with self._lock:
            if normalized != self.manual_paths:
                self.manual_paths = normalized
                # Program paths changed: the shared detection result is stale.
                self._manager_cache = None
        self._wake.set()

    def available_managers(
        self,
        *,
        manual_paths: Mapping[str, str] | None = None,
        force: bool = False,
    ) -> list[object]:
        """Detect managers once and share the result with every panel.

        ``manual_paths`` overrides the engine's program paths for this call
        (the Benchmark page passes its edited entries). The cache is cleared
        by ``set_manual_paths()`` when the paths change and by ``force=True``
        for the explicit refresh buttons.
        """
        from .download_managers import list_manager_info

        if manual_paths is None:
            with self._lock:
                paths = dict(self.manual_paths)
        else:
            paths = _normalize_manual_paths(manual_paths)
        key = tuple(sorted(paths.items()))
        with self._lock:
            if force:
                self._manager_cache = None
            else:
                cache = self._manager_cache
                if (
                    cache is not None
                    and cache[0] == key
                    and time.monotonic() - cache[1] < MANAGER_DETECTION_TTL_S
                ):
                    return list(cache[2])
        try:
            infos = list_manager_info(
                manual_paths=paths,
                env=self.env,
                use_registry=self.use_registry,
            )
        except Exception:
            log.exception("Queue manager detection failed")
            return []
        with self._lock:
            self._manager_cache = (key, time.monotonic(), list(infos))
        return infos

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
        default_name = MANAGER_NAMES.get(DEFAULT_QUEUE_MANAGER, DEFAULT_QUEUE_MANAGER)
        return (
            DEFAULT_QUEUE_MANAGER,
            f"Auto routing found no ready download manager. Queued for {default_name}; "
            "set a program path or select a manager.",
        )

    # ---------------------------------------------------------------- adding
    def check_duplicates(self, urls: str | list[str] | tuple[str, ...]) -> DuplicateReport:
        """Check links against duplicates, the queue and completed history."""
        checked = clean_queue_urls(urls)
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
        checked = clean_queue_urls(urls)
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
        if (
            result is None
            or result.state is not ResolveState.READY
            or result.kind is not ContentKind.FILE
            or not result.final_url
        ):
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
                if driver is None or not manager_supports_queue_pause(item.manager_id):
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
                    if driver is not None and manager_supports_queue_pause(item.manager_id):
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
        starting = False
        with self._lock:
            index, item = self._find_locked(item_id)
            if item is None:
                return None
            if item_id in self._active or item_id in self._paused_drivers or item_id in self._starting_ids:
                item.remove_requested = True
                item.cancel_requested = True
                removed_active = True
                starting = item_id in self._starting_ids and item_id not in self._active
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
        if starting:
            # A start attempt that has not launched a driver settles this request;
            # wait briefly so removing a waiting item is visible when this returns.
            with self._start_done:
                self._start_done.wait_for(
                    lambda: item_id not in self._starting_ids or item_id in self._active,
                    timeout=0.5,
                )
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
        if not manager_cleans_partials(item.manager_id):
            return
        if manager_queue_pause_keeps_task(item.manager_id) and item.manager_task_id:
            # The paused task still exists in the manager; keep its partial file.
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
            if manager_queue_pause_keeps_task(item.manager_id) and item.manager_task_id:
                name = MANAGER_NAMES.get(item.manager_id, item.manager_id)
                self._append_note(
                    item,
                    f"The paused {name} task may still be listed in {name}; remove it there if needed.",
                )
        item.manager_task_id = ""
        self._append_note(item, "Cancelled by user.")
        self._add_history_locked(item, "Cancelled", item.error)
        self._save_state_locked()
        self._check_queue_completed_locked()
