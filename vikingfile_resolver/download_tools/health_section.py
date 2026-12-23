"""Host Health Monitor section of the Download Tools page."""

from __future__ import annotations

import logging
from tkinter import messagebox

import customtkinter as ctk

from ..queue_models import format_time
from ..theme import font, mono_font
from ..ui_kit import secondary_button, section_header, tag
from .base import MAX_HEALTH_ROWS, OUTCOME_GLYPHS, _shorten

log = logging.getLogger(__name__)


class HealthMixin:
    # 04 host health -----------------------------------------------------------
    def _build_health_card(self) -> None:
        c = self.c
        _card, inner = self._panel()
        header, sub = section_header(
            inner,
            c,
            "04 / HOST HEALTH MONITOR",
            "Passive monitoring only: each queue resolution already sends a request, and this "
            "page records that host, outcome and response time. It never probes providers in the "
            "background, stores no URLs, and keeps only a sanitized latest error.",
            wrap=self._wrap_width(100),
        )
        self._track(sub, 100)
        secondary_button(
            header, c, "Clear health history", self._on_clear_health, width=144, height=27
        ).pack(side="right")
        self.health_summary = self._status_label(inner, "health_summary")
        self.health_summary.pack(fill="x", pady=(4, 0))
        self._note(
            inner,
            "Reliability = ready outcomes ÷ all attempts. Availability = ready + browser-step "
            "outcomes ÷ all attempts. Recent outcomes: ● ready · ◐ browser step · ○ failed.",
            mono=False,
        ).pack(fill="x", pady=(2, 2))
        self.health_status = self._status_label(inner, "health")
        self.health_status.pack(fill="x", pady=(2, 0))
        self.health_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.health_frame.pack(fill="x", pady=(2, 0))

    def _refresh_health(self, *, force: bool = False) -> None:
        frame = getattr(self, "health_frame", None)
        if frame is None:
            return
        try:
            if not frame.winfo_exists():
                return
        except Exception:
            return
        try:
            report = self._engine().host_health_report()
        except Exception:
            log.exception("Host health report could not be read")
            return
        signature = report.signature
        if not force and signature == self._health_sig:
            return
        self._health_sig = signature
        self._clear_dynamic(frame)
        summary = getattr(self, "health_summary", None)
        if summary is not None:
            try:
                summary.configure(
                    text=(
                        f"{len(report.hosts)} host(s) · {report.total_attempts} recorded resolution "
                        "attempt(s) · no background probing."
                    ),
                    text_color=self.c["text_muted"],
                )
            except Exception:
                pass
        if not report.hosts:
            self._placeholder(
                frame,
                "No resolution history yet. Host health fills in as the queue resolves links.",
            )
            return
        for row in report.hosts[:MAX_HEALTH_ROWS]:
            item = ctk.CTkFrame(frame, fg_color="transparent")
            item.pack(fill="x", pady=(6, 0))
            top = ctk.CTkFrame(item, fg_color="transparent")
            top.pack(fill="x")
            host_text = row.host or "Unknown host"
            if row.provider:
                host_text += f" · {row.provider}"
            ctk.CTkLabel(
                top,
                text=_shorten(host_text, 68),
                font=font(11),
                text_color=self.c["text"],
                anchor="w",
            ).pack(side="left")
            outcome_tone = {"ready": "success", "action": "warning", "failed": "error"}.get(
                row.last_outcome, "neutral"
            )
            tag(top, self.c, f"last: {row.last_outcome or '—'}", outcome_tone, height=18).pack(
                side="right"
            )
            reliability = (
                f"{row.reliability_percent:.0f}%" if row.reliability_percent is not None else "—"
            )
            availability = (
                f"{row.availability_percent:.0f}%" if row.availability_percent is not None else "—"
            )
            metrics = (
                f"Attempts {row.attempts} · Ready {row.ready_count} · Browser step {row.action_count} "
                f"· Failed {row.failed_count} · Reliability {reliability} · Availability {availability}"
            )
            metric_label = ctk.CTkLabel(
                item,
                text=metrics,
                font=mono_font(9),
                text_color=self.c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=self._wrap_width(),
            )
            metric_label.pack(fill="x", pady=(2, 0))
            self._track(metric_label, 120)
            avg = f"{row.average_response_ms:.0f} ms" if row.average_response_ms is not None else "—"
            last = f"{row.last_response_ms:.0f} ms" if row.last_response_ms is not None else "—"
            timing = (
                f"Avg response {avg} · Last response {last} · Last checked "
                f"{format_time(row.last_checked_at)}"
            )
            timing_label = ctk.CTkLabel(
                item,
                text=timing,
                font=mono_font(9),
                text_color=self.c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=self._wrap_width(),
            )
            timing_label.pack(fill="x", pady=(1, 0))
            self._track(timing_label, 120)
            glyphs = "".join(OUTCOME_GLYPHS.get(outcome, "?") for outcome in row.recent[-20:])
            recent_label = ctk.CTkLabel(
                item,
                text=f"Recent: {glyphs or '—'}",
                font=mono_font(9),
                text_color=self.c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=self._wrap_width(),
            )
            recent_label.pack(fill="x", pady=(1, 0))
            self._track(recent_label, 120)
            if row.last_error:
                error_label = ctk.CTkLabel(
                    item,
                    text=f"Last error: {row.last_error}",
                    font=font(10),
                    text_color=self.c["error_fg"],
                    anchor="w",
                    justify="left",
                    wraplength=self._wrap_width(),
                )
                error_label.pack(fill="x", pady=(1, 0))
                self._track(error_label, 120)
        if len(report.hosts) > MAX_HEALTH_ROWS:
            self._placeholder(
                frame,
                f"Showing the {MAX_HEALTH_ROWS} hosts with the most attempts out of {len(report.hosts)}.",
            )

    def _on_clear_health(self) -> None:
        try:
            confirmed = bool(
                messagebox.askyesno(
                    "Clear host health history",
                    "Clear all recorded host health totals? Downloads and collections are not affected.",
                    parent=self.winfo_toplevel(),
                )
            )
        except Exception:
            confirmed = False
        if not confirmed:
            return
        try:
            self._engine().clear_host_health()
        except Exception:
            log.exception("Host health history could not be cleared")
            self._set_status("health", "Host health history could not be cleared.", "error")
            return
        self._health_sig = None
        self._refresh_health(force=True)
        self._set_status("health", "Host health history cleared.", "ok")
