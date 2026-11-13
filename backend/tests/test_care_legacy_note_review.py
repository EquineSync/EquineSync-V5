"""Owner transparency T5: barn management reviews the notes written before owners could read them.

Founder Q4 (31 Oct 2026 18:21Z) and the lead's rules (1 Nov 2026): release one, release all (the confirmed count is
checked again on the server), or move a task event's note to a staff note; a daily check's and an alert's notes are
released, never moved (the direct owner already reads them). Every action is audited first. Off unless both
CARE_NOTES_RELEASE_FROM and CARE_NOTES_REVIEW_ENABLED are on. Real local MongoDB (the queries use $or, $lt, $exists).
"""
import asyncio
import os
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

import task_engine
from core import care_note_release
from routes.care_note_review import build_router
from test_input_recovery import _require_local_test_mongo

pytestmark = pytest.mark.requires_mongo

BEFORE, AFTER = "2026-10-30T09:00:00+00:00", "2026-11-02T09:00:00+00:00"
RELEASE_FROM = "2026-11-01T00:00:00+00:00"
MANAGER = {"id": "mgr", "role": "barn_manager", "barn_id": "barn", "full_name": "Manager"}
GROOM = {"id": "groom", "role": "groom", "barn_id": "barn"}
TRAINER = {"id": "coach", "role": "trainer", "barn_id": "barn"}
# The 14-day release reads the clock (care_note_release and care_note_review._auto_released). Pinned inside the 14 days
# so these tests mean the same thing on any day; the tests about after the 14 days say so themselves.
INSIDE_THE_FOURTEEN_DAYS = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)


def _clock_at(monkeypatch, when):
    from core import care_note_review
    monkeypatch.setattr(care_note_release, "datetime", type("PinnedDatetime", (datetime,), {
        "now": staticmethod(lambda tz=None: when)}))
    real = care_note_review._auto_released   # the real rule, read at a fixed moment (leases keep the real clock)
    monkeypatch.setattr(care_note_review, "_auto_released", lambda now=None: real(now or when))


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", RELEASE_FROM)
    monkeypatch.setenv("CARE_NOTES_REVIEW_ENABLED", "1")
    monkeypatch.setenv("CARE_STAFF_NOTES_ENABLED", "1")
    _clock_at(monkeypatch, INSIDE_THE_FOURTEEN_DAYS)


def run(check):
    uri = os.environ["MONGO_URL"]; _require_local_test_mongo(uri)

    async def main():
        connection = AsyncIOMotorClient(uri, directConnection=True, serverSelectionTimeoutMS=3000)
        name = "equinesync_legacy_review_" + uuid4().hex[:16]
        try:
            await check(connection[name])
        finally:
            await connection.drop_database(name)
            connection.close()
    asyncio.run(main())


def _ev(eid, event_type, category, at, horses=("h1",), **snap):
    return {"id": eid, "tenant_id": "default", "barn_id": "barn", "subject_horse_ids": list(horses),
            "event_type": event_type, "category": category, "actor_user_id": "groom", "occurred_at": at,
            "payload_snapshot": snap}


