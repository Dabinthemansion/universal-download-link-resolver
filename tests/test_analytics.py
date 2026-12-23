"""Tests for analytics computed from recorded benchmark and queue history data."""

from __future__ import annotations

import math
import time
import unittest

from vikingfile_resolver.analytics import (
    benchmark_manager_stats,
    benchmark_session_comparisons,
    build_analytics_report,
    build_live_analytics,
    estimate_eta_seconds,
    real_manager_stats,
    real_provider_stats,
)
from vikingfile_resolver.benchmark import (
    MIB,
    BenchmarkSession,
    FullTrialResult,
    ManagerBenchmarkResult,
    ResumeTrialResult,
)
from vikingfile_resolver.download_managers import manager_display_name
from vikingfile_resolver.queue_engine import DownloadQueue
from vikingfile_resolver.queue_models import HistoryEntry, QueueItem


def _full(
    repeat: int,
    average: float,
    *,
    elapsed: float = 2.0,
    peak: float | None = None,
    status: str = "completed",
    verified: bool = True,
) -> FullTrialResult:
    return FullTrialResult(
        repeat=repeat,
        status=status,
        elapsed_seconds=elapsed if status == "completed" else 0.0,
        downloaded_bytes=int(average * MIB * elapsed) if status == "completed" else 0,
        average_speed_mib_s=average if status == "completed" else 0.0,
        peak_speed_mib_s=(average + 1.0 if peak is None else peak) if status == "completed" else 0.0,
        verified=verified and status == "completed",
    )


def _resume(repeat: int, average: float, *, status: str = "measured") -> ResumeTrialResult:
    return ResumeTrialResult(
        repeat=repeat,
        status=status,
        elapsed_seconds=1.0 if status == "measured" else 0.0,
        average_speed_mib_s=average if status == "measured" else 0.0,
        peak_speed_mib_s=(average + 0.5) if status == "measured" else 0.0,
        verified=status == "measured",
    )


def _session(session_id: str, started_at: str, managers: list[ManagerBenchmarkResult], *, repeats: int = 2) -> BenchmarkSession:
    return BenchmarkSession(
        session_id=session_id,
        started_at=started_at,
        test_size_bytes=16 * MIB,
        repeats=repeats,
        connections=4,
        managers=managers,
    )


def _entry(
    entry_id: str,
    *,
    provider: str = "VikingFile",
    host: str = "vikingfile.com",
    manager_id: str = "aria2",
    status: str = "Completed",
    duration: float | None = None,
    average: float | None = None,
    peak: float | None = None,
) -> HistoryEntry:
    return HistoryEntry(
        id=entry_id,
        item_id=f"item-{entry_id}",
        name=f"file-{entry_id}.bin",
        filename=f"file-{entry_id}.bin",
        provider=provider,
        host=host,
        manager_id=manager_id,
        size_bytes=10 * MIB,
        status=status,
        duration_seconds=duration,
        average_speed_mib_s=average,
        peak_speed_mib_s=peak,
    )


