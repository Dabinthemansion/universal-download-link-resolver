"""BZZHR provider using the site's public HTMX download button flow.

BZZHR (bzzhr.co, bzzhr.to) and its official buzzheavier.com mirror have no
documented download API. A public share page holds a signed HTMX download
button, and the button request answers with ``HX-Redirect`` and the direct CDN
file address. The app sends the same HTMX request headers as the page's own
button. It reads no browser cookies and never solves or bypasses a Cloudflare
check. When BZZHR shows a browser check or the flow changes, the result stays
Action needed with Open in browser.
"""

from __future__ import annotations

import html
import re
import urllib.parse

from ..models import ContentKind, ResolveResult, ResolveState
from .base import (
    ApiResponse,
    HostMatcher,
    LinkInfo,
    Provider,
    ProviderCapabilities,
    ProviderContext,
    clean_filename,
    host_from_url,
    safe_http_url,
    validate_endpoint,
)

_FILE_ID_RE = re.compile(r"^[A-Za-z0-9]{4,64}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_RESERVED_SEGMENTS = frozenset(
    {
        "about",
        "account",
        "api",
        "assets",
        "blog",
        "contact",
        "developers",
        "download",
        "faq",
        "favicon.ico",
        "folder",
        "folders",
        "help",
        "index",
        "login",
        "logout",
        "notfound",
        "pricing",
        "privacy",
        "proxy",
        "recovery",
        "register",
        "report",
        "robots.txt",
        "signup",
        "speedtest",
        "static",
        "terms",
        "tos",
        "upload",
    }
)
_GENERIC_NAMES = frozenset(
    {
        "bzzhr",
        "bzzhr.co",
        "bzzhr.to",
        "buzzheavier",
        "buzzheavier.com",
        "fast and reliable file hosting service",
        "just a moment",
        "just a moment...",
        "not found",
    }
)
_HX_GET_RE = re.compile(r"""\bhx-get\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_FILE_NAME_RE = re.compile(
    r"""<[^>]+\bclass\s*=\s*["'][^"']*\bfile-name\b[^"']*["'][^>]*>([^<]+)<""",
    re.IGNORECASE,
)
_TITLE_RE = re.compile(r"<title[^>]*>([^<]+)</title>", re.IGNORECASE)
_SITE_SUFFIX_RE = re.compile(
    r"\s+[-–—|]\s+(?:bzzhr(?:\.(?:co|to))?|buzzheavier(?:\.com)?)\s*$", re.IGNORECASE
)
_SITE_BRAND_PREFIX_RE = re.compile(
    r"^(?:bzzhr(?:\.(?:co|to))?|buzzheavier(?:\.com)?)\s*[-–—|:]\s+\S", re.IGNORECASE
)
_MISSING_MARKERS = (
    "returned to the void",
    "file not found",
    "file was deleted",
    "no longer exists",
    "this one's ran out",
    "this one&#39;s ran out",
)
_INACTIVE_MARKERS = (
    "file is inactive",
    "file has been inactivated",
    "inactive file",
    "this file is inactive",
)
_CHALLENGE_MARKERS = (
    "just a moment",
    "challenge-running",
    "challenge-platform",
    "cf-chl",
)


def _https_input(url: str) -> tuple[str, bool]:
    """Return an HTTPS version of a link and whether it was changed."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() == "https":
        return url, False
    fixed = urllib.parse.urlunsplit(
        ("https", parts.netloc, parts.path, parts.query, parts.fragment)
    )
    return fixed, True


def _bare_host(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def _parse_link(url: str) -> tuple[str, str | None]:
    """Return (kind, file_id) for one BZZHR link."""
    parts = urllib.parse.urlsplit(url)
    segments = [urllib.parse.unquote(item) for item in parts.path.split("/") if item]
    if not segments:
        return "root", None
    if len(segments) != 1:
        return "unsupported", None
    code = segments[0]
    if code.lower() in _RESERVED_SEGMENTS or not _FILE_ID_RE.fullmatch(code):
        return "unknown", None
    return "file", code


def _is_challenge(response: ApiResponse) -> bool:
    """Return True when Cloudflare answered with a browser check page."""
    if (response.headers.get("cf-mitigated") or "").strip().lower() == "challenge":
        return True
    if response.status in (403, 429, 503):
        head = response.body[:8192].decode("utf-8", "replace").lower()
        return any(marker in head for marker in _CHALLENGE_MARKERS)
    return False


def _page_says_missing(response: ApiResponse) -> bool:
    if response.status not in (200, 404, 410):
        return False
    text = response.body[:65536].decode("utf-8", "replace").lower()
    return any(marker in text for marker in _MISSING_MARKERS)


def _page_says_inactive(response: ApiResponse) -> bool:
    if response.status == 603:
        return True
    head = response.body[:4096].decode("utf-8", "replace").lower()
    return any(marker in head for marker in _INACTIVE_MARKERS)


def _looks_html(response: ApiResponse) -> bool:
    content_type = (response.headers.get("content-type") or "").lower()
    if "html" in content_type:
        return True
    return response.body.lstrip()[:1] == b"<"


def _is_generic_name(name: str) -> bool:
    """Return True for site names and site taglines, not file names."""
    return name.lower() in _GENERIC_NAMES or bool(_SITE_BRAND_PREFIX_RE.match(name))


def _parse_page_filename(html_text: str) -> str | None:
    """Read the file name from the share page, or None when it is generic."""
    candidates: list[str] = []
    match = _FILE_NAME_RE.search(html_text)
    if match:
        candidates.append(match.group(1))
    title = _TITLE_RE.search(html_text)
    if title:
        candidates.append(title.group(1))
    for raw in candidates:
        name = clean_filename(html.unescape(raw))
        if not name:
            continue
        stripped = _SITE_SUFFIX_RE.sub("", name).strip(" .")
        if stripped:
            name = stripped
        if _is_generic_name(name):
            continue
        return name
    return None


def _download_trigger(html_text: str, share_url: str, file_id: str) -> str:
    """Return the signed download button URL, or the direct /download path."""
    share_host = (urllib.parse.urlsplit(share_url).hostname or "").lower()
    candidates: list[tuple[int, str]] = []
    for raw in _HX_GET_RE.findall(html_text):
        value = html.unescape(raw).strip()
        if not value:
            continue
        checked = safe_http_url(urllib.parse.urljoin(share_url + "/", value))
        if checked is None:
            continue
        parts = urllib.parse.urlsplit(checked)
        host = (parts.hostname or "").lower()
        if host != share_host:
            continue
        if parts.scheme.lower() != "https" and host not in _LOOPBACK_HOSTS:
            continue
        if not parts.path.lower().endswith(f"/{file_id.lower()}/download"):
            continue
        alt = urllib.parse.parse_qs(parts.query).get("alt", [""])[0].lower() == "true"
        candidates.append((1 if alt else 0, checked))
    if candidates:
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]
    return share_url + "/download"


def _redirect_target(raw_value: str, share_url: str, file_id: str) -> str | None:
    """Validate the HX-Redirect value and reject a link back to the same page."""
    value = html.unescape(raw_value or "").strip()
    if not value:
        return None
    checked = safe_http_url(urllib.parse.urljoin(share_url + "/", value))
    if checked is None:
        return None
    share = urllib.parse.urlsplit(share_url)
    target = urllib.parse.urlsplit(checked)
    if (target.hostname or "").lower() == (share.hostname or "").lower():
        path = target.path.rstrip("/").lower()
        if path == share.path.rstrip("/").lower():
            return None
        if path.endswith(f"/{file_id.lower()}") and not target.query:
            return None
    return checked


class BzzhrProvider(Provider):
    id = "bzzhr"
    name = "BZZHR"
    hosts = ("bzzhr.co", "bzzhr.to", "buzzheavier.com")
    # CDN hosts such as ts.bzzhr.to are not share pages. Keep them on the
    # generic direct-link path and never claim the share-page flow.
    host_matcher = HostMatcher(
        exact=(
            "bzzhr.co",
            "www.bzzhr.co",
            "bzzhr.to",
            "www.bzzhr.to",
            "buzzheavier.com",
            "www.buzzheavier.com",
        )
    )
    capabilities = ProviderCapabilities(
        link_detection=True,
        metadata=True,
        direct_download=True,
        browser_fallback=True,
        official_api=False,
        public_access=True,
    )

    def __init__(self, *, web_base: str | None = None) -> None:
        self.web_base = (
            validate_endpoint(web_base, label="BZZHR web endpoint") if web_base else None
        )

    def parse_link(self, url: str) -> LinkInfo:
        kind, code = _parse_link(url)
        return LinkInfo(kind=kind, identifier=code)

    def allowed_api_hosts(self) -> tuple[str, ...]:
        if self.web_base:
            return (host_from_url(self.web_base),)
        return self.hosts

    def _browser_result(
        self,
        ctx: ProviderContext,
        *,
        message: str,
        hint: str,
        filename: str | None = None,
        notes: tuple[str, ...] = (),
        final_url: str | None = None,
        status: int = 0,
        reason: str = "",
    ) -> ResolveResult:
        upgraded_url, _ = _https_input(ctx.input_url)
        return ctx.make_result(
            state=ResolveState.NEEDS_ACTION,
            kind=ContentKind.OTHER,
            status=status,
            reason=reason or "Browser flow",
            final_url=final_url or upgraded_url,
            filename=filename,
            message=message,
            hint=hint,
            notes=tuple(notes),
        )

    def _cloudflare_fallback(
        self,
        ctx: ProviderContext,
        response: ApiResponse,
        *,
        stage: str,
        final_url: str,
        notes: list[str],
        filename: str | None = None,
    ) -> ResolveResult:
        if stage == "page":
            target, subject = "the file page", "The share page"
        else:
            target, subject = "the download link", "The download button request"
        return self._browser_result(
            ctx,
            filename=filename,
            message=f"BZZHR showed a Cloudflare browser check instead of {target}.",
            hint=(
                "Select Open in browser to open the BZZHR page and download the file "
                "there. The app does not solve or bypass the check and reads no "
                "browser cookies."
            ),
            final_url=final_url,
            notes=(
                *notes,
                f"{subject} returned a Cloudflare challenge (HTTP {response.status}).",
                "No file bytes were downloaded.",
            ),
        )

    def _raise_file_error(self, ctx: ProviderContext, response: ApiResponse) -> None:
        if response.status in (404, 410) or _page_says_missing(response):
            raise ctx.provider_error(
                "not_found",
                "BZZHR says this file was not found or has expired.",
                hint=(
                    "Check the link, or ask the uploader for a new one. Free BZZHR files "
                    "can expire without downloads. If the uploader gave another mirror, "
                    "try the same file ID on bzzhr.co, bzzhr.to or buzzheavier.com."
                ),
            )
        if _page_says_inactive(response):
            raise ctx.provider_error(
                "unavailable",
                "BZZHR says this file is inactive or has expired.",
                hint="Ask the uploader for a new link, or open the BZZHR page in your browser.",
            )

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        detection = ctx.detection
        input_host = (urllib.parse.urlsplit(ctx.input_url).hostname or "").lower().rstrip(".")
        bare_host = input_host[4:] if input_host.startswith("www.") else input_host
        notes: list[str] = []
        if input_host.startswith("www.") and bare_host:
            notes.append(f"The www. host was changed to https://{bare_host}.")
        if detection.url.lower().startswith("http://"):
            notes.append("The http:// link was changed to https://.")
        if (
            detection.kind != "file"
            or not detection.identifier
            or not _FILE_ID_RE.fullmatch(detection.identifier)
        ):
            return self._browser_result(
                ctx,
                message="This BZZHR link is not a single-file share link.",
                hint=(
                    "Paste a BZZHR file link such as https://bzzhr.co/FILE_ID, "
                    "or select Open in browser."
                ),
                notes=("This app resolves one file at a time.", *notes),
            )

        file_id = detection.identifier
        quoted_id = urllib.parse.quote(file_id, safe="")
        origin = self.web_base or f"https://{bare_host}"
        share_url = f"{origin}/{quoted_id}"
        public_url = f"https://{bare_host}/{quoted_id}"

        page_headers = {
            "Accept": "text/html, */*",
            "HX-Request": "true",
            "HX-Current-URL": share_url,
            "Referer": share_url,
        }
        page = ctx.api_request("GET", share_url, headers=page_headers)
        if _is_challenge(page):
            return self._cloudflare_fallback(
                ctx, page, stage="page", final_url=public_url, notes=notes
            )
        self._raise_file_error(ctx, page)
        if page.status != 200 or not _looks_html(page):
            if page.status == 429:
                message = "BZZHR is limiting requests right now (HTTP 429)."
                hint = "Wait a minute, then try again, or select Open in browser."
            else:
                message = f"BZZHR returned an unexpected reply (HTTP {page.status})."
                hint = (
                    "Try again in a moment, or select Open in browser to open the BZZHR "
                    "page."
                )
            return self._browser_result(
                ctx,
                message=message,
                hint=hint,
                final_url=public_url,
                notes=(
                    *notes,
                    "No direct file link was returned.",
                    "No file bytes were downloaded.",
                ),
            )

        html_text = page.body.decode("utf-8", "replace")
        page_filename = _parse_page_filename(html_text)
        trigger_url = _download_trigger(html_text, share_url, file_id)
        share_parts = urllib.parse.urlsplit(share_url)
        trigger_headers = {
            "Accept": "*/*",
            "HX-Request": "true",
            "HX-Current-URL": share_url,
            "HX-Target": "server-links",
            "HX-Trigger": "dl-btn",
            "Referer": share_url,
            "Origin": f"{share_parts.scheme}://{share_parts.netloc}",
        }
        trigger = ctx.api_request("GET", trigger_url, headers=trigger_headers)
        if _is_challenge(trigger):
            return self._cloudflare_fallback(
                ctx,
                trigger,
                stage="button",
                final_url=public_url,
                notes=notes,
                filename=page_filename,
            )
        self._raise_file_error(ctx, trigger)

        raw_redirect = (
            trigger.headers.get("hx-redirect") or trigger.headers.get("location") or ""
        )
        direct_url = _redirect_target(raw_redirect, share_url, file_id)
        if direct_url is None:
            if trigger.status == 429:
                message = "BZZHR is limiting requests right now (HTTP 429)."
                hint = "Wait a minute, then try again, or select Open in browser."
            else:
                message = "BZZHR did not return a direct file link."
                hint = "Select Open in browser to download the file on BZZHR's page."
            return self._browser_result(
                ctx,
                filename=page_filename,
                message=message,
                hint=hint,
                final_url=public_url,
                notes=(
                    *notes,
                    "The download button request returned "
                    f"HTTP {trigger.status} with no usable direct file redirect.",
                    "No file bytes were downloaded.",
                ),
            )

        result = ctx.probe(direct_url)
        if result.state is ResolveState.READY:
            if not result.filename and page_filename:
                ctx.apply_metadata(result, filename=page_filename)
            result.message = "Direct BZZHR file link resolved."
            result.notes = [
                *result.notes,
                *notes,
                "The direct link came from BZZHR's public download button request (HTMX).",
                "BZZHR CDN links are signed and may expire; resolve the share link "
                "again for a fresh link.",
            ]
            return result

        if result.state is ResolveState.NEEDS_ACTION and result.kind is ContentKind.WEBPAGE:
            message = "BZZHR's download server returned a web page instead of the file."
        else:
            message = "BZZHR returned a direct link, but the file check did not confirm a file."
        probe_notes = (
            [f"The direct file check returned HTTP {result.status_text}."]
            if result.status
            else ["The direct file check did not confirm a downloadable file."]
        )
        return self._browser_result(
            ctx,
            filename=page_filename or result.filename,
            message=message,
            hint="Select Open in browser to download the file on BZZHR's page.",
            final_url=public_url,
            status=result.status,
            reason=result.reason or "Browser flow",
            notes=(*notes, *probe_notes, "No file bytes were downloaded."),
        )
