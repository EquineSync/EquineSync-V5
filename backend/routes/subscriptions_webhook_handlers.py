"""routes/subscriptions_webhook_handlers.py — Phase 15.B lifecycle handlers.

Status-gated, fail-safe, idempotent processing of the 10 handler groups / 11
Stripe event types listed in the Phase 15.B plan.

Dispatch contract (called by routes/subscriptions.py):
    await process_event(db, event_dict) -> (http_status, body_dict)

The caller is responsible for: signature verification (already done by 15.A
infra), translating the returned (status, body) tuple into a FastAPI
response, and propagating any HTTPException raised inside a handler.

All handlers MUST be idempotent (Stripe-ID-keyed upserts). All payload
strings written to billing_events.summary are capped at 500 chars. Raw
Stripe payload bodies are NEVER stored. Only the deliberately-listed
fields below land in our collections.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any, Optional, Tuple

import stripe
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import billing_workspace
from core import subscription_payment_ledger as ledger
from core.dunning import _as_dict, _debt_client, record_billing_barn, sync_dunning_state
from core.entitlements import normalize_plan_code, plan_by_code
from core.entitlements import CANONICAL_PLAN_CODES  # its own line: a test pins the text of the line above
from core.stripe_client import stripe_client
from core.subscription_records import sync_account_subscription_by_id, sync_account_subscription_records

logger = logging.getLogger(__name__)


# ----------------------------------------------------------------------
# Constants / status enum (closed set — Phase 15.B lock J)
# ----------------------------------------------------------------------
STATUS_PROCESSING = "processing"
STATUS_OK = "ok"
STATUS_RETRY_502 = "retry_502"
STATUS_METADATA_MISSING_RETRYABLE = "metadata_missing_retryable"
STATUS_METADATA_MISSING_PERMANENT = "metadata_missing_permanent"
STATUS_UNKNOWN_EVENT = "unknown_event"
# F-32-1 (5 Oct 2026): Stripe delivers every platform event of a subscribed
# type to this endpoint, including the checkout session and payment intent of
# a one-time Connect payment (a barn invoice, a lesson package, a provider
# invoice). Those belong to their own endpoints. They are acknowledged here
# and recorded as not ours, never refused: refusing a payment intent that
# will never match a subscription made Stripe retry it for days.
STATUS_NOT_SUBSCRIPTION = "not_subscription_event"

SHORT_CIRCUIT_STATUSES = {
    STATUS_OK,
    STATUS_UNKNOWN_EVENT,
    STATUS_METADATA_MISSING_PERMANENT,
    STATUS_NOT_SUBSCRIPTION,
}
REPLAY_STATUSES = {
    STATUS_RETRY_502,
    STATUS_METADATA_MISSING_RETRYABLE,
}

DEFAULT_STALE_LOCK_SECONDS = 60
# Stripe never moves a subscription out of these.
_ENDED_SUBSCRIPTION_STATUSES = {"canceled", "cancelled", "incomplete_expired"}
SUMMARY_MAX_CHARS = 500

# 13 handler groups / 15 event types. The last four record per-payment facts
# in core.subscription_payment_ledger (FF-27-R006 retained-payment trigger).
HANDLED_EVENTS = {
    "checkout.session.completed",
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "customer.subscription.trial_will_end",
    "invoice.created",
    "invoice.finalized",
    "invoice.paid",
    "invoice.payment_failed",
    "payment_intent.succeeded",
    "payment_intent.payment_failed",
    "invoice_payment.paid",
    "charge.refunded",
    "charge.dispute.created",
    "charge.dispute.closed",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat()


def _period_bounds(obj: dict) -> tuple[Optional[str], Optional[str]]:
    """Current period start and end of a Stripe Subscription, as ISO strings.

    API versions from 2025-03-31 (basil) onward carry the period on each
    subscription item rather than on the subscription; older versions carry
    it at the top level. Read whichever shape the object has.
    """
    start = obj.get("current_period_start")
    end = obj.get("current_period_end")
    if start is None and end is None:
        items = ((obj.get("items") or {}).get("data") or [])
        first = items[0] if items else {}
        start = first.get("current_period_start")
        end = first.get("current_period_end")
    return _ts_to_iso(start), _ts_to_iso(end)


def _cancel_state(obj: dict) -> dict:
    """Cancellation fields of a Stripe Subscription under either API shape.

    Older versions set the boolean `cancel_at_period_end` when a customer
    cancels from the portal. Newer versions express the same intent as a
    `cancel_at` timestamp (the period end) and may omit or zero the boolean.
    Either one means "ends at the scheduled date, no renewal" (Directive 23
    finding, 24 Sep 2026: the founder's portal cancellation landed with the
    page still saying Auto-renew On).
    """
    cancel_at = obj.get("cancel_at")
    canceled_at = obj.get("canceled_at")
    scheduled = bool(obj.get("cancel_at_period_end")) or bool(cancel_at)
    return {
        "cancel_at_period_end": scheduled,
        "cancel_at": _ts_to_iso(cancel_at),
        "canceled_at": _ts_to_iso(canceled_at),
    }


def _invoice_subscription_id(invoice_obj: dict) -> Optional[str]:
    """The subscription an invoice belongs to, under either API shape.

    Older versions: `invoice.subscription`. From basil onward:
    `invoice.parent.subscription_details.subscription` (a string id or an
    expanded object).
    """
    direct = invoice_obj.get("subscription")
    if isinstance(direct, dict):
        return direct.get("id")
    if direct:
        return direct
    details = ((invoice_obj.get("parent") or {}).get("subscription_details") or {})
    ref = details.get("subscription")
    if isinstance(ref, dict):
        return ref.get("id")
    return ref or None


def _invoice_subscription_metadata(invoice_obj: dict) -> dict:
    details = ((invoice_obj.get("parent") or {}).get("subscription_details") or {})
    return details.get("metadata") or (invoice_obj.get("subscription_details") or {}).get("metadata") or {}


def _iso_to_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _ts_to_iso(ts: Optional[int]) -> Optional[str]:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _ref_id(value: Any) -> Optional[str]:
    """An expandable Stripe reference as its id string (R-461-D01): a str is
    the id; an expanded object yields its ``id``; anything else is None. The
    expanded object stays transient (discount evidence); it is never
    persisted as an id."""
    if isinstance(value, str):
        return value or None
    if isinstance(value, dict):
        ident = value.get("id")
        return ident if isinstance(ident, str) and ident else None
    return None


def _coupon_of(ref: Any) -> Any:
    """The coupon a Discount reference resolves to: the pinned API's
    ``source.coupon`` (2026-04-22.dahlia) or the older flat ``coupon``; a str
    is an unexpanded id; None when the reference carries neither."""
    if not isinstance(ref, dict):
        return None
    source = ref.get("source")
    if isinstance(source, dict) and "coupon" in source:
        return source.get("coupon")
    if "coupon" in ref:
        return ref.get("coupon")
    return None


def _discount_refs(container: Any, list_key: str, legacy_key: Optional[str]) -> Tuple[Optional[list], str]:
    """(references, state) for one discount scope. ``state`` is ``observed``
    when the scope was present in the object (an empty list is an observed
    "none"), ``unobserved`` when the object carried no key for it."""
    if not isinstance(container, dict):
        return None, "unobserved"
    if list_key in container and isinstance(container.get(list_key), list):
        refs = list(container.get(list_key) or [])
        legacy = container.get(legacy_key) if legacy_key else None
        if isinstance(legacy, dict) and len(refs) == 1 and isinstance(refs[0], str) and refs[0] == legacy.get("id"):
            refs = [legacy]
        return refs, "observed"
    if legacy_key and legacy_key in container:
        legacy = container.get(legacy_key)
        return ([legacy] if legacy is not None else []), "observed"
    return None, "unobserved"


def _recurring_money_fields(obj: dict, *, now_ts: Optional[float] = None) -> dict:
    """P01-F (D-06 / D-01c; Codex R-461-03/04, N-461-01): the recurring-value
    evidence the admin contract (`core/recurring_revenue.py`) reads, projected
    from a Stripe subscription object. Nothing is guessed:

      currency                  items[0].price.currency (lower-cased)
      provider_livemode         obj.livemode when it is a boolean
      recurring_discount_cents  established only when the effective discount
                                scopes were observed on the object: the
                                subscription-level ``discounts`` (or legacy
                                ``discount``) and the single item's ``discounts``
                                always; the expanded customer's ``discount``
                                whenever the subscription carries no
                                subscription-level discount (provider precedence:
                                a customer discount is inherited, not a fallback;
                                an item-level discount together with a customer
                                discount is unknown); every effective
                                reference is expanded to a coupon whose
                                applicability to this price can be decided
                                (``applies_to.products``), the subscription has
                                one item at quantity 1, subscription-level and
                                item-level discounts do not both exist, and at
                                most one recurring coupon applies. 0 when no
                                effective recurring coupon applies; **None**
                                (unknown) otherwise, with the reason in the
                                basis. Omitted entirely only when the object
                                carries no discount keys at any scope.
      recurring_discount_basis  how the number was established.
      recurring_discount_end    ISO end of a repeating coupon that was applied
                                (the contract re-evaluates expiry at read time,
                                N-461-01); None otherwise.
    """
    import time as _time
    from decimal import Decimal, ROUND_HALF_UP

    out: dict = {}
    items_list = (obj.get("items") or {}).get("data")
    items_list = list(items_list) if isinstance(items_list, list) else None
    item = (items_list[0] if items_list else None) or {}
    price = item.get("price") if isinstance(item, dict) else None
    price = price if isinstance(price, dict) else {}
    currency = price.get("currency")
    if isinstance(currency, str) and currency.strip():
        currency = currency.strip().lower()
        out["currency"] = currency
    else:
        currency = None
    livemode = obj.get("livemode")
    if isinstance(livemode, bool):
        out["provider_livemode"] = livemode

    def unknown(reason: str) -> dict:
        out["recurring_discount_cents"] = None
        out["recurring_discount_basis"] = f"unknown:{reason}"
        out["recurring_discount_end"] = None
        return out

    sub_refs, sub_state = _discount_refs(obj, "discounts", "discount")
    item_refs, item_state = _discount_refs(item if isinstance(item, dict) else None, "discounts", None)
    customer = obj.get("customer")
    cust_refs, cust_state = _discount_refs(customer if isinstance(customer, dict) else None, "discounts", "discount")
    if sub_state == "unobserved" and item_state == "unobserved" and cust_state == "unobserved":
        return out  # no discount keys at all: nothing to say
    if sub_state == "unobserved":
        return unknown("subscription_discounts_unobserved")
    if items_list is None or not items_list:
        return unknown("items_unobserved")
    if len(items_list) > 1:
        return unknown("multi_item_unsupported")
    quantity = item.get("quantity")
    if quantity is not None and quantity != 1:
        return unknown("quantity_unsupported")
    if item_state == "unobserved":
        return unknown("item_discounts_unobserved")

    # Provider precedence (R-461-D02): a customer-level discount is inherited
    # only by a subscription that carries no subscription-level discount of
    # its own. A subscription that carries one (whether or not it applies to
    # this price) does not fall back to the customer's. Subscription-level and
    # item-level discounts on the same (single) item stack; that combination
    # is not valued here. An item-level discount does not establish that the
    # customer's discount is ineffective (Codex N-461-D2-01): with an item
    # discount the customer scope must be observed, and if the customer also
    # carries a discount the combination is unknown.
    if sub_refs:
        if item_refs:
            return unknown("stacked_scopes")
        effective = [("subscription", r) for r in sub_refs]
    else:
        if cust_state == "unobserved":
            return unknown("customer_discounts_unobserved")
        if item_refs and cust_refs:
            return unknown("item_and_customer_unresolved")
        effective = [("item", r) for r in item_refs] + [("customer", r) for r in cust_refs]

    product = price.get("product")
    product_id = product.get("id") if isinstance(product, dict) else (product if isinstance(product, str) else None)
    now = _time.time() if now_ts is None else now_ts
    applicable = []
    for scope, ref in effective:
        if not isinstance(ref, dict):
            return unknown(f"{scope}_discount_unexpanded")
        coupon = _coupon_of(ref)
        if coupon is None or isinstance(coupon, str):
            return unknown(f"{scope}_coupon_unexpanded")
        if not isinstance(coupon, dict):
            return unknown(f"{scope}_coupon_shape")
        applies_to = coupon.get("applies_to")
        if isinstance(applies_to, dict) and isinstance(applies_to.get("products"), list):
            if product_id is None:
                return unknown(f"{scope}_product_unknown")
            if product_id not in applies_to["products"]:
                continue  # restricted to other products: not applicable here
        duration = coupon.get("duration")
        end = ref.get("end")
        if duration == "once":
            continue
        if duration == "repeating":
            if isinstance(end, (int, float)) and not isinstance(end, bool) and end <= now:
                continue
        elif duration != "forever":
            return unknown(f"{scope}_duration_{duration}")
        applicable.append((scope, coupon, end))

    if not applicable:
        out["recurring_discount_cents"] = 0
        out["recurring_discount_basis"] = "none"
        out["recurring_discount_end"] = None
        return out
    if len(applicable) > 1:
        return unknown("stacked")
    scope, coupon, end = applicable[0]
    gross = price.get("unit_amount")
    amount_off = coupon.get("amount_off")
    percent_off = coupon.get("percent_off")
    if isinstance(amount_off, int) and not isinstance(amount_off, bool):
        coupon_currency = (coupon.get("currency") or "").strip().lower()
        if currency is None or coupon_currency != currency:
            return unknown("amount_off_currency")
        cents = amount_off
    elif isinstance(percent_off, (int, float)) and not isinstance(percent_off, bool):
        if not isinstance(gross, int) or isinstance(gross, bool):
            return unknown("gross_missing")
        cents = int((Decimal(gross) * Decimal(str(percent_off)) / Decimal(100)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    else:
        return unknown("coupon_shape")
    if isinstance(gross, int) and not isinstance(gross, bool):
        cents = min(max(cents, 0), gross)
    out["recurring_discount_cents"] = cents
    out["recurring_discount_basis"] = f"coupon:{coupon.get('duration')}:{scope}"
    out["recurring_discount_end"] = (
        _ts_to_iso(int(end)) if isinstance(end, (int, float)) and not isinstance(end, bool) else None)
    return out


def _summary(*parts: Any) -> str:
    """Build a billing_events.summary string from a small list of safe parts.
    Caps at SUMMARY_MAX_CHARS. Never accepts a raw payload dict.
    """
    text = " · ".join(str(p) for p in parts if p is not None)
    return text[:SUMMARY_MAX_CHARS]


def _stale_lock_seconds() -> int:
    try:
        return int(os.environ.get("BILLING_EVENTS_STALE_LOCK_SECONDS") or DEFAULT_STALE_LOCK_SECONDS)
    except (TypeError, ValueError):
        return DEFAULT_STALE_LOCK_SECONDS


class _TransientStripeError(RuntimeError):
    """Marker raised by handlers to signal 'mark retry_502 and 502 the response'."""


class _NotSubscriptionEvent(RuntimeError):
    """Raised by a handler for an event that belongs to a one-time Connect
    payment, not to a subscription. Acknowledged with 200 and recorded."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def _is_connect_payment(obj: dict) -> bool:
    """A one-time payment collected for a connected account: every barn
    invoice, lesson package and provider invoice is a destination charge with
    a platform fee. A subscription's own payment never carries these."""
    transfer = obj.get("transfer_data") or {}
    return bool((isinstance(transfer, dict) and transfer.get("destination"))
                or obj.get("application_fee_amount") or obj.get("on_behalf_of"))


class _MetadataMissing(RuntimeError):
    def __init__(self, retryable: bool, reason: str):
        self.retryable = retryable
        self.reason = reason
        super().__init__(reason)


