"""Queue worker loop: scheduling, starts, retries and shutdown cleanup.

``QueueWorkerMixin`` owns the background thread that schedules queue items,
starts downloads through the queue drivers, retries temporary failures and
cleans up when the app closes. Active-transfer tracking and outcomes live in
``QueueActiveMixin`` ("queue_active.py"). It is mixed into
``queue_engine.DownloadQueue``.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from pathlib import Path

from .child_env import clean_child_environment
from .download_managers import ManagerError, get_manager_info
from .download_managers.base import sanitize_error_text, validate_download_url
from .download_managers.rules import (
    manager_cleans_partials,
    manager_keeps_output_reserved,
    manager_planned_path_note,
    manager_supports_queue_pause,
    manager_supports_speed_limit,
)
from .queue_active import QueueActiveMixin, _ActiveTransfer
from .queue_errors import classify_error, friendly_kind
from .queue_models import (
    MANAGER_NAMES,
    PRIORITY_RANK,
    QueueError,
    QueueItem,
    QueueSettings,
    cleanup_partial_files,
    format_speed_limit_kib,
    sanitize_provider_folder,
    sanitize_speed_limit_kib,
    unique_output_path,
    validate_download_directory,
)
from .resolver import redact_url

# Keep the engine logger name so existing log filters and tests see the same records.
log = logging.getLogger("vikingfile_resolver.queue_engine")


class QueueWorkerMixin(QueueActiveMixin):
    """Run the queue worker: schedule, start, retry and clean up."""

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
                    self._settle_unstarted_locked(start_id)
                    self._start_done.notify_all()
                self._wake.set()

    def _settle_unstarted_locked(self, item_id: str) -> None:
        """Apply remove or cancel requests that arrived while an item was starting.

        ``remove_item`` and ``cancel_item`` only flag an item that is in
        ``_starting_ids``. When the start attempt then stops early, the item
        would stay listed with pending flags; settle those flags here.
        """
        if item_id in self._active or item_id in self._paused_drivers:
            return
        index, item = self._find_locked(item_id)
        if item is None:
            return
        if item.remove_requested:
            if index >= 0:
                self.items.pop(index)
            if item.status != "Completed":
                self._cleanup_owned_partials_locked(
                    item, remove_target=item.status in {"Failed", "Paused", "Cancelled"}
                )
            self._save_state_locked()
            self._check_queue_completed_locked()
        elif item.cancel_requested and item.status in {"Waiting", "Resolving", "Paused"}:
            self._mark_cancelled_locked(item, cleanup=True)

    def _reserved_outputs_locked(self, exclude_id: str) -> set[str]:
        reserved: set[str] = set()
        for other in self.items:
            if other.id == exclude_id or not other.output_path:
                continue
            if other.status in {"Waiting", "Resolving", "Downloading", "Paused", "Completed"}:
                reserved.add(other.output_path)
            elif (
                manager_keeps_output_reserved(other.manager_id)
                and other.status in {"Failed", "Cancelled"}
            ):
                # External and untracked managers may still be writing their
                # own file. Keep the planned path reserved while it is listed.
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
        return manager_supports_speed_limit(manager_id)

    def _speed_limit_for_new_locked(self, manager_id: str) -> int:
        """Return the per-task speed limit in KiB/s for a new start.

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
                    if (
                        current is None
                        or current.remove_requested
                        or current.cancel_requested
                        or current.status != "Waiting"
                    ):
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
                    if (
                        current is None
                        or current.remove_requested
                        or current.cancel_requested
                        or current.status != "Waiting"
                    ):
                        return
                    target_dir, output_path, _renamed = self._prepare_output_locked(current, base_dir)
                    filename = current.filename
                    existing_task_id = current.manager_task_id
                    path_note = manager_planned_path_note(manager_id)
                    if path_note:
                        self._append_note(current, path_note)
                    speed_limit_kib = self._speed_limit_for_new_locked(manager_id)
                    if speed_limit_kib > 0:
                        limited_name = MANAGER_NAMES.get(manager_id, manager_id)
                        self._append_note(
                            current,
                            f"Speed limit {format_speed_limit_kib(speed_limit_kib)} applied by {limited_name} when this download started.",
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
                if (
                    current is None
                    or current.remove_requested
                    or current.cancel_requested
                    or current.status != "Waiting"
                ):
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
                # Queue drivers get this flag from the shared rules table in
                # create_queue_driver(), so new managers cannot miss it.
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
                manager_id = item.manager_id
            if not remove_flag and not cancel_flag:
                continue
            with self._lock:
                self._paused_drivers.pop(item_id, None)
            supports_cancel = bool(getattr(driver, "supports_cancel", False))
            cleanup_ok = manager_cleans_partials(manager_id)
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
            item.status_detail = f"Failed - {friendly_kind(kind)}"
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
        item.status_detail = f"Failed - {friendly_kind(kind)}"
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
            manager_id = item.manager_id if item is not None else active.manager_id
            supports_pause = manager_supports_queue_pause(manager_id)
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
