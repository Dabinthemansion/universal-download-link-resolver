"""Focused tests for the pure queue panel display data and view helpers."""

from __future__ import annotations

import unittest

from vikingfile_resolver.download_managers import manager_display_name
from vikingfile_resolver.queue_display import (
    AUTO_MANAGER_LABEL,
    CONNECTION_OPTIONS,
    FILTER_OPTIONS,
    HOST_OPTIONS,
    LABEL_TO_MANAGER,
    MANAGER_OPTION_LABELS,
    MANAGER_TO_LABEL,
    NOTIFICATION_PREFS,
    NOTIFICATION_TONES,
    RAIL_COLOR_KEYS,
    RETRY_INTERVAL_OPTIONS,
    RETRY_LIMIT_OPTIONS,
    ROUTING_LABEL_TO_PREFERENCE,
    ROUTING_PREFERENCE_LABELS,
    SIMULTANEOUS_OPTIONS,
    STATUS_TONES,
    bar_color_key,
    bar_fraction,
    detail_for,
    drag_target_index,
    filter_items,
    overall_title,
    overview_badge,
    percent_text,
    rail_color_key,
    row_signature,
    speed_text,
    status_strip_parts,
)
from vikingfile_resolver.queue_models import (
    AUTO_MANAGER,
    MANAGER_ORDER,
    NOTIFICATION_KINDS,
    QUEUE_STATUSES,
    ROUTING_PREFERENCES,
    QueueItem,
    QueueSettings,
    QueueView,
    format_eta,
    format_speed,
)
from vikingfile_resolver.theme import LOOK_ORDER, look_palette, palette_for


def make_item(**overrides: object) -> QueueItem:
    data: dict[str, object] = {
        "id": "item-1",
        "name": "file",
        "filename": "file.bin",
        "original_url": "https://host.test/share/abc",
    }
    data.update(overrides)
    return QueueItem(**data)


def make_view(**overrides: object) -> QueueView:
    items = overrides.pop("items", None)
    if items is None:
        items = [make_item()]
    data: dict[str, object] = {
        "items": items,
        "settings": QueueSettings(),
        "history": [],
        "notifications": [],
    }
    data.update(overrides)
    return QueueView(**data)


class QueueDisplayDataTests(unittest.TestCase):
    def test_manager_labels_and_maps_match_manager_order(self) -> None:
        self.assertEqual(list(MANAGER_TO_LABEL), list(MANAGER_ORDER))
        for manager_id in MANAGER_ORDER:
            self.assertEqual(MANAGER_TO_LABEL[manager_id], manager_display_name(manager_id))
            self.assertEqual(LABEL_TO_MANAGER[MANAGER_TO_LABEL[manager_id]], manager_id)
        self.assertEqual(MANAGER_OPTION_LABELS[0], AUTO_MANAGER_LABEL)
        self.assertEqual(MANAGER_OPTION_LABELS[1:], tuple(MANAGER_TO_LABEL[key] for key in MANAGER_ORDER))
        self.assertEqual(LABEL_TO_MANAGER[AUTO_MANAGER_LABEL], AUTO_MANAGER)

    def test_routing_labels_round_trip(self) -> None:
        self.assertEqual(set(ROUTING_PREFERENCE_LABELS), set(ROUTING_PREFERENCES))
        self.assertEqual(ROUTING_PREFERENCE_LABELS["resume"], "Prefer resume support")
        for preference, label in ROUTING_PREFERENCE_LABELS.items():
            self.assertEqual(ROUTING_LABEL_TO_PREFERENCE[label], preference)

    def test_filter_options_cover_all_queue_statuses(self) -> None:
        self.assertEqual(FILTER_OPTIONS, ("All",) + QUEUE_STATUSES)
        self.assertEqual(set(STATUS_TONES), set(QUEUE_STATUSES))
        for status, tone in STATUS_TONES.items():
            with self.subTest(status=status):
                self.assertEqual(len(tone), 3)
                self.assertTrue(tone[0].endswith("_bg"))

    def test_notification_prefs_and_tones_match_notification_kinds(self) -> None:
        self.assertEqual(tuple(kind for kind, _label in NOTIFICATION_PREFS), NOTIFICATION_KINDS)
        self.assertEqual(set(NOTIFICATION_TONES), set(NOTIFICATION_KINDS))
        labels = dict(NOTIFICATION_PREFS)
        self.assertEqual(labels["queue_completed"], "Queue completed")
        self.assertEqual(labels["resumed"], "Download resumed")

    def test_setting_option_lists(self) -> None:
        self.assertEqual(RETRY_LIMIT_OPTIONS, ("0", "1", "2", "3", "5"))
        self.assertEqual(RETRY_INTERVAL_OPTIONS, ("5", "10", "30", "60"))
        self.assertEqual(CONNECTION_OPTIONS, ("1", "2", "4", "8", "16"))
        self.assertEqual(SIMULTANEOUS_OPTIONS, ("1", "2", "3", "4", "5", "6", "8"))
        self.assertEqual(HOST_OPTIONS, ("1", "2", "3"))

    def test_tone_and_color_roles_exist_in_every_palette_and_look(self) -> None:
        roles = {role for tone in list(STATUS_TONES.values()) + list(NOTIFICATION_TONES.values()) for role in tone}
        roles.update(RAIL_COLOR_KEYS.values())
        roles.update({"accent", "ink", "muted", "bg", "track", "success_fg", "error_fg", "text_dim"})
        palettes = [palette_for("light", "ember"), palette_for("dark", "ember")]
        palettes.extend(look_palette(look) for look in LOOK_ORDER)
        for palette in palettes:
            missing = sorted(role for role in roles if role not in palette)
            self.assertEqual(missing, [])

    def test_rail_color_keys_cover_statuses(self) -> None:
        expected = {
            "Downloading": "accent",
            "Resolving": "info",
            "Waiting": "cyan",
            "Paused": "warning",
            "Completed": "success",
            "Failed": "error",
        }
        for status, role in expected.items():
            self.assertEqual(rail_color_key(status), role)
        self.assertEqual(rail_color_key("Cancelled"), "text_dim")
        self.assertEqual(rail_color_key("Unknown"), "text_dim")


class QueueRowDisplayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.items = [
            make_item(
                id="a",
                name="Alpha Clip",
                filename="clip.mp4",
                provider="TestHost",
                host="host.test",
                manager_id="aria2",
                status="Downloading",
            ),
            make_item(
                id="b",
                name="Beta Song",
                filename="song.mp3",
                provider="Other",
                host="cdn.test",
                manager_id="motrix",
                status="Paused",
            ),
            make_item(
                id="c",
                name="Gamma Doc",
                filename="doc.pdf",
                provider="TestHost",
                host="host.test",
                manager_id="idm",
                status="Failed",
            ),
        ]

    def ids(self, items: list[QueueItem]) -> list[str]:
        return [item.id for item in items]

    def test_filter_items_by_status_and_query(self) -> None:
        self.assertEqual(self.ids(filter_items(self.items)), ["a", "b", "c"])
        self.assertEqual(self.ids(filter_items(self.items, status_filter="Paused")), ["b"])
        self.assertEqual(self.ids(filter_items(self.items, status_filter="Bogus")), [])
        self.assertEqual(self.ids(filter_items(self.items, query="  ALPHA ")), ["a"])
        self.assertEqual(self.ids(filter_items(self.items, query="motrix")), ["b"])
        self.assertEqual(self.ids(filter_items(self.items, query="cdn.test")), ["b"])
        self.assertEqual(self.ids(filter_items(self.items, query="failed")), ["c"])
        self.assertEqual(self.ids(filter_items(self.items, query="download manager")), ["c"])
        self.assertEqual(self.ids(filter_items(self.items, query="testhost")), ["a", "c"])
        self.assertEqual(self.ids(filter_items(self.items, query="testhost", status_filter="Failed")), ["c"])
        self.assertEqual(self.ids(filter_items(self.items, query="testhost", status_filter="Paused")), [])
        self.assertEqual(self.ids(filter_items(self.items, query="nothing")), [])

    def test_row_signature_tracks_visible_fields(self) -> None:
        base = make_item(status="Paused", notes=["first", "last"], manager_id="aria2")
        baseline = row_signature(base)
        for field, value in (
            ("status", "Failed"),
            ("manager_id", "motrix"),
            ("priority", "High"),
            ("error", "boom"),
            ("status_detail", "detail"),
            ("filename", "other.bin"),
            ("source_filename", "other.bin"),
            ("size_bytes", 99),
            ("provider", "Other"),
            ("notes", ["first", "changed"]),
        ):
            with self.subTest(field=field):
                changed = make_item(
                    status="Paused",
                    notes=["first", "last"],
                    manager_id="aria2",
                )
                setattr(changed, field, value)
                self.assertNotEqual(row_signature(changed), baseline)
        # Live progress values do not rebuild the row.
        live = make_item(status="Paused", notes=["first", "last"], manager_id="aria2", downloaded_bytes=50, speed_mib_s=3.0)
        self.assertEqual(row_signature(live), baseline)

    def test_detail_for_error_notes_and_status(self) -> None:
        plain = make_item(status="Failed", error="Download failed.", status_detail="Failed - error")
        self.assertEqual(detail_for(plain), ("Download failed.", "error_fg"))
        manual = make_item(status="Failed", error="Download failed.", manual_action_required=True)
        self.assertEqual(detail_for(manual), ("Download failed. Manual action needed.", "error_fg"))
        already = make_item(status="Failed", error="Action needed: check it", manual_action_required=True)
        self.assertEqual(detail_for(already), ("Action needed: check it", "error_fg"))
        downloading = make_item(status="Downloading", status_detail="Downloading...", notes=["old note"])
        self.assertEqual(detail_for(downloading), ("Downloading...", "muted"))
        resolving = make_item(status="Resolving", status_detail="Resolving link...", notes=["old note"])
        self.assertEqual(detail_for(resolving), ("Resolving link...", "muted"))
        paused = make_item(status="Paused", status_detail="Paused by user.", notes=["first", "last note"])
        self.assertEqual(detail_for(paused), ("last note", "muted"))
        waiting = make_item(status="Waiting", status_detail="Resolved. Waiting for a download slot.")
        self.assertEqual(detail_for(waiting), ("Resolved. Waiting for a download slot.", "muted"))

    def test_bar_values_color_and_percent_text(self) -> None:
        cases = [
            ("Failed", 50.0, 0.0, "error_fg", "FAILED"),
            ("Failed", None, 0.0, "error_fg", "FAILED"),
            ("Completed", None, 1.0, "success_fg", "—"),
            ("Completed", 100.0, 1.0, "success_fg", "100%"),
            ("Downloading", 42.9, 0.429, "accent", "42%"),
            ("Downloading", 99.9, 0.999, "accent", "99%"),
            ("Paused", -5.0, 0.0, "accent", "0%"),
            ("Resolving", 55.5, 0.555, "accent", "55%"),
            ("Waiting", None, 0.0, "accent", "—"),
            ("Cancelled", None, 0.0, "accent", "—"),
        ]
        for status, percent, fraction, color, label in cases:
            with self.subTest(status=status, percent=percent):
                self.assertAlmostEqual(bar_fraction(status, percent), fraction, places=6)
                self.assertEqual(bar_color_key(status), color)
                self.assertEqual(percent_text(status, percent), label)
        # Bar fill clamps out-of-range values even when a percent is passed.
        self.assertEqual(bar_fraction("Downloading", 150.0), 1.0)
        self.assertEqual(bar_fraction("Downloading", -20.0), 0.0)
        self.assertEqual(percent_text("Downloading", 150.0), "150%")

    def test_speed_text_variants(self) -> None:
        downloading = make_item(status="Downloading", tracking=True, speed_mib_s=2.5, eta_seconds=65.0)
        self.assertEqual(
            speed_text(downloading),
            f"Speed {format_speed(2.5)} · ETA {format_eta(65.0)}",
        )
        untracked = make_item(status="Downloading", tracking=False, speed_mib_s=2.5, eta_seconds=10.0)
        self.assertEqual(speed_text(untracked), "Speed — · ETA —")
        waiting = make_item(status="Waiting", tracking=True, speed_mib_s=0.0, eta_seconds=None)
        self.assertEqual(speed_text(waiting), f"Speed {format_speed(0.0)} · ETA {format_eta(None)}")
        paused = make_item(status="Paused", tracking=True, speed_mib_s=0.0, eta_seconds=None)
        self.assertEqual(speed_text(paused), f"Speed {format_speed(0.0)} · ETA {format_eta(None)}")
        completed = make_item(status="Completed", speed_mib_s=9.0, eta_seconds=0.0)
        self.assertEqual(speed_text(completed), f"Completed · {format_speed(0)}")
        failed = make_item(status="Failed")
        self.assertEqual(speed_text(failed), "")

    def test_drag_target_index_moves_and_guards(self) -> None:
        ids = ["a", "b", "c"]
        cases = [
            ("a", "b", True, ["b", "a", "c"]),
            ("a", "b", False, ["a", "b", "c"]),
            ("a", "c", True, ["b", "c", "a"]),
            ("a", "c", False, ["b", "a", "c"]),
            ("c", "a", True, ["a", "c", "b"]),
            ("c", "a", False, ["c", "a", "b"]),
            ("c", "b", True, ["a", "b", "c"]),
            ("c", "b", False, ["a", "c", "b"]),
            ("b", "a", True, ["a", "b", "c"]),
            ("b", "a", False, ["b", "a", "c"]),
            ("b", "c", True, ["a", "c", "b"]),
            ("b", "c", False, ["a", "b", "c"]),
        ]
        for dragged, target, below, expected in cases:
            with self.subTest(dragged=dragged, target=target, below=below):
                index = drag_target_index(ids, dragged, target, below)
                self.assertIsNotNone(index)
                remaining = [value for value in ids if value != dragged]
                remaining.insert(index, dragged)  # type: ignore[arg-type]
                self.assertEqual(remaining, expected)
        self.assertIsNone(drag_target_index(ids, "b", "b", True))
        self.assertIsNone(drag_target_index(ids, "x", "a", True))
        self.assertIsNone(drag_target_index(ids, "a", "x", False))


