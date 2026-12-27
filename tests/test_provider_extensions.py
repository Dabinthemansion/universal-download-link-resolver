"""Compatibility, isolation and validation tests for the provider extension API."""

from __future__ import annotations

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from vikingfile_resolver.child_env import clean_child_environment
from vikingfile_resolver.catalog import provider_directory
from vikingfile_resolver.models import (
    ContentKind,
    RedirectHop,
    ResolveResult,
    ResolveState,
    ResolverError,
)
from vikingfile_resolver.providers import (
    EXTENSION_API_VERSION,
    RESERVED_CREDENTIAL_ENV_NAMES,
    CredentialSpec,
    DetectedLink,
    ExtensionProvider,
    FileMetadata,
    HostMatcher,
    LinkInfo,
    Provider,
    ProviderCapabilities,
    ProviderContext,
    ProviderError,
    ProviderRegistrationError,
    detect_link,
    host_from_url,
    provider_error,
    provider_ids,
    providers,
    register_provider,
    unregister_provider,
    validate_provider_contract,
)
from vikingfile_resolver.providers.bzzhr import BzzhrProvider
from vikingfile_resolver.providers.datanodes import DataNodesProvider
from vikingfile_resolver.providers.filekeeper import FileKeeperProvider
from vikingfile_resolver.resolver import ResolveOptions, Resolver

FILE_BODY = b"extension fixture file body\n" * 8


class ExtensionFixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _record(self) -> tuple[str, dict[str, list[str]]]:
        parts = urlsplit(self.path)
        self.server.requests.append(  # type: ignore[attr-defined]
            {
                "path": parts.path,
                "query": parse_qs(parts.query),
                "headers": {key.lower(): value for key, value in self.headers.items()},
            }
        )
        return parts.path, parse_qs(parts.query)

    def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: object) -> None:
        self._send_bytes(status, json.dumps(payload).encode("utf-8"), "application/json")

    def do_GET(self) -> None:  # noqa: N802
        path, query = self._record()
        if path == "/meta":
            if self.headers.get("Authorization") != "Bearer fx-secret-token":
                self._send_json(401, {"error": "bad token"})
                return
            if (query.get("id") or [""])[0] == "missing":
                self._send_json(404, {"error": "missing"})
                return
            self._send_json(
                200,
                {"name": "ext-demo.bin", "size": len(FILE_BODY), "mime": "application/octet-stream"},
            )
            return
        if path == "/file.bin":
            self._send_bytes(200, FILE_BODY, "application/octet-stream")
            return
        if path == "/datanodes/api/file/info":
            code = (query.get("file_code") or [""])[0]
            key = (query.get("key") or [""])[0]
            if key != "dn-test-key":
                self._send_json(200, {"status": 400, "msg": "Invalid key"})
                return
            self._send_json(
                200,
                {
                    "status": 200,
                    "result": {"filecode": code, "name": "dn-demo.bin", "size": "12"},
                },
            )
            return
        self._send_json(404, {"error": "not found"})


class ExtensionTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), ExtensionFixtureHandler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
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
        self.options = ResolveOptions(timeout=5.0, sniff_bytes=256, max_html_bytes=100_000)

    def resolve_with(self, provider: Provider, url: str, env: dict[str, str] | None = None) -> ResolveResult:
        import vikingfile_resolver.providers as registry_module

        values = {name: "" for name in (
            "PIXELDRAIN_API_KEY",
            "DATANODES_API_KEY",
            "FILEKEEPER_API_KEY",
            "GOFILE_TOKEN",
            "MEDIAFIRE_SESSION_TOKEN",
            "GOOGLE_DRIVE_API_KEY",
            "GOOGLE_DRIVE_ACCESS_TOKEN",
            "DROPBOX_ACCESS_TOKEN",
            "ONEDRIVE_ACCESS_TOKEN",
            "FAKE_EXT_TOKEN",
            "RESULT_TEST_TOKEN",
        )}
        values.update(env or {})
        with mock.patch.dict(os.environ, values, clear=False):
            with mock.patch.object(registry_module, "_PROVIDERS", (provider,)):
                return Resolver(self.options).resolve(url)


