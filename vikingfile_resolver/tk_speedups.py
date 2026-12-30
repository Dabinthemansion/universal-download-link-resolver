"""Speed fixes for the pinned CustomTkinter 6.0.0 widget library.

CustomTkinter 6.0.0 calls ``update_idletasks()`` at the end of three hot draw
paths: ``CTkScrollbar._draw``, ``CTkOptionMenu._draw`` and
``CTkBaseClass._set_appearance_mode``. A Tk ``update_idletasks`` call flushes
every pending idle task in the whole Tk interpreter, so each redraw of one of
those widgets also redraws every other widget that is waiting for idle work.
Building a page, scrolling, resizing or switching the theme then snowballs into
nested redraws and becomes several times slower than needed.

``install_tk_speedups()`` wraps the installed methods (it does not copy their
drawing code) and hides the idle flush for the duration of the call, so the
normal Tk idle loop paints the same result once. Scrollbar ``set()`` calls are
also coalesced: a burst of scroll commands stores the newest range and draws
the thumb once on the next idle turn. A rounded-rectangle draw with the same
geometry as the last draw of that widget reuses the existing shape parts, so
a color-only change does not rebuild the geometry. Calling
``install_tk_speedups()`` more than once is safe.
"""

from __future__ import annotations

import tkinter as tk


def _noop(*_args: object, **_kwargs: object) -> None:
    return None


def _call_without_idle_flush(canvas: object, draw: object) -> object:
    """Run ``draw()`` while ``canvas.update_idletasks()`` does nothing."""
    try:
        canvas.update_idletasks = _noop  # type: ignore[attr-defined]
    except Exception:
        return draw()  # type: ignore[operator]
    try:
        return draw()  # type: ignore[operator]
    finally:
        try:
            del canvas.update_idletasks  # type: ignore[attr-defined]
        except Exception:
            pass


def _under_skipped_root(widget: object) -> bool:
    current: object | None = widget
    for _ in range(80):
        if current is None:
            return False
        if getattr(current, "_ulr_skip_appearance_draw", False):
            return True
        current = getattr(current, "master", None)
    return False


class skip_appearance_redraw:
    """Context manager: update the mode of widgets below these roots without redrawing.

    Hidden pages that are about to be rebuilt for the new palette, and a
    visible Benchmark page that is about to be retinted for it, are marked
    with this manager during ``ctk.set_appearance_mode``. Their widgets get the
    new stored mode, but they are not redrawn because the rebuild or retint
    that follows sets the new colors. This avoids redrawing a page twice.
    """

    def __init__(self, roots: object) -> None:
        self._roots = [root for root in roots if root is not None]

    def __enter__(self) -> "skip_appearance_redraw":
        for root in self._roots:
            try:
                setattr(root, "_ulr_skip_appearance_draw", True)
            except Exception:
                pass
        return self

    def __exit__(self, *_exc: object) -> bool:
        for root in self._roots:
            try:
                delattr(root, "_ulr_skip_appearance_draw")
            except Exception:
                pass
        return False


def _import_customtkinter():
    try:
        from customtkinter.windows.widgets import ctk_optionmenu, ctk_scrollbar
        from customtkinter.windows.widgets.appearance_mode import CTkAppearanceModeBaseClass
        from customtkinter.windows.widgets.core_widget_classes import ctk_base_class as ctk_base
    except Exception:
        return None
    return ctk_optionmenu, ctk_scrollbar, CTkAppearanceModeBaseClass, ctk_base


def _import_appearance_tracker():
    try:
        from customtkinter.windows.widgets.appearance_mode.appearance_mode_tracker import (
            AppearanceModeTracker,
        )
    except Exception:
        return None
    return AppearanceModeTracker


def _import_draw_engine():
    try:
        from customtkinter.windows.widgets.core_rendering.draw_engine import DrawEngine
    except Exception:
        return None
    return DrawEngine


