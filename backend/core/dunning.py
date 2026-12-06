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

A fee paid on a fee-only Checkout and later refunded or charged back does not
reopen the debt: nothing re-restricts the barn, and the ledger records the
reversal without it counting against continuous membership (#960, lead rulings;
the founder may change it). A fee paid on any invoice it shares with the plan (a
plan Checkout, or a pending item billed on a renewal) shares that charge too.
Reversing it doesn't reopen the debt either, but it can't be told from the
plan's own, so it counts as a disruption, even a refund of only the fee. A
chargeback there really is a membership reversal.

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
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from uuid import uuid4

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
FEE_DESCRIPTION = "EquineSync reinstatement fee"
# The fee line's product carries this metadata; settlement finds the line by it, never by its description.
FEE_PRODUCT_METADATA = {"equinesync_fee": "reinstatement_fee"}
# A Checkout carrying the fee expires after this long unpaid (Stripe's minimum is 30 minutes).
FEE_CHECKOUT_EXPIRES_AFTER = timedelta(hours=1)
# What reading a barn's debt may ask of Stripe in one request, so a slow Stripe can't hang the billing page of the
# barn that most needs it. Past either limit the amounts and links on record stand.
DEBT_STRIPE_READS = 5
DEBT_STRIPE_TIMEOUT_SECONDS = 4.0
# A claim on the fee with no session attached after this long was abandoned (#960 review): recovered.
FEE_CLAIM_ABANDONED_AFTER = timedelta(minutes=15)
# Ended-owing subscriptions re-checked against Stripe per dunning tick (#960 review).
SETTLE_CHECKS_PER_TICK = 200

_DELINQUENT_STATUSES = {"past_due"}
_RECOVERED_STATUSES = {"active", "trialing"}
_LIVE_PLAN_STATUSES = _RECOVERED_STATUSES | _DELINQUENT_STATUSES | {"unpaid"}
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


# How long a fee reservation (``dunning_fee_assessing``) is another sync's. Past it, the process that took it is
# taken to have died, and the next sync takes it over. Far longer than any Stripe call may run.
FEE_ASSESSING_STALE = timedelta(minutes=10)
FEE_ITEM_FOR = "dunning_fee_assessed_for"     # invoice item metadata: the subscription the fee is for
FEE_ITEM_DEBT = "dunning_fee_debt"            # ... and the debt (its ``dunning_started_at``)


FEE_EMAIL = "dunning_suspended_fee"   # says a fee was added: queued with the fee, never by the stage alone

# FF-44-AC001: the final notice's durable intent, one per delinquency period. The write that first moves a plan into
# final notice records it (``_FINAL_NOTICE_PERIOD`` = that period's exact ``dunning_started_at``, state pending); the
# notice key and the "queued for the dispatcher" marker are then written by ONE conditional update
# (``_hand_off_final_notice``), and a later pass at the same stage recovers an intent still pending. The dispatcher
# removes a key once it has handled it, so an empty queue cannot tell "never queued" from "already handled": the
# marker can. A row that reached final notice before this has no intent and is left on its current path.
FINAL_NOTICE_PERIOD = "dunning_final_notice_period"
FINAL_NOTICE_STATE = "dunning_final_notice_state"
FINAL_NOTICE_STATE_AT = "dunning_final_notice_state_at"
FINAL_NOTICE_HELD_REASON = "dunning_final_notice_held_reason"
NOTICE_PENDING = "pending"    # recorded with the stage; the notice is not yet on the queue
NOTICE_QUEUED = "queued"      # the key went onto the queue in the same write as this marker
NOTICE_HELD = "held"          # the queue already held a final-notice key this intent did not write: left for review
# FF-44-AC001 (independent Finance HOLD, 5 Dec 2026): the barn a final-notice stamp is about to be written on, and the
# period it is for (``{"barn_id", "period", "at", "token", "fence"}``), recorded on the subscription BEFORE the stamp,
# by a write fenced on the pending intent and the billing account as read. It is cleared by the handoff write itself,
# by its own pass once a read after the stamp shows the notice still pending (a payment after that read lifts the barn
# after the stamp), or once the barn was put right after the subscription moved on (paid, settled, a newer period, a
# later stage, or its restriction moved to another barn): a stamp that outlasts its subscription's change therefore
# always leaves a record the tick finds again (``correct_final_notice_mirrors``), even for a paid plan that no scan of
# past-due plans selects.
#
# The mark is exclusive (the lead's round, 5 Dec 2026, on both HOLDs of 8d2a24a2): it is written only where none is
# stored, and of the passes only its own (by its ``token``) clears it, so no other worker's handoff retires the record
# of a stamp still on its way. A mark younger than ``FINAL_NOTICE_MIRROR_LEASE`` is its pass's own; another pass yields
# to it. An older one is taken over: its writer is first revoked AT THE BARN, by a new ``FINAL_NOTICE_FENCE`` there, and
# every stamp made under a mark is a compare-and-set on the fence its mark recorded, so a writer paused past its lease
# can never land its stamp afterwards. The barn is then put right from the subscription as stored, and the mark is
# cleared only by a write fenced on that same source state: a payment or newer period that wins meanwhile makes the
# correction run again. Every corrector (a pass's own correction too) installs its own fence before it reads, and each
# of its barn writes requires it, so once a newer corrector's fence is in place no write of an older one lands (the
# lead's round of 1c5a7061).
#
# A corrector first CLAIMS the mark (``FINAL_NOTICE_CLAIM``, by a compare-and-set on the mark and the claim as read),
# and only then installs its fence and reads (the lead's round of a2ab22e1). Only the claim's holder retires the mark,
# and a pass clears its own mark (its handoff, or "waiting") only while no corrector has claimed it. So a claimed mark
# goes only when its newest corrector found the row it decided from unchanged after its last write: an older
# corrector's retire, or a revoked pass's clear, can no longer remove it while a newer corrector's write from a stale
# read is still on its way. A claim never blocks a takeover: a claimant that stops leaves its mark, which the next tick
# takes over (with a new claim) once the mark's own lease has run out.
FINAL_NOTICE_MIRROR = "dunning_final_notice_mirror"
FINAL_NOTICE_CLAIM = "dunning_final_notice_claim"   # on the subscription: the token of the newest corrector of its mark
FINAL_NOTICE_MIRROR_LEASE = FEE_ASSESSING_STALE
FINAL_NOTICE_FENCE = "dunning_final_notice_fence"   # on the barn: replaced to revoke its final-notice writers
FEE_ALERT_AFTER = 2   # failed assessments of one fee before support is told (routes/admin_portal/alerts.py)
# FOUNDER ITEM 21w (open, 13 Nov 2026). True: each debt owes its own fee, so a subscription that recovered and goes
# past due again is charged again when that second debt reaches suspended. False: one fee in a subscription's life,
# which is what the code did before this, by accident (recovery never cleared the fee fields; nobody decided it).
# The fee's fields on a row carry the debt they belong to (``FEE_DEBT_FIELD``); this constant is the whole choice.
FEE_FOR_EACH_DEBT = True
FEE_DEBT_FIELD = "dunning_fee_debt_started_at"   # the ``dunning_started_at`` of the debt the fee fields are for


def _fee_on_record(sub: Dict[str, Any], debt: str) -> bool:
    """Whether a fee is already recorded, or marked paid, for this debt. With ``FEE_FOR_EACH_DEBT`` a fee left on the
    row by an earlier debt of the same subscription is not this debt's; without it, any fee counts for every debt."""
    if not (sub.get("dunning_fee_cents") or sub.get("dunning_fee_paid_at")):
        return False
    return not FEE_FOR_EACH_DEBT or sub.get(FEE_DEBT_FIELD) == debt


def _fee_to_assess(sub: Dict[str, Any], old_stage: str, new_stage: str, debt: str) -> bool:
    """Whether this sync is to assess the fee: no fee is recorded and none paid, and either this sync takes the debt
    to suspended or later (a jump straight to restricted included), or a reservation for this debt already stands
    (an assessment that failed, or a process that died: #960 finding 5, finished by a later sync).

    FORWARD-ONLY (lead, 13 Nov 2026). A debt already at suspended or later with no fee and no reservation when this
    code first runs is left as it is, by any number of ticks: it got there under code that charged the fee on the
    move to suspended only, and a deploy must never be the thing that bills someone $50 for something that happened
    before it. That would be the founder's decision, not a side effect. It matches the 3 Nov ruling that a
    subscription which ended before this code is not a debt. A fee recorded before the fields carried their debt
    is on a row that is already at suspended or later, which never crosses again, so it is never charged twice."""
    if _fee_on_record(sub, debt):
        return False
    held = sub.get("dunning_fee_assessing")
    if isinstance(held, dict) and held.get("debt") == debt:
        return True
    return stage_index(old_stage) < stage_index(STAGE_SUSPENDED) <= stage_index(new_stage)


def _reservation_is_live(held: Any, now: datetime) -> bool:
    """Whether a reservation is still its taker's: younger than ``FEE_ASSESSING_STALE``. An unreadable one is not."""
    if not isinstance(held, dict):
        return False
    try:
        return now - datetime.fromisoformat(str(held.get("at")).replace("Z", "+00:00")) < FEE_ASSESSING_STALE
    except Exception:
        return False


def _fee_reservation(sub: Dict[str, Any], debt: str, now: datetime) -> Optional[Dict[str, Any]]:
    """The reservation this sync may write, or None while another sync's stands.

    A reservation older than ``FEE_ASSESSING_STALE`` (which any left by an earlier debt of this subscription is, a
    debt being 30 days old before a fee is due) or unreadable is taken over: the write that takes it is a
    compare-and-set on the reservation as read, so two syncs cannot both take it."""
    if _reservation_is_live(sub.get("dunning_fee_assessing"), now):
        return None
    return {"token": uuid4().hex, "at": now.isoformat(), "debt": debt}


def _count(value: Any) -> int:
    """A stored counter as a number; anything else counts as none, so a bad value cannot fail every tick."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _fee_item_for(client, customer_id: str, currency: str, metadata: Dict[str, str]) -> Optional[str]:
    """The invoice item that is this debt's fee: the one already made for it if there is one, whether still pending
    or already drawn onto an invoice (as ``_claim_item_for`` reads), otherwise a new one.

    A retry within Stripe's idempotency window is answered with the first item by the key; a later one finds it by
    its metadata. Both name the subscription and the debt, so a later debt of the same subscription gets its own."""
    page = client.v1.invoice_items.list(params={"customer": customer_id, "limit": 100})
    for item in page.auto_paging_iter():
        item = _as_dict(item)
        held = item.get("metadata") or {}
        if all(held.get(key) == value for key, value in metadata.items()):
            return item.get("id")
    item = client.v1.invoice_items.create(
        params={"customer": customer_id, "amount": REINSTATEMENT_FEE_CENTS, "currency": currency,
                "description": "EquineSync reinstatement fee", "metadata": dict(metadata)},
        options={"idempotency_key": f"dunning-fee:{metadata[FEE_ITEM_FOR]}:{metadata[FEE_ITEM_DEBT]}"})
    return _as_dict(item).get("id")


async def _assess_reinstatement_fee(db, sub: Dict[str, Any], *, now_iso: str, debt: Optional[str] = None) -> Optional[str]:
    """The pending Stripe invoice item for the $50 reinstatement fee (added to the customer's next invoice, never
    an immediate off-cycle charge). Returns the Stripe invoice item id, or None if skipped (no Stripe customer, or
    a live key without founder readiness approval).

    Safe to repeat (#960 finding 5): see ``_fee_item_for``. ``debt`` is the debt's ``dunning_started_at``."""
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
    metadata = {FEE_ITEM_FOR: str(sub.get("stripe_subscription_id")),
                FEE_ITEM_DEBT: str(debt or sub.get("dunning_started_at") or now_iso)}
    return await asyncio.to_thread(_fee_item_for, client, customer_id, sub.get("currency") or "usd", metadata)


def _fee_email_due(fee_item_id: Optional[str], stage: str) -> bool:
    """Whether ``FEE_EMAIL`` goes with a fee just recorded. Its sentences must be true when it is sent (lead, 13 Nov
    2026):
    - "has been added to your next invoice": only when a Stripe item was made. With no Stripe customer, or a live
      key without the founder's dunning flag, the fee is recorded on the row and nothing is billed, so nothing is
      said (a day-30 notice that does not mention a fee is a follow-up);
    - "your access isn't fully restricted yet": only at suspended. A debt taken straight to restricted is sent the
      restricted email alone, which names the fee and its amount."""
    return bool(fee_item_id) and stage == STAGE_SUSPENDED


async def _record_reserved_fee(db, sub: Dict[str, Any], reservation: Dict[str, Any], *, now_iso: str,
                               stage: str) -> bool:
    """Assess the fee this sync reserved and record it, clearing the reservation in the same write. True when the
    fee is now recorded by this call.

    A failure is not raised: the tick walks every subscription in one pass, and a fee that cannot be assessed (which
    is tried again on every pass) must not stop the others. The reservation is left standing, so the debt is not
    settled meanwhile, and the first sync after ``FEE_ASSESSING_STALE`` takes it over and tries again. It is an
    error each time; from the second failure the row carries ``dunning_fee_assess_failed_at``, which the admin
    alerts list as ``reinstatement_fee_not_assessed`` (a fee that can never be assessed holds the debt unsettled
    until support marks the fee paid, and someone must be told).

    The fee's email (``FEE_EMAIL``) is queued in the write that records the fee, when it is due
    (``_fee_email_due``): a customer is never charged a fee they were not told about, and never told about one that
    was not charged (lead, 13 Nov 2026)."""
    subscription_id = sub["stripe_subscription_id"]
    try:
        fee_item_id = await _assess_reinstatement_fee(db, sub, now_iso=now_iso, debt=reservation["debt"])
    except Exception:
        failures = _count(sub.get("dunning_fee_assess_failures")) + 1
        logger.error("dunning: the reinstatement fee of subscription %s (barn %s) could not be assessed (failure "
                     "%d); the debt is not settled until it is, and a sync more than %d minutes from now tries again",
                     subscription_id, sub.get("barn_id"), failures, FEE_ASSESSING_STALE.total_seconds() // 60,
                     exc_info=True)
        stamp: Dict[str, Any] = {"dunning_fee_assess_failures": failures}
        if failures >= FEE_ALERT_AFTER and not sub.get("dunning_fee_assess_failed_at"):
            stamp["dunning_fee_assess_failed_at"] = datetime.now(timezone.utc).isoformat()
        try:
            await db.subscriptions.update_one(
                {"stripe_subscription_id": subscription_id, "dunning_fee_assessing": reservation}, {"$set": stamp})
        except Exception:
            logger.error("dunning: the failed fee assessment of subscription %s could not be recorded",
                         subscription_id, exc_info=True)
        return False
    recorded = await db.subscriptions.update_one(
        # On its own reservation, and never over a fee another writer recorded, or support marked paid, meanwhile.
        {"stripe_subscription_id": subscription_id, "dunning_fee_assessing": reservation,
         "dunning_fee_cents": {"$in": [None, 0]}, "dunning_fee_paid_at": {"$in": [None]}},
        {"$set": {"dunning_fee_cents": REINSTATEMENT_FEE_CENTS, "dunning_fee_assessing": None,
                  FEE_DEBT_FIELD: reservation["debt"],
                  "dunning_fee_assess_failures": 0, "dunning_fee_assess_failed_at": None,
                  **({"dunning_fee_invoice_item_id": fee_item_id} if fee_item_id else {})},
         **({"$addToSet": {"pending_emails": FEE_EMAIL}} if _fee_email_due(fee_item_id, stage) else {})})
    if recorded.matched_count != 1:
        await _drop_unrecorded_fee_item(db, sub, fee_item_id, reservation["debt"])
        return False
    return True


async def _drop_unrecorded_fee_item(db, sub: Dict[str, Any], fee_item_id: Optional[str], debt: str) -> None:
    """The fee write did not land. If the row now shows this debt needs no item from here (support marked the fee
    paid in that moment, or code from before the reservation recorded an item of its own mid-deploy), the item this
    sync obtained is deleted in Stripe: left pending, it would be billed on the customer's next invoice with no
    record and no email (second independent review, 13 Nov 2026).

    Not when the reservation was merely taken over: the sync that holds it finds this same item by its metadata and
    records it. Then the row either names this item already or names none yet, and nothing is deleted.

    This is the one call here that removes something in Stripe, so the id is not trusted on its own: the item is
    read back, and it is deleted only if it carries THIS debt's own metadata (the subscription and the debt). Any
    other item on that customer, whatever it is, is left alone and reported."""
    subscription_id = sub["stripe_subscription_id"]
    row = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id}, {"_id": 0}) or {}
    named = row.get("dunning_fee_invoice_item_id")
    surplus = bool(fee_item_id) and named != fee_item_id and bool(row.get("dunning_fee_paid_at") or row.get("dunning_fee_cents"))
    if not surplus:
        logger.warning("dunning: the fee of subscription %s was not recorded by this sync; its reservation was taken "
                       "over, and the sync that holds it records item %s", subscription_id, fee_item_id)
        return
    try:
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        held = (_as_dict(await asyncio.to_thread(client.v1.invoice_items.retrieve, fee_item_id)).get("metadata") or {})
        if held.get(FEE_ITEM_FOR) != subscription_id or held.get(FEE_ITEM_DEBT) != debt:
            logger.error("dunning: invoice item %s is not the fee item of subscription %s for the debt begun %s; it "
                         "is NOT deleted", fee_item_id, subscription_id, debt)
            return
        await asyncio.to_thread(client.v1.invoice_items.delete, fee_item_id)
        logger.warning("dunning: invoice item %s of subscription %s was deleted in Stripe: the fee was marked paid or "
                       "recorded as item %s while it was being assessed", fee_item_id, subscription_id, named)
    except Exception:
        logger.error("dunning: invoice item %s of subscription %s is NOT the fee the row records (%s) and could not "
                     "be deleted; it is still pending on the customer and must be removed by hand",
                     fee_item_id, subscription_id, named, exc_info=True)


