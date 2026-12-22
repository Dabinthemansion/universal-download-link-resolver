"""Measured download-manager benchmarking engine.

All managers download the same generated test file from one local loopback
server, sequentially. A trial result is recorded as completed only when the
downloaded file has the expected size and SHA-256. Failed, interrupted and
skipped trials are kept as real results; nothing is estimated or invented.
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import os
import shutil
import statistics
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from . import __app_name__
from .benchmark_server import (
    MAX_TEST_SIZE_BYTES,
    MAX_THROTTLE_BPS,
    BenchmarkServer,
    ServerBaseline,
    TrialServerStats,
    generate_test_file,
)
from .download_managers import (
    BenchmarkDriver,
    DownloadTask,
    ManagerError,
    ManagerInfo,
    get_manager,
    get_manager_info,
    sanitize_headers,
)

log = logging.getLogger(__name__)

MIB = 1024 * 1024
DEFAULT_SIZE_BYTES = 16 * MIB
DEFAULT_THROTTLE_BPS = 8 * MIB
DEFAULT_CONNECTIONS = 4
DEFAULT_REPEATS = 2
SIZE_OPTIONS = (1 * MIB, 4 * MIB, 8 * MIB, 16 * MIB, 32 * MIB, 64 * MIB)
THROTTLE_OPTIONS = (0, 2 * MIB, 4 * MIB, 8 * MIB, 16 * MIB, 32 * MIB)
CONNECTION_OPTIONS = (1, 2, 4, 8, 16)
REPEAT_OPTIONS = (2, 3, 5)
TEST_FILENAME = "ulr-benchmark-test.bin"
HISTORY_LIMIT = 30

POLL_INTERVAL = 0.03
COOLDOWN_SECONDS = 0.2


class BenchmarkError(Exception):
    """A user-facing benchmark setup problem."""

    def __init__(self, message: str, *, hint: str | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint


def benchmark_data_dir() -> Path:
    """Return the folder for benchmark history, settings and kept files."""
    override = os.environ.get("VIKINGFILE_RESOLVER_BENCHMARK_DIR")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / __app_name__ / "benchmark"
    return Path.home() / ".vikingfile-download-resolver" / "benchmark"


def format_mib_s(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f} MiB/s"


def format_seconds(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f} s"


def format_size_bytes(size: int) -> str:
    if size >= MIB and size % MIB == 0:
        return f"{size // MIB} MiB"
    if size >= 1024 and size % 1024 == 0:
        return f"{size // 1024} KiB"
    return f"{size} B"


def format_exact_size(size: int) -> str:
    return f"{format_size_bytes(size)} ({size:,} bytes)"


def format_throttle(throttle_bps: int) -> str:
    if throttle_bps <= 0:
        return "Unlimited"
    return f"{throttle_bps / MIB:g} MiB/s"


@dataclass
class BenchmarkConfig:
    manager_ids: tuple[str, ...] = ()
    size_bytes: int = DEFAULT_SIZE_BYTES
    throttle_bps: int = DEFAULT_THROTTLE_BPS
    connections: int = DEFAULT_CONNECTIONS
    repeats: int = DEFAULT_REPEATS
    delete_files: bool = True
    manual_paths: dict[str, str] = field(default_factory=dict)
    headers: tuple[tuple[str, str], ...] = ()
    trial_timeout_seconds: float | None = None


@dataclass(frozen=True)
class SpeedSample:
    elapsed_seconds: float
    bytes_done: int
    speed_mib_s: float


@dataclass(frozen=True)
class FullTrialResult:
    repeat: int
    status: str  # completed, failed, cancelled
    elapsed_seconds: float = 0.0
    downloaded_bytes: int = 0
    average_speed_mib_s: float = 0.0
    peak_speed_mib_s: float = 0.0
    configured_connections: int = 0
    observed_connections: int = 0
    server_requests: int = 0
    server_range_requests: int = 0
    server_rejected_connections: int = 0
    server_throttle_events: int = 0
    server_throttle_seconds: float = 0.0
    verified: bool = False
    interrupted: bool = False
    error: str = ""
    notes: tuple[str, ...] = ()
    samples: tuple[SpeedSample, ...] = ()


@dataclass(frozen=True)
class ResumeTrialResult:
    repeat: int
    status: str  # measured, failed, skipped, cancelled
    resumed_from_bytes: int = 0  # partial file size left at the pause
    initial_server_bytes: int = 0  # bytes the server delivered before the pause
    resumed_bytes: int = 0  # bytes the server delivered during the resumed phase
    initial_elapsed_seconds: float = 0.0
    elapsed_seconds: float = 0.0
    average_speed_mib_s: float = 0.0
    peak_speed_mib_s: float = 0.0
    observed_connections: int = 0
    server_requests: int = 0
    server_range_requests: int = 0
    server_rejected_connections: int = 0
    server_throttle_events: int = 0
    server_throttle_seconds: float = 0.0
    verified: bool = False
    interrupted: bool = False
    error: str = ""
    notes: tuple[str, ...] = ()
    samples: tuple[SpeedSample, ...] = ()


@dataclass
class ManagerBenchmarkResult:
    manager_id: str
    manager_name: str
    installed: bool = False
    available: bool = False
    benchmark_supported: bool = False
    resume_supported: bool = False
    skip_reason: str = ""
    notes: tuple[str, ...] = ()
    trials: list[FullTrialResult] = field(default_factory=list)
    resume_trials: list[ResumeTrialResult] = field(default_factory=list)


@dataclass
class BenchmarkSession:
    session_id: str
    started_at: str
    finished_at: str = ""
    test_filename: str = TEST_FILENAME
    test_size_bytes: int = 0
    test_sha256: str = ""
    throttle_bytes_per_sec: int = 0
    connections: int = 0
    repeats: int = 0
    delete_files: bool = True
    managers: list[ManagerBenchmarkResult] = field(default_factory=list)
    fastest_ids: tuple[str, ...] = ()
    fastest_note: str = ""
    cancelled: bool = False
    history_saved: bool = False
    files_dir: str | None = None
    files_kept: bool = False
    files_deleted: bool = False
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ManagerSummary:
    manager_id: str
    manager_name: str
    repeats: int
    valid_runs: int
    failed_runs: int
    interrupted_runs: int
    average_speed_mib_s: float | None
    peak_speed_mib_s: float | None
    average_time_seconds: float | None
    observed_connections: int
    configured_connections: int
    result_text: str
    resume_text: str
    resume_measured_runs: int
    resume_failed_runs: int
    average_resume_speed_mib_s: float | None
    average_resume_time_seconds: float | None
    fastest: bool


@dataclass(frozen=True)
class ProgressEvent:
    kind: str
    message: str = ""
    manager_id: str = ""
    manager_name: str = ""
    repeat: int = 0
    repeats: int = 0
    phase: str = ""
    bytes_done: int = 0
    bytes_total: int = 0
    percent: float = 0.0
    elapsed_seconds: float = 0.0
    speed_mib_s: float = 0.0
    average_mib_s: float = 0.0
    peak_mib_s: float = 0.0
    trial_status: str = ""
    summary: ManagerSummary | None = None
    session: BenchmarkSession | None = None


def validate_config(config: BenchmarkConfig) -> BenchmarkConfig:
    ids: list[str] = []
    for raw in config.manager_ids:
        manager_id = str(raw or "").strip().lower()
        if not manager_id or manager_id in ids:
            continue
        try:
            get_manager(manager_id)
        except ManagerError as exc:
            raise BenchmarkError(exc.message, hint=exc.hint) from exc
        ids.append(manager_id)
    if not ids:
        raise BenchmarkError(
            "Select at least one installed download manager to benchmark.",
            hint="Tick one or more managers in the Download managers card.",
        )
    if isinstance(config.size_bytes, bool) or not isinstance(config.size_bytes, int):
        raise BenchmarkError("The test-file size is not valid.")
    if not 1024 <= config.size_bytes <= MAX_TEST_SIZE_BYTES:
        raise BenchmarkError(
            "The test-file size must be between 1 KiB and 256 MiB."
        )
    if (
        isinstance(config.throttle_bps, bool)
        or not isinstance(config.throttle_bps, int)
        or not 0 <= config.throttle_bps <= MAX_THROTTLE_BPS
    ):
        raise BenchmarkError("The server throttle value is not valid.")
    if (
        isinstance(config.connections, bool)
        or not isinstance(config.connections, int)
        or not 1 <= config.connections <= 16
    ):
        raise BenchmarkError("Connection count must be between 1 and 16.")
    if (
        isinstance(config.repeats, bool)
        or not isinstance(config.repeats, int)
        or not 1 <= config.repeats <= 10
    ):
        raise BenchmarkError("Repeat count must be between 1 and 10.")
    try:
        headers = sanitize_headers(config.headers)
    except ManagerError as exc:
        raise BenchmarkError(exc.message, hint=exc.hint) from exc
    if config.trial_timeout_seconds is not None and config.trial_timeout_seconds <= 0:
        raise BenchmarkError("The trial timeout must be positive.")
    paths: dict[str, str] = {}
    for key, value in (config.manual_paths or {}).items():
        if str(key) in ids and value and str(value).strip():
            paths[str(key)] = str(value)
    return BenchmarkConfig(
        manager_ids=tuple(ids),
        size_bytes=config.size_bytes,
        throttle_bps=config.throttle_bps,
        connections=config.connections,
        repeats=config.repeats,
        delete_files=bool(config.delete_files),
        manual_paths=paths,
        headers=headers,
        trial_timeout_seconds=config.trial_timeout_seconds,
    )


def _trial_timeout(config: BenchmarkConfig) -> float:
    if config.trial_timeout_seconds:
        return float(config.trial_timeout_seconds)
    if config.throttle_bps > 0:
        expected = config.size_bytes / config.throttle_bps
    else:
        expected = config.size_bytes / (64 * MIB)
    return min(900.0, max(30.0, expected * 4.0 + 20.0))


def summarize_manager(
    manager: ManagerBenchmarkResult,
    *,
    repeats: int,
    fastest_ids: Sequence[str] = (),
) -> ManagerSummary:
    """Calculate honest summary numbers from the stored trials."""
    valid = [
        trial
        for trial in manager.trials
        if trial.status == "completed" and trial.verified
    ]
    failed = [trial for trial in manager.trials if trial.status == "failed"]
    cancelled = [trial for trial in manager.trials if trial.status == "cancelled"]
    interrupted = [trial for trial in manager.trials if trial.interrupted]
    valid_count = len(valid)
    failed_count = len(failed)
    interrupted_count = len(interrupted)
    avg_speed = (
        statistics.fmean(trial.average_speed_mib_s for trial in valid)
        if valid
        else None
    )
    peak_speed = max((trial.peak_speed_mib_s for trial in valid), default=None)
    avg_time = (
        statistics.fmean(trial.elapsed_seconds for trial in valid) if valid else None
    )
    observed = max(
        (trial.observed_connections for trial in manager.trials), default=0
    )

    measured_resume = [
        trial for trial in manager.resume_trials if trial.status == "measured"
    ]
    failed_resume = [
        trial for trial in manager.resume_trials if trial.status == "failed"
    ]
    resume_avg_speed = (
        statistics.fmean(trial.average_speed_mib_s for trial in measured_resume)
        if measured_resume
        else None
    )
    resume_avg_time = (
        statistics.fmean(trial.elapsed_seconds for trial in measured_resume)
        if measured_resume
        else None
    )

    has_trials = bool(manager.trials)
    if not has_trials:
        if manager.skip_reason:
            if manager.skip_reason == "Cancelled":
                result_text = "Cancelled"
            elif not manager.installed:
                result_text = "Not found"
            elif not manager.available:
                result_text = "Setup needed"
            elif not manager.benchmark_supported:
                result_text = "Handoff only"
            else:
                result_text = "Needs setup"
        else:
            result_text = "Not run"
    else:
        if valid_count == 0 and cancelled:
            result_text = f"Cancelled (0/{repeats})"
        elif valid_count == 0:
            result_text = f"Failed (0/{repeats})"
        elif valid_count >= repeats:
            result_text = f"Completed ({valid_count}/{repeats})"
        else:
            result_text = f"Partial ({valid_count}/{repeats})"
        if valid_count > 0 and failed_resume:
            result_text += " · resume failed"

    if not manager.resume_supported:
        resume_text = "Not measured (not supported by this integration)"
    elif measured_resume:
        resume_text = (
            f"{len(measured_resume)}/{len(manager.resume_trials)} measured"
            + (f" · {resume_avg_speed:.2f} MiB/s avg" if resume_avg_speed is not None else "")
        )
        if failed_resume:
            resume_text += f" · {len(failed_resume)} failed"
    elif failed_resume:
        resume_text = f"{len(failed_resume)} failed"
    else:
        resume_text = "Not measured"

    return ManagerSummary(
        manager_id=manager.manager_id,
        manager_name=manager.manager_name,
        repeats=repeats,
        valid_runs=valid_count,
        failed_runs=failed_count,
        interrupted_runs=interrupted_count,
        average_speed_mib_s=avg_speed,
        peak_speed_mib_s=peak_speed,
        average_time_seconds=avg_time,
        observed_connections=observed,
        configured_connections=0,
        result_text=result_text,
        resume_text=resume_text,
        resume_measured_runs=len(measured_resume),
        resume_failed_runs=len(failed_resume),
        average_resume_speed_mib_s=resume_avg_speed,
        average_resume_time_seconds=resume_avg_time,
        fastest=manager.manager_id in fastest_ids,
    )


def compute_fastest(
    managers: Sequence[ManagerBenchmarkResult], *, repeats: int
) -> tuple[tuple[str, ...], str]:
    """Name the fastest manager(s) only from repeated, completed tests."""
    if repeats < 2:
        return (), "Run at least 2 repeats to identify a fastest manager."
    eligible = []
    for manager in managers:
        summary = summarize_manager(manager, repeats=repeats)
        if summary.valid_runs >= 2 and summary.average_speed_mib_s is not None:
            eligible.append(summary)
    if len(eligible) < 2:
        return (
            (),
            "At least two managers with two completed runs each are needed to identify the fastest manager.",
        )
    best = max(item.average_speed_mib_s or 0.0 for item in eligible)
    winners = tuple(
        item.manager_id
        for item in eligible
        if abs((item.average_speed_mib_s or 0.0) - best) <= 0.005
    )
    names = [item.manager_name for item in eligible if item.manager_id in winners]
    if len(winners) == 1:
        note = f"Fastest manager: {names[0]} (from repeated completed runs)."
    else:
        note = "Fastest managers (statistical tie): " + ", ".join(names) + "."
    return winners, note


def session_summaries(session: BenchmarkSession) -> list[ManagerSummary]:
    fastest = set(session.fastest_ids)
    summaries = []
    for manager in session.managers:
        summary = summarize_manager(
            manager, repeats=session.repeats, fastest_ids=tuple(fastest)
        )
        summaries.append(replace(summary, configured_connections=session.connections))
    return summaries


def _file_matches(path: Path, size: int, sha256: str) -> bool:
    try:
        if not path.is_file() or path.stat().st_size != size:
            return False
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while True:
                chunk = handle.read(MIB)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest() == sha256
    except OSError:
        return False


def _error_text(exc: ManagerError) -> str:
    if exc.hint:
        return f"{exc.message} {exc.hint}".strip()
    return exc.message


@dataclass
class _MonitorOutcome:
    status: str
    verified: bool = False
    interrupted: bool = False
    error: str = ""
    elapsed_seconds: float = 0.0
    downloaded_bytes: int = 0
    average_speed_mib_s: float = 0.0
    peak_speed_mib_s: float = 0.0
    samples: list[SpeedSample] = field(default_factory=list)


class _BenchmarkRun:
    """One session's in-progress state, isolated from other runs."""

    def __init__(
        self,
        *,
        config: BenchmarkConfig,
        session: BenchmarkSession,
        session_temp: Path,
        downloads_dir: Path,
        server: BenchmarkServer,
        timeout: float,
        callback: Callable[[ProgressEvent], None] | None,
        cancel_event: threading.Event,
        env: Mapping[str, str] | None,
        use_registry: bool,
    ):
        self.config = config
        self.session = session
        self.session_temp = session_temp
        self.downloads_dir = downloads_dir
        self.server = server
        self.timeout = timeout
        self.callback = callback
        self.cancel_event = cancel_event
        self.env = env
        self.use_registry = use_registry
        self.notes: list[str] = []
        self.cancelled = False

    # -------------------------------------------------------------- events
    def emit(self, event: ProgressEvent) -> None:
        if self.callback is None:
            return
        try:
            self.callback(event)
        except Exception:
            log.debug("Benchmark progress callback failed", exc_info=True)

    def emit_progress(
        self, *, base: dict[str, object], elapsed: float, bytes_done: int, total: int, speed: float, average: float, peak: float
    ) -> None:
        percent = min(99.0, (bytes_done / total) * 100.0) if total else 0.0
        self.emit(
            ProgressEvent(
                kind="progress",
                bytes_done=bytes_done,
                bytes_total=total,
                percent=percent,
                elapsed_seconds=elapsed,
                speed_mib_s=speed,
                average_mib_s=average,
                peak_mib_s=peak,
                **base,
            )
        )

    def _sleep(self, seconds: float) -> None:
        if self.cancel_event is not None:
            self.cancel_event.wait(seconds)
        else:
            time.sleep(seconds)

    # ------------------------------------------------------------ manager
    def run_manager(self, manager_id: str, *, skip_as_cancelled: bool = False) -> ManagerBenchmarkResult:
        adapter = get_manager(manager_id)
        result = ManagerBenchmarkResult(
            manager_id=manager_id,
            manager_name=adapter.name,
            benchmark_supported=adapter.capabilities.benchmark,
            resume_supported=adapter.capabilities.resume,
        )
        if skip_as_cancelled:
            result.skip_reason = "Cancelled"
            return result
        try:
            info: ManagerInfo = get_manager_info(
                manager_id,
                manual_path=self.config.manual_paths.get(manager_id),
                env=self.env,
                use_registry=self.use_registry,
            )
        except ManagerError as exc:
            result.skip_reason = _error_text(exc)
            return result
        result.manager_name = info.name
        result.installed = info.installed
        result.available = info.ready
        result.benchmark_supported = info.capabilities.benchmark
        result.resume_supported = info.capabilities.resume
        if not info.ready:
            result.skip_reason = info.message
            if info.note and info.note != info.message:
                result.notes = (info.note,)
            return result
        if not info.capabilities.benchmark:
            result.skip_reason = (
                adapter.capabilities.note
                or f"{adapter.name} has no supported command-line benchmark interface."
            )
            return result
        if info.executable is None:
            result.skip_reason = info.message
            return result
        executable = info.executable
        try:
            adapter.preflight_benchmark(executable, env=self.env)
        except ManagerError as exc:
            result.skip_reason = _error_text(exc)
            return result
        except Exception as exc:
            log.exception("Unexpected preflight error for %s", manager_id)
            result.skip_reason = f"{adapter.name} could not be prepared for benchmarking ({type(exc).__name__})."
            return result

        self.emit(
            ProgressEvent(
                kind="manager_started",
                manager_id=manager_id,
                manager_name=adapter.name,
                repeats=self.config.repeats,
                message=f"Benchmarking {adapter.name}...",
            )
        )
        repeats = self.config.repeats
        for repeat in range(1, repeats + 1):
            if self.cancel_event.is_set():
                self.cancelled = True
                break
            trial_dir = self.downloads_dir / f"{manager_id}_repeat{repeat}_full"
            full = self.run_full_trial(
                adapter=adapter,
                executable=executable,
                manager_id=manager_id,
                manager_name=adapter.name,
                repeat=repeat,
                trial_dir=trial_dir,
            )
            result.trials.append(full)
            if full.status == "cancelled" or self.cancel_event.is_set():
                self.cancelled = True
                break
            if result.resume_supported:
                if full.status == "completed":
                    resume_dir = self.downloads_dir / f"{manager_id}_repeat{repeat}_resume"
                    resume_trial = self.run_resume_trial(
                        adapter=adapter,
                        executable=executable,
                        manager_id=manager_id,
                        manager_name=adapter.name,
                        repeat=repeat,
                        trial_dir=resume_dir,
                    )
                    result.resume_trials.append(resume_trial)
                    if resume_trial.status == "cancelled" or self.cancel_event.is_set():
                        self.cancelled = True
                        break
                else:
                    result.resume_trials.append(
                        ResumeTrialResult(
                            repeat=repeat,
                            status="skipped",
                            error="The full run did not complete, so resume was not tested.",
                        )
                    )
            if repeat < repeats and not self.cancel_event.is_set():
                self._sleep(COOLDOWN_SECONDS)
        return result

    # --------------------------------------------------------------- full
    def run_full_trial(
        self,
        *,
        adapter,
        executable: Path,
        manager_id: str,
        manager_name: str,
        repeat: int,
        trial_dir: Path,
    ) -> FullTrialResult:
        config = self.config
        total = config.size_bytes
        base = {
            "manager_id": manager_id,
            "manager_name": manager_name,
            "repeat": repeat,
            "repeats": config.repeats,
            "phase": "full",
        }
        self.emit(
            ProgressEvent(
                kind="phase_started",
                bytes_done=0,
                bytes_total=total,
                percent=0.0,
                message=f"{manager_name} · run {repeat}/{config.repeats} · full download",
                **base,
            )
        )
        baseline: ServerBaseline | None = None
        driver: BenchmarkDriver | None = None
        notes: list[str] = []
        error = ""
        status = "failed"
        verified = False
        interrupted = False
        elapsed = 0.0
        downloaded = 0
        avg_speed = 0.0
        peak = 0.0
        samples: list[SpeedSample] = []
        try:
            output_path = trial_dir / self.session.test_filename
            trial_dir.mkdir(parents=True, exist_ok=True)
            task = DownloadTask(
                url=self.server.url,
                download_dir=trial_dir,
                filename=self.session.test_filename,
                connections=config.connections,
                headers=config.headers,
            )
            driver = adapter.create_benchmark_driver(
                task,
                executable=executable,
                output_path=output_path,
                env=self.env,
            )
            self.server.wait_for_no_active(2.0)
            baseline = self.server.baseline()
            t0 = time.monotonic()
            driver.start()
            outcome = self.monitor_phase(
                driver=driver,
                output_path=output_path,
                total_size=total,
                sha256=self.session.test_sha256,
                baseline_bytes=0,
                server_baseline=baseline,
                server_expected_bytes=total,
                t0=t0,
                timeout=self.timeout,
                base=base,
            )
            status = outcome.status
            verified = outcome.verified
            interrupted = outcome.interrupted
            error = outcome.error
            elapsed = outcome.elapsed_seconds
            downloaded = outcome.downloaded_bytes
            avg_speed = outcome.average_speed_mib_s
            peak = outcome.peak_speed_mib_s
            samples = outcome.samples
        except ManagerError as exc:
            error = _error_text(exc)
            status = "failed"
        except Exception as exc:
            log.exception("Unexpected benchmark error for %s", manager_id)
            error = f"Unexpected error while running {manager_name}: {type(exc).__name__}."
            status = "failed"
        finally:
            if driver is not None:
                if status != "completed":
                    try:
                        driver.cancel()
                    except Exception:
                        pass
                try:
                    notes.extend(driver.notes())
                except Exception:
                    pass
                try:
                    driver.close()
                except Exception:
                    pass
            self.server.wait_for_no_active(1.5)
            stats = self.server.trial_stats(baseline) if baseline is not None else None
        if stats is not None:
            server_peak = stats.peak_window_speed_mib_s if stats.bytes_served > 0 else 0.0
            result = FullTrialResult(
                repeat=repeat,
                status=status,
                elapsed_seconds=elapsed,
                downloaded_bytes=downloaded,
                average_speed_mib_s=avg_speed,
                peak_speed_mib_s=server_peak if server_peak > 0 else peak,
                configured_connections=config.connections,
                observed_connections=stats.max_active_connections,
                server_requests=stats.requests,
                server_range_requests=stats.range_requests,
                server_rejected_connections=stats.rejected_connections,
                server_throttle_events=stats.throttle_events,
                server_throttle_seconds=stats.throttle_seconds,
                verified=verified,
                interrupted=interrupted,
                error=error,
                notes=_dedupe(notes),
                samples=tuple(samples),
            )
        else:
            result = FullTrialResult(
                repeat=repeat,
                status=status,
                elapsed_seconds=elapsed,
                downloaded_bytes=downloaded,
                average_speed_mib_s=avg_speed,
                peak_speed_mib_s=peak,
                configured_connections=config.connections,
                verified=False,
                interrupted=interrupted,
                error=error,
                notes=_dedupe(notes),
                samples=tuple(samples),
            )
        self.emit(
            ProgressEvent(
                kind="phase_finished",
                bytes_done=total if result.verified else result.downloaded_bytes,
                bytes_total=total,
                percent=100.0 if result.verified else 0.0,
                elapsed_seconds=result.elapsed_seconds,
                speed_mib_s=0.0,
                average_mib_s=result.average_speed_mib_s,
                peak_mib_s=result.peak_speed_mib_s,
                trial_status=result.status,
                message=(
                    f"{manager_name} · run {repeat}/{config.repeats} · "
                    + ("completed" if result.status == "completed" else result.status)
                ),
                **base,
            )
        )
        log.info(
            "Benchmark full run %s repeat %d/%d: %s%s",
            manager_id,
            repeat,
            config.repeats,
            result.status,
            (
                f" avg={result.average_speed_mib_s:.2f}MiB/s peak={result.peak_speed_mib_s:.2f}MiB/s time={result.elapsed_seconds:.2f}s"
                if result.status == "completed"
                else f" error={result.error!r}"
            ),
        )
        return result

    # ------------------------------------------------------------- resume
    def run_resume_trial(
        self,
        *,
        adapter,
        executable: Path,
        manager_id: str,
        manager_name: str,
        repeat: int,
        trial_dir: Path,
    ) -> ResumeTrialResult:
        config = self.config
        total = config.size_bytes
        base = {
            "manager_id": manager_id,
            "manager_name": manager_name,
            "repeat": repeat,
            "repeats": config.repeats,
            "phase": "resume-pause",
        }
        self.emit(
            ProgressEvent(
                kind="phase_started",
                bytes_done=0,
                bytes_total=total,
                percent=0.0,
                message=f"{manager_name} · run {repeat}/{config.repeats} · resume test: first part",
                **base,
            )
        )
        driver: BenchmarkDriver | None = None
        notes: list[str] = []
        baseline: ServerBaseline | None = None
        status = "failed"
        error = ""
        resumed_from = 0
        resumed_bytes = 0
        initial_elapsed = 0.0
        elapsed = 0.0
        avg_speed = 0.0
        peak = 0.0
        verified = False
        interrupted = False
        samples: list[SpeedSample] = []
        prep_stats: TrialServerStats | None = None
        resume_stats: TrialServerStats | None = None
        resume_baseline: ServerBaseline | None = None
        initial_server_bytes = 0
        try:  # noqa: C901 - one linear resume workflow
            output_path = trial_dir / self.session.test_filename
            trial_dir.mkdir(parents=True, exist_ok=True)
            task = DownloadTask(
                url=self.server.url,
                download_dir=trial_dir,
                filename=self.session.test_filename,
                connections=config.connections,
                headers=config.headers,
            )
            driver = adapter.create_benchmark_driver(
                task,
                executable=executable,
                output_path=output_path,
                env=self.env,
            )
            self.server.wait_for_no_active(2.0)
            baseline = self.server.baseline()
            t0 = time.monotonic()
            driver.start()
            target_bytes = min(total - 1, max(1, int(total * 0.45)))
            last_sample_time = t0
            pause_peak = 0.0
            last_emit = 0.0
            pause_window: list[tuple[float, int]] = [(t0, 0)]
            pause_outcome: str | None = None
            while True:
                now = time.monotonic()
                phase_elapsed = max(0.0, now - t0)
                state, message = driver.poll()
                if state == "failed":
                    pause_outcome = "failed"
                    status = "failed"
                    initial_elapsed = phase_elapsed
                    error = message or "The download manager failed while preparing the resume test."
                    break
                raw_bytes = driver.bytes_on_disk()
                bytes_done = min(max(0, raw_bytes), total)
                prep_served = (
                    self.server.trial_stats(baseline).bytes_served
                    if baseline is not None
                    else 0
                )
                preallocated_progress = bytes_done >= total and 0 < prep_served < total
                progress_bytes = prep_served if preallocated_progress else bytes_done
                if _file_matches(output_path, total, self.session.test_sha256) or (
                    bytes_done >= total and not preallocated_progress
                ):
                    pause_outcome = "skipped"
                    status = "skipped"
                    initial_elapsed = phase_elapsed
                    error = "The download finished before it could be interrupted."
                    break
                if state == "exited" and driver.needs_process_exit:
                    pause_outcome = "failed"
                    status = "failed"
                    initial_elapsed = phase_elapsed
                    error = "The download manager exited before the resume test could pause it."
                    break
                if self.cancel_event.is_set():
                    try:
                        driver.cancel()
                    except Exception:
                        pass
                    pause_outcome = "cancelled"
                    status = "cancelled"
                    interrupted = True
                    initial_elapsed = phase_elapsed
                    error = "Cancelled by user."
                    break
                if phase_elapsed > self.timeout:
                    try:
                        driver.cancel()
                    except Exception:
                        pass
                    pause_outcome = "failed"
                    status = "failed"
                    interrupted = True
                    initial_elapsed = phase_elapsed
                    error = f"Timed out after {self.timeout:.0f} s while preparing the resume test."
                    break
                if now - last_sample_time >= POLL_INTERVAL or now - last_emit >= POLL_INTERVAL:
                    pause_window.append((now, progress_bytes))
                    cutoff = now - 0.4
                    while len(pause_window) > 2 and pause_window[0][0] < cutoff:
                        pause_window.pop(0)
                    old_t, old_b = pause_window[0]
                    span = max(now - old_t, POLL_INTERVAL)
                    file_speed = max(0, progress_bytes - old_b) / span / MIB
                    server_speed = self.server.live_speed_mib_s(0.4)
                    speed = server_speed if server_speed > 0 else file_speed
                    last_sample_time = now
                    last_emit = now
                    pause_peak = max(pause_peak, speed)
                    self.emit_progress(
                        base=base,
                        elapsed=phase_elapsed,
                        bytes_done=progress_bytes,
                        total=total,
                        speed=speed,
                        average=(
                            prep_served / phase_elapsed / MIB
                            if phase_elapsed > 0 and prep_served > 0
                            else (progress_bytes / phase_elapsed / MIB if phase_elapsed > 0 else 0.0)
                        ),
                        peak=pause_peak,
                    )
                if (
                    progress_bytes >= target_bytes
                    and phase_elapsed >= driver.resume_min_seconds
                ):
                    break
                self._sleep(POLL_INTERVAL)
            if pause_outcome is not None:
                initial_elapsed = initial_elapsed or (time.monotonic() - t0)
                if pause_outcome == "cancelled":
                    interrupted = True
            else:
                initial_elapsed = time.monotonic() - t0
                try:
                    driver.interrupt()
                except ManagerError as exc:
                    status = "failed"
                    error = _error_text(exc)
                else:
                    self.server.wait_for_no_active(4.5)
                    prep_stats = self.server.trial_stats(baseline)
                    initial_server_bytes = prep_stats.bytes_served
                    partial = self._wait_for_stable_size(output_path)
                    preallocated_partial = (
                        partial >= total
                        and not _file_matches(output_path, total, self.session.test_sha256)
                        and 0 < prep_stats.bytes_served < total
                    )
                    if partial >= total and not preallocated_partial:
                        status = "skipped"
                        error = "The download finished before it could be interrupted."
                    elif partial <= 0:
                        status = "failed"
                        error = "No partial file was left after the interruption, so resume could not be tested."
                    else:
                        resumed_from = partial
                        if preallocated_partial:
                            notes.append(
                                "The manager preallocated the full output file before the pause; resumed-from bytes show the full file size, while resumed speed uses server bytes delivered during the resumed phase."
                            )
                        resume_expected_bytes = (
                            max(1, total - prep_stats.bytes_served)
                            if preallocated_partial
                            else max(1, total - resumed_from)
                        )
                        self.server.wait_for_no_active(1.0)
                        resume_base = {
                            "manager_id": manager_id,
                            "manager_name": manager_name,
                            "repeat": repeat,
                            "repeats": config.repeats,
                            "phase": "resume",
                        }
                        self.emit(
                            ProgressEvent(
                                kind="phase_started",
                                bytes_done=partial,
                                bytes_total=total,
                                percent=min(99.0, partial / total * 100.0),
                                message=(
                                    f"{manager_name} · run {repeat}/{config.repeats} · "
                                    "resume test: continuing after interruption"
                                ),
                                **resume_base,
                            )
                        )
                        resume_baseline = self.server.baseline()
                        t_resume = time.monotonic()
                        try:
                            driver.resume()
                        except ManagerError as exc:
                            status = "failed"
                            error = "Resume could not start: " + _error_text(exc)
                        else:
                            outcome = self.monitor_phase(
                                driver=driver,
                                output_path=output_path,
                                total_size=total,
                                sha256=self.session.test_sha256,
                                baseline_bytes=resumed_from,
                                server_baseline=resume_baseline,
                                server_expected_bytes=resume_expected_bytes,
                                t0=t_resume,
                                timeout=self.timeout,
                                base=resume_base,
                            )
                            elapsed = outcome.elapsed_seconds
                            avg_speed = outcome.average_speed_mib_s
                            peak = outcome.peak_speed_mib_s
                            samples = outcome.samples
                            interrupted = outcome.interrupted
                            error = outcome.error
                            verified = outcome.verified
                            status = {
                                "completed": "measured",
                                "failed": "failed",
                                "cancelled": "cancelled",
                            }.get(outcome.status, "failed")
                            resume_stats = self._stats_after_wait(resume_baseline)
                            if resume_stats.peak_window_speed_mib_s > 0:
                                peak = resume_stats.peak_window_speed_mib_s
                            if resume_stats.bytes_served > 0:
                                resumed_bytes = resume_stats.bytes_served
                            else:
                                resumed_bytes = max(0, outcome.downloaded_bytes - resumed_from)
                            if elapsed > 0 and resumed_bytes > 0:
                                avg_speed = resumed_bytes / elapsed / MIB
                            if status == "cancelled":
                                self.cancelled = True
        except ManagerError as exc:
            status = "failed"
            error = _error_text(exc)
        except Exception as exc:
            log.exception("Unexpected resume benchmark error for %s", manager_id)
            status = "failed"
            error = f"Unexpected error during the resume test: {type(exc).__name__}."
        finally:
            if driver is not None:
                if status != "measured":
                    try:
                        driver.cancel()
                    except Exception:
                        pass
                try:
                    notes.extend(driver.notes())
                except Exception:
                    pass
                try:
                    driver.close()
                except Exception:
                    pass
            if resume_baseline is not None:
                if resume_stats is None:
                    self.server.wait_for_no_active(1.0)
                    resume_stats = self.server.trial_stats(resume_baseline)
                else:
                    self.server.wait_for_no_active(0.2)
                final_stats = resume_stats
            else:
                self.server.wait_for_no_active(1.0)
                final_stats = self.server.trial_stats(baseline) if baseline is not None else None
                if final_stats is not None:
                    if prep_stats is None:
                        prep_stats = final_stats
                    if not initial_server_bytes:
                        initial_server_bytes = prep_stats.bytes_served
        if resume_stats is not None:
            if status != "measured" and resumed_bytes == 0:
                resumed_bytes = resume_stats.bytes_served
            if resumed_bytes > 0 and elapsed > 0 and avg_speed <= 0:
                avg_speed = resumed_bytes / elapsed / MIB
            if peak <= 0 and resume_stats.peak_window_speed_mib_s > 0:
                peak = resume_stats.peak_window_speed_mib_s
        if final_stats is not None:
            observed = final_stats.max_active_connections
            requests = final_stats.requests
            ranges = final_stats.range_requests
            rejected = final_stats.rejected_connections
            throttle_events = final_stats.throttle_events
            throttle_seconds = final_stats.throttle_seconds
        else:
            observed = requests = ranges = rejected = throttle_events = 0
            throttle_seconds = 0.0
        result = ResumeTrialResult(
            repeat=repeat,
            status=status,
            resumed_from_bytes=resumed_from,
            initial_server_bytes=initial_server_bytes,
            resumed_bytes=resumed_bytes,
            initial_elapsed_seconds=initial_elapsed,
            elapsed_seconds=elapsed,
            average_speed_mib_s=avg_speed,
            peak_speed_mib_s=peak,
            observed_connections=observed,
            server_requests=requests,
            server_range_requests=ranges,
            server_rejected_connections=rejected,
            server_throttle_events=throttle_events,
            server_throttle_seconds=throttle_seconds,
            verified=verified,
            interrupted=interrupted or status == "cancelled",
            error=error,
            notes=_dedupe(notes),
            samples=tuple(samples),
        )
        return self._finish_resume(result, base, manager_name, repeat)

    def _finish_resume(
        self,
        result: ResumeTrialResult,
        base: dict[str, object],
        manager_name: str,
        repeat: int,
    ) -> ResumeTrialResult:
        total = self.config.size_bytes
        log.info(
            "Benchmark resume %s repeat %d/%d: %s%s",
            base.get("manager_id"),
            repeat,
            self.config.repeats,
            result.status,
            (
                f" paused={result.resumed_from_bytes}B served_before={result.initial_server_bytes}B "
                f"served_resume={result.resumed_bytes}B time={result.elapsed_seconds:.2f}s "
                f"speed={result.average_speed_mib_s:.2f}MiB/s"
                if result.status == "measured"
                else f" error={result.error!r}"
            ),
        )
        self.emit(
            ProgressEvent(
                kind="phase_finished",
                bytes_done=(
                    total
                    if result.verified and result.status == "measured"
                    else min(total, result.resumed_from_bytes + result.resumed_bytes)
                ),
                bytes_total=total,
                percent=100.0 if result.status == "measured" else 0.0,
                elapsed_seconds=result.elapsed_seconds,
                speed_mib_s=0.0,
                average_mib_s=result.average_speed_mib_s,
                peak_mib_s=result.peak_speed_mib_s,
                trial_status=result.status,
                message=(
                    f"{manager_name} · run {repeat}/{self.config.repeats} · "
                    f"resume test {result.status}"
                ),
                **{**base, "phase": "resume"},
            )
        )
        return result

    # ----------------------------------------------------------- monitoring
    def _stats_after_wait(self, baseline: ServerBaseline) -> TrialServerStats:
        self.server.wait_for_no_active(1.0)
        return self.server.trial_stats(baseline)

    def _wait_for_stable_size(self, output_path: Path) -> int:
        from .download_managers.base import measure_downloaded_bytes

        deadline = time.monotonic() + 1.2
        previous = -1
        stable_since = time.monotonic()
        value = measure_downloaded_bytes(output_path)
        while time.monotonic() < deadline:
            value = measure_downloaded_bytes(output_path)
            now = time.monotonic()
            if value != previous:
                previous = value
                stable_since = now
            elif now - stable_since >= 0.15:
                return value
            self._sleep(0.03)
        return value

    def monitor_phase(
        self,
        *,
        driver: BenchmarkDriver,
        output_path: Path,
        total_size: int,
        sha256: str,
        baseline_bytes: int,
        server_baseline: ServerBaseline | None = None,
        server_expected_bytes: int | None = None,
        t0: float,
        timeout: float,
        base: dict[str, object],
    ) -> _MonitorOutcome:
        samples: list[SpeedSample] = []
        peak = 0.0
        last_sample_time = t0
        window: list[tuple[float, int]] = [(t0, baseline_bytes)]
        full_seen_at: float | None = None
        verified_mismatch_since: float | None = None
        expected_server_bytes = (
            max(1, int(server_expected_bytes))
            if server_expected_bytes is not None
            else max(1, total_size - baseline_bytes)
        )

        def finish(
            status: str,
            *,
            elapsed: float,
            downloaded: int,
            verified: bool = False,
            interrupted: bool = False,
            error: str = "",
        ) -> _MonitorOutcome:
            nonlocal peak
            elapsed = max(elapsed, 1e-6)
            downloaded = max(baseline_bytes, downloaded)
            if samples:
                previous = samples[-1]
                if elapsed > previous.elapsed_seconds + 0.001:
                    dt = elapsed - previous.elapsed_seconds
                    delta = max(0, downloaded - previous.bytes_done)
                    inst = delta / dt / MIB
                    samples.append(SpeedSample(elapsed, downloaded, inst))
                    if delta > 0:
                        peak = max(peak, inst)
            peak_value = peak
            if verified and peak_value <= 0.0:
                peak_value = downloaded / elapsed / MIB if downloaded > baseline_bytes else 0.0
            average = max(0.0, downloaded - baseline_bytes) / elapsed / MIB
            return _MonitorOutcome(
                status=status,
                verified=verified,
                interrupted=interrupted,
                error=error,
                elapsed_seconds=elapsed,
                downloaded_bytes=downloaded,
                average_speed_mib_s=average,
                peak_speed_mib_s=peak_value,
                samples=samples,
            )

        while True:
            now = time.monotonic()
            elapsed = max(0.0, now - t0)
            state, message = driver.poll()
            if state == "failed":
                downloaded = min(total_size, max(baseline_bytes, driver.bytes_on_disk()))
                return finish(
                    "failed",
                    elapsed=elapsed,
                    downloaded=downloaded,
                    error=message or "The download manager failed.",
                )
            raw_bytes = driver.bytes_on_disk()
            downloaded = min(total_size, max(baseline_bytes, raw_bytes))
            target_size = 0
            try:
                if output_path.is_file():
                    target_size = output_path.stat().st_size
            except OSError:
                target_size = 0
            server_served = 0
            if server_baseline is not None:
                try:
                    server_served = self.server.trial_stats(server_baseline).bytes_served
                except Exception:
                    server_served = 0
            preallocated = (
                target_size == total_size
                and raw_bytes >= total_size
                and 0 < server_served < expected_server_bytes
            )
            if preallocated:
                downloaded = min(total_size, baseline_bytes + server_served)
            server_complete = (
                server_baseline is None
                or server_served == 0
                or server_served >= expected_server_bytes
            )

            if raw_bytes >= total_size and target_size == total_size and server_complete:
                if full_seen_at is None:
                    full_seen_at = now
                    verified_mismatch_since = None
                should_check = True
                if driver.needs_process_exit and state != "exited":
                    should_check = False
                    if now - full_seen_at > 5.0:
                        try:
                            driver.cancel()
                        except Exception:
                            pass
                        return finish(
                            "failed",
                            elapsed=elapsed,
                            downloaded=total_size,
                            error="The manager wrote the full file but did not exit cleanly.",
                        )
                if should_check and (state == "exited" or now - full_seen_at >= 0.03):
                    if _file_matches(output_path, total_size, sha256):
                        return finish(
                            "completed",
                            elapsed=elapsed,
                            downloaded=total_size,
                            verified=True,
                        )
                    if verified_mismatch_since is None:
                        verified_mismatch_since = now
                    elif now - verified_mismatch_since >= 0.5:
                        try:
                            driver.cancel()
                        except Exception:
                            pass
                        return finish(
                            "failed",
                            elapsed=elapsed,
                            downloaded=total_size,
                            error="Downloaded file did not match the test file (SHA-256 mismatch).",
                        )
            else:
                full_seen_at = None
                verified_mismatch_since = None

            if state == "exited" and driver.needs_process_exit:
                return finish(
                    "failed",
                    elapsed=elapsed,
                    downloaded=downloaded,
                    error="The download manager exited before the complete file was saved.",
                )

            if self.cancel_event.is_set():
                try:
                    driver.cancel()
                except Exception:
                    pass
                return finish(
                    "cancelled",
                    elapsed=elapsed,
                    downloaded=downloaded,
                    interrupted=True,
                    error="Cancelled by user.",
                )
            if elapsed > timeout:
                try:
                    driver.cancel()
                except Exception:
                    pass
                return finish(
                    "failed",
                    elapsed=elapsed,
                    downloaded=downloaded,
                    interrupted=True,
                    error=f"Timed out after {timeout:.0f} s.",
                )

            sample_due = (now - last_sample_time) >= POLL_INTERVAL
            if sample_due:
                window.append((now, downloaded))
                cutoff = now - 0.4
                while len(window) > 2 and window[0][0] < cutoff:
                    window.pop(0)
                oldest_time, oldest_bytes = window[0]
                span = max(now - oldest_time, POLL_INTERVAL)
                file_speed = max(0, downloaded - oldest_bytes) / span / MIB
                server_speed = self.server.live_speed_mib_s(0.4)
                # File-size sampling jumps when a manager flushes buffered
                # segments. Prefer the server's delivery rate when available.
                speed = server_speed if server_speed > 0 else file_speed
                if speed > 0 and (server_speed > 0 or downloaded > oldest_bytes):
                    peak = max(peak, speed)
                samples.append(SpeedSample(elapsed, downloaded, speed))
                last_sample_time = now
                average = max(0.0, downloaded - baseline_bytes) / max(elapsed, 1e-6) / MIB
                if server_baseline is not None and elapsed > 0 and server_served > 0:
                    average = server_served / elapsed / MIB
                self.emit_progress(
                    base=base,
                    elapsed=elapsed,
                    bytes_done=downloaded,
                    total=total_size,
                    speed=speed,
                    average=average,
                    peak=peak,
                )
            self._sleep(POLL_INTERVAL)

    # ------------------------------------------------------------- session
    def run(self) -> BenchmarkSession:
        config = self.config
        session = self.session
        stop_all = False
        for manager_id in config.manager_ids:
            if stop_all or self.cancel_event.is_set():
                self.cancelled = True
                result = self.run_manager(manager_id, skip_as_cancelled=True)
            else:
                result = self.run_manager(manager_id)
            session.managers.append(result)
            summary = summarize_manager(result, repeats=config.repeats)
            self.emit(
                ProgressEvent(
                    kind="manager_finished",
                    manager_id=result.manager_id,
                    manager_name=result.manager_name,
                    repeats=config.repeats,
                    message=f"{result.manager_name}: {summary.result_text}",
                    summary=summary,
                )
            )
            if self.cancelled or self.cancel_event.is_set():
                self.cancelled = True
                stop_all = True
        session.cancelled = bool(self.cancelled)
        return session