async def seed(db):
    await db.horses.insert_many([{"id": "h1", "barn_id": "barn", "name": "Comet"},
                                 {"id": "h2", "barn_id": "barn", "name": "Juno"}])
    await db.horse_daily_check_logs.insert_many([
        {"id": "c-old", "barn_id": "barn", "horse_id": "h1", "check_type": "general", "status": "ok",
         "notes": "PRIVATE older check note", "created_at": BEFORE, "checked_at": BEFORE},
        {"id": "c-new", "barn_id": "barn", "horse_id": "h1", "check_type": "general", "status": "ok",
         "notes": "Written after", "created_at": AFTER, "checked_at": AFTER},
        {"id": "c-ai", "barn_id": "barn", "horse_id": "h2", "check_type": "general", "status": "ok",
         "notes": "AI quote", "created_at": AFTER, "checked_at": AFTER, "ai_care_review": {"source_job_id": "j"}},
        {"id": "c-flags", "barn_id": "barn", "horse_id": "h1", "check_type": "feed", "status": "ok",
         "notes": None, "payload": {"feed": {"given": True}}, "created_at": BEFORE, "checked_at": BEFORE},
        {"id": "c-other-barn", "barn_id": "elsewhere", "horse_id": "hx", "check_type": "general", "status": "ok",
         "notes": "Not ours", "created_at": BEFORE, "checked_at": BEFORE}])
    await db.horse_ledger_alerts.insert_many([
        {"id": "a-old", "barn_id": "barn", "horse_id": "h1", "alert_type": "water", "status": "closed",
         "first_seen_at": BEFORE, "closed_at": BEFORE, "resolution_note": "PRIVATE older resolution"},
        {"id": "a-none", "barn_id": "barn", "horse_id": "h1", "alert_type": "water", "status": "open",
         "first_seen_at": BEFORE, "closed_at": None, "resolution_note": None, "triggers": ["water_low"]}])
    await db.task_events.insert_many([
        _ev("e-turnout", "task.skipped", "stall_clean", BEFORE, ("h1", "h2"), title="Stall", notes="PRIVATE older event note"),
        _ev("e-feed", "task.completed", "feed", BEFORE, notes="Owners always read this"),
        _ev("e-blank", "task.skipped", "stall_clean", BEFORE, title="Stall"),
        _ev("e-created", "task.created", "stall_clean", BEFORE, notes="Scheduling is not a record of care"),
        _ev("e-new", "task.skipped", "stall_clean", AFTER, notes="Written after")])


def app_for(db, user):
    app = FastAPI()

    async def current():
        return user
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def test_nothing_is_reachable_until_both_switches_are_on(_require_mongo, monkeypatch):
    async def check(db):
        await seed(db)
        for env in ({}, {"CARE_NOTES_RELEASE_FROM": RELEASE_FROM}, {"CARE_NOTES_REVIEW_ENABLED": "1"}):
            for key in ("CARE_NOTES_RELEASE_FROM", "CARE_NOTES_REVIEW_ENABLED"):
                monkeypatch.delenv(key, raising=False)
            for key, value in env.items():
                monkeypatch.setenv(key, value)
            async with app_for(db, MANAGER) as client:
                assert (await client.get("/api/care/legacy-notes")).status_code == 404, env
    run(check)


def test_only_barn_management_reviews(_require_mongo, on):
    async def check(db):
        await seed(db)
        for user in (GROOM, TRAINER):
            async with app_for(db, user) as client:
                assert (await client.get("/api/care/legacy-notes")).status_code == 403, user["id"]
                r = await client.post("/api/care/legacy-notes/check/c-old/release", json={"request_id": "rel-000001"})
                assert r.status_code == 403
        assert not await db.audit_log.count_documents({})
    run(check)


def test_the_list_holds_exactly_the_older_typed_notes(_require_mongo, on):
    async def check(db):
        await seed(db)
        async with app_for(db, MANAGER) as client:
            body = (await client.get("/api/care/legacy-notes")).json()
        got = {(i["kind"], i["id"]): i for i in body["items"]}
        assert set(got) == {("check", "c-old"), ("check", "c-ai"), ("alert", "a-old"), ("event", "e-turnout")}
        assert body["total"] == 4 and body["releases_automatically_on"].startswith("2026-11-15")
        assert got[("check", "c-old")]["texts"] == {"Notes": "PRIVATE older check note"}
        assert [h["name"] for h in got[("event", "e-turnout")]["horses"]] == ["Comet", "Juno"]
        assert [k for k, i in got.items() if i["movable"]] == [("event", "e-turnout")]  # check/alert: release only
        async with app_for(db, MANAGER) as client:
            only = (await client.get("/api/care/legacy-notes", params={"horse_id": "h2"})).json()
        assert {i["id"] for i in only["items"]} == {"c-ai", "e-turnout"}
    run(check)


