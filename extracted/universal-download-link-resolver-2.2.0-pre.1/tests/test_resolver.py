"""Resolver tests against a local HTTP server (no external network needed)."""

from __future__ import annotations

import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from vikingfile_resolver.models import ContentKind, ResolveState, ResolverError
from vikingfile_resolver.resolver import (
    ResolveOptions,
    Resolver,
    normalize_url,
    redact_url,
)

PAST = int(time.time()) - 3600
FUTURE = int(time.time()) + 3600

CAPTCHA_PAGE = """<!doctype html>
<html><head><title>Demo Setup.exe</title></head><body>
<div id="file-information"><h2 id="filename">Demo Setup.exe</h2><p id="size">12.5 MB</p></div>
<div id="captcha-download"><div id="captcha"></div></div>
<script src="https://challenges.cloudflare.com/turnstile/v0/api.js?onload=showCaptcha" defer></script>
<a id="download-link" rel="noopener noreferrer" class="button hidden">Generating download link</a>
</body></html>
"""

DIRECT_LINK_PAGE = """<!doctype html>
<html><head><title>Direct Link.bin</title></head><body>
<h2 id="filename">Direct Link.bin</h2><p id="size">2.00 GB</p>
<a id="download-link" href="/file/report.txt">Download</a>
</body></html>
"""

NOT_FOUND_PAGE = """<!doctype html>
<html><head><title>File not found</title></head><body>
<div id="captcha-download"><div id="captcha"></div></div>
<div id="file-information"><h2 id="filename">File not found</h2></div>
</body></html>
"""

GENERIC_PAGE = """<!doctype html>
<html><head><title>Example page</title></head><body><h1>Hello</h1><p>Not a file.</p></body></html>
"""

ATTACHMENT_HTML = "<!doctype html><html><body><h1>Saved report</h1></body></html>"


class FixtureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # Keep the test output quiet.
        pass

    def do_GET(self):  # noqa: N802 - name required by BaseHTTPRequestHandler.
        parsed = urlsplit(self.path)
        path = parsed.path
        self.server.requests.append(  # type: ignore[attr-defined]
            {"path": path, "headers": {k.lower(): v for k, v in self.headers.items()}}
        )

        if path == "/redirect-start":
            self._redirect("/redirect-hop", 302)
        elif path == "/redirect-hop":
            self._redirect("/file/report.txt", 301)
        elif path == "/file/report.txt":
            body = b"0123456789" + b"x" * 90
            self._file(
                body,
                "text/plain; charset=utf-8",
                'attachment; filename="fallback.txt"; filename*=UTF-8\'\'My%20Report.txt',
                honor_range=True,
            )
        elif path == "/file/no-range":
            self._file(
                b"B" * 5000,
                "application/octet-stream",
                'attachment; filename="archive.bin"',
                honor_range=False,
            )
        elif path == "/file/url-name.txt":
            self._file(b"hello world", "text/plain", None, honor_range=True)
        elif path == "/file/from-page":
            self._file(b"P" * 321, "application/octet-stream", None, honor_range=True)
        elif path == "/file/legacy-binary":
            self._file(b"L" * 64, "binary/octet-stream", None, honor_range=True)
        elif path == "/files/archive.zip":
            self._file(b"PK" + b"Z" * 98, None, None, honor_range=True)
        elif path == "/files/report.html":
            self._file(
                ATTACHMENT_HTML.encode("utf-8"),
                "text/html; charset=utf-8",
                'attachment; filename="report.html"',
                honor_range=True,
            )
        elif path == "/file/no-type":
            self._file(b"Q" * 40, None, None, honor_range=True)
        elif path == "/page-captcha":
            self._html(200, CAPTCHA_PAGE)
        elif path == "/page-direct":
            html = DIRECT_LINK_PAGE.replace("/file/report.txt", "/file/from-page")
            self._html(200, html)
        elif path == "/missing":
            self._html(404, NOT_FOUND_PAGE)
        elif path == "/expired-410":
            self._html(410, "<html><body><h1>This link has expired</h1></body></html>")
        elif path == "/page-generic":
            self._html(200, GENERIC_PAGE)
        elif path == "/json":
            self._html(200, '{"ok": false}', content_type="application/json")
        elif path == "/loop-a":
            self._redirect("/loop-b", 302)
        elif path == "/loop-b":
            self._redirect("/loop-a", 302)
        elif path.startswith("/too-many/"):
            number = int(path.rsplit("/", 1)[-1])
            self._redirect(f"/too-many/{number + 1}", 302)
        elif path == "/no-location":
            self.send_response(302)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif path == "/empty-file":
            if self.headers.get("Range"):
                self.send_response(416)
                self.send_header("Content-Range", "bytes */0")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._file(b"", "application/octet-stream", None, honor_range=False)
        elif path == "/signed-expired":
            self._html(403, "This link is no longer valid.", content_type="text/plain")
        elif path in ("/signed-file", "/aws-file"):
            self._file(
                b"S" * 64,
                "application/octet-stream",
                'attachment; filename="fresh.bin"',
                honor_range=True,
            )
        elif path == "/gzip-page":
            import gzip

            data = gzip.compress(CAPTCHA_PAGE.encode("utf-8"))
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self._html(404, GENERIC_PAGE)

    def _redirect(self, location: str, status: int) -> None:
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _html(self, status: int, body: str, content_type: str = "text/html; charset=utf-8") -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass

    def _file(
        self,
        body: bytes,
        content_type: str | None,
        disposition: str | None,
        *,
        honor_range: bool,
    ) -> None:
        range_header = self.headers.get("Range")
        headers: dict[str, str] = {}
        if content_type:
            headers["Content-Type"] = content_type
        if disposition:
            headers["Content-Disposition"] = disposition
        if honor_range and range_header == "bytes=0-0" and body:
            status = 206
            payload = body[:1]
            headers["Content-Range"] = f"bytes 0-0/{len(body)}"
        else:
            status = 200
            payload = body
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(payload)
        except OSError:
            pass


