"""A limited trial's limits lift exactly when the account's own workspace has a paid plan in force.

Lead's ruling, 13 Nov 2026: "converted" is what ``core.paywall_gate.has_paid`` says about the account's own workspace,
and never the user row. Before this, ``core/limited_trial.py`` read ``subscription_status`` and ``membership_tier`` from
the user row, which nothing writes after sign-up: a limited-trial owner who paid through Checkout stayed capped at one
horse and was locked out of every horse write from day 8.

The real app over a real MongoDB: a real sign-up on a limited path, the real checkout route and the real webhook
writer. Only the Stripe client is a stand-in, and the clock is the product's own hook (core.limited_trial.now_utc).
"""
from __future__ import annotations

import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import motor.motor_asyncio
import pytest

from core import limited_trial, paywall_gate
from core import onboarding_commands
from core.billing_workspace import personal_workspace_id
from core.quick_add_commands import COLLECTION as QUICK_ADD_RECEIPTS
from routes import subscriptions as S
from routes import subscriptions_webhook_handlers as H

START = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc)   # a fixed sign-up moment; the tests move the clock from it
PROFILES = {"prospective_horse_owner": {"ownership_interest": "A schoolmaster for second level"},
            "other": {"connection_description": "Equine photographer"}}


class _Stripe:
    """Records the checkout session the product asks Stripe for; answers with ids."""
    def __init__(self):
        self.sessions = []
        outer = self

        class _Customers:
            def create(self, params=None, **_):
                return {"id": f"cus_{uuid.uuid4().hex[:8]}"}

        class _Sessions:
            def create(self, params=None, **_):
                outer.sessions.append(params)
                return {"id": f"cs_{uuid.uuid4().hex[:8]}", "url": "https://stripe.test/checkout"}

        class _NS:
            pass
        self.v1 = _NS()
        self.v1.customers = _Customers()
        self.v1.checkout = _NS()
        self.v1.checkout.sessions = _Sessions()


@pytest.fixture
def billing(client, isolated_app_database, monkeypatch):
    """The app with Stripe stood in, the plans provisioned, and the clock at the sign-up moment (day 0): the seven-day
    window is stamped from it, so day 8 is a full day past its end."""
    db = isolated_app_database
    stripe = _Stripe()
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_limited_trial")
    monkeypatch.setenv("APP_BASE_URL", "http://localhost:3000")
    monkeypatch.setattr(S, "stripe_client", lambda *_a, **_k: stripe)
    db.plans.insert_many([{**tier, "active": True, "stripe_price_id_monthly": f"price_{tier['tier_code']}"}
                          for tier in S.PLAN_CATALOG if tier["tier_code"] in S.SUBSCRIBABLE_TIERS])
    _clock(monkeypatch, day=0)
    return client, db, stripe


def _clock(monkeypatch, day):
    monkeypatch.setattr("core.limited_trial.now_utc", lambda: START + timedelta(days=day))


def _signup(client, profile_type="prospective_horse_owner"):
    signed = client.post("/api/auth/signup", json={
        "email": f"trial_{uuid.uuid4().hex[:10]}@example.com", "password": "longenough1", "full_name": "Pat Prospect",
        "phone": "555-0100", "country": "US", "state": "KY", "accept_terms": True, "accept_privacy": True,
        "profile_type": profile_type, "profile": dict(PROFILES[profile_type])})
    assert signed.status_code == 200, signed.text
    body = signed.json()
    return body["user"], {"Authorization": f"Bearer {body['token']}"}


def _pay(client, db, stripe, monkeypatch, user, auth, status):
    """Buy the owner plan through the real checkout route; deliver checkout.session.completed to the real writer."""
    before = len(stripe.sessions)
    bought = client.post("/api/subscriptions/checkout", headers=auth, json={
        "plan_tier_code": "individual_owner", "billing_cycle": "monthly", "origin_url": "http://localhost:3000"})
    assert bought.status_code == 200 and len(stripe.sessions) == before + 1, bought.text
    params = stripe.sessions[-1]
    sub_id = f"sub_{uuid.uuid4().hex[:10]}"
    monkeypatch.setattr(H, "_retrieve_stripe_subscription", lambda sid: {
        "id": sid, "status": status, "items": {"data": [{}]}, "metadata": params["metadata"]})

    async def deliver():
        mongo = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await H.process_event(mongo[os.environ["DB_NAME"]], {
                "id": f"evt_{uuid.uuid4().hex[:10]}", "type": "checkout.session.completed",
                "data": {"object": {"mode": "subscription", "subscription": sub_id, "customer": params["customer"],
                                    "metadata": params["metadata"]}}})
        finally:
            mongo.close()
    assert asyncio.run(deliver())[0] == 200
    workspace = personal_workspace_id(user)
    row = db.subscriptions.find_one({"id": sub_id}, {"_id": 0})
    assert row["status"] == status and row["barn_id"] == workspace and row["plan_tier_code"] == "individual_owner"
    assert db.barns.find_one({"id": workspace})["subscription_id"] == sub_id
    return sub_id


