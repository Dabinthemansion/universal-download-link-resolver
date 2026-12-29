"""Focused tests for QueuePanelHandlersMixin: manager, add, overview, settings and unread handlers.

The mixin is tested on a fake host object with fake widgets, variables and
engine, so no Tk root or window is created.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from vikingfile_resolver.download_managers import manager_display_name
from vikingfile_resolver.models import ContentKind, ResolveState
from vikingfile_resolver.queue_display import AUTO_MANAGER_LABEL, LABEL_TO_MANAGER
from vikingfile_resolver.queue_models import AUTO_MANAGER, QueueError
from vikingfile_resolver.queue_panel_handlers import QueuePanelHandlersMixin

PALETTE = {"muted": "#muted", "success_fg": "#success", "error_fg": "#error", "info_fg": "#info"}
MANAGER_LABEL_ARIA2 = next(label for label, key in LABEL_TO_MANAGER.items() if key == "aria2")
MANAGER_LABEL_MOTRIX = next(label for label, key in LABEL_TO_MANAGER.items() if key == "motrix")


class _FakeWidget:
    def __init__(self, *, exists: bool = True, manager: str = "pack") -> None:
        self.options: dict[str, object] = {}
        self.exists = exists
        self.manager = manager
        self.pack_calls: list[dict[str, object]] = []
        self.forgotten = 0

    def winfo_exists(self) -> bool:
        return self.exists

    def winfo_manager(self) -> str:
        return self.manager

    def configure(self, **kwargs: object) -> None:
        self.options.update(kwargs)

    def pack(self, **kwargs: object) -> None:
        self.manager = "pack"
        self.pack_calls.append(kwargs)

    def pack_forget(self) -> None:
        self.manager = ""
        self.forgotten += 1


class _FakeVar:
    def __init__(self, value: object = "") -> None:
        self.value = value

    def get(self) -> object:
        return self.value

    def set(self, value: object) -> None:
        self.value = value


class _FakeBox:
    def __init__(self, text: str = "", *, fail_get: bool = False) -> None:
        self.text = text
        self.fail_get = fail_get
        self.deleted: list[tuple[object, ...]] = []

    def get(self, *_args: object) -> str:
        if self.fail_get:
            raise RuntimeError("text box is gone")
        return self.text

    def delete(self, *args: object) -> None:
        self.deleted.append(args)
        self.text = ""


class _FakeEngine:
    def __init__(self) -> None:
        self.settings = SimpleNamespace(download_dir="D:\\Old")
        self.update_calls: list[dict[str, object]] = []
        self.update_error: Exception | None = None
        self.managers: list[object] = []
        self.recommendation: object | None = None
        self.recommend_kwargs: list[object] = []
        self.add_report: object | None = None
        self.add_call: dict[str, object] = {}
        self.add_result: object | None = None
        self.add_resolved_call: dict[str, object] = {}
        self.manager_force_calls: list[bool] = []
        self.pause_result = ""
        self.resume_result = ""
        self.clear_completed_count = 0
        self.cleared_notifications = 0
        self.cleared_history = 0

    def update_settings(self, payload: dict[str, object]) -> object:
        self.update_calls.append(dict(payload))
        if self.update_error is not None:
            raise self.update_error
        for key, value in payload.items():
            setattr(self.settings, key, value)
        return self.settings

    def available_managers(self, *, manual_paths: object = None, force: bool = False) -> list[object]:
        self.manager_force_calls.append(force)
        return list(self.managers)

    def recommend_manager(self, manager_infos: object = None) -> object | None:
        self.recommend_kwargs.append(manager_infos)
        return self.recommendation

    def add_links_with_report(
        self, text: str, *, manager_id: str | None = None, priority: str | None = None
    ) -> object:
        self.add_call = {"text": text, "manager_id": manager_id, "priority": priority}
        if isinstance(self.add_report, Exception):
            raise self.add_report
        return self.add_report

    def add_resolved(
        self, result: object, *, manager_id: str | None = None, priority: str | None = None
    ) -> object:
        self.add_resolved_call = {"result": result, "manager_id": manager_id, "priority": priority}
        if isinstance(self.add_result, Exception):
            raise self.add_result
        return self.add_result

    def pause_all(self) -> str:
        return self.pause_result

    def resume_all(self) -> str:
        return self.resume_result

    def clear_completed(self) -> int:
        return self.clear_completed_count

    def clear_notifications(self) -> None:
        self.cleared_notifications += 1

    def clear_history(self) -> None:
        self.cleared_history += 1


class _FakeHost(QueuePanelHandlersMixin):
    def __init__(self, engine: _FakeEngine | None = None) -> None:
        self.engine = engine or _FakeEngine()
        self.c = dict(PALETTE)
        self._manager_infos: dict[str, object] = {}
        self._manager_available: dict[str, bool] = {}
        self._loading_settings = False
        self._closed = False
        self._unread = 0
        self._seen_notifications: set[str] = {"old"}
        self._latest_notification_id: str | None = "old"
        self._notif_signature: tuple[object, ...] | None = ("old",)
        self._history_signature: tuple[object, ...] | None = ("old",)
        self._search_text = ""
        self._filter_value = "All"
        self._add_text = ""
        self._row_signature: tuple[object, ...] | None = ("old",)
        self._has_resolved = False
        self._get_result = lambda: None
        self._on_unread_change = None
        self.poll_calls: list[bool] = []
        self.sync_calls = 0
        self.add_status = _FakeWidget()
        self.queue_hint = _FakeWidget()
        self.routing_hint = _FakeWidget()
        self.managers_status = _FakeWidget()
        self.add_resolved_button = _FakeWidget()
        self.settings_note = _FakeWidget(manager="")
        self.download_dir_var = _FakeVar("D:\\Old")
        self.add_box = _FakeBox()
        self.default_manager_var = _FakeVar(AUTO_MANAGER_LABEL)
        self.default_priority_var = _FakeVar("Normal")
        self.search_var = _FakeVar("")
        self.filter_var = _FakeVar("All")
        self.mode_var = _FakeVar("Parallel")
        self.max_simultaneous_var = _FakeVar("2")
        self.connections_var = _FakeVar("4")
        self.max_per_host_var = _FakeVar("1")
        self.auto_retry_var = _FakeVar(True)
        self.retry_limit_var = _FakeVar("2")
        self.retry_interval_var = _FakeVar("10")
        self.organize_var = _FakeVar(True)
        self.delete_temp_var = _FakeVar(False)
        self.routing_pref_var = _FakeVar("Balanced")
        self.notif_vars = {"started": _FakeVar(True), "completed": _FakeVar(False)}

    def poll(self, force: bool = False) -> None:
        self.poll_calls.append(force)

    def _sync_manual_paths(self) -> None:
        self.sync_calls += 1

    def winfo_toplevel(self) -> str:
        return "root"


class QueuePanelHandlersTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = _FakeEngine()
        self.host = _FakeHost(self.engine)

    def test_notify_unread_calls_callback_and_swallows_errors(self) -> None:
        calls: list[int] = []
        self.host._on_unread_change = calls.append
        self.host._unread = 3
        self.host._notify_unread()
        self.assertEqual(calls, [3])

        def broken(_count: int) -> None:
            raise RuntimeError("callback failed")

        self.host._on_unread_change = broken
        self.host._notify_unread()
        self.host._on_unread_change = None
        self.host._notify_unread()
        self.assertEqual(calls, [3])

    def test_on_resolved_requires_ready_file_result_and_toggles_button(self) -> None:
        ready = SimpleNamespace(
            state=ResolveState.READY, kind=ContentKind.FILE, final_url="https://example.test/a.bin"
        )
        self.host.on_resolved(ready)
        self.assertTrue(self.host._has_resolved)
        self.assertEqual(self.host.add_resolved_button.options["state"], "normal")

        other_state = next(state for state in ResolveState if state is not ResolveState.READY)
        for bad in (
            None,
            SimpleNamespace(state=ResolveState.READY, kind=ContentKind.FILE, final_url=""),
            SimpleNamespace(state=ResolveState.READY, kind=ContentKind.WEBPAGE, final_url="https://x.test"),
            SimpleNamespace(state=other_state, kind=ContentKind.FILE, final_url="https://x.test"),
        ):
            self.host.on_resolved(bad)
            self.assertFalse(self.host._has_resolved)
            self.assertEqual(self.host.add_resolved_button.options["state"], "disabled")

        self.host.add_resolved_button.exists = False
        self.host.on_resolved(ready)
        self.assertTrue(self.host._has_resolved)

    def test_status_helpers_set_tone_colors_and_skip_missing_widgets(self) -> None:
        self.host._set_add_status("Saved", "ok")
        self.assertEqual(self.host.add_status.options, {"text": "Saved", "text_color": "#success"})
        self.host._set_add_status("Note", "info")
        self.assertEqual(self.host.add_status.options["text_color"], "#info")
        self.host._set_add_status("Plain")
        self.assertEqual(self.host.add_status.options["text_color"], "#muted")
        self.host._set_add_status("Odd", "unknown")
        self.assertEqual(self.host.add_status.options["text_color"], "#muted")
        self.host.add_status.options.clear()
        self.host.add_status.exists = False
        self.host._set_add_status("Hidden", "error")
        self.assertEqual(self.host.add_status.options, {})

        self.host._set_queue_hint("Boom", "error")
        self.assertEqual(self.host.queue_hint.options, {"text": "Boom", "text_color": "#error"})
        self.host._set_queue_hint("Done", "ok")
        self.assertEqual(self.host.queue_hint.options["text_color"], "#success")
        self.host._set_queue_hint("")
        self.assertEqual(self.host.queue_hint.options, {"text": "", "text_color": "#muted"})
        del self.host.queue_hint
        self.host._set_queue_hint("Missing", "error")

    def test_selected_add_manager_maps_labels_and_falls_back_to_auto(self) -> None:
        self.assertEqual(self.host._selected_add_manager(), AUTO_MANAGER)
        self.host.default_manager_var.set(MANAGER_LABEL_ARIA2)
        self.assertEqual(self.host._selected_add_manager(), LABEL_TO_MANAGER[MANAGER_LABEL_ARIA2])
        self.host.default_manager_var.set("Unknown manager")
        self.assertEqual(self.host._selected_add_manager(), AUTO_MANAGER)

    def test_set_destination_updates_folder_and_returns_error_messages(self) -> None:
        self.host.settings_note.manager = "pack"
        self.assertIsNone(self.host.set_destination(r"D:\New"))
        self.assertEqual(self.engine.update_calls, [{"download_dir": "D:\\New"}])
        self.assertEqual(self.host.download_dir_var.get(), "D:\\New")
        self.assertEqual(self.host.settings_note.manager, "")
        self.assertEqual(
            self.host.add_status.options,
            {"text": "New downloads will be saved to D:\\New.", "text_color": "#muted"},
        )

        self.engine.update_error = QueueError("Folder denied", hint="Pick another folder.")
        self.assertEqual(
            self.host.set_destination(r"Z:\Blocked"), "Folder denied Pick another folder."
        )
        self.assertEqual(
            self.host.add_status.options,
            {"text": "Folder denied Pick another folder.", "text_color": "#error"},
        )
        self.engine.update_error = QueueError("Folder invalid")
        self.assertEqual(self.host.set_destination(""), "Folder invalid")
        self.assertEqual(self.host.add_status.options["text"], "Folder invalid")

    def test_settings_payload_parses_values_and_falls_back_to_defaults(self) -> None:
        self.host.download_dir_var.set(" D:\\Downloads ")
        self.host.mode_var.set("Sequential")
        self.host.max_simultaneous_var.set("3")
        self.host.connections_var.set("6")
        self.host.max_per_host_var.set("2")
        self.host.auto_retry_var.set(False)
        self.host.retry_limit_var.set("4")
        self.host.retry_interval_var.set("15")
        self.host.organize_var.set(False)
        self.host.delete_temp_var.set(True)
        self.host.routing_pref_var.set("Prefer measured speed")
        self.assertEqual(
            self.host._settings_payload(),
            {
                "download_dir": "D:\\Downloads",
                "mode": "sequential",
                "max_simultaneous": 3,
                "connections_per_download": 6,
                "max_per_host": 2,
                "auto_retry": False,
                "retry_limit": 4,
                "retry_interval_seconds": 15,
                "organize_by_provider": False,
                "delete_temp_on_cancel": True,
                "routing_preference": "speed",
            },
        )

        for var in (
            self.host.max_simultaneous_var,
            self.host.connections_var,
            self.host.max_per_host_var,
        ):
            var.set("junk")
        for var in (
            self.host.auto_retry_var,
            self.host.organize_var,
            self.host.delete_temp_var,
        ):
            var.set("")
        self.host.retry_limit_var.set("")
        self.host.retry_interval_var.set("many")
        self.host.mode_var.set("Parallel")
        self.host.routing_pref_var.set("Unknown")
        payload = self.host._settings_payload()
        self.assertEqual(payload["mode"], "parallel")
        self.assertEqual(payload["max_simultaneous"], 2)
        self.assertEqual(payload["connections_per_download"], 4)
        self.assertEqual(payload["max_per_host"], 1)
        self.assertEqual(payload["retry_limit"], 2)
        self.assertEqual(payload["retry_interval_seconds"], 10)
        self.assertEqual(payload["routing_preference"], "balanced")
        self.assertFalse(payload["auto_retry"])
        self.assertFalse(payload["organize_by_provider"])
        self.assertFalse(payload["delete_temp_on_cancel"])

    def test_settings_changed_saves_payload_and_shows_or_hides_error_note(self) -> None:
        self.host._loading_settings = True
        self.host._on_settings_changed()
        self.assertEqual(self.engine.update_calls, [])
        self.host._loading_settings = False
        self.host._closed = True
        self.host._on_settings_changed()
        self.assertEqual(self.engine.update_calls, [])

        self.host._closed = False
        self.host._on_settings_changed()
        self.assertEqual(self.engine.update_calls, [self.host._settings_payload()])
        self.assertEqual(self.host._row_signature, None)
        self.assertIn("Auto routing: no ready download manager", self.host.routing_hint.options["text"])
        self.assertEqual(self.host.settings_note.pack_calls, [])

        self.host.settings_note.manager = "pack"
        self.host.settings_note.options.clear()
        self.engine.update_error = QueueError("Folder denied", hint="Pick another folder.")
        self.host._row_signature = ("stale",)
        self.host._on_settings_changed("ignored")
        self.assertEqual(self.host.settings_note.options, {"text": "Folder denied"})
        self.assertEqual(self.host.settings_note.manager, "pack")
        self.assertEqual(self.host._row_signature, ("stale",))

        self.host.settings_note.manager = ""
        self.host._on_settings_changed()
        self.assertEqual(self.host.settings_note.pack_calls, [{"fill": "x", "pady": (4, 0)}])
        self.assertEqual(len(self.engine.update_calls), 3)

    def test_notification_prefs_changed_saves_booleans_and_ignores_queue_errors(self) -> None:
        self.host._on_notification_prefs_changed()
        self.assertEqual(
            self.engine.update_calls, [{"notify_started": True, "notify_completed": False}]
        )
        self.host._loading_settings = True
        self.host._on_notification_prefs_changed()
        self.assertEqual(len(self.engine.update_calls), 1)
        self.host._loading_settings = False
        self.engine.update_error = QueueError("Denied")
        self.host._on_notification_prefs_changed()
        self.assertEqual(len(self.engine.update_calls), 2)

    def test_clear_notifications_and_history_reset_state_and_poll(self) -> None:
        unread_calls: list[int] = []
        self.host._on_unread_change = unread_calls.append
        self.host._unread = 4
        self.host._on_clear_notifications()
        self.assertEqual(self.engine.cleared_notifications, 1)
        self.assertEqual(self.host._seen_notifications, set())
        self.assertEqual(self.host._unread, 0)
        self.assertEqual(unread_calls, [0])
        self.assertIsNone(self.host._notif_signature)
        self.assertIsNone(self.host._latest_notification_id)
        self.assertEqual(self.host.poll_calls, [True])

        self.host._on_clear_history()
        self.assertEqual(self.engine.cleared_history, 1)
        self.assertIsNone(self.host._history_signature)
        self.assertEqual(self.host.poll_calls, [True, True])

    def test_refresh_managers_ui_reports_ready_and_missing_managers(self) -> None:
        aria2 = SimpleNamespace(id="aria2", ready=True, executable="aria2c.exe")
        fdm = SimpleNamespace(id="fdm", ready=False, executable=None)
        self.engine.managers = [fdm, aria2]
        self.host._refresh_managers_ui()
        self.assertEqual(self.host._manager_infos, {"fdm": fdm, "aria2": aria2})
        self.assertEqual(self.host._manager_available, {"fdm": False, "aria2": True})
        from vikingfile_resolver.queue_models import MANAGER_ORDER

        missing_names = ", ".join(
            manager_display_name(mid) for mid in MANAGER_ORDER if mid != "aria2"
        )
        self.assertEqual(
            self.host.managers_status.options["text"],
            f"Ready: aria2c. Not found or not ready: {missing_names}. "
            "Queue items for a missing manager fail with a note. "
            "Program paths come from the Benchmark tab.",
        )
        self.assertEqual(
            self.host.routing_hint.options["text"],
            "Auto routing: no ready download manager was found. Set a program path or install a "
            "manager, or select a manager to override.",
        )
        self.assertEqual(self.engine.recommend_kwargs, [[fdm, aria2]])

        del self.host.managers_status
        self.host._refresh_managers_ui()
        self.assertEqual(self.engine.manager_force_calls, [False, False])

    def test_routing_hint_covers_manual_override_recommendation_and_no_manager(self) -> None:
        self.host._update_routing_hint()
        self.assertEqual(
            self.host.routing_hint.options,
            {
                "text": "Auto routing: no ready download manager was found. Set a program path or "
                "install a manager, or select a manager to override.",
                "text_color": "#muted",
            },
        )

        self.host.default_manager_var.set(MANAGER_LABEL_MOTRIX)
        self.host._update_routing_hint()
        self.assertEqual(
            self.host.routing_hint.options["text"],
            f"Manual override is active: new downloads use {manager_display_name('motrix')}. "
            "Select Auto (recommended) to use automatic routing again.",
        )

        self.host.default_manager_var.set(AUTO_MANAGER_LABEL)
        self.engine.recommendation = SimpleNamespace(
            manager_id="aria2", manager_name="aria2c", reason="Fastest measured speed"
        )
        self.host._update_routing_hint()
        self.assertEqual(
            self.host.routing_hint.options["text"],
            "Auto routing now recommends aria2c: Fastest measured speed. Select a manager to override.",
        )

        self.engine.recommendation = SimpleNamespace(manager_id="", manager_name="", reason="")
        self.host.routing_hint.options.clear()
        self.host._update_routing_hint()
        self.assertIn("no ready download manager", self.host.routing_hint.options["text"])

        self.engine.recommendation = None
        self.host.routing_hint.options.clear()
        del self.host.routing_hint
        self.host._update_routing_hint()

    def test_add_links_reports_auto_manual_duplicate_and_error_cases(self) -> None:
        self.host.add_box = _FakeBox("  https://vikingfile.com/f/one  https://vikingfile.com/f/two")
        self.host.default_priority_var.set("High")
        self.engine.add_report = SimpleNamespace(
            added=[SimpleNamespace(manager_id="aria2"), SimpleNamespace(manager_id="fdm")],
            skipped_count=1,
            skipped=[SimpleNamespace(message="Already queued.")],
            flagged_count=2,
        )
        self.host._on_add_links()
        self.assertEqual(
            self.engine.add_call,
            {"text": "  https://vikingfile.com/f/one  https://vikingfile.com/f/two", "manager_id": "auto", "priority": "High"},
        )
        self.assertEqual(
            self.host.add_status.options,
            {
                "text": "Added 2 download(s) with auto routing: aria2c, Free Download Manager. "
                "1 duplicate(s) skipped. 2 possible previous file match(es) noted.",
                "text_color": "#success",
            },
        )
        self.assertEqual(self.host.add_box.text, "")
        self.assertEqual(self.host.add_box.deleted, [("1.0", "end")])
        self.assertEqual(self.host._add_text, "")
        self.assertIsNone(self.host._row_signature)
        self.assertEqual(self.host.poll_calls, [True])

        self.host.default_manager_var.set(MANAGER_LABEL_ARIA2)
        self.host.add_box = _FakeBox("https://vikingfile.com/f/three")
        self.engine.add_report = SimpleNamespace(
            added=[SimpleNamespace(manager_id="aria2")],
            skipped_count=0,
            skipped=[],
            flagged_count=0,
        )
        self.host._on_add_links()
        self.assertEqual(
            self.host.add_status.options,
            {"text": "Added 1 download(s) to the queue.", "text_color": "#success"},
        )
        self.assertEqual(self.engine.add_call["manager_id"], "aria2")

        self.host.add_box = _FakeBox("https://vikingfile.com/f/dup")
        self.engine.add_report = SimpleNamespace(
            added=[], skipped_count=1, skipped=[SimpleNamespace(message="Already queued.")], flagged_count=0
        )
        self.host._on_add_links()
        self.assertEqual(
            self.host.add_status.options,
            {"text": "No links were added: 1 duplicate(s) skipped. Already queued.", "text_color": "#error"},
        )

        self.engine.add_report = SimpleNamespace(added=[], skipped_count=0, skipped=[], flagged_count=0)
        self.host._on_add_links()
        self.assertEqual(
            self.host.add_status.options,
            {"text": "No links were added to the queue.", "text_color": "#error"},
        )

        self.host.add_box = _FakeBox("", fail_get=True)
        self.engine.add_report = QueueError("Queue full", hint="Wait for a download to finish.")
        self.host._on_add_links()
        self.assertEqual(self.engine.add_call["text"], "")
        self.assertEqual(
            self.host.add_status.options,
            {"text": "Queue full Wait for a download to finish.", "text_color": "#error"},
        )
        self.assertEqual(self.host.add_box.deleted, [])

    def test_add_resolved_reports_auto_manual_duplicate_note_and_error(self) -> None:
        result = SimpleNamespace(name="clip.mp4")
        self.host._get_result = lambda: result
        self.engine.add_result = SimpleNamespace(
            filename="clip.mp4", manager_id="aria2", notes=("Duplicate check: matches history",)
        )
        self.host._on_add_resolved()
        self.assertEqual(self.engine.add_resolved_call["manager_id"], "auto")
        self.assertEqual(self.engine.add_resolved_call["priority"], "Normal")
        self.assertEqual(
            self.host.add_status.options,
            {
                "text": "Added “clip.mp4” with auto routing: aria2c. Possible previous file match noted.",
                "text_color": "#success",
            },
        )
        self.assertEqual(self.host.poll_calls, [True])
        self.assertIsNone(self.host._row_signature)

        self.host.default_manager_var.set(MANAGER_LABEL_MOTRIX)
        self.engine.add_result = SimpleNamespace(filename="plan.zip", manager_id="motrix", notes=())
        self.host._on_add_resolved(priority="Low")
        self.assertEqual(self.engine.add_resolved_call["manager_id"], "motrix")
        self.assertEqual(self.engine.add_resolved_call["priority"], "Low")
        self.assertEqual(
            self.host.add_status.options,
            {"text": "Added “plan.zip” to the queue.", "text_color": "#success"},
        )

        self.engine.add_result = QueueError("Not ready", hint="Resolve a file link first.")
        self.host._on_add_resolved("aria2", "High")
        self.assertEqual(self.engine.add_resolved_call["manager_id"], "aria2")
        self.assertEqual(self.engine.add_resolved_call["priority"], "High")
        self.assertEqual(
            self.host.add_status.options,
            {"text": "Not ready Resolve a file link first.", "text_color": "#error"},
        )

    def test_overview_handlers_update_state_hints_and_poll(self) -> None:
        self.host.search_var.set("  My File ")
        self.host._on_search_changed()
        self.assertEqual(self.host._search_text, "my file")
        self.assertIsNone(self.host._row_signature)
        self.assertEqual(self.host.poll_calls, [True])

        self.host._on_filter_changed("Paused")
        self.assertEqual(self.host._filter_value, "Paused")
        self.assertIsNone(self.host._row_signature)
        self.host._on_filter_changed("Bogus")
        self.assertEqual(self.host._filter_value, "All")
        self.assertEqual(self.host.poll_calls, [True, True, True])

        self.engine.pause_result = "Queue paused."
        self.host._on_pause_all()
        self.assertEqual(
            self.host.queue_hint.options, {"text": "Queue paused.", "text_color": "#error"}
        )
        self.engine.resume_result = ""
        self.host._on_resume_all()
        self.assertEqual(self.host.queue_hint.options, {"text": "", "text_color": "#muted"})

        self.engine.clear_completed_count = 3
        self.host._on_clear_completed()
        self.assertEqual(
            self.host.queue_hint.options,
            {"text": "Removed 3 completed download(s) from the queue.", "text_color": "#success"},
        )
        self.engine.clear_completed_count = 0
        self.host._on_clear_completed()
        self.assertEqual(self.host.queue_hint.options, {"text": "", "text_color": "#muted"})
        self.assertEqual(len(self.host.poll_calls), 7)

    def test_managers_handlers_refresh_and_default_manager_messages(self) -> None:
        self.host._on_refresh_managers()
        self.assertEqual(self.host.sync_calls, 1)
        self.assertEqual(self.engine.manager_force_calls, [True])
        self.assertEqual(
            self.host.add_status.options,
            {"text": "Manager detection refreshed.", "text_color": "#muted"},
        )
        from vikingfile_resolver.queue_models import MANAGER_ORDER

        missing_names = ", ".join(manager_display_name(mid) for mid in MANAGER_ORDER)
        self.assertEqual(
            self.host.managers_status.options["text"],
            f"Not found or not ready: {missing_names}. "
            "Queue items for a missing manager fail with a note. "
            "Program paths come from the Benchmark tab.",
        )

        self.host._on_default_manager_changed(AUTO_MANAGER_LABEL)
        self.assertEqual(self.engine.update_calls[-1], {"default_manager": "auto"})
        self.assertEqual(
            self.host.add_status.options,
            {"text": "Auto routing is on. New downloads use the recommended ready manager.", "text_color": "#muted"},
        )

        self.host.default_manager_var.set(MANAGER_LABEL_MOTRIX)
        self.host._on_default_manager_changed(MANAGER_LABEL_MOTRIX)
        self.assertEqual(self.engine.update_calls[-1], {"default_manager": "motrix"})
        self.assertEqual(
            self.host.add_status.options,
            {
                "text": f"Manual override: new downloads will use {manager_display_name('motrix')}.",
                "text_color": "#muted",
            },
        )
        self.assertIn("Manual override is active", self.host.routing_hint.options["text"])

        self.engine.update_error = QueueError("Denied", hint="Keep the current manager.")
        self.host._on_default_manager_changed(AUTO_MANAGER_LABEL)
        self.assertEqual(self.engine.update_calls[-1], {"default_manager": "auto"})

    def test_browse_folder_uses_initial_directory_and_applies_selection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.host.download_dir_var.set(tmp)
            with mock.patch(
                "vikingfile_resolver.queue_panel_handlers.filedialog.askdirectory"
            ) as ask:
                ask.return_value = ""
                self.host._on_browse_folder()
                self.assertEqual(
                    ask.call_args.kwargs,
                    {
                        "parent": "root",
                        "title": "Choose the queue download folder",
                        "mustexist": False,
                        "initialdir": tmp,
                    },
                )
                self.assertEqual(self.engine.update_calls, [])
                self.assertEqual(self.host.download_dir_var.get(), tmp)

                ask.return_value = r"D:\Chosen"
                self.host._on_browse_folder()
                self.assertEqual(self.host.download_dir_var.get(), r"D:\Chosen")
                self.assertEqual(self.engine.update_calls[-1]["download_dir"], r"D:\Chosen")
                self.assertTrue(Path(tmp).exists())

                ask.side_effect = RuntimeError("dialog failed")
                self.host._on_browse_folder()
                self.assertEqual(self.host.download_dir_var.get(), r"D:\Chosen")
                self.assertEqual(len(self.engine.update_calls), 1)


if __name__ == "__main__":
    unittest.main()
