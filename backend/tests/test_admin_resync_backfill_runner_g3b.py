"""G3b: the payout backfill and the two resyncs from Stripe, under the durable action runner, on a real MongoDB.

These write several records and can cancel a deleted owner's plan at Stripe, so no one record proves them. What must
hold: each runs once per key; its answer, the first one included, comes from the result saved on the action; a refusal
before it began frees the key; and once it has begun, anything that stops it leaves the key held, never run again.
"""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect

from core import admin_action_claims as claims
from core import comped_plans
from core import provider_payouts
from routes import subscriptions_webhook_handlers as handlers
from test_admin_audit_p01e2 import _super_admin
from test_barn_plan_buyer_deleted import WEBHOOK, _barn, _delete, _member, _paid_checkout, _plan, _sub
from test_checkout_after_deletion import stripe  # noqa: F401  (the fixture)

RESYNC = "/api/admin/billing/resync"
BACKFILL = "/api/admin/billing/payouts/backfill"


@pytest.fixture
def admin(client, isolated_app_database):
    db = isolated_app_database
    uid, _barn_id, headers = _super_admin(db)
    return SimpleNamespace(client=client, db=db, uid=uid, headers=headers)


def _key(name):
    return f"g3b-{name}-{uuid.uuid4().hex[:12]}"


def _post(admin, url, key, body=None):
    return admin.client.post(url, json=body or {}, headers={**admin.headers, **({claims.HEADER: key} if key else {})})


def _claim(admin):
    [claim] = admin.db[claims.COLLECTION].find({})
    return claim


def _outcomes(admin):
    """(phase, outcome) of every audit row the one action left, sorted by phase."""
    rows = admin.db.audit_log.find({"metadata.action_id": _claim(admin)["action_id"]})
    return sorted((row["metadata"]["phase"], row.get("outcome")) for row in rows)


def _assert_held(admin, first, again, reason=None):
    """The first answer says the outcome is unknown, and why when that is known; the same key is refused without
    running anything."""
    assert first.status_code == 503 and first.json()["detail"]["code"] == "admin_action_uncertain", first.text
    said = first.json()["detail"]
    for advice in ("Repeat it with the same Idempotency-Key", "send a new key"):
        assert advice in said["message"], said
    assert (reason or "") in said.get("reason", ""), said
    assert bool(reason) is ("reason" in said), said
    assert again.status_code == 409 and again.json()["detail"]["code"] == "admin_action_unresolved", again.text
    claim = _claim(admin)
    assert claim["effect_started_at"] and claim["state"] == claims.UNCERTAIN and claim.get("result") is None
    assert admin.db.billing_actions.count_documents({}) == 0


def _assert_freed(admin, refused, status):
    """Nothing was done: the refusal is the route's own, and the same key may be used again."""
    assert refused.status_code == status, refused.text
    claim = _claim(admin)
    assert (claim["state"], claim["unresolved"], claim["lease"]) == (claims.OPEN, None, None), claim
    assert admin.db.billing_actions.count_documents({}) == 0


def _failing_once(monkeypatch, collection, method, match, *, after=False):
    """The first matching store call raises: before it reaches the store, or (``after``) with only its reply lost."""
    original, used = getattr(AsyncIOMotorCollection, method), []

    async def patched(self, *args, **kwargs):
        if self.name == collection and not used and match(*args):
            used.append(True)
            if after:
                await original(self, *args, **kwargs)
            raise AutoReconnect("synthetic: connection lost")
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(AsyncIOMotorCollection, method, patched)
    return used


def _saves_result(query, update, *rest):
    return "result" in (update.get("$set") or {})


# ---------------------------------------------------------------------------
# The two resyncs of a subscription

@pytest.fixture
def plan(admin, stripe):  # noqa: F811
    """A living manager's barn plan, stored here as past due; Stripe says it is active."""
    _plan(admin.db)
    barn_id = _barn(admin.db)
    buyer, _ = _member(admin.db, barn_id, "barn_manager")
    sid = _sub(stripe)
    admin.db.subscriptions.insert_one({
        "id": sid, "stripe_subscription_id": sid, "barn_id": barn_id, "owner_user_id": buyer, "status": "past_due",
        "plan_tier_code": "starter_barn", "billing_provider": "stripe", "stripe_customer_id": "cus_barn"})
    return SimpleNamespace(sid=sid, barn_id=barn_id, stripe=stripe)


