"""Provider extension contract and validation helpers.

Every provider declares its host rules, link parsing, capabilities, credentials
and allowed API hosts separately from its network resolution code. The runtime
validates declarations when a provider is registered, gives each provider a
scoped view of only its own declared credentials, and validates every result
before it reaches the UI.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Mapping

from ..models import (
    ContentKind,
    FolderEntry,
    FolderListing,
    RedirectHop,
    ResolveResult,
    ResolveState,
    ResolverError,
)

EXTENSION_API_VERSION = 1

# Credential names are namespaced to the provider id. This keeps one provider
# extension from declaring another provider's environment variable.
_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9A-Za-z_-]+){0,3}$")
_PROVIDER_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
_KIND_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
_HOST_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")

_CREDENTIAL_TRANSPORTS = frozenset({"query", "header", "bearer", "basic", "form", "api"})

# FileKeeper's key is not used by the built-in provider. It stays reserved so
# the app keeps removing it from child processes and no extension can claim it.
RESERVED_CREDENTIAL_ENV_NAMES = frozenset({"FILEKEEPER_API_KEY"})

_ERROR_SPECS: dict[str, tuple[str, str]] = {
    "error": (
        "provider_error",
        "Try again later. If it keeps failing, open the link in your browser.",
    ),
    "auth": (
        "provider_auth",
        "Check the provider credential, or open the link in your browser.",
    ),
    "not_found": (
        "provider_not_found",
        "Check the link, or ask the uploader for a new one.",
    ),
    "rate_limit": ("rate_limited", "Wait a minute, then try again."),
    "unavailable": (
        "provider_unavailable",
        "Try again later, or open the link in your browser.",
    ),
    "bad_reply": (
        "provider_bad_reply",
        "Try again in a moment. The provider API may have changed.",
    ),
    "config": ("provider_config", "Check the provider configuration."),
    "credential_denied": (
        "provider_credential_denied",
        "This provider extension cannot use that credential.",
    ),
    "host_denied": (
        "provider_host_denied",
        "This provider extension cannot send requests to that host.",
    ),
    "contract": (
        "provider_bad_output",
        "The provider integration returned data the app cannot accept.",
    ),
    "internal": (
        "provider_error",
        "Try again later, or open the link in your browser.",
    ),
}


class ProviderRegistrationError(ValueError):
    """A provider extension does not meet the extension contract."""


class ProviderError(ResolverError):
    """A provider error with a stable kind and error code."""

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = None,
        kind: str = "error",
        provider: str | None = None,
    ) -> None:
        if kind not in _ERROR_SPECS:
            raise ValueError(f"Unknown provider error kind: {kind!r}")
        code, default_hint = _ERROR_SPECS[kind]
        self.kind = kind
        self.provider = provider
        super().__init__(message, hint=hint if hint is not None else default_hint, code=code)


@dataclass(frozen=True)
class CredentialSpec:
    """One credential a provider may read through ``ProviderContext.credential``.

    ``transport`` and ``allowed_hosts`` declare the approved use for the
    credential. Runtime checks enforce the provider API host allowlist in
    ``ProviderContext.api_request`` and the credential host checks in ``probe``.
    """

    env_var: str
    required: bool = False
    transport: str = "query"
    allowed_hosts: tuple[str, ...] = ()
    description: str = ""


@dataclass(frozen=True)
class ProviderCapabilities:
    """What the app's integration can do. These are declarations, not guesses."""

    link_detection: bool = True
    metadata: bool = False
    direct_download: bool = False
    browser_fallback: bool = True
    official_api: bool = False
    public_access: bool = False
    batch_metadata: bool = False

    def labels(self) -> tuple[str, ...]:
        """Return short labels for the supported-hosts directory."""
        labels: list[str] = []
        if self.metadata:
            labels.append("Metadata")
        if self.direct_download:
            labels.append("Direct download")
        if self.browser_fallback:
            labels.append("Browser fallback")
        if self.official_api:
            labels.append("Official API")
        if self.public_access:
            labels.append("Public links")
        if self.batch_metadata:
            labels.append("Batch metadata")
        return tuple(labels) or ("Link detection",)