# Where a debt's restriction lives when that is not the account its row is filed on (#960 R1; the group lead's
# ruling, 18 Nov 2026: a move never sheds a restriction). When a barn plan moves from a person's own account to the
# barn they create, that account's dunning mirrors go to the barn with it, while a plan that ended there stays filed
# there (core.barn_plan). The move writes the barn on every row left on the old account that has a stage, and from
# then on that row's debt holds the barn and nothing else: its later stages are stamped there, its settlement lifts
# it, and it counts against the barn's own plans (``_still_owed_elsewhere``). Recorded on the rows at the moment the
# restriction moves, never read off the old account when dunning asks: a plan the person buys on their own account
# afterwards is that account's alone. A plan that never ended and is paid again loses it once the barn's lift has
# been made (``_end_hold``: the hold lasts as long as the debt); an ended plan keeps it, since its lift is made after
# its settlement and it can never owe again.
HOLDS_BARN_FIELD = "dunning_holds_barn_id"


def held_account(sub: Dict[str, Any]) -> Optional[str]:
    """The account whose dunning mirrors this subscription stamps and lifts: the barn its debt went to with a moved
    plan (``HOLDS_BARN_FIELD``), otherwise the account its row is filed on."""
    return sub.get(HOLDS_BARN_FIELD) or sub.get("barn_id")


async def _end_hold(db, sub: Dict[str, Any], subscription_id: str) -> None:
    """A plan that never ended and is paid again stops holding the barn its debt went to: what it owes later is its
    own account's. Called only once the barn's lift has been made, so a lift that fails leaves the row naming the
    barn and the redelivered event finishes it there."""
    if sub.get(HOLDS_BARN_FIELD):
        await db.subscriptions.update_one(
            {"stripe_subscription_id": subscription_id, HOLDS_BARN_FIELD: sub[HOLDS_BARN_FIELD]},
            {"$set": {HOLDS_BARN_FIELD: None}})


async def _bills_barn(db, sub: Dict[str, Any]) -> bool:
    """Whether a subscription is the barn's own plan: its billing barn is the barn it is attached to, by the
    rule checkout applies (``billing_barn_for``: its buyer may bill that barn). A personal plan attached to a
    facility before that rule (27 Oct) is not, so it never marks, stamps, or holds the facility (#960 review).
    Decided from the subscription's identity, never from the barn's pointer fields. Recorded when the
    subscription is created (``record_billing_barn``, where checkout's rule already decides; existing rows by
    the one-time backfill, scripts/prod_backfill_billing_barn.sh in the shared notes, to be run before
    promotion with the founder's approval), or else the first time dunning asks, so a later promotion or demotion of the buyer
    changes nothing. A buyer whose user row is gone counts as personal (never restricts); a row with no buyer
    at all keeps its barn, as checkout's own rule does for sessions that predate buyers."""
    barn_id = sub.get("barn_id")
    if not barn_id:
        return False
    if sub.get("dunning_billing_decided_at"):
        return sub.get("dunning_billing_barn_id") == barn_id
    billing = await _billing_barn(db, barn_id, sub.get("owner_user_id"))
    if sub.get("stripe_subscription_id") and not await record_billing_barn(db, sub["stripe_subscription_id"], billing):
        # Another request recorded it first: its decision stands.
        row = await db.subscriptions.find_one({"stripe_subscription_id": sub["stripe_subscription_id"]},
                                              {"_id": 0, "dunning_billing_barn_id": 1}) or {}
        billing = row.get("dunning_billing_barn_id")
    return billing == barn_id


async def record_billing_barn(db, stripe_subscription_id: str, billing_barn_id: Optional[str]) -> bool:
    """Records, once, which barn a subscription bills (``_bills_barn``). True if this call recorded it."""
    recorded = await db.subscriptions.update_one(
        {"stripe_subscription_id": stripe_subscription_id, "dunning_billing_decided_at": {"$in": [None]}},
        {"$set": {"dunning_billing_barn_id": billing_barn_id,
                  "dunning_billing_decided_at": datetime.now(timezone.utc).isoformat()}})
    return recorded.matched_count == 1


async def _billing_barn(db, barn_id: str, owner_user_id: Optional[str]) -> Optional[str]:
    from core.billing_workspace import billing_barn_for
    if not owner_user_id:
        return barn_id
    if not await db.users.find_one({"id": owner_user_id}, {"_id": 0, "id": 1}):
        return None
    return await billing_barn_for(db, barn_id, owner_user_id)


BARN_STAMP_ATTEMPTS = 5
_BARN_MIRRORS = ("dunning_stage", "dunning_restricted", "dunning_read_only")


async def _stamp_barn(db, barn_id: str, subscription_id: str, own: Dict[str, Any], *, new_stage: str,
                      switched_on: bool, read_only: bool, fence: Optional[Dict[str, Any]] = None) -> bool:
    """Writes a subscription's stage onto its barn, merged with what another of the barn's debts set there, as a
    compare-and-set on the three mirrors as they were read (#960 finding 7). Two subscriptions of one barn can
    sync together; a write made from an older read could lower the barn from restricted, and both rows would
    already hold their final stages, so no later tick would repair it. When another writer got there first the
    barn is read again and the merge redone: "keep the higher stage, keep restricted if either says so" gives the
    same answer in either order. After ``BARN_STAMP_ATTEMPTS`` it is logged as an error, never passed over.

    ``fence``: barn fields every attempt must still find as given (FF-44-AC001: the final-notice writer's
    ``FINAL_NOTICE_FENCE``). Once one has changed, nothing is written and False is returned at once: the writer was
    revoked, and its stamp may no longer land."""
    wanted = dict(own)
    fence = fence or {}
    for _ in range(BARN_STAMP_ATTEMPTS):
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, **{key: 1 for key in (*_BARN_MIRRORS, *fence)}})
        if barn is None:
            return False   # no barn row to mirror onto, as before
        if any(barn.get(key) != value for key, value in fence.items()):
            return False
        stamp = dict(own)
        if await _still_owed_elsewhere(db, barn_id, subscription_id):
            # An old debt on another subscription keeps what it set (#960 review): this one only adds to it.
            current = barn.get("dunning_stage") or STAGE_NONE
            if stage_index(current) > stage_index(new_stage):
                stamp["dunning_stage"] = current
            stamp["dunning_restricted"] = stamp["dunning_restricted"] or bool(barn.get("dunning_restricted"))
            if switched_on:
                stamp["dunning_read_only"] = read_only or bool(barn.get("dunning_read_only"))
        wanted = stamp
        as_read = {key: (barn[key] if key in barn else {"$exists": False}) for key in _BARN_MIRRORS}
        as_read.update({key: _as_read(value) for key, value in fence.items()})
        written = await db.barns.update_one({"id": barn_id, **as_read}, {"$set": stamp})
        if written.matched_count:
            return True
    logger.error("dunning: the stage of barn %s could not be written in %d attempts (subscription %s at %s, wanting "
                 "the barn at %s); another writer changed it each time", barn_id, BARN_STAMP_ATTEMPTS,
                 subscription_id, new_stage, wanted.get("dunning_stage"))
    return False


# A final-notice correction's fence (FF-44-AC001, the lead's round of 5 Dec 2026): ``{FINAL_NOTICE_FENCE: token}``, the
# token the correction installed at the barn before it read the subscription. Every barn write it makes, through the
# helpers below, also requires that token, so once a newer corrector (or a newer marked pass) has installed its own, the
# older one's writes are refused, however late they resume and whatever barn state they read. Ordinary payment,
# settlement and stage writes pass no fence and are unchanged.
def _fence_query(fence: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    return {key: _as_read(value) for key, value in (fence or {}).items()}


def _fence_holds(barn: Optional[Dict[str, Any]], fence: Optional[Dict[str, Any]]) -> bool:
    return barn is not None and all(barn.get(key) == value for key, value in (fence or {}).items())


async def _fence_still_holds(db, barn_id: Optional[str], fence: Optional[Dict[str, Any]]) -> bool:
    """After a fenced write that may have matched nothing: whether the fence still stands (a barn row that is gone has
    nothing to write onto, as before)."""
    if not fence or not barn_id:
        return True
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, **{key: 1 for key in fence}})
    return barn is None or _fence_holds(barn, fence)


async def _still_owed_elsewhere(db, barn_id: Optional[str], subscription_id: str) -> bool:
    """Another of the barn's own plans still owes: past due or unpaid, or ended still owing (marked when its
    cancel was processed, ``record_subscription_ended``; cleared when its invoices and fee are settled). Full
    payment of the balance and the fee restores access (module policy; lead ruling 2 Nov): a new
    subscription never buys the barn out of an old debt. A subscription that ended before this code is not a
    debt (forward-only, lead ruling 3 Nov), and a personal plan attached to the facility never is.

    A debt holds one account (``held_account``): the one its row is filed on, or the barn it went to when a plan
    moved there. So a debt left on a person's own account counts here for the barn it holds, and no longer for the
    account it is filed on (#960 R1). Each of its own account's plans is judged by ``_bills_barn`` as before."""
    if not barn_id:
        return False
    debts = [{"status": {"$in": ["past_due", "unpaid"]}, "dunning_stage": {"$in": list(_STAGE_ORDER[1:])}},
             {"dunning_ended_owing": True}]
    # Two reads, one for each way a debt holds this account, so the query stays one the in-memory test databases
    # can answer (a single query would need two ``$or``s under an ``$and``).
    for holds in ({"barn_id": barn_id, HOLDS_BARN_FIELD: {"$in": [None]}}, {HOLDS_BARN_FIELD: barn_id}):
        rows = await db.subscriptions.find(
            {**holds, "stripe_subscription_id": {"$ne": subscription_id}, "$or": debts},
            {"_id": 0, "stripe_subscription_id": 1, "barn_id": 1, "owner_user_id": 1, "dunning_billing_barn_id": 1,
             "dunning_billing_decided_at": 1}).to_list(length=None)
        # Every candidate is judged: a cap here could stop at personal plans attached to the facility, which never
        # count, before reaching the barn's own debt, and the barn would be lifted while it still owes (CodeRabbit).
        for row in rows:
            if await _bills_barn(db, row):
                return True
    return False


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


def _fee_owed(sub: Dict[str, Any]) -> int:
    """What is owed on the fee: the whole of it, or what an undercharged Checkout left (``dunning_fee_owed_cents``)."""
    return sub.get("dunning_fee_owed_cents") or REINSTATEMENT_FEE_CENTS


def _checkout_fee_status(client, session_id: str, owed: int = REINSTATEMENT_FEE_CENTS) -> Optional[str]:
    """A fee moved onto a re-subscribe Checkout is paid when that session completed paid and its fee line was
    charged in full; until then, once it expired, or if it was discounted, it is owed. The tick and
    invoice.paid both ask this, so both apply one rule."""
    return "paid" if _checkout_fee_charged(client, session_id) == owed else None


def _checkout_fee_charged(client, session_id: str) -> int:
    """What a session charged for the fee: nothing unless it completed paid; otherwise its fee line before tax,
    after any discount."""
    session = _as_dict(client.v1.checkout.sessions.retrieve(session_id))
    if session.get("status") != "complete" or session.get("payment_status") != "paid":
        return 0
    lines = _as_dict(client.v1.checkout.sessions.line_items.list(
        session_id, params={"limit": 20, "expand": ["data.price.product"]})).get("data") or []
    # Before tax, after any discount: the fee itself (tax is not part of the fee).
    charged = [(line.get("amount_subtotal") or 0) - (line.get("amount_discount") or 0)
               for line in lines if _is_fee_line(line)]
    return charged[0] if charged else 0


def _is_fee_line(line: Dict[str, Any]) -> bool:
    product = (line.get("price") or {}).get("product")
    metadata = (product or {}).get("metadata") if isinstance(product, dict) else None
    return all((metadata or {}).get(k) == v for k, v in FEE_PRODUCT_METADATA.items())


