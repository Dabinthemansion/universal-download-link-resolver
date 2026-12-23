"""CustomTkinter window for Universal Download Link Resolver.

The shell uses the Graphite & Ember design system: a fixed navigation rail,
a persistent instrument bar, and one consistent palette for every page. Only
the presentation lives here; resolving, queue, benchmark and handoff logic are
the same modules the rest of the app already uses.
"""

from __future__ import annotations

import ctypes
import logging
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox
from urllib.parse import urlsplit

import customtkinter as ctk

from . import __app_name__, __version__
from .batch_inspector_panel import BatchInspectorPanel
from .benchmark_panel import BenchmarkPanel
from .browser_launch import BrowserOpenError, open_in_browser
from .browser_sessions import BROWSER_ORDER, SessionError, available_browsers, load_session
from .clipboard_monitor import (
    ClipboardLink,
    clipboard_fingerprint,
    detect_clipboard_link,
)
from .download_managers import manager_display_name
from .download_tools_panel import DownloadToolsPanel
from .fdm import FdmError, open_in_fdm
from .info_panels import HistoryPanel, HostsPanel, ManagersPanel, SettingsPanel
from .logging_setup import close_logging, configure_logging
from .models import ContentKind, ResolveResult, ResolveState, ResolverError
from .analytics_panel import AnalyticsPanel
from .overview_panel import OverviewPanel
from .queue_models import AUTO_MANAGER, MANAGER_ORDER, PRIORITY_ORDER, default_download_dir, format_speed
from .queue_panel import AUTO_MANAGER_LABEL, QueuePanel
from .queue_store import QueueStore
from .resolver import ResolveOptions, Resolver, normalize_url, redact_url
from .ui_kit import primary_button, secondary_button, section_header, tag
from .theme import (
    FONT_DISPLAY,
    FONT_MONO,
    FONT_UI,
    RADIUS_CONTROL,
    build_retint_map,
    draw_brand_mark,
    load_prefs,
    normalize_accent,
    normalize_theme,
    palette_for,
    retint_tree,
    save_prefs,
)

log = logging.getLogger(__name__)