def _horse(client, auth, name):
    return client.post("/api/horses", headers=auth, json={"name": name})


def _edit(client, auth, horse_id, **fields):
    return client.patch(f"/api/horses/{horse_id}", headers=auth, json=fields)


def _code(response):
    detail = response.json().get("detail")
    return detail.get("code") if isinstance(detail, dict) else detail


def _trial(client, auth):
    me = client.get("/api/auth/me", headers=auth)
    assert me.status_code == 200, me.text
    return me.json()["limited_trial"]


def _one_horse(client, auth):
    made = _horse(client, auth, "Bella")
    assert made.status_code == 200, made.text
    return made.json()["id"]


@pytest.mark.parametrize("status", ["active", "trialing"])
@pytest.mark.parametrize("profile_type", ["prospective_horse_owner", "other"])
def test_a_paid_limited_trial_owner_adds_a_second_horse_right_after_paying_and_edits_on_day_8(
        billing, monkeypatch, status, profile_type):
    client, db, stripe = billing
    user, auth = _signup(client, profile_type)
    horse_id = _one_horse(client, auth)
    assert _code(_horse(client, auth, "Second")) == "limited_trial_horse_cap"   # the cap, before paying
    _pay(client, db, stripe, monkeypatch, user, auth, status)
    # Nothing wrote the user row: it still reads as it did at sign-up, and is not what lifts the limits.
    stored = db.users.find_one({"id": user["id"]})
    assert stored["subscription_status"] == "free" and stored["membership_tier"] == "free"
    assert stored["enrollment_path"].startswith("limited_trial")
    assert _horse(client, auth, "Second").status_code == 200
    assert _trial(client, auth)["converted"] is True
    _clock(monkeypatch, day=8)
    assert _edit(client, auth, horse_id, color="bay").status_code == 200
    assert db.horses.find_one({"id": horse_id})["color"] == "bay"
    assert _horse(client, auth, "Third").status_code == 200
    assert db.horses.count_documents({"owner_id": user["id"]}) == 3


def test_an_unpaid_limited_trial_owner_stays_capped_and_is_locked_from_day_8(billing, monkeypatch):
    client, db, _stripe = billing
    user, auth = _signup(client)
    horse_id = _one_horse(client, auth)
    refused = _horse(client, auth, "Second")
    assert refused.status_code == 409 and _code(refused) == "limited_trial_horse_cap"
    assert _edit(client, auth, horse_id, color="bay").status_code == 200       # editing is fine while the window is open
    _clock(monkeypatch, day=8)
    for refused in (_edit(client, auth, horse_id, color="grey"), _horse(client, auth, "Second")):
        assert refused.status_code == 402 and _code(refused) == "limited_trial_expired"
    assert db.horses.find_one({"id": horse_id})["color"] == "bay"                # nothing written after expiry
    assert db.horses.count_documents({"owner_id": user["id"]}) == 1
    assert client.get("/api/horses", headers=auth).status_code == 200           # reads continue


@pytest.mark.parametrize("row", [
    {"subscription_status": "active", "membership_tier": "individual_owner"},
    {"subscription_status": "trialing", "membership_tier": "private_owner_plus"},
    {"subscription_status": "paid", "membership_tier": "individual_owner"},
    {"subscription_status": "past_due", "membership_tier": "individual_owner",
     "subscription_plan_code": "individual_owner"},
], ids=["active", "trialing", "paid", "past_due"])
def test_a_user_row_left_at_active_or_trialing_with_no_subscription_behind_it_is_not_converted(billing, monkeypatch, row):
    """The old path, closed for rows that already exist (the legacy membership webhook wrote them, or a hand)."""
    client, db, _stripe = billing
    user, auth = _signup(client)
    horse_id = _one_horse(client, auth)
    db.users.update_one({"id": user["id"]}, {"$set": row})
    assert db.subscriptions.count_documents({}) == 0
    assert _trial(client, auth)["converted"] is False
    assert _code(_horse(client, auth, "Second")) == "limited_trial_horse_cap"
    _clock(monkeypatch, day=8)
    assert _trial(client, auth)["expired"] is True
    assert _code(_edit(client, auth, horse_id, color="bay")) == "limited_trial_expired"
    assert _code(_horse(client, auth, "Second")) == "limited_trial_expired"
    assert db.horses.count_documents({"owner_id": user["id"]}) == 1


