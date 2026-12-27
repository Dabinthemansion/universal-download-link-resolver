"""Focused tests for the split queue engine mixins: active, resolver and worker logic."""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from vikingfile_resolver.download_managers import ManagerError
from vikingfile_resolver.models import ContentKind, ResolveResult, ResolveState
from vikingfile_resolver.queue_active import QueueActiveMixin
from vikingfile_resolver.queue_engine import DownloadQueue
from vikingfile_resolver.queue_models import QueueItem, QueueSettings, format_size
from vikingfile_resolver.queue_store import QueueStore
from vikingfile_resolver.queue_worker import QueueWorkerMixin, _ActiveTransfer


def ready_result(
    input_url: str = "https://host.test/share/abc",
    final_url: str = "https://cdn.test/files/file.bin?token=secret",
    *,
    filename: str = "file.bin",
    size: int | None = 256,
    provider: str = "TestHost",
    host: str = "host.test",
) -> ResolveResult:
    return ResolveResult(
        input_url=input_url,
        final_url=final_url,
        status=200,
        reason="OK",
        kind=ContentKind.FILE,
        state=ResolveState.READY,
        filename=filename,
        size_bytes=size,
        size_display=format_size(size),
        provider_name=provider,
        host=host,
        message="Direct file link ready.",
    )


class QueueMixinTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-queue-mixins-")
        self.root = Path(self._temp.name)
        self.downloads = self.root / "downloads"
        self.downloads.mkdir()
        self.store = QueueStore(self.root / "queue")
        self._counter = 0
        self.store.save_settings(
            {
                "download_dir": str(self.downloads),
                "retry_interval_seconds": 10,
                "retry_limit": 2,
            }
        )
        self.engine = DownloadQueue(
            self.store,
            autostart=False,
            env={"PATH": os.environ.get("PATH", "")},
            use_registry=False,
        )

    def tearDown(self) -> None:
        try:
            self.engine.shutdown(timeout=5)
        except Exception:
            pass
        self._temp.cleanup()

    def add_item(self, **overrides: object) -> QueueItem:
        self._counter += 1
        index = self._counter
        item = self.engine.add_resolved(
            ready_result(
                input_url=str(overrides.pop("input_url", f"https://host.test/share/item-{index}")),
                final_url=str(overrides.pop("final_url", f"https://cdn.test/files/item-{index}.bin")),
                filename=str(overrides.pop("filename", f"item-{index}.bin")),
            ),
            manager_id=str(overrides.pop("manager_id", "aria2")),
        )
        stored = next(entry for entry in self.engine.items if entry.id == item.id)
        for key, value in overrides.items():
            setattr(stored, key, value)
        return stored

    def notification_kinds(self) -> list[str]:
        return [notification.kind for notification in self.engine.notifications]

    def notifications_of(self, kind: str) -> list:
        return [notification for notification in self.engine.notifications if notification.kind == kind]

    def history_statuses(self) -> list[str]:
        return [entry.status for entry in self.engine.history]