ROUTES = {"own": (lambda sid: f"/api/admin/billing/subscriptions/{sid}/resync", lambda sid: {}, "subscription"),
          "generic": (lambda sid: RESYNC, lambda sid: {"kind": "subscription", "stripe_id": sid}, "object")}


@pytest.fixture(params=list(ROUTES))
def resync(request, admin):
    url, body, field = ROUTES[request.param]
    return SimpleNamespace(field=field, send=lambda sid, key: _post(admin, url(sid), key, body(sid)))


def _status(admin, sid):
    return admin.db.subscriptions.find_one({"stripe_subscription_id": sid})["status"]


def test_a_resync_without_a_key_reads_and_writes_nothing(admin, plan, resync):
    r = resync.send(plan.sid, None)
    assert r.status_code == 428 and r.json()["detail"]["code"] == "admin_action_key_required", r.text
    assert plan.stripe.retrieves == [] and _status(admin, plan.sid) == "past_due"


def test_a_resync_runs_once_and_answers_the_same_again(admin, plan, resync):
    key = _key("once")
    first = resync.send(plan.sid, key)
    assert first.status_code == 200 and first.json()[resync.field]["status"] == "active", first.text
    assert _status(admin, plan.sid) == "active" and plan.stripe.retrieves == [plan.sid]
    plan.stripe.subs[plan.sid]["status"] = "past_due"  # Stripe moves on; the same key must not read it
    again = resync.send(plan.sid, key)
    assert again.status_code == 200 and again.json()["replayed"] is True, again.text
    for part in (resync.field, "action"):
        assert again.json()[part] == first.json()[part], part
    assert plan.stripe.retrieves == [plan.sid] and _status(admin, plan.sid) == "active"
    [entry] = admin.db.billing_actions.find({}, {"_id": 0})
    assert entry == first.json()["action"] and (entry["action"], entry["subscription_id"], entry["performed_by"]) == (
        "resync", plan.sid, admin.uid)
    assert _claim(admin)["result"] == first.json()[resync.field]
    assert _outcomes(admin) == [("intent", "intent"), ("outcome", "success")]
    later = resync.send(plan.sid, _key("later"))  # a new key is a new resync
    assert later.status_code == 200 and later.json()[resync.field]["status"] == "past_due", later.text


def test_a_key_used_on_one_resync_route_is_refused_on_the_other(admin, plan):
    key = _key("routes")
    (own, own_body, _), (generic, generic_body, _) = ROUTES["own"], ROUTES["generic"]
    assert _post(admin, own(plan.sid), key, own_body(plan.sid)).status_code == 200
    r = _post(admin, generic(plan.sid), key, generic_body(plan.sid))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "admin_action_mismatch", r.text
    assert plan.stripe.retrieves == [plan.sid] and admin.db.billing_actions.count_documents({}) == 1


def test_a_subscription_stripe_does_not_have_frees_the_key(admin, plan, resync, monkeypatch):
    key, held = _key("missing"), plan.stripe.subs[plan.sid]
    monkeypatch.setattr(handlers, "_retrieve_stripe_subscription", lambda sid: None)
    _assert_freed(admin, resync.send(plan.sid, key), 404)
    monkeypatch.setattr(handlers, "_retrieve_stripe_subscription", lambda sid: held)
    assert resync.send(plan.sid, key).status_code == 200 and _status(admin, plan.sid) == "active"


@pytest.mark.parametrize("provider,code", [("apple", "store_managed"), (comped_plans.PROVIDER, "comped_plan")])
def test_a_plan_stripe_does_not_hold_is_refused_and_frees_the_key(admin, plan, resync, provider, code):
    admin.db.subscriptions.update_one({"stripe_subscription_id": plan.sid}, {"$set": {"billing_provider": provider}})
    r = resync.send(plan.sid, _key("provider"))
    _assert_freed(admin, r, 409)
    assert (r.json()["detail"]["code"], r.json()["detail"]["action"]) == (code, "resync"), r.text
    assert plan.stripe.retrieves == []