def test_release_is_audited_first_marks_the_row_and_replays(_require_mongo, on):
    async def check(db):
        await seed(db)
        async with app_for(db, MANAGER) as client:
            r = await client.post("/api/care/legacy-notes/check/c-old/release", json={"request_id": "rel-000001"})
            assert r.status_code == 200 and r.json() == {"state": "released", "replayed": False}
            again = await client.post("/api/care/legacy-notes/check/c-old/release", json={"request_id": "rel-000001"})
            assert again.json() == {"state": "released", "replayed": True}
            other = await client.post("/api/care/legacy-notes/check/c-old/release", json={"request_id": "rel-000002"})
            assert other.status_code == 409
            assert (await client.post("/api/care/legacy-notes/check/c-new/release",
                                      json={"request_id": "rel-000003"})).status_code == 409  # written after: nothing to review
        row = await db.horse_daily_check_logs.find_one({"id": "c-old"})
        assert row["notes_review"]["state"] == "released" and row["notes_review"]["by"]["user_id"] == "mgr"
        audits = await db.audit_log.find({"action": "care.legacy_note.released"}).to_list(10)
        assert len(audits) == 1 and audits[0]["resource_id"] == "c-old"
        assert "PRIVATE" not in str(audits)  # the audit names the item, never its text
        assert care_note_release.releasable(row, care_note_release.check_written_at(row))  # the owner side may read it now
    run(check)


def test_check_and_alert_notes_are_never_moved(_require_mongo, on):
    async def check(db):
        await seed(db)
        async with app_for(db, MANAGER) as client:
            for path in ("check/c-old", "alert/a-old"):
                r = await client.post(f"/api/care/legacy-notes/{path}/move", json={"request_id": "mov-000001"})
                assert r.status_code == 409 and r.json()["detail"]["code"] == "legacy_note_move_not_offered", path
        assert not await db.horse_staff_notes.count_documents({}) and not await db.audit_log.count_documents({})
    run(check)


def test_moving_an_event_note_keeps_it_for_staff_and_off_the_owner_side(_require_mongo, on):
    async def check(db):
        await seed(db)
        async with app_for(db, MANAGER) as client:
            r = await client.post("/api/care/legacy-notes/event/e-turnout/move", json={"request_id": "mov-000001"})
            assert r.status_code == 200, r.text
            again = await client.post("/api/care/legacy-notes/event/e-turnout/move", json={"request_id": "mov-000001"})
            assert again.json()["replayed"] is True
        notes = await db.horse_staff_notes.find({}).to_list(10)
        assert sorted(n["horse_id"] for n in notes) == ["h1", "h2"]  # one per horse the record names
        assert all("PRIVATE older event note" in n["text"] for n in notes)
        event = await db.task_events.find_one({"id": "e-turnout"}, {"_id": 0})
        assert event["payload_snapshot"]["notes"] == "PRIVATE older event note"  # the record keeps it for staff
        assert event["notes_review"]["state"] == "moved" and len(event["notes_review"]["staff_note_ids"]) == 2
        seen = task_engine.owner_timeline_view(event, show_notes=True)
        assert "PRIVATE" not in str(seen) and "notes_state" not in seen  # founder, 1 Nov 05:14Z: no placeholder
        assert len(await db.audit_log.find({"action": "care.legacy_note.moved"}).to_list(10)) == 1
    run(check)


def test_a_move_tells_the_owner_nothing(_require_mongo, on):
    """Founder, 1 Nov 2026 05:14Z: "If staff decides to keep a private note then do not notify owner." No marker or
    placeholder on the owner side, no notification, no new event, and the event's dispatch state is untouched."""
    async def check(db):
        await seed(db)
        await db.task_events.update_one({"id": "e-turnout"}, {"$set": {"dispatched_at": BEFORE}})
        events_before = await db.task_events.count_documents({})
        async with app_for(db, MANAGER) as client:
            assert (await client.post("/api/care/legacy-notes/event/e-turnout/move",
                                      json={"request_id": "mov-000002"})).status_code == 200
        event = await db.task_events.find_one({"id": "e-turnout"}, {"_id": 0})
        assert event["dispatched_at"] == BEFORE and await db.task_events.count_documents({}) == events_before
        assert not await db.notifications.count_documents({})
        for show in (True, False):
            seen = task_engine.owner_timeline_view(event, show_notes=show)
            assert "notes_state" not in seen and "PRIVATE" not in str(seen) and "notes_review" not in seen
    run(check)