class FakeJar:
    """A deliberately permissive jar that only works if the resolver filters hosts."""

    def __init__(self) -> None:
        self.used_hosts: set[str] = set()
        self.calls: list[str] = []

    def header_for(self, url: str) -> str:
        self.calls.append(url)
        self.used_hosts.add("fake")
        return "PHPSESSID=super-secret-token"


class ResolverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        cls.server.requests = []  # type: ignore[attr-defined]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self) -> None:
        self.server.requests.clear()  # type: ignore[attr-defined]

    def options(self, **overrides) -> ResolveOptions:
        values = {"timeout": 5.0, "sniff_bytes": 256, "max_html_bytes": 100_000}
        values.update(overrides)
        return ResolveOptions(**values)

    def resolve(self, path: str, **overrides):
        return Resolver(self.options(**overrides)).resolve(self.base + path)

    # ---- files and redirects ------------------------------------------------
    def test_redirect_chain_to_file_uses_range_probe_and_metadata(self) -> None:
        result = self.resolve("/redirect-start")
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FILE)
        self.assertEqual(result.status, 206)
        self.assertEqual(result.final_url, self.base + "/file/report.txt")
        self.assertEqual(result.filename, "My Report.txt")
        self.assertEqual(result.size_bytes, 100)
        self.assertIn("100 bytes", result.size_display or "")
        self.assertEqual([hop.status for hop in result.redirects], [302, 301])
        self.assertTrue(result.can_open_fdm)
        self.assertTrue(result.can_copy)
        self.assertTrue(any("range request" in note for note in result.notes))
        file_requests = [
            r for r in self.server.requests if r["path"] == "/file/report.txt"  # type: ignore[attr-defined]
        ]
        self.assertEqual(file_requests[-1]["headers"].get("range"), "bytes=0-0")
        self.assertEqual(file_requests[-1]["headers"].get("accept-encoding"), "identity")

    def test_file_that_ignores_range_is_read_only_partly(self) -> None:
        result = self.resolve("/file/no-range")
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.status, 200)
        self.assertEqual(result.filename, "archive.bin")
        self.assertEqual(result.size_bytes, 5000)
        self.assertEqual(result.content_type, "application/octet-stream")

    def test_filename_falls_back_to_url(self) -> None:
        result = self.resolve("/file/url-name.txt")
        self.assertEqual(result.filename, "url-name.txt")
        self.assertEqual(result.size_bytes, 11)
        self.assertEqual(result.content_type, "text/plain")

    def test_legacy_binary_content_type_is_a_file(self) -> None:
        result = self.resolve("/file/legacy-binary")
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FILE)
        self.assertEqual(result.filename, "legacy-binary")
        self.assertEqual(result.size_bytes, 64)

    def test_file_without_content_type_uses_url_extension(self) -> None:
        result = self.resolve("/files/archive.zip?raw=1")
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FILE)
        self.assertEqual(result.status, 206)
        self.assertEqual(result.filename, "archive.zip")
        self.assertEqual(result.size_bytes, 100)
        self.assertTrue(result.can_open_fdm)

    def test_html_attachment_is_a_file_not_a_page(self) -> None:
        result = self.resolve("/files/report.html")
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FILE)
        self.assertEqual(result.status, 200)
        self.assertEqual(result.filename, "report.html")
        self.assertEqual(result.content_type, "text/html; charset=utf-8")
        self.assertEqual(result.size_bytes, len(ATTACHMENT_HTML.encode("utf-8")))
        self.assertTrue(result.can_open_fdm)

    def test_file_without_type_or_extension_uses_range_total(self) -> None:
        result = self.resolve("/file/no-type")
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FILE)
        self.assertEqual(result.filename, "no-type")
        self.assertEqual(result.size_bytes, 40)
        self.assertTrue(result.can_open_fdm)

    def test_empty_file_is_retried_after_416(self) -> None:
        result = self.resolve("/empty-file")
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.status, 200)
        self.assertEqual(result.size_bytes, 0)
        self.assertEqual(result.size_display, "0 bytes")
        self.assertTrue(result.can_open_fdm)

    # ---- VikingFile and generic pages ---------------------------------------
    def test_vikingfile_captcha_page_shows_metadata_and_action(self) -> None:
        result = self.resolve("/page-captcha")
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.kind, ContentKind.WEBPAGE)
        self.assertEqual(result.status, 200)
        self.assertEqual(result.filename, "Demo Setup.exe")
        self.assertEqual(result.size_display, "12.5 MB (as listed by VikingFile)")
        self.assertTrue(result.vikingfile_page)
        self.assertIn("Cloudflare", result.hint or "")
        self.assertIn("Open in browser", result.hint or "")
        self.assertIn("does not solve captchas", result.hint or "")
        self.assertTrue(result.can_copy)
        self.assertFalse(result.can_open_fdm)
        self.assertTrue(any("VikingFile page" in note for note in result.notes))
        # The page was larger than the probe, so it was fetched a second time.
        page_requests = [
            r for r in self.server.requests if r["path"] == "/page-captcha"  # type: ignore[attr-defined]
        ]
        self.assertEqual(len(page_requests), 2)
        self.assertNotIn("range", page_requests[-1]["headers"])

    def test_page_with_ready_link_is_followed(self) -> None:
        result = self.resolve("/page-direct")
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FILE)
        self.assertEqual(result.final_url, self.base + "/file/from-page")
        # The page gives a real filename; the extensionless endpoint path does not.
        self.assertEqual(result.filename, "Direct Link.bin")
        self.assertEqual(result.size_bytes, 321)
        self.assertIn("Found the direct file link", result.message)
        self.assertTrue(any("file name comes from the VikingFile page" in note for note in result.notes))
        self.assertNotIn("/file/report.txt", [r["path"] for r in self.server.requests])  # type: ignore[attr-defined]

    def test_vikingfile_not_found_page_is_friendly(self) -> None:
        result = self.resolve("/missing")
        self.assertEqual(result.state, ResolveState.FAILED)
        self.assertEqual(result.kind, ContentKind.WEBPAGE)
        self.assertEqual(result.status, 404)
        self.assertIsNone(result.filename)
        self.assertIn("VikingFile reports that this file was not found", result.message)
        self.assertIn("expired", result.hint or "")
        self.assertTrue(result.can_copy)
        self.assertFalse(result.can_open_fdm)
        self.assertEqual(result.final_url, self.base + "/missing")

    def test_gone_link_is_reported_as_expired(self) -> None:
        result = self.resolve("/expired-410")
        self.assertEqual(result.state, ResolveState.FAILED)
        self.assertEqual(result.status, 410)
        self.assertIn("expired or the file was removed", result.message)

    def test_generic_html_page_is_not_treated_as_file(self) -> None:
        result = self.resolve("/page-generic")
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.kind, ContentKind.WEBPAGE)
        self.assertIn("HTML web page, not an actual file", result.message)
        self.assertIn("Select Open in browser", result.hint or "")
        self.assertFalse(result.vikingfile_page)
        self.assertFalse(result.can_open_fdm)

    def test_json_response_is_other_not_file(self) -> None:
        result = self.resolve("/json")
        self.assertEqual(result.kind, ContentKind.OTHER)
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.content_type, "application/json")
        self.assertFalse(result.can_open_fdm)

    def test_gzip_html_page_is_decoded(self) -> None:
        result = self.resolve("/gzip-page")
        self.assertEqual(result.kind, ContentKind.WEBPAGE)
        self.assertEqual(result.filename, "Demo Setup.exe")
        self.assertTrue(result.vikingfile_page)

    # ---- temporary URLs ------------------------------------------------------
    def test_signed_link_that_expired_reports_expiry(self) -> None:
        result = self.resolve(f"/signed-expired?Expires={PAST}&Signature=abc")
        self.assertEqual(result.state, ResolveState.FAILED)
        self.assertEqual(result.status, 403)
        self.assertIsNotNone(result.signed_expiry)
        self.assertIn("signed download link expired at", result.message)
        self.assertIn("Resolve the original VikingFile link again", result.hint or "")

    def test_future_signed_link_is_ready_with_temporary_hint(self) -> None:
        result = self.resolve(f"/signed-file?Expires={FUTURE}&Signature=abc")
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FILE)
        self.assertIsNotNone(result.signed_expiry)
        self.assertIn("Temporary link: expires", result.hint or "")
        self.assertIn("in about", result.hint or "")
        self.assertTrue(result.can_open_fdm)

    def test_aws_presigned_expiry_is_calculated(self) -> None:
        base_time = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=60)
        stamp = base_time.strftime("%Y%m%dT%H%M%SZ")
        result = self.resolve(
            f"/aws-file?X-Amz-Date={stamp}&X-Amz-Expires=600&X-Amz-Signature=abc"
        )
        self.assertEqual(result.state, ResolveState.READY)
        expected = base_time.timestamp() + 600
        self.assertAlmostEqual(result.signed_expiry.timestamp(), expected, delta=1)  # type: ignore[union-attr]

    # ---- redirect and input failures ---------------------------------------
    def test_redirect_loop_is_friendly(self) -> None:
        with self.assertRaises(ResolverError) as caught:
            self.resolve("/loop-a")
        self.assertEqual(caught.exception.code, "redirect_loop")
        self.assertIn("loop", caught.exception.message.lower())
        self.assertTrue(caught.exception.hint)

    def test_too_many_redirects_is_friendly(self) -> None:
        with self.assertRaises(ResolverError) as caught:
            self.resolve("/too-many/0", max_redirects=3)
        self.assertEqual(caught.exception.code, "too_many_redirects")
        self.assertIn("more than 3 times", caught.exception.message)

    def test_redirect_without_location_is_a_result_not_a_crash(self) -> None:
        result = self.resolve("/no-location")
        self.assertEqual(result.state, ResolveState.FAILED)
        self.assertEqual(result.status, 302)
        self.assertIn("without a usable redirect", result.message)

    def test_permissive_jar_never_leaks_cookies_to_other_hosts(self) -> None:
        jar = FakeJar()
        result = self.resolve("/redirect-start", cookie_jar=jar)
        self.assertEqual(result.state, ResolveState.READY)
        self.assertFalse(result.used_cookies)
        self.assertEqual(jar.calls, [])
        for request in self.server.requests:  # type: ignore[attr-defined]
            self.assertNotIn("cookie", request["headers"])
            self.assertNotIn("authorization", request["headers"])

    def test_invalid_links_raise_clear_errors(self) -> None:
        cases = [
            ("", "empty_url"),
            ("   ", "empty_url"),
            ("ftp://example.com/file", "unsupported_scheme"),
            ("https://", "bad_url"),
            ("https://user:pass@example.com/file", "url_credentials"),
            ("https://example.com:bad/file", "bad_url"),
            ("https://example.com/a\nb", "bad_url"),
        ]
        for raw, code in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ResolverError) as caught:
                    Resolver(self.options()).resolve(raw)
                self.assertEqual(caught.exception.code, code)
                self.assertTrue(caught.exception.message)

    def test_normalize_url_and_redact_url(self) -> None:
        self.assertEqual(
            normalize_url(" vikingfile.com/f/AbC "), "https://vikingfile.com/f/AbC"
        )
        self.assertEqual(
            normalize_url("https://vikingfile.com/f/a b?x=1#frag"),
            "https://vikingfile.com/f/a%20b?x=1",
        )
        self.assertEqual(
            redact_url("https://user:pass@example.com/a/b?token=secret#frag"),
            "https://example.com/a/b?<redacted>",
        )
        self.assertNotIn("secret", redact_url("https://example.com/a?token=secret"))


if __name__ == "__main__":
    unittest.main()
