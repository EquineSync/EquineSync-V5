"""The barn measures on the Reports page are tested against what the routes really return (FF-37-R005, R007, R012, R013).

This drives the real routes on real Mongo and compares each response's shape with
frontend/src/components/__fixtures__/barn_metric_routes.json, which the Jest tests read. To regenerate after a deliberate
change:
  UPDATE_METRICS_FIXTURE=1 python -m pytest backend/tests/test_barn_metrics_screen_contract.py
"""
import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from core.mongo import mongo_client_kwargs

FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "__fixtures__" / "barn_metric_routes.json"
BARN = "barn-m"
COACHING = "trainer.coaching_time"
TURNOUT = "facility.turnout_intervals"
SETUP = "adoption.barn_setup_progress"
EMPTY = {"value": None, "missing": "no_telemetry"}


def shape(value):
    if isinstance(value, dict):
        return {key: shape(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    return type(value).__name__ if value is not None else "null"


def ago(**delta):
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()


def move(frm, to, at, ids):
    return {"from": frm, "to": to, "at": at, "by_user_id": "mgr", "horse_ids": ids}


async def world(db):
    await db.barns.insert_one({"id": BARN, "name": "Cedar Barn", "status": "active", "timezone": "America/Chicago"})
    await db.users.insert_many([
        {"id": "mgr", "role": "barn_manager", "barn_id": BARN, "full_name": "Mgr"},
        {"id": "sam", "role": "trainer", "barn_id": BARN, "full_name": "Sam Rivers"},
        {"id": "groom-1", "role": "groom", "barn_id": BARN, "full_name": "Groom"}])
    await db.account_memberships.insert_one({"id": "m-mgr", "user_id": "mgr", "barn_id": BARN, "account_type": "facility",
                                             "role": "barn_manager", "role_status": "active", "membership_status": "active"})
    await db.onboarding_progress.insert_one({"user_id": "mgr", "barn_id": BARN, "steps": {"barn": "complete"}, "completed": False})
    await db.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Halo"}, {"id": "h2", "barn_id": BARN, "name": "Mercury"}])
    await db.lessons.insert_many([
        {"id": "l1", "barn_id": BARN, "trainer_id": "sam", "start_time": ago(days=2), "duration_min": 135, "completed": True},
        {"id": "l2", "barn_id": BARN, "trainer_id": "gone-1", "start_time": ago(days=3), "duration_min": 60, "completed": True}])
    await db.training.insert_one({"id": "t1", "barn_id": BARN, "trainer_id": "sam", "date": ago(days=2)[:10]})
    await db.pasture_schedules.insert_many([
        {"id": "b1", "barn_id": BARN, "data": {"pasture": "North", "status": "complete"}, "horse_ids": ["h1"],
         "move_history": [move("planned", "active", ago(days=2, hours=3), ["h1"]), move("active", "complete", ago(days=2), ["h1"])]},
        {"id": "b2", "barn_id": BARN, "data": {"pasture": "South", "status": "active"}, "horse_ids": ["h2"],
         "move_history": [move("planned", "active", ago(hours=1), ["h2"])]}])


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setenv("COMMS_FEATURES", "report_metrics")
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")

    def run(scenario, seed=True):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_barn_metrics_test_" + uuid.uuid4().hex]
            try:
                if seed:
                    await world(db)
                else:
                    await db.barns.insert_one({"id": BARN, "name": "Empty Barn", "status": "active"})
                from core.auth import require_setup_role
                from routes.analytics import build_router
                acting = {"user": {"id": "mgr", "role": "barn_manager", "barn_id": BARN}}
                app = FastAPI()
                app.include_router(build_router(db, lambda: dict(acting["user"]), require_setup_role), prefix="/api")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as api:
                    await scenario(db, api, acting)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def test_the_screens_fixture_is_what_the_routes_return(on_mongo):
    captured = {}

    async def filled(db, api, acting):
        listed = await api.get("/api/analytics/metrics")
        assert listed.status_code == 200, listed.text
        captured["listed"] = listed.json()
        assert sorted(m["id"] for m in captured["listed"]["metrics"]) == sorted([COACHING, TURNOUT, SETUP])
        for name, metric in (("coaching", COACHING), ("turnout", TURNOUT), ("setup", SETUP)):
            response = await api.get(f"/api/analytics/metrics/{metric}")
            assert response.status_code == 200, response.text
            captured[name] = response.json()

    async def empty(db, api, acting):
        for name, metric in (("coaching_empty", COACHING), ("turnout_empty", TURNOUT), ("setup_empty", SETUP)):
            captured[name] = (await api.get(f"/api/analytics/metrics/{metric}")).json()
    on_mongo(filled)
    on_mongo(empty, seed=False)
    if os.environ.get("UPDATE_METRICS_FIXTURE"):
        FIXTURE.parent.mkdir(exist_ok=True)
        FIXTURE.write_text(json.dumps(captured, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert set(recorded) == set(captured)
    for name, response in captured.items():
        assert shape(response) == shape(recorded[name]), name


def test_names_sit_beside_the_series_and_an_unknown_id_stays_unnamed(on_mongo):
    async def scenario(db, api, acting):
        coaching = (await api.get(f"/api/analytics/metrics/{COACHING}")).json()
        assert coaching["names"] == {"sam": "Sam Rivers"}   # gone-1 has no account, so no name is made up
        assert coaching["booked_lesson_minutes"]["sam"] == {"value": 135, "fact_kind": "booked"}
        assert coaching["explicit_actual_minutes"]["sam"] == EMPTY
        turnout = (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()
        assert turnout["names"] == {"h1": "Halo", "h2": "Mercury"}
        assert turnout["turnout_minutes"]["h2"] == EMPTY
        assert turnout["ongoing_turnouts"]["h2"]["value"] == 1
    on_mongo(scenario)


def test_a_horse_at_another_barn_is_not_named(on_mongo):
    async def scenario(db, api, acting):
        await db.horses.update_one({"id": "h1"}, {"$set": {"barn_id": "barn-other"}})
        turnout = (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()
        assert "h1" not in turnout["names"]
    on_mongo(scenario)


def test_an_empty_barn_reads_as_nothing_recorded_never_zero(on_mongo):
    async def scenario(db, api, acting):
        coaching = (await api.get(f"/api/analytics/metrics/{COACHING}")).json()
        assert coaching["booked_lesson_minutes"] == EMPTY and coaching["names"] == {}
        turnout = (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()
        assert turnout["turnout_minutes"] == EMPTY and turnout["names"] == {}
    on_mongo(scenario, seed=False)


def test_staff_who_cannot_manage_the_barn_read_nothing(on_mongo):
    async def scenario(db, api, acting):
        acting["user"] = {"id": "groom-1", "role": "groom", "barn_id": BARN}
        assert (await api.get("/api/analytics/metrics")).status_code == 403
        assert (await api.get(f"/api/analytics/metrics/{COACHING}")).status_code == 403
    on_mongo(scenario)


def test_with_the_switches_off_only_the_always_on_measure_is_listed(on_mongo, monkeypatch):
    async def scenario(db, api, acting):
        monkeypatch.delenv("COMMS_FEATURES")
        monkeypatch.delenv("FACILITY_FEATURES")
        listed = (await api.get("/api/analytics/metrics")).json()["metrics"]
        assert [m["id"] for m in listed] == [SETUP]
        assert (await api.get(f"/api/analytics/metrics/{COACHING}")).status_code == 404
    on_mongo(scenario)
