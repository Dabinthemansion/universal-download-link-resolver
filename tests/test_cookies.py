"""Browser cookie reader tests using synthetic databases (never real cookies)."""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from vikingfile_resolver.browser_sessions import (
    BrowserCookie,
    SessionError,
    VikingCookieJar,
    _normalize_browser_choice,
    available_browsers,
    load_session,
)


class CookieJarTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cookies = [
            BrowserCookie("PHPSESSID", "abc", "vikingfile.com"),
            BrowserCookie("pref", "x", "vik1ngf1le.online"),
            BrowserCookie("old", "y", "vikingfile.com", expires=1.0),
            BrowserCookie("pathcookie", "z", "vikingfile.com", "/f"),
            BrowserCookie("bad", "line\nbreak", "vikingfile.com"),
        ]

    def test_hosts_scheme_and_allowlist(self) -> None:
        jar = VikingCookieJar(self.cookies)
        self.assertEqual(
            jar.header_for("https://vikingfile.com/f/abc", now=100.0),
            "pathcookie=z; PHPSESSID=abc",
        )
        self.assertEqual(
            jar.header_for("https://www.vikingfile.com/f/abc", now=100.0),
            "pathcookie=z; PHPSESSID=abc",
        )
        self.assertEqual(
            jar.header_for("https://vik1ngf1le.online/f/abc", now=100.0),
            "pref=x",
        )
        # Plain HTTP, look-alike hosts, and other domains never get cookies.
        for url in (
            "http://vikingfile.com/f/abc",
            "https://evil-vikingfile.com/f/abc",
            "https://vikingfile.com.evil.test/f/abc",
            "https://example.com/f/abc",
            "not a url",
        ):
            with self.subTest(url=url):
                self.assertIsNone(jar.header_for(url, now=100.0))
        self.assertEqual(jar.used_hosts, {"vikingfile.com", "www.vikingfile.com", "vik1ngf1le.online"})

    def test_path_matching_and_expiry(self) -> None:
        jar = VikingCookieJar(self.cookies)
        self.assertEqual(jar.header_for("https://vikingfile.com/f", now=100.0), "pathcookie=z; PHPSESSID=abc")
        self.assertEqual(jar.header_for("https://vikingfile.com/f/abc", now=100.0), "pathcookie=z; PHPSESSID=abc")
        self.assertEqual(jar.header_for("https://vikingfile.com/other", now=100.0), "PHPSESSID=abc")
        # An expiring cookie is sent before its expiry time and skipped after it.
        expiring = VikingCookieJar(
            [BrowserCookie("fresh", "1", "vikingfile.com", expires=10.0)]
        )
        self.assertEqual(expiring.header_for("https://vikingfile.com/f/abc", now=9.0), "fresh=1")
        self.assertIsNone(expiring.header_for("https://vikingfile.com/f/abc", now=11.0))

    def test_bad_cookie_values_are_dropped(self) -> None:
        jar = VikingCookieJar([BrowserCookie("bad", "line\nbreak", "vikingfile.com")])
        self.assertIsNone(jar.header_for("https://vikingfile.com/f/abc"))
        self.assertEqual(len(jar), 1)

    def test_host_only_cookie_is_not_sent_to_subdomains(self) -> None:
        jar = VikingCookieJar(
            [
                BrowserCookie("hostonly", "1", "vikingfile.com", host_only=True),
                BrowserCookie("domainwide", "2", ".vikingfile.com"),
            ]
        )
        self.assertEqual(
            jar.header_for("https://vikingfile.com/f/abc", now=100.0),
            "hostonly=1; domainwide=2",
        )
        self.assertEqual(
            jar.header_for("https://www.vikingfile.com/f/abc", now=100.0),
            "domainwide=2",
        )
        self.assertIsNone(
            VikingCookieJar(
                [BrowserCookie("hostonly", "1", "vikingfile.com", host_only=True)]
            ).header_for("https://cdn.vikingfile.com/f/abc", now=100.0)
        )


# ---- Chromium (Windows DPAPI + AES-GCM) -------------------------------------

if os.name == "nt":
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]

    def _dpapi_protect(data: bytes) -> bytes:
        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DataBlob),
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        crypt32.CryptProtectData.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        buffer = ctypes.create_string_buffer(data, len(data))
        data_in = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
        data_out = _DataBlob()
        ok = crypt32.CryptProtectData(
            ctypes.byref(data_in), "vfr-test", None, None, None, 0, ctypes.byref(data_out)
        )
        if not ok:
            raise OSError(ctypes.GetLastError())
        try:
            return ctypes.string_at(data_out.pbData, data_out.cbData)
        finally:
            kernel32.LocalFree(ctypes.cast(data_out.pbData, ctypes.c_void_p))


