"""Bandwidth Controller section of the Download Tools page."""

from __future__ import annotations

import logging
import re
import tkinter as tk

import customtkinter as ctk

from ..download_managers import get_manager, manager_display_name
from ..download_managers.rules import (
    manager_ids_for_speed_limit,
    manager_supports_speed_limit,
)
from ..queue_models import (
    MANAGER_ORDER,
    QueueError,
    SPEED_LIMIT_MAX_KIB,
    format_speed_limit_kib,
)
from ..theme import font
from ..ui_kit import primary_button, secondary_button, section_header
from .base import TONE_KEYS

log = logging.getLogger(__name__)


class BandwidthMixin:
    # 02 bandwidth -------------------------------------------------------------
    def _build_bandwidth_card(self) -> None:
        c = self.c
        speed_managers = [
            manager_display_name(manager_id)
            for manager_id in manager_ids_for_speed_limit()
        ]
        speed_names = ", ".join(speed_managers) or "no manager integration"
        _card, inner = self._panel()
        _header, sub = section_header(
            inner,
            c,
            "02 / BANDWIDTH CONTROLLER",
            "Enter limits in KiB/s; 0 means unlimited. Limits apply to downloads that start after "
            f"you save them. Speed limits are passed only to {speed_names}. The global "
            "limit is divided across active limited downloads when each one starts; running "
            "downloads keep the limit they started with.",
            wrap=self._wrap_width(100),
        )
        self._track(sub, 100)
        settings = self._engine().settings
        grid = ctk.CTkFrame(inner, fg_color="transparent")
        grid.pack(fill="x", pady=(8, 0))
        grid.grid_columnconfigure(1, weight=1)
        label_font = font(11)

        ctk.CTkLabel(
            grid,
            text="Global limit (KiB/s)",
            font=label_font,
            text_color=c["muted"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w", pady=4, padx=(0, 12))
        self._global_limit_var = tk.StringVar(
            value=str(int(getattr(settings, "global_speed_limit_kib", 0) or 0))
        )
        self._global_limit_entry = self._entry(
            grid, self._global_limit_var, width=110, placeholder="0"
        )
        self._global_limit_entry.grid(row=0, column=1, sticky="w", pady=4)
        self._global_note = ctk.CTkLabel(
            grid,
            text="Share of the global limit is recalculated for each new limited download.",
            font=font(10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=self._wrap_width(190),
        )
        self._global_note.grid(row=0, column=2, sticky="w", padx=(14, 0), pady=4)
        self._track(self._global_note, 190)

        manager_limits = dict(getattr(settings, "manager_speed_limits_kib", {}) or {})
        row_index = 1
        for manager_id in MANAGER_ORDER:
            name = manager_display_name(manager_id)
            ctk.CTkLabel(
                grid,
                text=f"{name} limit (KiB/s)",
                font=label_font,
                text_color=c["muted"],
                anchor="w",
                justify="left",
                wraplength=220,
            ).grid(row=row_index, column=0, sticky="w", pady=4, padx=(0, 12))
            capabilities = get_manager(manager_id).capabilities
            if manager_supports_speed_limit(manager_id):
                variable = tk.StringVar(value=str(int(manager_limits.get(manager_id, 0) or 0)))
                entry = self._entry(grid, variable, width=110, placeholder="0")
                entry.grid(row=row_index, column=1, sticky="w", pady=4)
                self._speed_vars[manager_id] = variable
                note_text = (
                    f"Enforced by {name} when this download starts; capped by the global share."
                    if capabilities.live_verified
                    else f"Passed to {name} when this download starts; capped by the global share."
                )
                note = ctk.CTkLabel(
                    grid,
                    text=note_text,
                    font=font(10),
                    text_color=c["text_muted"],
                    anchor="w",
                    justify="left",
                    wraplength=self._wrap_width(190),
                )
                note.grid(row=row_index, column=2, sticky="w", padx=(14, 0), pady=4)
                self._track(note, 190)
            else:
                ctk.CTkLabel(
                    grid,
                    text="Not supported by this manager integration; no limit is sent.",
                    font=font(10),
                    text_color=c["text_dim"],
                    anchor="w",
                    justify="left",
                    wraplength=360,
                ).grid(row=row_index, column=1, columnspan=2, sticky="w", pady=4)
            row_index += 1

        self._speed_summary = self._note(inner, "")
        self._speed_summary.pack(fill="x", pady=(6, 0))
        row = self._button_row(inner)
        primary_button(row, c, "Apply limits", self._on_apply_speed, width=118, height=32).pack(
            side="left"
        )
        secondary_button(
            row, c, "Set all unlimited", self._on_unlimited_speed, width=140, height=32
        ).pack(side="left", padx=(8, 0))
        self.speed_status = self._status_label(inner, "speed")
        self.speed_status.pack(fill="x", pady=(2, 0))

    def _refresh_speed_summary(self) -> None:
        label = getattr(self, "_speed_summary", None)
        if label is None:
            return
        try:
            settings = self._engine().settings
            global_text = format_speed_limit_kib(getattr(settings, "global_speed_limit_kib", 0))
            manager_limits = dict(getattr(settings, "manager_speed_limits_kib", {}) or {})
            parts = [
                f"{manager_display_name(mid)} {format_speed_limit_kib(manager_limits.get(mid, 0))}"
                for mid in manager_ids_for_speed_limit()
            ]
            if parts:
                text = f"Saved limits: global {global_text} · " + " · ".join(parts) + "."
            else:
                text = "Saved limits: no manager integration supports speed limits."
            label.configure(text=text, text_color=self.c["text_muted"])
        except Exception:
            log.debug("Speed limit summary could not be read", exc_info=True)

    def _read_limit_value(self, raw: str, label: str) -> tuple[int | None, str]:
        text = str(raw or "").strip()
        if not text:
            return 0, ""
        if not re.fullmatch(r"\d+", text):
            return None, f"{label}: enter a whole number of KiB/s (0 for unlimited)."
        value = int(text)
        if value > SPEED_LIMIT_MAX_KIB:
            return None, f"{label}: the maximum limit is {SPEED_LIMIT_MAX_KIB} KiB/s."
        return value, ""

    def _on_apply_speed(self) -> None:
        if self._global_limit_var is None:
            return
        global_value, error = self._read_limit_value(
            self._global_limit_var.get(), "Global limit"
        )
        if error:
            self._set_status("speed", error, "error")
            return
        limits: dict[str, int] = {}
        for manager_id, variable in self._speed_vars.items():
            raw = variable.get()
            value, error = self._read_limit_value(raw, manager_display_name(manager_id))
            if error:
                self._set_status("speed", error, "error")
                return
            limits[manager_id] = int(value or 0)
        try:
            existing = dict(getattr(self._engine().settings, "manager_speed_limits_kib", {}) or {})
        except Exception:
            existing = {}
        for manager_id, value in existing.items():
            if manager_id not in limits:
                limits[manager_id] = value
        try:
            self._engine().update_settings(
                {"global_speed_limit_kib": int(global_value or 0), "manager_speed_limits_kib": limits}
            )
        except QueueError as exc:
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            self._set_status("speed", message, "error")
            return
        except Exception:
            log.exception("Speed limit settings could not be saved")
            self._set_status("speed", "The speed limits could not be saved.", "error")
            return
        self._refresh_speed_summary()
        self._set_status(
            "speed",
            "Limits saved. New downloads use these limits; running downloads keep the limit they started with.",
            "ok",
        )

    def _on_unlimited_speed(self) -> None:
        if self._global_limit_var is not None:
            self._global_limit_var.set("0")
        for variable in self._speed_vars.values():
            try:
                variable.set("0")
            except Exception:
                pass
        self._on_apply_speed()
