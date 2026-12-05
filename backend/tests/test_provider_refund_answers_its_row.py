"""#1756: a provider's own refund answers 200 with the ledger row it wrote, on real MongoDB.

`POST /api/service-provider/invoices/{invoice_id}/refund` answers with the row `log_provider_billing_action` inserted
into `provider_billing_actions`. PyMongo stamps a dict it inserts with an ObjectId `_id`, in place, and FastAPI can't
encode an ObjectId, so the refund answered 500 after Stripe had refunded, the invoice was marked and its effect claim
was released. The fix inserts a copy, as #1755 (#1734) did for the admin billing writes, so the dict answered is not the
one the driver stamped.

The other tests of this route run on a fake database that stores a copy of what it is given and adds no `_id`, so they
could not see it: `test_provider_payment_refund_void._Collection` (through its `_FakeDB`), which
`test_provider_practice_payee` also uses for its refund test.

These run the route on a real MongoDB, with Stripe stood in for. They also pin what a repeat does, since a 500 invited
one: the same full refund again is refused before Stripe is called, and a second partial refund of the same amount sent
with no request id is a second Stripe refund under a new idempotency key. Since #1758 a caller's request id tells a
retry from a new partial refund (`test_provider_refund_request_id`); with none, nothing does."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi import FastAPI

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_onboarding_recovery_commands import run_db  # noqa: E402

PROVIDER = {"id": "vet-1756", "role": "veterinarian", "barn_id": "barn-1756", "email": "vet-1756@fixtures.equinesync.invalid",
            "full_name": "Dr. Vet 1756"}
INVOICE = "pinv-1756"
PAID_CENTS = 10000
REFUND = f"/api/service-provider/invoices/{INVOICE}/refund"


def _paid_invoice() -> Dict[str, Any]:
    return {"id": INVOICE, "barn_id": "barn-1756", "owner_id": "owner-1756", "provider_user_id": PROVIDER["id"],
            "provider_name": "Dr. Vet 1756", "horse_name": "Bella", "total": PAID_CENTS / 100, "status": "paid",
            "stripe_payment_intent_id": "pi_test_1756", "refunded_amount_cents": 0}


class _Refund(dict):
    def to_dict(self):
        return dict(self)


class _Stripe:
    """A platform client whose one call, refunds.create, answers a succeeded refund with an id of its own each time.
    It keeps every call's parameters and options, so a test can read the idempotency key. Nothing reaches Stripe."""

    def __init__(self):
        self.v1 = self
        self.refunds = self
        self.calls: List[Dict[str, Any]] = []

    def create(self, params, options=None):
        self.calls.append({"params": params, "options": options or {}})
        return _Refund({"id": f"re_test_1756_{len(self.calls)}", "amount": params.get("amount"), "status": "succeeded",
                        "payment_intent": params.get("payment_intent")})


def _setup(monkeypatch):
    """A test key (so the live gate is not met), Stripe stood in for, and audit rows recorded here."""
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_provider_1756")
    stripe = _Stripe()
    monkeypatch.setattr("routes.service_provider_payments.stripe_client", lambda *a, **k: stripe)
    audits: List[str] = []

    async def record(**kwargs):
        audits.append(kwargs.get("action"))

    monkeypatch.setattr("core.audit.record", record)
    return audits, stripe


def _client(db):
    from routes.service_provider_payments import build_router

    async def current():
        return dict(PROVIDER)

    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    # A handler that raises after its write is answered 500 here, as in production, rather than raised into the test.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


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
@pytest.mark.parametrize("amount, status", [(None, "refunded"), (2500, "paid")], ids=["full", "partial"])
def test_a_refund_answers_200_with_the_row_it_wrote_once(_require_mongo, monkeypatch, amount, status):
    audits, stripe = _setup(monkeypatch)
    body = {"reason": "Issue 1756 test", **({"amount_cents": amount} if amount else {})}
    refunded = amount or PAID_CENTS

    async def check(db):
        await db.provider_invoices.insert_one(_paid_invoice())
        async with _client(db) as c:
            r = await c.post(REFUND, json=body)
        assert r.status_code == 200, (r.status_code, r.text[:300])
        answer = r.json()
        assert "_id" not in set(_keys(answer)), answer
        assert (answer["status"], answer["amount_cents"], answer["stripe_refund_id"]) == (status, refunded, "re_test_1756_1")
        ledger = {"action": "refund", "invoice_id": INVOICE}
        assert await db.provider_billing_actions.count_documents(ledger) == 1
        assert answer["action"] == await db.provider_billing_actions.find_one(ledger, {"_id": 0})
        assert (answer["action"]["amount_cents"], answer["action"]["stripe_refund_id"]) == (refunded, "re_test_1756_1")
        invoice = await db.provider_invoices.find_one({"id": INVOICE}, {"_id": 0})
        assert (invoice["status"], invoice["refunded_amount_cents"], invoice["financial_effect"]) == (status, refunded, None)
        assert [call["params"]["amount"] for call in stripe.calls] == [refunded]
        assert audits == ["provider_invoice.refund"]

    run_db(check)


