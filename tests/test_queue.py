"""Tests for the Smart Download Queue: models, store, drivers, engine and UI logic."""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from vikingfile_resolver.benchmark_server import BenchmarkServer, generate_test_file
from vikingfile_resolver.download_managers import ManagerError, get_manager
from vikingfile_resolver.download_managers.aria2 import find_aria2_executable
from vikingfile_resolver.models import ContentKind, ResolveResult, ResolveState, ResolverError
from vikingfile_resolver.queue_drivers import create_queue_driver
from vikingfile_resolver.queue_engine import DownloadQueue, classify_error
from vikingfile_resolver.queue_models import (
    QueueError,
    QueueItem,
    QueueSettings,
    cleanup_partial_files,
    format_eta,
    format_size,
    sanitize_provider_folder,
    unique_output_path,
    validate_download_directory,
)
from vikingfile_resolver.queue_store import QueueStore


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


class FakeDriver:
    """Controllable queue driver for engine tests."""

    def __init__(
        self,
        manager_id: str,
        *,
        url: str,
        output_path: Path,
        size: int | None,
        factory: "FakeFactory",
        fail_message: str | None = None,
        block: bool = False,
        poll_note: str = "",
    ):
        self.manager_id = manager_id
        self.url = url
        self.output_path = Path(output_path)
        self.size = size or 0
        self.factory = factory
        self.fail_message = fail_message
        self.block = block
        self.written = 0
        self.started = False
        self.closed = False
        self.paused = False
        self.cancelled = False
        self.pause_calls = 0
        self.resume_calls = 0
        self.cancel_calls = 0
        self.preallocate = url in factory.preallocate_urls
        self.touch_count = 0
        self.poll_count = 0
        self.poll_note = poll_note
        self.task_id = f"task-{id(self)}"
        self._notes: list[str] = []
        self.tracks_progress = True
        self.tracks_completion = True
        self.untracked = False
        self.supports_pause = manager_id in {"aria2", "motrix"}
        self.supports_resume = manager_id in {"aria2", "motrix"}
        self.supports_cancel = manager_id in {"aria2", "motrix", "jdownloader"}
        self.cleanup_on_cancel = manager_id in {"aria2", "motrix"}
        self.requires_completion_state = manager_id in {"aria2", "motrix"}
        if manager_id in {"idm", "jdownloader"}:
            self.requires_completion_state = False
        if manager_id == "fdm":
            self.tracks_progress = False
            self.tracks_completion = False
            self.untracked = True
            self.requires_completion_state = False

    def add_note(self, note: str) -> None:
        if note not in self._notes:
            self._notes.append(note)

    def notes(self) -> tuple[str, ...]:
        return tuple(self._notes)

    def start(self) -> None:
        self.started = True
        try:
            self.output_path.parent.mkdir(parents=True, exist_ok=True)
            if self.preallocate and self.size > 0:
                self.output_path.write_bytes(b"\0" * self.size)
                self.written = self.size
            elif not self.output_path.exists():
                self.output_path.write_bytes(b"")
        except OSError:
            pass
        self.factory.started.append(self)
        self.factory.active.add(self)
        self.factory.max_active = max(self.factory.max_active, len(self.factory.active))
        self.factory.start_log.append((self.url, self.manager_id, self.factory.connections_seen[-1] if self.factory.connections_seen else None))

    def poll(self) -> tuple[str, str | None]:
        self.poll_count += 1
        if self.poll_note and self.poll_count == 1:
            self.add_note(self.poll_note)
        if self.cancelled:
            return "failed", "Cancelled process exit."
        if self.fail_message is not None and not self.paused:
            self.fail_message_done = True
            return "failed", self.fail_message
        if self.paused:
            return "running", None
        if self.block:
            return "running", None
        if self.untracked:
            return "running", None
        if self.preallocate:
            # A preallocated file is full size immediately. The modification
            # time keeps changing while simulated bytes are written.
            self.touch_count += 1
            if self.touch_count <= 14:
                with self.output_path.open("r+b") as handle:
                    handle.seek((self.touch_count * 7) % max(1, self.size))
                    handle.write(bytes([self.touch_count % 251]))
                    handle.flush()
            return "running", None
        if self.size <= 0:
            self.output_path.write_bytes(b"x" * 64)
            return "completed", None
        step = max(1, self.size // 4)
        self.written = min(self.size, self.written + step)
        with self.output_path.open("r+b") as handle:
            handle.truncate(self.written)
        if self.written >= self.size:
            if self.manager_id in {"idm", "jdownloader"}:
                # These interfaces do not report completion; the file monitor does.
                return "running", None
            return "completed", None
        return "running", None

    def pause(self) -> None:
        if not self.supports_pause:
            raise ManagerError("Pause not supported.", code="pause_unsupported")
        self.pause_calls += 1
        self.paused = True

    def resume(self) -> None:
        if not self.supports_resume:
            raise ManagerError("Resume not supported.", code="resume_unsupported")
        self.resume_calls += 1
        self.paused = False

    def cancel(self) -> None:
        if not self.supports_cancel:
            raise ManagerError("Cancel not supported.", code="cancel_unsupported")
        self.cancel_calls += 1
        self.cancelled = True

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.factory.active.discard(self)


class FakeFactory:
    def __init__(self) -> None:
        self.sizes: dict[str, int] = {}
        self.failures: dict[str, list[str]] = {}
        self.fail_always: dict[str, str] = {}
        self.block_urls: set[str] = set()
        self.preallocate_urls: set[str] = set()
        self.block_all = False
        self.poll_note = ""
        self.raise_missing = False
        self.manager_missing: set[str] = set()
        self.created: list[FakeDriver] = []
        self.started: list[FakeDriver] = []
        self.active: set[FakeDriver] = set()
        self.max_active = 0
        self.start_log: list[tuple[str, str, int | None]] = []
        self.connections_seen: list[int] = []
        self.kwargs_seen: list[dict[str, object]] = []

    def __call__(
        self,
        manager_id: str,
        *,
        executable: Path,
        url: str,
        output_path: Path,
        download_dir: Path,
        filename: str,
        connections: int,
        env: object,
        existing_task_id: str = "",
        use_registry: bool = True,
        max_download_limit_kib: int = 0,
    ) -> FakeDriver:
        self.kwargs_seen.append(
            {
                "manager_id": manager_id,
                "executable": executable,
                "url": url,
                "output_path": output_path,
                "download_dir": download_dir,
                "filename": filename,
                "connections": connections,
                "env": env,
                "existing_task_id": existing_task_id,
                "max_download_limit_kib": max_download_limit_kib,
            }
        )
        self.connections_seen.append(connections)
        if self.raise_missing:
            raise ManagerError(
                "The download manager is not installed.",
                hint="Set its program path in the Benchmark tab.",
                code="manager_unavailable",
            )
        fail_message = None
        if url in self.fail_always:
            fail_message = self.fail_always[url]
        elif self.failures.get(url):
            fail_message = self.failures[url].pop(0)
        driver = FakeDriver(
            manager_id,
            url=url,
            output_path=output_path,
            size=self.sizes.get(url, 256),
            factory=self,
            fail_message=fail_message,
            block=self.block_all or url in self.block_urls,
            poll_note=self.poll_note,
        )
        self.created.append(driver)
        return driver


class FakeManagerInfo:
    def __init__(self, manager_id: str, *, missing: bool = False):
        manager = get_manager(manager_id)
        self.name = manager.name
        self.capabilities = manager.capabilities
        if missing:
            self.ready = False
            self.executable = None
            self.message = "The download manager is not installed."
            self.note = "Set its program path in the Benchmark tab."
        else:
            self.ready = True
            self.executable = Path("C:/fake") / f"{manager_id}.exe"
            self.message = ""
            self.note = ""
        self.id = manager_id


class QueueTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-queue-")
        self.root = Path(self._temp.name)
        self.downloads = self.root / "downloads"
        self.downloads.mkdir()
        self.store = QueueStore(self.root / "queue")
        self._engines: list[DownloadQueue] = []

    def tearDown(self) -> None:
        for engine in self._engines:
            try:
                engine.shutdown(timeout=5)
            except Exception:
                pass
        self._temp.cleanup()

    def _settings(self, **overrides: object) -> dict[str, object]:
        base = QueueSettings(
            download_dir=str(self.downloads),
            retry_interval_seconds=0.05,
            max_simultaneous=2,
            max_per_host=2,
        )
        data = base.__dict__.copy()
        data.update(overrides)
        return data

    def _engine(
        self,
        resolver_fn,
        factory: FakeFactory | None = None,
        *,
        settings: dict[str, object] | None = None,
        store: QueueStore | None = None,
        use_real_driver: bool = False,
        **kwargs: object,
    ) -> tuple[DownloadQueue, list[str]]:
        store = store or self.store
        store.save_settings(settings if settings is not None else self._settings())
        calls: list[str] = []

        class FakeResolver:
            def resolve(inner_self, url: str) -> ResolveResult:
                calls.append(url)
                return resolver_fn(url, len(calls))

        factory_obj = factory or FakeFactory()
        if not use_real_driver:
            for url, size in factory_obj.sizes.items():
                pass
        options: dict[str, object] = dict(
            resolver_factory=lambda: FakeResolver(),
            env={"PATH": os.environ.get("PATH", ""), "GOFILE_TOKEN": "super-secret-token"},
            use_registry=False,
            poll_interval=0.02,
            stable_seconds=0.04,
            full_grace_seconds=0.5,
            preallocated_stable_seconds=0.15,
            stall_timeout=5.0,
            autostart=False,
        )
        if not use_real_driver:
            options["driver_factory"] = factory_obj
            options.setdefault(
                "manager_info_factory",
                lambda mid: FakeManagerInfo(mid, missing=mid in factory_obj.manager_missing),
            )
        options.update(kwargs)
        engine = DownloadQueue(store, **options)
        self._engines.append(engine)
        return engine, calls

    def _wait_item(self, engine: DownloadQueue, item_id: str, status: str, timeout: float = 6.0) -> QueueItem:
        deadline = time.monotonic() + timeout
        item = engine.get_item(item_id)
        while time.monotonic() < deadline:
            item = engine.get_item(item_id)
            if item is not None and item.status == status:
                return item
            time.sleep(0.02)
        self.fail(f"Item {item_id} did not reach {status}; last={item}")


class QueueModelsAndStoreTests(QueueTestCase):
    def test_settings_store_roundtrip_and_corruption(self) -> None:
        store = QueueStore(self.root / "qstore")
        defaults = store.load_settings()
        self.assertEqual(defaults.mode, "parallel")
        self.assertEqual(defaults.max_simultaneous, 2)
        self.assertEqual(defaults.connections_per_download, 4)
        self.assertEqual(defaults.default_manager, "auto")
        self.assertEqual(defaults.routing_preference, "balanced")
        self.assertTrue(defaults.auto_retry)
        self.assertTrue(defaults.notify_completed)
        saved = store.save_settings(
            {
                "download_dir": str(self.downloads),
                "max_simultaneous": 3,
                "connections_per_download": 8,
                "mode": "sequential",
                "auto_retry": False,
                "retry_limit": 5,
                "retry_interval_seconds": 30,
                "organize_by_provider": True,
                "theme": "dark",
                "notify_started": False,
                "default_manager": "motrix",
                "routing_preference": "resume",
            }
        )
        self.assertEqual(saved.download_dir, str(self.downloads))
        self.assertEqual(saved.max_simultaneous, 3)
        self.assertEqual(saved.mode, "sequential")
        self.assertEqual(saved.effective_concurrency, 1)
        self.assertFalse(saved.auto_retry)
        self.assertEqual(saved.retry_limit, 5)
        self.assertEqual(saved.retry_interval_seconds, 30.0)
        self.assertTrue(saved.organize_by_provider)
        self.assertEqual(saved.theme, "dark")
        self.assertFalse(saved.notify_started)
        self.assertEqual(saved.default_manager, "motrix")
        self.assertEqual(saved.routing_preference, "resume")
        reloaded = store.load_settings()
        self.assertEqual(reloaded, saved)
        # Bad values are sanitized instead of trusted.
        bad = store.save_settings({
            "max_simultaneous": 99,
            "mode": "weird",
            "default_manager": "bad",
            "routing_preference": "bad",
            "theme": "neon",
        })
        self.assertEqual(bad.max_simultaneous, 2)
        self.assertEqual(bad.mode, "parallel")
        self.assertEqual(bad.default_manager, "auto")
        self.assertEqual(bad.routing_preference, "balanced")
        self.assertEqual(bad.theme, "light")
        # Corrupt JSON is ignored safely.
        store.settings_path.write_text("{not json", encoding="utf-8")
        self.assertEqual(store.load_settings().mode, "parallel")
        store.state_path.write_text("{bad", encoding="utf-8")
        self.assertEqual(store.load_state(), [])

    def test_items_history_notifications_roundtrip(self) -> None:
        engine, _ = self._engine(lambda url, n: ready_result(final_url=url))
        item = engine.add_resolved(ready_result(final_url="https://cdn.test/a.bin?token=abc"), manager_id="motrix")
        packed = item.to_dict()
        clone = QueueItem.from_dict(packed)
        self.assertEqual(clone.filename, "file.bin")
        self.assertEqual(clone.manager_id, "motrix")
        self.assertEqual(clone.status, "Waiting")
        self.assertEqual(clone.progress_percent, 0.0)
        # Persisted state contains the link locally, but never environment tokens.
        state_text = (self.store.root / "state.json").read_text(encoding="utf-8")
        self.assertIn("cdn.test", state_text)
        self.assertNotIn("super-secret-token", state_text)
        stored = self.store.load_state()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0].id, item.id)
        # Corrupt individual entries are skipped.
        (self.store.root / "state.json").write_text('{"items":[{"id":"ok","original_url":"https://x.test/"}, 5]}', encoding="utf-8")
        self.assertEqual(len(self.store.load_state()), 1)
        self.assertEqual(self.store.load_history(), [])
        self.assertEqual(self.store.load_notifications(), [])

    def test_filename_helpers_destination_and_cleanup(self) -> None:
        self.assertEqual(sanitize_provider_folder('A/B:C*?"<>|'), "A_B_C______")
        path, name, renamed = unique_output_path(self.downloads, "file.bin")
        self.assertFalse(renamed)
        self.assertEqual(name, "file.bin")
        path.write_bytes(b"existing")
        path2, name2, renamed2 = unique_output_path(self.downloads, "file.bin")
        self.assertTrue(renamed2)
        self.assertEqual(name2, "file (1).bin")
        self.assertNotEqual(path, path2)
        reserved = {str(path2)}
        path3, name3, _ = unique_output_path(self.downloads, "file.bin", reserved=reserved)
        self.assertEqual(name3, "file (2).bin")
        target = self.downloads / "target.bin"
        target.write_bytes(b"part")
        part = Path(str(target) + ".part")
        ctrl = Path(str(target) + ".aria2")
        other = self.downloads / "other.bin"
        backup = self.downloads / "target.bin.backup"
        part.write_bytes(b"p")
        ctrl.write_bytes(b"c")
        other.write_bytes(b"keep")
        backup.write_bytes(b"keep-backup")
        removed = cleanup_partial_files(target, remove_target=True)
        self.assertTrue(removed)
        self.assertFalse(target.exists())
        self.assertFalse(part.exists())
        self.assertFalse(ctrl.exists())
        self.assertTrue(other.exists())
        self.assertTrue(backup.exists())
        reserved_path, reserved_name, _ = unique_output_path(self.downloads, "other.bin")
        self.assertFalse(reserved_path.exists())
        self.assertEqual(reserved_name, "other (1).bin")
        reserved_path.write_bytes(b"reserved")
        skipped, skipped_name, _ = unique_output_path(
            self.downloads, "other.bin", reserved={str(reserved_path)}
        )
        self.assertFalse(skipped.exists())
        self.assertEqual(skipped_name, "other (2).bin")
        with self.assertRaises(QueueError):
            validate_download_directory("")
        blocker = self.downloads / "afile"
        blocker.write_text("x", encoding="utf-8")
        with self.assertRaises(QueueError):
            validate_download_directory(blocker)
        self.assertEqual(validate_download_directory(self.downloads), self.downloads.resolve())
        self.assertEqual(format_size(None), "Unknown size")
        self.assertEqual(format_size(0), "0 B")
        self.assertEqual(format_eta(None), "—")
        self.assertEqual(format_eta(65), "1 min 05 s")

    def test_classify_error_table(self) -> None:
        cases = [
            ("aria2c exited with code 6. network problem", "", "temporary", True),
            ("aria2c exited with code 2. timeout", "", "temporary", True),
            ("aria2c exited with code 29. server overloaded", "", "temporary", True),
            ("aria2c exited with code 3. 404 not found", "", "expired", False),
            ("aria2c exited with code 22. HTTP 403", "", "expired", False),
            ("HTTP 503 Service Unavailable", "", "temporary", True),
            ("HTTP 429 Too Many Requests", "", "rate_limit", True),
            ("403 Forbidden: signed URL expired", "", "expired", False),
            ("No space left on device", "", "disk", False),
            ("checksum mismatch", "", "integrity", False),
            ("Access is denied.", "manager_unavailable", "manager", False),
            ("Something odd happened", "", "permanent", False),
        ]
        for message, code, kind, temporary in cases:
            with self.subTest(message=message):
                got_kind, got_temp, _manual = classify_error(message, code=code)
                self.assertEqual(got_kind, kind)
                self.assertEqual(got_temp, temporary)


