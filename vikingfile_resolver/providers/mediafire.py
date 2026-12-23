"""MediaFire provider using MediaFire's official Core API."""

from __future__ import annotations

import re
import urllib.parse

from ..models import ContentKind, ResolveResult, ResolveState, ResolverError
from .base import (
    ApiResponse,
    CredentialSpec,
    HostMatcher,
    LinkInfo,
    Provider,
    ProviderCapabilities,
    ProviderContext,
    clean_filename,
    host_from_url,
    parse_size,
    safe_http_url,
    validate_endpoint,
)

_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _parse_link(url: str) -> tuple[str, str | None]:
    parts = urllib.parse.urlsplit(url)
    segments = [urllib.parse.unquote(item) for item in parts.path.split("/") if item]
    if segments:
        head = segments[0].lower()
        if head in ("folder", "folders") and len(segments) >= 2:
            return "folder", segments[1]
        if head in ("file", "download", "view") and len(segments) >= 2:
            return "file", segments[1]
    query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
    for key in ("quickkey", "quick_key"):
        value = query.get(key)
        if value:
            return "file", value
    return "unknown", None


class MediaFireProvider(Provider):
    id = "mediafire"
    name = "MediaFire"
    hosts = ("mediafire.com",)
    # Direct download hosts such as download123.mediafire.com are generic
    # direct links; only these share-page hosts use MediaFire link parsing.
    host_matcher = HostMatcher(
        exact=("mediafire.com", "www.mediafire.com", "app.mediafire.com", "m.mediafire.com")
    )
    capabilities = ProviderCapabilities(
        link_detection=True,
        metadata=True,
        direct_download=True,
        browser_fallback=True,
        official_api=True,
        public_access=True,
    )

    def __init__(
        self,
        *,
        api_base: str = "https://www.mediafire.com",
        session_token_env: str = "MEDIAFIRE_SESSION_TOKEN",
    ) -> None:
        self.api_base = validate_endpoint(api_base, label="MediaFire API endpoint")
        self.session_token_env = session_token_env

    def parse_link(self, url: str) -> LinkInfo:
        kind, quick_key = _parse_link(url)
        return LinkInfo(kind=kind, identifier=quick_key)

    def allowed_api_hosts(self) -> tuple[str, ...]:
        return (host_from_url(self.api_base),)

    def credentials(self) -> tuple[CredentialSpec, ...]:
        return (
            CredentialSpec(
                self.session_token_env,
                required=False,
                transport="form",
                allowed_hosts=self.allowed_api_hosts(),
                description="Optional MediaFire session token for direct-link retrieval.",
            ),
        )

    def _endpoint(self, name: str) -> str:
        return f"{self.api_base}/api/unversioned/file/{name}"

    @staticmethod
    def _parse_response(response: ApiResponse) -> dict:
        if not response.body:
            raise ResolverError(
                "MediaFire returned an empty API reply.",
                hint="Try again in a moment. The MediaFire API may have changed.",
                code="provider_bad_reply",
            )
        payload = response.json()
        if not isinstance(payload, dict):
            raise ResolverError(
                "MediaFire returned an unexpected API reply.",
                hint="Try again in a moment. The MediaFire API may have changed.",
                code="provider_bad_reply",
            )
        body = payload.get("response")
        if not isinstance(body, dict):
            raise ResolverError(
                f"MediaFire returned an API error (HTTP {response.status}).",
                hint="Try again later. If it keeps failing, open the link in your browser.",
                code="provider_error",
            )
        return body

    @staticmethod
    def _api_failure(status: int, body: dict) -> None:
        error = body.get("error")
        message = str(body.get("message") or "").strip()
        text = f"{error or ''} {message}".lower()
        if status == 404 or "not found" in text or "does not exist" in text or "invalid quickkey" in text:
            raise ResolverError(
                "MediaFire says this file was not found.",
                hint="Check the link, or ask the uploader for a new one.",
                code="provider_not_found",
            )
        if status == 429 or "rate limit" in text:
            raise ResolverError(
                "MediaFire is limiting requests right now.",
                hint="Wait a minute, then try again.",
                code="rate_limited",
            )
        detail = f" (error {error})" if isinstance(error, (int, str)) and str(error).strip() else f" (HTTP {status})"
        raise ResolverError(
            f"MediaFire returned an API error{detail}.",
            hint="Try again later. If it keeps failing, open the link in your browser.",
            code="provider_error",
        )

    def _get_normal_link(self, info: dict) -> str | None:
        links = info.get("links")
        if not isinstance(links, dict):
            return None
        for key in ("normal_download", "view"):
            candidate = safe_http_url(links.get(key))
            if candidate:
                return candidate
        return None

    def _get_direct_link(
        self, ctx: ProviderContext, quick_key: str, token: str
    ) -> tuple[str | None, str | None]:
        try:
            response = ctx.api_request(
                "POST",
                self._endpoint("get_links.php"),
                form_body={
                    "quick_key": quick_key,
                    "link_type": "direct_download",
                    "response_format": "json",
                    "session_token": token,
                },
            )
            if response.status != 200:
                return None, f"MediaFire's link API returned HTTP {response.status}."
            body = self._parse_response(response)
            if body.get("result") != "Success":
                return None, "MediaFire did not accept the session token for a direct link."
            links = body.get("links")
            if isinstance(links, list) and links and isinstance(links[0], dict):
                direct = safe_http_url(links[0].get("direct_download"))
                if direct:
                    return direct, None
            return None, "MediaFire did not return a direct link for this file."
        except ResolverError as exc:
            if exc.code in ("network_error", "timeout", "dns_error", "tls_error", "connection_refused", "connection_reset", "certificate_error"):
                raise
            return None, "MediaFire's direct-link API could not be used for this file."

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        kind = ctx.detection.kind
        quick_key = ctx.detection.identifier
        if kind == "folder":
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                message="MediaFire folder links are not supported for single-file resolving.",
                hint=(
                    "Select Open in browser to view the folder and download its files "
                    "there, or paste a MediaFire file link."
                ),
                notes=("This app resolves one file at a time.",),
            )
        if kind != "file" or not quick_key or not _KEY_RE.fullmatch(quick_key):
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                message="This MediaFire link is not a single-file link.",
                hint=(
                    "Paste a MediaFire file link such as "
                    "https://www.mediafire.com/file/QUICKKEY/name/file, or select Open in browser."
                ),
            )

        info_response = ctx.api_request(
            "POST",
            self._endpoint("get_info.php"),
            form_body={"quick_key": quick_key, "response_format": "json"},
        )
        info_body = self._parse_response(info_response)
        if info_response.status != 200 or info_body.get("result") != "Success":
            self._api_failure(info_response.status, info_body)
        file_info = info_body.get("file_info")
        if isinstance(file_info, list):
            file_info = file_info[0] if file_info else None
        if not isinstance(file_info, dict):
            raise ResolverError(
                "MediaFire did not return file details for this link.",
                hint="Check the link, or ask the uploader for a new one.",
                code="provider_not_found",
            )

        name = clean_filename(file_info.get("filename"))
        size = parse_size(file_info.get("size"))
        mime = file_info.get("mimetype") if isinstance(file_info.get("mimetype"), str) else None
        notes = ["File details came from MediaFire's official API."]

        if str(file_info.get("password_protected") or "").strip().lower() == "yes":
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="Password needed",
                filename=name,
                size_bytes=size,
                content_type=mime,
                message="This MediaFire file is password-protected.",
                hint="Select Open in browser and enter the password on MediaFire to download the file.",
                notes=tuple(notes),
            )

        token = ctx.credential(self.session_token_env)
        direct_url: str | None = None
        token_note: str | None = None
        if token:
            direct_url, problem = self._get_direct_link(ctx, quick_key, token)
            if problem:
                token_note = (
                    f"{problem} The normal download link was checked instead."
                )
        normal_url = self._get_normal_link(file_info)
        candidate = direct_url or normal_url
        if not candidate:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API check",
                filename=name,
                size_bytes=size,
                content_type=mime,
                message="MediaFire did not return a download link for this file.",
                hint="Select Open in browser to open the file page and download the file there.",
                notes=tuple(notes),
            )

        result = ctx.probe(candidate)
        ctx.apply_metadata(result, filename=name, size_bytes=size, content_type=mime)
        extra_notes = list(notes)
        if token_note:
            extra_notes.append(token_note)
        if direct_url:
            extra_notes.append(
                f"The direct link came from MediaFire's API using your "
                f"{self.session_token_env}. The token is not part of the download link."
            )
        result.notes = [*result.notes, *extra_notes]

        if result.state is ResolveState.READY:
            if direct_url:
                result.message = "Direct MediaFire file link resolved."
            else:
                result.message = "MediaFire returned the file from its download link."
        elif result.state is ResolveState.NEEDS_ACTION:
            result.message = "MediaFire returned a download page instead of the file."
            if not token:
                result.hint = (
                    "MediaFire's official API needs a session token to create a direct "
                    f"link. Set {self.session_token_env}, then restart the app and try "
                    "again; or select Open in browser to download the file there."
                )
            elif token_note:
                result.hint = (
                    f"MediaFire did not return a direct link using "
                    f"{self.session_token_env}. Check the token, then try again, or "
                    "select Open in browser to download the file there."
                )
            else:
                result.hint = (
                    "MediaFire's direct link may have expired. Resolve the MediaFire "
                    "link again, or select Open in browser to download the file there."
                )
        else:
            status = result.status
            if status == 404:
                result.message = "MediaFire says this file was not found."
                result.hint = "Check the link, or ask the uploader for a new one."
            elif status in (401, 403):
                result.message = f"MediaFire refused the download (HTTP {status})."
                result.hint = (
                    "The link may be restricted or expired. Resolve the MediaFire link "
                    "again, or select Open in browser."
                )
            elif status == 429:
                result.message = "MediaFire is limiting requests (HTTP 429)."
                result.hint = "Wait a minute, then try again."
            else:
                result.message = (
                    f"MediaFire could not provide the file ({result.status_text})."
                )
                result.hint = "Select Open in browser, or resolve the MediaFire link again."
        return result
