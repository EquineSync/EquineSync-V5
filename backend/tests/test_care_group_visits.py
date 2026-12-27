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

BARN, BARN2 = "gv-barn", "gv-barn-2"
VET, MANAGER, OWNER1, OWNER2, MGR_OWNER = "gv-vet", "gv-manager", "gv-owner-1", "gv-owner-2", "gv-mgr-owner"
OTHER_MGR, TRAINER, KID, NOBODY = "gv-other-mgr", "gv-trainer", "gv-kid", "gv-nobody"
ROLES = {VET: "veterinarian", MANAGER: "barn_manager", OWNER1: "horse_owner", OWNER2: "horse_owner",
         MGR_OWNER: "barn_manager", OTHER_MGR: "barn_manager", TRAINER: "trainer", KID: "horse_owner",
         NOBODY: "horse_owner"}
BARN_OF = {OTHER_MGR: BARN2}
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
    for bid in (BARN, BARN2):
        db.barns.insert_one({"id": bid, "name": bid, "status": "active", "timezone": "America/Los_Angeles"})
    for uid, role in ROLES.items():
        bid = BARN_OF.get(uid, BARN)
        extra = {"minor_status": "minor_13_to_17", "student_profile_id": "gv-s-kid"} if uid == KID else {}
        db.users.insert_one({"id": uid, "barn_id": bid, "role": role, "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True,
                             "account_status": "active", "role_status": "active", **extra})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": bid, "barn_id": bid,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.student_profiles.insert_one({"id": "gv-s-kid", "barn_id": BARN, "minor_status": "minor_13_to_17",
                                    "user_id": KID})
    db.subscriptions.insert_one({"id": "gv-sub", "owner_user_id": VET, "plan_tier_code": "service_provider_premium",
                                 "status": "active"})
    db.horses.insert_many([{"id": "gv-h1", "barn_id": BARN, "name": "Bella", "owner_id": OWNER1},
                           {"id": "gv-h2", "barn_id": BARN, "name": "Comet", "owner_id": OWNER2},
                           {"id": "gv-h3", "barn_id": BARN, "name": "Dot", "owner_id": MGR_OWNER},
                           {"id": "gv-h4", "barn_id": BARN, "name": "Nogrant", "owner_id": OWNER2},
                           {"id": "gv-h5", "barn_id": BARN, "name": "Kidhorse", "owner_id": KID}])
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
                    actor.update({"id": uid, "role": ROLES[uid], "barn_id": BARN_OF.get(uid, BARN),
                                  "full_name": uid.title()})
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
                                                       "late": False, "review": None, "on_request": False,
                                                       "provider_access": True}]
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
        declined = await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h2", json={"checked": False})
        assert [r["review"] for r in declined.json()["group_visit"]["roster"]] == [None, "declined"]
        reviewed = await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h2", json={"checked": True})
        assert [r["review"] for r in reviewed.json()["group_visit"]["roster"]] == [None, "included"]   # follows it
        assert (await as_(KID, "post", f"/api/care/group-visits/{gid}/sign-up/gv-h5")).status_code == 403  # a minor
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


def test_another_provider_takes_over_at_the_next_send_and_the_first_request_is_withdrawn(on, db):
    """FF-10-R006: changing the provider sends nothing by itself. The provider asked first keeps the open request until
    management sends again; then it is withdrawn, and only the new provider holds an open one."""
    second = "gv-vet-2"
    db.users.insert_one({"id": second, "barn_id": BARN, "role": ROLES[VET], "full_name": "Second Vet",
                         "email": second + "@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    db.subscriptions.insert_one({"id": "gv-sub-2", "owner_user_id": second, "status": "active",
                                 "plan_tier_code": "service_provider_premium"})
    db.horse_provider_assignments.insert_one({"id": "gv-hpa-second", "horse_id": "gv-h1", "barn_id": BARN,
                                              "provider_user_id": second, "status": "active", "category": "vet"})

    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1")
        sent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert sent.status_code == 200, sent.text
        first = sent.json()["request"]["id"]
        changed = await as_(MANAGER, "patch", f"/api/care/group-visits/{gid}", json={
            "provider_user_id": second, "expected_version": sent.json()["group_visit"]["version"]})
        assert changed.status_code == 200, changed.text
        row = changed.json()["group_visit"]
        assert row["resend_needed"] is True and row["request_id"] == first
        assert (row["history"][-1]["before"], row["history"][-1]["after"]) == (
            {"provider_user_id": VET}, {"provider_user_id": second})
        assert await mdb.provider_visit_requests.count_documents({}) == 1
        assert (await mdb.provider_visit_requests.find_one({"id": first}))["status"] == "open"
        again = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert again.status_code == 200, again.text
        assert (await mdb.provider_visit_requests.find_one({"id": first}))["status"] == "withdrawn"
        [now_open] = await mdb.provider_visit_requests.find({"status": "open"}).to_list(5)
        assert now_open["id"] == again.json()["request"]["id"] and now_open["provider_user_id"] == second
        assert again.json()["group_visit"]["resend_needed"] is False
    run(db, steps)


