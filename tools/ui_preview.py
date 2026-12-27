"""Developer helper: open the app against a local demo server and save screenshots.

This script is not bundled into the app. It needs Pillow (see requirements-dev.txt).

Usage:
    python tools/ui_preview.py --out-dir C:/temp/shots [--live]
"""

from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageGrab  # noqa: E402

from vikingfile_resolver.benchmark_server import BenchmarkServer, generate_test_file  # noqa: E402
from vikingfile_resolver.download_managers.aria2 import find_aria2_executable  # noqa: E402
from vikingfile_resolver.models import ContentKind, ResolveResult, ResolveState  # noqa: E402
from vikingfile_resolver.queue_models import format_size  # noqa: E402
from vikingfile_resolver.queue_store import QueueStore  # noqa: E402
from vikingfile_resolver.theme import LOOK_ORDER  # noqa: E402
from vikingfile_resolver.ui import App  # noqa: E402

DEMO_SIZE = 842_137_600
DEMO_PATH = "/downloads/VikingQuest%20Setup.exe"
DEMO_PAGE = """<!doctype html>
<html><head><title>Demo Setup.exe</title></head><body>
<div id="file-information"><h2 id="filename">Demo Setup.exe</h2><p id="size">12.5 MB</p></div>
<div id="captcha-download"><div id="captcha"></div></div>
<a id="download-link" class="button hidden">Generating download link</a>
</body></html>
"""


class DemoHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/demo":
            self._redirect("/demo-hop", 302)
        elif path == "/demo-hop":
            self._redirect(DEMO_PATH, 301)
        elif path == DEMO_PATH:
            self.send_response(206)
            self.send_header("Content-Type", "application/vnd.microsoft.portable-executable")
            self.send_header("Content-Disposition", 'attachment; filename="VikingQuest Setup.exe"')
            self.send_header("Content-Range", f"bytes 0-0/{DEMO_SIZE}")
            self.send_header("Content-Length", "1")
            self.end_headers()
            self.wfile.write(b"M")
        elif path == "/demo-page":
            data = DEMO_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def _redirect(self, location: str, code: int) -> None:
        self.send_response(code)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


_WIN32_API: tuple[object, object] | None = None


def _win32_api() -> tuple[object, object] | None:
    """Declare the Win32 calls used by PrintWindow once and return (user32, gdi32)."""
    global _WIN32_API
    if _WIN32_API is not None:
        return _WIN32_API
    try:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
    except AttributeError:
        return None
    user32.GetWindowDC.restype = wintypes.HDC
    user32.GetWindowDC.argtypes = [wintypes.HWND]
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.GetDIBits.argtypes = [
        wintypes.HDC,
        wintypes.HBITMAP,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.UINT,
    ]
    _WIN32_API = (user32, gdi32)
    return _WIN32_API


def _print_window(hwnd: int, width: int, height: int) -> Image.Image | None:
    """Copy the window's own pixels with PrintWindow, so overlays stay out."""
    api = _win32_api()
    if api is None:
        return None
    user32, gdi32 = api
    hwnd_dc = user32.GetWindowDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bitmap = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
    old = gdi32.SelectObject(mem_dc, bitmap)
    ok = user32.PrintWindow(hwnd, mem_dc, 2)
    header = _BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    header.biWidth = width
    header.biHeight = -height
    header.biPlanes = 1
    header.biBitCount = 32
    header.biCompression = 0
    buffer = ctypes.create_string_buffer(width * height * 4)
    lines = gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer, ctypes.byref(header), 0)
    gdi32.SelectObject(mem_dc, old)
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(mem_dc)
    user32.ReleaseDC(hwnd, hwnd_dc)
    if not ok or lines != height:
        return None
    image = Image.frombuffer("RGB", (width, height), buffer.raw, "raw", "BGRX", 0, 1).copy()
    if all(low == high for low, high in image.getextrema()):
        return None
    return image


def grab_window(app: App, out_path: Path, *, label: str) -> None:
    app.lift()
    app.attributes("-topmost", True)
    app.update()
    time.sleep(0.2)
    app.update()
    x, y = app.winfo_rootx(), app.winfo_rooty()
    w, h = app.winfo_width(), app.winfo_height()
    # Prefer the window's own pixels: PrintWindow ignores anything that overlaps
    # the app on screen, such as the Start menu or a notification. Fall back to
    # a screen grab when PrintWindow is unavailable or returns a blank image.
    image = _print_window(app.winfo_id(), w, h)
    if image is None:
        image = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(out_path)
    app.attributes("-topmost", False)
    print(f"saved {out_path} ({image.width}x{image.height}) {label}")