# ----------------------------------------------------------------------
# Pipeline entry point — called from routes/subscriptions.py
# ----------------------------------------------------------------------
async def process_event(db, event: dict) -> tuple[int, dict]:
    event_id = event.get("id")
    event_type = (event.get("type") or "").strip()
    if not event_id:
        return 400, {"received": True, "handled": False, "reason": "missing event id"}

    # ---------- 1. Status-gated lookup ----------
    existing = await db.billing_events.find_one({"stripe_event_id": event_id})
    if existing:
        st = existing.get("processing_status")
        if st in SHORT_CIRCUIT_STATUSES:
            return 200, {
                "received": True,
                "handled": True,
                "idempotent": True,
                "status": st,
            }
        if st == STATUS_PROCESSING:
            ts_iso = existing.get("processed_at")
            stale = False
            ts = None
            if ts_iso:
                try:
                    ts = datetime.fromisoformat(ts_iso)
                    if (_now() - ts).total_seconds() > _stale_lock_seconds():
                        stale = True
                except (ValueError, TypeError):
                    # Codex round-3 #3: invalid ISO → treat as stale rather
                    # than crash. `ts` stays None for the log line below.
                    stale = True
                    ts = None
            else:
                stale = True
            if not stale:
                # Active lock: ask Stripe to redeliver. 409 per 15.B lock.
                return 409, {
                    "received": True,
                    "handled": False,
                    "in_flight": True,
                    "reason": "another worker is processing this event",
                }
            # Stale lock — reclaim.
            age_label = (
                f"{(_now() - ts).total_seconds():.1f}s" if ts is not None else "unknown"
            )
            logger.warning(
                "billing_events stale 'processing' lock reclaimed event_id=%s age=%s",
                event_id, age_label,
            )
            await db.billing_events.update_one(
                {"stripe_event_id": event_id},
                {"$set": {
                    "processing_status": STATUS_PROCESSING,
                    "processed_at": _now_iso(),
                    "updated_at": _now_iso(),
                }},
            )
        elif st in REPLAY_STATUSES:
            # Legitimate replay path — bump retry_count, claim, fall through.
            await db.billing_events.update_one(
                {"stripe_event_id": event_id},
                {
                    "$set": {
                        "processing_status": STATUS_PROCESSING,
                        "processed_at": _now_iso(),
                        "updated_at": _now_iso(),
                    },
                    "$inc": {"retry_count": 1},
                },
            )
        else:
            # Unknown status value — treat as replay (defensive).
            logger.warning(
                "billing_events row had unexpected processing_status=%s — replaying", st,
            )
    else:
        # 2. Fresh delivery — insert claim row.
        try:
            await db.billing_events.insert_one({
                "id": event_id,
                "stripe_event_id": event_id,
                "event_type": event_type,
                "event_created_at": _ts_to_iso(event.get("created")),
                "object_id": _safe_object_id(event),
                "barn_id": None,
                "summary": "",
                "processing_status": STATUS_PROCESSING,
                "processed_at": _now_iso(),
                "retry_count": 0,
                "last_error_class": None,
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
            })
        except DuplicateKeyError as ex:
            # Codex round-3 #2: ONLY recurse on duplicate-key races.
            logger.info("billing_events claim race event_id=%s: %s", event_id, ex)
            return await process_event(db, event)
        except Exception as ex:
            # Codex round-3 #2: any other DB error → 502, NO recursion.
            logger.exception("billing_events insert failed event_id=%s: %s", event_id, ex)
            raise HTTPException(
                status_code=502,
                detail="Webhook claim insert failed; retry expected.",
            )

    # ---------- 3. Unknown event types ----------
    if event_type not in HANDLED_EVENTS:
        await _finalize(db, event_id, STATUS_UNKNOWN_EVENT, summary=_summary(event_type), barn_id=None)
        return 200, {"received": True, "handled": False, "type": event_type, "status": STATUS_UNKNOWN_EVENT}

    # ---------- 4. Dispatch ----------
    handler = _HANDLERS[event_type]
    try:
        barn_id, summary_parts = await handler(db, event)
    except _NotSubscriptionEvent as ex:
        await _finalize(db, event_id, STATUS_NOT_SUBSCRIPTION, summary=_summary(event_type, ex.reason), barn_id=None)
        return 200, {"received": True, "handled": False, "type": event_type, "status": STATUS_NOT_SUBSCRIPTION}
    except _MetadataMissing as ex:
        if ex.retryable:
            # Codex round-3 #1: retryable metadata miss MUST return non-2xx
            # so Stripe replays the event. 503 is the natural pick (service
            # is temporarily unable to reconcile — try again later).
            await _finalize(db, event_id, STATUS_METADATA_MISSING_RETRYABLE,
                            summary=_summary(event_type, ex.reason), barn_id=None)
            raise HTTPException(
                status_code=503,
                detail=f"Metadata not yet resolvable; retry expected ({ex.reason}).",
            )
        # Permanent miss → 200 short-circuit (no future replay will help).
        await _finalize(db, event_id, STATUS_METADATA_MISSING_PERMANENT,
                        summary=_summary(event_type, ex.reason), barn_id=None)
        return 200, {"received": True, "handled": False, "type": event_type,
                     "status": STATUS_METADATA_MISSING_PERMANENT}
    except _TransientStripeError as ex:
        await _finalize(db, event_id, STATUS_RETRY_502,
                        summary=_summary(event_type, "transient_stripe"),
                        barn_id=None, last_error_class=type(ex).__name__)
        raise HTTPException(status_code=502, detail="Stripe API transient failure; retry expected.")
    except HTTPException:
        # Already a typed HTTP error — let it bubble (subscription router caller raises).
        raise
    except Exception as ex:
        logger.exception("billing_events handler crashed event_id=%s type=%s", event_id, event_type)
        await _finalize(db, event_id, STATUS_RETRY_502,
                        summary=_summary(event_type, "handler_exception"),
                        barn_id=None, last_error_class=type(ex).__name__)
        raise HTTPException(status_code=502, detail="Webhook handler transient failure; retry expected.")

    # A barn plan whose buyer has already created their barn is that barn's (core.barn_plan). Stripe returns the
    # person to the app before checkout.session.completed arrives, so the barn can exist before the row does; the
    # same call inside barn creation covers the other order. Idempotent, and one read for any other plan.
    if event_type in _SETTLES_BARN_PLAN:
        try:
            from core import barn_plan
            settled = await barn_plan.settle_for_subscription(db, stripe_subscription_id=_event_subscription_id(event))
        except Exception as ex:
            logger.exception("billing_events barn plan settle failed event_id=%s type=%s", event_id, event_type)
            await _finalize(db, event_id, STATUS_RETRY_502, summary=_summary(event_type, "barn_plan_settle"),
                            barn_id=barn_id, last_error_class=type(ex).__name__)
            raise HTTPException(status_code=502, detail="Webhook handler transient failure; retry expected.")
        for move in barn_plan.moved_rows(settled):
            barn_id = move["to_account_id"]
            summary_parts = (*summary_parts, "moved_to_created_barn")
    elif isinstance(barn_id, str) and barn_id:
        # Any other event (an invoice, a payment, a refund, a dispute) is filed on the account its handler read from
        # the stored row. If a barn plan moved off that account while the handler ran, what it just filed goes with
        # the plan. One read by id; a failure is retried like any handler failure.
        try:
            from core import barn_plan
            for move in barn_plan.moved_rows(await barn_plan.settle_for_account(db, barn_id)):
                barn_id = move["to_account_id"]
                summary_parts = (*summary_parts, "refiled_on_created_barn")
        except Exception as ex:
            logger.exception("billing_events barn plan re-file failed event_id=%s type=%s", event_id, event_type)
            await _finalize(db, event_id, STATUS_RETRY_502, summary=_summary(event_type, "barn_plan_refile"),
                            barn_id=barn_id, last_error_class=type(ex).__name__)
            raise HTTPException(status_code=502, detail="Webhook handler transient failure; retry expected.")

    # ---------- 5. Success ----------
    if event_type == "checkout.session.completed":
        # That Checkout is no longer in flight (core.checkout_in_flight): its memory is cleared where it was written,
        # the account the session named and the person who opened it. Never a reason to fail the event: the checkout
        # route clears it too, when it finds the session complete with its subscription stored.
        completed = (event.get("data") or {}).get("object") or {}
        try:
            from core import checkout_in_flight
            await checkout_in_flight.forget(db, completed.get("id"))
        except Exception:
            logger.exception("billing_events: the checkout memory of event %s could not be cleared", event_id)
        # A plan now stands on the account: any other session still remembered for it must not be paid into a second
        # one. The account is the one the plan is STORED on now (after a barn plan's move), and only while a paid
        # Stripe plan is in force there, by the question checkout itself asks (``_stripe_plan_in_force``): a session
        # whose plan was cancelled at once (its owner's account was deleted) leaves nothing standing, and beside an
        # active row that is comped yet carries a Stripe id checkout is allowed, so a session open there must stay
        # (independent review and CodeRabbit, 15 Nov 2026). Only for a session that sold a plan, and only when the
        # event names its session: that is what tells the others from it. Best effort, as above.
        if completed.get("mode") == "subscription" and completed.get("id"):
            try:
                from core import checkout_in_flight
                plan_id = _ref_id(completed.get("subscription"))
                landed = await db.subscriptions.find_one(
                    {"stripe_subscription_id": plan_id}, {"_id": 0, "barn_id": 1}) if plan_id else None
                from routes.subscriptions import _stripe_plan_in_force
                if landed and await _stripe_plan_in_force(db, landed.get("barn_id")):
                    # Also the session the barn's creator opened on their own workspace for a barn plan, before the
                    # barn existed: it is remembered there, not for the barn (the lead's money review, 15 Nov 2026).
                    from core import barn_plan
                    try:
                        creator_account = await _creators_own_account(db, landed.get("barn_id"))
                    except Exception:
                        # A failed lookup must not cost the barn's own sessions their expiry (independent review).
                        logger.exception("billing_events: the creator of the account of event %s could not be read", event_id)
                        creator_account = None
                    await checkout_in_flight.expire_others(
                        db, stripe_client, account_ids=[landed.get("barn_id")], keep=completed.get("id"),
                        creator_account=creator_account, creator_tiers=barn_plan.BARN_TIERS)
            except Exception:
                logger.exception("billing_events: other checkouts of the account of event %s could not be expired", event_id)
    await _finalize(db, event_id, STATUS_OK, summary=_summary(event_type, *summary_parts), barn_id=barn_id)
    return 200, {"received": True, "handled": True, "type": event_type, "idempotent": False}


_SETTLES_BARN_PLAN = frozenset({"checkout.session.completed", "customer.subscription.created",
                                "customer.subscription.updated"})


def _event_subscription_id(event: dict) -> Optional[str]:
    obj = (event.get("data") or {}).get("object") or {}
    return _ref_id(obj.get("subscription")) if event.get("type") == "checkout.session.completed" else obj.get("id")


async def _finalize(db, event_id: str, status: str, *, summary: str,
                    barn_id: Optional[str], last_error_class: Optional[str] = None):
    await db.billing_events.update_one(
        {"stripe_event_id": event_id},
        {"$set": {
            "processing_status": status,
            "processed_at": _now_iso(),
            "updated_at": _now_iso(),
            "summary": summary[:SUMMARY_MAX_CHARS],
            "barn_id": barn_id,
            "last_error_class": last_error_class,
        }},
    )


def _safe_object_id(event: dict) -> Optional[str]:
    obj = (event.get("data") or {}).get("object") or {}
    return obj.get("id")


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
async def _resolve_subscription_local(db, stripe_subscription_id: str) -> Optional[dict]:
    if not stripe_subscription_id:
        return None
    return await db.subscriptions.find_one(
        {"stripe_subscription_id": stripe_subscription_id}, {"_id": 0},
    )


async def _resolve_subscription_invoice_local(db, stripe_invoice_id: str) -> Optional[dict]:
    if not stripe_invoice_id:
        return None
    return await db.subscription_invoices.find_one(
        {"stripe_invoice_id": stripe_invoice_id}, {"_id": 0},
    )


async def _refresh_entitlements(db, sub_doc: dict, plan_tier_code: Optional[str]) -> dict:
    """Refresh entitlements_snapshot from plans + mirror onto the barn."""
    if not plan_tier_code:
        return sub_doc.get("entitlements_snapshot") or {}
    plan = await _resolve_plan_for_snapshot(db, plan_tier_code)
    snapshot = (plan or {}).get("feature_limits") or {}
    await db.subscriptions.update_one(
        {"stripe_subscription_id": sub_doc["stripe_subscription_id"]},
        {"$set": {"entitlements_snapshot": snapshot, "updated_at": _now_iso()}},
    )
    if sub_doc.get("barn_id") and await billing_workspace.subscription_holds_barn(
            db, sub_doc["barn_id"], (sub_doc.get("id"), sub_doc.get("stripe_subscription_id"))):
        # Only the subscription the barn points at sets its entitlements.
        await db.barns.update_one(
            {"id": sub_doc["barn_id"]},
            {
                "$set": {"subscription_entitlements": snapshot},
                "$setOnInsert": {"id": sub_doc["barn_id"], "created_at": _now_iso()},
            },
            upsert=True,
        )
    return snapshot


async def _plan_for_price(db, price_id: Optional[str]) -> Optional[dict]:
    """The catalog's plan that this Stripe price sells, whichever period it bills. A plan that prices six months has
    three price ids (monthly, six-month, annual). Before this the two lookups from a price to its plan read only
    the monthly and annual ones, so a plan moved to a six-month price kept the old plan's kind and limits (the
    lead's ruling, 18 Nov 2026)."""
    if not price_id:
        return None
    return await db.plans.find_one(
        {"$or": [
            {"stripe_price_id_monthly": price_id},
            {"stripe_price_id_six_month": price_id},
            {"stripe_price_id_annual": price_id},
        ]},
        {"_id": 0},
    )


async def _repair_plan_values(db, row: dict, stripe_subscription_id: str, price_id: Optional[str]) -> bool:
    """The lead's ruling on #1566, 18 Nov 2026. At an update that changes no price, a plan whose stored kind or
    limits are not those of the plan its price sells is put right: on the row, and on the account that POINTS at
    it. Three things leave a plan like that. The price step stores the event's price before it applies the change,
    so when it fails part-way Stripe's redelivery sees no change of price and skips the step: this repair is what
    finishes it, where before nothing did. The path for a plan with no row yet reads the plan kind the event names
    before it looks at the price, and a plan changed at Stripe keeps its old name there. And the catalog's limits
    change with a release.

    The limits stored with a plan are what its page and the admin portal show. The limits people are held to are
    read from the catalog by the plan's kind (``core.subscription_records``), so nothing is grandfathered, and what
    is shown follows the catalog as enforcement already does. Grandfathering, if ever wanted, is a separate build
    in enforcement.

    The account's copy is written only where the account points at this plan, by the plan's Stripe id or its
    row's id (the write's own condition; ``billing_workspace.subscription_holds_barn`` reads both). An account the
    plan let go keeps its free limits: it is not given paid ones by a repair.

    The repair is keyed by the price. A price the catalog does not list repairs nothing: one made by hand at
    Stripe, or an old price after the catalog's prices were replaced (what such a subscriber is held to still
    follows their plan kind). The catalog is written by today's plan codes and nothing is removed from it, so the
    price may be found on a leftover row under an old code: the plan kind is read through the code's aliases, and
    the limits from the catalog's own row for that kind (``_resolve_plan_for_snapshot``), never from a leftover row
    the price was found on. A row under a code the app's own list of plans does not have repairs nothing: stored as a
    plan's kind, that code makes the account sync fail on every later event of the plan (independent money
    review). The price step reads the plan kind and its limits by the same rule, so the step and this repair leave
    the same kind, plan id and limits on the row. (The step also writes the copy of an account the plan last let go,
    through ``_refresh_entitlements``; this repair does not.) Returns whether anything was written."""
    found = await _plan_for_price(db, price_id)
    if not (found or {}).get("tier_code"):
        return False
    tier = normalize_plan_code(found["tier_code"])
    if tier not in CANONICAL_PLAN_CODES:
        return False
    plan = await _resolve_plan_for_snapshot(db, tier)
    limits = (plan or {}).get("feature_limits") or {}
    fix = {}
    if normalize_plan_code(row.get("plan_tier_code")) != tier:
        fix.update({"plan_tier_code": tier, "plan_id": (plan or {}).get("id") or tier})
    if row.get("entitlements_snapshot") != limits:
        fix["entitlements_snapshot"] = limits
    if fix:
        # Only while the plan is still at the price this was worked out from. Events for one plan are not handled
        # one at a time: another can move the plan to another price, with that price's kind and limits, after the
        # read above. Then the row is not written and the account is left too (CodeRabbit on #1572). A repair of the
        # account's copy alone, with nothing to put right on the row, is not checked against the price. This narrows
        # the window; it does not order events (the handler's own row write still lets an older event put its price
        # back, as it always could).
        applied = await db.subscriptions.update_one(
            {"stripe_subscription_id": stripe_subscription_id, "stripe_price_id": price_id}, {"$set": fix})
        if not getattr(applied, "matched_count", 1):
            return False
    copied = None
    if row.get("barn_id"):
        held_as = [ident for ident in (row.get("id"), stripe_subscription_id) if ident]   # never an empty pointer
        copied = await db.barns.update_one(
            {"id": row["barn_id"], "subscription_id": {"$in": held_as},
             "subscription_entitlements": {"$ne": limits}},
            {"$set": {"subscription_entitlements": limits, "subscription_updated_at": _now_iso()}},
        )
    return bool(fix) or bool(getattr(copied, "modified_count", 0))