def is_installed() -> bool:
    """True when the CustomTkinter speed fixes are active."""
    widgets = _import_customtkinter()
    tracker_cls = _import_appearance_tracker()
    draw_engine = _import_draw_engine()
    if widgets is None or tracker_cls is None or draw_engine is None:
        return False
    ctk_optionmenu, ctk_scrollbar, _appearance_base, ctk_base = widgets
    return bool(
        getattr(ctk_optionmenu.CTkOptionMenu, "_ulr_fast_draw", False)
        and getattr(ctk_scrollbar.CTkScrollbar, "_ulr_fast_draw", False)
        and getattr(ctk_base.CTkBaseClass, "_ulr_fast_appearance", False)
        and getattr(draw_engine, "_ulr_fast_rounded", False)
        and getattr(tracker_cls, "_ulr_fast", False)
        and getattr(tk.Misc, "_ulr_fast_destroy", False)
    )


def _install_option_menu_patch(option_cls) -> None:
    if getattr(option_cls, "_ulr_fast_draw", False):
        return
    original_option_draw = option_cls._draw

    def fast_option_draw(self, no_color_updates=False):
        canvas = getattr(self, "_canvas", None)
        if canvas is None or "update_idletasks" not in original_option_draw.__code__.co_names:
            return original_option_draw(self, no_color_updates)
        return _call_without_idle_flush(
            canvas, lambda: original_option_draw(self, no_color_updates)
        )

    option_cls._draw = fast_option_draw
    option_cls._ulr_fast_draw = True


def _cancel_scroll_job(widget: object) -> None:
    pending = getattr(widget, "_ulr_scroll_draw_job", None)
    if pending is None:
        return
    widget._ulr_scroll_draw_job = None  # type: ignore[attr-defined]
    try:
        widget.after_cancel(pending)  # type: ignore[attr-defined]
    except Exception:
        pass


def _cancel_scroll_jobs_in(widget: object) -> None:
    """Cancel queued scrollbar redraws on a widget and all its descendants."""
    _cancel_scroll_job(widget)
    children = getattr(widget, "children", None)
    if children:
        for child in list(children.values()):
            _cancel_scroll_jobs_in(child)


def _install_scrollbar_patch(scroll_cls) -> None:
    if getattr(scroll_cls, "_ulr_fast_draw", False):
        return
    original_scroll_draw = scroll_cls._draw
    original_scroll_set = scroll_cls.set

    def fast_scroll_draw(self, no_color_updates=False):
        _cancel_scroll_job(self)
        canvas = getattr(self, "_canvas", None)
        if canvas is None or "update_idletasks" not in original_scroll_draw.__code__.co_names:
            return original_scroll_draw(self, no_color_updates)
        return _call_without_idle_flush(
            canvas, lambda: original_scroll_draw(self, no_color_updates)
        )

    def run_scroll_draw(self) -> None:
        self._ulr_scroll_draw_job = None
        try:
            if self.winfo_exists():
                fast_scroll_draw(self)
        except tk.TclError:
            pass

    def fast_scroll_set(self, start_value, end_value):
        try:
            start = float(start_value)
            end = float(end_value)
        except (TypeError, ValueError):
            return original_scroll_set(self, start_value, end_value)
        if start == getattr(self, "_start_value", None) and end == getattr(
            self, "_end_value", None
        ):
            return None
        self._start_value = start
        self._end_value = end
        if getattr(self, "_ulr_scroll_draw_job", None) is not None:
            return None
        try:
            self._ulr_scroll_draw_job = self.after_idle(lambda: run_scroll_draw(self))
        except (tk.TclError, RuntimeError):
            fast_scroll_draw(self)
        return None

    scroll_cls._draw = fast_scroll_draw
    scroll_cls.set = fast_scroll_set
    scroll_cls._ulr_fast_draw = True


def _install_destroy_patch() -> None:
    if getattr(tk.Misc, "_ulr_fast_destroy", False):
        return
    original_destroy = tk.Misc.destroy

    def fast_destroy(self):
        # Tk destroys child widgets inside Tcl without calling their Python
        # destroy methods, so cancel queued scrollbar redraws for the whole
        # subtree here. No stale after callback can then fire after the
        # page or window is gone.
        _cancel_scroll_jobs_in(self)
        return original_destroy(self)

    tk.Misc.destroy = fast_destroy
    tk.Misc._ulr_fast_destroy = True


