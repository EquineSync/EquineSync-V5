"""The free trial is given once, and the card is always asked for (founder's 21m and 21p).

Founder, 14 Nov 2026: "free trials occur only once". 15 Nov 2026: "21p card check" (Stripe checks the card when the
trial starts; nothing is charged until it ends).

Checkout gives the 14 days to an account that has never had a plan, counted from the plans filed under it. A barn
plan bought before the barn exists is moved to the barn its buyer then creates (core/barn_plan.py), which leaves the
buyer's own account with no plan filed under it: the next plan they bought for themselves carried a second trial.
A plan that moved away is still a plan the account has had.

Real routers and MongoDB (a replica set: the move is a transaction); the plan is bought through the real checkout
route, delivered to the real webhook writer, and moved by really creating the barn. Only the Stripe client is a
stand-in. The harness is tests/test_barn_plan_follows_new_barn.py's.
"""
from __future__ import annotations

import pytest

from core import billing_workspace, paywall_gate
from routes import subscriptions as S
from test_barn_plan_follows_new_barn import ORIGIN, _scenario, _signed_up


def _trial(params):
    return (params.get("subscription_data") or {}).get("trial_period_days")


async def _press(w, tier):
    return await w.c.post("/api/subscriptions/checkout",
                          json={"plan_tier_code": tier, "billing_cycle": "monthly", **ORIGIN})


def _reads_back_as_paid(w, sub_id):
    """The harness's Stripe keeps what it was asked to create, not sessions to read back, and a second purchase reads
    the first one's session (core/checkout_in_flight.py). That session was paid, so it reads as Stripe reads a paid
    one: complete, naming its subscription."""
    w.stripe.v1.checkout.sessions.retrieve = lambda session_id, **_: {
        "id": session_id, "status": "complete", "subscription": sub_id}


def test_a_plan_that_moved_to_the_barn_is_still_the_accounts_one_trial(monkeypatch):
    async def check(w):
        params, sub_id = await w.buy("starter_barn")
        assert _trial(params) == S.TRIAL_DAYS                       # the first plan: 14 days, card collected
        barn_id = await w.create_barn()
        moved = await w.db.subscriptions.find_one({"stripe_subscription_id": sub_id}, {"_id": 0})
        assert (moved["barn_id"], moved["moved_from_account_id"]) == (barn_id, w.workspace)
        assert await w.db.subscriptions.count_documents({"barn_id": w.workspace}) == 0
        # Their own account is not "awaiting payment" for the plan they paid for and took to the barn.
        own = (await w.me(scope="own"))["account"]
        assert own["plan_awaiting_payment"] is None and "awaiting_trial_days" not in own
        # A plan of their own, bought now, is billed to that emptied account: no second trial.
        _reads_back_as_paid(w, sub_id)
        again = await _press(w, "trainer_no_lesson")
        assert again.status_code == 200, again.text
        assert again.json()["trial_days"] is None and _trial(w.stripe.sessions[-1]) is None
        assert w.stripe.sessions[-1]["metadata"]["barn_id"] == w.workspace
    _scenario(check, monkeypatch)


def test_an_account_that_never_had_a_plan_gets_the_trial_and_the_page_is_told_the_same(monkeypatch):
    async def check(w):
        own = (await w.me(scope="own"))["account"]
        assert (own["plan_awaiting_payment"], own["awaiting_trial_days"]) == ("trainer_lesson_15", S.TRIAL_DAYS)
        first = await _press(w, "trainer_lesson_15")
        assert first.status_code == 200 and first.json()["trial_days"] == S.TRIAL_DAYS, first.text
        assert _trial(w.stripe.sessions[-1]) == S.TRIAL_DAYS
    _scenario(check, monkeypatch, person=_signed_up(uid="u_new_trainer", role="trainer", plan="trainer_lesson_15"))


