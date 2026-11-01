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


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", RELEASE_FROM)
    monkeypatch.setenv("CARE_NOTES_REVIEW_ENABLED", "1")
    monkeypatch.setenv("CARE_STAFF_NOTES_ENABLED", "1")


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