class FakeExtensionProvider(ExtensionProvider):
    id = "fake_ext"
    name = "Fake Extension"
    version = "1.2"
    hosts = ("fake.example",)
    host_matcher = HostMatcher(exact=("fake.example",))
    capabilities = ProviderCapabilities(
        link_detection=True,
        metadata=True,
        direct_download=True,
        browser_fallback=True,
        official_api=True,
        public_access=True,
    )
    browser_message = "Fake Extension needs the browser."
    browser_hint = "Select Open in browser for the fake file."

    def __init__(self, api_base: str) -> None:
        self.api_base = api_base

    def allowed_api_hosts(self) -> tuple[str, ...]:
        return (host_from_url(self.api_base),)

    def credentials(self) -> tuple[CredentialSpec, ...]:
        return (
            CredentialSpec(
                "FAKE_EXT_TOKEN",
                required=True,
                transport="bearer",
                allowed_hosts=self.allowed_api_hosts(),
                description="Test token for the fake extension.",
            ),
        )

    def parse_link(self, url: str) -> LinkInfo:
        segments = [item for item in urlsplit(url).path.split("/") if item]
        if len(segments) >= 2 and segments[0] == "f":
            return LinkInfo(kind="file", identifier=segments[1])
        if segments and segments[0] == "folder":
            return LinkInfo(kind="folder")
        return LinkInfo()

    def fetch_metadata(self, ctx: ProviderContext, link: DetectedLink) -> FileMetadata | None:
        token = ctx.credential("FAKE_EXT_TOKEN")
        if not token:
            raise ctx.provider_error("auth", "The fake token is missing.")
        response = ctx.api_request(
            "GET",
            f"{self.api_base}/meta?id={link.identifier}",
            headers={"Authorization": f"Bearer {token}"},
        )
        if response.status == 401:
            raise ctx.provider_error("auth", "The fake API refused the token.")
        if response.status == 404:
            raise ctx.provider_error("not_found", "The fake file was not found.")
        if response.status != 200:
            raise ctx.provider_error("error", f"The fake API returned HTTP {response.status}.")
        payload = response.json()
        if not isinstance(payload, dict):
            raise ctx.provider_error("bad_reply", "The fake API returned a bad reply.")
        return FileMetadata(
            filename=payload.get("name"),
            size_bytes=payload.get("size"),
            content_type=payload.get("mime"),
            source="Fake metadata",
        )

    def resolve_direct(self, ctx: ProviderContext, link: DetectedLink, metadata: FileMetadata | None = None):
        if link.identifier == "fallback":
            return None
        return ctx.probe(f"{self.api_base}/file.bin")


