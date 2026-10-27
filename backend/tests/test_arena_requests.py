"""FF-19-R005/R009/R010 (FACILITY_FEATURES=arena_requests): lesson links on
bookings, barn-owner schedule access, and change detail on a stale edit.
Real app and MongoDB."""
from __future__ import annotations

import asyncio
import os

import pytest

from core.auth import create_token

BARN = "barn_arq"
BLOCKS = "/api/feature-modules/arena-schedule/records"


def h(user="mgr_arq", role="barn_manager"):
    return {"Authorization": f"Bearer {create_token(user, role, BARN)}", "Content-Type": "application/json"}


def booking(**changes):
    return {"arena_name": "Indoor", "title": "Lesson", "date": "2026-11-10", "start_time": "10:00",
            "end_time": "11:00", "status": "reserved", **changes}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Request Barn", "status": "active"})
    for uid, role in (("mgr_arq", "barn_manager"), ("bo_arq", "barn_owner"), ("own_arq", "horse_owner")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.lessons.insert_one({"id": "lesson_1", "barn_id": BARN, "start_time": "2026-11-10T10:00:00+00:00", "status": "scheduled"})
    db.lessons.insert_one({"id": "lesson_gone", "barn_id": BARN, "start_time": "2026-11-10T12:00:00+00:00", "status": "cancelled"})
    db.lessons.insert_one({"id": "lesson_other", "barn_id": "elsewhere", "start_time": "2026-11-10T10:00:00+00:00"})
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_requests")


def test_without_the_switch_a_lesson_id_is_just_data(client, db):
    made = client.post(BLOCKS, headers=h(), json={"data": booking(lesson_id="lesson_other")})
    assert made.status_code == 200 and "lesson_start" not in made.json()["data"]
    assert "lesson_id" not in client.get("/api/arena-schedule-share", headers=h()).json()["blocks"][0]


def test_a_booking_names_a_current_lesson_in_this_barn(client, db, on):
    for bad in ("lesson_other", "lesson_gone", "nope"):
        refused = client.post(BLOCKS, headers=h(), json={"data": booking(lesson_id=bad)})
        assert refused.status_code == 422 and refused.json()["detail"]["code"] == "lesson_unavailable"
    made = client.post(BLOCKS, headers=h(), json={"data": booking(lesson_id="lesson_1")})
    assert made.status_code == 200 and made.json()["data"]["lesson_start"] == "2026-11-10T10:00:00+00:00"
    staff = client.get("/api/arena-schedule-share", headers=h()).json()["blocks"][0]
    assert staff["lesson_id"] == "lesson_1"
    client.post("/api/arena-schedule-share", headers=h(), json={"enabled": True, "title": "Arena Schedule", "note": ""})
    owner = client.get("/api/arena-schedule-share", headers=h("own_arq", "horse_owner")).json()["blocks"][0]
    assert "lesson_id" not in owner


def test_a_barn_owner_sees_their_schedule(client, db):
    assert client.get("/api/arena-schedule-share", headers=h("bo_arq", "barn_owner")).status_code == 200


def test_a_stale_edit_says_what_changed(client, db, on):
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import arena_admission
    made = client.post(BLOCKS, headers=h(), json={"data": booking()}).json()
    stale = db.arena_schedule_blocks.find_one({"id": made["id"]}, {"_id": 0})
    assert client.patch(f"{BLOCKS}/{made['id']}", headers=h(), json={"data": {"title": "Moved lesson", "start_time": "10:30", "end_time": "11:30"}}).status_code == 200

    async def run():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            with pytest.raises(Exception) as changed:
                await arena_admission.update(mongo[os.environ["DB_NAME"]], stale, {"data": {**stale["data"], "notes": "x"}})
            return changed.value
        finally:
            mongo.close()
    error = asyncio.run(run())
    assert error.status_code == 409
    assert error.detail["changed_fields"] == ["end_time", "start_time", "title"]
    assert error.detail["current"]["data"]["title"] == "Moved lesson"