def test_a_past_due_plan_lifts_the_limits_only_when_a_payment_was_once_kept(billing, monkeypatch):
    """has_paid's own rule, with no third one: Stripe holds a plan past_due for weeks after a trial's first charge
    fails, and that workspace was never charged."""
    client, db, stripe = billing
    user, auth = _signup(client)
    horse_id = _one_horse(client, auth)
    _pay(client, db, stripe, monkeypatch, user, auth, "past_due")
    assert _trial(client, auth)["converted"] is False
    assert _code(_horse(client, auth, "Second")) == "limited_trial_horse_cap"
    _clock(monkeypatch, day=8)
    assert _code(_edit(client, auth, horse_id, color="bay")) == "limited_trial_expired"
    # A payment EquineSync kept, as invoice.paid writes it (the same rows test_paywall_gate.py's _payment writes).
    workspace = personal_workspace_id(user)
    db.payments.insert_one({"id": "pi_kept", "stripe_payment_intent_id": "pi_kept", "barn_id": workspace,
                            "status": "succeeded", "amount_cents": 1500, "subscription_id": "sub_stripe_old",
                            "stripe_invoice_id": "in_kept"})
    db.subscription_payment_ledger.insert_one({"_id": "stripe:paid:in_kept", "account_id": workspace, "source": "stripe",
                                               "kind": "paid", "amount_cents": 1500,
                                               "refs": {"stripe_invoice_id": "in_kept"}})
    assert _trial(client, auth)["converted"] is True
    assert _edit(client, auth, horse_id, color="bay").status_code == 200
    assert _horse(client, auth, "Second").status_code == 200


def test_when_the_plan_cannot_be_read_the_guards_answer_a_retryable_error_not_a_trial_refusal(billing, monkeypatch):
    """A failed read neither lifts the limits nor tells a payer their trial has ended."""
    client, db, stripe = billing
    user, auth = _signup(client)
    horse_id = _one_horse(client, auth)
    _pay(client, db, stripe, monkeypatch, user, auth, "active")

    async def unreadable(_db, _user):
        raise RuntimeError("the store did not answer")
    monkeypatch.setattr(paywall_gate, "has_paid", unreadable)
    for day in (0, 8):
        _clock(monkeypatch, day=day)
        for refused in (_horse(client, auth, "Second"), _edit(client, auth, horse_id, color="bay")):
            assert refused.status_code == 503, refused.text
            assert refused.json()["detail"] == limited_trial.PLAN_CHECK_UNAVAILABLE
            assert refused.headers["retry-after"] == "5"
        # /auth/me still answers, and claims neither "converted" nor "expired".
        trial = _trial(client, auth)
        assert trial["unavailable"] is True and trial["converted"] is None and trial["expired"] is None
        assert trial["limited"] is True and trial["horse_cap"] == 1 and trial["expires_at"]
    assert db.horses.count_documents({"owner_id": user["id"]}) == 1
    assert db.horses.find_one({"id": horse_id})["color"] is None    # the refused edits wrote nothing


def test_a_quick_add_horse_refused_for_an_unreadable_plan_holds_no_receipt_and_can_be_sent_again(billing, monkeypatch):
    """The Quick Add form claims a receipt before the route runs, and an error after the claim stays held. The plan read
    fails before any write, so its claim is released: "please try again in a moment" has to be true for the form too."""
    client, db, stripe = billing
    user, auth = _signup(client)
    _one_horse(client, auth)
    _pay(client, db, stripe, monkeypatch, user, auth, "active")
    readable = paywall_gate.has_paid

    async def unreadable(_db, _user):
        raise RuntimeError("the store did not answer")
    monkeypatch.setattr(paywall_gate, "has_paid", unreadable)
    form = {**auth, "X-Editor-Request-ID": "trial-plan-read-0001"}
    refused = client.post("/api/horses", headers=form, json={"name": "Second"})
    assert refused.status_code == 503, refused.text
    assert refused.json() == {"detail": limited_trial.PLAN_CHECK_UNAVAILABLE, "code": "quick_add_rejected"}
    assert refused.headers["retry-after"] == "5"
    assert db[QUICK_ADD_RECEIPTS].count_documents({}) == 0 and db.horses.count_documents({"owner_id": user["id"]}) == 1
    monkeypatch.setattr(paywall_gate, "has_paid", readable)
    sent = client.post("/api/horses", headers=form, json={"name": "Second"})      # the same attempt, sent again
    assert sent.status_code == 200, sent.text
    assert db.horses.count_documents({"owner_id": user["id"]}) == 2
    assert [row["state"] for row in db[QUICK_ADD_RECEIPTS].find({})] == ["completed"]


