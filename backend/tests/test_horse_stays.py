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
        unexplained = await as_user("mgr").post(url + "contacts", json={"request_id": "item-0007", "rev": 1,
                                                                        "status": "needs_info"})
        assert unexplained.status_code == 422  # changing a recorded outcome needs its reason
        corrected = await as_user("mgr").post(url + "contacts", json={"request_id": "item-0006", "rev": 1,
                                                                      "status": "needs_info", "note": "Vet number?",
                                                                      "reason": "Vet number missing"})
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


# ---- departures (FF-12 R005 to R007) -------------------------------------------

async def _plan(as_user, uid="mgr", rid="plan-00001", **extra):
    body = {"horse_id": "h-1", "kind": "departure", "request_id": rid, "departure_type": "physical_departure",
            "planned_date": "2026-11-15", "destination": "Cedar Yard", **extra}
    return await as_user(uid).post("/api/horse-stays", json=body)


def test_all_four_roles_see_every_departure_stage(monkeypatch):
    async def check(as_user, db):
        made = await _plan(as_user, uid="olive")  # the owner may plan it
        assert made.status_code == 200, made.text
        stay = made.json()
        for uid, role in (("olive", "owner"), ("mgr", "management"), ("groom", "care_staff"), ("tb", "trainer")):
            view = (await as_user(uid).get(f"/api/horse-stays/{stay['id']}")).json()
            for stage in hs.STAGES[hs.DEPARTURE]:
                assert view["role_views"][role][stage], (role, stage)
        assert (await _plan(as_user, uid="groom", rid="plan-00002")).status_code == 403
        assert (await _plan(as_user, uid="mgr", rid="plan-00003")).status_code == 409  # one open departure
        caps = (await as_user("mgr").get("/api/horse-stays/capabilities")).json()
        assert "physical_departure" in caps["departure_types"]
        assert not any(u["action"] == "departures" for u in caps["unavailable"])
    _run(check, monkeypatch)


def test_the_last_week_is_a_plan_and_care_continues(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user)).json()
        assert "continue at this barn until the departure is recorded" in stay["care_continues"]
        moved = await as_user("olive").post(f"/api/horse-stays/{stay['id']}/plan", json={
            "request_id": "plan-00010", "version": stay["version"], "planned_date": "2026-11-20"})
        assert moved.status_code == 200 and moved.json()["plan"]["planned_date"] == "2026-11-20"
        retyped = await as_user("mgr").post(f"/api/horse-stays/{stay['id']}/plan", json={
            "request_id": "plan-00011", "version": moved.json()["version"], "departure_type": "service_ending"})
        keys = [i["key"] for i in _items(retyped.json())]
        assert "space_released" not in keys and "belongings_gathered" not in keys and "access_review" in keys
        ticked = await as_user("mgr").post(f"/api/horse-stays/{stay['id']}/items/access_review", json={
            "request_id": "item-00012", "rev": 0, "status": "done"})
        back = await as_user("mgr").post(f"/api/horse-stays/{stay['id']}/plan", json={
            "request_id": "plan-00013", "version": ticked.json()["version"], "departure_type": "physical_departure"})
        assert back.status_code == 409
    _run(check, monkeypatch)


