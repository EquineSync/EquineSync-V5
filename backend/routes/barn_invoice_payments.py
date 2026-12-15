"""routes/barn_invoice_payments.py — the anonymous Stripe webhook for barn
invoice collection (G1, Stripe Connect).

The authenticated half of this surface lives in routes/billing.py next to
the rest of the invoice actions: `POST /billing/connect/onboarding-link`
(the barn onboards its Connected Account), `GET /billing/connect/status`,
and `POST /invoices/{id}/checkout` (the owner pays via a Checkout Session
destination charge). This file holds only what cannot sit behind the
facility gate that guards routes/billing.py: Stripe's signature-verified,
unauthenticated callback.

Why a separate router/file rather than a route in billing.py: server.py
mounts the billing router with the full `require_active_facility`
dependency (every request must carry a logged-in user from a non-disabled
barn). A Stripe webhook carries no user at all, so it would be rejected
before the handler ran. Provider payments and trainer packages solved the
same problem by being mixed-auth routers mounted with the *optional-auth*
facility dependency; this file is mounted the same way, for the same
reason, and — like those two — uses its OWN webhook endpoint, secret
(STRIPE_BARN_INVOICE_WEBHOOK_SECRET), and event-dedup collection
(`barn_invoice_billing_events`) rather than sharing the subscription
webhook's, because these are one-off invoice Checkout Sessions and Connect
account updates, not subscription lifecycle events.

What the webhook does:
  * `checkout.session.completed` — marks the invoice paid and records
    `stripe_payment_intent_id` on it. That field is the precondition
    routes/billing.py's `/stripe-refund` has required since it shipped
    (#14) but that nothing in the codebase ever wrote for a barn invoice;
    this is what makes that endpoint reachable.
  * `account.updated` — syncs the barn's redacted Connect status onto its
    `barns` document, so checkout's "has this barn finished onboarding"
    check reflects Stripe's actual answer.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional
import uuid
import os
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request

from core.barn_platform_fee import FEE_STATUS_COLLECTED, FEE_STATUS_PENDING
from core import connect_webhook_ledger as ledger
from core import financial_evidence as fe
from core import checkout_settle
from core import finance_features
from core import invoice_financial_commands as financial_commands
from core import provider_kyc as kyc
from core import provider_payouts as payouts
from core import platform_service_fee as psf
from core.provider_payments import connect_status_from_account
from core.stripe_client import construct_webhook_event, construct_webhook_event_any, stripe_client

logger = logging.getLogger("equinesync.barn_invoice_payments")

# What the log line starts with when a payment event for a barn invoice does not match what the invoice was charged
# (FF-33-R005, #1614). Nothing is applied, so the payer may have paid and the invoice still reads unpaid: this code,
# with the invoice, the Checkout Session and the payment intent beside it, is what a person searches the logs for to
# find the payment in Stripe and record it on the invoice by hand.
PAYMENT_EVIDENCE_MISMATCH = "barn_invoice_payment_evidence_mismatch"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _is_production() -> bool:
    return (os.environ.get("ENVIRONMENT") or os.environ.get("ENV") or "").strip().lower() in {
        "production", "prod",
    }


from core.trainer_billing_authority import program_bound


async def _bound_by_lookup(db, invoice: Dict[str, Any], obj: Dict[str, Any],
                           operator_checkout: Optional[checkout_settle.OperatorCheckout] = None) -> bool:
    """Whether the checkout lookup bound the session `obj` to the invoice's held claim (FF-33-R001): its receipt names
    the session and the lookup that bound it. An invoice with no claim held has none."""
    command = invoice.get("financial_command") or {}
    if not command.get("id"):
        return False
    receipt = await db[financial_commands.COLLECTION].find_one({"_id": command["id"]},
                                                               {"bound_by_lookup": 1, "session_id": 1})
    if not receipt or not receipt.get("bound_by_lookup") or receipt.get("session_id") != obj.get("id"):
        return False
    return operator_checkout is None or receipt["bound_by_lookup"] == operator_checkout.binding.get("lookup_id")


def _operator_claim_eligible(invoice, claim, session_id):
    """The lookup's original checkout still owns this invoice and has no recorded return or expiry."""
    return (invoice.get("financial_command") == claim and claim.get("state") == "provider_pending"
            and invoice.get("settlement_status") != "returned"
            and invoice.get("last_expired_checkout_session_id") != session_id)


