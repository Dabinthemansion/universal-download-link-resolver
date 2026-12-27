"""Shared provider protocol, safe API client and download-probe helpers."""

from __future__ import annotations

import abc
import http.client
import json
import os
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, ClassVar, Mapping

from ..models import ContentKind, FolderListing, ResolveResult, ResolveState, ResolverError
from .contract import (
    EXTENSION_API_VERSION,
    CredentialSpec,
    DetectedLink,
    FileMetadata,
    HostMatcher,
    LinkInfo,
    ProviderCapabilities,
    ProviderError,
    host_from_url,
    validate_file_metadata,
)

if TYPE_CHECKING:
    from ..resolver import ResolveOptions, Resolver

_MAX_API_BYTES = 4 * 1024 * 1024


def validate_endpoint(base: str, *, label: str = "Provider endpoint") -> str:
    """Validate a provider endpoint. Plain HTTP is allowed only on loopback."""
    value = (base or "").strip().rstrip("/")
    try:
        parts = urllib.parse.urlsplit(value)
    except ValueError as exc:
        raise ValueError(f"{label} is not a valid URL.") from exc
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ValueError(f"{label} must be a plain URL with a host and no query.")
    if parts.scheme == "http" and parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"{label} must use HTTPS. HTTP is allowed only for loopback tests.")
    return value


def env_setting(name: str) -> str | None:
    """Return a trimmed environment setting, or None when empty or missing.

    Provider code must use ``ProviderContext.credential(name)`` instead so a
    provider can read only the credentials it declares.
    """
    value = os.environ.get(name)
    if value is None:
        return None
    value = value.strip()
    return value or None


def clean_filename(value: object) -> str | None:
    """Turn a provider-supplied name into one safe display name."""
    if not isinstance(value, str):
        return None
    name = value.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"\s+", " ", name).strip(" .\t")
    name = "".join(ch for ch in name if ord(ch) >= 32 and ord(ch) != 127)
    if not name or name in (".", "..") or len(name) > 240:
        return None
    return name


