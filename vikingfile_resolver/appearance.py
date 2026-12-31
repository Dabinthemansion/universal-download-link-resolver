"""Look, theme and accent switching for the main window.

``AppearanceMixin`` changes the look, theme and accent, recolours or rebuilds
the shell and retints or rebuilds every page from the new palette. It is
mixed into ``ui.App``; the look definitions themselves live in ``theme.py``.
"""

from __future__ import annotations

import logging

import customtkinter as ctk

from .tk_speedups import skip_appearance_redraw
from .theme import (
    RADIUS_CONTROL,
    build_retint_map,
    card_inset,
    look_accent,
    look_mode,
    look_palette,
    look_style,
    normalize_accent,
    normalize_look,
    normalize_theme,
    palette_for,
    retint_tree,
    save_prefs,
    set_active_look,
)

log = logging.getLogger(__name__)


def _mark_hidden_rebuilds(app, active_tab: str, style_changed: bool) -> None:
    """Record hidden pages whose look rebuild must finish in idle time."""
    hidden_rebuild = getattr(app, "_hidden_rebuild_pending", None)
    if hidden_rebuild is None:
        hidden_rebuild = set()
        app._hidden_rebuild_pending = hidden_rebuild
    hidden_rebuild.discard(active_tab)
    if not style_changed:
        return
    # A look change still rebuilds hidden pages in idle time. A pure theme
    # or accent switch leaves hidden retints until first show.
    for key in getattr(app, "_pages", {}):
        if key != active_tab:
            hidden_rebuild.add(key)


