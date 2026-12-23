"""MEGA provider for public single-file links.

MEGA encrypts file attributes and file bytes in the browser. This module uses
the link's decryption key locally to decrypt the file name and size through the
documented SDK-style API flow. It does not hand an encrypted stream URL to FDM;
the browser remains the download path.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import time
import urllib.parse

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ..models import ContentKind, ResolveResult, ResolveState, ResolverError
from .base import (
    HostMatcher,
    LinkInfo,
    Provider,
    ProviderCapabilities,
    ProviderContext,
    clean_filename,
    host_from_url,
    parse_size,
    validate_endpoint,
)

_HANDLE_RE = re.compile(r"^[A-Za-z0-9_-]{6,32}$")


def _parse_mega_link(url: str) -> tuple[str, str | None, str | None]:
    """Return (kind, handle_or_id, fragment_key)."""
    parts = urllib.parse.urlsplit(url)
    fragment = parts.fragment.strip()
    segments = [urllib.parse.unquote(item) for item in parts.path.split("/") if item]
    lower = [item.lower() for item in segments]

    if fragment.startswith("F!"):
        pieces = fragment[2:].split("!")
        return "folder", pieces[0] if pieces else None, pieces[1] if len(pieces) > 1 else ""
    if fragment.startswith("!"):
        pieces = fragment[1:].split("!")
        if len(pieces) >= 2:
            return "file", pieces[0], pieces[1]
        return "unknown", None, None
    if fragment.startswith("P!"):
        handle = segments[1] if len(segments) >= 2 and lower[0] == "file" else None
        return "protected", handle, None
    if len(segments) >= 2 and lower[0] == "file":
        return "file", segments[1], fragment
    if len(segments) >= 2 and lower[0] == "folder":
        return "folder", segments[1], fragment
    if len(segments) >= 2 and lower[0] == "collection":
        return "collection", segments[1], fragment
    return "unknown", None, None


def _decode_key(key_text: str) -> bytes | None:
    text = (key_text or "").strip()
    if not text or len(text) < 40:
        return None
    padded = text + "=" * (-len(text) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, ValueError, UnicodeEncodeError):
        return None
    if len(raw) < 32:
        return None
    return raw[:32]


def _decrypt_attributes(attribute_block: str, key: bytes) -> str | None:
    padded = attribute_block.strip() + "=" * (-len(attribute_block.strip()) % 4)
    try:
        encrypted = base64.b64decode(padded.encode("ascii"), validate=False)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        return None
    if len(encrypted) < 16 or len(encrypted) % 16:
        return None
    decryptor = Cipher(algorithms.AES(key[:16]), modes.CBC(b"\x00" * 16)).decryptor()
    plain = decryptor.update(encrypted) + decryptor.finalize()
    text = plain.rstrip(b"\x00").decode("utf-8", "replace")
    if not text.startswith("MEGA"):
        return None
    try:
        attributes = json.loads(text[4:])
    except ValueError:
        return None
    if not isinstance(attributes, dict):
        return None
    name = attributes.get("n")
    return name if isinstance(name, str) else None


class MegaProvider(Provider):
    id = "mega"
    name = "MEGA"
    hosts = ("mega.nz", "mega.co.nz")
    host_matcher = HostMatcher(suffixes=("mega.nz", "mega.co.nz"))
    capabilities = ProviderCapabilities(
        link_detection=True,
        metadata=True,
        direct_download=False,
        browser_fallback=True,
        official_api=True,
        public_access=True,
    )

    def __init__(self, *, api_base: str = "https://g.api.mega.co.nz") -> None:
        self.api_base = validate_endpoint(api_base, label="MEGA API endpoint")

    def parse_link(self, url: str) -> LinkInfo:
        kind, handle, key_text = _parse_mega_link(url)
        details = {"key": key_text} if key_text is not None else {}
        return LinkInfo(kind=kind, identifier=handle, details=details)

    def allowed_api_hosts(self) -> tuple[str, ...]:
        return (host_from_url(self.api_base),)

    def resolve(self, ctx: ProviderContext) -> ResolveResult:
        kind = ctx.detection.kind
        handle = ctx.detection.identifier
        key_text = ctx.detection.detail("key")
        if kind == "folder":
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                message="MEGA folder links are not supported by this app.",
                hint="Select Open in browser to view or download the folder in MEGA.",
                notes=("This app resolves one public MEGA file link at a time.",),
            )
        if kind == "protected":
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                message="This MEGA link is password-protected.",
                hint=(
                    "Password-protected MEGA links are not supported here. Select Open "
                    "in browser to enter the password and download the file in MEGA."
                ),
            )
        if kind == "collection":
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                message="MEGA collection links are not supported by this app.",
                hint="Select Open in browser to view the collection in MEGA.",
            )
        if kind != "file" or not handle or not _HANDLE_RE.fullmatch(handle):
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                message="This MEGA link is not a public file link.",
                hint=(
                    "Paste a MEGA file link such as https://mega.nz/file/HANDLE#KEY, "
                    "or select Open in browser."
                ),
            )
        key = _decode_key(key_text or "")
        if key is None:
            return ctx.make_result(
                state=ResolveState.NEEDS_ACTION,
                reason="Key needed",
                message="This MEGA link has no valid decryption key in it.",
                hint=(
                    "Copy the complete MEGA share link, including the part after #. "
                    "Key-less and password-protected links are not supported here; "
                    "select Open in browser to open the link there."
                ),
                notes=("MEGA puts the file decryption key after #, so that part is required.",),
            )

        sequence = str(int(time.time() * 1000) % 1_000_000)
        api_url = f"{self.api_base}/cs?id={sequence}"
        response = ctx.api_request(
            "POST",
            api_url,
            json_body=[{"a": "g", "p": handle, "g": 1, "v": 2, "ssl": 2}],
        )
        if response.status == 429 or response.status == 509:
            raise ResolverError(
                "MEGA is limiting requests right now.",
                hint="Wait a minute, then try again.",
                code="rate_limited",
            )
        if response.status >= 500:
            raise ResolverError(
                f"MEGA returned a server error (HTTP {response.status}).",
                hint="Try again in a moment.",
                code="provider_error",
            )
        if response.status != 200:
            raise ResolverError(
                f"MEGA returned an API error (HTTP {response.status}).",
                hint="Try again later. If it keeps failing, open the link in your browser.",
                code="provider_error",
            )
        payload = response.json()
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
            raise ResolverError(
                "MEGA returned an unexpected API reply.",
                hint="Try again in a moment. The MEGA API may have changed.",
                code="provider_bad_reply",
            )
        item = payload[0]
        error = item.get("e")
        try:
            error_code = int(error) if error is not None else 0
        except (TypeError, ValueError):
            error_code = 0
        if error_code:
            if error_code in (-3, -4):
                raise ResolverError(
                    "MEGA is limiting requests right now.",
                    hint="Wait a moment, then try again.",
                    code="rate_limited",
                )
            if error_code == -9:
                raise ResolverError(
                    "MEGA says this file was not found. It may have been removed.",
                    hint="Check the link, including the part after #, or ask the uploader for a new one.",
                    code="provider_not_found",
                )
            if error_code in (-16, -17):
                return ctx.make_result(
                    state=ResolveState.NEEDS_ACTION,
                    reason="API check",
                    message="MEGA reports that this download is over the current transfer quota.",
                    hint=(
                        "MEGA limits free downloads by network address. Wait and try "
                        "again, or select Open in browser to download the file there."
                    ),
                    notes=("MEGA can apply a transfer quota to free downloads.",),
                )
            if error_code == -18:
                return ctx.make_result(
                    state=ResolveState.NEEDS_ACTION,
                    reason="API check",
                    message="MEGA says this file is temporarily unavailable.",
                    hint="Try again later, or select Open in browser.",
                )
            raise ResolverError(
                f"MEGA returned API error {error_code}.",
                hint="The link may be broken, or MEGA may be busy. Try again later, or open it in your browser.",
                code="provider_error",
            )

        size = parse_size(item.get("s"))
        attribute_block = item.get("at")
        if not isinstance(attribute_block, str) or not attribute_block.strip():
            raise ResolverError(
                "MEGA did not return file details for this link.",
                hint="The link may be broken. Try again later, or open it in your browser.",
                code="provider_bad_reply",
            )
        decrypted_name = _decrypt_attributes(attribute_block, key)
        if decrypted_name is None:
            raise ResolverError(
                "MEGA's file details could not be decoded. Check that the whole link, including the part after #, was pasted.",
                hint=(
                    "Password-protected links and links with a changed key are not "
                    "supported. Select Open in browser to use MEGA there."
                ),
                code="provider_bad_key",
            )
        name = clean_filename(decrypted_name)
        if name is None:
            name = "Unknown file"

        return ctx.make_result(
            state=ResolveState.NEEDS_ACTION,
            kind=ContentKind.OTHER,
            reason="Link checked",
            filename=name,
            size_bytes=size,
            message="This MEGA file is valid, but it downloads only through MEGA's web client.",
            hint=(
                "MEGA encrypts files in your browser, so the app cannot pass a usable "
                "link to FDM. Select Open in browser to download the file there. "
                "Folder, password-protected and expiring links are not supported."
            ),
            notes=(
                "File name and size were decrypted from the MEGA link key on this PC.",
                "The key after # is never sent to MEGA's API and is not passed to FDM.",
                "No file bytes were downloaded.",
            ),
        )
