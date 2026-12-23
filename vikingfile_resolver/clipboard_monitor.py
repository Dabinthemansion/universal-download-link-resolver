"""Clipboard link detection for optional clipboard monitoring.

Only one copied supported link is recognized. A supported link is either a
link for one of the app's providers or a direct http(s) link whose path ends
with a file extension. The helper makes no network requests and keeps no
clipboard history.
"""

from __future__ import annotations

import hashlib
import re
import urllib.parse
from dataclasses import dataclass

from .providers import ProviderError, detect_provider
from .resolver import ResolverError, host_from_url, normalize_url, redact_url

MAX_CLIPBOARD_TEXT = 2048
MAX_DISPLAY_LENGTH = 110
_FILE_SUFFIX_RE = re.compile(r"\.[A-Za-z0-9]{2,10}$")
_WEB_PAGE_SUFFIXES = {".html", ".htm", ".xhtml", ".shtml"}


@dataclass(frozen=True)
class ClipboardLink:
    """One supported link found on the clipboard."""

    url: str
    host: str
    provider_id: str
    provider_name: str
    display: str


def _looks_like_file_link(url: str) -> bool:
    """Return True when the URL path ends with a file-style extension."""
    try:
        path = urllib.parse.urlsplit(url).path
    except ValueError:
        return False
    segment = urllib.parse.unquote(path.rstrip("/").rsplit("/", 1)[-1]).strip()
    if not segment or len(segment) > 200:
        return False
    match = _FILE_SUFFIX_RE.search(segment)
    if not match:
        return False
    return match.group(0).lower() not in _WEB_PAGE_SUFFIXES


def detect_clipboard_link(raw: str | None) -> ClipboardLink | None:
    """Return link facts when *raw* is exactly one supported link.

    Text with spaces, line breaks or extra words is ignored. The returned
    ``display`` value has query strings and fragments redacted, so callers
    can show or log it safely.
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or len(text) > MAX_CLIPBOARD_TEXT:
        return None
    if any(ch.isspace() for ch in text):
        return None
    try:
        normalized = normalize_url(text)
    except (ResolverError, ValueError):
        return None
    host = host_from_url(normalized)
    if not host or ("." not in host and ":" not in host and host != "localhost"):
        return None
    try:
        provider = detect_provider(normalized)
    except ProviderError:
        return None
    except Exception:
        return None
    if provider is not None:
        provider_id = str(getattr(provider, "id", "") or "provider")
        provider_name = str(getattr(provider, "name", "") or "Supported host")
    elif _looks_like_file_link(normalized):
        provider_id = "direct"
        provider_name = "Direct link"
    else:
        return None
    display = redact_url(normalized)
    if len(display) > MAX_DISPLAY_LENGTH:
        display = display[: MAX_DISPLAY_LENGTH - 1] + "…"
    return ClipboardLink(
        url=normalized,
        host=host,
        provider_id=provider_id,
        provider_name=provider_name,
        display=display,
    )


def clipboard_fingerprint(raw: str | None) -> str:
    """Return a one-way SHA-256 fingerprint of clipboard text.

    Change detection compares fingerprints so unrelated clipboard text is
    never kept in memory after a poll.
    """
    if not isinstance(raw, str):
        return ""
    return hashlib.sha256(raw.encode("utf-8", "surrogatepass")).hexdigest()


__all__ = [
    "ClipboardLink",
    "MAX_CLIPBOARD_TEXT",
    "clipboard_fingerprint",
    "detect_clipboard_link",
]
