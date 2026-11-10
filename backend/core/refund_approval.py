"""A second approver for large customer refunds on barn invoices (FF-34-R002; founder, 2 Nov 2026,
lead session 07:21Z).

The barn owner or anyone with the barn's billing authority may refund a customer. A refund whose
service amount is more than $500 (the processor refund's ``service_refund_cents``; the proportional
fee refunded does not count; founder, 2 Nov 07:50Z, C32) also needs a second person with that
authority, not the one who asked. At or below the threshold nothing changes. Each refund is measured
on its own, as the founder worded it.

* A request above the threshold is kept here, not sent to the processor. The barn's other billing
  people are told, neutrally.
* Another authorized person approves it: the refund then runs exactly as requested (re-quoted, so
  a payment that changed meanwhile is refused), recorded with both people.
* The requester may withdraw it; another authorized person may decline it. Either closes it. A
  request not decided within EXPIRY_DAYS expires. The requester must still hold the barn's billing
  authority when it is approved.
* An approved refund runs once: its processor idempotency key is the approval's own, and a ledger
  entry already carrying the approval id stops any rerun. If running it fails, the outcome is read from
  the ledger and the refund's own command: nothing sent returns it to waiting; anything else is
  outcome_pending until reconciled. Reconcile reads the processor refund as the approver who sent it;
  when the processor never answered with a refund it releases the hold, so the request can be approved
  again and the shared key returns any refund that was in fact made. An approval still running (within
  LEASE_MINUTES) is never reconciled.
* Each refund is measured on its own (founder, C35): splitting one into several takes one approval each.
* A trainer program's invoice keeps its single approval: no second approver (founder, C32).

Dormant: a no-op unless ``FINANCE_FEATURES`` names ``refund_approval``.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException

from core.finance_features import REFUND_APPROVAL, enabled as finance_enabled

COLLECTION = "refund_approvals"
THRESHOLD_CENTS = 50000
EXPIRY_DAYS = 30
LEASE_MINUTES = 15  # an approval still running is never reconciled from under itself
PENDING, EXECUTING, APPROVED, DECLINED, WITHDRAWN, OUTCOME_PENDING, EXPIRED = (
    "pending", "executing", "approved", "declined", "withdrawn", "outcome_pending", "expired")
SECOND_PERSON = "A second person with the barn's billing authority must approve this refund"


def enabled() -> bool:
    return finance_enabled(REFUND_APPROVAL)


def needs_second(invoice: Dict[str, Any], plan: Dict[str, Any]) -> bool:
    if not enabled() or invoice.get("trainer_program_id"):
        return False
    return int(plan.get("service_refund_cents") or 0) > THRESHOLD_CENTS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "invoice_id", "state", "requested_by", "payer_refund_cents", "service_refund_cents",
            "payment_entry_id", "reason", "created_at", "decided_by", "decided_at", "note", "refund_entry_id")
    return {k: row.get(k) for k in keys}


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index([("invoice_id", 1), ("requested_by", 1), ("request_id", 1)], unique=True,
                                      name="refund_approvals_one_per_request")


def _same_request(row: Dict[str, Any], body: Dict[str, Any]) -> bool:
    return all(row.get(k) == body.get(k) for k in ("payment_entry_id", "amount_cents", "reason"))


async def request(db, user: Dict[str, Any], invoice: Dict[str, Any], body: Dict[str, Any],
                  plan: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    """Keep a refund above the threshold for a second approver. The caller has checked authority.
    Returns (view, created): a replay of the same request returns it again and re-sends nothing new."""
    from pymongo.errors import DuplicateKeyError
    await ensure_indexes(db)
    existing = await db[COLLECTION].find_one({"invoice_id": invoice["id"], "requested_by": user["id"],
                                              "request_id": body["request_id"]}, {"_id": 0})
    if existing:
        if not _same_request(existing, body):
            raise HTTPException(409, "This refund request contains different content")
        await _notify(db, existing, invoice, exclude=user["id"])  # idempotent; finishes a send that failed
        return view(existing), False
    at = _now()
    row = {"id": f"refundapproval-{uuid.uuid4().hex}", "invoice_id": invoice["id"], "barn_id": invoice["barn_id"],
           "requested_by": user["id"], "request_id": body["request_id"], "payment_entry_id": body["payment_entry_id"],
           "amount_cents": body["amount_cents"], "reason": body["reason"],
           "payer_refund_cents": plan["payer_refund_cents"], "service_refund_cents": plan["service_refund_cents"],
           "state": PENDING, "created_at": at, "updated_at": at}
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        raced = await db[COLLECTION].find_one({"invoice_id": invoice["id"], "requested_by": user["id"],
                                               "request_id": body["request_id"]}, {"_id": 0})
        if not _same_request(raced, body):
            raise HTTPException(409, "This refund request contains different content")
        return view(raced), False
    await _notify(db, row, invoice, exclude=user["id"])
    return view(row), True


async def for_invoice(db, invoice_id: str) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"invoice_id": invoice_id}, {"_id": 0}).sort("created_at", -1).to_list(50)
    return [view(r) for r in rows]


async def _pending(db, invoice: Dict[str, Any], approval_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": approval_id, "invoice_id": invoice["id"]}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Refund approval not found")
    if row.get("state") != PENDING:
        raise HTTPException(409, "This refund is no longer waiting for approval")
    created = datetime.fromisoformat(row["created_at"])
    if datetime.now(timezone.utc) - created > timedelta(days=EXPIRY_DAYS):
        await db[COLLECTION].update_one({"id": row["id"], "state": PENDING}, {"$set": {"state": EXPIRED, "updated_at": _now()}})
        raise HTTPException(409, "This refund request expired; ask again if it is still wanted")
    return row


async def approve(db, user: Dict[str, Any], invoice: Dict[str, Any], approval_id: str, *,
                  execute: Callable[[Dict[str, Any], Dict[str, Any]], Awaitable[Dict[str, Any]]]) -> Dict[str, Any]:
    """A second authorized person runs the refund as requested. The caller has checked authority."""
    row = await _pending(db, invoice, approval_id)
    if row["requested_by"] == user["id"]:
        raise HTTPException(403, SECOND_PERSON)
    from core.chargeback_intake import barn_billing_authority
    if row["requested_by"] not in await barn_billing_authority(db, invoice.get("barn_id") or "primary"):
        raise HTTPException(409, "The person who asked no longer holds the barn's billing authority; ask again")
    at = _now()
    claimed = await db[COLLECTION].update_one({"id": row["id"], "state": PENDING},
                                              {"$set": {"state": EXECUTING, "decided_by": user["id"], "decided_at": at,
                                                        "updated_at": at}})
    if claimed.matched_count != 1:
        raise HTTPException(409, "This refund is no longer waiting for approval")
    body = {"request_id": row["request_id"], "payment_entry_id": row["payment_entry_id"],
            "amount_cents": row["amount_cents"], "reason": row["reason"], "confirmed": True}
    approval = {"approval_id": row["id"], "requested_by": row["requested_by"], "approved_by": user["id"]}
    try:
        result = await execute(body, approval)
    except Exception:
        await _settle(db, {**row, "decided_by": user["id"]}, invoice)
        raise
    await db[COLLECTION].update_one({"id": row["id"], "state": {"$in": [EXECUTING, OUTCOME_PENDING]}},
                                    {"$set": {"state": APPROVED, "updated_at": _now()}})
    return {**result, "approval": view(await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}))}


async def _outcome(db, row: Dict[str, Any], invoice: Dict[str, Any]) -> str:
    """What running the request actually did, read from the ledger and the refund's own command."""
    from core import invoice_financial_commands as commands
    current = await db.invoices.find_one({"id": invoice["id"], "barn_id": invoice["barn_id"]}, {"_id": 0, "financial_ledger": 1})
    entries = ((current or {}).get("financial_ledger") or {}).get("entries") or []
    if any(e.get("kind") == "processor_refund" and (e.get("approval") or {}).get("approval_id") == row["id"]
           for e in entries):
        return APPROVED
    claim = await db[commands.COLLECTION].find_one({
        "invoice_id": invoice["id"], "barn_id": invoice["barn_id"], "actor_id": row["decided_by"],
        "kind": "ledger_processor_refund", "details.request_id": row["request_id"]}, sort=[("started_at", -1)])
    if not claim or (claim.get("state") == "rejected" and not claim.get("provider_refund_id")):
        return PENDING  # nothing reached the processor
    return OUTCOME_PENDING


