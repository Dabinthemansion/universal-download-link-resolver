"""Local storage for benchmark history and manager preferences."""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from pathlib import Path
from typing import Mapping

from .benchmark import (
    CONNECTION_OPTIONS,
    DEFAULT_CONNECTIONS,
    DEFAULT_REPEATS,
    DEFAULT_SIZE_BYTES,
    DEFAULT_THROTTLE_BPS,
    HISTORY_LIMIT,
    REPEAT_OPTIONS,
    SIZE_OPTIONS,
    THROTTLE_OPTIONS,
    BenchmarkSession,
    benchmark_data_dir,
    session_from_dict,
    session_to_dict,
)
from .download_managers import get_manager, manager_ids

log = logging.getLogger(__name__)


class BenchmarkStoreError(Exception):
    """A user-facing storage problem."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _ids() -> tuple[str, ...]:
    return manager_ids()


def _choice(value: object, options: tuple[int, ...], default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value not in options:
        return default
    return value


def _sanitize_settings(raw: object) -> dict[str, object]:
    data = raw if isinstance(raw, dict) else {}
    valid_ids = set(_ids())
    handoff_ids = {
        manager_id
        for manager_id in valid_ids
        if get_manager(manager_id).capabilities.handoff
    }
    benchmark_ids = {
        manager_id
        for manager_id in valid_ids
        if get_manager(manager_id).capabilities.benchmark
    }
    paths: dict[str, str] = {}
    raw_paths = data.get("manager_paths")
    if isinstance(raw_paths, dict):
        for key, value in raw_paths.items():
            manager_id = str(key or "").strip().lower()
            text = str(value or "").strip() if isinstance(value, str) else ""
            if manager_id in handoff_ids and text:
                paths[manager_id] = text
    download_dir = data.get("download_dir")
    handoff = str(data.get("handoff_manager") or "fdm").strip().lower()
    if handoff not in handoff_ids:
        handoff = "fdm"
    raw_selected = data.get("benchmark_managers")
    selected: list[str] | None
    if isinstance(raw_selected, list):
        selected = []
        for item in raw_selected:
            manager_id = str(item or "").strip().lower()
            if manager_id in benchmark_ids and manager_id not in selected:
                selected.append(manager_id)
    else:
        selected = None
    return {
        "manager_paths": paths,
        "download_dir": download_dir.strip() if isinstance(download_dir, str) else "",
        "handoff_manager": handoff,
        "benchmark_managers": selected,
        "size_bytes": _choice(data.get("size_bytes"), SIZE_OPTIONS, DEFAULT_SIZE_BYTES),
        "throttle_bps": _choice(data.get("throttle_bps"), THROTTLE_OPTIONS, DEFAULT_THROTTLE_BPS),
        "connections": _choice(data.get("connections"), CONNECTION_OPTIONS, DEFAULT_CONNECTIONS),
        "repeats": _choice(data.get("repeats"), REPEAT_OPTIONS, DEFAULT_REPEATS),
        "delete_files": bool(data.get("delete_files", True)),
    }


class BenchmarkStore:
    """Read and write history.json and settings.json in the benchmark folder."""

    def __init__(self, root: str | os.PathLike[str] | None = None):
        self.root = Path(root) if root is not None else benchmark_data_dir()
        self.history_path = self.root / "history.json"
        self.settings_path = self.root / "settings.json"
        self.downloads_root = (self.root / "downloads").resolve()

    # ------------------------------------------------------------ helpers
    def _atomic_write(self, target: Path, payload: object) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            text = json.dumps(payload, ensure_ascii=False, indent=1)
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{target.name}.", suffix=".tmp", dir=str(self.root)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(text)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_name, target)
            except Exception:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise BenchmarkStoreError(
                f"The benchmark file could not be saved: {target.name}."
            ) from exc

    # ------------------------------------------------------------- history
    def load_history(self) -> list[BenchmarkSession]:
        """Return saved sessions, newest first. Bad entries are skipped."""
        try:
            text = self.history_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError:
            log.warning("Benchmark history could not be read.", exc_info=True)
            return []
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            log.warning("Benchmark history file is not valid JSON; ignoring it.")
            return []
        raw_sessions: object
        if isinstance(data, dict):
            raw_sessions = data.get("sessions", [])
        else:
            raw_sessions = data
        if not isinstance(raw_sessions, list):
            return []
        sessions: list[BenchmarkSession] = []
        for raw in raw_sessions[:HISTORY_LIMIT]:
            if not isinstance(raw, dict):
                continue
            try:
                session = session_from_dict(raw)
            except (KeyError, TypeError, ValueError):
                continue
            if session.session_id:
                sessions.append(session)
        return sessions

    def save_history(self, sessions: list[BenchmarkSession]) -> None:
        payload = {
            "version": 1,
            "sessions": [session_to_dict(item) for item in sessions[:HISTORY_LIMIT]],
        }
        self._atomic_write(self.history_path, payload)

    def add_session(self, session: BenchmarkSession) -> list[BenchmarkSession]:
        sessions = self.load_history()
        sessions = [item for item in sessions if item.session_id != session.session_id]
        sessions.insert(0, session)
        sessions = sessions[:HISTORY_LIMIT]
        self.save_history(sessions)
        return sessions

    # ------------------------------------------------------------ settings
    def load_settings(self) -> dict[str, object]:
        defaults: dict[str, object] = {
            "manager_paths": {},
            "download_dir": "",
            "handoff_manager": "fdm",
            "benchmark_managers": None,
            "size_bytes": DEFAULT_SIZE_BYTES,
            "throttle_bps": DEFAULT_THROTTLE_BPS,
            "connections": DEFAULT_CONNECTIONS,
            "repeats": DEFAULT_REPEATS,
            "delete_files": True,
        }
        try:
            text = self.settings_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return defaults
        except OSError:
            return defaults
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            return defaults
        return _sanitize_settings(data)

    def save_settings(self, settings: Mapping[str, object]) -> dict[str, object]:
        sanitized = _sanitize_settings(dict(settings))
        self._atomic_write(self.settings_path, sanitized)
        return sanitized

    # -------------------------------------------------------- kept files
    def delete_session_files(self, session_id: str) -> BenchmarkSession | None:
        """Delete kept downloaded files for one session and update history."""
        sessions = self.load_history()
        target_session: BenchmarkSession | None = None
        target_index = -1
        for index, session in enumerate(sessions):
            if session.session_id == session_id:
                target_session = session
                target_index = index
                break
        if target_session is None:
            return None
        if not target_session.files_kept or not target_session.files_dir:
            return target_session
        candidate = Path(target_session.files_dir)
        try:
            resolved = candidate.resolve()
            resolved.relative_to(self.downloads_root)
        except (OSError, ValueError) as exc:
            raise BenchmarkStoreError(
                "Refusing to delete a folder that is outside the benchmark downloads folder."
            ) from exc
        if resolved == self.downloads_root:
            raise BenchmarkStoreError(
                "Refusing to delete the benchmark downloads root folder."
            )
        try:
            if resolved.exists():
                if not resolved.is_dir():
                    raise BenchmarkStoreError(
                        "The saved benchmark file path is not a folder."
                    )
                shutil.rmtree(resolved)
        except BenchmarkStoreError:
            raise
        except OSError as exc:
            raise BenchmarkStoreError(
                "The kept benchmark files could not be deleted. Close any program using them and try again."
            ) from exc
        target_session.files_kept = False
        target_session.files_deleted = True
        target_session.files_dir = None
        sessions[target_index] = target_session
        try:
            self.save_history(sessions)
        except BenchmarkStoreError:
            log.warning("Kept files were deleted but history could not be updated.", exc_info=True)
        return target_session
