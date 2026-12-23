"""Passive host health tracking from real queue resolution attempts.

The monitor never probes a provider. It records only the outcome and duration
of resolutions that the queue already performs, stores no URLs, and keeps
sanitized error text only for the latest failure.
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from .download_managers.base import sanitize_error_text
from .queue_store import queue_data_dir

log = logging.getLogger(__name__)

HEALTH_OUTCOMES = ("ready", "action", "failed")
RECENT_OUTCOMES_LIMIT = 20
MAX_HEALTH_HOSTS = 200
MAX_RESPONSE_MS = 600_000.0


def _clean_text(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


@dataclass(frozen=True)
class HostHealthRow:
    host: str
    provider: str
    attempts: int
    ready_count: int
    action_count: int
    failed_count: int
    average_response_ms: float | None
    last_response_ms: float | None
    last_outcome: str
    last_checked_at: float
    last_error: str = ""
    recent: tuple[str, ...] = ()

    @property
    def availability_percent(self) -> float | None:
        if self.attempts <= 0:
            return None
        return (self.ready_count + self.action_count) / self.attempts * 100.0

    @property
    def reliability_percent(self) -> float | None:
        if self.attempts <= 0:
            return None
        return self.ready_count / self.attempts * 100.0


@dataclass(frozen=True)
class HostHealthReport:
    hosts: tuple[HostHealthRow, ...] = ()
    last_updated: float = 0.0

    @property
    def total_attempts(self) -> int:
        return sum(row.attempts for row in self.hosts)

    @property
    def signature(self) -> tuple[object, ...]:
        return (
            tuple(
                (
                    row.host,
                    row.provider,
                    row.attempts,
                    row.ready_count,
                    row.action_count,
                    row.failed_count,
                    row.last_checked_at,
                )
                for row in self.hosts
            ),
            round(self.last_updated, 3),
        )


class HostHealthStore:
    """Thread-safe JSON store for passive host health totals."""

    def __init__(
        self,
        root: str | os.PathLike[str] | None = None,
        *,
        clock: Callable[[], float] = time.time,
        max_hosts: int = MAX_HEALTH_HOSTS,
    ) -> None:
        self.root = Path(root) if root is not None else queue_data_dir()
        self.path = self.root / "health.json"
        self._clock = clock
        self.max_hosts = max(10, int(max_hosts))
        self._lock = threading.RLock()
        self._entries: dict[str, dict[str, object]] = {}
        self._load()

    def _load(self) -> None:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError:
            log.warning("Host health file could not be read; starting empty.")
            return
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            log.warning("Host health file is not valid JSON; ignoring it.")
            return
        raw_hosts = data.get("hosts") if isinstance(data, dict) else None
        if not isinstance(raw_hosts, dict):
            return
        entries: dict[str, dict[str, object]] = {}
        for raw_host, raw in raw_hosts.items():
            if not isinstance(raw, dict):
                continue
            host = _clean_text(raw_host, 200).lower()
            if not host:
                continue
            def count(key: str, limit: int) -> int:
                value = raw.get(key)
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    return 0
                return max(0, min(limit, int(value)))

            def number(key: str, cap: float) -> float | None:
                value = raw.get(key)
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    return None
                value = float(value)
                if not math.isfinite(value) or value < 0:
                    return None
                return min(value, cap)

            attempts = count("attempts", 10_000_000)
            ready_count = min(attempts, count("ready", 10_000_000))
            action_count = min(attempts - ready_count, count("action", 10_000_000))
            failed_count = min(attempts - ready_count - action_count, count("failed", 10_000_000))
            outcome = str(raw.get("last_outcome") or "")
            if outcome not in HEALTH_OUTCOMES:
                outcome = "failed" if failed_count else "ready" if ready_count else "action"
            recent_raw = raw.get("recent")
            recent = [
                str(item)
                for item in (recent_raw if isinstance(recent_raw, list) else [])
                if str(item) in HEALTH_OUTCOMES
            ][-RECENT_OUTCOMES_LIMIT:]
            entries[host] = {
                "host": host,
                "provider": _clean_text(raw.get("provider"), 120),
                "attempts": attempts,
                "ready": ready_count,
                "action": action_count,
                "failed": failed_count,
                "total_duration_ms": number("total_duration_ms", 1_000_000_000.0) or 0.0,
                "last_response_ms": number("last_response_ms", MAX_RESPONSE_MS),
                "last_outcome": outcome,
                "last_checked_at": number("last_checked_at", 10_000_000_000.0) or 0.0,
                "last_error": sanitize_error_text(raw.get("last_error") or "", limit=180),
                "recent": recent,
            }
        with self._lock:
            self._entries = entries

    def _save_locked(self) -> None:
        payload = {"version": 1, "hosts": self._entries}
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            text = json.dumps(payload, ensure_ascii=False, indent=1)
            fd, temp_name = tempfile.mkstemp(
                prefix=".health.json.", suffix=".tmp", dir=str(self.root)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(text)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_name, self.path)
            except Exception:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise
        except OSError:
            log.warning("Host health file could not be saved.", exc_info=True)

    def record(
        self,
        host: str,
        provider: str,
        outcome: str,
        duration_ms: float,
        *,
        error: str = "",
    ) -> HostHealthRow | None:
        """Record one real resolution attempt. Invalid hosts are ignored."""
        key = _clean_text(host, 200).lower().rstrip(".")
        if not key:
            return None
        chosen = outcome if outcome in HEALTH_OUTCOMES else "failed"
        try:
            duration = float(duration_ms)
        except (TypeError, ValueError):
            duration = 0.0
        if not math.isfinite(duration) or duration < 0:
            duration = 0.0
        duration = min(duration, MAX_RESPONSE_MS)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = {
                    "host": key,
                    "provider": "",
                    "attempts": 0,
                    "ready": 0,
                    "action": 0,
                    "failed": 0,
                    "total_duration_ms": 0.0,
                    "last_response_ms": None,
                    "last_outcome": chosen,
                    "last_checked_at": 0.0,
                    "last_error": "",
                    "recent": [],
                }
                self._entries[key] = entry
            entry["attempts"] = int(entry["attempts"]) + 1
            if chosen == "ready":
                entry["ready"] = int(entry["ready"]) + 1
                entry["last_error"] = ""
            elif chosen == "action":
                entry["action"] = int(entry["action"]) + 1
                entry["last_error"] = ""
            else:
                entry["failed"] = int(entry["failed"]) + 1
                entry["last_error"] = sanitize_error_text(error, limit=180)
            entry["total_duration_ms"] = float(entry["total_duration_ms"]) + duration
            entry["last_response_ms"] = round(duration, 2)
            entry["last_outcome"] = chosen
            entry["last_checked_at"] = float(self._clock())
            cleaned_provider = _clean_text(provider, 120)
            if cleaned_provider:
                entry["provider"] = cleaned_provider
            recent = list(entry.get("recent") or [])
            recent.append(chosen)
            entry["recent"] = recent[-RECENT_OUTCOMES_LIMIT:]
            self._prune_locked()
            self._save_locked()
            return self._row_from_entry(entry)

    def _prune_locked(self) -> None:
        if len(self._entries) <= self.max_hosts:
            return
        ordered = sorted(
            self._entries.items(),
            key=lambda pair: (float(pair[1].get("last_checked_at") or 0.0), pair[0]),
        )
        for host, _entry in ordered[: max(0, len(self._entries) - self.max_hosts)]:
            self._entries.pop(host, None)

    @staticmethod
    def _row_from_entry(entry: Mapping[str, object]) -> HostHealthRow:
        attempts = int(entry.get("attempts") or 0)
        total_duration = float(entry.get("total_duration_ms") or 0.0)
        average = round(total_duration / attempts, 2) if attempts > 0 else None
        last_raw = entry.get("last_response_ms")
        last = float(last_raw) if isinstance(last_raw, (int, float)) else None
        return HostHealthRow(
            host=str(entry.get("host") or ""),
            provider=str(entry.get("provider") or ""),
            attempts=attempts,
            ready_count=int(entry.get("ready") or 0),
            action_count=int(entry.get("action") or 0),
            failed_count=int(entry.get("failed") or 0),
            average_response_ms=average,
            last_response_ms=last,
            last_outcome=str(entry.get("last_outcome") or ""),
            last_checked_at=float(entry.get("last_checked_at") or 0.0),
            last_error=str(entry.get("last_error") or ""),
            recent=tuple(str(item) for item in (entry.get("recent") or [])),
        )

    def report(self) -> HostHealthReport:
        with self._lock:
            rows = [self._row_from_entry(entry) for entry in self._entries.values()]
            updated = max((row.last_checked_at for row in rows), default=0.0)
        rows.sort(key=lambda row: (-row.attempts, row.host))
        return HostHealthReport(hosts=tuple(rows), last_updated=updated)

    def clear(self) -> None:
        with self._lock:
            self._entries = {}
            self._save_locked()


__all__ = [
    "HEALTH_OUTCOMES",
    "HostHealthReport",
    "HostHealthRow",
    "HostHealthStore",
    "MAX_HEALTH_HOSTS",
    "RECENT_OUTCOMES_LIMIT",
]
