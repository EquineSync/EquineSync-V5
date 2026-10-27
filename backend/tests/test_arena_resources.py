"""FF-19-R001/R002/R007/R011: arena resources, facility time and recurrence
previews (FACILITY_FEATURES=arena_resources). Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_arr"
BLOCKS = "/api/feature-modules/arena-schedule/records"


def h(user="mgr_arr", role="barn_manager"):
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}", "Content-Type": "application/json"}


def booking(**changes):
    return {"arena_name": "Indoor", "title": "Lesson", "date": "2026-11-10", "start_time": "10:00",
            "end_time": "11:00", "status": "reserved", **changes}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Arena Barn", "status": "active", "timezone": "America/New_York"})
    for uid, role in (("mgr_arr", "barn_manager"), ("own_arr", "horse_owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_resources,arena_holds")


def make(client, **body):
    return client.post("/api/arena-resources", headers=h(), json={"request_id": "req-" + body["name"].lower(), **body})


def test_without_the_switch_nothing_is_new(client, db):
    assert client.get("/api/arena-resources/capabilities", headers=h()).json() == {"enabled": False}
    assert client.get("/api/arena-resources", headers=h()).status_code == 404
    assert "resources" not in client.get("/api/arena-schedule-share", headers=h()).json()


def test_resources_are_created_once_and_edited_by_version(client, db, on):
    first = make(client, name="Indoor", booking_mode="shared_arena", capacity_limit=2)
    assert first.status_code == 200
    again = make(client, name="Indoor", booking_mode="shared_arena", capacity_limit=2)
    assert again.json()["id"] == first.json()["id"] and db.arena_resources.count_documents({}) == 1
    reused = client.post("/api/arena-resources", headers=h(),
                         json={"request_id": "req-indoor", "name": "Indoor", "booking_mode": "exclusive", "capacity_limit": None})
    assert reused.status_code == 409
    clash = client.post("/api/arena-resources", headers=h(),
                        json={"request_id": "req-other", "name": " indoor ", "booking_mode": "exclusive", "capacity_limit": None})
    assert clash.status_code == 409
    rid = first.json()["id"]
    assert client.patch(f"/api/arena-resources/{rid}", headers=h(), json={"version": 1, "capacity_limit": 3}).json()["version"] == 2
    stale = client.patch(f"/api/arena-resources/{rid}", headers=h(), json={"version": 1, "capacity_limit": 9})
    assert stale.status_code == 409 and stale.json()["detail"]["current"]["capacity_limit"] == 3
    assert make(client, name="Bad", booking_mode="shared_arena", capacity_limit=0).status_code == 422
    owner = client.post("/api/arena-resources", headers=h("own_arr", "horse_owner"),
                        json={"request_id": "req-owner", "name": "Owner", "booking_mode": "exclusive", "capacity_limit": None})
    assert owner.status_code == 403


def test_the_arena_record_decides_mode_and_limit(client, db, on):
    make(client, name="Indoor", booking_mode="exclusive", capacity_limit=None)
    assert client.post(BLOCKS, headers=h(), json={"data": booking()}).status_code == 200
    # A booking cannot declare its own way into an exclusive arena.
    held = client.post(BLOCKS, headers=h(), json={"data": booking(title="Second", booking_mode="shared_arena", capacity_limit=10)})
    assert held.status_code == 409

    make(client, name="Outdoor", booking_mode="shared_arena", capacity_limit=2)
    for title in ("A", "B"):
        assert client.post(BLOCKS, headers=h(), json={"data": booking(arena_name="Outdoor", title=title, capacity_count=1,
                                                                        capacity_limit=10)}).status_code == 200
    third = client.post(BLOCKS, headers=h(), json={"data": booking(arena_name="Outdoor", title="C", capacity_count=1, capacity_limit=10)})
    assert third.status_code == 409
    saved = db.arena_schedule_blocks.find_one({"data.title": "A"})["data"]
    assert saved["capacity_limit"] == 2 and saved["booking_mode"] == "shared_arena" and saved["timezone"] == "America/New_York"


def test_local_times_that_do_not_exist_or_repeat_are_refused_until_resolved(client, db, on):
    skipped = client.post(BLOCKS, headers=h(), json={"data": booking(date="2026-03-08", start_time="02:30", end_time="03:30")})
    assert skipped.status_code == 422 and skipped.json()["detail"]["code"] == "local_time_nonexistent"
    twice = client.post(BLOCKS, headers=h(), json={"data": booking(date="2026-11-01", start_time="01:30", end_time="03:00")})
    assert twice.status_code == 422 and twice.json()["detail"]["code"] == "local_time_ambiguous"
    chosen = client.post(BLOCKS, headers=h(), json={"data": booking(date="2026-11-01", start_time="01:30", end_time="03:00",
                                                                     start_fold="later")})
    assert chosen.status_code == 200
    assert db.arena_schedule_blocks.find_one({"data.date": "2026-11-01"})["data"]["start_instant"] == "2026-11-01T06:30:00+00:00"


def test_a_recurrence_preview_writes_nothing_and_states_its_bound(client, db, on):
    make(client, name="Indoor", booking_mode="exclusive", capacity_limit=None)
    client.post(BLOCKS, headers=h(), json={"data": booking(date="2026-11-10")})
    before = db.arena_schedule_blocks.count_documents({})
    body = {"arena_name": "Indoor", "start_time": "10:30", "end_time": "11:30", "weekdays": [1],
            "start_date": "2026-11-03", "until_date": "2026-11-24"}
    preview = client.post("/api/arena-resources/recurrence-preview", headers=h(), json=body).json()
    assert [o["date"] for o in preview["occurrences"]] == ["2026-11-03", "2026-11-10", "2026-11-17", "2026-11-24"]
    assert [o["would_save"] for o in preview["occurrences"]] == [True, False, True, True]
    assert preview["truncated"] is False and db.arena_schedule_blocks.count_documents({}) == before
    long = client.post("/api/arena-resources/recurrence-preview", headers=h(),
                       json={**body, "weekdays": [0, 1, 2, 3, 4, 5, 6], "until_date": "2027-12-31"}).json()
    assert long["count"] == long["preview_limit"] and long["truncated"] is True
    assert client.post("/api/arena-resources/recurrence-preview", headers=h("own_arr", "horse_owner"), json=body).status_code == 403
    assert client.post("/api/arena-resources/recurrence-preview", headers=h(), json={**body, "until_date": None}).status_code == 422


def test_the_board_shows_modes_limits_zone_and_unconfigured_arenas(client, db, on):
    make(client, name="Indoor", booking_mode="shared_arena", capacity_limit=4)
    client.post(BLOCKS, headers=h(), json={"data": booking(arena_name="Round pen")})
    board = client.get("/api/arena-schedule-share", headers=h()).json()
    assert board["resources"] == [{"name": "Indoor", "booking_mode": "shared_arena", "capacity_limit": 4}]
    assert board["unconfigured_arenas"] == ["Round pen"]
    assert board["timezone"] == "America/New_York" and board["timezone_configured"] is True
    caps = client.get("/api/arena-resources/capabilities", headers=h()).json()
    assert caps["enabled"] is True and caps["unconfigured_arenas"] == ["Round pen"] and "recurring_save" in caps["unavailable"]
