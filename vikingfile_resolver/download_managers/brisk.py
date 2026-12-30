"""Brisk adapter using its documented browser-extension HTTP listener.

Brisk listens on 127.0.0.1:3020 (or the port in its settings) for JSON requests
from its browser extension. The single-download request accepts the URL, an
optional suggested filename, Referer and User-Agent. Folder, connection limits,
other headers and completion reporting are not available through this bridge.
"""

from __future__ import annotations

import json
import subprocess  # noqa: F401 - tests patch subprocess.Popen through this module
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Mapping

from .base import (
    BenchmarkDriver,
    DownloadManager,
    DownloadTask,
    HandoffResult,
    ManagerCapabilities,
    ManagerError,
    find_manager_executable,
    launch_detached_process,
    manager_environment,
    sanitize_error_text,
    validate_download_url,
    wait_for_tcp,
)

BRISK_HOST = "127.0.0.1"
BRISK_PORT = 3020
BRISK_EXTENSION_VERSION = "1.5.0"


class _BriskUnavailable(Exception):
    pass


def _common_brisk_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = env.get(variable)
        if root:
            candidates.append(Path(root) / "Brisk" / "brisk.exe")
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "Brisk" / "brisk.exe")
    return candidates


def find_brisk_executable(
    *, env: Mapping[str, str] | None = None, use_registry: bool = True
) -> Path | None:
    return find_manager_executable(
        ("brisk.exe", "brisk"),
        _common_brisk_paths,
        env=env,
        use_registry=use_registry,
        registry_names=("brisk.exe",),
    )


def _post_json(payload: dict[str, object], *, timeout: float = 20.0) -> object:
    request = urllib.request.Request(
        f"http://{BRISK_HOST}:{BRISK_PORT}/",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(8192).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        exc.close()
        raise ManagerError(
            f"Brisk rejected the request (HTTP {exc.code}).",
            hint="Check Brisk's extension port and its download window, then try again.",
            code="brisk_http_error",
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise _BriskUnavailable(str(exc)) from exc
    try:
        return json.loads(raw) if raw.strip() else None
    except ValueError as exc:
        raise ManagerError(
            "Brisk returned a response that this app could not read.",
            hint="Make sure Brisk's extension port is 3020 in Brisk settings and in the browser extension.",
            code="brisk_bad_response",
        ) from exc


def _launch_brisk(executable: Path, env: Mapping[str, str]) -> None:
    launch_detached_process(
        [str(executable)],
        env=env,
        error_message="Brisk could not be started.",
        hint="Check the Brisk program path, or start Brisk yourself and try again.",
    )


class BriskManager(DownloadManager):
    id = "brisk"
    name = "Brisk"
    capabilities = ManagerCapabilities.for_manager(
        "brisk",
        headers=False,
        download_dir=False,
        connections=False,
        resume=False,
        live_verified=True,
        note=(
            "Brisk receives the link, optional filename, Referer and User-Agent through its "
            "local browser-extension listener on 127.0.0.1:3020. Brisk uses its own folder, "
            "connection and other header settings, and must be running with the default "
            "extension port (the app starts Brisk when needed). Completion is not reported. "
            "Live-tested with Brisk 2.5.0: add-download dialog and file download verified."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_brisk_executable(env=env, use_registry=use_registry)

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        checked = validate_download_url(task.url)
        child_env = manager_environment(env)
        header_map = {name: value for name, value in task.headers}
        data: dict[str, object] = {"url": checked}
        if task.filename:
            data["suggestedName"] = task.filename
        if header_map.get("Referer"):
            data["refererHeader"] = header_map["Referer"]
        if header_map.get("User-Agent"):
            data["userAgent"] = header_map["User-Agent"]
        payload: dict[str, object] = {
            "extensionVersion": BRISK_EXTENSION_VERSION,
            "type": "single",
            "data": data,
        }
        launched = False
        if not wait_for_tcp(BRISK_HOST, BRISK_PORT, timeout=0.0):
            _launch_brisk(executable, child_env)
            launched = True
            wait_for_tcp(BRISK_HOST, BRISK_PORT, timeout=15.0)
        try:
            response = _post_json(payload)
        except _BriskUnavailable as exc:
            if not launched:
                _launch_brisk(executable, child_env)
                wait_for_tcp(BRISK_HOST, BRISK_PORT, timeout=15.0)
                try:
                    response = _post_json(payload)
                except _BriskUnavailable as retry_exc:
                    raise ManagerError(
                        "Brisk is not running or its browser-extension port 3020 is not reachable.",
                        hint="Start Brisk, set its extension port to 3020, then try again.",
                        code="brisk_not_running",
                    ) from retry_exc
            else:
                raise ManagerError(
                    "Brisk started but its browser-extension port 3020 did not answer.",
                    hint="Open Brisk, check its extension port setting, then try again.",
                    code="brisk_not_running",
                ) from exc
        if not isinstance(response, dict) or response.get("captured") is not True:
            raise ManagerError(
                "Brisk did not accept the download request.",
                hint="Open Brisk, close any open dialog, then try again, or use Copy URL.",
                code="brisk_rejected",
            )
        notes = [
            "Check Brisk for the download window or errors.",
            "Brisk uses its own folder and connection settings; the app does not pass them. Completion is not reported to the queue.",
        ]
        if any(name not in {"Referer", "User-Agent"} for name, _value in task.headers):
            notes.append("Brisk receives only Referer and User-Agent; other HTTP headers were not passed.")
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="Brisk browser-extension bridge",
            destination=None,
            message=(
                "Brisk accepted the link"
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
        self.raise_benchmark_unsupported(
            "Use Send resolved link for Brisk. It has no documented unattended benchmark interface."
        )
