"""Single source of truth for manager-specific queue and UI rules.

The rule table below is the only place that lists manager IDs for queue pause,
untracked handoff, speed limits, queue driver choice, output ownership and
benchmark settings.  ``ManagerCapabilities.for_manager()`` copies these values
into each adapter, and the queue, worker and UI modules ask the helper
functions here instead of keeping private manager-ID lists.

``MANAGER_RULES`` is kept in manager display order.  A manager ID that is
missing from the table cannot construct its capabilities or queue driver, so a
new manager cannot be added with half of its queue or benchmark rules missing.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .base import ManagerError

DEFAULT_HANDOFF_MANAGER = "fdm"
DEFAULT_QUEUE_MANAGER = "aria2"

# Driver kinds implemented by queue_drivers.create_queue_driver().  Validation
# rejects a rule whose flags the selected driver kind cannot honor.
QUEUE_DRIVER_KINDS = frozenset(
    {"aria2", "aria2next", "xdm", "idm", "jdownloader", "motrix", "fdm", "handoff"}
)
PAUSE_DRIVER_KINDS = frozenset({"aria2", "aria2next", "motrix"})
SPEED_LIMIT_DRIVER_KINDS = frozenset({"aria2", "aria2next"})
UNTRACKED_DRIVER_KINDS = frozenset({"fdm", "handoff"})
EXTERNAL_DRIVER_KINDS = frozenset({"fdm", "idm", "jdownloader", "handoff"})


@dataclass(frozen=True)
class ManagerRules:
    """Manager-specific behavior shared by the queue, worker and UI."""

    handoff: bool
    benchmark: bool
    queue_pause: bool
    speed_limit: bool
    untracked_handoff: bool
    queue_external: bool
    queue_driver: str
    queue_pause_keeps_task: bool = False
    folderwatch_tracking: bool = False
    planned_path_note: str = ""


MANAGER_RULES: dict[str, ManagerRules] = {
    "fdm": ManagerRules(
        handoff=True,
        benchmark=False,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=True,
        queue_external=True,
        queue_driver="fdm",
        planned_path_note=(
            "Free Download Manager chooses its own folder and filename; "
            "the shown path is a plan only."
        ),
    ),
    "idm": ManagerRules(
        handoff=True,
        benchmark=True,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=False,
        queue_external=True,
        queue_driver="idm",
    ),
    "aria2": ManagerRules(
        handoff=True,
        benchmark=True,
        queue_pause=True,
        speed_limit=True,
        untracked_handoff=False,
        queue_external=False,
        queue_driver="aria2",
    ),
    "jdownloader": ManagerRules(
        handoff=True,
        benchmark=True,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=False,
        queue_external=True,
        queue_driver="jdownloader",
        folderwatch_tracking=True,
    ),
    "motrix": ManagerRules(
        handoff=True,
        benchmark=True,
        queue_pause=True,
        speed_limit=False,
        untracked_handoff=False,
        queue_external=False,
        queue_driver="motrix",
        queue_pause_keeps_task=True,
    ),
    "rayburst": ManagerRules(
        handoff=True,
        benchmark=False,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=True,
        queue_external=True,
        queue_driver="handoff",
    ),
    "abdm": ManagerRules(
        handoff=True,
        benchmark=False,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=True,
        queue_external=True,
        queue_driver="handoff",
    ),
    "gopeed": ManagerRules(
        handoff=True,
        benchmark=True,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=True,
        queue_external=True,
        queue_driver="handoff",
    ),
    "brisk": ManagerRules(
        handoff=True,
        benchmark=False,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=True,
        queue_external=True,
        queue_driver="handoff",
    ),
    "plexo": ManagerRules(
        handoff=True,
        benchmark=False,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=True,
        queue_external=True,
        queue_driver="handoff",
    ),
    "xdm": ManagerRules(
        handoff=True,
        benchmark=True,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=False,
        queue_external=False,
        queue_driver="xdm",
    ),
    "aria2next": ManagerRules(
        handoff=True,
        benchmark=True,
        queue_pause=True,
        speed_limit=True,
        untracked_handoff=False,
        queue_external=False,
        queue_driver="aria2next",
    ),
    "varia": ManagerRules(
        handoff=True,
        benchmark=False,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=True,
        queue_external=True,
        queue_driver="handoff",
    ),
    "surge": ManagerRules(
        handoff=True,
        benchmark=False,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=True,
        queue_external=True,
        queue_driver="handoff",
    ),
    "cyberdrop": ManagerRules(
        handoff=True,
        benchmark=False,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=True,
        queue_external=True,
        queue_driver="handoff",
    ),
    "downthemall": ManagerRules(
        handoff=False,
        benchmark=False,
        queue_pause=False,
        speed_limit=False,
        untracked_handoff=False,
        queue_external=False,
        queue_driver="",
    ),
}


def _key(manager_id: str) -> str:
    return str(manager_id or "").strip().lower()


def _validate_rule(key: str, rule: ManagerRules) -> None:
    def fail(message: str) -> None:
        raise ManagerError(
            f"Invalid rules for download manager {key!r}: {message}",
            code="invalid_manager_rules",
        )

    kind = rule.queue_driver
    if kind and kind not in QUEUE_DRIVER_KINDS:
        fail(f"unknown queue driver kind {kind!r}")
    if not rule.handoff:
        if (
            kind
            or rule.benchmark
            or rule.queue_pause
            or rule.queue_pause_keeps_task
            or rule.speed_limit
            or rule.untracked_handoff
            or rule.queue_external
            or rule.folderwatch_tracking
        ):
            fail("a copy-only manager cannot use queue or benchmark rules")
        return
    if not kind:
        fail("a handoff manager needs a queue driver kind")
    if rule.queue_pause and kind not in PAUSE_DRIVER_KINDS:
        fail(f"queue driver {kind!r} has no pause support")
    if rule.queue_pause_keeps_task and not rule.queue_pause:
        fail("queue_pause_keeps_task requires queue_pause")
    if rule.speed_limit and kind not in SPEED_LIMIT_DRIVER_KINDS:
        fail(f"queue driver {kind!r} has no speed limit support")
    if rule.folderwatch_tracking and (kind != "jdownloader" or rule.untracked_handoff):
        fail("folderwatch_tracking requires the tracked JDownloader driver")
    if rule.untracked_handoff != (kind in UNTRACKED_DRIVER_KINDS):
        fail("untracked_handoff does not match the queue driver kind")
    if rule.queue_external != (kind in EXTERNAL_DRIVER_KINDS):
        fail("queue_external does not match the queue driver kind")


def validate_manager_rules(manager_id: str) -> ManagerRules:
    """Return the rule after checking that its driver kind can honor it."""
    key = _key(manager_id)
    rule = MANAGER_RULES.get(key)
    if rule is None:
        raise ManagerError(
            f"Unknown download manager: {manager_id!r}", code="unknown_manager"
        )
    _validate_rule(key, rule)
    return rule


def manager_rules(manager_id: str) -> ManagerRules:
    """Return the validated shared rules for one registered manager."""
    return validate_manager_rules(manager_id)


def manager_ids_in_rule_order() -> tuple[str, ...]:
    """Return all manager IDs in the shared rule table's display order."""
    return tuple(MANAGER_RULES)


