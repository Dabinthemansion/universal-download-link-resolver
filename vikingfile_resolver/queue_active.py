"""Queue active-transfer tracking and download outcomes for ``DownloadQueue``.

``QueueActiveMixin`` polls each active driver, updates progress, speed and ETA,
and completes, fails, cancels, pauses or removes active transfers. It also owns
``_ActiveTransfer``, the in-memory record of a running transfer. It is mixed
into ``queue_engine.DownloadQueue`` through ``QueueWorkerMixin``.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from .download_managers import ManagerError
from .download_managers.base import measure_downloaded_bytes, sanitize_error_text
from .download_managers.rules import (
    manager_cleans_partials,
    manager_queue_pause_keeps_task,
    manager_supports_queue_pause,
)
from .duplicates import hash_file_sha256
from .queue_models import MANAGER_NAMES, cleanup_partial_files

# Keep the engine logger name so existing log filters and tests see the same records.
log = logging.getLogger("vikingfile_resolver.queue_engine")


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


class QueueActiveMixin:
    """Track active transfers and apply their completion or failure outcomes.

    Host interface (provided by ``queue_engine.DownloadQueue``): ``_lock``,
    ``items``, ``settings``, ``stable_seconds``, ``full_grace_seconds``,
    ``preallocated_stable_seconds``, ``stall_timeout``, ``_active``,
    ``_paused_drivers``, ``_find_locked()``, ``_append_note()``,
    ``_sync_driver_notes_locked()``, ``_notify_locked()``, ``_save_state_locked()``,
    ``_mark_cancelled_locked()``, ``_handle_failure_locked()``,
    ``_add_completed_history_locked()`` and ``_check_queue_completed_locked()``.
    """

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
        cleanup_ok = manager_cleans_partials(manager_id)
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
        supports_pause = manager_supports_queue_pause(active.manager_id)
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
            if manager_queue_pause_keeps_task(item.manager_id):
                try:
                    name = MANAGER_NAMES.get(item.manager_id, item.manager_id)
                    driver.add_note(f"Paused in {name}. Resume continues the same task.")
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
        manager_id = active.manager_id
        supports_cancel = bool(getattr(driver, "supports_cancel", False))
        cleanup_ok = manager_cleans_partials(manager_id)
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
                log.info("Removed %s from queue; manager %s may still run.", item.name, manager_id)
            self._save_state_locked()
