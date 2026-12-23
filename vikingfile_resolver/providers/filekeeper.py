"""FileKeeper provider with a browser fallback.

FileKeeper documents a ``direct_link`` API call that uses a ``key`` query
parameter. The scope of that call for other users' public files and the lifetime
of the returned link were not verified. FileKeeper's docs also conflict about
whether public downloads use a countdown. This provider therefore detects
FileKeeper share links and leaves the download to the browser; it never calls
the FileKeeper API and never uses an account key for public links.
"""

from __future__ import annotations

import re
import urllib.parse

from ..models import ContentKind, ResolveResult, ResolveState
from .base import (
    HostMatcher,
    LinkInfo,
    Provider,
    ProviderCapabilities,
    ProviderContext,
    clean_filename,
)

_FILE_CODE_RE = re.compile(r"^[A-Za-z0-9]{4,64}$")
_RESERVED_SEGMENTS = frozenset(
    {
        "about",
        "account",
        "api",
        "assets",
        "contact",
        "docs",
        "download",
        "downloads",
        "faq",
        "features",
        "folder",
        "folders",
        "integrations",
        "login",
        "logout",
        "maintenance",
        "pages",
        "premium",
        "preview",
        "privacy_policy",
        "register",
        "report",
        "static",
        "terms",
        "tos",
        "upload",
    }
)


def _https_url(url: str) -> tuple[str, bool]:
    """Return an HTTPS version of a share URL and whether it was changed."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() == "https":
        return url, False
    fixed = urllib.parse.urlunsplit(
        ("https", parts.netloc, parts.path, parts.query, parts.fragment)
    )
    return fixed, True


def _parse_link(url: str) -> tuple[str, str | None, str | None]:
    """Return (kind, file_code, filename_from_url)."""
    parts = urllib.parse.urlsplit(url)
    segments = [urllib.parse.unquote(item) for item in parts.path.split("/") if item]
    if not segments:
        return "root", None, None
    head = segments[0].lower()
    if head in ("folder", "folders", "f") and len(segments) >= 2:
        return "folder", segments[1], None
    if head == "preview":
        if len(segments) >= 2 and _FILE_CODE_RE.fullmatch(segments[1]):
            filename = clean_filename(segments[2]) if len(segments) >= 3 else None
            return "file", segments[1], filename
        return "unknown", None, None
    if head in _RESERVED_SEGMENTS:
        return "unknown", None, None
    code = segments[0]
    if not _FILE_CODE_RE.fullmatch(code) or len(segments) > 2:
        return "unknown", None, None
    filename = clean_filename(segments[1]) if len(segments) == 2 else None
    return "file", code, filename


class FileKeeperProvider(Provider):
    id = "filekeeper"
    name = "FileKeeper"
    hosts = ("filekeeper.net",)
    # Upload and download/CDN subdomains are not share pages. Keep them on the
    # generic direct-link path and never claim the share-page flow.
    host_matcher = HostMatcher(exact=("filekeeper.net", "www.filekeeper.net"))
    capabilities = ProviderCapabilities(
        link_detection=True,
        metadata=False,
        direct_download=False,
        browser_fallback=True,
        official_api=False,
        public_access=True,
    )

    def parse_link(self, url: str) -> LinkInfo:
        kind, code, filename = _parse_link(url)
        return LinkInfo(kind=kind, identifier=code, filename=filename)

    @staticmethod
    def _browser_result(
        ctx: ProviderContext,
        *,
        message: str,
        hint: str,
        filename: str | None = None,
        notes: tuple[str, ...] = (),
    ) -> ResolveResult:
        final_url, upgraded = _https_url(ctx.input_url)
        note_list = list(notes)
        if upgraded:
            note_list.append("The http:// link was changed to https://.")
        return ctx.make_result(
            state=ResolveState.NEEDS_ACTION,
            kind=ContentKind.OTHER,
            reason="Browser flow",
            final_url=final_url,
            filename=filename,
            message=message,
            hint=hint,
            notes=tuple(note_list),
        )

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        kind = ctx.detection.kind
        filename = ctx.detection.filename
        if kind == "folder":
            return self._browser_result(
                ctx,
                message="FileKeeper folder links are not supported for single-file resolving.",
                hint=(
                    "Select Open in browser to view the folder and download its files "
                    "there, or paste a FileKeeper file link."
                ),
                notes=(
                    "FileKeeper does not document a public folder API.",
                    "This app resolves one file at a time.",
                ),
            )
        if kind != "file":
            return self._browser_result(
                ctx,
                message="This FileKeeper link is not a single-file share link.",
                hint=(
                    "Paste a FileKeeper link such as https://filekeeper.net/FILE_CODE "
                    "or https://filekeeper.net/preview/FILE_CODE, or select Open in browser."
                ),
            )
        return self._browser_result(
            ctx,
            filename=filename,
            message="FileKeeper public links need the browser download flow.",
            hint=(
                "Select Open in browser and download the file on FileKeeper's page. "
                "FileKeeper documents a direct_link API call with a key query parameter, "
                "but the app does not call it for public links."
            ),
            notes=(
                "FileKeeper documents a direct_link API call that uses a key query parameter. The app does not call it.",
                "The API scope for other users' public files and the lifetime of a returned link were not verified.",
                "FileKeeper supports HTTPS but does not redirect http:// links; the app upgrades them.",
                "FileKeeper's docs conflict about whether public downloads use a countdown; the app leaves the download to the browser.",
                "The app does not solve captchas or bypass countdown or verification steps.",
                "No file bytes were downloaded.",
            ),
        )
