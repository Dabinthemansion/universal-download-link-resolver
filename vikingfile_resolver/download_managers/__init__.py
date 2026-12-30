"""Download-manager detection, URL handoff and benchmark integration.

Each supported manager lives in its own module. Managers declare what their
documented command-line interface supports; the app never pretends a handoff or
benchmark worked when the manager does not offer a supported way to do it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from .abdm import AbdmManager
from .aria2 import Aria2Manager
from .aria2next import Aria2NextManager
from .base import (
    BenchmarkDriver,
    DownloadManager,
    DownloadTask,
    HandoffResult,
    ManagerCapabilities,
    ManagerDetection,
    ManagerError,
    ManagerInfo,
    ProcessBenchmarkDriver,
    ensure_directory,
    parse_header_input,
    sanitize_error_text,
    sanitize_filename,
    sanitize_headers,
    shared_path_scan,
    validate_download_url,
)
from .brisk import BriskManager
from .cyberdrop import CyberdropManager
from .downthemall import DownThemAllManager
from .fdm import FdmManager
from .gopeed import GopeedManager
from .idm import IdmManager
from .jdownloader import JDownloaderManager
from .motrix import MotrixManager
from .plexo import PlexoManager
from .rayburst import RayburstManager
from .surge import SurgeManager
from .varia import VariaManager
from .xdm import XdmManager
from .rules import manager_ids_for_handoff, manager_ids_in_rule_order

_MANAGERS: tuple[DownloadManager, ...] = (
    FdmManager(),
    IdmManager(),
    Aria2Manager(),
    JDownloaderManager(),
    MotrixManager(),
    RayburstManager(),
    AbdmManager(),
    GopeedManager(),
    BriskManager(),
    PlexoManager(),
    XdmManager(),
    Aria2NextManager(),
    VariaManager(),
    SurgeManager(),
    CyberdropManager(),
    DownThemAllManager(),
)

_ORDER = manager_ids_in_rule_order()
_REGISTERED_IDS = tuple(manager.id for manager in _MANAGERS)
if _REGISTERED_IDS != _ORDER:
    raise RuntimeError(
        "Download manager adapters do not match MANAGER_RULES order: "
        f"adapters={_REGISTERED_IDS!r}, rules={_ORDER!r}"
    )


def manager_ids() -> tuple[str, ...]:
    """Return supported manager ids in display order."""
    return _ORDER


def managers() -> tuple[DownloadManager, ...]:
    """Return all download-manager adapters in display order."""
    return _MANAGERS


def handoff_manager_ids() -> tuple[str, ...]:
    """Return ids of managers that can receive a URL from this app."""
    return manager_ids_for_handoff()


def get_manager(manager_id: str) -> DownloadManager:
    """Return the adapter for *manager_id*, or raise ManagerError."""
    wanted = (manager_id or "").strip().lower()
    for manager in _MANAGERS:
        if manager.id == wanted:
            return manager
    raise ManagerError(f"Unknown download manager: {manager_id!r}", code="unknown_manager")


def manager_display_name(manager_id: str) -> str:
    """Return the manager name with an untested marker when it is not live-verified."""
    try:
        manager = get_manager(manager_id)
    except ManagerError:
        return manager_id
    if (
        not manager.capabilities.live_verified
        and (manager.capabilities.handoff or manager.capabilities.benchmark)
    ):
        return f"{manager.name} (untested)"
    return manager.name


def _manual_path(value: object) -> Path | None:
    if value is None:
        return None
    text = str(value).strip().strip('"')
    if not text:
        return None
    try:
        return Path(text).expanduser()
    except (OSError, ValueError):
        return None


def get_manager_info(
    manager_id: str,
    *,
    manual_path: str | None = None,
    env: Mapping[str, str] | None = None,
    use_registry: bool = True,
) -> ManagerInfo:
    """Detect one manager, preferring a valid manual executable path."""
    manager = get_manager(manager_id)
    detection = manager.detection_detail(env=env, use_registry=use_registry)
    detected_path = detection.path
    manual = _manual_path(manual_path)
    note = detection.note or manager.capabilities.note

    if not manager.capabilities.handoff:
        return ManagerInfo(
            id=manager.id,
            name=manager.name,
            capabilities=manager.capabilities,
            detected_path=detected_path,
            executable=None,
            source=(
                "detected"
                if detected_path is not None
                else ("manual" if manual is not None else "missing")
            ),
            installed=detected_path is not None,
            ready=False,
            message=(
                detection.note
                or manager.capabilities.note
                or f"{manager.name} cannot receive URLs from this app."
            ),
            note=note,
        )

    if manual is not None:
        try:
            is_file = manual.is_file()
        except OSError:
            is_file = False
        if is_file:
            return ManagerInfo(
                id=manager.id,
                name=manager.name,
                capabilities=manager.capabilities,
                detected_path=detected_path,
                executable=manual,
                source="manual",
                installed=True,
                ready=True,
                message="Using the configured program path.",
                note=note,
            )
        return ManagerInfo(
            id=manager.id,
            name=manager.name,
            capabilities=manager.capabilities,
            detected_path=detected_path,
            executable=None,
            source="manual",
            installed=detected_path is not None,
            ready=False,
            message=(
                f"The configured path for {manager.name} does not point to a file. "
                "Choose the program again or clear the path to use automatic detection."
            ),
            note=note,
        )

    if detected_path is not None and detection.usable:
        return ManagerInfo(
            id=manager.id,
            name=manager.name,
            capabilities=manager.capabilities,
            detected_path=detected_path,
            executable=detected_path,
            source="detected",
            installed=True,
            ready=True,
            message="Detected automatically.",
            note=note,
        )

    if detected_path is not None:
        return ManagerInfo(
            id=manager.id,
            name=manager.name,
            capabilities=manager.capabilities,
            detected_path=detected_path,
            executable=None,
            source="detected",
            installed=True,
            ready=False,
            message=detection.note or f"{manager.name} is installed but cannot be used yet.",
            note=note,
        )

    return ManagerInfo(
        id=manager.id,
        name=manager.name,
        capabilities=manager.capabilities,
        detected_path=None,
        executable=None,
        source="missing",
        installed=False,
        ready=False,
        message=detection.note or f"{manager.name} was not found on this computer.",
        note=note,
    )


def list_manager_info(
    *,
    manual_paths: Mapping[str, str] | None = None,
    env: Mapping[str, str] | None = None,
    use_registry: bool = True,
) -> list[ManagerInfo]:
    """Detect every manager, applying per-manager manual paths."""
    paths = manual_paths or {}
    with shared_path_scan(env):
        return [
            get_manager_info(
                manager_id,
                manual_path=paths.get(manager_id),
                env=env,
                use_registry=use_registry,
            )
            for manager_id in _ORDER
        ]


def send_with_manager(
    manager_id: str,
    task: DownloadTask,
    *,
    manual_path: str | None = None,
    env: Mapping[str, str] | None = None,
    use_registry: bool = True,
) -> HandoffResult:
    """Send *task* to one manager using its supported interface."""
    manager = get_manager(manager_id)
    if not manager.capabilities.handoff:
        raise ManagerError(
            f"{manager.name} does not support URL handoff through this app.",
            code="handoff_unsupported",
        )
    info = get_manager_info(
        manager_id, manual_path=manual_path, env=env, use_registry=use_registry
    )
    if not info.ready or info.executable is None:
        raise ManagerError(
            info.message,
            hint=(
                "Set the program path in the Download managers card, or use Copy URL "
                "and add the link in the manager yourself."
            ),
            code="manager_unavailable",
        )
    return manager.send(task, executable=info.executable, env=env)


__all__ = [
    "BenchmarkDriver",
    "DownloadManager",
    "DownloadTask",
    "HandoffResult",
    "ManagerCapabilities",
    "ManagerDetection",
    "ManagerError",
    "ManagerInfo",
    "ProcessBenchmarkDriver",
    "ensure_directory",
    "get_manager",
    "get_manager_info",
    "handoff_manager_ids",
    "list_manager_info",
    "manager_display_name",
    "manager_ids",
    "managers",
    "parse_header_input",
    "sanitize_error_text",
    "sanitize_filename",
    "sanitize_headers",
    "send_with_manager",
    "validate_download_url",
]
