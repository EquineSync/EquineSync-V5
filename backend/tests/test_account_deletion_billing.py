"""Deleting an account never leaves a plan that can still charge (lead, 12 Nov 2026), and cancels the person's card plan
on the founder's terms (12 Nov 2026: "No refund to be issues for early cancelation, but they will not be billed for the
next subscription cycle."): at once at Stripe, no refund, no proration, then the deletion. Whether a plan can still
charge is read from Stripe itself, never only from the local copy, and if Stripe cannot be read or does not confirm the
cancellation, nothing is deleted. A barn's own plan the person paid for stops the deletion. An App Store or Google Play
subscription is not cancelled here; the person must acknowledge that it keeps charging.
The real app over a real MongoDB; Stripe is a fake that keeps its own state and records each call.
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from _signup_fixtures import signup_fields
from core.billing_workspace import personal_workspace_id


class _Missing(Exception):
    """Stripe's definite "No such customer/subscription" (InvalidRequestError, code resource_missing, HTTP 404)."""
    code, http_status = "resource_missing", 404


class _Stripe:
    """Stripe's subscriptions as Stripe holds them. ``outcomes`` answers each cancel in turn: "ok" (cancelled), "raise"
    (the call fails and nothing changed), "lost" (Stripe cancelled it, keeping the call's comment, but the reply was
    lost), "others" (someone else had already cancelled it, so the call errors) or "not_cancelled"."""

    def __init__(self):
        self.subs, self.outcomes = {}, []
        self.cancels, self.retrieves, self.lists = [], [], []
        self.read_fails = self.retrieve_fails = False
        self.page_size = 100
        self.missing_customers = set()
        # No open Checkout sessions here (tests/test_checkout_after_deletion.py covers them).
        no_sessions = type("S", (), {"list": lambda _s, params=None, options=None: {"data": [], "has_more": False}})()
        no_items = type("I", (), {"list": lambda _s, params=None, options=None: {"data": [], "has_more": False}})()
        self.v1 = type("V1", (), {"subscriptions": self, "checkout": type("C", (), {"sessions": no_sessions})(),
                                  "invoice_items": no_items})()

    def list(self, params=None, options=None):
        self.lists.append(params)
        if self.read_fails:
            raise RuntimeError("Stripe unreachable")
        if params["customer"] in self.missing_customers:
            raise _Missing("No such customer")
        mine = [dict(s) for s in sorted(self.subs.values(), key=lambda s: s["id"]) if s["customer"] == params["customer"]]
        after = params.get("starting_after")
        if after:
            mine = mine[[s["id"] for s in mine].index(after) + 1:]
        return {"data": mine[:self.page_size], "has_more": len(mine) > self.page_size}

    def retrieve(self, sid, params=None, options=None):
        self.retrieves.append(sid)
        if self.read_fails or self.retrieve_fails:
            raise RuntimeError("Stripe unreachable")
        if sid not in self.subs:
            raise _Missing("No such subscription")
        return dict(self.subs[sid])

    def cancel(self, sid, params=None, options=None):
        self.cancels.append({"id": sid, "params": params, "options": options})
        outcome = self.outcomes.pop(0) if self.outcomes else "ok"
        if outcome in ("ok", "lost"):
            self.subs[sid].update(status="canceled", canceled_at=int(time.time()) - 5, ended_at=int(time.time()) - 5,
                                  cancellation_details=dict((params or {}).get("cancellation_details") or {}))
        if outcome == "others":
            self.subs[sid].update(status="canceled", canceled_at=int(time.time()) - 600,
                                  ended_at=int(time.time()) - 600, cancellation_details={"comment": None})
        if outcome in ("raise", "lost", "others"):
            raise RuntimeError("connection reset")
        if outcome == "not_cancelled":
            return {"id": sid, "status": "active"}
        return dict(self.subs[sid])


