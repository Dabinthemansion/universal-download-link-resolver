"""Installer and uninstaller for Universal Download Link Resolver.

The installer runs from the app executable with ``--install`` or from the
``Install Universal Download Link Resolver.cmd`` file beside it. It asks for
whom to install (the current user by default, or all users) and where to
install, then copies the app folder and adds a Start Menu shortcut and an
uninstall entry. The uninstaller runs with ``--uninstall``.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from . import __app_name__, __version__

SCOPE_CURRENT = "current-user"
SCOPE_ALL = "all-users"
SCOPE_CHOICES = (SCOPE_CURRENT, SCOPE_ALL)
SCOPE_LABELS = {
    SCOPE_CURRENT: "Only me (default)",
    SCOPE_ALL: "All users on this computer",
}
SCOPE_DESCRIPTIONS = {
    SCOPE_CURRENT: "Install for you only. This option needs no administrator rights.",
    SCOPE_ALL: "Install for everyone who uses this computer. Windows asks for administrator permission.",
}

EXE_NAME = f"{__app_name__}.exe"
INTERNAL_DIR_NAME = "_internal"
INSTALLER_LAUNCHER_NAME = f"Install {__app_name__}.cmd"
UNINSTALLER_LAUNCHER_NAME = f"Uninstall {__app_name__}.cmd"
SHORTCUT_NAME = f"{__app_name__}.lnk"
UNINSTALL_SUBKEY = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{__app_name__}"

_EXCLUDED_PAYLOAD_NAMES = {
    INSTALLER_LAUNCHER_NAME.casefold(),
    UNINSTALLER_LAUNCHER_NAME.casefold(),
}
_ENV_VAR_RE = re.compile(r"%([^%]+)%")


class InstallerError(Exception):
    """An installer step that stopped with a message for the user."""


class ElevationRequired(InstallerError):
    """The selected task needs administrator rights."""


@dataclass(frozen=True)
class InstallResult:
    """Where the app was installed and which shortcuts were added."""

    target: Path
    scope: str
    shortcut: Path
    uninstaller: Path


# ---------------------------------------------------------------------------
# Defaults and path checks
# ---------------------------------------------------------------------------


def _lookup_env(env: Mapping[str, str], name: str) -> str | None:
    if name in env:
        return str(env[name])
    folded = name.casefold()
    for key, value in env.items():
        if str(key).casefold() == folded:
            return str(value)
    return None


def _env_value(env: Mapping[str, str], name: str, default: str = "") -> str:
    value = _lookup_env(env, name)
    return default if value is None else value


def _home(env: Mapping[str, str]) -> str:
    return _env_value(env, "USERPROFILE") or str(Path.home())


def _require_scope(scope: str) -> str:
    if scope not in SCOPE_CHOICES:
        raise InstallerError("Choose an install option: only me or all users.")
    return scope


def scope_label(scope: str) -> str:
    _require_scope(scope)
    return SCOPE_LABELS[scope]


def default_install_dir(scope: str = SCOPE_CURRENT, *, env: Mapping[str, str] | None = None) -> Path:
    """Return the default install folder for the selected option."""
    _require_scope(scope)
    env = os.environ if env is None else env
    if scope == SCOPE_CURRENT:
        local = _env_value(env, "LOCALAPPDATA") or str(
            Path(_home(env)) / "AppData" / "Local"
        )
        return Path(local) / "Programs" / __app_name__
    program_files = _env_value(env, "ProgramFiles") or r"C:\Program Files"
    return Path(program_files) / __app_name__


def default_start_menu_dir(
    scope: str = SCOPE_CURRENT, *, env: Mapping[str, str] | None = None
) -> Path:
    """Return the Start Menu Programs folder for the selected option."""
    _require_scope(scope)
    env = os.environ if env is None else env
    if scope == SCOPE_CURRENT:
        appdata = _env_value(env, "APPDATA") or str(
            Path(_home(env)) / "AppData" / "Roaming"
        )
        base = Path(appdata)
    else:
        base = Path(_env_value(env, "ProgramData") or r"C:\ProgramData")
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def default_shortcut_path(
    scope: str = SCOPE_CURRENT, *, env: Mapping[str, str] | None = None
) -> Path:
    return default_start_menu_dir(scope, env=env) / SHORTCUT_NAME


def app_data_dir(env: Mapping[str, str] | None = None) -> Path:
    """Return the per-user settings, queue, benchmark and log folder."""
    env = os.environ if env is None else env
    local = _env_value(env, "LOCALAPPDATA") or str(
        Path(_home(env)) / "AppData" / "Local"
    )
    return Path(local) / __app_name__


def default_source_dir() -> Path:
    """Return the app folder that holds the files to install."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1] / "dist" / __app_name__


