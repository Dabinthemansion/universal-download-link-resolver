"""Contract tests for the shared download-manager rules table."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from vikingfile_resolver.benchmark_store import BenchmarkStore
from vikingfile_resolver.download_managers import (
    ManagerCapabilities,
    ManagerError,
    get_manager,
    handoff_manager_ids,
    manager_ids,
    managers,
)
from vikingfile_resolver.download_managers.rules import (
    MANAGER_RULES,
    ManagerRules,
    default_handoff_manager,
    manager_can_benchmark,
    manager_can_handoff,
    manager_cleans_partials,
    manager_ids_for_benchmark,
    manager_ids_for_handoff,
    manager_ids_for_queue,
    manager_ids_for_speed_limit,
    manager_ids_in_rule_order,
    manager_is_untracked_handoff,
    manager_keeps_output_reserved,
    manager_planned_path_note,
    manager_queue_pause_keeps_task,
    manager_rules,
    manager_supports_queue_pause,
    manager_supports_speed_limit,
    manager_tracks_output,
    validate_manager_rules,
)
from vikingfile_resolver.queue_drivers import HandoffQueueDriver, create_queue_driver
from vikingfile_resolver.queue_engine import DownloadQueue
from vikingfile_resolver.queue_models import MANAGER_ORDER
from vikingfile_resolver.queue_rows import QueuePanelRowsMixin


class ManagerRulesContractTests(unittest.TestCase):
    def test_rule_table_covers_every_registered_manager_in_order(self) -> None:
        self.assertEqual(manager_ids_in_rule_order(), manager_ids())
        self.assertEqual(tuple(manager.id for manager in managers()), manager_ids())
        self.assertEqual(manager_ids_for_handoff(), handoff_manager_ids())
        self.assertEqual(manager_ids_for_queue(), MANAGER_ORDER)
        self.assertEqual(
            manager_ids_for_queue(),
            tuple(mid for mid in manager_ids() if manager_can_handoff(mid)),
        )
        for manager_id in manager_ids():
            rule = manager_rules(manager_id)
            caps = get_manager(manager_id).capabilities
            self.assertEqual(caps.handoff, rule.handoff, manager_id)
            self.assertEqual(caps.benchmark, rule.benchmark, manager_id)
            self.assertEqual(caps.queue_pause, rule.queue_pause, manager_id)
            self.assertEqual(caps.speed_limit, rule.speed_limit, manager_id)
            self.assertEqual(caps.untracked_handoff, rule.untracked_handoff, manager_id)
            self.assertEqual(caps.queue_external, rule.queue_external, manager_id)

    def test_missing_rule_entry_cannot_build_new_manager_capabilities(self) -> None:
        with self.assertRaises(ManagerError) as caught:
            manager_rules("new-manager")
        self.assertEqual(caught.exception.code, "unknown_manager")
        with self.assertRaises(ManagerError):
            ManagerCapabilities.for_manager("new-manager")
        self.assertFalse(manager_can_handoff("new-manager"))
        self.assertFalse(manager_can_benchmark("new-manager"))
        self.assertFalse(manager_supports_queue_pause("new-manager"))
        self.assertFalse(manager_supports_speed_limit("new-manager"))

    def test_rule_groups_match_expected_managers(self) -> None:
        all_ids = manager_ids()
        self.assertEqual(
            [mid for mid in all_ids if manager_supports_queue_pause(mid)],
            ["aria2", "motrix", "aria2next"],
        )
        self.assertEqual(
            [mid for mid in all_ids if manager_queue_pause_keeps_task(mid)],
            ["motrix"],
        )
        self.assertEqual(manager_ids_for_speed_limit(), ("aria2", "aria2next"))
        self.assertEqual(
            manager_ids_for_benchmark(),
            ("idm", "aria2", "jdownloader", "motrix", "gopeed", "xdm", "aria2next"),
        )
        self.assertEqual(
            manager_ids_for_handoff(),
            tuple(mid for mid in all_ids if mid != "downthemall"),
        )
        self.assertEqual(default_handoff_manager(), "fdm")
        self.assertEqual(
            [mid for mid in all_ids if manager_rules(mid).untracked_handoff],
            [
                "fdm",
                "rayburst",
                "abdm",
                "gopeed",
                "brisk",
                "plexo",
                "varia",
                "surge",
                "cyberdrop",
            ],
        )
        self.assertEqual(
            [mid for mid in all_ids if manager_keeps_output_reserved(mid)],
            [
                "fdm",
                "idm",
                "jdownloader",
                "rayburst",
                "abdm",
                "gopeed",
                "brisk",
                "plexo",
                "varia",
                "surge",
                "cyberdrop",
            ],
        )
        self.assertEqual(
            [mid for mid in all_ids if manager_cleans_partials(mid)],
            ["aria2", "motrix", "xdm", "aria2next"],
        )
        self.assertEqual(
            manager_planned_path_note("fdm"),
            "Free Download Manager chooses its own folder and filename; "
            "the shown path is a plan only.",
        )
        for manager_id in all_ids:
            if manager_id != "fdm":
                self.assertEqual(manager_planned_path_note(manager_id), "")

    def test_jdownloader_tracking_uses_the_shared_folderwatch_rule(self) -> None:
        with tempfile.TemporaryDirectory(prefix="vfr-rules-") as temp:
            root = Path(temp)
            executable = root / "JDownloader2.exe"
            executable.write_bytes(b"MZ")
            self.assertTrue(manager_is_untracked_handoff("jdownloader", executable=executable))
            self.assertTrue(manager_keeps_output_reserved("jdownloader"))
            self.assertFalse(manager_cleans_partials("jdownloader"))
            (root / "folderwatch").mkdir()
            self.assertTrue(manager_tracks_output("jdownloader", executable=executable))
            self.assertFalse(manager_is_untracked_handoff("jdownloader", executable=executable))

    def test_every_queue_manager_driver_uses_rule_flags(self) -> None:
        with tempfile.TemporaryDirectory(prefix="vfr-rules-") as temp:
            root = Path(temp)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            executable = bin_dir / "tool.exe"
            executable.write_bytes(b"MZ")
            download_dir = root / "downloads"
            download_dir.mkdir()
            output_path = download_dir / "file.bin"
            for manager_id in manager_ids_for_queue():
                with self.subTest(manager_id=manager_id):
                    driver = create_queue_driver(
                        manager_id,
                        executable=executable,
                        url="https://example.test/file.bin",
                        output_path=output_path,
                        download_dir=download_dir,
                        filename="file.bin",
                        connections=4,
                        env={},
                        use_registry=False,
                    )
                    self.assertEqual(
                        driver.untracked,
                        manager_is_untracked_handoff(
                            manager_id, executable=executable
                        ),
                    )
                    self.assertEqual(
                        driver.supports_pause,
                        manager_supports_queue_pause(manager_id),
                    )
                    self.assertEqual(
                        driver.cleanup_on_cancel,
                        manager_cleans_partials(manager_id),
                    )
                    if manager_rules(manager_id).queue_driver == "handoff":
                        self.assertIsInstance(driver, HandoffQueueDriver)
                        self.assertTrue(manager_rules(manager_id).untracked_handoff)
                        self.assertFalse(manager_supports_queue_pause(manager_id))
                    if manager_supports_queue_pause(manager_id):
                        self.assertTrue(callable(getattr(driver, "pause", None)))
            with self.assertRaises(ManagerError) as caught:
                create_queue_driver(
                    "downthemall",
                    executable=executable,
                    url="https://example.test/file.bin",
                    output_path=output_path,
                    download_dir=download_dir,
                    filename="file.bin",
                    connections=4,
                    env={},
                    use_registry=False,
                )
            self.assertEqual(caught.exception.code, "manager_unavailable")
            # With FolderWatch, JDownloader becomes tracked by the same rule.
            (bin_dir / "folderwatch").mkdir()
            jd_driver = create_queue_driver(
                "jdownloader",
                executable=executable,
                url="https://example.test/file.bin",
                output_path=output_path,
                download_dir=download_dir,
                filename="file.bin",
                connections=4,
                env={},
                use_registry=False,
            )
            self.assertFalse(jd_driver.untracked)
            self.assertTrue(jd_driver.tracks_progress)
            self.assertTrue(jd_driver.tracks_completion)

    def test_invalid_rule_combinations_are_rejected(self) -> None:
        base = dict(
            handoff=True,
            benchmark=False,
            queue_pause=False,
            speed_limit=False,
            untracked_handoff=False,
            queue_external=False,
            queue_driver="aria2",
        )
        bad_rules = {
            "pause-xdm": dict(base, queue_driver="xdm", queue_pause=True),
            "speed-xdm": dict(base, queue_driver="xdm", speed_limit=True),
            "bad-external": dict(base, queue_driver="handoff", untracked_handoff=True),
            "copy-with-driver": dict(base, handoff=False, queue_driver="aria2"),
            "folderwatch-aria": dict(base, folderwatch_tracking=True),
            "keeps-task-no-pause": dict(base, queue_pause_keeps_task=True),
            "unknown-driver": dict(base, queue_driver="new-kind"),
        }
        for name, values in bad_rules.items():
            with self.subTest(name=name):
                with mock.patch.dict(MANAGER_RULES, {"probe": ManagerRules(**values)}):
                    with self.assertRaises(ManagerError) as caught:
                        validate_manager_rules("probe")
                    self.assertEqual(caught.exception.code, "invalid_manager_rules")
                    with self.assertRaises(ManagerError):
                        ManagerCapabilities.for_manager("probe")
        with tempfile.TemporaryDirectory(prefix="vfr-rules-") as temp:
            root = Path(temp)
            executable = root / "tool.exe"
            executable.write_bytes(b"MZ")
            downloads = root / "downloads"
            downloads.mkdir()
            invalid = ManagerRules(
                **dict(base, queue_driver="xdm", queue_pause=True)
            )
            with mock.patch.dict(MANAGER_RULES, {"probe": invalid}):
                with self.assertRaises(ManagerError) as caught:
                    create_queue_driver(
                        "probe",
                        executable=executable,
                        url="https://example.test/file.bin",
                        output_path=downloads / "file.bin",
                        download_dir=downloads,
                        filename="file.bin",
                        connections=4,
                        env={},
                        use_registry=False,
                    )
                self.assertEqual(caught.exception.code, "invalid_manager_rules")

    def test_hypothetical_new_manager_follows_rules_end_to_end(self) -> None:
        probe = ManagerRules(
            handoff=True,
            benchmark=True,
            queue_pause=True,
            speed_limit=True,
            untracked_handoff=False,
            queue_external=False,
            queue_driver="aria2",
        )
        with tempfile.TemporaryDirectory(prefix="vfr-rules-") as temp, mock.patch.dict(
            MANAGER_RULES, {"probe": probe}
        ):
            root = Path(temp)
            executable = root / "tool.exe"
            executable.write_bytes(b"MZ")
            downloads = root / "downloads"
            downloads.mkdir()
            caps = ManagerCapabilities.for_manager("probe")
            self.assertTrue(caps.handoff and caps.benchmark and caps.queue_pause)
            self.assertTrue(caps.speed_limit)
            self.assertFalse(caps.untracked_handoff or caps.queue_external)
            self.assertIn("probe", manager_ids_for_handoff())
            self.assertIn("probe", manager_ids_for_queue())
            self.assertIn("probe", manager_ids_for_benchmark())
            self.assertEqual(manager_ids_for_speed_limit()[-1], "probe")
            driver = create_queue_driver(
                "probe",
                executable=executable,
                url="https://example.test/file.bin",
                output_path=downloads / "file.bin",
                download_dir=downloads,
                filename="file.bin",
                connections=4,
                env={},
                use_registry=False,
            )
            self.assertEqual(driver.manager_id, "probe")
            self.assertTrue(driver.supports_pause)
            self.assertTrue(driver.cleanup_on_cancel)
            self.assertTrue(driver.tracks_progress and driver.tracks_completion)
            self.assertFalse(driver.untracked)
            self.assertTrue(DownloadQueue._manager_supports_speed_limit("probe"))
            host = QueuePanelRowsMixin.__new__(QueuePanelRowsMixin)
            labels = [
                text
                for text, _command, _primary, _tone in host._action_buttons_for(
                    SimpleNamespace(
                        id="probe-1",
                        status="Downloading",
                        manager_id="probe",
                        tracking=True,
                    )  # type: ignore[arg-type]
                )
            ]
            self.assertIn("Pause", labels)
            store = BenchmarkStore(root / "benchmarks")
            saved = store.save_settings(
                {
                    "manager_paths": {"probe": "C:/fake/probe.exe"},
                    "handoff_manager": "probe",
                    "benchmark_managers": ["probe"],
                }
            )
            self.assertEqual(saved["handoff_manager"], "probe")
            self.assertEqual(saved["benchmark_managers"], ["probe"])
            self.assertEqual(saved["manager_paths"], {"probe": "C:/fake/probe.exe"})

    def test_queue_row_actions_follow_shared_pause_rule(self) -> None:
        class Host(QueuePanelRowsMixin):
            def _run_action(self, result: object) -> None:
                return None

        host = Host()
        for manager_id in manager_ids_for_queue():
            for tracking in (True, False):
                with self.subTest(manager_id=manager_id, tracking=tracking):
                    item = SimpleNamespace(
                        id="item-1",
                        status="Downloading",
                        manager_id=manager_id,
                        tracking=tracking,
                    )
                    labels = [
                        text
                        for text, _command, _primary, _tone in host._action_buttons_for(item)  # type: ignore[arg-type]
                    ]
                    expected: list[str] = []
                    if tracking and manager_supports_queue_pause(manager_id):
                        expected.append("Pause")
                    if not tracking:
                        expected.append("Mark done")
                    expected.extend(["Cancel", "Remove"])
                    self.assertEqual(labels, expected)

    def test_worker_speed_limit_check_follows_shared_rule(self) -> None:
        for manager_id in manager_ids():
            with self.subTest(manager_id=manager_id):
                self.assertEqual(
                    DownloadQueue._manager_supports_speed_limit(manager_id),
                    manager_supports_speed_limit(manager_id),
                )
        self.assertFalse(DownloadQueue._manager_supports_speed_limit("new-manager"))

    def test_benchmark_store_settings_follow_shared_rules(self) -> None:
        with tempfile.TemporaryDirectory(prefix="vfr-rules-") as temp:
            store = BenchmarkStore(Path(temp) / "benchmarks")
            all_ids = list(manager_ids())
            saved = store.save_settings(
                {
                    "manager_paths": {
                        manager_id: f"C:/fake/{manager_id}.exe" for manager_id in all_ids
                    },
                    "handoff_manager": "downthemall",
                    "benchmark_managers": all_ids,
                }
            )
            self.assertEqual(saved["handoff_manager"], default_handoff_manager())
            self.assertEqual(
                saved["benchmark_managers"], list(manager_ids_for_benchmark())
            )
            self.assertEqual(
                set(saved["manager_paths"]), set(manager_ids_for_handoff())
            )
            chosen = store.save_settings({"handoff_manager": "gopeed"})
            self.assertEqual(chosen["handoff_manager"], "gopeed")


if __name__ == "__main__":
    unittest.main()
