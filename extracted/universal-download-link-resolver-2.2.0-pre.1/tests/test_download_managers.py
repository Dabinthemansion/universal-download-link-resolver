"""Independent tests for each download-manager adapter and shared safety rules.

No installed manager is needed. External programs are stubbed or replaced by
temporary files, so each manager class is tested on its own. Live aria2c
benchmark tests live in tests/test_benchmark.py.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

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
from vikingfile_resolver.download_managers import aria2 as aria2_module
from vikingfile_resolver.download_managers import fdm as fdm_module
from vikingfile_resolver.download_managers import idm as idm_module
from vikingfile_resolver.download_managers import jdownloader as jd_module
from vikingfile_resolver.download_managers import motrix as motrix_module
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
from vikingfile_resolver.queue_drivers import JDownloaderQueueDriver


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
        self.assertEqual(manager_ids(), ("fdm", "idm", "aria2", "jdownloader", "motrix"))
        self.assertIsInstance(get_manager("fdm"), FdmManager)
        self.assertIsInstance(get_manager("idm"), IdmManager)
        self.assertIsInstance(get_manager("aria2"), Aria2Manager)
        self.assertIsInstance(get_manager("jdownloader"), JDownloaderManager)
        self.assertIsInstance(get_manager("motrix"), MotrixManager)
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
        self.assertFalse(idm.live_verified)
        self.assertTrue(fdm.live_verified)
        self.assertEqual(manager_display_name("idm"), "Internet Download Manager (untested)")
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
        self.assertTrue(any("not live-tested" in note for note in result.notes))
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

    def test_idm_queue_driver_notes_untested(self) -> None:
        from vikingfile_resolver.queue_drivers import IdmQueueDriver

        driver = IdmQueueDriver(
            self.exe,
            self.url,
            output_path=self.root / "out.bin",
            download_dir=self.root / "dl",
            filename="out.bin",
        )
        notes = " ".join(driver.notes())
        self.assertIn("not live-tested", notes)
        self.assertIn("Pause, resume and cancel", notes)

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
        self.assertIn("not live-tested", notes)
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


if __name__ == "__main__":
    unittest.main()
