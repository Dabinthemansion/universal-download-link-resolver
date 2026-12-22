"""Read VikingFile sign-in cookies from local browsers, on explicit consent.

Only cookies for VikingFile domains are read. Cookie values are never logged,
saved, or sent to any host other than VikingFile domains over HTTPS.
"""

from __future__ import annotations

import base64
import contextlib
import ctypes
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator
from urllib.parse import urlsplit

from .domains import VIKING_DOMAINS, is_vikingfile_host

try:  # Firefox-family reading still works if cryptography is unavailable.
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:  # pragma: no cover - the packaged app includes cryptography.
    AESGCM = None  # type: ignore[assignment]


class SessionError(Exception):
    """A browser session could not be read. The message is safe to show."""


class _AppBoundError(Exception):
    """Cookies exist, but use app-bound encryption that this app cannot read."""


class _StoreError(Exception):
    """One browser profile could not be read."""


BROWSER_ORDER: tuple[str, ...] = (
    "Microsoft Edge",
    "Google Chrome",
    "Mozilla Firefox",
    "Zen Browser",
    "Brave",
    "Chromium",
)

# Path parts below %LOCALAPPDATA% to each Chromium-based browser's user data.
CHROMIUM_PATHS: dict[str, tuple[str, ...]] = {
    "Microsoft Edge": ("Microsoft", "Edge", "User Data"),
    "Google Chrome": ("Google", "Chrome", "User Data"),
    "Brave": ("BraveSoftware", "Brave-Browser", "User Data"),
    "Chromium": ("Chromium", "User Data"),
}

# Path parts below %APPDATA% to each Firefox-family browser's Profiles folder.
FIREFOX_FAMILY_PATHS: dict[str, tuple[str, ...]] = {
    "Mozilla Firefox": ("Mozilla", "Firefox", "Profiles"),
    "Zen Browser": ("zen", "Profiles"),
}


@dataclass(frozen=True)
class BrowserCookie:
    """One cookie belonging to a VikingFile domain."""

    name: str
    value: str
    domain: str
    path: str = "/"
    expires: float | None = None
    host_only: bool = False


def _valid_cookie_pair(name: str, value: str) -> bool:
    if not name or not value:
        return False
    if any(ch in name for ch in "=;,\r\n\t ") or any(ord(ch) < 32 for ch in name):
        return False
    if any(ch in value for ch in "\r\n\0;"):
        return False
    return True


def _host_matches(host: str, cookie_domain: str, host_only: bool = False) -> bool:
    """Match a request host to a cookie domain; host-only cookies stay exact."""
    domain = cookie_domain.lower().lstrip(".").rstrip(".")
    if host_only:
        return host == domain
    return host == domain or host.endswith("." + domain)


def _path_matches(request_path: str, cookie_path: str) -> bool:
    cookie_path = cookie_path or "/"
    if not cookie_path.startswith("/"):
        cookie_path = "/" + cookie_path
    if cookie_path == "/" or request_path == cookie_path:
        return True
    if request_path.startswith(cookie_path):
        return cookie_path.endswith("/") or request_path[len(cookie_path)] == "/"
    return False


class VikingCookieJar:
    """Sends cookies only to VikingFile domains, only over HTTPS."""

    def __init__(self, cookies: list[BrowserCookie] | tuple[BrowserCookie, ...]):
        self.cookies: tuple[BrowserCookie, ...] = tuple(cookies)
        self.used_hosts: set[str] = set()

    def __len__(self) -> int:
        return len(self.cookies)

    def header_for(self, url: str, *, now: float | None = None) -> str | None:
        """Return a Cookie header value for *url*, or None.

        Non-VikingFile hosts and plain HTTP never receive cookies.
        """
        try:
            parts = urlsplit(url)
            if parts.scheme.lower() != "https":
                return None
            host = (parts.hostname or "").lower().rstrip(".")
            if not is_vikingfile_host(host):
                return None
            _ = parts.port  # triggers ValueError for a malformed port
        except ValueError:
            return None

        now_ts = time.time() if now is None else now
        request_path = parts.path or "/"
        selected = [
            c
            for c in self.cookies
            if _host_matches(host, c.domain, c.host_only)
            and (c.expires is None or c.expires > now_ts)
            and _path_matches(request_path, c.path)
            and _valid_cookie_pair(c.name, c.value)
        ]
        if not selected:
            return None
        selected.sort(key=lambda c: (-len(c.path or "/"), len(c.name)))
        self.used_hosts.add(host)
        return "; ".join(f"{c.name}={c.value}" for c in selected)


