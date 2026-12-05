"""#1734: six admin billing writes answer 200 with the rows they wrote, on real MongoDB.

Each handler below inserts a ledger row into `billing_actions` (the KYC review also a review row) and answers with it.
PyMongo stamps a dict it inserts with an ObjectId `_id`, in place, and FastAPI can't encode an ObjectId, so each
answered 500 after its write had landed. The fix inserts a copy, as `_log_action` already does, so the dict answered
is not the one the driver stamped.

These run every handler on a real MongoDB and check each answer. Most other tests of these routes run on fake
databases that store a copy of what they are given and add no `_id`, so they could not see it:
- `test_provider_fee_tier_assignment._Collection` (the provider fee tier);
- `test_barn_invoice_payments._Collection`, through `test_barn_platform_fee._DB` (the barn platform fee);
- `test_provider_kyc_eligibility._Coll`, also under `test_provider_practices` and `test_provider_practice_payee` (the
  KYC review, override and resync, and the practice fee tier).
`test_platform_authority_h3` ran four of them on real MongoDB, but read each write's effect from its target and let a
500 through; it now asks an allowed caller's write for a 200 too.

They also pin what a second identical request does, since a 500 invited one."""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Dict

import httpx
import pytest
from fastapi import FastAPI

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from audit_test_support import fake_audit_store  # noqa: E402
from core import audit  # noqa: E402
from privileged_session_support import proven_verdict  # noqa: E402
from test_onboarding_recovery_commands import run_db  # noqa: E402

REASON = "Issue 1734 test"
TRAINER = "trainer-1734"
PRACTICE = "practice-1734"
BARN = "barn-1734"
ACCOUNT = "acct_1734"
# A stamp no clock gives today: set between two resyncs, so the second one's write shows without the clock having moved.
OLD_STAMP = "2000-01-01T00:00:00+00:00"

FOUNDER = {"id": "founder-1734", "email": "founder-1734@fixtures.equinesync.invalid", "full_name": "Founder",
           "role": "admin", "barn_id": "home-barn", "account_status": "active", "role_status": "active",
           "birthdate": "1980-01-01", "platform_role": "super_admin"}

KYC = f"/api/admin/billing/kyc/accounts/individual/{TRAINER}"

# name: (method, path, body, the ledger row's query, the audit action it records)
WRITES: Dict[str, tuple] = {
    "provider fee tier": ("PUT", f"/api/admin/billing/providers/{TRAINER}/fee-tier",
                          {"tier": "standard", "reason": REASON},
                          {"action": "fee_tier.assign", "provider_user_id": TRAINER}, "admin.billing.fee_tier.assign"),
    "practice fee tier": ("PUT", f"/api/admin/billing/practices/{PRACTICE}/fee-tier",
                          {"tier": "standard", "reason": REASON},
                          {"action": "fee_tier.assign", "practice_id": PRACTICE}, "admin.billing.fee_tier.assign"),
    "KYC review": ("POST", f"{KYC}/review", {"outcome": "cleared", "note": REASON},
                   {"action": "kyc.review", "provider_user_id": TRAINER}, "admin.billing.kyc.review"),
    "KYC override": ("POST", f"{KYC}/override", {"action": "hold", "reason": REASON},
                     {"action": "kyc.override.hold", "provider_user_id": TRAINER}, "admin.billing.kyc.override.hold"),
    "KYC resync": ("POST", f"{KYC}/resync", {"reason": REASON},
                   {"action": "kyc.resync", "provider_user_id": TRAINER}, "admin.billing.kyc.resync"),
    "barn platform fee": ("PUT", f"/api/admin/billing/barns/{BARN}/platform-fee", {"mode": "waived", "reason": REASON},
                          {"action": "barn_platform_fee.assign", "barn_id": BARN},
                          "admin.billing.barn_platform_fee.assign"),
}


class _Account(dict):
    def to_dict(self):
        return dict(self)


class _Stripe:
    """A platform client whose one call, accounts.retrieve, answers a verified account. Nothing reaches Stripe."""

    def __init__(self):
        self.v1 = self
        self.accounts = self
        self.reads = []

    def retrieve(self, account_id, *args, **kwargs):
        self.reads.append(account_id)
        return _Account({"id": account_id, "details_submitted": True, "charges_enabled": True,
                         "payouts_enabled": True,
                         "requirements": {"currently_due": [], "past_due": [], "eventually_due": [],
                                          "pending_verification": [], "errors": [], "disabled_reason": None,
                                          "current_deadline": None}})


