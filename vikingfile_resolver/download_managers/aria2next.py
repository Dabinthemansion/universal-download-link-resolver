"""Aria2 Next adapter using its documented aria2-compatible command line.

Aria2 Next preserves aria2's command-line options, sessions and RPC interfaces
while saving progress under its own state directory. This adapter reuses the
aria2c command builder and marks the integration untested.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from .aria2 import Aria2Manager, _Aria2Driver, build_aria2_command
from .base import (
    BenchmarkDriver,
    DownloadTask,
    HandoffResult,
    ManagerCapabilities,
    ManagerError,
    ensure_directory,
    find_manager_executable,
    launch_detached_process,
)


def _common_aria2_next_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.extend(
            [
                Path(local) / "Microsoft" / "WinGet" / "Links" / "aria2-next.exe",
                Path(local) / "Programs" / "aria2-next" / "aria2-next.exe",
                Path(local) / "Programs" / "Aria2 Next" / "aria2-next.exe",
            ]
        )
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = env.get(variable)
        if root:
            candidates.extend(
                [
                    Path(root) / "aria2-next" / "aria2-next.exe",
                    Path(root) / "Aria2 Next" / "aria2-next.exe",
                ]
            )
    return candidates


def find_aria2_next_executable(
    *, env: Mapping[str, str] | None = None, use_registry: bool = True
) -> Path | None:
    return find_manager_executable(
        ("aria2-next.exe", "aria2-next"),
        _common_aria2_next_paths,
        env=env,
        use_registry=use_registry,
        registry_names=("aria2-next.exe",),
    )


class _Aria2NextDriver(_Aria2Driver):
    def __init__(
        self,
        command: list[str],
        *,
        output_path: Path,
        cwd: Path,
        env: Mapping[str, str] | None,
    ) -> None:
        super().__init__(command, output_path=output_path, cwd=cwd, env=env)
        self.program_label = "aria2-next"


class Aria2NextManager(Aria2Manager):
    id = "aria2next"
    name = "Aria2 Next"
    capabilities = ManagerCapabilities.for_manager(
        "aria2next",
        headers=True,
        download_dir=True,
        connections=True,
        resume=True,
        live_verified=False,
        note=(
            "Aria2 Next keeps aria2's command line and JSON-RPC interface. Folder, filename, "
            "allowed HTTP headers, connection count and per-download speed limit are passed. "
            "Resume is tested with --continue=true, --state-save-interval=1 and a trial "
            "--state-dir. Not live-tested in this release."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_aria2_next_executable(env=env, use_registry=use_registry)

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
        launch_detached_process(
            command,
            env=env,
            error_message="Aria2 Next could not be started.",
            hint="Check the aria2-next program path, or use Copy URL and run Aria2 Next yourself.",
        )
        directory = ensure_directory(task.download_dir)
        destination = directory / task.filename if task.filename else directory
        notes = [
            "Aria2 Next is not live-tested in this release. Check Aria2 Next or the download folder for the result.",
            "Aria2 Next runs in the background with aria2-compatible options. It may rename the file if a file with that name already exists.",
        ]
        if task.headers:
            notes.append(f"{len(task.headers)} allowed HTTP header(s) were passed to Aria2 Next.")
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="Aria2 Next command line",
            destination=destination,
            message=f"Aria2 Next started downloading into “{directory}”.",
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
            raise ManagerError("Aria2 Next benchmarking needs a test filename.", code="bad_filename")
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
        # Aria2 Next keeps resume records under --state-dir and checkpoints
        # them with --state-save-interval. Keep benchmark state in the
        # temporary trial folder instead of the user's default state folder,
        # and replace aria2's retired --auto-save-interval alias.
        command = [part for part in command if part != "--auto-save-interval=1"]
        insert_at = len(command) - 1
        command[insert_at:insert_at] = [
            f"--state-dir={directory / '.aria2next-state'}",
            "--state-save-interval=1",
        ]
        driver = _Aria2NextDriver(
            command, output_path=output_path, cwd=directory, env=env
        )
        driver.add_note(
            "Aria2 Next is not live-tested in this release; benchmarking is covered only by tests with fake executables."
        )
        return driver
