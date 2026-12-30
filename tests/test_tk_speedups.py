"""Tests for the CustomTkinter speed fixes (tk_speedups.py)."""

from __future__ import annotations

import tkinter as tk
import unittest
from types import SimpleNamespace

from vikingfile_resolver import tk_speedups


class _FakeCanvas:
    def __init__(self) -> None:
        self.flushes = 0

    def update_idletasks(self) -> None:
        self.flushes += 1


class TkSpeedupHelperTests(unittest.TestCase):
    def test_call_without_idle_flush_hides_and_restores(self) -> None:
        canvas = _FakeCanvas()
        seen: list[int] = []

        def draw() -> str:
            canvas.update_idletasks()
            seen.append(canvas.flushes)
            return "drawn"

        self.assertEqual(tk_speedups._call_without_idle_flush(canvas, draw), "drawn")
        self.assertEqual(seen, [0])
        canvas.update_idletasks()
        self.assertEqual(canvas.flushes, 1)

        def broken() -> None:
            canvas.update_idletasks()
            raise RuntimeError("draw failed")

        with self.assertRaises(RuntimeError):
            tk_speedups._call_without_idle_flush(canvas, broken)
        canvas.update_idletasks()
        self.assertEqual(canvas.flushes, 2)

    def test_skip_appearance_redraw_marks_descendants(self) -> None:
        root = SimpleNamespace()
        middle = SimpleNamespace(master=root)
        child = SimpleNamespace(master=middle)
        self.assertFalse(tk_speedups._under_skipped_root(child))
        with tk_speedups.skip_appearance_redraw([root, None]):
            self.assertTrue(root._ulr_skip_appearance_draw)
            self.assertTrue(tk_speedups._under_skipped_root(child))
        self.assertFalse(tk_speedups._under_skipped_root(child))
        self.assertFalse(hasattr(root, "_ulr_skip_appearance_draw"))

    def test_install_is_idempotent(self) -> None:
        from customtkinter.windows.widgets import ctk_scrollbar

        self.assertTrue(tk_speedups.install_tk_speedups())
        self.assertTrue(tk_speedups.is_installed())
        first_set = ctk_scrollbar.CTkScrollbar.set
        self.assertTrue(tk_speedups.install_tk_speedups())
        self.assertIs(ctk_scrollbar.CTkScrollbar.set, first_set)


class TkSpeedupWidgetTests(unittest.TestCase):
    """Draw real widgets with a hidden Tk root; skip when no display is available."""

    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
            self.root.withdraw()
        except tk.TclError as exc:  # pragma: no cover - depends on the display
            self.skipTest(f"Tk is not available: {exc}")
        tk_speedups.install_tk_speedups()

    def tearDown(self) -> None:
        try:
            self.root.destroy()
        except Exception:
            pass

    def test_scrollbar_set_coalesces_and_draws(self) -> None:
        import customtkinter as ctk

        scrollbar = ctk.CTkScrollbar(self.root, orientation="vertical", height=200)
        scrollbar.pack()
        scrollbar.set(0.0, 1.0)
        scrollbar.set(0.1, 0.4)
        scrollbar.set(0.2, 0.6)
        # The newest range is stored at once; the canvas draws on idle.
        self.assertEqual(scrollbar.get(), (0.2, 0.6))
        self.assertIsNotNone(scrollbar._ulr_scroll_draw_job)
        self.root.update()
        self.assertTrue(scrollbar._canvas.find_withtag("scrollbar_parts"))
        self.assertIsNone(scrollbar._ulr_scroll_draw_job)
        # The same range again schedules no draw.
        scrollbar.set(0.2, 0.6)
        self.assertIsNone(scrollbar._ulr_scroll_draw_job)
        scrollbar.set(0.3, 0.8)
        self.assertEqual(scrollbar.get(), (0.3, 0.8))
        self.root.update()
        self.assertIsNone(scrollbar._ulr_scroll_draw_job)

    def test_scrollbar_destroy_cancels_pending_redraw(self) -> None:
        import customtkinter as ctk

        scrollbar = ctk.CTkScrollbar(self.root, orientation="vertical", height=200)
        scrollbar.pack()
        scrollbar.set(0.1, 0.4)
        job = scrollbar._ulr_scroll_draw_job
        self.assertIsNotNone(job)
        after_info = [str(item) for item in self.root.tk.call("after", "info")]
        self.assertIn(str(job), after_info)
        scrollbar.destroy()
        self.assertIsNone(scrollbar._ulr_scroll_draw_job)
        after_info = [str(item) for item in self.root.tk.call("after", "info")]
        self.assertNotIn(str(job), after_info)
        self.root.update()

        # Destroying a parent frame (as a page rebuild does) also cancels
        # queued redraws of scrollbars inside it.
        frame = ctk.CTkFrame(self.root)
        frame.pack()
        nested = ctk.CTkScrollbar(frame, orientation="vertical", height=100)
        nested.pack()
        nested.set(0.2, 0.5)
        nested_job = nested._ulr_scroll_draw_job
        self.assertIsNotNone(nested_job)
        frame.destroy()
        self.assertIsNone(nested._ulr_scroll_draw_job)
        after_info = [str(item) for item in self.root.tk.call("after", "info")]
        self.assertNotIn(str(nested_job), after_info)

    def test_option_menu_and_appearance_switch_draw(self) -> None:
        import time

        import customtkinter as ctk
        from customtkinter.windows.widgets.appearance_mode.appearance_mode_tracker import (
            AppearanceModeTracker,
        )

        menu = ctk.CTkOptionMenu(self.root, values=["A", "B"], command=lambda _value: None)
        menu.pack()
        self.root.update()
        self.assertTrue(menu._canvas.find_all())
        menu.set("B")
        self.root.update()
        self.assertEqual(menu.get(), "B")
        try:
            ctk.set_appearance_mode("dark")
            # Let the tracker tick once: the mode is user-controlled now, so
            # its 30 ms system-theme poll loop stops instead of re-arming.
            time.sleep(0.05)
            self.root.update()
            self.assertIsNotNone(menu._canvas.find_all())
            label = ctk.CTkLabel(self.root, text="Hello")
            label.pack()
            self.root.update()
            self.assertTrue(label._canvas.find_all())
            # Asking for system mode again restarts the poll loop.
            ctk.set_appearance_mode("system")
            self.assertTrue(AppearanceModeTracker.update_loop_running is True)
        finally:
            ctk.set_appearance_mode("light")
            time.sleep(0.05)
            self.root.update()
        self.assertTrue(AppearanceModeTracker.update_loop_running is False)


if __name__ == "__main__":
    unittest.main()
