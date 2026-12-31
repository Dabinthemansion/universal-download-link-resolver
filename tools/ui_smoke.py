"""Developer check for UI wiring: resolver, consent, handoff, benchmark, CSV, history.

Opens the window briefly and closes it. Not bundled into the app.
    python tools/ui_smoke.py
"""

from __future__ import annotations

import csv
import io
import json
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
import vikingfile_resolver.download_tools.collections_section as tools_collections_module  # noqa: E402
import vikingfile_resolver.download_tools.health_section as tools_health_module  # noqa: E402
import vikingfile_resolver.info_panels as info_panels_module  # noqa: E402
import vikingfile_resolver.ui as ui_module  # noqa: E402
from ui_preview import DemoHandler  # noqa: E402
from vikingfile_resolver.benchmark import CSV_COLUMNS, BenchmarkSession  # noqa: E402
from vikingfile_resolver.clipboard_monitor import ClipboardLink  # noqa: E402
from vikingfile_resolver.browser_sessions import available_browsers  # noqa: E402
from vikingfile_resolver.download_managers import HandoffResult  # noqa: E402
from vikingfile_resolver.duplicates import url_fingerprint  # noqa: E402
from vikingfile_resolver.models import ContentKind, ResolveResult, ResolveState  # noqa: E402
from vikingfile_resolver.queue_engine import DownloadQueue  # noqa: E402
from vikingfile_resolver.queue_models import MANAGER_ORDER, HistoryEntry  # noqa: E402
from vikingfile_resolver.queue_store import QueueStore  # noqa: E402
from vikingfile_resolver.theme import build_retint_map, load_prefs  # noqa: E402
from vikingfile_resolver.ui import App  # noqa: E402
from tests.test_queue import FakeFactory, FakeManagerInfo, ready_result  # noqa: E402


def wait_for_pages(app: App, timeout: float = 40.0) -> None:
    """Wait for the idle warm-up to build, map and fill every page."""
    deadline = time.time() + timeout
    while time.time() < deadline and not app.pages_ready():
        app.update()
        time.sleep(0.03)
    assert app.pages_ready(), "The idle warm-up did not prepare every page in time"


