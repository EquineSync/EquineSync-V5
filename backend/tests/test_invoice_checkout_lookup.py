"""FF-33-R001 PR 1: a barn-invoice checkout whose Stripe reply was lost.

The checkout route claims the invoice and then asks Stripe for a Checkout
Session. When that call raises, the claim stays held for good
(`test_invoice_financial_commands.py::test_lost_provider_response_is_durably_held_without_retry`).
An operator now asks Stripe which session, if any, the attempt made, and binds
exactly one matching session so its own webhooks finish the attempt.

Real loopback Mongo (PAYER_TEST_MONGO_URL); Stripe is always a fake that never
leaves the process. Behind FINANCE_FEATURES=checkout_lookup.
"""
import asyncio
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pymongo
import pytest
import stripe
from fastapi import FastAPI

from audit_test_support import capture_audit
from privileged_session_support import proven_verdict
from routes.admin_billing_actions import build_router as build_admin_router
from routes.barn_invoice_payments import build_router as webhook_router
from test_designated_adult_payers import accept, invoice, scenario
# Q33's sentence for a session paid at the bind, written out: the one for a session that may have been paid since
# shares its words (CodeRabbit on #1714), and a constant imported from the module would follow any change to them
# (mutant B09 survived that way).
PAID_Q33 = (" If its payment event can no longer be resent, settle the invoice from Stripe's record of the "
            "payment with the checkout settle step (FF-33-R001, Q33 on #1670).")
# And Q33's sentence for a session not paid at the bind, said as a possibility, written out for the same reason.
IF_PAID_Q33 = (" If Stripe now shows it as paid and its payment event can no longer be resent, settle the invoice "
               "from Stripe's record of the payment with the checkout settle step (FF-33-R001, Q33 on #1670).")

LOOKUP = "/api/admin/billing/invoices/{}/checkout-lookup"
BILLING_ADMIN = {"id": "billing-admin-1", "platform_role": "billing_admin", "role": "admin", "barn_id": "primary"}
REASON = {"reason": "Stripe timed out on the checkout; finding its session"}

# What the checkout route records on the invoice once Stripe answers with a session.
RECORD_FIELDS = (
    "stripe_destination_account_id", "platform_fee_cents", "platform_fee_bps", "platform_fee_cap_cents",
    "platform_fee_policy_mode", "platform_fee_policy_source", "platform_fee_status", "platform_fee_is_live",
    "platform_service_fee_cents", "buyer_price_cents", "discount_cents", "amount_charged_cents", "payment_rail",
    "settlement_status", "pricing_version",
)
# The checkout's payment guard sets these in memory before it records them; that result is lost with
# the request, so a bind keeps the invoice's stored values and the guard runs again on the next payment.
GUARD_FIELDS = ("guardian_guard_scope_reference", "guardian_guard_state_token")


class _Stripe:
    """Stands in for Stripe. `create` may make a session and then lose the reply;
    `list` pages the sessions that exist, newest first, as Stripe does."""

    def __init__(self, *, lose_reply=True, make_session=True):
        self.sessions, self.created, self.list_calls = [], [], []
        self.lose_reply, self.make_session = lose_reply, make_session
        self.list_error = None
        self.ignore_window = False  # a Stripe answer that disregards the `created` filter
        # PaymentIntents the payment webhook reads for a lookup-bound session (Q37 on #1670): one set here is served as
        # it is; any other is the destination charge the checkout asked for, paid to the account it named.
        self.intents, self.intent_reads, self.intent_error = {}, [], None
        self.v1 = self
        self.checkout = SimpleNamespace(sessions=SimpleNamespace(create=self._create, list=self._list))
        self.payment_intents = SimpleNamespace(retrieve=self._payment_intent)

    def _payment_intent(self, intent_id, params=None, options=None):
        self.intent_reads.append(intent_id)
        if self.intent_error:
            raise self.intent_error
        if intent_id in self.intents:
            return dict(self.intents[intent_id])
        asked = self.created[-1]["params"]["payment_intent_data"]
        return {"id": intent_id, "object": "payment_intent", "status": "succeeded",
                "transfer_data": dict(asked["transfer_data"]), "metadata": dict(asked["metadata"])}

    def add(self, **fields):
        now = int(time.time())
        row = {"id": f"cs_test_{len(self.sessions) + 1}", "object": "checkout.session", "mode": "payment",
               "currency": "usd", "status": "open", "payment_status": "unpaid", "created": now,
               "expires_at": now + 86400, "livemode": False, "metadata": {}, "payment_intent": None, **fields}
        self.sessions.append(row)
        return row

    def _create(self, params, options=None):
        self.created.append({"params": params, "options": options})
        if self.make_session:
            self.add(amount_total=params["line_items"][0]["price_data"]["unit_amount"],
                     metadata=dict(params["metadata"]))
        if self.lose_reply:
            raise stripe.APIConnectionError("Read timed out")
        return {"id": self.sessions[-1]["id"], "url": "https://checkout.stripe.com/c/test"}

    def _list(self, params=None, options=None):
        params = dict(params or {})
        self.list_calls.append(params)
        if self.list_error:
            raise self.list_error
        window = {} if self.ignore_window else (params.get("created") or {})
        rows = [s for s in sorted(self.sessions, key=lambda s: (-s["created"], s["id"]))
                if window.get("gte", 0) <= s["created"] <= window.get("lte", 10 ** 12)]
        if params.get("starting_after"):
            rows = rows[[r["id"] for r in rows].index(params["starting_after"]) + 1:]
        limit = params.get("limit", 10)
        return {"object": "list", "data": rows[:limit], "has_more": len(rows) > limit}