def expiry_applies(existing: Optional[Dict[str, Any]], obj: Dict[str, Any]) -> bool:
    """Whether Stripe's unpaid expiry of the session `obj` releases this barn invoice: the webhook's rule for
    `checkout.session.expired`, which the checkout release step (FF-33-R001 PR 5) applies to a session read fresh."""
    return bool(existing and not program_bound(existing) and existing.get("status") in {"open", "overdue"}
                and financial_commands.webhook_matches(existing, obj, expired=True)
                and obj.get("status") == "expired" and obj.get("payment_status") == "unpaid")


def expiry_already_applied(existing: Optional[Dict[str, Any]], obj: Dict[str, Any]) -> bool:
    """Whether this barn invoice already records the unpaid expiry of the session `obj` and holds nothing of that
    session: that expiry was applied (by the checkout release step, FF-33-R001 PR 5, or by an earlier delivery of it),
    and this delivery finds nothing to do (the first and second reviews of PR 5). It does not say which applied it; the
    provider webhook's answer to the same case reads the same. The webhook asks it only with
    FINANCE_FEATURES=checkout_lookup on, the release's switch; with it off its answers are unchanged."""
    return bool(existing and obj.get("id") and not program_bound(existing)
                and obj.get("status") == "expired" and obj.get("payment_status") == "unpaid"
                and existing.get("last_expired_checkout_session_id") == obj["id"]
                and existing.get("stripe_checkout_session_id") != obj["id"]
                and (existing.get("financial_command") or {}).get("session_id") != obj["id"])


def expiry_fields(obj: Dict[str, Any]) -> Dict[str, Any]:
    """What an expiry writes on the invoice, before its claim is released (the webhook's own fields)."""
    return {"stripe_checkout_session_id": None, "stripe_payment_intent_id": None, "settlement_status": None,
            "payment_attempt_status": "expired", "last_expired_checkout_session_id": obj.get("id")}


async def _finish_paid_claim(db, invoice, session, outcome):
    if outcome is not None:
        outcome["release_before"] = checkout_settle.barn_state(invoice)
    released = await financial_commands.finish_webhook(db, invoice, session, state="settled")
    if released and outcome is not None:
        outcome["released"] = True


