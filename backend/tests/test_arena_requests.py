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


def test_a_linked_booking_stays_editable_after_its_lesson_is_cancelled(client, db, on):
    made = client.post(BLOCKS, headers=h(), json={"data": booking(lesson_id="lesson_1")}).json()
    db.lessons.update_one({"id": "lesson_1"}, {"$set": {"status": "cancelled", "cancelled": True}})
    edited = client.patch(f"{BLOCKS}/{made['id']}", headers=h(), json={"data": {"status": "lesson"}})
    assert edited.status_code == 200, edited.text
    assert edited.json()["data"]["lesson_start"] == "2026-11-10T10:00:00+00:00"
    relinked = client.patch(f"{BLOCKS}/{made['id']}", headers=h(), json={"data": {"lesson_id": "lesson_gone"}})
    assert relinked.status_code == 422
    cleared = client.patch(f"{BLOCKS}/{made['id']}", headers=h(), json={"data": {"lesson_id": ""}})
    assert cleared.status_code == 200 and "lesson_id" not in cleared.json()["data"] and "lesson_start" not in cleared.json()["data"]
    assert client.get("/api/arena-schedule-share", headers=h()).json()["lesson_links"] is True


def test_a_stale_schedule_edit_is_refused_before_its_receipt_and_the_review_shows_the_current_booking(client, db, on):
    # The workspace editor refuses a stale edit in its preflight (no held
    # receipt); its review read is where the current booking is shown.
    made = client.post(BLOCKS, headers=h(), json={"data": booking()}).json()
    stale = client.get("/api/editor-sources/workspace_module", params={"subject_id": "arena-schedule"}, headers=h()).json()["source_version"]
    client.patch(f"{BLOCKS}/{made['id']}", headers=h(), json={"data": {"title": "Changed meanwhile"}})
    body = {"request_id": "stale-edit-0001", "base_version": stale,
            "context": {"subject_id": "arena-schedule", "record_id": None, "source_version": "everyday-editor:v1"},
            "data": {"target_id": made["id"], "data": {"status": "lesson"}}}
    refused = client.post("/api/editor-commands/workspace_module/update", headers=h(), json=body)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "editor_command_rejected"
    review = client.get("/api/editor-sources/workspace_module", params={"subject_id": "arena-schedule", "review": True}, headers=h()).json()
    assert any(row["values"].get("title") == "Changed meanwhile" for row in review["review"])


# ---- the lesson start on a booking is derived, and renewed when staff move the booking (Training, 31 Oct) ----

def test_moving_the_booking_renews_its_link_to_a_rescheduled_lesson(client, db, on):
    made = client.post(BLOCKS, headers=h(), json={"data": booking(lesson_id="lesson_1")}).json()
    db.lessons.update_one({"id": "lesson_1"}, {"$set": {"start_time": "2026-11-12T14:00:00+00:00"}})  # rescheduled
    retitled = client.patch(f"{BLOCKS}/{made['id']}", headers=h(), json={"data": {"title": "Renamed"}})
    assert retitled.status_code == 200
    # An unrelated edit never claims the booking was moved to the lesson's new time.
    assert retitled.json()["data"]["lesson_start"] == "2026-11-10T10:00:00+00:00"
    moved = client.patch(f"{BLOCKS}/{made['id']}", headers=h(),
                         json={"data": {"date": "2026-11-12", "start_time": "14:00", "end_time": "15:00"}})
    assert moved.status_code == 200, moved.text
    assert moved.json()["data"]["lesson_start"] == "2026-11-12T14:00:00+00:00"  # renewed by the move
    # Moved again after the lesson was cancelled: the link stays as it was and never locks the booking.
    db.lessons.update_one({"id": "lesson_1"}, {"$set": {"status": "cancelled", "cancelled": True}})
    again = client.patch(f"{BLOCKS}/{made['id']}", headers=h(), json={"data": {"start_time": "15:00", "end_time": "16:00"}})
    assert again.status_code == 200 and again.json()["data"]["lesson_start"] == "2026-11-12T14:00:00+00:00"


