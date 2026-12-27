"""Automatic loading of provider extensions from a local folder.

Loading is opt-in. Extensions are trusted Python code: when loading is enabled,
each ``*.py`` file in the extensions folder runs inside the app process. Every
provider still has to pass the same contract validation, credential and host
checks as the built-in providers.
"""

from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import logging
import os
import sys
import types
from dataclasses import dataclass
from pathlib import Path

from . import __app_name__
from .providers import (
    Provider,
    providers,
    register_provider,
    restore_providers,
    validate_provider_contract,
)

log = logging.getLogger(__name__)

EXTENSIONS_DIR_ENV = "VIKINGFILE_RESOLVER_EXTENSIONS_DIR"
_MAX_MESSAGE = 300
_MAX_FILES = 50


@dataclass(frozen=True)
class LoadedExtension:
    """One extension file that loaded without a problem."""

    file: str
    providers: tuple[str, ...]


@dataclass(frozen=True)
class ExtensionProblem:
    """One extension file that was not loaded, with a short reason."""

    file: str
    message: str


@dataclass(frozen=True)
class ExtensionReport:
    """Result of one load call."""

    directory: str
    enabled: bool
    files: int = 0
    loaded: tuple[LoadedExtension, ...] = ()
    problems: tuple[ExtensionProblem, ...] = ()

    @property
    def provider_ids(self) -> tuple[str, ...]:
        return tuple(pid for item in self.loaded for pid in item.providers)

    @property
    def ok(self) -> bool:
        return not self.problems


# File path -> (module name, provider objects) for every extension this loader
# registered. unload_extensions() removes only these exact objects.
_LOADED: dict[str, tuple[str, tuple[Provider, ...]]] = {}
# True while load_extensions() runs, so a file cannot reload or unload from
# inside its own import.
_LOADING = False


def loaded_extension_ids() -> tuple[str, ...]:
    """Return the provider ids that the loader added from extension files."""
    return tuple(item.id for _, loaded in _LOADED.values() for item in loaded)


def extensions_dir() -> Path:
    """Return the folder scanned for provider extension files."""
    override = os.environ.get(EXTENSIONS_DIR_ENV)
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / __app_name__ / "extensions"
    return Path.home() / ".vikingfile-download-resolver" / "extensions"


def ensure_extensions_dir(directory: Path | str | None = None) -> Path:
    """Create the extensions folder when needed and return its path."""
    path = Path(directory) if directory is not None else extensions_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _clean_message(exc: BaseException) -> str:
    if isinstance(exc, SyntaxError):
        where = f" at line {exc.lineno}" if exc.lineno else ""
        text = f"Syntax error{where}: {exc.msg}"
    else:
        text = " ".join(str(exc).split())
        text = f"{type(exc).__name__}: {text}" if text else type(exc).__name__
    return text[:_MAX_MESSAGE]


def _candidate_files(directory: Path) -> list[Path]:
    try:
        entries = list(directory.iterdir())
    except OSError:
        return []
    files: list[Path] = []
    for entry in entries:
        if not entry.is_file():
            continue
        if entry.suffix.lower() != ".py" or entry.name.startswith(("_", ".")):
            continue
        files.append(entry)
    return sorted(files, key=lambda item: (item.name.lower(), item.name))


def _module_providers(module: types.ModuleType) -> list[Provider]:
    """Return provider instances exposed by a module, in definition order."""
    found: list[Provider] = []

    def add(value: object) -> None:
        if isinstance(value, Provider) and all(value is not item for item in found):
            found.append(value)

    for value in vars(module).values():
        if isinstance(value, (tuple, list)):
            for item in value:
                add(item)
        else:
            add(value)
    return found


def _restore_module(name: str, previous: types.ModuleType | None) -> None:
    if previous is None:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = previous


def _reject(
    before: tuple[Provider, ...],
    module_name: str,
    previous_module: types.ModuleType | None,
    path: Path,
    message: str,
) -> ExtensionProblem:
    """Undo everything a file changed and return its problem."""
    restore_providers(before)
    _restore_module(module_name, previous_module)
    return ExtensionProblem(path.name, message)


