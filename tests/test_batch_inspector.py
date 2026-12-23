"""Tests for the batch link inspector engine and rate limiter."""

from __future__ import annotations

import threading
import unittest

from vikingfile_resolver.batch_inspector import (
    MAX_BATCH_LINKS,
    STATUS_ACTION,
    STATUS_DUPLICATE,
    STATUS_NOT_CHECKED,
    STATUS_READY,
    STATUS_UNAVAILABLE,
    STATUS_UNSUPPORTED,
    STATUS_VALID,
    BatchInspectionError,
    HostRateLimiter,
    inspect_batch,
)
from vikingfile_resolver.models import (
    ContentKind,
    ResolveResult,
    ResolveState,
    ResolverError,
)


def _result(
    url: str,
    state: ResolveState = ResolveState.READY,
    *,
    kind: ContentKind = ContentKind.FILE,
    filename: str | None = "demo.bin",
    size_bytes: int | None = 2048,
    size_display: str | None = "2.00 KiB",
    content_type: str | None = "application/octet-stream",
    message: str = "Direct file link ready.",
    hint: str | None = None,
) -> ResolveResult:
    return ResolveResult(
        input_url=url,
        final_url=url,
        status=200,
        reason="OK",
        kind=kind,
        state=state,
        filename=filename,
        size_bytes=size_bytes,
        size_display=size_display,
        content_type=content_type,
        message=message,
        hint=hint,
        provider_name="Test",
        host="host.test",
    )


class FakeResolver:
    def __init__(self, responses: dict[str, object], on_call=None):
        self.responses = responses
        self.calls: list[str] = []
        self._on_call = on_call

    def resolve(self, url: str) -> ResolveResult:
        self.calls.append(url)
        if self._on_call is not None:
            self._on_call(url)
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        return value  # type: ignore[return-value]


class BatchLocalInspectionTests(unittest.TestCase):
    def test_local_validation_groups_duplicates_and_unsupported_links(self) -> None:
        text = "\n".join(
            [
                "https://vikingfile.com/f/abc",  # line 1
                "",
                "https://vikingfile.com/f/abc#section",  # line 3: duplicate of line 1
                "https://pixeldrain.com/u/xyz",  # line 4
                "https://cdn.test/files/demo.bin",  # line 5
                "ftp://bad.test/file",  # line 6
                "not a link",  # line 7
            ]
        )
        report = inspect_batch(text, online=False)
        self.assertFalse(report.online)
        self.assertFalse(report.cancelled)
        self.assertEqual(report.skipped_count, 0)
        self.assertEqual([link.line for link in report.links], [1, 3, 4, 5, 6, 7])
        by_line = {link.line: link for link in report.links}

        first = by_line[1]
        self.assertEqual(first.provider_name, "VikingFile")
        self.assertEqual(first.host, "vikingfile.com")
        self.assertEqual(first.status, STATUS_VALID)
        self.assertTrue(first.addable)
        self.assertEqual(first.filename, "abc")

        duplicate = by_line[3]
        self.assertEqual(duplicate.status, STATUS_DUPLICATE)
        self.assertEqual(duplicate.duplicate_of, 1)
        self.assertFalse(duplicate.addable)
        self.assertIn("line 1", duplicate.message)

        pixel = by_line[4]
        self.assertEqual(pixel.provider_name, "Pixeldrain")
        self.assertTrue(pixel.addable)

        direct = by_line[5]
        self.assertEqual(direct.provider_name, "Other sites")
        self.assertEqual(direct.host, "cdn.test")
        self.assertEqual(direct.filename, "demo.bin")
        self.assertTrue(direct.addable)

        bad_scheme = by_line[6]
        self.assertEqual(bad_scheme.status, STATUS_UNSUPPORTED)
        self.assertFalse(bad_scheme.valid)
        self.assertFalse(bad_scheme.addable)
        self.assertIn("http://", bad_scheme.message)

        spaced = by_line[7]
        self.assertEqual(spaced.status, STATUS_UNSUPPORTED)
        self.assertIn("one link per line", spaced.message)

        self.assertEqual(
            [group.provider_name for group in report.groups],
            ["VikingFile", "Pixeldrain", "Other sites", "Unsupported links"],
        )
        self.assertEqual([link.line for link in report.groups[0].links], [1, 3])
        self.assertEqual(report.duplicate_count, 1)
        self.assertEqual(report.unsupported_count, 2)
        self.assertEqual(report.valid_count, 3)
        self.assertEqual(report.addable_count, 3)

    def test_empty_batch_raises_user_error(self) -> None:
        with self.assertRaises(BatchInspectionError) as caught:
            inspect_batch("  \n\n  ", online=False)
        self.assertEqual(caught.exception.code, "empty_batch")
        self.assertIn("Paste at least one link", caught.exception.message)

    def test_plain_word_is_unsupported_but_dotted_host_is_valid(self) -> None:
        report = inspect_batch("hello\nexample.com/files/demo.bin", online=False)
        word, dotted = report.links
        self.assertEqual(word.status, STATUS_UNSUPPORTED)
        self.assertFalse(word.valid)
        self.assertFalse(word.addable)
        self.assertIn("full web link", word.hint)
        self.assertEqual(dotted.status, STATUS_VALID)
        self.assertEqual(dotted.url, "https://example.com/files/demo.bin")
        self.assertTrue(dotted.addable)

    def test_batch_limit_skips_extra_links(self) -> None:
        lines = [f"https://cdn.test/files/{index}.bin" for index in range(MAX_BATCH_LINKS + 3)]
        report = inspect_batch("\n".join(lines), online=False)
        self.assertEqual(report.total, MAX_BATCH_LINKS)
        self.assertEqual(report.skipped_count, 3)
        self.assertEqual(report.links[-1].line, MAX_BATCH_LINKS)