def test_a_group_of_only_the_managers_own_horses_is_refused(on, db):
    async def steps(as_, mdb):
        gid = (await _make(as_, uid=MGR_OWNER))["id"]
        await as_(MGR_OWNER, "put", f"/api/care/group-visits/{gid}/roster/gv-h3", json={})
        r = await as_(MGR_OWNER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "group_visit_own_horses"
        assert "as owner or guardian" in r.json()["detail"]["message"] and "your own" not in r.json()["detail"]["message"]
        assert await mdb.provider_visit_requests.count_documents({}) == 0
    run(db, steps)


def test_a_horse_the_provider_cannot_see_is_shown_and_not_sent(on, db):
    async def steps(as_, mdb):
        gid = (await _make(as_))["id"]
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h4", json={})
        alone = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert alone.status_code == 409 and alone.json()["detail"]["code"] == "group_visit_no_access"
        assert await mdb.provider_visit_requests.count_documents({}) == 0
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h1", json={})
        view = (await as_(MANAGER, "get", f"/api/care/group-visits/{gid}")).json()
        assert {r["horse_id"]: r["provider_access"] for r in view["roster"]} == {"gv-h4": False, "gv-h1": True}
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert r.status_code == 200, r.text
        assert r.json()["not_sent"] == ["gv-h4"] and r.json()["request"]["horse_ids"] == ["gv-h1"]
        assert r.json()["group_visit"]["resend_needed"] is False
        mine = (await as_(OWNER2, "get", f"/api/care/group-visits/{gid}")).json()
        assert mine["roster"] == [{"horse_id": "gv-h4", "checked": True, "need": None, "late": False, "review": None,
                                   "on_request": False, "provider_access": False, "horse_name": "Nogrant"}]
    run(db, steps)


def test_once_the_provider_plans_it_changes_are_the_providers_and_the_owner_sees_the_visit(on, db):
    async def steps(as_, mdb):
        from core import provider_visit_requests as pvr
        gid = (await _make(as_))["id"]
        await as_(OWNER1, "post", f"/api/care/group-visits/{gid}/sign-up/gv-h1")
        await as_(OWNER2, "post", f"/api/care/group-visits/{gid}/sign-up/gv-h2")
        sent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        held = await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h2", json={"checked": False})
        assert held.json()["group_visit"]["resend_needed"] is True
        vet = {"id": VET, "role": "veterinarian", "barn_id": BARN, "full_name": "Vet"}
        await pvr.accept(mdb, vet, sent.json()["request"]["id"])   # the provider plans the version as sent
        listed = await as_(MANAGER, "get", "/api/care/group-visits")
        visit_id = (await mdb.provider_visit_requests.find_one({"id": sent.json()["request"]["id"]}))["visit_id"]
        item = listed.json()["items"][0]
        assert item["visit_id"] == visit_id and item["resend_needed"] is False and item["held_changes_not_sent"] is True
        mine = (await as_(OWNER1, "get", f"/api/care/group-visits/{gid}")).json()   # no group read by management
        assert mine["visit"] and mine["visit"]["id"] == visit_id
        theirs = (await as_(OWNER2, "get", f"/api/care/group-visits/{gid}")).json()
        assert theirs["roster"][0]["checked"] is False and theirs["roster"][0]["on_request"] is True
        view = (await as_(MANAGER, "get", f"/api/care/group-visits/{gid}")).json()
        assert view["resend_needed"] is False and view["held_changes_not_sent"] is True
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert [h["action"] for h in row["history"]].count("visit_planned") == 1
        assert view["request"]["visit_id"] and view["visit"]["id"] == view["request"]["visit_id"]
        assert (await mdb.care_group_visits.find_one({"id": gid}))["visit_id"] == view["request"]["visit_id"]
        blocked = await as_(MANAGER, "patch", f"/api/care/group-visits/{gid}",
                            json={"location": "Barn aisle", "expected_version": view["version"]})
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "group_visit_planned"
        assert (await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/cancel", json={})).status_code == 409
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


MGR = {"id": MANAGER, "role": "barn_manager", "barn_id": BARN, "full_name": "Manager"}


def _while_creating(monkeypatch, meanwhile):
    """Run ``meanwhile`` right after Providers has made the request and before Care records it (the race window)."""
    from core import provider_visit_requests as pvr
    real, fired = pvr.create, []

    async def racing(db_, user_, body_):
        made = await real(db_, user_, body_)
        if not fired:   # once: what runs meanwhile may itself finish the send (and call create again)
            fired.append(True)
            await meanwhile(db_)
        return made
    monkeypatch.setattr(pvr, "create", racing)


async def _group(as_, *horses, key="g"):
    gid = (await _make(as_, request_id=f"gv-group-{key}"))["id"]
    for hid in horses:
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/{hid}", json={})
    return gid


def test_a_change_landing_while_a_send_is_made_is_kept_and_marks_a_resend(on, db, monkeypatch):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", "gv-h2")

        async def uncheck(db_):
            await gv.set_roster(db_, MGR, BARN, gid, "gv-h2", {"checked": False})
        _while_creating(monkeypatch, uncheck)
        sent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert sent.status_code == 200, sent.text
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["status"] == "sent" and row["request_id"] == sent.json()["request"]["id"]   # never orphaned
        assert row["resend_needed"] is True and row["requests"][-1]["horse_ids"] == ["gv-h1", "gv-h2"]
        monkeypatch.undo()
        monkeypatch.setenv(gv.ENV, "1")
        monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")
        resent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert resent.status_code == 200, resent.text
        assert resent.json()["request"]["horse_ids"] == ["gv-h1"] and resent.json()["group_visit"]["send_version"] == 2
        assert (await mdb.provider_visit_requests.find_one({"id": row["request_id"]}))["status"] == "withdrawn"
    run(db, steps)


def test_a_sign_up_landing_while_a_send_is_made_is_not_shown_as_sent(on, db, monkeypatch):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1")

        async def sign_up(db_):
            await gv.sign_up(db_, {"id": OWNER2, "role": "horse_owner", "barn_id": BARN}, BARN, gid, "gv-h2", {})
        _while_creating(monkeypatch, sign_up)
        sent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert sent.status_code == 200 and sent.json()["request"]["horse_ids"] == ["gv-h1"]
        assert sent.json()["group_visit"]["resend_needed"] is True
        mine = (await as_(OWNER2, "get", f"/api/care/group-visits/{gid}")).json()
        assert mine["roster"][0]["checked"] is True and mine["roster"][0]["on_request"] is False
    run(db, steps)


def test_a_cancel_landing_while_a_send_is_made_wins_and_the_new_request_is_withdrawn(on, db, monkeypatch):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1")

        async def cancel(db_):
            await gv.cancel(db_, MGR, BARN, gid, "Changed our minds")
        _while_creating(monkeypatch, cancel)
        sent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert sent.status_code == 409 and sent.json()["detail"]["code"] == "group_visit_changed"
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["status"] == "cancelled" and row["history"][-1]["action"] == "send_taken_back"
        made = await mdb.provider_visit_requests.find_one({"source.id": gid})
        assert made["status"] == "withdrawn"
    run(db, steps)


def test_a_send_landing_while_a_cancel_is_decided_is_seen_and_withdrawn(on, db, monkeypatch):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1")
        real, fired = gv._request_state, []

        async def racing(db_, user_, row_):   # the cancel has read a draft; a send lands before it writes
            if not fired and row_.get("status") == "draft":
                fired.append(True)
                await gv.send(db_, MGR, BARN, gid, {"respond_by": later(days=3)})
            return await real(db_, user_, row_)
        monkeypatch.setattr(gv, "_request_state", racing)
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/cancel", json={})
        assert r.status_code == 200 and r.json()["group_visit"]["status"] == "cancelled"
        made = await mdb.provider_visit_requests.find_one({"source.id": gid})
        assert made["status"] == "withdrawn"
        assert r.json()["group_visit"]["history"][-1]["after"]["withdrew"] == [made["id"]]
    run(db, steps)


def test_a_refused_resend_withdraws_nothing_and_a_field_providers_never_see_needs_no_resend(on, db):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1")
        sent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        version = sent.json()["group_visit"]["version"]
        where = await as_(MANAGER, "patch", f"/api/care/group-visits/{gid}",
                          json={"location": "Wash rack", "expected_version": version})
        assert where.status_code == 200, where.text
        assert where.json()["group_visit"]["resend_needed"] is False   # location is Care's, never sent
        day = (datetime.now(timezone.utc) + timedelta(days=9)).date().isoformat()
        moved = await as_(MANAGER, "patch", f"/api/care/group-visits/{gid}",
                          json={"timing": {"mode": "day", "day": day}, "expected_version": version + 1})
        assert moved.json()["group_visit"]["resend_needed"] is True
        bad = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": "tomorrow"})
        assert bad.status_code == 422
        old = await mdb.provider_visit_requests.find_one({"id": sent.json()["request"]["id"]})
        assert old["status"] == "open" and await mdb.provider_visit_requests.count_documents({}) == 1
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["pending_send"] is None and row["version"] == version + 2   # nothing left, version unmoved
        back = await as_(MANAGER, "patch", f"/api/care/group-visits/{gid}",
                         json={"timing": BODY["timing"], "expected_version": row["version"]})
        assert back.json()["group_visit"]["resend_needed"] is False   # undone: matches what was sent
    run(db, steps)


def test_who_may_organise_and_read_a_group_visit(on, db):
    async def steps(as_, mdb):
        draft = await _group(as_, "gv-h1")
        sent_gid = await _group(as_, "gv-h1", key="sent")
        await as_(MANAGER, "post", f"/api/care/group-visits/{sent_gid}/send", json={"respond_by": later(days=3)})
        assert (await as_(OTHER_MGR, "get", f"/api/care/group-visits/{draft}")).status_code == 404   # another barn
        assert (await as_(OTHER_MGR, "post", f"/api/care/group-visits/{draft}/send", json={})).status_code == 404
        assert (await as_(TRAINER, "post", "/api/care/group-visits",
                          json={**BODY, "request_id": "gv-trainer-try"})).status_code == 403
        assert (await as_(TRAINER, "post", f"/api/care/group-visits/{draft}/send", json={})).status_code == 403
        # The owner side: a sent group none of its horses is on is not theirs to read; an open one is.
        assert (await as_(OWNER2, "get", f"/api/care/group-visits/{sent_gid}")).status_code == 404
        open_one = await as_(OWNER2, "get", f"/api/care/group-visits/{draft}")
        assert open_one.status_code == 200 and open_one.json()["roster"] == []
        assert (await as_(NOBODY, "get", f"/api/care/group-visits/{draft}")).status_code == 404   # no horse here
        listed = (await as_(OWNER2, "get", "/api/care/group-visits")).json()["items"]
        assert [g["id"] for g in listed] == [draft] and listed[0]["roster"] == []
        assert "history" not in listed[0] and "requests" not in listed[0]
    run(db, steps)


VET_USER = {"id": VET, "role": "veterinarian", "barn_id": BARN, "full_name": "Vet"}


def test_a_send_that_stops_after_providers_made_the_request_is_finished_by_the_next_send(on, db, monkeypatch):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", "gv-h2")
        real = gv._record_send

        async def restart(*_a, **_k):   # the worker dies between Providers' create and Care's record
            raise RuntimeError("worker restarted")
        monkeypatch.setattr(gv, "_record_send", restart)
        with pytest.raises(RuntimeError):
            await gv.send(mdb, MGR, BARN, gid, {"respond_by": later(days=3)})
        monkeypatch.setattr(gv, "_record_send", real)
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["status"] == "draft" and row["pending_send"]["version"] == 1
        stray = await mdb.provider_visit_requests.find_one({"source.id": gid})
        assert stray["status"] == "open"
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h2", json={"checked": False})
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert r.status_code == 200, r.text
        g = r.json()["group_visit"]
        assert [x["version"] for x in g["requests"]] == [1, 2] and g["requests"][0]["request_id"] == stray["id"]
        assert g["pending_send"] is None and r.json()["request"]["horse_ids"] == ["gv-h1"]
        assert (await mdb.provider_visit_requests.find_one({"id": stray["id"]}))["status"] == "withdrawn"
        assert await mdb.provider_visit_requests.count_documents({"source.id": gid, "status": "open"}) == 1
    run(db, steps)


def test_a_cancel_after_a_send_stopped_part_way_withdraws_its_request(on, db, monkeypatch):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1")

        async def restart(*_a, **_k):
            raise RuntimeError("worker restarted")
        monkeypatch.setattr(gv, "_record_send", restart)
        with pytest.raises(RuntimeError):
            await gv.send(mdb, MGR, BARN, gid, {"respond_by": later(days=3)})
        monkeypatch.undo()
        monkeypatch.setenv(gv.ENV, "1")
        monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits")
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/cancel", json={})
        assert r.status_code == 200 and r.json()["group_visit"]["status"] == "cancelled"
        assert await mdb.provider_visit_requests.count_documents({"source.id": gid, "status": "open"}) == 0
    run(db, steps)


def test_a_record_that_keeps_losing_withdraws_the_request_or_keeps_a_visit_planned_meanwhile(on, db, monkeypatch):
    async def steps(as_, mdb):
        real = gv._write

        async def always_loses(db_, row_, update_, change_):
            if update_.get("status") == "sent":
                raise gv._bad("changed", 409, "group_visit_changed")
            return await real(db_, row_, update_, change_)
        monkeypatch.setattr(gv, "_write", always_loses)
        gid = await _group(as_, "gv-h1")
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "group_visit_changed"
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["status"] == "draft" and row["pending_send"] is None
        assert row["history"][-1]["action"] == "send_taken_back"
        assert (await mdb.provider_visit_requests.find_one({"source.id": gid}))["status"] == "withdrawn"
        # The taken-back number is never reused, so a changed group still sends (no operation-id wedge).
        monkeypatch.setattr(gv, "_write", real)
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h2", json={})
        ok = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert ok.status_code == 200, ok.text
        assert (await mdb.provider_visit_requests.find_one({"id": ok.json()["request"]["id"]}))["operation_id"] \
            == f"cgv-{gid}-v2"
        monkeypatch.setattr(gv, "_write", always_loses)
        # The provider accepts before Care can withdraw it: the visit is kept, never reported as withdrawn.
        from core import provider_visit_requests as pvr
        other = await _group(as_, "gv-h2", key="planned")

        async def accept(db_):
            made = await db_.provider_visit_requests.find_one({"source.id": other})
            await pvr.accept(db_, VET_USER, made["id"])
        _while_creating(monkeypatch, accept)
        p = await as_(MANAGER, "post", f"/api/care/group-visits/{other}/send", json={"respond_by": later(days=3)})
        assert p.status_code == 409 and p.json()["detail"]["code"] == "group_visit_planned"
        kept = await mdb.care_group_visits.find_one({"id": other})
        made = await mdb.provider_visit_requests.find_one({"source.id": other})
        assert kept["status"] == "sent" and kept["request_id"] == made["id"] and kept["visit_id"] == made["visit_id"]
        assert kept["history"][-1]["action"] == "planned_before_withdraw"
    run(db, steps)


def test_an_earlier_version_planned_between_create_and_withdraw_takes_the_new_one_back(on, db, monkeypatch):
    async def steps(as_, mdb):
        from core import provider_visit_requests as pvr
        gid = await _group(as_, "gv-h1", "gv-h2")
        first = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h2", json={"checked": False})

        async def accept_earlier(db_):
            await pvr.accept(db_, VET_USER, first.json()["request"]["id"])
        _while_creating(monkeypatch, accept_earlier)
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "group_visit_planned"
        second = await mdb.provider_visit_requests.find_one({"operation_id": f"cgv-{gid}-v2"})
        assert second["status"] == "withdrawn"
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["request_id"] == first.json()["request"]["id"] and row["pending_send"] is None
    run(db, steps)


async def _stopped_before_id(mdb, monkeypatch, gid):
    """A send whose request Providers made, stopped before Care kept the request id (a restart)."""
    async def restart(*_a, **_k):
        raise RuntimeError("worker restarted")
    monkeypatch.setattr(gv, "_note_request", restart)
    with pytest.raises(RuntimeError):
        await gv.send(mdb, MGR, BARN, gid, {"respond_by": later(days=3)})
    monkeypatch.setattr(gv, "_note_request", _REAL_NOTE_REQUEST)
    assert await mdb.provider_visit_requests.count_documents({"source.id": gid, "status": "open"}) == 1


_REAL_NOTE_REQUEST = gv._note_request


async def _open(mdb, gid):
    return await mdb.provider_visit_requests.count_documents({"source.id": gid, "status": "open"})


def test_a_cancel_finds_a_send_stopped_before_its_id_was_kept_and_withdraws_it(on, db, monkeypatch):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h3")   # only the other manager's own horse
        await _stopped_before_id(mdb, monkeypatch, gid)
        # Even the manager who owns every horse on it finds it by its operation id (Providers' get_by_operation).
        r = await as_(MGR_OWNER, "post", f"/api/care/group-visits/{gid}/cancel", json={})
        assert r.status_code == 200 and r.json()["group_visit"]["status"] == "cancelled"
        assert await _open(mdb, gid) == 0
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["pending_send"] is None and not row.get("unsettled_sends")
        assert [x["version"] for x in row["requests"]] == [1]   # recorded, then withdrawn by the cancel
    run(db, steps)


def test_a_send_stopped_before_its_id_was_kept_is_recorded_by_the_next_send(on, db, monkeypatch):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", key="next")
        await _stopped_before_id(mdb, monkeypatch, gid)
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert r.status_code == 200, r.text
        assert r.json()["group_visit"]["pending_send"] is None and r.json()["group_visit"]["send_version"] == 1
        assert await _open(mdb, gid) == 1   # the one request, kept
    run(db, steps)


def test_a_sole_manager_or_a_moved_horse_still_ends_with_nothing_open(on, db, monkeypatch):
    async def steps(as_, mdb):
        sole = await _group(as_, "gv-h3", key="sole")
        await _stopped_before_id(mdb, monkeypatch, sole)
        await mdb.users.update_one({"id": MANAGER}, {"$set": {"role": "horse_owner"}})
        await mdb.account_memberships.update_one({"user_id": MANAGER}, {"$set": {"role": "horse_owner"}})
        done = await as_(MGR_OWNER, "post", f"/api/care/group-visits/{sole}/cancel", json={})
        assert done.status_code == 200 and await _open(mdb, sole) == 0
        moved = await _group(as_, "gv-h2", key="moved")
        await mdb.users.update_one({"id": MANAGER}, {"$set": {"role": "barn_manager"}})
        await mdb.account_memberships.update_one({"user_id": MANAGER}, {"$set": {"role": "barn_manager"}})
        await _stopped_before_id(mdb, monkeypatch, moved)
        await mdb.horses.update_one({"id": "gv-h2"}, {"$set": {"barn_id": BARN2}})
        gone = await as_(MANAGER, "post", f"/api/care/group-visits/{moved}/cancel", json={})
        assert gone.status_code == 200 and await _open(mdb, moved) == 0
    run(db, steps)


OTHER = {"id": MGR_OWNER, "role": "barn_manager", "barn_id": BARN, "full_name": "Mgr Owner"}


def _before_create(monkeypatch, meanwhile):
    """Run ``meanwhile`` once while a send's Providers create is in flight, before it has inserted anything."""
    from core import provider_visit_requests as pvr
    real, fired = pvr.create, []

    async def slow(db_, user_, body_):
        if not fired:
            fired.append(True)
            await meanwhile(db_)
        return await real(db_, user_, body_)
    monkeypatch.setattr(pvr, "create", slow)


def test_a_settle_never_clears_a_send_whose_create_is_still_in_flight(on, db, monkeypatch):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", key="inflight")
        seen = []

        async def b_sends(db_):   # manager B, while A's create has not landed
            try:
                await gv.send(db_, OTHER, BARN, gid, {"respond_by": later(days=3)})
            except Exception as exc:   # noqa: BLE001 - recorded for the assertion
                seen.append(getattr(exc, "detail", exc))
        _before_create(monkeypatch, b_sends)
        a = await gv.send(mdb, MGR, BARN, gid, {"respond_by": later(days=3)})
        assert seen and seen[0]["code"] == "group_visit_send_unsettled"   # B waited, cleared nothing
        open_ = await mdb.provider_visit_requests.find({"source.id": gid, "status": "open"}, {"_id": 0}).to_list(5)
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert [r["id"] for r in open_] == [row["request_id"]] == [a["request"]["id"]]
    run(db, steps)


def test_a_stale_reservation_cleared_while_its_create_lands_late_leaves_only_the_recorded_request(on, db, monkeypatch):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", key="stale")

        async def b_sends(db_):   # A's reservation looks abandoned; B clears it and sends the next version
            await db_.care_group_visits.update_one({"id": gid},
                                                   {"$set": {"pending_send.reserved_at": earlier(minutes=5)}})
            await gv.send(db_, OTHER, BARN, gid, {"respond_by": later(days=3)})
        _before_create(monkeypatch, b_sends)
        with pytest.raises(Exception) as late:   # A's create lands after B recorded: A takes its own back
            await gv.send(mdb, MGR, BARN, gid, {"respond_by": later(days=3)})
        assert late.value.detail["code"] == "group_visit_changed"
        open_ = await mdb.provider_visit_requests.find({"source.id": gid, "status": "open"}, {"_id": 0}).to_list(5)
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert len(open_) == 1 and open_[0]["id"] == row["request_id"] and row["send_version"] == 2
    run(db, steps)


def test_a_late_create_never_wipes_the_reservation_of_the_send_that_replaced_it(on, db, monkeypatch):
    async def steps(as_, mdb):
        from core import provider_visit_requests as pvr
        gid = await _group(as_, "gv-h1", key="wipe")
        real, tasks = pvr.create, []
        b_in_create, release = asyncio.Event(), asyncio.Event()

        async def create(db_, user_, body_):
            op = body_["operation_id"]
            if op.endswith("-v1") and not tasks:   # A in flight: its reservation looks stale, B takes over
                await db_.care_group_visits.update_one({"id": gid},
                                                       {"$set": {"pending_send.reserved_at": earlier(minutes=5)}})
                tasks.append(asyncio.create_task(gv.send(db_, OTHER, BARN, gid, {"respond_by": later(days=3)})))
                await b_in_create.wait()
            if op.endswith("-v2"):                  # B held inside its own create
                b_in_create.set()
                await release.wait()
            return await real(db_, user_, body_)
        monkeypatch.setattr(pvr, "create", create)
        with pytest.raises(Exception) as late:
            await gv.send(mdb, MGR, BARN, gid, {"respond_by": later(days=3)})
        assert late.value.detail["code"] == "group_visit_changed"   # A took its own request back
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["pending_send"]["version"] == 2   # B's reservation is still there
        release.set()
        b = await tasks[0]
        open_ = await mdb.provider_visit_requests.find({"source.id": gid, "status": "open"}, {"_id": 0}).to_list(5)
        assert [r["id"] for r in open_] == [b["request"]["id"]]
    run(db, steps)


def test_an_older_version_recorded_while_a_newer_one_was_in_flight_is_withdrawn(on, db):
    async def steps(as_, mdb):
        from core import provider_visit_requests as pvr
        gid = await _group(as_, "gv-h1", key="overtaken")
        before = await mdb.care_group_visits.find_one({"id": gid}, {"_id": 0})   # what B read: nothing sent yet
        first = await gv.send(mdb, MGR, BARN, gid, {"respond_by": later(days=3)})   # A's v1 lands and records
        # B's v2, made from the row it read before A recorded (so it had no earlier request to withdraw).
        made = await pvr.create(mdb, OTHER, {
            "horse_ids": ["gv-h1"], "category": before["category"], "service": before["service"],
            "preferred_timing": before["timing"], "provider_user_id": before["provider_user_id"],
            "respond_by": later(days=3), "note": before.get("note"), "operation_id": f"cgv-{gid}-v2",
            "source": {"kind": "care_group_visit", "id": gid}})
        entry = {**first["group_visit"]["requests"][0], "version": 2, "request_id": made["id"]}
        saved = await gv._record_send(mdb, OTHER, BARN, gid, before, made["id"], 2, entry, None)
        assert saved["request_id"] == made["id"] and saved["send_version"] == 2
        assert (await mdb.provider_visit_requests.find_one({"id": first["request"]["id"]}))["status"] == "withdrawn"
        assert await mdb.provider_visit_requests.count_documents({"source.id": gid, "status": "open"}) == 1
        assert saved["requests"][0]["withdrawn_at"]
    run(db, steps)


def test_a_late_create_the_provider_planned_before_its_withdraw_is_kept(on, db, monkeypatch):
    async def steps(as_, mdb):
        from core import provider_visit_requests as pvr
        gid = await _group(as_, "gv-h1", key="keepown")
        real, tasks = pvr.create, []
        b_in_create, release = asyncio.Event(), asyncio.Event()

        async def create(db_, user_, body_):
            op = body_["operation_id"]
            if op.endswith("-v1") and not tasks:   # A in flight; its reservation looks stale and B takes over
                await db_.care_group_visits.update_one({"id": gid},
                                                       {"$set": {"pending_send.reserved_at": earlier(minutes=5)}})
                tasks.append(asyncio.create_task(gv.send(db_, OTHER, BARN, gid, {"respond_by": later(days=3)})))
                await b_in_create.wait()
                made = await real(db_, user_, body_)
                await pvr.accept(db_, VET_USER, made["id"])   # the provider plans A's request at once
                return made
            if op.endswith("-v2"):
                b_in_create.set()
                await release.wait()
            return await real(db_, user_, body_)
        monkeypatch.setattr(pvr, "create", create)
        with pytest.raises(Exception) as a:
            await gv.send(mdb, MGR, BARN, gid, {"respond_by": later(days=3)})
        assert a.value.detail["code"] == "group_visit_planned"
        a_req = await mdb.provider_visit_requests.find_one({"operation_id": f"cgv-{gid}-v1"})
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["status"] == "sent" and row["request_id"] == a_req["id"] and row["visit_id"] == a_req["visit_id"]
        assert row["history"][-1]["action"] == "planned_before_withdraw"
        release.set()
        with pytest.raises(Exception) as b:   # B's request is not the group's now: B takes its own back
            await tasks[0]
        assert b.value.detail["code"] in ("group_visit_changed", "group_visit_planned")
        assert await mdb.provider_visit_requests.count_documents({"source.id": gid, "status": "open"}) == 0
    run(db, steps)


def test_a_planned_late_create_withdraws_the_request_a_faster_send_recorded(on, db, monkeypatch):
    async def steps(as_, mdb):
        from core import provider_visit_requests as pvr
        gid = await _group(as_, "gv-h1", key="fasterb")
        real, fired = pvr.create, []

        async def create(db_, user_, body_):
            if body_["operation_id"].endswith("-v1") and not fired:   # A in flight; B takes over and records v2
                fired.append(True)
                await db_.care_group_visits.update_one({"id": gid},
                                                       {"$set": {"pending_send.reserved_at": earlier(minutes=5)}})
                await gv.send(db_, OTHER, BARN, gid, {"respond_by": later(days=3)})
                made = await real(db_, user_, body_)
                await pvr.accept(db_, VET_USER, made["id"])   # A's request is planned the moment it lands
                return made
            return await real(db_, user_, body_)
        monkeypatch.setattr(pvr, "create", create)
        with pytest.raises(Exception) as a:
            await gv.send(mdb, MGR, BARN, gid, {"respond_by": later(days=3)})
        assert a.value.detail["code"] == "group_visit_planned"
        a_req = await mdb.provider_visit_requests.find_one({"operation_id": f"cgv-{gid}-v1"})
        b_req = await mdb.provider_visit_requests.find_one({"operation_id": f"cgv-{gid}-v2"})
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert b_req["status"] == "withdrawn"   # never left open behind the planned visit
        assert row["request_id"] == a_req["id"] and row["visit_id"] == a_req["visit_id"]
        assert next(r for r in row["requests"] if r["request_id"] == b_req["id"]).get("withdrawn_at")
        assert await mdb.provider_visit_requests.count_documents({"source.id": gid, "status": "open"}) == 0
    run(db, steps)


def test_a_send_never_records_over_a_planned_visit_of_another_request(on, db):
    async def steps(as_, mdb):
        from core import provider_visit_requests as pvr
        gid = await _group(as_, "gv-h1", key="overplanned")
        first = await gv.send(mdb, MGR, BARN, gid, {"respond_by": later(days=3)})
        await pvr.accept(mdb, VET_USER, first["request"]["id"])
        await as_(MANAGER, "get", f"/api/care/group-visits/{gid}")   # links the planned visit
        row = await mdb.care_group_visits.find_one({"id": gid}, {"_id": 0})
        made = await pvr.create(mdb, OTHER, {
            "horse_ids": ["gv-h1"], "category": row["category"], "service": row["service"],
            "preferred_timing": row["timing"], "provider_user_id": row["provider_user_id"],
            "respond_by": later(days=3), "note": row.get("note"), "operation_id": f"cgv-{gid}-v5",
            "source": {"kind": "care_group_visit", "id": gid}})
        entry = {**row["requests"][0], "version": 5, "request_id": made["id"]}
        with pytest.raises(Exception) as late:   # a later version, whatever its number, never replaces the visit
            await gv._record_send(mdb, OTHER, BARN, gid, row, made["id"], 5, entry, None)
        assert late.value.detail["code"] == "group_visit_planned"
        after = await mdb.care_group_visits.find_one({"id": gid})
        assert after["request_id"] == first["request"]["id"] and after["visit_id"] == row["visit_id"]
        assert (await mdb.provider_visit_requests.find_one({"id": made["id"]}))["status"] == "withdrawn"
    run(db, steps)


def test_keeping_a_planned_request_never_writes_over_another_sends_request(on, db):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", key="staleplan")
        stale = await mdb.care_group_visits.find_one({"id": gid}, {"_id": 0})
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h2", json={})   # an edit: no matter
        sent = await gv.send(mdb, MGR, BARN, gid, {"respond_by": later(days=3)})   # another send records
        kept = await gv._keep_planned(mdb, MGR, stale, "pvr_x", 1, {"version": 1, "request_id": "pvr_x"},
                                      {"visit_id": "pvisit_x"})
        assert kept is False
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["request_id"] == sent["request"]["id"] and row.get("visit_id") is None   # nothing written over
        edited = await mdb.care_group_visits.find_one({"id": gid}, {"_id": 0})
        other = await gv._keep_planned(mdb, MGR, {**edited, "version": 0}, "pvr_y", 2,
                                       {"version": 2, "request_id": "pvr_y"}, {"visit_id": "pvisit_y"},
                                       withdrawn=sent["request"]["id"])
        assert other is True   # an out-of-date version alone does not block it: only another request does
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["request_id"] == "pvr_y" and row["visit_id"] == "pvisit_y"
        assert next(r for r in row["requests"] if r["request_id"] == sent["request"]["id"])["withdrawn_at"]
    run(db, steps)


def test_a_kept_planned_visit_names_an_edit_that_landed_after_it_was_read(on, db):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", key="heldedit")
        stale = await mdb.care_group_visits.find_one({"id": gid}, {"_id": 0})
        entry = {"version": 1, "request_id": "pvr_k", "horse_ids": ["gv-h1"], **gv._snapshot(stale)}
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h2", json={})   # lands after the read
        assert await gv._keep_planned(mdb, MGR, stale, "pvr_k", 1, entry, {"visit_id": "pvisit_k"}) is True
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["held_changes_not_sent"] is True and row["resend_needed"] is False
        assert row["history"][-1]["before"] == {"status": "draft"}
    run(db, steps)


def test_two_planned_requests_for_one_group_keep_the_first_and_name_the_second(on, db):
    async def steps(as_, mdb):
        from core import provider_visit_requests as pvr
        gid = await _group(as_, "gv-h1", key="twice")
        before = await mdb.care_group_visits.find_one({"id": gid}, {"_id": 0})
        first = await gv.send(mdb, MGR, BARN, gid, {"respond_by": later(days=3)})
        await pvr.accept(mdb, VET_USER, first["request"]["id"])
        made = await pvr.create(mdb, OTHER, {
            "horse_ids": ["gv-h1"], "category": before["category"], "service": before["service"],
            "preferred_timing": before["timing"], "provider_user_id": before["provider_user_id"],
            "respond_by": later(days=3), "note": before.get("note"), "operation_id": f"cgv-{gid}-v2",
            "source": {"kind": "care_group_visit", "id": gid}})
        await pvr.accept(mdb, VET_USER, made["id"])
        entry = {**first["group_visit"]["requests"][0], "version": 2, "request_id": made["id"]}
        with pytest.raises(Exception) as late:
            await gv._record_send(mdb, OTHER, BARN, gid, before, made["id"], 2, entry, None)
        assert late.value.detail["code"] == "group_visit_planned"
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["request_id"] == first["request"]["id"]   # the first planned visit is the group's
        named = [h for h in row["history"] if h["action"] == "also_planned"]
        assert named and named[0]["after"]["request_id"] == made["id"] and named[0]["after"]["kept_request_id"] \
            == first["request"]["id"]
    run(db, steps)


def test_the_owner_sees_the_planned_visit_with_no_management_read(on, db):
    async def steps(as_, mdb):
        from core import provider_visit_requests as pvr
        gid = await _group(as_, "gv-h1", key="ownerread")
        sent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        await pvr.accept(mdb, VET_USER, sent.json()["request"]["id"])
        assert (await mdb.care_group_visits.find_one({"id": gid})).get("visit_id") is None   # no link written yet
        mine = (await as_(OWNER1, "get", f"/api/care/group-visits/{gid}")).json()
        visit_id = (await mdb.provider_visit_requests.find_one({"id": sent.json()["request"]["id"]}))["visit_id"]
        assert mine["visit"] and mine["visit"]["id"] == visit_id and "request_id" not in mine["visit"]
    run(db, steps)


def test_a_visit_planned_from_a_request_outside_the_group_is_not_the_groups(on, db):
    async def steps(as_, mdb):
        from core import provider_visit_requests as pvr
        gid = await _group(as_, "gv-h1", key="outside")
        await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        own = await pvr.create(mdb, {"id": OWNER1, "role": "horse_owner", "barn_id": BARN, "full_name": "Owner"}, {
            "horse_ids": ["gv-h1"], "category": "vet", "service": "Lameness check",
            "preferred_timing": BODY["timing"], "provider_user_id": VET, "respond_by": later(days=3)})
        await pvr.accept(mdb, VET_USER, own["id"])   # the owner's own request, planned; the group's still open
        mine = (await as_(OWNER1, "get", f"/api/care/group-visits/{gid}")).json()
        assert mine["visit"] is None
    run(db, steps)


def test_a_request_under_this_operation_id_that_is_not_this_groups_is_not_adopted(on, db, monkeypatch):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", key="foreign")
        await _stopped_before_id(mdb, monkeypatch, gid)
        await mdb.provider_visit_requests.update_one({"source.id": gid},
                                                     {"$set": {"source": {"kind": "care_group_visit", "id": "other"}}})
        wait = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/cancel", json={})
        assert wait.status_code == 409   # a young reservation might still be in flight
        await mdb.care_group_visits.update_one({"id": gid}, {"$set": {"pending_send.reserved_at": earlier(minutes=5)}})
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/cancel", json={})
        assert r.status_code == 200
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["pending_send"] is None and not row.get("requests")   # never recorded as this group's
        foreign = await mdb.provider_visit_requests.find_one({"source.id": "other"})
        assert foreign["status"] == "open"   # not this group's to withdraw
    run(db, steps)


def test_a_reply_date_providers_would_refuse_is_refused_before_anything_is_reserved(on, db):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1")
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=400)})
        assert r.status_code == 422
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert not row.get("pending_send") and not row.get("op_seq")
        assert await mdb.provider_visit_requests.count_documents({}) == 0
    run(db, steps)