class QueueEngineTests(QueueTestCase):
    def test_parallel_limits_priority_and_different_managers(self) -> None:
        factory = FakeFactory()

        def resolve(url: str, call: int) -> ResolveResult:
            index = url.rsplit("/", 1)[-1]
            result = ready_result(
                input_url=url,
                final_url=f"https://cdn.test/{index}.bin",
                filename=f"file-{index}.bin",
                size=400 + call,
                provider="HostA" if index in {"a", "b"} else "HostB",
                host="host-a.test" if index in {"a", "b"} else "host-b.test",
            )
            factory.sizes[result.final_url] = result.size_bytes or 0
            return result

        settings = self._settings(max_simultaneous=2, max_per_host=2)
        engine, _ = self._engine(resolve, factory, settings=settings)
        items = engine.add_links(
            ["https://host-a.test/share/a", "https://host-a.test/share/b", "https://host-b.test/share/c"],
            manager_id="aria2",
        )
        self.assertEqual(len(items), 3)
        engine.set_priority(items[2].id, "High")
        engine.set_priority(items[1].id, "Low")
        self.assertIsNone(engine.set_manager(items[0].id, "idm"))
        self.assertIsNone(engine.set_manager(items[1].id, "motrix"))
        engine.start()
        for item in items:
            self._wait_item(engine, item.id, "Completed")
        self.assertLessEqual(factory.max_active, 2)
        # High priority item C must start first even though it was added last.
        self.assertEqual(factory.start_log[0][0], "https://cdn.test/c.bin")
        self.assertEqual(factory.start_log[0][1], "aria2")
        managers = {entry[0].rsplit("/", 1)[-1]: entry[1] for entry in factory.start_log}
        self.assertEqual(managers["a.bin"], "idm")
        self.assertEqual(managers["b.bin"], "motrix")
        self.assertEqual(managers["c.bin"], "aria2")
        view = engine.snapshot()
        self.assertEqual(view.completed_count, 3)
        self.assertEqual(view.overall_progress, 100.0)
        self.assertEqual(len(view.history), 3)
        kinds = [n.kind for n in view.notifications]
        self.assertIn("started", kinds)
        self.assertIn("completed", kinds)
        self.assertIn("queue_completed", kinds)
        for item in view.items:
            self.assertTrue(Path(item.output_path).is_file())
            self.assertEqual(Path(item.output_path).stat().st_size, item.size_bytes)
        # History newest first and completed entries carry manager ids.
        self.assertTrue(all(entry.status == "Completed" for entry in view.history))

    def test_sequential_mode_and_simultaneous_cap(self) -> None:
        factory = FakeFactory()

        def resolve(url: str, call: int) -> ResolveResult:
            name = f"seq{call}.bin"
            result = ready_result(
                input_url=url,
                final_url=f"https://cdn.test/{name}",
                filename=name,
                size=300,
                provider="Host",
                host="host-a.test",
            )
            factory.sizes[result.final_url] = 300
            return result

        engine, _ = self._engine(resolve, factory, settings=self._settings(mode="sequential", max_simultaneous=4, max_per_host=3))
        items = engine.add_links(["https://host-a.test/1", "https://host-a.test/2"], manager_id="aria2")
        engine.start()
        for item in items:
            self._wait_item(engine, item.id, "Completed")
        self.assertEqual(factory.max_active, 1)
        self.assertEqual([entry[0].rsplit("/", 1)[-1] for entry in factory.start_log], ["seq1.bin", "seq2.bin"])

    def test_host_limit_avoids_parallel_requests_to_same_host(self) -> None:
        factory = FakeFactory()

        def resolve(url: str, call: int) -> ResolveResult:
            result = ready_result(
                input_url=url,
                final_url=f"https://cdn.test/host{call}.bin",
                filename=f"host{call}.bin",
                size=320,
                provider="Host",
                host="same.test",
            )
            factory.sizes[result.final_url] = 320
            return result

        engine, _ = self._engine(resolve, factory, settings=self._settings(max_simultaneous=3, max_per_host=1))
        items = engine.add_links(["https://same.test/1", "https://same.test/2", "https://same.test/3"], manager_id="aria2")
        engine.start()
        for item in items:
            self._wait_item(engine, item.id, "Completed")
        self.assertEqual(factory.max_active, 1)
        self.assertEqual(factory.connections_seen[0], 4)

    def test_connection_limit_is_passed_to_manager(self) -> None:
        factory = FakeFactory()
        result = ready_result(final_url="https://cdn.test/conn.bin", filename="conn.bin", size=200)
        factory.sizes[result.final_url] = 200
        engine, _ = self._engine(lambda url, n: result, factory, settings=self._settings(connections_per_download=8))
        item = engine.add_resolved(result, manager_id="aria2")
        engine.start()
        self._wait_item(engine, item.id, "Completed")
        self.assertEqual(factory.connections_seen, [8])
        # Provider tokens are removed from the child environment passed to managers.
        env_seen = factory.kwargs_seen[0]["env"]
        self.assertIsInstance(env_seen, dict)
        self.assertNotIn("GOFILE_TOKEN", env_seen)  # type: ignore[operator]

    def test_pause_resume_cancel_remove_and_clear_completed(self) -> None:
        factory = FakeFactory()
        result = ready_result(input_url="https://host.test/share/pause", final_url="https://cdn.test/pause.bin", filename="pause.bin", size=2000)
        factory.sizes[result.final_url] = 2000
        engine, _ = self._engine(lambda url, n: result, factory, settings=self._settings(max_simultaneous=1, max_per_host=1))
        item = engine.add_resolved(result, manager_id="aria2")
        engine.start()
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            current = engine.get_item(item.id)
            if current and current.status == "Downloading" and current.downloaded_bytes > 0:
                break
            time.sleep(0.02)
        current = engine.get_item(item.id)
        self.assertEqual(current.status, "Downloading")
        self.assertIsNone(engine.pause_item(item.id))
        paused = self._wait_item(engine, item.id, "Paused")
        self.assertTrue(Path(paused.output_path).exists())
        self.assertEqual(engine.snapshot().paused_count, 1)
        self.assertIsNone(engine.resume_item(item.id))
        completed = self._wait_item(engine, item.id, "Completed")
        self.assertEqual(completed.downloaded_bytes, 2000)
        kinds = [n.kind for n in engine.snapshot().notifications]
        self.assertIn("resumed", kinds)
        self.assertIn("interrupted", kinds)
        self.assertTrue(Path(completed.output_path).is_file())

        # Cancel an active aria2 download: partial file is cleaned.
        factory.block_urls.add("https://cdn.test/cancel.bin")
        cancel_result = ready_result(input_url="https://host.test/share/cancel", final_url="https://cdn.test/cancel.bin", filename="cancel.bin", size=1000)
        factory.sizes[cancel_result.final_url] = 1000
        cancel_item = engine.add_resolved(cancel_result, manager_id="aria2")
        self._wait_item(engine, cancel_item.id, "Downloading")
        self.assertIsNone(engine.cancel_item(cancel_item.id))
        cancelled = self._wait_item(engine, cancel_item.id, "Cancelled")
        self.assertFalse(Path(cancelled.output_path).exists())
        self.assertTrue(any(n.kind == "failed" for n in engine.snapshot().notifications) is False)

        # Remove a waiting item, and clear completed items without deleting files.
        waiting_result = ready_result(input_url="https://host.test/share/wait", final_url="https://cdn.test/wait.bin", filename="wait.bin", size=100)
        factory.sizes[waiting_result.final_url] = 100
        waiting = engine.add_resolved(waiting_result, manager_id="aria2")
        engine.remove_item(waiting.id)
        self.assertIsNone(engine.get_item(waiting.id))
        engine.clear_completed()
        self.assertIsNone(engine.get_item(item.id))
        self.assertTrue(Path(completed.output_path).is_file())
        self.assertEqual(len(engine.snapshot().history), 2)

        # FDM is untracked: it launches but never completes automatically, and pause is refused.
        fdm_result = ready_result(input_url="https://host.test/share/fdm", final_url="https://cdn.test/fdm.bin", filename="fdm.bin", size=100)
        engine.update_settings({"max_simultaneous": 2, "max_per_host": 2})
        fdm = engine.add_resolved(fdm_result, manager_id="fdm")
        self._wait_item(engine, fdm.id, "Downloading")
        self.assertFalse(engine.get_item(fdm.id).tracking)
        message = engine.pause_item(fdm.id)
        self.assertIsNotNone(message)
        self.assertIn("does not support pause", message)
        self.assertEqual(engine.get_item(fdm.id).status, "Downloading")
        engine.cancel_item(fdm.id)
        self._wait_item(engine, fdm.id, "Cancelled")

    def test_cancel_and_remove_keep_unmanaged_partials(self) -> None:
        jd_target = self.downloads / "jd-target.tar"
        jd_part = self.downloads / "jd-target.tar.part"
        aria_target = self.downloads / "aria-target.bin"
        aria_part = self.downloads / "aria-target.bin.aria2"
        for path in (jd_target, jd_part, aria_target, aria_part):
            path.write_bytes(b"partial")
        self.store.save_settings(self._settings(delete_temp_on_cancel=True))
        self.store.save_state(
            [
                QueueItem(
                    id="jd1",
                    name="jd-target",
                    filename="jd-target.tar",
                    source_filename="jd-target.tar",
                    original_url="https://host.test/jd",
                    resolved_url="https://cdn.test/jd-target.tar",
                    manager_id="jdownloader",
                    status="Paused",
                    size_bytes=7,
                    target_dir=str(self.downloads),
                    output_path=str(jd_target),
                    needs_resolve=False,
                ),
                QueueItem(
                    id="ar1",
                    name="aria-target",
                    filename="aria-target.bin",
                    source_filename="aria-target.bin",
                    original_url="https://host.test/aria",
                    resolved_url="https://cdn.test/aria-target.bin",
                    manager_id="aria2",
                    status="Paused",
                    size_bytes=7,
                    target_dir=str(self.downloads),
                    output_path=str(aria_target),
                    needs_resolve=False,
                ),
            ]
        )
        engine = DownloadQueue(
            self.store,
            resolver_factory=lambda: FakeResolver({}),
            driver_factory=FakeFactory(),
            manager_info_factory=lambda mid: FakeManagerInfo(mid),
            env={"PATH": os.environ.get("PATH", "")},
            use_registry=False,
            poll_interval=0.02,
            autostart=False,
        )
        self._engines.append(engine)
        # JDownloader runs outside the app: cancel must not delete its files.
        self.assertIsNone(engine.cancel_item("jd1"))
        self.assertEqual(engine.get_item("jd1").status, "Cancelled")
        self.assertTrue(jd_target.is_file() and jd_part.is_file())
        # aria2 partial files belong to the app and are cleaned when requested.
        self.assertIsNone(engine.remove_item("ar1"))
        self.assertIsNone(engine.get_item("ar1"))
        self.assertFalse(aria_target.exists() or aria_part.exists())

    def test_retry_temporary_bounded_and_disabled(self) -> None:
        factory = FakeFactory()
        result = ready_result(input_url="https://host.test/share/retry", final_url="https://cdn.test/retry.bin", filename="retry.bin", size=100)
        factory.sizes[result.final_url] = 100
        factory.failures[result.final_url] = [
            "aria2c exited with code 6. network problem",
            "aria2c exited with code 2. timeout",
        ]
        engine, _ = self._engine(
            lambda url, n: result,
            factory,
            settings=self._settings(max_simultaneous=1, max_per_host=1, auto_retry=True, retry_limit=2, retry_interval_seconds=0.05),
        )
        item = engine.add_resolved(result, manager_id="aria2")
        engine.start()
        done = self._wait_item(engine, item.id, "Completed")
        self.assertEqual(done.attempts, 3)
        self.assertEqual(done.retry_count, 2)
        self.assertEqual(len([d for d in factory.created if d.url == result.final_url]), 3)
        kinds = [n.kind for n in engine.snapshot().notifications]
        self.assertGreaterEqual(kinds.count("interrupted"), 2)

        # Always failing download stops after retry_limit retries.
        fail_url = "https://cdn.test/fail.bin"
        fail_result = ready_result(input_url="https://host.test/share/fail", final_url=fail_url, filename="fail.bin", size=100)
        factory.sizes[fail_url] = 100
        factory.fail_always[fail_url] = "aria2c exited with code 7. network connection closed"
        engine.update_settings({"retry_limit": 2})
        failed_item = engine.add_resolved(fail_result, manager_id="aria2")
        failed = self._wait_item(engine, failed_item.id, "Failed", timeout=8)
        self.assertTrue(failed.manual_action_required)
        self.assertEqual(failed.attempts, 3)
        self.assertEqual(failed.retry_count, 2)
        self.assertIn("Retry limit reached", failed.error)
        time.sleep(0.25)
        self.assertEqual(engine.get_item(failed_item.id).attempts, 3)
        # Manual retry resets the budget and fails again without looping forever.
        factory.fail_always.pop(fail_url)
        self.assertIsNone(engine.retry_item(failed_item.id))
        retried = self._wait_item(engine, failed_item.id, "Completed")
        self.assertEqual(retried.attempts, 1)
        self.assertTrue(any(e.status == "Failed" for e in engine.snapshot().history))

        # Automatic retry disabled: temporary failure becomes Failed at once.
        off_url = "https://cdn.test/off.bin"
        off_result = ready_result(input_url="https://host.test/share/off", final_url=off_url, filename="off.bin", size=90)
        factory.sizes[off_url] = 90
        factory.fail_always[off_url] = "timed out while connecting"
        engine.update_settings({"auto_retry": False})
        off_item = engine.add_resolved(off_result, manager_id="aria2")
        off_failed = self._wait_item(engine, off_item.id, "Failed")
        self.assertEqual(off_failed.attempts, 1)
        self.assertIn("Automatic retry is off", off_failed.error)

    def test_attempt_history_resets_on_restart_and_retry(self) -> None:
        factory = FakeFactory()
        url = "https://cdn.test/attempt.bin"
        result = ready_result(input_url="https://host.test/share/attempt", final_url=url, filename="attempt.bin", size=400)
        factory.sizes[url] = 400
        engine, _ = self._engine(
            lambda _url, _n: result,
            factory,
            settings=self._settings(
                max_simultaneous=1,
                max_per_host=1,
                auto_retry=False,
                retry_limit=0,
            ),
        )
        item = engine.add_resolved(result, manager_id="aria2")
        engine.start()
        self._wait_item(engine, item.id, "Completed")
        first = engine.snapshot().history[0]
        self.assertEqual(first.status, "Completed")
        self.assertIsNotNone(first.started_at)
        self.assertGreater(first.duration_seconds or 0.0, 0.0)
        self.assertGreater(first.average_speed_mib_s or 0.0, 0.0)

        # A restart starts a new measurement and does not carry the old peak.
        with engine._lock:
            _, current = engine._find_locked(item.id)
            assert current is not None
            current.peak_speed_mib_s = 77.0
        time.sleep(0.08)
        self.assertIsNone(engine.restart_item(item.id))
        self._wait_item(engine, item.id, "Completed")
        restarted = engine.snapshot().history[0]
        self.assertNotEqual(restarted.id, first.id)
        self.assertGreaterEqual(restarted.started_at or 0.0, first.finished_at or 0.0)
        self.assertGreater(restarted.duration_seconds or 0.0, 0.0)
        self.assertLess(restarted.peak_speed_mib_s or 0.0, 77.0)

        # Manual retry after a failure also starts a fresh attempt measurement.
        retry_url = "https://cdn.test/attempt-retry.bin"
        retry_result = ready_result(input_url="https://host.test/share/attempt-retry", final_url=retry_url, filename="attempt-retry.bin", size=400)
        factory.sizes[retry_url] = 400
        factory.failures[retry_url] = ["Something odd happened"]
        retry_item = engine.add_resolved(retry_result, manager_id="aria2")
        engine.start()
        self._wait_item(engine, retry_item.id, "Failed")
        failed_entry = engine.snapshot().history[0]
        with engine._lock:
            _, current = engine._find_locked(retry_item.id)
            assert current is not None
            current.peak_speed_mib_s = 88.0
        time.sleep(0.08)
        self.assertIsNone(engine.retry_item(retry_item.id))
        self._wait_item(engine, retry_item.id, "Completed")
        retried = engine.snapshot().history[0]
        self.assertEqual(retried.status, "Completed")
        self.assertGreaterEqual(retried.started_at or 0.0, failed_entry.finished_at or 0.0)
        self.assertGreater(retried.duration_seconds or 0.0, 0.0)
        self.assertGreater(retried.average_speed_mib_s or 0.0, 0.0)
        self.assertLess(retried.peak_speed_mib_s or 0.0, 88.0)

        # Changing the manager of a failed item starts a new measured attempt.
        change_url = "https://cdn.test/attempt-change.bin"
        change_result = ready_result(input_url="https://host.test/share/attempt-change", final_url=change_url, filename="attempt-change.bin", size=400)
        factory.sizes[change_url] = 400
        factory.failures[change_url] = ["Something odd happened"]
        change_item = engine.add_resolved(change_result, manager_id="aria2")
        engine.start()
        self._wait_item(engine, change_item.id, "Failed")
        change_failed = engine.snapshot().history[0]
        with engine._lock:
            _, current = engine._find_locked(change_item.id)
            assert current is not None
            current.peak_speed_mib_s = 66.0
        time.sleep(0.08)
        self.assertIsNone(engine.set_manager(change_item.id, "idm"))
        self._wait_item(engine, change_item.id, "Completed", timeout=8)
        changed = engine.snapshot().history[0]
        self.assertEqual(changed.manager_id, "idm")
        self.assertEqual(changed.status, "Completed")
        self.assertGreaterEqual(changed.started_at or 0.0, change_failed.finished_at or 0.0)
        self.assertGreater(changed.duration_seconds or 0.0, 0.0)
        self.assertLess(changed.peak_speed_mib_s or 0.0, 66.0)

    def test_expired_link_re_resolves_and_recovers(self) -> None:
        factory = FakeFactory()
        old_url = "https://cdn.test/old.bin?token=old"
        new_url = "https://cdn.test/new.bin?token=new"
        factory.sizes[old_url] = 100
        factory.sizes[new_url] = 100
        factory.fail_always[old_url] = "aria2c exited with code 3. HTTP 403 Forbidden: link expired"
        calls: list[int] = []

        def resolve(url: str, call: int) -> ResolveResult:
            calls.append(call)
            if call == 1:
                return ready_result(input_url=url, final_url=old_url, filename="expired.bin", size=100)
            return ready_result(input_url=url, final_url=new_url, filename="expired.bin", size=100)

        engine, resolver_calls = self._engine(
            resolve,
            factory,
            settings=self._settings(max_simultaneous=1, max_per_host=1, auto_retry=True, retry_limit=2, retry_interval_seconds=0.05),
        )
        original = "https://host.test/share/expired"
        item = engine.add_links([original], manager_id="aria2")[0]
        engine.start()
        done = self._wait_item(engine, item.id, "Completed", timeout=8)
        self.assertEqual(resolver_calls, [original, original])
        self.assertEqual(done.resolved_url, new_url)
        self.assertEqual(done.retry_count, 1)
        self.assertEqual(done.attempts, 2)
        self.assertTrue(Path(done.output_path).is_file())
        self.assertEqual(Path(done.output_path).stat().st_size, 100)

    def test_expired_link_failure_needs_manual_action(self) -> None:
        factory = FakeFactory()
        old_url = "https://cdn.test/old2.bin?token=old"
        factory.sizes[old_url] = 100
        factory.fail_always[old_url] = "aria2c exited with code 22. HTTP 403 Forbidden: expire"
        count: list[int] = []

        def resolve(url: str, call: int) -> ResolveResult:
            count.append(call)
            if call == 1:
                return ready_result(input_url=url, final_url=old_url, filename="expired2.bin", size=100)
            result = ready_result(input_url=url, final_url="https://host.test/verify", filename=None, size=None)
            result.state = ResolveState.NEEDS_ACTION
            result.kind = ContentKind.WEBPAGE
            result.message = "VikingFile asks for a verification step."
            result.hint = "Open the link in a browser, complete the step, then paste the final link."
            return result

        engine, _ = self._engine(
            resolve,
            factory,
            settings=self._settings(max_simultaneous=1, max_per_host=1, auto_retry=True, retry_limit=2, retry_interval_seconds=0.05),
        )
        item = engine.add_links(["https://host.test/share/verify"], manager_id="aria2")[0]
        engine.start()
        failed = self._wait_item(engine, item.id, "Failed", timeout=8)
        self.assertTrue(failed.manual_action_required)
        self.assertEqual(failed.error_kind, "needs_action")
        self.assertIn("verification", failed.error.lower())
        self.assertIn("action needed", failed.status_detail.lower())
        self.assertEqual(len(factory.created), 1)
        self.assertTrue(any(n.kind == "failed" for n in engine.snapshot().notifications))

    def test_resolution_failures_provider_and_temporary(self) -> None:
        def provider_down(url: str, call: int) -> ResolveResult:
            result = ready_result(input_url=url, final_url=url)
            result.state = ResolveState.FAILED
            result.kind = ContentKind.OTHER
            result.status = 404
            result.message = "The hosting provider says the file does not exist."
            result.hint = None
            return result

        factory = FakeFactory()
        engine, _ = self._engine(provider_down, factory, settings=self._settings(auto_retry=True, retry_interval_seconds=0.05, retry_limit=2))
        item = engine.add_links(["https://host.test/share/gone"], manager_id="aria2")[0]
        engine.start()
        failed = self._wait_item(engine, item.id, "Failed")
        self.assertTrue(failed.manual_action_required)
        self.assertEqual(factory.created, [])
        self.assertTrue(any(n.kind == "failed" for n in engine.snapshot().notifications))

        def resolver_raises(url: str, call: int) -> ResolveResult:
            raise ResolverError("Temporary network timeout while resolving.", hint="Try again.", code="timeout")

        engine2, calls2 = self._engine(
            resolver_raises,
            FakeFactory(),
            store=QueueStore(self.root / "queue2"),
            settings=self._settings(auto_retry=True, retry_limit=2, retry_interval_seconds=0.05),
        )
        item2 = engine2.add_links(["https://host.test/share/retry-resolve"], manager_id="aria2")[0]
        engine2.start()
        failed2 = self._wait_item(engine2, item2.id, "Failed", timeout=8)
        self.assertTrue(failed2.manual_action_required)
        self.assertGreaterEqual(len(calls2), 3)
        self.assertEqual(len(calls2), 3)
        self.assertIn("Retry limit reached", failed2.error)

    def test_missing_manager_is_permanent_and_manual(self) -> None:
        factory = FakeFactory()
        factory.manager_missing.add("motrix")
        result = ready_result(input_url="https://host.test/share/missing", final_url="https://cdn.test/missing.bin", filename="missing.bin", size=100)
        engine, _ = self._engine(lambda url, n: result, factory, settings=self._settings(auto_retry=True, retry_limit=2, retry_interval_seconds=0.05))
        item = engine.add_resolved(result, manager_id="motrix")
        engine.start()
        failed = self._wait_item(engine, item.id, "Failed")
        self.assertTrue(failed.manual_action_required)
        self.assertEqual(failed.error_kind, "manager")
        self.assertIn("not installed", failed.error)
        self.assertEqual(len(factory.created), 0)
        self.assertEqual(failed.attempts, 1)
        # A manager that fails at launch is also permanent and manual.
        factory.raise_missing = True
        result2 = ready_result(input_url="https://host.test/share/missing2", final_url="https://cdn.test/missing2.bin", filename="missing2.bin", size=100)
        second = engine.add_resolved(result2, manager_id="aria2")
        failed2 = self._wait_item(engine, second.id, "Failed")
        self.assertEqual(failed2.error_kind, "manager")
        self.assertIn("not installed", failed2.error)
        # Changing manager moves the failed item back to Waiting and retries.
        factory.raise_missing = False
        factory.sizes[result.final_url] = 100
        self.assertIsNone(engine.set_manager(item.id, "aria2"))
        completed = self._wait_item(engine, item.id, "Completed")
        self.assertEqual(completed.manager_id, "aria2")

    def test_duplicate_filenames_provider_folders_and_restart_completed(self) -> None:
        factory = FakeFactory()

        def resolve(url: str, call: int) -> ResolveResult:
            name = f"part{call}.bin"
            result = ready_result(
                input_url=url,
                final_url=f"https://cdn.test/{name}",
                filename="same.bin",
                size=300,
                provider="VikingFile",
                host="vikingfile.com",
            )
            factory.sizes[result.final_url] = 300
            return result

        # Pre-existing file must never be overwritten.
        existing_dir = self.downloads / "VikingFile"
        existing_dir.mkdir()
        (existing_dir / "same.bin").write_bytes(b"original-user-file")
        engine, _ = self._engine(
            resolve,
            factory,
            settings=self._settings(organize_by_provider=True, max_simultaneous=1, max_per_host=1),
        )
        items = engine.add_links(["https://vikingfile.com/f/1", "https://vikingfile.com/f/2"], manager_id="aria2")
        engine.start()
        first = self._wait_item(engine, items[0].id, "Completed")
        second = self._wait_item(engine, items[1].id, "Completed")
        self.assertEqual(first.target_dir, str(existing_dir.resolve()))
        self.assertEqual((existing_dir / "same.bin").read_bytes(), b"original-user-file")
        names = sorted([Path(first.output_path).name, Path(second.output_path).name])
        self.assertEqual(names, ["same (1).bin", "same (2).bin"])
        for item in (first, second):
            self.assertEqual(Path(item.output_path).stat().st_size, 300)
            self.assertTrue(any("avoid overwriting" in n for n in item.notes) or item.id == first.id)
        self.assertTrue(any("avoid overwriting" in n for n in second.notes))
        # Restarting a completed download creates another unique file and keeps the old one.
        self.assertIsNone(engine.restart_item(first.id))
        restarted = self._wait_item(engine, first.id, "Completed")
        self.assertNotEqual(restarted.output_path, first.output_path)
        self.assertTrue(Path(first.output_path).is_file())
        self.assertTrue(Path(restarted.output_path).is_file())
        self.assertEqual(Path(restarted.output_path).name, "same (3).bin")

    def test_notification_preferences_history_clear_and_log_redaction(self) -> None:
        factory = FakeFactory()
        secret_url = "https://cdn.test/pref.bin?token=top-secret-value"
        result = ready_result(final_url=secret_url, filename="pref.bin", size=100)
        factory.sizes[secret_url] = 100
        settings = self._settings(
            notify_completed=False,
            notify_queue_completed=False,
            notify_started=True,
            max_simultaneous=1,
            max_per_host=1,
        )
        engine, _ = self._engine(lambda url, n: result, factory, settings=settings)
        item = engine.add_resolved(result, manager_id="aria2")
        with self.assertLogs("vikingfile_resolver.queue_engine", level=logging.INFO) as captured:
            engine.start()
            self._wait_item(engine, item.id, "Completed")
        kinds = [n.kind for n in engine.snapshot().notifications]
        self.assertIn("started", kinds)
        self.assertNotIn("completed", kinds)
        self.assertNotIn("queue_completed", kinds)
        joined_logs = "\n".join(captured.output)
        self.assertNotIn("top-secret-value", joined_logs)
        self.assertNotIn("super-secret-token", joined_logs)
        files_text = ""
        for path in self.store.root.glob("*.json"):
            files_text += path.read_text(encoding="utf-8")
        self.assertNotIn("super-secret-token", files_text)
        self.assertEqual(len(engine.snapshot().history), 1)
        engine.clear_history()
        self.assertEqual(engine.snapshot().history, [])
        engine.clear_notifications()
        self.assertEqual(engine.snapshot().notifications, [])
        # Invalid link input and invalid resolved results are rejected clearly.
        with self.assertRaises(QueueError):
            engine.add_links("   \n  ")
        with self.assertRaises(QueueError):
            engine.add_links("ftp://bad.test/file")
        blocker = self.root / "not-a-folder"
        blocker.write_text("file", encoding="utf-8")
        with self.assertRaises(QueueError):
            engine.update_settings({"download_dir": str(blocker)})
        self.assertEqual(engine.settings.download_dir, str(self.downloads))
        not_ready = ResolveResult(
            input_url="https://host.test/x",
            final_url="",
            status=404,
            state=ResolveState.FAILED,
            kind=ContentKind.OTHER,
        )
        with self.assertRaises(QueueError):
            engine.add_resolved(not_ready)

    def test_pause_all_resume_all_and_manager_change_rules(self) -> None:
        factory = FakeFactory()

        def resolve(url: str, call: int) -> ResolveResult:
            result = ready_result(
                input_url=url,
                final_url=f"https://cdn.test/all{call}.bin",
                filename=f"all{call}.bin",
                size=500,
            )
            factory.sizes[result.final_url] = 500
            return result

        engine, _ = self._engine(resolve, factory, settings=self._settings(max_simultaneous=1, max_per_host=1))
        items = engine.add_links(["https://host.test/1", "https://host.test/2"], manager_id="aria2")
        engine.start()
        self._wait_item(engine, items[0].id, "Downloading")
        self.assertIsNone(engine.pause_all())
        for item in items:
            self._wait_item(engine, item.id, "Paused")
        self.assertEqual(engine.snapshot().paused_count, 2)
        self.assertIsNone(engine.pause_item(items[0].id))
        self.assertIsNotNone(engine.resume_item(items[0].id + "missing"))
        self.assertIsNone(engine.resume_all())
        for item in items:
            self._wait_item(engine, item.id, "Completed")
        # Completed items can be restarted, but cannot change manager or retry failed rules.
        self.assertIsNotNone(engine.set_manager(items[0].id, "idm"))
        self.assertIsNotNone(engine.retry_item(items[0].id))
        self.assertIsNotNone(engine.set_priority(items[0].id, "Urgent"))
        self.assertTrue(engine.move_item(items[0].id, 0))
        self.assertIsNone(engine.restart_item(items[0].id))
        self._wait_item(engine, items[0].id, "Completed")

    def test_file_monitor_and_preallocated_completion_checks(self) -> None:
        factory = FakeFactory()
        idm_url = "https://cdn.test/idm.bin"
        pre_url = "https://cdn.test/pre.bin"
        idm_result = ready_result(input_url="https://host.test/share/idm", final_url=idm_url, filename="idm.bin", size=400)
        pre_result = ready_result(input_url="https://host.test/share/pre", final_url=pre_url, filename="pre.bin", size=1000)
        factory.sizes[idm_url] = 400
        factory.sizes[pre_url] = 1000
        factory.preallocate_urls.add(pre_url)
        engine, _ = self._engine(
            lambda url, n: idm_result,
            factory,
            settings=self._settings(max_simultaneous=1, max_per_host=1),
        )
        idm_item = engine.add_resolved(idm_result, manager_id="idm")
        pre_item = engine.add_resolved(pre_result, manager_id="jdownloader")
        engine.start()
        # IDM/JDownloader have no completion API: completion comes from the exact file size.
        done_idm = self._wait_item(engine, idm_item.id, "Completed")
        self.assertEqual(Path(done_idm.output_path).stat().st_size, 400)
        self._wait_item(engine, pre_item.id, "Downloading")
        # While the preallocated file is still being written (mtime changes), it must not complete.
        time.sleep(0.12)
        current = engine.get_item(pre_item.id)
        self.assertEqual(current.status, "Downloading")
        self.assertLess(current.downloaded_bytes, 1000)
        done_pre = self._wait_item(engine, pre_item.id, "Completed", timeout=6)
        self.assertEqual(Path(done_pre.output_path).stat().st_size, 1000)
        self.assertGreater(factory.created[-1].touch_count, 2)

    def test_file_monitor_stall_re_resolves_and_manual_retry_recovers(self) -> None:
        factory = FakeFactory()
        original = "https://host.test/share/stall"
        old_url = "https://cdn.test/stall-old.bin"
        new_url = "https://cdn.test/stall-new.bin"
        factory.sizes[old_url] = 400
        factory.sizes[new_url] = 400
        factory.block_urls.add(old_url)

        def resolve(url: str, call: int) -> ResolveResult:
            return ready_result(
                input_url=url,
                final_url=old_url if call == 1 else new_url,
                filename="stalled.bin",
                size=400,
            )

        engine, calls = self._engine(
            resolve,
            factory,
            settings=self._settings(
                max_simultaneous=1,
                max_per_host=1,
                auto_retry=True,
                retry_limit=1,
                retry_interval_seconds=0.05,
            ),
            stall_timeout=0.5,
        )
        item = engine.add_links([original], manager_id="idm")[0]
        engine.start()
        # A file-monitored manager cannot report HTTP errors; a stall uses the
        # bounded re-resolution path and recovers with the fresh link.
        done = self._wait_item(engine, item.id, "Completed", timeout=8)
        self.assertEqual(calls, [original, original])
        self.assertEqual(done.resolved_url, new_url)
        self.assertEqual(done.retry_count, 1)

        # With automatic retry off, the stall fails as action needed; a manual
        # Retry re-resolves the original link and succeeds.
        factory2 = FakeFactory()
        old_url2 = "https://cdn.test/stall2-old.bin"
        new_url2 = "https://cdn.test/stall2-new.bin"
        factory2.sizes[old_url2] = 400
        factory2.sizes[new_url2] = 400
        factory2.block_urls.add(old_url2)
        calls2: list[str] = []

        def resolve2(url: str, call: int) -> ResolveResult:
            calls2.append(url)
            return ready_result(
                input_url=url,
                final_url=old_url2 if call == 1 else new_url2,
                filename="stalled2.bin",
                size=400,
            )

        engine2, _ = self._engine(
            resolve2,
            factory2,
            store=QueueStore(self.root / "queue-stall-manual"),
            settings=self._settings(
                max_simultaneous=1,
                max_per_host=1,
                auto_retry=False,
                retry_limit=2,
            ),
            stall_timeout=0.5,
        )
        item2 = engine2.add_links([original], manager_id="jdownloader")[0]
        engine2.start()
        failed = self._wait_item(engine2, item2.id, "Failed", timeout=8)
        self.assertEqual(failed.error_kind, "expired")
        self.assertTrue(failed.manual_action_required)
        self.assertTrue(failed.needs_resolve)
        self.assertIn("may have expired", failed.error.lower())
        self.assertEqual(len(calls2), 1)
        self.assertIsNone(engine2.retry_item(item2.id))
        done2 = self._wait_item(engine2, item2.id, "Completed", timeout=8)
        self.assertEqual(len(calls2), 2)
        self.assertEqual(done2.resolved_url, new_url2)

    def test_untracked_handoff_can_be_marked_completed_by_user(self) -> None:
        factory = FakeFactory()
        fdm_url = "https://cdn.test/fdm-done.bin"
        fdm_result = ready_result(final_url=fdm_url, filename="fdm-done.bin", size=120)
        factory.sizes[fdm_url] = 120
        engine, _ = self._engine(
            lambda url, n: fdm_result,
            factory,
            settings=self._settings(max_simultaneous=1, max_per_host=1),
        )
        fdm = engine.add_resolved(fdm_result, manager_id="fdm")
        engine.start()
        self._wait_item(engine, fdm.id, "Downloading")
        self.assertIn("not tracked", engine.get_item(fdm.id).status_detail.lower())
        self.assertNotIn("queue_completed", [n.kind for n in engine.snapshot().notifications])
        # A file at the planned path is unverified for an untracked handoff and is not hashed.
        assert (done_path := engine.get_item(fdm.id).output_path)
        Path(done_path).write_bytes(b"planned path bytes")
        self.assertIsNone(engine.mark_completed(fdm.id))
        done = engine.get_item(fdm.id)
        self.assertEqual(done.status, "Completed")
        self.assertEqual(done.status_detail, "Marked completed by user.")
        self.assertEqual(engine.snapshot().history[0].status, "Completed")
        self.assertEqual(engine.snapshot().history[0].sha256, "")
        kinds = [n.kind for n in engine.snapshot().notifications]
        self.assertIn("completed", kinds)
        self.assertIn("queue_completed", kinds)

        # Tracked downloads must finish through their manager and file checks.
        tracked_url = "https://cdn.test/tracked.bin"
        tracked_result = ready_result(
            input_url="https://host.test/share/tracked",
            final_url=tracked_url,
            filename="tracked.bin",
            size=100,
        )
        factory.sizes[tracked_url] = 100
        factory.block_urls.add(tracked_url)
        engine.update_settings({"max_simultaneous": 2, "max_per_host": 2})
        tracked = engine.add_resolved(tracked_result, manager_id="aria2")
        self._wait_item(engine, tracked.id, "Downloading")
        message = engine.mark_completed(tracked.id)
        self.assertIsNotNone(message)
        self.assertEqual(engine.get_item(tracked.id).status, "Downloading")

    def test_driver_notes_added_during_poll_reach_queue_item(self) -> None:
        factory = FakeFactory()
        factory.poll_note = "Manager reports that it is already running."
        url = "https://cdn.test/poll-note.bin"
        result = ready_result(final_url=url, filename="poll-note.bin", size=120)
        factory.sizes[url] = 120
        engine, _ = self._engine(
            lambda u, n: result,
            factory,
            settings=self._settings(max_simultaneous=1, max_per_host=1),
        )
        item = engine.add_resolved(result, manager_id="fdm")
        engine.start()
        self._wait_item(engine, item.id, "Downloading")
        deadline = time.monotonic() + 2.0
        notes: list[str] = []
        while time.monotonic() < deadline:
            view = engine.snapshot()
            current = next((entry for entry in view.items if entry.id == item.id), None)
            notes = list(current.notes) if current is not None else []
            if any("already running" in note for note in notes):
                break
            time.sleep(0.02)
        joined = " ".join(notes)
        self.assertIn("already running", joined)
        self.assertEqual(sum("already running" in note for note in notes), 1)

    def test_jdownloader_already_running_note_reaches_queue_item(self) -> None:
        from vikingfile_resolver.queue_drivers import JDownloaderQueueDriver

        jd_exe = self.root / "JDownloader 2" / "JDownloader2.exe"
        jd_exe.parent.mkdir(parents=True, exist_ok=True)
        jd_exe.write_bytes(b"MZ")

        class FakeProcess:
            def poll(self) -> int:
                return 1

            def kill(self) -> None:
                return None

            def wait(self, timeout: float | None = None) -> int:
                return 1

        def fake_popen(command: list[str], **kwargs: object) -> FakeProcess:
            out = kwargs["stdout"]
            out.write(  # type: ignore[union-attr]
                b"Received Response from existing instance: PONG: Received Message\n"
                b"AnotherInstanceRunningException: JD2 is already running!\n"
            )
            out.flush()  # type: ignore[union-attr]
            return FakeProcess()

        def info_factory(manager_id: str) -> FakeManagerInfo:
            info = FakeManagerInfo(manager_id)
            info.executable = jd_exe
            return info

        def jd_factory(manager_id: str, **kwargs: object) -> JDownloaderQueueDriver:
            self.assertEqual(manager_id, "jdownloader")
            return JDownloaderQueueDriver(
                kwargs["executable"],  # type: ignore[arg-type]
                kwargs["url"],  # type: ignore[arg-type]
                output_path=kwargs["output_path"],  # type: ignore[arg-type]
                download_dir=kwargs["download_dir"],  # type: ignore[arg-type]
                filename=kwargs["filename"],  # type: ignore[arg-type]
                connections=kwargs["connections"],  # type: ignore[arg-type]
                env=kwargs["env"],  # type: ignore[arg-type]
            )

        url = "https://cdn.test/jd-already-running.bin"
        result = ready_result(final_url=url, filename="jd-already-running.bin", size=120)
        engine, _ = self._engine(
            lambda u, n: result,
            settings=self._settings(max_simultaneous=1, max_per_host=1),
            driver_factory=jd_factory,
            manager_info_factory=info_factory,
        )
        with mock.patch("vikingfile_resolver.queue_drivers.subprocess.Popen", fake_popen):
            item = engine.add_resolved(result, manager_id="jdownloader")
            engine.start()
            self._wait_item(engine, item.id, "Downloading")
            deadline = time.monotonic() + 2.0
            current = None
            while time.monotonic() < deadline:
                current = engine.get_item(item.id)
                if current is not None and any("already running" in note for note in current.notes):
                    break
                time.sleep(0.02)
        self.assertIsNotNone(current)
        assert current is not None
        self.assertEqual(current.status, "Downloading")
        self.assertFalse(current.tracking)
        joined = " ".join(current.notes)
        self.assertIn("already running", joined)
        self.assertIn("exited with code 1", joined)
        self.assertNotIn("PONG", joined)
        self.assertIsNone(engine.mark_completed(item.id))
        self.assertEqual(engine.get_item(item.id).status, "Completed")

    def test_cancelled_external_manager_keeps_output_path_reserved(self) -> None:
        factory = FakeFactory()
        first_url = "https://cdn.test/idm-one.bin"
        second_url = "https://cdn.test/idm-two.bin"
        first_result = ready_result(input_url="https://host.test/share/first", final_url=first_url, filename="shared.bin", size=300)
        second_result = ready_result(input_url="https://host.test/share/second", final_url=second_url, filename="shared.bin", size=300)
        factory.sizes[first_url] = 300
        factory.sizes[second_url] = 300
        factory.block_urls.add(first_url)
        engine, _ = self._engine(
            lambda url, n: first_result,
            factory,
            settings=self._settings(max_simultaneous=2, max_per_host=2, auto_retry=False),
        )
        first = engine.add_resolved(first_result, manager_id="idm")
        engine.start()
        self._wait_item(engine, first.id, "Downloading")
        old_path = Path(engine.get_item(first.id).output_path)
        self.assertIsNone(engine.cancel_item(first.id))
        cancelled = self._wait_item(engine, first.id, "Cancelled")
        self.assertEqual(cancelled.output_path, str(old_path))
        # Simulate the external manager not having created the file yet.
        old_path.unlink(missing_ok=True)
        second = engine.add_resolved(second_result, manager_id="idm")
        self._wait_item(engine, second.id, "Downloading")
        new_path = Path(engine.get_item(second.id).output_path)
        self.assertNotEqual(os.path.normcase(str(new_path)), os.path.normcase(str(old_path)))
        self.assertEqual(new_path.name, "shared (1).bin")
        self._wait_item(engine, second.id, "Completed")

    def test_cancelled_new_untracked_manager_keeps_output_path_reserved(self) -> None:
        factory = FakeFactory()
        first_url = "https://cdn.test/gopeed-one.bin"
        second_url = "https://cdn.test/gopeed-two.bin"
        first_result = ready_result(
            input_url="https://host.test/share/first", final_url=first_url, filename="shared.bin", size=300
        )
        second_result = ready_result(
            input_url="https://host.test/share/second", final_url=second_url, filename="shared.bin", size=300
        )
        factory.sizes[first_url] = 300
        factory.sizes[second_url] = 300
        factory.block_urls.add(first_url)
        engine, _ = self._engine(
            lambda url, n: first_result,
            factory,
            settings=self._settings(max_simultaneous=2, max_per_host=2, auto_retry=False),
        )
        first = engine.add_resolved(first_result, manager_id="gopeed")
        engine.start()
        self._wait_item(engine, first.id, "Downloading")
        old_path = Path(engine.get_item(first.id).output_path)
        self.assertIsNone(engine.cancel_item(first.id))
        cancelled = self._wait_item(engine, first.id, "Cancelled")
        self.assertEqual(cancelled.output_path, str(old_path))
        # Simulate Gopeed still writing the file after the queue cancel.
        old_path.unlink(missing_ok=True)
        second = engine.add_resolved(second_result, manager_id="gopeed")
        self._wait_item(engine, second.id, "Downloading")
        new_path = Path(engine.get_item(second.id).output_path)
        self.assertNotEqual(os.path.normcase(str(new_path)), os.path.normcase(str(old_path)))
        self.assertEqual(new_path.name, "shared (1).bin")
        self._wait_item(engine, second.id, "Completed")

    def test_restart_restores_queue_and_interrupted_downloads(self) -> None:
        factory1 = FakeFactory()
        factory1.block_all = True
        result_a = ready_result(input_url="https://host.test/share/a", final_url="https://cdn.test/a.bin", filename="a.bin", size=400)
        result_b = ready_result(input_url="https://host.test/share/b", final_url="https://cdn.test/b.bin", filename="b.bin", size=400)
        factory1.sizes[result_a.final_url] = 400
        factory1.sizes[result_b.final_url] = 400
        settings = self._settings(max_simultaneous=1, max_per_host=1)
        engine1, _ = self._engine(lambda url, n: result_b, factory1, settings=settings)
        item_a = engine1.add_resolved(result_a, manager_id="aria2")
        item_b = engine1.add_resolved(result_b, manager_id="aria2")
        engine1.start()
        self._wait_item(engine1, item_a.id, "Downloading")
        self.assertEqual(engine1.get_item(item_b.id).status, "Waiting")
        engine1.shutdown(timeout=5)
        paused = engine1.get_item(item_a.id)
        self.assertEqual(paused.status, "Paused")
        self.assertIn("Interrupted when the app closed", paused.status_detail)
        self.assertTrue(any("Partial files are kept" in n for n in paused.notes))
        self.assertTrue(Path(paused.output_path).exists())

        store2 = QueueStore(self.root / "queue")
        factory2 = FakeFactory()
        factory2.sizes[result_a.final_url] = 400
        factory2.sizes[result_b.final_url] = 400
        engine2, _ = self._engine(lambda url, n: result_b, factory2, settings=settings, store=store2)
        self.assertEqual(engine2.snapshot().paused_count, 1)
        self.assertEqual(engine2.snapshot().waiting_count, 1)
        engine2.start()
        # Waiting item B continues automatically; interrupted item A stays paused.
        self._wait_item(engine2, item_b.id, "Completed")
        self.assertEqual(engine2.get_item(item_a.id).status, "Paused")
        self.assertIsNone(engine2.resume_item(item_a.id))
        done_a = self._wait_item(engine2, item_a.id, "Completed")
        self.assertEqual(done_a.id, item_a.id)
        self.assertEqual(Path(done_a.output_path).stat().st_size, 400)

    def _manager_cache_engine(self) -> DownloadQueue:
        store = QueueStore(self.root / "manager-cache")
        engine = DownloadQueue(store, env={"PATH": ""}, use_registry=False, autostart=False)
        self._engines.append(engine)
        return engine

    @staticmethod
    def _fake_manager_info() -> object:
        from types import SimpleNamespace

        return SimpleNamespace(id="aria2", ready=True, executable="aria2c.exe")

    def test_available_managers_share_one_cache_until_ttl_or_force(self) -> None:
        from vikingfile_resolver import queue_engine

        engine = self._manager_cache_engine()
        calls: list[dict[str, object]] = []
        info = self._fake_manager_info()

        def fake_detect(*, manual_paths=None, env=None, use_registry=True):
            calls.append(
                {"paths": dict(manual_paths or {}), "env": dict(env or {}), "registry": use_registry}
            )
            return [info]

        with mock.patch("vikingfile_resolver.download_managers.list_manager_info", side_effect=fake_detect):
            first = engine.available_managers()
            first.clear()  # Callers get their own list; the cache stays intact.
            second = engine.available_managers()
            self.assertEqual([item.id for item in second], ["aria2"])
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["paths"], {})
            self.assertEqual(calls[0]["env"], {"PATH": ""})
            self.assertIs(calls[0]["registry"], False)
            engine.available_managers(force=True)
            self.assertEqual(len(calls), 2)
            with mock.patch.object(queue_engine, "MANAGER_DETECTION_TTL_S", 0.0):
                engine.available_managers()
            self.assertEqual(len(calls), 3)

    def test_manual_path_changes_clear_the_shared_manager_cache(self) -> None:
        engine = self._manager_cache_engine()
        calls: list[dict[str, object]] = []
        info = self._fake_manager_info()

        def fake_detect(*, manual_paths=None, env=None, use_registry=True):
            calls.append(dict(manual_paths or {}))
            return [info]

        with mock.patch("vikingfile_resolver.download_managers.list_manager_info", side_effect=fake_detect):
            engine.set_manual_paths({"aria2": "D:/tools/aria2c.exe"})
            engine.available_managers()
            engine.available_managers()
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0], {"aria2": "D:/tools/aria2c.exe"})
            # The same paths again keep the cache; new paths clear it.
            engine.set_manual_paths({"aria2": "D:/tools/aria2c.exe"})
            engine.available_managers()
            self.assertEqual(len(calls), 1)
            engine.set_manual_paths({"aria2": "E:/bin/aria2c.exe"})
            engine.available_managers()
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1], {"aria2": "E:/bin/aria2c.exe"})
            # A call with its own path set (Benchmark page) uses its own key.
            engine.available_managers(manual_paths={"FDM": "C:/fdm.exe"})
            engine.available_managers(manual_paths={"fdm": "C:/fdm.exe"})
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[2], {"fdm": "C:/fdm.exe"})
            # Removing the manual paths is a change too.
            engine.set_manual_paths({})
            engine.available_managers()
            self.assertEqual(len(calls), 4)
            self.assertEqual(calls[3], {})

    def test_failed_manager_detection_is_not_cached(self) -> None:
        engine = self._manager_cache_engine()
        info = self._fake_manager_info()
        outcomes: list[object] = [RuntimeError("boom"), [info], RuntimeError("boom again")]
        calls: list[int] = []

        def fake_detect(*, manual_paths=None, env=None, use_registry=True):
            calls.append(1)
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with mock.patch("vikingfile_resolver.download_managers.list_manager_info", side_effect=fake_detect):
            self.assertEqual(engine.available_managers(), [])
            self.assertEqual([item.id for item in engine.available_managers()], ["aria2"])
            self.assertEqual(len(calls), 2)
            # A failed forced refresh drops the older cached result.
            self.assertEqual(engine.available_managers(force=True), [])
            self.assertEqual(len(calls), 3)
            outcomes.append([info])
            self.assertEqual([item.id for item in engine.available_managers()], ["aria2"])
            self.assertEqual(len(calls), 4)

    def test_catalog_manager_rows_share_the_engine_cache(self) -> None:
        from types import SimpleNamespace
        from vikingfile_resolver import catalog

        engine = self._manager_cache_engine()
        app = SimpleNamespace(queue_panel=SimpleNamespace(engine=engine))
        info = SimpleNamespace(
            id="aria2",
            ready=True,
            executable="C:/tools/aria2c.exe",
            message="",
            source="manual",
            capabilities=get_manager("aria2").capabilities,
        )
        calls: list[dict[str, object]] = []

        def fake_detect(*, manual_paths=None, env=None, use_registry=True):
            calls.append(dict(manual_paths or {}))
            return [info]

        with mock.patch("vikingfile_resolver.download_managers.list_manager_info", side_effect=fake_detect):
            rows = catalog.manager_directory(app)
            row = next(item for item in rows if item["id"] == "aria2")
            self.assertEqual(row["state"], "READY")
            self.assertEqual(row["path"], "C:/tools/aria2c.exe")
            catalog.manager_directory(app)
            self.assertEqual(len(calls), 1)
            # A manual path edit synced through the catalog clears the cache.
            catalog.sync_manual_paths(app, {"fdm": "C:/fdm.exe"})
            catalog.manager_directory(app)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1], {"fdm": "C:/fdm.exe"})
            catalog.detect_managers(app, {"aria2": "D:/aria2c.exe"})
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[2], {"aria2": "D:/aria2c.exe"})
            catalog.manager_directory(app, force=True)
            self.assertEqual(len(calls), 4)
            # Without an engine the helper still detects directly.
            catalog.detect_managers(None, {"fdm": "C:/fdm.exe"})
            self.assertEqual(len(calls), 5)
            self.assertEqual(calls[4], {"fdm": "C:/fdm.exe"})

    def test_catalog_manager_rows_detect_without_an_engine(self) -> None:
        from types import SimpleNamespace
        from vikingfile_resolver import catalog

        info = SimpleNamespace(
            id="aria2",
            ready=True,
            executable="C:/tools/aria2c.exe",
            message="",
            source="manual",
            capabilities=get_manager("aria2").capabilities,
        )
        with mock.patch(
            "vikingfile_resolver.download_managers.list_manager_info", return_value=[info]
        ) as scan:
            rows = catalog.manager_directory(object())
            self.assertEqual(scan.call_count, 1)
        row = next(item for item in rows if item["id"] == "aria2")
        self.assertEqual(row["state"], "READY")
        self.assertEqual(row["path"], "C:/tools/aria2c.exe")

    def test_benchmark_path_edit_reaches_the_engine_through_catalog(self) -> None:
        from types import SimpleNamespace
        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        engine = self._manager_cache_engine()
        app = SimpleNamespace(queue_panel=SimpleNamespace(engine=engine))
        dummy = SimpleNamespace(_app=app)
        BenchmarkPanel._sync_engine_paths(dummy, {"aria2": "D:/tools/aria2c.exe"})
        self.assertEqual(dict(engine.manual_paths), {"aria2": "D:/tools/aria2c.exe"})
        self.assertIsNone(engine._manager_cache)
        # An app without a queue panel is ignored.
        BenchmarkPanel._sync_engine_paths(SimpleNamespace(_app=None), {"aria2": "x"})

    def test_managers_refresh_click_requests_a_forced_scan(self) -> None:
        from vikingfile_resolver.info_panels import ManagersPanel

        calls: list[bool] = []

        class DummyPanel:
            def refresh(self, *, force: bool = False) -> None:
                calls.append(force)

        ManagersPanel._on_refresh_clicked(DummyPanel())
        self.assertEqual(calls, [True])