class QueueResolverMixinTests(QueueMixinTestCase):
    def test_apply_resolve_result_updates_fields_and_duplicate_note(self) -> None:
        previous_file = self.downloads / "clip.bin"
        previous_file.write_bytes(b"data")
        previous = QueueItem(
            id="prev",
            name="clip",
            filename="clip.bin",
            source_filename="clip.bin",
            original_url="https://host.test/share/old",
            status="Completed",
            output_path=str(previous_file),
            size_bytes=4,
            downloaded_bytes=4,
            started_at=time.time() - 2,
            finished_at=time.time() - 1,
        )
        self.engine.items.append(previous)
        self.engine._add_history_locked(previous, "Completed")

        item = self.add_item(final_url="https://cdn.test/files/old.bin", filename="old.bin")
        item.status = "Resolving"
        item.needs_resolve = True
        item.filename = "old.bin"
        item.name = "old"
        item.source_filename = "old.bin"
        item.provider = ""
        item.host = ""
        item.size_bytes = None
        item.error = "old error"
        item.error_kind = "temporary"
        item.manual_action_required = True
        item.retry_count = 1
        item.next_attempt_at = 99.0
        item.finished_at = 55.0
        result = ready_result(
            final_url="https://cdn.test/files/clip.bin?token=secret",
            filename="clip.bin",
            size=4,
            provider="TestHost",
            host="host.test",
        )
        with self.engine._lock:
            self.engine._apply_resolve_result_locked(item, result)

        self.assertEqual(item.original_url, result.input_url)
        self.assertEqual(item.resolved_url, result.final_url)
        self.assertEqual(item.provider, "TestHost")
        self.assertEqual(item.host, "host.test")
        self.assertEqual(item.size_bytes, 4)
        self.assertEqual(item.source_filename, "clip.bin")
        self.assertEqual(item.filename, "clip.bin")
        self.assertEqual(item.name, "clip")
        self.assertFalse(item.needs_resolve)
        self.assertFalse(item.manual_action_required)
        self.assertEqual(item.error, "")
        self.assertEqual(item.error_kind, "")
        self.assertEqual(item.next_attempt_at, 0.0)
        self.assertIsNone(item.finished_at)
        self.assertEqual(item.status, "Waiting")
        self.assertEqual(item.status_detail, "Resolved. Waiting for a download slot.")
        self.assertIn("Duplicate check:", item.notes[-1])
        self.assertIn("clip.bin", item.notes[-1])

    def test_apply_resolve_result_paused_and_signed_expiry(self) -> None:
        item = self.add_item(final_url="https://cdn.test/files/old.bin", filename="old.bin")
        item.status = "Paused"
        result = replace(
            ready_result(final_url="https://cdn.test/files/new.bin", filename="new.bin", size=None),
            signed_expiry=datetime.now(timezone.utc),
        )
        with self.engine._lock:
            self.engine._apply_resolve_result_locked(item, result)

        self.assertEqual(item.status, "Paused")
        self.assertEqual(item.status_detail, "Paused by user.")
        self.assertEqual(item.filename, "new.bin")
        self.assertIsNone(item.size_bytes)
        self.assertTrue(any("limited lifetime" in note for note in item.notes))
        self.assertFalse(any("Duplicate check:" in note for note in item.notes))

    def test_apply_resolve_result_requires_final_url(self) -> None:
        item = self.add_item()
        result = replace(ready_result(), final_url="")
        with self.assertRaises(ValueError):
            self.engine._apply_resolve_result_locked(item, result)

    def test_process_resolver_results_applies_paused_and_retry(self) -> None:
        ok_item = self.add_item(final_url="https://cdn.test/files/old.bin", filename="old.bin")
        ok_item.status = "Resolving"
        ok_item.needs_resolve = True
        paused_item = self.add_item(final_url="https://cdn.test/files/old2.bin", filename="old2.bin")
        paused_item.status = "Paused"
        paused_item.needs_resolve = True
        retry_item = self.add_item(final_url="https://cdn.test/files/old3.bin", filename="old3.bin")
        retry_item.status = "Resolving"
        retry_item.needs_resolve = True

        ok_result = ready_result(
            input_url="https://host.test/share/new1",
            final_url="https://cdn.test/files/new.bin",
            filename="new.bin",
        )
        paused_result = ready_result(
            input_url="https://host.test/share/new2",
            final_url="https://cdn.test/files/paused.bin",
            filename="paused.bin",
        )
        self.engine._resolver_results.put((ok_item.id, True, ok_result, None))
        self.engine._resolver_results.put((paused_item.id, True, paused_result, None))
        self.engine._resolver_results.put((retry_item.id, False, None, ("temporary", "network timeout", "", "network")))
        self.engine._resolver_results.put(("missing-id", True, ok_result, None))
        self.engine._resolver_results.put((ok_item.id, True, ok_result, None))
        self.engine._resolving_ids.update({ok_item.id, paused_item.id, retry_item.id})

        self.engine._process_resolver_results()

        self.assertEqual(ok_item.filename, "new.bin")
        self.assertEqual(ok_item.resolved_url, ok_result.final_url)
        self.assertEqual(ok_item.status, "Waiting")
        self.assertEqual(ok_item.status_detail, "Resolved. Waiting for a download slot.")
        self.assertEqual(paused_item.filename, "paused.bin")
        self.assertEqual(paused_item.status, "Paused")
        self.assertEqual(paused_item.status_detail, "Paused by user.")
        self.assertEqual(retry_item.status, "Waiting")
        self.assertEqual(retry_item.retry_count, 1)
        self.assertEqual(retry_item.error_kind, "temporary")
        self.assertEqual(retry_item.status_detail, "Retry 1/2 in 10 s.")
        self.assertEqual(self.engine._resolving_ids, set())

    def test_resolution_problem_schedules_bounded_retry(self) -> None:
        item = self.add_item()
        item.status = "Resolving"
        item.needs_resolve = True
        before = time.time()
        with self.engine._lock:
            self.engine._handle_resolution_problem_locked(
                item, "HTTP 429 Too Many Requests", code="rate_limited"
            )
        after = time.time()

        self.assertEqual(item.status, "Waiting")
        self.assertEqual(item.retry_count, 1)
        self.assertEqual(item.error_kind, "rate_limit")
        self.assertTrue(item.needs_resolve)
        self.assertFalse(item.manual_action_required)
        self.assertEqual(item.status_detail, "Retry 1/2 in 20 s.")
        self.assertGreaterEqual(item.next_attempt_at, before + 20.0)
        self.assertLessEqual(item.next_attempt_at, after + 20.0)
        self.assertTrue(any("Temporary error while resolving" in note for note in item.notes))
        self.assertEqual(self.notification_kinds()[0], "interrupted")

        with self.engine._lock:
            self.engine._handle_resolution_problem_locked(item, "connection timeout", code="network")
        self.assertEqual(item.status, "Waiting")
        self.assertEqual(item.retry_count, 2)
        self.assertEqual(item.status_detail, "Retry 2/2 in 10 s.")
        self.assertEqual(item.error_kind, "temporary")

        with self.engine._lock:
            self.engine._handle_resolution_problem_locked(item, "connection timeout", code="network")
        self.assertEqual(item.status, "Failed")
        self.assertTrue(item.manual_action_required)
        self.assertEqual(item.error_kind, "temporary")
        self.assertIn("Retry limit reached.", item.error)
        self.assertEqual(item.status_detail, "Failed while resolving")
        self.assertIn("Failed", self.history_statuses())
        self.assertIn("Retry limit reached.", self.engine.history[0].error)
        failed = self.notifications_of("failed")
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0].title, "Download failed - action needed")
        self.assertIn("Retry limit reached.", failed[0].message)
        self.assertEqual(failed[0].item_id, item.id)
        self.assertTrue(any("Resolving failed:" in note for note in item.notes))

    def test_resolution_problem_needs_action_is_manual_failure(self) -> None:
        item = self.add_item()
        item.status = "Resolving"
        item.needs_resolve = True
        with self.engine._lock:
            self.engine._handle_resolution_problem_locked(
                item,
                "Sign in and choose a file",
                hint="The host needs a browser check.",
                code="needs_action",
            )

        self.assertEqual(item.status, "Failed")
        self.assertTrue(item.manual_action_required)
        self.assertEqual(item.error_kind, "needs_action")
        self.assertEqual(item.status_detail, "Action needed")
        self.assertTrue(item.error.startswith("Sign in and choose a file"))
        self.assertIn("The host needs a browser check.", item.error)
        self.assertTrue(item.needs_resolve)
        self.assertIn("Failed", self.history_statuses())
        failed = self.notifications_of("failed")
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0].title, "Download failed - action needed")
        self.assertEqual(failed[0].item_id, item.id)
        self.assertTrue(item.notes[-1].startswith("Resolving failed: "))

    def test_resolution_problem_without_auto_retry_fails(self) -> None:
        self.engine.settings.auto_retry = False
        item = self.add_item()
        item.status = "Resolving"
        with self.engine._lock:
            self.engine._handle_resolution_problem_locked(item, "connection reset", code="network")
        self.assertEqual(item.status, "Failed")
        self.assertTrue(item.manual_action_required)
        self.assertEqual(item.error_kind, "temporary")
        self.assertEqual(item.retry_count, 0)
        self.assertEqual(item.status_detail, "Failed while resolving")

    def test_handle_resolve_result_dispatch(self) -> None:
        ready_item = self.add_item(final_url="https://cdn.test/files/old.bin", filename="old.bin")
        ready_item.status = "Resolving"
        self.engine._handle_resolve_result_locked(
            ready_item, ready_result(final_url="https://cdn.test/files/ready.bin", filename="ready.bin")
        )
        self.assertEqual(ready_item.filename, "ready.bin")
        self.assertEqual(ready_item.status, "Waiting")

        action_item = self.add_item(final_url="https://cdn.test/files/a.bin", filename="a.bin")
        action_item.status = "Resolving"
        action_result = ResolveResult(
            input_url="https://host.test/share/action",
            final_url="https://host.test/share/action",
            status=200,
            state=ResolveState.NEEDS_ACTION,
            message="Choose a file on the page.",
            hint="Open the link in the Resolve link tab.",
        )
        self.engine._handle_resolve_result_locked(action_item, action_result)
        self.assertEqual(action_item.status, "Failed")
        self.assertEqual(action_item.error_kind, "needs_action")
        self.assertEqual(action_item.status_detail, "Action needed")
        self.assertIn("Choose a file on the page.", action_item.error)

        failed_item = self.add_item(final_url="https://cdn.test/files/f.bin", filename="f.bin")
        failed_item.status = "Resolving"
        failed_result = ResolveResult(
            input_url="https://host.test/share/fail",
            final_url="https://host.test/share/fail",
            status=200,
            state=ResolveState.FAILED,
            message="The page has no direct file.",
        )
        self.engine._handle_resolve_result_locked(failed_item, failed_result)
        self.assertEqual(failed_item.status, "Failed")
        self.assertTrue(failed_item.manual_action_required)
        self.assertEqual(failed_item.status_detail, "Failed while resolving")
        self.assertIn("The page has no direct file.", failed_item.error)