async def _setup(c, actors, actor, monkeypatch, fake, *, features="checkout_lookup", db=None):
    assignment = await accept(c, actors, actor, payer_user_id="mixed")
    actor["value"] = actors["mixed"]
    made = await c.post("/api/invoices", json=invoice(assignment))
    assert made.status_code == 200, made.text
    monkeypatch.setattr("routes.billing.stripe_client", lambda *_: fake)
    monkeypatch.setattr("routes.admin_billing_actions.stripe_client", lambda *a, **k: fake)
    monkeypatch.setattr("routes.barn_invoice_payments.stripe_client", lambda *a, **k: fake)  # Q37: its PaymentIntent read
    monkeypatch.setenv("STRIPE_API_KEY", "sk_test_no_provider")
    monkeypatch.setenv("FINANCE_FEATURES", features)
    monkeypatch.delenv("IDENTITY_FEATURES", raising=False)  # today's billing set, whatever the shell has (CodeRabbit)
    monkeypatch.delenv("STRIPE_BARN_INVOICE_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("STRIPE_BARN_INVOICE_CONNECT_WEBHOOK_SECRET", raising=False)
    return made.json(), assignment


async def _checkout(c, row, rail="card"):
    return await c.post(f"/api/invoices/{row['id']}/checkout", json={"payer_assignment_version": 1, "payment_rail": rail})


async def _lose_reply(c, db, row, rail="card", *, age_minutes=6):
    with pytest.raises(stripe.APIConnectionError):
        await _checkout(c, row, rail)
    if age_minutes:
        await _age(db, row, minutes=age_minutes)


async def _age(db, row, *, minutes):
    """Move the held claim's start back, as if the checkout request ended that long ago."""
    held = await db.invoices.find_one({"id": row["id"]})
    started = datetime.fromisoformat(held["financial_command"]["started_at"]) - timedelta(minutes=minutes)
    await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command.started_at": started.isoformat()}})
    await db.invoice_financial_commands.update_one({"_id": held["financial_command"]["id"]},
                                                   {"$set": {"started_at": started.isoformat()}})
    return started


def _admin(db, user=None):
    who = dict(user or BILLING_ADMIN)
    who.setdefault("_privileged_session", proven_verdict())

    async def current():
        return dict(who)
    app = FastAPI()
    app.include_router(build_admin_router(db=db, get_current_user=current), prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _hooks(db):
    app = FastAPI()
    app.include_router(webhook_router(db=db), prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _event(event_id, kind, session, row, **fields):
    return {"id": event_id, "type": kind, "data": {"object": {
        "id": session["id"], "object": "checkout.session", "metadata": {"equinesync_invoice_id": row["id"]},
        "currency": "usd", "amount_total": session.get("amount_total"), **fields}}}


async def _lookup(db, row, body=REASON, user=None):
    async with _admin(db, user) as admin:
        return await admin.post(LOOKUP.format(row["id"]), json=body)


def test_switched_off_the_lookup_is_absent_and_a_lost_reply_stays_held(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, features="", db=db)
        await _lose_reply(c, db, row)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 404, r.text
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["financial_command"]["state"] == "processing" and "session_id" not in stored["financial_command"]
        assert stored.get("stripe_checkout_session_id") is None
        assert fake.list_calls == [] and await db.billing_actions.count_documents({}) == 0
        assert (await _checkout(c, row)).status_code == 409  # still held, exactly as before this change
        assert len(fake.created) == 1
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("status", ["open", "complete", "expired", "not_recorded", "expired_row_without_payment_status"])
def test_a_lookup_again_says_what_an_unpaid_session_could_have_become(status):
    """CodeRabbit on #1714 and the seventh independent review: a lookup again answers from the bind's row, whose
    statuses are the session's when it was bound. An open, unpaid session may since have been paid or expired; a
    complete, unpaid one is a bank transfer, which settles or is returned; one already expired releases the invoice by
    its expiry event. None of them is spoken of as still to be paid."""
    from core import invoice_checkout_lookup as lookup_mod
    row = {"lookup_id": "lk_1", "session_id": "cs_1", "session_payment_status": "unpaid",
           "session_expires_at": 1_700_000_000}
    if status == "expired_row_without_payment_status":  # a row from before rows kept the payment status
        row.pop("session_payment_status")
        row["session_status"] = "expired"
    elif status != "not_recorded":
        row["session_status"] = status
    step = lookup_mod.already_bound(row, [])["next_step"]
    if status == "expired_row_without_payment_status":  # the eighth review: an expired session was never paid
        status = "expired"
        assert "may already be paid" not in step and lookup_mod.SETTLE_STEP not in step, step
    # The eleventh review: an open session may still be open, or have become a bank transfer since returned, so its
    # resend is asked only once it was paid, expired, settled or returned.
    asked = (" If it was paid or has expired, or completed as a bank transfer that has since settled or been returned, "
             "and the invoice still shows this attempt held, resend its events from Stripe.")
    want = {"open": "was open and unpaid when it was bound, so it may since have been paid or expired; its own webhooks "
                    "finish the attempt either way, as an expiry releases the invoice." + asked,
            "complete": "was complete but not yet paid when it was bound: a bank transfer, which "
                        "checkout.session.async_payment_succeeded settles or checkout.session.async_payment_failed "
                        "marks returned. If it has settled or been returned",
            "expired": "had already expired unpaid when it was bound, so its expiry event releases the invoice. If "
                       "the invoice still shows this attempt held, resend that event from Stripe.",
            "not_recorded": "was not paid when it was bound, so it may since have been paid or expired." + asked}[status]
    assert want in step, step
    assert "once the session is paid" not in step
    if status in ("complete", "expired"):
        assert "may since have been paid" not in step, step
    # Past Stripe's resend limits an expired session's invoice is released by the checkout release step (FF-33-R001
    # PR 5); any other may be paid, and the settle step follows instead (the review of the settle PR).
    release = " Past that, release the invoice with the checkout release step (FF-33-R001 PR 5, Q4 on #1670)."
    if status == "expired":
        assert release in step and "checkout settle step" not in step, step
    else:
        assert release not in step and "checkout settle step" in step, step
        # A complete session is a bank transfer: it is settled or returned, and cannot expire (the third review).
        held = (" If it was returned instead, and that event can no longer be resent, the invoice stays held."
                if status == "complete" else
                " If it expired instead, and that event can no longer be resent, release the invoice with the checkout "
                "release step (FF-33-R001 PR 5, Q4 on #1670); if it was returned instead, and that event can no longer "
                "be resent, the invoice stays held.")
        assert held in step, step


def test_every_answer_is_true_for_what_the_session_can_still_do():
    """The tenth independent review: each barn answer, at the bind and on a lookup again, read against what can still
    happen to the session. A record that could not be read is never said to show no unapplied delivery; Stripe's
    resend limits come only with a resend to make; a bank transfer still to settle is not taken for a lost event; and
    a row whose session was open or expired at the bind is never called possibly paid, whatever it kept."""
    import re
    from datetime import datetime, timezone
    from core import invoice_checkout_lookup as lookup_mod
    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    future, past = int(now.timestamp()) + 3600, int(now.timestamp()) - 3600
    resend_word = re.compile(r"\bresend\b")  # any instruction to resend, however worded (CodeRabbit on f308073c)
    wrong = []
    for status, expires, payments in (("open", future, ("unpaid",)), ("open", past, ("unpaid",)),
                                      ("complete", future, ("paid", "unpaid")), ("expired", past, ("unpaid",))):
        for payment in payments:
            for resend in (None, [], [{"id": "evt_a"}]):
                session = {"id": "cs_1", "status": status, "payment_status": payment, "expires_at": expires}
                answers = [("bind", payment, lookup_mod.bound_next_step(session, resend, now=now))]
                for kept in (payment, None):  # a row from before rows kept the payment status
                    row = {"lookup_id": "lk_1", "session_id": "cs_1", "session_status": status,
                           "session_expires_at": expires, **({"session_payment_status": kept} if kept else {})}
                    answers.append((f"again-{kept or 'not kept'}", kept, lookup_mod.already_bound(row, resend)["next_step"]))
                # A row from #1676, before rows kept the session's status or payment status (the eleventh review):
                # it may already be paid, and is answered so; it may as well have expired or been returned, so the
                # settle step is said as a possibility, beside what those leave (CodeRabbit on #1783).
                first = lookup_mod.already_bound({"lookup_id": "lk_1", "session_id": "cs_1", "session_expires_at": expires},
                                                 resend)["next_step"]
                if ("may already be paid" not in first or lookup_mod.SETTLE_STEP_IF_PAID not in first
                        or lookup_mod.UNPAID_PAST_LIMIT not in first):
                    wrong.append((("again-neither kept", resend), "a row that kept neither status is not called possibly paid"))
                answers.append(("again-neither kept", None, first))
                for fn, kept, text in answers:
                    case = (fn, status, payment, resend)
                    low, without_limit = text.lower(), text.replace(lookup_mod.RESEND_LIMIT, "")
                    if resend is None and "no unapplied delivery" in low:
                        wrong.append((case, "claims an unreadable record shows no unapplied delivery"))
                    # The webhook answers 200 to a delivery it records as not applied, so Stripe shows it delivered:
                    # with the record unreadable, the operator resends those too (CodeRabbit on f308073c).
                    if resend is None and ("shows as delivered" not in low or "any that failed" in low):
                        wrong.append((case, "an unreadable record's resend left to the deliveries Stripe shows failed"))
                    # Q33 on #1670: a session not paid at the bind may since have been paid; where its resend limits
                    # are named, the answer says what follows if its payment event can no longer be resent.
                    expired_then = fn != "again-neither kept" and status == "expired"
                    if (kept != "paid" and not expired_then and lookup_mod.RESEND_LIMIT in text
                            and lookup_mod.SETTLE_STEP not in text and lookup_mod.SETTLE_STEP_IF_PAID not in text):
                        wrong.append((case, "a session that may since have been paid is not told what follows past the limits"))
                    if lookup_mod.SETTLE_STEP_IF_PAID in text and (kept == "paid" or expired_then
                                                              or lookup_mod.SETTLE_STEP in text):
                        wrong.append((case, "a session paid, possibly paid, or expired at the bind told what follows if paid since"))
                    # Past the limits an expired session is released by the release step (FF-33-R001 PR 5): said
                    # outright for an expired session, and otherwise only of a session that expired (the reviews of the
                    # settle PR). It is never told to settle the invoice and, unconditionally, to release it.
                    if "checkout settle step" in text and lookup_mod.RELEASE_PAST_LIMIT in text:
                        wrong.append((case, "tells the operator to settle the invoice and to release it"))
                    if lookup_mod.SETTLE_STEP_IF_PAID in text and not (lookup_mod.UNPAID_PAST_LIMIT in text
                                                                     or lookup_mod.RETURNED_PAST_LIMIT in text):
                        wrong.append((case, "a session that may have expired or been returned omits that it stays held"))
                    # Complete and not known to be paid: a bank transfer, or, where the row kept no payment status,
                    # possibly one. Neither can expire (CodeRabbit on #1783).
                    complete_then = (status == "complete" and fn != "again-neither kept"
                                     and (payment != "paid" or fn == "again-not kept"))
                    if complete_then and lookup_mod.UNPAID_PAST_LIMIT in text:
                        wrong.append((case, "a bank transfer still to settle is told it may have expired"))
                    if (lookup_mod.SETTLE_STEP_IF_PAID in text and not complete_then
                            and lookup_mod.UNPAID_PAST_LIMIT not in text):  # the fourth review: both ways
                        wrong.append((case, "a session that may have expired is not told what follows its expiry"))
                    asked = bool(resend_word.search(without_limit.lower()))
                    if lookup_mod.RESEND_LIMIT in text and not asked:
                        wrong.append((case, "names the resend limits with no resend to make"))
                    if asked and lookup_mod.RESEND_LIMIT not in text:  # the eleventh review: both ways
                        wrong.append((case, "asks for a resend without Stripe's resend limits"))
                    if fn != "again-neither kept" and status == "open" and resend == []:
                        # Nothing is listed and the session may still be open: a resend is asked only once something
                        # has happened to it, and a lookup again names a bank transfer since returned. Whole words, so
                        # "unpaid" is no such condition (the twelfth review).
                        asking = [s for s in without_limit.lower().split(". ") if resend_word.search(s)]
                        if [s for s in asking if not re.search(r"\b(paid|settled|returned|expired)\b", s)]:
                            wrong.append((case, "asks an open session with nothing listed for a resend unconditionally"))
                        if fn.startswith("again") and "returned" not in low:
                            wrong.append((case, "an open session asked about again omits a bank transfer since returned"))
                        # A barn expiry releases the invoice, so its lost event is asked for (the twelfth review).
                        if fn.startswith("again") and not any(re.search(r"\bexpired\b", s) for s in asking):
                            wrong.append((case, "an open session asked about again is not asked for its expiry event"))
                    # Past its expiry time, an open session may still have been completed first: the barn's answer
                    # says so, as the provider's does (the fourteenth review), beside what follows if it was paid.
                    if (fn == "bind" and status == "open" and expires == past and not resend
                            and "unless it was completed first" not in low):
                        wrong.append((case, "an open session past its expiry time said to be released whatever came first"))
                    if status == "complete" and payment == "unpaid" and kept:
                        if "bank transfer" not in low or "returned" not in low:
                            wrong.append((case, "a bank transfer still to settle is not named as one"))
                        if resend == [] and "settled or been returned" not in low:
                            wrong.append((case, "asks for a resend before the transfer has settled or been returned"))
                    if (fn != "again-neither kept" and status in ("open", "expired")
                            and ("may already be paid" in low or lookup_mod.SETTLE_STEP in text)):
                        wrong.append((case, "a session open or expired at the bind called possibly paid"))
    assert not wrong, wrong


def test_a_server_without_a_stripe_key_answers_503_and_changes_nothing(monkeypatch):
    """CodeRabbit on #1714: with the switch on but no Stripe key configured, the barn lookup answers 503 before anything
    is looked up or written, never an unhandled error; the checkout stays held."""
    from core.stripe_client import stripe_client as real_client

    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        monkeypatch.setattr("routes.admin_billing_actions.stripe_client", real_client)
        monkeypatch.delenv("STRIPE_API_KEY", raising=False)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 503 and "Stripe is not configured" in r.text, r.text
        assert await db.billing_actions.count_documents({}) == 0
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("switches, opens", [("provider_checkout_lookup", False),
                                             ("checkout_lookup,provider_checkout_lookup", True)],
                         ids=["provider_switch_only", "both"])
def test_the_barn_lookup_answers_to_its_own_switch_only(monkeypatch, switches, opens):
    """Q36 on #1714: the barn lookup keeps FINANCE_FEATURES=checkout_lookup and never reads the provider route's
    switch, so switching on one surface never opens the other (FD-2026-09-20-13)."""
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, features=switches, db=db)
        await _lose_reply(c, db, row)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        if opens:
            assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
            return
        assert r.status_code == 404, r.text
        assert fake.list_calls == [] and await db.billing_actions.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))


