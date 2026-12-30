"""Cyberdrop-DL adapter using its documented ``download`` command.

Cyberdrop-DL is a site-specific bulk downloader. ``cyberdrop-dl download URL
--download-folder folder --no-update-check`` runs a batch in the background.
It has no generic filename, header, connection-limit or unattended benchmark
interface for an arbitrary direct link.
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
    ensure_directory,
    find_manager_executable,
    launch_detached_process,
    validate_download_url,
)


def _common_cyberdrop_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.extend(
            [
                Path(local) / "Microsoft" / "WinGet" / "Links" / "cyberdrop-dl.exe",
                Path(local) / "Programs" / "cyberdrop-dl" / "cyberdrop-dl.exe",
            ]
        )
    profile = env.get("USERPROFILE")
    if profile:
        candidates.append(Path(profile) / ".local" / "bin" / "cyberdrop-dl.exe")
    appdata = env.get("APPDATA")
    if appdata:
        candidates.extend(
            [
                Path(appdata) / "uv" / "tools" / "cyberdrop-dl" / "Scripts" / "cyberdrop-dl.exe",
                Path(appdata) / "Python" / "Scripts" / "cyberdrop-dl.exe",
            ]
        )
        try:
            root = Path(appdata)
            if root.is_dir():
                # pip --user on Windows installs to
                # %APPDATA%\Python\Python3xx\Scripts and, on some setups,
                # %APPDATA%\Python\Scripts.
                for pattern in (
                    "Python*/Scripts/cyberdrop-dl.exe",
                    "Python/Python*/Scripts/cyberdrop-dl.exe",
                ):
                    for scripts in sorted(root.glob(pattern)):
                        candidates.append(scripts)
        except OSError:
            pass
    return candidates


def find_cyberdrop_executable(
    *, env: Mapping[str, str] | None = None, use_registry: bool = True
) -> Path | None:
    return find_manager_executable(
        ("cyberdrop-dl.exe", "cyberdrop-dl"),
        _common_cyberdrop_paths,
        env=env,
        use_registry=use_registry,
        registry_names=("cyberdrop-dl.exe",),
    )


def build_cyberdrop_command(
    executable: str | os.PathLike[str],
    url: str,
    *,
    download_dir: str | os.PathLike[str],
) -> list[str]:
    """Build the documented ``cyberdrop-dl download --download-folder URL`` command."""
    checked_url = validate_download_url(url)
    directory = ensure_directory(download_dir)
    return [
        str(executable),
        "download",
        "--download-folder",
        str(directory),
        "--no-update-check",
        checked_url,
    ]


class CyberdropManager(DownloadManager):
    id = "cyberdrop"
    name = "Cyberdrop-DL"
    capabilities = ManagerCapabilities.for_manager(
        "cyberdrop",
        headers=False,
        download_dir=True,
        connections=False,
        resume=False,
        live_verified=False,
        note=(
            "Cyberdrop-DL CLI (install cyberdrop-dl-patched, not cyberdrop-dl): "
            "cyberdrop-dl download --download-folder folder URL. It is a site-specific bulk "
            "downloader for its supported hosts, not a general direct-link manager. Only the "
            "URL and base output folder are passed; filename, HTTP headers, connection limits "
            "and unattended benchmarking are not supported. Completion is not reported to the "
            "queue. Not live-tested for supported hosts: a local test link is skipped as an "
            "unsupported host."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_cyberdrop_executable(env=env, use_registry=use_registry)

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        command = build_cyberdrop_command(
            executable, task.url, download_dir=task.download_dir
        )
        launch_detached_process(
            command,
            env=env,
            error_message="Cyberdrop-DL could not be started.",
            hint="Check the cyberdrop-dl program path, or run Cyberdrop-DL yourself in a terminal.",
        )
        directory = ensure_directory(task.download_dir)
        notes = [
            "Cyberdrop-DL runs as a separate background batch process with its console output hidden; check the download folder for results and errors. It skips links to hosts it does not support.",
            "Cyberdrop-DL supports only its documented site list; a supported-host download was not live-tested.",
            "Only the URL and base output folder were passed. Cyberdrop-DL chooses filenames and subfolders, uses its own headers and connection settings, and does not report completion to the queue.",
        ]
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="Cyberdrop-DL CLI download",
            destination=directory,
            message=f"Cyberdrop-DL started a batch download into “{directory}”.",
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
        self.raise_benchmark_unsupported(
            "Use Send resolved link for supported Cyberdrop-DL hosts. It cannot benchmark arbitrary links."
        )
