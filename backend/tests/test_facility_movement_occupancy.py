import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from core.facility_movement_occupancy import recorded_occupancy

NOW = datetime(2026, 12, 8, 16, tzinfo=timezone.utc)
ZONE = ZoneInfo("America/Chicago")


def block(horse, pasture, instant, end="18:00", state="active", **extra):
    return {
        "data": {"start_time": "08:00", "end_time": end, "status": state},
        "horse_ids": [horse],
        "move_history": [
            {"to": state, "at": instant, "horse_ids": [horse], "pasture": pasture}
        ],
        **extra,
    }


class ActualOccupancyTests(unittest.TestCase):
    def test_distinct_id_and_scoped_latest_agreeing_moves(self):
        newer = block("a", "Hill", "2026-12-08T15:00:00Z")
        older = block("a", "West", "2026-12-08T14:00:00Z", state="complete")
        rows = [
            newer,
            older,
            newer,
            block("b", "Hill", "2026-12-08T15:05:00Z"),
            block("hidden", "Secret", "2026-12-08T15:50:00Z"),
        ]
        for data in (rows, list(reversed(rows))):
            result = recorded_occupancy(data, [], {"a", "b"}, NOW, ZONE)
            self.assertEqual(result["locations"], [{"location": "Hill", "horses": 2}])
            self.assertEqual((result["unknown"], result["stale"]), (0, 0))

    def test_planned_stall_or_unobserved_finish_cannot_locate_a_horse(self):
        plan = block("a", "Hill", "2026-12-08T15:00:00Z", state="planned")
        finish = block("b", "Hill", "2026-12-08T15:00:00Z", state="complete")
        result = recorded_occupancy(
            [plan, finish], [], {"a", "b", "no-record"}, NOW, ZONE
        )
        self.assertEqual((result["locations"], result["unknown"]), ([], 3))

    def test_expired_active_block_stale_and_overnight_window(self):
        yesterday = "2026-12-08T04:30:00Z"
        closed = block("a", "Hill", yesterday, end="07:00")
        current = block("b", "West", yesterday, end="11:00")
        for row in (closed, current):
            row["data"]["start_time"] = "22:00"
        result = recorded_occupancy([closed, current], [], {"a", "b"}, NOW, ZONE)
        self.assertEqual(result["locations"], [{"location": "West", "horses": 1}])
        self.assertEqual(result["stale"], 1)

    def test_conflicting_same_time_invalid_and_future_are_unknown(self):
        at = "2026-12-08T15:00:00Z"
        rows = [
            block("a", "Hill", at),
            block("a", "West", at),
            block("b", "West", "bad"),
            block("c", "Hill", "2027-01-01T12:00:00Z"),
        ]
        self.assertEqual(
            recorded_occupancy(rows, [], {"a", "b", "c"}, NOW, ZONE)["unknown"], 3
        )

    def test_newer_authorized_arrival_supersedes_older_move_and_departure_clears_it(
        self,
    ):
        row = block("a", "Hill", "2026-12-08T13:00:00Z")
        arrival = {
            "horse_id": "a",
            "kind": "arrival",
            "arrival": {"location": "Barn A", "actual_at": "2026-12-08T14:00:00Z"},
        }
        departure = {
            "horse_id": "a",
            "kind": "departure",
            "departure_type": "physical_departure",
            "departure": {"actual_at": "2026-12-08T15:00:00Z"},
        }
        self.assertEqual(
            recorded_occupancy([row], [arrival], {"a"}, NOW, ZONE)["locations"],
            [{"location": "Barn A", "horses": 1}],
        )
        self.assertEqual(
            recorded_occupancy([row], [arrival, departure], {"a"}, NOW, ZONE)["away"], 1
        )