def test_a_send_that_cannot_be_looked_up_waits_until_its_reply_date_then_is_kept_on_the_row(on, db, monkeypatch):
    async def steps(as_, mdb):
        from fastapi import HTTPException
        from core import provider_visit_requests as pvr
        gid = await _group(as_, "gv-h1", key="nolookup")
        await _stopped_before_id(mdb, monkeypatch, gid)

        async def cannot(*_a, **_k):
            raise HTTPException(404, "Request not found")
        monkeypatch.setattr(pvr, "get_by_operation", cannot)
        wait = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/cancel", json={})
        assert wait.status_code == 409 and wait.json()["detail"]["code"] == "group_visit_send_unsettled"
        await mdb.care_group_visits.update_one({"id": gid}, {"$set": {"pending_send.request.respond_by":
                                                                      earlier(hours=1)}})
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/cancel", json={})
        assert r.status_code == 200 and r.json()["group_visit"]["status"] == "cancelled"
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["pending_send"] is None and row["unsettled_sends"][0]["operation_id"] == f"cgv-{gid}-v1"
        assert "send_unconfirmed" in [h["action"] for h in row["history"]]
    run(db, steps)


def test_order_alone_replays_and_a_grant_given_since_prompts_a_resend(on, db):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", "gv-h2", "gv-h4")
        sent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h2", json={"order": 1})
        again = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert again.json()["request"]["id"] == sent.json()["request"]["id"]   # order is not a new version
        assert again.json()["group_visit"]["send_version"] == 1
        await mdb.horse_provider_assignments.insert_one({"id": "gv-hpa-h4", "horse_id": "gv-h4", "barn_id": BARN,
                                                         "provider_user_id": VET, "status": "active",
                                                         "category": "vet"})
        view = (await as_(MANAGER, "get", f"/api/care/group-visits/{gid}")).json()
        assert view["resend_needed"] is True
        resent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        assert sorted(resent.json()["request"]["horse_ids"]) == ["gv-h1", "gv-h2", "gv-h4"]
        assert resent.json()["group_visit"]["requests"][0]["withdrawn_at"]
    run(db, steps)


