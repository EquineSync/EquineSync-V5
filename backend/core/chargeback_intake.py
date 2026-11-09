"""Chargebacks on payments that are not subscriptions (FF-34-R005, slice C1; lead, 1 Nov 2026).

Until now a ``charge.dispute.*`` event for a barn or trainer invoice, a trainer package or a
provider invoice was acknowledged and dropped (only subscription charges were handled). This
module records it as a ``chargeback`` case in the one dispute store (core/dispute_cases.py,
whose row contract it follows, checked by core/dispute_case_contract.py; Providers' module leaves
chargebacks to Finance). A case names the disputed payment in ``subject`` and its links, never in
the bare ``invoice_id`` Providers' holds and action routes read, and its ``source`` is
"processor", never "provider_invoice" (agreed with Providers, 1 Nov).

* **Matched, never guessed.** The event has already passed the platform webhook's signature
  check. Its payment intent must match exactly one payment we recorded ourselves: an invoice's
  processor payment (or its recorded intent), a trainer package purchase or a provider invoice,
  in USD, for no more than we charged. No match, more than one, or an amount over the charge
  goes to ``chargeback_reviews`` for a person: no case and no guessed link.
* **Neutral.** The processor's reason is kept as its code and shown in neutral words; nothing
  calls a chargeback fraud (BPF-BR-015) or decides who is right.
* **Records only.** Nothing here changes a ledger, a balance, a lesson or a payout: the
  processor moves the money (BPF: a dispute does not reverse funds or determine liability).
* **Idempotent and ordered.** One case per dispute (``chargeback-<dispute id>``); each event is
  kept once in its history; the case status follows the dispute's latest state and never goes
  back: a later lifecycle stage wins, and within a stage the later event.
* **Scoped notice.** The issuer of the disputed payment is told (lead, 1 Nov), once per case
  status per person; a lost notice is written when the event is redelivered. A trainer's invoice
  or package tells the trainer and a provider invoice the provider; any other invoice is the
  barn's, and tells whoever holds the barn's invoice authority at that moment (management by
  role, plus staff the barn has named), never a past issuer who has left or lost the role. The payer sees the case on
  their billing card in slice C3.
* **Never moved by a party.** Providers' /disputes routes would let a party act on any row; until
  Providers' guard lands (``PROVIDER_GUARD_MARKER``) a chargeback is kept for review whenever
  Providers' disputes are on.

Behind ``FINANCE_FEATURES=chargebacks``; off, these events are acknowledged as before.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from core import finance_features

logger = logging.getLogger("equinesync.chargeback_intake")

FEATURE = finance_features.CHARGEBACKS
REVIEWS = "chargeback_reviews"
# The dispute's processor status -> the case status (core/dispute_cases.py statuses). A closed
# dispute is "externally_confirmed": decided by the processor, never by a party here.
STATUS = {
    "warning_needs_response": "received", "needs_response": "received",
    "warning_under_review": "under_review", "under_review": "under_review",
    "won": "externally_confirmed", "lost": "externally_confirmed", "warning_closed": "externally_confirmed",
    "charge_refunded": "externally_confirmed", "prevented": "externally_confirmed",
}
STAGE = {"received": 1, "under_review": 2, "externally_confirmed": 3}
# Neutral words for the processor's reason codes (BPF-BR-015: never "fraud").
REASONS = {
    "fraudulent": "The cardholder told their card issuer they did not recognise or authorise this payment.",
    "unrecognized": "The cardholder told their card issuer they did not recognise this payment.",
    "duplicate": "The cardholder says this payment was charged more than once.",
    "credit_not_processed": "The cardholder says a refund or credit they expected was not processed.",
    "product_not_received": "The cardholder says the service was not received.",
    "product_unacceptable": "The cardholder says the service was not as described.",
    "subscription_canceled": "The cardholder says they had cancelled.",
    "debit_not_authorized": "The account holder told their bank they did not authorise this debit.",
}
DEFAULT_REASON = "The payer's card issuer opened a dispute about this payment."
# Providers' /disputes routes act on any row they can read until Providers' guard lands (a
# processor-owned case must never be moved by a party). Providers sets this marker in
# core/dispute_cases.py when its party and action routes refuse rows it does not own; until
# then, while Providers' disputes are on, a matched chargeback is kept for review, not a case.
PROVIDER_GUARD_MARKER = "ROUTES_ACT_ONLY_ON_PROVIDER_ROWS"


def enabled(env=None) -> bool:
    return finance_features.enabled(FEATURE, env)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ts(value: Any) -> Optional[str]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()


def _ref(value: Any) -> Optional[str]:
    return value.get("id") if isinstance(value, dict) else value if isinstance(value, str) and value else None


async def _payments(db, pi: str) -> List[Dict[str, Any]]:
    """Every payment we recorded under this payment intent, with who issued it and what was charged."""
    found: List[Dict[str, Any]] = []
    invoices = db.invoices.find({"$or": [{"stripe_payment_intent_id": pi}, {"financial_ledger.entries": {
        "$elemMatch": {"kind": "processor_payment", "evidence_reference": pi}}}]},
        {"_id": 0, "id": 1, "barn_id": 1, "created_by_user_id": 1, "created_by_role": 1, "owner_id": 1, "currency": 1,
         "amount_charged_cents": 1, "financial_ledger": 1, "invoice_number": 1})
    async for row in invoices.limit(3):
        entry = next((e for e in (row.get("financial_ledger") or {}).get("entries", [])
                      if e.get("kind") == "processor_payment" and e.get("evidence_reference") == pi), {})
        found.append({"type": "invoice", "id": row["id"], "barn_id": row.get("barn_id"),
                      # A trainer's invoice is the trainer's; any other invoice is the barn's, whose
                      # current billing authority is resolved at each notice (lead, 1 Nov).
                      **({"issuer_user_id": row.get("created_by_user_id")} if row.get("created_by_role") == "trainer"
                         else {"issuer_user_id": None, "issuer_barn_id": row.get("barn_id") or "primary"}),
                      "payer_user_id": row.get("owner_id"),
                      "currency": str(row.get("currency") or "USD").upper(),
                      "charged_cents": entry.get("charged_cents", row.get("amount_charged_cents")),
                      "label": f"invoice {row.get('invoice_number') or row['id']}", "link": "/billing"})
    packages = db.trainer_package_purchases.find(
        {"stripe_payment_intent_id": pi},
        {"_id": 0, "id": 1, "barn_id": 1, "trainer_user_id": 1, "purchased_by_user_id": 1, "amount_cents": 1, "package_name": 1})
    async for row in packages.limit(3):
        found.append({"type": "trainer_package_purchase", "id": row["id"], "barn_id": row.get("barn_id"),
                      "issuer_user_id": row.get("trainer_user_id"), "payer_user_id": row.get("purchased_by_user_id"),
                      "currency": "USD", "charged_cents": row.get("amount_cents"),
                      "label": f"package {row.get('package_name') or row['id']}",
                      "link": f"/billing/trainer-packages/{row['id']}"})
    provider = db.provider_invoices.find(
        {"stripe_payment_intent_id": pi},
        {"_id": 0, "id": 1, "barn_id": 1, "provider_user_id": 1, "owner_id": 1, "currency": 1,
         "amount_charged_cents": 1, "invoice_number": 1})
    async for row in provider.limit(3):
        found.append({"type": "provider_invoice", "id": row["id"], "barn_id": row.get("barn_id"),
                      "issuer_user_id": row.get("provider_user_id"), "payer_user_id": row.get("owner_id"),
                      "currency": str(row.get("currency") or "USD").upper(), "charged_cents": row.get("amount_charged_cents"),
                      "label": f"invoice {row.get('invoice_number') or row['id']}", "link": "/billing"})
    return found


def _review_reason(payments: List[Dict[str, Any]], amount: Any, currency: Any) -> Optional[str]:
    if not payments:
        return "no_recorded_payment"
    if len(payments) > 1:
        return "more_than_one_recorded_payment"
    payment = payments[0]
    if not payment.get("issuer_user_id") and not payment.get("issuer_barn_id"):
        return "no_issuer_to_notify"
    if str(currency or "").upper() != payment["currency"] or payment["currency"] != "USD":
        return "currency_differs"
    charged = payment.get("charged_cents")
    if type(charged) is not int or charged <= 0:
        return "charge_amount_unknown"
    if type(amount) is not int or amount <= 0 or amount > charged:
        return "amount_differs_from_payment"
    return None


async def _review(db, dispute: Dict[str, Any], event: Dict[str, Any], reason: str, payments: List[Dict[str, Any]]):
    """Kept for a person: one record per dispute, every event noted once. No case, no link."""
    at = _now()
    await db[REVIEWS].update_one(
        {"_id": dispute["id"]},
        {"$setOnInsert": {"dispute_id": dispute["id"], "created_at": at, "state": "needs_review"},
         "$set": {"reason": reason, "payment_intent": _ref(dispute.get("payment_intent")), "amount_cents": dispute.get("amount"),
                  "currency": dispute.get("currency"), "processor_status": dispute.get("status"),
                  "candidates": [{"type": p["type"], "id": p["id"]} for p in payments], "updated_at": at},
         "$addToSet": {"event_ids": event.get("id")}},
        upsert=True)
    logger.warning("chargeback %s held for review: %s", dispute["id"], reason)


def _event_entry(event: Dict[str, Any], dispute: Dict[str, Any]) -> Dict[str, Any]:
    return {"event_id": event.get("id"), "type": event.get("type"), "at": _ts(event.get("created")),
            "processor_status": dispute.get("status"), "actor": "processor"}


async def handle(db, event: Dict[str, Any]) -> Tuple[Optional[str], tuple]:
    """Record one charge.dispute.* event. Returns (barn_id, summary parts) for the webhook log."""
    dispute = (event.get("data") or {}).get("object") or {}
    if dispute.get("object") != "dispute" or not isinstance(dispute.get("id"), str) or not dispute["id"]:
        raise ValueError("not a dispute object")
    pi = _ref(dispute.get("payment_intent"))
    payments = await _payments(db, pi) if pi else []
    reason = _review_reason(payments, dispute.get("amount"), dispute.get("currency"))
    if reason:
        await _review(db, dispute, event, reason, payments)
        return None, ("chargeback_review", dispute["id"], reason)
    # Only before a case exists: a later event for a recorded case is always applied (the dispute
    # can close after the barn's last manager has gone); _notify then logs that nobody is told.
    case_exists = await db.dispute_cases.find_one({"id": f"chargeback-{dispute['id']}"}, {"_id": 0, "id": 1})
    if not case_exists and not await recipients(db, payments[0]):
        await _review(db, dispute, event, "no_issuer_to_notify", payments)
        return None, ("chargeback_review", dispute["id"], "no_issuer_to_notify")
    from core import dispute_cases
    if dispute_cases.enabled() and not getattr(dispute_cases, PROVIDER_GUARD_MARKER, False):
        await _review(db, dispute, event, "case_routes_not_yet_guarded", payments)
        return None, ("chargeback_review", dispute["id"], "case_routes_not_yet_guarded")
    payment = payments[0]
    closed = str(event.get("type") or "").endswith(".closed")
    status = STATUS.get(dispute.get("status"), "externally_confirmed" if closed else "received")
    case = await _record_case(db, dispute, event, payment, status)
    return payment.get("barn_id"), ("chargeback", dispute["id"], case.get("status"))


async def _record_case(db, dispute, event, payment, status) -> Dict[str, Any]:
    from pymongo.errors import DuplicateKeyError
    from core import dispute_cases
    from core.dispute_case_contract import validate_row
    await dispute_cases.ensure_indexes(db)
    case_id, at, entry = f"chargeback-{dispute['id']}", _now(), _event_entry(event, dispute)
    processor = {"dispute_id": dispute["id"], "payment_intent": _ref(dispute.get("payment_intent")),
                 "charge": _ref(dispute.get("charge")), "status": dispute.get("status"), "reason": dispute.get("reason"),
                 "evidence_due_by": _ts((dispute.get("evidence_details") or {}).get("due_by")),
                 "event_at": entry["at"], "event_created": event.get("created")}
    for _ in range(5):
        current = await db[dispute_cases.COLLECTION].find_one({"id": case_id}, {"_id": 0})
        if current is None:
            row = {"id": case_id, "kind": "chargeback", "status": status, "version": 1, "source": "processor",
                   # A barn invoice's respondent is the barn, not whoever issued it; who that is
                   # in person is resolved at each notice and read.
                   "opened_by": "processor",
                   "respondent_user_id": payment["issuer_user_id"] or f"barn:{payment['issuer_barn_id']}",
                   **({"respondent_barn_id": payment["issuer_barn_id"]} if payment.get("issuer_barn_id") else {}),
                   "payer_user_id": payment.get("payer_user_id"), "barn_id": payment.get("barn_id"),
                   # Never the bare invoice_id Providers' holds, reminders and action routes key on
                   # (agreed with Providers, 1 Nov): the disputed payment is named here only.
                   "subject": {"type": payment["type"], "id": payment["id"], "label": payment["label"]},
                   "links": [{"type": "stripe_dispute", "id": dispute["id"], "verified": True, "asserted_by": "processor"},
                             {"type": "payment_intent", "id": processor["payment_intent"], "verified": True,
                              "asserted_by": "processor"}],
                   "claimed_amount_cents": dispute.get("amount"), "currency": "USD",
                   "reason_text": REASONS.get(dispute.get("reason"), DEFAULT_REASON), "processor": processor,
                   "protective_hold": False, "evidence": [], "responses": [], "information_requests": [],
                   "events": [entry], "processor_event_ids": [event.get("id")], "created_at": at, "updated_at": at}
            validate_row(row)
            try:
                await db[dispute_cases.COLLECTION].insert_one(dict(row))
            except DuplicateKeyError:
                continue  # a concurrent delivery created it: apply this event to it
            await _notify(db, row, payment)
            return row
        if event.get("id") in (current.get("processor_event_ids") or []):
            # Already applied; a notice lost before (the process stopped, or its write failed and
            # the webhook was retried) is written now. Keyed per status, so never twice.
            await _notify(db, current, payment)
            return current
        newer = _is_newer(current, status, event.get("created"))
        update: Dict[str, Any] = {"$push": {"events": entry}, "$addToSet": {"processor_event_ids": event.get("id")},
                                  "$inc": {"version": 1}, "$set": {"updated_at": at}}
        if newer:
            update["$set"].update({"status": status, "processor": processor, "claimed_amount_cents": dispute.get("amount"),
                                   "reason_text": REASONS.get(dispute.get("reason"), DEFAULT_REASON)})
        changed = await db[dispute_cases.COLLECTION].update_one({"id": case_id, "version": current.get("version")}, update)
        if changed.matched_count == 1:
            if newer and status != current.get("status"):
                await _notify(db, {**current, "status": status, "processor": processor}, payment)
            return {**current, **(update["$set"] if newer else {})}
    raise RuntimeError(f"chargeback {dispute['id']}: case kept changing; the event is retried")


def _is_newer(current: Dict[str, Any], status: str, created: Any) -> bool:
    """A later lifecycle stage wins; within a stage, the later event. Never back."""
    old_stage, new_stage = STAGE.get(current.get("status"), 0), STAGE.get(status, 0)
    if new_stage != old_stage:
        return new_stage > old_stage
    old_created = (current.get("processor") or {}).get("event_created")
    return isinstance(created, (int, float)) and (not isinstance(old_created, (int, float)) or created > old_created)


async def barn_billing_authority(db, barn_id: str) -> List[str]:
    """Who may review this barn's invoice finances now (lead, 1 Nov), resolved exactly as a request
    is: each person's role in this barn comes from core.active_barn.apply_active_barn (the user
    row in their home barn; an active facility membership elsewhere), then
    core.barn_grants.has_invoice_authority (management by role, staff the barn has named). Current
    adult accounts only."""
    from fastapi import HTTPException
    from core import barn_grants
    from core.account_memberships import principal_is_current
    from core.active_barn import apply_active_barn
    from core.barn_scope import BARN_MANAGEMENT_ROLES, BARN_STAFF_ROLES
    from core.billing_access import is_minor_account
    roles = sorted(set(BARN_STAFF_ROLES) | set(BARN_MANAGEMENT_ROLES))  # nobody else can hold invoice authority
    candidates = set()
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "owner_user_id": 1}) or {}
    if barn.get("owner_user_id"):
        candidates.add(barn["owner_user_id"])  # still resolved below: being named owner grants nothing alone
    for row in await db.users.find({"barn_id": barn_id, "role": {"$in": roles}}, {"_id": 0, "id": 1}).to_list(None):
        candidates.add(row.get("id"))
    for row in await db.account_memberships.find(
            {"$or": [{"barn_id": barn_id}, {"barn_id": {"$in": [None, ""]}, "account_id": barn_id}],
             "membership_status": "active", "account_type": "facility",
             "source": {"$ne": "users_mirror"}, "role": {"$in": roles}}, {"_id": 0, "user_id": 1}).to_list(None):
        candidates.add(row.get("user_id"))
    candidates.discard(None)
    out = []
    for person in await db.users.find({"id": {"$in": sorted(candidates)}}, {"_id": 0}).to_list(None):
        if not principal_is_current(person) or is_minor_account(person):
            continue
        try:
            await apply_active_barn(db, person, barn_id)  # mutates this copy only, as for a request
        except HTTPException:
            continue  # not a member of this barn
        if await barn_grants.has_invoice_authority(db, person):
            out.append(person["id"])
    return sorted(out)


async def recipients(db, payment: Dict[str, Any]) -> List[str]:
    """Who is told about a chargeback on this payment: the trainer or provider who was paid, or
    for a barn's invoice its current billing authority."""
    if payment.get("issuer_barn_id"):
        return await barn_billing_authority(db, payment["issuer_barn_id"])
    return [payment["issuer_user_id"]] if payment.get("issuer_user_id") else []


