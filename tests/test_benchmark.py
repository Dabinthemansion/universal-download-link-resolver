"""Benchmark server, engine, fastest rule, CSV, history and real aria2c tests."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from vikingfile_resolver import benchmark as benchmark_module
from vikingfile_resolver.benchmark import (
    CSV_COLUMNS,
    HISTORY_LIMIT,
    MIB,
    BenchmarkConfig,
    BenchmarkError,
    BenchmarkRunner,
    BenchmarkSession,
    FullTrialResult,
    ManagerBenchmarkResult,
    ManagerSummary,
    ResumeTrialResult,
    SpeedSample,
    compute_fastest,
    describe_manager,
    export_session_csv,
    format_exact_size,
    format_mib_s,
    session_from_dict,
    session_summaries,
    session_to_csv,
    session_to_dict,
    summarize_manager,
    validate_config,
)
from vikingfile_resolver.benchmark_server import (
    BLOCK_SIZE,
    BenchmarkServer,
    MAX_TEST_SIZE_BYTES,
    generate_test_file,
)
from vikingfile_resolver.benchmark_store import BenchmarkStore, BenchmarkStoreError
from vikingfile_resolver.download_managers import (
    BenchmarkDriver,
    DownloadManager,
    DownloadTask,
    HandoffResult,
    ManagerCapabilities,
    ManagerError,
    ManagerInfo,
    manager_ids,
)
from vikingfile_resolver.download_managers.base import manager_environment


# --------------------------------------------------------------------- helpers
def _manager(
    manager_id: str,
    name: str,
    trials: list[FullTrialResult] | None = None,
    resumes: list[ResumeTrialResult] | None = None,
    *,
    resume_supported: bool = True,
    skip_reason: str = "",
) -> ManagerBenchmarkResult:
    return ManagerBenchmarkResult(
        manager_id=manager_id,
        manager_name=name,
        installed=True,
        available=True,
        benchmark_supported=True,
        resume_supported=resume_supported,
        skip_reason=skip_reason,
        trials=trials or [],
        resume_trials=resumes or [],
    )


def _full(
    repeat: int,
    average: float,
    *,
    status: str = "completed",
    verified: bool = True,
    elapsed: float = 2.0,
    peak: float | None = None,
    interrupted: bool = False,
    error: str = "",
) -> FullTrialResult:
    return FullTrialResult(
        repeat=repeat,
        status=status,
        elapsed_seconds=elapsed,
        downloaded_bytes=4 * MIB if status == "completed" else 0,
        average_speed_mib_s=average,
        peak_speed_mib_s=average if peak is None else peak,
        configured_connections=4,
        observed_connections=4,
        verified=verified,
        interrupted=interrupted,
        error=error,
    )


def _resume(
    repeat: int,
    *,
    status: str = "measured",
    average: float = 3.0,
    elapsed: float = 1.0,
    verified: bool = True,
    error: str = "",
) -> ResumeTrialResult:
    return ResumeTrialResult(
        repeat=repeat,
        status=status,
        resumed_from_bytes=2 * MIB,
        initial_server_bytes=2 * MIB,
        resumed_bytes=2 * MIB,
        initial_elapsed_seconds=1.2,
        elapsed_seconds=elapsed,
        average_speed_mib_s=average,
        peak_speed_mib_s=average + 0.1,
        observed_connections=4,
        server_requests=2,
        verified=verified,
        error=error,
    )


# ------------------------------------------------------------ fake managers
class FakeDriver(BenchmarkDriver):
    """Deterministic benchmark driver for engine tests, backed by the real server."""

    def __init__(self, url: str, output_path: Path, mode: str, resume_supported: bool):
        super().__init__(output_path)
        self.url = url
        self.mode = mode
        self.supports_resume = resume_supported
        self.needs_process_exit = False
        self._started: float | None = None
        self._done = False
        self._resume_done = False
        self._cancelled = False
        self._thread: threading.Thread | None = None

    def _fetch(self, offset: int | None = None) -> bytes:
        headers = {"Range": f"bytes={offset}-"} if offset is not None else {}
        request = urllib.request.Request(self.url, headers=headers)
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.read()

    def _write_all(self) -> None:
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.output_path.write_bytes(self._fetch())

    def start(self) -> None:
        self._started = time.monotonic()
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        if self.mode == "instant":
            self._write_all()
            self._done = True
        elif self.mode == "mismatch":
            request = urllib.request.Request(self.url, method="HEAD")
            with urllib.request.urlopen(request, timeout=10) as response:
                size = int(response.headers.get("Content-Length", "0"))
            self.output_path.write_bytes(b"\0" * size)
            self._done = True
        elif self.mode == "resume":
            request = urllib.request.Request(self.url)
            with urllib.request.urlopen(request, timeout=10) as response:
                total = int(response.headers.get("Content-Length", "0"))
                half = total // 2
                data = response.read(half)
            self.output_path.write_bytes(data)
        elif self.mode == "prealloc":
            request = urllib.request.Request(self.url, method="HEAD")
            with urllib.request.urlopen(request, timeout=10) as response:
                size = int(response.headers.get("Content-Length", "0"))
            with self.output_path.open("wb") as handle:
                handle.truncate(size)

            def fetch_prealloc() -> None:
                offset = 0
                try:
                    with urllib.request.urlopen(self.url, timeout=10) as response:
                        with self.output_path.open("r+b") as handle:
                            while True:
                                chunk = response.read(2048)
                                if not chunk:
                                    break
                                handle.seek(offset)
                                handle.write(chunk)
                                handle.flush()
                                offset += len(chunk)
                except Exception:
                    return
                self._done = True

            self._thread = threading.Thread(target=fetch_prealloc, daemon=True)
            self._thread.start()
        # "slow" and "fail" write nothing here.

    def poll(self) -> tuple[str, str | None]:
        if self.mode == "fail":
            return "failed", "Simulated download failure."
        if self.mode == "slow":
            if not self._done and self._started is not None and time.monotonic() - self._started >= 0.12:
                self._write_all()
                self._done = True
            return ("exited", None) if self._done else ("running", None)
        if self.mode in {"instant", "mismatch"}:
            return "exited", None
        if self.mode == "prealloc":
            return ("exited", None) if self._done else ("running", None)
        if self.mode == "resume":
            return ("exited", None) if self._resume_done else ("running", None)
        return "running", None

    def interrupt(self) -> None:
        if self.mode != "resume":
            raise ManagerError("Not a resume driver.", code="resume_unsupported")
        # The partial file stays on disk for resume().

    def resume(self) -> None:
        offset = self.output_path.stat().st_size
        remaining = self._fetch(offset)
        with self.output_path.open("ab") as handle:
            handle.write(remaining)
        self._resume_done = True

    def cancel(self) -> None:
        self._cancelled = True

    def close(self) -> None:
        return


class FakeAdapter(DownloadManager):
    def __init__(
        self,
        manager_id: str,
        name: str,
        mode: str,
        *,
        resume_supported: bool = False,
    ):
        self.id = manager_id
        self.name = name
        self.mode = mode
        self.capabilities = ManagerCapabilities(
            handoff=True,
            headers=False,
            download_dir=True,
            connections=False,
            benchmark=True,
            resume=resume_supported,
        )
        self.created = 0
        self.drivers: list[FakeDriver] = []
        self._resume_supported = resume_supported

    def detect(self, *, env=None, use_registry=True) -> Path | None:
        return None

    def send(self, task, *, executable, env=None) -> HandoffResult:
        raise ManagerError("Fake adapter does not send files.", code="not_used")

    def create_benchmark_driver(
        self, task, *, executable, output_path, env=None
    ) -> BenchmarkDriver:
        self.created += 1
        mode = self.mode
        if self.mode == "resume_cycle":
            mode = "instant" if self.created == 1 else "resume"
        driver = FakeDriver(task.url, output_path, mode, self._resume_supported)
        self.drivers.append(driver)
        return driver


@contextlib.contextmanager
def patched_managers(adapters: list[FakeAdapter]):
    mapping = {adapter.id: adapter for adapter in adapters}

    def fake_get(manager_id: str) -> FakeAdapter:
        if manager_id not in mapping:
            raise ManagerError(f"Unknown download manager: {manager_id!r}", code="unknown_manager")
        return mapping[manager_id]

    def fake_info(manager_id: str, **kwargs: object) -> ManagerInfo:
        adapter = mapping[manager_id]
        executable = Path(sys.executable)
        return ManagerInfo(
            id=adapter.id,
            name=adapter.name,
            capabilities=adapter.capabilities,
            detected_path=executable,
            executable=executable,
            source="manual",
            installed=True,
            ready=True,
            message="Detected by test stub.",
            note=adapter.capabilities.note,
        )

    with mock.patch.object(benchmark_module, "get_manager", side_effect=fake_get), mock.patch.object(
        benchmark_module, "get_manager_info", side_effect=fake_info
    ):
        yield


# ---------------------------------------------------------------- server tests
class BenchmarkServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-server-")
        self.root = Path(self._temp.name)

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _make_server(self, size: int = 256 * 1024, **kwargs: object) -> tuple[BenchmarkServer, Path, str]:
        path = self.root / f"test-{size}-{len(list(self.root.iterdir()))}.bin"
        digest = generate_test_file(path, size)
        server = BenchmarkServer(
            path,
            filename="ulr-benchmark-test.bin",
            sha256=digest,
            size_bytes=size,
            **kwargs,
        ).start()
        return server, path, digest

    def test_generate_test_file_is_deterministic(self) -> None:
        first = self.root / "a.bin"
        second = self.root / "b.bin"
        digest_a = generate_test_file(first, 3 * 1024 + 17)
        digest_b = generate_test_file(second, 3 * 1024 + 17)
        self.assertEqual(digest_a, digest_b)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(first.stat().st_size, 3 * 1024 + 17)
        with self.assertRaises(ValueError):
            generate_test_file(self.root / "zero.bin", 0)
        with self.assertRaises(ValueError):
            generate_test_file(self.root / "huge.bin", MAX_TEST_SIZE_BYTES + 1)

    def test_http_head_get_range_and_error_replies(self) -> None:
        size = 256 * 1024
        server, path, digest = self._make_server(size=size)
        expected = path.read_bytes()
        base = server.url
        try:
            with urllib.request.urlopen(urllib.request.Request(base, method="HEAD")) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Content-Length"], str(size))
                self.assertEqual(response.headers["Accept-Ranges"], "bytes")
                self.assertIn("ulr-benchmark-test.bin", response.headers["Content-Disposition"])
                self.assertEqual(response.read(), b"")

            with urllib.request.urlopen(base) as response:
                body = response.read()
            self.assertEqual(len(body), size)
            import hashlib

            self.assertEqual(hashlib.sha256(body).hexdigest(), digest)

            request = urllib.request.Request(base, headers={"Range": "bytes=100-199"})
            with urllib.request.urlopen(request) as response:
                self.assertEqual(response.status, 206)
                self.assertEqual(response.headers["Content-Range"], f"bytes 100-199/{size}")
                self.assertEqual(response.read(), expected[100:200])

            request = urllib.request.Request(base, headers={"Range": "bytes=-100"})
            with urllib.request.urlopen(request) as response:
                self.assertEqual(response.read(), expected[-100:])

            request = urllib.request.Request(base, headers={"Range": "bytes=999999-"})
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request)
            self.assertEqual(caught.exception.code, 416)
            self.assertEqual(caught.exception.headers["Content-Range"], f"bytes */{size}")
            caught.exception.close()

            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(base.replace("ulr-benchmark-test.bin", "missing.bin"))
            self.assertEqual(caught.exception.code, 404)
            caught.exception.close()

            stats = server.trial_stats(server.baseline())
            self.assertEqual(stats.requests, 0)  # baseline taken after requests
        finally:
            server.close()

    def test_throttle_and_request_statistics(self) -> None:
        size = 256 * 1024
        server, _path, digest = self._make_server(size=size, throttle_bps=512 * 1024)
        baseline = server.baseline()
        try:
            started = time.monotonic()
            with urllib.request.urlopen(server.url, timeout=10) as response:
                body = response.read()
            elapsed = time.monotonic() - started
            import hashlib

            self.assertEqual(hashlib.sha256(body).hexdigest(), digest)
            self.assertGreaterEqual(elapsed, 0.30)
            stats = server.trial_stats(baseline)
            self.assertEqual(stats.requests, 1)
            self.assertEqual(stats.bytes_served, size)
            self.assertEqual(stats.rejected_connections, 0)
            self.assertGreaterEqual(stats.throttle_events, 2)
            self.assertGreater(stats.throttle_seconds, 0.2)
            self.assertGreater(stats.peak_window_speed_mib_s, 0.2)
            self.assertLess(stats.peak_window_speed_mib_s, 3.0)
            self.assertEqual(stats.max_active_connections, 1)
            live_speed = server.live_speed_mib_s(0.05)
            self.assertGreater(live_speed, 0.3)
            time.sleep(0.08)
            self.assertEqual(server.live_speed_mib_s(0.05), 0.0)
        finally:
            server.close()

    def test_connection_gate_queues_then_rejects_after_timeout(self) -> None:
        size = 2 * BLOCK_SIZE
        server, path, _digest = self._make_server(
            size=size,
            throttle_bps=BLOCK_SIZE,  # second 64 KiB block waits about one second
            max_connections=1,
            connection_wait_timeout=0.1,
        )
        expected = path.read_bytes()
        baseline = server.baseline()
        first_result: dict[str, object] = {}

        def first_request() -> None:
            try:
                with urllib.request.urlopen(server.url, timeout=10) as response:
                    first_result["body"] = response.read()
            except Exception as exc:  # pragma: no cover - reported by assertion
                first_result["error"] = exc

        thread = threading.Thread(target=first_request, daemon=True)
        try:
            thread.start()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and server.state.active_connections == 0:
                time.sleep(0.005)
            self.assertEqual(server.state.active_connections, 1)
            started = time.monotonic()
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(server.url, timeout=5)
            waited = time.monotonic() - started
            self.assertEqual(caught.exception.code, 503)
            self.assertEqual(caught.exception.headers["Retry-After"], "1")
            caught.exception.close()
            self.assertGreaterEqual(waited, 0.08)
            self.assertLess(waited, 0.8)
            thread.join(timeout=5)
            self.assertNotIn("error", first_result)
            self.assertEqual(first_result.get("body"), expected)
            stats = server.trial_stats(baseline)
            self.assertEqual(stats.requests, 2)
            self.assertEqual(stats.rejected_connections, 1)
            self.assertEqual(stats.max_active_connections, 1)
            self.assertEqual(stats.bytes_served, size)
        finally:
            server.close()


# ------------------------------------------------------- summary/fastest tests
class SummaryAndFastestTests(unittest.TestCase):
    def test_fastest_needs_two_managers_with_two_valid_runs(self) -> None:
        fast = _manager("fast", "Fast", [_full(1, 10.0), _full(2, 10.2)])
        slow = _manager("slow", "Slow", [_full(1, 6.0), _full(2, 6.2)])
        winners, note = compute_fastest([fast, slow], repeats=2)
        self.assertEqual(winners, ("fast",))
        self.assertIn("Fastest manager: Fast", note)

        winners, note = compute_fastest([fast, slow], repeats=1)
        self.assertEqual(winners, ())
        self.assertIn("at least 2 repeats", note)

        winners, note = compute_fastest([fast], repeats=2)
        self.assertEqual(winners, ())
        self.assertIn("At least two managers", note)

        one_valid = _manager("partial", "Partial", [_full(1, 11.0), _full(2, 0.0, status="failed", verified=False)])
        winners, note = compute_fastest([fast, one_valid], repeats=2)
        self.assertEqual(winners, ())
        self.assertIn("At least two managers", note)

        unverified = _manager("bad", "Bad", [_full(1, 12.0, verified=False), _full(2, 12.0, verified=False)])
        winners, _note = compute_fastest([fast, slow, unverified], repeats=2)
        self.assertEqual(winners, ("fast",))

    def test_fastest_tie_and_summary_numbers(self) -> None:
        first = _manager("a", "Alpha", [_full(1, 9.0), _full(2, 9.0)], [_resume(1), _resume(2, status="failed", average=0.0, verified=False, error="x")])
        second = _manager("b", "Beta", [_full(1, 9.004), _full(2, 8.996)])
        winners, note = compute_fastest([first, second], repeats=2)
        self.assertEqual(set(winners), {"a", "b"})
        self.assertIn("tie", note.lower())

        summary = summarize_manager(first, repeats=2, fastest_ids=("a",))
        self.assertTrue(summary.fastest)
        self.assertEqual(summary.valid_runs, 2)
        self.assertEqual(summary.failed_runs, 0)
        self.assertAlmostEqual(summary.average_speed_mib_s or 0.0, 9.0)
        self.assertEqual(summary.peak_speed_mib_s, 9.0)
        self.assertEqual(summary.average_time_seconds, 2.0)
        self.assertEqual(summary.observed_connections, 4)
        self.assertEqual(summary.result_text, "Completed (2/2) · resume failed")
        self.assertEqual(summary.resume_measured_runs, 1)
        self.assertEqual(summary.resume_failed_runs, 1)
        self.assertAlmostEqual(summary.average_resume_speed_mib_s or 0.0, 3.0)
        self.assertEqual(summary.resume_text, "1/2 measured · 3.00 MiB/s avg · 1 failed")

        partial = _manager(
            "c",
            "Gamma",
            [
                _full(1, 8.0),
                _full(2, 0.0, status="failed", error="boom"),
                _full(3, 0.0, status="cancelled", interrupted=True, verified=False, error="Cancelled by user."),
            ],
        )
        partial_summary = summarize_manager(partial, repeats=3)
        self.assertEqual(partial_summary.valid_runs, 1)
        self.assertEqual(partial_summary.failed_runs, 1)
        self.assertEqual(partial_summary.interrupted_runs, 1)
        self.assertEqual(partial_summary.result_text, "Partial (1/3)")

    def test_summary_for_skipped_and_not_taken_managers(self) -> None:
        not_found = _manager("x", "Missing", skip_reason="Missing program.")
        not_found.installed = False
        not_found.available = False
        self.assertEqual(summarize_manager(not_found, repeats=2).result_text, "Not found")
        needs_setup = _manager("y", "Needs Setup", skip_reason="Enable FolderWatch.")
        needs_setup.available = False
        self.assertEqual(summarize_manager(needs_setup, repeats=2).result_text, "Setup needed")
        handoff_only = _manager("z", "Handoff", skip_reason="Handoff only.")
        handoff_only.benchmark_supported = False
        self.assertEqual(summarize_manager(handoff_only, repeats=2).result_text, "Handoff only")
        cancelled = _manager("c", "Cancelled", skip_reason="Cancelled")
        self.assertEqual(summarize_manager(cancelled, repeats=2).result_text, "Cancelled")
        not_run = _manager("n", "Not Run")
        self.assertEqual(summarize_manager(not_run, repeats=2).result_text, "Not run")
        no_resume = summarize_manager(_manager("r", "No Resume", [_full(1, 1.0)], resume_supported=False), repeats=2)
        self.assertIn("not supported", no_resume.resume_text)

    def test_validate_config(self) -> None:
        valid = validate_config(
            BenchmarkConfig(
                manager_ids=("aria2", "ARIA2", "idm"),
                size_bytes=4 * MIB,
                throttle_bps=2 * MIB,
                connections=2,
                repeats=3,
                delete_files=False,
                manual_paths={"aria2": "C:/aria2c.exe", "idm": "", "motrix": "ignored.exe"},
                headers=[("Referer", "https://example.com/")],
            )
        )
        self.assertEqual(valid.manager_ids, ("aria2", "idm"))
        self.assertEqual(valid.manual_paths, {"aria2": "C:/aria2c.exe"})
        self.assertEqual(valid.headers, (("Referer", "https://example.com/"),))
        self.assertFalse(valid.delete_files)

        bad_configs = [
            BenchmarkConfig(manager_ids=()),
            BenchmarkConfig(manager_ids=("nope",)),
            BenchmarkConfig(manager_ids=("aria2",), size_bytes=100),
            BenchmarkConfig(manager_ids=("aria2",), size_bytes=True),  # type: ignore[arg-type]
            BenchmarkConfig(manager_ids=("aria2",), throttle_bps=-1),
            BenchmarkConfig(manager_ids=("aria2",), connections=0),
            BenchmarkConfig(manager_ids=("aria2",), connections=17),
            BenchmarkConfig(manager_ids=("aria2",), repeats=0),
            BenchmarkConfig(manager_ids=("aria2",), repeats=11),
            BenchmarkConfig(manager_ids=("aria2",), headers=[("Cookie", "secret")]),
            BenchmarkConfig(manager_ids=("aria2",), trial_timeout_seconds=0),
        ]
        for config in bad_configs:
            with self.subTest(config=config):
                with self.assertRaises(BenchmarkError):
                    validate_config(config)


# ----------------------------------------------------------------- engine tests
class BenchmarkEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-engine-")
        self.root = Path(self._temp.name)

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_fastest_manager_selected_from_repeated_runs(self) -> None:
        fast = FakeAdapter("fakefast", "Fast Fake", "instant")
        slow = FakeAdapter("fakeslow", "Slow Fake", "slow")
        events: list[object] = []
        with patched_managers([fast, slow]):
            runner = BenchmarkRunner(temp_parent=self.root, use_registry=False)
            session = runner.run(
                BenchmarkConfig(
                    manager_ids=("fakefast", "fakeslow"),
                    size_bytes=64 * 1024,
                    throttle_bps=0,
                    connections=2,
                    repeats=2,
                    delete_files=True,
                ),
                progress_callback=events.append,
            )
        self.assertFalse(session.cancelled)
        self.assertEqual(session.fastest_ids, ("fakefast",))
        self.assertIn("Fastest manager: Fast Fake", session.fastest_note)
        self.assertEqual(len(session.managers), 2)
        summaries = {item.manager_id: item for item in session_summaries(session)}
        fast_summary = summaries["fakefast"]
        slow_summary = summaries["fakeslow"]
        self.assertEqual(fast_summary.valid_runs, 2)
        self.assertEqual(fast_summary.failed_runs, 0)
        self.assertTrue(fast_summary.fastest)
        self.assertEqual(fast_summary.result_text, "Completed (2/2)")
        self.assertFalse(slow_summary.fastest)
        self.assertGreater(fast_summary.average_speed_mib_s or 0.0, slow_summary.average_speed_mib_s or 0.0)
        self.assertEqual(fast_summary.configured_connections, 2)
        self.assertGreater(fast_summary.peak_speed_mib_s or 0.0, 0.0)
        self.assertGreater(fast_summary.average_time_seconds or 0.0, 0.0)
        self.assertTrue(session.files_deleted)
        self.assertFalse(session.files_kept)
        self.assertEqual(
            [path.name for path in self.root.iterdir() if path.name.startswith("ulr_bench_")],
            [],
        )
        kinds = {getattr(event, "kind", "") for event in events}
        self.assertTrue(
            {"session_started", "manager_started", "phase_started", "progress", "phase_finished", "manager_finished", "session_finished"}
            <= kinds
        )
        csv_rows = list(csv.reader(io.StringIO(session_to_csv(session))))
        self.assertEqual(csv_rows[0], CSV_COLUMNS)
        self.assertEqual(len(csv_rows), 1 + 2 + 4)
        self.assertTrue(all(len(row) == len(CSV_COLUMNS) for row in csv_rows))

    def test_resume_flow_measures_only_bytes_served_after_pause(self) -> None:
        adapter = FakeAdapter("fakeresume", "Resume Fake", "resume_cycle", resume_supported=True)
        size = 256 * 1024
        events: list[object] = []
        with patched_managers([adapter]):
            runner = BenchmarkRunner(temp_parent=self.root, use_registry=False)
            session = runner.run(
                BenchmarkConfig(
                    manager_ids=("fakeresume",),
                    size_bytes=size,
                    throttle_bps=0,
                    connections=2,
                    repeats=1,
                    delete_files=True,
                ),
                progress_callback=events.append,
            )
        manager = session.managers[0]
        self.assertEqual(len(manager.trials), 1)
        full = manager.trials[0]
        self.assertEqual(full.status, "completed")
        self.assertTrue(full.verified)
        self.assertEqual(full.downloaded_bytes, size)
        self.assertEqual(len(manager.resume_trials), 1)
        resume = manager.resume_trials[0]
        self.assertEqual(resume.status, "measured")
        self.assertTrue(resume.verified)
        self.assertEqual(resume.resumed_from_bytes, size // 2)
        self.assertGreater(resume.initial_server_bytes, 0)
        self.assertEqual(resume.resumed_bytes, size - size // 2)
        self.assertGreater(resume.average_speed_mib_s, 0.0)
        self.assertGreater(resume.peak_speed_mib_s, 0.0)
        self.assertGreater(resume.server_range_requests, 0)
        self.assertEqual(resume.observed_connections, 1)
        self.assertLessEqual(resume.observed_connections, 2)
        summary = session_summaries(session)[0]
        self.assertEqual(summary.resume_measured_runs, 1)
        self.assertEqual(summary.average_resume_speed_mib_s, resume.average_speed_mib_s)
        self.assertEqual(summary.average_resume_time_seconds, resume.elapsed_seconds)
        self.assertEqual(session.fastest_ids, ())
        self.assertIn("at least 2 repeats", session.fastest_note)
        resume_events = [
            event for event in events if getattr(event, "phase", "") == "resume"
        ]
        self.assertTrue(any(getattr(event, "kind", "") == "phase_started" for event in resume_events))
        self.assertTrue(any(getattr(event, "kind", "") == "phase_finished" for event in resume_events))

    def test_failure_and_hash_mismatch_are_recorded_without_fabrication(self) -> None:
        failing = FakeAdapter("fakefail", "Fail Fake", "fail", resume_supported=True)
        with patched_managers([failing]):
            runner = BenchmarkRunner(temp_parent=self.root, use_registry=False)
            failed_session = runner.run(
                BenchmarkConfig(
                    manager_ids=("fakefail",),
                    size_bytes=64 * 1024,
                    throttle_bps=0,
                    repeats=1,
                    delete_files=True,
                )
            )
        manager = failed_session.managers[0]
        self.assertEqual(manager.trials[0].status, "failed")
        self.assertIn("Simulated download failure", manager.trials[0].error)
        self.assertFalse(manager.trials[0].verified)
        self.assertEqual(len(manager.resume_trials), 1)
        self.assertEqual(manager.resume_trials[0].status, "skipped")
        self.assertIn("full run did not complete", manager.resume_trials[0].error)
        summary = summarize_manager(manager, repeats=1)
        self.assertEqual(summary.result_text, "Failed (0/1)")
        self.assertEqual(summary.failed_runs, 1)
        self.assertIsNone(summary.average_speed_mib_s)
        self.assertEqual(failed_session.fastest_ids, ())
        details = describe_manager(failed_session, manager)
        self.assertIn("FAILED", details)
        self.assertIn("SKIPPED", details)

        mismatching = FakeAdapter("fakemismatch", "Mismatch Fake", "mismatch")
        with patched_managers([mismatching]):
            runner = BenchmarkRunner(temp_parent=self.root, use_registry=False)
            mismatch_session = runner.run(
                BenchmarkConfig(
                    manager_ids=("fakemismatch",),
                    size_bytes=64 * 1024,
                    throttle_bps=0,
                    repeats=1,
                    delete_files=True,
                )
            )
        mismatch_trial = mismatch_session.managers[0].trials[0]
        self.assertEqual(mismatch_trial.status, "failed")
        self.assertFalse(mismatch_trial.verified)
        self.assertIn("SHA-256 mismatch", mismatch_trial.error)
        self.assertTrue(failing.drivers and failing.drivers[0]._cancelled)
        self.assertTrue(mismatching.drivers and mismatching.drivers[0]._cancelled)

    def test_preallocated_output_from_server_completes_without_premature_mismatch(self) -> None:
        adapter = FakeAdapter("fakeprealloc", "Prealloc Fake", "prealloc")
        size = 128 * 1024
        with patched_managers([adapter]):
            runner = BenchmarkRunner(temp_parent=self.root, use_registry=False)
            session = runner.run(
                BenchmarkConfig(
                    manager_ids=("fakeprealloc",),
                    size_bytes=size,
                    throttle_bps=64 * 1024,
                    connections=1,
                    repeats=1,
                    delete_files=True,
                )
            )
        full = session.managers[0].trials[0]
        self.assertEqual(full.status, "completed", full.error)
        self.assertTrue(full.verified)
        self.assertEqual(full.downloaded_bytes, size)
        self.assertGreaterEqual(full.elapsed_seconds, 0.9)
        self.assertGreater(full.server_requests, 0)
        self.assertGreater(full.server_throttle_seconds, 0.0)

    def test_cancel_before_start_marks_manager_cancelled_and_cleans_up(self) -> None:
        adapter = FakeAdapter("fakeresume", "Resume Fake", "resume_cycle", resume_supported=True)
        cancel = threading.Event()
        cancel.set()
        with patched_managers([adapter]):
            runner = BenchmarkRunner(temp_parent=self.root, use_registry=False)
            session = runner.run(
                BenchmarkConfig(
                    manager_ids=("fakeresume",),
                    size_bytes=64 * 1024,
                    throttle_bps=0,
                    repeats=2,
                    delete_files=True,
                ),
                cancel_event=cancel,
            )
        self.assertTrue(session.cancelled)
        self.assertEqual(len(session.managers), 1)
        manager = session.managers[0]
        self.assertEqual(manager.skip_reason, "Cancelled")
        self.assertEqual(manager.trials, [])
        summary = summarize_manager(manager, repeats=2)
        self.assertEqual(summary.result_text, "Cancelled")
        self.assertEqual(session.fastest_ids, ())
        self.assertTrue(session.files_deleted)
        self.assertEqual(
            [path.name for path in self.root.iterdir() if path.name.startswith("ulr_bench_")],
            [],
        )

    def test_kept_files_history_and_safe_delete(self) -> None:
        store = BenchmarkStore(self.root / "data")
        fast = FakeAdapter("fakefast", "Fast Fake", "instant")
        with patched_managers([fast]):
            runner = BenchmarkRunner(
                store=store,
                temp_parent=self.root / "temp",
                downloads_root=store.downloads_root,
                use_registry=False,
            )
            (self.root / "temp").mkdir()
            session = runner.run(
                BenchmarkConfig(
                    manager_ids=("fakefast",),
                    size_bytes=64 * 1024,
                    throttle_bps=0,
                    repeats=1,
                    delete_files=False,
                )
            )
        self.assertTrue(session.files_kept)
        self.assertFalse(session.files_deleted)
        self.assertTrue(session.history_saved)
        self.assertIsNotNone(session.files_dir)
        kept_dir = Path(session.files_dir or "")
        self.assertTrue(kept_dir.is_dir())
        kept_file = kept_dir / "fakefast_repeat1_full" / "ulr-benchmark-test.bin"
        self.assertTrue(kept_file.is_file())
        self.assertEqual(kept_file.stat().st_size, 64 * 1024)
        self.assertEqual(
            [path.name for path in (self.root / "temp").iterdir() if path.name.startswith("ulr_bench_")],
            [],
        )
        saved = store.load_history()
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].session_id, session.session_id)
        self.assertTrue(saved[0].files_kept)
        self.assertEqual(saved[0].managers[0].trials[0].downloaded_bytes, 64 * 1024)

        updated = store.delete_session_files(session.session_id)
        self.assertIsNotNone(updated)
        assert updated is not None
        self.assertFalse(updated.files_kept)
        self.assertTrue(updated.files_deleted)
        self.assertIsNone(updated.files_dir)
        self.assertFalse(kept_dir.exists())
        reloaded = store.load_history()[0]
        self.assertFalse(reloaded.files_kept)
        self.assertTrue(reloaded.files_deleted)
        # A second delete is a harmless no-op.
        again = store.delete_session_files(session.session_id)
        self.assertIsNotNone(again)
        self.assertIsNone(store.delete_session_files("missing-session"))


# ------------------------------------------- serialization, CSV, detail tests
class SerializationAndReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-report-")
        self.root = Path(self._temp.name)
        self.session = BenchmarkSession(
            session_id="20261221-120000-abcdef",
            started_at="2026-12-21T12:00:00+00:00",
            finished_at="2026-12-21T12:00:10+00:00",
            test_filename="ulr-benchmark-test.bin",
            test_size_bytes=4 * MIB,
            test_sha256="a" * 64,
            throttle_bytes_per_sec=2 * MIB,
            connections=2,
            repeats=2,
            delete_files=False,
            fastest_ids=("aria2",),
            fastest_note="Fastest manager: aria2c (from repeated completed runs).",
            history_saved=True,
            files_dir=str(self.root / "downloads" / "session"),
            files_kept=True,
            notes=("A session note.",),
        )
        self.session.managers = [
            _manager(
                "aria2",
                "aria2c",
                [
                    FullTrialResult(
                        repeat=1,
                        status="completed",
                        elapsed_seconds=2.0,
                        downloaded_bytes=4 * MIB,
                        average_speed_mib_s=2.0,
                        peak_speed_mib_s=2.1,
                        configured_connections=2,
                        observed_connections=2,
                        server_requests=2,
                        server_range_requests=1,
                        server_throttle_events=12,
                        server_throttle_seconds=1.9,
                        verified=True,
                        notes=("A run note.",),
                        samples=(SpeedSample(0.5, 1 * MIB, 1.9),),
                    ),
                    _full(2, 1.9, elapsed=2.1, peak=2.05),
                ],
                [
                    ResumeTrialResult(
                        repeat=1,
                        status="measured",
                        resumed_from_bytes=1000,
                        initial_server_bytes=1048576,
                        resumed_bytes=3145728,
                        initial_elapsed_seconds=1.2,
                        elapsed_seconds=1.1,
                        average_speed_mib_s=2.73,
                        peak_speed_mib_s=2.9,
                        observed_connections=2,
                        server_requests=3,
                        server_range_requests=2,
                        server_throttle_events=4,
                        server_throttle_seconds=1.05,
                        verified=True,
                        samples=(SpeedSample(0.5, 2097152, 2.7),),
                    ),
                ],
            ),
            _manager("idm", "Internet Download Manager", [_full(1, 1.8), _full(2, 1.7)], resume_supported=False),
        ]

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_session_roundtrip_preserves_all_measurements(self) -> None:
        data = session_to_dict(self.session)
        text = json.dumps(data)
        restored = session_from_dict(json.loads(text))
        self.assertEqual(restored.session_id, self.session.session_id)
        self.assertEqual(restored.test_sha256, self.session.test_sha256)
        self.assertEqual(restored.fastest_ids, ("aria2",))
        self.assertEqual(restored.files_dir, self.session.files_dir)
        self.assertEqual(len(restored.managers), 2)
        aria = restored.managers[0]
        self.assertEqual(len(aria.trials), 2)
        self.assertEqual(len(aria.trials[0].samples), 1)
        self.assertAlmostEqual(aria.trials[0].samples[0].speed_mib_s, 1.9)
        resume = aria.resume_trials[0]
        self.assertEqual(resume.resumed_from_bytes, 1000)
        self.assertEqual(resume.initial_server_bytes, 1048576)
        self.assertEqual(resume.resumed_bytes, 3145728)
        self.assertEqual(resume.server_range_requests, 2)
        self.assertTrue(resume.verified)
        self.assertEqual(restored.notes, ("A session note.",))
        self.assertEqual(session_to_dict(restored), data)

    def test_csv_export_has_summary_and_detail_rows(self) -> None:
        text = session_to_csv(self.session)
        rows = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual(rows[0]["Row Type"], "summary")
        self.assertEqual(rows[0]["Manager"], "aria2c")
        self.assertEqual(rows[0]["Fastest"], "yes")
        self.assertEqual(rows[0]["Average Speed (MiB/s)"], "1.950")
        self.assertEqual(rows[0]["Peak Speed (MiB/s)"], "2.100")
        self.assertEqual(rows[0]["Time (s)"], "2.050")
        self.assertEqual(rows[0]["Configured Connections"], "2")
        self.assertEqual(rows[0]["Failed Runs"], "0")
        self.assertEqual(rows[0]["Interrupted Runs"], "0")
        self.assertEqual(rows[0]["Resume Status"], "1/1 measured · 2.73 MiB/s avg")
        self.assertEqual(rows[0]["Resume Speed (MiB/s)"], "2.730")
        self.assertEqual(rows[0]["Test File SHA-256"], "a" * 64)
        self.assertEqual(rows[0]["Server Throttle (MiB/s)"], "2")
        self.assertIn("A session note.", rows[0]["Notes"])
        types = [row["Row Type"] for row in rows]
        self.assertEqual(types, ["summary", "full_trial", "full_trial", "resume_trial", "summary", "full_trial", "full_trial"])
        resume_row = next(row for row in rows if row["Row Type"] == "resume_trial")
        self.assertEqual(resume_row["Status"], "measured")
        self.assertEqual(resume_row["Resumed From Bytes (partial file size)"], "1000")
        self.assertEqual(resume_row["Initial Phase Bytes Served"], "1048576")
        self.assertEqual(resume_row["Resumed Bytes Served"], "3145728")
        self.assertEqual(resume_row["Resume Time (s)"], "1.100")
        self.assertEqual(resume_row["Resume Speed (MiB/s)"], "2.730")
        self.assertEqual(resume_row["Verified SHA-256"], "yes")
        self.assertIn("Initial phase: 1.20 s", resume_row["Notes"])
        idm_summary = [row for row in rows if row["Row Type"] == "summary"][1]
        self.assertEqual(idm_summary["Fastest"], "no")
        self.assertIn("not supported", idm_summary["Resume Status"])

        target = export_session_csv(self.session, self.root / "reports" / "out.csv")
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_text(encoding="utf-8").count("\r\n") + target.read_text(encoding="utf-8").count("\n"), len(rows) + 1)

    def test_describe_manager_includes_metrics_limits_and_resume(self) -> None:
        session_view = BenchmarkSession(
            **{
                **self.session.__dict__,
                "fastest_ids": ("aria2",),
            }
        )
        text = describe_manager(session_view, session_view.managers[0])
        self.assertIn("aria2c", text)
        self.assertIn("FASTEST", text)
        self.assertIn("Full run 1: COMPLETED (SHA-256 verified)", text)
        self.assertIn("Resume run 1: MEASURED (SHA-256 verified)", text)
        self.assertIn("server delivered 1,048,576 bytes before the pause", text)
        self.assertIn("server delivered 3,145,728 bytes", text)
        self.assertIn("Server conditions: local loopback test server", text)
        self.assertIn("connection cap 2", text)
        self.assertIn("total throughput cap 2 MiB/s", text)
        self.assertIn("A session note.", text)
        self.assertIn("Downloaded test files kept in", text)
        idm_text = describe_manager(session_view, session_view.managers[1])
        self.assertIn("Resume: not measured", idm_text)


# ------------------------------------------------------------------ store tests
class BenchmarkStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-store-")
        self.root = Path(self._temp.name)
        self.store = BenchmarkStore(self.root / "bench")

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_settings_defaults_and_sanitizing(self) -> None:
        defaults = self.store.load_settings()
        self.assertEqual(defaults["manager_paths"], {})
        self.assertEqual(defaults["handoff_manager"], "fdm")
        self.assertIsNone(defaults["benchmark_managers"])
        self.assertEqual(defaults["size_bytes"], 16 * MIB)
        self.assertEqual(defaults["throttle_bps"], 8 * MIB)
        self.assertEqual(defaults["connections"], 4)
        self.assertEqual(defaults["repeats"], 2)
        self.assertTrue(defaults["delete_files"])

        saved = self.store.save_settings(
            {
                "manager_paths": {"aria2": " C:/Tools/aria2c.exe ", "bogus": "x", "idm": 5},
                "download_dir": "  C:/Downloads  ",
                "handoff_manager": "unknown",
                "benchmark_managers": ["aria2", "ARIA2", "bogus", "idm"],
                "size_bytes": 8 * MIB,
                "throttle_bps": 4 * MIB,
                "connections": 8,
                "repeats": 3,
                "delete_files": False,
            }
        )
        self.assertEqual(saved["manager_paths"], {"aria2": "C:/Tools/aria2c.exe"})
        self.assertEqual(saved["download_dir"], "C:/Downloads")
        self.assertEqual(saved["handoff_manager"], "fdm")
        self.assertEqual(saved["benchmark_managers"], ["aria2", "idm"])
        self.assertEqual(saved["size_bytes"], 8 * MIB)
        self.assertEqual(saved["throttle_bps"], 4 * MIB)
        self.assertEqual(saved["connections"], 8)
        self.assertEqual(saved["repeats"], 3)
        self.assertFalse(saved["delete_files"])
        self.assertEqual(self.store.load_settings(), saved)

        clamped = self.store.save_settings(
            {
                "size_bytes": True,
                "throttle_bps": 12345,
                "connections": 99,
                "repeats": -1,
                "delete_files": "yes",
                "handoff_manager": "motrix",
            }
        )
        self.assertEqual(clamped["size_bytes"], 16 * MIB)
        self.assertEqual(clamped["throttle_bps"], 8 * MIB)
        self.assertEqual(clamped["connections"], 4)
        self.assertEqual(clamped["repeats"], 2)
        self.assertIs(clamped["delete_files"], True)
        self.assertEqual(clamped["handoff_manager"], "motrix")

    def test_settings_reject_copy_only_and_non_benchmark_managers(self) -> None:
        saved = self.store.save_settings(
            {
                "manager_paths": {
                    "downthemall": "C:/fake/dta.exe",
                    "gopeed": " C:/fake/gopeed.exe ",
                    "aria2": "C:/fake/aria2c.exe",
                },
                "handoff_manager": "downthemall",
                "benchmark_managers": [
                    "downthemall",
                    "gopeed",
                    "brisk",
                    "aria2next",
                    "aria2",
                    "ARIA2",
                ],
            }
        )
        self.assertEqual(saved["handoff_manager"], "fdm")
        # Gopeed and Aria2 Next have a benchmark driver; DowThemAll and Brisk do not.
        self.assertEqual(saved["benchmark_managers"], ["gopeed", "aria2next", "aria2"])
        self.assertEqual(
            saved["manager_paths"],
            {"gopeed": "C:/fake/gopeed.exe", "aria2": "C:/fake/aria2c.exe"},
        )
        # Handoff-only managers are valid handoff targets, but not benchmark targets.
        allowed = self.store.save_settings({"handoff_manager": "gopeed"})
        self.assertEqual(allowed["handoff_manager"], "gopeed")
        self.assertIsNone(allowed["benchmark_managers"])

    def test_history_order_limit_and_corruption_handling(self) -> None:
        self.assertEqual(self.store.load_history(), [])
        sessions = [
            BenchmarkSession(
                session_id=f"s{i:02d}",
                started_at="2026-12-21T12:00:00+00:00",
                test_size_bytes=1024,
                repeats=2,
            )
            for i in range(35)
        ]
        self.store.save_history(sessions)
        loaded = self.store.load_history()
        self.assertEqual(len(loaded), HISTORY_LIMIT)
        self.assertEqual(loaded[0].session_id, "s00")
        self.assertEqual(loaded[-1].session_id, "s29")
        added = self.store.add_session(sessions[5])
        self.assertEqual(added[0].session_id, "s05")
        self.assertEqual(len([item for item in added if item.session_id == "s05"]), 1)
        self.assertEqual(len(added), HISTORY_LIMIT)
        self.store.history_path.write_text("{not json", encoding="utf-8")
        self.assertEqual(self.store.load_history(), [])
        self.store.history_path.write_text('{"sessions": [{"session_id": ""}, "bad", 5]}', encoding="utf-8")
        self.assertEqual(self.store.load_history(), [])

    def test_delete_session_files_refuses_paths_outside_downloads_root(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("do not delete", encoding="utf-8")
        session = BenchmarkSession(
            session_id="outside-1",
            started_at="2026-12-21T12:00:00+00:00",
            files_kept=True,
            files_dir=str(outside),
        )
        self.store.save_history([session])
        with self.assertRaises(BenchmarkStoreError) as caught:
            self.store.delete_session_files("outside-1")
        self.assertIn("outside the benchmark downloads folder", caught.exception.message)
        self.assertTrue((outside / "keep.txt").is_file())
        self.assertTrue(self.store.load_history()[0].files_kept)

    def test_delete_session_files_refuses_the_downloads_root_itself(self) -> None:
        self.store.downloads_root.mkdir(parents=True, exist_ok=True)
        other = self.store.downloads_root / "other-session"
        other.mkdir()
        (other / "keep.bin").write_bytes(b"keep")
        session = BenchmarkSession(
            session_id="root-1",
            started_at="2026-12-21T12:00:00+00:00",
            files_kept=True,
            files_dir=str(self.store.downloads_root),
        )
        self.store.save_history([session])
        with self.assertRaises(BenchmarkStoreError) as caught:
            self.store.delete_session_files("root-1")
        self.assertIn("root folder", caught.exception.message)
        self.assertTrue((other / "keep.bin").is_file())
        self.assertTrue(self.store.load_history()[0].files_kept)

    def test_delete_session_files_removes_only_its_folder(self) -> None:
        self.store.downloads_root.mkdir(parents=True, exist_ok=True)
        other = self.store.downloads_root / "other-session"
        other.mkdir()
        (other / "other.bin").write_bytes(b"keep")
        session_dir = self.store.downloads_root / "session-1"
        session_dir.mkdir()
        (session_dir / "file.bin").write_bytes(b"delete")
        session = BenchmarkSession(
            session_id="session-1",
            started_at="2026-12-21T12:00:00+00:00",
            files_kept=True,
            files_dir=str(session_dir),
        )
        self.store.save_history([session])
        updated = self.store.delete_session_files("session-1")
        self.assertIsNotNone(updated)
        assert updated is not None
        self.assertFalse(session_dir.exists())
        self.assertTrue((other / "other.bin").is_file())
        self.assertTrue(self.store.history_path.is_file())


# ------------------------------------------------------ live aria2c integration
class Aria2LiveIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-aria-live-")
        self.root = Path(self._temp.name)

    def tearDown(self) -> None:
        self._temp.cleanup()

    @unittest.skipUnless(shutil.which("aria2c"), "aria2c is not installed on this computer")
    def test_real_aria2c_full_and_resume_runs_are_verified_and_cleaned_up(self) -> None:
        events: list[object] = []
        runner = BenchmarkRunner(temp_parent=self.root, use_registry=False)
        session = runner.run(
            BenchmarkConfig(
                manager_ids=("aria2",),
                size_bytes=4 * MIB,
                throttle_bps=2 * MIB,
                connections=2,
                repeats=1,
                delete_files=True,
            ),
            progress_callback=events.append,
        )
        self.assertFalse(session.cancelled)
        self.assertEqual(len(session.managers), 1)
        manager = session.managers[0]
        self.assertEqual(manager.manager_id, "aria2")
        self.assertEqual(manager.skip_reason, "")
        self.assertEqual(len(manager.trials), 1)
        full = manager.trials[0]
        self.assertEqual(full.status, "completed", full.error)
        self.assertTrue(full.verified)
        self.assertEqual(full.downloaded_bytes, 4 * MIB)
        self.assertGreaterEqual(full.elapsed_seconds, 1.3)
        self.assertLess(full.elapsed_seconds, 4.5)
        self.assertGreater(full.average_speed_mib_s, 0.5)
        self.assertLess(full.average_speed_mib_s, 3.0)
        self.assertGreater(full.peak_speed_mib_s, 0.5)
        self.assertLess(full.peak_speed_mib_s, 4.0)
        self.assertGreaterEqual(full.observed_connections, 1)
        self.assertLessEqual(full.observed_connections, 2)
        self.assertEqual(full.configured_connections, 2)
        self.assertEqual(full.server_rejected_connections, 0)
        self.assertGreater(full.server_requests, 0)
        self.assertGreater(full.server_range_requests, 0)
        self.assertGreater(full.server_throttle_events, 0)
        self.assertGreater(full.server_throttle_seconds, 0.0)

        self.assertEqual(len(manager.resume_trials), 1)
        resume = manager.resume_trials[0]
        self.assertEqual(resume.status, "measured", resume.error)
        self.assertTrue(resume.verified)
        self.assertGreater(resume.resumed_from_bytes, 0)
        self.assertLess(resume.resumed_from_bytes, 4 * MIB)
        self.assertGreater(resume.initial_server_bytes, 0)
        self.assertGreater(resume.resumed_bytes, 0)
        self.assertLess(resume.resumed_bytes, 4 * MIB + 512 * 1024)
        self.assertGreater(resume.elapsed_seconds, 0.3)
        self.assertLess(resume.elapsed_seconds, 4.5)
        self.assertGreater(resume.average_speed_mib_s, 0.3)
        self.assertGreater(resume.peak_speed_mib_s, 0.3)
        self.assertLessEqual(resume.observed_connections, 2)
        self.assertEqual(resume.server_rejected_connections, 0)
        self.assertGreater(resume.server_range_requests, 0)

        self.assertTrue(session.files_deleted)
        self.assertFalse(session.files_kept)
        self.assertIsNone(session.files_dir)
        self.assertEqual(
            [path.name for path in self.root.iterdir() if path.name.startswith("ulr_bench_")],
            [],
        )
        self.assertEqual(session.fastest_ids, ())
        self.assertIn("at least 2 repeats", session.fastest_note)
        summary = session_summaries(session)[0]
        self.assertEqual(summary.result_text, "Completed (1/1)")
        self.assertEqual(summary.resume_measured_runs, 1)
        csv_text = session_to_csv(session)
        rows = list(csv.DictReader(io.StringIO(csv_text)))
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["Verified SHA-256"], "")
        self.assertEqual(rows[0]["Fastest"], "no")
        full_row = next(row for row in rows if row["Row Type"] == "full_trial")
        resume_row = next(row for row in rows if row["Row Type"] == "resume_trial")
        self.assertEqual(full_row["Verified SHA-256"], "yes")
        self.assertEqual(resume_row["Verified SHA-256"], "yes")
        self.assertEqual(resume_row["Status"], "measured")
        self.assertEqual(resume_row["Rejected Connections (503)"], "0")
        self.assertEqual(resume_row["Test File Size (bytes)"], str(4 * MIB))


if __name__ == "__main__":
    unittest.main()