def test_owners_and_grant_recipients_never_see_the_review_marker(_require_mongo, on):
    """Released or moved, the marker is staff-side: the direct owner's reads, the composed ledger's owner view, a
    grant's packet and the owner timeline (an always-visible completion too) leave it out."""
    from core.horse_ledger_grants import compose_granted_view
    marker = {"state": "released", "by": {"user_id": "mgr", "name": "Manager"}, "at": AFTER, "request_id": "rel-000009"}
    event = _ev("e-feed", "task.completed", "feed", BEFORE, notes="Owners always read this")
    assert "notes_review" not in task_engine.owner_timeline_view({**event, "notes_review": marker})

    async def check(db):
        await seed(db)
        await db.horse_daily_check_logs.update_many({}, {"$set": {"notes_review": marker}})
        await db.horse_ledger_alerts.update_many({}, {"$set": {"notes_review": marker}})
        packet = await compose_granted_view(db, {"id": "h1", "barn_id": "barn", "name": "Comet"},
                                            {"id": "grant", "horse_id": "h1", "redactions": []})
        assert "notes_review" not in str(packet) and "Manager" not in str(packet)
    run(check)


def test_release_all_checks_the_confirmed_count_again(_require_mongo, on):
    async def check(db):
        await seed(db)
        async with app_for(db, MANAGER) as client:
            stale = await client.post("/api/care/legacy-notes/release-all", json={"request_id": "all-000001", "expected_count": 3})
            assert stale.status_code == 409 and stale.json()["detail"]["code"] == "legacy_note_count_changed"
            assert not await db.audit_log.count_documents({})  # nothing was released, nothing was claimed
            done = await client.post("/api/care/legacy-notes/release-all", json={"request_id": "all-000002", "expected_count": 4})
            assert done.status_code == 200 and done.json() == {"released": 4, "changed_meanwhile": 0, "replayed": False}
            again = await client.post("/api/care/legacy-notes/release-all", json={"request_id": "all-000002", "expected_count": 4})
            assert again.json()["replayed"] is True and again.json()["released"] == 4
            assert (await client.get("/api/care/legacy-notes")).json()["total"] == 0
        audit = await db.audit_log.find_one({"action": "care.legacy_note.released_all"})
        assert audit["metadata"]["count"] == 4 and len(audit["metadata"]["items"]) == 4
    run(check)


def test_release_all_can_be_limited_to_the_ids_the_manager_saw(_require_mongo, on):
    async def check(db):
        await seed(db)
        async with app_for(db, MANAGER) as client:
            r = await client.post("/api/care/legacy-notes/release-all",
                                  json={"request_id": "all-000003", "expected_count": 2, "ids": ["c-old", "a-old"]})
            assert r.status_code == 200 and r.json()["released"] == 2
            left = {i["id"] for i in (await client.get("/api/care/legacy-notes")).json()["items"]}
        assert left == {"c-ai", "e-turnout"}
    run(check)


