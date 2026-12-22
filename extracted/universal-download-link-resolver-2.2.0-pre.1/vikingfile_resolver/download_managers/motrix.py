"""Motrix adapter using the documented ``motrix`` CLI / MDXP bridge.

Motrix's CLI is a client for an already-running Motrix desktop app. The app
never reads or passes bridge tokens; the CLI discovers its local bridge itself.
Benchmarking adds a task with folder, filename, allowed headers and connection
count, monitors the output file, and uses the CLI's pause/resume/remove commands
for resume tests and cleanup.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Mapping, Sequence

from .base import (
    BenchmarkDriver,
    DownloadManager,
    DownloadTask,
    HandoffResult,
    ManagerCapabilities,
    ManagerError,
    _creationflags_no_window,
    ensure_directory,
    find_existing_file,
    manager_environment,
    registry_app_paths,
    sanitize_error_text,
    validate_download_url,
    which_from_env,
)


def _cli_candidates(env: Mapping[str, str]) -> list[str | os.PathLike[str]]:
    candidates: list[str | os.PathLike[str]] = []
    candidates.extend(which_from_env(("motrix.cmd", "motrix.exe", "motrix"), env))
    appdata = env.get("APPDATA")
    if appdata:
        npm = Path(appdata) / "npm"
        candidates.extend([npm / "motrix.cmd", npm / "motrix.exe", npm / "motrix"])
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.extend(
            [
                Path(local) / "pnpm" / "motrix.exe",
                Path(local) / "Volta" / "bin" / "motrix.exe",
            ]
        )
    return candidates


def find_motrix_cli(
    *, env: Mapping[str, str] | None = None, use_registry: bool = True
) -> Path | None:
    source = os.environ if env is None else env
    candidates: list[str | os.PathLike[str]] = _cli_candidates(source)
    if use_registry:
        candidates.extend(registry_app_paths(("motrix.exe",)))
    return find_existing_file(candidates)


def find_motrix_desktop(*, env: Mapping[str, str] | None = None) -> Path | None:
    source = os.environ if env is None else env
    candidates: list[Path] = []
    local = source.get("LOCALAPPDATA")
    if local:
        candidates.extend(
            [
                Path(local) / "Programs" / "Motrix" / "Motrix.exe",
                Path(local) / "Programs" / "motrix" / "Motrix.exe",
            ]
        )
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = source.get(variable)
        if root:
            candidates.append(Path(root) / "Motrix" / "Motrix.exe")
    return find_existing_file(candidates)


def _env_value(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if value:
        return value
    wanted = name.upper()
    for key, item in env.items():
        if str(key).upper() == wanted and item:
            return item
    return None


def _common_node_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = _env_value(env, variable)
        if root:
            candidates.append(Path(root) / "nodejs" / "node.exe")
    local = _env_value(env, "LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "Programs" / "nodejs" / "node.exe")
    return candidates


def _find_node(shim: Path, env: Mapping[str, str]) -> Path:
    candidates: list[str | os.PathLike[str]] = [shim.parent / "node.exe"]
    candidates.extend(which_from_env(("node.exe", "node"), env))
    candidates.extend(_common_node_paths(env))
    node = find_existing_file(candidates)
    if node is None:
        raise ManagerError(
            "Node.js was not found. The Motrix command-line tool needs Node.js 22 or newer.",
            hint="Install Node.js, or use Copy URL and add the link in Motrix yourself.",
            code="motrix_node_missing",
        )
    return node


def _script_from_cli_package(shim: Path) -> Path | None:
    package_dir = shim.parent / "node_modules" / "@motrix" / "cli"
    package_json = package_dir / "package.json"
    try:
        if package_json.is_file():
            data = json.loads(package_json.read_text(encoding="utf-8", errors="replace"))
            bin_field = data.get("bin")
            relatives: list[str] = []
            if isinstance(bin_field, str):
                relatives.append(bin_field)
            elif isinstance(bin_field, dict):
                preferred = bin_field.get("motrix")
                if isinstance(preferred, str):
                    relatives.append(preferred)
                relatives.extend(value for value in bin_field.values() if isinstance(value, str))
            for relative in relatives:
                candidate = (package_dir / relative).resolve()
                try:
                    candidate.relative_to(package_dir.resolve())
                except ValueError:
                    continue
                if candidate.is_file():
                    return candidate
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    return None


def _script_from_cmd_shim(shim: Path) -> Path | None:
    try:
        text = shim.read_text(encoding="utf-8", errors="replace")[:65536]
    except OSError:
        return None
    match = re.search(
        r"node_modules[\\/]+@motrix[\\/]+cli[\\/]+([^\"'\s]+?\.(?:m?js|cjs))",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    relative = Path("node_modules") / "@motrix" / "cli" / match.group(1).replace("\\", "/")
    package_dir = (shim.parent / "node_modules" / "@motrix" / "cli").resolve()
    try:
        candidate = (shim.parent / relative).resolve()
        candidate.relative_to(package_dir)
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def build_motrix_invocation(
    executable: str | os.PathLike[str],
    args: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """Return an argv list that avoids running a .cmd shim through a shell."""
    path = Path(executable)
    try:
        if not path.is_file():
            raise ManagerError(
                "The Motrix CLI program could not be found at the configured path.",
                code="motrix_cli_missing",
            )
    except OSError as exc:
        raise ManagerError(
            "The Motrix CLI program could not be found at the configured path.",
            code="motrix_cli_missing",
        ) from exc
    source = os.environ if env is None else env
    suffix = path.suffix.lower()
    if suffix in {".cmd", ".bat"}:
        script = _script_from_cli_package(path) or _script_from_cmd_shim(path)
        if script is None:
            raise ManagerError(
                "The Motrix CLI shim could not be resolved safely.",
                hint=(
                    "Reinstall @motrix/cli from Motrix Settings > Integration, or configure "
                    "the CLI's .js entry point or a native motrix.exe."
                ),
                code="motrix_cli_unresolved",
            )
        node = _find_node(path, source)
        return [str(node), str(script), *[str(arg) for arg in args]]
    if suffix in {".js", ".mjs", ".cjs"}:
        node = _find_node(path, source)
        return [str(node), str(path), *[str(arg) for arg in args]]
    return [str(path), *[str(arg) for arg in args]]


def _extract_json(stdout: str) -> object | None:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def parse_motrix_task_id(stdout: str) -> str | None:
    data = _extract_json(stdout)
    candidates: list[object] = []
    if isinstance(data, dict):
        candidates.extend([data.get("id"), data.get("taskId")])
        for key in ("task", "data"):
            nested = data.get(key)
            if isinstance(nested, dict):
                candidates.extend([nested.get("id"), nested.get("taskId")])
    for value in candidates:
        if isinstance(value, str):
            text = value.strip()
            if 0 < len(text) <= 200 and all(ord(ch) >= 32 and ord(ch) != 127 for ch in text):
                return text
    return None


def _cli_error_detail(result: subprocess.CompletedProcess[str]) -> str:
    raw = (result.stderr or "").strip() or (result.stdout or "").strip()
    data = _extract_json(result.stdout or "") or _extract_json(result.stderr or "")
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            raw = str(error.get("message") or raw)
        elif isinstance(error, str):
            raw = error
    return sanitize_error_text(raw, limit=240)


def _raise_for_cli_code(
    result: subprocess.CompletedProcess[str], action: str
) -> None:
    code = result.returncode
    if code == 0:
        return
    detail = _cli_error_detail(result)
    if code == 2:
        raise ManagerError(
            f"Motrix CLI rejected the {action} request as a usage error.",
            hint="Update the Motrix desktop app and @motrix/cli, then try again.",
            code="motrix_usage",
        )
    if code == 3:
        raise ManagerError(
            "Motrix is not running or its local bridge is not reachable.",
            hint="Start Motrix, wait for its main window, then try again.",
            code="motrix_not_running",
        )
    if code == 4:
        raise ManagerError(
            "Motrix rejected the local bridge credentials.",
            hint="Reinstall the command-line tool from Motrix Settings > Integration, or pair the bridge again.",
            code="motrix_auth",
        )
    if code == 6:
        raise ManagerError(
            "Motrix could not be opened because the desktop app was not found.",
            code="motrix_missing",
        )
    message = f"Motrix could not complete the {action} request."
    if detail:
        message += " " + detail
    raise ManagerError(
        message,
        hint="Check Motrix for an error, then try again.",
        code="motrix_command_failed",
    )


class MotrixManager(DownloadManager):
    id = "motrix"
    name = "Motrix"
    capabilities = ManagerCapabilities(
        handoff=True,
        headers=True,
        download_dir=True,
        connections=True,
        benchmark=True,
        resume=True,
        note=(
            "Uses the documented motrix command-line tool (MDXP). Motrix desktop "
            "must be running and @motrix/cli installed. Folder, filename, allowed "
            "HTTP headers and connection count are passed; pause/resume is used "
            "for the resume test."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_motrix_cli(env=env, use_registry=use_registry)

    def detection_detail(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ):
        from .base import ManagerDetection

        cli = find_motrix_cli(env=env, use_registry=use_registry)
        if cli is not None:
            if cli.suffix.lower() in {".cmd", ".bat", ".js", ".mjs", ".cjs"}:
                try:
                    _find_node(cli, os.environ if env is None else env)
                except ManagerError:
                    return ManagerDetection(
                        path=cli,
                        usable=False,
                        note=(
                            "The Motrix command-line tool was found, but Node.js was not found. "
                            "Install Node.js 22 or newer, then Refresh detection. You can also "
                            "set the CLI path manually."
                        ),
                    )
            return ManagerDetection(path=cli, usable=True)
        desktop = find_motrix_desktop(env=env)
        if desktop is not None:
            return ManagerDetection(
                path=desktop,
                usable=False,
                note=(
                    "Motrix is installed, but the motrix command-line tool was not found. "
                    "In Motrix, open Settings > Integration and install the command-line "
                    "tool, then try again. You can also set the CLI path manually."
                ),
            )
        return ManagerDetection()

    def _invoke_cli(
        self,
        executable: Path,
        args: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        timeout: float = 20.0,
    ) -> subprocess.CompletedProcess[str]:
        invocation = build_motrix_invocation(executable, args, env=env)
        try:
            return subprocess.run(
                invocation,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=manager_environment(env),
                creationflags=_creationflags_no_window(),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ManagerError(
                "The Motrix command-line tool did not respond in time.",
                hint="Check that Motrix is running and responsive, then try again.",
                code="motrix_timeout",
            ) from exc
        except OSError as exc:
            raise ManagerError(
                "The Motrix command-line tool could not be started.",
                hint="Check Node.js and the Motrix CLI path, then try again.",
                code="motrix_launch_failed",
            ) from exc

    @staticmethod
    def _build_add_args(task: DownloadTask) -> list[str]:
        directory = ensure_directory(task.download_dir)
        args = [
            "--json",
            "add",
            validate_download_url(task.url),
            "--save-dir",
            str(directory),
            "--connections",
            str(task.connections),
        ]
        if task.filename:
            args.extend(["--filename", task.filename])
        for name, value in task.headers:
            args.extend(["--header", f"{name}: {value}"])
        return args

    def preflight_benchmark(
        self,
        executable: Path,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        result = self._invoke_cli(executable, ["--json", "stats"], env=env, timeout=8.0)
        _raise_for_cli_code(result, "status check")

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        result = self._invoke_cli(executable, self._build_add_args(task), env=env, timeout=20.0)
        _raise_for_cli_code(result, "add")
        task_id = parse_motrix_task_id(result.stdout or "")
        directory = ensure_directory(task.download_dir)
        destination = directory / task.filename if task.filename else directory
        notes: list[str] = []
        if task.headers:
            notes.append(f"{len(task.headers)} allowed HTTP header(s) were passed to Motrix.")
        if task_id is None:
            notes.append(
                "Motrix accepted the request but did not return a task id; check Motrix's task list."
            )
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="Motrix CLI (MDXP)",
            destination=destination,
            message=(
                "Motrix accepted the download"
                + (f" as “{task.filename}”." if task.filename else ".")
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
        if not task.filename:
            raise ManagerError("Motrix benchmarking needs a test filename.", code="bad_filename")
        return _MotrixDriver(self, executable, task, output_path, env)


class _MotrixDriver(BenchmarkDriver):
    supports_resume = True
    needs_process_exit = False

    def __init__(
        self,
        adapter: MotrixManager,
        executable: Path,
        task: DownloadTask,
        output_path: Path,
        env: Mapping[str, str] | None,
    ):
        super().__init__(output_path)
        self.adapter = adapter
        self.executable = executable
        self.task = task
        self.env = env
        self.task_id: str | None = None
        self._next_poll = 0.0
        self._error_count = 0
        self._missing_count = 0
        self._cancelled = False

    def start(self) -> None:
        result = self.adapter._invoke_cli(
            self.executable, self.adapter._build_add_args(self.task), env=self.env, timeout=20.0
        )
        _raise_for_cli_code(result, "add")
        self.task_id = parse_motrix_task_id(result.stdout or "")
        if self.task_id is None:
            self.add_note(
                "Motrix did not return a task id. Progress is monitored from the output file, "
                "and pause/remove commands cannot be sent for this task."
            )
        self._next_poll = time.monotonic() + 0.5

    def poll(self) -> tuple[str, str | None]:
        if self.task_id is None:
            return "running", None
        now = time.monotonic()
        if now < self._next_poll:
            return "running", None
        self._next_poll = now + 0.75
        try:
            result = self.adapter._invoke_cli(
                self.executable, ["--json", "list"], env=self.env, timeout=8.0
            )
            _raise_for_cli_code(result, "task status")
        except ManagerError as exc:
            self._error_count += 1
            if self._error_count >= 3:
                return "failed", exc.message
            return "running", None
        data = _extract_json(result.stdout or "")
        if isinstance(data, dict):
            tasks = data.get("tasks")
        elif isinstance(data, list):
            tasks = data
        else:
            tasks = None
        if not isinstance(tasks, list):
            self._error_count += 1
            if self._error_count >= 3:
                return "failed", "Motrix CLI returned an unexpected task list."
            return "running", None
        task = next(
            (
                item
                for item in tasks
                if isinstance(item, dict) and str(item.get("id") or item.get("taskId") or "") == self.task_id
            ),
            None,
        )
        if task is None:
            self._missing_count += 1
            if self._missing_count >= 3:
                return "failed", "Motrix no longer lists the benchmark download."
            return "running", None
        self._error_count = 0
        self._missing_count = 0
        status = str(task.get("status") or "").lower()
        if "error" in status or "fail" in status:
            detail = task.get("error") or task.get("errorMessage") or task.get("message") or ""
            message = f"Motrix reported a download error (status: {status or 'error'})."
            clean = sanitize_error_text(str(detail), limit=200)
            if clean:
                message += " " + clean
            return "failed", message
        return "running", None

    def _require_task_id(self, action: str) -> str:
        if not self.task_id:
            raise ManagerError(
                f"Motrix did not return a task id, so the app cannot {action} this benchmark task.",
                hint="Update Motrix and @motrix/cli, then run the benchmark again.",
                code="motrix_task_id_missing",
            )
        return self.task_id

    def interrupt(self) -> None:
        task_id = self._require_task_id("pause")
        result = self.adapter._invoke_cli(
            self.executable, ["--json", "pause", task_id], env=self.env, timeout=10.0
        )
        _raise_for_cli_code(result, "pause")
        time.sleep(0.25)
        self._next_poll = 0.0

    def resume(self) -> None:
        task_id = self._require_task_id("resume")
        result = self.adapter._invoke_cli(
            self.executable, ["--json", "resume", task_id], env=self.env, timeout=10.0
        )
        _raise_for_cli_code(result, "resume")
        self._next_poll = 0.0

    def cancel(self) -> None:
        if self._cancelled or not self.task_id:
            return
        self._cancelled = True
        try:
            result = self.adapter._invoke_cli(
                self.executable, ["--json", "remove", self.task_id], env=self.env, timeout=10.0
            )
            _raise_for_cli_code(result, "remove")
        except ManagerError as exc:
            self.add_note("The Motrix benchmark task could not be removed automatically: " + exc.message)

    def close(self) -> None:
        return
