"""Default-browser handoff tests (no real browser is started)."""

from __future__ import annotations

import unittest

from vikingfile_resolver.browser_launch import BrowserOpenError, open_in_browser


class BrowserLaunchTests(unittest.TestCase):
    def test_valid_url_is_passed_to_windows_startfile(self) -> None:
        calls: list[str] = []
        url = "https://vik1ngf1le.online/f/AbCdEfGhIj"
        open_in_browser(url, startfile=calls.append)
        self.assertEqual(calls, [url])

    def test_bad_or_missing_urls_are_rejected(self) -> None:
        bad_urls = [
            "",
            "file:///C:/Windows/System32/calc.exe",
            "javascript:alert(1)",
            "https://user:password@example.com/file",
            "https://example.com/a\nb",
            "https://example.com/a\x1bb",
            "https://example.com/a\x7fb",
            "https://example.com:bad/file",
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                with self.assertRaises(BrowserOpenError):
                    open_in_browser(url, startfile=lambda value: None)

    def test_startfile_failure_is_wrapped_with_copy_url_hint(self) -> None:
        def failing_startfile(value: str) -> None:
            raise OSError("no default browser")

        with self.assertRaises(BrowserOpenError) as caught:
            open_in_browser("https://example.com/file", startfile=failing_startfile)
        self.assertIn("could not open", caught.exception.message.lower())
        self.assertIn("Copy URL", caught.exception.hint or "")


if __name__ == "__main__":
    unittest.main()