@pytest.mark.requires_mongo
def test_the_same_full_refund_again_is_refused_before_stripe_is_called(_require_mongo, monkeypatch):
    """The retry the 500 invited, for a full refund. The first refund marked the whole payment refunded, so nothing is
    left to refund: the second is refused (422) before a claim and before Stripe, and nothing else is written."""
    audits, stripe = _setup(monkeypatch)
    body = {"reason": "Issue 1756 test"}

    async def check(db):
        await db.provider_invoices.insert_one(_paid_invoice())
        async with _client(db) as c:
            first = await c.post(REFUND, json=body)
            between = await db.provider_invoices.find_one({"id": INVOICE}, {"_id": 0})
            again = await c.post(REFUND, json=body)
        assert (first.status_code, again.status_code) == (200, 422), (first.text[:300], again.text[:300])
        assert "remaining refundable balance (0 cents)" in again.json()["detail"]
        assert len(stripe.calls) == 1
        assert await db.provider_billing_actions.count_documents({"invoice_id": INVOICE}) == 1
        assert await db.provider_invoices.find_one({"id": INVOICE}, {"_id": 0}) == between
        assert audits == ["provider_invoice.refund"]

    run_db(check)


@pytest.mark.requires_mongo
def test_a_second_partial_refund_of_the_same_amount_is_a_second_stripe_refund(_require_mongo, monkeypatch):
    """The retry the 500 invited, for a partial refund sent with NO request id. This pins that behaviour; it is not a
    decision that a resend should refund again. With no request id from the caller, each request claims the invoice
    afresh under a new request id, so Stripe's idempotency key is new and Stripe refunds again. The only bound is the
    remaining balance. So before #1757, a provider who resent a partial refund after its 500 refunded the owner
    twice, and the books recorded both. A caller who sends a request id gets one refund for it however often it is
    sent (#1758, `test_provider_refund_request_id`)."""
    audits, stripe = _setup(monkeypatch)
    body = {"amount_cents": 2500, "reason": "Issue 1756 test"}

    async def check(db):
        await db.provider_invoices.insert_one(_paid_invoice())
        async with _client(db) as c:
            first = await c.post(REFUND, json=body)
            again = await c.post(REFUND, json=body)
        assert (first.status_code, again.status_code) == (200, 200), (first.text[:300], again.text[:300])
        assert "_id" not in set(_keys(again.json())), again.json()
        assert [call["params"]["amount"] for call in stripe.calls] == [2500, 2500]
        keys = [call["options"]["idempotency_key"] for call in stripe.calls]
        assert keys[0] != keys[1] and all(key.startswith("provider-refund:") for key in keys), keys
        assert (first.json()["stripe_refund_id"], again.json()["stripe_refund_id"]) == ("re_test_1756_1", "re_test_1756_2")
        rows = await db.provider_billing_actions.find({"invoice_id": INVOICE}, {"_id": 0}).to_list(10)
        assert sorted(row["id"] for row in rows) == sorted([first.json()["action"]["id"], again.json()["action"]["id"]])
        invoice = await db.provider_invoices.find_one({"id": INVOICE}, {"_id": 0})
        assert (invoice["status"], invoice["refunded_amount_cents"]) == ("paid", 5000)
        assert audits == ["provider_invoice.refund", "provider_invoice.refund"]

    run_db(check)
