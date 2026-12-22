"""Free Download Manager adapter.

FDM's documented command line only takes a URL for adding a download. The app
keeps that verified handoff and does not claim an unattended benchmark that FDM
does not support.
"""

from __future__ import annotations

from pathlib import Path
from typing import Mapping

from ..fdm import FdmError, find_fdm_executable, open_in_fdm
from .base import (
    BenchmarkDriver,
    DownloadManager,
    DownloadTask,
    HandoffResult,
    ManagerCapabilities,
    ManagerError,
    manager_environment,
)

_BENCHMARK_REASON = (
    "FDM's documented command line accepts a URL only. It has no supported option "
    "for a test folder, filename, HTTP headers, connection limit, or unattended "
    "control, so this app cannot benchmark it fairly."
)


class FdmManager(DownloadManager):
    id = "fdm"
    name = "Free Download Manager"
    capabilities = ManagerCapabilities(
        handoff=True,
        headers=False,
        download_dir=False,
        connections=False,
        benchmark=False,
        resume=False,
        note=(
            "Handoff works with the final URL only. FDM has no documented CLI "
            "options for folder, headers, connection limits, or unattended "
            "benchmarking. FDM does not report completion; confirm the file in FDM."
        ),
    )

    def detect(
        self,
        *,
        env: Mapping[str, str] | None = None,
        use_registry: bool = True,
    ) -> Path | None:
        return find_fdm_executable(env=env, use_registry=use_registry)

    def preflight_benchmark(
        self,
        executable: Path,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        raise ManagerError(
            _BENCHMARK_REASON,
            hint=(
                "Use Send resolved link for FDM. To run measured benchmarks, select "
                "aria2, IDM, Motrix or a JDownloader 2 setup with FolderWatch."
            ),
            code="benchmark_unsupported",
        )

    def send(
        self,
        task: DownloadTask,
        *,
        executable: Path,
        env: Mapping[str, str] | None = None,
    ) -> HandoffResult:
        notes: list[str] = [
            "FDM chooses the download folder and connection settings; the app sends only the final URL.",
            "FDM does not report completion or progress. Confirm the finished file in FDM; in the queue, select Mark done when it is complete.",
        ]
        if task.filename:
            notes.append("FDM chooses the filename; the app sends only the final URL.")
        if any(key.lower() == "referer" for key, _value in task.headers):
            notes.append("FDM does not receive HTTP headers from this app.")
        try:
            used = open_in_fdm(
                task.url,
                executable=executable,
                env=manager_environment(env),
                use_registry=False,
            )
        except FdmError as exc:
            raise ManagerError(exc.message, hint=exc.hint, code="fdm_error") from exc
        return HandoffResult(
            manager_id=self.id,
            manager_name=self.name,
            mode="URL handoff",
            destination=None,
            message=(
                "FDM should now show its add-download window"
                f" for “{task.filename or 'the file'}”."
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
            _BENCHMARK_REASON,
            hint="FDM is available for URL handoff only.",
            code="benchmark_unsupported",
        )
