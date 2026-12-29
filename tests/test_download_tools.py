"""Tests for Phase 6 download management tools."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from vikingfile_resolver.collections import (
    MAX_COLLECTION_ITEMS,
    CollectionError,
    CollectionItem,
    CollectionStore,
)
from vikingfile_resolver.download_managers import ManagerError, get_manager
from vikingfile_resolver.duplicates import (
    duplicate_hash_counts,
    find_duplicates,
    guess_filename,
    hash_file_sha256,
    url_fingerprint,
)
from vikingfile_resolver.host_health import HostHealthStore
from vikingfile_resolver.models import ContentKind, ResolveResult, ResolveState, ResolverError
from vikingfile_resolver.queue_drivers import build_aria2_queue_command
from vikingfile_resolver.queue_engine import DownloadQueue
from vikingfile_resolver.queue_models import (
    HistoryEntry,
    QueueError,
    QueueItem,
    QueueSettings,
    format_size,
    format_speed_limit_kib,
)
from vikingfile_resolver.queue_store import QueueStore


def ready_result(
    input_url: str,
    final_url: str,
    *,
    filename: str,
    size: int = 64,
    host: str = "host.test",
    provider: str = "TestHost",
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


class MapResolver:
    def __init__(self, responses: dict[str, object]):
        self.responses = responses
        self.calls: list[str] = []

    def resolve(self, url: str) -> ResolveResult:
        self.calls.append(url)
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        return value  # type: ignore[return-value]


class SimpleDriver:
    manager_id = ""
    tracks_progress = True
    tracks_completion = True
    untracked = False
    supports_pause = True
    supports_resume = True
    supports_cancel = True
    cleanup_on_cancel = True
    requires_completion_state = True

    def __init__(self, manager_id, url, output_path, content=b"", block=False):
        self.manager_id = manager_id
        self.url = url
        self.output_path = Path(output_path)
        self.content = content
        self.block = block
        self.written = False
        self.closed = False
        self.task_id = ""

    def start(self) -> None:
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.output_path.write_bytes(b"")

    def poll(self) -> tuple[str, str | None]:
        if self.block:
            return "running", None
        if not self.written:
            self.written = True
            self.output_path.write_bytes(self.content or b"x" * 64)
            return "completed", None
        return "completed", None

    def pause(self) -> None:
        return

    def resume(self) -> None:
        return

    def cancel(self) -> None:
        return

    def close(self) -> None:
        self.closed = True


class DriverFactory:
    def __init__(self, content_by_url: dict[str, bytes] | None = None, block: bool = False):
        self.content_by_url = content_by_url or {}
        self.block = block
        self.created: list[SimpleDriver] = []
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
    ) -> SimpleDriver:
        self.kwargs_seen.append(
            {
                "manager_id": manager_id,
                "url": url,
                "max_download_limit_kib": max_download_limit_kib,
            }
        )
        driver = SimpleDriver(
            manager_id,
            url,
            output_path,
            content=self.content_by_url.get(url, b"x" * 64),
            block=self.block,
        )
        self.created.append(driver)
        return driver


class Managers:
    ready_calls: list[str] = []

    def __call__(self, manager_id: str):
        Managers.ready_calls.append(manager_id)
        return self

    name = "Fake manager"
    capabilities = get_manager("aria2").capabilities
    ready = True
    executable = Path("C:/fake/manager.exe")
    message = ""
    note = ""


class EngineHarness(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-tools-")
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

    def settings(self, **overrides: object) -> dict[str, object]:
        base = QueueSettings(
            download_dir=str(self.downloads),
            retry_interval_seconds=0.05,
            max_simultaneous=2,
            max_per_host=2,
            auto_retry=False,
        )
        data = base.__dict__.copy()
        data.update(overrides)
        return data

    def engine(
        self,
        resolver: MapResolver | None = None,
        factory: DriverFactory | None = None,
        *,
        settings: dict[str, object] | None = None,
        store: QueueStore | None = None,
    ) -> DownloadQueue:
        store = store or self.store
        store.save_settings(settings if settings is not None else self.settings())
        resolver = resolver or MapResolver({})
        factory = factory or DriverFactory()
        engine = DownloadQueue(
            store,
            resolver_factory=lambda: resolver,
            driver_factory=factory,
            manager_info_factory=Managers(),
            env={"PATH": os.environ.get("PATH", "")},
            use_registry=False,
            poll_interval=0.02,
            stable_seconds=0.03,
            full_grace_seconds=0.3,
            preallocated_stable_seconds=0.1,
            stall_timeout=5.0,
            autostart=False,
        )
        self._engines.append(engine)
        return engine


class DuplicateHelperTests(unittest.TestCase):
    def test_url_fingerprint_and_filename_helpers(self) -> None:
        first = url_fingerprint("https://Example.com/file.bin?token=1#a")
        same = url_fingerprint("https://example.com/file.bin?token=1#b")
        other = url_fingerprint("https://example.com/file.bin?token=2")
        self.assertEqual(first, same)
        self.assertNotEqual(first, other)
        self.assertEqual(len(first), 64)
        self.assertEqual(url_fingerprint(""), "")
        self.assertEqual(guess_filename("https://cdn.test/files/Demo%20File.zip?x=1"), "Demo File.zip")
        self.assertEqual(guess_filename("https://cdn.test/"), "")

    def test_hash_file_respects_size_cap_and_missing_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="vfr-hash-") as temp:
            path = Path(temp) / "sample.bin"
            path.write_bytes(b"hello duplicate")
            expected = hashlib.sha256(b"hello duplicate").hexdigest()
            self.assertEqual(hash_file_sha256(path), expected)
            self.assertEqual(hash_file_sha256(path, max_bytes=4), None)
            self.assertEqual(hash_file_sha256(Path(temp) / "missing.bin"), None)
            self.assertEqual(hash_file_sha256(""), None)

    def test_find_duplicates_batch_queue_history_and_file(self) -> None:
        with tempfile.TemporaryDirectory(prefix="vfr-dup-") as temp:
            root = Path(temp)
            existing = root / "old.bin"
            existing.write_bytes(b"old-data")
            queued_url = "https://host.test/share/queued"
            known_url = "https://host.test/share/known"
            file_url = "https://other.test/files/old.bin"
            items = [
                QueueItem(
                    id="queued1",
                    name="queued",
                    filename="queued.bin",
                    original_url=queued_url,
                    status="Waiting",
                )
            ]
            history = [
                HistoryEntry(
                    id="hist1",
                    item_id="old1",
                    name="known",
                    filename="known.bin",
                    provider="Host",
                    host="host.test",
                    manager_id="aria2",
                    size_bytes=10,
                    status="Completed",
                    output_path=str(root / "missing-known.bin"),
                    url_hash=url_fingerprint(known_url),
                    sha256="a" * 64,
                ),
                HistoryEntry(
                    id="hist2",
                    item_id="old2",
                    name="old",
                    filename="old.bin",
                    provider="Other",
                    host="other.test",
                    manager_id="aria2",
                    size_bytes=8,
                    status="Completed",
                    output_path=str(existing),
                    sha256=hash_file_sha256(existing) or "",
                ),
            ]
            report = find_duplicates(
                [queued_url, queued_url + "#again", known_url, file_url],
                queue_items=items,
                history=history,
            )
            self.assertEqual(report.checked, 4)
            self.assertEqual(report.unique, 3)
            self.assertEqual(
                [finding.kind for finding in report.findings],
                ["queued", "batch", "downloaded-url", "downloaded-file"],
            )
            self.assertTrue(report.findings[0].skip)
            self.assertTrue(report.findings[1].skip)
            self.assertTrue(report.findings[2].skip)
            self.assertFalse(report.findings[3].skip)
            self.assertEqual(report.duplicate_count, 3)
            self.assertEqual(report.flagged_count, 1)
            self.assertEqual(report.findings[1].message, "Duplicate of line 1 in this list.")
            self.assertIn("Already in the download queue", report.findings[0].message)

    def test_duplicate_hash_counts_only_completed_entries(self) -> None:
        entries = [
            HistoryEntry(
                id="a", item_id="1", name="a", filename="a", provider="", host="",
                manager_id="aria2", size_bytes=1, status="Completed", sha256="b" * 64,
            ),
            HistoryEntry(
                id="b", item_id="2", name="b", filename="b", provider="", host="",
                manager_id="aria2", size_bytes=1, status="Completed", sha256="b" * 64,
            ),
            HistoryEntry(
                id="c", item_id="3", name="c", filename="c", provider="", host="",
                manager_id="aria2", size_bytes=1, status="Failed", sha256="c" * 64,
            ),
        ]
        self.assertEqual(duplicate_hash_counts(entries), {"b" * 64: 2})

    def test_history_store_round_trip_hashes_and_bad_values(self) -> None:
        with tempfile.TemporaryDirectory(prefix="vfr-hist-") as temp:
            store = QueueStore(Path(temp) / "queue")
            good_hash = "c" * 64
            entries = [
                HistoryEntry(
                    id="a", item_id="1", name="one", filename="one.bin", provider="Host",
                    host="host.test", manager_id="aria2", size_bytes=10, status="Completed",
                    url_hash=good_hash, sha256=good_hash,
                ),
                HistoryEntry(
                    id="b", item_id="2", name="two", filename="two.bin", provider="Host",
                    host="host.test", manager_id="aria2", size_bytes=10, status="Completed",
                    url_hash="not-a-hash", sha256="zz" * 32,
                ),
            ]
            store.save_history(entries)
            loaded = store.load_history()
            self.assertEqual(loaded[0].url_hash, good_hash)
            self.assertEqual(loaded[0].sha256, good_hash)
            self.assertEqual(loaded[1].url_hash, "")
            self.assertEqual(loaded[1].sha256, "")


class QueueDuplicateTests(EngineHarness):
    def test_add_links_reports_skipped_duplicates_and_flags_previous_file(self) -> None:
        old_file = self.downloads / "old.bin"
        old_file.write_bytes(b"previous")
        history = [
            HistoryEntry(
                id="old", item_id="old", name="old", filename="old.bin", provider="Other",
                host="old.test", manager_id="aria2", size_bytes=8, status="Completed",
                output_path=str(old_file),
                sha256=hash_file_sha256(old_file) or "",
            )
        ]
        self.store.save_history(history)
        engine = self.engine()
        report = engine.add_links_with_report(
            "https://cdn.test/files/first.bin\nhttps://cdn.test/files/first.bin#copy\n"
            "https://cdn.test/files/old.bin",
            manager_id="aria2",
        )
        self.assertEqual([item.original_url for item in report.added], [
            "https://cdn.test/files/first.bin",
            "https://cdn.test/files/old.bin",
        ])
        self.assertEqual(report.skipped_count, 1)
        self.assertEqual(report.skipped[0].kind, "batch")
        self.assertEqual(report.flagged_count, 1)
        self.assertEqual(report.flagged[0].kind, "downloaded-file")
        self.assertIn("Duplicate check:", report.added[1].notes[0])
        self.assertIn("old.bin", report.added[1].notes[0])

        again = engine.add_links_with_report(
            "https://cdn.test/files/first.bin", manager_id="aria2"
        )
        self.assertEqual(again.added, [])
        self.assertEqual(again.skipped[0].kind, "queued")
        check = engine.check_duplicates(
            ["https://cdn.test/files/first.bin", "https://cdn.test/files/new.bin"]
        )
        self.assertEqual(check.checked, 2)
        self.assertEqual(check.duplicate_count, 1)
        self.assertEqual(check.findings[0].kind, "queued")
        with self.assertRaises(QueueError):
            engine.check_duplicates("https://cdn.test/files/first.bin; rm -rf")

    def test_completed_download_records_hash_and_blocks_previous_url(self) -> None:
        original = "https://host.test/share/one"
        final = "https://cdn.test/files/one.bin"
        content = b"same bytes for hash"
        result = ready_result(original, final, filename="one.bin", size=len(content))
        resolver = MapResolver({original: result})
        factory = DriverFactory({final: content})
        engine = self.engine(resolver, factory)
        item = engine.add_links([original], manager_id="aria2")[0]
        engine.start()
        view = engine.wait_until(lambda v: v.items and v.items[0].status == "Completed", timeout=5)
        self.assertEqual(view.items[0].status, "Completed")
        history = view.history[0]
        self.assertEqual(history.sha256, hashlib.sha256(content).hexdigest())
        self.assertEqual(history.url_hash, url_fingerprint(original))

        skipped = engine.add_links_with_report([original], manager_id="aria2")
        self.assertEqual(skipped.added, [])
        self.assertEqual(skipped.skipped[0].kind, "downloaded-url")
        self.assertIn("downloaded before", skipped.skipped[0].message)

        # A different URL and filename with the same bytes is noted on completion.
        original2 = "https://host.test/share/two"
        final2 = "https://cdn.test/files/two.bin"
        resolver.responses[original2] = ready_result(
            original2, final2, filename="two.bin", size=len(content)
        )
        factory.content_by_url[final2] = content
        item2 = engine.add_links([original2], manager_id="aria2")[0]
        view = engine.wait_until(
            lambda v: len(v.items) == 2 and all(i.status == "Completed" for i in v.items),
            timeout=6,
        )
        second = next(i for i in view.items if i.id == item2.id)
        self.assertTrue(any("Duplicate content" in note for note in second.notes))
        self.assertEqual(view.history[0].sha256, hashlib.sha256(content).hexdigest())

        # After clearing the completed item, resolving the same share link to a new
        # signed/final URL is still blocked by the original URL history fingerprint.
        removed = engine.clear_completed()
        self.assertEqual(removed, 2)
        fresh = ready_result(
            original, "https://cdn.test/files/one-refreshed.bin", filename="one.bin", size=len(content)
        )
        with self.assertRaises(QueueError) as caught:
            engine.add_resolved(fresh, manager_id="aria2")
        self.assertEqual(caught.exception.code, "duplicate")
        self.assertIn("downloaded before", caught.exception.message)

    def test_add_collection_links_batches_entries_and_reports_duplicates(self) -> None:
        engine = self.engine()
        entries = [
            ("https://host.test/files/a.bin", "aria2", "High"),
            ("https://host.test/files/b.bin", "motrix", "Low"),
            ("https://host.test/files/a.bin#copy", "aria2", "High"),
        ]
        report = engine.add_collection_links(entries)
        self.assertEqual(len(report.added), 2)
        self.assertEqual(report.skipped_count, 1)
        self.assertEqual(report.skipped[0].kind, "batch")
        self.assertEqual(
            [(item.original_url, item.manager_id, item.priority) for item in report.added],
            [
                ("https://host.test/files/a.bin", "aria2", "High"),
                ("https://host.test/files/b.bin", "motrix", "Low"),
            ],
        )
        again = engine.add_collection_links(
            [
                ("https://host.test/files/a.bin", "aria2", "High"),
                ("https://host.test/files/b.bin", "motrix", "Low"),
                ("https://host.test/files/c.bin", "aria2", "Normal"),
            ]
        )
        self.assertEqual([item.original_url for item in again.added], [
            "https://host.test/files/c.bin"
        ])
        self.assertEqual(again.skipped_count, 2)
        self.assertEqual({finding.kind for finding in again.skipped}, {"queued"})
        with self.assertRaises(QueueError):
            engine.add_collection_links([("ftp://bad.test/file", "aria2", "Normal")])

    def test_mark_completed_untracked_does_not_hash_planned_path(self) -> None:
        original = "https://host.test/share/untracked"
        final = "https://cdn.test/files/untracked.bin"
        content = b"bytes at planned path"
        resolver = MapResolver({
            original: ready_result(original, final, filename="untracked.bin", size=len(content))
        })
        factory = DriverFactory({final: content})
        engine = self.engine(resolver, factory)
        item = engine.add_links([original], manager_id="aria2")[0]
        engine.start()
        engine.wait_until(
            lambda v: v.items and v.items[0].status == "Downloading" and bool(factory.created),
            timeout=5,
        )
        driver = factory.created[0]
        driver.untracked = True
        item_view = engine.get_item(item.id)
        Path(item_view.output_path).write_bytes(content)
        self.assertIsNone(engine.mark_completed(item.id))
        view = engine.snapshot()
        self.assertEqual(view.items[0].status, "Completed")
        self.assertEqual(view.history[0].sha256, "")
        self.assertFalse(any("Duplicate content" in note for note in view.items[0].notes))

    def test_add_resolved_rejects_duplicate_resolved_url(self) -> None:
        result = ready_result("https://host.test/share/a", "https://cdn.test/a.bin", filename="a.bin")
        engine = self.engine(settings=self.settings(auto_retry=False))
        engine.add_resolved(result, manager_id="aria2")
        with self.assertRaises(QueueError) as caught:
            engine.add_resolved(result, manager_id="aria2")
        self.assertEqual(caught.exception.code, "duplicate")
        self.assertIn("Already in the download queue", caught.exception.message)

    def test_resolved_file_with_same_name_adds_warning_note(self) -> None:
        old_file = self.downloads / "report.pdf"
        old_file.write_bytes(b"old report")
        self.store.save_history(
            [
                HistoryEntry(
                    id="old", item_id="old", name="report", filename="report.pdf", provider="",
                    host="", manager_id="aria2", size_bytes=10, status="Completed",
                    output_path=str(old_file), sha256="d" * 64,
                )
            ]
        )
        engine = self.engine()
        item = engine.add_links(["https://host.test/share/report"], manager_id="aria2")[0]
        result = ready_result(
            "https://host.test/share/report",
            "https://cdn.test/files/report.pdf",
            filename="report.pdf",
            size=10,
        )
        with engine._lock:
            _, stored = engine._find_locked(item.id)
            engine._apply_resolve_result_locked(stored, result)
        stored = engine.get_item(item.id)
        self.assertTrue(any("Duplicate check:" in note for note in stored.notes))
        self.assertTrue(any("SHA-256 will be compared" in note for note in stored.notes))
        # The Link Resolver handoff path adds the same previous-file note.
        engine.remove_item(item.id)
        fresh = ready_result(
            "https://host.test/share/other",
            "https://cdn.test/files/report.pdf",
            filename="report.pdf",
            size=10,
        )
        added = engine.add_resolved(fresh, manager_id="aria2")
        self.assertTrue(any("Duplicate check:" in note for note in added.notes))
        self.assertTrue(any("SHA-256 is available for comparison" in note for note in added.notes))


class SpeedLimitTests(EngineHarness):
    def test_settings_sanitize_limits_and_snapshot_copy(self) -> None:
        store = QueueStore(self.root / "limits")
        saved = store.save_settings(
            self.settings(
                global_speed_limit_kib=2048,
                manager_speed_limits_kib={
                    "aria2": 512,
                    "aria2next": 256,
                    "motrix": -4,
                    "unknown": 100,
                    "fdm": True,
                    "idm": 99999999,
                },
            )
        )
        self.assertEqual(saved.global_speed_limit_kib, 2048)
        self.assertEqual(
            saved.manager_speed_limits_kib,
            {"aria2": 512, "aria2next": 256, "idm": 1048576},
        )
        engine = self.engine(
            settings=self.settings(
                global_speed_limit_kib=1024,
                manager_speed_limits_kib={"aria2": 512, "aria2next": 256},
            )
        )
        view = engine.snapshot()
        view.settings.manager_speed_limits_kib["aria2"] = 1
        self.assertEqual(engine.snapshot().settings.manager_speed_limits_kib["aria2"], 512)
        self.assertEqual(engine.snapshot().settings.manager_speed_limits_kib["aria2next"], 256)
        self.assertEqual(format_speed_limit_kib(0), "Unlimited")
        self.assertEqual(format_speed_limit_kib(512), "512 KiB/s")
        self.assertEqual(format_speed_limit_kib(2048), "2 MiB/s")

    def test_aria2_queue_command_includes_optional_speed_limit(self) -> None:
        base = build_aria2_queue_command(
            "aria2c",
            "https://cdn.test/file.bin",
            download_dir=self.downloads,
            filename="file.bin",
        )
        self.assertFalse(any(part.startswith("--max-download-limit=") for part in base))
        limited = build_aria2_queue_command(
            "aria2c",
            "https://cdn.test/file.bin",
            download_dir=self.downloads,
            filename="file.bin",
            max_download_limit_kib=512,
        )
        self.assertIn("--max-download-limit=524288", limited)
        self.assertEqual(limited[-1], "https://cdn.test/file.bin")
        with self.assertRaises(ManagerError):
            build_aria2_queue_command(
                "aria2c", "https://cdn.test/file.bin", download_dir=self.downloads,
                filename="file.bin", max_download_limit_kib=-1,
            )

    def test_engine_applies_manager_and_global_share_to_aria2_only(self) -> None:
        urls = [f"https://host.test/share/{index}" for index in range(3)]
        responses = {
            url: ready_result(url, f"https://cdn.test/files/{index}.bin", filename=f"{index}.bin")
            for index, url in enumerate(urls)
        }
        resolver = MapResolver(responses)
        factory = DriverFactory(block=True)
        engine = self.engine(
            resolver,
            factory,
            settings=self.settings(
                max_simultaneous=2,
                max_per_host=2,
                global_speed_limit_kib=1000,
                manager_speed_limits_kib={"aria2": 600},
            ),
        )
        with engine._lock:
            self.assertEqual(engine._speed_limit_for_new_locked("aria2"), 600)
            self.assertEqual(engine._speed_limit_for_new_locked("aria2next"), 1000)
            self.assertEqual(engine._speed_limit_for_new_locked("motrix"), 0)
        engine.add_links(urls[:2], manager_id="aria2")
        engine.start()
        view = engine.wait_until(lambda v: v.active_count == 2, timeout=5)
        self.assertEqual(view.active_count, 2)
        limits = [
            int(entry["max_download_limit_kib"])
            for entry in factory.kwargs_seen
            if entry["manager_id"] == "aria2"
        ]
        self.assertEqual(len(limits), 2)
        self.assertEqual(sorted(limits), [500, 600])
        # With two active limited downloads, a new start gets a smaller global share.
        engine.add_links([urls[2]], manager_id="aria2")
        with engine._lock:
            self.assertEqual(engine._speed_limit_for_new_locked("aria2"), 334)
        first_item = view.items[0]
        self.assertTrue(any("Speed limit" in note for note in first_item.notes))


class HostHealthTests(EngineHarness):
    def test_store_records_totals_persists_and_clears(self) -> None:
        root = self.root / "health"
        clock = [1000.0]
        store = HostHealthStore(root, clock=lambda: clock[0])
        self.assertIsNone(store.record("", "", "ready", 5))
        store.record("HOST.test.", "Provider A", "ready", 100)
        clock[0] += 1
        store.record("host.test", "Provider A", "action", 300)
        store.record("host.test", "Provider A", "failed", 50, error="  Timeout\nwith details  ")
        store.record("other.test", "Provider B", "ready", 20)
        report = store.report()
        self.assertEqual(report.total_attempts, 4)
        row = next(row for row in report.hosts if row.host == "host.test")
        self.assertEqual(row.provider, "Provider A")
        self.assertEqual((row.attempts, row.ready_count, row.action_count, row.failed_count), (3, 1, 1, 1))
        self.assertAlmostEqual(row.average_response_ms or 0, 150.0)
        self.assertAlmostEqual(row.reliability_percent or 0, 100.0 / 3.0)
        self.assertAlmostEqual(row.availability_percent or 0, 200.0 / 3.0)
        self.assertEqual(row.last_error, "Timeout with details")
        self.assertEqual(row.recent, ("ready", "action", "failed"))
        reloaded = HostHealthStore(root)
        self.assertEqual(reloaded.report().signature, report.signature)
        reloaded.clear()
        self.assertEqual(reloaded.report().hosts, ())

    def test_store_redacts_error_urls_tokens_and_reloads_safely(self) -> None:
        root = self.root / "health_redact"
        store = HostHealthStore(root)
        store.record(
            "secret.test",
            "Host",
            "failed",
            100,
            error="HTTP 403 at https://x.test/f?token=SECRET token=ALSO_SECRET",
        )
        raw = (root / "health.json").read_text(encoding="utf-8")
        self.assertNotIn("SECRET", raw)
        row = store.report().hosts[0]
        self.assertNotIn("SECRET", row.last_error)
        self.assertIn("?<redacted>", row.last_error)
        # A hand-edited/legacy file is sanitized again on load.
        payload = json.loads(raw)
        payload["hosts"]["secret.test"]["last_error"] = (
            "HTTP 403 at https://x.test/f?token=LEGACY_SECRET password=hunter2"
        )
        (root / "health.json").write_text(json.dumps(payload), encoding="utf-8")
        legacy = HostHealthStore(root).report().hosts[0].last_error
        self.assertNotIn("LEGACY_SECRET", legacy)
        self.assertNotIn("hunter2", legacy)
        self.assertIn("?<redacted>", legacy)

    def test_corrupt_health_file_is_ignored_and_host_count_is_pruned(self) -> None:
        root = self.root / "health2"
        root.mkdir(parents=True)
        (root / "health.json").write_text("{bad json", encoding="utf-8")
        store = HostHealthStore(root, max_hosts=10)
        self.assertEqual(store.report().hosts, ())
        for index in range(14):
            store.record(f"host{index}.test", "", "ready", 10 + index)
        report = store.report()
        self.assertEqual(len(report.hosts), 10)
        self.assertNotIn("host0.test", {row.host for row in report.hosts})

    def test_queue_resolutions_feed_health_without_extra_requests(self) -> None:
        ready_url = "https://ready.test/share/a"
        action_url = "https://action.test/share/b"
        fail_url = "https://fail.test/share/c"
        responses = {
            ready_url: ready_result(ready_url, "https://cdn.test/a.bin", filename="a.bin", host="ready.test"),
            action_url: ResolveResult(
                input_url=action_url,
                final_url=action_url,
                status=200,
                reason="OK",
                kind=ContentKind.WEBPAGE,
                state=ResolveState.NEEDS_ACTION,
                filename="",
                size_bytes=None,
                size_display=None,
                content_type="text/html",
                message="Open the page in a browser.",
                hint="Complete the browser check.",
                provider_name="ActionHost",
                host="action.test",
            ),
            fail_url: ResolverError("Server error.", hint="Try later.", code="http_error"),
        }
        resolver = MapResolver(responses)
        factory = DriverFactory()
        engine = self.engine(resolver, factory, settings=self.settings(auto_retry=False))
        engine.add_links([ready_url, action_url, fail_url], manager_id="aria2")
        engine.start()
        view = engine.wait_until(
            lambda v: len(v.items) == 3 and all(i.status in {"Completed", "Failed"} for i in v.items),
            timeout=6,
        )
        self.assertEqual([item.status for item in view.items].count("Completed"), 1)
        self.assertEqual(resolver.calls, [ready_url, action_url, fail_url])
        report = engine.host_health_report()
        rows = {row.host: row for row in report.hosts}
        self.assertEqual(set(rows), {"ready.test", "action.test", "fail.test"})
        self.assertEqual(rows["ready.test"].last_outcome, "ready")
        self.assertEqual(rows["ready.test"].provider, "TestHost")
        self.assertEqual(rows["action.test"].last_outcome, "action")
        self.assertEqual(rows["fail.test"].last_outcome, "failed")
        self.assertIn("Server error", rows["fail.test"].last_error)
        self.assertEqual(report.total_attempts, 3)
        engine.clear_host_health()
        self.assertEqual(engine.host_health_report().hosts, ())


class CollectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-collections-")
        self.root = Path(self._temp.name)

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_create_save_reload_and_validation(self) -> None:
        store = CollectionStore(self.root / "queue")
        first = store.create(
            "  Project   files ",
            "https://host.test/a\nhttps://host.test/a#dup\nhttps://host.test/b\n",
        )
        self.assertEqual(first.name, "Project files")
        self.assertEqual([item.url for item in first.items], [
            "https://host.test/a", "https://host.test/b",
        ])
        reloaded = CollectionStore(self.root / "queue")
        self.assertEqual(len(reloaded.collections), 1)
        self.assertEqual(reloaded.collections[0].name, "Project files")
        with self.assertRaises(CollectionError):
            store.create("", "https://host.test/a")
        with self.assertRaises(CollectionError):
            store.create("Bad", "ftp://host.test/a")
        with self.assertRaises(CollectionError):
            store.create("Bad", "")
        self.assertTrue(store.delete(first.id))
        self.assertFalse(store.delete(first.id))

    def test_items_sanitize_manager_priority_and_limit(self) -> None:
        store = CollectionStore(self.root / "queue")
        items = [
            CollectionItem("https://host.test/a", manager_id="aria2", priority="High", name="A"),
            CollectionItem("https://host.test/b", manager_id="nonsense", priority="Urgent"),
        ]
        collection = store.create("Mixed", items=items)
        self.assertEqual(collection.items[0].manager_id, "aria2")
        self.assertEqual(collection.items[0].priority, "High")
        self.assertEqual(collection.items[1].manager_id, "auto")
        self.assertEqual(collection.items[1].priority, "Normal")
        many = "\n".join(f"https://host.test/{index}" for index in range(MAX_COLLECTION_ITEMS + 1))
        with self.assertRaises(CollectionError):
            store.create("Too many", many)

    def test_export_import_round_trip_and_errors(self) -> None:
        source = CollectionStore(self.root / "source")
        collection = source.create(
            "Weekend",
            "https://host.test/one\nhttps://host.test/two",
            items=None,
        )
        export_path = self.root / "export" / "weekend.json"
        source.export_file(export_path, collection.id)
        payload = json.loads(export_path.read_text(encoding="utf-8"))
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["collections"][0]["name"], "Weekend")

        target = CollectionStore(self.root / "target")
        imported = target.import_file(export_path)
        self.assertEqual(len(imported), 1)
        self.assertEqual(imported[0].name, "Weekend")
        self.assertEqual(imported[0].id, collection.id)
        self.assertEqual(len(target.collections), 1)
        # Importing the same file again gives the copy a new id.
        imported_again = target.import_file(export_path)
        self.assertNotEqual(imported_again[0].id, collection.id)
        self.assertEqual(len(target.collections), 2)

        single = self.root / "single.json"
        single.write_text(
            json.dumps({"name": "Single", "items": [{"url": "https://host.test/one"}]}),
            encoding="utf-8",
        )
        self.assertEqual(target.import_file(single)[0].name, "Single")

        bad_json = self.root / "bad.json"
        bad_json.write_text("{not json", encoding="utf-8")
        with self.assertRaises(CollectionError):
            target.import_file(bad_json)
        bad_format = self.root / "bad-format.json"
        bad_format.write_text(json.dumps({"name": "No items"}), encoding="utf-8")
        with self.assertRaises(CollectionError):
            target.import_file(bad_format)
        bad_url = self.root / "bad-url.json"
        bad_url.write_text(json.dumps({"name": "Bad", "items": [{"url": "ftp://x/y"}]}), encoding="utf-8")
        with self.assertRaises(CollectionError):
            target.import_file(bad_url)
        with self.assertRaises(CollectionError):
            CollectionStore(self.root / "empty").export_payload()

    def test_collection_import_is_atomic_when_capacity_is_too_small(self) -> None:
        store = CollectionStore(self.root / "atomic")
        with mock.patch("vikingfile_resolver.collections.MAX_COLLECTIONS", 2):
            store.create("Existing", "https://host.test/one")
            payload = {
                "version": 1,
                "collections": [
                    {"name": "Extra A", "items": [{"url": "https://host.test/two"}]},
                    {"name": "Extra B", "items": [{"url": "https://host.test/three"}]},
                ],
            }
            with self.assertRaises(CollectionError):
                store.import_payload(payload)
            self.assertEqual([c.name for c in store.collections], ["Existing"])
            reloaded = CollectionStore(self.root / "atomic")
            self.assertEqual([c.name for c in reloaded.collections], ["Existing"])


if __name__ == "__main__":
    unittest.main()
