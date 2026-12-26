"""Queue tab: dashboard, controls, scheduling settings, notifications and history.

The panel is a thin Tk view over ``DownloadQueue``. The engine runs in its own
thread; this file only reads immutable snapshots in ``poll()`` from the Tk main
loop and never calls Tk from a worker. Theme changes rebuild the panel from the
same engine, so queue state is never lost.
"""

from __future__ import annotations

import logging
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog
from typing import Callable, Mapping

import customtkinter as ctk

from .download_managers import manager_display_name, manager_ids
from .models import ResolveState
from .queue_engine import DownloadQueue
from .queue_models import (
    AUTO_MANAGER,
    MANAGER_ORDER,
    PRIORITY_ORDER,
    ROUTING_PREFERENCES,
    QUEUE_STATUSES,
    QueueError,
    QueueItem,
    QueueView,
    format_eta,
    format_size,
    format_speed,
    format_time,
    overall_progress_display,
)
from .queue_store import QueueStore
from .ui_kit import collect_tk_garbage, heading_text
from .theme import (
    FONT_DISPLAY,
    FONT_MONO,
    FONT_UI,
    RADIUS_CONTROL,
    normalize_accent,
    palette_for,
)

log = logging.getLogger(__name__)

UI_FONT = FONT_UI
MONO_FONT = FONT_MONO
DISPLAY_FONT = FONT_DISPLAY

# Palette snapshots kept for compatibility with callers that import LIGHT / DARK.
LIGHT = palette_for("light", "ember")
DARK = palette_for("dark", "ember")

FILTER_OPTIONS = ("All",) + QUEUE_STATUSES
AUTO_MANAGER_LABEL = "Auto (recommended)"
MANAGER_TO_LABEL = {key: manager_display_name(key) for key in MANAGER_ORDER}
MANAGER_OPTION_LABELS = (AUTO_MANAGER_LABEL,) + tuple(MANAGER_TO_LABEL[key] for key in MANAGER_ORDER)
LABEL_TO_MANAGER = {value: key for key, value in MANAGER_TO_LABEL.items()}
LABEL_TO_MANAGER[AUTO_MANAGER_LABEL] = AUTO_MANAGER
ROUTING_PREFERENCE_LABELS = {
    "balanced": "Balanced",
    "speed": "Prefer measured speed",
    "resume": "Prefer resume support",
}
ROUTING_LABEL_TO_PREFERENCE = {value: key for key, value in ROUTING_PREFERENCE_LABELS.items()}
STATUS_TONES = {
    "Waiting": ("info_bg", "info_border", "info_fg"),
    "Resolving": ("info_bg", "info_border", "info_fg"),
    "Downloading": ("success_bg", "success_border", "success_fg"),
    "Paused": ("paused_bg", "paused_border", "paused_fg"),
    "Completed": ("success_bg", "success_border", "success_fg"),
    "Failed": ("error_bg", "error_border", "error_fg"),
    "Cancelled": ("cancelled_bg", "cancelled_border", "cancelled_fg"),
}
NOTIFICATION_TONES = {
    "started": ("info_bg", "info_border", "info_fg"),
    "completed": ("success_bg", "success_border", "success_fg"),
    "failed": ("error_bg", "error_border", "error_fg"),
    "interrupted": ("warning_bg", "warning_border", "warning_fg"),
    "resumed": ("info_bg", "info_border", "info_fg"),
    "queue_completed": ("success_bg", "success_border", "success_fg"),
}
NOTIFICATION_PREFS = (
    ("started", "Download started"),
    ("completed", "Download completed"),
    ("failed", "Download failed"),
    ("interrupted", "Download interrupted"),
    ("resumed", "Download resumed"),
    ("queue_completed", "Queue completed"),
)
RETRY_LIMIT_OPTIONS = ("0", "1", "2", "3", "5")
RETRY_INTERVAL_OPTIONS = ("5", "10", "30", "60")
CONNECTION_OPTIONS = ("1", "2", "4", "8", "16")
SIMULTANEOUS_OPTIONS = ("1", "2", "3", "4", "5", "6", "8")
HOST_OPTIONS = ("1", "2", "3")


