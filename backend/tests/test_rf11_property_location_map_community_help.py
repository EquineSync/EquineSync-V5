from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List

from fastapi import FastAPI
from fastapi.testclient import TestClient

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017/test")
os.environ.setdefault("DB_NAME", "equinesync_test")

from routes.backlog import _arena_schedule_payload, build_router as build_backlog_router


ROOT = Path(__file__).resolve().parents[2]


def _value(doc: Dict[str, Any], key: str) -> Any:
    actual: Any = doc
    for part in key.split("."):
        if not isinstance(actual, dict):
            return None
        actual = actual.get(part)
    return actual


def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, expected in (query or {}).items():
        if key == "$or":
            if not any(_matches(doc, clause) for clause in expected):
                return False
            continue
        actual = _value(doc, key)
        if isinstance(actual, list) and not isinstance(expected, (dict, list)):
            if expected not in actual:
                return False
            continue
        if isinstance(expected, dict) and "$exists" in expected:
            exists = actual is not None
            if exists is not bool(expected["$exists"]):
                return False
        elif isinstance(expected, dict) and "$in" in expected:
            if actual not in expected["$in"]:
                return False
        elif actual != expected:
            return False
    return True


def _project(doc: Dict[str, Any], projection: Dict[str, Any] | None) -> Dict[str, Any]:
    if not projection or projection == {"_id": 0}:
        return {k: v for k, v in doc.items() if k != "_id"}
    included = {k for k, v in projection.items() if v and k != "_id"}
    return {k: doc.get(k) for k in included if k in doc}


class _Cursor:
    def __init__(self, rows: List[Dict[str, Any]], projection=None):
        self.rows = rows
        self.projection = projection

    def sort(self, field, direction=1):
        if isinstance(field, list):
            for name, order in reversed(field):
                self.rows.sort(key=lambda row: str(_value(row, name) or ""), reverse=order < 0)
            return self
        if field:
            self.rows.sort(key=lambda row: str(_value(row, field) or ""), reverse=direction < 0)
        return self

    async def __aiter__(self):
        for row in self.rows:
            yield _project(row, self.projection)

    async def to_list(self, limit):
        return [_project(row, self.projection) for row in self.rows[:limit]]


class _Collection:
    def __init__(self, rows=None):
        self.rows = list(rows or [])

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query):
                return _project(row, projection)
        return None

    def find(self, query=None, projection=None):
        return _Cursor([row for row in self.rows if _matches(row, query or {})], projection)

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

    async def update_one(self, query, update, upsert=False):
        for row in self.rows:
            if _matches(row, query):
                row.update(update.get("$set", {}))
                return type("Result", (), {"matched_count": 1})()
        if upsert:
            self.rows.append(dict(update.get("$set", {})))
            return type("Result", (), {"matched_count": 1})()
        return type("Result", (), {"matched_count": 0})()


