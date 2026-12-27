"""Provider registry and extension API.

Built-in providers and external extensions share one registry. Each provider is
validated when it joins the registry, detects links locally, and resolves only
through the scoped ``ProviderContext`` helpers.
"""

from __future__ import annotations

from .base import (
    ApiResponse,
    ExtensionProvider,
    Provider,
    ProviderContext,
    api_request,
    clean_filename,
    env_setting,
    follow_redirects,
    parse_size,
    safe_http_url,
    validate_endpoint,
)
from .contract import (
    EXTENSION_API_VERSION,
    RESERVED_CREDENTIAL_ENV_NAMES,
    CredentialSpec,
    DetectedLink,
    FileMetadata,
    HostMatcher,
    LinkInfo,
    ProviderCapabilities,
    ProviderError,
    ProviderRegistrationError,
    host_from_url,
    provider_error,
    validate_detected_link,
    validate_file_metadata,
    validate_provider_contract,
    validate_provider_result,
)

# Imported after base helpers to avoid circular imports at package load.
from .vikingfile import VikingFileProvider  # noqa: E402
from .pixeldrain import PixeldrainProvider  # noqa: E402
from .gofile import GoFileProvider  # noqa: E402
from .mediafire import MediaFireProvider  # noqa: E402
from .google_drive import GoogleDriveProvider  # noqa: E402
from .dropbox import DropboxProvider  # noqa: E402
from .onedrive import OneDriveProvider  # noqa: E402
from .mega import MegaProvider  # noqa: E402
from .datanodes import DataNodesProvider  # noqa: E402
from .filekeeper import FileKeeperProvider  # noqa: E402
from .bzzhr import BzzhrProvider  # noqa: E402

# Priority order shown in the UI and used by auto-detection.
_PROVIDERS: tuple[Provider, ...] = (
    VikingFileProvider(),
    PixeldrainProvider(),
    GoFileProvider(),
    MediaFireProvider(),
    GoogleDriveProvider(),
    DropboxProvider(),
    OneDriveProvider(),
    MegaProvider(),
    DataNodesProvider(),
    FileKeeperProvider(),
    BzzhrProvider(),
)


def _validate_all(items: tuple[Provider, ...]) -> None:
    seen: list[Provider] = []
    for item in items:
        validate_provider_contract(item, existing=tuple(seen))
        seen.append(item)


_validate_all(_PROVIDERS)


def providers() -> tuple[Provider, ...]:
    """Return registered providers in priority order."""
    return _PROVIDERS


def provider_names() -> tuple[str, ...]:
    return tuple(provider.name for provider in _PROVIDERS)


def provider_ids() -> tuple[str, ...]:
    return tuple(provider.id for provider in _PROVIDERS)


def register_provider(provider: Provider, *, replace: bool = False) -> Provider:
    """Add one validated provider extension to the registry.

    The new provider goes to the end of the priority order unless ``replace`` is
    true and a provider with the same id already exists.
    """
    global _PROVIDERS
    if not isinstance(provider, Provider):
        raise ProviderRegistrationError("Provider extension must inherit from Provider.")
    current = list(_PROVIDERS)
    existing = tuple(item for item in current if item.id != provider.id)
    validate_provider_contract(provider, existing=existing)
    if any(item.id == provider.id for item in current):
        if not replace:
            raise ProviderRegistrationError(f"Provider id is already registered: {provider.id}")
        current = [provider if item.id == provider.id else item for item in current]
    else:
        current.append(provider)
    _PROVIDERS = tuple(current)
    return provider


def unregister_provider(provider_id: str) -> bool:
    """Remove a registered provider by id. Return True when one was removed."""
    global _PROVIDERS
    current = list(_PROVIDERS)
    kept = [item for item in current if item.id != provider_id]
    if len(kept) == len(current):
        return False
    _PROVIDERS = tuple(kept)
    return True


def restore_providers(snapshot: tuple[Provider, ...]) -> None:
    """Replace the registry with a snapshot taken earlier.

    The extension loader uses this to undo a failed or unsafe load. Every item
    must pass the same contract validation as a normal registration.
    """
    global _PROVIDERS
    items = tuple(snapshot)
    for item in items:
        if not isinstance(item, Provider):
            raise ProviderRegistrationError("Registry snapshot must contain Provider instances.")
    _validate_all(items)
    _PROVIDERS = items


def provider_credential_env_names() -> tuple[str, ...]:
    """Return every credential environment variable declared by a registered provider."""
    names: list[str] = []
    for provider in _PROVIDERS:
        for name in provider.credential_env_names():
            if name not in names:
                names.append(name)
    return tuple(names)


def detect_provider(url: str) -> Provider | None:
    """Return the first provider that recognizes *url*, or None."""
    for provider in _PROVIDERS:
        if provider.matches(url):
            return provider
    return None


def detect_link(url: str) -> DetectedLink | None:
    """Detect *url* locally with the first matching provider. Makes no network calls."""
    for provider in _PROVIDERS:
        if not provider.matches(url):
            continue
        link = provider.detect(url)
        if link is not None:
            return link
    return None


__all__ = [
    "ApiResponse",
    "CredentialSpec",
    "DetectedLink",
    "EXTENSION_API_VERSION",
    "ExtensionProvider",
    "FileMetadata",
    "HostMatcher",
    "LinkInfo",
    "Provider",
    "ProviderCapabilities",
    "ProviderContext",
    "ProviderError",
    "ProviderRegistrationError",
    "RESERVED_CREDENTIAL_ENV_NAMES",
    "api_request",
    "clean_filename",
    "detect_link",
    "detect_provider",
    "env_setting",
    "follow_redirects",
    "host_from_url",
    "parse_size",
    "provider_credential_env_names",
    "provider_error",
    "provider_ids",
    "provider_names",
    "providers",
    "register_provider",
    "restore_providers",
    "safe_http_url",
    "unregister_provider",
    "validate_detected_link",
    "validate_endpoint",
    "validate_file_metadata",
    "validate_provider_contract",
    "validate_provider_result",
]