class ProviderCompatibilityTests(unittest.TestCase):
    def test_all_registered_providers_meet_the_extension_contract(self) -> None:
        items = providers()
        self.assertEqual(len(items), 11)
        seen_ids: set[str] = set()
        seen_names: set[str] = set()
        for index, provider in enumerate(items):
            with self.subTest(provider=provider.id):
                validate_provider_contract(provider, existing=items[:index])
                self.assertEqual(provider.api_version, EXTENSION_API_VERSION)
                self.assertNotIn(provider.id, seen_ids)
                self.assertNotIn(provider.name, seen_names)
                seen_ids.add(provider.id)
                seen_names.add(provider.name)
                self.assertIsInstance(provider.capabilities, ProviderCapabilities)
                self.assertIsInstance(provider.host_matcher, HostMatcher)
                self.assertTrue(provider.effective_host_matcher().all_hosts())
                self.assertTrue(provider.capabilities.link_detection)
                for spec in provider.credentials():
                    self.assertTrue(spec.env_var.startswith(provider.id.upper() + "_"))
                    self.assertTrue(spec.allowed_hosts)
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

    def test_local_detection_kinds_and_no_network_calls(self) -> None:
        samples = {
            "https://vikingfile.com/f/AbCdEfGhIj": ("vikingfile", "file", "AbCdEfGhIj"),
            "https://pixeldrain.com/u/AbCdEf12": ("pixeldrain", "file", "AbCdEf12"),
            "https://pixeldrain.com/l/AbCdEf12": ("pixeldrain", "folder", "AbCdEf12"),
            "https://pixeldrain.com/d/AbCdEf12": ("pixeldrain", "unsupported", None),
            "https://drive.google.com/drive/folders/AbCdEf123": ("google_drive", "folder", "AbCdEf123"),
            "https://gofile.io/d/AbCdEf12": ("gofile", "file", "AbCdEf12"),
            "https://www.mediafire.com/file/abc123/demo.zip/file": ("mediafire", "file", "abc123"),
            "https://drive.google.com/file/d/AbCdEf123/view": ("google_drive", "file", "AbCdEf123"),
            "https://drive.usercontent.google.com/download?id=AbCdEf123": ("google_drive", "file", "AbCdEf123"),
            "https://www.dropbox.com/scl/fi/abc/demo.zip?rlkey=xyz&dl=0": ("dropbox", "file", None),
            "https://dl.dropboxusercontent.com/s/abc/demo.zip": ("dropbox", "content", None),
            "https://1drv.ms/u/s!AbCdEf": ("onedrive", "short_link", None),
            "https://contoso.sharepoint.com/:w:/s/demo/AbCdEf": ("onedrive", "share", None),
            "https://mega.nz/file/MegaFile1#AbCdEfGhIjKlMnOpQrStUvWxYz0123456789AbCdEfG": ("mega", "file", "MegaFile1"),
            "https://datanodes.to/r15jehizbocm/demo.zip": ("datanodes", "file", "r15jehizbocm"),
            "https://datanodes.to/f/folder123": ("datanodes", "folder", "folder123"),
            "https://filekeeper.net/preview/abcd1234/File.pdf": ("filekeeper", "file", "abcd1234"),
            "https://www.filekeeper.net/abcd1234/File.pdf": ("filekeeper", "file", "abcd1234"),
            "https://bzzhr.co/AbCdEf123456": ("bzzhr", "file", "AbCdEf123456"),
            "https://bzzhr.to/AbCdEf123456": ("bzzhr", "file", "AbCdEf123456"),
            "https://www.bzzhr.to/AbCdEf123456": ("bzzhr", "file", "AbCdEf123456"),
            "https://buzzheavier.com/AbCdEf123456": ("bzzhr", "file", "AbCdEf123456"),
            "https://bzzhr.co/pricing": ("bzzhr", "unknown", None),
        }
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("network call during detection")):
            for url, (expected_id, expected_kind, expected_identifier) in samples.items():
                with self.subTest(url=url):
                    link = detect_link(url)
                    self.assertIsNotNone(link)
                    self.assertEqual(link.provider_id, expected_id)
                    self.assertEqual(link.kind, expected_kind)
                    self.assertEqual(link.identifier, expected_identifier)
            mega = detect_link(next(iter([k for k in samples if k.startswith("https://mega.nz/")])))
            self.assertEqual(mega.detail("key"), "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789AbCdEfG")
            self.assertIsNone(detect_link("https://example.com/files/demo.zip"))
            self.assertIsNone(detect_link("https://s1.filekeeper.net/upload/01"))
            self.assertIsNone(detect_link("https://ts.bzzhr.to/d/AbCdEf123456?v=abc"))
            self.assertIsNone(detect_link("https://fuckingfast.co/AbCdEf123456"))

    def test_declared_capabilities_match_provider_implementation(self) -> None:
        by_id = {provider.id: provider for provider in providers()}
        datanodes = by_id["datanodes"]
        self.assertTrue(datanodes.capabilities.metadata)
        self.assertFalse(datanodes.capabilities.direct_download)
        self.assertTrue(datanodes.capabilities.browser_fallback)
        self.assertTrue(datanodes.capabilities.official_api)
        self.assertTrue(datanodes.capabilities.public_access)
        self.assertEqual([spec.env_var for spec in datanodes.credentials()], ["DATANODES_API_KEY"])
        self.assertEqual(datanodes.credentials()[0].transport, "query")

        filekeeper = by_id["filekeeper"]
        self.assertFalse(filekeeper.capabilities.metadata)
        self.assertFalse(filekeeper.capabilities.direct_download)
        self.assertTrue(filekeeper.capabilities.browser_fallback)
        self.assertFalse(filekeeper.capabilities.official_api)
        self.assertTrue(filekeeper.capabilities.public_access)
        self.assertEqual(filekeeper.credentials(), ())
        self.assertEqual(filekeeper.allowed_api_hosts(), ())
        self.assertIn("FILEKEEPER_API_KEY", RESERVED_CREDENTIAL_ENV_NAMES)

        bzzhr = by_id["bzzhr"]
        self.assertTrue(bzzhr.capabilities.metadata)
        self.assertTrue(bzzhr.capabilities.direct_download)
        self.assertTrue(bzzhr.capabilities.browser_fallback)
        self.assertFalse(bzzhr.capabilities.official_api)
        self.assertTrue(bzzhr.capabilities.public_access)
        self.assertFalse(bzzhr.capabilities.batch_metadata)
        self.assertEqual(bzzhr.credentials(), ())
        self.assertEqual(bzzhr.allowed_api_hosts(), ("bzzhr.co", "bzzhr.to", "buzzheavier.com"))

        self.assertTrue(by_id["pixeldrain"].capabilities.metadata)
        self.assertTrue(by_id["pixeldrain"].capabilities.direct_download)
        self.assertTrue(by_id["gofile"].capabilities.metadata)
        self.assertTrue(by_id["gofile"].capabilities.direct_download)
        self.assertFalse(by_id["gofile"].capabilities.public_access)
        self.assertFalse(by_id["onedrive"].capabilities.public_access)
        self.assertTrue(by_id["mega"].capabilities.metadata)
        self.assertFalse(by_id["mega"].capabilities.direct_download)


