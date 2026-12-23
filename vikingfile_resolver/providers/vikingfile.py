"""VikingFile provider.

VikingFile keeps the full original engine: redirect following, page scanning,
captcha-page detection, optional consented browser cookies and Turnstile steps.
"""

from __future__ import annotations

import urllib.parse

from ..models import ResolveResult
from .base import HostMatcher, LinkInfo, Provider, ProviderCapabilities, ProviderContext


class VikingFileProvider(Provider):
    id = "vikingfile"
    name = "VikingFile"
    hosts = ("vikingfile.com", "vik1ngfile.site", "vik1ngf1le.online")
    host_matcher = HostMatcher(suffixes=hosts)
    capabilities = ProviderCapabilities(
        link_detection=True,
        metadata=True,
        direct_download=True,
        browser_fallback=True,
        official_api=False,
        public_access=True,
    )
    browser_sign_in = True

    def parse_link(self, url: str) -> LinkInfo:
        parts = urllib.parse.urlsplit(url)
        segments = [urllib.parse.unquote(item) for item in parts.path.split("/") if item]
        if len(segments) >= 2 and segments[0].lower() == "f":
            return LinkInfo(kind="file", identifier=segments[1])
        return LinkInfo()

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        return ctx._resolve_legacy()
