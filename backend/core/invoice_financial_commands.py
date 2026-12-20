"""Durable per-invoice serialization; an unknown effect never expires open.

All invoice money/adjustment writers claim the same invoice field before their
effect. The receipt is private server evidence. A checkout stays claimed until
its exact provider session reaches a verified terminal webhook. This is not a
job queue and never retries provider effects automatically.
"""
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException

COLLECTION = "invoice_financial_commands"
BUSY = "Another payment or adjustment needs confirmation. Refresh this bill; do not submit another payment."
FIELDS = ("status", "total", "currency", "owner_id", "payer_assignment_id", "payer_assignment_version",
          "billing_agreement_id", "payer_change_revision", "financial_revision", "financial_command",
          "amount_remaining", "amount_paid", "paid_amount", "credit_applied", "allocations", "payment_allocations",
          "settlement_status", "payment_pending", "stripe_checkout_session_id", "stripe_payment_intent_id",
          "returned_payment_fee_due_cents", "refunded_amount", "refunds", "due_date", "financial_ledger",
          "issuer_kind", "issuer_id", "issuer_payee_user_id", "issuer_connect_account_id", "trainer_program_id",
          "trainer_agreement_id", "trainer_agreement_version", "agreement_source_hash", "beneficiary", "service_from", "service_through")


def available_filter():
    return {"financial_command": None}


class InvoiceClaimNotAcquired(HTTPException):
    """One acknowledged zero-match CAS; not an exception or inferred absence."""
    def __init__(self, proof):
        super().__init__(409, BUSY)
        self.proof = proof


async def claim(db, invoice, *, actor_id, kind, details=None, actor=None, release_on_failure=False):
    """Hold the invoice for this money writer, then save its receipt.

    ``release_on_failure`` (a checkout only, before Stripe is called; the lead on #1670, 7799748398): when either
    write fails, this attempt's own hold is released and the payer is told the payment didn't start
    (``core/payment_not_recorded``). Every other writer keeps the hold on any failure, as before.
    """
    if invoice.get("financial_command"):
        raise HTTPException(409, BUSY)
    key = str(uuid4())
    command = {"id": key, "kind": kind, "state": "processing",
               "started_at": datetime.now(timezone.utc).isoformat()}
    scope = {"id": invoice["id"], "barn_id": invoice.get("barn_id", "primary")}
    # Explicit absence is part of the comparison, so a newly added partial
    # balance/session/assignment cannot pass a stale quote's claim.
    scope.update({field: invoice[field] if field in invoice else {"$exists": False} for field in FIELDS})
    try:
        result = await db.invoices.update_one(scope, {"$set": {"financial_command": command},
                                                      "$inc": {"financial_revision": 1}})
    except Exception as exc:
        if not release_on_failure:
            raise
        raise await _not_recorded(db, invoice, key, receipt=False) from exc
    if result.matched_count == 0 and result.acknowledged:
        raise InvoiceClaimNotAcquired({"invoice_id": invoice["id"], "barn_id": scope["barn_id"],
            "actor_id": actor_id, "kind": kind, "request_id": (details or {}).get("request_id"),
            "claim_id": key, "matched_count": 0})
    if result.matched_count != 1:
        raise HTTPException(409, BUSY)
    # If receipt storage fails after the claim, the invoice remains held, unless the checkout asked for its release.
    from core import financial_evidence as evidence
    try:
        captured = evidence.envelope(invoice, action="invoice." + kind, operation_id=key,
            user=actor if actor and actor.get("id") == actor_id else {"id": actor_id},
            links={"command_id": key, "request_id": (details or {}).get("request_id")},
            amount_cents=(details or {}).get("amount_cents"))
        await db[COLLECTION].insert_one({"_id": key, **command, "invoice_id": invoice["id"],
                                        "barn_id": invoice.get("barn_id", "primary"), "actor_id": actor_id,
                                        "details": details or {}, "evidence": captured})
    except Exception as exc:
        if not release_on_failure:
            raise
        raise await _not_recorded(db, invoice, key, receipt=True) from exc
    return command