async def _settle(db, row: Dict[str, Any], invoice: Dict[str, Any]) -> str:
    state = await _outcome(db, row, invoice)
    await db[COLLECTION].update_one({"id": row["id"], "state": {"$in": [EXECUTING, OUTCOME_PENDING]}}, {"$set": {
        "state": state, "updated_at": _now(), **({"decided_by": None, "decided_at": None} if state == PENDING else {})}})
    return state


async def reconcile(db, invoice: Dict[str, Any], approval_id: str, *, client) -> Dict[str, Any]:
    """Settle a request whose run did not finish: read the processor refund as the approver who sent
    it (the existing receipt path), then record what happened. The caller has checked authority."""
    from core import financial_processor_refunds as refunds
    row = await db[COLLECTION].find_one({"id": approval_id, "invoice_id": invoice["id"]}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Refund approval not found")
    if row.get("state") == EXECUTING:
        started = datetime.fromisoformat(row.get("decided_at") or row["updated_at"])
        if datetime.now(timezone.utc) - started < timedelta(minutes=LEASE_MINUTES):
            raise HTTPException(409, "This refund is still being sent; check again in a few minutes")
    elif row.get("state") != OUTCOME_PENDING:
        raise HTTPException(409, "This refund has nothing to reconcile")
    from core import invoice_financial_commands as commands
    current = await db.invoices.find_one({"id": invoice["id"], "barn_id": invoice["barn_id"]}, {"_id": 0})
    actor = {"id": row["decided_by"], "barn_id": invoice["barn_id"]}
    await refunds.reconcile(db, actor, current, row["request_id"], client=client)
    claim = await db[commands.COLLECTION].find_one({
        "invoice_id": invoice["id"], "barn_id": invoice["barn_id"], "actor_id": row["decided_by"],
        "kind": "ledger_processor_refund", "details.request_id": row["request_id"]}, sort=[("started_at", -1)])
    if claim and not claim.get("provider_refund_id") and claim.get("state") not in ("rejected", "complete"):
        # The processor never answered with a refund id. Ask it before releasing anything: an idempotency key
        # lasts about a day and an approval may come weeks later, so a refund already made is found by its
        # approval id and recorded, never repeated.
        latest = await db.invoices.find_one({"id": invoice["id"], "barn_id": invoice["barn_id"]}, {"_id": 0})
        held = {**claim, "id": claim.get("id") or claim["_id"]}
        details = claim.get("details") or {}
        made = _made_refund(client, (details.get("plan") or {}).get("payment_intent"), row["id"])
        if made:
            await refunds.finalize(db, latest, held, row["decided_by"], details, details["plan"], made,
                                   approval=details.get("approval"))
        else:
            await commands.finish(db, latest, held, state="rejected")
    await _settle(db, row, invoice)
    return view(await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}))