@pytest.fixture
def stripe(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_account_deletion")
    fake = _Stripe()
    monkeypatch.setattr("routes.account.stripe_client", lambda *a, **k: fake)
    return fake


def _owner(client):
    email = f"leaver_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": "securepass1", "full_name": "Lee Leaver",
                                              "role": "horse_owner", "tier": "individual_owner",
                                              **signup_fields("horse_owner")})
    assert r.status_code == 200, r.text
    body = r.json()
    return body["user"], {"Authorization": f"Bearer {body['token']}"}


def _ts(days=0):
    return int((datetime.now(timezone.utc) + timedelta(days=days)).timestamp())


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


def _plan(db, stripe, user, *, status="active", cancel_at_period_end=False, cancel_at=None, provider=None,
          owner=None, barn_id=None, customer="cus_personal", local=None):
    """A plan as Stripe holds it, and its local row (which ``local`` can make disagree with Stripe)."""
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    row = {"id": sid, "barn_id": barn_id or personal_workspace_id(user), "owner_user_id": owner or user["id"],
           "status": status, "plan_tier_code": "individual_owner", "current_period_end": _iso(_ts(20)),
           "cancel_at_period_end": cancel_at_period_end or bool(cancel_at), "cancel_at": _iso(cancel_at)}
    if provider in ("apple", "google"):
        row.update({"billing_provider": provider, "store": "app_store" if provider == "apple" else "play_store"})
    else:
        row.update({"stripe_subscription_id": sid, "stripe_customer_id": customer})
        stripe.subs[sid] = {"id": sid, "customer": customer, "status": status, "cancel_at": cancel_at,
                            "cancel_at_period_end": cancel_at_period_end, "current_period_end": _ts(20),
                            "canceled_at": None, "ended_at": None}
    db.subscriptions.insert_one({**row, **(local or {})})
    return sid


def _delete(client, headers, **extra):
    return client.post("/api/account/delete", headers=headers, json={"confirm": True, **extra})


def _check(client, headers):
    return client.get("/api/account/deletion-check", headers=headers).json()


def _deleted(db, user):
    return db.users.find_one({"id": user["id"]}, {"_id": 0, "account_status": 1}).get("account_status") == "deleted"


@pytest.mark.parametrize("status", ["active", "trialing", "past_due"])
def test_a_plan_that_can_still_charge_is_cancelled_at_stripe_then_the_account_is_deleted(
        client, isolated_app_database, stripe, status):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user, status=status)
    r = _delete(client, headers)
    assert r.status_code == 200, r.text
    assert r.json()["plans_cancelled"] == 1
    [call] = stripe.cancels
    assert call["id"] == sid
    assert call["params"]["invoice_now"] is False and call["params"]["prorate"] is False      # no refund, no proration
    # No idempotency key: a cancel is a DELETE, where Stripe ignores one (lead, 12 Nov 2026). Our comment marks it.
    assert call["options"] is None
    assert call["params"]["cancellation_details"] == {"comment": "Account deleted by its owner"}
    assert _deleted(db, user)
    row = db.subscriptions.find_one({"id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "account_deleted"
    fact = db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{sid}:deleted"})
    assert fact["kind"] == "canceled" and fact["refs"]["reason"] == "account_deleted"
    assert db.audit_log.find_one({"action": "account.subscription_cancelled_for_deletion", "resource_id": sid})


def test_a_past_due_plan_set_to_end_is_still_cancelled_because_its_unpaid_invoice_is_retried(
        client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user, status="past_due", cancel_at_period_end=True)
    assert _delete(client, headers).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid]


def test_a_plan_already_set_to_end_at_the_period_close_needs_no_cancel(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, stripe, user, cancel_at_period_end=True, cancel_at=_ts(20))
    r = _delete(client, headers)
    assert r.status_code == 200, r.text
    assert stripe.cancels == [] and r.json()["plans_cancelled"] == 0
    assert _deleted(db, user)


def test_a_cancel_date_after_the_period_end_still_bills_so_it_is_cancelled(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user, cancel_at=_ts(90))
    assert _delete(client, headers).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid]


def test_an_ended_plan_or_someone_elses_plan_is_left_alone(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, stripe, user, status="canceled")
    _plan(db, stripe, user, owner="someone-else", barn_id="acct_someone_else", customer="cus_someone_else")
    assert _delete(client, headers).status_code == 200
    assert stripe.cancels == []


