"""CustomTkinter window for Universal Download Link Resolver."""

from __future__ import annotations

import ctypes
import logging
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk

from . import __app_name__, __version__
from .benchmark_panel import BenchmarkPanel
from .queue_panel import QueuePanel
from .browser_launch import BrowserOpenError, open_in_browser
from .browser_sessions import BROWSER_ORDER, SessionError, available_browsers, load_session
from .fdm import FdmError, open_in_fdm
from .logging_setup import close_logging, configure_logging
from .models import ContentKind, ResolveResult, ResolveState, ResolverError
from .resolver import ResolveOptions, Resolver, normalize_url, redact_url

log = logging.getLogger(__name__)

# Palette: deep navy header, cool off-white page, white cards, indigo accent.
BG = "#F3F5FB"
CARD = "#FFFFFF"
INK = "#14203A"
MUTED = "#667085"
BORDER = "#E1E7F2"
ACCENT = "#4353E8"
ACCENT_HOVER = "#3544CC"
HEADER_BG = "#111A38"
HEADER_SUB = "#C5CFEA"
HEADER_PILL = "#1C2A52"
HEADER_PILL_BORDER = "#2E3F70"

INFO_BG, INFO_BORDER, INFO_FG = "#EEF2FF", "#C7D2FE", "#3538CD"
SUCCESS_BG, SUCCESS_BORDER, SUCCESS_FG = "#EAF8F1", "#B5E7D0", "#0E7250"
WARNING_BG, WARNING_BORDER, WARNING_FG = "#FFF6E6", "#F2D39E", "#915100"
ERROR_BG, ERROR_BORDER, ERROR_FG = "#FDEDEC", "#F3C0BC", "#A3261D"

UI_FONT = "Segoe UI"
MONO_FONT = "Consolas"


