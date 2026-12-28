"""Recurring provider invoices driven by agreed service plans (founder, 28 Oct 2026).

Providers' service plans (FF-46-R006, ``PROVIDER_FEATURES=service_plans``)
expose ``billing_terms(db, plan, on)`` and ``billable_plan_ids(db, on)``. This
module turns them into invoices to the owner, behind
``FINANCE_FEATURES=service_plan_invoices`` (dormant until both are on):

- Each period starts on the plan's ``anchor`` and repeats by ``cadence``. A
  period bills at the terms governing on its start day, so a version that
  takes effect mid-period changes the price from the next period.
- A pause is judged by the period's start day, with no proration: ``paused``
  charges nothing, ``continue`` the full price, and ``reduced`` its stated
  reduced price, named on the invoice line, or the period's price when that is
  lower (a price agreed after the pause, or a continuation that starts during
  it; FF-46-R006 Q60, approved 28 Dec 2026).
- An end, a sale or a suspension makes ``billing_terms`` return nothing, so
  later periods are not billed. Past invoices are never touched.
- The last fixed-term period stops at ``term_ends_on``: it bills only the
  days it covers (price x days covered / days in the period), so a
  month-to-month continuation that starts its own monthly chain the next day
  never bills the same days twice. This is not pause proration.
- One invoice per (plan, period start). The period is claimed first in its
  own collection (unique ``_id``), with a lease and a fixed invoice id, so
  concurrent passes and a pass that dies mid-creation never produce a
  second invoice.

The invoice itself is built by the provider-invoice pass that already makes
recurring invoices (routes/service_provider_payments.py), so totals, payee,
payer designation and the owner's notice are the same as for any other
provider invoice.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from pymongo.errors import DuplicateKeyError

from core import finance_features

FEATURE = finance_features.SERVICE_PLAN_INVOICES
logger = logging.getLogger("equinesync.service_plan_invoices")
CLAIMS = "service_plan_invoice_periods"
WEEKS = {"weekly": 1, "every_2_weeks": 2, "every_4_weeks": 4, "every_6_weeks": 6, "every_8_weeks": 8}
MONTHS = {"monthly": 1, "quarterly": 3}
LEASE_SECONDS = 300
DUE_DAYS = 14   # an invoice is due this many days after the day it is made, never before
_indexed: set = set()


async def _ensure_index(db) -> None:
    """The database guarantee behind one invoice per period: a second insert
    for the same (plan, period) is refused even if two passes ever race."""
    name = getattr(db, "name", "")
    if name not in _indexed:
        await db.provider_invoices.create_index([("service_plan_id", 1), ("period_key", 1)], unique=True,
                                                name="provider_invoices_one_per_service_plan_period",
                                                partialFilterExpression={"service_plan_id": {"$type": "string"}})
        _indexed.add(name)
# A period whose start is older than this is not billed when a pass first sees it
# (a pass that was off for a long time does not bill a backlog).
MAX_CATCH_UP_DAYS = 31


def enabled(env=None) -> bool:
    return finance_features.enabled(FEATURE, env)


def _add_months(day: date, months: int, anchor_day: int) -> date:
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    last = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(anchor_day, last))


def period_start_on_or_before(anchor: date, cadence: str, day: date) -> Optional[date]:
    """The start of the period that ``day`` falls in, or None before the anchor."""
    if day < anchor:
        return None
    if cadence in WEEKS:
        step = 7 * WEEKS[cadence]
        return anchor + timedelta(days=((day - anchor).days // step) * step)
    if cadence in MONTHS:
        step = MONTHS[cadence]
        months = (day.year - anchor.year) * 12 + (day.month - anchor.month)
        start = _add_months(anchor, (months // step) * step, anchor.day)
        if start > day:
            start = _add_months(anchor, (months // step - 1) * step, anchor.day)
        return start
    raise ValueError(f"unknown cadence {cadence!r}")


def next_period_start(anchor: date, cadence: str, start: date) -> date:
    """The day after the period that begins on ``start`` ends."""
    if cadence in WEEKS:
        return start + timedelta(days=7 * WEEKS[cadence])
    if cadence in MONTHS:
        months = (start.year - anchor.year) * 12 + (start.month - anchor.month) + MONTHS[cadence]
        return _add_months(anchor, months, anchor.day)
    raise ValueError(f"unknown cadence {cadence!r}")


def clipped_cents(amount: int, anchor: date, cadence: str, start: date, term_ends_on: Optional[str]) -> tuple:
    """The last fixed-term period stops at the term's end, so the days the
    month-to-month continuation bills from its own start are not billed twice.
    Returns (cents, last_day_billed or None when not clipped)."""
    if not term_ends_on:
        return amount, None
    end = date.fromisoformat(term_ends_on)
    following = next_period_start(anchor, cadence, start)
    if end >= following - timedelta(days=1):
        return amount, None
    covered, length = (end - start).days + 1, (following - start).days
    return (round(amount * covered / length) if covered > 0 else 0), end


def period_amount_cents(terms: Dict[str, Any]) -> Optional[int]:
    """What the period starting on the terms' day bills, or None for nothing."""
    pause = terms.get("pause")
    if terms.get("state") == "paused" and pause:
        charges = pause.get("charges")
        if charges == "paused":
            return None
        if charges == "reduced":
            return min(int(pause.get("reduced_price_cents") or 0), int(terms.get("price_cents") or 0)) or None
    return int(terms.get("price_cents") or 0) or None


