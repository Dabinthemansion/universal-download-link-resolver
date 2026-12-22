"""VikingFile provider.

VikingFile keeps the full original engine: redirect following, page scanning,
captcha-page detection, optional consented browser cookies and Turnstile steps.
"""

from __future__ import annotations

from ..models import ResolveResult
from .base import Provider, ProviderContext


class VikingFileProvider(Provider):
    id = "vikingfile"
    name = "VikingFile"
    hosts = ("vikingfile.com", "vik1ngfile.site", "vik1ngf1le.online")

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        return ctx.resolver._resolve(
            ctx.input_url,
            provider_name=self.name,
            host_override=ctx.input_host,
            log_start=False,
        )
