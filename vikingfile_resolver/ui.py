"""CustomTkinter window for Universal Download Link Resolver.

The window layout, Link Resolver page, page wiring and user actions live here.
The navigation shell and top bar live in ``shell.py``; look, theme and accent
switching lives in ``appearance.py``. Resolving, queue, benchmark and handoff
logic are the same modules the rest of the app already uses.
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
from .appearance import AppearanceMixin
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
from .folders import add_folder_to_queue, folder_batch_links, folder_listing_text
from .info_panels import HistoryPanel, HostsPanel, ManagersPanel, SettingsPanel
from .logging_setup import close_logging, configure_logging
from .models import ContentKind, FolderListing, ResolveResult, ResolveState, ResolverError
from .analytics_panel import AnalyticsPanel
from .overview_panel import OverviewPanel
from .provider_loader import load_extensions
from .queue_display import AUTO_MANAGER_LABEL
from .queue_models import AUTO_MANAGER, MANAGER_ORDER, PRIORITY_ORDER, default_download_dir
from .queue_panel import QueuePanel
from .queue_store import QueueStore
from .resolver import ResolveOptions, Resolver, normalize_url, redact_url
from .shell import ShellMixin
from .tk_speedups import install_tk_speedups
from .ui_kit import ChangeGuard, glass_frame, primary_button, secondary_button, section_header
from .theme import (
    FONT_DISPLAY,
    FONT_MONO,
    FONT_UI,
    LOOK_LABELS,
    RADIUS_CONTROL,
    build_retint_map,
    load_prefs,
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
    surface_color,
)
from .updates import ReleaseEntry, UpdateCheck, check_for_update

log = logging.getLogger(__name__)

# Remove the nested idle flushes of the CustomTkinter 6.0.0 widget draws before
# any widget exists. This makes page builds, scrolling and theme switches
# several times faster; see tk_speedups.py.
install_tk_speedups()

def _asset_path(*parts: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base.joinpath("assets", *parts)


class App(AppearanceMixin, ShellMixin, ctk.CTk):
    """The main application window."""

    SIDEBAR_WIDTH = 226
    CLIPBOARD_POLL_MS = 700
    # Every page of the window. Only the active page (Overview) is built
    # before the window appears; the rest are built one at a time in idle time
    # after it paints, then mapped and filled in the same warm-up pass.
    PAGE_KEYS = (
        "overview",
        "resolver",
        "batch",
        "queue",
        "tools",
        "benchmark",
        "analytics",
        "managers",
        "hosts",
        "history",
        "settings",
    )
    # Idle warm-up: after the window appears and after a resize stops, build,
    # map and fill the hidden pages one step at a time so the first visit to a
    # page does not pay their cost on click. Light pages go first after a short
    # quiet spell; every other page needs a longer quiet spell.
    WARM_LIGHT_KEYS = ("history", "batch", "resolver")
    WARM_PAGE_KEYS = (
        "queue",
        "resolver",
        "history",
        "batch",
        "tools",
        "benchmark",
        "analytics",
        "managers",
        "hosts",
        "settings",
    )
    WARM_GAP_MS = 40
    WARM_RETRY_MS = 250
    WARM_IDLE_S = 0.7
    WARM_HEAVY_IDLE_S = 2.5
    WARM_RESIZE_QUIET_S = 0.6
    WARM_MIN_DELAY_S = 1.1

    def __init__(self) -> None:
        prefs = load_prefs()
        theme = normalize_theme(prefs.theme)
        accent = normalize_accent(prefs.accent if prefs.stored else "ember")
        look = normalize_look(prefs.look)
        if look != "classic":
            theme = look_mode(look)
            accent = look_accent(look)
        elif not prefs.stored:
            try:
                queue_theme = QueueStore().load_settings().theme
                if queue_theme in {"light", "dark"}:
                    theme = normalize_theme(queue_theme)
            except Exception:
                log.debug("Queue theme could not be read for the first start.", exc_info=True)
        self._look = look
        self._theme = theme
        self._accent = accent
        self._style = look_style(look)
        set_active_look(look)
        self.palette: dict[str, str] = look_palette(look) if look != "classic" else palette_for(theme, accent)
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
        self._resize_job: str | None = None
        self._page_resize_widths: dict[str, int] = {}
        self._log_has_content = False
        self._pending_log_lines: list[str] = []
        self._log_queue: "queue.Queue[str]" = queue.Queue()
        self._completion_queue: "queue.Queue[tuple[ResolveResult | None, ResolverError | None, tuple[str, ...]]]" = queue.Queue()

        self._active_tab = "overview"
        self._previous_tab: str | None = None
        self._pages: dict[str, object] = {}
        self._mapped_pages: set[str] = set()
        self._last_window_size: tuple[int, int] | None = None
        self._warm_job: str | None = None
        self._warm_ready_at = 0.0
        self._last_user_activity = 0.0
        self._last_resize_at = 0.0
        self._warm_content_key: str | None = None
        self._warm_skipped: set[str] = set()
        self._theme_pending: set[str] = set()
        self._hidden_rebuild_pending: set[str] = set()
        self._overview_rebuild_pending = False
        self._nav_canvases: dict[str, tk.Canvas] = {}
        self.tab_buttons: dict[str, object] = self._nav_canvases
        self._nav_hover: str | None = None
        self._nav_focus: str | None = None
        self._nav_progress: dict[str, float] = {}
        self._nav_anim_jobs: dict[str, str] = {}
        self._nav_guards: dict[str, ChangeGuard] = {}
        self._queue_unread = 0
        self._last_topbar_update = 0.0
        self._banner_state: tuple[str, str, str, str | None] = ("info", "", "", None)
        self._kind_badge_state: tuple[str, str, str] = ("NO RESULT", "panel_alt", "text_muted")
        self._copy_enabled = False
        self._fdm_enabled = False
        self._add_enabled = False
        self._topbar_dot: tk.Canvas | None = None
        self._nav_widths: dict[str, int] = {}
        self._look_labels: dict[str, str] = {label: key for key, label in LOOK_LABELS.items()}
        self._look_var: tk.StringVar | None = None
        self.look_menu: object | None = None
        self._clipboard_enabled = bool(prefs.clipboard_monitor)
        self._clipboard_poll_job: str | None = None
        self._clipboard_last_digest: str | None = None
        self._clipboard_pending: ClipboardLink | None = None
        self._clipboard_ignored_url = ""
        self._resolver_needs_rebuild = False
        self._resolver_palette_rebuild = False
        self._resolver_old_palette: dict[str, str] | None = None
        self._extensions_enabled = bool(prefs.load_extensions)
        self._updates_enabled = bool(prefs.check_updates)
        self.update_check: UpdateCheck | None = None
        self._update_checking = False
        self._update_ignored_tag = ""
        self._update_generation = 0
        self._update_queue: "queue.Queue[tuple[UpdateCheck, bool, int]]" = queue.Queue()

        self.title(__app_name__)
        self._set_app_identity()
        self._set_window_icon()
        self.minsize(1020, 680)

        self._log_setup = configure_logging(ui_queue=self._log_queue)
        self._log_dir = self._log_setup.log_dir
        log.info("%s %s starting", __app_name__, __version__)
        # Load opt-in provider extensions before the pages read the registry.
        self.extension_report = load_extensions(enabled=self._extensions_enabled)
        if self._extensions_enabled:
            log.info(
                "Provider extensions: %d provider(s) from %d file(s), %d problem(s)",
                len(self.extension_report.provider_ids),
                len(self.extension_report.loaded),
                len(self.extension_report.problems),
            )

        self._build_ui()
        # Bind the window resize handler to a private tag of this window only.
        # A plain bind on the toplevel also receives the <Configure> events of
        # every child widget, because the toplevel path is in each child's
        # bindtags. The tag keeps Python out of that event flood.
        resize_tag = f"ULRMainWindow{id(self)}"
        self.bind_class(resize_tag, "<Configure>", self._on_window_configure)
        self.bindtags((resize_tag,) + tuple(self.bindtags()))
        self.bind("<FocusIn>", self._on_app_focus_in, add="+")
        # Hidden pages stay mapped under the active page, so Tab must skip
        # their widgets. Text boxes keep their own Tab behaviour because
        # their class binding runs before this window binding.
        self.bind("<Tab>", lambda event: self._on_tab_key(event, 1), add="+")
        self.bind("<Shift-Tab>", lambda event: self._on_tab_key(event, -1), add="+")
        for sequence in ("<KeyPress>", "<ButtonPress>", "<MouseWheel>"):
            try:
                self.bind(sequence, self._note_user_activity, add="+")
            except tk.TclError:
                pass
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._position_window()
        self._log_poll_job = self.after(120, self._poll_logs)
        if self._updates_enabled:
            self.start_update_check()
        if self._clipboard_enabled:
            self._start_clipboard_baseline()
        # The warm-up never starts before the window has had time to paint.
        self._warm_ready_at = time.monotonic() + self.WARM_MIN_DELAY_S
        self._schedule_warm_pages(0)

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

    def _windows_set_titlebar_color(self, color_mode: str) -> None:
        """Apply the Windows title-bar colour without withdrawing the window.

        CustomTkinter's default hides the window, sets the DWM attribute and
        shows the window again. That hide and show is a visible flash on every
        light/dark or look switch. The DWM call alone updates the title bar in
        place, and the window state never changes.
        """
        if (
            not sys.platform.startswith("win")
            or getattr(self, "_deactivate_windows_window_header_manipulation", False)
            or not getattr(self, "_window_exists", False)
        ):
            # Before the first display, keep the CustomTkinter path that
            # prepares the hidden window for mainloop().
            super()._windows_set_titlebar_color(color_mode)
            return
        mode = str(color_mode).lower()
        if mode == "dark":
            value = 1
        elif mode == "light":
            value = 0
        else:
            return
        try:
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 20, ctypes.byref(ctypes.c_int(value)), ctypes.sizeof(ctypes.c_int(value))
            ) != 0:
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, 19, ctypes.byref(ctypes.c_int(value)), ctypes.sizeof(ctypes.c_int(value))
                )
        except Exception:
            log.debug("Title bar colour could not be updated", exc_info=True)

    def _position_window(self) -> None:
        self.update_idletasks()
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        width = min(1320, max(1020, screen_w - 160))
        height = min(900, max(680, screen_h - 120))
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 2 - 16)
        self.geometry(f"{width}x{height}+{x}+{y}")

    # ----------------------------------------------------------------- layout
    def _build_ui(self) -> None:
        c = self.palette
        self._style = look_style(self._look)
        self.grid_columnconfigure(0, weight=0, minsize=int(self._style["nav_width"]))
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._nav_host = ctk.CTkFrame(self, fg_color=c["bg"], corner_radius=0)
        self.main_host = ctk.CTkFrame(self, fg_color=c["bg"], corner_radius=0)
        self.main_host.grid_columnconfigure(0, weight=1)
        self.main_host.grid_rowconfigure(4, weight=1)
        self.nav_dock_slot = ctk.CTkFrame(self.main_host, fg_color=c["bg"], corner_radius=0)

        self._build_shell()
        self._build_clipboard_notice()
        self._build_update_notice()

        self.tab_host = ctk.CTkFrame(self.main_host, fg_color=c["bg"], corner_radius=0)
        self.tab_host.grid(row=4, column=0, sticky="nsew")
        self.tab_host.grid_columnconfigure(0, weight=1)
        self.tab_host.grid_rowconfigure(0, weight=1)

        # Only the active page is built before the window appears. The other
        # pages are built behind the window in idle time (see the warm-up
        # below), so the window opens without waiting for every panel.
        self._build_page("overview")
        self._update_theme_button()
        self._show_tab("overview", focus_entry=False)

    def _build_page(self, key: str) -> object:
        """Build one page on first use and return it."""
        page = self._pages.get(key)
        if page is not None:
            return page
        if key not in self.PAGE_KEYS:
            raise KeyError(key)
        if key == "tools" and "queue" not in self._pages:
            # The Download Tools page reads speed limits and history from the
            # queue engine while it builds its cards.
            self._build_page("queue")
        if key == "overview":
            page = OverviewPanel(self.tab_host, app=self)
            self.overview_panel = page
        elif key == "resolver":
            page = self._build_resolver_page()
        elif key == "queue":
            page = QueuePanel(
                self.tab_host,
                get_result=lambda: self._result,
                on_unread_change=self._on_queue_unread,
                on_theme_change=self._on_queue_theme_change,
                accent=self._accent,
                theme=self._theme,
                palette=self._look_palette_arg(),
            )
            self.queue_panel = page
            try:
                page.apply_theme(self._theme, self._accent, palette=self._look_palette_arg())
                if page.engine.settings.theme != self._theme:
                    # The theme changed while this page was still unbuilt.
                    page.engine.update_settings({"theme": self._theme})
            except Exception:
                log.exception("Queue panel initial theme failed")
            if "resolver" in self._pages:
                self._sync_resolver_queue_options()
            overview = self._pages.get("overview")
            if overview is not None:
                try:
                    overview._refresh_directories()
                    if self._active_tab == "overview":
                        overview._refresh(force=True)
                except Exception:
                    log.debug("Overview could not refresh after the queue built", exc_info=True)
            history = self._pages.get("history")
            if history is not None:
                try:
                    history.warm_up()
                except Exception:
                    log.debug("History page could not refresh after the queue built", exc_info=True)
        elif key == "benchmark":
            look_pal = self._look_palette_arg()
            page = BenchmarkPanel(
                self.tab_host,
                get_result=lambda: self._result,
                app=self,
                theme=self._theme,
                accent=self._accent,
                palette=dict(look_pal) if look_pal is not None else None,
            )
            self.benchmark_panel = page
            history = self._pages.get("history")
            if history is not None:
                try:
                    history.warm_up()
                except Exception:
                    log.debug("History page could not refresh after the benchmark built", exc_info=True)
        elif key == "managers":
            page = ManagersPanel(self.tab_host, app=self)
            self.managers_panel = page
        elif key == "hosts":
            page = HostsPanel(self.tab_host, app=self)
            self.hosts_panel = page
        elif key == "history":
            page = HistoryPanel(self.tab_host, app=self)
            self.history_panel = page
        elif key == "analytics":
            page = AnalyticsPanel(self.tab_host, app=self)
            self.analytics_panel = page
        elif key == "batch":
            page = BatchInspectorPanel(self.tab_host, app=self, on_add_links=self._add_batch_links)
            self.batch_inspector_panel = page
        elif key == "tools":
            page = DownloadToolsPanel(self.tab_host, app=self)
            self.download_tools_panel = page
        elif key == "settings":
            page = SettingsPanel(self.tab_host, app=self)
            self.settings_panel = page
        else:  # pragma: no cover - PAGE_KEYS lists every page
            raise KeyError(key)
        self._pages[key] = page
        return page

    def _build_resolver_page(self) -> object:
        """Build the Link Resolver page and set its initial state."""
        c = self.palette
        self.content = ctk.CTkScrollableFrame(
            self.tab_host,
            fg_color=c["bg"],
            corner_radius=0,
            scrollbar_button_color=c["scroll"],
            scrollbar_button_hover_color=c["scroll_hover"],
        )
        self.resolver_root = ctk.CTkFrame(self.content, fg_color="transparent")
        self.resolver_root.pack(fill="x")
        self._build_resolver_tree()
        self._sync_session_controls()
        self._set_action_buttons(False, False, False)
        self._resolver_needs_rebuild = False
        self._resolver_palette_rebuild = False
        self._resolver_old_palette = None
        self._flush_pending_log_lines()
        try:
            self._apply_resolver_window_wraps(self._content_width())
        except Exception:
            log.debug("Resolver width could not be applied", exc_info=True)
        return self.content

    # ----------------------------------------------------------- navigation
    def _ensure_page(self, key: str) -> object:
        """Return a page, building it now when the idle warm-up has not."""
        page = self._pages.get(key)
        if page is None:
            page = self._build_page(key)
            self._warm_skipped.discard(key)
        return page

    def _page_theme_pending(self, key: str, page: object) -> bool:
        """True when a built page still has a theme update waiting."""
        if key == "resolver":
            return bool(getattr(self, "_resolver_needs_rebuild", False))
        if key == "queue":
            return bool(getattr(page, "_theme_dirty", False))
        if key == "benchmark":
            return getattr(page, "_pending_theme", None) is not None
        return bool(getattr(page, "_palette_dirty", False))

    def pages_ready(self) -> bool:
        """True when every page is built, mapped, warm and on the current theme."""
        if not (
            all(key in self._pages for key in self.PAGE_KEYS)
            and self._warm_content_key is None
            and not self._theme_pending
            and len(self._mapped_pages) == len(self._pages)
        ):
            return False
        active = self._active_tab
        return not any(
            key != active and self._page_theme_pending(key, page)
            for key, page in self._pages.items()
        )

    def _show_tab(self, key: str, *, focus_entry: bool = True) -> None:
        if key not in self.PAGE_KEYS:
            return
        self._last_user_activity = time.monotonic()
        try:
            target_page = self._ensure_page(key)
        except Exception:
            log.exception("Page build failed for %s", key)
            return
        # The page applies its own pending theme update below.
        self._theme_pending.discard(key)
        hidden_rebuild = getattr(self, "_hidden_rebuild_pending", None)
        if hidden_rebuild is not None:
            hidden_rebuild.discard(key)
        if self._warm_content_key == key:
            # The page builds its rows now, so skip the pending idle step.
            self._warm_content_key = None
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
            if previous == self._active_tab:
                self._release_page_focus(previous, key)
        # Shown pages stay mapped and stacked. Raise the chosen page; map it
        # only on its first show or after a window resize unmapped it.
        try:
            if key not in self._mapped_pages:
                target_page.grid(row=0, column=0, sticky="nsew")
                self._mapped_pages.add(key)
            target_page.lift()
        except Exception:
            try:
                target_page.grid(row=0, column=0, sticky="nsew")
            except Exception:
                pass
        old_active = self._active_tab
        self._active_tab = key
        self._previous_tab = key
        if old_active != key:
            self._nav_progress[old_active] = 0.0
        # Only the two items whose selected state changed need a redraw.
        for nav_key in {key, old_active}:
            if nav_key in self._nav_canvases:
                self._draw_nav_item(nav_key)
        self._animate_nav(key)
        self._update_topbar()

        content_w = self._content_width()
        if getattr(target_page, "_palette_dirty", False):
            try:
                force_resize = True
                if target_page is getattr(self, "overview_panel", None):
                    # Overview rebuilds only when the look style changed;
                    # a plain theme or accent change retints its static
                    # chrome, which is much faster.
                    target_page.apply_palette(
                        self.palette,
                        rebuild=bool(getattr(self, "_overview_rebuild_pending", False)),
                    )
                    self._overview_rebuild_pending = False
                else:
                    rebuild = bool(getattr(target_page, "_palette_rebuild", True)) or not bool(
                        getattr(target_page, "_retint_on_theme", False)
                    )
                    if hasattr(target_page, "_palette_rebuild"):
                        target_page.apply_palette(self.palette, rebuild=rebuild)
                    else:
                        target_page.apply_palette(self.palette)
                    force_resize = rebuild
                target_page._palette_dirty = False
                # A rebuilt page has fresh labels; a retint keeps the width.
                if force_resize:
                    self._resize_page(key, content_w, force=True)
            except Exception:
                log.exception("Page theme update failed")
        else:
            # Hidden pages skipped resize work while they were off screen;
            # catch up once, before this page is painted.
            try:
                self._resize_page(key, content_w)
            except Exception:
                log.debug("Page resize failed for %s", key, exc_info=True)
        if key == "resolver" and getattr(self, "_resolver_needs_rebuild", False):
            try:
                self._apply_resolver_theme()
            except Exception:
                log.exception("Resolver theme update failed")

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

    def _page_root_path(self, page: object) -> str:
        """Tk path of the widget that maps one page."""
        return str(getattr(page, "_parent_frame", page))

    def _hidden_page_roots(self) -> tuple[str, ...]:
        active = self._active_tab
        roots: list[str] = []
        for page_key, page in self._pages.items():
            if page_key != active:
                roots.append(self._page_root_path(page))
        return tuple(roots)

    @staticmethod
    def _path_in_roots(path: str, roots: tuple[str, ...]) -> bool:
        for root in roots:
            if path == root or path.startswith(root + "."):
                return True
        return False

    def _release_page_focus(self, previous_key: str, next_key: str) -> None:
        """Move keyboard focus off a page that is about to be hidden."""
        page = self._pages.get(previous_key)
        if page is None:
            return
        try:
            focused = self.focus_get()
        except Exception:
            focused = None
        if focused is None:
            return
        root = self._page_root_path(page)
        path = str(focused)
        if path != root and not path.startswith(root + "."):
            return
        try:
            canvas = self._nav_canvases.get(next_key)
            if canvas is not None and canvas.winfo_exists():
                canvas.focus_set()
            else:
                self.focus_set()
        except Exception:
            pass

    def _on_tab_key(self, event: tk.Event, step: int) -> str | None:
        """Skip focus targets on hidden pages that stay mapped for speed."""
        # The <Tab> binding on this window replaces its <KeyPress> binding, so
        # the activity binding does not see Tab; record it here instead.
        self._note_user_activity()
        try:
            widget = str(event.widget)
        except Exception:
            return None
        roots = self._hidden_page_roots()
        if not roots:
            return None
        command = "tk_focusNext" if step > 0 else "tk_focusPrev"
        try:
            target = str(self.tk.call(command, widget))
        except Exception:
            return None
        if not self._path_in_roots(target, roots):
            return None
        seen = {widget, target}
        while target and self._path_in_roots(target, roots):
            try:
                target = str(self.tk.call(command, target))
            except Exception:
                return None
            if target in seen:
                # Only hidden widgets remain in this direction; stay put.
                return "break"
            seen.add(target)
        try:
            self.nametowidget(target).focus_set()
        except Exception:
            return None
        return "break"

    def _unmap_hidden_pages(self) -> None:
        """Unmap hidden pages so a window resize lays out only the visible one."""
        self._warm_content_key = None
        active = self._active_tab
        for page_key in list(self._mapped_pages):
            if page_key == active:
                continue
            page = self._pages.get(page_key)
            try:
                if page is not None:
                    page.grid_remove()
            except Exception:
                pass
            self._mapped_pages.discard(page_key)

    def _note_user_activity(self, _event: tk.Event | None = None) -> None:
        """Remember when the user last typed, clicked or scrolled."""
        self._last_user_activity = time.monotonic()

    def _defer_warm(self, delay_ms: int) -> None:
        try:
            self._warm_job = self.after(max(1, int(delay_ms)), self._warm_next_page)
        except (RuntimeError, tk.TclError):
            self._warm_job = None

    def _defer_warm_for(self, seconds: float) -> None:
        """Run the next warm step once the given quiet time has passed."""
        self._defer_warm(max(self.WARM_GAP_MS, int(seconds * 1000) + 1))

    def _sync_theme_pending(self) -> None:
        """Queue hidden look rebuilds for idle time.

        Pure theme and accent switches leave hidden pages dirty; each page
        retints on its first show. Look changes still rebuild hidden pages in
        idle time.
        """
        hidden_rebuild = getattr(self, "_hidden_rebuild_pending", None)
        pending: set[str] = set()
        for key, page in self._pages.items():
            if key == self._active_tab:
                continue
            if not self._page_theme_pending(key, page):
                if hidden_rebuild is not None:
                    hidden_rebuild.discard(key)
                continue
            if hidden_rebuild is not None and key in hidden_rebuild:
                pending.add(key)
        self._theme_pending = pending
        if self._warm_content_key in pending:
            # The page will rebuild for the new palette before its rows fill.
            self._warm_content_key = None
        if pending:
            self._schedule_warm_pages(0)

    def _schedule_warm_pages(self, delay_ms: int = 0) -> None:
        """(Re)start the idle layout of the hidden pages."""
        if self._closing:
            return
        if self._warm_job is not None:
            try:
                self.after_cancel(self._warm_job)
            except Exception:
                pass
            self._warm_job = None
        now = time.monotonic()
        due = max(now + max(0, int(delay_ms)) / 1000.0, self._warm_ready_at)
        self._defer_warm(int((due - now) * 1000))

    def _warm_paused(self, now: float) -> bool:
        """True while the user or a running job should keep the CPU free."""
        if now - self._last_user_activity < self.WARM_IDLE_S:
            return True
        if self._resolving or self._resize_job is not None:
            return True
        for name in ("benchmark_panel", "batch_inspector_panel"):
            owner = getattr(self, name, None)
            if owner is not None and owner.is_busy():
                return True
        panel = getattr(self, "queue_panel", None)
        engine = getattr(panel, "engine", None)
        if engine is None:
            return False
        try:
            return bool(engine.snapshot().active_count)
        except Exception:
            return False

    def _next_warm_page(self) -> str | None:
        """First hidden page to prepare in idle time: light pages, then the rest."""
        active = self._active_tab
        light = [key for key in self.WARM_LIGHT_KEYS if key in self.PAGE_KEYS]
        rest = [key for key in self.WARM_PAGE_KEYS if key not in self.WARM_LIGHT_KEYS]
        for key in light + rest:
            if key == active or key in self._mapped_pages or key in self._warm_skipped:
                continue
            return key
        return None

    def _next_theme_page(self) -> str | None:
        """Next hidden page whose rebuild for a new theme is still due."""
        if not self._theme_pending:
            return None
        active = self._active_tab
        light = [key for key in self.WARM_LIGHT_KEYS if key in self._theme_pending]
        rest = [
            key
            for key in self.PAGE_KEYS
            if key in self._theme_pending and key not in self.WARM_LIGHT_KEYS
        ]
        for key in light + rest:
            if key == active or key not in self._pages:
                self._theme_pending.discard(key)
                continue
            return key
        return None

    def _rebuild_hidden_page_theme(self, key: str) -> None:
        """Apply the current palette to one hidden look rebuild, as _show_tab() would."""
        self._theme_pending.discard(key)
        hidden_rebuild = getattr(self, "_hidden_rebuild_pending", None)
        if hidden_rebuild is not None:
            hidden_rebuild.discard(key)
        page = self._pages.get(key)
        if page is None or key == self._active_tab:
            return
        content_w = self._content_width()
        if key == "resolver":
            if not getattr(self, "_resolver_needs_rebuild", False):
                return
            try:
                self._apply_resolver_theme()
            except Exception:
                log.exception("Resolver theme update failed")
            return
        if key == "queue":
            try:
                rebuild = bool(getattr(page, "_theme_rebuild", True)) or not bool(
                    getattr(page, "_retint_on_theme", False)
                )
                if hasattr(page, "_retint_on_theme"):
                    page.apply_theme(
                        self._theme,
                        self._accent,
                        palette=self._look_palette_arg(),
                        rebuild=rebuild,
                    )
                else:
                    page.apply_theme(self._theme, self._accent, palette=self._look_palette_arg())
            except Exception:
                log.exception("Queue panel theme update failed")
            return
        if key == "benchmark":
            if getattr(page, "_running", False):
                # Keep the pending theme on the panel; on_show() or the
                # run-end handlers apply it.
                self._theme_pending.add(key)
                return
            try:
                page.apply_theme(self._theme, self._accent, palette=self._look_palette_arg())
            except Exception:
                log.exception("Benchmark panel theme update failed")
            return
        if not getattr(page, "_palette_dirty", False):
            return
        try:
            needs_resize = True
            if key == "overview":
                # Overview rebuilds only when the look style changed;
                # a plain theme or accent change retints its static chrome.
                page.apply_palette(
                    self.palette,
                    rebuild=bool(getattr(self, "_overview_rebuild_pending", False)),
                )
                self._overview_rebuild_pending = False
            else:
                rebuild = bool(getattr(page, "_palette_rebuild", True)) or not bool(
                    getattr(page, "_retint_on_theme", False)
                )
                page.apply_palette(self.palette, rebuild=rebuild)
                needs_resize = rebuild
            page._palette_dirty = False
            if needs_resize:
                # A rebuilt page has fresh labels, so re-apply the width.
                self._resize_page(key, content_w, force=True)
                if key != "overview" and callable(getattr(page, "warm_up", None)):
                    # Fill rows in the next idle step, as the first warm-up does.
                    self._warm_content_key = key
        except Exception:
            log.exception("Page theme update failed")

    def _map_hidden_page(self, key: str, page: object) -> None:
        """Size and map one hidden page under the active page."""
        # Set wrapping while the page is still unmapped, then map it below the
        # active page; lift() keeps the active page on top.
        self._resize_page(key, self._content_width())
        page.grid(row=0, column=0, sticky="nsew")
        self._mapped_pages.add(key)
        active_page = self._pages.get(self._active_tab)
        if active_page is not None:
            active_page.lift()
        # Pages whose first show builds rows fill them in the next idle step.
        if callable(getattr(page, "warm_up", None)):
            self._warm_content_key = key

    def _warm_next_page(self) -> None:
        """Build one hidden page, map the next, or fill its rows, in idle time."""
        self._warm_job = None
        if self._closing:
            return
        try:
            # Hidden pages start only after the window is mapped, even when a
            # slow first frame lets the startup delay run out early.
            if not self.winfo_ismapped():
                self._defer_warm(self.WARM_RETRY_MS)
                return
        except (RuntimeError, tk.TclError):
            return
        now = time.monotonic()
        # Never start while a resize is still fresh, even if this timer ran
        # inside the same event-loop pass as the last resize step.
        quiet_left = self.WARM_RESIZE_QUIET_S - (now - self._last_resize_at)
        if quiet_left > 0:
            self._defer_warm_for(quiet_left)
            return
        try:
            paused = self._warm_paused(now)
        except Exception:
            log.debug("Warm-up pause check failed", exc_info=True)
            paused = False
        if paused:
            self._defer_warm(self.WARM_RETRY_MS)
            return
        # One step is the build of the next hidden page, its map, the
        # rebuild of a hidden page for a new theme, or the second half of a
        # page's warm-up (the rows its first show would build).
        content_key = self._warm_content_key
        theme_key: str | None = None
        if content_key is not None:
            key = content_key
        else:
            theme_key = self._next_theme_page()
            key = theme_key if theme_key is not None else self._next_warm_page()
        if key is None:
            return
        # Pages other than the light ones block the event loop for longer, so
        # they wait for a longer quiet spell.
        quiet = now - self._last_user_activity
        if key not in self.WARM_LIGHT_KEYS and quiet < self.WARM_HEAVY_IDLE_S:
            self._defer_warm_for(self.WARM_HEAVY_IDLE_S - quiet)
            return
        try:
            if content_key is not None:
                self._warm_content_key = None
                warm_up = getattr(self._pages.get(key), "warm_up", None)
                if callable(warm_up):
                    warm_up()
            elif theme_key is not None:
                self._rebuild_hidden_page_theme(theme_key)
            elif key in self._pages:
                self._map_hidden_page(key, self._pages[key])
            else:
                # Build the page behind the window, then map it under the
                # active page; the next idle step fills its rows.
                page = self._build_page(key)
                if page is not None:
                    self._map_hidden_page(key, page)
        except Exception:
            if content_key is None and theme_key is None:
                # Skip the page until the next resize so it is not retried on
                # every tick; _show_tab() still maps it normally.
                self._warm_skipped.add(key)
            log.debug("Page warm-up failed for %s", key, exc_info=True)
        self._defer_warm(self.WARM_GAP_MS)

    def _content_width(self, window_width: int | None = None) -> int:
        if window_width is None:
            try:
                window_width = int(self.winfo_width())
            except Exception:
                window_width = 1320
        shell = str(getattr(self, "_style", {}).get("shell", "sidebar"))
        nav_w = int(self._style["nav_width"]) if shell != "dock" else 0
        return max(640, int(window_width) - nav_w)

    def _resize_page(self, key: str, content_w: int, *, force: bool = False) -> None:
        """Give one page the content width unless it already has that width."""
        page = getattr(self, "_pages", {}).get(key)
        on_resize = getattr(page, "on_resize", None)
        if not callable(on_resize):
            return
        if not force and self._page_resize_widths.get(key) == content_w:
            return
        on_resize(content_w)
        self._page_resize_widths[key] = content_w

    def _invalidate_page_resize(self, key: str) -> None:
        """Drop a page's recorded width so the next wrap refresh resizes it once."""
        self._page_resize_widths.pop(key, None)

    def _refresh_page_wraps(self, *, force: bool = False) -> None:
        """Apply wrap lengths to pages whose width or wrap is stale.

        A page rebuilt or refreshed for a new palette has its recorded width
        dropped, so it gets one resize here. A pure light/dark or accent
        switch keeps the same page width and card insets, so other pages keep
        their wraps.
        """
        content_w = self._content_width()
        for key in getattr(self, "_pages", {}):
            if key == "resolver":
                continue
            try:
                # A look change can alter card insets without a width change.
                self._resize_page(key, content_w, force=force)
            except Exception:
                pass

    def _on_queue_unread(self, count: int) -> None:
        self._queue_unread = max(0, int(count))
        if hasattr(self, "_nav_canvases") and "queue" in self._nav_canvases:
            self._draw_nav_item("queue")

    def _on_queue_theme_change(self, dark: bool) -> None:
        target = "dark" if dark else "light"
        if target == self._theme:
            # The queue panel reports its mode every time it is shown. When it
            # matches the app, keep the current look and only sync the flag.
            self._shell_dark = target == "dark"
            return
        old = self.palette
        # A real change comes from the queue's own theme button: leave any
        # design look and keep the chosen mode in Classic.
        self._look = "classic"
        self._theme = target
        self._apply_appearance(old, sync_queue_store=False)

    # ----------------------------------------------------------- resolver UI
    def _build_resolver_tree(self) -> None:
        self._build_input_card()
        self._build_banner()
        self._build_result_card()
        self._build_activity_card()

    def _apply_resolver_wraps(self) -> None:
        content_w = self._content_width()
        content_wrap = max(280, content_w - 130)
        for label in (
            getattr(self, "banner_title", None),
            getattr(self, "banner_message", None),
            getattr(self, "banner_hint", None),
            getattr(self, "link_note", None),
        ):
            if label is None:
                continue
            try:
                label.configure(wraplength=content_wrap)
            except Exception:
                pass
        for label, extra in (
            (getattr(self, "session_info", None), 110),
            (getattr(self, "footer_label", None), 140),
            (getattr(self, "preview_name", None), 220),
            (getattr(self, "preview_meta", None), 220),
        ):
            if label is None:
                continue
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
            if label is None:
                continue
            try:
                label.configure(wraplength=value_wrap)
            except Exception:
                pass

    def _retint_resolver_content(self, mapping: dict[str, str] | None = None) -> bool:
        """Recolour the Link Resolver page in place and keep its state."""
        content = getattr(self, "content", None)
        root = getattr(self, "resolver_root", None)
        if content is None or root is None:
            return False
        c = self.palette
        try:
            if mapping:
                retint_tree(content, mapping)
            content.configure(
                scrollbar_button_color=c["scroll"],
                scrollbar_button_hover_color=c["scroll_hover"],
            )
        except Exception:
            log.debug("Resolver retint failed; rebuilding", exc_info=True)
            return False
        try:
            # These roles share a hex value with another role in one theme,
            # so the colour map cannot tell them apart. Set them by role.
            self.url_entry.configure(
                fg_color=c["input_bg"],
                border_color=c["input_border"],
                text_color=c["text"],
                placeholder_text_color=c["placeholder"],
            )
            for box in (self.url_box, self.folder_box, self.log_box):
                box.configure(border_color=c["border"])
            self.open_log_button.configure(border_color=c["border"])
            if not getattr(self, "_resolving", False):
                self._update_host_detection()
            banner_state = getattr(self, "_banner_state", None)
            if banner_state:
                self._set_banner(*banner_state)
            badge_state = getattr(self, "_kind_badge_state", None)
            if badge_state:
                self._set_kind_badge(*badge_state)
            result = self._result
            self._draw_ext_tile(result)
            self._set_action_buttons(
                bool(getattr(self, "_copy_enabled", False)),
                bool(getattr(self, "_fdm_enabled", False)),
                bool(getattr(self, "_add_enabled", False)),
            )
            listing = (
                result.folder
                if result is not None and result.kind is ContentKind.FOLDER
                else None
            )
            self._set_folder_actions(listing)
            if result is not None:
                self._set_url_box(result.final_url or "No URL", muted=not bool(result.final_url))
            else:
                self._set_url_box("No link resolved yet.", muted=True)
            self._refresh_queue_destination_label()
        except Exception:
            log.debug("Resolver dynamic retint failed", exc_info=True)
            return False
        return True

    def _apply_resolver_theme(self) -> None:
        """Apply a pending pure-switch retint, or rebuild for a look change."""
        rebuild = bool(getattr(self, "_resolver_palette_rebuild", True))
        old_palette = getattr(self, "_resolver_old_palette", None)
        self._resolver_old_palette = None
        self._resolver_palette_rebuild = False
        self._resolver_needs_rebuild = False
        if not rebuild and old_palette is not None:
            mapping = build_retint_map(old_palette, self.palette)
            if self._retint_resolver_content(mapping):
                return
        self._rebuild_resolver_content()

    def _rebuild_resolver_content(self) -> None:
        """Rebuild the Link Resolver cards for a new look without losing state."""
        url_text = ""
        session_on = False
        browser_label = ""
        try:
            url_text = self.url_var.get()
            session_on = bool(self.session_var.get())
            browser_label = self.browser_var.get()
        except Exception:
            pass
        log_text = ""
        log_has_content = bool(getattr(self, "_log_has_content", False))
        try:
            log_text = self.log_box.get("1.0", "end-1c")
        except Exception:
            pass
        banner_state = getattr(self, "_banner_state", ("info", "", "", None))
        badge_state = getattr(
            self, "_kind_badge_state", ("NO RESULT", "panel_alt", "text_muted")
        )
        result = self._result
        copy_enabled = bool(getattr(self, "_copy_enabled", False))
        fdm_enabled = bool(getattr(self, "_fdm_enabled", False))
        add_enabled = bool(getattr(self, "_add_enabled", False))
        for child in list(self.resolver_root.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
        self._build_resolver_tree()
        try:
            self.content.configure(
                fg_color=self.palette["bg"],
                scrollbar_button_color=self.palette["scroll"],
                scrollbar_button_hover_color=self.palette["scroll_hover"],
            )
        except Exception:
            pass
        try:
            self.url_var.set(url_text)
            self.session_var.set(session_on)
            if browser_label in self._browser_map:
                self.browser_var.set(browser_label)
            self._sync_session_controls()
            self._update_host_detection()
        except Exception:
            log.debug("Resolver input state could not be restored", exc_info=True)
        if banner_state and len(banner_state) == 4 and (banner_state[1] or banner_state[2]):
            try:
                self._set_banner(*banner_state)
            except Exception:
                log.debug("Resolver banner state could not be restored", exc_info=True)
        try:
            self._set_kind_badge(*badge_state)
        except Exception:
            pass
        if result is not None:
            try:
                self._set_result_fields(result)
                self._set_kind_badge(*self._kind_badge_for(result))
            except Exception:
                log.debug("Resolver result could not be restored", exc_info=True)
        if log_has_content and log_text:
            try:
                self.log_box.configure(state="normal")
                self.log_box.delete("1.0", "end")
                self.log_box.insert("1.0", log_text)
                self.log_box.configure(state="disabled")
                self.log_box.see("end")
            except Exception:
                pass
        try:
            self._set_action_buttons(copy_enabled, fdm_enabled, add_enabled)
        except Exception:
            pass
        try:
            self._set_folder_actions(
                result.folder
                if result is not None and result.kind is ContentKind.FOLDER
                else None
            )
        except Exception:
            pass
        if self._resolving:
            try:
                self._set_busy(True)
            except Exception:
                pass
        self._sync_resolver_queue_options()
        self._apply_resolver_wraps()

    def _resolver_card(
        self, *, top_pad: int = 12, bottom_pad: int = 0
    ) -> tuple[ctk.CTkFrame, ctk.CTkFrame]:
        c = self.palette
        style = self._style
        if style.get("cards"):
            card = glass_frame(self.resolver_root, c, int(style["radius_card"]))
            card.pack(fill="x", padx=28, pady=(top_pad, bottom_pad))
            inner = ctk.CTkFrame(card, fg_color="transparent")
            pad = int(style.get("card_pad_x", 18) or 18)
            inner.pack(fill="x", padx=pad, pady=(14, 14))
            ctk.CTkFrame(
                inner, height=1, fg_color=c.get("card_highlight", c["panel_alt"]), corner_radius=0
            ).pack(fill="x", pady=(0, 8))
            return card, inner
        card = ctk.CTkFrame(self.resolver_root, fg_color="transparent", corner_radius=0)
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
        self.banner = ctk.CTkFrame(self.resolver_root, fg_color="transparent", corner_radius=0)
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
            "Supports eleven hosts including DataNodes, FileKeeper and BZZHR, plus direct file links. It follows redirects and checks whether the reply is a real file.",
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
            bg=surface_color(c),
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

        self.folder_section = ctk.CTkFrame(details, fg_color="transparent")
        self.folder_section.grid(row=5, column=0, columnspan=4, sticky="ew", pady=(10, 0))
        self.folder_section.grid_columnconfigure(0, weight=1)
        self.folder_heading = ctk.CTkLabel(
            self.folder_section,
            text="FILES IN THIS FOLDER",
            font=label_font,
            text_color=c["text_dim"],
            anchor="w",
        )
        self.folder_heading.grid(row=0, column=0, sticky="w", pady=(0, 3))
        self.folder_box = ctk.CTkTextbox(
            self.folder_section,
            height=96,
            corner_radius=4,
            border_width=1,
            border_color=c["border"],
            fg_color=c["terminal_bg"],
            text_color=c["terminal_text"],
            scrollbar_button_color=c["border_strong"],
            scrollbar_button_hover_color=c["text_muted"],
            font=ctk.CTkFont(family=FONT_MONO, size=10),
            wrap="none",
            activate_scrollbars=True,
        )
        self.folder_box.grid(row=1, column=0, sticky="ew")
        self.folder_box.insert("1.0", "No folder listing yet.")
        self.folder_box.configure(state="disabled")
        self.folder_section.grid_remove()

        self.link_note = ctk.CTkLabel(
            details,
            text="",
            font=ctk.CTkFont(family=FONT_UI, size=10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.link_note.grid(row=6, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        self.link_note.grid_remove()

        actions = ctk.CTkFrame(details, fg_color="transparent")
        actions.grid(row=7, column=0, columnspan=4, sticky="ew", pady=(10, 0))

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
        self.button_row = button_row
        button_row.grid_columnconfigure(0, weight=1)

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
        self.add_to_queue_button.grid(row=0, column=1, sticky="e", padx=(8, 0))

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
        self.fdm_button.grid(row=0, column=2, sticky="e", padx=(8, 0))

        self.folder_queue_button = ctk.CTkButton(
            button_row,
            text="Add all to queue",
            width=136,
            height=36,
            corner_radius=RADIUS_CONTROL,
            border_width=0,
            fg_color=c["accent"],
            hover_color=c["accent_hover"],
            text_color=c["on_accent"],
            text_color_disabled=c["text_dim"],
            font=ctk.CTkFont(family=FONT_UI, size=11, weight="bold"),
            command=self._add_folder_to_queue,
        )
        self.folder_queue_button.grid(row=0, column=3, sticky="e", padx=(8, 0))
        self.folder_queue_button.grid_remove()

        self.folder_batch_button = ctk.CTkButton(
            button_row,
            text="Add all to batch",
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
            command=self._add_folder_to_batch,
        )
        self.folder_batch_button.grid(row=0, column=4, sticky="e", padx=(8, 0))
        self.folder_batch_button.grid_remove()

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
        self.copy_button.grid(row=0, column=5, sticky="e", padx=(8, 0))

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
        self.browser_button.grid(row=0, column=6, sticky="e", padx=(8, 0))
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
            self.resolver_root,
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
            canvas.configure(bg=surface_color(c))
            canvas.delete("all")
            width, height = 50, 50
            canvas.create_line(2, height - 2, width - 2, height - 2, fill=c["accent"], width=2)
            ext = "—"
            ready = False
            if result is not None:
                ready = (
                    result.kind in (ContentKind.FILE, ContentKind.FOLDER)
                    and result.state is ResolveState.READY
                )
                if result.kind is ContentKind.FILE:
                    suffix = Path(result.filename or "").suffix.lstrip(".").upper()
                    ext = suffix[:4] if suffix else "FILE"
                elif result.kind is ContentKind.FOLDER:
                    ext = "DIR"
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
        if result.kind is ContentKind.FOLDER:
            folder_name = ""
            if result.folder is not None:
                folder_name = result.folder.name
            name = result.filename or folder_name or "Folder listing"
        elif result.filename:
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
        if result.kind is ContentKind.FOLDER and result.state is ResolveState.READY:
            return "FOLDER LISTING", "success_bg", "success"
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

    def _set_folder_actions(self, listing: FolderListing | None) -> None:
        """Swap the file actions for folder actions on a folder listing result."""
        c = self.palette
        if listing is None:
            self.folder_queue_button.grid_remove()
            self.folder_batch_button.grid_remove()
            if not self.add_to_queue_button.winfo_manager():
                self.add_to_queue_button.grid()
            if not self.fdm_button.winfo_manager():
                self.fdm_button.grid()
            return
        batch_links = folder_batch_links(listing)
        if self.add_to_queue_button.winfo_manager():
            self.add_to_queue_button.grid_remove()
        if self.fdm_button.winfo_manager():
            self.fdm_button.grid_remove()
        if not self.folder_queue_button.winfo_manager():
            self.folder_queue_button.grid()
        if not self.folder_batch_button.winfo_manager():
            self.folder_batch_button.grid()
        if listing.addable_count:
            self.folder_queue_button.configure(
                state="normal",
                fg_color=c["accent"],
                hover_color=c["accent_hover"],
                text_color=c["on_accent"],
                text_color_disabled=c["text_dim"],
            )
        else:
            self.folder_queue_button.configure(
                state="disabled",
                fg_color=c["panel_alt"],
                hover_color=c["panel_alt"],
                text_color=c["text_dim"],
                text_color_disabled=c["text_dim"],
            )
        self._style_secondary_button(self.folder_batch_button, bool(batch_links))

    def _set_folder_box(self, result: ResolveResult | None) -> None:
        """Show or hide the file list of a folder listing result."""
        listing = (
            result.folder
            if result is not None and result.kind is ContentKind.FOLDER
            else None
        )
        self.folder_box.configure(state="normal")
        self.folder_box.delete("1.0", "end")
        if listing is None:
            self.folder_box.configure(state="disabled")
            self.folder_section.grid_remove()
            return
        self.folder_heading.configure(
            text=f"FILES IN THIS FOLDER ({listing.file_count})"
        )
        self.folder_box.insert("1.0", folder_listing_text(listing))
        self.folder_box.configure(state="disabled")
        self.folder_box.yview_moveto(0.0)
        self.folder_section.grid()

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
            panel = self._ensure_page("queue")
            panel.default_manager_var.set(choice)
            panel._on_default_manager_changed(choice)
        except Exception:
            log.exception("Could not update the queue manager from the resolver page")

    def _on_resolver_priority_choice(self, choice: str) -> None:
        if self.queue_priority_var.get() != choice:
            self.queue_priority_var.set(choice)
        try:
            panel = self._ensure_page("queue")
            panel.default_priority_var.set(choice)
        except Exception:
            pass

    def _choose_queue_destination(self) -> None:
        try:
            self._ensure_page("queue")
        except Exception:
            log.exception("Queue page could not be built for the destination dialog")
            return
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

    def _resolver_manager_choice(self) -> str:
        """Return the manager id chosen in the result card's queue options."""
        labels = {
            AUTO_MANAGER_LABEL: "auto",
            **{manager_display_name(key): key for key in MANAGER_ORDER},
        }
        return labels.get(self.queue_manager_var.get(), "auto")

    def _add_to_queue(self) -> None:
        if self._result is None or not self._add_enabled:
            return
        try:
            panel = self._ensure_page("queue")
        except Exception:
            log.exception("Queue page could not be built for the add action")
            return
        panel._on_add_resolved(
            manager_id=self._resolver_manager_choice(),
            priority=self.queue_priority_var.get(),
        )
        self._show_tab("queue", focus_entry=False)

    def _add_folder_to_queue(self) -> None:
        """Add every file of the current folder listing to the download queue."""
        result = self._result
        listing = (
            result.folder
            if result is not None and result.kind is ContentKind.FOLDER
            else None
        )
        if listing is None:
            return
        try:
            panel = self._ensure_page("queue")
        except Exception:
            log.exception("Queue page could not be built for the folder add")
            return
        report = add_folder_to_queue(
            panel.engine,
            listing,
            manager_id=self._resolver_manager_choice(),
            priority=self.queue_priority_var.get(),
            provider_name=result.provider_name or "",
        )
        try:
            panel._row_signature = None
            panel.poll(force=True)
            panel._update_routing_hint()
            if report.added:
                panel._set_add_status(report.message, "ok")
        except Exception:
            log.debug("Queue panel refresh after a folder add failed", exc_info=True)
        if report.added:
            self._set_banner(
                "success", "Folder files added to the queue", report.message, None
            )
            self._show_tab("queue", focus_entry=False)
        else:
            self._set_banner("warning", "No files were added", report.message, None)
        log.info("Folder listing added %d of %d file(s) to the queue.", report.added, report.total)

    def _add_folder_to_batch(self) -> None:
        """Load the current folder listing's share links into the Batch Link Inspector."""
        result = self._result
        listing = (
            result.folder
            if result is not None and result.kind is ContentKind.FOLDER
            else None
        )
        if listing is None:
            return
        try:
            batch_panel = self._ensure_page("batch")
        except Exception:
            log.exception("Batch Inspector page could not be built for the folder add")
            return
        links = folder_batch_links(listing)
        if not links:
            self._set_banner(
                "warning",
                "No links for the batch inspector",
                "The files in this folder use temporary direct links. Use Add all to queue instead.",
                None,
            )
            return
        if not batch_panel.load_links(links, source=f"the folder “{listing.name}”"):
            self._set_banner(
                "warning",
                "Batch inspection is running",
                "Wait for the current inspection to finish or select Stop, then select Add all to batch again.",
                None,
            )
            return
        self._show_tab("batch", focus_entry=False)
        log.info("Folder listing loaded %d link(s) into the Batch Link Inspector.", len(links))

    def _add_batch_links(self, urls: list[str]) -> tuple[list[str], str]:
        """Add selected Batch Inspector links and return the URLs that were added."""
        try:
            panel = self._ensure_page("queue")
        except Exception:
            log.exception("Queue page could not be built for the batch add")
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
        self._set_folder_box(None)
        self._set_action_buttons(False, False, False)
        self._set_folder_actions(None)
        if hasattr(self, "benchmark_panel"):
            self.benchmark_panel.on_resolved(None)
        if hasattr(self, "queue_panel"):
            self.queue_panel.on_resolved(None)

    def _set_result_fields(
        self, result: ResolveResult, extra_notes: tuple[str, ...] = ()
    ) -> None:
        if result.kind is ContentKind.FOLDER:
            filename = result.filename or "Folder listing"
        elif result.filename:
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
        self.ctype_value.configure(
            text=result.content_type
            or ("Folder listing" if result.kind is ContentKind.FOLDER else "Not provided")
        )
        self._set_url_box(result.final_url or "No URL", muted=not bool(result.final_url))
        self._update_preview(result)
        self._set_folder_box(result)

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
        size = (int(event.width), int(event.height))
        if size != self._last_window_size:
            self._last_window_size = size
            self._last_resize_at = time.monotonic()
            # A resize lays out every mapped page. Unmap the hidden ones first
            # so the drag lays out only the visible page; each page maps again
            # the next time it is shown. The idle warm-up starts again once the
            # resize stops, so the first visit after it stays fast too.
            had_hidden = len(self._mapped_pages) > 1
            if had_hidden:
                self._unmap_hidden_pages()
            retry_skipped = bool(self._warm_skipped)
            self._warm_skipped.clear()
            missing_pages = any(key not in self._pages for key in self.PAGE_KEYS)
            if had_hidden or retry_skipped or missing_pages or self._warm_job is not None:
                self._schedule_warm_pages(int(self.WARM_RESIZE_QUIET_S * 1000))
        if self._resize_job is not None:
            return
        width = int(event.width)
        if abs(width - self._last_wrap_width) < 6:
            return
        # Coalesce resize events into one layout pass. The callback reads the
        # current window width, so a window drag applies only the newest size.
        try:
            self._resize_job = self.after_idle(self._apply_window_resize)
        except (RuntimeError, tk.TclError):
            self._resize_job = None

    def _apply_window_resize(self) -> None:
        self._resize_job = None
        if self._closing:
            return
        try:
            width = int(self.winfo_width())
        except Exception:
            return
        if width == self._last_wrap_width:
            return
        self._last_wrap_width = width
        content_w = self._content_width(width)
        self._apply_resolver_window_wraps(content_w)
        # Only the visible page lays out now. Hidden pages keep their old
        # layout and take the new width in _show_tab() when they appear.
        try:
            self._resize_page(self._active_tab, content_w, force=True)
        except Exception:
            log.debug("Page resize failed for %s", self._active_tab, exc_info=True)

    def _apply_resolver_window_wraps(self, content_w: int) -> None:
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
            getattr(self, "update_notice_text", None),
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

    def _flush_pending_log_lines(self) -> None:
        """Show log lines that arrived before the Resolver page was built."""
        if not self._pending_log_lines:
            return
        log_box = getattr(self, "log_box", None)
        if log_box is None:
            return
        try:
            log_box.configure(state="normal")
            if not self._log_has_content:
                log_box.delete("1.0", "end")
            else:
                log_box.insert("end", "\n")
            log_box.insert("end", "\n".join(self._pending_log_lines))
            self._pending_log_lines = []
            self._log_has_content = True
            content = log_box.get("1.0", "end-1c").splitlines()
            if len(content) > 260:
                log_box.delete("1.0", "end")
                log_box.insert("1.0", "\n".join(content[-260:]))
            log_box.configure(state="disabled")
            log_box.see("end")
        except Exception:
            log.debug("Pending log lines could not be shown", exc_info=True)

    def _poll_logs(self) -> None:
        if self._closing:
            return
        lines: list[str] = []
        try:
            while len(lines) < 60:
                lines.append(self._log_queue.get_nowait())
        except queue.Empty:
            pass
        log_box = getattr(self, "log_box", None)
        if lines and log_box is None:
            # The Resolver page is built after the window appears; hold its
            # startup log lines until then.
            self._pending_log_lines.extend(lines)
        elif lines:
            log_box.configure(state="normal")
            if not self._log_has_content:
                log_box.delete("1.0", "end")
            else:
                log_box.insert("end", "\n")
            log_box.insert("end", "\n".join(lines))
            self._log_has_content = True
            content = log_box.get("1.0", "end-1c").splitlines()
            if len(content) > 260:
                log_box.delete("1.0", "end")
                log_box.insert("1.0", "\n".join(content[-260:]))
            log_box.configure(state="disabled")
            log_box.see("end")

        # Results arrive through a queue, so the worker thread never calls Tk.
        while True:
            try:
                result, error, warnings = self._completion_queue.get_nowait()
            except queue.Empty:
                break
            self._finish_resolve(result, error, warnings)

        while True:
            try:
                update_result, update_manual, update_generation = self._update_queue.get_nowait()
            except queue.Empty:
                break
            self._finish_update_check(update_result, update_manual, update_generation)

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
        resize_job = getattr(self, "_resize_job", None)
        self._resize_job = None
        if resize_job is not None:
            try:
                self.after_cancel(resize_job)
            except Exception:
                pass
        warm_job = getattr(self, "_warm_job", None)
        self._warm_job = None
        if warm_job is not None:
            try:
                self.after_cancel(warm_job)
            except Exception:
                pass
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
    def _build_notice_bar(
        self, row: int
    ) -> tuple[ctk.CTkFrame, ctk.CTkFrame, ctk.CTkFrame, ctk.CTkFrame]:
        """Create one slim notice bar in main_host and return its parts."""
        c = self.palette
        notice = ctk.CTkFrame(self.main_host, fg_color=c["panel_alt"], corner_radius=0)
        notice.grid(row=row, column=0, sticky="ew")
        notice.grid_columnconfigure(1, weight=1)
        rule = ctk.CTkFrame(notice, width=3, fg_color=c["accent"], corner_radius=0)
        rule.grid(row=0, column=0, sticky="ns")
        text_box = ctk.CTkFrame(notice, fg_color="transparent")
        text_box.grid(row=0, column=1, sticky="ew", padx=(14, 8), pady=(8, 7))
        actions = ctk.CTkFrame(notice, fg_color="transparent")
        actions.grid(row=0, column=2, sticky="e", padx=(8, 20), pady=(8, 7))
        ctk.CTkFrame(notice, height=1, fg_color=c["rule"], corner_radius=0).grid(
            row=1, column=0, columnspan=3, sticky="ew"
        )
        notice.grid_remove()
        return notice, rule, text_box, actions

    def _build_clipboard_notice(self) -> None:
        c = self.palette
        notice, rule, text_box, actions = self._build_notice_bar(2)
        self.clipboard_notice = notice
        self.clipboard_notice_rule = rule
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
        self.clipboard_resolve_button = primary_button(
            actions, c, "Resolve link", self._resolve_clipboard_link, width=112, height=30
        )
        self.clipboard_resolve_button.pack(side="left")
        self.clipboard_ignore_button = secondary_button(
            actions, c, "Ignore", self._ignore_clipboard_link, width=74, height=30
        )
        self.clipboard_ignore_button.pack(side="left", padx=(8, 0))

    def _build_update_notice(self) -> None:
        c = self.palette
        notice, rule, text_box, actions = self._build_notice_bar(3)
        self.update_notice = notice
        self.update_notice_rule = rule
        self.update_notice_title = ctk.CTkLabel(
            text_box,
            text="",
            font=ctk.CTkFont(family=FONT_DISPLAY, size=13, weight="bold"),
            text_color=c["accent_text"],
            anchor="w",
            justify="left",
        )
        self.update_notice_title.pack(fill="x")
        self.update_notice_text = ctk.CTkLabel(
            text_box,
            text="",
            font=ctk.CTkFont(family=FONT_UI, size=10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=760,
        )
        self.update_notice_text.pack(fill="x", pady=(2, 0))
        self.update_open_button = primary_button(
            actions, c, "Open release page", self._open_update_release, width=142, height=30
        )
        self.update_open_button.pack(side="left")
        self.update_dismiss_button = secondary_button(
            actions, c, "Dismiss", self._dismiss_update_notice_clicked, width=78, height=30
        )
        self.update_dismiss_button.pack(side="left", padx=(8, 0))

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
                self._theme,
                self._accent,
                clipboard_monitor=self._clipboard_enabled,
                look=self._look,
                load_extensions=self._extensions_enabled,
                check_updates=self._updates_enabled,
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

    def set_extensions_enabled(self, enabled: bool) -> None:
        """Turn optional provider extension loading on or off and save the choice."""
        self._extensions_enabled = bool(enabled)
        self.extension_report = load_extensions(enabled=self._extensions_enabled)
        if self._extensions_enabled:
            log.info(
                "Provider extension loading turned on: %d provider(s) from %d file(s), %d problem(s).",
                len(self.extension_report.provider_ids),
                len(self.extension_report.loaded),
                len(self.extension_report.problems),
            )
        else:
            log.info("Provider extension loading turned off.")
        try:
            save_prefs(
                self._theme,
                self._accent,
                clipboard_monitor=self._clipboard_enabled,
                look=self._look,
                load_extensions=self._extensions_enabled,
                check_updates=self._updates_enabled,
            )
        except Exception:
            log.debug("Provider extension preference could not be saved.", exc_info=True)
        self._refresh_extension_views()

    def reload_extensions(self) -> None:
        """Load the extensions folder again without a restart."""
        if not self._extensions_enabled:
            return
        self.extension_report = load_extensions(enabled=True)
        log.info(
            "Provider extensions reloaded: %d provider(s) from %d file(s), %d problem(s).",
            len(self.extension_report.provider_ids),
            len(self.extension_report.loaded),
            len(self.extension_report.problems),
        )
        self._refresh_extension_views()

    def _refresh_extension_views(self) -> None:
        panel = getattr(self, "settings_panel", None)
        update = getattr(panel, "_update_extension_status", None)
        if callable(update):
            try:
                update()
            except Exception:
                pass
        overview = getattr(self, "overview_panel", None)
        refresh = getattr(overview, "_refresh_directories", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                log.debug("Overview host coverage could not be refreshed.", exc_info=True)

    # ------------------------------------------------------------ update check
    def set_update_check_enabled(self, enabled: bool) -> None:
        """Turn the automatic GitHub release check on or off and save the choice."""
        target = bool(enabled)
        changed = target != self._updates_enabled
        self._updates_enabled = target
        if target:
            if changed:
                log.info("Automatic update check turned on.")
                self._update_ignored_tag = ""
                self.start_update_check()
        else:
            if changed:
                log.info("Automatic update check turned off.")
            # A check that is still running belongs to an older generation: drop
            # its result, so a late reply cannot show the notice while off.
            self._update_generation += 1
            self._update_checking = False
            self.update_check = None
            self._update_ignored_tag = ""
            self._dismiss_update_notice()
        try:
            save_prefs(
                self._theme,
                self._accent,
                clipboard_monitor=self._clipboard_enabled,
                look=self._look,
                load_extensions=self._extensions_enabled,
                check_updates=self._updates_enabled,
            )
        except Exception:
            log.debug("Update check preference could not be saved.", exc_info=True)
        self._refresh_update_status()

    def check_for_updates_now(self) -> None:
        """Run one update check now, even when automatic checks are off."""
        if self._closing or self._update_checking:
            return
        self._update_ignored_tag = ""
        self.start_update_check(manual=True)

    def start_update_check(self, *, manual: bool = False) -> None:
        """Ask GitHub for the public release list in a worker thread."""
        if self._closing or self._update_checking:
            return
        if not manual and not self._updates_enabled:
            return
        self._update_checking = True
        generation = self._update_generation
        log.info("Checking GitHub for a newer release.")
        worker = threading.Thread(
            target=self._update_check_worker,
            args=(manual, generation),
            name="update-check",
            daemon=True,
        )
        worker.start()
        self._refresh_update_status()

    def _update_check_worker(self, manual: bool, generation: int) -> None:
        try:
            result = check_for_update()
        except Exception:
            log.exception("Update check failed unexpectedly.")
            result = UpdateCheck(
                ok=False, current=__version__, error="Could not check for updates. Try again later."
            )
        self._update_queue.put((result, manual, generation))

    def _finish_update_check(self, result: UpdateCheck, manual: bool, generation: int) -> None:
        if generation != self._update_generation:
            log.info("Update check result discarded because the check was cancelled.")
            return
        self._update_checking = False
        if self._closing:
            return
        if result.ok:
            if result.update is not None:
                log.info(
                    "Newer release found: %s (this app is %s).", result.update.tag, result.current
                )
            elif result.latest is not None:
                log.info(
                    "Update check finished: no newer release than %s (highest published: %s).",
                    result.current,
                    result.latest.tag,
                )
            else:
                log.info("Update check finished: no published release was found.")
        else:
            log.warning("Update check failed: %s", result.error)
        if not self._updates_enabled and not manual:
            self._refresh_update_status()
            return
        self.update_check = result
        if result.ok and result.update is not None and result.update.tag != self._update_ignored_tag:
            self._show_update_notice(result.update)
        self._refresh_update_status()

    def _refresh_update_status(self) -> None:
        panel = getattr(self, "settings_panel", None)
        update = getattr(panel, "_update_update_status", None)
        if callable(update):
            try:
                update()
            except Exception:
                pass

    def _show_update_notice(self, entry: ReleaseEntry) -> None:
        notice = getattr(self, "update_notice", None)
        if notice is None:
            return
        try:
            self.update_notice_title.configure(text=f"Update available: {entry.tag}")
            self.update_notice_text.configure(
                text=(
                    f"This app is version {__version__}. Open the release page to see what changed "
                    "and download the newer release. Nothing is downloaded or installed automatically."
                )
            )
            notice.grid()
        except Exception:
            log.debug("Update notice could not be shown", exc_info=True)

    def _dismiss_update_notice(self) -> None:
        notice = getattr(self, "update_notice", None)
        if notice is not None:
            try:
                notice.grid_remove()
            except Exception:
                pass

    def _dismiss_update_notice_clicked(self) -> None:
        check = self.update_check
        if check is not None and check.update is not None:
            self._update_ignored_tag = check.update.tag
        self._dismiss_update_notice()
        self._refresh_update_status()

    def _open_update_release(self) -> None:
        check = self.update_check
        entry = check.update if check is not None else None
        if entry is None:
            return
        try:
            open_in_browser(entry.html_url)
        except BrowserOpenError as exc:
            log.warning("Could not open the release page in the browser: %s", exc.message)
            messagebox.showwarning(
                "Could not open the release page",
                f"{exc.message}\n\nCopy this address into your browser instead:\n{entry.html_url}",
                parent=self,
            )
            return
        log.info("Opened release page in the default browser: %s", entry.html_url)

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
        # Show the page first: Link Resolver may not be built until now, and
        # its link box exists only after the page is built.
        self._show_tab("resolver", focus_entry=False)
        if getattr(self, "url_var", None) is None:
            log.error("Clipboard link could not be opened: Link Resolver is not available.")
            return
        self._dismiss_clipboard_notice()
        self.url_var.set(link.url)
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
        if "resolver" not in self._pages:
            try:
                self._ensure_page("resolver")
            except Exception:
                log.exception("Resolver page could not be built")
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

        is_folder = result.kind is ContentKind.FOLDER
        if result.state is ResolveState.READY and is_folder:
            self._set_banner("success", "Folder listing ready", result.message, None)
        elif result.state is ResolveState.READY:
            self._set_banner("success", "Download link ready", result.message, None)
        elif result.state is ResolveState.NEEDS_ACTION:
            self._set_banner("warning", "Action needed", result.message, hint)
        else:
            self._set_banner("error", "Link unavailable", result.message, hint)
        can_queue = bool(
            not is_folder
            and result.state is ResolveState.READY
            and result.final_url
            and result.can_copy
        )
        self._set_action_buttons(result.can_copy, result.can_open_fdm, can_queue)
        self._set_folder_actions(result.folder if is_folder else None)
        benchmark = getattr(self, "benchmark_panel", None)
        if benchmark is not None:
            benchmark.on_resolved(result)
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