class _FakeActiveDriver:
    """Minimal queue driver for active-transfer mixin tests."""

    def __init__(self, manager_id: str = "aria2", **attrs: object) -> None:
        self.manager_id = manager_id
        self.state = "running"
        self.message = ""
        self.poll_error: Exception | None = None
        self.pause_error: Exception | None = None
        self.output_path: Path | None = None
        self.poll_calls = 0
        self.closed = False
        self.cancelled = False
        self.paused = False
        self.cancel_calls = 0
        self.pause_calls = 0
        self.task_id = "task-active-1"
        self.tracks_progress = True
        self.tracks_completion = True
        self.requires_completion_state = False
        self.cleanup_on_cancel = manager_id in {"aria2", "motrix"}
        self.supports_pause = manager_id in {"aria2", "motrix"}
        self.supports_cancel = manager_id in {"aria2", "motrix", "jdownloader"}
        self.untracked = False
        self._notes: list[str] = []
        for key, value in attrs.items():
            setattr(self, key, value)

    def notes(self) -> list[str]:
        return list(self._notes)

    def poll(self) -> tuple[str, str]:
        self.poll_calls += 1
        if self.poll_error is not None:
            raise self.poll_error
        return str(self.state), self.message

    def close(self) -> None:
        self.closed = True

    def cancel(self) -> None:
        self.cancelled = True
        self.cancel_calls += 1

    def pause(self) -> None:
        if self.pause_error is not None:
            raise self.pause_error
        self.paused = True
        self.pause_calls += 1

    def add_note(self, note: str) -> None:
        self._notes.append(note)


