"""Gopeed (Go Speed) adapter using its documented command-line downloader.

Gopeed's CLI accepts a download directory and a connection count. It does not
accept a target filename, HTTP headers or a speed limit, so those are not
claimed. The CLI exits when the transfer ends; benchmarking uses that contract,
while queue handoffs stay untracked because Gopeed chooses the output name.
The Gopeed desktop app is a separate Flutter program and is not a CLI; a
Windows GUI-subsystem executable is reported as installed but not usable.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

from .base import (
    BenchmarkDriver,
    DownloadManager,
    DownloadTask,
    HandoffResult,
    ManagerCapabilities,
    ManagerDetection,
    ManagerError,
    ProcessBenchmarkDriver,
    ensure_directory,
    find_manager_executable,
    launch_detached_process,
    validate_download_url,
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
    return find_manager_executable(
        ("gopeed.exe", "gopeed"),
        _common_gopeed_paths,
        env=env,
        use_registry=use_registry,
        registry_names=("gopeed.exe",),
    )


def _pe_subsystem(path: Path) -> int | None:
    """Return the Windows PE subsystem value, or None for non-PE files."""
    try:
        with open(path, "rb") as handle:
            dos = handle.read(0x40)
            if len(dos) != 0x40 or dos[:2] != b"MZ":
                return None
            pe_offset = int.from_bytes(dos[0x3C:0x40], "little")
            if pe_offset <= 0:
                return None
            handle.seek(pe_offset)
            pe = handle.read(94)
    except (OSError, ValueError):
        return None
    if len(pe) < 94 or pe[:4] != b"PE\x00\x00":
        return None
    return int.from_bytes(pe[92:94], "little")


def _is_gui_executable(path: Path) -> bool:
    """Return True for a Windows GUI-subsystem program (not a console CLI)."""
    return _pe_subsystem(path) == 2


def _require_gopeed_cli(executable: Path) -> None:
    if _is_gui_executable(executable):
        raise ManagerError(
            "The selected Gopeed program is the desktop app, not the Gopeed CLI.",
            hint=(
                "Use the Gopeed CLI build (or build cmd/gopeed from source), then set "
                "its path or add it to PATH."
            ),
            code="gopeed_cli_required",
        )


def build_gopeed_command(
    executable: str | os.PathLike[str],
    url: str,
    *,
    download_dir: str | os.PathLike[str],
    connections: int = 4,
) -> list[str]:
    """Build a ``gopeed -D folder -C connections URL`` command (CLI 2.0.0)."""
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
        checked_url,
    ]


class GopeedManager(DownloadManager):
    id = "gopeed"
    name = "Gopeed (Go Speed)"
    capabilities = ManagerCapabilities.for_manager(
        "gopeed",
        headers=False,
        download_dir=True,
        connections=True,
        resume=False,
        live_verified=True,
        note=(
            "Gopeed CLI: gopeed -D folder -C connections URL (Gopeed CLI 2.0.0). Folder "
            "and connection count are passed; filename comes from the link or server. "
            "HTTP headers, speed limits and resume tests are not supported by the CLI. "
            "This integration needs the Gopeed CLI build, not the Gopeed desktop app. "
            "Live-tested with the Gopeed CLI 2.0.0 built from the official v2.0.0 source."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_gopeed_executable(env=env, use_registry=use_registry)

    def detection_detail(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> ManagerDetection:
        path = find_gopeed_executable(env=env, use_registry=use_registry)
        if path is not None and _is_gui_executable(path):
            return ManagerDetection(
                path=path,
                usable=False,
                note=(
                    "The Gopeed desktop app was found, but this integration needs the Gopeed "
                    "CLI. Install the Gopeed CLI build and add gopeed.exe to PATH, or set "
                    "the CLI path manually."
                ),
            )
        return ManagerDetection(path=path)

    def benchmark_setup_note(self, executable: Path | None) -> str:
        if executable is not None and _is_gui_executable(Path(executable)):
            return (
                "The configured Gopeed program is the desktop app, not the Gopeed CLI. "
                "Set the Gopeed CLI path to enable benchmarks."
            )
        return ""

    def preflight_benchmark(
        self,
        executable: Path,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        _require_gopeed_cli(Path(executable))

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        _require_gopeed_cli(executable)
        command = build_gopeed_command(
            executable,
            task.url,
            download_dir=task.download_dir,
            connections=task.connections,
        )
        launch_detached_process(
            command,
            env=env,
            error_message="Gopeed could not be started.",
            hint="Check the gopeed CLI program path, or use Copy URL and run Gopeed yourself.",
        )
        directory = ensure_directory(task.download_dir)
        notes = [
            "Check Gopeed or the download folder for the result.",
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
        _require_gopeed_cli(executable)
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
            "Gopeed's CLI has no header or filename option. The benchmark uses the test URL's filename and no HTTP headers."
        )
        if task.headers:
            driver.add_note("Configured HTTP headers were not passed to Gopeed.")
        return driver