def test_real_board_guardian_link_limits_observed_locations(
    client, isolated_app_database, monkeypatch
):
    from core.auth import create_token
    from core import facility_placements
    from unittest.mock import patch

    db = isolated_app_database
    barn = "b19_guardian"
    db.barns.insert_one(
        {"id": barn, "name": "Synthetic movement barn", "status": "active"}
    )
    for uid, role in (
        ("kid", "rider"),
        ("parent", "parent"),
        ("unlinked", "parent"),
        ("lease", "horse_owner"),
        ("riding", "horse_owner"),
        ("owner", "horse_owner"),
    ):
        db.users.insert_one(
            {
                "id": uid,
                "email": uid + "@example.test",
                "full_name": uid,
                "role": role,
                "barn_id": barn,
                "email_verified": True,
                "account_status": "active",
                "role_status": "active",
                **(
                    {"student_profile_id": "student", "minor_status": "minor_13_to_17"}
                    if uid == "kid"
                    else {}
                ),
            }
        )
    db.student_profiles.insert_one(
        {
            "id": "student",
            "linked_user_id": "kid",
            "barn_id": barn,
            "minor_status": "minor_13_to_17",
        }
    )
    db.owners.insert_one(
        {
            "id": "kid-record",
            "barn_id": barn,
            "user_id": "kid",
            "account_user_id": "unlinked",
        }
    )
    db.guardian_links.insert_one(
        {
            "id": "g",
            "student_profile_id": "student",
            "guardian_user_id": "parent",
            "barn_id": barn,
            "status": "active",
            "authority_scopes": ["COMMUNICATION"],
        }
    )
    db.horses.insert_many(
        [
            {
                "id": "mine",
                "barn_id": barn,
                "primary_owner_id": "kid-record",
                "owner_user_id": "owner",
                "rider_user_id": "riding",
                "lessee_user_ids": ["lease"],
                "name": "Star",
                "status": "active",
            },
            {
                "id": "hidden",
                "barn_id": barn,
                "primary_owner_id": "someone",
                "name": "Star",
                "status": "active",
            },
        ]
    )
    db.horse_access_grants.insert_one(
        {
            "horse_id": "mine",
            "barn_id": barn,
            "grantee_user_id": "lease",
            "grant_type": "lessee",
            "status": "active",
        }
    )
    db.facility_locations.insert_one({"barn_id": barn, "id": "hill", "name": "Hill"})
    snapshot = {
        "barn_id": barn,
        "placement_id": "p",
        "revision": 1,
        "horse_id": "mine",
        "location_id": "hill",
        "start": "2026-12-01T00:00:00Z",
        "end": "2026-12-20T00:00:00Z",
    }
    db.facility_placements.insert_one(
        {
            **snapshot,
            "state": "approved",
            "approval": {"actor_id": "manager", "placement": snapshot},
        }
    )
    db.stall_assignments.insert_one(
        {
            "id": "stall",
            "barn_id": barn,
            "horse_id": "mine",
            "data": {"stall_id": "A", "horse_name": "Star", "status": "occupied"},
        }
    )
    db.barn_location_share_settings.insert_one({"barn_id": barn, "enabled": True})
    for horse, place in (("mine", "Hill"), ("hidden", "Hidden field")):
        row = block(horse, place, "2026-12-08T15:00:00Z")
        row.update(id=horse, barn_id=barn)
        row["data"].update(pasture=place, horse_names="Star")
        db.pasture_schedules.insert_one(row)
    monkeypatch.setenv("FACILITY_FEATURES", "locations,turnout_plans")

    def read(uid, allowed):
        role = db.users.find_one({"id": uid})["role"]
        response = client.get(
            "/api/barn-location-share",
            headers={"Authorization": f"Bearer {create_token(uid,role,barn)}"},
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert bool(payload["pastures"]) == allowed
        assert [r["approved"] for r in payload["planned_occupancy"]["locations"]] == (
            [1] if allowed else []
        )
        assert bool(payload["stalls"]) == allowed
        assert bool(payload["horse_locations"]) == allowed
        return payload["planned_occupancy"]["actual"]

    with patch.object(facility_placements, "datetime", wraps=datetime) as clock:
        clock.now.return_value = NOW
        for uid in ("parent", "owner", "riding", "lease"):
            assert read(uid, True)["locations"] == [{"location": "Hill", "horses": 1}]
        db.horse_access_grants.update_one(
            {"grantee_user_id": "lease"}, {"$set": {"status": "revoked"}}
        )
        assert read("lease", False)["locations"] == []
        assert read("unlinked", False)["locations"] == []
        db.owners.update_one(
            {"id": "kid-record"}, {"$set": {"account_user_id": "parent"}}
        )
        db.guardian_links.update_one({"id": "g"}, {"$set": {"disputed": True}})
        assert read("parent", False)["locations"] == []


def test_repeated_location_agrees_but_two_open_places_conflict():
    a = block("h", "Hill", "2026-12-08T14:00:00Z", id="a")
    b = block("h", "Hill", "2026-12-08T15:00:00Z", id="b")
    assert recorded_occupancy([a, b], [], {"h"}, NOW, ZONE)["locations"] == [
        {"location": "Hill", "horses": 1}
    ]
    b["move_history"][0]["pasture"] = "South"
    assert recorded_occupancy([a, b], [], {"h"}, NOW, ZONE)["unknown"] == 1


def test_board_orders_authorized_original_records_on_the_visible_survivor(
    client, isolated_app_database, monkeypatch
):
    from unittest.mock import patch
    from core import facility_placements
    from core.auth import create_token

    db = isolated_app_database
    barn = "merge-walk"
    db.barns.insert_one({"id": barn, "status": "active"})
    roles = {
        "manager": "barn_manager",
        "owner": "horse_owner",
        "current-only": "horse_owner",
        "former-only": "horse_owner",
        "unrelated": "horse_owner",
    }
    for uid, role in roles.items():
        db.users.insert_one(
            {
                "id": uid,
                "email": uid + "@example.test",
                "role": role,
                "barn_id": barn,
                "full_name": uid,
                "email_verified": True,
                "account_status": "active",
                "role_status": "active",
            }
        )
    db.horses.insert_many(
        [
            {
                "id": "old",
                "name": "Star",
                "barn_id": barn,
                "owner_user_ids": ["owner", "former-only"],
                "lifecycle_state": "merged",
                "merged_into_horse_id": "middle",
            },
            {
                "id": "middle",
                "name": "Star",
                "barn_id": barn,
                "lifecycle_state": "merged",
                "merged_into_horse_id": "kept",
            },
            {
                "id": "kept",
                "name": "Star",
                "barn_id": barn,
                "owner_user_ids": ["owner", "current-only"],
            },
            {
                "id": "archived",
                "name": "Star",
                "barn_id": barn,
                "owner_user_id": "owner",
                "archived_at": NOW.isoformat(),
            },
        ]
    )
    db.barn_location_share_settings.insert_one({"barn_id": barn, "enabled": True})
    db.horse_stays.insert_many(
        [
            {
                "id": "arrival",
                "horse_id": "kept",
                "barn_id": barn,
                "kind": "arrival",
                "status": "closed",
                "arrival": {"location": "Barn A", "actual_at": "2026-12-08T13:00:00Z"},
            },
            {
                "id": "departure",
                "horse_id": "old",
                "barn_id": barn,
                "kind": "departure",
                "status": "closed",
                "departure_type": "physical_departure",
                "departure": {"actual_at": "2026-12-08T14:00:00Z"},
            },
            {
                "id": "archive-arrival",
                "horse_id": "archived",
                "barn_id": barn,
                "kind": "arrival",
                "status": "closed",
                "arrival": {
                    "location": "Archived barn",
                    "actual_at": "2026-12-08T15:59:59Z",
                },
            },
        ]
    )
    monkeypatch.setenv("FACILITY_FEATURES", "locations,turnout_plans")
    monkeypatch.setenv("HLC_FEATURES", "arrivals")

    def board(uid):
        response = client.get(
            "/api/barn-location-share",
            headers={"Authorization": f"Bearer {create_token(uid, roles[uid], barn)}"},
        )
        assert response.status_code == 200, response.text
        return response.json()["planned_occupancy"]["actual"]

    empty = {"locations": [], "away": 0, "unknown": 0, "stale": 0}
    with patch.object(facility_placements, "datetime", wraps=datetime) as clock:
        clock.now.return_value = NOW
        for uid in ("manager", "owner"):
            assert board(uid) == {**empty, "away": 1}
        for uid in ("former-only", "unrelated"):
            assert board(uid) == empty
        assert board("current-only") == {
            **empty,
            "locations": [{"location": "Barn A", "horses": 1}],
        }

        row = block("old", "Hill", "2026-12-08T15:00:00Z", horse_ids=["kept"])
        db.pasture_schedules.insert_one({**row, "id": "pasture", "barn_id": barn})
        for uid in ("manager", "owner"):
            assert board(uid) == {
                **empty,
                "locations": [{"location": "Hill", "horses": 1}],
            }
        # A later membership change attached to an old ID still invalidates the move.
        db.pasture_schedules.update_one(
            {"id": "pasture"},
            {
                "$set": {
                    "horse_ids": [],
                    "roster_changes": [
                        {"horse_id": "old", "at": "2026-12-08T15:30:00Z"},
                        {"horse_id": "kept", "at": "2026-12-08T12:00:00Z"},
                    ],
                }
            },
        )
        assert board("owner") == {**empty, "unknown": 1}
        db.horses.update_one({"id": "kept"}, {"$set": {"archived_at": NOW.isoformat()}})
        assert board("manager") == board("owner") == empty
    assert db.horse_stays.find_one({"id": "departure"})["horse_id"] == "old"
    assert (
        db.pasture_schedules.find_one({"id": "pasture"})["move_history"]
        == row["move_history"]
    )


def test_invalid_clocks_and_immutable_move_expiry():
    for start, end in [("08:00", "99:99"), ("25:00", "17:00"), ("08:00", "12:60")]:
        b = block("h", "Hill", "2026-12-08T14:00:00Z", end=end)
        b["data"]["start_time"] = start
        assert recorded_occupancy([b], [], {"h"}, NOW, ZONE)["unknown"] == 1
    b = block("h", "Hill", "2026-12-08T14:00:00Z", end="18:00")
    b["move_history"][0].update(start_time="08:00", end_time="09:00")
    assert recorded_occupancy([b], [], {"h"}, NOW, ZONE)["stale"] == 1


def test_future_reconstructed_roster_stamp_preserves_open_block_at_cutoff():
    a = block("h", "Hill", "2026-12-08T14:00:00Z", horse_ids=[], updated_at="2026-12-08T17:00:00Z")
    b = block("h", "South", "2026-12-08T15:00:00Z")
    assert recorded_occupancy([a, b], [], {"h"}, NOW, ZONE)["unknown"] == 1


def test_overnight_observation_has_one_local_expiry_even_when_moved_early_or_after_midnight():
    from datetime import timedelta
    # Central standard time. All moves share the same barn-local 06:00 end.
    end_minute = datetime.fromisoformat("2026-12-09T06:00:00-06:00")
    early = datetime.fromisoformat("2026-12-08T21:00:00-06:00")
    for moved in [early, early + timedelta(hours=1), early + timedelta(hours=4)]:
        row = block("a", "Hill", moved.isoformat())
        row["move_history"][0].update(start_time="22:00", end_time="06:00")
        for cutoff in [moved, max(moved, early + timedelta(minutes=59)),
                       max(moved, early + timedelta(hours=1)), end_minute + timedelta(seconds=59)]:
            assert recorded_occupancy([row], [], {"a"}, cutoff, ZONE)["locations"] == [{"location":"Hill", "horses":1}]
        for cutoff in [end_minute + timedelta(minutes=1), end_minute + timedelta(hours=16)]:
            assert recorded_occupancy([row], [], {"a"}, cutoff, ZONE)["stale"] == 1