async def _debt_settled(db, sub: Dict[str, Any]) -> bool:
    """An ended subscription's debt is settled when Stripe says it has no open or uncollectible invoice and
    its fee is settled (never billed, seen on a paid invoice, or as ``_SETTLED_FEE_STATUSES``). Decided on a
    successful Stripe read only (no invoice.voided webhook is handled, so a void is seen only there; the local
    rows are refreshed from it): when Stripe cannot be read nothing is settled and the next tick asks again."""
    subscription_id = sub["stripe_subscription_id"]
    item_id = None if sub.get("dunning_fee_paid_at") else sub.get("dunning_fee_invoice_item_id")
    on_checkout = None if sub.get("dunning_fee_paid_at") else sub.get("dunning_fee_checkout_session_id")
    try:
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        invoices = await asyncio.to_thread(_list_invoices, client, subscription_id)
        if on_checkout:
            # Its pending item was deleted to move it onto that Checkout: the session decides, never the
            # missing item (which would otherwise read as forgiven).
            fee_status = (None if on_checkout.startswith(_FEE_CLAIMING)
                          else await asyncio.to_thread(_checkout_fee_status, client, on_checkout, _fee_owed(sub)))
        else:
            fee_status = await asyncio.to_thread(_fee_invoice_status, client, item_id) if item_id else "paid"
    except Exception as error:
        logger.warning("dunning: Stripe could not be read for subscription %s (%s); its debt is checked again "
                       "on the next tick", subscription_id, type(error).__name__)
        return False
    owed = False
    for invoice in invoices:
        status = (invoice.get("status") or "").lower()
        owed = owed or status in _OWED_INVOICE_STATUSES
        # A newer paid or void written by a webhook while Stripe was being read is never undone.
        not_final = {} if status in _FINAL_INVOICE_STATUSES else {"status": {"$nin": sorted(_FINAL_INVOICE_STATUSES)}}
        await db.subscription_invoices.update_one({"stripe_invoice_id": invoice.get("id"), **not_final},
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


class CheckoutFeeUnavailable(Exception):
    """The pending fee could not be moved onto the re-subscribe Checkout (its delete failed): no session.

    ``held_for_seconds``: set when the fee is held because an earlier Checkout could not be confirmed with Stripe
    (``settle_uncertain_fee_checkout``): how long until it is recovered and a new one can be started."""
    def __init__(self, subscription_id=None, *, held_for_seconds: Optional[int] = None):
        super().__init__(subscription_id)
        self.held_for_seconds = held_for_seconds


FEE_CLAIM_HELD = "dunning_fee_claim_held_at"   # on the row: this claim's Checkout could not be confirmed with Stripe


def create_known_not_to_have_happened(error: BaseException) -> bool:
    """Whether a failed Stripe create is KNOWN to have created nothing: Stripe answered, and refused (a 4xx). A
    timeout, a connection error and a 5xx are not that: Stripe may have created the session, and only its answer
    was lost. The one definition (lead, 14 Nov 2026: a claim is given back only when the write is known not to have
    happened). A 409 is not that either: Stripe answers it when another request with the same key is in flight or
    a resource changed meanwhile, so the session may exist (review of Phase A, N1)."""
    status = getattr(error, "http_status", None)
    return isinstance(status, int) and not isinstance(status, bool) and 400 <= status < 500 and status != 409


def _held_seconds_left(sub: Dict[str, Any]) -> Optional[int]:
    """For a claim held as unconfirmed: the seconds until it counts as abandoned and is recovered. None for any other
    claim (another request moving the fee right now, which is over in a moment)."""
    if not sub.get(FEE_CLAIM_HELD):
        return None
    try:
        claimed_at = datetime.fromisoformat(str(sub.get("dunning_fee_claimed_at")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return 60
    left = FEE_CLAIM_ABANDONED_AFTER - (datetime.now(timezone.utc) - claimed_at)
    return max(60, int(left.total_seconds()) + 1)


async def settle_uncertain_fee_checkout(db, claim: Dict[str, Any], *, client) -> str:
    """Creating the session failed with no definite answer from Stripe: the session may exist, carrying the fee line
    and this claim's token, and be payable until it expires. Releasing the claim blind would put the fee item back
    beside it (CodeRabbit, 14 Nov 2026). So the session is settled first, by the token in its metadata:

    The sessions are listed on the customer the session was created on (``claim_session_customer``: a plan Checkout
    opens on the account's customer, which need not be the row's).

    - none found carrying the claim's token: none is payable. The claim is released at once. ``"released"``
    - found open: it is expired, then the claim is released. ``"released"``
    - found complete: it was paid (its URL was in the answer that never arrived, so this should not happen; it is
      checked). It is not expired and the fee is not put back as unpaid: the debt's row is pointed at it, exactly as
      if the create had answered, and the paid-in-full check every completed fee session gets judges it
      (``"attached"``); if the claim changed meanwhile, the row is left to whoever changed it (``"paid_not_attached"``):
      the session's own webhook records it as a payment, and does not credit the debt with it. Any open session carrying the token is expired too, as
      far as Stripe lets it, and never changes the outcome. Neither is ever "held".
    - the listing or an expiry fails, with no session found paid: nothing is known. The claim is left in place and
      marked held; the existing recovery of an abandoned claim (after ``FEE_CLAIM_ABANDONED_AFTER``) does this same
      work then. ``"held"``. So is a release that fails (review S3): the fee is not back, and the claim waits for
      the same recovery.

    "held" is what the route answers with "Nothing was charged" (``FEE_CHECKOUT_HELD``), so it is reached only from a
    failed Stripe read or expiry, or a failed release after none was found payable: in each, no session was found
    paid and none was handed out. The write that attaches a paid session is outside that ``try``, and a failure there
    goes up as itself, never as "held" (the lead's question, 15 Nov 2026)."""
    subscription_id, token = claim["subscription_id"], claim["token"]
    try:
        sessions = await asyncio.to_thread(_claim_sessions, client, claim_session_customer(claim), token)
    except Exception as error:
        return await _hold_unsettled_claim(db, subscription_id, token, error)
    open_ids = [session["id"] for session in sessions if session.get("status") == "open"]
    paid = next((session for session in sessions if session.get("status") == "complete"), None)
    if paid:
        await _expire_beside_a_paid_session(client, open_ids, subscription_id)
        attached = await db.subscriptions.update_one(
            {"stripe_subscription_id": subscription_id, "dunning_fee_checkout_session_id": token},
            {"$set": {"dunning_fee_checkout_session_id": paid["id"], "dunning_fee_owed_cents": claim["owed"]}})
        if attached.matched_count == 1:
            logger.error("dunning: a fee Checkout (%s) whose create got no answer was found completed for "
                         "subscription %s; it is attached to the debt", paid["id"], subscription_id)
            return "attached"
        logger.error("dunning: a fee Checkout (%s) whose create got no answer was found completed for subscription "
                     "%s, whose claim changed meanwhile; the row is left as it is", paid["id"], subscription_id)
        return "paid_not_attached"
    try:
        for session_id in open_ids:
            await asyncio.to_thread(client.v1.checkout.sessions.expire, session_id)
    except Exception as error:
        return await _hold_unsettled_claim(db, subscription_id, token, error)
    return "released" if await release_checkout_fee(db, claim, client=client) else "held"


async def _hold_unsettled_claim(db, subscription_id: str, token: str, error: BaseException) -> str:
    logger.warning("dunning: the fee Checkout of subscription %s got no answer from Stripe and could not be "
                   "settled (%s); the claim is held for recovery", subscription_id, type(error).__name__)
    await _mark_claim_held(db, subscription_id, token)
    return "held"


async def _mark_claim_held(db, subscription_id: str, token: str) -> None:
    """The claim stays as it is, marked held: every press until its recovery is told nothing was charged and how long
    to wait (``_held_seconds_left``). Only on this claim, never over one that replaced it."""
    await db.subscriptions.update_one(
        {"stripe_subscription_id": subscription_id, "dunning_fee_checkout_session_id": token},
        {"$set": {FEE_CLAIM_HELD: datetime.now(timezone.utc).isoformat()}})


FEE_CLAIM_CUSTOMER = "dunning_fee_claim_customer"   # on the row: the customer this claim's session is created on


def claim_session_customer(claim: Dict[str, Any]) -> Optional[str]:
    """The Stripe customer a claim's session is (or was to be) created on: the one recorded before the create, else
    the ended plan row's own."""
    return claim.get("session_customer") or claim.get("customer")


async def record_claim_session_customer(db, claim: Dict[str, Any], customer: Optional[str]) -> bool:
    """Before a Checkout carrying the fee is created on a customer other than the ended plan row's (a plan Checkout
    opens on the account's customer): that customer goes on the claim, in memory and on the row, so the settle step
    and the recovery of an abandoned claim list the sessions where this one would be (review of Phase A, S4).
    False when the claim is no longer this request's. Nothing to record when the customer is the row's own."""
    if not customer or customer == claim.get("customer"):
        return True
    recorded = await db.subscriptions.update_one(
        {"stripe_subscription_id": claim["subscription_id"], "dunning_fee_checkout_session_id": claim["token"]},
        {"$set": {FEE_CLAIM_CUSTOMER: customer}})
    if recorded.matched_count != 1:
        return False
    claim["session_customer"] = customer
    return True


async def _expire_beside_a_paid_session(client, session_ids: list, subscription_id: str) -> None:
    """Open sessions carrying a claim one of whose sessions was paid: expired so no second one is payable. A failure
    is logged, never raised: what was paid is the answer either way."""
    for session_id in session_ids:
        try:
            await asyncio.to_thread(client.v1.checkout.sessions.expire, session_id)
        except Exception:
            logger.error("dunning: an open fee Checkout (%s) of subscription %s could not be expired beside a paid one",
                         session_id, subscription_id, exc_info=True)


_FEE_CLAIMING = "claiming:"


def _fee_line_item(currency: str, cents: int = REINSTATEMENT_FEE_CENTS) -> Dict[str, Any]:
    return {"price_data": {"currency": currency, "unit_amount": cents,
                           "product_data": {"name": FEE_DESCRIPTION, "metadata": dict(FEE_PRODUCT_METADATA)}},
            "quantity": 1}


async def claim_checkout_fee(db, barn_id: Optional[str], *, client) -> Optional[Dict[str, Any]]:
    """Founder decision, 3 Nov: a barn re-subscribing while an old debt is ended owing pays the $50 fee on
    the Checkout itself, as a one-time line. With a live Stripe plan already on the barn the claim says
    ``fee_only``: the fee goes on a Checkout of its own (mode=payment) and no second plan is sold; that also
    covers what a completed session undercharged, whenever it comes up, so nothing waits for a renewal. A Checkout subscription's first invoice does not take a pending
    invoice item (proven in test mode, 3 Nov), so the pending item is deleted right before the session is
    created, and the line added only if that delete succeeded (``CheckoutFeeUnavailable`` otherwise: no
    session). The fee lives on at most one live session: each claim is a compare-and-set on the debt's row,
    and a newer checkout expires an older open session before taking the line over. A session that expires
    unpaid leaves the fee owed and the next checkout adds the line again; nothing is restored as a pending
    item, so no expiry webhook is needed and a late completion can never meet a restored fee. Support
    waiving a fee already on a Checkout: expire its open session first, then mark the fee paid
    (``dunning_fee_paid_at``); deleting the item no longer forgives it (an admin action is a follow-up).
    Returns the claim ({"subscription_id", "token", "previous", "deleted_item", "line_item", "metadata"}) or None."""
    if not barn_id:
        return None
    rows = await db.subscriptions.find(
        {"barn_id": barn_id, "dunning_ended_owing": True, "dunning_fee_paid_at": {"$in": [None]}},
        {"_id": 0}).to_list(length=20)
    for sub in rows:
        if (sub.get("dunning_fee_invoice_item_id") or sub.get("dunning_fee_checkout_session_id")) \
                and await _bills_barn(db, sub):
            try:
                claim = await _claim_fee(db, sub, client)
            except CheckoutFeeUnavailable:
                raise
            except Exception as error:
                # A Stripe failure anywhere in the claim is "try again", never a bare 500.
                logger.warning("dunning: the fee of subscription %s could not be moved (%s)",
                               sub["stripe_subscription_id"], type(error).__name__)
                raise CheckoutFeeUnavailable(sub["stripe_subscription_id"]) from error
            if claim:
                return claim
    return None


async def _claim_fee(db, sub: Dict[str, Any], client, *, recovered: bool = False) -> Optional[Dict[str, Any]]:
    """None only when nothing is owed through this checkout: the fee is on a completed session, was
    forgiven (its item deleted or missing), or is already billed on an invoice. A fee still owed that cannot
    go on this session (another checkout is moving it, the compare-and-set was lost, an open session could
    not be expired) raises ``CheckoutFeeUnavailable``, so the route opens no session without it (#960
    review: a double-click must never yield a fee-less session)."""
    subscription_id = sub["stripe_subscription_id"]
    previous = sub.get("dunning_fee_checkout_session_id")
    if previous and previous.startswith(_FEE_CLAIMING):
        if recovered or not _claim_abandoned(sub):
            # Another checkout is moving the fee right now, or this claim is held as unconfirmed (then it says for
            # how long).
            raise CheckoutFeeUnavailable(subscription_id, held_for_seconds=None if recovered else _held_seconds_left(sub))
        fresh = await _recover_abandoned_claim(db, sub, client)
        return await _claim_fee(db, fresh, client, recovered=True)
    owed = _fee_owed(sub)
    completed_plan = False
    if previous:
        session = _as_dict(await asyncio.to_thread(client.v1.checkout.sessions.retrieve, previous))
        if session.get("status") == "complete":
            charged = await asyncio.to_thread(_checkout_fee_charged, client, previous)
            if charged >= owed:
                if await _plan_not_yet_processed(db, session, client):
                    # Paid, but its plan's webhook has not landed: a checkout now would sell a second plan. The
                    # row stays as it is, so a second click lands here too.
                    raise CheckoutFeeUnavailable(subscription_id)
                # Stripe says it is paid, so it is recorded here too: a webhook that is late or lost cannot
                # leave a fee-only session (which has no subscription to look for) reading as unpaid.
                await db.subscriptions.update_one({"stripe_subscription_id": subscription_id, "dunning_fee_paid_at": {"$in": [None]}},
                                                  {"$set": {"dunning_fee_paid_at": datetime.now(timezone.utc).isoformat()}})
                return None  # paid in full on that session
            # It did not charge the fee in full ($0, a coupon): the rest is owed, on this checkout.
            owed -= charged
            completed_plan = await _session_plan_stands(db, session)
        if session.get("status") == "open":
            try:
                await asyncio.to_thread(client.v1.checkout.sessions.expire, previous)
            except Exception as error:
                raise CheckoutFeeUnavailable(subscription_id) from error
    token = f"{_FEE_CLAIMING}{uuid4().hex}"
    # With a live Stripe plan (ours, or the one that session just created) the fee goes on a Checkout of its own:
    # never a second plan.
    fee_only = completed_plan or await _barn_has_live_plan(db, sub)
    item_id = None if previous else sub.get("dunning_fee_invoice_item_id")
    claimed = await db.subscriptions.update_one(
        {"stripe_subscription_id": subscription_id, "dunning_fee_checkout_session_id": previous or {"$in": [None]}},
        {"$set": {"dunning_fee_checkout_session_id": token,
                  "dunning_fee_claimed_at": datetime.now(timezone.utc).isoformat(),
                  # What a recovery needs if this claim is abandoned after deleting the item.
                  "dunning_fee_claim_item": item_id, "dunning_fee_claim_previous": previous,
                  "dunning_fee_claim_owed": owed, **({FEE_CLAIM_HELD: None} if sub.get(FEE_CLAIM_HELD) else {}),
                  **({FEE_CLAIM_CUSTOMER: None} if sub.get(FEE_CLAIM_CUSTOMER) else {})}})
    if claimed.matched_count != 1:
        raise CheckoutFeeUnavailable(subscription_id)
    claim = {"subscription_id": subscription_id, "token": token, "previous": previous, "deleted_item": None,
             "customer": sub.get("stripe_customer_id"), "currency": sub.get("currency") or "usd",
             "line_item": _fee_line_item(sub.get("currency") or "usd", owed), "owed": owed, "fee_only": fee_only,
             "metadata": {"dunning_fee_for": subscription_id}}
    if item_id:
        try:
            item = _as_dict(await asyncio.to_thread(client.v1.invoice_items.retrieve, item_id))
        except Exception as error:
            await _release(db, claim)
            if getattr(error, "code", None) == "resource_missing":
                return None  # forgiven
            raise CheckoutFeeUnavailable(subscription_id) from error
        if item.get("deleted") or item.get("invoice"):
            await _release(db, claim)  # forgiven, or already billed elsewhere: nothing owed here
            return None
        try:
            await asyncio.to_thread(client.v1.invoice_items.delete, item_id)
        except Exception as error:
            # The delete may have happened with its response lost: the item existed a moment ago, so if it is
            # gone now, this claim deleted it. If that cannot be told, the claim stays as it is (releasing could
            # leave the row naming a deleted item, which reads as forgiven): recovery handles either outcome.
            gone = await _item_gone(client, item_id)
            if gone is None:
                raise CheckoutFeeUnavailable(subscription_id) from error
            if not gone:
                await _release(db, claim)
                raise CheckoutFeeUnavailable(subscription_id) from error
        claim["deleted_item"] = item_id
    return claim


async def _item_gone(client, item_id: str) -> Optional[bool]:
    """Whether the item is gone; None when Stripe could not say."""
    try:
        return bool(_as_dict(await asyncio.to_thread(client.v1.invoice_items.retrieve, item_id)).get("deleted"))
    except Exception as error:
        return True if getattr(error, "code", None) == "resource_missing" else None


async def _barn_has_live_plan(db, sub: Dict[str, Any]) -> bool:
    """Whether the barn already has a live plan of its own, so a fee owed cannot come with a new one: a Stripe
    plan on the fee's customer, or a store plan, which can't sit beside a Stripe plan at all (#960 round 10). A
    free or comp row, or a Stripe row on another customer, is none (#960 review).

    The account asked is the one the debt holds (``held_account``; round six, F1): for a debt left on a person's own
    account that holds the barn they created, the live plan is the barn's. So that person's own billing view offers
    the fee alone, on a Checkout of its own, and their barn can be cleared without waiting for the plan's next
    renewal to bill the pending item."""
    account = held_account(sub)
    if not account:
        return False
    rows = await db.subscriptions.find(
        {"barn_id": account, "status": {"$in": sorted(_LIVE_PLAN_STATUSES)}},
        {"_id": 0}).to_list(length=20)
    for row in rows:
        plan_id = row.get("stripe_subscription_id")
        stripe_plan = (isinstance(plan_id, str) and plan_id and plan_id != sub["stripe_subscription_id"]
                       and row.get("stripe_customer_id") == sub.get("stripe_customer_id"))
        if (is_store_managed(row) or stripe_plan) and await _bills_barn(db, row):
            return True
    return False


def _read_fee_standing(client, row: Dict[str, Any]) -> Dict[str, Any]:
    owed = _fee_owed(row)
    session_id = row.get("dunning_fee_checkout_session_id")
    if session_id:
        return {"left": max(owed - _checkout_fee_charged(client, session_id), 0), "invoice": None}
    try:
        item = _as_dict(client.v1.invoice_items.retrieve(row["dunning_fee_invoice_item_id"]))
    except Exception as error:
        if getattr(error, "code", None) == "resource_missing":
            return {"left": 0, "invoice": None}  # forgiven
        raise
    invoice_id = item.get("invoice")
    invoice_id = invoice_id.get("id") if isinstance(invoice_id, dict) else invoice_id
    if item.get("deleted"):
        return {"left": 0, "invoice": None}
    if not invoice_id:
        return {"left": owed, "invoice": None}
    return {"left": 0, "invoice": _as_dict(client.v1.invoices.retrieve(invoice_id))}


def _debt_client():
    """Its own client: ``wait_for`` alone leaves a slow call holding a thread of the executor every other background
    read in the process shares, so the call itself has to end."""
    return stripe_client(os.environ.get("STRIPE_API_KEY"), timeout=DEBT_STRIPE_TIMEOUT_SECONDS)


async def _fee_standing(row: Dict[str, Any], *, read: bool = True) -> Dict[str, Any]:
    """What a Checkout would charge for a row's fee, so what the page shows is what is charged: a claim holds what
    it was to charge, a completed session has taken its part, webhook or not, and a billed item is nothing here
    because its invoice carries it (``invoice``, to be paid there). If Stripe can't say, in time or at all, or
    the request has used its reads, the amount on record stands, ``confirmed`` False so the page doesn't state it:
    the claim, not this, decides what is charged."""
    session_id = row.get("dunning_fee_checkout_session_id")
    if session_id and session_id.startswith(_FEE_CLAIMING):
        return {"left": row.get("dunning_fee_claim_owed") or _fee_owed(row), "invoice": None, "confirmed": True}
    if not read:
        return {"left": _fee_owed(row), "invoice": None, "confirmed": False}
    try:
        client = _debt_client()
        standing = await asyncio.wait_for(asyncio.to_thread(_read_fee_standing, client, row), DEBT_STRIPE_TIMEOUT_SECONDS)
        return {**standing, "confirmed": True}
    except Exception as error:
        logger.warning("dunning: the fee of subscription %s could not be read (%s)",
                       row.get("stripe_subscription_id"), type(error).__name__)
        return {"left": _fee_owed(row), "invoice": None, "confirmed": False}


async def _fresh_invoice_links(invoices: list) -> Dict[str, str]:
    """Today's pay links for a debt's invoices. A stored link dies 30 days past the due date, so at day 60 it's
    probably dead, and a link read now is good for at least 10 days (Stripe's hosted invoice page docs). What
    can't be read in time keeps its stored link. These are never stored or logged: a link is a bearer of the
    invoice, and the webhook's value stays as it came."""
    ids = [invoice["stripe_invoice_id"] for invoice in invoices if invoice.get("stripe_invoice_id")][:DEBT_STRIPE_READS]
    if not ids:
        return {}
    try:
        client = _debt_client()
        found = await asyncio.wait_for(
            asyncio.gather(*[asyncio.to_thread(client.v1.invoices.retrieve, invoice_id) for invoice_id in ids],
                           return_exceptions=True), DEBT_STRIPE_TIMEOUT_SECONDS)
    except Exception as error:
        logger.warning("dunning: invoice links could not be refreshed (%s); the stored ones stand", type(error).__name__)
        return {}
    links = {}
    for invoice in found:
        if isinstance(invoice, Exception):
            logger.warning("dunning: an invoice link could not be refreshed (%s); the stored one stands", type(invoice).__name__)
            continue
        invoice = _as_dict(invoice)
        links[invoice.get("id")] = invoice.get("hosted_invoice_url")
    return links


async def _fee_invoice_is_the_accounts(db, row: Dict[str, Any], invoice: Dict[str, Any], account_id: str) -> bool:
    """Whether the invoice a fee was billed on may be shown to this account: its pay link and its balance.

    A fee item is made on the ended plan row's Stripe customer, and Stripe draws it onto that customer's next
    invoice, whichever plan it renews. One customer can be held by two accounts: a person's plan row could carry a
    facility's customer before 27 Oct, and since 13 Nov ``core.barn_plan`` moves a barn plan and its customer to the
    barn its buyer creates while an ended plan stays on the buyer's own workspace with that customer on its row. So
    the invoice can be another account's (CodeRabbit on #960, 15 Nov 2026, privacy).

    The invoice's customer must be the row's own. Then, on a person's OWN account only, no other account may hold
    that customer (``customer_on_another_account``), the question the portal and the fee Checkout ask on that path.
    A barn's management is not asked it: the barn's portal shows that customer's invoices by design, and a member's
    or its creator's old row carrying the barn's customer must not hide the barn's own fee from it (the lead's
    ruling, 18 Nov 2026). Where it cannot be shown, neither the link nor the balance is."""
    from core.billing_workspace import customer_on_another_account, is_personal_row
    customer = invoice.get("customer")
    customer = customer.get("id") if isinstance(customer, dict) else customer
    if not customer or customer != row.get("stripe_customer_id"):
        return False
    account = await db.barns.find_one({"id": account_id}, {"_id": 0}) or {"id": account_id}
    if not is_personal_row(account):
        return True
    return not await customer_on_another_account(db, customer, account_id)


async def barn_debt(db, barn_id: Optional[str], *, fresh_links: bool = False) -> Optional[Dict[str, Any]]:
    """What the barn still owes on its own ended plans, for the billing page and the checkout refusal; None when
    nothing is ended owing. Balances come from our invoice rows, and Stripe is read for what a fee has become
    and, with ``fresh_links``, for today's pay links, within ``DEBT_STRIPE_READS`` and
    ``DEBT_STRIPE_TIMEOUT_SECONDS``. ``live_plan`` says the barn pays this without buying a plan. The claim stays
    the authority on the fee: this can show a fee that a claim then finds billed elsewhere."""
    if not barn_id:
        return None
    rows = await db.subscriptions.find({"barn_id": barn_id, "dunning_ended_owing": True}, {"_id": 0}).to_list(length=20)
    rows = [row for row in rows if await _bills_barn(db, row)]
    if not rows:
        return None
    invoices = await db.subscription_invoices.find(
        {"subscription_id": {"$in": sorted(row["stripe_subscription_id"] for row in rows)},
         "status": {"$in": sorted(_OWED_INVOICE_STATUSES)}},
        {"_id": 0, "stripe_invoice_id": 1, "amount_cents": 1, "hosted_invoice_url": 1}).to_list(length=50)
    fee_rows = [row for row in rows if not row.get("dunning_fee_paid_at")
                and (row.get("dunning_fee_invoice_item_id") or row.get("dunning_fee_checkout_session_id"))]
    standings = await asyncio.gather(*[_fee_standing(row, read=index < DEBT_STRIPE_READS)
                                       for index, row in enumerate(fee_rows)])
    balance = sum(invoice.get("amount_cents") or 0 for invoice in invoices)
    links = await _fresh_invoice_links(invoices) if fresh_links else {}
    urls = [url for url in (links.get(invoice.get("stripe_invoice_id")) or invoice.get("hosted_invoice_url")
                            for invoice in invoices) if url]
    # A fee billed on an invoice is owed on that invoice, once: it may be the ended plan's, already counted, or
    # the live plan's renewal, which nothing above sees and which the barn needs a way to pay. Only an invoice that
    # is this account's own adds its link and what it still owes (``_fee_invoice_is_the_accounts``).
    seen = {invoice.get("stripe_invoice_id") for invoice in invoices}
    billed_elsewhere = False
    for row, standing in zip(fee_rows, standings):
        invoice = standing["invoice"]
        if invoice and invoice.get("id") not in seen and (invoice.get("status") or "").lower() in _OWED_INVOICE_STATUSES:
            if not await _fee_invoice_is_the_accounts(db, row, invoice, barn_id):
                # The account's state, read on every billing page load: a line, not a warning each time.
                logger.info("dunning: the fee of subscription %s is billed on an invoice that is not shown to "
                            "account %s: its customer is not the plan's own, or another account holds it too",
                            row.get("stripe_subscription_id"), barn_id)
                billed_elsewhere = True
                continue
            seen.add(invoice.get("id"))
            balance += invoice.get("amount_remaining") or 0
            if invoice.get("hosted_invoice_url"):
                urls.append(invoice["hosted_invoice_url"])
    left = [standing["left"] for standing in standings]
    return {"fee_cents": sum(left), "fee_next_cents": next((cents for cents in left if cents), 0),
            "fee_confirmed": all(standing["confirmed"] for standing in standings),
            "balance_cents": balance, "invoice_urls": urls,
            # The third state (lead's ruling, 18 Nov 2026): a fee is billed on an invoice not shown here, so what it
            # is cannot be said or paid here; support settles it.
            "fee_billed_elsewhere": billed_elsewhere, **({"fee_billed_elsewhere_words": _billed_elsewhere_words()}
                                                         if billed_elsewhere else {}),
            "live_plan": any([await _barn_has_live_plan(db, row) for row in rows])}


def _billed_elsewhere_words() -> str:
    from core.billing_workspace import CUSTOMER_SHARED_MESSAGE
    return CUSTOMER_SHARED_MESSAGE


async def unseen_stripe_plan(db, barn_id: str, customer_id: Optional[str], *, client) -> bool:
    """Whether Stripe has a live plan on this customer that our rows don't show as live: a barn that had a debt may
    have paid for one whose webhook never landed or whose row is still ``incomplete``, and once the tick has settled
    that debt nothing else here can show the plan, so a checkout would sell a second one. Only for a barn that had a debt, so no other checkout pays
    for the read. A failed read raises: the caller refuses rather than guess."""
    rows = await db.subscriptions.find({"barn_id": barn_id}, {"_id": 0, "dunning_ended_owing": 1, "dunning_settled_at": 1}
                                       ).to_list(length=50)
    if not customer_id or not any(row.get("dunning_ended_owing") or row.get("dunning_settled_at") for row in rows):
        return False
    live = await asyncio.to_thread(_live_plan_ids, client, customer_id)
    for plan_id in live:
        if not await _row_shows_plan_live(db, plan_id):
            return True
    return False


def _live_plan_ids(client, customer_id: str) -> list:
    page = client.v1.subscriptions.list(params={"customer": customer_id, "status": "all", "limit": 100})
    plans = [_as_dict(plan) for plan in page.auto_paging_iter()]
    return [plan["id"] for plan in plans if (plan.get("status") or "").lower() in _LIVE_PLAN_STATUSES]


def debt_refusal(debt: Dict[str, Any]) -> str:
    """Why a barn with a debt and a live plan can't buy another: what is still owed, in dollars, if that's known. A fee
    billed on an invoice not shown here sends the person to support (``CUSTOMER_SHARED_MESSAGE``): a sum without it
    would understate the debt, and nothing here can take it."""
    if debt.get("fee_billed_elsewhere"):
        return _billed_elsewhere_words()
    if debt.get("fee_confirmed") is False:
        return "Your previous subscription still has a balance. Pay it on this page before changing your plan."
    owed = (debt.get("fee_cents") or 0) + (debt.get("balance_cents") or 0)
    if not owed:
        return "We're finishing the billing on your previous subscription. Please try again in a few minutes."
    return f"Your previous subscription still owes ${owed / 100:,.2f}. Pay it on this page before changing your plan."


async def _row_shows_plan_live(db, plan_id: str) -> bool:
    row = await db.subscriptions.find_one({"stripe_subscription_id": plan_id}, {"_id": 0, "status": 1})
    return bool(row) and (row.get("status") or "").lower() in _LIVE_PLAN_STATUSES


async def _session_plan_stands(db, session: Dict[str, Any]) -> bool:
    """Whether the plan a completed Checkout created is one the barn has now: it has no stored row yet (its webhook
    has not landed, which is the case this was written for), or its stored row has not ended. A row that is behind
    Stripe (``incomplete`` until the update lands) counts, as it did before: a Checkout now would sell a second plan.

    A session keeps its subscription id after that plan ends (#960 finding 3). Judged on the id alone, a fee left by
    a session whose plan had since ended was sold on a Checkout of its own to someone who pressed a plan button,
    while the page (``barn_debt``, which asks whether a live plan exists) said the fee comes with the plan."""
    plan_id = session.get("subscription")
    plan_id = plan_id.get("id") if isinstance(plan_id, dict) else plan_id
    if not plan_id:
        return False
    row = await db.subscriptions.find_one({"stripe_subscription_id": plan_id}, {"_id": 0, "status": 1})
    return row is None or (row.get("status") or "").strip().lower() not in _ENDED_STATUSES


async def _plan_not_yet_processed(db, session: Dict[str, Any], client) -> bool:
    """A completed session whose plan our rows can't show as live yet, so a checkout now would sell another: no row,
    or one behind Stripe, such as ``incomplete`` until the update lands. A row that isn't live is checked with
    Stripe, because the plan may truly have ended."""
    plan_id = session.get("subscription")
    plan_id = plan_id.get("id") if isinstance(plan_id, dict) else plan_id
    if not plan_id or await _row_shows_plan_live(db, plan_id):
        return False
    if await db.subscriptions.find_one({"stripe_subscription_id": plan_id}, {"_id": 1}) is None:
        return True
    plan = _as_dict(await asyncio.to_thread(client.v1.subscriptions.retrieve, plan_id))
    return (plan.get("status") or "").lower() in _LIVE_PLAN_STATUSES


def _claim_abandoned(sub: Dict[str, Any]) -> bool:
    try:
        claimed_at = datetime.fromisoformat(str(sub.get("dunning_fee_claimed_at")).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return True  # a claim with no time is older than any live one
    return datetime.now(timezone.utc) - claimed_at > FEE_CLAIM_ABANDONED_AFTER


async def _recover_abandoned_claim(db, sub: Dict[str, Any], client) -> Dict[str, Any]:
    """A claim with no session attached after ``FEE_CLAIM_ABANDONED_AFTER`` (a restart between claim and
    attach, or a release that failed): its pending item is created again from what the claim recorded if it
    was deleted, or the fee goes back to the expired session it came from; then a fresh claim may run."""
    subscription_id, token = sub["stripe_subscription_id"], sub["dunning_fee_checkout_session_id"]
    # A session this claim created but never attached (a restart after create) is found by its metadata:
    # still open, it is expired first; completed, the fee is on it and nothing is restored.
    try:
        sessions = await asyncio.to_thread(_claim_sessions, client,
                                           sub.get(FEE_CLAIM_CUSTOMER) or sub.get("stripe_customer_id"), token)
        for session in sessions:
            status = session.get("status")
            if status == "open":
                try:
                    await asyncio.to_thread(client.v1.checkout.sessions.expire, session["id"])
                    continue
                except Exception:
                    status = _as_dict(await asyncio.to_thread(client.v1.checkout.sessions.retrieve, session["id"])).get("status")
                    if status == "open":
                        # Still payable: the item must not come back alongside it.
                        raise CheckoutFeeUnavailable(subscription_id)
            if status == "complete":
                restored = {"dunning_fee_checkout_session_id": session["id"],
                            "dunning_fee_owed_cents": sub.get("dunning_fee_claim_owed")}
                break
        else:
            restored = None
    except Exception as error:
        raise CheckoutFeeUnavailable(subscription_id) from error
    if restored:
        moved = await db.subscriptions.update_one(
            {"stripe_subscription_id": subscription_id, "dunning_fee_checkout_session_id": token}, {"$set": restored})
        if moved.matched_count != 1:
            raise CheckoutFeeUnavailable(subscription_id)
        return {**sub, **restored}
    restored = {"dunning_fee_checkout_session_id": sub.get("dunning_fee_claim_previous")}
    item_id = sub.get("dunning_fee_claim_item")
    if item_id:
        try:
            item = _as_dict(await asyncio.to_thread(client.v1.invoice_items.retrieve, item_id))
            gone = bool(item.get("deleted"))
        except Exception as error:
            if getattr(error, "code", None) != "resource_missing":
                raise CheckoutFeeUnavailable(subscription_id) from error
            gone = True
        if gone:
            made = await _restore_and_record(db, client, subscription_id, token, restored,
                                             customer=sub.get("stripe_customer_id"),
                                             amount=sub.get("dunning_fee_claim_owed") or _fee_owed(sub),
                                             currency=sub.get("currency") or "usd")
            if not made:
                raise CheckoutFeeUnavailable(subscription_id)  # another checkout recovered it first
            restored["dunning_fee_invoice_item_id"] = made
            logger.warning("dunning: abandoned fee claim on subscription %s recovered", subscription_id)
            return {**sub, **restored}
    recovered = await db.subscriptions.update_one(
        {"stripe_subscription_id": subscription_id, "dunning_fee_checkout_session_id": token}, {"$set": restored})
    if recovered.matched_count != 1:
        raise CheckoutFeeUnavailable(subscription_id)  # another checkout recovered it first
    logger.warning("dunning: abandoned fee claim on subscription %s recovered", subscription_id)
    return {**sub, **restored}


def _claim_item_for(client, customer_id: Optional[str], token: str) -> Optional[Dict[str, Any]]:
    """The item this claim restored, whether still pending or already billed, so it is never made twice."""
    page = client.v1.invoice_items.list(params={"customer": customer_id, "limit": 100})
    for item in page.auto_paging_iter():
        item = _as_dict(item)
        if (item.get("metadata") or {}).get("dunning_fee_claim") == token:
            return item
    return None


def _replayed_failure(error: Exception) -> bool:
    """Stripe answered with a failure it saved under this key, not a failure of this call."""
    headers = getattr(error, "headers", None) or {}
    return any(name.lower() == "idempotent-replayed" and str(value).lower() == "true" for name, value in headers.items())


def _restore_fee_item(client, customer_id: Optional[str], amount: int, currency: str, token: str) -> Dict[str, Any]:
    """Puts the claim's fee back as a pending item, once. The token in the item's metadata finds one already
    made however long ago (Stripe replays an idempotency key for 24 hours only, and recovery waits for a later
    checkout), even one a renewal has since billed; the key covers a race. A failure is read back the same
    way. Only a key replaying a saved failure is left behind for a fresh one, so it cannot block the barn:
    ``idempotency_key_in_use`` or a lost connection may mean the first request is still landing, so they are
    left for a later recovery."""
    made = _claim_item_for(client, customer_id, token)
    if made:
        return made
    params = {"customer": customer_id, "amount": amount, "currency": currency, "description": FEE_DESCRIPTION,
              "metadata": {"dunning_fee_claim": token}}
    try:
        return _as_dict(client.v1.invoice_items.create(params=params, options={"idempotency_key": f"{token}:restore"}))
    except Exception as error:
        made = _claim_item_for(client, customer_id, token)
        if made:
            return made
        if not _replayed_failure(error):
            raise
        return _as_dict(client.v1.invoice_items.create(
            params=params, options={"idempotency_key": f"{token}:restore:{uuid4().hex}"}))


async def _restore_and_record(db, client, subscription_id: str, token: str, fields: Dict[str, Any], *,
                              customer: Optional[str], amount: int, currency: str) -> Optional[str]:
    """Restores the fee item and records it with ``fields`` in one write, only if the claim still holds the row.
    Returns the item's id, or None when another request got there first. The loser then deletes an item only
    if it is its own: racing on one key both hold the same item, and the winner's row must not end up naming
    a deleted one, which would read as forgiven."""
    made = await asyncio.to_thread(_restore_fee_item, client, customer, amount, currency, token)
    recorded = await db.subscriptions.update_one(
        {"stripe_subscription_id": subscription_id, "dunning_fee_checkout_session_id": token},
        {"$set": {**fields, "dunning_fee_invoice_item_id": made["id"]}})
    if recorded.matched_count == 1:
        return made["id"]
    row = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id},
                                          {"_id": 0, "dunning_fee_invoice_item_id": 1}) or {}
    if row.get("dunning_fee_invoice_item_id") != made["id"] and not made.get("invoice"):
        try:
            await asyncio.to_thread(client.v1.invoice_items.delete, made["id"])
        except Exception as error:
            logger.warning("dunning: a surplus fee item on subscription %s could not be deleted (%s)",
                           subscription_id, type(error).__name__)
    return None


def _every(listing) -> list:
    """Every entry of a Stripe list, all pages: ``limit`` bounds one page, not the list."""
    paged = getattr(listing, "auto_paging_iter", None)
    return list(paged()) if callable(paged) else list(_as_dict(listing).get("data") or [])


def _claim_sessions(client, customer_id: Optional[str], token: str) -> list:
    """The Checkout sessions that carry this claim's token, on any page of the customer's sessions: one missed on
    a later page would read as "no session", and a fee that session had been paid for would be restored and
    billed again (CodeRabbit, 14 Nov 2026)."""
    if not customer_id:
        return []
    listing = client.v1.checkout.sessions.list(params={"customer": customer_id, "limit": 100})
    return [_as_dict(s) for s in _every(listing)
            if ((_as_dict(s).get("metadata") or {}).get("dunning_fee_claim") == token)]


async def _release(db, claim: Dict[str, Any]) -> None:
    await db.subscriptions.update_one(
        {"stripe_subscription_id": claim["subscription_id"], "dunning_fee_checkout_session_id": claim["token"]},
        {"$set": {"dunning_fee_checkout_session_id": claim["previous"]}})


async def attach_checkout_fee(db, claim: Dict[str, Any], session_id: str) -> bool:
    """The session carrying the fee line was created: the debt's row points at it. False when the claim was
    recovered by another request meanwhile; the caller then expires the session and hands out nothing."""
    attached = await db.subscriptions.update_one(
        {"stripe_subscription_id": claim["subscription_id"], "dunning_fee_checkout_session_id": claim["token"]},
        {"$set": {"dunning_fee_checkout_session_id": session_id, "dunning_fee_owed_cents": claim["owed"]}})
    return attached.matched_count == 1


async def release_checkout_fee(db, claim: Dict[str, Any], *, client) -> bool:
    """Creating the session failed after the claim: the fee goes back exactly as it was. A pending item this
    claim deleted is created again, once; a fee moved from an expired session stays with that session. If
    putting it back fails, the claim is left as it is, marked held, and recovered once it is abandoned; the
    answer is then False, so the caller says what the held claim says (review of Phase A, S3), never "try again
    in a moment" for the 15 minutes until the recovery."""
    try:
        if claim.get("deleted_item"):
            await _restore_and_record(db, client, claim["subscription_id"], claim["token"],
                                      {"dunning_fee_checkout_session_id": claim["previous"]},
                                      customer=claim["customer"], amount=claim["owed"], currency=claim["currency"])
        else:
            await _release(db, claim)
    except Exception as error:
        logger.warning("dunning: the fee claim on subscription %s could not be released (%s); held, and recovered "
                       "once abandoned", claim["subscription_id"], type(error).__name__)
        try:
            await _mark_claim_held(db, claim["subscription_id"], claim["token"])
        except Exception:
            logger.error("dunning: the fee claim on subscription %s could not be marked held either",
                         claim["subscription_id"], exc_info=True)
        return False
    return True


END_CHECK_PENDING = "dunning_end_check_pending"   # on the row: its end was stored and its end check has not yet run


async def mark_end_check_pending(db, subscription_id: Optional[str]) -> None:
    """Before a write that stores an end for a row that has not ended: its end check (``record_subscription_ended``)
    is now owed, and stays owed until it has run, so an operator resync whose check failed after that write runs it
    again (CodeRabbit, 15 Nov 2026). Only on a row not already ended: a row cancelled before #960 never gets it, so
    the forward-only rule of 3 Nov stands (the lead's ruling, 18 Nov 2026: it records a pending check and moves no
    status backward)."""
    if not subscription_id:
        return
    await db.subscriptions.update_one(
        {"stripe_subscription_id": subscription_id, "status": {"$nin": sorted(_ENDED_STATUSES)}},
        {"$set": {END_CHECK_PENDING: True}})


async def record_subscription_ended(db, subscription_id: str, *, now: Optional[datetime] = None) -> None:
    """The end check, then the pending mark (``mark_end_check_pending``) cleared: it has run, whatever it found. A
    check that raises leaves the mark, so the next resync runs it again."""
    await _check_subscription_ended(db, subscription_id, now=now)
    await db.subscriptions.update_one({"stripe_subscription_id": subscription_id, END_CHECK_PENDING: True},
                                      {"$set": {END_CHECK_PENDING: False}})


async def _check_subscription_ended(db, subscription_id: str, *, now: Optional[datetime] = None) -> None:
    """The cancel of a subscription that was past due (#960; lead rulings 2 and 3 Nov): cancelling is no way
    out of a debt. Decided on invoice facts, so the order of the webhooks does not matter: if its invoices and
    fee are already settled (an invoice.paid processed first), its dunning ends and its barn is lifted;
    otherwise it is marked ended-owing, and only marked subscriptions count as debts (forward-only: one that
    ended before this code is not). Only the barn's own plan owes for it (``_bills_barn``): a personal plan
    attached to a facility is never marked. Called from the cancel webhook and the operator resync of an
    ended subscription, never the tick."""
    sub = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id}, {"_id": 0})
    if (not sub or is_store_managed(sub) or (sub.get("status") or "").lower() not in _ENDED_STATUSES
            or (sub.get("dunning_stage") or STAGE_NONE) == STAGE_NONE):
        return
    if not await _bills_barn(db, sub):
        return
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    if await _debt_settled(db, sub) and await _settle(db, sub, now_iso):
        return
    if not sub.get("dunning_ended_owing"):
        # Not settled, or judged settled and the settle did not commit: its fee is being assessed (the settle does
        # not commit over that reservation), or the row changed while Stripe was read. Either way it is marked, so
        # the tick comes back for it. Left unmarked it would be nobody's: a cancelled row no sync advances and no
        # settle selects, its fee never assessed and its barn's stage never lifted (independent review, 13 Nov
        # 2026). Never over a row that has been settled since (its stage is "none").
        await db.subscriptions.update_one(
            {"stripe_subscription_id": subscription_id, "dunning_stage": {"$ne": STAGE_NONE}},
            {"$set": {"dunning_ended_owing": True, "dunning_ended_owing_at": now_iso, "dunning_checked_at": now_iso}})


