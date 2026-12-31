"""Queue panel theme and lifecycle mixin: polling, status strip, window events, theme and shutdown.

``QueuePanelLifecycleMixin`` polls immutable queue snapshots from the Tk main
loop, draws the status strip, handles show, hide and resize events, switches
palettes (now, later or with a rebuild) and shuts the engine down. The host
``queue_panel.QueuePanel`` owns the engine, the widgets built by
``queue_panel_layout.py`` and the row helpers from ``queue_rows.py``.
"""

from __future__ import annotations

import logging
import time
from typing import Mapping

from .queue_display import overall_title, overview_badge, status_strip_parts
from .queue_models import (
    QueueError,
    format_eta,
    format_speed,
    overall_progress_display,
)
from .theme import build_retint_map, normalize_accent, palette_for, retint_tree
from .ui_kit import collect_tk_garbage

log = logging.getLogger("vikingfile_resolver.queue_panel")


class QueuePanelLifecycleMixin:
    """Poll the queue engine, draw the status strip and manage theme and window lifecycle.

    Host interface: state fields (``engine``, ``c``, ``_theme``, ``_accent``,
    ``_theme_dirty``, ``_closed``, ``_visible``, ``_width``, ``_last_poll``,
    ``_last_view``, ``_unread``, ``_seen_notifications``,
    ``_latest_notification_id``, ``_notif_signature``, ``_history_signature``,
    ``_row_signature``, ``_overall_guard``, ``_overall_bar_guard``,
    ``_button_guard``, ``_status_strip_guard``, ``_row_widgets``, ``_row_order``,
    ``_wrap_labels``, ``_drag_item_id``, ``_drag_target``, ``_drag_highlight_id``,
    ``_search_text``, ``_filter_value``, ``_add_text``, ``_loading_settings``,
    ``_get_result`` and ``_on_theme_change``) come from ``queue_panel.QueuePanel``;
    helpers come from ``queue_panel_layout.py`` (``_build_ui()``,
    ``_update_notification_banner()``, ``_rebuild_notification_list()``,
    ``_rebuild_history()``), ``queue_panel_handlers.py``
    (``_refresh_managers_ui()``, ``_sync_manual_paths()``, ``on_resolved()``,
    ``_notify_unread()``) and ``queue_rows.py`` (``_filtered_items()``,
    ``_row_signature_for()``, ``_rebuild_rows()``, ``_update_row_dynamic()``);
    and the Tk widget attributes come from the layout.
    """

    # ------------------------------------------------------------------ poll
    def _draw_status_strip(self) -> None:
        canvas = getattr(self, "status_strip", None)
        if canvas is None:
            return
        try:
            if not canvas.winfo_exists():
                return
            width = int(canvas.winfo_width())
            height = int(canvas.winfo_height())
            if width < 10:
                return
            height = max(4, height)
            c = self.c
            view = self._last_view
            parts: list[tuple[int, str]] = []
            if view is not None:
                parts = [(count, c[role]) for count, role in status_strip_parts(view)]
            # Redraw only when the strip geometry, palette or counts changed.
            signature = (width, height, c["bg"], c["track"], tuple(parts))
            if not self._status_strip_guard.changed(signature):
                return
            canvas.delete("all")
            canvas.configure(bg=c["bg"])
            if view is None:
                canvas.create_rectangle(0, 1, width, height - 1, fill=c["track"], outline="")
                return
            total = sum(count for count, _color in parts)
            if not total:
                canvas.create_rectangle(0, 1, width, height - 1, fill=c["track"], outline="")
                return
            gap = 2
            usable = max(1, width - gap * (len(parts) - 1))
            x = 0.0
            for index, (count, color) in enumerate(parts):
                seg = usable * count / total
                canvas.create_rectangle(x, 1, x + max(2.0, seg), height - 1, fill=color, outline="")
                x += seg + gap
                if index == len(parts) - 1:
                    break
        except Exception:
            log.debug("Queue status strip could not be drawn", exc_info=True)

    def poll(self, force: bool = False) -> None:
        if self._closed or not self.winfo_exists():
            return
        now = time.monotonic()
        if not force and now - self._last_poll < 0.18:
            return
        self._last_poll = now
        try:
            view = self.engine.snapshot()
        except Exception:
            log.exception("Queue snapshot failed")
            return
        if self._closed or not self.winfo_exists():
            return
        self._last_view = view

        # Notifications, unread badge and latest id stay current in every state.
        notifications = view.notifications
        if notifications:
            latest_id = notifications[0].id
            if latest_id != self._latest_notification_id:
                self._latest_notification_id = latest_id
        visible = bool(getattr(self, "_visible", True))
        if visible:
            for notification in notifications:
                self._seen_notifications.add(notification.id)
            unread = 0
        else:
            unread = sum(1 for notification in notifications if notification.id not in self._seen_notifications)
        if unread != self._unread:
            self._unread = unread
            self._notify_unread()
        if not visible and not force:
            # A hidden tab keeps its widgets as they are; on_show() refreshes
            # them with poll(force=True). This avoids configuring, redrawing and
            # rebuilding hidden widgets while the user looks at another page.
            return

        c = self.c
        total = len(view.items)
        active = view.active_count + view.resolving_count
        if hasattr(self, "overall_title") and self.overall_title.winfo_exists():
            overall_fraction, overall_text = overall_progress_display(
                view.overall_progress, total=total, completed=view.completed_count
            )
            bar_color = (
                c["success_fg"]
                if total and view.completed_count == total
                else c["error_fg"]
                if total and view.failed_count and not active and not view.waiting_count and not view.paused_count and view.completed_count == 0
                else c["accent"]
            )
            segments = [
                f"{active} active",
                f"{view.waiting_count} waiting",
                f"{view.paused_count} paused",
                f"{view.completed_count} completed",
                f"{view.failed_count} failed",
            ]
            if view.cancelled_count:
                segments.append(f"{view.cancelled_count} cancelled")
            badge_text = overview_badge(view)
            badge_fg = c["success_fg"] if badge_text == "COMPLETE" else c["info_fg"] if badge_text in {"ACTIVE", "QUEUED"} else c["paused_fg"] if badge_text == "PAUSED" else c["muted"]
            can_pause = bool(view.active_count or view.waiting_count or view.resolving_count)
            overall_state = (
                overall_title(view),
                " · ".join(segments),
                f"Overall progress {overall_text} · Speed {format_speed(view.overall_speed_mib_s)} · ETA {format_eta(view.overall_eta_seconds)}",
                badge_text,
                badge_fg,
            )
            if self._overall_guard.changed(overall_state, force=force):
                self.overall_title.configure(text=overall_state[0])
                self.overall_counts.configure(text=overall_state[1])
                self.overall_stats.configure(text=overall_state[2])
                self.overview_badge.configure(text=badge_text, fg_color="transparent", text_color=badge_fg)
            bar_state = (overall_fraction, bar_color)
            if self._overall_bar_guard.changed(bar_state, force=force):
                self.overall_bar.set(overall_fraction)
                self.overall_bar.configure(progress_color=bar_color)
            self._draw_status_strip()
        else:
            can_pause = bool(view.active_count or view.waiting_count or view.resolving_count)

        if hasattr(self, "pause_all_button") and self.pause_all_button.winfo_exists():
            button_state = (can_pause, bool(view.paused_count), bool(view.completed_count))
            if self._button_guard.changed(button_state, force=force):
                self.pause_all_button.configure(state="normal" if can_pause else "disabled")
                self.resume_all_button.configure(state="normal" if view.paused_count else "disabled")
                self.clear_completed_button.configure(state="normal" if view.completed_count else "disabled")

        self._update_notification_banner(view)
        notif_signature = tuple(n.id for n in notifications[:8])
        if self._notif_signature is None or notif_signature != self._notif_signature:
            self._notif_signature = notif_signature
            self._rebuild_notification_list(view)
        history_signature = tuple((e.id, e.status) for e in view.history[:12])
        if self._history_signature is None or history_signature != self._history_signature:
            self._rebuild_history(view)

        # Rows: rebuild only when order/filter/layout fields change; update progress and text in place.
        filtered = self._filtered_items(view.items)
        row_signature = tuple(self._row_signature_for(item) for item in filtered)
        if self._row_signature is None or (self._drag_item_id is None and row_signature != self._row_signature):
            self._rebuild_rows(view)
        else:
            for item in filtered:
                self._update_row_dynamic(item)

    # ----------------------------------------------------------- window events
    @property
    def is_dark(self) -> bool:
        return self._theme == "dark"

    def on_show(self) -> None:
        if self._closed:
            return
        self._visible = True
        if getattr(self, "_theme_dirty", False):
            self.apply_theme(
                self._theme,
                self._accent,
                palette=dict(self.c),
                rebuild=bool(getattr(self, "_theme_rebuild", True)),
            )
        if self._on_theme_change is not None:
            try:
                self._on_theme_change(self.is_dark)
            except Exception:
                pass
        view_notifications = self.engine.snapshot().notifications
        self._seen_notifications = {n.id for n in view_notifications}
        if self._unread:
            self._unread = 0
            self._notify_unread()
        self._sync_manual_paths()
        self._refresh_managers_ui()
        self.on_resolved(self._get_result())
        self.poll(force=True)

    def on_hide(self) -> None:
        self._visible = False

    def on_resize(self, width: int) -> None:
        if self._closed or not self.winfo_exists():
            return
        self._width = max(700, int(width))
        for label in list(self._wrap_labels):
            try:
                if label.winfo_exists():
                    label.configure(wraplength=max(300, self._width - 130))
            except Exception:
                pass
        for widgets in self._row_widgets.values():
            try:
                if widgets["name"].winfo_exists():
                    widgets["name"].configure(wraplength=max(190, self._width - 540))
                if widgets["file"].winfo_exists():
                    widgets["file"].configure(wraplength=max(190, self._width - 540))
                if widgets["detail"].winfo_exists():
                    widgets["detail"].configure(wraplength=max(190, self._width - 500))
            except Exception:
                pass
        self._draw_status_strip()

    # ----------------------------------------------------------------- theme
    def apply_theme(
        self,
        theme: str,
        accent: str = "ember",
        palette: Mapping[str, str] | None = None,
        *,
        rebuild: bool = True,
    ) -> None:
        """Switch palette without firing the app callback (used by the shell).

        ``palette`` is the full role map of an active design look. When it is
        omitted, the Classic palette for the theme and accent is used. A pure
        theme or accent switch retints the existing widgets; a look change
        rebuilds the page.
        """
        target_theme = "dark" if str(theme).lower() == "dark" else "light"
        target_accent = normalize_accent(accent)
        target_palette = (
            dict(palette) if palette is not None else palette_for(target_theme, target_accent)
        )
        if (
            target_theme == self._theme
            and target_accent == self._accent
            and target_palette == self.c
            and not getattr(self, "_theme_dirty", False)
        ):
            return
        old_palette = getattr(self, "_theme_old_palette", None) or self.c
        self._theme = target_theme
        self._accent = target_accent
        self._theme_dirty = False
        self._theme_rebuild = False
        if not rebuild and getattr(self, "_retint_on_theme", False):
            mapping = (
                build_retint_map(old_palette, target_palette)
                if old_palette != target_palette
                else {}
            )
            retinted = True
            if mapping:
                try:
                    retint_tree(self, mapping)
                except Exception:
                    retinted = False
                    log.debug("Queue retint failed; rebuilding", exc_info=True)
            if retinted:
                self.c = target_palette
                self._theme_old_palette = None
                try:
                    self.configure(
                        scrollbar_button_color=self.c["scroll"],
                        scrollbar_button_hover_color=self.c["scroll_hover"],
                    )
                except Exception:
                    pass
                self._draw_status_strip()
                return
        self.c = target_palette
        self._theme_old_palette = None
        self._rebuild_for_theme()

    def defer_theme(
        self,
        theme: str,
        accent: str = "ember",
        palette: Mapping[str, str] | None = None,
        *,
        rebuild: bool = True,
    ) -> None:
        """Record a palette change for the hidden panel; apply on next show."""
        target_theme = "dark" if str(theme).lower() == "dark" else "light"
        target_accent = normalize_accent(accent)
        target_palette = (
            dict(palette) if palette is not None else palette_for(target_theme, target_accent)
        )
        if (
            target_theme == self._theme
            and target_accent == self._accent
            and target_palette == self.c
        ):
            return
        if getattr(self, "_theme_old_palette", None) is None:
            self._theme_old_palette = dict(self.c)
        self._theme = target_theme
        self._accent = target_accent
        self.c = target_palette
        self._theme_dirty = True
        self._theme_rebuild = bool(getattr(self, "_theme_rebuild", False) or rebuild)

    def _toggle_theme(self) -> None:
        new_theme = "light" if self._theme == "dark" else "dark"
        try:
            saved = self.engine.update_settings({"theme": new_theme})
            self._theme = saved.theme
        except QueueError:
            self._theme = new_theme
        self.c = palette_for(self._theme, self._accent)
        self._theme_dirty = False
        self._rebuild_for_theme()
        if self._on_theme_change is not None:
            try:
                self._on_theme_change(self.is_dark)
            except Exception:
                pass

    # ------------------------------------------------------------- lifecycle
    def _rebuild_for_theme(self) -> None:
        try:
            self._add_text = self.add_box.get("1.0", "end-1c")
        except Exception:
            pass
        try:
            self._search_text = self.search_var.get().strip().lower()
            self._filter_value = self.filter_var.get()
        except Exception:
            pass
        for child in list(self.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
        self.configure(
            fg_color=self.c["bg"],
            scrollbar_button_color=self.c["scroll"],
            scrollbar_button_hover_color=self.c["scroll_hover"],
        )
        self._row_signature = None
        self._notif_signature = None
        self._history_signature = None
        self._overall_guard.reset()
        self._overall_bar_guard.reset()
        self._button_guard.reset()
        self._status_strip_guard.reset()
        self._last_view = None
        self._row_widgets = {}
        self._row_order = []
        self._latest_notification_id = None
        self._drag_item_id = None
        self._drag_target = None
        self._drag_highlight_id = None
        self._loading_settings = True
        self._build_ui()
        self._loading_settings = False
        self._refresh_managers_ui()
        self.on_resolved(self._get_result())
        self.poll(force=True)
        collect_tk_garbage()

    def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.engine.shutdown(timeout=10.0)
        except Exception:
            log.exception("Queue shutdown failed")
