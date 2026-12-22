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
