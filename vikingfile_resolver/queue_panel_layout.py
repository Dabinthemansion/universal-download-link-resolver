"""Queue panel build and layout mixin: cards, add card, settings, notifications and history.

``QueuePanelLayoutMixin`` builds the Queue tab widgets and redraws the
notification banner, notification list and history list from queue snapshots.
Widget factories come from ``queue_panel_widgets.py``, row helpers from
``queue_rows.py`` and pure view data from ``queue_display.py``. The host
``queue_panel.QueuePanel`` owns the engine, theme palette, width and the event
handlers wired to buttons, menus and checkboxes.
"""

from __future__ import annotations

import tkinter as tk

import customtkinter as ctk

from .download_managers import get_manager, manager_display_name
from .queue_display import (
    AUTO_MANAGER_LABEL,
    CONNECTION_OPTIONS,
    DISPLAY_FONT,
    FILTER_OPTIONS,
    HOST_OPTIONS,
    MANAGER_OPTION_LABELS,
    MANAGER_TO_LABEL,
    MONO_FONT,
    NOTIFICATION_PREFS,
    NOTIFICATION_TONES,
    RETRY_INTERVAL_OPTIONS,
    RETRY_LIMIT_OPTIONS,
    ROUTING_PREFERENCE_LABELS,
    SIMULTANEOUS_OPTIONS,
    UI_FONT,
)
from .queue_models import (
    AUTO_MANAGER,
    MANAGER_ORDER,
    PRIORITY_ORDER,
    ROUTING_PREFERENCES,
    QueueView,
    format_size,
    format_time,
)