def parse_size(value: object) -> int | None:
    """Read a byte size from an API reply without trusting odd values."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value < 10**15 else None
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if 0 <= number < 10**15 else None
    return None


def safe_http_url(value: object) -> str | None:
    """Return an http(s) URL from an API reply, or None when unsafe."""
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


@dataclass(frozen=True)
class ApiResponse:
    """One HTTP reply from a provider API."""

    status: int
    url: str
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ResolverError(
                "The provider returned a reply that could not be read.",
                hint="Try again in a moment. The provider API may have changed.",
                code="provider_bad_reply",
            ) from exc


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects on an API call that may carry a token."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def _network_failure(reason: object) -> ResolverError:
    if isinstance(reason, ssl.SSLCertVerificationError):
        return ResolverError(
            "The provider API's HTTPS certificate could not be verified.",
            hint="The connection was stopped for your safety. Check your system date and network, then try again.",
            code="certificate_error",
        )
    if isinstance(reason, ssl.SSLError):
        return ResolverError(
            "A secure connection to the provider API could not be made.",
            hint="Try again in a moment. If it keeps failing, the provider's HTTPS setup may be the problem.",
            code="tls_error",
        )
    if isinstance(reason, socket.gaierror):
        return ResolverError(
            "Could not find the provider's API server. Check your internet connection.",
            hint="Make sure this PC is online, then try again.",
            code="dns_error",
        )
    if isinstance(reason, (socket.timeout, TimeoutError)):
        return ResolverError(
            "The provider API took too long to respond.",
            hint="Check your internet connection, or try again in a moment.",
            code="timeout",
        )
    if isinstance(reason, ConnectionRefusedError):
        return ResolverError(
            "The provider API refused the connection.",
            hint="The service may be down or blocked on this network. Try again later.",
            code="connection_refused",
        )
    if isinstance(reason, ConnectionResetError):
        return ResolverError(
            "The provider API closed the connection.",
            hint="Try again in a moment. A firewall or VPN may be interrupting the connection.",
            code="connection_reset",
        )
    return ResolverError(
        "Could not connect to the provider API.",
        hint="Check your internet connection, then try again.",
        code="network_error",
    )


def _read_api_response(response: Any, *, max_bytes: int) -> ApiResponse:
    status = int(getattr(response, "status", None) or response.getcode() or 0)
    headers = {str(key).lower(): str(value) for key, value in response.headers.items()}
    try:
        body = response.read(max_bytes)
    except http.client.IncompleteRead as exc:
        body = bytes(exc.partial or b"")[:max_bytes]
    except (socket.timeout, TimeoutError) as exc:
        raise ResolverError(
            "The provider API took too long to send its reply.",
            hint="Check your internet connection, then try again.",
            code="timeout",
        ) from exc
    except (http.client.HTTPException, ConnectionError, OSError) as exc:
        raise ResolverError(
            "The provider API closed the connection before sending its reply.",
            hint="Try again in a moment.",
            code="network_error",
        ) from exc
    return ApiResponse(
        status=status,
        url=str(response.geturl() or ""),
        headers=headers,
        body=bytes(body),
    )


def api_request(
    method: str,
    url: str,
    *,
    timeout: float,
    user_agent: str,
    headers: Mapping[str, str] | None = None,
    json_body: Any = None,
    form_body: Mapping[str, str] | None = None,
    max_bytes: int = _MAX_API_BYTES,
) -> ApiResponse:
    """Call a provider API endpoint without following redirects or using cookies."""
    checked = safe_http_url(url)
    if checked is None:
        raise ResolverError(
            "The provider API address is not valid.",
            hint="Try again later. The provider integration may need an update.",
            code="provider_bad_endpoint",
        )
    request_headers = {
        "User-Agent": user_agent,
        "Accept": "application/json, text/plain, */*",
        "Accept-Encoding": "identity",
    }
    if headers:
        request_headers.update({str(key): str(value) for key, value in headers.items()})
    # Defense in depth: this client must never send browser cookies.
    for key in list(request_headers):
        if key.lower() == "cookie":
            del request_headers[key]

    data: bytes | None = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    elif form_body is not None:
        data = urllib.parse.urlencode(dict(form_body)).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")

    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        _NoRedirect(),
    )
    request = urllib.request.Request(
        checked, data=data, headers=request_headers, method=method.upper()
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            return _read_api_response(response, max_bytes=max_bytes)
    except urllib.error.HTTPError as exc:
        try:
            return _read_api_response(exc, max_bytes=max_bytes)
        finally:
            exc.close()
    except ResolverError:
        raise
    except urllib.error.URLError as exc:
        raise _network_failure(exc.reason) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise _network_failure(exc) from exc
    except ssl.SSLError as exc:
        raise _network_failure(exc) from exc
    except (http.client.HTTPException, ConnectionError, OSError) as exc:
        raise _network_failure(exc) from exc


class _RecordingRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, max_redirects: int) -> None:
        super().__init__()
        self.max_redirects = max_redirects
        self.used = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        if self.used >= self.max_redirects:
            raise ResolverError(
                "The short link redirected too many times.",
                hint="The link may be broken. Ask the uploader for a fresh link.",
                code="too_many_redirects",
            )
        self.used += 1
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            for header in ("Authorization", "Cookie", "Proxy-Authorization"):
                new.remove_header(header)
        return new


def follow_redirects(
    url: str, *, timeout: float, user_agent: str, max_redirects: int = 5
) -> str:
    """Return the final URL of a plain redirect chain without sending credentials."""
    checked = safe_http_url(url)
    if checked is None:
        raise ResolverError(
            "That link is not valid.",
            hint="Check the link for typos, then paste it again.",
            code="bad_url",
        )
    handler = _RecordingRedirect(max_redirects)
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()), handler
    )
    request = urllib.request.Request(
        checked,
        headers={
            "User-Agent": user_agent,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
        },
        method="GET",
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            return str(response.geturl() or checked)
    except urllib.error.HTTPError as exc:
        try:
            return str(exc.geturl() or checked)
        finally:
            exc.close()
    except ResolverError:
        raise
    except urllib.error.URLError as exc:
        raise _network_failure(exc.reason) from exc
    except (socket.timeout, TimeoutError, ssl.SSLError) as exc:
        raise _network_failure(exc) from exc
    except (http.client.HTTPException, ConnectionError, OSError) as exc:
        raise _network_failure(exc) from exc


@dataclass
class ProviderContext:
    """Scoped helpers given to a provider for one resolve operation.

    Extensions use only these helpers. They read credentials through
    ``credential()`` and call APIs through ``api_request()``; neither method can
    reach another provider's credential or API host.
    """

    _resolver: "Resolver" = field(repr=False)
    provider: "Provider"
    input_url: str
    input_host: str
    detection: DetectedLink
    _secrets: list[str] = field(default_factory=list, init=False, repr=False)

    def _options(self) -> "ResolveOptions":
        return self._resolver.options

    def _remember_secret(self, value: str | None) -> None:
        if isinstance(value, str):
            text = value.strip()
            if text and text not in self._secrets:
                self._secrets.append(text)

    def _remember_probe_secrets(self, headers: Mapping[str, str] | None) -> None:
        if not headers:
            return
        for key, value in headers.items():
            if not isinstance(value, str) or not value:
                continue
            name = str(key).lower()
            if name == "authorization":
                self._remember_secret(value)
                parts = value.split(None, 1)
                if len(parts) == 2:
                    self._remember_secret(parts[1])
            elif name == "cookie":
                self._remember_secret(value)
                for piece in value.split(";"):
                    _name, sep, cookie_value = piece.partition("=")
                    if sep:
                        self._remember_secret(cookie_value.strip())

    def secret_values(self) -> tuple[str, ...]:
        """Return values loaded through this context, used only to block leaks."""
        return tuple(self._secrets)

    def credential(self, env_var: str) -> str | None:
        """Return one credential declared by this provider, or None when unset."""
        if not isinstance(env_var, str) or not env_var:
            raise ProviderError(
                f"{self.provider.name} asked for an invalid credential.",
                kind="credential_denied",
                provider=self.provider.name,
            )
        declared = {spec.env_var for spec in self.provider.credentials()}
        if env_var not in declared:
            raise ProviderError(
                f"{self.provider.name} is not allowed to use that credential.",
                kind="credential_denied",
                provider=self.provider.name,
            )
        # Defense in depth: never let a provider read a credential owned by
        # another registered provider, even if its declaration was altered.
        from importlib import import_module

        try:
            registry = import_module(__package__ or "vikingfile_resolver.providers")
        except ImportError:
            registry = None
        if registry is not None:
            for other in registry.providers():
                if other.id == self.provider.id:
                    continue
                if env_var in other.credential_env_names():
                    raise ProviderError(
                        f"{self.provider.name} is not allowed to use that credential.",
                        kind="credential_denied",
                        provider=self.provider.name,
                    )
        value = env_setting(env_var)
        if value:
            self._remember_secret(value)
        return value

    def provider_error(
        self, kind: str, message: str, *, hint: str | None = None
    ) -> ProviderError:
        """Create a standardized error for the current provider."""
        return ProviderError(message, hint=hint, kind=kind, provider=self.provider.name)

    def _approved_api_url(self, url: str) -> str:
        checked = safe_http_url(url)
        if checked is None:
            raise ProviderError(
                "The provider API address is not valid.",
                kind="host_denied",
                provider=self.provider.name,
            )
        parts = urllib.parse.urlsplit(checked)
        host = (parts.hostname or "").lower().rstrip(".")
        allowed = self.provider.allowed_api_hosts()
        from ..url_safety import host_in_domains

        if not allowed or not host or not host_in_domains(host, allowed):
            raise ProviderError(
                f"{self.provider.name} is not allowed to call that API host.",
                kind="host_denied",
                provider=self.provider.name,
            )
        if parts.scheme.lower() != "https" and host not in ("127.0.0.1", "localhost", "::1"):
            raise ProviderError(
                f"{self.provider.name} must use HTTPS for API calls.",
                kind="host_denied",
                provider=self.provider.name,
            )
        return checked

    def api_request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,
        form_body: Mapping[str, str] | None = None,
    ) -> ApiResponse:
        options = self._options()
        checked = self._approved_api_url(url)
        return api_request(
            method,
            checked,
            timeout=options.timeout,
            user_agent=options.user_agent,
            headers=headers,
            json_body=json_body,
            form_body=form_body,
        )

    def follow_redirects(self, url: str) -> str:
        options = self._options()
        return follow_redirects(
            url,
            timeout=options.timeout,
            user_agent=options.user_agent,
            max_redirects=min(options.max_redirects, 5),
        )

    def probe(
        self,
        url: str,
        *,
        credential_headers: Mapping[str, str] | None = None,
        credential_hosts: tuple[str, ...] = (),
    ) -> ResolveResult:
        """Check one candidate download URL with no browser cookies.

        Optional credential headers are sent only to the listed provider hosts
        over HTTPS (or loopback HTTP in tests) and are stripped on cross-host redirects.
        """
        from ..resolver import Resolver

        self._remember_probe_secrets(credential_headers)
        safe_options = replace(self._options(), cookie_jar=None, session_label=None)
        probe_resolver = Resolver(safe_options)
        result = probe_resolver._resolve(
            url,
            provider_name=self.provider.name,
            host_override=self.input_host,
            log_start=False,
            credential_headers=credential_headers,
            credential_hosts=credential_hosts,
        )
        result.input_url = self.input_url
        result.host = self.input_host
        result.provider_name = self.provider.name
        result.vikingfile_page = False
        result.used_cookies = False
        result.session_label = None
        return result

    def apply_metadata(
        self,
        result: ResolveResult,
        *,
        filename: str | None = None,
        size_bytes: int | None = None,
        content_type: str | None = None,
    ) -> None:
        """Fill or replace download details with a provider API's metadata."""
        from ..resolver import format_bytes

        if filename:
            result.filename = filename
        if size_bytes is not None:
            result.size_bytes = size_bytes
            result.size_display = format_bytes(size_bytes)
        if content_type and not result.content_type:
            result.content_type = content_type

    def make_result(
        self,
        *,
        state: ResolveState,
        message: str,
        hint: str | None = None,
        kind: ContentKind = ContentKind.OTHER,
        status: int = 0,
        reason: str = "",
        final_url: str | None = None,
        filename: str | None = None,
        size_bytes: int | None = None,
        size_display: str | None = None,
        content_type: str | None = None,
        notes: tuple[str, ...] = (),
        folder: FolderListing | None = None,
    ) -> ResolveResult:
        if size_display is None and size_bytes is not None:
            from ..resolver import format_bytes

            size_display = format_bytes(size_bytes)
        return ResolveResult(
            input_url=self.input_url,
            final_url=final_url or self.input_url,
            status=status,
            reason=reason,
            kind=kind,
            state=state,
            filename=filename,
            size_bytes=size_bytes,
            size_display=size_display,
            content_type=content_type,
            message=message,
            hint=hint,
            provider_name=self.provider.name,
            host=self.input_host,
            notes=list(notes),
            folder=folder,
        )

    def _resolve_legacy(self) -> ResolveResult:
        """Run the original full resolver engine. Only VikingFile needs this."""
        if self.provider.id != "vikingfile":
            raise ProviderError(
                f"{self.provider.name} cannot use the VikingFile browser session resolver.",
                kind="host_denied",
                provider=self.provider.name,
            )
        return self._resolver._resolve(
            self.input_url,
            provider_name=self.provider.name,
            host_override=self.input_host,
            log_start=False,
        )