def test_a_barn_is_judged_on_its_own_history_whoever_buys_for_it(monkeypatch):
    """The barn is the customer. A manager who once took a trial to a barn they created, and now manages another
    barn that has never had a plan, buys that barn its first plan with the trial."""
    async def check(w):
        _, sub_id = await w.buy("starter_barn")
        await w.create_barn("First Barn")
        _reads_back_as_paid(w, sub_id)
        other = "barn_never_subscribed"
        await w.db.barns.insert_one({"id": other, "name": "Second Barn"})
        await w.db.users.update_one({"id": w.person["id"]}, {"$set": {"barn_id": other, "role": "barn_manager",
                                                                     "workspace": "barn"}})
        bought = await _press(w, "advanced_barn")
        assert bought.status_code == 200, bought.text
        assert w.stripe.sessions[-1]["metadata"]["barn_id"] == other
        assert bought.json()["trial_days"] == S.TRIAL_DAYS and _trial(w.stripe.sessions[-1]) == S.TRIAL_DAYS
    _scenario(check, monkeypatch)


@pytest.mark.parametrize("role,tier", [("barn_owner", "starter_barn"), ("trainer", "trainer_no_lesson"),
                                       ("horse_owner", "individual_owner")])
def test_a_trial_checkout_always_asks_for_a_card(monkeypatch, role, tier):
    """21p: the card is collected and checked by Stripe at the start of the trial. A subscription Checkout does that
    unless it is told the payment method is optional, so it is never told so, and it takes cards only."""
    async def check(w):
        pressed = await _press(w, tier)
        assert pressed.status_code == 200, pressed.text
        params = w.stripe.sessions[-1]
        assert params["mode"] == "subscription" and params["payment_method_types"] == ["card"]
        assert _trial(params) == S.TRIAL_DAYS
        assert "payment_method_collection" not in params
        assert "trial_settings" not in (params.get("subscription_data") or {})
    _scenario(check, monkeypatch, person=_signed_up(uid=f"u_card_{role}", role=role, plan=tier))


# --- the barn's creator can always buy the barn its plan (lead, 15 Nov 2026) --------------------------------------
# The barn rule (core/paywall_gate.py) refuses a never-paid barn's creator whatever their role there now, so that
# demotion cannot free the barn. A person refused must be able to pay: checkout sold a barn plan only to the barn's
# management, so a creator demoted to staff with no manager left was refused for good.

def test_a_creator_demoted_to_staff_with_no_manager_left_buys_the_barn_its_plan_and_is_let_back_in(monkeypatch):
    monkeypatch.delenv(paywall_gate.DISABLE_ENV, raising=False)
    monkeypatch.setenv(paywall_gate.ROLES_ENV, "barn_owner,trainer")

    async def check(w):
        params, sub_id = await w.buy("starter_barn")
        barn_id = await w.create_barn()
        # The trial is cancelled before its first charge, and they are staff in the barn now; nobody manages it.
        await w.subscription_event("customer.subscription.deleted", params, sub_id, "canceled")
        await w.db.users.update_one({"id": w.person["id"]}, {"$set": {"role": "groom"}})
        person = await w.user()
        assert (person["role"], person["barn_id"]) == ("groom", barn_id)
        assert await paywall_gate.barn_payment_required(w.db, person) is True
        # The Subscription page's read: the barn's account, as its manager would see it, with no plan.
        mine = await w.me()
        assert (mine["barn_id"], mine["subscription"], mine["account"]) == (barn_id, None, {"scope": "barn"})
        assert mine["plan_in_force_tiers"] == []                 # judged for the barn they will buy for: nothing refused
        # The barn's Stripe portal (its card, its invoices) stays its management's: they are refused it.
        portal = await w.c.post("/api/subscriptions/customer-portal", json=ORIGIN)
        assert portal.status_code == 403, portal.text
        # A plan of another family is not sold to them as the barn's.
        own = await _press(w, "individual_owner")
        assert own.status_code == 403, own.text
        # They buy the barn its plan through the real checkout, and the webhook files it on the barn.
        _reads_back_as_paid(w, sub_id)
        pressed = await _press(w, "advanced_barn")
        assert pressed.status_code == 200, pressed.text
        session = w.stripe.sessions[-1]
        assert session["metadata"]["barn_id"] == barn_id
        await w.checkout_completed(session, "sub_bought_as_staff")
        stored = await w.db.subscriptions.find_one({"stripe_subscription_id": "sub_bought_as_staff"}, {"_id": 0})
        assert (stored["barn_id"], stored["plan_tier_code"], stored["owner_user_id"]) == (barn_id, "advanced_barn", w.person["id"])
        assert (await w.db.barns.find_one({"id": barn_id}))["subscription_id"] == "sub_bought_as_staff"
        assert await paywall_gate.barn_payment_required(w.db, await w.user()) is False
        # Paid, they are read as the staff member they are: their own account, not the barn's billing.
        assert (await w.me())["account"]["scope"] == "own"
    _scenario(check, monkeypatch)