class QueuePanelLayoutMixin:
    """Build the Queue tab cards and redraw the notification and history lists.

    Host interface: state fields (``engine``, ``c``, ``_theme``, ``_width``,
    ``_wrap_labels``, ``_search_text``, ``_filter_value``, ``_add_text``,
    ``_notif_signature`` and ``_history_signature``) come from
    ``queue_panel.QueuePanel``; ``_draw_status_strip()`` (bound to the status
    strip ``<Configure>`` event) comes from ``queue_panel_lifecycle.py``; widget
    factories come from ``queue_panel_widgets.py``; row helpers come from
    ``queue_rows.py``; and the event handlers connected to buttons, menus and
    checkboxes come from ``queue_panel_handlers.py``.
    """

    # --------------------------------------------------------------- layout
    def _build_ui(self) -> None:
        self._wrap_labels = []
        self._build_header_card()
        self._build_add_card()
        self._build_overview_card()
        self._build_queue_card()
        self._build_settings_card()
        self._build_notifications_card()
        self._build_history_card()
        ctk.CTkLabel(
            self,
            text=(
                "Queue links are resolved anonymously without browser cookies. Provider API tokens stay "
                "out of logs and are removed from every download-manager process. Completed, failed and "
                "cancelled results are kept in local queue history."
            ),
            font=ctk.CTkFont(family=MONO_FONT, size=9),
            text_color=self.c["text_dim"],
            anchor="center",
            justify="center",
            wraplength=max(300, self._width - 80),
        ).pack(fill="x", padx=28, pady=(12, 18))
        self._wrap_labels.append(self.winfo_children()[-1])  # type: ignore[arg-type]

    def _build_header_card(self) -> None:
        _card, inner = self._card(top_pad=4)
        header, subtitle = self._section_header(
            inner,
            "SYSTEM / QUEUE ENGINE",
            (
                "Resolve links anonymously, schedule real transfers and track actual manager state. "
                "A process launch is never reported as a completed download."
            ),
        )
        _ = subtitle
        self.theme_button = self._secondary_button(
            header,
            "Light theme" if self._theme == "dark" else "Dark theme",
            self._toggle_theme,
            width=104,
            height=27,
        )
        self.theme_button.pack(side="right")
        self.refresh_button = self._secondary_button(
            header, "Refresh managers", self._on_refresh_managers, width=128, height=27
        )
        self.refresh_button.pack(side="right", padx=(0, 8))
        self.managers_status = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        self.managers_status.pack(fill="x", pady=(0, 0))
        self._wrap_labels.append(self.managers_status)

    def _build_add_card(self) -> None:
        _card, inner = self._card()
        self._section_header(
            inner,
            "01 / ADD DOWNLOADS",
            (
                "Paste one or more links, one per line. Each item can use a different manager and priority. "
                "Supported hosts and direct file links are accepted."
            ),
        )
        form = ctk.CTkFrame(inner, fg_color="transparent")
        form.pack(fill="x")
        form.grid_columnconfigure(0, weight=1)
        form.grid_columnconfigure(1, weight=0)

        left = ctk.CTkFrame(form, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            left,
            text="LINKS (ONE PER LINE)",
            font=ctk.CTkFont(family=MONO_FONT, size=8, weight="bold"),
            text_color=self.c["text_dim"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))
        self.add_box = ctk.CTkTextbox(
            left,
            height=76,
            corner_radius=4,
            border_width=1,
            border_color=self.c["input_border"],
            fg_color=self.c["input"],
            text_color=self.c["ink"],
            font=ctk.CTkFont(family=MONO_FONT, size=10),
            wrap="word",
        )
        self.add_box.grid(row=1, column=0, sticky="ew")
        if self._add_text:
            self.add_box.insert("1.0", self._add_text)

        right = ctk.CTkFrame(form, fg_color="transparent")
        right.grid(row=0, column=1, sticky="nsew")
        ctk.CTkLabel(
            right,
            text="MANAGER",
            font=ctk.CTkFont(family=MONO_FONT, size=8, weight="bold"),
            text_color=self.c["text_dim"],
            anchor="w",
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))
        default_manager = self.engine.settings.default_manager
        if default_manager == AUTO_MANAGER:
            default_label = AUTO_MANAGER_LABEL
        elif default_manager in MANAGER_TO_LABEL:
            default_label = MANAGER_TO_LABEL[default_manager]
        else:
            default_label = AUTO_MANAGER_LABEL
        self.default_manager_var = tk.StringVar(value=default_label)
        self.default_manager_menu = self._option_menu(
            right,
            self.default_manager_var,
            list(MANAGER_OPTION_LABELS),
            self._on_default_manager_changed,
            width=184,
            height=30,
        )
        self.default_manager_menu.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        ctk.CTkLabel(
            right,
            text="PRIORITY",
            font=ctk.CTkFont(family=MONO_FONT, size=8, weight="bold"),
            text_color=self.c["text_dim"],
            anchor="w",
        ).grid(row=2, column=0, sticky="w", pady=(2, 4))
        self.default_priority_var = tk.StringVar(value="Normal")
        self.default_priority_menu = self._option_menu(
            right,
            self.default_priority_var,
            list(PRIORITY_ORDER),
            lambda _value: None,
            width=184,
            height=30,
        )
        self.default_priority_menu.grid(row=3, column=0, sticky="ew")

        actions = ctk.CTkFrame(inner, fg_color="transparent")
        actions.pack(fill="x", pady=(10, 0))
        self.add_button = self._primary_button(actions, "Add to queue", self._on_add_links, width=128, height=36)
        self.add_button.pack(side="left")
        self.add_resolved_button = self._secondary_button(
            actions, "Add current resolved link", self._on_add_resolved, width=184, height=36
        )
        self.add_resolved_button.pack(side="left", padx=(8, 0))
        self.add_resolved_button.configure(state="disabled")
        self.add_status = ctk.CTkLabel(
            actions,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=420,
        )
        self.add_status.pack(side="left", padx=(12, 0), fill="x", expand=True)
        self._wrap_labels.append(self.add_status)
        self.routing_hint = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        self.routing_hint.pack(fill="x", pady=(6, 0))
        self._wrap_labels.append(self.routing_hint)

    def _build_overview_card(self) -> None:
        _card, inner = self._card()
        header, _ = self._section_header(inner, "02 / QUEUE MONITOR")
        self.overview_badge = ctk.CTkLabel(
            header,
            text="IDLE",
            font=ctk.CTkFont(family=MONO_FONT, size=9, weight="bold"),
            text_color=self.c["muted"],
            fg_color="transparent",
            corner_radius=0,
            height=20,
            width=84,
        )
        self.overview_badge.pack(side="right")
        self.overall_title = ctk.CTkLabel(
            inner,
            text="No downloads in the queue",
            font=ctk.CTkFont(family=DISPLAY_FONT, size=22, weight="bold"),
            text_color=self.c["ink"],
            anchor="w",
        )
        self.overall_title.pack(fill="x", pady=(2, 2))
        self.overall_bar = ctk.CTkProgressBar(
            inner, height=5, corner_radius=0, fg_color=self.c["track"], progress_color=self.c["accent"]
        )
        self.overall_bar.pack(fill="x", pady=(5, 3))
        self.overall_bar.set(0.0)
        self.status_strip = tk.Canvas(
            inner, height=4, bg=self.c["bg"], highlightthickness=0, bd=0
        )
        self.status_strip.pack(fill="x", pady=(0, 6))
        self.status_strip.bind("<Configure>", lambda _e: self._draw_status_strip())
        self.overall_counts = ctk.CTkLabel(
            inner,
            text="0 active · 0 waiting · 0 paused · 0 completed · 0 failed",
            font=ctk.CTkFont(family=MONO_FONT, size=9),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        self.overall_counts.pack(fill="x")
        self.overall_stats = ctk.CTkLabel(
            inner,
            text="Overall progress 0% · Speed 0.00 MiB/s · ETA —",
            font=ctk.CTkFont(family=DISPLAY_FONT, size=14, weight="bold"),
            text_color=self.c["ink"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        self.overall_stats.pack(fill="x", pady=(1, 8))
        self._wrap_labels.extend([self.overall_counts, self.overall_stats])

        controls = ctk.CTkFrame(inner, fg_color="transparent")
        controls.pack(fill="x")
        self.pause_all_button = self._secondary_button(controls, "Pause all", self._on_pause_all, width=92, height=32)
        self.pause_all_button.pack(side="left")
        self.resume_all_button = self._secondary_button(controls, "Resume all", self._on_resume_all, width=98, height=32)
        self.resume_all_button.pack(side="left", padx=(6, 0))
        self.clear_completed_button = self._secondary_button(
            controls, "Clear completed", self._on_clear_completed, width=124, height=32
        )
        self.clear_completed_button.pack(side="left", padx=(6, 0))

        search_row = ctk.CTkFrame(inner, fg_color="transparent")
        search_row.pack(fill="x", pady=(8, 0))
        ctk.CTkLabel(
            search_row,
            text="SEARCH",
            font=ctk.CTkFont(family=MONO_FONT, size=8, weight="bold"),
            text_color=self.c["text_dim"],
            anchor="w",
        ).pack(side="left", padx=(0, 7))
        self.search_var = tk.StringVar(value=self._search_text)
        self.search_entry = self._entry(
            search_row, self.search_var, placeholder="Name, filename, provider or host", height=32
        )
        self.search_entry.pack(side="left", fill="x", expand=True)
        self.search_entry.bind("<KeyRelease>", self._on_search_changed)
        ctk.CTkLabel(
            search_row,
            text="FILTER",
            font=ctk.CTkFont(family=MONO_FONT, size=8, weight="bold"),
            text_color=self.c["text_dim"],
            anchor="w",
        ).pack(side="left", padx=(10, 7))
        self.filter_var = tk.StringVar(value=self._filter_value)
        self.filter_menu = self._option_menu(
            search_row, self.filter_var, FILTER_OPTIONS, self._on_filter_changed, width=122, height=32
        )
        self.filter_menu.pack(side="left")
        self.filter_count = ctk.CTkLabel(
            search_row,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=self.c["muted"],
            anchor="e",
        )
        self.filter_count.pack(side="left", padx=(8, 0))

        self.notification_banner = ctk.CTkFrame(inner, fg_color="transparent", corner_radius=0)
        self.notification_banner.pack(fill="x", pady=(10, 0))
        self.notification_rule = ctk.CTkFrame(
            self.notification_banner, width=3, height=1, fg_color=self.c["info"], corner_radius=0
        )
        self.notification_rule.pack(side="left", fill="y")
        self.notification_rule.pack_propagate(False)
        banner_inner = ctk.CTkFrame(self.notification_banner, fg_color="transparent")
        banner_inner.pack(side="left", fill="x", expand=True, padx=(11, 0), pady=(3, 4))
        self.banner_title = ctk.CTkLabel(
            banner_inner,
            text="No notifications yet",
            font=ctk.CTkFont(family=DISPLAY_FONT, size=12, weight="bold"),
            text_color=self.c["info"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 150),
        )
        self.banner_title.pack(fill="x")
        self.banner_message = ctk.CTkLabel(
            banner_inner,
            text="Download events that you enable will appear here.",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["text"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 150),
        )
        self.banner_message.pack(fill="x", pady=(1, 0))
        self._wrap_labels.extend([self.banner_title, self.banner_message])

    def _build_queue_card(self) -> None:
        _card, inner = self._card()
        header, subtitle = self._section_header(
            inner,
            "03 / TRANSFER LEDGER",
            (
                "Rows show provider, manager, size, progress, speed, ETA and status. Drag the left handle "
                "to reorder. High priority runs before Normal and Low."
            ),
        )
        _ = subtitle
        self.queue_hint = ctk.CTkLabel(
            header,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["muted"],
            anchor="e",
            justify="right",
            wraplength=380,
        )
        self.queue_hint.pack(side="right")
        self._wrap_labels.append(self.queue_hint)
        self.rows_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.rows_frame.pack(fill="x", pady=(2, 0))
        self.empty_label = ctk.CTkLabel(
            inner,
            text="No downloads in the queue yet. Paste one or more links above and select Add to queue.",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        self.empty_label.pack(fill="x", pady=(4, 2))
        self._wrap_labels.append(self.empty_label)

    def _build_settings_card(self) -> None:
        _card, inner = self._card()
        self._section_header(
            inner,
            "04 / SCHEDULING & DESTINATION",
            (
                "Limits apply when a download starts. Sequential mode runs one download at a time. Limits "
                "per host reduce rapid repeated requests to one hosting provider."
            ),
        )
        settings = self.engine.settings
        grid = ctk.CTkFrame(inner, fg_color="transparent")
        grid.pack(fill="x")
        grid.grid_columnconfigure(1, weight=1)
        grid.grid_columnconfigure(3, weight=1)
        label_font = ctk.CTkFont(family=UI_FONT, size=11)

        def label(text: str, row: int, column: int) -> None:
            ctk.CTkLabel(grid, text=text, font=label_font, text_color=self.c["muted"], anchor="w").grid(
                row=row, column=column, sticky="w", pady=4, padx=(0, 8)
            )

        label("Download folder", 0, 0)
        dir_row = ctk.CTkFrame(grid, fg_color="transparent")
        dir_row.grid(row=0, column=1, columnspan=3, sticky="ew", pady=4)
        dir_row.grid_columnconfigure(0, weight=1)
        self.download_dir_var = tk.StringVar(value=settings.download_dir)
        self.download_dir_entry = self._entry(dir_row, self.download_dir_var, height=32)
        self.download_dir_entry.grid(row=0, column=0, sticky="ew")
        self.download_dir_entry.bind("<FocusOut>", self._on_settings_event)
        self.download_dir_entry.bind("<Return>", self._on_settings_event)
        self.browse_dir_button = self._secondary_button(
            dir_row, "Browse folder", self._on_browse_folder, width=106, height=32
        )
        self.browse_dir_button.grid(row=0, column=1, padx=(8, 0))

        self.mode_var = tk.StringVar(value="Sequential" if settings.mode == "sequential" else "Parallel")
        label("Download mode", 1, 0)
        self.mode_menu = self._option_menu(
            grid, self.mode_var, ["Parallel", "Sequential"], self._on_settings_changed, width=126, height=32
        )
        self.mode_menu.grid(row=1, column=1, sticky="w", pady=4, padx=(0, 18))
        self.max_simultaneous_var = tk.StringVar(value=str(settings.max_simultaneous))
        label("Maximum simultaneous downloads", 1, 2)
        self.max_simultaneous_menu = self._option_menu(
            grid, self.max_simultaneous_var, SIMULTANEOUS_OPTIONS, self._on_settings_changed, width=84, height=32
        )
        self.max_simultaneous_menu.grid(row=1, column=3, sticky="w", pady=4)

        self.connections_var = tk.StringVar(value=str(settings.connections_per_download))
        label("Connections per download", 2, 0)
        self.connections_menu = self._option_menu(
            grid, self.connections_var, CONNECTION_OPTIONS, self._on_settings_changed, width=126, height=32
        )
        self.connections_menu.grid(row=2, column=1, sticky="w", pady=4, padx=(0, 18))
        self.max_per_host_var = tk.StringVar(value=str(settings.max_per_host))
        label("Max active downloads per host", 2, 2)
        self.max_per_host_menu = self._option_menu(
            grid, self.max_per_host_var, HOST_OPTIONS, self._on_settings_changed, width=84, height=32
        )
        self.max_per_host_menu.grid(row=2, column=3, sticky="w", pady=4)

        self.retry_limit_var = tk.StringVar(value=str(settings.retry_limit))
        label("Automatic retry limit", 3, 0)
        self.retry_limit_menu = self._option_menu(
            grid, self.retry_limit_var, RETRY_LIMIT_OPTIONS, self._on_settings_changed, width=126, height=32
        )
        self.retry_limit_menu.grid(row=3, column=1, sticky="w", pady=4, padx=(0, 18))
        interval_value = str(int(settings.retry_interval_seconds))
        self.retry_interval_var = tk.StringVar(
            value=interval_value if interval_value in RETRY_INTERVAL_OPTIONS else "10"
        )
        label("Retry interval (seconds)", 3, 2)
        self.retry_interval_menu = self._option_menu(
            grid, self.retry_interval_var, RETRY_INTERVAL_OPTIONS, self._on_settings_changed, width=84, height=32
        )
        self.retry_interval_menu.grid(row=3, column=3, sticky="w", pady=4)

        label("Auto routing preference", 4, 0)
        self.routing_pref_var = tk.StringVar(
            value=ROUTING_PREFERENCE_LABELS.get(settings.routing_preference, "Balanced")
        )
        self.routing_pref_menu = self._option_menu(
            grid,
            self.routing_pref_var,
            [ROUTING_PREFERENCE_LABELS[key] for key in ROUTING_PREFERENCES],
            self._on_settings_changed,
            width=196,
            height=32,
        )
        self.routing_pref_menu.grid(row=4, column=1, sticky="w", pady=4, padx=(0, 18))
        self.routing_help_label = ctk.CTkLabel(
            grid,
            text="Used only when Manager is Auto (recommended).",
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=280,
        )
        self.routing_help_label.grid(row=4, column=2, columnspan=2, sticky="w", pady=4)
        self._wrap_labels.append(self.routing_help_label)

        checks = ctk.CTkFrame(inner, fg_color="transparent")
        checks.pack(fill="x", pady=(8, 0))
        self.auto_retry_var = tk.BooleanVar(value=settings.auto_retry)
        self.auto_retry_check = self._checkbox(
            checks, "Retry temporary failures automatically", self.auto_retry_var, self._on_settings_changed
        )
        self.auto_retry_check.pack(side="left", padx=(0, 18))
        self.organize_var = tk.BooleanVar(value=settings.organize_by_provider)
        self.organize_check = self._checkbox(
            checks, "Organize folders by hosting provider", self.organize_var, self._on_settings_changed
        )
        self.organize_check.pack(side="left", padx=(0, 18))
        self.delete_temp_var = tk.BooleanVar(value=settings.delete_temp_on_cancel)
        self.delete_temp_check = self._checkbox(
            checks, "Delete temporary files on cancel", self.delete_temp_var, self._on_settings_changed
        )
        self.delete_temp_check.pack(side="left")

        connection_managers = ", ".join(
            manager_display_name(manager_id)
            for manager_id in MANAGER_ORDER
            if get_manager(manager_id).capabilities.connections
        ) or "no manager integration"
        settings_help = ctk.CTkLabel(
            inner,
            text=(
                "Existing files are never overwritten: duplicate names get a number such as “file (1).bin”. "
                "Partial files are kept on pause, failure and app close. "
                f"Connections apply to {connection_managers}; other managers use their own connection settings, "
                "and FDM and JDownloader LinkGrabber do not accept a connection limit."
            ),
            font=ctk.CTkFont(family=UI_FONT, size=10),
            text_color=self.c["muted"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        settings_help.pack(fill="x", pady=(8, 0))
        self._wrap_labels.append(settings_help)
        self.settings_note = ctk.CTkLabel(
            inner,
            text="",
            font=ctk.CTkFont(family=UI_FONT, size=11),
            text_color=self.c["error_fg"],
            anchor="w",
            justify="left",
            wraplength=max(300, self._width - 130),
        )
        self.settings_note.pack(fill="x", pady=(4, 0))
        self.settings_note.pack_forget()

    def _build_notifications_card(self) -> None:
        _card, inner = self._card()
        header, _ = self._section_header(
            inner,
            "05 / EVENT FEED",
            "Choose which events create an in-app notification. The latest event appears in the Queue monitor above.",
        )
        self.clear_notifications_button = self._secondary_button(
            header, "Clear notifications", self._on_clear_notifications, width=132, height=26
        )
        self.clear_notifications_button.pack(side="right")
        self.notif_list_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.notif_list_frame.pack(fill="x", pady=(0, 6))
        prefs = ctk.CTkFrame(inner, fg_color="transparent")
        prefs.pack(fill="x")
        self.notif_vars: dict[str, tk.BooleanVar] = {}
        for index, (kind, label_text) in enumerate(NOTIFICATION_PREFS):
            var = tk.BooleanVar(value=bool(getattr(self.engine.settings, f"notify_{kind}")))
            self.notif_vars[kind] = var
            checkbox = self._checkbox(
                prefs, label_text, var, lambda: self._on_notification_prefs_changed(), font_size=11
            )
            checkbox.grid(row=index // 3, column=index % 3, sticky="w", padx=(0, 16), pady=3)

    def _build_history_card(self) -> None:
        _card, inner = self._card(bottom_pad=8)
        header, _ = self._section_header(
            inner,
            "06 / SAVED HISTORY",
            (
                "Completed, failed and cancelled downloads are saved locally. Clearing history never deletes "
                "downloaded files."
            ),
        )
        self.clear_history_button = self._secondary_button(
            header, "Clear history", self._on_clear_history, width=104, height=26
        )
        self.clear_history_button.pack(side="right")
        self.history_frame = ctk.CTkFrame(inner, fg_color="transparent")
        self.history_frame.pack(fill="x")

    # ------------------------------------------------- notifications/history
    def _update_notification_banner(self, view: QueueView) -> None:
        if not hasattr(self, "notification_banner") or not self.notification_banner.winfo_exists():
            return
        c = self.c
        if view.notifications:
            latest = view.notifications[0]
            tone = NOTIFICATION_TONES.get(latest.kind, ("info_bg", "info_border", "info_fg"))
            self.notification_banner.configure(fg_color="transparent")
            self.notification_rule.configure(fg_color=c[tone[2]])
            self.banner_title.configure(
                text=f"{latest.title} · {format_time(latest.created_at)}", text_color=c[tone[2]]
            )
            self.banner_message.configure(text=latest.message, text_color=c["text"])
        else:
            self.notification_banner.configure(fg_color="transparent")
            self.notification_rule.configure(fg_color=c["info"])
            self.banner_title.configure(text="No notifications yet", text_color=c["info"])
            self.banner_message.configure(
                text="Download events that you enable will appear here.", text_color=c["text"]
            )

    def _rebuild_notification_list(self, view: QueueView) -> None:
        if not hasattr(self, "notif_list_frame") or not self.notif_list_frame.winfo_exists():
            return
        for child in list(self.notif_list_frame.winfo_children()):
            child.destroy()
        notifications = view.notifications[:8]
        if not notifications:
            ctk.CTkLabel(
                self.notif_list_frame,
                text="No recent notifications.",
                font=ctk.CTkFont(family=UI_FONT, size=11),
                text_color=self.c["muted"],
                anchor="w",
            ).pack(fill="x", pady=1)
            return
        for notification in notifications:
            tone = NOTIFICATION_TONES.get(notification.kind, ("info_bg", "info_border", "info_fg"))
            ctk.CTkLabel(
                self.notif_list_frame,
                text=f"{format_time(notification.created_at)} · {notification.title} — {notification.message}",
                font=ctk.CTkFont(family=UI_FONT, size=11),
                text_color=self.c[tone[2]],
                anchor="w",
                justify="left",
                wraplength=max(300, self._width - 140),
            ).pack(fill="x", pady=1)
        self._notif_signature = tuple(n.id for n in notifications)

    def _rebuild_history(self, view: QueueView) -> None:
        if not hasattr(self, "history_frame") or not self.history_frame.winfo_exists():
            return
        for child in list(self.history_frame.winfo_children()):
            child.destroy()
        entries = view.history[:12]
        if not entries:
            ctk.CTkLabel(
                self.history_frame,
                text="No queue history yet.",
                font=ctk.CTkFont(family=UI_FONT, size=11),
                text_color=self.c["muted"],
                anchor="w",
            ).pack(fill="x", pady=1)
            self._history_signature = ()
            return
        for entry in entries:
            tone = {
                "Completed": "success_fg",
                "Failed": "error_fg",
                "Cancelled": "cancelled_fg",
            }.get(entry.status, "muted")
            manager_name = manager_display_name(entry.manager_id)
            text = (
                f"{format_time(entry.finished_at)} · {entry.status} · {entry.filename or entry.name} · "
                f"{manager_name} · {format_size(entry.size_bytes)}"
            )
            ctk.CTkLabel(
                self.history_frame,
                text=text,
                font=ctk.CTkFont(family=UI_FONT, size=11),
                text_color=self.c[tone],
                anchor="w",
                justify="left",
                wraplength=max(300, self._width - 140),
            ).pack(fill="x", pady=1)
        self._history_signature = tuple((entry.id, entry.status) for entry in entries)