async def mark_invoice_paid(db, invoice_id: str, obj: Dict[str, Any], *, settled: bool = False, event_evidence=None,
                            outcome: Optional[Dict[str, Any]] = None, operator_claim: Optional[Dict[str, Any]] = None,
                            operator_checkout: Optional[checkout_settle.OperatorCheckout] = None):
    """Settle a barn invoice from its paid Checkout Session `obj`, as the payment webhook does. The one settle path:
    the webhook calls it for each paid event, and the checkout settle step (FF-33-R001, Q33 on #1670) calls it with a
    session read fresh from Stripe. Returns (ledger status, summary, invoice id); a second call changes nothing.
    `outcome`, when given, gets `wrote` True once this call's own write lands, and `released` True once this call's own
    release of the checkout's claim lands: the settle step records what this call did, never what it infers from the
    invoice. Only the operator supplies its originally authorized checkout claim."""
    existing = await db.invoices.find_one(
        {"id": invoice_id}, {"_id": 0},
    )
    if existing is None:
        return ledger.STATUS_FAILED, f"invoice_missing {invoice_id}", invoice_id
    if program_bound(existing):
        return ledger.STATUS_FAILED, f"trainer_payee_adapter_required {invoice_id}", invoice_id
    if not financial_commands.webhook_matches(existing, obj):
        return ledger.STATUS_FAILED, f"invoice_command_requires_reconciliation {invoice_id}", invoice_id
    # FF-33-R005 (#1614): every invoice, with a saved command or without one (the legacy shape), is
    # paid only by the amount it was charged, as an integer number of cents, in its currency, on a
    # Session that says it is paid. A legacy invoice with no stored amount cannot be checked and is
    # refused for an operator.
    charged = obj.get("amount_total")
    if (type(charged) is not int or charged != existing.get("amount_charged_cents")
            or str(obj.get("currency", "")).lower() != "usd" or obj.get("payment_status") != "paid"):
        # Money may have been received and is not applied (the lead, 23 Nov 2026): never silent. "absent" is the
        # legacy shape, a checkout made before the amount charged was stored.
        logger.error("%s: a payment event did not match what the invoice was charged; nothing was applied. "
                     "invoice=%s checkout_session=%s payment_intent=%s stored_amount=%s",
                     PAYMENT_EVIDENCE_MISMATCH, invoice_id, obj.get("id"), obj.get("payment_intent"),
                     "absent" if existing.get("amount_charged_cents") is None else "present")
        return ledger.STATUS_FAILED, f"invoice_payment_evidence_mismatch {invoice_id}", invoice_id
    already_paid = existing.get("status") in {"paid", "refunded", "partially_refunded"}
    if operator_claim is not None and not _operator_claim_eligible(existing, operator_claim, obj["id"]):
        if already_paid and not existing.get("financial_command"):
            return ledger.STATUS_OK, f"invoice_already_paid {invoice_id}", invoice_id
        return ledger.STATUS_FAILED, f"invoice_command_requires_reconciliation {invoice_id}", invoice_id
    if already_paid:
        if (existing.get("financial_command") and existing.get("stripe_payment_intent_id") != obj.get("payment_intent")
                and (operator_claim is not None or await _bound_by_lookup(db, existing, obj))):
            # FF-33-R001 (the eighth review of the settle PR): a claim the checkout lookup bound is released only for
            # the payment the invoice records, as the re-read below requires; another PaymentIntent's payment is never
            # taken for it, and the recorded payment's own event or the settle step releases the claim.
            logger.error("%s: the recorded payment did not identify the lookup-bound PaymentIntent; nothing was applied. "
                         "invoice=%s checkout_session=%s payment_intent=%s recorded=%s",
                         PAYMENT_EVIDENCE_MISMATCH, invoice_id, obj.get("id"), obj.get("payment_intent"),
                         existing.get("stripe_payment_intent_id"))
            refusal = checkout_settle.unmatched_payment(existing)
            return ledger.STATUS_FAILED, f"{refusal} {invoice_id}", invoice_id
        await _finish_paid_claim(db, existing, obj, outcome)
        return ledger.STATUS_OK, f"invoice_already_paid {invoice_id}", invoice_id
    if existing.get("status") not in {"open", "overdue"}:
        return ledger.STATUS_FAILED, f"invoice_not_collectable {invoice_id}", invoice_id
    bound_session = await _bound_by_lookup(db, existing, obj, operator_checkout)
    if operator_claim is not None and (operator_checkout is None or not bound_session):
        return ledger.STATUS_FAILED, f"checkout_binding_not_confirmed {invoice_id}", invoice_id
    if bound_session:
        # FF-33-R001 (Q37 on #1670; Q34 point 3 and Q35: whichever path settles it): a session the checkout lookup
        # bound settles only once Stripe's PaymentIntent shows the money went to the account recorded for the attempt.
        # Ordinary checkouts are not read. A PaymentIntent that cannot be read raises, so the delivery fails and is
        # retried; nothing is settled without the check.
        paid_to = None
        if obj.get("payment_intent"):
            paid_to = await checkout_settle.read_payment_destination(
                stripe_client(os.environ.get("STRIPE_API_KEY")), obj["payment_intent"],
                existing.get("stripe_destination_account_id"), operator_checkout=operator_checkout)
        if paid_to is None or paid_to != existing.get("stripe_destination_account_id"):
            logger.error("%s: a lookup-bound payment did not go to the account recorded for the attempt; nothing was "
                         "applied. invoice=%s checkout_session=%s payment_intent=%s paid_to=%s recorded=%s",
                         PAYMENT_EVIDENCE_MISMATCH, invoice_id, obj.get("id"), obj.get("payment_intent"), paid_to,
                         existing.get("stripe_destination_account_id"))
            return ledger.STATUS_FAILED, f"invoice_destination_requires_reconciliation {invoice_id}", invoice_id
    paid_at = _iso(_now())
    terminal = fe.envelope(existing, action="invoice.processor_settled", operation_id=(event_evidence or {}).get('event_id'),
        links={'command_id':(existing.get('financial_command') or {}).get('id'), 'provider_event_id':(event_evidence or {}).get('event_id'),
               'checkout_session_id':obj.get('id'), 'payment_intent_id':obj.get('payment_intent')},
        effective_at=paid_at, source_at=(event_evidence or {}).get('source_created'), provider=event_evidence, state='completed')
    update = {
        "payment_evidence": terminal,
        "status": "paid",
        "paid_at": paid_at,
        "paid_via": "stripe_connect",
        "stripe_payment_intent_id": obj.get("payment_intent"),
    }
    if existing.get('financial_ledger'):
        from core.financial_journal import PROCESSOR_BASIS, position
        from copy import deepcopy
        try:
            balance = position(existing)
            claim = await db[financial_commands.COLLECTION].find_one({'_id': (existing.get('financial_command') or {}).get('id')})
            amount = (claim or {}).get('details', {}).get('proceeds_cents')
            if amount != balance['remaining_service_cents'] or not obj.get('payment_intent'):
                raise ValueError('Payment allocation differs from the saved quote')
            entries = deepcopy(existing['financial_ledger'])
            # Refunds and manual reversals rely on the processor basis. The nested provider evidence
            # distinguishes an authenticated operator read from a delivered webhook event.
            entries['entries'].append({'id': 'processor:' + obj['id'], 'kind': 'processor_payment',
                'currency': 'USD', 'amount_cents': amount, 'charged_cents': existing.get('amount_charged_cents'), 'destination_account': existing.get('stripe_destination_account_id'), 'evidence_reference': obj['payment_intent'],
                'recorded_at': paid_at, 'payment_basis': PROCESSOR_BASIS,
                'evidence': {**terminal, 'amount_cents':amount, 'links':{**terminal['links'],'entry_id':'processor:' + obj['id']}}})
            position({**existing, 'financial_ledger': entries})
            update['financial_ledger'] = entries
        except ValueError:
            return ledger.STATUS_FAILED, f"invoice_allocation_requires_reconciliation {invoice_id}", invoice_id
    # The platform fee is collected only when payment actually collects.
    # Checkout recorded it as pending; this is the moment it becomes collected.
    if existing.get("platform_fee_status") == FEE_STATUS_PENDING:
        update.update({
            "platform_fee_status": FEE_STATUS_COLLECTED,
            "platform_fee_collected_cents": int(existing.get("platform_fee_cents") or 0),
            "platform_fee_collected_at": paid_at,
        })
    if settled or existing.get("payment_rail") == psf.RAIL_BANK_TRANSFER:
        update["settlement_status"] = "settled"
        update["settled_at"] = paid_at
    scope = financial_commands.webhook_scope(existing)
    if operator_claim is not None:
        # webhook_scope compares the entire claim as read above. A return or expiry may be recorded
        # without changing that claim until its event finishes releasing it.
        scope.update(settlement_status={"$ne": "returned"}, last_expired_checkout_session_id={"$ne": obj["id"]})
    changed = await db.invoices.update_one(scope, {"$set": update})
    if changed.matched_count != 1:
        if bound_session:
            # A lookup-bound settle waits for Stripe between its read and its write (Q37's check), so a settle of the
            # same payment can land meanwhile: the settle step, or this session's other event. Read again, an invoice
            # paid by this PaymentIntent is answered as already paid (the second review of the settle PR).
            again = await db.invoices.find_one({"id": invoice_id}, {"_id": 0})
            if ((again or {}).get("status") == "paid"
                    and again.get("stripe_payment_intent_id") == obj.get("payment_intent")):
                # As the already-paid branch above: the claim is released here too, so a release the other writer
                # could not finish is finished by this event (the third review of the settle PR), from the invoice as
                # it is now, so a release already made is left as it is (the fourth review).
                if operator_claim is None or _operator_claim_eligible(again, operator_claim, obj["id"]):
                    await _finish_paid_claim(db, again, obj, outcome)
                return ledger.STATUS_OK, f"invoice_already_paid {invoice_id}", invoice_id
        return ledger.STATUS_FAILED, f"invoice_changed_during_settlement {invoice_id}", invoice_id
    if outcome is not None:
        outcome["wrote"] = True
    try:
        await _finish_paid_claim(db, existing, obj, outcome)
    finally:
        # This call's payment write was acknowledged. A failed claim release must not skip its
        # best-effort financial audit; a claim-only retry never reaches this point.
        await fe.record_audit(db, existing, action="invoice.processor_settled", metadata=terminal['links'])
    return ledger.STATUS_OK, f"invoice_paid {invoice_id}", invoice_id


