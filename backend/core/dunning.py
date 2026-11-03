"""core/dunning.py — the nonpayment dunning engine (G1, staged policy).

Implements the founder's exact staged policy for a EquineSync subscription
that goes delinquent:

    Day 0-30   soft warning only (no access change)
    Day 31-44  explicit suspension warning (still no access change)
    Day 45     suspension-and-$50-fee notice (the reinstatement fee is
               assessed once, as a pending Stripe invoice item; access is
               still not restricted yet)
    Day 60     access restricted and routed to the payment portal
    (any time) full payment of balance + fee restores full access

Horse-owner profiles attached to a restricted account keep their own
horse-data access throughout every stage, including "restricted" — this is
a hard requirement, not a nice-to-have, so the access-block predicate below
is a role-based bypass, not a route-based one: a `horse_owner` never trips
the gate no matter which endpoint they call.

The "day" clock starts the moment a subscription's Stripe status first
becomes ``"past_due"`` (``dunning_started_at``, set once, never rewound) and
stops the moment it returns to ``"active"``/``"trialing"`` (full reset).
Stripe's own webhook cadence does not reliably land on days 0/31/45/60, so
stage advancement is *time*-based, recomputed from ``dunning_started_at``
every time ``sync_dunning_state`` runs — both from a live webhook (which
only ever moves the clock forward when Stripe actually reports something)
and from ``run_dunning_tick`` below, which is what actually walks the
clock forward day by day.

Correction (second slice, after the first shipped): the first slice's
docstring here claimed "this codebase has no cron/worker infrastructure
yet." That was wrong — core/lifespan.py already runs several in-process
``asyncio`` background loops (task materializer, notification/digest
dispatch, and, closest in shape to this one, the subscription-email
dispatcher), each an infinite sleep-loop task started at startup and
disabled via its own ``DISABLE_*`` env var. ``run_dunning_tick`` is the
pure scan-and-advance pass (moved out of
routes/admin_billing_actions.py's ``POST /admin/billing/dunning/tick`` so
both the manual endpoint and the new automatic loop share one
implementation, the same relationship
services/subscription_email_dispatcher.py's ``run_subscription_email_pass``
already has with its own manual endpoint and loop); core/lifespan.py's
``_dunning_loop`` calls it on a timer, gated by ``DISABLE_DUNNING_TICK``.
The manual endpoint remains, for the same on-demand/support reason
``POST /admin/subscriptions/email-pass`` remains next to its own loop.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from core.stripe_client import stripe_client, stripe_key_mode, stripe_live_session_enabled
from core.store_subscriptions import is_store_subscription

logger = logging.getLogger(__name__)

STAGE_NONE = "none"
STAGE_WARNING = "warning"
STAGE_FINAL_NOTICE = "final_notice"
STAGE_SUSPENDED = "suspended"
STAGE_RESTRICTED = "restricted"
# FF-35-R006 (founder, C37, 2 Nov 12:30Z): from this many days past due the barn is read-only (no new
# records or edits; reads and exports stay), replacing the day-60 block entirely. Behind
# FINANCE_FEATURES=nonpayment_read_only; the emails and the reinstatement fee are unchanged.
READ_ONLY_DAYS = 14


def read_only_enabled() -> bool:
    from core.finance_features import NONPAYMENT_READ_ONLY, enabled
    return enabled(NONPAYMENT_READ_ONLY)


# Ordered so callers can compare "how far along" without a lookup table.
_STAGE_ORDER = (STAGE_NONE, STAGE_WARNING, STAGE_FINAL_NOTICE, STAGE_SUSPENDED, STAGE_RESTRICTED)

REINSTATEMENT_FEE_CENTS = 5000
# Ended-owing subscriptions re-checked against Stripe per dunning tick (#960 review).
SETTLE_CHECKS_PER_TICK = 200

_DELINQUENT_STATUSES = {"past_due"}
_RECOVERED_STATUSES = {"active", "trialing"}
_ENDED_STATUSES = {"canceled", "cancelled", "incomplete_expired"}

_LIVE_KEY_MODES = {"restricted_live", "secret_live"}

# Stage transition -> the subscription-email event key to enqueue. Only
# forward transitions (and the reset-to-none "restored" case) ever fire.
_STAGE_EMAIL_KEYS = {
    STAGE_WARNING: "dunning_warning",
    STAGE_FINAL_NOTICE: "dunning_final_notice",
    STAGE_SUSPENDED: "dunning_suspended_fee",
    STAGE_RESTRICTED: "dunning_restricted",
}


def dunning_stage_for_days_past_due(days: Optional[int]) -> str:
    """Pure day-count -> stage mapping. `None` or a negative count is
    "not delinquent" (STAGE_NONE) — callers only pass a real day count once
    a subscription is actually past_due."""
    if days is None or days < 0:
        return STAGE_NONE
    if days < 31:
        return STAGE_WARNING
    if days < 45:
        return STAGE_FINAL_NOTICE
    if days < 60:
        return STAGE_SUSPENDED
    return STAGE_RESTRICTED


def stage_index(stage: str) -> int:
    try:
        return _STAGE_ORDER.index(stage)
    except ValueError:
        return 0


def email_key_for_stage(stage: str) -> Optional[str]:
    return _STAGE_EMAIL_KEYS.get(stage)


def is_dunning_access_blocked(dunning_stage: Optional[str], role: Optional[str]) -> bool:
    """True iff a barn's dunning stage should block this role from the
    ordinary tenant-data surface. Only the "restricted" (day 60+) stage
    blocks anything at all; a `horse_owner` is never blocked, at any
    stage, per the founder's explicit continuity carve-out."""
    if (dunning_stage or STAGE_NONE) != STAGE_RESTRICTED:
        return False
    return (role or "").strip().lower() != "horse_owner"