async def _resolve_plan_for_snapshot(db, plan_tier_code: Optional[str]) -> dict:
    """Resolve a non-empty entitlement source for webhook subscription mirrors."""
    if not plan_tier_code:
        raise _MetadataMissing(retryable=True, reason="plan_tier_code not resolvable")
    plan = await db.plans.find_one({"tier_code": plan_tier_code}, {"_id": 0})
    if plan:
        return plan
    try:
        return plan_by_code(plan_tier_code)
    except ValueError as ex:
        raise _MetadataMissing(
            retryable=True,
            reason=f"plan_tier_code not resolvable: {plan_tier_code}",
        ) from ex


async def _mirror_inactive_subscription_to_barn(db, *, barn_id: Optional[str], stripe_subscription_id: str,
                                                session=None) -> None:
    """``session``: the caller's transaction, when the release is part of it (core/comped_plans' end)."""
    if not barn_id:
        return
    free_plan = await _resolve_plan_for_snapshot(db, "free")
    # Only a barn that points at this subscription (or at none) drops to free:
    # an ending subscription never clears a pointer it does not hold. The
    # update is conditional on the pointer just read (compare and set).
    joined = {"session": session} if session is not None else {}   # the webhooks' calls stay as they were
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "subscription_id": 1}, **joined)
    if not barn:
        return
    pointer = barn.get("subscription_id")
    if pointer not in (None, stripe_subscription_id):
        return
    await db.barns.update_one(
        {"id": barn_id, "subscription_id": pointer},
        {"$set": {
            "subscription_id": None,
            "subscription_entitlements": free_plan.get("feature_limits") or {},
            "subscription_updated_at": _now_iso(),
            "last_inactive_subscription_id": stripe_subscription_id,
        }},
        **joined,
    )


async def _point_back_at_recovered_plan(db, stripe_subscription_id: Optional[str]) -> bool:
    """Lead's ruling, 17 Nov 2026. A plan that goes unpaid lets its account go (above): the pointer is cleared and
    the plan is remembered as the last one the account let go. Stripe makes an unpaid subscription active again when
    its open invoice is paid, and nothing pointed the account back: the update handler, the paid invoice and the
    dunning recovery write no pointer. The customer then paid for a plan that ``GET /subscriptions/me`` did not show
    (it follows the pointer), could not manage it, and the rule that refuses a second plan from another source (it
    reads the pointed plan) did not see it.

    So at the plan's own update the account is pointed back at it, with the plan's limits, when all of this holds:
    - the plan is in force after this event (``_PAYING``). A plan that had ENDED never gets here: the update
      handler answers a later event for an ended plan before it rewrites anything (an ended Stripe subscription
      cannot become active again, so such an event is an old one arriving late);
    - the plan is this account's KIND of plan: any plan on a person's own account, a barn plan on a facility. The
      let-go records a plan as "the last this account let go" whenever the account's pointer was empty, so that
      record alone does not show the account ever pointed at it: a person's own plan filed on a facility (from
      before personal plans were filed on a person's own account) must not take the facility (the rule of
      ``_stored_on_a_barn``; independent money review);
    - the account has no pointer and last let go THIS plan. That is the write's own condition (compare and set), so
      a plan that took the pointer meanwhile is never displaced.
    For any buyer. An account in this state from before this change is put right at the plan's next update (Stripe
    sends one at each renewal). Returns whether the account was pointed."""
    from core import barn_plan
    if not stripe_subscription_id:
        return False
    row = await db.subscriptions.find_one({"stripe_subscription_id": stripe_subscription_id}, {"_id": 0})
    if not row or not row.get("barn_id") or (row.get("status") or "").strip().lower() not in _PAYING:
        return False
    account = await db.barns.find_one({"id": row["barn_id"]}, {"_id": 0, "id": 1, "billing_scope": 1, "account_type": 1})
    if not account:
        return False
    if (not billing_workspace.is_personal_row(account)
            and normalize_plan_code(row.get("plan_tier_code")) not in barn_plan.BARN_TIERS):
        return False
    limits = ({"subscription_entitlements": row["entitlements_snapshot"]}
              if row.get("entitlements_snapshot") is not None else {})
    written = await db.barns.update_one(
        {"id": row["barn_id"], "subscription_id": None, "last_inactive_subscription_id": stripe_subscription_id},
        {"$set": {"subscription_id": stripe_subscription_id, "subscription_updated_at": _now_iso(), **limits},
         "$unset": {"last_inactive_subscription_id": ""}})
    if not getattr(written, "modified_count", 0):
        return False
    # Events for one plan are not processed one at a time: the plan's end can land after the status was read above
    # and before that write. The update and the deleted handlers store the plan's status first and let the account
    # go after, so the plan is read again here, after the write: if it is no longer in force the account is let go
    # again (a compare-and-set on the pointer just written). An end those handlers store after this read lets the
    # account go itself (CodeRabbit on #1566).
    again = await db.subscriptions.find_one({"stripe_subscription_id": stripe_subscription_id}, {"_id": 0, "status": 1})
    if ((again or {}).get("status") or "").strip().lower() not in _PAYING:
        await _mirror_inactive_subscription_to_barn(db, barn_id=row["barn_id"], stripe_subscription_id=stripe_subscription_id)
        return False
    return True


def _safe_stripe_retrieve(retriever_fn):
    """Wrap a Stripe SDK call so transient failures become _TransientStripeError."""
    try:
        obj = retriever_fn()
        if hasattr(obj, "to_dict"):
            return obj.to_dict()
        if hasattr(obj, "_to_dict_recursive"):
            return obj._to_dict_recursive()
        return obj
    except stripe.error.StripeError as ex:
        logger.warning("stripe transient failure: %s", ex)
        raise _TransientStripeError(str(ex))
    except ValueError as ex:
        logger.warning("stripe configuration failure: %s", ex)
        raise _TransientStripeError(str(ex))


# P01-F (Codex R-461-03/04): the expansions that let a retrieve establish the
# recurring discount under the pinned client's API version (stripe 15.1.0,
# 2026-04-22.dahlia: a Discount carries its coupon under ``source.coupon``).
# A webhook payload expands nothing, so a resync through this retrieve is the
# path that resolves discount evidence at every scope the producer reads:
# subscription-level discounts and the customer's discount (each to its coupon,
# so product restrictions can be checked) and item-level discounts to the
# Discount object only (its coupon stays an id: one level short of the
# expansion depth, so an item-level discount remains unknown; F-P01F-2).
SUBSCRIPTION_RETRIEVE_EXPAND = (
    "discounts.source.coupon",
    "items.data.discounts",
    "customer.discount.source.coupon",
)


def _retrieve_stripe_subscription(stripe_subscription_id: str):
    return stripe_client().v1.subscriptions.retrieve(
        stripe_subscription_id, params={"expand": list(SUBSCRIPTION_RETRIEVE_EXPAND)})


def _retrieve_stripe_invoice(stripe_invoice_id: str):
    return stripe_client().v1.invoices.retrieve(stripe_invoice_id)


def _retrieve_stripe_payment_intent(stripe_payment_intent_id: str):
    return stripe_client().v1.payment_intents.retrieve(stripe_payment_intent_id)


def _read_fee_payment_intent(stripe_payment_intent_id: str):
    """A dispute's read of its payment intent, which most disputes reach (#960). The short client, on a thread: the app
    is one process, so a hung Stripe would otherwise hold every request. A timeout is a blip: Stripe sends the event
    again."""
    return _debt_client().v1.payment_intents.retrieve(stripe_payment_intent_id)


# ----------------------------------------------------------------------
# Per-event handlers — each returns (barn_id, summary_parts_tuple)
# ----------------------------------------------------------------------

_DELETED_OWNER_CHARGING = frozenset({"active", "trialing", "past_due", "incomplete"})


async def _deleted_owner(db, owner_id: Optional[str]) -> Optional[dict]:
    if not owner_id:
        return None
    owner = await db.users.find_one({"id": owner_id}, {"_id": 0, "id": 1, "account_status": 1, "deleted_at": 1})
    return owner if owner and (owner.get("account_status") or "").strip().lower() == "deleted" else None


async def _stored_on_a_barn(db, owner: dict, stripe_subscription_id: Optional[str],
                            row: Optional[dict] = None) -> bool:
    """Whether this plan is already stored as a BARN's plan: not ended, a barn plan by its kind
    (``core.barn_plan.BARN_TIERS``), on an account that is not its buyer's own workspace and whose record is a
    barn's. Such a plan is never ended or re-filed by a later event: asked again at each renewal, the rule would end
    a plan months later because the departed person's row had changed meanwhile, and nothing is stopped
    automatically (independent review, 16 Nov 2026).

    The kind matters (the re-read of that fix): before 27 Oct 2026 a person who did not manage a facility could
    attach a plan of their OWN (an owner's, a trainer's, a provider's) to it. Such a row sits on a facility too, and
    it is still theirs: it is re-filed and ended as before, never kept, and the facility is never pointed at it. A
    barn plan could only ever be bought through Checkout by the barn's management. A known limit: the stored kind
    follows the plan's price at Stripe (the updated handler rewrites it when the price changes), so such a row
    switched to a barn price at Stripe, by support or in the customer portal if it allows plan changes (not
    confirmed: founder item 21x), would read as a barn's.

    Not stored as a barn's: a row whose cancel Stripe did not confirm (it carries
    ``owner_deleted_cancel_failed_at`` and the cancel is retried), and a plan on a person's own account row,
    whatever that row's id. ``row`` is the stored row when the caller has already read it."""
    if not stripe_subscription_id:
        return False
    from core import barn_plan
    if row is None:
        row = await db.subscriptions.find_one({"stripe_subscription_id": stripe_subscription_id}, {"_id": 0})
    if not (row and (row.get("status") or "").strip().lower() not in barn_plan.STAYS
            and isinstance(row.get("barn_id"), str) and row["barn_id"]
            and row["barn_id"] != billing_workspace.personal_workspace_id(owner)
            and not row.get("owner_deleted_cancel_failed_at")
            and normalize_plan_code(row.get("plan_tier_code")) in barn_plan.BARN_TIERS):
        return False
    account = await db.barns.find_one({"id": row["barn_id"]}, {"_id": 0, "id": 1, "billing_scope": 1, "account_type": 1})
    return bool(account) and not billing_workspace.is_personal_row(account)


KEPT_AUDIT_ACTION = "billing.subscription_kept_owner_deleted"
# In force for the question "may a kept plan take the barn's pointer": the statuses the plan alerts read as in force
# (routes/subscriptions.TWO_PLANS_QUERY), a row with no status stored among them.
_IN_FORCE = frozenset({"active", "trialing", "past_due", ""})


async def _kept_plan_takes_pointer(db, owner: Optional[dict], barn_id: Optional[str],
                                   stripe_subscription_id: Optional[str]) -> bool:
    """Whether this plan may be made the plan its barn points at. A living buyer's plan (``owner`` is None: the
    handlers pass the DELETED owner or nothing): yes, as always (for a living buyer the question is asked when the
    plan is SOLD, not here). A KEPT plan, whose buyer's account is deleted, replaces what a paid plan may be sold
    over, by the product's one rule for that (``core.store_subscriptions.active_source_conflict``: manual, comped
    and free rows never conflict, any source may replace them; so does a plan that has ended). So it takes the
    pointer when the barn points at nothing, at this plan, at a plan not in force, or at a comped, manual or free
    row: left pointed at one of those, the barn would be billed for the kept plan and stay on the other's limits
    (independent money review, 16 Nov 2026).
    It never takes it from a plan in force that someone is paying for:
    - a Stripe plan whose own buyer is a living account (a manager who bought the barn a plan while the departed
      buyer's Checkout was still open keeps the barn on their plan, with its limits; lead's review of #1538);
    - a store plan, whoever its row names: only the store can end it.
    A Stripe plan whose own buyer is deleted too is replaced: the later of two kept plans wins, as two living
    buyers' would. The kept plan is stored either way and ``barn_plan_buyer_deleted`` tells support; when both are
    Stripe plans the two-plans alert lists the barn too."""
    if not owner:
        return True
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "subscription_id": 1}) or {}
    pointer = barn.get("subscription_id")
    if not pointer or pointer == stripe_subscription_id:
        return True
    # The whole row: its provider is inferred from several fields (core.store_subscriptions.subscription_provider).
    current = await db.subscriptions.find_one(
        {"$or": [{"stripe_subscription_id": pointer}, {"id": pointer}]}, {"_id": 0})
    if not current or (current.get("status") or "").strip().lower() not in _IN_FORCE:
        return True
    from core.store_subscriptions import MANAGED_PROVIDERS, subscription_provider
    provider = subscription_provider(current)
    if provider not in MANAGED_PROVIDERS:
        return True
    if provider != "stripe":
        return False
    if not current.get("stripe_subscription_id"):
        return True     # "stripe" inferred from a customer id alone: no Stripe plan is behind the row
    return bool(await _deleted_owner(db, current.get("owner_user_id")))


# A kept plan the barn is being billed for and may use: in force by a status Stripe reported.
_PAYING = _IN_FORCE - {""}


async def _kept_plan_takes_a_free_pointer(db, owner: Optional[dict], stripe_subscription_id: Optional[str]) -> bool:
    """Lead's ruling, 17 Nov 2026 (money review of 621ae2d0). A kept plan that was rightly denied its barn's pointer
    (a living buyer's plan held it, or a store plan) was never given it afterwards: when that plan ended the barn
    dropped to the free limits with no pointer, the departed buyer's card went on being billed, the barn read as
    unpaid, and its managers could not buy (a plan was in force on the account). A renewal never points a barn.

    So at the kept plan's own ``customer.subscription.updated`` event, which Stripe sends at each renewal, the
    barn is pointed at it, with its limits, when: the plan is a barn's kept plan (``_stored_on_a_barn``), it is
    paying (``_PAYING``), the barn does not point at it already, and the pointer rule allows
    (``_kept_plan_takes_pointer``: never from a living buyer's plan in force, never from a store plan in force).
    Returns whether the barn was pointed. Nothing here is asked for a living buyer (``owner`` is None)."""
    if not owner:
        return False
    row = await db.subscriptions.find_one({"stripe_subscription_id": stripe_subscription_id}, {"_id": 0})
    if not row or (row.get("status") or "").strip().lower() not in _PAYING:
        return False
    if not await _stored_on_a_barn(db, owner, stripe_subscription_id, row):
        return False
    barn = await db.barns.find_one({"id": row["barn_id"]}, {"_id": 0, "subscription_id": 1}) or {}
    if barn.get("subscription_id") == stripe_subscription_id:
        return False
    if not await _kept_plan_takes_pointer(db, owner, row["barn_id"], stripe_subscription_id):
        return False
    limits = ({"subscription_entitlements": row["entitlements_snapshot"]}
              if row.get("entitlements_snapshot") is not None else {})
    await db.barns.update_one(
        {"id": row["barn_id"]},
        {"$set": {"subscription_id": stripe_subscription_id, "subscription_updated_at": _now_iso(), **limits}})
    return True


