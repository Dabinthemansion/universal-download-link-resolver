"""Gopeed (Go Speed) adapter using its documented command-line downloader.

Gopeed's CLI accepts a download directory and a connection count. It does not
accept a target filename, HTTP headers or a speed limit, so those are not
claimed. The CLI exits when the transfer ends; benchmarking uses that contract,
while queue handoffs stay untracked because Gopeed chooses the output name.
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
    _creationflags_no_window,
    ensure_directory,
    find_existing_file,
    manager_environment,
    registry_app_paths,
    validate_download_url,
    which_from_env,
)


def _common_gopeed_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.extend(
            [
                Path(local) / "Microsoft" / "WinGet" / "Links" / "gopeed.exe",
                Path(local) / "Programs" / "Gopeed" / "gopeed.exe",
            ]
        )
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = env.get(variable)
        if root:
            candidates.append(Path(root) / "Gopeed" / "gopeed.exe")
    return candidates


def find_gopeed_executable(
    *, env: Mapping[str, str] | None = None, use_registry: bool = True
) -> Path | None:
    source = os.environ if env is None else env
    candidates: list[str | os.PathLike[str]] = []
    candidates.extend(which_from_env(("gopeed.exe", "gopeed"), source))
    candidates.extend(_common_gopeed_paths(source))
    if use_registry:
        candidates.extend(registry_app_paths(("gopeed.exe",)))
    return find_existing_file(candidates)


def build_gopeed_command(
    executable: str | os.PathLike[str],
    url: str,
    *,
    download_dir: str | os.PathLike[str],
    connections: int = 4,
) -> list[str]:
    """Build a ``gopeed -D folder -C connections --format json URL`` command."""
    checked_url = validate_download_url(url)
    directory = ensure_directory(download_dir)
    if (
        isinstance(connections, bool)
        or not isinstance(connections, int)
        or not 1 <= connections <= 16
    ):
        raise ManagerError("Connection count must be between 1 and 16.", code="bad_connections")
    return [
        str(executable),
        "-D",
        str(directory),
        "-C",
        str(connections),
        "--format",
        "json",
        checked_url,
    ]


class GopeedManager(DownloadManager):
    id = "gopeed"
    name = "Gopeed (Go Speed)"
    capabilities = ManagerCapabilities(
        handoff=True,
        headers=False,
        download_dir=True,
        connections=True,
        benchmark=True,
        resume=False,
        live_verified=False,
        note=(
            "Gopeed CLI: gopeed -D folder -C connections --format json URL. Folder "
            "and connection count are passed; filename comes from the link or server. "
            "HTTP headers, speed limits and resume tests are not supported by the CLI. "
            "Not live-tested in this release."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_gopeed_executable(env=env, use_registry=use_registry)

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        command = build_gopeed_command(
            executable,
            task.url,
            download_dir=task.download_dir,
            connections=task.connections,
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
                "Gopeed could not be started.",
                hint="Check the gopeed CLI program path, or use Copy URL and run Gopeed yourself.",
                code="launch_failed",
            ) from exc
        directory = ensure_directory(task.download_dir)
        notes = [
            "Gopeed is not live-tested in this release. Check Gopeed or the download folder for the result.",
            "Gopeed chooses the output filename from the link or server response; the filename from this app was not passed.",
        ]
        if task.headers:
            notes.append("Gopeed's documented CLI does not accept HTTP headers; they were not passed.")
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="Gopeed command line (-D / -C)",
            destination=directory,
            message=f"Gopeed started downloading into “{directory}”.",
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
        directory = ensure_directory(output_path.parent)
        command = build_gopeed_command(
            executable,
            task.url,
            download_dir=directory,
            connections=task.connections,
        )
        driver = ProcessBenchmarkDriver(
            command,
            output_path=output_path,
            program_label="Gopeed",
            needs_process_exit=True,
            cwd=directory,
            env=env,
        )
        driver.add_note(
            "Gopeed is not live-tested in this release; benchmarking is covered only by tests with fake executables."
        )
        driver.add_note(
            "Gopeed's CLI has no header or filename option. The benchmark uses the test URL's filename and no HTTP headers."
        )
        if task.headers:
            driver.add_note("Configured HTTP headers were not passed to Gopeed.")
        return driver
