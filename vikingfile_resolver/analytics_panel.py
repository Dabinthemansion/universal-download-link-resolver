"""Analytics page: live measurements, saved benchmark totals and real history."""

from __future__ import annotations

import logging
import time
from typing import Any

import customtkinter as ctk

from .analytics import (
    AnalyticsReport,
    HistoryGroupStats,
    LiveAnalyticsSnapshot,
    ManagerBenchmarkStats,
    SessionComparison,
    build_analytics_report,
)
from .benchmark import (
    format_mib_s,
    format_size_bytes,
)
from .info_panels import BasePage, format_when
from .queue_models import format_eta, format_speed, overall_progress_display
from .theme import display_font, font, mono_font
from .ui_kit import secondary_button, section_header, tag

log = logging.getLogger(__name__)


def _rate_text(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.0f}%"


def _duration_text(value: float | None) -> str:
    if value is None:
        return "—"
    return format_eta(value)


def _percent_text(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.0f}%"


class AnalyticsPanel(BasePage):
    """Shows only values recorded by the benchmark runner and queue history."""

    _retint_on_theme = True

    def _build_ui(self) -> None:
        c = self.c

        _card, inner = self._panel(top_pad=0)
        header, sub = section_header(
            inner,
            c,
            "01 / LIVE ANALYTICS",
            "Current, average and peak speed, progress and estimated time left come from live "
            "samples. Benchmark tests and real queue downloads are shown separately.",
            wrap=self._width - 100,
        )
        self._track(sub)
        secondary_button(
            header, c, "Open benchmark", lambda: self.app._show_tab("benchmark"), width=124, height=27
        ).pack(side="right")
        live_cols = ctk.CTkFrame(inner, fg_color="transparent")
        live_cols.pack(fill="x", pady=(8, 2))
        live_cols.grid_columnconfigure(0, weight=1, uniform="analytics_live")
        live_cols.grid_columnconfigure(1, weight=1, uniform="analytics_live")
        bench_live = ctk.CTkFrame(live_cols, fg_color="transparent")
        bench_live.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        queue_live = ctk.CTkFrame(live_cols, fg_color="transparent")
        queue_live.grid(row=0, column=1, sticky="nsew", padx=(14, 0))
        self._bench_live = self._build_live_column(
            bench_live,
            "BENCHMARK LIVE RUN",
            "Controlled test download. Values appear while a run is active.",
            ("Current speed", "Average speed", "Peak speed", "Progress", "Elapsed", "ETA"),
        )
        self._queue_live = self._build_live_column(
            queue_live,
            "QUEUE LIVE TRANSFER",
            "Local download queue snapshot. Queue-wide average and peak are not recorded.",
            ("Active downloads", "Current speed", "Overall progress", "ETA"),
        )
        self._live_note = ctk.CTkLabel(
            inner,
            text="",
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=max(260, self._width - 120),
        )
        self._live_note.pack(fill="x", pady=(6, 0))
        self._track(self._live_note, 120)

        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "02 / BENCHMARK HISTORY BY MANAGER",
            "Controlled local test totals from saved benchmark sessions. Valid means a completed, "
            "verified trial. These speeds are benchmark results, not everyday download speed.",
            wrap=self._width - 100,
        )
        self._track(sub)
        self._bench_summary = ctk.CTkLabel(
            inner, text="", font=mono_font(9), text_color=c["text_muted"], anchor="w"
        )
        self._bench_summary.pack(fill="x", pady=(2, 4))
        self._bench_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self._bench_frame.pack(fill="x")

        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "03 / REAL DOWNLOAD HISTORY BY PROVIDER",
            "Completed, failed and cancelled queue items grouped by hosting provider. Averages use "
            "only completed items with recorded timing. Success rate excludes cancelled items.",
            wrap=self._width - 100,
        )
        self._track(sub)
        self._provider_summary = ctk.CTkLabel(
            inner, text="", font=mono_font(9), text_color=c["text_muted"], anchor="w"
        )
        self._provider_summary.pack(fill="x", pady=(2, 4))
        self._provider_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self._provider_frame.pack(fill="x")

        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "04 / REAL DOWNLOAD HISTORY BY MANAGER",
            "Real-world queue outcomes grouped by download manager. Compare these measured results "
            "with benchmark results only as separate sources.",
            wrap=self._width - 100,
        )
        self._track(sub)
        self._real_manager_summary = ctk.CTkLabel(
            inner, text="", font=mono_font(9), text_color=c["text_muted"], anchor="w"
        )
        self._real_manager_summary.pack(fill="x", pady=(2, 4))
        self._real_manager_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self._real_manager_frame.pack(fill="x")

        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "05 / BENCHMARK SESSION COMPARISON",
            "Saved benchmark sessions, newest first. Each row shows measured manager averages from "
            "that session so repeated runs can be compared without mixing them.",
            wrap=self._width - 100,
        )
        self._track(sub)
        self._session_summary = ctk.CTkLabel(
            inner, text="", font=mono_font(9), text_color=c["text_muted"], anchor="w"
        )
        self._session_summary.pack(fill="x", pady=(2, 4))
        self._session_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self._session_frame.pack(fill="x")

        self._footer(
            "Analytics are computed locally from saved benchmark sessions and queue history. "
            "No usage data leaves this computer."
        )
        self._started = False
        self._live_sig: object = None
        self._table_sig: object = None
        self._last_live_poll = 0.0
        self._last_table_poll = 0.0

    # ----------------------------------------------------------------- layout
    def _build_live_column(
        self,
        parent: ctk.CTkFrame,
        title: str,
        note: str,
        captions: tuple[str, ...],
    ) -> tuple[ctk.CTkLabel, dict[str, ctk.CTkLabel]]:
        c = self.c
        ctk.CTkLabel(
            parent, text=title, font=mono_font(8, weight="bold"), text_color=c["text_dim"], anchor="w"
        ).pack(fill="x")
        note_label = ctk.CTkLabel(
            parent,
            text=note,
            font=font(9),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=360,
        )
        note_label.pack(fill="x", pady=(1, 5))
        self._track(note_label, 120)
        grid = ctk.CTkFrame(parent, fg_color="transparent")
        grid.pack(fill="x")
        labels: dict[str, ctk.CTkLabel] = {}
        for index, caption in enumerate(captions):
            col = index % 3 if len(captions) > 4 else index % 2
            row = index // (3 if len(captions) > 4 else 2)
            cell = ctk.CTkFrame(grid, fg_color="transparent")
            cell.grid(
                row=row,
                column=col,
                sticky="w",
                padx=(0, 16),
                pady=(0, 6),
            )
            ctk.CTkLabel(
                cell,
                text=caption.upper(),
                font=mono_font(8),
                text_color=c["text_muted"],
                anchor="w",
            ).pack(anchor="w")
            value = ctk.CTkLabel(
                cell,
                text="—",
                font=display_font(13, weight="bold"),
                text_color=c["text"],
                anchor="w",
            )
            value.pack(anchor="w")
            labels[caption] = value
        state = ctk.CTkLabel(
            parent,
            text="No active samples.",
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=360,
        )
        state.pack(fill="x", pady=(2, 0))
        self._track(state, 120)
        return state, labels

    # ------------------------------------------------------------------ data
    def _collect(self) -> tuple[Any, list[Any], list[Any]]:
        entries: list[Any] = []
        sessions: list[Any] = []
        view: Any = None
        queue_panel = getattr(self.app, "queue_panel", None)
        engine = getattr(queue_panel, "engine", None)
        if engine is not None:
            try:
                view = engine.snapshot()
                entries = list(getattr(view, "history", []) or [])
            except Exception:
                log.exception("Analytics page could not read the queue snapshot")
        panel_obj = getattr(self.app, "benchmark_panel", None)
        getter = getattr(panel_obj, "history_sessions", None)
        if callable(getter):
            try:
                sessions = list(getter())
            except Exception:
                log.exception("Analytics page could not read benchmark history")
        return view, entries, sessions

    def _live_benchmark_snapshot(self) -> LiveAnalyticsSnapshot | None:
        panel_obj = getattr(self.app, "benchmark_panel", None)
        getter = getattr(panel_obj, "live_snapshot", None)
        if not callable(getter):
            return None
        try:
            snapshot = getter()
        except Exception:
            return None
        return snapshot if isinstance(snapshot, LiveAnalyticsSnapshot) else None

    @staticmethod
    def _table_signature(entries: list[Any], sessions: list[Any]) -> tuple[object, ...]:
        queue_part = tuple(
            (
                str(getattr(entry, "id", "")),
                str(getattr(entry, "status", "")),
                getattr(entry, "duration_seconds", None),
                getattr(entry, "average_speed_mib_s", None),
                getattr(entry, "peak_speed_mib_s", None),
            )
            for entry in entries
        )
        bench_part = tuple(
            (
                str(getattr(session, "session_id", "")),
                str(getattr(session, "started_at", "")),
                bool(getattr(session, "cancelled", False)),
            )
            for session in sessions
        )
        return (queue_part, bench_part)

    @staticmethod
    def _live_signature(
        snapshot: LiveAnalyticsSnapshot | None, view: Any
    ) -> tuple[object, ...]:
        if snapshot is None:
            bench_part: object = None
        else:
            bench_part = (
                round(snapshot.current_speed_mib_s, 2),
                round(snapshot.average_speed_mib_s, 2),
                round(snapshot.peak_speed_mib_s, 2),
                round(snapshot.percent, 1),
                round(snapshot.elapsed_seconds, 0),
                round(snapshot.eta_seconds, 0) if snapshot.eta_seconds is not None else None,
            )
        if view is None:
            queue_part: object = None
        else:
            queue_part = (
                int(getattr(view, "active_count", 0) or 0),
                round(float(getattr(view, "overall_speed_mib_s", 0.0) or 0.0), 2),
                overall_progress_display(
                    float(getattr(view, "overall_progress", 0.0) or 0.0),
                    total=int(getattr(view, "total_count", 0) or 0),
                    completed=int(getattr(view, "completed_count", 0) or 0),
                )[1],
                round(float(getattr(view, "overall_eta_seconds", 0.0) or 0.0), 0)
                if getattr(view, "overall_eta_seconds", None) is not None
                else None,
            )
        return (bench_part, queue_part)

    # --------------------------------------------------------------- refresh
    def _refresh_now(self) -> None:
        view, entries, sessions = self._collect()
        self._update_live(view)
        self._refresh_tables(entries, sessions)

    def warm_up(self) -> None:
        # Build the live cards and tables on the hidden page so the first
        # visit does not lay them out on click. _started stays False until
        # the page is opened, so on_show() still runs then.
        self._refresh_now()

    def on_show(self) -> None:
        self._started = True
        self._refresh_now()

    def _after_palette_rebuild(self) -> None:
        if self._started or getattr(self.app, "_active_tab", None) == "analytics":
            self._started = True
            try:
                self.on_show()
            except Exception:
                log.exception("Analytics page could not refresh after a theme change")

    def poll(self) -> None:
        if getattr(self.app, "_active_tab", None) != "analytics":
            return
        now = time.monotonic()
        if now - self._last_live_poll >= 0.4:
            self._last_live_poll = now
            try:
                panel = getattr(self.app, "queue_panel", None)
                engine = getattr(panel, "engine", None)
                view = engine.snapshot() if engine is not None else None
            except Exception:
                view = None
            self._update_live(view)
        if now - self._last_table_poll >= 1.5:
            self._last_table_poll = now
            try:
                view, entries, sessions = self._collect()
            except Exception:
                return
            self._update_live(view)
            self._refresh_tables(entries, sessions)

    def _update_live(self, view: Any) -> None:
        snapshot = self._live_benchmark_snapshot()
        queue_eta = getattr(view, "overall_eta_seconds", None) if view is not None else None
        queue_progress = getattr(view, "overall_progress", None) if view is not None else None
        queue_speed = getattr(view, "overall_speed_mib_s", None) if view is not None else None
        active_count = int(getattr(view, "active_count", 0) or 0) if view is not None else 0
        if view is not None:
            _queue_fraction, queue_progress_text = overall_progress_display(
                queue_progress or 0.0,
                total=int(getattr(view, "total_count", 0) or 0),
                completed=int(getattr(view, "completed_count", 0) or 0),
            )
        else:
            queue_progress_text = "—"
        signature = self._live_signature(snapshot, view)
        if signature == self._live_sig:
            return
        self._live_sig = signature
        bench_state, bench_labels = self._bench_live
        queue_state, queue_labels = self._queue_live
        if snapshot is not None:
            bench_state.configure(text="Active benchmark samples", text_color=self.c["success"])
            bench_labels["Current speed"].configure(text=format_speed(snapshot.current_speed_mib_s))
            bench_labels["Average speed"].configure(text=format_speed(snapshot.average_speed_mib_s))
            bench_labels["Peak speed"].configure(text=format_speed(snapshot.peak_speed_mib_s))
            bench_labels["Progress"].configure(text=_percent_text(snapshot.percent))
            bench_labels["Elapsed"].configure(text=_duration_text(snapshot.elapsed_seconds))
            bench_labels["ETA"].configure(text=_duration_text(snapshot.eta_seconds))
        else:
            bench_state.configure(
                text="No active benchmark samples. Start a benchmark in Speed Benchmark.",
                text_color=self.c["text_muted"],
            )
            for label in bench_labels.values():
                label.configure(text="—")
        if view is None:
            queue_state.configure(text="Queue snapshot is not available.", text_color=self.c["text_muted"])
            for label in queue_labels.values():
                label.configure(text="—")
        elif active_count <= 0:
            queue_state.configure(text="No active queue downloads.", text_color=self.c["text_muted"])
            queue_labels["Active downloads"].configure(text="0")
            queue_labels["Current speed"].configure(text=format_speed(0.0))
            queue_labels["Overall progress"].configure(text=queue_progress_text)
            queue_labels["ETA"].configure(text="—")
        else:
            queue_state.configure(text="Active local queue downloads", text_color=self.c["success"])
            queue_labels["Active downloads"].configure(text=str(active_count))
            queue_labels["Current speed"].configure(text=format_speed(float(queue_speed or 0.0)))
            queue_labels["Overall progress"].configure(text=queue_progress_text)
            queue_labels["ETA"].configure(text=_duration_text(queue_eta))
        self._live_note.configure(
            text=(
                "ETA is estimated from measured bytes remaining and measured average speed. "
                "A dash means that no measurement is available yet. Open Speed Benchmark to "
                "see the live progress-over-time graph from the same benchmark samples."
            )
        )

    def _clear(self, frame: ctk.CTkFrame) -> None:
        for child in list(frame.winfo_children()):
            child.destroy()

    def _empty(self, parent: ctk.CTkFrame, title: str, note: str) -> None:
        c = self.c
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.pack(fill="x", pady=(4, 6))
        ctk.CTkLabel(
            box, text=title, font=display_font(13, weight="bold"), text_color=c["text"], anchor="w"
        ).pack(fill="x")
        label = ctk.CTkLabel(
            box,
            text=note,
            font=font(10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=max(260, self._width - 140),
        )
        label.pack(fill="x", pady=(2, 0))
        self._track(label, 0)

    def _table(
        self,
        parent: ctk.CTkFrame,
        rows: list[list[str]],
        *,
        first_header: str,
        other_headers: tuple[str, ...],
        empty_title: str,
        empty_note: str,
    ) -> None:
        self._clear(parent)
        if not rows:
            self._empty(parent, empty_title, empty_note)
            return
        c = self.c
        grid = ctk.CTkFrame(parent, fg_color="transparent")
        grid.pack(fill="x")
        grid.grid_columnconfigure(0, weight=1, minsize=140)
        for col in range(1, len(other_headers) + 1):
            grid.grid_columnconfigure(col, weight=0, minsize=56)
        headers = (first_header, *other_headers)
        for col, title in enumerate(headers):
            ctk.CTkLabel(
                grid,
                text=title,
                font=mono_font(8, weight="bold"),
                text_color=c["text_dim"],
                anchor="w" if col == 0 else "e",
                justify="left",
            ).grid(row=0, column=col, sticky="ew", padx=(0, 8), pady=(0, 3))
        for row_index, cells in enumerate(rows, start=1):
            separator_row = row_index * 2 - 1
            ctk.CTkFrame(
                grid, height=1, fg_color=c["rule_soft"], corner_radius=0
            ).grid(row=separator_row, column=0, columnspan=len(headers), sticky="ew", pady=2)
            for col, value in enumerate(cells):
                font_spec = font(10, weight="bold") if col == 0 else mono_font(9)
                label = ctk.CTkLabel(
                    grid,
                    text=value,
                    font=font_spec,
                    text_color=c["text"] if col == 0 else c["text_muted"],
                    anchor="w" if col == 0 else "e",
                    justify="left",
                    wraplength=180 if col == 0 else 0,
                )
                label.grid(
                    row=separator_row + 1,
                    column=col,
                    sticky="ew",
                    padx=(0, 8),
                    pady=(0, 3),
                )

    def _refresh_tables(self, entries: list[Any], sessions: list[Any]) -> None:
        signature = self._table_signature(entries, sessions)
        if signature == self._table_sig:
            return
        self._table_sig = signature
        report: AnalyticsReport = build_analytics_report(sessions, entries)

        self._bench_summary.configure(
            text=(
                f"{report.benchmark_sessions} saved benchmark session(s) · "
                f"{len(report.benchmark_managers)} manager(s)"
            )
        )
        bench_rows = [self._benchmark_row(row) for row in report.benchmark_managers]
        self._table(
            self._bench_frame,
            bench_rows,
            first_header="Manager",
            other_headers=(
                "Valid/Fail/Cancel",
                "Success",
                "Avg speed",
                "Peak speed",
                "Avg time",
                "Resume",
                "Sessions",
            ),
            empty_title="No benchmark history yet",
            empty_note=(
                "Run a benchmark in Speed Benchmark. Saved sessions then appear here as "
                "controlled test measurements."
            ),
        )

        self._provider_summary.configure(
            text=(
                f"{report.queue_entries} queue history item(s) · "
                f"{len(report.real_providers)} provider(s)"
            )
        )
        provider_rows = [self._history_row(row) for row in report.real_providers]
        self._table(
            self._provider_frame,
            provider_rows,
            first_header="Provider",
            other_headers=(
                "Total",
                "Done/Fail/Cancel",
                "Success",
                "Avg time",
                "Avg speed",
                "Peak",
            ),
            empty_title="No real download history yet",
            empty_note=(
                "Finished queue items appear here automatically. Older history entries may "
                "show a dash for time and speed because those values were not recorded."
            ),
        )

        self._real_manager_summary.configure(
            text=f"{len(report.real_managers)} download manager(s) in queue history"
        )
        real_manager_rows = [self._history_row(row) for row in report.real_managers]
        self._table(
            self._real_manager_frame,
            real_manager_rows,
            first_header="Manager",
            other_headers=(
                "Total",
                "Done/Fail/Cancel",
                "Success",
                "Avg time",
                "Avg speed",
                "Peak",
            ),
            empty_title="No manager history yet",
            empty_note=(
                "Queue history is grouped by download manager after a download finishes, "
                "fails or is cancelled."
            ),
        )

        self._session_summary.configure(
            text=f"{len(report.session_comparisons)} saved session(s), newest first"
        )
        self._refresh_sessions(report.session_comparisons)

    @staticmethod
    def _benchmark_row(row: ManagerBenchmarkStats) -> list[str]:
        resume = "—"
        if row.resume_measured_runs or row.resume_failed_runs:
            resume = f"{row.resume_measured_runs}/{row.resume_failed_runs}"
            if row.average_resume_speed_mib_s is not None:
                resume += f" · {format_speed(row.average_resume_speed_mib_s)}"
        return [
            row.manager_name,
            f"{row.valid_runs} / {row.failed_runs} / {row.cancelled_runs}",
            _rate_text(row.benchmark_success_rate),
            format_speed(row.average_speed_mib_s) if row.average_speed_mib_s is not None else "—",
            format_speed(row.peak_speed_mib_s) if row.peak_speed_mib_s is not None else "—",
            _duration_text(row.average_time_seconds),
            resume,
            str(row.sessions),
        ]

    @staticmethod
    def _history_row(row: HistoryGroupStats) -> list[str]:
        speed = format_speed(row.average_speed_mib_s) if row.average_speed_mib_s is not None else "—"
        peak = format_speed(row.peak_speed_mib_s) if row.peak_speed_mib_s is not None else "—"
        duration = _duration_text(row.average_time_seconds)
        if row.measured_times:
            duration = f"{duration} ({row.measured_times})"
        if row.measured_speeds:
            speed = f"{speed} ({row.measured_speeds})"
        return [
            row.label,
            str(row.total),
            f"{row.completed} / {row.failed} / {row.cancelled}",
            _rate_text(row.success_rate),
            duration,
            speed,
            peak,
        ]

    def _refresh_sessions(self, comparisons: tuple[SessionComparison, ...]) -> None:
        self._clear(self._session_frame)
        if not comparisons:
            self._empty(
                self._session_frame,
                "No saved benchmark sessions yet",
                "Saved benchmark sessions appear here for comparison across repeated runs.",
            )
            return
        c = self.c
        wrap = max(260, self._width - 170)
        for index, session in enumerate(comparisons[:8]):
            if index:
                ctk.CTkFrame(
                    self._session_frame, height=1, fg_color=c["rule_soft"], corner_radius=0
                ).pack(fill="x", pady=1)
            row = ctk.CTkFrame(self._session_frame, fg_color="transparent")
            row.pack(fill="x", pady=6)
            row.grid_columnconfigure(1, weight=1)
            when = format_when(session.started_at)
            state_text = "CANCELLED" if session.cancelled else "SAVED"
            tag(
                row,
                c,
                state_text,
                "neutral",
                height=20,
            ).grid(row=0, column=0, rowspan=2, sticky="nw", padx=(0, 9), pady=(1, 0))
            title = (
                f"{when} · {format_size_bytes(session.test_size_bytes)} · "
                f"{session.repeats} repeat(s) · {session.connections} connection(s) · "
                f"#{session.session_id[-6:]}"
            )
            ctk.CTkLabel(
                row,
                text=title,
                font=font(11, weight="bold"),
                text_color=c["text"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            ).grid(row=0, column=1, sticky="ew")
            parts: list[str] = []
            for manager in session.managers:
                if manager.valid_runs > 0 and manager.average_speed_mib_s is not None:
                    parts.append(
                        f"{manager.manager_name}: {format_mib_s(manager.average_speed_mib_s)} avg"
                        + (
                            f" · {format_mib_s(manager.peak_speed_mib_s)} peak"
                            if manager.peak_speed_mib_s is not None
                            else ""
                        )
                        + f" · {manager.valid_runs} valid"
                    )
                else:
                    parts.append(
                        f"{manager.manager_name}: no valid runs"
                        + (f" ({manager.failed_runs} failed)" if manager.failed_runs else "")
                    )
            sub_label = ctk.CTkLabel(
                row,
                text=" · ".join(parts) if parts else "No manager results recorded.",
                font=mono_font(9),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            )
            sub_label.grid(row=1, column=1, sticky="ew", pady=(2, 0))
            self._track(sub_label, 170)