def test_a_store_read_that_fails_before_the_handler_frees_the_key(admin, plan, resync, monkeypatch):
    """Not a refusal, but nothing had been changed yet: the key must not be held for it."""
    real, calls, key = handlers._resolve_subscription_local, [], _key("before")

    async def first_fails(*args, **kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise AutoReconnect("synthetic: connection lost")
        return await real(*args, **kwargs)

    monkeypatch.setattr(handlers, "_resolve_subscription_local", first_fails)
    with pytest.raises(AutoReconnect):
        resync.send(plan.sid, key)
    claim = _claim(admin)
    assert (claim["state"], claim["unresolved"]) == (claims.OPEN, None), claim
    assert resync.send(plan.sid, key).status_code == 200 and _status(admin, plan.sid) == "active"


def test_a_lost_ledger_write_is_finished_from_the_saved_result(admin, plan, resync, monkeypatch):
    key = _key("ledger")
    used = _failing_once(monkeypatch, "billing_actions", "insert_one", lambda doc, *rest: True)
    first = resync.send(plan.sid, key)
    assert used and first.status_code == 503 and first.json()["detail"]["code"] == "admin_action_uncertain", first.text
    saved = _claim(admin)["result"]
    again = resync.send(plan.sid, key)
    assert again.status_code == 200 and again.json()["reconciled"] is True, again.text
    assert again.json()[resync.field] == saved and saved["status"] == "active"
    assert plan.stripe.retrieves == [plan.sid]  # finished from what was saved, not read again
    [entry] = admin.db.billing_actions.find({}, {"_id": 0})
    assert entry == again.json()["action"]


def test_a_result_that_was_not_saved_leaves_the_key_held(admin, plan, resync, monkeypatch):
    key = _key("unsaved")
    used = _failing_once(monkeypatch, claims.COLLECTION, "update_one", _saves_result)
    first = resync.send(plan.sid, key)
    assert used and first.status_code == 503, first.text  # before the second is sent: it would read the result
    _assert_held(admin, first, resync.send(plan.sid, key))
    assert plan.stripe.retrieves == [plan.sid]


def test_a_result_saved_with_its_reply_lost_is_answered_from_that_result(admin, plan, resync, monkeypatch):
    key = _key("reply")
    used = _failing_once(monkeypatch, claims.COLLECTION, "update_one", _saves_result, after=True)
    first = resync.send(plan.sid, key)
    assert used and first.status_code == 503 and first.json()["detail"]["code"] == "admin_action_uncertain", first.text
    again = resync.send(plan.sid, key)
    assert again.status_code == 200 and again.json()["reconciled"] is True, again.text
    assert again.json()[resync.field]["status"] == "active" and plan.stripe.retrieves == [plan.sid]


# ---------------------------------------------------------------------------
# A plan whose owner deleted their account: the one thing a resync does at Stripe

def _unconfirmed_cancel(admin, stripe):  # noqa: F811
    """A plan bought for a barn with no record by a manager since deleted, whose cancel Stripe did not confirm."""
    _plan(admin.db)
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    buyer, _ = _member(admin.db, barn_id, "barn_manager")
    _delete(admin.db, buyer)
    sid = _sub(stripe)
    event = _paid_checkout(buyer, barn_id, sid)
    # What Stripe's own copy carries: its start, after the deletion, and the checkout's metadata.
    stripe.subs[sid].update(created=event["created"], metadata=event["data"]["object"]["metadata"])
    stripe.cancel_outcomes = ["raise"]
    assert admin.client.post(WEBHOOK, json=event).status_code == 502
    assert admin.db.subscriptions.find_one({"stripe_subscription_id": sid})["owner_deleted_cancel_failed_at"]
    assert len(stripe.cancels) == 1
    return sid, barn_id


def test_a_resync_ends_a_deleted_owners_plan_once(admin, resync, stripe):  # noqa: F811
    sid, _ = _unconfirmed_cancel(admin, stripe)
    key = _key("ends")
    first, again = resync.send(sid, key), resync.send(sid, key)
    assert first.status_code == 200 and first.json()[resync.field]["status"] == "canceled", first.text
    assert again.status_code == 200 and again.json()[resync.field] == first.json()[resync.field]
    assert len(stripe.cancels) == 2 and stripe.subs[sid]["status"] == "canceled"


def test_a_cancel_the_resync_cannot_confirm_leaves_the_key_held(admin, resync, stripe):  # noqa: F811
    sid, _ = _unconfirmed_cancel(admin, stripe)
    key = _key("cancel")
    stripe.cancel_outcomes = ["raise"]
    first = resync.send(sid, key)
    _assert_held(admin, first, resync.send(sid, key), "Stripe did not confirm")
    assert len(stripe.cancels) == 2  # the webhook's and the resync's one attempt; the retry made none
    assert _outcomes(admin) == [("intent", "intent"), ("outcome", "uncertain")]


def test_stripe_unreadable_after_an_earlier_cancel_holds_the_key(admin, resync, stripe, monkeypatch):  # noqa: F811
    """The resync's own read answers; the handler's, which decides whether the barn keeps the plan, does not."""
    sid, barn_id = _unconfirmed_cancel(admin, stripe)
    admin.db.barns.update_one({"id": barn_id}, {"$set": {"name": "Late Barn", "stripe_customer_id": "cus_barn"}},
                              upsert=True)
    real, reads = handlers._retrieve_stripe_subscription, []

    def second_read_fails(wanted):
        reads.append(wanted)
        if len(reads) == 2:
            raise RuntimeError("synthetic: Stripe unreachable")
        return real(wanted)

    monkeypatch.setattr(handlers, "_retrieve_stripe_subscription", second_read_fails)
    key = _key("unreadable")
    first = resync.send(sid, key)
    _assert_held(admin, first, resync.send(sid, key), "stripe unreadable after an unconfirmed cancel")
    assert reads == [sid, sid] and len(stripe.cancels) == 1


# ---------------------------------------------------------------------------
# The generic route's other kinds

def test_a_payment_intent_that_is_not_settled_frees_the_key(admin, monkeypatch):
    intent = {"id": "pi_g3b", "customer": "cus_g3b", "status": "processing", "amount": 1499, "currency": "usd"}
    monkeypatch.setattr(handlers, "_retrieve_stripe_payment_intent", lambda pid: intent)
    key, body = _key("intent"), {"kind": "payment_intent", "stripe_id": "pi_g3b"}
    _assert_freed(admin, _post(admin, RESYNC, key, body), 409)


def test_an_invoice_that_belongs_to_no_barn_leaves_the_key_held(admin, monkeypatch):
    """The handler refused after it had begun: some of its work may be done, so this is not "nothing happened"."""
    reads = []
    monkeypatch.setattr(handlers, "_retrieve_stripe_invoice", lambda iid: reads.append(iid) or {
        "id": iid, "customer": "cus_nobody", "status": "paid", "amount_paid": 1499, "currency": "usd"})
    key, body = _key("invoice"), {"kind": "invoice", "stripe_id": "in_g3b"}
    first = _post(admin, RESYNC, key, body)
    _assert_held(admin, first, _post(admin, RESYNC, key, body), "Invoice cannot be tied to a barn")
    assert reads == ["in_g3b"]
    [outcome] = admin.db.audit_log.find({"metadata.action_id": _claim(admin)["action_id"], "metadata.phase": "outcome"})
    assert "Invoice cannot be tied to a barn" in outcome["metadata"].get("stopped_by", "")


def test_a_payment_that_is_not_a_subscriptions_says_so(admin, monkeypatch):
    monkeypatch.setattr(handlers, "_retrieve_stripe_payment_intent", lambda pid: {
        "id": pid, "status": "succeeded", "amount": 5000, "currency": "usd", "customer": None, "invoice": None,
        "transfer_data": {"destination": "acct_g3b_payee"}, "application_fee_amount": 250})
    key, body = _key("connect"), {"kind": "payment_intent", "stripe_id": "pi_g3b_connect"}
    first = _post(admin, RESYNC, key, body)
    _assert_held(admin, first, _post(admin, RESYNC, key, body), "Payment intent is not a subscription's: connect payment")


def test_an_invoices_resync_shows_in_its_subscriptions_activity(admin, plan, monkeypatch):
    monkeypatch.setattr(handlers, "_retrieve_stripe_invoice", lambda iid: {
        "id": iid, "customer": "cus_barn", "status": "paid", "amount_paid": 6999, "currency": "usd",
        "parent": {"type": "subscription_details", "subscription_details": {"subscription": plan.sid}},
        "status_transitions": {"paid_at": 1790000050}})
    r = _post(admin, RESYNC, _key("activity"), {"kind": "invoice", "stripe_id": "in_g3b_paid"})
    assert r.status_code == 200 and r.json()["action"]["subscription_id"] == plan.sid, r.text
    ref = f"as_{admin.db.subscriptions.find_one({'stripe_subscription_id': plan.sid})['_id']}"
    shown = admin.client.get(f"/api/admin/portal/subscriptions/{ref}", headers=admin.headers)
    assert shown.status_code == 200 and plan.sid not in shown.text, shown.text[:300]
    assert [(a["action"], a["resource_type"]) for a in shown.json()["recent_activity"]] == [
        ("admin.billing.resync", "invoice")]


def test_a_plan_row_without_an_id_is_not_shown_other_resyncs(admin, plan):
    """In MongoDB a null matches a missing field: an unguarded query would list every resync that names no plan."""
    admin.db.audit_log.insert_one({"id": "g3b-unrelated", "ts": "2026-12-15T00:00:00+00:00", "outcome": "success",
                                   "action": "admin.billing.resync", "resource_type": "invoice",
                                   "resource_id": "in_other", "metadata": {"kind": "invoice"}})
    admin.db.subscriptions.update_one({"stripe_subscription_id": plan.sid}, {"$unset": {"id": ""}})
    ref = f"as_{admin.db.subscriptions.find_one({'stripe_subscription_id': plan.sid})['_id']}"
    shown = admin.client.get(f"/api/admin/portal/subscriptions/{ref}", headers=admin.headers)
    assert shown.status_code == 200 and shown.json()["recent_activity"] == [], shown.text[:400]


# ---------------------------------------------------------------------------
# The payout backfill

@pytest.fixture
def payee(admin, monkeypatch):
    acct = f"acct_{uuid.uuid4().hex[:14]}"
    uid = f"g3b-{uuid.uuid4().hex[:12]}"
    admin.db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "role": "farrier", "full_name": "G3b Payee",
                               "account_status": "active", "stripe_connect_account_id": acct})
    state = SimpleNamespace(acct=acct, uid=uid, lists=[], fails=None, during=None, body={"account_id": acct}, listing=[
        {"id": f"po_{n}_{acct[-6:]}", "object": "payout", "amount": 100 * n, "currency": "usd", "status": "paid",
         "arrival_date": 1790640000, "created": 1790553600, "automatic": True} for n in (1, 2)])

    def list_payouts(params=None, options=None):
        state.lists.append(options)
        if state.during:
            state.during()
        if state.fails:
            raise state.fails
        return {"data": [dict(p) for p in state.listing]}

    fake = SimpleNamespace(v1=SimpleNamespace(payouts=SimpleNamespace(list=list_payouts)))
    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda *a, **k: fake)
    return state