def test_departure_is_a_fact_and_open_work_becomes_follow_up(monkeypatch):
    async def check(as_user, db):
        await db.invoices.insert_one({"id": "inv-1", "horse_id": "h-1", "status": "open", "amount": 500})
        stay = (await _plan(as_user)).json()
        url = f"/api/horse-stays/{stay['id']}"
        await as_user("mgr").post(f"{url}/items/records_handoff", json={"request_id": "item-00001", "rev": 0, "status": "done"})
        # Space steps wait for the departure.
        assert _item((await as_user("mgr").get(url)).json(), "space_released")["allowed_statuses"] == []
        assert (await as_user("olive").post(f"{url}/departure", json={
            "request_id": "dep-000001", "actual_at": "2026-10-20T15:00:00Z"})).status_code == 403
        left = await as_user("groom").post(f"{url}/departure", json={
            "request_id": "dep-000002", "actual_at": "2026-10-20T15:00:00Z", "location": "Trailer, Cedar Yard",
            "departed_with": "Smith Transport", "records_handed": "partly"})
        assert left.status_code == 200, left.text
        view = left.json()
        assert view["care_continues"] is None and view["departure"]["records_handed"] == "partly"
        assert sorted(o["kind"] for o in view["obligations"]) == ["belongings", "notes", "notes"]  # the groom's share
        managed = (await as_user("mgr").get(url)).json()
        kinds = sorted(o["kind"] for o in managed["obligations"])
        assert kinds == ["access", "belongings", "financial", "notes", "notes"]  # records_handoff was done
        assert all(i["allowed_statuses"] == [] for i in _items(view, "last_week"))
        trainer = (await as_user("tb").get(url)).json()
        assert "departed_with" not in trainer["departure"]
        assert {o["kind"] for o in trainer["obligations"]} == {"notes"}
        groom = (await as_user("groom").get(url)).json()
        assert "financial" not in {o["kind"] for o in groom["obligations"]}

        # Space: released, then cleaned, then ready; never ready while dirty.
        item = lambda v, k: _item(v, k)  # noqa: E731
        assert item(view, "space_cleaned")["allowed_statuses"] == []
        assert (await as_user("groom").post(f"{url}/items/space_cleaned", json={
            "request_id": "space-0001", "rev": 0, "status": "done"})).status_code == 422
        r = await as_user("mgr").post(f"{url}/items/space_released", json={"request_id": "space-0002", "rev": 0, "status": "done"})
        r = await as_user("groom").post(f"{url}/items/space_cleaned", json={"request_id": "space-0003", "rev": 0, "status": "done"})
        r = await as_user("mgr").post(f"{url}/items/space_ready", json={"request_id": "space-0004", "rev": 0, "status": "done"})
        assert r.status_code == 200
        assert "open" not in item(r.json(), "space_cleaned")["allowed_statuses"]

        # Follow-up: kept with its responsible role; resolving money records it, settles nothing.
        fin = next(o for o in managed["obligations"] if o["kind"] == "financial")
        assert (await as_user("mgr").post(f"{url}/obligations/{fin['id']}", json={
            "request_id": "ob-000001", "rev": 0, "status": "resolved"})).status_code == 422
        closed = await as_user("mgr").post(f"{url}/finish", json={
            "request_id": "fin-000001", "version": r.json()["version"], "outcome": "closed"})
        assert closed.status_code == 200 and closed.json()["status"] == "closed"
        assert closed.json()["open_obligations"] == 5
        settled = await as_user("mgr").post(f"{url}/obligations/{fin['id']}", json={
            "request_id": "ob-000002", "rev": 0, "status": "resolved", "disposition": "Final invoice sent to owner"})
        assert settled.status_code == 200
        assert next(o for o in settled.json()["obligations"] if o["id"] == fin["id"])["status"] == "resolved"
        assert (await db.invoices.find_one({"id": "inv-1"}))["status"] == "open"
        assert (await db.horses.find_one({"id": "h-1"}))["barn_id"] == "barn-b"  # recording moved nothing
        added = await as_user("mgr").post(f"{url}/obligations", json={
            "request_id": "ob-000003", "kind": "belongings", "description": "Spare halter left in tack room",
            "responsible_role": "owner"})
        assert added.status_code == 200
        assert (await as_user("groom").post(f"{url}/obligations", json={
            "request_id": "ob-000004", "kind": "notes", "description": "x", "responsible_role": "trainer"})).status_code == 403
    _run(check, monkeypatch)


def test_temporary_absence_holds_the_space(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user, departure_type="temporary_absence", destination="Show at Lexington")).json()
        keys = [i["key"] for i in _items(stay)]
        assert "space_released" not in keys and "care_handoff" in keys and "access_review" not in keys
    _run(check, monkeypatch)


