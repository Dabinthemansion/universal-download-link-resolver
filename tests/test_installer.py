"""Tests for the installer and uninstaller.

Engine tests use temporary folders, a temporary Start Menu folder and a
temporary registry key. They do not install the app for the real user.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from vikingfile_resolver import __app_name__, __version__, installer


def make_source(root: Path, data: bytes = b"internal data") -> Path:
    source = root / "source" / __app_name__
    (source / "_internal").mkdir(parents=True, exist_ok=True)
    (source / installer.EXE_NAME).write_bytes(b"MZ fake app")
    (source / "_internal" / "data.bin").write_bytes(data)
    (source / installer.INSTALLER_LAUNCHER_NAME).write_text(
        f'@echo off\nstart "" "%~dp0{installer.EXE_NAME}" --install\n',
        encoding="utf-8",
    )
    return source


def make_env(root: Path) -> dict[str, str]:
    return {
        "LOCALAPPDATA": str(root / "LocalAppData"),
        "APPDATA": str(root / "AppData"),
        "ProgramFiles": str(root / "Program Files"),
        "ProgramData": str(root / "ProgramData"),
        "SystemRoot": str(root / "Windows"),
        "USERPROFILE": str(root / "User"),
    }


class InstallerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="ulr-installer-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = make_env(self.root)
        self.source = make_source(self.root)
        self.target = self.root / "Apps" / __app_name__
        self.registry_subkey = (
            rf"Software\ULR Installer Tests\{uuid.uuid4().hex}"
        )
        self.addCleanup(self._cleanup_registry)

    def _cleanup_registry(self) -> None:
        import winreg

        for subkey in (
            self.registry_subkey,
            self.registry_subkey.rsplit("\\", 1)[0],
        ):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, subkey)
            except OSError:
                pass

    def _install(self, target: Path | None = None, **overrides):
        options = {
            "env": self.env,
            "registry_subkey": self.registry_subkey,
        }
        options.update(overrides)
        return installer.install_app(
            self.source,
            self.target if target is None else target,
            installer.SCOPE_CURRENT,
            **options,
        )

    def _wait_for_removal(self, path: Path, timeout: float = 12.0) -> None:
        deadline = time.monotonic() + timeout
        while path.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(path.exists(), f"{path} was not removed")


class DefaultsTests(InstallerTestCase):
    def test_scope_labels_and_default_folders(self) -> None:
        self.assertEqual(installer.SCOPE_CHOICES, (installer.SCOPE_CURRENT, installer.SCOPE_ALL))
        self.assertEqual(installer.SCOPE_LABELS[installer.SCOPE_CURRENT], "Only me (default)")
        self.assertEqual(
            installer.SCOPE_LABELS[installer.SCOPE_ALL], "All users on this computer"
        )
        self.assertEqual(installer.scope_label(installer.SCOPE_CURRENT), "Only me (default)")
        with self.assertRaises(installer.InstallerError):
            installer.scope_label("someone")

        current = installer.default_install_dir(installer.SCOPE_CURRENT, env=self.env)
        self.assertEqual(
            current, self.root / "LocalAppData" / "Programs" / __app_name__
        )
        all_users = installer.default_install_dir(installer.SCOPE_ALL, env=self.env)
        self.assertEqual(all_users, self.root / "Program Files" / __app_name__)
        self.assertEqual(installer.default_install_dir(env=self.env), current)

        self.assertEqual(
            installer.default_shortcut_path(installer.SCOPE_CURRENT, env=self.env),
            self.root
            / "AppData"
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / installer.SHORTCUT_NAME,
        )
        self.assertEqual(
            installer.default_shortcut_path(installer.SCOPE_ALL, env=self.env),
            self.root
            / "ProgramData"
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / installer.SHORTCUT_NAME,
        )
        self.assertEqual(
            installer.app_data_dir(self.env), self.root / "LocalAppData" / __app_name__
        )


class PathTests(InstallerTestCase):
    def test_install_dir_expands_env_vars_quotes_and_allows_an_old_install(self) -> None:
        target = installer.normalize_install_dir(
            r'"%LOCALAPPDATA%\Programs\Custom App"', source=self.source, env=self.env
        )
        self.assertEqual(target, self.root / "LocalAppData" / "Programs" / "Custom App")

        existing = self.root / "Old Install"
        (existing / "_internal").mkdir(parents=True)
        (existing / installer.EXE_NAME).write_bytes(b"old")
        self.assertEqual(
            installer.normalize_install_dir(existing, source=self.source, env=self.env),
            existing,
        )
        empty = self.root / "Empty Folder"
        empty.mkdir()
        self.assertEqual(
            installer.normalize_install_dir(empty, source=self.source, env=self.env),
            empty,
        )

    def test_install_dir_rejects_bad_and_unsafe_folders(self) -> None:
        cases = [
            ("", "Enter an install folder."),
            ("   ", "Enter an install folder."),
            ("relative\\folder", "full folder path"),
            (str(Path(self.root.anchor)), "drive root"),
            (str(self.root / "Windows" / "Tools"), "outside the Windows folder"),
            (str(self.root / "Program Files"), "top-level folder"),
            (str(self.root / "ProgramData"), "top-level folder"),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                with self.assertRaises(installer.InstallerError) as caught:
                    installer.normalize_install_dir(value, source=self.source, env=self.env)
                self.assertIn(expected, str(caught.exception))

        a_file = self.root / "not-a-folder.txt"
        a_file.write_text("x", encoding="utf-8")
        with self.assertRaises(installer.InstallerError) as caught:
            installer.normalize_install_dir(a_file, source=self.source, env=self.env)
        self.assertIn("is a file", str(caught.exception))

        unrelated = self.root / "Unrelated"
        unrelated.mkdir()
        (unrelated / "important.txt").write_text("keep", encoding="utf-8")
        with self.assertRaises(installer.InstallerError) as caught:
            installer.normalize_install_dir(unrelated, source=self.source, env=self.env)
        self.assertIn("not empty", str(caught.exception))
        self.assertEqual((unrelated / "important.txt").read_text(encoding="utf-8"), "keep")

        for value in (
            self.source,
            self.source / "Sub Folder",
            self.source.parent,
        ):
            with self.subTest(overlap=value):
                with self.assertRaises(installer.InstallerError) as caught:
                    installer.normalize_install_dir(value, source=self.source, env=self.env)
                self.assertIn("different from the installer files", str(caught.exception))


class InstallTests(InstallerTestCase):
    def test_current_user_install_and_uninstall(self) -> None:
        result = self._install()
        self.assertEqual(result.target, self.target)
        self.assertEqual(result.scope, installer.SCOPE_CURRENT)
        self.assertEqual(result.shortcut, installer.default_shortcut_path(installer.SCOPE_CURRENT, env=self.env))
        self.assertEqual((self.target / installer.EXE_NAME).read_bytes(), b"MZ fake app")
        self.assertEqual((self.target / "_internal" / "data.bin").read_bytes(), b"internal data")
        self.assertFalse((self.target / installer.INSTALLER_LAUNCHER_NAME).exists())
        launcher = self.target / installer.UNINSTALLER_LAUNCHER_NAME
        self.assertTrue(launcher.is_file())
        launcher_text = launcher.read_bytes().decode("utf-8")
        self.assertIn(f'%~dp0{installer.EXE_NAME}" --uninstall --scope current-user', launcher_text)
        self.assertIn("\r\n", launcher_text)
        self.assertTrue(result.shortcut.is_file())
        self.assertGreater(result.shortcut.stat().st_size, 0)

        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.registry_subkey) as key:
            self.assertEqual(winreg.QueryValueEx(key, "DisplayName")[0], __app_name__)
            self.assertEqual(winreg.QueryValueEx(key, "DisplayVersion")[0], __version__)
            self.assertEqual(winreg.QueryValueEx(key, "InstallLocation")[0], str(self.target))
            uninstall_string = winreg.QueryValueEx(key, "UninstallString")[0]
            self.assertEqual(
                uninstall_string,
                f'"{self.target / installer.EXE_NAME}" --uninstall --scope current-user',
            )
            self.assertEqual(winreg.QueryValueEx(key, "NoModify")[0], 1)
            self.assertEqual(winreg.QueryValueEx(key, "NoRepair")[0], 1)

        data = installer.app_data_dir(self.env)
        (data / "queue").mkdir(parents=True)
        (data / "queue" / "state.json").write_text("{}", encoding="utf-8")
        (data / "logs").mkdir()
        (data / "logs" / "app.log").write_text("log", encoding="utf-8")

        installer.uninstall_app(
            self.target,
            installer.SCOPE_CURRENT,
            remove_data=True,
            env=self.env,
            registry_subkey=self.registry_subkey,
        )
        self.assertFalse(result.shortcut.exists())
        self.assertFalse(installer.uninstall_entry_exists(installer.SCOPE_CURRENT, registry_subkey=self.registry_subkey))
        self.assertFalse(data.exists())
        self._wait_for_removal(self.target)

    def test_upgrade_replaces_old_files_without_leftovers(self) -> None:
        self._install()
        (self.target / "_internal" / "old-version.txt").write_text("old", encoding="utf-8")
        (self.source / "_internal" / "data.bin").write_bytes(b"new version")
        result = self._install()
        self.assertEqual(result.target, self.target)
        self.assertFalse((self.target / "_internal" / "old-version.txt").exists())
        self.assertEqual((self.target / "_internal" / "data.bin").read_bytes(), b"new version")
        siblings = [path.name for path in self.target.parent.iterdir()]
        self.assertEqual(siblings, [self.target.name])

    def test_custom_shortcut_path_is_used(self) -> None:
        shortcut = self.root / "Custom Menu" / "Shortcut.lnk"
        result = self._install(shortcut_path=shortcut)
        self.assertEqual(result.shortcut, shortcut)
        self.assertTrue(shortcut.is_file())
        self.assertFalse(
            installer.default_shortcut_path(installer.SCOPE_CURRENT, env=self.env).exists()
        )

    def test_failed_shortcut_rolls_back_a_new_install(self) -> None:
        with mock.patch.object(
            installer, "create_shortcut", side_effect=installer.InstallerError("Could not create the Start Menu shortcut.")
        ):
            with self.assertRaises(installer.InstallerError) as caught:
                self._install()
        self.assertIn("Start Menu shortcut", str(caught.exception))
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.target.parent.iterdir()), [])
        self.assertFalse(
            installer.uninstall_entry_exists(
                installer.SCOPE_CURRENT, registry_subkey=self.registry_subkey
            )
        )

    def test_failed_upgrade_restores_the_old_install(self) -> None:
        self._install()
        (self.target / "_internal" / "old-version.txt").write_text("old", encoding="utf-8")
        (self.source / "_internal" / "data.bin").write_bytes(b"new version")
        with mock.patch.object(
            installer, "create_shortcut", side_effect=installer.InstallerError("Could not create the Start Menu shortcut.")
        ):
            with self.assertRaises(installer.InstallerError):
                self._install()
        self.assertEqual((self.target / "_internal" / "data.bin").read_bytes(), b"internal data")
        self.assertEqual((self.target / "_internal" / "old-version.txt").read_text(encoding="utf-8"), "old")
        self.assertEqual(
            [path.name for path in self.target.parent.iterdir()], [self.target.name]
        )

    def test_permission_error_has_a_clear_message(self) -> None:
        with mock.patch.object(installer, "_copy_payload", side_effect=PermissionError("denied")):
            with self.assertRaises(installer.InstallerError) as caught:
                self._install()
        self.assertIn("Windows denied access", str(caught.exception))
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_locked_upgrade_tells_the_user_to_close_the_app(self) -> None:
        self._install()
        (self.target / "_internal" / "old-version.txt").write_text("old", encoding="utf-8")
        real_rename = Path.rename

        def locked_rename(path, destination):
            if path == self.target:
                raise PermissionError("in use")
            return real_rename(path, destination)

        with mock.patch.object(Path, "rename", new=locked_rename):
            with self.assertRaises(installer.InstallerError) as caught:
                self._install()
        self.assertIn("Close it, then try again", str(caught.exception))
        self.assertTrue((self.target / "_internal" / "old-version.txt").is_file())
        self.assertEqual([path.name for path in self.target.parent.iterdir()], [self.target.name])

    def test_install_refuses_the_folder_the_app_runs_from(self) -> None:
        self._install()
        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
            sys, "executable", str(self.target / installer.EXE_NAME)
        ):
            with self.assertRaises(installer.InstallerError) as caught:
                self._install()
        self.assertIn("running from that folder", str(caught.exception))


class UninstallTests(InstallerTestCase):
    def test_uninstall_keeps_data_by_default(self) -> None:
        result = self._install()
        data = installer.app_data_dir(self.env)
        data.mkdir(parents=True)
        (data / "preferences.json").write_text("{}", encoding="utf-8")
        installer.uninstall_app(
            self.target,
            installer.SCOPE_CURRENT,
            env=self.env,
            registry_subkey=self.registry_subkey,
        )
        self.assertFalse(result.shortcut.exists())
        self.assertFalse(
            installer.uninstall_entry_exists(
                installer.SCOPE_CURRENT, registry_subkey=self.registry_subkey
            )
        )
        self.assertTrue((data / "preferences.json").is_file())
        self._wait_for_removal(self.target)

    def test_remove_data_uses_the_requesting_user_folder(self) -> None:
        result = self._install()
        requester_data = self.root / "RequesterLocal" / __app_name__
        requester_data.mkdir(parents=True)
        (requester_data / "preferences.json").write_text("{}", encoding="utf-8")
        admin_env = dict(self.env)
        admin_env["LOCALAPPDATA"] = str(self.root / "AdminLocal")
        admin_data = Path(admin_env["LOCALAPPDATA"]) / __app_name__
        admin_data.mkdir(parents=True)
        (admin_data / "preferences.json").write_text("keep", encoding="utf-8")

        installer.uninstall_app(
            self.target,
            installer.SCOPE_CURRENT,
            remove_data=True,
            data_dir=requester_data,
            env=admin_env,
            registry_subkey=self.registry_subkey,
        )
        self.assertFalse(requester_data.exists())
        self.assertEqual((admin_data / "preferences.json").read_text(encoding="utf-8"), "keep")
        self.assertFalse(result.shortcut.exists())
        self._wait_for_removal(self.target)

    def test_cleanup_script_quotes_paths_and_waits_for_a_pid(self) -> None:
        script = installer.cleanup_script(r"C:\It's here\App", wait_for_pid=4321)
        self.assertIn("Set-Location -LiteralPath ([System.IO.Path]::GetTempPath())", script)
        self.assertIn("Wait-Process -Id 4321 -Timeout 60", script)
        self.assertIn(r"Remove-Item -LiteralPath 'C:\It''s here\App' -Recurse -Force", script)
        simple = installer.cleanup_script(r"C:\Temp\App")
        self.assertNotIn("Wait-Process", simple)

    def test_scheduled_cleanup_removes_the_folder(self) -> None:
        target = self.root / "Cleanup Target"
        (target / "_internal").mkdir(parents=True)
        (target / "_internal" / "file.bin").write_bytes(b"x")
        (target / installer.EXE_NAME).write_bytes(b"MZ")
        script = installer.schedule_folder_removal(target, wait_for_pid=0)
        self.assertTrue(script.is_file())
        self._wait_for_removal(target)
        self._wait_for_removal(script)

    def test_scheduled_cleanup_works_when_started_inside_the_folder(self) -> None:
        target = self.root / "Cleanup Target"
        (target / "_internal").mkdir(parents=True)
        (target / "_internal" / "file.bin").write_bytes(b"x")
        previous = os.getcwd()
        try:
            os.chdir(target)
            script = installer.schedule_folder_removal(target, wait_for_pid=0)
            os.chdir(self.root)
        finally:
            os.chdir(previous)
        self._wait_for_removal(target)
        self._wait_for_removal(script)


class ElevatedRequestTests(InstallerTestCase):
    def test_apply_request_installs_then_uninstalls(self) -> None:
        shortcut = str(installer.default_shortcut_path(installer.SCOPE_CURRENT, env=self.env))
        data = installer.app_data_dir(self.env)
        data.mkdir(parents=True)
        (data / "preferences.json").write_text("{}", encoding="utf-8")
        request_path = self.root / "request.json"
        result_path = self.root / "result.json"
        request_path.write_text(
            json.dumps(
                {
                    "action": "install",
                    "source": str(self.source),
                    "target": str(self.target),
                    "scope": installer.SCOPE_CURRENT,
                }
            ),
            encoding="utf-8",
        )
        code = installer.run_apply_request(
            request_path,
            result_path,
            env=self.env,
            registry_subkey=self.registry_subkey,
        )
        self.assertEqual(code, 0)
        payload = json.loads(result_path.read_text(encoding="utf-8"))
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["action"], "install")
        self.assertEqual(payload["target"], str(self.target))
        self.assertEqual(payload["shortcut"], shortcut)
        self.assertTrue((self.target / installer.EXE_NAME).is_file())

        request_path.write_text(
            json.dumps(
                {
                    "action": "uninstall",
                    "target": str(self.target),
                    "scope": installer.SCOPE_CURRENT,
                    "remove_data": False,
                    "wait_for_pid": 0,
                }
            ),
            encoding="utf-8",
        )
        code = installer.run_apply_request(
            request_path,
            result_path,
            env=self.env,
            registry_subkey=self.registry_subkey,
        )
        self.assertEqual(code, 0)
        payload = json.loads(result_path.read_text(encoding="utf-8"))
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["action"], "uninstall")
        self.assertFalse(Path(shortcut).exists())
        self.assertFalse(
            installer.uninstall_entry_exists(
                installer.SCOPE_CURRENT, registry_subkey=self.registry_subkey
            )
        )
        self.assertTrue((data / "preferences.json").is_file())
        self._wait_for_removal(self.target)

    def test_apply_request_reports_bad_requests(self) -> None:
        request_path = self.root / "bad.json"
        result_path = self.root / "bad-result.json"
        request_path.write_text(json.dumps({"action": "install", "target": ""}), encoding="utf-8")
        code = installer.run_apply_request(request_path, result_path, env=self.env)
        self.assertEqual(code, 1)
        payload = json.loads(result_path.read_text(encoding="utf-8"))
        self.assertFalse(payload["ok"])
        self.assertIn("not valid", payload["error"])

        request_path.write_text("not json", encoding="utf-8")
        code = installer.run_apply_request(request_path, result_path, env=self.env)
        self.assertEqual(code, 1)
        payload = json.loads(result_path.read_text(encoding="utf-8"))
        self.assertFalse(payload["ok"])
        self.assertIn("could not finish", payload["error"])

    def test_request_elevation_writes_files_and_reports_refusal(self) -> None:
        seen: list[tuple[str, str]] = []

        def launch(executable: str, parameters: str) -> int:
            seen.append((executable, parameters))
            return 42

        temp_dir, request_path, result_path = installer.request_elevation(
            {"action": "install", "source": "x", "target": "y"}, shell_execute=launch
        )
        self.addCleanup(lambda: installer.shutil.rmtree(temp_dir, ignore_errors=True))
        self.assertEqual(json.loads(request_path.read_text(encoding="utf-8"))["target"], "y")
        self.assertEqual(result_path.name, "result.json")
        import subprocess

        self.assertTrue(
            seen[0][1].endswith(
                subprocess.list2cmdline(["--apply-request", str(request_path), str(result_path)])
            )
        )

        created: list[Path] = []
        real_mkdtemp = tempfile.mkdtemp

        def capture_mkdtemp(*args, **kwargs):
            path = real_mkdtemp(*args, **kwargs)
            created.append(Path(path))
            return path

        with mock.patch.object(installer.tempfile, "mkdtemp", side_effect=capture_mkdtemp):
            with self.assertRaises(installer.InstallerError) as caught:
                installer.request_elevation({"action": "install"}, shell_execute=lambda _e, _p: 5)
        self.assertIn("Nothing was changed", str(caught.exception))
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].exists())

    def test_build_elevation_command_in_source_and_frozen_modes(self) -> None:
        executable, parameters = installer.build_elevation_command(
            "--apply-request", "req.json", "res.json"
        )
        self.assertEqual(executable, sys.executable)
        self.assertIn("app.py", parameters)
        self.assertTrue(parameters.endswith("--apply-request req.json res.json"))

        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
            sys, "executable", r"C:\Apps\Universal Download Link Resolver\Universal Download Link Resolver.exe"
        ):
            executable, parameters = installer.build_elevation_command(
                "--apply-request", "req.json", "res.json"
            )
        self.assertEqual(
            executable,
            r"C:\Apps\Universal Download Link Resolver\Universal Download Link Resolver.exe",
        )
        self.assertEqual(parameters, '--apply-request req.json res.json')


class GuiTests(InstallerTestCase):
    def setUp(self) -> None:
        super().setUp()
        import tkinter as tk

        try:
            self.tk_root = tk.Tk()
        except tk.TclError as exc:  # pragma: no cover - depends on the display
            self.skipTest(f"Tk is not available: {exc}")
        self.tk_root.withdraw()
        self.addCleanup(self._destroy_root)

    def _destroy_root(self) -> None:
        try:
            self.tk_root.destroy()
        except Exception:
            pass

    @staticmethod
    def _texts(widget) -> list[str]:
        texts = []
        try:
            texts.append(str(widget.cget("text")))
        except Exception:
            pass
        for child in widget.winfo_children():
            texts.extend(GuiTests._texts(child))
        return texts

    def test_installer_defaults_default_option_and_scope_switch(self) -> None:
        window = installer.InstallerWindow(
            self.tk_root,
            self.source,
            env=self.env,
            install_func=lambda *args: None,
        )
        self.assertEqual(window.scope_var.get(), installer.SCOPE_CURRENT)
        self.assertEqual(window.target_var.get(), str(installer.default_install_dir(installer.SCOPE_CURRENT, env=self.env)))
        self.assertIn("Default:", window.default_hint.cget("text"))
        texts = self._texts(window.main_frame)
        self.assertIn("Install for", texts)
        self.assertIn("Only me (default)", texts)
        self.assertIn("All users on this computer", texts)
        self.assertIn("Install location", texts)
        self.assertIn("Install", texts)
        self.assertIn("Cancel", texts)

        window.scope_var.set(installer.SCOPE_ALL)
        window._scope_changed()
        self.assertEqual(window.target_var.get(), str(installer.default_install_dir(installer.SCOPE_ALL, env=self.env)))
        self.assertIn(str(installer.default_install_dir(installer.SCOPE_ALL, env=self.env)), window.default_hint.cget("text"))

        custom = str(self.root / "My Folder")
        window.target_var.set(custom)
        window.scope_var.set(installer.SCOPE_CURRENT)
        window._scope_changed()
        self.assertEqual(window.target_var.get(), custom)

    def test_installer_button_shows_finish_view(self) -> None:
        calls: list[tuple[Path, object, str]] = []

        def fake_install(source, target, scope):
            calls.append((Path(source), target, scope))
            return installer.InstallResult(
                target=Path(target),
                scope=scope,
                shortcut=Path(self.root / "shortcut.lnk"),
                uninstaller=Path(target) / installer.UNINSTALLER_LAUNCHER_NAME,
            )

        window = installer.InstallerWindow(
            self.tk_root, self.source, env=self.env, install_func=fake_install
        )
        target = self.root / "Apps" / "Custom"
        window.target_var.set(str(target))
        window._on_install()
        self.assertEqual(calls, [(self.source, target, installer.SCOPE_CURRENT)])
        self.assertIsNotNone(window.result)
        self.assertEqual(window.result.target, target)
        texts = self._texts(window.main_frame)
        self.assertIn("Installation complete", texts)
        self.assertIn(f"{__app_name__} {__version__} is installed.", texts)

    def test_all_users_install_without_admin_requests_elevation(self) -> None:
        captured: dict = {}

        def fake_elevation(request: dict):
            captured.update(request)
            temp_dir = Path(tempfile.mkdtemp(prefix="ulr-installer-test-elev-"))
            self.addCleanup(lambda: installer.shutil.rmtree(temp_dir, ignore_errors=True))
            request_path = temp_dir / "request.json"
            result_path = temp_dir / "result.json"
            request_path.write_text(json.dumps(request), encoding="utf-8")
            result_path.write_text(
                json.dumps(
                    {
                        "ok": True,
                        "action": "install",
                        "target": request["target"],
                        "scope": request["scope"],
                        "shortcut": str(self.root / "shortcut.lnk"),
                        "uninstaller": str(Path(request["target"]) / installer.UNINSTALLER_LAUNCHER_NAME),
                    }
                ),
                encoding="utf-8",
            )
            return temp_dir, request_path, result_path

        window = installer.InstallerWindow(
            self.tk_root,
            self.source,
            env=self.env,
            install_func=lambda *args: self.fail("direct install must not run"),
            is_admin_func=lambda: False,
            elevation_func=fake_elevation,
        )
        window.scope_var.set(installer.SCOPE_ALL)
        window._scope_changed()
        target = installer.default_install_dir(installer.SCOPE_ALL, env=self.env)
        window._on_install()
        self.assertEqual(captured["action"], "install")
        self.assertEqual(captured["source"], str(self.source))
        self.assertEqual(captured["target"], str(target))
        self.assertEqual(captured["scope"], installer.SCOPE_ALL)
        self.assertIsNotNone(window.result)
        self.assertEqual(window.result.scope, installer.SCOPE_ALL)
        self.assertEqual(window.result.target, target)

    def test_installer_error_shows_message_and_stays_on_form(self) -> None:
        def broken_install(*args):
            raise installer.InstallerError("That folder is not empty. Choose an empty folder or a new folder.")

        window = installer.InstallerWindow(
            self.tk_root, self.source, env=self.env, install_func=broken_install
        )
        window.target_var.set(str(self.root / "Apps" / "Target"))
        import tkinter.messagebox

        with mock.patch.object(tkinter.messagebox, "showerror") as shown:
            window._on_install()
        shown.assert_called_once()
        self.assertIn("not empty", window.status_var.get())
        self.assertIsNone(window.result)
        self.assertTrue(window.location_entry.bind("<KeyRelease>"))
        window._clear_error()
        self.assertEqual(window.status_var.get(), "")
        self.assertEqual(str(window.status_label.cget("style")), "Muted.TLabel")

    def test_elevation_refusal_shows_message(self) -> None:
        def refused(request):
            raise installer.InstallerError("Administrator permission was not given. Nothing was changed.")

        window = installer.InstallerWindow(
            self.tk_root,
            self.source,
            env=self.env,
            install_func=lambda *args: self.fail("direct install must not run"),
            is_admin_func=lambda: False,
            elevation_func=refused,
        )
        window.scope_var.set(installer.SCOPE_ALL)
        window._scope_changed()
        import tkinter.messagebox

        with mock.patch.object(tkinter.messagebox, "showerror") as shown:
            window._on_install()
        shown.assert_called_once()
        self.assertIn("Administrator permission was not given", window.status_var.get())
        self.assertIsNone(window.result)

    def test_all_users_uninstall_without_admin_requests_elevation(self) -> None:
        captured: dict = {}

        def fake_elevation(request: dict):
            captured.update(request)
            temp_dir = Path(tempfile.mkdtemp(prefix="ulr-installer-test-elev-"))
            self.addCleanup(lambda: installer.shutil.rmtree(temp_dir, ignore_errors=True))
            request_path = temp_dir / "request.json"
            result_path = temp_dir / "result.json"
            request_path.write_text(json.dumps(request), encoding="utf-8")
            result_path.write_text(
                json.dumps(
                    {
                        "ok": True,
                        "action": "uninstall",
                        "target": request["target"],
                        "scope": request["scope"],
                        "cleanup": "",
                    }
                ),
                encoding="utf-8",
            )
            return temp_dir, request_path, result_path

        window = installer.UninstallWindow(
            self.tk_root,
            self.target,
            installer.SCOPE_ALL,
            env=self.env,
            uninstall_func=lambda *args: self.fail("direct uninstall must not run"),
            is_admin_func=lambda: False,
            elevation_func=fake_elevation,
        )
        window.remove_data_var.set(True)
        import tkinter.messagebox

        with mock.patch.object(tkinter.messagebox, "showinfo") as shown:
            window._on_uninstall()
        self.assertEqual(captured["action"], "uninstall")
        self.assertEqual(captured["target"], str(self.target))
        self.assertEqual(captured["scope"], installer.SCOPE_ALL)
        self.assertTrue(captured["remove_data"])
        self.assertEqual(captured["data_dir"], str(installer.app_data_dir(self.env)))
        self.assertIsInstance(captured["wait_for_pid"], int)
        shown.assert_called_once()

    def test_uninstall_window_calls_engine_and_closes(self) -> None:
        calls: list[tuple[Path, bool]] = []

        def fake_uninstall(target, remove_data):
            calls.append((Path(target), bool(remove_data)))
            return None

        window = installer.UninstallWindow(
            self.tk_root,
            self.target,
            installer.SCOPE_CURRENT,
            env=self.env,
            uninstall_func=fake_uninstall,
        )
        import tkinter.messagebox

        with mock.patch.object(tkinter.messagebox, "showinfo") as shown:
            window._on_uninstall()
        self.assertEqual(calls, [(self.target, False)])
        shown.assert_called_once()
        message = shown.call_args.args[1]
        self.assertIn("was removed", message)
        self.assertIn("settings and local data were kept", message)


if __name__ == "__main__":
    unittest.main()