async def _keeps_barn_plan(db, owner: dict, barn_id: Optional[str],
                           stripe_subscription_id: Optional[str] = None,
                           plan_tier_code: Optional[str] = None,
                           billing_cycle: Optional[str] = None) -> bool:
    """Founder, 14 Nov 2026: "21g Keep Barn Plan" (lead's ruling, 15 Nov 2026). A plan whose buyer's account is
    deleted stays with the BARN it was bought for: it is not cancelled, the barn is pointed at it as for a living
    buyer, and it keeps billing the card that buyer entered until a manager replaces it or support acts (the
    founder's "21g Alert only": nothing is stopped automatically). Support is told from the rows themselves, not
    from this event (routes/subscriptions.barn_plans_whose_buyer_is_deleted; the admin alert
    ``barn_plan_buyer_deleted``).

    A plan first seen now is the barn's by the rule every handler files a plan by
    (``billing_workspace.billing_barn_for``), so the two cannot disagree: the plan's account is not the buyer's own
    workspace, the buyer could bill it, and that barn's record exists and is not a person's own account row.
    Deletion leaves the role and barn on the person's row and ``may_bill_barn`` judges placement, not account
    status, so a deleted manager whose home is the barn still reads as its buyer. One who managed it only through a
    membership row does not (deletion ends those rows): a plan of theirs first seen after the deletion is ended as
    before. So are a personal plan, a barn-tier plan bought before any barn existed (it is filed on the buyer's own
    workspace), and a plan for a barn the buyer could not bill.

    Only a BARN plan is ever the barn's (``core.barn_plan.BARN_TIERS``; the stored row's kind when there is one,
    else the event's): a manager's own plan that sits on the facility, from before personal plans were filed on a
    person's own account, is theirs and is ended (CodeRabbit on #1538, 16 Nov 2026).

    The question is asked once: a barn plan already stored on a barn is kept whoever bought it and whatever has
    changed since (``_stored_on_a_barn``). A plan the rule keeps after an earlier event tried to end it and Stripe
    did not confirm is no longer being ended, so what that attempt marked on the row is cleared. Stripe is read
    first: that attempt may have gone through with its reply lost, and a plan ended at Stripe is not kept. If
    Stripe cannot be read the event is retried, so the plan is neither kept on a guess nor ended."""
    from core import barn_plan
    row, stripe_sub = None, None
    if stripe_subscription_id:
        row = await db.subscriptions.find_one({"stripe_subscription_id": stripe_subscription_id}, {"_id": 0})
        # A plan already ended is never kept: an ended Stripe subscription cannot become active again, and its
        # payment stays marked for support. Stripe has two ended states, cancelled and expired unpaid
        # (core.barn_plan.STAYS); both are read (CodeRabbit on #1538).
        if ((row or {}).get("status") or "").strip().lower() in barn_plan.STAYS:
            return False
        if row and await _stored_on_a_barn(db, owner, stripe_subscription_id, row):
            return True
    if not barn_id or barn_id == billing_workspace.personal_workspace_id(owner):
        return False
    tier = normalize_plan_code((row or {}).get("plan_tier_code") or plan_tier_code)
    if tier not in barn_plan.BARN_TIERS:
        return False
    if await billing_workspace.billing_barn_for(db, barn_id, owner.get("id")) != barn_id:
        return False
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "id": 1, "billing_scope": 1, "account_type": 1})
    keep = bool(barn) and not billing_workspace.is_personal_row(barn)
    if keep and row and row.get("owner_deleted_cancel_failed_at"):
        try:
            stripe_sub = _as_dict(_retrieve_stripe_subscription(stripe_subscription_id))
            at_stripe = (stripe_sub.get("status") or "").strip().lower()
        except Exception as error:
            logger.exception("deleted-owner plan: %s has an unconfirmed cancel and Stripe could not be read",
                             stripe_subscription_id)
            raise _MetadataMissing(retryable=True, reason="stripe unreadable after an unconfirmed cancel") from error
        if at_stripe in barn_plan.STAYS:
            return False
    if keep and stripe_subscription_id:
        if stripe_sub is not None:
            # That attempt also left the row holding only who, where and a status. It is the barn's plan now, so it is
            # completed here from what Stripe just answered, whichever event keeps it: cycle, period, price, plan and
            # limits, as the handlers store a plan they see whole (lead's review of #1538: S3).
            plan = await _resolve_plan_for_snapshot(db, tier)
            price = ((stripe_sub.get("items") or {}).get("data") or [{}])[0].get("price") or {}
            whole = {"plan_id": (plan or {}).get("id") or tier, "plan_tier_code": tier,
                     "stripe_price_id": price.get("id"),
                     "status": stripe_sub.get("status"),
                     "current_period_start": _period_bounds(stripe_sub)[0],
                     "current_period_end": _period_bounds(stripe_sub)[1],
                     **_cancel_state(stripe_sub), "trial_end": _ts_to_iso(stripe_sub.get("trial_end")),
                     "entitlements_snapshot": (plan or {}).get("feature_limits") or {},
                     "updated_at": _now_iso(), "last_event_at": _now_iso(), **_recurring_money_fields(stripe_sub)}
            cycle = billing_cycle or (stripe_sub.get("metadata") or {}).get("billing_cycle") or row.get("billing_cycle")
            if cycle:
                whole["billing_cycle"] = cycle
            if price.get("unit_amount") is not None:
                whole["amount_cents"] = price["unit_amount"]
            if "pending_emails" not in row:
                whole["pending_emails"] = []
            await db.subscriptions.update_one({"stripe_subscription_id": stripe_subscription_id}, {"$set": whole})
            if await _kept_plan_takes_pointer(db, owner, barn_id, stripe_subscription_id):
                # And the barn is pointed at it here, with its limits: of the three handlers only two point a barn
                # at a plan they find already stored, so a plan kept on a retried subscription.updated event would
                # have left the barn billed and pointed at nothing (independent money review).
                await db.barns.update_one(
                    {"id": barn_id},
                    {"$set": {"subscription_id": stripe_subscription_id,
                              "subscription_entitlements": whole["entitlements_snapshot"],
                              "subscription_updated_at": _now_iso()}})
    if keep:
        # Ending a deleted owner's plan is audited (billing.subscription_cancelled_owner_deleted); so is keeping one,
        # once, when it is first judged kept. A plan already stored on its barn returned above, so a renewal or a
        # replay writes nothing more. No Stripe call is made to keep a plan.
        from core import audit
        if not await db.audit_log.find_one({"action": KEPT_AUDIT_ACTION, "resource_id": stripe_subscription_id}, {"_id": 1}):
            await audit.record(action=KEPT_AUDIT_ACTION, user=None, request=None, barn_id=barn_id,
                               resource_type="subscription", resource_id=stripe_subscription_id, outcome="success",
                               metadata={"owner_user_id": owner["id"], "plan_tier_code": tier, "stripe_cancel": False},
                               _db=db)
    if keep and stripe_subscription_id:
        # LAST: what an earlier attempt to end the plan left on the row, the "cancel failed" mark and the payment
        # marked for a refund decision. The plan is kept, so the payment bought the barn its plan and neither alert
        # is true of it. The mark is also what sends a retried event back through the completing, pointing and
        # auditing above, so it is cleared only once they are done: cleared first, a failure after it left the plan
        # billing with the barn pointed at nothing, and the retry skipped the repair (money review of 621ae2d0).
        await db.subscriptions.update_one(
            {"stripe_subscription_id": stripe_subscription_id},
            {"$unset": {"owner_deleted_cancel_failed_at": "", "owner_deleted_payment_at": "",
                        "owner_deleted_amount_cents": ""}})
    return keep


def _began_after_deletion(owner: dict, ts: Optional[int]) -> bool:
    """True when a plan that began charging at ``ts`` (epoch seconds) began after the owner's account was deleted."""
    deleted_at = _iso_to_dt(owner.get("deleted_at"))
    return bool(deleted_at and ts) and datetime.fromtimestamp(ts, timezone.utc) > deleted_at


def _as_dict(obj: Any) -> dict:
    if obj is None or isinstance(obj, dict):
        return obj or {}
    return obj.to_dict() if hasattr(obj, "to_dict") else dict(obj)


# The words this handler's cancel leaves on the plan at Stripe. A cancel is a DELETE, where Stripe ignores
# idempotency keys, so a read-back after a lost reply recognises our own cancel by them (lead, 12 Nov 2026).
DELETED_OWNER_CANCEL_COMMENT = "The owner's account was deleted"


async def _cancel_for_deleted_owner(db, *, owner: dict, barn_id: str, stripe_subscription_id: str,
                                    plan_tier_code: Optional[str], customer: Optional[str],
                                    amount_cents: Optional[int], charged_ts: Optional[int], paid: bool = True):
    """End a plan whose owner's account is deleted (lead, 12 Nov 2026): a deleted account is never billed. Called by
    checkout.session.completed, customer.subscription.created and .updated, before any of them writes an active row or
    moves a barn's plan pointer.

    - Cancelled at Stripe at once (invoice_now and prorate false; no idempotency key, since Stripe ignores one on a
      DELETE: a replayed event's repeat cancel errors on the cancelled plan). If the call errors or answers anything
      but "canceled", Stripe is read back: a plan cancelled with this handler's comment is ours (a lost reply); one
      cancelled otherwise (the account deletion's own cancel, support) is confirmed, but not recorded as ours.
    - "Paid after deletion" is decided by when the plan began charging (``charged_ts``): for a checkout, the completion
      event (the payment; a session opened before the deletion and paid after it counts), for a subscription event,
      the subscription's creation. Only a payment after the account's deleted_at stamps the row for a support alert
      (the payment taken is for support; refunding is the founder's call). A payment from before the deletion,
      delivered late, is ended without that alert.
    - If Stripe does not confirm the cancellation, the row is marked for support (a critical alert) and the event
      answers 502 so Stripe retries. A row first inserted here is never written as active for a plan Stripe reports
      cancelled.
    """
    now = _now_iso()
    deleted_at = _iso_to_dt(owner.get("deleted_at"))
    # A payment after the deletion needs evidence of a payment: a paid checkout, or an active subscription. A trialing,
    # incomplete or past-due plan is ended all the same, but support is not told a payment was taken.
    paid_late = paid and (deleted_at is None or not charged_ts or _began_after_deletion(owner, charged_ts))
    # A barn's plan (the session's barn is not the buyer's own workspace) is alerted whenever a payment was taken,
    # whatever the timing: the payer is gone, and support makes the barn whole (lead, 12 Nov 2026; the founder may
    # overturn it). The reason still says when the payment came.
    facility = barn_id != billing_workspace.personal_workspace_id(owner)
    paid_after = paid_late or (paid and facility)
    # Already ended by us (an earlier event for the same plan; Stripe does not order them): no second cancel, rewrite
    # or audit row (money review, 12 Nov 2026). Only what the earlier event could not know is added: the amount, which
    # only the checkout event carries, when a subscription event arrived first.
    local = await db.subscriptions.find_one({"stripe_subscription_id": stripe_subscription_id},
                                            {"_id": 0, "status": 1, "canceled_reason": 1, "owner_deleted_amount_cents": 1})
    if (local or {}).get("status") == "canceled" and \
            (local or {}).get("canceled_reason") in ("owner_deleted_before_payment", "account_deleted"):
        if paid_after and amount_cents is not None and local.get("owner_deleted_amount_cents") is None:
            await db.subscriptions.update_one(
                {"stripe_subscription_id": stripe_subscription_id},
                {"$set": {"owner_deleted_amount_cents": amount_cents, "updated_at": now,
                          **({"canceled_reason": "owner_deleted_before_payment"} if paid_late else {})},
                 "$min": {"owner_deleted_payment_at": now}})
        return barn_id, ("deleted_owner_plan_already_ended", stripe_subscription_id)
    base = {"id": stripe_subscription_id, "stripe_subscription_id": stripe_subscription_id, "barn_id": barn_id,
            "owner_user_id": owner["id"], "plan_tier_code": plan_tier_code, "stripe_customer_id": customer,
            "updated_at": now}
    if paid_after and amount_cents is not None:
        base["owner_deleted_amount_cents"] = amount_cents
    status, ours, seen, client = None, False, {}, None
    try:
        client = stripe_client()
        result = _as_dict(client.v1.subscriptions.cancel(
            stripe_subscription_id,
            params={"invoice_now": False, "prorate": False,
                    "cancellation_details": {"comment": DELETED_OWNER_CANCEL_COMMENT}}))
        status = result.get("status")
        ours = status == "canceled"
        seen = result
    except Exception:
        logger.exception("deleted-owner plan: cancel of %s failed or its outcome is unknown", stripe_subscription_id)
    if not ours and client is not None:
        try:
            seen = _as_dict(client.v1.subscriptions.retrieve(stripe_subscription_id))
            status = seen.get("status")
            ours = status == "canceled" and \
                ((seen.get("cancellation_details") or {}).get("comment") or "") == DELETED_OWNER_CANCEL_COMMENT
        except Exception:
            logger.exception("deleted-owner plan: could not read back %s", stripe_subscription_id)
    # The payment marker is set with $min on an existing row too: an unpaid event's failed cancel can insert the row
    # first, and the paid event that later completes the cancel must still mark it; an earlier marker is kept
    # (review, 12 Nov 2026).
    marker = {"$min": {"owner_deleted_payment_at": now}} if paid_after else {}
    from core import barn_plan
    # Ended at Stripe: cancelled, or expired unpaid (core.barn_plan.STAYS). An expired plan cannot be cancelled, so
    # reading its expiry as a cancel that failed had Stripe retry the event for good (CodeRabbit on #1538).
    if status not in barn_plan.STAYS:
        await db.subscriptions.update_one(
            {"stripe_subscription_id": stripe_subscription_id},
            {"$set": {**base, "owner_deleted_cancel_failed_at": now},
             "$setOnInsert": {"status": status or "active", "created_at": now}, **marker},
            upsert=True)
        raise _TransientStripeError(f"could not cancel {stripe_subscription_id} for a deleted owner")
    canceled_at = now if ours else (_ts_to_iso(seen.get("canceled_at")) or _ts_to_iso(seen.get("ended_at")) or now)
    fields = {**base, "status": status, "canceled_at": canceled_at,     # Stripe's own word for how it ended
              "ended_at": now if ours else (_ts_to_iso(seen.get("ended_at")) or canceled_at),
              "cancel_at_period_end": False}
    if ours:
        fields["canceled_reason"] = "owner_deleted_before_payment" if paid_late else "account_deleted"
    await db.subscriptions.update_one(
        {"stripe_subscription_id": stripe_subscription_id},
        {"$set": fields,
         "$setOnInsert": {"created_at": now}, **marker,
         "$unset": {"owner_deleted_cancel_failed_at": ""}},
        upsert=True)
    if ours:
        await ledger.record(db, key=f"stripe:cancel:{stripe_subscription_id}:deleted", account_id=barn_id,
                            source=ledger.SOURCE_STRIPE, kind=ledger.KIND_CANCELED, at=now,
                            refs={"stripe_subscription_id": stripe_subscription_id, "terminal": True,
                                  "reason": fields["canceled_reason"]})
        from core import audit
        await audit.record(action="billing.subscription_cancelled_owner_deleted", user=None, request=None,
                           barn_id=barn_id, resource_type="subscription", resource_id=stripe_subscription_id,
                           outcome="success", metadata={"owner_user_id": owner["id"], "amount_cents": amount_cents,
                                                        "paid_after_deletion": paid_after, "refund": False}, _db=db)
    return barn_id, ("deleted_owner_plan_ended", stripe_subscription_id)