class BatchOnlineInspectionTests(unittest.TestCase):
    def test_online_metadata_states_and_duplicate_is_not_checked_twice(self) -> None:
        urls = [
            "https://host-a.test/files/ready.bin",
            "https://host-b.test/files/action.zip",
            "https://host-c.test/files/gone.bin",
            "https://host-d.test/files/error.bin",
        ]
        ready = _result(urls[0], filename="ready.bin")
        action = _result(
            urls[1],
            ResolveState.NEEDS_ACTION,
            kind=ContentKind.WEBPAGE,
            filename="action.zip",
            size_bytes=None,
            size_display=None,
            content_type=None,
            message="Open the page in a browser.",
            hint="Complete the browser check.",
        )
        failed = _result(
            urls[2],
            ResolveState.FAILED,
            filename=None,
            size_bytes=None,
            size_display=None,
            content_type=None,
            message="The file was not found.",
        )
        error = ResolverError("Server error.", hint="Try again later.", code="http_error")
        resolver = FakeResolver(
            {urls[0]: ready, urls[1]: action, urls[2]: failed, urls[3]: error}
        )
        text = "\n".join(
            [
                urls[0],
                urls[0] + "#duplicate",
                urls[1],
                urls[2],
                urls[3],
            ]
        )
        report = inspect_batch(
            text,
            online=True,
            resolver_factory=lambda: resolver,
            per_host_interval=0.0,
        )
        self.assertEqual(resolver.calls, urls)
        by_line = {link.line: link for link in report.links}

        ready_link = by_line[1]
        self.assertEqual(ready_link.status, STATUS_READY)
        self.assertTrue(ready_link.addable)
        self.assertTrue(ready_link.checked)
        self.assertEqual(ready_link.filename, "ready.bin")
        self.assertEqual(ready_link.size_display, "2.00 KiB")
        self.assertEqual(ready_link.content_type, "application/octet-stream")

        duplicate = by_line[2]
        self.assertEqual(duplicate.status, STATUS_DUPLICATE)
        self.assertFalse(duplicate.checked)
        self.assertFalse(duplicate.addable)

        action_link = by_line[3]
        self.assertEqual(action_link.status, STATUS_ACTION)
        self.assertFalse(action_link.addable)
        self.assertIn("browser", action_link.message)

        failed_link = by_line[4]
        self.assertEqual(failed_link.status, STATUS_UNAVAILABLE)
        self.assertFalse(failed_link.addable)
        self.assertIn("not found", failed_link.message)

        error_link = by_line[5]
        self.assertEqual(error_link.status, STATUS_UNAVAILABLE)
        self.assertEqual(error_link.hint, "Try again later.")
        self.assertFalse(error_link.addable)

        self.assertEqual(report.ready_count, 1)
        self.assertEqual(report.action_count, 1)
        self.assertEqual(report.unavailable_count, 2)
        self.assertEqual(report.duplicate_count, 1)
        self.assertEqual(report.addable_count, 1)

    def test_unexpected_resolver_exception_is_hidden_as_unavailable(self) -> None:
        url = "https://host-a.test/files/boom.bin"
        resolver = FakeResolver({url: RuntimeError("secret internal detail")})
        report = inspect_batch(
            url,
            online=True,
            resolver_factory=lambda: resolver,
            per_host_interval=0.0,
        )
        link = report.links[0]
        self.assertEqual(link.status, STATUS_UNAVAILABLE)
        self.assertNotIn("secret", link.message.lower())
        self.assertFalse(link.addable)

    def test_progress_events_cover_start_checks_and_done(self) -> None:
        urls = [f"https://cdn.test/files/{index}.bin" for index in range(12)]
        resolver = FakeResolver({url: _result(url, filename=f"{index}.bin") for index, url in enumerate(urls)})
        events = []
        report = inspect_batch(
            "\n".join(urls),
            online=True,
            resolver_factory=lambda: resolver,
            per_host_interval=0.0,
            progress=events.append,
        )
        self.assertEqual(report.ready_count, 12)
        self.assertEqual(events[0].phase, "validating")
        self.assertEqual(events[1].phase, "start")
        self.assertEqual(events[1].total, 12)
        self.assertEqual(events[-1].phase, "done")
        self.assertEqual(events[-1].completed, 12)
        self.assertEqual(events[-1].fraction, 1.0)
        checked = [event for event in events if event.phase == "checked"]
        self.assertEqual([event.completed for event in checked], list(range(1, 13)))
        self.assertTrue(all(event.total == 12 for event in checked))

    def test_cancel_stops_batch_and_marks_remaining_links(self) -> None:
        urls = [f"https://cdn.test/files/{index}.bin" for index in range(5)]
        cancel = threading.Event()
        resolver = FakeResolver(
            {url: _result(url) for url in urls},
            on_call=lambda _url: cancel.set(),
        )
        report = inspect_batch(
            "\n".join(urls),
            online=True,
            resolver_factory=lambda: resolver,
            cancel_event=cancel,
            per_host_interval=0.0,
        )
        self.assertTrue(report.cancelled)
        self.assertEqual(len(resolver.calls), 1)
        self.assertEqual(report.links[0].status, STATUS_READY)
        self.assertEqual(report.links[0].line, 1)
        for link in report.links[1:]:
            self.assertEqual(link.status, STATUS_NOT_CHECKED)
            self.assertFalse(link.addable)
        self.assertEqual(report.not_checked_count, 4)


