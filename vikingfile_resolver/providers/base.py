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
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Mapping

from ..models import ContentKind, ResolveResult, ResolveState, ResolverError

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
    """Return a trimmed environment setting, or None when empty or missing."""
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
    """What a provider needs: the input URL, resolver options and safe helpers."""

    resolver: "Resolver"
    provider: "Provider"
    input_url: str
    input_host: str

    @property
    def options(self) -> "ResolveOptions":
        return self.resolver.options

    def api_request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json_body: Any = None,
        form_body: Mapping[str, str] | None = None,
    ) -> ApiResponse:
        return api_request(
            method,
            url,
            timeout=self.options.timeout,
            user_agent=self.options.user_agent,
            headers=headers,
            json_body=json_body,
            form_body=form_body,
        )

    def follow_redirects(self, url: str) -> str:
        return follow_redirects(
            url,
            timeout=self.options.timeout,
            user_agent=self.options.user_agent,
            max_redirects=min(self.options.max_redirects, 5),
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

        safe_options = replace(self.options, cookie_jar=None, session_label=None)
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
        )


class Provider(abc.ABC):
    """One file-hosting provider with its own URL detection and resolution."""

    id: str = ""
    name: str = ""
    hosts: tuple[str, ...] = ()

    def matches(self, url: str) -> bool:
        try:
            host = (urllib.parse.urlsplit(url).hostname or "").lower().rstrip(".")
        except ValueError:
            return False
        return any(host == item or host.endswith("." + item) for item in self.hosts)

    @abc.abstractmethod
    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        """Resolve one URL that this provider matched."""