class _FakeDB:
    def __init__(self):
        self.barn_location_share_settings = _Collection([
            {
                "id": "location-share",
                "barn_id": "barn-1",
                "enabled": True,
                "title": "Barn Location Board",
                "note": "Owner-safe barn location view",
                "share_path": "/barn-locations",
                "created_at": "2026-07-06T08:00:00Z",
                "updated_at": "2026-07-06T09:00:00Z",
                "created_by": "manager-1",
                "updated_by": "admin-1",
            }
        ])
        self.arena_schedule_share_settings = _Collection([
            {
                "id": "arena-share",
                "barn_id": "barn-1",
                "enabled": True,
                "title": "Arena Schedule",
                "note": "Shared arena availability",
                "share_path": "/arena-schedule",
                "created_at": "2026-07-06T08:00:00Z",
                "updated_at": "2026-07-06T09:00:00Z",
                "created_by": "manager-1",
                "updated_by": "admin-1",
            }
        ])
        # The reader's own horses decide what an owner sees (FD-2026-09-09-24).
        self.student_profiles = _Collection([])
        self.owners = _Collection([])
        self.horses = _Collection([
            {"id": "horse-juniper", "barn_id": "barn-1", "name": "Juniper", "owner_user_id": "owner-1"},
            {"id": "horse-willow", "barn_id": "barn-1", "name": "Willow", "owner_user_id": "owner-2"},
        ])
        self.stall_assignments = _Collection([
            {
                "id": "stall-1",
                "barn_id": "barn-1",
                "data": {
                    "horse_name": "Juniper",
                    "stall_id": "A1",
                    "barn_area": "Main Barn",
                    "row": "A",
                    "column": "1",
                    "status": "occupied",
                    "notes": "Internal medication watch",
                },
            }
        ])
        self.pasture_schedules = _Collection([
            {
                "id": "pasture-1",
                "barn_id": "barn-1",
                "data": {
                    "pasture": "North Field",
                    "group_name": "Morning turnout",
                    "horse_names": "Juniper, Willow",
                    "start_time": "08:00",
                    "end_time": "10:00",
                    "status": "active",
                    "weather_rule": "Hold if lightning within 10 miles",
                },
            }
        ])
        self.arena_schedule_blocks = _Collection([
            {
                "id": "arena-shared",
                "barn_id": "barn-1",
                "data": {
                    "arena_name": "Indoor",
                    "title": "Owner lesson",
                    "date": "2026-07-06",
                    "start_time": "09:00",
                    "end_time": "10:00",
                    "status": "reserved",
                    "visibility": "shared_with_owners",
                    "horse_name": "Juniper",
                    "owner_name": "Private Owner",
                    "notes": "Internal staff handoff note",
                    "source_request_id": "req-1",
                },
            },
            {
                "id": "arena-internal",
                "barn_id": "barn-1",
                "data": {
                    "arena_name": "Indoor",
                    "title": "Staff training",
                    "date": "2026-07-06",
                    "start_time": "11:00",
                    "end_time": "12:00",
                    "status": "reserved",
                    "visibility": "staff_only",
                    "horse_name": "Willow",
                    "owner_name": "Another Owner",
                    "notes": "Staff-only correction session",
                },
            },
        ])
        self.qr_horse_ids = _Collection([
            {
                "id": "qr-1",
                "barn_id": "barn-1",
                "status": "active",
                "data": {
                    "horse_name": "Juniper",
                    "qr_code": "JUNIPER-A1",
                    "profile_url": "/horses/horse-1",
                    "stall_location": "Main Barn A1",
                },
            }
        ])
        self.backlog_audit_events = _Collection([])

    def __getitem__(self, name):
        return getattr(self, name)


def _client(user: Dict[str, Any]):
    db = _FakeDB()

    async def get_current_user():
        return dict(user)

    def new_id():
        return "new-id"

    app = FastAPI()
    app.include_router(build_backlog_router(db=db, get_current_user=get_current_user, new_id=new_id), prefix="/api")
    return TestClient(app), db


def test_owner_location_share_requires_enabled_publish_state():
    client, db = _client({"id": "owner-1", "barn_id": "barn-1", "role": "horse_owner"})
    db.barn_location_share_settings.rows[0]["enabled"] = False

    response = client.get("/api/barn-location-share")

    assert response.status_code == 403


def test_owner_location_share_omits_internal_notes_and_weather_rules():
    client, _db = _client({"id": "owner-1", "barn_id": "barn-1", "role": "horse_owner"})

    response = client.get("/api/barn-location-share")
    assert response.status_code == 200
    body = response.json()

    assert body["share_state"] == {
        "enabled": True,
        "state": "published",
        "audience": "owner_parent",
        "source": "barn_admin_share_setting",
    }
    assert body["share"] == {
        "id": "location-share",
        "enabled": True,
        "title": "Barn Location Board",
        "note": "Owner-safe barn location view",
        "share_path": "/barn-locations",
        "updated_at": "2026-07-06T09:00:00Z",
    }
    assert "created_by" not in body["share"]
    assert "updated_by" not in body["share"]
    assert "created_at" not in body["share"]
    assert body["stalls"][0]["horse_name"] == "Juniper"
    assert "notes" not in body["stalls"][0]
    assert "weather_rule" not in body["pastures"][0]
    assert "notes" not in body["horse_locations"][0]


