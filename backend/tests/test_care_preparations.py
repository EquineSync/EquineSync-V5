"""FF-09-R002 / FF-09-AC002: preparation is separate from administration.

"Prepare Juniper 2 flakes for C1 without feeding" must leave C1 pending, with
no feed-intake completion or medication administration, and the persisted
record's identity, actor, context, source version and operation ID must be
inspectable. Runs against real MongoDB so the one-write-per-operation rule is
proved by the database, not by a fake.
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import care_preparations as prep  # noqa: E402
from routes.care_preparations import build_router  # noqa: E402

BARN = "barn-a"
GROOM = {"id": "jo", "role": "groom", "barn_id": BARN, "full_name": "Jo Groom"}
MANAGER = {"id": "mgr", "role": "barn_manager", "barn_id": BARN, "full_name": "Manager"}
OWNER = {"id": "alex", "role": "horse_owner", "barn_id": BARN}
OTHER_BARN = {"id": "pat", "role": "groom", "barn_id": "barn-z"}
TASK_VERSION = "2026-10-25T05:00:00+00:00"


def _now():
    return datetime.now(timezone.utc)


def _body(**changes):
    body = {"operation_id": "op-juniper-c1", "horse_id": "juniper", "task_id": "c1", "task_version": TASK_VERSION,
            "outcome": "prepared", "items": [{"kind": "hay", "item": "Timothy hay", "quantity": 2, "unit": "flakes"}],
            "checklist": [{"item": "Correct horse label", "result": "pass"}],
            "prepared_at": (_now() - timedelta(minutes=3)).isoformat()}
    body.update(changes)
    return body


def _run(scenario):
    """Run ``scenario(db, call)`` on a fresh real database in one event loop."""
    from motor.motor_asyncio import AsyncIOMotorClient

    async def main():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        name = "es_care_prep_" + uuid.uuid4().hex[:12]
        db = mongo[name]
        await db.horses.insert_many([{"id": "juniper", "barn_id": BARN, "name": "Juniper"},
                                     {"id": "aster", "barn_id": BARN, "name": "Aster"}])
        await db.tasks.insert_many([
            {"id": "c1", "barn_id": BARN, "status": "scheduled", "category": "feed", "updated_at": TASK_VERSION,
             "linked_horse_ids": ["juniper"]},
            {"id": "c2", "barn_id": BARN, "status": "completed", "category": "feed", "updated_at": TASK_VERSION,
             "linked_horse_ids": ["aster"]},
        ])

        async def call(user, method, path, **kwargs):
            async def current_user():
                return dict(user)
            app = FastAPI()
            app.include_router(build_router(db=db, get_current_user=current_user), prefix="/api")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                return await client.request(method, path, **kwargs)
        try:
            await scenario(db, call)
        finally:
            await mongo.drop_database(name)
            mongo.close()
    asyncio.run(main())


@pytest.fixture(autouse=True)
def _quiet_audit(monkeypatch):
    async def record(**kwargs):
        return None
    monkeypatch.setattr("core.audit.record", record)


def test_switch_is_off_unless_the_environment_turns_it_on():
    assert prep.enabled({}) is False
    assert prep.enabled({"CARE_PREPARATION_ENABLED": "false"}) is False
    assert prep.enabled({"CARE_PREPARATION_ENABLED": "true"}) is True


def test_server_does_not_mount_preparation_by_default():
    import server
    assert not any("care-preparations" in getattr(r, "path", "") for r in server.app.routes)


def test_switching_it_on_mounts_both_routes_behind_the_facility_gate():
    import subprocess
    script = ("import server; from fastapi.routing import APIRoute; "
              "deps={d.dependency for d in server.PRODUCT_FACILITY_DEPS}; "
              "rows=[(sorted(r.methods-{'HEAD'}), r.path, bool({d.call for d in r.dependant.dependencies} & deps)) "
              "for r in server.app.routes if isinstance(r, APIRoute) and 'care-preparations' in r.path]; print(rows)")
    env = {**os.environ, "CARE_PREPARATION_ENABLED": "true"}
    out = subprocess.run([sys.executable, "-c", script], cwd=BACKEND, env=env, capture_output=True, text=True,
                         timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    rows = out.stdout.strip().splitlines()[-1]
    assert rows == ("[(['POST'], '/api/care-preparations', True), "
                    "(['GET'], '/api/horses/{horse_id}/care-preparations', True)]")


def test_preparing_for_c1_records_preparation_and_leaves_c1_pending(_require_mongo):
    async def scenario(db, call):
        task_before = await db.tasks.find_one({"id": "c1"}, {"_id": 0})
        r = await call(GROOM, "POST", "/api/care-preparations", json=_body())
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["replayed"] is False
        row = body["preparation"]
        assert row["id"] == prep.record_id(BARN, "jo", "op-juniper-c1")
        assert (row["horse_id"], row["task_id"], row["task_version"]) == ("juniper", "c1", TASK_VERSION)
        assert (row["prepared_by"], row["prepared_by_role"], row["operation_id"]) == ("jo", "groom", "op-juniper-c1")
        assert row["items"] == [{"kind": "hay", "item": "Timothy hay", "quantity": 2.0, "unit": "flakes"}]
        assert row["administration_recorded"] is False and "fingerprint" not in row
        # C1 is untouched: still pending, same version; nothing administered.
        assert await db.tasks.find_one({"id": "c1"}, {"_id": 0}) == task_before
        for collection in ("task_events", "medication_logs", "feed_tasks", "care_plan_changes"):
            assert await db[collection].count_documents({}) == 0
        assert await db.care_preparations.count_documents({}) == 1
    _run(scenario)


def test_retry_returns_the_same_record_and_a_changed_retry_is_refused(_require_mongo):
    async def scenario(db, call):
        first = await call(GROOM, "POST", "/api/care-preparations", json=_body())
        again = await call(GROOM, "POST", "/api/care-preparations", json=_body(prepared_at=first.json()["preparation"]["prepared_at"]))
        assert again.status_code == 200 and again.json()["replayed"] is True
        assert again.json()["preparation"]["id"] == first.json()["preparation"]["id"]
        changed = await call(GROOM, "POST", "/api/care-preparations", json=_body(
            prepared_at=first.json()["preparation"]["prepared_at"],
            items=[{"kind": "hay", "item": "Timothy hay", "quantity": 3, "unit": "flakes"}]))
        assert changed.status_code == 409
        assert changed.json()["detail"]["code"] == "care_preparation_operation_reused"
        assert await db.care_preparations.count_documents({}) == 1
        # The same operation id from a different person is a different operation.
        other = await call(MANAGER, "POST", "/api/care-preparations", json=_body(
            prepared_at=first.json()["preparation"]["prepared_at"]))
        assert other.status_code == 200 and other.json()["replayed"] is False
        assert await db.care_preparations.count_documents({}) == 2
    _run(scenario)


def test_a_retry_after_the_task_ends_replays_instead_of_refusing(_require_mongo):
    # An offline retry can arrive after C1 was fed. It must return the saved
    # preparation, not a stale refusal.
    async def scenario(db, call):
        first = await call(GROOM, "POST", "/api/care-preparations", json=_body())
        await db.tasks.update_one({"id": "c1"}, {"$set": {"status": "completed",
                                                          "updated_at": "2026-10-25T09:00:00+00:00"}})
        again = await call(GROOM, "POST", "/api/care-preparations", json=_body(
            prepared_at=first.json()["preparation"]["prepared_at"]))
        assert again.status_code == 200, again.text
        assert again.json()["replayed"] is True
        assert again.json()["preparation"]["id"] == first.json()["preparation"]["id"]
    _run(scenario)


def test_concurrent_duplicates_write_once(_require_mongo):
    async def scenario(db, call):
        body = prep.PreparationIn.model_validate(_body())
        horse = {"id": "juniper", "barn_id": BARN}
        results = await asyncio.gather(*[
            prep.record_preparation(db, user=GROOM, barn_id=BARN, horse=horse, body=body) for _ in range(6)])
        assert len({r["preparation"]["id"] for r in results}) == 1
        assert sum(1 for r in results if not r["replayed"]) == 1
        assert await db.care_preparations.count_documents({}) == 1
    _run(scenario)


def test_stale_ended_or_wrong_horse_task_is_refused_without_a_write(_require_mongo):
    async def scenario(db, call):
        stale = await call(GROOM, "POST", "/api/care-preparations", json=_body(task_version="2026-10-24T00:00:00+00:00"))
        assert stale.status_code == 409 and stale.json()["detail"]["code"] == "care_preparation_stale"
        ended = await call(GROOM, "POST", "/api/care-preparations", json=_body(
            operation_id="op-aster-c2", horse_id="aster", task_id="c2"))
        assert ended.status_code == 409 and ended.json()["detail"]["code"] == "care_preparation_stale"
        wrong = await call(GROOM, "POST", "/api/care-preparations", json=_body(
            operation_id="op-aster-c1", horse_id="aster"))
        assert wrong.status_code == 404
        assert await db.care_preparations.count_documents({}) == 0
    _run(scenario)


def test_preparation_without_a_task_is_allowed(_require_mongo):
    async def scenario(db, call):
        body = _body(operation_id="op-free-prep", task_id=None, task_version=None)
        r = await call(GROOM, "POST", "/api/care-preparations", json=body)
        assert r.status_code == 200, r.text
        assert r.json()["preparation"]["task_id"] is None
    _run(scenario)


def test_medication_preparation_is_held_and_unknown_kinds_are_invalid(_require_mongo):
    async def scenario(db, call):
        med = await call(GROOM, "POST", "/api/care-preparations", json=_body(
            items=[{"kind": "medication", "item": "Bute", "quantity": 1, "unit": "g"}]))
        assert med.status_code == 409 and med.json()["detail"]["code"] == "care_preparation_held"
        odd = await call(GROOM, "POST", "/api/care-preparations", json=_body(
            items=[{"kind": "sedative", "item": "x", "quantity": 1, "unit": "ml"}]))
        assert odd.status_code == 422
        assert await db.care_preparations.count_documents({}) == 0
    _run(scenario)


@pytest.mark.parametrize("changes", [
    {"outcome": "not_prepared", "items": []},                                   # missed needs a reason
    {"outcome": "partial", "reason": ""},                                        # partial needs a reason
    {"outcome": "prepared", "items": []},                                        # prepared names what
    {"items": [{"kind": "hay", "item": "Hay", "quantity": 0, "unit": "flakes"}]},
    {"prepared_at": "2026-10-25T07:00:00"},                                     # no offset
    {"prepared_at": "0001-01-01T00:00:00+05:00"},                              # calendar edge
    {"task_version": None},                                                      # task without its version
    {"surprise": True},
])
def test_invalid_input_is_rejected(_require_mongo, changes):
    async def scenario(db, call):
        body = _body(**changes)
        r = await call(GROOM, "POST", "/api/care-preparations", content=_json(body),
                       headers={"content-type": "application/json"})
        assert r.status_code == 422, r.text
        assert await db.care_preparations.count_documents({}) == 0
    _run(scenario)


def test_non_finite_quantity_is_rejected_by_the_model():
    # Checked on the model: FastAPI's default 422 body cannot carry a NaN
    # input back as JSON, which is an app-wide trait of every float field.
    for value in (float("nan"), float("inf")):
        with pytest.raises(ValueError):
            prep.PreparedItem(kind="hay", item="Hay", quantity=value, unit="flakes")


def _json(body):
    import json
    return json.dumps(body, allow_nan=True)


def test_partial_and_not_prepared_record_their_reason(_require_mongo):
    async def scenario(db, call):
        r = await call(GROOM, "POST", "/api/care-preparations", json=_body(
            operation_id="op-partial", outcome="partial", reason="Only one flake left in the bale"))
        assert r.status_code == 200 and r.json()["preparation"]["reason"] == "Only one flake left in the bale"
        r = await call(GROOM, "POST", "/api/care-preparations", json=_body(
            operation_id="op-none-prep", outcome="not_prepared", items=[], reason="Hay delivery late"))
        assert r.status_code == 200 and r.json()["preparation"]["items"] == []
    _run(scenario)


def test_future_time_is_refused(_require_mongo):
    async def scenario(db, call):
        r = await call(GROOM, "POST", "/api/care-preparations", json=_body(
            prepared_at=(_now() + timedelta(hours=1)).isoformat()))
        assert r.status_code == 422
    _run(scenario)


def test_who_may_record_and_read(_require_mongo):
    async def scenario(db, call):
        assert (await call(OWNER, "POST", "/api/care-preparations", json=_body())).status_code == 403
        provider = {"id": "farrier", "role": "service_provider", "barn_id": BARN}
        assert (await call(provider, "POST", "/api/care-preparations", json=_body())).status_code == 403
        assert (await call(OTHER_BARN, "POST", "/api/care-preparations", json=_body())).status_code == 404
        assert (await call(GROOM, "POST", "/api/care-preparations", json=_body())).status_code == 200
        listed = await call(MANAGER, "GET", "/api/horses/juniper/care-preparations", params={"task_id": "c1"})
        assert listed.status_code == 200 and [row["operation_id"] for row in listed.json()] == ["op-juniper-c1"]
        assert (await call(MANAGER, "GET", "/api/horses/juniper/care-preparations",
                           params={"task_id": "c9"})).json() == []
        assert (await call(OWNER, "GET", "/api/horses/juniper/care-preparations")).status_code == 403
        assert (await call(OTHER_BARN, "GET", "/api/horses/juniper/care-preparations")).status_code == 404
    _run(scenario)