def _checkout_fee_for(invoice: Dict[str, Any]) -> Optional[str]:
    """The ended subscription whose fee a re-subscribe Checkout carried (``dunning_fee_for`` in the new
    subscription's metadata), when this is that subscription's first invoice and it is paid. Whether the fee
    itself was paid in full is then decided by ``_checkout_fee_status`` on the session, the same check the
    tick makes, so both paths apply one rule."""
    if invoice.get("billing_reason") != "subscription_create" or invoice.get("status") != "paid":
        return None
    details = (invoice.get("parent") or {}).get("subscription_details") or invoice.get("subscription_details") or {}
    return (details.get("metadata") or {}).get("dunning_fee_for") or None


async def _checkout_fee_paid(db, subscription_id: str) -> bool:
    row = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id},
                                          {"_id": 0, "dunning_fee_checkout_session_id": 1, "dunning_fee_owed_cents": 1}) or {}
    session_id = row.get("dunning_fee_checkout_session_id")
    if not session_id or session_id.startswith(_FEE_CLAIMING):
        return False
    try:
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        return await asyncio.to_thread(_checkout_fee_status, client, session_id, _fee_owed(row)) == "paid"
    except Exception as error:
        logger.warning("dunning: the fee session of subscription %s could not be read (%s); the tick checks it "
                       "again", subscription_id, type(error).__name__)
        return False


