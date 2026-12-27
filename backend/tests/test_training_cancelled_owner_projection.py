"""Shared training history must retain factual cancellation; real Mongo/JWT.

This exercises the existing manual training record and shared owner reads. It
does not implement planned day-work, withdraw a publication, or send a notice.
"""
import asyncio
from copy import deepcopy
import os
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import auth
from core.training_projection import owner_training_summary
from routes.horse_ledger import build_router as ledger_router
from routes.operations import build_router as operations_router
from routes.owner_updates import build_router as owner_updates_router
from test_input_recovery import _require_local_test_mongo


def run(check):
    uri = os.environ["MONGO_URL"]
    _require_local_test_mongo(uri)

    async def main():
        connection = AsyncIOMotorClient(uri, directConnection=True, serverSelectionTimeoutMS=3000)
        name = "codex_training_cancelled_projection_" + uuid4().hex[:16]
        try:
            await check(connection[name])
        finally:
            await connection.drop_database(name)
            connection.close()

    asyncio.run(main())


async def fixture(db, monkeypatch):
    # This router-only app skips the lifespan that provisions the event collection.
    await db.create_collection("lesson_training_events")
    # Keep the real auth dependency: a signed token resolves current user,
    # active facility membership and delegated rights on every request.
    monkeypatch.setattr(auth, "db", db)
    actors = [
        {"id": "trainer", "barn_id": "barn", "role": "trainer", "full_name": "Synthetic Trainer"},
        {"id": "owner", "barn_id": "barn", "role": "horse_owner"},
        {"id": "unrelated", "barn_id": "barn", "role": "horse_owner"},
        {"id": "foreign", "barn_id": "other-barn", "role": "horse_owner"},
    ]
    for user in actors:
        await db.users.insert_one({**user, "email_verified": True, "account_status": "active", "role_status": "active"})
    await db.barns.insert_many([{"id": barn, "status": "active"} for barn in ("barn", "other-barn")])
    await db.horses.insert_many([
        {"id": "horse", "barn_id": "barn", "name": "Synthetic Juniper", "owner_id": "owner", "status": "active"},
        {"id": "other-horse", "barn_id": "barn", "name": "Unrelated horse", "owner_id": "unrelated", "status": "active"},
        {"id": "foreign-horse", "barn_id": "other-barn", "name": "Foreign horse", "owner_id": "foreign", "status": "active"},
    ])
    row = {
        "id": "training", "barn_id": "barn", "horse_id": "horse", "horse_name": "Synthetic Juniper",
        "trainer_id": "trainer", "date": "2026-10-19", "discipline": "Flatwork",
        "exercises": "Recorded transitions", "notes": "PRIVATE TRAINER NOTES",
        "rating": 8, "homework": "Reviewed homework", "guardian_guard_state_token": "PRIVATE GUARD STATE",
    }
    await db.training.insert_one(deepcopy(row))

    async def list_collection(name, query, sort_field=None):
        return await db[name].find(query, {"_id": 0}).sort(sort_field or "id", -1).to_list(500)

    app = FastAPI()
    app.include_router(operations_router(
        db=db, get_current_user=auth.get_current_user, list_collection=list_collection,
        clean=lambda doc: {key: value for key, value in (doc or {}).items() if key != "_id"},
        new_id=lambda: uuid4().hex,
    ), prefix="/api")
    app.include_router(ledger_router(db=db, get_current_user=auth.get_current_user), prefix="/api")
    app.include_router(owner_updates_router(
        db=db, get_current_user=auth.get_current_user, list_collection=list_collection,
        clean=lambda doc: {key: value for key, value in (doc or {}).items() if key != "_id"},
        new_id=lambda: uuid4().hex,
    ), prefix="/api")
    headers = {user["id"]: {"Authorization": "Bearer " + auth.create_token(user["id"], user["role"], user["barn_id"])} for user in actors}
    return app, headers, row


