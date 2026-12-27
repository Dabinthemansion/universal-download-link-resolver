"""Pixeldrain provider using Pixeldrain's official public API."""

from __future__ import annotations

import base64
import re
import urllib.parse

from ..folders import (
    MAX_FOLDER_FILES,
    FolderWalk,
    folder_api_error,
    folder_json,
    folder_not_found,
    folder_rate_limited,
)
from ..models import (
    ContentKind,
    FolderEntry,
    FolderListing,
    ResolveResult,
    ResolveState,
    ResolverError,
)
from ..url_safety import host_in_domains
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

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_PIXELDRAIN_API_ERROR_HINT = (
    "Try again in a moment. If it keeps failing, open the link in your browser."
)


class PixeldrainProvider(Provider):
    id = "pixeldrain"
    name = "Pixeldrain"
    hosts = ("pixeldrain.com",)
    host_matcher = HostMatcher(suffixes=("pixeldrain.com",))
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
        web_base: str = "https://pixeldrain.com",
        api_base: str | None = None,
        api_key_env: str = "PIXELDRAIN_API_KEY",
    ) -> None:
        self.web_base = validate_endpoint(web_base, label="Pixeldrain web endpoint")
        self.api_base = validate_endpoint(
            api_base if api_base is not None else self.web_base + "/api",
            label="Pixeldrain API endpoint",
        )
        self.api_key_env = api_key_env

    def parse_link(self, url: str) -> LinkInfo:
        parts = urllib.parse.urlsplit(url)
        segments = [urllib.parse.unquote(item) for item in parts.path.split("/") if item]
        if not segments:
            return LinkInfo()
        head = segments[0].lower()
        if head == "u" and len(segments) >= 2:
            return LinkInfo(kind="file", identifier=segments[1])
        if head == "api" and len(segments) >= 3 and segments[1].lower() == "file":
            return LinkInfo(kind="file", identifier=segments[2])
        if head == "l" and len(segments) >= 2:
            return LinkInfo(kind="folder", identifier=segments[1])
        if head == "d" or (
            head == "api" and len(segments) >= 3 and segments[1].lower() == "list"
        ):
            return LinkInfo(kind="unsupported")
        return LinkInfo()

    def _api_host(self) -> str:
        return host_from_url(self.api_base)

    def allowed_api_hosts(self) -> tuple[str, ...]:
        return (self._api_host(),)

    def credentials(self) -> tuple[CredentialSpec, ...]:
        return (
            CredentialSpec(
                self.api_key_env,
                required=False,
                transport="basic",
                allowed_hosts=self._credential_hosts(),
                description="Optional Pixeldrain API key for metadata and authenticated downloads.",
            ),
        )

    @staticmethod
    def _basic_auth(api_key: str) -> str:
        # Official docs: HTTP Basic with an empty username and the API key as password.
        token = base64.b64encode(f":{api_key}".encode("utf-8")).decode("ascii")
        return f"Basic {token}"

    def _credential_hosts(self) -> tuple[str, ...]:
        hosts: list[str] = []
        for base in (self.api_base, self.web_base):
            host = (urllib.parse.urlsplit(base).hostname or "").lower().rstrip(".")
            if host and host not in hosts:
                hosts.append(host)
        return tuple(hosts)

    @staticmethod
    def _raise_api_error(status: int, payload: object, *, noun: str = "file") -> None:
        value = ""
        if isinstance(payload, dict):
            value = str(payload.get("value") or payload.get("error") or "").lower()
        if status == 404 or "not_found" in value or "not found" in value:
            raise folder_not_found(
                "Pixeldrain",
                noun,
                hint="Check the link, or ask the uploader for a new one.",
            )
        if status == 429 or "rate_limit" in value:
            raise folder_rate_limited("Pixeldrain")
        if status == 451 or "legal" in value:
            raise ResolverError(
                f"Pixeldrain says this {noun} is unavailable for legal reasons.",
                hint="Try another file or uploader.",
                code="provider_unavailable",
            )
        raise folder_api_error("Pixeldrain", status, hint=_PIXELDRAIN_API_ERROR_HINT)

    def _resolve_folder(self, ctx: ProviderContext, list_id: str | None) -> ResolveResult:
        """List the files of a public Pixeldrain list link (https://pixeldrain.com/l/ID)."""
        if not list_id or not _ID_RE.fullmatch(list_id):
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                message="This Pixeldrain list link has no valid list ID.",
                hint=(
                    "Paste a Pixeldrain list link such as https://pixeldrain.com/l/LIST_ID, "
                    "or select Open in browser."
                ),
            )
        api_key = ctx.credential(self.api_key_env)
        auth_header = self._basic_auth(api_key) if api_key else None
        headers = {"Authorization": auth_header} if auth_header else None
        quoted_id = urllib.parse.quote(list_id, safe="")
        list_url = f"{self.api_base}/list/{quoted_id}"
        response = ctx.api_request("GET", list_url, headers=headers)
        payload = folder_json(response, ignore_failed_body=False)
        if api_key and response.status in (401, 403):
            raise ResolverError(
                f"Pixeldrain did not accept {self.api_key_env} (HTTP {response.status}).",
                hint=(
                    f"Set a valid {self.api_key_env} value, or remove it to read "
                    "public lists without a key, then try again."
                ),
                code="provider_auth",
            )
        if response.status in (401, 403):
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API check",
                message="Pixeldrain says this list is private or needs an API key.",
                hint=(
                    f"Set {self.api_key_env} for a list in your account, or select "
                    "Open in browser to view the list there."
                ),
                notes=("Pixeldrain list details come from the official /api/list endpoint.",),
            )
        if response.status != 200 or (
            isinstance(payload, dict) and payload.get("success") is False
        ):
            self._raise_api_error(response.status, payload, noun="list")
        if not isinstance(payload, dict):
            raise ResolverError(
                "Pixeldrain returned an unexpected API reply.",
                hint="Try again in a moment. The Pixeldrain API may have changed.",
                code="provider_bad_reply",
            )
        files = payload.get("files")
        if not isinstance(files, list):
            raise ResolverError(
                "Pixeldrain returned a list reply without files.",
                hint="Try again in a moment. The Pixeldrain API may have changed.",
                code="provider_bad_reply",
            )

        title = clean_filename(payload.get("title")) or "Pixeldrain list"
        web_base = self.web_base.rstrip("/")
        walk = FolderWalk()
        for item in files:
            if not isinstance(item, dict):
                walk.skip()
                continue
            file_id = item.get("id")
            if not isinstance(file_id, str) or not _ID_RE.fullmatch(file_id):
                walk.skip()
                continue
            name = clean_filename(item.get("name")) or file_id
            size = parse_size(item.get("size"))
            mime = item.get("mime_type") if isinstance(item.get("mime_type"), str) else None
            entry = FolderEntry(
                name=name,
                url=f"{web_base}/u/{urllib.parse.quote(file_id, safe='')}",
                size_bytes=size,
                content_type=mime,
            )
            if not walk.add_file(entry):
                break
        entries = walk.entries
        skipped = walk.skipped
        truncated = walk.truncated

        notes = ["List details came from Pixeldrain's official API."]
        if api_key:
            notes.append(
                f"Your {self.api_key_env} was sent only to Pixeldrain hosts using HTTP "
                "Basic authentication and is never added to the file links."
            )
        if skipped:
            notes.append(f"{skipped} item(s) in this list had no usable file ID and were skipped.")
        if truncated:
            notes.append(f"Only the first {MAX_FOLDER_FILES} files of this list are shown.")
        listing = FolderListing(
            name=title,
            entries=tuple(entries),
            notes=tuple(notes),
            skipped=skipped,
            truncated=truncated,
        )
        if not entries:
            message = f"Pixeldrain list “{title}” is empty."
        else:
            message = f"Pixeldrain list “{title}” has {len(entries)} file(s)."
            if truncated:
                message += f" Only the first {MAX_FOLDER_FILES} files are shown."
        return ctx.make_result(
            state=ResolveState.READY,
            kind=ContentKind.FOLDER,
            status=response.status,
            reason="API check",
            filename=title,
            size_bytes=listing.total_bytes,
            message=message,
            notes=tuple(notes),
            folder=listing,
        )

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        kind = ctx.detection.kind
        file_id = ctx.detection.identifier
        if kind == "folder":
            return self._resolve_folder(ctx, file_id)
        if kind == "unsupported":
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                message="Pixeldrain shared-directory and API list links are not supported here.",
                hint=(
                    "Paste a Pixeldrain list link such as https://pixeldrain.com/l/LIST_ID "
                    "to list its files, a file link such as https://pixeldrain.com/u/FILE_ID, "
                    "or select Open in browser to download the shared directory there."
                ),
                notes=("Pixeldrain shared directories (/d/) use a separate API that this app does not read.",),
            )
        if kind != "file" or not file_id or not _ID_RE.fullmatch(file_id):
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                message="This Pixeldrain link is not a single-file link.",
                hint=(
                    "Paste a Pixeldrain file link such as https://pixeldrain.com/u/FILE_ID, "
                    "or select Open in browser."
                ),
            )

        api_key = ctx.credential(self.api_key_env)
        auth_header = self._basic_auth(api_key) if api_key else None
        headers = {"Authorization": auth_header} if auth_header else None
        quoted_id = urllib.parse.quote(file_id, safe="")
        info_url = f"{self.api_base}/file/{quoted_id}/info"
        response = ctx.api_request("GET", info_url, headers=headers)
        payload = response.json() if response.body else None
        if api_key and response.status in (401, 403):
            raise ResolverError(
                f"Pixeldrain did not accept {self.api_key_env} (HTTP {response.status}).",
                hint=(
                    f"Set a valid {self.api_key_env} value, or remove it to resolve "
                    "public files without a key, then try again."
                ),
                code="provider_auth",
            )
        if response.status != 200 or (
            isinstance(payload, dict) and payload.get("success") is False
        ):
            self._raise_api_error(response.status, payload)
        if not isinstance(payload, dict):
            raise ResolverError(
                "Pixeldrain returned an unexpected API reply.",
                hint="Try again in a moment. The Pixeldrain API may have changed.",
                code="provider_bad_reply",
            )

        name = clean_filename(payload.get("name"))
        size = parse_size(payload.get("size"))
        mime = payload.get("mime_type") if isinstance(payload.get("mime_type"), str) else None
        availability = str(payload.get("availability") or "").lower()
        notes = ["File details came from Pixeldrain's official API."]
        if api_key:
            notes.append(
                f"Your {self.api_key_env} was sent only to Pixeldrain hosts using HTTP "
                "Basic authentication and is never added to the download link."
            )
        unavailable = payload.get("can_download") is False or any(
            word in availability
            for word in ("unavailable", "deleted", "removed", "blocked", "rate")
        )
        if unavailable:
            if "rate" in availability:
                message = "Pixeldrain has rate-limited this file."
            else:
                message = "Pixeldrain says this file is not available for download right now."
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                kind=ContentKind.OTHER,
                reason="API check",
                filename=name,
                size_bytes=size,
                content_type=mime,
                message=message,
                hint=(
                    "Select Open in browser to check the file page and download there, "
                    "or try again later."
                ),
                notes=tuple(notes),
            )

        direct_url = f"{self.api_base}/file/{quoted_id}?download"
        result = ctx.probe(direct_url)
        credential_hosts = self._credential_hosts()
        key_required = False
        if (
            api_key
            and auth_header
            and result.state is not ResolveState.READY
            and result.status in (401, 403)
        ):
            auth_result = ctx.probe(
                direct_url,
                credential_headers={"Authorization": auth_header},
                credential_hosts=credential_hosts,
            )
            if auth_result.state is ResolveState.READY:
                final_host = (urllib.parse.urlsplit(auth_result.final_url).hostname or "").lower()
                if not host_in_domains(final_host, credential_hosts):
                    # A redirect left the Pixeldrain origin, so the auth header was
                    # stripped. Only treat the final URL as shareable if it works
                    # without the key.
                    anonymous = ctx.probe(auth_result.final_url)
                    if anonymous.state is ResolveState.READY:
                        result = anonymous
                        ctx.apply_metadata(result, filename=name, size_bytes=size, content_type=mime)
                        result.notes = [
                            *result.notes,
                            *notes,
                            "The file was confirmed with an authenticated Pixeldrain probe; the redirected link works without the key.",
                        ]
                        result.message = "Direct Pixeldrain file link resolved."
                        return result
                key_required = True
                auth_result.host = ctx.input_host
                auth_result.provider_name = self.name
                key_result = auth_result
            else:
                result = auth_result

        if key_required:
            # The file only downloads with the key. Keep the key out of the URL
            # and out of FDM/browser; send the user to the file page instead.
            ctx.apply_metadata(key_result, filename=name, size_bytes=size, content_type=mime)
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                kind=ContentKind.FILE,
                status=key_result.status,
                reason=key_result.reason,
                final_url=ctx.input_url,
                filename=name or key_result.filename,
                size_bytes=size if size is not None else key_result.size_bytes,
                size_display=None if size is not None else key_result.size_display,
                content_type=mime or key_result.content_type,
                message="Pixeldrain needs your API key to download this file.",
                hint=(
                    f"{self.api_key_env} was used only inside the app and is never added "
                    "to the final URL or shared with the browser or FDM. Download the "
                    "file through Pixeldrain's API, or select Open in browser to open "
                    "the file page."
                ),
                notes=tuple(
                    [
                        *notes,
                        "The file was confirmed with an authenticated Pixeldrain probe; the key is not part of the link.",
                    ]
                ),
            )

        ctx.apply_metadata(result, filename=name, size_bytes=size, content_type=mime)
        result.notes = [*result.notes, *notes]

        if result.state is ResolveState.READY:
            result.message = "Direct Pixeldrain file link resolved."
        elif result.state is ResolveState.NEEDS_ACTION:
            result.message = "Pixeldrain returned a web page instead of the file."
            result.hint = (
                "Pixeldrain may ask for a captcha or limit downloads. Select Open in "
                "browser to download the file there."
            )
        else:
            status = result.status
            if status == 404:
                result.message = "Pixeldrain says this file was not found."
                result.hint = "Check the link, or ask the uploader for a new one."
            elif status in (401, 403):
                result.message = f"Pixeldrain refused the download (HTTP {status})."
                if api_key:
                    result.hint = (
                        f"Pixeldrain refused the request even with {self.api_key_env}. "
                        "Check the key, or select Open in browser to check the file there."
                    )
                else:
                    result.hint = (
                        "The file may need an API key, a captcha, or hit a download limit. "
                        f"Set {self.api_key_env} for files in your account, or select Open "
                        "in browser to check it there."
                    )
            elif status == 451:
                result.message = "Pixeldrain says this file is unavailable for legal reasons."
                result.hint = "Try another file or uploader."
            elif status == 429:
                result.message = "Pixeldrain is limiting requests (HTTP 429)."
                result.hint = "Wait a minute, then try again."
            else:
                result.message = (
                    f"Pixeldrain could not provide the file ({result.status_text})."
                )
                result.hint = (
                    "Select Open in browser to check the file page, or try again later."
                )
        return result