class ExtensionFlowTests(ExtensionTestBase):
    def test_registered_extension_appears_in_provider_directory(self) -> None:
        provider = FakeExtensionProvider(self.base)
        register_provider(provider)
        try:
            with mock.patch.dict(os.environ, {"FAKE_EXT_TOKEN": ""}, clear=False):
                rows = provider_directory()
            row = next(item for item in rows if item["id"] == "fake_ext")
            self.assertEqual(row["name"], "Fake Extension")
            self.assertEqual(row["envs"], ("FAKE_EXT_TOKEN",))
            self.assertEqual(row["required"], ("FAKE_EXT_TOKEN",))
            self.assertEqual(row["status"], "TOKEN NEEDED")
            self.assertEqual(row["api_version"], EXTENSION_API_VERSION)
            self.assertIn("Metadata", row["capabilities"])
            self.assertIn("Direct download", row["capabilities"])
            self.assertIn("Browser fallback", row["capabilities"])
            self.assertIn("Official API", row["capabilities"])
            self.assertIn("Public links", row["capabilities"])
        finally:
            unregister_provider("fake_ext")

    def test_new_extension_resolves_through_registry_without_core_changes(self) -> None:
        provider = FakeExtensionProvider(self.base)
        register_provider(provider)
        try:
            with mock.patch.dict(os.environ, {"FAKE_EXT_TOKEN": "fx-secret-token"}, clear=False):
                result = Resolver(self.options).resolve("https://fake.example/f/abc")
            self.assertEqual(result.state, ResolveState.READY)
            self.assertEqual(result.kind, ContentKind.FILE)
            self.assertEqual(result.provider_name, "Fake Extension")
            self.assertEqual(result.host, "fake.example")
            self.assertEqual(result.filename, "ext-demo.bin")
            self.assertEqual(result.size_bytes, len(FILE_BODY))
            self.assertEqual(result.content_type, "application/octet-stream")
            self.assertEqual(result.final_url, self.base + "/file.bin")
            self.assertTrue(any("Fake metadata" in note for note in result.notes))
            meta = [item for item in self.server.requests if item["path"] == "/meta"]  # type: ignore[attr-defined]
            self.assertEqual(len(meta), 1)
            self.assertEqual(meta[0]["headers"].get("authorization"), "Bearer fx-secret-token")
            self.assertEqual(meta[0]["query"].get("id"), ["abc"])
            downloads = [item for item in self.server.requests if item["path"] == "/file.bin"]  # type: ignore[attr-defined]
            self.assertEqual(len(downloads), 1)
            self.assertNotIn("authorization", downloads[0]["headers"])
            self.assertNotIn("fx-secret-token", " ".join([result.final_url, result.message, result.hint or "", " ".join(result.notes)]))
        finally:
            unregister_provider("fake_ext")

    def test_extension_browser_fallback_keeps_metadata_when_direct_is_unavailable(self) -> None:
        provider = FakeExtensionProvider(self.base)
        register_provider(provider)
        try:
            with mock.patch.dict(os.environ, {"FAKE_EXT_TOKEN": "fx-secret-token"}, clear=False):
                result = Resolver(self.options).resolve("https://fake.example/f/fallback")
            self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
            self.assertEqual(result.filename, "ext-demo.bin")
            self.assertEqual(result.size_bytes, len(FILE_BODY))
            self.assertEqual(result.message, "Fake Extension needs the browser.")
            self.assertEqual(result.hint, "Select Open in browser for the fake file.")
            self.assertEqual(self.server.requests[-1]["path"], "/meta")  # type: ignore[attr-defined]
        finally:
            unregister_provider("fake_ext")

    def test_extension_provider_error_codes_and_safe_internal_error(self) -> None:
        provider = FakeExtensionProvider(self.base)
        register_provider(provider)
        try:
            with mock.patch.dict(os.environ, {"FAKE_EXT_TOKEN": "fx-secret-token"}, clear=False):
                with self.assertRaises(ResolverError) as missing:
                    Resolver(self.options).resolve("https://fake.example/f/missing")
                self.assertEqual(missing.exception.code, "provider_not_found")
                self.assertEqual(getattr(missing.exception, "kind", None), "not_found")

            with mock.patch.dict(os.environ, {"FAKE_EXT_TOKEN": "wrong-token"}, clear=False):
                with self.assertRaises(ResolverError) as denied:
                    Resolver(self.options).resolve("https://fake.example/f/abc")
                self.assertEqual(denied.exception.code, "provider_auth")
                self.assertNotIn("wrong-token", denied.exception.message)
        finally:
            unregister_provider("fake_ext")

    def test_registration_rejects_bad_credentials_and_duplicate_provider(self) -> None:
        provider = FakeExtensionProvider(self.base)
        register_provider(provider)
        try:
            with self.assertRaises(ProviderRegistrationError):
                register_provider(FakeExtensionProvider(self.base))
            self.assertFalse(unregister_provider("not_registered"))
        finally:
            self.assertTrue(unregister_provider("fake_ext"))

        class Unprefixed(ExtensionProvider):
            id = "fake_ext"
            name = "Unprefixed Fake"
            hosts = ("fake.example",)

            def parse_link(self, url):
                return LinkInfo()

            def credentials(self):
                return (CredentialSpec("GOOGLE_DRIVE_API_KEY", transport="bearer", allowed_hosts=("www.googleapis.com",)),)

        with self.assertRaises(ProviderRegistrationError) as unprefixed:
            validate_provider_contract(Unprefixed(), existing=())
        self.assertIn("must start with FAKE_EXT_", str(unprefixed.exception))

        class Reserved(ExtensionProvider):
            id = "filekeeper"
            name = "Reserved Test"
            hosts = ("filekeeper.net",)

            def parse_link(self, url):
                return LinkInfo()

            def credentials(self):
                return (CredentialSpec("FILEKEEPER_API_KEY", allowed_hosts=("filekeeper.net",)),)

        with self.assertRaises(ProviderRegistrationError) as reserved:
            validate_provider_contract(Reserved(), existing=())
        self.assertIn("is reserved", str(reserved.exception))

        class OtherOwner:
            id = "other"
            name = "Other"
            credential_env_names = staticmethod(lambda: ("FAKE_EXT_TOKEN",))

        with self.assertRaises(ProviderRegistrationError) as owned:
            validate_provider_contract(FakeExtensionProvider(self.base), existing=(OtherOwner(),))
        self.assertIn("owned by another provider", str(owned.exception))

        class NoHosts(ExtensionProvider):
            id = "fake_ext"
            name = "No Hosts"
            hosts = ()

            def parse_link(self, url):
                return LinkInfo()

        with self.assertRaises(ProviderRegistrationError):
            validate_provider_contract(NoHosts(), existing=())

        class UncoveredHost(ExtensionProvider):
            id = "fake_ext"
            name = "Uncovered Host"
            hosts = ("fake.example", "other.example")
            host_matcher = HostMatcher(exact=("fake.example",))

            def parse_link(self, url):
                return LinkInfo()

        with self.assertRaises(ProviderRegistrationError) as uncovered:
            validate_provider_contract(UncoveredHost(), existing=())
        self.assertIn("does not cover declared host", str(uncovered.exception))

    def test_child_environment_removes_registered_extension_credentials(self) -> None:
        provider = FakeExtensionProvider(self.base)
        register_provider(provider)
        try:
            cleaned = clean_child_environment(
                {
                    "FAKE_EXT_TOKEN": "secret-value",
                    "fake_ext_token": "lower-secret",
                    "FILEKEEPER_API_KEY": "reserved-secret",
                    "KEEP_ME": "yes",
                }
            )
            self.assertEqual(cleaned, {"KEEP_ME": "yes"})
        finally:
            unregister_provider("fake_ext")


