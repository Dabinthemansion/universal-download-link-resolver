# Provider extensions — developer guide

This guide explains how to add a file-host provider to Universal Download Link Resolver 2.2.0 without editing the resolver or the UI. Built-in providers use the same contract, so the eleven built-ins are working examples.

## Where the code lives

| File | Purpose |
| --- | --- |
| `vikingfile_resolver/providers/contract.py` | Declarations (`CredentialSpec`, `ProviderCapabilities`, `HostMatcher`, `LinkInfo`, `DetectedLink`, `FileMetadata`), the extension API version, validation rules and `ProviderError`. |
| `vikingfile_resolver/providers/base.py` | `Provider` base class, `ExtensionProvider` hook flow, `ProviderContext` helpers and the API client. |
| `vikingfile_resolver/providers/__init__.py` | The built-in registry in priority order, `register_provider()`, `unregister_provider()`, `restore_providers()`, `detect_provider()`, `detect_link()`, `providers()` and `provider_ids()`. |
| `vikingfile_resolver/provider_loader.py` | Opt-in loader for extension files in the extensions folder: `load_extensions()`, `unload_extensions()`, `extensions_dir()`, `ensure_extensions_dir()` and the `ExtensionReport` result types. |
| `vikingfile_resolver/catalog.py` | Data used by the **Supported Hosts** page; it reads declarations from the registry. |
| `vikingfile_resolver/child_env.py` | Removes every declared credential variable from child-process environments. |
| `tests/test_provider_extensions.py` | Contract, registration, isolation, output-validation and fixture-server tests to copy from. |
| `tests/test_provider_loader.py` | Folder loading, validation, rollback, reload, unload, built-in protection and preference tests. |

## Minimal extension

```python
from urllib.parse import urlsplit

from vikingfile_resolver.providers import (
    CredentialSpec,
    DetectedLink,
    ExtensionProvider,
    FileMetadata,
    HostMatcher,
    LinkInfo,
    ProviderCapabilities,
    ProviderContext,
    host_from_url,
    register_provider,
)


class ExampleProvider(ExtensionProvider):
    """Read metadata from an API, then probe the download URL."""

    id = "examplehost"          # 2-32 lowercase letters, digits or underscores
    name = "Example Host"       # unique, 1-80 visible characters
    version = "1.0"
    hosts = ("examplehost.test",)
    host_matcher = HostMatcher(
        exact=("examplehost.test",),
        suffixes=("cdn.examplehost.test",),
    )
    capabilities = ProviderCapabilities(
        link_detection=True,
        metadata=True,
        direct_download=True,
        browser_fallback=True,
        official_api=True,
        public_access=True,
    )
    browser_message = "Example Host needs its download page in the browser."
    browser_hint = "Select Open in browser to download the file there."

    def __init__(self, api_base: str) -> None:
        self._api_base = api_base.rstrip("/")

    def parse_link(self, url: str) -> LinkInfo:
        parts = [part for part in urlsplit(url).path.split("/") if part]
        if len(parts) >= 2 and parts[0] == "f":
            return LinkInfo(kind="file", identifier=parts[1])
        return LinkInfo()

    def allowed_api_hosts(self) -> tuple[str, ...]:
        return (host_from_url(self._api_base),)

    def credentials(self) -> tuple[CredentialSpec, ...]:
        return (
            CredentialSpec(
                "EXAMPLEHOST_TOKEN",
                required=True,
                transport="bearer",
                allowed_hosts=self.allowed_api_hosts(),
                description="Read-only API token for file metadata.",
            ),
        )

    def fetch_metadata(
        self, ctx: ProviderContext, link: DetectedLink
    ) -> FileMetadata | None:
        token = ctx.credential("EXAMPLEHOST_TOKEN")
        if not token:
            raise ctx.provider_error("auth", "The Example Host token is missing.")
        response = ctx.api_request(
            "GET",
            f"{self._api_base}/v1/files/{link.identifier}",
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status != 200:
            raise ctx.provider_error(
                "error", f"Example Host returned HTTP {response.status}."
            )
        payload = response.json()
        if not isinstance(payload, dict):
            raise ctx.provider_error("bad_reply", "Example Host returned an unreadable reply.")
        return FileMetadata(
            filename=payload.get("name"),
            size_bytes=payload.get("size"),
            content_type=payload.get("mime"),
            source="Example Host API",
        )

    def resolve_direct(
        self,
        ctx: ProviderContext,
        link: DetectedLink,
        metadata: FileMetadata | None = None,
    ):
        if metadata is None or not metadata.filename:
            return None
        return ctx.probe(f"{self._api_base}/download/{link.identifier}")


provider = ExampleProvider("https://api.examplehost.test")
register_provider(provider)
```

