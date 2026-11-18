"""An account is pointed back at its plan when the plan it let go is paid again (lead's ruling, 17 Nov 2026).

When a Stripe plan goes unpaid the webhook lets the account go: its pointer is cleared, its stored limits become the
free ones, and the plan is remembered as the last one the account let go. Stripe makes an unpaid subscription active
again when its open invoice is paid, and nothing pointed the account back: the update handler, the paid invoice and
the dunning recovery write no pointer. The customer was paying for a plan that ``GET /subscriptions/me`` did not
show (it follows the pointer), with no way to manage it, and the rule that refuses a second plan from another source
(it reads the pointed plan) did not see it.

Now the plan's own update points the account back, with its limits, when the plan is in force after the event and
the account has no pointer and last let go THIS plan. Nothing else is touched: a plan that took the pointer
meanwhile stays, a plan that ended is not revived, and an account that never let this plan go is not pointed.

The real app over a real MongoDB; Stripe is test_checkout_after_deletion's fake.
"""
from __future__ import annotations

import uuid

import pytest

from core.auth import create_token, hash_pwd
from core.billing_workspace import personal_workspace_id
from test_barn_plan_buyer_deleted import (WEBHOOK, _barn, _me, _member, _paid_checkout, _plan, _stored_barn_plan, _sub,
                                          _subscription_event)
from test_checkout_after_deletion import stripe  # noqa: F401  (the fixture)

UPDATED = "customer.subscription.updated"


def _bought(client, db, stripe):  # noqa: F811
    """A barn whose living manager bought it a plan: pointed at, with the plan's limits (10 horses)."""
    _plan(db)
    barn_id = _barn(db)
    buyer, headers = _member(db, barn_id, "barn_manager")
    sid = _sub(stripe)
    assert client.post(WEBHOOK, json=_paid_checkout(buyer, barn_id, sid)).status_code == 200
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 10})
    return barn_id, buyer, headers, sid


def _goes(client, buyer, barn_id, sid, status):
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status=status, created_ago=86400)
    assert client.post(WEBHOOK, json=event).status_code == 200


@pytest.mark.parametrize("back_as", ["active", "trialing", "past_due"])
def test_a_plan_that_went_unpaid_and_is_paid_again_is_the_accounts_plan_again(
        client, isolated_app_database, stripe, back_as):  # noqa: F811
    """Unpaid: the account is let go. In force again (active; or on trial or past due, which are in force too): it
    is pointed back, with the plan's limits, and the billing read shows the plan again. Before this the pointer
    stayed empty for good."""
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    _goes(client, buyer, barn_id, sid, "unpaid")
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["last_inactive_subscription_id"]) == (None, sid)
    assert barn["subscription_entitlements"] != {"horses": 10}                 # let go: the free limits
    assert _me(client, headers)["subscription"] is None
    _goes(client, buyer, barn_id, sid, back_as)
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 10})
    assert "last_inactive_subscription_id" not in barn                         # it is held again, not let go
    shown = _me(client, headers)["subscription"]
    assert (shown["status"], shown["plan_tier_code"]) == (back_as, "starter_barn")


def test_a_plan_that_took_the_pointer_meanwhile_is_not_displaced(client, isolated_app_database, stripe):  # noqa: F811
    """While the first plan was unpaid the barn got another plan. The first one being paid again does not take the
    barn back from it: the pointer is written only where it is still empty and this plan was the last let go."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    _goes(client, buyer, barn_id, sid, "unpaid")
    other, _ = _member(db, barn_id, "barn_manager")
    theirs = _stored_barn_plan(db, barn_id, other)                           # points the barn at it
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_entitlements": {"horses": 25}}})
    _goes(client, buyer, barn_id, sid, "active")
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (theirs, {"horses": 25})
    assert barn["last_inactive_subscription_id"] == sid


@pytest.mark.parametrize("ended_as", ["canceled", "incomplete_expired"])
@pytest.mark.parametrize("late_events", [1, 2])
def test_a_plan_that_ended_is_not_revived_by_later_events(client, isolated_app_database, stripe, ended_as, late_events):  # noqa: F811
    """An ended plan (cancelled, or expired unpaid) cannot become active again at Stripe, so an "active" event for
    it is an old one arriving late. It changes nothing: the row stays ended and the account, which let that plan go
    when it ended, is not pointed back at it. Not at the first such event, and not at a second: the first one used
    to rewrite the row as active (for a buyer whose account is not deleted), so by the second the plan no longer
    read as ended (independent money review)."""
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    if ended_as == "canceled":
        ended = _subscription_event("customer.subscription.deleted", buyer, barn_id, sid, status="canceled")
        assert client.post(WEBHOOK, json=ended).status_code == 200
    else:
        _goes(client, buyer, barn_id, sid, ended_as)
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["last_inactive_subscription_id"]) == (None, sid)
    for _ in range(late_events):
        _goes(client, buyer, barn_id, sid, "active")                         # a stale event
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["status"] == ended_as
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["last_inactive_subscription_id"]) == (None, sid)
    assert _me(client, headers)["subscription"] is None


@pytest.mark.parametrize("left", ["no plan is remembered as let go", "another plan was the last let go"])
def test_an_account_that_did_not_let_this_plan_go_is_not_pointed_at_it(client, isolated_app_database, stripe, left):  # noqa: F811
    """The pointer comes back only to the account that let THIS plan go. An account with no pointer for another
    reason (a plan moved away, a row filed on it by an older write) is left as it is."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    change = {"$set": {"subscription_id": None}}
    if left == "another plan was the last let go":
        change["$set"]["last_inactive_subscription_id"] = f"sub_{uuid.uuid4().hex[:10]}"
    db.barns.update_one({"id": barn_id}, change)
    _goes(client, buyer, barn_id, sid, "active")
    assert db.barns.find_one({"id": barn_id})["subscription_id"] is None