@pytest.mark.parametrize("failing_read", [1, 2], ids=["before the claim", "after the claim"])
def test_the_setup_editors_horse_refused_for_an_unreadable_plan_holds_no_receipt_and_can_be_sent_again(
        billing, monkeypatch, failing_read):
    """The onboarding editor reads the plan in its preflight, claims a receipt, then create_horse reads it again. Either
    read can fail; both happen before any write, so neither may leave a receipt that no retry completes."""
    client, db, stripe = billing
    user, auth = _signup(client)
    _one_horse(client, auth)
    _pay(client, db, stripe, monkeypatch, user, auth, "active")
    readable, reads = paywall_gate.has_paid, []

    async def unreadable_once(db_, user_):
        reads.append(1)
        if len(reads) == failing_read:
            raise RuntimeError("the store did not answer")
        return await readable(db_, user_)
    monkeypatch.setattr(paywall_gate, "has_paid", unreadable_once)
    command = {"request_id": "trial-setup-horse-0001", "base_version": "new", "data": {"name": "Second"}}
    refused = client.post("/api/onboarding/commands/horses", headers=auth, json=command)
    assert refused.status_code == 503 and len(reads) == failing_read, refused.text
    assert refused.json()["detail"] == {"code": "onboarding_command_rejected",
                                        "message": limited_trial.PLAN_CHECK_UNAVAILABLE["message"]}
    assert refused.headers["retry-after"] == "5"
    assert db[onboarding_commands.COLLECTION].count_documents({}) == 0
    assert db.horses.count_documents({"owner_id": user["id"]}) == 1
    sent = client.post("/api/onboarding/commands/horses", headers=auth, json=command)   # the same request, sent again
    assert sent.status_code == 200 and sent.json()["state"] == "completed", sent.text
    assert db.horses.count_documents({"owner_id": user["id"]}) == 2
    assert [row["state"] for row in db[onboarding_commands.COLLECTION].find({})] == ["completed"]


@pytest.mark.parametrize("paid", [False, True], ids=["unpaid", "paid"])
@pytest.mark.parametrize("day", [1, 8])
def test_auth_me_shows_the_same_state_the_guards_enforce(billing, monkeypatch, paid, day):
    client, db, stripe = billing
    user, auth = _signup(client)
    horse_id = _one_horse(client, auth)
    if paid:
        _pay(client, db, stripe, monkeypatch, user, auth, "active")
    _clock(monkeypatch, day=day)
    trial = _trial(client, auth)
    assert trial["converted"] is paid and trial["expired"] is (day == 8 and not paid)
    edit, add = _edit(client, auth, horse_id, color="bay"), _horse(client, auth, "Second")
    # expired -> every write 402; converted -> every write allowed; neither -> edits allowed, the second horse capped.
    assert (edit.status_code == 402) is trial["expired"] and (add.status_code == 402) is trial["expired"]
    assert (add.status_code == 200) is trial["converted"]
    if not trial["expired"] and not trial["converted"]:
        assert edit.status_code == 200 and _code(add) == "limited_trial_horse_cap"


def test_an_account_outside_the_limited_trial_pays_no_plan_read(monkeypatch):
    """is_limited_trial_account answers first, and it is pure: the database is never asked."""
    async def never(_db, _user):
        raise AssertionError("the plan was read for an account outside the limited trial")
    monkeypatch.setattr(paywall_gate, "has_paid", never)
    ordinary = {"id": "u-ordinary", "role": "horse_owner", "enrollment_path": "individual_horse_owner",
                "subscription_status": "free", "membership_tier": "free"}
    trainer = {"id": "u-trainer", "role": "trainer", "enrollment_path": "limited_trial_rider"}   # a path for another role

    async def run():
        for user in (ordinary, trainer, None):
            assert await limited_trial.state_for(None, user) is None
            await limited_trial.require_write_allowed(None, user)
        for user in (ordinary, trainer):
            await limited_trial.require_horse_capacity(None, user)
            assert limited_trial.unavailable_state(user) is None
    asyncio.run(run())