def capture(app: App, url: str, out_path: Path) -> None:
    app._show_tab("resolver", focus_entry=False)
    app.update()
    app.url_var.set(url)
    app._start_resolve()
    deadline = time.time() + 25
    while app._resolving and time.time() < deadline:
        app.update()
        time.sleep(0.03)
    for _ in range(20):
        app.update()
        time.sleep(0.03)
    result = app._result
    state = result.state.value if result else "error"
    filename = result.filename if result else "-"
    grab_window(app, out_path, label=f"state={state} filename={filename!r}")


def _relative_y(panel, widget) -> float:
    value = 0.0
    current = widget
    while current is not panel and current is not None:
        value += float(current.winfo_y())
        current = current.master
    return value


def scroll_panel_to(app: App, panel, widget, *, offset: int = 0) -> None:
    app.update_idletasks()
    total = max(1.0, float(panel.winfo_height()))
    canvas_height = max(1.0, float(panel._parent_canvas.winfo_height()))
    y = max(0.0, min(max(0.0, total - canvas_height), _relative_y(panel, widget) + offset))
    panel._parent_canvas.yview_moveto(y / total)
    app.update()
    app.update_idletasks()


def capture_benchmark(app: App, out_dir: Path) -> None:
    app._show_tab("benchmark", focus_entry=False)
    app.update()
    panel = app.benchmark_panel
    panel._parent_canvas.yview_moveto(0.0)
    app.update()
    grab_window(app, out_dir / "benchmark-settings.png", label="benchmark control and live trace")
    scroll_panel_to(app, panel, panel.managers_note, offset=-88)
    grab_window(app, out_dir / "benchmark-managers.png", label="benchmark managers and handoff")
    scroll_panel_to(app, panel, panel.handoff_link_label, offset=-88)
    grab_window(app, out_dir / "benchmark-handoff.png", label="send resolved link card")
    scroll_panel_to(app, panel, panel.details_box, offset=-132)
    grab_window(app, out_dir / "benchmark-details.png", label="detailed results")
    if not panel._can_benchmark.get("aria2"):
        scroll_panel_to(app, panel, panel.fastest_banner, offset=-76)
        grab_window(app, out_dir / "benchmark.png", label="benchmark tab (aria2c not detected)")
        return
    for manager_id, variable in panel.manager_vars.items():
        variable.set(manager_id == "aria2" and panel._can_benchmark.get(manager_id, False))
    panel.size_var.set("4 MiB")
    panel.throttle_var.set("2 MiB/s")
    panel.connections_var.set("2")
    panel.repeats_var.set("2")
    panel.delete_var.set(True)
    panel._save_settings_from_ui()
    scroll_panel_to(app, panel, panel.size_menu, offset=-70)
    panel._start_benchmark()
    deadline = time.time() + 25
    while time.time() < deadline:
        app.update()
        time.sleep(0.025)
        active = panel._graph_active
        if panel._running and active is not None:
            points = active.get("points")
            if (
                isinstance(points, list)
                and len(points) >= 10
                and points[-1][0] >= 1.25
                and any(speed > 0.1 for _elapsed, speed in points)
            ):
                break
    scroll_panel_to(app, panel, panel.graph_canvas, offset=-82)
    grab_window(app, out_dir / "benchmark-live.png", label="benchmark running (live graph)")
    deadline = time.time() + 60
    while panel._running and time.time() < deadline:
        app.update()
        time.sleep(0.03)
    for _ in range(20):
        app.update()
        time.sleep(0.025)
    panel._save_settings_from_ui()
    scroll_panel_to(app, panel, panel.fastest_banner, offset=-76)
    grab_window(
        app,
        out_dir / "benchmark.png",
        label=f"benchmark finished fastest={panel._session.fastest_ids if panel._session else None}",
    )


def neutral_preview_root() -> Path:
    """Make a temporary preview folder whose path has no user name."""
    for base in (
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Temp",
        Path(os.environ.get("ProgramData", r"C:\ProgramData")),
    ):
        try:
            base.mkdir(parents=True, exist_ok=True)
            return Path(tempfile.mkdtemp(prefix="vfr_preview_", dir=str(base)))
        except OSError:
            continue
    raise RuntimeError(
        "No writable neutral temporary folder was found for the preview. "
        "Check write access to %SystemRoot%\\Temp or %ProgramData%."
    )


