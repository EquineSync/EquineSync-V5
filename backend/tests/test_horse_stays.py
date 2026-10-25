"""FF-12 arrival checklist: one case per arrival, four role projections over
the same items, readiness that is only readiness, a factual arrival, and
days 1 to 5 counted from the barn-local arrival date. Runs on an isolated
loopback replica set (the open-case index and positional updates are real)."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from urllib.parse import urlparse
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import hlc_features
from core import horse_stays as hs
from routes import horse_stays as stay_routes


def _u(uid, role, barn):
    return {"id": uid, "role": role, "barn_id": barn, "email": f"{uid}@x.test", "full_name": uid.title()}


USERS = {u["id"]: u for u in (
    _u("olive", "horse_owner", "barn-a"), _u("mgr", "barn_manager", "barn-b"), _u("groom", "groom", "barn-b"),
    _u("tb", "trainer", "barn-b"), _u("tb2", "trainer", "barn-b"), _u("mgr-a", "barn_manager", "barn-a"),
    _u("bo", "barn_owner", "barn-b"),
)}


def _run(callback, monkeypatch, *, on=True):
    url = os.getenv("HLC_TEST_MONGO_URL") or os.getenv("PAYER_TEST_MONGO_URL")
    if not url:
        pytest.skip("Set HLC_TEST_MONGO_URL to an isolated loopback replica set")
    parsed = urlparse(url)
    if parsed.hostname not in {"127.0.0.1", "localhost"} or parsed.username or "," in parsed.netloc:
        raise RuntimeError("Only isolated loopback Mongo is permitted")
    monkeypatch.setenv(hlc_features.ENV_VAR, stay_routes.FEATURE if on else "")
    monkeypatch.setattr("routes.horse_stays.audit.record", AsyncMock())

    async def main():
        client = AsyncIOMotorClient(url, serverSelectionTimeoutMS=2000)
        db = client["es_hlc_stays_" + uuid4().hex]
        await db.users.insert_many([dict(u) for u in USERS.values()])
        await db.barns.insert_many([{"id": "barn-a", "name": "Alder", "status": "active"},
                                    {"id": "barn-b", "name": "Birch", "status": "active",
                                     "timezone": "America/Los_Angeles"}])
        await db.horses.insert_many([
            {"id": "h-1", "barn_id": "barn-b", "name": "Bella", "owner_id": "olive", "primary_owner_id": "olive",
             "trainer_id": "tb"},
            {"id": "h-2", "barn_id": "barn-a", "name": "Cody", "owner_id": "olive", "primary_owner_id": "olive"},
            {"id": "h-3", "barn_id": "barn-a", "name": "Dot", "owner_id": "bo"}])
        holder = {"user": USERS["mgr"]}

        async def current():
            return dict(holder["user"])

        app = FastAPI()
        app.include_router(stay_routes.build_router(db=db, get_current_user=current), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                def as_user(uid):
                    holder["user"] = USERS[uid]
                    return c
                await callback(as_user, db)
        finally:
            await client.drop_database(db.name)
            client.close()

    asyncio.run(main())


async def _open(as_user, horse_id="h-1", rid="open-0001", **extra):
    made = await as_user("mgr").post("/api/horse-stays", json={"horse_id": horse_id, "request_id": rid, **extra})
    assert made.status_code == 200, made.text
    return made.json()


def _items(view, stage=None):
    return [i for s in view["stages"] for i in s["items"] if stage in (None, s["stage"])]


def _item(view, key):
    return next(i for i in _items(view) if i["key"] == key)


async def _arrive(as_user, stay, at, rid="arrive-0001", uid="groom", **extra):
    return await as_user(uid).post(f"/api/horse-stays/{stay['id']}/arrival", json={
        "request_id": rid, "version": stay["version"], "actual_at": at, "location": "Barn B, stall 7", **extra})


def test_switched_off_shows_nothing_new_and_says_why(monkeypatch):
    async def check(as_user, db):
        caps = (await as_user("mgr").get("/api/horse-stays/capabilities")).json()
        assert caps["available"] is False and caps["reason"]
        assert (await as_user("mgr").get("/api/horse-stays")).status_code == 404
        assert (await as_user("mgr").post("/api/horse-stays", json={"horse_id": "h-1", "request_id": "open-0001"})
                ).status_code == 404
    _run(check, monkeypatch, on=False)


def test_four_roles_see_one_item_set_in_every_arrival_stage(monkeypatch):
    async def check(as_user, db):
        stay = await _open(as_user)
        await db.horses.update_one({"id": "h-1"}, {"$set": {"secondary_owner_ids": ["bo"]}})
        seen = {}
        for uid, role in (("olive", "owner"), ("mgr", "management"), ("groom", "care_staff"), ("tb", "trainer")):
            view = (await as_user(uid).get(f"/api/horse-stays/{stay['id']}")).json()
            assert view["my_roles"] == [role]
            for stage in hs.STAGES[hs.ARRIVAL]:
                keys = [i["key"] for i in _items(view, stage)]
                assert keys, (role, stage)  # every role has a version of every arrival stage
                assert keys == view["role_views"][role][stage]
                seen[(role, stage)] = keys
        assert len(seen) == 12
        assert "agreement" in seen[("owner", "pre_arrival")] and "agreement" not in seen[("care_staff", "pre_arrival")]
        assert "contacts" not in seen[("trainer", "pre_arrival")]
        # Readiness counts only what this person can see.
        trainer = (await as_user("tb").get(f"/api/horse-stays/{stay['id']}")).json()["readiness"]
        assert trainer["total"] == 3 and set(trainer["open"]) == {"identity", "care_instructions", "planned_space"}
        # A barn owner who also owns the horse holds two roles and sees each item once.
        both = (await as_user("bo").get(f"/api/horse-stays/{stay['id']}")).json()
        assert both["my_roles"] == ["management", "owner"]
        keys = [i["key"] for i in _items(both)]
        assert len(keys) == len(set(keys)) == len(hs.ARRIVAL_ITEMS)
        # Another trainer at the barn, and a manager elsewhere, have no role here.
        assert (await as_user("tb2").get(f"/api/horse-stays/{stay['id']}")).status_code == 404
        assert (await as_user("mgr-a").get(f"/api/horse-stays/{stay['id']}")).status_code == 404
    _run(check, monkeypatch)


def test_opening_an_arrival(monkeypatch):
    async def check(as_user, db):
        assert (await as_user("groom").post("/api/horse-stays", json={"horse_id": "h-1", "request_id": "open-0001"})
                ).status_code == 403
        # A horse at another barn needs a move open to this one.
        assert (await as_user("mgr").post("/api/horse-stays", json={"horse_id": "h-2", "request_id": "open-0002"})
                ).status_code == 404
        await db.horse_move_requests.insert_one({"id": "hmv_1", "kind": "facility", "horse_id": "h-2",
                                                 "destination_barn_id": "barn-b", "status": "awaiting_destination"})
        incoming = await _open(as_user, "h-2", "open-0003", expected_date="2026-11-01")
        assert incoming["expected_date"] == "2026-11-01" and incoming["barn_id"] == "barn-b"
        again = await as_user("mgr").post("/api/horse-stays", json={"horse_id": "h-2", "request_id": "open-0003"})
        assert again.status_code == 200 and again.json()["id"] == incoming["id"]
        duplicate = await as_user("mgr").post("/api/horse-stays", json={"horse_id": "h-2", "request_id": "open-0004"})
        assert duplicate.status_code == 409
        listed = (await as_user("mgr").get("/api/horse-stays?kind=arrival")).json()
        assert [s["id"] for s in listed["items"]] == [incoming["id"]] and listed["filters"]["kind"] == "arrival"
        assert [s["id"] for s in (await as_user("olive").get("/api/horse-stays")).json()["items"]] == [incoming["id"]]
    _run(check, monkeypatch)


def test_readiness_items_follow_responsibility_and_never_overwrite(monkeypatch):
    async def check(as_user, db):
        stay = await _open(as_user)
        url = f"/api/horse-stays/{stay['id']}/items/"
        assert (await as_user("olive").post(url + "planned_space", json={
            "request_id": "item-0001", "rev": 0, "status": "done"})).status_code == 403
        assert (await as_user("groom").post(url + "agreement", json={
            "request_id": "item-0002", "rev": 0, "status": "done"})).status_code == 404
        assert (await as_user("olive").post(url + "health_documents", json={
            "request_id": "item-0003", "rev": 0, "status": "not_applicable"})).status_code == 422
        done = await as_user("olive").post(url + "contacts", json={"request_id": "item-0004", "rev": 0, "status": "done"})
        assert done.status_code == 200, done.text
        assert _item(done.json(), "contacts")["rev"] == 1
        replay = await as_user("olive").post(url + "contacts", json={"request_id": "item-0004", "rev": 0, "status": "done"})
        assert replay.status_code == 200 and _item(replay.json(), "contacts")["rev"] == 1
        # Management changes the same item from an older view: refused with what it is now.
        stale = await as_user("mgr").post(url + "contacts", json={"request_id": "item-0005", "rev": 0,
                                                                  "status": "needs_info"})
        assert stale.status_code == 409
        assert stale.json()["detail"]["current"]["status"] == "done"
        corrected = await as_user("mgr").post(url + "contacts", json={"request_id": "item-0006", "rev": 1,
                                                                      "status": "needs_info", "note": "Vet number?"})
        assert corrected.status_code == 200
        row = await db.horse_stays.find_one({"id": stay["id"]})
        contacts = next(i for i in row["items"] if i["key"] == "contacts")
        assert [h["status"] for h in contacts["history"]] == ["open", "done"]
        readiness = corrected.json()["readiness"]
        assert readiness["needs_info"] == ["contacts"] and readiness["settled"] == 0
        assert "not arrival" in readiness["meaning"]
    _run(check, monkeypatch)


def test_arrival_is_factual_and_days_count_from_the_barn_local_date(monkeypatch):
    async def check(as_user, db):
        stay = await _open(as_user, planned_departure_date="2026-10-21")
        # 05:00 UTC on 20 Oct is still 19 Oct in Los Angeles.
        assert (await _arrive(as_user, stay, "2026-10-20T05:00:00+00:00", uid="tb")).status_code == 403
        assert (await _arrive(as_user, stay, (datetime.now(timezone.utc) + timedelta(days=1)).isoformat())
                ).status_code == 422
        assert (await _arrive(as_user, stay, "2026-10-20T05:00:00")).status_code == 422
        assert (await _arrive(as_user, stay, "1900-01-01T00:00:00Z")).status_code == 422
        # An unrelated checklist change does not stop the arrival being recorded.
        ticked = await as_user("olive").post(f"/api/horse-stays/{stay['id']}/items/belongings", json={
            "request_id": "item-0001", "rev": 0, "status": "done"})
        assert ticked.status_code == 200 and ticked.json()["version"] > stay["version"]
        arrived = await _arrive(as_user, stay, "2026-10-20T05:00:00Z", observations="Quiet, slight swelling LF",
                                belongings_received="Halter, two blankets")
        assert arrived.status_code == 200, arrived.text
        view = arrived.json()
        assert view["arrival"]["local_date"] == "2026-10-19"
        assert view["arrival"]["received_by_name"] == "Groom"
        assert "contacts" in view["arrival"]["readiness_open_at_arrival"]
        days = [i for i in _items(view, "days_1_5")]
        assert [d["suggested_date"] for d in days] == ["2026-10-19", "2026-10-20", "2026-10-21", "2026-10-22",
                                                       "2026-10-23"]
        # The days have passed; nothing completed itself.
        assert all(d["status"] == "open" and "date_passed_unrecorded" in d["flags"] for d in days)
        assert "after_planned_departure" in _item(view, "day_4")["flags"]
        trainer = (await as_user("tb").get(f"/api/horse-stays/{stay['id']}")).json()
        assert "observations" not in trainer["arrival"] and trainer["arrival"]["location"] == "Barn B, stall 7"
        again = await _arrive(as_user, stay, "2026-10-20T05:00:00Z")
        assert again.status_code == 200 and again.json()["version"] == view["version"]
        assert (await _arrive(as_user, {**stay, "version": view["version"]}, "2026-10-20T06:00:00Z",
                              rid="arrive-0002")).status_code == 409
        url = f"/api/horse-stays/{stay['id']}/items/"
        assert (await as_user("groom").post(url + "day_5", json={
            "request_id": "day-00001", "rev": 0, "status": "skipped"})).status_code == 422
        skipped = await as_user("groom").post(url + "day_5", json={
            "request_id": "day-00002", "rev": 0, "status": "not_applicable", "reason": "Left on day 3"})
        assert skipped.status_code == 200
        assert (await as_user("groom").post(url + "day_1", json={
            "request_id": "day-00003", "rev": 0, "suggested_date": "2026-10-18"})).status_code == 422
        assert (await as_user("groom").post(url + "day_1", json={
            "request_id": "day-00005", "rev": 0, "suggested_date": ""})).status_code == 422
        # The id of an earlier change cannot stand for a different one.
        reused = await as_user("groom").post(url + "day_1", json={"request_id": "day-00002", "rev": 0, "status": "done"})
        assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"
        assert (await as_user("olive").post(url + "day_1", json={
            "request_id": "day-00004", "rev": 0, "status": "done"})).status_code == 403
    _run(check, monkeypatch)


def test_a_review_is_done_on_or_after_its_day(monkeypatch):
    async def check(as_user, db):
        stay = await _open(as_user)
        url = f"/api/horse-stays/{stay['id']}/items/"
        assert (await as_user("groom").post(url + "day_1", json={
            "request_id": "day-00001", "rev": 0, "status": "done"})).status_code == 422  # no arrival yet
        view = (await _arrive(as_user, stay, datetime.now(timezone.utc).isoformat())).json()
        day2 = _item(view, "day_2")
        assert "done" not in day2["allowed_statuses"] and day2["can_move_date"]
        assert (await as_user("groom").post(url + "day_2", json={
            "request_id": "day-00002", "rev": 0, "status": "done"})).status_code == 422
        moved = await as_user("groom").post(url + "day_2", json={
            "request_id": "day-00003", "rev": 0, "suggested_date": view["arrival"]["local_date"]})
        assert moved.status_code == 200
        assert "done" in _item(moved.json(), "day_2")["allowed_statuses"]
    _run(check, monkeypatch)


def test_closing_keeps_open_items_open(monkeypatch):
    async def check(as_user, db):
        stay = await _open(as_user)
        finish = f"/api/horse-stays/{stay['id']}/finish"
        assert (await as_user("mgr").post(finish, json={"request_id": "fin-00001", "version": 1,
                                                        "outcome": "closed"})).status_code == 409
        assert (await as_user("mgr").post(finish, json={"request_id": "fin-00002", "version": 1,
                                                        "outcome": "cancelled"})).status_code == 422
        view = (await _arrive(as_user, stay, "2026-10-20T05:00:00Z")).json()
        assert (await as_user("groom").post(finish, json={"request_id": "fin-00003", "version": view["version"],
                                                          "outcome": "closed"})).status_code == 403
        closed = await as_user("mgr").post(finish, json={"request_id": "fin-00004", "version": view["version"],
                                                         "outcome": "closed"})
        assert closed.status_code == 200, closed.text
        assert closed.json()["status"] == "closed"
        row = await db.horse_stays.find_one({"id": stay["id"]})
        assert "day_1" in row["left_open"] and all(i["status"] == "open" for i in row["items"])
        assert not any(i["can_update"] for i in _items(closed.json()))
        assert (await as_user("groom").post(f"/api/horse-stays/{stay['id']}/items/day_1", json={
            "request_id": "day-00001", "rev": 0, "status": "skipped", "reason": "x"})).status_code == 409
        assert (await as_user("mgr").post(finish, json={"request_id": "fin-00005", "version": closed.json()["version"],
                                                        "outcome": "closed"})).status_code == 409
    _run(check, monkeypatch)