def test_only_providers_not_found_means_no_request():
    from fastapi import HTTPException

    async def check():
        from core import provider_visit_requests as pvr
        real = pvr.get

        async def refuses(*_a, **_k):
            raise HTTPException(403, "no")
        pvr.get = refuses
        try:
            with pytest.raises(HTTPException) as exc:
                await gv._request_state(None, {}, {"request_id": "pvr_x"})
            assert exc.value.status_code == 403
        finally:
            pvr.get = real
    asyncio.run(check())


def _prep_list(db, lid, horse_id, day, items, provider=VET):
    db.provider_visit_prep_lists.insert_one({
        "id": lid, "provider_user_id": provider, "provider_name": "Vet", "horse_id": horse_id, "horse_name": horse_id,
        "barn_id": BARN, "day": day, "status": "open", "template_name": "Before shots", "created_at": earlier(hours=1),
        "items": items})


def test_preparation_is_the_providers_list_for_the_visit_day_with_what_is_missing(on, db, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "visit_requests,provider_visits,visit_prep")
    # An exact time early in the UTC morning is still the day before at the barn (America/Los_Angeles).
    at = (datetime.now(timezone.utc) + timedelta(days=6)).replace(hour=3, minute=0, second=0, microsecond=0)
    local_day = (at - timedelta(hours=8)).date().isoformat()
    _prep_list(db, "pl-1", "gv-h1", local_day, [
        {"key": "i1", "label": "Bring in", "kind": "task", "assignee_user_id": OWNER1, "outcome": "done",
         "note": "typed by the owner"},
        {"key": "i2", "label": "Clean feet", "kind": "task", "assignee_user_id": None, "outcome": None},
        {"key": "i3", "label": "Coggins", "kind": "task", "assignee_user_id": MANAGER, "outcome": None},
        {"key": "i4", "label": "Eaten?", "kind": "readiness", "answer": "yes"}])
    _prep_list(db, "pl-other-day", "gv-h1", at.date().isoformat() if at.date().isoformat() != local_day else "2099-01-01",
               [{"key": "i1", "label": "x", "kind": "task"}])
    _prep_list(db, "pl-other-provider", "gv-h2", local_day, [{"key": "i1", "label": "x", "kind": "task"}],
               provider="gv-someone-else")

    async def steps(as_, mdb):
        gid = (await _make(as_, timing={"mode": "exact", "at": at.isoformat()}, request_id="gv-prep"))["id"]
        for hid in ("gv-h1", "gv-h2"):
            await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/{hid}", json={})
        r = await as_(MANAGER, "get", f"/api/care/group-visits/{gid}/prep")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["day"] == local_day and body["prep_available"] is True
        h1, h2 = body["horses"]
        assert [l["id"] for l in h1["lists"]] == ["pl-1"]
        assert "note" not in str(h1["lists"]) and h1["lists"][0]["readiness"] == [{"key": "i4", "label": "Eaten?",
                                                                                    "answer": "yes"}]
        assert [(m["kind"], m["key"]) for m in h1["missing"]] == [("task_unassigned", "i2"), ("task_open", "i3")]
        assert h2["lists"] == [] and h2["missing"] == [{"kind": "no_list"}]   # another provider's list is not this
        assert (await as_(OWNER1, "get", f"/api/care/group-visits/{gid}/prep")).status_code == 403
        assert (await as_(TRAINER, "get", f"/api/care/group-visits/{gid}/prep")).status_code == 403
        assert await mdb.provider_visit_prep_lists.count_documents({}) == 3   # read only
    run(db, steps)


