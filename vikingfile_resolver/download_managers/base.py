"""Shared download-manager types, safe input checks and process helpers."""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, ClassVar, Iterable, Mapping, NoReturn, Sequence

from ..child_env import PROVIDER_ENV_NAMES, clean_child_environment
from ..resolver import redact_url
from ..url_safety import UrlSafetyError, validate_http_url

_ALLOWED_HEADERS = {
    "referer": "Referer",
    "user-agent": "User-Agent",
    "accept": "Accept",
    "accept-language": "Accept-Language",
    "origin": "Origin",
}
_PARTIAL_SUFFIXES = (
    ".part",
    ".tmp",
    ".download",
    ".crdownload",
    ".partial",
    ".downloading",
    ".filepart",
)
_WINDOWS_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


class ManagerError(Exception):
    """A user-facing download-manager problem with an optional hint."""

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = None,
        code: str = "manager_error",
    ):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.code = code


@dataclass(frozen=True)
class ManagerCapabilities:
    """What a manager's documented interface can do in this app."""

    handoff: bool = True
    headers: bool = False
    download_dir: bool = False
    connections: bool = False
    benchmark: bool = False
    resume: bool = False
    live_verified: bool = True
    speed_limit: bool = False
    queue_pause: bool = False
    untracked_handoff: bool = False
    queue_external: bool = False
    note: str = ""

    @classmethod
    def for_manager(
        cls,
        manager_id: str,
        *,
        headers: bool = False,
        download_dir: bool = False,
        connections: bool = False,
        resume: bool = False,
        live_verified: bool = True,
        note: str = "",
    ) -> "ManagerCapabilities":
        """Build capabilities using the shared manager rules table."""
        from .rules import manager_rules

        rules = manager_rules(manager_id)
        return cls(
            handoff=rules.handoff,
            headers=headers,
            download_dir=download_dir,
            connections=connections,
            benchmark=rules.benchmark,
            resume=resume,
            live_verified=live_verified,
            speed_limit=rules.speed_limit,
            queue_pause=rules.queue_pause,
            untracked_handoff=rules.untracked_handoff,
            queue_external=rules.queue_external,
            note=note,
        )


@dataclass(frozen=True)
class ManagerDetection:
    """Result of looking for a manager on this computer."""

    path: Path | None = None
    usable: bool = True
    note: str = ""


@dataclass(frozen=True)
class ManagerInfo:
    """Detection result plus any manual executable override."""

    id: str
    name: str
    capabilities: ManagerCapabilities
    detected_path: Path | None
    executable: Path | None
    source: str  # "manual", "detected" or "missing"
    installed: bool
    ready: bool
    message: str
    note: str

    @property
    def benchmark_ready(self) -> bool:
        return bool(self.ready and self.capabilities.benchmark and self.executable)

    @property
    def handoff_ready(self) -> bool:
        return bool(self.ready and self.capabilities.handoff and self.executable)


@dataclass(frozen=True)
class HandoffResult:
    """What happened when a resolved URL was sent to a manager."""

    manager_id: str
    manager_name: str
    mode: str
    destination: Path | None
    message: str
    notes: tuple[str, ...] = ()


def manager_environment(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a child-process environment without the resolver's API tokens."""
    return clean_child_environment(env)


def _creationflags_no_window() -> int:
    if os.name != "nt":
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def launch_detached_process(
    command: Sequence[str],
    *,
    error_message: str,
    hint: str,
    env: Mapping[str, str] | None = None,
    cwd: str | os.PathLike[str] | None = None,
) -> None:
    """Start a hidden background child process for a URL handoff.

    On Windows the child gets its own process group so console control events
    for this app do not stop it. ``cwd`` sets the working directory for
    programs that must start from their own install folder.
    """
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
            cwd=cwd,
            close_fds=True,
            creationflags=flags,
        )
    except OSError as exc:
        raise ManagerError(error_message, hint=hint, code="launch_failed") from exc