class CredentialIsolationTests(ExtensionTestBase):
    def test_undeclared_credential_is_denied(self) -> None:
        class Undeclared(ExtensionProvider):
            id = "undeclared_ext"
            name = "Undeclared Extension"
            hosts = ("undeclared.example",)
            host_matcher = HostMatcher(exact=("undeclared.example",))

            def parse_link(self, url):
                return LinkInfo(kind="file", identifier="1")

            def resolve(self, ctx):
                ctx.credential("GOOGLE_DRIVE_API_KEY")
                return ctx.make_result(state=ResolveState.NEEDS_ACTION, message="unreachable")

        with mock.patch.dict(os.environ, {"GOOGLE_DRIVE_API_KEY": "should-not-be-read"}, clear=False):
            with self.assertRaises(ResolverError) as caught:
                self.resolve_with(Undeclared(), "https://undeclared.example/f/1")
        self.assertEqual(caught.exception.code, "provider_credential_denied")
        self.assertNotIn("should-not-be-read", caught.exception.message)

    def test_api_host_allowlist_blocks_before_any_request(self) -> None:
        class NoApiHosts(ExtensionProvider):
            id = "noapi_ext"
            name = "No API Hosts"
            hosts = ("noapi.example",)
            host_matcher = HostMatcher(exact=("noapi.example",))

            def __init__(self, target: str) -> None:
                self.target = target

            def parse_link(self, url):
                return LinkInfo(kind="file", identifier="1")

            def resolve(self, ctx):
                ctx.api_request("GET", self.target)
                return ctx.make_result(state=ResolveState.NEEDS_ACTION, message="unreachable")

        with mock.patch("vikingfile_resolver.providers.base.api_request", side_effect=AssertionError("request sent")):
            for target in ("https://example.com/api", "http://example.com/api"):
                with self.subTest(target=target):
                    with self.assertRaises(ResolverError) as caught:
                        self.resolve_with(NoApiHosts(target), "https://noapi.example/f/1")
                    self.assertEqual(caught.exception.code, "provider_host_denied")

        class HttpApi(ExtensionProvider):
            id = "httpapi_ext"
            name = "HTTP API Extension"
            hosts = ("httpapi.example",)
            host_matcher = HostMatcher(exact=("httpapi.example",))

            def parse_link(self, url):
                return LinkInfo(kind="file", identifier="1")

            def allowed_api_hosts(self):
                return ("example.com",)

            def resolve(self, ctx):
                ctx.api_request("GET", "http://example.com/api")
                return ctx.make_result(state=ResolveState.NEEDS_ACTION, message="unreachable")

        with mock.patch("vikingfile_resolver.providers.base.api_request", side_effect=AssertionError("request sent")):
            with self.assertRaises(ResolverError) as caught:
                self.resolve_with(HttpApi(), "https://httpapi.example/f/1")
        self.assertEqual(caught.exception.code, "provider_host_denied")
        self.assertIn("HTTPS", caught.exception.message)

    def test_context_has_no_public_resolver_or_options(self) -> None:
        provider = FileKeeperProvider()
        url = "https://filekeeper.net/abc123"
        ctx = ProviderContext(
            _resolver=Resolver(self.options),
            provider=provider,
            input_url=url,
            input_host="filekeeper.net",
            detection=provider.detect(url),
        )
        self.assertFalse(hasattr(ctx, "resolver"))
        self.assertFalse(hasattr(ctx, "options"))
        self.assertEqual(ctx.secret_values(), ())