def test_a_client_never_sets_the_lesson_start(client, db, on):
    forged = "2030-01-01T00:00:00+00:00"
    made = client.post(BLOCKS, headers=h(), json={"data": booking(lesson_id="lesson_1", lesson_start=forged)})
    assert made.status_code == 200 and made.json()["data"]["lesson_start"] == "2026-11-10T10:00:00+00:00"
    kept = client.patch(f"{BLOCKS}/{made.json()['id']}", headers=h(), json={"data": {"lesson_start": forged}})
    assert kept.status_code == 200 and kept.json()["data"]["lesson_start"] == "2026-11-10T10:00:00+00:00"
    # A link stored unchecked (before the switch) never keeps a client start when edited with the switch on.
    db.arena_schedule_blocks.update_one({"id": made.json()["id"]}, {"$unset": {"data.lesson_start": ""}})
    edited = client.patch(f"{BLOCKS}/{made.json()['id']}", headers=h(), json={"data": {"lesson_start": forged, "title": "x"}})
    assert edited.status_code == 200 and "lesson_start" not in edited.json()["data"]
    assert any(ix.get("name") == "arena_block_lesson" for ix in db.arena_schedule_blocks.list_indexes())


def test_without_the_switch_the_lesson_start_is_not_stored(client, db):
    made = client.post(BLOCKS, headers=h(), json={"data": booking(lesson_id="lesson_1", lesson_start="2030-01-01T00:00:00+00:00")})
    assert made.status_code == 200 and "lesson_start" not in made.json()["data"]


def test_the_first_linked_booking_builds_the_lesson_index_outside_its_transaction(client, db, on):
    # On a database without the index, the build must not wait behind the admission's own transaction.
    import time
    from core import arena_requests
    client.post(BLOCKS, headers=h(), json={"data": booking(title="warm")})  # the collection exists with a row
    if any(ix.get("name") == "arena_block_lesson" for ix in db.arena_schedule_blocks.list_indexes()):
        db.arena_schedule_blocks.drop_index("arena_block_lesson")
    arena_requests._indexed.clear()
    started = time.monotonic()
    made = client.post(BLOCKS, headers=h(), json={"data": booking(lesson_id="lesson_1", start_time="12:00", end_time="13:00")})
    assert made.status_code == 200, made.text
    assert time.monotonic() - started < 15  # a stall behind the transaction lasts until its 60 s limit
    assert any(ix.get("name") == "arena_block_lesson" for ix in db.arena_schedule_blocks.list_indexes())


def test_a_failed_lesson_index_build_never_blocks_a_booking(client, db, on, monkeypatch):
    from pymongo.errors import OperationFailure
    from core import arena_requests

    async def boom(_db):
        raise OperationFailure("index build failed")
    monkeypatch.setattr(arena_requests, "ensure_indexes", boom)
    made = client.post(BLOCKS, headers=h(), json={"data": booking(lesson_id="lesson_1", start_time="14:00", end_time="15:00")})
    assert made.status_code == 200, made.text  # the index only speeds up reads


def test_a_refused_lesson_on_the_form_releases_its_input_and_a_good_one_saves(client, db, on):
    """The form claims a receipt first: a refusal that held it would lock the form with nothing saved."""
    row = {"arena_name": "Indoor", "title": "Lesson block", "date": "2026-12-01", "start_time": "10:00", "end_time": "11:00",
           "status": "lesson", "lesson_id": "no_such_lesson"}
    out = client.post("/api/feature-modules/arena-schedule/records", headers={**h(), "X-Editor-Request-ID": "req-arena-0001"}, json={"data": row})
    assert out.status_code == 422 and out.json()["code"] == "quick_add_rejected"
    assert db.quick_add_command_receipts.count_documents({}) == 0 and db.arena_schedule_blocks.count_documents({}) == 0
    db.lessons.insert_one({"id": "les_form", "barn_id": BARN, "start_time": "2026-12-01T10:00:00+00:00", "status": "scheduled"})
    saved = client.post("/api/feature-modules/arena-schedule/records", headers={**h(), "X-Editor-Request-ID": "req-arena-0002"},
                        json={"data": {**row, "lesson_id": "les_form"}})
    assert saved.status_code == 200, saved.text
    stored = db.arena_schedule_blocks.find_one({})["data"]
    assert (stored["lesson_id"], stored["lesson_start"], stored["status"]) == ("les_form", "2026-12-01T10:00:00+00:00", "lesson")


