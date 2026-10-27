"""FF-27-R010, the Providers half: provider invoices follow the owner's payer
designation (core/provider_payer_designation.py, Finance's half, #636) behind
PROVIDER_FEATURES=payer_designation.

Stamped at issue; the payer reads, prices and pays; the owner keeps a view
without checkout; checkout refuses when who pays changed; notices go to the
payer. With the switch off everything is as before. Real loopback Mongo;
Stripe and the payee lookup are stubbed (money movement is not under test).
"""
import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

import routes.service_provider_payments as spp
from core import provider_payer_designation as ppd
from routes.billing_responsibilities import build_router as build_billing_router

ON = "credentials,payer_designation"
LINES = [{"description": "Spring shots", "quantity": 1, "unit_amount": 120.0, "amount": 120.0}]
DESIGNATIONS = "/api/billing/provider-payer-designations"


class _Sessions:
    def __init__(self):
        self.params = []

    def create(self, params, options=None):
        self.params.append(params)
        return {"id": f"cs_test_{len(self.params)}", "url": "https://checkout.example/x"}


def run(callback, monkeypatch, features=ON):
    if features is None:
        monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    else:
        monkeypatch.setenv("PROVIDER_FEATURES", features)
    monkeypatch.setenv("RESEND_API_KEY", "")
    sessions = _Sessions()
    monkeypatch.setattr(spp, "stripe_client", lambda key: SimpleNamespace(v1=SimpleNamespace(
        checkout=SimpleNamespace(sessions=sessions))))
    monkeypatch.setattr(spp.payee_rules, "load_payee_row",
                        AsyncMock(return_value=({"stripe_connect_account_id": "acct_test"}, "provider")))
    monkeypatch.setattr(spp.payee_rules, "checkout_block_reason", lambda row, kind: None)
    monkeypatch.setattr("routes.billing.audit.record", AsyncMock(), raising=False)

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=3000)
        db = mongo["equinesync_payer_side_" + uuid4().hex[:12]]
        actors = {n: {"id": n, "barn_id": "barn", "role": r, "minor_status": "adult", "full_name": n.title(),
                      "email": f"{n}@example.invalid", "account_status": "active"}
                  for n, r in [("owner", "horse_owner"), ("payer", "rider"), ("other", "parent")]}
        actors["vet"] = {"id": "vet", "barn_id": "barn", "role": "veterinarian", "minor_status": "adult",
                         "full_name": "Dr Vet", "email": "vet@example.invalid", "account_status": "active"}
        await db.users.insert_many([dict(a) for a in actors.values()])
        await db.barns.insert_many([{"id": "barn", "name": "Barn"}, {"id": "vetbarn", "name": "Practice"}])
        await db.horses.insert_one({"id": "horse", "name": "Bella", "barn_id": "barn", "owner_id": "owner"})
        await db.horse_provider_assignments.insert_one({"id": "hpa", "horse_id": "horse", "barn_id": "barn",
                                                        "provider_user_id": "vet", "status": "active",
                                                        "category": "vet"})
        actor = {"value": actors["owner"]}

        async def current():
            return dict(actor["value"])
        app = FastAPI()
        app.include_router(build_billing_router(db=db, get_current_user=current), prefix="/api")
        app.include_router(spp.build_router(db=db, get_current_user=current), prefix="/api")
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
                await callback(c, db, actors, actor, sessions)
        finally:
            await mongo.drop_database(db.name)
            mongo.close()
    asyncio.run(go())


async def as_(actor, actors, who):
    actor["value"] = actors[who]


async def designate(c, actors, actor):
    await as_(actor, actors, "owner")
    made = await c.post(DESIGNATIONS, json={"request_id": "d-" + uuid4().hex[:10], "horse_id": "horse",
                                            "provider_user_id": "vet", "payer_kind": "user",
                                            "payer_user_id": "payer", "effective_from": "2020-01-01"})
    assert made.status_code == 200, made.text
    await as_(actor, actors, "payer")
    ok = await c.post(f"{DESIGNATIONS}/{made.json()['id']}/accept", json={"version": 1, "accept_responsibility": True})
    assert ok.status_code == 200, ok.text
    return ok.json()


