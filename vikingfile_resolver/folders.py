"""Helpers for shared folder listings.

Providers build a ``FolderListing`` for shared folder or list links. These
helpers turn a listing into queue items, Batch Inspector links and display
text, and they hold the shared folder API reply handling: JSON decode, status
mapping, error text, the page walker and the folder limits. The page walker
calls only the request callback that a provider supplies; nothing here makes
network requests.
"""

from __future__ import annotations

import re
import urllib.parse
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

from .models import (
    ContentKind,
    FolderEntry,
    FolderListing,
    ResolveResult,
    ResolveState,
    ResolverError,
)

# Hard limits keep one folder link from flooding the window, the queue or a
# provider API. Providers stop at these limits and mark the listing truncated.
MAX_FOLDER_FILES = 500
MAX_FOLDER_VISITS = 50
MAX_FOLDER_DEPTH = 8
MAX_FOLDER_PAGES = 20

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def clean_relative_path(value: object, *, max_length: int = 400) -> str:
    """Return a safe folder path inside a shared folder, without edge slashes."""
    if not isinstance(value, str):
        return ""
    parts: list[str] = []
    for raw in value.replace("\\", "/").split("/"):
        piece = _CONTROL_RE.sub("", raw).strip()
        if not piece or piece in (".", ".."):
            continue
        parts.append(piece[:120])
        if len(parts) >= 12:
            break
    return "/".join(parts)[:max_length].rstrip("/")


def folder_queue_entries(listing: FolderListing) -> list[FolderEntry]:
    """Return the entries that have a link the app can add to the queue."""
    return [entry for entry in listing.entries if entry.url]


def folder_batch_links(listing: FolderListing) -> list[str]:
    """Return the links that the Batch Link Inspector can check and resolve."""
    return [entry.url for entry in listing.entries if entry.url and not entry.direct]


def folder_listing_text(listing: FolderListing) -> str:
    """Return the file list shown under the result card."""
    if not listing.entries:
        return "This folder has no files that can be listed."
    lines: list[str] = []
    for entry in listing.entries:
        size = (
            _size_text(entry.size_bytes)
            if entry.size_bytes is not None
            else "size unknown"
        )
        lines.append(f"{entry.display_path}  ·  {size}")
    if listing.truncated:
        lines.append(f"... stopped after {len(listing.entries)} files (listing limit).")
    if listing.skipped:
        lines.append(f"... and {listing.skipped} skipped item(s).")
    return "\n".join(lines)


def _size_text(size_bytes: int) -> str:
    from .resolver import format_bytes

    return format_bytes(size_bytes)


def folder_entry_result(
    listing: FolderListing, entry: FolderEntry, *, provider_name: str = ""
) -> ResolveResult:
    """Build a ready file result for a direct (already finished) folder entry."""
    host = (urllib.parse.urlsplit(entry.url).hostname or "").lower()
    note = "File link came from a shared folder listing."
    return ResolveResult(
        input_url=entry.url,
        final_url=entry.url,
        status=0,
        reason="Folder listing",
        kind=ContentKind.FILE,
        state=ResolveState.READY,
        filename=entry.name,
        size_bytes=entry.size_bytes,
        size_display=(
            _size_text(entry.size_bytes) if entry.size_bytes is not None else None
        ),
        content_type=entry.content_type,
        message=note,
        provider_name=provider_name or listing.name or host or "Shared folder",
        host=host,
        notes=[note],
    )


@dataclass(frozen=True)
class FolderAddReport:
    """Result of adding all files from one folder listing to the queue."""

    added: int
    total: int
    skipped: int
    flagged: int
    problems: tuple[str, ...]
    message: str


