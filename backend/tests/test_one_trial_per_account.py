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

from core import paywall_gate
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


# --- a manager the barn rule refuses can pay, and only for the barn (independent review, 15 Nov 2026) --------------
# The barn rule (core/paywall_gate.py) refuses the management of a barn made by sign-up that has never paid. A
# person refused must be able to pay, and must not be sold something that leaves them refused.

# "keep using": said to a manager of a barn that exists. "start using" stays for an account with no barn yet.
BARN_PLAN_REQUIRED = {"code": "plan_required", "message": "Choose a barn plan to keep using EquineSync."}


def test_a_manager_the_barn_rule_refuses_buys_the_barn_its_plan_and_is_sold_no_plan_that_would_not_open_it(monkeypatch):
    monkeypatch.delenv(paywall_gate.DISABLE_ENV, raising=False)
    monkeypatch.setenv(paywall_gate.ROLES_ENV, "barn_owner,trainer")

    async def check(w):
        params, sub_id = await w.buy("starter_barn")
        barn_id = await w.create_barn()
        # The trial is cancelled before its first charge: the barn has never paid, and its creator manages it.
        await w.subscription_event("customer.subscription.deleted", params, sub_id, "canceled")
        person = await w.user()
        assert (person["role"], person["barn_id"]) == ("barn_manager", barn_id)
        assert await paywall_gate.barn_payment_required(w.db, person) is True
        _reads_back_as_paid(w, sub_id)
        # A plan of their own (the role table sells a manager these) would be filed on their own account and charged,
        # and the barn would still be refused: not sold while the rule refuses them. No Checkout is opened.
        opened = len(w.stripe.sessions)
        for tier in ("individual_owner", "trainer_no_lesson", "service_provider_premium"):
            own = await _press(w, tier)
            assert own.status_code == 422, (tier, own.text)
            assert own.json()["detail"] == BARN_PLAN_REQUIRED
        assert len(w.stripe.sessions) == opened
        # The barn's plan, through the real checkout; the webhook files it on the barn; and they are let back in.
        pressed = await _press(w, "advanced_barn")
        assert pressed.status_code == 200, pressed.text
        session = w.stripe.sessions[-1]
        assert session["metadata"]["barn_id"] == barn_id
        await w.checkout_completed(session, "sub_bought_while_refused")
        stored = await w.db.subscriptions.find_one({"stripe_subscription_id": "sub_bought_while_refused"}, {"_id": 0})
        assert (stored["barn_id"], stored["plan_tier_code"]) == (barn_id, "advanced_barn")
        assert (await w.db.barns.find_one({"id": barn_id}))["subscription_id"] == "sub_bought_while_refused"
        assert await paywall_gate.barn_payment_required(w.db, await w.user()) is False
        # The barn has a plan: a plan of their own is sold to them again, on their own account, as it always was.
        assert await paywall_gate.barn_checkout_refuses_tier(w.db, await w.user(), "individual_owner") is False
    _scenario(check, monkeypatch)


def test_with_the_setting_empty_a_manager_of_a_barn_that_never_paid_is_sold_a_plan_of_their_own_as_before(monkeypatch):
    monkeypatch.delenv(paywall_gate.DISABLE_ENV, raising=False)
    monkeypatch.delenv(paywall_gate.ROLES_ENV, raising=False)

    async def check(w):
        params, sub_id = await w.buy("starter_barn")
        await w.create_barn()
        await w.subscription_event("customer.subscription.deleted", params, sub_id, "canceled")
        _reads_back_as_paid(w, sub_id)
        own = await _press(w, "trainer_no_lesson")
        assert own.status_code == 200, own.text
        assert w.stripe.sessions[-1]["metadata"]["barn_id"] == w.workspace          # their own account, not the barn
    _scenario(check, monkeypatch)
