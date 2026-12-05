"""#1758: the provider's direct refund takes the caller's request id and answers a resend from the first result.

`POST /api/service-provider/invoices/{invoice_id}/refund` took no key from its caller: each call claimed the invoice
under a fresh request id, so Stripe's idempotency key (`provider-refund:<claim id>`) was new each time, and the same
partial refund sent twice (a double press, a retry after a timeout) refunded twice. Only the remaining balance stopped
a repeat, which is why a repeated full refund was refused and a repeated partial one was not (#1756, PR #1757).

Now the body takes an optional `request_id`, by the same rule as the editor-command path's (6 to 128 characters of
letters, digits, `_` and `-`). The claim is made under it, so its id, and Stripe's key, are the same for a resend:
- a resend after the refund completed is answered from the first result, its ledger row and its status, with no second
  Stripe refund and no second row;
- a resend while the first is still held (Stripe's answer not yet a success) is refused, with no second Stripe call;
- the same request id with another amount is refused: it names another refund;
- another request id is another refund, as is a refund sent with no request id (today's behaviour, pinned in
  `test_provider_refund_answers_its_row`).

The caller's request id is kept in its own namespace on the claim (`direct:<request id>`). The editor-command path finds
a completed effect by its command's request id and the provider alone, not by invoice, to settle a command whose answer
was lost; without the namespace, a direct refund under the same id on another invoice would settle that command
(the independent review of #1765). The separator is a colon, which an editor request id can never contain
(`^[A-Za-z0-9_-]+$`), so no editor id, however chosen, equals a direct one (the second review of #1765). An editor
command's own claim keeps the editor's id.

On real MongoDB, with Stripe stood in for."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
for p in (BACKEND, BACKEND / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_onboarding_recovery_commands import run_db  # noqa: E402
from test_provider_refund_answers_its_row import (  # noqa: E402
    INVOICE, PAID_CENTS, REFUND, _Refund, _client, _keys, _paid_invoice, _setup,
)

REQUEST = "refund-req-1758-a"


def _body(request_id=REQUEST, amount=2500):
    return {"reason": "Issue 1758 test", **({"amount_cents": amount} if amount else {}),
            **({"request_id": request_id} if request_id else {})}


@pytest.mark.requires_mongo
def test_the_same_partial_refund_sent_twice_refunds_once_and_both_answers_carry_the_first_row(_require_mongo, monkeypatch):
    audits, stripe = _setup(monkeypatch)

    async def check(db):
        await db.provider_invoices.insert_one(_paid_invoice())
        async with _client(db) as c:
            first = await c.post(REFUND, json=_body())
            again = await c.post(REFUND, json=_body())
        assert (first.status_code, again.status_code) == (200, 200), (first.text[:300], again.text[:300])
        one, two = first.json(), again.json()
        assert "_id" not in set(_keys(two)), two
        assert len(stripe.calls) == 1
        assert two["action"] == one["action"]
        assert (two["stripe_refund_id"], two["amount_cents"], two["status"]) == (one["stripe_refund_id"], 2500, "paid")
        assert two.get("replayed") is True and not one.get("replayed")
        rows = await db.provider_billing_actions.find({"invoice_id": INVOICE}, {"_id": 0}).to_list(10)
        assert rows == [one["action"]]
        assert one["action"]["request_id"] == REQUEST
        invoice = await db.provider_invoices.find_one({"id": INVOICE}, {"_id": 0})
        assert (invoice["refunded_amount_cents"], invoice["financial_effect"]) == (2500, None)
        assert [e["request_id"] for e in invoice["financial_effects"]] == ["direct:" + REQUEST]
        assert audits == ["provider_invoice.refund"]

    run_db(check)


@pytest.mark.requires_mongo
def test_a_full_refund_resent_with_its_request_id_is_answered_from_the_first_result(_require_mongo, monkeypatch):
    """Without a request id the same full refund again is refused (nothing is left to refund). With one, the resend is
    the same request, so it is answered as the first was."""
    audits, stripe = _setup(monkeypatch)

    async def check(db):
        await db.provider_invoices.insert_one(_paid_invoice())
        async with _client(db) as c:
            first = await c.post(REFUND, json=_body(amount=None))
            again = await c.post(REFUND, json=_body(amount=None))
        assert (first.status_code, again.status_code) == (200, 200), (first.text[:300], again.text[:300])
        assert len(stripe.calls) == 1
        assert again.json()["action"] == first.json()["action"]
        assert (again.json()["status"], again.json()["amount_cents"]) == ("refunded", PAID_CENTS)
        assert await db.provider_billing_actions.count_documents({"invoice_id": INVOICE}) == 1
        assert audits == ["provider_invoice.refund"]

    run_db(check)


@pytest.mark.requires_mongo
def test_another_request_id_for_the_same_amount_is_a_second_refund(_require_mongo, monkeypatch):
    audits, stripe = _setup(monkeypatch)

    async def check(db):
        await db.provider_invoices.insert_one(_paid_invoice())
        async with _client(db) as c:
            first = await c.post(REFUND, json=_body("refund-req-1758-a"))
            again = await c.post(REFUND, json=_body("refund-req-1758-b"))
        assert (first.status_code, again.status_code) == (200, 200), (first.text[:300], again.text[:300])
        assert [call["params"]["amount"] for call in stripe.calls] == [2500, 2500]
        keys = [call["options"]["idempotency_key"] for call in stripe.calls]
        assert keys[0] != keys[1], keys
        assert first.json()["action"]["id"] != again.json()["action"]["id"]
        assert not again.json().get("replayed")
        assert await db.provider_billing_actions.count_documents({"invoice_id": INVOICE}) == 2
        invoice = await db.provider_invoices.find_one({"id": INVOICE}, {"_id": 0})
        assert invoice["refunded_amount_cents"] == 5000
        assert audits == ["provider_invoice.refund", "provider_invoice.refund"]

    run_db(check)


@pytest.mark.requires_mongo
def test_the_same_request_id_with_another_amount_is_refused(_require_mongo, monkeypatch):
    audits, stripe = _setup(monkeypatch)

    async def check(db):
        await db.provider_invoices.insert_one(_paid_invoice())
        async with _client(db) as c:
            first = await c.post(REFUND, json=_body(amount=2500))
            again = await c.post(REFUND, json=_body(amount=3000))
        assert (first.status_code, again.status_code) == (200, 409), (first.text[:300], again.text[:300])
        assert "request id" in again.json()["detail"]
        assert len(stripe.calls) == 1
        assert await db.provider_billing_actions.count_documents({"invoice_id": INVOICE}) == 1
        invoice = await db.provider_invoices.find_one({"id": INVOICE}, {"_id": 0})
        assert invoice["refunded_amount_cents"] == 2500
        assert audits == ["provider_invoice.refund"]

    run_db(check)


@pytest.mark.requires_mongo
def test_a_resend_while_the_first_is_still_held_makes_no_second_stripe_call(_require_mongo, monkeypatch):
    """Stripe answers the first call with a refund that is not yet a success, so the invoice stays held by its claim
    (as today: the operator checks the saved action). A resend with the same request id is refused while it is held,
    and Stripe is asked once."""
    audits, stripe = _setup(monkeypatch)

    def pending(params, options=None):
        stripe.calls.append({"params": params, "options": options or {}})
        return _Refund({"id": "re_test_1758_pending", "amount": params.get("amount"), "status": "pending"})

    stripe.create = pending

    async def check(db):
        await db.provider_invoices.insert_one(_paid_invoice())
        async with _client(db) as c:
            first = await c.post(REFUND, json=_body())
            again = await c.post(REFUND, json=_body())
        assert (first.status_code, again.status_code) == (409, 409), (first.text[:300], again.text[:300])
        assert len(stripe.calls) == 1
        invoice = await db.provider_invoices.find_one({"id": INVOICE}, {"_id": 0})
        held = invoice["financial_effect"]
        assert (held["kind"], held["state"], held["request_id"]) == ("refund", "pending", "direct:" + REQUEST)
        assert invoice["refunded_amount_cents"] == 0
        assert await db.provider_billing_actions.count_documents({"invoice_id": INVOICE}) == 0
        assert audits == []

    run_db(check)


@pytest.mark.requires_mongo
@pytest.mark.parametrize("editor_id", [REQUEST, "direct-" + REQUEST], ids=["the same id", "an id that starts direct-"])
def test_a_direct_refund_is_never_found_by_the_editor_paths_recovery_of_the_same_request_id(_require_mongo, monkeypatch,
                                                                                             editor_id):
    """The editor-command path settles a command whose answer was lost by finding a completed effect of the command's
    kind and request id, made by the same provider, on any of the provider's invoices
    (`core/finance_editor_commands.py`, `reconcile`). A direct refund under REQUEST must not be that effect, for an
    editor command under REQUEST or under any id a client could choose, "direct-" + REQUEST included. This runs the
    same query the editor path runs."""
    audits, stripe = _setup(monkeypatch)

    async def check(db):
        await db.provider_invoices.insert_one(_paid_invoice())
        async with _client(db) as c:
            r = await c.post(REFUND, json=_body())
        assert r.status_code == 200, r.text[:300]
        provider = (await db.provider_invoices.find_one({"id": INVOICE}, {"_id": 0}))["provider_user_id"]
        found = await db.provider_invoices.find_one({"provider_user_id": provider, "financial_effects": {"$elemMatch": {
            "request_id": editor_id, "actor_id": provider, "kind": "refund", "state": "completed"}}}, {"_id": 0, "id": 1})
        assert found is None, found
        assert len(stripe.calls) == 1

    run_db(check)


@pytest.mark.requires_mongo
def test_an_editor_commands_refund_is_claimed_under_the_editor_commands_own_request_id(_require_mongo, monkeypatch):
    """Through the editor-command path the route runs with `request.state.editor_request_id` set, and the command sets
    the body's `request_id` to the same id (`core/finance_editor_commands.py`, `execute`). The claim is made under the
    editor's id, unchanged, so the editor path's own recovery (by that id) still finds the refund it ran."""
    from fastapi import FastAPI, Request
    import httpx
    from routes.service_provider_payments import build_router
    from test_provider_refund_answers_its_row import PROVIDER

    audits, stripe = _setup(monkeypatch)
    editor_id = "editor-1758-command"

    async def check(db):
        await db.provider_invoices.insert_one(_paid_invoice())

        async def current():
            return dict(PROVIDER)

        app = FastAPI()

        @app.middleware("http")
        async def as_an_editor_command(request: Request, call_next):
            request.state.editor_request_id = editor_id
            return await call_next(request)

        app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            r = await c.post(REFUND, json=_body(request_id=editor_id))
        assert r.status_code == 200, r.text[:300]
        invoice = await db.provider_invoices.find_one({"id": INVOICE}, {"_id": 0})
        assert [e["request_id"] for e in invoice["financial_effects"]] == [editor_id]
        found = await db.provider_invoices.find_one({"provider_user_id": PROVIDER["id"], "financial_effects": {"$elemMatch": {
            "request_id": editor_id, "actor_id": PROVIDER["id"], "kind": "refund", "state": "completed"}}}, {"_id": 0, "id": 1})
        assert found == {"id": INVOICE}
        assert len(stripe.calls) == 1

    run_db(check)


@pytest.mark.parametrize("request_id", ["short", "x" * 129, "has space", "dots.are.out"])
def test_a_request_id_outside_the_editor_rule_is_refused_before_anything(monkeypatch, request_id):
    """The same rule as the editor-command path's request id: 6 to 128 characters of letters, digits, `_` and `-`.
    Refused by the body's own check, before the route reads the invoice."""
    from fastapi.testclient import TestClient
    from fastapi import FastAPI
    from routes.service_provider_payments import build_router

    class _Refused:
        def __getattr__(self, name):
            raise AssertionError(f"the database was read ({name}) for a request id the body refuses")

    async def current():
        return {"id": "vet-1758", "role": "veterinarian", "barn_id": "barn-1758"}

    app = FastAPI()
    app.include_router(build_router(db=_Refused(), get_current_user=current), prefix="/api")
    r = TestClient(app).post(REFUND, json=_body(request_id=request_id))
    assert r.status_code == 422, r.text[:300]