def test_only_platform_billing_authority_with_a_step_up_and_a_reason(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        sink = []
        capture_audit(monkeypatch, sink)
        support = {"id": "support-1", "platform_role": "support_admin", "role": "admin", "barn_id": "barn"}
        barn_admin = {**actors["issuer"]}
        for who in (support, barn_admin):
            assert (await _lookup(db, row, user=who)).status_code == 403, who
        stale = {**BILLING_ADMIN, "_privileged_session": proven_verdict(step_up=False)}
        r = await _lookup(db, row, user=stale)
        assert r.status_code == 403 and "Step-up verification required" in r.text, r.text
        assert (await _lookup(db, row, body={})).status_code == 422
        assert (await _lookup(db, row, body={"reason": "x"})).status_code == 422
        assert fake.list_calls == [] and await db.billing_actions.count_documents({}) == 0
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["state"] == "processing"
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_a_lost_reply_is_bound_as_the_checkout_would_have_recorded_it(monkeypatch, rail):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, assignment = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row, rail)
        session = fake.sessions[0]
        # Guard values the invoice already stores (this payer's guard sets none): the bind must keep them.
        await db.invoices.update_one({"id": row["id"]}, {"$set": {"guardian_guard_scope_reference": "guard_scope_stored",
                                                                  "guardian_guard_state_token": "guard_token_stored"}})
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        command_id = held["financial_command"]["id"]
        assert fake.created[0]["options"]["idempotency_key"] == f"invoice-checkout:{command_id}"
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verdict"] == "bound" and body["bound"] is True
        assert body["bound_session"]["id"] == session["id"] and body["bound_session"]["status"] == "open"
        assert body["command_id"] == command_id
        # Bound is not released: until the session's own webhook finishes it, a second payment is refused.
        actor["value"] = actors["mixed"]
        assert (await _checkout(c, row, rail)).status_code == 409
        assert len(fake.created) == 1
        # The window read is the attempt's own, from ten minutes before the claim to an hour after it.
        [listed] = fake.list_calls
        assert listed["created"]["lte"] - listed["created"]["gte"] == 4200 and listed["limit"] == 100
        # A control invoice whose reply arrived records the same fields.
        control = (await c.post("/api/invoices", json=invoice(assignment))).json()
        fake.lose_reply = False
        assert (await _checkout(c, control, rail)).status_code == 200
        bound = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        normal = await db.invoices.find_one({"id": control["id"]}, {"_id": 0})
        for field in RECORD_FIELDS:
            assert bound.get(field) == normal.get(field), field
        for field in GUARD_FIELDS:
            assert held.get(field) and bound.get(field) == held.get(field), field
        assert bound["stripe_checkout_session_id"] == session["id"]
        assert bound["settlement_status"] == ("awaiting_authorization" if rail == "bank_transfer" else None)
        assert bound["financial_command"]["state"] == "provider_pending"
        assert bound["financial_command"]["session_id"] == session["id"]
        assert bound["financial_command"]["id"] == command_id
        assert bound["financial_revision"] == held["financial_revision"]
        receipt = await db.invoice_financial_commands.find_one({"_id": command_id})
        assert receipt["state"] == "provider_pending" and receipt["session_id"] == session["id"]
        assert receipt["bound_by_lookup"] == body["action"]["lookup_id"]
        assert "bound_by_lookup" not in bound["financial_command"]  # payers read the invoice; the id stays private
        # The lookup is recorded in the billing actions ledger and the audit log, with its reason.
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert entry == body["action"]
        assert (entry["action"], entry["invoice_id"], entry["verdict"], entry["session_id"], entry["reason"]) == (
            "invoice.checkout_lookup", row["id"], "bound", session["id"], REASON["reason"])
        assert entry["performed_by"] == BILLING_ADMIN["id"] and entry["command_id"] == command_id
        assert entry["bound_at"] and "status" not in entry and "receipt_updated" not in entry
        # A durable intent row before the bind, then its outcome with the values before and after.
        [intent] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup.intent"]
        assert intent["metadata"]["action_id"] == body["action"]["lookup_id"] and intent["resource_id"] == row["id"]
        assert intent["metadata"]["reason"] == REASON["reason"] and intent["metadata"]["session_id"] == session["id"]
        audited = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"]
        assert len(audited) == 1 and audited[0]["resource_id"] == row["id"] and audited[0]["outcome"] == "success"
        assert audited[0]["metadata"]["action_id"] == body["action"]["lookup_id"]
        assert audited[0]["metadata"]["verdict"] == "bound"
        assert audited[0]["metadata"]["before"] == {"command_state": "processing", "session_id": None}
        assert audited[0]["metadata"]["after"] == {"command_state": "provider_pending", "session_id": session["id"]}
        # Its own webhook now finishes the attempt: the payment settles the invoice.
        async with _hooks(db) as hook:
            # A bank transfer completes authorised but unpaid, then settles; a card completes paid.
            done = _event("evt_done", "checkout.session.completed", session, row, payment_intent="pi_lost",
                          payment_status="unpaid" if rail == "bank_transfer" else "paid")
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=done)).status_code == 200
            if rail == "bank_transfer":
                assert (await db.invoices.find_one({"id": row["id"]}))["settlement_status"] == "processing"
                settled = _event("evt_settled", "checkout.session.async_payment_succeeded", session, row,
                                 payment_intent="pi_lost", payment_status="paid")
                assert (await hook.post("/api/webhook/stripe-barn-invoices", json=settled)).status_code == 200
        for event_id in ("evt_done", "evt_settled") if rail == "bank_transfer" else ("evt_done",):
            assert (await db.barn_invoice_billing_events.find_one({"id": event_id}))["processing_status"] == "ok"
        paid = await db.invoices.find_one({"id": row["id"]})
        assert paid["status"] == "paid" and paid["financial_command"] is None
        assert (await db.invoice_financial_commands.find_one({"_id": command_id}))["state"] == "settled"
        assert len(fake.created) == 2  # the lookup never asked Stripe to create anything
    asyncio.run(scenario(check, monkeypatch))


def _paid_events(session, row, rail, intent="pi_lost"):
    """The events a payment sends: a card completes paid; a bank transfer completes authorised and then settles."""
    if rail == "bank_transfer":
        return [_event("evt_authorised", "checkout.session.completed", session, row, payment_intent=intent,
                       payment_status="unpaid"),
                _event("evt_settled", "checkout.session.async_payment_succeeded", session, row, payment_intent=intent,
                       payment_status="paid")]
    return [_event("evt_paid", "checkout.session.completed", session, row, payment_intent=intent, payment_status="paid")]


@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
@pytest.mark.parametrize("case", ["confirmed", "paid_elsewhere", "shows_no_destination", "none_recorded_either",
                                  "unreadable"])
def test_a_lookup_bound_payment_settles_only_once_stripe_confirms_its_destination(monkeypatch, caplog, case, rail):
    """Q37 on #1670 (Q34 point 3 and Q35: whichever path settles it): the paid event of a session the lookup bound reads
    its PaymentIntent once and settles only if Stripe shows the money went to the recorded account. A different
    destination holds the invoice, logged with the code the other refused barn payments use. A PaymentIntent that
    cannot be read fails the delivery, which Stripe retries, and nothing is settled without the check."""
    import logging
    from routes.barn_invoice_payments import PAYMENT_EVIDENCE_MISMATCH

    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row, rail)
        session = fake.sessions[0]
        capture_audit(monkeypatch, [])
        assert (await _lookup(db, row)).json()["verdict"] == "bound"
        *authorise, paid = _paid_events(session, row, rail)
        async with _hooks(db) as hook:
            for event in authorise:  # a bank transfer's authorisation settles nothing, so it reads nothing
                assert (await hook.post("/api/webhook/stripe-barn-invoices", json=event)).status_code == 200
            assert fake.intent_reads == []
            held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
            if case == "paid_elsewhere":
                fake.intents["pi_lost"] = {"id": "pi_lost", "status": "succeeded",
                                           "transfer_data": {"destination": "acct_someone_else"}}
            if case in ("shows_no_destination", "none_recorded_either"):  # no destination is never the account
                fake.intents["pi_lost"] = {"id": "pi_lost", "status": "succeeded", "transfer_data": None}
            if case == "none_recorded_either":  # nor does an invoice that records none match it (the second review)
                await db.invoices.update_one({"id": row["id"]}, {"$unset": {"stripe_destination_account_id": ""}})
                held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
            if case == "unreadable":
                fake.intent_error = stripe.APIConnectionError("Read timed out")
            caplog.set_level(logging.ERROR, logger="equinesync.barn_invoice_payments")
            r = await hook.post("/api/webhook/stripe-barn-invoices", json=paid)
            assert fake.intent_reads == ["pi_lost"]
            delivery = await db.barn_invoice_billing_events.find_one({"id": paid["id"]})
            if case == "confirmed":
                assert r.status_code == 200 and delivery["processing_status"] == "ok", delivery
                stored = await db.invoices.find_one({"id": row["id"]})
                assert stored["status"] == "paid" and stored["financial_command"] is None
                return
            assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held  # nothing settled
            assert delivery["processing_status"] == "failed", delivery
            if case in ("paid_elsewhere", "shows_no_destination", "none_recorded_either"):
                assert r.status_code == 200 and delivery["summary"].startswith("invoice_destination_requires_reconciliation")
                paid_to = "acct_someone_else" if case == "paid_elsewhere" else "paid_to=None"
                assert any(PAYMENT_EVIDENCE_MISMATCH in rec.getMessage() and paid_to in rec.getMessage()
                           for rec in caplog.records), [rec.getMessage() for rec in caplog.records]
                return
            assert r.status_code == 500  # Stripe retries the delivery; once its PaymentIntent reads, it settles
            fake.intent_error = None
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=paid)).status_code == 200
            assert fake.intent_reads == ["pi_lost", "pi_lost"]
            assert (await db.invoices.find_one({"id": row["id"]}))["status"] == "paid"
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("rail", ["card", "bank_transfer"])
def test_an_ordinary_checkouts_payment_never_reads_its_payment_intent(monkeypatch, rail):
    """Q37 on #1670: only a session the lookup bound is read again; an ordinary barn checkout's live path is unchanged."""
    async def check(c, db, actors, actor):
        fake = _Stripe(lose_reply=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        assert (await _checkout(c, row, rail)).status_code == 200
        async with _hooks(db) as hook:
            for event in _paid_events(fake.sessions[0], row, rail):
                assert (await hook.post("/api/webhook/stripe-barn-invoices", json=event)).status_code == 200
        assert (await db.invoices.find_one({"id": row["id"]}))["status"] == "paid" and fake.intent_reads == []
    asyncio.run(scenario(check, monkeypatch))


def test_a_bound_session_that_expires_releases_the_invoice_for_a_new_checkout(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        assert "Stripe expires it unpaid at" in r.json()["next_step"]
        assert "unless it is completed first" in r.json()["next_step"]
        assert "15 days" not in r.json()["next_step"]  # nothing to resend, so no resend limit
        # A card settles on completion; a bank transfer completes unpaid and settles later.
        assert "card payment settles it through checkout.session.completed" in r.json()["next_step"]
        assert "until checkout.session.async_payment_succeeded settles it" in r.json()["next_step"]
        async with _hooks(db) as hook:
            gone = _event("evt_expired", "checkout.session.expired", session, row, status="expired", payment_status="unpaid")
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=gone)).status_code == 200
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["financial_command"] is None and stored["status"] == "open"
        fake.lose_reply = False
        actor["value"] = actors["mixed"]
        assert (await _checkout(c, row)).status_code == 200
        assert len(fake.created) == 2
    asyncio.run(scenario(check, monkeypatch))