class QueueActiveMixinTests(QueueMixinTestCase):
    def make_active(self, driver: _FakeActiveDriver, **overrides: object) -> QueueItem:
        self._counter += 1
        filename = f"active-{self._counter}.bin"
        item = self.add_item(
            final_url=f"https://cdn.test/files/{filename}",
            filename=filename,
            manager_id=driver.manager_id,
        )
        output = self.downloads / filename
        item.status = "Downloading"
        item.output_path = str(output)
        item.target_dir = str(self.downloads)
        item.downloaded_bytes = 0
        item.tracking = True
        item.attempts = 1
        item.started_at = time.time() - 1.0
        driver.output_path = output
        for key, value in overrides.items():
            setattr(item, key, value)
        started = time.monotonic()
        self.engine._active[item.id] = _ActiveTransfer(
            driver=driver,
            manager_id=driver.manager_id,
            started_at=started,
            last_time=started,
            last_change=started,
        )
        return item

    def test_active_mixin_composition(self) -> None:
        self.assertTrue(issubclass(QueueWorkerMixin, QueueActiveMixin))
        self.assertTrue(issubclass(DownloadQueue, QueueActiveMixin))
        for name in (
            "_handle_active",
            "_complete_active",
            "_fail_active",
            "_cancel_active",
            "_pause_active",
            "_remove_active",
        ):
            with self.subTest(name=name):
                self.assertIn(name, QueueActiveMixin.__dict__)
                self.assertNotIn(name, QueueWorkerMixin.__dict__)
                self.assertIs(getattr(DownloadQueue, name), QueueActiveMixin.__dict__[name])

    def test_handle_active_tracks_progress_and_completes(self) -> None:
        driver = _FakeActiveDriver("aria2")
        item = self.make_active(driver, size_bytes=4)
        output = Path(item.output_path)
        output.write_bytes(b"da")
        self.engine._handle_active()
        self.assertEqual(item.status, "Downloading")
        self.assertEqual(item.downloaded_bytes, 2)
        self.assertEqual(item.status_detail, "Downloading · 50%")
        self.assertEqual(item.speed_mib_s, 0.0)
        self.assertIsNone(item.eta_seconds)
        self.assertIn(item.id, self.engine._active)
        self.assertEqual(driver.poll_calls, 1)
        self.assertFalse(driver.closed)

        output.write_bytes(b"data")
        partial = Path(str(output) + ".aria2")
        partial.write_bytes(b"control")
        driver.state = "completed"
        self.engine._handle_active()
        self.assertEqual(item.status, "Downloading")
        self.assertEqual(item.status_detail, "Downloading · 75%")
        active = self.engine._active[item.id]
        self.assertIsNotNone(active.full_since)
        active.full_since = time.monotonic() - 1.0
        self.engine._handle_active()

        self.assertEqual(item.status, "Completed")
        self.assertEqual(item.downloaded_bytes, 4)
        self.assertEqual(item.speed_mib_s, 0.0)
        self.assertEqual(item.eta_seconds, 0.0)
        self.assertEqual(item.status_detail, "Completed")
        self.assertIsNotNone(item.finished_at)
        self.assertTrue(driver.closed)
        self.assertNotIn(item.id, self.engine._active)
        self.assertTrue(output.is_file())
        self.assertFalse(partial.exists())
        self.assertIn(f"Saved as “{item.filename}” with aria2c.", item.notes)
        self.assertFalse(any("Completion verified from a stable file" in note for note in item.notes))
        completed = self.notifications_of("completed")
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0].title, "Download completed")
        self.assertEqual(completed[0].message, f"{item.name} finished with aria2c.")
        self.assertEqual(self.history_statuses(), ["Completed"])
        entry = self.engine.history[0]
        self.assertEqual(entry.sha256, hashlib.sha256(b"data").hexdigest())
        self.assertEqual(entry.output_path, str(output))

    def test_complete_active_with_unknown_size_uses_stable_file(self) -> None:
        driver = _FakeActiveDriver("aria2")
        item = self.make_active(driver, size_bytes=None)
        output = Path(item.output_path)
        output.write_bytes(b"xyz")
        active = self.engine._active[item.id]
        self.engine._complete_active(item.id, active, 3, None, output, True)
        self.assertEqual(item.status, "Completed")
        self.assertEqual(item.downloaded_bytes, 3)
        self.assertEqual(self.engine.history[0].status, "Completed")
        self.assertIn("Completion verified from a stable file because the size was unknown.", item.notes)
        self.assertTrue(driver.closed)
        self.assertNotIn(item.id, self.engine._active)

    def test_handle_active_untracked_handoff_stays_downloading(self) -> None:
        driver = _FakeActiveDriver("fdm", untracked=True, tracks_progress=False, tracks_completion=False)
        item = self.make_active(driver, size_bytes=100, downloaded_bytes=10)
        self.engine._handle_active()
        self.assertEqual(item.status, "Downloading")
        self.assertEqual(item.downloaded_bytes, 10)
        self.assertEqual(item.speed_mib_s, 0.0)
        self.assertIsNone(item.eta_seconds)
        self.assertEqual(
            item.status_detail,
            "Manager handoff sent; progress and completion are not tracked. "
            "Check the manager, then select Mark done when the file is complete.",
        )
        self.assertIn(item.id, self.engine._active)
        self.assertFalse(driver.closed)

    def test_handle_active_driver_failure_schedules_retry(self) -> None:
        driver = _FakeActiveDriver("aria2", state="failed", message="HTTP 503 Service Unavailable")
        item = self.make_active(driver)
        self.engine._handle_active()
        self.assertEqual(item.status, "Waiting")
        self.assertEqual(item.retry_count, 1)
        self.assertEqual(item.error_kind, "temporary")
        self.assertEqual(item.status_detail, "Retry 1/2 in 10 s.")
        self.assertIn("HTTP 503 Service Unavailable", item.error)
        self.assertTrue(driver.closed)
        self.assertNotIn(item.id, self.engine._active)
        self.assertEqual(self.notification_kinds()[0], "interrupted")
        self.assertTrue(any(note.startswith("Error: ") for note in item.notes))
        self.assertTrue(any(note.startswith("Temporary failure: ") for note in item.notes))

    def test_handle_active_stalled_file_monitor_resolves_again(self) -> None:
        driver = _FakeActiveDriver("idm")
        item = self.make_active(driver, size_bytes=100)
        self.engine.stall_timeout = 1.0
        active = self.engine._active[item.id]
        old = time.monotonic() - 5.0
        active.started_at = old
        active.last_change = old
        self.engine._handle_active()
        self.assertEqual(item.status, "Waiting")
        self.assertEqual(item.retry_count, 1)
        self.assertEqual(item.error_kind, "expired")
        self.assertTrue(item.needs_resolve)
        self.assertEqual(item.status_detail, "Link may be expired. Re-resolving (retry 1/2).")
        self.assertIn(
            "Download stopped making progress for 1 seconds. The download link may have expired.",
            item.error,
        )
        self.assertTrue(driver.closed)
        self.assertNotIn(item.id, self.engine._active)

    def test_handle_active_stall_for_state_driver_retries(self) -> None:
        driver = _FakeActiveDriver("aria2", requires_completion_state=True)
        item = self.make_active(driver, size_bytes=100)
        self.engine.stall_timeout = 1.0
        active = self.engine._active[item.id]
        old = time.monotonic() - 5.0
        active.started_at = old
        active.last_change = old
        self.engine._handle_active()
        self.assertEqual(item.status, "Waiting")
        self.assertEqual(item.retry_count, 1)
        self.assertEqual(item.error_kind, "temporary")
        self.assertFalse(item.needs_resolve)
        self.assertEqual(item.status_detail, "Retry 1/2 in 10 s.")
        self.assertIn("Download stopped making progress for 1 seconds.", item.error)
        self.assertNotIn("may have expired", item.error)
        self.assertTrue(driver.closed)
        self.assertNotIn(item.id, self.engine._active)

    def test_cancel_active_cleans_partial_and_cancels_or_removes_item(self) -> None:
        driver = _FakeActiveDriver("aria2")
        item = self.make_active(driver)
        output = Path(item.output_path)
        output.write_bytes(b"partial")
        partial = Path(str(output) + ".aria2")
        partial.write_bytes(b"control")
        self.engine._cancel_active(item.id, self.engine._active[item.id])
        self.assertTrue(driver.cancelled)
        self.assertFalse(driver.closed)
        self.assertEqual(item.status, "Cancelled")
        self.assertEqual(item.error, "Cancelled by user.")
        self.assertEqual(item.error_kind, "cancelled")
        self.assertEqual(item.status_detail, "Cancelled by user.")
        self.assertEqual(item.manager_task_id, "")
        self.assertFalse(output.exists())
        self.assertFalse(partial.exists())
        self.assertNotIn(item.id, self.engine._active)
        self.assertIn(item.id, [entry.id for entry in self.engine.items])
        self.assertEqual(self.history_statuses(), ["Cancelled"])

        removed = self.make_active(_FakeActiveDriver("aria2"))
        removed_driver = self.engine._active[removed.id].driver
        removed_output = Path(removed.output_path)
        removed_output.write_bytes(b"partial")
        removed.remove_requested = True
        self.engine._cancel_active(removed.id, self.engine._active[removed.id])
        self.assertTrue(removed_driver.cancelled)
        self.assertFalse(removed_driver.closed)
        self.assertNotIn(removed.id, [entry.id for entry in self.engine.items])
        self.assertFalse(removed_output.exists())
        self.assertNotIn(removed.id, self.engine._active)
        self.assertEqual(self.history_statuses(), ["Cancelled"])

    def test_cancel_active_without_cancel_support_notes_manager(self) -> None:
        driver = _FakeActiveDriver("fdm")
        item = self.make_active(driver)
        output = Path(item.output_path)
        output.write_bytes(b"handoff")
        self.engine._cancel_active(item.id, self.engine._active[item.id])
        self.assertTrue(driver.closed)
        self.assertFalse(driver.cancelled)
        self.assertTrue(output.is_file())
        self.assertEqual(item.status, "Cancelled")
        self.assertIn(
            "Free Download Manager does not support command-line cancel. "
            "The manager may still finish this download; remove it there if needed.",
            item.notes,
        )
        self.assertNotIn(item.id, self.engine._active)

    def test_pause_active_parks_motrix_and_handles_other_managers(self) -> None:
        driver = _FakeActiveDriver("motrix")
        item = self.make_active(driver)
        self.engine._pause_active(item.id, self.engine._active[item.id])
        self.assertTrue(driver.paused)
        self.assertEqual(driver.pause_calls, 1)
        self.assertFalse(driver.closed)
        self.assertEqual(item.status, "Paused")
        self.assertEqual(item.status_detail, "Paused by user.")
        self.assertFalse(item.pause_requested)
        self.assertEqual(item.manager_task_id, "task-active-1")
        self.assertIn("Paused by user.", item.notes)
        self.assertIn("Paused in Motrix. Resume continues the same task.", driver.notes())
        self.assertIs(self.engine._paused_drivers.get(item.id), driver)
        self.assertNotIn(item.id, self.engine._active)
        interrupted = self.notifications_of("interrupted")
        self.assertEqual(len(interrupted), 1)
        self.assertEqual(interrupted[0].message, f"{item.name} was paused. Select Resume to continue.")

        aria_driver = _FakeActiveDriver("aria2")
        aria_item = self.make_active(aria_driver)
        self.engine._pause_active(aria_item.id, self.engine._active[aria_item.id])
        self.assertTrue(aria_driver.paused)
        self.assertTrue(aria_driver.closed)
        self.assertNotIn(aria_item.id, self.engine._paused_drivers)
        self.assertEqual(aria_item.status, "Paused")

        idm_driver = _FakeActiveDriver("idm")
        idm_item = self.make_active(idm_driver)
        idm_item.pause_requested = True
        self.engine._pause_active(idm_item.id, self.engine._active[idm_item.id])
        self.assertFalse(idm_item.pause_requested)
        self.assertEqual(idm_item.status, "Downloading")
        self.assertIn(idm_item.id, self.engine._active)
        self.assertIn(
            "Internet Download Manager does not support pause; the download is left running.",
            idm_item.notes,
        )
        self.assertFalse(idm_driver.closed)

        failing_driver = _FakeActiveDriver("motrix", pause_error=ManagerError("Motrix button is off."))
        failing_item = self.make_active(failing_driver)
        failing_item.pause_requested = True
        self.engine._pause_active(failing_item.id, self.engine._active[failing_item.id])
        self.assertFalse(failing_item.pause_requested)
        self.assertEqual(failing_item.status, "Downloading")
        self.assertIn(failing_item.id, self.engine._active)
        self.assertIn("Pause failed: Motrix button is off.", failing_item.notes)

        broken_driver = _FakeActiveDriver("motrix", pause_error=RuntimeError("boom"))
        broken_item = self.make_active(broken_driver)
        broken_item.pause_requested = True
        self.engine._pause_active(broken_item.id, self.engine._active[broken_item.id])
        self.assertIn("Pause failed (RuntimeError).", broken_item.notes)
        self.assertEqual(broken_item.status, "Downloading")

    def test_remove_active_cancels_and_removes_item(self) -> None:
        driver = _FakeActiveDriver("aria2")
        item = self.make_active(driver)
        output = Path(item.output_path)
        output.write_bytes(b"partial")
        self.engine._remove_active(item.id, self.engine._active[item.id])
        self.assertTrue(driver.cancelled)
        self.assertTrue(driver.closed)
        self.assertNotIn(item.id, [entry.id for entry in self.engine.items])
        self.assertFalse(output.exists())
        self.assertNotIn(item.id, self.engine._active)
        self.assertEqual(self.engine.history, [])

        external_driver = _FakeActiveDriver("idm")
        external_item = self.make_active(external_driver)
        external_output = Path(external_item.output_path)
        external_output.write_bytes(b"keep")
        self.engine._remove_active(external_item.id, self.engine._active[external_item.id])
        self.assertFalse(external_driver.cancelled)
        self.assertTrue(external_driver.closed)
        self.assertNotIn(external_item.id, [entry.id for entry in self.engine.items])
        self.assertTrue(external_output.is_file())
        self.assertNotIn(external_item.id, self.engine._active)