async def issue(c, actors, actor):
    await as_(actor, actors, "vet")
    r = await c.post("/api/service-provider/invoices", json={"horse_id": "horse", "items": LINES})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_designated_payer_is_stamped_told_and_pays_and_the_owner_only_views(monkeypatch):
    async def case(c, db, actors, actor, sessions):
        d = await designate(c, actors, actor)
        inv = await issue(c, actors, actor)
        stored = await db.provider_invoices.find_one({"id": inv["id"]})
        assert (stored["payer_kind"], stored["payer_id"], stored["payer_designation_id"]) == ("user", "payer", d["id"])
        assert stored["owner_id"] == "owner"
        told = {n["user_id"] async for n in db.notifications.find({"event_id": inv["id"]})}
        assert told == {"payer"}
        # The payer lists, prices and pays it; the owner sees it without checkout; a stranger sees nothing.
        await as_(actor, actors, "payer")
        mine = (await c.get("/api/provider-invoices")).json()
        assert [i["id"] for i in mine] == [inv["id"]] and mine[0]["payer_access"]["can_pay"] is True
        ref = mine[0]["payer_access"]["basis_ref"]
        assert (await c.get(f"/api/provider-invoices/{inv['id']}/pricing")).status_code == 200
        assert (await c.get(f"/api/provider-invoices/{inv['id']}/branding")).status_code == 200
        await as_(actor, actors, "owner")
        view = (await c.get("/api/provider-invoices")).json()
        assert view[0]["payer_access"]["access"] == "owner_view"
        assert (await c.get(f"/api/provider-invoices/{inv['id']}/pricing")).status_code == 200
        assert (await c.get(f"/api/provider-invoices/{inv['id']}/branding")).status_code == 200
        assert (await c.post(f"/api/provider-invoices/{inv['id']}/checkout", json={})).status_code == 403
        await as_(actor, actors, "other")
        assert (await c.get("/api/provider-invoices")).json() == []
        assert (await c.get(f"/api/provider-invoices/{inv['id']}/pricing")).status_code == 404
        assert (await c.get(f"/api/provider-invoices/{inv['id']}/branding")).status_code == 404
        assert (await c.post(f"/api/provider-invoices/{inv['id']}/checkout", json={})).status_code == 404
        await as_(actor, actors, "payer")
        stale = await c.post(f"/api/provider-invoices/{inv['id']}/checkout",
                             json={"expected_basis_ref": "default_owner"})
        assert stale.status_code == 409 and sessions.params == []
        paid = await c.post(f"/api/provider-invoices/{inv['id']}/checkout", json={"expected_basis_ref": ref})
        assert paid.status_code == 200, paid.text
        meta = sessions.params[-1]["metadata"]
        assert (meta["payer_kind"], meta["payer_id"], meta["payer_basis_ref"]) == ("user", "payer", ref)
    run(case, monkeypatch)


def test_when_the_designation_stops_holding_the_owner_pays_again(monkeypatch):
    async def case(c, db, actors, actor, sessions):
        await designate(c, actors, actor)
        inv = await issue(c, actors, actor)
        await db[ppd.COLLECTION].update_many({}, {"$set": {"status": "revoked"}})
        await as_(actor, actors, "payer")
        assert (await c.post(f"/api/provider-invoices/{inv['id']}/checkout", json={})).status_code == 404
        await as_(actor, actors, "owner")
        assert (await c.post(f"/api/provider-invoices/{inv['id']}/checkout", json={})).status_code == 200
    run(case, monkeypatch)


def test_a_barn_payer_is_told_through_its_current_billing_staff(monkeypatch):
    async def case(c, db, actors, actor, sessions):
        await db.account_memberships.insert_many([
            {"id": "m-mgr", "user_id": "mgr", "barn_id": "barn", "role": "barn_manager", "membership_status": "active"},
            {"id": "m-old", "user_id": "gone", "barn_id": "barn", "role": "barn_manager", "membership_status": "ended"},
            {"id": "m-own", "user_id": "owner", "barn_id": "barn", "role": "horse_owner",
             "membership_status": "active"},
        ])
        monkeypatch.setattr(ppd, "current_basis", AsyncMock(return_value={
            "basis": "designated", "payer_kind": "facility", "payer_id": "barn", "payer_name": "Barn",
            "payer_designation_id": "d", "payer_designation_version": 1}))
        inv = await issue(c, actors, actor)
        assert {n["user_id"] async for n in db.notifications.find({"event_id": inv["id"]})} == {"mgr"}
    run(case, monkeypatch)


def test_a_recurring_invoice_is_stamped_at_issue_too(monkeypatch):
    from datetime import date
    from core import provider_recurring_invoices as prec

    async def case(c, db, actors, actor, sessions):
        d = await designate(c, actors, actor)
        await db.subscriptions.insert_one({"id": "sub", "owner_user_id": "vet", "status": "active",
                                           "plan_tier_code": "service_provider_premium"})
        await db[prec.COLLECTION].insert_one({
            "id": "tpl", "provider_user_id": "vet", "provider_name": "Dr Vet", "barn_id": "barn", "horse_id": "horse",
            "horse_name": "Bella", "owner_id": "owner", "items": LINES, "cadence": "monthly", "day_of_month": 5,
            "start_date": "2026-10-01", "due_days": 14, "active": True,
            "payee": {"payee_kind": "individual", "payee_id": "vet"}})
        router = spp.build_router(db=db, get_current_user=None)
        out = await router.run_invoice_automation(date(2026, 11, 5))
        assert out["recurring"]["generated"] == 1
        stored = await db.provider_invoices.find_one({"recurring_invoice_id": "tpl"})
        assert (stored["payer_kind"], stored["payer_id"]) == ("user", "payer")
        assert stored["payer_designation_id"] == d["id"]
        assert {n["user_id"] async for n in db.notifications.find({"event_id": stored["id"]})} == {"payer"}
    run(case, monkeypatch)


def test_with_the_switch_off_nothing_changes(monkeypatch):
    async def case(c, db, actors, actor, sessions):
        inv = await issue(c, actors, actor)
        stored = await db.provider_invoices.find_one({"id": inv["id"]})
        assert not {"payer_kind", "payer_id", "payer_designation_id"} & set(stored)
        assert {n["user_id"] async for n in db.notifications.find({"event_id": inv["id"]})} == {"owner"}
        await as_(actor, actors, "owner")
        assert [i["id"] for i in (await c.get("/api/provider-invoices")).json()] == [inv["id"]]
        assert (await c.post(f"/api/provider-invoices/{inv['id']}/checkout", json={})).status_code == 200
        assert "payer_kind" not in sessions.params[-1]["metadata"]
        await as_(actor, actors, "payer")
        assert (await c.get("/api/provider-invoices")).json() == []
        assert (await c.post(f"/api/provider-invoices/{inv['id']}/checkout", json={})).status_code == 404
    run(case, monkeypatch, features=None)
