"""Shared helpers and widget builders for the Download Tools page."""

from __future__ import annotations

import logging
import re
import tkinter as tk
from typing import TYPE_CHECKING

import customtkinter as ctk

from ..info_panels import BasePage
from ..theme import font, mono_font
from ..ui_kit import ChangeGuard

if TYPE_CHECKING:
    from ..collections import CollectionStore
    from ..duplicates import DuplicateReport

log = logging.getLogger(__name__)

TONE_KEYS = {
    "muted": "text_muted",
    "ok": "success_fg",
    "warning": "warning_fg",
    "error": "error_fg",
    "info": "info_fg",
}

OUTCOME_GLYPHS = {"ready": "●", "action": "◐", "failed": "○"}
MAX_DUPLICATE_ROWS = 120
MAX_HISTORY_ROWS = 12
MAX_HEALTH_ROWS = 30


def _shorten(text: str, limit: int = 86) -> str:
    value = str(text or "")
    if len(value) <= limit:
        return value
    keep = max(10, limit - 1)
    head = keep // 2
    return value[:head] + "…" + value[-(keep - head):]


def _safe_export_name(name: str) -> str:
    cleaned = re.sub(r"[^\w.-]+", "-", name, flags=re.UNICODE).strip("-.")
    return (cleaned or "collection")[:60] + "-collection.json"


class _DownloadToolsBase(BasePage):
    """Shared state, helpers and widget builders for the Download Tools page."""

    def __init__(self, master: object, *, app: object) -> None:
        self._dup_text = ""
        self._dup_report: DuplicateReport | None = None
        self._collection_text = ""
        self._collection_store_obj: CollectionStore | None = None
        self._status_state: dict[str, tuple[str, str]] = {
            "dup": ("", "muted"),
            "speed": ("", "muted"),
            "collections": ("", "muted"),
            "health": ("", "muted"),
        }
        self._speed_vars: dict[str, tk.StringVar] = {}
        self._global_limit_var: tk.StringVar | None = None
        self._collection_name_var: tk.StringVar | None = None
        self._health_guard = ChangeGuard()
        self._history_guard = ChangeGuard()
        self._collections_guard = ChangeGuard()
        self._last_poll = 0.0
        self._started = False
        super().__init__(master, app=app)

    # ----------------------------------------------------------------- helpers
    def _engine(self) -> object:
        return self.app.queue_panel.engine  # type: ignore[attr-defined]

    def _wrap_width(self, extra: int = 140) -> int:
        return max(300, self._width - extra)

    def _set_status(self, key: str, text: str, tone: str = "muted") -> None:
        self._status_state[key] = (text, tone)
        label = getattr(self, f"{key}_status", None)
        if label is None:
            return
        try:
            label.configure(
                text=text,
                text_color=self.c[TONE_KEYS.get(tone, "text_muted")],
            )
        except Exception:
            pass

    def _restore_status_labels(self) -> None:
        for key, (text, tone) in self._status_state.items():
            label = getattr(self, f"{key}_status", None)
            if label is None:
                continue
            try:
                label.configure(
                    text=text,
                    text_color=self.c[TONE_KEYS.get(tone, "text_muted")],
                )
            except Exception:
                pass

    def _note(self, parent: object, text: str, *, mono: bool = False) -> ctk.CTkLabel:
        label = ctk.CTkLabel(
            parent,
            text=text,
            font=mono_font(9) if mono else font(10),
            text_color=self.c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=self._wrap_width(),
        )
        self._track(label, 120)
        return label

    def _status_label(self, parent: object, key: str) -> ctk.CTkLabel:
        label = ctk.CTkLabel(
            parent,
            text=self._status_state.get(key, ("", "muted"))[0],
            font=mono_font(9),
            text_color=self.c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=self._wrap_width(),
        )
        self._track(label, 120)
        return label

    def _entry(
        self,
        parent: object,
        variable: tk.StringVar,
        *,
        width: int = 120,
        placeholder: str = "",
    ) -> ctk.CTkEntry:
        return ctk.CTkEntry(
            parent,
            textvariable=variable,
            width=width,
            height=32,
            corner_radius=4,
            border_width=1,
            border_color=self.c["input_border"],
            fg_color=self.c["input_bg"],
            text_color=self.c["text"],
            placeholder_text=placeholder,
            font=font(11),
        )

    def _textbox(self, parent: object, height: int) -> ctk.CTkTextbox:
        box = ctk.CTkTextbox(
            parent,
            height=height,
            corner_radius=4,
            border_width=1,
            border_color=self.c["input_border"],
            fg_color=self.c["input_bg"],
            text_color=self.c["text"],
            scrollbar_button_color=self.c["rule"],
            scrollbar_button_hover_color=self.c["border_strong"],
            font=mono_font(10),
            wrap="none",
        )
        return box

    def _clear_dynamic(self, frame: ctk.CTkFrame) -> None:
        self._prune_tracking()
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

    def _placeholder(self, frame: ctk.CTkFrame, text: str) -> None:
        label = ctk.CTkLabel(
            frame,
            text=text,
            font=font(10),
            text_color=self.c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=self._wrap_width(),
        )
        label.pack(fill="x", pady=(4, 2))
        self._track(label, 120)

    def _button_row(self, parent: object) -> ctk.CTkFrame:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=(6, 2))
        return row