class QueueLiveTests(QueueTestCase):
    def test_real_aria2c_queue_download_pause_resume_and_completion(self) -> None:
        executable = find_aria2_executable()
        if executable is None:
            self.skipTest("aria2c is not installed")
        size = 1024 * 1024
        fixture = self.root / "fixture.bin"
        digest = generate_test_file(fixture, size)
        server = BenchmarkServer(
            fixture,
            filename="ulr-benchmark-test.bin",
            sha256=digest,
            size_bytes=size,
            throttle_bps=1024 * 1024,
            max_connections=2,
        ).start()
        try:
            store = QueueStore(self.root / "live-queue")
            store.save_settings(
                self._settings(
                    max_simultaneous=1,
                    max_per_host=1,
                    connections_per_download=2,
                    auto_retry=False,
                )
            )
            result = ready_result(
                input_url=server.url,
                final_url=server.url,
                filename="ulr-benchmark-test.bin",
                size=size,
                provider="Local test server",
                host="127.0.0.1",
            )
            engine = DownloadQueue(
                store,
                manual_paths={"aria2": str(executable)},
                use_registry=False,
                poll_interval=0.05,
                stable_seconds=0.3,
                full_grace_seconds=2.5,
                autostart=False,
            )
            self._engines.append(engine)
            item = engine.add_resolved(result, manager_id="aria2")
            engine.start()
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                current = engine.get_item(item.id)
                if current and current.status == "Downloading" and current.downloaded_bytes > 0:
                    break
                time.sleep(0.03)
            current = engine.get_item(item.id)
            self.assertEqual(current.status, "Downloading")
            self.assertIsNone(engine.pause_item(item.id))
            paused = self._wait_item(engine, item.id, "Paused", timeout=8)
            self.assertTrue(Path(paused.output_path).exists())
            self.assertIsNone(engine.resume_item(item.id))
            done = self._wait_item(engine, item.id, "Completed", timeout=15)
            output = Path(done.output_path)
            self.assertTrue(output.is_file())
            self.assertEqual(output.stat().st_size, size)
            self.assertEqual(hashlib.sha256(output.read_bytes()).hexdigest(), digest)
            view = engine.snapshot()
            self.assertEqual(view.completed_count, 1)
            self.assertEqual(view.history[0].status, "Completed")
            self.assertFalse(any(p.name.endswith(".aria2") for p in output.parent.iterdir()))
        finally:
            server.close()


if __name__ == "__main__":
    unittest.main()
