"""Small reusable widgets that carry the shared visual language.

The app is composed as an open editorial workspace: sections sit directly on
the page canvas, grouped by spacing, alignment and a few hairline rules. Filled
surfaces are reserved for inputs, menus, terminals and genuinely separate
overlay content.
"""

from __future__ import annotations

import gc
from typing import Callable, Mapping

import customtkinter as ctk

from .theme import (
    FONT_MONO,
    RADIUS_CONTROL,
    active_style,
    display_font,
    font,
    mono_font,
)


def glass_frame(
    parent: object,
    c: Mapping[str, str],
    radius: int,
    *,
    fg: str = "panel",
    border: str = "card_border",
    **kwargs: object,
) -> ctk.CTkFrame:
    """Return a rounded glass surface with a one-pixel rim (not packed yet)."""
    return ctk.CTkFrame(
        parent,
        fg_color=c[fg],
        corner_radius=radius,
        border_width=1,
        border_color=c.get(border, c["rule"]),
        **kwargs,
    )


def panel(
    parent: object,
    c: Mapping[str, str],
    *,
    top_pad: int = 12,
    bottom_pad: int = 0,
    side_pad: int = 28,
    inner_x: int = 0,
    inner_y: tuple[int, int] = (12, 14),
) -> tuple[ctk.CTkFrame, ctk.CTkFrame]:
    """Return a full-width section.

    Classic draws a flat section that sits directly on the page canvas. The
    liquid-glass looks draw a rounded glass card with a hairline rim and a
    soft top highlight.
    """
    _ = inner_x  # retained for call compatibility; flat sections align to the page margin
    style = active_style()
    if style.get("cards"):
        pad = int(style.get("card_pad_x", 18) or 18)
        radius = int(style.get("radius_card", 16) or 16)
        section = glass_frame(parent, c, radius)
        section.pack(fill="x", padx=side_pad, pady=(top_pad, bottom_pad))
        inner = ctk.CTkFrame(section, fg_color="transparent")
        inner.pack(fill="x", padx=pad, pady=inner_y)
        highlight = ctk.CTkFrame(
            inner,
            height=1,
            fg_color=c.get("card_highlight", c["panel_alt"]),
            corner_radius=0,
        )
        highlight.pack(fill="x", pady=(0, max(2, int(inner_y[0]) - 4)))
        return section, inner
    section = ctk.CTkFrame(parent, fg_color="transparent", corner_radius=0)
    section.pack(fill="x", padx=side_pad, pady=(top_pad, bottom_pad))
    inner = ctk.CTkFrame(section, fg_color="transparent")
    inner.pack(fill="x", pady=inner_y)
    return section, inner


def hairline(
    parent: object,
    c: Mapping[str, str],
    *,
    soft: bool = True,
    pady: int | tuple[int, int] = 0,
) -> ctk.CTkFrame:
    """A one-pixel divider. Use sparingly to separate distinct groups."""
    line = ctk.CTkFrame(
        parent,
        height=1,
        fg_color=c["rule_soft"] if soft else c["rule"],
        corner_radius=0,
    )
    line.pack(fill="x", pady=pady)
    return line


_HEADING_ACRONYMS = {"URL", "URLS", "API", "CSV", "ID", "HTTP", "HTTPS", "FFM"}


def heading_text(label: str) -> str:
    """Convert an uppercase section label to title case while keeping acronyms."""
    words: list[str] = []
    for word in label.strip().split():
        core = word.strip("()")
        if core.upper() in _HEADING_ACRONYMS:
            words.append(word.upper())
        else:
            words.append(word[:1].upper() + word[1:].lower() if word else word)
    return " ".join(words)


def section_header(
    parent: object,
    c: Mapping[str, str],
    title: str,
    subtitle: str = "",
    *,
    wrap: int = 860,
) -> tuple[ctk.CTkFrame, ctk.CTkLabel | None]:
    """Draw a typography-led section heading.

    Titles such as ``"01 / LINK INPUT"`` render the index as a small mono
    marker and the label as a display-face heading in sentence case.
    """
    header = ctk.CTkFrame(parent, fg_color="transparent")
    header.pack(fill="x")
    if " / " in title:
        index, label = title.split(" / ", 1)
        ctk.CTkLabel(
            header,
            text=index.strip(),
            font=mono_font(9, weight="bold"),
            text_color=c["accent_text"],
            anchor="w",
        ).pack(side="left", padx=(0, 5), anchor="s", pady=(0, 3))
        heading = heading_text(label)
    else:
        heading = heading_text(title)
    ctk.CTkLabel(
        header,
        text=heading,
        font=display_font(16, weight="bold"),
        text_color=c["text"],
        anchor="w",
    ).pack(side="left", anchor="s")
    sub_label = None
    if subtitle:
        sub_label = ctk.CTkLabel(
            parent,
            text=subtitle,
            font=font(10),
            text_color=c["text_muted"],
            anchor="w",
            justify="left",
            wraplength=max(280, wrap),
        )
        sub_label.pack(fill="x", pady=(3, 8))
    return header, sub_label