@dataclass(frozen=True)
class HostMatcher:
    """Host membership rules kept separate from link parsing and resolution."""

    exact: tuple[str, ...] = ()
    suffixes: tuple[str, ...] = ()

    def matches_host(self, host: object) -> bool:
        if not isinstance(host, str):
            return False
        value = host.strip().lower().rstrip(".")
        if not value:
            return False
        for item in self.exact:
            if value == item.lower().rstrip("."):
                return True
        for item in self.suffixes:
            base = item.lower().strip().lstrip(".").rstrip(".")
            if base and (value == base or value.endswith("." + base)):
                return True
        return False

    def matches_url(self, url: object) -> bool:
        return self.matches_host(host_from_url(url))

    def all_hosts(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys([*self.exact, *self.suffixes]))


@dataclass(frozen=True)
class LinkInfo:
    """The local result of parsing a matched URL. It contains no network data."""

    kind: str = "unknown"
    identifier: str | None = None
    filename: str | None = None
    details: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "details", MappingProxyType(dict(self.details or {})))


@dataclass(frozen=True)
class DetectedLink:
    """A provider's local detection result, created before any network request."""

    provider_id: str
    url: str
    host: str
    kind: str = "unknown"
    identifier: str | None = None
    filename: str | None = None
    details: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "details", MappingProxyType(dict(self.details or {})))

    def detail(self, key: str, default: str | None = None) -> str | None:
        return self.details.get(key, default)


@dataclass(frozen=True)
class FileMetadata:
    """Standard metadata returned by the optional metadata hook."""

    filename: str | None = None
    size_bytes: int | None = None
    content_type: str | None = None
    source: str | None = None


def host_from_url(url: object) -> str:
    """Return a lowercase hostname from an http(s) URL, or an empty string."""
    if not isinstance(url, str):
        return ""
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _safe_http_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        return None
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return None
    if (
        parts.scheme.lower() not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        return None
    return text


def _valid_hostname(value: object) -> bool:
    if not isinstance(value, str) or not value or len(value) > 253:
        return False
    host = value.strip().lower().rstrip(".")
    if not host or host.startswith(".") or ".." in host:
        return False
    labels = host.split(".")
    if all(label.isdigit() for label in labels) and 1 <= len(labels) <= 4:
        return all(0 <= int(label) <= 255 for label in labels)
    return all(_HOST_LABEL_RE.fullmatch(label) for label in labels)


def _safe_filename(value: object) -> bool:
    if not isinstance(value, str):
        return False
    if not value or len(value) > 240:
        return False
    if value in (".", "..") or "/" in value or "\\" in value:
        return False
    return all(ord(ch) >= 32 and ord(ch) != 127 for ch in value)


def _contract_error(provider_name: str, message: str) -> ProviderError:
    return ProviderError(message, kind="contract", provider=provider_name)


def redact_secrets_text(text: str | None, secrets: tuple[str, ...] | list[str]) -> str | None:
    """Replace known credential values in a user-facing string."""
    if not text:
        return text
    cleaned = text
    for secret in sorted(
        {item for item in secrets if isinstance(item, str) and item},
        key=len,
        reverse=True,
    ):
        if secret in cleaned:
            cleaned = cleaned.replace(secret, "[redacted]")
    return cleaned


def validate_detected_link(
    link: object,
    provider: object,
    *,
    expected_url: str | None = None,
) -> DetectedLink:
    """Validate a provider's detection result before resolution uses it."""
    provider_name = str(getattr(provider, "name", "Provider"))
    if not isinstance(link, DetectedLink):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid link detection.")
    if link.provider_id != getattr(provider, "id", ""):
        raise _contract_error(provider_name, f"{provider_name} returned a link for another provider.")
    if expected_url is not None and link.url != expected_url:
        raise _contract_error(provider_name, f"{provider_name} changed the input URL during detection.")
    if _safe_http_url(link.url) is None:
        raise _contract_error(provider_name, f"{provider_name} returned an invalid detected URL.")
    if link.host != host_from_url(link.url):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid detected host.")
    if not isinstance(link.kind, str) or not _KIND_RE.fullmatch(link.kind):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid link kind.")
    if link.identifier is not None:
        if (
            not isinstance(link.identifier, str)
            or len(link.identifier) > 2048
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in link.identifier)
        ):
            raise _contract_error(provider_name, f"{provider_name} returned an invalid link identifier.")
    if link.filename is not None and not _safe_filename(link.filename):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid detected file name.")
    if len(link.details) > 32:
        raise _contract_error(provider_name, f"{provider_name} returned too many link details.")
    for key, value in link.details.items():
        if (
            not isinstance(key, str)
            or not isinstance(value, str)
            or not key
            or len(key) > 64
            or len(value) > 2048
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in key + value)
        ):
            raise _contract_error(provider_name, f"{provider_name} returned invalid link details.")
    return link