def test_staff_location_share_keeps_operational_fields():
    client, _db = _client({"id": "manager-1", "barn_id": "barn-1", "role": "barn_manager"})

    response = client.get("/api/barn-location-share")
    assert response.status_code == 200
    body = response.json()

    assert body["share_state"]["audience"] == "staff"
    assert body["share"]["created_by"] == "manager-1"
    assert body["share"]["updated_by"] == "admin-1"
    assert body["stalls"][0]["notes"] == "Internal medication watch"
    assert body["pastures"][0]["weather_rule"] == "Hold if lightning within 10 miles"


def test_owner_arena_share_retains_unavailable_intervals_and_omits_private_fields():
    client, _db = _client({"id": "owner-1", "barn_id": "barn-1", "role": "horse_owner"})

    response = client.get("/api/arena-schedule-share")
    assert response.status_code == 200
    body = response.json()

    assert [block["id"] for block in body["blocks"]] == ["arena-shared", "arena-internal"]
    assert [block["title"] for block in body["blocks"]] == ["Reserved", "Unavailable"]
    assert [block["status"] for block in body["blocks"]] == ["reserved", "unavailable"]
    assert body["share_state"]["audience"] == "owner_parent"
    assert body["share"] == {
        "id": "arena-share",
        "enabled": True,
        "title": "Arena Schedule",
        "note": "Shared arena availability",
        "share_path": "/arena-schedule",
        "updated_at": "2026-07-06T09:00:00Z",
    }
    assert "created_by" not in body["share"]
    assert "updated_by" not in body["share"]
    assert "created_at" not in body["share"]
    assert "owner_name" not in body["blocks"][0]
    assert "notes" not in body["blocks"][0]
    assert all(set(block) == {"id", "arena_name", "title", "date", "start_time", "end_time", "status"}
               for block in body["blocks"])


def test_parent_arena_share_uses_the_same_private_availability_projection():
    client, _db = _client({"id": "parent-1", "barn_id": "barn-1", "role": "parent"})

    response = client.get("/api/arena-schedule-share")

    assert response.status_code == 200
    body = response.json()
    assert body["share_state"]["audience"] == "owner_parent"
    assert [block["title"] for block in body["blocks"]] == ["Reserved", "Unavailable"]
    assert all("horse_name" not in block and "source_request_id" not in block
               for block in body["blocks"])


def test_owner_arena_share_requires_enabled_publish_state():
    client, db = _client({"id": "owner-1", "barn_id": "barn-1", "role": "horse_owner"})
    db.arena_schedule_share_settings.rows[0]["enabled"] = False

    response = client.get("/api/arena-schedule-share")

    assert response.status_code == 403


def _arena_projection_fixture():
    share = {"id": "share-a", "enabled": True, "title": "Arena Schedule",
             "note": "Published availability", "share_path": "/arena-schedule",
             "updated_at": "2026-10-24T09:00:00Z", "created_by": "private-publisher"}
    records = [
        {"id": "shared-a", "data": {
            "arena_name": "Indoor", "title": "Arena rental · PRIVATE_REQUESTER",
            "date": "2026-10-24", "start_time": "09:00", "end_time": "10:00",
            "status": "reserved", "visibility": "shared_with_owners",
            "owner_name": "PRIVATE_REQUESTER", "notes": "PRIVATE_NOTES",
            "horse_name": "PRIVATE_HORSE", "source_request_id": "PRIVATE_REQUEST",
            "rental_duration": "PRIVATE_DURATION"}},
        {"id": "restricted-a", "data": {
            "arena_name": "Indoor", "title": "PRIVATE_ACTIVITY",
            "date": "2026-10-24", "start_time": "11:00", "end_time": "12:00",
            "status": "lesson", "visibility": "staff_only",
            "owner_name": "PRIVATE_REQUESTER", "notes": "PRIVATE_NOTES",
            "horse_name": "PRIVATE_HORSE", "source_request_id": "PRIVATE_REQUEST"}},
    ]
    return share, records