class OutputValidationTests(ExtensionTestBase):
    class ResultProvider(ExtensionProvider):
        id = "result_test"
        name = "Result Test"
        hosts = ("result.example",)
        host_matcher = HostMatcher(exact=("result.example",))
        capabilities = ProviderCapabilities(link_detection=True, metadata=False, direct_download=False, browser_fallback=True)

        def __init__(self, mode: str) -> None:
            self.mode = mode

        def parse_link(self, url):
            return LinkInfo(kind="file", identifier="1")

        def credentials(self):
            return (CredentialSpec("RESULT_TEST_TOKEN", required=False, transport="header", allowed_hosts=("result.example",)),)

        def resolve(self, ctx):
            token = ""
            if self.mode.startswith("secret_"):
                token = ctx.credential("RESULT_TEST_TOKEN") or ""
            if self.mode == "bad_type":
                return {"not": "a result"}
            if self.mode == "bad_url":
                return ctx.make_result(state=ResolveState.NEEDS_ACTION, message="x", final_url="javascript:alert(1)")
            if self.mode == "bad_name":
                return ctx.make_result(state=ResolveState.NEEDS_ACTION, message="x", filename="bad/name.bin")
            if self.mode == "bad_provider":
                result = ctx.make_result(state=ResolveState.NEEDS_ACTION, message="x")
                result.provider_name = "Someone Else"
                return result
            if self.mode == "bad_status":
                return ctx.make_result(state=ResolveState.NEEDS_ACTION, message="x", status=1000)
            if self.mode == "bad_redirect":
                result = ctx.make_result(state=ResolveState.NEEDS_ACTION, message="x")
                result.redirects = [{"status": 302, "from_url": "https://result.example/a", "to_url": "https://result.example/b"}]  # type: ignore[list-item]
                return result
            if self.mode == "bad_expiry":
                result = ctx.make_result(state=ResolveState.NEEDS_ACTION, message="x")
                result.signed_expiry = "tomorrow"  # type: ignore[assignment]
                return result
            if self.mode == "bad_input":
                result = ctx.make_result(state=ResolveState.NEEDS_ACTION, message="x")
                result.input_url = "https://other.example/f/1"
                return result
            if self.mode == "secret_leak":
                return ctx.make_result(state=ResolveState.NEEDS_ACTION, message=f"token leaked: {token}")
            if self.mode == "secret_reason":
                result = ctx.make_result(state=ResolveState.NEEDS_ACTION, message="ok")
                result.reason = token
                return result
            if self.mode == "secret_size_display":
                result = ctx.make_result(state=ResolveState.NEEDS_ACTION, message="ok")
                result.size_display = token
                return result
            if self.mode == "secret_content_type":
                result = ctx.make_result(state=ResolveState.NEEDS_ACTION, message="ok")
                result.content_type = token
                return result
            if self.mode == "secret_redirect":
                result = ctx.make_result(state=ResolveState.NEEDS_ACTION, message="ok")
                result.redirects = [RedirectHop(302, "https://result.example/a", f"https://result.example/b?token={token}")]
                return result
            if self.mode == "secret_error":
                raise self.error("error", f"failed with {token}", hint=f"hint {token}")
            if self.mode == "boom":
                raise RuntimeError("raw internal detail")
            if self.mode == "provider_error":
                raise self.error("not_found", "Result file was not found.")
            return ctx.make_result(state=ResolveState.NEEDS_ACTION, message="ok")

    def test_bad_extension_results_are_blocked_with_provider_bad_output(self) -> None:
        cases = (
            "bad_type",
            "bad_url",
            "bad_name",
            "bad_provider",
            "bad_status",
            "bad_redirect",
            "bad_expiry",
            "bad_input",
            "secret_leak",
            "secret_reason",
            "secret_size_display",
            "secret_content_type",
            "secret_redirect",
        )
        env = {"RESULT_TEST_TOKEN": "secret-result-token"}
        for mode in cases:
            with self.subTest(mode=mode):
                with self.assertRaises(ResolverError) as caught:
                    self.resolve_with(self.ResultProvider(mode), "https://result.example/f/1", env=env)
                self.assertEqual(caught.exception.code, "provider_bad_output")
                self.assertNotIn("secret-result-token", caught.exception.message)

    def test_short_credential_is_blocked_and_provider_error_is_redacted(self) -> None:
        with self.assertRaises(ResolverError) as short_leak:
            self.resolve_with(
                self.ResultProvider("secret_leak"),
                "https://result.example/f/1",
                env={"RESULT_TEST_TOKEN": "tok"},
            )
        self.assertEqual(short_leak.exception.code, "provider_bad_output")
        self.assertNotIn("tok", short_leak.exception.message)

        env = {"RESULT_TEST_TOKEN": "secret-result-token"}
        with self.assertRaises(ResolverError) as redacted:
            self.resolve_with(self.ResultProvider("secret_error"), "https://result.example/f/1", env=env)
        self.assertEqual(redacted.exception.code, "provider_error")
        self.assertIn("[redacted]", redacted.exception.message)
        self.assertIn("[redacted]", redacted.exception.hint or "")
        self.assertNotIn("secret-result-token", redacted.exception.message)
        self.assertNotIn("secret-result-token", redacted.exception.hint or "")

    def test_invalid_extension_metadata_is_blocked(self) -> None:
        class MetadataProvider(ExtensionProvider):
            id = "meta_ext"
            name = "Metadata Extension"
            hosts = ("meta.example",)
            host_matcher = HostMatcher(exact=("meta.example",))
            capabilities = ProviderCapabilities(link_detection=True, metadata=True, direct_download=False, browser_fallback=True)

            def parse_link(self, url):
                return LinkInfo(kind="file", identifier="1")

            def fetch_metadata(self, ctx, link):
                return FileMetadata(filename="bad/name.bin")

        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(MetadataProvider(), "https://meta.example/f/1")
        self.assertEqual(caught.exception.code, "provider_bad_output")

    def test_unexpected_exception_becomes_safe_provider_error(self) -> None:
        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(self.ResultProvider("boom"), "https://result.example/f/1")
        self.assertEqual(caught.exception.code, "provider_error")
        self.assertEqual(caught.exception.message, "Result Test failed with an internal error.")
        self.assertNotIn("raw internal detail", caught.exception.message)
        self.assertNotIn("raw internal detail", caught.exception.hint or "")

    def test_provider_error_keeps_code_and_default_hint(self) -> None:
        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(self.ResultProvider("provider_error"), "https://result.example/f/1")
        self.assertEqual(caught.exception.code, "provider_not_found")
        self.assertEqual(caught.exception.message, "Result file was not found.")
        self.assertTrue(caught.exception.hint)

        error = provider_error("rate_limit", "Slow down.", provider="Test")
        self.assertEqual(error.code, "rate_limited")
        self.assertEqual(error.kind, "rate_limit")
        self.assertIsInstance(error, ResolverError)
        with self.assertRaises(ValueError):
            ProviderError("bad", kind="unknown_kind")

    def test_bad_detection_is_blocked(self) -> None:
        class WrongDetectionProvider(Provider):
            id = "baddetect"
            name = "Bad Detection"
            hosts = ("bad.example",)

            def detect(self, url):
                return DetectedLink(provider_id="other", url=url, host=host_from_url(url), kind="file")

            def resolve(self, ctx):
                return ctx.make_result(state=ResolveState.NEEDS_ACTION, message="unreachable")

        with self.assertRaises(ResolverError) as caught:
            self.resolve_with(WrongDetectionProvider(), "https://bad.example/f/1")
        self.assertEqual(caught.exception.code, "provider_bad_output")

        class CrashingDetectionProvider(Provider):
            id = "crashdetect"
            name = "Crash Detection"
            hosts = ("crash.example",)

            def detect(self, url):
                raise RuntimeError("detector crash detail")

            def resolve(self, ctx):
                return ctx.make_result(state=ResolveState.NEEDS_ACTION, message="unreachable")

        with self.assertRaises(ResolverError) as crashed:
            self.resolve_with(CrashingDetectionProvider(), "https://crash.example/f/1")
        self.assertEqual(crashed.exception.code, "provider_bad_output")
        self.assertEqual(crashed.exception.message, "Crash Detection could not read this link.")
        self.assertNotIn("detector crash detail", crashed.exception.message)

        class BadMatchProvider(Provider):
            id = "badmatch"
            name = "Bad Match"
            hosts = ("badmatch.example",)

            def matches(self, url):
                raise RuntimeError("matcher crash detail")

            def resolve(self, ctx):
                return ctx.make_result(state=ResolveState.NEEDS_ACTION, message="unreachable")

        with self.assertRaises(ResolverError) as bad_match:
            self.resolve_with(BadMatchProvider(), "https://badmatch.example/f/1")
        self.assertEqual(bad_match.exception.code, "provider_bad_output")
        self.assertEqual(bad_match.exception.message, "A provider could not check this link.")
        self.assertNotIn("matcher crash detail", bad_match.exception.message)


