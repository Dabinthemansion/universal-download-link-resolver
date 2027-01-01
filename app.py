"""Entry point for Universal Download Link Resolver."""

from __future__ import annotations

import json
import os
import platform
import sys
from pathlib import Path

from vikingfile_resolver import __app_name__, __version__


def _run_self_test(output_path: str) -> int:
    """Check that the bundled runtime has its required pieces.

    Used mainly to verify the frozen executable. Writes a small JSON report and
    returns 0 when every check passes.
    """
    report: dict[str, object] = {
        "app": __app_name__,
        "version": __version__,
        "python": platform.python_version(),
        "frozen": bool(getattr(sys, "frozen", False)),
        "checks": {},
    }
    checks: dict[str, dict[str, object]] = {}

    def record(name: str, function) -> None:
        try:
            checks[name] = {"ok": bool(function())}
        except Exception as exc:  # A report is more useful than a traceback here.
            checks[name] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def cryptography_check() -> bool:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        key = os.urandom(32)
        nonce = os.urandom(12)
        sealed = AESGCM(key).encrypt(nonce, b"vikingfile-resolver", None)
        return AESGCM(key).decrypt(nonce, sealed, None) == b"vikingfile-resolver"

    def sqlite_check() -> bool:
        import sqlite3

        connection = sqlite3.connect(":memory:")
        try:
            connection.execute("CREATE TABLE t (x INTEGER)")
            connection.execute("INSERT INTO t VALUES (1)")
            return connection.execute("SELECT x FROM t").fetchone()[0] == 1
        finally:
            connection.close()

    def ui_library_check() -> bool:
        import customtkinter

        return bool(customtkinter.__version__)

    def resolver_check() -> bool:
        from vikingfile_resolver.browser_sessions import (
            BROWSER_ORDER,
            _normalize_browser_choice,
        )
        from vikingfile_resolver.resolver import detect_signed_expiry, normalize_url

        return (
            normalize_url("vikingfile.com/f/abc") == "https://vikingfile.com/f/abc"
            and _normalize_browser_choice("auto") == "Auto"
            and "Zen Browser" in BROWSER_ORDER
            and _normalize_browser_choice("Zen Browser") == "Zen Browser"
            and detect_signed_expiry("https://example.test/f?Expires=4102444800") is not None
        )

    def providers_check() -> bool:
        from vikingfile_resolver.providers import detect_provider, provider_ids

        samples = {
            "https://vikingfile.com/f/AbCdEfGhIj": "vikingfile",
            "https://pixeldrain.com/u/AbCdEf12": "pixeldrain",
            "https://gofile.io/d/AbCdEf12": "gofile",
            "https://www.mediafire.com/file/abcdef123456/demo.zip/file": "mediafire",
            "https://drive.google.com/file/d/AbCdEfGhIjKlMnOp/view": "google_drive",
            "https://www.dropbox.com/s/abcdef/demo.zip?dl=0": "dropbox",
            "https://1drv.ms/u/s!AbCdEf": "onedrive",
            "https://mega.nz/file/AbCdEfGh#AbCdEfGhIjKlMnOpQrStUvWxYz0123456789AbCdEfG": "mega",
            "https://datanodes.to/r15jehizbocm/VikingQuest%20Setup.exe": "datanodes",
            "https://filekeeper.net/abcd1234/File.pdf": "filekeeper",
            "https://bzzhr.co/abcd1234efgh": "bzzhr",
        }
        expected_order = (
            "vikingfile",
            "pixeldrain",
            "gofile",
            "mediafire",
            "google_drive",
            "dropbox",
            "onedrive",
            "mega",
            "datanodes",
            "filekeeper",
            "bzzhr",
        )
        if provider_ids() != expected_order:
            return False
        for url, expected in samples.items():
            provider = detect_provider(url)
            if provider is None or provider.id != expected:
                return False
        # The extension loader must be bundled. A disabled load changes nothing.
        from vikingfile_resolver.provider_loader import load_extensions

        report = load_extensions(enabled=False)
        return report.enabled is False and not report.loaded and provider_ids() == expected_order

    def browser_launch_check() -> bool:
        from vikingfile_resolver.browser_launch import BrowserOpenError, open_in_browser

        opened: list[str] = []
        url = "https://vikingfile.com/f/abc"
        open_in_browser(url, startfile=opened.append)
        try:
            open_in_browser("file:///C:/Windows/win.ini", startfile=opened.append)
        except BrowserOpenError:
            pass
        else:
            return False
        return opened == [url]

    def benchmark_check() -> bool:
        import hashlib
        import tempfile
        import urllib.request

        from vikingfile_resolver import (
            benchmark,
            benchmark_panel,
            benchmark_server,
            benchmark_store,
        )
        from vikingfile_resolver.download_managers import (
            ManagerError,
            get_manager,
            manager_ids,
            parse_header_input,
            sanitize_headers,
        )

        if not hasattr(benchmark_panel, "BenchmarkPanel"):
            return False
        if manager_ids() != (
            "fdm",
            "idm",
            "aria2",
            "jdownloader",
            "motrix",
            "rayburst",
            "abdm",
            "gopeed",
            "brisk",
            "plexo",
            "xdm",
            "aria2next",
            "varia",
            "surge",
            "cyberdrop",
            "downthemall",
        ):
            return False
        capabilities = {mid: get_manager(mid).capabilities for mid in manager_ids()}
        if not (capabilities["fdm"].handoff and not capabilities["fdm"].benchmark):
            return False
        if not all(
            capabilities[mid].benchmark
            for mid in ("idm", "aria2", "jdownloader", "motrix", "gopeed", "xdm", "aria2next")
        ):
            return False
        if not all(
            capabilities[mid].handoff and not capabilities[mid].benchmark
            for mid in ("rayburst", "abdm", "brisk", "plexo", "varia", "surge", "cyberdrop")
        ):
            return False
        if not (
            capabilities["aria2"].resume
            and capabilities["motrix"].resume
            and capabilities["aria2next"].resume
        ):
            return False
        if capabilities["downthemall"].handoff or capabilities["downthemall"].benchmark:
            return False
        try:
            sanitize_headers((("Cookie", "session=1"),))
        except ManagerError:
            pass
        else:
            return False
        if parse_header_input("Referer: https://example.test/") != (
            ("Referer", "https://example.test/"),
        ):
            return False
        config = benchmark.validate_config(
            benchmark.BenchmarkConfig(
                manager_ids=("aria2", "motrix"),
                size_bytes=65536,
                throttle_bps=0,
                connections=2,
                repeats=2,
            )
        )
        if config.manager_ids != ("aria2", "motrix"):
            return False
        if len(benchmark.CSV_COLUMNS) != 35 or benchmark_store.HISTORY_LIMIT != 30:
            return False
        with tempfile.TemporaryDirectory(prefix="ulr-selftest-") as temp:
            source = Path(temp) / "test.bin"
            size = 128 * 1024
            digest = benchmark_server.generate_test_file(source, size)
            with benchmark_server.BenchmarkServer(
                source,
                filename="ulr-selftest.bin",
                sha256=digest,
                size_bytes=size,
                throttle_bps=0,
                max_connections=2,
            ) as server:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(server.url, timeout=5) as response:
                    body = response.read()
                if len(body) != size or hashlib.sha256(body).hexdigest() != digest:
                    return False
                request = urllib.request.Request(
                    server.url, headers={"Range": "bytes=0-1023"}
                )
                with opener.open(request, timeout=5) as response:
                    partial = response.read()
                    status = response.status
                if status != 206 or len(partial) != 1024:
                    return False
        return True

    def queue_check() -> bool:
        import tempfile

        from vikingfile_resolver import queue_drivers, queue_engine, queue_models, queue_panel, queue_store
        from vikingfile_resolver.download_managers import manager_ids
        from vikingfile_resolver.queue_engine import classify_error
        from vikingfile_resolver.queue_models import QueueItem, QueueSettings, cleanup_partial_files, unique_output_path
        from vikingfile_resolver.queue_store import QueueStore

        if not hasattr(queue_panel, "QueuePanel") or not hasattr(queue_drivers, "create_queue_driver"):
            return False
        if manager_ids() != (
            "fdm",
            "idm",
            "aria2",
            "jdownloader",
            "motrix",
            "rayburst",
            "abdm",
            "gopeed",
            "brisk",
            "plexo",
            "xdm",
            "aria2next",
            "varia",
            "surge",
            "cyberdrop",
            "downthemall",
        ):
            return False
        if classify_error("aria2c exited with code 6. network problem")[:2] != ("temporary", True):
            return False
        if classify_error("HTTP 403 Forbidden: signed URL expired")[0] != "expired":
            return False
        if not hasattr(queue_engine, "DownloadQueue") or not hasattr(queue_store, "QueueStore"):
            return False
        with tempfile.TemporaryDirectory(prefix="ulr-queue-selftest-") as temp:
            root = Path(temp)
            downloads = root / "downloads"
            downloads.mkdir()
            store = QueueStore(root / "queue")
            settings = store.save_settings({"download_dir": str(downloads), "theme": "dark"})
            if isinstance(settings, QueueSettings) is False:
                return False
            if settings.download_dir != str(downloads) or settings.theme != "dark":
                return False
            existing = downloads / "demo.bin"
            existing.write_bytes(b"keep")
            unique, name, renamed = unique_output_path(downloads, "demo.bin")
            if not renamed or name != "demo (1).bin" or unique.exists():
                return False
            part = Path(str(existing) + ".part")
            part.write_bytes(b"p")
            cleanup_partial_files(existing, remove_target=True)
            if existing.exists() or part.exists():
                return False
            item = QueueItem(
                id="selftest",
                name="demo",
                filename="demo.bin",
                original_url="https://example.test/demo.bin",
                resolved_url="https://example.test/demo.bin",
                provider="Test",
                host="example.test",
                manager_id="aria2",
                size_bytes=4,
                status="Completed",
                needs_resolve=False,
            )
            store.save_state([item])
            loaded = store.load_state()
            if len(loaded) != 1 or loaded[0].id != "selftest" or loaded[0].status != "Completed":
                return False
            if not queue_models.QUEUE_STATUSES or len(queue_models.PRIORITY_ORDER) != 3:
                return False
        return True

    def updates_check() -> bool:
        from vikingfile_resolver import updates

        expected_url = (
            "https://api.github.com/repos/Dabinthemansion/"
            "universal-download-link-resolver/releases?per_page=20"
        )
        if updates.RELEASES_API_URL != expected_url:
            return False
        older = updates.parse_version("v2.2.0-pre.3")
        base = updates.parse_version("2.2.0")
        newer = updates.parse_version("v2.3.0-pre.1")
        if older is None or base is None or newer is None:
            return False
        if not (older < base < newer):
            return False
        if updates.parse_version("v2.2.0-rc.1+build.5") is None:
            return False
        if updates.parse_version("not-a-version") is not None:
            return False
        # The release picker and URL check run on a sample reply, with no network call.
        result = updates.evaluate_payload(
            [
                {
                    "tag_name": "v2.3.0-pre.1",
                    "name": "Universal Download Link Resolver v2.3.0-pre.1",
                    "html_url": "",
                    "prerelease": True,
                },
                {"tag_name": "v2.2.0-pre.3", "name": "", "prerelease": True},
                {"tag_name": "not-a-version"},
                {"tag_name": "v9.9.9", "draft": True, "html_url": "https://evil.test/x"},
            ],
            base,
        )
        if not result.ok or result.update is None or result.update.tag != "v2.3.0-pre.1":
            return False
        if (result.latest is None or result.latest.version != newer):
            return False
        expected_page = (
            "https://github.com/Dabinthemansion/universal-download-link-resolver/"
            "releases/tag/v2.3.0-pre.1"
        )
        return result.update.html_url == expected_page

    record("cryptography_aesgcm", cryptography_check)
    record("sqlite3", sqlite_check)
    record("customtkinter", ui_library_check)
    record("resolver_basics", resolver_check)
    record("providers", providers_check)
    record("browser_launch", browser_launch_check)
    record("benchmark", benchmark_check)
    record("queue", queue_check)
    record("updates", updates_check)
    report["checks"] = checks
    ok = all(bool(item.get("ok")) for item in checks.values())
    report["ok"] = ok
    Path(output_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0 if ok else 1


def _run_resolve_cli(url: str, output_path: str) -> int:
    """Resolve one link without opening the window or reading browser cookies.

    Provider API tokens from environment variables are used when configured.
    """
    from vikingfile_resolver.models import ResolverError
    from vikingfile_resolver.provider_loader import load_extensions
    from vikingfile_resolver.resolver import Resolver
    from vikingfile_resolver.theme import load_prefs

    # Use the same opt-in provider extensions as the window.
    load_extensions(enabled=bool(load_prefs().load_extensions))
    try:
        result = Resolver().resolve(url)
        payload: dict[str, object] = {
            "ok": True,
            "provider": result.provider_name,
            "host": result.host,
            "state": result.state.value,
            "kind": result.kind.value,
            "download_status": result.download_status,
            "status": result.status_text,
            "filename": result.filename,
            "size": result.size_display,
            "content_type": result.content_type,
            "final_url": result.final_url,
            "redirects": len(result.redirects),
            "message": result.message,
            "hint": result.hint,
            "notes": result.notes,
        }
        if result.folder is not None:
            payload["folder"] = {
                "name": result.folder.name,
                "skipped": result.folder.skipped,
                "truncated": result.folder.truncated,
                "files": [
                    {
                        "name": entry.display_path,
                        "size_bytes": entry.size_bytes,
                        "url": entry.url,
                        "direct": entry.direct,
                    }
                    for entry in result.folder.entries
                ],
            }
    except ResolverError as exc:
        payload = {
            "ok": False,
            "code": exc.code,
            "error": exc.message,
            "hint": exc.hint,
        }
    Path(output_path).write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--self-test":
        raise SystemExit(_run_self_test(sys.argv[2]))
    if len(sys.argv) >= 4 and sys.argv[1] == "--resolve":
        raise SystemExit(_run_resolve_cli(sys.argv[2], sys.argv[3]))
    if len(sys.argv) >= 2 and sys.argv[1] in ("--install", "--uninstall", "--apply-request"):
        from vikingfile_resolver import installer

        raise SystemExit(installer.run_command(sys.argv[1:]))
    from vikingfile_resolver.ui import run

    raise SystemExit(run())