def test_preparation_off_here_shows_nothing_missing(on, db):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1")
        body = (await as_(MANAGER, "get", f"/api/care/group-visits/{gid}/prep")).json()
        assert body["prep_available"] is False and body["horses"][0]["missing"] == []
    run(db, steps)


def test_opening_sign_up_tells_each_roster_horses_owner_side_once_and_never_a_minor(on, db):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", "gv-h2", "gv-h5", key="open")
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/open-sign-up")
        assert r.status_code == 200, r.text
        told = await mdb.notifications.find({"event_type": "care_group_visit.signup_opened"}, {"_id": 0}).to_list(50)
        assert sorted(n["user_id"] for n in told) == [OWNER1, OWNER2] and r.json()["told"] == 2
        assert all(n["link"] == f"/owner/group-visits/{gid}" for n in told)
        assert KID not in [n["user_id"] for n in told] and MANAGER not in [n["user_id"] for n in told]
        again = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/open-sign-up")
        assert again.json()["told"] == 0   # nobody told twice
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h3", json={})
        more = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/open-sign-up")
        assert more.json()["told"] == 1   # only the owner side of the horse added since
        await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        closed = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/open-sign-up")
        assert closed.status_code == 409 and closed.json()["detail"]["code"] == "group_visit_signup_closed"
        # A deadline in the past cannot be opened against, and the notice shows the barn's own clock.
        late = (await _make(as_, signup_deadline=later(days=1), request_id="gv-open-late"))["id"]
        await mdb.care_group_visits.update_one({"id": late}, {"$set": {"signup_deadline": earlier(hours=1)}})
        passed = await as_(MANAGER, "post", f"/api/care/group-visits/{late}/open-sign-up")
        assert passed.status_code == 409 and passed.json()["detail"]["code"] == "group_visit_signup_deadline_passed"
        assert (await as_(OWNER1, "post", f"/api/care/group-visits/{gid}/open-sign-up")).status_code == 403
    run(db, steps)