def test_arena_projection_hidden_only_still_occupies_its_interval():
    share, records = _arena_projection_fixture()
    body = _arena_schedule_payload(share=share, records=records[1:], owner_view=True)

    assert body["blocks"] == [{"id": "restricted-a", "arena_name": "Indoor",
                               "date": "2026-10-24", "start_time": "11:00", "end_time": "12:00",
                               "title": "Unavailable", "status": "unavailable"}]
    assert body["stats"] == {"blocks": 1, "open": 0, "reserved": 0, "maintenance": 0}


def test_arena_projection_shared_producer_title_cannot_disclose_a_requester():
    share, records = _arena_projection_fixture()
    body = _arena_schedule_payload(share=share, records=records[:1], owner_view=True)

    assert body["blocks"][0]["title"] == "Reserved"
    assert "PRIVATE_" not in json.dumps(body)


def test_arena_projection_owner_blocks_have_only_availability_fields():
    share, records = _arena_projection_fixture()
    body = _arena_schedule_payload(share=share, records=records, owner_view=True)

    assert len(body["blocks"]) == 2
    assert all(set(block) == {"id", "arena_name", "date", "start_time", "end_time", "title", "status"}
               for block in body["blocks"])
    assert "PRIVATE_" not in json.dumps(body)
    assert "created_by" not in body["share"]


def test_arena_projection_shared_activity_labels_use_only_structured_status():
    share, records = _arena_projection_fixture()
    for status, title in {"open": "Open", "requested": "Requested", "reserved": "Reserved",
                          "lesson": "Lesson", "maintenance": "Maintenance"}.items():
        records[0]["data"]["status"] = status
        block = _arena_schedule_payload(share=share, records=records[:1], owner_view=True)["blocks"][0]
        assert block["status"] == status
        assert block["title"] == title
        assert "PRIVATE_" not in json.dumps(block)


def test_arena_projection_unknown_or_missing_status_never_claims_open():
    share, records = _arena_projection_fixture()
    for status in (None, "", "future_status", True, {}, []):
        records[0]["data"]["status"] = status
        body = _arena_schedule_payload(share=share, records=records[:1], owner_view=True)
        assert body["blocks"][0]["status"] == "unavailable"
        assert body["blocks"][0]["title"] == "Unavailable"
        assert body["stats"]["open"] == 0
    del records[0]["data"]["status"]
    assert _arena_schedule_payload(share=share, records=records[:1], owner_view=True)["blocks"][0]["status"] == "unavailable"


def test_arena_projection_unknown_visibility_keeps_a_private_interval_unavailable():
    share, records = _arena_projection_fixture()
    for visibility in (None, "", "future_visibility", "staff_only"):
        records[0]["data"]["visibility"] = visibility
        block = _arena_schedule_payload(share=share, records=records[:1], owner_view=True)["blocks"][0]
        assert block["title"] == "Unavailable"
        assert block["status"] == "unavailable"
        assert (block["start_time"], block["end_time"]) == ("09:00", "10:00")


def test_arena_projection_absent_visibility_preserves_the_existing_shared_default():
    share, records = _arena_projection_fixture()
    del records[0]["data"]["visibility"]

    body = _arena_schedule_payload(share=share, records=records[:1], owner_view=True)

    assert body["blocks"][0]["title"] == "Reserved"
    assert body["blocks"][0]["status"] == "reserved"


def test_arena_projection_empty_means_no_intervals():
    share, _records = _arena_projection_fixture()
    body = _arena_schedule_payload(share=share, records=[], owner_view=True)

    assert body["blocks"] == []
    assert body["stats"] == {"blocks": 0, "open": 0, "reserved": 0, "maintenance": 0}


