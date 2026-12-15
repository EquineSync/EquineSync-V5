"""Recording a review of a payee's payout account changes no status the payee or an admin reads.

An older row can name a Stripe account and have no eligibility: null, or no field. Its payee reads "onboarding" only
while it has none, so the review must leave it without one. On a real MongoDB through the assembled app: there, setting
a field inside a null eligibility fails, and setting one inside a missing eligibility creates it.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND = Path(__file__).resolve().parents[1]
for path in (BACKEND, BACKEND / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from core import admin_action_claims as claims  # noqa: E402
from core import provider_kyc as kyc  # noqa: E402
from core.auth import create_token  # noqa: E402
from test_admin_audit_p01e2 import _super_admin  # noqa: E402

REVIEW = {"outcome": "cleared", "note": "Looked at the account"}


@pytest.fixture(params=["individual", "practice"])
def payee(request, client, isolated_app_database, monkeypatch):
    """A provider, or their practice, with a Stripe account, and what each of the two readers is answered."""
    monkeypatch.setenv("PROVIDER_PRACTICE_ACCOUNTS_ENABLED", "1")
    db, kind = isolated_app_database, request.param
    _uid, barn, admin = _super_admin(db)
    uid, pid = f"vet-{uuid.uuid4().hex[:12]}", f"practice-{uuid.uuid4().hex[:12]}"
    account = {"stripe_connect_account_id": f"acct_{uuid.uuid4().hex[:14]}", "stripe_connect_status": "pending"}
    db.users.insert_one({"id": uid, "email": f"{uid}@fixtures.equinesync.invalid", "role": "veterinarian",
                         "full_name": "Dr. Payee", "barn_id": barn, "account_status": "active", "role_status": "active",
                         "email_verified": True, "minor_status": "adult", **(account if kind == "individual" else {})})
    if kind == "practice":
        attestation = {"full_name": "Dr. Payee", "title": "Owner", "attested_at": "2026-12-01T00:00:00+00:00"}
        db.provider_practices.insert_one({"id": pid, "name": "Payee Practice", "category": "veterinary", **account,
                                          "authorized_representative": {"user_id": uid, **attestation}})
        db.provider_practice_memberships.insert_one({"id": f"m-{pid}", "practice_id": pid, "user_id": uid,
                                                     "role": "owner", "status": "active", "attestation": attestation})
    target, rows = (uid, db.users) if kind == "individual" else (pid, db.provider_practices)
    url = f"/api/admin/billing/kyc/accounts/{kind}/{target}"
    own = "/api/service-provider/connect/status" if kind == "individual" else \
        f"/api/service-provider/practices/{pid}/connect/status"
    signed_in = {"Authorization": f"Bearer {create_token(uid, 'veterinarian', barn)}"}

    def get(path, headers):
        r = client.get(path, headers=headers)
        assert r.status_code == 200, r.text
        return r.json()

    def post(verb, body):
        r = client.post(f"{url}/{verb}", json=body, headers={**admin, claims.HEADER: f"keeps-{uuid.uuid4().hex}"})
        assert r.status_code == 200, r.text
        return r.json()

    def give(eligibility):
        rows.update_one({"id": target}, {"$unset": {"payout_eligibility": ""}} if eligibility == "missing"
                        else {"$set": {"payout_eligibility": eligibility}})

    def detail():
        return {k: v for k, v in get(url, admin).items() if k not in ("reviews", "actions")}
    return SimpleNamespace(post=post, give=give, detail=detail, own=lambda: get(own, signed_in),
                           log=lambda: get(url, admin)["actions"], reviews=lambda: get(url, admin)["reviews"], row=lambda: rows.find_one({"id": target}))


@pytest.mark.parametrize("start", [None, "missing"], ids=["null", "missing"])
def test_a_review_leaves_an_account_with_no_eligibility_reading_as_it_did(payee, start):
    payee.give(start)
    detail, own, row = payee.detail(), payee.own(), payee.row()
    assert (own["payout_eligibility"]["status"], own["payout_eligibility"]["next_action"]) == (
        kyc.ONBOARDING, "finish_onboarding")
    entry = payee.post("review", REVIEW)["action"]
    assert payee.own() == own
    assert payee.detail() == detail
    assert payee.row() == row
    assert payee.log() == [entry]  # the review is still on record


@pytest.mark.parametrize("start", [None, "missing"], ids=["null", "missing"])
def test_a_hold_and_its_lift_after_that_review_end_at_onboarding(payee, start):
    payee.give(start)
    payee.post("review", REVIEW)
    assert payee.post("override", {"action": "hold", "reason": "Identity report"})["status"] == kyc.ADMIN_HOLD
    payee.post("override", {"action": "lift", "reason": "Cleared"})
    assert payee.own()["payout_eligibility"]["status"] == payee.detail()["status"] == kyc.ONBOARDING


def test_an_account_with_an_eligibility_names_the_review_and_keeps_its_status(payee):
    payee.give(kyc.build_eligibility({"id": "acct_1", "details_submitted": True, "charges_enabled": True,
                                      "payouts_enabled": True}))
    own, before = payee.own(), payee.row()["payout_eligibility"]
    entry = payee.post("review", REVIEW)["action"]
    assert payee.row()["payout_eligibility"] == {**before, "last_admin_action_id": entry["id"]}
    assert payee.own() == own and own["payout_eligibility"]["status"] == kyc.ELIGIBLE


def test_a_review_writes_its_own_records_and_notifies_no_one(payee, isolated_app_database, monkeypatch):
    """The billing page says a review changes nothing at Stripe and notifies no one. Mail and Stripe are both given
    what they need to be called here, so a call would be seen."""
    import socket

    import mailer
    import stripe

    db, calls, real = isolated_app_database, [], socket.getaddrinfo

    async def send(*args, **kwargs):
        calls.append(("mail", args, kwargs.get("subject")))
        return {"status": "sent", "id": "re_1"}

    def stripe_called(*args, **kwargs):
        calls.append(("stripe",))
        raise AssertionError("Stripe was called")

    def resolve(host, *args, **kwargs):
        if host not in ("localhost", "127.0.0.1", "::1"):
            calls.append(("network", host))
            raise OSError("no network in this test")
        return real(host, *args, **kwargs)

    monkeypatch.setenv("STRIPE_API_KEY", "not-a-key")
    monkeypatch.setattr(kyc, "external_notifications_enabled", lambda: True)
    monkeypatch.setattr(mailer, "send", send)
    monkeypatch.setattr(stripe, "StripeClient", stripe_called)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    payee.give(kyc.build_eligibility({"id": "acct_1", "details_submitted": True, "charges_enabled": True,
                                      "payouts_enabled": True}))
    payee.log()  # the same reads have already been made once before the copy below is taken

    def rows():
        return {name: {row["_id"]: row for row in db[name].find()} for name in db.list_collection_names()}
    before, me = rows(), payee.row()["_id"]
    for outcome in ("cleared", "needs_follow_up", "escalate"):
        payee.post("review", {**REVIEW, "outcome": outcome})
    after = rows()
    written = {name for name in after if after[name].keys() != before.get(name, {}).keys()}
    edited = {(name, row_id, field) for name, stored in before.items() for row_id, old in stored.items()
              for new in [after[name].get(row_id, {})] for field in {*old, *new} if old.get(field) != new.get(field)}
    assert calls == []
    assert len(after["provider_kyc_reviews"]) == 3
    assert written == {"provider_kyc_reviews", "billing_actions", "audit_log", "admin_action_claims", "admin_action_keys"}
    # of the rows that were already there: the payee's names the review, and the admin's own session says when it was last used
    assert {(row_id, field) for name, row_id, field in edited if name != "privileged_sessions"} == {(me, "payout_eligibility")}
    assert {field for name, _, field in edited if name == "privileged_sessions"} <= {"last_activity_at"}
    was, now = (found["payout_eligibility"] for found in (next(stored[me] for stored in copy.values() if me in stored)
                                                          for copy in (before, after)))
    assert {k for k in {*was, *now} if was.get(k) != now.get(k)} == {"last_admin_action_id"}


def test_the_reviews_are_listed_newest_first(payee):
    for note in ("first look", "second look", "third look"):
        payee.post("review", {**REVIEW, "note": note})
    assert [(r["note"], r["status_at_review"], r["reviewed_by_platform_role"]) for r in payee.reviews()] == [
        (note, payee.detail()["status"], "super_admin")
        for note in ("third look", "second look", "first look")]