class QueueOverviewDisplayTests(unittest.TestCase):
    def test_overall_title_priorities(self) -> None:
        cases = [
            ({"items": []}, "No downloads in the queue"),
            ({"active_count": 1, "completed_count": 2}, "Downloading · 1 active, 2 completed"),
            ({"resolving_count": 2}, "Downloading · 2 active, 0 completed"),
            ({"waiting_count": 2, "paused_count": 1, "failed_count": 1}, "Queued · 2 waiting"),
            ({"paused_count": 3, "failed_count": 1}, "Paused · 3 paused"),
            ({"failed_count": 2, "completed_count": 1}, "Queue finished with 2 failed"),
            ({"completed_count": 1}, "Queue finished"),
            ({"cancelled_count": 1}, "Queue finished"),
        ]
        for overrides, expected in cases:
            with self.subTest(expected=expected, overrides=overrides):
                self.assertEqual(overall_title(make_view(**overrides)), expected)

    def test_overview_badge_variants(self) -> None:
        cases = [
            ({"items": []}, "IDLE"),
            ({"active_count": 1}, "ACTIVE"),
            ({"resolving_count": 1, "waiting_count": 1}, "ACTIVE"),
            ({"paused_count": 1}, "PAUSED"),
            ({"paused_count": 1, "waiting_count": 1}, "QUEUED"),
            ({"waiting_count": 1}, "QUEUED"),
            ({"items": [make_item(status="Completed"), make_item(status="Completed")], "completed_count": 2}, "COMPLETE"),
            ({"failed_count": 1}, "IDLE"),
            (
                {"items": [make_item(status="Completed"), make_item(status="Failed")], "completed_count": 1, "failed_count": 1},
                "IDLE",
            ),
            ({"paused_count": 1, "completed_count": 1, "waiting_count": 0}, "PAUSED"),
        ]
        for overrides, expected in cases:
            with self.subTest(expected=expected, overrides=overrides):
                self.assertEqual(overview_badge(make_view(**overrides)), expected)

    def test_status_strip_parts_skip_zero_counts_and_merge_active(self) -> None:
        self.assertEqual(status_strip_parts(make_view(items=[])), [])
        self.assertEqual(status_strip_parts(make_view(active_count=1, resolving_count=2)), [(3, "accent")])
        full = make_view(
            active_count=1,
            resolving_count=1,
            waiting_count=2,
            paused_count=3,
            completed_count=4,
            failed_count=5,
            cancelled_count=6,
        )
        self.assertEqual(
            status_strip_parts(full),
            [(2, "accent"), (2, "cyan"), (3, "warning"), (4, "success"), (5, "error")],
        )
        self.assertEqual(
            status_strip_parts(make_view(waiting_count=1, failed_count=2)),
            [(1, "cyan"), (2, "error")],
        )


if __name__ == "__main__":
    unittest.main()
