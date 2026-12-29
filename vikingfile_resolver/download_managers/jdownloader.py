"""JDownloader 2 adapter.

Handoff uses either the documented FolderWatch ``.crawljob`` format (which can
set folder, filename and chunk count and auto-start) or, when no folderwatch
folder exists, the documented ``JDownloader2.exe -a URL`` startup command,
which adds the link to the LinkGrabber for confirmation.

Benchmarking needs the FolderWatch add-on (its watched folder must exist); the
driver writes a single-file crawljob and monitors the download folder. The
integration never closes or restarts JDownloader 2.
"""

from __future__ import annotations

import os
import subprocess
import time
import uuid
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
    ensure_directory,
    find_existing_file,
    manager_environment,
    registry_app_paths,
    sanitize_filename,
    validate_download_url,
    which_from_env,
)


def _common_jd_paths(env: Mapping[str, str]) -> list[Path]:
    candidates: list[Path] = []
    local = env.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "JDownloader 2" / "JDownloader2.exe")
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = env.get(variable)
        if root:
            candidates.append(Path(root) / "JDownloader 2" / "JDownloader2.exe")
    return candidates


def find_jdownloader_executable(
    *,
    env: Mapping[str, str] | None = None,
    use_registry: bool = True,
) -> Path | None:
    source = os.environ if env is None else env
    candidates: list[str | os.PathLike[str]] = []
    candidates.extend(which_from_env(("JDownloader2.exe", "JDownloader2"), source))
    candidates.extend(_common_jd_paths(source))
    if use_registry:
        candidates.extend(registry_app_paths(("JDownloader2.exe",)))
    return find_existing_file(candidates)


def folderwatch_dir(executable: str | os.PathLike[str]) -> Path:
    """Return the default FolderWatch folder next to JDownloader2.exe."""
    return Path(executable).resolve().parent / "folderwatch"


def build_jdownloader_cli_command(
    executable: str | os.PathLike[str], url: str
) -> list[str]:
    checked = validate_download_url(url)
    return [str(executable), "-a", checked]


def build_crawljob_text(
    task: DownloadTask,
    *,
    filename: str | None = None,
    auto_start: bool = True,
    comment: str = "URL Resolver",
) -> str:
    """Build the documented single-crawljob text format."""
    checked_url = validate_download_url(task.url)
    directory = Path(task.download_dir).expanduser().resolve()
    chosen_name = sanitize_filename(filename) if filename else None
    safe_comment = "".join(
        ch for ch in str(comment or "") if ord(ch) >= 32 and ord(ch) != 127 and ch not in "\r\n"
    )[:80]
    lines = [
        "enabled=TRUE",
        f"text={checked_url}",
        f"comment={safe_comment}",
        "packageName=URL Resolver",
        f"downloadFolder={directory}",
        f"chunks={task.connections}",
        "overwritePackagizerEnabled=true",
        "extractAfterDownload=FALSE",
    ]
    if chosen_name:
        lines.append(f"filename={chosen_name}")
    lines.extend(
        [
            "autoConfirm=TRUE",
            f"autoStart={'TRUE' if auto_start else 'FALSE'}",
            f"forcedStart={'TRUE' if auto_start else 'FALSE'}",
        ]
    )
    return "\n".join(lines) + "\n"


def write_crawljob(folderwatch: Path, content: str) -> Path:
    """Atomically place one .crawljob file in a watched folder."""
    try:
        folderwatch.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ManagerError(
            "The JDownloader 2 FolderWatch folder could not be created.",
            code="bad_directory",
        ) from exc
    if not folderwatch.is_dir():
        raise ManagerError(
            "The JDownloader 2 FolderWatch folder is not a directory.",
            code="bad_directory",
        )
    stem = f"ulr_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    target = folderwatch / f"{stem}.crawljob"
    temporary = folderwatch / f".{stem}.tmp"
    try:
        temporary.write_text(content, encoding="utf-8", newline="\n")
        os.replace(temporary, target)
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise ManagerError(
            "The JDownloader 2 crawljob file could not be written to the FolderWatch folder.",
            hint="Check that JDownloader's FolderWatch folder is writable.",
            code="crawljob_write_failed",
        ) from exc
    return target