async def record_fee_checkout_completed(db, subscription_id: str, *, now: Optional[datetime] = None) -> None:
    """A fee-only Checkout (mode=payment, no invoice) completed: the same paid-in-full check, then the debt."""
    if await _checkout_fee_paid(db, subscription_id):
        await db.subscriptions.update_one({"stripe_subscription_id": subscription_id}, {"$set": {
            "dunning_fee_paid_at": (now or datetime.now(timezone.utc)).isoformat()}})
    await settle_if_paid(db, subscription_id, now=now)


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
            # Only while the row still names an item that was on this invoice. Each debt has its own fee item
            # (``FEE_FOR_EACH_DEBT``): a sync that reserved a later debt's fee between the read above and this
            # write has reset the fee fields, and that fee is not the one this invoice paid (CodeRabbit, 14 Nov).
            await db.subscriptions.update_one(
                {"stripe_subscription_id": row["stripe_subscription_id"], "dunning_fee_invoice_item_id": {"$in": sorted(items)}},
                {"$set": {"dunning_fee_paid_at": now_iso}})
            check.add(row["stripe_subscription_id"])
    fee_for = _checkout_fee_for(invoice)
    if fee_for and await _checkout_fee_paid(db, fee_for):
        await db.subscriptions.update_one({"stripe_subscription_id": fee_for}, {"$set": {"dunning_fee_paid_at": now_iso}})
        check.add(fee_for)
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
        # Already settled. If the lift that followed it failed, it is still owed (#960 finding 4).
        await _lift_owed(db, subscription_id, raise_errors=False)
        return False
    settled = await _debt_settled(db, sub)
    now_iso = (now or datetime.now(timezone.utc)).isoformat()
    await db.subscriptions.update_one({"stripe_subscription_id": subscription_id},
                                      {"$set": {"dunning_checked_at": now_iso}})
    return settled and await _settle(db, sub, now_iso)


async def _settle(db, sub: Dict[str, Any], now_iso: str) -> bool:
    """Ends the debt only if the row still reads as it did when the debt was judged, and lifts the barn only
    then. A claim landing while Stripe was read deletes the item and sets the marker, and that deleted item
    would otherwise read as forgiven (#960 round 10)."""
    subscription_id = sub["stripe_subscription_id"]
    reserved = sub.get("dunning_fee_assessing")
    if (isinstance(reserved, dict) and reserved.get("debt") == str(sub.get("dunning_started_at"))
            and not sub.get("dunning_fee_cents") and not sub.get("dunning_fee_paid_at")):
        # This debt's fee is being assessed (#960 finding 6): the stage was reached first, the fee is assessed, and
        # the debt is not settled until the fee is paid. The sync that records the fee runs this check again.
        # Only while a fee is still to be assessed: once one is recorded, or support has marked it paid (the
        # waiver for a fee that cannot be assessed), no sync takes the reservation over any more, and a settle
        # held by it would be held for good (independent review, 13 Nov 2026).
        return False
    settled = await db.subscriptions.update_one(
        {"stripe_subscription_id": subscription_id,
         "dunning_ended_owing": True if sub.get("dunning_ended_owing") else {"$in": [None, False]},
         # As read: a reservation taken while Stripe was read stops this settle. One left by an earlier debt of
         # this subscription is not this debt's, and goes with it.
         "dunning_fee_assessing": reserved or {"$in": [None]},
         "dunning_fee_checkout_session_id": sub.get("dunning_fee_checkout_session_id") or {"$in": [None]},
         "dunning_fee_invoice_item_id": sub.get("dunning_fee_invoice_item_id") or {"$in": [None]}},
        {"$set": {"dunning_stage": STAGE_NONE, "dunning_started_at": None, "dunning_read_only": False,
                  "dunning_restored_at": now_iso, "dunning_ended_owing": False, "dunning_settled_at": now_iso,
                  "dunning_fee_assessing": None, "dunning_fee_assess_failures": 0,
                  "dunning_fee_assess_failed_at": None,
                  # The lift is owed from this write on (#960 finding 4): were it to fail, nothing else would
                  # select this row again, and a barn that has paid would stay restricted.
                  "dunning_lift_pending": True}})
    if settled.matched_count != 1:
        return False
    await _lift_owed(db, subscription_id, raise_errors=True)
    return True


LIFT_ALERT_AFTER = 2   # failed lifts of one settled debt before support is told (routes/admin_portal/alerts.py)


async def _lift_owed(db, subscription_id: str, *, raise_errors: bool, fence: Optional[Dict[str, Any]] = None) -> bool:
    """Lifts the barn of a settled subscription whose lift is still owed, and clears the mark only once the lift
    has returned. Run by the settle itself, by a retry that finds the debt already settled, and by every tick, so
    a lift that failed is tried again within the hour. It is safe to repeat: ``_relift_barn`` decides from what is
    stored (the barn's pointer, what else is owed) and writes fixed values.

    A failure is an error each time, naming the subscription and the barn; from the second one on the row carries
    ``dunning_lift_failed_at``, which the admin alerts list as ``paid_barn_still_restricted``.

    ``fence``: a final-notice correction's (FF-44-AC001). Its lift whose holder's stage could not be put back, or whose
    write was refused, is not done: the mark that says the lift is owed stays (the tick makes it), and False is
    returned so the correction keeps its own mark too. Without a fence it is as before."""
    row = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id, "dunning_lift_pending": True},
                                          {"_id": 0})
    if not row:
        return False
    account = held_account(row)   # the barn the debt went to with a moved plan, else its own account (#960 R1)
    try:
        done = await _relift_barn(db, account, settled=row, settled_id=subscription_id, fence=fence)
    except Exception:
        failures = _count(row.get("dunning_lift_failures")) + 1
        logger.error("dunning: the lift of barn %s after subscription %s was settled failed (failure %d); the barn "
                     "has paid and may still be restricted", account, subscription_id, failures,
                     exc_info=True)
        stamp: Dict[str, Any] = {"dunning_lift_failures": failures}
        if failures >= LIFT_ALERT_AFTER and not row.get("dunning_lift_failed_at"):
            stamp["dunning_lift_failed_at"] = datetime.now(timezone.utc).isoformat()
        try:
            await db.subscriptions.update_one(
                {"stripe_subscription_id": subscription_id, "dunning_lift_pending": True}, {"$set": stamp})
        except Exception:
            logger.error("dunning: the failed lift of barn %s (subscription %s) could not be recorded",
                         account, subscription_id, exc_info=True)
        if raise_errors:
            raise
        return False
    if fence is not None and done is False:
        return False
    await db.subscriptions.update_one(
        {"stripe_subscription_id": subscription_id, "dunning_lift_pending": True},
        {"$set": {"dunning_lift_pending": False, "dunning_lift_failures": 0, "dunning_lift_failed_at": None}})
    return True


async def _relift_barn(db, barn_id: Optional[str], *, settled: Dict[str, Any], settled_id: str,
                       fence: Optional[Dict[str, Any]] = None) -> bool:
    """After a debt is settled, if nothing else is owed: lift the barn when the subscription it points at
    now is active (a re-subscribe; checked here, whatever order the webhooks arrived in), or when no live
    subscription holds it (no pointer, or a pointer to one that ended), whichever subscription it let go
    last. When the subscription it points at is itself past due, the barn shows that one's own stage again.

    Returns whether the barn is as that leaves it. False only when the holder's stage could not be put back (every
    attempt lost) or, for a final-notice correction (``fence``), a write was refused because a newer corrector holds
    the barn. The settle's own path ignores it, as before; a correction keeps its mark."""
    if not barn_id:
        return True
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "subscription_id": 1, **{key: 1 for key in fence or {}}})
    if barn is not None and not _fence_holds(barn, fence):
        return False
    pointer = (barn or {}).get("subscription_id")
    holder = pointer and await db.subscriptions.find_one({"stripe_subscription_id": pointer, "barn_id": barn_id},
                                                         {"_id": 0})
    holder_status = ((holder or {}).get("status") or "").lower()
    if holder and holder_status in _RECOVERED_STATUSES:
        owner, owner_id = holder, pointer
    elif holder and holder_status in _DELINQUENT_STATUSES:
        if not await _still_owed_elsewhere(db, barn_id, pointer):
            return await _put_back_holders_stage(db, barn_id, pointer, fence=fence)
        return True
    else:
        # No live holder (#960 review): e.g. a re-subscribe that has since ended too. Nothing else re-checks
        # this barn, so the settle lifts it once nothing else is owed.
        if await _still_owed_elsewhere(db, barn_id, settled_id):
            return True
        lifted = await db.barns.update_one(
            {"id": barn_id, **_fence_query(fence), "$or": [{"dunning_read_only": True}, {"dunning_restricted": True},
                                                           {"dunning_stage": {"$in": list(_STAGE_ORDER[1:])}}]},
            {"$set": {"dunning_read_only": False, "dunning_restricted": False, "dunning_stage": STAGE_NONE}})
        if lifted.matched_count == 1:
            await db.subscriptions.update_one({"stripe_subscription_id": settled_id},
                                              {"$addToSet": {"pending_emails": "dunning_restored"}})
        return await _fence_still_holds(db, barn_id, fence)
    if await _still_owed_elsewhere(db, barn_id, owner_id):
        return True
    if await _lift_read_only(db, owner, owner_id, barn_id, paid=True, fence=fence):
        await db.subscriptions.update_one({"stripe_subscription_id": owner_id},
                                          {"$addToSet": {"pending_emails": "dunning_restored"}})
    return await _fence_still_holds(db, barn_id, fence)