def _dedupe(values: Iterable[str]) -> tuple[str, ...]:
    result: list[str] = []
    for value in values:
        text = (value or "").strip()
        if text and text not in result:
            result.append(text)
    return tuple(result)


class BenchmarkRunner:
    """Run one sequential benchmark session and optionally save it to history."""

    def __init__(
        self,
        *,
        store: object | None = None,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
        temp_parent: str | os.PathLike[str] | None = None,
        downloads_root: str | os.PathLike[str] | None = None,
    ):
        self.store = store
        self.env = env
        self.use_registry = use_registry
        self.temp_parent = Path(temp_parent) if temp_parent else None
        self.downloads_root = Path(downloads_root) if downloads_root else None

    def run(
        self,
        config: BenchmarkConfig,
        *,
        progress_callback: Callable[[ProgressEvent], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> BenchmarkSession:
        cfg = validate_config(config)
        cancel = cancel_event or threading.Event()
        timeout = _trial_timeout(cfg)
        started = datetime.now(timezone.utc)
        session_id = started.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        session = BenchmarkSession(
            session_id=session_id,
            started_at=started.isoformat(timespec="seconds"),
            test_filename=TEST_FILENAME,
            test_size_bytes=cfg.size_bytes,
            throttle_bytes_per_sec=cfg.throttle_bps,
            connections=cfg.connections,
            repeats=cfg.repeats,
            delete_files=cfg.delete_files,
        )
        notes: list[str] = []

        try:
            session_temp = Path(
                tempfile.mkdtemp(
                    prefix="ulr_bench_",
                    dir=str(self.temp_parent) if self.temp_parent is not None else None,
                )
            )
        except OSError as exc:
            raise BenchmarkError(
                "The benchmark workspace could not be created.",
                hint="Check free space in your temporary folder, then try again.",
            ) from exc

        setup_ok = False
        server: BenchmarkServer | None = None
        downloads_dir: Path | None = None
        persistent_files = False
        try:
            test_path = session_temp / "testfile.bin"
            try:
                sha = generate_test_file(test_path, cfg.size_bytes)
            except (OSError, ValueError) as exc:
                raise BenchmarkError(
                    "The benchmark test file could not be created.",
                    hint="Check free space in your temporary folder, then try again.",
                ) from exc
            session.test_sha256 = sha
            if cfg.delete_files:
                downloads_dir = session_temp / "downloads"
                downloads_dir.mkdir(parents=True, exist_ok=True)
            else:
                root = self.downloads_root or (benchmark_data_dir() / "downloads")
                try:
                    root.mkdir(parents=True, exist_ok=True)
                    downloads_dir = root / session_id
                    downloads_dir.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise BenchmarkError(
                        "The folder for kept benchmark files could not be created.",
                        hint="Clear old benchmark files or enable temporary-file deletion.",
                    ) from exc
                persistent_files = True
                session.files_dir = str(downloads_dir)
                session.files_kept = True
            try:
                server = BenchmarkServer(
                    test_path,
                    filename=session.test_filename,
                    sha256=sha,
                    size_bytes=cfg.size_bytes,
                    throttle_bps=cfg.throttle_bps,
                    max_connections=cfg.connections,
                ).start()
            except (OSError, ValueError) as exc:
                raise BenchmarkError(
                    "The local benchmark server could not start.",
                    hint="Close programs that may block local loopback ports, then try again.",
                ) from exc
            setup_ok = True
        finally:
            if not setup_ok:
                if server is not None:
                    server.close()
                if persistent_files and session.files_dir:
                    shutil.rmtree(session.files_dir, ignore_errors=True)
                shutil.rmtree(session_temp, ignore_errors=True)

        run = _BenchmarkRun(
            config=cfg,
            session=session,
            session_temp=session_temp,
            downloads_dir=downloads_dir or session_temp,
            server=server,  # type: ignore[arg-type]
            timeout=timeout,
            callback=progress_callback,
            cancel_event=cancel,
            env=self.env,
            use_registry=self.use_registry,
        )
        log.info(
            "Benchmark started: %s, %d manager(s), %d repeats, %s total server cap, %d connection(s)",
            format_exact_size(cfg.size_bytes),
            len(cfg.manager_ids),
            cfg.repeats,
            format_throttle(cfg.throttle_bps),
            cfg.connections,
        )
        run.emit(
            ProgressEvent(
                kind="session_started",
                message=(
                    f"Benchmark started · {format_exact_size(cfg.size_bytes)} test file · "
                    f"server cap {format_throttle(cfg.throttle_bps)} · {cfg.repeats} repeat(s)"
                ),
                bytes_total=cfg.size_bytes,
                repeats=cfg.repeats,
            )
        )
        try:
            try:
                run.run()
            except Exception:
                log.exception("Unexpected benchmark session error")
                notes.append("The benchmark stopped after an unexpected error. Results so far are shown.")
                session.cancelled = True
        finally:
            try:
                server.close()  # type: ignore[union-attr]
            except Exception:
                pass
            removed = self._remove_tree(session_temp)
            if not removed:
                notes.append(
                    "Some temporary benchmark files could not be removed. Close the download manager and try again."
                )
            if cfg.delete_files:
                session.files_deleted = removed
        notes.extend(run.notes)
        session.notes = _dedupe(notes)
        session.fastest_ids, session.fastest_note = compute_fastest(
            session.managers, repeats=cfg.repeats
        )
        session.finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if self.store is not None:
            try:
                self.store.add_session(session)  # type: ignore[attr-defined]
                session.history_saved = True
            except Exception:
                log.warning("Benchmark history could not be saved.", exc_info=True)
                session.notes = _dedupe(
                    [*session.notes, "The benchmark history could not be saved to disk."]
                )
        log.info(
            "Benchmark finished: %d manager(s), cancelled=%s, fastest=%s",
            len(session.managers),
            session.cancelled,
            ",".join(session.fastest_ids) or "none",
        )
        run.emit(
            ProgressEvent(
                kind="session_finished",
                message=session.fastest_note
                if not session.cancelled
                else "Benchmark cancelled. Completed runs are shown.",
                session=session,
            )
        )
        return session

    @staticmethod
    def _remove_tree(path: Path) -> bool:
        for attempt in range(4):
            if not path.exists():
                return True
            shutil.rmtree(path, ignore_errors=True)
            if not path.exists():
                return True
            time.sleep(0.15 * (attempt + 1))
        return not path.exists()


# --------------------------------------------------------------- history IO
def _speed_sample_to_dict(sample: SpeedSample) -> dict[str, object]:
    return {
        "elapsed_seconds": sample.elapsed_seconds,
        "bytes_done": sample.bytes_done,
        "speed_mib_s": sample.speed_mib_s,
    }


def _speed_sample_from_dict(data: object) -> SpeedSample:
    item = data if isinstance(data, dict) else {}
    return SpeedSample(
        elapsed_seconds=float(item.get("elapsed_seconds", 0.0) or 0.0),
        bytes_done=int(item.get("bytes_done", 0) or 0),
        speed_mib_s=float(item.get("speed_mib_s", 0.0) or 0.0),
    )


def _full_trial_to_dict(trial: FullTrialResult) -> dict[str, object]:
    return {
        "repeat": trial.repeat,
        "status": trial.status,
        "elapsed_seconds": trial.elapsed_seconds,
        "downloaded_bytes": trial.downloaded_bytes,
        "average_speed_mib_s": trial.average_speed_mib_s,
        "peak_speed_mib_s": trial.peak_speed_mib_s,
        "configured_connections": trial.configured_connections,
        "observed_connections": trial.observed_connections,
        "server_requests": trial.server_requests,
        "server_range_requests": trial.server_range_requests,
        "server_rejected_connections": trial.server_rejected_connections,
        "server_throttle_events": trial.server_throttle_events,
        "server_throttle_seconds": trial.server_throttle_seconds,
        "verified": trial.verified,
        "interrupted": trial.interrupted,
        "error": trial.error,
        "notes": list(trial.notes),
        "samples": [_speed_sample_to_dict(item) for item in trial.samples],
    }


def _full_trial_from_dict(data: object) -> FullTrialResult:
    item = data if isinstance(data, dict) else {}
    return FullTrialResult(
        repeat=int(item.get("repeat", 1) or 1),
        status=str(item.get("status", "failed")),
        elapsed_seconds=float(item.get("elapsed_seconds", 0.0) or 0.0),
        downloaded_bytes=int(item.get("downloaded_bytes", 0) or 0),
        average_speed_mib_s=float(item.get("average_speed_mib_s", 0.0) or 0.0),
        peak_speed_mib_s=float(item.get("peak_speed_mib_s", 0.0) or 0.0),
        configured_connections=int(item.get("configured_connections", 0) or 0),
        observed_connections=int(item.get("observed_connections", 0) or 0),
        server_requests=int(item.get("server_requests", 0) or 0),
        server_range_requests=int(item.get("server_range_requests", 0) or 0),
        server_rejected_connections=int(item.get("server_rejected_connections", 0) or 0),
        server_throttle_events=int(item.get("server_throttle_events", 0) or 0),
        server_throttle_seconds=float(item.get("server_throttle_seconds", 0.0) or 0.0),
        verified=bool(item.get("verified", False)),
        interrupted=bool(item.get("interrupted", False)),
        error=str(item.get("error", "") or ""),
        notes=tuple(str(value) for value in item.get("notes", []) if value),
        samples=tuple(_speed_sample_from_dict(value) for value in item.get("samples", []) if value),
    )


def _resume_trial_to_dict(trial: ResumeTrialResult) -> dict[str, object]:
    return {
        "repeat": trial.repeat,
        "status": trial.status,
        "resumed_from_bytes": trial.resumed_from_bytes,
        "initial_server_bytes": trial.initial_server_bytes,
        "resumed_bytes": trial.resumed_bytes,
        "initial_elapsed_seconds": trial.initial_elapsed_seconds,
        "elapsed_seconds": trial.elapsed_seconds,
        "average_speed_mib_s": trial.average_speed_mib_s,
        "peak_speed_mib_s": trial.peak_speed_mib_s,
        "observed_connections": trial.observed_connections,
        "server_requests": trial.server_requests,
        "server_range_requests": trial.server_range_requests,
        "server_rejected_connections": trial.server_rejected_connections,
        "server_throttle_events": trial.server_throttle_events,
        "server_throttle_seconds": trial.server_throttle_seconds,
        "verified": trial.verified,
        "interrupted": trial.interrupted,
        "error": trial.error,
        "notes": list(trial.notes),
        "samples": [_speed_sample_to_dict(item) for item in trial.samples],
    }


def _resume_trial_from_dict(data: object) -> ResumeTrialResult:
    item = data if isinstance(data, dict) else {}
    return ResumeTrialResult(
        repeat=int(item.get("repeat", 1) or 1),
        status=str(item.get("status", "failed")),
        resumed_from_bytes=int(item.get("resumed_from_bytes", 0) or 0),
        initial_server_bytes=int(item.get("initial_server_bytes", 0) or 0),
        resumed_bytes=int(item.get("resumed_bytes", 0) or 0),
        initial_elapsed_seconds=float(item.get("initial_elapsed_seconds", 0.0) or 0.0),
        elapsed_seconds=float(item.get("elapsed_seconds", 0.0) or 0.0),
        average_speed_mib_s=float(item.get("average_speed_mib_s", 0.0) or 0.0),
        peak_speed_mib_s=float(item.get("peak_speed_mib_s", 0.0) or 0.0),
        observed_connections=int(item.get("observed_connections", 0) or 0),
        server_requests=int(item.get("server_requests", 0) or 0),
        server_range_requests=int(item.get("server_range_requests", 0) or 0),
        server_rejected_connections=int(item.get("server_rejected_connections", 0) or 0),
        server_throttle_events=int(item.get("server_throttle_events", 0) or 0),
        server_throttle_seconds=float(item.get("server_throttle_seconds", 0.0) or 0.0),
        verified=bool(item.get("verified", False)),
        interrupted=bool(item.get("interrupted", False)),
        error=str(item.get("error", "") or ""),
        notes=tuple(str(value) for value in item.get("notes", []) if value),
        samples=tuple(_speed_sample_from_dict(value) for value in item.get("samples", []) if value),
    )


def session_to_dict(session: BenchmarkSession) -> dict[str, object]:
    return {
        "session_id": session.session_id,
        "started_at": session.started_at,
        "finished_at": session.finished_at,
        "test_filename": session.test_filename,
        "test_size_bytes": session.test_size_bytes,
        "test_sha256": session.test_sha256,
        "throttle_bytes_per_sec": session.throttle_bytes_per_sec,
        "connections": session.connections,
        "repeats": session.repeats,
        "delete_files": session.delete_files,
        "fastest_ids": list(session.fastest_ids),
        "fastest_note": session.fastest_note,
        "cancelled": session.cancelled,
        "history_saved": session.history_saved,
        "files_dir": session.files_dir,
        "files_kept": session.files_kept,
        "files_deleted": session.files_deleted,
        "notes": list(session.notes),
        "managers": [
            {
                "manager_id": manager.manager_id,
                "manager_name": manager.manager_name,
                "installed": manager.installed,
                "available": manager.available,
                "benchmark_supported": manager.benchmark_supported,
                "resume_supported": manager.resume_supported,
                "skip_reason": manager.skip_reason,
                "notes": list(manager.notes),
                "trials": [_full_trial_to_dict(trial) for trial in manager.trials],
                "resume_trials": [
                    _resume_trial_to_dict(trial) for trial in manager.resume_trials
                ],
            }
            for manager in session.managers
        ],
    }


def session_from_dict(data: Mapping[str, object]) -> BenchmarkSession:
    managers: list[ManagerBenchmarkResult] = []
    raw_managers = data.get("managers", [])
    if not isinstance(raw_managers, list):
        raw_managers = []
    for raw in raw_managers:
        item = raw if isinstance(raw, dict) else {}
        trials_raw = item.get("trials", [])
        resume_raw = item.get("resume_trials", [])
        managers.append(
            ManagerBenchmarkResult(
                manager_id=str(item.get("manager_id", "") or ""),
                manager_name=str(item.get("manager_name", "") or ""),
                installed=bool(item.get("installed", False)),
                available=bool(item.get("available", False)),
                benchmark_supported=bool(item.get("benchmark_supported", False)),
                resume_supported=bool(item.get("resume_supported", False)),
                skip_reason=str(item.get("skip_reason", "") or ""),
                notes=tuple(str(value) for value in item.get("notes", []) if value),
                trials=[_full_trial_from_dict(value) for value in trials_raw]
                if isinstance(trials_raw, list)
                else [],
                resume_trials=[_resume_trial_from_dict(value) for value in resume_raw]
                if isinstance(resume_raw, list)
                else [],
            )
        )
    fastest_raw = data.get("fastest_ids", [])
    return BenchmarkSession(
        session_id=str(data.get("session_id", "") or ""),
        started_at=str(data.get("started_at", "") or ""),
        finished_at=str(data.get("finished_at", "") or ""),
        test_filename=str(data.get("test_filename", TEST_FILENAME) or TEST_FILENAME),
        test_size_bytes=int(data.get("test_size_bytes", 0) or 0),
        test_sha256=str(data.get("test_sha256", "") or ""),
        throttle_bytes_per_sec=int(data.get("throttle_bytes_per_sec", 0) or 0),
        connections=int(data.get("connections", 0) or 0),
        repeats=int(data.get("repeats", 0) or 0),
        delete_files=bool(data.get("delete_files", True)),
        managers=managers,
        fastest_ids=tuple(str(value) for value in fastest_raw)
        if isinstance(fastest_raw, list)
        else (),
        fastest_note=str(data.get("fastest_note", "") or ""),
        cancelled=bool(data.get("cancelled", False)),
        history_saved=bool(data.get("history_saved", False)),
        files_dir=str(data["files_dir"]) if data.get("files_dir") else None,
        files_kept=bool(data.get("files_kept", False)),
        files_deleted=bool(data.get("files_deleted", False)),
        notes=tuple(str(value) for value in data.get("notes", []) if value),
    )


# ------------------------------------------------------------------- CSV
CSV_COLUMNS = [
    "Session ID",
    "Started (UTC)",
    "Row Type",
    "Manager",
    "Manager ID",
    "Repeat",
    "Run Type",
    "Status",
    "Result",
    "Fastest",
    "Average Speed (MiB/s)",
    "Peak Speed (MiB/s)",
    "Time (s)",
    "Downloaded Bytes",
    "Configured Connections",
    "Observed Peak Connections",
    "Server Requests",
    "Range Requests",
    "Rejected Connections (503)",
    "Throttle Events",
    "Throttle Pacing (s)",
    "Failed Runs",
    "Interrupted Runs",
    "Resume Status",
    "Resumed From Bytes (partial file size)",
    "Initial Phase Bytes Served",
    "Resumed Bytes Served",
    "Resume Time (s)",
    "Resume Speed (MiB/s)",
    "Verified SHA-256",
    "Test File Size (bytes)",
    "Test File SHA-256",
    "Server Throttle (MiB/s)",
    "Error",
    "Notes",
]


def _num(value: float | None, digits: int = 3) -> str:
    if value is None:
        return ""
    return f"{value:.{digits}f}"


def session_to_csv(session: BenchmarkSession) -> str:
    """Return a CSV report with summary rows and per-trial detail rows."""
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    summaries = {summary.manager_id: summary for summary in session_summaries(session)}
    throttle = (
        f"{session.throttle_bytes_per_sec / MIB:g}"
        if session.throttle_bytes_per_sec > 0
        else "0"
    )

    def common_row(manager: ManagerBenchmarkResult) -> list[object]:
        summary = summaries[manager.manager_id]
        return [
            session.session_id,
            session.started_at,
            "",
            manager.manager_name,
            manager.manager_id,
            "",
            "",
            "",
            summary.result_text,
            "yes" if summary.fastest else "no",
            _num(summary.average_speed_mib_s),
            _num(summary.peak_speed_mib_s),
            _num(summary.average_time_seconds),
            session.test_size_bytes if summary.valid_runs > 0 else 0,
            session.connections,
            summary.observed_connections,
        ]

    for manager in session.managers:
        summary = summaries[manager.manager_id]
        head = common_row(manager)
        total_requests = sum(trial.server_requests for trial in manager.trials) + sum(
            trial.server_requests for trial in manager.resume_trials
        )
        total_range = sum(
            trial.server_range_requests for trial in manager.trials
        ) + sum(trial.server_range_requests for trial in manager.resume_trials)
        total_rejected = sum(
            trial.server_rejected_connections for trial in manager.trials
        ) + sum(trial.server_rejected_connections for trial in manager.resume_trials)
        total_throttle_events = sum(
            trial.server_throttle_events for trial in manager.trials
        ) + sum(trial.server_throttle_events for trial in manager.resume_trials)
        total_throttle_seconds = sum(
            trial.server_throttle_seconds for trial in manager.trials
        ) + sum(trial.server_throttle_seconds for trial in manager.resume_trials)
        summary_notes = " | ".join(
            value
            for value in (
                manager.skip_reason,
                summary.resume_text,
                *manager.notes,
                *session.notes,
            )
            if value
        )
        writer.writerow(
            [
                *head[:2],
                "summary",
                *head[3:16],
                total_requests,
                total_range,
                total_rejected,
                total_throttle_events,
                _num(total_throttle_seconds),
                summary.failed_runs,
                summary.interrupted_runs,
                summary.resume_text,
                "",
                "",
                "",
                _num(summary.average_resume_time_seconds),
                _num(summary.average_resume_speed_mib_s),
                "",
                session.test_size_bytes,
                session.test_sha256,
                throttle,
                manager.skip_reason,
                summary_notes,
            ]
        )
        for trial in sorted(manager.trials, key=lambda item: (item.repeat, item.status != "cancelled")):
            writer.writerow(
                [
                    session.session_id,
                    session.started_at,
                    "full_trial",
                    manager.manager_name,
                    manager.manager_id,
                    trial.repeat,
                    "full",
                    trial.status,
                    summaries[manager.manager_id].result_text,
                    "yes" if summary.fastest else "no",
                    _num(trial.average_speed_mib_s),
                    _num(trial.peak_speed_mib_s),
                    _num(trial.elapsed_seconds),
                    trial.downloaded_bytes,
                    trial.configured_connections,
                    trial.observed_connections,
                    trial.server_requests,
                    trial.server_range_requests,
                    trial.server_rejected_connections,
                    trial.server_throttle_events,
                    _num(trial.server_throttle_seconds),
                    "",
                    "yes" if trial.interrupted else "no",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "yes" if trial.verified else "no",
                    session.test_size_bytes,
                    session.test_sha256,
                    throttle,
                    trial.error,
                    " | ".join(trial.notes),
                ]
            )
        for trial in manager.resume_trials:
            writer.writerow(
                [
                    session.session_id,
                    session.started_at,
                    "resume_trial",
                    manager.manager_name,
                    manager.manager_id,
                    trial.repeat,
                    "resume",
                    trial.status,
                    summaries[manager.manager_id].result_text,
                    "yes" if summary.fastest else "no",
                    _num(trial.average_speed_mib_s),
                    _num(trial.peak_speed_mib_s),
                    _num(trial.elapsed_seconds),
                    trial.resumed_bytes,
                    session.connections,
                    trial.observed_connections,
                    trial.server_requests,
                    trial.server_range_requests,
                    trial.server_rejected_connections,
                    trial.server_throttle_events,
                    _num(trial.server_throttle_seconds),
                    "",
                    "yes" if trial.interrupted else "no",
                    trial.status,
                    trial.resumed_from_bytes,
                    trial.initial_server_bytes,
                    trial.resumed_bytes,
                    _num(trial.elapsed_seconds),
                    _num(trial.average_speed_mib_s),
                    "yes" if trial.verified else "no",
                    session.test_size_bytes,
                    session.test_sha256,
                    throttle,
                    trial.error,
                    " | ".join(
                        value
                        for value in (
                            *trial.notes,
                            f"Initial phase: {trial.initial_elapsed_seconds:.2f} s, "
                            f"server delivered {trial.initial_server_bytes:,} bytes",
                        )
                        if value
                    ),
                ]
            )
    return buffer.getvalue()


def export_session_csv(session: BenchmarkSession, path: str | os.PathLike[str]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(session_to_csv(session), encoding="utf-8", newline="")
    return target


# ------------------------------------------------------------- details text
def describe_manager(session: BenchmarkSession, manager: ManagerBenchmarkResult) -> str:
    """Build the detailed-results text for one manager in a session."""
    summary = summarize_manager(
        manager, repeats=session.repeats, fastest_ids=session.fastest_ids
    )
    lines: list[str] = []
    lines.append(
        f"{manager.manager_name} — {summary.result_text}"
        + (" · FASTEST" if summary.fastest else "")
    )
    if summary.average_speed_mib_s is not None:
        lines.append(
            "Summary: average "
            + format_mib_s(summary.average_speed_mib_s)
            + " · peak "
            + format_mib_s(summary.peak_speed_mib_s)
            + " · average time "
            + format_seconds(summary.average_time_seconds)
            + f" · {summary.valid_runs} valid run(s), {summary.failed_runs} failed, "
            f"{summary.interrupted_runs} interrupted"
        )
    if session.test_size_bytes:
        lines.append(
            "Test file: "
            + format_exact_size(session.test_size_bytes)
            + f" · SHA-256 {session.test_sha256 or '—'}"
        )
    if manager.skip_reason:
        lines.append("Status: " + manager.skip_reason)
    if not manager.trials and manager.skip_reason:
        lines.append("No benchmark runs were recorded for this manager.")
    for trial in manager.trials:
        if trial.status == "completed" and trial.verified:
            lines.append(
                f"Full run {trial.repeat}: COMPLETED (SHA-256 verified) · average "
                f"{format_mib_s(trial.average_speed_mib_s)} · peak "
                f"{format_mib_s(trial.peak_speed_mib_s)} · {format_seconds(trial.elapsed_seconds)} · "
                f"{format_exact_size(trial.downloaded_bytes)} · connections "
                f"{trial.observed_connections} observed / {trial.configured_connections} configured · "
                f"requests {trial.server_requests} ({trial.server_range_requests} Range) · "
                f"{trial.server_rejected_connections} rejected (503) · throttle pacing "
                f"{trial.server_throttle_seconds:.2f} s"
            )
        else:
            tag = trial.status.upper()
            if trial.interrupted:
                tag += " / INTERRUPTED"
            detail = (
                f"Full run {trial.repeat}: {tag} · {format_exact_size(trial.downloaded_bytes)} in "
                f"{format_seconds(trial.elapsed_seconds)} · average "
                f"{format_mib_s(trial.average_speed_mib_s)} · connections "
                f"{trial.observed_connections} observed / {trial.configured_connections} configured"
            )
            if trial.error:
                detail += f" · error: {trial.error}"
            lines.append(detail)
        if trial.notes:
            lines.append("  Notes: " + " ".join(trial.notes))
    if not manager.resume_supported:
        lines.append(
            "Resume: not measured — this manager integration has no safe command-line "
            "interruption/resume test."
        )
    else:
        if not manager.resume_trials:
            lines.append("Resume: not measured (no completed full run to resume).")
        for trial in manager.resume_trials:
            if trial.status == "measured" and trial.verified:
                lines.append(
                    f"Resume run {trial.repeat}: MEASURED (SHA-256 verified) · paused with "
                    f"{trial.resumed_from_bytes:,} bytes in the partial file after "
                    f"{format_seconds(trial.initial_elapsed_seconds)} (server delivered "
                    f"{trial.initial_server_bytes:,} bytes before the pause) · resume phase: "
                    f"server delivered {trial.resumed_bytes:,} bytes in "
                    f"{format_seconds(trial.elapsed_seconds)} · network average "
                    f"{format_mib_s(trial.average_speed_mib_s)} · peak "
                    f"{format_mib_s(trial.peak_speed_mib_s)} · connections "
                    f"{trial.observed_connections} observed · server requests "
                    f"{trial.server_requests} ({trial.server_range_requests} Range) · "
                    f"{trial.server_rejected_connections} rejected (503)"
                )
            else:
                tag = trial.status.upper()
                if trial.interrupted:
                    tag += " / INTERRUPTED"
                detail = (
                    f"Resume run {trial.repeat}: {tag}"
                    + (
                        f" · resumed from {trial.resumed_from_bytes:,} bytes"
                        if trial.resumed_from_bytes
                        else ""
                    )
                )
                if trial.elapsed_seconds:
                    detail += f" · {format_seconds(trial.elapsed_seconds)}"
                if trial.error:
                    detail += f" · {trial.error}"
                lines.append(detail)
            if trial.notes:
                lines.append("  Notes: " + " ".join(trial.notes))
        measured = [trial for trial in manager.resume_trials if trial.status == "measured"]
        if measured:
            lines.append(
                "Resume summary: "
                + f"{len(measured)}/{len(manager.resume_trials)} measured · average "
                + format_seconds(summary.average_resume_time_seconds)
                + " · average "
                + format_mib_s(summary.average_resume_speed_mib_s)
            )
    if manager.notes and not manager.trials:
        lines.append("Notes: " + " ".join(manager.notes))
    if manager.trials:
        total_rejected = sum(
            trial.server_rejected_connections for trial in manager.trials
        ) + sum(trial.server_rejected_connections for trial in manager.resume_trials)
        total_pacing = sum(trial.server_throttle_seconds for trial in manager.trials) + sum(
            trial.server_throttle_seconds for trial in manager.resume_trials
        )
        lines.append(
            "Server conditions: local loopback test server · total throughput cap "
            + format_throttle(session.throttle_bytes_per_sec)
            + f" · connection cap {session.connections} (extra connection attempts wait briefly) · "
            f"pacing waits {total_pacing:.2f} s · {total_rejected} request(s) rejected by the "
            "connection cap · no remote host restrictions apply"
        )
    if session.notes:
        lines.append("Session notes: " + " ".join(session.notes))
    if session.files_kept and session.files_dir:
        lines.append("Downloaded test files kept in: " + session.files_dir)
    return "\n".join(lines)