def _asset_path(*parts: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base.joinpath("assets", *parts)


def _compose_retint(first: dict[str, str], second: dict[str, str]) -> dict[str, str]:
    """Combine two colour remap tables: first old to middle, then middle to new."""
    if not first:
        return dict(second)
    if not second:
        return dict(first)
    combined: dict[str, str] = {}
    for old, middle in first.items():
        combined[old] = second.get(str(middle).upper(), middle)
    for old, new in second.items():
        combined.setdefault(old, new)
    return combined


class App(ctk.CTk):
    """The main application window."""

    SIDEBAR_WIDTH = 226
    CLIPBOARD_POLL_MS = 700
    NAV_ITEMS = (
        ("overview", "Overview", "WORKSPACE"),
        ("resolver", "Link Resolver", "WORKSPACE"),
        ("batch", "Batch Inspector", "WORKSPACE"),
        ("queue", "Download Queue", "WORKSPACE"),
        ("tools", "Download Tools", "WORKSPACE"),
        ("benchmark", "Speed Benchmark", "WORKSPACE"),
        ("analytics", "Analytics", "WORKSPACE"),
        ("managers", "Download Managers", "SYSTEM"),
        ("hosts", "Supported Hosts", "SYSTEM"),
        ("history", "History", "SYSTEM"),
        ("settings", "Settings", "SYSTEM"),
    )
    NAV_META = {
        "overview": ("Overview", "LIVE WORKSPACE / TRANSFER TELEMETRY"),
        "resolver": ("Link Resolver", "WORKSPACE / RESOLVE A LINK"),
        "batch": ("Batch Link Inspector", "WORKSPACE / BATCH LINK INSPECTOR"),
        "queue": ("Download Queue", "WORKSPACE / TRANSFER LEDGER"),
        "tools": ("Download Tools", "WORKSPACE / DOWNLOAD MANAGEMENT TOOLS"),
        "benchmark": ("Speed Benchmark", "WORKSPACE / LOCAL PERFORMANCE LAB"),
        "analytics": ("Analytics", "WORKSPACE / LOCAL MEASUREMENT ANALYTICS"),
        "managers": ("Download Managers", "SYSTEM / INTEGRATIONS"),
        "hosts": ("Supported Hosts", "SYSTEM / PROVIDER DIRECTORY"),
        "history": ("History", "SYSTEM / LOCAL ARCHIVE"),
        "settings": ("Settings", "SYSTEM / APPEARANCE & LOCAL DATA"),
    }

    def __init__(self) -> None:
        prefs = load_prefs()
        theme = normalize_theme(prefs.theme)
        accent = normalize_accent(prefs.accent if prefs.stored else "ember")
        if not prefs.stored:
            try:
                queue_theme = QueueStore().load_settings().theme
                if queue_theme in {"light", "dark"}:
                    theme = normalize_theme(queue_theme)
            except Exception:
                log.debug("Queue theme could not be read for the first start.", exc_info=True)
        self._theme = theme
        self._accent = accent
        self.palette: dict[str, str] = palette_for(theme, accent)
        self._shell_dark = theme == "dark"
        ctk.set_appearance_mode(theme)
        self._ctk_mode = theme
        super().__init__(fg_color=self.palette["bg"])

        self._closing = False
        self._resolving = False
        self._consent_scope: str | None = None
        self._result: ResolveResult | None = None
        self._focus_entry_on_return = False
        self._copy_feedback_job: str | None = None
        self._log_poll_job: str | None = None
        self._last_wrap_width = 0
        self._log_has_content = False
        self._log_queue: "queue.Queue[str]" = queue.Queue()
        self._completion_queue: "queue.Queue[tuple[ResolveResult | None, ResolverError | None, tuple[str, ...]]]" = queue.Queue()

        self._active_tab = "overview"
        self._previous_tab: str | None = None
        self._pages: dict[str, object] = {}
        self._nav_canvases: dict[str, tk.Canvas] = {}
        self.tab_buttons: dict[str, object] = self._nav_canvases
        self._nav_hover: str | None = None
        self._nav_focus: str | None = None
        self._nav_progress: dict[str, float] = {}
        self._nav_anim_jobs: dict[str, str] = {}
        self._queue_unread = 0
        self._last_topbar_update = 0.0
        self._banner_state: tuple[str, str, str, str | None] = ("info", "", "", None)
        self._kind_badge_state: tuple[str, str, str] = ("NO RESULT", "panel_alt", "text_muted")
        self._copy_enabled = False
        self._fdm_enabled = False
        self._add_enabled = False
        self._topbar_dot: tk.Canvas | None = None
        self._clipboard_enabled = bool(prefs.clipboard_monitor)
        self._clipboard_poll_job: str | None = None
        self._clipboard_last_digest: str | None = None
        self._clipboard_pending: ClipboardLink | None = None
        self._clipboard_ignored_url = ""
        self._resolver_retint: dict[str, str] = {}

        self.title(__app_name__)
        self._set_app_identity()
        self._set_window_icon()
        self.minsize(1020, 680)

        self._log_setup = configure_logging(ui_queue=self._log_queue)
        self._log_dir = self._log_setup.log_dir
        log.info("%s %s starting", __app_name__, __version__)

        self._build_ui()
        self.bind("<Configure>", self._on_window_configure)
        self.bind("<FocusIn>", self._on_app_focus_in, add="+")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._position_window()
        self._log_poll_job = self.after(120, self._poll_logs)
        if self._clipboard_enabled:
            self._start_clipboard_baseline()

    # ------------------------------------------------------------------ setup
    def _set_app_identity(self) -> None:
        if os.name == "nt":
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                    "UniversalDownloadLinkResolver.App.1"
                )
            except Exception:
                pass

    def _set_window_icon(self) -> None:
        icon = _asset_path("app.ico")
        if icon.is_file():
            try:
                self.iconbitmap(str(icon))
            except tk.TclError:
                pass

    def _position_window(self) -> None:
        self.update_idletasks()
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        width = min(1320, max(1020, screen_w - 160))
        height = min(900, max(680, screen_h - 120))
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 2 - 16)
        self.geometry(f"{width}x{height}+{x}+{y}")

    # ------------------------------------------------------------------ theme
    def _apply_appearance(
        self,
        old_palette: dict[str, str],
        *,
        sync_queue_store: bool = True,
    ) -> None:
        """Re-theme the shell and every page without touching functional state."""
        c = palette_for(self._theme, self._accent)
        mapping = build_retint_map(old_palette, c)
        self.palette = c
        self._shell_dark = self._theme == "dark"
        # CustomTkinter's Windows title-bar update withdraws the window and
        # schedules a focus restore for the widget that was focused at that
        # moment. Move focus to the window first so that callback can never
        # target a tile or row that this appearance change replaces. Accent
        # changes keep the same appearance mode and skip that window redraw.
        if getattr(self, "_ctk_mode", self._theme) != self._theme:
            try:
                if self.focus_get() is not None:
                    self.focus_set()
            except Exception:
                pass
            try:
                ctk.set_appearance_mode(self._theme)
            except Exception:
                pass
            self._ctk_mode = self._theme
        # Recolour only the shell chrome here. Hidden pages, and the hidden
        # queue, benchmark and resolver views, are rebuilt or recoloured when
        # they are shown. The visible page keeps the same immediate update.
        for part_name in ("sidebar", "topbar"):
            part = getattr(self, part_name, None)
            if part is not None:
                try:
                    retint_tree(part, mapping)
                except Exception:
                    log.debug("Shell retint skipped", exc_info=True)
        notice = getattr(self, "clipboard_notice", None)
        if notice is not None:
            try:
                retint_tree(notice, mapping)
                notice.configure(fg_color=c["panel_alt"])
            except Exception:
                log.debug("Clipboard notice retint skipped", exc_info=True)
        resolver_content = getattr(self, "content", None)
        if resolver_content is not None:
            if self._active_tab == "resolver":
                self._resolver_retint = {}
                try:
                    retint_tree(resolver_content, mapping)
                except Exception:
                    log.debug("Resolver retint skipped", exc_info=True)
            else:
                self._resolver_retint = _compose_retint(
                    getattr(self, "_resolver_retint", {}), mapping
                )
        try:
            self.configure(fg_color=c["bg"])
        except Exception:
            pass
        for widget_name, role in (
            ("sidebar", "sidebar"),
            ("main_host", "bg"),
            ("topbar", "topbar"),
            ("tab_host", "bg"),
        ):
            widget = getattr(self, widget_name, None)
            if widget is not None:
                try:
                    widget.configure(fg_color=c[role])
                except Exception:
                    pass
        content = getattr(self, "content", None)
        if content is not None:
            try:
                content.configure(
                    fg_color=c["bg"],
                    scrollbar_button_color=c["scroll"],
                    scrollbar_button_hover_color=c["scroll_hover"],
                )
            except Exception:
                pass
        self._draw_brand()
        for key in self._nav_canvases:
            self._draw_nav_item(key)
        self._update_theme_button()
        self._update_topbar()
        try:
            self._draw_ext_tile(self._result)
        except Exception:
            pass
        active_page = self._pages.get(self._active_tab)
        try:
            if self._active_tab == "queue":
                self.queue_panel.apply_theme(self._theme, self._accent)
            else:
                self.queue_panel.defer_theme(self._theme, self._accent)
        except Exception:
            log.exception("Queue panel theme update failed")
        try:
            if self._active_tab == "benchmark":
                self.benchmark_panel.apply_theme(self._theme, self._accent)
            else:
                self.benchmark_panel.defer_theme(self._theme, self._accent)
        except Exception:
            log.exception("Benchmark panel theme update failed")
        for page in (
            getattr(self, "overview_panel", None),
            getattr(self, "managers_panel", None),
            getattr(self, "hosts_panel", None),
            getattr(self, "history_panel", None),
            getattr(self, "analytics_panel", None),
            getattr(self, "batch_inspector_panel", None),
            getattr(self, "download_tools_panel", None),
            getattr(self, "settings_panel", None),
        ):
            if page is None:
                continue
            try:
                if page is active_page:
                    page.apply_palette(c)
                    page._palette_dirty = False
                else:
                    # Keep the old palette so the page can remap from it when
                    # it is shown again; BasePage rebuilds and Overview
                    # retints its static widgets.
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
        save_prefs(self._theme, self._accent, clipboard_monitor=self._clipboard_enabled)
        if sync_queue_store:
            try:
                self.queue_panel.engine.update_settings({"theme": self._theme})
            except Exception:
                log.debug("Queue theme setting could not be updated", exc_info=True)

    def set_theme(self, mode: str) -> None:
        target = normalize_theme(mode)
        if target == self._theme:
            return
        old = self.palette
        self._theme = target
        self._apply_appearance(old)

    def set_accent(self, accent: str) -> None:
        target = normalize_accent(accent)
        if target == self._accent:
            return
        old = self.palette
        self._accent = target
        self._apply_appearance(old)

    def toggle_theme(self) -> None:
        self.set_theme("dark" if self._theme == "light" else "light")

    def _update_theme_button(self) -> None:
        button = getattr(self, "theme_toggle_button", None)
        if button is None:
            return
        c = self.palette
        try:
            button.configure(
                text="Light theme" if self._theme == "dark" else "Dark theme",
                fg_color=c["panel"],
                hover_color=c["panel_alt"],
                border_color=c["input_border"],
                text_color=c["text"],
            )
        except Exception:
            pass

    # ----------------------------------------------------------------- layout
    def _build_ui(self) -> None:
        c = self.palette
        self.grid_columnconfigure(0, weight=0, minsize=self.SIDEBAR_WIDTH)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()

        self.main_host = ctk.CTkFrame(self, fg_color=c["bg"], corner_radius=0)
        self.main_host.grid(row=0, column=1, sticky="nsew")
        self.main_host.grid_columnconfigure(0, weight=1)
        self.main_host.grid_rowconfigure(2, weight=1)

        self._build_topbar()
        self._build_clipboard_notice()

        self.tab_host = ctk.CTkFrame(self.main_host, fg_color=c["bg"], corner_radius=0)
        self.tab_host.grid(row=2, column=0, sticky="nsew")
        self.tab_host.grid_columnconfigure(0, weight=1)
        self.tab_host.grid_rowconfigure(0, weight=1)

        self.content = ctk.CTkScrollableFrame(
            self.tab_host,
            fg_color=c["bg"],
            corner_radius=0,
            scrollbar_button_color=c["scroll"],
            scrollbar_button_hover_color=c["scroll_hover"],
        )
        self.content.grid(row=0, column=0, sticky="nsew")

        self._build_input_card()
        self._build_banner()
        self._build_result_card()
        self._build_activity_card()

        self.queue_panel = QueuePanel(
            self.tab_host,
            get_result=lambda: self._result,
            on_unread_change=self._on_queue_unread,
            on_theme_change=self._on_queue_theme_change,
            accent=self._accent,
        )
        self.queue_panel.grid(row=0, column=0, sticky="nsew")
        try:
            self.queue_panel.apply_theme(self._theme, self._accent)
        except Exception:
            log.exception("Queue panel initial theme failed")

        self.benchmark_panel = BenchmarkPanel(
            self.tab_host,
            get_result=lambda: self._result,
            theme=self._theme,
            accent=self._accent,
        )
        self.benchmark_panel.grid(row=0, column=0, sticky="nsew")

        self.overview_panel = OverviewPanel(self.tab_host, app=self)
        self.overview_panel.grid(row=0, column=0, sticky="nsew")

        self.managers_panel = ManagersPanel(self.tab_host, app=self)
        self.hosts_panel = HostsPanel(self.tab_host, app=self)
        self.history_panel = HistoryPanel(self.tab_host, app=self)
        self.analytics_panel = AnalyticsPanel(self.tab_host, app=self)
        self.batch_inspector_panel = BatchInspectorPanel(
            self.tab_host, app=self, on_add_links=self._add_batch_links
        )
        self.download_tools_panel = DownloadToolsPanel(self.tab_host, app=self)
        self.settings_panel = SettingsPanel(self.tab_host, app=self)
        for page in (
            self.managers_panel,
            self.hosts_panel,
            self.history_panel,
            self.analytics_panel,
            self.batch_inspector_panel,
            self.download_tools_panel,
            self.settings_panel,
        ):
            page.grid(row=0, column=0, sticky="nsew")

        self._pages = {
            "overview": self.overview_panel,
            "resolver": self.content,
            "batch": self.batch_inspector_panel,
            "queue": self.queue_panel,
            "tools": self.download_tools_panel,
            "benchmark": self.benchmark_panel,
            "analytics": self.analytics_panel,
            "managers": self.managers_panel,
            "hosts": self.hosts_panel,
            "history": self.history_panel,
            "settings": self.settings_panel,
        }
        self._sync_session_controls()
        self._set_action_buttons(False, False, False)
        self._update_theme_button()
        self._show_tab("overview", focus_entry=False)

    # ----------------------------------------------------------------- sidebar
    def _build_sidebar(self) -> None:
        c = self.palette
        self.sidebar = ctk.CTkFrame(
            self,
            fg_color=c["sidebar"],
            corner_radius=0,
            width=self.SIDEBAR_WIDTH,
        )
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.pack_propagate(False)
        self.sidebar.grid_propagate(False)
        self.sidebar.grid_columnconfigure(0, weight=1)

        self.brand_canvas = tk.Canvas(
            self.sidebar,
            width=210,
            height=78,
            bg=c["sidebar"],
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self.brand_canvas.pack(fill="x", padx=8, pady=(8, 0))
        self.brand_canvas.bind("<Button-1>", lambda _e: self._show_tab("overview", focus_entry=False))

        ctk.CTkFrame(self.sidebar, height=1, fg_color=c["rule_soft"], corner_radius=0).pack(
            fill="x", padx=18, pady=(2, 2)
        )

        current_group = None
        for key, label, group in self.NAV_ITEMS:
            if group != current_group:
                current_group = group
                ctk.CTkLabel(
                    self.sidebar,
                    text=group,
                    font=ctk.CTkFont(family=FONT_MONO, size=8, weight="bold"),
                    text_color=c["text_dim"],
                    anchor="w",
                ).pack(fill="x", padx=24, pady=(14 if group == "WORKSPACE" else 16, 4))
            canvas = tk.Canvas(
                self.sidebar,
                width=198,
                height=38,
                bg=c["sidebar"],
                highlightthickness=0,
                bd=0,
                cursor="hand2",
                takefocus=1,
            )
            canvas.pack(fill="x", padx=12, pady=2)
            self._nav_canvases[key] = canvas
            canvas.bind("<Button-1>", lambda _event, k=key: self._on_nav_click(k))
            canvas.bind("<Enter>", lambda _event, k=key: self._on_nav_hover(k, True))
            canvas.bind("<Leave>", lambda _event, k=key: self._on_nav_hover(k, False))
            canvas.bind("<FocusIn>", lambda _event, k=key: self._on_nav_focus(k, True))
            canvas.bind("<FocusOut>", lambda _event, k=key: self._on_nav_focus(k, False))
            canvas.bind("<Return>", lambda _event, k=key: self._on_nav_click(k))
            canvas.bind("<space>", lambda _event, k=key: self._on_nav_click(k))
            canvas.bind("<Up>", lambda _event, k=key: self._focus_adjacent_nav(k, -1))
            canvas.bind("<Down>", lambda _event, k=key: self._focus_adjacent_nav(k, 1))

        footer = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        footer.pack(side="bottom", fill="x")
        ctk.CTkFrame(footer, height=1, fg_color=c["rule_soft"], corner_radius=0).pack(
            fill="x", padx=18, pady=(4, 10)
        )
        local_row = ctk.CTkFrame(footer, fg_color="transparent")
        local_row.pack(fill="x", padx=20)
        ctk.CTkLabel(
            local_row,
            text="●",
            font=ctk.CTkFont(family=FONT_UI, size=8),
            text_color=c["success"],
        ).pack(side="left", padx=(0, 6))
        ctk.CTkLabel(
            local_row,
            text="LOCAL & PRIVATE",
            font=ctk.CTkFont(family=FONT_MONO, size=8, weight="bold"),
            text_color=c["text_muted"],
            anchor="w",
        ).pack(side="left")
        ctk.CTkLabel(
            footer,
            text=f"v{__version__}  ·  WINDOWS 11",
            font=ctk.CTkFont(family=FONT_MONO, size=8),
            text_color=c["text_dim"],
            anchor="w",
        ).pack(fill="x", padx=20, pady=(3, 14))
        self.sidebar_footer = footer
        self._draw_brand()
        self.after_idle(self._draw_all_nav)

    def _draw_all_nav(self) -> None:
        if self._closing:
            return
        for key in self._nav_canvases:
            self._draw_nav_item(key)

    def _draw_brand(self) -> None:
        canvas = getattr(self, "brand_canvas", None)
        if canvas is None:
            return
        c = self.palette
        try:
            canvas.configure(bg=c["sidebar"])
            canvas.delete("all")
            draw_brand_mark(
                canvas,
                14,
                16,
                42,
                accent=c["accent"],
                route="#F2EEE6",
                node=c["cyan"],
            )
            canvas.create_text(
                68,
                26,
                text="UNIVERSAL",
                fill=c["text"],
                anchor="w",
                font=(FONT_DISPLAY, 15, "bold"),
            )
            canvas.create_text(
                68,
                43,
                text="DOWNLOAD RESOLVER",
                fill=c["text_muted"],
                anchor="w",
                font=(FONT_MONO, 8),
            )
            canvas.create_line(68, 52, 86, 52, fill=c["accent"], width=2)
        except Exception:
            log.debug("Brand mark could not be drawn", exc_info=True)

    def _draw_nav_icon(
        self, canvas: tk.Canvas, key: str, cx: int, cy: int, color: str
    ) -> None:
        width = 2
        if key == "overview":
            squares = (
                (cx - 8, cy - 8, cx - 3, cy - 3),
                (cx + 2, cy - 8, cx + 7, cy - 3),
                (cx - 8, cy + 2, cx - 3, cy + 7),
                (cx + 2, cy + 2, cx + 7, cy + 7),
            )
            for index, (x1, y1, x2, y2) in enumerate(squares):
                canvas.create_rectangle(
                    x1, y1, x2, y2,
                    outline=color, width=width,
                    fill=color if index == 3 else "",
                )
        elif key == "resolver":
            canvas.create_oval(cx - 8, cy - 2, cx - 4, cy + 2, fill=color, outline=color)
            canvas.create_line(cx - 4, cy, cx + 6, cy, fill=color, width=width, capstyle="round")
            canvas.create_line(
                cx + 2, cy - 4, cx + 6, cy, cx + 2, cy + 4,
                fill=color, width=width, capstyle="round", joinstyle="round",
            )
        elif key == "queue":
            for offset in (-6, 0, 6):
                canvas.create_oval(cx - 8, cy + offset - 1.5, cx - 5, cy + offset + 1.5, fill=color, outline=color)
                canvas.create_line(cx - 1, cy + offset, cx + 8, cy + offset, fill=color, width=width, capstyle="round")
        elif key == "tools":
            canvas.create_rectangle(cx - 8, cy - 2, cx + 8, cy + 7, outline=color, width=width)
            canvas.create_line(
                cx - 4, cy - 2, cx - 4, cy - 6, cx + 4, cy - 6, cx + 4, cy - 2,
                fill=color, width=width, capstyle="round", joinstyle="round",
            )
            canvas.create_line(cx - 8, cy + 2, cx + 8, cy + 2, fill=color, width=width)
            canvas.create_line(cx, cy + 2, cx, cy + 7, fill=color, width=width)
        elif key == "benchmark":
            for index, height in enumerate((6, 12, 9, 15)):
                x = cx - 8 + index * 4.5
                canvas.create_rectangle(x, cy + 7 - height, x + 3, cy + 7, fill=color, outline="")
        elif key == "batch":
            for offset in (-6, 0, 6):
                canvas.create_rectangle(
                    cx - 8, cy + offset - 2, cx - 4, cy + offset + 2,
                    outline=color, width=width, fill=color if offset == -6 else "",
                )
                canvas.create_line(
                    cx - 1, cy + offset, cx + 8, cy + offset,
                    fill=color, width=width, capstyle="round",
                )
        elif key == "managers":
            canvas.create_line(cx, cy - 8, cx, cy + 1, fill=color, width=width, capstyle="round")
            canvas.create_line(
                cx - 4, cy - 3, cx, cy + 1, cx + 4, cy - 3,
                fill=color, width=width, capstyle="round", joinstyle="round",
            )
            canvas.create_line(
                cx - 8, cy + 3, cx - 8, cy + 7, cx + 8, cy + 7, cx + 8, cy + 3,
                fill=color, width=width, capstyle="round", joinstyle="round",
            )
        elif key == "hosts":
            canvas.create_oval(cx - 8, cy - 8, cx + 8, cy + 8, outline=color, width=width)
            canvas.create_oval(cx - 3.5, cy - 8, cx + 3.5, cy + 8, outline=color, width=width)
            canvas.create_line(cx - 8, cy, cx + 8, cy, fill=color, width=width)
        elif key == "history":
            canvas.create_oval(cx - 8, cy - 8, cx + 8, cy + 8, outline=color, width=width)
            canvas.create_line(cx, cy, cx, cy - 5, fill=color, width=width, capstyle="round")
            canvas.create_line(cx, cy, cx + 4, cy + 2, fill=color, width=width, capstyle="round")
        elif key == "settings":
            for offset, knob in ((-6, -3), (0, 4), (6, -1)):
                y = cy + offset
                canvas.create_line(cx - 8, y, cx + 8, y, fill=color, width=width, capstyle="round")
                canvas.create_oval(
                    cx + knob - 2, y - 2, cx + knob + 2, y + 2,
                    fill=color, outline=color,
                )

    def _draw_nav_item(self, key: str) -> None:
        canvas = self._nav_canvases.get(key)
        if canvas is None:
            return
        c = self.palette
        label = next((item[1] for item in self.NAV_ITEMS if item[0] == key), key.title())
        try:
            if not canvas.winfo_exists():
                return
            width = int(canvas.winfo_width())
            if width < 60:
                width = 200
            height = 38
            canvas.configure(bg=c["sidebar"])
            canvas.delete("all")
            active = key == self._active_tab
            hovered = key == self._nav_hover
            focused = key == self._nav_focus
            if active:
                canvas.create_rectangle(0, 3, width, height - 3, fill=c["wash"], outline="")
            elif hovered:
                canvas.create_rectangle(0, 3, width, height - 3, fill=c["panel_alt"], outline="")
            if focused:
                canvas.create_rectangle(1, 2, width - 2, height - 3, outline=c["accent"], width=1)
            if active:
                progress = max(0.2, min(1.0, self._nav_progress.get(key, 1.0)))
                rail_h = int((height - 12) * progress)
                top = (height - rail_h) / 2
                canvas.create_rectangle(0, top, 2, top + rail_h, fill=c["accent"], outline="")
            icon_color = c["accent"] if active else (c["text"] if hovered else c["text_muted"])
            self._draw_nav_icon(canvas, key, 21, height // 2, icon_color)
            text_color = c["text"] if (active or hovered) else c["text_muted"]
            canvas.create_text(
                44,
                height / 2,
                text=label,
                anchor="w",
                fill=text_color,
                font=(FONT_UI, 11, "bold" if active else "normal"),
            )
            if key == "queue" and self._queue_unread > 0:
                badge = str(min(99, self._queue_unread))
                badge_w = 22 if len(badge) > 1 else 18
                x1 = width - 12 - badge_w
                canvas.create_oval(
                    x1, height / 2 - 9, x1 + badge_w, height / 2 + 9,
                    fill=c["accent"], outline="",
                )
                canvas.create_text(
                    x1 + badge_w / 2,
                    height / 2,
                    text=badge,
                    fill=c["on_accent"],
                    font=(FONT_MONO, 8, "bold"),
                )
        except Exception:
            log.debug("Navigation item %s could not be drawn", key, exc_info=True)

    def _on_nav_click(self, key: str) -> None:
        canvas = self._nav_canvases.get(key)
        if canvas is not None:
            try:
                canvas.focus_set()
            except Exception:
                pass
        self._show_tab(key)

    def _on_nav_hover(self, key: str, entering: bool) -> None:
        self._nav_hover = key if entering else (None if self._nav_hover == key else self._nav_hover)
        self._draw_nav_item(key)

    def _on_nav_focus(self, key: str, focused: bool) -> None:
        if focused:
            self._nav_focus = key
        elif self._nav_focus == key:
            self._nav_focus = None
        self._draw_nav_item(key)

    def _focus_adjacent_nav(self, key: str, step: int) -> str:
        keys = [item[0] for item in self.NAV_ITEMS]
        try:
            index = keys.index(key)
        except ValueError:
            index = 0
        target = keys[(index + step) % len(keys)]
        canvas = self._nav_canvases.get(target)
        if canvas is not None:
            canvas.focus_set()
        return "break"

    def _animate_nav(self, key: str) -> None:
        job = self._nav_anim_jobs.pop(key, None)
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        steps = 5

        def step(index: int) -> None:
            if self._closing:
                return
            self._nav_progress[key] = index / steps
            self._draw_nav_item(key)
            if index < steps:
                try:
                    self._nav_anim_jobs[key] = self.after(16, lambda: step(index + 1))
                except Exception:
                    self._nav_anim_jobs.pop(key, None)
            else:
                self._nav_anim_jobs.pop(key, None)

        self._nav_progress[key] = 0.2
        step(1)

    # ------------------------------------------------------------------ topbar
    def _build_topbar(self) -> None:
        c = self.palette
        self.topbar = ctk.CTkFrame(
            self.main_host, fg_color=c["topbar"], corner_radius=0, height=68
        )
        self.topbar.grid(row=0, column=0, sticky="ew")
        self.topbar.grid_propagate(False)
        self.topbar.grid_columnconfigure(0, weight=1)

        titles = ctk.CTkFrame(self.topbar, fg_color="transparent")
        titles.grid(row=0, column=0, sticky="w", padx=(28, 8), pady=(8, 8))
        self.page_kicker_label = ctk.CTkLabel(
            titles,
            text="LIVE WORKSPACE / TRANSFER TELEMETRY",
            font=ctk.CTkFont(family=FONT_MONO, size=8, weight="bold"),
            text_color=c["text_dim"],
            anchor="w",
        )
        self.page_kicker_label.pack(anchor="w")
        self.page_title_label = ctk.CTkLabel(
            titles,
            text="Overview",
            font=ctk.CTkFont(family=FONT_DISPLAY, size=24, weight="bold"),
            text_color=c["text"],
            anchor="w",
        )
        self.page_title_label.pack(anchor="w", pady=(0, 0))

        right = ctk.CTkFrame(self.topbar, fg_color="transparent")
        right.grid(row=0, column=1, sticky="e", padx=(8, 18), pady=10)

        self.queue_status_frame = ctk.CTkFrame(right, fg_color="transparent")
        self.queue_status_frame.pack(side="left", padx=(0, 12))
        self._topbar_dot = tk.Canvas(
            self.queue_status_frame,
            width=10,
            height=10,
            bg=c["topbar"],
            highlightthickness=0,
            bd=0,
        )
        self._topbar_dot.pack(side="left", padx=(0, 6), pady=8)
        self.topbar_queue_label = ctk.CTkLabel(
            self.queue_status_frame,
            text="QUEUE · IDLE",
            font=ctk.CTkFont(family=FONT_MONO, size=8, weight="bold"),
            text_color=c["text_muted"],
            anchor="w",
        )
        self.topbar_queue_label.pack(side="left", pady=6)

        self.theme_toggle_button = ctk.CTkButton(
            right,
            text="Dark theme" if self._theme == "light" else "Light theme",
            width=104,
            height=30,
            corner_radius=RADIUS_CONTROL,
            border_width=1,
            border_color=c["rule"],
            fg_color="transparent",
            hover_color=c["panel_alt"],
            text_color=c["text"],
            font=ctk.CTkFont(family=FONT_UI, size=10, weight="bold"),
            command=self.toggle_theme,
        )
        self.theme_toggle_button.pack(side="left")

        ctk.CTkFrame(self.topbar, height=1, fg_color=c["rule_soft"], corner_radius=0).grid(
            row=1, column=0, columnspan=2, sticky="ew"
        )
        self._update_topbar()

    def _update_topbar(self) -> None:
        title_label = getattr(self, "page_title_label", None)
        if title_label is not None:
            title, kicker = self.NAV_META.get(self._active_tab, (self._active_tab.title(), ""))
            try:
                self.page_title_label.configure(text=title)
                self.page_kicker_label.configure(text=kicker)
            except Exception:
                pass
        self._update_topbar_status()

    def _update_topbar_status(self) -> None:
        label = getattr(self, "topbar_queue_label", None)
        dot = self._topbar_dot
        if label is None or dot is None:
            return
        c = self.palette
        view = getattr(getattr(self, "queue_panel", None), "_last_view", None)
        text = "QUEUE · IDLE"
        color = c["text_dim"]
        if view is not None:
            active = int(getattr(view, "active_count", 0) or 0) + int(
                getattr(view, "resolving_count", 0) or 0
            )
            waiting = int(getattr(view, "waiting_count", 0) or 0)
            paused = int(getattr(view, "paused_count", 0) or 0)
            completed = int(getattr(view, "completed_count", 0) or 0)
            failed = int(getattr(view, "failed_count", 0) or 0)
            total = int(getattr(view, "total_count", len(getattr(view, "items", []))) or 0)
            speed = float(getattr(view, "overall_speed_mib_s", 0.0) or 0.0)
            if active:
                text = f"QUEUE · {active} ACTIVE · {format_speed(speed)}"
                color = c["accent"]
            elif waiting:
                text = f"QUEUE · {waiting} WAITING"
                color = c["cyan"]
            elif paused:
                text = f"QUEUE · {paused} PAUSED"
                color = c["warning"]
            elif failed and not completed:
                text = f"QUEUE · {failed} FAILED"
                color = c["error"]
            elif total and completed == total:
                text = "QUEUE · COMPLETE"
                color = c["success"]
        try:
            label.configure(text=text, text_color=color if color != c["text_dim"] else c["text_muted"])
            dot.configure(bg=c["topbar"])
            dot.delete("all")
            dot.create_oval(1, 1, 9, 9, fill=color, outline="")
        except Exception:
            pass

    # ----------------------------------------------------------- navigation
    def _show_tab(self, key: str, *, focus_entry: bool = True) -> None:
        if key not in self._pages:
            return
        previous = self._previous_tab
        if previous is not None and previous != key:
            if previous == "queue":
                try:
                    self.queue_panel.on_hide()
                except Exception:
                    pass
            elif previous == "overview":
                try:
                    self.overview_panel.on_hide()
                except Exception:
                    pass
        for page_key, page in self._pages.items():
            try:
                if page_key == key:
                    page.grid()
                else:
                    page.grid_remove()
            except Exception:
                pass
        old_active = self._active_tab
        self._active_tab = key
        self._previous_tab = key
        if old_active != key:
            self._nav_progress[old_active] = 0.0
        for nav_key in self._nav_canvases:
            self._draw_nav_item(nav_key)
        self._animate_nav(key)
        self._update_topbar()

        target_page = self._pages.get(key)
        if getattr(target_page, "_palette_dirty", False):
            try:
                target_page.apply_palette(self.palette)
                target_page._palette_dirty = False
            except Exception:
                log.exception("Page theme update failed")
        if key == "resolver" and getattr(self, "_resolver_retint", None):
            try:
                retint_tree(self.content, self._resolver_retint)
            except Exception:
                log.debug("Resolver retint skipped", exc_info=True)
            self._resolver_retint = {}

        if key == "overview":
            self.overview_panel.on_show()
        elif key == "queue":
            self.queue_panel.on_show()
        elif key == "tools":
            self.download_tools_panel.on_show()
        elif key == "benchmark":
            self.benchmark_panel.on_show()
        elif key == "managers":
            self.managers_panel.on_show()
        elif key == "hosts":
            self.hosts_panel.on_show()
        elif key == "history":
            self.history_panel.on_show()
        elif key == "analytics":
            self.analytics_panel.on_show()
        elif key == "batch":
            self.batch_inspector_panel.on_show()
        elif key == "settings":
            self.settings_panel.on_show()
        elif key == "resolver":
            self._sync_resolver_queue_options()
            if focus_entry and not self._resolving:
                self.after_idle(self._focus_entry_for_paste)

    def _on_queue_unread(self, count: int) -> None:
        self._queue_unread = max(0, int(count))
        if hasattr(self, "_nav_canvases") and "queue" in self._nav_canvases:
            self._draw_nav_item("queue")

    def _on_queue_theme_change(self, dark: bool) -> None:
        target = "dark" if dark else "light"
        if target == self._theme:
            self._shell_dark = target == "dark"
            return
        old = self.palette
        self._theme = target
        self._apply_appearance(old, sync_queue_store=False)

    # ----------------------------------------------------------- resolver UI
    def _resolver_card(
        self, *, top_pad: int = 12, bottom_pad: int = 0
    ) -> tuple[ctk.CTkFrame, ctk.CTkFrame]:
        c = self.palette
        _ = c
        card = ctk.CTkFrame(self.content, fg_color="transparent", corner_radius=0)
        card.pack(fill="x", padx=28, pady=(top_pad, bottom_pad))
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="x", pady=(8, 8))
        return card, inner

    def _resolver_header(self, inner: ctk.CTkFrame, title: str) -> ctk.CTkFrame:
        c = self.palette
        header, _sub = section_header(inner, c, title, wrap=max(400, self.winfo_width() - 360))
        return header

    def _build_input_card(self) -> None:
        c = self.palette
        _card, inner = self._resolver_card(top_pad=16)

        header = self._resolver_header(inner, "01 / LINK INPUT")
        self.host_detect_label = ctk.CTkLabel(
            header,
            text="AWAITING LINK",
            font=ctk.CTkFont(family=FONT_MONO, size=8, weight="bold"),
            text_color=c["text_dim"],
            anchor="e",
        )
        self.host_detect_label.pack(side="right")

        row = ctk.CTkFrame(inner, fg_color="transparent")
        row.pack(fill="x", pady=(10, 0))
        row.grid_columnconfigure(0, weight=1)
        self.url_row = row

        self.url_var = tk.StringVar()
        self.url_entry = ctk.CTkEntry(
            row,
            textvariable=self.url_var,
            placeholder_text="Paste a supported host share link or a direct file link",
            height=54,
            corner_radius=RADIUS_CONTROL,
            border_width=1,
            border_color=c["input_border"],
            fg_color=c["input_bg"],
            text_color=c["text"],
            placeholder_text_color=c["placeholder"],
            font=ctk.CTkFont(family=FONT_UI, size=15),
        )
        self.url_entry.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.url_entry.bind("<Return>", self._on_entry_return)

        self.resolve_button = ctk.CTkButton(
            row,
            text="Resolve link",
            width=150,
            height=54,
            corner_radius=RADIUS_CONTROL,
            border_width=0,
            fg_color=c["accent"],
            hover_color=c["accent_hover"],
            text_color=c["on_accent"],
            text_color_disabled=c["text_dim"],
            font=ctk.CTkFont(family=FONT_UI, size=13, weight="bold"),
            command=self._start_resolve,
        )
        self.resolve_button.grid(row=0, column=1)

        self.resolve_progress = ctk.CTkProgressBar(
            inner,
            height=3,
            corner_radius=0,
            mode="indeterminate",
            fg_color=c["track"],
            progress_color=c["accent"],
        )
        self.resolve_progress.set(0.0)

        options = ctk.CTkFrame(inner, fg_color="transparent")
        options.pack(fill="x", pady=(12, 0))
        self.input_options = options

        self.session_var = tk.BooleanVar(value=False)
        self.session_checkbox = ctk.CTkCheckBox(
            options,
            text="Use my VikingFile sign-in from a browser",
            variable=self.session_var,
            onvalue=True,
            offvalue=False,
            command=self._on_session_toggle,
            checkbox_width=18,
            checkbox_height=18,
            corner_radius=3,
            border_width=2,
            border_color=c["border_strong"],
            fg_color=c["accent"],
            hover_color=c["accent_hover"],
            checkmark_color=c["on_accent"],
            text_color=c["text"],
            font=ctk.CTkFont(family=FONT_UI, size=11),
        )
        self.session_checkbox.pack(side="left")

        ctk.CTkLabel(
            options,
            text="Browser",
            font=ctk.CTkFont(family=FONT_UI, size=11),
            text_color=c["text_muted"],
        ).pack(side="left", padx=(16, 6))

        try:
            detected = available_browsers()
        except Exception:
            detected = []
        self._browser_map: dict[str, str] = {"Auto (recommended)": "Auto"}
        for browser in BROWSER_ORDER:
            if browser in detected:
                self._browser_map[browser] = browser
        self.browser_var = tk.StringVar(value="Auto (recommended)")
        self.browser_menu = ctk.CTkOptionMenu(
            options,
            values=list(self._browser_map),
            variable=self.browser_var,
            command=self._on_browser_change,
            width=176,
            height=30,
            corner_radius=4,
            fg_color=c["panel_alt"],
            button_color=c["track"],
            button_hover_color=c["border_strong"],
            text_color=c["text"],
            text_color_disabled=c["text_dim"],
            dropdown_fg_color=c["panel"],
            dropdown_hover_color=c["accent_soft"],
            dropdown_text_color=c["text"],
            font=ctk.CTkFont(family=FONT_UI, size=11),
            dropdown_font=ctk.CTkFont(family=FONT_UI, size=11),
            dynamic_resizing=False,
        )
        self.browser_menu.pack(side="left")

        self.session_info = ctk.CTkLabel(
            inner,
            text=(
                "Optional. Reads only VikingFile cookies on this PC and sends them only "
                "to VikingFile sites over HTTPS. Other hosts never get browser cookies."
            ),
            font=ctk.CTkFont(family=FONT_UI, size=10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.session_info.pack(fill="x", pady=(7, 0))
        self.url_var.trace_add("write", self._on_url_changed)
        self._update_host_detection()

    def _update_host_detection(self) -> None:
        label = getattr(self, "host_detect_label", None)
        if label is None:
            return
        c = self.palette
        raw = self.url_var.get().strip()
        if not raw:
            text, tone = "AWAITING LINK", "text_dim"
        else:
            try:
                normalized = normalize_url(raw)
                from .providers import detect_provider

                provider = detect_provider(normalized)
            except Exception:
                provider = None
                normalized = ""
            if provider is not None:
                text, tone = f"PROVIDER · {str(provider.name).upper()}", "accent_text"
            else:
                host = ""
                try:
                    host = (urlsplit(normalized or raw).hostname or "").lower() if (normalized or "://" in raw) else ""
                except Exception:
                    host = ""
                if host:
                    text, tone = f"DIRECT / OTHER · {host.upper()}", "cyan"
                else:
                    text, tone = "CHECK LINK FORMAT", "warning"
        try:
            label.configure(text=text, text_color=c.get(tone, c["text_dim"]))
        except Exception:
            pass

    def _on_url_changed(self, *_args: object) -> None:
        if not self._resolving:
            self._update_host_detection()

    def _build_banner(self) -> None:
        c = self.palette
        self.banner = ctk.CTkFrame(self.content, fg_color="transparent", corner_radius=0)
        self.banner.pack(fill="x", padx=28, pady=(2, 0))
        self.banner_rule = ctk.CTkFrame(self.banner, width=3, height=1, fg_color=c["info"], corner_radius=0)
        self.banner_rule.pack(side="left", fill="y")
        self.banner_rule.pack_propagate(False)
        inner = ctk.CTkFrame(self.banner, fg_color="transparent")
        inner.pack(side="left", fill="x", expand=True, padx=(12, 0), pady=(4, 6))

        self.banner_title = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=FONT_DISPLAY, size=13, weight="bold"),
            text_color=c["info"],
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.banner_title.pack(fill="x")
        self.banner_message = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=FONT_UI, size=11),
            text_color=c["text"],
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.banner_message.pack(fill="x", pady=(2, 0))
        self.banner_hint = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=FONT_UI, size=10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self._banner_tone = "info"
        self._set_banner(
            "info",
            "Ready to resolve",
            "Paste a share link or a direct file link, then select Resolve link.",
            "Supports ten hosts including DataNodes and FileKeeper, plus direct file links. It follows redirects and checks whether the reply is a real file.",
        )

    def _build_result_card(self) -> None:
        c = self.palette
        _card, inner = self._resolver_card()

        header = self._resolver_header(inner, "02 / RESULT")
        self.kind_badge = ctk.CTkLabel(
            header,
            text="NO RESULT",
            font=ctk.CTkFont(family=FONT_MONO, size=9, weight="bold"),
            text_color=c["text_muted"],
            fg_color="transparent",
            corner_radius=0,
            height=22,
            width=136,
        )
        self.kind_badge.pack(side="right")

        preview = ctk.CTkFrame(inner, fg_color="transparent")
        preview.pack(fill="x", pady=(12, 2))
        self.ext_tile = tk.Canvas(
            preview,
            width=50,
            height=50,
            bg=c["bg"],
            highlightthickness=0,
            bd=0,
        )
        self.ext_tile.pack(side="left", padx=(0, 14))
        preview_text = ctk.CTkFrame(preview, fg_color="transparent")
        preview_text.pack(side="left", fill="x", expand=True)
        self.preview_name = ctk.CTkLabel(
            preview_text,
            text="No file resolved yet",
            font=ctk.CTkFont(family=FONT_DISPLAY, size=22, weight="bold"),
            text_color=c["text"],
            anchor="w",
            justify="left",
            wraplength=700,
        )
        self.preview_name.pack(fill="x")
        self.preview_meta = ctk.CTkLabel(
            preview_text,
            text="Paste a share link or direct file link to inspect the server reply.",
            font=ctk.CTkFont(family=FONT_MONO, size=9),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=700,
        )
        self.preview_meta.pack(fill="x", pady=(4, 0))

        ctk.CTkFrame(inner, height=1, fg_color=c["rule_soft"], corner_radius=0).pack(
            fill="x", pady=(10, 0)
        )
        details = ctk.CTkFrame(inner, fg_color="transparent")
        details.pack(fill="x", pady=(8, 0))
        details.grid_columnconfigure(1, weight=1)
        details.grid_columnconfigure(3, weight=1)
        self._details_grid = details

        label_font = ctk.CTkFont(family=FONT_MONO, size=8, weight="bold")
        value_font = ctk.CTkFont(family=FONT_DISPLAY, size=14, weight="bold")
        mono_value_font = ctk.CTkFont(family=FONT_DISPLAY, size=17, weight="bold")
        soft_value_font = ctk.CTkFont(family=FONT_UI, size=11)
        mono_soft_font = ctk.CTkFont(family=FONT_MONO, size=10)

        def field_label(text: str, row: int, column: int) -> ctk.CTkLabel:
            label = ctk.CTkLabel(
                details,
                text=text,
                font=label_font,
                text_color=c["text_dim"],
                anchor="w",
                width=116,
            )
            label.grid(row=row, column=column, sticky="w", padx=(0, 8), pady=5)
            return label

        def value_label(row: int, column: int, font: ctk.CTkFont, right_pad: int) -> ctk.CTkLabel:
            label = ctk.CTkLabel(
                details,
                text="—",
                font=font,
                text_color=c["text"],
                anchor="w",
                justify="left",
                wraplength=350,
            )
            label.grid(
                row=row,
                column=column,
                sticky="ew",
                padx=(0, right_pad),
                pady=5,
            )
            return label

        field_label("FILENAME", 0, 0)
        self.filename_value = value_label(0, 1, value_font, 14)
        field_label("FILE SIZE", 0, 2)
        self.size_value = value_label(0, 3, mono_value_font, 0)
        self.size_value.configure(text_color=c["accent_text"])

        field_label("HOST", 1, 0)
        self.host_value = value_label(1, 1, soft_value_font, 14)
        field_label("DOWNLOAD STATUS", 1, 2)
        self.download_value = value_label(1, 3, mono_soft_font, 0)

        field_label("RESPONSE STATUS", 2, 0)
        self.status_value = value_label(2, 1, mono_value_font, 14)
        field_label("CONTENT TYPE", 2, 2)
        self.ctype_value = value_label(2, 3, mono_soft_font, 0)

        ctk.CTkLabel(
            details,
            text="FINAL URL",
            font=label_font,
            text_color=c["text_dim"],
            anchor="w",
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(12, 3))

        self.url_box = ctk.CTkTextbox(
            details,
            height=62,
            corner_radius=4,
            border_width=1,
            border_color=c["border"],
            fg_color=c["terminal_bg"],
            text_color=c["terminal_dim"],
            scrollbar_button_color=c["border_strong"],
            scrollbar_button_hover_color=c["text_muted"],
            font=ctk.CTkFont(family=FONT_MONO, size=10),
            wrap="char",
            activate_scrollbars=True,
        )
        self.url_box.grid(row=4, column=0, columnspan=4, sticky="ew")
        self.url_box.insert("1.0", "No link resolved yet.")
        self.url_box.configure(state="disabled")

        self.link_note = ctk.CTkLabel(
            details,
            text="",
            font=ctk.CTkFont(family=FONT_UI, size=10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.link_note.grid(row=5, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        self.link_note.grid_remove()

        actions = ctk.CTkFrame(details, fg_color="transparent")
        actions.grid(row=6, column=0, columnspan=4, sticky="ew", pady=(10, 0))

        options_row = ctk.CTkFrame(actions, fg_color="transparent")
        options_row.pack(fill="x", pady=(0, 8))
        options_row.grid_columnconfigure(4, weight=1)
        opt_label_font = ctk.CTkFont(family=FONT_MONO, size=8, weight="bold")
        for col, text in ((0, "QUEUE MANAGER"), (2, "PRIORITY"), (4, "DESTINATION")):
            ctk.CTkLabel(
                options_row,
                text=text,
                font=opt_label_font,
                text_color=c["text_dim"],
                anchor="w",
            ).grid(row=0, column=col, sticky="w", pady=(0, 4), padx=(0 if col == 0 else 10, 0))
        # Seeded with safe defaults; the queue panel is created just after the
        # resolver page and these controls sync to its live settings on show.
        self.queue_manager_var = tk.StringVar(value=AUTO_MANAGER_LABEL)
        self.queue_manager_menu = self._resolver_option_menu(
            options_row,
            self.queue_manager_var,
            [AUTO_MANAGER_LABEL] + [manager_display_name(key) for key in MANAGER_ORDER],
            self._on_resolver_manager_choice,
            width=176,
        )
        self.queue_manager_menu.grid(row=1, column=0, sticky="w")
        self.queue_priority_var = tk.StringVar(value="Normal")
        self.queue_priority_menu = self._resolver_option_menu(
            options_row,
            self.queue_priority_var,
            list(PRIORITY_ORDER),
            self._on_resolver_priority_choice,
            width=100,
        )
        self.queue_priority_menu.grid(row=1, column=2, sticky="w", padx=(10, 0))
        dest_box = ctk.CTkFrame(options_row, fg_color="transparent")
        dest_box.grid(row=1, column=4, columnspan=3, sticky="ew", padx=(10, 0))
        dest_box.grid_columnconfigure(0, weight=1)
        self.queue_destination_label = ctk.CTkLabel(
            dest_box,
            text="",
            font=ctk.CTkFont(family=FONT_MONO, size=9),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
        )
        self.queue_destination_label.grid(row=0, column=0, sticky="ew")
        self.queue_destination_button = ctk.CTkButton(
            dest_box,
            text="Change",
            width=68,
            height=29,
            corner_radius=RADIUS_CONTROL,
            border_width=1,
            border_color=c["rule"],
            fg_color="transparent",
            hover_color=c["panel_alt"],
            text_color=c["text"],
            font=ctk.CTkFont(family=FONT_UI, size=10, weight="bold"),
            command=self._choose_queue_destination,
        )
        self.queue_destination_button.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self._refresh_queue_destination_label()

        self.actions_note = ctk.CTkLabel(
            actions,
            text="FDM gets only the final URL, never cookies or tokens. Queue options apply to the next added download.",
            font=ctk.CTkFont(family=FONT_UI, size=10),
            text_color=c["text_muted"],
            anchor="w",
        )
        self.actions_note.pack(fill="x", pady=(0, 8))

        button_row = ctk.CTkFrame(actions, fg_color="transparent")
        button_row.pack(fill="x")

        self.add_to_queue_button = ctk.CTkButton(
            button_row,
            text="Add to queue",
            width=124,
            height=36,
            corner_radius=RADIUS_CONTROL,
            border_width=0,
            fg_color=c["accent"],
            hover_color=c["accent_hover"],
            text_color=c["on_accent"],
            text_color_disabled=c["text_dim"],
            font=ctk.CTkFont(family=FONT_UI, size=11, weight="bold"),
            command=self._add_to_queue,
        )
        self.add_to_queue_button.pack(side="right", padx=(8, 0))

        self.fdm_button = ctk.CTkButton(
            button_row,
            text="Open in FDM",
            width=124,
            height=36,
            corner_radius=RADIUS_CONTROL,
            border_width=1,
            border_color=c["accent"],
            fg_color="transparent",
            hover_color=c["accent_soft"],
            text_color=c["accent_text"],
            text_color_disabled=c["text_dim"],
            font=ctk.CTkFont(family=FONT_UI, size=11, weight="bold"),
            command=self._open_fdm,
        )
        self.fdm_button.pack(side="right", padx=(8, 0))

        self.copy_button = ctk.CTkButton(
            button_row,
            text="Copy URL",
            width=102,
            height=36,
            corner_radius=RADIUS_CONTROL,
            border_width=1,
            border_color=c["rule"],
            fg_color="transparent",
            hover_color=c["panel_alt"],
            text_color=c["text"],
            text_color_disabled=c["text_dim"],
            font=ctk.CTkFont(family=FONT_UI, size=11, weight="bold"),
            command=self._copy_url,
        )
        self.copy_button.pack(side="right", padx=(8, 0))

        self.browser_button = ctk.CTkButton(
            button_row,
            text="Open in browser",
            width=136,
            height=36,
            corner_radius=RADIUS_CONTROL,
            border_width=1,
            border_color=c["rule"],
            fg_color="transparent",
            hover_color=c["panel_alt"],
            text_color=c["text"],
            text_color_disabled=c["text_dim"],
            font=ctk.CTkFont(family=FONT_UI, size=11, weight="bold"),
            command=self._open_in_browser,
        )
        self.browser_button.pack(side="right", padx=(8, 0))
        self._draw_ext_tile(None)

    def _build_activity_card(self) -> None:
        c = self.palette
        _card, inner = self._resolver_card(bottom_pad=0)

        header = self._resolver_header(inner, "03 / ACTIVITY")
        self.open_log_button = ctk.CTkButton(
            header,
            text="Open log folder",
            width=118,
            height=26,
            corner_radius=4,
            border_width=1,
            border_color=c["border"],
            fg_color="transparent",
            hover_color=c["panel_alt"],
            text_color=c["text_muted"],
            font=ctk.CTkFont(family=FONT_UI, size=10),
            command=self._open_log_folder,
            state="normal" if self._log_dir is not None else "disabled",
        )
        self.open_log_button.pack(side="right")

        self.log_box = ctk.CTkTextbox(
            inner,
            height=92,
            corner_radius=4,
            border_width=1,
            border_color=c["border"],
            fg_color=c["terminal_bg"],
            text_color=c["terminal_text"],
            scrollbar_button_color=c["border_strong"],
            scrollbar_button_hover_color=c["text_muted"],
            font=ctk.CTkFont(family=FONT_MONO, size=10),
            wrap="word",
            activate_scrollbars=True,
        )
        self.log_box.pack(fill="x", pady=(8, 0))
        self.log_box.insert("1.0", "Activity will appear here.")
        self.log_box.configure(state="disabled")

        self.footer_label = ctk.CTkLabel(
            self.content,
            text=(
                "Cookies are read only for VikingFile, with your consent, and are sent only to "
                "VikingFile sites over HTTPS. The queue resolves links anonymously; tokens are "
                "never logged or sent to download managers."
            ),
            font=ctk.CTkFont(family=FONT_MONO, size=8),
            text_color=c["text_dim"],
            anchor="center",
            justify="center",
            wraplength=760,
        )
        self.footer_label.pack(fill="x", padx=28, pady=(12, 18))

    # ------------------------------------------------------------ presentation
    def _draw_ext_tile(self, result: ResolveResult | None) -> None:
        canvas = getattr(self, "ext_tile", None)
        if canvas is None:
            return
        c = self.palette
        try:
            if not canvas.winfo_exists():
                return
            canvas.configure(bg=c["bg"])
            canvas.delete("all")
            width, height = 50, 50
            canvas.create_line(2, height - 2, width - 2, height - 2, fill=c["accent"], width=2)
            ext = "—"
            ready = False
            if result is not None:
                ready = result.kind is ContentKind.FILE and result.state is ResolveState.READY
                if result.kind is ContentKind.FILE:
                    suffix = Path(result.filename or "").suffix.lstrip(".").upper()
                    ext = suffix[:4] if suffix else "FILE"
                elif result.kind is ContentKind.WEBPAGE:
                    ext = "HTML"
                else:
                    ext = "URL"
            canvas.create_text(
                width / 2,
                height / 2 - 2,
                text=ext,
                fill=c["accent_text"] if ready else c["text"] if result is None else c["text_muted"],
                font=(FONT_MONO, 13 if len(ext) <= 3 else 10, "bold"),
            )
        except Exception:
            log.debug("File tile could not be drawn", exc_info=True)

    def _update_preview(self, result: ResolveResult | None) -> None:
        if result is None:
            self.preview_name.configure(text="No file resolved yet")
            self.preview_meta.configure(
                text="Paste a share link or direct file link to inspect the server reply."
            )
            self._draw_ext_tile(None)
            return
        if result.filename:
            name = result.filename
        elif result.kind is ContentKind.WEBPAGE and result.state is ResolveState.NEEDS_ACTION:
            name = "Web page · browser step needed"
        else:
            name = "No file name returned"
        parts = [
            result.provider_name or result.host or "Unknown host",
            result.size_display or "size unknown",
            result.download_status,
        ]
        self.preview_name.configure(text=name)
        self.preview_meta.configure(text=" · ".join(str(part) for part in parts if part))
        self._draw_ext_tile(result)

    def _set_banner(
        self,
        tone: str,
        title: str,
        message: str,
        hint: str | None = None,
    ) -> None:
        c = self.palette
        tones = {
            "info": ("info_bg", "info_border", "info"),
            "success": ("success_bg", "success_border", "success"),
            "warning": ("warning_bg", "warning_border", "warning"),
            "error": ("error_bg", "error_border", "error"),
        }
        _background, _border, foreground = tones.get(tone, tones["info"])
        self._banner_tone = tone
        self._banner_state = (tone, title, message, hint)
        self.banner.configure(fg_color="transparent")
        self.banner_rule.configure(fg_color=c[foreground])
        self.banner_title.configure(text=title, text_color=c[foreground])
        self.banner_message.configure(text=message, text_color=c["text"])
        if hint:
            self.banner_hint.configure(text=hint, text_color=c["text_muted"])
            if not self.banner_hint.winfo_manager():
                self.banner_hint.pack(fill="x", pady=(5, 0))
        else:
            self.banner_hint.configure(text="")
            self.banner_hint.pack_forget()

    def _set_kind_badge(self, text: str, background_key: str, foreground_key: str) -> None:
        c = self.palette
        self._kind_badge_state = (text, background_key, foreground_key)
        _ = background_key
        self.kind_badge.configure(
            text=text,
            fg_color="transparent",
            text_color=c[foreground_key],
        )

    def _kind_badge_for(self, result: ResolveResult) -> tuple[str, str, str]:
        if result.kind is ContentKind.FILE and result.state is ResolveState.READY:
            return "ACTUAL FILE", "success_bg", "success"
        if result.kind is ContentKind.WEBPAGE:
            if result.state is ResolveState.FAILED:
                return "HTML WEB PAGE", "error_bg", "error"
            return "HTML WEB PAGE", "warning_bg", "warning"
        if result.state is ResolveState.NEEDS_ACTION:
            return "ACTION NEEDED", "warning_bg", "warning"
        if result.state is ResolveState.FAILED:
            return "OTHER RESPONSE", "error_bg", "error"
        return "OTHER RESPONSE", "panel_alt", "text_muted"

    def _set_url_box(self, text: str, *, muted: bool) -> None:
        c = self.palette
        self.url_box.configure(state="normal")
        self.url_box.delete("1.0", "end")
        self.url_box.insert("1.0", text)
        self.url_box.configure(
            text_color=c["terminal_dim"] if muted else c["terminal_text"],
            state="disabled",
        )
        self.url_box.yview_moveto(0.0)

    def _cancel_copy_feedback(self) -> None:
        if self._copy_feedback_job is not None:
            try:
                self.after_cancel(self._copy_feedback_job)
            except Exception:
                pass
            self._copy_feedback_job = None

    def _style_secondary_button(
        self, button: ctk.CTkButton, enabled: bool, *, text: str | None = None
    ) -> None:
        c = self.palette
        values = {
            "state": "normal" if enabled else "disabled",
            "fg_color": c["panel"] if enabled else c["panel_alt"],
            "hover_color": c["panel_alt"] if enabled else c["panel_alt"],
            "border_color": c["input_border"] if enabled else c["border"],
            "text_color": c["text"] if enabled else c["text_dim"],
            "text_color_disabled": c["text_dim"],
        }
        if text is not None:
            values["text"] = text
        button.configure(**values)

    def _set_action_buttons(
        self,
        copy_enabled: bool,
        fdm_enabled: bool,
        add_enabled: bool = False,
    ) -> None:
        c = self.palette
        self._cancel_copy_feedback()
        self._copy_enabled = bool(copy_enabled)
        self._fdm_enabled = bool(fdm_enabled)
        self._add_enabled = bool(add_enabled)
        self._style_secondary_button(self.copy_button, copy_enabled, text="Copy URL")
        self._style_secondary_button(self.browser_button, copy_enabled)
        if add_enabled:
            self.add_to_queue_button.configure(
                state="normal",
                fg_color=c["accent"],
                hover_color=c["accent_hover"],
                text_color=c["on_accent"],
                text_color_disabled=c["text_dim"],
            )
        else:
            self.add_to_queue_button.configure(
                state="disabled",
                fg_color=c["panel_alt"],
                hover_color=c["panel_alt"],
                text_color=c["text_dim"],
                text_color_disabled=c["text_dim"],
            )
        if fdm_enabled:
            self.fdm_button.configure(
                state="normal",
                fg_color=c["panel"],
                hover_color=c["panel_alt"],
                border_color=c["accent"],
                text_color=c["accent_text"],
                text_color_disabled=c["text_dim"],
            )
        else:
            self.fdm_button.configure(
                state="disabled",
                fg_color=c["panel_alt"],
                hover_color=c["panel_alt"],
                border_color=c["border"],
                text_color=c["text_dim"],
                text_color_disabled=c["text_dim"],
            )

    def _resolver_option_menu(
        self,
        parent: object,
        variable: tk.StringVar,
        values: list[str] | tuple[str, ...],
        command: object,
        *,
        width: int,
    ) -> ctk.CTkOptionMenu:
        c = self.palette
        return ctk.CTkOptionMenu(
            parent,
            values=list(values),
            variable=variable,
            command=command,
            width=width,
            height=30,
            corner_radius=4,
            fg_color=c["panel_alt"],
            button_color=c["menu_button"],
            button_hover_color=c["menu_hover"],
            text_color=c["text"],
            text_color_disabled=c["text_muted"],
            dropdown_fg_color=c["dropdown"],
            dropdown_hover_color=c["dropdown_hover"],
            dropdown_text_color=c["text"],
            font=ctk.CTkFont(family=FONT_UI, size=10),
            dropdown_font=ctk.CTkFont(family=FONT_UI, size=10),
            dynamic_resizing=False,
        )

    @staticmethod
    def _shorten_queue_path(path: str, limit: int = 46) -> str:
        text = str(path)
        if len(text) <= limit:
            return text
        head = max(8, limit // 3)
        tail = max(12, limit - head - 1)
        return text[:head] + "…" + text[-tail:]

    def _refresh_queue_destination_label(self) -> None:
        label = getattr(self, "queue_destination_label", None)
        if label is None:
            return
        qp = getattr(self, "queue_panel", None)
        try:
            if qp is not None:
                path = str(qp.engine.settings.download_dir)
            else:
                path = str(default_download_dir())
        except Exception:
            path = ""
        try:
            label.configure(text=self._shorten_queue_path(path), text_color=self.palette["text_muted"])
        except Exception:
            pass

    def _sync_resolver_queue_options(self) -> None:
        qp = getattr(self, "queue_panel", None)
        if qp is None or not hasattr(self, "queue_manager_var"):
            return
        try:
            self.queue_manager_var.set(qp.default_manager_var.get())
            priority = getattr(qp, "default_priority_var", None)
            self.queue_priority_var.set(priority.get() if priority is not None else "Normal")
        except Exception:
            pass
        self._refresh_queue_destination_label()

    def _on_resolver_manager_choice(self, choice: str) -> None:
        if self.queue_manager_var.get() != choice:
            self.queue_manager_var.set(choice)
        try:
            self.queue_panel.default_manager_var.set(choice)
            self.queue_panel._on_default_manager_changed(choice)
        except Exception:
            log.exception("Could not update the queue manager from the resolver page")

    def _on_resolver_priority_choice(self, choice: str) -> None:
        if self.queue_priority_var.get() != choice:
            self.queue_priority_var.set(choice)
        try:
            self.queue_panel.default_priority_var.set(choice)
        except Exception:
            pass

    def _choose_queue_destination(self) -> None:
        try:
            current = self.queue_panel.engine.settings.download_dir
        except Exception:
            current = ""
        options: dict[str, object] = {
            "parent": self,
            "title": "Choose the queue download folder",
            "mustexist": False,
        }
        if current:
            try:
                if Path(current).exists():
                    options["initialdir"] = current
            except OSError:
                pass
        try:
            chosen = filedialog.askdirectory(**options)  # type: ignore[arg-type]
        except Exception:
            chosen = ""
        if not chosen:
            return
        error = self.queue_panel.set_destination(chosen)
        if error:
            label = getattr(self, "queue_destination_label", None)
            if label is not None:
                try:
                    label.configure(text="Folder not accepted", text_color=self.palette["error_fg"])
                except Exception:
                    pass
            return
        self._refresh_queue_destination_label()

    def _add_to_queue(self) -> None:
        if self._result is None or not self._add_enabled:
            return
        labels = {
            AUTO_MANAGER_LABEL: "auto",
            **{manager_display_name(key): key for key in MANAGER_ORDER},
        }
        manager_id = labels.get(self.queue_manager_var.get(), "auto")
        self.queue_panel._on_add_resolved(
            manager_id=manager_id,
            priority=self.queue_priority_var.get(),
        )
        self._show_tab("queue", focus_entry=False)

    def _add_batch_links(self, urls: list[str]) -> tuple[list[str], str]:
        """Add selected Batch Inspector links and return the URLs that were added."""
        panel = getattr(self, "queue_panel", None)
        if panel is None:
            return [], "The download queue is not ready."
        selected_manager = panel._selected_add_manager()
        priority = panel.default_priority_var.get()
        try:
            report = panel.engine.add_links_with_report(
                list(urls), manager_id=selected_manager, priority=priority
            )
        except Exception as exc:
            message = str(getattr(exc, "message", "") or "Could not add the selected links to the queue.")
            hint = str(getattr(exc, "hint", "") or "")
            return [], message + ((" " + hint) if hint else "")
        added = report.added
        if not added:
            if report.skipped_count:
                detail = report.skipped[0].message if report.skipped else ""
                message = f"No links were added: {report.skipped_count} duplicate(s) skipped."
                if detail:
                    message += " " + detail
                return [], message
            return [], "No links were added to the queue."
        try:
            panel._row_signature = None
            panel.poll(force=True)
            panel._update_routing_hint()
        except Exception:
            log.debug("Queue panel refresh after a batch add failed", exc_info=True)
        if selected_manager == AUTO_MANAGER:
            names: list[str] = []
            for item in added:
                name = manager_display_name(item.manager_id)
                if name not in names:
                    names.append(name)
            message = (
                f"Added {len(added)} link(s) to the queue with auto routing: "
                f"{', '.join(names) or 'aria2c'}."
            )
        else:
            message = f"Added {len(added)} link(s) to the queue."
        if report.skipped_count:
            message += f" {report.skipped_count} duplicate(s) skipped."
        elif len(added) < len(urls):
            message += " The queue limit stopped some links."
        if report.flagged_count:
            message += f" {report.flagged_count} possible previous file match(es) noted."
        try:
            panel._set_add_status(message, "ok")
        except Exception:
            pass
        log.info("Batch inspector added %d link(s) to the queue.", len(added))
        return [item.original_url for item in added], message + " Open Download Queue to view them."

    def _clear_result(self) -> None:
        self._result = None
        self.filename_value.configure(text="—")
        self.size_value.configure(text="—")
        self.host_value.configure(text="—")
        self.download_value.configure(text="—")
        self.status_value.configure(text="—")
        self.ctype_value.configure(text="—")
        self._set_url_box("No link resolved yet.", muted=True)
        self.link_note.configure(text="")
        self.link_note.grid_remove()
        self._set_kind_badge("NO RESULT", "panel_alt", "text_muted")
        self._update_preview(None)
        self._set_action_buttons(False, False, False)
        if hasattr(self, "benchmark_panel"):
            self.benchmark_panel.on_resolved(None)
        if hasattr(self, "queue_panel"):
            self.queue_panel.on_resolved(None)

    def _set_result_fields(
        self, result: ResolveResult, extra_notes: tuple[str, ...] = ()
    ) -> None:
        if result.filename:
            filename = result.filename
        elif result.kind is ContentKind.WEBPAGE and result.state is ResolveState.NEEDS_ACTION:
            filename = "Not a file (web page)"
        else:
            filename = "Not available"
        self.filename_value.configure(text=filename)
        self.size_value.configure(text=result.size_display or "Not available")
        host_name = result.host or "Unknown host"
        host_text = (
            f"{result.provider_name} · {host_name}" if result.provider_name else host_name
        )
        self.host_value.configure(text=host_text)
        self.download_value.configure(text=result.download_status)
        self.status_value.configure(text=result.status_text or "No status")
        self.ctype_value.configure(text=result.content_type or "Not provided")
        self._set_url_box(result.final_url or "No URL", muted=not bool(result.final_url))
        self._update_preview(result)

        note_parts: list[str] = []
        if result.state is ResolveState.READY and result.hint:
            note_parts.append(result.hint.strip())
        for part in (*result.notes, *extra_notes):
            cleaned = (part or "").strip()
            if cleaned and cleaned not in note_parts:
                note_parts.append(cleaned)
        note = " ".join(note_parts)
        if note:
            self.link_note.configure(text=note)
            self.link_note.grid()
        else:
            self.link_note.configure(text="")
            self.link_note.grid_remove()

    # ----------------------------------------------------------- window events
    def _on_window_configure(self, event: tk.Event) -> None:
        if event.widget is not self:
            return
        width = int(event.width)
        if abs(width - self._last_wrap_width) < 6:
            return
        self._last_wrap_width = width
        content_w = max(640, width - self.SIDEBAR_WIDTH)
        content_wrap = max(280, content_w - 130)
        for label in (
            getattr(self, "banner_title", None),
            getattr(self, "banner_message", None),
            getattr(self, "banner_hint", None),
            getattr(self, "link_note", None),
        ):
            if label is not None:
                try:
                    label.configure(wraplength=content_wrap)
                except Exception:
                    pass
        for label in (
            getattr(self, "clipboard_notice_link", None),
            getattr(self, "clipboard_notice_hint", None),
        ):
            if label is not None:
                try:
                    label.configure(wraplength=max(280, content_w - 260))
                except Exception:
                    pass
        for label, extra in (
            (getattr(self, "session_info", None), 110),
            (getattr(self, "footer_label", None), 140),
            (getattr(self, "preview_name", None), 220),
            (getattr(self, "preview_meta", None), 220),
        ):
            if label is not None:
                try:
                    label.configure(wraplength=max(260, content_w - extra))
                except Exception:
                    pass
        value_wrap = max(150, int((content_w - 180) / 2))
        for label in (
            getattr(self, "filename_value", None),
            getattr(self, "size_value", None),
            getattr(self, "host_value", None),
            getattr(self, "download_value", None),
            getattr(self, "status_value", None),
            getattr(self, "ctype_value", None),
        ):
            if label is not None:
                try:
                    label.configure(wraplength=value_wrap)
                except Exception:
                    pass
        for panel_name in ("benchmark_panel", "queue_panel", "overview_panel"):
            panel = getattr(self, panel_name, None)
            if panel is not None:
                try:
                    panel.on_resize(content_w)
                except Exception:
                    pass
        for page_name in (
            "managers_panel",
            "hosts_panel",
            "history_panel",
            "analytics_panel",
            "batch_inspector_panel",
            "download_tools_panel",
            "settings_panel",
        ):
            page = getattr(self, page_name, None)
            if page is not None:
                try:
                    page.on_resize(content_w)
                except Exception:
                    pass

    def _on_app_focus_in(self, _event: tk.Event | None = None) -> None:
        # After a verification page opened in the browser, the next return to
        # this window puts the cursor in the link box, ready for the final link.
        if not self._focus_entry_on_return:
            return
        self._focus_entry_on_return = False
        if not self._resolving:
            self.after_idle(self._focus_entry_for_paste)

    def _focus_entry_for_paste(self) -> None:
        if self._closing or self._resolving:
            return
        if self._active_tab != "resolver":
            self._show_tab("resolver", focus_entry=False)
        self.url_entry.focus_set()
        self.url_entry.select_range(0, "end")

    def _on_entry_return(self, _event: tk.Event | None = None) -> str:
        if not self._resolving:
            self._start_resolve()
        return "break"

    def _poll_logs(self) -> None:
        if self._closing:
            return
        lines: list[str] = []
        try:
            while len(lines) < 60:
                lines.append(self._log_queue.get_nowait())
        except queue.Empty:
            pass
        if lines:
            self.log_box.configure(state="normal")
            if not self._log_has_content:
                self.log_box.delete("1.0", "end")
            else:
                self.log_box.insert("end", "\n")
            self.log_box.insert("end", "\n".join(lines))
            self._log_has_content = True
            content = self.log_box.get("1.0", "end-1c").splitlines()
            if len(content) > 260:
                self.log_box.delete("1.0", "end")
                self.log_box.insert("1.0", "\n".join(content[-260:]))
            self.log_box.configure(state="disabled")
            self.log_box.see("end")

        # Results arrive through a queue, so the worker thread never calls Tk.
        while True:
            try:
                result, error, warnings = self._completion_queue.get_nowait()
            except queue.Empty:
                break
            self._finish_resolve(result, error, warnings)

        if hasattr(self, "benchmark_panel"):
            try:
                self.benchmark_panel.poll()
            except Exception:
                log.exception("Benchmark panel update failed")
        if hasattr(self, "queue_panel"):
            try:
                self.queue_panel.poll()
            except Exception:
                log.exception("Queue panel update failed")
        if hasattr(self, "overview_panel"):
            try:
                self.overview_panel.poll()
            except Exception:
                log.exception("Overview panel update failed")
        for page_name in (
            "managers_panel",
            "history_panel",
            "analytics_panel",
            "batch_inspector_panel",
            "download_tools_panel",
        ):
            page = getattr(self, page_name, None)
            if page is not None:
                try:
                    page.poll()
                except Exception:
                    log.exception("Reference page update failed")
        now = time.monotonic()
        if now - self._last_topbar_update >= 0.35:
            self._last_topbar_update = now
            self._update_topbar_status()

        try:
            self._log_poll_job = self.after(100, self._poll_logs)
        except (RuntimeError, tk.TclError):
            self._log_poll_job = None

    def _on_close(self) -> None:
        self._closing = True
        self._clipboard_enabled = False
        self._cancel_clipboard_poll()
        self._clipboard_last_digest = None
        self._clipboard_pending = None
        for job in list(self._nav_anim_jobs.values()):
            try:
                self.after_cancel(job)
            except Exception:
                pass
        self._nav_anim_jobs.clear()
        if hasattr(self, "queue_panel"):
            try:
                self.queue_panel.shutdown()
            except Exception:
                pass
        if hasattr(self, "benchmark_panel"):
            try:
                self.benchmark_panel.shutdown()
            except Exception:
                pass
        if hasattr(self, "batch_inspector_panel"):
            try:
                self.batch_inspector_panel.shutdown()
            except Exception:
                pass
        if self._log_poll_job is not None:
            try:
                self.after_cancel(self._log_poll_job)
            except Exception:
                pass
        close_logging()
        self.destroy()

    # ------------------------------------------------------- clipboard monitor
    def _build_clipboard_notice(self) -> None:
        c = self.palette
        notice = ctk.CTkFrame(self.main_host, fg_color=c["panel_alt"], corner_radius=0)
        self.clipboard_notice = notice
        notice.grid(row=1, column=0, sticky="ew")
        notice.grid_columnconfigure(1, weight=1)
        self.clipboard_notice_rule = ctk.CTkFrame(
            notice, width=3, fg_color=c["accent"], corner_radius=0
        )
        self.clipboard_notice_rule.grid(row=0, column=0, sticky="ns")
        text_box = ctk.CTkFrame(notice, fg_color="transparent")
        text_box.grid(row=0, column=1, sticky="ew", padx=(14, 8), pady=(8, 7))
        self.clipboard_notice_title = ctk.CTkLabel(
            text_box,
            text="",
            font=ctk.CTkFont(family=FONT_DISPLAY, size=13, weight="bold"),
            text_color=c["accent_text"],
            anchor="w",
            justify="left",
        )
        self.clipboard_notice_title.pack(fill="x")
        self.clipboard_notice_link = ctk.CTkLabel(
            text_box,
            text="",
            font=ctk.CTkFont(family=FONT_MONO, size=10),
            text_color=c["text"],
            anchor="w",
            justify="left",
            wraplength=760,
        )
        self.clipboard_notice_link.pack(fill="x", pady=(2, 0))
        self.clipboard_notice_hint = ctk.CTkLabel(
            text_box,
            text="",
            font=ctk.CTkFont(family=FONT_UI, size=10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=760,
        )
        self.clipboard_notice_hint.pack(fill="x", pady=(1, 0))
        actions = ctk.CTkFrame(notice, fg_color="transparent")
        actions.grid(row=0, column=2, sticky="e", padx=(8, 20), pady=(8, 7))
        self.clipboard_resolve_button = primary_button(
            actions, c, "Resolve link", self._resolve_clipboard_link, width=112, height=30
        )
        self.clipboard_resolve_button.pack(side="left")
        self.clipboard_ignore_button = secondary_button(
            actions, c, "Ignore", self._ignore_clipboard_link, width=74, height=30
        )
        self.clipboard_ignore_button.pack(side="left", padx=(8, 0))
        ctk.CTkFrame(notice, height=1, fg_color=c["rule"], corner_radius=0).grid(
            row=1, column=0, columnspan=3, sticky="ew"
        )
        notice.grid_remove()

    def _read_clipboard_text(self) -> str | None:
        """Return clipboard text, or None when the clipboard holds no text."""
        try:
            return str(self.clipboard_get())
        except Exception:
            return None

    def _start_clipboard_baseline(self) -> None:
        """Start polling without a notice for what is already on the clipboard."""
        if not self._clipboard_enabled or self._closing:
            return
        raw = self._read_clipboard_text()
        self._clipboard_last_digest = clipboard_fingerprint(raw) if raw is not None else None
        try:
            if self._clipboard_poll_job is None:
                self._clipboard_poll_job = self.after(
                    self.CLIPBOARD_POLL_MS, self._poll_clipboard
                )
        except (RuntimeError, tk.TclError):
            self._clipboard_poll_job = None

    def _cancel_clipboard_poll(self) -> None:
        job = getattr(self, "_clipboard_poll_job", None)
        self._clipboard_poll_job = None
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass

    def set_clipboard_monitoring(self, enabled: bool) -> None:
        """Turn optional clipboard monitoring on or off and save the choice."""
        target = bool(enabled)
        self._clipboard_enabled = target
        self._cancel_clipboard_poll()
        self._clipboard_ignored_url = ""
        self._dismiss_clipboard_notice()
        if target:
            self._clipboard_last_digest = None
            self._start_clipboard_baseline()
            log.info("Clipboard monitoring turned on.")
        else:
            self._clipboard_last_digest = None
            log.info("Clipboard monitoring turned off.")
        try:
            save_prefs(
                self._theme, self._accent, clipboard_monitor=self._clipboard_enabled
            )
        except Exception:
            log.debug("Clipboard monitoring preference could not be saved.", exc_info=True)
        panel = getattr(self, "settings_panel", None)
        update = getattr(panel, "_update_clipboard_status", None)
        if callable(update):
            try:
                update()
            except Exception:
                pass

    def _poll_clipboard(self) -> None:
        job = self._clipboard_poll_job
        self._clipboard_poll_job = None
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        if self._closing or not self._clipboard_enabled:
            return
        self._check_clipboard_text(self._read_clipboard_text())
        if self._closing or not self._clipboard_enabled:
            return
        try:
            self._clipboard_poll_job = self.after(
                self.CLIPBOARD_POLL_MS, self._poll_clipboard
            )
        except (RuntimeError, tk.TclError):
            self._clipboard_poll_job = None

    def _check_clipboard_text(self, raw: str | None) -> None:
        """Inspect one clipboard snapshot. Only a single supported link is used."""
        if self._closing or not self._clipboard_enabled:
            return
        # An unreadable snapshot is treated as "no change": keep the notice,
        # the Ignore choice and the last fingerprint.
        if not isinstance(raw, str):
            return
        digest = clipboard_fingerprint(raw)
        if self._clipboard_last_digest is None:
            # First readable snapshot after enabling is a silent baseline.
            self._clipboard_last_digest = digest
            return
        if digest == self._clipboard_last_digest:
            return
        self._clipboard_last_digest = digest
        link = detect_clipboard_link(raw) if raw else None
        if link is None:
            self._clipboard_ignored_url = ""
            self._dismiss_clipboard_notice()
            return
        if link.url == self._clipboard_ignored_url:
            return
        self._clipboard_ignored_url = ""
        if self._clipboard_pending is not None and self._clipboard_pending.url == link.url:
            return
        self._show_clipboard_notice(link)
        log.info("Clipboard link detected: %s", link.display)

    def _show_clipboard_notice(self, link: ClipboardLink) -> None:
        notice = getattr(self, "clipboard_notice", None)
        if notice is None:
            return
        c = self.palette
        self._clipboard_pending = link
        try:
            self.clipboard_notice_title.configure(
                text="Link copied to clipboard", text_color=c["accent_text"]
            )
            self.clipboard_notice_link.configure(
                text=f"{link.provider_name} · {link.display}", text_color=c["text"]
            )
            self.clipboard_notice_hint.configure(
                text=(
                    "Choose Resolve link to open it in Link Resolver, or Ignore. "
                    "Nothing is queued or downloaded without your click."
                ),
                text_color=c["text_muted"],
            )
            notice.grid()
        except Exception:
            log.debug("Clipboard notice could not be shown", exc_info=True)

    def _dismiss_clipboard_notice(self) -> None:
        self._clipboard_pending = None
        notice = getattr(self, "clipboard_notice", None)
        if notice is not None:
            try:
                notice.grid_remove()
            except Exception:
                pass

    def _resolve_clipboard_link(self) -> None:
        link = self._clipboard_pending
        if link is None:
            return
        if self._resolving:
            # Keep the notice and the current resolve untouched so the new
            # link is not paired with the result of the link already running.
            try:
                self.clipboard_notice_hint.configure(
                    text=(
                        "A resolve is already running. Select Resolve link on the "
                        "notice again when it finishes."
                    ),
                    text_color=self.palette["text_muted"],
                )
            except Exception:
                pass
            return
        self._dismiss_clipboard_notice()
        self.url_var.set(link.url)
        self._show_tab("resolver", focus_entry=False)
        log.info("Clipboard link opened in Link Resolver: %s", link.display)
        self._start_resolve()

    def _ignore_clipboard_link(self) -> None:
        link = self._clipboard_pending
        if link is not None:
            self._clipboard_ignored_url = link.url
        self._dismiss_clipboard_notice()

    # ------------------------------------------------------------ user actions
    def _sync_session_controls(self) -> None:
        enabled = (not self._resolving) and bool(self.session_var.get())
        self.browser_menu.configure(state="normal" if enabled else "disabled")

    def _on_session_toggle(self) -> None:
        if not self.session_var.get():
            if self._consent_scope is not None:
                log.info("Browser sign-in option turned off by user; consent cleared.")
            self._consent_scope = None
        self._sync_session_controls()

    def _on_browser_change(self, _choice: str | None = None) -> None:
        preference = self._browser_map.get(self.browser_var.get(), "Auto")
        if self._consent_scope is not None and self._consent_scope != preference:
            log.info("Browser choice changed; sign-in consent will be requested again.")
            self._consent_scope = None

    def _ask_consent(self) -> bool:
        preference = self._browser_map.get(self.browser_var.get(), "Auto")
        if preference == "Auto":
            source = "the first installed browser that has VikingFile cookies"
        else:
            source = preference
        message = (
            "Allow browser sign-in access?\n\n"
            "The app will read only VikingFile cookies for vikingfile.com, "
            "vik1ngfile.site, and vik1ngf1le.online from "
            f"{source} on this PC.\n\n"
            "It sends those cookies only to VikingFile sites over HTTPS. It does "
            "not save them, show them, or share them with any other service.\n\n"
            "You can untick the browser sign-in option at any time to stop using them."
        )
        return bool(
            messagebox.askyesno(
                "Allow browser sign-in access?",
                message,
                icon="warning",
                default=messagebox.NO,
                parent=self,
            )
        )

    def _set_busy(self, busy: bool) -> None:
        c = self.palette
        self._resolving = busy
        self.resolve_button.configure(
            state="disabled" if busy else "normal",
            text="Resolving..." if busy else "Resolve link",
        )
        self.url_entry.configure(state="disabled" if busy else "normal")
        self.session_checkbox.configure(state="disabled" if busy else "normal")
        self._sync_session_controls()
        try:
            if busy:
                if not self.resolve_progress.winfo_manager():
                    self.resolve_progress.pack(
                        fill="x", pady=(10, 0), before=self.input_options
                    )
                self.resolve_progress.start()
                self.host_detect_label.configure(
                    text="RESOLVING · CHECKING REPLY", text_color=c["accent_text"]
                )
            else:
                self.resolve_progress.stop()
                if self.resolve_progress.winfo_manager():
                    self.resolve_progress.pack_forget()
                self._update_host_detection()
        except Exception:
            pass

    @staticmethod
    def _link_is_vikingfile(raw: str) -> bool:
        try:
            from .providers import detect_provider

            provider = detect_provider(normalize_url(raw))
        except (ResolverError, ValueError):
            return False
        return provider is not None and provider.id == "vikingfile"

    def _start_resolve(self) -> None:
        if self._resolving:
            return
        self._focus_entry_on_return = False
        raw = self.url_var.get()
        if not raw or not raw.strip():
            self._clear_result()
            self._set_banner(
                "error",
                "Paste a link first",
                "The link box is empty.",
                "Paste a share link from a supported host or a direct file link.",
            )
            log.warning("Resolve requested with an empty link.")
            self.url_entry.focus_set()
            return

        use_session = bool(self.session_var.get())
        if use_session and not self._link_is_vikingfile(raw):
            # Browser sign-in is VikingFile-only. Do not read any browser data
            # when the link is for another provider or an unsupported site.
            use_session = False
            log.info("Browser sign-in skipped: the link is not a VikingFile link.")
        preference = self._browser_map.get(self.browser_var.get(), "Auto")
        if use_session and self._consent_scope != preference:
            if self._ask_consent():
                self._consent_scope = preference
                log.info(
                    "Browser session consent granted by user (browser choice: %s).",
                    preference,
                )
            else:
                self._clear_result()
                log.info("Browser session consent declined; no cookies were read.")
                self._set_banner(
                    "info",
                    "Browser sign-in not allowed",
                    "Nothing was read from your browser.",
                    "Untick “Use my VikingFile sign-in from a browser” to resolve "
                    "without sign-in, or select Resolve link to be asked again.",
                )
                return

        self._set_busy(True)
        self._clear_result()
        self._set_banner(
            "info",
            "Resolving link...",
            "Following redirects and checking the server reply.",
            None,
        )
        log.info(
            "Resolve requested (browser sign-in requested: %s).",
            "yes" if use_session else "no",
        )
        threading.Thread(
            target=self._resolve_worker,
            args=(raw, use_session, preference),
            daemon=True,
            name="download-link-resolve",
        ).start()

    def _resolve_worker(self, raw: str, use_session: bool, preference: str) -> None:
        warnings: list[str] = []
        cookie_jar = None
        session_label: str | None = None

        if use_session and not self._link_is_vikingfile(raw):
            use_session = False
            log.info("Browser sign-in skipped in worker: the link is not a VikingFile link.")

        if use_session:
            try:
                session = load_session(preference)
            except SessionError as exc:
                warnings.append(str(exc))
                log.warning("Resolving without browser sign-in: %s", exc)
            except Exception:
                log.exception("Unexpected browser session error")
                warnings.append(
                    "The browser session could not be read because of an unexpected "
                    "error. Resolve without browser sign-in if this keeps happening."
                )
            else:
                cookie_jar = session.jar()
                session_label = session.label
                log.info(
                    "Loaded %d VikingFile cookie(s) from %s.",
                    len(session.cookies),
                    session.label,
                )
                for warning in session.warnings:
                    log.warning("%s", warning)

        try:
            resolver = Resolver(
                ResolveOptions(cookie_jar=cookie_jar, session_label=session_label)
            )
            result = resolver.resolve(raw)
        except ResolverError as exc:
            self._completion_queue.put((None, exc, tuple(warnings)))
            return
        except Exception:
            log.exception("Unexpected resolver error")
            wrapped = ResolverError(
                "Something went wrong while resolving the link.",
                hint=(
                    "Try again. If the problem continues, open the log folder for details."
                ),
                code="unexpected",
            )
            self._completion_queue.put((None, wrapped, tuple(warnings)))
            return

        self._completion_queue.put((result, None, tuple(warnings)))

    def _finish_resolve(
        self,
        result: ResolveResult | None,
        error: ResolverError | None,
        warnings: tuple[str, ...],
    ) -> None:
        if self._closing or not self.winfo_exists():
            return
        self._set_busy(False)

        if error is not None or result is None:
            self._clear_result()
            self._set_kind_badge("FAILED", "error_bg", "error")
            hint = error.hint if error is not None else None
            if warnings:
                hint = ((hint + " ") if hint else "") + warnings[0]
            self._set_banner(
                "error",
                "Could not resolve this link",
                error.message if error is not None else "The resolver did not return a result.",
                hint,
            )
            return

        self._result = result
        badge_text, badge_background, badge_foreground = self._kind_badge_for(result)
        self._set_kind_badge(badge_text, badge_background, badge_foreground)
        self._set_result_fields(
            result, warnings if result.state is ResolveState.READY else ()
        )

        hint = result.hint
        if result.state is not ResolveState.READY and warnings:
            hint = ((hint + " ") if hint else "") + "Browser session not used: " + warnings[0]

        if result.state is ResolveState.READY:
            self._set_banner("success", "Download link ready", result.message, None)
        elif result.state is ResolveState.NEEDS_ACTION:
            self._set_banner("warning", "Action needed", result.message, hint)
        else:
            self._set_banner("error", "Link unavailable", result.message, hint)
        can_queue = bool(
            result.state is ResolveState.READY and result.final_url and result.can_copy
        )
        self._set_action_buttons(result.can_copy, result.can_open_fdm, can_queue)
        self.benchmark_panel.on_resolved(result)
        if hasattr(self, "queue_panel"):
            self.queue_panel.on_resolved(result)

    def _copy_url(self) -> None:
        if self._result is None or not self._result.can_copy:
            return
        c = self.palette
        url = self._result.final_url
        try:
            self.clipboard_clear()
            self.clipboard_append(url)
            # Flush Tk events so Windows keeps the copied text after the app closes.
            self.update()
        except tk.TclError as exc:
            log.warning("Clipboard copy failed: %s", type(exc).__name__)
            self._set_banner(
                "error",
                "Could not copy the URL",
                "The clipboard is not available right now.",
                "Select the URL in the Final URL box and press Ctrl+C.",
            )
            return

        log.info("Copied final URL to the clipboard: %s", redact_url(url))
        # Do not notify about a URL this app just copied itself, and close any
        # notice that is still showing for a different link.
        self._clipboard_ignored_url = ""
        self._clipboard_last_digest = clipboard_fingerprint(url)
        self._dismiss_clipboard_notice()
        self._cancel_copy_feedback()
        self.copy_button.configure(
            text="Copied!",
            fg_color=c["success_bg"],
            hover_color=c["success_bg"],
            border_color=c["success_border"],
            text_color=c["success"],
        )

        def reset_copy_button() -> None:
            self._copy_feedback_job = None
            if self._closing or self._result is None:
                return
            if self._result.can_copy:
                self._style_secondary_button(self.copy_button, True, text="Copy URL")

        try:
            self._copy_feedback_job = self.after(1600, reset_copy_button)
        except Exception:
            self._copy_feedback_job = None

    def _open_in_browser(self) -> None:
        if self._result is None or not self._result.can_copy:
            return
        result = self._result
        try:
            open_in_browser(result.final_url)
        except BrowserOpenError as exc:
            log.warning("Could not open link in browser: %s", exc.message)
            self._set_banner(
                "error",
                "Could not open your browser",
                exc.message,
                exc.hint,
            )
            return

        log.info(
            "Opened final URL in the default browser: %s",
            redact_url(result.final_url),
        )
        if result.state is ResolveState.NEEDS_ACTION:
            if result.vikingfile_page:
                message = "The verification page was sent to your default browser."
                hint = (
                    "Complete the step in the browser, copy the final download link, "
                    "return here to paste it into the link box, then select Resolve link. "
                    "If no browser window appeared, use Copy URL."
                )
            else:
                message = "The page was sent to your default browser."
                hint = (
                    "Finish the sign-in or download step in your browser. If the site "
                    "gives you a direct file link, copy it into the link box to check "
                    "it; otherwise download the file there. If no browser window "
                    "appeared, use Copy URL."
                )
        elif result.state is ResolveState.READY:
            message = "The final URL was sent to your default browser."
            hint = (
                "If the browser did not come to the front, check its window or "
                "taskbar. You can still use Copy URL or Open in FDM."
            )
        else:
            message = "The final URL was sent to your default browser."
            hint = "Inspect the page, or resolve the original link again in a moment."
        self._set_banner("info", "Sent to your browser", message, hint)
        self._focus_entry_on_return = (
            result.state is ResolveState.NEEDS_ACTION and result.vikingfile_page
        )

    def _open_fdm(self) -> None:
        if self._result is None or not self._result.can_open_fdm:
            return
        result = self._result
        try:
            exe = open_in_fdm(result.final_url)
        except FdmError as exc:
            log.warning("Free Download Manager error: %s", exc.message)
            self._set_banner(
                "error",
                "Could not open Free Download Manager",
                exc.message,
                exc.hint,
            )
            return

        log.info(
            "Asked Free Download Manager to add: %s",
            redact_url(result.final_url),
        )
        hint = (
            "FDM does not receive your browser cookies. If the server needs them, "
            "the download may fail."
            if result.used_cookies
            else None
        )
        self._set_banner(
            "success",
            "Sent to Free Download Manager",
            f"FDM should now show the add-download window for “{result.filename or 'the file'}”.",
            hint,
        )

    def _open_log_folder(self) -> None:
        if self._log_dir is None:
            return
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(self._log_dir))  # type: ignore[attr-defined]
            else:
                raise OSError("Opening folders is only supported on Windows.")
        except OSError as exc:
            log.warning("Could not open the log folder: %s", type(exc).__name__)
            self._set_banner(
                "error",
                "Could not open the log folder",
                "Windows could not open the log folder.",
                f"The folder is: {self._log_dir}",
            )


def run() -> int:
    """Create the window and run the Tk event loop."""
    try:
        app = App()
        app.mainloop()
        return 0
    except Exception:
        logging.getLogger(__name__).exception("Fatal UI error")
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror(
                __app_name__,
                "The app could not start. Open the log folder for details.",
            )
            root.destroy()
        except Exception:
            pass
        return 1