async def _notify(db, case: Dict[str, Any], payment: Dict[str, Any]) -> None:
    """Each person told is told once per case status (keyed per person), in neutral words."""
    cents = case.get("claimed_amount_cents") or 0
    due = (case.get("processor") or {}).get("evidence_due_by")
    status = case.get("status")
    if status == "externally_confirmed":
        outcome = (case.get("processor") or {}).get("status")
        summary = (f"The card issuer's review of a ${cents / 100:,.2f} payment for {payment['label']} has finished "
                   f"({'in your favour' if outcome == 'won' else 'not in your favour' if outcome == 'lost' else 'closed'}).")
    else:
        summary = (f"A ${cents / 100:,.2f} payment for {payment['label']} is being disputed through the payer's card issuer. "
                   + case.get("reason_text", DEFAULT_REASON)
                   + (f" Evidence is due by {due[:10]}." if due and status == "received" else ""))
    people = await recipients(db, payment)
    if not people:
        logger.warning("chargeback %s: nobody currently holds the billing authority to tell", case.get("id"))
    for uid in people:
        notice_id = f"chargeback-{(case.get('processor') or {}).get('dispute_id')}-{status}-{uid}"
        notice = {"id": notice_id, "user_id": uid, "event_id": case["id"], "barn_id": case.get("barn_id"),
                  "event_type": "billing.chargeback", "category": "billing", "title": "A payment is being disputed",
                  "summary": summary, "link": payment.get("link") or "/billing", "link_label": "Review",
                  "task_id": None, "subject_horse_ids": [], "occurred_at": _now(), "read_at": None, "created_at": _now()}
        # A failure raises: the webhook answers 502 and the processor redelivers the event, which
        # finds it already applied and writes the notice then.
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.update_one(db, {"_id": notice_id}, {"$setOnInsert": notice}, upsert=True)
