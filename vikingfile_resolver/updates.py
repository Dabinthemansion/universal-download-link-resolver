"""Optional update check against the public GitHub releases list.

The check is off by default. When it runs, it sends one HTTPS GET request to
the fixed GitHub API address below and compares the published release tags
with the running app version. It sends no cookies, tokens, links, settings or
identifiers; only the app name and version in the User-Agent header and two
standard GitHub API headers go with the request.
"""

from __future__ import annotations

import functools
import http.client
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import __app_name__, __version__

RELEASES_REPO = "Dabinthemansion/universal-download-link-resolver"
RELEASES_API_URL = f"https://api.github.com/repos/{RELEASES_REPO}/releases?per_page=20"
RELEASES_PAGE_URL = f"https://github.com/{RELEASES_REPO}/releases"
CHECK_TIMEOUT_SECONDS = 6.0
MAX_RESPONSE_BYTES = 512 * 1024
MAX_RELEASES = 30
MAX_TAG_LENGTH = 64
MAX_NAME_LENGTH = 80
MAX_URL_LENGTH = 300

_TIMEOUT_MESSAGE = "GitHub took too long to answer. Try again later."
_TLS_MESSAGE = (
    "A secure connection to GitHub could not be made. "
    "Check your system date and network, then try again."
)
_CERTIFICATE_MESSAGE = (
    "GitHub's HTTPS certificate could not be verified, so the check stopped. "
    "Check your system date and network, then try again."
)
_NETWORK_MESSAGE = "Could not reach GitHub. Check your internet connection and try again."
_BAD_REPLY_MESSAGE = "GitHub sent a reply that could not be read. Try again later."
_REDIRECT_MESSAGE = (
    "GitHub redirected the request, so the check stopped for safety. Try again later."
)
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_SEMVER_RE = re.compile(
    r"^[vV]?(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})"
    r"(?:-([0-9A-Za-z-]{1,32}(?:\.[0-9A-Za-z-]{1,32}){0,5}))?"
    r"(?:\+[0-9A-Za-z-]{1,32}(?:\.[0-9A-Za-z-]{1,32}){0,5})?$"
)


