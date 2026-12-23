"""DataNodes provider with browser fallback and optional metadata lookup.

DataNodes public links download through the website's browser flow. The site
shows a countdown and a robot check to signed-out visitors. Free accounts skip
the robot check but still have a wait and ads. The official file-info API can
read file details with a personal API key. The app does not call the
direct-link endpoint for public links because its public-link scope was not
verified. The docs say the file-check endpoint needs no key, but live
unauthenticated checks returned "Invalid key", so the app does not call that
endpoint either. The browser remains the download path, and the app never
solves captchas or bypasses verification steps.
"""

from __future__ import annotations

import re
import urllib.parse

from ..models import ContentKind, ResolveResult, ResolveState, ResolverError
from .base import (
    CredentialSpec,
    HostMatcher,
    LinkInfo,
    Provider,
    ProviderCapabilities,
    ProviderContext,
    clean_filename,
    host_from_url,
    parse_size,
    validate_endpoint,
)

_FILE_CODE_RE = re.compile(r"^[A-Za-z0-9]{4,64}$")
_RESERVED_SEGMENTS = frozenset(
    {
        "about",
        "account",
        "api",
        "app",
        "assets",
        "check_files",
        "contact",
        "d",
        "dmca",
        "download",
        "downloads",
        "faq",
        "file",
        "files",
        "folder",
        "folders",
        "links",
        "login",
        "logout",
        "maintenance",
        "pages",
        "premium",
        "privacy_policy",
        "register",
        "report",
        "report_file",
        "s",
        "static",
        "terms",
        "tos",
        "upload",
    }
)


def _parse_link(url: str) -> tuple[str, str | None, str | None]:
    """Return (kind, file_code_or_folder_id, filename_from_url)."""
    parts = urllib.parse.urlsplit(url)
    segments = [urllib.parse.unquote(item) for item in parts.path.split("/") if item]
    if not segments:
        return "unknown", None, None
    head = segments[0].lower()
    if head == "f" and len(segments) >= 2:
        return "folder", segments[1], None
    if head in _RESERVED_SEGMENTS:
        return "unknown", None, None
    code = segments[0]
    if not _FILE_CODE_RE.fullmatch(code):
        return "unknown", None, None
    filename = clean_filename(segments[1]) if len(segments) >= 2 else None
    return "file", code, filename


