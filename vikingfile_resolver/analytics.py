"""Analytics built only from recorded benchmark and download-history data.

This module never invents measurements. Benchmark statistics come from saved
local test sessions and real-download statistics come from local queue history.
The two sources are always kept separate so controlled test speed is not mixed
with everyday download speed.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Iterable, Sequence

from .benchmark import BenchmarkSession, session_summaries
from .download_managers import manager_display_name
from .queue_models import HistoryEntry

MIB = 1024 * 1024
MAX_SPEED_MIB_S = 100000.0


def estimate_eta_seconds(remaining_bytes: int | float | None, average_mib_s: float | None) -> float | None:
    """Estimate time left from measured bytes remaining and measured average speed."""
    if remaining_bytes is None or average_mib_s is None:
        return None
    if isinstance(remaining_bytes, bool) or isinstance(average_mib_s, bool):
        return None
    try:
        remaining = float(remaining_bytes)
        speed = float(average_mib_s)
    except (TypeError, ValueError):
        return None
    if remaining <= 0 or speed <= 0:
        return None
    return remaining / (speed * MIB)


@dataclass(frozen=True)
class LiveAnalyticsSnapshot:
    current_speed_mib_s: float
    average_speed_mib_s: float
    peak_speed_mib_s: float
    bytes_done: int
    bytes_total: int
    percent: float
    elapsed_seconds: float
    eta_seconds: float | None
    progress_points: tuple[tuple[float, float], ...] = ()


def build_live_analytics(
    *,
    current_speed_mib_s: float,
    average_speed_mib_s: float,
    peak_speed_mib_s: float,
    bytes_done: int,
    bytes_total: int,
    percent: float,
    elapsed_seconds: float,
    progress_points: Iterable[tuple[float, float]] = (),
) -> LiveAnalyticsSnapshot:
    """Create a live snapshot from values already measured by a transfer."""
    done = max(0, int(bytes_done or 0))
    total = max(0, int(bytes_total or 0))
    elapsed = max(0.0, float(elapsed_seconds or 0.0))
    current = max(0.0, min(MAX_SPEED_MIB_S, float(current_speed_mib_s or 0.0)))
    peak = max(0.0, min(MAX_SPEED_MIB_S, float(peak_speed_mib_s or 0.0)))
    average = float(average_speed_mib_s or 0.0)
    if average <= 0 and done > 0 and elapsed > 0:
        average = done / elapsed / MIB
    average = max(0.0, min(MAX_SPEED_MIB_S, average))
    computed_percent = min(100.0, max(0.0, (done / total) * 100.0)) if total > 0 else 0.0
    shown_percent = min(100.0, max(0.0, float(percent))) if percent is not None else computed_percent
    if total > 0:
        remaining = max(0, total - done)
        eta = 0.0 if remaining == 0 else estimate_eta_seconds(remaining, average)
    elif done > 0 and shown_percent >= 100.0:
        eta = 0.0
    else:
        eta = None
    points = tuple(
        (max(0.0, float(item[0])), min(100.0, max(0.0, float(item[1]))))
        for item in progress_points
        if isinstance(item, (tuple, list)) and len(item) == 2
    )
    return LiveAnalyticsSnapshot(
        current_speed_mib_s=current,
        average_speed_mib_s=average,
        peak_speed_mib_s=peak,
        bytes_done=done,
        bytes_total=total,
        percent=shown_percent,
        elapsed_seconds=elapsed,
        eta_seconds=eta,
        progress_points=points,
    )


def _success_rate(completed: int, failed: int) -> float | None:
    total = completed + failed
    if total <= 0:
        return None
    return completed / total


@dataclass(frozen=True)
class ManagerBenchmarkStats:
    """Benchmark-only totals across every saved session for one manager."""

    manager_id: str
    manager_name: str
    sessions: int
    valid_runs: int
    failed_runs: int
    cancelled_runs: int
    average_speed_mib_s: float | None
    peak_speed_mib_s: float | None
    average_time_seconds: float | None
    resume_measured_runs: int
    resume_failed_runs: int
    average_resume_speed_mib_s: float | None

    @property
    def benchmark_success_rate(self) -> float | None:
        return _success_rate(self.valid_runs, self.failed_runs)


@dataclass(frozen=True)
class SessionManagerSnapshot:
    manager_id: str
    manager_name: str
    valid_runs: int
    failed_runs: int
    average_speed_mib_s: float | None
    peak_speed_mib_s: float | None
    average_time_seconds: float | None


@dataclass(frozen=True)
class SessionComparison:
    session_id: str
    started_at: str
    repeats: int
    connections: int
    test_size_bytes: int
    cancelled: bool
    managers: tuple[SessionManagerSnapshot, ...]


@dataclass(frozen=True)
class HistoryGroupStats:
    """Real-download totals from local queue history for one group."""

    key: str
    label: str
    total: int
    completed: int
    failed: int
    cancelled: int
    measured_times: int
    average_time_seconds: float | None
    measured_speeds: int
    average_speed_mib_s: float | None
    peak_speed_mib_s: float | None

    @property
    def success_rate(self) -> float | None:
        return _success_rate(self.completed, self.failed)


@dataclass(frozen=True)
class AnalyticsReport:
    benchmark_sessions: int
    queue_entries: int
    benchmark_managers: tuple[ManagerBenchmarkStats, ...]
    session_comparisons: tuple[SessionComparison, ...]
    real_managers: tuple[HistoryGroupStats, ...]
    real_providers: tuple[HistoryGroupStats, ...]


def _sum_optional_weighted(pairs: list[tuple[float, int]]) -> float | None:
    weighted = [(value, weight) for value, weight in pairs if weight > 0]
    if not weighted:
        return None
    total_weight = sum(weight for _value, weight in weighted)
    if total_weight <= 0:
        return None
    return sum(value * weight for value, weight in weighted) / total_weight


def benchmark_manager_stats(sessions: Sequence[BenchmarkSession]) -> list[ManagerBenchmarkStats]:
    """Aggregate saved benchmark sessions by manager, using valid trials only."""
    grouped: dict[str, dict[str, object]] = {}
    for session in sessions:
        summaries = {summary.manager_id: summary for summary in session_summaries(session)}
        for manager in session.managers:
            summary = summaries.get(manager.manager_id)
            if summary is None:
                continue
            key = manager.manager_id or manager.manager_name
            bucket = grouped.setdefault(
                key,
                {
                    "manager_id": manager.manager_id,
                    "manager_name": manager.manager_name or manager_display_name(manager.manager_id),
                    "sessions": 0,
                    "valid_runs": 0,
                    "failed_runs": 0,
                    "cancelled_runs": 0,
                    "speed_pairs": [],
                    "peak_values": [],
                    "time_pairs": [],
                    "resume_measured_runs": 0,
                    "resume_failed_runs": 0,
                    "resume_speed_pairs": [],
                },
            )
            bucket["sessions"] = int(bucket["sessions"]) + 1
            bucket["valid_runs"] = int(bucket["valid_runs"]) + summary.valid_runs
            bucket["failed_runs"] = int(bucket["failed_runs"]) + summary.failed_runs
            bucket["cancelled_runs"] = int(bucket["cancelled_runs"]) + sum(
                1 for trial in manager.trials if trial.status == "cancelled"
            )
            if summary.valid_runs > 0 and summary.average_speed_mib_s is not None:
                bucket["speed_pairs"].append(  # type: ignore[union-attr]
                    (float(summary.average_speed_mib_s), summary.valid_runs)
                )
            if summary.peak_speed_mib_s is not None and summary.valid_runs > 0:
                bucket["peak_values"].append(float(summary.peak_speed_mib_s))  # type: ignore[union-attr]
            if summary.valid_runs > 0 and summary.average_time_seconds is not None:
                bucket["time_pairs"].append(  # type: ignore[union-attr]
                    (float(summary.average_time_seconds), summary.valid_runs)
                )
            bucket["resume_measured_runs"] = int(bucket["resume_measured_runs"]) + summary.resume_measured_runs
            bucket["resume_failed_runs"] = int(bucket["resume_failed_runs"]) + summary.resume_failed_runs
            if summary.resume_measured_runs > 0 and summary.average_resume_speed_mib_s is not None:
                bucket["resume_speed_pairs"].append(  # type: ignore[union-attr]
                    (float(summary.average_resume_speed_mib_s), summary.resume_measured_runs)
                )
    rows: list[ManagerBenchmarkStats] = []
    for bucket in grouped.values():
        peaks = list(bucket["peak_values"])  # type: ignore[arg-type]
        rows.append(
            ManagerBenchmarkStats(
                manager_id=str(bucket["manager_id"]),
                manager_name=str(bucket["manager_name"]),
                sessions=int(bucket["sessions"]),
                valid_runs=int(bucket["valid_runs"]),
                failed_runs=int(bucket["failed_runs"]),
                cancelled_runs=int(bucket["cancelled_runs"]),
                average_speed_mib_s=_sum_optional_weighted(list(bucket["speed_pairs"])),  # type: ignore[arg-type]
                peak_speed_mib_s=max(peaks) if peaks else None,
                average_time_seconds=_sum_optional_weighted(list(bucket["time_pairs"])),  # type: ignore[arg-type]
                resume_measured_runs=int(bucket["resume_measured_runs"]),
                resume_failed_runs=int(bucket["resume_failed_runs"]),
                average_resume_speed_mib_s=_sum_optional_weighted(
                    list(bucket["resume_speed_pairs"])  # type: ignore[arg-type]
                ),
            )
        )
    rows.sort(key=lambda row: (-(row.average_speed_mib_s or -1.0), row.manager_name.casefold()))
    return rows


def benchmark_session_comparisons(sessions: Sequence[BenchmarkSession]) -> list[SessionComparison]:
    """Return one compact comparison row for each saved benchmark session."""
    rows: list[SessionComparison] = []
    for session in sessions:
        managers: list[SessionManagerSnapshot] = []
        for summary in session_summaries(session):
            managers.append(
                SessionManagerSnapshot(
                    manager_id=summary.manager_id,
                    manager_name=summary.manager_name,
                    valid_runs=summary.valid_runs,
                    failed_runs=summary.failed_runs,
                    average_speed_mib_s=summary.average_speed_mib_s if summary.valid_runs else None,
                    peak_speed_mib_s=summary.peak_speed_mib_s if summary.valid_runs else None,
                    average_time_seconds=summary.average_time_seconds if summary.valid_runs else None,
                )
            )
        rows.append(
            SessionComparison(
                session_id=session.session_id,
                started_at=session.started_at,
                repeats=session.repeats,
                connections=session.connections,
                test_size_bytes=session.test_size_bytes,
                cancelled=session.cancelled,
                managers=tuple(managers),
            )
        )
    return rows


def _aggregate_history_groups(
    entries: Iterable[HistoryEntry],
    *,
    key_for: object,
    label_for: object,
) -> list[HistoryGroupStats]:
    grouped: dict[str, list[HistoryEntry]] = {}
    labels: dict[str, str] = {}
    for entry in entries:
        key = str(key_for(entry))  # type: ignore[operator]
        grouped.setdefault(key, []).append(entry)
        if key not in labels:
            labels[key] = str(label_for(entry))  # type: ignore[operator]
    rows: list[HistoryGroupStats] = []
    for key, bucket in grouped.items():
        completed = [entry for entry in bucket if entry.status == "Completed"]
        failed = sum(1 for entry in bucket if entry.status == "Failed")
        cancelled = sum(1 for entry in bucket if entry.status == "Cancelled")
        durations = [
            float(entry.duration_seconds)
            for entry in completed
            if entry.duration_seconds is not None and entry.duration_seconds > 0
        ]
        speed_samples: list[tuple[float, float]] = []
        for entry in completed:
            if entry.average_speed_mib_s is None or entry.average_speed_mib_s <= 0:
                continue
            duration = float(entry.duration_seconds or 0.0)
            speed_samples.append(
                (float(entry.average_speed_mib_s), duration if duration > 0 else 1.0)
            )
        peaks = [
            float(entry.peak_speed_mib_s)
            for entry in completed
            if entry.peak_speed_mib_s is not None and entry.peak_speed_mib_s > 0
        ]
        rows.append(
            HistoryGroupStats(
                key=key,
                label=labels[key],
                total=len(bucket),
                completed=len(completed),
                failed=failed,
                cancelled=cancelled,
                measured_times=len(durations),
                average_time_seconds=statistics.fmean(durations) if durations else None,
                measured_speeds=len(speed_samples),
                average_speed_mib_s=(
                    sum(speed * weight for speed, weight in speed_samples)
                    / sum(weight for _speed, weight in speed_samples)
                    if speed_samples
                    else None
                ),
                peak_speed_mib_s=max(peaks) if peaks else None,
            )
        )
    rows.sort(key=lambda row: (-row.total, row.label.casefold()))
    return rows


def real_manager_stats(entries: Iterable[HistoryEntry]) -> list[HistoryGroupStats]:
    """Group real queue history by download manager."""
    def key(entry: HistoryEntry) -> str:
        return (entry.manager_id or "unknown").strip().lower()

    def label(entry: HistoryEntry) -> str:
        if not entry.manager_id:
            return "No manager"
        try:
            return manager_display_name(entry.manager_id)
        except Exception:
            return entry.manager_id

    return _aggregate_history_groups(entries, key_for=key, label_for=label)


def real_provider_stats(entries: Iterable[HistoryEntry]) -> list[HistoryGroupStats]:
    """Group real queue history by hosting provider."""
    def key(entry: HistoryEntry) -> str:
        name = (entry.provider or entry.host or "unknown").strip()
        return name.casefold() or "unknown"

    def label(entry: HistoryEntry) -> str:
        return (entry.provider or entry.host or "Unknown provider").strip() or "Unknown provider"

    return _aggregate_history_groups(entries, key_for=key, label_for=label)


def build_analytics_report(
    sessions: Sequence[BenchmarkSession],
    history: Iterable[HistoryEntry],
) -> AnalyticsReport:
    entries = list(history)
    return AnalyticsReport(
        benchmark_sessions=len(sessions),
        queue_entries=len(entries),
        benchmark_managers=tuple(benchmark_manager_stats(sessions)),
        session_comparisons=tuple(benchmark_session_comparisons(sessions)),
        real_managers=tuple(real_manager_stats(entries)),
        real_providers=tuple(real_provider_stats(entries)),
    )