def is_store_managed(sub: Optional[Dict[str, Any]]) -> bool:
    """FD-2026-09-11-03: a subscription sold through the App Store or Google
    Play is managed by the store that sold it. The store runs its own grace
    period and billing retries and tells us the outcome through the
    RevenueCat webhook (``past_due`` while the store retries, ``canceled`` at
    EXPIRATION). The dunning clock, the reinstatement fee, the Stripe invoice
    item, the access restriction, and the dunning emails never apply to it."""
    return is_store_subscription(sub)


def _require_live_dunning_fee_guard() -> bool:
    """Mirrors routes/admin_billing_actions.py's founder-readiness guard.
    Returns True iff STRIPE_API_KEY is a live, readiness-approved key;
    False for a test/dev/missing key (never gated — provable in test mode
    first). Raises nothing here — callers decide whether to skip the real
    Stripe call on a 503-equivalent condition since this runs from a
    background tick, not a user-facing request."""
    mode = stripe_key_mode(os.environ.get("STRIPE_API_KEY"))
    if mode not in _LIVE_KEY_MODES:
        return False
    return stripe_live_session_enabled("dunning_fee")


async def _assess_reinstatement_fee(db, sub: Dict[str, Any], *, now_iso: str) -> Optional[str]:
    """Create a pending Stripe invoice item for the $50 reinstatement fee
    (added to the customer's next invoice — never an immediate off-cycle
    charge). Returns the Stripe invoice item id, or None if skipped (no
    Stripe customer, or a live key without founder readiness approval)."""
    customer_id = sub.get("stripe_customer_id")
    if not customer_id:
        return None
    is_live = _require_live_dunning_fee_guard()
    live_mode = stripe_key_mode(os.environ.get("STRIPE_API_KEY")) in _LIVE_KEY_MODES
    if live_mode and not is_live:
        # Live key, but STRIPE_LIVE_DUNNING_ENABLED isn't flagged on yet —
        # skip the real charge; the fee still shows locally on the
        # subscription so support/admin can see it's owed.
        return None
    client = stripe_client(os.environ.get("STRIPE_API_KEY"))
    item = client.v1.invoice_items.create(params={
        "customer": customer_id,
        "amount": REINSTATEMENT_FEE_CENTS,
        "currency": sub.get("currency") or "usd",
        "description": "EquineSync reinstatement fee",
    })
    item_obj = item if isinstance(item, dict) else item.to_dict()
    return item_obj.get("id")


async def _still_owed_elsewhere(db, barn_id: Optional[str], subscription_id: str) -> bool:
    """Another subscription for this barn still owes: past due or unpaid, or ended still owing (marked when
    its cancel was processed, ``record_subscription_ended``; cleared when its invoices and fee are settled).
    Full payment of the balance and the fee restores access (module policy; lead ruling 2 Nov): a new
    subscription never buys the barn out of an old debt. A subscription that ended before this code is not a
    debt (forward-only, lead ruling 3 Nov), and only one that holds or held the barn counts: a personal plan
    attached to a facility never restricts it (``dunning_held_barn``)."""
    if not barn_id:
        return False
    return await db.subscriptions.find_one(
        {"barn_id": barn_id, "stripe_subscription_id": {"$ne": subscription_id}, "dunning_held_barn": True,
         "$or": [{"status": {"$in": ["past_due", "unpaid"]}, "dunning_stage": {"$in": list(_STAGE_ORDER[1:])}},
                 {"dunning_ended_owing": True}]},
        {"_id": 0, "stripe_subscription_id": 1}) is not None


