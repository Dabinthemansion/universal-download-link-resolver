"""Batch link inspection: validate, group, deduplicate and check metadata.

The inspector works on authorized HTTP(S) links only. Local validation and
provider detection make no network requests. Online metadata checks are
sequential, never repeat a duplicate link, and wait between requests to the
same host so a large batch does not flood a hosting provider.
"""

from __future__ import annotations

import logging
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Callable, Sequence

from .models import ContentKind, ResolveResult, ResolveState, ResolverError
from .providers import ProviderError, detect_provider
from .queue_models import format_size
from .resolver import Resolver, host_from_url, normalize_url

log = logging.getLogger(__name__)

MAX_BATCH_LINKS = 200
DEFAULT_PER_HOST_INTERVAL_SECONDS = 1.0
DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS = 5.0
WAIT_SLICE_SECONDS = 0.25

STATUS_VALID = "Valid"
STATUS_READY = "Ready"
STATUS_ACTION = "Action needed"
STATUS_UNAVAILABLE = "Unavailable"
STATUS_DUPLICATE = "Duplicate"
STATUS_UNSUPPORTED = "Unsupported"
STATUS_NOT_CHECKED = "Not checked"

class BatchInspectionError(Exception):
    """A user-facing batch input error."""

    def __init__(self, message: str, *, hint: str | None = None, code: str = "batch_error"):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.code = code


@dataclass(frozen=True)
class BatchProgress:
    """One progress update from a running inspection."""

    phase: str  # validating, start, waiting, checking, checked, done
    completed: int
    total: int
    current_line: int = 0
    host: str = ""
    message: str = ""
    cancelled: bool = False

    @property
    def fraction(self) -> float:
        if self.total <= 0:
            return 1.0 if self.phase == "done" else 0.0
        return max(0.0, min(1.0, self.completed / self.total))


@dataclass(frozen=True)
class BatchLink:
    """Final inspection facts for one pasted line."""

    line: int
    raw: str
    url: str
    provider_id: str
    provider_name: str
    host: str
    valid: bool
    status: str
    duplicate_of: int | None
    addable: bool
    filename: str
    size_bytes: int | None
    size_display: str
    content_type: str
    message: str
    hint: str
    checked: bool


@dataclass(frozen=True)
class BatchGroup:
    """Links grouped under one provider, in provider registry order."""

    provider_id: str
    provider_name: str
    links: tuple[BatchLink, ...]


@dataclass(frozen=True)
class BatchInspection:
    """Complete result of one batch inspection."""

    links: tuple[BatchLink, ...]
    groups: tuple[BatchGroup, ...]
    online: bool
    cancelled: bool
    skipped_count: int

    @property
    def total(self) -> int:
        return len(self.links)

    @property
    def status_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for link in self.links:
            counts[link.status] = counts.get(link.status, 0) + 1
        return counts

    @property
    def ready_count(self) -> int:
        return self.status_counts.get(STATUS_READY, 0)

    @property
    def action_count(self) -> int:
        return self.status_counts.get(STATUS_ACTION, 0)

    @property
    def unavailable_count(self) -> int:
        return self.status_counts.get(STATUS_UNAVAILABLE, 0)

    @property
    def duplicate_count(self) -> int:
        return self.status_counts.get(STATUS_DUPLICATE, 0)

    @property
    def unsupported_count(self) -> int:
        return self.status_counts.get(STATUS_UNSUPPORTED, 0)

    @property
    def valid_count(self) -> int:
        return self.status_counts.get(STATUS_VALID, 0)

    @property
    def not_checked_count(self) -> int:
        return self.status_counts.get(STATUS_NOT_CHECKED, 0)

    @property
    def addable_count(self) -> int:
        return sum(1 for link in self.links if link.addable)