def _stale(monkeypatch, snapshot):
    """Make the next load return what a person read earlier."""
    original = hs.load
    calls = {"n": 0}

    async def load(db, user, stay_id):
        calls["n"] += 1
        return snapshot if calls["n"] == 1 else await original(db, user, stay_id)
    monkeypatch.setattr(hs, "load", load)


def test_departure_and_space_writes_refuse_a_stale_read(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user, notice_reference="Notice given 1 Oct per board agreement")).json()
        url = f"/api/horse-stays/{stay['id']}"
        groom = dict(USERS["groom"])
        stale = await hs.load(db, groom, stay["id"])
        await as_user("mgr").post(f"{url}/items/access_review", json={"request_id": "item-00001", "rev": 0, "status": "done"})
        _stale(monkeypatch, stale)
        with pytest.raises(hs.HTTPException) as refused:
            await hs.record_departure(db, groom, stay["id"], request_id="dep-000001", actual_at="2026-10-20T15:00:00Z")
        assert refused.value.status_code == 409
        monkeypatch.undo()
        monkeypatch.setenv(hlc_features.ENV_VAR, stay_routes.FEATURE)
        left = await as_user("groom").post(f"{url}/departure", json={"request_id": "dep-000002", "actual_at": "2026-10-20T15:00:00Z"})
        assert "access" not in [o["kind"] for o in (await as_user("mgr").get(url)).json()["obligations"]]
        await as_user("mgr").post(f"{url}/items/space_released", json={"request_id": "space-0001", "rev": 0, "status": "done"})
        stale = await hs.load(db, groom, stay["id"])  # released is done here
        reopened = await as_user("mgr").post(f"{url}/items/space_released", json={
            "request_id": "space-0002", "rev": 1, "status": "open", "reason": "Released too early"})
        assert reopened.status_code == 200, reopened.text
        _stale(monkeypatch, stale)
        with pytest.raises(hs.HTTPException) as dirty:
            await hs.update_item(db, groom, stay["id"], "space_cleaned", request_id="space-0003", rev=0, status="done")
        assert dirty.value.status_code == 409
        monkeypatch.undo()
        current = await db.horse_stays.find_one({"id": stay["id"]})
        cleaned = next(i for i in current["items"] if i["key"] == "space_cleaned")
        assert cleaned["status"] == "open" and left.status_code == 200
    _run(check, monkeypatch)


def test_departure_disclosure_and_edges(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user, notice_reference="Notice given 1 Oct per board agreement")).json()
        url = f"/api/horse-stays/{stay['id']}"
        assert stay["plan"]["notice_reference"]
        groom = (await as_user("groom").get(url)).json()
        assert "notice_reference" not in groom["plan"] and groom["plan"]["planned_date"]
        # A request id is bound to the kind it opened.
        reused = await as_user("mgr").post("/api/horse-stays", json={"horse_id": "h-1", "request_id": "plan-00001"})
        assert reused.status_code == 409
        await as_user("groom").post(f"{url}/departure", json={"request_id": "dep-000001", "actual_at": "2026-10-20T15:00:00Z"})
        frozen = await as_user("mgr").post(f"{url}/items/access_review", json={"request_id": "item-00001", "rev": 0, "note": "late"})
        assert frozen.status_code == 409
        # A horse with no barn cannot have a departure planned.
        await db.horses.insert_one({"id": "h-9", "name": "Nowhere", "owner_id": "olive", "primary_owner_id": "olive"})
        assert (await as_user("olive").post("/api/horse-stays", json={
            "horse_id": "h-9", "kind": "departure", "request_id": "plan-00009", "departure_type": "service_ending",
            "planned_date": "2026-11-01"})).status_code == 404
    _run(check, monkeypatch)


