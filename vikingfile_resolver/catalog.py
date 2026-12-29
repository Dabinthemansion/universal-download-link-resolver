"""Live directory data for the overview and reference pages.

Everything here is read from the real provider registry, environment variables
and manager detection. No connectivity or performance value is invented.
"""

from __future__ import annotations

import os
from typing import Any, Mapping

from .download_managers import get_manager, manager_ids
from .provider_loader import loaded_extension_ids
from .providers import providers

# Short, user-facing descriptions that match each provider implementation.
_PROVIDER_META: dict[str, dict[str, object]] = {
    "vikingfile": {
        "mode": "BROWSER FLOW",
        "summary": "Scans the share page and opens verification pages in your browser. Optional VikingFile-only browser sign-in.",
    },
    "pixeldrain": {
        "mode": "PUBLIC API",
        "summary": "Official file API. An optional key raises request limits; public files resolve without one. List links (/l/) show their files so they can be added to the queue or the Batch Link Inspector.",
    },
    "gofile": {
        "mode": "ACCOUNT API",
        "summary": "Official contents API. GoFile lists files through its API for account tokens; browser fallback is available.",
    },
    "mediafire": {
        "mode": "CORE API",
        "summary": "Core API metadata. A session token adds direct-link retrieval; without it the normal file link is checked.",
    },
    "google_drive": {
        "mode": "DRIVE API",
        "summary": "Drive API metadata or a direct-link probe. Folder links list their files with an API key or access token; direct links need no key.",
    },
    "dropbox": {
        "mode": "LINK PROBE",
        "summary": "Force-download link check. An optional access token adds file metadata and lists shared folders for reference.",
    },
    "onedrive": {
        "mode": "GRAPH API",
        "summary": "Microsoft Graph share lookup. Needs a Graph access token; shared folders list their files with temporary download links.",
    },
    "mega": {
        "mode": "WEB CLIENT",
        "summary": "Decrypts the file name and size locally. The encrypted download opens in MEGA's web client.",
    },
    "datanodes": {
        "mode": "BROWSER FLOW",
        "summary": "Public links use DataNodes' browser flow: a countdown and robot check for signed-out visitors. Free accounts skip the robot check and keep the wait and ads. Optional DATANODES_API_KEY only reads file details; the app does not generate direct links.",
    },
    "filekeeper": {
        "mode": "BROWSER FLOW",
        "summary": "Public links stay in the browser. FileKeeper documents a direct_link API call with a key query parameter, but its scope for other users' files and the link lifetime are not verified. The app makes no API call.",
    },
    "bzzhr": {
        "mode": "HTMX FLOW",
        "summary": "Follows BZZHR's public download button request to the signed CDN link, then probes it. Cloudflare browser checks stay in the browser with Open in browser.",
    },
}


def provider_directory() -> list[dict[str, object]]:
    """Return provider rows with real local configuration status."""
    rows: list[dict[str, object]] = []
    extension_ids = set(loaded_extension_ids())
    for provider in providers():
        pid = provider.id
        is_extension = pid in extension_ids
        meta = _PROVIDER_META.get(pid)
        if meta is None:
            if is_extension:
                meta = {
                    "mode": "EXTENSION",
                    "summary": "Provider extension loaded from the extensions folder. Hosts, credentials and limits come from its own declarations.",
                }
            else:
                meta = {"mode": "PROVIDER", "summary": "Registered download link provider."}
        specs = provider.credentials()
        envs = tuple(spec.env_var for spec in specs)
        required = tuple(spec.env_var for spec in specs if spec.required)
        configured = [name for name in envs if os.environ.get(name, "").strip()]
        missing_required = [name for name in required if name not in configured]
        if missing_required:
            status, tone, detail = "TOKEN NEEDED", "warning", "Missing: " + ", ".join(missing_required)
        elif configured:
            status, tone, detail = "KEY SET", "success", "Configured: " + ", ".join(configured)
        elif pid == "vikingfile":
            status, tone, detail = "BROWSER STEP", "info", "No token needed. Optional sign-in uses browser cookies."
        elif pid == "mega":
            status, tone, detail = "WEB CLIENT", "info", "No token needed. Download opens in MEGA's web client."
        elif pid == "datanodes":
            status, tone, detail = (
                "BROWSER STEP",
                "info",
                "No key needed. Optional DATANODES_API_KEY reads file details only.",
            )
        elif pid == "filekeeper":
            status, tone, detail = (
                "BROWSER STEP",
                "info",
                "No API key is used. Public links download in the browser after the countdown.",
            )
        elif pid == "bzzhr":
            status, tone, detail = (
                "PUBLIC FLOW",
                "success",
                "No token needed. Cloudflare browser checks stay in the browser.",
            )
        elif pid == "gofile":
            status, tone, detail = "TOKEN NEEDED", "warning", "Missing: GOFILE_TOKEN"
        elif pid == "onedrive":
            status, tone, detail = "TOKEN NEEDED", "warning", "Missing: ONEDRIVE_ACCESS_TOKEN"
        elif is_extension:
            env_text = "Declared: " + ", ".join(envs) if envs else "No environment variable is declared."
            status, tone, detail = "LOADED", "success", env_text
        else:
            status, tone, detail = "PUBLIC FLOW", "success", "No optional token is set."
        rows.append(
            {
                "id": pid,
                "name": provider.name,
                "hosts": list(provider.hosts),
                "mode": str(meta.get("mode", "PROVIDER")),
                "summary": str(meta.get("summary", "")),
                "envs": envs,
                "required": required,
                "capabilities": list(provider.capabilities.labels()),
                "api_version": provider.api_version,
                "version": provider.version,
                "status": status,
                "tone": tone,
                "detail": detail,
            }
        )
    return rows


