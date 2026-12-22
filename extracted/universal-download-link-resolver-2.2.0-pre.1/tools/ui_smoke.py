"""Developer check for UI wiring: resolver, consent, handoff, benchmark, CSV, history.

Opens the window briefly and closes it. Not bundled into the app.
    python tools/ui_smoke.py
"""

from __future__ import annotations

import csv
import io
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import vikingfile_resolver.benchmark_panel as panel_module  # noqa: E402
import vikingfile_resolver.ui as ui_module  # noqa: E402
from ui_preview import DemoHandler  # noqa: E402
from vikingfile_resolver.benchmark import CSV_COLUMNS, BenchmarkSession  # noqa: E402
from vikingfile_resolver.browser_sessions import available_browsers  # noqa: E402
from vikingfile_resolver.download_managers import HandoffResult  # noqa: E402
from vikingfile_resolver.models import ContentKind, ResolveResult, ResolveState  # noqa: E402
from vikingfile_resolver.queue_engine import DownloadQueue  # noqa: E402
from vikingfile_resolver.queue_store import QueueStore  # noqa: E402
from vikingfile_resolver.ui import App  # noqa: E402
from tests.test_queue import FakeFactory, FakeManagerInfo, ready_result  # noqa: E402


def pump_until_done(app: App, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while app._resolving and time.time() < deadline:
        app.update()
        time.sleep(0.03)
    for _ in range(8):
        app.update()
        time.sleep(0.03)


def main() -> int:
    smoke_root = Path(tempfile.mkdtemp(prefix="vfr_ui_smoke_"))
    os.environ["VIKINGFILE_RESOLVER_LOG_DIR"] = str(smoke_root / "logs")
    os.environ["VIKINGFILE_RESOLVER_BENCHMARK_DIR"] = str(smoke_root / "benchmark")
    os.environ["VIKINGFILE_RESOLVER_QUEUE_DIR"] = str(smoke_root / "queue")
    server = ThreadingHTTPServer(("127.0.0.1", 0), DemoHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    app = App()
    app.update()
    try:
        old_clipboard = app.clipboard_get()
    except Exception:
        old_clipboard = None

    original_ask = ui_module.messagebox.askyesno
    original_open_fdm = ui_module.open_in_fdm
    original_open_browser = ui_module.open_in_browser
    original_load_session = ui_module.load_session
    original_send = panel_module.send_with_manager
    original_ask_panel = panel_module.messagebox.askyesno
    original_save_dialog = panel_module.filedialog.asksaveasfilename
    try:
        # 0. The Browser list includes Auto and every detected supported browser.
        detected = available_browsers()
        assert "Auto (recommended)" in app._browser_map
        for browser in detected:
            assert browser in app._browser_map, browser
        print(
            "PASS browser menu lists detected browsers: "
            + (", ".join(detected) if detected else "none detected")
        )

        # 1. Empty input is rejected with guidance.
        app.url_var.set("   ")
        app._start_resolve()
        app.update()
        assert "Paste a link first" in app.banner_title.cget("text")
        print("PASS empty input message")

        # 2. Consent is requested, and "No" means nothing is read or started.
        ui_module.messagebox.askyesno = lambda *args, **kwargs: False
        app.session_var.set(True)
        app._on_session_toggle()
        app.url_var.set("https://vikingfile.com/f/AbCdEfGhIj")
        app._start_resolve()
        app.update()
        assert not app._resolving
        assert app._result is None
        assert "not allowed" in app.banner_title.cget("text").lower()
        print("PASS consent declined: no resolver started, no error state")

        # Consent is cleared when the browser or the sign-in option changes.
        app._consent_scope = "Mozilla Firefox"
        app.browser_var.set("Auto (recommended)")
        app._on_browser_change()
        assert app._consent_scope is None
        app._consent_scope = "Auto"
        app.session_var.set(False)
        app._on_session_toggle()
        assert app._consent_scope is None
        print("PASS consent is cleared when the browser choice or option changes")

        # 2b. Zen Browser consent names Zen Browser, defaults to No, and a No reads nothing.
        if "Zen Browser" in app._browser_map:
            captured: list[tuple[tuple[object, ...], dict[str, object]]] = []

            def decline_and_capture(*args: object, **kwargs: object) -> bool:
                captured.append((args, kwargs))
                return False

            ui_module.messagebox.askyesno = decline_and_capture
            app.session_var.set(True)
            app._on_session_toggle()
            app.browser_var.set("Zen Browser")
            app._on_browser_change()
            app._consent_scope = None
            app.url_var.set("https://vikingfile.com/f/AbCdEfGhIj")
            app._start_resolve()
            app.update()
            assert not app._resolving
            assert app._result is None
            assert app._consent_scope is None
            assert captured, "consent dialog was not shown"
            args, kwargs = captured[-1]
            assert "from Zen Browser on this PC" in str(args[1]), args
            assert kwargs.get("default") == ui_module.messagebox.NO
            app.browser_var.set("Auto (recommended)")
            app._on_browser_change()
            app._consent_scope = "Zen Browser"
            app.browser_var.set("Zen Browser")
            app._on_browser_change()
            assert app._consent_scope == "Zen Browser"
            app.browser_var.set("Auto (recommended)")
            app._on_browser_change()
            assert app._consent_scope is None
            app.session_var.set(False)
            app._on_session_toggle()
            print("PASS Zen Browser consent names Zen, defaults to No, decline reads nothing, and switching clears consent")

        # 3. Resolve a local demo redirect chain to an actual file.
        base = f"http://127.0.0.1:{server.server_address[1]}"
        app.url_var.set(base + "/demo")
        app._start_resolve()
        pump_until_done(app)
        result = app._result
        assert result is not None, "resolution did not reach the window"
        assert result.state is ResolveState.READY
        assert result.filename == "VikingQuest Setup.exe"
        assert app.filename_value.cget("text") == "VikingQuest Setup.exe"
        assert "842,137,600" in app.size_value.cget("text")
        assert app.host_value.cget("text") == "Other site · 127.0.0.1"
        assert app.download_value.cget("text") == "Ready - direct file"
        assert "206" in app.status_value.cget("text")
        assert app.copy_button.cget("state") == "normal"
        assert app.browser_button.cget("state") == "normal"
        assert app.fdm_button.cget("state") == "normal"
        print("PASS resolve shows file name, size, host, download status, final URL and enables all three buttons")

        # 4. Copy URL puts the final URL on the clipboard.
        app._copy_url()
        app.update()
        clip = app.clipboard_get()
        assert clip == result.final_url, (clip, result.final_url)
        assert app.copy_button.cget("text") == "Copied!"
        print("PASS Copy URL places the final URL on the clipboard")

        # 5. Open in browser passes the final URL and shows next steps.
        seen_browser: list[str] = []

        def fake_open_browser(url: str) -> None:
            seen_browser.append(url)

        ui_module.open_in_browser = fake_open_browser
        app._open_in_browser()
        app.update()
        assert seen_browser == [result.final_url]
        assert app.banner_title.cget("text") == "Sent to your browser"
        assert "Copy URL" in app.banner_hint.cget("text")
        assert app.browser_button.cget("state") == "normal"
        assert not app._focus_entry_on_return
        print("PASS Open in browser passes the final URL and shows next steps")

        def failing_open_browser(url: str) -> None:
            raise ui_module.BrowserOpenError(
                "Windows could not open the link in your default browser.",
                hint="Use Copy URL and paste the link into your browser.",
            )

        ui_module.open_in_browser = failing_open_browser
        app._open_in_browser()
        app.update()
        assert app.banner_title.cget("text") == "Could not open your browser"
        assert app._result is result
        assert app.copy_button.cget("state") == "normal"
        assert app.browser_button.cget("state") == "normal"
        print("PASS browser error keeps the result and its buttons")

        # 6. FDM handoff passes the final URL and reports success.
        seen_urls: list[str] = []

        def fake_open_fdm(url: str) -> Path:
            seen_urls.append(url)
            return Path("fdm.exe")

        ui_module.open_in_fdm = fake_open_fdm
        app._open_fdm()
        app.update()
        assert seen_urls == [result.final_url]
        assert "Free Download Manager" in app.banner_title.cget("text")
        print("PASS Open in FDM handoff (real FDM checked separately)")

        # 7. A missing FDM shows a clear error and keeps the result.
        def missing_fdm(url: str) -> Path:
            raise ui_module.FdmError(
                "Free Download Manager (fdm.exe) was not found on this computer.",
                hint="Install FDM, then try again. You can still use Copy URL.",
            )

        ui_module.open_in_fdm = missing_fdm
        app._open_fdm()
        app.update()
        assert "Could not open Free Download Manager" in app.banner_title.cget("text")
        assert app._result is result
        assert app.copy_button.cget("state") == "normal"
        print("PASS missing FDM error keeps the result and Copy URL available")

        # 8. A VikingFile-style verification page enables Open in browser, not FDM.
        app.url_var.set(base + "/demo-page")
        app._start_resolve()
        pump_until_done(app)
        page_result = app._result
        assert page_result is not None
        assert page_result.state is ResolveState.NEEDS_ACTION
        assert page_result.vikingfile_page
        assert app.copy_button.cget("state") == "normal"
        assert app.browser_button.cget("state") == "normal"
        assert app.fdm_button.cget("state") == "disabled"
        seen_browser.clear()
        ui_module.open_in_browser = fake_open_browser
        app._open_in_browser()
        app.update()
        assert seen_browser == [page_result.final_url]
        assert app.download_value.cget("text") == "Action needed - web page"
        assert app.banner_title.cget("text") == "Sent to your browser"
        assert "verification page was sent to your default browser" in app.banner_message.cget("text")
        assert "paste it into the link box" in app.banner_hint.cget("text").lower()
        assert app.browser_button.cget("state") == "normal"
        assert app.fdm_button.cget("state") == "disabled"
        assert app._focus_entry_on_return
        app._on_app_focus_in()
        app.update()
        assert app.focus_get() is app.url_entry._entry
        assert app.url_entry._entry.selection_present()
        assert not app._focus_entry_on_return
        print("PASS verification page enables Open in browser and prepares the link box for paste")

        # 8b. A provider action result shows its host and status and keeps FDM disabled.
        provider_result = ResolveResult(
            input_url="https://mega.nz/file/AbCdEfGh#key",
            final_url="https://mega.nz/file/AbCdEfGh#key",
            status=0,
            reason="Link checked",
            kind=ContentKind.OTHER,
            state=ResolveState.NEEDS_ACTION,
            filename="mega-demo.bin",
            size_bytes=123456,
            size_display="120.56 KB (123,456 bytes)",
            message="This MEGA file is valid, but it downloads only through MEGA's web client.",
            hint="Select Open in browser to download the file there.",
            provider_name="MEGA",
            host="mega.nz",
        )
        app._finish_resolve(provider_result, None, ())
        app.update()
        assert app._result is provider_result
        assert app.host_value.cget("text") == "MEGA · mega.nz"
        assert app.download_value.cget("text") == "Action needed"
        assert app.kind_badge.cget("text") == "ACTION NEEDED"
        assert app.copy_button.cget("state") == "normal"
        assert app.browser_button.cget("state") == "normal"
        assert app.fdm_button.cget("state") == "disabled"
        print("PASS provider action result shows host, download status and disables FDM")

        # 8c. Non-VikingFile links skip consent and never read browser cookies.
        asked: list[int] = []
        loaded: list[int] = []

        def unexpected_consent(*args: object, **kwargs: object) -> bool:
            asked.append(1)
            return True

        def forbidden_load_session(*args: object, **kwargs: object):
            loaded.append(1)
            raise AssertionError("browser cookies must not be read for a non-VikingFile link")

        ui_module.messagebox.askyesno = unexpected_consent
        ui_module.load_session = forbidden_load_session
        app.session_var.set(True)
        app._on_session_toggle()
        app._consent_scope = None
        app.browser_var.set("Auto (recommended)")
        app._on_browser_change()
        app.url_var.set(base + "/demo")
        app._start_resolve()
        pump_until_done(app)
        assert not asked, "consent dialog should not be shown for a non-VikingFile link"
        assert not loaded, "browser cookies should not be read for a non-VikingFile link"
        assert app._result is not None and app._result.state is ResolveState.READY
        ui_module.load_session = original_load_session
        app.session_var.set(False)
        app._on_session_toggle()
        print("PASS non-VikingFile link skips consent and does not read browser cookies")

        # 9. Declining consent clears the old result instead of showing stale buttons.
        ui_module.messagebox.askyesno = lambda *args, **kwargs: False
        app.session_var.set(True)
        app._on_session_toggle()
        app._consent_scope = None
        app.url_var.set("https://vikingfile.com/f/AbCdEfGhIj")
        app._start_resolve()
        app.update()
        assert app._result is None
        assert app.copy_button.cget("state") == "disabled"
        assert app.browser_button.cget("state") == "disabled"
        assert app.fdm_button.cget("state") == "disabled"
        assert "not allowed" in app.banner_title.cget("text").lower()
        print("PASS declining consent clears the old result and starts no resolve")

        # ---------------------------------------------------------- benchmark tab
        app._show_tab("benchmark")
        app.update()
        panel = app.benchmark_panel
        assert app._active_tab == "benchmark"
        assert panel.winfo_manager(), "benchmark panel is not visible"
        assert len(panel.manager_status_labels) == 5
        assert panel.manager_checkboxes["fdm"].cget("state") == "disabled"
        assert "Handoff only" in panel.manager_status_labels["fdm"].cget("text")
        assert "not live-tested" in panel.manager_capability_labels["idm"].cget("text")
        print("PASS Benchmark tab opens with all five manager rows and FDM marked handoff-only")

        # Manual executable path overrides failed detection and is saved.
        fake_idm = smoke_root / "IDMan.exe"
        fake_idm.write_bytes(b"MZ")
        panel.path_vars["idm"].set(str(fake_idm))
        panel._apply_paths_from_entries(force_refresh=True)
        app.update()
        assert panel._can_benchmark.get("idm") is True
        assert panel.manager_checkboxes["idm"].cget("state") == "normal"
        assert panel.manager_vars["idm"].get() is True
        assert "manual path" in panel.manager_status_labels["idm"].cget("text")
        assert "Untested in this release" in panel.manager_status_labels["idm"].cget("text")
        assert panel._store.load_settings()["manager_paths"].get("idm") == str(fake_idm)
        panel.path_vars["idm"].set("")
        panel._apply_paths_from_entries(force_refresh=True)
        app.update()
        assert "manual path" not in panel.manager_status_labels["idm"].cget("text")
        assert "idm" not in panel._store.load_settings()["manager_paths"]
        print("PASS manual manager path overrides detection, enables the row, and is saved")

        # Handoff uses the resolved URL and allowed headers only.
        app._show_tab("resolver")
        app.url_var.set(base + "/demo")
        app._start_resolve()
        pump_until_done(app)
        resolved_ready = app._result
        assert resolved_ready is not None and resolved_ready.state is ResolveState.READY
        app._show_tab("benchmark")
        app.update()
        assert "Ready:" in panel.handoff_link_label.cget("text")
        assert panel.handoff_button.cget("state") == "normal"
        handoff_calls: list[dict[str, object]] = []

        def fake_send(manager_id: str, task, manual_path=None) -> HandoffResult:
            handoff_calls.append(
                {
                    "manager_id": manager_id,
                    "url": task.url,
                    "dir": str(task.download_dir),
                    "filename": task.filename,
                    "connections": task.connections,
                    "headers": task.headers,
                    "manual_path": manual_path,
                }
            )
            return HandoffResult(
                manager_id=manager_id,
                manager_name="aria2c",
                mode="test stub",
                destination=None,
                message="Test handoff accepted.",
                notes=("Stub note.",),
            )

        panel_module.send_with_manager = fake_send
        panel.handoff_var.set("aria2c")
        panel.download_dir_var.set(str(smoke_root / "handoff"))
        panel.connections_var.set("8")
        panel.header_var.set("Referer: https://example.com/page")
        panel._on_handoff_changed()
        panel._on_setting_changed()
        handoff_limit_text = panel.handoff_connections_label.cget("text")
        assert "8" in handoff_limit_text and "passed to aria2c" in handoff_limit_text
        panel.handoff_var.set("Free Download Manager")
        panel._on_handoff_changed()
        assert "not passed" in panel.handoff_connections_label.cget("text")
        panel.handoff_var.set("aria2c")
        panel._on_handoff_changed()
        panel._send_handoff()
        deadline = time.time() + 6
        while panel._handoff_busy and time.time() < deadline:
            app.update()
            time.sleep(0.03)
        for _ in range(5):
            app.update()
            time.sleep(0.02)
        assert len(handoff_calls) == 1, handoff_calls
        call = handoff_calls[0]
        assert call["manager_id"] == "aria2"
        assert call["url"] == resolved_ready.final_url
        assert call["filename"] == resolved_ready.filename
        assert call["connections"] == 8
        assert call["headers"] == (("Referer", "https://example.com/page"),)
        assert call["dir"] == str(smoke_root / "handoff")
        assert "Test handoff accepted" in panel.handoff_status.cget("text")
        panel.header_var.set("Cookie: session=secret")
        panel._send_handoff()
        app.update()
        assert len(handoff_calls) == 1, "a Cookie header must never reach a manager"
        assert "Cookies" in panel.handoff_status.cget("text")
        panel.header_var.set("")
        app._clear_result()
        app.update()
        assert panel.handoff_button.cget("state") == "disabled"
        print("PASS resolved URL handoff passes folder, connections and allowed headers; Cookie header is rejected")

        # Start without a selected manager is rejected locally.
        for variable in panel.manager_vars.values():
            variable.set(False)
        panel._start_benchmark()
        app.update()
        assert not panel._running
        assert "Select at least one supported download manager" in panel.run_status.cget("text")
        print("PASS benchmark start requires at least one selected manager")

        # Real aria2c run through the panel: full + resume, dashboard, graph, CSV.
        if panel._can_benchmark.get("aria2"):
            for manager_id, variable in panel.manager_vars.items():
                variable.set(manager_id == "aria2" and panel._can_benchmark.get(manager_id, False))
            panel.size_var.set("4 MiB")
            panel.throttle_var.set("2 MiB/s")
            panel.connections_var.set("2")
            panel.repeats_var.set("2")
            panel.delete_var.set(True)
            panel._save_settings_from_ui()
            panel._start_benchmark()
            deadline = time.time() + 50
            while panel._running and time.time() < deadline:
                app.update()
                time.sleep(0.03)
            for _ in range(15):
                app.update()
                time.sleep(0.02)
            assert not panel._running, "benchmark did not finish in time"
            session = panel._session
            assert session is not None and not session.cancelled
            assert session.repeats == 2 and session.connections == 2
            assert session.test_size_bytes == 4 * 1024 * 1024
            assert session.history_saved
            aria = next(item for item in session.managers if item.manager_id == "aria2")
            assert len(aria.trials) == 2
            assert all(trial.status == "completed" and trial.verified for trial in aria.trials)
            assert len(aria.resume_trials) == 2
            assert all(trial.status == "measured" and trial.verified for trial in aria.resume_trials)
            assert all(
                trial.observed_connections <= 2
                for trial in [*aria.trials, *aria.resume_trials]
            )
            assert panel.table_rows["aria2"]["result"].cget("text") == "Completed (2/2)"
            assert "not identified" in panel.fastest_title.cget("text").lower()
            details = panel.details_box.get("1.0", "end-1c")
            assert "COMPLETED (SHA-256 verified)" in details
            assert "Resume run 1: MEASURED" in details
            assert "Resume run 2: MEASURED" in details
            assert session.session_id[-6:] in panel.history_var.get()
            assert session.files_deleted and not session.files_kept
            assert panel._graph_series, "live graph has no recorded series"
            assert any(len(item["points"]) > 1 for item in panel._graph_series if isinstance(item.get("points"), list))
            saved_settings = panel._store.load_settings()
            assert saved_settings["size_bytes"] == 4 * 1024 * 1024
            assert saved_settings["throttle_bps"] == 2 * 1024 * 1024
            assert saved_settings["connections"] == 2 and saved_settings["repeats"] == 2

            csv_path = smoke_root / "export.csv"
            panel_module.filedialog.asksaveasfilename = lambda **kwargs: str(csv_path)
            panel._export_csv()
            app.update()
            panel_module.filedialog.asksaveasfilename = original_save_dialog
            assert csv_path.is_file(), "CSV export did not write a file"
            rows = list(csv.reader(io.StringIO(csv_path.read_text(encoding="utf-8"))))
            assert rows[0] == CSV_COLUMNS
            assert len(rows) == 1 + 1 + 2 + 2
            assert all(len(row) == len(CSV_COLUMNS) for row in rows)
            assert "CSV exported" in panel.action_status.cget("text")
            print(
                "PASS live aria2c benchmark: 2 full + 2 resume runs verified, dashboard, "
                "live graph samples, settings, history and CSV export"
            )
        else:
            print("SKIP live aria2c benchmark (aria2c was not detected on this computer)")

        # History selection and deleting kept files through the panel.
        store = panel._store
        kept_dir = store.downloads_root / "ui-kept-demo"
        kept_dir.mkdir(parents=True, exist_ok=True)
        (kept_dir / "demo.bin").write_bytes(b"kept benchmark file")
        fake_session = BenchmarkSession(
            session_id="uikeep-123456",
            started_at="2026-12-21T12:00:00+00:00",
            finished_at="2026-12-21T12:00:10+00:00",
            test_size_bytes=1024,
            throttle_bytes_per_sec=0,
            connections=1,
            repeats=2,
            delete_files=False,
            files_dir=str(kept_dir),
            files_kept=True,
            history_saved=True,
            fastest_ids=("removed-manager",),
            fastest_note="At least two managers with two completed runs each are needed to identify the fastest manager.",
        )
        store.add_session(fake_session)
        panel._build_history_labels(selected_id=fake_session.session_id)
        label = next(
            text for text, session_id in panel._history_labels.items()
            if session_id == fake_session.session_id
        )
        panel.history_var.set(label)
        panel._on_history_selected()
        app.update()
        assert panel._session is not None and panel._session.session_id == fake_session.session_id
        assert panel.delete_files_button.cget("state") == "normal"
        panel_module.messagebox.askyesno = lambda *args, **kwargs: True
        panel._delete_kept_files()
        app.update()
        panel_module.messagebox.askyesno = original_ask_panel
        assert not kept_dir.exists(), "kept benchmark files were not deleted"
        assert panel.delete_files_button.cget("state") == "disabled"
        assert "deleted" in panel.action_status.cget("text").lower()
        reloaded = store.load_history()
        assert any(item.session_id == fake_session.session_id and not item.files_kept for item in reloaded)
        print("PASS saved history selection and kept-file deletion from the Benchmark tab")

        # ------------------------------------------------ Smart Download Queue
        qpanel = app.queue_panel
        try:
            qpanel.engine.shutdown(timeout=5)
        except Exception:
            pass
        qstore = QueueStore(smoke_root / "queue-ui")
        qdownloads = smoke_root / "queue-downloads"
        qstore.save_settings(
            {
                "download_dir": str(qdownloads),
                "max_simultaneous": 1,
                "max_per_host": 1,
                "connections_per_download": 2,
                "retry_limit": 2,
                "retry_interval_seconds": 0.05,
                "mode": "parallel",
                "theme": "light",
            }
        )
        qfactory = FakeFactory()
        resolve_counter = {"n": 0}

        class SmokeQueueResolver:
            def resolve(self, url: str) -> ResolveResult:
                resolve_counter["n"] += 1
                number = resolve_counter["n"]
                final = f"https://cdn.test/queue-{number}.bin"
                qfactory.sizes[final] = 4000
                return ready_result(
                    input_url=url,
                    final_url=final,
                    filename=f"queue-{number}.bin",
                    size=4000,
                    provider="TestHost",
                    host="host.test",
                )

        qengine = DownloadQueue(
            qstore,
            resolver_factory=lambda: SmokeQueueResolver(),
            driver_factory=qfactory,
            manager_info_factory=lambda mid: FakeManagerInfo(mid),
            env={"PATH": os.environ.get("PATH", "")},
            use_registry=False,
            poll_interval=0.02,
            stable_seconds=0.04,
            full_grace_seconds=0.5,
            preallocated_stable_seconds=0.15,
            stall_timeout=5.0,
            autostart=False,
        )
        qpanel.engine = qengine
        app._show_tab("queue")
        app.update()
        qpanel.poll(force=True)
        assert qpanel.default_manager_var.get() == "aria2c"
        assert len(qpanel.default_manager_menu.cget("values")) == 5
        assert "Internet Download Manager (untested)" in qpanel.default_manager_menu.cget("values")
        assert "Program paths come from the Benchmark tab." in qpanel.managers_status.cget("text")
        assert "No downloads in the queue yet" in qpanel.empty_label.cget("text")
        assert qpanel._visible and app._active_tab == "queue"
        assert qpanel.theme_button.cget("text") == "Dark theme"
        print("PASS Queue tab opens with add controls, five managers, theme toggle and empty state")

        # Add multiple links. The first stays active; the second waits because of the limit.
        qfactory.block_urls.update({"https://cdn.test/queue-1.bin", "https://cdn.test/queue-2.bin"})
        qpanel.default_manager_var.set("aria2c")
        qpanel.default_priority_var.set("High")
        qpanel.add_box.insert("1.0", "https://host.test/share/one\nhttps://host.test/share/two\n")
        qpanel._on_add_links()
        app.update()
        assert "Added 2" in qpanel.add_status.cget("text")
        qengine.start()
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            app.update()
            time.sleep(0.02)
            view = qengine.snapshot()
            if view.active_count == 1 and view.waiting_count == 1 and view.resolving_count == 0:
                break
        qpanel.poll(force=True)
        app.update()
        view = qengine.snapshot()
        assert view.active_count == 1 and view.waiting_count == 1, view
        first_id, second_id = [item.id for item in view.items]
        assert first_id in qpanel._row_widgets and second_id in qpanel._row_widgets
        first_row = qpanel._row_widgets[first_id]
        second_row = qpanel._row_widgets[second_id]
        assert first_row["status"].cget("text") == "DOWNLOADING"
        assert second_row["status"].cget("text") == "WAITING"
        assert first_row["manager_var"].get() == "aria2c"
        assert first_row["priority_var"].get() == "High"
        assert "queue-1.bin" in first_row["file"].cget("text")
        assert "3.91 KiB" in first_row["file"].cget("text")
        assert "Local" not in first_row["file"].cget("text")
        assert "TestHost" in first_row["file"].cget("text")
        assert "Speed" in first_row["speed"].cget("text") and "ETA" in first_row["speed"].cget("text")
        assert qpanel.filter_count.cget("text") == "2 of 2"
        print("PASS multiple queue links resolve in order; rows show name, filename, provider, manager, size, progress, speed, ETA and status")

        # Search and status filter update the visible rows.
        qpanel.search_var.set("queue-2")
        qpanel._on_search_changed()
        app.update()
        assert qpanel.filter_count.cget("text") == "1 of 2"
        assert list(qpanel._row_widgets) == [second_id]
        qpanel.search_var.set("")
        qpanel._on_search_changed()
        qpanel.filter_var.set("Failed")
        qpanel._on_filter_changed("Failed")
        app.update()
        assert qpanel.filter_count.cget("text") == "0 of 2"
        assert "No downloads match" in qpanel.empty_label.cget("text")
        qpanel.filter_var.set("All")
        qpanel._on_filter_changed("All")
        app.update()
        assert qpanel.filter_count.cget("text") == "2 of 2"
        print("PASS queue search and status filter")

        # Pause all, drag to reorder, and resume all through the queue controls.
        qpanel._on_pause_all()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            app.update()
            time.sleep(0.02)
            view = qengine.snapshot()
            if view.paused_count == 2 and view.active_count == 0:
                break
        qpanel.poll(force=True)
        app.update()
        view = qengine.snapshot()
        assert view.paused_count == 2, view
        assert all(widgets["status"].cget("text") == "PAUSED" for widgets in qpanel._row_widgets.values())
        assert any(n.kind == "interrupted" for n in view.notifications)
        assert any(item.status == "Paused" for item in qengine.snapshot().items)
        assert "Paused" in qpanel.overall_title.cget("text")

        class _DragEvent:
            def __init__(self, y_root: int):
                self.y_root = y_root

        first_frame = qpanel._row_widgets[first_id]["frame"]
        qpanel._on_drag_start(_DragEvent(first_frame.winfo_rooty() + 4), second_id)
        qpanel._drag_target = (first_id, False)
        qpanel._on_drag_release(_DragEvent(first_frame.winfo_rooty() + 4))
        app.update()
        qpanel.poll(force=True)
        assert [item.id for item in qengine.snapshot().items] == [second_id, first_id]
        first_id, second_id = second_id, first_id

        qfactory.block_urls.clear()
        qpanel._on_resume_all()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            app.update()
            time.sleep(0.02)
            view = qengine.snapshot()
            if view.completed_count == 2 and view.active_count == 0 and view.paused_count == 0:
                break
        qpanel.poll(force=True)
        app.update()
        view = qengine.snapshot()
        assert view.completed_count == 2, view
        assert view.overall_progress == 100.0
        assert qpanel.overall_bar.get() > 0.99
        assert "Queue finished" in qpanel.overall_title.cget("text")
        assert qpanel.overview_badge.cget("text") == "COMPLETE"
        assert all(widgets["status"].cget("text") == "COMPLETED" for widgets in qpanel._row_widgets.values())
        assert len(view.history) == 2 and all(entry.status == "Completed" for entry in view.history)
        kinds = [n.kind for n in view.notifications]
        assert "resumed" in kinds and "completed" in kinds and "queue_completed" in kinds
        assert len(qpanel.history_frame.winfo_children()) >= 1
        print("PASS pause all, drag reorder, resume all, completion dashboard, notifications and history")

        # Theme switch rebuilds the Queue tab without losing rows, then switches back.
        row_count = len(qpanel._row_widgets)
        qpanel._toggle_theme()
        app.update()
        qpanel.poll(force=True)
        app.update()
        assert qpanel._theme == "dark" and qpanel.is_dark
        assert app._shell_dark is True
        assert len(qpanel._row_widgets) == row_count
        assert qpanel.theme_button.cget("text") == "Light theme"
        qpanel._toggle_theme()
        app.update()
        qpanel.poll(force=True)
        assert qpanel._theme == "light" and app._shell_dark is False
        assert len(qpanel._row_widgets) == row_count
        print("PASS Queue tab light and dark themes preserve queue rows")

        # Restart a completed download: a new unique filename is used and the old file stays.
        old_path = qengine.get_item(first_id).output_path
        assert qengine.restart_item(first_id) is None
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            app.update()
            time.sleep(0.02)
            item = qengine.get_item(first_id)
            if item and item.status == "Completed" and item.output_path != old_path:
                break
        qpanel.poll(force=True)
        app.update()
        restarted = qengine.get_item(first_id)
        assert restarted.status == "Completed" and restarted.output_path != old_path
        assert Path(old_path).is_file() and Path(restarted.output_path).is_file()
        assert "avoid overwriting" in " ".join(restarted.notes)
        print("PASS restart completed download keeps old file and uses a new unique filename")

        # Notification preference off suppresses completed notifications; clear controls empty lists.
        qpanel.notif_vars["completed"].set(False)
        qpanel.notif_vars["queue_completed"].set(False)
        qpanel._on_notification_prefs_changed()
        completed_before = sum(1 for n in qengine.snapshot().notifications if n.kind == "completed")
        qpanel.add_box.insert("1.0", "https://host.test/share/three\n")
        qpanel._on_add_links()
        app.update()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            app.update()
            time.sleep(0.02)
            view = qengine.snapshot()
            if view.completed_count == 3:
                break
        view = qengine.snapshot()
        assert view.completed_count == 3
        completed_after = sum(1 for n in view.notifications if n.kind == "completed")
        assert completed_after == completed_before, (completed_before, completed_after)
        qpanel.poll(force=True)
        app.update()
        qpanel._on_clear_notifications()
        app.update()
        assert qengine.snapshot().notifications == []
        qpanel._on_clear_history()
        app.update()
        assert qengine.snapshot().history == []
        assert len(qpanel.history_frame.winfo_children()) == 1
        qpanel._on_clear_completed()
        app.update()
        qpanel.poll(force=True)
        app.update()
        assert qengine.snapshot().items == []
        assert "No downloads in the queue yet" in qpanel.empty_label.cget("text")
        print("PASS queue notification preferences, clear notifications/history and clear completed")

        # Window close must cancel and wait for the benchmark worker cleanup.
        worker_done = threading.Event()
        panel._cancel_event = threading.Event()

        def slow_cleanup_worker() -> None:
            panel._cancel_event.wait(2.0)
            time.sleep(0.15)
            worker_done.set()

        worker = threading.Thread(target=slow_cleanup_worker, daemon=True)
        panel._worker_thread = worker
        worker.start()
        started = time.monotonic()
        panel.shutdown()
        waited = time.monotonic() - started
        assert worker_done.is_set(), "shutdown did not wait for benchmark worker cleanup"
        assert waited >= 0.1, waited
        print("PASS window close cancels and waits for benchmark worker cleanup")
    finally:
        ui_module.messagebox.askyesno = original_ask
        ui_module.open_in_fdm = original_open_fdm
        ui_module.open_in_browser = original_open_browser
        ui_module.load_session = original_load_session
        panel_module.send_with_manager = original_send
        panel_module.messagebox.askyesno = original_ask_panel
        panel_module.filedialog.asksaveasfilename = original_save_dialog
        try:
            if old_clipboard is not None:
                app.clipboard_clear()
                app.clipboard_append(old_clipboard)
                app.update()
        except Exception:
            pass
        app._on_close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        shutil.rmtree(smoke_root, ignore_errors=True)
    print("UI_SMOKE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