def _chrome_time(unix_seconds: float) -> int:
    return int((unix_seconds + 11644473600) * 1_000_000)


def _encrypt_v10(key: bytes, host_key: str, value: str) -> bytes:
    nonce = os.urandom(12)
    plaintext = hashlib.sha256(host_key.encode("utf-8")).digest() + value.encode("utf-8")
    return b"v10" + nonce + AESGCM(key).encrypt(nonce, plaintext, None)


def _make_chromium_store(root: Path, extra_rows: list[tuple] | None = None) -> bytes:
    """Create a fake Chrome user-data folder and return its AES key."""
    key = os.urandom(32)
    user_data = root / "Google" / "Chrome" / "User Data"
    profile = user_data / "Default" / "Network"
    profile.mkdir(parents=True)
    protected_key = _dpapi_protect(key)
    local_state = {
        "os_crypt": {"encrypted_key": base64.b64encode(b"DPAPI" + protected_key).decode("ascii")}
    }
    (user_data / "Local State").write_text(json.dumps(local_state), encoding="utf-8")

    now = time.time()
    rows = [
        (".vikingfile.com", "PHPSESSID", "", _encrypt_v10(key, ".vikingfile.com", "sess-value-1"), "/", 0),
        ("vikingfile.com", "theme", "dark", b"", "/", 0),
        (".example.com", "PHPSESSID", "", _encrypt_v10(key, ".example.com", "do-not-read"), "/", 0),
        (".vikingfile.com", "old", "stale", b"", "/", _chrome_time(now - 3600)),
        (".vikingfile.com", "empty-value", "", b"", "/", 0),
    ]
    if extra_rows:
        rows.extend(extra_rows)

    connection = sqlite3.connect(profile / "Cookies")
    try:
        connection.execute("CREATE TABLE meta (key TEXT NOT NULL PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO meta (key, value) VALUES ('version', '24')")
        connection.execute(
            "CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, "
            "encrypted_value BLOB, path TEXT, expires_utc INTEGER)"
        )
        connection.executemany(
            "INSERT INTO cookies (host_key, name, value, encrypted_value, path, expires_utc) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
        connection.commit()
    finally:
        connection.close()
    return key


def _write_moz_cookies_store(
    profile: Path,
    rows: list[tuple[str, str, str, str, int]] | None = None,
) -> None:
    profile.mkdir(parents=True)
    now = int(time.time())
    connection = sqlite3.connect(profile / "cookies.sqlite")
    try:
        connection.execute(
            "CREATE TABLE moz_cookies (name TEXT, value TEXT, host TEXT, path TEXT, expiry INTEGER)"
        )
        if rows is None:
            rows = [
                ("PHPSESSID", "ff-session", ".vik1ngf1le.online", "/", 0),
                ("sid", "alias-session", "vikingfile.com", "/f", now + 3600),
                ("stale", "old", "vikingfile.com", "/", now - 3600),
                ("other", "do-not-read", "example.com", "/", 0),
            ]
        connection.executemany(
            "INSERT INTO moz_cookies (name, value, host, path, expiry) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        connection.commit()
    finally:
        connection.close()


def _make_firefox_store(roaming: Path, profile_name: str = "test.default-release") -> None:
    _write_moz_cookies_store(
        roaming / "Mozilla" / "Firefox" / "Profiles" / profile_name
    )


def _make_zen_store(roaming: Path, profile_name: str = "test.default (release)") -> None:
    _write_moz_cookies_store(roaming / "zen" / "Profiles" / profile_name)


@unittest.skipUnless(os.name == "nt", "Chromium cookie decryption uses Windows DPAPI")
class BrowserSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-test-")
        self.root = Path(self._temp.name)
        self.local = self.root / "LocalAppData"
        self.roaming = self.root / "AppData"
        self.local.mkdir()
        self.roaming.mkdir()

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_chrome_v10_cookies_are_read_for_vikingfile_only(self) -> None:
        _make_chromium_store(self.local)
        session = load_session("Google Chrome", local_app_data=self.local, app_data=self.roaming)
        self.assertEqual(session.browser, "Google Chrome")
        self.assertEqual(session.label, "Google Chrome (Default)")
        values = {(c.domain, c.name): c.value for c in session.cookies}
        self.assertEqual(values[("vikingfile.com", "PHPSESSID")], "sess-value-1")
        self.assertEqual(values[("vikingfile.com", "theme")], "dark")
        self.assertEqual(len(values), 2)
        self.assertNotIn("do-not-read", values.values())
        self.assertNotIn("stale", values.values())
        self.assertEqual(session.warnings, ())

        by_name = {cookie.name: cookie for cookie in session.cookies}
        self.assertFalse(by_name["PHPSESSID"].host_only)
        self.assertTrue(by_name["theme"].host_only)
        jar = session.jar()
        subdomain_header = jar.header_for("https://www.vikingfile.com/f/abc") or ""
        self.assertIn("PHPSESSID=sess-value-1", subdomain_header)
        self.assertNotIn("theme=dark", subdomain_header)
        exact_header = jar.header_for("https://vikingfile.com/f/abc") or ""
        self.assertIn("theme=dark", exact_header)

    def test_chrome_v20_only_reports_app_bound_encryption(self) -> None:
        self._make_v20_only_store()
        with self.assertRaises(SessionError) as caught:
            load_session("Google Chrome", local_app_data=self.local, app_data=self.roaming)
        self.assertIn("app-bound encryption", str(caught.exception))
        self.assertIn("Firefox", str(caught.exception))

    def _make_v20_only_store(self) -> None:
        # Build a valid Local State, then replace the cookie table with one v20 row.
        _make_chromium_store(self.local)
        db = self.local / "Google" / "Chrome" / "User Data" / "Default" / "Network" / "Cookies"
        connection = sqlite3.connect(db)
        try:
            connection.execute("DELETE FROM cookies")
            connection.execute(
                "INSERT INTO cookies (host_key, name, value, encrypted_value, path, expires_utc) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (".vikingfile.com", "PHPSESSID", "", b"v20" + b"x" * 48, "/", 0),
            )
            connection.commit()
        finally:
            connection.close()

    def test_mixed_v10_and_v20_returns_readable_cookies_with_warning(self) -> None:
        _make_chromium_store(
            self.local,
            extra_rows=[(".vikingfile.com", "protected", "", b"v20" + b"x" * 48, "/", 0)],
        )
        session = load_session("Google Chrome", local_app_data=self.local, app_data=self.roaming)
        self.assertEqual(len(session.cookies), 2)
        self.assertEqual(len(session.warnings), 1)
        self.assertIn("app-bound encryption", session.warnings[0])

    def test_firefox_cookies_are_read(self) -> None:
        _make_firefox_store(self.roaming)
        session = load_session("Mozilla Firefox", local_app_data=self.local, app_data=self.roaming)
        self.assertEqual(session.browser, "Mozilla Firefox")
        self.assertEqual(session.label, "Mozilla Firefox (test.default-release)")
        values = {c.name: c.value for c in session.cookies}
        self.assertEqual(values, {"PHPSESSID": "ff-session", "sid": "alias-session"})
        by_name = {cookie.name: cookie for cookie in session.cookies}
        self.assertFalse(by_name["PHPSESSID"].host_only)
        self.assertTrue(by_name["sid"].host_only)

    def test_zen_browser_cookies_are_read(self) -> None:
        _make_zen_store(self.roaming)
        session = load_session("Zen Browser", local_app_data=self.local, app_data=self.roaming)
        self.assertEqual(session.browser, "Zen Browser")
        self.assertEqual(session.label, "Zen Browser (test.default (release))")
        values = {c.name: c.value for c in session.cookies}
        self.assertEqual(values, {"PHPSESSID": "ff-session", "sid": "alias-session"})
        by_name = {cookie.name: cookie for cookie in session.cookies}
        self.assertFalse(by_name["PHPSESSID"].host_only)
        self.assertTrue(by_name["sid"].host_only)
        jar = session.jar()
        self.assertEqual(
            jar.header_for("https://vik1ngf1le.online/f/abc"), "PHPSESSID=ff-session"
        )
        self.assertIsNone(jar.header_for("https://www.vikingfile.com/f/abc"))
        self.assertEqual(
            jar.header_for("https://vikingfile.com/f/abc"), "sid=alias-session"
        )
        self.assertIsNone(jar.header_for("https://vikingfile.com/other"))

    def test_zen_browser_database_error_names_zen(self) -> None:
        profile = self.roaming / "zen" / "Profiles" / "broken.default"
        profile.mkdir(parents=True)
        (profile / "cookies.sqlite").write_text("not a database", encoding="utf-8")
        with self.assertRaises(SessionError) as caught:
            load_session("Zen Browser", local_app_data=self.local, app_data=self.roaming)
        text = str(caught.exception)
        self.assertIn("from Zen Browser", text)
        self.assertIn("The Zen Browser cookie database could not be read", text)
        self.assertIn("then use Firefox if it is installed", text)
        self.assertNotIn("use Firefox or Zen Browser", text)

    def test_zen_browser_reads_live_wal_database(self) -> None:
        profile = self.roaming / "zen" / "Profiles" / "live.default (release)"
        profile.mkdir(parents=True)
        writer = sqlite3.connect(profile / "cookies.sqlite")
        try:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute(
                "CREATE TABLE moz_cookies (name TEXT, value TEXT, host TEXT, path TEXT, expiry INTEGER)"
            )
            writer.execute(
                "INSERT INTO moz_cookies (name, value, host, path, expiry) VALUES (?, ?, ?, ?, ?)",
                ("PHPSESSID", "wal-session", ".vikingfile.com", "/", 0),
            )
            writer.commit()
            self.assertTrue((profile / "cookies.sqlite-wal").is_file())
            session = load_session(
                "Zen Browser", local_app_data=self.local, app_data=self.roaming
            )
        finally:
            writer.close()
        self.assertEqual(session.browser, "Zen Browser")
        self.assertEqual(
            {c.name: c.value for c in session.cookies}, {"PHPSESSID": "wal-session"}
        )

    def test_firefox_database_error_suggests_zen_not_firefox(self) -> None:
        profile = self.roaming / "Mozilla" / "Firefox" / "Profiles" / "broken.default"
        profile.mkdir(parents=True)
        (profile / "cookies.sqlite").write_text("not a database", encoding="utf-8")
        with self.assertRaises(SessionError) as caught:
            load_session("Mozilla Firefox", local_app_data=self.local, app_data=self.roaming)
        text = str(caught.exception)
        self.assertIn("then use Zen Browser if it is installed", text)
        self.assertNotIn("use Firefox or Zen Browser", text)

    def test_empty_zen_database_reports_no_cookies(self) -> None:
        _write_moz_cookies_store(
            self.roaming / "zen" / "Profiles" / "empty.default (release)",
            rows=[],
        )
        with self.assertRaises(SessionError) as caught:
            load_session("Zen Browser", local_app_data=self.local, app_data=self.roaming)
        self.assertIn(
            "No VikingFile sign-in cookies were found in Zen Browser",
            str(caught.exception),
        )

    def test_auto_prefers_chrome_then_falls_back_to_firefox(self) -> None:
        _make_firefox_store(self.roaming)
        session = load_session("Auto", local_app_data=self.local, app_data=self.roaming)
        self.assertEqual(session.browser, "Mozilla Firefox")
        _make_chromium_store(self.local)
        session = load_session("Auto", local_app_data=self.local, app_data=self.roaming)
        self.assertEqual(session.browser, "Google Chrome")

    def test_auto_uses_zen_when_it_has_the_only_cookies(self) -> None:
        _make_zen_store(self.roaming)
        session = load_session("Auto", local_app_data=self.local, app_data=self.roaming)
        self.assertEqual(session.browser, "Zen Browser")

    def test_auto_falls_through_firefox_without_vikingfile_cookies_to_zen(self) -> None:
        _write_moz_cookies_store(
            self.roaming / "Mozilla" / "Firefox" / "Profiles" / "empty.default-release",
            rows=[("other", "do-not-read", "example.com", "/", 0)],
        )
        _make_zen_store(self.roaming)
        self.assertEqual(
            available_browsers(local_app_data=self.local, app_data=self.roaming),
            ["Mozilla Firefox", "Zen Browser"],
        )
        session = load_session("Auto", local_app_data=self.local, app_data=self.roaming)
        self.assertEqual(session.browser, "Zen Browser")

    def test_available_browsers_and_missing_cookies(self) -> None:
        self.assertEqual(available_browsers(local_app_data=self.local, app_data=self.roaming), [])
        with self.assertRaises(SessionError) as caught:
            load_session("Auto", local_app_data=self.local, app_data=self.roaming)
        self.assertIn("No VikingFile sign-in cookies were found", str(caught.exception))
        _make_firefox_store(self.roaming)
        self.assertEqual(available_browsers(local_app_data=self.local, app_data=self.roaming), ["Mozilla Firefox"])
        with self.assertRaises(SessionError) as caught:
            load_session("Microsoft Edge", local_app_data=self.local, app_data=self.roaming)
        self.assertIn("not found", str(caught.exception))

    def test_available_browsers_lists_zen_browser(self) -> None:
        _make_zen_store(self.roaming)
        self.assertEqual(
            available_browsers(local_app_data=self.local, app_data=self.roaming),
            ["Zen Browser"],
        )
        _make_firefox_store(self.roaming)
        self.assertEqual(
            available_browsers(local_app_data=self.local, app_data=self.roaming),
            ["Mozilla Firefox", "Zen Browser"],
        )

    def test_browser_choice_normalization(self) -> None:
        self.assertEqual(_normalize_browser_choice("auto"), "Auto")
        self.assertEqual(_normalize_browser_choice("Google Chrome"), "Google Chrome")
        self.assertEqual(_normalize_browser_choice("Zen Browser"), "Zen Browser")
        with self.assertRaises(SessionError) as caught:
            _normalize_browser_choice("Internet Explorer")
        self.assertIn("Zen Browser", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
