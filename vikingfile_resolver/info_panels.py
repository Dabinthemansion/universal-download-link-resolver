"""Reference pages: managers, hosts, history and appearance settings."""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Mapping

import customtkinter as ctk
import tkinter as tk
from tkinter import messagebox

from . import __app_name__, __version__
from .benchmark import benchmark_data_dir, format_size_bytes
from .catalog import manager_directory, provider_directory
from .download_managers import get_manager, manager_display_name
from .provider_loader import ensure_extensions_dir, extensions_dir
from .queue_models import format_size, format_time
from .queue_store import queue_data_dir
from .theme import (
    ACCENT_ORDER,
    ACCENTS,
    FONT_MONO,
    FONT_UI,
    LOOKS,
    LOOK_LABELS,
    LOOK_ORDER,
    build_retint_map,
    card_inset,
    display_font,
    draw_brand_mark,
    font,
    look_palette,
    look_style,
    mono_font,
    normalize_accent,
    normalize_look,
    normalize_theme,
    palette_for,
    retint_tree,
    rounded_rect,
    surface_color,
    ui_data_dir,
)
from .ui_kit import (
    ChangeGuard,
    collect_tk_garbage,
    empty_art,
    panel,
    primary_button,
    secondary_button,
    section_header,
    style_tag,
    tag,
)

log = logging.getLogger(__name__)


class _BasePage(ctk.CTkScrollableFrame):
    """Scrollable page with shared padding, footer and theme rebuild."""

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
        self._width = 1000
        self._wrap_labels: list[tuple[ctk.CTkLabel, Any]] = []
        self._wrap_fixed: list[ctk.CTkLabel] = []
        self._palette_dirty = False
        self._build_ui()

    def _build_ui(self) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def _track(self, label: ctk.CTkLabel | None, spec: Any = 90) -> ctk.CTkLabel | None:
        if label is not None:
            self._wrap_labels.append((label, spec))
        return label

    def _footer(self, text: str) -> None:
        footer = ctk.CTkLabel(
            self,
            text=text,
            font=mono_font(9),
            text_color=self.c["text_dim"],
            anchor="center",
            justify="center",
        )
        footer.pack(fill="x", padx=28, pady=(14, 18))
        self._wrap_fixed.append(footer)

    def _panel(self, *, top_pad: int = 12) -> tuple[ctk.CTkFrame, ctk.CTkFrame]:
        return panel(self, self.c, top_pad=top_pad if top_pad else 8, inner_y=(8, 12))

    # Pure theme and accent switches only change colours. Pages with this
    # flag retint their existing widgets in place; a look change rebuilds them.
    _retint_on_theme = False

    def apply_palette(
        self, c: Mapping[str, str], *, defer: bool = False, rebuild: bool = True
    ) -> None:
        new = dict(c)
        old = self.c
        if defer:
            # A hidden page is rebuilt only when the user opens it again.
            self.c = new
            self._palette_dirty = True
            return
        if not rebuild and self._retint_on_theme:
            mapping = build_retint_map(old, new) if old != new else {}
            retinted = True
            if mapping:
                try:
                    retint_tree(self, mapping)
                except Exception:
                    retinted = False
                    log.debug("Page retint failed; rebuilding", exc_info=True)
            if retinted:
                self.c = new
                self._palette_dirty = False
                try:
                    self.configure(
                        scrollbar_button_color=self.c["scroll"],
                        scrollbar_button_hover_color=self.c["scroll_hover"],
                    )
                except Exception:
                    pass
                hook = getattr(self, "_after_palette_retint", None)
                if callable(hook):
                    hook()
                return
        self.c = new
        self._palette_dirty = False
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
        self._wrap_fixed = []
        self._build_ui()
        hook = getattr(self, "_after_palette_rebuild", None)
        if callable(hook):
            hook()
        collect_tk_garbage()

    def on_resize(self, width: int) -> None:
        self._width = max(640, int(width))
        inset = card_inset()
        for label, spec in list(self._wrap_labels):
            try:
                if not label.winfo_exists():
                    continue
                if callable(spec):
                    wrap = int(spec(self._width)) - inset
                elif spec < 0:
                    wrap = (self._width + spec) // 2 - inset // 2
                else:
                    # Leave room for the scrollbar and card padding, otherwise
                    # long subtitles clip at the right edge on narrow windows.
                    wrap = self._width - spec - 24 - inset
                label.configure(wraplength=max(150, wrap))
            except Exception:
                pass
        for label in list(self._wrap_fixed):
            try:
                if label.winfo_exists():
                    label.configure(wraplength=max(240, self._width - 80 - inset))
            except Exception:
                pass


def _open_local_folder(path: Path, name: str, status_label: ctk.CTkLabel | None, c: Mapping[str, str]) -> None:
    try:
        path.mkdir(parents=True, exist_ok=True)
        if hasattr(os, "startfile"):
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            raise OSError("Opening folders is only supported on Windows.")
        if status_label is not None:
            status_label.configure(text=f"Opened {name}.", text_color=c["text_muted"])
    except OSError as exc:
        log.warning("Could not open %s folder: %s", name, type(exc).__name__)
        if status_label is not None:
            status_label.configure(text=f"Could not open {name}: {path}", text_color=c["error"])


# --------------------------------------------------------------------------
# Download managers
# --------------------------------------------------------------------------
BasePage = _BasePage