async def _put_back_holders_stage(db, barn_id: str, pointer: str, *, fence: Optional[Dict[str, Any]] = None) -> bool:
    """The barn shows the stage of the past-due plan it points at again, once the debt that held it is settled. By
    the compare-and-set ``_stamp_barn`` uses: the barn's mirrors are read before the holder, and written only if they
    are unchanged, so a stamp of the holder's own sync landing in between is never written over (CodeRabbit, 15 Nov
    2026: the write's filter was the barn id alone, and could put back warning over restricted). The holder is read
    again after the write too: a sync whose stamp wrote the values the barn already showed (restricted by the debt
    just settled) leaves the mirrors as they were, and only the holder's own row shows it moved. A holder no longer
    past due is left to its own path. After ``BARN_STAMP_ATTEMPTS`` it is logged as an error, never passed over.
    True once the barn shows the holder's stage (or there is nothing to put back); False when every attempt lost,
    so a caller with durable work to retire keeps it (FF-44-AC001, the lead's round of 5 Dec 2026). With a
    correction's ``fence`` every write also requires it, and a refused one returns False at once."""
    holder_query = {"stripe_subscription_id": pointer, "barn_id": barn_id}
    for _ in range(BARN_STAMP_ATTEMPTS):
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, **{key: 1 for key in (*_BARN_MIRRORS, *(fence or {}))}})
        holder = await db.subscriptions.find_one(holder_query, {"_id": 0})
        if barn is None or not holder or (holder.get("status") or "").lower() not in _DELINQUENT_STATUSES:
            return True
        if not _fence_holds(barn, fence):
            return False
        stage, read_only = holder.get("dunning_stage") or STAGE_NONE, bool(holder.get("dunning_read_only"))
        as_read = {key: (barn[key] if key in barn else {"$exists": False}) for key in _BARN_MIRRORS}
        written = await db.barns.update_one({"id": barn_id, **as_read, **_fence_query(fence)}, {"$set": {
            "dunning_restricted": stage == STAGE_RESTRICTED, "dunning_stage": stage, "dunning_read_only": read_only}})
        if not written.matched_count:
            continue
        now = await db.subscriptions.find_one(holder_query, {"_id": 0, "dunning_stage": 1, "dunning_read_only": 1}) or {}
        if ((now.get("dunning_stage") or STAGE_NONE), bool(now.get("dunning_read_only"))) == (stage, read_only):
            return True
    logger.error("dunning: the stage of barn %s could not be put back to its plan %s's in %d attempts; the plan's "
                 "stage changed each time", barn_id, pointer, BARN_STAMP_ATTEMPTS)
    return False


async def _barn_now_paid(db, barn_id: Optional[str], sub: Dict[str, Any], subscription_id: str) -> bool:
    """Whether a subscription that just paid in full clears the barn: it is the barn's own plan (whichever
    of its own plans the barn points at now) and nothing else is still owed."""
    return bool(barn_id) and await _bills_barn(db, sub) and not await _still_owed_elsewhere(db, barn_id, subscription_id)


async def _lift_on_recovery(db, barn_id: Optional[str], sub: Dict[str, Any], subscription_id: str, *,
                            own: bool, fence: Optional[Dict[str, Any]] = None) -> bool:
    """What a plan that has just been paid writes to the account it stamps. True when nothing else is owed there:
    the account is lifted, or has no row to lift.

    Lifted only as it was read (the compare-and-set ``_stamp_barn`` uses). Since a debt left on a person's own
    account can hold the barn they created, two subscriptions write one barn: this plan's recovery can find nothing
    owed, and the barn's own plan fall behind and stamp the barn before the lift is written. An unconditional lift
    then cleared that stamp, and that plan's later syncs at an unchanged stage never put it back (final independent
    review, 22 Nov 2026). When the barn changed, it is read and judged again. And what is owed is asked once more
    after the lift is written: a stamp that wrote the values the barn already showed (the other plan at the same
    stage) leaves the mirrors as they were read, and only the rows show that something is owed now.

    Not lifted because something else is owed: if that is the plan the barn points at, past due, and nothing but it,
    the barn shows that plan's own stage (``_put_back_holders_stage``, as ``_relift_barn`` does when an ended debt
    is settled). Otherwise the barn kept this plan's stage, which may be the higher one, with nothing to lower it
    until the other plan's stage next changed (the same review, blocking). Only for a plan that bills the account
    (``own``): a personal plan attached to a facility writes nothing there.

    With ``fence`` (a final-notice correction, FF-44-AC001) every barn write also requires it, and the return says
    whether the account is put right: lifted, or not lifted only because something else is owed, with the holder's
    stage put back where that is due. False when a write was refused, every attempt lost, or the holder's stage could
    not be put back, so the correction keeps its mark (the lead's round, 5 Dec 2026). Without a fence (payment and
    settlement) it is exactly as before: True only when lifted."""
    for _ in range(BARN_STAMP_ATTEMPTS):
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "subscription_id": 1, **{
            key: 1 for key in (*_BARN_MIRRORS, *(fence or {}))}}) if barn_id else None
        if barn is not None and not _fence_holds(barn, fence):
            return False
        if not await _barn_now_paid(db, barn_id, sub, subscription_id):
            pointer = (barn or {}).get("subscription_id")
            if own and pointer and pointer != subscription_id and not await _still_owed_elsewhere(db, barn_id, pointer):
                restored = await _put_back_holders_stage(db, barn_id, pointer, fence=fence)
                return fence is not None and restored
            return fence is not None
        if barn is None:
            return True
        as_read = {key: (barn[key] if key in barn else {"$exists": False}) for key in _BARN_MIRRORS}
        lifted = await db.barns.update_one({"id": barn_id, **as_read, **_fence_query(fence)}, {"$set": {
            "dunning_restricted": False, "dunning_read_only": False, "dunning_stage": STAGE_NONE}})
        if lifted.matched_count and await _barn_now_paid(db, barn_id, sub, subscription_id):
            return True
    logger.error("dunning: barn %s could not be lifted after subscription %s was paid, in %d attempts; another writer "
                 "changed it each time", barn_id, subscription_id, BARN_STAMP_ATTEMPTS)
    return False


async def _lift_read_only(db, sub: Dict[str, Any], subscription_id: str, barn_id: Optional[str], *,
                          paid: bool = False, fence: Optional[Dict[str, Any]] = None) -> bool:
    """FF-35-R006: clear read-only when the subscription that set it ended, or a new active one holds the
    barn. ``dunning_read_only`` is read only while the switch is on, so it is cleared whatever the switch;
    ``dunning_restricted`` is lifted here only while read-only replaces the day-60 block (with the switch
    off it keeps its existing behaviour). The barn's stage goes back to none with them, so the past-due
    banner does not outlive the subscription, except on a barn whose day-60 restriction stays (switch
    off), where the banner still explains the block. ``paid`` (an active or trialing subscription now holds
    the barn, a re-subscribe, with nothing still owed on another) lifts everything whatever the switch, so a
    barn restricted at day 60 that re-subscribed is no longer left blocked. Writes nothing for a barn with
    nothing to lift; returns whether the barn had anything lifted. ``fence``: a final-notice correction's, required
    by each barn write (``_relift_barn``)."""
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
        lifted = (await db.barns.update_one({"id": barn_id, **_fence_query(fence), **scope},
                                            {"$set": fields})).matched_count == 1
        if not read_only_enabled():
            # A barn whose restriction stays still has a read-only flag left from while the switch was on
            # cleared (the gate ignores it while off; this keeps it from returning when switched on).
            await db.barns.update_one({"id": barn_id, **_fence_query(fence), "dunning_restricted": True,
                                       "dunning_read_only": True}, {"$set": {"dunning_read_only": False}})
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
    # The account this subscription's stage is stamped on and lifted from: the barn its debt went to with a moved
    # plan, else the account its row is filed on (#960 R1). Whose plan it is stays judged from the row (``_bills_barn``).
    barn_id = held_account(sub)
    # FF-44-AC001: the two fields that decide that account, as this pass read them. The final notice's intent, its
    # barn stamp and its handoff all apply only while they are unchanged (a plan moved to a new barn in the same
    # period is the new account's to finish).
    subject = _billing_subject(sub)
    # Cancelling does not stop the clock (#960 review): an ended-owing debt keeps advancing on its original
    # dunning_started_at, through the fee and the day-60 restriction, until it is settled.
    ended_owing = status in _ENDED_STATUSES and bool(sub.get("dunning_ended_owing"))

    # Recovery is judged with the row as stored, not the caller's status alone (CodeRabbit, #960): events for one
    # subscription are not serialized, and an "active" update handled around a delete would otherwise clear the
    # clock of a debt that has ended owing. A stored ended row falls through to the cases below.
    stored_status = (sub.get("status") or "").strip().lower()
    if status in _RECOVERED_STATUSES and stored_status not in _ENDED_STATUSES:
        if old_stage == STAGE_NONE and sub.get(HOLDS_BARN_FIELD):
            # A plan left on a person's own account, paid again: its recovery was stored (below) and the lift of the
            # barn it held did not finish, so the event came again. The row names the barn until that lift is made
            # (independent review of round five: cleared with the stage, the redelivery lifted the person's own
            # account and the barn stayed held). Lifted now by recovery's rule, and the hold ends.
            if await _lift_on_recovery(db, barn_id, sub, subscription_id, own=await _bills_barn(db, sub)):
                await db.subscriptions.update_one({"stripe_subscription_id": subscription_id},
                                                  {"$addToSet": {"pending_emails": "dunning_restored"}})
            await _end_hold(db, sub, subscription_id)
            return {"changed": False, "old_stage": old_stage, "new_stage": STAGE_NONE}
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
                # A fee that was failing to assess is no longer anyone's to chase: the debt is over. Without this
                # a paid-up plan stayed on support's list for good (second independent review, 13 Nov 2026).
                "dunning_fee_assess_failures": 0, "dunning_fee_assess_failed_at": None,
                # A dead reservation goes too. A live one is a sync inside its Stripe call right now: it stays, so
                # that sync's own write can record the item it is about to hold, as before.
                **({} if _reservation_is_live(sub.get("dunning_fee_assessing"), now) else {"dunning_fee_assessing": None}),
            }},
        )
        own = await _bills_barn(db, sub)
        # Only the barn's own plan lifts its restriction, and not while another of its debts stands.
        cleared = await _lift_on_recovery(db, barn_id, sub, subscription_id, own=own)
        if cleared or not own:
            # "You're all set": a personal plan always; the barn's own plan only when no old debt keeps the
            # barn restricted.
            await db.subscriptions.update_one(
                {"stripe_subscription_id": subscription_id},
                {"$addToSet": {"pending_emails": "dunning_restored"}},
            )
        await _end_hold(db, sub, subscription_id)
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

    # The reinstatement fee (#960 findings 5 and 6). The policy: the stage was reached first, the fee is assessed,
    # and the debt is not settled until the fee is paid. It is reserved in the write that saves the stage, so no
    # settle can commit between the stage and the fee (``_settle`` does not commit over this debt's reservation);
    # and a reservation that stands is taken up again, so a sync whose assessment failed is finished by a later
    # one. Forward-only: see ``_fee_to_assess``.
    debt = str(dunning_started_at)
    reservation = _fee_reservation(sub, debt, now) if _fee_to_assess(sub, old_stage, new_stage, debt) else None
    fee_only = new_stage == old_stage and not set_doc      # nothing to write but the reservation, if there is one
    if fee_only and reservation is None:
        if new_stage == STAGE_FINAL_NOTICE and _own_pending_notice(sub):
            # FF-44-AC001: the pass that reached final notice stopped before its notice was queued. Recovered here,
            # before the unchanged-stage return, on this subscription and the period this pass read only.
            await _recover_final_notice(db, sub, subscription_id, period=sub.get("dunning_started_at"), subject=subject,
                                        barn_id=barn_id, switched_on=switched_on, read_only=read_only, now=now)
        return {"changed": False, "old_stage": old_stage, "new_stage": new_stage}
    if stage_index(new_stage) < stage_index(old_stage):
        # Never rewind a stage from a stray/duplicate webhook — only the
        # tick and the explicit recovery path above move things backward.
        new_stage = old_stage

    if not fee_only:
        set_doc["dunning_stage"] = new_stage
        set_doc["dunning_last_transition_at"] = now_iso

    # FF-44-AC001: the pass that first takes this period into final notice records the notice's intent in the same
    # write as the stage, and that write applies only to the row as this pass read it (its stage, period and status):
    # a stale worker cannot put a row that recovered or moved on meanwhile back at final notice, nor mint an intent
    # for it. Only this write is fenced; every other stage write is as before. (A plan moved to another barn in the
    # same period keeps its stage and intent: the barn stamp and the handoff are bound to the account, below.)
    mints_notice = (not fee_only and new_stage == STAGE_FINAL_NOTICE and old_stage != STAGE_FINAL_NOTICE
                    and email_key_for_stage(STAGE_FINAL_NOTICE) is not None)
    # A same-stage pass with something else to write whose period's notice is still pending recovers it below.
    recovers_notice = new_stage == old_stage == STAGE_FINAL_NOTICE and _own_pending_notice(sub)
    fence: Dict[str, Any] = {}
    if mints_notice:
        set_doc.update({FINAL_NOTICE_PERIOD: dunning_started_at, FINAL_NOTICE_STATE: NOTICE_PENDING,
                        FINAL_NOTICE_STATE_AT: now_iso,
                        **({FINAL_NOTICE_HELD_REASON: None} if sub.get(FINAL_NOTICE_HELD_REASON) is not None else {})})
        fence = {"dunning_stage": _as_read(sub.get("dunning_stage")),
                 "dunning_started_at": _as_read(sub.get("dunning_started_at")),
                 "status": _as_read(sub.get("status"))}
    elif recovers_notice:
        # The same-stage write (the read-only flag, with the stage and its time) applies only to the row as this pass
        # read it: the period's pending intent, the stage, the status and the billing account. A payment, a newer
        # period, another stage or a move that wins just before it is never written over (both HOLDs on 8d2a24a2).
        fence = {FINAL_NOTICE_PERIOD: dunning_started_at, FINAL_NOTICE_STATE: NOTICE_PENDING,
                 "dunning_started_at": dunning_started_at, "dunning_stage": STAGE_FINAL_NOTICE,
                 "status": _as_read(sub.get("status")), "dunning_ended_owing": _as_read(sub.get("dunning_ended_owing")),
                 **_subject_query(subject)}

    owing_only = {"dunning_ended_owing": True} if ended_owing else {}
    row = {"stripe_subscription_id": subscription_id, **owing_only}
    written = None
    if reservation is not None:
        # One write: the stage and the reservation, on the reservation as read and on no fee being recorded.
        written = await db.subscriptions.update_one(
            {**row, **fence, "dunning_fee_cents": sub.get("dunning_fee_cents") or {"$in": [None, 0]},
             "dunning_fee_paid_at": sub.get("dunning_fee_paid_at") or {"$in": [None]},
             "dunning_fee_assessing": sub.get("dunning_fee_assessing") or {"$in": [None]}},
            # From here the fee fields are this debt's. Anything in them was an earlier debt's (were it this
            # one's, no fee would be due: ``_fee_on_record``), and goes, so every later check on them (recorded?
            # marked paid? which item?) is about this debt without knowing of the others.
            # Only a field the row holds is written: a first debt's row has none of them, and stays without them
            # (readers and tests tell "never set" from "set" by the key).
            {"$set": {**set_doc, "dunning_fee_assessing": reservation, FEE_DEBT_FIELD: debt,
                      **{field: None for field in ("dunning_fee_cents", "dunning_fee_invoice_item_id", "dunning_fee_paid_at")
                         if sub.get(field) is not None}}})
        if written.matched_count != 1:
            reservation = None   # another sync holds it, the fee is recorded, or the debt was settled meanwhile
    if reservation is None:
        if fee_only:
            return {"changed": False, "old_stage": old_stage, "new_stage": new_stage}
        written = await db.subscriptions.update_one({**row, **fence}, {"$set": set_doc})
    if ended_owing and written.matched_count != 1:
        # Settled while this tick was running: nothing to advance, and the barn is not stamped again.
        return {"changed": False, "old_stage": old_stage, "new_stage": STAGE_NONE}
    if (mints_notice or recovers_notice) and written.matched_count != 1:
        # The row changed after this pass read it (paid, settled, or moved on by another writer): this pass's stage is
        # stale. Nothing is stamped and no notice is queued; the writer that changed the row did its own work.
        return {"changed": False, "old_stage": old_stage, "new_stage": await _stage_now(db, subscription_id)}

    fee_recorded = reservation is not None and await _record_reserved_fee(
        db, sub, reservation, now_iso=now_iso, stage=new_stage)

    if reservation is not None and not ended_owing and await _stage_now(db, subscription_id) != new_stage:
        # The fee's Stripe call takes time, and the stage was written before it. A plan that recovered meanwhile
        # (or a later sync) has written its own stage, and has lifted or stamped the barn itself: this sync's
        # stage is stale. Stamped now it would put a paid barn back under restriction, with a subscription at
        # stage "none" that no tick selects again (CodeRabbit, 14 Nov 2026). Its stage email is not sent either.
        logger.info("dunning: subscription %s changed stage while its fee was being assessed; the barn is left "
                    "as that change left it", subscription_id)
        return {"changed": True, "old_stage": old_stage, "new_stage": await _stage_now(db, subscription_id)}

    if barn_id and not (mints_notice or recovers_notice) and await _bills_barn(db, sub):
        # A pass that first reaches final notice, or recovers its period's pending notice, stamps the barn in
        # ``_recover_final_notice`` instead: under a mark, confirmed by a fresh read before its notice is handed off,
        # and put right if the subscription moved on.
        # Only the barn's own plan mirrors its stage there (an ended-owing one too: a newer plan's clock
        # started later, so its stage is never ahead of this debt's); a personal plan attached to a
        # facility never restricts the facility.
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
        await _stamp_barn(db, barn_id, subscription_id, stamp, new_stage=new_stage, switched_on=switched_on,
                          read_only=read_only)
        if ended_owing and await db.subscriptions.find_one(
                {"stripe_subscription_id": subscription_id, "dunning_ended_owing": True}, {"_id": 1}) is None:
            # Settled between the write above and this stamp: the settle's lift is not overwritten. That settle's
            # own mark was cleared when its lift returned, so the mark is set again before this one: if this lift
            # fails it is owed like any other and the tick re-runs it (#960 finding 4).
            await db.subscriptions.update_one(
                {"stripe_subscription_id": subscription_id, "dunning_ended_owing": {"$in": [None, False]}},
                {"$set": {"dunning_lift_pending": True}})
            await _lift_owed(db, subscription_id, raise_errors=True)
        elif not ended_owing and new_stage != STAGE_NONE and await _stage_now(db, subscription_id) == STAGE_NONE:
            # Recovered between the check above and the stamp: the same case, a moment later. Recovery's own
            # lift ran before this stamp and was overwritten by it, so it is made again, by recovery's rule.
            latest = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id}, {"_id": 0}) or sub
            await _lift_on_recovery(db, barn_id, latest, subscription_id, own=True)
            return {"changed": True, "old_stage": old_stage, "new_stage": STAGE_NONE}

    if new_stage != old_stage:
        email_key = email_key_for_stage(new_stage)
        # The suspended stage's email says a fee was added, so it is queued with the fee (_record_reserved_fee),
        # which is recorded before this point: on a jump straight to restricted both go, the fee's first.
        if mints_notice:
            # FF-44-AC001: the barn stamp, its confirmation, and the key with its handoff marker in one conditional
            # write, for the period and billing account this pass recorded the intent for.
            outcome = await _recover_final_notice(db, sub, subscription_id, period=dunning_started_at, subject=subject,
                                                  barn_id=barn_id, switched_on=switched_on, read_only=read_only,
                                                  now=now)
            if outcome == "moved_on":
                # Paid, settled or moved on around the stamp: the barn was put as that change left it.
                return {"changed": True, "old_stage": old_stage, "new_stage": await _stage_now(db, subscription_id)}
        elif email_key and email_key != FEE_EMAIL:
            await db.subscriptions.update_one(
                {"stripe_subscription_id": subscription_id},
                {"$addToSet": {"pending_emails": email_key}},
            )
    elif recovers_notice:
        # A same-stage pass that had something else to write (the read-only flag): its period's pending intent is
        # recovered, by the same marked stamp, which also writes that flag, and the same confirmation.
        await _recover_final_notice(db, sub, subscription_id, period=sub.get("dunning_started_at"), subject=subject,
                                    barn_id=barn_id, switched_on=switched_on, read_only=read_only, now=now)

    if fee_recorded:
        # The reservation held back any settle that arrived while the fee was being assessed (a payment landing in
        # that moment): it is judged again here, with the fee recorded, so nothing waits for the next tick.
        await settle_if_paid(db, subscription_id, now=now)

    return {"changed": new_stage != old_stage or bool(set_doc), "old_stage": old_stage, "new_stage": new_stage}


