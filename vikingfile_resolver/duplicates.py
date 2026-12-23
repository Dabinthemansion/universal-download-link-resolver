"""Duplicate detection helpers for queue URLs and completed files."""

from __future__ import annotations

import hashlib
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .models import ResolverError
from .queue_models import HistoryEntry, QueueItem, format_size, format_time
from .resolver import normalize_url

HISTORY_HASH_LIMIT_BYTES = 128 * 1024 * 1024
HASH_CHUNK_BYTES = 1024 * 1024

DUPLICATE_LABELS = {
    "batch": "Duplicate in list",
    "queued": "In queue",
    "downloaded-url": "Downloaded before",
    "downloaded-file": "Previous file",
}


def url_fingerprint(url: str) -> str:
    """Return a stable SHA-256 fingerprint of a normalized URL."""
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        normalized = normalize_url(text)
    except ResolverError:
        normalized = text
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def guess_filename(url: str) -> str:
    """Return the last URL path segment for a filename hint, if any."""
    try:
        path = urllib.parse.urlsplit(str(url or "")).path
    except ValueError:
        return ""
    name = urllib.parse.unquote(path.rsplit("/", 1)[-1]).strip()
    if not name or len(name) > 220:
        return ""
    return name


def hash_file_sha256(
    path: str | Path | None,
    *,
    max_bytes: int = HISTORY_HASH_LIMIT_BYTES,
) -> str | None:
    """Hash a file with SHA-256 when it exists and is within the size cap."""
    if not path:
        return None
    file_path = Path(path)
    try:
        stat_result = file_path.stat()
    except OSError:
        return None
    if not file_path.is_file() or stat_result.st_size > max_bytes:
        return None
    digest = hashlib.sha256()
    try:
        with file_path.open("rb") as handle:
            while True:
                chunk = handle.read(HASH_CHUNK_BYTES)
                if not chunk:
                    break
                digest.update(chunk)
    except OSError:
        return None
    return digest.hexdigest()


@dataclass(frozen=True)
class DuplicateFinding:
    kind: str
    url: str
    message: str
    line: int = 0
    existing_id: str = ""
    filename: str = ""
    size_bytes: int | None = None
    output_path: str = ""
    hash_value: str = ""
    skip: bool = True

    @property
    def label(self) -> str:
        return DUPLICATE_LABELS.get(self.kind, "Duplicate")


@dataclass(frozen=True)
class DuplicateReport:
    checked: int
    unique: int
    findings: tuple[DuplicateFinding, ...] = ()

    @property
    def skipped(self) -> tuple[DuplicateFinding, ...]:
        return tuple(finding for finding in self.findings if finding.skip)

    @property
    def flagged(self) -> tuple[DuplicateFinding, ...]:
        return tuple(finding for finding in self.findings if not finding.skip)

    @property
    def duplicate_count(self) -> int:
        return len(self.skipped)

    @property
    def flagged_count(self) -> int:
        return len(self.flagged)

def find_duplicates(
    urls: Sequence[str],
    *,
    queue_items: Sequence[QueueItem] = (),
    history: Sequence[HistoryEntry] = (),
) -> DuplicateReport:
    """Compare validated URLs with each other, the queue and completed history.

    * ``batch``: repeated URL inside this input. Skipped by the queue add.
    * ``queued``: URL already in the current queue. Skipped by the queue add.
    * ``downloaded-url``: URL fingerprint matches a completed history entry.
      Skipped by the queue add.
    * ``downloaded-file``: the URL path name matches a completed history file
      that still exists. The link is added with a note; the hash is compared
      after download when available.
    """
    queue_lookup: dict[str, QueueItem] = {}
    for item in queue_items:
        for candidate in (item.original_url, item.resolved_url):
            fingerprint = url_fingerprint(candidate)
            if fingerprint and fingerprint not in queue_lookup:
                queue_lookup[fingerprint] = item

    history_lookup: dict[str, HistoryEntry] = {}
    file_lookup: dict[str, HistoryEntry] = {}
    for entry in history:
        if entry.status != "Completed":
            continue
        fingerprint = entry.url_hash or ""
        if fingerprint and fingerprint not in history_lookup:
            history_lookup[fingerprint] = entry
        filename = (entry.filename or "").strip().casefold()
        if not filename or filename in file_lookup or not entry.output_path:
            continue
        try:
            if Path(entry.output_path).is_file():
                file_lookup[filename] = entry
        except OSError:
            continue

    seen: dict[str, int] = {}
    findings: list[DuplicateFinding] = []
    unique = 0
    for index, url in enumerate(urls, start=1):
        fingerprint = url_fingerprint(url)
        if not fingerprint:
            continue
        if fingerprint in seen:
            findings.append(
                DuplicateFinding(
                    kind="batch",
                    url=url,
                    line=index,
                    message=f"Duplicate of line {seen[fingerprint]} in this list.",
                    skip=True,
                )
            )
            continue
        seen[fingerprint] = index
        unique += 1
        previous = history_lookup.get(fingerprint)
        if previous is not None:
            findings.append(
                DuplicateFinding(
                    kind="downloaded-url",
                    url=url,
                    line=index,
                    existing_id=previous.id,
                    filename=previous.filename,
                    size_bytes=previous.size_bytes,
                    output_path=previous.output_path,
                    hash_value=previous.sha256,
                    message=(
                        f"This link was downloaded before as “{previous.filename}” "
                        f"({format_time(previous.finished_at)})."
                    ),
                    skip=True,
                )
            )
            continue
        existing = queue_lookup.get(fingerprint)
        if existing is not None:
            findings.append(
                DuplicateFinding(
                    kind="queued",
                    url=url,
                    line=index,
                    existing_id=existing.id,
                    filename=existing.filename or existing.name,
                    output_path=existing.output_path,
                    message=(
                        f"Already in the download queue: “{existing.name}” "
                        f"({existing.status})."
                    ),
                    skip=True,
                )
            )
            continue
        hint_name = guess_filename(url).casefold()
        previous_file = file_lookup.get(hint_name) if hint_name else None
        if previous_file is not None:
            size_text = format_size(previous_file.size_bytes)
            hash_text = (
                "A saved SHA-256 is available for comparison after download."
                if previous_file.sha256
                else "No saved hash is available for the earlier file."
            )
            findings.append(
                DuplicateFinding(
                    kind="downloaded-file",
                    url=url,
                    line=index,
                    existing_id=previous_file.id,
                    filename=previous_file.filename,
                    size_bytes=previous_file.size_bytes,
                    output_path=previous_file.output_path,
                    hash_value=previous_file.sha256,
                    message=(
                        f"Possible previously downloaded file: “{previous_file.filename}” "
                        f"({size_text}, {format_time(previous_file.finished_at)}). "
                        f"{hash_text} A new download gets a unique file name."
                    ),
                    skip=False,
                )
            )
    return DuplicateReport(checked=len(urls), unique=unique, findings=tuple(findings))


def duplicate_hash_counts(history: Sequence[HistoryEntry]) -> dict[str, int]:
    """Count completed history entries that share each saved SHA-256."""
    counts: dict[str, int] = {}
    for entry in history:
        if entry.status == "Completed" and entry.sha256:
            counts[entry.sha256] = counts.get(entry.sha256, 0) + 1
    return counts


__all__ = [
    "DUPLICATE_LABELS",
    "DuplicateFinding",
    "DuplicateReport",
    "HASH_CHUNK_BYTES",
    "HISTORY_HASH_LIMIT_BYTES",
    "duplicate_hash_counts",
    "find_duplicates",
    "guess_filename",
    "hash_file_sha256",
    "url_fingerprint",
]