def test_a_move_needs_staff_notes_on(_require_mongo, on, monkeypatch):
    async def check(db):
        await seed(db)
        monkeypatch.delenv("CARE_STAFF_NOTES_ENABLED")
        async with app_for(db, MANAGER) as client:
            r = await client.post("/api/care/legacy-notes/event/e-turnout/move", json={"request_id": "mov-000009"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "legacy_note_staff_notes_off"
        assert (await db.task_events.find_one({"id": "e-turnout"})).get("notes_review") is None
    run(check)


def test_a_move_naming_a_horse_no_longer_in_the_barn_is_refused_whole(_require_mongo, on):
    """Review 1 (blocking): every horse is checked before anything is written; never a partial move."""
    async def check(db):
        await seed(db)
        await db.horses.update_one({"id": "h2"}, {"$set": {"barn_id": "elsewhere"}})  # left the barn
        async with app_for(db, MANAGER) as client:
            for _ in range(2):  # and again: still nothing half-done
                r = await client.post("/api/care/legacy-notes/event/e-turnout/move", json={"request_id": "mov-000003"})
                assert r.status_code == 409 and r.json()["detail"]["code"] == "legacy_note_horse_unavailable"
            assert (await client.post("/api/care/legacy-notes/event/e-turnout/release",
                                      json={"request_id": "rel-000005"})).status_code == 200  # it can still be released
        assert not await db.horse_staff_notes.count_documents({})
        assert not await db.audit_log.count_documents({"action": "care.legacy_note.moved"})
    run(check)


def test_a_release_all_already_being_applied_is_not_applied_twice(_require_mongo, on):
    from core import care_note_review
    async def check(db):
        await seed(db)
        key = care_note_review._review_key("barn", "mgr", "all-000004")
        await db[care_note_review.REVIEWS].insert_one({"_id": key, "state": "pending", "result": None})  # a twin in flight
        async with app_for(db, MANAGER) as client:
            r = await client.post("/api/care/legacy-notes/release-all", json={"request_id": "all-000004", "expected_count": 4})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "legacy_note_release_in_progress"
        assert not await db.audit_log.count_documents({}) and (await client_count(db)) == 4
    run(check)


async def client_count(db):
    async with app_for(db, MANAGER) as client:
        return (await client.get("/api/care/legacy-notes")).json()["total"]


def test_a_device_time_with_an_offset_is_still_listed(_require_mongo, on):
    """22:00Z the day before the instant, written by a device as +05:00: the owner side holds it, so the list has it."""
    async def check(db):
        await seed(db)
        await db.task_events.insert_one(_ev("e-offset", "task.skipped", "stall_clean", AFTER, notes="Typed offline",
                                            completed_at="2026-11-01T03:00:00+05:00"))
        async with app_for(db, MANAGER) as client:
            ids = {i["id"] for i in (await client.get("/api/care/legacy-notes")).json()["items"]}
        assert "e-offset" in ids
        event = await db.task_events.find_one({"id": "e-offset"}, {"_id": 0})
        assert task_engine.owner_timeline_view(event, show_notes=True)["notes_state"] == "under_review"
    run(check)


def test_after_the_fourteen_days_nothing_is_left_to_review(_require_mongo, on, monkeypatch):
    from core import care_note_review
    monkeypatch.setattr(care_note_review, "_auto_released", lambda now=None: True)
    async def check(db):
        await seed(db)
        async with app_for(db, MANAGER) as client:
            body = (await client.get("/api/care/legacy-notes")).json()
        assert body["total"] == 0 and body["items"] == []
    run(check)


def test_events_no_owner_sees_are_not_listed_and_event_labels_read_as_words(_require_mongo, on):
    async def check(db):
        await seed(db)
        await db.task_events.insert_many([
            {**_ev("e-nohorse", "task.skipped", "stall_clean", BEFORE, (), notes="No horse"), "subject_horse_ids": []},
            {**_ev("e-tenant", "task.skipped", "stall_clean", BEFORE, notes="Other stream"), "tenant_id": "internal"}])
        async with app_for(db, MANAGER) as client:
            items = (await client.get("/api/care/legacy-notes")).json()["items"]
        assert not {"e-nohorse", "e-tenant"} & {i["id"] for i in items}
        assert next(i for i in items if i["id"] == "e-turnout")["texts"] == {"Notes": "PRIVATE older event note"}
    run(check)


# ---------------- moves that did not finish (lead, 1 Nov 2026) ----------------

MOVER = {"id": "mgr0", "role": "barn_manager", "barn_id": "barn", "full_name": "First Manager"}
LONG_AGO = "2026-10-31T08:00:00+00:00"


async def crashed_move(db, at=LONG_AGO, wrote_first=True, lease_at=None):
    """The state a real crash leaves: e-turnout (two horses) claimed by mgr0's move, its lease never released, and
    the first horse's staff note written with the move's own text, or none."""
    from core import care_note_review, care_staff_notes
    marker = {"state": "moved", "pending": True, "staff_note_ids": [], "by": {"user_id": "mgr0", "name": "First Manager"},
              "at": at, "request_id": "mov-crashed1", "writers": ["mgr0"],
              "lease": {"request_id": "mov-crashed1", "user_id": "mgr0", "at": lease_at or at}}
    await db.task_events.update_one({"id": "e-turnout"}, {"$set": {"notes_review": marker}})
    if wrote_first:
        row = await db.task_events.find_one({"id": "e-turnout"}, {"_id": 0})
        text = care_note_review._staff_note_text("event", row, care_note_review._texts_and_times("event", row)[0])
        await care_staff_notes.write(db, user=MOVER, barn_id="barn", horse_id="h1",
                                     body={"request_id": care_note_review._move_note_request_id("e-turnout", "mov-crashed1"),
                                           "text": text})


def test_an_unfinished_move_is_listed_apart_and_never_as_a_note_to_review(_require_mongo, on):
    async def check(db):
        await seed(db)
        await crashed_move(db)
        async with app_for(db, MANAGER) as client:
            body = (await client.get("/api/care/legacy-notes")).json()
        assert "e-turnout" not in {i["id"] for i in body["items"]}
        [stale] = body["stale_moves"]
        assert stale["id"] == "e-turnout" and stale["move_started"] == {"by": "First Manager", "at": LONG_AGO}
        assert [h["name"] for h in stale["horses"]] == ["Comet", "Juno"]
    run(check)


def test_a_move_still_finishing_is_neither_listed_nor_touched(_require_mongo, on):
    async def check(db):
        await seed(db)
        await crashed_move(db, at=datetime.now(timezone.utc).isoformat())
        async with app_for(db, MANAGER) as client:
            assert (await client.get("/api/care/legacy-notes")).json()["stale_moves"] == []
            for action in ("resume-move", "release-claim"):
                r = await client.post(f"/api/care/legacy-notes/event/e-turnout/{action}", json={"request_id": "fix-000001"})
                assert r.status_code == 409 and r.json()["detail"]["code"] == "legacy_note_move_not_stale", action
    run(check)


def test_resume_finishes_the_move_without_a_second_copy_and_tells_the_owner_nothing(_require_mongo, on):
    async def check(db):
        await seed(db)
        await crashed_move(db)
        async with app_for(db, MANAGER) as client:
            r = await client.post("/api/care/legacy-notes/event/e-turnout/resume-move", json={"request_id": "fix-000002"})
            assert r.status_code == 200, r.text
            assert (await client.get("/api/care/legacy-notes")).json()["stale_moves"] == []
        notes = await db.horse_staff_notes.find({"archived": None}).to_list(10)
        assert sorted(n["horse_id"] for n in notes) == ["h1", "h2"]  # the first horse's note kept, the second written
        event = await db.task_events.find_one({"id": "e-turnout"}, {"_id": 0})
        assert "pending" not in event["notes_review"] and len(event["notes_review"]["staff_note_ids"]) == 2
        assert event["notes_review"]["resumed"]["by"]["user_id"] == "mgr"
        assert await db.audit_log.count_documents({"action": "care.legacy_note.move_resumed"}) == 1
        assert not await db.notifications.count_documents({})
        seen = task_engine.owner_timeline_view(event, show_notes=True)
        assert "notes_state" not in seen and "notes_review" not in seen and "PRIVATE" not in str(seen)
    run(check)


def test_back_to_the_list_drops_the_claim_and_archives_the_copy(_require_mongo, on):
    async def check(db):
        await seed(db)
        await crashed_move(db)
        async with app_for(db, MANAGER) as client:
            r = await client.post("/api/care/legacy-notes/event/e-turnout/release-claim", json={"request_id": "fix-000003"})
            assert r.status_code == 200 and r.json() == {"state": "under_review", "staff_notes_archived": 1}
            body = (await client.get("/api/care/legacy-notes")).json()
        assert "e-turnout" in {i["id"] for i in body["items"]} and body["stale_moves"] == []
        assert not await db.horse_staff_notes.count_documents({"archived": None})
        event = await db.task_events.find_one({"id": "e-turnout"}, {"_id": 0})
        assert "notes_review" not in event
        assert task_engine.owner_timeline_view(event, show_notes=True)["notes_state"] == "under_review"
        assert await db.audit_log.count_documents({"action": "care.legacy_note.move_claim_released"}) == 1
    run(check)


def test_resume_refuses_when_a_horse_left_and_the_claim_can_still_go_back(_require_mongo, on):
    async def check(db):
        await seed(db)
        await crashed_move(db, wrote_first=False)
        await db.horses.update_one({"id": "h2"}, {"$set": {"barn_id": "elsewhere"}})
        async with app_for(db, MANAGER) as client:
            r = await client.post("/api/care/legacy-notes/event/e-turnout/resume-move", json={"request_id": "fix-000004"})
            assert r.status_code == 409 and r.json()["detail"]["code"] == "legacy_note_horse_unavailable"
            assert not await db.audit_log.count_documents({"action": "care.legacy_note.move_resumed"})
            back = await client.post("/api/care/legacy-notes/event/e-turnout/release-claim", json={"request_id": "fix-000005"})
            assert back.status_code == 200
        assert not await db.horse_staff_notes.count_documents({})
    run(check)


def test_only_barn_management_handles_an_unfinished_move(_require_mongo, on):
    async def check(db):
        await seed(db)
        await crashed_move(db)
        async with app_for(db, GROOM) as client:
            for action in ("resume-move", "release-claim"):
                r = await client.post(f"/api/care/legacy-notes/event/e-turnout/{action}", json={"request_id": "fix-000006"})
                assert r.status_code == 403, action
        assert (await db.task_events.find_one({"id": "e-turnout"}))["notes_review"]["pending"] is True
    run(check)


def test_sending_back_is_refused_once_the_fourteen_days_have_passed(_require_mongo, on, monkeypatch):
    """Review of #871: past the 14 days a sent-back note would go straight to the owner; finish the move instead."""
    from core import care_note_review
    async def check(db):
        await seed(db)
        await crashed_move(db)
        monkeypatch.setattr(care_note_review, "_auto_released", lambda now=None: True)
        async with app_for(db, MANAGER) as client:
            assert [m["id"] for m in (await client.get("/api/care/legacy-notes")).json()["stale_moves"]] == ["e-turnout"]
            back = await client.post("/api/care/legacy-notes/event/e-turnout/release-claim", json={"request_id": "fix-000010"})
            assert back.status_code == 409 and back.json()["detail"]["code"] == "legacy_note_send_back_past_release"
            assert (await client.post("/api/care/legacy-notes/event/e-turnout/resume-move",
                                      json={"request_id": "fix-000011"})).status_code == 200
        event = await db.task_events.find_one({"id": "e-turnout"}, {"_id": 0})
        assert event["notes_review"]["state"] == "moved" and "pending" not in event["notes_review"]
        assert "PRIVATE" not in str(task_engine.owner_timeline_view(event, show_notes=True))
    run(check)


def test_one_manager_at_a_time_holds_an_unfinished_move(_require_mongo, on):
    async def check(db):
        await seed(db)
        await crashed_move(db, lease_at=datetime.now(timezone.utc).isoformat())  # someone is finishing it right now
        async with app_for(db, MANAGER) as client:
            for action in ("resume-move", "release-claim"):
                r = await client.post(f"/api/care/legacy-notes/event/e-turnout/{action}", json={"request_id": "fix-000012"})
                assert r.status_code == 409 and r.json()["detail"]["code"] == "legacy_note_move_in_hand", action
        assert not await db.audit_log.count_documents({})
        assert await db.horse_staff_notes.count_documents({}) == 1  # nothing written meanwhile
    run(check)


def test_a_resume_reuses_notes_any_earlier_writer_left(_require_mongo, on):
    """A second manager resumed, wrote h2 and stopped; a third resumes: no copy is written twice."""
    from core import care_note_review, care_staff_notes
    async def check(db):
        await seed(db)
        await crashed_move(db)
        await db.task_events.update_one({"id": "e-turnout"}, {"$addToSet": {"notes_review.writers": "mgr2"}})
        row = await db.task_events.find_one({"id": "e-turnout"}, {"_id": 0})
        text = care_note_review._staff_note_text("event", row, care_note_review._texts_and_times("event", row)[0])
        await care_staff_notes.write(db, user={**MOVER, "id": "mgr2"}, barn_id="barn", horse_id="h2",
                                     body={"request_id": care_note_review._move_note_request_id("e-turnout", "mov-crashed1"),
                                           "text": text})
        async with app_for(db, MANAGER) as client:
            r = await client.post("/api/care/legacy-notes/event/e-turnout/resume-move", json={"request_id": "fix-000013"})
            assert r.status_code == 200, r.text
        notes = await db.horse_staff_notes.find({"archived": None}).to_list(10)
        assert sorted((n["horse_id"], n["written_by"]["user_id"]) for n in notes) == [("h1", "mgr0"), ("h2", "mgr2")]
        assert sorted(r.json()["staff_note_ids"]) == sorted(n["id"] for n in notes)
    run(check)


def test_the_original_moves_resend_replays_after_a_resume_and_is_refused_after_a_send_back(_require_mongo, on):
    async def check(db):
        await seed(db)
        await crashed_move(db)
        async with app_for(db, MANAGER) as client:
            assert (await client.post("/api/care/legacy-notes/event/e-turnout/resume-move",
                                      json={"request_id": "fix-000014"})).status_code == 200
        async with app_for(db, MOVER) as client:  # the first manager's client retries its original move
            again = await client.post("/api/care/legacy-notes/event/e-turnout/move", json={"request_id": "mov-crashed1"})
        assert again.status_code == 200 and again.json()["replayed"] is True
        assert await db.horse_staff_notes.count_documents({"archived": None}) == 2

    async def check_sent_back(db):
        await seed(db)
        await crashed_move(db)
        async with app_for(db, MANAGER) as client:
            assert (await client.post("/api/care/legacy-notes/event/e-turnout/release-claim",
                                      json={"request_id": "fix-000015"})).status_code == 200
        async with app_for(db, MOVER) as client:
            again = await client.post("/api/care/legacy-notes/event/e-turnout/move", json={"request_id": "mov-crashed1"})
        assert again.status_code == 409 and again.json()["detail"]["code"] == "legacy_note_move_sent_back"
        assert "notes_review" not in await db.task_events.find_one({"id": "e-turnout"}, {"_id": 0})
    run(check)
    run(check_sent_back)


def test_the_unfinished_move_routes_take_only_a_movable_kind(_require_mongo, on):
    async def check(db):
        await seed(db)
        async with app_for(db, MANAGER) as client:
            for action in ("resume-move", "release-claim"):
                assert (await client.post(f"/api/care/legacy-notes/check/c-old/{action}",
                                          json={"request_id": "fix-000016"})).status_code == 404, action
    run(check)



def test_a_sent_back_move_that_wrote_nothing_is_not_revived_by_its_resend(_require_mongo, on):
    """Follow-up (a), lead 1 Nov 2026: the send-back is remembered apart from the record, so the original move's
    late resend is refused even when it had written no staff note."""
    async def check(db):
        await seed(db)
        await crashed_move(db, wrote_first=False)
        async with app_for(db, MANAGER) as client:
            assert (await client.post("/api/care/legacy-notes/event/e-turnout/release-claim",
                                      json={"request_id": "fix-000020"})).status_code == 200
        async with app_for(db, MOVER) as client:
            again = await client.post("/api/care/legacy-notes/event/e-turnout/move", json={"request_id": "mov-crashed1"})
        assert again.status_code == 409 and again.json()["detail"]["code"] == "legacy_note_move_sent_back"
        event = await db.task_events.find_one({"id": "e-turnout"}, {"_id": 0})
        assert "notes_review" not in event and not await db.horse_staff_notes.count_documents({})
        assert set(event) == {"id", "tenant_id", "barn_id", "subject_horse_ids", "event_type", "category",
                              "actor_user_id", "occurred_at", "payload_snapshot"}  # nothing new on the record
        async with app_for(db, MOVER) as client:  # a new move is still welcome
            assert (await client.post("/api/care/legacy-notes/event/e-turnout/move",
                                      json={"request_id": "mov-fresh01"})).status_code == 200
    run(check)


def test_a_lease_is_ones_own_only_for_the_same_person(_require_mongo, on):
    """Follow-up (b): a resume whose request id happens to equal the move's own does not share a fresh lease held by
    someone else."""
    async def check(db):
        await seed(db)
        await crashed_move(db, lease_at=datetime.now(timezone.utc).isoformat())  # mgr0 is finishing it right now
        async with app_for(db, MANAGER) as client:
            r = await client.post("/api/care/legacy-notes/event/e-turnout/resume-move", json={"request_id": "mov-crashed1"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "legacy_note_move_in_hand"
        assert (await db.task_events.find_one({"id": "e-turnout"}))["notes_review"]["lease"]["user_id"] == "mgr0"
    run(check)