def validate_file_metadata(
    metadata: object,
    *,
    provider: object | None = None,
) -> FileMetadata:
    """Validate metadata before the app shows or applies it."""
    provider_name = str(getattr(provider, "name", "Provider")) if provider is not None else "Provider"
    if not isinstance(metadata, FileMetadata):
        raise _contract_error(provider_name, f"{provider_name} returned invalid file metadata.")
    if metadata.filename is not None and not _safe_filename(metadata.filename):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid metadata file name.")
    if metadata.size_bytes is not None:
        if (
            isinstance(metadata.size_bytes, bool)
            or not isinstance(metadata.size_bytes, int)
            or not 0 <= metadata.size_bytes < 10**15
        ):
            raise _contract_error(provider_name, f"{provider_name} returned an invalid metadata size.")
    if metadata.content_type is not None:
        if (
            not isinstance(metadata.content_type, str)
            or not metadata.content_type
            or len(metadata.content_type) > 160
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in metadata.content_type)
        ):
            raise _contract_error(provider_name, f"{provider_name} returned an invalid metadata type.")
    if metadata.source is not None and (
        not isinstance(metadata.source, str)
        or not metadata.source
        or len(metadata.source) > 300
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in metadata.source)
    ):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid metadata source.")
    return metadata


def validate_folder_listing(
    folder: object,
    *,
    provider: object | None = None,
) -> FolderListing:
    """Validate a folder listing before the app shows it or adds its files."""
    provider_name = str(getattr(provider, "name", "Provider")) if provider is not None else "Provider"
    if not isinstance(folder, FolderListing):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid folder listing.")
    if (
        not isinstance(folder.name, str)
        or not folder.name
        or len(folder.name) > 240
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in folder.name)
    ):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid folder name.")
    if not isinstance(folder.entries, tuple) or len(folder.entries) > 1000:
        raise _contract_error(provider_name, f"{provider_name} returned an invalid folder file list.")
    if (
        isinstance(folder.skipped, bool)
        or not isinstance(folder.skipped, int)
        or not 0 <= folder.skipped < 10**7
    ):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid folder skip count.")
    if not isinstance(folder.truncated, bool):
        raise _contract_error(provider_name, f"{provider_name} returned invalid folder flags.")
    if not isinstance(folder.notes, (tuple, list)) or any(
        not isinstance(note, str) or len(note) > 2000 for note in folder.notes
    ):
        raise _contract_error(provider_name, f"{provider_name} returned invalid folder notes.")
    for entry in folder.entries:
        if not isinstance(entry, FolderEntry):
            raise _contract_error(provider_name, f"{provider_name} returned an invalid folder entry.")
        if not _safe_filename(entry.name):
            raise _contract_error(provider_name, f"{provider_name} returned an invalid folder file name.")
        if entry.url and _safe_http_url(entry.url) is None:
            raise _contract_error(provider_name, f"{provider_name} returned an invalid folder file link.")
        if entry.size_bytes is not None:
            if (
                isinstance(entry.size_bytes, bool)
                or not isinstance(entry.size_bytes, int)
                or not 0 <= entry.size_bytes < 10**15
            ):
                raise _contract_error(provider_name, f"{provider_name} returned an invalid folder file size.")
        if entry.content_type is not None and (
            not isinstance(entry.content_type, str)
            or not entry.content_type
            or len(entry.content_type) > 160
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in entry.content_type)
        ):
            raise _contract_error(provider_name, f"{provider_name} returned an invalid folder file type.")
        if (
            not isinstance(entry.path, str)
            or len(entry.path) > 400
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in entry.path)
        ):
            raise _contract_error(provider_name, f"{provider_name} returned an invalid folder path.")
        if not isinstance(entry.direct, bool):
            raise _contract_error(provider_name, f"{provider_name} returned invalid folder entry flags.")
    return folder


