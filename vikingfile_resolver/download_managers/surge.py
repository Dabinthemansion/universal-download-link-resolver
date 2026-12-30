"""Surge adapter using its documented ``surge add`` CLI command.

``surge add URL --output folder`` adds a download to an already-running Surge
TUI or headless server. It accepts only the URL and output folder; filename,
headers and connection counts use Surge's own settings. Surge does not report
completion to this app.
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
    find_manager_executable,
    manager_environment,
    sanitize_error_text,
    validate_download_url,
)


def _common_surge_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.extend(
            [
                Path(local) / "Microsoft" / "WinGet" / "Links" / "surge.exe",
                Path(local) / "Programs" / "Surge" / "surge.exe",
            ]
        )
    profile = env.get("USERPROFILE")
    if profile:
        candidates.append(Path(profile) / "scoop" / "shims" / "surge.exe")
    program_data = env.get("ProgramData")
    if program_data:
        candidates.append(Path(program_data) / "chocolatey" / "bin" / "surge.exe")
    return candidates


def find_surge_executable(
    *, env: Mapping[str, str] | None = None, use_registry: bool = True
) -> Path | None:
    return find_manager_executable(
        ("surge.exe", "surge"),
        _common_surge_paths,
        env=env,
        use_registry=use_registry,
        registry_names=("surge.exe",),
    )


def build_surge_command(
    executable: str | os.PathLike[str],
    url: str,
    *,
    download_dir: str | os.PathLike[str],
) -> list[str]:
    """Build the documented ``surge add URL --output folder`` command."""
    checked_url = validate_download_url(url)
    directory = ensure_directory(download_dir)
    return [str(executable), "add", checked_url, "--output", str(directory)]


class SurgeManager(DownloadManager):
    id = "surge"
    name = "Surge"
    capabilities = ManagerCapabilities.for_manager(
        "surge",
        headers=False,
        download_dir=True,
        connections=False,
        resume=False,
        live_verified=True,
        note=(
            "Surge CLI: surge add URL --output folder adds the link to an already-running "
            "Surge TUI or headless server (surge server start). Only the URL and download "
            "folder are passed; Surge chooses the filename and uses its own header and "
            "connection settings. Surge does not report completion to this app, so queue "
            "items stay untracked. No unattended benchmark interface is supported. "
            "Live-tested with Surge 0.13.1 headless server."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_surge_executable(env=env, use_registry=use_registry)

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        command = build_surge_command(
            executable, task.url, download_dir=task.download_dir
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
                timeout=20.0,
                env=manager_environment(env),
                close_fds=True,
                creationflags=_creationflags_no_window(),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ManagerError(
                "Surge did not answer in time.",
                hint="Check the running Surge server, then try again, or use Copy URL.",
                code="surge_timeout",
            ) from exc
        except OSError as exc:
            raise ManagerError(
                "Surge could not be started.",
                hint="Check the Surge program path, or use Copy URL and add the link in Surge.",
                code="launch_failed",
            ) from exc
        if result.returncode != 0:
            detail = sanitize_error_text(
                (result.stderr or "").strip() or (result.stdout or "").strip(), limit=240
            )
            message = "Surge did not accept the link."
            if detail:
                message += " " + detail
            raise ManagerError(
                message,
                hint=(
                    "Start Surge's TUI or `surge server start`, wait until its local server is "
                    "ready, then try again. `surge add` needs a running Surge instance."
                ),
                code="surge_command_failed",
            )
        directory = ensure_directory(task.download_dir)
        notes = [
            "Surge needs its TUI or headless server running. Check Surge for progress and errors.",
            "Surge uses its own filename, header and connection settings; only the link and folder were passed. Completion is not reported to the queue.",
        ]
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="Surge CLI add",
            destination=directory,
            message=f"Surge accepted the link into its queue for “{directory}”.",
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
            "Use Send resolved link for Surge. It has no documented unattended benchmark interface."
        )