def add_folder_to_queue(
    engine: object,
    listing: FolderListing,
    *,
    manager_id: str | None = None,
    priority: str = "Normal",
    provider_name: str = "",
) -> FolderAddReport:
    """Add every addable file from *listing* to the download queue.

    Share links go through the queue's normal link resolver. Direct entries
    (temporary OneDrive download links) are queued as ready files so the queue
    does not resolve them a second time.
    """
    addable = folder_queue_entries(listing)
    link_entries = [entry for entry in addable if not entry.direct]
    direct_entries = [entry for entry in addable if entry.direct]
    total = len(addable)
    added = 0
    skipped = 0
    flagged = 0
    problems: list[str] = []

    if link_entries:
        try:
            report = engine.add_links_with_report(
                [entry.url for entry in link_entries],
                manager_id=manager_id,
                priority=priority,
            )
        except Exception as exc:  # noqa: BLE001 - shown as a plain message
            message = str(
                getattr(exc, "message", "")
                or "Could not add the folder links to the queue."
            )
            hint = str(getattr(exc, "hint", "") or "")
            problems.append(message + ((" " + hint) if hint else ""))
        else:
            added += len(report.added)
            skipped += int(report.skipped_count)
            flagged += int(report.flagged_count)

    for entry in direct_entries:
        try:
            engine.add_resolved(
                folder_entry_result(listing, entry, provider_name=provider_name),
                manager_id=manager_id,
                priority=priority,
            )
        except Exception as exc:  # noqa: BLE001 - one bad entry must not stop the rest
            code = str(getattr(exc, "code", "") or "")
            message = str(
                getattr(exc, "message", "") or "Could not add this file to the queue."
            )
            if code == "duplicate":
                skipped += 1
            else:
                problems.append(f"{entry.name}: {message}")
        else:
            added += 1

    if total == 0:
        message = "This folder has no files that can be added to the queue."
    elif added == 0 and problems and not skipped:
        message = "No files were added. " + problems[0]
    else:
        message = f"Added {added} of {total} file(s) to the queue."
        if skipped:
            message += f" {skipped} duplicate(s) skipped."
        if problems:
            message += f" {len(problems)} file(s) could not be added: {problems[0]}"
        if added:
            message += " Open Download Queue to view them."
    return FolderAddReport(
        added=added,
        total=total,
        skipped=skipped,
        flagged=flagged,
        problems=tuple(problems),
        message=message,
    )


# --- Folder API replies ---------------------------------------------------

_API_ERROR_HINT = "Try again later. If it keeps failing, open the link in your browser."


def folder_json(response: object, *, ignore_failed_body: bool = True) -> object:
    """Read the JSON body of a folder API reply.

    If the body cannot be read and *ignore_failed_body* is true, a reply with
    a status other than 200 counts as empty; a 200 reply always raises.
    """
    if not getattr(response, "body", None):
        return None
    try:
        return response.json()
    except ResolverError:
        if ignore_failed_body and int(getattr(response, "status", 0) or 0) != 200:
            return None
        raise


def folder_bad_reply(service: str, api_name: str) -> ResolverError:
    """Return the error for a folder API reply with an unexpected shape."""
    return ResolverError(
        f"{service} returned an unexpected folder reply.",
        hint=f"Try again in a moment. The {api_name} may have changed.",
        code="provider_bad_reply",
    )


def folder_not_found(service: str, noun: str, *, hint: str) -> ResolverError:
    """Return the error for a folder or list that the host cannot find."""
    return ResolverError(
        f"{service} says this {noun} was not found.",
        hint=hint,
        code="provider_not_found",
    )


def folder_rate_limited(service: str) -> ResolverError:
    """Return the error for a folder API rate limit."""
    return ResolverError(
        f"{service} is limiting requests right now.",
        hint="Wait a minute, then try again.",
        code="rate_limited",
    )


def folder_server_error(service: str, status: int) -> ResolverError:
    """Return the error for a folder API server error."""
    return ResolverError(
        f"{service} returned a server error (HTTP {status}).",
        hint="Try again in a moment.",
        code="provider_error",
    )


def folder_api_error(
    service: str, status: int, *, hint: str = _API_ERROR_HINT
) -> ResolverError:
    """Return the error for any other folder API failure."""
    return ResolverError(
        f"{service} returned an API error (HTTP {status}).",
        hint=hint,
        code="provider_error",
    )


@dataclass(frozen=True)
class FolderApi:
    """Names and wording for the folder API errors of one provider."""

    service: str
    api_name: str
    noun: str = "folder"
    not_found_hint: str = ""