def _recorded(admin, payee):
    return admin.db[provider_payouts.COLLECTION].count_documents({"account_id": payee.acct})


def test_a_backfill_without_a_key_reads_nothing(admin, payee):
    r = _post(admin, BACKFILL, None, payee.body)
    assert r.status_code == 428 and payee.lists == [] and _recorded(admin, payee) == 0, r.text


def test_a_backfill_runs_once_and_answers_the_same_again(admin, payee):
    key = _key("backfill")
    first = _post(admin, BACKFILL, key, payee.body)
    assert first.status_code == 200, first.text
    body = first.json()
    assert (body["account_id"], body["owner_id"], body["count"]) == (payee.acct, payee.uid, 2)
    assert sorted(p["amount_cents"] for p in body["payouts"]) == [100, 200] and _recorded(admin, payee) == 2
    payee.listing.pop()
    again = _post(admin, BACKFILL, key, payee.body)
    assert again.status_code == 200 and again.json()["replayed"] is True, again.text
    assert {k: again.json()[k] for k in ("account_id", "owner_kind", "owner_id", "count", "payouts")} == {
        k: body[k] for k in ("account_id", "owner_kind", "owner_id", "count", "payouts")}
    assert payee.lists == [{"stripe_account": payee.acct}]
    assert _outcomes(admin) == [("intent", "intent"), ("outcome", "success")]