def validate_download_url(url: str) -> str:
    """Validate a URL that will be passed to another program."""
    try:
        checked = validate_http_url(url)
    except UrlSafetyError as exc:
        messages = {
            "empty": "There is no URL to send to the download manager.",
            "invalid": "The URL is not valid, so it was not sent to the download manager.",
            "scheme": "Only http:// and https:// links can be sent to a download manager.",
            "credentials": "Links with a username or password are not sent to download managers.",
            "control": "The URL contains control characters and was not sent.",
        }
        raise ManagerError(
            messages.get(exc.reason, "The URL is not valid."), code="invalid_url"
        ) from exc
    if checked.startswith("-"):
        raise ManagerError("The URL is not valid.", code="invalid_url")
    return checked


def sanitize_headers(
    headers: Mapping[str, str] | Iterable[tuple[str, str]] | None,
) -> tuple[tuple[str, str], ...]:
    """Allow only non-secret HTTP headers; never cookies or authorization."""
    if not headers:
        return ()
    items = headers.items() if isinstance(headers, Mapping) else headers
    result: list[tuple[str, str]] = []
    seen: set[str] = set()
    count = 0
    for raw_name, raw_value in items:
        count += 1
        if count > len(_ALLOWED_HEADERS):
            raise ManagerError("Too many HTTP headers were provided.", code="header_error")
        name = str(raw_name or "").strip().lower()
        if name not in _ALLOWED_HEADERS:
            raise ManagerError(
                "Only Referer, User-Agent, Accept, Accept-Language and Origin headers "
                "can be passed. Cookies and authorization values are never passed to "
                "download managers.",
                code="header_not_supported",
            )
        if name in seen:
            raise ManagerError("The same HTTP header was given more than once.", code="header_error")
        if not isinstance(raw_value, str):
            raise ManagerError("The HTTP header value is not valid.", code="header_error")
        value = raw_value.strip()
        if (
            not value
            or len(value) > 1024
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)
        ):
            raise ManagerError("The HTTP header value is not valid.", code="header_error")
        seen.add(name)
        result.append((_ALLOWED_HEADERS[name], value))
    return tuple(result)


def parse_header_input(text: str) -> tuple[tuple[str, str], ...]:
    """Parse one optional ``Name: value`` line from the UI without echoing it."""
    value = (text or "").strip()
    if not value:
        return ()
    if ":" not in value:
        raise ManagerError(
            "Enter the header as Name: value, for example Referer: https://example.com/.",
            code="header_error",
        )
    name, raw_value = value.split(":", 1)
    return sanitize_headers(((name.strip(), raw_value.strip()),))


def sanitize_filename(name: str) -> str:
    """Return a safe filename without path separators or control characters."""
    text = str(name or "")
    cleaned = "".join(
        "_" if (ch in '<>:"/\\|?*' or ord(ch) < 32 or ord(ch) == 127) else ch
        for ch in text
    ).strip(" .")
    if not cleaned or cleaned in {".", ".."}:
        raise ManagerError("The filename is not valid for a download manager.", code="bad_filename")
    if len(cleaned) > 180:
        root, extension = os.path.splitext(cleaned)
        if len(extension) > 24:
            extension = ""
        cleaned = root[: 180 - len(extension)].rstrip(" .") + extension
    reserved_stem = cleaned.split(".", 1)[0].strip().lower()
    if reserved_stem in _WINDOWS_RESERVED:
        cleaned = "_" + cleaned
    return cleaned


def ensure_directory(path: str | os.PathLike[str]) -> Path:
    """Create and return an absolute download directory, or raise ManagerError."""
    try:
        directory = Path(path).expanduser().resolve()
        directory.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as exc:
        raise ManagerError(
            "The download folder could not be created or opened.",
            hint="Choose a folder that you can write to, then try again.",
            code="bad_directory",
        ) from exc
    if not directory.is_dir():
        raise ManagerError(
            "The download folder is not a directory.",
            hint="Choose another folder, then try again.",
            code="bad_directory",
        )
    return directory


def wait_for_tcp(
    host: str,
    port: int,
    *,
    timeout: float = 10.0,
    interval: float = 0.2,
) -> bool:
    """Wait until a local TCP endpoint accepts a connection."""
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        try:
            with socket.create_connection((host, int(port)), timeout=0.8):
                return True
        except (OSError, ValueError):
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(max(0.05, interval))