def _made_refund(client, payment_intent: Optional[str], approval_id: str) -> Optional[Dict[str, Any]]:
    """The processor refund this approval made on the payment, if any (matched by its metadata)."""
    if not payment_intent:
        return None
    listed = client().v1.refunds.list(params={"payment_intent": payment_intent, "limit": 100})
    rows = listed.get("data") if isinstance(listed, dict) else getattr(listed, "data", [])
    for refund in rows or []:
        refund = refund if isinstance(refund, dict) else refund.to_dict()
        if (refund.get("metadata") or {}).get("equinesync_refund_approval_id") == approval_id:
            return refund
    return None


async def close(db, user: Dict[str, Any], invoice: Dict[str, Any], approval_id: str, note: Optional[str]) -> Dict[str, Any]:
    """The requester withdraws; another authorized person declines. The caller has checked authority."""
    row = await _pending(db, invoice, approval_id)
    state = WITHDRAWN if row["requested_by"] == user["id"] else DECLINED
    at = _now()
    changed = await db[COLLECTION].update_one({"id": row["id"], "state": PENDING}, {"$set": {
        "state": state, "decided_by": user["id"], "decided_at": at, "note": (note or "").strip()[:500] or None,
        "updated_at": at}})
    if changed.matched_count != 1:
        raise HTTPException(409, "This refund is no longer waiting for approval")
    return view(await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}))


async def receipt(db, user: Dict[str, Any], invoice_id: str, request_id: str) -> Optional[Dict[str, Any]]:
    """A request kept for approval, found again by its own request id (the editor's receipt path)."""
    row = await db[COLLECTION].find_one({"invoice_id": invoice_id, "requested_by": user["id"],
                                         "request_id": request_id}, {"_id": 0})
    return view(row) if row else None


async def _notify(db, row: Dict[str, Any], invoice: Dict[str, Any], *, exclude: str) -> None:
    from core.chargeback_intake import barn_billing_authority
    people = [uid for uid in await barn_billing_authority(db, invoice.get("barn_id") or "primary") if uid != exclude]
    label = invoice.get("invoice_number") or invoice["id"]
    summary = (f"A refund of ${row['payer_refund_cents'] / 100:,.2f} on invoice {label} is waiting for a second "
               "approval. Review it before it is sent.")
    for uid in people:
        notice_id = f"{row['id']}-requested-{uid}"
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.update_one(db, {"_id": notice_id}, {"$setOnInsert": {
            "id": notice_id, "user_id": uid, "event_id": invoice["id"], "barn_id": invoice.get("barn_id"),
            "event_type": "billing.refund_approval_requested",
            "category": "billing", "title": "A refund needs a second approval", "summary": summary,
            "link": f"/billing/invoices/{invoice['id']}", "link_label": "Review", "task_id": None,
            "subject_horse_ids": [], "occurred_at": row["created_at"], "read_at": None, "created_at": row["created_at"]}},
            upsert=True)
