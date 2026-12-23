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

_PALETTE_CACHE: dict[tuple[str, str], dict[str, str]] = {}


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
                    widget.configure(fg_color=mapped)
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
            try:
                widget.configure(**updates)
            except Exception:
                for option, value in updates.items():
                    try:
                        widget.configure(**{option: value})
                    except Exception:
                        pass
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


def retint_tree(root: object, mapping: dict[str, str]) -> None:
    """Recolour a widget subtree using a role colour mapping."""
    if not mapping:
        return
    stack = [root]
    while stack:
        widget = stack.pop()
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
    )


def save_prefs(theme: str, accent: str, *, clipboard_monitor: bool = False) -> None:
    path = ui_prefs_path()
    payload = {
        "theme": normalize_theme(theme),
        "accent": normalize_accent(accent),
        "clipboard_monitor": bool(clipboard_monitor),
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
