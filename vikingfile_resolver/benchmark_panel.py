"""Benchmark tab: manager selection, live graph, comparison and history.

The panel owns the benchmark worker thread and never calls Tk from that thread.
Worker events arrive through queues and are applied in ``poll()`` from the Tk
main loop. All measurements come from the benchmark engine; this file only
displays recorded results and never estimates missing values.
"""

from __future__ import annotations

import logging
import queue
import threading
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox
import tkinter as tk
from typing import Callable

import customtkinter as ctk

from .benchmark import (
    CONNECTION_OPTIONS,
    DEFAULT_CONNECTIONS,
    DEFAULT_REPEATS,
    DEFAULT_SIZE_BYTES,
    DEFAULT_THROTTLE_BPS,
    REPEAT_OPTIONS,
    SIZE_OPTIONS,
    THROTTLE_OPTIONS,
    BenchmarkConfig,
    BenchmarkError,
    BenchmarkRunner,
    BenchmarkSession,
    ManagerSummary,
    ProgressEvent,
    describe_manager,
    export_session_csv,
    format_exact_size,
    format_mib_s,
    format_seconds,
    format_size_bytes,
    format_throttle,
    session_summaries,
)
from .benchmark_store import BenchmarkStore, BenchmarkStoreError
from .download_managers import (
    DownloadTask,
    HandoffResult,
    ManagerError,
    ManagerInfo,
    get_manager,
    list_manager_info,
    manager_ids,
    managers as all_managers,
    parse_header_input,
    send_with_manager,
)
from .download_managers.jdownloader import folderwatch_dir

log = logging.getLogger(__name__)

# Palette copied from ui.py to keep this module free of a circular import.
BG = "#F3F5FB"
CARD = "#FFFFFF"
INK = "#14203A"
MUTED = "#667085"
BORDER = "#E1E7F2"
ACCENT = "#4353E8"
ACCENT_HOVER = "#3544CC"
SOFT = "#F8F9FD"
SOFT_BORDER = "#DDE3F0"
INFO_BG, INFO_BORDER, INFO_FG = "#EEF2FF", "#C7D2FE", "#3538CD"
SUCCESS_BG, SUCCESS_BORDER, SUCCESS_FG = "#EAF8F1", "#B5E7D0", "#0E7250"
WARNING_BG, WARNING_BORDER, WARNING_FG = "#FFF6E6", "#F2D39E", "#915100"
ERROR_BG, ERROR_BORDER, ERROR_FG = "#FDEDEC", "#F3C0BC", "#A3261D"

UI_FONT = "Segoe UI"
MONO_FONT = "Consolas"

MANAGER_COLORS = {
    "fdm": "#4353E8",
    "idm": "#0E9F6E",
    "aria2": "#D97706",
    "jdownloader": "#7C3AED",
    "motrix": "#DB2777",
}
PHASE_LABELS = {
    "full": "full download",
    "resume-pause": "resume: first part",
    "resume": "resume: continue",
}
SIZE_MAP = {format_size_bytes(value): value for value in SIZE_OPTIONS}
THROTTLE_MAP = {format_throttle(value): value for value in THROTTLE_OPTIONS}
CONNECTION_MAP = {str(value): value for value in CONNECTION_OPTIONS}
REPEAT_MAP = {str(value): value for value in REPEAT_OPTIONS}


def _label_for_value(mapping: dict[str, int], value: object, default: int) -> str:
    for label, item in mapping.items():
        if item == value:
            return label
    for label, item in mapping.items():
        if item == default:
            return label
    return next(iter(mapping))


def _secondary_button(
    parent: object, text: str, command: Callable[[], None], *, width: int = 120, height: int = 34
) -> ctk.CTkButton:
    return ctk.CTkButton(
        parent,
        text=text,
        width=width,
        height=height,
        corner_radius=9,
        border_width=1,
        border_color="#CFD7E8",
        fg_color="#FFFFFF",
        hover_color="#F1F4FB",
        text_color=INK,
        text_color_disabled="#98A2B3",
        font=ctk.CTkFont(family=UI_FONT, size=12, weight="bold"),
        command=command,
    )


def _primary_button(
    parent: object, text: str, command: Callable[[], None], *, width: int = 150, height: int = 38
) -> ctk.CTkButton:
    return ctk.CTkButton(
        parent,
        text=text,
        width=width,
        height=height,
        corner_radius=9,
        border_width=0,
        fg_color=ACCENT,
        hover_color=ACCENT_HOVER,
        text_color="#FFFFFF",
        text_color_disabled="#DDE2FF",
        font=ctk.CTkFont(family=UI_FONT, size=12, weight="bold"),
        command=command,
    )


