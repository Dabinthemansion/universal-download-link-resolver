"""Tests for shared folder listings, contract checks and queue helpers."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from vikingfile_resolver.folders import (
    MAX_FOLDER_DEPTH,
    MAX_FOLDER_FILES,
    MAX_FOLDER_PAGES,
    MAX_FOLDER_VISITS,
    FolderApi,
    FolderWalk,
    add_folder_to_queue,
    clean_relative_path,
    folder_api_failure,
    folder_batch_links,
    folder_entry_result,
    folder_json,
    folder_listing_text,
    folder_queue_entries,
    walk_folder_pages,
)
from vikingfile_resolver.models import (
    ContentKind,
    FolderEntry,
    FolderListing,
    ResolveResult,
    ResolveState,
    ResolverError,
)
from vikingfile_resolver.providers import ProviderError
from vikingfile_resolver.providers.base import Provider
from vikingfile_resolver.providers.contract import (
    validate_folder_listing,
    validate_provider_result,
)


class _StubProvider(Provider):
    id = "stub"
    name = "Stub Host"
    hosts = ("stub.example",)

    def resolve(self, ctx):  # pragma: no cover - contract tests only
        return ctx.make_result(state=ResolveState.FAILED, message="unused")


def _folder_result(listing: FolderListing | None) -> ResolveResult:
    return ResolveResult(
        input_url="https://stub.example/folder/abc",
        final_url="https://stub.example/folder/abc",
        status=200,
        reason="API check",
        kind=ContentKind.FOLDER,
        state=ResolveState.READY,
        filename=listing.name if listing is not None else None,
        provider_name="Stub Host",
        host="stub.example",
        notes=list(listing.notes) if listing is not None else [],
        folder=listing,
    )


def _listing() -> FolderListing:
    return FolderListing(
        name="Shared Folder",
        entries=(
            FolderEntry(name="one.bin", url="https://stub.example/u/one", size_bytes=10),
            FolderEntry(
                name="two.bin",
                url="https://stub.example/u/two",
                size_bytes=20,
                path="Sub",
            ),
            FolderEntry(
                name="three.bin",
                url="https://cdn.example/temp/three?tempauth=1",
                size_bytes=30,
                direct=True,
            ),
        ),
    )


class FolderModelTests(unittest.TestCase):
    def test_listing_counts_and_totals(self) -> None:
        listing = _listing()
        self.assertEqual(listing.file_count, 3)
        self.assertEqual(listing.addable_count, 3)
        self.assertEqual(listing.total_bytes, 60)
        self.assertEqual(listing.entries[1].display_path, "Sub/two.bin")
        self.assertEqual(listing.entries[0].display_path, "one.bin")

        empty = FolderListing(name="Empty")
        self.assertEqual(empty.file_count, 0)
        self.assertIsNone(empty.total_bytes)
        self.assertEqual(empty.addable_count, 0)

        unknown = FolderListing(
            name="Unknown",
            entries=(FolderEntry(name="a.bin", size_bytes=5), FolderEntry(name="b.bin")),
        )
        self.assertIsNone(unknown.total_bytes)
        self.assertEqual(unknown.addable_count, 0)

    def test_folder_result_status_and_actions(self) -> None:
        result = _folder_result(_listing())
        self.assertEqual(result.download_status, "Folder - 3 files")
        self.assertFalse(result.can_open_fdm)
        self.assertTrue(result.can_copy)
        single = _folder_result(
            FolderListing(name="One", entries=(FolderEntry(name="a.bin"),))
        )
        self.assertEqual(single.download_status, "Folder - 1 file")
        empty = _folder_result(FolderListing(name="Empty"))
        self.assertEqual(empty.download_status, "Folder - 0 files")

    def test_clean_relative_path(self) -> None:
        self.assertEqual(clean_relative_path("/Sub/Deep/"), "Sub/Deep")
        self.assertEqual(clean_relative_path("..\\evil\\..\\ok"), "evil/ok")
        self.assertEqual(clean_relative_path("a\x00b/c\x7fd"), "ab/cd")
        self.assertEqual(clean_relative_path(None), "")
        self.assertEqual(clean_relative_path("./."), "")
        self.assertNotIn("..", clean_relative_path("../../x"))

    def test_listing_text_and_links(self) -> None:
        listing = _listing()
        text = folder_listing_text(listing)
        self.assertIn("one.bin", text)
        self.assertIn("Sub/two.bin", text)
        self.assertIn("three.bin  ·  30 bytes", text)
        self.assertEqual(
            folder_batch_links(listing),
            ["https://stub.example/u/one", "https://stub.example/u/two"],
        )
        self.assertEqual(len(folder_queue_entries(listing)), 3)
        empty_text = folder_listing_text(FolderListing(name="Empty"))
        self.assertIn("no files", empty_text)

        truncated = FolderListing(
            name="Big",
            entries=(FolderEntry(name="a.bin", size_bytes=1),),
            skipped=2,
            truncated=True,
        )
        text = folder_listing_text(truncated)
        self.assertIn("stopped after 1 files", text)
        self.assertIn("2 skipped item(s)", text)

        dropbox_style = FolderListing(
            name="Dropbox folder",
            entries=(FolderEntry(name="only.bin", size_bytes=3),),
        )
        self.assertEqual(folder_batch_links(dropbox_style), [])
        self.assertEqual(folder_queue_entries(dropbox_style), [])

    def test_entry_result_is_a_ready_file(self) -> None:
        listing = _listing()
        entry = listing.entries[2]
        result = folder_entry_result(listing, entry, provider_name="Stub Host")
        self.assertIsInstance(result, ResolveResult)
        self.assertEqual(result.state, ResolveState.READY)
        self.assertEqual(result.kind, ContentKind.FILE)
        self.assertTrue(result.can_open_fdm)
        self.assertEqual(result.final_url, entry.url)
        self.assertEqual(result.input_url, entry.url)
        self.assertEqual(result.filename, "three.bin")
        self.assertEqual(result.size_bytes, 30)
        self.assertEqual(result.provider_name, "Stub Host")
        self.assertEqual(result.host, "cdn.example")
        self.assertTrue(result.notes)


class _FakeReport:
    def __init__(self, added: int, skipped: int = 0, flagged: int = 0) -> None:
        self.added = [object() for _ in range(added)]
        self.skipped_count = skipped
        self.flagged_count = flagged


class _QueueFull(Exception):
    code = "queue_full"
    hint = "Remove some downloads first."

    def __init__(self, message: str = "The queue is full (100 downloads).") -> None:
        super().__init__(message)
        self.message = message


class _Duplicate(Exception):
    code = "duplicate"
    hint = ""

    def __init__(self, message: str = "This link is already in the queue.") -> None:
        super().__init__(message)
        self.message = message


class _FakeEngine:
    def __init__(
        self,
        *,
        link_added: int = 2,
        link_skipped: int = 0,
        link_error: Exception | None = None,
        resolved_errors: dict[str, Exception] | None = None,
    ) -> None:
        self.link_added = link_added
        self.link_skipped = link_skipped
        self.link_error = link_error
        self.resolved_errors = resolved_errors or {}
        self.link_calls: list[tuple[list[str], str | None, str]] = []
        self.resolved_calls: list[ResolveResult] = []

    def add_links_with_report(self, urls, *, manager_id=None, priority="Normal"):
        self.link_calls.append((list(urls), manager_id, priority))
        if self.link_error is not None:
            raise self.link_error
        return _FakeReport(self.link_added, self.link_skipped)

    def add_resolved(self, result, *, manager_id=None, priority="Normal"):
        self.resolved_calls.append(result)
        error = self.resolved_errors.get(result.filename or "")
        if error is not None:
            raise error
        return result


class AddFolderToQueueTests(unittest.TestCase):
    def test_share_links_use_link_add_and_direct_entries_use_resolved(self) -> None:
        engine = _FakeEngine(link_added=2, link_skipped=1)
        report = add_folder_to_queue(
            engine,
            _listing(),
            manager_id="aria2",
            priority="High",
            provider_name="Stub Host",
        )
        self.assertEqual(len(engine.link_calls), 1)
        urls, manager_id, priority = engine.link_calls[0]
        self.assertEqual(
            urls, ["https://stub.example/u/one", "https://stub.example/u/two"]
        )
        self.assertEqual(manager_id, "aria2")
        self.assertEqual(priority, "High")
        self.assertEqual(len(engine.resolved_calls), 1)
        resolved = engine.resolved_calls[0]
        self.assertEqual(resolved.kind, ContentKind.FILE)
        self.assertEqual(resolved.final_url, "https://cdn.example/temp/three?tempauth=1")
        self.assertEqual(resolved.filename, "three.bin")
        self.assertEqual(resolved.provider_name, "Stub Host")
        self.assertEqual(report.added, 3)
        self.assertEqual(report.total, 3)
        self.assertEqual(report.skipped, 1)
        self.assertIn("Added 3 of 3 file(s) to the queue.", report.message)
        self.assertIn("1 duplicate(s) skipped.", report.message)
        self.assertIn("Open Download Queue", report.message)

    def test_duplicate_and_failed_direct_entries_are_reported(self) -> None:
        engine = _FakeEngine(
            link_added=0,
            link_skipped=0,
            resolved_errors={
                "three.bin": _Duplicate("dup"),
            },
        )
        report = add_folder_to_queue(engine, _listing())
        self.assertEqual(report.total, 3)
        self.assertEqual(report.added, 0)
        self.assertEqual(report.skipped, 1)
        self.assertIn("Added 0 of 3 file(s) to the queue.", report.message)
        self.assertIn("1 duplicate(s) skipped.", report.message)

        full = _FakeEngine(
            link_added=0,
            link_skipped=0,
            link_error=_QueueFull(),
            resolved_errors={"three.bin": _QueueFull()},
        )
        report = add_folder_to_queue(full, _listing())
        self.assertEqual(report.added, 0)
        self.assertEqual(report.total, 3)
        self.assertEqual(len(report.problems), 2)
        self.assertIn("No files were added.", report.message)
        self.assertIn("queue is full", report.message)

        partial = _FakeEngine(
            link_added=2,
            resolved_errors={"three.bin": _QueueFull()},
        )
        report = add_folder_to_queue(partial, _listing())
        self.assertEqual(report.added, 2)
        self.assertEqual(len(report.problems), 1)
        self.assertIn("1 file(s) could not be added", report.message)

    def test_nothing_addable(self) -> None:
        listing = FolderListing(
            name="Dropbox folder",
            entries=(FolderEntry(name="only.bin", size_bytes=3),),
        )
        engine = _FakeEngine()
        report = add_folder_to_queue(engine, listing)
        self.assertEqual(engine.link_calls, [])
        self.assertEqual(engine.resolved_calls, [])
        self.assertEqual(report.total, 0)
        self.assertEqual(report.added, 0)
        self.assertIn("no files that can be added", report.message)


class FolderContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.provider = _StubProvider()

    def test_valid_folder_result_passes(self) -> None:
        result = _folder_result(_listing())
        checked = validate_provider_result(
            result,
            self.provider,
            expected_input_url=result.input_url,
            input_host="stub.example",
        )
        self.assertIs(checked.folder, result.folder)

    def test_invalid_folder_entries_are_rejected(self) -> None:
        bad_cases = [
            FolderEntry(name="../escape.bin", url="https://stub.example/u/x"),
            FolderEntry(name="ok.bin", url="javascript:alert(1)"),
            FolderEntry(name="ok.bin", url="https://user:pass@stub.example/u/x"),
            FolderEntry(name="ok.bin", size_bytes=-1),
            FolderEntry(name="ok.bin", size_bytes=True),
            FolderEntry(name="ok.bin", content_type="bad\x00type"),
            FolderEntry(name="ok.bin", path="bad\x01path"),
            FolderEntry(name="ok.bin", direct="yes"),
            "not an entry",
        ]
        for entry in bad_cases:
            folder = FolderListing(name="Bad", entries=(entry,))
            with self.assertRaises(ProviderError) as caught:
                validate_folder_listing(folder, provider=self.provider)
            self.assertEqual(caught.exception.kind, "contract")

        with self.assertRaises(ProviderError):
            validate_folder_listing(FolderListing(name=""), provider=self.provider)
        with self.assertRaises(ProviderError):
            validate_folder_listing("nope", provider=self.provider)
        with self.assertRaises(ProviderError):
            validate_folder_listing(
                FolderListing(name="Bad", truncated="yes"), provider=self.provider
            )
        too_many = tuple(
            FolderEntry(name=f"f{i}.bin") for i in range(1001)
        )
        with self.assertRaises(ProviderError):
            validate_folder_listing(FolderListing(name="Many", entries=too_many), provider=self.provider)

    def test_credential_in_folder_listing_is_blocked(self) -> None:
        secret = "super-secret-token-value"
        folder = FolderListing(
            name="Leak",
            entries=(
                FolderEntry(
                    name="leak.bin",
                    url=f"https://stub.example/u/leak?token={secret}",
                ),
            ),
        )
        result = _folder_result(folder)
        with self.assertRaises(ProviderError) as caught:
            validate_provider_result(result, self.provider, secrets=(secret,))
        self.assertEqual(caught.exception.kind, "contract")

        notes_folder = FolderListing(name="Leak", notes=(f"token {secret}",))
        with self.assertRaises(ProviderError):
            validate_provider_result(
                _folder_result(notes_folder), self.provider, secrets=(secret,)
            )

    def test_listing_limit_matches_contract(self) -> None:
        self.assertGreater(MAX_FOLDER_FILES, 0)
        self.assertLessEqual(MAX_FOLDER_FILES, 1000)


class _Reply:
    """Stand-in for an API response with a JSON body."""

    def __init__(
        self, status: int, payload: object = None, *, readable: bool = True
    ) -> None:
        self.status = status
        self.body = b"{}" if payload is not None or not readable else b""
        self._payload = payload
        self._readable = readable

    def json(self) -> object:
        if not self._readable:
            raise ResolverError(
                "The provider returned a reply that could not be read.",
                hint="Try again in a moment. The provider API may have changed.",
                code="provider_bad_reply",
            )
        return self._payload


_TEST_API = FolderApi(
    service="Stub Host",
    api_name="Stub API",
    not_found_hint="Check the link.",
)


class FolderApiReplyTests(unittest.TestCase):
    def test_json_decode_rules(self) -> None:
        self.assertIsNone(folder_json(_Reply(200)))
        payload = {"items": []}
        self.assertIs(folder_json(_Reply(200, payload)), payload)
        self.assertIsNone(folder_json(_Reply(502, readable=False)))
        with self.assertRaises(ResolverError) as caught:
            folder_json(_Reply(200, readable=False))
        self.assertEqual(caught.exception.code, "provider_bad_reply")
        with self.assertRaises(ResolverError) as caught:
            folder_json(_Reply(502, readable=False), ignore_failed_body=False)
        self.assertEqual(caught.exception.code, "provider_bad_reply")

    def test_status_mapping_text_and_codes(self) -> None:
        self.assertIsNone(folder_api_failure(_Reply(200, {}), {}, _TEST_API))

        with self.assertRaises(ResolverError) as caught:
            folder_api_failure(_Reply(200, []), [], _TEST_API)
        self.assertEqual(
            caught.exception.message, "Stub Host returned an unexpected folder reply."
        )
        self.assertEqual(
            caught.exception.hint,
            "Try again in a moment. The Stub API may have changed.",
        )
        self.assertEqual(caught.exception.code, "provider_bad_reply")

        cases = [
            (
                404,
                "Stub Host says this folder was not found.",
                "Check the link.",
                "provider_not_found",
            ),
            (
                429,
                "Stub Host is limiting requests right now.",
                "Wait a minute, then try again.",
                "rate_limited",
            ),
            (
                500,
                "Stub Host returned a server error (HTTP 500).",
                "Try again in a moment.",
                "provider_error",
            ),
            (
                418,
                "Stub Host returned an API error (HTTP 418).",
                "Try again later. If it keeps failing, open the link in your browser.",
                "provider_error",
            ),
        ]
        for status, message, hint, code in cases:
            with self.subTest(status=status):
                with self.assertRaises(ResolverError) as caught:
                    folder_api_failure(_Reply(status), None, _TEST_API)
                self.assertEqual(caught.exception.message, message)
                self.assertEqual(caught.exception.hint, hint)
                self.assertEqual(caught.exception.code, code)

        expected = ResolveResult(
            input_url="https://stub.example/folder/abc",
            final_url="https://stub.example/folder/abc",
            status=401,
            state=ResolveState.NEEDS_ACTION,
            message="Sign in again.",
        )
        seen: list[int] = []

        def auth(status: int) -> ResolveResult | None:
            seen.append(status)
            return expected if status == 401 else None

        self.assertIs(
            folder_api_failure(_Reply(401), None, _TEST_API, auth=auth), expected
        )
        with self.assertRaises(ResolverError) as caught:
            folder_api_failure(_Reply(403), None, _TEST_API, auth=auth)
        self.assertEqual(seen, [401, 403])
        self.assertEqual(caught.exception.code, "provider_error")


def _read_walk_item(item: object, node: object, walk: FolderWalk) -> bool:
    if not isinstance(item, dict):
        walk.skip()
        return False
    kind = item.get("kind")
    if kind == "folder":
        walk.add_folder(item["id"], clean_relative_path(f"{walk.path}/{item['name']}"))
        return False
    if kind != "file":
        walk.skip()
        return False
    entry = FolderEntry(
        name=str(item["name"]),
        url=f"https://stub.example/u/{item['id']}",
        path=walk.path,
    )
    if not walk.add_file(entry):
        return True
    return False


def _run_walk(pages_by_node, *, auth=None, node_key=None):
    calls: list[tuple[object, object]] = []

    def fetch_page(node: object, cursor: str | None) -> object:
        calls.append((node, cursor))
        page = pages_by_node[str(node)][0 if cursor is None else int(cursor)]
        if isinstance(page, _Reply):
            return page
        return _Reply(200, page)

    def next_cursor(page: dict) -> str | None:
        token = page.get("next")
        return token if isinstance(token, str) and token else None

    walk = FolderWalk()
    failure = walk_folder_pages(
        walk,
        api=_TEST_API,
        items_key="items",
        root="root",
        fetch_page=fetch_page,
        node_key=node_key or (lambda node: str(node)),
        read_item=_read_walk_item,
        next_cursor=next_cursor,
        auth=auth,
    )
    return walk, failure, calls


class FolderWalkTests(unittest.TestCase):
    def test_walk_reads_pages_and_subfolders(self) -> None:
        pages = {
            "root": [
                {
                    "items": [
                        {"kind": "file", "id": "a", "name": "a.bin"},
                        {"kind": "folder", "id": "sub", "name": "Sub"},
                        {"kind": "odd"},
                        "not a dict",
                    ],
                    "next": "1",
                },
                {"items": [{"kind": "file", "id": "b", "name": "b.bin"}]},
            ],
            "sub": [{"items": [{"kind": "file", "id": "c", "name": "c.bin"}]}],
        }
        walk, failure, calls = _run_walk(pages)
        self.assertIsNone(failure)
        self.assertEqual(
            [(entry.path, entry.name) for entry in walk.entries],
            [("", "a.bin"), ("", "b.bin"), ("Sub", "c.bin")],
        )
        self.assertEqual(walk.skipped, 2)
        self.assertFalse(walk.truncated)
        self.assertEqual(walk.last_status, 200)
        self.assertEqual(calls, [("root", None), ("root", "1"), ("sub", None)])

    def test_walk_uses_node_key_for_visited_folders(self) -> None:
        pages = {
            "root": [
                {
                    "items": [
                        {"kind": "folder", "id": "Sub", "name": "One"},
                        {"kind": "folder", "id": "sub", "name": "Two"},
                    ]
                }
            ],
            "Sub": [{"items": [{"kind": "file", "id": "c", "name": "c.bin"}]}],
            "sub": [{"items": [{"kind": "file", "id": "d", "name": "d.bin"}]}],
        }
        walk, failure, calls = _run_walk(pages)
        self.assertIsNone(failure)
        self.assertEqual(
            [(entry.path, entry.name) for entry in walk.entries],
            [("One", "c.bin"), ("Two", "d.bin")],
        )
        self.assertEqual(calls, [("root", None), ("Sub", None), ("sub", None)])

        folded, failure, calls = _run_walk(
            pages, node_key=lambda node: str(node).lower()
        )
        self.assertIsNone(failure)
        self.assertEqual(
            [(entry.path, entry.name) for entry in folded.entries],
            [("One", "c.bin")],
        )
        self.assertEqual(calls, [("root", None), ("Sub", None)])

    def test_walk_file_and_page_limits(self) -> None:
        items = [
            {"kind": "file", "id": f"f{index}", "name": f"f{index}.bin"}
            for index in range(MAX_FOLDER_FILES + 5)
        ]
        walk, failure, calls = _run_walk({"root": [{"items": items}]})
        self.assertIsNone(failure)
        self.assertEqual(len(walk.entries), MAX_FOLDER_FILES)
        self.assertTrue(walk.truncated)
        self.assertEqual(calls, [("root", None)])

        pages = {
            "root": [
                {"items": [], "next": str(index + 1)}
                for index in range(MAX_FOLDER_PAGES + 5)
            ]
        }
        walk, failure, calls = _run_walk(pages)
        self.assertIsNone(failure)
        self.assertTrue(walk.truncated)
        self.assertEqual(len(calls), MAX_FOLDER_PAGES)
        self.assertEqual(calls[-1], ("root", str(MAX_FOLDER_PAGES - 1)))

    def test_walk_visit_and_depth_limits(self) -> None:
        root_items = [
            {"kind": "folder", "id": f"f{index}", "name": f"F{index}"}
            for index in range(MAX_FOLDER_VISITS + 2)
        ]
        pages: dict[str, list[dict]] = {"root": [{"items": root_items}]}
        for index in range(MAX_FOLDER_VISITS + 2):
            pages[f"f{index}"] = [{"items": []}]
        walk, failure, calls = _run_walk(pages)
        self.assertIsNone(failure)
        self.assertTrue(walk.truncated)
        self.assertEqual(calls, [("root", None)])

        chain: dict[str, list[dict]] = {
            "root": [{"items": [{"kind": "folder", "id": "d1", "name": "L1"}]}]
        }
        for level in range(1, MAX_FOLDER_DEPTH + 2):
            child = {"kind": "folder", "id": f"d{level + 1}", "name": f"L{level + 1}"}
            chain[f"d{level}"] = [{"items": [child]}]
        walk, failure, calls = _run_walk(chain)
        self.assertIsNone(failure)
        self.assertTrue(walk.truncated)
        self.assertEqual(
            [node for node, _cursor in calls],
            ["root"] + [f"d{level}" for level in range(1, MAX_FOLDER_DEPTH + 1)],
        )

    def test_walk_action_result_and_status_errors(self) -> None:
        action = ResolveResult(
            input_url="https://stub.example/folder/abc",
            final_url="https://stub.example/folder/abc",
            status=403,
            state=ResolveState.NEEDS_ACTION,
            message="Refused.",
        )
        walk, failure, calls = _run_walk(
            {"root": [_Reply(403, {"error": "denied"})]},
            auth=lambda status: action if status == 403 else None,
        )
        self.assertIs(failure, action)
        self.assertEqual(walk.entries, [])
        self.assertEqual(calls, [("root", None)])

        with self.assertRaises(ResolverError) as caught:
            _run_walk({"root": [_Reply(404, {"error": "missing"})]})
        self.assertEqual(caught.exception.code, "provider_not_found")
        self.assertEqual(
            caught.exception.message, "Stub Host says this folder was not found."
        )

        with self.assertRaises(ResolverError) as caught:
            _run_walk({"root": [{"items": "not a list"}]})
        self.assertEqual(caught.exception.code, "provider_bad_reply")
        self.assertEqual(
            caught.exception.message, "Stub Host returned an unexpected folder reply."
        )


class FolderQueueEngineTests(unittest.TestCase):
    """Add a folder listing through the real queue engine without a network."""

    def test_grouping_and_direct_add_through_queue_engine(self) -> None:
        from vikingfile_resolver.queue_engine import DownloadQueue
        from vikingfile_resolver.queue_models import QueueSettings
        from vikingfile_resolver.queue_store import QueueStore

        class _Resolver:
            def resolve(self, url: str) -> ResolveResult:  # pragma: no cover - not started
                raise AssertionError("folder add must not resolve inside the test")

        class _Info:
            def __init__(self, manager_id: str) -> None:
                self.id = manager_id
                self.available = True

        with tempfile.TemporaryDirectory(prefix="vfr-folders-") as name:
            root = Path(name)
            downloads = root / "downloads"
            downloads.mkdir()
            store = QueueStore(root / "queue")
            settings = QueueSettings(download_dir=str(downloads))
            store.save_settings(settings.__dict__.copy())
            engine = DownloadQueue(
                store,
                autostart=False,
                poll_interval=0.05,
                resolver_factory=lambda: _Resolver(),
                manager_info_factory=lambda mid: _Info(mid),
                use_registry=False,
                env={},
            )
            try:
                listing = FolderListing(
                    name="Shared Folder",
                    entries=(
                        FolderEntry(name="one.bin", url="https://stub.example/u/one", size_bytes=10),
                        FolderEntry(
                            name="two.bin",
                            url="https://cdn.example/temp/two?tempauth=1",
                            size_bytes=20,
                            direct=True,
                        ),
                    ),
                )
                report = add_folder_to_queue(
                    engine,
                    listing,
                    manager_id="aria2",
                    priority="High",
                    provider_name="Stub Host",
                )
                self.assertEqual(report.added, 2)
                self.assertEqual(report.total, 2)
                items = engine.snapshot().items
                by_url = {item.original_url: item for item in items}
                link_item = by_url["https://stub.example/u/one"]
                self.assertTrue(link_item.needs_resolve)
                self.assertEqual(link_item.manager_id, "aria2")
                self.assertEqual(link_item.priority, "High")
                # A share link gets its size when the queue resolves it.
                self.assertIsNone(link_item.size_bytes)
                direct_item = by_url["https://cdn.example/temp/two?tempauth=1"]
                self.assertFalse(direct_item.needs_resolve)
                self.assertEqual(direct_item.resolved_url, "https://cdn.example/temp/two?tempauth=1")
                self.assertEqual(direct_item.filename, "two.bin")
                self.assertEqual(direct_item.size_bytes, 20)
                self.assertEqual(direct_item.provider, "Stub Host")
                self.assertEqual(direct_item.manager_id, "aria2")
                self.assertEqual(direct_item.priority, "High")
                # Adding the same folder again reports the duplicates.
                again = add_folder_to_queue(
                    engine, listing, manager_id="aria2", provider_name="Stub Host"
                )
                self.assertEqual(again.added, 0)
                self.assertEqual(again.skipped, 2)
                self.assertEqual(again.total, 2)
                # A folder listing itself cannot be queued as one downloaded file.
                from vikingfile_resolver.queue_engine import QueueError

                with self.assertRaises(QueueError) as caught:
                    engine.add_resolved(_folder_result(listing), manager_id="aria2")
                self.assertEqual(caught.exception.code, "not_ready")
                self.assertEqual(engine.snapshot().items, items)
            finally:
                engine.shutdown(timeout=5)


class ResolveCliFolderTests(unittest.TestCase):
    """The --resolve JSON carries the folder listing of a folder result."""

    def test_resolve_cli_includes_folder_payload(self) -> None:
        import json
        from unittest import mock

        import app as app_module

        listing = FolderListing(
            name="Shared Folder",
            entries=(
                FolderEntry(
                    name="one.bin", url="https://pixeldrain.com/u/one", size_bytes=10
                ),
                FolderEntry(
                    name="two.bin",
                    url="https://cdn.example/temp/two?tempauth=1",
                    size_bytes=None,
                    direct=True,
                    path="Sub",
                ),
            ),
            skipped=2,
        )
        result = ResolveResult(
            input_url="https://pixeldrain.com/l/AbCdEf12",
            final_url="https://pixeldrain.com/l/AbCdEf12",
            status=200,
            reason="API check",
            kind=ContentKind.FOLDER,
            state=ResolveState.READY,
            filename="Shared Folder",
            message="Pixeldrain list “Shared Folder” has 2 file(s).",
            provider_name="Pixeldrain",
            host="pixeldrain.com",
            folder=listing,
        )
        with tempfile.TemporaryDirectory(prefix="vfr-cli-") as name:
            output = Path(name) / "result.json"
            prefs = mock.Mock(load_extensions=False)
            with mock.patch(
                "vikingfile_resolver.provider_loader.load_extensions"
            ), mock.patch(
                "vikingfile_resolver.theme.load_prefs", return_value=prefs
            ), mock.patch(
                "vikingfile_resolver.resolver.Resolver.resolve", return_value=result
            ):
                code = app_module._run_resolve_cli(
                    "https://pixeldrain.com/l/AbCdEf12", str(output)
                )
            payload = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["kind"], "folder")
        self.assertEqual(payload["download_status"], "Folder - 2 files")
        folder = payload["folder"]
        self.assertEqual(folder["name"], "Shared Folder")
        self.assertEqual(folder["skipped"], 2)
        self.assertFalse(folder["truncated"])
        files = folder["files"]
        self.assertEqual([item["name"] for item in files], ["one.bin", "Sub/two.bin"])
        self.assertEqual(files[0]["url"], "https://pixeldrain.com/u/one")
        self.assertEqual(files[0]["size_bytes"], 10)
        self.assertFalse(files[0]["direct"])
        self.assertEqual(files[1]["url"], "https://cdn.example/temp/two?tempauth=1")
        self.assertIsNone(files[1]["size_bytes"])
        self.assertTrue(files[1]["direct"])


if __name__ == "__main__":
    unittest.main()
