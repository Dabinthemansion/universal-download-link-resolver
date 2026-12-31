"""Batch Link Inspector page: validate, group and add many links safely."""

from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
from typing import Callable, Sequence

import customtkinter as ctk

from .batch_inspector import (
    STATUS_ACTION,
    STATUS_DUPLICATE,
    STATUS_NOT_CHECKED,
    STATUS_READY,
    STATUS_UNAVAILABLE,
    STATUS_UNSUPPORTED,
    STATUS_VALID,
    BatchInspection,
    BatchInspectionError,
    BatchLink,
    BatchProgress,
    inspect_batch,
)
from .info_panels import BasePage
from .theme import font, mono_font
from .ui_kit import collect_tk_garbage, primary_button, secondary_button, section_header, tag

log = logging.getLogger(__name__)

STATUS_TONES = {
    STATUS_READY: "success",
    STATUS_VALID: "info",
    STATUS_ACTION: "warning",
    STATUS_UNAVAILABLE: "error",
    STATUS_DUPLICATE: "neutral",
    STATUS_UNSUPPORTED: "error",
    STATUS_NOT_CHECKED: "neutral",
}


class BatchInspectorPanel(BasePage):
    """Paste many links, inspect them in the background and add chosen links."""

    _retint_on_theme = True

    def __init__(
        self,
        master: object,
        *,
        app: object,
        on_add_links: Callable[[list[str]], tuple[list[str], str]],
    ) -> None:
        self._on_add_links = on_add_links
        self._report: BatchInspection | None = None
        self._selected: set[int] = set()
        self._added: set[int] = set()
        self._select_vars: dict[int, tk.BooleanVar] = {}
        self._running = False
        self._cancel_event: threading.Event | None = None
        self._worker: threading.Thread | None = None
        self._render_job: str | None = None
        self._render_generation = 0
        self._render_pending: list[tuple[ctk.CTkFrame, BatchLink]] = []
        self._messages: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self._input_text = ""
        self._online_pref = True
        self._status_text = "Paste links, then select Inspect links."
        self._status_tone = "muted"
        self._progress_fraction = 0.0
        self._summary_text = "No links inspected yet."
        self._selection_text = "Selected 0 of 0 addable link(s)."
        self._queue_status_text = ""
        self._queue_status_tone = "muted"
        self._controls_sig: tuple[object, ...] | None = None
        super().__init__(master, app=app)

    # ------------------------------------------------------------------ layout
    def _checkbox_style(self, widget: ctk.CTkCheckBox) -> None:
        c = self.c
        widget.configure(
            checkbox_width=18,
            checkbox_height=18,
            corner_radius=3,
            border_width=2,
            border_color=c["placeholder"],
            fg_color=c["accent"],
            hover_color=c["accent_hover"],
            checkmark_color=c["on_accent"],
            text_color=c["text"],
            font=font(11),
        )

    def _build_ui(self) -> None:
        # Fresh widgets must receive their state from the next control update.
        self._controls_sig = None
        c = self.c
        _card, inner = self._panel(top_pad=0)
        _header, sub = section_header(
            inner,
            c,
            "01 / BATCH LINK INPUT",
            "Paste one link per line. Inspection validates links, detects providers, finds duplicates, "
            "groups results and reads available metadata. Online checks run one at a time and pause "
            "between requests to the same host. Use links you are authorized to download.",
            wrap=self._width - 100,
        )
        self._track(sub)
        self.links_box = ctk.CTkTextbox(
            inner,
            height=118,
            corner_radius=4,
            border_width=1,
            border_color=c["input_border"],
            fg_color=c["input_bg"],
            text_color=c["text"],
            scrollbar_button_color=c["rule"],
            scrollbar_button_hover_color=c["border_strong"],
            font=mono_font(10),
            wrap="none",
        )
        self.links_box.pack(fill="x", pady=(4, 0))
        if self._input_text:
            self.links_box.insert("1.0", self._input_text)
        self.links_box.bind("<KeyRelease>", self._on_text_changed)

        controls = ctk.CTkFrame(inner, fg_color="transparent")
        controls.pack(fill="x", pady=(9, 0))
        self.inspect_button = primary_button(
            controls, c, "Inspect links", self._on_inspect, width=128, height=34
        )
        self.inspect_button.pack(side="left")
        self.stop_button = secondary_button(
            controls, c, "Stop", self._on_stop, width=76, height=34
        )
        self.stop_button.pack(side="left", padx=(8, 0))
        self.clear_button = secondary_button(
            controls, c, "Clear", self._on_clear, width=76, height=34
        )
        self.clear_button.pack(side="left", padx=(8, 0))
        self.online_var = tk.BooleanVar(value=self._online_pref)
        self.online_check = ctk.CTkCheckBox(
            controls,
            text="Check metadata online",
            variable=self.online_var,
            command=self._on_online_toggle,
        )
        self._checkbox_style(self.online_check)
        self.online_check.pack(side="left", padx=(16, 0))

        help_label = ctk.CTkLabel(
            inner,
            text=(
                "Online checks use the anonymous resolver (no browser cookies). Duplicate links are "
                "checked once. The batch limit is 200 links. If a host returns a rate-limit reply, "
                "the inspector adds a short pause before the next request to that host."
            ),
            font=font(10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=max(280, self._width - 100),
        )
        help_label.pack(fill="x", pady=(8, 0))
        self._track(help_label)

        progress_box = ctk.CTkFrame(inner, fg_color="transparent")
        progress_box.pack(fill="x", pady=(10, 0))
        self.progress_bar = ctk.CTkProgressBar(
            progress_box,
            height=5,
            corner_radius=0,
            fg_color=c["track"],
            progress_color=c["accent"],
        )
        self.progress_bar.pack(fill="x")
        self.progress_bar.set(max(0.0, min(1.0, self._progress_fraction)))
        self.progress_label = ctk.CTkLabel(
            progress_box,
            text=self._status_text,
            font=mono_font(9),
            text_color=self._tone_color(self._status_tone),
            anchor="w",
            justify="left",
            wraplength=max(280, self._width - 100),
        )
        self.progress_label.pack(fill="x", pady=(5, 0))
        self._track(self.progress_label)

        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "02 / INSPECTION SUMMARY",
            "Counts cover every pasted line. Only addable links can be ticked. A link is addable when "
            "it is locally valid and online checks are off, or when the online check confirms a direct file.",
            wrap=self._width - 100,
        )
        self._track(sub)
        self.summary_label = ctk.CTkLabel(
            inner,
            text=self._summary_text,
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=max(280, self._width - 100),
        )
        self.summary_label.pack(fill="x", pady=(2, 8))
        self._track(self.summary_label)

        actions = ctk.CTkFrame(inner, fg_color="transparent")
        actions.pack(fill="x")
        self.select_button = secondary_button(
            actions, c, "Select addable", self._on_select_addable, width=118, height=30
        )
        self.select_button.pack(side="left")
        self.clear_select_button = secondary_button(
            actions, c, "Clear selection", self._on_clear_selection, width=112, height=30
        )
        self.clear_select_button.pack(side="left", padx=(8, 0))
        self.add_button = primary_button(
            actions, c, "Add selected to queue", self._on_add_selected, width=164, height=30
        )
        self.add_button.pack(side="left", padx=(8, 0))
        self.selection_label = ctk.CTkLabel(
            actions,
            text=self._selection_text,
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=max(180, self._width - 520),
        )
        self.selection_label.pack(side="left", padx=(12, 0), fill="x", expand=True)
        self._track(self.selection_label, 360)
        self.queue_status_label = ctk.CTkLabel(
            inner,
            text=self._queue_status_text,
            font=font(10),
            text_color=self._tone_color(self._queue_status_tone),
            anchor="w",
            justify="left",
            wraplength=max(280, self._width - 100),
        )
        self.queue_status_label.pack(fill="x", pady=(6, 0))
        if not self._queue_status_text:
            self.queue_status_label.pack_forget()
        self._track(self.queue_status_label)

        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "03 / LINKS BY PROVIDER",
            "Each provider has its own section. Tick a link, then use Add selected to queue. "
            "The queue uses its current Manager, Priority and destination settings.",
            wrap=self._width - 100,
        )
        self._track(sub)
        self.groups_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.groups_frame.pack(fill="x")

        self._footer(
            "Batch inspection is local and memory-only. It does not save pasted links or metadata. "
            "Links are sent only to their own hosts for the online check."
        )
        self._render_report()
        self._update_controls()

    # ----------------------------------------------------------------- helpers
    def _tone_color(self, tone: str) -> str:
        c = self.c
        return {
            "muted": c["text_muted"],
            "accent": c["accent_text"],
            "ok": c["success"],
            "error": c["error"],
            "info": c["info"],
        }.get(tone, c["text_muted"])

    def _on_text_changed(self, _event: object = None) -> None:
        try:
            self._input_text = self.links_box.get("1.0", "end-1c")
        except Exception:
            pass

    def _on_online_toggle(self) -> None:
        try:
            self._online_pref = bool(self.online_var.get())
        except Exception:
            pass

    def _set_status(self, text: str, tone: str = "muted") -> None:
        self._status_text = text
        self._status_tone = tone
        label = getattr(self, "progress_label", None)
        if label is not None:
            try:
                label.configure(text=text, text_color=self._tone_color(tone))
            except Exception:
                pass

    def _set_queue_status(self, text: str, tone: str = "muted") -> None:
        self._queue_status_text = text
        self._queue_status_tone = tone
        label = getattr(self, "queue_status_label", None)
        if label is None:
            return
        try:
            label.configure(text=text, text_color=self._tone_color(tone))
            if text:
                if not label.winfo_manager():
                    label.pack(fill="x", pady=(6, 0))
            elif label.winfo_manager():
                label.pack_forget()
        except Exception:
            pass

    def _set_progress(self, fraction: float, text: str, tone: str = "muted") -> None:
        self._progress_fraction = max(0.0, min(1.0, float(fraction)))
        bar = getattr(self, "progress_bar", None)
        if bar is not None:
            try:
                bar.set(self._progress_fraction)
            except Exception:
                pass
        self._set_status(text, tone)

    def _addable_lines(self) -> set[int]:
        if self._report is None:
            return set()
        return {
            link.line
            for link in self._report.links
            if link.addable and link.line not in self._added
        }

    def _refresh_text_fields(self) -> None:
        self._selection_text = (
            f"Selected {len(self._selected)} of {len(self._addable_lines())} addable link(s)."
        )
        for widget_name, text in (
            ("summary_label", self._summary_text),
            ("selection_label", self._selection_text),
        ):
            widget = getattr(self, widget_name, None)
            if widget is None:
                continue
            try:
                widget.configure(text=text)
            except Exception:
                pass

    def _update_controls(self) -> None:
        running = self._running
        stop_allowed = bool(
            running and (self._cancel_event is None or not self._cancel_event.is_set())
        )
        has_report = self._report is not None
        selected_count = len(self._selected)
        addable_count = len(self._addable_lines())
        signature = (
            running,
            stop_allowed,
            has_report,
            selected_count,
            addable_count,
            self._summary_text,
            self._selection_text,
        )
        if signature == self._controls_sig:
            return
        self._controls_sig = signature
        for name, state in (
            ("inspect_button", "disabled" if running else "normal"),
            ("stop_button", "normal" if stop_allowed else "disabled"),
            ("clear_button", "disabled" if running else "normal"),
            ("online_check", "disabled" if running else "normal"),
            ("select_button", "normal" if has_report and not running and addable_count > selected_count else "disabled"),
            ("clear_select_button", "normal" if has_report and not running and selected_count > 0 else "disabled"),
            ("add_button", "normal" if has_report and not running and selected_count > 0 else "disabled"),
        ):
            widget = getattr(self, name, None)
            if widget is None:
                continue
            try:
                widget.configure(state=state)
            except Exception:
                pass
        try:
            self.links_box.configure(state="disabled" if running else "normal")
        except Exception:
            pass
        self._refresh_text_fields()

    # -------------------------------------------------------------- inspection
    def _on_inspect(self) -> None:
        if self._running:
            return
        try:
            text = self.links_box.get("1.0", "end-1c")
        except Exception:
            text = self._input_text
        self._input_text = text
        if not text.strip():
            self._report = None
            self._selected = set()
            self._added = set()
            self._select_vars = {}
            self._summary_text = "No links inspected yet."
            self._selection_text = "Selected 0 of 0 addable link(s)."
            self._queue_status_text = ""
            self._queue_status_tone = "muted"
            self._render_report()
            self._update_controls()
            self._set_queue_status("", "muted")
            self._set_progress(0.0, "Paste at least one link first.", "error")
            return
        self._report = None
        self._selected = set()
        self._added = set()
        self._select_vars = {}
        self._summary_text = "Inspection in progress..."
        self._selection_text = "Selected 0 of 0 addable link(s)."
        self._queue_status_text = ""
        self._queue_status_tone = "muted"
        self._set_progress(0.0, "Starting inspection...", "accent")
        self._running = True
        self._messages = queue.Queue()
        self._cancel_event = threading.Event()
        online = bool(self.online_var.get())
        self._online_pref = online
        messages = self._messages
        cancel_event = self._cancel_event
        self._render_report()
        self._update_controls()
        self._set_queue_status("", "muted")
        self._worker = threading.Thread(
            target=self._worker_run,
            args=(text, online, cancel_event, messages),
            name="batch-inspector",
            daemon=True,
        )
        self._worker.start()

    def _worker_run(
        self,
        text: str,
        online: bool,
        cancel_event: threading.Event,
        messages: "queue.Queue[tuple[str, object]]",
    ) -> None:
        try:
            report = inspect_batch(
                text,
                online=online,
                cancel_event=cancel_event,
                progress=lambda event: messages.put(("progress", event)),
            )
            messages.put(("done", report))
        except BatchInspectionError as exc:
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            messages.put(("error", message))
        except Exception:
            log.exception("Batch inspection worker failed")
            messages.put(("error", "Could not inspect this batch. Try again."))

    def _on_stop(self) -> None:
        if not self._running or self._cancel_event is None:
            return
        self._cancel_event.set()
        self._set_status("Stopping inspection after the current step...", "muted")
        self._update_controls()

    def _on_clear(self) -> None:
        if self._running:
            return
        self._input_text = ""
        try:
            self.links_box.delete("1.0", "end")
        except Exception:
            pass
        self._report = None
        self._selected = set()
        self._added = set()
        self._select_vars = {}
        self._summary_text = "No links inspected yet."
        self._selection_text = "Selected 0 of 0 addable link(s)."
        self._queue_status_text = ""
        self._queue_status_tone = "muted"
        self._set_progress(0.0, "Paste links, then select Inspect links.", "muted")
        self._render_report()
        self._update_controls()
        self._set_queue_status("", "muted")

    def is_busy(self) -> bool:
        """True while an inspection is in progress."""
        return self._running

    def poll(self) -> None:
        """Read worker messages on the Tk main loop."""
        if not hasattr(self, "progress_bar"):
            return
        try:
            if not self.progress_bar.winfo_exists():
                return
        except Exception:
            return
        while True:
            try:
                kind, payload = self._messages.get_nowait()
            except queue.Empty:
                break
            if kind == "progress" and isinstance(payload, BatchProgress):
                if payload.phase == "done":
                    continue
                tone = "accent" if payload.phase in {"checking", "waiting"} else "muted"
                self._set_progress(payload.fraction, payload.message, tone)
            elif kind == "done" and isinstance(payload, BatchInspection):
                self._finish_report(payload)
            elif kind == "error":
                self._running = False
                self._worker = None
                self._set_progress(0.0, str(payload), "error")
                self._summary_text = "No links inspected yet."
                self._render_report()
                self._update_controls()

    @staticmethod
    def _status_summary(report: BatchInspection) -> str:
        parts = [f"{report.total} link(s)", f"{len(report.groups)} group(s)"]
        if report.ready_count:
            parts.append(f"{report.ready_count} ready")
        if report.valid_count:
            parts.append(f"{report.valid_count} valid")
        if report.action_count:
            parts.append(f"{report.action_count} action needed")
        if report.unavailable_count:
            parts.append(f"{report.unavailable_count} unavailable")
        if report.duplicate_count:
            parts.append(f"{report.duplicate_count} duplicate")
        if report.unsupported_count:
            parts.append(f"{report.unsupported_count} unsupported")
        if report.not_checked_count:
            parts.append(f"{report.not_checked_count} not checked")
        if report.skipped_count:
            parts.append(f"{report.skipped_count} over limit skipped")
        if report.cancelled:
            parts.append("stopped")
        return " · ".join(parts)

    def _finish_report(self, report: BatchInspection) -> None:
        self._report = report
        self._running = False
        self._worker = None
        self._selected = {link.line for link in report.links if link.addable}
        self._added = set()
        self._summary_text = self._status_summary(report)
        self._queue_status_text = ""
        self._queue_status_tone = "muted"
        if report.cancelled:
            self._set_progress(
                self._progress_fraction,
                "Inspection stopped before all links were checked. "
                "Unchecked links are marked Not checked; inspect again to finish.",
                "muted",
            )
        else:
            self._set_progress(
                1.0,
                f"Inspection complete. {report.total} link(s), {report.addable_count} addable. "
                "Select links and add them to the queue.",
                "ok",
            )
        self._render_report()
        self._update_controls()
        self._set_queue_status("", "muted")
        log.info(
            "Batch inspection finished: %d link(s), %d addable, %d duplicate, %d unsupported, cancelled=%s",
            report.total,
            report.addable_count,
            report.duplicate_count,
            report.unsupported_count,
            report.cancelled,
        )

    # ----------------------------------------------------------------- render
    @staticmethod
    def _shorten(text: str, limit: int = 78) -> str:
        value = str(text or "")
        if len(value) <= limit:
            return value
        keep = max(8, limit - 1)
        head = keep // 2
        return value[:head] + "…" + value[-(keep - head):]

    def _cancel_render_job(self) -> None:
        job = self._render_job
        self._render_job = None
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass

    def _clear_frame(self, frame: ctk.CTkFrame) -> None:
        self._cancel_render_job()
        self._render_pending = []
        for child in list(frame.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass

    def _prune_tracking(self) -> None:
        alive: list[tuple[ctk.CTkLabel, object]] = []
        for label, spec in getattr(self, "_wrap_labels", []):
            try:
                if label.winfo_exists():
                    alive.append((label, spec))
            except Exception:
                pass
        self._wrap_labels = alive

    def _render_report(self) -> None:
        frame = getattr(self, "groups_frame", None)
        if frame is None:
            return
        try:
            if not frame.winfo_exists():
                return
        except Exception:
            return
        self._render_generation += 1
        generation = self._render_generation
        self._clear_frame(frame)
        self._prune_tracking()
        self._select_vars = {}
        # Old checkbox variables can sit in cycles; finalize them on this thread.
        collect_tk_garbage()
        report = self._report
        c = self.c
        if report is None:
            note = (
                "Inspection in progress. Results will appear here group by group."
                if self._running
                else "No links inspected yet. Paste links above and select Inspect links."
            )
            ctk.CTkLabel(
                frame,
                text=note,
                font=font(11),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=max(240, self._width - 110),
            ).pack(fill="x", pady=(4, 4))
            self._track(frame.winfo_children()[-1], 110)
            self._refresh_text_fields()
            return
        if not report.groups:
            ctk.CTkLabel(
                frame,
                text="No links to show.",
                font=font(11),
                text_color=c["text_muted"],
                anchor="w",
            ).pack(fill="x", pady=4)
        pending: list[tuple[ctk.CTkFrame, BatchLink]] = []
        for group in report.groups:
            links = list(getattr(group, "links", ()))
            if not links:
                continue
            group_frame = self._create_group_frame(group, links)
            pending.extend((group_frame, link) for link in links)
        if len(pending) <= 40:
            for group_frame, link in pending:
                self._render_link(group_frame, link)
        else:
            self._render_pending = pending
            if not self._queue_render_chunk(generation):
                self._render_pending_rows()
        self._refresh_text_fields()

    def _queue_render_chunk(self, generation: int) -> bool:
        try:
            self._render_job = self.after(1, lambda: self._run_render_chunk(generation))
            return True
        except Exception:
            self._render_job = None
            return False

    def _render_pending_rows(self, count: int | None = None) -> None:
        limit = len(self._render_pending) if count is None else count
        chunk = self._render_pending[:limit]
        del self._render_pending[:limit]
        for group_frame, link in chunk:
            try:
                self._render_link(group_frame, link)
            except Exception:
                log.exception("Batch result row could not be drawn")

    def _run_render_chunk(self, generation: int) -> None:
        self._render_job = None
        if generation != self._render_generation:
            return
        frame = getattr(self, "groups_frame", None)
        try:
            if frame is None or not frame.winfo_exists():
                return
        except Exception:
            return
        self._render_pending_rows(12)
        if self._render_pending and self._queue_render_chunk(generation):
            return
        self._render_pending_rows()
        self._update_controls()

    def _create_group_frame(self, group: object, links: list[BatchLink]) -> ctk.CTkFrame:
        c = self.c
        group_frame = ctk.CTkFrame(self.groups_frame, fg_color="transparent")
        group_frame.pack(fill="x", pady=(0, 10))
        header = ctk.CTkFrame(group_frame, fg_color="transparent")
        header.pack(fill="x")
        title = ctk.CTkLabel(
            header,
            text=str(getattr(group, "provider_name", "Provider")),
            font=font(12, weight="bold"),
            text_color=c["text"],
            anchor="w",
        )
        title.pack(side="left")
        counts: dict[str, int] = {}
        for link in links:
            counts[link.status] = counts.get(link.status, 0) + 1
        order = (
            STATUS_READY,
            STATUS_VALID,
            STATUS_ACTION,
            STATUS_UNAVAILABLE,
            STATUS_DUPLICATE,
            STATUS_UNSUPPORTED,
            STATUS_NOT_CHECKED,
        )
        pieces = [f"{count} {status.lower()}" for status in order for count in (counts.get(status, 0),) if count]
        meta = ctk.CTkLabel(
            header,
            text=f"{len(links)} link(s)" + (" · " + " · ".join(pieces) if pieces else ""),
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="e",
            justify="right",
            wraplength=max(160, self._width - 360),
        )
        meta.pack(side="right")
        self._track(meta, 360)
        ctk.CTkFrame(group_frame, height=1, fg_color=c["rule_soft"], corner_radius=0).pack(
            fill="x", pady=(4, 2)
        )
        return group_frame

    def _render_link(self, parent: ctk.CTkFrame, link: BatchLink) -> None:
        c = self.c
        added = link.line in self._added
        enabled = link.addable and not added
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=5)
        row.grid_columnconfigure(1, weight=1)
        variable = tk.BooleanVar(value=(link.line in self._selected) and enabled)
        self._select_vars[link.line] = variable
        checkbox = ctk.CTkCheckBox(
            row,
            text="",
            width=22,
            variable=variable,
            onvalue=True,
            offvalue=False,
            command=lambda line=link.line: self._on_selection_changed(line),
            state="normal" if enabled else "disabled",
        )
        self._checkbox_style(checkbox)
        checkbox.grid(row=0, column=0, rowspan=3, sticky="nw", padx=(0, 9), pady=(4, 0))

        wrap = max(200, self._width - 310)
        title_text = self._shorten(link.filename or link.raw or link.url or "(empty link)")
        title = ctk.CTkLabel(
            row,
            text=title_text,
            font=font(11, weight="bold"),
            text_color=c["text"],
            anchor="w",
            justify="left",
            wraplength=wrap,
        )
        title.grid(row=0, column=1, sticky="ew")
        self._track(title, 310)
        meta_bits = [f"Line {link.line}"]
        if link.host:
            meta_bits.append(link.host)
        meta_bits.append(link.size_display or "—")
        if link.content_type and link.content_type != "—":
            meta_bits.append(link.content_type)
        meta = ctk.CTkLabel(
            row,
            text=" · ".join(meta_bits),
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=wrap,
        )
        meta.grid(row=1, column=1, sticky="ew", pady=(1, 0))
        self._track(meta, 310)

        detail_parts: list[str] = []
        if added:
            detail_parts.append("Added to the queue.")
        if link.message:
            detail_parts.append(link.message)
        if link.hint:
            detail_parts.append(link.hint)
        if detail_parts:
            detail = ctk.CTkLabel(
                row,
                text=" ".join(detail_parts),
                font=font(10),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            )
            detail.grid(row=2, column=1, sticky="ew", pady=(1, 0))
            self._track(detail, 310)

        status_text = "Added" if added else link.status
        tone = "success" if added else STATUS_TONES.get(link.status, "neutral")
        badge = tag(row, c, status_text, tone, height=20)
        badge.grid(row=0, column=2, sticky="ne", padx=(10, 0), pady=(2, 0))

    # -------------------------------------------------------------- selection
    def _on_selection_changed(self, line: int) -> None:
        variable = self._select_vars.get(line)
        if variable is None:
            return
        try:
            checked = bool(variable.get())
        except Exception:
            checked = False
        if checked:
            self._selected.add(line)
        else:
            self._selected.discard(line)
        self._update_controls()

    def _on_select_addable(self) -> None:
        if self._report is None or self._running:
            return
        self._selected = {
            link.line
            for link in self._report.links
            if link.addable and link.line not in self._added
        }
        for line, variable in self._select_vars.items():
            try:
                variable.set(line in self._selected)
            except Exception:
                pass
        self._update_controls()

    def _on_clear_selection(self) -> None:
        if self._running:
            return
        self._selected.clear()
        for variable in self._select_vars.values():
            try:
                variable.set(False)
            except Exception:
                pass
        self._update_controls()

    def _on_add_selected(self) -> None:
        if self._report is None or self._running or not self._selected:
            return
        by_line = {link.line: link for link in self._report.links}
        chosen = [
            by_line[line]
            for line in sorted(self._selected)
            if line in by_line and by_line[line].addable and line not in self._added
        ]
        urls = [link.url for link in chosen if link.url]
        if not urls:
            return
        added_urls: list[str] = []
        message = ""
        try:
            first, message = self._on_add_links(urls)
            added_urls = [str(url) for url in (first or []) if url]
        except Exception:
            log.exception("Batch inspector could not add links to the queue")
            message = "Could not add the selected links to the queue."
        added_lookup = set(added_urls)
        marked = [link for link in chosen if link.url in added_lookup]
        if marked:
            for link in marked:
                self._added.add(link.line)
                self._selected.discard(link.line)
            self._render_report()
            self._set_queue_status(message, "ok")
            log.info("Batch inspector added %d link(s) to the queue.", len(marked))
        else:
            self._set_queue_status(message or "No links were added.", "error")
        self._update_controls()

    def load_links(self, urls: Sequence[str], *, source: str = "") -> bool:
        """Replace the input box with *urls* so the user can inspect and add them.

        Returns False when an inspection is running and the input is left alone.
        """
        if self._running:
            return False
        text = "\n".join(str(url).strip() for url in urls if str(url).strip())
        self._input_text = text
        try:
            self.links_box.configure(state="normal")
            self.links_box.delete("1.0", "end")
            if text:
                self.links_box.insert("1.0", text + "\n")
        except Exception:
            pass
        lines = len([line for line in text.splitlines() if line.strip()])
        self._report = None
        self._selected = set()
        self._added = set()
        self._select_vars = {}
        self._summary_text = "No links inspected yet."
        self._selection_text = "Selected 0 of 0 addable link(s)."
        self._set_queue_status("", "muted")
        where = f" from {source}" if source else ""
        self._set_progress(
            0.0,
            f"Loaded {lines} link(s){where}. Select Inspect links to check them.",
            "muted",
        )
        self._render_report()
        self._update_controls()
        return True

    def on_show(self) -> None:
        self._update_controls()

    def shutdown(self) -> None:
        """Stop a running inspection when the window closes."""
        self._cancel_render_job()
        self._render_pending = []
        self._render_generation += 1
        if self._cancel_event is not None:
            try:
                self._cancel_event.set()
            except Exception:
                pass
        worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=2.0)