def _option_menu(
    parent: object,
    variable: tk.StringVar,
    values: list[str],
    command: Callable[[str], None],
    *,
    width: int = 136,
) -> ctk.CTkOptionMenu:
    return ctk.CTkOptionMenu(
        parent,
        values=values,
        variable=variable,
        command=command,
        width=width,
        height=34,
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


class BenchmarkPanel(ctk.CTkScrollableFrame):
    """Scrollable Benchmark tab for the main window."""

    def __init__(self, master: object, *, get_result: Callable[[], object | None]) -> None:
        super().__init__(
            master,
            fg_color=BG,
            corner_radius=0,
            scrollbar_button_color="#C6CFE3",
            scrollbar_button_hover_color="#AAB6D0",
        )
        self._get_result = get_result
        self._closed = False

        self._store = BenchmarkStore()
        self._settings = self._store.load_settings()
        self._history: list[BenchmarkSession] = self._store.load_history()
        self._session: BenchmarkSession | None = None
        self._summaries: dict[str, ManagerSummary] = {}
        self._live_summaries: dict[str, ManagerSummary] = {}
        self._manager_infos: dict[str, ManagerInfo] = {}
        self._can_benchmark: dict[str, bool] = {}
        self._manager_names: dict[str, str] = {item.id: item.name for item in all_managers()}
        self._label_to_manager: dict[str, str] = {
            item.name: item.id for item in all_managers()
        }
        self._manager_to_label: dict[str, str] = {
            item.id: item.name for item in all_managers()
        }
        self._history_labels: dict[str, str] = {}

        self._running = False
        self._running_manager: str | None = None
        self._cancel_event: threading.Event | None = None
        self._worker_thread: threading.Thread | None = None
        self._handoff_thread: threading.Thread | None = None
        self._event_queue: "queue.Queue[object]" = queue.Queue()
        self._handoff_queue: "queue.Queue[tuple[str, object, str | None]]" = queue.Queue()
        self._handoff_busy = False
        self._has_sendable = False

        self._graph_series: list[dict[str, object]] = []
        self._graph_active: dict[str, object] | None = None
        self._graph_dirty = False

        self._build_ui()
        self._load_initial_values()
        self.refresh_managers(first=True)
        self._build_history_labels()
        if self._history and not self._running:
            self._apply_session(self._history[0], select_history=True)
            self.run_status.configure(
                text="Saved benchmark session loaded. Select Start benchmark to run a new comparison.",
                text_color=INK,
            )
        else:
            self._render_dashboard()
            self._render_details()
            self._update_action_buttons()
            self._draw_graph()
        self._sync_handoff_from_result()

    # ------------------------------------------------------------------ layout
    def _make_card(
        self, *, top_pad: int = 12, bottom_pad: int = 0
    ) -> tuple[ctk.CTkFrame, ctk.CTkFrame]:
        card = ctk.CTkFrame(
            self,
            fg_color=CARD,
            corner_radius=16,
            border_width=1,
            border_color=BORDER,
        )
        card.pack(fill="x", padx=24, pady=(top_pad, bottom_pad))
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="x", padx=18, pady=(12, 12))
        return card, inner

    def _section_header(
        self, parent: object, title: str, subtitle: str = ""
    ) -> tuple[ctk.CTkFrame, ctk.CTkLabel | None]:
        header = ctk.CTkFrame(parent, fg_color="transparent")
        header.pack(fill="x")
        ctk.CTkLabel(
            header,
            text=title,
            font=ctk.CTkFont(family=UI_FONT, size=11, weight="bold"),
            text_color=MUTED,
            anchor="w",
        ).pack(side="left")
        sub_label = None
        if subtitle:
            sub_label = ctk.CTkLabel(
                parent,
                text=subtitle,
                font=ctk.CTkFont(family=UI_FONT, size=11),
                text_color=MUTED,
                anchor="w",
                justify="left",
                wraplength=900,
            )
            sub_label.pack(fill="x", pady=(4, 8))
        return header, sub_label

    def _build_ui(self) -> None:
        self._build_managers_card()
        self._build_handoff_card()
        self._build_settings_card()
        self._build_graph_card()
        self._build_dashboard_card()
        self._build_details_card()
        self._build_history_card()
        footer = ctk.CTkLabel(
            self,
            text=(
                "Benchmarks download only a locally generated test file from 127.0.0.1. "
                "No third-party file or remote host is contacted."
            ),
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=MUTED,
            anchor="center",
        )
        footer.pack(fill="x", padx=24, pady=(8, 10))

    def _build_managers_card(self) -> None:
        _card, inner = self._make_card(top_pad=14)
        header, self.managers_note = self._section_header(
            inner,
            "DOWNLOAD MANAGERS",
            (
                "Tick the managers to benchmark. Detection prefers a valid manual program path. "
                "FDM is supported for URL handoff only; JDownloader 2 benchmarking needs its "
                "FolderWatch add-on."
            ),
        )
        self.refresh_managers_button = _secondary_button(
            header, "Refresh detection", self._on_refresh_clicked, width=136, height=28
        )
        self.refresh_managers_button.pack(side="right")

        self.path_vars: dict[str, tk.StringVar] = {}
        self.manager_vars: dict[str, tk.BooleanVar] = {}
        self.manager_checkboxes: dict[str, ctk.CTkCheckBox] = {}
        self.manager_path_entries: dict[str, ctk.CTkEntry] = {}
        self.manager_browse_buttons: dict[str, ctk.CTkButton] = {}
        self.manager_name_labels: dict[str, ctk.CTkLabel] = {}
        self.manager_status_labels: dict[str, ctk.CTkLabel] = {}
        self.manager_capability_labels: dict[str, ctk.CTkLabel] = {}
        self._wrapping_labels: list[ctk.CTkLabel] = [self.managers_note] if self.managers_note else []

        for manager_id in manager_ids():
            row = ctk.CTkFrame(
                inner,
                fg_color=SOFT,
                corner_radius=10,
                border_width=1,
                border_color="#E6EBF5",
            )
            row.pack(fill="x", pady=4)
            row.grid_columnconfigure(1, weight=1)

            selected = bool(
                self._settings.get("benchmark_managers") is None
                or manager_id in (self._settings.get("benchmark_managers") or [])
            )
            var = tk.BooleanVar(value=selected)
            checkbox = ctk.CTkCheckBox(
                row,
                text="",
                variable=var,
                onvalue=True,
                offvalue=False,
                width=24,
                checkbox_width=20,
                checkbox_height=20,
                corner_radius=6,
                border_width=2,
                border_color="#A7B2CA",
                fg_color=ACCENT,
                hover_color=ACCENT_HOVER,
                checkmark_color="#FFFFFF",
                command=self._on_manager_toggle,
            )
            checkbox.grid(row=0, column=0, rowspan=2, sticky="n", padx=(12, 4), pady=(11, 8))
            self.manager_vars[manager_id] = var
            self.manager_checkboxes[manager_id] = checkbox

            name_label = ctk.CTkLabel(
                row,
                text=self._manager_names.get(manager_id, manager_id),
                font=ctk.CTkFont(family=UI_FONT, size=13, weight="bold"),
                text_color=INK,
                anchor="w",
            )
            name_label.grid(row=0, column=1, sticky="w", padx=(4, 8), pady=(8, 0))
            self.manager_name_labels[manager_id] = name_label

            status_label = ctk.CTkLabel(
                row,
                text="Checking...",
                font=ctk.CTkFont(family=UI_FONT, size=11),
                text_color=MUTED,
                anchor="w",
                justify="left",
                wraplength=480,
            )
            status_label.grid(row=1, column=1, sticky="w", padx=(4, 8), pady=(1, 8))
            self.manager_status_labels[manager_id] = status_label
            self._wrapping_labels.append(status_label)

            path_box = ctk.CTkFrame(row, fg_color="transparent")
            path_box.grid(row=0, column=2, columnspan=2, sticky="ew", padx=(6, 10), pady=(6, 2))
            path_box.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                path_box,
                text="PROGRAM PATH (OPTIONAL)",
                font=ctk.CTkFont(family=UI_FONT, size=9, weight="bold"),
                text_color=MUTED,
                anchor="w",
            ).grid(row=0, column=0, sticky="w", padx=(2, 0))
            path_var = tk.StringVar(value=str((self._settings.get("manager_paths") or {}).get(manager_id, "") or ""))
            self.path_vars[manager_id] = path_var
            entry = ctk.CTkEntry(
                path_box,
                textvariable=path_var,
                placeholder_text="Leave empty to use automatic detection",
                height=32,
                corner_radius=8,
                border_width=1,
                border_color="#D5DCEC",
                fg_color="#FFFFFF",
                text_color=INK,
                placeholder_text_color="#98A2B3",
                font=ctk.CTkFont(family=UI_FONT, size=11),
            )
            entry.grid(row=1, column=0, sticky="ew", pady=(1, 0))
            entry.bind("<Return>", self._on_path_event)
            entry.bind("<FocusOut>", self._on_path_event)
            self.manager_path_entries[manager_id] = entry

            browse = _secondary_button(
                path_box,
                "Browse",
                lambda mid=manager_id: self._browse_manager_path(mid),
                width=76,
                height=32,
            )
            browse.grid(row=1, column=1, sticky="e", padx=(6, 0), pady=(1, 0))
            self.manager_browse_buttons[manager_id] = browse

            capability = ctk.CTkLabel(
                row,
                text="",
                font=ctk.CTkFont(family=UI_FONT, size=10),
                text_color=MUTED,
                anchor="w",
                justify="left",
                wraplength=330,
            )
            capability.grid(row=1, column=2, columnspan=2, sticky="w", padx=(10, 10), pady=(1, 8))
            self.manager_capability_labels[manager_id] = capability
            self._wrapping_labels.append(capability)

        self.settings_note = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=ERROR_FG,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.settings_note.pack(fill="x", pady=(4, 0))
        self.settings_note.pack_forget()

    def _build_handoff_card(self) -> None:
        _card, inner = self._make_card()
        header, self.handoff_note = self._section_header(
            inner,
            "SEND RESOLVED LINK",
            (
                "Sends the final resolved URL with its signed query parameters intact. "
                "Cookies, passwords and API tokens are never passed or logged. Folder, "
                "filename and connection limits are applied only where the manager's "
                "documented interface supports them."
            ),
        )
        self._wrapping_labels.append(self.handoff_note)  # type: ignore[arg-type]

        self.handoff_link_label = ctk.CTkLabel(
            inner,
            text="No direct download link is ready.",
            font=ctk.CTkFont(family=UI_FONT, size=13, weight="bold"),
            text_color=MUTED,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.handoff_link_label.pack(fill="x", pady=(0, 2))
        self.handoff_link_note = ctk.CTkLabel(
            inner,
            text="Resolve a link in the Resolve link tab, then return here to send it.",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=MUTED,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.handoff_link_note.pack(fill="x", pady=(0, 8))
        self._wrapping_labels.extend([self.handoff_link_label, self.handoff_link_note])

        form = ctk.CTkFrame(inner, fg_color="transparent")
        form.pack(fill="x")
        form.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            form,
            text="Send with",
            font=ctk.CTkFont(family=UI_FONT, size=12),
            text_color=MUTED,
            anchor="w",
            width=118,
        ).grid(row=0, column=0, sticky="w", pady=4)
        self.handoff_var = tk.StringVar(value="Free Download Manager")
        self.handoff_menu = _option_menu(
            form, self.handoff_var, list(self._label_to_manager), self._on_handoff_changed, width=210
        )
        self.handoff_menu.grid(row=0, column=1, sticky="w", pady=4)
        self.handoff_button = _primary_button(
            form, "Send resolved link", self._send_handoff, width=168, height=36
        )
        self.handoff_button.grid(row=0, column=2, sticky="e", padx=(10, 0), pady=4)

        ctk.CTkLabel(
            form,
            text="Download folder",
            font=ctk.CTkFont(family=UI_FONT, size=12),
            text_color=MUTED,
            anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=4)
        dir_row = ctk.CTkFrame(form, fg_color="transparent")
        dir_row.grid(row=1, column=1, columnspan=2, sticky="ew", pady=4)
        dir_row.grid_columnconfigure(0, weight=1)
        self.download_dir_var = tk.StringVar()
        self.download_dir_entry = ctk.CTkEntry(
            dir_row,
            textvariable=self.download_dir_var,
            height=34,
            corner_radius=8,
            border_width=1,
            border_color="#D5DCEC",
            fg_color=SOFT,
            text_color=INK,
            font=ctk.CTkFont(family=UI_FONT, size=12),
        )
        self.download_dir_entry.grid(row=0, column=0, sticky="ew")
        self.browse_dir_button = _secondary_button(
            dir_row, "Browse folder", self._browse_download_dir, width=108, height=34
        )
        self.browse_dir_button.grid(row=0, column=1, padx=(8, 0))
        self.download_dir_entry.bind("<FocusOut>", self._on_setting_event)
        self.download_dir_entry.bind("<Return>", self._on_setting_event)

        ctk.CTkLabel(
            form,
            text="Optional header",
            font=ctk.CTkFont(family=UI_FONT, size=12),
            text_color=MUTED,
            anchor="w",
        ).grid(row=2, column=0, sticky="w", pady=4)
        self.header_var = tk.StringVar()
        self.header_entry = ctk.CTkEntry(
            form,
            textvariable=self.header_var,
            placeholder_text="One safe header, for example Referer: https://example.com/",
            height=34,
            corner_radius=8,
            border_width=1,
            border_color="#D5DCEC",
            fg_color=SOFT,
            text_color=INK,
            placeholder_text_color="#98A2B3",
            font=ctk.CTkFont(family=UI_FONT, size=12),
        )
        self.header_entry.grid(row=2, column=1, columnspan=2, sticky="ew", pady=4)

        ctk.CTkLabel(
            form,
            text="Connection limit",
            font=ctk.CTkFont(family=UI_FONT, size=12),
            text_color=MUTED,
            anchor="w",
        ).grid(row=3, column=0, sticky="w", pady=4)
        self.handoff_connections_label = ctk.CTkLabel(
            form,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=INK,
            anchor="w",
            justify="left",
            wraplength=720,
        )
        self.handoff_connections_label.grid(
            row=3, column=1, columnspan=2, sticky="ew", pady=4
        )
        self._wrapping_labels.append(self.handoff_connections_label)

        ctk.CTkLabel(
            form,
            text=(
                "Allowed headers: Referer, User-Agent, Accept, Accept-Language, Origin. "
                "The benchmark server uses identical conditions for every manager, so the "
                "optional header is used for Send resolved link only."
            ),
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=MUTED,
            anchor="w",
            justify="left",
            wraplength=900,
        ).grid(row=4, column=0, columnspan=3, sticky="ew", pady=(5, 0))

        self.handoff_status = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=MUTED,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.handoff_status.pack(fill="x", pady=(8, 0))
        self.handoff_status.pack_forget()
        self._wrapping_labels.append(self.handoff_status)

    def _build_settings_card(self) -> None:
        _card, inner = self._make_card()
        header, self.settings_help = self._section_header(
            inner,
            "BENCHMARK SETTINGS",
            (
                "Managers run one after another against the same generated test file and local "
                "server. Repeat tests and compare average performance; a single run never names "
                "a fastest manager."
            ),
        )
        self._wrapping_labels.append(self.settings_help)  # type: ignore[arg-type]

        grid = ctk.CTkFrame(inner, fg_color="transparent")
        grid.pack(fill="x")
        for column in (1, 3):
            grid.grid_columnconfigure(column, weight=1)
        label_font = ctk.CTkFont(family=UI_FONT, size=12)
        self.size_var = tk.StringVar()
        self.throttle_var = tk.StringVar()
        self.connections_var = tk.StringVar()
        self.repeats_var = tk.StringVar()
        self.delete_var = tk.BooleanVar(value=True)

        def field(text: str, row: int, column: int, widget: ctk.CTkBaseClass) -> None:
            ctk.CTkLabel(
                grid, text=text, font=label_font, text_color=MUTED, anchor="w"
            ).grid(row=row, column=column, sticky="w", pady=5, padx=(0, 8))
            widget.grid(row=row, column=column + 1, sticky="w", pady=5, padx=(0, 18))

        self.size_menu = _option_menu(
            grid, self.size_var, list(SIZE_MAP), self._on_setting_changed, width=136
        )
        self.throttle_menu = _option_menu(
            grid, self.throttle_var, list(THROTTLE_MAP), self._on_setting_changed, width=136
        )
        self.connections_menu = _option_menu(
            grid, self.connections_var, list(CONNECTION_MAP), self._on_setting_changed, width=136
        )
        self.repeats_menu = _option_menu(
            grid, self.repeats_var, list(REPEAT_MAP), self._on_setting_changed, width=136
        )
        field("Test-file size", 0, 0, self.size_menu)
        field("Server speed cap", 0, 2, self.throttle_menu)
        field("Connections per manager", 1, 0, self.connections_menu)
        field("Repeats per manager", 1, 2, self.repeats_menu)
        self.option_menus = [
            self.size_menu,
            self.throttle_menu,
            self.connections_menu,
            self.repeats_menu,
        ]

        self.delete_checkbox = ctk.CTkCheckBox(
            grid,
            text="Delete temporary benchmark files after the run",
            variable=self.delete_var,
            onvalue=True,
            offvalue=False,
            command=self._on_setting_changed,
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
        self.delete_checkbox.grid(row=2, column=0, columnspan=4, sticky="w", pady=(6, 2))

        ctk.CTkLabel(
            inner,
            text=(
                "Server connection cap equals the configured connection count. Extra connection "
                "attempts wait briefly for a free slot; a request that still cannot enter is "
                "recorded as rejected (HTTP 503). Server-side speed-cap pacing and restrictions "
                "are saved in every result."
            ),
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=MUTED,
            anchor="w",
            justify="left",
            wraplength=900,
        ).pack(fill="x", pady=(5, 0))

        controls = ctk.CTkFrame(inner, fg_color="transparent")
        controls.pack(fill="x", pady=(10, 0))
        self.start_button = _primary_button(controls, "Start benchmark", self._start_benchmark, width=150, height=38)
        self.start_button.pack(side="left")
        self.stop_button = _secondary_button(controls, "Stop", self._stop_benchmark, width=92, height=38)
        self.stop_button.pack(side="left", padx=(8, 0))
        self.stop_button.configure(state="disabled")

        self.progress_bar = ctk.CTkProgressBar(
            inner,
            height=10,
            corner_radius=5,
            fg_color="#E8ECF5",
            progress_color=ACCENT,
        )
        self.progress_bar.pack(fill="x", pady=(10, 4))
        self.progress_bar.set(0.0)
        self.run_status = ctk.CTkLabel(
            inner,
            text="Ready. Select managers and select Start benchmark.",
            font=ctk.CTkFont(family=UI_FONT, size=12, weight="bold"),
            text_color=INK,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.run_status.pack(fill="x")
        self.live_stats = ctk.CTkLabel(
            inner,
            text="No benchmark is running.",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=MUTED,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.live_stats.pack(fill="x", pady=(2, 0))
        self._wrapping_labels.extend([self.run_status, self.live_stats])

    def _build_graph_card(self) -> None:
        _card, inner = self._make_card()
        header, _ = self._section_header(inner, "LIVE SPEED")
        self.graph_caption = ctk.CTkLabel(
            header,
            text="No live data",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=MUTED,
            anchor="e",
        )
        self.graph_caption.pack(side="right")
        self.graph_canvas = tk.Canvas(
            inner,
            height=180,
            bg=CARD,
            highlightthickness=0,
            bd=0,
        )
        self.graph_canvas.pack(fill="x", pady=(8, 0))
        self.graph_canvas.bind("<Configure>", self._on_graph_resize)

    def _build_dashboard_card(self) -> None:
        _card, inner = self._make_card()
        self._section_header(
            inner,
            "COMPARISON DASHBOARD",
            "A fastest manager is named only when at least two managers each have two valid, completed runs.",
        )
        self._wrapping_labels.append(inner.winfo_children()[-1])  # type: ignore[arg-type]

        self.fastest_banner = ctk.CTkFrame(
            inner,
            fg_color=INFO_BG,
            corner_radius=12,
            border_width=1,
            border_color=INFO_BORDER,
        )
        self.fastest_banner.pack(fill="x", pady=(0, 10))
        fastest_inner = ctk.CTkFrame(self.fastest_banner, fg_color="transparent")
        fastest_inner.pack(fill="x", padx=14, pady=(8, 8))
        self.fastest_title = ctk.CTkLabel(
            fastest_inner,
            text="No benchmark results yet",
            font=ctk.CTkFont(family=UI_FONT, size=13, weight="bold"),
            text_color=INFO_FG,
            anchor="w",
            justify="left",
            wraplength=880,
        )
        self.fastest_title.pack(fill="x")
        self.fastest_message = ctk.CTkLabel(
            fastest_inner,
            text="Select managers, choose settings, then select Start benchmark.",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=INFO_FG,
            anchor="w",
            justify="left",
            wraplength=880,
        )
        self.fastest_message.pack(fill="x", pady=(2, 0))
        self._wrapping_labels.extend([self.fastest_title, self.fastest_message])

        table = ctk.CTkFrame(inner, fg_color="transparent")
        table.pack(fill="x")
        widths = (0, 1, 2, 3, 4)
        weights = {0: 3, 1: 2, 2: 2, 3: 2, 4: 3}
        for column in widths:
            table.grid_columnconfigure(column, weight=weights[column])
        headers = (
            "Download Manager",
            "Average Speed",
            "Peak Speed",
            "Time",
            "Result",
        )
        for column, text in enumerate(headers):
            ctk.CTkLabel(
                table,
                text=text,
                font=ctk.CTkFont(family=UI_FONT, size=11, weight="bold"),
                text_color=MUTED,
                anchor="w" if column == 0 else "center",
            ).grid(
                row=0,
                column=column,
                sticky="ew",
                padx=(8 if column == 0 else 4, 8 if column == 4 else 4),
                pady=(0, 5),
            )
        self.table_rows: dict[str, dict[str, object]] = {}
        for row_index, manager_id in enumerate(manager_ids(), start=1):
            frame = ctk.CTkFrame(
                table,
                fg_color=SOFT,
                corner_radius=9,
                border_width=1,
                border_color="#E6EBF5",
            )
            frame.grid(row=row_index, column=0, columnspan=5, sticky="ew", pady=2)
            for column in widths:
                frame.grid_columnconfigure(column, weight=weights[column])
            name = ctk.CTkLabel(
                frame,
                text=self._manager_names.get(manager_id, manager_id),
                font=ctk.CTkFont(family=UI_FONT, size=12, weight="bold"),
                text_color=INK,
                anchor="w",
            )
            name.grid(row=0, column=0, sticky="w", padx=(10, 4), pady=7)
            labels: dict[str, object] = {"frame": frame, "name": name}
            for column, key in ((1, "avg"), (2, "peak"), (3, "time"), (4, "result")):
                label = ctk.CTkLabel(
                    frame,
                    text="—",
                    font=ctk.CTkFont(family=UI_FONT, size=12),
                    text_color=INK if key != "result" else MUTED,
                    anchor="w" if column == 0 else "center",
                    justify="center",
                )
                label.grid(row=0, column=column, sticky="ew", padx=4, pady=7)
                labels[key] = label
            self.table_rows[manager_id] = labels

        self.session_info = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=MUTED,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.session_info.pack(fill="x", pady=(8, 0))
        self._wrapping_labels.append(self.session_info)

    def _build_details_card(self) -> None:
        _card, inner = self._make_card()
        _header, details_help = self._section_header(
            inner,
            "DETAILED RESULTS",
            (
                "Per-run measurements, server restrictions, SHA-256 verification, notes and "
                "resume performance for the selected manager."
            ),
        )
        self._wrapping_labels.append(details_help)  # type: ignore[arg-type]
        picker = ctk.CTkFrame(inner, fg_color="transparent")
        picker.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(
            picker,
            text="Manager",
            font=ctk.CTkFont(family=UI_FONT, size=12),
            text_color=MUTED,
            anchor="w",
        ).pack(side="left", padx=(0, 8))
        self.detail_var = tk.StringVar()
        self.detail_menu = _option_menu(
            picker, self.detail_var, ["No results"], lambda _value: self._render_details(), width=260
        )
        self.detail_menu.pack(side="left")
        self.detail_menu.configure(state="disabled")

        self.details_box = ctk.CTkTextbox(
            inner,
            height=250,
            corner_radius=10,
            border_width=1,
            border_color=SOFT_BORDER,
            fg_color=SOFT,
            text_color=INK,
            font=ctk.CTkFont(family=MONO_FONT, size=11),
            wrap="word",
            activate_scrollbars=True,
        )
        self.details_box.pack(fill="x", pady=(4, 0))
        self._set_details_text("Detailed results will appear after a benchmark finishes.")

    def _build_history_card(self) -> None:
        _card, inner = self._make_card(bottom_pad=8)
        header, history_help = self._section_header(
            inner,
            "HISTORY AND EXPORT",
            (
                "Saved sessions stay in the local benchmark folder. Kept test files can be "
                "deleted only from that folder."
            ),
        )
        self._wrapping_labels.append(history_help)  # type: ignore[arg-type]
        row = ctk.CTkFrame(inner, fg_color="transparent")
        row.pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(
            row,
            text="Saved session",
            font=ctk.CTkFont(family=UI_FONT, size=12),
            text_color=MUTED,
            anchor="w",
        ).pack(side="left", padx=(0, 8))
        self.history_var = tk.StringVar(value="No saved history")
        self.history_menu = _option_menu(
            row, self.history_var, ["No saved history"], self._on_history_selected, width=420
        )
        self.history_menu.pack(side="left")
        self.history_menu.configure(state="disabled")

        actions = ctk.CTkFrame(inner, fg_color="transparent")
        actions.pack(fill="x", pady=(8, 0))
        self.export_button = _secondary_button(
            actions, "Export CSV", self._export_csv, width=116, height=34
        )
        self.export_button.pack(side="left")
        self.delete_files_button = _secondary_button(
            actions, "Delete kept files", self._delete_kept_files, width=140, height=34
        )
        self.delete_files_button.pack(side="left", padx=(8, 0))
        self.history_info = ctk.CTkLabel(
            actions,
            text="No saved history.",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=MUTED,
            anchor="w",
            justify="left",
            wraplength=560,
        )
        self.history_info.pack(side="left", padx=(12, 0), fill="x", expand=True)
        self._wrapping_labels.append(self.history_info)

        self.action_status = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=MUTED,
            anchor="w",
            justify="left",
            wraplength=900,
        )
        self.action_status.pack(fill="x", pady=(6, 0))
        self.action_status.pack_forget()
        self._wrapping_labels.append(self.action_status)

    # ------------------------------------------------------------- initial data
    def _load_initial_values(self) -> None:
        settings = self._settings
        self.size_var.set(_label_for_value(SIZE_MAP, settings.get("size_bytes"), DEFAULT_SIZE_BYTES))
        self.throttle_var.set(
            _label_for_value(THROTTLE_MAP, settings.get("throttle_bps"), DEFAULT_THROTTLE_BPS)
        )
        self.connections_var.set(
            _label_for_value(CONNECTION_MAP, settings.get("connections"), DEFAULT_CONNECTIONS)
        )
        self.repeats_var.set(
            _label_for_value(REPEAT_MAP, settings.get("repeats"), DEFAULT_REPEATS)
        )
        self.delete_var.set(bool(settings.get("delete_files", True)))
        handoff_id = str(settings.get("handoff_manager") or "fdm").lower()
        if handoff_id not in self._manager_to_label:
            handoff_id = "fdm"
        self.handoff_var.set(self._manager_to_label[handoff_id])

        directory = str(settings.get("download_dir") or "").strip()
        if not directory:
            downloads = Path.home() / "Downloads"
            directory = str(downloads if downloads.is_dir() else Path.home())
        self.download_dir_var.set(directory)
        self._update_handoff_connections_label()

    def _update_handoff_connections_label(self) -> None:
        if not hasattr(self, "handoff_connections_label"):
            return
        value = CONNECTION_MAP.get(self.connections_var.get(), DEFAULT_CONNECTIONS)
        manager_id = self._label_to_manager.get(self.handoff_var.get(), "fdm")
        name = self._manager_names.get(manager_id, manager_id)
        try:
            supported = get_manager(manager_id).capabilities.connections
        except ManagerError:
            supported = False
        if supported:
            text = f"{value} (from Benchmark settings; passed to {name})"
        else:
            text = f"{value} (from Benchmark settings; {name} uses its own connection settings and this limit is not passed)"
        self.handoff_connections_label.configure(text=text)

    # ------------------------------------------------------------ manager rows
    def _manual_paths(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for manager_id, var in self.path_vars.items():
            text = var.get().strip().strip('"')
            if text:
                result[manager_id] = text
        return result

    def refresh_managers(self, *, first: bool = False) -> None:
        if self._closed:
            return
        previous_selection = {} if first else {
            manager_id: bool(var.get()) for manager_id, var in self.manager_vars.items()
        }
        previous_can = {} if first else dict(self._can_benchmark)
        try:
            infos = list_manager_info(manual_paths=self._manual_paths())
        except Exception:
            log.exception("Download-manager detection failed")
            infos = []
        selected_setting = self._settings.get("benchmark_managers")
        selected_values = set(selected_setting) if isinstance(selected_setting, list) else None

        for info in infos:
            manager_id = info.id
            self._manager_infos[manager_id] = info
            executable = info.executable
            can_benchmark = bool(info.ready and info.capabilities.benchmark and executable)
            status_text = ""
            if info.ready:
                source_text = "manual path" if info.source == "manual" else "detected"
                status_text = f"Ready · {source_text}: {executable}"
                if not info.capabilities.live_verified:
                    status_text = "Untested in this release · " + status_text
                if manager_id == "jdownloader" and executable is not None:
                    if not folderwatch_dir(executable).is_dir():
                        can_benchmark = False
                        status_text = (
                            "Needs setup for benchmarking · FolderWatch folder not found next to "
                            "JDownloader2.exe. Enable Folder Watch in JDownloader, restart JDownloader "
                            "once, then Refresh detection."
                        )
            else:
                status_text = info.message
            if not info.capabilities.benchmark:
                can_benchmark = False
                status_text = "Handoff only · " + (
                    "the documented CLI has no unattended benchmark interface."
                )

            capability_text = self._capability_text(info)
            self._can_benchmark[manager_id] = can_benchmark
            self.manager_status_labels[manager_id].configure(
                text=status_text,
                text_color=SUCCESS_FG
                if can_benchmark
                else (WARNING_FG if info.capabilities.benchmark else MUTED),
            )
            self.manager_capability_labels[manager_id].configure(text=capability_text)
            checkbox = self.manager_checkboxes[manager_id]
            checkbox.configure(state="normal" if can_benchmark else "disabled")
            var = self.manager_vars[manager_id]
            if first:
                desired = can_benchmark and (
                    selected_values is None or manager_id in selected_values
                )
            else:
                desired = previous_selection.get(manager_id, False)
                if can_benchmark and not previous_can.get(manager_id, False):
                    desired = True
            var.set(bool(can_benchmark and desired))
            entry = self.manager_path_entries[manager_id]
            entry.configure(state="disabled" if self._running else "normal")
            browse = self.manager_browse_buttons[manager_id]
            browse.configure(state="disabled" if self._running else "normal")
        self._update_handoff_button()

    def _capability_text(self, info: ManagerInfo) -> str:
        caps = info.capabilities
        parts: list[str] = []
        parts.append("Benchmark" if caps.benchmark else "No benchmark")
        if caps.benchmark:
            parts.append("resume" if caps.resume else "no resume test")
        parts.append("headers" if caps.headers else "no headers")
        parts.append("folder" if caps.download_dir else "no folder")
        parts.append("connection limit" if caps.connections else "no connection limit")
        if not caps.live_verified:
            parts.append("not live-tested")
        return "Capabilities: " + " · ".join(parts)

    def _on_manager_toggle(self) -> None:
        self._save_settings_from_ui()

    def _on_refresh_clicked(self) -> None:
        self._apply_paths_from_entries(force_refresh=True)

    def _on_path_event(self, _event: object = None) -> None:
        self._apply_paths_from_entries()

    def _apply_paths_from_entries(self, *, force_refresh: bool = False) -> bool:
        paths = self._manual_paths()
        old_paths = {
            str(key): str(value)
            for key, value in (self._settings.get("manager_paths") or {}).items()
            if value
        }
        changed = paths != old_paths
        if changed:
            self._save_settings_from_ui()
        if changed or force_refresh:
            self.refresh_managers()
        return changed

    def _browse_manager_path(self, manager_id: str) -> None:
        current = self.path_vars[manager_id].get().strip().strip('"')
        options: dict[str, object] = {
            "parent": self.winfo_toplevel(),
            "title": f"Select the {self._manager_names.get(manager_id, manager_id)} program",
            "filetypes": [
                ("Programs and CLI scripts", "*.exe *.cmd *.bat *.js *.mjs *.cjs"),
                ("All files", "*.*"),
            ],
        }
        if current:
            try:
                options["initialdir"] = str(Path(current).parent)
            except (OSError, ValueError):
                pass
        try:
            chosen = filedialog.askopenfilename(**options)  # type: ignore[arg-type]
        except Exception:
            chosen = ""
        if chosen:
            self.path_vars[manager_id].set(chosen)
            self._apply_paths_from_entries(force_refresh=True)

    # ---------------------------------------------------------------- settings
    def _selected_benchmark_managers(self) -> list[str]:
        return [
            manager_id
            for manager_id in manager_ids()
            if manager_id in self.manager_vars and self.manager_vars[manager_id].get()
        ]

    def _settings_payload(self) -> dict[str, object]:
        return {
            "manager_paths": self._manual_paths(),
            "download_dir": self.download_dir_var.get().strip(),
            "handoff_manager": self._label_to_manager.get(self.handoff_var.get(), "fdm"),
            "benchmark_managers": self._selected_benchmark_managers(),
            "size_bytes": SIZE_MAP.get(self.size_var.get(), DEFAULT_SIZE_BYTES),
            "throttle_bps": THROTTLE_MAP.get(self.throttle_var.get(), DEFAULT_THROTTLE_BPS),
            "connections": CONNECTION_MAP.get(self.connections_var.get(), DEFAULT_CONNECTIONS),
            "repeats": REPEAT_MAP.get(self.repeats_var.get(), DEFAULT_REPEATS),
            "delete_files": bool(self.delete_var.get()),
        }

    def _save_settings_from_ui(self) -> None:
        try:
            self._settings = self._store.save_settings(self._settings_payload())
            if self.settings_note.winfo_manager():
                self.settings_note.pack_forget()
        except BenchmarkStoreError as exc:
            self.settings_note.configure(text=exc.message)
            if not self.settings_note.winfo_manager():
                self.settings_note.pack(fill="x", pady=(4, 0))
        except Exception:
            log.exception("Benchmark settings could not be saved")

    def _on_setting_changed(self, _value: object = None) -> None:
        self._update_handoff_connections_label()
        self._save_settings_from_ui()

    def _on_setting_event(self, _event: object = None) -> None:
        self._save_settings_from_ui()

    def _on_handoff_changed(self, _value: object = None) -> None:
        self._update_handoff_connections_label()
        self._save_settings_from_ui()

    def _browse_download_dir(self) -> None:
        current = self.download_dir_var.get().strip()
        options: dict[str, object] = {
            "parent": self.winfo_toplevel(),
            "title": "Choose the download folder",
            "mustexist": False,
        }
        if current:
            options["initialdir"] = current
        try:
            chosen = filedialog.askdirectory(**options)  # type: ignore[arg-type]
        except Exception:
            chosen = ""
        if chosen:
            self.download_dir_var.set(chosen)
            self._save_settings_from_ui()

    # ----------------------------------------------------------------- handoff
    def on_resolved(self, result: object | None) -> None:
        self._resolved = result
        self._sync_handoff_from_result()

    def _sync_handoff_from_result(self) -> None:
        if self._closed:
            return
        result = self._get_result()
        try:
            from .models import ResolveState

            ready = bool(
                result is not None
                and getattr(result, "state", None) is ResolveState.READY
                and getattr(result, "final_url", "")
            )
        except Exception:
            ready = False
        self._has_sendable = ready
        if ready and result is not None:
            filename = getattr(result, "filename", None) or "Resolved file"
            host = getattr(result, "host", None) or "direct link"
            self.handoff_link_label.configure(
                text=f"Ready: {filename} · {host}", text_color=INK
            )
            self.handoff_link_note.configure(
                text=(
                    "The final resolved URL is sent exactly as resolved, including its signed "
                    "query parameters. Use Send with to select a manager."
                )
            )
        else:
            self.handoff_link_label.configure(
                text="No direct download link is ready.", text_color=MUTED
            )
            if result is not None:
                note = (
                    "The current result is not a direct download link. Resolve a direct file "
                    "link first, then return here to send it."
                )
            else:
                note = "Resolve a link in the Resolve link tab, then return here to send it."
            self.handoff_link_note.configure(text=note)
        self._update_handoff_button()

    def _update_handoff_button(self) -> None:
        if not hasattr(self, "handoff_button"):
            return
        enabled = self._has_sendable and not self._handoff_busy and not self._running
        self.handoff_button.configure(
            state="normal" if enabled else "disabled",
            text="Sending..." if self._handoff_busy else "Send resolved link",
        )

    def _set_handoff_status(self, text: str, tone: str = "muted") -> None:
        colors = {"muted": MUTED, "ok": SUCCESS_FG, "error": ERROR_FG, "info": INFO_FG}
        self.handoff_status.configure(text=text, text_color=colors.get(tone, MUTED))
        if text:
            if not self.handoff_status.winfo_manager():
                self.handoff_status.pack(fill="x", pady=(8, 0))
        elif self.handoff_status.winfo_manager():
            self.handoff_status.pack_forget()

    def _send_handoff(self) -> None:
        if self._handoff_busy:
            return
        if self._running:
            self._set_handoff_status("Wait for the benchmark to finish before sending a link.", "error")
            return
        result = self._get_result()
        try:
            from .models import ResolveState

            ready = bool(
                result is not None
                and getattr(result, "state", None) is ResolveState.READY
                and getattr(result, "final_url", "")
            )
        except Exception:
            ready = False
        if not ready or result is None:
            self._set_handoff_status(
                "Resolve a direct download link first. The current result cannot be sent.", "error"
            )
            return
        folder_text = self.download_dir_var.get().strip()
        if not folder_text:
            self._set_handoff_status("Choose a download folder first.", "error")
            return
        try:
            headers = parse_header_input(self.header_var.get())
        except ManagerError as exc:
            self._set_handoff_status(exc.message, "error")
            return
        manager_id = self._label_to_manager.get(self.handoff_var.get(), "fdm")
        self._apply_paths_from_entries()
        self._save_settings_from_ui()
        manual_path = self._manual_paths().get(manager_id)
        connections = CONNECTION_MAP.get(self.connections_var.get(), DEFAULT_CONNECTIONS)
        filename = getattr(result, "filename", None) or None
        url = str(getattr(result, "final_url", "") or "")
        manager_name = self._manager_names.get(manager_id, manager_id)
        self._handoff_busy = True
        self._update_handoff_button()
        self._set_handoff_status(f"Sending the resolved link to {manager_name}...", "info")
        self._handoff_thread = threading.Thread(
            target=self._handoff_worker,
            args=(manager_id, url, folder_text, filename, connections, headers, manual_path),
            daemon=True,
            name="ulr-manager-handoff",
        )
        self._handoff_thread.start()

    def _handoff_worker(
        self,
        manager_id: str,
        url: str,
        directory: str,
        filename: str | None,
        connections: int,
        headers: tuple[tuple[str, str], ...],
        manual_path: str | None,
    ) -> None:
        try:
            task = DownloadTask(
                url=url,
                download_dir=Path(directory),
                filename=filename,
                connections=connections,
                headers=headers,
            )
            handoff = send_with_manager(
                manager_id, task, manual_path=manual_path
            )
        except ManagerError as exc:
            detail = exc.message
            if exc.hint:
                detail += " " + exc.hint
            self._handoff_queue.put(("error", detail, None))
            return
        except Exception:
            log.exception("Unexpected download-manager handoff error")
            self._handoff_queue.put(
                ("error", "The link could not be sent because of an unexpected error.", None)
            )
            return
        self._handoff_queue.put(("ok", handoff, None))

    def _poll_handoff(self) -> None:
        while True:
            try:
                kind, payload, hint = self._handoff_queue.get_nowait()
            except queue.Empty:
                break
            self._handoff_busy = False
            self._update_handoff_button()
            if kind == "ok" and isinstance(payload, HandoffResult):
                text = payload.message
                if payload.notes:
                    text += " " + " ".join(payload.notes)
                self._set_handoff_status(text, "ok")
                log.info(
                    "Sent resolved URL to %s using %s.",
                    payload.manager_name,
                    payload.mode,
                )
            else:
                text = str(payload or "The link could not be sent.")
                if hint:
                    text += " " + str(hint)
                self._set_handoff_status(text, "error")

    # --------------------------------------------------------------- benchmark
    def _build_config(self) -> BenchmarkConfig:
        selected = self._selected_benchmark_managers()
        if not selected:
            raise BenchmarkError(
                "Select at least one supported download manager.",
                hint="Tick a ready manager in the Download managers card, then select Start benchmark.",
            )
        return BenchmarkConfig(
            manager_ids=tuple(selected),
            size_bytes=SIZE_MAP.get(self.size_var.get(), DEFAULT_SIZE_BYTES),
            throttle_bps=THROTTLE_MAP.get(self.throttle_var.get(), DEFAULT_THROTTLE_BPS),
            connections=CONNECTION_MAP.get(self.connections_var.get(), DEFAULT_CONNECTIONS),
            repeats=REPEAT_MAP.get(self.repeats_var.get(), DEFAULT_REPEATS),
            delete_files=bool(self.delete_var.get()),
            manual_paths=self._manual_paths(),
            headers=(),
        )

    def _start_benchmark(self) -> None:
        if self._running or self._closed:
            return
        self._apply_paths_from_entries()
        self._save_settings_from_ui()
        try:
            config = self._build_config()
        except BenchmarkError as exc:
            self._set_run_status("Benchmark not started", tone="error")
            self.run_status.configure(text=exc.message + ((" " + exc.hint) if exc.hint else ""))
            return
        self._running = True
        self._running_manager = None
        self._live_summaries = {}
        self._session = None
        self._summaries = {}
        self._cancel_event = threading.Event()
        self._graph_series = []
        self._graph_active = None
        self._graph_dirty = True
        self.progress_bar.set(0.0)
        self.run_status.configure(text="Starting benchmark...", text_color=INK)
        self.live_stats.configure(text="Preparing the local test file and server...")
        self.graph_caption.configure(text="Starting...")
        self._set_running_ui(True)
        self._render_dashboard()
        self._render_details()
        self._update_action_buttons()
        self._draw_graph()
        self._set_action_status("")
        self._worker_thread = threading.Thread(
            target=self._benchmark_worker,
            args=(config,),
            daemon=True,
            name="ulr-benchmark-worker",
        )
        self._worker_thread.start()

    def _benchmark_worker(self, config: BenchmarkConfig) -> None:
        runner = BenchmarkRunner(store=self._store)
        try:
            session = runner.run(
                config,
                progress_callback=self._event_queue.put,
                cancel_event=self._cancel_event,
            )
        except BenchmarkError as exc:
            self._event_queue.put(("runner_error", exc.message, exc.hint))
            return
        except Exception:
            log.exception("Unexpected benchmark worker error")
            self._event_queue.put(
                (
                    "runner_error",
                    "The benchmark stopped because of an unexpected error.",
                    "Open the log folder for details, then try again.",
                )
            )
            return
        self._event_queue.put(("runner_done", session, None))

    def _stop_benchmark(self) -> None:
        if not self._running or self._cancel_event is None:
            return
        self._cancel_event.set()
        self.stop_button.configure(state="disabled", text="Stopping...")
        self.run_status.configure(
            text="Stopping after the current action. Completed runs will be kept.", text_color=WARNING_FG
        )

    def _set_run_status(self, text: str, *, tone: str = "muted") -> None:
        colors = {"muted": MUTED, "ok": SUCCESS_FG, "error": ERROR_FG, "info": INFO_FG, "warning": WARNING_FG}
        # This helper is used before run_status exists only for early errors.
        if hasattr(self, "run_status"):
            self.run_status.configure(text=text, text_color=colors.get(tone, MUTED))

    def _set_running_ui(self, running: bool) -> None:
        self.start_button.configure(state="disabled" if running else "normal")
        self.stop_button.configure(
            state="normal" if running else "disabled", text="Stop"
        )
        for menu in self.option_menus:
            menu.configure(state="disabled" if running else "normal")
        self.delete_checkbox.configure(state="disabled" if running else "normal")
        for manager_id in manager_ids():
            can = self._can_benchmark.get(manager_id, False)
            self.manager_checkboxes[manager_id].configure(
                state="normal" if (can and not running) else "disabled"
            )
            self.manager_path_entries[manager_id].configure(
                state="disabled" if running else "normal"
            )
            self.manager_browse_buttons[manager_id].configure(
                state="disabled" if running else "normal"
            )
        self.refresh_managers_button.configure(state="disabled" if running else "normal")
        self.history_menu.configure(
            state="disabled" if (running or not self._history) else "normal"
        )
        self.detail_menu.configure(
            state="disabled" if (running or self._session is None) else "normal"
        )
        self._update_handoff_button()
        self._update_action_buttons()

    def _poll_benchmark(self) -> bool:
        changed_graph = False
        processed = 0
        while processed < 400:
            try:
                item = self._event_queue.get_nowait()
            except queue.Empty:
                break
            processed += 1
            if isinstance(item, ProgressEvent):
                changed_graph = self._handle_progress_event(item) or changed_graph
            elif isinstance(item, tuple) and len(item) >= 2:
                if item[0] == "runner_error":
                    self._handle_runner_error(str(item[1]), str(item[2]) if len(item) > 2 and item[2] else None)
                elif item[0] == "runner_done" and isinstance(item[1], BenchmarkSession):
                    self._handle_runner_done(item[1])
        if changed_graph or self._graph_dirty:
            self._draw_graph()
        return processed > 0

    def _handle_progress_event(self, event: ProgressEvent) -> bool:
        if event.kind == "session_started":
            self._graph_series = []
            self._graph_active = None
            self._graph_dirty = True
            self.graph_caption.configure(text="Live")
            self.progress_bar.set(0.0)
            self.live_stats.configure(text="Preparing managers...")
            self.run_status.configure(text=event.message or "Benchmark started.", text_color=INK)
            return True
        if event.kind == "manager_started":
            self._running_manager = event.manager_id
            self.live_stats.configure(text=f"Starting {event.manager_name}...")
            self.run_status.configure(text=event.message or f"Benchmarking {event.manager_name}...", text_color=INK)
            self.graph_caption.configure(text=f"Live: {event.manager_name}")
            self._render_dashboard()
            return False
        if event.kind == "phase_started":
            label = PHASE_LABELS.get(event.phase, event.phase or "run")
            self._graph_active = {
                "manager_id": event.manager_id,
                "label": f"{event.manager_name} · {event.repeat}/{event.repeats} · {label}",
                "points": [(0.0, 0.0)],
            }
            self._graph_dirty = True
            self.progress_bar.set(max(0.0, min(1.0, event.percent / 100.0)))
            self.run_status.configure(text=event.message or f"{event.manager_name} · {label}", text_color=INK)
            self.live_stats.configure(text=f"{event.manager_name} · run {event.repeat}/{event.repeats} · {label}")
            self.graph_caption.configure(text=f"Live: {event.manager_name} · {label}")
            return True
        if event.kind == "progress":
            if self._graph_active is None:
                label = PHASE_LABELS.get(event.phase, event.phase or "run")
                self._graph_active = {
                    "manager_id": event.manager_id,
                    "label": f"{event.manager_name} · {event.repeat}/{event.repeats} · {label}",
                    "points": [],
                }
            points = self._graph_active.get("points")
            if isinstance(points, list):
                points.append((max(0.0, event.elapsed_seconds), max(0.0, event.speed_mib_s)))
                if len(points) > 700:
                    del points[:100]
            self.progress_bar.set(max(0.0, min(1.0, event.percent / 100.0)))
            phase_label = PHASE_LABELS.get(event.phase, event.phase or "")
            self.run_status.configure(
                text=(
                    f"{event.manager_name} · run {event.repeat}/{event.repeats} · {phase_label} · "
                    f"{event.percent:.0f}%"
                ),
                text_color=INK,
            )
            self.live_stats.configure(
                text=(
                    f"{event.speed_mib_s:.2f} MiB/s live · {event.average_mib_s:.2f} MiB/s average · "
                    f"{event.peak_mib_s:.2f} MiB/s session peak · {event.elapsed_seconds:.1f} s · "
                    f"{format_exact_size(event.bytes_done)} of {format_exact_size(event.bytes_total)}"
                )
            )
            return True
        if event.kind == "phase_finished":
            if self._graph_active is not None:
                self._graph_series.append(self._graph_active)
                if len(self._graph_series) > 12:
                    del self._graph_series[: len(self._graph_series) - 12]
                self._graph_active = None
            self._graph_dirty = True
            label = PHASE_LABELS.get(event.phase, event.phase or "")
            if event.trial_status in {"completed", "measured"}:
                self.progress_bar.set(1.0)
            self.live_stats.configure(
                text=(
                    f"{event.manager_name} · {label}: {event.trial_status} · "
                    f"average {format_mib_s(event.average_mib_s)} · peak {format_mib_s(event.peak_mib_s)} · "
                    f"{format_seconds(event.elapsed_seconds)}"
                )
            )
            return True
        if event.kind == "manager_finished":
            if event.summary is not None:
                self._live_summaries[event.summary.manager_id] = event.summary
            self._running_manager = None
            self.live_stats.configure(
                text=f"{event.manager_name} finished. Starting the next selected manager..."
            )
            self.run_status.configure(text=event.message or f"{event.manager_name} finished.", text_color=INK)
            self._render_dashboard()
            return False
        if event.kind == "session_finished":
            self.run_status.configure(text=event.message or "Benchmark finished.", text_color=INK)
            return False
        return False

    def _handle_runner_error(self, message: str, hint: str | None) -> None:
        self._running = False
        self._running_manager = None
        self._cancel_event = None
        self._set_running_ui(False)
        self.run_status.configure(
            text=(message + ((" " + hint) if hint else "")), text_color=ERROR_FG
        )
        self.live_stats.configure(text="The benchmark did not finish.")
        self.graph_caption.configure(text="No live data")
        self._render_dashboard()
        self._render_details()
        self._update_action_buttons()

    def _handle_runner_done(self, session: BenchmarkSession) -> None:
        self._running = False
        self._running_manager = None
        self._cancel_event = None
        self._set_running_ui(False)
        self._apply_session(session, select_history=True, keep_graph=True)
        if session.cancelled:
            self.run_status.configure(
                text=(
                    "Benchmark stopped. Completed runs are shown and saved."
                    if not session.fastest_ids
                    else session.fastest_note
                ),
                text_color=WARNING_FG,
            )
            self.live_stats.configure(text="Cancelled by user.")
        else:
            self.run_status.configure(
                text=session.fastest_note or "Benchmark finished.", text_color=INK
            )
            self.live_stats.configure(
                text=(
                    f"Finished {len(session.managers)} manager(s). "
                    + ("History saved." if session.history_saved else "History was not saved.")
                )
            )
        self.graph_caption.configure(text="Live: finished")
        self.progress_bar.set(0.0 if session.cancelled and not session.fastest_ids else 1.0)

    # ------------------------------------------------------------------ display
    def _apply_session(
        self,
        session: BenchmarkSession,
        *,
        select_history: bool = False,
        keep_graph: bool = False,
    ) -> None:
        self._session = session
        self._summaries = {item.manager_id: item for item in session_summaries(session)}
        self._running = False
        self._running_manager = None
        if not keep_graph:
            self._graph_series = []
            self._graph_active = None
            self._graph_dirty = True
            self._draw_graph()
        self._render_dashboard()
        self._render_details()
        if select_history:
            self._build_history_labels(selected_id=session.session_id)
        else:
            self._update_history_selection()
        self._update_action_buttons()
        self._sync_handoff_from_result()
        self._set_running_ui(False)

    def _render_dashboard(self) -> None:
        summaries = self._live_summaries if self._running else self._summaries
        session = self._session
        for manager_id, widgets in self.table_rows.items():
            summary = summaries.get(manager_id)
            frame = widgets["frame"]
            name_label = widgets["name"]
            avg_label = widgets["avg"]
            peak_label = widgets["peak"]
            time_label = widgets["time"]
            result_label = widgets["result"]
            assert isinstance(frame, ctk.CTkFrame)
            assert isinstance(name_label, ctk.CTkLabel)
            assert isinstance(avg_label, ctk.CTkLabel)
            assert isinstance(peak_label, ctk.CTkLabel)
            assert isinstance(time_label, ctk.CTkLabel)
            assert isinstance(result_label, ctk.CTkLabel)
            fastest = bool(summary and summary.fastest)
            if fastest:
                frame.configure(fg_color=SUCCESS_BG, border_color=SUCCESS_BORDER)
                name_label.configure(text_color=SUCCESS_FG)
                result_label.configure(text_color=SUCCESS_FG)
            else:
                frame.configure(fg_color=SOFT, border_color="#E6EBF5")
                name_label.configure(text_color=INK)
                result_label.configure(text_color=MUTED)
            if summary is not None:
                avg_label.configure(text=format_mib_s(summary.average_speed_mib_s))
                peak_label.configure(text=format_mib_s(summary.peak_speed_mib_s))
                time_label.configure(text=format_seconds(summary.average_time_seconds))
                result_label.configure(
                    text=("★ Fastest · " if fastest else "") + summary.result_text
                )
                if summary.fastest:
                    result_label.configure(text_color=SUCCESS_FG)
            elif self._running and self._running_manager == manager_id:
                avg_label.configure(text="—")
                peak_label.configure(text="—")
                time_label.configure(text="—")
                result_label.configure(text="Running...")
            else:
                avg_label.configure(text="—")
                peak_label.configure(text="—")
                time_label.configure(text="—")
                result_label.configure(text="Not run")

        if self._running:
            self._set_fastest_banner(
                "info",
                "Benchmark in progress",
                "Results appear as each manager finishes. The fastest manager is named only after repeated runs complete.",
            )
            self.session_info.configure(
                text=(
                    "Managers run sequentially against one local test file. History and CSV "
                    "include server throttle pacing, connection-cap behavior, failed runs and resume results."
                )
            )
        elif session is not None:
            names = self._known_fastest_names(session)
            if names:
                self._set_fastest_banner(
                    "success",
                    "Fastest manager: " + ", ".join(names),
                    session.fastest_note,
                )
            else:
                self._set_fastest_banner(
                    "info",
                    "Fastest manager: not identified",
                    session.fastest_note or "Run at least two repeats with two eligible managers.",
                )
            when = self._format_when(session.started_at)
            fastest_text = (" · Fastest: " + ", ".join(names)) if names else ""
            notes = (" · " + " ".join(session.notes)) if session.notes else ""
            self.session_info.configure(
                text=(
                    f"Session {when} · {format_exact_size(session.test_size_bytes)} test file · "
                    f"SHA-256 {session.test_sha256[:16]}… · server cap "
                    f"{format_throttle(session.throttle_bytes_per_sec)} · "
                    f"{session.connections} connection(s) · {session.repeats} repeat(s)"
                    f"{fastest_text}{notes}"
                )
            )
        else:
            self._set_fastest_banner(
                "info",
                "No benchmark results yet",
                "Select managers, choose settings, then select Start benchmark.",
            )
            self.session_info.configure(text="")

    def _set_fastest_banner(self, tone: str, title: str, message: str) -> None:
        tones = {
            "info": (INFO_BG, INFO_BORDER, INFO_FG),
            "success": (SUCCESS_BG, SUCCESS_BORDER, SUCCESS_FG),
            "warning": (WARNING_BG, WARNING_BORDER, WARNING_FG),
            "error": (ERROR_BG, ERROR_BORDER, ERROR_FG),
        }
        background, border, foreground = tones.get(tone, tones["info"])
        self.fastest_banner.configure(fg_color=background, border_color=border)
        self.fastest_title.configure(text=title, text_color=foreground)
        self.fastest_message.configure(text=message, text_color=foreground)

    def _set_details_text(self, text: str) -> None:
        self.details_box.configure(state="normal")
        self.details_box.delete("1.0", "end")
        self.details_box.insert("1.0", text)
        self.details_box.configure(state="disabled")

    def _render_details(self) -> None:
        session = self._session
        if session is None:
            if self._running:
                self.detail_menu.configure(state="disabled", values=["Benchmark running"])
                self.detail_var.set("Benchmark running")
                self._set_details_text("Detailed results will appear after the benchmark finishes.")
            else:
                self.detail_menu.configure(state="disabled", values=["No results"])
                self.detail_var.set("No results")
                self._set_details_text("Detailed results will appear after a benchmark finishes.")
            return
        labels = [self._manager_to_label.get(item.manager_id, item.manager_name) for item in session.managers]
        if not labels:
            self.detail_menu.configure(state="disabled", values=["No results"])
            self.detail_var.set("No results")
            self._set_details_text("This session has no manager results.")
            return
        current = self.detail_var.get()
        if current not in labels:
            self.detail_var.set(labels[0])
            current = labels[0]
        self.detail_menu.configure(state="disabled" if self._running else "normal", values=labels)
        manager = next(
            (
                item
                for item in session.managers
                if self._manager_to_label.get(item.manager_id, item.manager_name) == current
            ),
            session.managers[0],
        )
        self._set_details_text(describe_manager(session, manager))

    # -------------------------------------------------------------------- graph
    def _on_graph_resize(self, _event: object = None) -> None:
        if not self._closed:
            self._draw_graph()

    def _draw_graph(self) -> None:
        if self._closed:
            return
        self._graph_dirty = False
        canvas = self.graph_canvas
        canvas.delete("all")
        width = max(int(canvas.winfo_width()), 340)
        height = max(int(canvas.winfo_height()), 180)
        left, right, top, bottom = 52, 16, 30, 26
        plot_w = max(10, width - left - right)
        plot_h = max(10, height - top - bottom)
        series: list[dict[str, object]] = list(self._graph_series)
        if self._graph_active is not None:
            series.append(self._graph_active)
        usable = []
        for item in series:
            points = item.get("points")
            if isinstance(points, list) and len(points) >= 1:
                usable.append(item)
        if not usable:
            canvas.create_text(
                width / 2,
                height / 2,
                text="Live download speed will appear here when a benchmark is running.",
                fill=MUTED,
                font=(UI_FONT, 11),
            )
            return
        max_t = 0.0
        max_s = 0.0
        for item in usable:
            for elapsed, speed in item["points"]:  # type: ignore[misc]
                max_t = max(max_t, float(elapsed))
                max_s = max(max_s, float(speed))
        max_t = max(1.0, max_t * 1.08)
        max_s = max(0.5, max_s * 1.18)
        # Round the y-axis ceiling to a clean value.
        step = 0.5 if max_s <= 2.5 else (1.0 if max_s <= 10 else 2.0)
        max_s = step * (int(max_s / step) + 1)
        for index in range(5):
            fraction = index / 4
            y = top + plot_h * (1 - fraction)
            canvas.create_line(left, y, width - right, y, fill="#E8ECF4", width=1)
            canvas.create_text(
                left - 7,
                y,
                text=f"{max_s * fraction:.1f}",
                fill=MUTED,
                anchor="e",
                font=(UI_FONT, 8),
            )
            x = left + plot_w * fraction
            canvas.create_line(x, top, x, top + plot_h, fill="#F0F3F9", width=1)
            canvas.create_text(
                x,
                top + plot_h + 11,
                text=f"{max_t * fraction:.1f}s",
                fill=MUTED,
                anchor="n",
                font=(UI_FONT, 8),
            )
        canvas.create_text(
            10,
            top + plot_h / 2,
            text="MiB/s",
            fill=MUTED,
            angle=90,
            font=(UI_FONT, 8),
        )
        shown = usable[-4:]
        legend_x = left
        for item in shown:
            manager_id = str(item.get("manager_id") or "")
            color = MANAGER_COLORS.get(manager_id, ACCENT)
            active = item is self._graph_active
            canvas.create_line(
                legend_x, 12, legend_x + 14, 12, fill=color, width=2 if active else 1
            )
            label = canvas.create_text(
                legend_x + 18,
                12,
                text=str(item.get("label") or manager_id),
                fill=INK if active else MUTED,
                anchor="w",
                font=(UI_FONT, 8),
            )
            bbox = canvas.bbox(label)
            if bbox and bbox[2] > width - 10:
                canvas.itemconfigure(label, text=str(item.get("label") or manager_id)[:18] + "…")
                bbox = canvas.bbox(label)
            legend_x = (bbox[2] if bbox else legend_x + 80) + 14
        for item in shown:
            manager_id = str(item.get("manager_id") or "")
            color = MANAGER_COLORS.get(manager_id, ACCENT)
            active = item is self._graph_active
            coords: list[float] = []
            for elapsed, speed in item["points"]:  # type: ignore[misc]
                x = left + plot_w * min(1.0, float(elapsed) / max_t)
                y = top + plot_h * (1 - min(1.0, float(speed) / max_s))
                coords.extend([x, y])
            if len(coords) >= 4:
                canvas.create_line(
                    *coords,
                    fill=color,
                    width=2.5 if active else 1.5,
                    smooth=False,
                    dash=() if active else (4, 3),
                )
            if coords:
                canvas.create_oval(
                    coords[-2] - 2.5,
                    coords[-1] - 2.5,
                    coords[-2] + 2.5,
                    coords[-1] + 2.5,
                    fill=color,
                    outline=color,
                )

    # ----------------------------------------------------------------- history
    def _format_when(self, iso_text: str) -> str:
        text = (iso_text or "").strip()
        if not text:
            return "unknown time"
        try:
            stamp = datetime.fromisoformat(text)
            if stamp.tzinfo is not None:
                stamp = stamp.astimezone()
            return stamp.strftime("%Y-%m-%d %H:%M")
        except ValueError:
            return text[:16].replace("T", " ")

    def _known_fastest_names(self, session: BenchmarkSession) -> list[str]:
        names: list[str] = []
        for manager_id in session.fastest_ids:
            try:
                name = get_manager(manager_id).name
            except ManagerError:
                continue
            if name not in names:
                names.append(name)
        return names

    def _session_label(self, session: BenchmarkSession) -> str:
        when = self._format_when(session.started_at)
        size = format_size_bytes(session.test_size_bytes)
        fastest = ""
        names = self._known_fastest_names(session)
        if names:
            fastest = " · " + "/".join(names)
        return (
            f"{when} · {size} · {session.repeats} repeat(s) · "
            f"{session.connections} conn{fastest} · #{session.session_id[-6:]}"
        )

    def _build_history_labels(self, *, selected_id: str | None = None) -> None:
        if self._closed:
            return
        try:
            self._history = self._store.load_history()
        except Exception:
            log.exception("Benchmark history could not be loaded")
            self._history = []
        labels: list[str] = []
        self._history_labels = {}
        chosen_label = None
        for session in self._history:
            label = self._session_label(session)
            # Guarantee unique labels even if two sessions share a timestamp.
            if label in self._history_labels:
                label = label + "-" + session.session_id[-4:]
            self._history_labels[label] = session.session_id
            labels.append(label)
            if selected_id is not None and session.session_id == selected_id:
                chosen_label = label
        if chosen_label is None and labels:
            chosen_label = labels[0]
        self.history_menu.configure(values=labels or ["No saved history"])
        if labels:
            self.history_var.set(chosen_label or labels[0])
            if not self._running:
                self.history_menu.configure(state="normal")
        else:
            self.history_var.set("No saved history")
            self.history_menu.configure(state="disabled")
        self._update_history_info()

    def _update_history_selection(self) -> None:
        if not self._session:
            return
        for label, session_id in self._history_labels.items():
            if session_id == self._session.session_id:
                self.history_var.set(label)
                return

    def _update_history_info(self) -> None:
        if not self._history:
            self.history_info.configure(text="No saved history.")
            return
        self.history_info.configure(
            text=(
                f"{len(self._history)} saved session(s). Newest first; "
                "select a session to view its dashboard and details."
            )
        )

    def _on_history_selected(self, _label: str | None = None) -> None:
        if self._running:
            return
        session_id = self._history_labels.get(self.history_var.get())
        if not session_id:
            return
        session = next((item for item in self._history if item.session_id == session_id), None)
        if session is None:
            return
        self._apply_session(session, select_history=False)
        if not session.cancelled:
            self.run_status.configure(text=session.fastest_note or "Saved session loaded.", text_color=INK)
        self.live_stats.configure(text="Showing a saved session. No benchmark is running.")
        self.graph_caption.configure(text="Saved session (no live data)")

    def _update_action_buttons(self) -> None:
        if not hasattr(self, "export_button"):
            return
        has_session = self._session is not None and not self._running
        self.export_button.configure(state="normal" if has_session else "disabled")
        kept = bool(has_session and self._session and self._session.files_kept)
        self.delete_files_button.configure(state="normal" if kept else "disabled")
        self.detail_menu.configure(
            state="normal" if (has_session and self._session is not None and bool(self._session.managers)) else "disabled"
        )

    def _set_action_status(self, text: str, tone: str = "muted") -> None:
        colors = {"muted": MUTED, "ok": SUCCESS_FG, "error": ERROR_FG, "info": INFO_FG}
        self.action_status.configure(text=text, text_color=colors.get(tone, MUTED))
        if text:
            if not self.action_status.winfo_manager():
                self.action_status.pack(fill="x", pady=(6, 0))
        elif self.action_status.winfo_manager():
            self.action_status.pack_forget()

    def _export_csv(self) -> None:
        session = self._session
        if session is None or self._running:
            self._set_action_status("Run or load a benchmark before exporting.", "error")
            return
        try:
            path = filedialog.asksaveasfilename(
                parent=self.winfo_toplevel(),
                title="Export benchmark results to CSV",
                defaultextension=".csv",
                initialfile=f"benchmark-results-{session.session_id}.csv",
                filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            )
        except Exception:
            path = ""
        if not path:
            return
        try:
            saved = export_session_csv(session, path)
        except OSError:
            self._set_action_status("The CSV file could not be saved. Check the folder and try again.", "error")
            return
        self._set_action_status(f"CSV exported to: {saved}", "ok")
        log.info("Exported benchmark session %s to CSV.", session.session_id)

    def _delete_kept_files(self) -> None:
        session = self._session
        if session is None or self._running or not session.files_kept:
            return
        folder = session.files_dir or "the benchmark downloads folder"
        try:
            confirmed = bool(
                messagebox.askyesno(
                    "Delete kept benchmark files?",
                    (
                        "This permanently deletes the downloaded test files for this session:\n\n"
                        f"{folder}\n\nThe benchmark history and metrics stay saved."
                    ),
                    icon="warning",
                    default=messagebox.NO,
                    parent=self.winfo_toplevel(),
                )
            )
        except Exception:
            confirmed = False
        if not confirmed:
            return
        try:
            updated = self._store.delete_session_files(session.session_id)
        except BenchmarkStoreError as exc:
            self._set_action_status(exc.message, "error")
            return
        except Exception:
            log.exception("Kept benchmark files could not be deleted")
            self._set_action_status("The kept benchmark files could not be deleted.", "error")
            return
        if updated is None:
            self._set_action_status("The saved session was not found in history.", "error")
            return
        self._session = updated
        self._build_history_labels(selected_id=updated.session_id)
        self._render_details()
        self._update_action_buttons()
        self._set_action_status("Kept benchmark files deleted. Metrics remain in history.", "ok")

    # ----------------------------------------------------------- external calls
    def on_show(self) -> None:
        if self._closed or self._running:
            return
        self.refresh_managers()
        self._sync_handoff_from_result()

    def on_resize(self, width: int) -> None:
        if self._closed:
            return
        content_wrap = max(280, width - 130)
        for label in self._wrapping_labels:
            try:
                label.configure(wraplength=content_wrap)
            except Exception:
                pass
        status_wrap = max(160, min(480, int(width * 0.44)))
        for label in self.manager_status_labels.values():
            label.configure(wraplength=status_wrap)
        capability_wrap = max(150, min(360, int(width * 0.33)))
        for label in self.manager_capability_labels.values():
            label.configure(wraplength=capability_wrap)
        if hasattr(self, "graph_canvas"):
            self._draw_graph()

    def poll(self) -> None:
        if self._closed:
            return
        self._poll_handoff()
        self._poll_benchmark()

    def shutdown(self) -> None:
        self._closed = True
        if self._cancel_event is not None:
            try:
                self._cancel_event.set()
            except Exception:
                pass
        thread = self._worker_thread
        if (
            thread is not None
            and thread.is_alive()
            and thread is not threading.current_thread()
        ):
            # Wait for cancel, child-process shutdown and temp-file cleanup.
            thread.join(timeout=12.0)
        handoff = self._handoff_thread
        if (
            handoff is not None
            and handoff.is_alive()
            and handoff is not threading.current_thread()
        ):
            handoff.join(timeout=2.0)