@pytest.mark.parametrize("still", ["unpaid", "paused", "incomplete"])
def test_a_plan_that_is_not_in_force_is_not_pointed_at(client, isolated_app_database, stripe, still):  # noqa: F811
    """Only a plan in force comes back: another event for a plan that is still unpaid, or paused, or awaiting
    payment, changes nothing. The end state alone would not show it: the helper reads the plan again after
    pointing and lets the account go if it is not in force, and an unpaid event lets the account go itself. So
    for a paused plan and one awaiting payment the account's record must not have been written at all: no moment
    pointed at a plan that is not in force, and no reset of its stored limits."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    _goes(client, buyer, barn_id, sid, "unpaid")
    let_go_at = db.barns.find_one({"id": barn_id})["subscription_updated_at"]
    _goes(client, buyer, barn_id, sid, still)
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["last_inactive_subscription_id"]) == (None, sid)
    if still != "unpaid":
        assert barn["subscription_updated_at"] == let_go_at


def test_an_account_left_without_its_pointer_before_this_fix_is_put_right_at_the_plans_next_update(
        client, isolated_app_database, stripe):  # noqa: F811
    """An account whose plan was paid again BEFORE this change is in that state today: the plan in force, no
    pointer, the plan remembered as let go. Its next update (each renewal sends one) puts it right."""
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": None, "last_inactive_subscription_id": sid,
                                                   "subscription_entitlements": {"horses": 1}}})
    assert _me(client, headers)["subscription"] is None
    _goes(client, buyer, barn_id, sid, "active")                             # a renewal: active before, active after
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, {"horses": 10})
    assert _me(client, headers)["subscription"]["status"] == "active"



def test_a_persons_own_plan_on_a_facility_never_takes_the_facilitys_pointer(client, isolated_app_database, stripe):  # noqa: F811
    """Independent money review. The let-go records a plan as "the last this account let go" even when the account
    was not pointing at it: a person's own plan filed on a facility from before personal plans were filed on a
    person's own account, where the facility's own plan has ended (its pointer is empty). That record alone must
    not give the facility to a person's plan when it is paid again: only a barn plan is a facility's (the rule the Checkout replay, the
    first subscription event and the kept-plan code all keep)."""
    db = isolated_app_database
    _plan(db)
    facility = _barn(db)
    db.barns.update_one({"id": facility}, {"$set": {"subscription_id": None}})          # its own plan ended earlier
    buyer, _ = _member(db, facility, "rider")
    own = _sub(stripe)
    db.subscriptions.insert_one({"id": own, "stripe_subscription_id": own, "barn_id": facility, "owner_user_id": buyer,
                                 "status": "active", "billing_provider": "stripe", "plan_tier_code": "individual_owner",
                                 "stripe_customer_id": "cus_barn", "stripe_price_id": "price_owner",
                                 "entitlements_snapshot": {"horses": 2}})

    def goes(status):
        event = _subscription_event(UPDATED, buyer, facility, own, status=status, created_ago=86400, tier="individual_owner")
        event["data"]["object"]["items"]["data"][0]["price"]["id"] = "price_owner"      # its own price: no change of plan
        assert client.post(WEBHOOK, json=event).status_code == 200
    goes("unpaid")
    assert db.barns.find_one({"id": facility})["last_inactive_subscription_id"] == own   # recorded, though never pointed at
    goes("active")
    barn = db.barns.find_one({"id": facility})
    assert barn.get("subscription_id") is None and barn.get("subscription_entitlements") != {"horses": 2}


def test_a_persons_own_plan_on_their_own_account_is_theirs_again_when_paid(client, isolated_app_database, stripe):  # noqa: F811
    """The same rule from the other side: on a person's own account their own plan (not a barn plan) is the
    account's plan, and it comes back when it is paid again."""
    db = isolated_app_database
    _plan(db)
    uid = f"u_{uuid.uuid4().hex[:10]}"
    account = personal_workspace_id({"id": uid})
    db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": "Horse Owner", "role": "horse_owner",
                         "barn_id": account, "workspace": "private", "minor_status": "adult",
                         "password_hash": hash_pwd("securepass1")})
    headers = {"Authorization": f"Bearer {create_token(uid, 'horse_owner', account)}"}
    own = _sub(stripe)
    # A person's own account row, known as one by its id alone (rows like this exist: core/comped_plans.py).
    db.barns.insert_one({"id": account, "stripe_customer_id": "cus_barn",
                         "subscription_id": own, "subscription_entitlements": {"horses": 2}})
    db.subscriptions.insert_one({"id": own, "stripe_subscription_id": own, "barn_id": account, "owner_user_id": uid,
                                 "status": "active", "billing_provider": "stripe", "plan_tier_code": "individual_owner",
                                 "stripe_customer_id": "cus_barn", "stripe_price_id": "price_owner",
                                 "entitlements_snapshot": {"horses": 2}})

    def goes(status):
        event = _subscription_event(UPDATED, uid, account, own, status=status, created_ago=86400, tier="individual_owner")
        event["data"]["object"]["items"]["data"][0]["price"]["id"] = "price_owner"
        assert client.post(WEBHOOK, json=event).status_code == 200
    goes("unpaid")
    assert db.barns.find_one({"id": account})["subscription_id"] is None
    goes("active")
    barn = db.barns.find_one({"id": account})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (own, {"horses": 2})
    assert _me(client, headers, scope="own")["subscription"]["status"] == "active"