class Provider(abc.ABC):
    """One file-hosting provider with separate detection, declaration and resolution."""

    api_version: int = EXTENSION_API_VERSION
    id: str = ""
    name: str = ""
    version: str = "1.0"
    docs_url: str | None = None
    hosts: tuple[str, ...] = ()
    host_matcher: ClassVar[HostMatcher] = HostMatcher()
    capabilities: ClassVar[ProviderCapabilities] = ProviderCapabilities()

    def effective_host_matcher(self) -> HostMatcher:
        """Return explicit host rules, or suffix rules built from ``hosts``."""
        matcher = self.host_matcher
        if matcher.exact or matcher.suffixes:
            return matcher
        return HostMatcher(suffixes=tuple(self.hosts))

    def matches(self, url: str) -> bool:
        """Host detection only. Link parsing happens in ``parse_link``/``detect``."""
        return self.effective_host_matcher().matches_url(url)

    def parse_link(self, url: str) -> LinkInfo:
        """Parse a matched URL locally. This must not make network requests."""
        return LinkInfo()

    def detect(self, url: str) -> DetectedLink | None:
        """Return local link details for *url*, or None when the host does not match."""
        if not self.matches(url):
            return None
        info = self.parse_link(url)
        if not isinstance(info, LinkInfo):
            raise ProviderError(
                f"{self.name} returned an invalid link detection.",
                kind="contract",
                provider=self.name,
            )
        return DetectedLink(
            provider_id=self.id,
            url=url,
            host=host_from_url(url),
            kind=info.kind,
            identifier=info.identifier,
            filename=info.filename,
            details=info.details,
        )

    def credentials(self) -> tuple[CredentialSpec, ...]:
        """Declare credentials this provider may read. Empty means none."""
        return ()

    def credential_env_names(self) -> tuple[str, ...]:
        return tuple(spec.env_var for spec in self.credentials())

    def allowed_api_hosts(self) -> tuple[str, ...]:
        """Hosts this provider may call with ``ProviderContext.api_request``."""
        return ()

    def fetch_metadata(
        self, ctx: ProviderContext, link: DetectedLink
    ) -> FileMetadata | None:
        """Optional standard hook: read metadata without resolving a download."""
        return None

    def resolve_direct(
        self,
        ctx: ProviderContext,
        link: DetectedLink,
        metadata: FileMetadata | None = None,
    ) -> ResolveResult | None:
        """Optional standard hook: resolve a direct download when authorized."""
        return None

    def error(self, kind: str, message: str, *, hint: str | None = None) -> ProviderError:
        """Create a standardized error for this provider."""
        return ProviderError(message, hint=hint, kind=kind, provider=self.name)

    @abc.abstractmethod
    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        """Resolve one URL that this provider matched."""


