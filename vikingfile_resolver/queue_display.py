"""Queue panel display data and pure view helpers.

The Queue panel is a Tk view over ``DownloadQueue``. This module holds the
presentation data it needs (fonts, option lists, label maps, tone maps) and
the pure functions that turn queue items and snapshots into row text, bar
values, badge titles and drag-drop indexes. Nothing here imports Tk, so the
view logic can be tested without a display.
"""

from __future__ import annotations

from typing import Sequence

from .download_managers import manager_display_name
from .queue_models import (
    AUTO_MANAGER,
    MANAGER_ORDER,
    QUEUE_STATUSES,
    QueueItem,
    QueueView,
    format_eta,
    format_speed,
)
from .theme import FONT_DISPLAY, FONT_MONO, FONT_UI

UI_FONT = FONT_UI
MONO_FONT = FONT_MONO
DISPLAY_FONT = FONT_DISPLAY

FILTER_OPTIONS = ("All",) + QUEUE_STATUSES
AUTO_MANAGER_LABEL = "Auto (recommended)"
MANAGER_TO_LABEL = {key: manager_display_name(key) for key in MANAGER_ORDER}
MANAGER_OPTION_LABELS = (AUTO_MANAGER_LABEL,) + tuple(MANAGER_TO_LABEL[key] for key in MANAGER_ORDER)
LABEL_TO_MANAGER = {value: key for key, value in MANAGER_TO_LABEL.items()}
LABEL_TO_MANAGER[AUTO_MANAGER_LABEL] = AUTO_MANAGER
ROUTING_PREFERENCE_LABELS = {
    "balanced": "Balanced",
    "speed": "Prefer measured speed",
    "resume": "Prefer resume support",
}
ROUTING_LABEL_TO_PREFERENCE = {value: key for key, value in ROUTING_PREFERENCE_LABELS.items()}
STATUS_TONES = {
    "Waiting": ("info_bg", "info_border", "info_fg"),
    "Resolving": ("info_bg", "info_border", "info_fg"),
    "Downloading": ("success_bg", "success_border", "success_fg"),
    "Paused": ("paused_bg", "paused_border", "paused_fg"),
    "Completed": ("success_bg", "success_border", "success_fg"),
    "Failed": ("error_bg", "error_border", "error_fg"),
    "Cancelled": ("cancelled_bg", "cancelled_border", "cancelled_fg"),
}
NOTIFICATION_TONES = {
    "started": ("info_bg", "info_border", "info_fg"),
    "completed": ("success_bg", "success_border", "success_fg"),
    "failed": ("error_bg", "error_border", "error_fg"),
    "interrupted": ("warning_bg", "warning_border", "warning_fg"),
    "resumed": ("info_bg", "info_border", "info_fg"),
    "queue_completed": ("success_bg", "success_border", "success_fg"),
}
NOTIFICATION_PREFS = (
    ("started", "Download started"),
    ("completed", "Download completed"),
    ("failed", "Download failed"),
    ("interrupted", "Download interrupted"),
    ("resumed", "Download resumed"),
    ("queue_completed", "Queue completed"),
)
RETRY_LIMIT_OPTIONS = ("0", "1", "2", "3", "5")
RETRY_INTERVAL_OPTIONS = ("5", "10", "30", "60")
CONNECTION_OPTIONS = ("1", "2", "4", "8", "16")
SIMULTANEOUS_OPTIONS = ("1", "2", "3", "4", "5", "6", "8")
HOST_OPTIONS = ("1", "2", "3")

RAIL_COLOR_KEYS = {
    "Downloading": "accent",
    "Resolving": "info",
    "Waiting": "cyan",
    "Paused": "warning",
    "Completed": "success",
    "Failed": "error",
}
TRACKED_STATUSES = ("Downloading", "Paused", "Waiting", "Resolving")


def filter_items(items: Sequence[QueueItem], query: str = "", status_filter: str = "All") -> list[QueueItem]:
    """Return the queue items shown for a search query and a status filter."""
    needle = str(query or "").strip().lower()
    result: list[QueueItem] = []
    for item in items:
        if status_filter != "All" and item.status != status_filter:
            continue
        if needle:
            haystack = " ".join(
                [
                    item.name,
                    item.filename,
                    item.provider,
                    item.host,
                    item.manager_id,
                    manager_display_name(item.manager_id) if item.manager_id else "",
                    item.status,
                ]
            ).lower()
            if needle not in haystack:
                continue
        result.append(item)
    return result