SETTLED_MIN_SPEED = 0.05  # MiB/s; below this the Overview shows no live transfer
SETTLED_MAX_SPEED = 1.5  # MiB/s; the local preview transfers stay well below this


def _overview_speed(app: App) -> float:
    view = app.overview_panel._view()
    if view is None:
        return 0.0
    return float(getattr(view, "overall_speed_mib_s", 0.0) or 0.0)


def _wait_for_transfer(app: App, *, timeout: float = 25.0) -> bool:
    """Wait for a settled live speed and drop one-off speed spikes from the chart."""
    panel = app.overview_panel
    deadline = time.time() + timeout
    settled = 0
    while time.time() < deadline:
        app.update()
        speed = _overview_speed(app)
        if SETTLED_MIN_SPEED <= speed <= SETTLED_MAX_SPEED:
            settled += 1
        else:
            settled = 0
        if settled >= 3:
            # A start-of-item burst is not real throughput. It would stretch the
            # chart scale for every later look, so keep only settled samples.
            panel._samples = [sample for sample in panel._samples if sample[1] <= SETTLED_MAX_SPEED]
            panel._refresh(force=True)
            app.update()
            if SETTLED_MIN_SPEED <= _overview_speed(app) <= SETTLED_MAX_SPEED:
                return True
            settled = 0
        time.sleep(0.3)
    return False


def capture_looks(app: App, out_dir: Path, *, label: str, wait: bool = True) -> None:
    """Save one Overview screenshot for each liquid-glass look."""
    app._show_tab("overview", focus_entry=False)
    app.update()
    for look in LOOK_ORDER:
        app.set_look(look)
        app.update()
        if wait:
            _wait_for_transfer(app)
        grab_window(app, out_dir / f"look-{look}.png", label=f"look {look} overview {label}")


