"""GoFile provider using GoFile's official contents API."""

from __future__ import annotations

import urllib.parse

from ..models import ContentKind, ResolveResult, ResolveState, ResolverError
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
    safe_http_url,
    validate_endpoint,
)


def _share_code(url: str) -> str | None:
    parts = urllib.parse.urlsplit(url)
    segments = [urllib.parse.unquote(item) for item in parts.path.split("/") if item]
    if len(segments) >= 2 and segments[0].lower() == "d":
        return segments[1]
    return None


def _listed_files(data: dict) -> list[dict]:
    children = data.get("children")
    if isinstance(children, (dict, list)):
        values = children.values() if isinstance(children, dict) else children
        files = [
            item
            for item in values
            if isinstance(item, dict)
            and (str(item.get("type") or "").lower() == "file" or item.get("link"))
        ]
        if files:
            return files
    if str(data.get("type") or "").lower() == "file" or data.get("link"):
        return [data]
    return []


class GoFileProvider(Provider):
    id = "gofile"
    name = "GoFile"
    hosts = ("gofile.io",)
    # Storage hosts such as store-1.gofile.io are direct CDN links and go
    # through the generic direct-link probe instead of share-link parsing.
    host_matcher = HostMatcher(exact=("gofile.io", "www.gofile.io"))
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
        api_base: str = "https://api.gofile.io",
        token_env: str = "GOFILE_TOKEN",
        download_hosts: tuple[str, ...] = ("gofile.io",),
    ) -> None:
        self.api_base = validate_endpoint(api_base, label="GoFile API endpoint")
        self.token_env = token_env
        self.download_hosts = download_hosts

    def parse_link(self, url: str) -> LinkInfo:
        code = _share_code(url)
        if code:
            return LinkInfo(kind="file", identifier=code)
        return LinkInfo()

    def allowed_api_hosts(self) -> tuple[str, ...]:
        return (host_from_url(self.api_base),)

    def credentials(self) -> tuple[CredentialSpec, ...]:
        allowed = tuple(dict.fromkeys((*self.allowed_api_hosts(), *self.download_hosts)))
        return (
            CredentialSpec(
                self.token_env,
                required=True,
                transport="bearer",
                allowed_hosts=allowed,
                description="GoFile account token for the contents API and GoFile download hosts.",
            ),
        )

    def _token_needed(self, ctx: ProviderContext, code: str | None) -> ResolveResult:
        return ctx.make_result(
            state=ResolveState.NEEDS_ACTION,
            reason="API token needed",
            message="GoFile links need a GoFile account API token for the official API.",
            hint=(
                f"Set the {self.token_env} environment variable to a GoFile account "
                "token (GoFile's API lists file contents for Premium accounts), then "
                "restart the app and try again. You can also select Open in browser to "
                "download the file in your browser."
            ),
            notes=("Browser cookies are not used for GoFile.",),
        )

    def _handle_error(
        self, ctx: ProviderContext, http_status: int, status: str, payload: object
    ) -> ResolveResult:
        message = ""
        if isinstance(payload, dict):
            raw_message = payload.get("message")
            if isinstance(raw_message, str):
                message = raw_message.lower()
        if status == "error-notPremium" or "premium" in message:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API check",
                message="GoFile requires a Premium account to list files through its API.",
                hint=(
                    f"Set {self.token_env} to a GoFile Premium account token, then "
                    "restart the app and try again. You can also select Open in browser "
                    "to download the file there."
                ),
                notes=("GoFile's official API lists file contents as a Premium feature.",),
            )
        if status in ("error-token", "error-owner", "error-notOwner") or http_status in (
            401,
            403,
        ):
            if status == "error-notOwner" or "notowner" in status:
                return ctx.make_result(
                    state=ResolveState.NEEDS_ACTION,
                    reason="API check",
                    message="This GoFile link needs the account that owns it.",
                    hint=(
                        f"Use a {self.token_env} value for the owning account, or select "
                        "Open in browser to download the file there."
                    ),
                )
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API check",
                message="GoFile did not accept the API token for this link.",
                hint=(
                    f"Set a current {self.token_env} value, then restart the app and try "
                    "again, or select Open in browser."
                ),
                notes=("No browser cookies were sent to GoFile.",),
            )
        if status == "error-notFound" or http_status == 404:
            raise ResolverError(
                "GoFile says this link was not found or has expired.",
                hint="Check the link, or ask the uploader for a new one.",
                code="provider_not_found",
            )
        if status == "error-rateLimit" or http_status == 429:
            raise ResolverError(
                "GoFile is limiting requests right now.",
                hint="Wait a minute, then try again.",
                code="rate_limited",
            )
        detail = f" ({status})" if status else f" (HTTP {http_status})"
        raise ResolverError(
            f"GoFile returned an error{detail}.",
            hint="Try again later. If it keeps failing, open the link in your browser.",
            code="provider_error",
        )

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        code = ctx.detection.identifier if ctx.detection.kind == "file" else None
        if not code:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                message="This GoFile link is not a file share link.",
                hint=(
                    "Paste a GoFile link such as https://gofile.io/d/CODE, or select "
                    "Open in browser."
                ),
            )
        token = ctx.credential(self.token_env)
        if not token:
            return self._token_needed(ctx, code)

        url = f"{self.api_base}/contents/{urllib.parse.quote(code, safe='')}"
        response = ctx.api_request(
            "GET", url, headers={"Authorization": f"Bearer {token}"}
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
        status = ""
        if isinstance(payload, dict) and isinstance(payload.get("status"), str):
            status = payload["status"]
        if response.status != 200 or status != "ok":
            return self._handle_error(ctx, response.status, status, payload)
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise ResolverError(
                "GoFile returned an unexpected API reply.",
                hint="Try again in a moment. The GoFile API may have changed.",
                code="provider_bad_reply",
            )

        files = _listed_files(data)
        if not files:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API check",
                message="GoFile did not list any files for this link.",
                hint=(
                    "The folder may be empty, or the link may need its password. "
                    "Select Open in browser to view the link there."
                ),
                notes=("File details came from GoFile's official API.",),
            )
        if len(files) > 1:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API check",
                message=f"This GoFile link contains a folder with {len(files)} files.",
                hint=(
                    "This app resolves one file at a time. Select Open in browser to "
                    "choose a file, or paste a direct GoFile file link."
                ),
                notes=("File details came from GoFile's official API.",),
            )

        entry = files[0]
        name = clean_filename(entry.get("name"))
        size = parse_size(entry.get("size"))
        mime = entry.get("mimetype") if isinstance(entry.get("mimetype"), str) else None
        notes = ["File details came from GoFile's official API."]
        link = safe_http_url(entry.get("link"))
        if not link:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API check",
                filename=name,
                size_bytes=size,
                content_type=mime,
                message="GoFile did not return a download link for this file.",
                hint=(
                    "GoFile's API may need a newer account token or a Premium plan. "
                    "Select Open in browser to download the file there."
                ),
                notes=tuple(notes),
            )

        result = ctx.probe(link)
        auth_probe_used = False
        auth_only = False
        if result.state is ResolveState.FAILED and result.status in (401, 403):
            # GoFile's storage hosts may require the account token as a cookie
            # or bearer header. The probe helper sends it only to GoFile-owned
            # hosts and strips it if GoFile redirects to another host.
            credential_headers = {
                "Authorization": f"Bearer {token}",
                "Cookie": f"accountToken={token}",
            }
            auth_result = ctx.probe(
                link,
                credential_headers=credential_headers,
                credential_hosts=self.download_hosts,
            )
            auth_probe_used = True
            if auth_result.state is ResolveState.READY:
                final_host = (urllib.parse.urlsplit(auth_result.final_url).hostname or "").lower()
                if not host_in_domains(final_host, self.download_hosts):
                    anonymous = ctx.probe(auth_result.final_url)
                    if anonymous.state is ResolveState.READY:
                        result = anonymous
                    else:
                        result = auth_result
                        auth_only = True
                else:
                    result = auth_result
                    auth_only = True
            else:
                result = auth_result

        if auth_only:
            ctx.apply_metadata(result, filename=name, size_bytes=size, content_type=mime)
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                kind=ContentKind.FILE,
                status=result.status,
                reason=result.reason,
                final_url=ctx.input_url,
                filename=name or result.filename,
                size_bytes=size if size is not None else result.size_bytes,
                size_display=None if size is not None else result.size_display,
                content_type=mime or result.content_type,
                message="GoFile needs your account token to download this file.",
                hint=(
                    f"{self.token_env} was used only on GoFile hosts for the download "
                    "check and is never added to the link or shared with FDM or the "
                    "browser. Select Open in browser to download from the GoFile page "
                    "while signed in."
                ),
                notes=tuple(
                    [
                        *notes,
                        f"Your {self.token_env} was sent only to GoFile hosts "
                        "(api.gofile.io and the download probe) and is not part of the link.",
                    ]
                ),
            )

        ctx.apply_metadata(result, filename=name, size_bytes=size, content_type=mime)
        if auth_probe_used:
            notes.append(
                f"Your {self.token_env} was sent only to GoFile hosts for the download "
                "check and is not part of the download link."
            )
        else:
            notes.append(
                f"Your {self.token_env} token was sent only to api.gofile.io and is not "
                "part of the download link."
            )
        result.notes = [*result.notes, *notes]

        if result.state is ResolveState.READY:
            result.message = "Direct GoFile file link resolved."
        elif result.state is ResolveState.NEEDS_ACTION:
            result.message = "GoFile returned a web page instead of the file."
            result.hint = (
                "GoFile's download server may need a browser sign-in. Select Open in "
                "browser to download the file there."
            )
        else:
            status_code = result.status
            if status_code == 404:
                result.message = "The GoFile download link expired or was not found."
                result.hint = "Resolve the GoFile link again, or ask the uploader for a new link."
            elif status_code in (401, 403):
                result.message = f"GoFile's download server refused the request (HTTP {status_code})."
                if auth_probe_used:
                    result.hint = (
                        f"GoFile did not accept {self.token_env} for the download link. "
                        "Check the token, or select Open in browser to download there."
                    )
                else:
                    result.hint = (
                        "The download link may need a browser sign-in or a fresh link. "
                        "Select Open in browser to download the file there."
                    )
            elif status_code == 429:
                result.message = "GoFile is limiting requests (HTTP 429)."
                result.hint = "Wait a minute, then try again."
            else:
                result.message = (
                    f"GoFile could not provide the file ({result.status_text})."
                )
                result.hint = "Try again later, or select Open in browser."
        return result