def _asset_path(*parts: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base.joinpath("assets", *parts)


class App(ctk.CTk):
    """The main application window."""

    def __init__(self) -> None:
        ctk.set_appearance_mode("light")
        super().__init__(fg_color=BG)

        self._closing = False
        self._resolving = False
        self._shell_dark = False
        self._consent_scope: str | None = None
        self._result: ResolveResult | None = None
        self._focus_entry_on_return = False
        self._copy_feedback_job: str | None = None
        self._log_poll_job: str | None = None
        self._last_wrap_width = 0
        self._log_has_content = False
        self._log_queue: "queue.Queue[str]" = queue.Queue()
        self._completion_queue: "queue.Queue[tuple[ResolveResult | None, ResolverError | None, tuple[str, ...]]]" = queue.Queue()

        self.title(__app_name__)
        self._set_app_identity()
        self._set_window_icon()
        self.minsize(880, 640)

        self._log_setup = configure_logging(ui_queue=self._log_queue)
        self._log_dir = self._log_setup.log_dir
        log.info("%s %s starting", __app_name__, __version__)

        self._build_ui()
        self.bind("<Configure>", self._on_window_configure)
        self.bind("<FocusIn>", self._on_app_focus_in, add="+")
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._position_window()
        self._log_poll_job = self.after(120, self._poll_logs)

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
        width = min(1060, max(880, screen_w - 120))
        height = min(900, max(640, screen_h - 120))
        x = max(0, (screen_w - width) // 2)
        y = max(0, (screen_h - height) // 2 - 20)
        self.geometry(f"{width}x{height}+{x}+{y}")

    # ----------------------------------------------------------------- layout
    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        self._build_header()
        self._build_tabs()

        self.tab_host = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.tab_host.grid(row=2, column=0, sticky="nsew")
        self.tab_host.grid_columnconfigure(0, weight=1)
        self.tab_host.grid_rowconfigure(0, weight=1)

        self.content = ctk.CTkScrollableFrame(
            self.tab_host,
            fg_color=BG,
            corner_radius=0,
            scrollbar_button_color="#C6CFE3",
            scrollbar_button_hover_color="#AAB6D0",
        )
        self.content.grid(row=0, column=0, sticky="nsew")

        self._build_input_card()
        self._build_banner()
        self._build_result_card()
        self._build_activity_card()

        self.benchmark_panel = BenchmarkPanel(
            self.tab_host, get_result=lambda: self._result
        )
        self.benchmark_panel.grid(row=0, column=0, sticky="nsew")
        self.benchmark_panel.grid_remove()

        self.queue_panel = QueuePanel(
            self.tab_host,
            get_result=lambda: self._result,
            on_unread_change=self._on_queue_unread,
            on_theme_change=self._on_queue_theme_change,
        )
        self.queue_panel.grid(row=0, column=0, sticky="nsew")
        self.queue_panel.grid_remove()

        footer = ctk.CTkLabel(
            self,
            text=(
                "Cookies are read only for VikingFile, with your consent, and are sent only to "
                "VikingFile sites over HTTPS. The queue resolves links anonymously; tokens are "
                "never logged or sent to download managers."
            ),
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=MUTED,
            anchor="center",
        )
        self.footer_label = footer
        footer.grid(row=3, column=0, sticky="ew", padx=20, pady=(4, 10))

        self._active_tab = "resolver"
        self._style_tabs()
        self._sync_session_controls()
        self._set_action_buttons(False, False)

    def _build_tabs(self) -> None:
        self.tab_bar = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        self.tab_bar.grid(row=1, column=0, sticky="ew", padx=24, pady=(10, 0))
        self.tab_buttons: dict[str, ctk.CTkButton] = {}
        for key, label in (("resolver", "Resolve link"), ("queue", "Queue"), ("benchmark", "Benchmark")):
            button = ctk.CTkButton(
                self.tab_bar,
                text=label,
                width=138,
                height=36,
                corner_radius=10,
                border_width=1,
                font=ctk.CTkFont(family=UI_FONT, size=13, weight="bold"),
                command=lambda tab=key: self._show_tab(tab),
            )
            button.pack(side="left", padx=(0, 8))
            self.tab_buttons[key] = button

    def _style_tabs(self) -> None:
        dark = bool(getattr(self, "_shell_dark", False))
        for key, button in self.tab_buttons.items():
            if key == self._active_tab:
                button.configure(
                    fg_color=ACCENT,
                    hover_color=ACCENT_HOVER,
                    border_color=ACCENT,
                    text_color="#FFFFFF",
                )
            elif dark:
                button.configure(
                    fg_color="#162033",
                    hover_color="#1B2740",
                    border_color="#26344B",
                    text_color="#F1F5F9",
                )
            else:
                button.configure(
                    fg_color=CARD,
                    hover_color="#F1F4FB",
                    border_color=BORDER,
                    text_color=INK,
                )

    def _apply_shell_theme(self, dark: bool) -> None:
        dark = bool(dark)
        self._shell_dark = dark
        background = "#0F172A" if dark else BG
        try:
            self.configure(fg_color=background)
        except Exception:
            pass
        for widget_name in ("tab_host", "tab_bar"):
            widget = getattr(self, widget_name, None)
            if widget is not None:
                try:
                    widget.configure(fg_color=background)
                except Exception:
                    pass
        footer = getattr(self, "footer_label", None)
        if footer is not None:
            try:
                footer.configure(text_color="#94A3B8" if dark else MUTED)
            except Exception:
                pass
        if hasattr(self, "tab_buttons"):
            self._style_tabs()

    def _on_queue_theme_change(self, dark: bool) -> None:
        self._apply_shell_theme(bool(dark) and getattr(self, "_active_tab", "") == "queue")

    def _on_queue_unread(self, count: int) -> None:
        button = self.tab_buttons.get("queue") if hasattr(self, "tab_buttons") else None
        if button is None:
            return
        try:
            button.configure(text=f"Queue ({count})" if count > 0 else "Queue")
        except Exception:
            pass

    def _show_tab(self, key: str) -> None:
        if key not in self.tab_buttons:
            return
        self._active_tab = key
        if key == "benchmark":
            self.content.grid_remove()
            self.queue_panel.on_hide()
            self.queue_panel.grid_remove()
            self._apply_shell_theme(False)
            self._style_tabs()
            self.benchmark_panel.grid()
            self.benchmark_panel.on_show()
        elif key == "queue":
            self.content.grid_remove()
            self.benchmark_panel.grid_remove()
            self.queue_panel.grid()
            self._apply_shell_theme(self.queue_panel.is_dark)
            self.queue_panel.on_show()
        else:
            self.queue_panel.on_hide()
            self.queue_panel.grid_remove()
            self.benchmark_panel.grid_remove()
            self._apply_shell_theme(False)
            self._style_tabs()
            self.content.grid()
            if not self._resolving:
                self.after_idle(self._focus_entry_for_paste)

    def _build_header(self) -> None:
        header = ctk.CTkFrame(self, fg_color=HEADER_BG, corner_radius=0, height=82)
        header.grid(row=0, column=0, sticky="ew")
        header.grid_propagate(False)
        header.grid_columnconfigure(0, weight=1)

        brand = ctk.CTkFrame(header, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="w", padx=28, pady=12)
        ctk.CTkLabel(
            brand,
            text=__app_name__,
            font=ctk.CTkFont(family=UI_FONT, size=25, weight="bold"),
            text_color="#FFFFFF",
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkLabel(
            brand,
            text="Find the real download link behind a share link from supported hosts.",
            font=ctk.CTkFont(family=UI_FONT, size=12),
            text_color=HEADER_SUB,
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        pill = ctk.CTkFrame(
            header,
            fg_color=HEADER_PILL,
            corner_radius=16,
            border_width=1,
            border_color=HEADER_PILL_BORDER,
        )
        pill.grid(row=0, column=1, sticky="e", padx=28)
        ctk.CTkLabel(
            pill,
            text="LOCAL AND PRIVATE",
            font=ctk.CTkFont(family=UI_FONT, size=10, weight="bold"),
            text_color="#BECBEF",
        ).pack(padx=14, pady=7)

    def _build_input_card(self) -> None:
        card = ctk.CTkFrame(
            self.content,
            fg_color=CARD,
            corner_radius=16,
            border_width=1,
            border_color=BORDER,
        )
        card.pack(fill="x", padx=24, pady=(14, 0))
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="x", padx=18, pady=(12, 10))

        top = ctk.CTkFrame(inner, fg_color="transparent")
        top.pack(fill="x")
        ctk.CTkLabel(
            top,
            text="SHARE OR FILE LINK",
            font=ctk.CTkFont(family=UI_FONT, size=11, weight="bold"),
            text_color=MUTED,
            anchor="w",
        ).pack(side="left")
        ctk.CTkLabel(
            top,
            text="Supported hosts + direct file links",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=MUTED,
            anchor="e",
        ).pack(side="right")

        row = ctk.CTkFrame(inner, fg_color="transparent")
        row.pack(fill="x", pady=(7, 0))
        row.grid_columnconfigure(0, weight=1)

        self.url_var = tk.StringVar()
        self.url_entry = ctk.CTkEntry(
            row,
            textvariable=self.url_var,
            placeholder_text="Paste a supported host share link or a direct file link",
            height=46,
            corner_radius=10,
            border_width=1,
            border_color="#D5DCEC",
            fg_color="#FAFBFE",
            text_color=INK,
            placeholder_text_color="#98A2B3",
            font=ctk.CTkFont(family=UI_FONT, size=14),
        )
        self.url_entry.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self.url_entry.bind("<Return>", self._on_entry_return)

        self.resolve_button = ctk.CTkButton(
            row,
            text="Resolve link",
            width=146,
            height=46,
            corner_radius=10,
            border_width=0,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            text_color_disabled="#DDE2FF",
            font=ctk.CTkFont(family=UI_FONT, size=14, weight="bold"),
            command=self._start_resolve,
        )
        self.resolve_button.grid(row=0, column=1)

        options = ctk.CTkFrame(inner, fg_color="transparent")
        options.pack(fill="x", pady=(12, 0))

        self.session_var = tk.BooleanVar(value=False)
        self.session_checkbox = ctk.CTkCheckBox(
            options,
            text="Use my VikingFile sign-in from a browser",
            variable=self.session_var,
            onvalue=True,
            offvalue=False,
            command=self._on_session_toggle,
            checkbox_width=20,
            checkbox_height=20,
            corner_radius=6,
            border_width=2,
            border_color="#A7B2CA",
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            checkmark_color="#FFFFFF",
            text_color=INK,
            font=ctk.CTkFont(family=UI_FONT, size=12),
        )
        self.session_checkbox.pack(side="left")

        ctk.CTkLabel(
            options,
            text="Browser",
            font=ctk.CTkFont(family=UI_FONT, size=12),
            text_color=MUTED,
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
            corner_radius=8,
            fg_color="#EEF1F8",
            button_color="#E0E6F2",
            button_hover_color="#CFD7E9",
            text_color=INK,
            text_color_disabled="#98A2B3",
            dropdown_fg_color="#FFFFFF",
            dropdown_hover_color="#EEF2FF",
            dropdown_text_color=INK,
            font=ctk.CTkFont(family=UI_FONT, size=12),
            dropdown_font=ctk.CTkFont(family=UI_FONT, size=12),
            dynamic_resizing=False,
        )
        self.browser_menu.pack(side="left")

        self.session_info = ctk.CTkLabel(
            inner,
            text=(
                "Optional. Reads only VikingFile cookies on this PC and sends them only "
                "to VikingFile sites over HTTPS. Other hosts never get browser cookies."
            ),
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=MUTED,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.session_info.pack(fill="x", pady=(7, 0))

    def _build_banner(self) -> None:
        self.banner = ctk.CTkFrame(
            self.content,
            fg_color=INFO_BG,
            corner_radius=14,
            border_width=1,
            border_color=INFO_BORDER,
        )
        self.banner.pack(fill="x", padx=24, pady=(10, 0))
        inner = ctk.CTkFrame(self.banner, fg_color="transparent")
        inner.pack(fill="x", padx=16, pady=(9, 9))

        self.banner_title = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=13, weight="bold"),
            text_color=INFO_FG,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.banner_title.pack(fill="x")
        self.banner_message = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=12),
            text_color=INFO_FG,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.banner_message.pack(fill="x", pady=(2, 0))
        self.banner_hint = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=INFO_FG,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self._banner_tone = "info"
        self._set_banner(
            "info",
            "Ready to resolve",
            "Paste a share link or a direct file link, then select Resolve link.",
            "Supports VikingFile, Pixeldrain, GoFile, MediaFire, Google Drive, Dropbox, OneDrive and MEGA. It follows redirects and checks whether the reply is a real file.",
        )


    def _build_result_card(self) -> None:
        card = ctk.CTkFrame(
            self.content,
            fg_color=CARD,
            corner_radius=16,
            border_width=1,
            border_color=BORDER,
        )
        card.pack(fill="x", padx=24, pady=(10, 0))
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="x", padx=18, pady=(12, 12))

        header = ctk.CTkFrame(inner, fg_color="transparent")
        header.pack(fill="x")
        ctk.CTkLabel(
            header,
            text="RESULT",
            font=ctk.CTkFont(family=UI_FONT, size=11, weight="bold"),
            text_color=MUTED,
            anchor="w",
        ).pack(side="left")
        self.kind_badge = ctk.CTkLabel(
            header,
            text="NO RESULT",
            font=ctk.CTkFont(family=UI_FONT, size=10, weight="bold"),
            text_color=MUTED,
            fg_color="#EEF1F7",
            corner_radius=10,
            height=24,
            width=120,
        )
        self.kind_badge.pack(side="right")

        details = ctk.CTkFrame(inner, fg_color="transparent")
        details.pack(fill="x", pady=(9, 0))
        details.grid_columnconfigure(1, weight=1)
        details.grid_columnconfigure(3, weight=1)

        label_font = ctk.CTkFont(family=UI_FONT, size=12)
        value_font = ctk.CTkFont(family=UI_FONT, size=13, weight="bold")
        soft_value_font = ctk.CTkFont(family=UI_FONT, size=12)

        def field_label(text: str, row: int, column: int) -> ctk.CTkLabel:
            label = ctk.CTkLabel(
                details,
                text=text,
                font=label_font,
                text_color=MUTED,
                anchor="w",
                width=116,
            )
            label.grid(row=row, column=column, sticky="w", padx=(0, 8), pady=4)
            return label

        def value_label(row: int, column: int, font: ctk.CTkFont, right_pad: int) -> ctk.CTkLabel:
            label = ctk.CTkLabel(
                details,
                text="—",
                font=font,
                text_color=INK,
                anchor="w",
                justify="left",
                wraplength=350,
            )
            label.grid(
                row=row,
                column=column,
                sticky="ew",
                padx=(0, right_pad),
                pady=4,
            )
            return label

        field_label("Filename", 0, 0)
        self.filename_value = value_label(0, 1, value_font, 14)
        field_label("File size", 0, 2)
        self.size_value = value_label(0, 3, soft_value_font, 0)

        field_label("Host", 1, 0)
        self.host_value = value_label(1, 1, soft_value_font, 14)
        field_label("Download status", 1, 2)
        self.download_value = value_label(1, 3, soft_value_font, 0)

        field_label("Response status", 2, 0)
        self.status_value = value_label(2, 1, value_font, 14)
        field_label("Content type", 2, 2)
        self.ctype_value = value_label(2, 3, soft_value_font, 0)

        ctk.CTkLabel(
            details,
            text="Final URL",
            font=label_font,
            text_color=MUTED,
            anchor="w",
        ).grid(row=3, column=0, columnspan=4, sticky="w", pady=(9, 2))

        self.url_box = ctk.CTkTextbox(
            details,
            height=60,
            corner_radius=9,
            border_width=1,
            border_color="#DDE3F0",
            fg_color="#F8F9FD",
            text_color=MUTED,
            font=ctk.CTkFont(family=MONO_FONT, size=12),
            wrap="char",
            activate_scrollbars=True,
        )
        self.url_box.grid(row=4, column=0, columnspan=4, sticky="ew")
        self.url_box.insert("1.0", "No link resolved yet.")
        self.url_box.configure(state="disabled")

        self.link_note = ctk.CTkLabel(
            details,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=MUTED,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.link_note.grid(row=5, column=0, columnspan=4, sticky="ew", pady=(6, 0))
        self.link_note.grid_remove()

        actions = ctk.CTkFrame(details, fg_color="transparent")
        actions.grid(row=6, column=0, columnspan=4, sticky="ew", pady=(10, 0))
        ctk.CTkLabel(
            actions,
            text="FDM gets only the final URL, never cookies or tokens.",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=MUTED,
            anchor="w",
        ).pack(side="left")

        button_row = ctk.CTkFrame(actions, fg_color="transparent")
        button_row.pack(side="right")

        self.browser_button = ctk.CTkButton(
            button_row,
            text="Open in browser",
            width=148,
            height=40,
            corner_radius=10,
            border_width=1,
            border_color="#CFD7E8",
            fg_color="#FFFFFF",
            hover_color="#F1F4FB",
            text_color=INK,
            text_color_disabled="#98A2B3",
            font=ctk.CTkFont(family=UI_FONT, size=13, weight="bold"),
            command=self._open_in_browser,
        )
        self.browser_button.pack(side="left")

        self.copy_button = ctk.CTkButton(
            button_row,
            text="Copy URL",
            width=116,
            height=40,
            corner_radius=10,
            border_width=1,
            border_color="#CFD7E8",
            fg_color="#FFFFFF",
            hover_color="#F1F4FB",
            text_color=INK,
            text_color_disabled="#98A2B3",
            font=ctk.CTkFont(family=UI_FONT, size=13, weight="bold"),
            command=self._copy_url,
        )
        self.copy_button.pack(side="left", padx=(10, 0))

        self.fdm_button = ctk.CTkButton(
            button_row,
            text="Open in FDM",
            width=166,
            height=40,
            corner_radius=10,
            border_width=0,
            fg_color=ACCENT,
            hover_color=ACCENT_HOVER,
            text_color="#FFFFFF",
            text_color_disabled="#98A2B3",
            font=ctk.CTkFont(family=UI_FONT, size=13, weight="bold"),
            command=self._open_fdm,
        )
        self.fdm_button.pack(side="left", padx=(10, 0))

    def _build_activity_card(self) -> None:
        card = ctk.CTkFrame(
            self.content,
            fg_color=CARD,
            corner_radius=16,
            border_width=1,
            border_color=BORDER,
        )
        card.pack(fill="x", padx=24, pady=(10, 8))
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="x", padx=18, pady=(10, 11))

        header = ctk.CTkFrame(inner, fg_color="transparent")
        header.pack(fill="x")
        ctk.CTkLabel(
            header,
            text="ACTIVITY",
            font=ctk.CTkFont(family=UI_FONT, size=11, weight="bold"),
            text_color=MUTED,
            anchor="w",
        ).pack(side="left")

        self.open_log_button = ctk.CTkButton(
            header,
            text="Open log folder",
            width=118,
            height=26,
            corner_radius=8,
            border_width=1,
            border_color="#DDE3F0",
            fg_color="transparent",
            hover_color="#EEF1F7",
            text_color=MUTED,
            font=ctk.CTkFont(family=UI_FONT, size=11),
            command=self._open_log_folder,
            state="normal" if self._log_dir is not None else "disabled",
        )
        self.open_log_button.pack(side="right")

        self.log_box = ctk.CTkTextbox(
            inner,
            height=88,
            corner_radius=10,
            border_width=0,
            fg_color="#101A35",
            text_color="#DCE5F8",
            font=ctk.CTkFont(family=MONO_FONT, size=11),
            wrap="word",
            activate_scrollbars=True,
        )
        self.log_box.pack(fill="x", pady=(8, 0))
        self.log_box.insert("1.0", "Activity will appear here.")
        self.log_box.configure(state="disabled")


    # ------------------------------------------------------------ presentation
    def _set_banner(
        self,
        tone: str,
        title: str,
        message: str,
        hint: str | None = None,
    ) -> None:
        tones = {
            "info": (INFO_BG, INFO_BORDER, INFO_FG),
            "success": (SUCCESS_BG, SUCCESS_BORDER, SUCCESS_FG),
            "warning": (WARNING_BG, WARNING_BORDER, WARNING_FG),
            "error": (ERROR_BG, ERROR_BORDER, ERROR_FG),
        }
        background, border, foreground = tones.get(tone, tones["info"])
        self._banner_tone = tone
        self.banner.configure(fg_color=background, border_color=border)
        self.banner_title.configure(text=title, text_color=foreground)
        self.banner_message.configure(text=message, text_color=foreground)
        if hint:
            self.banner_hint.configure(text=hint, text_color=foreground)
            if not self.banner_hint.winfo_manager():
                self.banner_hint.pack(fill="x", pady=(5, 0))
        else:
            self.banner_hint.configure(text="")
            self.banner_hint.pack_forget()

    def _set_kind_badge(self, text: str, background: str, foreground: str) -> None:
        self.kind_badge.configure(text=text, fg_color=background, text_color=foreground)

    def _kind_badge_for(self, result: ResolveResult) -> tuple[str, str, str]:
        if result.kind is ContentKind.FILE and result.state is ResolveState.READY:
            return "ACTUAL FILE", SUCCESS_BG, SUCCESS_FG
        if result.kind is ContentKind.WEBPAGE:
            if result.state is ResolveState.FAILED:
                return "HTML WEB PAGE", ERROR_BG, ERROR_FG
            return "HTML WEB PAGE", WARNING_BG, WARNING_FG
        if result.state is ResolveState.NEEDS_ACTION:
            return "ACTION NEEDED", WARNING_BG, WARNING_FG
        if result.state is ResolveState.FAILED:
            return "OTHER RESPONSE", ERROR_BG, ERROR_FG
        return "OTHER RESPONSE", "#EEF1F7", MUTED

    def _set_url_box(self, text: str, *, muted: bool) -> None:
        self.url_box.configure(state="normal")
        self.url_box.delete("1.0", "end")
        self.url_box.insert("1.0", text)
        self.url_box.configure(text_color=MUTED if muted else INK, state="disabled")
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
        values = {
            "state": "normal" if enabled else "disabled",
            "fg_color": "#FFFFFF" if enabled else "#EEF1F7",
            "hover_color": "#F1F4FB" if enabled else "#EEF1F7",
            "border_color": "#CFD7E8" if enabled else "#E1E6F0",
            "text_color": INK if enabled else "#98A2B3",
        }
        if text is not None:
            values["text"] = text
        button.configure(**values)

    def _set_action_buttons(self, copy_enabled: bool, fdm_enabled: bool) -> None:
        self._cancel_copy_feedback()
        self._style_secondary_button(self.copy_button, copy_enabled, text="Copy URL")
        self._style_secondary_button(self.browser_button, copy_enabled)
        if fdm_enabled:
            self.fdm_button.configure(
                state="normal", fg_color=ACCENT, hover_color=ACCENT_HOVER
            )
        else:
            self.fdm_button.configure(
                state="disabled", fg_color="#E7EAF3", hover_color="#E7EAF3"
            )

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
        self._set_kind_badge("NO RESULT", "#EEF1F7", MUTED)
        self._set_action_buttons(False, False)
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
        content_wrap = max(300, width - 130)
        for label in (self.banner_title, self.banner_message, self.banner_hint, self.link_note):
            label.configure(wraplength=content_wrap)
        self.session_info.configure(wraplength=max(300, width - 110))
        if hasattr(self, "benchmark_panel"):
            self.benchmark_panel.on_resize(width)
        if hasattr(self, "queue_panel"):
            self.queue_panel.on_resize(width)
        value_wrap = max(160, int((width - 360) / 2))
        for label in (
            self.filename_value,
            self.size_value,
            self.host_value,
            self.download_value,
            self.status_value,
            self.ctype_value,
        ):
            label.configure(wraplength=value_wrap)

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

        try:
            self._log_poll_job = self.after(100, self._poll_logs)
        except (RuntimeError, tk.TclError):
            self._log_poll_job = None

    def _on_close(self) -> None:
        self._closing = True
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
        if self._log_poll_job is not None:
            try:
                self.after_cancel(self._log_poll_job)
            except Exception:
                pass
        close_logging()
        self.destroy()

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
        self._resolving = busy
        self.resolve_button.configure(
            state="disabled" if busy else "normal",
            text="Resolving..." if busy else "Resolve link",
        )
        self.url_entry.configure(state="disabled" if busy else "normal")
        self.session_checkbox.configure(state="disabled" if busy else "normal")
        self._sync_session_controls()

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
            self._set_kind_badge("FAILED", ERROR_BG, ERROR_FG)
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
        self._set_action_buttons(result.can_copy, result.can_open_fdm)
        self.benchmark_panel.on_resolved(result)
        if hasattr(self, "queue_panel"):
            self.queue_panel.on_resolved(result)

    def _copy_url(self) -> None:
        if self._result is None or not self._result.can_copy:
            return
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
        self._cancel_copy_feedback()
        self.copy_button.configure(
            text="Copied!",
            fg_color=SUCCESS_BG,
            hover_color=SUCCESS_BG,
            border_color=SUCCESS_BORDER,
            text_color=SUCCESS_FG,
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
