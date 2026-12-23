"""Dropbox provider using documented force-download links and optional API metadata."""

from __future__ import annotations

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


class DropboxProvider(Provider):
    id = "dropbox"
    name = "Dropbox"
    hosts = ("dropbox.com", "dropboxusercontent.com")
    host_matcher = HostMatcher(suffixes=("dropbox.com", "dropboxusercontent.com"))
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
        api_base: str = "https://api.dropboxapi.com",
        web_base: str = "https://www.dropbox.com",
        token_env: str = "DROPBOX_ACCESS_TOKEN",
    ) -> None:
        self.api_base = validate_endpoint(api_base, label="Dropbox API endpoint")
        self.web_base = validate_endpoint(web_base, label="Dropbox web endpoint")
        self.token_env = token_env

    @staticmethod
    def _is_content_host(host: str) -> bool:
        return host == "dropboxusercontent.com" or host.endswith(".dropboxusercontent.com")

    def parse_link(self, url: str) -> LinkInfo:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        segments = [urllib.parse.unquote(item) for item in parts.path.split("/") if item]
        lower = [item.lower() for item in segments]
        if self._is_content_host(host):
            return LinkInfo(kind="content")
        if (lower and lower[0] == "sh") or (
            len(lower) >= 2 and lower[0] == "scl" and lower[1] == "fo"
        ):
            return LinkInfo(kind="folder")
        if (len(lower) >= 2 and lower[0] == "s") or (
            len(lower) >= 3 and lower[0] == "scl" and lower[1] == "fi"
        ):
            return LinkInfo(kind="file")
        return LinkInfo()

    def allowed_api_hosts(self) -> tuple[str, ...]:
        return (host_from_url(self.api_base),)

    def credentials(self) -> tuple[CredentialSpec, ...]:
        return (
            CredentialSpec(
                self.token_env,
                required=False,
                transport="bearer",
                allowed_hosts=self.allowed_api_hosts(),
                description="Optional Dropbox access token for shared-link metadata.",
            ),
        )

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        parts = urllib.parse.urlsplit(ctx.input_url)
        host = (parts.hostname or "").lower().rstrip(".")
        segments = [urllib.parse.unquote(item) for item in parts.path.split("/") if item]
        lower = [item.lower() for item in segments]
        kind = ctx.detection.kind

        if self._is_content_host(host) or kind == "content":
            result = ctx.probe(ctx.input_url)
            result.notes = [
                *result.notes,
                "This is a Dropbox content link; it was checked directly.",
            ]
            if result.state is ResolveState.READY:
                result.message = "Direct Dropbox file link resolved."
            return self._customize_probe(result)

        if kind == "folder":
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                message="Dropbox folder links are not supported for single-file resolving.",
                hint="Select Open in browser to open the folder and download its files there.",
                notes=("This app resolves one file at a time.",),
            )
        if kind != "file":
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                message="This Dropbox link is not a shared file link.",
                hint=(
                    "Paste a Dropbox share link such as https://www.dropbox.com/s/... "
                    "or https://www.dropbox.com/scl/fi/..., or select Open in browser."
                ),
            )

        query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        clean_pairs = [(key, value) for key, value in query_pairs if key.lower() != "dl"]
        clean_query = urllib.parse.urlencode(clean_pairs)

        token = ctx.credential(self.token_env)
        meta_name: str | None = None
        meta_size: int | None = None
        notes: list[str] = []
        token_used = False
        if token:
            canonical = urllib.parse.urlunsplit(
                (parts.scheme, parts.netloc, parts.path, clean_query, "")
            )
            response = ctx.api_request(
                "POST",
                f"{self.api_base}/2/sharing/get_shared_link_metadata",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                json_body={"url": canonical},
            )
            payload: object = None
            if response.body:
                try:
                    payload = response.json()
                except ResolverError:
                    if response.status != 200:
                        payload = None
                    else:
                        raise
            if response.status == 200 and isinstance(payload, dict):
                tag = payload.get(".tag") or payload.get("tag")
                if tag == "folder":
                    return ctx.make_result(
                        state=ResolveState.NEEDS_ACTION,
                        filename=clean_filename(payload.get("name")),
                        message="Dropbox folder links are not supported for single-file resolving.",
                        hint="Select Open in browser to open the folder and download its files there.",
                        notes=("File details came from Dropbox's official API.",),
                    )
                meta_name = clean_filename(payload.get("name"))
                meta_size = parse_size(payload.get("size"))
                token_used = True
                notes.append("File details came from Dropbox's official API.")
            elif response.status in (401, 403):
                notes.append(
                    f"{self.token_env} was not accepted, so the public download link was checked instead."
                )
            elif response.status == 404:
                raise ResolverError(
                    "Dropbox says this shared link was not found.",
                    hint="Check the link, or ask the uploader for a new one.",
                    code="provider_not_found",
                )
            elif response.status == 429:
                raise ResolverError(
                    "Dropbox is limiting requests right now.",
                    hint="Wait a minute, then try again.",
                    code="rate_limited",
                )
            else:
                notes.append(
                    f"Dropbox metadata could not be read (HTTP {response.status}); "
                    "the public download link was checked instead."
                )
            if token_used:
                notes.append(
                    f"Your {self.token_env} was sent only to api.dropboxapi.com and is "
                    "not part of the download link."
                )

        direct_pairs = [*clean_pairs, ("dl", "1")]
        direct_query = urllib.parse.urlencode(direct_pairs)
        web_parts = urllib.parse.urlsplit(self.web_base)
        direct_url = urllib.parse.urlunsplit(
            (web_parts.scheme, web_parts.netloc, parts.path, direct_query, "")
        )

        result = ctx.probe(direct_url)
        ctx.apply_metadata(result, filename=meta_name, size_bytes=meta_size)
        result.notes = [*result.notes, *notes]
        if result.state is ResolveState.READY:
            result.message = "Direct Dropbox file link resolved."
            return result
        return self._customize_probe(result)

    @staticmethod
    def _customize_probe(result: ResolveResult) -> ResolveResult:
        if result.state is ResolveState.READY:
            return result
        if result.state is ResolveState.NEEDS_ACTION:
            result.message = "Dropbox returned a web page instead of the file."
            result.hint = (
                "The link may be private, expired, password-protected, or limited to "
                "signed-in users. Select Open in browser to use your browser's Dropbox "
                "session, or paste a public Dropbox link."
            )
            return result
        status = result.status
        if status == 404:
            result.message = "Dropbox says this file was not found."
            result.hint = "Check the link, or ask the uploader for a new sharing link."
        elif status in (401, 403):
            result.message = f"Dropbox refused the download (HTTP {status})."
            result.hint = (
                "The link may be private, expired, or restricted. Resolve the Dropbox "
                "link again, or select Open in browser."
            )
        elif status == 429:
            result.message = "Dropbox is limiting downloads right now (HTTP 429)."
            result.hint = "Wait a minute, then try again."
        else:
            result.message = f"Dropbox could not provide the file ({result.status_text})."
            result.hint = "Select Open in browser, or resolve the Dropbox link again."
        return result
