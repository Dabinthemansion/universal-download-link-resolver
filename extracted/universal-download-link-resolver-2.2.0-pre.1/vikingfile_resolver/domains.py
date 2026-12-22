"""VikingFile domains that may receive browser cookies."""

from __future__ import annotations

from urllib.parse import urlsplit

# These are the domains VikingFile uses for its share pages and redirects.
VIKING_DOMAINS: tuple[str, ...] = (
    "vikingfile.com",
    "vik1ngfile.site",
    "vik1ngf1le.online",
)


def is_vikingfile_host(host: str | None) -> bool:
    """Return True when *host* is a VikingFile domain or one of its subdomains."""
    if not host:
        return False
    normalized = host.strip().lower().rstrip(".")
    return any(
        normalized == domain or normalized.endswith("." + domain)
        for domain in VIKING_DOMAINS
    )


def is_vikingfile_url(url: str | None) -> bool:
    """Return True when *url* uses a VikingFile domain."""
    if not url:
        return False
    try:
        return is_vikingfile_host(urlsplit(url).hostname)
    except ValueError:
        return False