async def _points_at(db, barn_id: Optional[str], subscription_ids) -> bool:
    """Whether the barn points at this subscription now. Unlike ``subscription_holds_barn`` it never counts
    the subscription the barn let go last: the cancel and unpaid handlers mirror that before dunning runs, so
    a personal plan that ended last would otherwise look like the barn's own (#960 review)."""
    ids = {i for i in subscription_ids if i}
    if not barn_id or not ids:
        return False
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "subscription_id": 1}) or {}
    return barn.get("subscription_id") in ids


# An invoice in one of these states is still owed (lead ruling 3 Nov): void is support forgiving it.
_OWED_INVOICE_STATUSES = ("open", "uncollectible")
# The fee is settled when the invoice that billed it is paid or void, or its pending item was deleted (how
# support forgives a fee not yet billed).
_FEE_DELETED = "deleted"
_FINAL_INVOICE_STATUSES = {"paid", "void"}
_SETTLED_FEE_STATUSES = {"paid", "void", _FEE_DELETED}


def _as_dict(obj: Any) -> Dict[str, Any]:
    return obj if isinstance(obj, dict) else obj.to_dict()


def _list_invoices(client, subscription_id: str) -> list:
    page = client.v1.invoices.list(params={"subscription": subscription_id, "limit": 100})
    return [_as_dict(invoice) for invoice in page.auto_paging_iter()]


def _fee_invoice_status(client, item_id: str) -> Optional[str]:
    """The status of the invoice that billed the fee's invoice item: None while the item is pending, or
    ``_FEE_DELETED`` when the item was deleted or Stripe has no such item."""
    try:
        item = _as_dict(client.v1.invoice_items.retrieve(item_id))
    except Exception as error:
        if getattr(error, "code", None) == "resource_missing":
            return _FEE_DELETED
        raise
    if item.get("deleted"):
        return _FEE_DELETED
    invoice_id = item.get("invoice")
    invoice_id = invoice_id.get("id") if isinstance(invoice_id, dict) else invoice_id
    if not invoice_id:
        return None
    return (_as_dict(client.v1.invoices.retrieve(invoice_id)).get("status") or "").lower()


async def _debt_settled(db, sub: Dict[str, Any]) -> bool:
    """An ended subscription's debt is settled when Stripe says it has no open or uncollectible invoice and
    its fee is settled (never billed, seen on a paid invoice, or as ``_SETTLED_FEE_STATUSES``). Decided on a
    successful Stripe read only (no invoice.voided webhook is handled, so a void is seen only there; the local
    rows are refreshed from it): when Stripe cannot be read nothing is settled and the next tick asks again."""
    subscription_id = sub["stripe_subscription_id"]
    item_id = None if sub.get("dunning_fee_paid_at") else sub.get("dunning_fee_invoice_item_id")
    try:
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        invoices = await asyncio.to_thread(_list_invoices, client, subscription_id)
        fee_status = await asyncio.to_thread(_fee_invoice_status, client, item_id) if item_id else "paid"
    except Exception as error:
        logger.warning("dunning: Stripe could not be read for subscription %s (%s); its debt is checked again "
                       "on the next tick", subscription_id, type(error).__name__)
        return False
    owed = False
    for invoice in invoices:
        status = (invoice.get("status") or "").lower()
        owed = owed or status in _OWED_INVOICE_STATUSES
        local = await db.subscription_invoices.find_one({"stripe_invoice_id": invoice.get("id")},
                                                        {"_id": 0, "status": 1})
        if local and (status in _FINAL_INVOICE_STATUSES or local.get("status") not in _FINAL_INVOICE_STATUSES):
            # A newer paid or void written by a webhook while Stripe was being read is never undone.
            await db.subscription_invoices.update_one({"stripe_invoice_id": invoice.get("id")},
                                                      {"$set": {"status": status}})
    return not owed and fee_status in _SETTLED_FEE_STATUSES


def _invoice_item_ids(invoice: Dict[str, Any]) -> set:
    """The invoice items billed on an invoice, under either API shape (``line.invoice_item`` before basil,
    ``line.parent.invoice_item_details.invoice_item`` from basil on)."""
    ids = set()
    for line in ((invoice.get("lines") or {}).get("data") or []):
        if not isinstance(line, dict):
            continue
        item = line.get("invoice_item") or (((line.get("parent") or {}).get("invoice_item_details") or {})
                                            .get("invoice_item"))
        if isinstance(item, dict):
            item = item.get("id")
        if item:
            ids.add(item)
    return ids


