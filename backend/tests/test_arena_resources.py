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
    assert skipped.status_code == 409 and skipped.json()["detail"]["code"] == "local_time_nonexistent"
    twice = client.post(BLOCKS, headers=h(), json={"data": booking(date="2026-11-01", start_time="01:30", end_time="03:00")})
    assert twice.status_code == 409 and twice.json()["detail"]["code"] == "local_time_ambiguous"
    backwards = client.post(BLOCKS, headers=h(), json={"data": booking(date="2026-11-01", start_time="01:30", end_time="01:45",
                                                                        start_fold="later", end_fold="earlier")})
    assert backwards.status_code == 409 and backwards.json()["detail"]["code"] == "local_time_order"
    impossible = client.post(BLOCKS, headers=h(), json={"data": booking(date="2026-02-30")})
    assert impossible.status_code == 422 and impossible.json()["detail"]["code"] == "date_unreadable"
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


def test_each_previewed_date_says_whether_its_arena_is_set_up_now(client, db, on):
    body = {"arena_name": " indoor ", "start_time": "10:30", "end_time": "11:30", "weekdays": [1],
            "start_date": "2026-11-03", "until_date": "2026-11-10"}
    before = client.post("/api/arena-resources/recurrence-preview", headers=h(), json=body).json()
    assert [o["resource_configured"] for o in before["occurrences"]] == [False, False]
    make(client, name="Indoor", booking_mode="exclusive", capacity_limit=None)
    after = client.post("/api/arena-resources/recurrence-preview", headers=h(), json=body).json()
    assert [o["resource_configured"] for o in after["occurrences"]] == [True, True]


def test_the_board_shows_modes_limits_zone_and_unconfigured_arenas(client, db, on):
    make(client, name="Indoor", booking_mode="shared_arena", capacity_limit=4)
    client.post(BLOCKS, headers=h(), json={"data": booking(arena_name="Round pen")})
    board = client.get("/api/arena-schedule-share", headers=h()).json()
    assert board["resources"] == [{"name": "Indoor", "booking_mode": "shared_arena", "capacity_limit": 4}]
    assert board["unconfigured_arenas"] == ["Round pen"]
    assert board["timezone"] == "America/New_York" and board["timezone_configured"] is True
    caps = client.get("/api/arena-resources/capabilities", headers=h()).json()
    assert caps["enabled"] is True and caps["unconfigured_arenas"] == ["Round pen"] and "recurring_save" in caps["unavailable"]


