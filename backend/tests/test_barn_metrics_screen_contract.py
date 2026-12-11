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
CAPACITY = "facility.capacity_snapshot"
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
    # FF-37-R003: places with and without a capacity, a live stay, a hold and an ended stay.
    await db.facility_locations.insert_many([
        {"id": "loc-a1", "barn_id": BARN, "name": "A1", "name_key": "a1", "kind": "stall", "capacity": 1, "status": "active", "live": True},
        {"id": "loc-a2", "barn_id": BARN, "name": "A2", "name_key": "a2", "kind": "stall", "capacity": 1, "status": "active", "live": True},
        {"id": "loc-p1", "barn_id": BARN, "name": "Back Paddock", "name_key": "back paddock", "kind": "paddock", "capacity": None,
         "status": "active", "live": True}])
    await db.stall_assignments.insert_many([
        {"id": "sa1", "barn_id": BARN, "data": {"stall_id": "A1", "horse_id": "h1", "horse_name": "Halo", "status": "occupied", "location_id": "loc-a1"}},
        {"id": "sa2", "barn_id": BARN, "data": {"stall_id": "A2", "horse_id": "h2", "horse_name": "Mercury", "status": "hold", "location_id": "loc-a2"}},
        {"id": "sa3", "barn_id": BARN, "archived_at": ago(days=1), "ended_reason": "Moved",
         "data": {"stall_id": "Back Paddock", "horse_name": "Comet", "status": "occupied", "location_id": "loc-p1"}}])


@pytest.fixture
def on_mongo(mongo_url, _require_mongo, monkeypatch):
    from motor.motor_asyncio import AsyncIOMotorClient
    monkeypatch.setenv("COMMS_FEATURES", "report_metrics")
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans,locations")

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
        assert sorted(m["id"] for m in captured["listed"]["metrics"]) == sorted([COACHING, TURNOUT, SETUP, CAPACITY])
        for name, metric in (("coaching", COACHING), ("turnout", TURNOUT), ("setup", SETUP), ("capacity", CAPACITY)):
            response = await api.get(f"/api/analytics/metrics/{metric}")
            assert response.status_code == 200, response.text
            captured[name] = response.json()

    async def empty(db, api, acting):
        for name, metric in (("coaching_empty", COACHING), ("turnout_empty", TURNOUT), ("setup_empty", SETUP),
                             ("capacity_empty", CAPACITY)):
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


def test_with_the_switch_off_there_is_nothing_to_list_or_read(on_mongo, monkeypatch):
    """The whole section is dormant until the switch goes on, the setup card included: it reaches real people."""
    async def scenario(db, api, acting):
        monkeypatch.delenv("COMMS_FEATURES")
        monkeypatch.delenv("FACILITY_FEATURES")
        assert (await api.get("/api/analytics/metrics")).json()["metrics"] == []
        for metric in (SETUP, COACHING, TURNOUT, CAPACITY):
            assert (await api.get(f"/api/analytics/metrics/{metric}")).status_code == 404
    on_mongo(scenario)


def test_turnout_still_needs_its_own_switch_too(on_mongo, monkeypatch):
    async def scenario(db, api, acting):
        monkeypatch.delenv("FACILITY_FEATURES")
        listed = (await api.get("/api/analytics/metrics")).json()["metrics"]
        assert sorted(m["id"] for m in listed) == sorted([SETUP, COACHING])
    on_mongo(scenario)


def test_joining_by_invite_is_not_confirming_setup(on_mongo):
    """Accepting an invite sets completed for anyone but admin and barn_manager. Only /onboarding/complete stamps completed_at."""
    async def scenario(db, api, acting):
        await db.onboarding_progress.update_one({"user_id": "mgr"}, {"$set": {"completed": True}})
        assert (await api.get(f"/api/analytics/metrics/{SETUP}")).json()["confirmed_completion"]["value"] == 0
        await db.onboarding_progress.update_one({"user_id": "mgr"}, {"$set": {"completed_at": ago(days=1)}})
        assert (await api.get(f"/api/analytics/metrics/{SETUP}")).json()["confirmed_completion"]["value"] == 1
    on_mongo(scenario)


