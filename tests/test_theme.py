"""Tests for the design looks, their palettes and look preference storage."""

from __future__ import annotations

import json
import os
import re
import tempfile
import tkinter as tk
import unittest
from unittest import mock

from vikingfile_resolver.theme import (
    ACCENTS,
    ACCENT_ORDER,
    LOOK_LABELS,
    LOOK_ORDER,
    LOOKS,
    _ALIASES,
    active_style,
    build_retint_map,
    card_inset,
    load_prefs,
    look_accent,
    look_mode,
    look_palette,
    look_style,
    normalize_accent,
    normalize_look,
    normalize_theme,
    palette_for,
    save_prefs,
    set_active_look,
    surface_color,
    ui_prefs_path,
)

_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")
_LOOK_KEYS = {"label", "note", "mode", "accent", "style", "palette"}
_STYLE_KEYS = {
    "shell",
    "cards",
    "radius",
    "radius_card",
    "radius_control",
    "card_pad_x",
    "nav_width",
}
_LOOK_ONLY_KEYS = {"card_border", "card_highlight", "sidebar_border", "pill_gloss"}
_ACCENT_KEYS = {
    "accent",
    "accent_hover",
    "accent_soft",
    "accent_border",
    "accent_text",
    "on_accent",
    "selection",
}