class ExtensionProvider(Provider):
    """Recommended base for new provider extensions.

    Subclasses declare host rules, link parsing, capabilities and credentials.
    They implement ``fetch_metadata`` and/or ``resolve_direct``. The standard
    ``resolve`` method runs detection, metadata, direct resolution and browser
    fallback in order, and the runtime validates all output.
    """

    browser_message: str = "This link needs the provider's browser download flow."
    browser_hint: str = "Select Open in browser to download the file there."
    browser_notes: tuple[str, ...] = ()

    @abc.abstractmethod
    def parse_link(self, url: str) -> LinkInfo:
        """Parse a matched URL locally without network requests."""

    def browser_fallback(
        self,
        ctx: ProviderContext,
        link: DetectedLink,
        metadata: FileMetadata | None,
    ) -> ResolveResult:
        filename = metadata.filename if metadata and metadata.filename else link.filename
        size = metadata.size_bytes if metadata else None
        content_type = metadata.content_type if metadata else None
        notes = list(self.browser_notes)
        if metadata and metadata.source:
            notes.append(metadata.source)
        return ctx.make_result(
            state=ResolveState.NEEDS_ACTION,
            kind=ContentKind.OTHER,
            reason="Browser flow",
            filename=filename,
            size_bytes=size,
            content_type=content_type,
            message=self.browser_message,
            hint=self.browser_hint,
            notes=tuple(notes),
        )

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        link = ctx.detection
        if link.kind != "file":
            return self.browser_fallback(ctx, link, None)
        metadata: FileMetadata | None = None
        if self.capabilities.metadata:
            candidate = self.fetch_metadata(ctx, link)
            if candidate is not None:
                metadata = validate_file_metadata(candidate, provider=self)
        if self.capabilities.direct_download:
            result = self.resolve_direct(ctx, link, metadata)
            if result is not None:
                if not isinstance(result, ResolveResult):
                    raise ProviderError(
                        f"{self.name} returned an invalid direct-download result.",
                        kind="contract",
                        provider=self.name,
                    )
                if metadata is not None:
                    ctx.apply_metadata(
                        result,
                        filename=metadata.filename,
                        size_bytes=metadata.size_bytes,
                        content_type=metadata.content_type,
                    )
                    if metadata.source and metadata.source not in result.notes:
                        result.notes.append(metadata.source)
                return result
        return self.browser_fallback(ctx, link, metadata)
