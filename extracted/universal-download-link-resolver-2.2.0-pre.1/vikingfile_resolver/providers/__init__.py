"""Provider registry. New hosts can be added as one module and one entry here."""

from __future__ import annotations

from .base import (
    ApiResponse,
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

# Imported after base helpers to avoid circular imports at package load.
from .vikingfile import VikingFileProvider  # noqa: E402
from .pixeldrain import PixeldrainProvider  # noqa: E402
from .gofile import GoFileProvider  # noqa: E402
from .mediafire import MediaFireProvider  # noqa: E402
from .google_drive import GoogleDriveProvider  # noqa: E402
from .dropbox import DropboxProvider  # noqa: E402
from .onedrive import OneDriveProvider  # noqa: E402
from .mega import MegaProvider  # noqa: E402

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
)


def providers() -> tuple[Provider, ...]:
    """Return registered providers in priority order."""
    return _PROVIDERS


def provider_names() -> tuple[str, ...]:
    return tuple(provider.name for provider in _PROVIDERS)


def provider_ids() -> tuple[str, ...]:
    return tuple(provider.id for provider in _PROVIDERS)


def detect_provider(url: str) -> Provider | None:
    """Return the first provider that recognizes *url*, or None."""
    for provider in _PROVIDERS:
        if provider.matches(url):
            return provider
    return None


__all__ = [
    "ApiResponse",
    "Provider",
    "ProviderContext",
    "api_request",
    "clean_filename",
    "detect_provider",
    "env_setting",
    "follow_redirects",
    "parse_size",
    "provider_ids",
    "provider_names",
    "providers",
    "safe_http_url",
    "validate_endpoint",
]