def _setup(monkeypatch):
    """Today's gates (the matrix switch off), the practice accounts and the KYC resync on, Stripe stood in for with no
    key set, and audit rows recorded here."""
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    monkeypatch.setenv("PROVIDER_PRACTICE_ACCOUNTS_ENABLED", "1")
    monkeypatch.setenv("FINANCE_FEATURES", "connect_resync")
    stripe = _Stripe()
    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda *a, **k: stripe)
    audits = []

    async def record(**kwargs):
        audits.append(kwargs.get("action"))

    async def record_denial_awaited(*args, **kwargs):
        audits.append("denied")

    # P01-E2: the five writes other than the resync run under the action runner, whose audit is fail-closed
    # (core.audit.required_action). An acknowledging store, and each action recorded once here by its outcome row
    # (the intent row precedes it; a write that changes nothing is refused before its intent and records neither).
    fake_audit_store(monkeypatch)

    async def record_required(**kwargs):
        kwargs.pop("_db", None)
        kwargs.pop("entry_id", None)
        if not kwargs["action"].endswith(".intent"):
            audits.append(kwargs["action"])
        return audit.build_entry(**kwargs)

    monkeypatch.setattr("core.audit.record", record)
    monkeypatch.setattr("core.audit.record_required", record_required)
    monkeypatch.setattr("core.audit.record_denial_awaited", record_denial_awaited)
    return audits, stripe


async def _seed(db):
    await db.users.insert_one(dict(FOUNDER))
    await db.users.insert_one({"id": TRAINER, "role": "trainer", "full_name": "Trainer 1734",
                               "email": f"{TRAINER}@fixtures.equinesync.invalid", "stripe_connect_account_id": ACCOUNT})
    await db.provider_practices.insert_one({"id": PRACTICE, "name": "Practice 1734", "legal_name": "Practice 1734 LLC",
                                            "category": "veterinary"})
    await db.barns.insert_one({"id": BARN, "name": "Barn 1734", "status": "active"})


def _client(db):
    from routes import admin_billing_actions

    async def current():
        return {**FOUNDER, "_privileged_session": proven_verdict()}

    app = FastAPI()
    app.include_router(admin_billing_actions.build_router(db=db, get_current_user=current), prefix="/api")
    # A handler that raises after its write is answered 500 here, as in production, rather than raised into the test.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)

    async def keyed(request):
        # P01-E2: each write runs under the action runner, which needs an Idempotency-Key. Every request here is a new
        # action, so each gets its own key (a resend under the same key would be answered from its claim instead).
        if request.method != "GET":
            request.headers["Idempotency-Key"] = "w1734-" + uuid.uuid4().hex[:12]

    return httpx.AsyncClient(transport=transport, base_url="http://test", event_hooks={"request": [keyed]})