def _luminance(value: str) -> float:
    raw = value.lstrip("#")
    channels = [int(raw[index : index + 2], 16) / 255 for index in (0, 2, 4)]
    linear = [
        channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4
        for channel in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(first: str, second: str) -> float:
    high = max(_luminance(first), _luminance(second))
    low = min(_luminance(first), _luminance(second))
    return (high + 0.05) / (low + 0.05)


class LookDefinitionTests(unittest.TestCase):
    def test_look_ids_order_and_labels(self) -> None:
        self.assertEqual(LOOK_ORDER, ("ember", "aurora", "tide", "prism"))
        self.assertEqual(set(LOOKS), set(LOOK_ORDER))
        self.assertEqual(list(LOOKS), list(LOOK_ORDER))
        self.assertEqual(LOOK_LABELS["classic"], "Classic")
        labels = [LOOK_LABELS[look_id] for look_id in LOOK_ORDER]
        self.assertEqual(len(set(labels)), len(labels))
        for look_id in LOOK_ORDER:
            self.assertEqual(LOOK_LABELS[look_id], LOOKS[look_id]["label"])

    def test_look_metadata_is_complete(self) -> None:
        for look_id, look in LOOKS.items():
            with self.subTest(look=look_id):
                self.assertEqual(set(look), _LOOK_KEYS)
                self.assertIsInstance(look["label"], str)
                self.assertTrue(look["label"])
                self.assertIsInstance(look["note"], str)
                self.assertTrue(look["note"])
                self.assertIn(look["mode"], {"light", "dark"})
                self.assertIn(look["accent"], ACCENTS)

    def test_look_styles_are_complete(self) -> None:
        for look_id, look in LOOKS.items():
            with self.subTest(look=look_id):
                style = look["style"]
                self.assertIsInstance(style, dict)
                self.assertEqual(set(style), _STYLE_KEYS)
                self.assertIn(style["shell"], {"sidebar", "card", "rail", "dock"})
                self.assertIsInstance(style["cards"], bool)
                for key in ("radius", "radius_card", "radius_control", "card_pad_x", "nav_width"):
                    self.assertIsInstance(style[key], int, key)
                    self.assertGreaterEqual(style[key], 0, key)
                if style["shell"] == "dock":
                    self.assertEqual(style["nav_width"], 0)
                else:
                    self.assertGreater(style["nav_width"], 0)
                self.assertEqual(look_style(look_id), style)

    def test_each_look_palette_covers_every_theme_role(self) -> None:
        base_roles = set(palette_for("light", "ember")) - set(_ALIASES)
        for look_id, look in LOOKS.items():
            with self.subTest(look=look_id):
                raw = look["palette"]
                self.assertEqual(set(raw), base_roles | _LOOK_ONLY_KEYS)
                self.assertEqual(
                    set(look_palette(look_id)),
                    set(palette_for("light", "ember")) | _LOOK_ONLY_KEYS,
                )

    def test_each_look_palette_values_are_hex_colours(self) -> None:
        for look_id, look in LOOKS.items():
            with self.subTest(look=look_id):
                for key, value in look["palette"].items():
                    self.assertIsInstance(value, str, key)
                    self.assertRegex(value, _HEX, f"{look_id}.{key}")

    def test_each_look_palette_aliases_match_targets(self) -> None:
        for look_id in LOOK_ORDER:
            palette = look_palette(look_id)
            with self.subTest(look=look_id):
                for alias, target in _ALIASES.items():
                    self.assertIn(alias, palette)
                    self.assertEqual(palette[alias], palette[target], alias)

    def test_each_look_palette_keeps_text_readable(self) -> None:
        for look_id, look in LOOKS.items():
            palette = look["palette"]
            with self.subTest(look=look_id):
                background = _luminance(palette["bg"])
                if look["mode"] == "dark":
                    self.assertLess(background, 0.05)
                else:
                    self.assertGreater(background, 0.6)
                self.assertGreaterEqual(_contrast(palette["text"], palette["bg"]), 7.0)
                self.assertGreaterEqual(_contrast(palette["text"], palette["panel"]), 7.0)
                self.assertGreaterEqual(_contrast(palette["text_muted"], palette["bg"]), 4.0)
                self.assertGreaterEqual(_contrast(palette["on_accent"], palette["accent"]), 3.0)


class LookHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        set_active_look("classic")
        self.addCleanup(set_active_look, "classic")

    def test_normalize_look_accepts_known_ids_and_falls_back(self) -> None:
        for look_id in LOOK_ORDER:
            self.assertEqual(normalize_look(look_id), look_id)
            self.assertEqual(normalize_look(f"  {look_id.upper()} "), look_id)
        for value in (None, "", "classic", " Classic ", "neon", "0", 5):
            self.assertEqual(normalize_look(value), "classic", repr(value))  # type: ignore[arg-type]

    def test_look_mode_and_accent_for_each_look(self) -> None:
        expected_modes = {"ember": "light", "aurora": "dark", "tide": "light", "prism": "dark"}
        expected_accents = {"ember": "ember", "aurora": "ember", "tide": "tide", "prism": "cobalt"}
        for look_id in LOOK_ORDER:
            self.assertEqual(look_mode(look_id), expected_modes[look_id])
            self.assertEqual(look_accent(look_id), expected_accents[look_id])
        for value in ("classic", "neon", None):
            self.assertEqual(look_mode(value), "light")
            self.assertEqual(look_accent(value), "ember")

    def test_look_style_resolves_look_and_classic(self) -> None:
        classic = look_style("classic")
        self.assertEqual(classic["shell"], "sidebar")
        self.assertFalse(classic["cards"])
        self.assertEqual(classic["nav_width"], 226)
        for look_id in LOOK_ORDER:
            self.assertIs(look_style(look_id), LOOKS[look_id]["style"])
        self.assertIs(look_style(None), classic)
        set_active_look("tide")
        self.assertIs(look_style(), LOOKS["tide"]["style"])
        self.assertIs(active_style(), LOOKS["tide"]["style"])
        self.assertEqual(look_style("unknown")["shell"], "sidebar")

    def test_active_look_drives_active_style_and_surface(self) -> None:
        palette = palette_for("light", "ember")
        self.assertEqual(surface_color(palette), palette["bg"])
        self.assertEqual(card_inset(), 0)
        for look_id in LOOK_ORDER:
            set_active_look(look_id)
            style = LOOKS[look_id]["style"]
            self.assertIs(active_style(), style)
            self.assertEqual(surface_color(palette), palette["panel"])
            self.assertEqual(card_inset(), int(style["card_pad_x"]) * 2)
        set_active_look("classic")
        self.assertEqual(surface_color(palette), palette["bg"])

    def test_look_palette_falls_back_to_light_ember_and_is_cached(self) -> None:
        self.assertEqual(look_palette("classic"), palette_for("light", "ember"))
        self.assertEqual(look_palette("unknown"), palette_for("light", "ember"))
        first = look_palette("ember")
        self.assertIs(first, look_palette("ember"))
        for look_id in LOOK_ORDER:
            self.assertIs(look_palette(look_id), look_palette(look_id))

    def test_card_inset_matches_active_style(self) -> None:
        self.assertEqual(card_inset(), 0)
        self.assertEqual(card_inset(look_style("classic")), 0)
        for look_id in LOOK_ORDER:
            style = LOOKS[look_id]["style"]
            self.assertEqual(card_inset(style), style["card_pad_x"] * 2, look_id)
            set_active_look(look_id)
            self.assertEqual(card_inset(), style["card_pad_x"] * 2, look_id)
        set_active_look("classic")
        self.assertEqual(card_inset(), 0)

    def test_build_retint_map_maps_roles_and_skips_conflicts(self) -> None:
        old = {"bg": "#111111", "text": "#222222", "note": "plain", "rule": "#111111"}
        new = {"bg": "#AAAAAA", "text": "#BBBBBB", "note": "#CCCCCC", "rule": "#DDDDDD"}
        mapping = build_retint_map(old, new)
        self.assertEqual(mapping["#111111"], "#AAAAAA")
        self.assertEqual(mapping["#222222"], "#BBBBBB")
        self.assertEqual(len(mapping), 2)
        self.assertNotIn("PLAIN", mapping)
        self.assertEqual(build_retint_map({}, new), {})
        self.assertEqual(build_retint_map({"bg": "#111111"}, {"bg": "red"}), {})
        self.assertEqual(build_retint_map({"bg": "red"}, {"bg": "#AAAAAA"}), {})


class ThemePaletteTests(unittest.TestCase):
    def test_palette_for_has_every_role_and_alias(self) -> None:
        theme_roles = set(palette_for("light", "ember")) - set(_ALIASES)
        for mode in ("light", "dark"):
            for accent in ACCENT_ORDER:
                palette = palette_for(mode, accent)
                with self.subTest(mode=mode, accent=accent):
                    self.assertEqual(set(palette), theme_roles | set(_ALIASES))
                    for alias, target in _ALIASES.items():
                        self.assertEqual(palette[alias], palette[target], alias)

    def test_palette_for_applies_each_accent_preset(self) -> None:
        for mode in ("light", "dark"):
            for accent in ACCENT_ORDER:
                palette = palette_for(mode, accent)
                preset = ACCENTS[accent][mode]
                with self.subTest(mode=mode, accent=accent):
                    for key in _ACCENT_KEYS:
                        self.assertEqual(palette[key], preset[key], key)
                    self.assertEqual(palette["accent_fg"], preset["on_accent"])

    def test_palette_for_normalizes_theme_and_accent(self) -> None:
        self.assertEqual(palette_for("sepia", "neon"), palette_for("light", "ember"))
        self.assertEqual(palette_for(" DARK ", " Moss "), palette_for("dark", "moss"))
        self.assertIs(palette_for("dark", "tide"), palette_for("dark", "tide"))

    def test_accents_are_complete_hex_presets(self) -> None:
        self.assertEqual(tuple(ACCENTS), ACCENT_ORDER)
        self.assertEqual(set(ACCENT_ORDER), {"ember", "tide", "cobalt", "moss"})
        for accent_id, preset in ACCENTS.items():
            with self.subTest(accent=accent_id):
                self.assertEqual(set(preset), {"label", "note", "light", "dark"})
                self.assertTrue(preset["label"])
                self.assertTrue(preset["note"])
                for mode in ("light", "dark"):
                    self.assertEqual(set(preset[mode]), _ACCENT_KEYS)
                    for key, value in preset[mode].items():
                        self.assertRegex(value, _HEX, f"{accent_id}.{mode}.{key}")

    def test_normalize_theme_and_accent(self) -> None:
        self.assertEqual(normalize_theme("dark"), "dark")
        self.assertEqual(normalize_theme(" LIGHT "), "light")
        for value in (None, "", "sepia", 3):
            self.assertEqual(normalize_theme(value), "light")  # type: ignore[arg-type]
        self.assertEqual(normalize_accent("tide"), "tide")
        self.assertEqual(normalize_accent(" COBALT "), "cobalt")
        for value in (None, "", "neon", 3):
            self.assertEqual(normalize_accent(value), "ember")  # type: ignore[arg-type]


class AppearanceSkipRootTests(unittest.TestCase):
    def test_hidden_benchmark_page_is_skipped_during_mode_change(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver.appearance import AppearanceMixin

        pages = {key: object() for key in ("overview", "benchmark", "queue")}
        fake = SimpleNamespace(
            _pages=pages,
            _active_tab="overview",
            _overview_rebuild_pending=False,
        )
        roots = AppearanceMixin._appearance_skip_roots(fake)
        self.assertIn(pages["benchmark"], roots)
        self.assertIn(pages["queue"], roots)
        self.assertNotIn(pages["overview"], roots)
        # Another active page redraws; a hidden Overview page is skipped only
        # when its style rebuild is pending.
        fake._active_tab = "queue"
        roots = AppearanceMixin._appearance_skip_roots(fake)
        self.assertNotIn(pages["queue"], roots)
        self.assertIn(pages["benchmark"], roots)
        self.assertNotIn(pages["overview"], roots)
        fake._overview_rebuild_pending = True
        self.assertIn(pages["overview"], AppearanceMixin._appearance_skip_roots(fake))

    def test_active_benchmark_page_is_skipped_during_mode_change(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver.appearance import AppearanceMixin

        pages = {key: object() for key in ("overview", "benchmark", "queue")}
        fake = SimpleNamespace(
            _pages=pages,
            _active_tab="benchmark",
            _overview_rebuild_pending=False,
        )
        roots = AppearanceMixin._appearance_skip_roots(fake)
        # apply_theme() retints the active Benchmark page right after the
        # mode change, so its old widgets do not redraw for the mode first.
        self.assertIn(pages["benchmark"], roots)
        self.assertIn(pages["queue"], roots)
        self.assertNotIn(pages["overview"], roots)
        fake._overview_rebuild_pending = True
        roots = AppearanceMixin._appearance_skip_roots(fake)
        self.assertIn(pages["benchmark"], roots)
        self.assertIn(pages["overview"], roots)

    def test_shell_chrome_is_skipped_during_mode_change(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver.appearance import AppearanceMixin

        topbar, nav_host, dock_slot = object(), object(), object()
        fake = SimpleNamespace(
            _pages={},
            _active_tab="overview",
            _overview_rebuild_pending=False,
            topbar=topbar,
            _nav_host=nav_host,
            nav_dock_slot=dock_slot,
        )
        roots = AppearanceMixin._appearance_skip_roots(fake)
        self.assertEqual(roots, [topbar, nav_host, dock_slot])

    def test_running_benchmark_applies_pending_theme_on_show(self) -> None:
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        applied: list[tuple[object, ...]] = []
        hooks: list[str] = []
        fake = SimpleNamespace(
            _closed=False,
            _running=True,
            _pending_theme=("dark", "ember", {"bg": "#000000"}),
        )

        def apply_theme(*args: object) -> None:
            applied.append(args)
            hooks.append("apply")
            fake._pending_theme = None

        fake.apply_theme = apply_theme
        fake._apply_pending_theme = MethodType(BenchmarkPanel._apply_pending_theme, fake)
        fake._retint_visible_sections = lambda: hooks.append("visible")
        fake._schedule_visible_theme_check = lambda: hooks.append("schedule")
        fake.refresh_managers = lambda: self.fail("refresh_managers called during a run")
        fake._sync_handoff_from_result = lambda: self.fail("handoff sync called during a run")
        BenchmarkPanel.on_show(fake)
        self.assertEqual(applied, [("dark", "ember", {"bg": "#000000"})])
        self.assertEqual(hooks, ["apply", "visible", "schedule"])
        self.assertIsNone(fake._pending_theme)


class PageWrapRefreshTests(unittest.TestCase):
    def test_refresh_page_wraps_skips_current_width_unless_forced(self) -> None:
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver.ui import App

        calls: dict[str, list[int]] = {}
        pages = {
            key: SimpleNamespace(
                on_resize=lambda width, _key=key: calls.setdefault(_key, []).append(width)
            )
            for key in ("overview", "resolver", "benchmark", "managers")
        }
        fake = SimpleNamespace(
            _pages=pages,
            _page_resize_widths={"overview": 1000, "benchmark": 1000, "managers": 900},
            _content_width=lambda: 1000,
        )
        fake._resize_page = MethodType(App._resize_page, fake)
        App._refresh_page_wraps(fake)
        # An unchanged width skips its resize; a stale width updates once.
        self.assertEqual(calls, {"managers": [1000]})
        self.assertEqual(fake._page_resize_widths["managers"], 1000)
        self.assertNotIn("resolver", fake._page_resize_widths)
        calls.clear()
        App._refresh_page_wraps(fake, force=True)
        self.assertEqual(
            calls,
            {"overview": [1000], "benchmark": [1000], "managers": [1000]},
        )
        self.assertNotIn("resolver", calls)


class AppearanceWrapDispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        set_active_look("classic")
        self.addCleanup(set_active_look, "classic")

    def _apply(
        self,
        *,
        look: str,
        old_look: str,
        theme: str,
        old_theme: str,
        accent: str,
        active: str = "managers",
        retint: bool = False,
    ):
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver.appearance import AppearanceMixin
        from vikingfile_resolver.ui import App

        page_calls: list[bool] = []
        page = SimpleNamespace(
            _palette_dirty=True,
            _retint_on_theme=retint,
            apply_palette=lambda c, rebuild=False: page_calls.append(rebuild),
            apply_theme=lambda theme, accent, palette=None, rebuild=True: None,
            defer_theme=lambda theme, accent, palette=None, rebuild=True: None,
            on_show=lambda: None,
        )
        old_palette = (
            look_palette(old_look)
            if old_look != "classic"
            else palette_for(old_theme, accent)
        )
        fake = SimpleNamespace(
            _look=look,
            _theme=theme,
            _accent=accent,
            _style=look_style(old_look),
            _ctk_mode=theme,
            _active_tab=active,
            _pages={active: page},
            _page_resize_widths={active: 1000, "hosts": 1000},
            palette=old_palette,
            managers_panel=page if active == "managers" else None,
            overview_panel=page if active == "overview" else None,
            hosts_panel=None,
            history_panel=None,
            analytics_panel=None,
            batch_inspector_panel=None,
            download_tools_panel=None,
            settings_panel=None,
            topbar=object(),
            _clipboard_enabled=False,
            _extensions_enabled=False,
            _updates_enabled=False,
            _result=None,
            _overview_rebuild_pending=False,
            calls=[],
        )
        if active == "queue":
            fake.queue_panel = page
        if active == "benchmark":
            fake.benchmark_panel = page
        fake._active_palette = MethodType(AppearanceMixin._active_palette, fake)
        fake._look_palette_arg = MethodType(AppearanceMixin._look_palette_arg, fake)
        fake._invalidate_page_resize = MethodType(App._invalidate_page_resize, fake)
        fake.configure = lambda **kwargs: None
        fake._draw_ext_tile = lambda result: None
        fake._retint_shell = lambda mapping: None
        fake._build_shell = lambda: None
        fake._sync_theme_pending = lambda: None
        fake._refresh_page_wraps = lambda **kwargs: fake.calls.append(kwargs)
        with mock.patch("vikingfile_resolver.appearance.save_prefs"):
            with mock.patch("vikingfile_resolver.appearance.set_active_look"):
                AppearanceMixin._apply_appearance(fake, old_palette)
        fake.page_calls = page_calls
        return fake

    def test_theme_switch_skips_forced_wraps_and_resizes_rebuilt_page(self) -> None:
        fake = self._apply(
            look="classic", old_look="classic", theme="dark", old_theme="light", accent="ember"
        )
        self.assertEqual(fake.calls, [{"force": False}])
        self.assertNotIn("managers", fake._page_resize_widths)
        self.assertEqual(fake._page_resize_widths.get("hosts"), 1000)

    def test_overview_retint_resizes_for_refreshed_labels(self) -> None:
        fake = self._apply(
            look="classic",
            old_look="classic",
            theme="dark",
            old_theme="light",
            accent="ember",
            active="overview",
        )
        self.assertEqual(fake.calls, [{"force": False}])
        self.assertNotIn("overview", fake._page_resize_widths)
        self.assertEqual(fake._page_resize_widths.get("hosts"), 1000)

    def test_queue_rebuild_resets_width_and_benchmark_retint_keeps_it(self) -> None:
        queue_fake = self._apply(
            look="classic",
            old_look="classic",
            theme="dark",
            old_theme="light",
            accent="ember",
            active="queue",
        )
        self.assertEqual(queue_fake.calls, [{"force": False}])
        self.assertNotIn("queue", queue_fake._page_resize_widths)
        benchmark_fake = self._apply(
            look="classic",
            old_look="classic",
            theme="dark",
            old_theme="light",
            accent="ember",
            active="benchmark",
        )
        self.assertEqual(benchmark_fake.calls, [{"force": False}])
        self.assertEqual(benchmark_fake._page_resize_widths.get("benchmark"), 1000)

    def test_queue_pure_switch_retints_and_keeps_width(self) -> None:
        pure = self._apply(
            look="classic",
            old_look="classic",
            theme="dark",
            old_theme="light",
            accent="ember",
            active="queue",
            retint=True,
        )
        self.assertEqual(pure.calls, [{"force": False}])
        self.assertEqual(pure._page_resize_widths.get("queue"), 1000)
        look = self._apply(
            look="ember",
            old_look="classic",
            theme="light",
            old_theme="light",
            accent="ember",
            active="queue",
            retint=True,
        )
        self.assertEqual(look.calls, [{"force": True}])
        self.assertNotIn("queue", look._page_resize_widths)

    def test_look_switch_forces_wraps_only_when_card_insets_change(self) -> None:
        classic_to_look = self._apply(
            look="ember", old_look="classic", theme="light", old_theme="light", accent="ember"
        )
        self.assertEqual(classic_to_look.calls, [{"force": True}])
        look_to_look = self._apply(
            look="tide", old_look="ember", theme="light", old_theme="light", accent="tide"
        )
        self.assertEqual(look_to_look.calls, [{"force": False}])
        self.assertNotIn("managers", look_to_look._page_resize_widths)

    def test_pure_switch_retints_retint_page_and_keeps_its_width(self) -> None:
        fake = self._apply(
            look="classic",
            old_look="classic",
            theme="dark",
            old_theme="light",
            accent="ember",
            retint=True,
        )
        self.assertEqual(fake.page_calls, [False])
        self.assertEqual(fake._page_resize_widths.get("managers"), 1000)
        self.assertFalse(fake.managers_panel._palette_rebuild)
        self.assertEqual(fake.calls, [{"force": False}])

    def test_look_switch_rebuilds_retint_page_and_resets_its_width(self) -> None:
        fake = self._apply(
            look="ember",
            old_look="classic",
            theme="light",
            old_theme="light",
            accent="ember",
            retint=True,
        )
        self.assertEqual(fake.page_calls, [True])
        self.assertTrue(fake.managers_panel._palette_rebuild)
        self.assertNotIn("managers", fake._page_resize_widths)
        self.assertEqual(fake.calls, [{"force": True}])


class HiddenThemeRetintTests(unittest.TestCase):
    def _rebuild(
        self, *, rebuild: bool
    ) -> tuple[SimpleNamespace, list[bool], list[tuple[str, int, bool]], dict[str, object]]:
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver.ui import App

        calls: list[bool] = []
        resized: list[tuple[str, int, bool]] = []
        warmed = {"value": None}

        def warm_up() -> None:
            warmed["value"] = "done"

        page = SimpleNamespace(
            _palette_dirty=True,
            _palette_rebuild=rebuild,
            _retint_on_theme=True,
            apply_palette=lambda c, rebuild=True: calls.append(rebuild),
            warm_up=warm_up,
        )
        fake = SimpleNamespace(
            _theme_pending={"managers"},
            _pages={"managers": page},
            _active_tab="benchmark",
            _content_width=lambda: 1000,
            _resize_page=lambda key, width, force=False: resized.append((key, width, force)),
            _warm_content_key=None,
            _overview_rebuild_pending=False,
            _resolver_needs_rebuild=False,
            palette={"bg": "#FFFFFF"},
            _theme="light",
            _accent="ember",
            _look_palette_arg=lambda: None,
            _rebuild_resolver_content=lambda: None,
            _warm_skipped=set(),
        )
        fake._rebuild_hidden_page_theme = MethodType(App._rebuild_hidden_page_theme, fake)
        return fake, calls, resized, warmed

    def test_hidden_pure_theme_rebuild_retints_without_resize_or_warm(self) -> None:
        fake, calls, resized, warmed = self._rebuild(rebuild=False)
        fake._rebuild_hidden_page_theme("managers")
        self.assertEqual(calls, [False])
        self.assertEqual(resized, [])
        self.assertIsNone(fake._warm_content_key)
        self.assertEqual(warmed["value"], None)
        self.assertFalse(fake._pages["managers"]._palette_dirty)
        self.assertEqual(fake._theme_pending, set())

    def test_hidden_look_rebuild_still_resizes_and_warms(self) -> None:
        fake, calls, resized, warmed = self._rebuild(rebuild=True)
        fake._rebuild_hidden_page_theme("managers")
        self.assertEqual(calls, [True])
        self.assertEqual(resized, [("managers", 1000, True)])
        self.assertEqual(fake._warm_content_key, "managers")
        self.assertEqual(warmed["value"], None)
        self.assertFalse(fake._pages["managers"]._palette_dirty)


class ResolverThemeDispatchTests(unittest.TestCase):
    def test_pending_pure_switch_retints_and_look_change_rebuilds(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver.ui import App

        old = palette_for("dark", "ember")
        new = palette_for("light", "moss")
        calls: list[tuple[object, ...]] = []
        fake = SimpleNamespace(
            palette=new,
            _resolver_palette_rebuild=False,
            _resolver_old_palette=old,
            _resolver_needs_rebuild=True,
        )
        fake._retint_resolver_content = lambda mapping: calls.append(("retint", mapping)) or True
        fake._rebuild_resolver_content = lambda: calls.append(("rebuild",))
        App._apply_resolver_theme(fake)
        self.assertEqual(calls, [("retint", build_retint_map(old, new))])
        self.assertFalse(fake._resolver_needs_rebuild)
        self.assertFalse(fake._resolver_palette_rebuild)
        self.assertIsNone(fake._resolver_old_palette)

        # A failed retint falls back to a rebuild.
        calls.clear()
        fake._resolver_palette_rebuild = False
        fake._resolver_old_palette = old
        fake._resolver_needs_rebuild = True
        fake._retint_resolver_content = lambda mapping: calls.append(("retint", mapping)) or False
        App._apply_resolver_theme(fake)
        self.assertEqual(calls, [("retint", build_retint_map(old, new)), ("rebuild",)])
        self.assertFalse(fake._resolver_needs_rebuild)

        # A look change rebuilds without a retint.
        calls.clear()
        fake._resolver_palette_rebuild = True
        fake._resolver_old_palette = old
        fake._resolver_needs_rebuild = True
        App._apply_resolver_theme(fake)
        self.assertEqual(calls, [("rebuild",)])
        self.assertFalse(fake._resolver_needs_rebuild)

    def test_hidden_resolver_idle_step_uses_pending_theme_helper(self) -> None:
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver.ui import App

        fake = SimpleNamespace(
            _theme_pending={"resolver"},
            _pages={"resolver": object()},
            _active_tab="settings",
            _resolver_needs_rebuild=True,
            _content_width=lambda: 1000,
            calls=[],
        )
        fake._apply_resolver_theme = lambda: fake.calls.append("apply")
        App._rebuild_hidden_page_theme(fake, "resolver")
        self.assertEqual(fake.calls, ["apply"])
        self.assertEqual(fake._theme_pending, set())


class ResolverSettingsAppearanceTests(unittest.TestCase):
    def setUp(self) -> None:
        set_active_look("classic")
        self.addCleanup(set_active_look, "classic")

    def _apply(
        self,
        *,
        active: str,
        look: str = "classic",
        old_look: str = "classic",
        theme: str = "light",
        old_theme: str = "dark",
        accent: str = "moss",
        old_accent: str = "ember",
        retint: bool = True,
        resolver_retint: bool = True,
    ):
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver.appearance import AppearanceMixin
        from vikingfile_resolver.ui import App

        old_palette = (
            look_palette(old_look)
            if old_look != "classic"
            else palette_for(old_theme, old_accent)
        )
        page_calls: list[bool] = []
        page = SimpleNamespace(
            _palette_dirty=True,
            _retint_on_theme=retint,
            apply_palette=lambda c, rebuild=False: page_calls.append(rebuild),
            on_show=lambda: None,
        )
        fake = SimpleNamespace(
            _look=look,
            _theme=theme,
            _accent=accent,
            _style=look_style(old_look),
            _ctk_mode=theme,
            _active_tab=active,
            _pages={active: page, **({} if active == "resolver" else {"resolver": object()})},
            _page_resize_widths={active: 1000, "hosts": 1000},
            palette=old_palette,
            managers_panel=None,
            overview_panel=None,
            hosts_panel=None,
            history_panel=None,
            analytics_panel=None,
            batch_inspector_panel=None,
            download_tools_panel=None,
            settings_panel=page if active == "settings" else None,
            topbar=object(),
            content=object(),
            _clipboard_enabled=False,
            _extensions_enabled=False,
            _updates_enabled=False,
            _result=None,
            _overview_rebuild_pending=False,
            _hidden_rebuild_pending=set(),
            calls=[],
            resolver_calls=[],
            _resolver_needs_rebuild=False,
            _resolver_palette_rebuild=False,
            _resolver_old_palette=None,
        )
        fake._retint_resolver_content = (
            lambda mapping: fake.resolver_calls.append(("retint", mapping)) or resolver_retint
        )
        fake._rebuild_resolver_content = lambda: fake.resolver_calls.append(("rebuild",))
        fake._active_palette = MethodType(AppearanceMixin._active_palette, fake)
        fake._look_palette_arg = MethodType(AppearanceMixin._look_palette_arg, fake)
        fake._invalidate_page_resize = MethodType(App._invalidate_page_resize, fake)
        fake.configure = lambda **kwargs: None
        fake._draw_ext_tile = lambda result: None
        fake._retint_shell = lambda mapping: None
        fake._build_shell = lambda: None
        fake._sync_theme_pending = lambda: None
        fake._refresh_page_wraps = lambda **kwargs: fake.calls.append(kwargs)
        with mock.patch("vikingfile_resolver.appearance.save_prefs"):
            with mock.patch("vikingfile_resolver.appearance.set_active_look"):
                AppearanceMixin._apply_appearance(fake, old_palette)
        fake.page_calls = page_calls
        return fake

    def test_active_resolver_pure_switch_retints_and_look_change_rebuilds(self) -> None:
        old = palette_for("dark", "ember")
        fake = self._apply(active="resolver")
        self.assertEqual(
            fake.resolver_calls,
            [("retint", build_retint_map(old, palette_for("light", "moss")))],
        )
        self.assertFalse(fake._resolver_needs_rebuild)
        self.assertIsNone(fake._resolver_old_palette)
        failed = self._apply(active="resolver", resolver_retint=False)
        self.assertEqual([call[0] for call in failed.resolver_calls], ["retint", "rebuild"])
        look = self._apply(
            active="resolver",
            look="ember",
            old_look="classic",
            theme="dark",
            old_theme="dark",
            accent="ember",
            old_accent="ember",
        )
        self.assertEqual(look.resolver_calls, [("rebuild",)])

    def test_active_settings_pure_switch_retints_and_look_change_rebuilds(self) -> None:
        old = palette_for("dark", "ember")
        fake = self._apply(active="settings")
        self.assertEqual(fake.page_calls, [False])
        self.assertEqual(fake._page_resize_widths.get("settings"), 1000)
        self.assertEqual(fake.calls, [{"force": False}])
        self.assertTrue(fake._resolver_needs_rebuild)
        self.assertFalse(fake._resolver_palette_rebuild)
        self.assertEqual(fake._resolver_old_palette, old)
        self.assertEqual(fake.resolver_calls, [])
        look = self._apply(
            active="settings",
            look="ember",
            old_look="classic",
            theme="dark",
            old_theme="dark",
            accent="ember",
            old_accent="ember",
        )
        self.assertEqual(look.page_calls, [True])
        self.assertNotIn("settings", look._page_resize_widths)
        self.assertEqual(look.calls, [{"force": True}])

    def test_hidden_resolver_keeps_original_palette_and_look_switch_marks_rebuild(self) -> None:
        from vikingfile_resolver.appearance import AppearanceMixin

        old = palette_for("dark", "ember")
        fake = self._apply(active="settings")
        first_palette = dict(fake.palette)
        self.assertEqual(fake._resolver_old_palette, old)
        self.assertFalse(fake._resolver_palette_rebuild)
        self.assertNotIn("resolver", fake._hidden_rebuild_pending)
        # A second pure switch keeps the palette on screen as the retint source.
        fake._theme = "dark"
        fake._accent = "moss"
        fake._ctk_mode = "dark"
        with mock.patch("vikingfile_resolver.appearance.save_prefs"):
            with mock.patch("vikingfile_resolver.appearance.set_active_look"):
                AppearanceMixin._apply_appearance(fake, first_palette)
        self.assertEqual(fake._resolver_old_palette, old)
        self.assertFalse(fake._resolver_palette_rebuild)
        self.assertTrue(fake._resolver_needs_rebuild)
        # A look change while hidden stays a rebuild even if a pure switch follows.
        second_palette = dict(fake.palette)
        fake._look = "ember"
        fake._theme = look_mode("ember")
        fake._accent = look_accent("ember")
        fake._ctk_mode = fake._theme
        with mock.patch("vikingfile_resolver.appearance.save_prefs"):
            with mock.patch("vikingfile_resolver.appearance.set_active_look"):
                AppearanceMixin._apply_appearance(fake, second_palette)
        self.assertTrue(fake._resolver_palette_rebuild)
        self.assertIn("resolver", fake._hidden_rebuild_pending)
        third_palette = dict(fake.palette)
        fake._look = "classic"
        fake._theme = "light"
        fake._accent = "ember"
        fake._ctk_mode = "light"
        with mock.patch("vikingfile_resolver.appearance.save_prefs"):
            with mock.patch("vikingfile_resolver.appearance.set_active_look"):
                AppearanceMixin._apply_appearance(fake, third_palette)
        self.assertTrue(fake._resolver_palette_rebuild)
        self.assertTrue(fake._resolver_needs_rebuild)
        self.assertIn("resolver", fake._hidden_rebuild_pending)
        # A pure switch that stays in Classic keeps the pending look rebuild too.
        fourth_palette = dict(fake.palette)
        fake._theme = "dark"
        fake._ctk_mode = "dark"
        with mock.patch("vikingfile_resolver.appearance.save_prefs"):
            with mock.patch("vikingfile_resolver.appearance.set_active_look"):
                AppearanceMixin._apply_appearance(fake, fourth_palette)
        self.assertTrue(fake._resolver_palette_rebuild)
        self.assertTrue(fake._resolver_needs_rebuild)
        self.assertEqual(fake._resolver_old_palette, old)
        self.assertIn("resolver", fake._hidden_rebuild_pending)


class HiddenThemeDeferralTests(unittest.TestCase):
    def _sync_fake(self, pages: dict[str, object], hidden_rebuild: set[str], *, resolver_needs: bool = False):
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver.ui import App

        calls: list[int] = []
        fake = SimpleNamespace(
            _pages=pages,
            _active_tab="settings",
            _hidden_rebuild_pending=set(hidden_rebuild),
            _theme_pending=set(),
            _warm_content_key=None,
            _resolver_needs_rebuild=resolver_needs,
            _schedule_warm_pages=lambda delay=0: calls.append(delay),
        )
        fake._page_theme_pending = MethodType(App._page_theme_pending, fake)
        return fake, calls

    def test_pure_retints_wait_for_show_and_look_rebuilds_stay_in_idle(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver.ui import App

        pages = {
            "managers": SimpleNamespace(_palette_dirty=True, _palette_rebuild=False),
            "overview": SimpleNamespace(_palette_dirty=True),
            "queue": SimpleNamespace(_theme_dirty=True, _theme_rebuild=False),
            "benchmark": SimpleNamespace(_pending_theme=("light", "ember", None)),
            "resolver": object(),
        }
        pure, pure_calls = self._sync_fake(pages, set(), resolver_needs=True)
        App._sync_theme_pending(pure)
        self.assertEqual(pure._theme_pending, set())
        self.assertEqual(pure_calls, [])

        look, look_calls = self._sync_fake(
            pages,
            {"managers", "overview", "queue", "benchmark", "resolver"},
            resolver_needs=True,
        )
        App._sync_theme_pending(look)
        self.assertEqual(
            look._theme_pending,
            {"managers", "overview", "queue", "benchmark", "resolver"},
        )
        self.assertEqual(look_calls, [0])

        clean, clean_calls = self._sync_fake(
            {"managers": SimpleNamespace(_palette_dirty=False)}, {"managers"}
        )
        App._sync_theme_pending(clean)
        self.assertEqual(clean._theme_pending, set())
        self.assertEqual(clean._hidden_rebuild_pending, set())
        self.assertEqual(clean_calls, [])

    def test_pages_ready_waits_for_a_deferred_hidden_retint(self) -> None:
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver.ui import App

        pages = {
            key: SimpleNamespace(_palette_dirty=False, _theme_dirty=False, _pending_theme=None)
            for key in App.PAGE_KEYS
        }
        pages["managers"]._palette_dirty = True
        fake = SimpleNamespace(
            PAGE_KEYS=App.PAGE_KEYS,
            _pages=pages,
            _warm_content_key=None,
            _theme_pending=set(),
            _mapped_pages=set(pages),
            _active_tab="overview",
            _resolver_needs_rebuild=False,
        )
        fake._page_theme_pending = MethodType(App._page_theme_pending, fake)
        self.assertFalse(App.pages_ready(fake))
        pages["managers"]._palette_dirty = False
        self.assertTrue(App.pages_ready(fake))

    def test_hidden_page_pure_switch_defers_retint_and_look_keeps_rebuild(self) -> None:
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver.appearance import AppearanceMixin
        from vikingfile_resolver.ui import App

        active_calls: list[bool] = []
        hidden_calls: list[bool] = []
        active = SimpleNamespace(
            _palette_dirty=False,
            _palette_rebuild=False,
            _retint_on_theme=True,
            apply_palette=lambda c, rebuild=False: active_calls.append(rebuild),
            on_show=lambda: None,
        )
        hidden = SimpleNamespace(
            _palette_dirty=False,
            _palette_rebuild=False,
            _retint_on_theme=True,
            apply_palette=lambda c, rebuild=False: hidden_calls.append(rebuild),
            on_show=lambda: None,
        )
        old = palette_for("light", "ember")
        fake = SimpleNamespace(
            _look="classic",
            _theme="dark",
            _accent="ember",
            _style=look_style("classic"),
            _ctk_mode="light",
            _active_tab="settings",
            _pages={"settings": active, "managers": hidden},
            _page_resize_widths={},
            palette=old,
            managers_panel=hidden,
            overview_panel=None,
            hosts_panel=None,
            history_panel=None,
            analytics_panel=None,
            batch_inspector_panel=None,
            download_tools_panel=None,
            settings_panel=active,
            topbar=object(),
            _clipboard_enabled=False,
            _extensions_enabled=False,
            _updates_enabled=False,
            _result=None,
            _overview_rebuild_pending=False,
            _hidden_rebuild_pending=set(),
            calls=[],
        )
        fake._active_palette = MethodType(AppearanceMixin._active_palette, fake)
        fake._look_palette_arg = MethodType(AppearanceMixin._look_palette_arg, fake)
        fake._invalidate_page_resize = MethodType(App._invalidate_page_resize, fake)
        fake.configure = lambda **kwargs: None
        fake._draw_ext_tile = lambda result: None
        fake._retint_shell = lambda mapping: None
        fake._build_shell = lambda: None
        fake._sync_theme_pending = lambda: None
        fake._refresh_page_wraps = lambda **kwargs: fake.calls.append(kwargs)

        def apply(old_palette: dict[str, str]) -> None:
            with mock.patch("vikingfile_resolver.appearance.save_prefs"):
                with mock.patch("vikingfile_resolver.appearance.set_active_look"):
                    AppearanceMixin._apply_appearance(fake, old_palette)

        apply(old)
        self.assertEqual(active_calls, [False])
        self.assertTrue(hidden._palette_dirty)
        self.assertFalse(hidden._palette_rebuild)
        self.assertEqual(hidden_calls, [])
        self.assertNotIn("managers", fake._hidden_rebuild_pending)

        second = dict(fake.palette)
        fake._look = "ember"
        fake._theme = look_mode("ember")
        fake._accent = look_accent("ember")
        fake._ctk_mode = fake._theme
        apply(second)
        self.assertTrue(hidden._palette_dirty)
        self.assertTrue(hidden._palette_rebuild)
        self.assertIn("managers", fake._hidden_rebuild_pending)

        third = dict(fake.palette)
        fake._look = "classic"
        fake._theme = "dark"
        fake._accent = "ember"
        fake._ctk_mode = "dark"
        apply(third)
        self.assertTrue(hidden._palette_rebuild)
        self.assertIn("managers", fake._hidden_rebuild_pending)

        fourth = dict(fake.palette)
        fake._theme = "light"
        fake._accent = "moss"
        fake._ctk_mode = "light"
        apply(fourth)
        self.assertTrue(hidden._palette_dirty)
        self.assertTrue(hidden._palette_rebuild)
        self.assertIn("managers", fake._hidden_rebuild_pending)


class _TkRootTestCase(unittest.TestCase):
    """Draw real widgets with a hidden Tk root; skip when no display is available."""

    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
            self.root.withdraw()
        except tk.TclError as exc:  # pragma: no cover - depends on the display
            self.skipTest(f"Tk is not available: {exc}")
        from vikingfile_resolver.tk_speedups import install_tk_speedups

        install_tk_speedups()

    def tearDown(self) -> None:
        from customtkinter.windows.widgets.appearance_mode.appearance_mode_tracker import (
            AppearanceModeTracker,
        )

        try:
            self.root.destroy()
        except Exception:
            pass
        try:
            AppearanceModeTracker.app_list.remove(self.root)
        except ValueError:
            pass
        if not AppearanceModeTracker.app_list:
            AppearanceModeTracker.update_loop_running = False


class QueueThemeRetintTests(unittest.TestCase):
    def _fake_queue(self):
        from types import SimpleNamespace

        palette = palette_for("light", "ember")
        queue = SimpleNamespace(
            _retint_on_theme=True,
            _theme="light",
            _accent="ember",
            c=palette,
            _theme_dirty=False,
            _theme_rebuild=False,
            _theme_old_palette=None,
            configured=[],
            drawn=[],
            rebuilt=[],
        )
        queue.configure = lambda **kwargs: queue.configured.append(kwargs)
        queue._draw_status_strip = lambda: queue.drawn.append(True)
        queue._rebuild_for_theme = lambda: queue.rebuilt.append(True)
        return queue

    def test_pure_switch_retints_queue_and_clears_dirty_state(self) -> None:
        from vikingfile_resolver.queue_panel_lifecycle import QueuePanelLifecycleMixin

        queue = self._fake_queue()
        old_palette = dict(queue.c)
        new_palette = palette_for("dark", "ember")
        calls: list[tuple[object, dict[str, str]]] = []
        with mock.patch(
            "vikingfile_resolver.queue_panel_lifecycle.retint_tree",
            side_effect=lambda widget, mapping: calls.append((widget, mapping)),
        ):
            QueuePanelLifecycleMixin.apply_theme(
                queue, "dark", "ember", palette=new_palette, rebuild=False
            )
        self.assertIs(calls[0][0], queue)
        self.assertEqual(calls[0][1], build_retint_map(old_palette, new_palette))
        self.assertEqual(queue.c, new_palette)
        self.assertEqual(queue._theme, "dark")
        self.assertEqual(queue.rebuilt, [])
        self.assertEqual(queue.drawn, [True])
        self.assertEqual(queue.configured[0]["scrollbar_button_color"], new_palette["scroll"])
        self.assertEqual(
            queue.configured[0]["scrollbar_button_hover_color"], new_palette["scroll_hover"]
        )

    def test_deferred_pure_switch_maps_from_widget_palette_and_look_rebuilds(self) -> None:
        from vikingfile_resolver.queue_panel_lifecycle import QueuePanelLifecycleMixin

        queue = self._fake_queue()
        old_palette = dict(queue.c)
        light = palette_for("dark", "ember")
        QueuePanelLifecycleMixin.defer_theme(queue, "dark", "ember", palette=light, rebuild=False)
        self.assertTrue(queue._theme_dirty)
        self.assertEqual(queue.c, light)
        self.assertEqual(queue._theme_old_palette, old_palette)
        QueuePanelLifecycleMixin.defer_theme(queue, "light", "ember", palette=old_palette, rebuild=False)
        self.assertEqual(queue._theme_old_palette, old_palette)
        calls: list[dict[str, str]] = []
        with mock.patch(
            "vikingfile_resolver.queue_panel_lifecycle.retint_tree",
            side_effect=lambda widget, mapping: calls.append(mapping),
        ):
            QueuePanelLifecycleMixin.apply_theme(
                queue, "light", "ember", palette=old_palette, rebuild=False
            )
        self.assertEqual(calls, [])
        self.assertFalse(queue._theme_dirty)
        self.assertIsNone(queue._theme_old_palette)
        look_palette_dict = look_palette("ember")
        queue._rebuild_for_theme = lambda: queue.rebuilt.append(True)
        with mock.patch("vikingfile_resolver.queue_panel_lifecycle.retint_tree") as retint:
            QueuePanelLifecycleMixin.apply_theme(
                queue, "light", "ember", palette=look_palette_dict, rebuild=True
            )
        retint.assert_not_called()
        self.assertEqual(queue.rebuilt, [True])
        self.assertEqual(queue.c, look_palette_dict)


class InfoPageRetintTests(_TkRootTestCase):
    def _make_panel(self, *, retint: bool):
        import customtkinter as ctk

        from vikingfile_resolver.info_panels import BasePage

        class Panel(BasePage):
            _retint_on_theme = retint

            def _build_ui(self) -> None:
                self.label = ctk.CTkLabel(
                    self,
                    text="Hello",
                    text_color=self.c["text"],
                    fg_color=self.c["panel"],
                )
                self.label.pack()

        class FakeApp:
            palette = palette_for("dark", "ember")

        panel = Panel(self.root, app=FakeApp())
        panel.pack()
        self.root.update()
        return panel

    def test_pure_theme_retints_existing_widgets_in_place(self) -> None:
        new = palette_for("light", "ember")
        panel = self._make_panel(retint=True)
        label = panel.label
        hook_calls: list[str] = []
        panel._after_palette_retint = lambda: hook_calls.append("retint")
        self.root.update()
        panel.apply_palette(new, rebuild=False)
        self.root.update()
        self.assertIs(panel.label, label)
        self.assertEqual(label.cget("text_color").upper(), new["text"].upper())
        self.assertEqual(label.cget("fg_color").upper(), new["panel"].upper())
        self.assertEqual(panel.c, new)
        self.assertFalse(panel._palette_dirty)
        self.assertEqual(hook_calls, ["retint"])

    def test_rebuild_and_plain_pages_still_rebuild(self) -> None:
        panel = self._make_panel(retint=True)
        label = panel.label
        panel.apply_palette(palette_for("light", "ember"), rebuild=True)
        self.root.update()
        self.assertIsNot(panel.label, label)
        plain = self._make_panel(retint=False)
        plain_label = plain.label
        plain.apply_palette(palette_for("light", "ember"), rebuild=False)
        self.root.update()
        self.assertIsNot(plain.label, plain_label)
        self.assertEqual(plain.c, palette_for("light", "ember"))
        self.assertFalse(plain._palette_dirty)


class SettingsRetintTests(_TkRootTestCase):
    def _make_panel(self):
        from pathlib import Path
        from types import SimpleNamespace

        from vikingfile_resolver.info_panels import SettingsPanel

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        app = SimpleNamespace(
            _look="classic",
            _theme="dark",
            _accent="ember",
            _clipboard_enabled=False,
            _extensions_enabled=False,
            _updates_enabled=False,
            _log_dir=base / "logs",
            extension_report=None,
            update_check=None,
            _update_checking=False,
            _update_ignored_tag="",
            palette=palette_for("dark", "ember"),
        )
        patches = (
            mock.patch("vikingfile_resolver.info_panels.extensions_dir", return_value=base / "ext"),
            mock.patch("vikingfile_resolver.info_panels.queue_data_dir", return_value=base / "queue"),
            mock.patch("vikingfile_resolver.info_panels.benchmark_data_dir", return_value=base / "bench"),
            mock.patch("vikingfile_resolver.info_panels.ui_data_dir", return_value=base / "ui"),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        set_active_look("classic")
        self.addCleanup(set_active_look, "classic")
        panel = SettingsPanel(self.root, app=app)
        panel.pack()
        self.root.update()
        return panel, app

    @staticmethod
    def _has_check(canvas: tk.Canvas) -> bool:
        return any(
            canvas.type(item) == "text" and canvas.itemcget(item, "text") == "✓"
            for item in canvas.find_all()
        )

    def test_pure_switches_retint_tiles_and_look_rebuilds(self) -> None:
        panel, app = self._make_panel()
        light = palette_for("light", "ember")
        theme_light = panel._theme_tiles["light"]
        theme_dark = panel._theme_tiles["dark"]
        accent_ember = panel._accent_tiles["ember"]
        accent_moss = panel._accent_tiles["moss"]
        look_id = next(iter(panel._look_tiles))
        look_tile = panel._look_tiles[look_id]
        mark = panel._brand_mark
        checkbox = panel.clipboard_checkbox
        self.assertTrue(self._has_check(theme_dark))
        self.assertFalse(self._has_check(theme_light))

        app._theme = "light"
        app.palette = light
        panel.apply_palette(light, rebuild=False)
        self.root.update()
        self.assertIs(panel._theme_tiles["light"], theme_light)
        self.assertIs(panel._theme_tiles["dark"], theme_dark)
        self.assertIs(panel._accent_tiles["ember"], accent_ember)
        self.assertIs(panel._accent_tiles["moss"], accent_moss)
        self.assertIs(panel._look_tiles[look_id], look_tile)
        self.assertIs(panel._brand_mark, mark)
        self.assertIs(panel.clipboard_checkbox, checkbox)
        self.assertTrue(self._has_check(theme_light))
        self.assertFalse(self._has_check(theme_dark))
        self.assertTrue(self._has_check(accent_ember))
        self.assertFalse(self._has_check(accent_moss))
        self.assertEqual(theme_light.cget("bg").upper(), surface_color(light).upper())
        self.assertEqual(checkbox.cget("fg_color").upper(), light["accent"].upper())
        self.assertEqual(
            panel.clipboard_status.cget("text_color").upper(), light["text_muted"].upper()
        )
        mark_fills = [
            str(mark.itemcget(item, "fill")).upper()
            for item in mark.find_all()
            if mark.type(item) in ("line", "oval", "rectangle", "polygon")
        ]
        self.assertIn(light["accent"].upper(), mark_fills)

        moss = palette_for("light", "moss")
        app._accent = "moss"
        app.palette = moss
        panel.apply_palette(moss, rebuild=False)
        self.root.update()
        self.assertIs(panel._accent_tiles["moss"], accent_moss)
        self.assertTrue(self._has_check(accent_moss))
        self.assertFalse(self._has_check(accent_ember))
        theme_fills = [
            str(theme_light.itemcget(item, "fill")).upper()
            for item in theme_light.find_all()
            if theme_light.type(item) == "rectangle"
        ]
        self.assertIn(moss["accent"].upper(), theme_fills)

        # A look change still rebuilds the tiles and clears the theme selection.
        look = look_palette("ember")
        app._look = "ember"
        app._theme = "dark"
        app._accent = "ember"
        app.palette = look
        set_active_look("ember")
        panel.apply_palette(look, rebuild=True)
        self.root.update()
        self.assertIsNot(panel._theme_tiles["light"], theme_light)
        self.assertTrue(any(self._has_check(canvas) for canvas in panel._look_tiles.values()))
        self.assertFalse(any(self._has_check(canvas) for canvas in panel._theme_tiles.values()))
        self.assertEqual(
            panel._theme_tiles["light"].cget("bg").upper(), surface_color(look).upper()
        )


class ResolverRetintTests(_TkRootTestCase):
    def test_retint_keeps_widgets_and_updates_colours_and_state(self) -> None:
        from types import SimpleNamespace

        import customtkinter as ctk

        from vikingfile_resolver.ui import App

        old = palette_for("dark", "ember")
        new = palette_for("light", "moss")
        content = ctk.CTkScrollableFrame(
            self.root,
            fg_color=old["bg"],
            corner_radius=0,
            scrollbar_button_color=old["scroll"],
            scrollbar_button_hover_color=old["scroll_hover"],
        )
        root = ctk.CTkFrame(content, fg_color="transparent")
        root.pack(fill="x")
        label = ctk.CTkLabel(root, text="Hello", text_color=old["text"])
        label.pack()
        content.pack()
        self.root.update()
        calls: list[tuple[object, ...]] = []
        noop_widget = SimpleNamespace(configure=lambda **kwargs: None)
        fake = SimpleNamespace(
            palette=new,
            content=content,
            resolver_root=root,
            url_entry=noop_widget,
            url_box=noop_widget,
            folder_box=noop_widget,
            log_box=noop_widget,
            open_log_button=noop_widget,
            _result=None,
            _resolving=False,
            _banner_state=("info", "Title", "Message", None),
            _kind_badge_state=("NO RESULT", "panel_alt", "text_muted"),
            _copy_enabled=False,
            _fdm_enabled=False,
            _add_enabled=False,
            _update_host_detection=lambda: calls.append(("host",)),
            _set_banner=lambda *args: calls.append(("banner", args)),
            _set_kind_badge=lambda *args: calls.append(("badge", args)),
            _draw_ext_tile=lambda result: calls.append(("ext", result)),
            _set_action_buttons=lambda *args: calls.append(("actions", args)),
            _set_folder_actions=lambda listing: calls.append(("folder", listing)),
            _set_url_box=lambda text, muted=False: calls.append(("url", text, muted)),
            _refresh_queue_destination_label=lambda: calls.append(("dest",)),
        )
        ok = App._retint_resolver_content(fake, build_retint_map(old, new))
        self.root.update()
        self.assertTrue(ok)
        self.assertIs(fake.content, content)
        self.assertEqual(label.cget("text_color").upper(), new["text"].upper())
        self.assertEqual(content._parent_frame.cget("fg_color").upper(), new["bg"].upper())
        self.assertEqual(
            content._scrollbar.cget("button_color").upper(), new["scroll"].upper()
        )
        self.assertEqual(
            content._scrollbar.cget("button_hover_color").upper(), new["scroll_hover"].upper()
        )
        self.assertEqual(
            calls,
            [
                ("host",),
                ("banner", ("info", "Title", "Message", None)),
                ("badge", ("NO RESULT", "panel_alt", "text_muted")),
                ("ext", None),
                ("actions", (False, False, False)),
                ("folder", None),
                ("url", "No link resolved yet.", True),
                ("dest",),
            ],
        )
        self.assertFalse(
            App._retint_resolver_content(SimpleNamespace(palette=new), build_retint_map(old, new))
        )

    def test_retint_sets_input_and_box_roles_after_colour_collisions(self) -> None:
        from types import SimpleNamespace

        import customtkinter as ctk

        from vikingfile_resolver.ui import App

        old = palette_for("light", "ember")
        new = palette_for("dark", "ember")
        content = ctk.CTkScrollableFrame(self.root, fg_color=old["bg"], corner_radius=0)
        root = ctk.CTkFrame(content, fg_color="transparent")
        root.pack(fill="x")
        content.pack()
        self.root.update()

        class Stub:
            def __init__(self) -> None:
                self.options: list[dict[str, object]] = []

            def configure(self, **kwargs: object) -> None:
                self.options.append(kwargs)

        url_entry, url_box, folder_box, log_box, open_log_button = (
            Stub(),
            Stub(),
            Stub(),
            Stub(),
            Stub(),
        )
        fake = SimpleNamespace(
            palette=new,
            content=content,
            resolver_root=root,
            url_entry=url_entry,
            url_box=url_box,
            folder_box=folder_box,
            log_box=log_box,
            open_log_button=open_log_button,
            _result=None,
            _resolving=False,
            _banner_state=None,
            _kind_badge_state=None,
            _copy_enabled=False,
            _fdm_enabled=False,
            _add_enabled=False,
            _update_host_detection=lambda: None,
            _set_banner=lambda *args: None,
            _set_kind_badge=lambda *args: None,
            _draw_ext_tile=lambda result: None,
            _set_action_buttons=lambda *args: None,
            _set_folder_actions=lambda listing: None,
            _set_url_box=lambda text, muted=False: None,
            _refresh_queue_destination_label=lambda: None,
        )
        self.assertTrue(App._retint_resolver_content(fake, build_retint_map(old, new)))
        self.root.update()
        self.assertEqual(url_entry.options[0]["fg_color"], new["input_bg"])
        self.assertEqual(url_entry.options[0]["border_color"], new["input_border"])
        self.assertEqual(url_entry.options[0]["placeholder_text_color"], new["placeholder"])
        for box in (url_box, folder_box, log_box):
            self.assertEqual(box.options[0]["border_color"], new["border"])
        self.assertEqual(open_log_button.options[0]["border_color"], new["border"])

    def test_retint_skips_host_while_resolving_and_reports_dynamic_failure(self) -> None:
        from types import SimpleNamespace

        import customtkinter as ctk

        from vikingfile_resolver.ui import App

        old = palette_for("dark", "ember")
        new = palette_for("light", "moss")
        content = ctk.CTkScrollableFrame(self.root, fg_color=old["bg"], corner_radius=0)
        root = ctk.CTkFrame(content, fg_color="transparent")
        root.pack(fill="x")
        content.pack()
        self.root.update()
        noop_widget = SimpleNamespace(configure=lambda **kwargs: None)
        calls: list[object] = []
        fake = SimpleNamespace(
            palette=new,
            content=content,
            resolver_root=root,
            url_entry=noop_widget,
            url_box=noop_widget,
            folder_box=noop_widget,
            log_box=noop_widget,
            open_log_button=noop_widget,
            _result=None,
            _resolving=True,
            _banner_state=None,
            _kind_badge_state=None,
            _copy_enabled=False,
            _fdm_enabled=False,
            _add_enabled=False,
            _update_host_detection=lambda: calls.append("host"),
            _set_banner=lambda *args: None,
            _set_kind_badge=lambda *args: None,
            _draw_ext_tile=lambda result: None,
            _set_action_buttons=lambda *args: calls.append(("actions", args)),
            _set_folder_actions=lambda listing: None,
            _set_url_box=lambda text, muted=False: None,
            _refresh_queue_destination_label=lambda: None,
        )
        self.assertTrue(App._retint_resolver_content(fake, build_retint_map(old, new)))
        self.assertNotIn("host", calls)
        self.assertIn(("actions", (False, False, False)), calls)

        def fail(*args: object) -> None:
            raise RuntimeError("banner failed")

        fake._set_banner = fail
        fake._banner_state = ("info", "Title", "Message", None)
        self.assertFalse(App._retint_resolver_content(fake, build_retint_map(old, new)))


class RetintTreeDrawTests(_TkRootTestCase):
    def test_child_of_frame_draws_once_during_retint(self) -> None:
        import customtkinter as ctk

        from vikingfile_resolver.theme import retint_tree

        frame = ctk.CTkFrame(self.root, fg_color="#111111")
        frame.pack()
        label = ctk.CTkLabel(frame, text="Hello", bg_color="#111111", text_color="#222222")
        label.pack()
        self.root.update()
        draws = {"frame": 0, "label": 0}
        for name, widget in (("frame", frame), ("label", label)):
            original_draw = widget._draw

            def counting_draw(*args, _name=name, _original=original_draw, **kwargs):
                draws[_name] += 1
                return _original(*args, **kwargs)

            widget._draw = counting_draw
        retint_tree(frame, {"#111111": "#333333", "#222222": "#444444"})
        self.root.update()
        self.assertEqual(draws["frame"], 1)
        self.assertEqual(draws["label"], 1)
        self.assertEqual(frame.cget("fg_color"), "#333333")
        self.assertEqual(label.cget("bg_color"), "#333333")
        self.assertEqual(label.cget("text_color"), "#444444")


class ShellRetintTests(_TkRootTestCase):
    def test_shell_recolour_keeps_widgets_and_clears_nav_guards(self) -> None:
        from types import SimpleNamespace

        import customtkinter as ctk

        from vikingfile_resolver.shell import ShellMixin
        from vikingfile_resolver.ui_kit import ChangeGuard

        topbar = ctk.CTkFrame(self.root, fg_color="#111111")
        label = ctk.CTkLabel(topbar, text="Hello", bg_color="#111111", text_color="#222222")
        label.pack()
        topbar.pack()
        nav_host = ctk.CTkFrame(
            self.root, fg_color="#333333", border_color="#444444", border_width=1
        )
        nav_host.pack()
        dock_slot = ctk.CTkFrame(self.root, fg_color="#111111")
        dock_slot.pack()
        self.root.update()
        calls = {"brand": 0, "nav": 0, "theme": 0, "topbar": 0}
        jobs: list[object] = []
        fake = SimpleNamespace(
            topbar=topbar,
            _nav_host=nav_host,
            nav_dock_slot=dock_slot,
            _nav_guards={"overview": ChangeGuard()},
            _draw_brand=lambda: calls.__setitem__("brand", calls["brand"] + 1),
            _update_theme_button=lambda: calls.__setitem__("theme", calls["theme"] + 1),
            _update_topbar=lambda: calls.__setitem__("topbar", calls["topbar"] + 1),
            after_idle=jobs.append,
        )

        def draw_all() -> None:
            calls["nav"] += 1

        fake._draw_all_nav = draw_all
        ShellMixin._retint_shell(
            fake,
            {
                "#111111": "#555555",
                "#222222": "#666666",
                "#333333": "#777777",
                "#444444": "#888888",
            },
        )
        self.root.update()
        self.assertIs(fake.topbar, topbar)
        self.assertEqual(topbar.cget("fg_color"), "#555555")
        self.assertEqual(label.cget("bg_color"), "#555555")
        self.assertEqual(label.cget("text_color"), "#666666")
        self.assertEqual(nav_host.cget("fg_color"), "#777777")
        self.assertEqual(nav_host.cget("border_color"), "#888888")
        self.assertEqual(dock_slot.cget("fg_color"), "#555555")
        self.assertEqual(fake._nav_guards, {})
        self.assertEqual(calls, {"brand": 1, "nav": 0, "theme": 1, "topbar": 1})
        self.assertEqual(jobs, [draw_all])
        jobs[0]()  # type: ignore[operator]
        self.assertEqual(calls["nav"], 1)


class BenchmarkDeferredSectionTests(unittest.TestCase):
    @staticmethod
    def _apply_fake(old: dict[str, str]):
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        mgr, table = object(), object()
        handoff, details, history, footer = object(), object(), object(), object()
        calls: dict[str, list[object]] = {
            "retint": [],
            "configure": [],
            "draw": [],
            "render": [],
            "visible": [],
            "schedule": [],
        }
        fake = SimpleNamespace(
            _pending_theme=None,
            c=old,
            _closed=False,
            _deferred_sections={},
            _managers_card=mgr,
            _dashboard_table=table,
            _handoff_card=handoff,
            _details_card=details,
            _history_card=history,
            _footer_label=footer,
        )
        fake.configure = lambda **kwargs: calls["configure"].append(kwargs)
        fake._draw_graph = lambda: calls["draw"].append(True)
        fake._render_dashboard = lambda *, rows=True: calls["render"].append(rows)
        fake._retint_visible_sections = lambda: calls["visible"].append(True)
        fake._schedule_visible_theme_check = lambda: calls["schedule"].append(True)
        fake._deferred_section_roots = MethodType(
            BenchmarkPanel._deferred_section_roots, fake
        )
        return fake, mgr, table, calls

    def test_apply_theme_defers_sections_and_skips_their_subtrees(self) -> None:
        from types import MethodType

        from vikingfile_resolver import benchmark_panel as bp
        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        old = palette_for("dark", "ember")
        new = palette_for("light", "ember")
        fake, mgr, table, calls = self._apply_fake(old)

        def record_retint(root: object, mapping: dict[str, str], *, skip=()) -> None:
            calls["retint"].append((root, mapping, tuple(skip)))

        with mock.patch.object(bp, "retint_tree", side_effect=record_retint):
            BenchmarkPanel.apply_theme(fake, "light", "ember", None)
        self.assertIsNone(fake._pending_theme)
        self.assertEqual(fake.c, new)
        self.assertEqual(
            fake._deferred_sections,
            {
                "managers": (mgr, old),
                "dashboard_table": (table, old),
                "handoff": (fake._handoff_card, old),
                "details": (fake._details_card, old),
                "history": (fake._history_card, old),
                "footer": (fake._footer_label, old),
            },
        )
        self.assertEqual(len(calls["retint"]), 1)
        root, mapping, skip = calls["retint"][0]
        self.assertIs(root, fake)
        self.assertEqual(mapping, build_retint_map(old, new))
        self.assertEqual(
            {id(item) for item in skip},
            {
                id(mgr),
                id(table),
                id(fake._handoff_card),
                id(fake._details_card),
                id(fake._history_card),
                id(fake._footer_label),
            },
        )
        self.assertEqual(
            calls["configure"],
            [
                {
                    "scrollbar_button_color": new["scroll"],
                    "scrollbar_button_hover_color": new["scroll_hover"],
                }
            ],
        )
        self.assertEqual(calls["draw"], [True])
        self.assertEqual(calls["render"], [False])
        self.assertEqual(calls["visible"], [True])
        self.assertEqual(calls["schedule"], [True])

    def test_visible_sections_retint_only_in_view_and_map_old_palette(self) -> None:
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver import benchmark_panel as bp
        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        old = palette_for("dark", "ember")
        latest = palette_for("light", "moss")
        mgr, table = object(), object()
        fake = SimpleNamespace(
            c=latest,
            _closed=False,
            _deferred_sections={
                "managers": (mgr, old),
                "dashboard_table": (table, old),
            },
        )
        fake._widget_in_view = lambda widget: widget is table
        fake._apply_deferred_section = MethodType(
            BenchmarkPanel._apply_deferred_section, fake
        )
        retints: list[tuple[object, dict[str, str]]] = []
        with mock.patch.object(
            bp, "retint_tree", side_effect=lambda root, mapping: retints.append((root, mapping))
        ):
            BenchmarkPanel._retint_visible_sections(fake)
            self.assertEqual(set(fake._deferred_sections), {"managers"})
            self.assertEqual(retints, [(table, build_retint_map(old, latest))])
            BenchmarkPanel._retint_visible_sections(fake)
            self.assertEqual(retints, [(table, build_retint_map(old, latest))])
            BenchmarkPanel._ensure_deferred_section(fake, "managers")
        self.assertEqual(fake._deferred_sections, {})
        self.assertEqual(
            retints,
            [
                (table, build_retint_map(old, latest)),
                (mgr, build_retint_map(old, latest)),
            ],
        )

    def test_repeated_switches_keep_original_section_palette(self) -> None:
        from types import MethodType

        from vikingfile_resolver import benchmark_panel as bp
        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        p0 = palette_for("dark", "ember")
        p1 = palette_for("light", "ember")
        p2 = palette_for("light", "moss")
        fake, mgr, table, calls = self._apply_fake(p0)
        with mock.patch.object(bp, "retint_tree") as retint:
            BenchmarkPanel.apply_theme(fake, "light", "ember", None)
            BenchmarkPanel.apply_theme(fake, "light", "moss", None)
        self.assertEqual(
            fake._deferred_sections,
            {
                "managers": (mgr, p0),
                "dashboard_table": (table, p0),
                "handoff": (fake._handoff_card, p0),
                "details": (fake._details_card, p0),
                "history": (fake._history_card, p0),
                "footer": (fake._footer_label, p0),
            },
        )
        self.assertEqual(fake.c, p2)
        self.assertEqual(
            retint.call_args.kwargs["skip"],
            (
                mgr,
                table,
                fake._handoff_card,
                fake._details_card,
                fake._history_card,
                fake._footer_label,
            ),
        )
        self.assertEqual(
            retint.call_args.args[1], build_retint_map(p1, p2)
        )
        fake._apply_deferred_section = MethodType(
            BenchmarkPanel._apply_deferred_section, fake
        )
        with mock.patch.object(bp, "retint_tree") as section_retint:
            self.assertTrue(BenchmarkPanel._apply_deferred_section(fake, "managers"))
            self.assertFalse(BenchmarkPanel._apply_deferred_section(fake, "managers"))
        section_retint.assert_called_once_with(mgr, build_retint_map(p0, p2))
        self.assertEqual(
            set(fake._deferred_sections),
            {"dashboard_table", "handoff", "details", "history", "footer"},
        )

        # Switching back to the paint already on screen only clears the entry.
        fake._deferred_sections = {"managers": (mgr, p0)}
        fake.c = p0
        with mock.patch.object(bp, "retint_tree") as no_retint:
            self.assertTrue(BenchmarkPanel._apply_deferred_section(fake, "managers"))
        no_retint.assert_not_called()
        self.assertEqual(fake._deferred_sections, {})

    def test_apply_deferred_handoff_retints_then_resyncs_tone(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver import benchmark_panel as bp
        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        old = palette_for("dark", "ember")
        new = palette_for("light", "ember")
        root = object()
        events: list[object] = []
        fake = SimpleNamespace(
            c=new,
            _closed=False,
            _deferred_sections={"handoff": (root, old)},
            _sync_handoff_from_result=lambda: events.append("sync"),
        )

        def retint(section: object, mapping: dict[str, str]) -> None:
            events.append(("retint", section, mapping))

        with mock.patch.object(bp, "retint_tree", side_effect=retint):
            self.assertTrue(BenchmarkPanel._apply_deferred_section(fake, "handoff"))
        self.assertEqual(
            events,
            [("retint", root, build_retint_map(old, new)), "sync"],
        )
        self.assertEqual(fake._deferred_sections, {})

    def test_sync_handoff_keeps_tone_deferred_until_section_retint(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver.benchmark_panel import BenchmarkPanel
        from vikingfile_resolver.models import ContentKind, ResolveState

        ready = SimpleNamespace(
            state=ResolveState.READY,
            kind=ContentKind.FILE,
            final_url="https://example.test/file.bin",
            filename="file.bin",
            host="example.test",
        )
        c = palette_for("dark", "ember")
        label_updates: list[dict[str, object]] = []
        note_updates: list[dict[str, object]] = []
        buttons: list[str] = []
        fake = SimpleNamespace(
            _closed=False,
            c=c,
            _deferred_sections={"handoff": (object(), palette_for("light", "ember"))},
            _get_result=lambda: ready,
            handoff_link_label=SimpleNamespace(
                configure=lambda **kwargs: label_updates.append(kwargs)
            ),
            handoff_link_note=SimpleNamespace(
                configure=lambda **kwargs: note_updates.append(kwargs)
            ),
            _update_handoff_button=lambda: buttons.append("button"),
        )
        BenchmarkPanel._sync_handoff_from_result(fake)
        self.assertTrue(fake._has_sendable)
        self.assertEqual(label_updates, [{"text": "Ready: file.bin · example.test"}])
        self.assertEqual(len(note_updates), 1)
        self.assertIn("signed query parameters", note_updates[0]["text"])
        self.assertEqual(buttons, ["button"])

        fake._deferred_sections = {}
        label_updates.clear()
        BenchmarkPanel._sync_handoff_from_result(fake)
        self.assertEqual(
            label_updates,
            [{"text": "Ready: file.bin · example.test", "text_color": c["text"]}],
        )

        fake._get_result = lambda: None
        label_updates.clear()
        BenchmarkPanel._sync_handoff_from_result(fake)
        self.assertEqual(
            label_updates,
            [
                {
                    "text": "No direct download link is ready.",
                    "text_color": c["text_muted"],
                }
            ],
        )

    def test_apply_deferred_handoff_identity_still_syncs_tone(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver import benchmark_panel as bp
        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        old = palette_for("dark", "ember")
        root = object()
        syncs: list[bool] = []
        fake = SimpleNamespace(
            c=old,
            _closed=False,
            _deferred_sections={"handoff": (root, old)},
            _sync_handoff_from_result=lambda: syncs.append(True),
        )
        with mock.patch.object(bp, "retint_tree") as retint:
            self.assertTrue(BenchmarkPanel._apply_deferred_section(fake, "handoff"))
        retint.assert_not_called()
        self.assertEqual(syncs, [True])
        self.assertEqual(fake._deferred_sections, {})

    def test_deferred_handoff_failure_keeps_entry_and_skips_sync(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver import benchmark_panel as bp
        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        old = palette_for("dark", "ember")
        new = palette_for("light", "ember")
        root = object()
        syncs: list[bool] = []
        fake = SimpleNamespace(
            c=new,
            _closed=False,
            _deferred_sections={"handoff": (root, old)},
            _sync_handoff_from_result=lambda: syncs.append(True),
        )
        with mock.patch.object(bp, "retint_tree", side_effect=RuntimeError("boom")):
            self.assertFalse(BenchmarkPanel._apply_deferred_section(fake, "handoff"))
        self.assertEqual(fake._deferred_sections, {"handoff": (root, old)})
        self.assertEqual(syncs, [])

    def test_details_history_and_status_paths_retint_before_touching_widgets(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        def ensure_raises(key: str) -> None:
            raise RuntimeError(f"retint first: {key}")

        with self.assertRaisesRegex(RuntimeError, "retint first: details"):
            BenchmarkPanel._render_details(SimpleNamespace(_ensure_deferred_section=ensure_raises))
        with self.assertRaisesRegex(RuntimeError, "retint first: history"):
            BenchmarkPanel._build_history_labels(
                SimpleNamespace(_closed=False, _ensure_deferred_section=ensure_raises)
            )
        with self.assertRaisesRegex(RuntimeError, "retint first: history"):
            BenchmarkPanel._set_action_status(
                SimpleNamespace(_ensure_deferred_section=ensure_raises), "Saved.", "ok"
            )
        with self.assertRaisesRegex(RuntimeError, "retint first: handoff"):
            BenchmarkPanel._set_handoff_status(
                SimpleNamespace(_ensure_deferred_section=ensure_raises), "Sent.", "ok"
            )
        with self.assertRaisesRegex(RuntimeError, "retint first: handoff"):
            BenchmarkPanel._send_handoff(
                SimpleNamespace(_handoff_busy=False, _ensure_deferred_section=ensure_raises)
            )

        class OneItemQueue:
            def __init__(self, item: object) -> None:
                self.items = [item]

            def get_nowait(self) -> object:
                if self.items:
                    return self.items.pop(0)
                from queue import Empty

                raise Empty

        with self.assertRaisesRegex(RuntimeError, "retint first: handoff"):
            BenchmarkPanel._poll_handoff(
                SimpleNamespace(
                    _handoff_queue=OneItemQueue(("error", "failed", None)),
                    _ensure_deferred_section=ensure_raises,
                )
            )
        with self.assertRaisesRegex(RuntimeError, "retint first: history"):
            BenchmarkPanel._set_running_ui(
                SimpleNamespace(
                    _ensure_deferred_section=lambda key: key != "managers" and ensure_raises(key)
                ),
                False,
            )

        def ensure_until_details(key: str) -> None:
            if key == "details":
                raise RuntimeError(f"retint first: {key}")

        with self.assertRaisesRegex(RuntimeError, "retint first: details"):
            BenchmarkPanel._set_running_ui(
                SimpleNamespace(_ensure_deferred_section=ensure_until_details), False
            )

    def test_update_action_buttons_retints_history_and_details_first(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        events: list[object] = []
        button = SimpleNamespace(configure=lambda **kwargs: events.append("configure"))
        fake = SimpleNamespace(
            export_button=button,
            delete_files_button=button,
            detail_menu=button,
            _session=None,
            _running=False,
            _ensure_deferred_section=lambda key: events.append(("ensure", key)),
        )
        BenchmarkPanel._update_action_buttons(fake)
        self.assertEqual(events[:2], [("ensure", "history"), ("ensure", "details")])
        self.assertIn("configure", events[2:])

    def test_render_dashboard_retints_table_on_rows_and_skips_it_for_top_only(self) -> None:
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        ensure: list[str] = []
        banner: list[tuple[object, ...]] = []
        session_info: list[dict[str, object]] = []
        fake = SimpleNamespace(
            c=palette_for("dark", "ember"),
            _closed=False,
            _running=False,
            _live_summaries={},
            _summaries={},
            _session=None,
            table_rows={},
        )
        fake._ensure_deferred_section = lambda key: ensure.append(key)
        fake._set_fastest_banner = lambda *args: banner.append(args)
        fake.session_info = SimpleNamespace(
            configure=lambda **kwargs: session_info.append(kwargs)
        )
        BenchmarkPanel._render_dashboard(fake)
        self.assertEqual(ensure, ["dashboard_table"])
        self.assertEqual(len(banner), 1)
        self.assertEqual(session_info, [{"text": ""}])
        ensure.clear()
        banner.clear()
        session_info.clear()
        BenchmarkPanel._render_dashboard(fake, rows=False)
        self.assertEqual(ensure, [])
        self.assertEqual(len(banner), 1)
        self.assertEqual(session_info, [{"text": ""}])

    def test_render_dashboard_retints_before_touching_rows(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        class ExplodingRows(dict):
            def items(self):
                raise AssertionError("rows touched before retint")

        fake = SimpleNamespace(
            c=palette_for("dark", "ember"),
            _closed=False,
            _running=False,
            _live_summaries={},
            _summaries={},
            _session=None,
            table_rows=ExplodingRows({"aria2": object()}),
        )

        def ensure(key: str) -> None:
            raise RuntimeError(f"retint first: {key}")

        fake._ensure_deferred_section = ensure
        with self.assertRaisesRegex(RuntimeError, "retint first: dashboard_table"):
            BenchmarkPanel._render_dashboard(fake)

    def test_refresh_managers_retints_before_touching_rows(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver import benchmark_panel as bp
        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        fake = SimpleNamespace(
            _closed=False,
            _running=False,
            _app=None,
            manager_vars={},
            _can_benchmark={},
            _manager_ui_sig=None,
            _settings={},
            _manager_infos={},
            _can_handoff={},
        )
        fake._manual_paths = lambda: {}

        def ensure(key: str) -> None:
            raise RuntimeError(f"retint first: {key}")

        fake._ensure_deferred_section = ensure
        info = SimpleNamespace(
            id="aria2",
            ready=False,
            executable=None,
            message="missing",
            source="",
            capabilities=SimpleNamespace(
                live_verified=False,
                resume=False,
                headers=False,
                download_dir=False,
                connections=False,
            ),
        )
        with mock.patch.object(bp, "detect_managers", return_value=[info]):
            with self.assertRaisesRegex(RuntimeError, "retint first: managers"):
                BenchmarkPanel.refresh_managers(fake, force=True)

    def test_deferred_retint_failure_restores_pending_section(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver import benchmark_panel as bp
        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        old = palette_for("dark", "ember")
        new = palette_for("light", "ember")
        root = object()
        fake = SimpleNamespace(
            c=new,
            _closed=False,
            _deferred_sections={"managers": (root, old)},
        )
        with mock.patch.object(bp, "retint_tree", side_effect=RuntimeError("boom")):
            self.assertFalse(BenchmarkPanel._apply_deferred_section(fake, "managers"))
        self.assertEqual(fake._deferred_sections, {"managers": (root, old)})

    def test_shutdown_cancels_pending_visible_theme_check(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        canceled: list[str] = []
        fake = SimpleNamespace(
            _visible_theme_job="job-1",
            _graph_job=None,
            _cancel_event=None,
            _worker_thread=None,
            _handoff_thread=None,
        )
        fake.after_cancel = lambda job: canceled.append(job)
        BenchmarkPanel.shutdown(fake)
        self.assertTrue(fake._closed)
        self.assertIsNone(fake._visible_theme_job)
        self.assertEqual(canceled, ["job-1"])

    def test_refresh_managers_retints_only_when_rows_are_updated(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver import benchmark_panel as bp
        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        events: list[tuple[str, object]] = []
        fake = SimpleNamespace(
            _closed=False,
            _running=False,
            _app=None,
            manager_vars={},
            _can_benchmark={},
            _manager_ui_sig=None,
            _settings={},
            _manager_infos={},
            _can_handoff={},
        )
        fake._manual_paths = lambda: {}
        fake._ensure_deferred_section = lambda key: events.append(("ensure", key))
        fake._update_handoff_button = lambda: events.append(("handoff", None))
        with mock.patch.object(bp, "detect_managers", return_value=[]):
            BenchmarkPanel.refresh_managers(fake)
            self.assertEqual(
                events, [("ensure", "managers"), ("handoff", None)]
            )
            events.clear()
            BenchmarkPanel.refresh_managers(fake)
            self.assertEqual(events, [("handoff", None)])
            events.clear()
            BenchmarkPanel.refresh_managers(fake, force=True)
            self.assertEqual(
                events, [("ensure", "managers"), ("handoff", None)]
            )

    def test_set_running_ui_retints_managers_before_touching_controls(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver import benchmark_panel as bp
        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        events: list[tuple[object, ...]] = []

        class Widget:
            def __init__(self, name: str) -> None:
                self.name = name

            def configure(self, **kwargs: object) -> None:
                events.append(("configure", self.name))

        fake = SimpleNamespace(
            start_button=Widget("start"),
            stop_button=Widget("stop"),
            option_menus=[],
            delete_checkbox=Widget("delete"),
            refresh_managers_button=Widget("refresh"),
            history_menu=Widget("history"),
            detail_menu=Widget("detail"),
            _can_benchmark={},
            _can_handoff={},
            _history=[],
            _session=None,
            manager_checkboxes={"aria2": Widget("checkbox")},
            manager_path_entries={"aria2": Widget("entry")},
            manager_browse_buttons={"aria2": Widget("browse")},
        )
        fake._ensure_deferred_section = lambda key: events.append(("ensure", key))
        fake._update_handoff_button = lambda: events.append(("handoff",))
        fake._update_action_buttons = lambda: events.append(("actions",))
        with mock.patch.object(bp, "manager_ids", return_value=["aria2"]):
            BenchmarkPanel._set_running_ui(fake, True)
        self.assertEqual(
            events[:4],
            [
                ("ensure", "managers"),
                ("ensure", "history"),
                ("ensure", "details"),
                ("configure", "start"),
            ],
        )
        self.assertLess(
            events.index(("ensure", "history")),
            events.index(("configure", "history")),
        )
        self.assertLess(
            events.index(("ensure", "details")),
            events.index(("configure", "detail")),
        )
        self.assertIn(("configure", "checkbox"), events)

    def test_widget_in_view_uses_canvas_viewport_bounds(self) -> None:
        from types import MethodType, SimpleNamespace

        from vikingfile_resolver.benchmark_panel import BenchmarkPanel

        class Widget:
            def __init__(self, top: int, height: int = 100) -> None:
                self.top = top
                self.height = height

            def winfo_exists(self) -> bool:
                return True

            def winfo_height(self) -> int:
                return self.height

            def winfo_rooty(self) -> int:
                return self.top

        canvas_state = {"mapped": True}
        canvas = SimpleNamespace(
            winfo_ismapped=lambda: canvas_state["mapped"],
            winfo_height=lambda: 500,
            winfo_rooty=lambda: 100,
        )
        fake = SimpleNamespace(
            _parent_canvas=canvas, _app=SimpleNamespace(_active_tab="benchmark")
        )
        in_view = MethodType(BenchmarkPanel._widget_in_view, fake)
        self.assertTrue(in_view(Widget(550)))
        self.assertTrue(in_view(Widget(50)))
        self.assertFalse(in_view(Widget(600)))
        self.assertFalse(in_view(Widget(0, 100)))
        self.assertFalse(in_view(Widget(200, 0)))
        canvas_state["mapped"] = False
        self.assertFalse(in_view(Widget(200)))
        canvas_state["mapped"] = True
        fake._app._active_tab = "settings"
        self.assertFalse(in_view(Widget(550)))


class RetintSkipTests(_TkRootTestCase):
    def test_retint_tree_skip_leaves_widget_subtree_unchanged(self) -> None:
        from vikingfile_resolver.theme import retint_tree

        skipped = tk.Frame(self.root, bg="#111111")
        skipped_child = tk.Label(skipped, bg="#222222", fg="#333333", text="x")
        kept = tk.Label(self.root, bg="#444444", fg="#555555", text="y")
        skipped.pack()
        skipped_child.pack()
        kept.pack()
        self.root.update_idletasks()
        mapping = {
            "#111111": "#AAAAAA",
            "#222222": "#BBBBBB",
            "#333333": "#CCCCCC",
            "#444444": "#DDDDDD",
            "#555555": "#EEEEEE",
        }
        retint_tree(self.root, mapping, skip=(skipped,))
        self.assertEqual(skipped.cget("bg").upper(), "#111111")
        self.assertEqual(skipped_child.cget("bg").upper(), "#222222")
        self.assertEqual(skipped_child.cget("fg").upper(), "#333333")
        self.assertEqual(kept.cget("bg").upper(), "#DDDDDD")
        self.assertEqual(kept.cget("fg").upper(), "#EEEEEE")


class LookPreferenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-look-prefs-")
        self.addCleanup(self._temp.cleanup)
        self._env = mock.patch.dict(
            os.environ, {"VIKINGFILE_RESOLVER_UI_DIR": self._temp.name}
        )
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_look_round_trip_and_unknown_values_fall_back(self) -> None:
        self.assertEqual(load_prefs().look, "classic")
        save_prefs("dark", "tide", look="aurora")
        saved = load_prefs()
        self.assertEqual((saved.theme, saved.accent, saved.look), ("dark", "tide", "aurora"))
        payload = json.loads(ui_prefs_path().read_text(encoding="utf-8"))
        self.assertEqual(payload["look"], "aurora")
        for value in ("neon", 5, None, ["ember"]):
            path = ui_prefs_path()
            path.write_text(
                json.dumps({"theme": "light", "accent": "ember", "look": value}),
                encoding="utf-8",
            )
            self.assertEqual(load_prefs().look, "classic", repr(value))

    def test_other_saves_keep_the_stored_look(self) -> None:
        save_prefs("dark", "moss", look="prism")
        save_prefs("light", "ember")
        self.assertEqual(load_prefs().look, "prism")
        save_prefs("light", "ember", look="classic")
        self.assertEqual(load_prefs().look, "classic")
        save_prefs("dark", "ember", look=" Tide ")
        self.assertEqual(load_prefs().look, "tide")
        save_prefs("dark", "ember", look="bogus")
        self.assertEqual(load_prefs().look, "classic")


if __name__ == "__main__":
    unittest.main()
