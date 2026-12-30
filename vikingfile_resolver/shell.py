"""Navigation shell and top bar for the main window.

``ShellMixin`` builds the sidebar, rail or top-dock navigation for the active
look, draws the brand mark, navigation items and queue badge, and owns the
top bar with the look menu and theme button. It is mixed into ``ui.App``.
"""

from __future__ import annotations

import logging
import time
import tkinter as tk

import customtkinter as ctk

from . import __version__
from .queue_models import format_speed
from .theme import (
    FONT_DISPLAY,
    FONT_MONO,
    FONT_UI,
    LOOK_LABELS,
    RADIUS_CONTROL,
    draw_brand_mark,
    retint_tree,
    rounded_rect,
)
from .ui_kit import ChangeGuard, glass_frame

log = logging.getLogger(__name__)


NAV_ITEMS = (
    ("overview", "Overview", "WORKSPACE"),
    ("resolver", "Link Resolver", "WORKSPACE"),
    ("batch", "Batch Inspector", "WORKSPACE"),
    ("queue", "Download Queue", "WORKSPACE"),
    ("tools", "Download Tools", "WORKSPACE"),
    ("benchmark", "Speed Benchmark", "WORKSPACE"),
    ("analytics", "Analytics", "WORKSPACE"),
    ("managers", "Download Managers", "SYSTEM"),
    ("hosts", "Supported Hosts", "SYSTEM"),
    ("history", "History", "SYSTEM"),
    ("settings", "Settings", "SYSTEM"),
)
NAV_LABELS = {key: label for key, label, _group in NAV_ITEMS}