def primary_button(
    parent: object,
    c: Mapping[str, str],
    text: str,
    command: Callable[[], None],
    *,
    width: int = 132,
    height: int = 34,
) -> ctk.CTkButton:
    style = active_style()
    radius = int(style.get("radius_control", RADIUS_CONTROL) or RADIUS_CONTROL)
    return ctk.CTkButton(
        parent,
        text=text,
        width=width,
        height=height,
        corner_radius=radius,
        border_width=0,
        fg_color=c["accent"],
        hover_color=c["accent_hover"],
        text_color=c["on_accent"],
        text_color_disabled=c["text_dim"],
        font=font(11, weight="bold"),
        command=command,
    )


def secondary_button(
    parent: object,
    c: Mapping[str, str],
    text: str,
    command: Callable[[], None],
    *,
    width: int = 112,
    height: int = 32,
) -> ctk.CTkButton:
    style = active_style()
    glass = bool(style.get("cards"))
    radius = int(style.get("radius_control", RADIUS_CONTROL) or RADIUS_CONTROL)
    return ctk.CTkButton(
        parent,
        text=text,
        width=width,
        height=height,
        corner_radius=radius,
        border_width=1,
        border_color=c.get("card_border", c["rule"]) if glass else c["rule"],
        fg_color=c["panel_alt"] if glass else "transparent",
        hover_color=c["accent_soft"] if glass else c["panel_alt"],
        text_color=c["text"],
        text_color_disabled=c["text_dim"],
        font=font(10, weight="bold"),
        command=command,
    )


def tag(
    parent: object,
    c: Mapping[str, str],
    text: str,
    tone: str = "neutral",
    *,
    width: int = 0,
    height: int = 20,
) -> ctk.CTkLabel:
    """Compact uppercase mono status label without a boxed background."""
    _bg, fg = tag_colors(c, tone)
    options: dict[str, object] = {
        "text": text.upper(),
        "font": ctk.CTkFont(family=FONT_MONO, size=9, weight="bold"),
        "text_color": fg,
        "fg_color": "transparent",
        "corner_radius": 0,
        "height": height,
    }
    if width:
        options["width"] = width
    return ctk.CTkLabel(parent, **options)


def tag_colors(c: Mapping[str, str], tone: str) -> tuple[str, str]:
    tones = {
        "accent": ("transparent", c["accent_text"]),
        "success": ("transparent", c["success"]),
        "warning": ("transparent", c["warning"]),
        "error": ("transparent", c["error"]),
        "info": ("transparent", c["info"]),
        "neutral": ("transparent", c["text_muted"]),
    }
    return tones.get(tone, tones["neutral"])


def style_tag(widget: ctk.CTkLabel, c: Mapping[str, str], text: str, tone: str = "neutral") -> None:
    _bg, fg = tag_colors(c, tone)
    try:
        widget.configure(text=text.upper(), fg_color="transparent", text_color=fg)
    except Exception:
        pass


def empty_art(canvas: object, c: Mapping[str, str], x: float, y: float, size: float) -> None:
    """Draw a light technical reticle for empty states."""
    cx, cy = x + size / 2, y + size / 2
    outer = size * 0.34
    canvas.create_oval(cx - outer, cy - outer, cx + outer, cy + outer, outline=c["rule"], width=1)
    canvas.create_oval(
        cx - size * 0.12, cy - size * 0.12, cx + size * 0.12, cy + size * 0.12,
        outline=c["text_dim"], width=1,
    )
    canvas.create_oval(
        cx - size * 0.045, cy - size * 0.045, cx + size * 0.045, cy + size * 0.045,
        fill=c["accent"], outline=c["accent"],
    )
    for x1, y1, x2, y2 in (
        (cx - outer - 5, cy, cx - outer + 4, cy),
        (cx + outer - 4, cy, cx + outer + 5, cy),
        (cx, cy - outer - 5, cx, cy - outer + 4),
        (cx, cy + outer - 4, cx, cy + outer + 5),
    ):
        canvas.create_line(x1, y1, x2, y2, fill=c["rule"], width=1)


class ChangeGuard:
    """Remember the state last drawn and skip redraws when it did not change.

    Panels build a small signature tuple of everything that affects a drawing
    (size, palette, values) and call ``changed(signature)`` before they clear
    and redraw it. ``reset()`` forces the next call to report a change.
    """

    __slots__ = ("_state",)

    def __init__(self) -> None:
        self._state: object = None

    def changed(self, state: object, *, force: bool = False) -> bool:
        """Return True and remember *state* when it differs from the last state."""
        if not force and state == self._state:
            return False
        self._state = state
        return True

    def reset(self) -> None:
        """Forget the last state so the next check reports a change."""
        self._state = None


def collect_tk_garbage() -> None:
    """Finalize discarded Tk variables on the calling (UI) thread.

    CustomTkinter widgets and their Tk variables can stay in reference cycles
    after a page, row or report rebuild. If cyclic garbage collection later
    runs on a worker thread (the queue worker, for example), Tk variable
    finalizers call Tcl off the main thread and can block that worker. A sweep
    right after a rebuild keeps those finalizers on the UI thread.
    """
    gc.collect()