# --- Stripe decides, not the local copy (lead, 12 Nov 2026) ---------------------------------------------------------

def test_a_local_row_that_says_it_will_end_while_stripe_will_renew_is_cancelled(client, isolated_app_database, stripe):
    """The person set the plan to end, then turned renewal back on in the portal, and the webhook was lost."""
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user, local={"cancel_at_period_end": True, "cancel_at": _iso(_ts(20))})
    assert [p["status"] for p in _check(client, headers)["plans_to_cancel"]] == ["active"]
    assert _delete(client, headers).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid]


def test_a_local_row_that_says_active_while_stripe_has_cancelled_it_needs_no_cancel(
        client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    stripe.subs[sid].update(status="canceled", canceled_at=_ts(-3), ended_at=_ts(-3))
    assert _check(client, headers)["plans_to_cancel"] == []
    assert _delete(client, headers).status_code == 200
    assert stripe.cancels == [] and _deleted(db, user)
    assert db.audit_log.find_one({"action": "account.subscription_cancelled_for_deletion"}) is None


def test_a_plan_only_stripe_knows_about_is_found_through_the_workspace_customer(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    db.barns.update_one({"id": personal_workspace_id(user)}, {"$set": {"stripe_customer_id": "cus_personal"}},
                        upsert=True)
    stripe.subs["sub_unknown"] = {"id": "sub_unknown", "customer": "cus_personal", "status": "active",
                                  "cancel_at": None, "cancel_at_period_end": False, "current_period_end": _ts(20),
                                  "canceled_at": None, "ended_at": None}
    assert _delete(client, headers).status_code == 200
    assert [c["id"] for c in stripe.cancels] == ["sub_unknown"]


def test_nothing_is_deleted_when_stripe_cannot_be_read(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, stripe, user)
    stripe.read_fails = True
    check = _check(client, headers)
    assert check["decision"] == "block" and check["reason_code"] == "subscription_state_unconfirmed"
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_state_unconfirmed"
    assert stripe.cancels == [] and not _deleted(db, user)


def test_an_account_with_no_stripe_customer_or_plan_makes_no_stripe_call(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    assert _check(client, headers)["decision"] == "allow"
    assert _delete(client, headers).status_code == 200
    assert stripe.lists == [] and stripe.retrieves == [] and stripe.cancels == []
    assert _deleted(db, user)


# --- the cancel and what is recorded -----------------------------------------------------------------------------------

@pytest.mark.parametrize("outcomes,retrieve_fails", [
    (["raise"], False),            # failed: Stripe, read back, still has it active
    (["raise"], True),             # unknown: Stripe cannot be read back either
    (["not_cancelled"], False),    # answered, but not cancelled
], ids=["failed", "unknown", "not_cancelled"])
def test_nothing_is_deleted_unless_stripe_confirms_the_cancellation(
        client, isolated_app_database, stripe, outcomes, retrieve_fails):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    stripe.outcomes, stripe.retrieve_fails = list(outcomes), retrieve_fails
    r = _delete(client, headers)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "subscription_cancel_failed"
    assert r.json()["detail"]["message"] == ("Your account was not deleted. We could not confirm that your plan was "
                                             "cancelled: check My Membership, or try again.")
    assert not _deleted(db, user)
    assert db.subscriptions.find_one({"id": sid}, {"_id": 0})["status"] == "active"
    assert db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{sid}:deleted"}) is None
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_our_cancel_whose_reply_was_lost_is_recorded_as_ours(client, isolated_app_database, stripe):
    """Stripe ignores idempotency keys on a cancel (a DELETE), so the read-back recognises our own cancel by its
    comment and records it as ours: reason, ledger fact and audit row (Finance and lead, 12 Nov 2026)."""
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    stripe.outcomes = ["lost"]
    r = _delete(client, headers)
    assert r.status_code == 200 and r.json()["plans_cancelled"] == 1
    row = db.subscriptions.find_one({"id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "account_deleted"
    assert db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{sid}:deleted"})["refs"]["reason"] == \
        "account_deleted"
    audit = db.audit_log.find_one({"action": "account.subscription_cancelled_for_deletion", "resource_id": sid})
    assert audit["metadata"]["confirmed_by"] == "read_back" and "idempotency_key" not in audit["metadata"]


def test_a_cancellation_stripe_reports_but_we_cannot_claim_is_synced_not_recorded_as_ours(
        client, isolated_app_database, stripe):
    """The call errored and Stripe, read back, says someone else cancelled it: keep Stripe's own dates, and write no
    deletion reason, ledger fact or "cancelled for deletion" audit row (lead, 12 Nov 2026)."""
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    stripe.outcomes = ["others"]
    r = _delete(client, headers)
    assert r.status_code == 200 and r.json()["plans_cancelled"] == 0
    row = db.subscriptions.find_one({"id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_at"] == _iso(stripe.subs[sid]["canceled_at"])
    assert "canceled_reason" not in row
    assert db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{sid}:deleted"}) is None
    assert db.audit_log.find_one({"action": "account.subscription_cancelled_for_deletion", "resource_id": sid}) is None


def test_a_cancel_that_succeeds_then_a_later_step_fails_says_so_and_a_retry_finishes(
        client, isolated_app_database, stripe, monkeypatch):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    import routes.account as account_routes
    real = account_routes.anonymize_and_deactivate_user
    calls = []

    async def fails_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database hiccup")
        return await real(*args, **kwargs)

    monkeypatch.setattr(account_routes, "anonymize_and_deactivate_user", fails_once)
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "account_deletion_incomplete"
    assert r.json()["detail"]["message"] == ("Your plan was cancelled, with no refund, but your account was not "
                                             "deleted. Try again, or email support@equine-sync.com.")
    assert stripe.subs[sid]["status"] == "canceled" and not _deleted(db, user)
    r = _delete(client, headers)
    assert r.status_code == 200, r.text
    assert _deleted(db, user) and len(stripe.cancels) == 1      # Stripe no longer lists it as able to charge


def test_the_webhook_after_our_cancel_records_no_second_fact(client, isolated_app_database, stripe, monkeypatch):
    db = isolated_app_database
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)   # an unsigned event, as in development
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    assert _delete(client, headers).status_code == 200
    event = {"id": f"evt_{uuid.uuid4().hex[:12]}", "type": "customer.subscription.deleted", "created": int(time.time()),
             "data": {"object": {"id": sid, "status": "canceled", "ended_at": int(time.time())}}}
    assert client.post("/api/webhook/stripe-subscriptions", json=event).status_code == 200
    assert db.subscription_payment_ledger.count_documents({"refs.stripe_subscription_id": sid}) == 1


def test_every_plan_that_can_still_charge_is_cancelled(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    first, second = _plan(db, stripe, user), _plan(db, stripe, user, status="trialing")
    r = _delete(client, headers)
    assert r.status_code == 200 and r.json()["plans_cancelled"] == 2
    assert sorted(c["id"] for c in stripe.cancels) == sorted([first, second])
    assert {db.subscriptions.find_one({"id": sid})["status"] for sid in (first, second)} == {"canceled"}


def test_a_second_plan_that_fails_leaves_the_account_and_says_the_first_was_cancelled(
        client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    plans = [_plan(db, stripe, user), _plan(db, stripe, user)]
    stripe.outcomes, stripe.retrieve_fails = ["ok", "raise"], True
    r = _delete(client, headers)
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "subscription_cancel_failed" and detail["plans_cancelled"] == 1
    assert detail["message"].endswith("1 of your other plans was already cancelled, with no refund.")
    assert not _deleted(db, user)
    first = stripe.cancels[0]["id"]
    assert stripe.subs[first]["status"] == "canceled"
    assert stripe.subs[next(p for p in plans if p != first)]["status"] == "active"
    # The cancellation already made is recorded at once, as ours, before the second plan was tried.
    row = db.subscriptions.find_one({"id": first}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "account_deleted"
    assert db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{first}:deleted"})["refs"]["reason"] == \
        "account_deleted"
    assert db.audit_log.find_one({"action": "account.subscription_cancelled_for_deletion", "resource_id": first})


def test_a_retry_after_an_unknown_outcome_cancels_once_and_finishes(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    stripe.outcomes, stripe.retrieve_fails = ["raise", "ok"], True
    assert _delete(client, headers).status_code == 409
    stripe.retrieve_fails = False
    assert _delete(client, headers).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid, sid] and all(c["options"] is None for c in stripe.cancels)
    assert _deleted(db, user)


# --- the live switch, barn plans and store subscriptions ---------------------------------------------------------------

def test_a_live_key_without_the_self_service_switch_cancels_nothing_and_deletes_nothing(
        client, isolated_app_database, stripe, monkeypatch):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, stripe, user)
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_not_ready")
    monkeypatch.delenv("STRIPE_LIVE_PORTAL_ENABLED", raising=False)
    check = _check(client, headers)
    assert check["decision"] == "block" and check["reason_code"] == "subscription_cancel_unavailable"
    assert check["message"].startswith("Your plan can't be cancelled in the app right now, so your account can't be deleted")
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_cancel_unavailable"
    # Nobody can cancel in the app here, so the words send the person to support, not to Billing.
    assert r.json()["detail"]["message"] == ("Your plan can't be cancelled in the app right now, so your account was "
                                             "not deleted. Email support@equine-sync.com to cancel your plan and delete "
                                             "your account.")
    assert stripe.cancels == [] and not _deleted(db, user)


def test_a_live_key_with_the_self_service_switch_on_cancels_and_deletes(
        client, isolated_app_database, stripe, monkeypatch):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_ready")
    monkeypatch.setenv("STRIPE_LIVE_PORTAL_ENABLED", "true")
    assert _check(client, headers)["decision"] == "allow"
    assert _delete(client, headers).status_code == 200
    assert [c["id"] for c in stripe.cancels] == [sid] and _deleted(db, user)


def test_a_barn_plan_the_person_paid_for_is_never_cancelled_and_stops_the_deletion(client, isolated_app_database, stripe):
    """A facility checkout records the buyer as owner_user_id; cancelling would take the plan from the whole barn and
    deleting would leave it on their card, so support moves or ends it first (money review, 12 Nov 2026)."""
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user, barn_id="barn_facility_paid_by_this_person", customer="cus_barn")
    check = _check(client, headers)
    assert check["decision"] == "block" and check["reason_code"] == "facility_plan_payer"
    # Standing in their own account, the portal opens nothing of that barn's for them (#1587's held screen reads this).
    assert check["facility_plans"] == [{"plan_tier_code": "individual_owner", "status": "active",
                                        "portal_opens_here": False}]
    assert check["plans_to_cancel"] == []                    # never offered for cancellation as the person's own
    assert check["message"].startswith("You pay for your barn's EquineSync plan, so your account can't be deleted yet.")
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "facility_plan_payer"
    assert stripe.cancels == [] and not _deleted(db, user)
    assert stripe.subs[sid]["status"] == "active"


@pytest.mark.parametrize("provider", ["apple", "google"])
def test_a_store_subscription_needs_the_acknowledgement_and_is_not_cancelled_here(
        client, isolated_app_database, stripe, provider):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, stripe, user, provider=provider)
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "store_subscription_acknowledgement_required"
    assert not _deleted(db, user)
    r = _delete(client, headers, acknowledge_store_subscription=True)
    assert r.status_code == 200, r.text
    assert _deleted(db, user) and stripe.cancels == []


def test_a_store_subscription_that_will_not_renew_needs_no_acknowledgement(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, stripe, user, provider="apple", cancel_at_period_end=True)
    assert _delete(client, headers).status_code == 200


def test_the_check_tells_the_page_what_deleting_would_do(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    assert _check(client, headers) == {
        "decision": "allow", "reason_code": "ok", "message": None, "plans_to_cancel": [], "facility_plans": [],
        "store_subscriptions": [], "portal_available": True}
    _plan(db, stripe, user)
    _plan(db, stripe, user, provider="google")
    body = _check(client, headers)
    assert [p["plan_tier_code"] for p in body["plans_to_cancel"]] == ["individual_owner"]
    assert body["store_subscriptions"] == [{"plan_tier_code": "individual_owner", "manage_through": "Google Play"}]
    assert stripe.cancels == []                    # reading the check changes nothing


def test_every_page_of_the_customers_plans_is_read(client, isolated_app_database, stripe):
    """Plans that only Stripe knows about, three pages of one: reading the first page alone would miss two."""
    db = isolated_app_database
    user, headers = _owner(client)
    db.barns.update_one({"id": personal_workspace_id(user)}, {"$set": {"stripe_customer_id": "cus_personal"}},
                        upsert=True)
    plans = [f"sub_page_{n}" for n in range(3)]
    for sid in plans:
        stripe.subs[sid] = {"id": sid, "customer": "cus_personal", "status": "active", "cancel_at": None,
                            "cancel_at_period_end": False, "current_period_end": _ts(20), "canceled_at": None,
                            "ended_at": None}
    stripe.page_size = 1
    assert _delete(client, headers).status_code == 200
    assert sorted(c["id"] for c in stripe.cancels) == sorted(plans)
    # Read once to decide the refusals, then again after open checkouts are expired: each read pages to the end.
    assert [p.get("starting_after") for p in stripe.lists] == [None, "sub_page_0", "sub_page_1"] * 2


def _member_of_a_barn(db, role="horse_owner"):
    from core.auth import create_token, hash_pwd
    barn_id = f"barn_{uuid.uuid4().hex[:8]}"
    people = {}
    for key, r in (("admin", "admin"), ("member", role)):
        uid = f"{key}_{uuid.uuid4().hex[:8]}"
        db.users.insert_one({"id": uid, "email": f"{uid}@example.com", "full_name": f"Synthetic {key}", "role": r,
                             "barn_id": barn_id, "password_hash": hash_pwd("securepass1"), "email_verified": True,
                             "account_status": "active"})
        people[key] = {"id": uid, "headers": {"Authorization": f"Bearer {create_token(uid, r, barn_id)}"}}
    return people


def test_an_admin_deletion_is_decided_from_stripe_too(client, isolated_app_database, stripe):
    """The member set their plan to end, then turned renewal back on, and the webhook was lost: the local row says it
    will end, Stripe will renew it. Another person's deletion is refused (lead, 12 Nov 2026)."""
    db = isolated_app_database
    people = _member_of_a_barn(db)
    member = {"id": people["member"]["id"]}
    _plan(db, stripe, member, customer="cus_member", local={"cancel_at_period_end": True, "cancel_at": _iso(_ts(20))})
    r = client.post(f"/api/account/{member['id']}/delete", headers=people["admin"]["headers"], json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_in_force"
    assert stripe.cancels == [] and not _deleted(db, member)


def test_an_admin_deletion_waits_when_stripe_cannot_be_read(client, isolated_app_database, stripe):
    db = isolated_app_database
    people = _member_of_a_barn(db)
    member = {"id": people["member"]["id"]}
    _plan(db, stripe, member, customer="cus_member", cancel_at_period_end=True, cancel_at=_ts(20))
    stripe.read_fails = True
    r = client.post(f"/api/account/{member['id']}/delete", headers=people["admin"]["headers"], json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_state_unconfirmed"
    assert not _deleted(db, member)


# --- a definite "no such" from Stripe, and the key's mode (lead, 12 Nov 2026) ----------------------------------------

def test_under_a_live_key_a_customer_stripe_no_longer_has_does_not_block_an_account_with_no_plan(
        client, isolated_app_database, stripe, monkeypatch):
    """Under a live key a missing customer is deleted or a test customer: neither can charge real money."""
    db = isolated_app_database
    user, headers = _owner(client)
    db.barns.update_one({"id": personal_workspace_id(user)}, {"$set": {"stripe_customer_id": "cus_gone"}}, upsert=True)
    stripe.missing_customers.add("cus_gone")
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_ready")
    assert _check(client, headers)["decision"] == "allow"
    assert _delete(client, headers).status_code == 200 and _deleted(db, user)


def test_under_a_test_key_a_customer_stripe_reports_missing_is_not_guessed(client, isolated_app_database, stripe):
    """A live customer answers "no such" to a test key, and its plan may still bill a real card (lead, 12 Nov 2026)."""
    db = isolated_app_database
    user, headers = _owner(client)
    db.barns.update_one({"id": personal_workspace_id(user)}, {"$set": {"stripe_customer_id": "cus_live"}}, upsert=True)
    stripe.missing_customers.add("cus_live")
    assert _check(client, headers)["reason_code"] == "subscription_state_unresolved"
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_state_unresolved"
    assert "Email support@equine-sync.com" in r.json()["detail"]["message"] and not _deleted(db, user)


def test_a_plan_stripe_has_no_record_of_in_this_keys_own_mode_cannot_charge(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user, local={"provider_livemode": False})   # a test-mode row, read with a test key
    del stripe.subs[sid]
    assert _delete(client, headers).status_code == 200
    assert stripe.cancels == [] and _deleted(db, user)


def test_a_missing_plan_whose_mode_is_not_recorded_is_not_guessed(client, isolated_app_database, stripe):
    """A live subscription read with a test key also answers "no such": without the row's mode, support decides."""
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user)
    del stripe.subs[sid]
    check = _check(client, headers)
    assert check["decision"] == "block" and check["reason_code"] == "subscription_state_unresolved"
    assert "Email support@equine-sync.com" in check["message"] and "try again" not in check["message"]
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_state_unresolved"
    assert r.json()["detail"]["message"] == ("We could not match your plan with our payment provider, so your account "
                                             "was not deleted. Email support@equine-sync.com to delete your account.")
    assert not _deleted(db, user)


def test_under_a_test_key_a_live_row_refuses_rather_than_being_left_out(client, isolated_app_database, stripe):
    """A live plan cannot be read with a test key and may still bill a real card: support decides (lead, 12 Nov 2026)."""
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user, customer="cus_live_elsewhere", local={"provider_livemode": True})
    del stripe.subs[sid]
    assert _check(client, headers)["reason_code"] == "subscription_state_unresolved"
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_state_unresolved"
    assert stripe.cancels == [] and not _deleted(db, user)


def test_under_a_live_key_a_test_row_is_left_out_and_the_deletion_goes_ahead(
        client, isolated_app_database, stripe, monkeypatch):
    """A test plan never charges real money, so a live environment leaves it out."""
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user, customer="cus_test_elsewhere", local={"provider_livemode": False})
    del stripe.subs[sid]
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_ready")
    assert _delete(client, headers).status_code == 200
    assert sid not in stripe.retrieves and stripe.cancels == [] and _deleted(db, user)


def test_a_stripe_outage_on_a_single_plan_read_says_try_again(client, isolated_app_database, stripe):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, stripe, user, barn_id="acct_elsewhere", customer="cus_elsewhere")   # read by id, not by customer
    stripe.retrieve_fails = True
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_state_unconfirmed"
    assert sid in stripe.retrieves and not _deleted(db, user)


@pytest.mark.parametrize("key", [None, "pk_live_publishable_only", "not-a-key"])
def test_without_a_usable_stripe_key_a_person_with_a_plan_is_not_deleted(
        client, isolated_app_database, stripe, monkeypatch, key):
    """With no live or test secret key the mode of a row cannot be judged, so nothing is skipped as another mode's."""
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, stripe, user, local={"provider_livemode": True})
    if key is None:
        monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    else:
        monkeypatch.setenv("STRIPE_API_KEY", key)
    r = _delete(client, headers)
    # Retrying cannot fix a missing key, so the words send the person to support (lead, 12 Nov 2026).
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_state_unresolved"
    assert "Email support@equine-sync.com" in r.json()["detail"]["message"]
    assert not _deleted(db, user)
