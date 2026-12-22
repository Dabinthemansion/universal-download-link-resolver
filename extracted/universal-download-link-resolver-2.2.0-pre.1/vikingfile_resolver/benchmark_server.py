"""Local HTTP test server for fair, repeatable download-manager benchmarks.

Every manager downloads the same generated file from this loopback server. The
server supports Range requests, records request/connection/abort statistics,
enforces a concurrency cap, and optionally applies one shared throughput cap
across all active connections. No third-party host is contacted.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Mapping, Sequence
from urllib.parse import quote, urlsplit

BLOCK_SIZE = 64 * 1024
MAX_TEST_SIZE_BYTES = 256 * 1024 * 1024
MAX_THROTTLE_BPS = 512 * 1024 * 1024
PEAK_WINDOW_SECONDS = 0.5


def generate_test_file(path: str | os.PathLike[str], size_bytes: int) -> str:
    """Write a deterministic test file and return its SHA-256 hex digest."""
    if (
        isinstance(size_bytes, bool)
        or not isinstance(size_bytes, int)
        or not 1 <= size_bytes <= MAX_TEST_SIZE_BYTES
    ):
        raise ValueError("Test file size is outside the supported range.")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    remaining = size_bytes
    index = 0
    with target.open("wb") as handle:
        while remaining > 0:
            seed = hashlib.sha256(f"ulr-benchmark-v1:{index}".encode("ascii")).digest()
            block = (seed * ((BLOCK_SIZE + len(seed) - 1) // len(seed)))[:BLOCK_SIZE]
            chunk = block[: min(BLOCK_SIZE, remaining)]
            handle.write(chunk)
            digest.update(chunk)
            remaining -= len(chunk)
            index += 1
    return digest.hexdigest()


@dataclass(frozen=True)
class ServerBaseline:
    requests: int
    bytes_served: int
    range_requests: int
    rejected_connections: int
    aborted_requests: int
    throttle_events: int
    throttle_seconds: float


@dataclass(frozen=True)
class TrialServerStats:
    requests: int
    bytes_served: int
    range_requests: int
    rejected_connections: int
    aborted_requests: int
    throttle_events: int
    throttle_seconds: float
    max_active_connections: int
    active_connections: int
    peak_window_speed_mib_s: float = 0.0


class _ServerState:
    def __init__(
        self,
        *,
        file_path: Path,
        filename: str,
        file_size: int,
        sha256: str,
        throttle_bps: int,
        max_connections: int,
        connection_wait_timeout: float = 2.0,
    ):
        self.file_path = file_path
        self.filename = filename
        self.file_size = file_size
        self.sha256 = sha256
        self.etag = f'"{sha256}"'
        self.last_modified = formatdate(usegmt=True)
        self.throttle_bps = throttle_bps
        self.max_connections = max_connections
        self.url_path = "/benchmark/" + quote(filename, safe=".-_~")
        self.connection_wait_timeout = connection_wait_timeout
        # A Condition lets a request wait briefly for a free connection slot
        # instead of failing immediately. Some managers (for example aria2c
        # during resume) open one extra setup connection.
        self.lock = threading.Condition()
        self.requests = 0
        self.bytes_served = 0
        self.range_requests = 0
        self.rejected_connections = 0
        self.aborted_requests = 0
        self.throttle_events = 0
        self.throttle_seconds = 0.0
        self.active_connections = 0
        self.max_active_connections = 0
        self._next_slot = 0.0
        self._chunk_events: deque[tuple[float, int]] = deque()

    def record_request(self, has_range: bool) -> None:
        with self.lock:
            self.requests += 1
            if has_range:
                self.range_requests += 1

    def acquire(self) -> bool:
        deadline = time.monotonic() + self.connection_wait_timeout
        with self.lock:
            while self.active_connections >= self.max_connections:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.rejected_connections += 1
                    return False
                self.lock.wait(remaining)
            self.active_connections += 1
            if self.active_connections > self.max_active_connections:
                self.max_active_connections = self.active_connections
            return True

    def release(self) -> None:
        with self.lock:
            self.active_connections = max(0, self.active_connections - 1)
            self.lock.notify_all()

    def record_bytes(self, count: int) -> None:
        now = time.monotonic()
        with self.lock:
            self.bytes_served += count
            self._chunk_events.append((now, count))

    def recent_speed_mib_s(self, window: float = 0.4) -> float:
        """Delivery rate over the most recent window (MiB/s), for live display."""
        window = max(0.05, float(window))
        now = time.monotonic()
        cutoff = now - window
        with self.lock:
            recent = [
                (when, count)
                for when, count in self._chunk_events
                if when >= cutoff
            ]
        if not recent:
            return 0.0
        total = sum(count for _when, count in recent)
        # Keep the first samples from overshooting while the throttle warms up.
        span = max(min(0.15, window), min(window, now - recent[0][0]))
        return total / span / (1024 * 1024)

    def record_aborted(self) -> None:
        with self.lock:
            self.aborted_requests += 1

    def schedule_chunk(self, size: int) -> float:
        with self.lock:
            now = time.monotonic()
            start_at = max(self._next_slot, now)
            self._next_slot = start_at + (size / self.throttle_bps)
            return max(0.0, start_at - now)

    def record_throttle(self, chunk_bytes: int, wait_seconds: float) -> None:
        if wait_seconds < 0.0005 or self.throttle_bps <= 0:
            return
        with self.lock:
            self.throttle_events += 1
            # Aggregate pacing equivalent for this throttled chunk. Summing
            # per-handler sleeps would double-count overlapping waits.
            self.throttle_seconds += chunk_bytes / self.throttle_bps

    def baseline(self) -> ServerBaseline:
        with self.lock:
            self.max_active_connections = self.active_connections
            self._chunk_events.clear()
            return ServerBaseline(
                requests=self.requests,
                bytes_served=self.bytes_served,
                range_requests=self.range_requests,
                rejected_connections=self.rejected_connections,
                aborted_requests=self.aborted_requests,
                throttle_events=self.throttle_events,
                throttle_seconds=self.throttle_seconds,
            )

    def trial_stats(self, baseline: ServerBaseline) -> TrialServerStats:
        with self.lock:
            events = list(self._chunk_events)
            return TrialServerStats(
                requests=max(0, self.requests - baseline.requests),
                bytes_served=max(0, self.bytes_served - baseline.bytes_served),
                range_requests=max(0, self.range_requests - baseline.range_requests),
                rejected_connections=max(
                    0, self.rejected_connections - baseline.rejected_connections
                ),
                aborted_requests=max(0, self.aborted_requests - baseline.aborted_requests),
                throttle_events=max(0, self.throttle_events - baseline.throttle_events),
                throttle_seconds=max(
                    0.0, self.throttle_seconds - baseline.throttle_seconds
                ),
                max_active_connections=self.max_active_connections,
                active_connections=self.active_connections,
                peak_window_speed_mib_s=_peak_window_speed_mib_s(events),
            )


def _parse_range(value: str | None, size: int) -> tuple[int, int] | None | str:
    """Return (start, end), None when no range, or "invalid"."""
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    if not text.lower().startswith("bytes="):
        return "invalid"
    spec = text[6:].strip()
    if "," in spec or "-" not in spec:
        return "invalid"
    first, last = spec.split("-", 1)
    first = first.strip()
    last = last.strip()
    try:
        if first == "":
            if not last.isdigit():
                return "invalid"
            suffix = int(last)
            if suffix <= 0:
                return "invalid"
            start = max(0, size - suffix)
            return start, size - 1
        if not first.isdigit():
            return "invalid"
        start = int(first)
        if last == "":
            end = size - 1
        else:
            if not last.isdigit():
                return "invalid"
            end = int(last)
        if start >= size or end < start:
            return "invalid"
        return start, min(end, size - 1)
    except (ValueError, OverflowError):
        return "invalid"


def _peak_window_speed_mib_s(events: list[tuple[float, int]]) -> float:
    """Highest aggregate delivery rate over a short sliding window (MiB/s)."""
    if not events:
        return 0.0
    first_time = events[0][0]
    last_time = events[-1][0]
    total_duration = max(0.0, last_time - first_time)
    if total_duration <= PEAK_WINDOW_SECONDS:
        return sum(size for _when, size in events) / max(total_duration, 0.01) / (1024 * 1024)
    best_bytes = 0
    running = 0
    left = 0
    for right, (when, size) in enumerate(events):
        running += size
        cutoff = when - PEAK_WINDOW_SECONDS
        while left < right and events[left][0] < cutoff:
            running -= events[left][1]
            left += 1
        if running > best_bytes:
            best_bytes = running
    return best_bytes / PEAK_WINDOW_SECONDS / (1024 * 1024)


class _BenchmarkHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False
    request_queue_size = 32

    def __init__(self, address, handler, *, state: _ServerState):
        self.state = state
        super().__init__(address, handler)


class _BenchmarkHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "URLResolverBenchmark/1.0"
    sys_version = ""
    timeout = 4

    def log_message(self, fmt: str, *args: object) -> None:  # noqa: A003
        return

    def _send_plain(
        self,
        status: int,
        body: bytes = b"",
        *,
        extra: Sequence[tuple[str, str]] = (),
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        self.close_connection = True
        if self.command != "HEAD" and body:
            try:
                self.wfile.write(body)
            except OSError:
                pass

    def do_GET(self) -> None:  # noqa: N802
        self._serve(head=False)

    def do_HEAD(self) -> None:  # noqa: N802
        self._serve(head=True)

    def _serve(self, *, head: bool) -> None:
        state: _ServerState = self.server.state  # type: ignore[attr-defined]
        path = urlsplit(self.path).path
        if path != state.url_path:
            self._send_plain(404, b"Not found\n")
            return
        range_header = self.headers.get("Range")
        state.record_request(bool(range_header and range_header.strip()))
        if not state.acquire():
            self._send_plain(
                503,
                b"Benchmark connection limit reached\n",
                extra=(("Retry-After", "1"),),
            )
            return
        try:
            parsed_range = _parse_range(range_header, state.file_size)
            if parsed_range == "invalid":
                self._send_plain(
                    416,
                    b"",
                    extra=(("Content-Range", f"bytes */{state.file_size}"),),
                )
                return
            if parsed_range is None:
                start, end, status = 0, state.file_size - 1, 200
            else:
                start, end = parsed_range
                status = 206
            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            self.send_header(
                "Content-Disposition", f'attachment; filename="{state.filename}"'
            )
            self.send_header("ETag", state.etag)
            self.send_header("Last-Modified", state.last_modified)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            if status == 206:
                self.send_header(
                    "Content-Range", f"bytes {start}-{end}/{state.file_size}"
                )
            self.end_headers()
            self.close_connection = True
            if head:
                return
            self._stream(state, start, length)
        finally:
            state.release()

    def _stream(self, state: _ServerState, start: int, length: int) -> None:
        remaining = length
        try:
            with state.file_path.open("rb") as handle:
                handle.seek(start)
                while remaining > 0:
                    chunk = handle.read(min(BLOCK_SIZE, remaining))
                    if not chunk:
                        state.record_aborted()
                        return
                    if state.throttle_bps > 0:
                        wait = state.schedule_chunk(len(chunk))
                        if wait > 0:
                            time.sleep(wait)
                            state.record_throttle(len(chunk), wait)
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
                        state.record_aborted()
                        return
                    state.record_bytes(len(chunk))
                    remaining -= len(chunk)
        except OSError:
            state.record_aborted()
            return


class BenchmarkServer:
    """Managed loopback HTTP server serving one generated test file."""

    def __init__(
        self,
        test_file: str | os.PathLike[str],
        *,
        filename: str,
        sha256: str,
        size_bytes: int,
        throttle_bps: int = 0,
        max_connections: int = 4,
        connection_wait_timeout: float = 2.0,
    ):
        path = Path(test_file).resolve()
        if not path.is_file() or path.stat().st_size != size_bytes:
            raise ValueError("The benchmark test file is missing or has the wrong size.")
        if not filename or any(ch in filename for ch in '/\\\r\n\t"'):
            raise ValueError("The benchmark filename is not valid.")
        if (
            isinstance(max_connections, bool)
            or not isinstance(max_connections, int)
            or not 1 <= max_connections <= 16
        ):
            raise ValueError("Maximum benchmark connections must be between 1 and 16.")
        if (
            isinstance(throttle_bps, bool)
            or not isinstance(throttle_bps, int)
            or not 0 <= throttle_bps <= MAX_THROTTLE_BPS
        ):
            raise ValueError("The server throttle is outside the supported range.")
        self.state = _ServerState(
            file_path=path,
            filename=filename,
            file_size=size_bytes,
            sha256=sha256,
            throttle_bps=throttle_bps,
            max_connections=max_connections,
            connection_wait_timeout=max(0.05, float(connection_wait_timeout)),
        )
        self._httpd: _BenchmarkHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url = ""
        self.port: int | None = None

    def start(self) -> "BenchmarkServer":
        if self._httpd is not None:
            return self
        httpd = _BenchmarkHTTPServer(("127.0.0.1", 0), _BenchmarkHandler, state=self.state)
        thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
            name="ulr-benchmark-server",
        )
        thread.start()
        self._httpd = httpd
        self._thread = thread
        port = int(httpd.server_address[1])
        self.port = port
        self.url = f"http://127.0.0.1:{port}{self.state.url_path}"
        return self

    def baseline(self) -> ServerBaseline:
        return self.state.baseline()

    def trial_stats(self, baseline: ServerBaseline) -> TrialServerStats:
        return self.state.trial_stats(baseline)

    def live_speed_mib_s(self, window: float = 0.4) -> float:
        return self.state.recent_speed_mib_s(window)

    def wait_for_no_active(self, timeout: float = 2.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.state.active_connections == 0:
                return True
            time.sleep(0.02)
        return self.state.active_connections == 0

    def close(self) -> None:
        httpd = self._httpd
        thread = self._thread
        self._httpd = None
        self._thread = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=3)

    def __enter__(self) -> "BenchmarkServer":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