def edit_block(client, block_id, data, rid, *, version=None, headers=None):
    headers = headers or h()
    version = version or client.get("/api/editor-sources/workspace_module", params={"subject_id": "arena-schedule"}, headers=headers).json()["source_version"]
    return client.post("/api/editor-commands/workspace_module/update", headers=headers, json={
        "request_id": rid, "base_version": version,
        "context": {"subject_id": "arena-schedule", "record_id": None, "source_version": "everyday-editor:v1"},
        "data": {"target_id": block_id, "data": data}})


def change_lesson(client, block_id, lesson_id, rid):
    return edit_block(client, block_id, {"lesson_id": lesson_id}, rid)


def test_the_editor_links_a_lesson_to_an_existing_block_and_clears_it(client, db, on):
    made = client.post(BLOCKS, headers=h(), json={"data": booking()}).json()
    linked = change_lesson(client, made["id"], "lesson_1", "link-lesson-0001")
    assert linked.status_code == 200, linked.text
    stored = db.arena_schedule_blocks.find_one({"id": made["id"]})["data"]
    assert (stored["lesson_id"], stored["lesson_start"]) == ("lesson_1", "2026-11-10T10:00:00+00:00")
    cleared = change_lesson(client, made["id"], "", "link-lesson-0002")
    assert cleared.status_code == 200, cleared.text
    stored = db.arena_schedule_blocks.find_one({"id": made["id"]})["data"]
    assert "lesson_id" not in stored and "lesson_start" not in stored


def test_a_lesson_refused_by_the_editor_holds_no_receipt_and_changes_nothing(client, db, on):
    made = client.post(BLOCKS, headers=h(), json={"data": booking()}).json()
    refused = change_lesson(client, made["id"], "lesson_gone", "link-lesson-0003")
    assert refused.status_code == 422, refused.text
    assert db.registered_editor_command_receipts.count_documents({}) == 0
    assert "lesson_id" not in db.arena_schedule_blocks.find_one({"id": made["id"]})["data"]
    assert change_lesson(client, made["id"], "lesson_other", "link-lesson-0004").status_code == 422  # another barn's
    assert change_lesson(client, made["id"], "lesson_1", "link-lesson-0005").status_code == 200       # the form isn't stuck


def test_a_conflict_is_refused_before_the_receipt_with_its_reason_and_the_next_action_works(client, db):
    # classify's refusals used to come after the claim: the editor held the attempt, so every later row action replayed it.
    client.post(BLOCKS, headers=h(), json={"data": booking()})
    other = client.post(BLOCKS, headers=h(), json={"data": booking(start_time="12:00", end_time="13:00")}).json()
    refused = edit_block(client, other["id"], {"start_time": "10:00", "end_time": "11:00"}, "conflict-0001")
    assert refused.status_code == 409, refused.text
    detail = refused.json()["detail"]
    assert detail["code"] == "editor_command_rejected"
    assert detail["message"] == "This overlaps another block in this arena."
    assert db.registered_editor_command_receipts.count_documents({}) == 0
    assert db.arena_schedule_blocks.find_one({"id": other["id"]})["data"]["start_time"] == "12:00"
    moved = edit_block(client, other["id"], {"status": "maintenance"}, "conflict-0002")
    assert moved.status_code == 200, moved.text


def test_a_row_status_is_refused_cleanly_beside_a_booking_with_unreadable_times(client, db, monkeypatch):
    # The way a row action meets this today: a row can't change its times, but the day can hold an old untimed block.
    monkeypatch.setenv("FACILITY_FEATURES", "arena_holds")
    made = client.post(BLOCKS, headers=h(), json={"data": booking()}).json()
    db.arena_schedule_blocks.insert_one({"id": "old_block", "barn_id": BARN, "data": booking(start_time="", end_time="")})
    refused = edit_block(client, made["id"], {"status": "maintenance"}, "conflict-0003")
    assert refused.status_code == 409, refused.text
    assert "no usable times" in refused.json()["detail"]["message"]
    assert db.registered_editor_command_receipts.count_documents({}) == 0
    assert db.arena_schedule_blocks.find_one({"id": made["id"]})["data"]["status"] == "reserved"


