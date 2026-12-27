"""Queue failure classification, friendly labels and link cleaning.

Pure helpers shared by the queue engine and its worker: they turn manager
messages and error codes into error kinds, map kinds to short labels and
validate pasted queue links. Nothing here touches queue state or the UI.
"""

from __future__ import annotations

import re
from typing import Sequence

from .download_managers.base import ManagerError, validate_download_url
from .queue_models import QueueError

# --------------------------------------------------------------- error helpers
_MANAGER_CODES = {
    "manager_unavailable",
    "bad_directory",
    "bad_filename",
    "invalid_url",
    "launch_failed",
    "already_started",
    "motrix_node_missing",
    "motrix_cli_missing",
    "motrix_cli_unresolved",
    "motrix_missing",
    "motrix_usage",
    "motrix_auth",
    "motrix_task_id_missing",
    "motrix_bad_list",
    "crawljob_write_failed",
    "header_error",
    "bad_connections",
    "duplicate_filename",
}
_TEMPORARY_WORDS = (
    "timed out",
    "timeout",
    "connection reset",
    "connection refused",
    "connection aborted",
    "broken pipe",
    "remote end closed",
    "network",
    "temporarily",
    "temporary failure",
    "try again",
    "unreachable",
    "server overloaded",
    "no route to host",
    "name resolution",
)
_RATE_WORDS = ("429", "too many requests", "rate limit", "rate-limit", "slow down")
_EXPIRED_WORDS = (
    "expired",
    "expire",
    "forbidden",
    "unauthorized",
    "gone",
    "resource not found",
    "not found",
    "no such file",
    "link is invalid",
    "download link is invalid",
    "signed url",
)
_DISK_WORDS = (
    "disk full",
    "no space",
    "not enough disk",
    "not writable",
    "permission denied",
    "access is denied",
    "read-only",
    "read only file system",
)
_INTEGRITY_WORDS = ("checksum", "hash mismatch", "wrong size", "size mismatch", "incorrect size")
_AUTH_WORDS = ("authentication", "login", "sign in", "password", "cookie")


def classify_error(message: str, *, code: str = "", details: str = "") -> tuple[str, bool, bool]:
    """Classify a failure as (kind, temporary, manual_action_required).

    Kinds: ``manager``, ``expired``, ``temporary``, ``rate_limit``, ``disk``,
    ``integrity``, ``auth`` and ``permanent``.
    """
    text = f"{message or ''} {details or ''}".strip()
    lower = text.lower()
    code_l = (code or "").strip().lower()

    if code_l in _MANAGER_CODES:
        return "manager", False, True
    if code_l in {"needs_action", "resolve_action", "auth", "permission"}:
        return ("auth" if code_l == "auth" else "permanent"), False, True
    if code_l in {"network", "timeout", "temporary", "http_5xx", "rate_limited", "rate_limit"}:
        if code_l in {"rate_limited", "rate_limit"}:
            return "rate_limit", True, False
        return "temporary", True, False
    if code_l in {"expired", "http_404", "http_410"}:
        return "expired", False, False
    if code_l in {"checksum", "integrity"}:
        return "integrity", False, True

    exit_code: int | None = None
    match = re.search(r"exited with code\s+(\d+)", lower)
    if match:
        try:
            exit_code = int(match.group(1))
        except ValueError:
            exit_code = None
    if exit_code is not None:
        if exit_code in {2, 6, 7, 29}:
            return "temporary", True, False
        if exit_code in {3, 22, 24, 28}:
            return "expired", False, False
        if exit_code in {9, 17}:
            return "disk", False, True
        if exit_code in {8, 11, 12, 13, 14, 15, 16, 18, 19, 20, 21, 23, 25, 26, 27, 31, 32}:
            return "permanent", False, True

    if any(word in lower for word in _DISK_WORDS):
        return "disk", False, True
    if any(word in lower for word in _INTEGRITY_WORDS):
        return "integrity", False, True
    if any(word in lower for word in _RATE_WORDS):
        return "rate_limit", True, False
    if any(word in lower for word in _EXPIRED_WORDS) or re.search(r"\b(401|403|404|410)\b", lower):
        return "expired", False, False
    if any(word in lower for word in _TEMPORARY_WORDS) or re.search(r"\b(408|425|500|502|503|504)\b", lower):
        return "temporary", True, False
    if any(word in lower for word in _AUTH_WORDS):
        return "auth", False, True
    return "permanent", False, True


def friendly_kind(kind: str) -> str:
    return {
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
    }.get(kind, "error")


def clean_queue_urls(urls: str | Sequence[str]) -> list[str]:
    if isinstance(urls, str):
        lines = urls.splitlines()
    elif isinstance(urls, (list, tuple)):
        lines = [str(value) for value in urls]
    elif urls is None:
        lines = []
    else:
        lines = [str(urls)]
    cleaned: list[str] = []
    for line in lines:
        for part in str(line).split():
            text = part.strip()
            if text:
                cleaned.append(text)
    if not cleaned:
        raise QueueError("Paste at least one link first.", code="empty_links")
    checked: list[str] = []
    for raw in cleaned:
        try:
            checked.append(validate_download_url(raw))
        except ManagerError as exc:
            raise QueueError(
                f"One link is not valid: {exc.message}",
                hint="Use an http:// or https:// link without a username or password.",
                code="invalid_url",
            ) from exc
    return checked
