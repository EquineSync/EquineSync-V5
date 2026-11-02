"""Grouped provider visits organised by the barn (FF-10-R004..R006), behind CARE_GROUP_VISITS_ENABLED, on top of
Providers' visit requests (shared-writer contract, 1 Nov 2026). Real MongoDB through the router; Providers' own
create, withdraw, get and accept run for real."""
from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from core import care_group_visits as gv
from routes.care_group_visits import build_router

BARN = "gv-barn"
VET, MANAGER, OWNER1, OWNER2, MGR_OWNER = "gv-vet", "gv-manager", "gv-owner-1", "gv-owner-2", "gv-mgr-owner"
ROLES = {VET: "veterinarian", MANAGER: "barn_manager", OWNER1: "horse_owner", OWNER2: "horse_owner",
         MGR_OWNER: "barn_manager"}
BACKEND = Path(__file__).resolve().parents[1]


def later(**kw):
    return (datetime.now(timezone.utc) + timedelta(**kw)).isoformat()


def earlier(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(gv.ENV, "1")
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Group Barn", "status": "active", "timezone": "America/Los_Angeles"})
    for uid, role in ROLES.items():
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.subscriptions.insert_one({"id": "gv-sub", "owner_user_id": VET, "plan_tier_code": "service_provider_premium",
                                 "status": "active"})
    db.horses.insert_many([{"id": "gv-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER1},
                           {"id": "gv-h2", "barn_id": BARN, "name": "Comet", "owner_id": OWNER2},
                           {"id": "gv-h3", "barn_id": BARN, "name": "Dot", "owner_id": MGR_OWNER},
                           {"id": "gv-h4", "barn_id": BARN, "name": "Nogrant", "owner_id": OWNER2}])
    db.horse_provider_assignments.insert_many([
        {"id": f"gv-hpa-{x}", "horse_id": x, "barn_id": BARN, "provider_user_id": VET, "status": "active",
         "category": "vet"} for x in ("gv-h1", "gv-h2", "gv-h3")])
    return db


def run(db, steps):
    """Drive the router as several people over one real database."""
    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        actor = {}
        app = FastAPI()
        app.include_router(build_router(db=mongo[db.name], get_current_user=lambda: dict(actor)), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                async def as_(uid, method, path, **kw):
                    actor.clear()
                    actor.update({"id": uid, "role": ROLES[uid], "barn_id": BARN, "full_name": uid.title()})
                    return await getattr(client, method)(path, **kw)
                return await steps(as_, mongo[db.name])
        finally:
            mongo.close()
    return asyncio.run(go())


BODY = {"provider_user_id": VET, "category": "vet", "service": "Spring vaccinations",
        "timing": {"mode": "day", "day": (datetime.now(timezone.utc) + timedelta(days=6)).date().isoformat()}}


async def _make(as_, uid=MANAGER, **over):
    r = await as_(uid, "post", "/api/care/group-visits", json={**BODY, "request_id": f"gv-create-{len(over)}-x", **over})
    assert r.status_code == 200, r.text
    return r.json()["group_visit"]


def test_management_organises_and_every_change_keeps_its_before_and_after(on, db):
    async def steps(as_, mdb):
        made = await _make(as_)
        again = await as_(MANAGER, "post", "/api/care/group-visits", json={**BODY, "request_id": "gv-create-0-x"})
        assert again.json()["replayed"] is True and again.json()["group_visit"]["id"] == made["id"]
        assert (await as_(OWNER1, "post", "/api/care/group-visits", json={**BODY, "request_id": "gv-owner-try"})).status_code == 403
        gid = made["id"]
        r = await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h2", json={"need": "Coggins", "order": 2})
        assert r.status_code == 200, r.text
        edit = await as_(MANAGER, "patch", f"/api/care/group-visits/{gid}",
                         json={"location": "Wash rack", "expected_version": r.json()["group_visit"]["version"]})
        assert edit.status_code == 200 and edit.json()["changed"] is True
        stale = await as_(MANAGER, "patch", f"/api/care/group-visits/{gid}", json={"location": "x", "expected_version": 1})
        assert stale.status_code == 409
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert [h["action"] for h in row["history"]] == ["created", "roster_set", "edited"]
        assert row["history"][2]["before"] == {"location": None} and row["history"][2]["after"] == {"location": "Wash rack"}
    run(db, steps)


def test_an_owner_signs_up_their_own_horse_and_a_late_one_waits_for_review(on, db):
    async def steps(as_, mdb):
        made = await _make(as_, signup_deadline=later(days=1))
        gid = made["id"]
        ok = await as_(OWNER1, "post", f"/api/care/group-visits/{gid}/sign-up/gv-h1", json={"need": "Shots"})
        assert ok.status_code == 200 and ok.json()["late"] is False
        assert ok.json()["group_visit"]["roster"] == [{"horse_id": "gv-h1", "checked": True, "need": "Shots",
                                                       "late": False, "review": None}]
        assert (await as_(OWNER1, "post", f"/api/care/group-visits/{gid}/sign-up/gv-h2")).status_code == 403  # not theirs
        # Past the deadline: shown, unchecked, and sending waits for management's review.
        await mdb.care_group_visits.update_one({"id": gid}, {"$set": {"signup_deadline": earlier(hours=1)}})
        late = await as_(OWNER2, "post", f"/api/care/group-visits/{gid}/sign-up/gv-h2")
        assert late.status_code == 200 and late.json()["late"] is True
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert [(r["horse_id"], r["checked"], r["late"]) for r in row["roster"]] == [("gv-h1", True, False),
                                                                                    ("gv-h2", False, True)]
        held = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert held.status_code == 409 and held.json()["detail"]["code"] == "group_visit_late_unreviewed"
        reviewed = await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h2", json={"checked": True})
        assert [r["review"] for r in reviewed.json()["group_visit"]["roster"]] == [None, "included"]
        # The owner side sees only its own horse's row.
        mine = await as_(OWNER1, "get", f"/api/care/group-visits/{gid}")
        assert [r["horse_id"] for r in mine.json()["roster"]] == ["gv-h1"] and "history" not in mine.json()
    run(db, steps)


def test_sending_is_one_providers_request_per_version_and_a_change_withdraws_and_resends(on, db):
    async def steps(as_, mdb):
        gid = (await _make(as_))["id"]
        for hid in ("gv-h1", "gv-h2"):
            await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/{hid}", json={})
        sent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert sent.status_code == 200, sent.text
        req = await mdb.provider_visit_requests.find_one({"id": sent.json()["request"]["id"]})
        assert req["operation_id"] == f"cgv-{gid}-v1" and req["source"] == {"kind": "care_group_visit", "id": gid}
        assert req["horse_ids"] == ["gv-h1", "gv-h2"] and req["requested_as"] == "management"
        replay = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": req["respond_by"]})
        assert replay.json()["request"]["id"] == req["id"] and replay.json()["group_visit"]["send_version"] == 1
        # A change while the request is open is held until management sends again, which withdraws and resends.
        row = (await as_(MANAGER, "get", f"/api/care/group-visits/{gid}")).json()
        moved = await as_(MANAGER, "patch", f"/api/care/group-visits/{gid}",
                          json={"timing": {"mode": "day", "day": (datetime.now(timezone.utc) + timedelta(days=8)).date().isoformat()},
                                "expected_version": row["version"]})
        assert moved.json()["group_visit"]["resend_needed"] is True
        resent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert resent.status_code == 200, resent.text
        old = await mdb.provider_visit_requests.find_one({"id": req["id"]})
        new = await mdb.provider_visit_requests.find_one({"id": resent.json()["request"]["id"]})
        assert old["status"] == "withdrawn" and new["operation_id"] == f"cgv-{gid}-v2"
        assert [r["version"] for r in resent.json()["group_visit"]["requests"]] == [1, 2]
        assert await mdb.provider_visit_requests.count_documents({"source.id": gid}) == 2
    run(db, steps)


def test_a_group_of_only_the_managers_own_horses_is_refused(on, db):
    async def steps(as_, mdb):
        gid = (await _make(as_, uid=MGR_OWNER))["id"]
        await as_(MGR_OWNER, "put", f"/api/care/group-visits/{gid}/roster/gv-h3", json={})
        r = await as_(MGR_OWNER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "group_visit_own_horses"
        assert await mdb.provider_visit_requests.count_documents({}) == 0
    run(db, steps)


def test_a_horse_the_provider_cannot_see_stops_the_send_and_nothing_is_asked(on, db):
    async def steps(as_, mdb):
        gid = (await _make(as_))["id"]
        for hid in ("gv-h1", "gv-h4"):
            await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/{hid}", json={})
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert r.status_code == 409 and await mdb.provider_visit_requests.count_documents({}) == 0
        assert (await mdb.care_group_visits.find_one({"id": gid}))["status"] == "draft"
    run(db, steps)


def test_once_the_provider_plans_it_changes_are_the_providers_and_the_owner_sees_the_visit(on, db):
    async def steps(as_, mdb):
        from core import provider_visit_requests as pvr
        gid = (await _make(as_))["id"]
        await as_(OWNER1, "post", f"/api/care/group-visits/{gid}/sign-up/gv-h1")
        sent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        vet = {"id": VET, "role": "veterinarian", "barn_id": BARN, "full_name": "Vet"}
        await pvr.accept(mdb, vet, sent.json()["request"]["id"])
        view = (await as_(MANAGER, "get", f"/api/care/group-visits/{gid}")).json()
        assert view["request"]["visit_id"] and view["visit"]["id"] == view["request"]["visit_id"]
        assert (await mdb.care_group_visits.find_one({"id": gid}))["visit_id"] == view["request"]["visit_id"]
        blocked = await as_(MANAGER, "patch", f"/api/care/group-visits/{gid}",
                            json={"location": "Barn aisle", "expected_version": view["version"]})
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "group_visit_planned"
        assert (await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/cancel", json={})).status_code == 409
        mine = (await as_(OWNER1, "get", f"/api/care/group-visits/{gid}")).json()
        assert mine["visit"] and mine["visit"]["id"] == view["request"]["visit_id"]
    run(db, steps)


def test_cancelling_withdraws_the_open_request(on, db):
    async def steps(as_, mdb):
        gid = (await _make(as_))["id"]
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h1", json={})
        sent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/cancel", json={"reason": "Vet ill"})
        assert r.status_code == 200 and r.json()["group_visit"]["status"] == "cancelled"
        assert (await mdb.provider_visit_requests.find_one({"id": sent.json()["request"]["id"]}))["status"] == "withdrawn"
    run(db, steps)


def test_sending_needs_providers_visit_requests_switched_on(on, db, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_visits")

    async def steps(as_, mdb):
        gid = (await _make(as_))["id"]
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h1", json={})
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "visit_requests_off"
    run(db, steps)


def test_care_writes_no_providers_collection():
    """Care writes only care_group_visits; Providers' rows change only through their own functions."""
    source = (BACKEND / "core" / "care_group_visits.py").read_text() + (BACKEND / "routes" / "care_group_visits.py").read_text()
    assert not re.search(r"provider_visit(_requests|_prep\w*|s)?\W*\]?\s*\.\s*(insert|update|delete|replace|find_one_and)", source)
    assert "pvr.COLLECTION" not in source and "db.provider_visit" not in source and 'db["provider_visit' not in source
    assert set(re.findall(r"pvr\.(\w+)\(", source)) <= {"enabled", "is_owner_request", "create", "withdraw", "get"}
    assert set(re.findall(r"\bpv\.(\w+)\(", source)) <= {"normalize_timing", "for_horse"}


def test_switch_mounts_the_routes_only_when_on():
    assert gv.enabled({gv.ENV: "1"}) is True and gv.enabled({}) is False


def test_our_index_name_on_another_key_is_reported_not_called_equivalent(db, caplog):
    from core.minor_safety import ensure_guardian_minor_safeguarding_indexes
    for name in list(db.owners.index_information()):
        if name.startswith("owners_"):
            db.owners.drop_index(name)
    db.owners.create_index("account_user_id", name="owners_user_id")   # our name, another key

    async def ensure():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await ensure_guardian_minor_safeguarding_indexes(mongo[db.name])
        finally:
            mongo.close()
    try:
        with caplog.at_level("INFO"):
            asyncio.run(ensure())   # startup carries on
        assert any(r.levelname == "ERROR" and "owners_user_id" in r.getMessage() for r in caplog.records)
        assert not any("equivalent" in r.getMessage() and "owners_user_id" in r.getMessage() for r in caplog.records)
        assert "owners_linked_user_id" in db.owners.index_information()
    finally:   # the database is shared by later tests: put our index back as startup makes it
        db.owners.drop_index("owners_user_id")
        db.owners.create_index("user_id", name="owners_user_id", sparse=True)
