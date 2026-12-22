"""aria2c adapter: full URL handoff and measured CLI benchmarking."""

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
    _creationflags_no_window,
    ensure_directory,
    find_existing_file,
    manager_environment,
    registry_app_paths,
    validate_download_url,
    which_from_env,
)


def _common_aria2_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.extend(
            [
                Path(local) / "Microsoft" / "WinGet" / "Links" / "aria2c.exe",
                Path(local) / "Programs" / "aria2" / "aria2c.exe",
            ]
        )
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = env.get(variable)
        if root:
            candidates.append(Path(root) / "aria2" / "aria2c.exe")
    return candidates


def find_aria2_executable(
    *,
    env: Mapping[str, str] | None = None,
    use_registry: bool = True,
) -> Path | None:
    source = os.environ if env is None else env
    candidates: list[str | os.PathLike[str]] = []
    candidates.extend(which_from_env(("aria2c.exe", "aria2c"), source))
    candidates.extend(_common_aria2_paths(source))
    if use_registry:
        candidates.extend(registry_app_paths(("aria2c.exe",)))
    return find_existing_file(candidates)


def build_aria2_command(
    executable: str | os.PathLike[str],
    url: str,
    *,
    download_dir: str | os.PathLike[str],
    filename: str | None = None,
    connections: int = 4,
    headers: tuple[tuple[str, str], ...] | list[tuple[str, str]] = (),
    benchmark: bool = False,
) -> list[str]:
    """Build an aria2c argument list for handoff or benchmarking."""
    checked_url = validate_download_url(url)
    directory = ensure_directory(download_dir)
    if isinstance(connections, bool) or not isinstance(connections, int) or not 1 <= connections <= 16:
        raise ManagerError("Connection count must be between 1 and 16.", code="bad_connections")
    from .base import sanitize_filename, sanitize_headers

    command = [
        str(executable),
        f"--dir={directory}",
        f"--split={connections}",
        f"--max-connection-per-server={connections}",
        "--min-split-size=1M",
        "--continue=true",
        "--no-proxy=127.0.0.1,localhost",
        "--console-log-level=warn",
        "--summary-interval=0",
        "--show-console-readout=false",
        "--download-result=hide",
        "--max-tries=5",
    ]
    if benchmark:
        command.extend(
            [
                "--auto-file-renaming=false",
                "--allow-overwrite=true",
                "--file-allocation=none",
                "--auto-save-interval=1",
                "--piece-length=1M",
                "--retry-wait=1",
                "--timeout=10",
                "--connect-timeout=10",
            ]
        )
    else:
        command.extend(["--auto-file-renaming=true", "--allow-overwrite=false", "--retry-wait=2"])
    if filename:
        command.append(f"--out={sanitize_filename(filename)}")
    for name, value in sanitize_headers(headers):
        command.append(f"--header={name}: {value}")
    command.append(checked_url)
    return command


class _Aria2Driver(ProcessBenchmarkDriver):
    supports_resume = True
    # aria2c saves its control file every second. Let one save happen with
    # completed pieces before the pause so the resume trial can really resume.
    resume_min_seconds = 1.15

    def __init__(
        self,
        command: list[str],
        *,
        output_path: Path,
        cwd: Path,
        env: Mapping[str, str] | None,
    ):
        super().__init__(
            command,
            output_path=output_path,
            program_label="aria2c",
            needs_process_exit=True,
            cwd=cwd,
            env=env,
        )


class Aria2Manager(DownloadManager):
    id = "aria2"
    name = "aria2c"
    capabilities = ManagerCapabilities(
        handoff=True,
        headers=True,
        download_dir=True,
        connections=True,
        benchmark=True,
        resume=True,
        note=(
            "aria2c command line: folder, filename, allowed HTTP headers and "
            "connection count are passed. Resume is tested by stopping and "
            "restarting aria2c with --continue=true."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_aria2_executable(env=env, use_registry=use_registry)

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        command = build_aria2_command(
            executable,
            task.url,
            download_dir=task.download_dir,
            filename=task.filename,
            connections=task.connections,
            headers=task.headers,
            benchmark=False,
        )
        flags = _creationflags_no_window()
        if os.name == "nt":
            flags |= int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=manager_environment(env),
                close_fds=True,
                creationflags=flags,
            )
        except OSError as exc:
            raise ManagerError(
                "aria2c could not be started.",
                hint="Check the aria2c program path, or use Copy URL and run aria2c yourself.",
                code="launch_failed",
            ) from exc
        directory = ensure_directory(task.download_dir)
        destination = directory / task.filename if task.filename else directory
        notes = [
            "aria2c runs in the background. It may rename the file if a file with that name already exists."
        ]
        if task.headers:
            notes.append(f"{len(task.headers)} allowed HTTP header(s) were passed to aria2c.")
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="aria2c process",
            destination=destination,
            message=f"aria2c started downloading into “{directory}”.",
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
        if not task.filename:
            raise ManagerError("aria2c benchmarking needs a test filename.", code="bad_filename")
        directory = ensure_directory(task.download_dir)
        command = build_aria2_command(
            executable,
            task.url,
            download_dir=directory,
            filename=output_path.name,
            connections=task.connections,
            headers=task.headers,
            benchmark=True,
        )
        return _Aria2Driver(command, output_path=output_path, cwd=directory, env=env)