def _https_url(url: str) -> tuple[str, bool]:
    """Return an HTTPS version of a share URL and whether it was changed."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() == "https":
        return url, False
    fixed = urllib.parse.urlunsplit(
        ("https", parts.netloc, parts.path, parts.query, parts.fragment)
    )
    return fixed, True


def _as_status(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


class DataNodesProvider(Provider):
    id = "datanodes"
    name = "DataNodes"
    hosts = ("datanodes.to",)
    # Storage/CDN hosts such as s1.datanodes.to are direct URLs and go through
    # the generic direct-link probe instead of share-link parsing.
    host_matcher = HostMatcher(exact=("datanodes.to", "www.datanodes.to"))
    capabilities = ProviderCapabilities(
        link_detection=True,
        metadata=True,
        direct_download=False,
        browser_fallback=True,
        official_api=True,
        public_access=True,
    )

    def __init__(
        self,
        *,
        web_base: str = "https://datanodes.to",
        api_base: str | None = None,
        api_key_env: str = "DATANODES_API_KEY",
    ) -> None:
        self.web_base = validate_endpoint(web_base, label="DataNodes web endpoint")
        self.api_base = validate_endpoint(
            api_base if api_base is not None else self.web_base + "/api",
            label="DataNodes API endpoint",
        )
        self.api_key_env = api_key_env

    def parse_link(self, url: str) -> LinkInfo:
        kind, code, filename = _parse_link(url)
        return LinkInfo(kind=kind, identifier=code, filename=filename)

    def allowed_api_hosts(self) -> tuple[str, ...]:
        return (host_from_url(self.api_base),)

    def credentials(self) -> tuple[CredentialSpec, ...]:
        return (
            CredentialSpec(
                self.api_key_env,
                required=False,
                transport="query",
                allowed_hosts=self.allowed_api_hosts(),
                description="Optional DataNodes API key for file-info metadata only.",
            ),
        )

    @staticmethod
    def _base_notes() -> tuple[str, ...]:
        return (
            "DataNodes' direct-link and file-check endpoints are not used for public links.",
            "No file bytes were downloaded.",
        )

    def _browser_result(
        self,
        ctx: ProviderContext,
        *,
        filename: str | None = None,
        size_bytes: int | None = None,
        message: str | None = None,
        hint: str | None = None,
        notes: tuple[str, ...] = (),
        reason: str = "Browser flow",
    ) -> ResolveResult:
        final_url, upgraded = _https_url(ctx.input_url)
        note_list = list(notes)
        if upgraded:
            note_list.append("The http:// link was changed to https://.")
        return ctx.make_result(
            state=ResolveState.NEEDS_ACTION,
            kind=ContentKind.OTHER,
            reason=reason,
            final_url=final_url,
            filename=filename,
            size_bytes=size_bytes,
            message=message or "DataNodes public links need the browser download flow.",
            hint=hint
            or (
                "Select Open in browser to complete DataNodes' countdown and robot "
                "check (signed-out visitors only), then download the file there. Signed-in "
                "free accounts skip the robot check and keep the wait and ads. Set "
                f"{self.api_key_env} only to read file details from DataNodes' official API."
            ),
            notes=tuple(note_list),
        )

    def _api_fallback(
        self,
        ctx: ProviderContext,
        *,
        http_status: int,
        api_status: int | None,
        api_message: str,
        filename: str | None,
    ) -> ResolveResult:
        effective = api_status if api_status is not None and api_status != 200 else http_status
        text = api_message.lower()
        notes = list(self._base_notes())
        notes.append("File details could not be read from DataNodes' official API.")
        if (
            http_status == 429
            or effective == 429
            or any(
                phrase in text
                for phrase in ("rate limit", "too many requests", "limit exceeded", "rate_limit")
            )
        ):
            message = "DataNodes is limiting API requests right now."
            hint = "Wait a while, then try again, or select Open in browser to download the file there."
        elif (
            http_status == 401
            or effective == 401
            or "invalid key" in text
            or "api key" in text
        ):
            message = f"DataNodes did not accept {self.api_key_env}."
            hint = (
                f"Set a valid {self.api_key_env}, remove it to use the browser flow "
                "without a key, then try again. Select Open in browser to download the file there."
            )
        elif (
            effective in (401, 403)
            or "not allowed" in text
            or "permission" in text
            or "forbidden" in text
        ):
            message = "DataNodes did not allow this API request for the current key."
            hint = (
                "DataNodes may limit API features by account plan. Check "
                f"{self.api_key_env}, or select Open in browser to download the file there."
            )
        elif effective == 404 or "not found" in text or "no file" in text:
            message = "DataNodes did not return file details for this link."
            hint = (
                "The link may be expired or private, or the key may not have access "
                "to this file. Select Open in browser to check the link there."
            )
        elif http_status >= 500 or (api_status is not None and api_status >= 500):
            status = http_status if http_status != 200 else (api_status or 0)
            message = f"DataNodes file details are not available right now (HTTP {status})."
            hint = "Select Open in browser to download the file there, or try again later."
        else:
            detail = f" (HTTP {http_status})" if http_status else ""
            message = f"DataNodes could not return file details{detail}."
            hint = "Select Open in browser to download the file there, or try again later."
        return self._browser_result(
            ctx,
            filename=filename,
            message=message,
            hint=hint,
            notes=tuple(notes),
            reason="API check",
        )

    def _api_result(
        self, ctx: ProviderContext, code: str, api_key: str, filename_fallback: str | None
    ) -> ResolveResult:
        params = urllib.parse.urlencode({"file_code": code, "key": api_key})
        info_url = f"{self.api_base}/file/info?{params}"
        try:
            response = ctx.api_request("GET", info_url)
        except ResolverError:
            # Metadata is optional. A failed lookup must keep the browser
            # fallback available and must not expose the API URL or key.
            return self._browser_result(
                ctx,
                filename=filename_fallback,
                message="DataNodes file details could not be checked right now.",
                hint=(
                    "The metadata request failed. Select Open in browser to download "
                    "the file there, or try again later."
                ),
                notes=(
                    *self._base_notes(),
                    "File details could not be read from DataNodes' official API.",
                ),
                reason="API check",
            )
        payload: object = None
        if response.body:
            try:
                payload = response.json()
            except ResolverError:
                payload = None

        payload_status = _as_status(payload.get("status")) if isinstance(payload, dict) else None
        payload_message = (
            str(payload.get("msg") or "") if isinstance(payload, dict) else ""
        )
        if response.status != 200 or (
            payload_status is not None and payload_status != 200
        ):
            return self._api_fallback(
                ctx,
                http_status=response.status,
                api_status=payload_status,
                api_message=payload_message,
                filename=filename_fallback,
            )

        if not isinstance(payload, dict):
            return self._browser_result(
                ctx,
                filename=filename_fallback,
                message="DataNodes returned file details in an unexpected format.",
                hint=(
                    "Select Open in browser to download the file there, or try again "
                    "later. The app does not call DataNodes' direct-link or file-check "
                    "endpoints for public links."
                ),
                notes=(
                    *self._base_notes(),
                    "The metadata reply could not be read.",
                ),
                reason="API check",
            )

        lowered = payload_message.lower()
        if any(phrase in lowered for phrase in ("invalid key", "not allowed", "rate limit", "too many requests")):
            return self._api_fallback(
                ctx,
                http_status=response.status,
                api_status=payload_status,
                api_message=payload_message,
                filename=filename_fallback,
            )

        data = payload.get("result")
        entry: dict[str, object] | None = None
        uncoded: dict[str, object] | None = None
        if isinstance(data, dict):
            item_code = str(data.get("filecode") or data.get("file_code") or "")
            if not item_code or item_code.lower() == code.lower():
                entry = data
        elif isinstance(data, list):
            for item in data:
                if not isinstance(item, dict):
                    continue
                item_code = str(item.get("filecode") or item.get("file_code") or "")
                if not item_code:
                    if uncoded is None:
                        uncoded = item
                    continue
                if item_code.lower() == code.lower():
                    entry = item
                    break
            if entry is None:
                entry = uncoded

        if not isinstance(entry, dict):
            return self._browser_result(
                ctx,
                filename=filename_fallback,
                message="DataNodes did not return file details for this link.",
                hint=(
                    "The link may be expired or private, or the key may not have access "
                    "to this file. Select Open in browser to check the link there."
                ),
                notes=(
                    *self._base_notes(),
                    "File details came from DataNodes' official API.",
                ),
                reason="API check",
            )

        entry_status = _as_status(entry.get("status"))
        if entry_status is not None and entry_status != 200:
            return self._api_fallback(
                ctx,
                http_status=response.status,
                api_status=entry_status,
                api_message=payload_message,
                filename=filename_fallback,
            )

        name = clean_filename(entry.get("name")) or filename_fallback
        size = parse_size(entry.get("size"))
        if name is None and size is None:
            return self._browser_result(
                ctx,
                message="DataNodes did not return file details for this link.",
                hint=(
                    "The link may be expired or private, or the key may not have access "
                    "to this file. Select Open in browser to check the link there."
                ),
                notes=(
                    *self._base_notes(),
                    "File details came from DataNodes' official API.",
                ),
                reason="API check",
            )

        return self._browser_result(
            ctx,
            filename=name,
            size_bytes=size,
            message="DataNodes file details loaded. The download still uses the browser.",
            hint=(
                "Select Open in browser to complete DataNodes' countdown and robot "
                "check (signed-out visitors only), then download the file there. Signed-in "
                "free accounts skip the robot check and keep the wait and ads. The app does "
                "not call DataNodes' direct-link or file-check endpoints for public links."
            ),
            notes=(
                "File details came from DataNodes' official API.",
                f"Your {self.api_key_env} was sent only to the DataNodes API host as the "
                "documented HTTPS query parameter and is never part of the final URL or "
                "shared with the browser or FDM.",
                "DataNodes' direct-link and file-check endpoints are not used for public links.",
                "No file bytes were downloaded.",
            ),
            reason="API check",
        )

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        kind = ctx.detection.kind
        code = ctx.detection.identifier
        filename = ctx.detection.filename
        if kind == "folder":
            return self._browser_result(
                ctx,
                message="DataNodes folder links are not supported for single-file resolving.",
                hint=(
                    "Select Open in browser to view the folder and download its files "
                    "there, or paste a DataNodes file link."
                ),
                notes=("This app resolves one file at a time.",),
            )
        if kind != "file" or not code:
            return self._browser_result(
                ctx,
                message="This DataNodes link is not a single-file share link.",
                hint=(
                    "Paste a DataNodes file link such as https://datanodes.to/CODE or "
                    "https://datanodes.to/CODE/filename, or select Open in browser."
                ),
            )

        api_key = ctx.credential(self.api_key_env)
        if not api_key:
            return self._browser_result(
                ctx,
                filename=filename,
                notes=(
                    "The app does not solve captchas or bypass verification steps.",
                    "DataNodes' direct-link and file-check endpoints are not used for public links.",
                    "No file bytes were downloaded.",
                ),
            )
        return self._api_result(ctx, code, api_key, filename)
