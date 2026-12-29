"""FF-09-R005 piece 1: each horse's written weather and gear instructions beside its turnout, behind
CARE_WEATHER_CONTEXT_ENABLED (off).

The unit tests need no database. The route tests read the staff turnout list on a real local MongoDB, as the other
turnout tests do (test_turnout_truth.run).
"""
import asyncio

import httpx
import pytest
from fastapi import FastAPI

from core import recovery_turnout
from core import turnout_written_instructions as written
from task_engine import build_router as task_router
from test_turnout_truth import run

SWITCH = written.SWITCH
JUNIPER = {"weather_rules": "Fly sheet and fly mask on sunny days.\nNo turnout in thunderstorms.",
           "required_apparel": "Fly mask"}


# ---------------- unit: no database ----------------

class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def find(self, query, projection=None):
        wanted = set(query["horse_id"]["$in"])
        rows = [row for row in self.rows if row.get("horse_id") in wanted]

        class _Cursor:
            async def to_list(self, length=None):
                return rows
        return _Cursor()


class _DB:
    def __init__(self, profiles):
        self.horse_care_profiles = _Rows(profiles)


def _by_horse(profiles, ids):
    return asyncio.run(written.by_horse(_DB(profiles), ids))


def test_the_switch_is_off_unless_set(monkeypatch):
    monkeypatch.delenv(SWITCH, raising=False)
    assert written.enabled() is False
    assert written.enabled({SWITCH: "0"}) is False and written.enabled({SWITCH: " TRUE "}) is True


def test_each_instruction_is_kept_as_written_and_nothing_written_is_left_out():
    got = _by_horse([
        {"horse_id": "juniper", "turnout": dict(JUNIPER)},
        {"horse_id": "willow", "turnout": {"weather_rules": "   ", "required_apparel": ""}},
        {"horse_id": "aster", "turnout": {"required_apparel": ["Sun sheet", " ", "Fly boots"]}},
        {"horse_id": "comet", "turnout": None},
        {"horse_id": "dune"},
    ], ["juniper", "willow", "aster", "comet", "dune"])
    assert got == {"juniper": JUNIPER, "aster": {"required_apparel": "Sun sheet, Fly boots"}}


def test_only_the_horses_asked_for_are_read():
    got = _by_horse([{"horse_id": "juniper", "turnout": dict(JUNIPER)}], ["willow"])
    assert got == {}
    assert _by_horse([{"horse_id": "juniper", "turnout": dict(JUNIPER)}], []) == {}


def test_a_task_lists_its_own_horses_in_order_each_once():
    found = {"juniper": dict(JUNIPER), "aster": {"required_apparel": "Sun sheet"}}
    task = {"linked_horse_ids": ["aster", "willow", "juniper", "aster"]}
    assert written.for_task(task, found) == [{"horse_id": "aster", "required_apparel": "Sun sheet"},
                                             {"horse_id": "juniper", **JUNIPER}]
    assert written.for_task({"linked_horse_ids": None}, found) == []


# ---------------- the staff turnout read, on a real local MongoDB ----------------