def test_follow_up_cannot_be_added_to_a_cancelled_departure(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user)).json()
        url = f"/api/horse-stays/{stay['id']}"
        mgr = dict(USERS["mgr"])
        stale = await hs.load(db, mgr, stay["id"])
        assert (await as_user("mgr").post(f"{url}/finish", json={
            "request_id": "fin-000001", "version": stay["version"], "outcome": "cancelled", "reason": "Owner stayed"})).status_code == 200
        _stale(monkeypatch, stale)
        with pytest.raises(hs.HTTPException) as refused:
            await hs.add_obligation(db, mgr, stay["id"], request_id="ob-000001", kind="records",
                                    description="Send records", responsible_role="management")
        assert refused.value.status_code == 409
    _run(check, monkeypatch)


# ---- notices and corrections (FF-12 R008) ---------------------------------------

def test_notices_reach_someone_who_works_here_by_a_second_barn_membership(monkeypatch):
    async def check(as_user, db):
        await db.users.insert_one({"id": "guest-mgr", "email": "guest-mgr@example.test", "full_name": "Guest", "role": "groom",
                                   "barn_id": "barn-elsewhere", "email_verified": True, "account_status": "active",
                                   "role_status": "active"})
        await db.account_memberships.insert_one({"user_id": "guest-mgr", "barn_id": "barn-b", "account_type": "facility",
                                                 "membership_status": "active", "role": "barn_manager", "role_status": "active"})
        stay = await _open(as_user)
        opened = await db.notifications.find({"event_id": stay["id"]}, {"_id": 0}).to_list(50)
        guest = [n for n in opened if n["user_id"] == "guest-mgr"]
        assert guest, "told by the role held here, not the home role"
        assert guest[0]["barn_id"] == "barn-b"   # the notice says which barn it is about
    _run(check, monkeypatch)


def test_notices_go_once_per_person_to_current_relationships(monkeypatch):
    async def check(as_user, db):
        await db.horses.update_one({"id": "h-1"}, {"$set": {"secondary_owner_ids": ["bo"]}})  # bo: owner and management
        stay = await _open(as_user)
        opened = await db.notifications.find({"event_id": stay["id"]}, {"_id": 0}).to_list(50)
        assert sorted(n["user_id"] for n in opened) == ["bo", "olive"]  # not the manager who opened it; bo once
        url = f"/api/horse-stays/{stay['id']}"
        asked = await as_user("mgr").post(f"{url}/items/contacts", json={"request_id": "item-00001", "rev": 0, "status": "needs_info"})
        assert asked.status_code == 200
        needs = [n["user_id"] for n in await db.notifications.find({"event_type": "horse_stay.needs_info"}).to_list(50)]
        assert sorted(needs) == ["bo", "olive"]  # the owner is responsible; management sees it too
        # The trainer is no longer assigned when the horse arrives: no notice for them.
        await db.horses.update_one({"id": "h-1"}, {"$set": {"trainer_id": None}})
        arrived = await _arrive(as_user, stay, "2026-10-20T05:00:00Z")
        assert arrived.status_code == 200
        again = await _arrive(as_user, stay, "2026-10-20T05:00:00Z")  # replay
        arrivals = [n["user_id"] for n in await db.notifications.find({"event_type": "horse_stay.arrival"}).to_list(50)]
        assert sorted(arrivals) == ["bo", "mgr", "olive"] and again.status_code == 200
        outcomes = (await as_user("olive").get(url)).json()["notices"]
        assert [o["event_key"] for o in outcomes] == ["opened", "needs_info:contacts:1", "arrival"]
        await db.notifications.update_many({"user_id": "olive"}, {"$set": {"read_at": "2026-10-25T00:00:00Z"}})
        outcomes = (await as_user("mgr").get(url)).json()["notices"]
        assert next(o for o in outcomes if o["event_key"] == "arrival")["read"] == 1
        assert "notices" not in (await as_user("groom").get(url)).json()
    _run(check, monkeypatch)


