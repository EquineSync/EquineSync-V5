"""A provider-invoice checkout whose Stripe reply was lost (FF-33-R001, PR 3).

The provider checkout (`routes/service_provider_payments.py`) claims the invoice
(`core/financial_effect_claims.py`: a pending `financial_effect` on the invoice
itself), then asks Stripe for a Checkout Session. When that call raises, the
claim stays pending and the invoice is held for good: the projection refuses
every payment while a claim is pending, and no webhook can match an attempt
that recorded no session (`_provider_session_matches`).

An operator asks Stripe which session, if any, the attempt made, as for barn
invoices (`core/invoice_checkout_lookup.py`, whose window, Stripe read, minimum
age and 30-day rule this reuses). Stripe is read, never written, and no money
moves. One session is bound, and only when:

* its metadata names this invoice;
* Stripe created it within the attempt's window, measured from the claim;
* no earlier attempt on this invoice recorded it (`financial_effects`);
* it is the only such session in the window;
* Stripe has not expired it more than RESEND_WINDOW ago;
* today's quote for the invoice exists, and the session is a payment-mode
  session in USD, on a known rail, for that quote's charge on that rail (the
  provider claim freezes nothing, so the quote is today's, as the checkout's
  was computed from the same invoice);
* its money goes to the payee, as far as that can be established (Q34 on #1670
  and its addendum; `destination`):
  - a session with a PaymentIntent binds on Stripe's own record: its
    destination, fee, amount and currency are what the checkout would have asked
    for, the destination is today's payee account and, where the invoice stores
    one, that account; the account recorded is the one Stripe shows;
  - a session that names its destination in its metadata (Q35) is compared
    directly when unpaid; when paid, a named account that is not Stripe's
    destination differs; a value that is not an account id differs, with no
    fall back to the inference;
  - otherwise Stripe shows no destination, and a bind is an inference, made only
    when today's payee account is the invoice's stored one and the payee row's
    `stripe_connect_created_at` (onboarding writes the account only when the row
    has none, and stamps it) is before the claim. The invoice and the row are
    marked so (`checkout_lookup_bind`, `destination_basis`), and the payment
    webhook confirms the PaymentIntent's destination before it marks such an
    invoice paid.

Binding records on the invoice what the checkout records when Stripe answers
(the same function, `routes.service_provider_payments.provider_checkout_record`),
so the session's own payment webhooks finish the attempt, and completes the held claim with the session, as `financial_effect_claims.
complete` does, in one transaction with the lookup's billing-actions row. Every
other answer is reported, its row written in a transaction whose first write
holds the invoice as read (a private field set and removed), and the invoice
stays held. Both are conditioned on the invoice as read before Stripe was asked:
the held claim exactly, no session, and every field of the invoice the lookup
reads to decide and to record (AS_READ_FIELDS; the payee's own row is another
document). So the checkout's own late reply, another lookup, or any other write
to those fields that wrote it first makes the lookup refused as
changed_during_read; one that comes after waits for the commit. After a bind,
the checkout's late reply then matches nothing, as its claim is completed; after
an answer that binds nothing, it lands as it would have.

A bound session's unpaid expiry releases the provider invoice, as any recorded session's does (FF-33-R001 PR 4,
`routes.service_provider_payments.expire_provider_checkout`), behind this lookup's switch, so the next step says so, as
the barn lookup's does. An expiry delivered while that switch was off is recorded as ignored, and Stripe's resend of it
is answered as a duplicate, so it cannot release the invoice: the lookup reads the webhook record for one
(`deliveries`, the first review of PR 4), and a session whose expiry is recorded so is answered as held, for the
checkout release step (FF-33-R001 PR 5, Q4 on #1670; core/checkout_release.py), which reads the session from Stripe
again and releases the invoice as its expiry would have. Behind its own switch,
FINANCE_FEATURES=provider_checkout_lookup (Q36 on #1714).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core import invoice_checkout_lookup as shared
from core import platform_service_fee as psf

LEDGER_ACTION = "provider_invoice.checkout_lookup"
AUDIT_ACTION = "admin.billing.provider_invoice.checkout_lookup"
EVENTS = "provider_billing_events"
RAILS = {tuple(types): rail for rail, types in psf.STRIPE_PAYMENT_METHOD_TYPES.items()}

# FF-33-R001 PR 4: the release acts on expiries delivered while it is in effect. The webhook records one delivered
# before (while the switch was off, or, with it on, before this release was deployed, when the webhook ignored every
# expiry: the second review) as ignored, and the ledger answers a resend of an ignored event as a duplicate
# (`connect_webhook_ledger.claim`), so that expiry cannot release the invoice. Where the webhook record shows the
# session's expiry so, the answer says the invoice stays held, asks for no resend (the first review) and names the
# checkout release step (FF-33-R001 PR 5); where the record could not be read, it says what a resend of such an expiry
# does, just after saying an expiry releases it, and names the same step.
NOT_IN_EFFECT = ("before the webhook acted on provider invoices' expiries (before that change was deployed, or "
                 "while FINANCE_FEATURES=provider_checkout_lookup was off)")
IGNORED_UNREAD = (f" An expiry delivered {NOT_IN_EFFECT} is the exception: it is recorded as ignored, and Stripe's "
                  "resend of it is answered as a duplicate, so it cannot release the invoice; release it with "
                  f"{shared.RELEASE_STEP}.")
IGNORED_EXPIRY = (f"Its expiry event was delivered {NOT_IN_EFFECT}, so it is recorded as ignored: Stripe's "
                  "resend of it is answered as a duplicate and cannot release the invoice. The invoice stays held; "
                  f"release it with {shared.RELEASE_STEP}, which reads the session from Stripe again.")
# Q32's reason (`invoice_checkout_lookup`: a session expired more than 30 days ago is not bound, as its expiry event,
# a bind's only exit, can no longer be resent) holds for an expiry recorded as ignored, whose resend is a duplicate:
# binding it would leave the invoice held with no way out, so it is not bound and the claim stays held, where the
# checkout release step acts (the second review of PR 4; FF-33-R001 PR 5).
EXPIRY_IGNORED = "expiry_ignored"
EXPIRY_IGNORED_STEP = (f"Stripe expired this attempt's Checkout Session unpaid, and its expiry event was delivered "
                       f"{NOT_IN_EFFECT}, so it is recorded as ignored and Stripe's resend of it is answered as a "
                       "duplicate: binding the session would leave the invoice held with no way out. Nothing was bound "
                       f"and the invoice stays held; release it with {shared.RELEASE_STEP}.")
RECORD_UNREADABLE = ("The webhook record could not be read, so whether this session's expiry was recorded as ignored "
                     "is not known; nothing was bound or changed. Run the lookup again.")
EXPIRED = "checkout.session.expired"


async def expiry_ignored(db, session_id: str) -> bool:
    """Whether the webhook record holds this session's expiry recorded as ignored. A session the lookup binds names
    this invoice in its metadata, so the webhook ignores its expiry only when the release was not in effect. Raises if
    the record cannot be read."""
    found = await db[EVENTS].find_one({"object_id": session_id, "type": EXPIRED, "processing_status": "ignored"},
                                      {"_id": 0, "id": 1})
    return found is not None


async def deliveries(db, session_id: str) -> Tuple[List[Dict[str, Any]], bool]:
    """What the webhook record shows of this session's deliveries: those not recorded as applied that reached us
    before now (`invoice_checkout_lookup.events_to_resend`), and whether its expiry is recorded as ignored. Raises if
    the record cannot be read."""
    resend = await shared.events_to_resend(db, session_id, before=shared.now_iso(), collection=EVENTS)
    return resend, await expiry_ignored(db, session_id)


def refusal(invoice: Dict[str, Any]) -> Optional[str]:
    """Why this provider invoice has no lost checkout reply to look up, or None. An open invoice that records its
    checkout's session and no payment is held by that session (`project_provider_invoice`), not by a lost reply: its own
    webhooks finish it, and the checkout release step releases it once Stripe has expired it unpaid and its expiry
    cannot (the lead's answer 2 on #1920)."""
    effect = invoice.get("financial_effect")
    session_id = invoice.get("stripe_checkout_session_id")
    if not effect and session_id and invoice.get("status") in {"open", "overdue"} \
            and not invoice.get("stripe_payment_intent_id"):
        return (f"This invoice is held by its checkout's recorded Stripe session {session_id}, not by a lost reply; "
                "there is nothing to look up. Its own webhooks finish the attempt: a payment settles it, and an expiry "
                "releases the invoice. If Stripe has expired it unpaid and its expiry did not release the invoice, "
                f"release it with {shared.RELEASE_STEP}.")
    if not effect:
        return "This invoice is not held by a payment attempt; there is nothing to look up."
    if effect.get("kind") != "checkout":
        return "This invoice is held by another change, not a checkout; there is nothing to look up."
    if effect.get("state") != "pending":
        return "This checkout is not waiting on a lost Stripe reply; there is nothing to look up."
    if invoice.get("stripe_checkout_session_id"):
        return ("This invoice already records a Stripe session beside its held checkout. This lookup does not cover "
                "that; it needs manual reconciliation.")
    return None


def recorded_elsewhere(invoice: Dict[str, Any]) -> List[str]:
    """Sessions earlier attempts on this invoice recorded, from their completed claims."""
    return [p["provider_id"] for p in invoice.get("financial_effects") or [] if p.get("provider_id")]


def rail_of(session: Dict[str, Any]) -> Optional[str]:
    return RAILS.get(tuple(session.get("payment_method_types") or ()))


def candidates(sessions: Iterable[Dict[str, Any]], *, invoice_id: str, gte: int, lte: int,
               elsewhere: Iterable[str]) -> List[Dict[str, Any]]:
    """Sessions for this invoice that Stripe created in the attempt's window and no earlier attempt recorded."""
    skip = set(elsewhere)
    return [s for s in sessions
            if (s.get("metadata") or {}).get("provider_invoice_id") == invoice_id
            and isinstance(s.get("created"), int) and gte <= s["created"] <= lte
            and s.get("id") not in skip]


def charge_on(projection: Dict[str, Any], rail: Optional[str]) -> Optional[Dict[str, Any]]:
    """Today's charge for the invoice on this rail, or None when it has no quote or the rail is unknown."""
    if rail is None or not projection.get("collectable") or not projection.get("quote"):
        return None
    return psf.charge_for_rail(projection["quote"], rail)


def differs(session: Dict[str, Any], *, charge: Optional[Dict[str, Any]], intent: Optional[Dict[str, Any]]) -> List[str]:
    """What in this session, and in its PaymentIntent when it has one, differs from what the checkout would have
    asked Stripe for today."""
    out = []
    if session.get("mode") != "payment":
        out.append("mode")
    if str(session.get("currency") or "").upper() != "USD":
        out.append("currency")
    if charge is None:
        out.append("payment_method")
    elif session.get("amount_total") != charge["amount_cents"]:
        out.append("amount")
    if intent is not None and charge is not None:
        if intent.get("amount") != charge["amount_cents"] and "amount" not in out:
            out.append("amount")
        if str(intent.get("currency") or "").upper() != "USD" and "currency" not in out:
            out.append("currency")
        if intent.get("application_fee_amount") != charge["application_fee_cents"]:
            out.append("fee")
    return out


# The destination a checkout names on its session (Q34, point 4). The one definition: the provider checkout writes it
# under this name, imported from here (routes/service_provider_payments.py, the metadata PR; Q35 on #1670), so the
# reader and the writer cannot drift apart. Sessions made before that change carry no such key.
METADATA_KEY = "provider_connect_account_id"
_ACCOUNT_ID = re.compile(r"acct_[A-Za-z0-9_]+")  # the shape of a Connected Account id
STRIPE, SESSION_METADATA, INFERRED = "stripe", "session_metadata", "inferred"  # how a bound destination is known


def _earlier(when: Any, than: str) -> bool:
    """Whether the stored time `when` is before `than`; False when it is missing or unreadable."""
    try:
        a, b = datetime.fromisoformat(when), datetime.fromisoformat(than)
    except (TypeError, ValueError):
        return False
    a, b = (x if x.tzinfo else x.replace(tzinfo=timezone.utc) for x in (a, b))
    return a < b


def destination(session: Dict[str, Any], *, account: Optional[str], stored_account: Optional[str],
                intent: Optional[Dict[str, Any]], account_since: Any, claimed_at: str
                ) -> Tuple[List[str], Optional[str], Optional[str]]:
    """Where the session's money goes, as far as it can be established (Q34 on #1670 and its addendum): what
    differs, the account to record, and how it is known.

    * A session with a PaymentIntent: Stripe's own record. Its destination must be today's payee account and, when
      the invoice stores one, that account; the account recorded is the one Stripe shows. A session Stripe reports
      paid is judged on its PaymentIntent only: one that names none differs (`payment_intent_missing`).
    * A session that names its destination in its metadata (METADATA_KEY), Q35 on #1670: unpaid, it is compared
      directly, the same way, and is not an inference; with no stored account it shows which account the lost
      checkout named. Paid, Stripe's record governs, and a named account that is not the PaymentIntent's
      destination differs (`destination_metadata_differs`). A value that is not an account id differs
      (`destination_metadata_unreadable`), never falling back to the inference.
    * Otherwise Stripe shows no destination, and a bind rests on an inference from stored facts: today's payee
      account must be the invoice's stored one, and stored data must show it unchanged since the claim. Onboarding
      writes a payee's account only when the row has none, and stamps `stripe_connect_created_at`
      (`routes/service_provider_payments.py`, `routes/provider_practices.py`), so that time must be before the
      claim's `started_at`."""
    if not account:
        return ["payee_account_missing"], None, None
    if intent is None and session.get("payment_status") == "paid":
        return ["payment_intent_missing"], None, None
    meta = session.get("metadata") or {}
    named = meta.get(METADATA_KEY) if METADATA_KEY in meta else None
    if METADATA_KEY in meta and not (isinstance(named, str) and _ACCOUNT_ID.fullmatch(named)):
        return ["destination_metadata_unreadable"], None, None
    known = None
    if intent is not None:
        known, basis = (intent.get("transfer_data") or {}).get("destination"), STRIPE
        if named is not None and named != known:
            return ["destination_metadata_differs"], None, None
    elif named is not None:
        known, basis = named, SESSION_METADATA
    if known is not None or intent is not None:
        if known != account:
            return ["destination"], None, None
        if stored_account and stored_account != known:
            return ["payee_account_changed"], None, None
        return [], known, basis
    if not stored_account:
        return ["payee_account_unrecorded"], None, None
    if account != stored_account:
        return ["payee_account_changed"], None, None
    if not _earlier(account_since, claimed_at):
        return ["payee_account_unproven"], None, None
    return [], account, INFERRED


async def account_since(db, invoice: Dict[str, Any], payee_kind: str) -> Any:
    """When onboarding created the payee's Connected Account (`stripe_connect_created_at` on the practice or on
    the provider's user row), or None."""
    from core import provider_payee
    if payee_kind == provider_payee.PAYEE_PRACTICE:
        row = await db.provider_practices.find_one({"id": invoice.get("payee_id")}, {"_id": 0, "stripe_connect_created_at": 1})
    else:
        row = await db.users.find_one({"id": invoice.get("provider_user_id")}, {"_id": 0, "stripe_connect_created_at": 1})
    return (row or {}).get("stripe_connect_created_at")


def shown(session: Dict[str, Any], found: Optional[List[str]]) -> Dict[str, Any]:
    """A session as the answer lists it. `differs` is None for a session not compared with the attempt (when there
    are several, or the lookup stopped first), so none reads as matching."""
    return {"id": session.get("id"), "status": session.get("status"), "payment_status": session.get("payment_status"),
            "amount_total": session.get("amount_total"), "currency": session.get("currency"),
            "created": session.get("created"), "expires_at": session.get("expires_at"),
            "payment_method_types": session.get("payment_method_types"), "differs": found}


def read_intent(client, intent_id: str) -> Dict[str, Any]:
    """The session's PaymentIntent, which carries where its money went. Raises what Stripe raises."""
    return shared.plain(client.v1.payment_intents.retrieve(intent_id))


def no_quote(projection: Dict[str, Any], invoice: Dict[str, Any]) -> Dict[str, Any]:
    """The projection with its hold named, for an invoice with no payment quote today."""
    hold = projection.get("collection_hold") or f"The invoice has no payable balance (status {invoice.get('status')})."
    return {**projection, "collection_hold": hold}


def checkout_payer(session: Dict[str, Any], effect: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Who opened the payment, as the checkout records it (FF-27-R010), from the session's own metadata: the
    checkout writes the payer there when it has one, and the claim names who pressed pay."""
    meta = session.get("metadata") or {}
    if not meta.get("payer_kind"):
        return None
    return {"kind": meta["payer_kind"], "id": meta.get("payer_id") or None, "basis_ref": meta.get("payer_basis_ref"),
            "by": effect.get("actor_id")}


# Every field of the invoice the lookup reads to decide and to record: the projection's inputs
# (`billing_projection.project_provider_invoice`) and the payee (`provider_payee.load_payee_row`). The payee's own
# row, read for its account, is another document and is not in the condition.
AS_READ_FIELDS = ("status", "total", "currency", "settlement_status", "stripe_payment_intent_id",
                  "amount_charged_cents", "refunded_amount_cents", "returned_payment_fee_due_cents", "paid_amount",
                  "amount_paid", "amount_remaining", "allocations", "provider_user_id", "payee_kind", "payee_id",
                  "payee_connect_account_id")


def _as_read(invoice: Dict[str, Any]) -> Dict[str, Any]:
    """The invoice as read before Stripe was asked: the same held claim exactly, no session, and every field in
    AS_READ_FIELDS as it was (or still absent)."""
    return {"id": invoice["id"], "financial_effect": invoice["financial_effect"],
            "stripe_checkout_session_id": invoice.get("stripe_checkout_session_id"),
            **{k: invoice[k] if k in invoice else {"$exists": False} for k in AS_READ_FIELDS}}


async def bind_and_record(db, invoice: Dict[str, Any], *, session_id: str, record: Dict[str, Any],
                          row: Dict[str, Any], now_iso: str, basis: str) -> Optional[Dict[str, Any]]:
    """Record the session on the invoice as the checkout would have, complete the held claim with it (as
    `financial_effect_claims.complete` does), and write the lookup's row, in one transaction: all of it stands
    or none does. The invoice write is conditioned on the invoice as read; when it has moved, nothing is written
    and None is returned. The invoice is marked with the session bound and how its destination is known
    (`checkout_lookup_bind`), so a reader can tell the account Stripe paid from the account the checkout would have
    paid, and the payment webhook confirms that session's destination before marking the invoice paid."""
    proof = {**invoice["financial_effect"], "state": "completed", "completed_at": now_iso, "provider_id": session_id,
             "bound_by_lookup": row["lookup_id"]}
    marker = {"lookup_id": row["lookup_id"], "destination_basis": basis, "session_id": session_id}

    async def apply(session):
        changed = await db.provider_invoices.update_one(
            _as_read(invoice), {"$set": {**record, "financial_effect": None, "checkout_lookup_bind": marker},
                                "$push": {"financial_effects": proof}},
            session=session)
        if changed.matched_count != 1:
            raise shared._InvoiceMoved()
        stored = {**row, "bound_at": now_iso}
        await db.billing_actions.insert_one(dict(stored), session=session)
        return stored

    return await shared._in_transaction(db, apply)


async def record_unbound(db, invoice: Dict[str, Any], row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Write the row of a lookup that binds nothing, in one transaction whose first write holds the invoice as
    read (it sets HOLD_FIELD and removes it again, so the invoice commits unchanged but is in the transaction's
    writes). A late reply or a bind that wrote the invoice first makes it find the invoice moved: None, and
    nothing written; one that writes after the hold waits for this commit."""
    scope = _as_read(invoice)

    async def apply(session):
        held = await db.provider_invoices.update_one(scope, {"$set": {shared.HOLD_FIELD: row["lookup_id"]}},
                                                     session=session)
        if held.matched_count != 1:
            raise shared._InvoiceMoved()
        released = await db.provider_invoices.update_one(
            {"id": scope["id"], shared.HOLD_FIELD: row["lookup_id"]}, {"$unset": {shared.HOLD_FIELD: ""}},
            session=session)
        if released.modified_count != 1:
            raise RuntimeError("the invoice's lookup hold was not removed; nothing is written")
        await db.billing_actions.insert_one(dict(row), session=session)
        return row

    return await shared._in_transaction(db, apply)


async def earlier_bind(db, invoice: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The row of the lookup that recorded this invoice's session, or None: its answer may never have reached
    the operator, so a lookup again is answered from this row, never by binding again."""
    session_id = invoice.get("stripe_checkout_session_id")
    if invoice.get("financial_effect") or not session_id:
        return None
    return await db.billing_actions.find_one(
        {"action": LEDGER_ACTION, "invoice_id": invoice["id"], "session_id": session_id, "verdict": shared.BOUND},
        {"_id": 0})


MISMATCH_STEP = ("Stripe has a Checkout Session for this invoice that this lookup cannot bind: it differs from what the "
                 "checkout would make today, or the payee's account cannot be shown to be the one the checkout paid "
                 "(the differences listed say which). Nothing was bound and the invoice stays held; review the session "
                 "in Stripe and the payee's account.")


def next_step(verdict: str, projection: Optional[Dict[str, Any]] = None) -> str:
    """The barn lookup's words for an answer that binds nothing, except a mismatch, which here also covers the
    payee's account, the payment method and the fee, and an expiry recorded as ignored, which only a provider invoice
    can have."""
    if verdict == EXPIRY_IGNORED:
        return EXPIRY_IGNORED_STEP
    return MISMATCH_STEP if verdict == shared.MISMATCH else shared.next_step(verdict, projection)


# A lookup again is answered from the bind's row, whose statuses are the session's then, never Stripe's now
# (CodeRabbit on #1714 and the seventh to tenth independent reviews). Each answer is three parts: what the webhook
# record shows, what the session was at the bind and can have become since, and a resend only where one can help. An
# expiry releases the invoice (FF-33-R001 PR 4), so an unpaid session is answered as the barn lookup answers it.
_AT_BIND = {
    "paid": ("The session was paid when it was bound; its payment webhooks finish the attempt.",
             " If the invoice still shows this attempt held, resend its events from Stripe."),
    # An open session may still be open, or have completed as a bank transfer since returned (the eleventh review).
    "open": ("The session was open and unpaid when it was bound, so it may since have been paid or have expired; its "
             "own webhooks finish the attempt either way, as an expiry releases the invoice.",
             " If it was paid or has expired, or completed as a bank transfer that has since settled or been returned, "
             "and the invoice still shows this attempt held, resend its events from Stripe."),
    "complete": ("The session was complete but not yet paid when it was bound: a bank transfer, which "
                 "checkout.session.async_payment_succeeded settles or checkout.session.async_payment_failed marks "
                 "returned.",
                 " If it has settled or been returned and the invoice still shows this attempt held, resend its events "
                 "from Stripe."),
    "expired": ("The session had already expired unpaid when it was bound, so its expiry event releases the invoice.",
                " If the invoice still shows this attempt held, resend that event from Stripe."),
    None: ("The session was not paid when it was bound, so it may since have been paid or have expired.",
           " If it was paid or has expired, or completed as a bank transfer that has since settled or been returned, "
           "and the invoice still shows this attempt held, resend its events from Stripe."),
}


def _record_part(resend: Optional[List[Dict[str, Any]]]) -> str:
    """What the webhook record shows of the session's deliveries."""
    if resend is None:
        return ("The webhook record could not be read, so deliveries of its events that may not have been applied "
                "are not listed; " + shared.UNREAD_RESEND)
    if resend:
        return ("These deliveries of its events are not recorded as applied; resend them from Stripe (one already "
                "applied is answered as a duplicate): " + ", ".join(r["id"] for r in resend) + ".")
    return "No unapplied delivery of its events is on record here."


def _past_limits(*, paid: bool, expired: bool, transfer: bool) -> str:
    """What follows Stripe's resend limits. A paid session: the settle step (Q33 on #1670). An expired one: the checkout
    release step (FF-33-R001 PR 5). Any other may be paid yet (CodeRabbit on #1714), so the settle step
    is said as a possibility, beside what an expiry or a return past the limits leaves (CodeRabbit on #1783); a bank
    transfer cannot expire. The barn lookup's words."""
    if paid:
        return shared.SETTLE_STEP
    if expired:
        return shared.RELEASE_PAST_LIMIT
    return shared.SETTLE_STEP_IF_PAID + (shared.RETURNED_PAST_LIMIT if transfer else shared.UNPAID_PAST_LIMIT)


def already_bound(row: Dict[str, Any], resend: Optional[List[Dict[str, Any]]], *,
                  ignored: Optional[bool] = False) -> Dict[str, Any]:
    """The 409 answer to a lookup of a checkout an earlier lookup bound, from that lookup's row. Its own webhooks finish
    it: a payment, or an expiry, which releases the invoice (FF-33-R001 PR 4). A session that was paid when it was
    bound is answered as the bind was (Q33 on #1670), and so is one whose destination was inferred. Every answer asks
    for a resend where one can help, so each names Stripe's limits and what follows them. `ignored`: the record
    shows the session's expiry recorded as ignored (`deliveries`); then no resend is asked, and the answer names the
    checkout release step (FF-33-R001 PR 5)."""
    status = row.get("session_status")
    paid, expired = row.get("session_payment_status") == "paid", status == "expired"
    transfer = status == "complete" and not paid  # a bank transfer, which cannot expire
    answer = {"code": shared.ALREADY_BOUND,
              "message": (f"An earlier lookup recorded this checkout's Stripe session {row['session_id']}; nothing was "
                          "looked up again."),
              "action": row, "events_to_resend": resend}
    if ignored and resend is not None and not paid and not transfer:
        return {**answer, "next_step": "Stripe expired this session unpaid. " + IGNORED_EXPIRY}
    then, advice = _AT_BIND["paid" if paid else status if status in _AT_BIND else None]
    # With the record unread, one that can have expired may have done so before the release was in effect: said just
    # after the release is (the second review). An expired session gets no payment webhook to confirm an inferred
    # destination (the ninth independent review).
    notes = ((IGNORED_UNREAD if resend is None and not paid and not transfer else "")
             + (INFERRED_STEP if row.get("destination_basis") == INFERRED and not expired else ""))
    return {**answer,
            "next_step": (_record_part(resend) + " " + then + (advice if resend == [] else "") + notes
                          + shared.RESEND_LIMIT + _past_limits(paid=paid, expired=expired, transfer=transfer)
                          + shared.resend_deadline(status, row.get("session_expires_at")))}


INFERRED_STEP = (" Its destination is the account the checkout would have paid, inferred from stored data: Stripe "
                 "does not show where an unpaid session pays, so the payment webhook confirms it against the "
                 "PaymentIntent before the invoice is marked paid, and holds it if Stripe paid another account.")


def bound_next_step(session: Dict[str, Any], resend: Optional[List[Dict[str, Any]]], *, now: datetime,
                    basis: Optional[str] = None, ignored: Optional[bool] = False) -> str:
    """The next step a bind's answer gives, worded by what the session can still do (the tenth independent review
    read every combination): a record that could not be read is never called empty, a bank transfer still to settle
    is named as one, and an expired session, which its expiry event releases (FF-33-R001 PR 4), is asked for that
    event, unless the record shows that event ignored before the release was in effect (`ignored`, the first review
    of PR 4): then no resend is asked, and the answer names the checkout release step. Stripe sends that event only once it has expired
    the session, so the record can show it for a session Stripe listed open at the read, expired during the bind (the
    third review of PR 4)."""
    status, expires = session.get("status"), session.get("expires_at")
    paid, expired = session.get("payment_status") == "paid", status == "expired"
    transfer = status == "complete" and not paid
    unread = resend is None
    text = "The session is recorded on the invoice."
    if ignored and not unread and not paid and not transfer:
        return (text + (" Stripe reports it expired. " if expired else
                        f" Stripe listed it {status}, but has since expired it unpaid. ") + IGNORED_EXPIRY)
    # The record cannot show whether an expiry came before the release was in effect, for a session that has expired
    # or still can, during the bind as after it (the fourth review of PR 4).
    caveat = IGNORED_UNREAD if unread and not paid and not transfer else ""
    asks = False  # whether the answer asks for a resend, and so names Stripe's resend limits
    if resend:
        reported = (shared.BANK_TRANSFER_PENDING if transfer else
                    "Stripe reports it expired, so its expiry event releases the invoice." if expired else
                    f"Stripe reports it {status}.")
        text += (f" {reported} These deliveries of its events reached us before it was recorded, so "
                 "they may not have been applied; resend them from Stripe (one already applied is answered as a "
                 "duplicate): " + ", ".join(r["id"] for r in resend) + ".")
        asks = True
    elif status == "open" and isinstance(expires, int) and expires <= now.timestamp():
        text += (" Stripe still lists it open, but its expiry time has passed; unless it was completed first, Stripe "
                 "expires it and its expiry event releases the invoice." + caveat)
    elif status == "open":
        when = (datetime.fromtimestamp(expires, tz=timezone.utc).strftime("%d %b %Y %H:%M UTC")
                if isinstance(expires, int) else "its expiry time")
        text += (f" Stripe expires it unpaid at {when} unless it is completed first. Either way its own webhooks "
                 "finish the attempt: an expiry releases the invoice." + caveat + " A card payment settles it "
                 "through checkout.session.completed. A bank transfer completes unpaid and stays processing until "
                 "checkout.session.async_payment_succeeded settles it, or checkout.session.async_payment_failed marks "
                 "it returned.")
    elif expired:
        text += " Stripe reports it expired, so its expiry event releases the invoice." + caveat
        if not unread:
            text += (" No unapplied delivery of its events is on record here; if the invoice still shows this attempt "
                     "held, resend that event from Stripe.")
            asks = True
    elif transfer:
        text += " " + shared.BANK_TRANSFER_PENDING
        if not unread:
            text += (" No unapplied delivery of its events is on record here; if it has settled or been returned and "
                     "the invoice still shows this attempt held, resend its events from Stripe.")
            asks = True
    elif unread:
        text += f" Stripe reports it {status}."
    else:
        text += (f" Stripe reports it {status}, and no unapplied delivery of its events is on record here; if the "
                 "invoice still shows this attempt held, resend its events from Stripe.")
        asks = True
    if unread:
        text += (" The webhook record could not be read, so deliveries answered before the bind are not listed; "
                 + shared.UNREAD_RESEND)
        asks = True
    if basis == INFERRED and not expired:  # no payment webhook comes to confirm it
        text += INFERRED_STEP
    # Not paid at the bind, it may be paid yet (Q33 on #1670, CodeRabbit on #1714). The settle step follows the
    # resend limits, never before them (the review of the settle PR).
    if asks:
        text += shared.RESEND_LIMIT + _past_limits(paid=paid, expired=expired, transfer=transfer)
    elif paid:
        text += shared.SETTLE_STEP
    return text + shared.resend_deadline(status, expires)