def test_an_unconfigured_arena_gets_no_mode_or_limit_even_without_holds(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_resources")
    assert client.post(BLOCKS, headers=h(), json={"data": booking(arena_name="Field", booking_mode="group_lesson")}).status_code == 200
    second = client.post(BLOCKS, headers=h(), json={"data": booking(arena_name="Field", title="B", booking_mode="shared_arena",
                                                                     capacity_count=1, capacity_limit=5)})
    assert second.status_code == 409
    assert db.arena_schedule_blocks.find_one({"data.arena_name": "Field"})["data"]["resource_configured"] is False


def test_spacing_does_not_split_an_arena(client, db, on):
    make(client, name="Indoor Arena", booking_mode="exclusive", capacity_limit=None)
    assert client.post(BLOCKS, headers=h(), json={"data": booking(arena_name="Indoor Arena")}).status_code == 200
    assert client.post(BLOCKS, headers=h(), json={"data": booking(arena_name="indoor   arena ", title="B")}).status_code == 409


def test_an_edited_booking_is_classified_against_the_arena_record(client, db, on):
    make(client, name="Indoor", booking_mode="exclusive", capacity_limit=None)
    assert client.post(BLOCKS, headers=h(), json={"data": booking()}).status_code == 200
    later = client.post(BLOCKS, headers=h(), json={"data": booking(title="Later", start_time="12:00", end_time="13:00")}).json()
    moved = client.patch(f"{BLOCKS}/{later['id']}", headers=h(), json={"data": {"start_time": "10:30", "end_time": "11:30"}})
    assert moved.status_code == 409
    cleared = client.patch(f"{BLOCKS}/{later['id']}", headers=h(), json={"data": {"start_time": "14:00", "end_time": "15:00"}})
    assert cleared.status_code == 200, cleared.text
    assert db.arena_schedule_blocks.find_one({"id": later["id"]})["data"]["start_instant"] == "2026-11-10T19:00:00+00:00"


def test_an_owner_request_in_the_repeated_hour_stays_for_review(client, db, on):
    db.horses.insert_one({"id": "horse_arr", "barn_id": BARN, "name": "Comet", "status": "active", "owner_user_id": "own_arr"})
    request = {"horse_id": "horse_arr", "type": "arena_use", "details": "Early ride", "arena_name": "Indoor",
               "requested_date": "2026-11-01", "requested_time": "01:30", "rental_duration": "1_hour"}
    created = client.post("/api/service-requests", headers=h("own_arr", "horse_owner"), json=request)
    assert created.status_code == 200, created.text
    approved = client.post(f"/api/service-requests/{created.json()['id']}/approve", headers=h())
    assert approved.status_code == 409
    assert db.service_requests.find_one({"id": created.json()["id"]})["status"] == "pending"
    assert db.arena_schedule_blocks.count_documents({}) == 0


def test_a_retired_arena_frees_its_name_and_counts_as_unconfigured(client, db, on):
    first = make(client, name="Indoor", booking_mode="exclusive", capacity_limit=None).json()
    client.post(BLOCKS, headers=h(), json={"data": booking()})
    assert client.patch(f"/api/arena-resources/{first['id']}", headers=h(), json={"version": 1, "active": False}).status_code == 200
    assert client.get("/api/arena-resources/capabilities", headers=h()).json()["unconfigured_arenas"] == ["Indoor"]
    assert client.get("/api/arena-schedule-share", headers=h()).json()["unconfigured_arenas"] == ["Indoor"]
    again = client.post("/api/arena-resources", headers=h(),
                        json={"request_id": "req-indoor-2", "name": "Indoor", "booking_mode": "shared_arena", "capacity_limit": 3})
    assert again.status_code == 200 and again.json()["id"] != first["id"]
    owner_caps = client.get("/api/arena-resources/capabilities", headers=h("own_arr", "horse_owner")).json()
    assert owner_caps["enabled"] is True and "unconfigured_arenas" not in owner_caps


def test_a_create_replayed_after_an_edit_returns_the_same_arena(client, db, on):
    first = make(client, name="Indoor", booking_mode="exclusive", capacity_limit=None).json()
    client.patch(f"/api/arena-resources/{first['id']}", headers=h(), json={"version": 1, "capacity_limit": 4})
    again = make(client, name="Indoor", booking_mode="exclusive", capacity_limit=None)
    assert again.status_code == 200 and again.json()["id"] == first["id"] and again.json()["capacity_limit"] == 4
    assert "replayed" not in again.json()


def test_the_preview_counts_primary_barn_rows_with_no_barn_id(client, isolated_app_database, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_resources,arena_holds")
    db = isolated_app_database
    db.users.insert_one({"id": "mgr_pri", "email": "mgr_pri@example.test", "full_name": "P", "role": "barn_manager",
                         "barn_id": "primary", "email_verified": True, "account_status": "active", "role_status": "active"})
    db.arena_schedule_blocks.insert_one({"id": "legacy", "barn_id": None, "data": booking(date="2026-11-03")})
    headers = {"Authorization": f"Bearer {create_token('mgr_pri', 'barn_manager', 'primary')}"}
    preview = client.post("/api/arena-resources/recurrence-preview", headers=headers,
                          json={"arena_name": "Indoor", "start_time": "10:30", "end_time": "11:30", "weekdays": [1],
                                "start_date": "2026-11-03", "until_date": "2026-11-03"}).json()
    assert preview["occurrences"][0]["would_save"] is False


def test_a_shared_arena_needs_a_limit_and_a_used_name_cannot_be_renamed(client, db, on):
    assert make(client, name="Open", booking_mode="shared_arena", capacity_limit=None).status_code == 422
    first = make(client, name="Indoor", booking_mode="exclusive", capacity_limit=None).json()
    assert client.patch(f"/api/arena-resources/{first['id']}", headers=h(), json={"version": 1, "booking_mode": "shared_arena"}).status_code == 422
    client.post(BLOCKS, headers=h(), json={"data": booking()})
    renamed = client.patch(f"/api/arena-resources/{first['id']}", headers=h(), json={"version": 1, "name": "Indoor Arena"})
    assert renamed.status_code == 409 and renamed.json()["detail"]["code"] == "arena_in_use"
    spare = make(client, name="Spare", booking_mode="exclusive", capacity_limit=None).json()
    assert client.patch(f"/api/arena-resources/{spare['id']}", headers=h(), json={"version": 1, "name": "Spare Ring"}).status_code == 200


def test_a_booking_that_runs_past_midnight_is_not_a_clock_change(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_resources")
    make(client, name="Indoor", booking_mode="exclusive", capacity_limit=None)
    late = client.post(BLOCKS, headers=h(), json={"data": booking(start_time="23:30", end_time="00:30")})
    assert late.status_code == 200, late.text


def test_the_owner_approval_preflight_uses_the_arena_record(db, on):
    # The notice/portal editor commands check availability before claiming a
    # receipt; with the switch on that check is the admission's own.
    import asyncio
    import os
    from motor.motor_asyncio import AsyncIOMotorClient
    from core.service_editor_commands import check_arena_availability

    async def run():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        adb = mongo[os.environ["DB_NAME"]]
        try:
            await adb.arena_resources.insert_one({"id": "arena_x", "barn_id": BARN, "name": "Indoor", "name_key": "indoor",
                                                  "booking_mode": "shared_arena", "capacity_limit": 4, "active": True, "version": 1})
            await adb.arena_schedule_blocks.insert_one({"id": "b1", "barn_id": BARN, "data": booking(capacity_count=1)})
            ok = await check_arena_availability(adb, BARN, {**booking(capacity_count=1), "source_request_id": "sr1"})
            assert ok["conflict_state"] == "allowed_overlap" and ok["capacity_limit"] == 4
            with pytest.raises(Exception) as held:
                await check_arena_availability(adb, BARN, {**booking(date="2026-11-01", start_time="01:30", end_time="02:30"),
                                                           "source_request_id": "sr2"})
            assert held.value.status_code == 409
        finally:
            mongo.close()
    asyncio.run(run())