def test_each_refusal_says_what_is_true(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_holds")
    first = client.post(BLOCKS, headers=h(), json={"data": booking()})
    assert first.status_code == 200, first.text
    message = lambda **changes: client.post(BLOCKS, headers=h(), json={"data": booking(**changes)}).json()["detail"]["message"]
    assert message() == "This overlaps another block in this arena."
    assert "no usable limit" in message(booking_mode="shared_arena")
    assert message(date="2026-11-11", start_time="", end_time="") == "This block's start or end time is missing or out of order."
    assert message(date="2026-11-11", start_time="11:00", end_time="10:00") == "This block's start or end time is missing or out of order."


UNCHECKED = "this arena's limit can't be checked because a count or a time is missing."


def other_block(**changes):
    return {"id": "other", "data": booking(title="Vet: private note", **changes)}


@pytest.mark.parametrize("extra, rows, holds, expected", [
    ({"capacity_limit": 5}, [], False, "This arena's limit can't be checked because a count or a time is missing."),
    ({"capacity_limit": 5, "capacity_count": 6}, [], False, "This goes over this arena's limit of 5."),
    ({"capacity_limit": 5, "capacity_count": 6, "booking_mode": "shared_arena"}, [other_block()], False,
     "This goes over this arena's limit of 5."),                                   # already over: a missing count changes nothing
    ({"capacity_limit": 5}, [other_block()], False, f"This overlaps another block, and {UNCHECKED}"),  # both, not just the limit
    ({}, [other_block()], False, "This overlaps another block in this arena."),
    ({"capacity_limit": 5, "capacity_count": 2, "start_time": ""}, [], False,
     "This arena's limit can't be checked because a count or a time is missing."),  # holds off: the time is the cause
    ({"capacity_limit": 5, "start_time": ""}, [], True, "This block's start or end time is missing or out of order."),
])
def test_each_limit_refusal_is_true_of_its_case_and_never_names_the_other_block(extra, rows, holds, expected, monkeypatch):
    from core import arena_admission
    from routes.backlog import _classify_arena_conflicts
    monkeypatch.setenv("FACILITY_FEATURES", "arena_holds" if holds else "")
    conflict = _classify_arena_conflicts({**booking(), **extra}, rows)
    assert conflict["requires_review"]
    text = arena_admission.refusal_text(conflict)
    assert text == expected and "private note" not in text


def test_a_time_that_does_not_exist_is_refused_before_the_receipt(client, db, monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "arena_resources,arena_holds")
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": "America/New_York"}})
    made = client.post(BLOCKS, headers=h(), json={"data": booking(date="2026-03-08", start_time="04:00", end_time="05:00")}).json()
    refused = edit_block(client, made["id"], {"start_time": "02:30"}, "conflict-0004")
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "editor_command_rejected"
    assert "does not exist" in refused.json()["detail"]["message"]
    assert db.registered_editor_command_receipts.count_documents({}) == 0
    assert edit_block(client, made["id"], {"status": "maintenance"}, "conflict-0005").status_code == 200


def test_manager_relocates_existing_linked_booking_and_guardian_reads_new_arena(client, db, on):
    from datetime import datetime, timedelta, timezone

    day = (datetime.now(timezone.utc).date() + timedelta(days=3)).isoformat()
    start = day + "T10:00:00+00:00"
    db.barns.update_one({"id":BARN}, {"$set":{"timezone":"UTC"}})
    db.users.insert_one({"id":"family", "role":"parent", "barn_id":BARN, "account_status":"active",
                         "role_status":"active", "email_verified":True, "minor_status":"adult", "full_name":"Test Guardian"})
    db.student_profiles.insert_one({"id":"child","barn_id":BARN,"minor_status":"minor_13_to_17"})
    db.riders.insert_one({"id":"rider","barn_id":BARN,"student_profile_id":"child","minor_status":"minor_13_to_17","full_name":"Test Rider"})
    db.guardian_links.insert_one({"id":"link", "barn_id":BARN, "guardian_user_id":"family", "student_profile_id":"child",
                                  "status":"active", "consent_status":"granted", "authority_scopes":["LESSON_PARTICIPATION"]})
    db.lessons.update_one({"id":"lesson_1"}, {"$set":{"rider_id":"rider","trainer_id":"trainer",
                          "start_time":start,"duration_min":60,"location_name":"Original ring"}})
    db.lesson_booking_requests.insert_one({"id":"approved-request", "barn_id":BARN, "status":"approved",
                                           "lesson_id":"lesson_1","rider_id":"rider","decided_at":"2026-01-01T10:00:00Z"})
    approved = db.lesson_booking_requests.find_one({"id":"approved-request"})
    original_lesson = db.lessons.find_one({"id":"lesson_1"})
    family = h("family","parent")

    def family_arena():
        listed = client.get("/api/my-lessons", headers=family)
        assert listed.status_code == 200, listed.text
        lesson = next(row for row in listed.json()["lessons"] if row["id"] == "lesson_1")
        prep = client.get("/api/my-lessons/lesson_1/preparation", headers=family)
        assert prep.status_code == 200, prep.text
        facts = prep.json()["preparation"]["facts"]
        assert lesson["location_source"] == facts["location_source"] == "arena_booking"
        assert lesson["location_name"] == facts["location_name"]
        return lesson["location_name"]

    def source_version():
        return client.get("/api/editor-sources/workspace_module", params={"subject_id":"arena-schedule"}, headers=h()).json()["source_version"]

    made = client.post(BLOCKS, headers=h(), json={"data":booking(date=day, lesson_id="lesson_1")})
    assert made.status_code == 200, made.text
    block_id = made.json()["id"]
    original = db.arena_schedule_blocks.find_one({"id":block_id})
    assert original["data"]["lesson_start"] == start and family_arena() == "Indoor"
    def manager_booking():
        schedule = client.get("/api/feature-modules/arena-schedule", headers=h())
        assert schedule.status_code == 200, schedule.text
        return next(row["data"] for row in schedule.json()["records"] if row["id"] == block_id)

    board = client.get("/api/arena-schedule-share", headers=h())
    assert board.status_code == 200 and board.json()["lesson_links"] is True
    row = manager_booking()
    assert (row["arena_name"], row["lesson_id"], row["lesson_start"]) == ("Indoor", "lesson_1", start)
    before = source_version()
    busy = client.post(BLOCKS, headers=h(), json={"data":booking(arena_name="Busy ring", date=day)})
    assert busy.status_code == 200, busy.text
    stale = edit_block(client, block_id, {"arena_name":"South ring"}, "stale-relocate-01", version=before)
    assert stale.status_code == 409 and "changed" in stale.text
    conflict = edit_block(client, block_id, {"arena_name":"Busy ring"}, "conflict-relocate-01")
    assert conflict.status_code == 409 and "overlaps" in conflict.text
    denied = edit_block(client, block_id, {"arena_name":"South ring"}, "family-relocate-01", version=source_version(), headers=family)
    assert denied.status_code == 403, denied.text
    assert db.arena_schedule_blocks.find_one({"id":block_id}) == original
    assert family_arena() == "Indoor"

    command = {"arena_name":"South ring"}
    current = source_version()
    saved = edit_block(client, block_id, command, "manager-relocate-01", version=current)
    assert saved.status_code == 200, saved.text
    moved = db.arena_schedule_blocks.find_one({"id":block_id})
    assert moved["data"]["arena_name"] == manager_booking()["arena_name"] == family_arena() == "South ring"
    for key in ("lesson_id","lesson_start","date","start_time","end_time","status"):
        assert moved["data"][key] == original["data"][key]
    assert edit_block(client, block_id, command, "manager-relocate-01", version=current).status_code == 200
    assert db.arena_schedule_blocks.find_one({"id":block_id}) == moved
    assert db.lessons.find_one({"id":"lesson_1"}) == original_lesson
    assert db.lesson_booking_requests.find_one({"id":"approved-request"}) == approved
