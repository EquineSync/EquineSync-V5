"""A Stripe account update never erases a payout hold, a lift or a review placed while it was being applied.

``apply_account_update`` reads the account's row, builds a whole new ``payout_eligibility`` from it and writes that
back. An operator's action that landed between the read and the write used to be overwritten: the hold was gone and the
payee could be paid. The write now names the admin action it was built over, and is rebuilt when that has changed.

Every webhook case posts a real ``account.updated`` delivery to the endpoint that receives it, on the stand-in database
of ``test_provider_kyc_eligibility``. The last cases run on a real MongoDB, because how a query matches a null or
missing object is MongoDB's rule and not the stand-in's.
"""
from __future__ import annotations

import asyncio
import copy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from motor.motor_asyncio import AsyncIOMotorCollection

BACKEND = Path(__file__).resolve().parents[1]
for path in (BACKEND, BACKEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import test_provider_kyc_eligibility as K  # noqa: E402
from core import provider_kyc as kyc  # noqa: E402
from routes.barn_invoice_payments import build_router as build_barn_router  # noqa: E402
from routes.service_provider_payments import build_router as build_provider_router  # noqa: E402
from routes.trainer_billing_packages import build_router as build_trainer_router  # noqa: E402
from test_onboarding_recovery_commands import run_db  # noqa: E402

DUE = {"currently_due": ["individual.id_number"]}
ROW = {"id": "acct-owner", "stripe_connect_account_id": "acct_1", "stripe_connect_status": "pending"}
MANAGER = {"id": "told-1", "role": "barn_manager", "barn_id": "acct-owner", "email": "m@example.test",
           "full_name": "M", "account_status": "active", "role_status": "active", "status": "active"}
# case: the webhook that receives the delivery, its ledger, the row's collection and the row
CASES = {
    "trainer": ("stripe-trainer-packages", "trainer_package_billing_events", "users",
                {**K.TRAINER, **ROW, "account_status": "active"}),
    "provider": ("stripe-provider-payments", "provider_billing_events", "users",
                 {**K.VET, **ROW, "account_status": "active"}),
    "practice": ("stripe-provider-payments", "provider_billing_events", "provider_practices",
                 {**ROW, "name": "Pilot Vets", "authorized_representative": {"user_id": "told-1"}}),
    "barn": ("stripe-barn-invoices", "barn_invoice_billing_events", "barns", {**ROW, "name": "Pilot Stable"}),
}


def _hold(row, n=1):
    row["payout_eligibility"] = kyc.place_hold(row.get("payout_eligibility") or {}, reason="Identity report",
                                               actor_id="operator-1", action_id=f"ba_hold_{n}", expires_at=None, now=K.NOW)


def _lift(row, n=1):
    row["payout_eligibility"] = kyc.lift_hold(row["payout_eligibility"], reason="Cleared", actor_id="operator-1",
                                              action_id=f"ba_lift_{n}", now=K.NOW)


def _reviewed(row, n=1):
    row["payout_eligibility"] = {**(row.get("payout_eligibility") or {}), "last_admin_action_id": f"ba_review_{n}"}


@pytest.fixture(params=list(CASES))
def hook(request, monkeypatch):
    for name in ("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET", "STRIPE_PROVIDER_WEBHOOK_SECRET",
                 "STRIPE_BARN_INVOICE_WEBHOOK_SECRET", "STRIPE_TRAINER_PACKAGE_CONNECT_WEBHOOK_SECRET",
                 "STRIPE_PROVIDER_CONNECT_WEBHOOK_SECRET", "STRIPE_BARN_INVOICE_CONNECT_WEBHOOK_SECRET"):
        monkeypatch.delenv(name, raising=False)
    path, ledger, collection, row = CASES[request.param]
    audits, db = K._capture_audit(monkeypatch), K._DB()
    db[collection].rows.append(copy.deepcopy(row))
    db.users.rows.append(dict(MANAGER))
    stored = db[collection].rows[0]
    # what the account looked like before the delivery: known to Stripe, nothing outstanding
    asyncio.run(kyc.apply_account_update(db, K._account(), now=K.NOW))
    assert stored["payout_eligibility"]["stripe_status"] == kyc.ELIGIBLE and audits == [] and not db.notifications.rows

    async def nobody():
        return {}
    app = FastAPI()
    for router in (build_trainer_router(db=db, get_current_user=nobody),
                   build_provider_router(db=db, get_current_user=nobody), build_barn_router(db=db)):
        app.include_router(router, prefix="/api")
    client = TestClient(app)

    def send(event="evt_1", **account):
        return client.post(f"/api/webhook/{path}", json={
            "id": event, "type": "account.updated", "data": {"object": {"object": "account", **K._account(**account)}}})
    return SimpleNamespace(db=db, row=stored, rows=db[collection], ledger=db[ledger], audits=audits, send=send)


def _before_the_write(monkeypatch, coll, changes):
    """Run the next of ``changes`` on the row right before each write of a new eligibility object; count the writes."""
    update, writes, left = coll.update_one, [], list(changes)

    async def update_one(query, change, upsert=False):
        if "payout_eligibility" in (change.get("$set") or {}):
            writes.append(query)
            if left:
                left.pop(0)()
        return await update(query, change, upsert=upsert)
    monkeypatch.setattr(coll, "update_one", update_one)
    return writes


def test_a_hold_placed_between_the_read_and_the_write_survives(hook, monkeypatch):
    writes = _before_the_write(monkeypatch, hook.rows, [lambda: _hold(hook.row)])
    assert hook.send(requirements=DUE).json() == {"ok": True}
    elig = hook.row["payout_eligibility"]
    assert (elig["status"], elig["admin_hold"]["active"], elig["last_admin_action_id"]) == (
        kyc.ADMIN_HOLD, True, "ba_hold_1")
    assert elig["currently_due"] == DUE["currently_due"]  # and what Stripe said is kept beside it
    assert [h["source"] for h in elig["history"]][-2] == "admin.override.hold" and len(writes) == 2
    assert hook.ledger.rows[0]["processing_status"] == "ok"


def test_a_lift_placed_between_the_read_and_the_write_survives(hook, monkeypatch):
    _hold(hook.row)
    writes = _before_the_write(monkeypatch, hook.rows, [lambda: _lift(hook.row)])
    assert hook.send(requirements=DUE).json() == {"ok": True}
    elig = hook.row["payout_eligibility"]
    assert (elig["admin_hold"]["active"], elig["last_admin_action_id"]) == (False, "ba_lift_1")
    assert elig["status"] == elig["stripe_status"] != kyc.ADMIN_HOLD and len(writes) == 2


def test_a_review_recorded_between_the_read_and_the_write_stays_named(hook, monkeypatch):
    _before_the_write(monkeypatch, hook.rows, [lambda: _reviewed(hook.row)])
    assert hook.send(requirements=DUE).json() == {"ok": True}
    elig = hook.row["payout_eligibility"]
    assert elig["last_admin_action_id"] == "ba_review_1" and elig["currently_due"] == DUE["currently_due"]


def test_after_a_retry_people_are_told_once_and_the_trail_says_it_once(hook, monkeypatch):
    """Also restricted, so both audit rows are written: each once, and one history entry, though the update was built
    three times."""
    _before_the_write(monkeypatch, hook.rows, [lambda: _hold(hook.row, 1), lambda: _hold(hook.row, 2)])
    assert hook.send(payouts_enabled=False, requirements={**DUE, "disabled_reason": "requirements.past_due"}).json() == {
        "ok": True}
    assert [n["event_type"] for n in hook.db.notifications.rows] == ["provider.kyc.step_up_required"]
    elig = hook.row["payout_eligibility"]
    assert [a["action"] for a in hook.audits] == ["provider.kyc.step_up_required", f"provider.kyc.{elig['stripe_status']}"]
    assert [h["source"] for h in elig["history"]].count("stripe.account.updated") == 2  # the first sync and this one
    assert elig["last_admin_action_id"] == "ba_hold_2"


def test_three_misses_answer_500_write_nothing_and_the_resend_applies(hook, monkeypatch):
    writes = _before_the_write(monkeypatch, hook.rows, [lambda n=n: _hold(hook.row, n) for n in (1, 2, 3)])
    assert hook.send(requirements=DUE).status_code == 500
    assert len(writes) == kyc.ACCOUNT_UPDATE_TRIES == 3
    event = hook.ledger.rows[0]
    assert (event["processing_status"], event["last_error_class"]) == ("failed", "StaleSnapshot")
    elig = hook.row["payout_eligibility"]
    assert elig["last_admin_action_id"] == "ba_hold_3" and elig["currently_due"] == []
    assert hook.audits == [] and hook.db.notifications.rows == []

    assert hook.send(requirements=DUE).json() == {"ok": True}  # Stripe sends the same event again
    elig = hook.row["payout_eligibility"]
    assert (elig["status"], elig["last_admin_action_id"]) == (kyc.ADMIN_HOLD, "ba_hold_3")
    assert elig["currently_due"] == DUE["currently_due"] and event["processing_status"] == "ok"
    assert len(hook.db.notifications.rows) == 1
    assert hook.send(requirements=DUE).json() == {"ok": True, "duplicate": True}


def test_two_stripe_updates_racing_each_other_do_not_refuse_one_another(hook, monkeypatch):
    def another_delivery():
        hook.row["stripe_connect_updated_at"] = "2026-09-09T12:00:01+00:00"
        hook.row["payout_eligibility"] = {**hook.row["payout_eligibility"], "eventually_due": ["external_account"]}
    writes = _before_the_write(monkeypatch, hook.rows, [another_delivery])
    assert hook.send(requirements=DUE).json() == {"ok": True}
    assert len(writes) == 1 and hook.row["payout_eligibility"]["currently_due"] == DUE["currently_due"]


def test_an_account_removed_before_the_write_is_nobody_s_and_nobody_is_told(hook, monkeypatch):
    _before_the_write(monkeypatch, hook.rows, [lambda: hook.rows.rows.remove(hook.row)])
    assert hook.send(requirements=DUE).json() == {"ok": True}
    assert hook.audits == [] and hook.db.notifications.rows == []


@pytest.mark.parametrize("named", ["expected_updated_at", "expected_admin_action_id", "both"])
def test_a_caller_that_names_what_it_expects_is_refused_at_once(hook, monkeypatch, named):
    """The operator's re-read of an account: its first miss is its answer."""
    both = {"expected_updated_at": hook.row["stripe_connect_updated_at"], "expected_admin_action_id": None}
    expected = both if named == "both" else {named: both[named]}
    writes = _before_the_write(monkeypatch, hook.rows, [lambda: _hold(hook.row)])
    with pytest.raises(kyc.StaleSnapshot):
        asyncio.run(kyc.apply_account_update(hook.db, K._account(requirements=DUE), now=K.NOW, **expected))
    assert len(writes) == 1 and hook.row["payout_eligibility"]["last_admin_action_id"] == "ba_hold_1"


def test_a_named_admin_action_that_is_already_out_of_date_is_refused(hook, monkeypatch):
    """The hold landed before this call read the row, so only the name the caller gave can tell."""
    _hold(hook.row)
    writes = _before_the_write(monkeypatch, hook.rows, [])
    with pytest.raises(kyc.StaleSnapshot):
        asyncio.run(kyc.apply_account_update(hook.db, K._account(requirements=DUE), now=K.NOW,
                                             expected_admin_action_id=None))
    assert len(writes) == 1 and hook.row["payout_eligibility"]["currently_due"] == []
    assert hook.audits == [] and hook.db.notifications.rows == []


@pytest.mark.parametrize("hook", ["practice"], indirect=True)
def test_after_a_retry_the_people_told_are_the_ones_the_last_read_names(hook, monkeypatch):
    hook.db.users.rows.append({**MANAGER, "id": "told-2", "email": "n@example.test"})

    def hold_and_new_representative():
        _hold(hook.row)
        hook.row["authorized_representative"] = {"user_id": "told-2"}
    _before_the_write(monkeypatch, hook.rows, [hold_and_new_representative])
    assert hook.send(requirements=DUE).json() == {"ok": True}
    assert [n["user_id"] for n in hook.db.notifications.rows] == ["told-2"]


# ---------------------------------------------------------------------------
# On a real MongoDB

@pytest.mark.requires_mongo
@pytest.mark.parametrize("start", ["missing", "null", "never_touched_by_an_operator"])
@pytest.mark.parametrize("collection", ["users", "provider_practices", "barns"])
def test_on_mongodb_an_account_no_operator_has_touched_is_updated_and_a_hold_in_between_survives(
        _require_mongo, monkeypatch, collection, start):
    K._capture_audit(monkeypatch)
    real, state = AsyncIOMotorCollection.update_one, {"writes": 0, "hold": False}

    async def update_one(self, query, change, *args, **kwargs):
        if self.name == collection and "payout_eligibility" in (change.get("$set") or {}):
            state["writes"] += 1
            if state["hold"]:
                state["hold"] = False
                row = await self.find_one({"id": ROW["id"]})
                _hold(row)
                await real(self, {"id": ROW["id"]}, {"$set": {"payout_eligibility": row["payout_eligibility"]}})
        return await real(self, query, change, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "update_one", update_one)

    async def check(db):
        before = {"missing": {}, "null": {"payout_eligibility": None},
                  "never_touched_by_an_operator": {"payout_eligibility": kyc.build_eligibility(K._account(), now=K.NOW)}}
        await db[collection].insert_one({**ROW, **before[start]})
        assert (await kyc.apply_account_update(db, K._account(), now=K.NOW))["stripe_status"] == kyc.ELIGIBLE
        row = await db[collection].find_one({"id": ROW["id"]})
        assert row["payout_eligibility"]["stripe_status"] == kyc.ELIGIBLE and state["writes"] == 1
        await db[collection].update_one({"id": ROW["id"]}, {"$set": before[start]} if before[start]
                                        else {"$unset": {"payout_eligibility": ""}})
        state.update(writes=0, hold=True)
        elig = await kyc.apply_account_update(db, K._account(), now=K.NOW)
        row = await db[collection].find_one({"id": ROW["id"]})
        assert row["payout_eligibility"]["status"] == elig["status"] == kyc.ADMIN_HOLD and state["writes"] == 2
        assert row["payout_eligibility"]["last_admin_action_id"] == "ba_hold_1"

    run_db(check)
