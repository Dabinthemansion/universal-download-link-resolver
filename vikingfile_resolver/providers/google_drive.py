"""Google Drive provider using the official Google Drive API v3."""

from __future__ import annotations

import re
import urllib.parse

from ..folders import (
    FolderApi,
    FolderWalk,
    clean_relative_path,
    folder_api_failure,
    folder_json,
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
from ..url_safety import host_in_domains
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

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_FOLDER_MIME = "application/vnd.google-apps.folder"
_EDITOR_MIME_PREFIX = "application/vnd.google-apps."
_FOLDER_API = FolderApi(
    service="Google Drive",
    api_name="Google Drive API",
    noun="folder",
    not_found_hint=(
        "Check that the link is correct and the folder is shared, or ask "
        "the owner for access."
    ),
)


def _parse_drive_url(url: str) -> tuple[str, str | None, str | None]:
    """Return (kind, file_id, direct_candidate_url)."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    segments = [urllib.parse.unquote(item) for item in parts.path.split("/") if item]
    lower = [item.lower() for item in segments]
    query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))

    if host == "docs.google.com":
        if (
            len(segments) >= 3
            and lower[0] in ("document", "spreadsheets", "presentation", "forms")
            and lower[1] == "d"
        ):
            return "editor", segments[2], None
        return "unknown", None, None

    if host == "drive.usercontent.google.com":
        file_id = query.get("id", "").strip()
        if file_id:
            return "file", file_id, url
        return "unknown", None, None

    if host != "drive.google.com" and not host.endswith(".drive.google.com"):
        return "unknown", None, None

    if "folders" in lower:
        position = lower.index("folders")
        if position + 1 < len(segments):
            return "folder", segments[position + 1], None
        return "folder", None, None

    if "file" in lower:
        start = lower.index("file")
        for position in range(start + 1, len(segments) - 1):
            if lower[position] == "d" and segments[position + 1]:
                return "file", segments[position + 1], None

    if lower and lower[0] in ("open", "uc"):
        file_id = query.get("id", "").strip()
        if file_id:
            return "file", file_id, None

    return "unknown", None, None


class GoogleDriveProvider(Provider):
    id = "google_drive"
    name = "Google Drive"
    hosts = ("drive.google.com", "docs.google.com", "drive.usercontent.google.com")
    host_matcher = HostMatcher(
        exact=("drive.google.com", "docs.google.com", "drive.usercontent.google.com"),
        suffixes=("drive.google.com",),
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
        api_base: str = "https://www.googleapis.com",
        access_token_env: str = "GOOGLE_DRIVE_ACCESS_TOKEN",
        api_key_env: str = "GOOGLE_DRIVE_API_KEY",
    ) -> None:
        self.api_base = validate_endpoint(api_base, label="Google Drive API endpoint")
        self.access_token_env = access_token_env
        self.api_key_env = api_key_env

    def parse_link(self, url: str) -> LinkInfo:
        kind, file_id, direct_url = _parse_drive_url(url)
        details = {"direct_url": direct_url} if direct_url else {}
        return LinkInfo(kind=kind, identifier=file_id, details=details)

    def allowed_api_hosts(self) -> tuple[str, ...]:
        return (host_from_url(self.api_base),)

    def credentials(self) -> tuple[CredentialSpec, ...]:
        hosts = self.allowed_api_hosts()
        return (
            CredentialSpec(
                self.access_token_env,
                required=False,
                transport="bearer",
                allowed_hosts=hosts,
                description="Optional Google OAuth access token for private Drive files.",
            ),
            CredentialSpec(
                self.api_key_env,
                required=False,
                transport="query",
                allowed_hosts=hosts,
                description="Optional Google API key for public Drive files.",
            ),
        )

    def _needs_action(
        self,
        ctx: ProviderContext,
        message: str,
        hint: str,
        *,
        filename: str | None = None,
        size_bytes: int | None = None,
        content_type: str | None = None,
        notes: tuple[str, ...] = (),
    ) -> ResolveResult:
        return ctx.make_result(
            state=ResolveState.NEEDS_ACTION,
            kind=ContentKind.OTHER,
            reason="API check",
            filename=filename,
            size_bytes=size_bytes,
            content_type=content_type,
            message=message,
            hint=hint,
            notes=notes,
        )

    def _folder_get(
        self,
        ctx: ProviderContext,
        path: str,
        params: dict[str, str],
        *,
        token: str | None,
        api_key: str | None,
    ) -> ApiResponse:
        """Call one Drive API endpoint for a folder listing with the same auth rules as files."""
        query = dict(params)
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        else:
            query["key"] = api_key or ""
        url = f"{self.api_base}{path}?{urllib.parse.urlencode(query)}"
        return ctx.api_request("GET", url, headers=headers)

    def _folder_auth(self, ctx: ProviderContext, status: int) -> ResolveResult | None:
        """Turn a refused Drive folder credential into an action result."""
        if status == 401:
            return self._needs_action(
                ctx,
                "Google Drive did not accept the access credential (HTTP 401).",
                (
                    f"Set a current {self.access_token_env} or {self.api_key_env}, then "
                    "restart the app and try again. You can also select Open in browser."
                ),
            )
        if status == 403:
            return self._needs_action(
                ctx,
                "Google Drive refused access to this folder (HTTP 403).",
                (
                    "Check that the folder is shared with you and that your Google API "
                    "credential is valid. You can also select Open in browser."
                ),
            )
        return None

    def _resolve_folder(self, ctx: ProviderContext, folder_id: str) -> ResolveResult:
        """List the files of a Drive folder with the Drive API v3 files.list call."""
        token = ctx.credential(self.access_token_env)
        api_key = ctx.credential(self.api_key_env)
        if not (token or api_key):
            return self._needs_action(
                ctx,
                "Google Drive needs a Google API key or OAuth access token to list this folder.",
                (
                    f"Set {self.api_key_env} for public folders or "
                    f"{self.access_token_env} for private folders, then restart the app "
                    "and try again. You can also select Open in browser."
                ),
                notes=(
                    "Google Drive has no documented sign-in-free metadata API. Browser cookies are not used for Google Drive.",
                ),
            )

        api = _FOLDER_API

        def auth(status: int) -> ResolveResult | None:
            return self._folder_auth(ctx, status)

        quoted_folder = urllib.parse.quote(folder_id, safe="")
        response = self._folder_get(
            ctx,
            f"/drive/v3/files/{quoted_folder}",
            {"fields": "id,name,mimeType", "supportsAllDrives": "true"},
            token=token,
            api_key=api_key,
        )
        payload = folder_json(response)
        failure = folder_api_failure(response, payload, api, auth=auth)
        if failure is not None:
            return failure
        assert isinstance(payload, dict)
        if payload.get("mimeType") != _FOLDER_MIME:
            return self._needs_action(
                ctx,
                "This Google Drive link is not a folder.",
                (
                    "Paste a Google Drive folder link such as "
                    "https://drive.google.com/drive/folders/FOLDER_ID, or select Open in browser."
                ),
            )
        folder_name = clean_filename(payload.get("name")) or "Google Drive folder"

        def fetch_page(node: object, cursor: str | None) -> ApiResponse:
            params = {
                "q": f"'{node}' in parents and trashed = false",
                "fields": "nextPageToken,files(id,name,mimeType,size)",
                "pageSize": "1000",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if cursor:
                params["pageToken"] = cursor
            return self._folder_get(
                ctx, "/drive/v3/files", params, token=token, api_key=api_key
            )

        def next_cursor(page: dict) -> str | None:
            next_token = page.get("nextPageToken")
            return next_token if isinstance(next_token, str) and next_token else None

        def read_item(item: object, node: object, walk: FolderWalk) -> bool:
            if not isinstance(item, dict):
                walk.skip()
                return False
            item_id = item.get("id")
            if not isinstance(item_id, str) or not _ID_RE.fullmatch(item_id):
                walk.skip()
                return False
            mime = item.get("mimeType") if isinstance(item.get("mimeType"), str) else None
            if mime == _FOLDER_MIME:
                child_name = clean_filename(item.get("name")) or ""
                walk.add_folder(
                    item_id, clean_relative_path(f"{walk.path}/{child_name}")
                )
                return False
            if mime and mime.startswith(_EDITOR_MIME_PREFIX):
                walk.skip()
                return False
            name = clean_filename(item.get("name")) or item_id
            entry = FolderEntry(
                name=name,
                url=(
                    "https://drive.google.com/file/d/"
                    f"{urllib.parse.quote(item_id, safe='')}/view"
                ),
                size_bytes=parse_size(item.get("size")),
                content_type=mime,
                path=walk.path,
            )
            if not walk.add_file(entry):
                return True
            return False

        walk = FolderWalk()
        failure = walk_folder_pages(
            walk,
            api=api,
            items_key="files",
            root=folder_id,
            fetch_page=fetch_page,
            node_key=lambda node_id: node_id,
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

        notes = ["Folder contents came from Google Drive's official API."]
        if token:
            notes.append(
                f"Your {self.access_token_env} was sent only to the Google API host "
                "and is not part of the file links."
            )
        else:
            notes.append(
                f"Your {self.api_key_env} was sent only to the Google API host and is "
                "not part of the file links."
            )
        if skipped:
            notes.append(
                f"{skipped} Google Docs, Sheets, Slides, Forms or shortcut item(s) were "
                "skipped; open the folder in the browser to use them."
            )
        if truncated:
            notes.append(
                f"The folder is larger than the listing limit; only {len(entries)} "
                "file(s) are listed."
            )
        listing = FolderListing(
            name=folder_name,
            entries=tuple(entries),
            notes=tuple(notes),
            skipped=skipped,
            truncated=truncated,
        )
        if not entries:
            if skipped:
                message = f"Google Drive folder “{folder_name}” has no downloadable files."
            else:
                message = f"Google Drive folder “{folder_name}” is empty."
        elif truncated:
            message = (
                f"Google Drive folder “{folder_name}” is large; only the first "
                f"{len(entries)} file(s) are listed."
            )
        else:
            message = f"Google Drive folder “{folder_name}” has {len(entries)} file(s)."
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

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        kind = ctx.detection.kind
        file_id = ctx.detection.identifier
        direct_url = ctx.detection.detail("direct_url")
        if kind == "folder":
            if file_id and _ID_RE.fullmatch(file_id):
                return self._resolve_folder(ctx, file_id)
            return self._needs_action(
                ctx,
                "This Google Drive folder link has no valid folder ID.",
                "Paste a link such as https://drive.google.com/drive/folders/FOLDER_ID, or select Open in browser.",
            )
        if kind == "editor":
            return self._needs_action(
                ctx,
                "Google Docs, Sheets, Slides and Forms need an export format, so this app cannot pass them as a single file.",
                "Select Open in browser to open the file and download or export it there.",
            )
        if kind != "file" or not file_id or not _ID_RE.fullmatch(file_id):
            return self._needs_action(
                ctx,
                "This Google Drive link is not a single-file link.",
                "Paste a link such as https://drive.google.com/file/d/FILE_ID/view, or select Open in browser.",
            )

        token = ctx.credential(self.access_token_env)
        api_key = ctx.credential(self.api_key_env)
        if direct_url and not (token or api_key):
            result = ctx.probe(direct_url)
            result.notes = [
                *result.notes,
                "This direct Google Drive link was checked without the Drive API.",
            ]
            if result.state is ResolveState.READY:
                result.message = "Direct Google Drive download link resolved."
                return result
            return self._customize_probe(result, used_credential=False, token_used=False)

        if not (token or api_key):
            return self._needs_action(
                ctx,
                "Google Drive needs a Google API key or OAuth access token.",
                (
                    f"Set {self.api_key_env} for public files or "
                    f"{self.access_token_env} for private files, then restart the app "
                    "and try again. You can also select Open in browser."
                ),
                notes=(
                    "Google Drive has no documented sign-in-free metadata API. Browser cookies are not used for Google Drive.",
                ),
            )

        params = {
            "fields": "id,name,mimeType,size,webContentLink,capabilities/canDownload",
            "supportsAllDrives": "true",
        }
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        else:
            params["key"] = api_key or ""
        url = (
            f"{self.api_base}/drive/v3/files/{urllib.parse.quote(file_id, safe='')}?"
            f"{urllib.parse.urlencode(params)}"
        )
        response = ctx.api_request("GET", url, headers=headers)
        payload: object = None
        if response.body:
            try:
                payload = response.json()
            except ResolverError:
                if response.status != 200:
                    payload = None
                else:
                    raise

        if response.status == 401:
            return self._needs_action(
                ctx,
                "Google Drive did not accept the access credential (HTTP 401).",
                (
                    f"Set a current {self.access_token_env} or {self.api_key_env}, then "
                    "restart the app and try again. You can also select Open in browser."
                ),
            )
        if response.status == 403:
            return self._needs_action(
                ctx,
                "Google Drive refused access to this file (HTTP 403).",
                (
                    "Check that the file is shared with you, that downloads are allowed, "
                    "and that your Google API credential is valid. You can also select "
                    "Open in browser."
                ),
            )
        if response.status == 404:
            raise ResolverError(
                "Google Drive says this file was not found.",
                hint="Check that the link is correct and the file is shared, or ask the owner for access.",
                code="provider_not_found",
            )
        if response.status == 429:
            raise ResolverError(
                "Google Drive is limiting requests right now.",
                hint="Wait a minute, then try again.",
                code="rate_limited",
            )
        if response.status >= 500:
            raise ResolverError(
                f"Google Drive returned a server error (HTTP {response.status}).",
                hint="Try again in a moment.",
                code="provider_error",
            )
        if response.status != 200 or not isinstance(payload, dict):
            raise ResolverError(
                f"Google Drive returned an API error (HTTP {response.status}).",
                hint="Try again later. If it keeps failing, open the link in your browser.",
                code="provider_error",
            )

        name = clean_filename(payload.get("name"))
        size = parse_size(payload.get("size"))
        mime = payload.get("mimeType") if isinstance(payload.get("mimeType"), str) else None
        api_notes = ["File details came from Google Drive's official API."]
        if token:
            api_notes.append(
                f"Your {self.access_token_env} was sent only to the Google API host "
                "and is not part of the download link."
            )
        else:
            api_notes.append(
                f"Your {self.api_key_env} was sent only to the Google API host and is "
                "not part of the download link."
            )

        if mime == _FOLDER_MIME:
            return self._needs_action(
                ctx,
                "This Google Drive file link points to a folder.",
                (
                    "Paste the folder link such as https://drive.google.com/drive/folders/FOLDER_ID "
                    "to list its files, or select Open in browser."
                ),
                filename=name,
                notes=tuple(api_notes),
            )
        if mime and mime.startswith(_EDITOR_MIME_PREFIX):
            return self._needs_action(
                ctx,
                "Google Docs, Sheets, Slides and Forms need an export format, so this app cannot pass them as a single file.",
                "Select Open in browser to open the file and download or export it there.",
                filename=name,
                content_type=mime,
                notes=tuple(api_notes),
            )
        capabilities = payload.get("capabilities")
        if isinstance(capabilities, dict) and capabilities.get("canDownload") is False:
            return self._needs_action(
                ctx,
                "The owner has disabled downloads for this Google Drive file.",
                "Select Open in browser to view the file, or ask the owner to allow downloads.",
                filename=name,
                size_bytes=size,
                content_type=mime,
                notes=tuple(api_notes),
            )

        if token:
            # Official download path for files that need the OAuth token:
            # files.get with alt=media. The bearer header is attached only to
            # the Google API host and stripped if Google redirects elsewhere.
            api_host = (urllib.parse.urlsplit(self.api_base).hostname or "").lower().rstrip(".")
            media_url = (
                f"{self.api_base}/drive/v3/files/{urllib.parse.quote(file_id, safe='')}"
                "?alt=media&supportsAllDrives=true"
            )
            media_result = ctx.probe(
                media_url,
                credential_headers={"Authorization": f"Bearer {token}"},
                credential_hosts=(api_host,),
            )
            if media_result.state is ResolveState.READY:
                final_host = (
                    urllib.parse.urlsplit(media_result.final_url).hostname or ""
                ).lower().rstrip(".")
                if not host_in_domains(final_host, (api_host,)):
                    # The redirect left the API host, so the auth header was
                    # stripped. Only call it ready when the final URL works
                    # without the token.
                    anonymous = ctx.probe(media_result.final_url)
                    if anonymous.state is ResolveState.READY:
                        ctx.apply_metadata(
                            anonymous, filename=name, size_bytes=size, content_type=mime
                        )
                        anonymous.notes = [
                            *anonymous.notes,
                            *api_notes,
                            f"The {self.access_token_env} was used only for the Google "
                            "API metadata and media check, was stripped when Google "
                            "redirected, and is not part of the download link.",
                        ]
                        anonymous.message = "Direct Google Drive file link resolved."
                        return anonymous
                effective_size = size if size is not None else media_result.size_bytes
                return self._needs_action(
                    ctx,
                    "Google Drive confirmed this file with your OAuth token, but downloading it needs that token.",
                    (
                        f"{self.access_token_env} is never added to the link or shared "
                        "with FDM or the browser. Select Open in browser to download "
                        "the file with your Google session, or share it publicly for a "
                        "direct link."
                    ),
                    filename=name or media_result.filename,
                    size_bytes=effective_size,
                    content_type=mime or media_result.content_type,
                    notes=tuple(
                        [
                            *api_notes,
                            "An authenticated files.get?alt=media probe confirmed the "
                            "file; the token is not part of the final URL.",
                        ]
                    ),
                )

        web_link = safe_http_url(payload.get("webContentLink"))
        if not web_link:
            return self._needs_action(
                ctx,
                "Google Drive did not provide a browser download link for this file.",
                (
                    "The file may be private, or it may not have downloadable binary "
                    "content. Select Open in browser to open it with your Google session."
                ),
                filename=name,
                size_bytes=size,
                content_type=mime,
                notes=tuple(api_notes),
            )

        result = ctx.probe(web_link)
        ctx.apply_metadata(result, filename=name, size_bytes=size, content_type=mime)
        result.notes = [*result.notes, *api_notes]
        if result.state is ResolveState.READY:
            result.message = "Direct Google Drive file link resolved."
            return result
        return self._customize_probe(result, used_credential=True, token_used=bool(token))

    def _customize_probe(
        self, result: ResolveResult, *, used_credential: bool, token_used: bool
    ) -> ResolveResult:
        if result.state is ResolveState.NEEDS_ACTION:
            result.message = "Google Drive returned a web page instead of the file."
            if used_credential and token_used:
                result.hint = (
                    "The file may need your Google sign-in. Select Open in browser to "
                    "download it with your browser's Google session; FDM cannot use "
                    "this private link."
                )
            else:
                result.hint = (
                    "Google Drive can show a virus-scan warning, quota page or sign-in "
                    "page. Select Open in browser to finish the download there; FDM "
                    "cannot complete that browser step."
                )
            return result

        status = result.status
        if status == 404:
            result.message = "Google Drive says this file is no longer available."
            result.hint = "Resolve the Google Drive link again, or select Open in browser."
        elif status in (401, 403):
            result.message = f"Google Drive refused the download (HTTP {status})."
            result.hint = (
                "The file may be private, restricted, or rate-limited. Resolve the "
                "Google Drive link again, or select Open in browser to download with "
                "your browser's Google session."
            )
        elif status == 410:
            result.message = "This Google Drive link has expired or the file was removed (HTTP 410)."
            result.hint = "Ask the owner for a new link, or select Open in browser."
        elif status == 429:
            result.message = "Google Drive is limiting downloads right now (HTTP 429)."
            result.hint = "Wait a while, then try again."
        else:
            result.message = f"Google Drive could not provide the file ({result.status_text})."
            result.hint = "Select Open in browser to open the file page, or try again later."
        return result