def validate_provider_result(
    result: object,
    provider: object,
    *,
    secrets: tuple[str, ...] | list[str] = (),
    input_host: str = "",
    expected_input_url: str | None = None,
) -> ResolveResult:
    """Validate a provider's result so bad extension output cannot reach the UI."""
    provider_name = str(getattr(provider, "name", "Provider"))
    if not isinstance(result, ResolveResult):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid result.")
    if result.provider_name != provider_name:
        raise _contract_error(provider_name, f"{provider_name} returned a result for another provider.")
    if not isinstance(result.state, ResolveState) or not isinstance(result.kind, ContentKind):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid result state.")
    if (
        isinstance(result.status, bool)
        or not isinstance(result.status, int)
        or not 0 <= result.status <= 999
    ):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid HTTP status.")
    if input_host and result.host != input_host:
        raise _contract_error(provider_name, f"{provider_name} returned a result for another host.")
    if not isinstance(result.host, str):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid result host.")
    if _safe_http_url(result.input_url) is None:
        raise _contract_error(provider_name, f"{provider_name} returned an invalid input URL.")
    if expected_input_url is not None and result.input_url != expected_input_url:
        raise _contract_error(provider_name, f"{provider_name} changed the input URL in its result.")
    if _safe_http_url(result.final_url) is None:
        raise _contract_error(provider_name, f"{provider_name} returned an invalid final URL.")
    if result.filename is not None and not _safe_filename(result.filename):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid file name.")
    if result.size_bytes is not None:
        if (
            isinstance(result.size_bytes, bool)
            or not isinstance(result.size_bytes, int)
            or not 0 <= result.size_bytes < 10**15
        ):
            raise _contract_error(provider_name, f"{provider_name} returned an invalid file size.")
    for field_name, limit in (
        ("reason", 500),
        ("message", 2000),
        ("hint", 2000),
        ("size_display", 120),
        ("content_type", 160),
    ):
        value = getattr(result, field_name)
        if value is not None and (
            not isinstance(value, str)
            or len(value) > limit
            or any(ord(ch) < 32 and ch not in "\n\t" for ch in value)
        ):
            raise _contract_error(provider_name, f"{provider_name} returned invalid result text.")
    if result.session_label is not None and (
        not isinstance(result.session_label, str) or len(result.session_label) > 120
    ):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid session label.")
    if not isinstance(result.vikingfile_page, bool) or not isinstance(result.used_cookies, bool):
        raise _contract_error(provider_name, f"{provider_name} returned invalid result flags.")
    if result.signed_expiry is not None and not isinstance(result.signed_expiry, datetime):
        raise _contract_error(provider_name, f"{provider_name} returned an invalid expiry time.")
    if not isinstance(result.notes, (list, tuple)) or any(
        not isinstance(note, str) or len(note) > 2000 for note in result.notes
    ):
        raise _contract_error(provider_name, f"{provider_name} returned invalid result notes.")
    if result.folder is not None:
        validate_folder_listing(result.folder, provider=provider)
    if not isinstance(result.redirects, (list, tuple)):
        raise _contract_error(provider_name, f"{provider_name} returned invalid redirect data.")
    redirect_text: list[str] = []
    for hop in result.redirects:
        if not isinstance(hop, RedirectHop):
            raise _contract_error(provider_name, f"{provider_name} returned invalid redirect data.")
        if (
            isinstance(hop.status, bool)
            or not isinstance(hop.status, int)
            or not 100 <= hop.status <= 599
        ):
            raise _contract_error(provider_name, f"{provider_name} returned an invalid redirect status.")
        if _safe_http_url(hop.from_url) is None or _safe_http_url(hop.to_url) is None:
            raise _contract_error(provider_name, f"{provider_name} returned an invalid redirect URL.")
        redirect_text.extend((hop.from_url, hop.to_url))

    checkable_values = [
        result.input_url,
        result.final_url,
        result.filename or "",
        result.reason,
        result.message,
        result.hint or "",
        result.size_display or "",
        result.content_type or "",
        result.provider_name,
        result.host,
        result.session_label or "",
        *result.notes,
        *redirect_text,
    ]
    if result.folder is not None:
        checkable_values.append(result.folder.name)
        checkable_values.extend(result.folder.notes)
        for entry in result.folder.entries:
            checkable_values.extend(
                (entry.name, entry.url, entry.path, entry.content_type or "")
            )
    for secret in secrets:
        if isinstance(secret, str) and secret and any(secret in value for value in checkable_values):
            raise ProviderError(
                f"{provider_name} returned a result that contained a credential and was blocked.",
                kind="contract",
                provider=provider_name,
            )
    return result


