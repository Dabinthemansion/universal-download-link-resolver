"""Independent tests for each download-manager adapter and shared safety rules.

No installed manager is needed. External programs are stubbed or replaced by
temporary files, so each manager class is tested on its own. Live aria2c
benchmark tests live in tests/test_benchmark.py.
"""

from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from vikingfile_resolver.download_managers import (
    BenchmarkDriver,
    DownloadTask,
    HandoffResult,
    ManagerError,
    get_manager,
    get_manager_info,
    list_manager_info,
    manager_display_name,
    manager_ids,
    parse_header_input,
    sanitize_error_text,
    sanitize_filename,
    sanitize_headers,
    send_with_manager,
    validate_download_url,
)
from vikingfile_resolver.download_managers import abdm as abdm_module
from vikingfile_resolver.download_managers import aria2 as aria2_module
from vikingfile_resolver.download_managers import aria2next as aria2next_module
from vikingfile_resolver.download_managers import brisk as brisk_module
from vikingfile_resolver.download_managers import cyberdrop as cyberdrop_module
from vikingfile_resolver.download_managers import downthemall as dta_module
from vikingfile_resolver.download_managers import fdm as fdm_module
from vikingfile_resolver.download_managers import gopeed as gopeed_module
from vikingfile_resolver.download_managers import idm as idm_module
from vikingfile_resolver.download_managers import jdownloader as jd_module
from vikingfile_resolver.download_managers import motrix as motrix_module
from vikingfile_resolver.download_managers import plexo as plexo_module
from vikingfile_resolver.download_managers import rayburst as rayburst_module
from vikingfile_resolver.download_managers import surge as surge_module
from vikingfile_resolver.download_managers import varia as varia_module
from vikingfile_resolver.download_managers import xdm as xdm_module
from vikingfile_resolver.download_managers.abdm import AbdmManager, build_abdm_command
from vikingfile_resolver.download_managers.aria2next import Aria2NextManager, find_aria2_next_executable
from vikingfile_resolver.download_managers.brisk import BriskManager, find_brisk_executable
from vikingfile_resolver.download_managers.cyberdrop import CyberdropManager, build_cyberdrop_command, find_cyberdrop_executable
from vikingfile_resolver.download_managers.downthemall import DownThemAllManager
from vikingfile_resolver.download_managers.gopeed import GopeedManager, build_gopeed_command, find_gopeed_executable
from vikingfile_resolver.download_managers.plexo import PlexoManager, find_plexo_executable
from vikingfile_resolver.download_managers.rayburst import RayburstManager, find_rayburst_executable
from vikingfile_resolver.download_managers.surge import SurgeManager, build_surge_command, find_surge_executable
from vikingfile_resolver.download_managers.varia import VariaManager, build_varia_uri, find_varia_executable
from vikingfile_resolver.download_managers.xdm import XdmManager, build_xdm_command, find_xdm_executable
from vikingfile_resolver.download_managers.aria2 import (
    Aria2Manager,
    build_aria2_command,
    find_aria2_executable,
)
from vikingfile_resolver.download_managers.base import (
    PROVIDER_ENV_NAMES,
    ManagerInfo,
    ProcessBenchmarkDriver,
    manager_environment,
    measure_downloaded_bytes,
)
from vikingfile_resolver.download_managers.fdm import FdmManager
from vikingfile_resolver.download_managers.idm import (
    IdmManager,
    build_idm_command,
    find_idm_executable,
)
from vikingfile_resolver.download_managers.jdownloader import (
    JDownloaderManager,
    build_crawljob_text,
    build_jdownloader_cli_command,
    find_jdownloader_executable,
    folderwatch_dir,
    write_crawljob,
)
from vikingfile_resolver.download_managers.motrix import (
    MotrixManager,
    _script_from_cli_package,
    _script_from_cmd_shim,
    build_motrix_invocation,
    find_motrix_cli,
    find_motrix_desktop,
    parse_motrix_task_id,
)
from vikingfile_resolver.queue_drivers import (
    Aria2QueueDriver,
    HandoffQueueDriver,
    JDownloaderQueueDriver,
    XdmQueueDriver,
    create_queue_driver,
)


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    return path


class BaseAndRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-managers-")
        self.root = Path(self._temp.name)
        self.empty = self.root / "empty"
        self.empty.mkdir()
        self.env = {
            "ProgramFiles": str(self.empty),
            "ProgramFiles(x86)": str(self.empty),
            "LOCALAPPDATA": str(self.empty),
            "APPDATA": str(self.empty),
            "PATH": str(self.empty),
        }

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_registry_order_and_lookup(self) -> None:
        expected_ids = (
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
        )
        self.assertEqual(manager_ids(), expected_ids)
        self.assertIsInstance(get_manager("fdm"), FdmManager)
        self.assertIsInstance(get_manager("idm"), IdmManager)
        self.assertIsInstance(get_manager("aria2"), Aria2Manager)
        self.assertIsInstance(get_manager("jdownloader"), JDownloaderManager)
        self.assertIsInstance(get_manager("motrix"), MotrixManager)
        for manager_id in expected_ids[5:]:
            self.assertEqual(get_manager(manager_id).id, manager_id)
        with self.assertRaises(ManagerError) as caught:
            get_manager("unknown-manager")
        self.assertEqual(caught.exception.code, "unknown_manager")

    def test_capabilities_match_documented_interfaces(self) -> None:
        fdm = get_manager("fdm").capabilities
        self.assertTrue(fdm.handoff)
        self.assertFalse(fdm.benchmark)
        self.assertFalse(fdm.headers)
        idm = get_manager("idm").capabilities
        self.assertTrue(idm.benchmark)
        self.assertFalse(idm.resume)
        self.assertFalse(idm.headers)
        self.assertFalse(idm.connections)
        self.assertTrue(idm.live_verified)
        self.assertTrue(fdm.live_verified)
        self.assertEqual(manager_display_name("idm"), "Internet Download Manager")
        self.assertEqual(manager_display_name("aria2"), "aria2c")
        self.assertEqual(manager_display_name("unknown"), "unknown")
        aria2 = get_manager("aria2").capabilities
        self.assertTrue(aria2.benchmark and aria2.resume and aria2.headers)
        self.assertTrue(aria2.download_dir and aria2.connections)
        jd = get_manager("jdownloader").capabilities
        self.assertTrue(jd.benchmark and jd.download_dir and jd.connections)
        self.assertFalse(jd.headers or jd.resume)
        motrix = get_manager("motrix").capabilities
        self.assertTrue(motrix.benchmark and motrix.resume and motrix.headers)
        self.assertTrue(motrix.download_dir and motrix.connections)
        gopeed = get_manager("gopeed").capabilities
        self.assertTrue(gopeed.handoff and gopeed.benchmark and gopeed.download_dir and gopeed.connections)
        self.assertFalse(gopeed.headers or gopeed.resume)
        self.assertTrue(gopeed.live_verified)
        xdm = get_manager("xdm").capabilities
        self.assertTrue(xdm.handoff and xdm.benchmark and xdm.headers and xdm.download_dir and xdm.connections)
        self.assertFalse(xdm.resume)
        self.assertTrue(xdm.live_verified)
        aria2next = get_manager("aria2next").capabilities
        self.assertTrue(
            aria2next.benchmark
            and aria2next.resume
            and aria2next.headers
            and aria2next.speed_limit
            and aria2next.queue_pause
        )
        self.assertTrue(aria2next.live_verified)
        for manager_id in ("rayburst", "abdm", "brisk", "plexo", "surge"):
            caps = get_manager(manager_id).capabilities
            self.assertTrue(caps.handoff, manager_id)
            self.assertFalse(caps.benchmark, manager_id)
            self.assertTrue(caps.live_verified, manager_id)
        for manager_id in ("varia", "cyberdrop"):
            caps = get_manager(manager_id).capabilities
            self.assertTrue(caps.handoff, manager_id)
            self.assertFalse(caps.benchmark, manager_id)
            self.assertFalse(caps.live_verified, manager_id)
        downthemall = get_manager("downthemall").capabilities
        self.assertFalse(downthemall.handoff or downthemall.benchmark)
        self.assertEqual(manager_display_name("downthemall"), "DownThemAll!")
        self.assertEqual(manager_display_name("gopeed"), "Gopeed (Go Speed)")
        self.assertEqual(manager_display_name("varia"), "Varia (untested)")

    def test_measure_downloaded_bytes_uses_largest_target_or_part_file(self) -> None:
        target = self.root / "file.bin"
        target.write_bytes(b"")
        self.assertEqual(measure_downloaded_bytes(target), 0)
        part = self.root / "file.bin.part"
        part.write_bytes(b"abc")
        self.assertEqual(measure_downloaded_bytes(target), 3)
        part.write_bytes(b"abcdef")
        target.write_bytes(b"0123456789")
        self.assertEqual(measure_downloaded_bytes(target), 10)
        (self.root / "file.bin.aria2").write_bytes(b"control-file-data")
        (self.root / "file.bin.crawljob").write_bytes(b"job-data")
        self.assertEqual(measure_downloaded_bytes(target), 10)

    def test_manager_environment_strips_provider_tokens_in_any_case(self) -> None:
        cleaned = manager_environment(
            {
                "PATH": "C:/Windows",
                "GOFILE_TOKEN": "upper",
                "gofile_token": "lower",
                "Dropbox_Access_Token": "mixed",
                "KEEP": "ok",
            }
        )
        self.assertEqual(cleaned, {"PATH": "C:/Windows", "KEEP": "ok"})

    def test_manual_path_override_and_invalid_path(self) -> None:
        fake = _touch(self.root / "manual" / "aria2c.exe")
        info = get_manager_info(
            "aria2", manual_path=str(fake), env=self.env, use_registry=False
        )
        self.assertEqual(info.source, "manual")
        self.assertTrue(info.ready)
        self.assertEqual(info.executable, fake)
        self.assertTrue(info.benchmark_ready)
        self.assertIsNone(info.detected_path)

        missing = self.root / "missing" / "aria2c.exe"
        bad = get_manager_info(
            "aria2", manual_path=str(missing), env=self.env, use_registry=False
        )
        self.assertEqual(bad.source, "manual")
        self.assertFalse(bad.ready)
        self.assertIsNone(bad.executable)
        self.assertIn("does not point to a file", bad.message)

    def test_detection_with_fake_installations(self) -> None:
        program_files = self.root / "Program Files"
        local = self.root / "LocalAppData"
        bin_dir = self.root / "bin"
        fdm_exe = _touch(program_files / "Free Download Manager" / "fdm.exe")
        idm_exe = _touch(program_files / "Internet Download Manager" / "IDMan.exe")
        aria2_exe = _touch(bin_dir / "aria2c.exe")
        jd_exe = _touch(local / "JDownloader 2" / "JDownloader2.exe")
        motrix_desktop = _touch(local / "Programs" / "Motrix" / "Motrix.exe")
        env = {
            "ProgramFiles": str(program_files),
            "ProgramFiles(x86)": str(self.empty),
            "LOCALAPPDATA": str(local),
            "APPDATA": str(self.empty),
            "PATH": str(bin_dir),
        }
        self.assertEqual(find_idm_executable(env=env, use_registry=False), idm_exe)
        self.assertEqual(find_aria2_executable(env=env, use_registry=False), aria2_exe)
        self.assertEqual(
            find_jdownloader_executable(env=env, use_registry=False), jd_exe
        )
        self.assertEqual(find_motrix_desktop(env=env), motrix_desktop)
        self.assertIsNone(find_motrix_cli(env=env, use_registry=False))

        infos = {
            info.id: info
            for info in list_manager_info(env=env, use_registry=False)
        }
        self.assertEqual(infos["fdm"].executable, fdm_exe)
        self.assertTrue(infos["fdm"].ready)
        self.assertFalse(infos["fdm"].benchmark_ready)
        self.assertEqual(infos["idm"].executable, idm_exe)
        self.assertTrue(infos["idm"].benchmark_ready)
        self.assertEqual(infos["aria2"].executable, aria2_exe)
        self.assertEqual(infos["jdownloader"].executable, jd_exe)
        # Motrix desktop exists, but the documented CLI is missing.
        motrix = infos["motrix"]
        self.assertEqual(motrix.detected_path, motrix_desktop)
        self.assertEqual(motrix.source, "detected")
        self.assertTrue(motrix.installed)
        self.assertFalse(motrix.ready)
        self.assertIsNone(motrix.executable)
        self.assertIn("command-line tool", motrix.message)

    def test_batch_path_lookup_matches_shutil_which(self) -> None:
        import shutil

        from vikingfile_resolver.download_managers import base as manager_base

        if os.name != "nt":
            self.skipTest("The one-pass PATH index is Windows-only")
        first = self.root / "first"
        second = self.root / "second"
        first.mkdir()
        second.mkdir()
        _touch(first / "tool.exe")
        _touch(second / "tool.com")
        _touch(second / "tool.exe")
        _touch(first / "other.com")
        path_value = os.pathsep.join(
            [str(first), str(self.root / "missing"), str(second), str(first)]
        )
        env = {"PATH": path_value}
        names = ("tool", "tool.com", "tool.exe", "other", "missing")
        expected = []
        for name in names:
            match = shutil.which(name, path=path_value)
            if match:
                expected.append(str(Path(match)))
        with manager_base.shared_path_scan(env):
            actual = [str(path) for path in manager_base.which_from_env(names, env)]
        self.assertEqual(actual, expected)
        self.assertEqual(len(actual), 4)
        self.assertEqual(actual[0], str(first / "tool.EXE"))
        self.assertEqual(actual[1], str(second / "tool.com"))
        # Small calls outside a batch keep the standard lookup.
        small = [str(path) for path in manager_base.which_from_env(names[:2], env)]
        self.assertEqual(small, expected[:2])
        # Explicit paths with a folder part bypass the index.
        explicit = str(first / "other.com")
        self.assertEqual(
            [str(path) for path in manager_base.which_from_env((explicit,), env)],
            [str(Path(shutil.which(explicit, path=path_value)))],
        )
        self.assertIsNone(getattr(manager_base._PATH_SCAN, "active", None))

    def test_batch_path_lookup_current_directory_and_extensions(self) -> None:
        import shutil

        from vikingfile_resolver.download_managers import base as manager_base

        if os.name != "nt":
            self.skipTest("The one-pass PATH index is Windows-only")
        path_dir = self.root / "pathdir"
        cwd_dir = self.root / "cwd"
        path_dir.mkdir()
        cwd_dir.mkdir()
        _touch(path_dir / "tool.exe")
        _touch(cwd_dir / "tool.exe")
        _touch(cwd_dir / "other.com")
        _touch(cwd_dir / "plain")
        env = {"PATH": str(path_dir)}
        names = ("tool", "tool.exe", "other", "plain", "missing")

        def shutil_matches() -> list[str]:
            found = []
            for name in names:
                match = shutil.which(name, path=env["PATH"])
                if match:
                    found.append(str(Path(match)))
            return found

        def scan_matches(scan: object) -> list[str]:
            found = []
            for name in names:
                match = scan.which(name)  # type: ignore[attr-defined]
                if match:
                    found.append(str(Path(match)))
            return found

        def same_file(left: str, right: Path) -> bool:
            return os.path.normcase(os.path.abspath(left)) == os.path.normcase(str(right))

        previous_cwd = os.getcwd()
        os.chdir(cwd_dir)
        try:
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)
                expected = shutil_matches()
                with manager_base.shared_path_scan(env):
                    actual = [str(path) for path in manager_base.which_from_env(names, env)]
                self.assertEqual(actual, expected)
                self.assertTrue(same_file(actual[0], cwd_dir / "tool.exe"))
                self.assertTrue(same_file(actual[1], cwd_dir / "tool.exe"))
                self.assertTrue(same_file(actual[2], cwd_dir / "other.com"))
                # A batch of more than two names without a shared scan gives
                # the same answers as the shared scan.
                fresh = [str(path) for path in manager_base.which_from_env(names, env)]
                self.assertEqual(fresh, expected)
                self.assertTrue(same_file(fresh[0], cwd_dir / "tool.exe"))

                # With the documented setting on, the current directory is skipped.
                os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
                expected = shutil_matches()
                with manager_base.shared_path_scan(env):
                    actual = [str(path) for path in manager_base.which_from_env(names, env)]
                self.assertEqual(actual, expected)
                self.assertEqual(len(actual), 2)
                self.assertTrue(same_file(actual[0], path_dir / "tool.exe"))
                self.assertTrue(same_file(actual[1], path_dir / "tool.exe"))
                os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)

                # Trailing dots on PATHEXT entries are stripped; a dot-only
                # PATHEXT finds extensionless files, as shutil.which does.
                for pathext in (".EXE.;.COM.", ".COM;.EXE", "."):
                    os.environ["PATHEXT"] = pathext
                    scan = manager_base._PathScan(env["PATH"])
                    self.assertEqual(scan_matches(scan), shutil_matches())
        finally:
            os.chdir(previous_cwd)
        self.assertIsNone(getattr(manager_base._PATH_SCAN, "active", None))

    def test_headers_allowlist_rejects_secrets(self) -> None:
        headers = sanitize_headers(
            [
                ("referer", "https://example.com/page"),
                ("User-Agent", "Test Browser 1.0"),
                ("accept", "*/*"),
                ("Accept-Language", "en-US"),
                ("origin", "https://example.com"),
            ]
        )
        self.assertEqual(
            headers,
            (
                ("Referer", "https://example.com/page"),
                ("User-Agent", "Test Browser 1.0"),
                ("Accept", "*/*"),
                ("Accept-Language", "en-US"),
                ("Origin", "https://example.com"),
            ),
        )
        for name in ("Cookie", "Authorization", "X-Api-Key", "Proxy-Authorization"):
            with self.subTest(name=name):
                with self.assertRaises(ManagerError) as caught:
                    sanitize_headers([(name, "secret-value")])
                self.assertEqual(caught.exception.code, "header_not_supported")
                self.assertNotIn("secret-value", caught.exception.message)
        with self.assertRaises(ManagerError):
            sanitize_headers([("Referer", "https://a.test"), ("Referer", "https://b.test")])
        with self.assertRaises(ManagerError):
            sanitize_headers([("Referer", "bad\nvalue")])
        with self.assertRaises(ManagerError):
            sanitize_headers([("Referer", "x" * 1025)])

    def test_parse_header_input(self) -> None:
        self.assertEqual(parse_header_input(""), ())
        self.assertEqual(
            parse_header_input("Referer: https://example.com/watch?v=1"),
            (("Referer", "https://example.com/watch?v=1"),),
        )
        with self.assertRaises(ManagerError):
            parse_header_input("no colon here")
        with self.assertRaises(ManagerError):
            parse_header_input("Cookie: sessionid=abc")

    def test_filename_and_url_validation(self) -> None:
        cleaned = sanitize_filename('..\\evil/name?.exe')
        self.assertNotIn("/", cleaned)
        self.assertNotIn("\\", cleaned)
        self.assertNotIn("?", cleaned)
        self.assertEqual(sanitize_filename("CON.txt"), "_CON.txt")
        with self.assertRaises(ManagerError):
            sanitize_filename(" ... ")
        url = "https://cdn.example.com/files/demo.zip?Expires=123&Signature=abc"
        self.assertEqual(validate_download_url(url), url)
        for bad in (
            "",
            "file:///C:/Windows/win.ini",
            "javascript:alert(1)",
            "https://user:password@example.com/file",
            "https://example.com/file\n--flag",
            "-https://example.com/file",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ManagerError):
                    validate_download_url(bad)

    def test_download_task_validation_and_sanitizing(self) -> None:
        task = DownloadTask(
            url="https://cdn.example.com/file.zip?token=signed-query-value",
            download_dir=self.root / "out",
            filename="demo?.zip",
            connections=8,
            headers=[("Referer", "https://example.com/")],
        )
        self.assertEqual(task.filename, "demo_.zip")
        self.assertEqual(task.headers, (("Referer", "https://example.com/"),))
        self.assertEqual(task.connections, 8)
        for connections in (0, 17, True):
            with self.assertRaises(ManagerError):
                DownloadTask(url="https://example.com/a", download_dir=self.root, connections=connections)
        with self.assertRaises(ManagerError):
            DownloadTask(
                url="https://example.com/a",
                download_dir=self.root,
                headers=[("Cookie", "secret")],
            )

    def test_provider_tokens_are_removed_from_child_environment(self) -> None:
        env = {"PATH": "C:/Windows", "SAFE_VALUE": "yes"}
        for name in PROVIDER_ENV_NAMES:
            env[name] = "secret-" + name
        cleaned = manager_environment(env)
        self.assertEqual(cleaned, {"PATH": "C:/Windows", "SAFE_VALUE": "yes"})
        for name in PROVIDER_ENV_NAMES:
            self.assertNotIn(name, cleaned)

    def test_error_text_hides_tokens_and_url_queries(self) -> None:
        text = sanitize_error_text(
            "Failed for https://example.com/file?token=abc123&sig=xyz789 "
            "authorization: Bearer-secret password=hunter2 cookie=session123"
        )
        for secret in ("abc123", "xyz789", "Bearer-secret", "hunter2", "session123"):
            self.assertNotIn(secret, text)
        self.assertIn("Failed for", text)

    def test_process_driver_runs_child_and_collects_status(self) -> None:
        output = self.root / "out.bin"
        command = [
            sys.executable,
            "-c",
            "import pathlib, sys; pathlib.Path(sys.argv[1]).write_bytes(b'x' * 11); print('ok')",
            str(output),
        ]
        driver = ProcessBenchmarkDriver(
            command,
            output_path=output,
            program_label="test-child",
            needs_process_exit=True,
            cwd=self.root,
            env={"PATH": os.environ.get("PATH", ""), "GOFILE_TOKEN": "secret"},
            creationflags=0,
        )
        self.assertNotIn("GOFILE_TOKEN", driver.env)
        driver.start()
        deadline = time.monotonic() + 10
        state = "running"
        while time.monotonic() < deadline:
            state, _message = driver.poll()
            if state != "running":
                break
            time.sleep(0.02)
        self.assertEqual(state, "exited")
        self.assertEqual(driver.bytes_on_disk(), 11)
        driver.close()

        failing = ProcessBenchmarkDriver(
            [
                sys.executable,
                "-c",
                "import sys; print('token=secret-value'); sys.exit(4)",
            ],
            output_path=output,
            program_label="failing-child",
            needs_process_exit=True,
            creationflags=0,
        )
        failing.start()
        message = ""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            state, detail = failing.poll()
            if state != "running":
                message = detail or ""
                break
            time.sleep(0.02)
        self.assertEqual(state, "failed")
        self.assertIn("exited with code 4", message)
        self.assertNotIn("secret-value", message)
        failing.close()

    def test_send_with_unavailable_manager_is_graceful(self) -> None:
        task = DownloadTask(url="https://example.com/file.zip", download_dir=self.root / "dl")
        with mock.patch.object(idm_module, "_idm_running", return_value=False):
            with self.assertRaises(ManagerError) as caught:
                send_with_manager(
                    "idm",
                    task,
                    env=self.env,
                    use_registry=False,
                )
        self.assertEqual(caught.exception.code, "manager_unavailable")
        self.assertIn("Download managers", caught.exception.hint or "")
        missing = self.root / "not-there" / "IDMan.exe"
        with self.assertRaises(ManagerError) as caught2:
            send_with_manager(
                "idm",
                task,
                manual_path=str(missing),
                env=self.env,
                use_registry=False,
            )
        self.assertEqual(caught2.exception.code, "manager_unavailable")


class FdmAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-fdm-adapter-")
        self.root = Path(self._temp.name)
        self.exe = _touch(self.root / "fdm.exe")
        self.manager = FdmManager()

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_benchmark_is_unsupported_with_clear_reason(self) -> None:
        task = DownloadTask(
            url="https://example.com/file.zip", download_dir=self.root / "dl"
        )
        with self.assertRaises(ManagerError) as caught:
            self.manager.preflight_benchmark(self.exe)
        self.assertEqual(caught.exception.code, "benchmark_unsupported")
        self.assertIn("URL only", caught.exception.message)
        with self.assertRaises(ManagerError):
            self.manager.create_benchmark_driver(
                task, executable=self.exe, output_path=self.root / "out.bin"
            )

    def test_handoff_passes_url_only_and_notes_limits(self) -> None:
        calls: list[tuple[str, dict]] = []

        def fake_open(url: str, **kwargs: object) -> Path:
            calls.append((url, kwargs))
            return self.exe

        task = DownloadTask(
            url="https://cdn.example.com/file.zip?Expires=1&Signature=abc",
            download_dir=self.root / "dl",
            filename="chosen name.zip",
            headers=[("Referer", "https://example.com/")],
        )
        with mock.patch.object(fdm_module, "open_in_fdm", fake_open):
            result = self.manager.send(
                task,
                executable=self.exe,
                env={"PATH": "x", "GOFILE_TOKEN": "secret"},
            )
        self.assertIsInstance(result, HandoffResult)
        self.assertEqual(result.mode, "URL handoff")
        self.assertIsNone(result.destination)
        self.assertEqual(len(calls), 1)
        url, kwargs = calls[0]
        self.assertEqual(url, task.url)
        self.assertEqual(kwargs["executable"], self.exe)
        self.assertNotIn("GOFILE_TOKEN", kwargs["env"])
        self.assertTrue(any("filename" in note for note in result.notes))
        self.assertTrue(any("headers" in note for note in result.notes))
        self.assertTrue(any("folder" in note and "connection" in note for note in result.notes))
        self.assertTrue(any("Mark done" in note for note in result.notes))

    def test_handoff_wraps_fdm_errors(self) -> None:
        def failing_open(url: str, **kwargs: object) -> Path:
            raise fdm_module.FdmError("FDM failed.", hint="Try Copy URL.")

        task = DownloadTask(url="https://example.com/file.zip", download_dir=self.root / "dl")
        with mock.patch.object(fdm_module, "open_in_fdm", failing_open):
            with self.assertRaises(ManagerError) as caught:
                self.manager.send(task, executable=self.exe)
        self.assertEqual(caught.exception.code, "fdm_error")
        self.assertEqual(caught.exception.hint, "Try Copy URL.")


class IdmAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-idm-")
        self.root = Path(self._temp.name)
        self.exe = _touch(self.root / "IDMan.exe")
        self.manager = IdmManager()
        self.url = "https://cdn.example.com/file.zip?token=signed"

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_build_command_with_and_without_quiet_switch(self) -> None:
        directory = self.root / "downloads"
        command = build_idm_command(
            self.exe,
            self.url,
            download_dir=directory,
            filename="chosen?.zip",
            exit_after=True,
        )
        self.assertEqual(
            command,
            [
                str(self.exe),
                "/n",
                "/d",
                self.url,
                "/p",
                str(directory.resolve()),
                "/f",
                "chosen_.zip",
                "/q",
            ],
        )
        no_quit = build_idm_command(
            self.exe,
            self.url,
            download_dir=directory,
            filename="file.zip",
            exit_after=False,
        )
        self.assertNotIn("/q", no_quit)
        with self.assertRaises(ManagerError):
            build_idm_command(self.exe, "ftp://example.com/file", download_dir=directory)

    def test_detection_and_capability_note(self) -> None:
        env = {
            "ProgramFiles": str(self.root),
            "ProgramFiles(x86)": "",
            "LOCALAPPDATA": "",
            "PATH": str(self.root / "empty"),
        }
        self.assertIsNone(find_idm_executable(env=env, use_registry=False))
        info = get_manager_info(
            "idm", manual_path=str(self.exe), env=env, use_registry=False
        )
        self.assertTrue(info.ready)
        self.assertTrue(info.capabilities.benchmark)
        self.assertFalse(info.capabilities.headers)
        self.assertIn("headers", info.note)

    def test_send_adds_quiet_only_when_idm_not_running(self) -> None:
        directory = self.root / "dl"
        task = DownloadTask(
            url=self.url,
            download_dir=directory,
            filename="demo file.zip",
            headers=[("Referer", "https://example.com/")],
            connections=2,
        )
        calls: list[tuple[list[str], dict]] = []

        def fake_popen(command: list[str], **kwargs: object) -> None:
            calls.append((command, kwargs))

        with mock.patch.object(idm_module, "_idm_running", return_value=False), mock.patch.object(
            idm_module.subprocess, "Popen", fake_popen
        ):
            result = self.manager.send(
                task,
                executable=self.exe,
                env={"PATH": "x", "GOFILE_TOKEN": "secret"},
            )
        self.assertEqual(result.mode, "IDM command line (/n /d /p /f)")
        self.assertEqual(result.destination, directory.resolve() / "demo file.zip")
        self.assertEqual(len(calls), 1)
        command, kwargs = calls[0]
        self.assertIn("/q", command)
        self.assertEqual(command[command.index("/f") + 1], "demo file.zip")
        self.assertEqual(command[command.index("/d") + 1], self.url)
        self.assertNotIn("GOFILE_TOKEN", kwargs["env"])
        self.assertTrue(any("headers" in note for note in result.notes))
        self.assertTrue(any("connection limit" in note for note in result.notes))
        self.assertTrue(any("Download complete" in note for note in result.notes))
        self.assertFalse(any("not live-tested" in note for note in result.notes))
        self.assertFalse(any("already running" in note for note in result.notes))

        calls.clear()
        with mock.patch.object(idm_module, "_idm_running", return_value=True), mock.patch.object(
            idm_module.subprocess, "Popen", fake_popen
        ):
            running_result = self.manager.send(task, executable=self.exe)
        self.assertNotIn("/q", calls[0][0])
        self.assertTrue(
            any("already running" in note for note in running_result.notes)
        )
        self.assertTrue(
            any("did not pass /q" in note for note in running_result.notes)
        )

    def test_idm_queue_driver_notes(self) -> None:
        from vikingfile_resolver.queue_drivers import IdmQueueDriver

        driver = IdmQueueDriver(
            self.exe,
            self.url,
            output_path=self.root / "out.bin",
            download_dir=self.root / "dl",
            filename="out.bin",
        )
        notes = " ".join(driver.notes())
        self.assertNotIn("not live-tested", notes)
        self.assertIn("Pause, resume and cancel", notes)
        self.assertIn("Check IDM for the finished file", notes)

    def test_benchmark_driver_leaves_running_idm_open_and_skips_resume(self) -> None:
        task = DownloadTask(url=self.url, download_dir=self.root / "dl", filename="test.bin")
        with mock.patch.object(idm_module, "_idm_running", return_value=True):
            driver = self.manager.create_benchmark_driver(
                task,
                executable=self.exe,
                output_path=self.root / "dl" / "test.bin",
                env={"GOFILE_TOKEN": "secret", "PATH": "x"},
            )
        self.assertIsInstance(driver, BenchmarkDriver)
        self.assertFalse(driver.supports_resume)
        self.assertFalse(driver.needs_process_exit)
        self.assertNotIn("/q", driver.command)
        self.assertNotIn("GOFILE_TOKEN", driver.env)
        notes = " ".join(driver.notes())
        self.assertNotIn("not live-tested", notes)
        self.assertIn("already running", notes)
        self.assertIn("does not accept HTTP headers", notes)
        driver.cancel()
        self.assertIn("does not close", " ".join(driver.notes()))
        driver.close()

        with mock.patch.object(idm_module, "_idm_running", return_value=False):
            fresh = self.manager.create_benchmark_driver(
                task,
                executable=self.exe,
                output_path=self.root / "dl2" / "test.bin",
            )
        self.assertIn("/q", fresh.command)
        fresh.close()