def test_a_failed_notice_does_not_undo_the_event(monkeypatch):
    async def check(as_user, db):
        async def broken(*args, **kwargs):
            raise RuntimeError("inbox unavailable")
        monkeypatch.setattr(hs, "_current_people", broken)
        stay = await _open(as_user)
        assert stay["status"] == "open"
        row = await db.horse_stays.find_one({"id": stay["id"]})
        assert row["notices"][0]["outcome"] == "failed"
    _run(check, monkeypatch)


def test_correcting_the_arrival_keeps_the_original_and_flags_recorded_reviews(monkeypatch):
    async def check(as_user, db):
        stay = await _open(as_user)
        view = (await _arrive(as_user, stay, "2026-10-20T05:00:00Z")).json()  # local 19 Oct
        url = f"/api/horse-stays/{stay['id']}"
        done = await as_user("groom").post(f"{url}/items/day_1", json={"request_id": "day-00001", "rev": 0, "status": "done"})
        version = done.json()["version"]
        assert (await as_user("groom").post(f"{url}/corrections", json={
            "request_id": "corr-0001", "version": version, "reason": "x", "actual_at": "2026-10-21T18:00:00Z"})).status_code == 403
        assert (await as_user("mgr").post(f"{url}/corrections", json={
            "request_id": "corr-0002", "version": version, "reason": " ", "actual_at": "2026-10-21T18:00:00Z"})).status_code == 422
        fixed = await as_user("mgr").post(f"{url}/corrections", json={
            "request_id": "corr-0003", "version": version, "reason": "Trailer was two days late",
            "actual_at": "2026-10-21T18:00:00Z"})
        assert fixed.status_code == 200, fixed.text
        body = fixed.json()
        assert body["arrival"]["local_date"] == "2026-10-21"
        assert body["corrections"][0]["previous"]["local_date"] == "2026-10-19"
        assert body["corrections"][0]["reason"] == "Trailer was two days late"
        day1, day2 = _item(body, "day_1"), _item(body, "day_2")
        assert day1["suggested_date"] == "2026-10-19" and "review_after_correction" in day1["flags"]
        assert day2["suggested_date"] == "2026-10-22" and "review_after_correction" not in day2["flags"]
        assert view["arrival"]["local_date"] == "2026-10-19"
        # Changing day 1's recorded outcome is itself a correction, with a reason kept in history.
        changed = await as_user("groom").post(f"{url}/items/day_1", json={
            "request_id": "day-00002", "rev": day1["rev"], "status": "skipped", "reason": "Was not reviewed after all"})
        assert changed.status_code == 200 and "review_after_correction" not in _item(changed.json(), "day_1")["flags"]
        row = await db.horse_stays.find_one({"id": stay["id"]})
        history = next(i for i in row["items"] if i["key"] == "day_1")["history"]
        assert history[-1]["status"] == "done" and history[-1]["correction_reason"] == "Was not reviewed after all"
    _run(check, monkeypatch)


def test_the_same_event_is_noticed_once(monkeypatch):
    async def check(as_user, db):
        stay = await _open(as_user)
        case, horse, _ = await hs.load(db, dict(USERS["mgr"]), stay["id"])
        for _ in range(2):  # e.g. a retry after a lost response
            await hs.notify(db, case, horse, event_key="arrival", title="Bella has arrived",
                            roles_wanted=set(hs.ROLES), actor=USERS["mgr"])
        row = await db.horse_stays.find_one({"id": stay["id"]})
        assert [n["event_key"] for n in row["notices"]].count("arrival") == 1
        assert await db.notifications.count_documents({"event_type": "horse_stay.arrival", "user_id": "olive"}) == 1
    _run(check, monkeypatch)