class ShellMixin:
    """Build and draw the navigation shell and the top bar."""

    NAV_ITEMS = NAV_ITEMS
    NAV_LABELS = NAV_LABELS
    # Brand mark geometry per shell: mark (x, y, size); shells with text add
    # text_x, name_y, name_size, sub_y, sub_size and rule (x1, x2, y).
    _BRAND = {
        "rail": {"mark": (13, 4, 36)},
        "dock": {"mark": (4, 10, 32), "text_x": 44, "name_y": 20, "name_size": 12,
                 "sub_y": 35, "sub_size": 7, "rule": (44, 62, 42)},
        "card": {"mark": (10, 14, 40), "text_x": 62, "name_y": 24, "name_size": 14,
                 "sub_y": 41, "sub_size": 8, "rule": (62, 80, 50)},
        "sidebar": {"mark": (14, 16, 42), "text_x": 68, "name_y": 26, "name_size": 15,
                    "sub_y": 43, "sub_size": 8, "rule": (68, 86, 52)},
    }
    NAV_META = {
        "overview": ("Overview", "LIVE WORKSPACE / TRANSFER TELEMETRY"),
        "resolver": ("Link Resolver", "WORKSPACE / RESOLVE A LINK"),
        "batch": ("Batch Link Inspector", "WORKSPACE / BATCH LINK INSPECTOR"),
        "queue": ("Download Queue", "WORKSPACE / TRANSFER LEDGER"),
        "tools": ("Download Tools", "WORKSPACE / DOWNLOAD MANAGEMENT TOOLS"),
        "benchmark": ("Speed Benchmark", "WORKSPACE / LOCAL PERFORMANCE LAB"),
        "analytics": ("Analytics", "WORKSPACE / LOCAL MEASUREMENT ANALYTICS"),
        "managers": ("Download Managers", "SYSTEM / INTEGRATIONS"),
        "hosts": ("Supported Hosts", "SYSTEM / PROVIDER DIRECTORY"),
        "history": ("History", "SYSTEM / LOCAL ARCHIVE"),
        "settings": ("Settings", "SYSTEM / APPEARANCE & LOCAL DATA"),
    }
    # Short labels for the compact rail and top-dock navigation shells.
    NAV_SHORT = {
        "overview": "Overview",
        "resolver": "Resolver",
        "batch": "Batch",
        "queue": "Queue",
        "tools": "Tools",
        "benchmark": "Benchmark",
        "analytics": "Analytics",
        "managers": "Managers",
        "hosts": "Hosts",
        "history": "History",
        "settings": "Settings",
    }

    # ----------------------------------------------------------------- shell
    def _build_shell(self) -> None:
        """Build the navigation arrangement and top bar for the active look."""
        self._nav_canvases = {}
        self.tab_buttons = self._nav_canvases
        self._nav_widths = {}
        self._nav_guards = {}
        self.brand_canvas = None
        self.sidebar = None
        self.sidebar_footer = None
        self.look_menu = None
        self._look_var = None
        for slot in (self._nav_host, self.nav_dock_slot):
            for child in list(slot.winfo_children()):
                try:
                    child.destroy()
                except Exception:
                    pass
        old_topbar = getattr(self, "topbar", None)
        if old_topbar is not None:
            try:
                old_topbar.destroy()
            except Exception:
                pass
        shell = str(self._style["shell"])
        if shell == "sidebar":
            self._build_nav_classic()
        elif shell == "dock":
            self._build_nav_dock()
        else:
            self._build_nav_side(rail=shell == "rail")
        self._build_topbar()
        self._place_shell()
        self._update_theme_button()
        self._update_topbar()
        self.after_idle(self._draw_all_nav)

    def _retint_shell(self, mapping: dict[str, str]) -> None:
        """Recolour the existing navigation and top bar in place.

        Used when the look style did not change, so the same shell widgets can
        stay. Canvas-drawn parts are redrawn; the navigation draw guards are
        cleared because their signatures do not include colours.
        """
        for root in (
            getattr(self, "topbar", None),
            getattr(self, "_nav_host", None),
            getattr(self, "nav_dock_slot", None),
        ):
            if root is not None:
                retint_tree(root, mapping)
        self._nav_guards = {}
        self._draw_brand()
        self._update_theme_button()
        self._update_topbar()
        self.after_idle(self._draw_all_nav)

    def _place_shell(self) -> None:
        shell = str(self._style["shell"])
        c = self.palette
        self._nav_host.configure(fg_color=c["sidebar"] if shell == "sidebar" else c["bg"])
        if shell == "dock":
            self.grid_columnconfigure(0, weight=1, minsize=0)
            self.grid_columnconfigure(1, weight=0, minsize=0)
            self._nav_host.grid_remove()
            self.main_host.grid(row=0, column=0, columnspan=1, sticky="nsew")
            self.nav_dock_slot.grid(row=0, column=0, sticky="ew")
        else:
            width = int(self._style["nav_width"])
            self.grid_columnconfigure(0, weight=0, minsize=width)
            self.grid_columnconfigure(1, weight=1)
            self.nav_dock_slot.grid_remove()
            self.main_host.grid(row=0, column=1, columnspan=1, sticky="nsew")
            self._nav_host.grid(row=0, column=0, sticky="nsew")

    def _bind_nav_canvas(self, canvas: tk.Canvas, key: str) -> None:
        self._nav_canvases[key] = canvas
        canvas.bind("<Button-1>", lambda _event, k=key: self._on_nav_click(k))
        canvas.bind("<Enter>", lambda _event, k=key: self._on_nav_hover(k, True))
        canvas.bind("<Leave>", lambda _event, k=key: self._on_nav_hover(k, False))
        canvas.bind("<FocusIn>", lambda _event, k=key: self._on_nav_focus(k, True))
        canvas.bind("<FocusOut>", lambda _event, k=key: self._on_nav_focus(k, False))
        canvas.bind("<Return>", lambda _event, k=key: self._on_nav_click(k))
        canvas.bind("<space>", lambda _event, k=key: self._on_nav_click(k))
        canvas.bind("<Up>", lambda _event, k=key: self._focus_adjacent_nav(k, -1))
        canvas.bind("<Down>", lambda _event, k=key: self._focus_adjacent_nav(k, 1))
        canvas.bind("<Configure>", lambda _event, k=key: self._on_nav_resize(k))

    def _on_nav_resize(self, key: str) -> None:
        canvas = self._nav_canvases.get(key)
        if canvas is None:
            return
        try:
            width = int(canvas.winfo_width())
        except Exception:
            return
        if width < 8 or self._nav_widths.get(key) == width:
            return
        self._nav_widths[key] = width
        self._draw_nav_item(key)

    def _build_nav_footer(self, *, compact: bool = False) -> None:
        c = self.palette
        footer = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        footer.pack(side="bottom", fill="x")
        if compact:
            local_row = ctk.CTkFrame(footer, fg_color="transparent")
            local_row.pack(pady=(2, 1))
            ctk.CTkLabel(
                local_row,
                text="●",
                font=ctk.CTkFont(family=FONT_UI, size=7),
                text_color=c["success"],
            ).pack(side="left", padx=(0, 3))
            ctk.CTkLabel(
                local_row,
                text="LOCAL",
                font=ctk.CTkFont(family=FONT_MONO, size=7, weight="bold"),
                text_color=c["text_muted"],
            ).pack(side="left")
            ctk.CTkLabel(
                footer,
                text=f"v{__version__}",
                font=ctk.CTkFont(family=FONT_MONO, size=7),
                text_color=c["text_dim"],
            ).pack(pady=(1, 8))
            self.sidebar_footer = footer
            return
        self._nav_divider(footer, padx=18, pady=(4, 10), soft=True)
        local_row = ctk.CTkFrame(footer, fg_color="transparent")
        local_row.pack(fill="x", padx=20)
        ctk.CTkLabel(
            local_row,
            text="●",
            font=ctk.CTkFont(family=FONT_UI, size=8),
            text_color=c["success"],
        ).pack(side="left", padx=(0, 6))
        ctk.CTkLabel(
            local_row,
            text="LOCAL & PRIVATE",
            font=ctk.CTkFont(family=FONT_MONO, size=8, weight="bold"),
            text_color=c["text_muted"],
            anchor="w",
        ).pack(side="left")
        ctk.CTkLabel(
            footer,
            text=f"v{__version__}  ·  WINDOWS 11",
            font=ctk.CTkFont(family=FONT_MONO, size=8),
            text_color=c["text_dim"],
            anchor="w",
        ).pack(fill="x", padx=20, pady=(3, 14))
        self.sidebar_footer = footer

    def _nav_divider(
        self, parent: object, *, padx: int, pady: tuple[int, int], soft: bool = False
    ) -> None:
        c = self.palette
        color = c["rule_soft"] if soft else c.get("card_border", c["rule_soft"])
        # width=1 keeps the divider from forcing the sidebar to 200 px wide.
        ctk.CTkFrame(parent, width=1, height=1, fg_color=color, corner_radius=0).pack(
            fill="x", padx=padx, pady=pady
        )

    def _nav_canvas(self, parent: object, key: str, *, width: int, height: int) -> tk.Canvas:
        canvas = tk.Canvas(
            parent,
            width=width,
            height=height,
            bg=self.palette["sidebar"],
            highlightthickness=0,
            bd=0,
            cursor="hand2",
            takefocus=1,
        )
        self._bind_nav_canvas(canvas, key)
        return canvas

    def _make_brand(self, parent: object, *, width: int, height: int, pack: dict[str, object]) -> None:
        canvas = tk.Canvas(
            parent,
            width=width,
            height=height,
            bg=self.palette["sidebar"],
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        canvas.pack(**pack)
        canvas.bind("<Button-1>", lambda _e: self._show_tab("overview", focus_entry=False))
        self.brand_canvas = canvas

    def _nav_group_label(self, parent: object, text: str, *, padx: int, pady: tuple[int, int]) -> None:
        ctk.CTkLabel(
            parent,
            text=text,
            font=ctk.CTkFont(family=FONT_MONO, size=8, weight="bold"),
            text_color=self.palette["text_dim"],
            anchor="w",
        ).pack(fill="x", padx=padx, pady=pady)

    def _build_nav_classic(self) -> None:
        self.sidebar = self._nav_host
        self._make_brand(self.sidebar, width=210, height=78, pack={"fill": "x", "padx": 8, "pady": (8, 0)})
        self._nav_divider(self.sidebar, padx=18, pady=(2, 2), soft=True)
        current_group = None
        for key, _label, group in self.NAV_ITEMS:
            if group != current_group:
                current_group = group
                self._nav_group_label(
                    self.sidebar, group, padx=24, pady=(14 if group == "WORKSPACE" else 16, 4)
                )
            self._nav_canvas(self.sidebar, key, width=198, height=38).pack(fill="x", padx=12, pady=2)
        self._build_nav_footer()
        self._draw_brand()

    def _build_nav_side(self, *, rail: bool) -> None:
        """Floating glass sidebar card, or the slim icon rail (Aurora Deck)."""
        c = self.palette
        self._nav_host.configure(fg_color=c["bg"])
        margin = 10 if rail else 12
        self.sidebar = glass_frame(
            self._nav_host, c, int(self._style["radius"]), fg="sidebar", border="sidebar_border"
        )
        self.sidebar.pack(fill="both", expand=True, padx=margin, pady=margin)
        if rail:
            self._make_brand(self.sidebar, width=62, height=46, pack={"pady": (8, 2)})
            self._nav_divider(self.sidebar, padx=14, pady=(2, 4))
        else:
            self._make_brand(
                self.sidebar, width=182, height=72, pack={"fill": "x", "padx": 12, "pady": (10, 0)}
            )
            self._nav_divider(self.sidebar, padx=18, pady=(4, 2))
        current_group = None
        for key, _label, group in self.NAV_ITEMS:
            if group != current_group:
                current_group = group
                if rail:
                    if group != "WORKSPACE":
                        self._nav_divider(self.sidebar, padx=14, pady=(5, 4))
                else:
                    self._nav_group_label(
                        self.sidebar, group, padx=22, pady=(12 if group == "WORKSPACE" else 14, 4)
                    )
            canvas = self._nav_canvas(
                self.sidebar, key, width=62 if rail else 176, height=46 if rail else 40
            )
            if rail:
                canvas.pack(padx=6, pady=1)
            else:
                canvas.pack(fill="x", padx=10, pady=2)
        self._build_nav_footer(compact=rail)
        self._draw_brand()

    def _build_nav_dock(self) -> None:
        """Floating top dock with every page (Tide Glass)."""
        c = self.palette
        radius = int(self._style["radius"])
        self.nav_dock_slot.configure(fg_color=c["bg"])
        holder = ctk.CTkFrame(self.nav_dock_slot, fg_color="transparent")
        holder.pack(fill="x", padx=16, pady=(12, 2))
        brand_capsule = glass_frame(
            holder, c, radius, fg="sidebar", border="sidebar_border", width=176, height=60
        )
        brand_capsule.pack(side="left")
        brand_capsule.pack_propagate(False)
        self._make_brand(
            brand_capsule,
            width=160,
            height=52,
            pack={"fill": "both", "expand": True, "padx": 6, "pady": 2},
        )
        nav_capsule = glass_frame(
            holder, c, radius, fg="sidebar", border="sidebar_border", height=60
        )
        nav_capsule.pack(side="left", fill="x", expand=True, padx=(10, 0))
        nav_capsule.pack_propagate(False)
        for index, (key, _label, _group) in enumerate(self.NAV_ITEMS):
            nav_capsule.grid_columnconfigure(index, weight=1, uniform="dock")
            self._nav_canvas(nav_capsule, key, width=72, height=46).grid(
                row=0, column=index, sticky="ew", padx=2, pady=6
            )
        self.sidebar = nav_capsule
        self._draw_brand()

    def _draw_all_nav(self) -> None:
        if self._closing:
            return
        for key in self._nav_canvases:
            self._draw_nav_item(key)

    def _draw_brand(self) -> None:
        canvas = getattr(self, "brand_canvas", None)
        if canvas is None:
            return
        c = self.palette
        layout = self._BRAND.get(str(self._style["shell"]), self._BRAND["sidebar"])
        mx, my, msize = layout["mark"]  # type: ignore[misc]
        try:
            canvas.configure(bg=c["sidebar"])
            canvas.delete("all")
            draw_brand_mark(
                canvas, mx, my, msize, accent=c["accent"], route="#F2EEE6", node=c["cyan"]
            )
            if "text_x" not in layout:
                return
            tx = int(layout["text_x"])
            canvas.create_text(
                tx, layout["name_y"], text="UNIVERSAL", fill=c["text"], anchor="w",
                font=(FONT_DISPLAY, layout["name_size"], "bold"),
            )
            canvas.create_text(
                tx, layout["sub_y"], text="DOWNLOAD RESOLVER", fill=c["text_muted"], anchor="w",
                font=(FONT_MONO, layout["sub_size"]),
            )
            x1, x2, y = layout["rule"]  # type: ignore[misc]
            canvas.create_line(x1, y, x2, y, fill=c["accent"], width=2)
        except Exception:
            log.debug("Brand mark could not be drawn", exc_info=True)

    def _draw_nav_icon(
        self, canvas: tk.Canvas, key: str, cx: int, cy: int, color: str
    ) -> None:
        width = 2
        if key == "overview":
            squares = (
                (cx - 8, cy - 8, cx - 3, cy - 3),
                (cx + 2, cy - 8, cx + 7, cy - 3),
                (cx - 8, cy + 2, cx - 3, cy + 7),
                (cx + 2, cy + 2, cx + 7, cy + 7),
            )
            for index, (x1, y1, x2, y2) in enumerate(squares):
                canvas.create_rectangle(
                    x1, y1, x2, y2,
                    outline=color, width=width,
                    fill=color if index == 3 else "",
                )
        elif key == "resolver":
            canvas.create_oval(cx - 8, cy - 2, cx - 4, cy + 2, fill=color, outline=color)
            canvas.create_line(cx - 4, cy, cx + 6, cy, fill=color, width=width, capstyle="round")
            canvas.create_line(
                cx + 2, cy - 4, cx + 6, cy, cx + 2, cy + 4,
                fill=color, width=width, capstyle="round", joinstyle="round",
            )
        elif key == "queue":
            for offset in (-6, 0, 6):
                canvas.create_oval(cx - 8, cy + offset - 1.5, cx - 5, cy + offset + 1.5, fill=color, outline=color)
                canvas.create_line(cx - 1, cy + offset, cx + 8, cy + offset, fill=color, width=width, capstyle="round")
        elif key == "tools":
            canvas.create_rectangle(cx - 8, cy - 2, cx + 8, cy + 7, outline=color, width=width)
            canvas.create_line(
                cx - 4, cy - 2, cx - 4, cy - 6, cx + 4, cy - 6, cx + 4, cy - 2,
                fill=color, width=width, capstyle="round", joinstyle="round",
            )
            canvas.create_line(cx - 8, cy + 2, cx + 8, cy + 2, fill=color, width=width)
            canvas.create_line(cx, cy + 2, cx, cy + 7, fill=color, width=width)
        elif key == "benchmark":
            for index, height in enumerate((6, 12, 9, 15)):
                x = cx - 8 + index * 4.5
                canvas.create_rectangle(x, cy + 7 - height, x + 3, cy + 7, fill=color, outline="")
        elif key == "batch":
            for offset in (-6, 0, 6):
                canvas.create_rectangle(
                    cx - 8, cy + offset - 2, cx - 4, cy + offset + 2,
                    outline=color, width=width, fill=color if offset == -6 else "",
                )
                canvas.create_line(
                    cx - 1, cy + offset, cx + 8, cy + offset,
                    fill=color, width=width, capstyle="round",
                )
        elif key == "managers":
            canvas.create_line(cx, cy - 8, cx, cy + 1, fill=color, width=width, capstyle="round")
            canvas.create_line(
                cx - 4, cy - 3, cx, cy + 1, cx + 4, cy - 3,
                fill=color, width=width, capstyle="round", joinstyle="round",
            )
            canvas.create_line(
                cx - 8, cy + 3, cx - 8, cy + 7, cx + 8, cy + 7, cx + 8, cy + 3,
                fill=color, width=width, capstyle="round", joinstyle="round",
            )
        elif key == "hosts":
            canvas.create_oval(cx - 8, cy - 8, cx + 8, cy + 8, outline=color, width=width)
            canvas.create_oval(cx - 3.5, cy - 8, cx + 3.5, cy + 8, outline=color, width=width)
            canvas.create_line(cx - 8, cy, cx + 8, cy, fill=color, width=width)
        elif key == "history":
            canvas.create_oval(cx - 8, cy - 8, cx + 8, cy + 8, outline=color, width=width)
            canvas.create_line(cx, cy, cx, cy - 5, fill=color, width=width, capstyle="round")
            canvas.create_line(cx, cy, cx + 4, cy + 2, fill=color, width=width, capstyle="round")
        elif key == "settings":
            for offset, knob in ((-6, -3), (0, 4), (6, -1)):
                y = cy + offset
                canvas.create_line(cx - 8, y, cx + 8, y, fill=color, width=width, capstyle="round")
                canvas.create_oval(
                    cx + knob - 2, y - 2, cx + knob + 2, y + 2,
                    fill=color, outline=color,
                )

    def _draw_nav_badge(
        self,
        canvas: tk.Canvas,
        cy: float,
        base_w: int,
        height: int,
        *,
        fill: str,
        text_color: str,
        font_size: int,
        center_x: float | None = None,
        right_x: float | None = None,
        max_right: float | None = None,
    ) -> None:
        """Draw the unread queue badge, centred on center_x or right-aligned to right_x."""
        if self._queue_unread <= 0:
            return
        badge = str(min(99, self._queue_unread))
        bw = base_w + (4 if len(badge) > 1 else 0)
        if center_x is None:
            cx = (right_x or 0.0) - bw / 2
        else:
            cx = center_x
        if max_right is not None:
            cx = min(cx, max_right - bw / 2)
        canvas.create_oval(cx - bw / 2, cy - height / 2, cx + bw / 2, cy + height / 2, fill=fill, outline="")
        canvas.create_text(cx, cy, text=badge, fill=text_color, font=(FONT_MONO, font_size, "bold"))

    def _draw_nav_glass(self, canvas: tk.Canvas, key: str) -> None:
        """Draw one rounded glass nav item for the card, rail and dock shells."""
        c = self.palette
        shell = str(self._style["shell"])
        short = self.NAV_SHORT.get(key, key.title())
        full = self.NAV_LABELS.get(key, key.title())
        try:
            if not canvas.winfo_exists():
                return
            width = int(canvas.winfo_width())
            if width < 16:
                width = int(canvas.cget("width")) or 80
            height = int(canvas.cget("height")) or 44
            self._nav_widths[key] = width
            canvas.configure(bg=c["sidebar"])
            canvas.delete("all")
            active = key == self._active_tab
            hovered = key == self._nav_hover
            focused = key == self._nav_focus
            stacked = shell in {"rail", "dock"}
            radius = 14 if shell == "dock" else 16
            if active:
                rounded_rect(canvas, 2, 2, width - 2, height - 2, radius, fill=c["accent"], outline="")
                if width > radius * 3:
                    canvas.create_line(
                        radius + 2, 6, width - radius - 2, 6,
                        fill=c["pill_gloss"], width=1, capstyle="round",
                    )
            elif hovered:
                rounded_rect(canvas, 2, 2, width - 2, height - 2, radius, fill=c["panel_alt"], outline="")
            if focused:
                rounded_rect(canvas, 1, 1, width - 1, height - 1, radius + 2, fill="", outline=c["accent"], width=1)
            icon_color = c["on_accent"] if active else (c["text"] if hovered else c["text_muted"])
            text_color = icon_color
            if stacked:
                cx = width / 2
                icon_y = 15 if height >= 44 else 14
                self._draw_nav_icon(canvas, key, int(round(cx)), icon_y, icon_color)
                canvas.create_text(
                    cx, height - 11, text=short, anchor="center", fill=text_color,
                    font=(FONT_UI, 8, "bold" if active else "normal"),
                )
                if key == "queue":
                    self._draw_nav_badge(
                        canvas, 14, 16, 14, fill=c["on_accent"], text_color=c["accent"],
                        font_size=7, center_x=cx + 12, max_right=width - 3,
                    )
            else:
                self._draw_nav_icon(canvas, key, 22, height // 2, icon_color)
                canvas.create_text(
                    42, height / 2, text=full, anchor="w", fill=text_color,
                    font=(FONT_UI, 11, "bold" if active else "normal"),
                )
                if key == "queue":
                    self._draw_nav_badge(
                        canvas, height / 2, 18, 18, fill=c["on_accent"], text_color=c["accent"],
                        font_size=8, right_x=width - 10,
                    )
        except Exception:
            log.debug("Navigation item %s could not be drawn", key, exc_info=True)

    def _draw_nav_item(self, key: str) -> None:
        canvas = self._nav_canvases.get(key)
        if canvas is None:
            return
        try:
            if not canvas.winfo_exists():
                return
        except Exception:
            return
        shell = str(self._style["shell"])
        active = key == self._active_tab
        hovered = key == self._nav_hover
        focused = key == self._nav_focus
        if shell != "sidebar":
            width = int(canvas.winfo_width())
            if width < 16:
                width = int(canvas.cget("width")) or 80
            height = int(canvas.cget("height")) or 44
        else:
            width = int(canvas.winfo_width())
            if width < 60:
                width = 200
            height = 38
        progress = round(max(0.2, min(1.0, self._nav_progress.get(key, 1.0))), 3) if active else 0.0
        # Every palette or look change clears these guards, which do not
        # include colours. Skip the clear-and-redraw when nothing visible changed.
        signature = (
            shell,
            width,
            height,
            active,
            hovered,
            focused,
            progress,
            self._queue_unread if key == "queue" else 0,
        )
        if not self._nav_guards.setdefault(key, ChangeGuard()).changed(signature):
            return
        if shell != "sidebar":
            self._draw_nav_glass(canvas, key)
            return
        c = self.palette
        label = self.NAV_LABELS.get(key, key.title())
        try:
            canvas.configure(bg=c["sidebar"])
            canvas.delete("all")
            if active:
                canvas.create_rectangle(0, 3, width, height - 3, fill=c["wash"], outline="")
            elif hovered:
                canvas.create_rectangle(0, 3, width, height - 3, fill=c["panel_alt"], outline="")
            if focused:
                canvas.create_rectangle(1, 2, width - 2, height - 3, outline=c["accent"], width=1)
            if active:
                progress = max(0.2, min(1.0, self._nav_progress.get(key, 1.0)))
                rail_h = int((height - 12) * progress)
                top = (height - rail_h) / 2
                canvas.create_rectangle(0, top, 2, top + rail_h, fill=c["accent"], outline="")
            icon_color = c["accent"] if active else (c["text"] if hovered else c["text_muted"])
            self._draw_nav_icon(canvas, key, 21, height // 2, icon_color)
            text_color = c["text"] if (active or hovered) else c["text_muted"]
            canvas.create_text(
                44,
                height / 2,
                text=label,
                anchor="w",
                fill=text_color,
                font=(FONT_UI, 11, "bold" if active else "normal"),
            )
            if key == "queue":
                self._draw_nav_badge(
                    canvas, height / 2, 18, 18, fill=c["accent"], text_color=c["on_accent"],
                    font_size=8, right_x=width - 12,
                )
        except Exception:
            log.debug("Navigation item %s could not be drawn", key, exc_info=True)

    def _on_nav_click(self, key: str) -> None:
        canvas = self._nav_canvases.get(key)
        if canvas is not None:
            try:
                canvas.focus_set()
            except Exception:
                pass
        self._show_tab(key)

    def _on_nav_hover(self, key: str, entering: bool) -> None:
        self._nav_hover = key if entering else (None if self._nav_hover == key else self._nav_hover)
        self._draw_nav_item(key)

    def _on_nav_focus(self, key: str, focused: bool) -> None:
        if focused:
            self._nav_focus = key
        elif self._nav_focus == key:
            self._nav_focus = None
        self._draw_nav_item(key)

    def _focus_adjacent_nav(self, key: str, step: int) -> str:
        keys = list(self.NAV_LABELS)
        try:
            index = keys.index(key)
        except ValueError:
            index = 0
        target = keys[(index + step) % len(keys)]
        canvas = self._nav_canvases.get(target)
        if canvas is not None:
            canvas.focus_set()
        return "break"

    def _animate_nav(self, key: str) -> None:
        # Only the selected item animates: stop jobs left on other items.
        for other_key, job in list(self._nav_anim_jobs.items()):
            if other_key == key:
                continue
            try:
                self.after_cancel(job)
            except Exception:
                pass
            self._nav_anim_jobs.pop(other_key, None)
            self._nav_progress[other_key] = 0.0
        job = self._nav_anim_jobs.pop(key, None)
        if job is not None:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        steps = 5
        interval_ms = 16
        started = time.monotonic()

        def step() -> None:
            if self._closing:
                self._nav_anim_jobs.pop(key, None)
                return
            # Time-based steps keep the same duration when a frame is late.
            elapsed_ms = (time.monotonic() - started) * 1000.0
            index = min(steps, 1 + int(elapsed_ms // interval_ms))
            self._nav_progress[key] = index / steps
            self._draw_nav_item(key)
            if index < steps:
                try:
                    self._nav_anim_jobs[key] = self.after(interval_ms, step)
                except Exception:
                    self._nav_anim_jobs.pop(key, None)
            else:
                self._nav_anim_jobs.pop(key, None)

        self._nav_progress[key] = 0.2
        step()

    # ------------------------------------------------------------------ topbar
    def _build_topbar(self) -> None:
        c = self.palette
        self.topbar = ctk.CTkFrame(
            self.main_host, fg_color=c["topbar"], corner_radius=0, height=68
        )
        self.topbar.grid(row=1, column=0, sticky="ew")
        self.topbar.grid_propagate(False)
        self.topbar.grid_columnconfigure(0, weight=1)

        titles = ctk.CTkFrame(self.topbar, fg_color="transparent")
        titles.grid(row=0, column=0, sticky="w", padx=(28, 8), pady=(8, 8))
        self.page_kicker_label = ctk.CTkLabel(
            titles,
            text="LIVE WORKSPACE / TRANSFER TELEMETRY",
            font=ctk.CTkFont(family=FONT_MONO, size=8, weight="bold"),
            text_color=c["text_dim"],
            anchor="w",
        )
        self.page_kicker_label.pack(anchor="w")
        self.page_title_label = ctk.CTkLabel(
            titles,
            text="Overview",
            font=ctk.CTkFont(family=FONT_DISPLAY, size=24, weight="bold"),
            text_color=c["text"],
            anchor="w",
        )
        self.page_title_label.pack(anchor="w", pady=(0, 0))

        right = ctk.CTkFrame(self.topbar, fg_color="transparent")
        right.grid(row=0, column=1, sticky="e", padx=(8, 18), pady=10)

        self.queue_status_frame = ctk.CTkFrame(right, fg_color="transparent")
        self.queue_status_frame.pack(side="left", padx=(0, 12))
        self._topbar_dot = tk.Canvas(
            self.queue_status_frame,
            width=10,
            height=10,
            bg=c["topbar"],
            highlightthickness=0,
            bd=0,
        )
        self._topbar_dot.pack(side="left", padx=(0, 6), pady=8)
        self._topbar_title_guard = ChangeGuard()
        self._topbar_status_guard = ChangeGuard()
        self._topbar_dot_item = None
        self._topbar_dot_bg = None
        self._topbar_dot_color = None
        self.topbar_queue_label = ctk.CTkLabel(
            self.queue_status_frame,
            text="QUEUE · IDLE",
            font=ctk.CTkFont(family=FONT_MONO, size=8, weight="bold"),
            text_color=c["text_muted"],
            anchor="w",
        )
        self.topbar_queue_label.pack(side="left", pady=6)

        glass = bool(self._style.get("cards"))
        radius_control = int(self._style.get("radius_control", RADIUS_CONTROL) or RADIUS_CONTROL)
        self._look_var = tk.StringVar(value=LOOK_LABELS.get(self._look, "Classic"))
        self.look_menu = ctk.CTkOptionMenu(
            right,
            values=list(LOOK_LABELS.values()),
            variable=self._look_var,
            command=self._on_look_menu,
            width=128,
            height=30,
            corner_radius=radius_control,
            fg_color=c["panel"] if glass else c["panel_alt"],
            button_color=c["panel_alt"] if glass else c["track"],
            button_hover_color=c["accent_soft"] if glass else c["border_strong"],
            text_color=c["text"],
            text_color_disabled=c["text_dim"],
            dropdown_fg_color=c["panel"],
            dropdown_hover_color=c["accent_soft"],
            dropdown_text_color=c["text"],
            font=ctk.CTkFont(family=FONT_UI, size=10, weight="bold"),
            dropdown_font=ctk.CTkFont(family=FONT_UI, size=11),
            dynamic_resizing=False,
        )
        self.look_menu.pack(side="left", padx=(0, 8))
        self.theme_toggle_button = ctk.CTkButton(
            right,
            text=self._theme_button_text(),
            width=104,
            height=30,
            corner_radius=radius_control,
            border_width=1,
            border_color=c.get("card_border", c["rule"]) if glass else c["rule"],
            fg_color=c["panel"] if glass else "transparent",
            hover_color=c["panel_alt"],
            text_color=c["text"],
            font=ctk.CTkFont(family=FONT_UI, size=10, weight="bold"),
            command=self.toggle_theme,
        )
        self.theme_toggle_button.pack(side="left")

        ctk.CTkFrame(self.topbar, height=1, fg_color=c["rule_soft"], corner_radius=0).grid(
            row=1, column=0, columnspan=2, sticky="ew"
        )
        self._update_topbar()

    def _update_topbar(self) -> None:
        title_label = getattr(self, "page_title_label", None)
        if title_label is not None:
            title, kicker = self.NAV_META.get(self._active_tab, (self._active_tab.title(), ""))
            state = (title, kicker)
            if self._topbar_title_guard.changed(state):
                try:
                    self.page_title_label.configure(text=title)
                    self.page_kicker_label.configure(text=kicker)
                except Exception:
                    self._topbar_title_guard.reset()
        self._update_topbar_status()

    def _update_topbar_status(self) -> None:
        label = getattr(self, "topbar_queue_label", None)
        dot = self._topbar_dot
        if label is None or dot is None:
            return
        c = self.palette
        view = getattr(getattr(self, "queue_panel", None), "_last_view", None)
        text = "QUEUE · IDLE"
        color = c["text_dim"]
        if view is not None:
            active = int(getattr(view, "active_count", 0) or 0) + int(
                getattr(view, "resolving_count", 0) or 0
            )
            waiting = int(getattr(view, "waiting_count", 0) or 0)
            paused = int(getattr(view, "paused_count", 0) or 0)
            completed = int(getattr(view, "completed_count", 0) or 0)
            failed = int(getattr(view, "failed_count", 0) or 0)
            total = int(getattr(view, "total_count", len(getattr(view, "items", []))) or 0)
            speed = float(getattr(view, "overall_speed_mib_s", 0.0) or 0.0)
            if active:
                text = f"QUEUE · {active} ACTIVE · {format_speed(speed)}"
                color = c["accent"]
            elif waiting:
                text = f"QUEUE · {waiting} WAITING"
                color = c["cyan"]
            elif paused:
                text = f"QUEUE · {paused} PAUSED"
                color = c["warning"]
            elif failed and not completed:
                text = f"QUEUE · {failed} FAILED"
                color = c["error"]
            elif total and completed == total:
                text = "QUEUE · COMPLETE"
                color = c["success"]
        label_color = color if color != c["text_dim"] else c["text_muted"]
        state = (text, label_color, color, c["topbar"])
        if not self._topbar_status_guard.changed(state):
            return
        try:
            label.configure(text=text, text_color=label_color)
            if getattr(self, "_topbar_dot_bg", None) != c["topbar"]:
                dot.configure(bg=c["topbar"])
                self._topbar_dot_bg = c["topbar"]
            # Keep one oval item and recolour it; delete and recreate only once.
            item = getattr(self, "_topbar_dot_item", None)
            if item is None:
                dot.delete("all")
                self._topbar_dot_item = dot.create_oval(1, 1, 9, 9, fill=color, outline="")
                self._topbar_dot_color = color
            elif getattr(self, "_topbar_dot_color", None) != color:
                dot.itemconfigure(item, fill=color)
                self._topbar_dot_color = color
        except Exception:
            pass