def _keys(value):
    """Every key anywhere in an answer."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from _keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _keys(inner)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("name", list(WRITES))
def test_each_write_answers_200_with_the_row_it_wrote_once(_require_mongo, monkeypatch, name):
    method, path, body, ledger, audit_action = WRITES[name]
    audits, stripe = _setup(monkeypatch)

    async def check(db):
        await _seed(db)
        async with _client(db) as c:
            r = await c.request(method, path, json=body)
        assert r.status_code == 200, (name, r.status_code, r.text[:300])
        answer = r.json()
        assert "_id" not in set(_keys(answer)), answer
        assert await db.billing_actions.count_documents(ledger) == 1
        assert answer["action"] == await db.billing_actions.find_one(ledger, {"_id": 0})
        assert [a for a in audits if a.startswith("admin.billing.")] == [audit_action]
        assert stripe.reads == ([ACCOUNT] if name == "KYC resync" else [])
        if name == "KYC review":
            assert await db.provider_kyc_reviews.count_documents({"user_id": TRAINER}) == 1
            assert answer["review"] == await db.provider_kyc_reviews.find_one({"user_id": TRAINER}, {"_id": 0})
            assert answer["action"]["review_id"] == answer["review"]["id"]

    run_db(check)


# A second identical request: the fee tiers and the platform fee find their terms already in place, and the hold finds
# the account already on hold, so each answers a no-op, leaving the ledger, the audit and the target's row as the first
# left them. The resync reads Stripe again, writes the account's eligibility again from that answer (checked here by the
# `stripe_connect_updated_at` it writes over the one set between the two), and writes a second ledger row and audit
# row. The KYC review is below.
REPEATS = {"provider fee tier": True, "practice fee tier": True, "KYC override": True, "barn platform fee": True,
           "KYC resync": False}
# The row each write changes.
TARGETS = {"provider fee tier": ("users", TRAINER), "practice fee tier": ("provider_practices", PRACTICE),
           "KYC override": ("users", TRAINER), "barn platform fee": ("barns", BARN), "KYC resync": ("users", TRAINER)}


@pytest.mark.requires_mongo
@pytest.mark.parametrize("name", list(REPEATS))
def test_a_repeat_of_each_write_answers_200_and_writes_what_it_says(_require_mongo, monkeypatch, name):
    method, path, body, ledger, audit_action = WRITES[name]
    noop = REPEATS[name]
    collection, target_id = TARGETS[name]
    audits, stripe = _setup(monkeypatch)

    async def check(db):
        await _seed(db)
        async with _client(db) as c:
            first = await c.request(method, path, json=body)
            between = await db[collection].find_one({"id": target_id}, {"_id": 0})
            if not noop:
                await db.users.update_one({"id": TRAINER}, {"$set": {"stripe_connect_updated_at": OLD_STAMP}})
            again = await c.request(method, path, json=body)
        assert (first.status_code, again.status_code) == (200, 200), (name, first.text[:300], again.text[:300])
        assert "_id" not in set(_keys(again.json())), again.json()
        rows = await db.billing_actions.find(ledger, {"_id": 0}).to_list(10)
        after = await db[collection].find_one({"id": target_id}, {"_id": 0})
        if noop:
            assert again.json().get("noop") is True and "action" not in again.json(), again.json()
            assert rows == [first.json()["action"]]
            assert [a for a in audits if a.startswith("admin.billing.")] == [audit_action]
            assert after == between
        else:
            assert again.json()["changed"] is False and stripe.reads == [ACCOUNT, ACCOUNT]
            ids = sorted([first.json()["action"]["id"], again.json()["action"]["id"]])
            assert sorted(row["id"] for row in rows) == ids
            assert first.json()["action"]["id"] != again.json()["action"]["id"]
            assert [a for a in audits if a.startswith("admin.billing.")] == [audit_action, audit_action]
            assert after["stripe_connect_updated_at"] not in (None, OLD_STAMP), after

    run_db(check)


@pytest.mark.requires_mongo
def test_a_repeated_kyc_review_records_a_second_review_and_answers_200_for_each(_require_mongo, monkeypatch):
    """The retry the 500 invited. Before the fix the first review was saved and answered 500, so an operator who sent
    it again recorded a second review of the same look. Now the first answers 200 with its review. A resend under a new
    Idempotency-Key (P01-E2) is a new action, so it records a second review and ledger row; this pins that, and is not a
    decision that a resend should record a second review. Each answer carries its own review and
    ledger row, the account names the second as its last admin action, and the account's detail lists both reviews and
    both ledger rows."""
    method, path, body, ledger, audit_action = WRITES["KYC review"]
    audits, _stripe = _setup(monkeypatch)

    async def check(db):
        await _seed(db)
        async with _client(db) as c:
            first = await c.request(method, path, json=body)
            again = await c.request(method, path, json=body)
            detail = await c.get(KYC)
        assert (first.status_code, again.status_code, detail.status_code) == (200, 200, 200), (
            first.text[:300], again.text[:300], detail.text[:300])
        one, two = first.json(), again.json()
        assert one["review"]["id"] != two["review"]["id"] and one["action"]["id"] != two["action"]["id"]
        assert await db.provider_kyc_reviews.count_documents({"user_id": TRAINER}) == 2
        assert await db.billing_actions.count_documents(ledger) == 2
        trainer = await db.users.find_one({"id": TRAINER}, {"_id": 0})
        assert trainer["payout_eligibility"]["last_admin_action_id"] == two["action"]["id"]
        listed = [row["id"] for row in detail.json()["reviews"]]
        assert sorted(listed) == sorted([one["review"]["id"], two["review"]["id"]]), listed
        logged = [row["id"] for row in detail.json()["actions"] if row["action"] == "kyc.review"]
        assert sorted(logged) == sorted([one["action"]["id"], two["action"]["id"]]), logged
        assert [a for a in audits if a.startswith("admin.billing.")] == [audit_action, audit_action]

    run_db(check)