def test_an_account_nobody_carries_frees_the_key(admin, payee):
    _assert_freed(admin, _post(admin, BACKFILL, _key("nobody"), {"account_id": "acct_nobody_g3b"}), 404)
    assert payee.lists == []


def test_a_payout_read_stripe_refuses_frees_the_key(admin, payee):
    import stripe as stripe_library
    key, payee.fails = _key("refused"), stripe_library.PermissionError("more_permissions_required")
    refused = _post(admin, BACKFILL, key, payee.body)
    _assert_freed(admin, refused, 502)
    assert "Payouts read" in refused.json()["detail"] and _recorded(admin, payee) == 0
    payee.fails = None
    assert _post(admin, BACKFILL, key, payee.body).status_code == 200 and _recorded(admin, payee) == 2


def test_a_backfill_that_stops_part_way_leaves_the_key_held(admin, payee, monkeypatch):
    real, seen = provider_payouts.record_payout_event, []

    async def second_fails(*args, **kwargs):
        seen.append(True)
        if len(seen) == 2:
            raise AutoReconnect("synthetic: connection lost")
        return await real(*args, **kwargs)

    monkeypatch.setattr(provider_payouts, "record_payout_event", second_fails)
    key = _key("partway")
    first = _post(admin, BACKFILL, key, payee.body)
    _assert_held(admin, first, _post(admin, BACKFILL, key, payee.body))
    assert len(payee.lists) == 1 and _recorded(admin, payee) == 1
    fresh = _post(admin, BACKFILL, _key("fresh"), payee.body)  # the operator looked, and runs it again
    assert fresh.status_code == 200 and fresh.json()["count"] >= 1 and _recorded(admin, payee) == 2, fresh.text