def test_a_horse_the_records_cant_place_is_unresolved_not_in(on_mongo):
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.horses.insert_one({"id": "h3", "barn_id": BARN, "name": "Comet"})
        await db.pasture_schedules.insert_many([
            # h1: closed in one block while out in another, and still out there. A conflict, never counted as turnout.
            {"id": "a", "barn_id": BARN, "data": {"status": "complete"}, "horse_ids": ["h1"],
             "move_history": [move("planned", "active", ago(hours=6), ["h1"]), move("active", "complete", ago(hours=2), ["h1"])]},
            {"id": "b", "barn_id": BARN, "data": {"status": "active"}, "horse_ids": ["h1"],
             "move_history": [move("planned", "active", ago(hours=3), ["h1"])]},
            # h2: out, then a weather hold: whether it came in is not recorded.
            {"id": "c", "barn_id": BARN, "data": {"status": "weather_hold"}, "horse_ids": ["h2"],
             "move_history": [move("planned", "active", ago(hours=5), ["h2"]), move("active", "weather_hold", ago(hours=4), ["h2"])]},
            # h3: plainly out.
            {"id": "d", "barn_id": BARN, "data": {"status": "active"}, "horse_ids": ["h3"],
             "move_history": [move("planned", "active", ago(hours=1), ["h3"])]}])
        turnout = (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()
        assert turnout["unresolved_now"] == {"h1": 1, "h2": 1}
        assert turnout["ongoing_turnouts"]["h3"]["value"] == 1
        assert turnout["ongoing_turnouts"]["h1"]["value"] == 0 and turnout["ongoing_turnouts"]["h2"]["value"] == 0
    on_mongo(scenario)


@pytest.mark.parametrize("name,block,horses,no_horse", [
    ("archived_while_out", {"archived_at": ago(hours=2), "data": {"status": "active"}, "horse_ids": ["h1"],
                            "move_history": [move("planned", "active", ago(hours=5), ["h1"])]}, ["h1"], 0),
    ("left_before_bring_in", {"data": {"status": "complete"},
                              "move_history": [move("planned", "active", ago(hours=5), ["h1", "h2"]), move("active", "complete", ago(hours=2), ["h1"])]}, ["h2"], 0),
    ("left_during_a_hold", {"data": {"status": "complete"},
                            "move_history": [move("planned", "active", ago(hours=5), ["h1", "h2"]), move("active", "weather_hold", ago(hours=4), ["h1", "h2"]),
                                             move("weather_hold", "active", ago(hours=3), ["h1", "h2"]), move("active", "complete", ago(hours=2), ["h1"])]}, ["h2"], 0),
    ("moves_name_no_horse", {"data": {"status": "weather_hold"}, "horse_ids": ["h1"],
                             "move_history": [move("planned", "active", ago(hours=5), None), move("active", "weather_hold", ago(hours=4), None)]}, ["h1"], 1),
    ("archived_with_moves_naming_no_horse", {"archived_at": ago(hours=2), "data": {"status": "active"}, "horse_ids": ["h1"],
                                             "move_history": [move("planned", "active", ago(hours=5), None)]}, ["h1"], 1),
], ids=["archived_while_out", "left_before_bring_in", "left_during_a_hold", "moves_name_no_horse", "archived_with_moves_naming_no_horse"])
def test_every_way_the_records_lose_a_horse_reads_unresolved(on_mongo, name, block, horses, no_horse):
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_one({"id": "x", "barn_id": BARN, "horse_ids": ["h1", "h2"], **block})
        turnout = (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()
        assert sorted(turnout["unresolved_now"]) == horses
        assert turnout["unidentified_intervals"] == no_horse
    on_mongo(scenario)


def test_a_later_clean_record_settles_an_old_unknown(on_mongo):
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_many([
            {"id": "old", "barn_id": BARN, "data": {"status": "weather_hold"}, "horse_ids": ["h1"],
             "move_history": [move("planned", "active", ago(days=39), ["h1"]), move("active", "weather_hold", ago(days=39), ["h1"])]},
            {"id": "now", "barn_id": BARN, "data": {"status": "active"}, "horse_ids": ["h1"],
             "move_history": [move("planned", "active", ago(hours=1), ["h1"])]}])
        turnout = (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()
        assert turnout["ongoing_turnouts"]["h1"]["value"] == 1
        assert turnout["unresolved_now"] == {}
    on_mongo(scenario)


@pytest.mark.parametrize("name,moves,extra", [
    ("back_out_after_the_clean_record", [move("planned", "active", ago(hours=10), ["h1"]), move("active", "weather_hold", ago(hours=9), ["h1"]),
                                         move("weather_hold", "active", ago(hours=3), ["h1"]), move("active", "weather_hold", ago(hours=2), ["h1"])], {"data": {"status": "weather_hold"}}),
    ("held_after_the_clean_record", [move("planned", "active", ago(hours=10), ["h1"]), move("active", "weather_hold", ago(hours=2), ["h1"])], {"data": {"status": "weather_hold"}}),
    ("archived_after_the_clean_record", [move("planned", "active", ago(hours=10), ["h1"])], {"data": {"status": "active"}, "archived_at": ago(hours=2)}),
], ids=["back_out_after_the_clean_record", "held_after_the_clean_record", "archived_after_the_clean_record"])
def test_a_clean_record_inside_an_unknown_stretch_settles_nothing(on_mongo, name, moves, extra):
    """Morning and afternoon blocks with a weather hold make this ordinary data."""
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_many([
            {"id": "c", "barn_id": BARN, "horse_ids": ["h1"], "move_history": moves, **extra},
            {"id": "d", "barn_id": BARN, "data": {"status": "complete"}, "horse_ids": ["h1"],
             "move_history": [move("planned", "active", ago(hours=8), ["h1"]), move("active", "complete", ago(hours=7), ["h1"])]}])
        assert (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()["unresolved_now"] == {"h1": 1}
    on_mongo(scenario)


def test_going_back_out_counts_as_the_last_word_on_a_horse(on_mongo):
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_many([
            {"id": "c", "barn_id": BARN, "horse_ids": ["h1"], "data": {"status": "complete"},
             "move_history": [move("planned", "active", ago(hours=10), ["h1", "h2"]), move("active", "weather_hold", ago(hours=9), ["h1", "h2"]),
                              move("weather_hold", "active", ago(hours=3), ["h1", "h2"]), move("active", "complete", ago(hours=2), ["h1"])]},
            {"id": "d", "barn_id": BARN, "data": {"status": "complete"}, "horse_ids": ["h2"],
             "move_history": [move("planned", "active", ago(hours=8), ["h2"]), move("active", "complete", ago(hours=7), ["h2"])]}])
        assert (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()["unresolved_now"] == {"h2": 1}
    on_mongo(scenario)


@pytest.mark.parametrize("name,moved,on_block", [
    ("joined_a_running_block", ["h1"], ["h1", "h2"]),
    ("moves_name_no_horse", None, ["h2"]),
], ids=["joined_a_running_block", "moves_name_no_horse"])
def test_a_running_block_naming_a_horse_outranks_an_older_clean_record(on_mongo, name, moved, on_block):
    """Adding a horse to a running block writes no move, so the block's own list is the latest word."""
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_many([
            {"id": "c", "barn_id": BARN, "horse_ids": on_block, "data": {"status": "active"},
             "move_history": [move("planned", "active", ago(hours=10), moved)]},
            {"id": "d", "barn_id": BARN, "data": {"status": "complete"}, "horse_ids": ["h2"],
             "move_history": [move("planned", "active", ago(hours=8), ["h2"]), move("active", "complete", ago(hours=7), ["h2"])]}])
        assert (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()["unresolved_now"].get("h2") == 1
    on_mongo(scenario)


@pytest.mark.parametrize("name,moves,horse", [
    ("back_out_unreadable", [move("planned", "active", ago(hours=10), ["h1"]), move("active", "weather_hold", ago(hours=9), ["h1"]),
                             move("weather_hold", "active", "not a time", ["h1"]), move("active", "weather_hold", "also not", ["h1"])], "h1"),
    ("hold_unreadable", [move("planned", "active", ago(hours=10), ["h1"]), move("active", "weather_hold", "not a time", ["h1"])], "h1"),
], ids=["back_out_unreadable", "hold_unreadable"])
def test_a_last_word_that_cant_be_read_settles_nothing(on_mongo, name, moves, horse):
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_many([
            {"id": "c", "barn_id": BARN, "horse_ids": [horse], "data": {"status": "weather_hold"}, "move_history": moves},
            {"id": "d", "barn_id": BARN, "data": {"status": "complete"}, "horse_ids": [horse],
             "move_history": [move("planned", "active", ago(hours=8), [horse]), move("active", "complete", ago(hours=7), [horse])]}])
        assert (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()["unresolved_now"] == {horse: 1}
    on_mongo(scenario)


def test_going_back_out_at_an_unreadable_time_settles_nothing(on_mongo):
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_many([
            {"id": "c", "barn_id": BARN, "horse_ids": ["h1"], "data": {"status": "complete"},
             "move_history": [move("planned", "active", ago(hours=10), ["h1", "h2"]), move("active", "weather_hold", ago(hours=9), ["h1", "h2"]),
                              move("weather_hold", "active", "not a time", ["h1", "h2"]), move("active", "complete", ago(hours=2), ["h1"])]},
            {"id": "d", "barn_id": BARN, "data": {"status": "complete"}, "horse_ids": ["h2"],
             "move_history": [move("planned", "active", ago(hours=8), ["h2"]), move("active", "complete", ago(hours=7), ["h2"])]}])
        assert (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()["unresolved_now"] == {"h2": 1}
    on_mongo(scenario)


@pytest.mark.parametrize("name,last,extra", [
    ("then_held", [move("active", "weather_hold", ago(hours=4), ["h1", "h2"])], {"data": {"status": "weather_hold"}}),
    ("then_archived", [], {"data": {"status": "active"}, "archived_at": ago(hours=2)}),
], ids=["then_held", "then_archived"])
def test_a_horse_added_to_a_running_block_is_not_lost_when_the_block_stops(on_mongo, name, last, extra):
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_one({"id": "c", "barn_id": BARN, "horse_ids": ["h1", "h2"],
                                               "move_history": [move("planned", "active", ago(hours=6), ["h1"]), *last], **extra})
        turnout = (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()
        assert sorted(turnout["unresolved_now"]) == ["h1", "h2"]
        assert turnout["unknown_intervals"]["h2"]["value"] == 1
    on_mongo(scenario)


def test_a_horse_named_only_on_a_hold_move_is_not_lost(on_mongo):
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_one({"id": "c", "barn_id": BARN, "horse_ids": ["h1"], "data": {"status": "weather_hold"},
                                               "move_history": [move("planned", "active", ago(hours=6), ["h1"]),
                                                                move("active", "weather_hold", ago(hours=4), ["h1", "h2"])]})
        assert sorted((await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()["unresolved_now"]) == ["h1", "h2"]
    on_mongo(scenario)


def test_a_running_block_whose_list_cant_be_read_stays_on_record(on_mongo):
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_one({"id": "c", "barn_id": BARN, "horse_ids": None, "data": {"status": "active"},
                                               "move_history": [move("planned", "active", ago(hours=6), ["h1"])]})
        turnout = (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()
        assert turnout["unresolved_now"] == {"h1": 1}
        assert turnout["unidentified_intervals"] == 1 and turnout["complete"] is False
    on_mongo(scenario)


def test_a_clean_record_after_the_hold_does_settle_it(on_mongo):
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_many([
            {"id": "c", "barn_id": BARN, "horse_ids": ["h1"], "data": {"status": "weather_hold"},
             "move_history": [move("planned", "active", ago(hours=10), ["h1"]), move("active", "weather_hold", ago(hours=9), ["h1"])]},
            {"id": "d", "barn_id": BARN, "data": {"status": "complete"}, "horse_ids": ["h1"],
             "move_history": [move("planned", "active", ago(hours=8), ["h1"]), move("active", "complete", ago(hours=7), ["h1"])]}])
        assert (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()["unresolved_now"] == {}
    on_mongo(scenario)


def test_records_that_contradict_each_other_settle_nothing(on_mongo):
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_many([
            {"id": "held", "barn_id": BARN, "data": {"status": "weather_hold"}, "horse_ids": ["h1"],
             "move_history": [move("planned", "active", ago(hours=10), ["h1"]), move("active", "weather_hold", ago(hours=9), ["h1"])]},
            {"id": "one", "barn_id": BARN, "data": {"status": "complete"}, "horse_ids": ["h1"],
             "move_history": [move("planned", "active", ago(hours=8), ["h1"]), move("active", "complete", ago(hours=6), ["h1"])]},
            {"id": "two", "barn_id": BARN, "data": {"status": "complete"}, "horse_ids": ["h1"],
             "move_history": [move("planned", "active", ago(hours=7), ["h1"]), move("active", "complete", ago(hours=5), ["h1"])]}])
        turnout = (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()
        assert turnout["conflicting_intervals"]["h1"]["value"] == 2
        assert turnout["unresolved_now"] == {"h1": 1}
    on_mongo(scenario)


def test_an_earlier_clean_record_does_not_settle_a_later_unknown(on_mongo):
    async def scenario(db, api, acting):
        await db.pasture_schedules.delete_many({})
        await db.pasture_schedules.insert_many([
            {"id": "early", "barn_id": BARN, "data": {"status": "complete"}, "horse_ids": ["h1"],
             "move_history": [move("planned", "active", ago(days=2), ["h1"]), move("active", "complete", ago(days=1), ["h1"])]},
            {"id": "late", "barn_id": BARN, "data": {"status": "weather_hold"}, "horse_ids": ["h1"],
             "move_history": [move("planned", "active", ago(hours=2), ["h1"]), move("active", "weather_hold", ago(hours=1), ["h1"])]}])
        assert (await api.get(f"/api/analytics/metrics/{TURNOUT}")).json()["unresolved_now"] == {"h1": 1}
    on_mongo(scenario)


def test_a_trainer_who_moved_barns_keeps_their_hours_not_a_name(on_mongo):
    async def scenario(db, api, acting):
        await db.users.insert_many([{"id": "moved", "role": "trainer", "barn_id": "barn-other", "full_name": "Moved Away"},
                                    {"id": "guest", "role": "trainer", "barn_id": "barn-other", "full_name": "Works Here"}])
        await db.account_memberships.insert_many([
            {"id": "m-moved", "user_id": "moved", "account_type": "facility", "barn_id": "barn-other", "account_id": BARN,
             "role": "trainer", "role_status": "active", "membership_status": "active"},
            {"id": "m-guest", "user_id": "guest", "account_type": "facility", "barn_id": BARN, "account_id": BARN,
             "role": "trainer", "role_status": "active", "membership_status": "active"}])
        await db.lessons.insert_many([
            {"id": "l3", "barn_id": BARN, "trainer_id": "moved", "start_time": ago(days=4), "duration_min": 30, "completed": True},
            {"id": "l4", "barn_id": BARN, "trainer_id": "guest", "start_time": ago(days=5), "duration_min": 30, "completed": True}])
        # A rejected role here, and a mirror row left behind: neither places them at this barn.
        await db.users.insert_many([{"id": "rejected", "role": "trainer", "barn_id": "barn-other", "full_name": "Rejected Role"},
                                    {"id": "mirrored", "role": "trainer", "barn_id": "barn-other", "full_name": "Stale Mirror"}])
        await db.account_memberships.insert_many([
            {"id": "m-rej", "user_id": "rejected", "account_type": "facility", "barn_id": BARN, "account_id": BARN,
             "role": "trainer", "role_status": "rejected", "membership_status": "active"},
            {"id": "m-mir", "user_id": "mirrored", "account_type": "facility", "barn_id": BARN, "account_id": BARN, "source": "users_mirror",
             "role": "trainer", "role_status": "active", "membership_status": "active"}])
        await db.lessons.insert_many([
            {"id": "l5", "barn_id": BARN, "trainer_id": "rejected", "start_time": ago(days=4), "duration_min": 30, "completed": True},
            {"id": "l6", "barn_id": BARN, "trainer_id": "mirrored", "start_time": ago(days=4), "duration_min": 30, "completed": True}])
        coaching = (await api.get(f"/api/analytics/metrics/{COACHING}")).json()
        assert coaching["names"] == {"sam": "Sam Rivers", "guest": "Works Here"}
        assert coaching["booked_lesson_minutes"]["moved"]["value"] == 30
    on_mongo(scenario)


def test_capacity_needs_the_location_dictionary_too(on_mongo, monkeypatch):
    async def scenario(db, api, acting):
        monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
        listed = (await api.get("/api/analytics/metrics")).json()["metrics"]
        assert sorted(m["id"] for m in listed) == sorted([SETUP, COACHING, TURNOUT])
        assert (await api.get(f"/api/analytics/metrics/{CAPACITY}")).status_code == 404
    on_mongo(scenario)


def test_capacity_counts_live_stays_and_says_what_it_cannot_total(on_mongo):
    async def scenario(db, api, acting):
        capacity = (await api.get(f"/api/analytics/metrics/{CAPACITY}")).json()
        assert capacity["usable_capacity"] == {"paddock": EMPTY, "stall": {"value": 2, "fact_kind": "recorded"}}
        assert capacity["occupied"]["stall"]["value"] == 1 and capacity["held"]["stall"]["value"] == 1
        assert capacity["occupied"]["paddock"]["value"] == 0           # the ended stay is history
        assert capacity["occupancy_rate"] == {"paddock": EMPTY, "stall": {"value": 1.0, "fact_kind": "recorded"}}
        assert capacity["time_zone"] == "America/Chicago"
    on_mongo(scenario)