def invoice_id_for(plan_id: str, period_start: str) -> str:
    return "pinv_sp_" + hashlib.sha256(f"{plan_id}:{period_start}".encode()).hexdigest()[:24]


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _claim(db, plan_id: str, period_start: str) -> Optional[Dict[str, Any]]:
    """Own this period for one pass, or None when it is done or held by another pass."""
    key = f"{plan_id}:{period_start}"
    now = _now()
    try:
        await db[CLAIMS].insert_one({"_id": key, "plan_id": plan_id, "period_start": period_start, "state": "creating",
                                     "invoice_id": invoice_id_for(plan_id, period_start), "created_at": now.isoformat()})
    except DuplicateKeyError:
        pass
    return await db[CLAIMS].find_one_and_update(
        {"_id": key, "state": "creating",
         "$or": [{"lease_until": {"$exists": False}}, {"lease_until": None}, {"lease_until": {"$lte": now.isoformat()}}]},
        {"$set": {"lease_until": (now + timedelta(seconds=LEASE_SECONDS)).isoformat()}})


async def _bill_plan(db, plan_id: str, today: date, terms_for, create_invoice) -> tuple:
    """Bill one plan's current period. Returns (outcome, claim)."""
    current = await terms_for(db, plan_id, today.isoformat())
    if not current:
        return "skipped", None
    start = period_start_on_or_before(date.fromisoformat(current["anchor"]), current["cadence"], today)
    if start is None or (today - start).days > MAX_CATCH_UP_DAYS:
        return "skipped", None
    terms = current if start == today else await terms_for(db, plan_id, start.isoformat())
    if not terms or terms.get("anchor") != current.get("anchor"):
        return "skipped", None  # the period began under terms that no longer govern it the same way
    amount, clipped_to = period_amount_cents(terms), None
    if amount is not None and terms.get("term_ends_on"):
        clipped, clip_day = clipped_cents(amount, date.fromisoformat(terms["anchor"]), terms["cadence"], start,
                                          terms["term_ends_on"])
        if clip_day:
            # Clip only when the next day starts a new chain (a continuation) or nothing: a same-cadence
            # renewal that keeps the anchor carries the same period on, so the full period is billed.
            after = await terms_for(db, plan_id, (clip_day + timedelta(days=1)).isoformat())
            if not after or after.get("anchor") != terms.get("anchor"):
                amount, clipped_to = clipped, clip_day
    if not amount:
        return "skipped", None
    claim = await _claim(db, plan_id, start.isoformat())
    if not claim:
        return "skipped", None
    reduced = terms.get("state") == "paused" and (terms.get("pause") or {}).get("charges") == "reduced"
    try:
        await create_invoice(terms, start.isoformat(), amount, claim["invoice_id"], reduced,
                             clipped_to.isoformat() if clipped_to else None)
    except Exception as exc:
        await db[CLAIMS].update_one({"_id": claim["_id"]}, {"$set": {"lease_until": None,
                                    "last_error": type(exc).__name__, "last_error_at": _now().isoformat()},
                                    "$inc": {"attempts": 1}})
        return "failed", claim
    await db[CLAIMS].update_one({"_id": claim["_id"]}, {"$set": {"state": "done", "lease_until": None,
                                                                 "amount_cents": amount, "version": terms.get("version"),
                                                                 "terms_ref": terms.get("terms_ref"),
                                                                 "done_at": _now().isoformat()}})
    return "generated", claim


CreateInvoice = Callable[..., Awaitable[None]]


async def materialize(db, today: date, *, create_invoice: CreateInvoice,
                      plan_ids: Optional[Callable[..., Awaitable[List[str]]]] = None,
                      terms_for: Optional[Callable[..., Awaitable[Optional[Dict[str, Any]]]]] = None) -> Dict[str, int]:
    """Bill each agreed plan's current period once. ``create_invoice(terms,
    period_start, amount_cents, invoice_id, reduced, clipped_to)`` inserts the invoice
    with that id; it must be safe to call again for an id that already exists
    (it is only called again after a pass died mid-creation). A plan whose
    invoice cannot be made (an ambiguous payee, say) is recorded on its claim
    and counted as failed; the pass carries on."""
    if not enabled():
        return {"plans": 0, "generated": 0, "skipped": 0, "failed": 0}
    if plan_ids is None or terms_for is None:
        from core import provider_service_plans as sp
        plan_ids, terms_for = plan_ids or sp.billable_plan_ids, terms_for or sp.billing_terms
    await _ensure_index(db)
    ids = await plan_ids(db, today.isoformat())
    counts = {"generated": 0, "skipped": 0, "failed": 0}
    for plan_id in ids:
        try:  # one plan never stops the pass (or the reminders after it)
            outcome, _ = await _bill_plan(db, plan_id, today, terms_for, create_invoice)
        except Exception:  # a plan whose terms cannot be read; nothing was claimed for it
            logger.exception("service-plan invoice: plan %s could not be billed", plan_id)
            outcome = "failed"
        counts[outcome] += 1
    return {"plans": len(ids), **counts}
