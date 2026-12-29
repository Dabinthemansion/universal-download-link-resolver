"""Rayburst adapter using its documented external-input argument handoff.

Rayburst (formerly Motrix Next) accepts URL arguments through its single
instance forwarding. The app never reads Rayburst's extension API secret or
configuration; launching Rayburst with the URL opens its add-download flow.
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
    find_existing_file,
    manager_environment,
    registry_app_paths,
    validate_download_url,
    which_from_env,
)


def _common_rayburst_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = env.get(variable)
        if root:
            candidates.append(Path(root) / "Rayburst" / "Rayburst.exe")
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.extend(
            [
                Path(local) / "Programs" / "Rayburst" / "Rayburst.exe",
                Path(local) / "Rayburst" / "Rayburst.exe",
            ]
        )
    return candidates


def find_rayburst_executable(
    *, env: Mapping[str, str] | None = None, use_registry: bool = True
) -> Path | None:
    source = os.environ if env is None else env
    candidates: list[str | os.PathLike[str]] = []
    candidates.extend(which_from_env(("Rayburst.exe", "Rayburst", "rayburst.exe", "rayburst"), source))
    candidates.extend(_common_rayburst_paths(source))
    if use_registry:
        candidates.extend(registry_app_paths(("Rayburst.exe",)))
    return find_existing_file(candidates)


class RayburstManager(DownloadManager):
    id = "rayburst"
    name = "Rayburst"
    capabilities = ManagerCapabilities(
        handoff=True,
        headers=False,
        download_dir=False,
        connections=False,
        benchmark=False,
        resume=False,
        live_verified=False,
        note=(
            "Rayburst receives the final URL as an external-input argument, which opens or "
            "wakes its add-download flow. Folder, filename, headers and connection limits use "
            "Rayburst's own settings; its extension API secret is never read or passed. "
            "Rayburst has no documented unattended CLI benchmark interface. "
            "Not live-tested in this release."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_rayburst_executable(env=env, use_registry=use_registry)

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        checked = validate_download_url(task.url)
        flags = _creationflags_no_window()
        if os.name == "nt":
            flags |= int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        try:
            subprocess.Popen(
                [str(executable), checked],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=manager_environment(env),
                close_fds=True,
                creationflags=flags,
            )
        except OSError as exc:
            raise ManagerError(
                "Rayburst could not be started.",
                hint="Check the Rayburst program path, or use Copy URL and add the link in Rayburst.",
                code="launch_failed",
            ) from exc
        notes = [
            "Rayburst is not live-tested in this release. Confirm the download in Rayburst.",
            "Rayburst opens or wakes its add-download window. Folder, filename, HTTP headers and connection limits are taken from Rayburst's settings, not this app.",
        ]
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="Rayburst external-input argument",
            destination=None,
            message="Rayburst was asked to open the link in its add-download window.",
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
            hint="Use Send resolved link for Rayburst. It has no documented unattended benchmark interface.",
            code="benchmark_unsupported",
        )