class LiveAnalyticsTests(unittest.TestCase):
    def test_eta_uses_measured_remaining_bytes_and_average_speed(self) -> None:
        self.assertAlmostEqual(estimate_eta_seconds(2 * MIB, 2.0) or 0.0, 1.0)
        self.assertIsNone(estimate_eta_seconds(0, 2.0))
        self.assertIsNone(estimate_eta_seconds(None, 2.0))
        self.assertIsNone(estimate_eta_seconds(2 * MIB, 0.0))
        self.assertIsNone(estimate_eta_seconds(2 * MIB, -1.0))
        self.assertIsNone(estimate_eta_seconds(True, 2.0))  # type: ignore[arg-type]

    def test_live_snapshot_keeps_samples_and_marks_unknown_eta(self) -> None:
        snapshot = build_live_analytics(
            current_speed_mib_s=3.0,
            average_speed_mib_s=2.0,
            peak_speed_mib_s=4.0,
            bytes_done=4 * MIB,
            bytes_total=8 * MIB,
            percent=50.0,
            elapsed_seconds=2.0,
            progress_points=[(0.0, 0.0), (1.0, 25.0), (2.0, 50.0)],
        )
        self.assertAlmostEqual(snapshot.eta_seconds or 0.0, 2.0)
        self.assertEqual(snapshot.percent, 50.0)
        self.assertEqual(snapshot.progress_points[-1], (2.0, 50.0))

        unknown = build_live_analytics(
            current_speed_mib_s=1.0,
            average_speed_mib_s=0.0,
            peak_speed_mib_s=1.0,
            bytes_done=0,
            bytes_total=0,
            percent=0.0,
            elapsed_seconds=0.0,
        )
        self.assertIsNone(unknown.eta_seconds)
        self.assertEqual(unknown.average_speed_mib_s, 0.0)

        derived = build_live_analytics(
            current_speed_mib_s=2.0,
            average_speed_mib_s=0.0,
            peak_speed_mib_s=2.0,
            bytes_done=2 * MIB,
            bytes_total=4 * MIB,
            percent=50.0,
            elapsed_seconds=1.0,
        )
        self.assertAlmostEqual(derived.average_speed_mib_s, 2.0)
        self.assertAlmostEqual(derived.eta_seconds or 0.0, 1.0)


class BenchmarkAnalyticsTests(unittest.TestCase):
    def setUp(self) -> None:
        aria = ManagerBenchmarkResult(
            manager_id="aria2",
            manager_name="aria2c",
            trials=[
                _full(1, 5.0, elapsed=2.0, peak=6.0),
                _full(2, 5.0, elapsed=2.0, peak=6.0),
                _full(3, 0.0, status="failed", verified=False),
                _full(4, 0.0, status="cancelled", verified=False),
            ],
            resume_trials=[_resume(1, 4.0), _resume(2, 0.0, status="failed")],
        )
        self.sessions = [
            _session("session-one", "2026-01-01T10:00:00", [aria], repeats=4),
            _session(
                "session-two",
                "2026-01-02T10:00:00",
                [
                    ManagerBenchmarkResult(
                        manager_id="aria2",
                        manager_name="aria2c",
                        trials=[_full(1, 7.0, elapsed=1.0, peak=9.0)],
                    ),
                    ManagerBenchmarkResult(
                        manager_id="motrix",
                        manager_name="Motrix",
                        trials=[_full(1, 3.0, elapsed=2.5, peak=3.5)],
                    ),
                ],
                repeats=1,
            ),
        ]

    def test_benchmark_manager_totals_use_only_recorded_trials(self) -> None:
        rows = benchmark_manager_stats(self.sessions)
        self.assertEqual([row.manager_id for row in rows], ["aria2", "motrix"])
        aria = rows[0]
        self.assertEqual(aria.sessions, 2)
        self.assertEqual(aria.valid_runs, 3)
        self.assertEqual(aria.failed_runs, 1)
        self.assertEqual(aria.cancelled_runs, 1)
        self.assertAlmostEqual(aria.average_speed_mib_s or 0.0, (5.0 * 2 + 7.0) / 3)
        self.assertEqual(aria.peak_speed_mib_s, 9.0)
        self.assertAlmostEqual(aria.average_time_seconds or 0.0, (2.0 * 2 + 1.0) / 3)
        self.assertEqual(aria.resume_measured_runs, 1)
        self.assertEqual(aria.resume_failed_runs, 1)
        self.assertAlmostEqual(aria.average_resume_speed_mib_s or 0.0, 4.0)
        self.assertAlmostEqual(aria.benchmark_success_rate or 0.0, 3 / 4)
        motrix = rows[1]
        self.assertEqual(motrix.valid_runs, 1)
        self.assertAlmostEqual(motrix.average_speed_mib_s or 0.0, 3.0)
        self.assertAlmostEqual(motrix.benchmark_success_rate or 0.0, 1.0)

    def test_benchmark_session_comparison_keeps_sessions_separate(self) -> None:
        rows = benchmark_session_comparisons(self.sessions)
        self.assertEqual([row.session_id for row in rows], ["session-one", "session-two"])
        first = rows[0]
        self.assertEqual(first.repeats, 4)
        self.assertEqual(len(first.managers), 1)
        self.assertEqual(first.managers[0].valid_runs, 2)
        self.assertAlmostEqual(first.managers[0].average_speed_mib_s or 0.0, 5.0)
        second = {item.manager_id: item for item in rows[1].managers}
        self.assertAlmostEqual(second["aria2"].average_speed_mib_s or 0.0, 7.0)
        self.assertAlmostEqual(second["motrix"].average_speed_mib_s or 0.0, 3.0)

    def test_session_without_valid_runs_reports_no_speed(self) -> None:
        failed = _session(
            "session-failed",
            "2026-01-03T10:00:00",
            [
                ManagerBenchmarkResult(
                    manager_id="aria2",
                    manager_name="aria2c",
                    trials=[_full(1, 0.0, status="failed", verified=False)],
                )
            ],
            repeats=1,
        )
        rows = benchmark_session_comparisons([failed])
        self.assertEqual(len(rows), 1)
        manager = rows[0].managers[0]
        self.assertEqual(manager.valid_runs, 0)
        self.assertEqual(manager.failed_runs, 1)
        self.assertIsNone(manager.average_speed_mib_s)
        totals = benchmark_manager_stats([failed])
        self.assertEqual(totals[0].valid_runs, 0)
        self.assertIsNone(totals[0].average_speed_mib_s)
        self.assertEqual(totals[0].benchmark_success_rate, 0.0)


class HistoryAnalyticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.entries = [
            _entry("1", duration=10.0, average=2.0, peak=3.0),
            _entry("2", duration=20.0, average=4.0, peak=5.0),
            _entry("3", status="Failed", duration=5.0),
            _entry("4", provider="Pixeldrain", host="pixeldrain.com", manager_id="idm"),
            _entry(
                "5",
                provider="Pixeldrain",
                host="pixeldrain.com",
                manager_id="idm",
                status="Cancelled",
                duration=4.0,
            ),
        ]

    def test_provider_totals_use_recorded_times_and_speeds(self) -> None:
        rows = {row.key: row for row in real_provider_stats(self.entries)}
        self.assertEqual(set(rows), {"vikingfile", "pixeldrain"})
        viking = rows["vikingfile"]
        self.assertEqual(viking.label, "VikingFile")
        self.assertEqual(viking.total, 3)
        self.assertEqual(viking.completed, 2)
        self.assertEqual(viking.failed, 1)
        self.assertEqual(viking.cancelled, 0)
        self.assertAlmostEqual(viking.success_rate or 0.0, 2 / 3)
        self.assertEqual(viking.measured_times, 2)
        self.assertAlmostEqual(viking.average_time_seconds or 0.0, 15.0)
        self.assertEqual(viking.measured_speeds, 2)
        # Speed is weighted by recorded duration: (2*10 + 4*20) / 30.
        self.assertAlmostEqual(viking.average_speed_mib_s or 0.0, 100.0 / 30.0)
        self.assertEqual(viking.peak_speed_mib_s, 5.0)
        pixel = rows["pixeldrain"]
        self.assertEqual(pixel.total, 2)
        self.assertEqual(pixel.completed, 1)
        self.assertEqual(pixel.cancelled, 1)
        self.assertEqual(pixel.success_rate, 1.0)
        self.assertEqual(pixel.measured_times, 0)
        self.assertIsNone(pixel.average_time_seconds)
        self.assertIsNone(pixel.average_speed_mib_s)
        self.assertIsNone(pixel.peak_speed_mib_s)

    def test_manager_totals_keep_failed_and_cancelled_out_of_success_rate(self) -> None:
        rows = {row.key: row for row in real_manager_stats(self.entries)}
        self.assertEqual(set(rows), {"aria2", "idm"})
        aria = rows["aria2"]
        self.assertEqual(aria.label, manager_display_name("aria2"))
        self.assertEqual(aria.completed, 2)
        self.assertEqual(aria.failed, 1)
        self.assertAlmostEqual(aria.success_rate or 0.0, 2 / 3)
        idm = rows["idm"]
        self.assertEqual(idm.completed, 1)
        self.assertEqual(idm.failed, 0)
        self.assertEqual(idm.cancelled, 1)
        self.assertEqual(idm.success_rate, 1.0)
        self.assertEqual(idm.measured_speeds, 0)

    def test_report_counts_both_sources_separately(self) -> None:
        session = _session(
            "s1",
            "2026-01-01T10:00:00",
            [
                ManagerBenchmarkResult(
                    manager_id="aria2",
                    manager_name="aria2c",
                    trials=[_full(1, 5.0)],
                )
            ],
            repeats=1,
        )
        report = build_analytics_report([session], self.entries)
        self.assertEqual(report.benchmark_sessions, 1)
        self.assertEqual(report.queue_entries, 5)
        self.assertEqual(len(report.benchmark_managers), 1)
        self.assertEqual(len(report.session_comparisons), 1)
        self.assertEqual(len(report.real_managers), 2)
        self.assertEqual(len(report.real_providers), 2)