def pump_until_done(app: App, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while app._resolving and time.time() < deadline:
        app.update()
        time.sleep(0.03)
    for _ in range(8):
        app.update()
        time.sleep(0.03)


def page_wrap_snapshot(app: App, skip: tuple[str, ...] = ()) -> dict[str, list[int]]:
    """Return each page's tracked wraplength values for wrap checks."""
    snapshot: dict[str, list[int]] = {}
    for key, page in app._pages.items():
        if key in skip:
            continue
        values: list[int] = []
        for entry in getattr(page, "_wrap_labels", []):
            label = entry[0] if isinstance(entry, tuple) else entry
            try:
                if label.winfo_exists():
                    values.append(int(label.cget("wraplength")))
            except Exception:
                pass
        for label in getattr(page, "_wrapping_labels", []):
            try:
                if label.winfo_exists():
                    values.append(int(label.cget("wraplength")))
            except Exception:
                pass
        snapshot[key] = values
    return snapshot


def real_window_check() -> None:
    """Check page stacking, Tab, resize and warm-up pausing on a fresh window."""
    window_root = Path(tempfile.mkdtemp(prefix="vfr_ui_smoke_window_"))
    env_names = (
        "VIKINGFILE_RESOLVER_LOG_DIR",
        "VIKINGFILE_RESOLVER_BENCHMARK_DIR",
        "VIKINGFILE_RESOLVER_QUEUE_DIR",
        "VIKINGFILE_RESOLVER_UI_DIR",
        "VIKINGFILE_RESOLVER_EXTENSIONS_DIR",
    )
    previous_env = {name: os.environ.get(name) for name in env_names}
    for name, sub in zip(env_names, ("logs", "benchmark", "queue", "ui", "extensions")):
        os.environ[name] = str(window_root / sub)
    app: App | None = None
    try:
        app = App()
        # Keep the first warm step after the first paint even on a slow frame,
        # so the input test below always starts with only Overview built.
        app._warm_ready_at = time.monotonic() + 2.0
        app._schedule_warm_pages(0)
        app.update()
        assert app.winfo_ismapped(), "the real window is not mapped"
        assert set(app._pages) == {"overview"}, sorted(app._pages)

        # A real key press holds the start-up warm-up until the idle spell ends.
        wait = app._warm_ready_at - 0.15 - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        assert set(app._pages) == {"overview"}, "warm-up ran before its delay"
        previous_activity = app._last_user_activity
        app.event_generate("<KeyPress>", keysym="a")
        app.update()
        assert app._last_user_activity > previous_activity, "key input did not reach the window"
        activity = app._last_user_activity
        observed_at = time.monotonic()
        quiet_until = min(observed_at + 0.4, activity + app.WARM_IDLE_S - 0.1)
        assert observed_at < quiet_until, "key input update ran past the warm-up pause"
        quiet_checks = 0
        while time.monotonic() < quiet_until:
            app.update()
            quiet_checks += 1
            assert set(app._pages) == {"overview"}, "warm-up ignored fresh input"
            time.sleep(0.02)
        assert quiet_checks > 0, "warm-up pause window was not observed"
        assert quiet_until >= app._warm_ready_at, "pause window did not reach the warm-up delay"
        deadline = time.time() + 8.0
        while time.time() < deadline and len(app._pages) == 1:
            app.update()
            time.sleep(0.02)
        assert len(app._pages) > 1, "warm-up did not resume after input"
        assert time.monotonic() - activity >= app.WARM_IDLE_S - 0.05
        wait_for_pages(app)

        def root_path(key: str) -> str:
            return app._page_root_path(app._pages[key])

        def root_mapped(key: str) -> bool:
            return int(app.tk.call("winfo", "ismapped", root_path(key))) == 1

        def active_on_top() -> bool:
            children = [
                str(child)
                for child in app.tk.call("winfo", "children", str(app.tab_host))
            ]
            return bool(children) and children[-1] == root_path(app._active_tab)

        assert active_on_top(), "the active page is not on top at startup"
        assert all(root_mapped(key) for key in app.PAGE_KEYS), "warm-up did not map every page"

        # A real click on the navigation canvas switches pages and lifts the new page.
        app.lift()
        app.focus_force()
        app.update()
        for key in ("history", "settings"):
            app._nav_canvases[key].event_generate("<Button-1>", x=10, y=10)
            app.update()
            assert app._active_tab == key, app._active_tab
            assert active_on_top(), f"{key} is not on top after switching"
            assert all(root_mapped(item) for item in app.PAGE_KEYS), "hidden pages left the window"

        # A real Tab event skips the mapped hidden pages.
        settings = app._pages["settings"]
        first_tile = next(iter(settings._look_tiles.values()))
        first_tile.focus_set()
        focus_deadline = time.monotonic() + 3.0
        while time.monotonic() < focus_deadline and app.focus_get() is not first_tile:
            app.update()
            time.sleep(0.02)
        assert app.focus_get() is first_tile, "focus did not move to the Settings tile"
        hidden_roots = app._hidden_page_roots()
        start = str(first_tile)
        current = start
        pred_path: str | None = None
        hidden_target: str | None = None
        for _ in range(400):
            nxt = str(app.tk.call("tk_focusNext", current))
            if not nxt or nxt == start:
                break
            if app._path_in_roots(nxt, hidden_roots) and not app._path_in_roots(
                current, hidden_roots
            ):
                pred_path, hidden_target = current, nxt
                break
            current = nxt
        assert pred_path is not None and hidden_target is not None, "no hidden Tab target found"
        predecessor = app.nametowidget(pred_path)
        predecessor.focus_set()
        focus_deadline = time.monotonic() + 3.0
        while time.monotonic() < focus_deadline and app.focus_get() is not predecessor:
            app.update()
            time.sleep(0.02)
        assert app.focus_get() is predecessor, "focus did not move to the Tab start"
        predecessor.event_generate("<Tab>")
        app.update()
        skipped_to = app.focus_get()
        assert skipped_to is not None and skipped_to is not predecessor, "Tab did not move focus"
        assert str(skipped_to) != hidden_target, "Tab landed on a hidden page"
        assert not app._path_in_roots(str(skipped_to), hidden_roots), "Tab entered a hidden page"

        # A real window resize unmaps every hidden page and keeps the active one.
        active_key = app._active_tab
        old_size = (app.winfo_width(), app.winfo_height())
        new_width = old_size[0] - 80 if old_size[0] > 1040 else old_size[0] + 60
        new_height = old_size[1] - 40 if old_size[1] > 720 else old_size[1] + 40
        app.geometry(f"{new_width}x{new_height}")
        resize_deadline = time.time() + 5.0
        while time.time() < resize_deadline and not (
            len(app._mapped_pages) == 1 and app._last_window_size != old_size
        ):
            app.update()
            time.sleep(0.02)
        assert app._mapped_pages == {active_key}, sorted(app._mapped_pages)
        assert app._last_window_size != old_size, "the window size did not change"
        assert root_mapped(active_key), "the active page was unmapped by resize"
        for key in app.PAGE_KEYS:
            if key != active_key:
                assert not root_mapped(key), f"hidden page {key} stayed mapped after resize"
        assert app.winfo_ismapped(), "resize unmapped the window"
        print(
            "PASS Real window keeps the active page on top, skips hidden pages on Tab, "
            "unmaps hidden pages on resize and pauses warm-up on input"
        )
    finally:
        if app is not None:
            app._on_close()
        for name, value in previous_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        shutil.rmtree(window_root, ignore_errors=True)


def main() -> int:
    smoke_root = Path(tempfile.mkdtemp(prefix="vfr_ui_smoke_"))
    os.environ["VIKINGFILE_RESOLVER_LOG_DIR"] = str(smoke_root / "logs")
    os.environ["VIKINGFILE_RESOLVER_BENCHMARK_DIR"] = str(smoke_root / "benchmark")
    os.environ["VIKINGFILE_RESOLVER_QUEUE_DIR"] = str(smoke_root / "queue")
    os.environ["VIKINGFILE_RESOLVER_UI_DIR"] = str(smoke_root / "ui")
    os.environ["VIKINGFILE_RESOLVER_EXTENSIONS_DIR"] = str(smoke_root / "extensions")
    server = ThreadingHTTPServer(("127.0.0.1", 0), DemoHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    app = App()
    app.update()
    # The clipboard notice is built at startup, so its Resolve link button can
    # be clicked before the idle warm-up builds the Link Resolver page.
    clipboard_link = ClipboardLink(
        url="https://vikingfile.com/f/AbCdEfGhIj",
        host="vikingfile.com",
        provider_id="vikingfile",
        provider_name="VikingFile",
        display="vikingfile.com/f/AbCdEfGhIj",
    )
    app._clipboard_pending = clipboard_link
    started: list[bool] = []
    original_start = app._start_resolve
    app._start_resolve = lambda: started.append(True)  # type: ignore[method-assign]
    try:
        app._resolve_clipboard_link()
    finally:
        app._start_resolve = original_start  # type: ignore[method-assign]
    assert started == [True]
    assert app._active_tab == "resolver"
    assert app.url_var.get() == clipboard_link.url
    assert app._clipboard_pending is None
    print("PASS clipboard Resolve link builds Link Resolver before use")
    wait_for_pages(app)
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
    original_tools_save = tools_collections_module.filedialog.asksaveasfilename
    original_tools_open = tools_collections_module.filedialog.askopenfilename
    original_tools_ask = tools_health_module.messagebox.askyesno
    original_ext_ask = info_panels_module.messagebox.askokcancel
    original_update_check = ui_module.check_for_update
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
        app.lift()
        app.focus_force()
        app.update()
        app._on_app_focus_in()
        focus_deadline = time.monotonic() + 3.0
        while time.monotonic() < focus_deadline:
            app.update()
            if app.focus_get() is app.url_entry._entry:
                break
            time.sleep(0.02)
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
        assert len(panel.manager_status_labels) == 16
        assert panel.manager_checkboxes["fdm"].cget("state") == "disabled"
        assert "Handoff only" in panel.manager_status_labels["fdm"].cget("text")
        assert "Copy only" in panel.manager_status_labels["downthemall"].cget("text")
        assert "Copy URL only" in panel.manager_capability_labels["downthemall"].cget("text")
        assert panel._can_handoff.get("downthemall") is False
        assert panel.manager_checkboxes["downthemall"].cget("state") == "disabled"
        assert "not live-tested" not in panel.manager_capability_labels["idm"].cget("text")
        assert "downthemall" not in panel._label_to_manager.values()
        print("PASS Benchmark tab opens with all 16 manager rows and FDM marked handoff-only")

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
        assert "Untested in this release" not in panel.manager_status_labels["idm"].cget("text")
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
            assert any(
                isinstance(item.get("progress_points"), list) and len(item["progress_points"]) > 1
                for item in panel._graph_series
            ), "live progress samples were not recorded"
            assert panel.progress_canvas.find_all(), "progress-over-time graph was not drawn"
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
        assert qpanel.default_manager_var.get() == "Auto (recommended)"
        assert len(qpanel.default_manager_menu.cget("values")) == len(MANAGER_ORDER) + 1
        assert "Auto (recommended)" in qpanel.default_manager_menu.cget("values")
        assert "Internet Download Manager" in qpanel.default_manager_menu.cget("values")
        assert "Internet Download Manager (untested)" not in qpanel.default_manager_menu.cget("values")
        assert qpanel.routing_pref_var.get() == "Balanced"
        assert "Auto routing" in qpanel.routing_hint.cget("text")
        assert "Program paths come from the Benchmark tab." in qpanel.managers_status.cget("text")
        assert "No downloads in the queue yet" in qpanel.empty_label.cget("text")
        assert qpanel._visible and app._active_tab == "queue"
        assert qpanel.theme_button.cget("text") == "Dark theme"
        print("PASS Queue tab opens with add controls, handoff manager choices including auto routing, theme toggle and empty state")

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
        # An app-level theme switch retints the active Queue tab in place and keeps its rows.
        row_ids = list(qpanel._row_widgets)
        row_frame = qpanel._row_widgets[row_ids[0]]["frame"]
        app.toggle_theme()
        app.update()
        from vikingfile_resolver.theme import palette_for
        new_palette = palette_for(app._theme, app._accent)
        assert qpanel.c == new_palette and not qpanel._theme_dirty
        assert list(qpanel._row_widgets) == row_ids
        assert qpanel._row_widgets[row_ids[0]]["frame"] is row_frame, (
            "pure app theme switch rebuilt Queue rows instead of retinting them"
        )
        assert (
            qpanel._row_widgets[row_ids[0]]["file"].cget("text_color").upper()
            == new_palette["text_muted"].upper()
        )
        assert qpanel.status_strip.cget("bg").upper() == new_palette["bg"].upper()
        app.toggle_theme()
        app.update()
        assert qpanel.c == palette_for(app._theme, app._accent) and not qpanel._theme_dirty
        assert list(qpanel._row_widgets) == row_ids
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

        # Analytics combines live state, benchmark history and real queue history.
        app._show_tab("analytics")
        app.update()
        apanel = app.analytics_panel
        apanel.on_show()
        app.update()
        history_before_clear = qengine.snapshot().history
        assert history_before_clear and all(
            entry.duration_seconds is not None
            for entry in history_before_clear
            if entry.status == "Completed"
        )
        assert "No active queue downloads" in apanel._queue_live[0].cget("text")
        assert "benchmark session" in apanel._bench_summary.cget("text")
        assert len(apanel._bench_frame.winfo_children()) > 0
        assert len(apanel._provider_frame.winfo_children()) > 0
        assert len(apanel._real_manager_frame.winfo_children()) > 0
        assert len(apanel._session_frame.winfo_children()) > 0
        app.set_theme("dark")
        app.update()
        apanel = app.analytics_panel
        assert "benchmark session" in apanel._bench_summary.cget("text")
        assert len(apanel._provider_frame.winfo_children()) > 0
        app.set_theme("light")
        app.update()
        app._show_tab("queue")
        app.update()
        qpanel.poll(force=True)
        app.update()
        print("PASS Analytics tab shows benchmark history, real provider/manager history and live queue state")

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

        # Auto routing applies from the Queue add card and saves its reason.
        qpanel.default_manager_var.set("Auto (recommended)")
        qpanel._on_default_manager_changed("Auto (recommended)")
        qpanel.routing_pref_var.set("Prefer resume support")
        qpanel._on_settings_changed()
        app.update()
        assert qpanel.engine.settings.default_manager == "auto"
        assert qpanel.engine.settings.routing_preference == "resume"
        qpanel.add_box.insert("1.0", "https://host.test/share/auto\n")
        qpanel._on_add_links()
        app.update()
        auto_items = qengine.snapshot().items
        assert len(auto_items) == 1
        auto_item = auto_items[0]
        assert "auto routing:" in qpanel.add_status.cget("text")
        assert auto_item.manager_id in {"aria2", "motrix"}
        assert any(note.startswith("Auto routing selected") for note in auto_item.notes)
        qengine.remove_item(auto_item.id)
        qpanel.poll(force=True)
        app.update()
        print("PASS Queue auto routing recommends a ready manager and saves its reason")

        # Batch Link Inspector: local validation, grouping, duplicates and add selected.
        app._show_tab("batch", focus_entry=False)
        app.update()
        bpanel = app.batch_inspector_panel
        assert app._active_tab == "batch"
        bpanel.online_var.set(False)
        bpanel._on_online_toggle()
        bpanel.links_box.insert(
            "1.0",
            "https://host.test/share/batch-one\n"
            "https://host.test/share/batch-one#again\n"
            "https://pixeldrain.com/u/demo\n"
            "ftp://bad.test/file\n",
        )
        bpanel._on_inspect()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            app.update()
            bpanel.poll()
            if bpanel._report is not None and not bpanel._running:
                break
            time.sleep(0.02)
        assert bpanel._report is not None
        batch_report = bpanel._report
        assert batch_report.total == 4, batch_report.total
        assert batch_report.addable_count == 2, batch_report.addable_count
        assert batch_report.duplicate_count == 1, batch_report.duplicate_count
        assert batch_report.unsupported_count == 1, batch_report.unsupported_count
        assert [group.provider_name for group in batch_report.groups] == [
            "Pixeldrain",
            "Other sites",
            "Unsupported links",
        ]
        assert bpanel.progress_bar.get() == 1.0
        assert "Inspection complete" in bpanel.progress_label.cget("text")
        assert "Selected 2 of 2" in bpanel.selection_label.cget("text")
        assert bpanel.add_button.cget("state") == "normal"
        assert bpanel._selected == {1, 3}
        bpanel._on_add_selected()
        app.update()
        batch_urls = {"https://host.test/share/batch-one", "https://pixeldrain.com/u/demo"}
        batch_items = [item for item in qengine.snapshot().items if item.original_url in batch_urls]
        assert len(batch_items) == 2, len(batch_items)
        assert "Added 2 link(s)" in bpanel.queue_status_label.cget("text")
        assert bpanel._added == {1, 3}
        for item in batch_items:
            qengine.remove_item(item.id)
        qpanel.poll(force=True)
        app.update()
        app.set_theme("dark")
        app.update()
        bpanel = app.batch_inspector_panel
        assert bpanel._report is not None and bpanel._report.total == 4
        assert "batch-one" in bpanel.links_box.get("1.0", "end-1c")
        assert len(bpanel.groups_frame.winfo_children()) == 3
        bpanel.links_box.delete("1.0", "end")
        bpanel._on_text_changed()
        bpanel._on_inspect()
        app.update()
        assert bpanel._report is None and not bpanel._running
        assert bpanel.add_button.cget("state") == "disabled"
        assert "Paste at least one link" in bpanel.progress_label.cget("text")
        assert "No links inspected yet" in bpanel.summary_label.cget("text")
        app.set_theme("light")
        app.update()
        print("PASS Batch Link Inspector validates, groups, finds duplicates and adds selected links")

        # Folder listing: shows files, adds all to the queue and loads batch links.
        from vikingfile_resolver.models import FolderEntry, FolderListing

        app._show_tab("resolver", focus_entry=False)
        app.update()
        folder_listing = FolderListing(
            name="Shared Folder",
            entries=(
                FolderEntry(name="one.bin", url="https://pixeldrain.com/u/folderone", size_bytes=2048),
                FolderEntry(name="two.bin", url="https://pixeldrain.com/u/foldertwo", size_bytes=1024, path="Sub"),
            ),
            notes=("Folder contents came from a test listing.",),
        )
        folder_result = ResolveResult(
            input_url="https://pixeldrain.com/l/AbCdEf12",
            final_url="https://pixeldrain.com/l/AbCdEf12",
            status=200,
            reason="API check",
            kind=ContentKind.FOLDER,
            state=ResolveState.READY,
            filename="Shared Folder",
            size_display="3.00 KB (3,072 bytes)",
            message="Pixeldrain list “Shared Folder” has 2 file(s).",
            provider_name="Pixeldrain",
            host="pixeldrain.com",
            notes=list(folder_listing.notes),
            folder=folder_listing,
        )
        app._finish_resolve(folder_result, None, ())
        app.update()
        assert app._result is folder_result
        assert app.kind_badge.cget("text") == "FOLDER LISTING"
        assert app.download_value.cget("text") == "Folder - 2 files"
        assert app.banner_title.cget("text") == "Folder listing ready"
        assert app.folder_section.winfo_manager() == "grid"
        listed_text = app.folder_box.get("1.0", "end-1c")
        assert "one.bin" in listed_text and "Sub/two.bin" in listed_text
        assert app.folder_queue_button.winfo_manager() == "grid"
        assert app.folder_batch_button.winfo_manager() == "grid"
        assert not app.add_to_queue_button.winfo_manager()
        assert not app.fdm_button.winfo_manager()
        assert app.copy_button.cget("state") == "normal"
        assert app.browser_button.cget("state") == "normal"
        assert app.folder_queue_button.cget("state") == "normal"
        assert app.folder_batch_button.cget("state") == "normal"
        assert "Add all to" in app.folder_queue_button.cget("text")
        input_entry = app.url_entry
        result_label = app.filename_value
        result_badge = app.kind_badge
        ext_tile = app.ext_tile
        folder_text = app.folder_box.get("1.0", "end-1c")
        # A pure theme switch retints the resolver card in place and keeps the folder actions.
        app.set_theme("dark")
        app.update()
        assert app._result is folder_result
        assert (
            app.url_entry is input_entry
            and app.filename_value is result_label
            and app.kind_badge is result_badge
            and app.ext_tile is ext_tile
        ), "pure theme switch rebuilt resolver widgets instead of retinting them"
        assert app.url_entry.cget("fg_color").upper() == app.palette["input_bg"].upper()
        assert app.filename_value.cget("text_color").upper() == app.palette["text"].upper()
        assert app.folder_box.get("1.0", "end-1c") == folder_text
        assert app.folder_section.winfo_manager() == "grid"
        assert "one.bin" in app.folder_box.get("1.0", "end-1c")
        assert app.folder_queue_button.winfo_manager() == "grid"
        assert app.folder_batch_button.winfo_manager() == "grid"
        assert app.folder_queue_button.cget("state") == "normal"
        assert app.folder_batch_button.cget("state") == "normal"
        assert not app.add_to_queue_button.winfo_manager()
        assert not app.fdm_button.winfo_manager()
        app.set_theme("light")
        app.update()
        assert app._result is folder_result
        assert (
            app.url_entry is input_entry
            and app.filename_value is result_label
            and app.kind_badge is result_badge
            and app.ext_tile is ext_tile
        ), "pure theme switch rebuilt resolver widgets instead of retinting them"
        assert app.url_entry.cget("fg_color").upper() == app.palette["input_bg"].upper()
        assert app.kind_badge.cget("text_color").upper() == app.palette["success"].upper()
        assert app.folder_queue_button.winfo_manager() == "grid"
        assert app.folder_batch_button.winfo_manager() == "grid"
        assert not app.add_to_queue_button.winfo_manager()
        assert not app.fdm_button.winfo_manager()
        # Add all to batch loads the share links into the Batch Link Inspector.
        bpanel = app.batch_inspector_panel
        bpanel.links_box.delete("1.0", "end")
        bpanel._on_text_changed()
        app._add_folder_to_batch()
        app.update()
        assert app._active_tab == "batch"
        batch_text = bpanel.links_box.get("1.0", "end-1c")
        assert "https://pixeldrain.com/u/folderone" in batch_text
        assert "https://pixeldrain.com/u/foldertwo" in batch_text
        assert "Loaded 2 link(s)" in bpanel.progress_label.cget("text")
        assert "Shared Folder" in bpanel.progress_label.cget("text")
        # While an inspection is running, Add all to batch changes nothing and says so.
        bpanel._running = True
        batch_before = bpanel.links_box.get("1.0", "end-1c")
        app._add_folder_to_batch()
        app.update()
        assert bpanel.links_box.get("1.0", "end-1c") == batch_before
        assert app.banner_title.cget("text") == "Batch inspection is running"
        bpanel._running = False
        bpanel.links_box.delete("1.0", "end")
        bpanel._on_text_changed()
        bpanel._on_inspect()
        app.update()
        # Add all to queue goes through the real queue engine and switches to the queue.
        app._show_tab("resolver", focus_entry=False)
        app.update()
        app._finish_resolve(folder_result, None, ())
        app.update()
        app._add_folder_to_queue()
        app.update()
        assert app._active_tab == "queue"
        folder_urls = {"https://pixeldrain.com/u/folderone", "https://pixeldrain.com/u/foldertwo"}
        folder_items = [item for item in qengine.snapshot().items if item.original_url in folder_urls]
        assert len(folder_items) == 2, len(folder_items)
        for item in folder_items:
            qengine.remove_item(item.id)
        qpanel.poll(force=True)
        app.update()
        # A Dropbox-style listing without per-file links disables both folder actions.
        dropbox_listing = FolderListing(name="Dropbox Folder", entries=(FolderEntry(name="ref.bin", size_bytes=5),))
        dropbox_result = ResolveResult(
            input_url="https://www.dropbox.com/scl/fo/demo/abc",
            final_url="https://www.dropbox.com/scl/fo/demo/abc",
            status=200,
            reason="API check",
            kind=ContentKind.FOLDER,
            state=ResolveState.READY,
            filename="Dropbox Folder",
            message="Dropbox folder “Dropbox Folder” has 1 file(s).",
            provider_name="Dropbox",
            host="www.dropbox.com",
            notes=["Dropbox does not provide separate public links for files inside a shared folder."],
            folder=dropbox_listing,
        )
        app._show_tab("resolver", focus_entry=False)
        app._finish_resolve(dropbox_result, None, ())
        app.update()
        assert app.folder_queue_button.cget("state") == "disabled"
        assert app.folder_batch_button.cget("state") == "disabled"
        assert app.folder_section.winfo_manager() == "grid"
        # A regular file result brings the normal buttons back and hides the folder list.
        app._finish_resolve(result, None, ())
        app.update()
        assert not app.folder_section.winfo_manager()
        assert app.add_to_queue_button.winfo_manager() == "grid"
        assert app.fdm_button.winfo_manager() == "grid"
        assert not app.folder_queue_button.winfo_manager()
        assert not app.folder_batch_button.winfo_manager()
        print("PASS folder listing shows files and adds them all to the queue or the Batch Link Inspector")

        # Download Tools: duplicates, hashes, speed limits, collections and host health.
        assert len(app.NAV_ITEMS) == 11, len(app.NAV_ITEMS)
        assert any(key == "tools" for key, _label, _group in app.NAV_ITEMS)
        app._show_tab("tools", focus_entry=False)
        app.update()
        tpanel = app.download_tools_panel
        assert app._active_tab == "tools"
        old_entry = HistoryEntry(
            id="smoke-old",
            item_id="smoke-old",
            name="old",
            filename="old.bin",
            provider="TestHost",
            host="host.test",
            manager_id="aria2",
            size_bytes=123,
            status="Completed",
            finished_at=time.time(),
            url_hash=url_fingerprint("https://host.test/share/old"),
            sha256="a" * 64,
        )
        with qengine._lock:
            qengine.history.insert(0, old_entry)
            qengine._save_state_locked()
        tpanel.dup_box.insert(
            "1.0",
            "https://host.test/share/old\nhttps://host.test/share/old#again\n",
        )
        tpanel._on_check_duplicates()
        app.update()
        assert tpanel._dup_report is not None
        assert tpanel._dup_report.checked == 2
        assert tpanel._dup_report.duplicate_count == 2, tpanel._dup_report.duplicate_count
        assert "2 duplicate(s) would be skipped" in tpanel.dup_status.cget("text")
        assert len(tpanel.dup_frame.winfo_children()) == 2
        tpanel._refresh_previous_downloads(force=True)
        app.update()
        history_texts = []
        stack = list(tpanel.history_frame.winfo_children())
        while stack:
            widget = stack.pop()
            try:
                text = widget.cget("text")
                if text:
                    history_texts.append(str(text))
            except Exception:
                pass
            stack.extend(widget.winfo_children())
        assert any("a" * 64 in text for text in history_texts), history_texts
        assert any("SHA-256 SAVED" in text for text in history_texts), history_texts
        tpanel._on_clear_duplicates()
        app.update()
        assert tpanel._dup_report is None

        # Queue add and the Batch Inspector callback skip an already-downloaded URL.
        qpanel.default_manager_var.set("aria2c")
        qpanel.add_box.insert("1.0", "https://host.test/share/old\n")
        qpanel._on_add_links()
        app.update()
        assert "1 duplicate(s) skipped" in qpanel.add_status.cget("text")
        assert not any(
            item.original_url == "https://host.test/share/old"
            for item in qengine.snapshot().items
        )
        qpanel.add_box.delete("1.0", "end")
        added_urls, batch_message = app._add_batch_links(
            ["https://host.test/share/old", "https://host.test/share/batch-new"]
        )
        app.update()
        assert added_urls == ["https://host.test/share/batch-new"], added_urls
        assert "1 duplicate(s) skipped" in batch_message
        for item in qengine.snapshot().items:
            if item.original_url == "https://host.test/share/batch-new":
                qengine.remove_item(item.id)
        qpanel.poll(force=True)
        app.update()

        tpanel._global_limit_var.set("1024")
        tpanel._speed_vars["aria2"].set("512")
        tpanel._on_apply_speed()
        app.update()
        assert qengine.settings.global_speed_limit_kib == 1024
        assert qengine.settings.manager_speed_limits_kib.get("aria2") == 512
        assert "Limits saved" in tpanel.speed_status.cget("text")
        tpanel._global_limit_var.set("abc")
        tpanel._on_apply_speed()
        app.update()
        assert "whole number" in tpanel.speed_status.cget("text")
        assert qengine.settings.global_speed_limit_kib == 1024
        tpanel._on_unlimited_speed()
        app.update()
        assert qengine.settings.global_speed_limit_kib == 0
        assert qengine.settings.manager_speed_limits_kib.get("aria2", 0) == 0

        tpanel._collection_name_var.set("Smoke Set")
        tpanel.collection_box.insert(
            "1.0",
            "https://host.test/share/coll-one\nhttps://host.test/share/coll-two\n",
        )
        tpanel._on_create_collection()
        app.update()
        store = tpanel._collection_store()
        assert len(store.collections) == 1, len(store.collections)
        assert store.collections[0].name == "Smoke Set"
        assert "Saved" in tpanel.collections_status.cget("text")
        collection_id = store.collections[0].id
        tpanel._on_restore_collection(collection_id)
        app.update()
        restored = [
            item
            for item in qengine.snapshot().items
            if item.original_url in {
                "https://host.test/share/coll-one",
                "https://host.test/share/coll-two",
            }
        ]
        assert len(restored) == 2, len(restored)
        assert "Queued 2 of 2" in tpanel.collections_status.cget("text")
        # Wait until the restored links are no longer just legacy state, then restore again.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            app.update()
            view = qengine.snapshot()
            if all(i.status in {"Completed", "Failed"} for i in view.items) and view.active_count == 0:
                break
            time.sleep(0.02)
        tpanel._on_restore_collection(collection_id)
        app.update()
        assert "duplicate(s) skipped" in tpanel.collections_status.cget("text")
        restored_urls = {
            "https://host.test/share/coll-one",
            "https://host.test/share/coll-two",
        }
        for item in qengine.snapshot().items:
            if item.original_url in restored_urls:
                qengine.remove_item(item.id)
        qpanel.poll(force=True)
        app.update()

        export_path = smoke_root / "smoke-collection.json"
        tools_collections_module.filedialog.asksaveasfilename = lambda *args, **kwargs: str(export_path)
        tpanel._on_export_collection(collection_id)
        app.update()
        assert export_path.is_file()
        assert "Exported" in tpanel.collections_status.cget("text")
        assert store.delete(collection_id)
        tpanel._refresh_collections(force=True)
        tools_collections_module.filedialog.askopenfilename = lambda *args, **kwargs: str(export_path)
        tpanel._on_import_collections()
        app.update()
        assert len(store.collections) == 1
        assert store.collections[0].name == "Smoke Set"
        assert "Imported 1 collection" in tpanel.collections_status.cget("text")
        imported_id = store.collections[0].id
        tools_health_module.messagebox.askyesno = lambda *args, **kwargs: True
        tpanel._on_delete_collection(imported_id)
        app.update()
        assert store.collections == []
        assert "Deleted" in tpanel.collections_status.cget("text")

        health = qengine.host_health_report()
        assert health.hosts, "queue resolutions should record host health"
        tpanel._refresh_health(force=True)
        app.update()
        assert len(tpanel.health_frame.winfo_children()) > 0
        assert "host(s)" in tpanel.health_summary.cget("text")
        tpanel._on_clear_health()
        app.update()
        assert qengine.host_health_report().hosts == ()
        assert "cleared" in tpanel.health_status.cget("text")

        tpanel.dup_box.insert("1.0", "https://host.test/share/theme-kept")
        tpanel._remember_dup_text()
        tpanel._global_limit_var.set("256")
        tpanel._on_apply_speed()
        app.set_theme("dark")
        app.update()
        tpanel = app.download_tools_panel
        assert "theme-kept" in tpanel.dup_box.get("1.0", "end-1c")
        assert qengine.settings.global_speed_limit_kib == 256
        tpanel._on_unlimited_speed()
        app.set_theme("light")
        app.update()
        tpanel = app.download_tools_panel
        print("PASS Download Tools checks duplicates, hashes, speed limits, collections and host health")

        # Clipboard monitoring is off by default, optional, and never downloads by itself.
        app._show_tab("settings", focus_entry=False)
        app.update()
        sp = app.settings_panel
        assert app._clipboard_enabled is False
        assert sp.clipboard_var.get() is False
        assert "off" in sp.clipboard_status.cget("text").lower()
        assert app.clipboard_notice.winfo_manager() == ""
        # Enabling uses the already-copied link as a silent baseline.
        baseline_url = "https://pixeldrain.com/u/Baseline123"
        app.clipboard_clear()
        app.clipboard_append(baseline_url)
        app.update()
        sp.clipboard_var.set(True)
        sp._on_clipboard_toggle()
        app.update()
        assert app._clipboard_enabled is True
        assert load_prefs().clipboard_monitor is True
        assert "on" in sp.clipboard_status.cget("text").lower()
        app._poll_clipboard()
        app.update()
        assert app.clipboard_notice.winfo_manager() == ""
        assert app._clipboard_pending is None
        # Unrelated clipboard text is ignored, shows nothing and is kept only as a digest.
        app.clipboard_clear()
        app.clipboard_append("grocery list: milk, eggs")
        app.update()
        app._poll_clipboard()
        app.update()
        assert app.clipboard_notice.winfo_manager() == ""
        assert app._clipboard_pending is None
        assert len(app._clipboard_last_digest or "") == 64
        assert "grocery" not in (app._clipboard_last_digest or "")
        assert not hasattr(app, "_clipboard_last_text")
        # A copied supported link shows a notice with the URL query redacted.
        copied_url = "https://pixeldrain.com/u/CopiedLink123?token=CLIP_SECRET"
        app.clipboard_clear()
        app.clipboard_append(copied_url)
        app.update()
        app._poll_clipboard()
        app.update()
        assert app._clipboard_pending is not None
        assert app._clipboard_pending.url == copied_url
        assert app._clipboard_pending.provider_id == "pixeldrain"
        assert app.clipboard_notice.winfo_manager() == "grid"
        assert "Link copied to clipboard" in app.clipboard_notice_title.cget("text")
        notice_text = " ".join(
            str(label.cget("text"))
            for label in (
                app.clipboard_notice_title,
                app.clipboard_notice_link,
                app.clipboard_notice_hint,
            )
        )
        assert "Pixeldrain" in notice_text
        assert "pixeldrain.com/u/CopiedLink123" in notice_text
        assert "CLIP_SECRET" not in notice_text
        assert "without your click" in notice_text
        items_before = tuple(qengine.snapshot().items)
        history_before = tuple(qengine.snapshot().history)
        assert not app._resolving
        # Ignore dismisses the notice and suppresses the unchanged clipboard text.
        app._ignore_clipboard_link()
        app.update()
        assert app.clipboard_notice.winfo_manager() == ""
        assert app._clipboard_pending is None
        app._poll_clipboard()
        app.update()
        assert app.clipboard_notice.winfo_manager() == ""
        # An unreadable clipboard snapshot keeps the Ignore choice.
        app._check_clipboard_text(None)
        app.update()
        app._poll_clipboard()
        app.update()
        assert app.clipboard_notice.winfo_manager() == ""
        assert app._clipboard_pending is None
        # Copying a direct file link shows a new notice. Resolve only fills the
        # resolver and starts a resolve; it queues and downloads nothing.
        local_url = (
            f"http://127.0.0.1:{server.server_address[1]}"
            "/downloads/VikingQuest%20Setup.exe?token=CLIP_SECRET"
        )
        app.clipboard_clear()
        app.clipboard_append(local_url)
        app.update()
        app._poll_clipboard()
        app.update()
        assert app._clipboard_pending is not None
        assert app.clipboard_notice.winfo_manager() == "grid"
        assert app._clipboard_pending.provider_id == "direct"
        assert app._active_tab == "settings"
        assert not app._resolving
        app._resolve_clipboard_link()
        app.update()
        assert app._active_tab == "resolver"
        assert app.clipboard_notice.winfo_manager() == ""
        assert app.url_var.get() == local_url
        pump_until_done(app)
        app.update()
        assert app._result is not None and app._result.state is ResolveState.READY
        snapshot = qengine.snapshot()
        assert tuple(snapshot.items) == items_before
        assert tuple(snapshot.history) == history_before
        # A self-copied URL closes a notice for another link and does not notify.
        app.clipboard_clear()
        app.clipboard_append("https://pixeldrain.com/u/OtherCopy456")
        app.update()
        app._poll_clipboard()
        app.update()
        assert app.clipboard_notice.winfo_manager() == "grid"
        app._copy_url()
        app.update()
        app._poll_clipboard()
        app.update()
        assert app.clipboard_notice.winfo_manager() == ""
        assert app._clipboard_pending is None
        # The master switch stops polling and clears in-memory clipboard state.
        app._show_tab("settings", focus_entry=False)
        app.update()
        sp = app.settings_panel
        sp.clipboard_var.set(False)
        sp._on_clipboard_toggle()
        app.update()
        assert app._clipboard_enabled is False
        assert app._clipboard_poll_job is None
        assert app._clipboard_pending is None
        assert app._clipboard_last_digest is None
        assert load_prefs().clipboard_monitor is False
        assert "off" in sp.clipboard_status.cget("text").lower()
        prefs_text = (smoke_root / "ui" / "preferences.json").read_text(encoding="utf-8")
        assert "CLIP_SECRET" not in prefs_text and "pixeldrain" not in prefs_text
        app.clipboard_clear()
        app.clipboard_append("https://pixeldrain.com/u/AfterDisable1")
        app.update()
        app._check_clipboard_text(app.clipboard_get())
        app.update()
        assert app.clipboard_notice.winfo_manager() == ""
        assert app._clipboard_pending is None

        # Lazy theme refresh recolours Overview's static chrome, active or hidden.
        from vikingfile_resolver.theme import palette_for

        app._show_tab("overview", focus_entry=False)
        app.update()
        original_theme = app._theme
        app.toggle_theme()
        app.update()
        expected = palette_for(app._theme, app._accent)
        assert expected["text"].upper() != palette_for(original_theme, app._accent)["text"].upper()
        assert (
            app.overview_panel.speed_value.cget("text_color").upper()
            == expected["text"].upper()
        )
        assert (
            app.overview_panel.footer.cget("text_color").upper()
            == expected["text_dim"].upper()
        )
        app._show_tab("settings", focus_entry=False)
        app.update()
        settings_page = app.settings_panel
        settings_tiles = (
            dict(settings_page._theme_tiles),
            dict(settings_page._accent_tiles),
            dict(settings_page._look_tiles),
        )
        settings_mark = settings_page._brand_mark
        app.toggle_theme()
        app.update()
        assert app.settings_panel is settings_page and settings_page._brand_mark is settings_mark, (
            "pure app theme switch rebuilt the Settings page instead of retinting it"
        )
        assert (
            dict(settings_page._theme_tiles),
            dict(settings_page._accent_tiles),
            dict(settings_page._look_tiles),
        ) == settings_tiles, "pure app theme switch rebuilt Settings tiles instead of retinting them"
        assert settings_page.c == app.palette and not settings_page._palette_dirty
        assert (
            settings_page._theme_tiles[app._theme].cget("bg").upper()
            == app.palette["bg"].upper()
        )

        def _tile_has_check(canvas: object) -> bool:
            return any(
                canvas.type(item) == "text" and canvas.itemcget(item, "text") == "✓"
                for item in canvas.find_all()
            )

        other_theme = "dark" if app._theme == "light" else "light"
        assert _tile_has_check(settings_page._theme_tiles[app._theme])
        assert not _tile_has_check(settings_page._theme_tiles[other_theme])
        app._show_tab("overview", focus_entry=False)
        app.update()
        expected = palette_for(app._theme, app._accent)
        assert (
            app.overview_panel.speed_value.cget("text_color").upper()
            == expected["text"].upper()
        )
        assert (
            app.overview_panel.footer.cget("text_color").upper()
            == expected["text_dim"].upper()
        )
        assert app._theme == original_theme
        print("PASS Clipboard monitoring detects copied links, ignores unrelated text, never auto-downloads and turns off")

        # Design looks switch the shell and palette, keep the resolver link and return to Classic.
        from vikingfile_resolver.theme import look_palette, look_style

        app._show_tab("resolver", focus_entry=False)
        app.update()
        typed_url = "https://example.com/share/look-check"
        app.url_var.set(typed_url)
        app.set_look("ember")
        app.update()
        assert app.url_var.get() == typed_url
        assert app.url_entry.cget("fg_color").upper() == look_palette("ember")["input_bg"].upper()
        app._show_tab("overview", focus_entry=False)
        app.update()
        for look_id in ("ember", "aurora", "tide", "prism"):
            app.set_look(look_id)
            app.update_idletasks()
            app.update()
            assert app._look == look_id, app._look
            assert load_prefs().look == look_id, load_prefs().look
            assert app._style["shell"] == look_style(look_id)["shell"]
            assert bool(app.nav_dock_slot.winfo_ismapped()) == (look_id == "tide"), look_id
            assert bool(app._nav_host.winfo_ismapped()) == (look_id != "tide"), look_id
            if look_id == "aurora":
                assert app._nav_host.winfo_width() <= 130, app._nav_host.winfo_width()
            assert len(app._nav_canvases) == len(app.NAV_ITEMS), look_id
            app._show_tab("resolver", focus_entry=False)
            app.update()
            assert app.url_var.get() == typed_url, look_id
            assert (
                app.url_entry.cget("fg_color").upper()
                == look_palette(look_id)["input_bg"].upper()
            ), look_id
            app._show_tab("overview", focus_entry=False)
            app.update()
        app.set_theme(original_theme)
        app.update()
        assert app._look == "classic"
        assert load_prefs().look == "classic"
        app._show_tab("overview", focus_entry=False)
        app.update()
        print("PASS Looks switch the shell and palette, keep the resolver link and return to Classic")

        # A pure theme switch recolours the classic shell in place and leaves hidden retints until each page is shown.
        deadline = time.time() + 40.0
        while time.time() < deadline and not app.pages_ready():
            app.update()
            time.sleep(0.02)
        assert app.pages_ready(), "pages were not ready before the pure theme switch"
        shell_before = (
            app.topbar,
            app.look_menu,
            app.theme_toggle_button,
            app._nav_canvases["overview"],
        )
        hidden_wraps = page_wrap_snapshot(app, skip=("overview", "resolver"))
        managers_page = app.managers_panel
        managers_list = managers_page.list_frame
        queue_strip = app.queue_panel.status_strip
        settings_page = app.settings_panel
        settings_theme_tiles = dict(settings_page._theme_tiles)
        settings_accent_tiles = dict(settings_page._accent_tiles)
        settings_look_tiles = dict(settings_page._look_tiles)
        settings_mark = settings_page._brand_mark
        resolver_content = app.content
        resolver_entry = app.url_entry
        old_palette = dict(app.palette)
        old_tile_bg = settings_page._theme_tiles["light"].cget("bg").upper()
        old_entry_fg = resolver_entry.cget("fg_color").upper()
        benchmark_page = app.benchmark_panel
        # Make the next on_show refresh a no-op so the first show after the
        # theme switch can defer the heavy and offscreen sections.
        benchmark_page.refresh_managers(force=True)
        benchmark_graph_bg = benchmark_page.graph_canvas.cget("bg").upper()
        benchmark_mgr_card = benchmark_page._managers_card
        benchmark_table = benchmark_page._dashboard_table
        benchmark_mgr_status = benchmark_page.manager_status_labels["aria2"]
        benchmark_row = benchmark_page.table_rows["aria2"]
        benchmark_handoff_card = benchmark_page._handoff_card
        benchmark_details_card = benchmark_page._details_card
        benchmark_history_card = benchmark_page._history_card
        benchmark_footer_label = benchmark_page._footer_label
        benchmark_handoff_label = benchmark_page.handoff_link_label
        benchmark_details_box = benchmark_page.details_box
        benchmark_history_info = benchmark_page.history_info
        benchmark_mgr_old = (
            benchmark_mgr_card.cget("fg_color").upper(),
            benchmark_mgr_status.cget("text_color").upper(),
        )
        benchmark_table_old = (
            benchmark_row["frame"].cget("fg_color").upper(),
            benchmark_row["name"].cget("text_color").upper(),
            benchmark_row["bar"].cget("fg_color").upper(),
        )
        benchmark_handoff_old = (
            benchmark_handoff_card.cget("fg_color").upper(),
            benchmark_handoff_label.cget("text_color").upper(),
        )
        benchmark_details_old = (
            benchmark_details_card.cget("fg_color").upper(),
            benchmark_details_box.cget("fg_color").upper(),
            benchmark_details_box.cget("text_color").upper(),
        )
        benchmark_history_old = (
            benchmark_history_card.cget("fg_color").upper(),
            benchmark_history_info.cget("text_color").upper(),
        )
        benchmark_footer_old = benchmark_footer_label.cget("text_color").upper()
        hidden_theme_calls: list[str] = []
        original_hidden_theme = app._rebuild_hidden_page_theme

        def counted_hidden_theme(key: str) -> None:
            hidden_theme_calls.append(key)
            original_hidden_theme(key)

        app._rebuild_hidden_page_theme = counted_hidden_theme
        forced_wraps: list[str] = []
        saved_resizers = []
        for key in ("managers", "benchmark"):
            page = app._pages[key]
            original_resize = page.on_resize

            def counted_resize(width: int, _key: str = key, _resize=original_resize) -> None:
                forced_wraps.append(_key)
                _resize(width)

            page.on_resize = counted_resize
            saved_resizers.append((page, original_resize))
        try:
            app.toggle_theme()
        finally:
            for page, original_resize in saved_resizers:
                page.on_resize = original_resize
        assert not app._theme_pending, "pure theme toggle queued idle theme work"
        assert not forced_wraps, f"pure theme toggle forced wraps: {forced_wraps}"
        assert hidden_wraps == page_wrap_snapshot(
            app, skip=("overview", "resolver")
        ), "pure theme toggle changed hidden page wraps"
        app.update()
        time.sleep(0.1)
        app.update()
        app._rebuild_hidden_page_theme = original_hidden_theme
        assert not hidden_theme_calls, (
            f"pure theme toggle retinted hidden pages in idle time: {hidden_theme_calls}"
        )
        assert (
            app.topbar,
            app.look_menu,
            app.theme_toggle_button,
            app._nav_canvases["overview"],
        ) == shell_before, "theme toggle rebuilt the shell"
        shell_palette = palette_for(app._theme, app._accent)
        assert app.topbar.cget("fg_color").upper() == shell_palette["topbar"].upper()
        assert app.look_menu.cget("fg_color").upper() == shell_palette["panel_alt"].upper()
        assert app._nav_canvases["overview"].cget("bg").upper() == shell_palette["sidebar"].upper()
        assert app._active_tab == "overview"
        assert old_palette["bg"].upper() != app.palette["bg"].upper()
        assert app.overview_panel.c == app.palette and not app.overview_panel._palette_dirty
        assert app.queue_panel.engine.settings.theme == app._theme
        assert settings_page._palette_dirty and settings_page.c == old_palette
        assert managers_page._palette_dirty and managers_page.c == old_palette
        assert app.queue_panel._theme_dirty
        assert app.download_tools_panel._palette_dirty
        assert getattr(app.benchmark_panel, "_pending_theme", None) is not None
        assert app._resolver_needs_rebuild and app._resolver_old_palette == old_palette
        assert settings_page._theme_tiles["light"].cget("bg").upper() == old_tile_bg
        assert app.url_entry.cget("fg_color").upper() == old_entry_fg
        assert not app.pages_ready(), "pages_ready should report deferred hidden pages"
        for key in (
            "managers",
            "hosts",
            "history",
            "analytics",
            "batch",
            "tools",
            "queue",
            "benchmark",
            "resolver",
            "settings",
        ):
            app._show_tab(key, focus_entry=False)
            app.update()
            page = app._pages[key]
            if key == "resolver":
                assert app.url_entry.cget("fg_color").upper() == app.palette["input_bg"].upper()
                assert not app._resolver_needs_rebuild
            else:
                assert page.c == app.palette, key
                assert not app._page_theme_pending(key, page), key
        assert app.managers_panel is managers_page and managers_page.list_frame is managers_list, (
            "first show rebuilt the hidden Managers page instead of retinting it"
        )
        assert app.queue_panel.status_strip is queue_strip, (
            "first show rebuilt the hidden Queue page instead of retinting it"
        )
        assert app.settings_panel is settings_page, (
            "first show replaced the hidden Settings page"
        )
        assert (
            dict(settings_page._theme_tiles) == settings_theme_tiles
            and dict(settings_page._accent_tiles) == settings_accent_tiles
            and dict(settings_page._look_tiles) == settings_look_tiles
            and settings_page._brand_mark is settings_mark
        ), "first show rebuilt the hidden Settings page instead of retinting it"
        assert all(
            canvas.cget("bg").upper() == app.palette["bg"].upper()
            for canvas in settings_theme_tiles.values()
        )
        assert app.content is resolver_content and app.url_entry is resolver_entry, (
            "first show rebuilt the hidden Resolver page instead of retinting it"
        )
        assert app.url_entry.cget("fg_color").upper() == app.palette["input_bg"].upper()
        assert app.benchmark_panel.c == app.palette
        assert getattr(app.benchmark_panel, "_pending_theme", None) is None
        assert not app._resolver_needs_rebuild
        assert app.pages_ready(), "pages were not current after their first show"
        # Benchmark retints its visible top on first show and keeps the heavy
        # and offscreen lower sections on their old paint until they enter view.
        assert app.benchmark_panel is benchmark_page
        assert benchmark_page.graph_canvas.cget("bg").upper() == app.palette["bg"].upper(), (
            "Benchmark top was not retinted on first show"
        )
        assert set(benchmark_page._deferred_sections) == {
            "managers",
            "dashboard_table",
            "handoff",
            "details",
            "history",
            "footer",
        }, benchmark_page._deferred_sections
        assert benchmark_page._managers_card is benchmark_mgr_card
        assert benchmark_page._dashboard_table is benchmark_table
        assert benchmark_page._handoff_card is benchmark_handoff_card
        assert benchmark_page._details_card is benchmark_details_card
        assert benchmark_page._history_card is benchmark_history_card
        assert benchmark_page._footer_label is benchmark_footer_label
        assert (
            benchmark_mgr_card.cget("fg_color").upper(),
            benchmark_mgr_status.cget("text_color").upper(),
        ) == benchmark_mgr_old, "Managers card retinted before it entered view"
        assert (
            benchmark_row["frame"].cget("fg_color").upper(),
            benchmark_row["name"].cget("text_color").upper(),
            benchmark_row["bar"].cget("fg_color").upper(),
        ) == benchmark_table_old, "Dashboard table retinted before it entered view"
        assert (
            benchmark_handoff_card.cget("fg_color").upper(),
            benchmark_handoff_label.cget("text_color").upper(),
        ) == benchmark_handoff_old, "Handoff card retinted before it entered view"
        assert (
            benchmark_details_card.cget("fg_color").upper(),
            benchmark_details_box.cget("fg_color").upper(),
            benchmark_details_box.cget("text_color").upper(),
        ) == benchmark_details_old, "Details card retinted before it entered view"
        assert (
            benchmark_history_card.cget("fg_color").upper(),
            benchmark_history_info.cget("text_color").upper(),
        ) == benchmark_history_old, "History card retinted before it entered view"
        assert benchmark_footer_label.cget("text_color").upper() == benchmark_footer_old, (
            "Benchmark footer retinted before it entered view"
        )
        app._show_tab("benchmark", focus_entry=False)
        app.update()
        bench_canvas = benchmark_page._parent_canvas

        def smoke_scroll_to(widget, key: str) -> None:
            if key not in benchmark_page._deferred_sections:
                return
            top = widget.winfo_rooty() - benchmark_page.winfo_rooty()
            fraction = max(0, top - 260) / max(1, benchmark_page.winfo_height())
            bench_canvas.yview_moveto(max(0.0, min(1.0, fraction)))
            deadline = time.time() + 5.0
            while time.time() < deadline:
                app.update()
                time.sleep(0.01)
                if key not in benchmark_page._deferred_sections:
                    break

        smoke_scroll_to(benchmark_table, "dashboard_table")
        assert "dashboard_table" not in benchmark_page._deferred_sections, (
            "Dashboard table did not retint when it entered view"
        )
        assert set(benchmark_page._deferred_sections) == {
            "managers",
            "handoff",
            "details",
            "history",
            "footer",
        }, benchmark_page._deferred_sections
        bench_map = build_retint_map(old_palette, app.palette)

        def smoke_expected(value: str) -> str:
            return str(bench_map.get(value.upper(), value)).upper()

        assert benchmark_row["frame"].cget("fg_color").upper() == smoke_expected(
            benchmark_table_old[0]
        )
        assert benchmark_row["name"].cget("text_color").upper() == smoke_expected(
            benchmark_table_old[1]
        )
        assert benchmark_row["bar"].cget("fg_color").upper() == smoke_expected(
            benchmark_table_old[2]
        )
        assert benchmark_mgr_card.cget("fg_color").upper() == benchmark_mgr_old[0], (
            "Managers card retinted while still outside view"
        )
        assert benchmark_handoff_card.cget("fg_color").upper() == benchmark_handoff_old[0], (
            "Handoff card retinted while still outside view"
        )
        smoke_scroll_to(benchmark_mgr_card, "managers")
        assert "managers" not in benchmark_page._deferred_sections, (
            "Managers card did not retint when it entered view"
        )
        assert set(benchmark_page._deferred_sections) == {
            "handoff",
            "details",
            "history",
            "footer",
        }, benchmark_page._deferred_sections
        assert benchmark_mgr_card.cget("fg_color").upper() == smoke_expected(
            benchmark_mgr_old[0]
        )
        assert benchmark_mgr_status.cget("text_color").upper() == smoke_expected(
            benchmark_mgr_old[1]
        )
        assert benchmark_page.manager_status_labels["aria2"] is benchmark_mgr_status
        assert benchmark_page.table_rows["aria2"]["name"] is benchmark_row["name"]
        assert benchmark_handoff_card.cget("fg_color").upper() == benchmark_handoff_old[0], (
            "Handoff card retinted while still outside view"
        )
        # A ready direct link updates the deferred Handoff text but keeps its
        # old tone until the section retint, which then sets the ready tone.
        previous_result = app._result
        ready_direct = ready_result()
        app._result = ready_direct
        benchmark_page.on_resolved(ready_direct)
        app.update()
        assert "Ready:" in benchmark_handoff_label.cget("text"), (
            "Handoff label did not show the ready text"
        )
        assert benchmark_handoff_label.cget("text_color").upper() == benchmark_handoff_old[1], (
            "Deferred Handoff label took a new tone before the section retint"
        )
        smoke_scroll_to(benchmark_handoff_card, "handoff")
        assert "handoff" not in benchmark_page._deferred_sections, (
            "Handoff card did not retint when it entered view"
        )
        assert benchmark_handoff_card.cget("fg_color").upper() == smoke_expected(
            benchmark_handoff_old[0]
        )
        assert benchmark_handoff_label.cget("text_color").upper() == app.palette["text"].upper(), (
            "Ready Handoff link tone was not synced after the deferred retint"
        )
        app._result = previous_result
        benchmark_page.on_resolved(previous_result)
        app.update()
        restored_tone = (
            app.palette["text"]
            if "Ready:" in benchmark_handoff_label.cget("text")
            else app.palette["text_muted"]
        )
        assert benchmark_handoff_label.cget("text_color").upper() == restored_tone.upper(), (
            "Handoff link tone did not follow the previous result"
        )
        smoke_scroll_to(benchmark_details_card, "details")
        assert "details" not in benchmark_page._deferred_sections, (
            "Details card did not retint when it entered view"
        )
        assert benchmark_details_card.cget("fg_color").upper() == smoke_expected(
            benchmark_details_old[0]
        )
        assert benchmark_details_box.cget("fg_color").upper() == smoke_expected(
            benchmark_details_old[1]
        )
        assert benchmark_details_box.cget("text_color").upper() == smoke_expected(
            benchmark_details_old[2]
        )
        smoke_scroll_to(benchmark_history_card, "history")
        assert "history" not in benchmark_page._deferred_sections, (
            "History card did not retint when it entered view"
        )
        assert benchmark_history_card.cget("fg_color").upper() == smoke_expected(
            benchmark_history_old[0]
        )
        assert benchmark_history_info.cget("text_color").upper() == smoke_expected(
            benchmark_history_old[1]
        )
        smoke_scroll_to(benchmark_footer_label, "footer")
        assert not benchmark_page._deferred_sections, benchmark_page._deferred_sections
        assert benchmark_footer_label.cget("text_color").upper() == smoke_expected(
            benchmark_footer_old
        )
        bench_canvas.yview_moveto(0.0)
        app.update()
        print("PASS Theme switch defers hidden page retints until each page is shown")
        print("PASS Benchmark retints its top on first show and lower sections on view")

        # Provider extensions are off by default, confirm before loading, load on, and unload on off.
        from vikingfile_resolver.catalog import provider_directory
        from vikingfile_resolver.providers import provider_ids as registry_provider_ids

        app._show_tab("settings", focus_entry=False)
        app.update()
        sp = app.settings_panel
        base_ids = registry_provider_ids()
        assert len(base_ids) == 11, base_ids
        assert app._extensions_enabled is False
        assert bool(sp.extensions_var.get()) is False
        assert "off" in sp.extensions_status.cget("text").lower()
        ext_dir = smoke_root / "extensions"
        ext_dir.mkdir(parents=True, exist_ok=True)
        (ext_dir / "smoke_ext.py").write_text(
            "from urllib.parse import urlsplit\n\n"
            "from vikingfile_resolver.providers import ExtensionProvider, HostMatcher, LinkInfo\n\n\n"
            "class SmokeExtension(ExtensionProvider):\n"
            "    id = 'smoke_ext'\n"
            "    name = 'Smoke Extension'\n"
            "    version = '1.0'\n"
            "    hosts = ('smoke-ext.test',)\n"
            "    host_matcher = HostMatcher(exact=('smoke-ext.test',))\n\n"
            "    def parse_link(self, url):\n"
            "        parts = [part for part in urlsplit(url).path.split('/') if part]\n"
            "        if len(parts) >= 2 and parts[0] == 'f':\n"
            "            return LinkInfo(kind='file', identifier=parts[1])\n"
            "        return LinkInfo()\n\n\n"
            "provider = SmokeExtension()\n",
            encoding="utf-8",
        )
        # Declining the trusted-code prompt keeps loading off, saves nothing and reads nothing.
        info_panels_module.messagebox.askokcancel = lambda *args, **kwargs: False
        sp.extensions_var.set(True)
        sp._on_extensions_toggle()
        app.update()
        assert app._extensions_enabled is False
        assert bool(sp.extensions_var.get()) is False
        assert registry_provider_ids() == base_ids
        assert load_prefs().load_extensions is False

        info_panels_module.messagebox.askokcancel = lambda *args, **kwargs: True
        sp.extensions_var.set(True)
        sp._on_extensions_toggle()
        app.update()
        assert app._extensions_enabled is True
        assert registry_provider_ids() == (*base_ids, "smoke_ext")
        assert app.extension_report is not None and app.extension_report.provider_ids == ("smoke_ext",)
        assert load_prefs().load_extensions is True
        status_text = sp.extensions_status.cget("text").lower()
        assert "loaded 1 provider" in status_text and "smoke_ext.py" in status_text, status_text
        rows = {str(row["id"]): row for row in provider_directory()}
        assert rows["smoke_ext"]["mode"] == "EXTENSION"

        # Turning loading off unregisters the extension and saves the choice.
        sp.extensions_var.set(False)
        sp._on_extensions_toggle()
        app.update()
        assert app._extensions_enabled is False
        assert registry_provider_ids() == base_ids
        assert load_prefs().load_extensions is False
        assert "off" in sp.extensions_status.cget("text").lower()
        print("PASS Provider extensions are off by default, confirm before loading, load on, and unload on off")

        # The update check is off by default, asks GitHub only when on or clicked, and shows a notice.
        from vikingfile_resolver.updates import ReleaseEntry, UpdateCheck, parse_version

        app._show_tab("settings", focus_entry=False)
        app.update()
        sp = app.settings_panel
        assert app._updates_enabled is False
        assert bool(sp.updates_var.get()) is False
        assert "off" in sp.updates_status.cget("text").lower()
        assert app.update_notice.winfo_manager() == ""
        assert load_prefs().check_updates is False

        newer_version = parse_version("v2.3.0-pre.1")
        older_version = parse_version("v2.2.0-pre.3")
        assert newer_version is not None and older_version is not None
        release_base = "https://github.com/Dabinthemansion/universal-download-link-resolver/releases/tag/"
        newer_entry = ReleaseEntry(
            tag="v2.3.0-pre.1",
            version=newer_version,
            name="Universal Download Link Resolver v2.3.0-pre.1",
            html_url=release_base + "v2.3.0-pre.1",
            prerelease=True,
            published_at="2026-12-26T21:18:32Z",
        )
        older_entry = ReleaseEntry(
            tag="v2.2.0-pre.3",
            version=older_version,
            name="Universal Download Link Resolver v2.2.0-pre.3",
            html_url=release_base + "v2.2.0-pre.3",
            prerelease=True,
            published_at="2026-12-26T21:18:32Z",
        )
        update_calls: list[str] = []
        update_results: list[UpdateCheck] = []

        def fake_update_check(*args, **kwargs):
            update_calls.append("check")
            return update_results.pop(0)

        def pump_update(timeout: float = 5.0) -> None:
            deadline = time.time() + timeout
            while app._update_checking and time.time() < deadline:
                app.update()
                time.sleep(0.03)
            for _ in range(6):
                app.update()
                time.sleep(0.03)

        ui_module.check_for_update = fake_update_check
        update_results.append(UpdateCheck(ok=True, current="2.2.0", latest=newer_entry, update=newer_entry))
        sp.updates_var.set(True)
        sp._on_updates_toggle()
        pump_update()
        assert update_calls == ["check"]
        assert app._updates_enabled is True
        assert load_prefs().check_updates is True
        assert app.update_check is not None and app.update_check.update is not None
        assert app.update_notice.winfo_manager() == "grid"
        assert "v2.3.0-pre.1" in app.update_notice_title.cget("text")
        assert "2.2.0" in app.update_notice_text.cget("text")
        update_status = sp.updates_status.cget("text").lower()
        assert "newer release is available" in update_status and "v2.3.0-pre.1" in update_status, update_status

        # Dismiss hides the notice for this release until the next check.
        app._dismiss_update_notice_clicked()
        app.update()
        assert app.update_notice.winfo_manager() == ""

        assert "dismissed" in sp.updates_status.cget("text").lower()

        # Open release page passes only the validated GitHub release URL.
        opened_updates: list[str] = []
        ui_module.open_in_browser = lambda url, **kwargs: opened_updates.append(url)
        app._open_update_release()
        assert opened_updates == [newer_entry.html_url]

        # A new automatic result for the dismissed tag keeps the notice hidden;
        # Check now clears the dismissal and shows the notice again.
        update_results.append(UpdateCheck(ok=True, current="2.2.0", latest=newer_entry, update=newer_entry))
        app.start_update_check()
        pump_update()
        assert app.update_notice.winfo_manager() == ""
        assert "dismissed" in sp.updates_status.cget("text").lower(), sp.updates_status.cget("text")
        update_results.append(UpdateCheck(ok=True, current="2.2.0", latest=newer_entry, update=newer_entry))
        sp._on_updates_check_now()
        pump_update()
        assert app.update_notice.winfo_manager() == "grid"
        assert "open release page" in sp.updates_status.cget("text").lower()
        assert update_calls == ["check", "check", "check"]
        app._dismiss_update_notice_clicked()
        app.update()
        assert app.update_notice.winfo_manager() == ""

        # Check now works on demand and reports when no newer release exists.
        update_results.append(UpdateCheck(ok=True, current="2.2.0", latest=older_entry, update=None))
        sp._on_updates_check_now()
        pump_update()
        assert update_calls == ["check", "check", "check", "check"]
        assert app.update_notice.winfo_manager() == ""
        no_update_status = sp.updates_status.cget("text").lower()
        assert "no newer release" in no_update_status and "v2.2.0-pre.3" in no_update_status, no_update_status

        # A failed check shows a warning state and leaves the app working.
        update_results.append(
            UpdateCheck(
                ok=False,
                current="2.2.0",
                error="Could not reach GitHub. Check your internet connection and try again.",
            )
        )
        sp._on_updates_check_now()
        pump_update()
        assert "could not check for updates" in sp.updates_status.cget("text").lower()
        assert app.update_notice.winfo_manager() == ""
        assert app._update_checking is False

        # Turning the switch off hides the notice, clears the state and saves the choice.
        update_results.append(UpdateCheck(ok=True, current="2.2.0", latest=newer_entry, update=newer_entry))
        sp._on_updates_check_now()
        pump_update()
        assert app.update_notice.winfo_manager() == "grid"
        sp.updates_var.set(False)
        sp._on_updates_toggle()
        app.update()
        assert app._updates_enabled is False
        assert load_prefs().check_updates is False
        assert app.update_check is None
        assert app.update_notice.winfo_manager() == ""
        assert "off" in sp.updates_status.cget("text").lower()
        prefs_data = json.loads((smoke_root / "ui" / "preferences.json").read_text(encoding="utf-8"))
        assert prefs_data.get("check_updates") is False
        assert update_calls == ["check"] * 6

        # A check that is still in flight when the switch goes off is discarded.
        started = threading.Event()
        release = threading.Event()

        def slow_update_check(*args, **kwargs):
            update_calls.append("check")
            started.set()
            release.wait(3.0)
            return UpdateCheck(ok=True, current="2.2.0", latest=newer_entry, update=newer_entry)

        ui_module.check_for_update = slow_update_check
        sp.updates_var.set(True)
        sp._on_updates_toggle()
        deadline = time.time() + 5.0
        while not started.is_set() and time.time() < deadline:
            app.update()
            time.sleep(0.02)
        assert started.is_set() and app._update_checking is True
        assert "checking" in sp.updates_status.cget("text").lower()
        sp.updates_var.set(False)
        sp._on_updates_toggle()
        app.update()
        assert app._updates_enabled is False
        assert app._update_checking is False
        assert "off" in sp.updates_status.cget("text").lower()
        release.set()
        for _ in range(20):
            app.update()
            time.sleep(0.03)
        assert app.update_check is None
        assert app._update_checking is False
        assert app.update_notice.winfo_manager() == ""
        assert "off" in sp.updates_status.cget("text").lower()
        assert load_prefs().check_updates is False
        assert update_calls == ["check"] * 7
        print("PASS Update check is off by default, runs on demand, shows and dismisses a newer-release notice, drops a cancelled check, and saves the switch")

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
        tools_collections_module.filedialog.asksaveasfilename = original_tools_save
        tools_collections_module.filedialog.askopenfilename = original_tools_open
        tools_health_module.messagebox.askyesno = original_tools_ask
        info_panels_module.messagebox.askokcancel = original_ext_ask
        ui_module.check_for_update = original_update_check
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
    real_window_check()
    print("UI_SMOKE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