async def _h_checkout_session_completed(db, event):
    session = (event.get("data") or {}).get("object") or {}
    metadata = session.get("metadata") or {}
    barn_id = metadata.get("barn_id")
    stripe_subscription_id = session.get("subscription")
    plan_tier_code = normalize_plan_code(metadata.get("plan_tier_code"))
    billing_cycle = metadata.get("billing_cycle")
    if metadata.get("dunning_fee_for") and (session.get("mode") or "") == "payment":
        # #960: a Checkout carrying only the reinstatement fee, for a barn with a live plan.
        from core.dunning import record_fee_checkout_completed
        pi_id = _ref_id(session.get("payment_intent"))
        if pi_id:
            # Ties a later refund or chargeback of this payment to its barn: it has no invoice to go by.
            await db.payments.update_one(
                {"stripe_payment_intent_id": pi_id},
                {"$set": {"barn_id": barn_id, "dunning_fee_for": metadata["dunning_fee_for"],
                          "amount_cents": session.get("amount_total") or 0, "currency": session.get("currency"),
                          "status": "succeeded", "updated_at": _now_iso()},
                 "$setOnInsert": {"id": pi_id, "stripe_payment_intent_id": pi_id, "created_at": _now_iso()}},
                upsert=True,
            )
            await _record_fee_paid(db, pi_id, barn_id, metadata["dunning_fee_for"], session.get("amount_total"),
                                   event.get("created"), stripe_checkout_session_id=session.get("id"))
        await record_fee_checkout_completed(db, metadata["dunning_fee_for"])
        return barn_id, ("dunning_fee_checkout_completed", metadata["dunning_fee_for"])
    if not stripe_subscription_id and (session.get("mode") or "") == "payment":
        raise _NotSubscriptionEvent("one-time checkout; handled by its own endpoint")
    if not (barn_id and stripe_subscription_id and plan_tier_code):
        # 15.A contract: this metadata is always present on OUR sessions.
        raise _MetadataMissing(retryable=False, reason="missing required metadata")

    # Lead, 12 Nov 2026: a Checkout session opened before the account was deleted and paid after it must never start a
    # plan that bills a deleted owner. Cancel it at once, record why, and leave the payment for support (whether it is
    # refunded is the founder's call). A real barn's plan is kept instead (21g-a, _keeps_barn_plan) and takes the
    # ordinary path below.
    owner = await _deleted_owner(db, metadata.get("owner_user_id"))
    if owner and not await _keeps_barn_plan(db, owner, barn_id, stripe_subscription_id, plan_tier_code, billing_cycle):
        return await _cancel_for_deleted_owner(
            db, owner=owner, barn_id=barn_id, stripe_subscription_id=stripe_subscription_id,
            plan_tier_code=plan_tier_code, customer=_ref_id(session.get("customer")),
            amount_cents=session.get("amount_total"), charged_ts=event.get("created"),
            # A $0 first invoice (a free trial) can report "paid": money taken needs a positive amount too.
            paid=(session.get("payment_status") or "paid") == "paid" and (session.get("amount_total") is None
                                                                        or session.get("amount_total") > 0))

    # Idempotent path — if a subscription row already exists, ensure barn
    # pointer is repaired (same contract as the 15.A handler).
    existing = await db.subscriptions.find_one(
        {"stripe_subscription_id": stripe_subscription_id}
    )
    if existing:
        # Repair the stored barn, unless the stored row is a personal plan a
        # non-manager attached to a facility before the fix.
        barn_id = await billing_workspace.billing_barn_for(
            db, existing.get("barn_id") or barn_id, existing.get("owner_user_id") or metadata.get("owner_user_id"))
        await record_billing_barn(db, stripe_subscription_id, barn_id)  # #960: which barn it bills, once
        if barn_id != existing.get("barn_id"):
            return barn_id, ("checkout_replay_not_repointed", stripe_subscription_id)
        if await _kept_plan_takes_pointer(db, owner, barn_id, stripe_subscription_id):
            # A kept plan (its buyer's account is deleted) brings its limits with its pointer. It may take the
            # pointer only now: stored earlier while a living buyer's plan held it, and that plan has since ended
            # and left the barn on the free limits. (This write was removed at 621ae2d0 because no test failed
            # without it; the test was what was missing.) A living buyer's replay repairs the pointer, as before.
            kept_limits = ({"subscription_entitlements": existing["entitlements_snapshot"]}
                           if owner and existing.get("entitlements_snapshot") is not None else {})
            await db.barns.update_one(
                {"id": barn_id},
                {
                    "$set": {
                        "subscription_id": stripe_subscription_id,
                        "subscription_updated_at": _now_iso(),
                        **kept_limits,
                    },
                    "$setOnInsert": {"id": barn_id, "created_at": _now_iso()},
                },
                upsert=True,
            )
        await sync_account_subscription_by_id(db, stripe_subscription_id=stripe_subscription_id)
        return barn_id, ("checkout_replay", stripe_subscription_id)

    stripe_sub = _safe_stripe_retrieve(
        lambda: _retrieve_stripe_subscription(stripe_subscription_id)
    )
    plan = await _resolve_plan_for_snapshot(db, plan_tier_code)
    snapshot = (plan or {}).get("feature_limits") or {}
    items = (stripe_sub.get("items") or {}).get("data") or [{}]
    price_id = (items[0].get("price") or {}).get("id")
    # A buyer who may not bill the session's barn (a facility they do not
    # manage) gets the subscription on their own workspace instead.
    barn_id = await billing_workspace.billing_barn_for(db, barn_id, metadata.get("owner_user_id"))

    sub_doc = {
        "id": stripe_subscription_id,
        "barn_id": barn_id,
        "owner_user_id": metadata.get("owner_user_id"),
        "plan_id": (plan or {}).get("id") or plan_tier_code,
        "plan_tier_code": plan_tier_code,
        "stripe_customer_id": _ref_id(session.get("customer")),
        "stripe_subscription_id": stripe_subscription_id,
        "stripe_price_id": price_id,
        "status": stripe_sub.get("status"),
        "billing_cycle": billing_cycle,
        "current_period_start": _period_bounds(stripe_sub)[0],
        "current_period_end": _period_bounds(stripe_sub)[1],
        **_cancel_state(stripe_sub),
        "trial_end": _ts_to_iso(stripe_sub.get("trial_end")),
        "entitlements_snapshot": snapshot,
        "pending_emails": [],
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "last_event_at": _now_iso(),
        # P01-F: currency, live mode and recurring discount for the admin contract.
        **_recurring_money_fields(stripe_sub),
    }
    await db.subscriptions.insert_one(sub_doc)
    await record_billing_barn(db, stripe_subscription_id, barn_id)  # #960: which barn it bills, once
    if await _kept_plan_takes_pointer(db, owner, barn_id, stripe_subscription_id):
        await db.barns.update_one(
            {"id": barn_id},
            {
                "$set": {
                    "subscription_id": stripe_subscription_id,
                    "subscription_entitlements": snapshot,
                    "subscription_updated_at": _now_iso(),
                },
                "$setOnInsert": {"id": barn_id, "created_at": _now_iso()},
            },
            upsert=True,
        )
    await sync_account_subscription_records(db, sub_doc)
    return barn_id, ("checkout_created", stripe_subscription_id)


async def _creators_own_account(db, barn_id) -> Optional[str]:
    """The own workspace of the person who created this barn by sign-up (core.barn_joining.create_own_barn), or None
    for any other account: a barn made another way, or a person's own workspace."""
    from core import barn_plan
    from core.billing_workspace import personal_workspace_id
    if not isinstance(barn_id, str) or not barn_id:
        return None
    barn = await db.barns.find_one({"id": barn_id, "source": barn_plan.BARN_SOURCE}, {"_id": 0, "created_by": 1})
    creator = (barn or {}).get("created_by")
    return personal_workspace_id({"id": creator}) if isinstance(creator, str) and creator else None


async def _h_subscription_created(db, event):
    obj = (event.get("data") or {}).get("object") or {}
    stripe_subscription_id = obj.get("id")
    if not stripe_subscription_id:
        raise _MetadataMissing(retryable=False, reason="missing subscription id")
    metadata = obj.get("metadata") or {}
    existing = await _resolve_subscription_local(db, stripe_subscription_id)
    # A stored row is re-checked too: a personal plan a non-manager attached to
    # a facility before the fix must not repoint it on a redelivery.
    barn_id = await billing_workspace.billing_barn_for(
        db, (existing or {}).get("barn_id") or metadata.get("barn_id"),
        (existing or {}).get("owner_user_id") or metadata.get("owner_user_id"))
    if not barn_id:
        raise _MetadataMissing(retryable=True, reason="barn_id not resolvable yet")
    owner = await _deleted_owner(db, (existing or {}).get("owner_user_id") or metadata.get("owner_user_id"))
    # A deleted owner's plan already ended here (cancelled by the deletion itself or this handler, or expired unpaid)
    # stays ended: an ended Stripe subscription cannot become active again, so a later event is a stale snapshot
    # (Stripe does not order events) and must never rewrite the row or repoint a barn (review, 12 Nov 2026). Both of
    # Stripe's ended states are read (core.barn_plan.STAYS; money review and CodeRabbit on #1557).
    from core import barn_plan
    if owner and ((existing or {}).get("status") or "").strip().lower() in barn_plan.STAYS:
        return barn_id, ("deleted_owner_plan_already_ended", stripe_subscription_id)
    # 21g-a: a deleted buyer's BARN plan already stored on a barn stays filed there. The re-check above files a stored row
    # by what its buyer's row says today; for a departed person that row is not theirs to change any more, and
    # re-filed to their own account the barn's plan would be ended at its next event (_stored_on_a_barn: asked once).
    if owner and existing and await _stored_on_a_barn(db, owner, stripe_subscription_id, existing):
        barn_id = existing["barn_id"]
    # Only a plan that began after the deletion (a checkout paid after it): an older plan of a deleted owner, such as
    # a facility's plan bought before 12 Nov by a manager since deleted, is never ended by a renewal event (money
    # review, 12 Nov 2026: another person never changes someone's billing).
    # Or a barn's plan this handler has never recorded (its checkout webhook was delayed past the buyer's deletion,
    # which therefore never saw it): ended and alerted like a late checkout (lead, 12 Nov 2026). A barn plan already
    # recorded here is an older plan and keeps main's path. Since 21g-a a REAL barn's plan is never ended here
    # (_keeps_barn_plan): what is still ended is a plan for a barn with no record, or one the buyer could not bill.
    session_barn = (existing or {}).get("barn_id") or metadata.get("barn_id")
    unseen_barn_plan = owner and not existing and session_barn and \
        session_barn != billing_workspace.personal_workspace_id(owner)
    if owner and (obj.get("status") or "").strip().lower() in _DELETED_OWNER_CHARGING and \
            (_began_after_deletion(owner, obj.get("created")) or unseen_barn_plan) and \
            not await _keeps_barn_plan(db, owner, session_barn if unseen_barn_plan else barn_id,
                                       stripe_subscription_id, metadata.get("plan_tier_code"),
                                       metadata.get("billing_cycle")):
        return await _cancel_for_deleted_owner(
            db, owner=owner, barn_id=session_barn if unseen_barn_plan else barn_id,
            stripe_subscription_id=stripe_subscription_id,
            plan_tier_code=normalize_plan_code(metadata.get("plan_tier_code")) or (existing or {}).get("plan_tier_code"),
            customer=_ref_id(obj.get("customer")), amount_cents=None, charged_ts=obj.get("created"),
            paid=(obj.get("status") or "").strip().lower() == "active")
    # Same upsert contract as checkout — idempotent.
    plan_tier_code = normalize_plan_code(
        metadata.get("plan_tier_code")
        or (await _resolve_subscription_local(db, stripe_subscription_id) or {}).get("plan_tier_code")
    )
    plan = await _resolve_plan_for_snapshot(db, plan_tier_code)
    snapshot = (plan or {}).get("feature_limits") or {}
    items = (obj.get("items") or {}).get("data") or [{}]
    price_id = (items[0].get("price") or {}).get("id")
    # Phase 15.G — persist amount_cents (Stripe `unit_amount`) so the
    # admin billing dashboard MRR fallback + invoice ledger never needs a
    # round-trip to the Stripe API to find the line-item amount.
    # Round-2 (Codex should-fix): only set when the field is present so
    # an event without unit_amount cannot overwrite a known nonzero value.
    raw_amount = (items[0].get("price") or {}).get("unit_amount")
    set_doc = {
        "barn_id": barn_id,
        "stripe_subscription_id": stripe_subscription_id,
        "stripe_customer_id": _ref_id(obj.get("customer")),
        "stripe_price_id": price_id,
        "plan_tier_code": plan_tier_code,
        "status": obj.get("status"),
        "current_period_start": _period_bounds(obj)[0],
        "current_period_end": _period_bounds(obj)[1],
        **_cancel_state(obj),
        "trial_end": _ts_to_iso(obj.get("trial_end")),
        "entitlements_snapshot": snapshot,
        "updated_at": _now_iso(),
        "last_event_at": _now_iso(),
    }
    if raw_amount is not None:
        set_doc["amount_cents"] = raw_amount
    set_doc.update(_recurring_money_fields(obj))  # P01-F
    # Stripe's ended statuses are terminal and its events are not ordered: a "created" that arrives after the end
    # is an old snapshot (#960 finding 1), as a late update is. It must not bring the plan back, repoint the barn,
    # or touch the dunning of a debt that ended owing. The rule is in the write, not in a check on the row read at
    # the top of this handler, because the plan can end between that read and this write.
    incoming_status = (obj.get("status") or "").strip().lower()
    still_open = ({} if incoming_status in _ENDED_SUBSCRIPTION_STATUSES
                  else {"status": {"$nin": sorted(_ENDED_SUBSCRIPTION_STATUSES)}})
    row_filter = {"stripe_subscription_id": stripe_subscription_id, **still_open}
    if existing:
        # A row was read: update it, never insert. No match means it ended meanwhile.
        landed = (await db.subscriptions.update_one(row_filter, {"$set": set_doc})).matched_count == 1
    else:
        try:
            await db.subscriptions.update_one(
                row_filter,
                {
                    "$set": set_doc,
                    "$setOnInsert": {
                        "id": stripe_subscription_id,
                        "owner_user_id": metadata.get("owner_user_id"),
                        "billing_cycle": metadata.get("billing_cycle"),
                        "pending_emails": [],
                        "created_at": _now_iso(),
                    },
                },
                upsert=True,
            )
            landed = True
        except DuplicateKeyError:
            # No row was read and one is there now: the unique index on stripe_subscription_id (core/lifespan.py)
            # turned the insert away. Either the plan was stored and ended in between, which the filter refused; or
            # another first delivery for this plan (its "updated" often arrives with its "created") inserted the
            # row at the same moment, and it is live. MongoDB retries such an insert itself only for a filter that
            # is the key alone, which this one is not. So the write is made again as a plain update under the same
            # rule: it lands on a live row and not on an ended one (independent review, 13 Nov 2026).
            landed = (await db.subscriptions.update_one(row_filter, {"$set": set_doc})).matched_count == 1
    if not landed:
        logger.warning("subscription %s has ended; a late %r created event is ignored",
                       stripe_subscription_id, incoming_status)
        return barn_id, ("subscription_created_after_end_ignored", stripe_subscription_id)
    await record_billing_barn(db, stripe_subscription_id, barn_id)  # #960: which barn it bills, once
    # Codex round-3 #4: also stamp barn pointer + entitlements snapshot so an
    # out-of-order `customer.subscription.created` (arrived before our
    # checkout.session.completed) still produces a consistent barn record.
    if await _kept_plan_takes_pointer(db, owner, barn_id, stripe_subscription_id):
        await db.barns.update_one(
            {"id": barn_id},
            {
                "$set": {
                    "subscription_id": stripe_subscription_id,
                    "subscription_entitlements": snapshot,
                    "subscription_updated_at": _now_iso(),
                },
                "$setOnInsert": {"id": barn_id, "created_at": _now_iso()},
            },
            upsert=True,
        )
    await sync_account_subscription_by_id(db, stripe_subscription_id=stripe_subscription_id)
    # FF-35-R006: a new subscription lifts a read-only state the barn's old one left behind.
    await sync_dunning_state(db, subscription_id=stripe_subscription_id, status=obj.get("status"))
    return barn_id, ("subscription_created", stripe_subscription_id)