class HistoryModelTests(unittest.TestCase):
    def test_old_history_entry_loads_with_missing_measurements(self) -> None:
        old = {
            "id": "old1",
            "item_id": "item1",
            "name": "old.bin",
            "filename": "old.bin",
            "provider": "VikingFile",
            "host": "vikingfile.com",
            "manager_id": "aria2",
            "size_bytes": 1024,
            "status": "Completed",
            "finished_at": 1000.0,
        }
        entry = HistoryEntry.from_dict(old)
        assert entry is not None
        self.assertIsNone(entry.started_at)
        self.assertIsNone(entry.duration_seconds)
        self.assertIsNone(entry.average_speed_mib_s)
        self.assertIsNone(entry.peak_speed_mib_s)
        data = entry.to_dict()
        for key in (
            "started_at",
            "duration_seconds",
            "average_speed_mib_s",
            "peak_speed_mib_s",
        ):
            self.assertIn(key, data)
        restored = HistoryEntry.from_dict(data)
        assert restored is not None
        self.assertEqual(restored.id, "old1")
        self.assertIsNone(restored.duration_seconds)

    def test_invalid_measurements_are_rejected_or_capped(self) -> None:
        raw = {
            "item_id": "item2",
            "name": "bad.bin",
            "status": "Completed",
            "finished_at": 1000.0,
            "started_at": True,
            "duration_seconds": -5,
            "average_speed_mib_s": math.nan,
            "peak_speed_mib_s": 999999.0,
        }
        entry = HistoryEntry.from_dict(raw)
        assert entry is not None
        self.assertIsNone(entry.started_at)
        self.assertIsNone(entry.duration_seconds)
        self.assertIsNone(entry.average_speed_mib_s)
        self.assertEqual(entry.peak_speed_mib_s, 100000.0)
        raw["duration_seconds"] = float("inf")
        raw["average_speed_mib_s"] = 2.5
        entry = HistoryEntry.from_dict(raw)
        assert entry is not None
        self.assertIsNone(entry.duration_seconds)
        self.assertEqual(entry.average_speed_mib_s, 2.5)

    def test_queue_item_peak_speed_roundtrip(self) -> None:
        item = QueueItem(
            id="q1",
            name="file.bin",
            filename="file.bin",
            original_url="https://host.test/a",
            peak_speed_mib_s=3.4,
        )
        item.attempt_start_bytes = 6 * MIB
        restored = QueueItem.from_dict(item.to_dict())
        self.assertEqual(restored.peak_speed_mib_s, 3.4)
        self.assertEqual(restored.attempt_start_bytes, 6 * MIB)
        old = item.to_dict()
        old.pop("peak_speed_mib_s")
        old.pop("attempt_start_bytes")
        legacy = QueueItem.from_dict(old)
        self.assertEqual(legacy.peak_speed_mib_s, 0.0)
        self.assertEqual(legacy.attempt_start_bytes, 0)

    def test_queue_history_records_measured_duration_and_speeds(self) -> None:
        engine = DownloadQueue.__new__(DownloadQueue)
        engine.history = []
        engine._save_history_locked = lambda: None  # type: ignore[method-assign]
        now = time.time()
        item = QueueItem(
            id="done1",
            name="file.bin",
            filename="file.bin",
            original_url="https://host.test/a",
            provider="VikingFile",
            host="vikingfile.com",
            manager_id="aria2",
            size_bytes=10 * MIB,
            downloaded_bytes=10 * MIB,
            status="Completed",
            started_at=now - 10.0,
            finished_at=now,
            peak_speed_mib_s=4.5,
        )
        engine._add_history_locked(item, "Completed")
        entry = engine.history[0]
        self.assertAlmostEqual(entry.duration_seconds or 0.0, 10.0, places=3)
        self.assertAlmostEqual(entry.average_speed_mib_s or 0.0, 1.0, places=3)
        self.assertEqual(entry.peak_speed_mib_s, 4.5)
        self.assertEqual(entry.started_at, now - 10.0)

        failed = QueueItem(
            id="fail1",
            name="failed.bin",
            filename="failed.bin",
            original_url="https://host.test/b",
            status="Failed",
            started_at=now - 5.0,
            finished_at=now,
            peak_speed_mib_s=2.0,
        )
        engine._add_history_locked(failed, "Failed", "network error")
        failed_entry = engine.history[0]
        self.assertAlmostEqual(failed_entry.duration_seconds or 0.0, 5.0, places=3)
        self.assertIsNone(failed_entry.average_speed_mib_s)
        self.assertIsNone(failed_entry.peak_speed_mib_s)

        # Retry that carries 6 MiB of partial data records only the 4 MiB moved
        # during this attempt: 4 MiB / 5 s = 0.8 MiB/s.
        partial = QueueItem(
            id="partial1",
            name="partial.bin",
            filename="partial.bin",
            original_url="https://host.test/d",
            manager_id="aria2",
            size_bytes=10 * MIB,
            downloaded_bytes=10 * MIB,
            attempt_start_bytes=6 * MIB,
            status="Completed",
            started_at=now - 5.0,
            finished_at=now,
            peak_speed_mib_s=2.0,
        )
        engine._add_history_locked(partial, "Completed")
        partial_entry = engine.history[0]
        self.assertAlmostEqual(partial_entry.average_speed_mib_s or 0.0, 0.8, places=3)
        self.assertEqual(partial_entry.peak_speed_mib_s, 2.0)

        untracked = QueueItem(
            id="manual1",
            name="manual.bin",
            filename="manual.bin",
            original_url="https://host.test/c",
            manager_id="fdm",
            size_bytes=10 * MIB,
            downloaded_bytes=10 * MIB,
            status="Completed",
            tracking=False,
            started_at=now - 100.0,
            finished_at=now,
            peak_speed_mib_s=1.0,
        )
        engine._add_history_locked(untracked, "Completed")
        untracked_entry = engine.history[0]
        self.assertIsNone(untracked_entry.started_at)
        self.assertIsNone(untracked_entry.duration_seconds)
        self.assertIsNone(untracked_entry.average_speed_mib_s)
        self.assertIsNone(untracked_entry.peak_speed_mib_s)


if __name__ == "__main__":
    unittest.main()
