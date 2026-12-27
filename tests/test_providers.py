"""Per-provider resolver tests against a local fake HTTP server (no external network)."""

from __future__ import annotations

import base64
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, parse_qsl, urlsplit

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from vikingfile_resolver import providers as registry
from vikingfile_resolver.catalog import provider_directory
from vikingfile_resolver.folders import MAX_FOLDER_FILES
from vikingfile_resolver.models import ContentKind, ResolveState, ResolverError
from vikingfile_resolver.providers import detect_provider, provider_ids, provider_names, providers
from vikingfile_resolver.providers.base import Provider, api_request
from vikingfile_resolver.providers.bzzhr import BzzhrProvider
from vikingfile_resolver.providers.datanodes import DataNodesProvider
from vikingfile_resolver.providers.dropbox import DropboxProvider
from vikingfile_resolver.providers.filekeeper import FileKeeperProvider
from vikingfile_resolver.providers.gofile import GoFileProvider
from vikingfile_resolver.providers.google_drive import GoogleDriveProvider
from vikingfile_resolver.providers.mediafire import MediaFireProvider
from vikingfile_resolver.providers.mega import MegaProvider
from vikingfile_resolver.providers.onedrive import OneDriveProvider, encode_sharing_url
from vikingfile_resolver.providers.pixeldrain import PixeldrainProvider
from vikingfile_resolver.resolver import ResolveOptions, Resolver
from vikingfile_resolver.url_safety import host_in_domains

FILE_BODY = b"PROVIDER-TEST-FILE:" + b"x" * 200
TOKEN_ENV_NAMES = (
    "PIXELDRAIN_API_KEY",
    "DATANODES_API_KEY",
    "FILEKEEPER_API_KEY",
    "GOFILE_TOKEN",
    "MEDIAFIRE_SESSION_TOKEN",
    "GOOGLE_DRIVE_ACCESS_TOKEN",
    "GOOGLE_DRIVE_API_KEY",
    "DROPBOX_ACCESS_TOKEN",
    "ONEDRIVE_ACCESS_TOKEN",
)


def _encrypt_mega_attributes(key: bytes, filename: str) -> str:
    plain = b"MEGA" + json.dumps({"n": filename}).encode("utf-8")
    padded = plain + b"\x00" * (-len(plain) % 16)
    encryptor = Cipher(algorithms.AES(key[:16]), modes.CBC(b"\x00" * 16)).encryptor()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(encrypted).decode("ascii")


MEGA_KEY_BYTES = bytes(range(32))
MEGA_KEY_TEXT = base64.urlsafe_b64encode(MEGA_KEY_BYTES).decode("ascii").rstrip("=")
MEGA_ATTRIBUTES = _encrypt_mega_attributes(MEGA_KEY_BYTES, "mega-demo.bin")

LOGIN_PAGE = "<!doctype html><html><head><title>Sign in</title></head><body>Sign in to continue</body></html>"
CONFIRM_PAGE = "<!doctype html><html><head><title>Google Drive - Virus scan warning</title></head><body>Download anyway</body></html>"
MEDIAFIRE_PAGE = "<!doctype html><html><head><title>MediaFire download</title></head><body>Preparing download</body></html>"


class ProviderFixtureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _record(self, body: bytes = b"") -> tuple[str, dict[str, list[str]]]:
        parsed = urlsplit(self.path)
        self.server.requests.append(  # type: ignore[attr-defined]
            {
                "method": self.command,
                "path": parsed.path,
                "query": parse_qs(parsed.query, keep_blank_values=True),
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "body": body,
            }
        )
        return parsed.path, parse_qs(parsed.query, keep_blank_values=True)

    def _send(
        self,
        status: int,
        body: bytes | str = b"",
        *,
        content_type: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        if content_type:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if data:
            try:
                self.wfile.write(data)
            except OSError:
                pass

    def _json(self, status: int, payload: object) -> None:
        self._send(status, json.dumps(payload), content_type="application/json")

    def _html(self, body: str, status: int = 200) -> None:
        self._send(status, body, content_type="text/html; charset=utf-8")

    def _redirect(self, location: str, status: int = 302) -> None:
        self._send(status, b"", headers={"Location": location})

    def _file(
        self,
        body: bytes,
        filename: str,
        content_type: str = "application/octet-stream",
        *,
        honor_range: bool = True,
    ) -> None:
        headers = {
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Accept-Ranges": "bytes",
        }
        if honor_range and self.headers.get("Range") == "bytes=0-0" and body:
            headers["Content-Range"] = f"bytes 0-0/{len(body)}"
            self._send(206, body[:1], content_type=content_type, headers=headers)
        else:
            self._send(200, body, content_type=content_type, headers=headers)

    # ------------------------------------------------------------------ GET
    def do_GET(self):  # noqa: N802 - required by BaseHTTPRequestHandler
        path, query = self._record()
        base = self.server.base  # type: ignore[attr-defined]

        # Pixeldrain
        if path == "/pixeldrain/api/list/AbCdEf12":
            self._json(200, {
                "success": True, "id": "AbCdEf12", "title": "Rust in Peace", "file_count": 4,
                "can_edit": False,
                "files": [
                    {"id": "pd123456", "name": "pixel-demo.zip", "size": len(FILE_BODY), "mime_type": "application/zip"},
                    {"id": "pd2", "name": "../evil/announce.txt", "size": "2048", "mime_type": "text/plain"},
                    {"id": "bad id!", "name": "skipme.bin", "size": 1},
                    {"id": "pd3", "name": "third.bin", "size": 10},
                ],
            })
            return
        if path == "/pixeldrain/api/list/privlist":
            expected_basic = "Basic " + base64.b64encode(b":pixel-secret-key").decode("ascii")
            if self.headers.get("Authorization") != expected_basic:
                self._json(401, {"success": False, "value": "authentication_required"})
                return
            self._json(200, {
                "success": True, "id": "privlist", "title": "Private List",
                "files": [
                    {"id": "pdp1", "name": "private-one.bin", "size": 5, "mime_type": "application/octet-stream"},
                ],
            })
            return
        if path == "/pixeldrain/api/list/missinglist":
            self._json(404, {"success": False, "value": "not_found"})
            return
        if path == "/pixeldrain/api/file/pd123456/info":
            self._json(200, {
                "success": True, "id": "pd123456", "name": "pixel-demo.zip",
                "size": len(FILE_BODY), "mime_type": "application/zip",
                "availability": "available", "can_download": True,
            })
            return
        if path == "/pixeldrain/api/file/pdprivate/info":
            expected_basic = "Basic " + base64.b64encode(b":pixel-secret-key").decode("ascii")
            if self.headers.get("Authorization") != expected_basic:
                self._json(401, {
                    "success": False, "value": "authentication_required",
                    "message": "Authentication required",
                })
                return
            self._json(200, {
                "success": True, "id": "pdprivate", "name": "pixel-private.bin",
                "size": len(FILE_BODY), "mime_type": "application/octet-stream",
                "availability": "available", "can_download": True,
            })
            return
        if path == "/pixeldrain/api/file/missing/info":
            self._json(404, {"success": False, "value": "not_found", "message": "Not found"})
            return
        if path == "/pixeldrain/api/file/limited/info":
            self._json(200, {
                "success": True, "id": "limited", "name": "limited.bin", "size": 10,
                "mime_type": "application/octet-stream", "availability": "rate_limited",
                "can_download": False,
            })
            return
        if path == "/pixeldrain/api/file/pd123456":
            self._file(FILE_BODY, "pixel-demo.zip", "application/zip")
            return
        if path == "/pixeldrain/api/file/pdprivate":
            expected_basic = "Basic " + base64.b64encode(b":pixel-secret-key").decode("ascii")
            if self.headers.get("Authorization") != expected_basic:
                self._json(403, {
                    "success": False, "value": "authentication_failed",
                    "message": "The provided API key is invalid",
                })
                return
            self._file(FILE_BODY, "pixel-private.bin")
            return

        # GoFile
        if path.startswith("/gofile/contents/"):
            code = path.rsplit("/", 1)[-1]
            if self.headers.get("Authorization") != "Bearer gofile-secret-token":
                self._json(401, {"status": "error-token", "data": {}})
                return
            if code == "notprem1":
                self._json(401, {"status": "error-notPremium", "data": {}})
                return
            if code == "missing1":
                self._json(404, {"status": "error-notFound", "data": {}})
                return
            if code == "folder12":
                self._json(200, {
                    "status": "ok",
                    "data": {
                        "id": "folder-uuid", "type": "folder", "name": "root",
                        "children": {
                            "one": {"id": "one", "type": "file", "name": "a.bin", "size": 1, "mimetype": "application/octet-stream", "link": base + "/gofile-download/a.bin"},
                            "two": {"id": "two", "type": "file", "name": "b.bin", "size": 2, "mimetype": "application/octet-stream", "link": base + "/gofile-download/b.bin"},
                        },
                    },
                })
                return
            if code == "public12":
                self._json(200, {
                    "status": "ok",
                    "data": {
                        "id": "public-file", "type": "file", "name": "gofile-public.bin",
                        "size": len(FILE_BODY), "mimetype": "application/octet-stream",
                        "link": base + "/gofile-download/gofile-public.bin",
                    },
                })
                return
            if code == "signed12":
                self._json(200, {
                    "status": "ok",
                    "data": {
                        "id": "signed-file", "type": "file", "name": "gofile-signed.iso",
                        "size": len(FILE_BODY), "mimetype": "application/x-iso9660-image",
                        "link": base + "/gofile-download/signed.iso",
                    },
                })
                return
            self._json(200, {
                "status": "ok",
                "data": {
                    "id": "file-uuid", "type": "file", "name": "gofile-demo.iso",
                    "size": len(FILE_BODY), "mimetype": "application/x-iso9660-image",
                    "link": base + "/gofile-download/gofile-demo.iso",
                },
            })
            return
        if path == "/gofile-download/gofile-demo.iso":
            if "accountToken=gofile-secret-token" not in self.headers.get("Cookie", ""):
                self._json(403, {"error": "accountToken cookie required"})
                return
            self._file(FILE_BODY, "gofile-demo.iso", "application/x-iso9660-image")
            return
        if path == "/gofile-download/gofile-public.bin":
            self._file(FILE_BODY, "gofile-public.bin")
            return
        if path == "/gofile-download/signed.iso":
            if "accountToken=gofile-secret-token" not in self.headers.get("Cookie", ""):
                self._json(403, {"error": "accountToken cookie required"})
                return
            port = self.server.server_address[1]
            self._redirect(f"http://localhost:{port}/gofile-signed/signed.iso")
            return
        if path == "/gofile-signed/signed.iso":
            self._file(FILE_BODY, "gofile-signed.iso", "application/x-iso9660-image")
            return

        # DataNodes (the direct-link endpoint exists only to catch misuse in tests)
        if path == "/datanodes/api/file/info":
            key = (query.get("key") or [""])[0]
            code = (query.get("file_code") or [""])[0]
            if key == "dn-rate-key":
                self._json(429, {"msg": "Too many requests", "status": 429})
                return
            if key == "dn-server-key":
                self._send(500, "server error", content_type="text/plain")
                return
            if key == "dn-bad-json-key":
                self._send(200, "not json", content_type="text/html")
                return
            if key != "dn-secret-key":
                self._json(200, {"msg": "Invalid key", "status": 400})
                return
            if code == "dnwrong12345":
                self._json(
                    200,
                    {
                        "msg": "OK",
                        "status": 200,
                        "result": [
                            {
                                "filecode": "OTHERCODE999",
                                "name": "wrong-file.zip",
                                "status": 200,
                                "size": 99,
                            }
                        ],
                    },
                )
                return
            if code == "dnforbid1234":
                self._json(200, {"msg": "This function not allowed in API", "status": 403})
                return
            if code == "dnmissing1234":
                self._json(200, {"msg": "File not found", "status": 404})
                return
            if code == "dnempty1234":
                self._json(200, {"msg": "OK", "status": 200, "result": []})
                return
            if code == "dnbadentry123":
                self._json(
                    200,
                    {
                        "msg": "OK",
                        "status": 200,
                        "result": [{"filecode": code, "name": "gone.zip", "status": 404}],
                    },
                )
                return
            if code == "dnstring1234":
                self._json(
                    200,
                    {
                        "msg": "OK",
                        "status": 200,
                        "result": [
                            {
                                "filecode": code,
                                "name": "datanodes-demo.zip",
                                "status": 200,
                                "size": str(len(FILE_BODY)),
                            }
                        ],
                    },
                )
                return
            self._json(
                200,
                {
                    "msg": "OK",
                    "status": 200,
                    "result": [
                        {
                            "filecode": code,
                            "name": "datanodes-demo.zip",
                            "status": 200,
                            "size": len(FILE_BODY),
                            "uploaded": "2026-04-01 10:20:52",
                            "downloads": 42,
                        }
                    ],
                },
            )
            return
        if path == "/datanodes/api/file/direct_link":
            self._json(
                200,
                {
                    "msg": "OK",
                    "status": 200,
                    "result": {
                        "url": base + "/datanodes-cdn/should-not-be-used.zip",
                        "size": len(FILE_BODY),
                    },
                },
            )
            return
        if path == "/datanodes-cdn/should-not-be-used.zip":
            self._file(FILE_BODY, "should-not-be-used.zip")
            return

        # BZZHR (HTMX share page -> signed download button -> CDN file)
        if path == "/bzzhr/bz12345678":
            if self.headers.get("hx-request") != "true":
                self._send(
                    403,
                    "<html><head><title>Just a moment...</title></head><body>challenge-platform</body></html>",
                    content_type="text/html; charset=UTF-8",
                    headers={"Cf-Mitigated": "challenge"},
                )
                return
            self._html(
                "<!doctype html><html><head><title>BZZHR share page</title></head><body>"
                '<p class="file-name">bzzhr-demo.zip</p>'
                '<a class="download-btn" hx-get="/bzzhr/bz12345678/download?t=signed-token">Download File</a>'
                '<a class="link-button" hx-get="/bzzhr/bz12345678/download?t=signed-token&amp;alt=true">Slow? Try mirror 2</a>'
                '<a class="link-button" hx-get="/bzzhr/bz12345678/preview?t=signed-token">Open in browser instead</a>'
                "</body></html>"
            )
            return
        if path == "/bzzhr/bz12345678/download":
            self._send(204, b"", headers={"HX-Redirect": base + "/bzzhr-cdn/demo.zip"})
            return
        if path == "/bzzhr-cdn/demo.zip":
            self._file(FILE_BODY, "bzzhr-demo.zip", "application/zip")
            return
        if path == "/bzzhr/bzaltfirst":
            self._html(
                "<title>alt-first.bin - bzzhr.to</title><body>"
                '<a hx-get="/bzzhr/bzaltfirst/download?t=signed-token&amp;alt=true">mirror 2</a>'
                '<a class="download-btn" hx-get="/bzzhr/bzaltfirst/download?t=signed-token">Download File</a>'
                "</body></html>"
            )
            return
        if path == "/bzzhr/bzaltfirst/download":
            self._send(204, b"", headers={"HX-Redirect": base + "/bzzhr-cdn/alt-first.bin"})
            return
        if path == "/bzzhr-cdn/alt-first.bin":
            self._file(FILE_BODY, "alt-first.bin")
            return
        if path == "/bzzhr/bzlegacy1":
            self._html("<title>Legacy Demo.zip</title><body><p>No button here.</p></body>")
            return
        if path == "/bzzhr/bzlegacy1/download":
            self._send(204, b"", headers={"HX-Redirect": base + "/bzzhr-cdn/legacy.zip"})
            return
        if path == "/bzzhr-cdn/legacy.zip":
            self._file(FILE_BODY, "legacy.zip", "application/zip")
            return
        if path == "/bzzhr/bzmissing1":
            self._html(
                "<!doctype html><html><head><title>Not Found</title></head><body>"
                "<p>Whatever lived here has returned to the void.</p></body></html>",
                status=404,
            )
            return
        if path == "/bzzhr/bzchalleng1":
            self._send(
                403,
                "<html><head><title>Just a moment...</title></head><body>challenge-platform</body></html>",
                content_type="text/html; charset=UTF-8",
                headers={"Cf-Mitigated": "challenge"},
            )
            return
        if path == "/bzzhr/bzinactive1":
            self._send(603, "This file is inactive.", content_type="text/plain")
            return
        if path == "/bzzhr/bztrigchall":
            self._html(
                '<title>trig.bin</title><body><a class="download-btn" '
                'hx-get="/bzzhr/bztrigchall/download?t=tok">Download File</a></body>'
            )
            return
        if path == "/bzzhr/bztrigchall/download":
            self._send(
                403,
                "<html><head><title>Just a moment...</title></head><body>challenge-platform</body></html>",
                content_type="text/html; charset=UTF-8",
                headers={"Cf-Mitigated": "challenge"},
            )
            return
        if path == "/bzzhr/bzhtmlprobe":
            self._html(
                '<title>probe.bin - BZZHR</title><body><a class="download-btn" '
                'hx-get="/bzzhr/bzhtmlprobe/download?t=tok">Download File</a></body>'
            )
            return
        if path == "/bzzhr/bzhtmlprobe/download":
            self._send(204, b"", headers={"HX-Redirect": base + "/bzzhr-cdn/not-a-file.html"})
            return
        if path == "/bzzhr-cdn/not-a-file.html":
            self._html("<html><head><title>Error</title></head><body>Not a file</body></html>")
            return
        if path == "/bzzhr/bznoredir1":
            self._html(
                '<title>noredir.bin</title><body><a class="download-btn" '
                'hx-get="/bzzhr/bznoredir1/download?t=tok">Download File</a></body>'
            )
            return
        if path == "/bzzhr/bznoredir1/download":
            self._send(204, b"")
            return
        if path == "/bzzhr/bzotherhost1":
            self._html(
                '<title>other.bin</title><body><a class="download-btn" '
                'hx-get="http://evil.example/bzotherhost1/download?t=tok">Download File</a>'
                "</body>"
            )
            return
        if path == "/bzzhr/bzotherhost1/download":
            self._send(204, b"", headers={"HX-Redirect": base + "/bzzhr-cdn/demo.zip"})
            return
        if path == "/bzzhr/bzrelredir":
            self._html(
                '<title>rel.bin</title><body><a class="download-btn" '
                'hx-get="/bzzhr/bzrelredir/download?t=tok">Download File</a></body>'
            )
            return
        if path == "/bzzhr/bzrelredir/download":
            self._send(204, b"", headers={"HX-Redirect": "/bzzhr-cdn/rel.bin"})
            return
        if path == "/bzzhr-cdn/rel.bin":
            self._file(FILE_BODY, "rel.bin")
            return
        if path == "/bzzhr/bztrig404x":
            self._html(
                '<title>trig404.bin</title><body><a class="download-btn" '
                'hx-get="/bzzhr/bztrig404x/download?t=tok">Download File</a></body>'
            )
            return
        if path == "/bzzhr/bztrig404x/download":
            self._html(
                "<html><head><title>Not Found</title></head><body>"
                "<p>Whatever lived here has returned to the void.</p></body></html>",
                status=404,
            )
            return
        if path == "/bzzhr/bztriginact":
            self._html(
                '<title>inactive.bin</title><body><a class="download-btn" '
                'hx-get="/bzzhr/bztriginact/download?t=tok">Download File</a></body>'
            )
            return
        if path == "/bzzhr/bztriginact/download":
            self._send(603, "This file is inactive.", content_type="text/plain")
            return
        if path == "/bzzhr/bzsamepage":
            self._html(
                '<title>samepage.bin</title><body><a class="download-btn" '
                'hx-get="/bzzhr/bzsamepage/download?t=tok">Download File</a></body>'
            )
            return
        if path == "/bzzhr/bzsamepage/download":
            self._send(204, b"", headers={"HX-Redirect": base + "/bzzhr/bzsamepage"})
            return
        if path == "/bzzhr/bzprobe404":
            self._html(
                '<title>probe404.bin</title><body><a class="download-btn" '
                'hx-get="/bzzhr/bzprobe404/download?t=tok">Download File</a></body>'
            )
            return
        if path == "/bzzhr/bzprobe404/download":
            self._send(204, b"", headers={"HX-Redirect": base + "/bzzhr-cdn/missing.zip"})
            return
        if path == "/bzzhr-cdn/missing.zip":
            self._send(404, b"missing", content_type="text/plain")
            return
        if path == "/bzzhr/bzgenerictitle":
            self._html(
                "<html><head><title>BZZHR - Fast and reliable file hosting service</title>"
                "</head><body><p>Nothing here.</p></body></html>"
            )
            return
        if path == "/bzzhr/bzgenerictitle/download":
            self._send(204, b"")
            return

        # MediaFire
        if path == "/mediafire/normal/mf123456":
            self._html(MEDIAFIRE_PAGE)
            return
        if path == "/mediafire/direct/mf123456":
            self._file(FILE_BODY, "mediafire-demo.rar", "application/x-rar-compressed")
            return

        # Google Drive
        if path == "/googleapi/drive/v3/files":
            auth = self.headers.get("Authorization", "")
            key = (query.get("key") or [""])[0]
            if auth:
                if auth != "Bearer google-access-token":
                    self._json(401, {"error": {"code": 401, "message": "Invalid credentials"}})
                    return
            elif key != "google-api-key":
                self._json(403, {"error": {"code": 403, "message": "Forbidden"}})
                return
            q = (query.get("q") or [""])[0]
            page = (query.get("pageToken") or [""])[0]
            if "'gdfolder' in parents" in q:
                if not page:
                    self._json(200, {
                        "files": [
                            {"id": "gd123456", "name": "drive-demo.pdf", "mimeType": "application/pdf", "size": str(len(FILE_BODY))},
                            {"id": "gddocs", "name": "Drive Notes", "mimeType": "application/vnd.google-apps.document"},
                            {"id": "gdshortcut", "name": "Shortcut", "mimeType": "application/vnd.google-apps.shortcut"},
                            {"id": "gdsub", "name": "Sub Folder", "mimeType": "application/vnd.google-apps.folder"},
                        ],
                        "nextPageToken": "page2",
                    })
                else:
                    self._json(200, {
                        "files": [
                            {"id": "gdlast1", "name": "last.bin", "mimeType": "application/octet-stream", "size": "3"},
                        ]
                    })
                return
            if "'gdsub' in parents" in q:
                self._json(200, {
                    "files": [
                        {"id": "gdsub1", "name": "nested.txt", "mimeType": "text/plain", "size": "7"},
                    ]
                })
                return
            if "'gdbig' in parents" in q:
                self._json(200, {
                    "files": [
                        {"id": f"big{i:04d}", "name": f"big-{i:04d}.bin", "mimeType": "application/octet-stream", "size": "1"}
                        for i in range(505)
                    ]
                })
                return
            self._json(200, {"files": []})
            return
        if path.startswith("/googleapi/drive/v3/files/"):
            file_id = path.rsplit("/", 1)[-1]
            if file_id == "gdmissing":
                self._json(404, {"error": {"code": 404, "message": "File not found"}})
                return
            auth = self.headers.get("Authorization", "")
            key = (query.get("key") or [""])[0]
            if auth:
                if auth != "Bearer google-access-token":
                    self._json(401, {"error": {"code": 401, "message": "Invalid credentials"}})
                    return
            elif key != "google-api-key":
                self._json(403, {"error": {"code": 403, "message": "Forbidden"}})
                return
            if (query.get("alt") or [""])[0] == "media":
                if self.headers.get("Authorization") != "Bearer google-access-token":
                    self._json(403, {"error": {"code": 403, "message": "Authentication required for media"}})
                    return
                if file_id == "gdprivate":
                    port = self.server.server_address[1]
                    self._redirect(f"http://localhost:{port}/drive-signed/gdprivate")
                    return
                if file_id == "gdstream":
                    self._file(FILE_BODY, "drive-stream.bin", "application/octet-stream")
                    return
                self._json(403, {"error": {"code": 403, "message": "cannotDownloadAbusiveFile"}})
                return
            meta = {
                "id": file_id, "name": "drive-demo.pdf", "mimeType": "application/pdf",
                "size": str(len(FILE_BODY)), "capabilities": {"canDownload": True},
                "webContentLink": base + "/drive-content/gd123456",
            }
            if file_id in ("gdprivate", "gdstream"):
                meta.update({
                    "name": "drive-private.bin" if file_id == "gdprivate" else "drive-stream.bin",
                    "mimeType": "application/octet-stream",
                    "webContentLink": base + "/drive-content/confirm",
                })
            elif file_id == "gdhtml":
                meta.update({
                    "name": "drive-large.iso", "mimeType": "application/octet-stream",
                    "size": "999999", "webContentLink": base + "/drive-content/confirm",
                })
            elif file_id == "gdfolder":
                meta.update({"name": "Drive Folder", "mimeType": "application/vnd.google-apps.folder"})
                meta.pop("webContentLink")
                meta.pop("size")
            elif file_id == "gdbig":
                meta.update({"name": "Big Folder", "mimeType": "application/vnd.google-apps.folder"})
                meta.pop("webContentLink")
                meta.pop("size")
            elif file_id == "gdlocked":
                meta["capabilities"] = {"canDownload": False}
            elif file_id == "gddocs":
                meta.update({"name": "Drive Notes", "mimeType": "application/vnd.google-apps.document"})
                meta.pop("webContentLink")
            self._json(200, meta)
            return
        if path == "/drive-content/gd123456":
            self._file(FILE_BODY, "drive-demo.pdf", "application/pdf")
            return
        if path == "/drive-content/confirm":
            self._html(CONFIRM_PAGE)
            return
        if path == "/drive-signed/gdprivate":
            self._file(FILE_BODY, "drive-private.bin")
            return

        # Dropbox
        if path == "/scl/fi/dbfile/dropbox-demo.zip":
            if (query.get("dl") or [""])[0] != "1":
                self._html(LOGIN_PAGE)
                return
            if (query.get("rlkey") or [""])[0] != "abc123":
                self._send(400, "missing rlkey", content_type="text/plain")
                return
            self._redirect("/dropbox-content/dbfile")
            return
        if path == "/scl/fi/dbprivate/dropbox-demo.zip":
            self._html(LOGIN_PAGE)
            return
        if path == "/s/legacy/demo.zip":
            if (query.get("dl") or [""])[0] != "1":
                self._send(400, "dl missing", content_type="text/plain")
                return
            self._file(FILE_BODY, "legacy-demo.zip", "application/zip")
            return
        if path == "/dropbox-content/dbfile":
            self._file(FILE_BODY, "dropbox-demo.zip", "application/zip")
            return

        # OneDrive / Microsoft Graph
        if path.startswith("/graph/v1.0/drives/"):
            if self.headers.get("Authorization") != "Bearer onedrive-secret-token":
                self._json(401, {"error": {"code": "InvalidAuthenticationToken", "message": "Invalid token"}})
                return
            if path == "/graph/v1.0/drives/driveA/items/sub1/children":
                self._json(200, {
                    "value": [
                        {"id": "subfile", "name": "nested.txt", "size": 3, "file": {"mimeType": "text/plain"},
                         "@microsoft.graph.downloadUrl": base + "/onedrive-download/subfile?tempauth=1"},
                    ]
                })
                return
            self._send(404, "not found", content_type="text/plain")
            return
        if path.startswith("/graph/v1.0/shares/"):
            if self.headers.get("Authorization") != "Bearer onedrive-secret-token":
                self._json(401, {"error": {"code": "InvalidAuthenticationToken", "message": "Invalid token"}})
                return
            remainder = path[len("/graph/v1.0/shares/"):]
            share_id = remainder.split("/", 1)[0]
            if not share_id.startswith("u!"):
                self._json(400, {"error": {"code": "invalidRequest", "message": "Bad share id"}})
                return
            encoded = share_id[2:]
            try:
                sharing_url = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode("utf-8")
            except Exception:
                self._json(400, {"error": {"code": "invalidRequest", "message": "Bad share id"}})
                return
            tail = remainder.split("/", 1)[1] if "/" in remainder else ""
            if tail == "driveItem/children":
                if (query.get("$skiptoken") or [""])[0] == "page2":
                    self._json(200, {"value": [
                        {"id": "item2", "name": "second.txt", "size": 4, "file": {"mimeType": "text/plain"},
                         "@microsoft.graph.downloadUrl": base + "/onedrive-download/item2?tempauth=1"},
                    ]})
                    return
                self._json(200, {
                    "value": [
                        {"id": "item1", "name": "onedrive-demo.docx", "size": len(FILE_BODY),
                         "file": {"mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
                         "@microsoft.graph.downloadUrl": base + "/onedrive-download/item1?tempauth=1"},
                        {"id": "nodl", "name": "no-link.bin", "size": 5, "file": {"mimeType": "application/octet-stream"}},
                        {"id": "sub1", "name": "Sub", "folder": {"childCount": 1}, "parentReference": {"driveId": "driveA"}},
                    ],
                    "@odata.nextLink": base + path + "?$skiptoken=page2",
                })
                return
            if "1drv.ms" in sharing_url:
                self._json(400, {"error": {"code": "invalidRequest", "message": "Resolve short link first"}})
                return
            if "denied" in sharing_url:
                self._json(403, {"error": {"code": "accessDenied", "message": "Access denied"}})
                return
            if "gone" in sharing_url:
                self._json(404, {"error": {"code": "itemNotFound", "message": "Not found"}})
                return
            item = {
                "id": "item1", "name": "onedrive-demo.docx", "size": len(FILE_BODY),
                "file": {"mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
                "@microsoft.graph.downloadUrl": base + "/onedrive-download/item1?tempauth=1",
            }
            if "folder" in sharing_url:
                item = {"id": "folder1", "name": "OneDrive Folder", "folder": {"childCount": 2}}
            self._json(200, item)
            return
        if path == "/onedrive-download/item1":
            self._file(FILE_BODY, "onedrive-demo.docx")
            return

        if path == "/mega-encrypted/MegaFile1":
            self._send(500, "encrypted stream must not be requested by the resolver")
            return
        if path == "/redirect-with-token":
            self._redirect("/redirect-target")
            return
        if path == "/redirect-target":
            self._json(200, {"leaked": True})
            return
        if path == "/redirect-cross-host":
            port = self.server.server_address[1]
            self._redirect(f"http://localhost:{port}/credential-target")
            return
        if path == "/credential-target":
            self._file(FILE_BODY, "credential-target.bin")
            return
        self._send(404, "not found", content_type="text/plain")

    # ----------------------------------------------------------------- POST
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw_body = self.rfile.read(length) if length else b""
        path, _query = self._record(raw_body)
        base = self.server.base  # type: ignore[attr-defined]

        if path == "/mediafire/api/unversioned/file/get_info.php":
            form = parse_qs(raw_body.decode("utf-8", "replace"))
            key = (form.get("quick_key") or [""])[0]
            if key == "missing":
                self._json(200, {"response": {"action": "file/get_info", "result": "Error", "error": 101, "message": "File not found"}})
                return
            info = {
                "quickkey": key, "filename": "mediafire-demo.rar",
                "size": str(len(FILE_BODY)), "mimetype": "application/x-rar-compressed",
                "password_protected": "yes" if key == "protected" else "no",
                "links": {"normal_download": base + "/mediafire/normal/mf123456"},
            }
            self._json(200, {"response": {"action": "file/get_info", "result": "Success", "file_info": info}})
            return
        if path == "/mediafire/api/unversioned/file/get_links.php":
            form = parse_qs(raw_body.decode("utf-8", "replace"))
            token = (form.get("session_token") or [""])[0]
            if token != "mf-session-token":
                self._json(200, {"response": {"action": "file/get_links", "result": "Error", "message": "Invalid session token"}})
                return
            self._json(200, {"response": {
                "action": "file/get_links", "result": "Success",
                "links": [{"quickkey": "mf123456", "direct_download": base + "/mediafire/direct/mf123456"}],
            }})
            return
        if path in (
            "/dropboxapi/2/files/list_folder",
            "/dropboxapi/2/files/list_folder/continue",
        ):
            if self.headers.get("Authorization") != "Bearer dropbox-token":
                self._json(401, {"error_summary": "invalid_access_token/"})
                return
            try:
                body = json.loads(raw_body.decode("utf-8"))
            except Exception:
                self._json(400, {"error_summary": "bad_request/"})
                return
            if path.endswith("/continue"):
                if body.get("cursor") == "cursor-2":
                    self._json(200, {
                        "entries": [
                            {".tag": "file", "name": "second.txt", "size": 7, "path_lower": "/sub/second.txt", "path_display": "/Sub/second.txt"},
                        ],
                        "cursor": "cursor-3",
                        "has_more": False,
                    })
                    return
                self._json(409, {"error_summary": "reset/"})
                return
            shared_url = ""
            if isinstance(body.get("shared_link"), dict):
                shared_url = str(body["shared_link"].get("url") or "")
            if "missingfolder" in shared_url:
                self._json(404, {"error_summary": "shared_link_not_found/"})
                return
            if "restrictedfolder" in shared_url:
                self._json(409, {"error_summary": "shared_link_access_denied/"})
                return
            if "/scl/fo/folderkey" not in shared_url:
                self._json(409, {"error_summary": "shared_link_not_found/"})
                return
            rel = str(body.get("path") or "")
            if rel == "":
                self._json(200, {
                    "entries": [
                        {".tag": "file", "name": "dropbox-demo.zip", "size": 11, "path_lower": "/dropbox-demo.zip", "path_display": "/dropbox-demo.zip"},
                        {".tag": "folder", "name": "Sub", "path_lower": "/sub", "path_display": "/Sub"},
                    ],
                    "cursor": "cursor-1",
                    "has_more": False,
                })
                return
            if rel == "/sub":
                self._json(200, {
                    "entries": [
                        {".tag": "file", "name": "nested.txt", "size": 5, "path_lower": "/sub/nested.txt", "path_display": "/Sub/nested.txt"},
                    ],
                    "cursor": "cursor-2",
                    "has_more": True,
                })
                return
            self._json(409, {"error_summary": "path/not_found/"})
            return
        if path == "/dropboxapi/2/sharing/get_shared_link_metadata":
            if self.headers.get("Authorization") != "Bearer dropbox-token":
                self._json(401, {"error_summary": "invalid_access_token/"})
                return
            try:
                body = json.loads(raw_body.decode("utf-8"))
                shared_url = body.get("url", "")
            except Exception:
                self._json(400, {"error_summary": "bad_request/"})
                return
            if "folder" in shared_url:
                self._json(200, {".tag": "folder", "name": "Dropbox Folder"})
                return
            if "dbprivate" in shared_url:
                self._json(200, {".tag": "file", "name": "private-demo.zip", "size": 2048})
                return
            if "dbfile" in shared_url:
                self._json(200, {".tag": "file", "name": "dropbox-demo.zip", "size": len(FILE_BODY)})
                return
            self._json(409, {"error_summary": "shared_link_not_found/"})
            return
        if path == "/megaapi/cs":
            try:
                payload = json.loads(raw_body.decode("utf-8"))
                handle = payload[0]["p"]
            except Exception:
                self._send(400, "bad request", content_type="text/plain")
                return
            if handle == "Missing1":
                self._json(200, [{"e": -9}])
                return
            if handle == "QuotaFil":
                self._json(200, [{"e": -17}])
                return
            if handle == "MegaFile1":
                self._json(200, [{
                    "s": 123456, "at": MEGA_ATTRIBUTES,
                    "g": base + "/mega-encrypted/MegaFile1",
                }])
                return
            self._json(200, [{"e": -9}])
            return
        self._send(404, "not found", content_type="text/plain")


class ProviderTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), ProviderFixtureHandler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.server.base = cls.base  # type: ignore[attr-defined]
        cls.server.requests = []  # type: ignore[attr-defined]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self) -> None:
        self.server.requests.clear()  # type: ignore[attr-defined]

    def resolve_with(self, provider, url: str, env: dict[str, str] | None = None):
        env_values = {name: "" for name in TOKEN_ENV_NAMES}
        env_values.update(env or {})
        options = ResolveOptions(timeout=5.0, sniff_bytes=256, max_html_bytes=100_000)
        with mock.patch.dict(os.environ, env_values, clear=False):
            with mock.patch.object(registry, "_PROVIDERS", (provider,)):
                return Resolver(options).resolve(url)

    def requests(self, path: str) -> list[dict]:
        return [item for item in self.server.requests if item["path"] == path]  # type: ignore[attr-defined]

    def assert_no_cookies(self) -> None:
        for item in self.server.requests:  # type: ignore[attr-defined]
            self.assertNotIn("cookie", item["headers"])


class ProviderRegistryTests(ProviderTestBase):
    def test_registry_order_and_detection(self) -> None:
        self.assertEqual(
            provider_ids(),
            (
                "vikingfile",
                "pixeldrain",
                "gofile",
                "mediafire",
                "google_drive",
                "dropbox",
                "onedrive",
                "mega",
                "datanodes",
                "filekeeper",
                "bzzhr",
            ),
        )
        self.assertEqual(
            provider_names(),
            (
                "VikingFile",
                "Pixeldrain",
                "GoFile",
                "MediaFire",
                "Google Drive",
                "Dropbox",
                "OneDrive",
                "MEGA",
                "DataNodes",
                "FileKeeper",
                "BZZHR",
            ),
        )
        self.assertEqual(len(providers()), 11)
        samples = {
            "https://vikingfile.com/f/AbCdEfGhIj": "vikingfile",
            "https://vik1ngf1le.online/f/AbCdEfGhIj": "vikingfile",
            "https://pixeldrain.com/u/AbCdEf12": "pixeldrain",
            "https://www.pixeldrain.com/l/AbCdEf12": "pixeldrain",
            "https://gofile.io/d/AbCdEf12": "gofile",
            "https://www.mediafire.com/file/abcdef123456/demo.zip/file": "mediafire",
            "https://app.mediafire.com/folder/abcdef123456": "mediafire",
            "https://drive.google.com/file/d/AbCdEfGhIjKlMnOp/view": "google_drive",
            "https://docs.google.com/document/d/AbCdEfGhIjKlMnOp/edit": "google_drive",
            "https://www.dropbox.com/scl/fi/abc/demo.zip?rlkey=xyz&dl=0": "dropbox",
            "https://dl.dropboxusercontent.com/s/abc/demo.zip": "dropbox",
            "https://1drv.ms/u/s!AbCdEf": "onedrive",
            "https://onedrive.live.com/redir?resid=ABC&authKey=KEY": "onedrive",
            "https://contoso.sharepoint.com/:w:/s/demo/AbCdEf": "onedrive",
            "https://mega.nz/file/AbCdEfGh#AbCdEfGhIjKlMnOpQrStUvWxYz0123456789AbCdEfG": "mega",
            "https://mega.nz/#!AbCdEfGh!AbCdEfGhIjKlMnOpQrStUvWxYz0123456789AbCdEfG": "mega",
            "https://datanodes.to/r15jehizbocm/VikingQuest%20Setup.exe": "datanodes",
            "https://datanodes.to/r15jehizbocm": "datanodes",
            "https://www.datanodes.to/f/e22883fe38dcd95e40a76b222045d1bb": "datanodes",
            "https://filekeeper.net/ejlzy0u1lrpv": "filekeeper",
            "https://filekeeper.net/abcd1234/File.pdf": "filekeeper",
            "https://filekeeper.net/preview/abcd1234": "filekeeper",
            "https://bzzhr.co/AbCdEf123456": "bzzhr",
            "https://bzzhr.to/AbCdEf123456": "bzzhr",
            "https://www.bzzhr.to/AbCdEf123456": "bzzhr",
            "https://buzzheavier.com/AbCdEf123456": "bzzhr",
            "https://www.buzzheavier.com/AbCdEf123456": "bzzhr",
        }
        for url, expected in samples.items():
            with self.subTest(url=url):
                matched = detect_provider(url)
                self.assertIsNotNone(matched)
                self.assertEqual(matched.id, expected)
        self.assertIsNone(detect_provider("https://example.com/files/demo.zip"))
        self.assertIsNone(detect_provider("https://download123.mediafire.com/download/abc/demo.zip"))
        self.assertIsNone(detect_provider("https://store-eu-par-3.gofile.io/download/web/id/demo.bin"))
        self.assertIsNone(detect_provider("https://s1.datanodes.to/d/xuf4jz/demo.zip"))
        self.assertIsNone(detect_provider("https://s1.filekeeper.net/upload/01"))
        self.assertIsNone(detect_provider("https://edge01.fetchio.cc/f/token?sig=abc"))
        self.assertIsNone(detect_provider("https://ts.bzzhr.to/d/AbCdEf123456?v=abc"))
        self.assertIsNone(detect_provider("https://ts.bzzhr.co/d/AbCdEf123456?v=abc"))
        self.assertIsNone(detect_provider("https://ts.buzzheavier.com/d/AbCdEf123456?v=abc"))
        self.assertIsNone(detect_provider("https://w.bzzhr.co/upload.bin"))
        self.assertIsNone(detect_provider("https://fuckingfast.co/AbCdEf123456"))
        self.assertFalse(BzzhrProvider().matches("https://ts.bzzhr.to/d/AbCdEf123456?v=abc"))
        self.assertTrue(BzzhrProvider().matches("https://www.bzzhr.to/AbCdEf123456"))
        self.assertFalse(DataNodesProvider().matches("https://s1.datanodes.to/d/xuf4jz/demo.zip"))
        self.assertTrue(DataNodesProvider().matches("https://datanodes.to/r15jehizbocm/demo.zip"))
        self.assertFalse(FileKeeperProvider().matches("https://s1.filekeeper.net/upload/01"))
        self.assertTrue(FileKeeperProvider().matches("https://www.filekeeper.net/abcd1234/demo.zip"))
        self.assertFalse(MediaFireProvider().matches("https://download123.mediafire.com/download/abc/demo.zip"))
        self.assertTrue(MediaFireProvider().matches("https://www.mediafire.com/file/abc/demo.zip/file"))
        self.assertFalse(GoFileProvider().matches("https://store-eu-par-3.gofile.io/download/web/id/demo.bin"))
        self.assertTrue(GoFileProvider().matches("https://gofile.io/d/AbCdEf12"))
        self.assertTrue(host_in_domains("store-1.gofile.io", ("gofile.io",)))
        self.assertFalse(host_in_domains("localhost", ("127.0.0.1",)))

    def test_provider_probe_credentials_are_stripped_on_cross_host_redirect(self) -> None:
        class CredentialProbeProvider(Provider):
            id = "credprobe"
            name = "Credential Probe"
            hosts = ("127.0.0.1",)

            def __init__(self, base: str) -> None:
                self.base = base

            def resolve(self, ctx):
                return ctx.probe(
                    self.base + "/redirect-cross-host",
                    credential_headers={
                        "Authorization": "Bearer probe-secret",
                        "Cookie": "accountToken=probe-secret",
                        "X-Ignored": "should-not-be-sent",
                    },
                    credential_hosts=("127.0.0.1",),
                )

        result = self.resolve_with(
            CredentialProbeProvider(self.base), self.base + "/redirect-cross-host"
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertTrue(result.final_url.startswith("http://localhost:"))
        first = self.requests("/redirect-cross-host")[0]
        self.assertEqual(first["headers"].get("authorization"), "Bearer probe-secret")
        self.assertEqual(first["headers"].get("cookie"), "accountToken=probe-secret")
        self.assertNotIn("x-ignored", first["headers"])
        targets = self.requests("/credential-target")
        self.assertTrue(targets)
        for target in targets:
            self.assertNotIn("authorization", target["headers"])
            self.assertNotIn("cookie", target["headers"])

    def test_api_redirect_is_not_followed_and_cookies_are_not_sent(self) -> None:
        response = api_request(
            "GET",
            self.base + "/redirect-with-token",
            timeout=5,
            user_agent="test-agent",
            headers={"Authorization": "Bearer top-secret", "Cookie": "session=secret"},
        )
        self.assertEqual(response.status, 302)
        self.assertEqual([item["path"] for item in self.server.requests], ["/redirect-with-token"])  # type: ignore[attr-defined]
        recorded = self.server.requests[0]["headers"]  # type: ignore[attr-defined]
        self.assertEqual(recorded.get("authorization"), "Bearer top-secret")
        self.assertNotIn("cookie", recorded)

    def test_provider_endpoints_require_https_except_loopback(self) -> None:
        with self.assertRaises(ValueError):
            PixeldrainProvider(web_base="http://pixeldrain.com")
        with self.assertRaises(ValueError):
            PixeldrainProvider(web_base="https://pixeldrain.com?token=secret")
        self.assertEqual(PixeldrainProvider(web_base="http://127.0.0.1:9").web_base, "http://127.0.0.1:9")
        with self.assertRaises(ValueError):
            DataNodesProvider(web_base="http://datanodes.to")
        with self.assertRaises(ValueError):
            DataNodesProvider(api_base="https://datanodes.to?key=secret")
        self.assertEqual(
            DataNodesProvider(web_base="http://127.0.0.1:9").web_base,
            "http://127.0.0.1:9",
        )


class PixeldrainProviderTests(ProviderTestBase):
    def provider(self) -> PixeldrainProvider:
        return PixeldrainProvider(web_base=self.base + "/pixeldrain", api_base=self.base + "/pixeldrain/api")

    def test_pixeldrain_api_metadata_and_direct_probe(self) -> None:
        result = self.resolve_with(self.provider(), "https://pixeldrain.com/u/pd123456")
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FILE)
        self.assertEqual(result.provider_name, "Pixeldrain")
        self.assertEqual(result.host, "pixeldrain.com")
        self.assertEqual(result.download_status, "Ready - direct file")
        self.assertEqual(result.filename, "pixel-demo.zip")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertEqual(result.content_type, "application/zip")
        self.assertEqual(result.final_url, self.base + "/pixeldrain/api/file/pd123456?download")
        self.assertTrue(result.can_open_fdm)
        self.assertTrue(any("Pixeldrain's official API" in note for note in result.notes))
        self.assertEqual(len(self.requests("/pixeldrain/api/file/pd123456/info")), 1)
        direct = self.requests("/pixeldrain/api/file/pd123456")[-1]
        self.assertIn("download", direct["query"])
        self.assertNotIn("authorization", direct["headers"])
        self.assert_no_cookies()

    def test_pixeldrain_missing_file_and_unavailable_file(self) -> None:
        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(self.provider(), "https://pixeldrain.com/u/missing")
        self.assertEqual(caught.exception.code, "provider_not_found")
        self.assertIn("Pixeldrain", caught.exception.message)

        result = self.resolve_with(self.provider(), "https://pixeldrain.com/u/limited")
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.download_status, "Action needed")
        self.assertEqual(result.filename, "limited.bin")
        self.assertFalse(result.can_open_fdm)
        self.assertEqual(self.requests("/pixeldrain/api/file/limited"), [])

    def test_pixeldrain_list_link_lists_files(self) -> None:
        result = self.resolve_with(self.provider(), "https://pixeldrain.com/l/AbCdEf12")
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FOLDER)
        self.assertEqual(result.download_status, "Folder - 3 files")
        self.assertEqual(result.filename, "Rust in Peace")
        self.assertEqual(result.provider_name, "Pixeldrain")
        self.assertEqual(result.host, "pixeldrain.com")
        self.assertEqual(result.final_url, "https://pixeldrain.com/l/AbCdEf12")
        self.assertTrue(result.can_copy)
        self.assertFalse(result.can_open_fdm)
        listing = result.folder
        assert listing is not None
        self.assertEqual(listing.name, "Rust in Peace")
        self.assertEqual(
            [entry.name for entry in listing.entries],
            ["pixel-demo.zip", "announce.txt", "third.bin"],
        )
        self.assertEqual(
            [entry.size_bytes for entry in listing.entries],
            [len(FILE_BODY), 2048, 10],
        )
        self.assertEqual(listing.entries[0].url, self.base + "/pixeldrain/u/pd123456")
        self.assertEqual(listing.entries[0].content_type, "application/zip")
        self.assertTrue(all(not entry.direct for entry in listing.entries))
        self.assertEqual(listing.skipped, 1)
        self.assertFalse(listing.truncated)
        self.assertEqual(result.size_bytes, len(FILE_BODY) + 2048 + 10)
        self.assertTrue(any("official API" in note for note in result.notes))
        self.assertTrue(any("1 item(s)" in note for note in result.notes))
        calls = self.requests("/pixeldrain/api/list/AbCdEf12")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("authorization", calls[0]["headers"])
        self.assert_no_cookies()

    def test_pixeldrain_list_private_and_missing(self) -> None:
        result = self.resolve_with(self.provider(), "https://pixeldrain.com/l/privlist")
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertIn("private", result.message.lower())
        self.assertIn("PIXELDRAIN_API_KEY", result.hint or "")
        self.assertFalse(result.can_open_fdm)

        listed = self.resolve_with(
            self.provider(),
            "https://pixeldrain.com/l/privlist",
            env={"PIXELDRAIN_API_KEY": "pixel-secret-key"},
        )
        self.assertEqual(listed.state, ResolveState.READY)
        self.assertEqual(listed.kind, ContentKind.FOLDER)
        self.assertEqual(listed.filename, "Private List")
        listing = listed.folder
        assert listing is not None
        self.assertEqual([entry.name for entry in listing.entries], ["private-one.bin"])
        self.assertEqual(listed.download_status, "Folder - 1 file")
        expected_basic = "Basic " + base64.b64encode(b":pixel-secret-key").decode("ascii")
        call = self.requests("/pixeldrain/api/list/privlist")[-1]
        self.assertEqual(call["headers"].get("authorization"), expected_basic)
        self.assertNotIn("key", call["query"])
        self.assertTrue(any("PIXELDRAIN_API_KEY" in note for note in listed.notes))
        for entry in listing.entries:
            self.assertNotIn("pixel-secret-key", entry.url)
        self.assertNotIn("pixel-secret-key", listed.final_url)

        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(
                self.provider(),
                "https://pixeldrain.com/l/privlist",
                env={"PIXELDRAIN_API_KEY": "pixel-wrong-key"},
            )
        self.assertEqual(caught.exception.code, "provider_auth")

        with self.assertRaises(ResolverError) as missing:
            self.resolve_with(self.provider(), "https://pixeldrain.com/l/missinglist")
        self.assertEqual(missing.exception.code, "provider_not_found")
        self.assertIn("list", missing.exception.message)

    def test_pixeldrain_shared_directory_stays_action_needed(self) -> None:
        shared = self.resolve_with(
            self.provider(), "https://pixeldrain.com/d/AbCdEf12gh"
        )
        self.assertEqual(shared.state, ResolveState.NEEDS_ACTION)
        self.assertIn("not supported", shared.message)
        self.assertIn("Open in browser", shared.hint or "")
        self.assertFalse(shared.can_open_fdm)
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]

    def test_pixeldrain_basic_auth_key_and_private_file_action(self) -> None:
        result = self.resolve_with(
            self.provider(),
            "https://pixeldrain.com/u/pdprivate",
            env={"PIXELDRAIN_API_KEY": "pixel-secret-key"},
        )
        expected_basic = "Basic " + base64.b64encode(b":pixel-secret-key").decode("ascii")
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.kind, ContentKind.FILE)
        self.assertEqual(result.download_status, "Action needed")
        self.assertEqual(result.filename, "pixel-private.bin")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertEqual(result.final_url, "https://pixeldrain.com/u/pdprivate")
        self.assertNotIn("pixel-secret-key", result.final_url)
        self.assertTrue(result.can_copy)
        self.assertFalse(result.can_open_fdm)
        self.assertIn("PIXELDRAIN_API_KEY", result.hint or "")
        self.assertTrue(any("authenticated Pixeldrain probe" in note for note in result.notes))
        info = self.requests("/pixeldrain/api/file/pdprivate/info")[0]
        self.assertEqual(info["headers"].get("authorization"), expected_basic)
        downloads = self.requests("/pixeldrain/api/file/pdprivate")
        self.assertEqual(len(downloads), 2)
        self.assertNotIn("authorization", downloads[0]["headers"])
        self.assertEqual(downloads[1]["headers"].get("authorization"), expected_basic)
        self.assertNotIn("authorization", info["query"])
        self.assert_no_cookies()

    def test_pixeldrain_bad_api_key_is_reported(self) -> None:
        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(
                self.provider(),
                "https://pixeldrain.com/u/pdprivate",
                env={"PIXELDRAIN_API_KEY": "pixel-wrong-key"},
            )
        self.assertEqual(caught.exception.code, "provider_auth")
        self.assertIn("PIXELDRAIN_API_KEY", caught.exception.message)
        self.assertEqual(self.requests("/pixeldrain/api/file/pdprivate"), [])


