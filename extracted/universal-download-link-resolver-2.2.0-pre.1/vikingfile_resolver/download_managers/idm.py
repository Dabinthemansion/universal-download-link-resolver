"""Internet Download Manager adapter.

Official CLI (https://www.internetdownloadmanager.com/support/comand_line.html):
    idman /d URL [/p local_path] [/f local_file_name] [/q] [/h] [/n] [/a]

The CLI has no header, cookie or connection-count switches. Benchmarking uses
``/n /d URL /p folder /f name`` and monitors the target file. Resume tests are
skipped because a safe command-line interruption is not available.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Mapping

from .base import (
    BenchmarkDriver,
    DownloadManager,
    DownloadTask,
    HandoffResult,
    ManagerCapabilities,
    ManagerError,
    ProcessBenchmarkDriver,
    ensure_directory,
    find_existing_file,
    manager_environment,
    registry_app_paths,
    sanitize_filename,
    validate_download_url,
    which_from_env,
    _creationflags_no_window,
)


def _common_idm_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    relative = Path("Internet Download Manager") / "IDMan.exe"
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = env.get(variable)
        if root:
            candidates.append(Path(root) / relative)
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / relative)
        candidates.append(Path(local) / relative)
    return candidates


def find_idm_executable(
    *,
    env: Mapping[str, str] | None = None,
    use_registry: bool = True,
) -> Path | None:
    source = os.environ if env is None else env
    candidates: list[str | os.PathLike[str]] = []
    candidates.extend(which_from_env(("IDMan.exe", "IDMan", "idman"), source))
    candidates.extend(_common_idm_paths(source))
    if use_registry:
        candidates.extend(registry_app_paths(("IDMan.exe",)))
    return find_existing_file(candidates)


def _idm_running() -> bool:
    """Return True when an IDM process is already running on Windows."""
    if os.name != "nt":
        return False
    try:
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq IDMan.exe", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=_creationflags_no_window(),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return "idman.exe" in (result.stdout or "").lower()


def build_idm_command(
    executable: str | os.PathLike[str],
    url: str,
    *,
    download_dir: str | os.PathLike[str],
    filename: str | None = None,
    exit_after: bool = True,
) -> list[str]:
    """Build the documented IDM argument list."""
    checked_url = validate_download_url(url)
    directory = ensure_directory(download_dir)
    command = [str(executable), "/n", "/d", checked_url, "/p", str(directory)]
    if filename:
        command.extend(["/f", sanitize_filename(filename)])
    if exit_after:
        command.append("/q")
    return command


class _IdmDriver(ProcessBenchmarkDriver):
    supports_resume = False

    def __init__(
        self,
        command: list[str],
        *,
        output_path: Path,
        cwd: Path,
        exit_after: bool,
        headers_ignored: bool,
        env: Mapping[str, str] | None,
    ):
        super().__init__(
            command,
            output_path=output_path,
            program_label="IDM",
            needs_process_exit=False,
            cwd=cwd,
            env=env,
        )
        self.add_note(
            "IDM is not live-tested in this release; its integration is covered only by "
            "tests with fake executables."
        )
        self.add_note(
            "IDM controls the transfer in its own download queue. The command line "
            "does not accept HTTP headers or a connection limit; IDM's own settings apply."
        )
        if headers_ignored:
            self.add_note("Configured HTTP headers were not passed to IDM.")
        if not exit_after:
            self.add_note(
                "IDM was already running, so /q was not passed and your IDM window is left open."
            )

    def cancel(self) -> None:
        super().cancel()
        self.add_note(
            "If IDM accepted the test download, remove any remaining benchmark task in IDM. "
            "The app does not close your IDM window."
        )


class IdmManager(DownloadManager):
    id = "idm"
    name = "Internet Download Manager"
    capabilities = ManagerCapabilities(
        handoff=True,
        headers=False,
        download_dir=True,
        connections=False,
        benchmark=True,
        resume=False,
        live_verified=False,
        note=(
            "Not live-tested in this release: IDM is covered only by tests with fake "
            "executables. Official CLI: idman /n /d URL /p folder /f name. Folder and "
            "filename are passed; HTTP headers, cookies and connection limits are not "
            "available through the CLI. Resume tests are skipped."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_idm_executable(env=env, use_registry=use_registry)

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        running = _idm_running()
        command = build_idm_command(
            executable,
            task.url,
            download_dir=task.download_dir,
            filename=task.filename,
            exit_after=not running,
        )
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=manager_environment(env),
                close_fds=True,
                creationflags=_creationflags_no_window(),
            )
        except OSError as exc:
            raise ManagerError(
                "Internet Download Manager could not be started.",
                hint="Check the IDM program path, or use Copy URL and add the link in IDM.",
                code="launch_failed",
            ) from exc
        directory = ensure_directory(task.download_dir)
        destination = directory / task.filename if task.filename else directory
        notes: list[str] = [
            "IDM is not live-tested in this release. Check the download in IDM yourself.",
            "IDM uses its own connection settings; the configured connection limit was not passed.",
        ]
        if task.headers:
            notes.append("IDM's documented CLI does not accept HTTP headers; they were not passed.")
        if running:
            notes.append("IDM was already running, so the app did not pass /q.")
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="IDM command line (/n /d /p /f)",
            destination=destination,
            message=(
                "IDM was asked to download the file silently"
                + (f" as “{task.filename}”." if task.filename else ".")
            ),
            notes=tuple(notes),
        )

    def create_benchmark_driver(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        output_path: Path,
        env: Mapping[str, str] | None = None,
    ) -> BenchmarkDriver:
        directory = ensure_directory(task.download_dir)
        running = _idm_running()
        command = build_idm_command(
            executable,
            task.url,
            download_dir=directory,
            filename=output_path.name,
            exit_after=not running,
        )
        return _IdmDriver(
            command,
            output_path=output_path,
            cwd=directory,
            exit_after=not running,
            headers_ignored=bool(task.headers),
            env=env,
        )
