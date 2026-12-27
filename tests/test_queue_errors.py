"""Focused tests for the pure queue error classification and link cleaning helpers."""

from __future__ import annotations

import unittest

from vikingfile_resolver.queue_engine import classify_error as engine_classify_error
from vikingfile_resolver.queue_errors import classify_error, clean_queue_urls, friendly_kind
from vikingfile_resolver.queue_models import QueueError


class ClassifyErrorTests(unittest.TestCase):
    def test_manager_and_action_codes_need_manual_action(self) -> None:
        for code in (
            "manager_unavailable",
            "bad_directory",
            "motrix_missing",
            "crawljob_write_failed",
            "duplicate_filename",
        ):
            with self.subTest(code=code):
                self.assertEqual(classify_error("anything", code=code), ("manager", False, True))
        for code in ("needs_action", "resolve_action", "permission"):
            with self.subTest(code=code):
                self.assertEqual(classify_error("anything", code=code), ("permanent", False, True))
        self.assertEqual(classify_error("anything", code="auth"), ("auth", False, True))

    def test_temporary_rate_expired_and_integrity_codes(self) -> None:
        for code in ("network", "timeout", "temporary", "http_5xx"):
            with self.subTest(code=code):
                self.assertEqual(classify_error("anything", code=code), ("temporary", True, False))
        for code in ("rate_limited", "rate_limit"):
            with self.subTest(code=code):
                self.assertEqual(classify_error("anything", code=code), ("rate_limit", True, False))
        for code in ("expired", "http_404", "http_410"):
            with self.subTest(code=code):
                self.assertEqual(classify_error("anything", code=code), ("expired", False, False))
        for code in ("checksum", "integrity"):
            with self.subTest(code=code):
                self.assertEqual(classify_error("anything", code=code), ("integrity", False, True))

    def test_aria2_exit_code_table(self) -> None:
        cases = {
            2: ("temporary", True, False),
            6: ("temporary", True, False),
            7: ("temporary", True, False),
            29: ("temporary", True, False),
            3: ("expired", False, False),
            22: ("expired", False, False),
            24: ("expired", False, False),
            28: ("expired", False, False),
            9: ("disk", False, True),
            17: ("disk", False, True),
            8: ("permanent", False, True),
            32: ("permanent", False, True),
        }
        for exit_code, expected in cases.items():
            with self.subTest(exit_code=exit_code):
                message = f"aria2c exited with code {exit_code}. details"
                self.assertEqual(classify_error(message), expected)

    def test_word_lists_and_status_codes(self) -> None:
        cases = [
            ("No space left on device", "disk", False, True),
            ("Permission denied while writing", "disk", False, True),
            ("Checksum mismatch for the file", "integrity", False, True),
            ("HTTP 429 Too Many Requests", "rate_limit", True, False),
            ("Please slow down", "rate_limit", True, False),
            ("HTTP 403 Forbidden", "expired", False, False),
            ("The file is gone from the server", "expired", False, False),
            ("HTTP 503 Service Unavailable", "temporary", True, False),
            ("connection reset by peer", "temporary", True, False),
            ("Please sign in to continue", "auth", False, True),
            ("Something odd happened", "permanent", False, True),
        ]
        for message, kind, temporary, manual in cases:
            with self.subTest(message=message):
                self.assertEqual(classify_error(message), (kind, temporary, manual))

    def test_details_are_joined_and_precedence_holds(self) -> None:
        self.assertEqual(
            classify_error("download failed", details="timeout while reading"),
            ("temporary", True, False),
        )
        # A known code wins over misleading message words.
        self.assertEqual(classify_error("timeout", code="needs_action"), ("permanent", False, True))
        # Disk word wins over temporary words.
        self.assertEqual(classify_error("no space left on device after timeout"), ("disk", False, True))
        # Rate limit wins over a 503 mention.
        self.assertEqual(classify_error("HTTP 503, rate limit hit"), ("rate_limit", True, False))
        # Empty text is a permanent error.
        self.assertEqual(classify_error(""), ("permanent", False, True))

    def test_friendly_kind_labels(self) -> None:
        expected = {
            "manager": "download manager",
            "expired": "expired download link",
            "temporary": "temporary error",
            "rate_limit": "rate limit",
            "disk": "folder or disk problem",
            "integrity": "file check",
            "auth": "sign-in required",
            "permanent": "error",
            "needs_action": "action needed",
            "cancelled": "cancelled",
            "unknown-kind": "error",
        }
        for kind, label in expected.items():
            with self.subTest(kind=kind):
                self.assertEqual(friendly_kind(kind), label)

    def test_engine_reexports_classify_error(self) -> None:
        self.assertIs(engine_classify_error, classify_error)


class CleanQueueUrlsTests(unittest.TestCase):
    def test_splits_text_into_validated_links(self) -> None:
        links = clean_queue_urls(
            "https://host.test/a\n  https://host.test/b  \n\nhttps://cdn.test/c?x=1 https://cdn.test/d"
        )
        self.assertEqual(
            links,
            [
                "https://host.test/a",
                "https://host.test/b",
                "https://cdn.test/c?x=1",
                "https://cdn.test/d",
            ],
        )

    def test_accepts_sequences_and_single_values(self) -> None:
        self.assertEqual(
            clean_queue_urls(["https://host.test/a", " https://host.test/b "]),
            ["https://host.test/a", "https://host.test/b"],
        )
        self.assertEqual(clean_queue_urls(("https://host.test/a",)), ["https://host.test/a"])
        self.assertEqual(clean_queue_urls("https://host.test/a"), ["https://host.test/a"])

    def test_empty_input_raises_empty_links(self) -> None:
        for value in ("", "   \n  ", None, [], ()):
            with self.subTest(value=value):
                with self.assertRaises(QueueError) as caught:
                    clean_queue_urls(value)  # type: ignore[arg-type]
                self.assertEqual(caught.exception.code, "empty_links")
                self.assertEqual(caught.exception.message, "Paste at least one link first.")

    def test_invalid_link_raises_invalid_url_with_hint(self) -> None:
        cases = [
            "ftp://host.test/a",
            "https://user:password@host.test/a",
            "not-a-url",
            ["https://host.test/a", "ftp://host.test/b"],
        ]
        for value in cases:
            with self.subTest(value=value):
                with self.assertRaises(QueueError) as caught:
                    clean_queue_urls(value)
                self.assertEqual(caught.exception.code, "invalid_url")
                self.assertTrue(caught.exception.message.startswith("One link is not valid: "))
                self.assertEqual(
                    caught.exception.hint,
                    "Use an http:// or https:// link without a username or password.",
                )


if __name__ == "__main__":
    unittest.main()
