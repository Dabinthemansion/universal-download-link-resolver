"""Rotating local log files and the in-app activity feed handler."""

from __future__ import annotations

import logging
import logging.handlers
import os
import queue
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import __app_name__

_FILE_FORMAT = logging.Formatter(
    "%(asctime)s %(levelname)s %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
_UI_FORMAT = logging.Formatter("%(asctime)s  %(message)s", datefmt="%H:%M:%S")


@dataclass(frozen=True)
class LogSetup:
    log_dir: Path | None
    log_file: Path | None


class QueueLogHandler(logging.Handler):
    """Send log lines to a thread-safe queue for the Tkinter UI to display."""

    def __init__(self, target_queue: "queue.Queue[str]"):
        super().__init__(level=logging.INFO)
        self.target_queue = target_queue
        self.setFormatter(_UI_FORMAT)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.target_queue.put_nowait(self.format(record))
        except Exception:  # pragma: no cover - logging must never crash the app.
            self.handleError(record)


def default_log_dir() -> Path:
    override = os.environ.get("VIKINGFILE_RESOLVER_LOG_DIR")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / __app_name__ / "logs"
    return Path.home() / ".vikingfile-download-resolver" / "logs"


def _make_file_handler(path: Path) -> logging.Handler:
    handler = logging.handlers.RotatingFileHandler(
        path, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setLevel(logging.INFO)
    handler.setFormatter(_FILE_FORMAT)
    handler._vfr_handler = True  # type: ignore[attr-defined]
    return handler


def close_logging() -> None:
    """Remove and close the handlers installed by :func:`configure_logging`."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_vfr_handler", False):
            root.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass


def configure_logging(
    *,
    ui_queue: "queue.Queue[str] | None" = None,
    console: bool | None = None,
    log_dir: str | os.PathLike[str] | None = None,
) -> LogSetup:
    """Set up file, optional console and optional UI logging.

    Safe to call more than once: handlers installed by this function are
    replaced, while unrelated handlers are left alone.
    """
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        if getattr(handler, "_vfr_handler", False):
            root.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass

    candidates: list[Path] = []
    if log_dir is not None:
        candidates.append(Path(log_dir))
    else:
        candidates.append(default_log_dir())
        candidates.append(Path(tempfile.gettempdir()) / __app_name__ / "logs")

    chosen_dir: Path | None = None
    chosen_file: Path | None = None
    last_error: OSError | None = None
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            log_file = candidate / "app.log"
            root.addHandler(_make_file_handler(log_file))
            chosen_dir, chosen_file = candidate, log_file
            break
        except OSError as exc:
            last_error = exc

    if chosen_file is not None:
        last_error = None

    show_console = (sys.stderr is not None) if console is None else console
    if show_console:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        console_handler.setFormatter(_FILE_FORMAT)
        console_handler._vfr_handler = True  # type: ignore[attr-defined]
        root.addHandler(console_handler)

    if ui_queue is not None:
        queue_handler = QueueLogHandler(ui_queue)
        queue_handler._vfr_handler = True  # type: ignore[attr-defined]
        root.addHandler(queue_handler)

    if last_error is not None:
        logging.getLogger(__name__).warning(
            "File logging is unavailable (%s). The app will keep working.",
            type(last_error).__name__,
        )
    return LogSetup(chosen_dir, chosen_file)