async def record_subscription_ended(db, subscription_id: str, *, now: Optional[datetime] = None) -> None:
    """The cancel of a subscription that was past due (#960; lead rulings 2 and 3 Nov): cancelling is no way
    out of a debt. Decided on invoice facts, so the order of the webhooks does not matter: if its invoices and
    fee are already settled (an invoice.paid processed first), its dunning ends and its barn is lifted;
    otherwise it is marked ended-owing, and only marked subscriptions count as debts (forward-only: one that
    ended before this code is not). Only a subscription that held the barn can owe for it: a personal plan
    attached to a facility is never marked. Called from the cancel webhook and the operator resync of an
    ended subscription, never the tick."""
    sub = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id}, {"_id": 0})
    if (not sub or is_store_managed(sub) or (sub.get("status") or "").lower() not in _ENDED_STATUSES
            or (sub.get("dunning_stage") or STAGE_NONE) == STAGE_NONE):
        return
    if not (sub.get("dunning_held_barn") or await _points_at(db, sub.get("barn_id"), (sub.get("id"), subscription_id))):
        return
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    if await _debt_settled(db, sub):
        await _settle(db, sub, now_iso)
    elif not sub.get("dunning_ended_owing"):
        await db.subscriptions.update_one({"stripe_subscription_id": subscription_id}, {"$set": {
            "dunning_ended_owing": True, "dunning_ended_owing_at": now_iso, "dunning_held_barn": True,
            "dunning_checked_at": now_iso}})


async def record_invoice_paid(db, invoice: Dict[str, Any], *, subscription_id: Optional[str],
                              now: Optional[datetime] = None) -> None:
    """invoice.paid re-checks a subscription that ended still owing (#960). Stripe keeps a cancelled
    subscription's open invoices payable (their automatic collection pauses). The reinstatement fee is a
    pending invoice item on the customer, billed on their next invoice (usually a new subscription's first):
    seeing it on a paid invoice records the fee as paid. Neither event settles anything by itself: the debt
    is settled when the ended subscription has no open or uncollectible invoice and its fee is settled
    (``_debt_settled``), so a payment made before the cancel, a replay, a resync or a $0 invoice cannot lift a
    barn that still owes."""
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    check = set()
    items = _invoice_item_ids(invoice)
    if items:
        for row in await db.subscriptions.find({"dunning_fee_invoice_item_id": {"$in": sorted(items)}},
                                               {"_id": 0, "stripe_subscription_id": 1}).to_list(20):
            await db.subscriptions.update_one({"stripe_subscription_id": row["stripe_subscription_id"]},
                                              {"$set": {"dunning_fee_paid_at": now_iso}})
            check.add(row["stripe_subscription_id"])
    if subscription_id:
        check.add(subscription_id)
    for ended in sorted(check):
        await settle_if_paid(db, ended, now=now)


async def settle_if_paid(db, subscription_id: str, *, now: Optional[datetime] = None) -> bool:
    """Ends the dunning of a subscription marked ended-owing once its debt is settled, and lifts its barn
    when nothing else is owed. Also run by the tick, so a void (no webhook for it) is seen within the hour."""
    sub = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id, "dunning_ended_owing": True},
                                          {"_id": 0})
    if not sub:
        return False
    settled = await _debt_settled(db, sub)
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    await db.subscriptions.update_one({"stripe_subscription_id": subscription_id},
                                      {"$set": {"dunning_checked_at": now_iso}})
    if settled:
        await _settle(db, sub, now_iso)
    return settled


async def _settle(db, sub: Dict[str, Any], now_iso: str) -> None:
    subscription_id = sub["stripe_subscription_id"]
    await db.subscriptions.update_one({"stripe_subscription_id": subscription_id}, {"$set": {
        "dunning_stage": STAGE_NONE, "dunning_started_at": None, "dunning_read_only": False,
        "dunning_restored_at": now_iso, "dunning_ended_owing": False, "dunning_settled_at": now_iso}})
    await _relift_barn(db, sub.get("barn_id"), settled=sub, settled_id=subscription_id)