class PhaseOneRegressionTests(ExtensionTestBase):
    def test_filekeeper_never_calls_api_and_uses_corrected_wording(self) -> None:
        provider = FileKeeperProvider()
        with mock.patch("vikingfile_resolver.providers.base.api_request", side_effect=AssertionError("FileKeeper API called")):
            result = self.resolve_with(
                provider,
                "http://filekeeper.net/abc123/File.pdf",
                env={"FILEKEEPER_API_KEY": "fk-test-key"},
            )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.final_url, "https://filekeeper.net/abc123/File.pdf")
        notes = " ".join(result.notes)
        self.assertIn("direct_link", notes)
        self.assertIn("key query parameter", notes)
        self.assertIn("not verified", notes)
        self.assertIn("does not redirect", notes)
        self.assertNotIn("account-scoped", notes)
        self.assertNotIn("own files", notes)
        self.assertNotIn("short-lived", notes)
        self.assertNotIn("fk-test-key", " ".join([result.message, result.hint or "", notes]))
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]

    def test_datanodes_only_calls_file_info_with_key_and_uses_corrected_wording(self) -> None:
        provider = DataNodesProvider(web_base=self.base + "/datanodes", api_base=self.base + "/datanodes/api")
        result = self.resolve_with(
            provider,
            "https://datanodes.to/abc123",
            env={"DATANODES_API_KEY": "dn-test-key"},
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(result.filename, "dn-demo.bin")
        paths = [item["path"] for item in self.server.requests]  # type: ignore[attr-defined]
        self.assertEqual(paths, ["/datanodes/api/file/info"])
        self.assertNotIn("/datanodes/api/file/direct_link", paths)
        self.assertNotIn("/datanodes/api/files/check", paths)
        request = self.server.requests[0]  # type: ignore[attr-defined]
        self.assertEqual(request["query"].get("key"), ["dn-test-key"])
        combined = " ".join([result.message, result.hint or "", " ".join(result.notes)])
        self.assertIn("signed-out", combined)
        self.assertIn("file-check", combined)
        self.assertIn("not call", result.hint or "")
        self.assertNotIn("own files", combined)
        self.assertNotIn("dn-test-key", combined)

        self.server.requests.clear()  # type: ignore[attr-defined]
        no_key = self.resolve_with(DataNodesProvider(web_base=self.base + "/datanodes", api_base=self.base + "/datanodes/api"), "https://datanodes.to/abc123")
        self.assertEqual(no_key.state, ResolveState.NEEDS_ACTION)
        self.assertEqual(self.server.requests, [])  # type: ignore[attr-defined]

    def test_datanodes_never_calls_direct_link_or_check_even_for_api_error(self) -> None:
        provider = DataNodesProvider(web_base=self.base + "/datanodes", api_base=self.base + "/datanodes/api")
        result = self.resolve_with(
            provider,
            "https://datanodes.to/abc123",
            env={"DATANODES_API_KEY": "wrong-key"},
        )
        self.assertEqual(result.state, ResolveState.NEEDS_ACTION)
        paths = [item["path"] for item in self.server.requests]  # type: ignore[attr-defined]
        self.assertEqual(paths, ["/datanodes/api/file/info"])
        self.assertIn("did not accept", result.message)


if __name__ == "__main__":
    unittest.main()