@dataclass(frozen=True)
class BrowserSession:
    """Cookies loaded from one browser, plus any non-fatal warnings."""

    browser: str
    label: str
    cookies: tuple[BrowserCookie, ...]
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def jar(self) -> VikingCookieJar:
        return VikingCookieJar(self.cookies)


@dataclass(frozen=True)
class _CookieStore:
    browser: str
    profile: str
    db_path: Path
    kind: str  # "chromium" or "firefox"
    local_state: Path | None = None


def _default_dirs() -> tuple[Path, Path]:
    home = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
    roaming = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
    return local, roaming


def _profile_sort_key(path: Path) -> tuple[int, str]:
    return (0 if path.name.lower() == "default" else 1, path.name.lower())


def _find_stores(
    browser: str, local_app_data: Path, app_data: Path
) -> list[_CookieStore]:
    stores: list[_CookieStore] = []
    moz_parts = FIREFOX_FAMILY_PATHS.get(browser)
    if moz_parts is not None:
        base = app_data.joinpath(*moz_parts)
        if not base.is_dir():
            return stores
        for profile in sorted(base.iterdir(), key=_profile_sort_key):
            db = profile / "cookies.sqlite"
            if profile.is_dir() and db.is_file():
                stores.append(
                    _CookieStore(browser, profile.name, db, "firefox")
                )
        return stores

    parts = CHROMIUM_PATHS.get(browser)
    if parts is None:
        return stores
    base = local_app_data.joinpath(*parts)
    if not base.is_dir():
        return stores
    local_state = base / "Local State"
    for profile in sorted(base.iterdir(), key=_profile_sort_key):
        if not profile.is_dir():
            continue
        if profile.name.lower() in {"guest profile", "system profile"}:
            continue
        for relative in (Path("Network") / "Cookies", Path("Cookies")):
            db = profile / relative
            if db.is_file():
                stores.append(
                    _CookieStore(
                        browser,
                        profile.name,
                        db,
                        "chromium",
                        local_state if local_state.is_file() else None,
                    )
                )
                break
    return stores


def available_browsers(
    *,
    local_app_data: str | os.PathLike[str] | None = None,
    app_data: str | os.PathLike[str] | None = None,
) -> list[str]:
    """Return installed supported browsers that have a cookie database."""
    default_local, default_roaming = _default_dirs()
    local = Path(local_app_data) if local_app_data is not None else default_local
    roaming = Path(app_data) if app_data is not None else default_roaming
    return [b for b in BROWSER_ORDER if _find_stores(b, local, roaming)]


if os.name == "nt":
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_char)),
        ]


def _dpapi_unprotect(blob: bytes) -> bytes:
    """Unlock a Windows DPAPI blob for the current user only."""
    if os.name != "nt":  # pragma: no cover - this is a Windows app.
        raise OSError("Windows DPAPI is not available on this system.")
    if not blob:
        raise OSError("Empty DPAPI blob.")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    buffer = ctypes.create_string_buffer(blob, len(blob))
    data_in = _DataBlob(len(blob), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    data_out = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(data_in), None, None, None, None, 0, ctypes.byref(data_out)
    )
    if not ok:
        raise OSError(f"DPAPI error {ctypes.GetLastError()}")
    try:
        return ctypes.string_at(data_out.pbData, data_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(data_out.pbData, ctypes.c_void_p))


@contextlib.contextmanager
def _snapshot(db_path: Path) -> Iterator[Path]:
    """Copy a live browser database (and its WAL) to a private temp folder."""
    with tempfile.TemporaryDirectory(prefix="vfr-cookies-") as tmp:
        target = Path(tmp) / "cookies.sqlite"
        try:
            shutil.copy2(db_path, target)
            for suffix in ("-wal", "-shm"):
                side = Path(str(db_path) + suffix)
                if side.is_file():
                    shutil.copy2(side, Path(str(target) + suffix))
        except OSError as exc:
            raise _StoreError(
                f"The cookie database could not be copied ({type(exc).__name__})."
            ) from exc
        yield target