The host in `api_base` must be HTTPS. Plain HTTP is allowed only for loopback hosts (`127.0.0.1`, `localhost`, `::1`) in tests. After registration, links for `examplehost.test` resolve through `ExampleProvider` with no resolver or UI change.

**Two ways to register a provider.** Save the file in the extensions folder and turn on **Settings > 03 / Provider Extensions** (off by default): the window, `--resolve` and a current build of the packaged executable load it at startup. See **Loading an extension from a folder** below for the folder path, file rules and limits. Or register the provider in code before the window or `Resolver.resolve()` starts, for example in a source run:

```python
import example_provider  # the file above calls register_provider() on import
from vikingfile_resolver.ui import run

run()
```

Registration adds the provider to the end of the priority order, after BZZHR. Built-in hosts keep their earlier priority. To replace a provider with the same id, call `register_provider(new_provider, replace=True)`. A file that calls `register_provider()` while the extensions folder loads is also accepted.

## Standard hook flow (`ExtensionProvider`)

`ExtensionProvider.resolve()` runs these steps in order:

1. If `ctx.detection.kind` is not `"file"`, return `browser_fallback()`.
2. If `capabilities.metadata` is true, call `fetch_metadata(ctx, link)`. A returned `FileMetadata` is validated; `None` means no metadata.
3. If `capabilities.direct_download` is true, call `resolve_direct(ctx, link, metadata)`. A non-`None` `ResolveResult` is returned after metadata is applied. `None` means fall back to the browser.
4. Otherwise return `browser_fallback(ctx, link, metadata)`, which uses `browser_message`, `browser_hint`, `browser_notes` and any available metadata.

Override `resolve(ctx)` directly (as the built-ins do) when a provider needs a different flow.

### `ProviderContext` helpers

- `ctx.detection` — the validated `DetectedLink` for this request.
- `ctx.credential(env_var)` — returns one credential declared by this provider, or `None` when unset. Any other variable raises `credential_denied`, including another provider's variable.
- `ctx.api_request(method, url, *, headers=None, json_body=None, form_body=None)` — API call to a declared host. HTTPS only (loopback HTTP in tests), no browser cookies, no redirect following. Returns a response with `.status` and `.json()`.
- `ctx.probe(url, *, credential_headers=None, credential_hosts=())` — checks a candidate download URL with the shared redirect and range probe. Credential headers are sent only to `credential_hosts` over HTTPS (plain HTTP only for loopback hosts in tests) and are stripped on cross-host redirects.
- `ctx.follow_redirects(url)` — follows up to five redirects without credentials.
- `ctx.make_result(state=..., message=..., hint=..., kind=..., status=..., reason=..., final_url=..., filename=..., size_bytes=..., size_display=..., content_type=..., notes=..., folder=...)` — builds a `ResolveResult` tied to this provider, input URL and host. `size_display` is filled from `size_bytes` when omitted. `folder` takes a `FolderListing` (`name`, `entries` of `FolderEntry(name, url, size_bytes, content_type, path, direct)`, `notes`, `skipped`, `truncated`) and is meant for `kind=ContentKind.FOLDER` with `state=ResolveState.READY`.
- `ctx.apply_metadata(result, filename=..., size_bytes=..., content_type=...)` — fills result details from API metadata.
- `ctx.provider_error(kind, message, hint=None)` — standard error with a stable code and default hint.
- `ctx.secret_values()` — values loaded through this context; the runtime checks results against them.

## Declarations and validation

`validate_provider_contract()` runs at registration and on every built-in at import. It raises `ProviderRegistrationError` when a rule fails.