async def _h_subscription_updated(db, event):
    obj = (event.get("data") or {}).get("object") or {}
    stripe_subscription_id = obj.get("id")
    local = await _resolve_subscription_local(db, stripe_subscription_id)
    metadata = obj.get("metadata") or {}
    barn_id = (local or {}).get("barn_id") or await billing_workspace.billing_barn_for(
        db, metadata.get("barn_id"), metadata.get("owner_user_id"))
    if not barn_id:
        raise _MetadataMissing(retryable=True, reason="barn_id not resolvable yet")
    owner = await _deleted_owner(db, (local or {}).get("owner_user_id") or metadata.get("owner_user_id"))
    # A deleted owner's plan already ended here (cancelled by the deletion itself or this handler, or expired unpaid)
    # stays ended: an ended Stripe subscription cannot become active again, so a later event is a stale snapshot
    # (Stripe does not order events) and must never rewrite the row or repoint a barn (review, 12 Nov 2026). Both of
    # Stripe's ended states are read (core.barn_plan.STAYS).
    from core import barn_plan
    ended_here = ((local or {}).get("status") or "").strip().lower() in barn_plan.STAYS
    if owner and ended_here:
        return barn_id, ("deleted_owner_plan_already_ended", stripe_subscription_id)
    # The same holds for a buyer whose account is not deleted, for an event that is not itself an end: the row's
    # own write below refuses it (``plan_already_ended``).
    # Only a plan that began after the deletion (a checkout paid after it): an older plan of a deleted owner, such as
    # a facility's plan bought before 12 Nov by a manager since deleted, is never ended by a renewal event (money
    # review, 12 Nov 2026: another person never changes someone's billing).
    # Or a barn's plan this handler has never recorded (its checkout webhook was delayed past the buyer's deletion,
    # which therefore never saw it): ended and alerted like a late checkout (lead, 12 Nov 2026). A barn plan already
    # recorded here is an older plan and keeps main's path. Since 21g-a a REAL barn's plan is never ended here
    # (_keeps_barn_plan): what is still ended is a plan for a barn with no record, or one the buyer could not bill.
    session_barn = (local or {}).get("barn_id") or metadata.get("barn_id")
    unseen_barn_plan = owner and not local and session_barn and \
        session_barn != billing_workspace.personal_workspace_id(owner)
    if owner and (obj.get("status") or "").strip().lower() in _DELETED_OWNER_CHARGING and \
            (_began_after_deletion(owner, obj.get("created")) or unseen_barn_plan) and \
            not await _keeps_barn_plan(db, owner, session_barn if unseen_barn_plan else barn_id,
                                       stripe_subscription_id, metadata.get("plan_tier_code"),
                                       metadata.get("billing_cycle")):
        return await _cancel_for_deleted_owner(
            db, owner=owner, barn_id=session_barn if unseen_barn_plan else barn_id,
            stripe_subscription_id=stripe_subscription_id,
            plan_tier_code=normalize_plan_code(metadata.get("plan_tier_code")) or (local or {}).get("plan_tier_code"),
            customer=_ref_id(obj.get("customer")), amount_cents=None, charged_ts=obj.get("created"),
            paid=(obj.get("status") or "").strip().lower() == "active")
    items = (obj.get("items") or {}).get("data") or [{}]
    new_price_id = (items[0].get("price") or {}).get("id")

    # Codex round-3 #4 / round-4 blocker: when there's no local row, we must
    # produce a FULL record (plan_tier_code + entitlements_snapshot + barn
    # mirror) — not a partial one that we'd then mark `ok` and never repair.
    # If metadata doesn't have enough to fully reconstruct, retry until a
    # fuller event arrives.
    if not local:
        plan_tier_code = normalize_plan_code(metadata.get("plan_tier_code"))
        if not plan_tier_code:
            # Try resolving via the price id against our local plan catalog.
            if new_price_id:
                # The price step's rule: the code is read through its aliases, and only a code the app's own list
                # of plans has is recorded. A price found on a row under any other code cannot be resolved here, and
                # the event goes back to Stripe to retry, as it did before six-month ids were read. Recorded under
                # such a code, the plan made the account sync fail on every later event (independent money review).
                plan_by_price = await _plan_for_price(db, new_price_id)
                found_code = (plan_by_price or {}).get("tier_code")
                found_code = normalize_plan_code(found_code) if found_code else None
                if found_code in CANONICAL_PLAN_CODES:
                    plan_tier_code = found_code
        if not plan_tier_code:
            raise _MetadataMissing(
                retryable=True,
                reason="no local row and plan_tier_code not resolvable from metadata or price",
            )
        plan = await _resolve_plan_for_snapshot(db, plan_tier_code)
        snapshot = (plan or {}).get("feature_limits") or {}
        raw_amount = (items[0].get("price") or {}).get("unit_amount")
        set_doc = {
            "barn_id": barn_id,
            "stripe_subscription_id": stripe_subscription_id,
            "stripe_customer_id": _ref_id(obj.get("customer")),
            "stripe_price_id": new_price_id,
            "plan_id": (plan or {}).get("id") or plan_tier_code,
            "plan_tier_code": plan_tier_code,
            "status": obj.get("status"),
            "current_period_start": _period_bounds(obj)[0],
            "current_period_end": _period_bounds(obj)[1],
            **_cancel_state(obj),
            "trial_end": _ts_to_iso(obj.get("trial_end")),
            "entitlements_snapshot": snapshot,
            "updated_at": _now_iso(),
            "last_event_at": _now_iso(),
        }
        if raw_amount is not None:
            set_doc["amount_cents"] = raw_amount
        set_doc.update(_recurring_money_fields(obj))  # P01-F
        await db.subscriptions.update_one(
            {"stripe_subscription_id": stripe_subscription_id},
            {
                "$set": set_doc,
                "$setOnInsert": {
                    "id": stripe_subscription_id,
                    "owner_user_id": metadata.get("owner_user_id"),
                    "billing_cycle": metadata.get("billing_cycle"),
                    "pending_emails": [],
                    "created_at": _now_iso(),
                },
            },
            upsert=True,
        )
        if await _kept_plan_takes_pointer(db, owner, barn_id, stripe_subscription_id):
            await db.barns.update_one(
                {"id": barn_id},
                {
                    "$set": {
                        "subscription_id": stripe_subscription_id,
                        "subscription_entitlements": snapshot,
                        "subscription_updated_at": _now_iso(),
                    },
                    "$setOnInsert": {"id": barn_id, "created_at": _now_iso()},
                },
                upsert=True,
            )
        await record_billing_barn(db, stripe_subscription_id, barn_id)  # #960: which barn it bills, once
        await sync_account_subscription_by_id(db, stripe_subscription_id=stripe_subscription_id)
        await sync_dunning_state(db, subscription_id=stripe_subscription_id, status=obj.get("status"))
        return barn_id, ("subscription_updated_bootstrapped", stripe_subscription_id, plan_tier_code)

    # ---------- Existing local row: standard update path ----------
    incoming_status = (obj.get("status") or "").strip().lower()
    new_raw_amount = (items[0].get("price") or {}).get("unit_amount")
    set_doc = {
        "barn_id": barn_id,
        "stripe_subscription_id": stripe_subscription_id,
        "stripe_customer_id": _ref_id(obj.get("customer")),
        "status": obj.get("status"),
        "current_period_start": _period_bounds(obj)[0],
        "current_period_end": _period_bounds(obj)[1],
        **_cancel_state(obj),
        "trial_end": _ts_to_iso(obj.get("trial_end")),
        "stripe_price_id": new_price_id,
        "updated_at": _now_iso(),
        "last_event_at": _now_iso(),
    }
    if new_raw_amount is not None:
        set_doc["amount_cents"] = new_raw_amount
    set_doc.update(_recurring_money_fields(obj))  # P01-F
    # An ended plan stays ended, whoever bought it: an event that is not itself an end is stored only on a row that
    # has not ended, and nothing after this write runs when it did not apply. Such an event used to rewrite the
    # ended row as in force (its account mirrors with it), and a second one then found a plan that no longer read
    # as ended. The condition is the write's own, not a read before it: the plan's end (Stripe's deleted event,
    # handled meanwhile) can land after this handler read the row, and must not be written over. An event that
    # reports the end again is still stored, as before (independent money review of the re-point change, 17 Nov
    # 2026; CodeRabbit, #960). Stripe's ended statuses are terminal, so such an update is a stale event; stored, it
    # would also restart the dunning clock of a settled or ended-owing debt (#960 review). The ended states are
    # this handler's own set, which reads both spellings of cancelled and so covers ``core.barn_plan.STAYS``. This
    # write is the only place the rule is asked, so it has one answer.
    still_open = ({} if incoming_status in _ENDED_SUBSCRIPTION_STATUSES
                  else {"status": {"$nin": sorted(_ENDED_SUBSCRIPTION_STATUSES)}})
    if not still_open:
        # #960: an end stored here owes its end check until it has run (core.dunning.mark_end_check_pending).
        from core.dunning import mark_end_check_pending
        await mark_end_check_pending(db, stripe_subscription_id)
    stored = await db.subscriptions.update_one(
        {"stripe_subscription_id": stripe_subscription_id, **still_open}, {"$set": set_doc},
    )
    if still_open and not getattr(stored, "matched_count", 1):
        logger.warning("subscription %s has ended; a %r update for it is ignored",
                       stripe_subscription_id, incoming_status)
        return barn_id, ("plan_already_ended", stripe_subscription_id)
    summary_parts = ["subscription_updated", stripe_subscription_id]
    # Entitlements refresh on price change. The event's price is already stored (above), so if this step fails
    # part-way Stripe's redelivery sees no change of price and does not come here again: it takes the ``elif``
    # below, which puts right whatever this step left undone. Before that repair existed nothing did, and the
    # limits stayed the old plan's until another change of price (recorded on #1557; the lead's ruling on #1566).
    if local and new_price_id and new_price_id != local.get("stripe_price_id"):
        # The plan this price sells, by any of its periods' price ids. The catalog is written by today's plan codes
        # and nothing is removed from it, so the price may be found on a leftover row. The plan kind is read through
        # the code's aliases, and the change is applied only for a code the app's own list of plans has: stored on a
        # plan, any other code makes the account sync below fail on this event and on every later one of the plan.
        # Such a row is treated as a price the catalog does not know. The plan id and the limits come from the
        # catalog's own row for the kind, as the repair reads them, so the two leave the same values on the row
        # (CodeRabbit on #1572: with six-month ids read, a six-month price on such a row would now be matched).
        new_plan = await _plan_for_price(db, new_price_id)
        found_code = (new_plan or {}).get("tier_code")
        new_tier_code = normalize_plan_code(found_code) if found_code else None
        if found_code and new_tier_code not in CANONICAL_PLAN_CODES:
            logger.warning("subscription %s moved to price %s, found on a catalog row under a code the app does not "
                           "know (%r): the price is stored and the plan kind is left as it is",
                           stripe_subscription_id, new_price_id, found_code)
        if new_tier_code in CANONICAL_PLAN_CODES:
            updated_sub = await _resolve_subscription_local(db, stripe_subscription_id)
            own_plan = await _resolve_plan_for_snapshot(db, new_tier_code)
            await db.subscriptions.update_one(
                {"stripe_subscription_id": stripe_subscription_id},
                {"$set": {"plan_tier_code": new_tier_code, "plan_id": (own_plan or {}).get("id") or new_tier_code}},
            )
            updated_sub["plan_tier_code"] = new_tier_code
            await _refresh_entitlements(db, updated_sub, new_tier_code)
            summary_parts.append(f"price_changed:{new_tier_code}")
    elif local and await _repair_plan_values(db, local, stripe_subscription_id, new_price_id):
        summary_parts.append("plan_values_repaired")
    # A kept plan that was denied its barn's pointer takes it here once the rule allows. AFTER a price change in
    # this event is stored and its limits refreshed (CodeRabbit on #1557, twice): the question is asked of the plan
    # as it now is, so a kept barn plan switched to a person's own price here is never pointed at; and the pointer
    # is taken with the limits already stored on the row, so a failure here leaves nothing for a retry to lose (the
    # retried event sees no price change, and the repair above finds nothing stale). Before the account sync, which
    # follows the pointer.
    if await _kept_plan_takes_a_free_pointer(db, owner, stripe_subscription_id):
        summary_parts.append("kept_plan_pointed")
    # An account that let this plan go when it went unpaid is pointed back at it once it is in force again
    # (``_point_back_at_recovered_plan``). After the price step, so the limits are the plan's as it now is; before
    # the account sync, which follows the pointer.
    if await _point_back_at_recovered_plan(db, stripe_subscription_id):
        summary_parts.append("plan_pointed_back")
    await sync_account_subscription_by_id(db, stripe_subscription_id=stripe_subscription_id)
    if (obj.get("status") or "").strip().lower() in {"canceled", "cancelled", "unpaid", "incomplete_expired"}:
        await _mirror_inactive_subscription_to_barn(
            db,
            barn_id=barn_id,
            stripe_subscription_id=stripe_subscription_id,
        )
    await sync_dunning_state(db, subscription_id=stripe_subscription_id, status=obj.get("status"))
    await _record_cancellation(db, barn_id, stripe_subscription_id, obj)
    return barn_id, tuple(summary_parts)


async def _h_subscription_deleted(db, event):
    obj = (event.get("data") or {}).get("object") or {}
    stripe_subscription_id = obj.get("id")
    local = await _resolve_subscription_local(db, stripe_subscription_id)
    if not local:
        raise _MetadataMissing(retryable=False, reason="no local subscription to cancel")
    barn_id = local.get("barn_id")
    from core.barn_plan import LEFT_FIELD
    from core.dunning import mark_end_check_pending
    await mark_end_check_pending(db, stripe_subscription_id)   # #960: before the ended write, cleared by the check
    await db.subscriptions.update_one(
        {"stripe_subscription_id": stripe_subscription_id},
        {"$set": {
            "status": "canceled",
            "canceled_at": _now_iso(),
            "updated_at": _now_iso(),
            "last_event_at": _now_iso(),
         },
         # An ended plan is no longer one a barn-plan move left behind.
         "$unset": {LEFT_FIELD: ""}},
    )
    # The account is the one the row is filed on NOW, read after the write. A barn plan moves to the barn its buyer
    # creates (core.barn_plan), and that can commit between this handler's first read and its write: the row is then
    # cancelled on the barn while the plan is "let go" on the person's own account, which no longer holds it, and
    # the barn keeps its pointer and paid limits for a plan that has ended. No later event comes to put that right
    # (the lead's review of #1466, 15 Nov 2026).
    stored = await db.subscriptions.find_one({"stripe_subscription_id": stripe_subscription_id}, {"_id": 0, "barn_id": 1})
    barn_id = (stored or {}).get("barn_id") or barn_id
    if barn_id:
        await _mirror_inactive_subscription_to_barn(
            db,
            barn_id=barn_id,
            stripe_subscription_id=stripe_subscription_id,
        )
    await sync_account_subscription_by_id(db, stripe_subscription_id=stripe_subscription_id)
    # FF-35-R006: an ended subscription no longer holds its barn read-only.
    await sync_dunning_state(db, subscription_id=stripe_subscription_id, status="canceled")
    # #960: a past-due subscription that ends still owes unless its invoices and fee are already settled.
    from core.dunning import record_subscription_ended
    await record_subscription_ended(db, stripe_subscription_id)
    if barn_id:
        await ledger.record(db, key=f"stripe:cancel:{stripe_subscription_id}:deleted", account_id=barn_id,
                            source=ledger.SOURCE_STRIPE, kind=ledger.KIND_CANCELED,
                            at=_ts_to_iso(obj.get("ended_at")) or _ts_to_iso(event.get("created")),
                            refs={"stripe_subscription_id": stripe_subscription_id, "terminal": True})
    return barn_id, ("subscription_deleted", stripe_subscription_id)