def test_only_the_creator_and_only_while_the_rule_is_on(monkeypatch):
    monkeypatch.delenv(paywall_gate.DISABLE_ENV, raising=False)
    monkeypatch.setenv(paywall_gate.ROLES_ENV, "barn_owner")

    async def check(w):
        params, sub_id = await w.buy("starter_barn")
        barn_id = await w.create_barn()
        await w.subscription_event("customer.subscription.deleted", params, sub_id, "canceled")
        await w.db.users.update_one({"id": w.person["id"]}, {"$set": {"role": "groom"}})
        creator = await w.user()
        assert await billing_workspace.may_bill_barn(w.db, creator, barn_id) is True
        # Another staff member of the same barn, who did not create it: not the barn's buyer.
        other = {"id": "u_other_groom", "role": "groom", "barn_id": barn_id, "minor_status": "adult"}
        await w.db.users.insert_one(dict(other))
        assert await billing_workspace.may_bill_barn(w.db, other, barn_id) is False
        assert await S._as_the_barns_buyer(w.db, other) == other
        # The creator, for a barn that is not theirs.
        await w.db.barns.insert_one({"id": "barn_elsewhere", "name": "Elsewhere", "source": "self_serve_signup",
                                     "created_by": "u_someone_else"})
        assert await billing_workspace.may_bill_barn(w.db, {**creator, "barn_id": "barn_elsewhere"}, "barn_elsewhere") is False
        # With the setting empty nothing is sold that was not sold before: staff reach no Checkout for a barn.
        monkeypatch.delenv(paywall_gate.ROLES_ENV)
        assert await S._as_the_barns_buyer(w.db, creator) == creator
        refused = await _press(w, "advanced_barn")
        assert refused.status_code == 403, refused.text
        assert (await w.me())["account"]["scope"] == "own"
    _scenario(check, monkeypatch)


def test_a_plan_the_creator_bought_is_filed_on_the_barn_even_if_the_setting_is_off_when_its_event_arrives(monkeypatch):
    """A Checkout stays open for up to a day, and the emergency switch may be thrown meanwhile. Where the plan is
    filed must not depend on the setting at that moment: filed on the creator's own account, the barn would have no
    plan and they could not manage it online (independent review, 15 Nov 2026)."""
    monkeypatch.delenv(paywall_gate.DISABLE_ENV, raising=False)
    monkeypatch.setenv(paywall_gate.ROLES_ENV, "barn_owner")

    async def check(w):
        params, sub_id = await w.buy("starter_barn")
        barn_id = await w.create_barn()
        await w.subscription_event("customer.subscription.deleted", params, sub_id, "canceled")
        await w.db.users.update_one({"id": w.person["id"]}, {"$set": {"role": "groom"}})
        _reads_back_as_paid(w, sub_id)
        pressed = await _press(w, "starter_barn")
        assert pressed.status_code == 200, pressed.text
        session = w.stripe.sessions[-1]
        monkeypatch.setenv(paywall_gate.DISABLE_ENV, "1")              # the emergency switch, before the event arrives
        await w.checkout_completed(session, "sub_after_the_switch")
        stored = await w.db.subscriptions.find_one({"stripe_subscription_id": "sub_after_the_switch"}, {"_id": 0})
        assert stored["barn_id"] == barn_id
        assert (await w.db.barns.find_one({"id": barn_id}))["subscription_id"] == "sub_after_the_switch"
        assert await w.db.subscriptions.count_documents({"barn_id": w.workspace}) == 0
    _scenario(check, monkeypatch)