class QueueWorkerMixinTests(QueueMixinTestCase):
    def make_row(self, item_id: str, **overrides: object) -> QueueItem:
        data: dict[str, object] = {
            "id": item_id,
            "name": item_id,
            "filename": f"{item_id}.bin",
            "original_url": f"https://host.test/share/{item_id}",
            "resolved_url": f"https://cdn.test/files/{item_id}.bin",
            "output_path": str(self.downloads / f"{item_id}.bin"),
        }
        data.update(overrides)
        return QueueItem(**data)

    def test_settle_unstarted_handles_remove_and_cancel_requests(self) -> None:
        removed = self.add_item(final_url="https://cdn.test/files/removed.bin", filename="removed.bin")
        removed.remove_requested = True
        removed.cancel_requested = True
        with self.engine._lock:
            self.engine._settle_unstarted_locked(removed.id)
        self.assertIsNone(self.engine.get_item(removed.id))

        cancelled = self.add_item(final_url="https://cdn.test/files/cancelled.bin", filename="cancelled.bin")
        cancelled.cancel_requested = True
        with self.engine._lock:
            self.engine._settle_unstarted_locked(cancelled.id)
        stored = self.engine.get_item(cancelled.id)
        self.assertIsNotNone(stored)
        self.assertEqual(stored.status, "Cancelled")
        self.assertEqual(stored.error_kind, "cancelled")
        self.assertFalse(stored.cancel_requested or stored.remove_requested)
        self.assertIn("Cancelled", self.history_statuses())

        kept = self.add_item(final_url="https://cdn.test/files/kept.bin", filename="kept.bin")
        kept.pause_requested = True
        with self.engine._lock:
            self.engine._settle_unstarted_locked(kept.id)
        self.assertEqual(self.engine.get_item(kept.id).status, "Waiting")

    def test_remove_waits_for_start_attempt_to_settle(self) -> None:
        item = self.add_item(final_url="https://cdn.test/files/start-race.bin", filename="start-race.bin")
        self.engine._starting_ids.add(item.id)
        results: list[object] = []
        remover = threading.Thread(target=lambda: results.append(self.engine.remove_item(item.id)))
        remover.start()
        try:
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and not (item.remove_requested and item.cancel_requested):
                time.sleep(0.005)
            self.assertTrue(item.remove_requested and item.cancel_requested)
            self.assertIsNotNone(self.engine.get_item(item.id))
            with self.engine._start_done:
                self.engine._settle_unstarted_locked(item.id)
                self.engine._starting_ids.discard(item.id)
                self.engine._start_done.notify_all()
        finally:
            remover.join(timeout=2)
        self.assertFalse(remover.is_alive())
        self.assertEqual(results, [None])
        self.assertIsNone(self.engine.get_item(item.id))

    def test_reserved_outputs_locked(self) -> None:
        rows = [
            self.make_row("wait", status="Waiting"),
            self.make_row("dl", status="Downloading"),
            self.make_row("res", status="Resolving"),
            self.make_row("pause", status="Paused"),
            self.make_row("done", status="Completed"),
            self.make_row("fail_aria", status="Failed", manager_id="aria2"),
            self.make_row("fail_idm", status="Failed", manager_id="idm"),
            self.make_row("cancel_jd", status="Cancelled", manager_id="jdownloader"),
            self.make_row("fail_fdm", status="Failed", manager_id="fdm"),
            self.make_row("cancel_aria", status="Cancelled", manager_id="aria2"),
            self.make_row("no_path", status="Waiting", output_path=""),
        ]
        self.engine.items.extend(rows)

        def output(item_id: str) -> str:
            return str(self.downloads / f"{item_id}.bin")

        reserved = self.engine._reserved_outputs_locked("wait")
        self.assertEqual(
            reserved,
            {output("dl"), output("res"), output("pause"), output("done"), output("fail_idm"), output("cancel_jd"), output("fail_fdm")},
        )
        self.assertNotIn(output("wait"), reserved)
        self.assertNotIn(output("fail_aria"), reserved)
        self.assertNotIn(output("cancel_aria"), reserved)
        self.assertNotIn("", reserved)
        self.assertIn(output("wait"), self.engine._reserved_outputs_locked(""))

    def test_prepare_output_creates_provider_folder_and_unique_name(self) -> None:
        self.engine.settings.organize_by_provider = True
        provider_dir = self.downloads / "TestHost"
        provider_dir.mkdir()
        (provider_dir / "clip.mp4").write_bytes(b"old")
        first = self.add_item(final_url="https://cdn.test/files/clip.mp4", filename="clip.mp4", provider="TestHost")

        with self.engine._lock:
            target_dir, output_path, renamed = self.engine._prepare_output_locked(first, self.downloads.resolve())

        self.assertTrue(renamed)
        self.assertEqual(target_dir, provider_dir.resolve())
        self.assertEqual(output_path.parent, provider_dir.resolve())
        self.assertEqual(output_path.name, "clip (1).mp4")
        self.assertEqual(first.filename, "clip (1).mp4")
        self.assertEqual(first.name, "clip (1)")
        self.assertEqual(first.target_dir, str(provider_dir.resolve()))
        self.assertEqual(first.output_path, str(output_path))
        self.assertTrue(any("Filename already exists; saved as" in note for note in first.notes))

        # A second item with the same source name avoids the first planned path.
        second = QueueItem(
            id="second",
            name="clip",
            filename="clip.mp4",
            source_filename="clip.mp4",
            original_url="https://host.test/share/second",
            provider="TestHost",
        )
        self.engine.items.append(second)
        with self.engine._lock:
            _dir, second_path, second_renamed = self.engine._prepare_output_locked(second, self.downloads.resolve())
        self.assertTrue(second_renamed)
        self.assertEqual(second_path.name, "clip (2).mp4")
        self.assertNotEqual(second_path, output_path)

    def test_prepare_output_reuses_path_inside_base_and_replans_outside(self) -> None:
        item = self.add_item(final_url="https://cdn.test/files/plain.bin", filename="plain.bin")
        with self.engine._lock:
            target_dir, output_path, renamed = self.engine._prepare_output_locked(item, self.downloads.resolve())
        self.assertFalse(renamed)
        self.assertEqual(target_dir, self.downloads.resolve())
        self.assertEqual(output_path, self.downloads.resolve() / "plain.bin")
        self.assertEqual(item.output_path, str(output_path))

        with self.engine._lock:
            again_dir, again_path, again_renamed = self.engine._prepare_output_locked(item, self.downloads.resolve())
        self.assertFalse(again_renamed)
        self.assertEqual((again_dir, again_path), (target_dir, output_path))
        self.assertEqual(len([note for note in item.notes if "Filename already exists" in note]), 0)

        outside = self.root / "outside" / "plain.bin"
        item.output_path = str(outside)
        item.target_dir = str(outside.parent)
        with self.engine._lock:
            new_dir, new_path, new_renamed = self.engine._prepare_output_locked(item, self.downloads.resolve())
        self.assertFalse(new_renamed)
        self.assertEqual(new_dir, self.downloads.resolve())
        self.assertEqual(new_path, self.downloads.resolve() / "plain.bin")
        self.assertEqual(item.output_path, str(new_path))

    def test_handle_failure_locked_temporary_and_rate_limit_retries(self) -> None:
        item = self.add_row_failure_item(manager_task_id="task-1")
        before = time.time()
        with self.engine._lock:
            self.engine._handle_failure_locked(item, "HTTP 503 Service Unavailable")
        after = time.time()
        self.assertEqual(item.status, "Waiting")
        self.assertEqual(item.retry_count, 1)
        self.assertEqual(item.error_kind, "temporary")
        self.assertFalse(item.manual_action_required)
        self.assertEqual(item.manager_task_id, "")
        self.assertEqual(item.status_detail, "Retry 1/2 in 10 s.")
        self.assertGreaterEqual(item.next_attempt_at, before + 10.0)
        self.assertLessEqual(item.next_attempt_at, after + 10.0)
        self.assertTrue(any("Temporary failure:" in note for note in item.notes))
        self.assertEqual(self.notification_kinds()[0], "interrupted")

        with self.engine._lock:
            self.engine._handle_failure_locked(item, "HTTP 429 Too Many Requests")
        self.assertEqual(item.status, "Waiting")
        self.assertEqual(item.retry_count, 2)
        self.assertEqual(item.error_kind, "rate_limit")
        self.assertEqual(item.status_detail, "Retry 2/2 in 20 s.")

        with self.engine._lock:
            self.engine._handle_failure_locked(item, "HTTP 429 Too Many Requests")
        self.assertEqual(item.status, "Failed")
        self.assertTrue(item.manual_action_required)
        self.assertEqual(item.error_kind, "rate_limit")
        self.assertIn("Retry limit reached (2).", item.error)
        self.assertEqual(item.status_detail, "Failed - rate limit")
        self.assertEqual(self.notification_kinds()[0], "failed")
        self.assertIn("Failed", self.history_statuses())

    def add_row_failure_item(self, **overrides: object) -> QueueItem:
        item = self.add_item()
        item.status = "Downloading"
        item.started_at = time.time() - 1
        for key, value in overrides.items():
            setattr(item, key, value)
        return item

    def test_handle_failure_locked_expired_link_resolves_again(self) -> None:
        item = self.add_row_failure_item()
        with self.engine._lock:
            self.engine._handle_failure_locked(item, "403 Forbidden: signed URL expired")
        self.assertEqual(item.status, "Waiting")
        self.assertEqual(item.retry_count, 1)
        self.assertEqual(item.error_kind, "expired")
        self.assertTrue(item.needs_resolve)
        self.assertFalse(item.manual_action_required)
        self.assertIsNone(item.finished_at)
        self.assertEqual(item.status_detail, "Link may be expired. Re-resolving (retry 1/2).")
        self.assertTrue(any("Download link was rejected (may be expired)." in note for note in item.notes))
        self.assertEqual(self.notification_kinds()[0], "interrupted")

        self.engine.settings.auto_retry = False
        with self.engine._lock:
            self.engine._handle_failure_locked(item, "403 Forbidden: signed URL expired")
        self.assertEqual(item.status, "Failed")
        self.assertEqual(item.error_kind, "expired")
        self.assertTrue(item.manual_action_required)
        self.assertIn("Use Retry to resolve the original link again.", item.error)
        self.assertEqual(item.status_detail, "Failed - download link may be expired")
        self.assertEqual(self.notification_kinds()[0], "failed")

    def test_handle_failure_locked_permanent_taxonomy(self) -> None:
        cases = [
            ("Something odd happened", "", "permanent", "Failed - error", None, False),
            (
                "Access is denied.",
                "manager_unavailable",
                "manager",
                "Failed - download manager",
                "Fix the manager path or choose another manager, then select Retry.",
                False,
            ),
            (
                "No space left on device",
                "",
                "disk",
                "Failed - folder or disk problem",
                "Check the download folder and free space, then select Retry.",
                False,
            ),
            (
                "checksum mismatch",
                "",
                "integrity",
                "Failed - file check",
                "Select Retry to download it again.",
                False,
            ),
            (
                "Please sign in to continue",
                "",
                "auth",
                "Failed - sign-in required",
                "Resolve the link in the Resolve link tab, then add it again.",
                True,
            ),
        ]
        for index, (message, code, kind, detail, extra, needs_resolve) in enumerate(cases):
            with self.subTest(kind=kind):
                item = self.add_row_failure_item()
                with self.engine._lock:
                    self.engine._handle_failure_locked(item, message, code=code)
                self.assertEqual(item.status, "Failed")
                self.assertEqual(item.error_kind, kind)
                self.assertTrue(item.manual_action_required)
                self.assertIsNotNone(item.finished_at)
                self.assertEqual(item.status_detail, detail)
                self.assertEqual(item.needs_resolve, needs_resolve)
                self.assertIn(message, item.error)
                if extra is not None:
                    self.assertIn(extra, item.error)
                self.assertEqual(self.notification_kinds()[0], "failed")
                self.assertEqual(self.history_statuses().count("Failed"), index + 1)

    def test_handle_failure_locked_without_auto_retry_fails(self) -> None:
        self.engine.settings.auto_retry = False
        item = self.add_row_failure_item()
        with self.engine._lock:
            self.engine._handle_failure_locked(item, "HTTP 503 Service Unavailable")
        self.assertEqual(item.status, "Failed")
        self.assertTrue(item.manual_action_required)
        self.assertEqual(item.error_kind, "temporary")
        self.assertIn("Automatic retry is off.", item.error)
        self.assertEqual(item.status_detail, "Failed - temporary error")
        self.assertEqual(item.retry_count, 0)

    def test_check_queue_completed_notifies_once(self) -> None:
        self.engine._check_queue_completed_locked()
        self.assertFalse(self.engine._queue_complete_armed)
        self.assertEqual(self.engine.notifications, [])

        first = self.add_item(filename="one.bin", final_url="https://cdn.test/files/one.bin")
        second = self.add_item(filename="two.bin", final_url="https://cdn.test/files/two.bin")
        self.engine._check_queue_completed_locked()
        self.assertTrue(self.engine._queue_complete_armed)
        self.assertEqual(self.engine.notifications, [])

        first.status = "Completed"
        second.status = "Completed"
        self.engine._check_queue_completed_locked()
        self.assertFalse(self.engine._queue_complete_armed)
        self.assertEqual(self.notification_kinds(), ["queue_completed"])
        self.assertEqual(self.engine.notifications[0].title, "Queue completed")
        self.assertIn("2 completed, 0 failed, 0 cancelled.", self.engine.notifications[0].message)

        self.engine._check_queue_completed_locked()
        self.assertEqual(self.notification_kinds(), ["queue_completed"])

        third = self.add_item(filename="three.bin", final_url="https://cdn.test/files/three.bin")
        third.status = "Failed"
        self.engine._check_queue_completed_locked()
        self.assertEqual(self.notification_kinds(), ["queue_completed", "queue_completed"])
        self.assertIn("2 completed, 1 failed, 0 cancelled.", self.engine.notifications[0].message)


if __name__ == "__main__":
    unittest.main()