def find_existing_file(candidates: Iterable[str | os.PathLike[str]]) -> Path | None:
    """Return the first candidate that is a file, without duplicates."""
    seen: set[str] = set()
    for item in candidates:
        if not item:
            continue
        try:
            candidate = Path(item).expanduser()
            key = str(candidate).lower()
            if key in seen:
                continue
            seen.add(key)
            if candidate.is_file():
                return candidate
        except (OSError, ValueError):
            continue
    return None


def registry_app_paths(exe_names: Sequence[str]) -> list[Path]:
    """Read Windows App Paths entries for the given executable names."""
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    found: list[Path] = []
    for exe_name in exe_names:
        keys = (
            rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}",
            rf"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}",
        )
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for key_name in keys:
                try:
                    with winreg.OpenKey(hive, key_name) as key:
                        value, _ = winreg.QueryValueEx(key, "")
                except OSError:
                    continue
                if isinstance(value, str) and value.strip():
                    found.append(Path(value.strip().strip('"')))
    return found


_PATH_SCAN = threading.local()
_WINDOWS_DEFAULT_PATHEXT = getattr(shutil, "_WIN_DEFAULT_PATHEXT", ".COM;.EXE;.BAT;.CMD")


class _PathScan:
    """One-pass index of the file names in the directories on a PATH value.

    ``shutil.which`` reads every PATH directory again for each executable
    name. Detection asks for about 35 names, so the same directories are
    listed dozens of times. This index lists each directory once and keeps the
    directory order and extension order that ``shutil.which`` uses, so the
    result is the same.
    """

    def __init__(self, path_value: str) -> None:
        self.path_value = path_value
        raw_extensions = (os.environ.get("PATHEXT") or _WINDOWS_DEFAULT_PATHEXT).split(
            os.pathsep
        )
        # shutil.which drops empty entries and strips trailing dots, so ".EXE."
        # becomes ".EXE" and "." becomes "" (a direct, extensionless match).
        self._extensions = tuple(ext.rstrip(".") for ext in raw_extensions if ext)
        self._extension_keys = tuple(ext.lower() for ext in self._extensions)
        # An empty PATH entry means the current directory; keep the standard
        # lookup for that rare case instead of indexing the working folder.
        self._plain_lookup = any(not part for part in path_value.split(os.pathsep))
        self._dirs: list[tuple[str, frozenset[str]]] = []
        self._curdir_names: frozenset[str] | None = None
        if self._plain_lookup:
            return
        seen: set[str] = set()
        for directory in path_value.split(os.pathsep):
            key = os.path.normcase(directory)
            if key in seen:
                continue
            seen.add(key)
            self._dirs.append((directory, self._scan_directory(directory)))

    @staticmethod
    def _scan_directory(directory: str) -> frozenset[str]:
        names: set[str] = set()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    try:
                        if not entry.is_dir():
                            names.add(entry.name.lower())
                    except OSError:
                        continue
        except OSError:
            return frozenset()
        return frozenset(names)

    def _curdir(self) -> frozenset[str]:
        if self._curdir_names is None:
            self._curdir_names = self._scan_directory(os.curdir)
        return self._curdir_names

    def which(self, name: str) -> str | None:
        if not isinstance(name, str) or not name:
            return shutil.which(name, path=self.path_value)
        if self._plain_lookup or os.path.dirname(name):
            return shutil.which(name, path=self.path_value)
        lower = name.lower()
        if any(lower.endswith(ext) for ext in self._extension_keys):
            candidates = ((lower, name),)
        else:
            candidates = tuple(
                (lower + key, name + ext)
                for key, ext in zip(self._extension_keys, self._extensions)
            )
        directories = self._dirs
        if _win_path_needs_curdir(name):
            # shutil.which puts the current directory in front of PATH for
            # ordinary executable names on Windows unless the
            # NoDefaultCurrentDirectoryInExePath setting says otherwise.
            directories = [(os.curdir, self._curdir()), *directories]
        for directory, names in directories:
            for lookup, suffix in candidates:
                if lookup in names:
                    return os.path.join(directory, suffix)
        return None


