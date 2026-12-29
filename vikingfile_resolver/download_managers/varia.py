"""Varia adapter using its documented ``varia://download`` protocol and local server.

Varia's single-instance server listens on 127.0.0.1:54682 and reads a JSON list
whose first item is a ``varia://download?url=...&type=regular[&filename=...]``
URI. The app starts Varia when it is not running. Folder, headers and
connection limits are not part of this protocol.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
from pathlib import Path
from typing import Mapping
from urllib.parse import urlencode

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
    wait_for_tcp,
    which_from_env,
)

VARIA_HOST = "127.0.0.1"
VARIA_PORT = 54682


def _common_varia_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = env.get(variable)
        if root:
            candidates.append(Path(root) / "Varia" / "variamain.exe")
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "Varia" / "variamain.exe")
    return candidates


def find_varia_executable(
    *, env: Mapping[str, str] | None = None, use_registry: bool = True
) -> Path | None:
    source = os.environ if env is None else env
    candidates: list[str | os.PathLike[str]] = []
    candidates.extend(which_from_env(("variamain.exe", "variamain"), source))
    candidates.extend(_common_varia_paths(source))
    if use_registry:
        candidates.extend(registry_app_paths(("variamain.exe",)))
    return find_existing_file(candidates)


def build_varia_uri(task: DownloadTask) -> str:
    """Build the documented ``varia://download`` URI for one HTTP link."""
    checked = validate_download_url(task.url)
    params: dict[str, str] = {"url": checked, "type": "regular"}
    if task.filename:
        params["filename"] = task.filename
    return "varia://download?" + urlencode(params)


def _launch_varia(executable: Path, env: Mapping[str, str]) -> None:
    flags = _creationflags_no_window()
    if os.name == "nt":
        flags |= int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    try:
        subprocess.Popen(
            [str(executable)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            close_fds=True,
            creationflags=flags,
        )
    except OSError as exc:
        raise ManagerError(
            "Varia could not be started.",
            hint="Check the Varia program path, or use Copy URL and add the link in Varia.",
            code="launch_failed",
        ) from exc


class VariaManager(DownloadManager):
    id = "varia"
    name = "Varia"
    capabilities = ManagerCapabilities(
        handoff=True,
        headers=False,
        download_dir=False,
        connections=False,
        benchmark=False,
        resume=False,
        live_verified=False,
        note=(
            "Varia receives a varia://download?url=...&type=regular URI through its local "
            "single-instance port on 127.0.0.1:54682; the app starts Varia if needed. "
            "The optional filename is passed. Varia opens its add-download flow and uses its "
            "own folder and connection settings; HTTP headers, pause control and unattended "
            "benchmarking are not available. Not live-tested in this release."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_varia_executable(env=env, use_registry=use_registry)

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        uri = build_varia_uri(task)
        child_env = manager_environment(env)
        if not wait_for_tcp(VARIA_HOST, VARIA_PORT, timeout=0.0):
            _launch_varia(executable, child_env)
            if not wait_for_tcp(VARIA_HOST, VARIA_PORT, timeout=15.0):
                raise ManagerError(
                    "Varia did not open its local handoff port 54682.",
                    hint="Start Varia, wait for its window, then try again or use Copy URL.",
                    code="varia_not_running",
                )
        payload = json.dumps([uri]).encode("utf-8")
        try:
            with socket.create_connection((VARIA_HOST, VARIA_PORT), timeout=5.0) as connection:
                connection.sendall(payload)
        except OSError as exc:
            raise ManagerError(
                "Varia's local handoff port did not accept the link.",
                hint="Wait for Varia's window, then try again.",
                code="varia_send_failed",
            ) from exc
        notes = [
            "Varia is not live-tested in this release. Varia opens its own add-download window; confirm the download there.",
            "Only the link and optional filename were sent. Varia uses its own folder, header and connection settings. Completion is not reported to the queue.",
        ]
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="Varia local varia:// handoff",
            destination=None,
            message=(
                "Varia was asked to open the link in its add-download window"
                + (f" as “{task.filename}”" if task.filename else "")
                + "."
            ),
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
            hint="Use Send resolved link for Varia. It has no documented unattended benchmark interface.",
            code="benchmark_unsupported",
        )
