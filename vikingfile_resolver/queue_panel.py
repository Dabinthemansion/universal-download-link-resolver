"""Queue tab: dashboard, controls, scheduling settings, notifications and history.

The panel is a thin Tk view over ``DownloadQueue``. The engine runs in its own
thread; this file only reads immutable snapshots in ``poll()`` from the Tk main
loop and never calls Tk from a worker. Theme changes rebuild the panel from the
same engine, so queue state is never lost. Widget factories live in
``queue_panel_widgets.py``, queue rows and drag reordering in ``queue_rows.py``,
card build and layout methods (cards, add card, settings, notifications and
history) in ``queue_panel_layout.py``, polling, window events, theme switching and
shutdown in ``queue_panel_lifecycle.py``, event handlers (managers, adding,
overview, settings and the unread callback) in ``queue_panel_handlers.py`` and the
pure view data and helpers in ``queue_display.py``.
"""

from __future__ import annotations

import logging
from typing import Callable, Mapping

import customtkinter as ctk

from .queue_display import AUTO_MANAGER_LABEL as AUTO_MANAGER_LABEL  # noqa: F401 - re-exported for queue_panel callers
from .queue_engine import DownloadQueue
from .queue_models import QueueView
from .queue_panel_handlers import QueuePanelHandlersMixin
from .queue_panel_layout import QueuePanelLayoutMixin
from .queue_panel_lifecycle import QueuePanelLifecycleMixin
from .queue_panel_widgets import QueuePanelWidgetsMixin
from .queue_rows import QueuePanelRowsMixin
from .queue_store import QueueStore
from .theme import normalize_accent, palette_for
from .ui_kit import ChangeGuard

log = logging.getLogger(__name__)

# Palette snapshots kept for compatibility with callers that import LIGHT / DARK.
LIGHT = palette_for("light", "ember")
DARK = palette_for("dark", "ember")


class QueuePanel(
    QueuePanelHandlersMixin,
    QueuePanelLifecycleMixin,
    QueuePanelLayoutMixin,
    QueuePanelWidgetsMixin,
    QueuePanelRowsMixin,
    ctk.CTkScrollableFrame,
):
    """Scrollable Queue tab for the main window."""

    _retint_on_theme = True

    def __init__(
        self,
        master: object,
        *,
        get_result: Callable[[], object | None],
        on_unread_change: Callable[[int], None] | None = None,
        on_theme_change: Callable[[bool], None] | None = None,
        store: QueueStore | None = None,
        engine: DownloadQueue | None = None,
        accent: str = "ember",
        theme: str | None = None,
        palette: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(
            master,
            fg_color=LIGHT["bg"],
            corner_radius=0,
            scrollbar_button_color=LIGHT["scroll"],
            scrollbar_button_hover_color=LIGHT["scroll_hover"],
        )
        self._accent = normalize_accent(accent)
        self._last_view: QueueView | None = None
        self._get_result = get_result
        self._on_unread_change = on_unread_change
        self._on_theme_change = on_theme_change
        self._closed = False
        self._visible = False
        self._loading_settings = False
        self._last_poll = 0.0
        self._seen_notifications: set[str] = set()
        self._unread = 0
        self._latest_notification_id: str | None = None
        self._notif_signature: tuple[object, ...] | None = None
        self._history_signature: tuple[object, ...] | None = None
        self._row_signature: tuple[object, ...] | None = None
        self._overall_guard = ChangeGuard()
        self._overall_bar_guard = ChangeGuard()
        self._button_guard = ChangeGuard()
        self._status_strip_guard = ChangeGuard()
        self._row_widgets: dict[str, dict[str, object]] = {}
        self._row_order: list[tuple[str, object]] = []
        self._search_text = ""
        self._filter_value = "All"
        self._add_text = ""
        self._drag_item_id: str | None = None
        self._drag_target: tuple[str, bool] | None = None
        self._drag_highlight_id: str | None = None
        self._has_resolved = False
        self._wrap_labels: list[ctk.CTkLabel] = []
        self._width = 1000

        if engine is not None:
            self.engine = engine
            self._owns_engine = False
        else:
            self.engine = DownloadQueue(
                store or QueueStore(),
                manual_paths=self._benchmark_manual_paths(),
                autostart=True,
            )
            self._owns_engine = True
        settings = self.engine.settings
        self._theme = settings.theme if settings.theme in {"light", "dark"} else "light"
        # Build directly in the window's current theme instead of building in
        # the stored queue theme and rebuilding at once for the app theme.
        if theme in {"light", "dark"}:
            self._theme = theme
        self.c = (
            dict(palette) if palette is not None else palette_for(self._theme, self._accent)
        )
        self.configure(
            fg_color=self.c["bg"],
            scrollbar_button_color=self.c["scroll"],
            scrollbar_button_hover_color=self.c["scroll_hover"],
        )
        self._manager_infos: dict[str, object] = {}
        self._manager_available: dict[str, bool] = {}
        self._build_ui()
        self._refresh_managers_ui()
        initial = self.engine.snapshot()
        self._seen_notifications = {n.id for n in initial.notifications}
        self._latest_notification_id = initial.notifications[0].id if initial.notifications else None
        self.on_resolved(self._get_result())
        self.poll(force=True)

    # ------------------------------------------------------------- helpers
    def _benchmark_manual_paths(self) -> dict[str, str]:
        try:
            from .benchmark_store import BenchmarkStore

            settings = BenchmarkStore().load_settings()
            paths = settings.get("manager_paths")
            if isinstance(paths, dict):
                return {
                    str(key): str(value)
                    for key, value in paths.items()
                    if isinstance(value, str) and value.strip()
                }
        except Exception:
            log.debug("Benchmark manual paths could not be read for the queue.", exc_info=True)
        return {}

    def _sync_manual_paths(self) -> None:
        # The engine clears its shared manager detection cache when the
        # program paths change.
        try:
            self.engine.set_manual_paths(self._benchmark_manual_paths())
        except Exception:
            pass


__all__ = ["QueuePanel", "LIGHT", "DARK"]
