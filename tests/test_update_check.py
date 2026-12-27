"""Tests for the optional GitHub release update check."""

from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from vikingfile_resolver import __app_name__, __version__, updates
from vikingfile_resolver.theme import load_prefs, save_prefs

REPO = "Dabinthemansion/universal-download-link-resolver"
RELEASE_PATH = f"/repos/{REPO}/releases?per_page=20"


def release(tag: str, **extra: object) -> dict[str, object]:
    data: dict[str, object] = {
        "tag_name": tag,
        "name": f"Universal Download Link Resolver {tag}",
        "html_url": f"https://github.com/{REPO}/releases/tag/{tag}",
        "prerelease": True,
        "draft": False,
        "published_at": "2026-12-26T21:18:32Z",
    }
    data.update(extra)
    return data


class VersionParsingTests(unittest.TestCase):
    def test_parse_accepts_semver_tags(self) -> None:
        cases = {
            "2.2.0": ("2.2.0", ()),
            "v2.2.0": ("2.2.0", ()),
            "  V2.3.0-pre.1  ": ("2.3.0-pre.1", ("pre", "1")),
            "v2.2.0-rc.1+build.5": ("2.2.0-rc.1", ("rc", "1")),
            "v10.20.30": ("10.20.30", ()),
            "v1.0.0-alpha.1.2": ("1.0.0-alpha.1.2", ("alpha", "1", "2")),
        }
        for raw, (text, prerelease) in cases.items():
            parsed = updates.parse_version(raw)
            self.assertIsNotNone(parsed, raw)
            assert parsed is not None
            self.assertEqual(parsed.text, text, raw)
            self.assertEqual(parsed.prerelease, prerelease, raw)

    def test_parse_rejects_invalid_values(self) -> None:
        invalid: list[object] = [
            None,
            220,
            "",
            "   ",
            "2.2",
            "v2.2.0.1",
            "2.2.0-",
            "2.2.0+",
            "02.2.0",
            "v2.2.0-beta..1",
            "v2.2.0-beta 1",
            "v2.2.0-beta_1",
            "release-2.2.0",
            "v" + "9" * 10 + ".0.0",
            "1.0.0-" + "a" * 33,
            "1.0.0-" + ".".join(["a"] * 7),
            "v2.2.0\nx",
            "v2.2.0/../../x",
            "v" + "1" * 70 + ".0.0",
        ]
        for raw in invalid:
            self.assertIsNone(updates.parse_version(raw), repr(raw))

    def test_version_ordering_follows_semver(self) -> None:
        ordered = [
            "1.9.9",
            "1.10.0",
            "2.0.0-alpha",
            "2.0.0-alpha.1",
            "2.0.0-alpha.beta",
            "2.0.0-beta",
            "2.0.0-beta.2",
            "2.0.0-beta.11",
            "2.0.0-rc.1",
            "2.0.0",
            "2.0.1",
            "2.1.0",
            "10.0.0",
        ]
        parsed = [updates.parse_version(value) for value in ordered]
        for left, right in zip(parsed, parsed[1:]):
            self.assertIsNotNone(left)
            self.assertIsNotNone(right)
            assert left is not None and right is not None
            self.assertLess(left, right)
            self.assertGreater(right, left)
        pre3 = updates.parse_version("v2.2.0-pre.3")
        pre10 = updates.parse_version("v2.2.0-pre.10")
        base = updates.parse_version("2.2.0")
        next_cycle = updates.parse_version("v2.3.0-pre.1")
        assert pre3 is not None and pre10 is not None and base is not None and next_cycle is not None
        self.assertLess(pre3, pre10)
        self.assertLess(pre10, base)
        self.assertLess(base, next_cycle)
        numeric_pre = updates.parse_version("2.2.0-1")
        text_pre = updates.parse_version("2.2.0-alpha")
        assert numeric_pre is not None and text_pre is not None
        self.assertLess(numeric_pre, text_pre)
        # Build metadata does not change precedence or identity.
        self.assertEqual(updates.parse_version("v2.2.0+build.1"), base)
        self.assertEqual(len({updates.parse_version("v2.2.0"), base}), 1)


class ReleaseSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        current = updates.parse_version("2.2.0")
        assert current is not None
        self.current = current

    def test_parse_releases_skips_drafts_and_invalid_tags(self) -> None:
        payload = [
            release("v2.3.0-pre.1"),
            release("v9.9.9", draft=True),
            release("nightly"),
            release("v2.2.1"),
            "junk",
            None,
            {"tag_name": 12},
            {"name": "no tag"},
        ]
        entries = updates.parse_releases(payload)
        self.assertEqual([entry.tag for entry in entries], ["v2.3.0-pre.1", "v2.2.1"])
        self.assertEqual(entries[0].version.text, "2.3.0-pre.1")
        self.assertTrue(entries[0].prerelease)
        self.assertFalse(entries[1].version.prerelease)

    def test_parse_releases_sanitizes_name_and_url(self) -> None:
        long_name = "  Release\n  " + "x" * 200
        good_url = f"https://github.com/{REPO}/releases/tag/v2.3.0"
        fallback_url = f"https://github.com/{REPO}/releases/tag/v2.3.0"
        bad_urls: list[object] = [
            f"http://github.com/{REPO}/releases/tag/v2.3.0",
            "https://evil.test/x",
            "https://github.com/other/repo/releases/tag/v2.3.0",
            f"https://github.com/{REPO}/releases/tag/v2.3.0?next=evil",
            f"https://github.com/{REPO}/releases/tag/v2.3.0#frag",
            "javascript:alert(1)",
            "https://github.com/" + REPO + "/releases/tag/" + "v" * 400,
            None,
            7,
        ]
        for bad in bad_urls:
            entry = updates.parse_releases([release("v2.3.0", name=long_name, html_url=bad)])[0]
            self.assertEqual(entry.html_url, fallback_url, repr(bad))
            self.assertLessEqual(len(entry.name), 80)
            self.assertNotIn("\n", entry.name)
        good = updates.parse_releases([release("v2.3.0")])[0]
        self.assertEqual(good.html_url, good_url)
        unnamed = updates.parse_releases([release("v2.3.0", name="   ")])[0]
        self.assertEqual(unnamed.name, "v2.3.0")

    def test_evaluate_payload_picks_highest_newer_release(self) -> None:
        payload = [
            release("v2.2.0-pre.3"),
            release("v2.3.0-pre.1"),
            release("v2.2.1"),
            release("v2.1.9"),
        ]
        result = updates.evaluate_payload(payload, self.current)
        self.assertTrue(result.ok)
        self.assertEqual(result.current, "2.2.0")
        self.assertIsNotNone(result.latest)
        self.assertIsNotNone(result.update)
        assert result.latest is not None and result.update is not None
        self.assertEqual(result.latest.tag, "v2.3.0-pre.1")
        self.assertEqual(result.update.tag, "v2.3.0-pre.1")
        self.assertEqual(result.update.version, updates.parse_version("2.3.0-pre.1"))
        self.assertEqual(result.error, "")

    def test_evaluate_payload_reports_no_update_for_equal_or_older_releases(self) -> None:
        older = updates.evaluate_payload([release("v2.2.0-pre.3"), release("v2.2.0-pre.2")], self.current)
        self.assertTrue(older.ok)
        self.assertIsNone(older.update)
        assert older.latest is not None
        self.assertEqual(older.latest.tag, "v2.2.0-pre.3")
        equal = updates.evaluate_payload([release("v2.2.0")], self.current)
        self.assertTrue(equal.ok)
        self.assertIsNone(equal.update)
        assert equal.latest is not None
        self.assertEqual(equal.latest.tag, "v2.2.0")
        # A pre-release of the next minor cycle counts as newer than 2.2.0.
        upcoming = updates.evaluate_payload([release("v2.3.0-pre.1")], self.current)
        self.assertIsNotNone(upcoming.update)
        assert upcoming.update is not None
        self.assertEqual(upcoming.update.tag, "v2.3.0-pre.1")

    def test_evaluate_payload_handles_empty_and_invalid_payloads(self) -> None:
        empty = updates.evaluate_payload([], self.current)
        self.assertTrue(empty.ok)
        self.assertIsNone(empty.latest)
        self.assertIsNone(empty.update)
        no_valid = updates.evaluate_payload([release("nightly"), "junk"], self.current)
        self.assertTrue(no_valid.ok)
        self.assertIsNone(no_valid.latest)
        for payload in ({"message": "API rate limit exceeded"}, "text", None, 5):
            with self.assertRaises(updates.UpdateCheckError):
                updates.evaluate_payload(payload, self.current)


class _QuietServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        pass


class _ReleasesHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        controller = self.server.controller  # type: ignore[attr-defined]
        controller["hits"].append(
            {
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
            }
        )
        delay = float(controller.get("delay", 0.0))
        if delay:
            time.sleep(delay)
        body = bytes(controller.get("body", b"[]"))
        status = int(controller.get("status", 200))
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        location = str(controller.get("location", "") or "")
        if location:
            self.send_header("Location", location)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