class QueuePanel(ctk.CTkScrollableFrame):
    """Scrollable Queue tab for the main window."""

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
        self.c = palette_for(self._theme, self._accent)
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
        try:
            paths = self._benchmark_manual_paths()
            self.engine.set_manual_paths(paths)
        except Exception:
            pass

    def _card(self, *, top_pad: int = 12, bottom_pad: int = 0) -> tuple[ctk.CTkFrame, ctk.CTkFrame]:
        c = self.c
        _ = c
        card = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)
        card.pack(fill="x", padx=28, pady=(top_pad, bottom_pad))
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="x", pady=(8, 10))
        return card, inner

    def _section_header(
        self, parent: object, title: str, subtitle: str = ""
    ) -> tuple[ctk.CTkFrame, ctk.CTkLabel | None]:
        c = self.c
        header = ctk.CTkFrame(parent, fg_color="transparent")
        header.pack(fill="x")
        if " / " in title:
            index, label = title.split(" / ", 1)
            ctk.CTkLabel(
                header,
                text=index.strip(),
                font=ctk.CTkFont(family=MONO_FONT, size=9, weight="bold"),
                text_color=c["accent_text"],
                anchor="w",
            ).pack(side="left", padx=(0, 5), anchor="s", pady=(0, 3))
            ctk.CTkLabel(
                header,
                text=heading_text(label),
                font=ctk.CTkFont(family=DISPLAY_FONT, size=16, weight="bold"),
                text_color=c["ink"],
                anchor="w",
            ).pack(side="left", anchor="s")
        else:
            ctk.CTkLabel(
                header,
                text=heading_text(title),
                font=ctk.CTkFont(family=DISPLAY_FONT, size=16, weight="bold"),
                text_color=c["ink"],
                anchor="w",
            ).pack(side="left", anchor="s")
        sub_label = None
        if subtitle:
            sub_label = ctk.CTkLabel(
                parent,
                text=subtitle,
                font=ctk.CTkFont(family=UI_FONT, size=10),
                text_color=c["muted"],
                anchor="w",
                justify="left",
                wraplength=max(300, self._width - 130),
            )
            sub_label.pack(fill="x", pady=(3, 9))
            self._wrap_labels.append(sub_label)
        return header, sub_label

    def _primary_button(
        self, parent: object, text: str, command: Callable[[], None], *, width: int = 130, height: int = 34
    ) -> ctk.CTkButton:
        c = self.c
        return ctk.CTkButton(
            parent,
            text=text,
            width=width,
            height=height,
            corner_radius=RADIUS_CONTROL,
            border_width=0,
            fg_color=c["accent"],
            hover_color=c["accent_hover"],
            text_color=c["accent_fg"],
            text_color_disabled=c["muted"],
            font=ctk.CTkFont(family=UI_FONT, size=11, weight="bold"),
            command=command,
        )

    def _secondary_button(
        self, parent: object, text: str, command: Callable[[], None], *, width: int = 112, height: int = 34
    ) -> ctk.CTkButton:
        c = self.c
        return ctk.CTkButton(
            parent,
            text=text,
            width=width,
            height=height,
            corner_radius=RADIUS_CONTROL,
            border_width=1,
            border_color=c["rule"],
            fg_color="transparent",
            hover_color=c["panel_alt"],
            text_color=c["ink"],
            text_color_disabled=c["muted"],
            font=ctk.CTkFont(family=UI_FONT, size=10, weight="bold"),
            command=command,
        )

    def _mini_button(
        self,
        parent: object,
        text: str,
        command: Callable[[], None],
        *,
        primary: bool = False,
        tone: str = "normal",
        width: int = 68,
    ) -> ctk.CTkButton:
        c = self.c
        fg = c["accent"] if primary else "transparent"
        hover = c["accent_hover"] if primary else c["panel_alt"]
        fg_text = c["accent_fg"] if primary else c["ink"]
        border = c["accent"] if primary else c["bg"]
        if tone == "danger":
            fg = "transparent"
            hover = c["error_bg"]
            fg_text = c["error_fg"]
            border = c["bg"]
        return ctk.CTkButton(
            parent,
            text=text,
            width=width,
            height=26,
            corner_radius=3,
            border_width=0,
            border_color=border,
            fg_color=fg,
            hover_color=hover,
            text_color=fg_text,
            text_color_disabled=c["muted"],
            font=ctk.CTkFont(family=UI_FONT, size=9, weight="bold"),
            command=command,
        )

    def _option_menu(
        self,
        parent: object,
        variable: tk.StringVar,
        values: list[str] | tuple[str, ...],
        command: Callable[[str], None],
        *,
        width: int = 130,
        height: int = 30,
        font_size: int = 11,
        surface: str = "card",
    ) -> ctk.CTkOptionMenu:
        c = self.c
        return ctk.CTkOptionMenu(
            parent,
            values=list(values),
            variable=variable,
            command=command,
            width=width,
            height=height,
            corner_radius=4,
            fg_color=c["bg"] if surface == "row" else c["panel_alt"],
            button_color=c["bg"] if surface == "row" else c["menu_button"],
            button_hover_color=c["panel_alt"] if surface == "row" else c["menu_hover"],
            text_color=c["ink"],
            text_color_disabled=c["muted"],
            dropdown_fg_color=c["dropdown"],
            dropdown_hover_color=c["dropdown_hover"],
            dropdown_text_color=c["ink"],
            font=ctk.CTkFont(family=UI_FONT, size=font_size),
            dropdown_font=ctk.CTkFont(family=UI_FONT, size=font_size),
            dynamic_resizing=False,
        )

    def _checkbox(
        self,
        parent: object,
        text: str,
        variable: tk.BooleanVar,
        command: Callable[[], None],
        *,
        font_size: int = 12,
    ) -> ctk.CTkCheckBox:
        c = self.c
        return ctk.CTkCheckBox(
            parent,
            text=text,
            variable=variable,
            onvalue=True,
            offvalue=False,
            command=command,
            checkbox_width=18,
            checkbox_height=18,
            corner_radius=3,
            border_width=2,
            border_color=c["placeholder"],
            fg_color=c["accent"],
            hover_color=c["accent_hover"],
            checkmark_color=c["on_accent"],
            text_color=c["ink"],
            font=ctk.CTkFont(family=UI_FONT, size=font_size),
        )

    def _entry(
        self,
        parent: object,
        variable: tk.StringVar,
        *,
        placeholder: str = "",
        height: int = 34,
    ) -> ctk.CTkEntry:
        c = self.c
        return ctk.CTkEntry(
            parent,
            textvariable=variable,
            placeholder_text=placeholder,
            height=height,
            corner_radius=4,
            border_width=1,
            border_color=c["input_border"],
            fg_color=c["input"],
            text_color=c["ink"],
            placeholder_text_color=c["placeholder"],
            font=ctk.CTkFont(family=UI_FONT, size=12),
        )

    # --------------------------------------------------------------- layout
    def _build_ui(self) -> None:
        self._wrap_labels = []
        self._build_header_card()
        self._build_add_card()
        self._build_overview_card()
        self._build_queue_card()
        self._build_settings_card()
        self._build_notifications_card()
        self._build_history_card()
        ctk.CTkLabel(
            self,
            text=(
                "Queue links are resolved anonymously without browser cookies. Provider API tokens stay "
                "out of logs and are removed from every download-manager process. Completed, failed and "
                "cancelled results are kept in local queue history."
            ),
            font=ctk.CTkFont(family=MONO_FONT, size=9),
            text_color=self.c["text_dim"],
            anchor="center",
            justify="center",
            wraplength=max(300, self._width - 80),
        ).pack(fill="x", padx=28, pady=(12, 18))
        self._wrap_labels.append(self.winfo_children()[-1])  # type: ignore[arg-type]

    def _build_header_card(self) -> None:
        _card, inner = self._card(top_pad=4)
        header, subtitle = self._section_header(
            inner,
            "SYSTEM / QUEUE ENGINE",
            (
                "Resolve links anonymously, schedule real transfers and track actual manager state. "
                "A process launch is never reported as a completed download."
            ),
        )
        _ = subtitle
        self.theme_button = self._secondary_button(
            header,
            "Light theme" if self._theme == "dark" else "Dark theme",
            self._toggle_theme,
            width=104,
            height=27,
        )
        self.theme_button.pack(side="right")
        self.refresh_button = self._secondary_button(
            header, "Refresh managers", self._on_refresh_managers, width=128, height=27
        )
        self.refresh_button.pack(side="right", padx=(0, 8))
        self.managers_status = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        self.managers_status.pack(fill="x", pady=(0, 0))
        self._wrap_labels.append(self.managers_status)

    def _build_add_card(self) -> None:
        _card, inner = self._card()
        self._section_header(
            inner,
            "01 / ADD DOWNLOADS",
            (
                "Paste one or more links, one per line. Each item can use a different manager and priority. "
                "Supported hosts and direct file links are accepted."
            ),
        )
        form = ctk.CTkFrame(inner, fg_color="transparent")
        form.pack(fill="x")
        form.grid_columnconfigure(0, weight=1)
        form.grid_columnconfigure(1, weight=0)

        left = ctk.CTkFrame(form, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            left,
            text="LINKS (ONE PER LINE)",
            font=ctk.CTkFont(family=MONO_FONT, size=8, weight="bold"),
            text_color=self.c["text_dim"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))
        self.add_box = ctk.CTkTextbox(
            left,
            height=76,
            corner_radius=4,
            border_width=1,
            border_color=self.c["input_border"],
            fg_color=self.c["input"],
            text_color=self.c["ink"],
            font=ctk.CTkFont(family=MONO_FONT, size=10),
            wrap="word",
        )
        self.add_box.grid(row=1, column=0, sticky="ew")
        if self._add_text:
            self.add_box.insert("1.0", self._add_text)

        right = ctk.CTkFrame(form, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew")
        ctk.CTkLabel(
            right,
            text="MANAGER",
            font=ctk.CTkFont(family=MONO_FONT, size=8, weight="bold"),
            text_color=self.c["text_dim"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))
        default_manager = self.engine.settings.default_manager
        if default_manager == AUTO_MANAGER:
            default_label = AUTO_MANAGER_LABEL
        elif default_manager in MANAGER_TO_LABEL:
            default_label = MANAGER_TO_LABEL[default_manager]
        else:
            default_label = AUTO_MANAGER_LABEL
        self.default_manager_var = tk.StringVar(value=default_label)
        self.default_manager_menu = self._option_menu(
            right,
            self.default_manager_var,
            list(MANAGER_OPTION_LABELS),
            self._on_default_manager_changed,
            width=184,
            height=30,
        )
        self.default_manager_menu.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        ctk.CTkLabel(
            right,
            text="PRIORITY",
            font=ctk.CTkFont(family=MONO_FONT, size=8, weight="bold"),
            text_color=self.c["text_dim"],
            anchor="w",
        ).grid(row=2, column=0, sticky="w", pady=(2, 4))
        self.default_priority_var = tk.StringVar(value="Normal")
        self.default_priority_menu = self._option_menu(
            right,
            self.default_priority_var,
            list(PRIORITY_ORDER),
            lambda _value: None,
            width=184,
            height=30,
        )
        self.default_priority_menu.grid(row=3, column=0, sticky="ew")

        actions = ctk.CTkFrame(inner, fg_color="transparent")
        actions.pack(fill="x", pady=(10, 0))
        self.add_button = self._primary_button(actions, "Add to queue", self._on_add_links, width=128, height=36)
        self.add_button.pack(side="left")
        self.add_resolved_button = self._secondary_button(
            actions, "Add current resolved link", self._on_add_resolved, width=184, height=36
        )
        self.add_resolved_button.pack(side="left", padx=(8, 0))
        self.add_resolved_button.configure(state="disabled")
        self.add_status = ctk.CTkLabel(
            actions,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=420,
        )
        self.add_status.pack(side="left", padx=(12, 0), fill="x", expand=True)
        self._wrap_labels.append(self.add_status)
        self.routing_hint = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        self.routing_hint.pack(fill="x", pady=(6, 0))
        self._wrap_labels.append(self.routing_hint)

    def _build_overview_card(self) -> None:
        _card, inner = self._card()
        header, _ = self._section_header(inner, "02 / QUEUE MONITOR")
        self.overview_badge = ctk.CTkLabel(
            header,
            text="IDLE",
            font=ctk.CTkFont(family=MONO_FONT, size=9, weight="bold"),
            text_color=self.c["muted"],
            fg_color="transparent",
            corner_radius=0,
            height=20,
            width=84,
        )
        self.overview_badge.pack(side="right")
        self.overall_title = ctk.CTkLabel(
            inner,
            text="No downloads in the queue",
            font=ctk.CTkFont(family=DISPLAY_FONT, size=22, weight="bold"),
            text_color=self.c["ink"],
            anchor="w",
        )
        self.overall_title.pack(fill="x", pady=(2, 2))
        self.overall_bar = ctk.CTkProgressBar(
            inner, height=5, corner_radius=0, fg_color=self.c["track"], progress_color=self.c["accent"]
        )
        self.overall_bar.pack(fill="x", pady=(5, 3))
        self.overall_bar.set(0.0)
        self.status_strip = tk.Canvas(
            inner, height=4, bg=self.c["bg"], highlightthickness=0, bd=0
        )
        self.status_strip.pack(fill="x", pady=(0, 6))
        self.status_strip.bind("<Configure>", lambda _e: self._draw_status_strip())
        self.overall_counts = ctk.CTkLabel(
            inner,
            text="0 active · 0 waiting · 0 paused · 0 completed · 0 failed",
            font=ctk.CTkFont(family=MONO_FONT, size=9),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        self.overall_counts.pack(fill="x")
        self.overall_stats = ctk.CTkLabel(
            inner,
            text="Overall progress 0% · Speed 0.00 MiB/s · ETA —",
            font=ctk.CTkFont(family=DISPLAY_FONT, size=14, weight="bold"),
            text_color=self.c["ink"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        self.overall_stats.pack(fill="x", pady=(1, 8))
        self._wrap_labels.extend([self.overall_counts, self.overall_stats])

        controls = ctk.CTkFrame(inner, fg_color="transparent")
        controls.pack(fill="x")
        self.pause_all_button = self._secondary_button(controls, "Pause all", self._on_pause_all, width=92, height=32)
        self.pause_all_button.pack(side="left")
        self.resume_all_button = self._secondary_button(controls, "Resume all", self._on_resume_all, width=98, height=32)
        self.resume_all_button.pack(side="left", padx=(6, 0))
        self.clear_completed_button = self._secondary_button(
            controls, "Clear completed", self._on_clear_completed, width=124, height=32
        )
        self.clear_completed_button.pack(side="left", padx=(6, 0))

        search_row = ctk.CTkFrame(inner, fg_color="transparent")
        search_row.pack(fill="x", pady=(8, 0))
        ctk.CTkLabel(
            search_row,
            text="SEARCH",
            font=ctk.CTkFont(family=MONO_FONT, size=8, weight="bold"),
            text_color=self.c["text_dim"],
            anchor="w",
        ).pack(side="left", padx=(0, 7))
        self.search_var = tk.StringVar(value=self._search_text)
        self.search_entry = self._entry(
            search_row, self.search_var, placeholder="Name, filename, provider or host", height=32
        )
        self.search_entry.pack(side="left", fill="x", expand=True)
        self.search_entry.bind("<KeyRelease>", self._on_search_changed)
        ctk.CTkLabel(
            search_row,
            text="FILTER",
            font=ctk.CTkFont(family=MONO_FONT, size=8, weight="bold"),
            text_color=self.c["text_dim"],
            anchor="w",
        ).pack(side="left", padx=(10, 7))
        self.filter_var = tk.StringVar(value=self._filter_value)
        self.filter_menu = self._option_menu(
            search_row, self.filter_var, FILTER_OPTIONS, self._on_filter_changed, width=122, height=32
        )
        self.filter_menu.pack(side="left")
        self.filter_count = ctk.CTkLabel(
            search_row,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=self.c["muted"],
            anchor="e",
        )
        self.filter_count.pack(side="left", padx=(8, 0))

        self.notification_banner = ctk.CTkFrame(inner, fg_color="transparent", corner_radius=0)
        self.notification_banner.pack(fill="x", pady=(10, 0))
        self.notification_rule = ctk.CTkFrame(
            self.notification_banner, width=3, height=1, fg_color=self.c["info"], corner_radius=0
        )
        self.notification_rule.pack(side="left", fill="y")
        self.notification_rule.pack_propagate(False)
        banner_inner = ctk.CTkFrame(self.notification_banner, fg_color="transparent")
        banner_inner.pack(side="left", fill="x", expand=True, padx=(11, 0), pady=(3, 4))
        self.banner_title = ctk.CTkLabel(
            banner_inner,
            text="No notifications yet",
            font=ctk.CTkFont(family=DISPLAY_FONT, size=12, weight="bold"),
            text_color=self.c["info"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 150),
        )
        self.banner_title.pack(fill="x")
        self.banner_message = ctk.CTkLabel(
            banner_inner,
            text="Download events that you enable will appear here.",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["text"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 150),
        )
        self.banner_message.pack(fill="x", pady=(1, 0))
        self._wrap_labels.extend([self.banner_title, self.banner_message])

    def _build_queue_card(self) -> None:
        _card, inner = self._card()
        header, subtitle = self._section_header(
            inner,
            "03 / TRANSFER LEDGER",
            (
                "Rows show provider, manager, size, progress, speed, ETA and status. Drag the left handle "
                "to reorder. High priority runs before Normal and Low."
            ),
        )
        _ = subtitle
        self.queue_hint = ctk.CTkLabel(
            header,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["muted"],
            anchor="e",
            justify="right",
            wraplength=380,
        )
        self.queue_hint.pack(side="right")
        self._wrap_labels.append(self.queue_hint)
        self.rows_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.rows_frame.pack(fill="x", pady=(2, 0))
        self.empty_label = ctk.CTkLabel(
            inner,
            text="No downloads in the queue yet. Paste one or more links above and select Add to queue.",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        self.empty_label.pack(fill="x", pady=(4, 2))
        self._wrap_labels.append(self.empty_label)

    def _build_settings_card(self) -> None:
        _card, inner = self._card()
        self._section_header(
            inner,
            "04 / SCHEDULING & DESTINATION",
            (
                "Limits apply when a download starts. Sequential mode runs one download at a time. Limits "
                "per host reduce rapid repeated requests to one hosting provider."
            ),
        )
        settings = self.engine.settings
        grid = ctk.CTkFrame(inner, fg_color="transparent")
        grid.pack(fill="x")
        grid.grid_columnconfigure(1, weight=1)
        grid.grid_columnconfigure(3, weight=1)
        label_font = ctk.CTkFont(family=UI_FONT, size=11)

        def label(text: str, row: int, column: int) -> None:
            ctk.CTkLabel(grid, text=text, font=label_font, text_color=self.c["muted"], anchor="w").grid(
                row=row, column=column, sticky="w", pady=4, padx=(0, 8)
            )

        label("Download folder", 0, 0)
        dir_row = ctk.CTkFrame(grid, fg_color="transparent")
        dir_row.grid(row=0, column=1, columnspan=3, sticky="ew", pady=4)
        dir_row.grid_columnconfigure(0, weight=1)
        self.download_dir_var = tk.StringVar(value=settings.download_dir)
        self.download_dir_entry = self._entry(dir_row, self.download_dir_var, height=32)
        self.download_dir_entry.grid(row=0, column=0, sticky="ew")
        self.download_dir_entry.bind("<FocusOut>", self._on_settings_event)
        self.download_dir_entry.bind("<Return>", self._on_settings_event)
        self.browse_dir_button = self._secondary_button(
            dir_row, "Browse folder", self._on_browse_folder, width=106, height=32
        )
        self.browse_dir_button.grid(row=0, column=1, padx=(8, 0))

        self.mode_var = tk.StringVar(value="Sequential" if settings.mode == "sequential" else "Parallel")
        label("Download mode", 1, 0)
        self.mode_menu = self._option_menu(
            grid, self.mode_var, ["Parallel", "Sequential"], self._on_settings_changed, width=126, height=32
        )
        self.mode_menu.grid(row=1, column=1, sticky="w", pady=4, padx=(0, 18))
        self.max_simultaneous_var = tk.StringVar(value=str(settings.max_simultaneous))
        label("Maximum simultaneous downloads", 1, 2)
        self.max_simultaneous_menu = self._option_menu(
            grid, self.max_simultaneous_var, SIMULTANEOUS_OPTIONS, self._on_settings_changed, width=84, height=32
        )
        self.max_simultaneous_menu.grid(row=1, column=3, sticky="w", pady=4)

        self.connections_var = tk.StringVar(value=str(settings.connections_per_download))
        label("Connections per download", 2, 0)
        self.connections_menu = self._option_menu(
            grid, self.connections_var, CONNECTION_OPTIONS, self._on_settings_changed, width=126, height=32
        )
        self.connections_menu.grid(row=2, column=1, sticky="w", pady=4, padx=(0, 18))
        self.max_per_host_var = tk.StringVar(value=str(settings.max_per_host))
        label("Max active downloads per host", 2, 2)
        self.max_per_host_menu = self._option_menu(
            grid, self.max_per_host_var, HOST_OPTIONS, self._on_settings_changed, width=84, height=32
        )
        self.max_per_host_menu.grid(row=2, column=3, sticky="w", pady=4)

        self.retry_limit_var = tk.StringVar(value=str(settings.retry_limit))
        label("Automatic retry limit", 3, 0)
        self.retry_limit_menu = self._option_menu(
            grid, self.retry_limit_var, RETRY_LIMIT_OPTIONS, self._on_settings_changed, width=126, height=32
        )
        self.retry_limit_menu.grid(row=3, column=1, sticky="w", pady=4, padx=(0, 18))
        interval_value = str(int(settings.retry_interval_seconds))
        self.retry_interval_var = tk.StringVar(
            value=interval_value if interval_value in RETRY_INTERVAL_OPTIONS else "10"
        )
        label("Retry interval (seconds)", 3, 2)
        self.retry_interval_menu = self._option_menu(
            grid, self.retry_interval_var, RETRY_INTERVAL_OPTIONS, self._on_settings_changed, width=84, height=32
        )
        self.retry_interval_menu.grid(row=3, column=3, sticky="w", pady=4)

        label("Auto routing preference", 4, 0)
        self.routing_pref_var = tk.StringVar(
            value=ROUTING_PREFERENCE_LABELS.get(settings.routing_preference, "Balanced")
        )
        self.routing_pref_menu = self._option_menu(
            grid,
            self.routing_pref_var,
            [ROUTING_PREFERENCE_LABELS[key] for key in ROUTING_PREFERENCES],
            self._on_settings_changed,
            width=196,
            height=32,
        )
        self.routing_pref_menu.grid(row=4, column=1, sticky="w", pady=4, padx=(0, 18))
        self.routing_help_label = ctk.CTkLabel(
            grid,
            text="Used only when Manager is Auto (recommended).",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=280,
        )
        self.routing_help_label.grid(row=4, column=2, columnspan=2, sticky="w", pady=4)
        self._wrap_labels.append(self.routing_help_label)

        checks = ctk.CTkFrame(inner, fg_color="transparent")
        checks.pack(fill="x", pady=(8, 0))
        self.auto_retry_var = tk.BooleanVar(value=settings.auto_retry)
        self.auto_retry_check = self._checkbox(
            checks, "Retry temporary failures automatically", self.auto_retry_var, self._on_settings_changed
        )
        self.auto_retry_check.pack(side="left", padx=(0, 18))
        self.organize_var = tk.BooleanVar(value=settings.organize_by_provider)
        self.organize_check = self._checkbox(
            checks, "Organize folders by hosting provider", self.organize_var, self._on_settings_changed
        )
        self.organize_check.pack(side="left", padx=(0, 18))
        self.delete_temp_var = tk.BooleanVar(value=settings.delete_temp_on_cancel)
        self.delete_temp_check = self._checkbox(
            checks, "Delete temporary files on cancel", self.delete_temp_var, self._on_settings_changed
        )
        self.delete_temp_check.pack(side="left")

        settings_help = ctk.CTkLabel(
            inner,
            text=(
                "Existing files are never overwritten: duplicate names get a number such as “file (1).bin”. "
                "Partial files are kept on pause, failure and app close. Connections apply to aria2c, Motrix "
                "and JDownloader 2 FolderWatch; IDM uses its own settings, and FDM and JDownloader LinkGrabber "
                "do not accept a connection limit."
            ),
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        settings_help.pack(fill="x", pady=(8, 0))
        self._wrap_labels.append(settings_help)
        self.settings_note = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=self.c["error_fg"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        self.settings_note.pack(fill="x", pady=(4, 0))
        self.settings_note.pack_forget()

    def _build_notifications_card(self) -> None:
        _card, inner = self._card()
        header, _ = self._section_header(
            inner,
            "05 / EVENT FEED",
            "Choose which events create an in-app notification. The latest event appears in the Queue monitor above.",
        )
        self.clear_notifications_button = self._secondary_button(
            header, "Clear notifications", self._on_clear_notifications, width=132, height=26
        )
        self.clear_notifications_button.pack(side="right")
        self.notif_list_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.notif_list_frame.pack(fill="x", pady=(0, 6))
        prefs = ctk.CTkFrame(inner, fg_color="transparent")
        prefs.pack(fill="x")
        self.notif_vars: dict[str, tk.BooleanVar] = {}
        for index, (kind, label_text) in enumerate(NOTIFICATION_PREFS):
            var = tk.BooleanVar(value=bool(getattr(self.engine.settings, f"notify_{kind}")))
            self.notif_vars[kind] = var
            checkbox = self._checkbox(
                prefs, label_text, var, lambda: self._on_notification_prefs_changed(), font_size=11
            )
            checkbox.grid(row=index // 3, column=index % 3, sticky="w", padx=(0, 16), pady=3)

    def _build_history_card(self) -> None:
        _card, inner = self._card(bottom_pad=8)
        header, _ = self._section_header(
            inner,
            "06 / SAVED HISTORY",
            (
                "Completed, failed and cancelled downloads are saved locally. Clearing history never deletes "
                "downloaded files."
            ),
        )
        self.clear_history_button = self._secondary_button(
            header, "Clear history", self._on_clear_history, width=104, height=26
        )
        self.clear_history_button.pack(side="right")
        self.history_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.history_frame.pack(fill="x")

    # -------------------------------------------------------------- managers
    def _refresh_managers_ui(self) -> None:
        infos = self.engine.available_managers()
        self._manager_infos = {getattr(info, "id", ""): info for info in infos}
        self._manager_available = {
            key: bool(getattr(info, "ready", False) and getattr(info, "executable", None))
            for key, info in self._manager_infos.items()
        }
        if not hasattr(self, "managers_status"):
            return
        ready: list[str] = []
        missing: list[str] = []
        for manager_id in MANAGER_ORDER:
            name = manager_display_name(manager_id)
            if self._manager_available.get(manager_id):
                ready.append(name)
            else:
                missing.append(name)
        parts: list[str] = []
        if ready:
            parts.append("Ready: " + ", ".join(ready) + ".")
        if missing:
            parts.append("Not found or not ready: " + ", ".join(missing) + ". Queue items for a missing manager fail with a note.")
        parts.append("Program paths come from the Benchmark tab.")
        self.managers_status.configure(text=" ".join(parts))
        self._update_routing_hint()

    def _on_refresh_managers(self) -> None:
        self._sync_manual_paths()
        self._refresh_managers_ui()
        self._set_add_status("Manager detection refreshed.", "muted")

    def _on_default_manager_changed(self, choice: str) -> None:
        manager_id = LABEL_TO_MANAGER.get(choice, AUTO_MANAGER)
        try:
            self.engine.update_settings({"default_manager": manager_id})
        except QueueError as exc:
            self._set_add_status(exc.message, "error")
        if manager_id == AUTO_MANAGER:
            self._set_add_status("Auto routing is on. New downloads use the recommended ready manager.", "muted")
        else:
            self._set_add_status(
                f"Manual override: new downloads will use {manager_display_name(manager_id)}.", "muted"
            )
        self._update_routing_hint()

    # ---------------------------------------------------------------- adding
    def _set_add_status(self, text: str, tone: str = "muted") -> None:
        if not hasattr(self, "add_status") or not self.add_status.winfo_exists():
            return
        colors = {
            "muted": self.c["muted"],
            "ok": self.c["success_fg"],
            "error": self.c["error_fg"],
            "info": self.c["info_fg"],
        }
        self.add_status.configure(text=text, text_color=colors.get(tone, self.c["muted"]))

    def _selected_add_manager(self) -> str:
        return LABEL_TO_MANAGER.get(self.default_manager_var.get(), AUTO_MANAGER)

    def _update_routing_hint(self) -> None:
        hint = getattr(self, "routing_hint", None)
        if hint is None or not hint.winfo_exists():
            return
        manager_id = self._selected_add_manager()
        if manager_id != AUTO_MANAGER:
            hint.configure(
                text=(
                    f"Manual override is active: new downloads use {manager_display_name(manager_id)}. "
                    "Select Auto (recommended) to use automatic routing again."
                ),
                text_color=self.c["muted"],
            )
            return
        try:
            cached_infos = list(self._manager_infos.values()) or None
            recommendation = self.engine.recommend_manager(manager_infos=cached_infos)
        except Exception:
            recommendation = None
        if recommendation is None or not recommendation.manager_id:
            text = (
                "Auto routing: no ready download manager was found. Set a program path or install "
                "a manager, or select a manager to override."
            )
        else:
            text = (
                f"Auto routing now recommends {recommendation.manager_name}: {recommendation.reason}. "
                "Select a manager to override."
            )
        hint.configure(text=text, text_color=self.c["muted"])

    def _on_add_links(self) -> None:
        try:
            text = self.add_box.get("1.0", "end-1c")
        except Exception:
            text = ""
        self._add_text = text
        priority = self.default_priority_var.get()
        selected_manager = self._selected_add_manager()
        try:
            report = self.engine.add_links_with_report(
                text, manager_id=selected_manager, priority=priority
            )
        except QueueError as exc:
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            self._set_add_status(message, "error")
            return
        added = report.added
        skipped_note = ""
        if report.skipped_count:
            skipped_note = f" {report.skipped_count} duplicate(s) skipped."
        if not added:
            if report.skipped:
                message = f"No links were added: {report.skipped_count} duplicate(s) skipped. {report.skipped[0].message}"
            else:
                message = "No links were added to the queue."
            self._set_add_status(message, "error")
            return
        self._add_text = ""
        try:
            self.add_box.delete("1.0", "end")
        except Exception:
            pass
        if selected_manager == AUTO_MANAGER:
            names: list[str] = []
            for item in added:
                name = manager_display_name(item.manager_id)
                if name not in names:
                    names.append(name)
            message = f"Added {len(added)} download(s) with auto routing: {', '.join(names) or 'aria2c'}."
        else:
            message = f"Added {len(added)} download(s) to the queue."
        if skipped_note:
            message += skipped_note
        if report.flagged_count:
            message += f" {report.flagged_count} possible previous file match(es) noted."
        self._set_add_status(message, "ok")
        self._update_routing_hint()
        self._row_signature = None
        self.poll(force=True)

    def _on_add_resolved(
        self, manager_id: str | None = None, priority: str | None = None
    ) -> None:
        result = self._get_result()
        selected_manager = manager_id or self._selected_add_manager()
        try:
            item = self.engine.add_resolved(
                result,
                manager_id=selected_manager,
                priority=priority or self.default_priority_var.get(),
            )
        except QueueError as exc:
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            self._set_add_status(message, "error")
            return
        if str(selected_manager).strip().lower() == AUTO_MANAGER:
            message = f"Added “{item.filename}” with auto routing: {manager_display_name(item.manager_id)}."
        else:
            message = f"Added “{item.filename}” to the queue."
        if any(note.startswith("Duplicate check:") for note in item.notes):
            message += " Possible previous file match noted."
        self._set_add_status(message, "ok")
        self._update_routing_hint()
        self._row_signature = None
        self.poll(force=True)

    def set_destination(self, path: str) -> str | None:
        """Update the shared queue download folder; return an error message or None."""
        try:
            updated = self.engine.update_settings({"download_dir": str(path)})
        except QueueError as exc:
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            self._set_add_status(message, "error")
            return message
        if hasattr(self, "download_dir_var") and self.download_dir_var is not None:
            try:
                self.download_dir_var.set(updated.download_dir)
            except Exception:
                pass
        if hasattr(self, "settings_note") and self.settings_note.winfo_exists():
            try:
                self.settings_note.pack_forget()
            except Exception:
                pass
        self._set_add_status(f"New downloads will be saved to {updated.download_dir}.", "muted")
        return None

    def on_resolved(self, result: object | None) -> None:
        ready = bool(
            result is not None
            and getattr(result, "state", None) is ResolveState.READY
            and getattr(result, "final_url", "")
        )
        self._has_resolved = ready
        if hasattr(self, "add_resolved_button") and self.add_resolved_button.winfo_exists():
            self.add_resolved_button.configure(state="normal" if ready else "disabled")

    # -------------------------------------------------------------- overview
    def _on_search_changed(self, _event: object = None) -> None:
        self._search_text = self.search_var.get().strip().lower()
        self._row_signature = None
        self.poll(force=True)

    def _on_filter_changed(self, choice: str) -> None:
        self._filter_value = choice if choice in FILTER_OPTIONS else "All"
        self._row_signature = None
        self.poll(force=True)

    def _run_action(self, result: object, *, success: str = "") -> None:
        if isinstance(result, str) and result:
            self._set_queue_hint(result, "error")
        elif success:
            self._set_queue_hint(success, "ok")
        else:
            self._set_queue_hint("", "muted")
        self._row_signature = None
        self.poll(force=True)

    def _set_queue_hint(self, text: str, tone: str = "muted") -> None:
        if not hasattr(self, "queue_hint") or not self.queue_hint.winfo_exists():
            return
        colors = {
            "muted": self.c["muted"],
            "ok": self.c["success_fg"],
            "error": self.c["error_fg"],
        }
        self.queue_hint.configure(text=text, text_color=colors.get(tone, self.c["muted"]))

    def _on_pause_all(self) -> None:
        self._run_action(self.engine.pause_all())

    def _on_resume_all(self) -> None:
        self._run_action(self.engine.resume_all())

    def _on_clear_completed(self) -> None:
        count = self.engine.clear_completed()
        self._run_action("", success=f"Removed {count} completed download(s) from the queue." if count else "")

    # ------------------------------------------------------------- settings
    def _on_browse_folder(self) -> None:
        current = self.download_dir_var.get().strip()
        options: dict[str, object] = {
            "parent": self.winfo_toplevel(),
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
        if chosen:
            self.download_dir_var.set(chosen)
            self._on_settings_changed()

    def _settings_payload(self) -> dict[str, object]:
        def as_int(value: str, default: int) -> int:
            try:
                return int(value)
            except (TypeError, ValueError):
                return default

        return {
            "download_dir": self.download_dir_var.get().strip(),
            "mode": "sequential" if self.mode_var.get() == "Sequential" else "parallel",
            "max_simultaneous": as_int(self.max_simultaneous_var.get(), 2),
            "connections_per_download": as_int(self.connections_var.get(), 4),
            "max_per_host": as_int(self.max_per_host_var.get(), 1),
            "auto_retry": bool(self.auto_retry_var.get()),
            "retry_limit": as_int(self.retry_limit_var.get(), 2),
            "retry_interval_seconds": as_int(self.retry_interval_var.get(), 10),
            "organize_by_provider": bool(self.organize_var.get()),
            "delete_temp_on_cancel": bool(self.delete_temp_var.get()),
            "routing_preference": ROUTING_LABEL_TO_PREFERENCE.get(
                self.routing_pref_var.get(), "balanced"
            ),
        }

    def _on_settings_event(self, _event: object = None) -> None:
        self._on_settings_changed()

    def _on_settings_changed(self, _value: object = None) -> None:
        if self._loading_settings or self._closed:
            return
        try:
            self.engine.update_settings(self._settings_payload())
        except QueueError as exc:
            if hasattr(self, "settings_note") and self.settings_note.winfo_exists():
                self.settings_note.configure(text=exc.message)
                if not self.settings_note.winfo_manager():
                    self.settings_note.pack(fill="x", pady=(4, 0))
            return
        if hasattr(self, "settings_note") and self.settings_note.winfo_manager():
            self.settings_note.pack_forget()
        self._update_routing_hint()
        self._row_signature = None

    def _on_notification_prefs_changed(self) -> None:
        if self._loading_settings:
            return
        try:
            self.engine.update_settings(
                {f"notify_{kind}": bool(var.get()) for kind, var in self.notif_vars.items()}
            )
        except QueueError:
            pass

    def _on_clear_notifications(self) -> None:
        self.engine.clear_notifications()
        self._seen_notifications.clear()
        self._unread = 0
        self._notify_unread()
        self._notif_signature = None
        self._latest_notification_id = None
        self.poll(force=True)

    def _on_clear_history(self) -> None:
        self.engine.clear_history()
        self._history_signature = None
        self.poll(force=True)

    # --------------------------------------------------------------- queues
    def _action_buttons_for(self, item: QueueItem) -> list[tuple[str, Callable[[], None], bool, str]]:
        item_id = item.id
        if item.status in {"Waiting", "Resolving"}:
            return [
                ("Pause", lambda: self._run_action(self.engine.pause_item(item_id)), False, "normal"),
                ("Cancel", lambda: self._run_action(self.engine.cancel_item(item_id)), False, "normal"),
                ("Remove", lambda: self._run_action(self.engine.remove_item(item_id)), False, "danger"),
            ]
        if item.status == "Downloading":
            buttons: list[tuple[str, Callable[[], None], bool, str]] = []
            if item.manager_id in {"aria2", "motrix"} and item.tracking:
                buttons.append(("Pause", lambda: self._run_action(self.engine.pause_item(item_id)), False, "normal"))
            if not item.tracking:
                buttons.append(("Mark done", lambda: self._run_action(self.engine.mark_completed(item_id)), False, "normal"))
            buttons.append(("Cancel", lambda: self._run_action(self.engine.cancel_item(item_id)), False, "normal"))
            buttons.append(("Remove", lambda: self._run_action(self.engine.remove_item(item_id)), False, "danger"))
            return buttons
        if item.status == "Paused":
            return [
                ("Resume", lambda: self._run_action(self.engine.resume_item(item_id)), True, "normal"),
                ("Cancel", lambda: self._run_action(self.engine.cancel_item(item_id)), False, "normal"),
                ("Remove", lambda: self._run_action(self.engine.remove_item(item_id)), False, "danger"),
            ]
        if item.status == "Completed":
            return [
                ("Restart", lambda: self._run_action(self.engine.restart_item(item_id)), True, "normal"),
                ("Remove", lambda: self._run_action(self.engine.remove_item(item_id)), False, "danger"),
            ]
        if item.status == "Failed":
            return [
                ("Retry", lambda: self._run_action(self.engine.retry_item(item_id)), True, "normal"),
                ("Remove", lambda: self._run_action(self.engine.remove_item(item_id)), False, "danger"),
            ]
        return [("Remove", lambda: self._run_action(self.engine.remove_item(item_id)), False, "danger")]

    def _filtered_items(self, items: list[QueueItem]) -> list[QueueItem]:
        result: list[QueueItem] = []
        query = self._search_text
        for item in items:
            if self._filter_value != "All" and item.status != self._filter_value:
                continue
            if query:
                haystack = " ".join(
                    [
                        item.name,
                        item.filename,
                        item.provider,
                        item.host,
                        item.manager_id,
                        manager_display_name(item.manager_id) if item.manager_id else "",
                        item.status,
                    ]
                ).lower()
                if query not in haystack:
                    continue
            result.append(item)
        return result

    @staticmethod
    def _row_signature_for(item: QueueItem) -> tuple[object, ...]:
        return (
            item.id,
            item.status,
            item.manager_id,
            item.priority,
            item.error,
            item.status_detail,
            item.filename,
            item.source_filename,
            item.size_bytes,
            item.provider,
            item.notes[-1] if item.notes else "",
        )

    def _rebuild_rows(self, view: QueueView) -> None:
        for child in list(self.rows_frame.winfo_children()):
            child.destroy()
        self._row_widgets = {}
        self._row_order = []
        self._drag_highlight_id = None
        filtered = self._filtered_items(view.items)
        total = len(view.items)
        if hasattr(self, "filter_count") and self.filter_count.winfo_exists():
            self.filter_count.configure(text=f"{len(filtered)} of {total}" if total else "0")
        if hasattr(self, "empty_label") and self.empty_label.winfo_exists():
            if total == 0:
                self.empty_label.configure(
                    text="No downloads in the queue yet. Paste one or more links above and select Add to queue."
                )
            elif not filtered:
                self.empty_label.configure(text="No downloads match the current search or filter.")
            else:
                self.empty_label.configure(text="")
        if filtered:
            if hasattr(self, "empty_label") and self.empty_label.winfo_exists():
                self.empty_label.pack_forget()
        else:
            if hasattr(self, "empty_label") and self.empty_label.winfo_exists():
                if not self.empty_label.winfo_manager():
                    self.empty_label.pack(fill="x", pady=(4, 2))
        for item in filtered:
            self._make_row(item)
        self._row_signature = tuple(self._row_signature_for(item) for item in filtered)
        # Old rows carry Tk option-menu variables; finalize them on this thread.
        collect_tk_garbage()

    def _make_row(self, item: QueueItem) -> None:
        c = self.c
        wrap_main = max(220, self._width - 520)
        row = ctk.CTkFrame(
            self.rows_frame,
            fg_color="transparent",
            corner_radius=0,
            border_width=0,
            border_color=c["bg"],
        )
        row.pack(fill="x")
        row.grid_columnconfigure(2, weight=1)

        rail_key = {
            "Downloading": "accent",
            "Resolving": "info",
            "Waiting": "cyan",
            "Paused": "warning",
            "Completed": "success",
            "Failed": "error",
        }.get(item.status, "text_dim")
        rail = ctk.CTkFrame(row, width=2, height=24, fg_color=c[rail_key], corner_radius=0)
        rail.grid(row=0, column=0, rowspan=4, sticky="ns", pady=(10, 11))
        rail.grid_propagate(False)

        handle = ctk.CTkLabel(
            row,
            text="⋮⋮",
            width=22,
            font=ctk.CTkFont(family=MONO_FONT, size=13),
            text_color=c["text_dim"],
            cursor="fleur",
        )
        handle.grid(row=0, column=1, rowspan=4, sticky="n", padx=(5, 3), pady=(11, 6))
        handle.bind("<ButtonPress-1>", lambda event, iid=item.id: self._on_drag_start(event, iid))
        handle.bind("<B1-Motion>", self._on_drag_motion)
        handle.bind("<ButtonRelease-1>", self._on_drag_release)

        top = ctk.CTkFrame(row, fg_color="transparent")
        top.grid(row=0, column=2, sticky="ew", padx=(2, 10), pady=(11, 1))
        top.grid_columnconfigure(0, weight=1)
        name_label = ctk.CTkLabel(
            top,
            text=item.name or item.filename,
            font=ctk.CTkFont(family=UI_FONT, size=14, weight="bold"),
            text_color=c["ink"],
            anchor="w",
            justify="left",
            wraplength=wrap_main,
        )
        name_label.grid(row=0, column=0, sticky="w")
        file_label = ctk.CTkLabel(
            top,
            text=(
                f"{item.filename} · {item.provider or 'Unknown provider'} · {format_size(item.size_bytes)}"
            ),
            font=ctk.CTkFont(family=MONO_FONT, size=10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=wrap_main,
        )
        file_label.grid(row=1, column=0, sticky="w", pady=(2, 0))

        tone_bg, _tone_border, tone_fg = STATUS_TONES.get(item.status, ("cancelled_bg", "cancelled_border", "cancelled_fg"))
        _ = tone_bg
        status_label = ctk.CTkLabel(
            top,
            text=item.status.upper(),
            font=ctk.CTkFont(family=MONO_FONT, size=9, weight="bold"),
            text_color=c[tone_fg],
            fg_color="transparent",
            corner_radius=0,
            height=20,
            width=100,
        )
        status_label.grid(row=0, column=1, rowspan=2, sticky="ne", padx=(8, 0))

        meta = ctk.CTkFrame(row, fg_color="transparent")
        meta.grid(row=1, column=2, sticky="w", padx=(2, 8), pady=(1, 1))
        ctk.CTkLabel(
            meta, text="MANAGER", font=ctk.CTkFont(family=MONO_FONT, size=8, weight="bold"), text_color=c["text_dim"]
        ).pack(side="left", padx=(0, 5))
        manager_var = tk.StringVar(value=MANAGER_TO_LABEL.get(item.manager_id, MANAGER_TO_LABEL["aria2"]))
        manager_menu = self._option_menu(
            meta,
            manager_var,
            [MANAGER_TO_LABEL[key] for key in MANAGER_ORDER],
            lambda choice, iid=item.id: self._on_row_manager_changed(iid, choice),
            width=160,
            height=27,
            font_size=9,
            surface="row",
        )
        manager_menu.pack(side="left", padx=(0, 10))
        if item.status not in {"Waiting", "Failed", "Cancelled"}:
            manager_menu.configure(state="disabled")
        ctk.CTkLabel(
            meta, text="PRIORITY", font=ctk.CTkFont(family=MONO_FONT, size=8, weight="bold"), text_color=c["text_dim"]
        ).pack(side="left", padx=(0, 5))
        priority_var = tk.StringVar(value=item.priority)
        priority_menu = self._option_menu(
            meta,
            priority_var,
            list(PRIORITY_ORDER),
            lambda choice, iid=item.id: self._run_action(self.engine.set_priority(iid, choice)),
            width=80,
            height=27,
            font_size=9,
            surface="row",
        )
        priority_menu.pack(side="left")
        if item.status in {"Completed", "Failed", "Cancelled"}:
            priority_menu.configure(state="disabled")

        progress_row = ctk.CTkFrame(row, fg_color="transparent")
        progress_row.grid(row=2, column=2, sticky="ew", padx=(2, 8), pady=(4, 1))
        progress_row.grid_columnconfigure(0, weight=1)
        bar = ctk.CTkProgressBar(
            progress_row, height=4, corner_radius=0, fg_color=c["track"], progress_color=c["accent"]
        )
        bar.grid(row=0, column=0, sticky="ew")
        pct_label = ctk.CTkLabel(
            progress_row,
            text="—",
            font=ctk.CTkFont(family=DISPLAY_FONT, size=12, weight="bold"),
            text_color=c["ink"],
            anchor="e",
            width=64,
        )
        pct_label.grid(row=0, column=1, sticky="e", padx=(8, 10))
        speed_label = ctk.CTkLabel(
            progress_row,
            text="",
            font=ctk.CTkFont(family=MONO_FONT, size=10, weight="bold"),
            text_color=c["text"],
            anchor="e",
            width=216,
        )
        speed_label.grid(row=0, column=2, sticky="e")

        detail_text, detail_tone = self._detail_for(item)
        detail_label = ctk.CTkLabel(
            row,
            text=detail_text,
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=c[detail_tone],
            anchor="w",
            justify="left",
            wraplength=max(220, self._width - 480),
        )
        detail_label.grid(row=3, column=2, sticky="ew", padx=(2, 8), pady=(0, 8))

        actions = ctk.CTkFrame(row, fg_color="transparent")
        actions.grid(row=0, column=3, rowspan=4, sticky="en", padx=(0, 4), pady=(11, 0))
        for text, command, primary, tone in self._action_buttons_for(item):
            button = self._mini_button(
                actions,
                text,
                command,
                primary=primary,
                tone=tone,
                width=84 if len(text) > 8 else 68,
            )
            button.pack(side="left", padx=(0, 2))

        ctk.CTkFrame(row, height=1, fg_color=c["rule_soft"], corner_radius=0).grid(
            row=4, column=0, columnspan=4, sticky="ew"
        )

        widgets: dict[str, object] = {
            "frame": row,
            "name": name_label,
            "file": file_label,
            "status": status_label,
            "bar": bar,
            "percent": pct_label,
            "speed": speed_label,
            "detail": detail_label,
            "manager_var": manager_var,
            "priority_var": priority_var,
        }
        self._row_widgets[item.id] = widgets
        self._row_order.append((item.id, row))
        self._update_row_dynamic(item)

    def _detail_for(self, item: QueueItem) -> tuple[str, str]:
        if item.error:
            text = item.error
            if item.manual_action_required and "manual" not in text.lower() and "action" not in text.lower():
                text += " Manual action needed."
            return text, "error_fg"
        if item.status in {"Downloading", "Resolving"}:
            return item.status_detail, "muted"
        if item.notes:
            return item.notes[-1], "muted"
        return item.status_detail, "muted"

    def _update_row_dynamic(self, item: QueueItem) -> None:
        widgets = self._row_widgets.get(item.id)
        if not widgets:
            return
        c = self.c
        status = str(item.status or "")
        percent = item.progress_percent
        failed = status == "Failed"
        bar = widgets["bar"]
        if failed:
            bar.set(0.0)
        elif status == "Completed":
            bar.set(1.0)
        else:
            bar.set(max(0.0, min(1.0, (percent or 0.0) / 100.0)))
        if hasattr(bar, "configure"):
            if status == "Completed":
                bar.configure(progress_color=c["success_fg"])
            elif failed:
                bar.configure(progress_color=c["error_fg"])
            else:
                bar.configure(progress_color=c["accent"])
        pct = widgets["percent"]
        if failed:
            # A failed item is not finished: never show a full bar or 100%.
            pct.configure(text="FAILED", text_color=c["error_fg"])
        else:
            # Round down so an item that is not completed never shows 100%.
            pct_text = "—" if percent is None else f"{int(max(0.0, percent))}%"
            pct.configure(text=pct_text, text_color=c["ink"])
        speed_label = widgets["speed"]
        if item.status in {"Downloading", "Paused", "Waiting", "Resolving"}:
            if item.tracking:
                speed_text = f"Speed {format_speed(item.speed_mib_s)} · ETA {format_eta(item.eta_seconds)}"
            else:
                speed_text = "Speed — · ETA —"
        elif item.status == "Completed":
            speed_text = f"Completed · {format_speed(0)}"
        else:
            speed_text = ""
        speed_label.configure(text=speed_text)
        detail_text, detail_tone = self._detail_for(item)
        detail = widgets["detail"]
        if detail.cget("text") != detail_text:
            detail.configure(text=detail_text, text_color=c[detail_tone])

    # ------------------------------------------------------------ row events
    def _on_row_manager_changed(self, item_id: str, choice: str) -> None:
        manager_id = LABEL_TO_MANAGER.get(choice, "aria2")
        self._run_action(
            self.engine.set_manager(item_id, manager_id),
            success=f"Manager set to {manager_display_name(manager_id)}.",
        )

    # --------------------------------------------------------- drag and drop
    def _on_drag_start(self, event: object, item_id: str) -> str:
        self._drag_item_id = item_id
        self._drag_target = None
        self._set_drag_highlight(item_id)
        return "break"

    def _set_drag_highlight(self, item_id: str | None) -> None:
        if self._drag_highlight_id and self._drag_highlight_id != item_id:
            old = self._row_widgets.get(self._drag_highlight_id)
            if old and old["frame"].winfo_exists():
                old["frame"].configure(border_color=self.c["bg"], border_width=0)
        self._drag_highlight_id = item_id
        if item_id:
            current = self._row_widgets.get(item_id)
            if current and current["frame"].winfo_exists():
                current["frame"].configure(border_color=self.c["accent"], border_width=1)

    def _row_at_pointer(self, y_root: int) -> tuple[str, bool] | None:
        for item_id, frame in self._row_order:
            try:
                if not frame.winfo_exists():
                    continue
                top = frame.winfo_rooty()
                height = frame.winfo_height()
            except Exception:
                continue
            if top <= y_root <= top + height:
                return item_id, y_root > top + height / 2
        return None

    def _on_drag_motion(self, event: object) -> str:
        if not self._drag_item_id:
            return "break"
        target = self._row_at_pointer(int(getattr(event, "y_root", 0)))
        self._drag_target = target
        if target is None:
            self._set_drag_highlight(self._drag_item_id)
        elif target[0] == self._drag_item_id:
            self._set_drag_highlight(self._drag_item_id)
        else:
            self._set_drag_highlight(target[0])
        return "break"

    def _on_drag_release(self, event: object) -> str:
        dragged = self._drag_item_id
        self._drag_item_id = None
        self._drag_highlight_id = None
        if not dragged:
            return "break"
        for widgets in self._row_widgets.values():
            try:
                widgets["frame"].configure(border_color=self.c["bg"], border_width=0)
            except Exception:
                pass
        view = self.engine.snapshot()
        ids = [item.id for item in view.items]
        if dragged not in ids:
            self._drag_target = None
            return "break"
        target = self._row_at_pointer(int(getattr(event, "y_root", 0))) or self._drag_target
        self._drag_target = None
        if target is None:
            return "break"
        target_id, below = target
        if target_id == dragged or target_id not in ids:
            return "break"
        old_index = ids.index(dragged)
        target_index = ids.index(target_id)
        # Insertion index in the list after the dragged item is removed.
        if old_index < target_index:
            final_index = target_index if below else target_index - 1
        else:
            final_index = target_index + 1 if below else target_index
        self.engine.move_item(dragged, final_index)
        self._row_signature = None
        self.poll(force=True)
        return "break"

    # ---------------------------------------------------------- notifications
    def _notify_unread(self) -> None:
        if self._on_unread_change is not None:
            try:
                self._on_unread_change(self._unread)
            except Exception:
                pass

    def _update_notification_banner(self, view: QueueView) -> None:
        if not hasattr(self, "notification_banner") or not self.notification_banner.winfo_exists():
            return
        c = self.c
        if view.notifications:
            latest = view.notifications[0]
            tone = NOTIFICATION_TONES.get(latest.kind, ("info_bg", "info_border", "info_fg"))
            self.notification_banner.configure(fg_color="transparent")
            self.notification_rule.configure(fg_color=c[tone[2]])
            self.banner_title.configure(
                text=f"{latest.title} · {format_time(latest.created_at)}", text_color=c[tone[2]]
            )
            self.banner_message.configure(text=latest.message, text_color=c["text"])
        else:
            self.notification_banner.configure(fg_color="transparent")
            self.notification_rule.configure(fg_color=c["info"])
            self.banner_title.configure(text="No notifications yet", text_color=c["info"])
            self.banner_message.configure(
                text="Download events that you enable will appear here.", text_color=c["text"]
            )

    def _rebuild_notification_list(self, view: QueueView) -> None:
        if not hasattr(self, "notif_list_frame") or not self.notif_list_frame.winfo_exists():
            return
        for child in list(self.notif_list_frame.winfo_children()):
            child.destroy()
        notifications = view.notifications[:8]
        if not notifications:
            ctk.CTkLabel(
                self.notif_list_frame,
                text="No recent notifications.",
                font=ctk.CTkFont(family=UI_FONT, size=11),
                text_color=self.c["muted"],
                anchor="w",
            ).pack(fill="x", pady=1)
            return
        for notification in notifications:
            tone = NOTIFICATION_TONES.get(notification.kind, ("info_bg", "info_border", "info_fg"))
            ctk.CTkLabel(
                self.notif_list_frame,
                text=f"{format_time(notification.created_at)} · {notification.title} — {notification.message}",
                font=ctk.CTkFont(family=UI_FONT, size=11),
                text_color=self.c[tone[2]],
                anchor="w",
                justify="left",
                wraplength=max(300, self._width - 140),
            ).pack(fill="x", pady=1)
        self._notif_signature = tuple(n.id for n in notifications)

    def _rebuild_history(self, view: QueueView) -> None:
        if not hasattr(self, "history_frame") or not self.history_frame.winfo_exists():
            return
        for child in list(self.history_frame.winfo_children()):
            child.destroy()
        entries = view.history[:12]
        if not entries:
            ctk.CTkLabel(
                self.history_frame,
                text="No queue history yet.",
                font=ctk.CTkFont(family=UI_FONT, size=11),
                text_color=self.c["muted"],
                anchor="w",
            ).pack(fill="x", pady=1)
            self._history_signature = ()
            return
        for entry in entries:
            tone = {
                "Completed": "success_fg",
                "Failed": "error_fg",
                "Cancelled": "cancelled_fg",
            }.get(entry.status, "muted")
            manager_name = manager_display_name(entry.manager_id)
            text = (
                f"{format_time(entry.finished_at)} · {entry.status} · {entry.filename or entry.name} · "
                f"{manager_name} · {format_size(entry.size_bytes)}"
            )
            ctk.CTkLabel(
                self.history_frame,
                text=text,
                font=ctk.CTkFont(family=UI_FONT, size=11),
                text_color=self.c[tone],
                anchor="w",
                justify="left",
                wraplength=max(300, self._width - 140),
            ).pack(fill="x", pady=1)
        self._history_signature = tuple((entry.id, entry.status) for entry in entries)

    # ------------------------------------------------------------------ poll
    def _draw_status_strip(self) -> None:
        canvas = getattr(self, "status_strip", None)
        if canvas is None:
            return
        try:
            if not canvas.winfo_exists():
                return
            canvas.delete("all")
            width = int(canvas.winfo_width())
            height = int(canvas.winfo_height())
            if width < 10:
                return
            height = max(4, height)
            c = self.c
            canvas.configure(bg=c["bg"])
            view = self._last_view
            if view is None:
                canvas.create_rectangle(0, 1, width, height - 1, fill=c["track"], outline="")
                return
            active = int(getattr(view, "active_count", 0) or 0) + int(getattr(view, "resolving_count", 0) or 0)
            parts = [
                (active, c["accent"]),
                (int(getattr(view, "waiting_count", 0) or 0), c["cyan"]),
                (int(getattr(view, "paused_count", 0) or 0), c["warning"]),
                (int(getattr(view, "completed_count", 0) or 0), c["success"]),
                (int(getattr(view, "failed_count", 0) or 0), c["error"]),
            ]
            parts = [(count, color) for count, color in parts if count > 0]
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
        c = self.c
        total = len(view.items)
        active = view.active_count + view.resolving_count
        if hasattr(self, "overall_title") and self.overall_title.winfo_exists():
            if total == 0:
                title = "No downloads in the queue"
            elif active:
                title = f"Downloading · {active} active, {view.completed_count} completed"
            elif view.waiting_count:
                title = f"Queued · {view.waiting_count} waiting"
            elif view.paused_count:
                title = f"Paused · {view.paused_count} paused"
            elif view.failed_count:
                title = f"Queue finished with {view.failed_count} failed"
            else:
                title = "Queue finished"
            self.overall_title.configure(text=title)
            overall_fraction, overall_text = overall_progress_display(
                view.overall_progress, total=total, completed=view.completed_count
            )
            self.overall_bar.set(overall_fraction)
            self.overall_bar.configure(
                progress_color=c["success_fg"]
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
            self.overall_counts.configure(text=" · ".join(segments))
            self.overall_stats.configure(
                text=(
                    f"Overall progress {overall_text} · "
                    f"Speed {format_speed(view.overall_speed_mib_s)} · ETA {format_eta(view.overall_eta_seconds)}"
                )
            )
            self._draw_status_strip()
            badge_text = "ACTIVE" if active else "PAUSED" if view.paused_count and not active and view.waiting_count == 0 else "QUEUED" if view.waiting_count else "COMPLETE" if total and view.completed_count == total else "IDLE"
            badge_bg = c["success_bg"] if badge_text == "COMPLETE" else c["info_bg"] if badge_text in {"ACTIVE", "QUEUED"} else c["paused_bg"] if badge_text == "PAUSED" else c["track"]
            badge_fg = c["success_fg"] if badge_text == "COMPLETE" else c["info_fg"] if badge_text in {"ACTIVE", "QUEUED"} else c["paused_fg"] if badge_text == "PAUSED" else c["muted"]
            _ = badge_bg
            self.overview_badge.configure(text=badge_text, fg_color="transparent", text_color=badge_fg)

        if hasattr(self, "pause_all_button") and self.pause_all_button.winfo_exists():
            can_pause = bool(view.active_count or view.waiting_count or view.resolving_count)
            self.pause_all_button.configure(state="normal" if can_pause else "disabled")
            self.resume_all_button.configure(state="normal" if view.paused_count else "disabled")
            self.clear_completed_button.configure(state="normal" if view.completed_count else "disabled")

        # Notifications, unread badge and list.
        notifications = view.notifications
        if notifications:
            latest_id = notifications[0].id
            if latest_id != self._latest_notification_id:
                self._latest_notification_id = latest_id
        if self._visible:
            for notification in notifications:
                self._seen_notifications.add(notification.id)
            unread = 0
        else:
            unread = sum(1 for notification in notifications if notification.id not in self._seen_notifications)
        if unread != self._unread:
            self._unread = unread
            self._notify_unread()
        self._update_notification_banner(view)
        notif_signature = tuple(n.id for n in notifications[:8])
        if force or notif_signature != self._notif_signature:
            self._notif_signature = notif_signature
            self._rebuild_notification_list(view)
        history_signature = tuple((e.id, e.status) for e in view.history[:12])
        if force or history_signature != self._history_signature:
            self._rebuild_history(view)

        # Rows: rebuild only when order/filter/status metadata changes; update progress in place.
        filtered = self._filtered_items(view.items)
        row_signature = tuple(self._row_signature_for(item) for item in filtered)
        if force or self._drag_item_id is None and row_signature != self._row_signature:
            self._rebuild_rows(view)
        else:
            for item in filtered:
                self._update_row_dynamic(item)
        if hasattr(self, "notifications_count_label"):
            pass

    # ----------------------------------------------------------- window events
    @property
    def is_dark(self) -> bool:
        return self._theme == "dark"

    def on_show(self) -> None:
        if self._closed:
            return
        self._visible = True
        if getattr(self, "_theme_dirty", False):
            self._theme_dirty = False
            self._rebuild_for_theme()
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

    def apply_theme(
        self,
        theme: str,
        accent: str = "ember",
        palette: Mapping[str, str] | None = None,
    ) -> None:
        """Switch palette without firing the app callback (used by the shell).

        ``palette`` is the full role map of an active design look. When it is
        omitted, the Classic palette for the theme and accent is used.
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
        self._theme = target_theme
        self._accent = target_accent
        self.c = target_palette
        self._theme_dirty = False
        self._rebuild_for_theme()

    def defer_theme(
        self,
        theme: str,
        accent: str = "ember",
        palette: Mapping[str, str] | None = None,
    ) -> None:
        """Record a palette change for the hidden panel; rebuild on next show."""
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
        self._theme = target_theme
        self._accent = target_accent
        self.c = target_palette
        self._theme_dirty = True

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


# Keep a direct reference so tests can import a single manager ordering constant.
__all__ = ["QueuePanel", "LIGHT", "DARK", "MANAGER_ORDER", "manager_ids"]