def _manager_engine(app: Any) -> Any:
    """Return the queue engine that owns the shared manager cache, if any."""
    return getattr(getattr(app, "queue_panel", None), "engine", None)


def detect_managers(
    app: Any,
    manual_paths: Mapping[str, str] | None = None,
    *,
    force: bool = False,
) -> list[Any]:
    """Return detected managers through the queue engine's one shared cache.

    Every panel asks here. The engine clears the cache when the manual
    program paths change, and ``force=True`` makes a fresh scan for the
    explicit refresh buttons. Without an engine, detect directly.
    """
    engine = _manager_engine(app)
    if engine is not None:
        return engine.available_managers(manual_paths=manual_paths, force=force)
    from .download_managers import list_manager_info

    return list_manager_info(manual_paths=manual_paths)


def sync_manual_paths(app: Any, paths: Mapping[str, str] | None) -> None:
    """Apply edited manual program paths to the shared detection cache owner."""
    engine = _manager_engine(app)
    if engine is not None:
        engine.set_manual_paths(paths)


def manager_directory(app: Any, *, force: bool = False) -> list[dict[str, object]]:
    """Return manager rows from the shared detection cache and capability data."""
    infos: dict[str, Any] = {}
    try:
        # The queue engine caches the scan; before the Queue page is built,
        # detect_managers() still detects directly so the first Overview rows
        # are right as soon as the window appears.
        infos = {str(getattr(info, "id", "")): info for info in detect_managers(app, force=force)}
    except Exception:
        infos = {}
    rows: list[dict[str, object]] = []
    for index, manager_id in enumerate(manager_ids(), start=1):
        manager = get_manager(manager_id)
        info = infos.get(manager_id)
        caps = getattr(info, "capabilities", None) or manager.capabilities
        ready = bool(getattr(info, "ready", False) and getattr(info, "executable", None))
        handoff = bool(getattr(caps, "handoff", False))
        benchmark = bool(getattr(caps, "benchmark", False))
        live_verified = bool(getattr(caps, "live_verified", False))
        executable = getattr(info, "executable", None)
        message = str(getattr(info, "message", "") or "")
        if not handoff:
            state, tone = "COPY ONLY", "info"
        elif not benchmark:
            state, tone = "HANDOFF ONLY", "info"
        elif ready:
            state, tone = "READY", "success"
        else:
            state, tone = "NOT FOUND", "neutral"
        capabilities: list[str] = []
        if not handoff:
            capabilities.append("Copy URL only")
        else:
            capabilities.append("Benchmark" if benchmark else "Handoff only")
            if benchmark:
                capabilities.append("Resume test" if getattr(caps, "resume", False) else "No resume test")
            if getattr(caps, "headers", False):
                capabilities.append("Headers")
            if getattr(caps, "download_dir", False):
                capabilities.append("Folder")
            if getattr(caps, "connections", False):
                capabilities.append("Connection cap")
        rows.append(
            {
                "index": index,
                "id": manager_id,
                "name": manager.name,
                "state": state,
                "tone": tone,
                "ready": ready,
                "live_verified": live_verified,
                "benchmark": benchmark,
                "path": str(executable) if executable else "",
                "message": message,
                "source": str(getattr(info, "source", "") or ""),
                "capabilities": capabilities,
                "note": str(getattr(manager, "capabilities", None).note if getattr(manager, "capabilities", None) else ""),
            }
        )
    return rows