def _guardians_of_kid(db):
    """Three guardians of the minor KID (student gv-s-kid): one whose link stands, one whose link is suspended, and
    one withheld under an open protected report about them (HLF-115)."""
    for uid, status in (("gv-g-stand", "active"), ("gv-g-suspended", "suspended"), ("gv-g-withheld", "active")):
        db.users.insert_one({"id": uid, "barn_id": BARN, "role": "parent", "full_name": uid.title(),
                             "email": uid + "@example.invalid", "email_verified": True, "account_status": "active",
                             "role_status": "active"})
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": "parent", "role_status": "active",
                                           "membership_status": "active"})
        db.guardian_links.insert_one({"id": f"gl-{uid}", "barn_id": BARN, "guardian_user_id": uid,
                                      "student_profile_id": "gv-s-kid", "status": status,
                                      "authority_scopes": ["COMMUNICATION"], "version": 1})
    db.safeguarding_reports.insert_one({"id": "gv-report", "barn_id": BARN, "student_profile_id": "gv-s-kid",
                                        "status": "open", "guardian_notice_exception": True,
                                        "about_user_id": "gv-g-withheld"})


def test_opening_sign_up_reaches_only_a_minors_guardian_whose_link_stands(on, db):
    _guardians_of_kid(db)

    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h5", key="guard")
        r = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/open-sign-up")
        assert r.status_code == 200, r.text
        told = [n["user_id"] for n in await mdb.notifications.find(
            {"event_type": "care_group_visit.signup_opened"}, {"_id": 0}).to_list(50)]
        assert told == ["gv-g-stand"]   # never the minor, a suspended link, or a guardian withheld by a report
    run(db, steps)


