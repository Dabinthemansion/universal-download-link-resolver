"""Redirect resolver and VikingFile page inspector.

The resolver sends one-byte range probes by default so a large file is never
downloaded just to learn its name, size and final URL.
"""

from __future__ import annotations

import gzip
import http.client
import logging
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from http import HTTPStatus
from typing import Any, Mapping

from .browser_sessions import VikingCookieJar
from .domains import is_vikingfile_url
from .models import (
    ContentKind,
    RedirectHop,
    ResolveResult,
    ResolveState,
    ResolverError,
)
from .providers.contract import (
    DetectedLink,
    ProviderError,
    redact_secrets_text,
    validate_detected_link,
    validate_provider_result,
)

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
RANGE_PROBE = "bytes=0-0"
HTML_TYPES = {"text/html", "application/xhtml+xml"}
NON_FILE_TYPES = {
    "application/json",
    "application/problem+json",
    "application/ld+json",
    "application/xml",
    "text/xml",
    "application/xhtml+xml",
    "application/javascript",
    "text/javascript",
    "text/x-javascript",
    "application/x-www-form-urlencoded",
    "text/html",
}
WEBPAGE_EXTENSIONS = {
    ".html",
    ".htm",
    ".php",
    ".asp",
    ".aspx",
    ".jsp",
    ".cgi",
}


@dataclass
class ResolveOptions:
    """Tunable limits and optional consent-scoped browser cookies."""

    timeout: float = 15.0
    max_redirects: int = 10
    sniff_bytes: int = 4096
    max_html_bytes: int = 1_500_000
    max_discovered_links: int = 2
    cookie_jar: VikingCookieJar | None = None
    session_label: str | None = None
    user_agent: str = USER_AGENT


def normalize_url(raw: str, *, keep_fragment: bool = False) -> str:
    """Validate and normalize an http(s) URL; raise ResolverError if invalid."""
    if raw is None or not str(raw).strip():
        raise ResolverError(
            "Paste a link first.",
            hint="Paste a share link or a direct file link.",
            code="empty_url",
        )
    text = str(raw).strip().strip("<>").strip()
    if not text:
        raise ResolverError(
            "Paste a link first.",
            hint="Paste a share link or a direct file link.",
            code="empty_url",
        )
    if any(ch in text for ch in "\r\n\t"):
        raise ResolverError(
            "Paste one link only.",
            hint="Remove line breaks and extra text, then try again.",
            code="bad_url",
        )
    if len(text) > 8192:
        raise ResolverError(
            "That link is too long to resolve.",
            hint="Paste the original share link instead of a very long redirect.",
            code="bad_url",
        )
    if "://" not in text:
        text = ("https:" + text) if text.startswith("//") else ("https://" + text)

    try:
        parts = urllib.parse.urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise ResolverError(
            "That link is not valid.",
            hint="Check the link for typos, then paste it again.",
            code="bad_url",
        ) from exc

    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ResolverError(
            "Only http:// and https:// links are supported.",
            hint="Paste a web link, such as a file-host share link or a direct file link.",
            code="unsupported_scheme",
        )
    if parts.username is not None or parts.password is not None:
        raise ResolverError(
            "Remove the username and password from the link.",
            hint="This app does not use sign-in details inside a URL.",
            code="url_credentials",
        )
    host = parts.hostname
    if not host:
        raise ResolverError(
            "The link is not complete. It needs a site name.",
            hint="For example: https://vikingfile.com/f/AbCdEfGhIj",
            code="bad_url",
        )
    try:
        host_ascii = f"[{host}]" if ":" in host else host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ResolverError(
            "The site name in that link is not valid.",
            hint="Check the link for typos, then paste it again.",
            code="bad_url",
        ) from exc

    netloc = host_ascii + (f":{port}" if port is not None else "")
    path = urllib.parse.quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = urllib.parse.quote(parts.query, safe="=&?/:;+,%@!$'()*[]-._~")
    fragment = ""
    if keep_fragment and parts.fragment:
        fragment = urllib.parse.quote(parts.fragment, safe="!$&'()*+,;=:@/?%-._~")
    return urllib.parse.urlunsplit((scheme, netloc, path, query, fragment))


