"""Tests for optional clipboard link detection and UI preference storage."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vikingfile_resolver.clipboard_monitor import (
    MAX_CLIPBOARD_TEXT,
    clipboard_fingerprint,
    detect_clipboard_link,
)
from vikingfile_resolver.theme import load_prefs, save_prefs, ui_prefs_path


class ClipboardDetectionTests(unittest.TestCase):
    def test_supported_provider_links_are_detected_and_redacted(self) -> None:
        link = detect_clipboard_link(
            "  https://pixeldrain.com/u/AbC123?download=1  "
        )
        self.assertIsNotNone(link)
        assert link is not None
        self.assertEqual(link.provider_id, "pixeldrain")
        self.assertEqual(link.provider_name, "Pixeldrain")
        self.assertEqual(link.host, "pixeldrain.com")
        self.assertNotIn("download=1", link.display)
        self.assertTrue(link.display.endswith("?<redacted>"))
        self.assertEqual(link.url, "https://pixeldrain.com/u/AbC123?download=1")

        mega = detect_clipboard_link("https://mega.nz/file/AbCdEf#SecretKey123")
        self.assertIsNotNone(mega)
        assert mega is not None
        self.assertEqual(mega.provider_id, "mega")
        self.assertNotIn("SecretKey123", mega.display)

        bare = detect_clipboard_link("vikingfile.com/f/AbCdEfGhIj")
        self.assertIsNotNone(bare)
        assert bare is not None
        self.assertEqual(bare.provider_id, "vikingfile")
        self.assertTrue(bare.url.startswith("https://vikingfile.com/"))

    def test_direct_file_links_are_detected_but_web_pages_are_not(self) -> None:
        direct = detect_clipboard_link(
            "https://cdn.example.com/files/Demo%20File.zip?token=SECRET"
        )
        self.assertIsNotNone(direct)
        assert direct is not None
        self.assertEqual(direct.provider_id, "direct")
        self.assertEqual(direct.provider_name, "Direct link")
        self.assertEqual(direct.host, "cdn.example.com")
        self.assertIn("Demo%20File.zip", direct.display)
        self.assertNotIn("SECRET", direct.display)

        local = detect_clipboard_link(
            f"http://127.0.0.1:{54321}/downloads/VikingQuest%20Setup.exe"
        )
        self.assertIsNotNone(local)
        assert local is not None
        self.assertEqual(local.provider_id, "direct")

        # Plain web pages, pages with web suffixes and query-only URLs are ignored.
        for raw in (
            "https://example.com/news",
            "https://example.com/index.html",
            "https://example.com/page.htm",
            "https://cdn.example.com/download?id=1",
            "notes.txt",
        ):
            self.assertIsNone(detect_clipboard_link(raw), raw)

    def test_unrelated_or_complex_clipboard_text_is_ignored(self) -> None:
        for raw in (
            None,
            "",
            "   ",
            "hello world",
            "see https://pixeldrain.com/u/AbC123 for the file",
            "https://pixeldrain.com/u/AbC123\nhttps://pixeldrain.com/u/Def456",
            "ftp://pixeldrain.com/u/AbC123",
            "https://user:password@cdn.example.com/file.zip",
            "https://" + "a" * (MAX_CLIPBOARD_TEXT + 5) + ".test/file.zip",
        ):
            self.assertIsNone(detect_clipboard_link(raw), repr(raw))

    def test_fingerprint_is_stable_one_way_and_hides_text(self) -> None:
        secret = "password: hunter2"
        digest = clipboard_fingerprint(secret)
        self.assertEqual(len(digest), 64)
        self.assertEqual(digest, clipboard_fingerprint(secret))
        self.assertNotEqual(digest, clipboard_fingerprint("password: hunter3"))
        self.assertNotIn("hunter2", digest)
        self.assertEqual(clipboard_fingerprint(None), "")
        self.assertEqual(clipboard_fingerprint(""), clipboard_fingerprint(""))

    def test_display_is_shortened_and_keeps_no_query(self) -> None:
        link = detect_clipboard_link(
            "https://cdn.example.com/" + "/".join(["folder"] * 14) + "/file.bin?X-Amz-Signature=abc"
        )
        self.assertIsNotNone(link)
        assert link is not None
        self.assertLessEqual(len(link.display), 110)
        self.assertNotIn("X-Amz-Signature", link.display)
        self.assertNotIn("abc", link.display)


class PreferenceStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-prefs-")
        self.addCleanup(self._temp.cleanup)
        self._env = mock.patch.dict(
            os.environ, {"VIKINGFILE_RESOLVER_UI_DIR": self._temp.name}
        )
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_defaults_and_round_trip_with_clipboard_monitor(self) -> None:
        self.assertFalse(ui_prefs_path().exists())
        default = load_prefs()
        self.assertEqual((default.theme, default.accent), ("light", "ember"))
        self.assertFalse(default.stored)
        self.assertFalse(default.clipboard_monitor)

        save_prefs("dark", "tide", clipboard_monitor=True)
        saved = load_prefs()
        self.assertEqual((saved.theme, saved.accent), ("dark", "tide"))
        self.assertTrue(saved.stored)
        self.assertTrue(saved.clipboard_monitor)

        save_prefs("light", "ember", clipboard_monitor=False)
        self.assertFalse(load_prefs().clipboard_monitor)

        # Existing callers that do not pass the flag write it as off.
        save_prefs("light", "cool")
        payload = json.loads(ui_prefs_path().read_text(encoding="utf-8"))
        self.assertEqual(payload["theme"], "light")
        self.assertEqual(payload["accent"], "ember")
        self.assertIs(payload["clipboard_monitor"], False)

    def test_only_boolean_true_enables_clipboard_monitor(self) -> None:
        path = ui_prefs_path()
        for value in ("true", 1, "yes", [True], None):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps({"theme": "dark", "accent": "moss", "clipboard_monitor": value}),
                encoding="utf-8",
            )
            prefs = load_prefs()
            self.assertFalse(prefs.clipboard_monitor, repr(value))
            self.assertEqual((prefs.theme, prefs.accent), ("dark", "moss"))
            self.assertTrue(prefs.stored)

    def test_corrupt_or_non_object_preferences_fall_back_to_defaults(self) -> None:
        path = ui_prefs_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        for content in ("{bad json", "[]", '"text"', ""):
            path.write_text(content, encoding="utf-8")
            prefs = load_prefs()
            self.assertFalse(prefs.stored)
            self.assertFalse(prefs.clipboard_monitor)
            self.assertEqual((prefs.theme, prefs.accent), ("light", "ember"))


if __name__ == "__main__":
    unittest.main()