class GoFileProviderTests(ProviderTestBase):
    def provider(self) -> GoFileProvider:
        return GoFileProvider(
            api_base=self.base + "/gofile", download_hosts=("127.0.0.1",)
        )

    def test_gofile_without_token_asks_for_token(self) -> None:
        result = self.resolve_with(self.provider(), "https://gofile.io/d/AbCdEf12")
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.provider_name, "GoFile")
        self.assertEqual(result.host, "gofile.io")
        self.assertIn("GOFILE_TOKEN", result.hint or "")
        self.assertIn("Open in browser", result.hint or "")
        self.assertFalse(result.can_open_fdm)
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]

    def test_gofile_authenticated_download_stays_action_needed_without_leaking_token(self) -> None:
        result = self.resolve_with(
            self.provider(),
            "https://gofile.io/d/AbCdEf12",
            env={"GOFILE_TOKEN": "gofile-secret-token"},
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.kind, ContentKind.FILE)
        self.assertEqual(result.download_status, "Action needed")
        self.assertEqual(result.filename, "gofile-demo.iso")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertEqual(result.final_url, "https://gofile.io/d/AbCdEf12")
        self.assertNotIn("gofile-secret-token", result.final_url)
        self.assertTrue(result.can_copy)
        self.assertFalse(result.can_open_fdm)
        self.assertIn("GOFILE_TOKEN", result.hint or "")
        api = self.requests("/gofile/contents/AbCdEf12")[0]
        self.assertEqual(api["headers"].get("authorization"), "Bearer gofile-secret-token")
        self.assertNotIn("cookie", api["headers"])
        downloads = self.requests("/gofile-download/gofile-demo.iso")
        self.assertEqual(len(downloads), 2)
        self.assertNotIn("authorization", downloads[0]["headers"])
        self.assertNotIn("cookie", downloads[0]["headers"])
        self.assertIn("accountToken=gofile-secret-token", downloads[1]["headers"].get("cookie", ""))
        self.assertNotIn("gofile-secret-token", json.dumps(downloads[0]["query"]))
        self.assertTrue(any("GoFile hosts" in note for note in result.notes))

    def test_gofile_public_download_with_token_is_ready(self) -> None:
        result = self.resolve_with(
            self.provider(),
            "https://gofile.io/d/public12",
            env={"GOFILE_TOKEN": "gofile-secret-token"},
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.filename, "gofile-public.bin")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertEqual(result.final_url, self.base + "/gofile-download/gofile-public.bin")
        self.assertTrue(result.can_open_fdm)
        api = self.requests("/gofile/contents/public12")[0]
        self.assertEqual(api["headers"].get("authorization"), "Bearer gofile-secret-token")
        download = self.requests("/gofile-download/gofile-public.bin")[0]
        self.assertNotIn("authorization", download["headers"])
        self.assertNotIn("cookie", download["headers"])
        self.assertTrue(any("api.gofile.io" in note for note in result.notes))

    def test_gofile_authenticated_redirect_to_signed_host_becomes_ready(self) -> None:
        result = self.resolve_with(
            self.provider(),
            "https://gofile.io/d/signed12",
            env={"GOFILE_TOKEN": "gofile-secret-token"},
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.filename, "gofile-signed.iso")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertTrue(result.can_open_fdm)
        self.assertTrue(result.final_url.startswith("http://localhost:"))
        self.assertTrue(result.final_url.endswith("/gofile-signed/signed.iso"))
        self.assertNotIn("gofile-secret-token", result.final_url)
        signed_requests = self.requests("/gofile-signed/signed.iso")
        self.assertTrue(signed_requests)
        for item in signed_requests:
            self.assertNotIn("authorization", item["headers"])
            self.assertNotIn("cookie", item["headers"])
        store_requests = self.requests("/gofile-download/signed.iso")
        self.assertGreaterEqual(len(store_requests), 2)
        self.assertNotIn("authorization", store_requests[0]["headers"])
        self.assertNotIn("cookie", store_requests[0]["headers"])
        self.assertIn(
            "accountToken=gofile-secret-token", store_requests[1]["headers"].get("cookie", "")
        )

    def test_gofile_premium_and_folder_and_missing(self) -> None:
        result = self.resolve_with(
            self.provider(), "https://gofile.io/d/notprem1", env={"GOFILE_TOKEN": "gofile-secret-token"}
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertIn("Premium", result.message)

        result = self.resolve_with(
            self.provider(), "https://gofile.io/d/folder12", env={"GOFILE_TOKEN": "gofile-secret-token"}
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertIn("2 files", result.message)
        self.assertEqual(self.requests("/gofile-download/a.bin"), [])

        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(
                self.provider(), "https://gofile.io/d/missing1", env={"GOFILE_TOKEN": "gofile-secret-token"}
            )
        self.assertEqual(caught.exception.code, "provider_not_found")


class MediaFireProviderTests(ProviderTestBase):
    def provider(self) -> MediaFireProvider:
        return MediaFireProvider(api_base=self.base + "/mediafire")

    def test_mediafire_public_metadata_without_token_shows_action(self) -> None:
        result = self.resolve_with(
            self.provider(), "https://www.mediafire.com/file/mf123456/demo.rar/file"
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.provider_name, "MediaFire")
        self.assertEqual(result.host, "www.mediafire.com")
        self.assertEqual(result.filename, "mediafire-demo.rar")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertIn("MEDIAFIRE_SESSION_TOKEN", result.hint or "")
        self.assertFalse(result.can_open_fdm)
        self.assertEqual(result.final_url, self.base + "/mediafire/normal/mf123456")
        info_request = self.requests("/mediafire/api/unversioned/file/get_info.php")[0]
        self.assertEqual(info_request["method"], "POST")
        self.assertEqual(self.requests("/mediafire/api/unversioned/file/get_links.php"), [])

    def test_mediafire_session_token_returns_direct_link_without_leaking_token(self) -> None:
        result = self.resolve_with(
            self.provider(),
            "https://www.mediafire.com/file/mf123456/demo.rar/file",
            env={"MEDIAFIRE_SESSION_TOKEN": "mf-session-token"},
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.filename, "mediafire-demo.rar")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertEqual(result.final_url, self.base + "/mediafire/direct/mf123456")
        self.assertTrue(result.can_open_fdm)
        links_request = self.requests("/mediafire/api/unversioned/file/get_links.php")[0]
        self.assertIn(b"session_token=mf-session-token", links_request["body"])
        self.assertNotIn("token", links_request["path"])
        download = self.requests("/mediafire/direct/mf123456")[0]
        self.assertNotIn("authorization", download["headers"])
        self.assertNotIn("cookie", download["headers"])
        self.assertNotIn("token", json.dumps(download["query"]).lower())
        self.assertNotIn(b"mf-session-token", download["body"])

    def test_mediafire_folder_protected_and_missing(self) -> None:
        result = self.resolve_with(
            self.provider(), "https://www.mediafire.com/folder/abcdef123456/Demo"
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertIn("folder", result.message.lower())
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]

        result = self.resolve_with(
            self.provider(), "https://www.mediafire.com/file/protected/demo.rar/file"
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertIn("password", result.message.lower())

        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(self.provider(), "https://www.mediafire.com/file/missing/demo.rar/file")
        self.assertEqual(caught.exception.code, "provider_not_found")


class GoogleDriveProviderTests(ProviderTestBase):
    def provider(self) -> GoogleDriveProvider:
        return GoogleDriveProvider(api_base=self.base + "/googleapi")

    def test_google_drive_needs_api_credential(self) -> None:
        result = self.resolve_with(
            self.provider(), "https://drive.google.com/file/d/gd123456/view"
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.provider_name, "Google Drive")
        self.assertEqual(result.host, "drive.google.com")
        self.assertIn("GOOGLE_DRIVE_API_KEY", result.hint or "")
        self.assertIn("GOOGLE_DRIVE_ACCESS_TOKEN", result.hint or "")
        self.assertTrue(result.can_copy)
        self.assertFalse(result.can_open_fdm)
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]

    def test_google_drive_api_key_flow_and_content_host_isolation(self) -> None:
        result = self.resolve_with(
            self.provider(),
            "https://drive.google.com/file/d/gd123456/view",
            env={"GOOGLE_DRIVE_API_KEY": "google-api-key"},
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.filename, "drive-demo.pdf")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertEqual(result.content_type, "application/pdf")
        self.assertEqual(result.final_url, self.base + "/drive-content/gd123456")
        self.assertTrue(result.can_open_fdm)
        api = self.requests("/googleapi/drive/v3/files/gd123456")[0]
        self.assertEqual(api["query"].get("key"), ["google-api-key"])
        self.assertNotIn("authorization", api["headers"])
        content = self.requests("/drive-content/gd123456")[0]
        self.assertNotIn("authorization", content["headers"])
        self.assertNotIn("key", content["query"])
        self.assert_no_cookies()
        self.assertTrue(any("not part of the download link" in note for note in result.notes))

    def test_google_drive_token_flow_web_confirm_page_is_action_needed(self) -> None:
        result = self.resolve_with(
            self.provider(),
            "https://drive.google.com/file/d/gdhtml/view",
            env={"GOOGLE_DRIVE_ACCESS_TOKEN": "google-access-token"},
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.kind, ContentKind.WEBPAGE)
        self.assertEqual(result.download_status, "Action needed - web page")
        self.assertEqual(result.filename, "drive-large.iso")
        self.assertEqual(result.size_bytes, 999999)
        self.assertIn("Open in browser", result.hint or "")
        self.assertFalse(result.can_open_fdm)
        api = self.requests("/googleapi/drive/v3/files/gdhtml")[0]
        self.assertEqual(api["headers"].get("authorization"), "Bearer google-access-token")
        content = self.requests("/drive-content/confirm")[0]
        self.assertNotIn("authorization", content["headers"])
        self.assertEqual(content["query"], {})

    def test_google_drive_oauth_private_file_follows_signed_redirect_without_leaking_token(self) -> None:
        result = self.resolve_with(
            self.provider(),
            "https://drive.google.com/file/d/gdprivate/view",
            env={"GOOGLE_DRIVE_ACCESS_TOKEN": "google-access-token"},
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.filename, "drive-private.bin")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertTrue(result.final_url.startswith("http://localhost:"))
        self.assertTrue(result.final_url.endswith("/drive-signed/gdprivate"))
        self.assertTrue(result.can_open_fdm)
        self.assertNotIn("google-access-token", result.final_url)
        api_calls = self.requests("/googleapi/drive/v3/files/gdprivate")
        self.assertEqual(len(api_calls), 2)
        self.assertIsNone(api_calls[0]["query"].get("alt"))
        self.assertEqual(api_calls[1]["query"].get("alt"), ["media"])
        for item in api_calls:
            self.assertEqual(item["headers"].get("authorization"), "Bearer google-access-token")
        signed_requests = self.requests("/drive-signed/gdprivate")
        self.assertTrue(signed_requests)
        for item in signed_requests:
            self.assertNotIn("authorization", item["headers"])
            self.assertNotIn("cookie", item["headers"])
        self.assert_no_cookies()

    def test_google_drive_oauth_media_stream_needs_browser(self) -> None:
        url = "https://drive.google.com/file/d/gdstream/view"
        result = self.resolve_with(
            self.provider(), url, env={"GOOGLE_DRIVE_ACCESS_TOKEN": "google-access-token"}
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.download_status, "Action needed")
        self.assertEqual(result.filename, "drive-stream.bin")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertEqual(result.final_url, url)
        self.assertNotIn("google-access-token", result.final_url)
        self.assertIn("GOOGLE_DRIVE_ACCESS_TOKEN", result.hint or "")
        self.assertTrue(result.can_copy)
        self.assertFalse(result.can_open_fdm)
        api_calls = self.requests("/googleapi/drive/v3/files/gdstream")
        self.assertEqual(len(api_calls), 2)
        self.assertEqual(api_calls[1]["query"].get("alt"), ["media"])
        self.assertEqual(api_calls[1]["headers"].get("authorization"), "Bearer google-access-token")
        self.assertEqual(self.requests("/drive-content/confirm"), [])
        self.assert_no_cookies()

    def test_google_drive_folder_editor_locked_and_missing(self) -> None:
        folder = self.resolve_with(
            self.provider(), "https://drive.google.com/drive/folders/gdfolder"
        )
        self.assertEqual(folder.state, ResolveState.NEEDS_ACTION)
        self.assertIn("folder", folder.message.lower())

        editor = self.resolve_with(
            self.provider(), "https://docs.google.com/document/d/gddocs/edit"
        )
        self.assertEqual(editor.state, ResolveState.NEEDS_ACTION)
        self.assertIn("export", editor.message.lower())
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]

        locked = self.resolve_with(
            self.provider(),
            "https://drive.google.com/file/d/gdlocked/view",
            env={"GOOGLE_DRIVE_API_KEY": "google-api-key"},
        )
        self.assertEqual(locked.state, ResolveState.NEEDS_ACTION)
        self.assertIn("disabled downloads", locked.message)
        self.assertEqual(locked.filename, "drive-demo.pdf")
        self.assertEqual(self.requests("/drive-content/gd123456"), [])

        bad_token = self.resolve_with(
            self.provider(),
            "https://drive.google.com/file/d/gd123456/view",
            env={"GOOGLE_DRIVE_ACCESS_TOKEN": "wrong-token"},
        )
        self.assertEqual(bad_token.state, ResolveState.NEEDS_ACTION)
        self.assertIn("401", bad_token.message)

        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(
                self.provider(),
                "https://drive.google.com/file/d/gdmissing/view",
                env={"GOOGLE_DRIVE_API_KEY": "google-api-key"},
            )
        self.assertEqual(caught.exception.code, "provider_not_found")

    def test_google_drive_folder_lists_files_with_credentials(self) -> None:
        result = self.resolve_with(
            self.provider(),
            "https://drive.google.com/drive/folders/gdfolder",
            env={"GOOGLE_DRIVE_API_KEY": "google-api-key"},
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FOLDER)
        self.assertEqual(result.filename, "Drive Folder")
        self.assertEqual(result.download_status, "Folder - 3 files")
        self.assertEqual(result.final_url, "https://drive.google.com/drive/folders/gdfolder")
        self.assertFalse(result.can_open_fdm)
        self.assertTrue(result.can_copy)
        listing = result.folder
        assert listing is not None
        self.assertEqual(
            [(entry.path, entry.name, entry.size_bytes) for entry in listing.entries],
            [
                ("", "drive-demo.pdf", len(FILE_BODY)),
                ("", "last.bin", 3),
                ("Sub Folder", "nested.txt", 7),
            ],
        )
        self.assertEqual(listing.entries[0].url, "https://drive.google.com/file/d/gd123456/view")
        self.assertEqual(listing.entries[0].content_type, "application/pdf")
        self.assertTrue(all(not entry.direct for entry in listing.entries))
        self.assertEqual(listing.skipped, 2)
        self.assertFalse(listing.truncated)
        self.assertEqual(result.size_bytes, len(FILE_BODY) + 10)
        self.assertTrue(any("official API" in note for note in result.notes))
        self.assertTrue(any("2 Google Docs" in note for note in result.notes))
        self.assertTrue(any("GOOGLE_DRIVE_API_KEY" in note for note in result.notes))
        meta_calls = self.requests("/googleapi/drive/v3/files/gdfolder")
        self.assertEqual(meta_calls[0]["query"].get("fields"), ["id,name,mimeType"])
        list_calls = self.requests("/googleapi/drive/v3/files")
        self.assertEqual(len(list_calls), 3)
        self.assertEqual(list_calls[0]["query"].get("key"), ["google-api-key"])
        self.assertIn("'gdfolder' in parents", list_calls[0]["query"].get("q", [""])[0])
        self.assertEqual(list_calls[0]["query"].get("supportsAllDrives"), ["true"])
        self.assertEqual(list_calls[0]["query"].get("includeItemsFromAllDrives"), ["true"])
        self.assertEqual(list_calls[1]["query"].get("pageToken"), ["page2"])
        self.assertIn("'gdsub' in parents", list_calls[2]["query"].get("q", [""])[0])
        self.assert_no_cookies()

        with_token = self.resolve_with(
            self.provider(),
            "https://drive.google.com/drive/folders/gdfolder",
            env={"GOOGLE_DRIVE_ACCESS_TOKEN": "google-access-token"},
        )
        self.assertEqual(with_token.state, ResolveState.READY)
        self.assertEqual(with_token.kind, ContentKind.FOLDER)
        self.assertTrue(any("GOOGLE_DRIVE_ACCESS_TOKEN" in note for note in with_token.notes))
        token_calls = self.requests("/googleapi/drive/v3/files")[-3:]
        for call in token_calls:
            self.assertEqual(call["headers"].get("authorization"), "Bearer google-access-token")
            self.assertNotIn("key", call["query"])

    def test_google_drive_folder_large_listing_is_truncated(self) -> None:
        result = self.resolve_with(
            self.provider(),
            "https://drive.google.com/drive/folders/gdbig",
            env={"GOOGLE_DRIVE_API_KEY": "google-api-key"},
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FOLDER)
        listing = result.folder
        assert listing is not None
        self.assertEqual(listing.file_count, MAX_FOLDER_FILES)
        self.assertTrue(listing.truncated)
        self.assertIn("only the first", result.message.lower())
        self.assertTrue(any("larger than the listing limit" in note for note in result.notes))

    def test_google_drive_folder_errors(self) -> None:
        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(
                self.provider(),
                "https://drive.google.com/drive/folders/gdmissing",
                env={"GOOGLE_DRIVE_API_KEY": "google-api-key"},
            )
        self.assertEqual(caught.exception.code, "provider_not_found")
        self.assertIn("folder", caught.exception.message.lower())

        refused = self.resolve_with(
            self.provider(),
            "https://drive.google.com/drive/folders/gdfolder",
            env={"GOOGLE_DRIVE_API_KEY": "wrong-key"},
        )
        self.assertEqual(refused.state, ResolveState.NEEDS_ACTION)
        self.assertIn("403", refused.message)
        self.assertIn("folder", refused.message.lower())
        self.assertFalse(refused.can_open_fdm)

        bad_token = self.resolve_with(
            self.provider(),
            "https://drive.google.com/drive/folders/gdfolder",
            env={"GOOGLE_DRIVE_ACCESS_TOKEN": "wrong-token"},
        )
        self.assertEqual(bad_token.state, ResolveState.NEEDS_ACTION)
        self.assertIn("401", bad_token.message)


class DropboxProviderTests(ProviderTestBase):
    def provider(self) -> DropboxProvider:
        return DropboxProvider(
            api_base=self.base + "/dropboxapi", web_base=self.base
        )

    def test_dropbox_public_link_adds_dl_and_follows_redirects(self) -> None:
        result = self.resolve_with(
            self.provider(), "https://www.dropbox.com/s/legacy/demo.zip?dl=0"
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.provider_name, "Dropbox")
        self.assertEqual(result.host, "www.dropbox.com")
        self.assertEqual(result.filename, "legacy-demo.zip")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertEqual(result.final_url, self.base + "/s/legacy/demo.zip?dl=1")
        self.assertTrue(result.can_open_fdm)
        first = self.requests("/s/legacy/demo.zip")[0]
        self.assertEqual(first["query"].get("dl"), ["1"])
        self.assertEqual(self.requests("/dropboxapi/2/sharing/get_shared_link_metadata"), [])

    def test_dropbox_token_metadata_preserves_rlkey_and_never_sends_token_to_content(self) -> None:
        result = self.resolve_with(
            self.provider(),
            "https://www.dropbox.com/scl/fi/dbfile/dropbox-demo.zip?rlkey=abc123&dl=0",
            env={"DROPBOX_ACCESS_TOKEN": "dropbox-token"},
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.filename, "dropbox-demo.zip")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertEqual(result.final_url, self.base + "/dropbox-content/dbfile")
        self.assertTrue(result.can_open_fdm)
        meta_request = self.requests("/dropboxapi/2/sharing/get_shared_link_metadata")[0]
        self.assertEqual(meta_request["headers"].get("authorization"), "Bearer dropbox-token")
        sent_url = json.loads(meta_request["body"].decode("utf-8"))["url"]
        self.assertIn("rlkey=abc123", sent_url)
        self.assertNotIn("dl=", sent_url)
        first = self.requests("/scl/fi/dbfile/dropbox-demo.zip")[0]
        self.assertEqual(first["query"].get("dl"), ["1"])
        self.assertEqual(first["query"].get("rlkey"), ["abc123"])
        self.assertNotIn("authorization", first["headers"])
        content = self.requests("/dropbox-content/dbfile")[0]
        self.assertNotIn("authorization", content["headers"])
        self.assert_no_cookies()

    def test_dropbox_private_page_folder_and_bad_token_fallback(self) -> None:
        private = self.resolve_with(
            self.provider(),
            "https://www.dropbox.com/scl/fi/dbprivate/dropbox-demo.zip?rlkey=abc123&dl=0",
            env={"DROPBOX_ACCESS_TOKEN": "dropbox-token"},
        )
        self.assertEqual(private.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(private.filename, "private-demo.zip")
        self.assertEqual(private.size_bytes, 2048)
        self.assertIn("Open in browser", private.hint or "")
        self.assertFalse(private.can_open_fdm)

        folder = self.resolve_with(
            self.provider(), "https://www.dropbox.com/scl/fo/folderkey/abc?rlkey=xyz&dl=0"
        )
        self.assertEqual(folder.state, ResolveState.NEEDS_ACTION)
        self.assertIn("access token", folder.message.lower())
        self.assertIn("folder", folder.message.lower())
        self.assertIn("DROPBOX_ACCESS_TOKEN", folder.hint or "")
        self.assertFalse(folder.can_open_fdm)

        fallback = self.resolve_with(
            self.provider(),
            "https://www.dropbox.com/s/legacy/demo.zip?dl=0",
            env={"DROPBOX_ACCESS_TOKEN": "wrong-token"},
        )
        self.assertEqual(fallback.state, ResolveState.READY)
        self.assertTrue(any("not accepted" in note for note in fallback.notes))

    def test_dropbox_folder_listing_with_token(self) -> None:
        url = "https://www.dropbox.com/scl/fo/folderkey/abc?rlkey=xyz&dl=0"
        result = self.resolve_with(
            self.provider(), url, env={"DROPBOX_ACCESS_TOKEN": "dropbox-token"}
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FOLDER)
        self.assertEqual(result.filename, "Dropbox Folder")
        self.assertEqual(result.download_status, "Folder - 3 files")
        self.assertEqual(result.final_url, url)
        self.assertTrue(result.can_copy)
        self.assertFalse(result.can_open_fdm)
        listing = result.folder
        assert listing is not None
        self.assertEqual(
            [(entry.path, entry.name, entry.size_bytes) for entry in listing.entries],
            [
                ("", "dropbox-demo.zip", 11),
                ("Sub", "nested.txt", 5),
                ("Sub", "second.txt", 7),
            ],
        )
        self.assertTrue(all(entry.url == "" for entry in listing.entries))
        self.assertTrue(all(not entry.direct for entry in listing.entries))
        self.assertEqual(result.size_bytes, 23)
        self.assertFalse(listing.truncated)
        self.assertTrue(any("reference only" in note for note in result.notes))
        self.assertTrue(any("api.dropboxapi.com" in note for note in result.notes))
        list_calls = self.requests("/dropboxapi/2/files/list_folder")
        self.assertEqual(len(list_calls), 2)
        self.assertEqual(list_calls[0]["headers"].get("authorization"), "Bearer dropbox-token")
        first_body = json.loads(list_calls[0]["body"].decode("utf-8"))
        self.assertEqual(first_body["path"], "")
        self.assertEqual(
            first_body["shared_link"],
            {"url": "https://www.dropbox.com/scl/fo/folderkey/abc?rlkey=xyz"},
        )
        self.assertFalse(first_body["recursive"])
        second_body = json.loads(list_calls[1]["body"].decode("utf-8"))
        self.assertEqual(second_body["shared_link"], first_body["shared_link"])
        self.assertEqual(second_body["path"], "/sub")
        continue_calls = self.requests("/dropboxapi/2/files/list_folder/continue")
        self.assertEqual(len(continue_calls), 1)
        self.assertEqual(
            json.loads(continue_calls[0]["body"].decode("utf-8")), {"cursor": "cursor-2"}
        )
        self.assertEqual(
            self.requests("/dropboxapi/2/sharing/get_shared_link_metadata")[0]["headers"].get("authorization"),
            "Bearer dropbox-token",
        )
        self.assert_no_cookies()

    def test_dropbox_folder_errors(self) -> None:
        env = {"DROPBOX_ACCESS_TOKEN": "dropbox-token"}
        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(
                self.provider(),
                "https://www.dropbox.com/scl/fo/missingfolder/abc?rlkey=xyz",
                env=env,
            )
        self.assertEqual(caught.exception.code, "provider_not_found")
        self.assertIn("folder", caught.exception.message.lower())

        restricted = self.resolve_with(
            self.provider(),
            "https://www.dropbox.com/scl/fo/restrictedfolder/abc?rlkey=xyz",
            env=env,
        )
        self.assertEqual(restricted.state, ResolveState.NEEDS_ACTION)
        self.assertIn("409", restricted.message)
        self.assertFalse(restricted.can_open_fdm)

        bad_token = self.resolve_with(
            self.provider(),
            "https://www.dropbox.com/scl/fo/folderkey/abc?rlkey=xyz",
            env={"DROPBOX_ACCESS_TOKEN": "wrong-token"},
        )
        self.assertEqual(bad_token.state, ResolveState.NEEDS_ACTION)
        self.assertIn("401", bad_token.message)


class OneDriveProviderTests(ProviderTestBase):
    def provider(self, **kwargs) -> OneDriveProvider:
        return OneDriveProvider(api_base=self.base + "/graph", **kwargs)

    def test_onedrive_without_token_asks_for_token(self) -> None:
        result = self.resolve_with(
            self.provider(), "https://onedrive.live.com/redir?resid=ABC&authKey=KEY"
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.provider_name, "OneDrive")
        self.assertEqual(result.host, "onedrive.live.com")
        self.assertIn("ONEDRIVE_ACCESS_TOKEN", result.hint or "")
        self.assertFalse(result.can_open_fdm)
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]

    def test_onedrive_graph_item_and_download_host_isolation(self) -> None:
        share_url = "https://onedrive.live.com/redir?resid=ABC&authKey=KEY"
        result = self.resolve_with(
            self.provider(),
            share_url,
            env={"ONEDRIVE_ACCESS_TOKEN": "onedrive-secret-token"},
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.filename, "onedrive-demo.docx")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertEqual(result.final_url, self.base + "/onedrive-download/item1?tempauth=1")
        self.assertTrue(result.can_open_fdm)
        graph_path = "/graph/v1.0/shares/" + encode_sharing_url(share_url) + "/driveItem"
        graph_request = self.requests(graph_path)[0]
        self.assertEqual(graph_request["headers"].get("authorization"), "Bearer onedrive-secret-token")
        download = self.requests("/onedrive-download/item1")[0]
        self.assertNotIn("authorization", download["headers"])
        self.assert_no_cookies()
        self.assertTrue(any("graph.microsoft.com" in note for note in result.notes))
        self.assertTrue(any("expire" in note.lower() for note in result.notes))

    def test_onedrive_short_link_retries_after_redirect_resolution(self) -> None:
        calls: list[str] = []
        resolved_url = "https://onedrive.live.com/redir?resid=RESOLVED&authKey=KEY"

        def fake_short_resolver(_ctx, url: str) -> str:
            calls.append(url)
            return resolved_url

        result = self.resolve_with(
            self.provider(short_link_resolver=fake_short_resolver),
            "https://1drv.ms/u/s!AbCdEf",
            env={"ONEDRIVE_ACCESS_TOKEN": "onedrive-secret-token"},
        )
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.filename, "onedrive-demo.docx")
        self.assertEqual(calls, ["https://1drv.ms/u/s!AbCdEf"])
        share_requests = [
            item for item in self.server.requests if item["path"].startswith("/graph/v1.0/shares/")  # type: ignore[attr-defined]
        ]
        self.assertEqual(len(share_requests), 2)

    def test_onedrive_folder_denied_not_found_and_bad_token(self) -> None:
        token_env = {"ONEDRIVE_ACCESS_TOKEN": "onedrive-secret-token"}
        folder = self.resolve_with(
            self.provider(),
            "https://onedrive.live.com/redir?resid=folder&authKey=KEY",
            env=token_env,
        )
        self.assertEqual(folder.state, ResolveState.READY)
        self.assertEqual(folder.kind, ContentKind.FOLDER)
        self.assertEqual(folder.filename, "OneDrive Folder")
        self.assertEqual(folder.download_status, "Folder - 3 files")
        self.assertEqual(
            folder.final_url, "https://onedrive.live.com/redir?resid=folder&authKey=KEY"
        )
        self.assertTrue(folder.can_copy)
        self.assertFalse(folder.can_open_fdm)
        listing = folder.folder
        assert listing is not None
        self.assertEqual(
            [(entry.path, entry.name) for entry in listing.entries],
            [
                ("", "onedrive-demo.docx"),
                ("", "second.txt"),
                ("Sub", "nested.txt"),
            ],
        )
        self.assertTrue(all(entry.direct for entry in listing.entries))
        self.assertEqual(
            listing.entries[0].url, self.base + "/onedrive-download/item1?tempauth=1"
        )
        self.assertEqual(
            listing.entries[2].url, self.base + "/onedrive-download/subfile?tempauth=1"
        )
        self.assertEqual(listing.entries[0].size_bytes, len(FILE_BODY))
        self.assertEqual(listing.skipped, 1)
        self.assertFalse(listing.truncated)
        self.assertIn("Folder contents came from Microsoft Graph.", folder.notes)
        self.assertTrue(any("expire" in note.lower() for note in folder.notes))
        self.assertTrue(any("1 item(s)" in note for note in folder.notes))
        share_requests = [
            item for item in self.server.requests if item["path"].startswith("/graph/v1.0/shares/")  # type: ignore[attr-defined]
        ]
        self.assertTrue(any(item["path"].endswith("/driveItem/children") for item in share_requests))
        self.assertEqual(len(self.requests("/graph/v1.0/drives/driveA/items/sub1/children")), 1)
        self.assert_no_cookies()

        denied = self.resolve_with(
            self.provider(),
            "https://onedrive.live.com/redir?resid=denied&authKey=KEY",
            env=token_env,
        )
        self.assertEqual(denied.state, ResolveState.NEEDS_ACTION)
        self.assertIn("403", denied.message)

        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(
                self.provider(),
                "https://onedrive.live.com/redir?resid=gone&authKey=KEY",
                env=token_env,
            )
        self.assertEqual(caught.exception.code, "provider_not_found")

        bad_token = self.resolve_with(
            self.provider(),
            "https://onedrive.live.com/redir?resid=ABC&authKey=KEY",
            env={"ONEDRIVE_ACCESS_TOKEN": "wrong-token"},
        )
        self.assertEqual(bad_token.state, ResolveState.NEEDS_ACTION)
        self.assertIn("401", bad_token.message)