class _JDownloaderDriver(BenchmarkDriver):
    supports_resume = False
    needs_process_exit = False

    def __init__(
        self,
        folderwatch: Path,
        task: DownloadTask,
        output_path: Path,
    ):
        super().__init__(output_path)
        self.folderwatch = folderwatch
        self.task = task
        self._crawljob: Path | None = None
        self.add_note(
            "JDownloader 2 processes the .crawljob through its FolderWatch add-on; "
            "the add-on checks the folder about once per second."
        )
        if task.headers:
            self.add_note("HTTP headers are not passed to JDownloader 2.")

    def start(self) -> None:
        directory = ensure_directory(self.task.download_dir)
        content = build_crawljob_text(
            self.task,
            filename=self.output_path.name,
            auto_start=True,
            comment="URL Resolver benchmark",
        )
        # Keep the task's download directory in the crawljob, created above.
        _ = directory
        self._crawljob = write_crawljob(self.folderwatch, content)

    def poll(self) -> tuple[str, str | None]:
        return "running", None

    def cancel(self) -> None:
        crawljob = self._crawljob
        if crawljob is None:
            return
        try:
            if crawljob.exists():
                crawljob.unlink()
                self.add_note(
                    "The queued .crawljob file was removed before JDownloader picked it up."
                )
                self._crawljob = None
                return
        except OSError:
            pass
        self.add_note(
            "JDownloader 2 owns the download after FolderWatch picks it up. Remove the "
            "benchmark download in JDownloader if it continues; the app does not close it."
        )

    def close(self) -> None:
        return


class JDownloaderManager(DownloadManager):
    id = "jdownloader"
    name = "JDownloader 2"
    capabilities = ManagerCapabilities.for_manager(
        "jdownloader",
        headers=False,
        download_dir=True,
        connections=True,
        resume=False,
        note=(
            "Handoff uses a .crawljob file when <JD home>\\folderwatch exists "
            "(FolderWatch add-on); otherwise JDownloader2.exe -a adds the link to "
            "the LinkGrabber for confirmation. FolderWatch must be enabled in "
            "JDownloader and JDownloader restarted once before the folder appears. "
            "Benchmarking needs FolderWatch, and resume tests are skipped."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_jdownloader_executable(env=env, use_registry=use_registry)

    def preflight_benchmark(
        self,
        executable: Path,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        folderwatch = folderwatch_dir(executable)
        if not folderwatch.is_dir():
            raise ManagerError(
                "JDownloader 2 benchmarking needs its FolderWatch add-on and watched folder.",
                hint=(
                    "In JDownloader, open Settings > Extensions and enable Folder Watch, "
                    "then restart JDownloader once so it creates the folderwatch folder. "
                    f"Then try again. Expected folder: {folderwatch}"
                ),
                code="jdownloader_folderwatch_missing",
            )

    def benchmark_setup_note(self, executable: Path | None) -> str:
        if executable is None or folderwatch_dir(executable).is_dir():
            return ""
        return (
            "Needs setup for benchmarking · FolderWatch folder not found next to "
            "JDownloader2.exe. Enable Folder Watch in JDownloader, restart JDownloader "
            "once, then Refresh detection."
        )

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        notes: list[str] = []
        if task.headers:
            notes.append("JDownloader's FolderWatch and -a interfaces do not accept HTTP headers; they were not passed.")
        folderwatch = folderwatch_dir(executable)
        if folderwatch.is_dir():
            directory = ensure_directory(task.download_dir)
            _ = directory
            content = build_crawljob_text(
                task, filename=task.filename, auto_start=True, comment="URL Resolver handoff"
            )
            crawljob = write_crawljob(folderwatch, content)
            destination = Path(task.download_dir).expanduser().resolve() / task.filename if task.filename else Path(task.download_dir).expanduser().resolve()
            notes.insert(
                0,
                "Folder, filename and chunk limit are in the crawljob. JDownloader 2 must be "
                "running with FolderWatch enabled for it to start automatically.",
            )
            return HandoffResult(
                manager_id=self.id,
                manager_name=self.name,
                mode="FolderWatch (.crawljob)",
                destination=destination,
                message=(
                    f"Placed “{crawljob.name}” in JDownloader 2's FolderWatch folder. "
                    "It should start automatically."
                ),
                notes=tuple(notes),
            )

        command = build_jdownloader_cli_command(executable, task.url)
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=manager_environment(env),
                close_fds=True,
                creationflags=_creationflags_no_window(),
            )
        except OSError as exc:
            raise ManagerError(
                "JDownloader 2 could not be started.",
                hint="Check the JDownloader2.exe path, or use Copy URL and add the link in JDownloader.",
                code="launch_failed",
            ) from exc
        notes.insert(
            0,
            "The folderwatch folder was not found, so the link was sent with the documented "
            "-a startup command to the LinkGrabber. Confirm and start it in JDownloader. "
            "Folder, filename and chunk settings were not applied. To track downloads "
            "automatically, enable the Folder Watch add-on in JDownloader, restart "
            "JDownloader once, then Refresh detection.",
        )
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="LinkGrabber (-a)",
            destination=None,
            message="The link was sent to JDownloader 2's LinkGrabber.",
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
            raise ManagerError("JDownloader benchmarking needs a test filename.", code="bad_filename")
        self.preflight_benchmark(executable, env=env)
        return _JDownloaderDriver(folderwatch_dir(executable), task, output_path)