class UpdateCheckError(Exception):
    """A friendly update check failure. The message is safe to show to the user."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@functools.total_ordering
@dataclass(frozen=True, eq=False)
class ReleaseVersion:
    """A version tag that follows Semantic Versioning (major.minor.patch)."""

    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        return f"{base}-{'.'.join(self.prerelease)}" if self.prerelease else base

    def _key(self) -> tuple[object, ...]:
        # A release ranks above a pre-release with the same numbers. Numeric
        # pre-release identifiers rank below text identifiers (SemVer 2.0.0).
        pre = tuple((0, int(part)) if part.isdigit() else (1, part) for part in self.prerelease)
        return (self.major, self.minor, self.patch, 0 if self.prerelease else 1, pre)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ReleaseVersion):
            return NotImplemented
        return self._key() == other._key()

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, ReleaseVersion):
            return NotImplemented
        return self._key() < other._key()

    def __hash__(self) -> int:
        return hash(self._key())


@dataclass(frozen=True)
class ReleaseEntry:
    """One published release from the GitHub releases list."""

    tag: str
    version: ReleaseVersion
    name: str
    html_url: str
    prerelease: bool
    published_at: str


@dataclass(frozen=True)
class UpdateCheck:
    """Outcome of one update check."""

    ok: bool
    current: str
    latest: ReleaseEntry | None = None
    update: ReleaseEntry | None = None
    error: str = ""


def parse_version(text: object) -> ReleaseVersion | None:
    """Parse an app version or release tag. Return None when it is not valid."""
    if not isinstance(text, str):
        return None
    value = text.strip()
    if not value or len(value) > MAX_TAG_LENGTH:
        return None
    match = _SEMVER_RE.fullmatch(value)
    if match is None:
        return None
    prerelease = tuple(match.group(4).split(".")) if match.group(4) else ()
    return ReleaseVersion(
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        prerelease,
    )


def _release_page_url(tag: str, raw_url: object) -> str:
    fallback = (
        f"https://github.com/{RELEASES_REPO}/releases/tag/"
        f"{urllib.parse.quote(tag, safe='')}"
    )
    if not isinstance(raw_url, str):
        return fallback
    candidate = raw_url.strip()
    if not candidate or len(candidate) > MAX_URL_LENGTH:
        return fallback
    try:
        parts = urllib.parse.urlsplit(candidate)
    except ValueError:
        return fallback
    if (
        parts.scheme == "https"
        and parts.netloc.lower() == "github.com"
        and parts.path.startswith(f"/{RELEASES_REPO}/releases/")
        and not parts.query
        and not parts.fragment
    ):
        return candidate
    return fallback


def parse_releases(payload: object) -> list[ReleaseEntry]:
    """Read release entries from a GitHub releases list reply."""
    if not isinstance(payload, list):
        raise UpdateCheckError(_BAD_REPLY_MESSAGE)
    entries: list[ReleaseEntry] = []
    for item in payload[: MAX_RELEASES * 2]:
        if not isinstance(item, dict):
            continue
        if item.get("draft") is True:
            continue
        tag_raw = item.get("tag_name")
        if not isinstance(tag_raw, str):
            continue
        tag = tag_raw.strip()
        version = parse_version(tag)
        if version is None:
            continue
        name_raw = item.get("name")
        if isinstance(name_raw, str) and name_raw.strip():
            name = " ".join(name_raw.split())[:MAX_NAME_LENGTH]
        else:
            name = tag[:MAX_NAME_LENGTH]
        published_raw = item.get("published_at")
        published = published_raw.strip()[:40] if isinstance(published_raw, str) else ""
        entries.append(
            ReleaseEntry(
                tag=tag,
                version=version,
                name=name,
                html_url=_release_page_url(tag, item.get("html_url")),
                prerelease=item.get("prerelease") is True,
                published_at=published,
            )
        )
        if len(entries) >= MAX_RELEASES:
            break
    return entries


def highest_release(entries: list[ReleaseEntry]) -> ReleaseEntry | None:
    """Return the release with the highest version, or None."""
    best: ReleaseEntry | None = None
    for entry in entries:
        if best is None or entry.version > best.version:
            best = entry
    return best


def evaluate_payload(payload: object, current: ReleaseVersion) -> UpdateCheck:
    """Compare a releases list reply with the running version."""
    entries = parse_releases(payload)
    latest = highest_release(entries)
    update = latest if latest is not None and latest.version > current else None
    return UpdateCheck(ok=True, current=current.text, latest=latest, update=update)


def _checked_api_url(api_url: str) -> str:
    """Allow only the fixed GitHub API address, or loopback HTTP in tests."""
    if api_url == RELEASES_API_URL:
        return api_url
    try:
        parts = urllib.parse.urlsplit(api_url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        parts = None
        host = ""
        port = None
    if parts is not None and parts.scheme == "http" and host in _LOOPBACK_HOSTS and port:
        return api_url
    raise UpdateCheckError("The update check address is not allowed.")


def _http_error_message(code: int) -> str:
    if code in (403, 429):
        return "GitHub refused the request or the rate limit was reached. Try again later."
    if code == 404:
        return "GitHub did not find the release list. Try again later."
    if 300 <= code < 400:
        return _REDIRECT_MESSAGE
    if 500 <= code < 600:
        return "GitHub is temporarily unavailable. Try again later."
    return f"GitHub returned an unexpected reply (HTTP {code}). Try again later."


def _network_error_message(reason: object) -> str:
    if isinstance(reason, ssl.SSLCertVerificationError):
        return _CERTIFICATE_MESSAGE
    if isinstance(reason, ssl.SSLError):
        return _TLS_MESSAGE
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return _TIMEOUT_MESSAGE
    return _NETWORK_MESSAGE


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects for the update check."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def fetch_releases(
    *,
    timeout: float = CHECK_TIMEOUT_SECONDS,
    api_url: str = RELEASES_API_URL,
    opener: object | None = None,
) -> object:
    """Ask GitHub for the public release list and return the decoded JSON.

    Raises UpdateCheckError with a friendly message on any failure.
    """
    checked = _checked_api_url(api_url)
    request = urllib.request.Request(
        checked,
        headers={
            "User-Agent": f"{__app_name__}/{__version__}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        method="GET",
    )
    client = opener or urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        _NoRedirect(),
    )
    try:
        with client.open(request, timeout=timeout) as response:  # type: ignore[attr-defined]
            status = int(getattr(response, "status", None) or response.getcode() or 0)
            if status != 200:
                raise UpdateCheckError(
                    f"GitHub returned an unexpected reply (HTTP {status}). Try again later."
                )
            raw = bytes(response.read(MAX_RESPONSE_BYTES + 1))
    except UpdateCheckError:
        raise
    except urllib.error.HTTPError as exc:
        code = int(getattr(exc, "code", 0) or 0)
        try:
            exc.close()
        except Exception:
            pass
        raise UpdateCheckError(_http_error_message(code)) from exc
    except urllib.error.URLError as exc:
        raise UpdateCheckError(_network_error_message(exc.reason)) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise UpdateCheckError(_TIMEOUT_MESSAGE) from exc
    except ssl.SSLError as exc:
        raise UpdateCheckError(_network_error_message(exc)) from exc
    except (http.client.HTTPException, ConnectionError, OSError) as exc:
        raise UpdateCheckError(_NETWORK_MESSAGE) from exc
    if len(raw) > MAX_RESPONSE_BYTES:
        raise UpdateCheckError("GitHub sent a reply that was too large to read.")
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise UpdateCheckError(_BAD_REPLY_MESSAGE) from exc


def check_for_update(
    current: str = __version__,
    *,
    timeout: float = CHECK_TIMEOUT_SECONDS,
    api_url: str = RELEASES_API_URL,
    opener: object | None = None,
) -> UpdateCheck:
    """Check the GitHub releases list for a release newer than *current*.

    This function does no threading and never raises for network or reply
    problems; the failure is returned in ``UpdateCheck.error``.
    """
    running = parse_version(current)
    if running is None:
        return UpdateCheck(
            ok=False,
            current=str(current)[:32],
            error="The running app version could not be read.",
        )
    try:
        payload = fetch_releases(timeout=timeout, api_url=api_url, opener=opener)
        return evaluate_payload(payload, running)
    except UpdateCheckError as exc:
        return UpdateCheck(ok=False, current=running.text, error=exc.message)