@pytest.mark.parametrize("price, limits_after", [("price_made_by_hand", {"horses": 1}), ("price_starter", {"horses": 10})])
def test_a_plan_with_no_limits_stored_comes_back_and_leaves_the_accounts_limits(
        client, isolated_app_database, stripe, price, limits_after):  # noqa: F811
    """Every row the handlers write carries its limits. One that does not (an older shape) still comes back. Where
    its price is one the catalog does not know, it has no limits to give and the account's stored limits are left
    as they are. Where the catalog knows the price, the row is first given that plan's limits (the price step's
    repair, the lead's ruling of 18 Nov 2026), and the account comes back with those."""
    db = isolated_app_database
    _plan(db)
    barn_id = _barn(db)
    buyer, _ = _member(db, barn_id, "barn_manager")
    sid = _stored_barn_plan(db, barn_id, buyer, stripe_price_id=price)                  # no entitlements_snapshot
    stripe.subs[sid] = {"id": sid, "customer": "cus_barn", "status": "active",
                        "items": {"data": [{"price": {"id": price, "unit_amount": 6999}}]}}
    db.barns.update_one({"id": barn_id}, {"$set": {"subscription_id": None, "last_inactive_subscription_id": sid,
                                                   "subscription_entitlements": {"horses": 1}}})
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
    event["data"]["object"]["items"]["data"][0]["price"]["id"] = price
    assert client.post(WEBHOOK, json=event).status_code == 200
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["subscription_entitlements"]) == (sid, limits_after)


def test_an_event_that_reports_the_end_again_is_still_processed(client, isolated_app_database, stripe):  # noqa: F811
    """Only an event that is NOT an end is left unprocessed for an ended plan. A plan stored as expired that Stripe
    then reports as cancelled is stored as cancelled, as before."""
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    _goes(client, buyer, barn_id, sid, "incomplete_expired")
    _goes(client, buyer, barn_id, sid, "canceled")
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["status"] == "canceled"


