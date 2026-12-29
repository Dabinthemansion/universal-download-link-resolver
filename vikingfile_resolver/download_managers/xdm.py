"""XDM (Xtreme Download Manager) adapter using its documented headless CLI.

``xdm-app --headless`` downloads URLs directly without its GUI state and exits
with 0 on success or 1 on failure. It accepts folder, filename, connection
count and allowed request headers. Interrupted headless downloads start over,
so resume tests are not available.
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
    sanitize_filename,
    sanitize_headers,
    validate_download_url,
    which_from_env,
)


def _common_xdm_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.extend(
            [
                Path(local) / "Microsoft" / "WinGet" / "Links" / "xdm-app.exe",
                Path(local) / "Programs" / "XDM" / "xdm-app.exe",
                Path(local) / "XDM" / "xdm-app.exe",
                Path(local) / "Programs" / "Xtreme Download Manager" / "xdm-app.exe",
                Path(local) / "Programs" / "xdm-app" / "xdm-app.exe",
            ]
        )
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = env.get(variable)
        if root:
            candidates.extend(
                [
                    Path(root) / "XDM" / "xdm-app.exe",
                    Path(root) / "xdm-app" / "xdm-app.exe",
                    Path(root) / "Xtreme Download Manager" / "xdm-app.exe",
                ]
            )
    return candidates


def find_xdm_executable(
    *, env: Mapping[str, str] | None = None, use_registry: bool = True
) -> Path | None:
    source = os.environ if env is None else env
    candidates: list[str | os.PathLike[str]] = []
    candidates.extend(which_from_env(("xdm-app.exe", "xdm-app"), source))
    candidates.extend(_common_xdm_paths(source))
    if use_registry:
        candidates.extend(registry_app_paths(("xdm-app.exe",)))
    return find_existing_file(candidates)


def build_xdm_command(
    executable: str | os.PathLike[str],
    url: str,
    *,
    download_dir: str | os.PathLike[str],
    filename: str | None = None,
    connections: int = 8,
    headers: tuple[tuple[str, str], ...] | list[tuple[str, str]] = (),
    overwrite: bool = False,
) -> list[str]:
    """Build the documented ``xdm-app --headless`` download command."""
    checked_url = validate_download_url(url)
    directory = ensure_directory(download_dir)
    if (
        isinstance(connections, bool)
        or not isinstance(connections, int)
        or not 1 <= connections <= 16
    ):
        raise ManagerError("Connection count must be between 1 and 16.", code="bad_connections")
    command = [
        str(executable),
        "--headless",
        "-o",
        str(directory),
        "-s",
        str(connections),
    ]
    if filename:
        command.extend(["-f", sanitize_filename(filename)])
    if overwrite:
        command.append("--overwrite")
    for name, value in sanitize_headers(headers):
        command.extend(["-H", f"{name}: {value}"])
    command.extend(["--quiet", checked_url])
    return command


class XdmManager(DownloadManager):
    id = "xdm"
    name = "XDM"
    capabilities = ManagerCapabilities(
        handoff=True,
        headers=True,
        download_dir=True,
        connections=True,
        benchmark=True,
        resume=False,
        live_verified=False,
        note=(
            "XDM headless CLI: xdm-app --headless -o folder -f name -s connections "
            "-H \"Name: value\" URL. Folder, filename, allowed HTTP headers and connection "
            "count are passed. Headless runs are separate from the XDM desktop queue; "
            "interrupted runs restart from zero, so resume tests are skipped. "
            "Not live-tested in this release."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_xdm_executable(env=env, use_registry=use_registry)

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        command = build_xdm_command(
            executable,
            task.url,
            download_dir=task.download_dir,
            filename=task.filename,
            connections=task.connections,
            headers=task.headers,
            overwrite=False,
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
                "XDM could not be started.",
                hint="Check the xdm-app program path, or use Copy URL and add the link in XDM.",
                code="launch_failed",
            ) from exc
        directory = ensure_directory(task.download_dir)
        destination = directory / task.filename if task.filename else directory
        notes = [
            "XDM is not live-tested in this release. Check XDM headless output or the download folder for the result.",
            "XDM runs in headless mode, separate from its desktop window and download list. If a file with that name exists, XDM saves it with a new name.",
        ]
        if task.headers:
            notes.append(f"{len(task.headers)} allowed HTTP header(s) were passed to XDM.")
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="XDM headless command line",
            destination=destination,
            message=f"XDM started downloading into “{directory}”.",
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
        command = build_xdm_command(
            executable,
            task.url,
            download_dir=directory,
            filename=output_path.name,
            connections=task.connections,
            headers=task.headers,
            overwrite=True,
        )
        driver = ProcessBenchmarkDriver(
            command,
            output_path=output_path,
            program_label="XDM",
            needs_process_exit=True,
            cwd=directory,
            env=env,
        )
        driver.add_note(
            "XDM is not live-tested in this release; benchmarking is covered only by tests with fake executables."
        )
        driver.add_note(
            "XDM headless mode has no pause or resume command; it writes the target file and exits."
        )
        return driver
