"""Queue link resolver worker and result handling for ``DownloadQueue``.

``QueueResolverMixin`` runs the background resolver thread for waiting queue
items, records host health and applies a resolved link or a resolution
problem to the queue item. It is mixed into ``queue_engine.DownloadQueue``.
"""

from __future__ import annotations

import logging
import queue
import time
from pathlib import Path
from urllib.parse import urlparse

from .download_managers.base import sanitize_error_text
from .models import ResolveResult, ResolveState, ResolverError
from .queue_errors import classify_error
from .queue_models import QueueItem, format_size, safe_filename
from .resolver import host_from_url, redact_url

# Keep the engine logger name so existing log filters and tests see the same records.
log = logging.getLogger("vikingfile_resolver.queue_engine")


class QueueResolverMixin:
    """Resolve waiting links in a worker thread and apply the results."""

    # ---------------------------------------------------------- resolvers
    def _record_host_health(
        self,
        host: str,
        provider: str,
        outcome: str,
        duration_ms: float,
        error: str = "",
    ) -> None:
        try:
            self.health.record(host, provider, outcome, duration_ms, error=error)
        except Exception:
            log.debug("Host health could not be recorded", exc_info=True)

    def _resolve_worker(self, item_id: str, url: str) -> None:
        started = time.monotonic()
        host = host_from_url(url)
        try:
            resolver = self._resolver_factory()
            result = resolver.resolve(url)
            elapsed_ms = (time.monotonic() - started) * 1000.0
            if isinstance(result, ResolveResult):
                report_host = result.host or host_from_url(result.final_url) or host
                if result.state is ResolveState.READY:
                    outcome = "ready"
                elif result.state is ResolveState.NEEDS_ACTION:
                    outcome = "action"
                else:
                    outcome = "failed"
                self._record_host_health(
                    report_host or host,
                    result.provider_name or "",
                    outcome,
                    elapsed_ms,
                    result.message if outcome == "failed" else "",
                )
            else:
                self._record_host_health(
                    host, "", "failed", elapsed_ms, "The resolver returned an invalid result."
                )
            self._resolver_results.put((item_id, True, result, None))
        except ResolverError as exc:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            self._record_host_health(host, "", "failed", elapsed_ms, exc.message)
            self._resolver_results.put(
                (item_id, False, None, ("resolver", exc.message, exc.hint, exc.code))
            )
        except Exception:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            self._record_host_health(host, "", "failed", elapsed_ms, "Unexpected resolver error.")
            log.exception("Queue resolver error")
            self._resolver_results.put(
                (
                    item_id,
                    False,
                    None,
                    (
                        "resolver",
                        "Something went wrong while resolving this link.",
                        "Try again later, or resolve the link in the Resolve link tab.",
                        "unexpected",
                    ),
                )
            )
        self._wake.set()

    def _process_resolver_results(self) -> None:
        while True:
            try:
                item_id, ok, payload, error = self._resolver_results.get_nowait()
            except queue.Empty:
                break
            with self._lock:
                self._resolving_ids.discard(item_id)
                _, item = self._find_locked(item_id)
                if item is None or item.status in {"Cancelled", "Completed"} or item.remove_requested:
                    continue
                if item.status == "Paused":
                    if ok and payload is not None:
                        try:
                            self._apply_resolve_result_locked(item, payload)
                            item.status_detail = "Paused by user."
                            self._save_state_locked()
                        except Exception:
                            pass
                    continue
                if ok and payload is not None:
                    self._handle_resolve_result_locked(item, payload)
                else:
                    kind, message, hint, code = error
                    self._handle_resolution_problem_locked(
                        item, message, hint=hint or "", code=code or ""
                    )

    def _apply_resolve_result_locked(self, item: QueueItem, result: ResolveResult) -> None:
        if not result.final_url:
            raise ValueError("A ready result needs a final URL.")
        was_paused = item.status == "Paused"
        item.original_url = result.input_url or item.original_url
        item.resolved_url = result.final_url
        item.provider = result.provider_name or result.host or "Other sites"
        item.host = result.host or urlparse(result.final_url).netloc
        item.size_bytes = result.size_bytes if result.size_bytes and result.size_bytes > 0 else None
        final_path = Path(urlparse(result.final_url).path).name
        source_name = safe_filename(result.filename or final_path or item.source_filename or "download.bin")
        item.source_filename = source_name
        item.filename = source_name
        item.name = Path(source_name).stem or source_name
        previous_file = next(
            (
                entry
                for entry in self.history
                if entry.status == "Completed"
                and entry.filename
                and entry.filename.casefold() == source_name.casefold()
                and entry.output_path
                and Path(entry.output_path).is_file()
                and (
                    entry.size_bytes is None
                    or item.size_bytes is None
                    or entry.size_bytes == item.size_bytes
                )
            ),
            None,
        )
        if previous_file is not None:
            note = (
                f"Duplicate check: a file named “{previous_file.filename}” from a previous download "
                "exists. A new copy gets a unique name unless the link was already downloaded."
            )
            if previous_file.sha256:
                note += " SHA-256 will be compared after download."
            self._append_note(item, note)
        item.needs_resolve = False
        item.manual_action_required = False
        item.error = ""
        item.error_kind = ""
        item.next_attempt_at = 0.0
        item.finished_at = None
        item.status = "Paused" if was_paused else "Waiting"
        item.status_detail = (
            "Paused by user." if was_paused else "Resolved. Waiting for a download slot."
        )
        if result.signed_expiry is not None:
            self._append_note(item, "The resolved link has a limited lifetime. The queue will resolve it again if it expires.")
        self._save_state_locked()

    def _handle_resolve_result_locked(self, item: QueueItem, result: ResolveResult) -> None:
        if result.state is ResolveState.READY and result.final_url:
            self._apply_resolve_result_locked(item, result)
            log.info(
                "Queue resolved %s (%s) via %s",
                item.filename,
                format_size(item.size_bytes),
                redact_url(result.final_url),
            )
            return
        message = result.message or result.hint or "The link did not resolve to a direct file."
        hint = result.hint or ""
        if result.state is ResolveState.NEEDS_ACTION:
            self._handle_resolution_problem_locked(
                item, message, hint=hint, code="needs_action"
            )
        else:
            self._handle_resolution_problem_locked(item, message, hint=hint, code="resolve_failed")

    def _handle_resolution_problem_locked(
        self,
        item: QueueItem,
        message: str,
        *,
        hint: str = "",
        code: str = "",
    ) -> None:
        summary = sanitize_error_text(message or "The link could not be resolved.", limit=300)
        hint_clean = sanitize_error_text(hint, limit=280)
        kind, temporary, _manual = classify_error(summary + " " + hint_clean, code=code)
        if code == "needs_action" or kind in {"auth", "expired", "permanent", "manager", "disk"}:
            temporary = False
        now = time.time()
        item.error = summary
        item.error_kind = kind if not temporary else kind
        item.needs_resolve = True
        item.finished_at = now
        if temporary and self.settings.auto_retry and item.retry_count < self.settings.retry_limit:
            item.retry_count += 1
            delay = self.settings.retry_interval_seconds * (2.0 if kind == "rate_limit" else 1.0)
            delay = max(0.05, min(300.0, delay))
            item.status = "Waiting"
            item.next_attempt_at = now + delay
            item.manual_action_required = False
            item.status_detail = f"Retry {item.retry_count}/{self.settings.retry_limit} in {delay:g} s."
            self._append_note(
                item,
                f"Temporary error while resolving: {summary} Retry {item.retry_count}/{self.settings.retry_limit} in {delay:g} s.",
            )
            self._notify_locked(
                "interrupted",
                "Download interrupted",
                f"{item.name}: temporary error while resolving. Retry {item.retry_count}/{self.settings.retry_limit} in {delay:g} s.",
                item.id,
            )
            self._save_state_locked()
            return
        item.status = "Failed"
        item.manual_action_required = True
        item.status_detail = "Action needed" if code == "needs_action" else "Failed while resolving"
        full_error = summary
        if hint_clean:
            full_error += " " + hint_clean
        if code == "needs_action":
            item.error_kind = "needs_action"
        elif kind == "expired":
            item.error_kind = "expired"
        elif temporary:
            item.error_kind = kind
            full_error += " Retry limit reached."
        item.error = sanitize_error_text(full_error, limit=440)
        self._append_note(item, "Resolving failed: " + item.error)
        self._active.pop(item.id, None)
        self._notify_locked(
            "failed",
            "Download failed - action needed",
            f"{item.name}: {item.error}",
            item.id,
        )
        self._add_history_locked(item, "Failed", item.error)
        self._save_state_locked()
        self._check_queue_completed_locked()
        log.warning("Queue could not resolve %s: %s", item.id, item.error)