@pytest.mark.requires_mongo
def test_shared_session_cancellation_is_truthful_on_both_normal_authenticated_owner_reads(_require_mongo, monkeypatch):
    async def check(db):
        app, headers, _ = await fixture(db, monkeypatch)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            shared = await client.post("/api/training/training/share", headers=headers["trainer"], json={"owner_visible": True})
            assert shared.status_code == 200, shared.text
            before = await client.get("/api/training", headers=headers["owner"])
            assert before.status_code == 200 and len(before.json()) == 1
            assert "cancelled" not in before.json()[0]  # No invented completed/active status for old logs.

            cancelled_at = "2026-10-20T03:15:00+00:00"
            cancelled = await client.post("/api/training/training/cancel", headers=headers["trainer"], json={
                "reason": "PRIVATE CANCELLATION REASON", "cancelled_at": cancelled_at,
            })
            assert cancelled.status_code == 200, cancelled.text
            ordinary = await client.get("/api/training", headers=headers["owner"])
            summary = await client.get("/api/horse-ledger/horse/owner-summary", headers=headers["owner"])
            assert ordinary.status_code == summary.status_code == 200
            row = ordinary.json()[0]
            assert row == summary.json()["training_summary"]["recent_training"][0]
            assert row["cancelled"] is True and row["cancelled_at"] == cancelled_at
            assert row["date"] == "2026-10-19" and row["exercises"] == "Recorded transitions"
            assert row["homework"] == "Reviewed homework" and row["rating"] == 8
            assert row["shared_at"] == before.json()[0]["shared_at"]
            assert set(row) - set(before.json()[0]) == {"cancelled", "cancelled_at"}
            for private in ("PRIVATE TRAINER NOTES", "PRIVATE GUARD STATE", "PRIVATE CANCELLATION REASON"):
                assert private not in ordinary.text and private not in summary.text
            assert "cancel_reason" not in row and "cancelled_by_user_id" not in row
            source = await db.training.find_one({"id": "training"})
            assert source["owner_visible"] is True and source["visibility"] == "owner_visible"
            staff = (await client.get("/api/training", headers=headers["trainer"])).json()[0]
            assert staff["notes"] == "PRIVATE TRAINER NOTES" and staff["cancel_reason"] == "PRIVATE CANCELLATION REASON"
            assert await db.lesson_training_events.count_documents({"event_type": "training.cancelled"}) == 1
            assert await db.notifications.count_documents({}) == await db.owner_updates.count_documents({}) == 0
    run(check)


@pytest.mark.parametrize("state", [{"cancelled": True}, {"status": "cancelled"}, {"cancelled": True, "status": "completed"}])
def test_projection_retains_recorded_legacy_cancellation_without_inventing_its_time(state):
    projected = owner_training_summary({"id": "legacy", "date": "2026-10-01", **state})
    assert projected["cancelled"] is True
    assert "cancelled_at" not in projected
    assert "status" not in projected


@pytest.mark.parametrize("state", [{}, {"status": "completed"}, {"cancelled": False}, {"cancelled": "false"}, {"cancelled": "true"}, {"cancelled_at": "2026-10-20T03:15:00Z"}])
def test_unknown_or_unmarked_old_logs_are_not_assigned_a_new_lifecycle_fact(state):
    projected = owner_training_summary({"id": "legacy", **state})
    assert "cancelled" not in projected and "cancelled_at" not in projected and "status" not in projected


@pytest.mark.parametrize("unrecorded_time", [None, "", "   ", False, 0, {}])
def test_recorded_cancellation_does_not_borrow_or_invent_an_absent_timestamp(unrecorded_time):
    source = {"id": "legacy", "cancelled": True, "cancelled_at": unrecorded_time, "updated_at": "2026-10-21T12:00:00Z"}
    projected = owner_training_summary(source)
    assert projected["cancelled"] is True and "cancelled_at" not in projected
    assert source["cancelled_at"] == unrecorded_time