def _win_path_needs_curdir(name: str) -> bool:
    """Match the ``shutil.which`` rule for checking the current directory."""
    helper = getattr(shutil, "_win_path_needs_curdir", None)
    if helper is not None:
        try:
            return bool(helper(name, os.F_OK | os.X_OK))
        except Exception:
            pass
    if "NoDefaultCurrentDirectoryInExePath" in os.environ:
        return False
    return not any(sep in name for sep in ("\\", "/"))


@contextmanager
def shared_path_scan(env: Mapping[str, str] | None):
    """Share one PATH index across all manager detections of a batch."""
    source = os.environ if env is None else env
    path_value = source.get("PATH", "")
    if os.name != "nt" or not path_value:
        yield
        return
    previous = getattr(_PATH_SCAN, "active", None)
    if previous is not None and previous.path_value == path_value:
        yield
        return
    _PATH_SCAN.active = _PathScan(path_value)
    try:
        yield
    finally:
        _PATH_SCAN.active = previous


def which_from_env(names: Sequence[str], env: Mapping[str, str] | None) -> list[Path]:
    """Find executables on PATH using a supplied environment."""
    source = os.environ if env is None else env
    path_value = source.get("PATH", "")
    results: list[Path] = []
    if not path_value:
        return results
    if os.name == "nt":
        scan = getattr(_PATH_SCAN, "active", None)
        if scan is None or scan.path_value != path_value:
            scan = _PathScan(path_value) if len(names) > 2 else None
        if scan is not None:
            for name in names:
                try:
                    match = scan.which(name)
                except (OSError, ValueError):
                    match = None
                if match:
                    results.append(Path(match))
            return results
    for name in names:
        try:
            match = shutil.which(name, path=path_value)
        except (OSError, ValueError):
            match = None
        if match:
            results.append(Path(match))
    return results


def find_manager_executable(
    names: Sequence[str],
    extra_paths: Iterable[str | os.PathLike[str]]
    | Callable[[Mapping[str, str]], Iterable[str | os.PathLike[str]]] = (),
    *,
    env: Mapping[str, str] | None = None,
    use_registry: bool = True,
    registry_names: Sequence[str] | None = None,
) -> Path | None:
    """Find an executable on PATH, in common locations and the registry.

    ``extra_paths`` can be a sequence or a function that takes the environment
    mapping and returns extra candidate paths.  ``names`` is checked on PATH
    first, then the extra paths, then the Windows App Paths registry entries.
    """
    source = os.environ if env is None else env
    candidates: list[str | os.PathLike[str]] = []
    candidates.extend(which_from_env(names, source))
    extra = extra_paths(source) if callable(extra_paths) else extra_paths
    candidates.extend(extra)
    if use_registry:
        checked_names = registry_names if registry_names is not None else names[:1]
        candidates.extend(registry_app_paths(tuple(checked_names)))
    return find_existing_file(candidates)


def measure_downloaded_bytes(output_path: Path) -> int:
    """Estimate bytes written for a download by checking its target and parts.

    Some managers create an empty or preallocated target and write progress to a
    part file, so both the target and matching part files are inspected and the
    largest size is returned.
    """
    target = Path(output_path)
    best = 0
    try:
        if target.is_file():
            best = target.stat().st_size
    except OSError:
        best = 0
    directory = target.parent
    try:
        entries = list(directory.iterdir())
    except OSError:
        return best
    lower_name = target.name.lower()
    for entry in entries:
        try:
            if not entry.is_file():
                continue
            name = entry.name.lower()
            if name.endswith(".aria2") or name.endswith(".crawljob"):
                continue
            is_partial = (
                name in {lower_name + suffix for suffix in _PARTIAL_SUFFIXES}
                or (name.startswith(lower_name) and name != lower_name)
            )
            if not is_partial:
                continue
            best = max(best, entry.stat().st_size)
        except OSError:
            continue
    return best


_HTTP_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)


