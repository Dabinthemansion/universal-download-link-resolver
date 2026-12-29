"""Tests for evidence-based automatic download-manager routing."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from vikingfile_resolver.benchmark import (
    MIB,
    BenchmarkSession,
    FullTrialResult,
    ManagerBenchmarkResult,
)
from vikingfile_resolver.download_managers import ManagerCapabilities, ManagerInfo
from vikingfile_resolver.models import ContentKind, ResolveResult, ResolveState
from vikingfile_resolver.queue_engine import DownloadQueue
from vikingfile_resolver.queue_models import (
    AUTO_MANAGER,
    HistoryEntry,
    QueueItem,
    QueueSettings,
    format_size,
)
from vikingfile_resolver.queue_store import QueueStore
from vikingfile_resolver.routing import (
    MIN_BENCHMARK_RUNS,
    MIN_PROVIDER_RESULTS,
    MIN_REAL_SPEED_RUNS,
    recommend_manager,
)

NAMES = {
    "fdm": "Free Download Manager",
    "idm": "Internet Download Manager",
    "aria2": "aria2c",
    "jdownloader": "JDownloader 2",
    "motrix": "Motrix",
}


def _info(
    manager_id: str,
    *,
    ready: bool = True,
    resume: bool = True,
    live_verified: bool = True,
    benchmark: bool = True,
) -> ManagerInfo:
    executable = Path(f"C:/fake/{manager_id}.exe") if ready else None
    return ManagerInfo(
        id=manager_id,
        name=NAMES.get(manager_id, manager_id),
        capabilities=ManagerCapabilities(
            handoff=True,
            benchmark=benchmark,
            resume=resume,
            live_verified=live_verified,
        ),
        detected_path=executable,
        executable=executable,
        source="detected" if ready else "missing",
        installed=ready,
        ready=ready,
        message="Ready." if ready else "Not found.",
        note="",
    )


def _trial(repeat: int, speed: float) -> FullTrialResult:
    elapsed = 2.0
    return FullTrialResult(
        repeat=repeat,
        status="completed",
        elapsed_seconds=elapsed,
        downloaded_bytes=int(speed * MIB * elapsed),
        average_speed_mib_s=speed,
        peak_speed_mib_s=speed + 1.0,
        verified=True,
    )


def _session(session_id: str, speeds: dict[str, list[float]]) -> BenchmarkSession:
    managers = [
        ManagerBenchmarkResult(
            manager_id=manager_id,
            manager_name=NAMES[manager_id],
            trials=[_trial(index + 1, speed) for index, speed in enumerate(values)],
        )
        for manager_id, values in speeds.items()
    ]
    return BenchmarkSession(
        session_id=session_id,
        started_at="2026-01-01T10:00:00",
        test_size_bytes=16 * MIB,
        repeats=max(len(values) for values in speeds.values()),
        connections=4,
        managers=managers,
    )


def _entry(
    entry_id: str,
    manager_id: str,
    *,
    provider: str = "VikingFile",
    host: str = "vikingfile.com",
    status: str = "Completed",
    average: float | None = 4.0,
    duration: float | None = 10.0,
) -> HistoryEntry:
    return HistoryEntry(
        id=entry_id,
        item_id=f"item-{entry_id}",
        name=f"file-{entry_id}.bin",
        filename=f"file-{entry_id}.bin",
        provider=provider,
        host=host,
        manager_id=manager_id,
        size_bytes=10 * MIB,
        status=status,
        duration_seconds=duration,
        average_speed_mib_s=average,
    )


def _item(manager_id: str, status: str = "Waiting") -> QueueItem:
    return QueueItem(
        id=f"item-{manager_id}-{status}",
        name="file",
        filename="file.bin",
        original_url="https://host.test/file",
        manager_id=manager_id,
        status=status,
    )


class RoutingRecommendationTests(unittest.TestCase):
    def test_no_ready_manager_returns_no_choice(self) -> None:
        result = recommend_manager(
            provider="VikingFile",
            manager_infos=[_info("aria2", ready=False), _info("motrix", ready=False)],
        )
        self.assertIsNone(result.manager_id)
        self.assertEqual(result.candidates, ())
        self.assertIn("No ready download manager", result.reason)
        self.assertEqual(len(result.unavailable), 2)

    def test_only_ready_manager_is_selected(self) -> None:
        result = recommend_manager(
            manager_infos=[_info("aria2", ready=False), _info("motrix", ready=True)],
        )
        self.assertEqual(result.manager_id, "motrix")
        self.assertEqual(result.manager_name, "Motrix")
        self.assertIn("speed not compared across managers yet", result.reason)

    def test_workload_spreads_downloads_between_equal_managers(self) -> None:
        infos = [_info("aria2"), _info("motrix")]
        sessions = [_session("s1", {"aria2": [5.0, 5.0], "motrix": [5.0, 5.0]})]
        first = recommend_manager(manager_infos=infos, sessions=sessions)
        self.assertEqual(first.manager_id, "aria2")
        second = recommend_manager(
            manager_infos=infos,
            sessions=sessions,
            queue_items=[_item("aria2")],
        )
        self.assertEqual(second.manager_id, "motrix")
        self.assertEqual(second.candidate_map["aria2"].workload, 1)
        self.assertEqual(second.candidate_map["motrix"].workload, 0)

    def test_finished_items_do_not_count_as_workload(self) -> None:
        infos = [_info("aria2"), _info("motrix")]
        sessions = [_session("s1", {"aria2": [5.0, 5.0], "motrix": [5.0, 5.0]})]
        result = recommend_manager(
            manager_infos=infos,
            sessions=sessions,
            queue_items=[
                _item("aria2", "Completed"),
                _item("aria2", "Failed"),
                _item("aria2", "Cancelled"),
            ],
        )
        self.assertEqual(result.manager_id, "aria2")
        self.assertEqual(result.candidate_map["aria2"].workload, 0)

    def test_one_valid_benchmark_run_does_not_set_speed(self) -> None:
        infos = [_info("aria2"), _info("motrix")]
        sessions = [_session("s1", {"aria2": [12.0], "motrix": [2.0]})]
        result = recommend_manager(manager_infos=infos, sessions=sessions)
        self.assertFalse(result.speed_comparison_ready)
        for candidate in result.candidates:
            self.assertEqual(candidate.benchmark_runs, 1)
            self.assertIsNone(candidate.benchmark_average_speed_mib_s)
            self.assertIsNone(candidate.speed_mib_s)
            self.assertIn("cannot compare speed", " ".join(candidate.reasons))
        self.assertNotIn("MiB/s benchmark", result.reason)
        self.assertEqual(result.manager_id, "aria2")

    def test_two_valid_runs_enable_benchmark_comparison(self) -> None:
        infos = [_info("aria2"), _info("motrix")]
        sessions = [
            _session("s1", {"aria2": [5.0, 5.0], "motrix": [8.0, 8.0]}),
        ]
        result = recommend_manager(
            manager_infos=infos,
            sessions=sessions,
            preference="speed",
        )
        self.assertTrue(result.speed_comparison_ready)
        self.assertEqual(result.speed_source, "benchmark")
        self.assertEqual(result.manager_id, "motrix")
        self.assertEqual(result.candidate_map["aria2"].benchmark_runs, MIN_BENCHMARK_RUNS)
        self.assertEqual(result.candidate_map["aria2"].benchmark_average_speed_mib_s, 5.0)
        self.assertEqual(result.candidate_map["motrix"].speed_mib_s, 8.0)
        self.assertIn("benchmark average", result.reason)

    def test_resume_preference_can_override_a_faster_manager(self) -> None:
        infos = [_info("aria2", resume=True), _info("motrix", resume=False)]
        sessions = [_session("s1", {"aria2": [5.0, 5.0], "motrix": [10.0, 10.0]})]
        balanced = recommend_manager(manager_infos=infos, sessions=sessions, preference="balanced")
        speed = recommend_manager(manager_infos=infos, sessions=sessions, preference="speed")
        resume = recommend_manager(manager_infos=infos, sessions=sessions, preference="resume")
        self.assertEqual(balanced.manager_id, "motrix")
        self.assertEqual(speed.manager_id, "motrix")
        self.assertEqual(resume.manager_id, "aria2")
        self.assertTrue(resume.candidate_map["aria2"].resume_supported)
        self.assertFalse(resume.candidate_map["motrix"].resume_supported)
        self.assertIn("resume supported", resume.reason)

    def test_unknown_preference_falls_back_to_balanced(self) -> None:
        result = recommend_manager(manager_infos=[_info("aria2")], preference="weird")
        self.assertEqual(result.preference, "balanced")
        self.assertEqual(result.manager_id, "aria2")

    def test_provider_history_drives_compatibility_only_with_enough_results(self) -> None:
        infos = [_info("aria2"), _info("motrix")]
        history = [
            _entry("a1", "aria2"),
            _entry("a2", "aria2"),
            _entry("m1", "motrix", status="Failed", average=None),
            _entry("m2", "motrix", status="Failed", average=None),
            _entry("x1", "motrix", provider="Pixeldrain", host="pixeldrain.com", status="Failed"),
        ]
        result = recommend_manager(
            provider="VikingFile",
            host="vikingfile.com",
            manager_infos=infos,
            history=history,
        )
        self.assertEqual(result.manager_id, "aria2")
        aria = result.candidate_map["aria2"]
        motrix = result.candidate_map["motrix"]
        self.assertEqual((aria.provider_completed, aria.provider_failed), (2, 0))
        self.assertEqual((motrix.provider_completed, motrix.provider_failed), (0, 2))
        self.assertGreater(aria.score, motrix.score)
        self.assertIn("VikingFile: 2 completed, 0 failed", aria.reasons)

    def test_single_provider_result_is_reported_but_not_scored(self) -> None:
        infos = [_info("aria2", resume=False), _info("motrix", resume=False)]
        history = [_entry("a1", "aria2")]
        base = recommend_manager(manager_infos=infos)
        with_history = recommend_manager(
            provider="VikingFile",
            manager_infos=infos,
            history=history,
        )
        self.assertEqual(MIN_PROVIDER_RESULTS, 2)
        self.assertEqual(
            base.candidate_map["aria2"].score,
            with_history.candidate_map["aria2"].score,
        )
        self.assertEqual(with_history.candidate_map["aria2"].provider_completed, 1)
        self.assertIn("VikingFile: 1 completed, 0 failed", with_history.candidate_map["aria2"].reasons)

    def test_history_matches_host_when_provider_label_is_generic(self) -> None:
        infos = [_info("aria2", resume=False), _info("motrix", resume=False)]
        history = [
            _entry("a1", "aria2", provider="Other sites", host="cdn.test"),
            _entry("a2", "aria2", provider="Other sites", host="cdn.test"),
            _entry("m1", "motrix", provider="Other sites", host="cdn.test", status="Failed"),
            _entry("m2", "motrix", provider="Other sites", host="cdn.test", status="Failed"),
        ]
        result = recommend_manager(host="cdn.test", manager_infos=infos, history=history)
        self.assertEqual(result.manager_id, "aria2")
        self.assertEqual(result.provider_label, "cdn.test")
        self.assertEqual(result.candidate_map["aria2"].provider_completed, 2)

    def test_recorded_real_speed_needs_two_samples(self) -> None:
        infos = [_info("aria2", resume=False), _info("motrix", resume=False)]
        one_each = [
            _entry("a1", "aria2", average=2.0),
            _entry("m1", "motrix", average=9.0),
        ]
        insufficient = recommend_manager(
            provider="VikingFile",
            manager_infos=infos,
            history=one_each,
            preference="speed",
        )
        self.assertEqual(insufficient.speed_source, "")
        self.assertIsNone(insufficient.candidate_map["aria2"].speed_mib_s)
        self.assertIsNone(insufficient.candidate_map["motrix"].speed_mib_s)

        enough = one_each + [
            _entry("a2", "aria2", average=2.0, duration=30.0),
            _entry("m2", "motrix", average=9.0, duration=30.0),
        ]
        sufficient = recommend_manager(
            provider="VikingFile",
            manager_infos=infos,
            history=enough,
            preference="speed",
        )
        self.assertEqual(MIN_REAL_SPEED_RUNS, 2)
        self.assertEqual(sufficient.speed_source, "history")
        self.assertTrue(sufficient.speed_comparison_ready)
        self.assertEqual(sufficient.manager_id, "motrix")
        self.assertAlmostEqual(sufficient.candidate_map["aria2"].speed_mib_s or 0.0, 2.0)
        self.assertIn("recorded average", sufficient.reason)

    def test_untracked_and_untested_managers_rank_below_verified_ones(self) -> None:
        infos = [
            _info("fdm", resume=False),
            _info("idm", resume=False, live_verified=False),
            _info("aria2", resume=False),
        ]
        sessions = [_session("s1", {"fdm": [5.0, 5.0], "idm": [5.0, 5.0], "aria2": [5.0, 5.0]})]
        result = recommend_manager(manager_infos=infos, sessions=sessions)
        self.assertEqual(result.manager_id, "aria2")
        self.assertTrue(result.candidate_map["fdm"].untracked)
        self.assertIn("completion must be confirmed manually", result.candidate_map["fdm"].reasons)
        self.assertFalse(result.candidate_map["idm"].live_verified)
        self.assertIn("untested in this release", result.candidate_map["idm"].reasons)

    def test_untracked_manager_is_still_used_when_it_is_the_only_ready_one(self) -> None:
        result = recommend_manager(manager_infos=[_info("fdm", resume=False)])
        self.assertEqual(result.manager_id, "fdm")
        self.assertTrue(result.candidates[0].untracked)
        self.assertIn("completion must be confirmed manually", result.reason)

    def test_generic_provider_history_does_not_match_another_host(self) -> None:
        infos = [_info("aria2", resume=False), _info("motrix", resume=False)]
        history = [
            _entry("a1", "aria2", provider="Other site", host="a.test"),
            _entry("a2", "aria2", provider="Other site", host="a.test"),
        ]
        result = recommend_manager(
            provider="Other site",
            host="b.test",
            manager_infos=infos,
            history=history,
        )
        self.assertEqual(result.provider_label, "b.test")
        self.assertEqual(result.candidate_map["aria2"].provider_completed, 0)
        self.assertEqual(result.candidate_map["aria2"].provider_failed, 0)
        self.assertNotIn("completed", result.reason)

    def test_host_matching_normalizes_www_prefix_and_port(self) -> None:
        infos = [_info("aria2", resume=False), _info("motrix", resume=False)]
        history = [
            _entry("a1", "aria2", provider="Other site", host="www.cdn.test:8443"),
            _entry("a2", "aria2", provider="Other site", host="www.cdn.test:8443"),
        ]
        result = recommend_manager(
            provider="Other site",
            host="cdn.test",
            manager_infos=infos,
            history=history,
        )
        self.assertEqual(result.candidate_map["aria2"].provider_completed, 2)

    def test_single_measured_manager_does_not_get_a_speed_score(self) -> None:
        infos = [_info("aria2", resume=False), _info("motrix", resume=False)]
        sessions = [_session("s1", {"aria2": [10.0, 10.0]})]
        result = recommend_manager(
            manager_infos=infos,
            sessions=sessions,
            preference="speed",
        )
        self.assertFalse(result.speed_comparison_ready)
        self.assertEqual(result.speed_source, "")
        aria = result.candidate_map["aria2"]
        motrix = result.candidate_map["motrix"]
        self.assertEqual(aria.benchmark_runs, 2)
        self.assertIsNone(aria.speed_mib_s)
        self.assertEqual(aria.score, motrix.score)
        self.assertNotIn("MiB/s", result.reason)
        self.assertIn("speed not compared across managers yet", result.reason)

    def test_even_provider_history_is_neutral_at_fifty_percent(self) -> None:
        infos = [_info("aria2", resume=False), _info("motrix", resume=False)]
        history = [
            _entry("a1", "aria2", status="Completed"),
            _entry("a2", "aria2", status="Failed", average=None),
        ]
        result = recommend_manager(
            provider="VikingFile",
            manager_infos=infos,
            history=history,
        )
        aria = result.candidate_map["aria2"]
        motrix = result.candidate_map["motrix"]
        self.assertEqual((aria.provider_completed, aria.provider_failed), (1, 1))
        self.assertEqual(aria.score, motrix.score)

    def test_safety_warnings_are_not_truncated_from_the_reason(self) -> None:
        infos = [_info("idm", resume=False, live_verified=False)]
        sessions = [_session("s1", {"idm": [5.0, 5.0]})]
        history = [
            _entry("i1", "idm", average=4.0),
            _entry("i2", "idm", average=4.0),
        ]
        result = recommend_manager(
            provider="VikingFile",
            manager_infos=infos,
            sessions=sessions,
            history=history,
        )
        self.assertGreater(len(result.candidates[0].reasons), 5)
        self.assertEqual(result.manager_id, "idm")
        self.assertIn("untested in this release", result.reason)


class RoutingSettingsAndEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory(prefix="vfr-routing-")
        self.root = Path(self._temp.name)
        self._engines: list[DownloadQueue] = []

    def tearDown(self) -> None:
        for engine in self._engines:
            try:
                engine.shutdown(timeout=5)
            except Exception:
                pass
        self._temp.cleanup()

    def _store(self, name: str = "queue") -> QueueStore:
        return QueueStore(self.root / name)

    def test_settings_default_to_auto_and_validate_routing_preference(self) -> None:
        store = self._store("settings")
        defaults = store.load_settings()
        self.assertEqual(defaults.default_manager, AUTO_MANAGER)
        self.assertEqual(defaults.routing_preference, "balanced")
        saved = store.save_settings(
            {"default_manager": "auto", "routing_preference": "resume"}
        )
        self.assertEqual(saved.default_manager, "auto")
        self.assertEqual(saved.routing_preference, "resume")
        self.assertEqual(store.load_settings(), saved)
        bad = store.save_settings(
            {"default_manager": "bad", "routing_preference": "fastest"}
        )
        self.assertEqual(bad.default_manager, "auto")
        self.assertEqual(bad.routing_preference, "balanced")
        manual = store.save_settings(
            {"default_manager": "motrix", "routing_preference": "speed"}
        )
        self.assertEqual(manual.default_manager, "motrix")
        self.assertEqual(manual.routing_preference, "speed")

    def test_engine_auto_routes_batch_and_keeps_manual_override(self) -> None:
        infos = {manager_id: _info(manager_id) for manager_id in ("aria2", "motrix")}
        sessions = [_session("s1", {"aria2": [5.0, 5.0], "motrix": [8.0, 8.0]})]
        store = self._store("engine")
        engine = DownloadQueue(
            store,
            manager_info_factory=lambda manager_id: infos[manager_id],
            benchmark_history_provider=lambda: sessions,
            autostart=False,
        )
        self._engines.append(engine)
        added = engine.add_links(
            [
                "https://host.test/share/one",
                "https://host.test/share/two",
                "https://host.test/share/three",
            ]
        )
        self.assertEqual([item.manager_id for item in added], ["motrix", "aria2", "motrix"])
        for item in added:
            self.assertTrue(any(note.startswith("Auto routing selected") for note in item.notes))
        override = engine.add_links(
            ["https://host.test/share/four"], manager_id="aria2"
        )[0]
        self.assertEqual(override.manager_id, "aria2")
        self.assertFalse(any(note.startswith("Auto routing selected") for note in override.notes))

    def test_engine_auto_uses_provider_history_when_adding_resolved_link(self) -> None:
        infos = {manager_id: _info(manager_id) for manager_id in ("aria2", "motrix")}
        store = self._store("resolved")
        engine = DownloadQueue(
            store,
            manager_info_factory=lambda manager_id: infos[manager_id],
            benchmark_history_provider=lambda: [],
            autostart=False,
        )
        self._engines.append(engine)
        engine.history = [
            _entry("a1", "aria2"),
            _entry("a2", "aria2"),
            _entry("m1", "motrix", status="Failed", average=None),
            _entry("m2", "motrix", status="Failed", average=None),
        ]
        result = ResolveResult(
            input_url="https://vikingfile.com/f/abc",
            final_url="https://cdn.test/file.bin?token=abc",
            status=200,
            reason="OK",
            kind=ContentKind.FILE,
            state=ResolveState.READY,
            filename="file.bin",
            size_bytes=1024,
            size_display=format_size(1024),
            provider_name="VikingFile",
            host="vikingfile.com",
            message="Ready.",
        )
        item = engine.add_resolved(result)
        self.assertEqual(item.manager_id, "aria2")
        self.assertTrue(any("Auto routing selected aria2c" in note for note in item.notes))
        self.assertIsNone(engine.remove_item(item.id))
        manual = engine.add_resolved(result, manager_id="motrix")
        self.assertEqual(manual.manager_id, "motrix")
        self.assertFalse(any(note.startswith("Auto routing selected") for note in manual.notes))

    def test_engine_auto_falls_back_to_aria2_when_no_manager_is_ready(self) -> None:
        from vikingfile_resolver.queue_models import MANAGER_ORDER

        infos = {
            manager_id: _info(manager_id, ready=False)
            for manager_id in MANAGER_ORDER
        }
        store = self._store("none")
        engine = DownloadQueue(
            store,
            manager_info_factory=lambda manager_id: infos[manager_id],
            benchmark_history_provider=lambda: [],
            autostart=False,
        )
        self._engines.append(engine)
        item = engine.add_links(["https://host.test/share/one"])[0]
        self.assertEqual(item.manager_id, "aria2")
        self.assertTrue(any("no ready download manager" in note for note in item.notes))

    def test_validation_error_still_wins_before_routing(self) -> None:
        store = self._store("invalid")
        engine = DownloadQueue(
            store,
            manager_info_factory=lambda manager_id: _info(manager_id),
            benchmark_history_provider=lambda: [],
            autostart=False,
        )
        self._engines.append(engine)
        with self.assertRaises(Exception):
            engine.add_links("ftp://bad.test/file")
        self.assertEqual(engine.items, [])


if __name__ == "__main__":
    unittest.main()