def test_arena_projection_staff_values_and_private_fields_are_unchanged():
    share, records = _arena_projection_fixture()
    body = _arena_schedule_payload(share=share, records=records, owner_view=False)

    assert body["share"] == share
    assert body["share_state"]["audience"] == "staff"
    for source, actual in zip(records, body["blocks"]):
        assert actual == {"id": source["id"], **{key: source["data"].get(key) or fallback
                         for key, fallback in (("arena_name", ""), ("title", ""), ("date", ""),
                                               ("start_time", ""), ("end_time", ""), ("rental_duration", ""),
                                               ("status", "open"), ("visibility", "shared_with_owners"),
                                               ("horse_name", ""), ("source_request_id", ""),
                                               ("owner_name", ""), ("notes", ""))}}


def test_arena_projection_sorts_without_mutating_any_source_or_share():
    share, records = _arena_projection_fixture()
    records.reverse()
    before = deepcopy((share, records))

    body = _arena_schedule_payload(share=share, records=records, owner_view=True)

    assert [block["id"] for block in body["blocks"]] == ["shared-a", "restricted-a"]
    assert (share, records) == before


def test_arena_projection_metrics_use_the_sanitized_status():
    share, records = _arena_projection_fixture()
    records[0]["data"]["status"] = "maintenance"
    records[1]["data"]["status"] = "open"

    body = _arena_schedule_payload(share=share, records=records, owner_view=True)

    assert body["stats"] == {"blocks": 2, "open": 0, "reserved": 0, "maintenance": 1}
    assert body["blocks"][1]["title"] == "Unavailable"


def test_arena_projection_restricted_activity_kind_is_not_disclosed():
    share, records = _arena_projection_fixture()
    for status in ("open", "requested", "reserved", "lesson", "maintenance", "private"):
        records[1]["data"]["status"] = status
        block = _arena_schedule_payload(share=share, records=records[1:], owner_view=True)["blocks"][0]
        assert block["status"] == "unavailable"
        assert block["title"] == "Unavailable"


def test_admin_arena_share_keeps_staff_only_and_private_fields():
    client, _db = _client({"id": "manager-1", "barn_id": "barn-1", "role": "barn_manager"})

    response = client.get("/api/arena-schedule-share")
    assert response.status_code == 200
    body = response.json()

    assert [block["id"] for block in body["blocks"]] == ["arena-shared", "arena-internal"]
    assert body["blocks"][0]["owner_name"] == "Private Owner"
    assert body["blocks"][0]["notes"] == "Internal staff handoff note"


def test_stall_card_claim_remains_local_svg_not_true_qr_encoder():
    client, _db = _client({"id": "admin-1", "barn_id": "barn-1", "role": "admin"})

    response = client.get("/api/integrations/qr-horse-id/qr-1/stall-card")
    assert response.status_code == 200
    body = response.json()

    assert body["status"] == "stall_card_ready"
    assert body["provider"] == "qr_horse_id"
    assert "<svg" in body["svg"]
    assert "true QR encoder" in body["message"]



def test_owner_location_board_shows_only_the_readers_own_horses():
    client, _db = _client({"id": "owner-1", "barn_id": "barn-1", "role": "horse_owner"})
    body = client.get("/api/barn-location-share").json()
    names = {row["horse_name"] for row in body["horse_locations"]}
    assert names == {"Juniper"}
    assert body["pastures"][0]["horse_names"] == ["Juniper"]  # Willow, another owner's horse, is left out
    other, _ = _client({"id": "owner-3", "barn_id": "barn-1", "role": "horse_owner"})
    empty = other.get("/api/barn-location-share").json()
    assert empty["stalls"] == [] and empty["pastures"] == [] and empty["horse_locations"] == []
    staff, _ = _client({"id": "manager-1", "barn_id": "barn-1", "role": "barn_manager"})
    assert {row["horse_name"] for row in staff.get("/api/barn-location-share").json()["horse_locations"]} == {"Juniper", "Willow"}



def test_owner_board_matches_the_barn_nickname_too():
    client, db = _client({"id": "owner-1", "barn_id": "barn-1", "role": "horse_owner"})
    db.horses.rows[0].update({"name": "Juniper Royale", "barn_name": "Juniper"})
    body = client.get("/api/barn-location-share").json()
    assert {row["horse_name"] for row in body["horse_locations"]} == {"Juniper"}

