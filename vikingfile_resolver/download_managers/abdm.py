"""AB Download Manager adapter using its documented desktop CLI.

The installed ``ABDownloadManagerCli`` accepts ``download add http --link URL
--folder DIR --name NAME --start``. It wakes or starts the desktop app through
its single-instance IPC and reports the new task ID. Headers, connection limits,
resume control and unattended benchmarking are not provided by this CLI.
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
    _creationflags_no_window,
    ensure_directory,
    find_existing_file,
    manager_environment,
    registry_app_paths,
    sanitize_error_text,
    sanitize_filename,
    validate_download_url,
    which_from_env,
)


def _common_abdm_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.extend(
            [
                Path(local) / "ABDownloadManager" / "ABDownloadManagerCli.exe",
                Path(local) / "Programs" / "ABDownloadManager" / "ABDownloadManagerCli.exe",
            ]
        )
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = env.get(variable)
        if root:
            candidates.append(Path(root) / "ABDownloadManager" / "ABDownloadManagerCli.exe")
    return candidates


def find_abdm_executable(
    *, env: Mapping[str, str] | None = None, use_registry: bool = True
) -> Path | None:
    source = os.environ if env is None else env
    candidates: list[str | os.PathLike[str]] = []
    candidates.extend(which_from_env(("ABDownloadManagerCli.exe", "ABDownloadManagerCli"), source))
    candidates.extend(_common_abdm_paths(source))
    if use_registry:
        candidates.extend(registry_app_paths(("ABDownloadManagerCli.exe",)))
    return find_existing_file(candidates)


def build_abdm_command(
    executable: str | os.PathLike[str],
    url: str,
    *,
    download_dir: str | os.PathLike[str],
    filename: str | None = None,
) -> list[str]:
    """Build the documented ``ABDownloadManagerCli download add http`` command."""
    checked_url = validate_download_url(url)
    directory = ensure_directory(download_dir)
    command = [
        str(executable),
        "download",
        "add",
        "http",
        "--link",
        checked_url,
        "--folder",
        str(directory),
        "--start",
    ]
    if filename:
        command.extend(["--name", sanitize_filename(filename)])
    return command


class AbdmManager(DownloadManager):
    id = "abdm"
    name = "AB Download Manager"
    capabilities = ManagerCapabilities(
        handoff=True,
        headers=False,
        download_dir=True,
        connections=False,
        benchmark=False,
        resume=False,
        live_verified=False,
        note=(
            "AB Download Manager CLI: ABDownloadManagerCli download add http --link URL "
            "--folder folder --name name --start. The CLI starts the desktop app when needed. "
            "Folder and filename are passed; HTTP headers, connection limits, resume tests "
            "and unattended benchmarking are not supported through this integration. "
            "Not live-tested in this release."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_abdm_executable(env=env, use_registry=use_registry)

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        command = build_abdm_command(
            executable,
            task.url,
            download_dir=task.download_dir,
            filename=task.filename,
        )
        try:
            result = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30.0,
                env=manager_environment(env),
                close_fds=True,
                creationflags=_creationflags_no_window(),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ManagerError(
                "AB Download Manager CLI did not answer in time.",
                hint="Open AB Download Manager, check that it starts, then try again.",
                code="abdm_timeout",
            ) from exc
        except OSError as exc:
            raise ManagerError(
                "AB Download Manager CLI could not be started.",
                hint="Configure the ABDownloadManagerCli.exe path in Benchmark → Download managers.",
                code="launch_failed",
            ) from exc
        if result.returncode != 0:
            detail = sanitize_error_text(
                (result.stderr or "").strip() or (result.stdout or "").strip(), limit=240
            )
            message = "AB Download Manager did not accept the download."
            if detail:
                message += " " + detail
            raise ManagerError(
                message,
                hint=(
                    "Check that the configured path is ABDownloadManagerCli.exe and that "
                    "AB Download Manager can start, or use Copy URL."
                ),
                code="abdm_command_failed",
            )
        directory = ensure_directory(task.download_dir)
        destination = directory / task.filename if task.filename else directory
        task_id = sanitize_error_text((result.stdout or "").strip(), limit=80)
        notes = [
            "AB Download Manager is not live-tested in this release. Check the AB Download Manager window for progress and errors.",
            "AB Download Manager uses its own connection settings; the configured connection limit was not passed.",
        ]
        if task.headers:
            notes.append("AB Download Manager's documented CLI does not receive HTTP headers from this app; they were not passed.")
        message = (
            f"AB Download Manager accepted the download"
            + (f" as “{task.filename}”" if task.filename else "")
            + (f" (task {task_id})" if task_id.isdigit() else "")
            + "."
        )
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="AB Download Manager CLI",
            destination=destination,
            message=message,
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
        raise ManagerError(
            self.capabilities.note,
            hint="Use Send resolved link for AB Download Manager, then check its window for completion.",
            code="benchmark_unsupported",
        )