class ManagersPanel(_BasePage):
    _retint_on_theme = True

    def __init__(self, master: object, *, app: Any) -> None:
        self._rows_sig: tuple[object, ...] | None = None
        super().__init__(master, app=app)

    def _build_ui(self) -> None:
        # A rebuilt page has fresh widgets that must be filled again.
        self._rows_sig = None
        c = self.c
        _card, inner = self._panel(top_pad=0)
        header, sub = section_header(
            inner,
            c,
            "01 / DOWNLOAD MANAGERS",
            "Detection prefers a valid manual program path. Capabilities come from each documented "
            "integration. No benchmark result is estimated.",
            wrap=self._width - 100,
        )
        self._track(sub)
        secondary_button(header, c, "Refresh detection", self._on_refresh_clicked, width=128, height=28).pack(
            side="right"
        )
        self.list_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.list_frame.pack(fill="x", pady=(2, 0))
        self.status_label = ctk.CTkLabel(
            inner,
            text="",
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
        )
        self.status_label.pack(fill="x", pady=(6, 0))

        _card, inner = self._panel()
        _h2, sub2 = section_header(
            inner,
            c,
            "02 / CAPABILITY KEY",
            "What each label means in the queue, handoff form and benchmark panel.",
            wrap=self._width - 100,
        )
        self._track(sub2)
        key_rows = (
            ("Benchmark", "Runs an unattended download against the local 127.0.0.1 test server."),
            ("Resume test", "Measures pause and continue behavior against the same local test file."),
            ("Headers", "Accepts the optional safe HTTP header from the handoff form."),
            ("Folder", "Accepts the chosen download folder."),
            ("Connection cap", "Accepts the connection limit from benchmark settings."),
            ("Handoff only", "The app can send a URL, but has no documented unattended benchmark interface."),
            ("Copy only", "Browser extension only; the app cannot send a URL or run a benchmark. Use Copy URL."),
        )
        grid = ctk.CTkFrame(inner, fg_color="transparent")
        grid.pack(fill="x", pady=(2, 0))
        for column in (1, 3):
            grid.grid_columnconfigure(column, weight=1)
        for index, (label, meaning) in enumerate(key_rows):
            row, col = divmod(index, 2)
            cell = ctk.CTkFrame(grid, fg_color="transparent")
            cell.grid(row=row, column=col * 2, columnspan=2, sticky="ew", padx=(0, 22), pady=5)
            ctk.CTkLabel(
                cell,
                text=f"{index + 1:02d}",
                font=mono_font(9, weight="bold"),
                text_color=c["accent_text"],
                width=24,
                anchor="nw",
            ).pack(side="left", padx=(0, 8), pady=(1, 0), anchor="n")
            text_box = ctk.CTkFrame(cell, fg_color="transparent")
            text_box.pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(
                text_box, text=label, font=font(11, weight="bold"), text_color=c["text"], anchor="w"
            ).pack(fill="x")
            meaning_label = ctk.CTkLabel(
                text_box,
                text=meaning,
                font=font(10),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=max(180, (self._width - 180) // 2),
            )
            meaning_label.pack(fill="x", pady=(1, 0))
            self._wrap_labels.append((meaning_label, lambda w: (w - 180) // 2))

        actions = ctk.CTkFrame(inner, fg_color="transparent")
        actions.pack(fill="x", pady=(12, 0))
        primary_button(actions, c, "Open benchmark", lambda: self.app._show_tab("benchmark"), width=128, height=32).pack(
            side="left"
        )
        secondary_button(actions, c, "Open queue", lambda: self.app._show_tab("queue"), width=100, height=32).pack(
            side="left", padx=(8, 0)
        )
        ctk.CTkLabel(
            actions,
            text="Set optional program paths in Benchmark → Download managers.",
            font=font(10),
            text_color=c["text_muted"],
            anchor="w",
        ).pack(side="left", padx=(12, 0))
        self._footer(
            "Managers marked untested are checked only with fake executables. "
            "Handoff-only managers cannot be benchmarked; DownThemAll! is copy-only. "
            "Queue and benchmark state stay in local files."
        )

    @staticmethod
    def _rows_signature(rows: list[dict[str, object]]) -> tuple[object, ...]:
        return tuple(
            (
                str(row.get("id", "")),
                str(row.get("state", "")),
                str(row.get("path", "")),
                str(row.get("message", "")),
                str(row.get("source", "")),
                bool(row.get("ready")),
            )
            for row in rows
        )

    def poll(self) -> None:
        """Re-run detection while the page is open and refresh on changes only."""
        if getattr(self.app, "_active_tab", None) != "managers":
            return
        now = time.monotonic()
        if now - getattr(self, "_last_poll", 0.0) < 4.0:
            return
        self._last_poll = now
        try:
            rows = manager_directory(self.app)
        except Exception:
            return
        if self._rows_signature(rows) != self._rows_sig:
            self.refresh(rows)

    def _on_refresh_clicked(self) -> None:
        self.refresh(force=True)

    def refresh(self, rows: list[dict[str, object]] | None = None, *, force: bool = False) -> None:
        c = self.c
        if rows is None:
            try:
                rows = manager_directory(self.app, force=force)
            except Exception:
                log.exception("Manager page detection failed")
                rows = []
        signature = self._rows_signature(rows)
        if signature == self._rows_sig:
            return
        self._rows_sig = signature
        for child in list(self.list_frame.winfo_children()):
            child.destroy()
        ready = sum(1 for row in rows if bool(row.get("ready")))
        bench = sum(1 for row in rows if bool(row.get("benchmark")) and bool(row.get("ready")))
        self.status_label.configure(
            text=f"{len(rows)} integrations · {ready} ready · {bench} ready to benchmark"
        )
        if not rows:
            ctk.CTkLabel(
                self.list_frame,
                text="No download-manager results were returned.",
                font=font(11),
                text_color=c["text_muted"],
                anchor="w",
            ).pack(fill="x", pady=8)
            return
        wrap = max(260, self._width - 204)
        for index, row_data in enumerate(rows):
            mid = str(row_data["id"])
            row = ctk.CTkFrame(self.list_frame, fg_color="transparent", corner_radius=0)
            row.pack(fill="x")
            row.grid_columnconfigure(2, weight=1)
            rail = ctk.CTkFrame(
                row,
                width=2,
                height=24,
                fg_color=c.get(f"mgr_{mid}", c["accent"]),
                corner_radius=0,
            )
            rail.grid(row=0, column=0, rowspan=2, sticky="ns", pady=(11, 12))
            rail.grid_propagate(False)
            ctk.CTkLabel(
                row,
                text=f"{int(row_data['index']):02d}",
                font=mono_font(10, weight="bold"),
                text_color=c.get(f"mgr_{mid}", c["accent_text"]),
                width=28,
                anchor="nw",
            ).grid(row=0, column=1, rowspan=2, sticky="nw", padx=(11, 4), pady=(12, 0))

            head = ctk.CTkFrame(row, fg_color="transparent")
            head.grid(row=0, column=2, columnspan=2, sticky="ew", padx=(4, 4), pady=(11, 0))
            head.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                head,
                text=str(row_data["name"]),
                font=font(14, weight="bold"),
                text_color=c["text"],
                anchor="w",
            ).grid(row=0, column=0, sticky="w")
            tags_box = ctk.CTkFrame(head, fg_color="transparent")
            tags_box.grid(row=0, column=1, sticky="e")
            tag(tags_box, c, str(row_data["state"]), str(row_data["tone"]), height=20).pack(side="left")
            if not bool(row_data.get("live_verified", True)):
                tag(tags_box, c, "UNTESTED", "warning", height=20).pack(side="left", padx=(8, 0))

            details = ctk.CTkFrame(row, fg_color="transparent")
            details.grid(row=1, column=2, columnspan=2, sticky="ew", padx=(4, 4), pady=(4, 12))
            path_text = str(row_data.get("path", "") or "")
            message = str(row_data.get("message", "") or "")
            if not bool(row_data.get("live_verified", True)):
                prefix = "Untested in this release · "
            else:
                prefix = ""
            source = str(row_data.get("source", "") or "")
            ready = bool(row_data.get("ready", False))
            if path_text and ready:
                detail_line = f"{prefix}Ready · {'manual path' if source == 'manual' else 'detected'} · {path_text}"
            elif message:
                detail_line = prefix + message
            else:
                detail_line = prefix + "Not detected"
            detail_label = ctk.CTkLabel(
                details,
                text=detail_line,
                font=font(10),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            )
            detail_label.pack(fill="x")
            self._wrap_labels.append((detail_label, 180))
            caps = " · ".join(str(item) for item in row_data.get("capabilities", []))
            caps_label = ctk.CTkLabel(
                details,
                text="CAPABILITIES   " + caps,
                font=mono_font(8),
                text_color=c["text_dim"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            )
            caps_label.pack(fill="x", pady=(4, 0))
            self._wrap_labels.append((caps_label, 180))
            if index < len(rows) - 1:
                ctk.CTkFrame(self.list_frame, height=1, fg_color=c["rule_soft"], corner_radius=0).pack(
                    fill="x"
                )

    def warm_up(self) -> None:
        # Build the manager rows on the hidden page so the first visit does
        # not run detection and lay out the list on click.
        if self._rows_sig is None:
            self.refresh()

    def on_show(self) -> None:
        # The engine reuses a recent detection, so this only rebuilds the rows
        # when the result changed.
        self.refresh()


# --------------------------------------------------------------------------
# Supported hosts
# --------------------------------------------------------------------------
class HostsPanel(_BasePage):
    _retint_on_theme = True

    def _build_ui(self) -> None:
        c = self.c
        rows = provider_directory()
        self._provider_sig = self._directory_signature(rows)
        _card, inner = self._panel(top_pad=0)
        header, sub = section_header(
            inner,
            c,
            "01 / REGISTERED HOSTS",
            "Providers come from the validated provider registry. Host detection runs before resolution, and each provider declares its own credentials and capabilities. "
            "Live availability and rate limits are checked when you resolve a link. API keys come from environment variables, never from this app's files.",
            wrap=self._width - 100,
        )
        self._track(sub)
        tag(header, c, f"{len(rows)} PROVIDERS + DIRECT URLS", "neutral", height=22).pack(side="right")
        self.cards_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.cards_frame.pack(fill="x", pady=(2, 0))
        self.cards_frame.grid_columnconfigure(0, weight=1, uniform="hosts")
        self.cards_frame.grid_columnconfigure(1, weight=1, uniform="hosts")
        for index, row_data in enumerate(rows):
            self._make_card(index, row_data)

        _card, inner = self._panel()
        _h, sub = section_header(
            inner,
            c,
            "02 / DIRECT FILE URLS",
            "Paste any http:// or https:// link that points directly at a file. The resolver checks the server "
            "reply with a one-byte Range request before it unlocks download actions.",
            wrap=self._width - 100,
        )
        self._track(sub)
        points = (
            ("Checked reply", "A real file returns binary content. An HTML page is reported as Action needed."),
            ("No bypass", "Captchas, logins, paywalls and browser checks always stay with the user in the browser."),
            ("Safe handoff", "Download managers receive the final URL only. Cookies and API tokens are never passed."),
        )
        strip = ctk.CTkFrame(inner, fg_color="transparent")
        strip.pack(fill="x", pady=(4, 0))
        for col_index, (title, text) in enumerate(points):
            strip.grid_columnconfigure(col_index, weight=1, uniform="direct")
            cell = ctk.CTkFrame(strip, fg_color="transparent")
            cell.grid(
                row=0,
                column=col_index,
                sticky="nsew",
                padx=(0, 22) if col_index == 0 else (22, 22) if col_index == 1 else (22, 0),
                pady=6,
            )
            if col_index:
                ctk.CTkFrame(cell, width=1, fg_color=c["rule_soft"], corner_radius=0).place(
                    x=-22, y=2, relheight=0.9
                )
            ctk.CTkLabel(
                cell,
                text=f"{col_index + 1:02d}",
                font=mono_font(9, weight="bold"),
                text_color=c["accent_text"],
                anchor="w",
            ).pack(fill="x")
            ctk.CTkLabel(
                cell, text=title.upper(), font=mono_font(8, weight="bold"), text_color=c["text"], anchor="w"
            ).pack(fill="x", pady=(3, 0))
            body = ctk.CTkLabel(
                cell,
                text=text,
                font=font(10),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=max(150, (self._width - 280) // 3),
            )
            body.pack(fill="x", pady=(4, 0))
            self._wrap_labels.append((body, lambda w: max(140, (w - 280) // 3)))
        self._footer(
            "Supported hosts are registered providers. The host is detected automatically from the pasted link "
            "before resolution starts. File links resolve one at a time; folder links for Pixeldrain lists, "
            "Google Drive, Dropbox and OneDrive show a file list that can be added to the queue or the Batch Link Inspector."
        )

    def _make_card(self, index: int, row_data: Mapping[str, object]) -> None:
        c = self.c
        card = ctk.CTkFrame(self.cards_frame, fg_color="transparent", corner_radius=0)
        card.grid(
            row=index // 2,
            column=index % 2,
            sticky="nsew",
            padx=(0, 26) if index % 2 == 0 else (26, 0),
            pady=0,
        )
        card.grid_columnconfigure(0, weight=1)
        top = ctk.CTkFrame(card, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", pady=(13, 0))
        top.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(
            top,
            text=f"{index + 1:02d}",
            font=mono_font(10, weight="bold"),
            text_color=c["accent_text"],
        ).grid(row=0, column=0, sticky="w", padx=(0, 10))
        ctk.CTkLabel(
            top,
            text=str(row_data["mode"]),
            font=mono_font(8, weight="bold"),
            text_color=c["text_dim"],
            anchor="w",
        ).grid(row=0, column=1, sticky="w")
        tag(top, c, str(row_data["status"]), str(row_data["tone"]), height=19).grid(row=0, column=2, sticky="e")

        ctk.CTkLabel(
            card,
            text=str(row_data["name"]),
            font=display_font(16),
            text_color=c["text"],
            anchor="w",
        ).grid(row=1, column=0, sticky="w", pady=(5, 0))
        hosts = " · ".join(str(item) for item in row_data.get("hosts", []))
        host_label = ctk.CTkLabel(
            card,
            text=hosts,
            font=mono_font(8),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=max(180, (self._width - 190) // 2),
        )
        host_label.grid(row=2, column=0, sticky="w", pady=(3, 0))
        self._wrap_labels.append((host_label, lambda w: (w - 190) // 2))
        summary = ctk.CTkLabel(
            card,
            text=str(row_data["summary"]),
            font=font(10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=max(180, (self._width - 190) // 2),
        )
        summary.grid(row=3, column=0, sticky="ew", pady=(6, 0))
        self._wrap_labels.append((summary, lambda w: (w - 190) // 2))
        envs = [str(item) for item in row_data.get("envs", [])]
        env_line = ("ENV  " + " · ".join(envs)) if envs else "NO ENVIRONMENT VARIABLE"
        detail = str(row_data.get("detail", ""))
        foot = ctk.CTkFrame(card, fg_color="transparent")
        foot.grid(row=4, column=0, sticky="ew", pady=(9, 12))
        ctk.CTkLabel(
            foot, text=env_line, font=mono_font(8), text_color=c["text_dim"], anchor="w"
        ).pack(fill="x")
        detail_label = ctk.CTkLabel(
            foot,
            text=detail,
            font=font(9),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=max(180, (self._width - 190) // 2),
        )
        detail_label.pack(fill="x", pady=(2, 0))
        self._wrap_labels.append((detail_label, lambda w: (w - 190) // 2))
        ctk.CTkFrame(card, height=1, fg_color=c["rule_soft"], corner_radius=0).grid(
            row=5, column=0, sticky="ew"
        )

    @staticmethod
    def _directory_signature(rows: list[dict[str, object]]) -> tuple[object, ...]:
        return tuple(
            (
                str(row.get("id", "")),
                str(row.get("name", "")),
                str(row.get("mode", "")),
                str(row.get("status", "")),
                str(row.get("tone", "")),
                str(row.get("detail", "")),
                str(row.get("summary", "")),
                tuple(str(item) for item in row.get("hosts", []) or []),
                tuple(str(item) for item in row.get("envs", []) or []),
            )
            for row in rows
        )

    def on_show(self) -> None:
        # Rebuild only when provider status changed, for example when an
        # environment variable was set while the app is running. Rebuilding
        # the whole page on every visit made this page slow to open.
        try:
            rows = provider_directory()
        except Exception:
            return
        if self._directory_signature(rows) == getattr(self, "_provider_sig", None):
            return
        self.apply_palette(self.app.palette)


# --------------------------------------------------------------------------
# History
# --------------------------------------------------------------------------
class HistoryPanel(_BasePage):
    _retint_on_theme = True

    def __init__(self, master: object, *, app: Any) -> None:
        self._history_guard = ChangeGuard()
        super().__init__(master, app=app)

    def _build_ui(self) -> None:
        c = self.c
        _card, inner = self._panel(top_pad=0)
        header, sub = section_header(
            inner,
            c,
            "01 / DOWNLOAD HISTORY",
            "Completed, failed and cancelled items from the local download queue. Clearing queue history "
            "never deletes a downloaded file.",
            wrap=self._width - 100,
        )
        self._track(sub)
        secondary_button(header, c, "Open queue", lambda: self.app._show_tab("queue"), width=92, height=27).pack(
            side="right"
        )
        self.queue_summary = ctk.CTkLabel(
            inner,
            text="",
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
        )
        self.queue_summary.pack(fill="x", pady=(2, 4))
        self.history_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.history_frame.pack(fill="x")

        _card, inner = self._panel()
        header, sub = section_header(
            inner,
            c,
            "02 / BENCHMARK SESSIONS",
            "Saved local test runs. Open Benchmark to inspect the dashboard, resume trials, detailed results "
            "and CSV export for any saved session.",
            wrap=self._width - 100,
        )
        self._track(sub)
        secondary_button(
            header, c, "Open benchmark", lambda: self.app._show_tab("benchmark"), width=122, height=27
        ).pack(side="right")
        self.bench_summary = ctk.CTkLabel(
            inner,
            text="",
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
        )
        self.bench_summary.pack(fill="x", pady=(2, 4))
        self.bench_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.bench_frame.pack(fill="x")
        self._footer(
            "Queue state, history, notifications and benchmark sessions are stored locally. "
            "No usage data leaves this computer."
        )

    def _empty(self, parent: ctk.CTkFrame, title: str, note: str) -> None:
        c = self.c
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.pack(fill="x", pady=(4, 4))
        art = tk.Canvas(box, width=42, height=42, bg=surface_color(c), highlightthickness=0, bd=0)
        art.pack(pady=(2, 4))
        empty_art(art, c, 1, 1, 40)
        ctk.CTkLabel(box, text=title, font=display_font(14, weight="bold"), text_color=c["text"]).pack()
        label = ctk.CTkLabel(
            box,
            text=note,
            font=font(10),
            text_color=c["text_muted"],
            justify="center",
            wraplength=max(260, self._width - 140),
        )
        label.pack(fill="x", padx=12, pady=(2, 4))
        self._wrap_labels.append((label, 0))

    def _collect_history(self) -> tuple[list[Any], list[Any]]:
        entries: list[Any] = []
        sessions: list[Any] = []
        queue_panel = getattr(self.app, "queue_panel", None)
        engine = getattr(queue_panel, "engine", None)
        if engine is not None:
            try:
                view = engine.snapshot()
                entries = list(getattr(view, "history", []) or [])
            except Exception:
                log.exception("History page could not read the queue snapshot")
        panel_obj = getattr(self.app, "benchmark_panel", None)
        getter = getattr(panel_obj, "history_sessions", None)
        if callable(getter):
            try:
                sessions = list(getter())
            except Exception:
                log.exception("History page could not read benchmark history")
        return entries, sessions

    @staticmethod
    def _history_signature(entries: list[Any], sessions: list[Any]) -> tuple[object, ...]:
        queue_part = tuple(
            (
                str(getattr(entry, "id", "")),
                str(getattr(entry, "status", "")),
                str(getattr(entry, "finished_at", "")),
                str(getattr(entry, "error", "")),
            )
            for entry in entries
        )
        bench_part = tuple(
            (
                str(getattr(session, "session_id", "")),
                str(getattr(session, "started_at", "")),
                bool(getattr(session, "cancelled", False)),
                tuple(getattr(session, "fastest_ids", ()) or ()),
            )
            for session in sessions
        )
        return (queue_part, bench_part)

    def poll(self) -> None:
        """Refresh history while the page is open when new rows arrive."""
        if getattr(self.app, "_active_tab", None) != "history":
            return
        now = time.monotonic()
        if now - getattr(self, "_last_poll", 0.0) < 1.2:
            return
        self._last_poll = now
        entries, sessions = self._collect_history()
        signature = self._history_signature(entries, sessions)
        if self._history_guard.changed(signature):
            self._refresh_queue_history(entries)
            self._refresh_benchmark_history(sessions)

    def _refresh_queue_history(self, entries: list[Any] | None = None) -> None:
        c = self.c
        for child in list(self.history_frame.winfo_children()):
            child.destroy()
        if entries is None:
            entries, _sessions = self._collect_history()
        else:
            entries = list(entries)
        counts = {"Completed": 0, "Failed": 0, "Cancelled": 0}
        for entry in entries:
            counts[entry.status] = counts.get(entry.status, 0) + 1
        self.queue_summary.configure(
            text=(
                f"{len(entries)} saved · {counts.get('Completed', 0)} completed · "
                f"{counts.get('Failed', 0)} failed · {counts.get('Cancelled', 0)} cancelled"
            )
        )
        if not entries:
            self._empty(
                self.history_frame,
                "No download history yet",
                "Finished queue items appear here automatically. History is saved locally.",
            )
            return
        wrap = max(240, self._width - 300)
        for index, entry in enumerate(entries[:40]):
            if index:
                ctk.CTkFrame(self.history_frame, height=1, fg_color=c["rule_soft"], corner_radius=0).pack(fill="x", pady=1)
            row = ctk.CTkFrame(self.history_frame, fg_color="transparent")
            row.pack(fill="x", pady=7)
            row.grid_columnconfigure(1, weight=1)
            tone = {"Completed": "success", "Failed": "error", "Cancelled": "neutral"}.get(entry.status, "neutral")
            tag(row, c, entry.status, tone, height=20).grid(row=0, column=0, rowspan=2, sticky="nw", padx=(0, 9), pady=(1, 0))
            name_label = ctk.CTkLabel(
                row,
                text=entry.filename or entry.name,
                font=font(12, weight="bold"),
                text_color=c["text"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            )
            name_label.grid(row=0, column=1, sticky="ew")
            self._wrap_labels.append((name_label, 300))
            manager_name = manager_display_name(entry.manager_id) if entry.manager_id else "No manager"
            sub_text = (
                f"{entry.provider or 'Unknown host'} · {manager_name} · "
                f"{format_size(entry.size_bytes)} · {format_time(entry.finished_at)}"
            )
            if entry.error:
                sub_text += f" · {entry.error}"
            elif entry.output_path:
                sub_text += f" · {entry.output_path}"
            sub_label = ctk.CTkLabel(
                row,
                text=sub_text,
                font=mono_font(9),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            )
            sub_label.grid(row=1, column=1, sticky="ew", pady=(2, 0))
            self._wrap_labels.append((sub_label, 300))

    def _refresh_benchmark_history(self, sessions: list[Any] | None = None) -> None:
        c = self.c
        for child in list(self.bench_frame.winfo_children()):
            child.destroy()
        if sessions is None:
            _entries, sessions = self._collect_history()
        else:
            sessions = list(sessions)
        self.bench_summary.configure(
            text=f"{len(sessions)} saved benchmark session(s), newest first"
        )
        if not sessions:
            self._empty(
                self.bench_frame,
                "No benchmark sessions yet",
                "Run a benchmark in Performance lab, or open a saved session there when one exists.",
            )
            return
        wrap = max(240, self._width - 320)
        for index, session in enumerate(sessions[:8]):
            if index:
                ctk.CTkFrame(self.bench_frame, height=1, fg_color=c["rule_soft"], corner_radius=0).pack(fill="x", pady=1)
            row = ctk.CTkFrame(self.bench_frame, fg_color="transparent")
            row.pack(fill="x", pady=5)
            row.grid_columnconfigure(1, weight=1)
            when = _format_when(getattr(session, "started_at", ""))
            tag(row, c, "SAVED", "neutral", height=20).grid(row=0, column=0, rowspan=2, sticky="nw", padx=(0, 9), pady=(1, 0))
            fastest = _fastest_names(session)
            title = f"{when} · {format_size_bytes(session.test_size_bytes)} · {session.repeats} repeat(s)"
            ctk.CTkLabel(
                row, text=title, font=font(11, weight="bold"), text_color=c["text"], anchor="w"
            ).grid(row=0, column=1, sticky="ew")
            sub_text = (
                f"Session #{session.session_id[-6:]} · {session.connections} connection(s) · "
                + ("Fastest: " + ", ".join(fastest) if fastest else "Fastest manager not identified")
                + (f" · {'Cancelled' if session.cancelled else 'Finished'}")
            )
            sub_label = ctk.CTkLabel(
                row,
                text=sub_text,
                font=mono_font(9),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=wrap,
            )
            sub_label.grid(row=1, column=1, sticky="ew", pady=(2, 0))
            self._wrap_labels.append((sub_label, 320))

    def _after_palette_rebuild(self) -> None:
        # The rebuilt page has empty frames; the next show fills them again.
        self._history_guard.reset()

    def _after_palette_retint(self) -> None:
        # Empty-state canvases draw their own palette colours, so redraw the
        # small row frames after retinting the static chrome.
        self._wrap_labels = [
            (label, spec) for label, spec in self._wrap_labels if label.winfo_exists()
        ]
        self._wrap_fixed = [label for label in self._wrap_fixed if label.winfo_exists()]
        self._history_guard.reset()
        self.on_show()

    def warm_up(self) -> None:
        self.on_show()

    def on_show(self) -> None:
        entries, sessions = self._collect_history()
        if not self._history_guard.changed(self._history_signature(entries, sessions)):
            return
        self._refresh_queue_history(entries)
        self._refresh_benchmark_history(sessions)


def format_when(iso_text: str) -> str:
    from datetime import datetime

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


_format_when = format_when


def _fastest_names(session: Any) -> list[str]:
    names: list[str] = []
    for manager_id in getattr(session, "fastest_ids", ()) or ():
        try:
            manager = get_manager(manager_id)
        except Exception:
            continue
        if manager.name not in names:
            names.append(manager.name)
    return names


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
class SettingsPanel(_BasePage):
    _retint_on_theme = True

    def _build_ui(self) -> None:
        c = self.c
        app = self.app
        self._theme_tiles: dict[str, tk.Canvas] = {}
        self._accent_tiles: dict[str, tk.Canvas] = {}
        self._look_tiles: dict[str, tk.Canvas] = {}
        self._tile_redraws: dict[tuple[str, str], Callable[[], None]] = {}
        self._tile_states: dict[tuple[str, str], dict[str, object]] = {}
        current_look = normalize_look(getattr(app, "_look", "classic"))
        current_theme = normalize_theme(getattr(app, "_theme", "light"))
        current_accent = normalize_accent(getattr(app, "_accent", "ember"))

        _card, inner = self._panel(top_pad=0)
        _header, sub = section_header(
            inner,
            c,
            "01 / APPEARANCE",
            "Pick a design look or tune the classic theme. The whole app follows this choice: overview, resolver, queue, benchmark and reference pages.",
            wrap=self._width - 100,
        )
        self._track(sub)
        ctk.CTkLabel(
            inner,
            text="DESIGN LOOK",
            font=mono_font(9, weight="bold"),
            text_color=c["text_muted"],
            anchor="w",
        ).pack(fill="x", pady=(0, 6))
        look_grid = ctk.CTkFrame(inner, fg_color="transparent")
        look_grid.pack(fill="x")
        for position, look_id in enumerate(LOOK_ORDER):
            tile = self._look_tile(look_grid, look_id, current_look == look_id)
            tile.grid(
                row=position // 2,
                column=position % 2,
                sticky="w",
                padx=(0 if position % 2 == 0 else 10, 0),
                pady=(0, 8 if position < 2 else 0),
            )
            self._look_tiles[look_id] = tile

        ctk.CTkLabel(
            inner,
            text="CLASSIC THEME",
            font=mono_font(9, weight="bold"),
            text_color=c["text_muted"],
            anchor="w",
        ).pack(fill="x", pady=(8, 6))
        theme_row = ctk.CTkFrame(inner, fg_color="transparent")
        theme_row.pack(fill="x")
        light_tile = self._theme_tile(
            theme_row, "Light", "Warm paper · charcoal type", "light",
            current_look == "classic" and current_theme == "light",
        )
        light_tile.pack(side="left")
        self._theme_tiles["light"] = light_tile
        dark_tile = self._theme_tile(
            theme_row, "Dark", "Graphite · warm signal type", "dark",
            current_look == "classic" and current_theme == "dark",
        )
        dark_tile.pack(side="left", padx=(10, 0))
        self._theme_tiles["dark"] = dark_tile

        ctk.CTkLabel(
            inner,
            text="ACCENT COLOUR",
            font=mono_font(9, weight="bold"),
            text_color=c["text_muted"],
            anchor="w",
        ).pack(fill="x", pady=(16, 6))
        accent_row = ctk.CTkFrame(inner, fg_color="transparent")
        accent_row.pack(fill="x")
        for position, accent_id in enumerate(ACCENT_ORDER):
            tile = self._accent_tile(
                accent_row, accent_id, current_theme,
                current_look == "classic" and current_accent == accent_id,
            )
            tile.pack(side="left", padx=(0 if position == 0 else 8, 0))
            self._accent_tiles[accent_id] = tile
        if current_look != "classic":
            lead = f"{LOOK_LABELS[current_look]} is on. Theme and accent tiles switch the app back to Classic."
        else:
            lead = "Classic is on. Pick a design look above for glass cards, glossy controls and a new navigation shell."
        note = ctk.CTkLabel(
            inner,
            text=(
                f"{lead} Design, theme, accent, clipboard monitoring, extension loading and update check choices are saved to preferences.json "
                "in the local UI data folder. Existing queue and benchmark settings are kept."
            ),
            font=font(10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=self._width - 100,
        )
        note.pack(fill="x", pady=(10, 0))
        self._wrap_labels.append((note, 100))

        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "02 / CLIPBOARD MONITORING",
            "Optional and off by default. When on, the app checks the clipboard about every "
            "0.7 seconds for one copied supported link and shows a notice under the top bar. "
            "It never downloads or queues anything without your click. Unrelated clipboard "
            "text is ignored, never saved and never logged.",
            wrap=self._width - 100,
        )
        self._track(sub)
        self.clipboard_var = tk.BooleanVar(value=bool(getattr(app, "_clipboard_enabled", False)))
        self.clipboard_checkbox = ctk.CTkCheckBox(
            inner,
            text="Watch the clipboard for supported links",
            variable=self.clipboard_var,
            onvalue=True,
            offvalue=False,
            command=self._on_clipboard_toggle,
            checkbox_width=18,
            checkbox_height=18,
            corner_radius=3,
            border_width=2,
            border_color=c["border_strong"],
            fg_color=c["accent"],
            hover_color=c["accent_hover"],
            checkmark_color=c["on_accent"],
            text_color=c["text"],
            font=font(12, weight="bold"),
        )
        self.clipboard_checkbox.pack(anchor="w", pady=(2, 0))
        self.clipboard_status = ctk.CTkLabel(
            inner,
            text="",
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=self._width - 100,
        )
        self.clipboard_status.pack(fill="x", pady=(8, 0))
        self._wrap_labels.append((self.clipboard_status, 100))
        self._update_clipboard_status()

        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "03 / PROVIDER EXTENSIONS",
            "Optional and off by default. When on, the app loads every .py file in the extensions folder at "
            "startup and adds the hosts it provides. Extension files are Python code that runs with the same "
            "access as this app, so load only files you trust. The provider contract, credential rules and "
            "host allowlists still apply.",
            wrap=self._width - 100,
        )
        self._track(sub)
        self.extensions_var = tk.BooleanVar(value=bool(getattr(app, "_extensions_enabled", False)))
        self.extensions_checkbox = ctk.CTkCheckBox(
            inner,
            text="Load provider extensions from the extensions folder",
            variable=self.extensions_var,
            onvalue=True,
            offvalue=False,
            command=self._on_extensions_toggle,
            checkbox_width=18,
            checkbox_height=18,
            corner_radius=3,
            border_width=2,
            border_color=c["border_strong"],
            fg_color=c["accent"],
            hover_color=c["accent_hover"],
            checkmark_color=c["on_accent"],
            text_color=c["text"],
            font=font(12, weight="bold"),
        )
        self.extensions_checkbox.pack(anchor="w", pady=(2, 0))
        extensions_path_label = ctk.CTkLabel(
            inner,
            text=f"Extensions folder: {extensions_dir()}",
            font=mono_font(8),
            text_color=c["text_dim"],
            anchor="w",
            justify="left",
            wraplength=self._width - 100,
        )
        extensions_path_label.pack(fill="x", pady=(8, 0))
        self._wrap_labels.append((extensions_path_label, 100))
        extensions_actions = ctk.CTkFrame(inner, fg_color="transparent")
        extensions_actions.pack(fill="x", pady=(8, 0))
        secondary_button(
            extensions_actions, c, "Open extensions folder", self._open_extensions_folder, width=176, height=29
        ).pack(side="left")
        secondary_button(
            extensions_actions, c, "Reload extensions", self._on_extensions_reload, width=150, height=29
        ).pack(side="left", padx=(8, 0))
        self.extensions_status = ctk.CTkLabel(
            inner,
            text="",
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=self._width - 100,
        )
        self.extensions_status.pack(fill="x", pady=(8, 0))
        self._wrap_labels.append((self.extensions_status, 100))
        self._update_extension_status()

        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "04 / SOFTWARE UPDATES",
            "Optional and off by default. When on, the app asks GitHub for this project's public release list at "
            "startup and shows a notice when a newer release exists. The request goes to api.github.com and sends "
            "only the app name and version in the User-Agent header plus standard HTTP headers. It sends no links, "
            "settings, tokens or identifiers. GitHub can see your IP address, as with any web request. Nothing is "
            "downloaded or installed automatically.",
            wrap=self._width - 100,
        )
        self._track(sub)
        self.updates_var = tk.BooleanVar(value=bool(getattr(app, "_updates_enabled", False)))
        self.updates_checkbox = ctk.CTkCheckBox(
            inner,
            text="Check for a newer release when the app starts",
            variable=self.updates_var,
            onvalue=True,
            offvalue=False,
            command=self._on_updates_toggle,
            checkbox_width=18,
            checkbox_height=18,
            corner_radius=3,
            border_width=2,
            border_color=c["border_strong"],
            fg_color=c["accent"],
            hover_color=c["accent_hover"],
            checkmark_color=c["on_accent"],
            text_color=c["text"],
            font=font(12, weight="bold"),
        )
        self.updates_checkbox.pack(anchor="w", pady=(2, 0))
        updates_actions = ctk.CTkFrame(inner, fg_color="transparent")
        updates_actions.pack(fill="x", pady=(8, 0))
        secondary_button(
            updates_actions, c, "Check now", self._on_updates_check_now, width=120, height=29
        ).pack(side="left")
        self.updates_status = ctk.CTkLabel(
            inner,
            text="",
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=self._width - 100,
        )
        self.updates_status.pack(fill="x", pady=(8, 0))
        self._wrap_labels.append((self.updates_status, 100))
        self._update_update_status()

        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "05 / LOCAL DATA",
            "Application data stays on this computer. Open a folder to inspect or back up its files.",
            wrap=self._width - 100,
        )
        self._track(sub)
        self.folder_status = ctk.CTkLabel(
            inner,
            text="",
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
        )
        log_dir = getattr(app, "_log_dir", None) or (Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Universal Download Link Resolver" / "logs")
        folders = (
            ("Logs", "Resolver and app activity logs. URLs are redacted.", Path(log_dir)),
            ("Queue data", "Queue state, settings, history and notifications.", queue_data_dir()),
            ("Benchmark data", "Benchmark settings, history and optional kept test files.", benchmark_data_dir()),
            ("UI preferences", "Design look, theme, accent, clipboard monitoring, extension loading and update check choices for this app.", ui_data_dir()),
        )
        for index, (title, note_text, path) in enumerate(folders):
            if index:
                ctk.CTkFrame(inner, height=1, fg_color=c["rule_soft"], corner_radius=0).pack(fill="x", pady=1)
            row = ctk.CTkFrame(inner, fg_color="transparent")
            row.pack(fill="x", pady=9)
            row.grid_columnconfigure(0, weight=1)
            ctk.CTkLabel(
                row, text=title, font=font(12, weight="bold"), text_color=c["text"], anchor="w"
            ).grid(row=0, column=0, sticky="w")
            ctk.CTkLabel(
                row, text=note_text, font=font(10), text_color=c["text_muted"], anchor="w"
            ).grid(row=1, column=0, sticky="w", pady=(2, 0))
            path_label = ctk.CTkLabel(
                row,
                text=str(path),
                font=mono_font(8),
                text_color=c["text_dim"],
                anchor="w",
                justify="left",
                wraplength=max(260, self._width - 300),
            )
            path_label.grid(row=2, column=0, sticky="w", pady=(3, 0))
            self._wrap_labels.append((path_label, 290))
            secondary_button(
                row,
                c,
                "Open folder",
                lambda p=path, n=title: _open_local_folder(p, n, self.folder_status, c),
                width=96,
                height=29,
            ).grid(row=0, column=1, rowspan=3, sticky="e", padx=(12, 0))
        self.folder_status.pack(fill="x", pady=(4, 0))

        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "06 / PRIVACY & SAFETY",
            "Fixed rules that the resolver, queue and benchmark keep on every run.",
            wrap=self._width - 100,
        )
        self._track(sub)
        rules = (
            "Browser cookies are read only for VikingFile, only with your consent, and sent only to VikingFile sites over HTTPS.",
            "Queue links resolve anonymously without browser cookies. API tokens come from environment variables.",
            "Tokens, cookies and signed URL queries are redacted from logs and never passed to download managers.",
            "Benchmarks use a generated test file on 127.0.0.1 and do not contact remote hosts.",
            "No captcha, paywall, login or access control is bypassed. Verification pages open in your browser.",
            "Provider extensions are off by default. When on, extension files are Python code that runs with the app's access and still passes the provider contract, credential and host checks.",
            "Update checks are off by default. When on, the app contacts only GitHub's public release list for this project and sends no links, settings, tokens or identifiers.",
        )
        for number, rule in enumerate(rules):
            row = ctk.CTkFrame(inner, fg_color="transparent")
            row.pack(fill="x", pady=5)
            ctk.CTkLabel(
                row,
                text=f"{number + 1:02d}",
                font=mono_font(9, weight="bold"),
                text_color=c["accent_text"],
                width=24,
                anchor="nw",
            ).pack(side="left", padx=(0, 8), pady=(1, 0), anchor="n")
            body = ctk.CTkLabel(
                row,
                text=rule,
                font=font(10),
                text_color=c["text_muted"],
                anchor="w",
                justify="left",
                wraplength=max(280, self._width - 140),
            )
            body.pack(side="left", fill="x", expand=True)
            self._wrap_labels.append((body, 130))

        _card, inner = self._panel()
        ctk.CTkFrame(inner, height=1, fg_color=c["rule_soft"], corner_radius=0).pack(fill="x", pady=(0, 12))
        about = ctk.CTkFrame(inner, fg_color="transparent")
        about.pack(fill="x")
        mark = tk.Canvas(about, width=46, height=46, bg=surface_color(c), highlightthickness=0, bd=0)
        mark.pack(side="left", padx=(0, 12))
        draw_brand_mark(mark, 3, 3, 40, accent=c["accent"], route=c["text"], node=c["cyan"])
        self._brand_mark = mark
        text_box = ctk.CTkFrame(about, fg_color="transparent")
        text_box.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            text_box,
            text=__app_name__,
            font=display_font(15),
            text_color=c["text"],
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            text_box,
            text=f"Version {__version__} · Windows desktop · Local and private by design",
            font=mono_font(9),
            text_color=c["text_muted"],
            anchor="w",
        ).pack(fill="x", pady=(2, 0))
        self._footer(
            "Appearance changes apply immediately. Queue scheduling and benchmark settings stay in their own panels."
        )

    def _bind_tile(self, canvas: tk.Canvas, command: Callable[[], None], redraw: Callable[[], None], state: dict[str, object]) -> None:
        canvas.configure(takefocus=1, cursor="hand2")
        canvas.bind("<Button-1>", lambda _e: command())
        canvas.bind("<Return>", lambda _e: command())
        canvas.bind("<space>", lambda _e: command())
        canvas.bind("<Enter>", lambda _e: state.__setitem__("hover", True) or redraw())
        canvas.bind("<Leave>", lambda _e: state.__setitem__("hover", False) or redraw())
        canvas.bind("<FocusIn>", lambda _e: state.__setitem__("focus", True) or redraw())
        canvas.bind("<FocusOut>", lambda _e: state.__setitem__("focus", False) or redraw())

    def _theme_tile(
        self, parent: object, title: str, subtitle: str, mode: str, selected: bool
    ) -> tk.Canvas:
        width, height = 238, 68
        canvas = tk.Canvas(
            parent,
            width=width,
            height=height,
            bg=surface_color(self.c),
            highlightthickness=0,
            bd=0,
        )
        state: dict[str, object] = {
            "hover": False,
            "focus": False,
            "selected": selected,
            "mode": mode,
            "accent": normalize_accent(getattr(self.app, "_accent", "ember")),
        }

        def draw() -> None:
            c = self.c
            palette = palette_for(str(state["mode"]), str(state["accent"]))
            selected_now = bool(state["selected"])
            canvas.configure(bg=surface_color(c))
            canvas.delete("all")
            if selected_now:
                canvas.create_rectangle(0, 6, 3, height - 6, fill=c["accent"], outline="")
            if state["focus"]:
                canvas.create_rectangle(8, 0, width - 1, height - 1, outline=c["accent"], width=1)
            rule_color = c["rule"] if (selected_now or state["hover"]) else c["rule_soft"]
            canvas.create_line(12, height - 1, width - 8, height - 1, fill=rule_color, width=1)
            if state["hover"] and not selected_now:
                canvas.create_rectangle(12, height - 3, 46, height - 1, fill=c["accent_soft"], outline="")
            # Mini window preview in the chosen theme.
            px1, py1, px2, py2 = 14, 11, 66, 57
            canvas.create_rectangle(px1, py1, px2, py2, fill=palette["bg"], outline=palette["border"], width=1)
            canvas.create_rectangle(px1, py1, px2, py1 + 10, fill=palette["topbar"], outline=palette["border"], width=1)
            canvas.create_rectangle(px1, py1 + 10, px1 + 14, py2, fill=palette["sidebar"], outline="")
            canvas.create_rectangle(px1 + 5, py1 + 3, px1 + 7, py1 + 7, fill=palette["accent"], outline="")
            canvas.create_rectangle(px1 + 18, py1 + 18, px2 - 5, py1 + 22, fill=palette["panel"], outline=palette["border"], width=1)
            canvas.create_rectangle(px1 + 18, py1 + 28, px2 - 12, py1 + 31, fill=palette["accent"], outline="")
            canvas.create_rectangle(px1 + 18, py1 + 36, px2 - 6, py1 + 39, fill=palette["border_strong"], outline="")
            canvas.create_text(78, 22, text=title, fill=c["text"], anchor="w", font=(FONT_UI, 12, "bold"))
            canvas.create_text(78, 41, text=subtitle, fill=c["text_muted"], anchor="w", font=(FONT_UI, 9))
            if selected_now:
                canvas.create_text(width - 14, 16, text="✓", fill=c["accent_text"], anchor="e", font=(FONT_UI, 11, "bold"))

        def choose() -> None:
            # Apply after this event returns: a look change rebuilds the panel,
            # so the focused tile canvas must not be destroyed inside its own
            # key or mouse handler. Pure theme and accent switches retint it.
            self._focus_after_rebuild = ("theme", mode)
            self.after_idle(lambda: self._commit_theme(mode))

        self._tile_states[("theme", mode)] = state
        self._tile_redraws[("theme", mode)] = draw
        self._bind_tile(canvas, choose, draw, state)
        draw()
        return canvas

    def _accent_tile(
        self, parent: object, accent_id: str, mode: str, selected: bool
    ) -> tk.Canvas:
        meta = ACCENTS[accent_id]
        width, height = 140, 62
        canvas = tk.Canvas(
            parent,
            width=width,
            height=height,
            bg=surface_color(self.c),
            highlightthickness=0,
            bd=0,
        )
        state: dict[str, object] = {
            "hover": False,
            "focus": False,
            "selected": selected,
            "mode": mode,
        }

        def draw() -> None:
            c = self.c
            palette = palette_for(str(state["mode"]), accent_id)
            selected_now = bool(state["selected"])
            canvas.configure(bg=surface_color(c))
            canvas.delete("all")
            if selected_now:
                canvas.create_rectangle(0, 7, 3, height - 7, fill=c["accent"], outline="")
            if state["focus"]:
                canvas.create_rectangle(8, 0, width - 1, height - 1, outline=c["accent"], width=1)
            rule_color = c["rule"] if (selected_now or state["hover"]) else c["rule_soft"]
            canvas.create_line(12, height - 1, width - 8, height - 1, fill=rule_color, width=1)
            swatch = palette["accent"]
            canvas.create_rectangle(13, 12, 35, 34, fill=swatch, outline="")
            canvas.create_rectangle(13, 36, 27, 38, fill=palette["accent_soft"], outline="")
            canvas.create_text(45, 19, text=str(meta["label"]), fill=c["text"], anchor="w", font=(FONT_UI, 11, "bold"))
            canvas.create_text(45, 34, text=("SELECTED" if selected_now else "ACCENT"), fill=c["accent_text"] if selected_now else c["text_dim"], anchor="w", font=(FONT_MONO, 8, "bold"))
            if selected_now:
                canvas.create_text(width - 12, 18, text="✓", fill=c["accent_text"], anchor="e", font=(FONT_UI, 11, "bold"))
            canvas.create_text(13, 52, text=swatch.upper(), fill=c["text_dim"], anchor="w", font=(FONT_MONO, 8))

        def choose() -> None:
            self._focus_after_rebuild = ("accent", accent_id)
            self.after_idle(lambda: self._commit_accent(accent_id))

        self._tile_states[("accent", accent_id)] = state
        self._tile_redraws[("accent", accent_id)] = draw
        self._bind_tile(canvas, choose, draw, state)
        draw()
        return canvas

    def _look_tile(self, parent: object, look_id: str, selected: bool) -> tk.Canvas:
        meta = LOOKS[look_id]
        palette = look_palette(look_id)
        style = look_style(look_id)
        width, height = 276, 78
        canvas = tk.Canvas(
            parent,
            width=width,
            height=height,
            bg=surface_color(self.c),
            highlightthickness=0,
            bd=0,
        )
        state: dict[str, object] = {
            "hover": False,
            "focus": False,
            "selected": selected,
        }

        def draw() -> None:
            c = self.c
            selected_now = bool(state["selected"])
            canvas.configure(bg=surface_color(c))
            canvas.delete("all")
            fill = c["panel_alt"] if (selected_now or state["hover"]) else surface_color(c)
            outline = c["accent"] if selected_now else (c["rule"] if state["hover"] else "")
            rounded_rect(canvas, 2, 2, width - 2, height - 3, 14, fill=fill, outline=outline, width=1)
            if state["focus"]:
                rounded_rect(canvas, 0, 0, width - 1, height - 1, 15, fill="", outline=c["accent"], width=1)
            self._draw_look_preview(canvas, 12, 12, 86, 54, palette, style)
            title = str(meta["label"])
            lines = str(meta["note"]).split(" · ")
            canvas.create_text(108, 22, text=title, fill=c["text"], anchor="w", font=(FONT_UI, 11, "bold"))
            for index, line in enumerate(lines[:2]):
                canvas.create_text(108, 42 + index * 14, text=line, fill=c["text_muted"], anchor="w", font=(FONT_UI, 9))
            if selected_now:
                canvas.create_text(width - 14, 22, text="✓", fill=c["accent_text"], anchor="e", font=(FONT_UI, 11, "bold"))

        def choose() -> None:
            self._focus_after_rebuild = ("look", look_id)
            self.after_idle(lambda: self._commit_look(look_id))

        self._tile_states[("look", look_id)] = state
        self._tile_redraws[("look", look_id)] = draw
        self._bind_tile(canvas, choose, draw, state)
        draw()
        return canvas

    def _draw_look_preview(
        self, canvas: tk.Canvas, x: float, y: float, w: float, h: float, p: Mapping[str, str], style: Mapping[str, object]
    ) -> None:
        """Draw a tiny window that mirrors the look's colour and shell."""
        shell = str(style.get("shell", "sidebar"))
        rounded_rect(canvas, x, y, x + w, y + h, 13, fill=p["bg"], outline=p.get("card_border", p["rule"]), width=1)
        left, top, right, bottom = x + 6, y + 6, x + w - 6, y + h - 6
        if shell == "dock":
            rounded_rect(canvas, left, top, right, top + 11, 5, fill=p["sidebar"], outline=p["sidebar_border"], width=1)
            rounded_rect(canvas, left + 3, top + 2, left + 15, top + 9, 3, fill=p["accent"], outline="")
            for i in range(4):
                fill = p["accent"] if i == 0 else p["text_dim"]
                canvas.create_oval(left + 21 + i * 8, top + 4, left + 25 + i * 8, top + 8, fill=fill, outline="")
            rounded_rect(canvas, left, top + 16, left + 34, bottom, 5, fill=p["panel"], outline=p["card_border"], width=1)
            rounded_rect(canvas, left + 38, top + 16, right, bottom, 5, fill=p["panel"], outline=p["card_border"], width=1)
            canvas.create_line(left + 5, top + 23, left + 27, top + 23, fill=p["accent"], width=2)
            canvas.create_line(left + 5, top + 29, left + 20, top + 29, fill=p["text_dim"], width=1)
            canvas.create_line(
                left + 43, top + 33, left + 52, top + 27, left + 61, top + 30, right - 5, top + 20,
                fill=p["cyan"], width=1.5, smooth=True,
            )
            return
        if shell == "rail":
            rounded_rect(canvas, left, top, left + 15, bottom, 5, fill=p["sidebar"], outline=p["sidebar_border"], width=1)
            canvas.create_oval(left + 5, top + 3, left + 10, top + 8, fill=p["accent"], outline="")
            rounded_rect(canvas, left + 3, top + 12, left + 12, top + 19, 3, fill=p["accent"], outline="")
            for i in range(3):
                canvas.create_rectangle(left + 5, top + 23 + i * 5, left + 10, top + 25 + i * 5, fill=p["text_dim"], outline="")
            gx, gy = left + 21, top
            cell_w = (right - gx - 4) / 2
            for i in range(2):
                for j in range(2):
                    cx1 = gx + i * (cell_w + 4)
                    cy1 = gy + j * 23
                    rounded_rect(canvas, cx1, cy1, cx1 + cell_w, cy1 + 19, 4, fill=p["panel"], outline=p["card_border"], width=1)
                    tick = p["cyan"] if (i + j) % 2 == 0 else p["accent"]
                    bar = (cell_w - 12) * (0.5 if j else 0.8)
                    canvas.create_line(cx1 + 4, cy1 + 6, cx1 + 4 + bar, cy1 + 6, fill=tick, width=2)
                    canvas.create_line(cx1 + 4, cy1 + 12, cx1 + 4 + bar * 0.5, cy1 + 12, fill=p["text_dim"], width=1)
            return
        rounded_rect(canvas, left, top, left + 21, bottom, 6, fill=p["sidebar"], outline=p["sidebar_border"], width=1)
        canvas.create_oval(left + 5, top + 3, left + 10, top + 8, fill=p["accent"], outline="")
        rounded_rect(canvas, left + 3, top + 11, left + 18, top + 18, 3, fill=p["accent"], outline="")
        for i in range(3):
            canvas.create_rectangle(left + 5, top + 22 + i * 5, left + 15, top + 24 + i * 5, fill=p["text_dim"], outline="")
        rounded_rect(canvas, left + 27, top, right, top + 20, 5, fill=p["panel"], outline=p["card_border"], width=1)
        canvas.create_line(left + 32, top + 13, left + 47, top + 13, fill=p["accent"], width=3)
        canvas.create_line(left + 52, top + 13, left + 60, top + 8, left + 66, top + 13, fill=p["cyan"], width=1.5)
        rounded_rect(canvas, left + 27, top + 24, right, bottom, 5, fill=p["panel"], outline=p["card_border"], width=1)
        canvas.create_line(left + 32, top + 30, left + 42, top + 30, fill=p["text_dim"], width=1)
        canvas.create_line(left + 32, top + 34, left + 39, top + 34, fill=p["text_dim"], width=1)
        canvas.create_line(
            left + 46, top + 35, left + 54, top + 29, left + 60, top + 32, left + 66, top + 27,
            fill=p["accent"], width=1.5, smooth=True,
        )

    def _commit_theme(self, mode: str) -> None:
        if not self.winfo_exists():
            self._focus_after_rebuild = None
            return
        current_look = normalize_look(getattr(self.app, "_look", "classic"))
        current_theme = normalize_theme(getattr(self.app, "_theme", "light"))
        if current_look == "classic" and current_theme == normalize_theme(mode):
            self._focus_after_rebuild = None
            return
        self.app.set_theme(mode)

    def _commit_accent(self, accent_id: str) -> None:
        if not self.winfo_exists():
            self._focus_after_rebuild = None
            return
        current_look = normalize_look(getattr(self.app, "_look", "classic"))
        current_accent = normalize_accent(getattr(self.app, "_accent", "ember"))
        if current_look == "classic" and current_accent == normalize_accent(accent_id):
            self._focus_after_rebuild = None
            return
        self.app.set_accent(accent_id)

    def _commit_look(self, look_id: str) -> None:
        if not self.winfo_exists():
            self._focus_after_rebuild = None
            return
        if normalize_look(getattr(self.app, "_look", "classic")) == normalize_look(look_id):
            self._focus_after_rebuild = None
            return
        self.app.set_look(look_id)

    def _redraw_tiles(self) -> None:
        """Redraw the appearance tiles for the current theme, accent and look."""
        current_look = normalize_look(getattr(self.app, "_look", "classic"))
        current_theme = normalize_theme(getattr(self.app, "_theme", "light"))
        current_accent = normalize_accent(getattr(self.app, "_accent", "ember"))
        for (kind, value), state in self._tile_states.items():
            if kind == "look":
                state["selected"] = current_look == value
            elif kind == "theme":
                state["selected"] = current_look == "classic" and current_theme == value
                state["accent"] = current_accent
            else:
                state["selected"] = current_look == "classic" and current_accent == value
                state["mode"] = current_theme
        for (kind, value), draw in self._tile_redraws.items():
            if kind == "theme":
                canvas = self._theme_tiles.get(value)
            elif kind == "accent":
                canvas = self._accent_tiles.get(value)
            else:
                canvas = self._look_tiles.get(value)
            try:
                if canvas is not None and canvas.winfo_exists():
                    draw()
            except Exception:
                log.debug("Settings tile redraw failed", exc_info=True)
        mark = getattr(self, "_brand_mark", None)
        if mark is not None:
            try:
                if mark.winfo_exists():
                    c = self.c
                    mark.configure(bg=surface_color(c))
                    mark.delete("all")
                    draw_brand_mark(
                        mark, 3, 3, 40, accent=c["accent"], route=c["text"], node=c["cyan"]
                    )
            except Exception:
                log.debug("Settings brand mark redraw failed", exc_info=True)

    def _after_palette_retint(self) -> None:
        self._redraw_tiles()
        pending = getattr(self, "_focus_after_rebuild", None)
        if not pending:
            return
        self._focus_after_rebuild = None
        kind, value = pending
        # Let CustomTkinter's 1 ms title-bar focus restore finish first, then
        # put keyboard focus back on the tile that kept its widget.
        self.after(30, lambda: self._restore_tile_focus(kind, value))

    def _after_palette_rebuild(self) -> None:
        pending = getattr(self, "_focus_after_rebuild", None)
        if not pending:
            return
        self._focus_after_rebuild = None
        kind, value = pending
        # Let CustomTkinter's 1 ms title-bar focus restore finish first, then
        # put keyboard focus back on the newly built tile.
        self.after(30, lambda: self._restore_tile_focus(kind, value))

    def _restore_tile_focus(self, kind: str, value: str) -> None:
        if kind == "look":
            tiles = self._look_tiles
        elif kind == "theme":
            tiles = self._theme_tiles
        else:
            tiles = self._accent_tiles
        canvas = tiles.get(value)
        if canvas is not None:
            try:
                if canvas.winfo_exists():
                    canvas.focus_set()
            except Exception:
                pass

    def _on_clipboard_toggle(self) -> None:
        enabled = bool(self.clipboard_var.get())
        try:
            self.app.set_clipboard_monitoring(enabled)
        except Exception:
            log.exception("Clipboard monitoring setting could not be changed")
            self.clipboard_var.set(bool(getattr(self.app, "_clipboard_enabled", False)))
        self._update_clipboard_status()

    def _update_clipboard_status(self) -> None:
        enabled = bool(getattr(self.app, "_clipboard_enabled", False))
        variable = getattr(self, "clipboard_var", None)
        if variable is not None:
            try:
                if bool(variable.get()) != enabled:
                    variable.set(enabled)
            except Exception:
                pass
        label = getattr(self, "clipboard_status", None)
        if label is None:
            return
        if enabled:
            text = "Clipboard monitoring is on. Copied links appear in a notice under the top bar."
            color = self.c["accent_text"]
        else:
            text = "Clipboard monitoring is off. The clipboard is not read."
            color = self.c["text_muted"]
        try:
            label.configure(text=text, text_color=color)
        except Exception:
            pass

    def _on_extensions_toggle(self) -> None:
        enabled = bool(self.extensions_var.get())
        if enabled and not bool(getattr(self.app, "_extensions_enabled", False)):
            folder = extensions_dir()
            confirmed = messagebox.askokcancel(
                "Load provider extensions?",
                "Provider extension files are Python code that runs inside this app with the same access as "
                "the app itself. Load only extension files you trust.\n\n"
                f"Folder: {folder}\n\n"
                "Turn on provider extension loading?",
                parent=self.winfo_toplevel(),
            )
            if not confirmed:
                self.extensions_var.set(False)
                self._update_extension_status()
                return
        try:
            self.app.set_extensions_enabled(enabled)
        except Exception:
            log.exception("Provider extension setting could not be changed")
            self.extensions_var.set(bool(getattr(self.app, "_extensions_enabled", False)))
        self._update_extension_status()

    def _on_extensions_reload(self) -> None:
        if not bool(getattr(self.app, "_extensions_enabled", False)):
            try:
                self.extensions_status.configure(
                    text="Provider extensions are off. Turn them on to load the extensions folder.",
                    text_color=self.c["text_muted"],
                )
            except Exception:
                pass
            return
        try:
            self.app.reload_extensions()
        except Exception:
            log.exception("Provider extensions could not be reloaded")
        self._update_extension_status()

    def _open_extensions_folder(self) -> None:
        folder = extensions_dir()
        try:
            folder = ensure_extensions_dir(folder)
            if hasattr(os, "startfile"):
                os.startfile(str(folder))  # type: ignore[attr-defined]
            else:
                raise OSError("Opening folders is only supported on Windows.")
        except OSError as exc:
            log.warning("Could not open the extensions folder: %s", type(exc).__name__)
            try:
                self.extensions_status.configure(
                    text=f"Could not open or create the extensions folder: {folder}",
                    text_color=self.c["error"],
                )
            except Exception:
                pass

    def _update_extension_status(self) -> None:
        enabled = bool(getattr(self.app, "_extensions_enabled", False))
        variable = getattr(self, "extensions_var", None)
        if variable is not None:
            try:
                if bool(variable.get()) != enabled:
                    variable.set(enabled)
            except Exception:
                pass
        label = getattr(self, "extensions_status", None)
        if label is None:
            return
        report = getattr(self.app, "extension_report", None)
        color = self.c["text_muted"]
        if not enabled:
            text = "Provider extensions are off. Files in the extensions folder are not read or loaded."
        else:
            loaded = list(getattr(report, "loaded", ()) or ())
            problems = list(getattr(report, "problems", ()) or ())
            files = int(getattr(report, "files", 0) or 0)
            directory = str(getattr(report, "directory", "") or "")
            prefix = "Provider extensions are on. "
            loaded_text = (
                f"Loaded {sum(len(item.providers) for item in loaded)} provider(s) from {len(loaded)} file(s): "
                + "; ".join(f"{item.file} ({', '.join(item.providers)})" for item in loaded)
                if loaded
                else ""
            )
            problems_text = (
                f"{len(problems)} file(s) not loaded: "
                + "; ".join(f"{item.file}: {item.message}" for item in problems)
                if problems
                else ""
            )
            if not files:
                if directory and not Path(directory).is_dir():
                    text = prefix + f"The extensions folder does not exist yet: {directory}"
                else:
                    text = prefix + "The extensions folder has no .py files."
            elif not problems_text:
                text = prefix + loaded_text + "."
            else:
                # Shorten only the loaded-file names when the text is long, so
                # the problems always stay visible.
                budget = max(120, 600 - len(prefix) - len(problems_text) - 20)
                if loaded_text and len(loaded_text) > budget:
                    loaded_text = loaded_text[: max(40, budget - 3)].rstrip() + "..."
                text = prefix + (loaded_text + ". " if loaded_text else "") + problems_text
                color = self.c["warning"]
        if len(text) > 600:
            text = text[:597].rstrip() + "..."
        try:
            label.configure(text=text, text_color=color)
        except Exception:
            pass

    def _on_updates_toggle(self) -> None:
        enabled = bool(self.updates_var.get())
        try:
            self.app.set_update_check_enabled(enabled)
        except Exception:
            log.exception("Update check setting could not be changed")
            self.updates_var.set(bool(getattr(self.app, "_updates_enabled", False)))
        self._update_update_status()

    def _on_updates_check_now(self) -> None:
        try:
            self.app.check_for_updates_now()
        except Exception:
            log.exception("Update check could not be started")
        self._update_update_status()

    def _update_update_status(self) -> None:
        enabled = bool(getattr(self.app, "_updates_enabled", False))
        checking = bool(getattr(self.app, "_update_checking", False))
        variable = getattr(self, "updates_var", None)
        if variable is not None:
            try:
                if bool(variable.get()) != enabled:
                    variable.set(enabled)
            except Exception:
                pass
        label = getattr(self, "updates_status", None)
        if label is None:
            return
        check = getattr(self.app, "update_check", None)
        color = self.c["text_muted"]
        if checking:
            text = "Checking GitHub for a newer release..."
            color = self.c["accent_text"]
        elif check is None:
            if enabled:
                text = "Update checks are on. The app checks GitHub when it starts and when you select Check now."
            else:
                text = "Update checks are off. The app does not contact GitHub for releases."
        elif not check.ok:
            text = f"Could not check for updates. {check.error}"
            color = self.c["warning"]
        elif check.update is not None:
            if check.update.tag == getattr(self.app, "_update_ignored_tag", ""):
                text = (
                    f"A newer release is available: {check.update.tag}. This app is version {check.current}. "
                    "The notice is dismissed. Select Check now to show it again."
                )
            else:
                text = (
                    f"A newer release is available: {check.update.tag}. This app is version {check.current}. "
                    "Use Open release page on the notice under the top bar."
                )
            color = self.c["accent_text"]
        elif check.latest is not None:
            text = (
                f"No newer release was found. This app is version {check.current}; "
                f"the highest published release is {check.latest.tag}."
            )
        else:
            text = (
                f"No newer release was found. This app is version {check.current}; "
                "no release is published yet."
            )
        try:
            label.configure(text=text, text_color=color)
        except Exception:
            pass

    def on_show(self) -> None:
        pass