async def _relift_barn(db, barn_id: Optional[str], *, settled: Dict[str, Any], settled_id: str) -> None:
    """After a debt is settled, if nothing else is owed: lift the barn when the subscription it points at
    now is active (a re-subscribe; checked here, whatever order the webhooks arrived in), or when no live
    subscription holds it (no pointer, or a pointer to one that ended), whichever subscription it let go
    last. When the subscription it points at is itself past due, the barn shows that one's own stage again."""
    if not barn_id:
        return
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "subscription_id": 1}) or {}
    pointer = barn.get("subscription_id")
    holder = pointer and await db.subscriptions.find_one({"stripe_subscription_id": pointer, "barn_id": barn_id},
                                                         {"_id": 0})
    holder_status = ((holder or {}).get("status") or "").lower()
    if holder and holder_status in _RECOVERED_STATUSES:
        owner, owner_id = holder, pointer
    elif holder and holder_status in _DELINQUENT_STATUSES:
        if not await _still_owed_elsewhere(db, barn_id, pointer):
            stage = holder.get("dunning_stage") or STAGE_NONE
            await db.barns.update_one({"id": barn_id}, {"$set": {
                "dunning_restricted": stage == STAGE_RESTRICTED, "dunning_stage": stage,
                "dunning_read_only": bool(holder.get("dunning_read_only"))}})
        return
    else:
        # No live holder (#960 review): e.g. a re-subscribe that has since ended too. Nothing else re-checks
        # this barn, so the settle lifts it once nothing else is owed.
        if await _still_owed_elsewhere(db, barn_id, settled_id):
            return
        lifted = await db.barns.update_one(
            {"id": barn_id, "$or": [{"dunning_read_only": True}, {"dunning_restricted": True},
                                    {"dunning_stage": {"$in": list(_STAGE_ORDER[1:])}}]},
            {"$set": {"dunning_read_only": False, "dunning_restricted": False, "dunning_stage": STAGE_NONE}})
        if lifted.matched_count == 1:
            await db.subscriptions.update_one({"stripe_subscription_id": settled_id},
                                              {"$addToSet": {"pending_emails": "dunning_restored"}})
        return
    if await _still_owed_elsewhere(db, barn_id, owner_id):
        return
    if await _lift_read_only(db, owner, owner_id, barn_id, paid=True):
        await db.subscriptions.update_one({"stripe_subscription_id": owner_id},
                                          {"$addToSet": {"pending_emails": "dunning_restored"}})


async def _barn_now_paid(db, barn_id: Optional[str], sub: Dict[str, Any], subscription_id: str) -> bool:
    """Whether a subscription that just paid in full may clear the barn: it holds the barn, or the barn has
    moved to another subscription of its own that is active, and in either case nothing else is still owed."""
    from core.billing_workspace import subscription_holds_barn
    if not barn_id:
        return False
    if await subscription_holds_barn(db, barn_id, (sub.get("id"), subscription_id)):
        return not await _still_owed_elsewhere(db, barn_id, subscription_id)
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "subscription_id": 1}) or {}
    pointer = barn.get("subscription_id")
    holder = pointer and await db.subscriptions.find_one({"stripe_subscription_id": pointer, "barn_id": barn_id},
                                                         {"_id": 0, "status": 1})
    return bool(holder and holder.get("status") in _RECOVERED_STATUSES
                and not await _still_owed_elsewhere(db, barn_id, pointer))


async def _lift_read_only(db, sub: Dict[str, Any], subscription_id: str, barn_id: Optional[str], *,
                          paid: bool = False) -> bool:
    """FF-35-R006: clear read-only when the subscription that set it ended, or a new active one holds the
    barn. ``dunning_read_only`` is read only while the switch is on, so it is cleared whatever the switch;
    ``dunning_restricted`` is lifted here only while read-only replaces the day-60 block (with the switch
    off it keeps its existing behaviour). The barn's stage goes back to none with them, so the past-due
    banner does not outlive the subscription, except on a barn whose day-60 restriction stays (switch
    off), where the banner still explains the block. ``paid`` (an active or trialing subscription now holds
    the barn, a re-subscribe, with nothing still owed on another) lifts everything whatever the switch, so a
    barn restricted at day 60 that re-subscribed is no longer left blocked. Writes nothing for a barn with
    nothing to lift; returns whether the barn had anything lifted."""
    from core.billing_workspace import subscription_holds_barn
    if sub.get("dunning_read_only"):
        await db.subscriptions.update_one({"stripe_subscription_id": subscription_id},
                                          {"$set": {"dunning_read_only": False}})
    if barn_id and await subscription_holds_barn(db, barn_id, (sub.get("id"), subscription_id)):
        past_due = {"dunning_stage": {"$in": list(_STAGE_ORDER[1:])}}
        if paid or read_only_enabled():
            scope = {"$or": [{"dunning_read_only": True}, {"dunning_restricted": True}, past_due]}
            fields = {"dunning_read_only": False, "dunning_restricted": False, "dunning_stage": STAGE_NONE}
        else:
            scope = {"dunning_restricted": {"$ne": True}, "$or": [{"dunning_read_only": True}, past_due]}
            fields = {"dunning_read_only": False, "dunning_stage": STAGE_NONE}
        lifted = (await db.barns.update_one({"id": barn_id, **scope}, {"$set": fields})).matched_count == 1
        if not read_only_enabled():
            # A barn whose restriction stays still has a read-only flag left from while the switch was on
            # cleared (the gate ignores it while off; this keeps it from returning when switched on).
            await db.barns.update_one({"id": barn_id, "dunning_restricted": True, "dunning_read_only": True},
                                      {"$set": {"dunning_read_only": False}})
        return lifted
    return False