class Aria2AdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-aria2-adapter-")
        self.root = Path(self._temp.name)
        self.exe = _touch(self.root / "aria2c.exe")
        self.manager = Aria2Manager()
        self.url = "https://cdn.example.com/file.zip?token=signed"

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_build_command_handoff_and_benchmark_options(self) -> None:
        directory = self.root / "Downloads Folder"
        handoff = build_aria2_command(
            self.exe,
            self.url,
            download_dir=directory,
            filename="chosen?.zip",
            connections=4,
            headers=[("Referer", "https://example.com/"), ("Accept", "*/*")],
            benchmark=False,
        )
        self.assertEqual(handoff[0], str(self.exe))
        self.assertIn(f"--dir={directory.resolve()}", handoff)
        self.assertIn("--split=4", handoff)
        self.assertIn("--max-connection-per-server=4", handoff)
        self.assertIn("--min-split-size=1M", handoff)
        self.assertIn("--continue=true", handoff)
        self.assertIn("--out=chosen_.zip", handoff)
        self.assertIn("--header=Referer: https://example.com/", handoff)
        self.assertIn("--header=Accept: */*", handoff)
        self.assertIn("--auto-file-renaming=true", handoff)
        self.assertIn("--allow-overwrite=false", handoff)
        self.assertNotIn("--auto-save-interval=1", handoff)
        self.assertEqual(handoff[-1], self.url)

        benchmark = build_aria2_command(
            self.exe,
            self.url,
            download_dir=directory,
            filename="test.bin",
            connections=2,
            benchmark=True,
        )
        for option in (
            "--auto-file-renaming=false",
            "--allow-overwrite=true",
            "--file-allocation=none",
            "--auto-save-interval=1",
            "--piece-length=1M",
            "--retry-wait=1",
            "--split=2",
            "--max-connection-per-server=2",
        ):
            self.assertIn(option, benchmark)
        self.assertIsNone(
            next((item for item in benchmark if item.startswith("--header=")), None)
        )
        with self.assertRaises(ManagerError):
            build_aria2_command(self.exe, self.url, download_dir=directory, connections=99)

    def test_detection_from_winget_links_and_path(self) -> None:
        local = self.root / "LocalAppData"
        link = _touch(local / "Microsoft" / "WinGet" / "Links" / "aria2c.exe")
        env = {
            "LOCALAPPDATA": str(local),
            "PATH": str(self.root / "empty"),
            "ProgramFiles": str(self.root / "empty"),
            "ProgramFiles(x86)": "",
        }
        self.assertEqual(find_aria2_executable(env=env, use_registry=False), link)
        info = get_manager_info("aria2", env=env, use_registry=False)
        self.assertTrue(info.ready)
        self.assertEqual(info.source, "detected")
        self.assertEqual(info.executable, link)

    def test_send_starts_process_without_shell_and_sanitized_environment(self) -> None:
        calls: list[tuple[list[str], dict]] = []

        def fake_popen(command: list[str], **kwargs: object) -> None:
            calls.append((command, kwargs))

        task = DownloadTask(
            url=self.url,
            download_dir=self.root / "dl",
            filename="demo file.zip",
            connections=7,
            headers=[("Referer", "https://example.com/")],
        )
        with mock.patch.object(aria2_module.subprocess, "Popen", fake_popen):
            result = self.manager.send(
                task,
                executable=self.exe,
                env={"PATH": "x", "PIXELDRAIN_API_KEY": "secret-key"},
            )
        self.assertEqual(result.mode, "aria2c process")
        self.assertEqual(result.destination, (self.root / "dl").resolve() / "demo file.zip")
        self.assertEqual(len(calls), 1)
        command, kwargs = calls[0]
        self.assertIn("--split=7", command)
        self.assertIn("--out=demo file.zip", command)
        self.assertIn("--header=Referer: https://example.com/", command)
        self.assertNotIn("shell", kwargs)
        self.assertNotIn("PIXELDRAIN_API_KEY", kwargs["env"])
        self.assertNotIn("secret-key", " ".join(command))
        self.assertTrue(any("header" in note for note in result.notes))

    def test_benchmark_driver_uses_resume_delay_and_configured_options(self) -> None:
        task = DownloadTask(
            url=self.url,
            download_dir=self.root / "dl",
            filename="ulr-benchmark-test.bin",
            connections=3,
            headers=[("Origin", "https://example.com")],
        )
        output = self.root / "dl" / "ulr-benchmark-test.bin"
        driver = self.manager.create_benchmark_driver(
            task, executable=self.exe, output_path=output
        )
        self.assertTrue(driver.supports_resume)
        self.assertTrue(driver.needs_process_exit)
        self.assertGreaterEqual(driver.resume_min_seconds, 1.0)
        self.assertIn("--piece-length=1M", driver.command)
        self.assertIn("--split=3", driver.command)
        self.assertIn("--header=Origin: https://example.com", driver.command)
        self.assertIn("--allow-overwrite=true", driver.command)
        driver.close()

    def test_send_launch_failure_is_reported(self) -> None:
        def failing_popen(command: list[str], **kwargs: object) -> None:
            raise OSError("boom")

        task = DownloadTask(url=self.url, download_dir=self.root / "dl")
        with mock.patch.object(aria2_module.subprocess, "Popen", failing_popen):
            with self.assertRaises(ManagerError) as caught:
                self.manager.send(task, executable=self.exe)
        self.assertEqual(caught.exception.code, "launch_failed")
        self.assertIn("aria2c", caught.exception.message)


class JDownloaderAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-jd-")
        self.root = Path(self._temp.name)
        self.exe = _touch(self.root / "JDownloader 2" / "JDownloader2.exe")
        self.manager = JDownloaderManager()
        self.url = "https://cdn.example.com/file.zip?token=signed"

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_crawljob_text_contains_supported_fields_only(self) -> None:
        directory = self.root / "download folder"
        task = DownloadTask(
            url=self.url,
            download_dir=directory,
            filename="demo file?.bin",
            connections=6,
            headers=[("Referer", "https://example.com/")],
        )
        text = build_crawljob_text(task, filename="chosen.bin", auto_start=True)
        self.assertIn("enabled=TRUE", text)
        self.assertIn(f"text={self.url}", text)
        self.assertIn("chunks=6", text)
        self.assertIn(f"downloadFolder={directory.resolve()}", text)
        self.assertIn("filename=chosen.bin", text)
        self.assertIn("autoStart=TRUE", text)
        self.assertIn("forcedStart=TRUE", text)
        self.assertNotIn("Referer", text)
        self.assertNotIn("Cookie", text)
        self.assertTrue(text.endswith("\n"))
        cli = build_jdownloader_cli_command(self.exe, self.url)
        self.assertEqual(cli, [str(self.exe), "-a", self.url])

    def test_folderwatch_send_writes_crawljob(self) -> None:
        folderwatch = folderwatch_dir(self.exe)
        self.assertFalse(folderwatch.exists())
        folderwatch.mkdir(parents=True)
        task = DownloadTask(
            url=self.url,
            download_dir=self.root / "dl",
            filename="chosen name.zip",
            connections=3,
            headers=[("Referer", "https://example.com/")],
        )
        result = self.manager.send(task, executable=self.exe)
        self.assertEqual(result.mode, "FolderWatch (.crawljob)")
        self.assertEqual(result.destination, (self.root / "dl").resolve() / "chosen name.zip")
        files = list(folderwatch.glob("*.crawljob"))
        self.assertEqual(len(files), 1)
        self.assertEqual(list(folderwatch.glob("*.tmp")), [])
        content = files[0].read_text(encoding="utf-8")
        self.assertIn(f"text={self.url}", content)
        self.assertIn("filename=chosen name.zip", content)
        self.assertIn("chunks=3", content)
        self.assertIn("downloadFolder=" + str((self.root / "dl").resolve()), content)
        self.assertTrue(any("FolderWatch" in note for note in result.notes))
        self.assertTrue(any("headers" in note for note in result.notes))

    def test_linkgrabber_fallback_without_folderwatch(self) -> None:
        calls: list[tuple[list[str], dict]] = []

        def fake_popen(command: list[str], **kwargs: object) -> None:
            calls.append((command, kwargs))

        task = DownloadTask(
            url=self.url,
            download_dir=self.root / "ignored",
            filename="ignored.zip",
            connections=2,
            headers=[("Referer", "https://example.com/")],
        )
        with mock.patch.object(jd_module.subprocess, "Popen", fake_popen):
            result = self.manager.send(
                task,
                executable=self.exe,
                env={"PATH": "x", "GOFILE_TOKEN": "secret"},
            )
        self.assertEqual(result.mode, "LinkGrabber (-a)")
        self.assertIsNone(result.destination)
        self.assertEqual(calls[0][0], [str(self.exe), "-a", self.url])
        self.assertNotIn("GOFILE_TOKEN", calls[0][1]["env"])
        self.assertTrue(any("not applied" in note for note in result.notes))
        self.assertTrue(any("headers" in note for note in result.notes))
        self.assertTrue(any("restart" in note.lower() for note in result.notes))

    def test_queue_linkgrabber_exit_code_1_requires_running_instance_proof(self) -> None:
        class FakeProcess:
            def __init__(self, code: int | None) -> None:
                self.code = code

            def poll(self) -> int | None:
                return self.code

            def terminate(self) -> None:
                return None

        cases = (
            (None, b"", "running", False, None),
            (0, b"", "running", False, None),
            (1, b"", "failed", False, "exited with code 1"),
            (1, b"Couldn't load main class.\n", "failed", False, "exited with code 1"),
            (
                1,
                b"Received Response from existing instance: PONG: Received Message\n"
                b"AnotherInstanceRunningException: JD2 is already running!\n",
                "running",
                True,
                None,
            ),
            (2, b"", "failed", False, "exited with code 2"),
        )
        for code, output, expected, accepted, message_part in cases:
            with self.subTest(code=code, output=output):
                driver = JDownloaderQueueDriver(
                    self.exe,
                    self.url,
                    output_path=self.root / "out.bin",
                    download_dir=self.root / "dl",
                    filename="out.bin",
                    connections=2,
                )
                self.assertTrue(driver.untracked)
                driver._process = FakeProcess(code)
                driver._log_file = io.BytesIO(output)
                state, message = driver.poll()
                self.assertEqual(state, expected)
                if message_part is None:
                    self.assertIsNone(message)
                else:
                    self.assertIn(message_part, message or "")
                joined_notes = " ".join(driver.notes())
                if accepted:
                    self.assertIn("already running", joined_notes)
                    self.assertNotIn("PONG", joined_notes)
                    self.assertEqual(driver.poll(), ("running", None))
                else:
                    self.assertNotIn("already running", joined_notes)
                driver.close()
                self.assertIsNone(driver._log_file)

    def test_preflight_requires_folderwatch(self) -> None:
        with self.assertRaises(ManagerError) as caught:
            self.manager.preflight_benchmark(self.exe)
        self.assertEqual(caught.exception.code, "jdownloader_folderwatch_missing")
        self.assertIn("folderwatch", (caught.exception.hint or "").lower())
        self.assertIn("restart", (caught.exception.hint or "").lower())
        folderwatch_dir(self.exe).mkdir(parents=True)
        self.manager.preflight_benchmark(self.exe)

    def test_benchmark_driver_writes_crawljob_and_cancels_before_pickup(self) -> None:
        folderwatch = folderwatch_dir(self.exe)
        folderwatch.mkdir(parents=True)
        output = self.root / "dl" / "ulr-benchmark-test.bin"
        task = DownloadTask(
            url=self.url,
            download_dir=self.root / "dl",
            filename="ulr-benchmark-test.bin",
            connections=4,
            headers=[("Referer", "https://example.com/")],
        )
        driver = self.manager.create_benchmark_driver(
            task, executable=self.exe, output_path=output
        )
        self.assertFalse(driver.supports_resume)
        self.assertIn("headers", " ".join(driver.notes()))
        driver.start()
        self.assertEqual(driver.poll(), ("running", None))
        jobs = list(folderwatch.glob("*.crawljob"))
        self.assertEqual(len(jobs), 1)
        content = jobs[0].read_text(encoding="utf-8")
        self.assertIn("chunks=4", content)
        self.assertIn("filename=ulr-benchmark-test.bin", content)
        self.assertIn("comment=URL Resolver benchmark", content)
        self.assertIn("autoStart=TRUE", content)
        driver.cancel()
        self.assertEqual(list(folderwatch.glob("*.crawljob")), [])
        self.assertIn("removed before JDownloader picked it up", " ".join(driver.notes()))
        driver.close()

    def test_write_crawljob_handles_non_directory_target(self) -> None:
        target = self.root / "not-a-folder"
        target.write_text("x", encoding="utf-8")
        with self.assertRaises(ManagerError) as caught:
            write_crawljob(target, "enabled=TRUE\n")
        self.assertEqual(caught.exception.code, "bad_directory")


class MotrixAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-motrix-")
        self.root = Path(self._temp.name)
        self.native = _touch(self.root / "motrix.exe")
        self.manager = MotrixManager()
        self.url = "https://cdn.example.com/file.zip?token=signed"

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_parse_task_id_formats(self) -> None:
        self.assertEqual(parse_motrix_task_id('{"id": "abc123"}'), "abc123")
        self.assertEqual(parse_motrix_task_id('{"task": {"taskId": "nested-1"}}'), "nested-1")
        self.assertEqual(parse_motrix_task_id('{"data": {"id": "data-1"}}'), "data-1")
        self.assertIsNone(parse_motrix_task_id(""))
        self.assertIsNone(parse_motrix_task_id("not json"))
        self.assertIsNone(parse_motrix_task_id('{"id": ""}'))
        self.assertIsNone(parse_motrix_task_id('{"id": "bad\\nvalue"}'))
        self.assertIsNone(parse_motrix_task_id('{"id": "' + "x" * 201 + '"}'))

    def test_npm_shim_resolves_to_node_and_package_script(self) -> None:
        npm = self.root / "npm"
        shim = npm / "motrix.cmd"
        shim.parent.mkdir(parents=True, exist_ok=True)
        shim.write_text("@ECHO off\r\nnode \"%~dp0\\node_modules\\@motrix\\cli\\dist\\motrix.js\" %*\r\n", encoding="utf-8")
        package = npm / "node_modules" / "@motrix" / "cli"
        package.mkdir(parents=True)
        (package / "package.json").write_text(
            '{"name": "@motrix/cli", "bin": {"motrix": "dist/motrix.js"}}', encoding="utf-8"
        )
        script = _touch(package / "dist" / "motrix.js")
        node = _touch(npm / "node.exe")
        self.assertEqual(_script_from_cli_package(shim), script.resolve())
        invocation = build_motrix_invocation(
            shim, ["--json", "stats"], env={"PATH": str(self.root / "empty")}
        )
        self.assertEqual(invocation, [str(node), str(script.resolve()), "--json", "stats"])

    def test_cmd_shim_without_package_json_and_traversal_guard(self) -> None:
        npm = self.root / "npm2"
        shim = npm / "motrix.cmd"
        npm.mkdir(parents=True)
        _touch(npm / "node.exe")
        script = _touch(npm / "node_modules" / "@motrix" / "cli" / "dist" / "cli.mjs")
        shim.write_text(
            'node "%~dp0\\node_modules\\@motrix\\cli\\dist\\cli.mjs" %*', encoding="utf-8"
        )
        self.assertEqual(_script_from_cmd_shim(shim), script.resolve())
        self.assertEqual(
            build_motrix_invocation(shim, ["list"], env={"PATH": ""})[1:],
            [str(script.resolve()), "list"],
        )
        # A bin entry that escapes the package folder must be ignored.
        package = npm / "node_modules" / "@motrix" / "cli"
        (package / "package.json").write_text('{"bin": "../../../evil.js"}', encoding="utf-8")
        _touch(npm / "evil.js")
        shim.write_text(
            'node "%~dp0\\node_modules\\@motrix\\cli\\..\\..\\..\\evil.js" %*', encoding="utf-8"
        )
        self.assertIsNone(_script_from_cli_package(shim))
        self.assertIsNone(_script_from_cmd_shim(shim))
        with self.assertRaises(ManagerError) as caught:
            build_motrix_invocation(shim, ["list"], env={"PATH": ""})
        self.assertEqual(caught.exception.code, "motrix_cli_unresolved")

    def test_js_entry_point_and_missing_node(self) -> None:
        js = self.root / "cli" / "entry.js"
        _touch(js)
        with self.assertRaises(ManagerError) as caught:
            build_motrix_invocation(js, ["list"], env={"PATH": str(self.root / "empty")})
        self.assertEqual(caught.exception.code, "motrix_node_missing")
        node = _touch(js.parent / "node.exe")
        self.assertEqual(
            build_motrix_invocation(js, ["--json", "list"], env={"PATH": ""}),
            [str(node), str(js), "--json", "list"],
        )
        with self.assertRaises(ManagerError) as missing:
            build_motrix_invocation(self.root / "nope.exe", ["list"])
        self.assertEqual(missing.exception.code, "motrix_cli_missing")

    def test_node_found_in_common_install_folder_when_not_on_path(self) -> None:
        js = self.root / "cli" / "entry.js"
        _touch(js)
        program_files = self.root / "ProgramFiles"
        env = {"ProgramFiles": str(program_files), "PATH": str(self.root / "empty")}
        with self.assertRaises(ManagerError) as caught:
            build_motrix_invocation(js, ["list"], env=env)
        self.assertEqual(caught.exception.code, "motrix_node_missing")
        node = _touch(program_files / "nodejs" / "node.exe")
        self.assertEqual(
            build_motrix_invocation(js, ["--json", "list"], env=env),
            [str(node), str(js), "--json", "list"],
        )
        local = self.root / "LocalAppData"
        local_node = _touch(local / "Programs" / "nodejs" / "node.exe")
        env_local = {
            "ProgramFiles": str(self.root / "NoPrograms"),
            "LOCALAPPDATA": str(local),
            "PATH": str(self.root / "empty"),
        }
        self.assertEqual(
            build_motrix_invocation(js, ["list"], env=env_local)[0], str(local_node)
        )
        # A copied os.environ dict on Windows has upper-case keys.
        env_upper = {
            "PROGRAMFILES": str(program_files),
            "PATH": str(self.root / "empty"),
        }
        self.assertEqual(
            build_motrix_invocation(js, ["list"], env=env_upper)[0], str(node)
        )

    def test_detection_reports_missing_node_for_cli_shim(self) -> None:
        appdata = self.root / "RoamingNoNode"
        cli = _touch(appdata / "npm" / "motrix.cmd")
        env = {
            "LOCALAPPDATA": str(self.root / "LocalNoNode"),
            "APPDATA": str(appdata),
            "ProgramFiles": str(self.root / "NoPrograms"),
            "ProgramFiles(x86)": "",
            "PATH": str(self.root / "empty"),
        }
        self.assertEqual(find_motrix_cli(env=env, use_registry=False), cli)
        detail = self.manager.detection_detail(env=env, use_registry=False)
        self.assertEqual(detail.path, cli)
        self.assertFalse(detail.usable)
        self.assertIn("Node.js", detail.note)
        info = get_manager_info("motrix", env=env, use_registry=False)
        self.assertFalse(info.ready)
        self.assertTrue(info.installed)
        self.assertIn("Node.js", info.message)
        self.assertIn("Refresh detection", info.message)
        # Node.js in the standard Program Files folder makes the CLI usable.
        program_files = self.root / "NodePrograms"
        _touch(program_files / "nodejs" / "node.exe")
        env_with_node = dict(env, ProgramFiles=str(program_files))
        self.assertTrue(get_manager_info("motrix", env=env_with_node, use_registry=False).ready)

    def test_detection_cli_and_desktop_only(self) -> None:
        local = self.root / "LocalAppData"
        appdata = self.root / "Roaming"
        cli = _touch(appdata / "npm" / "motrix.cmd")
        _touch(appdata / "npm" / "node.exe")
        env = {
            "LOCALAPPDATA": str(local),
            "APPDATA": str(appdata),
            "ProgramFiles": str(self.root / "empty"),
            "ProgramFiles(x86)": "",
            "PATH": str(self.root / "empty"),
        }
        self.assertEqual(find_motrix_cli(env=env, use_registry=False), cli)
        detail = self.manager.detection_detail(env=env, use_registry=False)
        self.assertEqual(detail.path, cli)
        self.assertTrue(detail.usable)
        info = get_manager_info("motrix", env=env, use_registry=False)
        self.assertTrue(info.ready)
        self.assertEqual(info.source, "detected")
        self.assertTrue(info.benchmark_ready)

        env_no_cli = dict(env)
        env_no_cli["APPDATA"] = str(self.root / "NoNpm")
        desktop = _touch(local / "Programs" / "Motrix" / "Motrix.exe")
        self.assertEqual(find_motrix_desktop(env=env_no_cli), desktop)
        detail2 = self.manager.detection_detail(env=env_no_cli, use_registry=False)
        self.assertEqual(detail2.path, desktop)
        self.assertFalse(detail2.usable)
        self.assertIn("command-line tool", detail2.note)
        info2 = get_manager_info("motrix", env=env_no_cli, use_registry=False)
        self.assertFalse(info2.ready)
        self.assertIsNone(info2.executable)
        self.assertEqual(info2.message, detail2.note)

    def test_send_and_preflight_use_documented_cli_arguments(self) -> None:
        calls: list[tuple[Path, list[str], dict[str, object]]] = []

        def fake_invoke(
            self: MotrixManager,
            executable: Path,
            args: list[str],
            *,
            env: object = None,
            timeout: float = 20.0,
        ) -> subprocess.CompletedProcess[str]:
            calls.append((executable, list(args), {"env": env, "timeout": timeout}))
            if args[:2] == ["--json", "stats"]:
                return subprocess.CompletedProcess(args, 0, '{"ok": true}', "")
            return subprocess.CompletedProcess(args, 0, '{"id": "task-42"}', "")

        task = DownloadTask(
            url=self.url,
            download_dir=self.root / "motrix dl",
            filename="chosen file.zip",
            connections=5,
            headers=[("Referer", "https://example.com/"), ("User-Agent", "Test/1.0")],
        )
        with mock.patch.object(MotrixManager, "_invoke_cli", fake_invoke):
            self.manager.preflight_benchmark(self.native, env={"PATH": "x"})
            result = self.manager.send(task, executable=self.native, env={"PATH": "x"})
        self.assertEqual(calls[0][1], ["--json", "stats"])
        self.assertEqual(result.mode, "Motrix CLI (MDXP)")
        self.assertEqual(result.destination, (self.root / "motrix dl").resolve() / "chosen file.zip")
        self.assertIn("Motrix accepted the download", result.message)
        args = calls[1][1]
        self.assertEqual(args[:3], ["--json", "add", self.url])
        self.assertEqual(args[args.index("--save-dir") + 1], str((self.root / "motrix dl").resolve()))
        self.assertEqual(args[args.index("--filename") + 1], "chosen file.zip")
        self.assertEqual(args[args.index("--connections") + 1], "5")
        header_values = [args[i + 1] for i, item in enumerate(args) if item == "--header"]
        self.assertEqual(
            header_values, ["Referer: https://example.com/", "User-Agent: Test/1.0"]
        )
        self.assertTrue(any("header" in note for note in result.notes))

    def test_cli_error_codes_map_to_clear_messages(self) -> None:
        cases = {
            2: "usage error",
            3: "not running",
            4: "credentials",
            6: "desktop app was not found",
            1: "could not complete the add request",
        }
        for code, expected in cases.items():
            with self.subTest(code=code):
                with self.assertRaises(ManagerError) as caught:
                    motrix_module._raise_for_cli_code(
                        subprocess.CompletedProcess(["motrix"], code, "", "token=secret"), "add"
                    )
                self.assertIn(expected, caught.exception.message + " " + (caught.exception.hint or ""))
                self.assertNotIn("secret", caught.exception.message)

    def test_invoke_cli_strips_provider_tokens(self) -> None:
        finished = subprocess.CompletedProcess(["motrix"], 0, "{}", "")
        with mock.patch.object(motrix_module.subprocess, "run", return_value=finished) as run:
            self.manager._invoke_cli(
                self.native,
                ["--json", "stats"],
                env={"PATH": "x", "DROPBOX_ACCESS_TOKEN": "secret", "SAFE": "1"},
                timeout=8.0,
            )
        kwargs = run.call_args.kwargs
        self.assertNotIn("DROPBOX_ACCESS_TOKEN", kwargs["env"])
        self.assertEqual(kwargs["env"]["SAFE"], "1")
        self.assertEqual(kwargs["timeout"], 8.0)
        self.assertFalse(kwargs["check"])

    def test_driver_start_poll_pause_resume_cancel(self) -> None:
        output = self.root / "dl" / "ulr-benchmark-test.bin"
        task = DownloadTask(
            url=self.url,
            download_dir=self.root / "dl",
            filename="ulr-benchmark-test.bin",
            connections=4,
            headers=[("Referer", "https://example.com/")],
        )
        log: list[list[str]] = []
        state = {"list_status": "running"}

        def fake_invoke(
            self: MotrixManager,
            executable: Path,
            args: list[str],
            *,
            env: object = None,
            timeout: float = 20.0,
        ) -> subprocess.CompletedProcess[str]:
            log.append(list(args))
            if args[1] == "add":
                return subprocess.CompletedProcess(args, 0, '{"id": "task-99"}', "")
            if args[1] == "list":
                return subprocess.CompletedProcess(
                    args,
                    0,
                    '{"tasks": [{"id": "task-99", "status": "%s"}]}' % state["list_status"],
                    "",
                )
            return subprocess.CompletedProcess(args, 0, '{"ok": true}', "")

        driver = self.manager.create_benchmark_driver(
            task, executable=self.native, output_path=output
        )
        with mock.patch.object(MotrixManager, "_invoke_cli", fake_invoke):
            driver.start()
            self.assertIn("--save-dir", log[0])
            self.assertIn("--header", log[0])
            self.assertEqual(driver.poll(), ("running", None))
            driver.interrupt()
            driver.resume()
            state["list_status"] = "error"
            driver._next_poll = 0.0
            polled = driver.poll()
            self.assertEqual(polled[0], "failed")
            self.assertIn("download error", polled[1] or "")
            driver.cancel()
            driver.cancel()  # Idempotent; only one remove command is sent.
            driver.close()
        pause_calls = [item for item in log if item[1] == "pause"]
        resume_calls = [item for item in log if item[1] == "resume"]
        remove_calls = [item for item in log if item[1] == "remove"]
        self.assertEqual(pause_calls, [["--json", "pause", "task-99"]])
        self.assertEqual(resume_calls, [["--json", "resume", "task-99"]])
        self.assertEqual(remove_calls, [["--json", "remove", "task-99"]])
        self.assertTrue(driver.supports_resume)

    def test_driver_without_task_id_cannot_pause_or_remove(self) -> None:
        output = self.root / "dl" / "ulr-benchmark-test.bin"
        task = DownloadTask(url=self.url, download_dir=self.root / "dl", filename="ulr-benchmark-test.bin")

        def fake_invoke(self: MotrixManager, executable: Path, args: list[str], **kwargs: object):
            return subprocess.CompletedProcess(args, 0, '{"accepted": true}', "")

        driver = self.manager.create_benchmark_driver(
            task, executable=self.native, output_path=output
        )
        with mock.patch.object(MotrixManager, "_invoke_cli", fake_invoke):
            driver.start()
            self.assertIn("did not return a task id", " ".join(driver.notes()))
            with self.assertRaises(ManagerError) as caught:
                driver.interrupt()
            self.assertEqual(caught.exception.code, "motrix_task_id_missing")
            driver.cancel()  # No id: no remove call, no crash.
            driver.close()


class NewManagerAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-new-managers-")
        self.root = Path(self._temp.name)
        self.empty = self.root / "empty"
        self.empty.mkdir()
        self.env = {
            "ProgramFiles": str(self.root / "pf"),
            "ProgramFiles(x86)": str(self.root / "pf86"),
            "LOCALAPPDATA": str(self.root / "lad"),
            "APPDATA": str(self.root / "ad"),
            "USERPROFILE": str(self.root / "home"),
            "PATH": str(self.empty),
        }
        self.exe = _touch(self.root / "manager.exe")
        self.url = "https://cdn.example.com/file.zip?Expires=1&Signature=abc"

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _task(self, **overrides: object) -> DownloadTask:
        data: dict[str, object] = {
            "url": self.url,
            "download_dir": self.root / "dl",
            "filename": "chosen file.zip",
            "connections": 6,
            "headers": [("Referer", "https://example.com/"), ("User-Agent", "TestUA 1.0")],
        }
        data.update(overrides)
        return DownloadTask(**data)  # type: ignore[arg-type]

    def test_detection_finds_new_manager_executables(self) -> None:
        pf = Path(self.env["ProgramFiles"])
        lad = Path(self.env["LOCALAPPDATA"])
        home = Path(self.env["USERPROFILE"])
        gopeed = _touch(lad / "Programs" / "Gopeed" / "gopeed.exe")
        xdm = _touch(pf / "XDM" / "xdm-app.exe")
        aria2next = _touch(lad / "Microsoft" / "WinGet" / "Links" / "aria2-next.exe")
        abdm = _touch(lad / "ABDownloadManager" / "ABDownloadManagerCli.exe")
        rayburst = _touch(pf / "Rayburst" / "Rayburst.exe")
        brisk = _touch(pf / "Brisk" / "brisk.exe")
        plexo = _touch(lad / "Programs" / "Plexo" / "plexo.exe")
        varia = _touch(pf / "Varia" / "variamain.exe")
        surge = _touch(lad / "Microsoft" / "WinGet" / "Links" / "surge.exe")
        cyberdrop = _touch(home / ".local" / "bin" / "cyberdrop-dl.exe")
        checks = (
            (find_gopeed_executable, gopeed),
            (find_xdm_executable, xdm),
            (find_aria2_next_executable, aria2next),
            (find_abdm_executable := abdm_module.find_abdm_executable, abdm),
            (find_rayburst_executable, rayburst),
            (find_brisk_executable, brisk),
            (find_plexo_executable, plexo),
            (find_varia_executable, varia),
            (find_surge_executable, surge),
            (find_cyberdrop_executable, cyberdrop),
        )
        for finder, expected in checks:
            with self.subTest(finder=finder.__module__):
                self.assertEqual(finder(env=self.env, use_registry=False), expected)
        for manager_id in ("gopeed", "xdm", "aria2next", "abdm", "rayburst", "brisk", "plexo", "varia", "surge", "cyberdrop"):
            with self.subTest(manager_id=manager_id):
                info = get_manager_info(manager_id, env=self.env, use_registry=False)
                self.assertTrue(info.ready, manager_id)
                display = manager_display_name(manager_id)
                if manager_id in {"varia", "cyberdrop"}:
                    self.assertIn("(untested)", display)
                else:
                    self.assertNotIn("(untested)", display)

    def test_cyberdrop_detects_python313_user_scripts_layout(self) -> None:
        exe = _touch(
            Path(self.env["APPDATA"]) / "Python" / "Python313" / "Scripts" / "cyberdrop-dl.exe"
        )
        env = {**self.env, "USERPROFILE": str(self.empty), "LOCALAPPDATA": str(self.empty)}
        info = get_manager_info("cyberdrop", env=env, use_registry=False)
        self.assertTrue(info.ready)
        self.assertEqual(info.executable, exe)
        self.assertEqual(info.source, "detected")

    def test_gopeed_desktop_app_is_detected_but_not_usable(self) -> None:
        def fake_pe(path: Path, subsystem: int) -> Path:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = bytearray(512)
            data[0:2] = b"MZ"
            data[0x3C:0x40] = (0x80).to_bytes(4, "little")
            data[0x80:0x84] = b"PE\x00\x00"
            data[0x80 + 92 : 0x80 + 94] = subsystem.to_bytes(2, "little")
            path.write_bytes(bytes(data))
            return path

        gui = fake_pe(Path(self.env["LOCALAPPDATA"]) / "Programs" / "Gopeed" / "gopeed.exe", 2)
        self.assertTrue(gopeed_module._is_gui_executable(gui))
        info = get_manager_info("gopeed", env=self.env, use_registry=False)
        self.assertTrue(info.installed)
        self.assertFalse(info.ready)
        self.assertIsNone(info.executable)
        self.assertEqual(info.detected_path, gui)
        self.assertIn("needs the Gopeed CLI", info.message)
        cli = fake_pe(self.root / "cli" / "gopeed.exe", 3)
        self.assertFalse(gopeed_module._is_gui_executable(cli))
        cli_env = {**self.env, "PATH": str(cli.parent)}
        cli_info = get_manager_info("gopeed", env=cli_env, use_registry=False)
        self.assertTrue(cli_info.ready)
        self.assertEqual(cli_info.executable, cli)
        with self.assertRaises(ManagerError) as caught:
            GopeedManager().send(self._task(), executable=gui)
        self.assertEqual(caught.exception.code, "gopeed_cli_required")
        with self.assertRaises(ManagerError) as benchmark_error:
            GopeedManager().create_benchmark_driver(
                self._task(filename="out.bin"), executable=gui, output_path=self.root / "dl" / "out.bin"
            )
        self.assertEqual(benchmark_error.exception.code, "gopeed_cli_required")
        self.assertIn("Gopeed CLI", GopeedManager().benchmark_setup_note(gui))
        self.assertEqual(GopeedManager().benchmark_setup_note(cli), "")
        with self.assertRaises(ManagerError) as preflight_error:
            GopeedManager().preflight_benchmark(gui)
        self.assertEqual(preflight_error.exception.code, "gopeed_cli_required")
        GopeedManager().preflight_benchmark(cli)

    def test_new_command_builders_and_validation(self) -> None:
        task = self._task()
        directory = task.download_dir
        gopeed = build_gopeed_command(self.exe, task.url, download_dir=directory, connections=5)
        self.assertEqual(gopeed[0], str(self.exe))
        self.assertEqual(gopeed[gopeed.index("-D") + 1], str(directory.resolve()))
        self.assertEqual(gopeed[gopeed.index("-C") + 1], "5")
        self.assertNotIn("--format", gopeed)
        self.assertEqual(len(gopeed), 6)
        self.assertEqual(gopeed[-1], task.url)
        with self.assertRaises(ManagerError) as caught:
            build_gopeed_command(self.exe, task.url, download_dir=directory, connections=17)
        self.assertEqual(caught.exception.code, "bad_connections")

        xdm = build_xdm_command(
            self.exe,
            task.url,
            download_dir=directory,
            filename="bad?.zip",
            connections=6,
            headers=task.headers,
            overwrite=True,
        )
        self.assertEqual(xdm[:2], [str(self.exe), "--headless"])
        self.assertEqual(xdm[xdm.index("-o") + 1], str(directory.resolve()))
        self.assertEqual(xdm[xdm.index("-f") + 1], "bad_.zip")
        self.assertEqual(xdm[xdm.index("-s") + 1], "6")
        self.assertIn("--overwrite", xdm)
        self.assertIn("--quiet", xdm)
        self.assertIn("Referer: https://example.com/", xdm)
        self.assertIn("User-Agent: TestUA 1.0", xdm)
        self.assertEqual(xdm[-1], task.url)

        abdm = build_abdm_command(self.exe, task.url, download_dir=directory, filename="bad?.zip")
        self.assertEqual(abdm[:5], [str(self.exe), "download", "add", "http", "--link"])
        self.assertEqual(abdm[abdm.index("--link") + 1], task.url)
        self.assertEqual(abdm[abdm.index("--folder") + 1], str(directory.resolve()))
        self.assertEqual(abdm[abdm.index("--name") + 1], "bad_.zip")
        self.assertIn("--start", abdm)

        surge = build_surge_command(self.exe, task.url, download_dir=directory)
        self.assertEqual(surge, [str(self.exe), "add", task.url, "--output", str(directory.resolve())])
        cyberdrop = build_cyberdrop_command(self.exe, task.url, download_dir=directory)
        self.assertEqual(
            cyberdrop,
            [str(self.exe), "download", "--download-folder", str(directory.resolve()), "--no-update-check", task.url],
        )

        uri = build_varia_uri(task)
        parsed = urlsplit(uri)
        params = parse_qs(parsed.query)
        self.assertEqual((parsed.scheme, parsed.netloc, parsed.path), ("varia", "download", ""))
        self.assertEqual(params["url"], [task.url])
        self.assertEqual(params["type"], ["regular"])
        self.assertEqual(params["filename"], ["chosen file.zip"])
        with self.assertRaises(ManagerError):
            build_varia_uri(self._task(url="file:///C:/secret.txt"))

    def test_process_handoff_adapters_pass_arguments_and_clean_env(self) -> None:
        cases = (
            (GopeedManager(), "Gopeed command line (-D / -C)", False),
            (XdmManager(), "XDM headless command line", True),
            (Aria2NextManager(), "Aria2 Next command line", True),
        )
        for manager, expected_mode, has_headers in cases:
            calls: list[tuple[list[str], dict[str, object]]] = []

            def fake_popen(command: list[str], **kwargs: object) -> object:
                calls.append((command, kwargs))
                return object()

            with self.subTest(manager=manager.id), mock.patch.object(subprocess, "Popen", fake_popen):
                result = manager.send(
                    self._task(), executable=self.exe, env={"PATH": "x", "GOFILE_TOKEN": "secret"}
                )
            self.assertEqual(result.mode, expected_mode)
            expected_destination = (self.root / "dl").resolve()
            if manager.id != "gopeed":
                expected_destination = expected_destination / "chosen file.zip"
            self.assertEqual(result.destination, expected_destination)
            command, kwargs = calls[0]
            self.assertNotIn("GOFILE_TOKEN", kwargs["env"])  # type: ignore[operator]
            self.assertEqual(command[-1], self.url)
            if has_headers:
                self.assertTrue(
                    any("Referer: https://example.com/" in part for part in command)
                )
            self.assertFalse(any("not live-tested" in note.lower() for note in result.notes))
        # Gopeed does not accept a filename or headers.
        calls.clear()
        with mock.patch.object(subprocess, "Popen", fake_popen):
            result = GopeedManager().send(self._task(), executable=self.exe)
        command, _kwargs = calls[0]
        self.assertNotIn("-f", command)
        self.assertNotIn("--format", command)
        self.assertEqual(command[command.index("-C") + 1], "6")
        self.assertTrue(any("filename" in note.lower() for note in result.notes))
        self.assertTrue(any("headers" in note.lower() for note in result.notes))

    def test_gopeed_xdm_and_aria2next_benchmark_drivers(self) -> None:
        output = self.root / "dl" / "ulr-benchmark-test.bin"
        task = self._task(filename="ulr-benchmark-test.bin", headers=())
        gopeed = GopeedManager().create_benchmark_driver(
            task, executable=self.exe, output_path=output
        )
        self.assertTrue(gopeed.needs_process_exit)
        self.assertFalse(gopeed.supports_resume)
        self.assertEqual(gopeed.command[:2], [str(self.exe), "-D"])
        self.assertEqual(gopeed.command[-1], task.url)
        gopeed.close()

        xdm = XdmManager().create_benchmark_driver(
            task, executable=self.exe, output_path=output
        )
        self.assertTrue(xdm.needs_process_exit)
        self.assertFalse(xdm.supports_resume)
        self.assertIn("--overwrite", xdm.command)
        self.assertIn("-f", xdm.command)
        self.assertEqual(xdm.command[xdm.command.index("-f") + 1], output.name)
        xdm.close()

        aria_next = Aria2NextManager().create_benchmark_driver(
            task, executable=self.exe, output_path=output
        )
        self.assertTrue(aria_next.needs_process_exit)
        self.assertTrue(aria_next.supports_resume)
        self.assertIn("--continue=true", aria_next.command)
        self.assertNotIn("--auto-save-interval=1", aria_next.command)
        self.assertIn("--state-save-interval=1", aria_next.command)
        expected_state = (self.root / "dl").resolve() / ".aria2next-state"
        self.assertIn(f"--state-dir={expected_state}", aria_next.command)
        self.assertIn("--out=ulr-benchmark-test.bin", aria_next.command)
        aria_next.close()

    def test_abdm_cli_handoff_success_failure_and_timeout(self) -> None:
        calls: list[tuple[list[str], dict[str, object]]] = []

        def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, "42\n", "")

        with mock.patch.object(subprocess, "run", fake_run):
            result = AbdmManager().send(
                self._task(), executable=self.exe, env={"PATH": "x", "GOFILE_TOKEN": "secret"}
            )
        self.assertEqual(result.mode, "AB Download Manager CLI")
        self.assertIn("task 42", result.message)
        self.assertEqual(result.destination, (self.root / "dl").resolve() / "chosen file.zip")
        command, kwargs = calls[0]
        self.assertIn("--start", command)
        self.assertNotIn("GOFILE_TOKEN", kwargs["env"])  # type: ignore[operator]
        self.assertTrue(any("headers" in note.lower() for note in result.notes))

        with mock.patch.object(
            subprocess, "run", return_value=subprocess.CompletedProcess(["x"], 2, "", "error token=hidden-value")
        ):
            with self.assertRaises(ManagerError) as caught:
                AbdmManager().send(self._task(), executable=self.exe)
        self.assertEqual(caught.exception.code, "abdm_command_failed")
        self.assertNotIn("hidden-value", caught.exception.message)
        self.assertIn("ABDownloadManagerCli.exe", caught.exception.hint or "")

        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired(["x"], 30)):
            with self.assertRaises(ManagerError) as timeout:
                AbdmManager().send(self._task(), executable=self.exe)
        self.assertEqual(timeout.exception.code, "abdm_timeout")

    def test_rayburst_and_cyberdrop_process_handoffs(self) -> None:
        calls: list[tuple[list[str], dict[str, object]]] = []

        def fake_popen(command: list[str], **kwargs: object) -> object:
            calls.append((command, kwargs))
            return object()

        with mock.patch.object(subprocess, "Popen", fake_popen):
            ray = RayburstManager().send(
                self._task(), executable=self.exe, env={"PATH": "x", "GOFILE_TOKEN": "secret"}
            )
            cyber = CyberdropManager().send(
                self._task(), executable=self.exe, env={"PATH": "x", "GOFILE_TOKEN": "secret"}
            )
        self.assertEqual(calls[0][0], [str(self.exe), self.url])
        self.assertNotIn("GOFILE_TOKEN", calls[0][1]["env"])  # type: ignore[operator]
        self.assertEqual(ray.mode, "Rayburst external-input argument")
        self.assertIsNone(ray.destination)
        self.assertIn("add-download", ray.message)
        self.assertEqual(cyber.mode, "Cyberdrop-DL CLI download")
        self.assertEqual(cyber.destination, (self.root / "dl").resolve())
        self.assertEqual(calls[1][0][:2], [str(self.exe), "download"])
        self.assertIn("--download-folder", calls[1][0])
        self.assertIn("--no-update-check", calls[1][0])
        self.assertNotIn("GOFILE_TOKEN", calls[1][1]["env"])  # type: ignore[operator]

    def test_surge_add_handoff_success_failure_and_timeout(self) -> None:
        calls: list[tuple[list[str], dict[str, object]]] = []

        def fake_run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, 0, "Input 1: queued \"abc\"\n", "")

        with mock.patch.object(subprocess, "run", fake_run):
            result = SurgeManager().send(
                self._task(), executable=self.exe, env={"PATH": "x", "GOFILE_TOKEN": "secret"}
            )
        command, kwargs = calls[0]
        self.assertEqual(result.mode, "Surge CLI add")
        self.assertEqual(command[:3], [str(self.exe), "add", self.url])
        self.assertIn("--output", command)
        self.assertNotIn("GOFILE_TOKEN", kwargs["env"])  # type: ignore[operator]
        self.assertEqual(result.destination, (self.root / "dl").resolve())
        self.assertTrue(any("filename" in note for note in result.notes))

        with mock.patch.object(
            subprocess, "run", return_value=subprocess.CompletedProcess(["x"], 1, "", "cannot connect token=hidden-value")
        ):
            with self.assertRaises(ManagerError) as caught:
                SurgeManager().send(self._task(), executable=self.exe)
        self.assertEqual(caught.exception.code, "surge_command_failed")
        self.assertNotIn("hidden-value", caught.exception.message)
        self.assertIn("surge server", caught.exception.hint or "")
        with mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired(["x"], 20)):
            with self.assertRaises(ManagerError) as timeout:
                SurgeManager().send(self._task(), executable=self.exe)
        self.assertEqual(timeout.exception.code, "surge_timeout")

    def test_brisk_bridge_payload_rejection_and_not_running(self) -> None:
        records: list[dict[str, object]] = []
        captured = {"value": True}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                records.append(json.loads(self.rfile.read(length).decode("utf-8")))
                body = json.dumps({"captured": captured["value"]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            task = DownloadTask(
                url=self.url,
                download_dir=self.root / "dl",
                filename="chosen file.zip",
                headers=[("Referer", "https://example.com/"), ("User-Agent", "TestUA 1.0"), ("Accept", "*/*")],
            )
            with mock.patch.object(brisk_module, "BRISK_PORT", port), mock.patch.object(
                brisk_module, "wait_for_tcp", return_value=True
            ):
                result = BriskManager().send(task, executable=self.exe)
            self.assertEqual(result.mode, "Brisk browser-extension bridge")
            payload = records[0]
            self.assertEqual(payload["extensionVersion"], "1.5.0")
            self.assertEqual(payload["type"], "single")
            data = payload["data"]
            self.assertEqual(data["url"], self.url)  # type: ignore[index]
            self.assertEqual(data["suggestedName"], "chosen file.zip")  # type: ignore[index]
            self.assertEqual(data["refererHeader"], "https://example.com/")  # type: ignore[index]
            self.assertEqual(data["userAgent"], "TestUA 1.0")  # type: ignore[index]
            self.assertNotIn("cookie", data)  # type: ignore[operator]
            self.assertTrue(any("other HTTP headers" in note for note in result.notes))

            captured["value"] = False
            with mock.patch.object(brisk_module, "BRISK_PORT", port), mock.patch.object(
                brisk_module, "wait_for_tcp", return_value=True
            ):
                with self.assertRaises(ManagerError) as rejected:
                    BriskManager().send(task, executable=self.exe)
            self.assertEqual(rejected.exception.code, "brisk_rejected")

            launched: list[object] = []
            with mock.patch.object(brisk_module, "wait_for_tcp", return_value=False), mock.patch.object(
                brisk_module.subprocess,
                "Popen",
                side_effect=lambda command, **kwargs: launched.append((command, kwargs)) or object(),
            ), mock.patch.object(brisk_module, "_post_json", side_effect=brisk_module._BriskUnavailable("down")):
                with self.assertRaises(ManagerError) as missing:
                    BriskManager().send(task, executable=self.exe, env={"PATH": "x", "GOFILE_TOKEN": "secret"})
            self.assertEqual(missing.exception.code, "brisk_not_running")
            self.assertEqual(len(launched), 1)
            self.assertNotIn("GOFILE_TOKEN", launched[0][1]["env"])  # type: ignore[index]
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_plexo_bridge_add_confirm_reject_and_not_running(self) -> None:
        records: list[tuple[str, dict[str, object] | None]] = []
        reject_add = {"value": False}

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code: int, payload: object) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/ping":
                    self._send(200, {"app": "plexo", "version": "1.0", "api": 1})
                else:
                    self._send(404, {})

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else None
                records.append((self.path, body))
                if self.path == "/add":
                    if reject_add["value"]:
                        self._send(422, {"reason": "blocked https://example.com/x?token=hidden-value"})
                    else:
                        self._send(200, {"token": "token-123"})
                elif self.path == "/confirm" and body == {"token": "token-123"}:
                    self._send(200, {})
                else:
                    self._send(410, {})

            def log_message(self, *_args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            task = DownloadTask(
                url=self.url,
                download_dir=self.root / "dl",
                filename="chosen file.zip",
            )
            with mock.patch.object(plexo_module, "PLEXO_PORTS", (port,)):
                result = PlexoManager().send(task, executable=self.exe)
            self.assertEqual(result.mode, "Plexo local browser bridge")
            self.assertEqual([path for path, _body in records], ["/add", "/confirm"])
            self.assertEqual(records[0][1], {"url": self.url, "fileName": "chosen file.zip"})
            self.assertEqual(records[1][1], {"token": "token-123"})
            self.assertIn("pending", result.message.lower())
            records.clear()
            reject_add["value"] = True
            with mock.patch.object(plexo_module, "PLEXO_PORTS", (port,)):
                with self.assertRaises(ManagerError) as rejected:
                    PlexoManager().send(task, executable=self.exe)
            self.assertEqual(rejected.exception.code, "plexo_rejected")
            self.assertNotIn("hidden-value", rejected.exception.message)
            with mock.patch.object(plexo_module, "_ping", return_value=False), mock.patch.object(
                plexo_module, "_wait_for_plexo", return_value=None
            ):
                with self.assertRaises(ManagerError) as missing:
                    PlexoManager().send(task, executable=self.exe)
            self.assertEqual(missing.exception.code, "plexo_not_running")
            launched: list[tuple[list[str], dict[str, object]]] = []
            with mock.patch.object(
                subprocess,
                "Popen",
                side_effect=lambda command, **kwargs: launched.append((command, kwargs)) or object(),
            ):
                plexo_module._launch_plexo(self.exe, {"PATH": "x", "GOFILE_TOKEN": "secret"})
            self.assertEqual(launched[0][0], [str(self.exe)])
            self.assertEqual(launched[0][1]["cwd"], self.exe.parent)
            self.assertNotIn("GOFILE_TOKEN", launched[0][1]["env"])  # type: ignore[operator]
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_varia_tcp_handoff_payload(self) -> None:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        received: list[bytes] = []

        def serve() -> None:
            try:
                connection, _address = server.accept()
                with connection:
                    chunks: list[bytes] = []
                    while True:
                        chunk = connection.recv(4096)
                        if not chunk:
                            break
                        chunks.append(chunk)
                    received.append(b"".join(chunks))
            finally:
                server.close()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        task = self._task()
        with mock.patch.object(varia_module, "VARIA_PORT", port), mock.patch.object(
            varia_module, "wait_for_tcp", return_value=True
        ):
            result = VariaManager().send(task, executable=self.exe)
        thread.join(timeout=3)
        self.assertEqual(result.mode, "Varia local varia:// handoff")
        self.assertEqual(len(received), 1)
        payload = json.loads(received[0].decode("utf-8"))
        self.assertIsInstance(payload, list)
        self.assertEqual(len(payload), 1)
        uri = urlsplit(payload[0])
        self.assertEqual((uri.scheme, uri.netloc), ("varia", "download"))
        params = parse_qs(uri.query)
        self.assertEqual(params["url"], [self.url])
        self.assertEqual(params["type"], ["regular"])
        self.assertEqual(params["filename"], ["chosen file.zip"])

    def test_downthemall_is_detected_but_copy_only(self) -> None:
        profile = Path(self.env["APPDATA"]) / "Mozilla" / "Firefox" / "Profiles" / "test.default"
        extension_file = _touch(profile / "extensions.json")
        extension_file.write_text(
            json.dumps({"addons": [{"id": "dtalite@downthemall.org"}]}), encoding="utf-8"
        )
        info = get_manager_info("downthemall", env=self.env, use_registry=False)
        self.assertTrue(info.installed)
        self.assertFalse(info.ready)
        self.assertIsNone(info.executable)
        self.assertEqual(info.detected_path, extension_file)
        self.assertEqual(info.source, "detected")
        self.assertIn("extension-only", info.message.lower())
        manual = get_manager_info(
            "downthemall", manual_path=str(self.exe), env=self.env, use_registry=False
        )
        self.assertFalse(manual.ready)
        self.assertIsNone(manual.executable)
        missing = get_manager_info(
            "downthemall", env={"APPDATA": str(self.empty), "LOCALAPPDATA": str(self.empty)}, use_registry=False
        )
        self.assertFalse(missing.installed)
        self.assertIn("Copy URL", missing.message)
        with self.assertRaises(ManagerError) as caught:
            send_with_manager(
                "downthemall", self._task(), manual_path=str(self.exe), env=self.env, use_registry=False
            )
        self.assertEqual(caught.exception.code, "handoff_unsupported")

    def test_benchmark_unsupported_for_non_benchmark_managers(self) -> None:
        output = self.root / "dl" / "out.bin"
        for manager_id in ("rayburst", "abdm", "brisk", "plexo", "varia", "surge", "cyberdrop", "downthemall"):
            with self.subTest(manager_id=manager_id):
                manager = get_manager(manager_id)
                with self.assertRaises(ManagerError) as caught:
                    manager.preflight_benchmark(self.exe)
                self.assertEqual(caught.exception.code, "benchmark_unsupported")
                with self.assertRaises(ManagerError) as caught2:
                    manager.create_benchmark_driver(
                        self._task(filename="out.bin"), executable=self.exe, output_path=output
                    )
                self.assertEqual(caught2.exception.code, "benchmark_unsupported")

    def test_queue_drivers_for_new_managers(self) -> None:
        download_dir = self.root / "dl"
        output = download_dir / "chosen file.zip"
        common = {
            "executable": self.exe,
            "url": self.url,
            "output_path": output,
            "download_dir": download_dir,
            "filename": "chosen file.zip",
            "connections": 4,
            "env": {"PATH": "x", "GOFILE_TOKEN": "secret"},
            "use_registry": False,
        }
        aria_next = create_queue_driver("aria2next", **common)
        self.assertIsInstance(aria_next, Aria2QueueDriver)
        self.assertEqual(aria_next.manager_id, "aria2next")
        self.assertEqual(aria_next.command[0], str(self.exe))
        self.assertTrue(aria_next.supports_pause and aria_next.supports_resume)
        self.assertTrue(any("aria2-next" in note for note in aria_next.notes()))
        self.assertNotIn("GOFILE_TOKEN", aria_next.env)
        self.assertIn("--state-save-interval=1", aria_next.command)
        self.assertNotIn("--auto-save-interval=1", aria_next.command)
        limited_next = create_queue_driver(
            "aria2next", **{**common, "max_download_limit_kib": 512}
        )
        self.assertIn("--max-download-limit=524288", limited_next.command)

        xdm = create_queue_driver("xdm", **common)
        self.assertIsInstance(xdm, XdmQueueDriver)
        self.assertEqual(xdm.manager_id, "xdm")
        self.assertIn("--headless", xdm.command)
        self.assertEqual(xdm.command[xdm.command.index("-f") + 1], "chosen file.zip")
        self.assertFalse(xdm.supports_pause or xdm.supports_resume)
        self.assertTrue(xdm.supports_cancel and xdm.cleanup_on_cancel)
        self.assertNotIn("GOFILE_TOKEN", xdm.env)

        for manager_id in ("gopeed", "abdm", "brisk", "plexo", "varia", "surge", "cyberdrop"):
            with self.subTest(manager_id=manager_id):
                driver = create_queue_driver(manager_id, **common)
                self.assertIsInstance(driver, HandoffQueueDriver)
                self.assertEqual(driver.manager_id, manager_id)
                self.assertTrue(driver.untracked)
                self.assertFalse(driver.tracks_progress or driver.tracks_completion)
                self.assertTrue(any("Mark done" in note for note in driver.notes()))
                sent = HandoffResult(
                    manager_id=manager_id,
                    manager_name=driver._manager.name,
                    mode="test",
                    destination=None,
                    message="sent",
                    notes=("Manager-specific queue caveat.",),
                )
                with mock.patch.object(driver._manager, "send", return_value=sent) as send:
                    driver.start()
                send.assert_called_once()
                self.assertIn("Manager-specific queue caveat.", driver.notes())
                with self.assertRaises(ManagerError) as caught:
                    driver.cancel()
                self.assertEqual(caught.exception.code, "cancel_unsupported")

        with self.assertRaises(ManagerError) as caught:
            create_queue_driver("downthemall", **common)
        self.assertEqual(caught.exception.code, "manager_unavailable")

    def test_queue_row_pause_action_follows_manager_capability(self) -> None:
        from types import SimpleNamespace

        from vikingfile_resolver.queue_rows import QueuePanelRowsMixin

        class Host(QueuePanelRowsMixin):
            def _run_action(self, result: object) -> None:
                return None

        host = Host()

        def labels(manager_id: str, *, tracking: bool = True) -> list[str]:
            item = SimpleNamespace(
                id="item-1",
                status="Downloading",
                manager_id=manager_id,
                tracking=tracking,
            )
            return [
                text
                for text, _command, _primary, _tone in host._action_buttons_for(item)  # type: ignore[arg-type]
            ]

        self.assertEqual(labels("aria2next"), ["Pause", "Cancel", "Remove"])
        self.assertEqual(labels("aria2"), ["Pause", "Cancel", "Remove"])
        self.assertEqual(labels("xdm"), ["Cancel", "Remove"])
        self.assertEqual(labels("gopeed", tracking=False), ["Mark done", "Cancel", "Remove"])
        self.assertEqual(
            labels("aria2next", tracking=False), ["Mark done", "Cancel", "Remove"]
        )


if __name__ == "__main__":
    unittest.main()
