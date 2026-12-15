"""FF-33-R001, Q33 on #1670: the checkout settle step.

The checkout lookup binds the Checkout Session of a checkout whose Stripe reply was lost (core/invoice_checkout_lookup.py,
core/provider_checkout_lookup.py), and that session's own payment event then settles the invoice. An event that
reached us before the bind was answered 200 and never applied; Stripe resends an event for 30 days at most, and an
event can be lost for other reasons. A payer whose payment was taken must not stay shown as unpaid (the lead, 24 Nov).

So for an invoice the lookup bound, which Stripe shows paid and which is not settled here, an operator (platform billing
authority, step-up, a reason, the fail-closed audit) asks Stripe for the bound session and its PaymentIntent, fresh, and
the invoice is settled by the payment webhook's own function, as its event would have settled it:
`routes.barn_invoice_payments.mark_invoice_paid` and `routes.service_provider_payments.mark_provider_invoice_paid`.
There is no age test: the condition is "bound, paid at Stripe, not settled here", and the 30 days only say when a
resend stops being possible.

Before it settles, all of these must hold (Q33; Q34 point 3 and Q35: a lookup-bound invoice's destination is confirmed
against the recorded account before any settle):
  * the session read is the one the lookup bound, and Stripe shows it paid;
  * its PaymentIntent is the session's, names this invoice in its metadata, and succeeded;
  * the PaymentIntent and the session carry the claim's amount and currency;
  * the PaymentIntent's destination is the account recorded for the attempt;
  * its expanded latest charge shows no refund, full or partial, and no dispute (Q38), including on the existing
    final destination read before a new operator payment write.
A succeeded payment whose latest charge cannot be read is answered STRIPE_UNREADABLE.
Anything else is answered `held`, with what differs, and nothing is written. Stripe is read, never written, and no
money moves.

A second settle, or the payment event arriving after one, changes nothing: the route refuses an invoice already settled,
with its claim released, before it reads Stripe, and the webhook's function answers an invoice already paid without
writing it again. The function says what this call did (`outcome`: its own write, and on a barn invoice its own release
of the checkout's claim), and the step records exactly that, never what it infers from the invoice. If the event or
another settle paid the invoice with this session's PaymentIntent while this one ran, the step says it was already
settled and records nothing; an invoice the step finds paid by any other payment is answered `held`, and the step does
not act on it (nor does the function: it releases a bound claim only for the payment the invoice records). A barn
invoice left paid with its bound claim still held can be finished by a fresh eligible settle or by its payment event.
An eligible operator retry releases the claim through the already-paid branch and records `claim_released`. If the
payment is refunded or disputed, the operator leaves the claim held. Where the step cannot tell what its call did,
it says so (the reviews of the settle PR).

Behind FINANCE_FEATURES=checkout_lookup for barn invoices and provider_checkout_lookup for provider invoices: each
surface goes live on its own evidence (Q36 on #1714).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from uuid import uuid4

BARN_AUDIT_ACTION = "admin.billing.invoice.checkout_settle"
PROVIDER_AUDIT_ACTION = "admin.billing.provider_invoice.checkout_settle"
BARN_LEDGER_ACTION = "invoice.checkout_settle"
PROVIDER_LEDGER_ACTION = "provider_invoice.checkout_settle"

SETTLED = "settled"
HELD = "held"
ALREADY_SETTLED = "already_settled"
# A barn settle whose write landed and whose claim release failed, and the run again that releases the claim (the second
# review of the settle PR).
SETTLED_CLAIM_UNRELEASED = "settled_claim_unreleased"
CLAIM_RELEASED = "claim_released"
UNKNOWN = "unknown"  # the call failed and said nothing of what it did
# The webhook's function could not read Stripe for its destination check, which comes before any write (the whole-PR
# review of the settle PR): nothing was written.
STRIPE_FAILED = "stripe_unreadable"
UNKNOWN_PAYMENT = "invoice_payment_intent_unknown"
ANOTHER_PAYMENT = "invoice_paid_by_another_payment_intent"  # a difference: paid, but not by this session's payment

SETTLED_STEP = ("The invoice is settled from Stripe's record of its payment. Nothing else needs doing: if its payment "
                "event is delivered later, it changes nothing.")

NOT_BOUND = ("This invoice's checkout was not bound by the checkout lookup, so the settle step does not apply: an "
             "ordinary checkout is settled by its own payment events. Nothing was read or changed.")
ALREADY_DURING_READ = ("This invoice was already settled while the settle step ran, by its payment event or another "
                       "settle; this one recorded nothing.")
RETRY_PAYMENT_CONDITION = " If the payment is refunded or disputed, the settle step leaves the claim held."
ALREADY_DURING_READ_BARN = (ALREADY_DURING_READ + " If the invoice still shows this checkout's claim held, run the settle "
                            "step again to check the payment." + RETRY_PAYMENT_CONDITION)
# A run again that found nothing to release: its claim was released meanwhile (the fifth review of the settle PR).
ALREADY_RELEASED_BARN = ("This invoice was already settled, and its checkout claim was released while the settle step "
                         "ran, by its payment event or another run of the step; this one recorded nothing.")
# The checkout release step (FF-33-R001 PR 5) also releases a bound session Stripe reports expired unpaid, as its expiry
# would; both answers name it (the first review of PR 5).
BY_RELEASE_STEP = ("or the checkout release step (FF-33-R001 PR 5, Q4 on #1670) did once Stripe had expired it unpaid")
RELEASED = ("The checkout the lookup bound for this invoice is no longer its open attempt: its own events released it "
            f"(an expiry, or a returned bank transfer), {BY_RELEASE_STEP}. The settle step does not apply to it, and a "
            "later checkout on it is settled by its own payment events. Nothing was read or changed.")
# A provider invoice's session is cleared by its expiry alone (FF-33-R001 PR 4; a returned bank transfer leaves it), so
# its answer names no other event (the fourth review of PR 4); the release step, which writes what that expiry writes,
# is named as in the barn's answer.
RELEASED_BY_EXPIRY = ("The checkout the lookup bound for this invoice is no longer its open attempt: its expiry "
                      f"released it, {BY_RELEASE_STEP}. The settle step does not apply to it, and a later checkout on it "
                      "is settled by its own payment events. Nothing was read or changed.")
# Ended by its own events, whose release of the claim has not finished (the whole-PR and eleventh reviews): the event's
# retry finishes it, and no other checkout can start until it does.
RELEASING = ("The checkout the lookup bound for this invoice was ended by its own events (an expiry, or a returned "
             "bank transfer), and their release of its claim has not finished. The original checkout claim is still "
             "held. Stripe retries the event to finish releasing the claim. If automatic retries have stopped, resend "
             "that event while it is eligible. The settle step does not apply.")
# An invoice whose read-back failed (the eleventh review): its state after the call is not known.
NOT_READ = {"status": "not_read", "command_state": "not_read"}
CLAIM_UNRELEASED = ("The invoice was settled from Stripe's record of its payment, but its checkout claim could not be "
                    "confirmed released. The original checkout claim is still held. Run the settle step again to check the payment."
                    + RETRY_PAYMENT_CONDITION)
CLAIM_NO_LONGER_HELD = ("The payment was recorded and the original checkout claim is no longer held. This run could "
                        "not confirm which action released it. No further release is needed for this checkout.")
CLAIM_RELEASE_UNREAD = ("The payment was recorded, but this run could not confirm the checkout claim's current status. "
                        "Check the invoice. Run the settle step again only if the original checkout claim is still held."
                        + RETRY_PAYMENT_CONDITION)
CLAIM_RELEASED_STEP = ("The invoice was already paid from Stripe's record of its payment, and its checkout claim was "
                       "still held; the claim is now released. Nothing else changed.")
STRIPE_NOT_CONFIGURED = ("Stripe is not configured on this server, so nothing was read; the invoice was not changed.")
STRIPE_UNREADABLE = "Stripe could not be read; nothing was changed. Try again."
# A provider invoice is settled in one write and has no claim to release.
UNCONFIRMED = ("The settle step could not confirm whether it settled the invoice. Open the invoice: if it shows paid, it "
               "was settled; if not, run the settle step again, which settles it only once.")
# A barn invoice's settle writes it paid and then releases its checkout claim; a run again is safe in every state.
UNCONFIRMED_BARN = ("The settle step could not confirm whether it settled the invoice. Run it again: it settles the "
                    "invoice only once and checks whether the original checkout claim can be released." + RETRY_PAYMENT_CONDITION)
# The function answered the invoice already paid, so this run wrote nothing, and the invoice could not be read again to
# see which payment paid it (the seventh and eighth reviews).
PAID_UNREAD = ("The invoice is already paid, but the settle step could not read it again to see whether this "
               "checkout's payment paid it. This run wrote nothing; run the settle step again.")

# Each difference, said for the operator (`held_step`). A refusal from the webhook's own function is named by its code.
WORDS = {
    "session": "the session Stripe returned is not the one the lookup bound",
    "session_not_paid": "Stripe does not show the session paid",
    "payment_intent_missing": "the session has no PaymentIntent",
    "payment_intent_not_the_sessions": "the PaymentIntent Stripe returned is not the session's",
    "payment_intent_names_another_invoice": "the PaymentIntent names another invoice",
    "payment_intent_not_succeeded": "the PaymentIntent has not succeeded",
    "amount": "the amount is not the one claimed",
    "currency": "the currency is not the one claimed",
    "destination": "the money did not go to the account recorded for this attempt",
    "charge_refunded": "some or all of this payment was refunded",
    "charge_disputed": "this payment was disputed",
    "checkout_binding_not_confirmed": "the original checkout lookup binding could not be confirmed",
    UNKNOWN_PAYMENT: "the invoice records no PaymentIntent that identifies this payment",
    ANOTHER_PAYMENT: "the invoice is recorded paid by another payment, not this session's PaymentIntent",
}


def unmatched_payment(invoice: Dict[str, Any]) -> str:
    """Describe a paid invoice whose recorded payment could not be matched to this checkout."""
    recorded = invoice.get("stripe_payment_intent_id")
    return ANOTHER_PAYMENT if isinstance(recorded, str) and recorded else UNKNOWN_PAYMENT


def row_unrecorded(action_id: str) -> str:
    """Said of a settle or release that happened and whose billing-actions row could not be confirmed written (the
    fifth review): its insert may have landed with its reply lost (CodeRabbit on #1783), so the row is looked for by
    `settle_id`, and its audit rows, the intent written before anything else, carry the action's id in
    `metadata.action_id` (the sixth and seventh reviews)."""
    return (f" Its billing-actions row could not be confirmed written (its insert may have landed): look for it by "
            f"settle_id {action_id}; the audit log records this action with metadata.action_id {action_id}.")


def already(paid_by: Optional[str]) -> str:
    """An invoice already settled, refused before Stripe is read. It says the invoice's state, never that this
    checkout's payment settled it: it names the payment the invoice records and says that this checkout's was not
    compared (the eighth and ninth reviews of the settle PR)."""
    named = f"PaymentIntent {paid_by}" if paid_by else "no PaymentIntent"
    return (f"This invoice is already settled: it records {named} as its payment. The settle step changed nothing and "
            "did not read Stripe, so it has not compared this checkout's payment; if that is another PaymentIntent, "
            "check it in Stripe.")


def other_claim(kind: Optional[str]) -> str:
    """A provider invoice the lookup bound that another claim now holds (the eleventh review): it was bound, so it is
    never told otherwise."""
    return (f"The checkout the lookup bound for this invoice is not its open attempt now: another claim is held on it "
            f"({kind or 'unnamed'}), so the settle step does not act. Nothing was read or changed.")


def barn_state(invoice: Dict[str, Any]) -> Dict[str, Any]:
    """A barn invoice's status and claim state, as the audit notes record them."""
    return {"status": invoice.get("status"), "command_state": (invoice.get("financial_command") or {}).get("state")}


def intent_id(session: Dict[str, Any]) -> Optional[str]:
    """The session's PaymentIntent id, whether Stripe returned it as an id or expanded."""
    value = session.get("payment_intent")
    if isinstance(value, dict):
        value = value.get("id")
    return value if isinstance(value, str) and value else None


def _cents(value: Any) -> Optional[int]:
    return value if type(value) is int else None


class UnreadableCharge(ValueError):
    """The expanded record cannot establish both the refund amount and the dispute flag."""


def _charge_differences(charge: Any) -> List[str]:
    if not isinstance(charge, dict) or charge.get("object") != "charge":
        raise UnreadableCharge
    refunded = _cents(charge.get("amount_refunded"))
    disputed = charge.get("disputed")
    if refunded is None or refunded < 0 or not isinstance(disputed, bool):
        raise UnreadableCharge
    if charge.get("refunded") is True and refunded == 0:
        raise UnreadableCharge
    found = []
    if refunded > 0:
        found.append("charge_refunded")
    if disputed:
        found.append("charge_disputed")
    return found


class HeldPayment(Exception):
    """The operator's final provider read found affirmative differences before the payment write."""

    def __init__(self, differences: List[str]):
        self.differences = differences
        super().__init__(", ".join(differences))


@dataclass(frozen=True)
class OperatorCheckout:
    """The bound checkout and invoice terms against which each authenticated provider snapshot is checked."""

    session: Dict[str, Any]
    binding: Dict[str, Any]
    invoice_key: str
    invoice_id: str
    amount_cents: Any
    currency: Any
    destination: Any

    def differences(self, intent: Optional[Dict[str, Any]]) -> List[str]:
        return differences(self.session, intent, session_id=self.binding["session_id"], invoice_id=self.invoice_id,
                           invoice_key=self.invoice_key, amount_cents=self.amount_cents, currency=self.currency,
                           destination=self.destination)


async def read_payment_destination(client, payment_id: str, expected: Optional[str], *,
                                   operator_checkout: Optional[OperatorCheckout]) -> Optional[str]:
    """Use one final provider read for all operator eligibility fields. A bound event requires only its destination."""
    params = {"params": {"expand": ["latest_charge"]}} if operator_checkout is not None else {}
    record = await asyncio.to_thread(client.v1.payment_intents.retrieve, payment_id, **params)
    intent = record if isinstance(record, dict) else record.to_dict()
    destination = (intent.get("transfer_data") or {}).get("destination")
    if operator_checkout is not None:
        found = operator_checkout.differences(intent)
        # The shared writer's established destination refusal refers to the invoice as it read it.
        # Require both that account and the originally admitted destination.
        if "destination" in found:
            found[found.index("destination")] = "invoice_destination_requires_reconciliation"
        elif not destination or destination != expected:
            found.append("invoice_destination_requires_reconciliation")
        if found:
            raise HeldPayment(found)
    return destination


def differences(session: Dict[str, Any], intent: Optional[Dict[str, Any]], *, session_id: str, invoice_id: str,
                invoice_key: str, amount_cents: Any, currency: Any, destination: Any) -> List[str]:
    """What keeps the settle from running, in a fixed order; empty when Stripe's record settles the claim. `invoice_key`
    is the metadata key under which the checkout names its invoice on the PaymentIntent."""
    found = []
    if session.get("id") != session_id:
        found.append("session")
    if session.get("payment_status") != "paid":
        found.append("session_not_paid")
    if intent is None:
        found.append("payment_intent_missing")
        return found
    if intent.get("id") != intent_id(session):
        found.append("payment_intent_not_the_sessions")
    if (intent.get("metadata") or {}).get(invoice_key) != invoice_id:
        found.append("payment_intent_names_another_invoice")
    if intent.get("status") != "succeeded":
        found.append("payment_intent_not_succeeded")
    else:
        found.extend(_charge_differences(intent.get("latest_charge")))
    claimed = _cents(amount_cents)
    if claimed is None or _cents(intent.get("amount")) != claimed or _cents(session.get("amount_total")) != claimed:
        found.append("amount")
    want = str(currency or "").lower()
    if not want or any(str(value or "").lower() != want for value in (intent.get("currency"), session.get("currency"))):
        found.append("currency")
    recorded = destination if isinstance(destination, str) and destination else None
    if recorded is None or (intent.get("transfer_data") or {}).get("destination") != recorded:
        found.append("destination")
    return found


def refusal_code(summary: str) -> str:
    """The code of a refusal from the webhook's function: its summary's first word."""
    return (summary or "").split(" ", 1)[0] or "refused"


def held_step(differs: List[str], *, invoice_paid: bool = False) -> str:
    """What a held answer says. Of an invoice already recorded paid (a run again, or one another payment paid), it
    never says the invoice is not settled (the whole-PR review of the settle PR)."""
    said = "; ".join(WORDS.get(code, f"the payment webhook's settle refused it ({code})") for code in differs)
    if invoice_paid:
        return (f"Nothing was changed: {said}. The invoice is already recorded paid; check this checkout's payment in "
                "Stripe before changing the invoice any other way.")
    return (f"Nothing was settled: {said}. The invoice was not changed. Check this payment in Stripe before settling the "
            "invoice any other way.")


def evidence(session: Dict[str, Any], intent: Dict[str, Any], *, now: str) -> Dict[str, Any]:
    """The payment's evidence for the webhook's function: Stripe's own record, read by this step, with no event."""
    raw = json.dumps({"session": session, "payment_intent": intent}, sort_keys=True, default=str).encode()
    return {"event_id": None, "event_type": "operator.checkout_settle", "object_id": session.get("id"),
            "source_created": None, "received_at": now, "authenticity": "authenticated_provider_response",
            "raw_sha256": hashlib.sha256(raw).hexdigest(), "parse_result": "parsed"}


def ledger_entry(*, action: str, settle_id: str, invoice: Dict[str, Any], session_id: str, payment_intent_id: str,
                 reason: str, user: Dict[str, Any], now: str, verdict: str = SETTLED,
                 claim_released: Optional[bool] = None) -> Dict[str, Any]:
    """The settle's billing-actions row, keyed by its audit intent's id. Written only for what this call did: its own
    settle (`SETTLED`), or, on a barn invoice, its release of a checkout claim left held by a settle or a payment
    event (`CLAIM_RELEASED`). `claim_released` says, on a barn row, whether this call's release landed."""
    return {**({"claim_released": claim_released} if claim_released is not None else {}),
        "id": f"billing_action_{uuid4().hex[:12]}", "action": action, "tier": "platform", "settle_id": settle_id,
        "invoice_id": invoice["id"], "barn_id": invoice.get("barn_id"), "verdict": verdict, "session_id": session_id,
        "payment_intent_id": payment_intent_id, "reason": reason,
        "performed_by": user.get("id"), "performed_by_platform_role": user.get("platform_role"), "created_at": now,
    }


async def note_audit(db, settle_id: str, recorded: Optional[bool]) -> None:
    """Keep on the row whether the audit outcome row was stored (as the lookup does)."""
    await db.billing_actions.update_one({"settle_id": settle_id}, {"$set": {"audit_outcome_recorded": recorded}})


@asynccontextmanager
async def settlement_row(db, act, written, *, action, invoice, session_id, payment_intent_id, reason, user, now):
    """Attempt one local billing-action row, including on cancellation after a confirmed payment or barn claim release."""
    from core import invoice_checkout_lookup as lookup

    started = False
    entry = None

    async def record(*, verdict=SETTLED, claim_released=None):
        nonlocal started, entry
        row = ledger_entry(action=action, settle_id=act.action_id, invoice=invoice, session_id=session_id,
                                  payment_intent_id=payment_intent_id, reason=reason, user=user, now=now,
                                  verdict=verdict, claim_released=claim_released)
        started = True  # A lost insert acknowledgment is not permission to insert again.
        entry = await lookup.insert_row(db, row)
        return entry

    try:
        yield record
    except asyncio.CancelledError:
        wrote_payment = written.get("wrote")
        confirmed_release = True if action == BARN_LEDGER_ACTION and written.get("released") else None
        if wrote_payment or confirmed_release:
            verdict = SETTLED if wrote_payment else CLAIM_RELEASED
            if not started:
                try:
                    await record(verdict=verdict, claim_released=confirmed_release)
                except (Exception, asyncio.CancelledError):
                    logging.getLogger(__name__).exception("checkout settle %s: cancellation row insert unconfirmed", act.action_id)
            act.note(verdict=verdict, payment_intent_id=payment_intent_id,
                     billing_action_id=(entry or {}).get("id"), row_recorded=entry is not None,
                     **({"claim_released": confirmed_release} if action == BARN_LEDGER_ACTION else {}))
        raise  # required_action records its uncertain outcome and propagates the original cancellation.