async def _h_subscription_trial_will_end(db, event):
    obj = (event.get("data") or {}).get("object") or {}
    stripe_subscription_id = obj.get("id")
    local = await _resolve_subscription_local(db, stripe_subscription_id)
    barn_id = (local or {}).get("barn_id") or ((obj.get("metadata") or {}).get("barn_id"))
    if not barn_id:
        raise _MetadataMissing(retryable=True, reason="barn_id not resolvable yet")
    await db.subscriptions.update_one(
        {"stripe_subscription_id": stripe_subscription_id},
        {
            "$set": {
                "trial_will_end_at": _ts_to_iso(obj.get("trial_end")),
                "updated_at": _now_iso(),
                "last_event_at": _now_iso(),
            },
            "$addToSet": {"pending_emails": "trial_will_end"},
        },
    )
    return barn_id, ("trial_will_end", stripe_subscription_id)


async def _resolve_invoice_barn(db, invoice_obj: dict) -> Optional[str]:
    sub_id = _invoice_subscription_id(invoice_obj)
    if sub_id:
        sub = await _resolve_subscription_local(db, sub_id)
        if sub:
            return sub.get("barn_id")
    cust = invoice_obj.get("customer")
    if cust:
        sub = await db.subscriptions.find_one({"stripe_customer_id": cust}, {"_id": 0})
        if sub:
            return sub.get("barn_id")
    # The subscription's own metadata rides on its invoices (basil onward);
    # our Checkout stamps barn_id there since Directive 23.
    return _invoice_subscription_metadata(invoice_obj).get("barn_id") or None


async def _upsert_subscription_invoice(db, invoice_obj: dict, barn_id: str, *, extra_set: Optional[dict] = None) -> str:
    stripe_invoice_id = invoice_obj.get("id")
    sub_id = _invoice_subscription_id(invoice_obj)
    set_doc = {
        "barn_id": barn_id,
        "subscription_id": sub_id,
        "stripe_invoice_id": stripe_invoice_id,
        "stripe_customer_id": _ref_id(invoice_obj.get("customer")),
        "amount_cents": invoice_obj.get("amount_due") or invoice_obj.get("amount_paid") or 0,
        "currency": invoice_obj.get("currency"),
        "status": invoice_obj.get("status"),
        "hosted_invoice_url": invoice_obj.get("hosted_invoice_url"),
        "invoice_pdf_url": invoice_obj.get("invoice_pdf"),
        "period_start": _ts_to_iso(invoice_obj.get("period_start")),
        "period_end": _ts_to_iso(invoice_obj.get("period_end")),
        "due_date": _ts_to_iso(invoice_obj.get("due_date")),
        "updated_at": _now_iso(),
    }
    if extra_set:
        set_doc.update(extra_set)
    await db.subscription_invoices.update_one(
        {"stripe_invoice_id": stripe_invoice_id},
        {
            "$set": set_doc,
            "$setOnInsert": {
                "id": stripe_invoice_id,
                "payment_failure_count": 0,
                "created_at": _now_iso(),
            },
        },
        upsert=True,
    )
    return stripe_invoice_id


async def _h_invoice_created(db, event):
    obj = (event.get("data") or {}).get("object") or {}
    barn_id = await _resolve_invoice_barn(db, obj)
    if not barn_id:
        raise _MetadataMissing(retryable=True, reason="subscription not synced for invoice")
    iid = await _upsert_subscription_invoice(db, obj, barn_id)
    return barn_id, ("invoice_created", iid)


async def _h_invoice_finalized(db, event):
    obj = (event.get("data") or {}).get("object") or {}
    barn_id = await _resolve_invoice_barn(db, obj)
    if not barn_id:
        raise _MetadataMissing(retryable=True, reason="subscription not synced for invoice")
    iid = await _upsert_subscription_invoice(db, obj, barn_id)
    return barn_id, ("invoice_finalized", iid)


async def _h_invoice_paid(db, event):
    obj = (event.get("data") or {}).get("object") or {}
    barn_id = await _resolve_invoice_barn(db, obj)
    if not barn_id:
        raise _MetadataMissing(retryable=True, reason="subscription not synced for invoice")
    iid = await _upsert_subscription_invoice(
        db, obj, barn_id,
        extra_set={"paid_at": _ts_to_iso(obj.get("status_transitions", {}).get("paid_at")) or _now_iso()},
    )
    # Insert/update payments row via the payment_intent
    pi_id = obj.get("payment_intent")
    if pi_id:
        await db.payments.update_one(
            {"stripe_payment_intent_id": pi_id},
            {
                "$set": {
                    "barn_id": barn_id,
                    "subscription_id": _invoice_subscription_id(obj),
                    "stripe_invoice_id": iid,
                    "amount_cents": obj.get("amount_paid") or 0,
                    "currency": obj.get("currency"),
                    "status": "succeeded",
                    "processed_at": _now_iso(),
                    "updated_at": _now_iso(),
                },
                "$setOnInsert": {
                    "id": pi_id,
                    "stripe_payment_intent_id": pi_id,
                    "created_at": _now_iso(),
                },
            },
            upsert=True,
        )
    if (obj.get("amount_paid") or 0) > 0:
        await ledger.record(db, key=f"stripe:paid:{iid}", account_id=barn_id, source=ledger.SOURCE_STRIPE,
                            kind=ledger.KIND_PAID, at=_ts_to_iso(obj.get("status_transitions", {}).get("paid_at")),
                            amount_cents=obj.get("amount_paid"), refs={"stripe_invoice_id": iid})
    # Pending-email flag (additive).
    sub_id = _invoice_subscription_id(obj)
    if sub_id:
        await db.subscriptions.update_one(
            {"stripe_subscription_id": sub_id},
            {"$addToSet": {"pending_emails": "payment_succeeded"},
             "$set": {"last_event_at": _now_iso()}},
        )
    # #960: paying an ended subscription's balance or its reinstatement fee is the way out of its debt.
    from core.dunning import record_invoice_paid
    await record_invoice_paid(db, obj, subscription_id=sub_id)
    return barn_id, ("invoice_paid", iid)


async def _h_invoice_payment_failed(db, event):
    obj = (event.get("data") or {}).get("object") or {}
    barn_id = await _resolve_invoice_barn(db, obj)
    if not barn_id:
        raise _MetadataMissing(retryable=True, reason="subscription not synced for invoice")
    iid = obj.get("id")
    # Mirror Stripe's actual status — do NOT force uncollectible.
    set_doc = {
        "barn_id": barn_id,
        "subscription_id": _invoice_subscription_id(obj),
        "stripe_invoice_id": iid,
        "stripe_customer_id": _ref_id(obj.get("customer")),
        "amount_cents": obj.get("amount_due") or 0,
        "currency": obj.get("currency"),
        "status": obj.get("status"),  # whatever Stripe says (often "open").
        "hosted_invoice_url": obj.get("hosted_invoice_url"),
        "invoice_pdf_url": obj.get("invoice_pdf"),
        "payment_failed_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    await db.subscription_invoices.update_one(
        {"stripe_invoice_id": iid},
        {
            "$set": set_doc,
            "$setOnInsert": {
                "id": iid,
                "created_at": _now_iso(),
            },
        },
        upsert=True,
    )
    # A failed attempt is counted once, by its event. This handler runs again when Stripe redelivers an event whose
    # handling failed AFTER it (the re-file that follows a barn plan's move answers 502): counted on every run, one
    # failed attempt read as two (CodeRabbit on #1466, 14 Nov 2026). The next failed attempt is another event.
    event_id = event.get("id")
    await db.subscription_invoices.update_one(
        {"stripe_invoice_id": iid, **({"payment_failure_event_ids": {"$ne": event_id}} if event_id else {})},
        {"$inc": {"payment_failure_count": 1},
         **({"$addToSet": {"payment_failure_event_ids": event_id}} if event_id else {})},
    )
    await db.barns.update_one(
        {"id": barn_id},
        {
            "$set": {"last_payment_failed_at": _now_iso()},
            "$setOnInsert": {"id": barn_id, "created_at": _now_iso()},
        },
        upsert=True,
    )
    sub_id = _invoice_subscription_id(obj)
    if sub_id:
        await db.subscriptions.update_one(
            {"stripe_subscription_id": sub_id},
            {"$addToSet": {"pending_emails": "payment_failed"},
             "$set": {"last_event_at": _now_iso()}},
        )
    return barn_id, ("invoice_payment_failed", iid, obj.get("status"))


