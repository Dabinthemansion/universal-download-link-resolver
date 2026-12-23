"""OneDrive provider using the Microsoft Graph shares API."""

from __future__ import annotations

import base64
import urllib.parse
from typing import Callable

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
    safe_http_url,
    validate_endpoint,
)

ShortLinkResolver = Callable[[ProviderContext, str], str]


def encode_sharing_url(url: str) -> str:
    """Encode a sharing URL as a Microsoft Graph share ID."""
    encoded = base64.urlsafe_b64encode(url.encode("utf-8")).decode("ascii").rstrip("=")
    return "u!" + encoded


def _is_short_link(host: str) -> bool:
    return host == "1drv.ms" or host.endswith(".1drv.ms")


class OneDriveProvider(Provider):
    id = "onedrive"
    name = "OneDrive"
    hosts = ("1drv.ms", "onedrive.live.com", "onedrive.com", "sharepoint.com")
    host_matcher = HostMatcher(
        exact=("onedrive.live.com",),
        suffixes=("sharepoint.com", "onedrive.com", "1drv.ms"),
    )
    capabilities = ProviderCapabilities(
        link_detection=True,
        metadata=True,
        direct_download=True,
        browser_fallback=True,
        official_api=True,
        public_access=False,
    )

    def __init__(
        self,
        *,
        api_base: str = "https://graph.microsoft.com",
        token_env: str = "ONEDRIVE_ACCESS_TOKEN",
        short_link_resolver: ShortLinkResolver | None = None,
    ) -> None:
        self.api_base = validate_endpoint(api_base, label="Microsoft Graph API endpoint")
        self.token_env = token_env
        self._short_link_resolver = short_link_resolver

    def parse_link(self, url: str) -> LinkInfo:
        host = (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
        if _is_short_link(host):
            return LinkInfo(kind="short_link")
        return LinkInfo(kind="share")

    def allowed_api_hosts(self) -> tuple[str, ...]:
        return (host_from_url(self.api_base),)

    def credentials(self) -> tuple[CredentialSpec, ...]:
        return (
            CredentialSpec(
                self.token_env,
                required=True,
                transport="bearer",
                allowed_hosts=self.allowed_api_hosts(),
                description="Microsoft Graph access token for OneDrive sharing links.",
            ),
        )

    def _resolve_short_link(self, ctx: ProviderContext, url: str) -> str:
        if self._short_link_resolver is not None:
            return self._short_link_resolver(ctx, url)
        return ctx.follow_redirects(url)

    def _fetch_item(
        self, ctx: ProviderContext, sharing_url: str, token: str
    ) -> tuple[dict | None, int]:
        share_id = encode_sharing_url(sharing_url)
        select = "id,name,size,file,folder,@microsoft.graph.downloadUrl"
        query = urllib.parse.urlencode({"$select": select})
        url = f"{self.api_base}/v1.0/shares/{share_id}/driveItem?{query}"
        response = ctx.api_request(
            "GET",
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
        )
        item: object = None
        if response.body:
            try:
                item = response.json()
            except ResolverError:
                if response.status != 200:
                    item = None
                else:
                    raise
        if response.status == 200:
            if not isinstance(item, dict):
                raise ResolverError(
                    "OneDrive returned an unexpected API reply.",
                    hint="Try again in a moment. Microsoft Graph may have changed.",
                    code="provider_bad_reply",
                )
            return item, response.status
        return None, response.status

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        token = ctx.credential(self.token_env)
        if not token:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API token needed",
                message="OneDrive links need a Microsoft Graph access token.",
                hint=(
                    f"Set the {self.token_env} environment variable to a Microsoft Graph "
                    "access token for OneDrive, then restart the app and try again. You "
                    "can also select Open in browser to use your browser's OneDrive session."
                ),
                notes=(
                    "Microsoft Graph requires authentication for sharing links. Browser cookies are not used for OneDrive.",
                ),
            )

        candidate = ctx.input_url
        original_parts = urllib.parse.urlsplit(candidate)
        original_host = (original_parts.hostname or "").lower().rstrip(".")
        item, status = self._fetch_item(ctx, candidate, token)

        if status in (400, 404) and _is_short_link(original_host):
            try:
                resolved = self._resolve_short_link(ctx, candidate)
            except ResolverError:
                resolved = candidate
            if resolved and resolved != candidate:
                candidate = resolved
                item, status = self._fetch_item(ctx, candidate, token)

        if status == 401:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API check",
                message="Microsoft Graph did not accept the OneDrive access token (HTTP 401).",
                hint=(
                    f"Set a current {self.token_env} value, then restart the app and try "
                    "again. You can also select Open in browser."
                ),
            )
        if status == 403:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API check",
                message="OneDrive refused access to this shared item (HTTP 403).",
                hint=(
                    "The sharing link may be restricted, expired, or need a different "
                    "Microsoft account. Select Open in browser, or ask the owner for a "
                    "new sharing link."
                ),
            )
        if status == 400:
            raise ResolverError(
                "OneDrive did not accept this sharing link.",
                hint="Check the link, or ask the owner for a new sharing link.",
                code="provider_bad_link",
            )
        if status == 404:
            raise ResolverError(
                "OneDrive says this shared item was not found.",
                hint="The link may have expired or been removed. Ask the owner for a new sharing link.",
                code="provider_not_found",
            )
        if status == 429:
            raise ResolverError(
                "OneDrive is limiting requests right now.",
                hint="Wait a minute, then try again.",
                code="rate_limited",
            )
        if status >= 500:
            raise ResolverError(
                f"OneDrive returned a server error (HTTP {status}).",
                hint="Try again in a moment.",
                code="provider_error",
            )
        if status != 200 or item is None:
            raise ResolverError(
                f"OneDrive returned an API error (HTTP {status}).",
                hint="Try again later. If it keeps failing, open the link in your browser.",
                code="provider_error",
            )

        name = clean_filename(item.get("name"))
        size = parse_size(item.get("size"))
        file_facet = item.get("file") if isinstance(item.get("file"), dict) else {}
        mime = file_facet.get("mimeType") if isinstance(file_facet.get("mimeType"), str) else None
        notes = ["File details came from Microsoft Graph."]
        if item.get("folder") is not None:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API check",
                filename=name,
                message="OneDrive folder links are not supported for single-file resolving.",
                hint="Select Open in browser to open the folder and download its files there.",
                notes=tuple(notes),
            )

        download_url = safe_http_url(item.get("@microsoft.graph.downloadUrl"))
        if not download_url:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API check",
                filename=name,
                size_bytes=size,
                content_type=mime,
                message="OneDrive did not return a temporary download link for this file.",
                hint=(
                    "The file may need a different Microsoft account or sharing "
                    "permission. Select Open in browser to open it there."
                ),
                notes=tuple(notes),
            )

        result = ctx.probe(download_url)
        ctx.apply_metadata(result, filename=name, size_bytes=size, content_type=mime)
        notes.append(
            f"Your {self.token_env} token was sent only to graph.microsoft.com and is "
            "not part of the temporary download link."
        )
        if result.state is ResolveState.READY:
            notes.append(
                "Microsoft's temporary download links usually expire within about an "
                "hour. Use it soon, or resolve the OneDrive link again."
            )
        result.notes = [*result.notes, *notes]

        if result.state is ResolveState.READY:
            result.message = "Direct OneDrive file link resolved."
        elif result.state is ResolveState.NEEDS_ACTION:
            result.message = "OneDrive returned a web page instead of the file."
            result.hint = (
                "Microsoft's temporary download link may have expired or may need a "
                "browser sign-in. Resolve the OneDrive link again, or select Open in browser."
            )
        else:
            code = result.status
            if code == 404:
                result.message = "The temporary OneDrive download link expired or was not found (HTTP 404)."
                result.hint = "Resolve the OneDrive link again, or select Open in browser."
            elif code in (401, 403):
                result.message = f"Microsoft's temporary OneDrive download link was refused (HTTP {code})."
                result.hint = (
                    "Temporary OneDrive download links expire quickly. Resolve the "
                    "OneDrive link again, or select Open in browser."
                )
            elif code == 429:
                result.message = "OneDrive is limiting downloads right now (HTTP 429)."
                result.hint = "Wait a minute, then try again."
            else:
                result.message = f"OneDrive could not provide the file ({result.status_text})."
                result.hint = "Resolve the OneDrive link again, or select Open in browser."
        return result
