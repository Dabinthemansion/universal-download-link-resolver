"""Dropbox provider using documented force-download links and optional API metadata."""

from __future__ import annotations

import urllib.parse

from ..folders import (
    FolderApi,
    FolderWalk,
    clean_relative_path,
    folder_bad_reply,
    walk_folder_pages,
)
from ..models import (
    ContentKind,
    FolderEntry,
    FolderListing,
    ResolveResult,
    ResolveState,
    ResolverError,
)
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
    validate_endpoint,
)


_FOLDER_API = FolderApi(
    service="Dropbox",
    api_name="Dropbox API",
    noun="shared folder",
    not_found_hint="Check the link, or ask the uploader for a new one.",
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
            return self._resolve_folder(ctx)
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
                    return self._resolve_folder(ctx)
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

    def _resolve_folder(self, ctx: ProviderContext) -> ResolveResult:
        """List the files of a shared folder link with files.list_folder and a token."""
        token = ctx.credential(self.token_env)
        if not token:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="API token needed",
                message="Dropbox needs an access token to list this folder.",
                hint=(
                    f"Set {self.token_env} to a Dropbox access token with the files.metadata.read "
                    "scope, then restart the app and try again. You can also select Open in "
                    "browser to view the folder and download it there."
                ),
                notes=(
                    "Dropbox has no documented way to list a shared folder without a token. Browser cookies are not used for Dropbox.",
                ),
            )

        parts = urllib.parse.urlsplit(ctx.input_url)
        query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        clean_pairs = [(key, value) for key, value in query_pairs if key.lower() != "dl"]
        clean_query = urllib.parse.urlencode(clean_pairs)
        canonical = urllib.parse.urlunsplit(
            (parts.scheme, parts.netloc, parts.path, clean_query, "")
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

        folder_name = "Dropbox folder"
        meta_response = ctx.api_request(
            "POST",
            f"{self.api_base}/2/sharing/get_shared_link_metadata",
            headers=headers,
            json_body={"url": canonical},
        )
        # The folder name is optional: a bad metadata reply keeps the default name.
        meta_payload: object = None
        if meta_response.body:
            try:
                meta_payload = meta_response.json()
            except ResolverError:
                meta_payload = None
        if meta_response.status == 200 and isinstance(meta_payload, dict):
            folder_name = clean_filename(meta_payload.get("name")) or folder_name

        api = _FOLDER_API

        def auth(status: int) -> ResolveResult | None:
            if status == 401:
                return ctx.make_result(
                    state=ResolveState.NEEDS_ACTION,
                    reason="API check",
                    message="Dropbox did not accept the access token (HTTP 401).",
                    hint=(
                        f"Set a current {self.token_env} value with the files.metadata.read "
                        "scope, then restart the app and try again. You can also select Open in browser."
                    ),
                )
            if status in (403, 409):
                return ctx.make_result(
                    state=ResolveState.NEEDS_ACTION,
                    reason="API check",
                    message=f"Dropbox refused access to this folder (HTTP {status}).",
                    hint=(
                        "The shared link may be expired, password-protected, or limited to "
                        f"invited members, or {self.token_env} may need the files.metadata.read "
                        "scope. Select Open in browser to view the folder there."
                    ),
                )
            return None

        def fetch_page(node: object, cursor: str | None) -> ApiResponse:
            if cursor is None:
                return ctx.api_request(
                    "POST",
                    f"{self.api_base}/2/files/list_folder",
                    headers=headers,
                    json_body={
                        "path": str(node),
                        "shared_link": {"url": canonical},
                        "recursive": False,
                    },
                )
            return ctx.api_request(
                "POST",
                f"{self.api_base}/2/files/list_folder/continue",
                headers=headers,
                json_body={"cursor": cursor},
            )

        def next_cursor(page: dict) -> str | None:
            if not page.get("has_more"):
                return None
            value = page.get("cursor")
            if not isinstance(value, str) or not value:
                raise folder_bad_reply(api.service, api.api_name)
            return value

        def read_item(item: object, node: object, walk: FolderWalk) -> bool:
            if not isinstance(item, dict):
                walk.skip()
                return False
            tag = item.get(".tag") or item.get("tag")
            name = clean_filename(item.get("name")) or ""
            if not name:
                walk.skip()
                return False
            if tag == "folder":
                raw_path = item.get("path_lower") or item.get("path_display")
                child_path = str(raw_path or "").strip()
                if not child_path.startswith("/"):
                    base_path = str(node).rstrip("/")
                    child_path = f"{base_path}/{child_path or name}"
                walk.add_folder(child_path, clean_relative_path(f"{walk.path}/{name}"))
                return False
            if tag != "file":
                walk.skip()
                return False
            # Dropbox documents no public per-file link inside a shared
            # folder; downloading one file needs sharing/get_shared_link_file
            # with the token. Entries stay for reference only.
            entry = FolderEntry(
                name=name,
                url="",
                size_bytes=parse_size(item.get("size")),
                path=walk.path,
            )
            if not walk.add_file(entry):
                return True
            return False

        walk = FolderWalk()
        failure = walk_folder_pages(
            walk,
            api=api,
            items_key="entries",
            root="",
            fetch_page=fetch_page,
            node_key=lambda node: str(node).lower() or "/",
            read_item=read_item,
            next_cursor=next_cursor,
            auth=auth,
        )
        if failure is not None:
            return failure
        entries = walk.entries
        skipped = walk.skipped
        truncated = walk.truncated
        last_status = walk.last_status

        notes = ["Folder contents came from Dropbox's official API."]
        notes.append(
            f"Your {self.token_env} was sent only to api.dropboxapi.com and is not part "
            "of any link."
        )
        notes.append(
            "Dropbox does not provide separate public links for files inside a shared "
            "folder, so these files are listed for reference only and cannot be added "
            "to the queue. Select Open in browser to view the folder and download it there."
        )
        if skipped:
            notes.append(f"{skipped} item(s) in this folder had no usable name and were skipped.")
        if truncated:
            notes.append(
                f"The folder is larger than the listing limit; only {len(entries)} file(s) are listed."
            )
        listing = FolderListing(
            name=folder_name,
            entries=tuple(entries),
            notes=tuple(notes),
            skipped=skipped,
            truncated=truncated,
        )
        if not entries:
            message = f"Dropbox folder “{folder_name}” has no files that can be listed."
        else:
            message = f"Dropbox folder “{folder_name}” has {len(entries)} file(s)."
            if truncated:
                message += " The folder is larger than the listing limit."
        return ctx.make_result(
            state=ResolveState.READY,
            kind=ContentKind.FOLDER,
            status=last_status,
            reason="API check",
            filename=folder_name,
            size_bytes=listing.total_bytes,
            message=message,
            notes=tuple(notes),
            folder=listing,
        )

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