async def _not_recorded(db, invoice, key, *, receipt):
    """Release this attempt's own hold after a failed write; what the payer is told (core/payment_not_recorded).

    A receipt that may have landed is marked ``not_started`` first, so a hold is released only once its receipt is
    known not to be a live attempt. Each step matches this attempt's id alone: a hold that never landed matches
    nothing, which is as confirmed as a released one."""
    from core import payment_not_recorded

    async def mark_receipt():
        await db[COLLECTION].update_one({"_id": key}, {"$set": {
            "state": "not_started", "updated_at": datetime.now(timezone.utc).isoformat()}})

    async def release_hold():
        await db.invoices.update_one({"id": invoice["id"], "barn_id": invoice.get("barn_id", "primary"),
                                      "financial_command.id": key}, {"$set": {"financial_command": None}})
    steps = [mark_receipt, release_hold] if receipt else [release_hold]
    return await payment_not_recorded.released(steps, bill_id=invoice["id"], attempt_id=key)


async def finish(db, invoice, command, *, state="complete", session_id=None, release=True, only_from=None):
    values = {"state": state, "updated_at": datetime.now(timezone.utc).isoformat()}
    if session_id:
        values["session_id"] = session_id
    # `only_from`: the receipt is moved only from this state, so a receipt another step has already moved on (the
    # checkout release step's `released`) is left as it is (the barn checkout with that step's switch on, CodeRabbit on
    # #1928). Every other caller moves it from whatever it holds, as before.
    await db[COLLECTION].update_one({"_id": command["id"], **({"state": only_from} if only_from else {})},
                                    {"$set": values})
    scope = {"id": invoice["id"], "barn_id": invoice.get("barn_id", "primary"), "financial_command.id": command["id"]}
    changed = await db.invoices.update_one(scope, {"$set": {"financial_command": None if release else {**command, **values}}})
    # Whether this call moved the invoice's claim: the checkout settle step records a release only when its own call
    # made it (FF-33-R001, Q33). Every other caller ignores it.
    return changed.matched_count == 1


def webhook_matches(invoice, obj, *, expired=False):
    command = invoice.get("financial_command")
    if not command:
        # Historical records without a saved session remain legacy evidence;
        # a saved session still binds the callback even before command claims.
        session = invoice.get("stripe_checkout_session_id")
        if not session and (invoice.get("financial_revision") or invoice.get("last_expired_checkout_session_id")):
            return False  # A modern cleared attempt is not a legacy unbound row.
        return not session or bool(obj.get("id") and obj["id"] == session)
    session_matches = invoice.get("stripe_checkout_session_id") == obj.get("id")
    if expired and not invoice.get("stripe_checkout_session_id") and invoice.get("payment_attempt_status") == "expired":
        # Expiry may have cleared the active session before receipt/claim
        # cleanup failed. Only the exact unpaid-expiry callback can recover it.
        session_matches = (invoice.get("last_expired_checkout_session_id") == obj.get("id")
                           and obj.get("status") == "expired" and obj.get("payment_status") == "unpaid")
    return (command.get("kind") == "checkout" and bool(obj.get("id"))
            and session_matches
            and command.get("session_id") == obj["id"])


def webhook_scope(invoice):
    return {"id": invoice["id"], "barn_id": invoice.get("barn_id", "primary"),
            "status": invoice.get("status"), "financial_command": invoice.get("financial_command"),
            "financial_revision": invoice.get("financial_revision"),
            "stripe_checkout_session_id": invoice.get("stripe_checkout_session_id")}


async def finish_webhook(db, invoice, obj, *, state):
    """Release the invoice's claim for a payment event that matches it; True when this call released it."""
    command = invoice.get("financial_command")
    if command and webhook_matches(invoice, obj, expired=state == "expired"):
        return await finish(db, invoice, command, state=state, session_id=obj["id"])
    return False