class MegaProviderTests(ProviderTestBase):
    def provider(self) -> MegaProvider:
        return MegaProvider(api_base=self.base + "/megaapi")

    def test_mega_public_file_decrypts_metadata_and_keeps_fdm_off(self) -> None:
        url = f"https://mega.nz/file/MegaFile1#{MEGA_KEY_TEXT}"
        result = self.resolve_with(self.provider(), url)
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.kind, ContentKind.OTHER)
        self.assertEqual(result.download_status, "Action needed")
        self.assertEqual(result.provider_name, "MEGA")
        self.assertEqual(result.host, "mega.nz")
        self.assertEqual(result.filename, "mega-demo.bin")
        self.assertEqual(result.size_bytes, 123456)
        self.assertIn("123,456 bytes", result.size_display or "")
        self.assertEqual(result.final_url, url)
        self.assertTrue(result.can_copy)
        self.assertFalse(result.can_open_fdm)
        self.assertIn("Open in browser", result.hint or "")
        api_request_item = self.requests("/megaapi/cs")[0]
        body = json.loads(api_request_item["body"].decode("utf-8"))
        self.assertEqual(body[0]["p"], "MegaFile1")
        self.assertNotIn(MEGA_KEY_TEXT, api_request_item["body"].decode("utf-8", "replace"))
        self.assertEqual(self.requests("/mega-encrypted/MegaFile1"), [])
        self.assert_no_cookies()
        self.assertTrue(any("decrypted" in note for note in result.notes))

    def test_mega_legacy_link_and_unsupported_forms(self) -> None:
        legacy = self.resolve_with(
            self.provider(), f"https://mega.nz/#!MegaFile1!{MEGA_KEY_TEXT}"
        )
        self.assertEqual(legacy.filename, "mega-demo.bin")
        self.assertEqual(legacy.size_bytes, 123456)

        folder = self.resolve_with(
            self.provider(), f"https://mega.nz/folder/Folder01#{MEGA_KEY_TEXT}"
        )
        self.assertEqual(folder.state, ResolveState.NEEDS_ACTION)
        self.assertIn("folder", folder.message.lower())

        self.server.requests.clear()  # type: ignore[attr-defined]
        keyless = self.resolve_with(self.provider(), "https://mega.nz/file/MegaFile1")
        self.assertEqual(keyless.state, ResolveState.NEEDS_ACTION)
        self.assertIn("decryption key", keyless.message.lower())

        protected = self.resolve_with(self.provider(), "https://mega.nz/file/MegaFile1#P!secret")
        self.assertEqual(protected.state, ResolveState.NEEDS_ACTION)
        self.assertIn("password", protected.message.lower())
        self.assertEqual(self.requests("/megaapi/cs"), [])

    def test_mega_bad_key_and_api_errors(self) -> None:
        wrong_key = base64.urlsafe_b64encode(b"\x01" * 32).decode("ascii").rstrip("=")
        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(self.provider(), f"https://mega.nz/file/MegaFile1#{wrong_key}")
        self.assertEqual(caught.exception.code, "provider_bad_key")

        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(self.provider(), f"https://mega.nz/file/Missing1#{MEGA_KEY_TEXT}")
        self.assertEqual(caught.exception.code, "provider_not_found")

        quota = self.resolve_with(self.provider(), f"https://mega.nz/file/QuotaFil#{MEGA_KEY_TEXT}")
        self.assertEqual(quota.state, ResolveState.NEEDS_ACTION)
        self.assertIn("transfer quota", quota.message.lower())