async def fixture(db, *, user_extra=None):
    user = {"id": "worker", "role": "groom", "barn_id": "barn", "home_barn_id": "barn", **(user_extra or {})}
    await db.barns.insert_one({"id": "barn", "status": "active"})
    await db.horses.insert_many([
        {"id": "juniper", "barn_id": "barn", "name": "Juniper", "status": "active"},
        {"id": "willow", "barn_id": "barn", "name": "Willow", "status": "active", "removed_custodian_user_ids": []}])
    await db.horse_care_profiles.insert_many([
        {"id": "hcp_juniper", "horse_id": "juniper", "barn_id": "barn", "turnout": dict(JUNIPER)},
        {"id": "hcp_willow", "horse_id": "willow", "barn_id": "barn",
         "turnout": {"weather_rules": "Rug below freezing", "required_apparel": "Turnout rug"}}])
    tasks = [{"id": "both", "tenant_id": "default", "barn_id": "barn", "title": "Morning turnout",
              "category": "turnout_out", "status": "scheduled", "linked_horse_ids": ["juniper", "willow"],
              "scheduled_at": "2026-10-19T18:00:00+00:00",
              "payload": {"paddock": "Pasture A", "group": "Mares", "gear": ["Fly mask"]}},
             {"id": "willow-only", "tenant_id": "default", "barn_id": "barn", "title": "Evening turnout",
              "category": "turnout_in", "status": "scheduled", "linked_horse_ids": ["willow"],
              "scheduled_at": "2026-10-19T23:00:00+00:00", "payload": {"paddock": "Pasture B"}}]
    await db.tasks.insert_many([dict(task) for task in tasks])
    app = FastAPI()

    async def actor():
        return user
    app.include_router(task_router(db=db, get_current_user=actor), prefix="/api")
    return app


def client_for(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")


async def _rows(app):
    async with client_for(app) as client:
        response = await client.get("/api/tasks")
    assert response.status_code == 200, response.text
    return {row["id"]: row for row in response.json()["items"]}


@pytest.mark.requires_mongo
def test_with_the_switch_off_the_turnout_read_is_as_before(_require_mongo, monkeypatch):
    monkeypatch.delenv(SWITCH, raising=False)

    async def check(db):
        rows = await _rows(await fixture(db))
        assert set(rows) == {"both", "willow-only"}
        assert all("turnout_written_instructions" not in row for row in rows.values())
    run(check)


@pytest.mark.requires_mongo
def test_with_the_switch_on_each_horse_s_written_instructions_are_beside_its_turnout(_require_mongo, monkeypatch):
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        app = await fixture(db)
        rows = await _rows(app)
        assert rows["both"]["turnout_written_instructions"] == [
            {"horse_id": "juniper", **JUNIPER},
            {"horse_id": "willow", "weather_rules": "Rug below freezing", "required_apparel": "Turnout rug"}]
        assert rows["willow-only"]["turnout_written_instructions"] == [
            {"horse_id": "willow", "weather_rules": "Rug below freezing", "required_apparel": "Turnout rug"}]
        # The task's own plan is untouched, and the record's source version doesn't change with the switch.
        assert rows["both"]["payload"] == {"paddock": "Pasture A", "group": "Mares", "gear": ["Fly mask"]}
        stored = await db.tasks.find_one({"id": "both"}, {"_id": 0})
        assert rows["both"]["turnout_source_version"] == recovery_turnout.source_version(stored)
        assert "turnout_written_instructions" not in stored   # a read writes nothing
    run(check)


@pytest.mark.requires_mongo
def test_a_horse_with_nothing_written_lists_nothing_and_no_instruction_is_made_up(_require_mongo, monkeypatch):
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        app = await fixture(db)
        await db.horse_care_profiles.update_one({"horse_id": "willow"}, {"$set": {"turnout": {"buddies": "Aster"}}})
        rows = await _rows(app)
        assert rows["both"]["turnout_written_instructions"] == [{"horse_id": "juniper", **JUNIPER}]
        assert rows["willow-only"]["turnout_written_instructions"] == []
    run(check)


@pytest.mark.requires_mongo
def test_a_horse_whose_owner_removed_the_reader_shows_no_turnout_and_none_of_its_instructions(
        _require_mongo, monkeypatch):
    monkeypatch.setenv(SWITCH, "1")

    async def check(db):
        app = await fixture(db)
        await db.horses.update_one({"id": "willow"}, {"$set": {"removed_custodian_user_ids": ["worker"]}})
        rows = await _rows(app)
        assert "willow-only" not in rows and "both" not in rows   # FD-27: neither task is shown (as on main)
        assert "Rug below freezing" not in repr(rows) and "Turnout rug" not in repr(rows)
    run(check)