class BatchRateLimitTests(unittest.TestCase):
    def test_per_host_limiter_waits_only_for_the_same_host(self) -> None:
        now = [0.0]
        sleeps: list[float] = []

        def clock() -> float:
            return now[0]

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        limiter = HostRateLimiter(2.0, clock=clock, sleep=sleep)
        self.assertTrue(limiter.wait("a.test"))
        self.assertEqual(sleeps, [])
        self.assertTrue(limiter.wait("a.test"))
        self.assertAlmostEqual(sum(sleeps), 2.0)
        before = list(sleeps)
        self.assertTrue(limiter.wait("b.test"))
        self.assertEqual(sleeps, before)
        self.assertTrue(limiter.wait("A.TEST"))
        self.assertAlmostEqual(sum(sleeps), 4.0)

    def test_limiter_stops_when_cancelled(self) -> None:
        cancel = threading.Event()
        cancel.set()
        limiter = HostRateLimiter(1.0, clock=lambda: 0.0, sleep=lambda _s: None)
        self.assertFalse(limiter.wait("a.test", cancel))

    def test_rate_limit_reply_adds_a_longer_pause_for_that_host(self) -> None:
        now = [0.0]
        sleeps: list[float] = []

        def clock() -> float:
            return now[0]

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        first = "https://same.test/files/one.bin"
        second = "https://same.test/files/two.bin"
        other = "https://other.test/files/three.bin"
        resolver = FakeResolver(
            {
                first: ResolverError("HTTP 429 Too Many Requests", hint="Wait a moment.", code="rate_limit"),
                second: _result(second),
                other: _result(other),
            }
        )
        report = inspect_batch(
            "\n".join([first, second, other]),
            online=True,
            resolver_factory=lambda: resolver,
            per_host_interval=1.0,
            rate_limit_cooldown=4.0,
            clock=clock,
            sleep=sleep,
        )
        self.assertEqual(report.links[0].status, STATUS_UNAVAILABLE)
        self.assertIn("short pause", report.links[0].hint)
        self.assertEqual(report.links[1].status, STATUS_READY)
        self.assertEqual(report.links[2].status, STATUS_READY)
        self.assertAlmostEqual(sum(sleeps), 4.0)

    def test_rate_limit_failed_result_adds_a_longer_pause_for_that_host(self) -> None:
        now = [0.0]
        sleeps: list[float] = []

        def clock() -> float:
            return now[0]

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now[0] += seconds

        first = "https://same.test/files/limited.bin"
        second = "https://same.test/files/two.bin"
        resolver = FakeResolver(
            {
                first: _result(
                    first,
                    ResolveState.FAILED,
                    filename=None,
                    size_bytes=None,
                    size_display=None,
                    content_type=None,
                    message="The server is limiting requests (HTTP 429).",
                    hint="Wait a moment.",
                ),
                second: _result(second),
            }
        )
        report = inspect_batch(
            "\n".join([first, second]),
            online=True,
            resolver_factory=lambda: resolver,
            per_host_interval=1.0,
            rate_limit_cooldown=4.0,
            clock=clock,
            sleep=sleep,
        )
        self.assertEqual(report.links[0].status, STATUS_UNAVAILABLE)
        self.assertIn("short pause", report.links[0].hint)
        self.assertEqual(report.links[1].status, STATUS_READY)
        self.assertAlmostEqual(sum(sleeps), 4.0)

    def test_offline_mode_never_calls_the_resolver(self) -> None:
        resolver = FakeResolver({})
        report = inspect_batch(
            "https://cdn.test/files/demo.bin",
            online=False,
            resolver_factory=lambda: resolver,
        )
        self.assertEqual(resolver.calls, [])
        link = report.links[0]
        self.assertEqual(link.status, STATUS_VALID)
        self.assertTrue(link.addable)
        self.assertFalse(link.checked)


if __name__ == "__main__":
    unittest.main()