class DataNodesProviderTests(ProviderTestBase):
    def provider(self) -> DataNodesProvider:
        return DataNodesProvider(
            web_base=self.base + "/datanodes",
            api_base=self.base + "/datanodes/api",
        )

    @staticmethod
    def _result_text(result) -> str:
        return "\n".join(
            [
                result.message or "",
                result.hint or "",
                " ".join(result.notes),
                result.final_url or "",
                result.filename or "",
                result.provider_name,
                result.status_text,
            ]
        )

    def _assert_no_direct_link(self) -> None:
        self.assertEqual(self.requests("/datanodes/api/file/direct_link"), [])
        self.assertEqual(self.requests("/datanodes-cdn/should-not-be-used.zip"), [])
        for item in self.server.requests:  # type: ignore[attr-defined]
            self.assertEqual(item["path"], "/datanodes/api/file/info")

    def test_datanodes_public_file_without_key_uses_browser_without_network(self) -> None:
        url = "https://datanodes.to/r15jehizbocm/VikingQuest%20Setup.exe"
        result = self.resolve_with(self.provider(), url)
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.kind, ContentKind.OTHER)
        self.assertEqual(result.provider_name, "DataNodes")
        self.assertEqual(result.host, "datanodes.to")
        self.assertEqual(result.download_status, "Action needed")
        self.assertEqual(result.filename, "VikingQuest Setup.exe")
        self.assertEqual(result.final_url, url)
        self.assertTrue(result.can_copy)
        self.assertFalse(result.can_open_fdm)
        self.assertIn("Open in browser", result.hint or "")
        self.assertIn("DATANODES_API_KEY", result.hint or "")
        self.assertTrue(any("direct-link" in note for note in result.notes))
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]
        self.assert_no_cookies()

    def test_datanodes_bare_code_folder_and_non_file_links(self) -> None:
        bare = self.resolve_with(self.provider(), "https://datanodes.to/r15jehizbocm")
        self.assertEqual(bare.state, ResolveState.NEEDS_ACTION)
        self.assertIsNone(bare.filename)
        self.assertIn("Open in browser", bare.hint or "")
        self.assertEqual(bare.final_url, "https://datanodes.to/r15jehizbocm")

        http_link = self.resolve_with(
            self.provider(), "http://datanodes.to/r15jehizbocm/Setup.exe"
        )
        self.assertEqual(http_link.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(
            http_link.final_url, "https://datanodes.to/r15jehizbocm/Setup.exe"
        )
        self.assertTrue(http_link.can_copy)
        self.assertTrue(any("changed to https://" in note for note in http_link.notes))
        self.assertIn("Open in browser", http_link.hint or "")

        folder = self.resolve_with(
            self.provider(),
            "https://www.datanodes.to/f/e22883fe38dcd95e40a76b222045d1bb",
        )
        self.assertEqual(folder.state, ResolveState.NEEDS_ACTION)
        self.assertIn("folder", folder.message.lower())
        self.assertIn("Open in browser", folder.hint or "")
        self.assertFalse(folder.can_open_fdm)

        for url in (
            "https://datanodes.to/pages/api",
            "https://datanodes.to/login",
            "https://datanodes.to/abc",
        ):
            with self.subTest(url=url):
                result = self.resolve_with(self.provider(), url)
                self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
                self.assertIn("not a single-file", result.message.lower())
                self.assertIn("Open in browser", result.hint or "")
                self.assertTrue(result.can_copy)
                self.assertFalse(result.can_open_fdm)
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]

    def test_datanodes_api_key_reads_metadata_and_never_calls_direct_link(self) -> None:
        url = "https://datanodes.to/dnfile123456/datanodes-demo.zip"
        with self.assertLogs("vikingfile_resolver", level="INFO") as logs:
            result = self.resolve_with(
                self.provider(), url, env={"DATANODES_API_KEY": "dn-secret-key"}
            )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.kind, ContentKind.OTHER)
        self.assertEqual(result.provider_name, "DataNodes")
        self.assertEqual(result.download_status, "Action needed")
        self.assertEqual(result.filename, "datanodes-demo.zip")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertEqual(result.final_url, url)
        self.assertTrue(result.can_copy)
        self.assertFalse(result.can_open_fdm)
        self.assertIn("Open in browser", result.hint or "")
        self.assertTrue(any("official API" in note for note in result.notes))
        self.assertTrue(any("DATANODES_API_KEY" in note for note in result.notes))
        self.assertTrue(any("never part of the final URL" in note for note in result.notes))
        self.assertNotIn("dn-secret-key", self._result_text(result))
        self.assertNotIn("dn-secret-key", "\n".join(logs.output))
        info_calls = self.requests("/datanodes/api/file/info")
        self.assertEqual(len(info_calls), 1)
        self.assertEqual(info_calls[0]["query"].get("file_code"), ["dnfile123456"])
        self.assertEqual(info_calls[0]["query"].get("key"), ["dn-secret-key"])
        self.assertNotIn("cookie", info_calls[0]["headers"])
        self._assert_no_direct_link()
        self.assert_no_cookies()

    def test_datanodes_api_errors_keep_browser_fallback_and_hide_key(self) -> None:
        cases = (
            (
                "bad_key",
                "https://datanodes.to/dnfile123456/datanodes-demo.zip",
                "dn-wrong-key",
                ("did not accept", "DATANODES_API_KEY"),
            ),
            (
                "forbidden",
                "https://datanodes.to/dnforbid1234/datanodes-demo.zip",
                "dn-secret-key",
                ("did not allow",),
            ),
            (
                "missing",
                "https://datanodes.to/dnmissing1234/datanodes-demo.zip",
                "dn-secret-key",
                ("did not return file details",),
            ),
            (
                "rate_limited",
                "https://datanodes.to/dnfile123456/datanodes-demo.zip",
                "dn-rate-key",
                ("limiting",),
            ),
            (
                "server_error",
                "https://datanodes.to/dnfile123456/datanodes-demo.zip",
                "dn-server-key",
                ("not available right now", "500"),
            ),
            (
                "bad_format",
                "https://datanodes.to/dnfile123456/datanodes-demo.zip",
                "dn-bad-json-key",
                ("unexpected format",),
            ),
        )
        for label, url, key, expected_parts in cases:
            with self.subTest(case=label):
                self.server.requests.clear()  # type: ignore[attr-defined]
                result = self.resolve_with(
                    self.provider(), url, env={"DATANODES_API_KEY": key}
                )
                self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
                self.assertEqual(result.final_url, url)
                self.assertTrue(result.can_copy)
                self.assertFalse(result.can_open_fdm)
                self.assertIn("Open in browser", result.hint or "")
                message = result.message.lower()
                for part in expected_parts:
                    self.assertIn(part.lower(), message)
                self.assertNotIn(key, self._result_text(result))
                self._assert_no_direct_link()
                self.assert_no_cookies()

    def test_datanodes_empty_bad_entry_and_string_size(self) -> None:
        empty = self.resolve_with(
            self.provider(),
            "https://datanodes.to/dnempty1234/demo.zip",
            env={"DATANODES_API_KEY": "dn-secret-key"},
        )
        self.assertEqual(empty.state, ResolveState.NEEDS_ACTION)
        self.assertIn("did not return file details", empty.message.lower())
        self.assertIn("Open in browser", empty.hint or "")

        gone = self.resolve_with(
            self.provider(),
            "https://datanodes.to/dnbadentry123/demo.zip",
            env={"DATANODES_API_KEY": "dn-secret-key"},
        )
        self.assertEqual(gone.state, ResolveState.NEEDS_ACTION)
        self.assertIn("did not return file details", gone.message.lower())
        self.assertIn("Open in browser", gone.hint or "")

        string_size = self.resolve_with(
            self.provider(),
            "https://datanodes.to/dnstring1234/demo.zip",
            env={"DATANODES_API_KEY": "dn-secret-key"},
        )
        self.assertEqual(string_size.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(string_size.filename, "datanodes-demo.zip")
        self.assertEqual(string_size.size_bytes, len(FILE_BODY))
        self.assertIn("Open in browser", string_size.hint or "")
        self._assert_no_direct_link()
        self.assert_no_cookies()

    def test_datanodes_http_link_upgrades_with_key_and_mismatched_filecode_is_ignored(self) -> None:
        url = "http://datanodes.to/dnfile123456/datanodes-demo.zip"
        result = self.resolve_with(
            self.provider(), url, env={"DATANODES_API_KEY": "dn-secret-key"}
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(
            result.final_url,
            "https://datanodes.to/dnfile123456/datanodes-demo.zip",
        )
        self.assertEqual(result.filename, "datanodes-demo.zip")
        self.assertTrue(any("changed to https://" in note for note in result.notes))
        self.assertNotIn("dn-secret-key", self._result_text(result))

        mismatch = self.resolve_with(
            self.provider(),
            "https://datanodes.to/dnwrong12345/demo.zip",
            env={"DATANODES_API_KEY": "dn-secret-key"},
        )
        self.assertEqual(mismatch.state, ResolveState.NEEDS_ACTION)
        self.assertIn("did not return file details", mismatch.message.lower())
        self.assertEqual(mismatch.filename, "demo.zip")
        self.assertNotIn("wrong-file.zip", self._result_text(mismatch))
        self.assertIsNone(mismatch.size_bytes)
        self.assertIn("Open in browser", mismatch.hint or "")
        self._assert_no_direct_link()
        self.assert_no_cookies()

    def test_datanodes_network_error_keeps_browser_fallback_without_leaking_key(self) -> None:
        url = "https://datanodes.to/dnfile123456/datanodes-demo.zip"
        failure = ResolverError(
            "connection failed for https://datanodes.to/api/file/info?key=dn-secret-key",
            code="provider_network",
        )
        with mock.patch(
            "vikingfile_resolver.providers.base.api_request", side_effect=failure
        ) as fake_request:
            result = self.resolve_with(
                self.provider(), url, env={"DATANODES_API_KEY": "dn-secret-key"}
            )
        fake_request.assert_called_once()
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.kind, ContentKind.OTHER)
        self.assertEqual(result.final_url, url)
        self.assertEqual(result.filename, "datanodes-demo.zip")
        self.assertTrue(result.can_copy)
        self.assertFalse(result.can_open_fdm)
        self.assertIn("could not be checked", result.message.lower())
        self.assertIn("Open in browser", result.hint or "")
        self.assertIn("official API", " ".join(result.notes))
        self.assertNotIn("dn-secret-key", self._result_text(result))
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]
        self.assert_no_cookies()


