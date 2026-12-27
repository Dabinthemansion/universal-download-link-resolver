"""Data types shared by the resolver, the UI and the tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class ContentKind(str, Enum):
    """What the server actually returned."""

    FILE = "file"
    WEBPAGE = "webpage"
    OTHER = "other"
    FOLDER = "folder"


class ResolveState(str, Enum):
    """How useful the result is to the user."""

    READY = "ready"
    NEEDS_ACTION = "needs_action"
    FAILED = "failed"


@dataclass(frozen=True)
class RedirectHop:
    """One HTTP redirect in the chain."""

    status: int
    from_url: str
    to_url: str


@dataclass(frozen=True)
class FolderEntry:
    """One file inside a shared folder or list.

    ``url`` is the link that the app uses to queue or inspect the file. It is
    empty when the host provides no usable per-file link. ``direct`` is True
    when ``url`` is already a finished download link (for example a temporary
    OneDrive download URL) instead of a share link that needs resolving.
    """

    name: str
    url: str = ""
    size_bytes: int | None = None
    content_type: str | None = None
    path: str = ""
    direct: bool = False

    @property
    def display_path(self) -> str:
        """Return the file name with its folder path inside the shared folder."""
        return f"{self.path}/{self.name}" if self.path else self.name


@dataclass(frozen=True)
class FolderListing:
    """What the app found inside a shared folder or list link."""

    name: str
    entries: tuple[FolderEntry, ...] = ()
    notes: tuple[str, ...] = ()
    skipped: int = 0
    truncated: bool = False

    @property
    def file_count(self) -> int:
        return len(self.entries)

    @property
    def total_bytes(self) -> int | None:
        """Return the combined size, or None when any file size is unknown."""
        if not self.entries:
            return None
        total = 0
        for entry in self.entries:
            if entry.size_bytes is None:
                return None
            total += entry.size_bytes
        return total

    @property
    def addable_count(self) -> int:
        """Return how many files have a link that the app can queue."""
        return sum(1 for entry in self.entries if entry.url)


class ResolverError(Exception):
    """A failure that has a user-facing message and an optional hint."""

    def __init__(self, message: str, *, hint: str | None = None, code: str = "resolve_error"):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.code = code


@dataclass
class ResolveResult:
    """Everything the app knows after resolving a link."""

    input_url: str
    final_url: str
    status: int
    reason: str = ""
    kind: ContentKind = ContentKind.OTHER
    state: ResolveState = ResolveState.FAILED
    filename: str | None = None
    size_bytes: int | None = None
    size_display: str | None = None
    content_type: str | None = None
    redirects: list[RedirectHop] = field(default_factory=list)
    message: str = ""
    hint: str | None = None
    signed_expiry: datetime | None = None
    vikingfile_page: bool = False
    session_label: str | None = None
    used_cookies: bool = False
    provider_name: str = "Other site"
    host: str = ""
    notes: list[str] = field(default_factory=list)
    folder: FolderListing | None = None

    @property
    def can_open_fdm(self) -> bool:
        """FDM may only be opened for a verified, actual file."""
        return self.state is ResolveState.READY and self.kind is ContentKind.FILE

    @property
    def can_copy(self) -> bool:
        return self.final_url.lower().startswith(("http://", "https://"))

    @property
    def download_status(self) -> str:
        """Short status for the result card, separate from the HTTP status."""
        if self.state is ResolveState.READY and self.kind is ContentKind.FILE:
            return "Ready - direct file"
        if self.state is ResolveState.READY and self.kind is ContentKind.FOLDER:
            count = self.folder.file_count if self.folder is not None else 0
            return f"Folder - {count} file" if count == 1 else f"Folder - {count} files"
        if self.state is ResolveState.NEEDS_ACTION:
            if self.kind is ContentKind.WEBPAGE:
                return "Action needed - web page"
            return "Action needed"
        if self.state is ResolveState.FAILED:
            return "Failed"
        return "Not a file"

    @property
    def status_text(self) -> str:
        if not self.status:
            return self.reason.strip() or "No HTTP status"
        return f"{self.status} {self.reason}".strip()
