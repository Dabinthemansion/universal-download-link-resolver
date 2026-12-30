"""Rayburst adapter using its documented external-input argument handoff.

Rayburst (formerly Motrix Next) accepts URL arguments through its single
instance forwarding. The app never reads Rayburst's extension API secret or
configuration; launching Rayburst with the URL opens its add-download flow.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from .base import (
    BenchmarkDriver,
    DownloadManager,
    DownloadTask,
    HandoffResult,
    ManagerCapabilities,
    find_manager_executable,
    launch_detached_process,
    validate_download_url,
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
    return find_manager_executable(
        ("Rayburst.exe", "Rayburst", "rayburst.exe", "rayburst"),
        _common_rayburst_paths,
        env=env,
        use_registry=use_registry,
        registry_names=("Rayburst.exe",),
    )


class RayburstManager(DownloadManager):
    id = "rayburst"
    name = "Rayburst"
    capabilities = ManagerCapabilities.for_manager(
        "rayburst",
        headers=False,
        download_dir=False,
        connections=False,
        resume=False,
        live_verified=True,
        note=(
            "Rayburst receives the final URL as an external-input argument, which opens or "
            "wakes its add-download flow. Folder, filename, headers and connection limits use "
            "Rayburst's own settings; its extension API secret is never read or passed. "
            "Rayburst has no documented unattended CLI benchmark interface. "
            "Live-tested with Rayburst 4.1.4: add-download window and file download verified."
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
        launch_detached_process(
            [str(executable), checked],
            env=env,
            error_message="Rayburst could not be started.",
            hint="Check the Rayburst program path, or use Copy URL and add the link in Rayburst.",
        )
        notes = [
            "Confirm the download in Rayburst.",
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
        self.raise_benchmark_unsupported(
            "Use Send resolved link for Rayburst. It has no documented unattended benchmark interface."
        )