class FileKeeperProviderTests(ProviderTestBase):
    def provider(self) -> FileKeeperProvider:
        return FileKeeperProvider()

    def test_filekeeper_public_links_use_browser_only_and_never_call_api(self) -> None:
        forms = (
            ("https://filekeeper.net/ejlzy0u1lrpv", None, "https://filekeeper.net/ejlzy0u1lrpv"),
            (
                "https://www.filekeeper.net/abcd1234/File.pdf",
                "File.pdf",
                "https://www.filekeeper.net/abcd1234/File.pdf",
            ),
            ("https://filekeeper.net/preview/abcd1234", None, "https://filekeeper.net/preview/abcd1234"),
            ("https://filekeeper.net/abc123", None, "https://filekeeper.net/abc123"),
            ("http://filekeeper.net/abc123/File.pdf", "File.pdf", "https://filekeeper.net/abc123/File.pdf"),
            ("http://filekeeper.net/abc123", None, "https://filekeeper.net/abc123"),
        )
        for url, expected_filename, expected_final in forms:
            with self.subTest(url=url):
                result = self.resolve_with(
                    self.provider(),
                    url,
                    env={"FILEKEEPER_API_KEY": "fk-should-not-be-used"},
                )
                self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
                self.assertEqual(result.kind, ContentKind.OTHER)
                self.assertEqual(result.provider_name, "FileKeeper")
                self.assertEqual(result.host, urlsplit(url).hostname)
                self.assertEqual(result.download_status, "Action needed")
                self.assertEqual(result.filename, expected_filename)
                self.assertEqual(result.final_url, expected_final)
                if expected_final != url:
                    self.assertTrue(any("changed to https://" in note for note in result.notes))
                self.assertTrue(result.can_copy)
                self.assertFalse(result.can_open_fdm)
                self.assertIn("browser", result.message.lower())
                self.assertIn("Open in browser", result.hint or "")
                notes = " ".join(result.notes)
                self.assertIn("direct_link", notes)
                self.assertIn("key query parameter", notes)
                self.assertIn("not verified", notes)
                self.assertNotIn("account-scoped", notes)
                self.assertNotIn("own files", notes)
                self.assertNotIn("short-lived", notes)
                self.assertNotIn("fk-should-not-be-used", " ".join([result.message, result.hint or "", notes]))
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]
        self.assert_no_cookies()

    def test_filekeeper_folder_and_other_links_are_browser_actions(self) -> None:
        folder = self.resolve_with(
            self.provider(), "https://filekeeper.net/folder/abc123"
        )
        self.assertEqual(folder.state, ResolveState.NEEDS_ACTION)
        self.assertIn("folder", folder.message.lower())
        self.assertIn("Open in browser", folder.hint or "")
        self.assertFalse(folder.can_open_fdm)

        for url in (
            "https://filekeeper.net/",
            "https://filekeeper.net/pages/api",
            "https://filekeeper.net/preview/",
            "https://filekeeper.net/abc123/File.pdf/extra",
        ):
            with self.subTest(url=url):
                result = self.resolve_with(self.provider(), url)
                self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
                self.assertIn("not a single-file", result.message.lower())
                self.assertIn("Open in browser", result.hint or "")
                self.assertTrue(result.can_copy)
                self.assertFalse(result.can_open_fdm)
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]
        self.assert_no_cookies()

    def test_filekeeper_subdomains_and_cdn_links_are_not_share_pages(self) -> None:
        self.assertFalse(FileKeeperProvider().matches("https://s1.filekeeper.net/upload/01"))
        self.assertFalse(FileKeeperProvider().matches("https://edge01.fetchio.cc/f/token?sig=abc"))
        self.assertIsNone(detect_provider("https://s1.filekeeper.net/upload/01"))
        self.assertIsNone(detect_provider("https://edge01.fetchio.cc/f/token?sig=abc"))


