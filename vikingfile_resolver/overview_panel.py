"""Overview dashboard: live transfer telemetry, recent files and tool state."""

from __future__ import annotations

import logging
import os
import time
import tkinter as tk
from typing import Any, Mapping

import customtkinter as ctk

from . import __version__
from .catalog import manager_directory, provider_directory
from .download_managers import manager_display_name
from .queue_models import (
    format_eta,
    format_size,
    format_speed,
    format_time,
    overall_progress_display,
)
from .theme import (
    FONT_MONO,
    FONT_UI,
    active_style,
    build_retint_map,
    card_inset,
    display_font,
    font,
    mono_font,
    retint_tree,
    surface_color,
)
from .ui_kit import (
    ChangeGuard,
    empty_art,
    panel,
    primary_button,
    secondary_button,
    section_header,
    style_tag,
    tag,
)

log = logging.getLogger(__name__)

_STATUS_TONES = {
    "Waiting": ("info", "cyan"),
    "Resolving": ("info", "info"),
    "Downloading": ("success", "accent"),
    "Paused": ("warning", "warning"),
    "Failed": ("error", "error"),
    "Cancelled": ("neutral", "text_dim"),
}


class OverviewPanel(ctk.CTkScrollableFrame):
    """Start page that summarises the queue, history, managers and hosts."""

    def __init__(self, master: object, *, app: Any) -> None:
        self.app = app
        self.c: dict[str, str] = app.palette
        super().__init__(
            master,
            fg_color=self.c["bg"],
            corner_radius=0,
            scrollbar_button_color=self.c["scroll"],
            scrollbar_button_hover_color=self.c["scroll_hover"],
        )
        self._visible = False
        self._samples: list[tuple[float, float]] = []
        self._last_sample_at = 0.0
        self._last_poll = 0.0
        self._active_guard = ChangeGuard()
        self._recent_guard = ChangeGuard()
        self._active_widgets: dict[str, dict[str, Any]] = {}
        self._active_order: list[str] = []
        self._manager_rows: list[dict[str, object]] = []
        self._manager_sig: tuple[object, ...] | None = None
        self._host_sig: tuple[object, ...] | None = None
        self._last_directory_at = 0.0
        self._paths_key: tuple[object, ...] | None = None
        self._width = 1000
        self._wrap_labels: list[ctk.CTkLabel] = []
        self._chart_guard = ChangeGuard()
        self._chart_job: str | None = None
        self._telemetry_guard = ChangeGuard()
        self._overall_bar_guard = ChangeGuard()
        self._sample_note_guard = ChangeGuard()
        self._build_ui()

    # ------------------------------------------------------------------ layout
    def _build_ui(self) -> None:
        # A rebuild creates a new, empty chart canvas and fresh labels.
        self._chart_guard.reset()
        self._sample_note_guard.reset()
        self._manager_sig = None
        self._host_sig = None
        self._build_telemetry()
        cols = ctk.CTkFrame(self, fg_color="transparent")
        cols.pack(fill="x", padx=28, pady=(10, 0))
        self._cols_frame = cols
        cols.grid_columnconfigure(0, weight=3, uniform="overview")
        cols.grid_columnconfigure(1, weight=2, uniform="overview")
        left = ctk.CTkFrame(cols, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 30))
        right = ctk.CTkFrame(cols, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew", padx=(0, 0))
        self._build_active(left)
        self._build_recent(left)
        self._build_managers(right)
        self._build_hosts(right)

        self.footer = ctk.CTkLabel(
            self,
            text=(
                f"Universal Download Link Resolver {__version__}  ·  Local by design  ·  "
                "Cookies and tokens never reach download managers."
            ),
            font=mono_font(9),
            text_color=self.c["text_dim"],
            anchor="center",
            justify="center",
        )
        self.footer.pack(fill="x", padx=28, pady=(18, 18))
        self._wrap_labels.append(self.footer)

    def _build_telemetry(self) -> None:
        c = self.c
        if active_style().get("cards"):
            _card, section = panel(self, c, side_pad=28, top_pad=8, inner_y=(8, 14))
        else:
            section = ctk.CTkFrame(self, fg_color="transparent")
            section.pack(fill="x", padx=28, pady=(8, 2))
        header, _ = section_header(section, c, "01 / TRANSFER TELEMETRY")
        self.state_badge = tag(header, c, "IDLE", "neutral")
        self.state_badge.pack(side="right")

        scope = ctk.CTkFrame(section, fg_color="transparent")
        scope.pack(fill="x", pady=(8, 0))
        scope.grid_columnconfigure(0, weight=0, minsize=250)
        scope.grid_columnconfigure(1, weight=1)
        scope.grid_rowconfigure(0, weight=1)

        left = ctk.CTkFrame(scope, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 30))
        ctk.CTkLabel(
            left,
            text="LIVE THROUGHPUT",
            font=mono_font(8, weight="bold"),
            text_color=c["text_dim"],
            anchor="w",
        ).pack(anchor="w")
        self.speed_value = ctk.CTkLabel(
            left,
            text="0.00 MiB/s",
            font=display_font(40),
            text_color=c["text"],
            anchor="w",
        )
        self.speed_value.pack(anchor="w", pady=(0, 0))
        self.queue_title = ctk.CTkLabel(
            left,
            text="Queue is idle",
            font=font(11),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=240,
        )
        self.queue_title.pack(fill="x", pady=(0, 10))
        self._wrap_labels.append(self.queue_title)

        progress_head = ctk.CTkFrame(left, fg_color="transparent")
        progress_head.pack(fill="x", pady=(0, 5))
        ctk.CTkLabel(
            progress_head,
            text="OVERALL PROGRESS",
            font=mono_font(8, weight="bold"),
            text_color=c["text_dim"],
        ).pack(side="left")
        self.progress_pct = ctk.CTkLabel(
            progress_head,
            text="0%",
            font=mono_font(10, weight="bold"),
            text_color=c["accent_text"],
        )
        self.progress_pct.pack(side="right")

        self.overall_bar = ctk.CTkProgressBar(
            left,
            height=4,
            corner_radius=0,
            fg_color=c["track"],
            progress_color=c["accent"],
        )
        self.overall_bar.pack(fill="x")
        self.overall_bar.set(0.0)

        eta_row = ctk.CTkFrame(left, fg_color="transparent")
        eta_row.pack(fill="x", pady=(6, 0))
        self.eta_label = ctk.CTkLabel(
            eta_row,
            text="ETA —",
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
        )
        self.eta_label.pack(side="left")
        self.sample_note = ctk.CTkLabel(
            eta_row,
            text="LIVE SAMPLE",
            font=mono_font(8, weight="bold"),
            text_color=c["text_dim"],
            anchor="e",
        )
        self.sample_note.pack(side="right")

        actions = ctk.CTkFrame(left, fg_color="transparent")
        actions.pack(fill="x", pady=(12, 0))
        self.resolve_action = primary_button(
            actions, c, "Resolve a link", self._go_resolve, width=124, height=32
        )
        self.resolve_action.pack(side="left")
        self.queue_action = secondary_button(
            actions, c, "Open queue", self._go_queue, width=98, height=32
        )
        self.queue_action.pack(side="left", padx=(8, 0))

        self.chart_canvas = tk.Canvas(
            scope,
            height=172,
            bg=surface_color(c),
            highlightthickness=0,
            bd=0,
        )
        self.chart_canvas.grid(row=0, column=1, sticky="nsew")
        self.chart_canvas.bind("<Configure>", self._on_chart_resize)

        kpis = ctk.CTkFrame(section, fg_color="transparent")
        kpis.pack(fill="x", pady=(14, 0))
        self._kpi_labels: dict[str, ctk.CTkLabel] = {}
        specs = (
            ("active", "ACTIVE", "accent"),
            ("waiting", "WAITING", "cyan"),
            ("paused", "PAUSED", "warning"),
            ("completed", "COMPLETED", "success"),
            ("failed", "FAILED", "error"),
        )
        for index, (key, label, color_key) in enumerate(specs):
            kpis.grid_columnconfigure(index, weight=1, uniform="kpi")
            cell = ctk.CTkFrame(kpis, fg_color="transparent")
            cell.grid(row=0, column=index, sticky="nsew", padx=(16 if index else 0, 8), pady=4)
            if index:
                sep = ctk.CTkFrame(cell, width=1, fg_color=c["rule_soft"])
                sep.place(x=-14, y=2, relheight=0.84)
            tick = ctk.CTkFrame(cell, width=16, height=2, fg_color=c[color_key], corner_radius=0)
            tick.pack(anchor="w", pady=(0, 5))
            tick.pack_propagate(False)
            value = ctk.CTkLabel(
                cell,
                text="0",
                font=display_font(25),
                text_color=c["text"],
                anchor="w",
            )
            value.pack(anchor="w")
            ctk.CTkLabel(
                cell,
                text=label,
                font=mono_font(8, weight="bold"),
                text_color=c["text_muted"],
                anchor="w",
            ).pack(anchor="w", pady=(1, 0))
            self._kpi_labels[key] = value

    def _build_active(self, parent: object) -> None:
        c = self.c
        _card, inner = panel(parent, c, top_pad=4, side_pad=0, inner_y=(10, 12))
        header, _ = section_header(inner, c, "02 / ACTIVE QUEUE")
        secondary_button(header, c, "Open queue", self._go_queue, width=92, height=27).pack(side="right")
        self.active_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.active_frame.pack(fill="x", pady=(8, 0))

    def _build_recent(self, parent: object) -> None:
        c = self.c
        _card, inner = panel(parent, c, top_pad=10, side_pad=0, inner_y=(12, 12))
        header, _ = section_header(inner, c, "03 / RECENT FILES")
        secondary_button(header, c, "History", self._go_history, width=78, height=27).pack(side="right")
        self.recent_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.recent_frame.pack(fill="x", pady=(8, 0))

    def _build_managers(self, parent: object) -> None:
        c = self.c
        _card, inner = panel(parent, c, top_pad=14, side_pad=0, inner_y=(10, 12))
        header, _ = section_header(inner, c, "04 / CONNECTED MANAGERS")
        secondary_button(header, c, "Managers", self._go_managers, width=86, height=27).pack(side="right")
        self.managers_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.managers_frame.pack(fill="x", pady=(8, 0))

    def _build_hosts(self, parent: object) -> None:
        c = self.c
        _card, inner = panel(parent, c, top_pad=14, side_pad=0, inner_y=(10, 12))
        header, _ = section_header(inner, c, "05 / HOST COVERAGE")
        secondary_button(header, c, "Hosts", self._go_hosts, width=70, height=27).pack(side="right")
        self.hosts_note = ctk.CTkLabel(
            inner,
            text="Local token state only. Live hosts are checked when you resolve a link.",
            font=font(10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=300,
        )
        self.hosts_note.pack(fill="x", pady=(3, 6))
        self._wrap_labels.append(self.hosts_note)
        self.hosts_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.hosts_frame.pack(fill="x")

    # ---------------------------------------------------------------- actions
    def _go_resolve(self) -> None:
        self.app._show_tab("resolver")

    def _go_queue(self) -> None:
        self.app._show_tab("queue")

    def _go_history(self) -> None:
        self.app._show_tab("history")

    def _go_managers(self) -> None:
        self.app._show_tab("managers")

    def _go_hosts(self) -> None:
        self.app._show_tab("hosts")

    # ------------------------------------------------------------------- data
    def _view(self) -> object | None:
        panel_obj = getattr(self.app, "queue_panel", None)
        engine = getattr(panel_obj, "engine", None)
        if engine is None:
            return None
        try:
            return engine.snapshot()
        except Exception:
            log.exception("Overview could not read the queue snapshot")
            return None

    def on_show(self) -> None:
        self._visible = True
        self._refresh_directories()
        self._refresh(force=True)

    def on_hide(self) -> None:
        self._visible = False

    def poll(self) -> None:
        if not self._visible:
            return
        now = time.monotonic()
        if now - self._last_poll < 0.35:
            return
        self._refresh()

    def _refresh_directories(self) -> None:
        # Detection scans PATH, so skip it when it just ran. The row builders
        # compare their own data and rebuild only when something changed.
        engine = getattr(getattr(self.app, "queue_panel", None), "engine", None)
        paths_key = tuple(sorted(dict(getattr(engine, "manual_paths", {}) or {}).items()))
        now = time.monotonic()
        if (
            now - self._last_directory_at >= 1.0
            or paths_key != self._paths_key
            or not self._manager_rows
        ):
            try:
                self._manager_rows = manager_directory(self.app)
            except Exception:
                log.exception("Overview manager detection failed")
                self._manager_rows = []
            self._last_directory_at = now
            self._paths_key = paths_key
        self._render_managers()
        self._render_hosts()

    def _refresh(self, *, force: bool = False) -> None:
        view = self._view()
        if view is None:
            return
        now = time.monotonic()
        if force or now - self._last_poll >= 0.35:
            self._last_poll = now
            if now - self._last_sample_at >= 0.3 or not self._samples:
                self._samples.append((now, max(0.0, float(getattr(view, "overall_speed_mib_s", 0.0) or 0.0))))
                self._last_sample_at = now
                if len(self._samples) > 84:
                    del self._samples[: len(self._samples) - 84]
            self._update_telemetry(view)
            self._render_active(view)
            self._render_recent(view)
            self._draw_chart()

    def _update_telemetry(self, view: Any) -> None:
        c = self.c
        total = int(getattr(view, "total_count", len(getattr(view, "items", []))) or 0)
        active = int(getattr(view, "active_count", 0) or 0)
        resolving = int(getattr(view, "resolving_count", 0) or 0)
        waiting = int(getattr(view, "waiting_count", 0) or 0)
        paused = int(getattr(view, "paused_count", 0) or 0)
        completed = int(getattr(view, "completed_count", 0) or 0)
        failed = int(getattr(view, "failed_count", 0) or 0)
        progress = float(getattr(view, "overall_progress", 0.0) or 0.0)
        speed = float(getattr(view, "overall_speed_mib_s", 0.0) or 0.0)
        eta = getattr(view, "overall_eta_seconds", None)

        bar_fraction, progress_text = overall_progress_display(
            progress, total=total, completed=completed
        )
        speed_text = format_speed(speed)
        if total and completed == total:
            bar_color = c["success"]
            state_text, state_tone = "COMPLETE", "success"
            title = "All queued downloads completed"
        elif total and failed and not (active or resolving or waiting or paused):
            bar_color = c["error"]
            state_text, state_tone = "ATTENTION", "error"
            title = f"Queue finished with {failed} failed"
        elif active or resolving:
            bar_color = c["accent"]
            state_text, state_tone = "ACTIVE", "accent"
            title = f"Downloading {active + resolving} item(s)"
        elif waiting:
            bar_color = c["cyan"]
            state_text, state_tone = "QUEUED", "info"
            title = f"{waiting} item(s) waiting to start"
        elif paused:
            bar_color = c["warning"]
            state_text, state_tone = "PAUSED", "warning"
            title = f"{paused} item(s) paused"
        else:
            bar_color = c["accent"]
            state_text, state_tone = "IDLE", "neutral"
            title = "Queue is idle"
        eta_text = f"ETA {format_eta(eta)}" if eta is not None and (active or resolving) else "ETA —"
        counts = (
            ("active", active + resolving),
            ("waiting", waiting),
            ("paused", paused),
            ("completed", completed),
            ("failed", failed),
        )
        # Re-render only when a displayed value changed; an idle queue then
        # costs no widget configure calls on each poll. The sample count is
        # guarded on its own because it grows on every tick while the page is
        # visible, also when every telemetry value stays the same.
        state = (speed_text, progress_text, title, state_text, state_tone, eta_text, counts)
        if self._telemetry_guard.changed(state):
            self.speed_value.configure(text=speed_text)
            self.progress_pct.configure(text=progress_text)
            self.queue_title.configure(text=title)
            style_tag(self.state_badge, c, state_text, state_tone)
            self.eta_label.configure(text=eta_text)
            for key, value in counts:
                label = self._kpi_labels.get(key)
                if label is not None:
                    label.configure(text=str(value))
        note_text = f"{len(self._samples)} LIVE SAMPLES"
        if self._sample_note_guard.changed(note_text):
            self.sample_note.configure(text=note_text)
        bar_state = (bar_fraction, bar_color)
        if self._overall_bar_guard.changed(bar_state):
            self.overall_bar.set(bar_fraction)
            self.overall_bar.configure(progress_color=bar_color)

    # ------------------------------------------------------------- active queue
    def _clear(self, frame: ctk.CTkFrame) -> None:
        for child in list(frame.winfo_children()):
            child.destroy()
        self._active_widgets = {}
        self._active_order = []

    def _render_active(self, view: Any) -> None:
        c = self.c
        items = [
            item
            for item in list(getattr(view, "items", []) or [])
            if str(getattr(item, "status", "")) not in {"Completed", "Cancelled"}
        ][:5]
        signature = tuple(
            (item.id, item.status, item.priority, item.manager_id) for item in items
        )
        if not self._active_guard.changed(signature):
            self._update_active_rows(items)
            return
        self._clear(self.active_frame)
        if not items:
            self._render_active_empty()
            return
        wrap = max(180, int(self._width * 0.3))
        for index, item in enumerate(items):
            tone, rail_key = _STATUS_TONES.get(item.status, ("neutral", "text_dim"))
            row = ctk.CTkFrame(self.active_frame, fg_color="transparent", corner_radius=0)
            row.pack(fill="x")
            row.grid_columnconfigure(1, weight=1)
            rail = ctk.CTkFrame(row, width=2, height=44, fg_color=c[rail_key], corner_radius=0)
            rail.grid(row=0, column=0, sticky="ns", pady=(8, 9))
            rail.grid_propagate(False)
            body = ctk.CTkFrame(row, fg_color="transparent")
            body.grid(row=0, column=1, sticky="ew", padx=(11, 4), pady=(9, 9))

            top = ctk.CTkFrame(body, fg_color="transparent")
            top.pack(fill="x")
            name = ctk.CTkLabel(
                top,
                text=item.name or item.filename,
                font=font(12, weight="bold"),
                text_color=c["text"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            )
            name.pack(side="left", fill="x", expand=True)
            status_tag = tag(top, c, item.status, tone, height=19)
            status_tag.pack(side="right", padx=(6, 0))
            manager_name = manager_display_name(item.manager_id) if item.manager_id else "No manager"
            sub = ctk.CTkLabel(
                body,
                text=f"{item.provider or 'Unknown host'} · {manager_name} · {format_size(item.size_bytes)}",
                font=mono_font(10),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            )
            sub.pack(fill="x", pady=(2, 7))

            progress_row = ctk.CTkFrame(body, fg_color="transparent")
            progress_row.pack(fill="x")
            progress_row.grid_columnconfigure(0, weight=1)
            bar = ctk.CTkProgressBar(
                progress_row,
                height=4,
                corner_radius=0,
                fg_color=c["track"],
                progress_color=c[rail_key],
            )
            bar.grid(row=0, column=0, sticky="ew")
            pct = ctk.CTkLabel(
                progress_row,
                text="—",
                font=display_font(12, weight="bold"),
                text_color=c["text"],
                width=64,
                anchor="e",
            )
            pct.grid(row=0, column=1, sticky="e", padx=(8, 0))
            speed = ctk.CTkLabel(
                progress_row,
                text="",
                font=mono_font(10, weight="bold"),
                text_color=c["text"],
                width=168,
                anchor="e",
            )
            speed.grid(row=0, column=2, sticky="e", padx=(4, 0))
            if index < len(items) - 1:
                line = ctk.CTkFrame(row, height=1, fg_color=c["rule_soft"], corner_radius=0)
                line.grid(row=1, column=0, columnspan=2, sticky="ew")
            self._active_widgets[item.id] = {
                "row": row,
                "name": name,
                "sub": sub,
                "tag": status_tag,
                "bar": bar,
                "pct": pct,
                "speed": speed,
                "cache": {},
            }
            self._active_order.append(item.id)
        self._update_active_rows(items)

    def _render_active_empty(self) -> None:
        c = self.c
        empty = ctk.CTkFrame(self.active_frame, fg_color="transparent")
        empty.pack(fill="x", pady=(2, 2))
        art = tk.Canvas(empty, width=42, height=42, bg=surface_color(c), highlightthickness=0, bd=0)
        art.pack(pady=(0, 5))
        empty_art(art, c, 1, 1, 40)
        ctk.CTkLabel(
            empty,
            text="Queue is clear",
            font=display_font(14, weight="bold"),
            text_color=c["text"],
        ).pack()
        note = ctk.CTkLabel(
            empty,
            text="Resolve a link or add links in the queue. Active transfers appear here with live speed and progress.",
            font=font(10),
            text_color=c["text_muted"],
            justify="center",
            wraplength=max(220, int(self._width * 0.28)),
        )
        note.pack(pady=(3, 9), padx=8)
        self._wrap_labels.append(note)
        buttons = ctk.CTkFrame(empty, fg_color="transparent")
        buttons.pack()
        primary_button(buttons, c, "Resolve a link", self._go_resolve, width=118, height=31).pack(side="left")
        secondary_button(buttons, c, "Open queue", self._go_queue, width=96, height=31).pack(side="left", padx=(8, 0))

    @staticmethod
    def _failed_reason(item: Any) -> str:
        detail = str(getattr(item, "status_detail", "") or "").strip()
        if detail.lower().startswith("failed - "):
            detail = detail[9:].strip()
        if not detail:
            return "—"
        if len(detail) > 28:
            detail = detail[:27].rstrip() + "…"
        return detail[:1].upper() + detail[1:]

    def _update_active_rows(self, items: list[Any]) -> None:
        c = self.c
        for item in items:
            widgets = self._active_widgets.get(item.id)
            if not widgets:
                continue
            status = str(getattr(item, "status", "") or "")
            percent = getattr(item, "progress_percent", None)
            if status == "Failed":
                # A failed item is not finished: never show a full bar or a percentage.
                bar_value = 0.0
            elif status == "Completed":
                bar_value = 1.0
            else:
                bar_value = (percent or 0.0) / 100.0
            cache = widgets.get("cache")
            if not isinstance(cache, dict):
                cache = {}
                widgets["cache"] = cache
            bar_value = max(0.0, min(1.0, bar_value))
            if cache.get("bar") != bar_value:
                cache["bar"] = bar_value
                try:
                    widgets["bar"].set(bar_value)
                except Exception:
                    pass
            if status == "Failed":
                pct_state = ("FAILED", c["error"])
                speed_state = (self._failed_reason(item), c["error"])
            else:
                # Round down so an item that is not completed never shows 100%.
                pct_state = ("—" if percent is None else f"{int(max(0.0, percent))}%", c["text"])
                if status in {"Downloading", "Paused", "Waiting", "Resolving"} and getattr(item, "tracking", False):
                    text = f"{format_speed(item.speed_mib_s)} · {format_eta(item.eta_seconds)}"
                else:
                    text = "—"
                speed_state = (text, c["text"])
            if cache.get("pct") != pct_state:
                cache["pct"] = pct_state
                widgets["pct"].configure(text=pct_state[0], text_color=pct_state[1])
            if cache.get("speed") != speed_state:
                cache["speed"] = speed_state
                widgets["speed"].configure(text=speed_state[0], text_color=speed_state[1])
            # Keep the status tag text current without rebuilding the row.
            if widgets["tag"].cget("text") != status.upper():
                tone, _rail = _STATUS_TONES.get(status, ("neutral", "text_dim"))
                style_tag(widgets["tag"], c, status, tone)

    # ------------------------------------------------------------- recent files
    def _render_recent(self, view: Any) -> None:
        c = self.c
        history = list(getattr(view, "history", []) or [])[:5]
        signature = tuple((entry.id, entry.status) for entry in history)
        if not self._recent_guard.changed(signature):
            return
        for child in list(self.recent_frame.winfo_children()):
            child.destroy()
        if not history:
            empty = ctk.CTkFrame(self.recent_frame, fg_color="transparent")
            empty.pack(fill="x", pady=(2, 2))
            ctk.CTkLabel(
                empty,
                text="No finished downloads yet",
                font=font(11, weight="bold"),
                text_color=c["text"],
                anchor="w",
            ).pack(fill="x")
            note = ctk.CTkLabel(
                empty,
                text="Completed, failed and cancelled downloads are saved locally and listed here.",
                font=font(10),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=max(220, int(self._width * 0.28)),
            )
            note.pack(fill="x", pady=(2, 0))
            self._wrap_labels.append(note)
            return
        wrap = max(160, int(self._width * 0.27))
        for index, entry in enumerate(history):
            if index:
                sep = ctk.CTkFrame(self.recent_frame, height=1, fg_color=c["rule_soft"], corner_radius=0)
                sep.pack(fill="x", pady=2)
            row = ctk.CTkFrame(self.recent_frame, fg_color="transparent")
            row.pack(fill="x", pady=6)
            row.grid_columnconfigure(1, weight=1)
            tone = {"Completed": "success", "Failed": "error", "Cancelled": "neutral"}.get(entry.status, "neutral")
            status_tag = tag(row, c, entry.status, tone, height=19)
            status_tag.grid(row=0, column=0, sticky="nw", padx=(0, 10), pady=(2, 0))
            text_box = ctk.CTkFrame(row, fg_color="transparent")
            text_box.grid(row=0, column=1, sticky="ew")
            ctk.CTkLabel(
                text_box,
                text=entry.filename or entry.name,
                font=font(12, weight="bold"),
                text_color=c["text"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            ).pack(fill="x")
            manager_name = manager_display_name(entry.manager_id) if entry.manager_id else "No manager"
            ctk.CTkLabel(
                text_box,
                text=(
                    f"{entry.provider or 'Unknown host'} · {manager_name} · "
                    f"{format_size(entry.size_bytes)} · {format_time(entry.finished_at)}"
                ),
                font=mono_font(9),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            ).pack(fill="x", pady=(2, 0))

    # ---------------------------------------------------------------- managers
    def _render_managers(self) -> None:
        c = self.c
        rows = list(self._manager_rows or [])
        signature = tuple(
            (
                str(row.get("id", "")),
                str(row.get("state", "")),
                str(row.get("path", "")),
                str(row.get("message", "")),
                str(row.get("source", "")),
                bool(row.get("ready", False)),
                bool(row.get("live_verified", True)),
                tuple(str(item) for item in row.get("capabilities", []) or []),
                str(row.get("note", "")),
            )
            for row in rows
        )
        if signature == self._manager_sig:
            return
        self._manager_sig = signature
        frame = self.managers_frame
        for child in list(frame.winfo_children()):
            child.destroy()
        if not rows:
            ctk.CTkLabel(
                frame,
                text="Manager detection has not returned any results yet.",
                font=font(10),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=260,
            ).pack(fill="x", pady=2)
            return
        wrap = max(150, int(self._width * 0.17))
        for index, row_data in enumerate(rows):
            mid = str(row_data["id"])
            row = ctk.CTkFrame(frame, fg_color="transparent")
            row.pack(fill="x", pady=(6, 5) if index == 0 else (3, 5))
            row.grid_columnconfigure(1, weight=1)
            rail = ctk.CTkFrame(
                row,
                width=2,
                height=28,
                fg_color=c.get(f"mgr_{mid}", c["accent"]),
                corner_radius=0,
            )
            rail.grid(row=0, column=0, rowspan=2, sticky="ns", padx=(0, 10))
            rail.grid_propagate(False)
            ctk.CTkLabel(
                row,
                text=str(row_data["name"]),
                font=font(12, weight="bold"),
                text_color=c["text"],
                anchor="w",
            ).grid(row=0, column=1, sticky="w")
            state_tag = tag(row, c, str(row_data["state"]), str(row_data["tone"]), height=19)
            state_tag.grid(row=0, column=2, sticky="e", padx=(6, 0))
            sub_parts: list[str] = []
            if not bool(row_data.get("live_verified", True)):
                sub_parts.append("Untested in this release")
            path_text = str(row_data.get("path", "") or "")
            if path_text:
                sub_parts.append(os.path.basename(path_text))
            elif row_data["state"] != "HANDOFF ONLY":
                sub_parts.append("Not detected")
            else:
                sub_parts.append("URL handoff")
            sub = ctk.CTkLabel(
                row,
                text=" · ".join(sub_parts),
                font=mono_font(9),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            )
            sub.grid(row=1, column=1, columnspan=2, sticky="w", pady=(2, 0))
            if index < len(rows) - 1:
                ctk.CTkFrame(frame, height=1, fg_color=c["rule_soft"], corner_radius=0).pack(fill="x")

    # ------------------------------------------------------------------- hosts
    def _render_hosts(self) -> None:
        c = self.c
        rows = provider_directory()
        signature = tuple(
            (
                str(row_data.get("id", "")),
                str(row_data.get("name", "")),
                str(row_data.get("status", "")),
                str(row_data.get("tone", "")),
            )
            for row_data in rows
        )
        if signature == self._host_sig:
            return
        self._host_sig = signature
        frame = self.hosts_frame
        for child in list(frame.winfo_children()):
            child.destroy()
        for index, row_data in enumerate(rows):
            row = ctk.CTkFrame(frame, fg_color="transparent")
            row.pack(fill="x", pady=(5, 5) if index == 0 else (3, 5))
            row.grid_columnconfigure(1, weight=1)
            ctk.CTkLabel(
                row,
                text=f"{index + 1:02d}",
                font=mono_font(8),
                text_color=c["text_dim"],
                width=18,
                anchor="w",
            ).grid(row=0, column=0, sticky="w", padx=(0, 4))
            ctk.CTkLabel(
                row,
                text=str(row_data["name"]),
                font=font(11),
                text_color=c["text"],
                anchor="w",
            ).grid(row=0, column=1, sticky="w")
            state_tag = tag(row, c, str(row_data["status"]), str(row_data["tone"]), height=19)
            state_tag.grid(row=0, column=2, sticky="e", padx=(6, 0))
            if index < len(rows) - 1:
                ctk.CTkFrame(frame, height=1, fg_color=c["rule_soft"], corner_radius=0).pack(fill="x")

    # ------------------------------------------------------------------- chart
    def _on_chart_resize(self, _event: object = None) -> None:
        self._request_chart_draw()

    def _request_chart_draw(self) -> None:
        """Draw the chart once on the next idle turn, however many requests arrive."""
        job = getattr(self, "_chart_job", None)
        if job is not None:
            return
        try:
            self._chart_job = self.after_idle(self._flush_chart_draw)
        except Exception:
            self._chart_job = None
            self._draw_chart()

    def _flush_chart_draw(self) -> None:
        self._chart_job = None
        self._draw_chart()

    def _draw_chart(self) -> None:
        canvas = self.chart_canvas
        try:
            if not canvas.winfo_exists():
                return
            width = int(canvas.winfo_width())
            height = int(canvas.winfo_height())
        except Exception:
            return
        if width < 60:
            width = 520
        if height < 60:
            height = 160
        c = self.c
        surface = surface_color(c)
        samples = list(self._samples)
        # Clear-and-redraw only when the size, palette or samples changed.
        # Resize notifications and repeated refresh calls then cost nothing.
        signature = (
            width, height, surface, c["accent"], c["text"], c["text_dim"],
            c["text_muted"], c["chart_grid"], c["chart_axis"], c["bg"], c["rule"],
            tuple(samples),
        )
        if not self._chart_guard.changed(signature):
            return
        try:
            canvas.delete("all")
        except Exception:
            return
        try:
            canvas.configure(bg=surface, highlightthickness=0)
        except Exception:
            pass
        left, right, top, bottom = 44, 14, 18, 22
        plot_w = max(10, width - left - right)
        plot_h = max(10, height - top - bottom)
        peak = max((speed for _stamp, speed in samples), default=0.0)
        target = max(0.5, peak * 1.25)
        steps = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0, 256.0, 512.0, 1024.0)
        step = next((value for value in steps if value * 3 >= target), steps[-1])
        y_max = step * 3

        for index in range(4):
            fraction = index / 3
            y = top + plot_h * (1 - fraction)
            canvas.create_line(left, y, left + plot_w, y, fill=c["chart_grid"], width=1)
            canvas.create_text(
                left - 7,
                y,
                text=f"{y_max * fraction:.1f}",
                fill=c["text_dim"],
                anchor="e",
                font=(FONT_MONO, 8),
            )
        canvas.create_text(
            left,
            top - 9,
            text="MiB/s",
            fill=c["text_dim"],
            anchor="w",
            font=(FONT_MONO, 8),
        )
        canvas.create_text(
            left + plot_w,
            top - 9,
            text=(f"PEAK {peak:.2f}" if samples else "PEAK —"),
            fill=c["text_dim"],
            anchor="e",
            font=(FONT_MONO, 8),
        )

        now = time.monotonic()
        t0 = samples[0][0] if samples else now
        t_span = max(1.0, (samples[-1][0] if samples else now) - t0)
        # Show real elapsed window labels rather than fixed fake seconds.
        for fraction in (0.0, 0.25, 0.5, 0.75, 1.0):
            x = left + plot_w * fraction
            elapsed = t_span * fraction
            remaining = max(0.0, t_span - elapsed)
            if fraction == 1.0:
                label = "now"
            elif t_span < 5.0:
                label = f"-{remaining:.1f}s"
            else:
                label = f"-{remaining:.0f}s"
            canvas.create_text(
                x,
                top + plot_h + 11,
                text=label,
                fill=c["text_dim"],
                anchor="n",
                font=(FONT_MONO, 8),
            )

        if len(samples) < 2 or not any(speed > 0.0 for _stamp, speed in samples):
            message = "AWAITING TRANSFER TELEMETRY" if not samples else "NO ACTIVE TRANSFER"
            canvas.create_text(
                left + plot_w / 2,
                top + plot_h / 2 - 6,
                text=message,
                fill=c["text_dim"],
                anchor="center",
                font=(FONT_MONO, 9, "bold"),
            )
            canvas.create_text(
                left + plot_w / 2,
                top + plot_h / 2 + 11,
                text="Live speed samples appear here while the queue runs.",
                fill=c["text_dim"],
                anchor="center",
                font=(FONT_UI, 9),
            )
            return

        coords: list[float] = []
        for stamp, speed in samples:
            x = left + plot_w * min(1.0, max(0.0, (stamp - t0) / t_span))
            y = top + plot_h * (1 - min(1.0, speed / y_max))
            coords.extend([x, y])
        canvas.create_line(*coords, fill=c["accent"], width=2, capstyle="round", joinstyle="round")
        last_x, last_y = coords[-2], coords[-1]
        canvas.create_oval(
            last_x - 4, last_y - 4, last_x + 4, last_y + 4,
            fill=c["bg"], outline=c["accent"], width=2,
        )
        canvas.create_oval(
            last_x - 1.5, last_y - 1.5, last_x + 1.5, last_y + 1.5,
            fill=c["accent"], outline=c["accent"],
        )
        # Dotted 0-line hint at the bottom keeps the scale readable when idle.
        canvas.create_line(left, top + plot_h, left + plot_w, top + plot_h, fill=c["chart_axis"], width=1)
        # Average of the visible window is real measured data, not an estimate.
        average = sum(speed for _stamp, speed in samples) / len(samples)
        canvas.create_text(
            left + 6,
            top + 10,
            text=f"AVG {average:.2f}",
            fill=c["text_muted"],
            anchor="w",
            font=(FONT_MONO, 8),
        )
        last_text = f"{samples[-1][1]:.2f} MiB/s"
        label_x = min(left + plot_w - 4, max(left + 60, last_x))
        label_y = max(top + 16, last_y - 14)
        text_id = canvas.create_text(
            label_x,
            label_y,
            text=last_text,
            fill=c["text"],
            anchor="e",
            font=(FONT_MONO, 8, "bold"),
        )
        bbox = canvas.bbox(text_id)
        if bbox:
            canvas.create_rectangle(
                bbox[0] - 4, bbox[1] - 2, bbox[2] + 4, bbox[3] + 2,
                outline=c["rule"], fill=c["bg"], width=1,
            )
            canvas.tag_raise(text_id)

    # ------------------------------------------------------------------ theme
    def apply_palette(self, c: Mapping[str, str], *, rebuild: bool = False) -> None:
        old = self.c
        new = dict(c)
        if rebuild:
            # Card and shell styles changed (for example Classic to a glass
            # look). Rebuild the static chrome from the new palette instead of
            # remapping the old one.
            self.c = new
            try:
                self.configure(
                    fg_color=self.c["bg"],
                    scrollbar_button_color=self.c["scroll"],
                    scrollbar_button_hover_color=self.c["scroll_hover"],
                )
            except Exception:
                pass
            for child in list(self.winfo_children()):
                try:
                    child.destroy()
                except Exception:
                    pass
            self._wrap_labels = []
            self._active_widgets = {}
            self._active_order = []
            self._active_guard.reset()
            self._recent_guard.reset()
            self._telemetry_guard.reset()
            self._overall_bar_guard.reset()
            self._build_ui()
            self._refresh_directories()
            self._refresh(force=True)
            self._draw_chart()
            return
        # Static chrome (telemetry, KPI ticks, headers, footer) is built once,
        # so recolour the whole subtree from the old palette before refreshing
        # the dynamic rows and chart.
        mapping = build_retint_map(old, new)
        if mapping:
            try:
                retint_tree(self, mapping)
            except Exception:
                log.debug("Overview retint skipped", exc_info=True)
        self.c = new
        try:
            self.configure(
                fg_color=self.c["bg"],
                scrollbar_button_color=self.c["scroll"],
                scrollbar_button_hover_color=self.c["scroll_hover"],
            )
        except Exception:
            pass
        self._active_guard.reset()
        self._recent_guard.reset()
        self._telemetry_guard.reset()
        self._overall_bar_guard.reset()
        self._refresh_directories()
        self._refresh(force=True)
        self._draw_chart()

    def on_resize(self, width: int) -> None:
        self._width = max(640, int(width))
        wrap = max(220, min(880, self._width - 90 - card_inset()))
        # Labels in the two-column area must wrap to their column, not to the
        # full page width, or they clip at the card edge.
        cols = getattr(self, "_cols_frame", None)
        cols_prefix = f"{cols}." if cols is not None else ""
        column_wrap = max(190, int((self._width - 150) * 0.34))
        for label in list(self._wrap_labels):
            try:
                if not label.winfo_exists():
                    continue
                target = wrap
                if cols_prefix and str(label).startswith(cols_prefix):
                    target = column_wrap
                label.configure(wraplength=target)
            except Exception:
                pass
        self._request_chart_draw()
