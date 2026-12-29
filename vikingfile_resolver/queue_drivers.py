"""Download-manager drivers used by the Smart Download Queue.

Each driver wraps one documented manager interface. A driver reports only what
that interface can really report: aria2c, Aria2 Next and Motrix have controllable
tasks, XDM, IDM and JDownloader FolderWatch are tracked from the target file,
and FDM, JDownloader's LinkGrabber fallback and handoff-only managers are never
reported as completed by the queue.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import IO, Mapping, Sequence

from .child_env import clean_child_environment
from .download_managers import DownloadTask, ManagerError, get_manager
from .download_managers.base import (
    ProcessBenchmarkDriver,
    _creationflags_no_window,
    ensure_directory,
    measure_downloaded_bytes,
    sanitize_error_text,
    sanitize_filename,
    validate_download_url,
)
from .download_managers.idm import _idm_running, build_idm_command
from .download_managers.rules import (
    manager_cleans_partials,
    manager_queue_driver_kind,
    manager_supports_queue_pause,
    manager_tracks_output,
    validate_manager_rules,
)
from .download_managers.jdownloader import (
    build_jdownloader_cli_command,
    folderwatch_dir,
    write_crawljob,
    build_crawljob_text,
)
from .download_managers.motrix import (
    MotrixManager,
    _extract_json,
    _raise_for_cli_code,
    parse_motrix_task_id,
)
from .download_managers.xdm import build_xdm_command
from .fdm import FdmError, open_in_fdm


class QueueDriver:
    """Common interface for one queue download task."""

    manager_id: str = ""
    tracks_progress: bool = True
    tracks_completion: bool = True
    untracked: bool = False
    supports_pause: bool = False
    supports_resume: bool = False
    supports_cancel: bool = False
    cleanup_on_cancel: bool = False
    requires_completion_state: bool = False
    task_id: str = ""

    def __init__(self, output_path: Path | None = None):
        self.output_path = Path(output_path) if output_path is not None else None
        self._notes: list[str] = []

    def add_note(self, note: str) -> None:
        if note and note not in self._notes:
            self._notes.append(note)

    def notes(self) -> tuple[str, ...]:
        return tuple(self._notes)

    def start(self) -> None:
        raise NotImplementedError

    def poll(self) -> tuple[str, str | None]:
        """Return ("running", None), ("completed", None) or ("failed", message)."""
        raise NotImplementedError

    def pause(self) -> None:
        raise ManagerError(
            "This download manager does not support pausing a queue task.",
            code="pause_unsupported",
        )

    def resume(self) -> None:
        raise ManagerError(
            "This download manager does not support resuming a queue task.",
            code="resume_unsupported",
        )

    def cancel(self) -> None:
        raise ManagerError(
            "This download manager does not support cancelling a queue task.",
            code="cancel_unsupported",
        )

    def close(self) -> None:
        return


# --------------------------------------------------------------------- aria2c
def build_aria2_queue_command(
    executable: str | os.PathLike[str],
    url: str,
    *,
    download_dir: str | os.PathLike[str],
    filename: str,
    connections: int = 4,
    max_download_limit_kib: int = 0,
) -> list[str]:
    checked_url = validate_download_url(url)
    directory = ensure_directory(download_dir)
    if (
        isinstance(connections, bool)
        or not isinstance(connections, int)
        or not 1 <= connections <= 16
    ):
        raise ManagerError("Connection count must be between 1 and 16.", code="bad_connections")
    if (
        isinstance(max_download_limit_kib, bool)
        or not isinstance(max_download_limit_kib, int)
        or max_download_limit_kib < 0
    ):
        raise ManagerError(
            "The aria2c speed limit must be a non-negative number of KiB/s.",
            code="bad_speed_limit",
        )
    safe_name = sanitize_filename(filename)
    command = [
        str(executable),
        "--no-conf=true",
        f"--dir={directory}",
        f"--out={safe_name}",
        f"--split={connections}",
        f"--max-connection-per-server={connections}",
        "--min-split-size=1M",
        "--piece-length=1M",
        "--continue=true",
        "--auto-file-renaming=false",
        "--allow-overwrite=false",
        "--auto-save-interval=1",
        "--file-allocation=none",
        "--retry-wait=1",
        "--max-tries=1",
        "--timeout=15",
        "--connect-timeout=15",
        "--no-proxy=127.0.0.1,localhost,::1",
        "--console-log-level=warn",
        "--summary-interval=0",
        "--show-console-readout=false",
        "--download-result=hide",
    ]
    if max_download_limit_kib > 0:
        command.append(f"--max-download-limit={max_download_limit_kib * 1024}")
    command.append(checked_url)
    return command


class Aria2QueueDriver(ProcessBenchmarkDriver):
    manager_id = "aria2"
    tracks_progress = True
    tracks_completion = True
    supports_pause = True
    supports_resume = True
    supports_cancel = True
    cleanup_on_cancel = True
    requires_completion_state = True

    def __init__(
        self,
        command: Sequence[str],
        *,
        output_path: Path,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        manager_id: str = "aria2",
        program_label: str = "aria2c",
    ):
        super().__init__(
            command,
            output_path=output_path,
            program_label=program_label,
            needs_process_exit=True,
            cwd=cwd,
            env=env,
        )
        self.manager_id = manager_id
        self._program_label = program_label
        self.add_note(
            f"{program_label} is controlled by the queue: pause stops it safely, and resume uses --continue=true."
        )

    def poll(self) -> tuple[str, str | None]:
        if self.process is None:
            return "failed", f"{self._program_label} is not running."
        state, message = super().poll()
        if state == "exited":
            return "completed", None
        return state, message

    def pause(self) -> None:
        if self.process is None:
            return
        self._stop_process()
        self.process = None
        self._reader = None

    def resume(self) -> None:
        if self.process is not None:
            try:
                if self.process.poll() is None:  # type: ignore[union-attr]
                    raise ManagerError(
                        f"{self._program_label} is already running.", code="already_started"
                    )
            except ManagerError:
                raise
            except Exception:
                pass
        self.process = None
        self._reader = None
        self._spawn()

    def cancel(self) -> None:
        self._stop_process()

    def close(self) -> None:
        self._stop_process()
        self.process = None
        self._reader = None


class XdmQueueDriver(ProcessBenchmarkDriver):
    manager_id = "xdm"
    tracks_progress = True
    tracks_completion = True
    supports_pause = False
    supports_resume = False
    supports_cancel = True
    cleanup_on_cancel = True
    requires_completion_state = False

    def __init__(
        self,
        command: Sequence[str],
        *,
        output_path: Path,
        cwd: Path,
        env: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(
            command,
            output_path=output_path,
            program_label="XDM",
            needs_process_exit=True,
            cwd=cwd,
            env=env,
        )
        self.add_note(
            "XDM is not live-tested in this release. Queue tracking follows the target "
            "file while the headless CLI runs and completes when it exits successfully."
        )
        self.add_note(
            "XDM headless runs do not support pause or resume; cancel stops the process."
        )

    def poll(self) -> tuple[str, str | None]:
        if self.process is None:
            return "failed", "XDM is not running."
        state, message = super().poll()
        if state == "exited":
            return "completed", None
        return state, message


class HandoffQueueDriver(QueueDriver):
    """Untracked queue wrapper for a manager with a handoff-only interface."""

    tracks_progress = False
    tracks_completion = False
    untracked = True
    supports_pause = False
    supports_resume = False
    supports_cancel = False
    cleanup_on_cancel = False
    requires_completion_state = False

    def __init__(
        self,
        manager_id: str,
        executable: Path,
        *,
        url: str,
        download_dir: Path,
        filename: str,
        connections: int = 4,
        env: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(None)
        self.manager_id = manager_id
        self._manager = get_manager(manager_id)
        self._executable = Path(executable)
        self._task = DownloadTask(
            url=url,
            download_dir=download_dir,
            filename=filename or None,
            connections=connections,
        )
        self._env = clean_child_environment(env)
        self.add_note(
            f"{self._manager.name} does not report progress or completion through this "
            f"integration. Check {self._manager.name}, then select Mark done in the queue."
        )

    def start(self) -> None:
        result = self._manager.send(self._task, executable=self._executable, env=self._env)
        for note in getattr(result, "notes", ()):
            self.add_note(note)

    def poll(self) -> tuple[str, str | None]:
        return "running", None

    def cancel(self) -> None:
        raise ManagerError(
            f"{self._manager.name} handoff cannot be cancelled from this app.",
            code="cancel_unsupported",
        )


# ------------------------------------------------------------------------- IDM
class IdmQueueDriver(QueueDriver):
    manager_id = "idm"
    tracks_progress = True
    tracks_completion = True
    supports_pause = False
    supports_resume = False
    supports_cancel = False
    cleanup_on_cancel = False
    requires_completion_state = False

    def __init__(
        self,
        executable: Path,
        url: str,
        *,
        output_path: Path,
        download_dir: Path,
        filename: str,
        env: Mapping[str, str] | None = None,
    ):
        super().__init__(output_path)
        self.executable = executable
        self.url = validate_download_url(url)
        self.download_dir = ensure_directory(download_dir)
        self.filename = sanitize_filename(filename)
        self.env = clean_child_environment(env)
        self._process: subprocess.Popen[bytes] | None = None
        self.add_note(
            "IDM is not live-tested in this release. Its integration is covered only by tests "
            "with fake executables. Check IDM for the finished file and any errors."
        )
        self.add_note(
            "IDM uses its own connection settings. The queue tracks the target file for progress "
            "and completion. Pause, resume and cancel are not available through IDM's command line."
        )

    def start(self) -> None:
        running = _idm_running()
        command = build_idm_command(
            self.executable,
            self.url,
            download_dir=self.download_dir,
            filename=self.filename,
            exit_after=not running,
        )
        try:
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=self.env,
                close_fds=True,
                creationflags=_creationflags_no_window(),
            )
        except OSError as exc:
            raise ManagerError(
                "Internet Download Manager could not be started.",
                hint="Check the IDM program path, then try again.",
                code="launch_failed",
            ) from exc
        if running:
            self.add_note("IDM was already running, so /q was not passed and the IDM window stays open.")

    def poll(self) -> tuple[str, str | None]:
        process = self._process
        if process is None:
            return "failed", "Internet Download Manager was not started."
        code = process.poll()
        if code is None:
            return "running", None
        if code == 0:
            # The command line launcher exits after asking IDM to download.
            # IDM itself owns the transfer; completion is verified from the file.
            return "running", None
        return "failed", f"IDM exited with code {code} before accepting the download."

    def close(self) -> None:
        process = self._process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass


# ----------------------------------------------------------------- JDownloader
class JDownloaderQueueDriver(QueueDriver):
    manager_id = "jdownloader"
    tracks_progress = True
    tracks_completion = True
    supports_pause = False
    supports_resume = False
    cleanup_on_cancel = False

    def __init__(
        self,
        executable: Path,
        url: str,
        *,
        output_path: Path,
        download_dir: Path,
        filename: str,
        connections: int,
        env: Mapping[str, str] | None = None,
    ):
        super().__init__(output_path)
        self.executable = executable
        self.url = validate_download_url(url)
        self.download_dir = ensure_directory(download_dir)
        self.filename = sanitize_filename(filename)
        self.connections = max(1, min(16, int(connections)))
        self.env = clean_child_environment(env)
        self.folderwatch = folderwatch_dir(executable)
        self._process: subprocess.Popen[bytes] | None = None
        self._crawljob: Path | None = None
        self._log_file: IO[bytes] | None = None
        self._handoff_confirmed = False
        self.folderwatch_mode = manager_tracks_output(
            "jdownloader", executable=executable
        )
        if self.folderwatch_mode:
            self.requires_completion_state = False
            self.supports_cancel = True
            self.untracked = False
            self.add_note(
                "JDownloader 2 is tracked from the target file. Pause and resume are not available "
                "through FolderWatch. Cancel removes the queued .crawljob before pickup; after "
                "pickup, remove the download in JDownloader yourself."
            )
        else:
            self.requires_completion_state = False
            self.supports_cancel = False
            self.untracked = True
            self.tracks_progress = False
            self.tracks_completion = False
            self.add_note(
                "JDownloader 2 has no FolderWatch folder next to JDownloader2.exe, so the link is "
                "sent to the LinkGrabber for confirmation. Completion and progress cannot be "
                "tracked; pause and cancel are not available. FolderWatch adds tracked downloads "
                "after you enable it in JDownloader and restart JDownloader once."
            )

    def start(self) -> None:
        if self.folderwatch_mode:
            task = DownloadTask(
                self.url,
                self.download_dir,
                self.filename,
                connections=self.connections,
            )
            content = build_crawljob_text(
                task,
                filename=self.filename,
                auto_start=True,
                comment="URL Resolver queue",
            )
            self._crawljob = write_crawljob(self.folderwatch, content)
            return
        command = build_jdownloader_cli_command(self.executable, self.url)
        log_file: IO[bytes] | None = None
        try:
            log_file = tempfile.TemporaryFile()
            self._process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                env=self.env,
                close_fds=True,
                creationflags=_creationflags_no_window(),
            )
            self._log_file = log_file
        except OSError as exc:
            if log_file is not None:
                log_file.close()
            raise ManagerError(
                "JDownloader 2 could not be started.",
                hint="Check the JDownloader2.exe path, then try again.",
                code="launch_failed",
            ) from exc

    def _launcher_reported_running_instance(self) -> bool:
        """Return True only if the launcher output shows a running instance.

        Exit code 1 alone is not proof of a handoff: a broken launch can also
        exit with code 1. The launcher output is read only for this check and
        is never logged or shown, because it can contain the signed URL.
        """
        handle = self._log_file
        if handle is None:
            return False
        try:
            handle.seek(0)
            raw = handle.read(65536)
        except (OSError, ValueError):
            return False
        text = raw.decode("utf-8", errors="replace").lower()
        markers = (
            "already running",
            "anotherinstancerunning",
            "existing instance",
            "received response from existing",
        )
        return any(marker in text for marker in markers)

    def poll(self) -> tuple[str, str | None]:
        if self.folderwatch_mode:
            return "running", None
        process = self._process
        if process is None:
            return "failed", "JDownloader 2 was not started."
        code = process.poll()
        if code is None or code == 0:
            return "running", None
        if code == 1:
            if self._handoff_confirmed or self._launcher_reported_running_instance():
                # JDownloader's launcher forwards -a to a running instance and
                # then exits with code 1 ("JD2 is already running!"). Accept
                # this only when the output proves a running instance; a broken
                # launch can also exit with code 1.
                self._handoff_confirmed = True
                self.add_note(
                    "JDownloader 2 was already running. Its launcher forwarded the link and "
                    "exited with code 1; confirm the link in the LinkGrabber."
                )
                return "running", None
            return "failed", (
                "JDownloader 2 exited with code 1 before opening the LinkGrabber. "
                "Make sure JDownloader 2 starts correctly, then try again."
            )
        return "failed", f"JDownloader 2 exited with code {code} before opening the LinkGrabber."

    def cancel(self) -> None:
        if not self.folderwatch_mode:
            raise ManagerError(
                "JDownloader 2 LinkGrabber handoff cannot be cancelled from this app.",
                code="cancel_unsupported",
            )
        crawljob = self._crawljob
        if crawljob is not None:
            try:
                if crawljob.exists():
                    crawljob.unlink()
                    self.add_note(
                        "The queued .crawljob was removed before JDownloader picked it up."
                    )
                    self._crawljob = None
                    return
            except OSError:
                pass
        self.add_note(
            "JDownloader 2 already picked up this task. Remove or stop it in JDownloader; "
            "the app does not close JDownloader."
        )

    def close(self) -> None:
        handle = self._log_file
        self._log_file = None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
        process = self._process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass


# ----------------------------------------------------------------------- Motrix
class MotrixQueueDriver(QueueDriver):
    manager_id = "motrix"
    tracks_progress = True
    tracks_completion = True
    supports_pause = True
    supports_resume = True
    supports_cancel = True
    cleanup_on_cancel = True
    requires_completion_state = True

    def __init__(
        self,
        executable: Path,
        url: str,
        *,
        output_path: Path,
        download_dir: Path,
        filename: str,
        connections: int,
        env: Mapping[str, str] | None = None,
        existing_task_id: str = "",
    ):
        super().__init__(output_path)
        self.adapter = get_manager("motrix")
        assert isinstance(self.adapter, MotrixManager)
        self.executable = Path(executable)
        self.env = clean_child_environment(env)
        self.download_dir = ensure_directory(download_dir)
        self.filename = sanitize_filename(filename)
        self.connections = max(1, min(16, int(connections)))
        self.task = DownloadTask(
            validate_download_url(url),
            self.download_dir,
            self.filename,
            connections=self.connections,
        )
        self.existing_task_id = existing_task_id.strip()
        self.task_id = ""
        self._next_poll = 0.0
        self._error_count = 0
        self._missing_count = 0
        self._removed = False
        self.add_note(
            "Motrix status comes from the motrix command-line tool. Pause, resume and remove are "
            "sent through the local Motrix bridge; the app never reads bridge tokens."
        )

    def _list_tasks(self) -> list[dict[str, object]]:
        result = self.adapter._invoke_cli(
            self.executable, ["--json", "list"], env=self.env, timeout=8.0
        )
        _raise_for_cli_code(result, "task status")
        data = _extract_json(result.stdout or "")
        if isinstance(data, dict):
            tasks = data.get("tasks")
        elif isinstance(data, list):
            tasks = data
        else:
            tasks = None
        if not isinstance(tasks, list):
            raise ManagerError("Motrix CLI returned an unexpected task list.", code="motrix_bad_list")
        return [item for item in tasks if isinstance(item, dict)]

    @staticmethod
    def _task_key(task: dict[str, object]) -> str:
        return str(task.get("id") or task.get("taskId") or "")

    def _find_task(self, task_id: str) -> dict[str, object] | None:
        for item in self._list_tasks():
            if self._task_key(item) == task_id:
                return item
        return None

    def start(self) -> None:
        if self.existing_task_id:
            try:
                existing = self._find_task(self.existing_task_id)
            except ManagerError:
                existing = None
            if existing is not None:
                self.task_id = self.existing_task_id
                status = str(existing.get("status") or "").lower()
                if "pause" in status or "suspend" in status or status == "stopped":
                    try:
                        self.resume()
                    except ManagerError as exc:
                        self.add_note(
                            "The saved Motrix task could not be resumed automatically: " + exc.message
                        )
                self.add_note("Reattached to the existing Motrix task after restart.")
                self._next_poll = time.monotonic() + 0.5
                return
        result = self.adapter._invoke_cli(
            self.executable,
            self.adapter._build_add_args(self.task),
            env=self.env,
            timeout=20.0,
        )
        _raise_for_cli_code(result, "add")
        task_id = parse_motrix_task_id(result.stdout or "")
        if not task_id:
            raise ManagerError(
                "Motrix accepted the request but did not return a task id.",
                hint="Update Motrix and @motrix/cli, then try again.",
                code="motrix_task_id_missing",
            )
        self.task_id = task_id
        self._next_poll = time.monotonic() + 0.5

    def poll(self) -> tuple[str, str | None]:
        if not self.task_id:
            return "failed", "Motrix did not return a task id, so progress cannot be tracked."
        now = time.monotonic()
        if now < self._next_poll:
            return "running", None
        self._next_poll = now + 0.75
        try:
            task = self._find_task(self.task_id)
        except ManagerError as exc:
            self._error_count += 1
            if self._error_count >= 3:
                return "failed", exc.message
            return "running", None
        if task is None:
            self._missing_count += 1
            if self._missing_count >= 3:
                return "failed", "Motrix no longer lists this download."
            return "running", None
        self._error_count = 0
        self._missing_count = 0
        status = str(task.get("status") or "").lower()
        if "error" in status or "fail" in status:
            detail = task.get("error") or task.get("errorMessage") or task.get("message") or ""
            clean = sanitize_error_text(str(detail), limit=200)
            message = f"Motrix reported a download error (status: {status or 'error'})."
            if clean:
                message += " " + clean
            return "failed", message
        if status in {"completed", "complete", "done", "finished", "seeding"}:
            return "completed", None
        return "running", None

    def _require_task_id(self, action: str) -> str:
        if not self.task_id:
            raise ManagerError(
                f"Motrix did not return a task id, so the app cannot {action} this download.",
                code="motrix_task_id_missing",
            )
        return self.task_id

    def pause(self) -> None:
        task_id = self._require_task_id("pause")
        result = self.adapter._invoke_cli(
            self.executable, ["--json", "pause", task_id], env=self.env, timeout=10.0
        )
        _raise_for_cli_code(result, "pause")
        self._next_poll = 0.0

    def resume(self) -> None:
        task_id = self._require_task_id("resume")
        result = self.adapter._invoke_cli(
            self.executable, ["--json", "resume", task_id], env=self.env, timeout=10.0
        )
        _raise_for_cli_code(result, "resume")
        self._next_poll = 0.0

    def cancel(self) -> None:
        if self._removed or not self.task_id:
            return
        self._removed = True
        try:
            result = self.adapter._invoke_cli(
                self.executable, ["--json", "remove", self.task_id], env=self.env, timeout=10.0
            )
            _raise_for_cli_code(result, "remove")
            self.add_note("The Motrix task was removed.")
        except ManagerError as exc:
            self.add_note("The Motrix task could not be removed automatically: " + exc.message)


# ------------------------------------------------------------------------- FDM
class FdmQueueDriver(QueueDriver):
    manager_id = "fdm"
    tracks_progress = False
    tracks_completion = False
    untracked = True
    supports_pause = False
    supports_resume = False
    supports_cancel = False
    cleanup_on_cancel = False
    requires_completion_state = False

    def __init__(
        self,
        executable: Path,
        url: str,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ):
        super().__init__(None)
        self.executable = Path(executable)
        self.url = validate_download_url(url)
        self.env = clean_child_environment(env)
        self.use_registry = use_registry
        self.add_note(
            "Free Download Manager receives only the URL. Its command line does not report "
            "progress or completion, so this item is never marked completed automatically. "
            "Check FDM for the finished file, then select Mark done in the queue."
        )

    def start(self) -> None:
        try:
            open_in_fdm(
                self.url,
                executable=self.executable,
                env=self.env,
                use_registry=self.use_registry,
            )
        except FdmError as exc:
            raise ManagerError(exc.message, hint=exc.hint, code="launch_failed") from exc
        except OSError as exc:
            raise ManagerError(
                "Free Download Manager could not be started.",
                hint="Check the FDM program path, then try again.",
                code="launch_failed",
            ) from exc

    def poll(self) -> tuple[str, str | None]:
        return "running", None

    def cancel(self) -> None:
        raise ManagerError(
            "Free Download Manager handoff cannot be cancelled from this app.",
            code="cancel_unsupported",
        )


def create_queue_driver(
    manager_id: str,
    *,
    executable: Path,
    url: str,
    output_path: Path,
    download_dir: Path,
    filename: str,
    connections: int,
    env: Mapping[str, str] | None = None,
    existing_task_id: str = "",
    use_registry: bool = True,
    max_download_limit_kib: int = 0,
) -> QueueDriver:
    """Build the queue driver for *manager_id* using an existing executable."""
    key = (manager_id or "").strip().lower()
    kind = manager_queue_driver_kind(key)
    driver: QueueDriver
    if kind in {"aria2", "aria2next"}:
        command = build_aria2_queue_command(
            executable,
            url,
            download_dir=download_dir,
            filename=filename,
            connections=connections,
            max_download_limit_kib=max_download_limit_kib,
        )
        if kind == "aria2next":
            command = [
                "--state-save-interval=1" if part == "--auto-save-interval=1" else part
                for part in command
            ]
        driver = Aria2QueueDriver(
            command,
            output_path=output_path,
            cwd=Path(download_dir),
            env=env,
            manager_id=key,
            program_label="aria2-next" if kind == "aria2next" else "aria2c",
        )
    elif kind == "xdm":
        command = build_xdm_command(
            executable,
            url,
            download_dir=download_dir,
            filename=filename,
            connections=connections,
            overwrite=False,
        )
        driver = XdmQueueDriver(
            command, output_path=output_path, cwd=Path(download_dir), env=env
        )
    elif kind == "idm":
        driver = IdmQueueDriver(
            executable,
            url,
            output_path=output_path,
            download_dir=download_dir,
            filename=filename,
            env=env,
        )
    elif kind == "jdownloader":
        driver = JDownloaderQueueDriver(
            executable,
            url,
            output_path=output_path,
            download_dir=download_dir,
            filename=filename,
            connections=connections,
            env=env,
        )
    elif kind == "motrix":
        driver = MotrixQueueDriver(
            executable,
            url,
            output_path=output_path,
            download_dir=download_dir,
            filename=filename,
            connections=connections,
            env=env,
            existing_task_id=existing_task_id,
        )
    elif kind == "fdm":
        driver = FdmQueueDriver(executable, url, env=env, use_registry=use_registry)
    elif kind == "handoff":
        driver = HandoffQueueDriver(
            key,
            executable,
            url=url,
            download_dir=download_dir,
            filename=filename,
            connections=connections,
            env=env,
        )
    else:
        raise ManagerError(
            f"Unknown download manager: {manager_id}",
            code="manager_unavailable",
        )
    return _apply_driver_rules(driver, key, Path(executable))


def _apply_driver_rules(
    driver: QueueDriver, manager_id: str, executable: Path
) -> QueueDriver:
    """Apply the shared rules table to a freshly built queue driver."""
    validate_manager_rules(manager_id)
    tracked = manager_tracks_output(manager_id, executable=executable)
    driver.manager_id = manager_id
    driver.untracked = not tracked
    driver.tracks_progress = tracked
    driver.tracks_completion = tracked
    driver.supports_pause = manager_supports_queue_pause(manager_id)
    driver.cleanup_on_cancel = manager_cleans_partials(manager_id)
    return driver
