"""Shared claim boundary verified against real isolated standalone Mongo."""
import asyncio
from uuid import uuid4
import httpx
import pytest
from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel
from core import editor_commands as commands
from test_onboarding_recovery_commands import run_db

class Input(BaseModel):
    name: str

def app_for(db, user, *, mode=None):
    router = APIRouter()
    async def actor(): return user
    async def authorize(db, current, context):
        if current.get("disabled") or current.get("role") != "barn_manager" or context.get("subject_id") != "subject": raise HTTPException(403)
    async def preflight(parsed, current, context, base):
        if base != "new": raise HTTPException(409, "Changed source")
    async def execute(parsed, request, current, context, base, request_id):
        effect = {"id": request_id, "actor_id": current["id"], "barn_id": current["barn_id"], "name": parsed.name}
        await db.effects.insert_one(effect)
        if mode == "postclaim-error": raise HTTPException(409, "Interrupted after effect")
        return {"id": request_id, "name": parsed.name}
    async def reconcile(current, context, row):
        effect = await db.effects.find_one({"id": row["request_id"], "actor_id": current["id"], "barn_id": current["barn_id"]})
        return {"state": "completed", "result": {"id": effect["id"]}} if effect else None
    commands.register_editor_command(router, db=db, get_current_user=actor, adapter="synthetic_editor", action="save", model=Input,
        authorize=authorize, execute=execute, preflight=preflight, reconcile=reconcile if mode == "postclaim-error" else None)
    app = FastAPI(); app.include_router(router); return app

PATH = "/editor-commands/synthetic_editor/save"
def body(**extra):
    return {"request_id": "request-once", "base_version": "new", "context": {"subject_id": "subject", "source_version": "synthetic:v1"}, "data": {"name": "Private raw name"}, **extra}
def actor(): return {"id": "author", "role": "barn_manager", "barn_id": "barn-a"}

@pytest.mark.requires_mongo
def test_concurrent_once_receipt_scope_collision_and_privacy(_require_mongo):
    async def check(db):
        user = actor()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(db, user)), base_url="http://test") as client:
            replies = await asyncio.gather(*[client.post(PATH, json=body()) for _ in range(5)])
            assert all(r.status_code == 200 for r in replies)
            assert await db.effects.count_documents({}) == 1
            receipt = await client.get(PATH + "/request-once")
            assert receipt.json() == {"state": "completed", "request_id": "request-once", "adapter": "synthetic_editor", "action": "save", "result": {"id": "request-once"}}
            assert (await client.post(PATH, json=body(data={"name": "Different"}))).status_code == 409
            saved = await db[commands.COLLECTION].find_one({})
            assert "Private raw name" not in str(saved) and "data" not in saved
            user["id"] = "other"
            assert (await client.get(PATH + "/request-once")).status_code == 404
            user.update(id="author", barn_id="other")
            assert (await client.get(PATH + "/request-once")).status_code == 404
            user.update(barn_id="barn-a", disabled=True)
            assert (await client.get(PATH + "/request-once")).status_code == 403
    run_db(check)

@pytest.mark.requires_mongo
def test_preclaim_rejection_never_records_claim_or_effect(_require_mongo):
    async def check(db):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(db, actor())), base_url="http://test") as client:
            for args in ({"base_version": "stale"}, {"data": {"name": "x", "secret": "not-allowed"}}, {"data": {}}):
                reply = await client.post(PATH, json=body(**args))
                assert reply.status_code in (409, 422) and reply.json()["detail"]["code"] == "editor_command_rejected"
            assert await db.effects.count_documents({}) == 0
            assert await db[commands.COLLECTION].count_documents({}) == 0
    run_db(check)

@pytest.mark.requires_mongo
def test_postclaim_error_reconciles_from_exact_durable_effect_without_replay(_require_mongo):
    async def check(db):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(db, actor(), mode="postclaim-error")), base_url="http://test") as client:
            reply = await client.post(PATH, json=body()); assert reply.status_code == 409
            assert (await db[commands.COLLECTION].find_one({}))["state"] == "pending"
            result = await client.get(PATH + "/request-once")
            assert result.json()["state"] == "completed"
            assert (await client.post(PATH, json=body())).json() == result.json()
            assert await db.effects.count_documents({}) == 1
    run_db(check)

@pytest.mark.parametrize("bad", [{}, {"email": "private"}, {"id": "x", "nested": {"token": "secret"}}, {"id": float("nan")}, {"id": "x" * 17000}])
def test_receipts_reject_private_or_unbounded_acknowledgements(bad):
    with pytest.raises(ValueError): commands.validate_projection(bad)