def default_uninstall_target() -> Path:
    """Return the installed app folder for the running executable."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1] / "dist" / __app_name__


def validate_source(source: str | os.PathLike[str] | None = None) -> Path:
    """Check that the source folder holds the app executable and its _internal folder."""
    path = Path(default_source_dir() if source is None else source).expanduser()
    try:
        path = path.resolve()
    except OSError:
        path = Path(os.path.abspath(str(path)))
    exe = path / EXE_NAME
    internal = path / INTERNAL_DIR_NAME
    if not exe.is_file() or not internal.is_dir():
        raise InstallerError(
            "The installer cannot find the app files. Unpack the full release ZIP, "
            "then run the installer from that folder."
        )
    try:
        next(internal.iterdir())
    except StopIteration:
        raise InstallerError(
            "The installer cannot find the app files. Unpack the full release ZIP, "
            "then run the installer from that folder."
        ) from None
    except OSError as exc:
        raise InstallerError("The installer cannot read the app files.") from exc
    return path


def _norm(path: str | os.PathLike[str]) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(str(path))))


def _same_path(first: str | os.PathLike[str], second: str | os.PathLike[str]) -> bool:
    return _norm(first) == _norm(second)


def _is_within(child: str | os.PathLike[str], parent: str | os.PathLike[str]) -> bool:
    child_norm = _norm(child)
    parent_norm = _norm(parent)
    try:
        return os.path.commonpath([child_norm, parent_norm]) == parent_norm
    except ValueError:
        return False


def _expand_env_vars(text: str, env: Mapping[str, str]) -> str:
    return _ENV_VAR_RE.sub(
        lambda match: (
            value if (value := _lookup_env(env, match.group(1))) is not None else match.group(0)
        ),
        text,
    )


def looks_like_existing_install(path: str | os.PathLike[str]) -> bool:
    root = Path(path)
    return (root / EXE_NAME).is_file() and (root / INTERNAL_DIR_NAME).is_dir()


def normalize_install_dir(
    value: str | os.PathLike[str],
    *,
    source: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Return a checked absolute install folder, or raise InstallerError."""
    env = os.environ if env is None else env
    text = str(value).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    if not text:
        raise InstallerError("Enter an install folder.")
    text = _expand_env_vars(text, env)
    if text == "~" or text.startswith(("~/", "~\\")):
        text = _home(env) + text[1:]
    candidate = Path(text)
    if not candidate.is_absolute():
        raise InstallerError(
            r"Enter a full folder path, like C:\Tools\Universal Download Link Resolver."
        )
    target = Path(os.path.abspath(text))
    if target.parent == target or target == Path(target.anchor):
        raise InstallerError("Choose a folder for the app. Do not use a drive root.")

    system_root = _env_value(env, "SystemRoot") or _env_value(env, "WINDIR") or r"C:\Windows"
    if _is_within(target, system_root):
        raise InstallerError("Choose a folder outside the Windows folder.")
    exact_protected = [
        Path(system_root),
        Path(_env_value(env, "ProgramFiles") or r"C:\Program Files"),
        Path(_env_value(env, "ProgramData") or r"C:\ProgramData"),
    ]
    program_files_x86 = _lookup_env(env, "ProgramFiles(x86)")
    if program_files_x86:
        exact_protected.append(Path(program_files_x86))
    if any(_same_path(target, protected) for protected in exact_protected):
        raise InstallerError("Choose a subfolder for the app, not the top-level folder.")

    if source is not None:
        source_path = Path(source)
        if (
            _same_path(target, source_path)
            or _is_within(target, source_path)
            or _is_within(source_path, target)
        ):
            raise InstallerError("Choose a folder different from the installer files.")

    if target.exists():
        if not target.is_dir():
            raise InstallerError("That location is a file. Choose a folder.")
        try:
            has_items = next(target.iterdir(), None) is not None
        except OSError as exc:
            raise InstallerError("The installer cannot read that folder. Choose another folder.") from exc
        if has_items and not looks_like_existing_install(target):
            raise InstallerError("That folder is not empty. Choose an empty folder or a new folder.")
    return target


def is_admin() -> bool:
    """True when this process has administrator rights."""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Shortcut and uninstall entry
# ---------------------------------------------------------------------------


def _hidden_process_flags() -> int:
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _powershell_executable(env: Mapping[str, str] | None = None) -> str:
    for source_env in (env or {}, os.environ):
        root = _lookup_env(source_env, "SystemRoot") or _lookup_env(source_env, "WINDIR")
        if root:
            candidate = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            if candidate.is_file():
                return str(candidate)
    return "powershell.exe"