async def _stage_now(db, subscription_id: str) -> str:
    """The subscription's stage as stored at this moment."""
    row = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id}, {"_id": 0, "dunning_stage": 1})
    return (row or {}).get("dunning_stage") or STAGE_NONE


def _as_read(value: Any) -> Any:
    """A filter value that matches the field exactly as it was read: missing or null both read as None."""
    return {"$in": [None]} if value is None else value


def _billing_subject(sub: Dict[str, Any]) -> Dict[str, Any]:
    """The two fields that decide which account a subscription's mirrors go to (``held_account``), as read."""
    return {"barn_id": sub.get("barn_id"), HOLDS_BARN_FIELD: sub.get(HOLDS_BARN_FIELD)}


def _subject_query(subject: Dict[str, Any]) -> Dict[str, Any]:
    return {key: _as_read(value) for key, value in subject.items()}


def _same_subject(row: Dict[str, Any], subject: Dict[str, Any]) -> bool:
    return all(row.get(key) == value for key, value in subject.items())


def _own_pending_notice(sub: Dict[str, Any]) -> bool:
    """Whether the row as this pass read it holds a pending final-notice intent for its own current period."""
    period = sub.get("dunning_started_at")
    return (sub.get(FINAL_NOTICE_STATE) == NOTICE_PENDING and period is not None
            and sub.get(FINAL_NOTICE_PERIOD) == period)


def _final_notice_applies(row: Dict[str, Any], period: Any) -> bool:
    """Whether the row's pending final-notice intent is still the notice to send for ``period``, the period the
    pass handing it off started from: the intent and the row's current period are that period, the stage is still
    final notice, and the plan is still delinquent (past due, or ended still owing). A settled row (stage none,
    period cleared), a newer period, a later stage or a store plan is not."""
    status = (row.get("status") or "").strip().lower()
    return (period is not None and row.get(FINAL_NOTICE_PERIOD) == period and row.get("dunning_started_at") == period
            and row.get(FINAL_NOTICE_STATE) == NOTICE_PENDING
            and row.get("dunning_stage") == STAGE_FINAL_NOTICE and not is_store_managed(row)
            and (status in _DELINQUENT_STATUSES or (status in _ENDED_STATUSES and bool(row.get("dunning_ended_owing")))))


async def _read_own_pending_notice(db, subscription_id: str, period: Any,
                                   subject: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The row, read only as the pass's own period's pending intent on the billing account the pass read
    (``period`` and ``subject`` matched in the read itself): a newer period's intent, however eligible, is never this
    pass's to hand off (Finance QA, 5 Dec 2026), and neither is one whose plan has moved to another barn since (the
    independent Finance HOLD, same day). None otherwise."""
    if period is None:
        return None
    row = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id, FINAL_NOTICE_PERIOD: period,
                                           "dunning_started_at": period, FINAL_NOTICE_STATE: NOTICE_PENDING,
                                           **_subject_query(subject)}, {"_id": 0})
    return row if row and _final_notice_applies(row, period) and _same_subject(row, subject) else None


_MARK_IDENTITY = ("barn_id", "period", "at", "token")


def _mark_query(mark: Dict[str, Any]) -> Dict[str, Any]:
    """Matches the stored mark that is exactly ``mark``: the same barn and period, written at the same moment by the
    same pass (its ``token``). A mark another pass wrote for the same barn and period is not this one."""
    return {f"{FINAL_NOTICE_MIRROR}.{key}": mark.get(key) for key in _MARK_IDENTITY}


def _is_mark(stored: Any, mark: Dict[str, Any]) -> bool:
    return isinstance(stored, dict) and all(stored.get(key) == mark.get(key) for key in _MARK_IDENTITY)


def _unclaimed() -> Dict[str, Any]:
    """Matches a row whose mark no corrector has claimed: what a pass's own clear of its mark (its handoff, or
    "waiting") requires, so it never removes a mark a corrector is working on (the lead's round of a2ab22e1)."""
    return {FINAL_NOTICE_CLAIM: {"$in": [None]}}


# The fields of a subscription a final-notice correction decides from. Its mark is retired only by a write that still
# finds them as the correction read them (the lead's round, 5 Dec 2026): a payment, a newer period, a later stage or a
# move that lands while the barn is being put right leaves the mark, and the correction runs again from the new state.
_CORRECTION_SOURCE = ("status", "dunning_stage", "dunning_started_at", "dunning_ended_owing", "dunning_read_only",
                      "barn_id", HOLDS_BARN_FIELD, FINAL_NOTICE_PERIOD, FINAL_NOTICE_STATE)


def _source_as_read(row: Dict[str, Any]) -> Dict[str, Any]:
    return {key: _as_read(row.get(key)) for key in _CORRECTION_SOURCE}


async def _hand_off_final_notice(db, subscription_id: str, *, period: Any, subject: Dict[str, Any], now_iso: str,
                                 mirror: Optional[Dict[str, Any]] = None,
                                 confirmed: Optional[Dict[str, Any]] = None) -> str:
    """FF-44-AC001: hands a pending final notice to the dispatcher, for ``period``: the exact
    ``dunning_started_at`` of the pass that recorded or recovers it, carried in, never taken from a newer row. The
    key goes onto the queue and the intent is marked queued in ONE conditional update of the subscription, which
    applies only to the row as read here: the original subscription, that period (the intent's and the row's), the
    billing account the pass read (``subject``) and, for a barn's plan, the very mark under which this pass stamped
    and confirmed the barn (``mirror``: still stored, not taken over), the stage still final notice, the plan still
    delinquent, the intent still pending, and the queue as read. So a write that commits with its acknowledgement lost
    leaves both the key and the marker, and no later pass queues the occurrence again, even after the dispatcher has
    consumed the key; of two workers recovering the same intent, one write applies; an older period's pass leaves a
    newer period's intent alone; and a pass that read the account a plan has just moved from leaves the notice to the
    new account's pass. A write that fails before it is applied leaves the intent pending for the next pass. The same
    write clears this pass's mark, and only it: the stamp under it stood when the notice went. ``confirmed``: the row
    the barn's access state was confirmed against; its read-only flag is fenced too, so a pass that writes read-only on
    the row after that confirmation (and yields to this pass's mark) leaves the notice for a pass that brings the barn
    to it (the lead's round, 5 Dec 2026).
    The mark must also be unclaimed: once a corrector has claimed it, the corrector retires it (the lead's round
    of a2ab22e1), and the notice waits for a later pass.

    A queue that already holds a final-notice key this intent did not write (an earlier period's, not yet
    dispatched, or one queued before this change) is left exactly as it is: nothing binds that key to this period,
    so the intent is held for scoped review and never marked queued. Returns what happened, for the caller's logs
    and the tests: queued, held, raced (the row changed meanwhile; nothing written), or nothing."""
    key = email_key_for_stage(STAGE_FINAL_NOTICE)
    row = await _read_own_pending_notice(db, subscription_id, period, subject)
    if not row or not key:
        # No intent for this period (a row that reached final notice before this change, another period's, or one
        # already queued or held), or it no longer applies (settled, a later stage, no longer delinquent, moved).
        return "nothing"
    marked = {**_mark_query(mirror), **_unclaimed()} if mirror else {}
    as_read = {"stripe_subscription_id": subscription_id, FINAL_NOTICE_PERIOD: period,
               FINAL_NOTICE_STATE: NOTICE_PENDING, "dunning_started_at": period, "dunning_stage": STAGE_FINAL_NOTICE,
               "status": _as_read(row.get("status")), "dunning_ended_owing": _as_read(row.get("dunning_ended_owing")),
               **_subject_query(subject), **marked,
               **({"dunning_read_only": _as_read(confirmed.get("dunning_read_only"))} if confirmed is not None else {}),
               # A copy of the slot as read, so the fence never follows the stored list.
               "pending_emails": _as_read(list(row["pending_emails"]) if isinstance(row.get("pending_emails"), list)
                                          else row.get("pending_emails"))}
    unmark = {FINAL_NOTICE_MIRROR: None} if mirror else {}
    if key in (row.get("pending_emails") or []):
        held = await db.subscriptions.update_one(as_read, {"$set": {
            FINAL_NOTICE_STATE: NOTICE_HELD, FINAL_NOTICE_STATE_AT: now_iso,
            FINAL_NOTICE_HELD_REASON: "queue_slot_occupied", **unmark}})
        logger.warning("dunning: the final notice of subscription %s (period %s) is held: the queue already holds a "
                       "final-notice key it did not write", subscription_id, period)
        return "held" if held.matched_count == 1 else "raced"
    queued = await db.subscriptions.update_one(as_read, {
        "$addToSet": {"pending_emails": key},
        "$set": {FINAL_NOTICE_STATE: NOTICE_QUEUED, FINAL_NOTICE_STATE_AT: now_iso, **unmark}})
    return "queued" if queued.matched_count == 1 else "raced"


async def _recover_final_notice(db, sub: Dict[str, Any], subscription_id: str, *, period: Any,
                                subject: Dict[str, Any], barn_id: Optional[str], switched_on: bool, read_only: bool,
                                now: datetime) -> str:
    """FF-44-AC001: brings a pending final notice of ``period`` to the dispatcher, on the billing account the pass
    read (``subject``, whose mirrors go to ``barn_id``). Run by the pass that first reaches final notice, and by a
    later pass at final notice whose period's notice is still pending (the pass that reached it stopped before the
    queue write). Nothing here restricts, assesses a fee or sends anything.

    A personal plan attached to a facility never mirrors onto it: its notice is handed off as it is. For the barn's
    own plan the notice goes only over a barn mirror this pass confirmed (independent Finance HOLD, 5 Dec 2026):
    1. the row is read for this period and account; nothing to do if its intent no longer applies;
    2. the barn about to be stamped is marked on the row (``_mark_final_notice_mirror``), by a write fenced on the
       same intent and account, made only where no other pass's mark stands, so a stamp that outlasts the
       subscription's change always leaves a record no other worker retires;
    3. the barn is stamped final notice, as the transition stamps it (kept higher where another debt holds it), by a
       compare-and-set that also requires the barn's ``FINAL_NOTICE_FENCE`` recorded in the mark: a pass whose mark was
       taken over after its lease writes nothing;
    4. the row is read again for this period and account. Paid, settled, moved on or moved to another barn around
       the stamp: the marked barn is put as that change leaves it (``_correct_final_notice_mirror``), and no notice
       is queued;
    5. a fresh read of the barn must show what the mirror imposes: final notice or later, and read-only when this
       pass's policy makes it due or the row read in 4 carries it (the lead's rounds, 5 Dec 2026; a stricter state
       another debt holds also confirms). Whatever the stamp returned, nothing else confirms the mirror; a barn that is
       behind or cannot be read leaves the notice pending for the next pass, and this pass's mark is cleared (the read
       in 4 showed the notice still pending after the stamp, so a payment after it lifts the barn after the stamp)
       unless a corrector has claimed it, which then retires it itself (the lead's round of a2ab22e1);
    6. the one conditional handoff, fenced on the period, the account, this pass's mark (unclaimed) and the row's
       read-only flag as confirmed in 5, which clears the mark."""
    now_iso = now.isoformat()
    if not (barn_id and await _bills_barn(db, sub)):
        return await _hand_off_final_notice(db, subscription_id, period=period, subject=subject, now_iso=now_iso)
    row = await _read_own_pending_notice(db, subscription_id, period, subject)
    if row is None:
        return "nothing"
    mark = await _mark_final_notice_mirror(db, subscription_id, row, period=period, subject=subject,
                                           barn_id=barn_id, now=now)
    if mark is None:
        return "waiting"
    stamp = {"dunning_restricted": False, "dunning_stage": STAGE_FINAL_NOTICE,
             **({"dunning_read_only": read_only} if switched_on else {})}
    await _stamp_barn(db, barn_id, subscription_id, stamp, new_stage=STAGE_FINAL_NOTICE,
                      switched_on=switched_on, read_only=read_only, fence={FINAL_NOTICE_FENCE: mark.get("fence")})
    fresh = await _read_own_pending_notice(db, subscription_id, period, subject)
    if fresh is None:
        await _correct_final_notice_mirror(db, subscription_id, now=now, own=mark)
        return "moved_on"
    if not await _final_notice_mirror_confirmed(db, barn_id, switched_on=switched_on, read_only=read_only, row=fresh):
        logger.warning("dunning: the barn %s of subscription %s does not yet show final notice%s; its final notice "
                       "waits for the next pass", barn_id, subscription_id,
                       " with read-only" if (switched_on and read_only) or fresh.get("dunning_read_only") else "")
        await db.subscriptions.update_one({"stripe_subscription_id": subscription_id, **_mark_query(mark),
                                           **_unclaimed()}, {"$set": {FINAL_NOTICE_MIRROR: None}})
        return "waiting"
    return await _hand_off_final_notice(db, subscription_id, period=period, subject=subject, now_iso=now_iso,
                                        mirror=mark, confirmed=fresh)


async def _final_notice_mirror_confirmed(db, barn_id: str, *, switched_on: bool, read_only: bool,
                                         row: Optional[Dict[str, Any]] = None) -> bool:
    """A fresh read of the barn shows the access state a final-notice mirror imposes: the stage at final notice or
    later and read-only when it is due, either by this pass's policy (the switch on and read-only due) or by the row as
    stored (``row``, read after the stamp). The row's flag counts whatever this pass's switch says (the lead's round, 5
    Dec 2026): a pass with the switch on that wrote read-only on the row and then yielded to this pass's live mark left
    nothing else that would bring the barn to read-only, so the notice waits until a pass whose stamp carries it (or
    one that writes the row back, by its own policy) confirms it. A stricter state another debt holds (a later stage,
    restricted, read-only) also confirms it; a missing barn row never does."""
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "dunning_stage": 1, "dunning_read_only": 1})
    if barn is None or stage_index(barn.get("dunning_stage") or STAGE_NONE) < stage_index(STAGE_FINAL_NOTICE):
        return False
    required = (switched_on and read_only) or bool((row or {}).get("dunning_read_only"))
    return not required or bool(barn.get("dunning_read_only"))