| Item | Rule |
| --- | --- |
| Base class | Must inherit from `Provider` (`ExtensionProvider` does). |
| `id` | `^[a-z][a-z0-9_]{1,31}$`, unique among registered providers. |
| `name` | 1-80 visible characters, unique among registered providers. |
| `version` | Up to four dot-separated parts such as `1.0` or `2.1.0-beta`. |
| `api_version` | Must equal `EXTENSION_API_VERSION` (`1`). |
| `capabilities` | Must be a `ProviderCapabilities` instance. Declare only what the code really does; the **Supported Hosts** page and Batch Inspector read these flags. |
| `hosts` | Non-empty tuple of valid hostnames. |
| host matcher | `host_matcher` (or suffix rules built from `hosts`) must cover every host in `hosts`, and `matches()` must accept each host. |
| `allowed_api_hosts()` | Tuple of valid hostnames; `api_request()` refuses any other host. |
| `credentials()` | Tuple of `CredentialSpec`. Each `env_var` must match `^[A-Z][A-Z0-9_]{2,63}$`, start with `<ID>_` in uppercase, be unique, and not be owned by another provider or listed in `RESERVED_CREDENTIAL_ENV_NAMES` (`FILEKEEPER_API_KEY`). `required` must be a bool; `transport` must be one of `query`, `header`, `bearer`, `basic`, `form`, `api`; `allowed_hosts` must be a non-empty tuple of provider or API hosts; `description` must be at most 300 characters. |
| `credential_env_names()` | Must match the names from `credentials()`. |
| Detection | `detect()` is called for every host in the effective matcher (`HostMatcher.exact` plus `HostMatcher.suffixes`, or the `hosts` suffixes when no matcher is set) with `https://<host>/`; it must return a valid `DetectedLink` without network calls. |

`parse_link()` and `detect()` must never make network requests. Return `LinkInfo(kind="file", identifier=...)` for file links; other kinds (`folder`, `unsupported`, `unknown`, `share`, `short_link`, `content`) describe links the app will not download as one file. The built-in Pixeldrain, Google Drive, Dropbox and OneDrive providers handle `folder` links with their own folder listing; an extension that returns `folder` gets the normal browser fallback from `ExtensionProvider`.

## Runtime checks

- **Credentials are scoped.** `ctx.credential()` accepts only variables declared by the provider, and never one owned by another registered provider. Values are read from the process environment and remembered only to block leaks; they are not logged or saved.
- **API hosts are allowlisted.** `api_request()` rejects undeclared hosts and non-HTTPS URLs (except loopback in tests) before any request is sent. It does not follow redirects and sends no browser cookies.
- **Results are validated.** `validate_provider_result()` blocks a result when the provider name, state, kind, HTTP status (0-999), input or final URL (must be `http://` or `https://` without user name or password), file name, size, text length, redirect hop or flags are invalid. A folder listing is checked by `validate_folder_listing()`: up to 1,000 entries, safe file names, `http://` or `https://` entry links without user name or password, sizes, types, paths and flags. It also blocks any result whose text, notes or folder entry values contain a loaded credential value. The error code is `provider_bad_output`.
- **Metadata is validated.** `validate_file_metadata()` checks the file name, non-negative size below 10^15 bytes, content type and source lengths.
- **Detection is validated.** `validate_detected_link()` requires provider id, URL, host, kind, identifier, file name and detail limits to be consistent with the provider and input.
- **Unexpected errors are hidden.** An unexpected exception in detection, matching or resolution becomes `ProviderError(kind="error")` with the message "<Provider> failed with an internal error."; internal details never reach the UI.
- **Child processes are cleaned.** `child_env.clean_child_environment()` removes the declared credential names of every registered provider (all case variants) and `FILEKEEPER_API_KEY` from download-manager and helper child environments.

### Error kinds

| Kind | Code | Default meaning |
| --- | --- | --- |
| `error` | `provider_error` | Generic provider failure. |
| `auth` | `provider_auth` | Missing or rejected credential. |
| `not_found` | `provider_not_found` | File is missing or removed. |
| `rate_limit` | `rate_limited` | Wait before trying again. |
| `unavailable` | `provider_unavailable` | Provider is temporarily unavailable. |
| `bad_reply` | `provider_bad_reply` | The API reply could not be read. |
| `config` | `provider_config` | Provider setup problem. |
| `credential_denied` | `provider_credential_denied` | The provider asked for a credential it may not use. |
| `host_denied` | `provider_host_denied` | The provider asked for a host it may not call. |
| `contract` | `provider_bad_output` | Detection, metadata or result failed validation. |
| `internal` | `provider_error` | Unexpected failure, reported safely. |

