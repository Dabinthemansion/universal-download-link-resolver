"""Plexo adapter using its documented local browser bridge.

Plexo's browser bridge listens on 127.0.0.1 ports 19288-19290. A link is
offered with POST /add (which probes the URL) and confirmed with POST /confirm
using the returned token. Plexo then shows the link as a pending download.
The bridge requires Plexo to be running and has no folder, header or benchmark
control.
"""

from __future__ import annotations

import json
import os
import subprocess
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
    _creationflags_no_window,
    find_existing_file,
    manager_environment,
    registry_app_paths,
    sanitize_error_text,
    validate_download_url,
    wait_for_tcp,
    which_from_env,
)

PLEXO_HOST = "127.0.0.1"
PLEXO_PORTS = (19288, 19289, 19290)


class _PlexoUnavailable(Exception):
    pass


class _PlexoHTTPError(Exception):
    def __init__(self, status: int, body: str) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


def _common_plexo_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.extend(
            [
                Path(local) / "Programs" / "Plexo" / "plexo.exe",
                Path(local) / "Plexo" / "plexo.exe",
            ]
        )
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = env.get(variable)
        if root:
            candidates.append(Path(root) / "Plexo" / "plexo.exe")
    return candidates


def find_plexo_executable(
    *, env: Mapping[str, str] | None = None, use_registry: bool = True
) -> Path | None:
    source = os.environ if env is None else env
    candidates: list[str | os.PathLike[str]] = []
    candidates.extend(which_from_env(("plexo.exe", "plexo"), source))
    candidates.extend(_common_plexo_paths(source))
    if use_registry:
        candidates.extend(registry_app_paths(("plexo.exe",)))
    return find_existing_file(candidates)


def _http_json(
    port: int,
    path: str,
    *,
    payload: dict[str, object] | None = None,
    timeout: float = 20.0,
) -> object:
    url = f"http://{PLEXO_HOST}:{port}{path}"
    data: bytes | None = None
    headers = {"Accept": "application/json"}
    method = "GET"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
        method = "POST"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(16384).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read(4096).decode("utf-8", "replace")
        except Exception:
            pass
        finally:
            exc.close()
        raise _PlexoHTTPError(exc.code, body) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise _PlexoUnavailable(str(exc)) from exc
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _ping(port: int) -> bool:
    try:
        data = _http_json(port, "/ping", timeout=1.5)
    except (_PlexoUnavailable, _PlexoHTTPError):
        return False
    return isinstance(data, dict) and data.get("app") == "plexo"


def _launch_plexo(executable: Path, env: Mapping[str, str]) -> None:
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
            "Plexo could not be started.",
            hint="Check the Plexo program path, or start Plexo yourself and try again.",
            code="launch_failed",
        ) from exc


def _wait_for_plexo(*, launch: Path | None, env: Mapping[str, str], timeout: float) -> int | None:
    deadline = time.monotonic() + timeout
    while True:
        for port in PLEXO_PORTS:
            if _ping(port):
                return port
        if launch is not None:
            _launch_plexo(launch, env)
            launch = None
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.25)


class PlexoManager(DownloadManager):
    id = "plexo"
    name = "Plexo"
    capabilities = ManagerCapabilities(
        handoff=True,
        headers=False,
        download_dir=False,
        connections=False,
        benchmark=False,
        resume=False,
        live_verified=False,
        note=(
            "Plexo receives the link and optional filename through its local browser bridge "
            "on 127.0.0.1 ports 19288-19290 (the app starts Plexo if needed). Plexo lists "
            "the link as a pending download for you to start. Folder, HTTP headers, "
            "connection limits and completion reporting are not available. "
            "Not live-tested in this release."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_plexo_executable(env=env, use_registry=use_registry)

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        checked = validate_download_url(task.url)
        child_env = manager_environment(env)
        port: int | None = None
        for candidate in PLEXO_PORTS:
            if _ping(candidate):
                port = candidate
                break
        if port is None:
            port = _wait_for_plexo(launch=executable, env=child_env, timeout=15.0)
        if port is None:
            raise ManagerError(
                "Plexo is not running or its local browser bridge did not answer.",
                hint="Start Plexo, wait for its window, then try again or use Copy URL.",
                code="plexo_not_running",
            )
        body: dict[str, object] = {"url": checked}
        if task.filename:
            body["fileName"] = task.filename
        try:
            response = _http_json(port, "/add", payload=body, timeout=25.0)
        except _PlexoHTTPError as exc:
            reason = ""
            try:
                data = json.loads(exc.body)
                if isinstance(data, dict) and isinstance(data.get("reason"), str):
                    reason = sanitize_error_text(data["reason"], limit=180)
            except ValueError:
                pass
            if exc.status == 422:
                message = "Plexo did not accept the link."
                if reason:
                    message += " " + reason
                raise ManagerError(
                    message,
                    hint="Check that the link opens in a browser or try Copy URL.",
                    code="plexo_rejected",
                ) from exc
            raise ManagerError(
                f"Plexo rejected the link request (HTTP {exc.status}).",
                hint="Check Plexo's browser bridge and try again.",
                code="plexo_http_error",
            ) from exc
        except _PlexoUnavailable as exc:
            raise ManagerError(
                "Plexo closed its local browser bridge before answering.",
                hint="Wait for Plexo's window, then try again.",
                code="plexo_not_running",
            ) from exc
        token = response.get("token") if isinstance(response, dict) else None
        if (
            not isinstance(token, str)
            or not token.strip()
            or len(token) > 200
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in token)
        ):
            raise ManagerError(
                "Plexo returned an invalid handoff response.",
                hint="Update Plexo, or use Copy URL.",
                code="plexo_bad_response",
            )
        try:
            _http_json(port, "/confirm", payload={"token": token}, timeout=10.0)
        except _PlexoHTTPError as exc:
            raise ManagerError(
                "Plexo did not confirm the pending link in time.",
                hint="Try Send resolved link again.",
                code="plexo_confirm_failed",
            ) from exc
        except _PlexoUnavailable as exc:
            raise ManagerError(
                "Plexo closed its local browser bridge before confirmation.",
                hint="Wait for Plexo's window, then try again.",
                code="plexo_not_running",
            ) from exc
        notes = [
            "Plexo is not live-tested in this release. Check Plexo's window for the pending link and start it there.",
            "Only the link and optional filename were sent. Plexo uses its own folder, header and connection settings. Completion is not reported to the queue.",
        ]
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="Plexo local browser bridge",
            destination=None,
            message=(
                "Plexo received the link"
                + (f" for “{task.filename}”" if task.filename else "")
                + " and shows it as a pending download."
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
            hint="Use Send resolved link for Plexo. It has no documented unattended benchmark interface.",
            code="benchmark_unsupported",
        )
