"""The checkout release step (FF-33-R001 PR 5, Q4 on #1670): a checkout's hold on an invoice is released on a complete
negative answer from Stripe.

Q4 (the lead, 23 Nov 2026): yes on evidence, a complete negative answer from Stripe (R-420-D02); an unknown state stays
blocked (D-04). The Founder super-admin acts, with a reason and step-up, through the gate each checkout lookup uses (H3,
a financial repair). The lead's answer 2 on #1920: the release acts on the hold itself, not only on a pending claim.

Two holds are released:

* A claim, held because the checkout's Stripe reply was lost (barn: `financial_command` processing with no session;
  provider: a pending `financial_effect`). Stripe's list of the attempt's window (the lookup's window and read:
  `core/invoice_checkout_lookup.py`) must be read to its end, once that window has closed (an hour after the attempt
  started: until then a session its checkout request made may still appear, so the list is not yet a complete answer;
  the first review of PR 5), and every session in it for this invoice that no
  other attempt recorded must be one Stripe expired unpaid. None at all is such an answer too. So is a session the lookup
  left unbound because its expiry can no longer release the invoice: one expired more than 30 days ago
  (`expired_past_resend`, Q32), or, on a provider invoice, one whose expiry was recorded as ignored (`expiry_ignored`).
  An open session can still take a payment, and a complete one has taken one or is a bank transfer still to settle or
  be returned: either blocks. The claim is released and kept as released (barn: its receipt; provider: the proof pushed
  to `financial_effects`, as a completed claim is kept), with nothing else on the invoice changed.
* A recorded session, bound by the lookup or recorded by an ordinary checkout, whose expiry did not release the invoice:
  delivered while the provider release was not in effect (recorded as ignored), recorded as failed, or never delivered.
  The session is read fresh; Stripe must report it expired and unpaid, no delivery of its events may still be being
  processed, and the webhook's own rule for that expiry must accept it (`barn_invoice_payments.expiry_applies`,
  `service_provider_payments.provider_expiry_applies`). The release writes what that expiry writes, and on a barn
  invoice releases the claim and its receipt as the expiry does (state `expired`). A barn invoice that records its
  session with no claim, as invoices did before claims were kept, is released the same way, with no claim or receipt to
  release (CodeRabbit on #1928).

With the release's switch on, a barn checkout asks Stripe for its session only within `ASK_STRIPE_WITHIN` of taking its
claim, and offers a session only once it is recorded on the invoice (`routes/billing.py`, CodeRabbit on #1928): so no
session a checkout makes can be created after the last second Stripe lists for its attempt, and a release never leaves a
session it could not see bound to nothing.

Stripe is read, never written, and no money moves. Every refusal is answered before anything is written. A release is
written in one MongoDB transaction with its billing-actions row, conditioned on the invoice (and a barn claim's receipt)
as read before Stripe was asked, so a write that lands meanwhile makes it refused as changed_during_read, with nothing
written but its audited outcome. Behind each lookup's switch: FINANCE_FEATURES=checkout_lookup for barn invoices,
provider_checkout_lookup for provider invoices.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional
from uuid import uuid4

from core import invoice_checkout_lookup as lookup
from core import invoice_financial_commands as commands
from core import provider_checkout_lookup as plookup
from core.trainer_billing_authority import program_bound

BARN_LEDGER_ACTION = "invoice.checkout_release"
BARN_AUDIT_ACTION = "admin.billing.invoice.checkout_release"
PROVIDER_LEDGER_ACTION = "provider_invoice.checkout_release"
PROVIDER_AUDIT_ACTION = "admin.billing.provider_invoice.checkout_release"

RELEASED, HELD = "released", "held"
CLAIM, SESSION = "claim", "session"  # which hold

# Why nothing was released.
SESSION_OPEN = "session_open"
SESSION_COMPLETE = "session_complete"
SESSION_UNKNOWN = "session_unknown"
LIST_INCOMPLETE = "list_incomplete"
DELIVERY_PROCESSING = "delivery_processing"
NOT_RELEASABLE = "not_releasable"
HALF_WRITTEN = "half_written"
CHANGED_DURING_READ = lookup.CHANGED_DURING_READ

NOTHING_RELEASED = " Nothing was released and the invoice stays held."
LOOK_UP = " Look it up with the checkout lookup, or run the release again once Stripe has expired it unpaid."
STEPS = {
    (CLAIM, SESSION_OPEN): ("Stripe has a Checkout Session for this attempt that is still open, so it can still take a "
                            "payment: Stripe's answer is not negative." + NOTHING_RELEASED + LOOK_UP),
    (CLAIM, SESSION_COMPLETE): ("Stripe reports a Checkout Session for this attempt complete: paid, or a bank transfer "
                                "still to settle or be returned. Stripe's answer is not negative." + NOTHING_RELEASED
                                + " Look it up with the checkout lookup."),
    (CLAIM, SESSION_UNKNOWN): ("Stripe reports a Checkout Session for this attempt that is neither open, complete nor "
                               "expired unpaid, so its answer is not known." + NOTHING_RELEASED),
    (CLAIM, LIST_INCOMPLETE): ("Stripe's list of sessions in the attempt's window was not read to its end (more "
                               "sessions than the release reads, or a page that said more follow but held none), so its "
                               "answer is not complete." + NOTHING_RELEASED),
    (SESSION, SESSION_OPEN): ("Stripe reports the invoice's recorded session still open, so it can still take a "
                              "payment." + NOTHING_RELEASED + " Its own webhooks finish the attempt either way, as an "
                              "expiry releases the invoice."),
    (SESSION, SESSION_COMPLETE): ("Stripe reports the invoice's recorded session complete: paid, or a bank transfer "
                                  "still to settle or be returned." + NOTHING_RELEASED + " Its own payment events "
                                  "finish it."),
    (SESSION, SESSION_UNKNOWN): ("Stripe reports the invoice's recorded session neither open, complete nor expired "
                                 "unpaid, so its state is not known." + NOTHING_RELEASED),
    (SESSION, DELIVERY_PROCESSING): ("A delivery of this session's events is still being processed, so what it does to "
                                     "the invoice is not known yet." + NOTHING_RELEASED + " Run the release again once "
                                     "it has been processed."),
    (SESSION, NOT_RELEASABLE): ("Stripe reports the session expired unpaid, but the webhook's own rule for its expiry "
                                "does not accept this invoice as it is (another session or change recorded, a payment "
                                "or bank transfer recorded, a different amount or currency, or an invoice that is not "
                                "open)." + NOTHING_RELEASED + " It needs manual reconciliation."),
}
CHANGED = ("This invoice changed while Stripe was being read; nothing was released. Open it again to see the latest.")
NOTHING_TO_RELEASE = "This invoice is not held by a checkout; there is nothing to release."
OTHER_CHANGE = "This invoice is held by another change, not a checkout; there is nothing to release."
NOT_WAITING = ("This invoice's checkout is neither waiting on a lost Stripe reply nor recording its session; nothing was "
               "read or released.")
PROGRAM_BOUND = "Trainer program invoices use their own payee adapter; this release covers barn invoices."
RECEIPT_MOVED = "This checkout's claim receipt is missing or has moved on; nothing was read or released."
RECORD_UNREADABLE = ("The webhook record could not be read, so whether a delivery of this session's events is still "
                     "being processed is not known. Nothing was released; run the release again.")
STRIPE_UNREADABLE = "Stripe could not be read; nothing was changed. Try again."
RELEASED_STEP = {
    CLAIM: ("Stripe holds no session for this attempt that can still take a payment, so its claim is released. The "
            "invoice can be paid again, and a new checkout is finished by its own events."),
    SESSION: ("Stripe reports the invoice's session expired unpaid, so the invoice is released as that session's expiry "
              "releases it. The invoice can be paid again; the session's expiry, if it is delivered later, changes "
              "nothing."),
}


def unconfirmed(release_id: str) -> str:
    """The answer when the release's transaction cannot be confirmed. The release and its billing-actions row are written
    together or not at all, so that row, found by this release's id, says it was written; whatever holds the invoice now
    does not, as another hold may have come or gone since (CodeRabbit on #1928). A commit whose reply was lost can still
    land later, so a missing row does not say nothing was written; a release run again writes only while the hold it
    releases is there, so it is written once (the review of CodeRabbit round 1). The row is looked for first: a release
    run again answers for whatever holds the invoice then, which may be a later checkout, on Stripe's answer for it,
    and its answer names it (CodeRabbit round 2 on #1928, and its review)."""
    return ("The release could not confirm whether it was written; it is written whole or not at all, with its "
            f"billing-actions row, which has release_id {release_id}. If that row is there, this release was written "
            "and needs nothing more. If it is not, run the release again: it releases whatever holds the invoice then, "
            "if Stripe's answer for it is still negative, and only while that hold is still there, so this release is "
            "never written twice. Its answer names the hold it released and, for a recorded session, that session.")


def barn_hold(invoice: Dict[str, Any], receipt: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A barn invoice's hold as a refused release's or lookup's audit note records it, read again once the write found
    the invoice or its claim receipt changed (CodeRabbit round 2 on #1928, and its review): the invoice's status, its
    claim's state and session, the session the invoice records, its settlement status, and the claim receipt's state and
    session (`receipt`, the claim's receipt as it is now, or None)."""
    command = invoice.get("financial_command") or {}
    return {"status": invoice.get("status"), "command_state": command.get("state"),
            "command_session_id": command.get("session_id"), "session_id": invoice.get("stripe_checkout_session_id"),
            "settlement_status": invoice.get("settlement_status"), "receipt_state": (receipt or {}).get("state"),
            "receipt_session_id": (receipt or {}).get("session_id")}


def provider_hold(invoice: Dict[str, Any], receipt: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A provider invoice's hold as a refused release's or lookup's audit note records it, as `barn_hold`; its claim
    lives on the invoice, so there is no receipt."""
    return {"status": invoice.get("status"), "claim_state": (invoice.get("financial_effect") or {}).get("state"),
            "session_id": invoice.get("stripe_checkout_session_id"),
            "settlement_status": invoice.get("settlement_status")}


# With the release's switch on, a barn checkout asks Stripe for its session only within this long of taking its claim
# (CodeRabbit on #1928). It sends that request as soon as this check passes, as one attempt (`core/stripe_client.py`
# sets no retries), and Stripe creates the session when it receives it. That leaves fifteen minutes before the last
# second Stripe lists for the attempt, less the ten minutes of clock difference the window's start allows, for the
# request to reach Stripe: a release, which waits until that second has passed, sees the session.
ASK_STRIPE_WITHIN = timedelta(minutes=45)
CHECKOUT_LATE = ("This payment took too long to start, so it was stopped before Stripe was asked; nothing was charged. "
                 "Try again.")
UNBOUND = ("The payment session could not be recorded on this invoice, so it is not offered; nothing was charged. "
           "Refresh this bill.")


def now() -> datetime:
    """The release's clock (tests set it)."""
    return datetime.now(timezone.utc)


def checkout_clock() -> datetime:
    """The checkout's clock for `checkout_in_time` (tests set it apart from the release's)."""
    return datetime.now(timezone.utc)


def checkout_in_time(started_at: str, at: datetime) -> bool:
    """Whether a checkout whose claim started at `started_at` may still ask Stripe for its session at `at`."""
    return at < lookup._started(started_at) + ASK_STRIPE_WITHIN


def window_open(started_at: str, at: datetime) -> Optional[str]:
    """Why a lost reply's claim cannot be released yet, or None: Stripe's list of the attempt's window is a complete
    answer only once the window has closed. With the barn release's switch on, the barn checkout asks Stripe within
    `ASK_STRIPE_WITHIN` of its claim; the provider checkout asks as soon as its claim is written, and refuses to offer a
    session once its claim was released (`financial_effect_claims.complete`). Stripe's `created[lte]` takes in the
    whole of the window's last second, so the window closes one second after it (the second review of PR 5)."""
    _, lte = lookup.window(started_at)
    closes = datetime.fromtimestamp(lte + 1, tz=timezone.utc)
    if at < closes:
        return ("Stripe's list for this attempt covers sessions created until an hour after it started, and the last "
                "second it covers has not passed, so a session its checkout request made may still appear; nothing was "
                "read or released. "
                f"Run the release again at or after {closes.strftime('%Y-%m-%d %H:%M:%S')} UTC.")
    return None


def _state(session: Dict[str, Any]) -> Optional[str]:
    """Why this session blocks the release, or None for one Stripe expired unpaid."""
    status = session.get("status")
    if status == "expired" and session.get("payment_status") == "unpaid":
        return None
    return {"open": SESSION_OPEN, "complete": SESSION_COMPLETE}.get(status, SESSION_UNKNOWN)


def answer(sessions: Iterable[Dict[str, Any]]) -> Optional[str]:
    """None when every session is one Stripe expired unpaid (none at all included): Stripe's complete negative answer.
    Otherwise why not, an open session first (it can still take a payment), then a complete one."""
    found = {_state(s) for s in sessions}
    return next((reason for reason in (SESSION_OPEN, SESSION_COMPLETE, SESSION_UNKNOWN) if reason in found), None)


def held(reason: str, *, hold: str, sessions: Iterable[Dict[str, Any]] = (), text: Optional[str] = None
         ) -> Dict[str, Any]:
    """The 409 answer of a release that released nothing."""
    return {"verdict": HELD, "released": False, "reason": reason, "hold": hold, "sessions": list(sessions),
            "next_step": text or STEPS.get((hold, reason)) or CHANGED}


# What a session's invoice records while the session can still expire: nothing, or a bank transfer the payer has not
# authorised yet (both checkouts record that when they make the session). Authorised, settled or returned is a payment's
# hold, not the session's (`billing_projection`, `provider_expiry_applies`) (the review of CodeRabbit round 1).
EXPIRABLE_SETTLEMENT = (None, "awaiting_authorization")


def barn_refusal(invoice: Dict[str, Any]) -> Optional[str]:
    """Why this barn invoice has no checkout hold to release, or None."""
    if program_bound(invoice):
        return PROGRAM_BOUND
    command = invoice.get("financial_command")
    if not command:
        # A session recorded with no claim, as before claims were kept, holds an open invoice as a claimed one does
        # (`billing_projection`), and its expiry may release it (`webhook_matches`) (CodeRabbit on #1928). Only until
        # the payer authorises its payment: then the payment holds the invoice, and Stripe does not expire the session
        # (the review of CodeRabbit round 1).
        if (invoice.get("stripe_checkout_session_id") and invoice.get("status") in {"open", "overdue"}
                and invoice.get("settlement_status") in EXPIRABLE_SETTLEMENT and not invoice.get("payment_pending")):
            return None
        return NOTHING_TO_RELEASE
    if command.get("kind") != "checkout":
        return OTHER_CHANGE
    if not command.get("session_id") and command.get("state") != "processing":
        return NOT_WAITING
    return None


def barn_receipt_matches(receipt: Optional[Dict[str, Any]], invoice: Dict[str, Any]) -> bool:
    """Whether the claim's receipt is as its hold needs: still processing with no session for a lost reply; for a recorded
    session, that session, pending or already recorded expired by an expiry whose release of the claim did not finish."""
    command = invoice["financial_command"]
    if not receipt or receipt.get("invoice_id") != invoice["id"]:
        return False
    if command.get("session_id"):
        return (receipt.get("session_id") == command["session_id"]
                and receipt.get("state") in {"provider_pending", "expired"})
    return receipt.get("state") == "processing" and not receipt.get("session_id")


def provider_refusal(invoice: Dict[str, Any]) -> Optional[str]:
    """Why this provider invoice has no checkout hold to release, or None. An open invoice that records its checkout's
    session is held by it (`project_provider_invoice`) until the payer authorises its payment (`EXPIRABLE_SETTLEMENT`);
    whether that session's expiry may release it is the webhook's rule, asked once Stripe is read."""
    effect = invoice.get("financial_effect")
    if effect:
        return OTHER_CHANGE if effect.get("kind") != "checkout" else (
            None if effect.get("state") == "pending" else NOT_WAITING)
    if (invoice.get("stripe_checkout_session_id") and invoice.get("status") in {"open", "overdue"}
            and invoice.get("settlement_status") in EXPIRABLE_SETTLEMENT):
        return None
    return NOTHING_TO_RELEASE


def ledger_entry(*, action: str, release_id: str, invoice: Dict[str, Any], hold: str, claim_key: str,
                 claim_id: Optional[str], session_id: Optional[str], sessions_seen: List[str],
                 window: Optional[Dict[str, int]], reason: str, user: Dict[str, Any], now: str,
                 extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The release's billing-actions row, keyed by its audit intent's id."""
    return {
        "id": f"billing_action_{uuid4().hex[:12]}", "action": action, "tier": "platform", "release_id": release_id,
        "invoice_id": invoice["id"], **(extra or {}), "hold": hold, claim_key: claim_id, "verdict": RELEASED,
        "session_id": session_id, "sessions_seen": sessions_seen, "window": window, "reason": reason,
        "performed_by": user.get("id"), "performed_by_platform_role": user.get("platform_role"), "created_at": now,
    }


async def delivery_processing(db, collection: str, session_id: str) -> bool:
    """Whether a delivery of this session's events is still being processed. Raises if the record cannot be read."""
    found = await db[collection].find_one({"object_id": session_id, "processing_status": "processing"}, {"_id": 0, "id": 1})
    return found is not None


async def note_audit(db, release_id: str, recorded: Optional[bool], *, action: str) -> None:
    """Keep on the row whether the audit outcome row was stored (as the lookup does)."""
    await db.billing_actions.update_one({"release_id": release_id, "action": action},
                                        {"$set": {"audit_outcome_recorded": recorded}})


async def _write(db, apply) -> Optional[Dict[str, Any]]:
    return await lookup._in_transaction(db, apply)


async def release_barn_claim(db, invoice: Dict[str, Any], row: Dict[str, Any], *, now: str) -> Optional[Dict[str, Any]]:
    """Release a lost reply's claim and its receipt, and write the row, in one transaction, conditioned on both as read
    before Stripe was asked (`invoice_checkout_lookup._as_read`, `_receipt_as_read`): None, and nothing written, when
    either has moved. Nothing else on the invoice changes."""
    async def apply(session):
        changed = await db.invoices.update_one(lookup._as_read(invoice), {"$set": {"financial_command": None}},
                                               session=session)
        if changed.matched_count != 1:
            raise lookup._InvoiceMoved()
        receipt = await db[commands.COLLECTION].update_one(
            lookup._receipt_as_read(invoice),
            {"$set": {"state": "released", "updated_at": now, "released_by": row["release_id"]}}, session=session)
        if receipt.matched_count != 1:
            raise lookup._InvoiceMoved()
        await db.billing_actions.insert_one(dict(row), session=session)
        return row
    return await _write(db, apply)


async def release_barn_session(db, invoice: Dict[str, Any], row: Dict[str, Any], *, fields: Dict[str, Any],
                               now: str) -> Optional[Dict[str, Any]]:
    """Write what the barn webhook's expiry writes (`fields`) and release the claim, record the receipt expired as that
    expiry's release does, and write the row, in one transaction. The invoice is conditioned as the webhook conditions
    it (`webhook_scope`) and on its payment fields as read; the receipt on its session. A session recorded with no claim
    has no receipt: only the invoice and the row are written."""
    command = invoice.get("financial_command")
    scope = {**commands.webhook_scope(invoice), "settlement_status": invoice.get("settlement_status"),
             "stripe_payment_intent_id": invoice.get("stripe_payment_intent_id")}

    async def apply(session):
        changed = await db.invoices.update_one(scope, {"$set": {**fields, "financial_command": None}}, session=session)
        if changed.matched_count != 1:
            raise lookup._InvoiceMoved()
        if command:
            receipt = await db[commands.COLLECTION].update_one(
                {"_id": command["id"], "invoice_id": invoice["id"], "session_id": command["session_id"],
                 "state": {"$in": ["provider_pending", "expired"]}},
                {"$set": {"state": "expired", "updated_at": now, "released_by": row["release_id"]}}, session=session)
            if receipt.matched_count != 1:
                raise lookup._InvoiceMoved()
        await db.billing_actions.insert_one(dict(row), session=session)
        return row
    return await _write(db, apply)


async def release_provider_claim(db, invoice: Dict[str, Any], row: Dict[str, Any], *, now: str
                                 ) -> Optional[Dict[str, Any]]:
    """Release a lost reply's pending claim, kept as released beside the completed ones (with no `provider_id`, so no
    session is taken as an earlier attempt's), and write the row, in one transaction, conditioned on the invoice as the
    lookup read it (`provider_checkout_lookup._as_read`)."""
    proof = {**invoice["financial_effect"], "state": RELEASED, "released_at": now, "released_by": row["release_id"]}

    async def apply(session):
        changed = await db.provider_invoices.update_one(
            plookup._as_read(invoice), {"$set": {"financial_effect": None}, "$push": {"financial_effects": proof}},
            session=session)
        if changed.matched_count != 1:
            raise lookup._InvoiceMoved()
        await db.billing_actions.insert_one(dict(row), session=session)
        return row
    return await _write(db, apply)


async def release_provider_session(db, invoice: Dict[str, Any], row: Dict[str, Any], *, update: Dict[str, Any]
                                   ) -> Optional[Dict[str, Any]]:
    """Write what the provider webhook's expiry writes (`update`) and the row, in one transaction, conditioned on the
    invoice as read: no claim, the same session, and every field the lookup reads (`AS_READ_FIELDS`), which hold
    those the webhook's own condition holds (`_provider_event_scope`)."""
    scope = {"id": invoice["id"], "financial_effect": None,
             "stripe_checkout_session_id": invoice["stripe_checkout_session_id"],
             **{k: invoice[k] if k in invoice else {"$exists": False} for k in plookup.AS_READ_FIELDS}}

    async def apply(session):
        changed = await db.provider_invoices.update_one(scope, update, session=session)
        if changed.matched_count != 1:
            raise lookup._InvoiceMoved()
        await db.billing_actions.insert_one(dict(row), session=session)
        return row
    return await _write(db, apply)
