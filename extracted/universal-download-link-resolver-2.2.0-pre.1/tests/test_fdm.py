"""Free Download Manager command construction and error handling tests."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from vikingfile_resolver.fdm import (
    FdmError,
    build_fdm_command,
    find_fdm_executable,
    open_in_fdm,
)


class FdmTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-fdm-")
        self.root = Path(self._temp.name)
        self.program_files = self.root / "Program Files"
        self.fdm_dir = self.program_files / "Free Download Manager"
        self.fdm_dir.mkdir(parents=True)
        self.fake_fdm = self.fdm_dir / "fdm.exe"
        self.fake_fdm.write_bytes(b"MZ")

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _env(self) -> dict[str, str]:
        return {
            "ProgramFiles": str(self.program_files),
            "ProgramFiles(x86)": "",
            "LOCALAPPDATA": "",
            "PATH": str(self.root / "empty-path"),
        }

    def test_find_fdm_in_default_program_files_location(self) -> None:
        found = find_fdm_executable(env=self._env(), use_registry=False)
        self.assertEqual(found, self.fake_fdm)

    def test_find_fdm_returns_none_when_absent(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        env = {
            "ProgramFiles": str(empty),
            "ProgramFiles(x86)": str(empty),
            "LOCALAPPDATA": str(empty),
            "PATH": str(empty),
        }
        self.assertIsNone(find_fdm_executable(env=env, use_registry=False))

    def test_build_command_passes_public_url_as_the_only_argument(self) -> None:
        url = "https://cdn.example.com/files/game.zip?Expires=123&Signature=abc"
        command = build_fdm_command(self.fake_fdm, url)
        self.assertEqual(command, [str(self.fake_fdm), url])
        self.assertEqual(len(command), 2)

    def test_open_in_fdm_uses_argument_list_and_no_cookies(self) -> None:
        calls: list[tuple[list[str], dict]] = []

        def fake_popen(command, **kwargs):
            calls.append((command, kwargs))

        url = "https://cdn.example.com/file.zip?token=public-signed-url"
        child_env = {
            "PATH": "C:/Windows",
            "GOFILE_TOKEN": "secret-token",
            "gofile_token": "lowercase-secret",
            "ONEDRIVE_ACCESS_TOKEN": "oauth-secret",
            "KEEP_ME": "kept",
        }
        used = open_in_fdm(
            url,
            executable=self.fake_fdm,
            env=child_env,
            popen=fake_popen,
            use_registry=False,
        )
        self.assertEqual(used, self.fake_fdm)
        self.assertEqual(len(calls), 1)
        command, kwargs = calls[0]
        self.assertEqual(command, [str(self.fake_fdm), url])
        self.assertNotIn("PHPSESSID", " ".join(command))
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(kwargs["env"], {"PATH": "C:/Windows", "KEEP_ME": "kept"})

    def test_missing_fdm_gives_actionable_error(self) -> None:
        empty = self.root / "no-fdm-here"
        empty.mkdir()
        env = {
            "ProgramFiles": str(empty),
            "ProgramFiles(x86)": str(empty),
            "LOCALAPPDATA": str(empty),
            "PATH": str(empty),
        }
        with self.assertRaises(FdmError) as caught:
            open_in_fdm(
                "https://cdn.example.com/file.zip",
                env=env,
                use_registry=False,
                popen=lambda *a, **k: None,
            )
        self.assertIn("not found", caught.exception.message)
        self.assertIn("Copy URL", caught.exception.hint or "")

    def test_bad_or_missing_executable_path_is_rejected(self) -> None:
        with self.assertRaises(FdmError) as caught:
            open_in_fdm(
                "https://cdn.example.com/file.zip",
                executable=self.root / "missing" / "fdm.exe",
                popen=lambda *a, **k: None,
            )
        self.assertIn("could not be found", caught.exception.message.lower())

    def test_popen_failure_is_wrapped(self) -> None:
        def failing_popen(command, **kwargs):
            raise OSError("simulated failure")

        with self.assertRaises(FdmError) as caught:
            open_in_fdm(
                "https://cdn.example.com/file.zip",
                executable=self.fake_fdm,
                popen=failing_popen,
            )
        self.assertIn("could not be started", caught.exception.message.lower())

    def test_only_http_urls_without_credentials_are_passed(self) -> None:
        bad_urls = [
            "",
            "file:///C:/Windows/System32/calc.exe",
            "javascript:alert(1)",
            "-url=https://example.com/file",
            "https://user:password@example.com/file",
            "https://example.com/file\n--extra",
            "https://example.com/file\x1b",
            "https://example.com/file\x7f",
            "https://example.com:bad/file",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(FdmError):
                    build_fdm_command(self.fake_fdm, url)


if __name__ == "__main__":
    unittest.main()