async def _mark_final_notice_mirror(db, subscription_id: str, row: Dict[str, Any], *, period: Any,
                                    subject: Dict[str, Any], barn_id: str, now: datetime) -> Optional[Dict[str, Any]]:
    """Records on the subscription that ``barn_id`` is about to be stamped final notice for ``period``, before the
    stamp: by one write fenced on the period's pending intent, the plan's eligibility as read and the billing account
    as read, so nothing is marked (and nothing stamped) for a row that has moved on. The mark carries this pass's own
    ``token`` and the barn's ``FINAL_NOTICE_FENCE`` as read just before it, which the stamp requires.

    Written only where no mark is stored: a mark another pass holds is never renewed or shared. One within its lease is
    left to its pass (this pass yields: None); an older one, or one left for another barn or period, is taken over by
    ``_correct_final_notice_mirror`` (its writer revoked at the barn, the barn put right), and then this pass marks.
    Returns the mark, or None."""
    for _ in range(2):
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, FINAL_NOTICE_FENCE: 1})
        mark = {"barn_id": barn_id, "period": period, "at": now.isoformat(), "token": uuid4().hex,
                "fence": (barn or {}).get(FINAL_NOTICE_FENCE)}
        fence = {"stripe_subscription_id": subscription_id, FINAL_NOTICE_PERIOD: period, "dunning_started_at": period,
                 FINAL_NOTICE_STATE: NOTICE_PENDING, "dunning_stage": STAGE_FINAL_NOTICE,
                 "status": _as_read(row.get("status")), "dunning_ended_owing": _as_read(row.get("dunning_ended_owing")),
                 **_subject_query(subject), FINAL_NOTICE_MIRROR: {"$in": [None]}}
        if (await db.subscriptions.update_one(fence, {"$set": {FINAL_NOTICE_MIRROR: mark,
                                                               FINAL_NOTICE_CLAIM: None}})).matched_count == 1:
            return mark
        if not await _correct_final_notice_mirror(db, subscription_id, now=now):
            return None
    return None


def _mark_is_live(mark: Dict[str, Any], now: datetime) -> bool:
    """Whether a mark may still be its pass's own: younger than ``FINAL_NOTICE_MIRROR_LEASE``. Unreadable: no."""
    try:
        return now - datetime.fromisoformat(str(mark.get("at")).replace("Z", "+00:00")) < FINAL_NOTICE_MIRROR_LEASE
    except Exception:
        return False


async def _revoke_final_notice_writers(db, barn_id: str, token: Optional[str] = None) -> Dict[str, Any]:
    """Installs a new ``FINAL_NOTICE_FENCE`` at the barn (``token``, or a new one) and returns it as the fence its
    installer's writes require: every final-notice stamp made under a mark that recorded the old one, and every
    corrective write of a corrector that installed an older one, is refused from here on, however late its writer
    resumes."""
    token = token or uuid4().hex
    await db.barns.update_one({"id": barn_id}, {"$set": {FINAL_NOTICE_FENCE: token}})
    return {FINAL_NOTICE_FENCE: token}


async def _correct_final_notice_mirror(db, subscription_id: str, *, now: datetime,
                                       own: Optional[Dict[str, Any]] = None) -> bool:
    """Takes up a final-notice mark and clears it only once nothing its stamp could leave is wrong. ``own`` is the mark
    of the pass calling, which found its subscription moved on just after its stamp; otherwise the stored mark is
    taken up, and left alone while it may still be its pass's own (``_mark_is_live``). True when no mark is left.

    1. The corrector claims the mark: a compare-and-set of ``FINAL_NOTICE_CLAIM`` to its own token, on the mark and
       the claim as read. From then on no other actor removes the mark: an older corrector's retire requires its own
       claim, and a pass's clear of its own mark (its handoff, or "waiting") requires none (the lead's round of
       a2ab22e1: two correctors of one expired mark, or a revoked pass's "waiting" clear, removed the mark while the
       newest corrector's corrective write from a stale read was still on its way, and nothing put it right after).
       A claim never blocks a takeover, so a claimant that stopped leaves a mark the next tick takes up.
    2. It installs that token as its fence at the barn (``_revoke_final_notice_writers``), and only then reads the
       subscription it decides from. The stamp of the mark's writer, and every write of an older corrector, can no
       longer land; one that landed before is what is put right now.
    3. From the row as stored: a notice that still applies, on the account the plan still holds, needs nothing put
       right (its period's recovery stamps and confirms the barn again); otherwise the marked barn is put as the
       subscription's change leaves it (``_put_final_notice_mirror_right``). Every barn write requires the fence; a
       refused one means another corrector's fence replaced it, and this one stops. That is a newer corrector (of
       this mark, or of another plan's mark on the same barn), or an older claimant of this mark whose fence install
       was delayed and landed after this one's. The older claimant is safe only because of the claim check at the top
       of each attempt: it installed its fence before its read, so its read shows the newer claim, and it stops
       without writing (the independent review of 9e830cba, K7).
    4. The mark (and the claim) is retired by a write fenced on the mark, this corrector's claim and the source state
       the correction used (``_CORRECTION_SOURCE``), made after its last corrective write landed: so it finishes only
       once the row it decided from was still current after that write. Otherwise it reads the row again and puts the
       barn right again under its own fence, a bounded number of times.

    A correction that cannot finish (an error, every compare-and-set lost, a holder's stage that could not be put
    back, a refused write, a newer claim, or the source changing every time) leaves the mark for the next pass or
    tick. The mark is gone after this corrector's claim only when a newer claimant retired it: that claimant claimed
    and installed its fence before it read, so every write of this one landed before that read, and it finished from
    a state after them."""
    row = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id}, {"_id": 0})
    mark = own or (row or {}).get(FINAL_NOTICE_MIRROR)
    if not row or not isinstance(mark, dict) or not mark.get("barn_id"):
        return True
    if not _is_mark(row.get(FINAL_NOTICE_MIRROR), mark):
        return True   # cleared or taken over before this corrector wrote anything: nothing of its own to put right
    if own is None and _mark_is_live(mark, now):
        return False
    token = uuid4().hex
    claimed = await db.subscriptions.update_one(
        {"stripe_subscription_id": subscription_id, **_mark_query(mark),
         FINAL_NOTICE_CLAIM: _as_read(row.get(FINAL_NOTICE_CLAIM))}, {"$set": {FINAL_NOTICE_CLAIM: token}})
    if claimed.matched_count != 1:
        # Another corrector claimed the mark first (it finishes, or leaves it for the next tick), or the mark is
        # gone; either way this one wrote nothing.
        row = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id}, {"_id": 0})
        return not (row and _is_mark(row.get(FINAL_NOTICE_MIRROR), mark))
    fence = await _revoke_final_notice_writers(db, mark["barn_id"], token=token)
    row = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id}, {"_id": 0})
    for _ in range(BARN_STAMP_ATTEMPTS):
        if not row or not _is_mark(row.get(FINAL_NOTICE_MIRROR), mark):
            return True   # retired by a newer claimant, which read after every write of this one landed (see above)
        if row.get(FINAL_NOTICE_CLAIM) != token:
            return False  # a newer corrector claimed the mark: stop, even when this one's fence landed last
        if not (_final_notice_applies(row, mark.get("period")) and held_account(row) == mark["barn_id"]):
            if not await _put_final_notice_mirror_right(db, mark["barn_id"], row, subscription_id, fence=fence):
                return False
        retired = await db.subscriptions.update_one(
            {"stripe_subscription_id": subscription_id, **_mark_query(mark), FINAL_NOTICE_CLAIM: token,
             **_source_as_read(row)},
            {"$set": {FINAL_NOTICE_MIRROR: None, FINAL_NOTICE_CLAIM: None}})
        if retired.matched_count == 1:
            return True
        row = await db.subscriptions.find_one({"stripe_subscription_id": subscription_id}, {"_id": 0})
    logger.error("dunning: the barn %s marked by subscription %s could not be put right in %d attempts; the "
                 "subscription changed each time, and the mark is left for the next pass", mark["barn_id"],
                 subscription_id, BARN_STAMP_ATTEMPTS)
    return False


async def _put_final_notice_mirror_right(db, barn_id: str, row: Dict[str, Any], subscription_id: str, *,
                                         fence: Optional[Dict[str, Any]] = None) -> bool:
    """A final-notice stamp on ``barn_id`` may have landed after the subscription changed: the barn is put as that
    change leaves it, from ``row`` (as stored when the correction read it; the caller retires the mark only if it is
    still so). True once it is (or there is nothing to put right). Every barn write requires the correction's
    ``fence``; a refused one is not done.

    - The plan no longer holds this barn (its restriction moved to another account with a barn-plan move, or the
      hold ended): the barn is no longer this subscription's to stamp. It shows what its other debts set
      (``_put_back_holders_stage`` for its own past-due plan), or, owing nothing, is lifted, by compare-and-set; a
      restoration every attempt of which lost is not done.
    - A settled ended debt: its lift is owed again and made (``_lift_owed``), marked before it is made, as the
      transition marks it (#960 finding 4); a holder's stage it could not put back is not done.
    - A paid plan: lifted by recovery's rule (``_lift_on_recovery``); not lifted only because something else is owed
      is done once the holder's stage is put back where that is due; a lift or a restoration every attempt of which
      lost is not (the lead's round, 5 Dec 2026).
    - A newer period or a later stage: the row's own stage is stamped (kept higher where another debt holds it)."""
    if held_account(row) != barn_id:
        return await _put_former_account_right(db, barn_id, subscription_id, fence=fence)
    stage = row.get("dunning_stage") or STAGE_NONE
    status = (row.get("status") or "").strip().lower()
    if stage == STAGE_NONE and status in _ENDED_STATUSES and not row.get("dunning_ended_owing"):
        await db.subscriptions.update_one(
            {"stripe_subscription_id": subscription_id, "dunning_ended_owing": {"$in": [None, False]}},
            {"$set": {"dunning_lift_pending": True}})
        return await _lift_owed(db, subscription_id, raise_errors=True, fence=fence or {})
    if stage == STAGE_NONE:
        return await _lift_on_recovery(db, barn_id, row, subscription_id, own=True, fence=fence or {})
    if await db.barns.find_one({"id": barn_id}, {"_id": 0, "id": 1}) is None:
        return True
    switched_on, row_read_only = read_only_enabled(), bool(row.get("dunning_read_only"))
    return await _stamp_barn(db, barn_id, subscription_id, {
        "dunning_restricted": stage == STAGE_RESTRICTED, "dunning_stage": stage,
        **({"dunning_read_only": row_read_only} if switched_on else {})},
        new_stage=stage, switched_on=switched_on, read_only=row_read_only, fence=fence)


async def _put_former_account_right(db, barn_id: str, subscription_id: str, *,
                                    fence: Optional[Dict[str, Any]] = None) -> bool:
    """A barn this subscription no longer holds, stamped final notice from a read made while it did. Decided from
    what is stored, never from this subscription: if another of its debts is owed, the barn keeps what that debt set
    (its own past-due plan's stage is put back when nothing else is owed); if nothing is owed, it is lifted. Every
    write is a compare-and-set on the mirrors as read and is judged again after it, as ``_lift_on_recovery`` does,
    so a debt stamping the barn meanwhile is never written over. False when a write every attempt of which lost
    (here or in ``_put_back_holders_stage``), or one the correction's ``fence`` refused, leaves the barn not yet
    right."""
    for _ in range(BARN_STAMP_ATTEMPTS):
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "subscription_id": 1, **{
            key: 1 for key in (*_BARN_MIRRORS, *(fence or {}))}})
        if barn is None:
            return True
        if not _fence_holds(barn, fence):
            return False
        if await _still_owed_elsewhere(db, barn_id, subscription_id):
            pointer = barn.get("subscription_id")
            if pointer and pointer != subscription_id and not await _still_owed_elsewhere(db, barn_id, pointer):
                return await _put_back_holders_stage(db, barn_id, pointer, fence=fence)
            return True
        as_read = {key: (barn[key] if key in barn else {"$exists": False}) for key in _BARN_MIRRORS}
        lifted = await db.barns.update_one({"id": barn_id, **as_read, **_fence_query(fence)}, {"$set": {
            "dunning_restricted": False, "dunning_read_only": False, "dunning_stage": STAGE_NONE}})
        if lifted.matched_count and not await _still_owed_elsewhere(db, barn_id, subscription_id):
            return True
    logger.error("dunning: barn %s, which subscription %s no longer holds, could not be put right after its final "
                 "notice stamp in %d attempts; another writer changed it each time", barn_id, subscription_id,
                 BARN_STAMP_ATTEMPTS)
    return False


async def correct_final_notice_mirrors(db, *, now: Optional[datetime] = None) -> int:
    """The tick's pass over final-notice marks (``FINAL_NOTICE_MIRROR``): each mark whose stamp no longer stands and
    whose pass's lease has run out is put right (``_correct_final_notice_mirror``). This is what finds a paid plan
    (active, stage none) whose barn kept a stale final-notice stamp: no scan of past-due plans selects it. The oldest
    marks first, a bounded number per pass. Returns how many marks were cleared."""
    now = now or datetime.now(timezone.utc)
    rows = await db.subscriptions.find({FINAL_NOTICE_MIRROR: {"$nin": [None]}},
                                       {"_id": 0, "stripe_subscription_id": 1}) \
        .sort(f"{FINAL_NOTICE_MIRROR}.at", 1).to_list(length=SETTLE_CHECKS_PER_TICK)
    cleared = 0
    for row in rows:
        subscription_id = row.get("stripe_subscription_id")
        if not subscription_id:
            continue
        try:
            if await _correct_final_notice_mirror(db, subscription_id, now=now):
                cleared += 1
        except Exception:
            logger.error("dunning: the barn of subscription %s, stamped final notice after it moved on, could not be put "
                         "right; it is tried again next pass", subscription_id, exc_info=True)
    return cleared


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
    # Settled subscriptions whose barn's lift is still owed (#960 finding 4): normally none. One query on the mark.
    owed = await db.subscriptions.find({"dunning_lift_pending": True}, {"_id": 0, "stripe_subscription_id": 1}) \
        .to_list(length=SETTLE_CHECKS_PER_TICK)
    for row in owed:
        if row.get("stripe_subscription_id"):
            await _lift_owed(db, row["stripe_subscription_id"], raise_errors=False)
    # Barns a final-notice stamp outlasted their subscription's change on (FF-44-AC001): normally none. One query on
    # the mark, which also finds a paid plan the scans above never select.
    await correct_final_notice_mirrors(db)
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