def test_an_event_answered_before_the_bind_is_named_and_applies_when_resent(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        session.update(status="complete", payment_status="paid", payment_intent="pi_early")
        done = _event("evt_early", "checkout.session.completed", session, row, payment_intent="pi_early", payment_status="paid")
        async with _hooks(db) as hook:
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=done)).status_code == 200
        assert (await db.invoices.find_one({"id": row["id"]}))["status"] == "open"
        assert (await db.barn_invoice_billing_events.find_one({"id": "evt_early"}))["processing_status"] == "failed"
        # Neither a delivery already applied nor one for another session needs a resend.
        received = (await db.barn_invoice_billing_events.find_one({"id": "evt_early"}))["received_at"]
        await db.barn_invoice_billing_events.insert_many([
            {"id": "evt_applied", "type": "checkout.session.async_payment_failed", "object_id": session["id"],
             "processing_status": "ok", "received_at": received},
            {"id": "evt_inflight", "type": "checkout.session.async_payment_failed", "object_id": session["id"],
             "processing_status": "processing", "received_at": received},
            {"id": "evt_after", "type": "checkout.session.async_payment_failed", "object_id": session["id"],
             "processing_status": "failed", "received_at": "2999-01-01T00:00:00+00:00"},
            {"id": "evt_other", "type": "checkout.session.completed", "object_id": "cs_someone_else",
             "processing_status": "failed", "received_at": received}])
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verdict"] == "bound" and body["bound_session"]["status"] == "complete"
        # A delivery still being processed may have read the invoice before the bind: it is listed too
        # (resending one already applied is answered as a duplicate).
        assert sorted(body["events_to_resend"], key=lambda e: e["id"]) == [
            {"id": "evt_early", "type": "checkout.session.completed", "processing_status": "failed"},
            {"id": "evt_inflight", "type": "checkout.session.async_payment_failed", "processing_status": "processing"}]
        assert "resend" in body["next_step"]
        assert "from its Dashboard for 15 days after the event was created" in body["next_step"]
        assert "`stripe events resend` for 30" in body["next_step"]
        # Q33 on #1670: a paid bind says what to do if its event cannot be resent: the checkout settle step.
        assert PAID_Q33 in body["next_step"]
        async with _hooks(db) as hook:  # Stripe resends the event it was answered for
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=done)).status_code == 200
        paid = await db.invoices.find_one({"id": row["id"]})
        assert paid["status"] == "paid" and paid["financial_command"] is None
    asyncio.run(scenario(check, monkeypatch))


