"""Queue panel handler mixin: manager, add, overview, settings and notification handlers.

``QueuePanelHandlersMixin`` holds the event handlers connected to the Queue tab
controls: manager refresh and default manager choice, adding links and resolved
results, destination choice, search, filter, pause, resume and clear actions,
saving settings, notification preferences and the unread callback. Widgets come
from ``queue_panel_layout.py``, rows from ``queue_rows.py`` and polling, theme
and window events from ``queue_panel_lifecycle.py``. The host
``queue_panel.QueuePanel`` owns the engine, palette, state fields and exports.
"""

from __future__ import annotations

import time
from pathlib import Path
from tkinter import filedialog

from .download_managers import manager_display_name
from .models import ContentKind, ResolveState
from .queue_display import FILTER_OPTIONS, LABEL_TO_MANAGER, ROUTING_LABEL_TO_PREFERENCE
from .queue_models import AUTO_MANAGER, MANAGER_ORDER, QueueError


class QueuePanelHandlersMixin:
    """Handle Queue tab manager, add, overview, settings and notification actions.

    Host interface: state fields (``engine``, ``c``, ``_manager_infos``,
    ``_manager_available``, ``_loading_settings``, ``_closed``, ``_unread``,
    ``_seen_notifications``, ``_latest_notification_id``, ``_notif_signature``,
    ``_history_signature``, ``_search_text``, ``_filter_value``, ``_add_text``,
    ``_row_signature``, ``_has_resolved``, ``_get_result`` and
    ``_on_unread_change``) and ``_sync_manual_paths()`` come from
    ``queue_panel.QueuePanel``; Tk variables and widgets created by
    ``queue_panel_layout.py`` (status labels, ``queue_hint``, buttons, menus,
    checkboxes, entries, ``notif_vars``, ``download_dir_var`` and
    ``settings_note``) come from the layout; ``poll()`` comes from
    ``queue_panel_lifecycle.py``; ``_update_routing_hint()`` and
    ``_set_add_status()`` live in this mixin.
    """

    # -------------------------------------------------------------- managers
    def _refresh_managers_ui(self, *, force: bool = False) -> None:
        now = time.monotonic()
        # Detection scans PATH; skip a second scan when it just ran.
        if (
            not force
            and self._manager_infos
            and now - getattr(self, "_managers_detected_at", 0.0) < 1.0
        ):
            self._apply_managers_status()
            return
        infos = self.engine.available_managers()
        self._managers_detected_at = now
        self._manager_infos = {getattr(info, "id", ""): info for info in infos}
        self._manager_available = {
            key: bool(getattr(info, "ready", False) and getattr(info, "executable", None))
            for key, info in self._manager_infos.items()
        }
        self._apply_managers_status()

    def _apply_managers_status(self) -> None:
        if not hasattr(self, "managers_status"):
            return
        ready: list[str] = []
        missing: list[str] = []
        for manager_id in MANAGER_ORDER:
            name = manager_display_name(manager_id)
            if self._manager_available.get(manager_id):
                ready.append(name)
            else:
                missing.append(name)
        parts: list[str] = []
        if ready:
            parts.append("Ready: " + ", ".join(ready) + ".")
        if missing:
            parts.append("Not found or not ready: " + ", ".join(missing) + ". Queue items for a missing manager fail with a note.")
        parts.append("Program paths come from the Benchmark tab.")
        self.managers_status.configure(text=" ".join(parts))
        self._update_routing_hint()

    def _on_refresh_managers(self) -> None:
        self._sync_manual_paths()
        self._refresh_managers_ui(force=True)
        self._set_add_status("Manager detection refreshed.", "muted")

    def _on_default_manager_changed(self, choice: str) -> None:
        manager_id = LABEL_TO_MANAGER.get(choice, AUTO_MANAGER)
        try:
            self.engine.update_settings({"default_manager": manager_id})
        except QueueError as exc:
            self._set_add_status(exc.message, "error")
        if manager_id == AUTO_MANAGER:
            self._set_add_status("Auto routing is on. New downloads use the recommended ready manager.", "muted")
        else:
            self._set_add_status(
                f"Manual override: new downloads will use {manager_display_name(manager_id)}.", "muted"
            )
        self._update_routing_hint()

    # ---------------------------------------------------------------- adding
    def _set_add_status(self, text: str, tone: str = "muted") -> None:
        if not hasattr(self, "add_status") or not self.add_status.winfo_exists():
            return
        colors = {
            "muted": self.c["muted"],
            "ok": self.c["success_fg"],
            "error": self.c["error_fg"],
            "info": self.c["info_fg"],
        }
        self.add_status.configure(text=text, text_color=colors.get(tone, self.c["muted"]))

    def _selected_add_manager(self) -> str:
        return LABEL_TO_MANAGER.get(self.default_manager_var.get(), AUTO_MANAGER)

    def _update_routing_hint(self) -> None:
        hint = getattr(self, "routing_hint", None)
        if hint is None or not hint.winfo_exists():
            return
        manager_id = self._selected_add_manager()
        if manager_id != AUTO_MANAGER:
            hint.configure(
                text=(
                    f"Manual override is active: new downloads use {manager_display_name(manager_id)}. "
                    "Select Auto (recommended) to use automatic routing again."
                ),
                text_color=self.c["muted"],
            )
            return
        try:
            cached_infos = list(self._manager_infos.values()) or None
            recommendation = self.engine.recommend_manager(manager_infos=cached_infos)
        except Exception:
            recommendation = None
        if recommendation is None or not recommendation.manager_id:
            text = (
                "Auto routing: no ready download manager was found. Set a program path or install "
                "a manager, or select a manager to override."
            )
        else:
            text = (
                f"Auto routing now recommends {recommendation.manager_name}: {recommendation.reason}. "
                "Select a manager to override."
            )
        hint.configure(text=text, text_color=self.c["muted"])

    def _on_add_links(self) -> None:
        try:
            text = self.add_box.get("1.0", "end-1c")
        except Exception:
            text = ""
        self._add_text = text
        priority = self.default_priority_var.get()
        selected_manager = self._selected_add_manager()
        try:
            report = self.engine.add_links_with_report(
                text, manager_id=selected_manager, priority=priority
            )
        except QueueError as exc:
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            self._set_add_status(message, "error")
            return
        added = report.added
        skipped_note = ""
        if report.skipped_count:
            skipped_note = f" {report.skipped_count} duplicate(s) skipped."
        if not added:
            if report.skipped:
                message = f"No links were added: {report.skipped_count} duplicate(s) skipped. {report.skipped[0].message}"
            else:
                message = "No links were added to the queue."
            self._set_add_status(message, "error")
            return
        self._add_text = ""
        try:
            self.add_box.delete("1.0", "end")
        except Exception:
            pass
        if selected_manager == AUTO_MANAGER:
            names: list[str] = []
            for item in added:
                name = manager_display_name(item.manager_id)
                if name not in names:
                    names.append(name)
            message = f"Added {len(added)} download(s) with auto routing: {', '.join(names) or 'aria2c'}."
        else:
            message = f"Added {len(added)} download(s) to the queue."
        if skipped_note:
            message += skipped_note
        if report.flagged_count:
            message += f" {report.flagged_count} possible previous file match(es) noted."
        self._set_add_status(message, "ok")
        self._update_routing_hint()
        self._row_signature = None
        self.poll(force=True)

    def _on_add_resolved(
        self, manager_id: str | None = None, priority: str | None = None
    ) -> None:
        result = self._get_result()
        selected_manager = manager_id or self._selected_add_manager()
        try:
            item = self.engine.add_resolved(
                result,
                manager_id=selected_manager,
                priority=priority or self.default_priority_var.get(),
            )
        except QueueError as exc:
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            self._set_add_status(message, "error")
            return
        if str(selected_manager).strip().lower() == AUTO_MANAGER:
            message = f"Added “{item.filename}” with auto routing: {manager_display_name(item.manager_id)}."
        else:
            message = f"Added “{item.filename}” to the queue."
        if any(note.startswith("Duplicate check:") for note in item.notes):
            message += " Possible previous file match noted."
        self._set_add_status(message, "ok")
        self._update_routing_hint()
        self._row_signature = None
        self.poll(force=True)

    def set_destination(self, path: str) -> str | None:
        """Update the shared queue download folder; return an error message or None."""
        try:
            updated = self.engine.update_settings({"download_dir": str(path)})
        except QueueError as exc:
            message = exc.message + ((" " + exc.hint) if exc.hint else "")
            self._set_add_status(message, "error")
            return message
        if hasattr(self, "download_dir_var") and self.download_dir_var is not None:
            try:
                self.download_dir_var.set(updated.download_dir)
            except Exception:
                pass
        if hasattr(self, "settings_note") and self.settings_note.winfo_exists():
            try:
                self.settings_note.pack_forget()
            except Exception:
                pass
        self._set_add_status(f"New downloads will be saved to {updated.download_dir}.", "muted")
        return None

    def on_resolved(self, result: object | None) -> None:
        ready = bool(
            result is not None
            and getattr(result, "state", None) is ResolveState.READY
            and getattr(result, "kind", None) is ContentKind.FILE
            and getattr(result, "final_url", "")
        )
        self._has_resolved = ready
        if hasattr(self, "add_resolved_button") and self.add_resolved_button.winfo_exists():
            self.add_resolved_button.configure(state="normal" if ready else "disabled")

    # -------------------------------------------------------------- overview
    def _on_search_changed(self, _event: object = None) -> None:
        self._search_text = self.search_var.get().strip().lower()
        self._row_signature = None
        self.poll(force=True)

    def _on_filter_changed(self, choice: str) -> None:
        self._filter_value = choice if choice in FILTER_OPTIONS else "All"
        self._row_signature = None
        self.poll(force=True)

    def _run_action(self, result: object, *, success: str = "") -> None:
        if isinstance(result, str) and result:
            self._set_queue_hint(result, "error")
        elif success:
            self._set_queue_hint(success, "ok")
        else:
            self._set_queue_hint("", "muted")
        self._row_signature = None
        self.poll(force=True)

    def _set_queue_hint(self, text: str, tone: str = "muted") -> None:
        if not hasattr(self, "queue_hint") or not self.queue_hint.winfo_exists():
            return
        colors = {
            "muted": self.c["muted"],
            "ok": self.c["success_fg"],
            "error": self.c["error_fg"],
        }
        self.queue_hint.configure(text=text, text_color=colors.get(tone, self.c["muted"]))

    def _on_pause_all(self) -> None:
        self._run_action(self.engine.pause_all())

    def _on_resume_all(self) -> None:
        self._run_action(self.engine.resume_all())

    def _on_clear_completed(self) -> None:
        count = self.engine.clear_completed()
        self._run_action("", success=f"Removed {count} completed download(s) from the queue." if count else "")

    # ------------------------------------------------------------- settings
    def _on_browse_folder(self) -> None:
        current = self.download_dir_var.get().strip()
        options: dict[str, object] = {
            "parent": self.winfo_toplevel(),
            "title": "Choose the queue download folder",
            "mustexist": False,
        }
        if current:
            try:
                if Path(current).exists():
                    options["initialdir"] = current
            except OSError:
                pass
        try:
            chosen = filedialog.askdirectory(**options)  # type: ignore[arg-type]
        except Exception:
            chosen = ""
        if chosen:
            self.download_dir_var.set(chosen)
            self._on_settings_changed()

    def _settings_payload(self) -> dict[str, object]:
        def as_int(value: str, default: int) -> int:
            try:
                return int(value)
            except (TypeError, ValueError):
                return default

        return {
            "download_dir": self.download_dir_var.get().strip(),
            "mode": "sequential" if self.mode_var.get() == "Sequential" else "parallel",
            "max_simultaneous": as_int(self.max_simultaneous_var.get(), 2),
            "connections_per_download": as_int(self.connections_var.get(), 4),
            "max_per_host": as_int(self.max_per_host_var.get(), 1),
            "auto_retry": bool(self.auto_retry_var.get()),
            "retry_limit": as_int(self.retry_limit_var.get(), 2),
            "retry_interval_seconds": as_int(self.retry_interval_var.get(), 10),
            "organize_by_provider": bool(self.organize_var.get()),
            "delete_temp_on_cancel": bool(self.delete_temp_var.get()),
            "routing_preference": ROUTING_LABEL_TO_PREFERENCE.get(
                self.routing_pref_var.get(), "balanced"
            ),
        }

    def _on_settings_event(self, _event: object = None) -> None:
        self._on_settings_changed()

    def _on_settings_changed(self, _value: object = None) -> None:
        if self._loading_settings or self._closed:
            return
        try:
            self.engine.update_settings(self._settings_payload())
        except QueueError as exc:
            if hasattr(self, "settings_note") and self.settings_note.winfo_exists():
                self.settings_note.configure(text=exc.message)
                if not self.settings_note.winfo_manager():
                    self.settings_note.pack(fill="x", pady=(4, 0))
            return
        if hasattr(self, "settings_note") and self.settings_note.winfo_manager():
            self.settings_note.pack_forget()
        self._update_routing_hint()
        self._row_signature = None

    def _on_notification_prefs_changed(self) -> None:
        if self._loading_settings:
            return
        try:
            self.engine.update_settings(
                {f"notify_{kind}": bool(var.get()) for kind, var in self.notif_vars.items()}
            )
        except QueueError:
            pass

    def _on_clear_notifications(self) -> None:
        self.engine.clear_notifications()
        self._seen_notifications.clear()
        self._unread = 0
        self._notify_unread()
        self._notif_signature = None
        self._latest_notification_id = None
        self.poll(force=True)

    def _on_clear_history(self) -> None:
        self.engine.clear_history()
        self._history_signature = None
        self.poll(force=True)

    # ---------------------------------------------------------- notifications
    def _notify_unread(self) -> None:
        if self._on_unread_change is not None:
            try:
                self._on_unread_change(self._unread)
            except Exception:
                pass