Use `ctx.provider_error(kind, message, hint=None)` or `provider_error(...)` so codes and hints stay consistent. Never put a credential value in a message, hint, note or URL.

## Testing a provider

1. Add a local fixture HTTP server handler (see `ExtensionFixtureHandler` in `tests/test_provider_extensions.py`) that serves metadata JSON and a small file body, and records requests and headers.
2. Test `parse_link()`/`detect_link()` for file links, folders or unsupported links, and check that no network call happens during detection.
3. Test the full `Resolver().resolve()` flow with a scoped registry (or a test provider registered and then unregistered in `finally`). Assert state, filename, size, final URL, notes and that credential headers appear only on API hosts.
4. Test error paths: missing credential, rejected credential, 404, unreadable JSON, network failure, browser fallback and a result that contains the credential (must be blocked with `provider_bad_output`).
5. Test child environment cleaning with a declared variable and an undeclared one.
6. Run `.venv\Scripts\python -m unittest tests.test_provider_extensions -v` and then the full suite.

## Loading an extension from a folder

The app can load extension files from a local folder at startup. Loading is off by default. Turn it on in **Settings > 03 / Provider Extensions** with **Load provider extensions from the extensions folder** and confirm the trusted-code dialog. The choice is saved as `load_extensions` in `preferences.json`.

- **Folder:** `%LOCALAPPDATA%\Universal Download Link Resolver\extensions`, or `~/.vikingfile-download-resolver/extensions` when `LOCALAPPDATA` is not set. Set `VIKINGFILE_RESOLVER_EXTENSIONS_DIR` to use a different folder.
- **Files:** the loader scans the top-level `*.py` files in name order, up to 50 files. Names that start with `_` or `.`, other file types and subfolders are ignored. The suffix can be any letter case, and the loader does not write `__pycache__` files into the folder.
- **Finding providers:** a file can create a `Provider` (or `ExtensionProvider`) instance at module level, place instances in a module-level tuple or list such as `PROVIDERS`, or call `register_provider()` while it loads. Import-time code runs, so keep module-level code free of side effects other than the extension setup. A file that calls `load_extensions()` or `unload_extensions()` while it is loading gets an error and is not loaded.
- **Validation:** every provider from the file is validated with `validate_provider_contract()` before it joins the registry, the same as a built-in. Credentials must start with the provider id in uppercase plus `_` and are stripped from child-process environments. A file that adds no provider is a problem.
- **All or nothing:** if anything in a file fails (syntax error, exception on import, contract error, duplicate id), the loader removes every provider that file added and reports one problem with the file name and a short reason. Other files still load.
- **Existing providers are protected:** after a file loads, the loader checks that every provider registered before it is still registered as the same object in the same order. A file that replaces, removes or reorders an existing provider is rejected and the registry is restored with `restore_providers()`.
- **Status:** **Settings** shows the loaded files and their provider ids, and lists problems in a warning colour. The log gets one line per loaded file and one warning per problem.
- **Reload and unload:** **Reload extensions** calls `load_extensions()` again: the providers added by the previous call are removed first, then the folder is read again, so edits, new files and deleted files take effect without a restart. Turning the switch off calls `unload_extensions()` and does not read or run any file. A provider registered by other code is never removed.
- **Command line:** `--resolve` calls `load_extensions(enabled=load_prefs().load_extensions)`, so it follows the same switch. `--self-test` calls `load_extensions(enabled=False)` to confirm the loader is bundled and never runs user files.

```python
# %LOCALAPPDATA%\Universal Download Link Resolver\extensions\example.py
from vikingfile_resolver.providers import ExtensionProvider, HostMatcher, LinkInfo


class ExampleProvider(ExtensionProvider):
    id = "examplehost"
    name = "Example Host"
    hosts = ("examplehost.test",)
    host_matcher = HostMatcher(exact=("examplehost.test",))

    def parse_link(self, url: str) -> LinkInfo:
        ...  # Return LinkInfo(kind="file", identifier=...) for file links.


provider = ExampleProvider()  # Registered when Load provider extensions is on.
```