def host_from_url(url: str) -> str:
    """Return the lowercase hostname for display, or an empty string."""
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def redact_url(url: str) -> str:
    """Hide query strings, fragments and user info so logs stay safe."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parts.port is not None:
            host += f":{parts.port}"
        path = parts.path or "/"
        if len(path) > 100:
            path = path[:97] + "..."
        suffix = "?<redacted>" if parts.query else ""
        return f"{parts.scheme}://{host}{path}{suffix}"
    except ValueError:
        return "<invalid URL>"


def format_bytes(size: int) -> str:
    """Format an exact byte count for people."""
    if size < 1024:
        return f"{size:,} bytes"
    value = float(size)
    units = ("KB", "MB", "GB", "TB", "PB")
    index = -1
    while value >= 1024 and index < len(units) - 1:
        value /= 1024
        index += 1
    return f"{value:.2f} {units[index]} ({size:,} bytes)"


def format_local_time(moment: datetime) -> str:
    return moment.astimezone().strftime("%Y-%m-%d %H:%M") + " local time"


def format_remaining(expiry: datetime, now: datetime | None = None) -> str:
    current = datetime.now(timezone.utc) if now is None else now
    seconds = int((expiry - current).total_seconds())
    if seconds <= 0:
        return "already passed"
    if seconds < 60:
        return "in less than a minute"
    if seconds < 3600:
        return f"in about {max(1, round(seconds / 60))} minutes"
    if seconds < 86400:
        hours = seconds / 3600
        return f"in about {hours:.1f} hours"
    return f"in about {seconds / 86400:.1f} days"


def _normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _clean_page_filename(value: str) -> str | None:
    name = _normalize_space(value)
    if not name or len(name) > 240:
        return None
    if "/" in name or "\\" in name or ".." in name:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        return None
    if name.lower() in {"file not found", "not found", "error"}:
        return None
    return name


class _PageScanner(HTMLParser):
    """Collect the few IDs and the visible text that VikingFile pages use."""

    TARGET_IDS = {"filename", "size", "download-link"}
    VOID = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[tuple[str, list[Any] | None, bool]] = []
        self._skip = 0
        self.ids: dict[str, tuple[str, str | None]] = {}
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.captcha = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attributes = {key.lower(): (value or "") for key, value in attrs}
        element_id = attributes.get("id", "").strip()

        if element_id in {"captcha", "captcha-download"}:
            self.captcha = True
        if tag == "script":
            if "challenges.cloudflare.com/turnstile" in attributes.get("src", "").lower():
                self.captcha = True
            self._skip += 1
        elif tag == "style":
            self._skip += 1

        if tag in self.VOID:
            return

        frame: list[Any] | None = None
        if element_id in self.TARGET_IDS:
            frame = [tag, element_id, [], attributes.get("href", "")]
        self._stack.append((tag, frame, tag == "title"))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in self.VOID:
            self.handle_starttag(tag, attrs)
            return
        if tag in {"script", "style"}:
            # A self-closing script/style has no body, so do not enter skip mode.
            if tag == "script":
                attributes = {key.lower(): (value or "") for key, value in attrs}
                if "challenges.cloudflare.com/turnstile" in attributes.get("src", "").lower():
                    self.captcha = True
            return
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._skip > 0:
            return
        self.text_parts.append(data)
        for _tag, frame, is_title in self._stack:
            if is_title:
                self.title_parts.append(data)
            if frame is not None:
                frame[2].append(data)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        index = None
        for position in range(len(self._stack) - 1, -1, -1):
            if self._stack[position][0] == tag:
                index = position
                break
        if index is None:
            return
        while len(self._stack) > index:
            popped_tag, frame, _is_title = self._stack.pop()
            if popped_tag in {"script", "style"}:
                self._skip = max(0, self._skip - 1)
            if frame is not None:
                self._finish_frame(frame)

    def _finish_frame(self, frame: list[Any]) -> None:
        element_id = str(frame[1])
        text = _normalize_space("".join(str(part) for part in frame[2]))
        href = str(frame[3] or "").strip() or None
        existing = self.ids.get(element_id)
        if existing is None:
            self.ids[element_id] = (text, href)
        else:
            old_text, old_href = existing
            self.ids[element_id] = (old_text or text, href or old_href)

    def close(self) -> None:
        super().close()
        while self._stack:
            popped_tag, frame, _is_title = self._stack.pop()
            if popped_tag in {"script", "style"}:
                self._skip = max(0, self._skip - 1)
            if frame is not None:
                self._finish_frame(frame)


@dataclass(frozen=True)
class _PageInfo:
    title: str
    filename: str | None
    size_text: str | None
    direct_link: str | None
    captcha: bool
    looks_error: bool
    looks_vikingfile: bool
    text: str


_ERROR_TEXT_RE = re.compile(
    r"\b(?:file not found|file (?:has )?expired|link (?:has )?expired|"
    r"expired link|file (?:was )?(?:removed|deleted)|no longer available|"
    r"file (?:is )?unavailable|download link (?:has )?expired)\b",
    re.IGNORECASE,
)
_SIZE_TEXT_RE = re.compile(
    r"^\d[\d,]*(?:\.\d+)?\s*(?:B|KB|MB|GB|TB|KiB|MiB|GiB|TiB)$", re.IGNORECASE
)


def _scan_page(html: str, base_url: str) -> _PageInfo:
    scanner = _PageScanner()
    try:
        scanner.feed(html)
        scanner.close()
    except Exception:  # HTMLParser is forgiving, but never fail on odd markup.
        log.debug("HTML scanning stopped early", exc_info=True)

    filename_raw = scanner.ids.get("filename", ("", None))[0]
    size_raw = scanner.ids.get("size", ("", None))[0].strip()
    href = scanner.ids.get("download-link", ("", None))[1] or ""
    title = _normalize_space("".join(scanner.title_parts))
    text = _normalize_space(" ".join(scanner.text_parts))
    searchable = f"{title} {text[:6000]}"
    looks_error = bool(_ERROR_TEXT_RE.search(searchable))

    direct_link: str | None = None
    candidate = href.strip()
    if candidate and not candidate.lower().startswith(
        ("#", "javascript:", "mailto:", "data:", "blob:")
    ):
        try:
            direct_link = normalize_url(urllib.parse.urljoin(base_url, candidate))
        except ResolverError:
            direct_link = None

    looks_vikingfile = bool(
        "filename" in scanner.ids
        and (
            "size" in scanner.ids
            or "download-link" in scanner.ids
            or scanner.captcha
        )
    )
    filename = _clean_page_filename(filename_raw)
    if looks_error:
        filename = None
    size_text = size_raw if _SIZE_TEXT_RE.match(size_raw) and not looks_error else None
    return _PageInfo(
        title=title,
        filename=filename,
        size_text=size_text,
        direct_link=direct_link,
        captcha=scanner.captcha,
        looks_error=looks_error,
        looks_vikingfile=looks_vikingfile,
        text=text,
    )


def _parse_content_type(value: str | None) -> tuple[str, str | None]:
    if not value:
        return "", None
    pieces = value.split(";")
    content_type = pieces[0].strip().lower()
    charset: str | None = None
    for piece in pieces[1:]:
        key, separator, val = piece.partition("=")
        if separator and key.strip().lower() == "charset":
            charset = val.strip().strip('"\'')
    return content_type, charset


def _clean_filename(name: str) -> str | None:
    value = name.replace("\\", "/").rsplit("/", 1)[-1]
    value = _normalize_space(value).strip(". \t")
    value = "".join(ch for ch in value if ord(ch) >= 32 and ord(ch) != 127)
    if not value or value in {".", ".."} or len(value) > 240:
        return None
    return value


def _parse_content_disposition(value: str | None) -> tuple[str, str | None]:
    """Return (disposition type, safe filename) from Content-Disposition."""
    if not value:
        return "", None
    disposition = value.split(";", 1)[0].strip().lower()
    filename: str | None = None

    extended = re.search(r"filename\*\s*=\s*([^;]+)", value, re.IGNORECASE)
    if extended:
        raw = extended.group(1).strip().strip('"')
        pieces = raw.split("'", 2)
        charset = pieces[0] if len(pieces) == 3 and pieces[0] else "utf-8"
        encoded = pieces[2] if len(pieces) == 3 else raw
        try:
            filename = urllib.parse.unquote_to_bytes(encoded).decode(charset, "replace")
        except (LookupError, ValueError):
            filename = urllib.parse.unquote(encoded, encoding="utf-8", errors="replace")

    if not filename:
        quoted = re.search(r'filename\s*=\s*"((?:\\.|[^"])*)"', value, re.IGNORECASE)
        if quoted:
            filename = re.sub(r"\\(.)", r"\1", quoted.group(1))
        else:
            plain = re.search(r"filename\s*=\s*([^;]+)", value, re.IGNORECASE)
            if plain:
                filename = plain.group(1).strip().strip('"')

    return disposition, _clean_filename(filename) if filename else None


def _filename_from_url(url: str) -> str | None:
    try:
        path = urllib.parse.urlsplit(url).path
    except ValueError:
        return None
    segment = urllib.parse.unquote(path.rstrip("/").rsplit("/", 1)[-1])
    return _clean_filename(segment) if segment else None


def _url_has_file_extension(url: str) -> bool:
    name = _filename_from_url(url)
    if not name or "." not in name:
        return False
    extension = "." + name.rsplit(".", 1)[-1].lower()
    return (
        1 <= len(extension) <= 9
        and re.fullmatch(r"\.[a-z0-9]+", extension) is not None
        and extension not in WEBPAGE_EXTENSIONS
    )


def _is_file_type(content_type: str, url: str, cd_filename: str | None) -> bool:
    if content_type in NON_FILE_TYPES:
        return False
    if not content_type:
        return bool(cd_filename) or _url_has_file_extension(url)
    if content_type == "binary/octet-stream":
        return True
    if content_type.startswith(("image/", "audio/", "video/", "font/")):
        return True
    if content_type.startswith("application/"):
        return True
    if content_type.startswith("text/"):
        return bool(cd_filename) or _url_has_file_extension(url)
    return bool(cd_filename)


def _looks_html(content_type: str, body: bytes) -> bool:
    if content_type in HTML_TYPES:
        return True
    if not body:
        return False
    head = body[:1024].lstrip().lower()
    if head.startswith((b"<!doctype html", b"<html", b"<head", b"<body")):
        return True
    if head.startswith(b"<!--") and b"<html" in head[:512]:
        return True
    return b"<html" in head[:300]


def _decoded_body(body: bytes, content_encoding: str | None) -> bytes:
    encoding = (content_encoding or "").lower().strip()
    if not body or encoding in ("", "identity"):
        return body
    try:
        if encoding in ("gzip", "x-gzip"):
            return gzip.decompress(body)
        if encoding == "deflate":
            try:
                return zlib.decompress(body)
            except zlib.error:
                return zlib.decompress(body, -zlib.MAX_WBITS)
    except (OSError, EOFError, zlib.error):
        log.debug("Could not decode a compressed response body", exc_info=True)
    return body


def _decode_html(body: bytes, charset: str | None) -> str:
    for encoding in (charset, "utf-8", "windows-1252"):
        if not encoding:
            continue
        try:
            return body.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", "replace")


def _parse_timestamp(raw: str) -> datetime | None:
    text = (raw or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d{9,14}", text):
        try:
            number = int(text)
        except ValueError:
            return None
        if number > 10**11:  # Milliseconds since the epoch.
            number = number / 1000.0
        if 946684800 <= number <= 4102444800:  # Years 2000 to 2100.
            return datetime.fromtimestamp(number, timezone.utc)
        return None

    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(candidate)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        parsed = parsed.astimezone(timezone.utc)
        if 946684800 <= parsed.timestamp() <= 4102444800:
            return parsed
    except (ValueError, OverflowError):
        pass

    try:
        parsed = parsedate_to_datetime(text)
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            parsed = parsed.astimezone(timezone.utc)
            if 946684800 <= parsed.timestamp() <= 4102444800:
                return parsed
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def detect_signed_expiry(url: str) -> datetime | None:
    """Read a signed-URL expiry time, if the URL states one."""
    try:
        query = urllib.parse.urlsplit(url).query
        pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    except ValueError:
        return None
    if not pairs:
        return None
    lowered = {key.lower(): value for key, value in pairs}

    for date_key, lifetime_key in (
        ("x-amz-date", "x-amz-expires"),
        ("x-goog-date", "x-goog-expires"),
    ):
        if date_key in lowered and lifetime_key in lowered:
            try:
                base = datetime.strptime(
                    lowered[date_key].strip(), "%Y%m%dT%H%M%SZ"
                ).replace(tzinfo=timezone.utc)
                seconds = int(lowered[lifetime_key])
            except (ValueError, OverflowError):
                continue
            if 0 < seconds <= 604800 * 2:
                return base + timedelta(seconds=seconds)

    for key in (
        "expires", "expire", "exp", "expiresat", "expires_at",
        "deadline", "validuntil", "valid_until", "se",
    ):
        if key in lowered:
            parsed = _parse_timestamp(lowered[key])
            if parsed is not None:
                return parsed
    return None


def _looks_like_signed_url(url: str) -> bool:
    try:
        pairs = urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)
    except ValueError:
        return False
    keys = {key.lower() for key, _value in pairs}
    return bool(
        keys
        & {
            "x-amz-signature", "x-goog-signature", "x-amz-credential",
            "signature", "sig", "token", "key-pair-id", "policy", "se",
        }
    )


def _cookie_header_for(url: str, options: ResolveOptions) -> str | None:
    jar = options.cookie_jar
    if jar is None:
        return None
    # Defense in depth: cookies are only ever attached to VikingFile domains.
    if not is_vikingfile_url(url):
        return None
    try:
        return jar.header_for(url)
    except Exception:
        log.warning("Browser cookie lookup failed; continuing without cookies for this host.")
        log.debug("Cookie lookup error", exc_info=True)
        return None


def _credential_headers_for(
    url: str,
    credential_headers: Mapping[str, str] | None,
    credential_hosts: tuple[str, ...],
) -> dict[str, str]:
    """Return origin-bound probe headers only for an approved HTTPS host (loopback allowed in tests)."""
    if not credential_headers or not credential_hosts:
        return {}
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return {}
    if parts.scheme == "http":
        if host not in ("127.0.0.1", "localhost", "::1"):
            return {}
    elif parts.scheme != "https":
        return {}
    from .url_safety import host_in_domains

    if not host_in_domains(host, credential_hosts):
        return {}
    allowed = {}
    for key, value in credential_headers.items():
        if str(key).lower() in ("authorization", "cookie") and isinstance(value, str) and value:
            allowed[str(key)] = value
    return allowed


def _build_request(
    url: str,
    options: ResolveOptions,
    range_header: str | None,
    credential_headers: Mapping[str, str] | None = None,
    credential_hosts: tuple[str, ...] = (),
) -> urllib.request.Request:
    headers = {
        "User-Agent": options.user_agent,
        "Accept": (
            "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "application/octet-stream;q=0.8,*/*;q=0.7"
        ),
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "identity",
    }
    if range_header:
        headers["Range"] = range_header
    for key, value in _credential_headers_for(
        url, credential_headers, credential_hosts
    ).items():
        headers[key] = value
    cookie = _cookie_header_for(url, options)
    if cookie:
        cookie_key = next((key for key in headers if key.lower() == "cookie"), "Cookie")
        if cookie_key in headers:
            headers[cookie_key] = f"{headers[cookie_key]}; {cookie}"
        else:
            headers[cookie_key] = cookie
    return urllib.request.Request(url, headers=headers, method="GET")


class _Redirector(urllib.request.HTTPRedirectHandler):
    """Record redirects and recompute cookies for every new host."""

    def __init__(
        self,
        *,
        options: ResolveOptions,
        redirects: list[RedirectHop],
        seen: set[str],
        budget: int,
        credential_headers: Mapping[str, str] | None = None,
        credential_hosts: tuple[str, ...] = (),
    ) -> None:
        super().__init__()
        self.options = options
        self.redirects = redirects
        self.seen = seen
        self.budget = budget
        self.credential_headers = credential_headers
        self.credential_hosts = credential_hosts
        self.used_here = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        if code not in (301, 302, 303, 307, 308):
            return None
        if self.used_here >= self.budget:
            raise ResolverError(
                f"The link redirected more than {self.options.max_redirects} times.",
                hint="The link may be broken. Ask the uploader for a fresh link.",
                code="too_many_redirects",
            )
        current = normalize_url(req.full_url)
        absolute = urllib.parse.urljoin(current, (newurl or "").strip())
        try:
            target = normalize_url(absolute)
        except ResolverError as exc:
            raise ResolverError(
                "The server sent a redirect to an invalid address.",
                hint="The original link may be broken. Ask the uploader for a new link.",
                code="bad_redirect",
            ) from exc
        if target in self.seen:
            raise ResolverError(
                "The link redirects in a loop.",
                hint="The server keeps sending the request back to an earlier address. Ask the uploader for a new link.",
                code="redirect_loop",
            )
        self.used_here += 1
        self.seen.add(target)
        self.redirects.append(RedirectHop(code, current, target))
        log.info(
            "HTTP %s redirect: %s -> %s",
            code,
            redact_url(current),
            redact_url(target),
        )
        new_headers = {
            key: value
            for key, value in req.header_items()
            if key.lower()
            not in {"cookie", "authorization", "host", "content-length", "content-type"}
        }
        for key, value in _credential_headers_for(
            target, self.credential_headers, self.credential_hosts
        ).items():
            new_headers[key] = value
        cookie = _cookie_header_for(target, self.options)
        if cookie:
            cookie_key = next((key for key in new_headers if key.lower() == "cookie"), "Cookie")
            if cookie_key in new_headers:
                new_headers[cookie_key] = f"{new_headers[cookie_key]}; {cookie}"
            else:
                new_headers[cookie_key] = cookie
        return urllib.request.Request(
            target, headers=new_headers, unverifiable=True, method="GET"
        )


@dataclass
class _Fetched:
    url: str
    status: int
    reason: str
    headers: Any
    body: bytes
    truncated: bool = False


class Resolver:
    """Resolve one URL into a user-facing result."""

    def __init__(self, options: ResolveOptions | None = None):
        self.options = options or ResolveOptions()

    def _fetch(
        self,
        url: str,
        *,
        range_header: str | None,
        max_bytes: int,
        redirects: list[RedirectHop],
        seen: set[str] | None = None,
        budget: int | None = None,
        credential_headers: Mapping[str, str] | None = None,
        credential_hosts: tuple[str, ...] = (),
    ) -> _Fetched:
        options = self.options
        remaining = (
            options.max_redirects - len(redirects) if budget is None else budget
        )
        if remaining <= 0:
            raise ResolverError(
                f"The link redirected more than {options.max_redirects} times.",
                hint="The link may be broken. Ask the uploader for a fresh link.",
                code="too_many_redirects",
            )
        handler = _Redirector(
            options=options,
            redirects=redirects,
            seen=set(seen or {url}),
            budget=remaining,
            credential_headers=credential_headers,
            credential_hosts=credential_hosts,
        )
        opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
            handler,
        )
        request = _build_request(
            url, options, range_header, credential_headers, credential_hosts
        )
        try:
            with opener.open(request, timeout=options.timeout) as response:
                return self._read_response(response, max_bytes)
        except urllib.error.HTTPError as exc:
            # 4xx/5xx replies, plus redirects with no usable Location header.
            try:
                return self._read_response(exc, max_bytes)
            finally:
                exc.close()
        except ResolverError:
            raise
        except urllib.error.URLError as exc:
            raise self._network_error(exc.reason, url) from exc
        except (socket.timeout, TimeoutError) as exc:
            raise ResolverError(
                "The server took too long to respond.",
                hint="Check your internet connection, or try again in a moment.",
                code="timeout",
            ) from exc
        except ssl.SSLError as exc:
            raise ResolverError(
                "The secure connection to the server failed.",
                hint="The site's HTTPS setup may be the problem. Try again later.",
                code="tls_error",
            ) from exc
        except (http.client.HTTPException, ConnectionError, OSError) as exc:
            log.debug("Connection error for %s", redact_url(url), exc_info=True)
            raise ResolverError(
                "The connection to the server was interrupted.",
                hint="Check your internet connection, then try again.",
                code="network_error",
            ) from exc

    def _read_response(self, response: Any, max_bytes: int) -> _Fetched:
        status = int(getattr(response, "status", None) or response.getcode() or 0)
        reason = getattr(response, "reason", "") or ""
        if isinstance(reason, bytes):
            reason = reason.decode("latin-1", "replace")
        if not reason:
            try:
                reason = HTTPStatus(status).phrase
            except ValueError:
                reason = ""
        headers = response.headers
        try:
            data = response.read(max_bytes + 1)
        except http.client.IncompleteRead as exc:
            data = bytes(exc.partial or b"")[: max_bytes + 1]
        except (socket.timeout, TimeoutError) as exc:
            raise ResolverError(
                "The server took too long to send its reply.",
                hint="Check your internet connection, then try again.",
                code="timeout",
            ) from exc
        except (http.client.HTTPException, ConnectionError, OSError) as exc:
            log.debug("Connection error while reading a reply", exc_info=True)
            raise ResolverError(
                "The server closed the connection before sending its reply.",
                hint="Try again in a moment. If it keeps failing, ask the uploader for a new link.",
                code="network_error",
            ) from exc

        raw_final_url = response.geturl() or ""
        try:
            final_url = normalize_url(raw_final_url)
        except ResolverError:
            final_url = raw_final_url
        return _Fetched(
            url=final_url,
            status=status,
            reason=str(reason).strip(),
            headers=headers,
            body=bytes(data[:max_bytes]),
            truncated=len(data) > max_bytes,
        )

    def _network_error(self, reason: Any, url: str) -> ResolverError:
        log.debug("Network error details for %s", redact_url(url), exc_info=reason)
        if isinstance(reason, ssl.SSLCertVerificationError):
            return ResolverError(
                "The server's HTTPS certificate could not be verified.",
                hint="The connection was stopped for your safety. Check your system date and network, or try another link.",
                code="certificate_error",
            )
        if isinstance(reason, ssl.SSLError):
            return ResolverError(
                "A secure connection to the server could not be made.",
                hint="Try again in a moment. If it keeps failing, the site's HTTPS setup may be the problem.",
                code="tls_error",
            )
        if isinstance(reason, socket.gaierror):
            return ResolverError(
                "Could not find the server. Check the link and your internet connection.",
                hint="Make sure the site name is spelled correctly, then try again.",
                code="dns_error",
            )
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return ResolverError(
                "The server took too long to respond.",
                hint="Check your internet connection, or try again in a moment.",
                code="timeout",
            )
        if isinstance(reason, ConnectionRefusedError):
            return ResolverError(
                "The server refused the connection.",
                hint="The site may be down or blocked on this network. Try again later.",
                code="connection_refused",
            )
        if isinstance(reason, ConnectionResetError):
            return ResolverError(
                "The server closed the connection.",
                hint="Try again in a moment. A firewall or VPN may be interrupting the connection.",
                code="connection_reset",
            )
        return ResolverError(
            "Could not connect to the server.",
            hint="Check your internet connection and the link, then try again.",
            code="network_error",
        )


    def resolve(self, raw_url: str) -> ResolveResult:
        """Detect the provider for *raw_url* and resolve it through that provider."""
        try:
            from .providers import ProviderContext, detect_provider

            request_url = normalize_url(raw_url)
            display_url = normalize_url(raw_url, keep_fragment=True)
            input_host = host_from_url(request_url)
            try:
                provider = detect_provider(request_url)
            except ProviderError:
                raise
            except Exception as exc:
                log.warning("Provider detection failed: %s", type(exc).__name__)
                raise ProviderError(
                    "A provider could not check this link.",
                    hint="Try again later, or paste a direct file link.",
                    kind="contract",
                ) from None
            if provider is None:
                log.info("Resolving %s", redact_url(request_url))
                result = self._resolve(
                    raw_url,
                    provider_name="Other site",
                    host_override=input_host,
                    log_start=False,
                )
            else:
                log.info("Resolving %s link: %s", provider.name, redact_url(request_url))
                try:
                    detection = provider.detect(display_url)
                except ProviderError:
                    raise
                except Exception as exc:
                    log.warning(
                        "Provider %s detection failed: %s", provider.id, type(exc).__name__
                    )
                    raise ProviderError(
                        f"{provider.name} could not read this link.",
                        kind="contract",
                        provider=provider.name,
                    ) from None
                if detection is None:
                    detection = DetectedLink(
                        provider_id=provider.id,
                        url=display_url,
                        host=input_host,
                        kind="unknown",
                    )
                else:
                    detection = validate_detected_link(
                        detection, provider, expected_url=display_url
                    )
                ctx = ProviderContext(
                    _resolver=self,
                    provider=provider,
                    input_url=display_url,
                    input_host=input_host,
                    detection=detection,
                )
                try:
                    result = provider.resolve(ctx)
                except ResolverError as exc:
                    secrets = ctx.secret_values()
                    if secrets:
                        message = redact_secrets_text(exc.message, secrets) or exc.message
                        hint = redact_secrets_text(exc.hint, secrets)
                        if message != exc.message or hint != exc.hint:
                            exc.message = message
                            exc.hint = hint
                            exc.args = (message,)
                    raise
                except Exception as exc:
                    log.warning(
                        "Provider %s failed with an internal error: %s",
                        provider.id,
                        type(exc).__name__,
                    )
                    raise ProviderError(
                        f"{provider.name} failed with an internal error.",
                        hint="Try again later, or open the link in your browser.",
                        kind="internal",
                        provider=provider.name,
                    ) from None
                result = validate_provider_result(
                    result,
                    provider,
                    secrets=ctx.secret_values(),
                    input_host=input_host,
                    expected_input_url=display_url,
                )
            self._log_result(result)
            return result
        except ResolverError as exc:
            log.warning("Resolve failed (%s): %s", exc.code, exc.message)
            raise

    def _resolve(
        self,
        raw_url: str,
        *,
        provider_name: str = "Other site",
        host_override: str | None = None,
        log_start: bool = True,
        credential_headers: Mapping[str, str] | None = None,
        credential_hosts: tuple[str, ...] = (),
    ) -> ResolveResult:
        options = self.options
        input_url = normalize_url(raw_url)
        if log_start:
            log.info("Resolving %s", redact_url(input_url))
        redirects: list[RedirectHop] = []
        visited: set[str] = {input_url}
        probe_credentials = {
            "credential_headers": credential_headers,
            "credential_hosts": credential_hosts,
        }

        response = self._fetch(
            input_url,
            range_header=RANGE_PROBE,
            max_bytes=options.sniff_bytes,
            redirects=redirects,
            seen={input_url},
            **probe_credentials,
        )
        if response.status == 416:
            log.info(
                "Server rejected the one-byte range check; trying a normal GET with a small body limit."
            )
            redirects.clear()
            response = self._fetch(
                input_url,
                range_header=None,
                max_bytes=options.sniff_bytes,
                redirects=redirects,
                seen={input_url},
                **probe_credentials,
            )

        landing_page: _PageInfo | None = None
        page: _PageInfo | None = None
        discovered = False
        parsed_content_type = ""
        charset: str | None = None
        body = b""
        is_html = False

        for depth in range(options.max_discovered_links + 1):
            visited.update(hop.to_url for hop in redirects)
            visited.add(response.url)
            parsed_content_type, charset = _parse_content_type(
                response.headers.get("Content-Type")
            )
            body = _decoded_body(
                response.body, response.headers.get("Content-Encoding")
            )
            page = None
            is_html = _looks_html(parsed_content_type, body)
            if is_html:
                html = _decode_html(body, charset)
                page = _scan_page(html, response.url)
                if response.status == 206 or response.truncated:
                    # The probe read only a small part of this HTML (either the
                    # server honored Range, or the page is larger than the probe).
                    log.info(
                        "HTML page needs a full read; fetching it without Range (capped at %d bytes).",
                        options.max_html_bytes,
                    )
                    remaining = options.max_redirects - len(redirects)
                    if remaining <= 0:
                        raise ResolverError(
                            f"The link redirected more than {options.max_redirects} times.",
                            hint="The link may be broken. Ask the uploader for a fresh link.",
                            code="too_many_redirects",
                        )
                    response = self._fetch(
                        response.url,
                        range_header=None,
                        max_bytes=options.max_html_bytes,
                        redirects=redirects,
                        seen={response.url},
                        budget=remaining,
                        **probe_credentials,
                    )
                    parsed_content_type, charset = _parse_content_type(
                        response.headers.get("Content-Type")
                    )
                    body = _decoded_body(
                        response.body, response.headers.get("Content-Encoding")
                    )
                    is_html = True
                    page = _scan_page(_decode_html(body, charset), response.url)

                if landing_page is None:
                    landing_page = page
                direct = page.direct_link
                if (
                    direct
                    and depth < options.max_discovered_links
                    and direct not in visited
                    and direct != response.url
                    and response.status < 400
                ):
                    visited.add(direct)
                    log.info(
                        "Page exposes a ready download link; checking it: %s",
                        redact_url(direct),
                    )
                    remaining = options.max_redirects - len(redirects)
                    if remaining <= 0:
                        raise ResolverError(
                            f"The link redirected more than {options.max_redirects} times.",
                            hint="The link may be broken. Ask the uploader for a fresh link.",
                            code="too_many_redirects",
                        )
                    response = self._fetch(
                        direct,
                        range_header=RANGE_PROBE,
                        max_bytes=options.sniff_bytes,
                        redirects=redirects,
                        seen={direct},
                        budget=remaining,
                        **probe_credentials,
                    )
                    if response.status == 416:
                        response = self._fetch(
                            direct,
                            range_header=None,
                            max_bytes=options.sniff_bytes,
                            redirects=redirects,
                            seen={direct},
                            budget=options.max_redirects - len(redirects),
                            **probe_credentials,
                        )
                    discovered = True
                    continue
            break

        final_url = response.url
        status = response.status
        reason = response.reason
        display_content_type = (
            (response.headers.get("Content-Type") or parsed_content_type or "").strip()
        )
        disposition, cd_filename = _parse_content_disposition(
            response.headers.get("Content-Disposition")
        )
        expiry = detect_signed_expiry(final_url)
        signed_url = _looks_like_signed_url(final_url)
        now = datetime.now(timezone.utc)
        viking_page = bool(
            is_vikingfile_url(final_url)
            or is_vikingfile_url(input_url)
            or (page is not None and page.looks_vikingfile)
        )
        used_cookies = bool(
            options.cookie_jar is not None
            and getattr(options.cookie_jar, "used_hosts", None)
        )

        attachment = disposition == "attachment"
        has_range_total = bool((response.headers.get("Content-Range") or "").strip())
        if is_html and not attachment:
            kind = ContentKind.WEBPAGE
        elif status < 200 or status >= 300 or status in (204, 205):
            kind = ContentKind.OTHER
        elif attachment or cd_filename or _is_file_type(
            parsed_content_type, final_url, cd_filename
        ):
            kind = ContentKind.FILE
        elif status == 206 and has_range_total:
            # A 206 with a byte range total is a partial file response, even
            # when the server sends no Content-Type and the URL has no suffix.
            kind = ContentKind.FILE
        else:
            kind = ContentKind.OTHER

        result = ResolveResult(
            input_url=input_url,
            final_url=final_url,
            status=status,
            reason=reason,
            kind=kind,
            content_type=display_content_type or None,
            redirects=list(redirects),
            signed_expiry=expiry,
            vikingfile_page=viking_page,
            session_label=options.session_label if used_cookies else None,
            used_cookies=used_cookies,
            provider_name=provider_name,
            host=host_override or host_from_url(input_url),
        )
        notes: list[str] = []
        page_filename = page.filename if page is not None else None
        page_size_label = (
            f"{page.size_text} (as listed by VikingFile)"
            if page is not None and page.size_text and not page.looks_error
            else None
        )

        # ---- Error replies -------------------------------------------------
        if status < 200 or status >= 300 or status in (204, 205):
            result.state = ResolveState.FAILED
            if status in (204, 205):
                result.state = ResolveState.NEEDS_ACTION
                result.message = f"The server returned HTTP {status} with no content."
                result.hint = (
                    "There is no file at this address. Paste the original VikingFile "
                    "page or a direct file link."
                )
            elif expiry is not None and expiry <= now and status in (401, 403, 410):
                result.message = (
                    f"The signed download link expired at {format_local_time(expiry)}."
                )
                result.hint = (
                    f"It expired {format_remaining(expiry, now)}. Resolve the original "
                    "VikingFile link again to get a fresh URL."
                )
            elif 300 <= status < 400:
                result.message = (
                    f"The server returned HTTP {status} without a usable redirect."
                )
                result.hint = "The link may be broken. Ask the uploader for a new link."
            elif status == 401:
                result.message = "The server says this link needs a sign-in (HTTP 401)."
                if used_cookies:
                    result.hint = (
                        "Your browser session may have expired. Sign in to VikingFile "
                        "again in your browser, then resolve again."
                    )
                else:
                    result.hint = (
                        "Sign in to VikingFile in your browser, tick “Use my VikingFile "
                        "sign-in from a browser”, then resolve again."
                    )
            elif status == 403:
                result.message = "Access was denied (HTTP 403)."
                result.hint = (
                    "The link may have expired, or the server may block automated "
                    "requests. Resolve the original VikingFile link again, or open it "
                    "in your browser."
                )
            elif status == 404:
                if page is not None and page.looks_error and (viking_page or page.looks_vikingfile):
                    result.message = "VikingFile reports that this file was not found."
                    result.hint = (
                        "The file may have expired after 15 days without a download, "
                        "or the uploader removed it. Ask the uploader for a new link."
                    )
                else:
                    result.message = (
                        "The server reports that the file was not found (HTTP 404)."
                    )
                    result.hint = (
                        "Check the link for typos. If it worked before, the file may "
                        "have expired or been removed."
                    )
            elif status == 410:
                result.message = "This link has expired or the file was removed (HTTP 410)."
                result.hint = (
                    "Resolve the original VikingFile link again. If it still fails, ask "
                    "the uploader for a new link."
                )
            elif status == 429:
                result.message = "The server is limiting requests (HTTP 429)."
                result.hint = "Wait a minute, then try again."
            elif 500 <= status <= 599:
                result.message = f"The server had a problem (HTTP {status})."
                result.hint = "This is usually temporary. Try again in a moment."
            else:
                result.message = f"The server returned HTTP {status}."
                result.hint = "Check the link, or try again in a moment."
            result.filename = None
            if page_size_label and viking_page and page is not None and not page.looks_error:
                result.size_display = page_size_label
            result.notes.extend(notes)
            return result

        # ---- HTML page -----------------------------------------------------
        if kind is ContentKind.WEBPAGE and page is not None:
            path = urllib.parse.urlsplit(final_url).path.rstrip("/").lower()
            is_login = bool(viking_page and path.endswith("/login"))
            if page.looks_error and (viking_page or page.looks_vikingfile):
                result.state = ResolveState.FAILED
                result.message = "VikingFile says this file is not available."
                result.hint = (
                    "It may have expired after 15 days without a download, or the "
                    "uploader removed it. Ask the uploader for a new link."
                )
            elif is_login:
                result.state = ResolveState.NEEDS_ACTION
                result.message = "The link led to the VikingFile sign-in page, not a file."
                result.hint = (
                    "Sign in to VikingFile in your browser, tick “Use my VikingFile "
                    "sign-in from a browser”, then resolve again."
                )
            elif viking_page or page.looks_vikingfile:
                result.state = ResolveState.NEEDS_ACTION
                result.message = "This is a VikingFile web page, not the file yet."
                if page.captcha:
                    result.hint = (
                        "VikingFile asks for a Cloudflare verification before it gives "
                        "the download link. Select Open in browser and complete that step "
                        "there; this app does not solve captchas. Then copy the final "
                        "download link and paste it here."
                    )
                else:
                    result.hint = (
                        "The page did not contain a ready download link. Select Open in "
                        "browser, or paste the final download link here."
                    )
                result.filename = page_filename
                result.size_display = page_size_label
                if page_filename:
                    notes.append(
                        "The file name and size come from the VikingFile page; the page "
                        "itself is not the file."
                    )
            else:
                result.state = ResolveState.NEEDS_ACTION
                result.message = "The link leads to an HTML web page, not an actual file."
                if page.captcha:
                    result.hint = (
                        "This page uses a browser verification step (Cloudflare "
                        "Turnstile). Select Open in browser, complete it there, copy the "
                        "final file link, then paste it here."
                    )
                else:
                    result.hint = (
                        "This site is not one of the supported providers for automatic "
                        "resolution. Select Open in browser and copy the final file "
                        "link, or paste a direct file link here."
                    )
                if cd_filename:
                    result.filename = cd_filename
            result.notes.extend(notes)
            return result

        # ---- Non-file, non-HTML response ----------------------------------
        if kind is ContentKind.OTHER:
            result.state = ResolveState.NEEDS_ACTION
            result.message = (
                "The server returned a non-file response "
                f"({parsed_content_type or 'unknown content type'})."
            )
            result.hint = (
                "This address may be an API endpoint or an error page. Paste a direct "
                "file link or the original share page."
            )
            result.filename = cd_filename
            result.notes.extend(notes)
            return result

        # ---- Actual file ---------------------------------------------------
        result.state = ResolveState.READY
        result.kind = ContentKind.FILE

        size_bytes: int | None = None
        content_range = (response.headers.get("Content-Range") or "").strip()
        range_match = re.match(
            r"bytes\s+\d+-\d+/(\d+)\s*$", content_range, re.IGNORECASE
        )
        if range_match:
            size_bytes = int(range_match.group(1))
        elif status == 200:
            raw_length = (response.headers.get("Content-Length") or "").strip()
            if raw_length.isdigit():
                size_bytes = int(raw_length)

        url_name = _filename_from_url(final_url)
        landing_filename = landing_page.filename if landing_page is not None else None
        landing_size_label = (
            f"{landing_page.size_text} (as listed by VikingFile)"
            if landing_page is not None
            and landing_page.size_text
            and not landing_page.looks_error
            else None
        )
        if cd_filename:
            filename = cd_filename
        elif _url_has_file_extension(final_url) and url_name:
            filename = url_name
        elif landing_filename:
            filename = landing_filename
            notes.append("The file name comes from the VikingFile page.")
        elif url_name:
            filename = url_name
        else:
            filename = "Unknown file"
            notes.append("The server did not provide a file name.")

        result.filename = filename
        result.size_bytes = size_bytes
        if size_bytes is not None:
            result.size_display = format_bytes(size_bytes)
        elif landing_size_label:
            result.size_display = landing_size_label
            notes.append(
                "The server did not state the full byte size, so the size shown "
                "comes from the VikingFile page."
            )
        else:
            result.size_display = "Unknown"
            notes.append("The server did not state the full file size.")

        if discovered and used_cookies:
            result.message = "Found the direct file link with your browser session."
        elif discovered:
            result.message = "Found the direct file link on the VikingFile page."
        elif used_cookies:
            result.message = "Direct file link resolved with your browser session."
        else:
            result.message = "Direct file link resolved."

        if expiry is not None:
            if expiry <= now:
                result.hint = (
                    f"Temporary link: its signed expiry time was "
                    f"{format_local_time(expiry)}, but the server still served the "
                    "file. Use it now or resolve again."
                )
            else:
                result.hint = (
                    f"Temporary link: expires {format_local_time(expiry)} "
                    f"({format_remaining(expiry, now)}). Copy it or open it in FDM soon."
                )
        elif signed_url:
            result.hint = (
                "Temporary signed link: the server did not state when it expires. "
                "Use it soon, or resolve the original link again."
            )

        if status == 206:
            notes.append(
                "The file was confirmed with a one-byte range request (HTTP 206). "
                "A normal download returns HTTP 200."
            )
        if used_cookies and options.session_label:
            notes.append(f"Browser session used: {options.session_label}.")
        elif options.cookie_jar is not None:
            notes.append("Browser cookies were not sent to the final download host.")

        result.notes.extend(notes)
        result.session_label = options.session_label if used_cookies else None
        return result

    @staticmethod
    def _log_result(result: ResolveResult) -> None:
        level = logging.INFO if result.state is ResolveState.READY else logging.WARNING
        log.log(
            level,
            "Result: %s; provider=%s; host=%s; status=%s; kind=%s; filename=%s; size=%s; final=%s",
            result.state.value,
            result.provider_name or "unknown",
            result.host or "n/a",
            result.status_text,
            result.kind.value,
            result.filename or "n/a",
            result.size_display or "n/a",
            redact_url(result.final_url),
        )