@pytest.mark.requires_mongo
def test_hidden_and_unrelated_cancelled_history_remains_unavailable_and_current_access_is_rechecked(_require_mongo, monkeypatch):
    async def check(db):
        app, headers, row = await fixture(db, monkeypatch)
        cancellation = {"cancelled": True, "status": "cancelled", "cancelled_at": "2026-10-20T03:15:00Z", "cancel_reason": "PRIVATE REASON"}
        await db.training.update_one({"id": "training"}, {"$set": {**cancellation, "owner_visible": True, "visibility": "owner_visible"}})
        await db.training.insert_one({**row, **cancellation, "id": "unshared", "owner_visible": False, "visibility": "internal"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            owner_read = await client.get("/api/training", headers=headers["owner"])
            assert [value["id"] for value in owner_read.json()] == ["training"]
            assert owner_read.json()[0]["cancelled"] is True
            for other in ("unrelated", "foreign"):
                ordinary = await client.get("/api/training", headers=headers[other])
                summary = await client.get("/api/horse-ledger/horse/owner-summary", headers=headers[other])
                assert ordinary.status_code == 200 and ordinary.json() == []
                assert summary.status_code in {403, 404} and "PRIVATE" not in summary.text
            forged_context = await client.get("/api/training", headers={**headers["owner"], "X-Active-Barn": "other-barn"})
            assert forged_context.status_code == 403
            assert (await client.get("/api/training")).status_code == 401

            # Reusing a valid JWT cannot keep owner access after a relationship change.
            await db.horses.update_one({"id": "horse"}, {"$set": {"owner_id": "unrelated"}})
            assert (await client.get("/api/training", headers=headers["owner"])).json() == []
            assert (await client.get("/api/horse-ledger/horse/owner-summary", headers=headers["owner"])).status_code in {403, 404}
            await db.users.update_one({"id": "owner"}, {"$set": {"account_status": "suspended"}})
            assert (await client.get("/api/training", headers=headers["owner"])).status_code == 401
    run(check)


@pytest.mark.requires_mongo
def test_structured_cancellation_does_not_rewrite_or_withdraw_an_independent_published_narrative(_require_mongo, monkeypatch):
    async def check(db):
        app, headers, _ = await fixture(db, monkeypatch)
        published = {
            "id": "narrative", "barn_id": "barn", "horse_id": "horse", "kind": "training",
            "body": "Independently reviewed narrative history", "status": "published", "visibility": "owner_facing",
            "published_at": "2026-10-19T18:00:00Z", "published_by": "trainer", "author_user_id": "trainer",
            "audience_user_ids": ["owner"],   # FF-11-R005, FF11-1: published to the horse's owner
        }
        await db.owner_updates.insert_one(deepcopy(published))
        await db.owner_updates.insert_one({**published, "id": "internal-draft", "body": "PRIVATE UNPUBLISHED DRAFT", "status": "draft"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            assert (await client.post("/api/training/training/share", headers=headers["trainer"], json={"owner_visible": True})).status_code == 200
            before = await client.get("/api/owner-updates", headers=headers["owner"])
            # FF-11-R005: the owner reads the owner's copy (no author, publisher or barn ids).
            owner_copy = {k: published[k] for k in ("id", "horse_id", "kind", "body", "status", "visibility", "published_at")}
            assert before.status_code == 200 and before.json() == [owner_copy]
            assert (await client.post("/api/training/training/cancel", headers=headers["trainer"], json={"reason": "PRIVATE CANCELLATION REASON"})).status_code == 200
            after = await client.get("/api/owner-updates", headers=headers["owner"])
            assert after.status_code == 200 and after.json() == before.json()
            assert await db.owner_updates.find_one({"id": "narrative"}, {"_id": 0}) == published
            summary = (await client.get("/api/horse-ledger/horse/owner-summary", headers=headers["owner"])).json()
            assert summary["training_summary"]["recent_training"][0]["cancelled"] is True
            assert await db.notifications.count_documents({}) == 0
    run(check)
