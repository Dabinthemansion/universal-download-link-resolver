"""Queue tab widget factories: cards, headings, buttons, menus and fields.

``QueuePanelWidgetsMixin`` builds the small themed controls used by the Queue
panel. It is mixed into ``queue_panel.QueuePanel``.
"""

from __future__ import annotations

import tkinter as tk
from typing import Callable

import customtkinter as ctk

from .queue_display import DISPLAY_FONT, MONO_FONT, UI_FONT
from .theme import RADIUS_CONTROL
from .ui_kit import heading_text


class QueuePanelWidgetsMixin:
    """Create the small themed controls used by the Queue panel."""

    def _card(self, *, top_pad: int = 12, bottom_pad: int = 0) -> tuple[ctk.CTkFrame, ctk.CTkFrame]:
        c = self.c
        _ = c
        card = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)
        card.pack(fill="x", padx=28, pady=(top_pad, bottom_pad))
        inner = ctk.CTkFrame(card, fg_color="transparent")
        inner.pack(fill="x", pady=(8, 10))
        return card, inner

    def _section_header(
        self, parent: object, title: str, subtitle: str = ""
    ) -> tuple[ctk.CTkFrame, ctk.CTkLabel | None]:
        c = self.c
        header = ctk.CTkFrame(parent, fg_color="transparent")
        header.pack(fill="x")
        if " / " in title:
            index, label = title.split(" / ", 1)
            ctk.CTkLabel(
                header,
                text=index.strip(),
                font=ctk.CTkFont(family=MONO_FONT, size=9, weight="bold"),
                text_color=c["accent_text"],
                anchor="w",
            ).pack(side="left", padx=(0, 5), anchor="s", pady=(0, 3))
            ctk.CTkLabel(
                header,
                text=heading_text(label),
                font=ctk.CTkFont(family=DISPLAY_FONT, size=16, weight="bold"),
                text_color=c["ink"],
                anchor="w",
            ).pack(side="left", anchor="s")
        else:
            ctk.CTkLabel(
                header,
                text=heading_text(title),
                font=ctk.CTkFont(family=DISPLAY_FONT, size=16, weight="bold"),
                text_color=c["ink"],
                anchor="w",
            ).pack(side="left", anchor="s")
        sub_label = None
        if subtitle:
            sub_label = ctk.CTkLabel(
                parent,
                text=subtitle,
                font=ctk.CTkFont(family=UI_FONT, size=10),
                text_color=c["muted"],
                anchor="w",
                justify="left",
                wraplength=max(300, self._width - 130),
            )
            sub_label.pack(fill="x", pady=(3, 9))
            self._wrap_labels.append(sub_label)
        return header, sub_label

    def _primary_button(
        self, parent: object, text: str, command: Callable[[], None], *, width: int = 130, height: int = 34
    ) -> ctk.CTkButton:
        c = self.c
        return ctk.CTkButton(
            parent,
            text=text,
            width=width,
            height=height,
            corner_radius=RADIUS_CONTROL,
            border_width=0,
            fg_color=c["accent"],
            hover_color=c["accent_hover"],
            text_color=c["accent_fg"],
            text_color_disabled=c["muted"],
            font=ctk.CTkFont(family=UI_FONT, size=11, weight="bold"),
            command=command,
        )

    def _secondary_button(
        self, parent: object, text: str, command: Callable[[], None], *, width: int = 112, height: int = 34
    ) -> ctk.CTkButton:
        c = self.c
        return ctk.CTkButton(
            parent,
            text=text,
            width=width,
            height=height,
            corner_radius=RADIUS_CONTROL,
            border_width=1,
            border_color=c["rule"],
            fg_color="transparent",
            hover_color=c["panel_alt"],
            text_color=c["ink"],
            text_color_disabled=c["muted"],
            font=ctk.CTkFont(family=UI_FONT, size=10, weight="bold"),
            command=command,
        )

    def _mini_button(
        self,
        parent: object,
        text: str,
        command: Callable[[], None],
        *,
        primary: bool = False,
        tone: str = "normal",
        width: int = 68,
    ) -> ctk.CTkButton:
        c = self.c
        fg = c["accent"] if primary else "transparent"
        hover = c["accent_hover"] if primary else c["panel_alt"]
        fg_text = c["accent_fg"] if primary else c["ink"]
        border = c["accent"] if primary else c["bg"]
        if tone == "danger":
            fg = "transparent"
            hover = c["error_bg"]
            fg_text = c["error_fg"]
            border = c["bg"]
        return ctk.CTkButton(
            parent,
            text=text,
            width=width,
            height=26,
            corner_radius=3,
            border_width=0,
            border_color=border,
            fg_color=fg,
            hover_color=hover,
            text_color=fg_text,
            text_color_disabled=c["muted"],
            font=ctk.CTkFont(family=UI_FONT, size=9, weight="bold"),
            command=command,
        )

    def _option_menu(
        self,
        parent: object,
        variable: tk.StringVar,
        values: list[str] | tuple[str, ...],
        command: Callable[[str], None],
        *,
        width: int = 130,
        height: int = 30,
        font_size: int = 11,
        surface: str = "card",
    ) -> ctk.CTkOptionMenu:
        c = self.c
        return ctk.CTkOptionMenu(
            parent,
            values=list(values),
            variable=variable,
            command=command,
            width=width,
            height=height,
            corner_radius=4,
            fg_color=c["bg"] if surface == "row" else c["panel_alt"],
            button_color=c["bg"] if surface == "row" else c["menu_button"],
            button_hover_color=c["panel_alt"] if surface == "row" else c["menu_hover"],
            text_color=c["ink"],
            text_color_disabled=c["muted"],
            dropdown_fg_color=c["dropdown"],
            dropdown_hover_color=c["dropdown_hover"],
            dropdown_text_color=c["ink"],
            font=ctk.CTkFont(family=UI_FONT, size=font_size),
            dropdown_font=ctk.CTkFont(family=UI_FONT, size=font_size),
            dynamic_resizing=False,
        )

    def _checkbox(
        self,
        parent: object,
        text: str,
        variable: tk.BooleanVar,
        command: Callable[[], None],
        *,
        font_size: int = 12,
    ) -> ctk.CTkCheckBox:
        c = self.c
        return ctk.CTkCheckBox(
            parent,
            text=text,
            variable=variable,
            onvalue=True,
            offvalue=False,
            command=command,
            checkbox_width=18,
            checkbox_height=18,
            corner_radius=3,
            border_width=2,
            border_color=c["placeholder"],
            fg_color=c["accent"],
            hover_color=c["accent_hover"],
            checkmark_color=c["on_accent"],
            text_color=c["ink"],
            font=ctk.CTkFont(family=UI_FONT, size=font_size),
        )

    def _entry(
        self,
        parent: object,
        variable: tk.StringVar,
        *,
        placeholder: str = "",
        height: int = 34,
    ) -> ctk.CTkEntry:
        c = self.c
        return ctk.CTkEntry(
            parent,
            textvariable=variable,
            placeholder_text=placeholder,
            height=height,
            corner_radius=4,
            border_width=1,
            border_color=c["input_border"],
            fg_color=c["input"],
            text_color=c["ink"],
            placeholder_text_color=c["placeholder"],
            font=ctk.CTkFont(family=UI_FONT, size=12),
        )