def test_notice_record_and_corrections_respect_what_each_role_may_see(monkeypatch):
    async def check(as_user, db):
        stay = (await _plan(as_user)).json()
        url = f"/api/horse-stays/{stay['id']}"
        await as_user("groom").post(f"{url}/departure", json={"request_id": "dep-000001", "actual_at": "2026-10-20T15:00:00Z"})
        await as_user("mgr").post(f"{url}/obligations", json={
            "request_id": "ob-000001", "kind": "notes", "description": "Bites when tacked; warn the receiver",
            "responsible_role": "care_staff"})
        owner = (await as_user("olive").get(url)).json()
        assert not any("Bites" in n["title"] for n in owner["notices"])
        assert any("Bites" in n["title"] for n in (await as_user("mgr").get(url)).json()["notices"])
        assert (await db.notifications.count_documents({"user_id": "groom", "event_type": "horse_stay.obligation"})) == 1
        assert all(n["outcome"] == "queued" for n in (await as_user("mgr").get(url)).json()["notices"]
                   if n["event_key"] != "opened")
        # Suspended accounts get nothing.
        await db.users.update_one({"id": "groom"}, {"$set": {"account_status": "suspended"}})
        await as_user("mgr").post(f"{url}/obligations", json={
            "request_id": "ob-000002", "kind": "space", "description": "Mats out", "responsible_role": "care_staff"})
        assert (await db.notifications.count_documents({"user_id": "groom", "event_type": "horse_stay.obligation"})) == 1
        await as_user("mgr").post(f"{url}/corrections", json={
            "request_id": "corr-0001", "version": (await as_user("mgr").get(url)).json()["version"],
            "reason": "Left an hour later", "actual_at": "2026-10-20T16:00:00Z"})
        trainer = (await as_user("tb").get(url)).json()
        assert trainer["corrections"] and "reason" not in trainer["corrections"][0]
        assert (await as_user("mgr").get(url)).json()["corrections"][0]["reason"] == "Left an hour later"
    _run(check, monkeypatch)


def test_correction_keeps_hand_moved_dates_and_a_flag_can_be_confirmed(monkeypatch):
    async def check(as_user, db):
        stay = await _open(as_user)
        view = (await _arrive(as_user, stay, "2026-10-20T05:00:00Z")).json()  # local 19 Oct
        url = f"/api/horse-stays/{stay['id']}"
        moved = await as_user("groom").post(f"{url}/items/day_3", json={"request_id": "day-00001", "rev": 0, "suggested_date": "2026-10-25"})
        done = await as_user("groom").post(f"{url}/items/day_1", json={"request_id": "day-00002", "rev": 0, "status": "done"})
        version = done.json()["version"]
        same = await as_user("mgr").post(f"{url}/corrections", json={
            "request_id": "corr-0001", "version": version, "reason": "x", "actual_at": "2026-10-20T05:00:00+00:00"})
        assert same.status_code == 422  # nothing actually changes
        fixed = (await as_user("mgr").post(f"{url}/corrections", json={
            "request_id": "corr-0002", "version": version, "reason": "Two days late", "actual_at": "2026-10-21T18:00:00Z"})).json()
        day2, day3 = _item(fixed, "day_2"), _item(fixed, "day_3")
        assert day2["suggested_date"] == "2026-10-22" and day2["rev"] == 1
        assert day3["suggested_date"] == "2026-10-25" and "review_after_correction" in day3["flags"]
        # A stale client's change made before the correction is refused.
        assert (await as_user("groom").post(f"{url}/items/day_2", json={
            "request_id": "day-00003", "rev": 0, "suggested_date": "2026-10-23"})).status_code == 409
        day1 = _item(fixed, "day_1")
        confirmed = await as_user("groom").post(f"{url}/items/day_1", json={"request_id": "day-00004", "rev": day1["rev"], "status": "done"})
        assert confirmed.status_code == 200 and "review_after_correction" not in _item(confirmed.json(), "day_1")["flags"]
        noted = await as_user("groom").post(f"{url}/items/day_3", json={"request_id": "day-00005", "rev": day3["rev"], "note": "Vet visit"})
        assert "review_after_correction" in _item(noted.json(), "day_3")["flags"]  # a note is not a review
        assert moved.status_code == 200 and view
    _run(check, monkeypatch)