def sanitize_error_text(text: str, *, limit: int = 420) -> str:
    """Remove URLs' query secrets and control characters from error text."""
    if not text:
        return ""
    value = str(text)

    def replace_url(match: re.Match[str]) -> str:
        raw = match.group(0)
        trailing = ""
        while raw and raw[-1] in ".,;:)":
            trailing = raw[-1] + trailing
            raw = raw[:-1]
        return redact_url(raw) + trailing

    value = _HTTP_URL_RE.sub(replace_url, value)
    value = re.sub(
        r"(?i)\b(token|authorization|cookie|password|api[_-]?key)(\s*[:=]\s*)\S+",
        r"\1\2<redacted>",
        value,
    )
    value = "".join(ch if (ord(ch) >= 32 and ord(ch) != 127) else " " for ch in value)
    value = re.sub(r"\s+", " ", value).strip()
    if len(value) > limit:
        value = value[: limit - 1].rstrip() + "…"
    return value


@dataclass(frozen=True)
class DownloadTask:
    """One URL handoff or benchmark download request."""

    url: str
    download_dir: Path
    filename: str | None = None
    connections: int = 4
    headers: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        checked_url = validate_download_url(self.url)
        object.__setattr__(self, "url", checked_url)
        if (
            isinstance(self.connections, bool)
            or not isinstance(self.connections, int)
            or not 1 <= self.connections <= 16
        ):
            raise ManagerError(
                "Connection count must be between 1 and 16.",
                code="bad_connections",
            )
        object.__setattr__(self, "download_dir", Path(self.download_dir))
        object.__setattr__(self, "headers", sanitize_headers(self.headers))
        if self.filename is not None:
            object.__setattr__(self, "filename", sanitize_filename(self.filename))


class BenchmarkDriver(ABC):
    """Controls one owned benchmark download."""

    supports_resume: bool = False
    needs_process_exit: bool = False
    resume_min_seconds: float = 0.0

    def __init__(self, output_path: Path):
        self.output_path = Path(output_path)
        self._notes: list[str] = []

    def add_note(self, note: str) -> None:
        if note and note not in self._notes:
            self._notes.append(note)

    def notes(self) -> tuple[str, ...]:
        return tuple(self._notes)

    def bytes_on_disk(self) -> int:
        return measure_downloaded_bytes(self.output_path)

    @abstractmethod
    def start(self) -> None:
        """Start or enqueue the download."""

    @abstractmethod
    def poll(self) -> tuple[str, str | None]:
        """Return ("running", None), ("exited", None) or ("failed", message)."""

    def interrupt(self) -> None:
        raise ManagerError(
            "This manager does not support a safe command-line interruption for resume tests.",
            code="resume_unsupported",
        )

    def resume(self) -> None:
        raise ManagerError(
            "This manager does not support resuming from a command-line interruption.",
            code="resume_unsupported",
        )

    @abstractmethod
    def cancel(self) -> None:
        """Stop an owned transfer as far as the supported interface allows."""

    @abstractmethod
    def close(self) -> None:
        """Release handles and threads."""