def _known_rules(manager_id: str) -> ManagerRules | None:
    return MANAGER_RULES.get(_key(manager_id))


def manager_can_handoff(manager_id: str) -> bool:
    rule = _known_rules(manager_id)
    return bool(rule and rule.handoff)


def manager_can_benchmark(manager_id: str) -> bool:
    rule = _known_rules(manager_id)
    return bool(rule and rule.benchmark)


def manager_ids_for_handoff() -> tuple[str, ...]:
    return tuple(mid for mid, rule in MANAGER_RULES.items() if rule.handoff)


def manager_ids_for_queue() -> tuple[str, ...]:
    """Return ids of managers that can receive queue handoffs, in display order."""
    return manager_ids_for_handoff()


def manager_ids_for_benchmark() -> tuple[str, ...]:
    return tuple(mid for mid, rule in MANAGER_RULES.items() if rule.benchmark)


def manager_ids_for_speed_limit() -> tuple[str, ...]:
    return tuple(mid for mid, rule in MANAGER_RULES.items() if rule.speed_limit)


def default_handoff_manager() -> str:
    rule = MANAGER_RULES.get(DEFAULT_HANDOFF_MANAGER)
    if rule is not None and rule.handoff:
        return DEFAULT_HANDOFF_MANAGER
    choices = manager_ids_for_handoff()
    return choices[0] if choices else ""


def manager_supports_queue_pause(manager_id: str) -> bool:
    rule = _known_rules(manager_id)
    return bool(rule and rule.queue_pause)


def manager_supports_speed_limit(manager_id: str) -> bool:
    rule = _known_rules(manager_id)
    return bool(rule and rule.speed_limit)


def manager_queue_pause_keeps_task(manager_id: str) -> bool:
    rule = _known_rules(manager_id)
    return bool(rule and rule.queue_pause and rule.queue_pause_keeps_task)


def manager_planned_path_note(manager_id: str) -> str:
    rule = _known_rules(manager_id)
    return rule.planned_path_note if rule is not None else ""


def manager_keeps_output_reserved(manager_id: str) -> bool:
    """True when a planned path must stay reserved after cancel or failure.

    External managers may still be writing their own file, and untracked
    handoffs never confirm completion.
    """
    rule = _known_rules(manager_id)
    return bool(
        rule and rule.queue_driver and (rule.untracked_handoff or rule.queue_external)
    )


def manager_cleans_partials(manager_id: str) -> bool:
    """True when the queue owns the download process and may delete its partials."""
    rule = _known_rules(manager_id)
    return bool(
        rule
        and rule.queue_driver
        and not rule.untracked_handoff
        and not rule.queue_external
    )


def manager_queue_driver_kind(manager_id: str) -> str:
    rule = _known_rules(manager_id)
    return rule.queue_driver if rule is not None else ""


def _folderwatch_ready(executable: Path | None) -> bool:
    if executable is None:
        return False
    try:
        from .jdownloader import folderwatch_dir

        return folderwatch_dir(executable).is_dir()
    except (OSError, ValueError):
        return False


def manager_tracks_output(
    manager_id: str, *, executable: Path | None = None
) -> bool:
    """Return True when the queue can track progress and completion.

    JDownloader 2 is tracked only when its FolderWatch folder exists next to
    the executable; other managers use the static table value.
    """
    rule = _known_rules(manager_id)
    if rule is None:
        return True
    if rule.untracked_handoff:
        return False
    if rule.folderwatch_tracking:
        return _folderwatch_ready(executable)
    return True


def manager_is_untracked_handoff(
    manager_id: str, *, executable: Path | None = None
) -> bool:
    return not manager_tracks_output(manager_id, executable=executable)
