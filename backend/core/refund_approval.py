"""A second approver for large customer refunds on barn invoices (FF-34-R002; founder, 2 Nov 2026,
lead session 07:21Z).

The barn owner or anyone with the barn's billing authority may refund a customer. A refund that
returns more than $500 to the payer (the processor refund's ``payer_refund_cents``, the service
share plus its proportional fee) also needs a second person with that authority, not the one who
asked. Below the threshold nothing changes.

* A request above the threshold is kept here, not sent to the processor. The barn's other billing
  people are told, neutrally.
* Another authorized person approves it: the refund then runs exactly as requested (re-quoted, so
  a payment that changed meanwhile is refused), recorded with both people.
* The requester may withdraw it; another authorized person may decline it. Either closes it.
* A trainer program's invoice is unchanged until the founder answers who its second approver is.

Dormant: a no-op unless ``FINANCE_FEATURES`` names ``refund_approval``.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastapi import HTTPException

from core.finance_features import REFUND_APPROVAL, enabled as finance_enabled

COLLECTION = "refund_approvals"
THRESHOLD_CENTS = 50000
PENDING, EXECUTING, APPROVED, DECLINED, WITHDRAWN, OUTCOME_PENDING = (
    "pending", "executing", "approved", "declined", "withdrawn", "outcome_pending")
SECOND_PERSON = "A second person with the barn's billing authority must approve this refund"


def enabled() -> bool:
    return finance_enabled(REFUND_APPROVAL)


def needs_second(invoice: Dict[str, Any], plan: Dict[str, Any]) -> bool:
    if not enabled() or invoice.get("trainer_program_id"):
        return False
    return int(plan.get("payer_refund_cents") or 0) > THRESHOLD_CENTS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "invoice_id", "state", "requested_by", "payer_refund_cents", "service_refund_cents",
            "payment_entry_id", "reason", "created_at", "decided_by", "decided_at", "note", "refund_entry_id")
    return {k: row.get(k) for k in keys}


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index([("invoice_id", 1), ("requested_by", 1), ("request_id", 1)], unique=True,
                                      name="refund_approvals_one_per_request")


async def request(db, user: Dict[str, Any], invoice: Dict[str, Any], body: Dict[str, Any],
                  plan: Dict[str, Any]) -> Dict[str, Any]:
    """Keep a refund above the threshold for a second approver. The caller has checked authority."""
    from pymongo.errors import DuplicateKeyError
    await ensure_indexes(db)
    existing = await db[COLLECTION].find_one({"invoice_id": invoice["id"], "requested_by": user["id"],
                                              "request_id": body["request_id"]}, {"_id": 0})
    if existing:
        return view(existing)
    at = _now()
    row = {"id": f"refundapproval-{uuid.uuid4().hex}", "invoice_id": invoice["id"], "barn_id": invoice["barn_id"],
           "requested_by": user["id"], "request_id": body["request_id"], "payment_entry_id": body["payment_entry_id"],
           "amount_cents": body["amount_cents"], "reason": body["reason"],
           "payer_refund_cents": plan["payer_refund_cents"], "service_refund_cents": plan["service_refund_cents"],
           "state": PENDING, "created_at": at, "updated_at": at}
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        return view(await db[COLLECTION].find_one({"invoice_id": invoice["id"], "requested_by": user["id"],
                                                   "request_id": body["request_id"]}, {"_id": 0}))
    await _notify(db, row, invoice, exclude=user["id"])
    return view(row)


async def for_invoice(db, invoice_id: str) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"invoice_id": invoice_id}, {"_id": 0}).sort("created_at", -1).to_list(50)
    return [view(r) for r in rows]


async def _pending(db, invoice: Dict[str, Any], approval_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": approval_id, "invoice_id": invoice["id"]}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Refund approval not found")
    if row.get("state") != PENDING:
        raise HTTPException(409, "This refund is no longer waiting for approval")
    return row


async def approve(db, user: Dict[str, Any], invoice: Dict[str, Any], approval_id: str, *,
                  execute: Callable[[Dict[str, Any], Dict[str, Any]], Awaitable[Dict[str, Any]]]) -> Dict[str, Any]:
    """A second authorized person runs the refund as requested. The caller has checked authority."""
    row = await _pending(db, invoice, approval_id)
    if row["requested_by"] == user["id"]:
        raise HTTPException(403, SECOND_PERSON)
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
    except HTTPException:
        # Nothing sent to the processor: back to waiting. A held refund command means an outcome
        # may exist; the existing refund receipt and reconciliation path settles it.
        current = await db.invoices.find_one({"id": invoice["id"]}, {"_id": 0, "financial_command": 1})
        held = bool((current or {}).get("financial_command"))
        await db[COLLECTION].update_one({"id": row["id"], "state": EXECUTING}, {"$set": {
            "state": OUTCOME_PENDING if held else PENDING, "updated_at": _now(),
            **({} if held else {"decided_by": None, "decided_at": None})}})
        raise
    await db[COLLECTION].update_one({"id": row["id"], "state": EXECUTING},
                                    {"$set": {"state": APPROVED, "updated_at": _now()}})
    return {**result, "approval": view(await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}))}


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
        await db.notifications.update_one({"_id": notice_id}, {"$setOnInsert": {
            "id": notice_id, "user_id": uid, "event_id": invoice["id"], "event_type": "billing.refund_approval_requested",
            "category": "billing", "title": "A refund needs a second approval", "summary": summary,
            "link": f"/billing/invoices/{invoice['id']}", "link_label": "Review", "task_id": None,
            "subject_horse_ids": [], "occurred_at": row["created_at"], "read_at": None, "created_at": row["created_at"]}},
            upsert=True)