def test_a_plan_that_ends_while_it_is_being_pointed_back_is_let_go_again(client, isolated_app_database, stripe, monkeypatch):  # noqa: F811
    """CodeRabbit on #1566. Events for one plan are not processed one at a time. The plan's end can land after the
    helper has read the plan as in force and before it writes the pointer: the account was then pointed at an ended
    plan, with its limits, and no later event would put that right. The helper reads the plan again after its
    write and lets the account go again if the plan is no longer in force."""
    from routes import subscriptions_webhook_handlers as handlers
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    _goes(client, buyer, barn_id, sid, "unpaid")
    real = handlers.normalize_plan_code
    ended = []

    def ends_meanwhile(code):
        """The helper asks the plan's kind after reading its status and before its write: the end lands here."""
        import inspect
        if not ended and any(frame.function == "_point_back_at_recovered_plan" for frame in inspect.stack()):
            ended.append(1)
            db.subscriptions.update_one({"stripe_subscription_id": sid}, {"$set": {"status": "canceled"}})
        return real(code)
    monkeypatch.setattr(handlers, "normalize_plan_code", ends_meanwhile)
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
    assert client.post(WEBHOOK, json=event).status_code == 200
    assert ended == [1]                                                       # the end did land inside the helper
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn["last_inactive_subscription_id"]) == (None, sid)
    assert barn["subscription_entitlements"] != {"horses": 10}
    assert _me(client, headers)["subscription"] is None


def test_a_plan_that_ends_just_before_its_update_is_stored_stays_ended(client, isolated_app_database, stripe, monkeypatch):  # noqa: F811
    """Independent money review. The update handler reads the plan, decides it has not ended, and then stores the
    event's state. The plan's end can land between that read and that write: the write then put "active" over
    "canceled", and the account was pointed back at a plan Stripe had ended. The write for an event that is not an
    end is made only while the plan is still not ended."""
    from routes import subscriptions_webhook_handlers as handlers
    db = isolated_app_database
    barn_id, buyer, headers, sid = _bought(client, db, stripe)
    _goes(client, buyer, barn_id, sid, "unpaid")
    real = handlers._deleted_owner
    ended = []

    async def ends_meanwhile(*args, **kwargs):
        """The handler asks whether the buyer's account is deleted after reading the plan and before storing the
        event: the end lands here (the account was already let go when the plan went unpaid)."""
        if not ended:
            ended.append(1)
            db.subscriptions.update_one({"stripe_subscription_id": sid}, {"$set": {"status": "canceled"}})
        return await real(*args, **kwargs)
    monkeypatch.setattr(handlers, "_deleted_owner", ends_meanwhile)
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
    assert client.post(WEBHOOK, json=event).status_code == 200
    assert ended == [1]
    assert db.subscriptions.find_one({"stripe_subscription_id": sid})["status"] == "canceled"
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn.get("last_inactive_subscription_id")) == (None, sid)
    assert _me(client, headers)["subscription"] is None


def test_a_plan_that_ends_just_before_its_update_is_stored_takes_no_new_price(client, isolated_app_database, stripe, monkeypatch):  # noqa: F811
    """The same ordering, with a late event that also carries another price. The event is left there: the steps
    after the write are not run for a plan that has ended. Without that the price step gave the ended plan the new
    tier and, because the account last let THIS plan go, wrote that tier's paid limits onto the account."""
    from routes import subscriptions_webhook_handlers as handlers
    db = isolated_app_database
    barn_id, buyer, _headers, sid = _bought(client, db, stripe)
    db.plans.update_one({"tier_code": "advanced_barn"},
                        {"$set": {"tier_code": "advanced_barn", "active": True, "stripe_price_id_monthly": "price_switched",
                                  "feature_limits": {"horses": 25}}}, upsert=True)
    _goes(client, buyer, barn_id, sid, "unpaid")
    free = db.barns.find_one({"id": barn_id})["subscription_entitlements"]
    assert free not in ({"horses": 10}, {"horses": 25})
    real = handlers._deleted_owner
    ended = []

    async def ends_meanwhile(*args, **kwargs):
        if not ended:
            ended.append(1)
            db.subscriptions.update_one({"stripe_subscription_id": sid}, {"$set": {"status": "canceled"}})
        return await real(*args, **kwargs)
    monkeypatch.setattr(handlers, "_deleted_owner", ends_meanwhile)
    event = _subscription_event(UPDATED, buyer, barn_id, sid, status="active", created_ago=86400)
    event["data"]["object"]["items"]["data"][0]["price"]["id"] = "price_switched"
    assert client.post(WEBHOOK, json=event).status_code == 200
    assert ended == [1]
    row = db.subscriptions.find_one({"stripe_subscription_id": sid})
    assert (row["status"], row["plan_tier_code"], row["entitlements_snapshot"]) == ("canceled", "starter_barn", {"horses": 10})
    assert row["stripe_price_id"] == "price_starter"
    barn = db.barns.find_one({"id": barn_id})
    assert (barn["subscription_id"], barn.get("last_inactive_subscription_id")) == (None, sid)
    assert barn["subscription_entitlements"] == free