def row_signature(item: QueueItem) -> tuple[object, ...]:
    """Fields that require a full row rebuild when they change."""
    return (
        item.id,
        item.status,
        item.manager_id,
        item.priority,
        item.error,
        item.status_detail,
        item.filename,
        item.source_filename,
        item.size_bytes,
        item.provider,
        item.notes[-1] if item.notes else "",
    )


def rail_color_key(status: str) -> str:
    """Palette role for the status rail on a row."""
    return RAIL_COLOR_KEYS.get(status, "text_dim")


def detail_for(item: QueueItem) -> tuple[str, str]:
    """Return the detail line text and its palette role for one row."""
    if item.error:
        text = item.error
        if item.manual_action_required and "manual" not in text.lower() and "action" not in text.lower():
            text += " Manual action needed."
        return text, "error_fg"
    if item.status in {"Downloading", "Resolving"}:
        return item.status_detail, "muted"
    if item.notes:
        return item.notes[-1], "muted"
    return item.status_detail, "muted"


def bar_fraction(status: str, percent: float | None) -> float:
    """Progress bar fill for a row: failed stays empty, completed is full."""
    if status == "Failed":
        return 0.0
    if status == "Completed":
        return 1.0
    return max(0.0, min(1.0, (percent or 0.0) / 100.0))


def bar_color_key(status: str) -> str:
    """Palette role for the progress bar color of a row."""
    if status == "Completed":
        return "success_fg"
    if status == "Failed":
        return "error_fg"
    return "accent"


def percent_text(status: str, percent: float | None) -> str:
    """Percent label for a row: a failed item shows FAILED, never 100%."""
    if status == "Failed":
        return "FAILED"
    if percent is None:
        return "—"
    # Round down so an item that is not completed never shows 100%.
    return f"{int(max(0.0, percent))}%"


def speed_text(item: QueueItem) -> str:
    """Speed and ETA readout for a row."""
    if item.status in TRACKED_STATUSES:
        if item.tracking:
            return f"Speed {format_speed(item.speed_mib_s)} · ETA {format_eta(item.eta_seconds)}"
        return "Speed — · ETA —"
    if item.status == "Completed":
        return f"Completed · {format_speed(0)}"
    return ""


def drag_target_index(ids: Sequence[str], dragged: str, target_id: str, below: bool) -> int | None:
    """Insertion index after removing the dragged item, for a drop on another row."""
    if dragged == target_id or dragged not in ids or target_id not in ids:
        return None
    old_index = ids.index(dragged)
    target_index = ids.index(target_id)
    if old_index < target_index:
        return target_index if below else target_index - 1
    return target_index + 1 if below else target_index


def overall_title(view: QueueView) -> str:
    """Title line for the dashboard overview of a queue snapshot."""
    total = len(view.items)
    active = view.active_count + view.resolving_count
    if total == 0:
        return "No downloads in the queue"
    if active:
        return f"Downloading · {active} active, {view.completed_count} completed"
    if view.waiting_count:
        return f"Queued · {view.waiting_count} waiting"
    if view.paused_count:
        return f"Paused · {view.paused_count} paused"
    if view.failed_count:
        return f"Queue finished with {view.failed_count} failed"
    return "Queue finished"


def overview_badge(view: QueueView) -> str:
    """Short badge text for the dashboard overview of a queue snapshot."""
    total = len(view.items)
    active = view.active_count + view.resolving_count
    if active:
        return "ACTIVE"
    if view.paused_count and view.waiting_count == 0:
        return "PAUSED"
    if view.waiting_count:
        return "QUEUED"
    if total and view.completed_count == total:
        return "COMPLETE"
    return "IDLE"


def status_strip_parts(view: QueueView) -> list[tuple[int, str]]:
    """Non-zero status counts for the strip, as (count, palette role) pairs."""
    active = view.active_count + view.resolving_count
    parts = [
        (active, "accent"),
        (view.waiting_count, "cyan"),
        (view.paused_count, "warning"),
        (view.completed_count, "success"),
        (view.failed_count, "error"),
    ]
    return [(count, role) for count, role in parts if count > 0]