def _load_file(path: Path) -> LoadedExtension | ExtensionProblem:
    before = providers()
    digest = hashlib.sha256(str(path.absolute()).encode("utf-8")).hexdigest()[:12]
    module_name = f"_vikingfile_extension_{digest}"
    # SourceFileLoader accepts the .py suffix in any letter case.
    loader = importlib.machinery.SourceFileLoader(module_name, str(path))
    spec = importlib.util.spec_from_loader(module_name, loader)
    if spec is None:
        return ExtensionProblem(path.name, "This file could not be loaded as a Python module.")
    module = importlib.util.module_from_spec(spec)
    previous_module = sys.modules.get(module_name)
    sys.modules[module_name] = module
    error: BaseException | None = None
    previous_bytecode = sys.dont_write_bytecode
    # Do not write __pycache__ files into the user's extensions folder.
    sys.dont_write_bytecode = True
    try:
        loader.exec_module(module)
    except (Exception, SystemExit) as exc:
        error = exc
    finally:
        sys.dont_write_bytecode = previous_bytecode
    if error is not None:
        return _reject(before, module_name, previous_module, path, _clean_message(error))

    # A file may call register_provider() while it imports; any other module-level
    # Provider instances are validated together and registered after the import.
    existing = list(providers())
    candidates: list[Provider] = []
    for item in _module_providers(module):
        if all(item is not current for current in existing) and all(item is not other for other in candidates):
            candidates.append(item)
    if candidates:
        try:
            for candidate in candidates:
                validate_provider_contract(candidate, existing=tuple(existing))
                existing.append(candidate)
            for candidate in candidates:
                register_provider(candidate)
        except Exception as exc:
            return _reject(before, module_name, previous_module, path, _clean_message(exc))

    # A file may add providers. It may not replace, remove or reorder the
    # providers that were registered before it.
    current = providers()
    kept_order = [item for item in current if any(item is old for old in before)]
    if len(kept_order) != len(before) or any(a is not b for a, b in zip(kept_order, before)):
        return _reject(
            before,
            module_name,
            previous_module,
            path,
            "This file tried to replace, remove or reorder an existing provider. "
            "Extension files can only add new providers.",
        )
    added = tuple(item for item in current if all(item is not old for old in before))
    if not added:
        return _reject(
            before,
            module_name,
            previous_module,
            path,
            "No provider was found. Define an ExtensionProvider subclass and create an instance, "
            "or call register_provider().",
        )
    _LOADED[str(path)] = (module_name, added)
    return LoadedExtension(path.name, tuple(item.id for item in added))


def unload_extensions() -> tuple[str, ...]:
    """Remove every provider that the loader added and clear its state."""
    if _LOADING:
        raise RuntimeError("Provider extensions are loading and cannot be unloaded now.")
    removed: list[str] = []
    tracked = list(_LOADED.values())
    _LOADED.clear()
    for module_name, loaded in tracked:
        current = providers()
        kept = tuple(item for item in current if all(item is not mine for mine in loaded))
        if len(kept) != len(current):
            removed.extend(item.id for item in current if any(item is mine for mine in loaded))
            restore_providers(kept)
        if sys.modules.get(module_name) is not None:
            sys.modules.pop(module_name, None)
    return tuple(removed)


def load_extensions(
    directory: Path | str | None = None,
    *,
    enabled: bool = True,
) -> ExtensionReport:
    """Load provider extension files, or unload them when loading is off.

    When ``enabled`` is false, nothing in the folder is read or run. Every call
    first removes the providers added by the previous call, so the same call
    can be used for a reload. One broken file never stops the other files or
    the app: its reason is returned in the report instead.
    """
    global _LOADING
    if _LOADING:
        raise RuntimeError("Provider extensions are already loading.")
    unload_extensions()
    _LOADING = True
    try:
        return _load_folder(Path(directory) if directory is not None else extensions_dir(), enabled)
    finally:
        _LOADING = False


def _load_folder(path: Path, enabled: bool) -> ExtensionReport:
    report_directory = str(path)
    if not enabled:
        return ExtensionReport(directory=report_directory, enabled=False)
    files = _candidate_files(path)
    loaded: list[LoadedExtension] = []
    problems: list[ExtensionProblem] = []
    for file_path in files[:_MAX_FILES]:
        snapshot = providers()
        try:
            outcome: LoadedExtension | ExtensionProblem = _load_file(file_path)
        except Exception as exc:  # A loader bug must never stop the app or leave a half load.
            log.exception("Unexpected failure while loading extension %s", file_path.name)
            restore_providers(snapshot)
            outcome = ExtensionProblem(file_path.name, _clean_message(exc))
        if isinstance(outcome, LoadedExtension):
            loaded.append(outcome)
            log.info("Provider extension loaded: %s -> %s", outcome.file, ", ".join(outcome.providers))
        else:
            problems.append(outcome)
            log.warning("Provider extension not loaded: %s: %s", outcome.file, outcome.message)
    if len(files) > _MAX_FILES:
        problems.append(
            ExtensionProblem(
                f"{len(files) - _MAX_FILES} more files",
                f"Only the first {_MAX_FILES} extension files are loaded.",
            )
        )
    return ExtensionReport(
        directory=report_directory,
        enabled=True,
        files=len(files),
        loaded=tuple(loaded),
        problems=tuple(problems),
    )
