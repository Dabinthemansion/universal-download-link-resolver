"""URL checks shared by the default-browser and FDM handoffs."""

from __future__ import annotations

from urllib.parse import urlsplit


class UrlSafetyError(ValueError):
    """A URL is not safe to pass to another program. ``reason`` is a short code."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def host_in_domains(host_or_url: str, domains: tuple[str, ...] | list[str]) -> bool:
    """Return True when a hostname or URL host equals or is a subdomain of *domains*."""
    value = (host_or_url or "").strip().lower()
    if not value:
        return False
    if "://" in value:
        try:
            host = (urlsplit(value).hostname or "").lower()
        except ValueError:
            return False
    else:
        host = value.split("/", 1)[0]
    host = host.rstrip(".")
    if not host:
        return False
    for raw in domains:
        domain = (raw or "").strip().lower().lstrip(".").rstrip(".")
        if domain and (host == domain or host.endswith("." + domain)):
            return True
    return False


def validate_http_url(url: str) -> str:
    """Return a trimmed http(s) URL, or raise UrlSafetyError.

    Reasons: empty, invalid, scheme, credentials, control.
    """
    value = (url or "").strip()
    if not value:
        raise UrlSafetyError("empty")
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError as exc:
        raise UrlSafetyError("invalid") from exc
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        raise UrlSafetyError("scheme")
    if parts.username is not None or parts.password is not None:
        raise UrlSafetyError("credentials")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise UrlSafetyError("control")
    return value