def validate_provider_contract(
    provider: object,
    *,
    existing: tuple[object, ...] = (),
) -> None:
    """Validate a provider declaration before it joins the registry."""
    from .base import Provider

    if not isinstance(provider, Provider):
        raise ProviderRegistrationError("Provider extension must inherit from Provider.")
    provider_id = str(getattr(provider, "id", "") or "")
    name = str(getattr(provider, "name", "") or "")
    if not _PROVIDER_ID_RE.fullmatch(provider_id):
        raise ProviderRegistrationError(
            "Provider id must start with a lowercase letter and use 2-32 lowercase letters, digits or underscores."
        )
    if not name.strip() or len(name) > 80 or any(ord(ch) < 32 for ch in name):
        raise ProviderRegistrationError(f"{provider_id}: Provider name must be 1-80 visible characters.")
    version = getattr(provider, "version", "1.0")
    if not isinstance(version, str) or not _VERSION_RE.fullmatch(version):
        raise ProviderRegistrationError(f"{provider_id}: Provider version is not valid.")
    api_version = getattr(provider, "api_version", None)
    if isinstance(api_version, bool) or api_version != EXTENSION_API_VERSION:
        raise ProviderRegistrationError(
            f"{provider_id}: Extension API version must be {EXTENSION_API_VERSION}."
        )
    if not isinstance(getattr(provider, "capabilities", None), ProviderCapabilities):
        raise ProviderRegistrationError(f"{provider_id}: capabilities must be ProviderCapabilities.")
    if not callable(getattr(provider, "resolve", None)):
        raise ProviderRegistrationError(f"{provider_id}: resolve() must be callable.")
    if not callable(getattr(provider, "parse_link", None)):
        raise ProviderRegistrationError(f"{provider_id}: parse_link() must be callable.")

    for other in existing:
        if getattr(other, "id", None) == provider_id:
            raise ProviderRegistrationError(f"Provider id is already registered: {provider_id}")
        if getattr(other, "name", None) == name:
            raise ProviderRegistrationError(f"Provider name is already registered: {name}")

    hosts = getattr(provider, "hosts", ())
    if not isinstance(hosts, tuple) or not hosts:
        raise ProviderRegistrationError(f"{provider_id}: hosts must be a non-empty tuple.")
    for host in hosts:
        if not _valid_hostname(host):
            raise ProviderRegistrationError(f"{provider_id}: invalid host in hosts: {host!r}")

    matcher = provider.effective_host_matcher()
    if not isinstance(matcher, HostMatcher) or not matcher.all_hosts():
        raise ProviderRegistrationError(f"{provider_id}: a host matcher or hosts list is required.")
    for host in hosts:
        if not matcher.matches_host(host):
            raise ProviderRegistrationError(
                f"{provider_id}: host matcher does not cover declared host {host}."
            )
    for host in matcher.all_hosts():
        if not _valid_hostname(host):
            raise ProviderRegistrationError(f"{provider_id}: invalid host matcher value: {host!r}")
        if not provider.matches(f"https://{host}/"):
            raise ProviderRegistrationError(f"{provider_id}: host matcher does not match {host}.")

    allowed_api_hosts = provider.allowed_api_hosts()
    if not isinstance(allowed_api_hosts, tuple):
        raise ProviderRegistrationError(f"{provider_id}: allowed_api_hosts() must return a tuple.")
    for host in allowed_api_hosts:
        if not _valid_hostname(host):
            raise ProviderRegistrationError(f"{provider_id}: invalid API host: {host!r}")

    specs = provider.credentials()
    if not isinstance(specs, tuple):
        raise ProviderRegistrationError(f"{provider_id}: credentials() must return a tuple.")
    seen_envs: set[str] = set()
    other_envs: set[str] = {
        env
        for other in existing
        for env in getattr(other, "credential_env_names", lambda: ())()
    }
    prefix = provider_id.upper() + "_"
    for spec in specs:
        if not isinstance(spec, CredentialSpec):
            raise ProviderRegistrationError(f"{provider_id}: credentials() returned a non-CredentialSpec value.")
        if not isinstance(spec.env_var, str) or not _ENV_NAME_RE.fullmatch(spec.env_var):
            raise ProviderRegistrationError(f"{provider_id}: invalid credential environment variable: {spec.env_var!r}")
        if not spec.env_var.startswith(prefix):
            raise ProviderRegistrationError(
                f"{provider_id}: credential {spec.env_var} must start with {prefix} so it stays scoped to this provider."
            )
        if spec.env_var in RESERVED_CREDENTIAL_ENV_NAMES:
            raise ProviderRegistrationError(f"{provider_id}: credential {spec.env_var} is reserved.")
        if spec.env_var in seen_envs:
            raise ProviderRegistrationError(f"{provider_id}: duplicate credential {spec.env_var}.")
        if spec.env_var in other_envs:
            raise ProviderRegistrationError(
                f"{provider_id}: credential {spec.env_var} is owned by another provider."
            )
        seen_envs.add(spec.env_var)
        if not isinstance(spec.required, bool):
            raise ProviderRegistrationError(f"{provider_id}: credential required flag must be true or false.")
        if spec.transport not in _CREDENTIAL_TRANSPORTS:
            raise ProviderRegistrationError(
                f"{provider_id}: unknown credential transport {spec.transport!r}."
            )
        if not isinstance(spec.allowed_hosts, tuple) or not spec.allowed_hosts:
            raise ProviderRegistrationError(
                f"{provider_id}: credential {spec.env_var} must declare allowed_hosts."
            )
        for host in spec.allowed_hosts:
            if not _valid_hostname(host):
                raise ProviderRegistrationError(f"{provider_id}: invalid credential host {host!r}.")
            if not (
                host in allowed_api_hosts
                or matcher.matches_host(host)
                or any(host.endswith("." + item) for item in hosts + allowed_api_hosts)
            ):
                raise ProviderRegistrationError(
                    f"{provider_id}: credential host {host} is not an API host or provider host."
                )
        if not isinstance(spec.description, str) or len(spec.description) > 300:
            raise ProviderRegistrationError(f"{provider_id}: credential description is not valid.")

    if tuple(spec.env_var for spec in specs) != provider.credential_env_names():
        raise ProviderRegistrationError(
            f"{provider_id}: credential_env_names() must match credentials()."
        )

    # Validate local detection on each declared host without any network calls.
    for host in matcher.all_hosts():
        sample = f"https://{host}/"
        try:
            detection = provider.detect(sample)
        except Exception as exc:
            raise ProviderRegistrationError(
                f"{provider_id}: link detection failed for {sample}: {type(exc).__name__}."
            ) from exc
        if detection is None:
            raise ProviderRegistrationError(f"{provider_id}: detect() returned None for its own host {host}.")
        if not isinstance(detection, DetectedLink):
            raise ProviderRegistrationError(f"{provider_id}: detect() did not return DetectedLink.")
        if detection.provider_id != provider_id or detection.url != sample:
            raise ProviderRegistrationError(f"{provider_id}: detect() returned a mismatched link.")
        if not is_detected_link_valid(detection, provider):
            raise ProviderRegistrationError(f"{provider_id}: detect() returned invalid detection data.")


def is_detected_link_valid(link: DetectedLink, provider: object) -> bool:
    """Return False when a detection is structurally invalid."""
    try:
        validate_detected_link(link, provider)
    except ProviderError:
        return False
    return True


def provider_error(
    kind: str,
    message: str,
    *,
    hint: str | None = None,
    provider: str | None = None,
) -> ProviderError:
    """Create a standardized provider error for extensions."""
    return ProviderError(message, hint=hint, kind=kind, provider=provider)