class AppearanceMixin:
    """Switch the look, theme or accent and re-theme the window."""

    # ------------------------------------------------------------------ theme
    def _active_palette(self) -> dict[str, str]:
        if self._look != "classic":
            return look_palette(self._look)
        return palette_for(self._theme, self._accent)

    def _look_palette_arg(self) -> dict[str, str] | None:
        """Palette passed to the queue and benchmark panels, or None for Classic."""
        return look_palette(self._look) if self._look != "classic" else None

    def _appearance_skip_roots(self) -> list[object]:
        """Widgets that get the new mode without a redraw because their new palette follows."""
        roots: list[object] = []
        for page_key, page in getattr(self, "_pages", {}).items():
            # A hidden page updates later: on its first show for a pure
            # switch, or in idle time for a look change. The visible
            # Benchmark page is the one active page that skips the redraw:
            # apply_theme() retints it right after the mode change.
            if page_key == self._active_tab and page_key != "benchmark":
                continue
            if page_key == "overview" and not self._overview_rebuild_pending:
                # A hidden Overview page is retinted unless its style changed.
                continue
            roots.append(page)
        # The shell chrome is rebuilt or recoloured right after the mode
        # change, so it must not redraw for the mode first.
        for attr in ("topbar", "_nav_host", "nav_dock_slot"):
            widget = getattr(self, attr, None)
            if widget is not None:
                roots.append(widget)
        return roots

    def _apply_appearance(
        self,
        old_palette: dict[str, str],
        *,
        sync_queue_store: bool = True,
    ) -> None:
        """Re-theme the shell and every page without touching functional state."""
        old_style = getattr(self, "_style", None)
        new_style = look_style(self._look)
        style_changed = new_style != old_style
        insets_changed = old_style is not None and card_inset(old_style) != card_inset(new_style)
        self._style = new_style
        active_tab = getattr(self, "_active_tab", "")
        _mark_hidden_rebuilds(self, active_tab, style_changed)
        # The Overview page only needs a full rebuild when the card and shell
        # style changed. A plain theme or accent change retints its existing
        # widgets. Remember a pending rebuild while the page is hidden.
        self._overview_rebuild_pending = bool(
            getattr(self, "_overview_rebuild_pending", False) or style_changed
        )
        set_active_look(self._look)
        c = self._active_palette()
        look_pal = self._look_palette_arg()
        mapping = build_retint_map(old_palette, c)
        self.palette = c
        self._shell_dark = self._theme == "dark"
        # CustomTkinter's Windows title-bar update used to withdraw the window
        # and schedule a focus restore for the widget that was focused at that
        # moment. App overrides that update so the title bar changes in place
        # without hiding the window. Move focus to the window first anyway so
        # no pending callback can target a tile or row that this appearance
        # change replaces. Accent changes keep the same appearance mode and
        # skip the mode update.
        if getattr(self, "_ctk_mode", self._theme) != self._theme:
            try:
                if self.focus_get() is not None:
                    self.focus_set()
            except Exception:
                pass
            # Pages below are rebuilt or retinted for the new palette next:
            # the visible page now, hidden pages on first show (a pure
            # switch) or in idle time (a look change), and the visible
            # Benchmark page in benchmark_panel.apply_theme() right after
            # this mode change. Do not redraw their old widgets for the
            # mode change first: the retint or rebuild does the work once. The
            # Benchmark page is retinted with retint_tree(), so it also gets
            # the new stored mode here without a redraw.
            try:
                with skip_appearance_redraw(self._appearance_skip_roots()):
                    ctk.set_appearance_mode(self._theme)
            except Exception:
                pass
            self._ctk_mode = self._theme
        # Recolour the existing shell chrome when the look style did not
        # change: a light/dark or accent switch keeps the same navigation and
        # top bar widgets, so configuring them is cheaper than rebuilding
        # them. A look change can alter the navigation shell (sidebar, rail or
        # top dock), control radii and the top bar, so rebuild it.
        shell_retinted = False
        if style_changed or getattr(self, "topbar", None) is None:
            try:
                self._build_shell()
            except Exception:
                log.exception("Shell rebuild failed")
        else:
            try:
                self._retint_shell(mapping)
                shell_retinted = True
            except Exception:
                log.exception("Shell recolour failed")
                try:
                    self._build_shell()
                except Exception:
                    log.exception("Shell rebuild failed")
        for notice_name in ("clipboard_notice", "update_notice"):
            notice = getattr(self, notice_name, None)
            if notice is None:
                continue
            try:
                retint_tree(notice, mapping)
                notice.configure(fg_color=c["panel_alt"])
            except Exception:
                log.debug("%s retint skipped", notice_name, exc_info=True)
        resolver_content_retinted = False
        if getattr(self, "content", None) is not None:
            if self._active_tab == "resolver":
                # A pure theme or accent switch recolours the resolver in
                # place and keeps its link, result and log. A look change
                # rebuilds it from the new card styles.
                if style_changed:
                    try:
                        self._rebuild_resolver_content()
                    except Exception:
                        log.exception("Resolver rebuild failed")
                else:
                    try:
                        resolver_content_retinted = bool(
                            self._retint_resolver_content(mapping)
                        )
                    except Exception:
                        log.debug("Resolver retint failed; rebuilding", exc_info=True)
                    if not resolver_content_retinted:
                        try:
                            self._rebuild_resolver_content()
                        except Exception:
                            log.exception("Resolver rebuild failed")
                self._resolver_needs_rebuild = False
                self._resolver_palette_rebuild = False
                self._resolver_old_palette = None
            else:
                # Keep the palette on screen so the hidden resolver can retint
                # (or rebuild after a look change) when shown or in idle time.
                if getattr(self, "_resolver_needs_rebuild", False):
                    self._resolver_palette_rebuild = bool(
                        getattr(self, "_resolver_palette_rebuild", False)
                    ) or style_changed
                else:
                    self._resolver_palette_rebuild = style_changed
                    self._resolver_old_palette = dict(old_palette)
                self._resolver_needs_rebuild = True
        try:
            self.configure(fg_color=c["bg"])
        except Exception:
            pass
        host_widgets = [("main_host", "bg"), ("tab_host", "bg")]
        if not shell_retinted:
            # A recoloured shell already has its new host colours; configuring
            # these frames again would pass the background to every child.
            host_widgets.append(("nav_dock_slot", "bg"))
        for widget_name, role in host_widgets:
            widget = getattr(self, widget_name, None)
            if widget is not None:
                try:
                    widget.configure(fg_color=c[role])
                except Exception:
                    pass
        nav_host = getattr(self, "_nav_host", None)
        if nav_host is not None and not shell_retinted:
            try:
                nav_host.configure(
                    fg_color=c["sidebar"] if self._style["shell"] == "sidebar" else c["bg"]
                )
            except Exception:
                pass
        # The rebuilt or retinted resolver sets its own scroll frame colours;
        # a hidden resolver does the same when its pending update is applied.
        try:
            self._draw_ext_tile(self._result)
        except Exception:
            pass
        active_page = self._pages.get(self._active_tab)
        queue_panel = getattr(self, "queue_panel", None)
        if queue_panel is not None:
            try:
                if hasattr(queue_panel, "_retint_on_theme"):
                    supports_retint = bool(getattr(queue_panel, "_retint_on_theme", False))
                    queue_rebuild = style_changed or not supports_retint
                else:
                    queue_rebuild = True
                if self._active_tab == "queue":
                    if queue_rebuild:
                        # The rebuilt queue has fresh labels and rows; reset
                        # the width before the rebuild so a failed one still
                        # resizes. A pure theme or accent switch retints and
                        # keeps the width.
                        self._invalidate_page_resize("queue")
                    if hasattr(queue_panel, "_retint_on_theme"):
                        queue_panel.apply_theme(
                            self._theme, self._accent, palette=look_pal, rebuild=queue_rebuild
                        )
                    else:
                        queue_panel.apply_theme(self._theme, self._accent, palette=look_pal)
                elif hasattr(queue_panel, "defer_theme"):
                    if hasattr(queue_panel, "_retint_on_theme"):
                        queue_panel.defer_theme(
                            self._theme, self._accent, palette=look_pal, rebuild=queue_rebuild
                        )
                    else:
                        queue_panel.defer_theme(self._theme, self._accent, palette=look_pal)
            except Exception:
                log.exception("Queue panel theme update failed")
        benchmark_panel = getattr(self, "benchmark_panel", None)
        if benchmark_panel is not None:
            try:
                if self._active_tab == "benchmark":
                    benchmark_panel.apply_theme(self._theme, self._accent, palette=look_pal)
                else:
                    benchmark_panel.defer_theme(self._theme, self._accent, palette=look_pal)
            except Exception:
                log.exception("Benchmark panel theme update failed")
        page_items = (
            ("overview", getattr(self, "overview_panel", None)),
            ("managers", getattr(self, "managers_panel", None)),
            ("hosts", getattr(self, "hosts_panel", None)),
            ("history", getattr(self, "history_panel", None)),
            ("analytics", getattr(self, "analytics_panel", None)),
            ("batch", getattr(self, "batch_inspector_panel", None)),
            ("tools", getattr(self, "download_tools_panel", None)),
            ("settings", getattr(self, "settings_panel", None)),
        )
        for key, page in page_items:
            if page is None:
                continue
            try:
                if key == "overview":
                    if page is active_page:
                        # Overview rebuilds only when the look style changed.
                        rebuild = bool(getattr(self, "_overview_rebuild_pending", False))
                        # The refresh inside apply_palette can rebuild wrapped
                        # labels, so reset the width first for one resize.
                        self._invalidate_page_resize(key)
                        page.apply_palette(c, rebuild=rebuild)
                        page._palette_dirty = False
                        self._overview_rebuild_pending = False
                    else:
                        # Hidden Overview takes the new palette when it is
                        # shown, or in idle time before that.
                        page._palette_dirty = True
                elif page is active_page:
                    supports_retint = bool(getattr(page, "_retint_on_theme", False))
                    rebuild = style_changed or not supports_retint
                    page._palette_rebuild = rebuild
                    if rebuild:
                        # The rebuilt page has fresh labels; reset the width
                        # before the rebuild so a failed one still resizes.
                        self._invalidate_page_resize(key)
                        page.apply_palette(c, rebuild=True)
                    else:
                        # A pure theme or accent switch keeps the layout and
                        # recolours the existing widgets in place.
                        page.apply_palette(c, rebuild=False)
                    page._palette_dirty = False
                else:
                    # Keep the old palette so the page can retint from it on
                    # its first show, or rebuild from it in idle time after a
                    # look change. Keep a pending look rebuild across later
                    # pure switches.
                    needs_rebuild = style_changed or not bool(
                        getattr(page, "_retint_on_theme", False)
                    )
                    if getattr(page, "_palette_dirty", False):
                        page._palette_rebuild = bool(
                            getattr(page, "_palette_rebuild", False)
                        ) or needs_rebuild
                    else:
                        page._palette_rebuild = needs_rebuild
                    page._palette_dirty = True
            except Exception:
                log.exception("Page theme update failed")
        if active_page in (
            getattr(self, "managers_panel", None),
            getattr(self, "history_panel", None),
        ):
            try:
                active_page.on_show()
            except Exception:
                pass
        # A pure light/dark or accent switch keeps the same card insets and
        # page widths, so only pages rebuilt or refreshed above get their
        # wraps again. Force every page only when a look change alters the
        # card insets.
        self._refresh_page_wraps(force=insets_changed)
        # Rebuild hidden look changes in idle time, in the same order and with
        # the same pauses as the start-up warm-up. Pure theme and accent
        # switches leave hidden pages to retint on their first show.
        self._sync_theme_pending()
        save_prefs(
            self._theme,
            self._accent,
            clipboard_monitor=self._clipboard_enabled,
            look=self._look,
            load_extensions=self._extensions_enabled,
            check_updates=self._updates_enabled,
        )
        if sync_queue_store:
            queue_panel = getattr(self, "queue_panel", None)
            if queue_panel is not None:
                try:
                    queue_panel.engine.update_settings({"theme": self._theme})
                except Exception:
                    log.debug("Queue theme setting could not be updated", exc_info=True)

    def set_theme(self, mode: str) -> None:
        target = normalize_theme(mode)
        if self._look == "classic" and target == self._theme:
            return
        old = self.palette
        self._look = "classic"
        self._theme = target
        self._apply_appearance(old)

    def set_accent(self, accent: str) -> None:
        target = normalize_accent(accent)
        if self._look == "classic" and target == self._accent:
            return
        old = self.palette
        self._look = "classic"
        self._accent = target
        self._apply_appearance(old)

    def set_look(self, look: str) -> None:
        """Switch between Classic and the four liquid-glass design looks."""
        target = normalize_look(look)
        if target == self._look:
            return
        old = self.palette
        self._look = target
        if target != "classic":
            self._theme = look_mode(target)
            self._accent = look_accent(target)
        self._apply_appearance(old)

    def _on_look_menu(self, label: str) -> None:
        target = self._look_labels.get(label, "classic")
        if target == self._look:
            return
        # Rebuild the shell after the dropdown handler returns: the menu lives
        # in the top bar that a look change replaces.
        self.after_idle(lambda: self._apply_look_choice(target))

    def _apply_look_choice(self, target: str) -> None:
        if self._closing:
            return
        self.set_look(target)

    def toggle_theme(self) -> None:
        self.set_theme("dark" if self._theme == "light" else "light")

    def _theme_button_text(self) -> str:
        if self._look != "classic":
            # Make it clear that this button leaves the look for Classic.
            return f"Classic {'dark' if self._theme == 'light' else 'light'}"
        return "Light theme" if self._theme == "dark" else "Dark theme"

    def _update_theme_button(self) -> None:
        button = getattr(self, "theme_toggle_button", None)
        if button is None:
            return
        c = self.palette
        glass = bool(self._style.get("cards"))
        try:
            button.configure(
                text=self._theme_button_text(),
                fg_color=c["panel"] if glass else "transparent",
                hover_color=c["panel_alt"],
                border_color=c.get("card_border", c["input_border"]) if glass else c["rule"],
                text_color=c["text"],
                corner_radius=int(self._style.get("radius_control", RADIUS_CONTROL) or RADIUS_CONTROL),
            )
        except Exception:
            pass
