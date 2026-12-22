"""Find Free Download Manager and pass it a resolved URL.

Only the public download URL is passed to FDM. Browser cookies are never put
on the command line or handed to FDM.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Mapping, Sequence

from .child_env import clean_child_environment
from .url_safety import UrlSafetyError, validate_http_url


class FdmError(Exception):
    """FDM is missing or could not be started."""

    def __init__(self, message: str, *, hint: str | None = None):
        super().__init__(message)
        self.message = message
        self.hint = hint


_FDM_RELATIVE = (
    Path("Free Download Manager") / "fdm.exe",
    Path("FreeDownloadManager.ORG") / "Free Download Manager" / "fdm.exe",
    Path("Softdeluxe") / "Free Download Manager" / "fdm.exe",
)

_REGISTRY_KEYS = (
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\fdm.exe",
    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\fdm.exe",
)


def _registry_candidates() -> list[Path]:
    if os.name != "nt":
        return []
    import winreg

    found: list[Path] = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for key_name in _REGISTRY_KEYS:
            try:
                with winreg.OpenKey(hive, key_name) as key:
                    value, _ = winreg.QueryValueEx(key, "")
            except OSError:
                continue
            if isinstance(value, str) and value.strip():
                found.append(Path(value.strip().strip('"')))
    return found


def find_fdm_executable(
    *,
    env: Mapping[str, str] | None = None,
    extra_candidates: Sequence[str | os.PathLike[str]] = (),
    use_registry: bool = True,
) -> Path | None:
    """Return the first existing fdm.exe, or None."""
    environment = os.environ if env is None else env
    candidates: list[Path] = []

    on_path = shutil.which("fdm", path=environment.get("PATH"))
    if on_path:
        candidates.append(Path(on_path))

    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = environment.get(variable)
        if root:
            for relative in _FDM_RELATIVE:
                candidates.append(Path(root) / relative)

    local = environment.get("LOCALAPPDATA")
    if local:
        for relative in _FDM_RELATIVE:
            candidates.append(Path(local) / "Programs" / relative)

    candidates.extend(Path(item) for item in extra_candidates)
    if use_registry:
        candidates.extend(_registry_candidates())

    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


_PROBLEMS: dict[str, str] = {
    "empty": "There is no resolved URL to send to Free Download Manager.",
    "invalid": "The resolved URL is not valid, so it was not sent to FDM.",
    "scheme": "Only http:// and https:// links can be opened in FDM.",
    "credentials": "Links with a username or password are not sent to FDM.",
    "control": "The resolved URL contains control characters and was not sent to FDM.",
}


def _validate_url(url: str) -> str:
    try:
        return validate_http_url(url)
    except UrlSafetyError as exc:
        raise FdmError(_PROBLEMS[exc.reason]) from exc


def build_fdm_command(executable: str | os.PathLike[str], url: str) -> list[str]:
    """Build the argument list for FDM.

    FDM accepts a URL as its first positional argument (the same form browsers
    and the classic ``fdm.exe [-fs] [-url=]url`` syntax use).
    """
    return [str(executable), _validate_url(url)]


def open_in_fdm(
    url: str,
    *,
    executable: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    use_registry: bool = True,
    popen: Callable[..., object] | None = None,
) -> Path:
    """Ask FDM to add *url* as a download. Return the FDM executable used."""
    checked_url = _validate_url(url)

    if executable is None:
        fdm_path = find_fdm_executable(env=env, use_registry=use_registry)
        if fdm_path is None:
            raise FdmError(
                "Free Download Manager (fdm.exe) was not found on this computer.",
                hint=(
                    "Install FDM, or add its folder to PATH, then try again. "
                    "You can still use Copy URL and paste the link into FDM."
                ),
            )
    else:
        fdm_path = Path(executable)
        if not fdm_path.is_file():
            raise FdmError(
                "The Free Download Manager program could not be found at the expected path.",
                hint="Reinstall FDM, then try again. You can still use Copy URL.",
            )

    command = build_fdm_command(fdm_path, checked_url)
    runner = subprocess.Popen if popen is None else popen
    try:
        runner(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=clean_child_environment(env),
            close_fds=True,
        )
    except OSError as exc:
        raise FdmError(
            "Free Download Manager could not be started.",
            hint=(
                "Try opening FDM yourself, then use Copy URL and paste the link. "
                "The browser cookies used by this app are never passed to FDM."
            ),
        ) from exc
    return fdm_path
