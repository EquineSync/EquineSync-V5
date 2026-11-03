"""Failed-payment recovery reminders (FF-34-R006; founder, 2 Nov 2026, lead session 07:21Z).

After a payment on a barn invoice fails or comes back (a returned bank transfer or a failed
asynchronous payment, both recorded as ``payment_returned_at``), the payer is reminded three times:
on days 1, 4 and 10 after the failure. The return handler already tells them on the day itself.

* A reminder is sent once per step, keyed by invoice, failure time and step. A later failure starts
  its own schedule.
* After downtime only the latest step that is due is sent; earlier missed steps are skipped, not
  sent in a burst. A step is sent only within WINDOW_DAYS of its day, so switching this on, or a
  long outage, never sends a reminder about a failure long past.
* Reminders stop once nothing is owed or the invoice is no longer open. While a new payment is
  pending the tick is skipped (no new payment is taken while an earlier one is pending: the
  invoice projection's ``pending_settlement`` and ``pending_confirmation`` holds).
* The wording follows the invoice's current projection: payable, it points to Billing; held (a
  returned-payment fee still to be reconciled), it says the barn will confirm how to pay.
* Only to someone who may read the bill as their own now, by the rules payer visibility and checkout
  use (billing_responsibility.can_read_personal: the current payer, never a minor or an ex-assigned
  owner; billing_age: an available account with no conflicting minor profile); never while the invoice
  is in dispute; never the reason for the failure beyond "returned unpaid". The date shown is the
  barn's local date.

Dormant: a no-op unless ``FINANCE_FEATURES`` names ``payment_recovery``.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.finance_features import PAYMENT_RECOVERY, enabled as finance_enabled

logger = logging.getLogger(__name__)

STEPS = (1, 4, 10)
WINDOW_DAYS = 3
STATE = "payment_recovery_reminders"
OPEN = ("open", "overdue")
PENDING = ("processing", "awaiting_authorization")


def enabled() -> bool:
    return finance_enabled(PAYMENT_RECOVERY)


def _parse(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def due_step(failure_at: datetime, now: datetime, sent) -> Optional[int]:
    """The latest step whose day has come, within WINDOW_DAYS of it, and that has not been sent."""
    days = (now - failure_at).days
    due = [step for step in STEPS if step <= days < step + WINDOW_DAYS and step not in (sent or [])]
    return max(due) if due else None


def owed_cents(invoice: Dict[str, Any], projection: Dict[str, Any]) -> Optional[int]:
    """What is still owed. A held invoice with no allocation ledger (an older one) projects no
    remaining amount; it has no allocations, so its whole total is owed."""
    remaining = projection.get("remaining_service_amount_cents")
    if isinstance(remaining, int):
        return remaining
    if projection.get("state") == "returned_payment" and not invoice.get("financial_ledger"):
        from core.billing_projection import cents
        try:
            return cents(invoice.get("total"))
        except (TypeError, ValueError):
            return None
    return None


def _summary(invoice: Dict[str, Any], projection: Dict[str, Any], failure_at: datetime, owed_cents_: int, zone) -> str:
    label = invoice.get("invoice_number") or invoice["id"]
    owed = owed_cents_ / 100
    when = failure_at.astimezone(zone).date().isoformat()
    then = ("You can pay it from Billing." if projection.get("collectable")
            else "The barn will confirm how to pay it.")
    fee = projection.get("returned_payment_fee_due_cents") or invoice.get("returned_payment_fee_due_cents")
    fee_text = f" A ${fee / 100:,.2f} returned-payment fee is also due." if isinstance(fee, int) and fee > 0 else ""
    return f"Your payment for barn invoice {label} was returned unpaid on {when}. ${owed:,.2f} is still owed.{fee_text} {then}"


async def _may_be_reminded(db, invoice: Dict[str, Any]) -> bool:
    """The payer may read this bill as their own now, by payer visibility's and checkout's rules."""
    from fastapi import HTTPException
    from core import billing_age, billing_responsibility
    payer = await db.users.find_one({"id": invoice.get("owner_id")}, {"_id": 0})
    if not payer or not billing_age.available(payer):
        return False
    try:
        # As this barn's payer: a payer whose home barn is another one still reads this bill as theirs.
        if not await billing_responsibility.can_read_personal(db, {**payer, "barn_id": invoice.get("barn_id")}, invoice):
            return False
    except HTTPException:  # a minor account
        return False
    return not await billing_age.age_conflict(db, payer)


async def sweep(db, *, now: Optional[datetime] = None) -> Dict[str, int]:
    """One pass. Counts: sent, not_due, skipped_pending, finished, failed."""
    counts = {"sent": 0, "not_due": 0, "skipped_pending": 0, "finished": 0, "failed": 0}
    if not enabled():
        return counts
    from core.billing_projection import enrich_invoices
    now = now or datetime.now(timezone.utc)
    cursor = db.invoices.find({"payment_returned_at": {"$type": "string"}, "status": {"$in": list(OPEN)}},
                              {"_id": 0})
    async for invoice in cursor:
        try:
            counts[await _remind(db, invoice, now, enrich_invoices)] += 1
        except Exception:
            logger.exception("payment recovery: invoice %s failed", invoice.get("id"))
            counts["failed"] += 1
    return counts


async def _remind(db, invoice: Dict[str, Any], now: datetime, enrich) -> str:
    failure_raw = invoice["payment_returned_at"]
    failure_at = _parse(failure_raw)
    state = invoice.get(STATE) if isinstance(invoice.get(STATE), dict) else {}
    sent = state.get("sent") if state.get("failure_at") == failure_raw else []
    if failure_at is None or len(sent or []) >= len(STEPS) or set(sent or []) >= set(STEPS):
        return "finished"
    if invoice.get("settlement_status") in PENDING or invoice.get("payment_pending"):
        return "skipped_pending"
    [projected] = await enrich(db, [dict(invoice)])
    projection = projected.get("financial_projection") or {}
    if projection.get("state") in {"pending_settlement", "pending_confirmation"}:
        return "skipped_pending"
    if projection.get("in_dispute"):
        return "not_due"  # the payer disputes it; reminders wait for the dispute
    owed = owed_cents(invoice, projection)
    if not isinstance(owed, int) or owed <= 0:
        return "finished"
    step = due_step(failure_at, now, sent)
    if step is None:
        return "not_due"
    if not await _may_be_reminded(db, invoice):
        return "finished"
    barn = invoice.get("barn_id") or "primary"
    # Re-read just before writing: a payment or credit since the projection above means nothing is sent.
    fresh = await db.invoices.find_one({"id": invoice["id"], "barn_id": invoice.get("barn_id")}, {"_id": 0})
    if (not fresh or fresh.get("status") not in OPEN or fresh.get("payment_returned_at") != failure_raw
            or fresh.get("owner_id") != invoice.get("owner_id")):  # the person checked above is still the payer
        return "finished"
    if fresh.get("settlement_status") in PENDING or fresh.get("payment_pending"):
        return "skipped_pending"
    [reprojected] = await enrich(db, [dict(fresh)])
    projection = reprojected.get("financial_projection") or {}
    if projection.get("state") in {"pending_settlement", "pending_confirmation"}:
        return "skipped_pending"
    owed = owed_cents(fresh, projection)
    if not isinstance(owed, int) or owed <= 0 or projection.get("in_dispute"):
        return "finished"
    from core.barn_clock import barn_zone
    zone = await barn_zone(db, barn)
    payer = {"id": fresh["owner_id"]}
    notice_id = f"payrecovery-{barn}-{invoice['id']}-{failure_raw}-{step}"
    at = now.isoformat()
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.update_one(db, {"_id": notice_id}, {"$setOnInsert": {
        "id": notice_id, "user_id": payer["id"], "event_id": invoice["id"],
        "event_type": "invoice.payment_recovery_reminder", "category": "billing",
        "title": "A returned payment is still owed", "summary": _summary(fresh, projection, failure_at, owed, zone),
        "link": f"/billing/invoices/{invoice['id']}", "link_label": "View invoice", "task_id": None,
        "subject_horse_ids": [invoice["horse_id"]] if invoice.get("horse_id") else [],
        "occurred_at": at, "read_at": None, "created_at": at}}, upsert=True)
    # Steps up to this one are done: an earlier missed step is skipped, never sent late.
    done = sorted({*(sent or []), *(s for s in STEPS if s <= step)})
    await db.invoices.update_one({"id": invoice["id"], "barn_id": invoice.get("barn_id"), "payment_returned_at": failure_raw},
                                 {"$set": {STATE: {"failure_at": failure_raw, "sent": done, "last_sent_at": at}}})
    return "sent"
