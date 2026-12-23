"""Duplicate check and saved file-hash section of the Download Tools page."""

from __future__ import annotations

import logging

import customtkinter as ctk

from ..duplicates import DUPLICATE_LABELS, duplicate_hash_counts
from ..queue_models import QueueError, format_size, format_time
from ..resolver import redact_url
from ..theme import font, mono_font
from ..ui_kit import primary_button, secondary_button, section_header, tag
from .base import MAX_DUPLICATE_ROWS, MAX_HISTORY_ROWS, _shorten

log = logging.getLogger(__name__)


class DuplicatesMixin:
    # 01 duplicates ------------------------------------------------------------
    def _build_duplicate_card(self) -> None:
        c = self.c
        _card, inner = self._panel(top_pad=0)
        _header, sub = section_header(
            inner,
            c,
            "01 / DUPLICATE CHECK",
            "Paste links to compare them with each other, the queue and completed history. "
            "Links already queued or downloaded are skipped. A matching previous file name is "
            "flagged and still added so the saved SHA-256 can be compared after download. "
            "This check is offline: it sends no network requests.",
            wrap=self._wrap_width(100),
        )
        self._track(sub, 100)
        self.dup_box = self._textbox(inner, 102)
        self.dup_box.pack(fill="x", pady=(6, 0))
        if self._dup_text:
            try:
                self.dup_box.insert("1.0", self._dup_text)
            except Exception:
                pass
        self.dup_box.bind("<KeyRelease>", self._remember_dup_text)
        self.dup_box.bind("<FocusOut>", self._remember_dup_text)

        row = self._button_row(inner)
        primary_button(row, c, "Check duplicates", self._on_check_duplicates, width=146, height=32).pack(
            side="left"
        )
        secondary_button(row, c, "Clear check", self._on_clear_duplicates, width=96, height=32).pack(
            side="left", padx=(8, 0)
        )
        self.dup_status = self._status_label(inner, "dup")
        self.dup_status.pack(fill="x", pady=(2, 0))
        self.dup_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.dup_frame.pack(fill="x", pady=(4, 0))

        self._note(
            inner,
            "PREVIOUS DOWNLOADS & SAVED FILE HASHES",
            mono=True,
        ).pack(fill="x", pady=(12, 0))
        self._note(
            inner,
            "Completed downloads newest first. SHA-256 is saved when the completed file is "
            "available and 128 MiB or smaller. Files with the same hash are marked as duplicate "
            "content. Older history entries may have no saved hash.",
        ).pack(fill="x", pady=(2, 2))
        self.history_summary = self._status_label(inner, "history")
        self.history_summary.pack(fill="x", pady=(2, 2))
        self.history_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.history_frame.pack(fill="x")

    def _remember_dup_text(self, _event: object = None) -> None:
        box = getattr(self, "dup_box", None)
        if box is None:
            return
        try:
            self._dup_text = box.get("1.0", "end-1c")
        except Exception:
            pass

    def _on_check_duplicates(self) -> None:
        self._remember_dup_text()
        text = self._dup_text
        if not text.strip():
            self._dup_report = None
            self._render_duplicate_report()
            self._set_status("dup", "Paste at least one link first.", "error")
            return
        try:
            report = self._engine().check_duplicates(text)
        except QueueError as exc:
            self._dup_report = None
            self._render_duplicate_report()
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            self._set_status("dup", message, "error")
            return
        except Exception:
            log.exception("Duplicate check failed")
            self._dup_report = None
            self._render_duplicate_report()
            self._set_status("dup", "The duplicate check could not be completed.", "error")
            return
        self._dup_report = report
        self._render_duplicate_report()
        if report.duplicate_count or report.flagged_count:
            parts = [f"Checked {report.checked} line(s)"]
            if report.duplicate_count:
                parts.append(f"{report.duplicate_count} duplicate(s) would be skipped")
            if report.flagged_count:
                parts.append(f"{report.flagged_count} possible previous file match(es)")
            tone = "warning" if report.flagged_count else "ok"
            self._set_status("dup", " · ".join(parts) + ".", tone)
        else:
            self._set_status(
                "dup",
                f"Checked {report.checked} line(s): no duplicates found ({report.unique} unique link(s)).",
                "ok",
            )

    def _on_clear_duplicates(self) -> None:
        self._dup_text = ""
        self._dup_report = None
        try:
            self.dup_box.delete("1.0", "end")
        except Exception:
            pass
        self._render_duplicate_report()
        self._set_status("dup", "", "muted")

    def _render_duplicate_report(self) -> None:
        frame = getattr(self, "dup_frame", None)
        if frame is None:
            return
        try:
            if not frame.winfo_exists():
                return
        except Exception:
            return
        self._clear_dynamic(frame)
        report = self._dup_report
        if report is None:
            self._placeholder(
                frame,
                "No check run yet. Paste links above and select Check duplicates.",
            )
            return
        if not report.findings:
            self._placeholder(
                frame,
                f"No duplicates found. {report.unique} unique link(s) checked against the queue "
                "and completed history.",
            )
            return
        for finding in report.findings[:MAX_DUPLICATE_ROWS]:
            row = ctk.CTkFrame(frame, fg_color="transparent")
            row.pack(fill="x", pady=(4, 0))
            top = ctk.CTkFrame(row, fg_color="transparent")
            top.pack(fill="x")
            kind_label = DUPLICATE_LABELS.get(finding.kind, finding.kind)
            tag(top, self.c, kind_label, "warning" if finding.skip else "info", height=18).pack(
                side="left"
            )
            tag(
                top,
                self.c,
                f"line {finding.line}",
                "neutral",
                height=18,
            ).pack(side="left", padx=(6, 0))
            action = "Skipped" if finding.skip else "Added with a note"
            ctk.CTkLabel(
                top,
                text=action,
                font=mono_font(8),
                text_color=self.c["text_muted"],
                anchor="w",
            ).pack(side="left", padx=(8, 0))
            url_label = ctk.CTkLabel(
                row,
                text=_shorten(redact_url(finding.url), 110),
                font=mono_font(9),
                text_color=self.c["text"],
                anchor="w",
                justify="left",
                wraplength=self._wrap_width(),
            )
            url_label.pack(fill="x", pady=(2, 0))
            self._track(url_label, 120)
            message_label = ctk.CTkLabel(
                row,
                text=finding.message,
                font=font(10),
                text_color=self.c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=self._wrap_width(),
            )
            message_label.pack(fill="x", pady=(1, 0))
            self._track(message_label, 120)
        if len(report.findings) > MAX_DUPLICATE_ROWS:
            self._placeholder(
                frame,
                f"Showing the first {MAX_DUPLICATE_ROWS} of {len(report.findings)} finding(s).",
            )

    # previous downloads -------------------------------------------------------
    def _refresh_previous_downloads(self, *, force: bool = False) -> None:
        frame = getattr(self, "history_frame", None)
        if frame is None:
            return
        try:
            if not frame.winfo_exists():
                return
        except Exception:
            return
        try:
            history = list(self._engine().snapshot().history)
        except Exception:
            history = []
        completed = [entry for entry in history if entry.status == "Completed"]
        signature = tuple(
            (entry.id, entry.filename, entry.sha256, entry.size_bytes, entry.finished_at)
            for entry in completed[:MAX_HISTORY_ROWS * 2]
        )
        if not force and signature == self._history_sig:
            return
        self._history_sig = signature
        self._clear_dynamic(frame)
        counts = duplicate_hash_counts(history)
        summary = getattr(self, "history_summary", None)
        if summary is not None:
            try:
                shared = sum(1 for count in counts.values() if count > 1)
                text = f"{len(completed)} completed download(s) in history."
                if shared:
                    text += f" {shared} file hash(es) appear more than once."
                summary.configure(text=text, text_color=self.c["text_muted"])
            except Exception:
                pass
        if not completed:
            self._placeholder(
                frame,
                "No completed downloads yet. Saved hashes appear here after a download completes.",
            )
            return
        for entry in completed[:MAX_HISTORY_ROWS]:
            row = ctk.CTkFrame(frame, fg_color="transparent")
            row.pack(fill="x", pady=(5, 0))
            top = ctk.CTkFrame(row, fg_color="transparent")
            top.pack(fill="x")
            name = entry.filename or "Download"
            ctk.CTkLabel(
                top,
                text=_shorten(name, 70),
                font=font(11),
                text_color=self.c["text"],
                anchor="w",
                justify="left",
                wraplength=self._wrap_width(180),
            ).pack(side="left")
            hash_count = counts.get(entry.sha256, 0) if entry.sha256 else 0
            if hash_count > 1:
                tag(top, self.c, f"SHA-256 match ×{hash_count}", "warning", height=18).pack(
                    side="right"
                )
            elif entry.sha256:
                tag(top, self.c, "SHA-256 saved", "success", height=18).pack(side="right")
            else:
                tag(top, self.c, "No saved hash", "neutral", height=18).pack(side="right")
            meta = f"{format_size(entry.size_bytes)} · Completed {format_time(entry.finished_at)}"
            meta_label = ctk.CTkLabel(
                row,
                text=meta,
                font=mono_font(9),
                text_color=self.c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=self._wrap_width(),
            )
            meta_label.pack(fill="x", pady=(1, 0))
            self._track(meta_label, 120)
            if entry.sha256:
                hash_label = ctk.CTkLabel(
                    row,
                    text=f"SHA-256  {entry.sha256}",
                    font=mono_font(8),
                    text_color=self.c["text_muted"],
                    anchor="w",
                    justify="left",
                    wraplength=self._wrap_width(),
                )
                hash_label.pack(fill="x", pady=(1, 0))
                self._track(hash_label, 120)
            else:
                no_hash = ctk.CTkLabel(
                    row,
                    text="No saved SHA-256 for this entry (file unavailable, file above 128 MiB, "
                    "or recorded before hash tracking).",
                    font=font(9),
                    text_color=self.c["text_dim"],
                    anchor="w",
                    justify="left",
                    wraplength=self._wrap_width(),
                )
                no_hash.pack(fill="x", pady=(1, 0))
                self._track(no_hash, 120)
        if len(completed) > MAX_HISTORY_ROWS:
            self._placeholder(
                frame,
                f"Showing the {MAX_HISTORY_ROWS} most recent of {len(completed)} completed downloads.",
            )