def build_router(*, db) -> APIRouter:
    router = APIRouter(tags=["barn-invoice-payments"])

    async def _mark_invoice_paid(invoice_id: str, obj: Dict[str, Any], *, settled: bool = False, event_evidence=None):
        return await mark_invoice_paid(db, invoice_id, obj, settled=settled, event_evidence=event_evidence)

    async def _mark_invoice_returned(invoice_id: str, obj: Dict[str, Any], *, event_evidence=None):
        """A returned bank transfer leaves the invoice open and unpaid, records
        the returned-payment fee as due, and tells the owner (terms 3.4, 3.6)."""
        existing = await db.invoices.find_one({"id": invoice_id}, {"_id": 0})
        if existing is None:
            return ledger.STATUS_FAILED, f"invoice_missing {invoice_id}", invoice_id
        if program_bound(existing):
            return ledger.STATUS_FAILED, f"trainer_payee_adapter_required {invoice_id}", invoice_id
        if not financial_commands.webhook_matches(existing, obj):
            return ledger.STATUS_FAILED, f"invoice_command_requires_reconciliation {invoice_id}", invoice_id
        if existing.get("status") == "paid":
            return ledger.STATUS_FAILED, f"failure_after_paid {invoice_id}", invoice_id
        ts = _iso(_now())
        terminal = fe.envelope(existing, action="invoice.processor_returned", operation_id=(event_evidence or {}).get('event_id'),
            links={'command_id':(existing.get('financial_command') or {}).get('id'),'provider_event_id':(event_evidence or {}).get('event_id'),
                   'checkout_session_id':obj.get('id'),'payment_intent_id':obj.get('payment_intent')},
            effective_at=ts, source_at=(event_evidence or {}).get('source_created'), provider=event_evidence, state='completed')
        update = {"payment_evidence":terminal, "settlement_status": "returned", "payment_returned_at": ts,
                  "returned_payment_fee_due_cents": psf.RETURNED_PAYMENT_FEE_CENTS,
                  "returned_payment_fee_status": "uncollected",
                  "stripe_payment_intent_id": obj.get("payment_intent") or existing.get("stripe_payment_intent_id")}
        if existing.get('financial_ledger'):
            from copy import deepcopy
            from core.financial_journal import position
            evidence = deepcopy(existing['financial_ledger'])
            fee_id = 'returned-fee:' + str(obj.get('id'))
            if not any(entry['id'] == fee_id for entry in evidence['entries']):
                evidence['entries'].append({'id': fee_id, 'kind': 'returned_fee', 'currency': 'USD', 'amount_cents': psf.RETURNED_PAYMENT_FEE_CENTS,
                    'evidence_reference': obj.get('id'), 'recorded_at': ts, 'payment_basis': 'verified_processor_terminal_event',
                    'evidence':{**terminal,'amount_cents':psf.RETURNED_PAYMENT_FEE_CENTS,'links':{**terminal['links'],'entry_id':fee_id}}})
            evidence['terminal_attempts'] = [*(evidence.get('terminal_attempts') or []), {'session_id': obj.get('id'), 'state': 'returned', 'verified_at': ts}]
            balance = position({**existing, 'financial_ledger': evidence})
            update.update(financial_ledger=evidence, returned_payment_fee_due_cents=balance['returned_fee_due_cents'])
        changed = await db.invoices.update_one(financial_commands.webhook_scope(existing), {"$set": update})
        if changed.matched_count != 1:
            return ledger.STATUS_FAILED, f"invoice_changed_during_return {invoice_id}", invoice_id
        await financial_commands.finish_webhook(db, existing, obj, state="returned")
        await fe.record_audit(db, existing, action="invoice.processor_returned", metadata=terminal["links"])
        if existing.get("owner_id"):
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.insert_one(db, {
                "id": str(uuid.uuid4()), "user_id": existing["owner_id"], "event_id": invoice_id,
                "event_type": "invoice.payment_returned", "category": "billing",
                "title": "Bank transfer returned for a barn invoice",
                "summary": (f"Your bank transfer for barn invoice {invoice_id} was returned unpaid. The invoice is still due. "
                            f"A ${psf.RETURNED_PAYMENT_FEE_CENTS / 100:.2f} returned-payment fee applies."),
                "link": f"/billing/invoices/{invoice_id}", "link_label": "View invoice",
                "task_id": None, "subject_horse_ids": [existing.get("horse_id")] if existing.get("horse_id") else [],
                "occurred_at": ts, "read_at": None, "created_at": ts,
            })
        return ledger.STATUS_OK, f"invoice_payment_returned {invoice_id}", invoice_id

    @router.post("/webhook/stripe-barn-invoices")
    async def barn_invoices_webhook(request: Request):
        payload = await request.body()
        sig = request.headers.get("Stripe-Signature")
        secret = os.environ.get("STRIPE_BARN_INVOICE_WEBHOOK_SECRET")
        # Stripe delivers account.updated for Express connected accounts only to an
        # endpoint registered to listen on connected accounts, which has its own
        # signing secret; checkout.session.completed for the destination charge
        # arrives on the platform endpoint. Both post here (cutover plan 4.2).
        connect_secret = os.environ.get("STRIPE_BARN_INVOICE_CONNECT_WEBHOOK_SECRET")
        api_key = os.environ.get("STRIPE_API_KEY")
        if not api_key and _is_production():
            raise HTTPException(500, "STRIPE_API_KEY is required in production.")

        if secret or connect_secret:
            if not secret and _is_production():
                raise HTTPException(500, "STRIPE_BARN_INVOICE_WEBHOOK_SECRET is required in production.")
            try:
                ev_obj = construct_webhook_event_any(
                    payload=payload, sig_header=sig, secrets=(secret, connect_secret), api_key=api_key)
                event = ev_obj if isinstance(ev_obj, dict) else (
                    ev_obj.to_dict() if hasattr(ev_obj, "to_dict") else dict(ev_obj))
            except Exception as ex:
                logger.warning("stripe-barn-invoices webhook signature invalid: %s", ex)
                raise HTTPException(400, "Invalid webhook signature.")
        else:
            if _is_production():
                raise HTTPException(500, "STRIPE_BARN_INVOICE_WEBHOOK_SECRET is required in production.")
            try:
                import json
                event = json.loads(payload or b"{}")
            except Exception as ex:
                logger.warning("stripe-barn-invoices webhook parse failed (dev): %s", ex)
                raise HTTPException(400, "Invalid webhook payload.")

        event_type = event.get("type") or ""
        event_evidence = fe.webhook_evidence(payload, event, verified=bool(secret or connect_secret))
        claim = await ledger.claim(db, "barn_invoice_billing_events", event, delivery_evidence=event_evidence)
        if claim == ledger.CLAIM_DUPLICATE:
            return {"ok": True, "duplicate": True}

        obj = (event.get("data") or {}).get("object") or {}
        outcome, summary, resource_id = ledger.STATUS_IGNORED, f"ignored {event_type}", None
        try:
            if event_type == "checkout.session.completed":
                invoice_id = (obj.get("metadata") or {}).get("equinesync_invoice_id")
                if not invoice_id:
                    summary = "checkout_without_invoice_metadata"
                elif obj.get("payment_status") == "unpaid":
                    # Bank transfer: authorised, not yet settled (terms 3.5).
                    existing = await db.invoices.find_one({"id": invoice_id}, {"_id": 0})
                    if not existing or program_bound(existing) or not financial_commands.webhook_matches(existing, obj) or existing.get("status") not in {"open", "overdue"}:
                        outcome, summary, resource_id = ledger.STATUS_FAILED, f"invoice_command_requires_reconciliation {invoice_id}", invoice_id
                    else:
                        changed = await db.invoices.update_one(
                            financial_commands.webhook_scope(existing),
                            {"$set": {"settlement_status": "processing", "authorized_at": _iso(_now()),
                                      "stripe_payment_intent_id": obj.get("payment_intent")}},
                        )
                        outcome, summary, resource_id = (ledger.STATUS_OK if changed.matched_count == 1 else ledger.STATUS_FAILED), f"invoice_awaiting_settlement {invoice_id}", invoice_id
                else:
                    outcome, summary, resource_id = await _mark_invoice_paid(invoice_id, obj, event_evidence=event_evidence)

            elif event_type == "checkout.session.async_payment_succeeded":
                invoice_id = (obj.get("metadata") or {}).get("equinesync_invoice_id")
                if invoice_id:
                    outcome, summary, resource_id = await _mark_invoice_paid(invoice_id, obj, settled=True, event_evidence=event_evidence)
                else:
                    summary = "checkout_without_invoice_metadata"

            elif event_type == "checkout.session.async_payment_failed":
                invoice_id = (obj.get("metadata") or {}).get("equinesync_invoice_id")
                if invoice_id:
                    outcome, summary, resource_id = await _mark_invoice_returned(invoice_id, obj, event_evidence=event_evidence)
                else:
                    summary = "checkout_without_invoice_metadata"

            elif event_type == "checkout.session.expired":
                invoice_id = (obj.get("metadata") or {}).get("equinesync_invoice_id")
                existing = await db.invoices.find_one({"id": invoice_id}, {"_id": 0}) if invoice_id else None
                if expiry_applies(existing, obj):
                    changed = await db.invoices.update_one(financial_commands.webhook_scope(existing),
                                                           {"$set": expiry_fields(obj)})
                    if changed.matched_count == 1:
                        await financial_commands.finish_webhook(db, existing, obj, state="expired")
                        outcome, summary, resource_id = ledger.STATUS_OK, f"invoice_checkout_expired {invoice_id}", invoice_id
                    elif (finance_features.enabled(finance_features.CHECKOUT_LOOKUP)
                          and expiry_already_applied(await db.invoices.find_one({"id": invoice_id}, {"_id": 0}), obj)):
                        # The release (or another delivery of this expiry) wrote it between this read and this write
                        # (the second review of PR 5), as the provider webhook answers the same case.
                        outcome, summary, resource_id = ledger.STATUS_OK, f"invoice_checkout_expired {invoice_id}", invoice_id
                    else:
                        outcome, summary, resource_id = ledger.STATUS_FAILED, f"invoice_changed_during_expiry {invoice_id}", invoice_id
                elif (finance_features.enabled(finance_features.CHECKOUT_LOOKUP)
                      and expiry_already_applied(existing, obj)):
                    outcome, summary, resource_id = ledger.STATUS_OK, f"invoice_checkout_expired {invoice_id}", invoice_id
                else:
                    outcome, summary, resource_id = ledger.STATUS_FAILED, f"invoice_expiry_requires_reconciliation {invoice_id}", invoice_id

            elif event_type == "account.updated":
                # F-27-2: the same KYC-1 sync as trainers and providers -- the
                # seven-state payout_eligibility object plus the legacy four-value
                # status, with step-up notification to the barn's admins.
                account_id = obj.get("id")
                if account_id:
                    legacy_status = connect_status_from_account(obj)
                    elig = await kyc.apply_account_update(db, obj, request=request)
                    if elig is None:
                        # No barn carries this account (a delivery for another
                        # surface's account, one not yet stored, or one left unused when
                        # two onboarding requests overlapped): legacy write only.
                        await db.barns.update_one(
                            {"stripe_connect_account_id": account_id},
                            {"$set": {
                                "stripe_connect_status": legacy_status,
                                "stripe_connect_updated_at": _iso(_now()),
                            }},
                        )
                    summary = f"account_{'ignored' if elig is None else 'synced'} {account_id}"
                    outcome, resource_id = ledger.STATUS_OK, account_id

            elif payouts.is_payout_event(event_type):
                # F-27-7: the barn's payouts are recorded against the barn row.
                await payouts.record_payout_event(db, event, request=request)
                outcome, summary, resource_id = ledger.STATUS_OK, f"payout_recorded {obj.get('id')}", obj.get("id")
        except Exception as ex:
            logger.exception("stripe-barn-invoices webhook handler failed event=%s type=%s", event.get("id"), event_type)
            await ledger.finalize(db, "barn_invoice_billing_events", event, ledger.STATUS_FAILED,
                                  summary=f"handler_exception {event_type}", error_class=type(ex).__name__)
            raise HTTPException(500, "Webhook handler failed; retry expected.")

        await ledger.finalize(db, "barn_invoice_billing_events", event, outcome, summary=summary, resource_id=resource_id)
        return {"ok": True}

    return router