def test_the_sign_up_notice_shows_the_deadline_on_the_barns_clock(on, db):
    async def steps(as_, mdb):
        # 02:30 UTC on 15 Jan 2030 is 6:30 pm on 14 Jan at the barn (America/Los_Angeles, PST).
        gid = (await _make(as_, signup_deadline="2030-01-15T02:30:00+00:00", request_id="gv-clock"))["id"]
        await as_(MANAGER, "put", f"/api/care/group-visits/{gid}/roster/gv-h1", json={})
        await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/open-sign-up")
        note = await mdb.notifications.find_one({"event_type": "care_group_visit.signup_opened"}, {"_id": 0})
        assert note["summary"] == ("Bella is on the barn's vet visit with Gv-Vet. Sign-up closes Jan 14, 6:30 pm. "
                                   "Add what it needs on the group visit.")
        assert note["title"] == "Group visit: Spring vaccinations"
    run(db, steps)


def test_a_manager_without_health_read_cannot_read_preparation(on, db, monkeypatch):
    from core import permissions
    monkeypatch.setitem(permissions.CAPABILITIES, "health:read",
                        frozenset(permissions.CAPABILITIES["health:read"]) - {"barn_manager"})

    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", key="nohealth")
        r = await as_(MANAGER, "get", f"/api/care/group-visits/{gid}/prep")
        assert r.status_code == 403
    run(db, steps)


def test_the_owner_query_is_indexed_and_an_equivalent_index_is_left_alone(db):
    async def check():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        mdb = mongo[db.name]
        try:
            await gv.ensure_indexes(mdb)
            info = await mdb.horses.index_information()
            assert info["cgv_horses_barn_owner"]["key"] == [("barn_id", 1), ("owner_id", 1)]
            await mdb.horses.drop_index("cgv_horses_barn_owner")
            await mdb.horses.create_index([("barn_id", 1), ("owner_id", 1)], name="horses_barn_owner_elsewhere")
            await gv.ensure_indexes(mdb)   # code 85: left as it is, nothing raised
            assert "cgv_horses_barn_owner" not in await mdb.horses.index_information()
        finally:   # the database is shared by later tests: put ours back as ensure_indexes makes it
            info = await mdb.horses.index_information()
            if "horses_barn_owner_elsewhere" in info:
                await mdb.horses.drop_index("horses_barn_owner_elsewhere")
            await gv.ensure_indexes(mdb)
            mongo.close()
    asyncio.run(check())


def test_a_late_sign_up_tells_management_not_the_owner_who_signed_up(on, db):
    async def steps(as_, mdb):
        gid = (await _make(as_, signup_deadline=later(days=1), request_id="gv-late"))["id"]
        await mdb.care_group_visits.update_one({"id": gid}, {"$set": {"signup_deadline": earlier(hours=1)}})
        await as_(OWNER2, "post", f"/api/care/group-visits/{gid}/sign-up/gv-h2")
        told = await mdb.notifications.find({"event_type": "care_group_visit.late_signup"}, {"_id": 0}).to_list(50)
        assert sorted(n["user_id"] for n in told) == sorted([MANAGER, MGR_OWNER])
        assert all(n["link"] == f"/care/group-visits/{gid}" and n["subject_horse_ids"] == ["gv-h2"] for n in told)
        await as_(OWNER1, "post", f"/api/care/group-visits/{gid}/sign-up/gv-h1")   # late too: one notice each
        assert await mdb.notifications.count_documents({"event_type": "care_group_visit.late_signup"}) == 4
    run(db, steps)


def test_an_owner_through_an_owner_record_finds_the_open_group(on, db):
    db.owners.insert_one({"id": "gv-own-rec", "barn_id": BARN, "user_id": NOBODY, "name": "Nobody"})
    db.horses.insert_one({"id": "gv-h6", "barn_id": BARN, "name": "Recorded", "owner_id": "gv-own-rec"})

    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", key="rec")
        assert (await as_(NOBODY, "get", f"/api/care/group-visits/{gid}")).status_code == 200
        listed = (await as_(NOBODY, "get", "/api/care/group-visits")).json()["items"]
        assert [g["id"] for g in listed] == [gid]
        ok = await as_(NOBODY, "post", f"/api/care/group-visits/{gid}/sign-up/gv-h6")
        assert ok.status_code == 200, ok.text
    run(db, steps)


def test_a_guardian_finds_the_open_group_through_a_minor_known_only_by_a_rider_row(on, db):
    db.riders.insert_one({"id": "gv-rider-kid", "barn_id": BARN, "user_id": "gv-kid2", "student_profile_id": "gv-sp2"})
    db.student_profiles.insert_one({"id": "gv-sp2", "barn_id": BARN, "minor_status": "minor_13_to_17"})
    db.users.insert_one({"id": "gv-guard", "barn_id": BARN, "role": "parent", "full_name": "Guard",
                         "email": "gv-guard@example.invalid", "email_verified": True, "account_status": "active",
                         "role_status": "active"})
    db.users.insert_one({"id": "gv-kid2", "barn_id": BARN, "role": "rider", "full_name": "Kid Two",
                         "email": "gv-kid2@example.invalid", "account_status": "active", "role_status": "active",
                         "minor_status": "minor_13_to_17"})
    for uid, role in (("gv-guard", "parent"), ("gv-kid2", "rider")):
        db.account_memberships.insert_one({"id": f"m-{uid}", "user_id": uid, "account_id": BARN, "barn_id": BARN,
                                           "account_type": "facility", "role": role, "role_status": "active",
                                           "membership_status": "active"})
    db.guardian_links.insert_one({"id": "gv-gl", "guardian_user_id": "gv-guard", "student_profile_id": "gv-sp2",
                                  "barn_id": BARN, "status": "active", "authority_scopes": ["COMMUNICATION"],
                                  "version": 1})
    db.horses.insert_one({"id": "gv-h7", "barn_id": BARN, "name": "Kidpony", "owner_id": "gv-kid2"})

    async def steps(as_, mdb):
        from core import care_item_instructions as cii
        horse = await mdb.horses.find_one({"id": "gv-h7"}, {"_id": 0})
        guard = {"id": "gv-guard", "role": "parent", "barn_id": BARN}
        speaks = await cii.speaks_for_horse(mdb, guard, horse, BARN)
        mine = await gv._own_horse_ids(mdb, guard, BARN)
        assert speaks is True and "gv-h7" in mine   # the owner query finds what Care's owner-side rule admits
    run(db, steps)


def test_a_closed_request_is_read_from_providers_once(on, db, monkeypatch):
    async def steps(as_, mdb):
        from core import provider_visit_requests as pvr
        gid = await _group(as_, "gv-h1", key="closed")
        sent = await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        await pvr.decline(mdb, VET_USER, sent.json()["request"]["id"], reason="Booked that week")
        real, calls = pvr.get, []

        async def counting(*a, **k):
            calls.append(1)
            return await real(*a, **k)
        monkeypatch.setattr(pvr, "get", counting)
        await as_(MANAGER, "get", "/api/care/group-visits")
        row = await mdb.care_group_visits.find_one({"id": gid})
        assert row["request_closed"] == {"request_id": sent.json()["request"]["id"], "status": "declined"}
        before = len(calls)
        await as_(MANAGER, "get", "/api/care/group-visits")
        assert len(calls) == before   # not asked again
        # A request past its reply date is worked out, not stored: it is asked about again.
        other = await _group(as_, "gv-h2", key="lapsed")
        lapsed = await as_(MANAGER, "post", f"/api/care/group-visits/{other}/send", json={"respond_by": later(days=3)})
        await mdb.provider_visit_requests.update_one({"id": lapsed.json()["request"]["id"]},
                                                     {"$set": {"respond_by": earlier(hours=1)}})
        await as_(MANAGER, "get", "/api/care/group-visits")
        assert not (await mdb.care_group_visits.find_one({"id": other})).get("request_closed")
    run(db, steps)