class BzzhrProviderTests(ProviderTestBase):
    def provider(self) -> BzzhrProvider:
        return BzzhrProvider(web_base=self.base + "/bzzhr")

    def test_bzzhr_htmx_flow_returns_direct_file(self) -> None:
        result = self.resolve_with(self.provider(), "https://bzzhr.co/bz12345678")
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FILE)
        self.assertEqual(result.provider_name, "BZZHR")
        self.assertEqual(result.host, "bzzhr.co")
        self.assertEqual(result.filename, "bzzhr-demo.zip")
        self.assertEqual(result.size_bytes, len(FILE_BODY))
        self.assertEqual(result.content_type, "application/zip")
        self.assertEqual(result.final_url, self.base + "/bzzhr-cdn/demo.zip")
        self.assertTrue(result.can_open_fdm)
        self.assertTrue(any("HTMX" in note for note in result.notes))

        share = self.requests("/bzzhr/bz12345678")
        self.assertEqual(len(share), 1)
        self.assertEqual(share[0]["headers"].get("hx-request"), "true")
        self.assertEqual(
            share[0]["headers"].get("hx-current-url"), self.base + "/bzzhr/bz12345678"
        )
        self.assertEqual(share[0]["headers"].get("referer"), self.base + "/bzzhr/bz12345678")
        trigger = self.requests("/bzzhr/bz12345678/download")
        self.assertEqual(len(trigger), 1)
        self.assertEqual(trigger[0]["query"].get("t"), ["signed-token"])
        self.assertNotIn("alt", trigger[0]["query"])
        self.assertEqual(trigger[0]["headers"].get("hx-request"), "true")
        self.assertEqual(trigger[0]["headers"].get("hx-target"), "server-links")
        self.assertEqual(trigger[0]["headers"].get("hx-trigger"), "dl-btn")
        self.assertEqual(trigger[0]["headers"].get("origin"), self.base)
        self.assertEqual(trigger[0]["headers"].get("referer"), self.base + "/bzzhr/bz12345678")
        self.assertEqual(self.requests("/bzzhr/bz12345678/preview"), [])
        self.assert_no_cookies()

    def test_bzzhr_prefers_primary_button_and_old_download_path(self) -> None:
        alt = self.resolve_with(self.provider(), "https://bzzhr.to/bzaltfirst")
        self.assertEqual(alt.state, ResolveState.READY)
        self.assertEqual(alt.filename, "alt-first.bin")
        trigger = self.requests("/bzzhr/bzaltfirst/download")
        self.assertEqual(trigger[0]["query"].get("t"), ["signed-token"])
        self.assertNotIn("alt", trigger[0]["query"])

        legacy = self.resolve_with(self.provider(), "https://buzzheavier.com/bzlegacy1")
        self.assertEqual(legacy.state, ResolveState.READY)
        self.assertEqual(legacy.filename, "legacy.zip")
        self.assertEqual(legacy.final_url, self.base + "/bzzhr-cdn/legacy.zip")
        legacy_trigger = self.requests("/bzzhr/bzlegacy1/download")
        self.assertEqual(len(legacy_trigger), 1)
        self.assertEqual(legacy_trigger[0]["query"], {})
        self.assert_no_cookies()

    def test_bzzhr_challenge_falls_back_to_browser_without_cookies(self) -> None:
        result = self.resolve_with(self.provider(), "http://www.bzzhr.to/bzchalleng1")
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.kind, ContentKind.OTHER)
        self.assertEqual(result.status, 0)
        self.assertEqual(result.download_status, "Action needed")
        self.assertEqual(result.final_url, "https://bzzhr.to/bzchalleng1")
        self.assertIn("Cloudflare", result.message)
        self.assertIn("Open in browser", result.hint or "")
        self.assertIn("does not solve or bypass", result.hint or "")
        self.assertTrue(any("http://" in note for note in result.notes))
        self.assertTrue(any("www." in note for note in result.notes))
        self.assertEqual(
            sum(1 for note in result.notes if "http://" in note), 1
        )
        self.assertEqual(self.requests("/bzzhr/bzchalleng1/download"), [])
        self.assertEqual(len(self.requests("/bzzhr/bzchalleng1")), 1)
        self.assert_no_cookies()

        triggered = self.resolve_with(self.provider(), "https://bzzhr.co/bztrigchall")
        self.assertEqual(triggered.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(triggered.filename, "trig.bin")
        self.assertIn("Cloudflare", triggered.message)
        self.assertEqual(triggered.final_url, "https://bzzhr.co/bztrigchall")
        self.assertIn("Open in browser", triggered.hint or "")
        self.assert_no_cookies()

    def test_bzzhr_missing_and_inactive_links_raise_provider_errors(self) -> None:
        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(self.provider(), "https://bzzhr.co/bzmissing1")
        self.assertEqual(caught.exception.code, "provider_not_found")
        self.assertIn("BZZHR", caught.exception.message)

        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(self.provider(), "https://bzzhr.co/bzinactive1")
        self.assertEqual(caught.exception.code, "provider_unavailable")
        self.assertIn("inactive", caught.exception.message.lower())

    def test_bzzhr_trigger_errors_and_redirect_checks(self) -> None:
        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(self.provider(), "https://bzzhr.co/bztrig404x")
        self.assertEqual(caught.exception.code, "provider_not_found")

        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(self.provider(), "https://bzzhr.co/bztriginact")
        self.assertEqual(caught.exception.code, "provider_unavailable")
        self.assertIn("inactive", caught.exception.message.lower())

        same_page = self.resolve_with(self.provider(), "https://bzzhr.co/bzsamepage")
        self.assertEqual(same_page.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(same_page.filename, "samepage.bin")
        self.assertIn("did not return a direct file link", same_page.message)
        self.assertEqual(same_page.final_url, "https://bzzhr.co/bzsamepage")
        self.assertIn("Open in browser", same_page.hint or "")
        self.assertFalse(same_page.can_open_fdm)

        relative = self.resolve_with(self.provider(), "https://bzzhr.to/bzrelredir")
        self.assertEqual(relative.state, ResolveState.READY)
        self.assertEqual(relative.filename, "rel.bin")
        self.assertEqual(relative.final_url, self.base + "/bzzhr-cdn/rel.bin")
        self.assert_no_cookies()

    def test_bzzhr_probe_failure_and_generic_page_title(self) -> None:
        failed_probe = self.resolve_with(self.provider(), "https://bzzhr.co/bzprobe404")
        self.assertEqual(failed_probe.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(failed_probe.filename, "probe404.bin")
        self.assertIn("did not confirm a file", failed_probe.message)
        self.assertIn("Open in browser", failed_probe.hint or "")
        self.assertEqual(failed_probe.final_url, "https://bzzhr.co/bzprobe404")
        self.assertFalse(failed_probe.can_open_fdm)

        generic = self.resolve_with(self.provider(), "https://bzzhr.co/bzgenerictitle")
        self.assertEqual(generic.state, ResolveState.NEEDS_ACTION)
        self.assertIsNone(generic.filename)
        self.assertIn("did not return a direct file link", generic.message)
        self.assertEqual(generic.final_url, "https://bzzhr.co/bzgenerictitle")
        self.assert_no_cookies()

    def test_bzzhr_trigger_without_redirect_and_html_probe_use_browser_fallback(self) -> None:
        no_redirect = self.resolve_with(self.provider(), "https://bzzhr.co/bznoredir1")
        self.assertEqual(no_redirect.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(no_redirect.filename, "noredir.bin")
        self.assertIn("did not return a direct file link", no_redirect.message)
        self.assertIn("Open in browser", no_redirect.hint or "")
        self.assertEqual(no_redirect.final_url, "https://bzzhr.co/bznoredir1")
        self.assertFalse(no_redirect.can_open_fdm)

        html_probe = self.resolve_with(self.provider(), "https://bzzhr.co/bzhtmlprobe")
        self.assertEqual(html_probe.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(html_probe.filename, "probe.bin")
        self.assertIn("web page instead of the file", html_probe.message)
        self.assertEqual(html_probe.final_url, "https://bzzhr.co/bzhtmlprobe")
        self.assertIn("Open in browser", html_probe.hint or "")
        self.assertFalse(html_probe.can_open_fdm)
        self.assert_no_cookies()

    def test_bzzhr_ignores_download_button_on_another_host(self) -> None:
        result = self.resolve_with(self.provider(), "https://bzzhr.co/bzotherhost1")
        self.assertEqual(result.state, ResolveState.READY)
        trigger = self.requests("/bzzhr/bzotherhost1/download")
        self.assertEqual(len(trigger), 1)
        self.assertEqual(trigger[0]["query"], {})
        for item in self.server.requests:  # type: ignore[attr-defined]
            self.assertIn("127.0.0.1", item["headers"].get("host", ""))
        self.assert_no_cookies()

    def test_bzzhr_non_file_links_use_browser_without_network(self) -> None:
        for url in (
            "https://bzzhr.co/",
            "https://bzzhr.to/pricing",
            "https://bzzhr.co/download",
            "https://bzzhr.co/ab",
            "https://bzzhr.co/bz12345678/extra",
            "https://bzzhr.co/bz12345678/download",
        ):
            with self.subTest(url=url):
                result = self.resolve_with(self.provider(), url)
                self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
                self.assertIn("not a single-file", result.message.lower())
                self.assertIn("Open in browser", result.hint or "")
                self.assertFalse(result.can_open_fdm)
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]
        self.assert_no_cookies()


class ProviderCatalogTests(unittest.TestCase):
    def test_provider_directory_lists_browser_flows_and_key_states(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            rows = provider_directory()
        self.assertEqual(len(rows), 11)
        self.assertEqual([row["id"] for row in rows[-3:]], ["datanodes", "filekeeper", "bzzhr"])
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(by_id["bzzhr"]["status"], "PUBLIC FLOW")
        self.assertEqual(by_id["bzzhr"]["tone"], "success")
        self.assertIn("No token needed", by_id["bzzhr"]["detail"])
        self.assertIn("browser", by_id["bzzhr"]["detail"].lower())
        self.assertEqual(by_id["datanodes"]["status"], "BROWSER STEP")
        self.assertEqual(by_id["datanodes"]["tone"], "info")
        self.assertIn("DATANODES_API_KEY", by_id["datanodes"]["detail"])
        self.assertEqual(by_id["filekeeper"]["status"], "BROWSER STEP")
        self.assertEqual(by_id["filekeeper"]["tone"], "info")

        with mock.patch.dict(
            os.environ, {"DATANODES_API_KEY": "dn-secret-value"}, clear=True
        ):
            rows = provider_directory()
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(by_id["datanodes"]["status"], "KEY SET")
        self.assertEqual(by_id["datanodes"]["tone"], "success")
        self.assertIn("DATANODES_API_KEY", by_id["datanodes"]["detail"])
        self.assertNotIn("dn-secret-value", str(rows))
        self.assertEqual(by_id["filekeeper"]["status"], "BROWSER STEP")

        with mock.patch.dict(
            os.environ, {"FILEKEEPER_API_KEY": "fk-should-not-be-used"}, clear=True
        ):
            rows = provider_directory()
        by_id = {row["id"]: row for row in rows}
        self.assertEqual(by_id["filekeeper"]["status"], "BROWSER STEP")
        self.assertNotIn("fk-should-not-be-used", str(rows))


if __name__ == "__main__":
    unittest.main()
