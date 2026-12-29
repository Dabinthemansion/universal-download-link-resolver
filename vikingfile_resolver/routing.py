"""Automatic download-manager routing based only on recorded evidence.

The router never probes a provider and never invents a capability. It ranks
managers that are ready for URL handoff with these inputs:

* current workload (unfinished queue items assigned to the manager),
* manager capabilities (resume support, tracked completion, live verification),
* saved benchmark sessions (used only with at least two valid runs),
* local queue history for the same provider or host,
* the user's routing preference.

Manual manager selection is handled by the caller and is always an override.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence
from urllib.parse import urlsplit

from .analytics import benchmark_manager_stats
from .benchmark import BenchmarkSession
from .download_managers import ManagerInfo, manager_ids
from .queue_models import (
    AUTO_MANAGER,
    ROUTING_PREFERENCES,
    UNTRACKED_MANAGERS,
    HistoryEntry,
    QueueItem,
)

MIN_BENCHMARK_RUNS = 2
MIN_PROVIDER_RESULTS = 2
MIN_REAL_SPEED_RUNS = 2
UNFINISHED_STATUSES = {"Waiting", "Resolving", "Downloading", "Paused"}
GENERIC_PROVIDER_LABELS = {
    "",
    "other site",
    "other sites",
    "direct link",
    "direct links",
    "generic",
    "unknown",
}
SAFETY_REASONS = {
    "completion must be confirmed manually",
    "untested in this release",
}


@dataclass(frozen=True)
class RoutingCandidate:
    """One ready manager and the facts used to score it."""

    manager_id: str
    manager_name: str
    workload: int
    resume_supported: bool
    untracked: bool
    live_verified: bool
    benchmark_runs: int
    benchmark_average_speed_mib_s: float | None
    provider_completed: int
    provider_failed: int
    provider_average_speed_mib_s: float | None
    provider_speed_runs: int
    speed_mib_s: float | None
    speed_source: str
    score: float
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class RoutingRecommendation:
    """Ranked automatic recommendation for one provider or host."""

    manager_id: str | None
    manager_name: str
    reason: str
    preference: str
    provider_label: str
    candidates: tuple[RoutingCandidate, ...]
    unavailable: tuple[str, ...]
    speed_source: str
    speed_comparison_ready: bool

    @property
    def candidate_map(self) -> dict[str, RoutingCandidate]:
        return {candidate.manager_id: candidate for candidate in self.candidates}


def _safe_speed(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _normalize_key(value: str) -> str:
    return str(value or "").strip().casefold()


def _normalize_host(value: str) -> str:
    text = _normalize_key(value)
    if not text:
        return ""
    if "://" in text:
        try:
            text = urlsplit(text).netloc.casefold() or text
        except ValueError:
            pass
    if text.startswith("["):
        host, separator, port = text.rpartition(":")
        if separator and port.isdigit():
            text = host
    elif text.count(":") == 1:
        host, separator, port = text.rpartition(":")
        if separator and port.isdigit():
            text = host
    if text.startswith("www."):
        text = text[4:]
    return text


def _is_generic_provider(value: str) -> bool:
    key = _normalize_key(value)
    return key in GENERIC_PROVIDER_LABELS


def _entry_matches(entry: HistoryEntry, provider_key: str, host_key: str) -> bool:
    if host_key and _normalize_host(entry.host) == host_key:
        return True
    if not provider_key or provider_key in GENERIC_PROVIDER_LABELS:
        return False
    return _normalize_key(entry.provider) == provider_key


def _weighted_average(speeds: Sequence[tuple[float, float]]) -> float | None:
    pairs = [(speed, weight) for speed, weight in speeds if speed > 0 and weight > 0]
    if not pairs:
        return None
    total_weight = sum(weight for _speed, weight in pairs)
    if total_weight <= 0:
        return None
    return sum(speed * weight for speed, weight in pairs) / total_weight


def _untracked(manager_id: str, info: object) -> bool:
    if manager_id in UNTRACKED_MANAGERS:
        return True
    if manager_id == "jdownloader":
        executable = getattr(info, "executable", None)
        if executable is None:
            return True
        try:
            from .download_managers.jdownloader import folderwatch_dir

            return not folderwatch_dir(executable).is_dir()
        except (OSError, ValueError):
            return True
    return False


def _provider_history(
    history: Sequence[HistoryEntry],
    manager_id: str,
    provider_key: str,
    host_key: str,
) -> tuple[int, int, float | None, int]:
    completed = 0
    failed = 0
    speeds: list[tuple[float, float]] = []
    for entry in history:
        if str(entry.manager_id or "").strip().lower() != manager_id:
            continue
        if not _entry_matches(entry, provider_key, host_key):
            continue
        if entry.status == "Completed":
            completed += 1
            speed = _safe_speed(entry.average_speed_mib_s)
            if speed is not None:
                duration = _safe_speed(entry.duration_seconds)
                speeds.append((speed, duration if duration is not None else 1.0))
        elif entry.status == "Failed":
            failed += 1
    average = _weighted_average(speeds)
    return completed, failed, average, len(speeds)


def _reason_text(
    *,
    workload: int,
    resume_supported: bool,
    untracked: bool,
    live_verified: bool,
    benchmark_runs: int,
    provider_completed: int,
    provider_failed: int,
    provider_average: float | None,
    provider_speed_runs: int,
    speed_mib_s: float | None,
    speed_source: str,
    provider_label: str,
) -> tuple[str, ...]:
    reasons: list[str] = []
    reasons.append("idle" if workload == 0 else f"{workload} active/queued item(s)")
    reasons.append("resume supported" if resume_supported else "no resume support")
    if speed_source == "benchmark" and speed_mib_s is not None:
        reasons.append(
            f"{speed_mib_s:.2f} MiB/s benchmark average ({benchmark_runs} valid runs)"
        )
    elif speed_source == "history" and speed_mib_s is not None:
        reasons.append(
            f"{speed_mib_s:.2f} MiB/s recorded average for {provider_label} "
            f"({provider_speed_runs} runs)"
        )
    elif benchmark_runs >= MIN_BENCHMARK_RUNS:
        reasons.append(f"{benchmark_runs} valid benchmark runs (speed not compared yet)")
    elif benchmark_runs == 1:
        reasons.append("1 valid benchmark run (cannot compare speed)")
    if provider_completed + provider_failed > 0:
        reasons.append(
            f"{provider_label}: {provider_completed} completed, {provider_failed} failed"
        )
    if provider_average is not None and speed_source != "history":
        reasons.append(
            f"{provider_average:.2f} MiB/s recorded average for {provider_label} "
            f"({provider_speed_runs} runs)"
        )
    if untracked:
        reasons.append("completion must be confirmed manually")
    if not live_verified:
        reasons.append("untested in this release")
    return tuple(reasons)


def _manager_order() -> dict[str, int]:
    return {manager_id: index for index, manager_id in enumerate(manager_ids())}


def recommend_manager(
    *,
    provider: str = "",
    host: str = "",
    manager_infos: Sequence[ManagerInfo],
    queue_items: Sequence[QueueItem] = (),
    history: Sequence[HistoryEntry] = (),
    sessions: Sequence[BenchmarkSession] = (),
    preference: str = "balanced",
) -> RoutingRecommendation:
    """Recommend the most suitable ready manager for one link.

    The function uses only the data passed in. When no manager is ready it
    returns ``manager_id=None``; the caller decides the fallback. A speed
    factor is applied only when a manager has at least two valid benchmark
    runs (or two recorded real-download speed samples for this provider).
    """
    pref = preference if preference in ROUTING_PREFERENCES else "balanced"
    provider_key = _normalize_key(provider)
    host_key = _normalize_host(host)
    raw_provider = (provider or "").strip()
    raw_host = (host or "").strip()
    if _is_generic_provider(raw_provider):
        provider_label = raw_host or "this provider"
    else:
        provider_label = raw_provider or raw_host or "this provider"

    infos = list(manager_infos)
    ready_infos: dict[str, ManagerInfo] = {}
    unavailable: list[str] = []
    for info in infos:
        manager_id = str(getattr(info, "id", "") or "").strip().lower()
        ready = bool(
            getattr(info, "ready", False)
            and getattr(info, "executable", None) is not None
            and getattr(getattr(info, "capabilities", None), "handoff", False)
        )
        if ready:
            ready_infos[manager_id] = info
        else:
            name = str(getattr(info, "name", "") or manager_id)
            message = str(getattr(info, "message", "") or "not ready")
            unavailable.append(f"{name}: {message}")

    if not ready_infos:
        return RoutingRecommendation(
            manager_id=None,
            manager_name="No ready download manager",
            reason=(
                "No ready download manager was found. Set a program path or install a manager."
            ),
            preference=pref,
            provider_label=provider_label,
            candidates=(),
            unavailable=tuple(unavailable),
            speed_source="",
            speed_comparison_ready=False,
        )

    try:
        benchmark_stats = {
            stat.manager_id: stat for stat in benchmark_manager_stats(sessions)
        }
    except Exception:
        benchmark_stats = {}

    workloads = {manager_id: 0 for manager_id in ready_infos}
    for item in queue_items:
        manager_id = str(getattr(item, "manager_id", "") or "").strip().lower()
        if manager_id in workloads and getattr(item, "status", "") in UNFINISHED_STATUSES:
            workloads[manager_id] += 1

    raw: dict[str, dict[str, object]] = {}
    for manager_id, info in ready_infos.items():
        stat = benchmark_stats.get(manager_id)
        valid_runs = int(getattr(stat, "valid_runs", 0) or 0)
        benchmark_avg = _safe_speed(getattr(stat, "average_speed_mib_s", None))
        completed, failed, provider_avg, provider_speed_runs = _provider_history(
            history, manager_id, provider_key, host_key
        )
        raw[manager_id] = {
            "info": info,
            "valid_runs": valid_runs,
            "benchmark_avg": benchmark_avg if valid_runs >= MIN_BENCHMARK_RUNS else None,
            "provider_completed": completed,
            "provider_failed": failed,
            "provider_avg": provider_avg,
            "provider_speed_runs": provider_speed_runs,
            "workload": workloads[manager_id],
        }

    benchmark_speeds = {
        manager_id: float(data["benchmark_avg"])
        for manager_id, data in raw.items()
        if data["benchmark_avg"] is not None
    }
    real_speeds = {
        manager_id: float(data["provider_avg"])
        for manager_id, data in raw.items()
        if data["provider_avg"] is not None
        and int(data["provider_speed_runs"]) >= MIN_REAL_SPEED_RUNS
    }
    if len(benchmark_speeds) >= 2:
        speed_source = "benchmark"
        speed_values = benchmark_speeds
    elif len(real_speeds) >= 2:
        speed_source = "history"
        speed_values = real_speeds
    else:
        speed_source = ""
        speed_values = {}
    max_speed = max(speed_values.values()) if speed_values else 0.0
    speed_comparison_ready = bool(speed_values)

    candidates: list[RoutingCandidate] = []
    for manager_id, data in raw.items():
        info = data["info"]
        capabilities = getattr(info, "capabilities")
        workload = int(data["workload"])
        resume_supported = bool(capabilities.resume)
        untracked = _untracked(manager_id, info)
        live_verified = bool(capabilities.live_verified)
        valid_runs = int(data["valid_runs"])
        benchmark_avg = float(data["benchmark_avg"]) if data["benchmark_avg"] is not None else None
        provider_completed = int(data["provider_completed"])
        provider_failed = int(data["provider_failed"])
        provider_avg = float(data["provider_avg"]) if data["provider_avg"] is not None else None
        provider_speed_runs = int(data["provider_speed_runs"])

        speed_value = speed_values.get(manager_id)
        score = 0.0
        score -= min(workload, 8) * 1.20
        if not live_verified:
            score -= 0.75
        if untracked:
            score -= 1.25

        if pref == "resume":
            score += 2.0 if resume_supported else -0.25
            speed_weight = 1.5
        elif pref == "speed":
            score += 0.15 if resume_supported else 0.0
            speed_weight = 4.0
        else:
            score += 0.5 if resume_supported else 0.0
            speed_weight = 2.5

        provider_total = provider_completed + provider_failed
        if provider_total >= MIN_PROVIDER_RESULTS:
            success_rate = provider_completed / provider_total
            score += 2.5 * (success_rate - 0.5)

        if speed_value is not None and max_speed > 0:
            score += (speed_value / max_speed) * speed_weight

        reasons = _reason_text(
            workload=workload,
            resume_supported=resume_supported,
            untracked=untracked,
            live_verified=live_verified,
            benchmark_runs=valid_runs,
            provider_completed=provider_completed,
            provider_failed=provider_failed,
            provider_average=provider_avg if provider_speed_runs >= MIN_REAL_SPEED_RUNS else None,
            provider_speed_runs=provider_speed_runs,
            speed_mib_s=speed_value,
            speed_source=speed_source,
            provider_label=provider_label,
        )
        candidates.append(
            RoutingCandidate(
                manager_id=manager_id,
                manager_name=str(getattr(info, "name", manager_id) or manager_id),
                workload=workload,
                resume_supported=resume_supported,
                untracked=untracked,
                live_verified=live_verified,
                benchmark_runs=valid_runs,
                benchmark_average_speed_mib_s=benchmark_avg,
                provider_completed=provider_completed,
                provider_failed=provider_failed,
                provider_average_speed_mib_s=provider_avg,
                provider_speed_runs=provider_speed_runs,
                speed_mib_s=speed_value,
                speed_source=speed_source if speed_value is not None else "",
                score=round(score, 6),
                reasons=reasons,
            )
        )

    order = _manager_order()
    candidates.sort(
        key=lambda candidate: (
            -candidate.score,
            0 if candidate.live_verified else 1,
            0 if not candidate.untracked else 1,
            order.get(candidate.manager_id, 99),
            candidate.manager_id,
        )
    )
    top = candidates[0]
    reason_parts: list[str] = []
    for part in top.reasons:
        if part in SAFETY_REASONS:
            continue
        if len(reason_parts) < 4:
            reason_parts.append(part)
    if not speed_comparison_ready:
        reason_parts.append("speed not compared across managers yet")
    if top.untracked:
        reason_parts.append("completion must be confirmed manually")
    if not top.live_verified:
        reason_parts.append("untested in this release")
    reason = "; ".join(reason_parts)
    return RoutingRecommendation(
        manager_id=top.manager_id,
        manager_name=top.manager_name,
        reason=reason,
        preference=pref,
        provider_label=provider_label,
        candidates=tuple(candidates),
        unavailable=tuple(unavailable),
        speed_source=speed_source,
        speed_comparison_ready=speed_comparison_ready,
    )


__all__ = [
    "AUTO_MANAGER",
    "MIN_BENCHMARK_RUNS",
    "MIN_PROVIDER_RESULTS",
    "MIN_REAL_SPEED_RUNS",
    "RoutingCandidate",
    "RoutingRecommendation",
    "recommend_manager",
]
