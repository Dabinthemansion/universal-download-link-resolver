"""Queue tab rows: filters, row layout, live updates and drag reordering.

``QueuePanelRowsMixin`` builds and updates the queue rows, resolves the row
actions and handles drag-and-drop reordering. It is mixed into
``queue_panel.QueuePanel``.
"""

from __future__ import annotations

import tkinter as tk
from typing import Callable

import customtkinter as ctk

from .download_managers import manager_display_name
from .download_managers.rules import (
    DEFAULT_QUEUE_MANAGER,
    manager_supports_queue_pause,
)
from .queue_display import (
    DISPLAY_FONT,
    LABEL_TO_MANAGER,
    MANAGER_TO_LABEL,
    MONO_FONT,
    STATUS_TONES,
    UI_FONT,
    bar_color_key,
    bar_fraction,
    detail_for,
    drag_target_index,
    filter_items,
    percent_text,
    rail_color_key,
    speed_text,
)
from .queue_models import MANAGER_ORDER, PRIORITY_ORDER, QueueItem, QueueView, format_size
from .ui_kit import collect_tk_garbage


class QueuePanelRowsMixin:
    """Build and update queue rows, row actions and drag reordering."""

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
            can_pause = manager_supports_queue_pause(item.manager_id)
            if can_pause and item.tracking:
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
        return filter_items(items, self._search_text, self._filter_value)

    @staticmethod
    def _row_signature_for(item: QueueItem) -> tuple[object, ...]:
        """Fields that need a new row widget when they change.

        ``status_detail`` is left out: while a download runs it carries the
        live percent ("Downloading · 42%") and changes many times a second.
        The detail line and the other live values are updated in place by
        ``_update_row_dynamic``, so a rebuild is only needed for layout or
        action changes.
        """
        return (
            item.id,
            item.name,
            item.status,
            item.manager_id,
            item.priority,
            item.tracking,
            item.error,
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

        rail_key = rail_color_key(item.status)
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
        manager_var = tk.StringVar(
            value=MANAGER_TO_LABEL.get(
                item.manager_id, MANAGER_TO_LABEL[DEFAULT_QUEUE_MANAGER]
            )
        )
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

        detail_text, detail_tone = detail_for(item)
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
        return detail_for(item)

    def _update_row_dynamic(self, item: QueueItem) -> None:
        widgets = self._row_widgets.get(item.id)
        if not widgets:
            return
        c = self.c
        status = str(item.status or "")
        percent = item.progress_percent
        failed = status == "Failed"
        # Only touch widgets whose value changed. A CustomTkinter progress bar
        # redraws its canvas on every set() and colour configure, and label
        # configures cost a Tk call each, even for an unchanged value.
        cache = widgets.get("_cache")
        if not isinstance(cache, dict):
            cache = {}
            widgets["_cache"] = cache
        bar = widgets["bar"]
        fraction = bar_fraction(status, percent)
        if cache.get("bar") != fraction:
            cache["bar"] = fraction
            bar.set(fraction)
        if hasattr(bar, "configure"):
            bar_color = c[bar_color_key(status)]
            if cache.get("bar_color") != bar_color:
                cache["bar_color"] = bar_color
                bar.configure(progress_color=bar_color)
        pct = widgets["percent"]
        if failed:
            # A failed item is not finished: never show a full bar or 100%.
            pct_state = (percent_text(status, percent), c["error_fg"])
        else:
            # Round down so an item that is not completed never shows 100%.
            pct_state = (percent_text(status, percent), c["ink"])
        if cache.get("pct") != pct_state:
            cache["pct"] = pct_state
            pct.configure(text=pct_state[0], text_color=pct_state[1])
        speed_value = speed_text(item)
        if cache.get("speed") != speed_value:
            cache["speed"] = speed_value
            widgets["speed"].configure(text=speed_value)
        detail_text, detail_tone = detail_for(item)
        detail = widgets["detail"]
        if cache.get("detail") != detail_text:
            cache["detail"] = detail_text
            detail.configure(text=detail_text, text_color=c[detail_tone])

    # ------------------------------------------------------------ row events
    def _on_row_manager_changed(self, item_id: str, choice: str) -> None:
        manager_id = LABEL_TO_MANAGER.get(choice, DEFAULT_QUEUE_MANAGER)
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
        # Insertion index in the list after the dragged item is removed.
        final_index = drag_target_index(ids, dragged, target_id, below)
        if final_index is None:
            return "break"
        self.engine.move_item(dragged, final_index)
        self._row_signature = None
        self.poll(force=True)
        return "break"
