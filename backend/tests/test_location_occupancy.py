"""The FF-18-R003 consumer takes current revisions from a trusted placement reader."""
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from core.location_occupancy import Placement, PlacementRead, count_planned_occupancy

NOW = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
BASE = Placement("p1", 1, "barn", "stall", "horse-1", NOW, NOW + timedelta(hours=1))


def read(placement=BASE, state="approved", approved=None):
    return PlacementRead(placement, state, placement if approved is None else approved)


def count(rows, *, complete=True, horses=frozenset({"horse-1", "horse-2"}), at=NOW):
    return count_planned_occupancy(rows, at=at, barn_id="barn", location_id="stall",
                                   visible_horse_ids=horses, source_complete=complete)


class PlannedOccupancyTests(unittest.TestCase):
    def test_start_inclusive_end_exclusive(self):
        self.assertEqual(count([read()], at=BASE.start).approved, 1)
        self.assertEqual(count([read()], at=BASE.end).approved, 0)

    def test_scope_before_any_counts_or_completeness(self):
        foreign = [replace(BASE, barn_id="other"), replace(BASE, location_id="other"),
                   replace(BASE, horse_id="private")]
        self.assertEqual(count([read(p, "unknown") for p in foreign]), count([]))
        self.assertEqual(count([read()], horses=set()).approved, 0)

    def test_overlapping_same_horse_and_distinct_horses_regardless_of_name(self):
        other_plan = replace(BASE, placement_id="p2", start=NOW - timedelta(minutes=1))
        other_horse = replace(BASE, placement_id="p3", horse_id="horse-2")
        self.assertEqual(count([read(), read(other_plan), read(other_horse)]).approved, 2)

    def test_pending_and_terminal_states(self):
        pending = read(state="pending")
        result = count([pending, pending, read(state="withdrawn"), read(state="rejected"),
                        read(state="superseded")])
        self.assertEqual((result.approved, result.pending, result.complete), (0, 1, True))

    def test_approval_binds_the_entire_snapshot(self):
        for field, value in (("placement_id", "another"), ("revision", 2), ("barn_id", "other"),
                             ("horse_id", "horse-2"), ("location_id", "other"), ("start", NOW - timedelta(days=1)),
                             ("end", NOW + timedelta(days=1))):
            with self.subTest(field=field):
                result = count([read(approved=replace(BASE, **{field: value}))])
                self.assertEqual((result.approved, result.complete), (0, False))

    def test_missing_stale_inputs_and_partial_source(self):
        for row in (PlacementRead(BASE, "approved", None), read(replace(BASE, end=None)),
                    read(replace(BASE, start=NOW.replace(tzinfo=None))), read(replace(BASE, revision=0)),
                    read(replace(BASE, end=NOW)), read(state="stale")):
            self.assertFalse(count([row]).complete)
            self.assertEqual(count([row]).approved, 0)
        self.assertFalse(count([], complete=False).complete)
        self.assertEqual(count([read()], complete=False).approved, 1)

    def test_all_visible_rows_beyond_500(self):
        horses = {str(i) for i in range(503)}
        rows = (read(replace(BASE, placement_id=h, horse_id=h)) for h in horses)
        self.assertEqual(count(rows, horses=horses).approved, 503)

    def test_unzoned_query_time_is_invalid(self):
        with self.assertRaises(ValueError):
            count([], at=NOW.replace(tzinfo=None))

    def test_clock_change_uses_elapsed_instants(self):
        from zoneinfo import ZoneInfo
        local = ZoneInfo("America/Chicago")
        first = datetime(2026, 11, 1, 1, 15, tzinfo=local, fold=0)
        later = first.replace(fold=1)
        plan = replace(BASE, start=first, end=later)
        self.assertEqual(count([read(plan)], at=first).approved, 1)
        self.assertEqual(count([read(plan)], at=later).approved, 0)