def _install_appearance_patch(base_cls, appearance_base) -> None:
    if getattr(base_cls, "_ulr_fast_appearance", False):
        return
    original_appearance = base_cls._set_appearance_mode
    appearance_code = getattr(original_appearance, "__code__", None)
    if appearance_code is not None and "update_idletasks" in appearance_code.co_names:
        def fast_base_appearance(self, mode_string):
            # The CustomTkinter 6.0.0 body of this method is: update the
            # stored mode, redraw the widget, then flush all idle tasks. The
            # flush is the slow part; the normal idle loop draws the widget.
            appearance_base._set_appearance_mode(self, mode_string)
            if _under_skipped_root(self):
                return
            self._draw()

        base_cls._set_appearance_mode = fast_base_appearance
    base_cls._ulr_fast_appearance = True


def _install_draw_engine_patch(draw_engine_cls) -> None:
    """Reuse rounded-rectangle shape parts when the geometry did not change.

    CustomTkinter's rounded-rectangle draw rebuilds the shape with many
    canvas calls on every draw, also when only a color changed. The shape only
    depends on the size, corner radius, border width and drawing method, so a
    draw with the same values keeps the existing parts and returns False.
    """
    if draw_engine_cls is None or getattr(draw_engine_cls, "_ulr_fast_rounded", False):
        return
    original = draw_engine_cls.draw_rounded_rect_with_border
    code = getattr(original, "__code__", None)
    if code is None or "_DrawEngine__draw_rounded_rect_with_border_font_shapes" not in code.co_names:
        draw_engine_cls._ulr_fast_rounded = True
        return

    def fast_rounded_rect(
        self,
        width,
        height,
        corner_radius,
        border_width,
        overwrite_preferred_drawing_method=None,
    ):
        method = overwrite_preferred_drawing_method
        if method is None:
            method = self.preferred_drawing_method
        key = (
            width,
            height,
            corner_radius,
            border_width,
            method,
            self._round_width_to_even_numbers,
            self._round_height_to_even_numbers,
        )
        if getattr(self, "_ulr_rounded_key", None) == key:
            return False
        result = original(
            self, width, height, corner_radius, border_width, overwrite_preferred_drawing_method
        )
        self._ulr_rounded_key = key
        return result

    draw_engine_cls.draw_rounded_rect_with_border = fast_rounded_rect
    draw_engine_cls._ulr_fast_rounded = True


def _install_tracker_patch(tracker_cls) -> None:
    # CustomTkinter polls the system theme every 30 ms once the first widget
    # exists, even after the app has selected light or dark itself. When the
    # mode is user-controlled there is nothing to poll, so stop the loop. If
    # "system" mode is requested, the loop starts again.
    if tracker_cls is None or getattr(tracker_cls, "_ulr_fast", False):
        return
    original_update = tracker_cls.update.__func__
    original_set_mode = tracker_cls.set_appearance_mode.__func__

    def fast_tracker_update(cls):
        if cls.appearance_mode_set_by != "system":
            cls.update_loop_running = False
            return
        original_update(cls)

    def fast_set_mode(cls, mode_string):
        result = original_set_mode(cls, mode_string)
        if str(mode_string).lower() == "system" and not cls.update_loop_running:
            for app in list(cls.app_list):
                try:
                    app.after(cls.update_loop_interval, cls.update)
                    cls.update_loop_running = True
                    break
                except Exception:
                    continue
        return result

    tracker_cls.update = classmethod(fast_tracker_update)
    tracker_cls.set_appearance_mode = classmethod(fast_set_mode)
    tracker_cls._ulr_fast = True


def install_tk_speedups() -> bool:
    """Apply the CustomTkinter 6.0.0 speed fixes. Return True when active."""
    widgets = _import_customtkinter()
    if widgets is None:
        return False
    ctk_optionmenu, ctk_scrollbar, appearance_base, ctk_base = widgets
    _install_option_menu_patch(ctk_optionmenu.CTkOptionMenu)
    _install_scrollbar_patch(ctk_scrollbar.CTkScrollbar)
    _install_appearance_patch(ctk_base.CTkBaseClass, appearance_base)
    _install_draw_engine_patch(_import_draw_engine())
    _install_destroy_patch()
    _install_tracker_patch(_import_appearance_tracker())
    return is_installed()


__all__ = ["install_tk_speedups", "is_installed", "skip_appearance_redraw"]