class ProcessBenchmarkDriver(BenchmarkDriver):
    """Own a child process and collect its exit status and error output."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        output_path: Path,
        program_label: str,
        needs_process_exit: bool,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        popen: Callable[..., object] | None = None,
        creationflags: int | None = None,
    ):
        super().__init__(output_path)
        self.command = list(command)
        self.program_label = program_label
        self.needs_process_exit = needs_process_exit
        self.cwd = cwd
        self.env = manager_environment(env)
        self._popen = popen
        self._creationflags = (
            _creationflags_no_window() if creationflags is None else creationflags
        )
        self.process: object | None = None
        self._reader: threading.Thread | None = None
        self._output_tail: deque[str] = deque(maxlen=30)

    def _drain(self, stream: object) -> None:
        if stream is None:
            return
        try:
            for line in stream:  # type: ignore[union-attr]
                text = str(line).strip()
                if text:
                    self._output_tail.append(text)
        except Exception:
            pass

    def _spawn(self) -> None:
        runner = self._popen or subprocess.Popen
        self._output_tail.clear()
        kwargs: dict[str, object] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": self.env,
            "close_fds": True,
        }
        if self.cwd is not None:
            kwargs["cwd"] = str(self.cwd)
        if self._creationflags:
            kwargs["creationflags"] = self._creationflags
        try:
            process = runner(self.command, **kwargs)
        except OSError as exc:
            raise ManagerError(
                f"{self.program_label} could not be started.",
                hint="Check the configured program path, then try again.",
                code="launch_failed",
            ) from exc
        self.process = process
        stream = getattr(process, "stdout", None)
        if stream is not None:
            self._reader = threading.Thread(
                target=self._drain,
                args=(stream,),
                daemon=True,
                name=f"ulr-{self.program_label.lower()}-output",
            )
            self._reader.start()

    def _close_stream(self) -> None:
        stream = getattr(self.process, "stdout", None) if self.process is not None else None
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass
        if self._reader is not None and self._reader.is_alive():
            self._reader.join(timeout=0.3)

    def start(self) -> None:
        if self.process is not None:
            raise ManagerError(f"{self.program_label} was already started.", code="already_started")
        self._spawn()

    def poll(self) -> tuple[str, str | None]:
        if self.process is None:
            return "failed", f"{self.program_label} was not started."
        try:
            code = self.process.poll()  # type: ignore[union-attr]
        except Exception:
            return "failed", f"{self.program_label} status could not be read."
        if code is None:
            return "running", None
        if code == 0:
            return "exited", None
        if self._reader is not None:
            self._reader.join(timeout=0.15)
        tail = " ".join(list(self._output_tail)[-3:])
        detail = sanitize_error_text(tail)
        message = f"{self.program_label} exited with code {code}."
        if detail:
            message += " " + detail
        return "failed", message

    def _stop_process(self) -> None:
        process = self.process
        if process is None:
            return
        try:
            if process.poll() is None:  # type: ignore[union-attr]
                self._terminate_process_tree(process)  # type: ignore[arg-type]
                try:
                    process.wait(timeout=2.0)  # type: ignore[union-attr]
                except Exception:
                    process.kill()  # type: ignore[union-attr]
                    try:
                        process.wait(timeout=2.0)  # type: ignore[union-attr]
                    except Exception:
                        pass
        except Exception:
            pass
        self._close_stream()

    @staticmethod
    def _terminate_process_tree(process: subprocess.Popen) -> None:
        """Stop a manager process and any child it started through a launcher shim."""
        if os.name == "nt":
            taskkill = shutil.which("taskkill")
            if taskkill:
                try:
                    subprocess.run(
                        [taskkill, "/F", "/T", "/PID", str(process.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        timeout=5.0,
                        check=False,
                    )
                    if process.poll() is not None:
                        return
                except Exception:
                    pass
        process.terminate()

    def interrupt(self) -> None:
        self._stop_process()

    def resume(self) -> None:
        self._stop_process()
        self.process = None
        self._reader = None
        self._spawn()

    def cancel(self) -> None:
        self._stop_process()

    def close(self) -> None:
        self._stop_process()
        self.process = None
        self._reader = None


class DownloadManager(ABC):
    """Interface implemented by every download-manager adapter."""

    id: ClassVar[str]
    name: ClassVar[str]
    capabilities: ClassVar[ManagerCapabilities]

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        raise NotImplementedError

    def detection_detail(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> ManagerDetection:
        return ManagerDetection(path=self.detect(env=env, use_registry=use_registry))

    def benchmark_setup_note(self, executable: Path | None) -> str:
        """Return a UI status note when benchmark setup is incomplete."""
        return ""

    def raise_benchmark_unsupported(self, hint: str | None = None) -> NoReturn:
        """Raise the standard error for a manager with no benchmark interface."""
        raise ManagerError(
            self.capabilities.note
            or f"{self.name} has no supported command-line benchmark interface.",
            hint=hint,
            code="benchmark_unsupported",
        )

    def preflight_benchmark(
        self,
        executable: Path,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        """Raise ManagerError when a benchmark cannot start right now."""
        if not self.capabilities.benchmark:
            self.raise_benchmark_unsupported()

    @abstractmethod
    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        """Hand a URL to the manager using its supported interface."""

    @abstractmethod
    def create_benchmark_driver(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        output_path: Path,
        env: Mapping[str, str] | None = None,
    ) -> BenchmarkDriver:
        """Create a driver for one measured benchmark download."""