def _take_over(admin):
    """Another attempt holds the claim now, as after this one's lease ran out."""
    assert admin.db[claims.COLLECTION].update_one({}, {"$set": {"lease": "another-attempt"}}).matched_count == 1


def test_a_backfill_overtaken_while_stripe_answered_records_nothing(admin, payee):
    payee.during = lambda: _take_over(admin)
    r = _post(admin, BACKFILL, _key("overtaken"), payee.body)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "admin_action_in_progress", r.text
    assert len(payee.lists) == 1 and _recorded(admin, payee) == 0
    assert (_claim(admin)["lease"], _claim(admin).get("result")) == ("another-attempt", None)


def test_the_lease_is_renewed_when_the_work_begins(admin, payee, monkeypatch):
    real, seen = provider_payouts.record_payout_event, []

    async def looks(*args, **kwargs):
        seen.append(_claim(admin)["lease_until"])
        return await real(*args, **kwargs)

    monkeypatch.setattr(provider_payouts, "record_payout_event", looks)
    payee.during = lambda: admin.db[claims.COLLECTION].update_one({}, {"$set": {"lease_until": "2026-01-01T00:00:00"}})
    assert _post(admin, BACKFILL, _key("renewed"), payee.body).status_code == 200
    assert seen and seen[0] > claims._iso(claims._now()), seen


@pytest.mark.parametrize("reply_lost", [False, True], ids=["refused", "reply-lost"])
def test_a_lease_that_cannot_be_renewed_stops_the_work_and_frees_the_key(admin, payee, monkeypatch, reply_lost):
    used = _failing_once(monkeypatch, claims.COLLECTION, "update_one",
                         lambda query, update, *rest: set(update.get("$set") or {}) == {"lease_until", "updated_at"},
                         after=reply_lost)
    key = _key("renewal")
    first = _post(admin, BACKFILL, key, payee.body)
    assert used and _recorded(admin, payee) == 0
    _assert_freed(admin, first, 409)
    assert _post(admin, BACKFILL, key, payee.body).status_code == 200 and _recorded(admin, payee) == 2


def test_a_result_is_not_saved_over_another_attempts_lease(admin, payee, monkeypatch):
    real = provider_payouts.record_payout_event

    async def overtaken(*args, **kwargs):
        _take_over(admin)
        return await real(*args, **kwargs)

    monkeypatch.setattr(provider_payouts, "record_payout_event", overtaken)
    r = _post(admin, BACKFILL, _key("lease"), payee.body)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "admin_action_uncertain", r.text
    claim = _claim(admin)
    assert (claim["lease"], claim.get("result"), bool(claim["effect_started_at"])) == ("another-attempt", None, True)


def test_a_backfill_whose_completion_was_lost_is_answered_from_its_saved_result(admin, payee, monkeypatch):
    used = _failing_once(monkeypatch, claims.COLLECTION, "update_one",
                         lambda query, update, *rest: (update.get("$set") or {}).get("state") == claims.COMPLETED)
    key = _key("completion")
    first = _post(admin, BACKFILL, key, payee.body)
    assert used and first.status_code == 503, first.text
    again = _post(admin, BACKFILL, key, payee.body)
    assert again.status_code == 200 and (again.json()["count"], len(payee.lists)) == (2, 1), again.text