async def sync_dunning_state(
    db, *, subscription_id: str, status: str, now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Recompute and, if changed, apply the dunning stage for one
    subscription. Safe to call from a webhook handler (status just
    changed) or from a time-based tick (status unchanged, only time
    passed) — either way it's idempotent: calling it twice with nothing
    new to do is a no-op.

    Returns a small summary dict for logging/tests:
    ``{"changed": bool, "old_stage": str, "new_stage": str}``.
    """
    now = now or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    status = (status or "").strip().lower()

    sub = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id}, {"_id": 0})
    if not sub:
        # Store rows have no Stripe id; they are addressed by their own id.
        sub = await db.subscriptions.find_one({"id": subscription_id}, {"_id": 0})
    if not sub:
        return {"changed": False, "old_stage": STAGE_NONE, "new_stage": STAGE_NONE}
    if is_store_managed(sub):
        # Store-managed (FD-2026-09-11-03): nothing is written, no fee, no
        # email, no barn stamp. Access follows the store's own grace period
        # through the subscription status the webhook keeps current.
        return {"changed": False, "old_stage": STAGE_NONE, "new_stage": STAGE_NONE, "store_managed": True}
    old_stage = sub.get("dunning_stage") or STAGE_NONE
    barn_id = sub.get("barn_id")
    from core.billing_workspace import subscription_holds_barn
    if (status in _DELINQUENT_STATUSES or status == "unpaid") and barn_id and not sub.get("dunning_held_barn") \
            and await _points_at(db, barn_id, (sub.get("id"), subscription_id)):
        # Only a subscription that holds or held the barn owes for it; a personal plan attached to a facility
        # never does (#960 review). Recorded here once, so a row already past due when this shipped has it
        # after the next tick.
        await db.subscriptions.update_one({"stripe_subscription_id": subscription_id},
                                          {"$set": {"dunning_held_barn": True}})
        sub["dunning_held_barn"] = True
    # Cancelling does not stop the clock (#960 review): an ended-owing debt keeps advancing on its original
    # dunning_started_at, through the fee and the day-60 restriction, until it is settled.
    ended_owing = status in _ENDED_STATUSES and bool(sub.get("dunning_ended_owing"))

    if status in _RECOVERED_STATUSES:
        if old_stage == STAGE_NONE:
            # A new subscription for the barn (a re-subscribe): nothing the old one left carries over, unless
            # the old one is still owed (it is then lifted when that is paid, below).
            if await _still_owed_elsewhere(db, barn_id, subscription_id):
                return {"changed": False, "old_stage": old_stage, "new_stage": STAGE_NONE}
            if await _lift_read_only(db, sub, subscription_id, barn_id, paid=True):
                await db.subscriptions.update_one({"stripe_subscription_id": subscription_id},
                                                  {"$addToSet": {"pending_emails": "dunning_restored"}})
            return {"changed": False, "old_stage": old_stage, "new_stage": STAGE_NONE}
        await db.subscriptions.update_one(
            {"stripe_subscription_id": subscription_id},
            {"$set": {
                "dunning_stage": STAGE_NONE,
                "dunning_started_at": None,
                "dunning_last_transition_at": now_iso,
                "dunning_restored_at": now_iso,
                "dunning_read_only": False,
            }},
        )
        if await _barn_now_paid(db, barn_id, sub, subscription_id):
            # Only the barn's own subscription lifts its restriction, or this one paying off what was still
            # owed after the barn moved to another of its own subscriptions.
            await db.barns.update_one(
                {"id": barn_id},
                {"$set": {"dunning_restricted": False, "dunning_read_only": False, "dunning_stage": STAGE_NONE}},
            )
            # "You're all set" only when the barn was cleared: not while an old debt keeps it restricted.
            await db.subscriptions.update_one(
                {"stripe_subscription_id": subscription_id},
                {"$addToSet": {"pending_emails": "dunning_restored"}},
            )
        return {"changed": True, "old_stage": old_stage, "new_stage": STAGE_NONE}

    if status not in _DELINQUENT_STATUSES and not ended_owing:
        # Any other status (canceled, unpaid, incomplete_expired, ...) is
        # someone else's transition to own (cancellation flows already
        # handle it) — dunning neither starts nor advances here.
        # A subscription that ends while past due still owes (lead ruling, 2 Nov: cancelling is no way out
        # of a debt), so its barn stays as it is; the cancel webhook decides on invoice facts
        # (record_subscription_ended) and invoice.paid re-checks (record_invoice_paid).
        return {"changed": False, "old_stage": old_stage, "new_stage": old_stage}

    dunning_started_at = sub.get("dunning_started_at")
    set_doc: Dict[str, Any] = {}
    if not dunning_started_at:
        dunning_started_at = now_iso
        set_doc["dunning_started_at"] = dunning_started_at

    try:
        started_dt = datetime.fromisoformat(str(dunning_started_at).replace("Z", "+00:00"))
    except Exception:
        started_dt = now
    days_past_due = max(0, (now - started_dt).days)
    new_stage = dunning_stage_for_days_past_due(days_past_due)
    switched_on = read_only_enabled()
    read_only = switched_on and days_past_due >= READ_ONLY_DAYS
    if bool(sub.get("dunning_read_only")) != read_only:
        # Day 14 falls inside the warning stage, so read-only is tracked on its own.
        set_doc["dunning_read_only"] = read_only

    if new_stage == old_stage and not set_doc:
        return {"changed": False, "old_stage": old_stage, "new_stage": new_stage}
    if stage_index(new_stage) < stage_index(old_stage):
        # Never rewind a stage from a stray/duplicate webhook — only the
        # tick and the explicit recovery path above move things backward.
        new_stage = old_stage

    set_doc["dunning_stage"] = new_stage
    set_doc["dunning_last_transition_at"] = now_iso

    if new_stage == STAGE_SUSPENDED and old_stage != STAGE_SUSPENDED and not sub.get("dunning_fee_cents"):
        fee_item_id = await _assess_reinstatement_fee(db, sub, now_iso=now_iso)
        set_doc["dunning_fee_cents"] = REINSTATEMENT_FEE_CENTS
        if fee_item_id:
            set_doc["dunning_fee_invoice_item_id"] = fee_item_id

    written = await db.subscriptions.update_one(
        {"stripe_subscription_id": subscription_id, **({"dunning_ended_owing": True} if ended_owing else {})},
        {"$set": set_doc})
    if ended_owing and written.matched_count != 1:
        # Settled while this tick was running: nothing to advance, and the barn is not stamped again.
        return {"changed": False, "old_stage": old_stage, "new_stage": STAGE_NONE}

    holds = bool(barn_id) and await subscription_holds_barn(db, barn_id, (sub.get("id"), subscription_id))
    if holds or (ended_owing and barn_id and sub.get("dunning_held_barn")):
        # Only the subscription the barn points at mirrors its stage there, or an ended-owing one that held
        # it (a newer subscription's clock started later, so its stage is never ahead of this debt's):
        # a personal plan attached to a facility never restricts the facility.
        # Mirrors the stage onto the barn doc itself (not just the
        # subscription) so /auth/me can attach it to every request without
        # a second collection join -- same reasoning as core/tenancy.py's
        # `facility_status_for` reading `barns.status` directly.
        stamp = {
            # Written as before whatever the switch: with read-only on, the gate treats a restricted
            # barn as read-only, never blocked (C37), and switching it off restores the day-60 block
            # at once, with no tick needed.
            "dunning_restricted": new_stage == STAGE_RESTRICTED,
            "dunning_stage": new_stage,
            **({"dunning_read_only": read_only} if switched_on else {}),
        }
        if await _still_owed_elsewhere(db, barn_id, subscription_id):
            # An old debt on another subscription keeps what it set (#960 review): this one only adds to it.
            barn = await db.barns.find_one({"id": barn_id}, {"_id": 0}) or {}
            current = barn.get("dunning_stage") or STAGE_NONE
            if stage_index(current) > stage_index(new_stage):
                stamp["dunning_stage"] = current
            stamp["dunning_restricted"] = stamp["dunning_restricted"] or bool(barn.get("dunning_restricted"))
            if switched_on:
                stamp["dunning_read_only"] = read_only or bool(barn.get("dunning_read_only"))
        await db.barns.update_one({"id": barn_id}, {"$set": stamp})

    if new_stage != old_stage:
        email_key = email_key_for_stage(new_stage)
        if email_key:
            await db.subscriptions.update_one(
                {"stripe_subscription_id": subscription_id},
                {"$addToSet": {"pending_emails": email_key}},
            )

    return {"changed": new_stage != old_stage or bool(set_doc), "old_stage": old_stage, "new_stage": new_stage}


async def run_dunning_tick(db) -> Dict[str, Any]:
    """Scan every subscription that's currently past_due or mid-dunning and
    walk each one's stage forward by calling `sync_dunning_state`. This is
    the one pass both `POST /admin/billing/dunning/tick`
    (routes/admin_billing_actions.py, on-demand) and core/lifespan.py's
    `_dunning_loop` (automatic, timer-driven) call — moved here from the
    endpoint so neither copy can drift from the other, the same
    relationship services/subscription_email_dispatcher.py's
    `run_subscription_email_pass` has with its own endpoint and loop.

    Returns `{"stats": {"scanned": int, "advanced": int}, "transitions": [...],
    "store_managed_skipped": int}`. Store-managed rows (FD-2026-09-11-03) are
    counted in ``store_managed_skipped`` and never synced: a store
    subscription that is ``past_due`` is inside the store's grace period and
    the store, not this clock, decides when it expires.
    """
    cursor = db.subscriptions.find(
        {"$or": [{"status": "past_due"}, {"dunning_stage": {"$exists": True, "$ne": STAGE_NONE}}]},
        {"_id": 0, "id": 1, "stripe_subscription_id": 1, "status": 1, "billing_provider": 1, "store": 1},
    )
    subs = await cursor.to_list(length=10_000)
    stats = {"scanned": 0, "advanced": 0}
    transitions = []
    store_managed_skipped = 0
    for sub in subs:
        if is_store_managed(sub):
            store_managed_skipped += 1
            continue
        sub_id = sub.get("stripe_subscription_id")
        if not sub_id:
            continue
        stats["scanned"] += 1
        result = await sync_dunning_state(db, subscription_id=sub_id, status=sub.get("status") or "past_due")
        if result["changed"]:
            stats["advanced"] += 1
            transitions.append({"subscription_id": sub_id, **result})
    # Ended-owing subscriptions are re-checked against Stripe each pass, so a voided invoice (no webhook for
    # it) settles the debt within the hour: the least recently checked first, a bounded number per pass.
    rows = await db.subscriptions.find({"dunning_ended_owing": True}, {"_id": 0, "stripe_subscription_id": 1}) \
        .sort("dunning_checked_at", 1).to_list(length=SETTLE_CHECKS_PER_TICK)
    for row in rows:
        if row.get("stripe_subscription_id"):
            await settle_if_paid(db, row["stripe_subscription_id"])
    return {"stats": stats, "transitions": transitions, "store_managed_skipped": store_managed_skipped}


async def dunning_status_for(db, user: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Return `{"stage": <STAGE_*>, "restricted": bool}` for the caller's
    barn, read straight off the barn doc (stamped by `sync_dunning_state`
    above) -- no subscription join needed. Used by `/api/auth/me` so the
    frontend can render a staged dunning banner without exposing Stripe
    IDs or subscription internals, the same pattern
    core/tenancy.py's `facility_status_for` already established for
    facility-disabled banners. A missing barn or barn doc resolves to
    "none"/not-restricted (legacy-safe)."""
    if not user:
        return {"stage": STAGE_NONE, "restricted": False}
    from core.tenancy import resolve_barn_id  # local import: avoids a core/core circular import

    barn_id = user.get("barn_id") or resolve_barn_id(user)
    if not barn_id:
        return {"stage": STAGE_NONE, "restricted": False}
    barn = await db.barns.find_one(
        {"id": barn_id}, {"_id": 0, "dunning_stage": 1, "dunning_restricted": 1, "dunning_read_only": 1},
    )
    if not barn:
        return {"stage": STAGE_NONE, "restricted": False}
    return {
        "stage": barn.get("dunning_stage") or STAGE_NONE,
        "restricted": bool(barn.get("dunning_restricted")),
        # Only with FF-35-R006 on, so the shape /auth/me returns is unchanged while it is dormant. A barn
        # restricted before the switch went on is read-only too (the gate treats it so).
        **({"read_only": bool(barn.get("dunning_read_only") or barn.get("dunning_restricted"))}
           if read_only_enabled() else {}),
    }