def capture_queue(app: App, out_dir: Path, preview_root: Path) -> None:
    app._show_tab("queue", focus_entry=False)
    app.update()
    panel = app.queue_panel
    downloads = preview_root / "downloads"
    panel.engine.update_settings(
        {
            "download_dir": str(downloads),
            "max_simultaneous": 1,
            "max_per_host": 1,
            "connections_per_download": 2,
            "mode": "parallel",
            "theme": "light",
            "organize_by_provider": False,
        }
    )
    panel._sync_manual_paths()
    panel._refresh_managers_ui()
    if not panel._manager_available.get("aria2"):
        panel._parent_canvas.yview_moveto(0.0)
        panel.poll(force=True)
        grab_window(app, out_dir / "queue-light.png", label="queue tab (aria2c not detected)")
        panel._toggle_theme()
        panel.poll(force=True)
        grab_window(app, out_dir / "queue-dark.png", label="queue tab dark (aria2c not detected)")
        return

    size = 8 * 1024 * 1024
    fixture = preview_root / "queue-fixture.bin"
    digest = generate_test_file(fixture, size)
    server = BenchmarkServer(
        fixture,
        filename="Design Archive.zip",
        sha256=digest,
        size_bytes=size,
        throttle_bps=1_200_000,
        max_connections=2,
    ).start()
    try:
        def make_result(url: str, name: str, item_size: int) -> ResolveResult:
            return ResolveResult(
                input_url=url,
                final_url=url,
                status=200,
                reason="OK",
                kind=ContentKind.FILE,
                state=ResolveState.READY,
                filename=name,
                size_bytes=item_size,
                size_display=format_size(item_size),
                provider_name="Local demo host",
                host="127.0.0.1",
                message="Direct file link ready.",
            )

        # Each item needs its own URL so the duplicate check accepts all of them.
        first = panel.engine.add_resolved(
            make_result(f"{server.url}?item=1", "Design Archive.zip", size), manager_id="aria2", priority="High"
        )
        panel.engine.add_resolved(
            make_result(f"{server.url}?item=2", "Project Assets.zip", size), manager_id="aria2", priority="Normal"
        )
        panel.engine.add_resolved(
            make_result(f"{server.url}?item=3", "Photo Backup.zip", size), manager_id="aria2", priority="Low"
        )
        deadline = time.time() + 12
        while time.time() < deadline:
            app.update()
            time.sleep(0.04)
            current = panel.engine.get_item(first.id)
            if current and current.status == "Downloading" and current.downloaded_bytes >= size * 0.3:
                break
        panel.poll(force=True)
        scroll_panel_to(app, panel, panel.rows_frame, offset=-98)
        app.update()
        grab_window(app, out_dir / "queue-light.png", label="queue tab live light")
        panel._parent_canvas.yview_moveto(0.0)
        panel._toggle_theme()
        app.update()
        panel.poll(force=True)
        grab_window(app, out_dir / "queue-dark-add.png", label="queue tab dark add controls")
        scroll_panel_to(app, panel, panel.rows_frame, offset=-98)
        app.update()
        grab_window(app, out_dir / "queue-dark.png", label="queue tab live dark")
        look_size = 32 * 1024 * 1024
        look_fixture = preview_root / "looks-fixture.bin"
        look_digest = generate_test_file(look_fixture, look_size)
        look_server = BenchmarkServer(
            look_fixture,
            filename="Photo Library.zip",
            sha256=look_digest,
            size_bytes=look_size,
            throttle_bps=600_000,
            max_connections=2,
        ).start()
        try:
            # A low-priority fourth item keeps one real transfer live while the
            # looks rebuild the shell, so each look screenshot shows live speed.
            panel.engine.add_resolved(
                make_result(look_server.url, "Photo Library.zip", look_size),
                manager_id="aria2",
                priority="Low",
            )
            capture_looks(app, out_dir, label="live")
        finally:
            look_server.close()
        try:
            panel.engine.pause_all()
        except Exception:
            pass
    finally:
        server.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    preview_root = neutral_preview_root()
    downloads = preview_root / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    os.environ["VIKINGFILE_RESOLVER_LOG_DIR"] = str(preview_root / "logs")
    os.environ["VIKINGFILE_RESOLVER_BENCHMARK_DIR"] = str(preview_root / "benchmark")
    os.environ["VIKINGFILE_RESOLVER_QUEUE_DIR"] = str(preview_root / "queue")
    os.environ["VIKINGFILE_RESOLVER_UI_DIR"] = str(preview_root / "ui")
    os.environ["VIKINGFILE_RESOLVER_EXTENSIONS_DIR"] = str(preview_root / "extensions")
    # Save the neutral capture folder first so the Link Resolver and Queue
    # pages never show the real user profile path.
    QueueStore(preview_root / "queue").save_settings({"download_dir": str(downloads)})

    server = ThreadingHTTPServer(("127.0.0.1", 0), DemoHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    app = App()
    app.update()
    try:
        app._show_tab("overview", focus_entry=False)
        app.update()
        grab_window(app, out_dir / "overview-light.png", label="overview empty light")
        for key, name in (
            ("settings", "settings-light.png"),
            ("managers", "managers-light.png"),
            ("hosts", "hosts-light.png"),
            ("history", "history-light.png"),
        ):
            app._show_tab(key, focus_entry=False)
            app.update()
            grab_window(app, out_dir / name, label=f"{key} light")
        capture(app, f"http://127.0.0.1:{server.server_address[1]}/demo", out_dir / "ready.png")
        capture_benchmark(app, out_dir)
        capture_queue(app, out_dir, preview_root)
        if not (out_dir / "look-ember.png").exists():
            capture_looks(app, out_dir, label="idle", wait=False)
        # The look captures leave the window in the last look; return to Classic
        # light so the optional live capture and the theme passes start clean.
        app.set_look("classic")
        app.set_theme("light")
        app.update()
        if args.live:
            app._show_tab("resolver", focus_entry=False)
            capture(app, "https://vikingfile.com/f/0NIvZlfmqX", out_dir / "live-page.png")
        # Dark theme and accent passes for visual review.
        app.set_accent("ember")
        app.set_theme("dark")
        app.update()
        app._show_tab("overview", focus_entry=False)
        app.update()
        grab_window(app, out_dir / "overview-dark.png", label="overview dark")
        app._show_tab("resolver", focus_entry=False)
        app.update()
        grab_window(app, out_dir / "resolver-dark.png", label="resolver dark")
        app._show_tab("benchmark", focus_entry=False)
        app.update()
        app.benchmark_panel._parent_canvas.yview_moveto(0.0)
        app.update()
        grab_window(app, out_dir / "benchmark-dark.png", label="benchmark dark")
        app._show_tab("settings", focus_entry=False)
        app.set_accent("tide")
        app.update()
        grab_window(app, out_dir / "settings-tide-dark.png", label="settings tide dark")
    finally:
        app._on_close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        shutil.rmtree(preview_root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