def folder_api_failure(
    response: object,
    payload: object,
    api: FolderApi,
    *,
    auth: Callable[[int], ResolveResult | None] | None = None,
) -> ResolveResult | None:
    """Map a folder API reply to None (HTTP 200), an action result, or an error.

    ``auth`` may turn a status into a ``ResolveResult`` for **Action needed**
    (for example HTTP 401). Every other status maps to one shared error class
    so all providers use the same text.
    """
    status = int(getattr(response, "status", 0) or 0)
    if status == 200:
        if not isinstance(payload, dict):
            raise folder_bad_reply(api.service, api.api_name)
        return None
    if auth is not None:
        handled = auth(status)
        if handled is not None:
            return handled
    if status == 404:
        raise folder_not_found(api.service, api.noun, hint=api.not_found_hint)
    if status == 429:
        raise folder_rate_limited(api.service)
    if status >= 500:
        raise folder_server_error(api.service, status)
    raise folder_api_error(api.service, status)


# --- Folder page walker ---------------------------------------------------


@dataclass
class FolderWalk:
    """State of one folder walk: entries, skipped items and limits.

    The page walker and the provider item readers share this object, so the
    folder limits have one owner. ``path`` and ``depth`` describe the folder
    that is being read now.
    """

    entries: list[FolderEntry] = field(default_factory=list)
    skipped: int = 0
    truncated: bool = False
    last_status: int = 200
    path: str = ""
    depth: int = 0
    _pending: deque[tuple[object, str, int]] = field(
        default_factory=deque, init=False, repr=False
    )
    _visited: set[object] = field(default_factory=set, init=False, repr=False)

    def start(self, payload: object) -> None:
        """Queue the first folder to visit."""
        self._pending.append((payload, "", 0))

    def skip(self) -> None:
        """Count one item that cannot be used."""
        self.skipped += 1

    def add_folder(self, payload: object, path: str) -> None:
        """Queue a subfolder when the depth and visit limits allow it."""
        if self.depth + 1 <= MAX_FOLDER_DEPTH and (
            len(self._visited) + len(self._pending) < MAX_FOLDER_VISITS
        ):
            self._pending.append((payload, path, self.depth + 1))
        else:
            self.truncated = True

    def add_file(self, entry: FolderEntry) -> bool:
        """Add one file entry; return False when the file limit is hit."""
        if len(self.entries) >= MAX_FOLDER_FILES:
            self.truncated = True
            return False
        self.entries.append(entry)
        return True


def walk_folder_pages(
    walk: FolderWalk,
    *,
    api: FolderApi,
    items_key: str,
    root: object,
    fetch_page: Callable[[object, str | None], object],
    node_key: Callable[[object], object],
    read_item: Callable[[object, object, FolderWalk], bool],
    next_cursor: Callable[[dict], str | None],
    auth: Callable[[int], ResolveResult | None] | None = None,
) -> ResolveResult | None:
    """Walk a folder and its subfolders breadth first, page by page.

    ``fetch_page(node, cursor)`` makes one folder API request and returns its
    response. ``next_cursor(payload)`` returns the cursor for the next page,
    or None on the last page. ``read_item(item, node, walk)`` reads one item
    and returns True to stop reading the current page. The walker owns the
    folder limits (files, visits, depth and pages per folder) and the status
    mapping. It returns a ``ResolveResult`` when the provider needs the user
    to act, or None when the walk is complete.
    """
    walk.start(root)
    while walk._pending and not walk.truncated:
        node, path, depth = walk._pending.popleft()
        key = node_key(node)
        if key in walk._visited:
            continue
        walk._visited.add(key)
        walk.path = path
        walk.depth = depth
        cursor: str | None = None
        pages = 0
        while True:
            response = fetch_page(node, cursor)
            walk.last_status = int(getattr(response, "status", 0) or 0)
            payload = folder_json(response)
            failure = folder_api_failure(response, payload, api, auth=auth)
            if failure is not None:
                return failure
            assert isinstance(payload, dict)
            items = payload.get(items_key)
            if not isinstance(items, list):
                raise folder_bad_reply(api.service, api.api_name)
            for item in items:
                if read_item(item, node, walk):
                    break
            if walk.truncated:
                break
            cursor = next_cursor(payload)
            if cursor is None:
                break
            pages += 1
            if pages >= MAX_FOLDER_PAGES:
                walk.truncated = True
                break
    return None