`load_extensions(directory=None, *, enabled=True)` returns a frozen `ExtensionReport` with `directory`, `enabled`, `files`, `loaded` (`LoadedExtension(file, providers)`) and `problems` (`ExtensionProblem(file, message)`).

### Adding a built-in provider

Adding an extension through `register_provider()` or the extensions folder needs no core edits. Adding a new built-in also needs:

- Append the instance to `_PROVIDERS` in `vikingfile_resolver/providers/__init__.py`.
- Update the expected order and count in `tests/test_provider_extensions.py` (`ProviderCompatibilityTests`) and the local detection samples.
- Update the `providers_check()` samples and order in `app.py` so the frozen `--self-test` covers it.
- Update the **Supported hosts** and **Provider notes and limits** tables in `README.md`, the host table in `docs/USER_GUIDE.md` and the API token table when the provider has credentials.
- Add a test class in `tests/test_providers.py` and a row in the capability list below.

## Built-in provider capabilities (2.2.0)

This table matches the `capabilities()` and `credentials()` declarations of the eleven built-ins as registered in 2.2.0, checked by `ProviderCompatibilityTests` where they are asserted. `browser_fallback` is `True` for all eleven, and `batch_metadata` is `False` for all eleven; both columns are omitted here to save space. A `*` marks a required credential.

| Provider | Metadata | Direct download | Official API | Public links | Credential |
| --- | --- | --- | --- | --- | --- |
| VikingFile | Yes | Yes | No | Yes | None (optional browser sign-in for VikingFile only) |
| Pixeldrain | Yes | Yes | Yes | Yes | Optional `PIXELDRAIN_API_KEY` |
| GoFile | Yes | Yes | Yes | No | Required `GOFILE_TOKEN` |
| MediaFire | Yes | Yes | Yes | Yes | Optional `MEDIAFIRE_SESSION_TOKEN` |
| Google Drive | Yes | Yes | Yes | Yes | Required `GOOGLE_DRIVE_ACCESS_TOKEN` or `GOOGLE_DRIVE_API_KEY` |
| Dropbox | Yes | Yes | Yes | Yes | Optional `DROPBOX_ACCESS_TOKEN` |
| OneDrive | Yes | Yes | Yes | No | Required `ONEDRIVE_ACCESS_TOKEN` |
| MEGA | Yes (local decrypt) | No | Yes | Yes | None |
| DataNodes | Yes (`DATANODES_API_KEY` only) | No | Yes | Yes | Optional `DATANODES_API_KEY` |
| FileKeeper | No | No | No | Yes | None (no API request) |
| BZZHR | Yes (share page name and file probe) | Yes | No | Yes | None (no API request or key) |

VikingFile declares metadata and direct-download support because it uses the existing page resolver for titles, sizes and direct-link probes. MediaFire's direct-download flag covers links that work without a session token. Where a credential is missing or cannot be used, the provider returns **Action needed** instead of a direct download. For behaviour and limits, see the **Supported hosts** and **Provider notes and limits** sections in `README.md`.

## Limitations

- Extensions must be written in Python. There is no plugin download or marketplace; extension files are loaded only from the local extensions folder and only when **Load provider extensions** is on (off by default).
- The published `v2.2.0-pre.3` executable predates folder loading and contains only the eleven built-in providers. A build from the current source bundles `provider_loader.py`: the window and `--resolve` load the extensions folder when the preference is on, and `--self-test` checks the loader with loading disabled.
- The extension runs in the app process with the same Python permissions as the app, and the loader has no sandbox. Install or write extensions only from sources you trust; the settings switch asks for confirmation before loading starts.
- Extensions cannot solve CAPTCHAs, expand folders or hand credentials to download managers. A download that needs a credential stays **Action needed** unless an anonymous signed URL works.
- Capability flags are declarations. The UI trusts them for labels and Batch Inspector behaviour, so keep them accurate and back them with tests.
- `EXTENSION_API_VERSION` is `1`. A future incompatible contract change will increase it, and old providers will fail registration with a clear message.