class _RefusingOpener:
    """An opener that fails the test if it is ever asked to send a request."""

    def __init__(self) -> None:
        self.calls = 0

    def open(self, *args: object, **kwargs: object) -> object:
        self.calls += 1
        raise AssertionError("The opener must not be called.")


class UpdateNetworkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.controller: dict[str, object] = {
            "status": 200,
            "body": b"[]",
            "hits": [],
            "delay": 0.0,
            "location": "",
        }
        self.server = _QuietServer(("127.0.0.1", 0), _ReleasesHandler)
        self.server.controller = self.controller  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{port}{RELEASE_PATH}"

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def _serve(self, payload: object, status: int = 200) -> None:
        self.controller["status"] = status
        self.controller["body"] = json.dumps(payload).encode("utf-8")

    def _hits(self) -> list[dict[str, object]]:
        return list(self.controller["hits"])  # type: ignore[arg-type]

    def test_constants_point_to_public_github_releases(self) -> None:
        self.assertEqual(
            updates.RELEASES_API_URL,
            f"https://api.github.com/repos/{REPO}/releases?per_page=20",
        )
        self.assertEqual(updates.RELEASES_PAGE_URL, f"https://github.com/{REPO}/releases")
        self.assertTrue(updates.RELEASES_API_URL.startswith("https://api.github.com/"))

    def test_check_sends_minimal_headers_and_finds_newer_release(self) -> None:
        self._serve([release("v2.2.0-pre.3"), release("v2.3.0-pre.1")])
        result = updates.check_for_update("2.2.0", api_url=self.url, timeout=3)
        self.assertTrue(result.ok, result.error)
        self.assertIsNotNone(result.update)
        assert result.update is not None
        self.assertEqual(result.update.tag, "v2.3.0-pre.1")
        self.assertEqual(
            result.update.html_url,
            f"https://github.com/{REPO}/releases/tag/v2.3.0-pre.1",
        )
        hits = self._hits()
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["path"], RELEASE_PATH)
        headers = hits[0]["headers"]
        assert isinstance(headers, dict)
        self.assertEqual(headers.get("user-agent"), f"{__app_name__}/{__version__}")
        self.assertEqual(headers.get("accept"), "application/vnd.github+json")
        self.assertEqual(headers.get("x-github-api-version"), "2022-11-28")
        for name in ("cookie", "authorization", "proxy-authorization"):
            self.assertNotIn(name, headers)
        allowed = {"user-agent", "accept", "x-github-api-version", "host", "connection", "accept-encoding"}
        self.assertEqual(set(headers) - allowed, set())

    def test_check_reports_no_update_for_current_public_release_list(self) -> None:
        # Shape of the public release list on December 26, 2026: three
        # v2.2.0 pre-releases exist, and the app reports version 2.2.0.
        self._serve([release("v2.2.0-pre.3"), release("v2.2.0-pre.2"), release("v2.2.0-pre.1")])
        result = updates.check_for_update("2.2.0", api_url=self.url, timeout=3)
        self.assertTrue(result.ok, result.error)
        self.assertIsNone(result.update)
        self.assertIsNotNone(result.latest)
        assert result.latest is not None
        self.assertEqual(result.latest.tag, "v2.2.0-pre.3")

    def test_check_does_not_follow_redirects(self) -> None:
        self.controller["status"] = 302
        self.controller["body"] = b""
        self.controller["location"] = "/elsewhere"
        result = updates.check_for_update("2.2.0", api_url=self.url, timeout=3)
        self.assertFalse(result.ok)
        self.assertIn("redirect", result.error.lower())
        self.assertEqual([hit["path"] for hit in self._hits()], [RELEASE_PATH])

    def test_check_reports_http_errors(self) -> None:
        cases = {
            403: "rate limit",
            429: "rate limit",
            404: "did not find",
            500: "temporarily unavailable",
            503: "temporarily unavailable",
            418: "HTTP 418",
        }
        for status, phrase in cases.items():
            self.controller["status"] = status
            self.controller["body"] = b"{}"
            result = updates.check_for_update("2.2.0", api_url=self.url, timeout=3)
            self.assertFalse(result.ok, status)
            self.assertIn(phrase.lower(), result.error.lower(), status)
            self.assertIsNone(result.update)
            self.assertEqual(result.current, "2.2.0")

    def test_check_reports_invalid_and_oversized_replies(self) -> None:
        for body in (b"not json", b"\xff\xfe", b'{"message": "rate limit"}', b"null"):
            self.controller["status"] = 200
            self.controller["body"] = body
            result = updates.check_for_update("2.2.0", api_url=self.url, timeout=3)
            self.assertFalse(result.ok, body)
            self.assertIn("could not be read", result.error.lower())
        self.controller["body"] = b"[" + b" " * (updates.MAX_RESPONSE_BYTES + 10) + b"]"
        result = updates.check_for_update("2.2.0", api_url=self.url, timeout=3)
        self.assertFalse(result.ok)
        self.assertIn("too large", result.error.lower())

    def test_check_reports_timeout(self) -> None:
        self.controller["delay"] = 0.7
        result = updates.check_for_update("2.2.0", api_url=self.url, timeout=0.2)
        self.assertFalse(result.ok)
        self.assertIn("too long", result.error.lower())

    def test_check_reports_unreachable_server(self) -> None:
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        # Windows takes about two seconds to refuse a closed loopback port.
        result = updates.check_for_update(
            "2.2.0", api_url=f"http://127.0.0.1:{port}/releases", timeout=6.0
        )
        self.assertFalse(result.ok)
        self.assertIn("Could not reach GitHub", result.error)

    def test_check_rejects_plain_http_and_other_hosts(self) -> None:
        bad_urls = [
            "http://api.github.com/repos/x/releases",
            "https://example.test/releases",
            "http://127.0.0.1/releases",
            "http://127.0.0.1:99999/releases",
            "file:///C:/releases.json",
            "ftp://127.0.0.1:21/x",
            "not a url",
        ]
        for url in bad_urls:
            opener = _RefusingOpener()
            result = updates.check_for_update("2.2.0", api_url=url, opener=opener)
            self.assertFalse(result.ok, url)
            self.assertIn("not allowed", result.error.lower(), url)
            self.assertEqual(opener.calls, 0, url)

    def test_invalid_running_version_is_reported_without_a_request(self) -> None:
        opener = _RefusingOpener()
        result = updates.check_for_update("dev-build", opener=opener)
        self.assertFalse(result.ok)
        self.assertIn("version could not be read", result.error.lower())
        self.assertEqual(opener.calls, 0)


class UpdatePreferenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-update-prefs-")
        self.addCleanup(self._temp.cleanup)
        self._env = mock.patch.dict(os.environ, {"VIKINGFILE_RESOLVER_UI_DIR": self._temp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.prefs_path = Path(self._temp.name) / "preferences.json"

    def test_default_off_round_trip_and_preserve_on_other_saves(self) -> None:
        self.assertFalse(load_prefs().check_updates)
        save_prefs("dark", "tide", clipboard_monitor=True, check_updates=True)
        saved = load_prefs()
        self.assertTrue(saved.check_updates)
        self.assertTrue(saved.clipboard_monitor)
        payload = json.loads(self.prefs_path.read_text(encoding="utf-8"))
        self.assertIs(payload["check_updates"], True)

        # Saves from callers that do not pass the flag keep the stored choice.
        save_prefs("light", "ember")
        saved = load_prefs()
        self.assertTrue(saved.check_updates)
        self.assertFalse(saved.clipboard_monitor)
        self.assertIs(json.loads(self.prefs_path.read_text(encoding="utf-8"))["check_updates"], True)

        save_prefs("light", "ember", check_updates=False)
        self.assertFalse(load_prefs().check_updates)
        self.assertIs(json.loads(self.prefs_path.read_text(encoding="utf-8"))["check_updates"], False)

    def test_only_boolean_true_enables_update_checks(self) -> None:
        for value in ("true", 1, "yes", [True], None, {"on": True}):
            self.prefs_path.parent.mkdir(parents=True, exist_ok=True)
            self.prefs_path.write_text(
                json.dumps({"theme": "dark", "accent": "moss", "check_updates": value}),
                encoding="utf-8",
            )
            prefs = load_prefs()
            self.assertFalse(prefs.check_updates, repr(value))
            self.assertEqual((prefs.theme, prefs.accent), ("dark", "moss"))
            self.assertTrue(prefs.stored)

    def test_corrupt_preferences_fall_back_to_off(self) -> None:
        for content in ("{bad json", "[]", '"text"', ""):
            self.prefs_path.write_text(content, encoding="utf-8")
            prefs = load_prefs()
            self.assertFalse(prefs.stored)
            self.assertFalse(prefs.check_updates)
            self.assertFalse(prefs.clipboard_monitor)


if __name__ == "__main__":
    unittest.main()