def test_no_session_found_keeps_the_invoice_held_and_records_the_lookup(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        before = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["bound"], body["bound_session"], body["sessions"]) == ("not_found", False, None, [])
        assert "stays held" in body["next_step"]
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == before
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert entry["verdict"] == "not_found" and entry["session_id"] is None
        # The row is written with a mark on the claim receipt, which a bind meanwhile would conflict with.
        receipt = await db.invoice_financial_commands.find_one({"_id": before["financial_command"]["id"]})
        assert receipt["state"] == "processing" and receipt["last_lookup_id"] == entry["lookup_id"]
        assert [a["metadata"]["verdict"] for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"] == ["not_found"]
        # The receipt's mark is an operator write of its own: its audit row, with the values before and after,
        # is written in the same transaction (SR-05, FD-2026-10-03-45).
        [marked] = await db.audit_log.find({"action": "admin.billing.invoice.checkout_lookup.receipt_marked"},
                                           {"_id": 0}).to_list(10)
        assert (marked["resource_type"], marked["resource_id"]) == ("invoice_financial_command", before["financial_command"]["id"])
        assert marked["actor_user_id"] == BILLING_ADMIN["id"] and marked["outcome"] == "success"
        assert marked["metadata"]["field"] == "last_lookup_id" and marked["metadata"]["invoice_id"] == row["id"]
        assert (marked["metadata"]["before"], marked["metadata"]["after"]) == (None, entry["lookup_id"])
        assert marked["metadata"]["action_id"] == entry["lookup_id"] and marked["status_code"] == 200
        assert [a["outcome"] for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"] == ["success"]
        actor["value"] = actors["mixed"]
        assert (await _checkout(c, row)).status_code == 409
        # A second lookup's mark records the first lookup's id as the value it replaced.
        again = await _lookup(db, row)
        assert again.status_code == 200 and again.json()["verdict"] == "not_found", again.text
        second = again.json()["action"]["lookup_id"]
        [replaced] = await db.audit_log.find({"action": "admin.billing.invoice.checkout_lookup.receipt_marked",
                                              "metadata.action_id": second}, {"_id": 0}).to_list(10)
        assert (replaced["metadata"]["before"], replaced["metadata"]["after"]) == (entry["lookup_id"], second)
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("case, verdict", [
    ("another_invoice", "not_found"),
    ("other_amount", "mismatch"),
    ("other_destination", "mismatch"),
    ("other_currency", "mismatch"),
    ("setup_mode", "mismatch"),
    ("recorded_by_an_earlier_attempt", "not_found"),
    ("before_the_window", "not_found"),
    ("two_sessions", "ambiguous"),
])
def test_a_session_outside_the_attempt_is_never_bound(monkeypatch, case, verdict):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        details = (await db.invoice_financial_commands.find_one({"_id": held["financial_command"]["id"]}))["details"]
        ours = {"equinesync_invoice_id": row["id"], "barn_connect_account_id": details["destination_account_id"]}
        amount = details["amount_cents"]
        if case == "another_invoice":
            fake.add(amount_total=amount, metadata={**ours, "equinesync_invoice_id": "inv_someone_else"})
        elif case == "other_amount":
            fake.add(amount_total=amount + 1, metadata=ours)
        elif case == "other_destination":
            fake.add(amount_total=amount, metadata={**ours, "barn_connect_account_id": "acct_elsewhere"})
        elif case == "other_currency":
            fake.add(amount_total=amount, currency="cad", metadata=ours)
        elif case == "setup_mode":
            fake.add(amount_total=amount, mode="setup", metadata=ours)
        elif case == "recorded_by_an_earlier_attempt":
            earlier = fake.add(amount_total=amount, metadata=ours)
            await db.invoice_financial_commands.insert_one({"_id": "cmd_earlier", "invoice_id": row["id"], "kind": "checkout",
                                                            "state": "expired", "session_id": earlier["id"]})
        elif case == "before_the_window":
            fake.add(amount_total=amount, metadata=ours, created=int(time.time()) - 3600)
        elif case == "two_sessions":
            fake.add(amount_total=amount, metadata=ours)
            fake.add(amount_total=amount, metadata=ours)
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verdict"] == verdict and body["bound"] is False and body["bound_session"] is None
        stored = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        assert stored == held
        if verdict == "mismatch":
            [shown] = body["sessions"]
            assert shown["differs"]
    asyncio.run(scenario(check, monkeypatch))


def test_stripe_unreadable_changes_nothing_and_a_page_cap_keeps_it_held(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        fake.list_error = stripe.APIConnectionError("timed out")
        r = await _lookup(db, row)
        assert r.status_code == 502 and "nothing was changed" in r.json()["detail"], r.text
        assert await db.billing_actions.count_documents({}) == 0
        fake.list_error = None
        # More sessions in the window than the lookup reads: never bound, never "not found".
        for _ in range(1000):
            fake.add(amount_total=1, metadata={"equinesync_invoice_id": "inv_elsewhere"})
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        assert (r.json()["verdict"], r.json()["bound"]) == ("incomplete", False)
        assert len(fake.list_calls) == 1 + 10
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
    asyncio.run(scenario(check, monkeypatch))


REFUSED = {
    "not_held": "not held by a payment attempt",
    "credit_command": "held by another change, not a checkout",
    "session_recorded": "already has its Stripe session recorded; its own webhooks finish it",
    "trainer_program": "Trainer program invoices use their own payee adapter",
    "unknown": "Invoice not found",
    "pending_without_session": "not waiting on a lost Stripe reply",
    "half_written": "needs manual reconciliation",
    "receipt_moved": "claim receipt is missing or has moved on",
    "receipt_missing": "claim receipt is missing or has moved on",
    "receipt_of_another_invoice": "claim receipt is missing or has moved on",
}


@pytest.mark.parametrize("case", list(REFUSED))
def test_only_a_held_checkout_with_no_session_is_looked_up(monkeypatch, case):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        if case == "credit_command":
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command": {"id": "cmd_x", "kind": "credit", "state": "processing"}}})
        elif case == "session_recorded":
            fake.lose_reply = False
            assert (await _checkout(c, row)).status_code == 200
        elif case == "trainer_program":
            await _lose_reply(c, db, row)
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"issuer_kind": "trainer_program"}})
        elif case == "pending_without_session":
            await _lose_reply(c, db, row)
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command.state": "provider_pending"}})
        elif case == "half_written":
            # Stripe answered and the invoice recorded the session, but the claim did not: the checkout
            # stopped between its two writes, and no webhook can match the claim.
            await _lose_reply(c, db, row)
            await db.invoices.update_one({"id": row["id"]}, {"$set": {"stripe_checkout_session_id": fake.sessions[0]["id"]}})
        elif case.startswith("receipt_"):
            await _lose_reply(c, db, row)
            command_id = (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["id"]
            if case == "receipt_moved":
                await db.invoice_financial_commands.update_one({"_id": command_id}, {"$set": {"state": "rejected"}})
            elif case == "receipt_missing":
                await db.invoice_financial_commands.delete_one({"_id": command_id})
            else:
                await db.invoice_financial_commands.update_one({"_id": command_id}, {"$set": {"invoice_id": "inv_other"}})
        capture_audit(monkeypatch, [])
        target = {"id": "inv_missing"} if case == "unknown" else row
        r = await _lookup(db, target)
        assert r.status_code == (404 if case == "unknown" else 409), r.text
        assert REFUSED[case] in r.json()["detail"], r.text
        assert fake.list_calls == [] and await db.billing_actions.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("found", [True, False], ids=["found", "not_found"])
@pytest.mark.parametrize("change", [
    {"$inc": {"financial_revision": 1}},                           # another write moved the invoice
    {"$set": {"financial_command.state": "provider_pending"}},     # the attempt moved on
    {"$set": {"financial_command.session_id": "cs_recorded"}},     # a session was recorded on the attempt
    {"$set": {"stripe_checkout_session_id": "cs_recorded"}},       # a session was recorded on the invoice
    {"$set": {"financial_command.id": "cmd_another"}},             # another attempt holds it now
])
def test_a_change_while_stripe_is_read_binds_nothing(monkeypatch, change, found):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=found)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        command_id = (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["id"]
        listing = fake._list
        writer = pymongo.MongoClient(os.environ["PAYER_TEST_MONGO_URL"], serverSelectionTimeoutMS=1500)

        def list_then_change(params=None, options=None):
            # The invoice moves while Stripe is answering.
            writer[db.name].invoices.update_one({"id": row["id"]}, change)
            return listing(params, options)
        fake.checkout.sessions.list = list_then_change
        sink = []
        capture_audit(monkeypatch, sink)
        try:
            r = await _lookup(db, row)
        finally:
            writer.close()
        assert r.status_code == 409 and "nothing was bound" in r.json()["detail"], r.text
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored.get("amount_charged_cents") is None and stored.get("platform_fee_status") is None
        assert stored.get("stripe_checkout_session_id") in (None, "cs_recorded")
        receipt = await db.invoice_financial_commands.find_one({"_id": command_id})
        assert receipt["state"] == "processing" and "session_id" not in receipt and "last_lookup_id" not in receipt
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (entry["verdict"], entry["session_id"]) == ("changed_during_read", None)
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"]
        assert (outcome["outcome"], outcome["status_code"]) == ("refused", 409)
        assert outcome["metadata"]["verdict"] == "changed_during_read"
        # The refused outcome records the hold as it is now, with the change, not as it was read (CodeRabbit round 2
        # on #1928, a follow-up for the lookups).
        assert outcome["metadata"]["before"] == {"command_state": "processing", "session_id": None}
        assert outcome["metadata"]["after"] == _hold_of(stored, receipt), outcome["metadata"]
        moved = {"financial_command.state": ("command_state", "provider_pending"),
                 "financial_command.session_id": ("command_session_id", "cs_recorded"),
                 "stripe_checkout_session_id": ("session_id", "cs_recorded")}
        for key in change.get("$set", {}):
            if key in moved:
                field, value = moved[key]
                assert outcome["metadata"]["after"][field] == value, outcome["metadata"]
    asyncio.run(scenario(check, monkeypatch))


def _hold_of(invoice, receipt):
    """The hold a refused lookup's outcome records: the invoice's status, its claim's state and session, the session
    it records, its settlement status, and its claim receipt's state and session."""
    command = invoice.get("financial_command") or {}
    return {"status": invoice.get("status"), "command_state": command.get("state"),
            "command_session_id": command.get("session_id"), "session_id": invoice.get("stripe_checkout_session_id"),
            "settlement_status": invoice.get("settlement_status"), "receipt_state": (receipt or {}).get("state"),
            "receipt_session_id": (receipt or {}).get("session_id")}


def test_a_session_recorded_while_stripe_is_read_is_never_reported_missing(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        command_id = held["financial_command"]["id"]
        listing = fake._list
        writer = pymongo.MongoClient(os.environ["PAYER_TEST_MONGO_URL"], serverSelectionTimeoutMS=1500)

        def list_while_recorded(params=None, options=None):
            # Another lookup's bind (or the checkout's own late reply) records the session while Stripe answers.
            writer[db.name].invoices.update_one({"id": row["id"]}, {"$set": {
                "stripe_checkout_session_id": session["id"], "financial_command.state": "provider_pending",
                "financial_command.session_id": session["id"]}})
            writer[db.name].invoice_financial_commands.update_one({"_id": command_id}, {"$set": {
                "state": "provider_pending", "session_id": session["id"]}})
            return listing(params, options)
        fake.checkout.sessions.list = list_while_recorded
        sink = []
        capture_audit(monkeypatch, sink)
        try:
            r = await _lookup(db, row)
        finally:
            writer.close()
        assert r.status_code == 409 and "nothing was bound" in r.json()["detail"], r.text
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (entry["verdict"], entry["session_id"]) == ("changed_during_read", None)
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"]
        assert outcome["metadata"]["after"] == {
            "status": held["status"], "command_state": "provider_pending", "command_session_id": session["id"],
            "session_id": session["id"], "settlement_status": held.get("settlement_status"),
            "receipt_state": "provider_pending", "receipt_session_id": session["id"]}, outcome["metadata"]
    asyncio.run(scenario(check, monkeypatch))


def test_a_late_reply_written_before_a_negative_answer_holds_the_invoice_is_never_recorded_beside_it(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        command_id = (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["id"]
        collection = type(db.invoices)
        update_one = collection.update_one
        written = False

        def write_reply_first(original):
            async def wrapped(coll, *args, **kwargs):
                nonlocal written
                if (not written and coll.name in ("invoices", "invoice_financial_commands")
                        and kwargs.get("session") is not None):
                    await update_one(db.invoices, {"id": row["id"]}, {"$set": {"stripe_checkout_session_id": "cs_late"}})
                    written = True
                return await original(coll, *args, **kwargs)
            return wrapped

        sink = []
        capture_audit(monkeypatch, sink)
        with monkeypatch.context() as patch:
            for name in ("update_one", "find_one_and_update"):
                patch.setattr(collection, name, write_reply_first(getattr(collection, name)))
            r = await _lookup(db, row)
        assert written, "the late reply was never written"
        assert r.status_code == 409 and "nothing was bound" in r.json()["detail"], r.text
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (entry["verdict"], entry["session_id"]) == ("changed_during_read", None)
        receipt = await db.invoice_financial_commands.find_one({"_id": command_id})
        assert receipt["state"] == "processing" and "last_lookup_id" not in receipt
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["stripe_checkout_session_id"] == "cs_late" and "checkout_lookup_hold" not in stored
        # The hold is read again after the refused transaction: it shows the late reply's session.
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"]
        assert outcome["metadata"]["after"] == _hold_of(stored, receipt), outcome["metadata"]
        assert outcome["metadata"]["after"]["session_id"] == "cs_late", outcome["metadata"]
    asyncio.run(scenario(check, monkeypatch))


def test_a_late_reply_after_the_hold_waits_for_the_negative_answer_and_then_lands(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        invoice = {"id": row["id"]}
        collection = type(db.invoices)
        update_one = collection.update_one
        loop = asyncio.get_running_loop()
        dispatched = asyncio.Event()
        hold_observation = None
        reply = None
        late_reply = {"$set": {"stripe_checkout_session_id": "cs_late"}}

        class ReplyCommands(pymongo.monitoring.CommandListener):
            def started(self, event):
                if event.command_name == "update":
                    loop.call_soon_threadsafe(dispatched.set)

            def succeeded(self, event):
                pass

            def failed(self, event):
                pass

        async def pause_at_hold(coll, *args, **kwargs):
            nonlocal hold_observation, reply
            result = await update_one(coll, *args, **kwargs)
            update = args[1] if len(args) > 1 else kwargs.get("update", {})
            hold = update.get("$set", {}).get("checkout_lookup_hold")
            if coll.name != "invoices" or hold is None:
                return result

            inside = await coll.find_one(invoice, session=kwargs.get("session"))
            outside = await coll.find_one(invoice)
            hold_observation = (hold, inside.get("checkout_lookup_hold"), "checkout_lookup_hold" in outside)
            if inside.get("checkout_lookup_hold") != hold or "checkout_lookup_hold" in outside:
                return result  # report the observation outside the route's exception handling

            # Ask MongoDB whether this row is write-locked now. A competing transaction returns a real
            # WriteConflict; the normal write below waits instead, and is the only late reply that lands.
            async with await db.client.start_session() as contender:
                with pytest.raises(pymongo.errors.OperationFailure) as rejected:
                    async with contender.start_transaction():
                        await update_one(db.invoices, invoice, late_reply, session=contender)
                assert rejected.value.code == 112 and rejected.value.has_error_label("TransientTransactionError")

            assert reply is None, "the successful lookup must issue only one late reply"
            reply = loop.run_in_executor(writer_thread, writer[db.name].invoices.update_one, invoice, late_reply)
            # An early error also opens the barrier so it is reported immediately.
            reply.add_done_callback(lambda _: dispatched.set())
            await dispatched.wait()
            if reply.done():
                reply.result()
                raise AssertionError("the late reply landed before the negative answer could commit")
            return result

        # A database change stream gives us the commit order even if Python did not run between commits.
        changes_for_invoice = [{"$match": {"$or": [
            {"ns.coll": "billing_actions", "operationType": "insert", "fullDocument.invoice_id": row["id"]},
            {"ns.coll": "invoices", "operationType": "update",
             "updateDescription.updatedFields.stripe_checkout_session_id": "cs_late"},
        ]}}]

        async def run():
            async with db.watch(changes_for_invoice) as changes:
                with monkeypatch.context() as patch:
                    patch.setattr(collection, "update_one", pause_at_hold)
                    r = await _lookup(db, row)
                assert hold_observation is not None, "the negative answer never held the invoice"
                expected, visible_inside, visible_outside = hold_observation
                assert visible_inside == expected, "the answer must hold this invoice"
                assert not visible_outside, "the negative answer exposed its uncommitted hold"
                assert r.status_code == 200 and r.json()["verdict"] == "not_found", r.text
                assert reply is not None, "the ordinary late write was not dispatched"
                assert (await reply).modified_count == 1

                first, second = await changes.next(), await changes.next()
                assert first["ns"]["coll"] == "billing_actions", "the negative answer must commit before the reply"
                entry = first["fullDocument"]
                assert entry["verdict"] == "not_found" and entry["session_id"] is None
                assert second["ns"]["coll"] == "invoices"
                receipt = await db.invoice_financial_commands.find_one({"_id": entry["command_id"]})
                assert receipt["state"] == "processing" and receipt["last_lookup_id"] == entry["lookup_id"]
                stored = await db.invoices.find_one(invoice)
                assert stored["stripe_checkout_session_id"] == "cs_late" and "checkout_lookup_hold" not in stored

        capture_audit(monkeypatch, [])
        # Join the bounded driver call before closing its client, even if the lookup or its watchdog fails.
        with (pymongo.MongoClient(os.environ["PAYER_TEST_MONGO_URL"], event_listeners=[ReplyCommands()],
                                  serverSelectionTimeoutMS=5000, timeoutMS=20000) as writer,
              ThreadPoolExecutor(max_workers=1) as writer_thread):
            try:
                await asyncio.wait_for(run(), timeout=30)  # infrastructure watchdog, never the ordering oracle
            finally:
                if reply is not None:
                    if not reply.done():
                        reply.cancel()
                    elif not reply.cancelled():
                        reply.exception()  # retrieve any driver error during an earlier failure's cleanup
    asyncio.run(scenario(check, monkeypatch))


def test_a_retry_after_a_returned_transfer_is_looked_up(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        # An earlier attempt's bank transfer was returned: its session stays on the invoice (the return
        # releases the claim and keeps it) and its receipt records it, so a new checkout was allowed.
        # Only a ledger-backed invoice is offered a payment again after a return.
        from core.billing_projection import cents
        from core.financial_journal import VERSION
        returned = "cs_test_returned_before"
        held = await db.invoices.find_one({"id": row["id"]})
        await db.invoices.update_one({"id": row["id"]}, {"$set": {
            "stripe_checkout_session_id": returned,
            "financial_ledger": {"version": VERSION, "currency": "USD", "issued_cents": cents(held["total"]), "entries": [],
                                 "terminal_attempts": [{"session_id": returned, "state": "returned",
                                                        "verified_at": "2026-11-01T00:00:00+00:00"}]}}})
        await db.invoice_financial_commands.insert_one({"_id": "cmd_returned_before", "kind": "checkout", "state": "returned",
                                                        "invoice_id": row["id"], "session_id": returned})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        bound = await db.invoices.find_one({"id": row["id"]})
        assert bound["stripe_checkout_session_id"] == session["id"]
        assert bound["financial_command"]["session_id"] == session["id"]
    asyncio.run(scenario(check, monkeypatch))


def test_a_session_on_a_later_page_is_found_and_bound(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        later = int(time.time()) + 60
        for n in range(150):  # newer sessions for other invoices fill the first page
            fake.add(amount_total=1, created=later, metadata={"equinesync_invoice_id": f"inv_other_{n}"})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        assert r.json()["verdict"] == "bound" and r.json()["bound_session"]["id"] == fake.sessions[0]["id"]
        assert [call.get("starting_after") for call in fake.list_calls] == [None, fake.list_calls[1]["starting_after"]]
        assert fake.list_calls[1]["starting_after"] is not None
    asyncio.run(scenario(check, monkeypatch))


def test_a_session_stripe_returns_outside_the_window_is_never_bound(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        details = (await db.invoice_financial_commands.find_one({}))["details"]
        fake.add(amount_total=details["amount_cents"], created=int(time.time()) - 7200,
                 metadata={"equinesync_invoice_id": row["id"], "barn_connect_account_id": details["destination_account_id"]})
        fake.ignore_window = True
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "not_found", r.text
    asyncio.run(scenario(check, monkeypatch))


def test_a_lookup_hours_later_reads_the_attempts_own_window(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        # The claim and its session were made three hours before the operator looks.
        held = await db.invoices.find_one({"id": row["id"]})
        earlier = datetime.fromisoformat(held["financial_command"]["started_at"]) - timedelta(hours=3)
        await db.invoices.update_one({"id": row["id"]}, {"$set": {"financial_command.started_at": earlier.isoformat()}})
        fake.sessions[0]["created"] = int(earlier.timestamp()) + 2
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        [listed] = fake.list_calls
        assert listed["created"] == {"gte": int(earlier.timestamp()) - 600, "lte": int(earlier.timestamp()) + 3600}
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("field, value", [("pricing_version", "an-older-version"), ("amount_cents", 1), ("platform_fee_cents", 1),
                                          ("proceeds_cents", 1)])
def test_a_quote_that_differs_from_the_claim_is_not_bound(monkeypatch, field, value):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        command_id = held["financial_command"]["id"]
        await db.invoice_financial_commands.update_one({"_id": command_id}, {"$set": {f"details.{field}": value}})
        if field == "amount_cents":
            fake.sessions[0]["amount_total"] = value  # the session agrees with the claim; today's quote does not
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        assert (r.json()["verdict"], r.json()["bound"]) == ("quote_changed", False)
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
    asyncio.run(scenario(check, monkeypatch))


def test_an_attempt_younger_than_five_minutes_is_not_looked_up(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row, age_minutes=0)
        await _age(db, row, minutes=4)  # its checkout request may still be waiting on Stripe
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 409 and "may still be waiting on Stripe" in r.json()["detail"], r.text
        assert fake.list_calls == [] and await db.billing_actions.count_documents({}) == 0
        await _age(db, row, minutes=2)  # five minutes and more since the claim
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
    asyncio.run(scenario(check, monkeypatch))


def test_an_invoice_with_no_quote_today_names_its_hold(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        await db.invoices.update_one({"id": row["id"]}, {"$set": {"due_date": "not a date"}})
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["bound"]) == ("quote_changed", False)
        assert body["next_step"].startswith("The invoice has no payment quote today: ")
        assert "due date" in body["next_step"]
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("found", [True, False], ids=["found", "not_found"])
def test_a_receipt_that_moves_during_the_read_records_nothing(monkeypatch, found):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=found)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        command_id = (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["id"]
        listing = fake._list
        writer = pymongo.MongoClient(os.environ["PAYER_TEST_MONGO_URL"], serverSelectionTimeoutMS=1500)

        def list_then_move(params=None, options=None):
            writer[db.name].invoice_financial_commands.update_one({"_id": command_id}, {"$set": {"state": "rejected"}})
            return listing(params, options)
        fake.checkout.sessions.list = list_then_move
        sink = []
        capture_audit(monkeypatch, sink)
        try:
            r = await _lookup(db, row)
        finally:
            writer.close()
        assert r.status_code == 409 and "nothing was bound" in r.json()["detail"], r.text
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["financial_command"]["state"] == "processing" and stored.get("stripe_checkout_session_id") is None
        receipt = await db.invoice_financial_commands.find_one({"_id": command_id})
        assert receipt["state"] == "rejected" and "last_lookup_id" not in receipt
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (entry["verdict"], entry["session_id"]) == ("changed_during_read", None)
        # Only the claim receipt moved: the refused outcome records it as it is now.
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"]
        assert outcome["metadata"]["after"] == _hold_of(stored, receipt), outcome["metadata"]
        assert (outcome["metadata"]["after"]["command_state"], outcome["metadata"]["after"]["receipt_state"]) == (
            "processing", "rejected"), outcome["metadata"]
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("unread", ["invoices", "invoice_financial_commands"])
def test_a_refused_lookup_whose_invoice_cannot_be_read_again_records_its_hold_not_read(monkeypatch, unread):
    """The refused outcome reads the invoice and its claim receipt again for its hold; when either cannot be read, each
    field is recorded `not_read`, and the refusal and its words stand (CodeRabbit round 2 on #1928, a follow-up for the
    lookups). The read fails here once the lookup's record has been refused."""
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        listing = fake._list
        writer = pymongo.MongoClient(os.environ["PAYER_TEST_MONGO_URL"], serverSelectionTimeoutMS=1500)

        def list_then_change(params=None, options=None):
            writer[db.name].invoices.update_one({"id": row["id"]}, {"$inc": {"financial_revision": 1}})
            return listing(params, options)
        fake.checkout.sessions.list = list_then_change
        from motor.motor_asyncio import AsyncIOMotorCollection

        from core import invoice_checkout_lookup
        record, refused = invoice_checkout_lookup.record_unbound, []

        async def noting(*args, **kwargs):
            written = await record(*args, **kwargs)
            refused.append(written is None)
            return written
        monkeypatch.setattr(invoice_checkout_lookup, "record_unbound", noting)
        find_one = AsyncIOMotorCollection.find_one

        def unreadable(self, *args, **kwargs):
            if refused and refused[-1] and self.database.name == db.name and self.name == unread:
                raise pymongo.errors.AutoReconnect("the hold could not be read")
            return find_one(self, *args, **kwargs)
        monkeypatch.setattr(AsyncIOMotorCollection, "find_one", unreadable)
        sink = []
        capture_audit(monkeypatch, sink)
        try:
            r = await _lookup(db, row)
        finally:
            writer.close()
        assert refused == [True], refused
        assert r.status_code == 409 and r.json()["detail"] == (
            "This invoice changed while Stripe was being read; nothing was bound. Open it again to see the latest."), r.text
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (entry["verdict"], entry["session_id"]) == ("changed_during_read", None)
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"]
        assert (outcome["outcome"], outcome["status_code"]) == ("refused", 409)
        assert outcome["metadata"]["after"] == dict.fromkeys(
            ("status", "command_state", "command_session_id", "session_id", "settlement_status", "receipt_state",
             "receipt_session_id"), "not_read"), outcome["metadata"]
    asyncio.run(scenario(check, monkeypatch))


def test_an_empty_page_that_says_more_follow_is_never_read_as_the_end(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        fake.checkout.sessions.list = lambda params=None, options=None: (
            fake.list_calls.append(dict(params or {})) or {"object": "list", "data": [], "has_more": True})
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        assert (r.json()["verdict"], r.json()["bound"]) == ("incomplete", False)
        assert "was not read to its end" in r.json()["next_step"]
        assert len(fake.list_calls) == 1
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("status", ["open", "expired"])
def test_an_expiry_answered_before_the_bind_is_named_and_releases_when_resent(monkeypatch, status):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        session["status"] = status  # Stripe may still list it open just after its expiry event
        gone = _event("evt_gone", "checkout.session.expired", session, row, status="expired", payment_status="unpaid")
        async with _hooks(db) as hook:
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=gone)).status_code == 200
        assert (await db.barn_invoice_billing_events.find_one({"id": "evt_gone"}))["processing_status"] == "failed"
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verdict"] == "bound" and body["bound_session"]["status"] == status
        assert [e["id"] for e in body["events_to_resend"]] == ["evt_gone"]
        assert "resend them from Stripe" in body["next_step"] and "evt_gone" in body["next_step"]
        async with _hooks(db) as hook:
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=gone)).status_code == 200
        released = await db.invoices.find_one({"id": row["id"]})
        assert released["financial_command"] is None and released["status"] == "open"
        fake.lose_reply = False
        actor["value"] = actors["mixed"]
        assert (await _checkout(c, row)).status_code == 200
    asyncio.run(scenario(check, monkeypatch))


def test_an_open_session_past_its_expiry_time_says_so(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        fake.sessions[0]["expires_at"] = int(time.time()) - 60
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        assert "its expiry time has passed" in r.json()["next_step"]
    asyncio.run(scenario(check, monkeypatch))


async def _session_from_days_ago(db, row, session, *, expired_days_ago, **fields):
    """Make the held attempt and its session as old as a session Stripe expired `expired_days_ago` days ago,
    a day after it made it (Stripe expires a session at most 24 hours after creating it)."""
    started = await _age(db, row, minutes=(expired_days_ago + 1) * 24 * 60)
    created = int(started.timestamp()) + 2
    session.update(created=created, expires_at=created + 86400, **fields)


@pytest.mark.parametrize("days, verdict", [(29, "bound"), (31, "expired_past_resend")], ids=["29_days", "31_days"])
def test_a_session_stripe_expired_more_than_30_days_ago_is_left_for_the_release(monkeypatch, days, verdict):
    """Q32 on #1670: Stripe resends an event for 30 days at most (`stripe events resend`). A bind moves the claim
    to provider_pending, whose only exit is the session's expiry event, so an older expiry is not bound: it is
    recorded with its own verdict and the claim stays processing, where the release acts."""
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        await _session_from_days_ago(db, row, session, expired_days_ago=days, status="expired", payment_status="unpaid")
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["verdict"] == verdict and [s["id"] for s in body["sessions"]] == [session["id"]]
        if verdict == "bound":  # within Stripe's resend window: bound, and its resent expiry releases the invoice
            assert body["bound_session"]["status"] == "expired"
            assert "`stripe events resend` for 30" in body["next_step"]
            # The next step names when the 30 days end, measured from the session's scheduled expiry as the lookup
            # measures, and the release step for a bound attempt that misses them (FF-33-R001 PR 5).
            ends = datetime.fromtimestamp(session["expires_at"], tz=timezone.utc) + timedelta(days=30)
            deadline = (" For this session's expiry event, the 30 days from its scheduled expiry time end at "
                        f"{ends.strftime('%d %b %Y %H:%M UTC')} (sooner if it was expired early by hand).")
            assert body["next_step"].endswith(
                " an older event cannot be resent. Past that, release the invoice with the checkout release step "
                "(FF-33-R001 PR 5, Q4 on #1670)." + deadline), body
            assert ends - datetime.now(timezone.utc) < timedelta(days=1)  # under a day left at 29 days and 6 minutes
            # A lookup again, as after a lost answer, is answered from the lookup's row and names the same end.
            again = await _lookup(db, row)
            assert again.status_code == 409 and again.json()["detail"]["code"] == "already_bound_by_lookup", again.text
            assert again.json()["detail"]["next_step"].endswith(deadline), again.text
            stored = await db.invoices.find_one({"id": row["id"]})
            assert stored["financial_command"]["state"] == "provider_pending"
            assert stored["stripe_checkout_session_id"] == session["id"]
            gone = _event("evt_expired", "checkout.session.expired", session, row, status="expired", payment_status="unpaid")
            async with _hooks(db) as hook:
                assert (await hook.post("/api/webhook/stripe-barn-invoices", json=gone)).status_code == 200
            assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"] is None
            return
        assert (body["bound"], body["bound_session"], body["events_to_resend"]) == (False, None, [])
        assert body["sessions"][0]["status"] == "expired"
        assert "more than 30 days ago" in body["next_step"] and "needs the release" in body["next_step"]
        assert "Nothing was bound and the invoice stays held" in body["next_step"]
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held  # still processing, no session
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert (entry["verdict"], entry["session_id"], entry["sessions_seen"]) == (verdict, None, [session["id"]])
        receipt = await db.invoice_financial_commands.find_one({"_id": held["financial_command"]["id"]})
        assert receipt["state"] == "processing" and "session_id" not in receipt
        assert receipt["last_lookup_id"] == entry["lookup_id"]
        assert [(a["metadata"]["verdict"], a["outcome"]) for a in sink
                if a["action"] == "admin.billing.invoice.checkout_lookup"] == [(verdict, "success")]
        # Nothing was bound, so a lookup again reads Stripe and answers the same, never already_bound_by_lookup.
        again = await _lookup(db, row)
        assert again.status_code == 200 and again.json()["verdict"] == verdict, again.text
        assert len(fake.list_calls) == 2
    asyncio.run(scenario(check, monkeypatch))


def test_an_expiry_older_than_30_days_is_named_even_when_the_quote_also_changed(monkeypatch):
    """The age is checked before the quote: for an attempt this old the answer is the release, so the next step
    says so whether or not today's quote still matches the claim."""
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        await _session_from_days_ago(db, row, session, expired_days_ago=31, status="expired", payment_status="unpaid")
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        await db.invoice_financial_commands.update_one({"_id": held["financial_command"]["id"]},
                                                       {"$set": {"details.amount_cents": 1}})
        session["amount_total"] = 1  # the session agrees with the claim; today's quote does not
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        assert (r.json()["verdict"], r.json()["bound"]) == ("expired_past_resend", False)
        assert "needs the release" in r.json()["next_step"]
    asyncio.run(scenario(check, monkeypatch))


def test_a_paid_session_is_bound_however_long_ago_it_was_made(monkeypatch):
    """Only an unpaid session Stripe expired is left for the release; a session that took a payment is bound as
    before, so the release never acts on an attempt that was paid."""
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        await _session_from_days_ago(db, row, session, expired_days_ago=31, status="complete", payment_status="paid",
                                     payment_intent="pi_long_ago")
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        assert r.json()["verdict"] == "bound" and r.json()["bound_session"]["status"] == "complete"
        assert (await db.invoices.find_one({"id": row["id"]}))["stripe_checkout_session_id"] == session["id"]
        assert "expiry event" not in r.json()["next_step"]  # a paid session has none to resend
    asyncio.run(scenario(check, monkeypatch))


def test_the_30_days_run_from_the_sessions_expiry_time():
    from core import invoice_checkout_lookup as lookup
    now = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    thirty_days_before = int((now - timedelta(days=30)).timestamp())
    expired = {"status": "expired", "payment_status": "unpaid", "created": thirty_days_before - 86400}
    assert lookup.expired_past_resend({**expired, "expires_at": thirty_days_before}, now=now) is False
    assert lookup.expired_past_resend({**expired, "expires_at": thirty_days_before - 1}, now=now) is True
    assert lookup.expired_past_resend({**expired, "status": "complete", "expires_at": thirty_days_before - 1},
                                      now=now) is False
    with pytest.raises(lookup.UnreadableExpiry):  # its age cannot be checked
        lookup.expired_past_resend({**expired, "expires_at": None}, now=now)


def test_an_expired_session_stripe_gives_no_expiry_time_for_changes_nothing(monkeypatch):
    """Stripe always sends `expires_at`; if an expired session ever came without it, its age could not be checked,
    and the lookup answers as for a Stripe it could not read: 502, nothing written, nothing audited."""
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        fake.sessions[0].update(status="expired", expires_at=None)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        sink = []
        capture_audit(monkeypatch, sink)
        r = await _lookup(db, row)
        assert r.status_code == 502 and "did not give its expiry time" in r.json()["detail"], r.text
        assert "nothing was changed" in r.json()["detail"]
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
        assert await db.billing_actions.count_documents({}) == 0
        assert [a for a in sink if a["action"].startswith("admin.billing.invoice.checkout_lookup")] == []
    asyncio.run(scenario(check, monkeypatch))


def test_two_lookups_at_once_bind_once(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        both_read = threading.Barrier(2, timeout=10)
        listing = fake._list

        def list_together(params=None, options=None):
            both_read.wait()  # each lookup has read the invoice before either binds
            return listing(params, options)
        fake.checkout.sessions.list = list_together
        sink = []
        capture_audit(monkeypatch, sink)
        async with _admin(db) as one, _admin(db) as two:
            results = await asyncio.gather(one.post(LOOKUP.format(row["id"]), json=REASON),
                                           two.post(LOOKUP.format(row["id"]), json=REASON))
        assert sorted(r.status_code for r in results) == [200, 409], [r.text for r in results]
        assert await db.billing_actions.count_documents({"verdict": "bound"}) == 1
        outcomes = sorted(a["outcome"] for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup")
        assert outcomes == ["refused", "success"]
        stored = await db.invoices.find_one({"id": row["id"]})
        assert stored["financial_command"]["state"] == "provider_pending"
        # The refused lookup records the hold as the other lookup's bind left it.
        bound = await db.billing_actions.find_one({"verdict": "bound"})
        receipt = await db.invoice_financial_commands.find_one({"_id": stored["financial_command"]["id"]})
        [refused] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"
                     and a["outcome"] == "refused"]
        assert refused["metadata"]["after"] == _hold_of(stored, receipt), refused["metadata"]
        assert {k: refused["metadata"]["after"][k] for k in (
            "command_state", "command_session_id", "session_id", "receipt_state", "receipt_session_id")} == {
            "command_state": "provider_pending", "command_session_id": bound["session_id"],
            "session_id": bound["session_id"], "receipt_state": "provider_pending",
            "receipt_session_id": bound["session_id"]}, refused["metadata"]
    asyncio.run(scenario(check, monkeypatch))


def test_a_live_session_is_recorded_as_live(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        fake.sessions[0]["livemode"] = True
        capture_audit(monkeypatch, [])
        r = await _lookup(db, row)
        assert r.status_code == 200 and r.json()["verdict"] == "bound", r.text
        assert (await db.invoices.find_one({"id": row["id"]}))["platform_fee_is_live"] is True
    asyncio.run(scenario(check, monkeypatch))


def _failing(monkeypatch, db, collection_name, method):
    """Make the first `method` call on `collection_name` raise, as a database that stops mid-write."""
    cls = type(db[collection_name])
    original = getattr(cls, method)
    state = {"failed": False}

    def failing(coll, *args, **kwargs):
        if coll.name == collection_name and not state["failed"]:
            state["failed"] = True
            raise RuntimeError(f"{collection_name} unavailable")
        return original(coll, *args, **kwargs)
    monkeypatch.setattr(cls, method, failing)
    return lambda: monkeypatch.setattr(cls, method, original)


def _failing_commit(monkeypatch):
    """Make the next transaction's commit fail after its writes, as a primary that steps down first."""
    from motor.motor_asyncio import AsyncIOMotorClientSession
    original = AsyncIOMotorClientSession.commit_transaction
    state = {"failed": False}

    async def failing(session, *args, **kwargs):
        if not state["failed"]:
            state["failed"] = True
            raise pymongo.errors.OperationFailure("commit failed")
        return await original(session, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", failing)
    return lambda: monkeypatch.setattr(AsyncIOMotorClientSession, "commit_transaction", original)


def _fail(monkeypatch, db, collection_name, method):
    return _failing_commit(monkeypatch) if collection_name == "commit" else _failing(monkeypatch, db, collection_name, method)


@pytest.mark.parametrize("collection_name, method", [("invoice_financial_commands", "update_one"),
                                                     ("billing_actions", "insert_one"),
                                                     ("commit", None)])
def test_a_failure_inside_the_bind_writes_nothing_and_the_next_lookup_binds(monkeypatch, collection_name, method):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        receipt_before = await db.invoice_financial_commands.find_one({"_id": held["financial_command"]["id"]})
        sink = []
        capture_audit(monkeypatch, sink)
        restore = _fail(monkeypatch, db, collection_name, method)
        r = await _lookup(db, row)
        restore()
        assert r.status_code == 500 and "nothing is recorded unless all of its writes were" in r.json()["detail"], r.text
        # The bind, the receipt and the record are one transaction: none of them stands.
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
        assert await db.invoice_financial_commands.find_one({"_id": held["financial_command"]["id"]}) == receipt_before
        assert await db.billing_actions.count_documents({}) == 0
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"]
        assert outcome["outcome"] == "uncertain"
        again = await _lookup(db, row)
        assert again.status_code == 200 and again.json()["verdict"] == "bound", again.text
        assert await db.billing_actions.count_documents({}) == 1
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("collection_name, method", [("invoice_financial_commands", "find_one_and_update"),
                                                     ("invoices", "update_one"),
                                                     ("audit_log", "insert_one"),
                                                     ("billing_actions", "insert_one"),
                                                     ("commit", None)])
def test_a_failure_recording_an_answer_that_binds_nothing_writes_nothing(monkeypatch, collection_name, method):
    async def check(c, db, actors, actor):
        fake = _Stripe(make_session=False)
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        receipt_before = await db.invoice_financial_commands.find_one({"_id": held["financial_command"]["id"]})
        sink = []
        capture_audit(monkeypatch, sink)
        restore = _fail(monkeypatch, db, collection_name, method)
        r = await _lookup(db, row)
        restore()
        assert r.status_code == 500, r.text
        assert "could not be confirmed; the invoice was not changed" in r.json()["detail"], r.text
        # The row, the receipt's mark and its audit row are one transaction: none stands.
        assert await db.audit_log.count_documents({"action": "admin.billing.invoice.checkout_lookup.receipt_marked"}) == 0
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
        assert await db.invoice_financial_commands.find_one({"_id": held["financial_command"]["id"]}) == receipt_before
        assert await db.billing_actions.count_documents({}) == 0
        [outcome] = [a for a in sink if a["action"] == "admin.billing.invoice.checkout_lookup"]
        assert outcome["outcome"] == "uncertain"
        again = await _lookup(db, row)
        assert again.status_code == 200 and again.json()["verdict"] == "not_found", again.text
    asyncio.run(scenario(check, monkeypatch))


def test_an_unreadable_webhook_record_after_the_bind_keeps_the_bind_and_says_so(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        capture_audit(monkeypatch, [])
        restore = _failing(monkeypatch, db, "barn_invoice_billing_events", "find")
        r = await _lookup(db, row)
        restore()
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["bound"], body["events_to_resend"]) == ("bound", True, None)
        assert "could not be read" in body["next_step"]
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["state"] == "provider_pending"
    asyncio.run(scenario(check, monkeypatch))


def test_a_delivery_that_fails_while_the_bind_is_prepared_is_named_for_resend(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        sink = []
        capture_audit(monkeypatch, sink)
        from core import audit as audit_mod
        stored = audit_mod.record_required

        async def deliver_after_intent(**kwargs):
            entry = await stored(**kwargs)
            if (kwargs.get("metadata") or {}).get("phase") == "intent":
                # The session's completion arrives after the lookup's intent, before its bind.
                done = _event("evt_between", "checkout.session.completed", session, row,
                              payment_intent="pi_between", payment_status="paid")
                async with _hooks(db) as hook:
                    assert (await hook.post("/api/webhook/stripe-barn-invoices", json=done)).status_code == 200
            return entry
        monkeypatch.setattr("core.audit.record_required", deliver_after_intent)
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        assert [e["id"] for e in r.json()["events_to_resend"]] == ["evt_between"]
        assert (await db.barn_invoice_billing_events.find_one({"id": "evt_between"}))["processing_status"] == "failed"
    asyncio.run(scenario(check, monkeypatch))


def test_an_audit_store_that_cannot_take_the_intent_binds_nothing(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        capture_audit(monkeypatch, [])
        from core import audit as audit_mod

        async def unavailable(**kwargs):
            raise audit_mod.AuditUnavailable(kwargs.get("action"))
        monkeypatch.setattr("core.audit.record_required", unavailable)
        r = await _lookup(db, row)
        assert r.status_code == 503, r.text
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
        assert await db.billing_actions.count_documents({}) == 0
    asyncio.run(scenario(check, monkeypatch))


def test_a_lost_audit_outcome_is_reported_and_kept_on_the_record(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        capture_audit(monkeypatch, [])
        from core import audit as audit_mod
        stored = audit_mod.record_required

        async def outcome_lost(**kwargs):
            if (kwargs.get("metadata") or {}).get("phase") == "outcome":
                raise audit_mod.AuditUnavailable(kwargs.get("action"))
            return await stored(**kwargs)
        monkeypatch.setattr("core.audit.record_required", outcome_lost)
        r = await _lookup(db, row)
        assert r.status_code == 200, r.text
        body = r.json()
        # The lookup's effect stands, and the response says its outcome row was not stored.
        assert body["audit"]["audit_intent_recorded"] is True and body["audit"]["audit_outcome_recorded"] is False
        assert body["audit"]["audit_outcome"] == "success"
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert entry["verdict"] == "bound" and entry["audit_outcome_recorded"] is False
        assert body["audit"]["audit_action_id"] == entry["lookup_id"]
    asyncio.run(scenario(check, monkeypatch))


def test_a_failed_audit_status_write_after_the_bind_keeps_the_answer(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        capture_audit(monkeypatch, [])
        restore = _failing(monkeypatch, db, "billing_actions", "update_one")  # the only update_one there is note_audit's
        r = await _lookup(db, row)
        restore()
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["verdict"], body["bound"], body["audit_status_stored"]) == ("bound", True, False)
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        assert entry["verdict"] == "bound" and "audit_outcome_recorded" not in entry
        assert (await db.invoices.find_one({"id": row["id"]}))["financial_command"]["state"] == "provider_pending"
    asyncio.run(scenario(check, monkeypatch))


def test_a_lookup_whose_answer_was_lost_answers_again_without_binding(monkeypatch):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        session = fake.sessions[0]
        session.update(status="complete", payment_status="paid", payment_intent="pi_early")
        done = _event("evt_early", "checkout.session.completed", session, row, payment_intent="pi_early", payment_status="paid")
        async with _hooks(db) as hook:
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=done)).status_code == 200
        sink = []
        capture_audit(monkeypatch, sink)
        first = await _lookup(db, row)
        assert first.status_code == 200 and first.json()["verdict"] == "bound", first.text
        # Its answer never reaches the operator. A delivery that failed after the row's time, while the bind
        # committed, is not applied either; one already applied is not listed.
        [entry] = await db.billing_actions.find({}, {"_id": 0}).to_list(10)
        await db.barn_invoice_billing_events.insert_many([
            {"id": "evt_late", "type": "checkout.session.async_payment_failed", "object_id": session["id"],
             "processing_status": "failed", "received_at": datetime.now(timezone.utc).isoformat()},
            {"id": "evt_applied", "type": "checkout.session.async_payment_failed", "object_id": session["id"],
             "processing_status": "ok", "received_at": entry["bound_at"]}])
        held = await db.invoices.find_one({"id": row["id"]}, {"_id": 0})
        audited = len(sink)
        again = await _lookup(db, row)
        assert again.status_code == 409, again.text
        detail = again.json()["detail"]
        assert detail["code"] == "already_bound_by_lookup"
        assert session["id"] in detail["message"] and "nothing was looked up again" in detail["message"]
        assert detail["action"] == entry
        assert sorted(e["id"] for e in detail["events_to_resend"]) == ["evt_early", "evt_late"]
        assert "resend them from Stripe" in detail["next_step"]
        assert "evt_early" in detail["next_step"] and "evt_late" in detail["next_step"]
        assert "from its Dashboard for 15 days after the event was created" in detail["next_step"]
        # The session was paid when it was bound (Q33 on #1670): the answer names the checkout settle step for a
        # payment event that can no longer be resent, as the bind's own answer did.
        assert entry["session_payment_status"] == "paid"
        assert PAID_Q33 in detail["next_step"]
        # Answered from the earlier lookup's row: Stripe is not read, nothing is bound or recorded again.
        assert len(fake.list_calls) == 1 and len(sink) == audited
        assert await db.billing_actions.count_documents({}) == 1
        assert await db.invoices.find_one({"id": row["id"]}, {"_id": 0}) == held
        async with _hooks(db) as hook:  # the operator resends what it names
            assert (await hook.post("/api/webhook/stripe-barn-invoices", json=done)).status_code == 200
        paid = await db.invoices.find_one({"id": row["id"]})
        assert paid["status"] == "paid" and paid["financial_command"] is None
    asyncio.run(scenario(check, monkeypatch))


def test_a_lookup_again_on_a_row_that_kept_no_payment_status_does_not_call_it_unpaid(monkeypatch):
    """A bind row written before rows kept the session's payment status (CodeRabbit on #1714): a lookup again says
    the status was not recorded and the session may already be paid, and does not speak of the session as one still to
    be paid. Its settle-step sentence is said as a possibility, with what a complete session can have become instead:
    a returned bank transfer, which leaves the invoice held (Q33 on #1670; CodeRabbit on #1783)."""
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        fake.sessions[0].update(status="complete", payment_status="paid", payment_intent="pi_paid")
        capture_audit(monkeypatch, [])
        first = await _lookup(db, row)
        assert first.status_code == 200 and first.json()["verdict"] == "bound", first.text
        await db.billing_actions.update_many({}, {"$unset": {"session_payment_status": ""}})
        again = await _lookup(db, row)
        assert again.status_code == 409, again.text
        detail = again.json()["detail"]
        assert detail["events_to_resend"] == [] and "session_payment_status" not in detail["action"]
        step = detail["next_step"]
        assert "payment status was not recorded" in step and "may already be paid" in step
        assert "once the session is paid or expired" not in step
        assert PAID_Q33 not in step and IF_PAID_Q33 in step, step
        assert " If it was returned instead, and that event can no longer be resent, the invoice stays held." in step
    asyncio.run(scenario(check, monkeypatch))


@pytest.mark.parametrize("case", ["unconfirmed", "unreadable"])
def test_a_lookup_again_after_a_bind_says_what_it_could_read(monkeypatch, case):
    async def check(c, db, actors, actor):
        fake = _Stripe()
        row, _ = await _setup(c, actors, actor, monkeypatch, fake, db=db)
        await _lose_reply(c, db, row)
        capture_audit(monkeypatch, [])
        if case == "unconfirmed":
            # The bind's transaction commits, but its acknowledgement is lost: the lookup answers 500.
            from core import invoice_checkout_lookup as lookup_mod
            commit = lookup_mod.bind_and_record

            async def committed_then_lost(*args, **kwargs):
                await commit(*args, **kwargs)
                raise pymongo.errors.AutoReconnect("connection closed")
            monkeypatch.setattr(lookup_mod, "bind_and_record", committed_then_lost)
            first = await _lookup(db, row)
            monkeypatch.setattr(lookup_mod, "bind_and_record", commit)
            assert first.status_code == 500 and "Run the lookup again" in first.json()["detail"], first.text
        else:
            assert (await _lookup(db, row)).status_code == 200
        restore = _failing(monkeypatch, db, "barn_invoice_billing_events", "find") if case == "unreadable" else None
        again = await _lookup(db, row)
        if restore:
            restore()
        assert again.status_code == 409, again.text
        detail = again.json()["detail"]
        assert detail["code"] == "already_bound_by_lookup" and detail["action"]["verdict"] == "bound"
        if case == "unreadable":
            assert detail["events_to_resend"] is None and "could not be read" in detail["next_step"]
        else:
            assert detail["events_to_resend"] == [] and "No unapplied delivery" in detail["next_step"]
            # CodeRabbit on #1714 (51d08267): the row keeps the status the session had when it was bound, so the
            # answer says so, as the paid and unknown branches do, and never speaks of the payment as still to come.
            assert "unpaid when it was bound, so it may since have been paid or expired" in detail["next_step"]
            assert "once the session is paid" not in detail["next_step"]
        # An open session, not paid at the bind: no paid session's Q33 sentence, but what follows if it has been
        # paid since (CodeRabbit on #1714).
        assert PAID_Q33 not in detail["next_step"] and IF_PAID_Q33 in detail["next_step"]
        assert "for 15 days after the event was created" in detail["next_step"]
        assert len(fake.list_calls) == 1 and await db.billing_actions.count_documents({}) == 1
    asyncio.run(scenario(check, monkeypatch))
