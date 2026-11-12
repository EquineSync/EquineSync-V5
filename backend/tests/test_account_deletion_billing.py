"""Deleting an account never leaves a plan that can still charge (lead, 12 Nov 2026), and cancels the person's card plan
on the founder's terms (12 Nov 2026: "No refund to be issues for early cancelation, but they will not be billed for the
next subscription cycle."): at once at Stripe, no refund, no proration, then the deletion. If Stripe does not confirm
the cancellation, nothing is deleted. An App Store or Google Play subscription is not cancelled here; the person must
acknowledge that it keeps charging. The real app over a real MongoDB; Stripe is a fake that records each call.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from _signup_fixtures import signup_fields
from core.billing_workspace import personal_workspace_id


class _FakeSubscriptions:
    def __init__(self, cancel_status="canceled", cancel_raises=False, retrieve_status=None):
        self.cancel_status, self.cancel_raises, self.retrieve_status = cancel_status, cancel_raises, retrieve_status
        self.cancels, self.retrieves = [], []

    def cancel(self, sid, params=None, options=None):
        self.cancels.append({"id": sid, "params": params, "options": options})
        if self.cancel_raises:
            raise RuntimeError("connection reset")
        return {"id": sid, "status": self.cancel_status}

    def retrieve(self, sid, params=None, options=None):
        self.retrieves.append(sid)
        if self.retrieve_status is None:
            raise RuntimeError("still unreachable")
        return {"id": sid, "status": self.retrieve_status}


class _FakeStripe:
    def __init__(self, subs):
        self.v1 = type("V1", (), {"subscriptions": subs})()


@pytest.fixture
def stripe_fake(monkeypatch):
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_account_deletion")
    holder = {"subs": _FakeSubscriptions()}
    monkeypatch.setattr("routes.account.stripe_client", lambda *a, **k: _FakeStripe(holder["subs"]))
    return holder


def _owner(client):
    email = f"leaver_{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/signup", json={"email": email, "password": "securepass1", "full_name": "Lee Leaver",
                                              "role": "horse_owner", "tier": "individual_owner",
                                              **signup_fields("horse_owner")})
    assert r.status_code == 200, r.text
    body = r.json()
    return body["user"], {"Authorization": f"Bearer {body['token']}"}


def _iso(days=0):
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _plan(db, user, *, status="active", provider=None, cancel_at_period_end=False, cancel_at=None, owner=None,
          barn_id=None):
    sid = f"sub_{uuid.uuid4().hex[:10]}"
    row = {"id": sid, "barn_id": barn_id or personal_workspace_id(user), "owner_user_id": owner or user["id"],
           "status": status,
           "plan_tier_code": "individual_owner", "current_period_start": _iso(-10), "current_period_end": _iso(20),
           "cancel_at_period_end": cancel_at_period_end, "cancel_at": cancel_at}
    if provider in ("apple", "google"):
        row.update({"billing_provider": provider, "store": "app_store" if provider == "apple" else "play_store"})
    else:
        row.update({"stripe_subscription_id": sid, "stripe_customer_id": "cus_x"})
    db.subscriptions.insert_one(row)
    return sid


def _delete(client, headers, **extra):
    return client.post("/api/account/delete", headers=headers, json={"confirm": True, **extra})


def _deleted(db, user):
    return db.users.find_one({"id": user["id"]}, {"_id": 0, "account_status": 1}).get("account_status") == "deleted"


@pytest.mark.parametrize("status", ["active", "trialing", "past_due"])
def test_a_plan_that_can_still_charge_is_cancelled_at_stripe_then_the_account_is_deleted(
        client, isolated_app_database, stripe_fake, status):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, user, status=status)
    r = _delete(client, headers)
    assert r.status_code == 200, r.text
    assert r.json()["plans_cancelled"] == 1
    [call] = stripe_fake["subs"].cancels
    assert call["id"] == sid
    assert call["params"]["invoice_now"] is False and call["params"]["prorate"] is False      # no refund, no proration
    # The key is built from the user and the subscription (lead, 12 Nov 2026), so a retry never cancels twice.
    assert call["options"] == {"idempotency_key": f"account-delete-cancel:{user['id']}:{sid}"}
    assert _deleted(db, user)
    row = db.subscriptions.find_one({"id": sid}, {"_id": 0})
    assert row["status"] == "canceled" and row["canceled_reason"] == "account_deleted"
    fact = db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{sid}:deleted"})
    assert fact["kind"] == "canceled" and fact["refs"]["reason"] == "account_deleted"
    audit_row = db.audit_log.find_one({"action": "account.subscription_cancelled_for_deletion", "resource_id": sid})
    assert audit_row is not None


def test_a_past_due_plan_set_to_end_is_still_cancelled_because_its_unpaid_invoice_is_retried(
        client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, user, status="past_due", cancel_at_period_end=True)
    assert _delete(client, headers).status_code == 200
    assert [c["id"] for c in stripe_fake["subs"].cancels] == [sid]


def test_a_plan_already_set_to_end_at_the_period_close_needs_no_cancel(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, user, cancel_at_period_end=True, cancel_at=_iso(20))
    r = _delete(client, headers)
    assert r.status_code == 200, r.text
    assert stripe_fake["subs"].cancels == [] and r.json()["plans_cancelled"] == 0
    assert _deleted(db, user)


def test_a_cancel_date_after_the_period_end_still_bills_so_it_is_cancelled(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, user, cancel_at_period_end=True, cancel_at=_iso(90))
    assert _delete(client, headers).status_code == 200
    assert [c["id"] for c in stripe_fake["subs"].cancels] == [sid]


def test_an_ended_plan_or_someone_elses_plan_is_left_alone(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, user, status="canceled")
    _plan(db, user, owner="someone-else")
    assert _delete(client, headers).status_code == 200
    assert stripe_fake["subs"].cancels == []


@pytest.mark.parametrize("subs", [
    _FakeSubscriptions(cancel_raises=True, retrieve_status="active"),     # failed: Stripe still has it active
    _FakeSubscriptions(cancel_raises=True, retrieve_status=None),         # unknown: Stripe cannot be read either
    _FakeSubscriptions(cancel_status="active"),                           # answered, but not cancelled
], ids=["failed", "unknown", "not_cancelled"])
def test_nothing_is_deleted_unless_stripe_confirms_the_cancellation(client, isolated_app_database, stripe_fake, subs):
    db = isolated_app_database
    stripe_fake["subs"] = subs
    user, headers = _owner(client)
    sid = _plan(db, user)
    r = _delete(client, headers)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["code"] == "subscription_cancel_failed"
    assert r.json()["detail"]["message"] == ("Your account was not deleted. We could not confirm that your plan was "
                                             "cancelled: check Billing, or try again.")
    assert not _deleted(db, user)
    assert db.subscriptions.find_one({"id": sid}, {"_id": 0})["status"] == "active"
    assert db.subscription_payment_ledger.find_one({"_id": f"stripe:cancel:{sid}:deleted"}) is None
    assert client.get("/api/auth/me", headers=headers).status_code == 200


def test_an_unknown_outcome_that_stripe_reads_back_as_cancelled_completes(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    stripe_fake["subs"] = _FakeSubscriptions(cancel_raises=True, retrieve_status="canceled")
    user, headers = _owner(client)
    _plan(db, user)
    assert _delete(client, headers).status_code == 200
    assert _deleted(db, user)


def test_a_live_key_without_the_self_service_switch_cancels_nothing_and_deletes_nothing(
        client, isolated_app_database, stripe_fake, monkeypatch):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, user)
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_not_ready")
    monkeypatch.delenv("STRIPE_LIVE_PORTAL_ENABLED", raising=False)
    check = client.get("/api/account/deletion-check", headers=headers).json()
    assert check["decision"] == "block" and check["reason_code"] == "subscription_cancel_unavailable"
    assert check["message"].startswith("Your plan can't be cancelled in the app right now, so your account can't be deleted")
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription_cancel_unavailable"
    # Nobody can cancel in the app here, so the words send the person to support, not to Billing.
    assert r.json()["detail"]["message"] == ("Your plan can't be cancelled in the app right now, so your account was "
                                             "not deleted. Email support@equine-sync.com to cancel your plan and delete "
                                             "your account.")
    assert stripe_fake["subs"].cancels == []
    assert not _deleted(db, user)


@pytest.mark.parametrize("provider", ["apple", "google"])
def test_a_store_subscription_needs_the_acknowledgement_and_is_not_cancelled_here(
        client, isolated_app_database, stripe_fake, provider):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, user, provider=provider)
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "store_subscription_acknowledgement_required"
    assert not _deleted(db, user)
    r = _delete(client, headers, acknowledge_store_subscription=True)
    assert r.status_code == 200, r.text
    assert _deleted(db, user) and stripe_fake["subs"].cancels == []


def test_a_store_subscription_that_will_not_renew_needs_no_acknowledgement(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    _plan(db, user, provider="apple", cancel_at_period_end=True)
    assert _delete(client, headers).status_code == 200


def test_the_check_tells_the_page_what_deleting_would_do(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    assert client.get("/api/account/deletion-check", headers=headers).json() == {
        "decision": "allow", "reason_code": "ok", "message": None, "plans_to_cancel": [], "facility_plans": [],
        "store_subscriptions": []}
    _plan(db, user)
    _plan(db, user, provider="google")
    body = client.get("/api/account/deletion-check", headers=headers).json()
    assert [p["plan_tier_code"] for p in body["plans_to_cancel"]] == ["individual_owner"]
    assert body["store_subscriptions"] == [{"plan_tier_code": "individual_owner", "manage_through": "Google Play"}]
    assert stripe_fake["subs"].cancels == []                    # reading the check changes nothing


class _Sequence(_FakeSubscriptions):
    """Answers each cancel from a list: "canceled", or "raise" (the call fails and Stripe cannot be read back)."""
    def __init__(self, outcomes):
        super().__init__()
        self.outcomes = list(outcomes)

    def cancel(self, sid, params=None, options=None):
        self.cancels.append({"id": sid, "params": params, "options": options})
        if self.outcomes.pop(0) == "raise":
            raise RuntimeError("connection reset")
        return {"id": sid, "status": "canceled"}


def test_every_plan_that_can_still_charge_is_cancelled(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    user, headers = _owner(client)
    first, second = _plan(db, user), _plan(db, user, status="trialing")
    r = _delete(client, headers)
    assert r.status_code == 200 and r.json()["plans_cancelled"] == 2
    assert sorted(c["id"] for c in stripe_fake["subs"].cancels) == sorted([first, second])
    assert {db.subscriptions.find_one({"id": sid})["status"] for sid in (first, second)} == {"canceled"}


def test_a_second_plan_that_fails_leaves_the_account_and_says_the_first_was_cancelled(
        client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    stripe_fake["subs"] = _Sequence(["canceled", "raise"])
    user, headers = _owner(client)
    plans = [_plan(db, user), _plan(db, user)]
    r = _delete(client, headers)
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "subscription_cancel_failed" and detail["plans_cancelled"] == 1
    assert detail["message"].endswith("1 of your other plans was already cancelled, with no refund.")
    assert not _deleted(db, user)
    first = stripe_fake["subs"].cancels[0]["id"]
    assert db.subscriptions.find_one({"id": first})["status"] == "canceled"
    assert db.subscriptions.find_one({"id": next(p for p in plans if p != first)})["status"] == "active"


def test_a_retry_after_an_unknown_outcome_sends_the_same_key(client, isolated_app_database, stripe_fake):
    db = isolated_app_database
    stripe_fake["subs"] = _Sequence(["raise", "canceled"])
    user, headers = _owner(client)
    sid = _plan(db, user)
    assert _delete(client, headers).status_code == 409
    assert _delete(client, headers).status_code == 200
    keys = [c["options"]["idempotency_key"] for c in stripe_fake["subs"].cancels]
    assert keys == [f"account-delete-cancel:{user['id']}:{sid}"] * 2
    assert _deleted(db, user)


def test_a_live_key_with_the_self_service_switch_on_cancels_and_deletes(
        client, isolated_app_database, stripe_fake, monkeypatch):
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, user)
    monkeypatch.setenv("STRIPE_API_KEY", "sk_live_ready")
    monkeypatch.setenv("STRIPE_LIVE_PORTAL_ENABLED", "true")
    assert client.get("/api/account/deletion-check", headers=headers).json()["decision"] == "allow"
    assert _delete(client, headers).status_code == 200
    assert [c["id"] for c in stripe_fake["subs"].cancels] == [sid] and _deleted(db, user)


def test_a_barn_plan_the_person_paid_for_is_never_cancelled_and_stops_the_deletion(
        client, isolated_app_database, stripe_fake):
    """A facility checkout records the buyer as owner_user_id; cancelling would take the plan from the whole barn and
    deleting would leave it on their card, so support moves or ends it first (money review, 12 Nov 2026)."""
    db = isolated_app_database
    user, headers = _owner(client)
    sid = _plan(db, user, barn_id="barn_facility_paid_by_this_person")
    check = client.get("/api/account/deletion-check", headers=headers).json()
    assert check["decision"] == "block" and check["reason_code"] == "facility_plan_payer"
    assert check["facility_plans"] == [{"plan_tier_code": "individual_owner", "status": "active"}]
    assert check["plans_to_cancel"] == []                    # never offered for cancellation as the person's own
    assert check["message"].startswith("You pay for your barn's EquineSync plan, so your account can't be deleted yet.")
    r = _delete(client, headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "facility_plan_payer"
    assert stripe_fake["subs"].cancels == [] and not _deleted(db, user)
    assert db.subscriptions.find_one({"id": sid})["status"] == "active"