def test_the_notice_table_lists_group_visit_notices_with_the_switch(db):
    from core.care_notice_configuration import configuration

    async def read(env):
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            rows = (await configuration(mongo[db.name], barn_id=BARN, env=env))["triggers"]
        finally:
            mongo.close()
        return next(r for r in rows if r["id"] == "group_visit_notices")
    on_row, off_row = asyncio.run(read({gv.ENV: "1"})), asyncio.run(read({}))
    assert on_row["enabled"] is True and off_row["enabled"] is False
    assert on_row["channels"] == ["inbox"] and on_row["kind"] == "status_notice"


def test_management_chooses_any_provider_linked_to_the_barns_directory_as_access_links_them(on, db):
    for uid, role in (("gv-farrier", "farrier"), ("gv-body", "service_provider"), ("gv-mail", "veterinarian"),
                      ("gv-unlinked", "veterinarian"), ("gv-gone", "farrier")):
        db.users.insert_one({"id": uid, "role": role, "full_name": uid.title(), "email": uid + "@example.invalid",
                             "account_status": "active", "role_status": "active"})
    db.users.update_one({"id": "gv-gone"}, {"$set": {"account_status": "disabled"}})
    db.service_providers.insert_many([
        {"id": "sp-1", "barn_id": BARN, "name": "Valley Vets", "category": "vet", "provider_user_id": VET},
        {"id": "sp-1b", "barn_id": BARN, "name": "Valley Vets (desk)", "category": "vet", "provider_user_id": VET},
        {"id": "sp-2", "barn_id": BARN, "name": "Shoe Co", "category": "farrier", "user_id": "gv-farrier"},
        {"id": "sp-3", "barn_id": BARN, "name": "Body Work", "category": "body_worker", "linked_user_id": "gv-body"},
        {"id": "sp-4", "barn_id": BARN, "name": "Mail Vet", "category": "vet", "email": "gv-mail@example.invalid"},
        {"id": "sp-5", "barn_id": BARN, "name": "Link removed", "category": "vet"},   # its account link was taken off
        {"id": "sp-6", "barn_id": BARN, "name": "Archived", "category": "vet", "provider_user_id": "gv-unlinked",
         "status": "archived"},
        {"id": "sp-7", "barn_id": BARN, "name": "Owner, not a provider", "category": "vet", "user_id": OWNER1},
        {"id": "sp-8", "barn_id": BARN, "name": "Ended account", "category": "farrier", "user_id": "gv-gone"},
        {"id": "sp-9", "barn_id": BARN2, "name": "Elsewhere", "category": "vet", "provider_user_id": "gv-unlinked"}])

    async def steps(as_, mdb):
        r = await as_(MANAGER, "get", "/api/care/group-visits/providers")
        assert r.status_code == 200, r.text
        assert {o["provider_user_id"]: o["name"] for o in r.json()["items"]} == {
            VET: "Valley Vets", "gv-farrier": "Shoe Co", "gv-body": "Body Work", "gv-mail": "Mail Vet"}
        assert (await as_(OWNER1, "get", "/api/care/group-visits/providers")).status_code == 403
        await mdb.service_providers.update_one({"id": "sp-2"}, {"$unset": {"user_id": ""}})   # link removed
        again = await as_(MANAGER, "get", "/api/care/group-visits/providers")
        assert "gv-farrier" not in {o["provider_user_id"] for o in again.json()["items"]}
    run(db, steps)


def test_the_owner_page_lists_only_the_owners_own_horses_to_sign_up(on, db):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", key="ownlist")
        mine = (await as_(OWNER2, "get", f"/api/care/group-visits/{gid}")).json()
        assert sorted(h["horse_id"] for h in mine["sign_up_horses"]) == ["gv-h2", "gv-h4"]   # theirs, not on it
        assert {h["name"] for h in mine["sign_up_horses"]} == {"Comet", "Nogrant"}
        theirs = (await as_(OWNER1, "get", f"/api/care/group-visits/{gid}")).json()
        assert theirs["sign_up_horses"] == [] and theirs["roster"][0]["horse_name"] == "Bella"   # already on it
        await as_(MANAGER, "post", f"/api/care/group-visits/{gid}/send", json={"respond_by": later(days=3)})
        sent = (await as_(OWNER1, "get", f"/api/care/group-visits/{gid}")).json()
        assert sent["sign_up_horses"] == [] and sent["request_closed"] is None
        from core import provider_visit_requests as pvr
        req = (await mdb.care_group_visits.find_one({"id": gid}))["request_id"]
        await pvr.decline(mdb, VET_USER, req, reason="Booked")
        await as_(MANAGER, "get", "/api/care/group-visits")   # management's read learns it
        declined = (await as_(OWNER1, "get", f"/api/care/group-visits/{gid}")).json()
        assert declined["request_closed"] == "declined"
    run(db, steps)


def test_a_minor_reads_its_horse_on_an_open_group_but_is_offered_no_sign_up(on, db):
    async def steps(as_, mdb):
        gid = await _group(as_, "gv-h1", key="minorread")
        view = await as_(KID, "get", f"/api/care/group-visits/{gid}")
        assert view.status_code == 200 and view.json()["sign_up_horses"] == []   # sign-up is the guardian's
        assert (await as_(KID, "post", f"/api/care/group-visits/{gid}/sign-up/gv-h5")).status_code == 403
    run(db, steps)


def test_care_writes_no_providers_collection():
    """Care writes only care_group_visits; Providers' rows change only through their own functions."""
    source = (BACKEND / "core" / "care_group_visits.py").read_text() + (BACKEND / "routes" / "care_group_visits.py").read_text()
    assert not re.search(r"provider_visit(_requests|_prep\w*|s)?\W*\]?\s*\.\s*(insert|update|delete|replace|find_one_and)", source)
    for banned in ("pvr.COLLECTION", "pv.COLLECTION", "db.provider_visit", 'db["provider_visit', "get_collection",
                   "provider_visit_prep_", "pvp.LISTS", "pvp.TEMPLATES"):
        assert banned not in source, banned
    assert set(re.findall(r"\bpvp\.(\w+)\(", source)) <= {"enabled", "list_for_horse"}   # prep is read, never kept
    assert set(re.findall(r"pvr\.(\w+)\(", source)) <= {"enabled", "is_owner_request", "create", "withdraw", "get",
                                                         "get_by_operation"}
    assert set(re.findall(r"\bpv\.(\w+)\(", source)) <= {"normalize_timing", "for_horse"}


def test_switch_mounts_the_routes_only_when_on():
    assert gv.enabled({gv.ENV: "1"}) is True and gv.enabled({}) is False
    server = (BACKEND / "server.py").read_text()
    block = re.search(r"if _care_group_visits\.enabled\(\):\n(\s+.*\n){1,6}", server)
    assert block and "care_group_visits" in block.group(0) and "include_router" in block.group(0)
    assert "PRODUCT_FACILITY_DEPS" in block.group(0)
    assert server.count("build_care_group_visits_router") <= 2   # imported once, mounted only inside the switch


def test_our_index_name_on_another_key_is_reported_not_called_equivalent(db, caplog):
    from core.minor_safety import ensure_guardian_minor_safeguarding_indexes
    async def ensure():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await ensure_guardian_minor_safeguarding_indexes(mongo[db.name])
        finally:
            mongo.close()
    try:  # the setup too, so a failure in it still reaches the clean-up below
        for name in list(db.owners.index_information()):
            if name.startswith("owners_"):
                db.owners.drop_index(name)
        db.owners.create_index("account_user_id", name="owners_user_id")   # our name, another key
        with caplog.at_level("INFO"):
            asyncio.run(ensure())   # startup carries on
        assert any(r.levelname == "ERROR" and "owners_user_id" in r.getMessage() for r in caplog.records)
        assert not any("equivalent" in r.getMessage() and "owners_user_id" in r.getMessage() for r in caplog.records)
        assert "owners_linked_user_id" in db.owners.index_information()
    finally:   # the database is shared by later tests: remove what this test made and put startup's indexes back
        if "owners_user_id" in db.owners.index_information():
            db.owners.drop_index("owners_user_id")
        asyncio.run(ensure())
