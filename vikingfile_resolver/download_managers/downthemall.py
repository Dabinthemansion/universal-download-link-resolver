"""DownThemAll! browser-extension detection (copy-only, no automatic handoff).

DownThemAll! is a WebExtension for Firefox, Chrome and Edge. It has no desktop
program, CLI, native-messaging host or local HTTP bridge that another app can
call. This adapter detects the extension in common browser profiles and
reports honestly that automatic handoff and benchmarking are unavailable.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping

from .base import (
    BenchmarkDriver,
    DownloadManager,
    DownloadTask,
    HandoffResult,
    ManagerCapabilities,
    ManagerDetection,
    ManagerError,
)

_EXTENSION_MARKERS = ("dtalite@downthemall.org", "downthemall")
_MAX_PREFS_BYTES = 16 * 1024 * 1024
_NO_AUTO_NOTE = (
    "DownThemAll! is a browser extension only. It has no desktop program, command line "
    "or local interface, so automatic handoff and benchmarking are not available. "
    "Use Copy URL, then add the link in the DownThemAll! extension."
)


def _file_mentions(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size > _MAX_PREFS_BYTES:
            return False
        text = path.read_text(encoding="utf-8", errors="replace").lower()
    except OSError:
        return False
    return any(marker in text for marker in _EXTENSION_MARKERS)


def _find_extension(env: Mapping[str, str]) -> Path | None:
    appdata = env.get("APPDATA")
    if appdata:
        profiles = Path(appdata) / "Mozilla" / "Firefox" / "Profiles"
        try:
            if profiles.is_dir():
                for profile in sorted(profiles.iterdir()):
                    candidate = profile / "extensions.json"
                    if _file_mentions(candidate):
                        return candidate
        except OSError:
            pass
    local = env.get("LOCALAPPDATA")
    if not local:
        return None
    roots = (
        Path(local) / "Google" / "Chrome" / "User Data",
        Path(local) / "Microsoft" / "Edge" / "User Data",
        Path(local) / "BraveSoftware" / "Brave-Browser" / "User Data",
        Path(local) / "Chromium" / "User Data",
    )
    for root in roots:
        try:
            if not root.is_dir():
                continue
            profiles = [
                item
                for item in sorted(root.iterdir())
                if item.is_dir()
                and (item.name == "Default" or item.name.startswith("Profile "))
            ]
        except OSError:
            continue
        for profile in profiles:
            for name in ("Secure Preferences", "Preferences"):
                candidate = profile / name
                if _file_mentions(candidate):
                    return candidate
    return None


class DownThemAllManager(DownloadManager):
    id = "downthemall"
    name = "DownThemAll!"
    capabilities = ManagerCapabilities(
        handoff=False,
        headers=False,
        download_dir=False,
        connections=False,
        benchmark=False,
        resume=False,
        live_verified=True,
        note=_NO_AUTO_NOTE,
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        source = os.environ if env is None else env
        return _find_extension(source)

    def detection_detail(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> ManagerDetection:
        path = self.detect(env=env, use_registry=use_registry)
        if path is not None:
            return ManagerDetection(
                path=path,
                usable=False,
                note=(
                    "DownThemAll! browser-extension data was found, but it is extension-only "
                    "and has no desktop program or local interface for automatic handoff."
                ),
            )
        return ManagerDetection(path=None, usable=False, note=_NO_AUTO_NOTE)

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        raise ManagerError(_NO_AUTO_NOTE, code="handoff_unsupported")

    def create_benchmark_driver(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        output_path: Path,
        env: Mapping[str, str] | None = None,
    ) -> BenchmarkDriver:
        raise ManagerError(_NO_AUTO_NOTE, code="benchmark_unsupported")