async def _h_payment_intent(db, event):
    """Single handler for both payment_intent.succeeded and .payment_failed."""
    obj = (event.get("data") or {}).get("object") or {}
    pi_id = obj.get("id")
    invoice_id = obj.get("invoice")
    if isinstance(invoice_id, dict):
        invoice_id = invoice_id.get("id")
    barn_id = None
    sub_id = None
    if invoice_id:
        inv = await _resolve_subscription_invoice_local(db, invoice_id)
        if inv:
            barn_id = inv.get("barn_id")
            sub_id = inv.get("subscription_id")
    if not barn_id:
        cust = obj.get("customer")
        if cust:
            sub = await db.subscriptions.find_one({"stripe_customer_id": cust}, {"_id": 0})
            if sub:
                barn_id = sub.get("barn_id")
                sub_id = sub.get("stripe_subscription_id")
    if not barn_id and not invoice_id and _is_connect_payment(obj):
        raise _NotSubscriptionEvent("connect payment; handled by its own endpoint")
    if not barn_id:
        raise _MetadataMissing(retryable=True, reason="invoice/subscription not synced for payment_intent")
    event_type = (event.get("type") or "")
    status = "succeeded" if event_type.endswith(".succeeded") else "failed"
    charges = (obj.get("charges") or {}).get("data") or []
    latest = obj.get("latest_charge")
    if not charges and isinstance(latest, dict):
        charges = [latest]
    charge = charges[0] if charges else {}
    payment_method = (charge.get("payment_method_details") or {}).get("card") or {}
    set_doc = {
        "barn_id": barn_id,
        "subscription_id": sub_id,
        "stripe_payment_intent_id": pi_id,
        "stripe_invoice_id": invoice_id,
        "amount_cents": obj.get("amount") or 0,
        "currency": obj.get("currency"),
        "status": status,
        "payment_method_brand": payment_method.get("brand"),
        "payment_method_last4": payment_method.get("last4"),
        # Stripe sends `last_payment_error: null` on a succeeded intent; a bare
        # .get on that None crashed the handler into retry_502 (Directive 23).
        "failure_message": (obj.get("last_payment_error") or {}).get("message"),
        "processed_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    # From basil on a PaymentIntent names no invoice; a None here must not
    # erase the link invoice_payment.paid recorded (refunds map through it).
    for key in ("stripe_invoice_id", "subscription_id"):
        if set_doc[key] is None:
            set_doc.pop(key)
    await db.payments.update_one(
        {"stripe_payment_intent_id": pi_id},
        {
            "$set": set_doc,
            "$setOnInsert": {
                "id": pi_id,
                "created_at": _now_iso(),
            },
        },
        upsert=True,
    )
    return barn_id, ("payment_intent", status, pi_id)


async def _record_cancellation(db, barn_id: str, stripe_subscription_id: str, obj: dict) -> None:
    """A scheduled or immediate cancellation is one ledger fact per
    cancellation date; the same cancellation re-sent records nothing."""
    state = _cancel_state(obj)
    # unpaid and paused also break continuous paid membership
    ended = (obj.get("status") or "").strip().lower() in {"canceled", "cancelled", "incomplete_expired", "unpaid", "paused"}
    if not (state["cancel_at_period_end"] or ended):
        return
    status = (obj.get("status") or "").strip().lower()
    marker = state["cancel_at"] or state["canceled_at"] or "ended"
    if ended and status in {"unpaid", "paused"}:
        marker = f"{status}:{obj.get('current_period_start') or _now_iso()}"  # one fact per lapse
    await ledger.record(db, key=f"stripe:cancel:{stripe_subscription_id}:{marker}", account_id=barn_id,
                        source=ledger.SOURCE_STRIPE, kind=ledger.KIND_CANCELED,
                        at=state["canceled_at"] or _now_iso(),
                        refs={"stripe_subscription_id": stripe_subscription_id, "terminal": ended})


async def _subscription_account_for_payment(db, payment_intent_id: Optional[str], invoice_id: Optional[str]) -> Optional[str]:
    """The subscription account a charge paid for, or None for any other
    charge on the platform (packages, barn invoices, provider payments)."""
    if not invoice_id and payment_intent_id:
        # The payment row ties a payment intent to the invoice it paid
        # (invoice.paid before basil, invoice_payment.paid from basil on).
        row = await db.payments.find_one({"stripe_payment_intent_id": payment_intent_id}, {"_id": 0, "stripe_invoice_id": 1})
        invoice_id = (row or {}).get("stripe_invoice_id")
    if invoice_id:  # only subscription invoices are recorded here
        row = await db.subscription_invoices.find_one({"stripe_invoice_id": invoice_id}, {"_id": 0, "barn_id": 1})
        if row and row.get("barn_id"):
            return row["barn_id"]
    return None


_STRIPE_BLIPS = (stripe.error.APIConnectionError, stripe.error.RateLimitError, stripe.error.APIError)


async def _record_fee_paid(db, pi_id: Optional[str], barn_id: Optional[str], fee_for: str, amount: Optional[int],
                           created: Optional[int], **refs) -> None:
    """A fee-only payment's fact, once under its payment intent. Called on the session, and again from its refund
    or chargeback in case that webhook was lost, so a reversal always has a payment to reverse."""
    if pi_id and barn_id and amount:
        await ledger.record(db, key=f"stripe:fee_paid:{pi_id}", account_id=barn_id, source=ledger.SOURCE_STRIPE,
                            kind=ledger.KIND_FEE_PAID, at=_ts_to_iso(created), amount_cents=amount,
                            refs={"stripe_payment_intent_id": pi_id, "dunning_fee_for": fee_for, **refs})


async def _fee_payment_figures(db, pi_id: Optional[str]) -> Optional[dict]:
    """What a fee payment was, for recovering its fact from a dispute when the Checkout's webhook was lost: the
    payment intent's amount received and its time. None when the fact is already recorded (nothing to recover, and
    Stripe is not asked), or the intent has no amount received. A blip is raised for Stripe to send the event again;
    any other failure is logged and nothing is recovered, so the dispute's figures are never recorded as the
    payment's."""
    if not pi_id:
        return None
    if await getattr(db, ledger.COLLECTION).find_one({"_id": f"stripe:fee_paid:{pi_id}"}, {"_id": 1}) is not None:
        return None
    try:
        intent = _as_dict(await asyncio.to_thread(_read_fee_payment_intent, pi_id))
    except _STRIPE_BLIPS as error:
        raise _TransientStripeError(type(error).__name__) from error
    except Exception as error:
        logger.warning("a disputed fee payment's figures could not be read (%s); its payment fact is not recovered "
                       "from the dispute", type(error).__name__)
        return None
    amount = intent.get("amount_received")
    if not amount:
        return None
    return {"amount": amount, "created": intent.get("created")}


# What the log line starts with when Stripe refuses our key while a disputed payment is looked up. The dispute is then
# acknowledged without its fee record (see _reinstatement_fee_payment), so this code, with the dispute and the payment
# intent beside it, is what a person searches the logs for to enter that record by hand once the key works.
DISPUTE_FEE_LOOKUP_AUTH_REFUSED = "dispute_fee_lookup_auth_refused"


async def _reinstatement_fee_payment(db, pi_id: Optional[str], metadata: Optional[dict], *,
                                     dispute_id: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """The (barn, ended subscription) a fee-only Checkout's payment belongs to, or (None, None) for any other
    charge. #960: it has no invoice to tie it back. Our payment row says so, else a charge's own metadata, which
    Stripe copies from the payment intent; a dispute has none of its own (``metadata`` None), so that is read
    from the payment intent. A blip (``_STRIPE_BLIPS``) is raised for Stripe to send the event again, or the dispute
    would be lost. Anything else goes on as a dispute that isn't a fee: Stripe having no such intent is a charge from
    elsewhere, and a key it refuses needs fixing before any retry could help, so that one is logged as an error under
    ``DISPUTE_FEE_LOOKUP_AUTH_REFUSED`` with the dispute (``dispute_id``) and the payment intent (lead, 22 Nov 2026:
    raising here would have Stripe resend every such event for days)."""
    row = await db.payments.find_one({"stripe_payment_intent_id": pi_id}, {"_id": 0, "barn_id": 1, "dunning_fee_for": 1}) if pi_id else None
    if row and row.get("dunning_fee_for"):
        return row.get("barn_id"), row["dunning_fee_for"]
    if metadata is None and pi_id:
        try:
            metadata = _as_dict(await asyncio.to_thread(_read_fee_payment_intent, pi_id)).get("metadata") or {}
        except _STRIPE_BLIPS as error:
            raise _TransientStripeError(type(error).__name__) from error
        except (stripe.error.AuthenticationError, stripe.error.PermissionError) as error:
            logger.error("%s: Stripe refused our key on a disputed payment (%s); handled as another charge. "
                         "dispute=%s payment_intent=%s", DISPUTE_FEE_LOOKUP_AUTH_REFUSED, type(error).__name__, dispute_id, pi_id)
        except Exception as error:
            logger.warning("a disputed payment could not be read (%s); handled as another charge", type(error).__name__)
    metadata = metadata or {}
    if metadata.get("dunning_fee_for") and metadata.get("barn_id"):
        return metadata["barn_id"], metadata["dunning_fee_for"]
    return None, None


async def _h_invoice_payment_paid(db, event):
    """From basil onward a charge no longer names its invoice; this event is
    the link from a subscription invoice to the payment intent that paid it."""
    obj = (event.get("data") or {}).get("object") or {}
    invoice_id = _ref_id(obj.get("invoice"))
    payment = obj.get("payment") or {}
    pi_id = _ref_id(payment.get("payment_intent"))
    inv = await db.subscription_invoices.find_one({"stripe_invoice_id": invoice_id}, {"_id": 0}) if invoice_id else None
    if not inv:
        raise _MetadataMissing(retryable=True, reason="subscription invoice not synced for invoice payment")
    if pi_id:
        await db.payments.update_one(
            {"stripe_payment_intent_id": pi_id},
            {"$set": {"barn_id": inv.get("barn_id"), "subscription_id": inv.get("subscription_id"),
                      "stripe_invoice_id": invoice_id, "amount_cents": obj.get("amount_paid") or 0,
                      "currency": obj.get("currency"), "status": "succeeded", "updated_at": _now_iso()},
             "$setOnInsert": {"id": pi_id, "stripe_payment_intent_id": pi_id, "created_at": _now_iso()}},
            upsert=True,
        )
    return inv.get("barn_id"), ("invoice_payment_paid", invoice_id)


async def _h_charge_refunded(db, event):
    obj = (event.get("data") or {}).get("object") or {}
    pi_id = _ref_id(obj.get("payment_intent"))
    barn_id, fee_for = await _subscription_account_for_payment(db, pi_id, _ref_id(obj.get("invoice"))), None
    if not barn_id:
        barn_id, fee_for = await _reinstatement_fee_payment(db, pi_id, obj.get("metadata") or {})
    if not barn_id:
        raise _NotSubscriptionEvent("refund of a charge that did not pay a subscription")
    if fee_for:
        await _record_fee_paid(db, pi_id, barn_id, fee_for, obj.get("amount"), obj.get("created"))
    refunded = obj.get("amount_refunded") or 0
    await ledger.record(db, key=f"stripe:refund:{obj.get('id')}:{refunded}", account_id=barn_id,
                        source=ledger.SOURCE_STRIPE, kind=ledger.KIND_REFUNDED, at=_ts_to_iso(event.get("created")),
                        amount_cents=refunded, refs={"stripe_charge_id": obj.get("id"), "stripe_payment_intent_id": pi_id,
                                                     **({"dunning_fee_for": fee_for} if fee_for else {})})
    if pi_id:
        # Stripe's running total in its own field: refunded_amount_cents is the
        # admin refund path's $inc-guarded total (admin_billing_actions.py).
        await db.payments.update_one({"stripe_payment_intent_id": pi_id},
                                     {"$set": {"stripe_amount_refunded_cents": refunded, "stripe_refunded_at": _now_iso()}})
    return barn_id, ("charge_refunded", obj.get("id"), refunded)


async def _h_charge_dispute(db, event):
    obj = (event.get("data") or {}).get("object") or {}
    pi_id = _ref_id(obj.get("payment_intent"))
    barn_id, fee_for = await _subscription_account_for_payment(db, pi_id, None), None
    if not barn_id:
        barn_id, fee_for = await _reinstatement_fee_payment(db, pi_id, None, dispute_id=obj.get("id"))
    if not barn_id:
        # FF-34-R005: a chargeback on an invoice, package or provider payment is Finance's case,
        # matched to our own recorded payment (core/chargeback_intake.py); off, acknowledged as before.
        from core import chargeback_intake
        if chargeback_intake.enabled() and obj.get("object") == "dispute":
            return await chargeback_intake.handle(db, event)
        raise _NotSubscriptionEvent("dispute on a charge that did not pay a subscription")
    if fee_for:
        # The payment's own figures, never the dispute's: a Dispute's amount is what is disputed (it can be part of
        # the payment) and its created is when it was opened (CodeRabbit, 15 Nov 2026).
        paid = await _fee_payment_figures(db, pi_id)
        if paid:
            await _record_fee_paid(db, pi_id, barn_id, fee_for, paid["amount"], paid["created"])
    closed = (event.get("type") or "").endswith(".closed")
    kind = ledger.KIND_DISPUTE_CLOSED if closed else ledger.KIND_DISPUTED
    await ledger.record(db, key=f"stripe:dispute:{obj.get('id')}:{'closed' if closed else 'created'}", account_id=barn_id,
                        source=ledger.SOURCE_STRIPE, kind=kind, at=_ts_to_iso(event.get("created")),
                        amount_cents=obj.get("amount"),
                        # The payment it disputes, so the fact can follow a plan that moves to its barn
                        # (core.barn_plan): a dispute names no subscription or invoice of its own. And, when the
                        # payment was a reinstatement fee, the subscription the fee was for (#960).
                        refs={"stripe_dispute_id": obj.get("id"), "status": obj.get("status"), "reason": obj.get("reason"),
                              **({"stripe_payment_intent_id": pi_id} if pi_id else {}),
                              **({"dunning_fee_for": fee_for} if fee_for else {})})
    if pi_id:
        await db.payments.update_one({"stripe_payment_intent_id": pi_id},
                                     {"$set": {"stripe_dispute_status": obj.get("status"), "stripe_disputed_at": _now_iso()}})
    return barn_id, (kind, obj.get("id"), obj.get("status"))


_STRIPE_UNCONFIRMED = "Stripe did not confirm a step of this resync. Check the object at Stripe and here."


async def resync_subscription_from_stripe(db, stripe_subscription_id: str, *, started=None) -> dict:
    """Operator repair path (Directive 23, 24 Sep 2026): read the subscription
    from Stripe now and write the local row through the same code a
    `customer.subscription.updated` webhook uses, bypassing the event
    dedupe. Needed when an event processed successfully but an older handler
    mapped it wrongly: Stripe's resend is (correctly) answered as already
    handled, so the row never changes.

    It only reads Stripe, with one exception the webhook has too: a plan whose
    owner deleted their account is cancelled there.

    ``started`` is awaited once the object is read, just before the handler runs.
    Before it, nothing was written: HTTPException 404 when Stripe has no such
    subscription, 502 when it cannot be read. After it, some of the work may be
    done whatever is raised: 409 when the subscription cannot be tied to a barn,
    or Stripe cannot be read after an earlier cancel that was not confirmed, and
    502 when a cancel made here cannot be confirmed.
    """
    if not stripe_subscription_id:
        raise HTTPException(status_code=404, detail="Subscription not found.")
    try:
        obj = _safe_stripe_retrieve(lambda: _retrieve_stripe_subscription(stripe_subscription_id))
    except _TransientStripeError as ex:
        raise HTTPException(status_code=502, detail=f"Stripe unavailable: {ex}")
    if not obj or obj.get("id") != stripe_subscription_id:
        raise HTTPException(status_code=404, detail="Subscription not found at Stripe.")
    synthetic = {"type": "customer.subscription.updated", "data": {"object": obj}}
    before = await _resolve_subscription_local(db, stripe_subscription_id) or {}
    if started is not None:
        await started()
    try:
        barn_id, summary = await _h_subscription_updated(db, synthetic)
    except _MetadataMissing as ex:
        raise HTTPException(status_code=409, detail=f"Subscription cannot be tied to a barn: {ex.reason}")
    except _TransientStripeError as ex:
        raise HTTPException(status_code=502, detail=_STRIPE_UNCONFIRMED) from ex
    # #960: an ended subscription resynced (its deleted webhook lost) gets the same invoice-facts check, but
    # only a cancel this resync is first to see (or one already marked): forward-only, a row cancelled
    # locally before #960 stays legacy.
    # A row whose end was stored and whose check has not run (a check that failed after the ended write) runs it
    # too: core.dunning.END_CHECK_PENDING, which a legacy row never carries (CodeRabbit, 15 Nov 2026).
    if ((before.get("status") or "").strip().lower() not in _ENDED_SUBSCRIPTION_STATUSES
            or before.get("dunning_ended_owing") or before.get("dunning_end_check_pending")):
        from core.dunning import record_subscription_ended
        await record_subscription_ended(db, stripe_subscription_id)
    row = await _resolve_subscription_local(db, stripe_subscription_id) or {}
    return {
        "barn_id": barn_id,
        "summary": list(summary),
        "status": row.get("status"),
        "cancel_at_period_end": row.get("cancel_at_period_end"),
        "cancel_at": row.get("cancel_at"),
        "current_period_end": row.get("current_period_end"),
        "amount_cents": row.get("amount_cents"),
    }


RESYNC_KINDS = ("subscription", "invoice", "payment_intent")


async def resync_from_stripe(db, kind: str, stripe_id: str, *, started=None) -> dict:
    """Operator repair path, generalised (FD-2026-09-24-33): read one Stripe
    object now and write the local row through the same handler its webhook
    would run, bypassing the event dedupe. `kind` is subscription, invoice or
    payment_intent. Stripe is only read, except that a subscription can be
    cancelled there (see resync_subscription_from_stripe).

    ``started`` is awaited just before the handler runs. Before it, nothing was
    written: HTTPException 422 for an unknown kind, 404 when Stripe has no such
    object, 409 for a payment intent that is not settled, 502 when Stripe cannot
    be read. After it, some of the work may be done whatever is raised: 409 when
    the object cannot be tied to a barn or is not a subscription's, 502 when Stripe stops answering part way.
    """
    if kind == "subscription":
        return await resync_subscription_from_stripe(db, stripe_id, started=started)
    if kind not in RESYNC_KINDS:
        raise HTTPException(status_code=422, detail=f"kind must be one of {', '.join(RESYNC_KINDS)}.")
    if not stripe_id:
        raise HTTPException(status_code=404, detail="Object not found.")
    retriever = _retrieve_stripe_invoice if kind == "invoice" else _retrieve_stripe_payment_intent
    try:
        obj = _safe_stripe_retrieve(lambda: retriever(stripe_id))
    except _TransientStripeError as ex:
        raise HTTPException(status_code=502, detail=f"Stripe unavailable: {ex}")
    if not obj or obj.get("id") != stripe_id:
        raise HTTPException(status_code=404, detail=f"{kind.replace('_', ' ').capitalize()} not found at Stripe.")
    status = (obj.get("status") or "").lower()
    if kind == "invoice":
        # The handler that writes the most for the invoice's current state.
        event_type = "invoice.paid" if status == "paid" else ("invoice.created" if status == "draft" else "invoice.finalized")
    else:
        if status == "succeeded":
            event_type = "payment_intent.succeeded"
        elif status in {"canceled", "requires_payment_method"} and obj.get("last_payment_error"):
            event_type = "payment_intent.payment_failed"
        else:
            raise HTTPException(status_code=409, detail=f"Payment intent is {status or 'unsettled'}; only a succeeded or failed intent can be resynced.")
    synthetic = {"type": event_type, "data": {"object": obj}}
    if started is not None:
        await started()
    try:
        barn_id, summary = await _HANDLERS[event_type](db, synthetic)
    except _MetadataMissing as ex:
        raise HTTPException(status_code=409, detail=f"{kind.replace('_', ' ').capitalize()} cannot be tied to a barn: {ex.reason}")
    except _NotSubscriptionEvent as ex:
        raise HTTPException(status_code=409, detail=f"{kind.replace('_', ' ').capitalize()} is not a subscription's: {ex}")
    except _TransientStripeError as ex:
        raise HTTPException(status_code=502, detail=_STRIPE_UNCONFIRMED) from ex
    if kind == "invoice":
        row = await db.subscription_invoices.find_one({"stripe_invoice_id": stripe_id}, {"_id": 0}) or {}
        fields = {k: row.get(k) for k in ("status", "amount_cents", "paid_at", "period_end", "subscription_id")}
    else:
        row = await db.payments.find_one({"stripe_payment_intent_id": stripe_id}, {"_id": 0}) or {}
        fields = {k: row.get(k) for k in ("status", "amount_cents", "stripe_invoice_id", "subscription_id")}
    return {"kind": kind, "event_type": event_type, "barn_id": barn_id, "summary": list(summary), **fields}


_HANDLERS = {
    "checkout.session.completed": _h_checkout_session_completed,
    "customer.subscription.created": _h_subscription_created,
    "customer.subscription.updated": _h_subscription_updated,
    "customer.subscription.deleted": _h_subscription_deleted,
    "customer.subscription.trial_will_end": _h_subscription_trial_will_end,
    "invoice.created": _h_invoice_created,
    "invoice.finalized": _h_invoice_finalized,
    "invoice.paid": _h_invoice_paid,
    "invoice.payment_failed": _h_invoice_payment_failed,
    "payment_intent.succeeded": _h_payment_intent,
    "payment_intent.payment_failed": _h_payment_intent,
    "invoice_payment.paid": _h_invoice_payment_paid,
    "charge.refunded": _h_charge_refunded,
    "charge.dispute.created": _h_charge_dispute,
    "charge.dispute.closed": _h_charge_dispute,
}