class HostRateLimiter:
    """Keep a minimum delay between requests to the same host."""

    def __init__(
        self,
        per_host_interval: float = DEFAULT_PER_HOST_INTERVAL_SECONDS,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        interval = float(per_host_interval)
        self.per_host_interval = max(0.0, interval) if interval == interval else 0.0
        self._clock = clock
        self._sleep = sleep
        self._next_allowed: dict[str, float] = {}

    def wait(self, host: str, cancel_event: threading.Event | None = None) -> bool:
        """Wait until *host* is allowed again. Return False when cancelled."""
        key = (host or "").strip().casefold()
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return False
            now = self._clock()
            delay = max(0.0, self._next_allowed.get(key, 0.0) - now)
            if delay <= 0:
                break
            self._sleep(min(delay, WAIT_SLICE_SECONDS))
        if cancel_event is not None and cancel_event.is_set():
            return False
        self._next_allowed[key] = self._clock() + self.per_host_interval
        return True

    def penalize(self, host: str, seconds: float) -> None:
        """Delay the next request to *host* after a rate-limit reply."""
        key = (host or "").strip().casefold()
        delay = max(0.0, float(seconds))
        if delay <= 0:
            return
        self._next_allowed[key] = max(self._next_allowed.get(key, 0.0), self._clock() + delay)


@dataclass
class _Entry:
    line: int
    raw: str
    url: str = ""
    provider_id: str = "unsupported"
    provider_name: str = "Unsupported links"
    host: str = ""
    valid: bool = False
    status: str = STATUS_UNSUPPORTED
    duplicate_of: int | None = None
    addable: bool = False
    filename: str = ""
    size_bytes: int | None = None
    size_display: str = "—"
    content_type: str = "—"
    message: str = ""
    hint: str = ""
    checked: bool = False


def _split_input(text: str) -> tuple[list[tuple[int, str]], int]:
    if text is None:
        return [], 0
    candidates: list[tuple[int, str]] = []
    for line_no, raw_line in enumerate(str(text).lstrip("\ufeff").splitlines(), start=1):
        token = raw_line.strip()
        if token:
            candidates.append((line_no, token))
    skipped = max(0, len(candidates) - MAX_BATCH_LINKS)
    return candidates[:MAX_BATCH_LINKS], skipped


def _local_filename(url: str) -> str:
    try:
        path = urllib.parse.urlsplit(url).path
    except ValueError:
        return ""
    name = urllib.parse.unquote(path.rsplit("/", 1)[-1]).strip()
    if not name or len(name) > 200:
        return ""
    return name


def _provider_for(url: str) -> tuple[str, str, str]:
    """Return (provider_id, provider_name, error_message)."""
    try:
        provider = detect_provider(url)
    except ProviderError as exc:
        return "unsupported", "Unsupported links", exc.message or "A provider could not check this link."
    except Exception:
        log.debug("Batch provider detection failed", exc_info=True)
        return "unsupported", "Unsupported links", "A provider could not check this link."
    if provider is None:
        return "direct", "Other sites", ""
    return str(getattr(provider, "id", "") or "direct"), str(
        getattr(provider, "name", "") or "Other sites"
    ), ""


def _local_entries(text: str) -> tuple[list[_Entry], int]:
    candidates, skipped = _split_input(text)
    entries: list[_Entry] = []
    first_by_url: dict[str, _Entry] = {}
    for line_no, raw in candidates:
        entry = _Entry(line=line_no, raw=raw)
        entries.append(entry)
        if any(ch.isspace() for ch in raw):
            entry.message = "Paste one link per line."
            entry.hint = "Remove extra text and spaces on that line, then inspect again."
            continue
        try:
            normalized = normalize_url(raw)
        except ResolverError as exc:
            entry.message = exc.message
            entry.hint = exc.hint or ""
            continue
        normalized_host = host_from_url(normalized)
        if "." not in normalized_host and ":" not in normalized_host and normalized_host != "localhost":
            entry.message = "That link is not valid."
            entry.hint = "Use a full web link, such as https://example.com/file."
            continue
        entry.url = normalized
        entry.host = normalized_host
        provider_id, provider_name, provider_error = _provider_for(normalized)
        if provider_error:
            entry.message = provider_error
            entry.hint = "Try the link in Link Resolver, or check the site name."
            continue
        entry.provider_id = provider_id
        entry.provider_name = provider_name
        entry.valid = True
        entry.filename = _local_filename(normalized)
        first = first_by_url.get(normalized)
        if first is not None:
            entry.status = STATUS_DUPLICATE
            entry.duplicate_of = first.line
            entry.message = f"Duplicate of line {first.line}. It is checked only once."
            continue
        first_by_url[normalized] = entry
        entry.status = STATUS_VALID
    return entries, skipped


def _looks_rate_limited(*parts: object) -> bool:
    text = " ".join(str(part or "") for part in parts).casefold()
    return any(
        marker in text
        for marker in (
            "rate_limit",
            "rate limit",
            "limiting requests",
            "too many requests",
            "429",
            "slow down",
            "throttl",
        )
    )


def _is_rate_limit(exc: Exception) -> bool:
    code = getattr(exc, "code", "") or getattr(exc, "kind", "")
    message = getattr(exc, "message", "")
    return _looks_rate_limited(code, message)


def _is_rate_limit_result(result: ResolveResult) -> bool:
    if result.state is ResolveState.READY:
        return False
    return _looks_rate_limited(result.message, result.hint)


def _add_cooldown_hint(entry: _Entry) -> None:
    note = "A short pause was added before the next request to this host."
    if note not in entry.hint:
        entry.hint = (entry.hint + " " + note).strip()

def _display_size(result: ResolveResult) -> tuple[int | None, str]:
    size = (
        result.size_bytes
        if isinstance(result.size_bytes, int)
        and not isinstance(result.size_bytes, bool)
        and result.size_bytes >= 0
        else None
    )
    if result.size_display:
        return size, result.size_display
    if size is not None:
        return size, format_size(size)
    return None, "—"


def _apply_result(entry: _Entry, result: ResolveResult) -> None:
    entry.checked = True
    entry.filename = result.filename or entry.filename
    entry.size_bytes, entry.size_display = _display_size(result)
    entry.content_type = result.content_type or "—"
    entry.message = result.message or ""
    entry.hint = result.hint or ""
    if result.state is ResolveState.READY and result.kind is ContentKind.FILE:
        entry.status = STATUS_READY
        entry.addable = True
        entry.message = entry.message or "Direct file link ready."
    elif result.state is ResolveState.NEEDS_ACTION:
        entry.status = STATUS_ACTION
        entry.addable = False
        entry.message = entry.message or "This link needs a browser step or an account token."
    else:
        entry.status = STATUS_UNAVAILABLE
        entry.addable = False
        entry.message = entry.message or "The server did not return a downloadable file."


def _apply_error(entry: _Entry, exc: Exception) -> None:
    entry.checked = True
    entry.addable = False
    if isinstance(exc, ResolverError):
        entry.message = exc.message or "Could not inspect this link."
        entry.hint = exc.hint or ""
        code = str(getattr(exc, "code", "") or "").casefold()
        if code in {"empty_url", "unsupported_scheme", "url_credentials", "bad_url"}:
            entry.status = STATUS_UNSUPPORTED
            entry.valid = False
        else:
            entry.status = STATUS_UNAVAILABLE
        return
    entry.status = STATUS_UNAVAILABLE
    entry.message = "Could not inspect this link."
    entry.hint = "Try again later, or use Link Resolver for this link."


def _provider_order() -> dict[str, int]:
    try:
        from .providers import providers

        return {provider.id: index for index, provider in enumerate(providers())}
    except Exception:
        return {}


def _freeze_entries(entries: Sequence[_Entry]) -> tuple[BatchLink, ...]:
    return tuple(
        BatchLink(
            line=entry.line,
            raw=entry.raw,
            url=entry.url,
            provider_id=entry.provider_id,
            provider_name=entry.provider_name,
            host=entry.host,
            valid=entry.valid,
            status=entry.status,
            duplicate_of=entry.duplicate_of,
            addable=entry.addable,
            filename=entry.filename,
            size_bytes=entry.size_bytes,
            size_display=entry.size_display,
            content_type=entry.content_type,
            message=entry.message,
            hint=entry.hint,
            checked=entry.checked,
        )
        for entry in entries
    )


def _build_groups(links: Sequence[BatchLink]) -> tuple[BatchGroup, ...]:
    order = _provider_order()
    direct_order = len(order) + 1
    unsupported_order = len(order) + 2

    def sort_key(provider_id: str) -> tuple[int, str]:
        if provider_id == "unsupported":
            return unsupported_order, provider_id
        if provider_id == "direct":
            return direct_order, provider_id
        return order.get(provider_id, len(order)), provider_id

    grouped: dict[str, list[BatchLink]] = {}
    names: dict[str, str] = {}
    for link in links:
        grouped.setdefault(link.provider_id, []).append(link)
        names[link.provider_id] = link.provider_name
    groups: list[BatchGroup] = []
    for provider_id in sorted(grouped, key=sort_key):
        groups.append(
            BatchGroup(
                provider_id=provider_id,
                provider_name=names[provider_id],
                links=tuple(grouped[provider_id]),
            )
        )
    return tuple(groups)


def inspect_batch(
    text: str,
    *,
    online: bool = True,
    resolver_factory: Callable[[], object] | None = None,
    progress: Callable[[BatchProgress], None] | None = None,
    cancel_event: threading.Event | None = None,
    per_host_interval: float = DEFAULT_PER_HOST_INTERVAL_SECONDS,
    rate_limit_cooldown: float = DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> BatchInspection:
    """Inspect a block of links and return grouped, de-duplicated results.

    Local validation always runs. When ``online`` is true, each unique valid
    link is resolved once through ``resolver_factory`` (one at a time), with a
    per-host delay and a longer wait after a rate-limit reply. No automatic
    retries are made. ``cancel_event`` stops the run at the next safe point.
    """
    def emit(event: BatchProgress) -> None:
        if progress is not None:
            try:
                progress(event)
            except Exception:
                log.debug("Batch progress callback failed", exc_info=True)

    emit(
        BatchProgress(
            phase="validating",
            completed=0,
            total=0,
            message="Validating links and detecting providers locally...",
        )
    )
    entries, skipped = _local_entries(text)
    if not entries:
        raise BatchInspectionError(
            "Paste at least one link first.",
            hint="Paste one link per line, then select Inspect links.",
            code="empty_batch",
        )

    unique_entries = [
        entry for entry in entries if entry.valid and entry.duplicate_of is None
    ]
    total_checks = len(unique_entries) if online else 0
    cancelled = False
    if not online:
        for entry in unique_entries:
            entry.status = STATUS_VALID
            entry.addable = True
            entry.message = "Valid link. Online metadata check was skipped."
            entry.checked = False
        emit(
            BatchProgress(
                phase="done",
                completed=0,
                total=0,
                message=f"Validated {len(entries)} link(s) locally.",
            )
        )
        links = _freeze_entries(entries)
        return BatchInspection(
            links=links,
            groups=_build_groups(links),
            online=False,
            cancelled=False,
            skipped_count=skipped,
        )

    emit(
        BatchProgress(
            phase="start",
            completed=0,
            total=total_checks,
            message=(
                f"Inspecting {len(entries)} link(s). "
                f"{total_checks} unique link(s) need an online check."
            ),
        )
    )

    if unique_entries:
        try:
            resolver = (
                resolver_factory()
                if resolver_factory is not None
                else Resolver()
            )
        except Exception:
            log.debug("Batch resolver could not be created", exc_info=True)
            resolver = None
        limiter = HostRateLimiter(
            per_host_interval, clock=clock, sleep=sleep
        )
        completed = 0
        for entry in unique_entries:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            emit(
                BatchProgress(
                    phase="waiting",
                    completed=completed,
                    total=total_checks,
                    current_line=entry.line,
                    host=entry.host,
                    message=(
                        f"Next check: line {entry.line} · "
                        f"{entry.host or entry.provider_name}"
                    ),
                )
            )
            if not limiter.wait(entry.host, cancel_event):
                cancelled = True
                break
            emit(
                BatchProgress(
                    phase="checking",
                    completed=completed,
                    total=total_checks,
                    current_line=entry.line,
                    host=entry.host,
                    message=f"Checking line {entry.line} · {entry.host or entry.provider_name}",
                )
            )
            if resolver is None:
                entry.status = STATUS_UNAVAILABLE
                entry.checked = True
                entry.addable = False
                entry.message = "Online inspection could not start."
                entry.hint = "Turn off the online check to validate links locally only."
            else:
                try:
                    result = resolver.resolve(entry.url)  # type: ignore[attr-defined]
                    if isinstance(result, ResolveResult):
                        _apply_result(entry, result)
                        if _is_rate_limit_result(result):
                            limiter.penalize(entry.host, rate_limit_cooldown)
                            _add_cooldown_hint(entry)
                    else:
                        entry.status = STATUS_UNAVAILABLE
                        entry.checked = True
                        entry.addable = False
                        entry.message = "The resolver returned an invalid result."
                except Exception as exc:
                    _apply_error(entry, exc)
                    if _is_rate_limit(exc):
                        limiter.penalize(entry.host, rate_limit_cooldown)
                        _add_cooldown_hint(entry)
            completed += 1
            emit(
                BatchProgress(
                    phase="checked",
                    completed=completed,
                    total=total_checks,
                    current_line=entry.line,
                    host=entry.host,
                    message=f"Checked line {entry.line}: {entry.status}.",
                )
            )
        if cancelled or (cancel_event is not None and cancel_event.is_set()):
            cancelled = True
            for entry in unique_entries:
                if not entry.checked:
                    entry.status = STATUS_NOT_CHECKED
                    entry.addable = False
                    entry.message = "Inspection stopped before this link was checked."
                    entry.hint = "Select Inspect links to try again."
        final_message = (
            f"Inspection stopped after {completed} of {total_checks} online check(s)."
            if cancelled
            else f"Inspection complete. Checked {completed} unique link(s)."
        )
    else:
        completed = 0
        final_message = "Inspection complete. No valid links needed an online check."

    links = _freeze_entries(entries)
    groups = _build_groups(links)
    emit(
        BatchProgress(
            phase="done",
            completed=completed,
            total=total_checks,
            message=final_message,
            cancelled=cancelled,
        )
    )
    return BatchInspection(
        links=links,
        groups=groups,
        online=True,
        cancelled=cancelled,
        skipped_count=skipped,
    )


__all__ = [
    "BatchGroup",
    "BatchInspection",
    "BatchInspectionError",
    "BatchLink",
    "BatchProgress",
    "DEFAULT_PER_HOST_INTERVAL_SECONDS",
    "DEFAULT_RATE_LIMIT_COOLDOWN_SECONDS",
    "HostRateLimiter",
    "MAX_BATCH_LINKS",
    "STATUS_ACTION",
    "STATUS_DUPLICATE",
    "STATUS_NOT_CHECKED",
    "STATUS_READY",
    "STATUS_UNAVAILABLE",
    "STATUS_UNSUPPORTED",
    "STATUS_VALID",
    "inspect_batch",
]
