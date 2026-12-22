"""Logging tests: local rotating file, UI queue, and token redaction."""

from __future__ import annotations

import logging
import queue
import tempfile
import unittest
from pathlib import Path

from vikingfile_resolver.logging_setup import configure_logging
from vikingfile_resolver.resolver import redact_url


def _remove_vfr_handlers() -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_vfr_handler", False):
            root.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass


class LoggingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-log-")
        self.log_dir = Path(self._temp.name) / "logs"
        self.ui_queue: "queue.Queue[str]" = queue.Queue()

    def tearDown(self) -> None:
        _remove_vfr_handlers()
        self._temp.cleanup()

    def test_log_file_and_ui_queue_redact_query_tokens(self) -> None:
        setup = configure_logging(
            log_dir=self.log_dir, ui_queue=self.ui_queue, console=False
        )
        self.assertEqual(setup.log_dir, self.log_dir)
        self.assertEqual(setup.log_file, self.log_dir / "app.log")

        log = logging.getLogger("vikingfile_resolver.test_logging")
        secret_url = "https://cdn.example.com/files/game.zip?token=super-secret-token&Expires=1"
        log.info("Resolved %s", redact_url(secret_url))

        text = (self.log_dir / "app.log").read_text(encoding="utf-8")
        self.assertIn("Resolved https://cdn.example.com/files/game.zip?<redacted>", text)
        self.assertNotIn("super-secret-token", text)
        self.assertNotIn("Expires=1", text)

        ui_line = self.ui_queue.get_nowait()
        self.assertIn("?<redacted>", ui_line)
        self.assertNotIn("super-secret-token", ui_line)

    def test_configure_logging_replaces_only_its_own_handlers(self) -> None:
        first = configure_logging(log_dir=self.log_dir, console=False)
        self.assertIsNotNone(first.log_file)
        second = configure_logging(
            log_dir=self.log_dir / "second", ui_queue=self.ui_queue, console=False
        )
        self.assertEqual(second.log_dir, self.log_dir / "second")
        root = logging.getLogger()
        ours = [h for h in root.handlers if getattr(h, "_vfr_handler", False)]
        self.assertEqual(len(ours), 2)  # one file handler + one UI queue handler


if __name__ == "__main__":
    unittest.main()
