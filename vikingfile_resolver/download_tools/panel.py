"""Download Tools page: duplicate checks, speed limits, collections and host health."""

from __future__ import annotations

import logging
import time

import customtkinter as ctk

from .bandwidth_section import BandwidthMixin
from .base import _DownloadToolsBase
from .collections_section import CollectionsMixin
from .duplicates_section import DuplicatesMixin
from .health_section import HealthMixin

log = logging.getLogger(__name__)


class DownloadToolsPanel(
    DuplicatesMixin,
    BandwidthMixin,
    CollectionsMixin,
    HealthMixin,
    _DownloadToolsBase,
):
    """Local tools for download management; no network probes run here."""

    # ------------------------------------------------------------------ layout
    def _build_ui(self) -> None:
        self._speed_vars = {}
        self._build_duplicate_card()
        self._build_bandwidth_card()
        self._build_collections_card()
        self._build_health_card()
        self._footer(
            "Duplicate checks, speed limits, collections and host health stay on this computer. "
            "Host health uses only queue resolution attempts; it never probes a provider."
        )
        self._restore_status_labels()
        self._render_duplicate_report()
        self._refresh_speed_summary()

    # ------------------------------------------------------------- lifecycle
    def on_show(self) -> None:
        self._started = True
        self._refresh_speed_summary()
        self._refresh_previous_downloads(force=True)
        self._refresh_collections(force=True, reload=True)
        self._refresh_health(force=True)

    def _after_palette_rebuild(self) -> None:
        self._health_guard.reset()
        self._history_guard.reset()
        self._collections_guard.reset()
        if self._started or getattr(self.app, "_active_tab", None) == "tools":
            self._started = True
            try:
                self.on_show()
            except Exception:
                log.exception("Download Tools page could not refresh after a theme change")

    def poll(self) -> None:
        if getattr(self.app, "_active_tab", None) != "tools":
            return
        now = time.monotonic()
        if now - self._last_poll < 1.5:
            return
        self._last_poll = now
        try:
            self._refresh_previous_downloads()
            self._refresh_health()
        except Exception:
            log.debug("Download Tools polling failed", exc_info=True)


__all__ = ["DownloadToolsPanel"]