def _host_where(column: str) -> tuple[str, list[str]]:
    clauses: list[str] = []
    params: list[str] = []
    for domain in VIKING_DOMAINS:
        clauses.extend(
            [
                f"lower({column}) = ?",
                f"lower({column}) = ?",
                f"lower({column}) LIKE ?",
            ]
        )
        params.extend([domain, "." + domain, "%." + domain])
    return "(" + " OR ".join(clauses) + ")", params


def _chromium_aes_key(local_state: Path) -> bytes:
    try:
        state = json.loads(local_state.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise _StoreError("The browser's Local State file could not be read.") from exc
    os_crypt = state.get("os_crypt") if isinstance(state, dict) else None
    encoded = os_crypt.get("encrypted_key") if isinstance(os_crypt, dict) else None
    if not isinstance(encoded, str) or not encoded:
        raise _StoreError("The browser's cookie key was not found in Local State.")
    try:
        blob = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise _StoreError("The browser's cookie key has an invalid format.") from exc
    if not blob.startswith(b"DPAPI"):
        raise _StoreError("The browser's cookie key has an unknown format.")
    try:
        key = _dpapi_unprotect(blob[5:])
    except OSError as exc:
        raise _StoreError("Windows could not unlock the browser's cookie key.") from exc
    if len(key) not in (16, 24, 32):
        raise _StoreError("The browser's cookie key has an unexpected length.")
    return key


def _decrypt_chromium_value(
    encrypted: bytes, host_key: str, aes_key: bytes, db_version: int
) -> str:
    if encrypted.startswith(b"v20"):
        raise _AppBoundError()
    if encrypted.startswith((b"v10", b"v11")):
        if AESGCM is None:
            raise RuntimeError("cryptography is not installed")
        payload = encrypted[3:]
        if len(payload) < 12 + 16:
            raise ValueError("Encrypted cookie is too short.")
        nonce, ciphertext = payload[:12], payload[12:]
        plaintext = AESGCM(aes_key).decrypt(nonce, ciphertext, None)
    else:
        # Very old Chromium builds stored a raw DPAPI blob.
        plaintext = _dpapi_unprotect(encrypted)

    if len(plaintext) >= 32:
        digest = hashlib.sha256(host_key.encode("utf-8")).digest()
        if plaintext[:32] == digest:
            plaintext = plaintext[32:]
        elif db_version >= 24:
            raise ValueError("Cookie domain binding check failed.")
    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError:
        return plaintext.decode("latin-1")


def _read_chromium_store(store: _CookieStore, now_ts: float) -> tuple[list[BrowserCookie], int]:
    """Return (usable cookies, count of app-bound cookies) for one profile."""
    with _snapshot(store.db_path) as db_copy:
        try:
            connection = sqlite3.connect(str(db_copy))
            connection.row_factory = sqlite3.Row
            try:
                version = 0
                try:
                    row = connection.execute(
                        "SELECT value FROM meta WHERE key = 'version'"
                    ).fetchone()
                    if row is not None:
                        version = int(str(row[0]))
                except (sqlite3.Error, ValueError):
                    version = 0
                where, params = _host_where("host_key")
                rows = connection.execute(
                    "SELECT host_key, name, value, encrypted_value, path, expires_utc "
                    f"FROM cookies WHERE {where}",
                    params,
                ).fetchall()
            finally:
                connection.close()
        except sqlite3.Error as exc:
            raise _StoreError(
                f"The cookie database could not be read ({type(exc).__name__})."
            ) from exc

    cookies: list[BrowserCookie] = []
    protected = 0
    decrypt_errors = 0
    aes_key: bytes | None = None
    key_attempted = False
    key_error: Exception | None = None

    for row in rows:
        raw_host = str(row["host_key"] or "")
        host_only = not raw_host.startswith(".")
        domain = raw_host.lower().lstrip(".").rstrip(".")
        if not is_vikingfile_host(domain):
            continue
        try:
            expires_utc = int(row["expires_utc"] or 0)
        except (TypeError, ValueError):
            expires_utc = 0
        expires: float | None = None
        if expires_utc > 0:
            unix_time = expires_utc / 1_000_000 - 11644473600
            if unix_time <= now_ts:
                continue
            if unix_time <= 253402300799:  # Before the year 9999.
                expires = unix_time
        name = str(row["name"] or "")
        value = str(row["value"] or "")
        encrypted = bytes(row["encrypted_value"] or b"")
        if not value and encrypted:
            if encrypted.startswith(b"v20"):
                protected += 1
                continue
            if not key_attempted:
                key_attempted = True
                try:
                    if store.local_state is None:
                        raise _StoreError(
                            "The browser's Local State file was not found."
                        )
                    aes_key = _chromium_aes_key(store.local_state)
                except (_StoreError, OSError, ValueError) as exc:
                    key_error = exc
                    aes_key = None
            if aes_key is None:
                decrypt_errors += 1
                continue
            try:
                value = _decrypt_chromium_value(
                    encrypted, raw_host, aes_key, version
                )
            except _AppBoundError:
                protected += 1
                continue
            except Exception:
                decrypt_errors += 1
                continue
        if not _valid_cookie_pair(name, value):
            continue
        cookies.append(
            BrowserCookie(
                name=name,
                value=value,
                domain=domain,
                path=str(row["path"] or "/"),
                expires=expires,
                host_only=host_only,
            )
        )

    if not cookies:
        if key_error is not None and decrypt_errors > 0:
            raise _StoreError(str(key_error) or "The browser cookie key could not be read.")
        if protected > 0 and decrypt_errors == 0:
            raise _AppBoundError()
        if decrypt_errors > 0:
            raise _StoreError("The browser's VikingFile cookies could not be decrypted.")
    return cookies, protected


def _read_firefox_store(store: _CookieStore, now_ts: float) -> tuple[list[BrowserCookie], int]:
    """Return (usable cookies, 0) for one Firefox-family profile."""
    with _snapshot(store.db_path) as db_copy:
        try:
            connection = sqlite3.connect(str(db_copy))
            connection.row_factory = sqlite3.Row
            try:
                where, params = _host_where("host")
                rows = connection.execute(
                    "SELECT name, value, host, path, expiry FROM moz_cookies "
                    f"WHERE {where}",
                    params,
                ).fetchall()
            finally:
                connection.close()
        except sqlite3.Error as exc:
            raise _StoreError(
                f"The {store.browser} cookie database could not be read "
                f"({type(exc).__name__})."
            ) from exc

    cookies: list[BrowserCookie] = []
    for row in rows:
        raw_host = str(row["host"] or "")
        host_only = not raw_host.startswith(".")
        domain = raw_host.lower().lstrip(".").rstrip(".")
        if not is_vikingfile_host(domain):
            continue
        try:
            expiry = int(row["expiry"] or 0)
        except (TypeError, ValueError):
            expiry = 0
        expires: float | None = None
        if expiry > 0:
            if expiry <= now_ts:
                continue
            if expiry <= 253402300799:  # Before the year 9999.
                expires = float(expiry)
        name = str(row["name"] or "")
        value = str(row["value"] or "")
        if not _valid_cookie_pair(name, value):
            continue
        cookies.append(
            BrowserCookie(
                name=name,
                value=value,
                domain=domain,
                path=str(row["path"] or "/"),
                expires=expires,
                host_only=host_only,
            )
        )
    return cookies, 0


_SHORT_BROWSER_NAMES = {
    "Microsoft Edge": "Edge",
    "Google Chrome": "Chrome",
    "Mozilla Firefox": "Firefox",
}


def _join_or(items: tuple[str, ...]) -> str:
    return ", ".join(items[:-1]) + f", or {items[-1]}"


def _alternate_browser_advice(failed: str | None = None) -> str:
    """Suggest another browser without naming the one that just failed."""
    if failed == "Mozilla Firefox":
        return "use Zen Browser if it is installed, or resolve without browser sign-in"
    if failed == "Zen Browser":
        return "use Firefox if it is installed, or resolve without browser sign-in"
    return "use Firefox or Zen Browser, or resolve without browser sign-in"


def _alternate_browser_sentence(failed: str | None = None) -> str:
    advice = _alternate_browser_advice(failed)
    return advice[0].upper() + advice[1:] + "."


def _normalize_browser_choice(preferred: str | None) -> str:
    text = (preferred or "Auto").strip()
    lowered = text.lower()
    if lowered.startswith("auto"):
        return "Auto"
    for browser in BROWSER_ORDER:
        if lowered == browser.lower() or lowered.startswith(browser.lower()):
            return browser
    choices = _join_or(("Auto", *BROWSER_ORDER))
    raise SessionError(f"That browser is not supported. Choose {choices}.")


def load_session(
    preferred: str = "Auto",
    *,
    local_app_data: str | os.PathLike[str] | None = None,
    app_data: str | os.PathLike[str] | None = None,
    now: float | None = None,
) -> BrowserSession:
    """Load VikingFile cookies from one browser.

    With "Auto", browsers are tried in a fixed order and the first one with
    readable VikingFile cookies wins. Call this only after the user consents.
    """
    default_local, default_roaming = _default_dirs()
    local = Path(local_app_data) if local_app_data is not None else default_local
    roaming = Path(app_data) if app_data is not None else default_roaming
    choice = _normalize_browser_choice(preferred)
    candidates = BROWSER_ORDER if choice == "Auto" else (choice,)
    now_ts = time.time() if now is None else now

    any_store = False
    protected_total = 0
    errors: list[str] = []

    for browser in candidates:
        stores = _find_stores(browser, local, roaming)
        if not stores:
            continue
        any_store = True
        cookies: list[BrowserCookie] = []
        protected = 0
        browser_errors: list[str] = []
        profiles_used: set[str] = set()

        for store in stores:
            try:
                if store.kind == "firefox":
                    store_cookies, store_protected = _read_firefox_store(store, now_ts)
                else:
                    store_cookies, store_protected = _read_chromium_store(store, now_ts)
            except _AppBoundError:
                protected += 1
                continue
            except _StoreError as exc:
                browser_errors.append(str(exc))
                continue
            if store_cookies:
                cookies.extend(store_cookies)
                profiles_used.add(store.profile)
            protected += store_protected

        if cookies:
            deduped: dict[tuple[str, str, str, bool], BrowserCookie] = {}
            for cookie in cookies:
                deduped[
                    (cookie.domain, cookie.name, cookie.path, cookie.host_only)
                ] = cookie
            unique = tuple(deduped.values())
            if len(profiles_used) == 1:
                label = f"{browser} ({next(iter(profiles_used))})"
            else:
                label = f"{browser} ({len(profiles_used)} profiles)"
            warnings: list[str] = []
            if protected > 0:
                warnings.append(
                    f"{protected} VikingFile cookie(s) in {browser} use app-bound "
                    "encryption and were skipped. If sign-in does not work, "
                    f"{_alternate_browser_advice(browser)}."
                )
            return BrowserSession(
                browser=browser,
                label=label,
                cookies=unique,
                warnings=tuple(warnings),
            )

        protected_total += protected
        errors.extend(browser_errors)

    if choice != "Auto":
        if not any_store:
            raise SessionError(
                f"{choice} was not found on this computer with a readable cookie "
                "database. Use another browser, or resolve without browser sign-in."
            )
        if protected_total > 0 and not errors:
            raise SessionError(
                f"{choice} protects its VikingFile cookies with app-bound encryption, "
                f"so this app cannot read them. {_alternate_browser_sentence(choice)}"
            )
        if errors:
            detail = errors[0].rstrip(".")
            extra = (
                f" {protected_total} cookie(s) also use app-bound encryption."
                if protected_total
                else ""
            )
            raise SessionError(
                f"Could not read the VikingFile cookies from {choice}. {detail}.{extra} "
                f"Close the browser and try again, then {_alternate_browser_advice(choice)}."
            )
        raise SessionError(
            f"No VikingFile sign-in cookies were found in {choice}. Sign in at "
            f"https://vikingfile.com in {choice}, then try again, or resolve without "
            "browser sign-in."
        )

    if protected_total > 0 and not errors:
        raise SessionError(
            "VikingFile cookies were found, but the browser protects them with "
            "app-bound encryption, so this app cannot read them. "
            f"{_alternate_browser_sentence()}"
        )
    if errors and any_store:
        detail = errors[0].rstrip(".")
        extra = (
            f" {protected_total} cookie(s) also use app-bound encryption."
            if protected_total
            else ""
        )
        raise SessionError(
            f"No readable VikingFile sign-in cookies were found. {detail}.{extra} "
            f"Close your browsers and try again, then {_alternate_browser_advice()}."
        )
    names = tuple(
        _SHORT_BROWSER_NAMES.get(browser, browser) for browser in BROWSER_ORDER
    )
    raise SessionError(
        f"No VikingFile sign-in cookies were found in {_join_or(names)}. Sign in at "
        "https://vikingfile.com in your browser, then try again, or resolve without "
        "browser sign-in."
    )