def create_shortcut(
    shortcut_path: str | os.PathLike[str],
    target_exe: str | os.PathLike[str],
    working_dir: str | os.PathLike[str],
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Create a Start Menu shortcut for the installed app."""
    shortcut = Path(os.path.abspath(str(shortcut_path)))
    target = Path(os.path.abspath(str(target_exe)))
    work = Path(os.path.abspath(str(working_dir)))
    try:
        shortcut.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise InstallerError("Could not create the Start Menu folder.") from exc

    script = (
        '$ErrorActionPreference = "Stop"\n'
        "$shell = New-Object -ComObject WScript.Shell\n"
        "$link = $shell.CreateShortcut($env:ULR_SHORTCUT_PATH)\n"
        "$link.TargetPath = $env:ULR_SHORTCUT_TARGET\n"
        "$link.WorkingDirectory = $env:ULR_SHORTCUT_WORKDIR\n"
        "$link.IconLocation = $env:ULR_SHORTCUT_ICON\n"
        "$link.Description = $env:ULR_SHORTCUT_DESCRIPTION\n"
        "$link.Save()\n"
    )
    child_env = os.environ.copy()
    child_env.update(
        {
            "ULR_SHORTCUT_PATH": str(shortcut),
            "ULR_SHORTCUT_TARGET": str(target),
            "ULR_SHORTCUT_WORKDIR": str(work),
            "ULR_SHORTCUT_ICON": f"{target},0",
            "ULR_SHORTCUT_DESCRIPTION": __app_name__,
        }
    )
    try:
        result = subprocess.run(
            [
                _powershell_executable(env),
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=_hidden_process_flags(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InstallerError("Could not create the Start Menu shortcut.") from exc
    if result.returncode != 0 or not shortcut.is_file():
        raise InstallerError("Could not create the Start Menu shortcut.")
    return shortcut


def _registry_target(
    scope: str,
    registry_root: int | None,
    registry_subkey: str | None,
):
    import winreg

    _require_scope(scope)
    if registry_root is None:
        registry_root = winreg.HKEY_CURRENT_USER if scope == SCOPE_CURRENT else winreg.HKEY_LOCAL_MACHINE
    return winreg, registry_root, registry_subkey or UNINSTALL_SUBKEY


def uninstall_entry_exists(
    scope: str,
    *,
    registry_root: int | None = None,
    registry_subkey: str | None = None,
) -> bool:
    """True when the app's uninstall entry is present."""
    winreg, root, subkey = _registry_target(scope, registry_root, registry_subkey)
    try:
        key = winreg.OpenKey(root, subkey, 0, winreg.KEY_READ)
    except FileNotFoundError:
        return False
    except OSError:
        return False
    else:
        winreg.CloseKey(key)
        return True


def write_uninstall_entry(
    target_exe: str | os.PathLike[str],
    install_dir: str | os.PathLike[str],
    scope: str,
    *,
    registry_root: int | None = None,
    registry_subkey: str | None = None,
) -> None:
    """Add the app to the Windows uninstall list."""
    winreg, root, subkey = _registry_target(scope, registry_root, registry_subkey)
    exe = Path(os.path.abspath(str(target_exe)))
    folder = Path(os.path.abspath(str(install_dir)))
    try:
        key = winreg.CreateKeyEx(root, subkey, 0, winreg.KEY_WRITE)
    except PermissionError as exc:
        raise ElevationRequired("Administrator permission is needed to change the uninstall list.") from exc
    except OSError as exc:
        raise InstallerError("Could not write the uninstall entry. Run the installer as administrator.") from exc
    try:
        values = (
            ("DisplayName", __app_name__),
            ("DisplayVersion", __version__),
            ("InstallLocation", str(folder)),
            ("DisplayIcon", f"{exe},0"),
            ("UninstallString", f'"{exe}" --uninstall --scope {scope}'),
            ("NoModify", 1),
            ("NoRepair", 1),
        )
        for name, value in values:
            value_type = winreg.REG_DWORD if isinstance(value, int) else winreg.REG_SZ
            winreg.SetValueEx(key, name, 0, value_type, value)
    except PermissionError as exc:
        raise ElevationRequired("Administrator permission is needed to change the uninstall list.") from exc
    except OSError as exc:
        raise InstallerError("Could not write the uninstall entry. Run the installer as administrator.") from exc
    finally:
        winreg.CloseKey(key)


def delete_uninstall_entry(
    scope: str,
    *,
    registry_root: int | None = None,
    registry_subkey: str | None = None,
) -> None:
    """Remove the app from the Windows uninstall list."""
    winreg, root, subkey = _registry_target(scope, registry_root, registry_subkey)
    try:
        winreg.DeleteKey(root, subkey)
    except FileNotFoundError:
        return
    except PermissionError as exc:
        raise ElevationRequired("Administrator permission is needed to change the uninstall list.") from exc
    except OSError as exc:
        raise InstallerError("Could not remove the uninstall entry. Run the uninstaller as administrator.") from exc


def remove_shortcut(shortcut_path: str | os.PathLike[str]) -> None:
    try:
        Path(shortcut_path).unlink()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise InstallerError("Could not remove the Start Menu shortcut. Close the app and try again.") from exc


# ---------------------------------------------------------------------------
# Install and uninstall steps
# ---------------------------------------------------------------------------


def _permission_error(scope: str, env: Mapping[str, str]) -> InstallerError:
    if scope == SCOPE_ALL and not is_admin():
        return ElevationRequired("Administrator permission is needed to install for all users.")
    return InstallerError(
        "Windows denied access to that folder. Choose a folder you can write to, "
        "or run the installer as administrator."
    )


def _copy_payload(source: Path, staging: Path) -> None:
    for entry in sorted(source.iterdir(), key=lambda path: path.name.casefold()):
        if entry.name.casefold() in _EXCLUDED_PAYLOAD_NAMES:
            continue
        destination = staging / entry.name
        if entry.is_dir():
            shutil.copytree(entry, destination, copy_function=shutil.copy2)
        elif entry.is_file():
            shutil.copy2(entry, destination)


def _uninstaller_launcher_text(scope: str) -> str:
    return (
        "@echo off\r\n"
        f'start "" "%~dp0{EXE_NAME}" --uninstall --scope {scope}\r\n'
    )


def _write_uninstaller_launcher(path: Path, scope: str) -> None:
    path.write_bytes(_uninstaller_launcher_text(scope).encode("utf-8"))


def install_app(
    source: str | os.PathLike[str] | None,
    target: str | os.PathLike[str],
    scope: str = SCOPE_CURRENT,
    *,
    env: Mapping[str, str] | None = None,
    shortcut_path: str | os.PathLike[str] | None = None,
    registry_root: int | None = None,
    registry_subkey: str | None = None,
    create_shortcut_file: bool = True,
) -> InstallResult:
    """Copy the app to the target folder and add its shortcut and uninstall entry."""
    env = os.environ if env is None else env
    _require_scope(scope)
    source_dir = validate_source(source)
    target_dir = normalize_install_dir(target, source=source_dir, env=env)
    if getattr(sys, "frozen", False) and _same_path(sys.executable, target_dir / EXE_NAME):
        raise InstallerError(
            "The app is running from that folder. Close it, or choose another folder."
        )
    shortcut = Path(
        shortcut_path
        if shortcut_path is not None
        else default_shortcut_path(scope, env=env)
    )
    shortcut_existed = shortcut.exists()
    registry_existed = uninstall_entry_exists(
        scope, registry_root=registry_root, registry_subkey=registry_subkey
    )

    try:
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(
            tempfile.mkdtemp(
                prefix=f".{target_dir.name}.installing-", dir=str(target_dir.parent)
            )
        )
    except PermissionError as exc:
        raise _permission_error(scope, env) from exc
    except OSError as exc:
        raise InstallerError("Could not create the install folder. Check the path and try again.") from exc

    backup: Path | None = None
    swapped = False
    shortcut_started = False
    registry_attempted = False
    try:
        _copy_payload(source_dir, staging)
        _write_uninstaller_launcher(staging / UNINSTALLER_LAUNCHER_NAME, scope)
        if target_dir.exists():
            backup = target_dir.parent / f".{target_dir.name}.old-{uuid.uuid4().hex[:8]}"
            try:
                target_dir.rename(backup)
            except PermissionError as exc:
                raise InstallerError(
                    "The app is open from that folder. Close it, then try again."
                ) from exc
        staging.rename(target_dir)
        staging = None
        swapped = True

        if create_shortcut_file:
            shortcut_started = True
            create_shortcut(shortcut, target_dir / EXE_NAME, target_dir, env=env)
        registry_attempted = True
        write_uninstall_entry(
            target_dir / EXE_NAME,
            target_dir,
            scope,
            registry_root=registry_root,
            registry_subkey=registry_subkey,
        )
    except BaseException as exc:
        if registry_attempted and not registry_existed:
            try:
                delete_uninstall_entry(
                    scope, registry_root=registry_root, registry_subkey=registry_subkey
                )
            except Exception:
                pass
        if shortcut_started and not shortcut_existed:
            try:
                shortcut.unlink(missing_ok=True)
            except OSError:
                pass
        if swapped and target_dir.exists():
            try:
                shutil.rmtree(target_dir)
            except OSError:
                pass
        if backup is not None and backup.exists() and not target_dir.exists():
            try:
                backup.rename(target_dir)
            except OSError:
                pass
        if staging is not None and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if isinstance(exc, PermissionError):
            raise _permission_error(scope, env) from exc
        if isinstance(exc, InstallerError):
            raise
        if isinstance(exc, OSError):
            raise InstallerError(
                "Could not install the app. Close the app and try again."
            ) from exc
        raise
    if backup is not None and backup.exists():
        shutil.rmtree(backup, ignore_errors=True)
    return InstallResult(
        target=target_dir,
        scope=scope,
        shortcut=shortcut,
        uninstaller=target_dir / UNINSTALLER_LAUNCHER_NAME,
    )


def _ps_literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def cleanup_script(target: str | os.PathLike[str], wait_for_pid: int | None = None) -> str:
    """Return a PowerShell script that removes the app folder after exit."""
    lines = [
        "$ErrorActionPreference = 'SilentlyContinue'",
        "Set-Location -LiteralPath ([System.IO.Path]::GetTempPath())",
    ]
    if wait_for_pid:
        lines.append(f"Wait-Process -Id {int(wait_for_pid)} -Timeout 60")
        lines.append("Start-Sleep -Milliseconds 350")
    lines.append(f"Remove-Item -LiteralPath {_ps_literal(str(target))} -Recurse -Force")
    lines.append("Remove-Item -LiteralPath $PSCommandPath -Force")
    return "\n".join(lines) + "\n"


_cleanup_processes: list[subprocess.Popen] = []


def _track_cleanup_process(process: subprocess.Popen) -> None:
    global _cleanup_processes
    _cleanup_processes = [item for item in _cleanup_processes if item.poll() is None]
    _cleanup_processes.append(process)


def schedule_folder_removal(
    target: str | os.PathLike[str], *, wait_for_pid: int | None = None
) -> Path:
    """Start a hidden helper that deletes the app folder after this process exits."""
    script_path = (
        Path(tempfile.gettempdir())
        / f"ulr-uninstall-{os.getpid()}-{uuid.uuid4().hex[:8]}.ps1"
    )
    try:
        script_path.write_text(
            cleanup_script(target, wait_for_pid), encoding="utf-8-sig"
        )
        process = subprocess.Popen(
            [
                _powershell_executable(),
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-WindowStyle",
                "Hidden",
                "-File",
                str(script_path),
            ],
            cwd=str(Path(tempfile.gettempdir())),
            creationflags=_hidden_process_flags(),
            close_fds=True,
        )
        _track_cleanup_process(process)
    except OSError as exc:
        try:
            script_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise InstallerError(
            f"Could not remove the app folder. Delete it yourself: {target}"
        ) from exc
    return script_path


def uninstall_app(
    target: str | os.PathLike[str] | None,
    scope: str = SCOPE_CURRENT,
    *,
    remove_data: bool = False,
    data_dir: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    shortcut_path: str | os.PathLike[str] | None = None,
    registry_root: int | None = None,
    registry_subkey: str | None = None,
    wait_for_pid: int | None = None,
) -> Path | None:
    """Remove shortcuts, uninstall entry, optional data and the app folder."""
    env = os.environ if env is None else env
    _require_scope(scope)
    target_dir = (
        Path(target) if target is not None else default_uninstall_target()
    )
    shortcut = Path(
        shortcut_path
        if shortcut_path is not None
        else default_shortcut_path(scope, env=env)
    )
    try:
        remove_shortcut(shortcut)
        delete_uninstall_entry(
            scope, registry_root=registry_root, registry_subkey=registry_subkey
        )
        if remove_data:
            if data_dir is not None:
                app_data = Path(data_dir)
                if app_data.name.casefold() != __app_name__.casefold():
                    raise InstallerError("The uninstall request is not valid.")
            else:
                app_data = app_data_dir(env)
            if app_data.exists():
                shutil.rmtree(app_data)
    except PermissionError as exc:
        if scope == SCOPE_ALL and not is_admin():
            raise ElevationRequired(
                "Administrator permission is needed to remove the all-users install."
            ) from exc
        raise InstallerError(
            "Windows denied access. Close the app and try again."
        ) from exc
    except OSError as exc:
        raise InstallerError(
            "Could not remove all app files. Close the app and try again."
        ) from exc

    if not target_dir.is_dir():
        return None
    if wait_for_pid is None:
        running_from_target = getattr(sys, "frozen", False) and _same_path(
            sys.executable, target_dir / EXE_NAME
        )
        wait_for_pid = os.getpid() if running_from_target else None
    return schedule_folder_removal(target_dir, wait_for_pid=wait_for_pid)


# ---------------------------------------------------------------------------
# Elevated helper process
# ---------------------------------------------------------------------------


def _self_command(*args: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    app_py = Path(__file__).resolve().parents[1] / "app.py"
    return [sys.executable, str(app_py), *args]


def build_elevation_command(*args: str) -> tuple[str, str]:
    """Return the executable and parameter text for a UAC elevation request."""
    command = _self_command(*args)
    return command[0], subprocess.list2cmdline(command[1:])


def _shell_execute_runas(executable: str, parameters: str) -> int:
    if os.name != "nt":
        return 0
    try:
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", executable, parameters, None, 0
        )
    except Exception:
        return 0
    return int(result)


def _write_json_atomic(path: Path, payload: dict) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def request_elevation(
    request: dict, *, shell_execute: Callable[[str, str], int] | None = None
) -> tuple[Path, Path, Path]:
    """Write a request file and launch the elevated helper.

    Returns the temporary folder, request file and result file paths.
    """
    temp_dir = Path(tempfile.mkdtemp(prefix="ulr-installer-"))
    request_path = temp_dir / "request.json"
    result_path = temp_dir / "result.json"
    _write_json_atomic(request_path, request)
    executable, parameters = build_elevation_command(
        "--apply-request", str(request_path), str(result_path)
    )
    launcher = shell_execute or _shell_execute_runas
    code = launcher(executable, parameters)
    if code <= 32:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise InstallerError(
            "Administrator permission was not given. Nothing was changed."
        )
    return temp_dir, request_path, result_path


def _apply_request(
    request: object,
    *,
    env: Mapping[str, str] | None = None,
    shortcut_path: str | os.PathLike[str] | None = None,
    registry_root: int | None = None,
    registry_subkey: str | None = None,
) -> dict:
    if not isinstance(request, dict):
        raise InstallerError("The installer request is not valid.")
    action = request.get("action", "install")
    scope = request.get("scope", SCOPE_CURRENT)
    if not isinstance(scope, str) or scope not in SCOPE_CHOICES:
        raise InstallerError("The installer request is not valid.")
    target = request.get("target")
    if not isinstance(target, str) or not target.strip():
        raise InstallerError("The installer request is not valid.")
    if action == "install":
        source = request.get("source")
        if not isinstance(source, str) or not source.strip():
            raise InstallerError("The installer request is not valid.")
        result = install_app(
            source,
            target,
            scope,
            env=env,
            shortcut_path=shortcut_path,
            registry_root=registry_root,
            registry_subkey=registry_subkey,
        )
        return {
            "ok": True,
            "action": "install",
            "target": str(result.target),
            "scope": result.scope,
            "shortcut": str(result.shortcut),
            "uninstaller": str(result.uninstaller),
        }
    if action == "uninstall":
        wait_pid = request.get("wait_for_pid")
        if isinstance(wait_pid, bool) or not isinstance(wait_pid, int):
            wait_pid = None
        data_dir = request.get("data_dir")
        if data_dir is not None and not isinstance(data_dir, str):
            raise InstallerError("The installer request is not valid.")
        cleanup = uninstall_app(
            target,
            scope,
            remove_data=bool(request.get("remove_data")),
            data_dir=data_dir,
            env=env,
            shortcut_path=shortcut_path,
            registry_root=registry_root,
            registry_subkey=registry_subkey,
            wait_for_pid=wait_pid,
        )
        return {
            "ok": True,
            "action": "uninstall",
            "target": target,
            "scope": scope,
            "cleanup": str(cleanup) if cleanup is not None else "",
        }
    raise InstallerError("The installer request is not valid.")


def run_apply_request(
    request_path: str | os.PathLike[str],
    result_path: str | os.PathLike[str],
    *,
    env: Mapping[str, str] | None = None,
    shortcut_path: str | os.PathLike[str] | None = None,
    registry_root: int | None = None,
    registry_subkey: str | None = None,
) -> int:
    """Run one elevated installer or uninstaller request and write its result."""
    destination = Path(result_path)
    try:
        request = json.loads(Path(request_path).read_text(encoding="utf-8"))
        payload = _apply_request(
            request,
            env=env,
            shortcut_path=shortcut_path,
            registry_root=registry_root,
            registry_subkey=registry_subkey,
        )
    except InstallerError as exc:
        payload = {"ok": False, "error": str(exc)}
    except Exception:
        payload = {"ok": False, "error": "The installer could not finish the task."}
    try:
        _write_json_atomic(destination, payload)
    except OSError:
        return 1
    return 0 if payload.get("ok") is True else 1


# ---------------------------------------------------------------------------
# Windows GUI
# ---------------------------------------------------------------------------

_BG = "#f6f3ed"
_PANEL = "#fffdf8"
_INK = "#1f2328"
_MUTED = "#5c6470"
_ACCENT = "#b44a1f"
_ACCENT_ACTIVE = "#963a14"
_ERROR = "#a32a1a"
_BORDER = "#d8d1c5"


def _apply_style(root) -> None:
    from tkinter import ttk

    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    style.configure("Installer.TFrame", background=_BG)
    style.configure("Card.TFrame", background=_PANEL, relief="flat")
    style.configure("Title.TLabel", background=_BG, foreground=_INK, font=("Segoe UI Semibold", 18))
    style.configure("Subtitle.TLabel", background=_BG, foreground=_MUTED, font=("Segoe UI", 10))
    style.configure("Section.TLabel", background=_BG, foreground=_INK, font=("Segoe UI Semibold", 10))
    style.configure("Body.TLabel", background=_BG, foreground=_INK, font=("Segoe UI", 10))
    style.configure("Muted.TLabel", background=_BG, foreground=_MUTED, font=("Segoe UI", 9))
    style.configure("Error.TLabel", background=_BG, foreground=_ERROR, font=("Segoe UI", 9))
    style.configure("Success.TLabel", background=_BG, foreground="#23653a", font=("Segoe UI Semibold", 11))
    style.configure("Installer.TRadiobutton", background=_BG, foreground=_INK, font=("Segoe UI", 10))
    style.map("Installer.TRadiobutton", background=[("active", _BG)])
    style.configure("Installer.TCheckbutton", background=_BG, foreground=_INK, font=("Segoe UI", 10))
    style.map("Installer.TCheckbutton", background=[("active", _BG)])
    style.configure("Accent.TButton", font=("Segoe UI Semibold", 10), padding=(18, 9))
    style.map(
        "Accent.TButton",
        background=[("!disabled", _ACCENT), ("active", _ACCENT_ACTIVE), ("disabled", _BORDER)],
        foreground=[("!disabled", "#ffffff"), ("disabled", _MUTED)],
    )
    style.configure("Secondary.TButton", font=("Segoe UI", 10), padding=(14, 9))
    style.configure("Installer.TEntry", fieldbackground="#ffffff", foreground=_INK, padding=6)


def _center_window(root, width: int, height: int) -> None:
    root.update_idletasks()
    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    x = max(0, (screen_w - width) // 2)
    y = max(0, (screen_h - height) // 3)
    root.geometry(f"{width}x{height}+{x}+{y}")


def _set_window_icon(root) -> None:
    try:
        if getattr(sys, "frozen", False):
            base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
            icon = base / "assets" / "app.ico"
        else:
            icon = Path(__file__).resolve().parents[1] / "assets" / "app.ico"
        if icon.is_file():
            root.iconbitmap(str(icon))
    except Exception:
        pass


class InstallerWindow:
    """The install window: choose the user scope and folder, then install."""

    def __init__(
        self,
        root,
        source: str | os.PathLike[str] | None = None,
        *,
        env: Mapping[str, str] | None = None,
        install_func: Callable[..., InstallResult] | None = None,
        is_admin_func: Callable[[], bool] | None = None,
        elevation_func: Callable[[dict], tuple[Path, Path, Path]] | None = None,
    ) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.root = root
        self.env = os.environ if env is None else env
        self.source = validate_source(source)
        self._install_func = install_func or (
            lambda source_path, target_path, scope: install_app(
                source_path, target_path, scope, env=self.env
            )
        )
        self._is_admin = is_admin_func or is_admin
        self._elevation_func = elevation_func or request_elevation

        self.scope_var = tk.StringVar(value=SCOPE_CURRENT)
        self._default_text = str(default_install_dir(SCOPE_CURRENT, env=self.env))
        self.target_var = tk.StringVar(value=self._default_text)
        self.status_var = tk.StringVar(value="")
        self.start_var = tk.BooleanVar(value=True)
        self._busy = False
        self._elevated: tuple[Path, Path, float] | None = None
        self._poll_job = None
        self.result: InstallResult | None = None

        root.title(f"Install {__app_name__}")
        root.configure(bg=_BG)
        root.resizable(False, False)
        _set_window_icon(root)
        _apply_style(root)
        self._build_form()
        _center_window(root, 680, 500)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_form(self) -> None:
        from tkinter import ttk

        self.main_frame = ttk.Frame(self.root, style="Installer.TFrame", padding=(28, 22, 28, 18))
        self.main_frame.pack(fill="both", expand=True)
        body = self.main_frame

        ttk.Label(body, text=f"Install {__app_name__}", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            body,
            text=f"Version {__version__}  ·  Windows 11",
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(4, 18))

        ttk.Label(body, text="Install for", style="Section.TLabel").pack(anchor="w")
        for scope in SCOPE_CHOICES:
            ttk.Radiobutton(
                body,
                text=SCOPE_LABELS[scope],
                variable=self.scope_var,
                value=scope,
                command=self._scope_changed,
                style="Installer.TRadiobutton",
            ).pack(anchor="w", pady=(8, 0))
            ttk.Label(
                body,
                text=SCOPE_DESCRIPTIONS[scope],
                style="Muted.TLabel",
            ).pack(anchor="w", padx=(22, 0), pady=(1, 0))

        ttk.Label(body, text="Install location", style="Section.TLabel").pack(
            anchor="w", pady=(18, 6)
        )
        location_row = ttk.Frame(body, style="Installer.TFrame")
        location_row.pack(fill="x")
        location_row.columnconfigure(0, weight=1)
        self.location_entry = ttk.Entry(
            location_row,
            textvariable=self.target_var,
            style="Installer.TEntry",
            font=("Segoe UI", 10),
        )
        self.location_entry.grid(row=0, column=0, sticky="ew")
        self.location_entry.bind("<KeyRelease>", self._clear_error)
        self.browse_button = ttk.Button(
            location_row,
            text="Browse...",
            command=self._browse,
            style="Secondary.TButton",
        )
        self.browse_button.grid(row=0, column=1, padx=(8, 0))
        self.default_hint = ttk.Label(
            body,
            text=f"Default: {self._default_text}",
            style="Muted.TLabel",
            wraplength=600,
            justify="left",
        )
        self.default_hint.pack(anchor="w", pady=(6, 0))

        ttk.Label(
            body,
            text=(
                "The installer adds a Start Menu shortcut and an uninstall entry. "
                "Settings, queue data and downloads stay in your own folders."
            ),
            style="Muted.TLabel",
            wraplength=600,
            justify="left",
        ).pack(anchor="w", pady=(18, 0))

        footer = ttk.Frame(body, style="Installer.TFrame")
        footer.pack(side="bottom", fill="x")
        footer.columnconfigure(0, weight=1)
        self.status_label = ttk.Label(
            footer,
            textvariable=self.status_var,
            style="Muted.TLabel",
            wraplength=360,
            justify="left",
        )
        self.status_label.grid(row=0, column=0, sticky="w")
        buttons = ttk.Frame(footer, style="Installer.TFrame")
        buttons.grid(row=0, column=1, sticky="e")
        self.cancel_button = ttk.Button(
            buttons, text="Cancel", command=self._on_close, style="Secondary.TButton"
        )
        self.cancel_button.pack(side="left", padx=(0, 8))
        self.install_button = ttk.Button(
            buttons, text="Install", command=self._on_install, style="Accent.TButton"
        )
        self.install_button.pack(side="left")
        self.root.bind("<Return>", lambda _event: self._on_install())

    def _refresh_default_hint(self) -> None:
        self.default_hint.configure(text=f"Default: {self._default_text}")

    def _scope_changed(self) -> None:
        self._clear_error()
        new_default = str(default_install_dir(self.scope_var.get(), env=self.env))
        current = self.target_var.get().strip().strip('"')
        expanded = _expand_env_vars(current, self.env) if current else ""
        if not current or current == self._default_text or _same_path(expanded, self._default_text):
            self.target_var.set(new_default)
        self._default_text = new_default
        self._refresh_default_hint()

    def _browse(self) -> None:
        from tkinter import filedialog

        current = self.target_var.get().strip().strip('"')
        initial = Path(current) if current else Path.home()
        while not initial.is_dir() and initial.parent != initial:
            initial = initial.parent
        chosen = filedialog.askdirectory(
            parent=self.root,
            initialdir=str(initial),
            title="Choose install folder",
        )
        if chosen:
            self._clear_error()
            self.target_var.set(os.path.normpath(chosen))

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        self.install_button.configure(state=state)
        self.cancel_button.configure(state=state)
        self.browse_button.configure(state=state)
        self.location_entry.configure(state=state)
        for child in self.main_frame.winfo_children():
            if isinstance(child, object) and child.winfo_class() == "TRadiobutton":
                child.configure(state=state)
        if message:
            self.status_var.set(message)
            self.status_label.configure(style="Muted.TLabel")

    def _fail(self, message: str) -> None:
        from tkinter import messagebox

        self.status_var.set(message)
        self.status_label.configure(style="Error.TLabel")
        messagebox.showerror(f"Install {__app_name__}", message, parent=self.root)

    def _clear_error(self, _event=None) -> None:
        if self._busy or self.result is not None:
            return
        if str(self.status_label.cget("style")) == "Error.TLabel":
            self.status_var.set("")
            self.status_label.configure(style="Muted.TLabel")

    def _on_install(self) -> None:
        if self._busy or self.result is not None:
            return
        scope = self.scope_var.get()
        try:
            target = normalize_install_dir(
                self.target_var.get(), source=self.source, env=self.env
            )
        except InstallerError as exc:
            self._fail(str(exc))
            return
        if scope == SCOPE_ALL and not self._is_admin():
            self._start_elevated(
                {
                    "action": "install",
                    "source": str(self.source),
                    "target": str(target),
                    "scope": scope,
                }
            )
            return
        self._set_busy(True, "Installing...")
        self.root.update_idletasks()
        try:
            result = self._install_func(self.source, target, scope)
        except InstallerError as exc:
            self._set_busy(False)
            self._fail(str(exc))
            return
        except Exception:
            self._set_busy(False)
            self._fail("Could not install the app. Close the app and try again.")
            return
        self._show_finished(result)

    def _start_elevated(self, request: dict) -> None:
        self._set_busy(True, "Waiting for administrator permission...")
        self.root.update_idletasks()
        try:
            temp_dir, _request_path, result_path = self._elevation_func(request)
        except InstallerError as exc:
            self._set_busy(False)
            self._fail(str(exc))
            return
        self._elevated = (temp_dir, result_path, time.monotonic())
        self._poll_elevated()

    def _clear_elevated(self) -> None:
        if self._poll_job is not None:
            try:
                self.root.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None
        if self._elevated is not None:
            temp_dir = self._elevated[0]
            self._elevated = None
            shutil.rmtree(temp_dir, ignore_errors=True)

    def _poll_elevated(self) -> None:
        if self._elevated is None:
            return
        _temp_dir, result_path, started = self._elevated
        if result_path.is_file():
            try:
                payload = json.loads(result_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload = {"ok": False, "error": "The installer could not finish the task."}
            self._clear_elevated()
            if isinstance(payload, dict) and payload.get("ok") is True:
                self._show_finished(payload)
            else:
                message = (
                    payload.get("error")
                    if isinstance(payload, dict) and isinstance(payload.get("error"), str)
                    else "The installer could not finish the task."
                )
                self._set_busy(False)
                self._fail(message)
            return
        if time.monotonic() - started > 180:
            self._clear_elevated()
            self._set_busy(False)
            self._fail("The installer did not finish in time. Try again.")
            return
        self._poll_job = self.root.after(150, self._poll_elevated)

    def _show_finished(self, result: InstallResult | dict) -> None:
        from tkinter import ttk

        if isinstance(result, dict):
            try:
                result = InstallResult(
                    target=Path(result["target"]),
                    scope=str(result["scope"]),
                    shortcut=Path(result["shortcut"]),
                    uninstaller=Path(result["uninstaller"]),
                )
            except (KeyError, TypeError):
                self._set_busy(False)
                self._fail("The installer could not finish the task.")
                return
        self.result = result
        self._busy = False
        self.main_frame.destroy()
        self.main_frame = ttk.Frame(self.root, style="Installer.TFrame", padding=(28, 22, 28, 18))
        self.main_frame.pack(fill="both", expand=True)
        body = self.main_frame

        ttk.Label(body, text="Installation complete", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            body,
            text=f"{__app_name__} {__version__} is installed.",
            style="Success.TLabel",
        ).pack(anchor="w", pady=(10, 0))
        ttk.Label(
            body,
            text=f"Install for: {scope_label(result.scope)}",
            style="Body.TLabel",
        ).pack(anchor="w", pady=(16, 0))
        ttk.Label(
            body,
            text=f"Location: {result.target}",
            style="Body.TLabel",
            wraplength=600,
            justify="left",
        ).pack(anchor="w", pady=(4, 0))
        ttk.Label(
            body,
            text="A Start Menu shortcut and an uninstall entry were added.",
            style="Muted.TLabel",
            wraplength=600,
            justify="left",
        ).pack(anchor="w", pady=(12, 0))
        ttk.Label(
            body,
            text=(
                f"Settings, queue data and logs stay in {app_data_dir(self.env)}. "
                "Downloads stay in the folder you chose in the app."
            ),
            style="Muted.TLabel",
            wraplength=600,
            justify="left",
        ).pack(anchor="w", pady=(8, 0))
        ttk.Checkbutton(
            body,
            text=f"Start {__app_name__}",
            variable=self.start_var,
            style="Installer.TCheckbutton",
        ).pack(anchor="w", pady=(22, 0))

        footer = ttk.Frame(body, style="Installer.TFrame")
        footer.pack(side="bottom", fill="x")
        ttk.Button(
            footer, text="Finish", command=self._finish, style="Accent.TButton"
        ).pack(side="right")

    def _finish(self) -> None:
        from tkinter import messagebox

        result = self.result
        if result is not None and self.start_var.get():
            try:
                subprocess.Popen(
                    [str(result.target / EXE_NAME)],
                    cwd=str(result.target),
                    close_fds=True,
                )
            except OSError:
                messagebox.showwarning(
                    f"Install {__app_name__}",
                    "The app could not start. Open it from the Start Menu.",
                    parent=self.root,
                )
        self._on_close()

    def _on_close(self) -> None:
        self._clear_elevated()
        try:
            self.root.destroy()
        except Exception:
            pass


class UninstallWindow:
    """Confirmation window for removing the app."""

    def __init__(
        self,
        root,
        target: str | os.PathLike[str] | None = None,
        scope: str = SCOPE_CURRENT,
        *,
        env: Mapping[str, str] | None = None,
        uninstall_func: Callable[..., Path | None] | None = None,
        is_admin_func: Callable[[], bool] | None = None,
        elevation_func: Callable[[dict], tuple[Path, Path, Path]] | None = None,
    ) -> None:
        import tkinter as tk
        from tkinter import ttk

        _require_scope(scope)
        self.root = root
        self.env = os.environ if env is None else env
        self.target = Path(target) if target is not None else default_uninstall_target()
        self.scope = scope
        self._uninstall_func = uninstall_func or (
            lambda target_path, remove_data: uninstall_app(
                target_path,
                self.scope,
                remove_data=remove_data,
                env=self.env,
            )
        )
        self._is_admin = is_admin_func or is_admin
        self._elevation_func = elevation_func or request_elevation
        self.remove_data_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="")
        self._busy = False
        self._elevated: tuple[Path, Path, float] | None = None
        self._poll_job = None

        root.title(f"Uninstall {__app_name__}")
        root.configure(bg=_BG)
        root.resizable(False, False)
        _set_window_icon(root)
        _apply_style(root)
        self._build_form()
        _center_window(root, 620, 390)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_form(self) -> None:
        from tkinter import ttk

        body = ttk.Frame(self.root, style="Installer.TFrame", padding=(28, 22, 28, 18))
        body.pack(fill="both", expand=True)
        self.body = body
        ttk.Label(body, text=f"Uninstall {__app_name__}", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            body,
            text=f"{__app_name__} {__version__}",
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(4, 18))
        ttk.Label(
            body,
            text="This removes the app files, its Start Menu shortcut and its uninstall entry.",
            style="Body.TLabel",
            wraplength=540,
            justify="left",
        ).pack(anchor="w")
        ttk.Label(
            body,
            text=f"Folder: {self.target}",
            style="Muted.TLabel",
            wraplength=540,
            justify="left",
        ).pack(anchor="w", pady=(8, 0))
        ttk.Label(
            body,
            text="Your downloaded files are never removed.",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(8, 0))
        ttk.Checkbutton(
            body,
            text="Also remove app settings and local data (queue, history, logs)",
            variable=self.remove_data_var,
            style="Installer.TCheckbutton",
        ).pack(anchor="w", pady=(18, 0))

        footer = ttk.Frame(body, style="Installer.TFrame")
        footer.pack(side="bottom", fill="x")
        footer.columnconfigure(0, weight=1)
        self.status_label = ttk.Label(
            footer,
            textvariable=self.status_var,
            style="Error.TLabel",
            wraplength=320,
            justify="left",
        )
        self.status_label.grid(row=0, column=0, sticky="w")
        buttons = ttk.Frame(footer, style="Installer.TFrame")
        buttons.grid(row=0, column=1, sticky="e")
        self.cancel_button = ttk.Button(
            buttons, text="Cancel", command=self._on_close, style="Secondary.TButton"
        )
        self.cancel_button.pack(side="left", padx=(0, 8))
        self.uninstall_button = ttk.Button(
            buttons, text="Uninstall", command=self._on_uninstall, style="Accent.TButton"
        )
        self.uninstall_button.pack(side="left")

    def _set_busy(self, busy: bool, message: str = "") -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        self.uninstall_button.configure(state=state)
        self.cancel_button.configure(state=state)
        if message:
            self.status_var.set(message)
            self.status_label.configure(style="Muted.TLabel")

    def _fail(self, message: str) -> None:
        from tkinter import messagebox

        self.status_var.set(message)
        self.status_label.configure(style="Error.TLabel")
        messagebox.showerror(f"Uninstall {__app_name__}", message, parent=self.root)

    def _on_uninstall(self) -> None:
        if self._busy:
            return
        if self.scope == SCOPE_ALL and not self._is_admin():
            self._start_elevated()
            return
        self._set_busy(True, "Removing...")
        self.root.update_idletasks()
        try:
            self._uninstall_func(self.target, self.remove_data_var.get())
        except ElevationRequired:
            self._start_elevated()
            return
        except InstallerError as exc:
            self._set_busy(False)
            self._fail(str(exc))
            return
        except Exception:
            self._set_busy(False)
            self._fail("Could not remove all app files. Close the app and try again.")
            return
        self._finish_removed()

    def _start_elevated(self) -> None:
        self._set_busy(True, "Waiting for administrator permission...")
        self.root.update_idletasks()
        request = {
            "action": "uninstall",
            "target": str(self.target),
            "scope": self.scope,
            "remove_data": bool(self.remove_data_var.get()),
            "data_dir": str(app_data_dir(self.env)),
            "wait_for_pid": os.getpid(),
        }
        try:
            temp_dir, _request_path, result_path = self._elevation_func(request)
        except InstallerError as exc:
            self._set_busy(False)
            self._fail(str(exc))
            return
        self._elevated = (temp_dir, result_path, time.monotonic())
        self._poll_elevated()

    def _clear_elevated(self) -> None:
        if self._poll_job is not None:
            try:
                self.root.after_cancel(self._poll_job)
            except Exception:
                pass
            self._poll_job = None
        if self._elevated is not None:
            temp_dir = self._elevated[0]
            self._elevated = None
            shutil.rmtree(temp_dir, ignore_errors=True)

    def _poll_elevated(self) -> None:
        if self._elevated is None:
            return
        _temp_dir, result_path, started = self._elevated
        if result_path.is_file():
            try:
                payload = json.loads(result_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload = {"ok": False, "error": "The uninstaller could not finish the task."}
            self._clear_elevated()
            if isinstance(payload, dict) and payload.get("ok") is True:
                self._finish_removed()
            else:
                message = (
                    payload.get("error")
                    if isinstance(payload, dict) and isinstance(payload.get("error"), str)
                    else "The uninstaller could not finish the task."
                )
                self._set_busy(False)
                self._fail(message)
            return
        if time.monotonic() - started > 180:
            self._clear_elevated()
            self._set_busy(False)
            self._fail("The uninstaller did not finish in time. Try again.")
            return
        self._poll_job = self.root.after(150, self._poll_elevated)

    def _finish_removed(self) -> None:
        from tkinter import messagebox

        message = (
            f"{__app_name__} was removed. The app folder is deleted when this window closes. "
            "Your downloads were not changed."
        )
        if self.remove_data_var.get():
            message += " App settings and local data were removed."
        else:
            message += " App settings and local data were kept."
        messagebox.showinfo(f"Uninstall {__app_name__}", message, parent=self.root)
        self._on_close()

    def _on_close(self) -> None:
        self._clear_elevated()
        try:
            self.root.destroy()
        except Exception:
            pass


def run_install_gui(
    source: str | os.PathLike[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    install_func: Callable[..., InstallResult] | None = None,
    is_admin_func: Callable[[], bool] | None = None,
) -> int:
    """Open the installer window and return 0 when it closes."""
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    try:
        InstallerWindow(
            root,
            source,
            env=env,
            install_func=install_func,
            is_admin_func=is_admin_func,
        )
    except InstallerError as exc:
        root.withdraw()
        messagebox.showerror(f"Install {__app_name__}", str(exc))
        root.destroy()
        return 1
    root.mainloop()
    return 0


def run_uninstall_gui(
    target: str | os.PathLike[str] | None = None,
    scope: str = SCOPE_CURRENT,
    *,
    env: Mapping[str, str] | None = None,
    uninstall_func: Callable[..., Path | None] | None = None,
    is_admin_func: Callable[[], bool] | None = None,
) -> int:
    """Open the uninstall confirmation window and return 0 when it closes."""
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    try:
        UninstallWindow(
            root,
            target,
            scope,
            env=env,
            uninstall_func=uninstall_func,
            is_admin_func=is_admin_func,
        )
    except InstallerError as exc:
        root.withdraw()
        messagebox.showerror(f"Uninstall {__app_name__}", str(exc))
        root.destroy()
        return 1
    root.mainloop()
    return 0


# ---------------------------------------------------------------------------
# Command line used by app.py
# ---------------------------------------------------------------------------


def run_command(argv: Sequence[str]) -> int:
    """Run ``--install``, ``--uninstall`` or the elevated ``--apply-request`` helper."""
    import argparse

    args = list(argv)
    if not args:
        return 2
    command = args[0]
    if command == "--install":
        parser = argparse.ArgumentParser(prog=f"{EXE_NAME} --install")
        parser.add_argument("--source", default=None, help="app folder to install")
        namespace = parser.parse_args(args[1:])
        return run_install_gui(namespace.source)
    if command == "--uninstall":
        parser = argparse.ArgumentParser(prog=f"{EXE_NAME} --uninstall")
        parser.add_argument("--scope", choices=SCOPE_CHOICES, default=SCOPE_CURRENT)
        parser.add_argument("--target", default=None, help="installed app folder")
        namespace = parser.parse_args(args[1:])
        target = Path(namespace.target) if namespace.target else default_uninstall_target()
        return run_uninstall_gui(target=target, scope=namespace.scope)
    if command == "--apply-request":
        parser = argparse.ArgumentParser(prog=f"{EXE_NAME} --apply-request")
        parser.add_argument("request", help="request JSON file")
        parser.add_argument("result", help="result JSON file")
        namespace = parser.parse_args(args[1:])
        return run_apply_request(namespace.request, namespace.result)
    return 2
