"""Shared visual system for Universal Download Link Resolver.

The app uses one design language across every screen: graphite and warm paper
neutrals, a restrained signal accent, Bahnschrift display type, Segoe UI body
text and Consolas data readouts. All colours come from this module so light,
dark and accent changes stay consistent.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import customtkinter as ctk

log = logging.getLogger(__name__)

# Typography -----------------------------------------------------------------
FONT_UI = "Segoe UI"
FONT_DISPLAY = "Bahnschrift"
FONT_MONO = "Consolas"

# Spacing and geometry -------------------------------------------------------
SPACE = {"xs": 4, "sm": 8, "md": 12, "lg": 16, "xl": 22, "xxl": 28}
RADIUS_PANEL = 5
RADIUS_CONTROL = 4
RADIUS_SMALL = 2

# Accent presets -------------------------------------------------------------
ACCENTS: dict[str, dict[str, object]] = {
    "ember": {
        "label": "Ember",
        "note": "Burnt orange. The default signal colour.",
        "light": {
            "accent": "#D9541A",
            "accent_hover": "#BD4512",
            "accent_soft": "#F8E6DA",
            "accent_border": "#E9BCA3",
            "accent_text": "#9D3B0E",
            "on_accent": "#FFF9F4",
            "selection": "#F3D3C1",
        },
        "dark": {
            "accent": "#FF6B2C",
            "accent_hover": "#FF8350",
            "accent_soft": "#2B1B12",
            "accent_border": "#64371F",
            "accent_text": "#FF9B6D",
            "on_accent": "#1A0C05",
            "selection": "#3A2418",
        },
    },
    "tide": {
        "label": "Tide",
        "note": "Instrument cyan. Cool and precise.",
        "light": {
            "accent": "#0B7A89",
            "accent_hover": "#086572",
            "accent_soft": "#DCEFF1",
            "accent_border": "#A8D3D8",
            "accent_text": "#0B5C67",
            "on_accent": "#F6FDFE",
            "selection": "#C6E5E9",
        },
        "dark": {
            "accent": "#3BC0D3",
            "accent_hover": "#5CD2E2",
            "accent_soft": "#0F2A30",
            "accent_border": "#1F515C",
            "accent_text": "#88DEEA",
            "on_accent": "#05171A",
            "selection": "#173A42",
        },
    },
    "cobalt": {
        "label": "Cobalt",
        "note": "Technical blue. Quiet and familiar.",
        "light": {
            "accent": "#2F58C7",
            "accent_hover": "#2447A9",
            "accent_soft": "#E1E8F7",
            "accent_border": "#B6C5EB",
            "accent_text": "#23439A",
            "on_accent": "#F8FAFF",
            "selection": "#C9D6F4",
        },
        "dark": {
            "accent": "#6E97FF",
            "accent_hover": "#8BAEFF",
            "accent_soft": "#16233F",
            "accent_border": "#2F487C",
            "accent_text": "#A5BDFF",
            "on_accent": "#081124",
            "selection": "#23355F",
        },
    },
    "moss": {
        "label": "Moss",
        "note": "Muted green. Calm and low-glare.",
        "light": {
            "accent": "#4B7A30",
            "accent_hover": "#3B6325",
            "accent_soft": "#E5EEDD",
            "accent_border": "#BCD3AC",
            "accent_text": "#355D24",
            "on_accent": "#FAFFF7",
            "selection": "#CFE0C3",
        },
        "dark": {
            "accent": "#8BCB63",
            "accent_hover": "#A6DB84",
            "accent_soft": "#1B2A15",
            "accent_border": "#3B5A2B",
            "accent_text": "#B0DF90",
            "on_accent": "#0B1506",
            "selection": "#283D20",
        },
    },
}
ACCENT_ORDER = ("ember", "tide", "cobalt", "moss")

_BASE_LIGHT: dict[str, str] = {
    "bg": "#EFEBE3",
    "wash": "#F4F1E9",
    "sidebar": "#E7E2D7",
    "topbar": "#F4F1E9",
    "panel": "#F8F6F1",
    "panel_alt": "#F2EEE6",
    "inset": "#EAE6DC",
    "rule": "#D7D1C5",
    "rule_soft": "#E3DED4",
    "border": "#D7D1C5",
    "border_strong": "#B5AEA0",
    "text": "#1B2025",
    "text_muted": "#5B646D",
    "text_dim": "#646C74",
    "accent_soft": "#F8E6DA",
    "accent_border": "#E9BCA3",
    "accent_text": "#9D3B0E",
    "on_accent": "#FFF9F4",
    "cyan": "#147D8D",
    "info": "#2D6BA3",
    "info_bg": "#E5EEF6",
    "info_border": "#B7CFE4",
    "success": "#1B7C56",
    "success_bg": "#E3F2EA",
    "success_border": "#ADD7C2",
    "warning": "#906000",
    "warning_bg": "#FAF0D8",
    "warning_border": "#E4CC93",
    "error": "#B33A2E",
    "error_bg": "#F9E4E0",
    "error_border": "#E4B4AC",
    "track": "#DCD7CC",
    "input_bg": "#F8F6F1",
    "input_border": "#C9C2B5",
    "placeholder": "#979C9C",
    "scroll": "#C1BAAC",
    "scroll_hover": "#A59E90",
    "chart_grid": "#E2DDD3",
    "chart_axis": "#B9B2A5",
    "terminal_bg": "#1B2027",
    "terminal_text": "#E4E0D7",
    "terminal_dim": "#8F9AA4",
    "selection": "#F3D3C1",
    "mgr_fdm": "#C8521C",
    "mgr_idm": "#1F8A62",
    "mgr_aria2": "#A36A0B",
    "mgr_jdownloader": "#3466B3",
    "mgr_motrix": "#11798A",
    "mgr_rayburst": "#7C3AED",
    "mgr_abdm": "#BE123C",
    "mgr_gopeed": "#0E7490",
    "mgr_brisk": "#C2410C",
    "mgr_plexo": "#6D28D9",
    "mgr_xdm": "#0369A1",
    "mgr_aria2next": "#A16207",
    "mgr_varia": "#15803D",
    "mgr_surge": "#B91C1C",
    "mgr_cyberdrop": "#4338CA",
    "mgr_downthemall": "#475569",
}

_BASE_DARK: dict[str, str] = {
    "bg": "#0B0E12",
    "wash": "#11161C",
    "sidebar": "#0E1217",
    "topbar": "#11161C",
    "panel": "#151B22",
    "panel_alt": "#1A2129",
    "inset": "#0F1419",
    "rule": "#222A33",
    "rule_soft": "#181F26",
    "border": "#242D37",
    "border_strong": "#3B4653",
    "text": "#F3EFE7",
    "text_muted": "#98A2AC",
    "text_dim": "#7E8994",
    "accent_soft": "#2B1B12",
    "accent_border": "#64371F",
    "accent_text": "#FF9B6D",
    "on_accent": "#1A0C05",
    "cyan": "#56C2D3",
    "info": "#7EB5F2",
    "info_bg": "#142230",
    "info_border": "#2A4664",
    "success": "#5BD39A",
    "success_bg": "#11281E",
    "success_border": "#23513D",
    "warning": "#F0BE5C",
    "warning_bg": "#2C2312",
    "warning_border": "#59451F",
    "error": "#FF7C72",
    "error_bg": "#301A18",
    "error_border": "#63322E",
    "track": "#232B34",
    "input_bg": "#0E1217",
    "input_border": "#2D3742",
    "placeholder": "#64707B",
    "scroll": "#35404C",
    "scroll_hover": "#4B5867",
    "chart_grid": "#212931",
    "chart_axis": "#394450",
    "terminal_bg": "#080B0E",
    "terminal_text": "#E6E2D9",
    "terminal_dim": "#7D8994",
    "selection": "#3A2418",
    "mgr_fdm": "#FF7A3D",
    "mgr_idm": "#46BF8E",
    "mgr_aria2": "#E6AE48",
    "mgr_jdownloader": "#5F9FE8",
    "mgr_motrix": "#45BCCF",
    "mgr_rayburst": "#A78BFA",
    "mgr_abdm": "#FB7185",
    "mgr_gopeed": "#22D3EE",
    "mgr_brisk": "#FB923C",
    "mgr_plexo": "#C084FC",
    "mgr_xdm": "#38BDF8",
    "mgr_aria2next": "#FBBF24",
    "mgr_varia": "#4ADE80",
    "mgr_surge": "#F87171",
    "mgr_cyberdrop": "#818CF8",
    "mgr_downthemall": "#94A3B8",
}

# Legacy keys used by the queue and benchmark panels. Each alias points at the
# same colour as its canonical role, so recolouring is unambiguous.
_ALIASES = {
    "card": "panel",
    "sheet": "bg",
    "ink": "text",
    "muted": "text_muted",
    "soft": "panel_alt",
    "soft_border": "border",
    "input": "input_bg",
    "menu_bg": "panel_alt",
    "menu_button": "track",
    "menu_hover": "border_strong",
    "dropdown": "panel",
    "dropdown_hover": "accent_soft",
    "accent_fg": "on_accent",
    "success_fg": "success",
    "warning_fg": "warning",
    "error_fg": "error",
    "info_fg": "info",
    "paused_bg": "warning_bg",
    "paused_fg": "warning",
    "paused_border": "warning_border",
    "cancelled_bg": "panel_alt",
    "cancelled_fg": "text_muted",
    "cancelled_border": "border",
}

# Liquid-glass looks -----------------------------------------------------------
# Each look is a complete colour system plus a shell style. "classic" keeps the
# original Graphite & Ember theme and accent system.
LOOK_ORDER = ("ember", "aurora", "tide", "prism")

# Shell styles. A look picks one style; it controls the navigation layout,
# card corners and how much room glass cards take from a page.
_CLASSIC_STYLE: dict[str, object] = {
    "shell": "sidebar",
    "cards": False,
    "radius": 0,
    "radius_card": RADIUS_PANEL,
    "radius_control": RADIUS_CONTROL,
    "card_pad_x": 0,
    "nav_width": 226,
}
_STYLE_CARD: dict[str, object] = {
    "shell": "card",
    "cards": True,
    "radius": 22,
    "radius_card": 18,
    "radius_control": 12,
    "card_pad_x": 18,
    "nav_width": 232,
}
_STYLE_RAIL: dict[str, object] = {
    "shell": "rail",
    "cards": True,
    "radius": 24,
    "radius_card": 16,
    "radius_control": 12,
    "card_pad_x": 18,
    "nav_width": 108,
}
_STYLE_DOCK: dict[str, object] = {
    "shell": "dock",
    "cards": True,
    "radius": 20,
    "radius_card": 18,
    "radius_control": 14,
    "card_pad_x": 18,
    "nav_width": 0,
}

LOOKS: dict[str, dict[str, object]] = {
    "ember": {
        "label": "Liquid Ember",
        "note": "Warm light glass · ember glow",
        "mode": "light",
        "accent": "ember",
        "style": _STYLE_CARD,
        "palette": {
            "bg": "#F3E3D0",
            "wash": "#F8ECDE",
            "sidebar": "#FBF4EA",
            "topbar": "#F4E6D6",
            "panel": "#FDF8F1",
            "panel_alt": "#F6EBDD",
            "inset": "#EFE1D0",
            "rule": "#E6D2BE",
            "rule_soft": "#EFE0D0",
            "border": "#E6D2BE",
            "border_strong": "#C7AB92",
            "text": "#24150E",
            "text_muted": "#6C584C",
            "text_dim": "#8A776B",
            "accent": "#E9571B",
            "accent_hover": "#CF4812",
            "accent_soft": "#FBE2D0",
            "accent_border": "#F1C2A2",
            "accent_text": "#BD400E",
            "on_accent": "#FFF8F2",
            "cyan": "#0E7F88",
            "info": "#2B67A0",
            "info_bg": "#E8F0F9",
            "info_border": "#BCD2E8",
            "success": "#1C8155",
            "success_bg": "#E2F2E9",
            "success_border": "#B2DBC5",
            "warning": "#9E6608",
            "warning_bg": "#FAF0DA",
            "warning_border": "#E7D1A0",
            "error": "#B8382B",
            "error_bg": "#F9E3DE",
            "error_border": "#E6B5AC",
            "track": "#E5D0BC",
            "input_bg": "#FFFAF4",
            "input_border": "#D6BBA2",
            "placeholder": "#9B8576",
            "scroll": "#D2B79F",
            "scroll_hover": "#B6977D",
            "chart_grid": "#ECDACA",
            "chart_axis": "#C7AD94",
            "terminal_bg": "#241A14",
            "terminal_text": "#F6EEE6",
            "terminal_dim": "#B29C8D",
            "selection": "#F5D3BF",
            "mgr_fdm": "#E05A1E",
            "mgr_idm": "#1F8A62",
            "mgr_aria2": "#B0740C",
            "mgr_jdownloader": "#3466B3",
            "mgr_motrix": "#127E8C",
            "mgr_rayburst": "#7C3AED",
            "mgr_abdm": "#BE123C",
            "mgr_gopeed": "#0E7490",
            "mgr_brisk": "#C2410C",
            "mgr_plexo": "#6D28D9",
            "mgr_xdm": "#0369A1",
            "mgr_aria2next": "#A16207",
            "mgr_varia": "#15803D",
            "mgr_surge": "#B91C1C",
            "mgr_cyberdrop": "#4338CA",
            "mgr_downthemall": "#475569",
            "card_border": "#EAD7C4",
            "card_highlight": "#FFFFFF",
            "sidebar_border": "#F1E2D1",
            "pill_gloss": "#FF8B57",
        },
    },
    "aurora": {
        "label": "Aurora Deck",
        "note": "Dark glass deck · cyan aurora",
        "mode": "dark",
        "accent": "ember",
        "style": _STYLE_RAIL,
        "palette": {
            "bg": "#090D1A",
            "wash": "#0E1426",
            "sidebar": "#0E1524",
            "topbar": "#0B1020",
            "panel": "#141C30",
            "panel_alt": "#1B2540",
            "inset": "#0A1120",
            "rule": "#243150",
            "rule_soft": "#1A2640",
            "border": "#263354",
            "border_strong": "#3E4E74",
            "text": "#F2F6FC",
            "text_muted": "#9AAAC6",
            "text_dim": "#7587A8",
            "accent": "#FF7A38",
            "accent_hover": "#FF9159",
            "accent_soft": "#2F1C12",
            "accent_border": "#6B3B23",
            "accent_text": "#FFA474",
            "on_accent": "#1C0D05",
            "cyan": "#4FE3EC",
            "info": "#84B8FF",
            "info_bg": "#132442",
            "info_border": "#2C4B7C",
            "success": "#5CE0A4",
            "success_bg": "#0F2B21",
            "success_border": "#225545",
            "warning": "#F4C368",
            "warning_bg": "#2E2613",
            "warning_border": "#5C4A21",
            "error": "#FF8078",
            "error_bg": "#331B1B",
            "error_border": "#67332F",
            "track": "#222D47",
            "input_bg": "#0C1324",
            "input_border": "#2B3855",
            "placeholder": "#66799C",
            "scroll": "#33425F",
            "scroll_hover": "#4A5C84",
            "chart_grid": "#1F2C48",
            "chart_axis": "#38486A",
            "terminal_bg": "#05080F",
            "terminal_text": "#E8EEF8",
            "terminal_dim": "#7F91B0",
            "selection": "#33200F",
            "mgr_fdm": "#FF8A4C",
            "mgr_idm": "#46BF8E",
            "mgr_aria2": "#E6AE48",
            "mgr_jdownloader": "#5F9FE8",
            "mgr_motrix": "#45BCCF",
            "mgr_rayburst": "#A78BFA",
            "mgr_abdm": "#FB7185",
            "mgr_gopeed": "#22D3EE",
            "mgr_brisk": "#FB923C",
            "mgr_plexo": "#C084FC",
            "mgr_xdm": "#38BDF8",
            "mgr_aria2next": "#FBBF24",
            "mgr_varia": "#4ADE80",
            "mgr_surge": "#F87171",
            "mgr_cyberdrop": "#818CF8",
            "mgr_downthemall": "#94A3B8",
            "card_border": "#273A5E",
            "card_highlight": "#33496F",
            "sidebar_border": "#2C3F66",
            "pill_gloss": "#FFA97B",
        },
    },
    "tide": {
        "label": "Tide Glass",
        "note": "Pearl aqua glass · floating dock",
        "mode": "light",
        "accent": "tide",
        "style": _STYLE_DOCK,
        "palette": {
            "bg": "#E3EEF6",
            "wash": "#EDF5FB",
            "sidebar": "#F4FBFE",
            "topbar": "#E8F2F9",
            "panel": "#F8FCFE",
            "panel_alt": "#E9F4F9",
            "inset": "#DCEAF2",
            "rule": "#CEE0EB",
            "rule_soft": "#DFECF4",
            "border": "#CFE2ED",
            "border_strong": "#A6C2D2",
            "text": "#10303B",
            "text_muted": "#55727D",
            "text_dim": "#7F99A3",
            "accent": "#0E8796",
            "accent_hover": "#0A6E7B",
            "accent_soft": "#D5EFF2",
            "accent_border": "#9CD5DC",
            "accent_text": "#0A6470",
            "on_accent": "#F3FDFF",
            "cyan": "#129AA9",
            "info": "#2B6BA8",
            "info_bg": "#E2EEF8",
            "info_border": "#B4D0E8",
            "success": "#17845C",
            "success_bg": "#DFF3EA",
            "success_border": "#B0DBC7",
            "warning": "#9C6807",
            "warning_bg": "#FAF1DA",
            "warning_border": "#E6D3A1",
            "error": "#BF4138",
            "error_bg": "#FAE4E0",
            "error_border": "#E8BBB5",
            "track": "#D4E4ED",
            "input_bg": "#F9FDFF",
            "input_border": "#B9D3E0",
            "placeholder": "#8AA5B0",
            "scroll": "#B3CCDA",
            "scroll_hover": "#97B8C9",
            "chart_grid": "#D7E6EE",
            "chart_axis": "#ABC5D3",
            "terminal_bg": "#0E2B35",
            "terminal_text": "#E6F5F9",
            "terminal_dim": "#8EB0BC",
            "selection": "#C8E7EE",
            "mgr_fdm": "#D9692A",
            "mgr_idm": "#268F68",
            "mgr_aria2": "#BE8617",
            "mgr_jdownloader": "#4E86D8",
            "mgr_motrix": "#1B8FA3",
            "mgr_rayburst": "#7C3AED",
            "mgr_abdm": "#BE123C",
            "mgr_gopeed": "#0E7490",
            "mgr_brisk": "#C2410C",
            "mgr_plexo": "#6D28D9",
            "mgr_xdm": "#0369A1",
            "mgr_aria2next": "#A16207",
            "mgr_varia": "#15803D",
            "mgr_surge": "#B91C1C",
            "mgr_cyberdrop": "#4338CA",
            "mgr_downthemall": "#475569",
            "card_border": "#FFFFFF",
            "card_highlight": "#D9F1F6",
            "sidebar_border": "#FFFFFF",
            "pill_gloss": "#45B9C7",
        },
    },
    "prism": {
        "label": "Prism Command",
        "note": "Dark bento glass · cobalt prism",
        "mode": "dark",
        "accent": "cobalt",
        "style": {**_STYLE_CARD, "radius_card": 16},
        "palette": {
            "bg": "#070913",
            "wash": "#0C0F20",
            "sidebar": "#0E1226",
            "topbar": "#0A0D1B",
            "panel": "#141933",
            "panel_alt": "#1C2247",
            "inset": "#0A0E1E",
            "rule": "#262E58",
            "rule_soft": "#1B2246",
            "border": "#29325F",
            "border_strong": "#475385",
            "text": "#F3F5FF",
            "text_muted": "#9AA6CE",
            "text_dim": "#7481AC",
            "accent": "#5B7BFF",
            "accent_hover": "#7A96FF",
            "accent_soft": "#17214E",
            "accent_border": "#33458F",
            "accent_text": "#A9BCFF",
            "on_accent": "#FFFFFF",
            "cyan": "#4FD8F5",
            "info": "#9DB4FF",
            "info_bg": "#1A2352",
            "info_border": "#35458C",
            "success": "#59E0A6",
            "success_bg": "#0F2B23",
            "success_border": "#245647",
            "warning": "#F5C56A",
            "warning_bg": "#2D2614",
            "warning_border": "#5E4C24",
            "error": "#FF8188",
            "error_bg": "#331B23",
            "error_border": "#6A3341",
            "track": "#232B54",
            "input_bg": "#0B0F22",
            "input_border": "#2E3866",
            "placeholder": "#66739C",
            "scroll": "#343D6A",
            "scroll_hover": "#4B568B",
            "chart_grid": "#202850",
            "chart_axis": "#3B4673",
            "terminal_bg": "#050713",
            "terminal_text": "#E9EDFF",
            "terminal_dim": "#818EB8",
            "selection": "#1E2864",
            "mgr_fdm": "#FF7A3D",
            "mgr_idm": "#46BF8E",
            "mgr_aria2": "#E6AE48",
            "mgr_jdownloader": "#5F9FE8",
            "mgr_motrix": "#45BCCF",
            "mgr_rayburst": "#A78BFA",
            "mgr_abdm": "#FB7185",
            "mgr_gopeed": "#22D3EE",
            "mgr_brisk": "#FB923C",
            "mgr_plexo": "#C084FC",
            "mgr_xdm": "#38BDF8",
            "mgr_aria2next": "#FBBF24",
            "mgr_varia": "#4ADE80",
            "mgr_surge": "#F87171",
            "mgr_cyberdrop": "#818CF8",
            "mgr_downthemall": "#94A3B8",
            "card_border": "#3B4A9E",
            "card_highlight": "#B18CFF",
            "sidebar_border": "#34418A",
            "pill_gloss": "#9FB2FF",
        },
    },
}
LOOK_LABELS: dict[str, str] = {"classic": "Classic"}
for _look_id in LOOK_ORDER:
    LOOK_LABELS[_look_id] = str(LOOKS[_look_id]["label"])

_PALETTE_CACHE: dict[tuple[str, str], dict[str, str]] = {}
_LOOK_PALETTE_CACHE: dict[str, dict[str, str]] = {}
_ACTIVE_LOOK = "classic"


def normalize_accent(accent: str | None) -> str:
    value = str(accent or "").strip().lower()
    return value if value in ACCENTS else "ember"


def normalize_theme(theme: str | None) -> str:
    value = str(theme or "").strip().lower()
    return value if value in {"light", "dark"} else "light"


def palette_for(theme: str = "light", accent: str = "ember") -> dict[str, str]:
    """Return the complete colour role map for a theme and accent."""
    mode = normalize_theme(theme)
    accent_id = normalize_accent(accent)
    key = (mode, accent_id)
    cached = _PALETTE_CACHE.get(key)
    if cached is not None:
        return cached
    base = dict(_BASE_LIGHT if mode == "light" else _BASE_DARK)
    base.update(ACCENTS[accent_id][mode])  # type: ignore[arg-type]
    for alias, target in _ALIASES.items():
        base[alias] = base[target]
    _PALETTE_CACHE[key] = base
    return base


def normalize_look(look: str | None) -> str:
    value = str(look or "").strip().lower()
    return value if value in LOOKS else "classic"


def look_mode(look: str | None) -> str:
    look_id = normalize_look(look)
    if look_id in LOOKS:
        return str(LOOKS[look_id]["mode"])
    return "light"


def look_accent(look: str | None) -> str:
    look_id = normalize_look(look)
    if look_id in LOOKS:
        return str(LOOKS[look_id]["accent"])
    return "ember"


def look_style(look: str | None = None) -> dict[str, object]:
    """Return the shell style for a look, or for the active look when omitted."""
    look_id = _ACTIVE_LOOK if look is None else normalize_look(look)
    if look_id in LOOKS:
        return LOOKS[look_id]["style"]  # type: ignore[return-value]
    return _CLASSIC_STYLE


def set_active_look(look: str | None) -> None:
    """Record the look that ui_kit widgets must draw for (UI thread only)."""
    global _ACTIVE_LOOK
    _ACTIVE_LOOK = normalize_look(look)


def active_style() -> dict[str, object]:
    return look_style(_ACTIVE_LOOK)


def look_palette(look: str | None) -> dict[str, str]:
    """Return the complete colour role map for a glass look, with aliases."""
    look_id = normalize_look(look)
    if look_id not in LOOKS:
        return palette_for("light", "ember")
    cached = _LOOK_PALETTE_CACHE.get(look_id)
    if cached is None:
        base = dict(LOOKS[look_id]["palette"])  # type: ignore[arg-type]
        for alias, target in _ALIASES.items():
            base[alias] = base[target]
        _LOOK_PALETTE_CACHE[look_id] = base
        cached = base
    return cached


def surface_color(c: Mapping[str, str]) -> str:
    """Canvas background for content that sits inside a glass card."""
    if active_style().get("cards"):
        return c["panel"]
    return c["bg"]


def card_inset(style: Mapping[str, object] | None = None) -> int:
    """Horizontal pixels a glass card takes from the page width (both sides)."""
    if style is None:
        style = active_style()
    if style.get("cards"):
        return int(style.get("card_pad_x", 0) or 0) * 2
    return 0


def rounded_rect(
    canvas: object,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    radius: float = 12,
    **kwargs: object,
) -> int:
    """Draw a rounded rectangle on a Tk canvas (smoothed corner polygon)."""
    r = max(0.0, min(float(radius), (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    points = [
        x1 + r, y1,
        x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2,
        x1 + r, y2, x1, y2, x1, y2 - r,
        x1, y1 + r, x1, y1, x1 + r, y1,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=24, **kwargs)  # type: ignore[attr-defined]


def build_retint_map(old: Mapping[str, str], new: Mapping[str, str]) -> dict[str, str]:
    """Map old hex colours to new role colours; ignore conflicting collisions."""
    mapping: dict[str, str] = {}
    for role, old_value in old.items():
        if not isinstance(old_value, str) or not old_value.startswith("#"):
            continue
        new_value = new.get(role)
        if not isinstance(new_value, str) or not new_value.startswith("#"):
            continue
        key = old_value.upper()
        existing = mapping.get(key)
        if existing is not None and existing.upper() != new_value.upper():
            continue
        mapping[key] = new_value
    return mapping


_CTK_COLOR_OPTIONS = (
    "fg_color",
    "bg_color",
    "text_color",
    "text_color_disabled",
    "border_color",
    "hover_color",
    "progress_color",
    "button_color",
    "button_hover_color",
    "dropdown_fg_color",
    "dropdown_hover_color",
    "dropdown_text_color",
    "placeholder_text_color",
    "checkmark_color",
    "scrollbar_button_color",
    "scrollbar_button_hover_color",
    "selected_color",
    "selected_hover_color",
    "unselected_color",
)

_TK_COLOR_OPTIONS = ("bg", "fg", "activebackground", "highlightbackground", "highlightcolor")


def _remap_value(value: object, mapping: dict[str, str]) -> object:
    if isinstance(value, str):
        return mapping.get(value.upper(), value)
    if isinstance(value, (tuple, list)):
        changed = False
        result = []
        for item in value:
            mapped = _remap_value(item, mapping)
            if mapped != item:
                changed = True
            result.append(mapped)
        return tuple(result) if changed and isinstance(value, tuple) else (result if changed else value)
    return value


def _configure_without_child_cascade(widget: object, updates: dict[str, object]) -> None:
    """Configure a frame without its parent-to-child background pass.

    retint_tree() recolours every widget in the subtree itself. A frame's
    configure() also passes its new background colour to each child, so the
    child would draw once for that pass and again for its own retint.
    """
    instance = getattr(widget, "__dict__", None)
    saved = instance.get("winfo_children") if instance is not None else None
    had_saved = instance is not None and "winfo_children" in instance
    try:
        setattr(widget, "winfo_children", lambda: [])
    except Exception:
        pass
    try:
        widget.configure(**updates)  # type: ignore[attr-defined]
    finally:
        if had_saved:
            try:
                setattr(widget, "winfo_children", saved)
            except Exception:
                pass
        elif instance is not None:
            try:
                delattr(widget, "winfo_children")
            except Exception:
                pass


def _apply_retint_updates(widget: object, updates: dict[str, object]) -> None:
    """Apply colour updates; frames skip their child background cascade."""
    quiet = isinstance(widget, (ctk.CTkFrame, ctk.CTkScrollableFrame))
    try:
        if quiet:
            _configure_without_child_cascade(widget, updates)
        else:
            widget.configure(**updates)  # type: ignore[attr-defined]
    except Exception:
        for option, value in updates.items():
            try:
                if quiet:
                    _configure_without_child_cascade(widget, {option: value})
                else:
                    widget.configure(**{option: value})  # type: ignore[attr-defined]
            except Exception:
                pass


def _retint_widget(widget: object, mapping: dict[str, str]) -> None:
    # CTkScrollableFrame keeps its real colour on the wrapper frame and the
    # inner tk.Frame inherits it when fg_color is configured.
    if isinstance(widget, ctk.CTkScrollableFrame):
        try:
            parent_frame = getattr(widget, "_parent_frame", None)
            if parent_frame is not None:
                current = parent_frame.cget("fg_color")
                mapped = _remap_value(current, mapping)
                if mapped != current:
                    _configure_without_child_cascade(widget, {"fg_color": mapped})
        except Exception:
            pass
        return
    if isinstance(widget, ctk.CTkBaseClass):
        updates: dict[str, object] = {}
        for option in _CTK_COLOR_OPTIONS:
            try:
                current = widget.cget(option)
            except Exception:
                continue
            mapped = _remap_value(current, mapping)
            if mapped != current:
                updates[option] = mapped
        if updates:
            _apply_retint_updates(widget, updates)
        if isinstance(widget, ctk.CTkScrollableFrame):
            parent_canvas = getattr(widget, "_parent_canvas", None)
            if parent_canvas is not None:
                try:
                    bg = widget.cget("fg_color")
                    if isinstance(bg, str) and bg.upper() in mapping:
                        parent_canvas.configure(bg=mapping[bg.upper()])
                except Exception:
                    pass
        return
    updates = {}
    for option in _TK_COLOR_OPTIONS:
        try:
            current = widget.cget(option)  # type: ignore[attr-defined]
        except Exception:
            continue
        mapped = _remap_value(current, mapping)
        if mapped != current:
            updates[option] = mapped
    if updates:
        try:
            widget.configure(**updates)  # type: ignore[attr-defined]
        except Exception:
            pass


def retint_tree(
    root: object,
    mapping: dict[str, str],
    *,
    skip: tuple[object, ...] | list[object] = (),
) -> None:
    """Recolour a widget subtree using a role colour mapping.

    A widget in ``skip`` and its whole subtree stay unchanged.
    """
    if not mapping:
        return
    skip_ids = {id(item) for item in skip}
    stack = [root]
    while stack:
        widget = stack.pop()
        if id(widget) in skip_ids:
            continue
        _retint_widget(widget, mapping)
        try:
            stack.extend(widget.winfo_children())  # type: ignore[attr-defined]
        except Exception:
            continue


def accent_swatch(accent_id: str, mode: str = "light") -> str:
    return str(ACCENTS[normalize_accent(accent_id)][normalize_theme(mode)]["accent"])  # type: ignore[index]


# Canvas helpers -------------------------------------------------------------
def chamfer_points(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    cut: float = 6,
    corners: tuple[str, ...] = ("ne", "sw"),
) -> list[float]:
    """Points for a rectangular plate with selected corners cut at 45 degrees."""
    points: list[float] = [x1, y1]
    if "ne" in corners:
        points.extend([x2 - cut, y1, x2, y1 + cut])
    else:
        points.extend([x2, y1])
    if "se" in corners:
        points.extend([x2, y2 - cut, x2 - cut, y2])
    else:
        points.extend([x2, y2])
    if "sw" in corners:
        points.extend([x1 + cut, y2, x1, y2 - cut])
    else:
        points.extend([x1, y2])
    if "nw" in corners:
        points.extend([x1, y1 + cut, x1 + cut, y1])
    else:
        points.extend([x1, y1])
    return points


def draw_brand_mark(
    canvas: object,
    x: float,
    y: float,
    size: float,
    *,
    accent: str = "#FF6B2C",
    route: str = "#F2EEE6",
    node: str = "#56C2D3",
) -> None:
    """Draw the Relay mark: a signal route that exits as a direct download."""
    cut = size * 0.2
    radius_cut = max(2.0, cut * 0.75)
    # Dark graphite tile with a cut top-right corner.
    tile = chamfer_points(x, y, x + size, y + size, cut=radius_cut, corners=("ne", "sw"))
    canvas.create_polygon(*tile, fill="#1B222B", outline="#3A4552", width=1)
    # Signal route from input node to arrow output.
    stroke = max(2.0, size * 0.085)
    p0 = (x + size * 0.22, y + size * 0.30)
    p1 = (x + size * 0.48, y + size * 0.30)
    p2 = (x + size * 0.68, y + size * 0.54)
    p3 = (x + size * 0.68, y + size * 0.72)
    canvas.create_line(*p0, *p1, fill=route, width=stroke, capstyle="round", joinstyle="round")
    canvas.create_line(*p1, *p2, fill=accent, width=stroke, capstyle="round", joinstyle="round")
    canvas.create_line(*p2, *p3, fill=accent, width=stroke, capstyle="round", joinstyle="round")
    # Input node and output arrow head.
    r = max(2.0, size * 0.085)
    canvas.create_oval(p0[0] - r, p0[1] - r, p0[0] + r, p0[1] + r, fill=node, outline=node)
    tip_y = y + size * 0.86
    head = max(3.5, size * 0.15)
    canvas.create_polygon(
        p3[0] - head,
        p3[1] - 1,
        p3[0] + head,
        p3[1] - 1,
        p3[0],
        tip_y,
        fill=accent,
        outline=accent,
    )
    # Small reference tick in the lower-left corner.
    canvas.create_line(
        x + size * 0.20,
        y + size * 0.72,
        x + size * 0.20,
        y + size * 0.80,
        fill=route,
        width=max(1.5, stroke * 0.55),
    )
    canvas.create_line(
        x + size * 0.20,
        y + size * 0.80,
        x + size * 0.34,
        y + size * 0.80,
        fill=route,
        width=max(1.5, stroke * 0.55),
    )


def font(size: int = 12, *, weight: str = "normal", family: str = FONT_UI) -> ctk.CTkFont:
    return ctk.CTkFont(family=family, size=size, weight=weight)


def display_font(size: int = 20, *, weight: str = "bold") -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_DISPLAY, size=size, weight=weight)


def mono_font(size: int = 11, *, weight: str = "normal") -> ctk.CTkFont:
    return ctk.CTkFont(family=FONT_MONO, size=size, weight=weight)


# Preferences ---------------------------------------------------------------
def ui_data_dir() -> Path:
    override = os.environ.get("VIKINGFILE_RESOLVER_UI_DIR")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "Universal Download Link Resolver" / "ui"
    return Path.home() / ".vikingfile-download-resolver" / "ui"


def ui_prefs_path() -> Path:
    return ui_data_dir() / "preferences.json"


@dataclass(frozen=True)
class ThemePrefs:
    theme: str = "light"
    accent: str = "ember"
    stored: bool = False
    clipboard_monitor: bool = False
    look: str = "classic"
    load_extensions: bool = False
    check_updates: bool = False


def load_prefs() -> ThemePrefs:
    path = ui_prefs_path()
    if not path.is_file():
        return ThemePrefs()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ThemePrefs()
    if not isinstance(raw, dict):
        return ThemePrefs()
    return ThemePrefs(
        theme=normalize_theme(raw.get("theme")),
        accent=normalize_accent(raw.get("accent")),
        stored=True,
        clipboard_monitor=raw.get("clipboard_monitor") is True,
        look=normalize_look(raw.get("look")),
        load_extensions=raw.get("load_extensions") is True,
        check_updates=raw.get("check_updates") is True,
    )


def save_prefs(
    theme: str,
    accent: str,
    *,
    clipboard_monitor: bool = False,
    look: str | None = None,
    load_extensions: bool | None = None,
    check_updates: bool | None = None,
) -> None:
    path = ui_prefs_path()
    stored = load_prefs()
    payload = {
        "theme": normalize_theme(theme),
        "accent": normalize_accent(accent),
        "clipboard_monitor": bool(clipboard_monitor),
        # Callers that do not know about looks, extension loading or the
        # update check keep the stored choice instead of turning it off.
        "look": normalize_look(stored.look if look is None else look),
        "load_extensions": bool(stored.load_extensions if load_extensions is None else load_extensions),
        "check_updates": bool(stored.check_updates if check_updates is None else check_updates),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".preferences.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, path)
        except Exception:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise
    except OSError:
        log.debug("UI preferences could not be saved.", exc_info=True)
