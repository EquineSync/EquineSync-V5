"""routes/store_subscriptions_webhook.py — the RevenueCat webhook receiver
(FD-2026-09-11-03, slice 2).

    POST /api/webhook/store-subscriptions

Anonymous, like the Stripe webhooks: registered on the optional-auth
router in server.py. Authorization is the value configured in the RevenueCat
dashboard, sent verbatim in the ``Authorization`` header and compared in
constant time with ``REVENUECAT_WEBHOOK_SECRET`` before the receiver reads the
body. An unused receiver rejects deliveries in every environment.

Processing, per event:

1. **Claim** a row in ``store_billing_events`` keyed by RevenueCat's event id
   (unique index, see core/lifespan.py). The status-gated model is the Stripe
   receiver's: ``ok`` / ``ignored`` / ``stale`` short-circuit as idempotent
   replays, an in-flight ``processing`` claim answers 409 until it goes stale,
   ``account_unresolved`` and ``retry_502`` are replayed.
2. **Resolve** the event: which store, which product (``core.store_subscriptions``
   maps it to a plan and cycle), which account. The app user id RevenueCat
   carries is the EquineSync user id the shell logged in with; aliases cover a
   purchase that started anonymously. An unknown user answers 503 so RevenueCat
   retries (a sign-up race), never 200.
3. **Order**: an event older than the row's last applied event is ``stale``
   and changes nothing (RevenueCat does not guarantee ordering).
4. **One active subscription per account from one source**: a store event
   that would activate an account already holding an active Stripe
   subscription writes the store row with ``source_conflict`` set, leaves the
   barn pointing at the Stripe row, and records
   ``store_subscription.source_conflict`` for support to refund through the
   store (docs/PILOT_SUPPORT_RUNBOOK.md). The shell blocks the purchase
   before it happens; this is the backstop.
5. **Apply**: upsert the account's single store row
   (``core.store_subscriptions.subscription_row_from_store_purchase``), mirror
   the barn pointer and entitlements exactly as the Stripe handlers do,
   project ``account_subscriptions`` / ``account_usage_limits``, and append an
   audit entry ``store_subscription.<event>``.

Raw store transaction identifiers are hashed before they land anywhere and
never appear in the audit trail, the summary, or the response
(FD-2026-09-11-04). Dunning is untouched: store subscriptions are
store-managed (slice 3 makes the dunning engine say so explicitly).
"""
from __future__ import annotations

import hmac
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from core import audit
from core.config import REVENUECAT_WEBHOOK_SECRET_ENV as SECRET_ENV
from core.config import ConfigError, revenuecat_credential, revenuecat_webhook_secret
from core.store_subscription_events import (
    EVENT_TEST,
    EVENT_TRANSFER,
    STATUS_ACTIVE,
    STATUS_CANCELED,
    STATUS_TRIALING,
    StoreEvent,
    parse_revenuecat_webhook,
    subscription_state_for,
)
from core.store_subscriptions import (
    STORE_PROVIDER,
    active_source_conflict,
    current_subscription_for_barn,
    is_active,
    parse_store_product_id,
    store_subscription_row_id,
    subscription_row_from_store_purchase,
)
from core.subscription_records import sync_account_subscription_records
from routes.subscriptions_webhook_handlers import _mirror_inactive_subscription_to_barn

logger = logging.getLogger(__name__)

WEBHOOK_PATH = "/webhook/store-subscriptions"
EVENTS_COLLECTION = "store_billing_events"

# Closed status set for store_billing_events.processing_status.
STATUS_PROCESSING = "processing"
STATUS_OK = "ok"
STATUS_IGNORED = "ignored"
STATUS_STALE = "stale"
STATUS_ACCOUNT_UNRESOLVED = "account_unresolved"
STATUS_RETRY_502 = "retry_502"
SHORT_CIRCUIT_STATUSES = {STATUS_OK, STATUS_IGNORED, STATUS_STALE}
REPLAY_STATUSES = {STATUS_ACCOUNT_UNRESOLVED, STATUS_RETRY_502}

DEFAULT_STALE_LOCK_SECONDS = 60
SUMMARY_MAX_CHARS = 500

AUDIT_ACTION_PREFIX = "store_subscription."
AUDIT_SOURCE_CONFLICT = AUDIT_ACTION_PREFIX + "source_conflict"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat()


def _stale_lock_seconds() -> int:
    try:
        return int(os.environ.get("BILLING_EVENTS_STALE_LOCK_SECONDS") or DEFAULT_STALE_LOCK_SECONDS)
    except (TypeError, ValueError):
        return DEFAULT_STALE_LOCK_SECONDS


def _summary(*parts: Any) -> str:
    return " · ".join(str(p) for p in parts if p is not None)[:SUMMARY_MAX_CHARS]


def verify_authorization(presented: Optional[str], secret: str) -> bool:
    """Constant-time comparison of the Authorization header with the
    configured value. RevenueCat sends the dashboard value verbatim; a
    ``Bearer`` prefix on either side is tolerated so the founder may
    configure it either way."""
    candidate = revenuecat_credential(presented)
    expected = revenuecat_credential(secret)
    if not candidate or not expected:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


class _AccountUnresolved(RuntimeError):
    """No EquineSync user matches any of the event's app user ids yet."""


# Why a delivery was refused before its body was read. One of these fixed words is the only thing a refusal logs.
REFUSED_CONFIG_INVALID = "config_invalid"            # the switch is not true/false, or it is on without a usable secret
REFUSED_NOT_ENABLED = "receiver_not_enabled"         # the switch is false, or neither switch nor secret is set
REFUSED_NO_CREDENTIAL = "no_credential"              # no Authorization header, or one with nothing after the scheme
REFUSED_CREDENTIAL_MISMATCH = "credential_mismatch"  # a value was sent and it is not the configured one


def _refusal(status_code: int, reason: str, detail: str) -> HTTPException:
    """The refusal to raise, after one log line that says which refusal it was. A mistyped dashboard value would
    otherwise show only on the sender's side. The line carries the status and one of the fixed words above: never the
    header, the configured value or the body (which has not been read)."""
    logger.warning("store-subscriptions webhook refused: status=%s reason=%s", status_code, reason)
    return HTTPException(status_code, detail)


# ----------------------------------------------------------------------
# Router
# ----------------------------------------------------------------------
class _AuthenticatedWebhookRoute(APIRoute):
    def get_route_handler(self):
        # The Sentry FastAPI integration wraps this handler and can parse JSON before
        # FastAPI calls the endpoint. Authenticate outside the instrumented handler.
        handler = super().get_route_handler()

        async def authenticated(request: Request):
            try:
                secret = revenuecat_webhook_secret()
            except ConfigError:
                raise _refusal(503, REFUSED_CONFIG_INVALID, "Webhook unavailable.") from None
            if secret is None:
                raise _refusal(503, REFUSED_NOT_ENABLED, "Webhook unavailable.")
            presented = request.headers.get("Authorization")
            if not verify_authorization(presented, secret):
                reason = REFUSED_CREDENTIAL_MISMATCH if revenuecat_credential(presented) else REFUSED_NO_CREDENTIAL
                raise _refusal(401, reason, "Invalid webhook authorization.")
            return await handler(request)

        return authenticated


def build_router(*, db) -> APIRouter:
    router = APIRouter(route_class=_AuthenticatedWebhookRoute)

    @router.post(WEBHOOK_PATH)
    async def store_subscriptions_webhook(request: Request):
        payload = await request.body()
        try:
            body = json.loads(payload or b"{}")
            event = parse_revenuecat_webhook(body)
        except (ValueError, TypeError) as ex:
            logger.warning("store-subscriptions webhook payload rejected: %s", ex)
            raise HTTPException(400, f"Invalid webhook payload: {ex}")
        status_code, response = await process_store_event(db, event)
        return JSONResponse(status_code=status_code, content=response)

    return router


# ----------------------------------------------------------------------
# Pipeline
# ----------------------------------------------------------------------
async def process_store_event(db, event: StoreEvent) -> tuple[int, Dict[str, Any]]:
    events = getattr(db, EVENTS_COLLECTION)
    existing = await events.find_one({"event_id": event.event_id}, {"_id": 0})
    if existing:
        st = existing.get("processing_status")
        if st in SHORT_CIRCUIT_STATUSES:
            return 200, {"received": True, "handled": st == STATUS_OK, "idempotent": True, "status": st}
        if st == STATUS_PROCESSING:
            ts_iso = existing.get("processed_at")
            stale = True
            if ts_iso:
                try:
                    stale = (_now() - datetime.fromisoformat(ts_iso)).total_seconds() > _stale_lock_seconds()
                except (ValueError, TypeError):
                    stale = True
            if not stale:
                return 409, {"received": True, "handled": False, "in_flight": True,
                             "reason": "another worker is processing this event"}
            logger.warning("store_billing_events stale 'processing' lock reclaimed event_id=%s", event.event_id)
        elif st not in REPLAY_STATUSES:
            logger.warning("store_billing_events row had unexpected processing_status=%s — replaying", st)
        await events.update_one(
            {"event_id": event.event_id},
            {"$set": {"processing_status": STATUS_PROCESSING, "processed_at": _now_iso(), "updated_at": _now_iso()},
             "$inc": {"retry_count": 1}},
        )
    else:
        from pymongo.errors import DuplicateKeyError
        try:
            await events.insert_one({
                "id": event.event_id,
                "event_id": event.event_id,
                "event_type": event.event_type,
                "store": event.store,
                "environment": event.environment,
                "event_at": event.event_at,
                "account_id": None,
                "summary": "",
                "processing_status": STATUS_PROCESSING,
                "processed_at": _now_iso(),
                "retry_count": 0,
                "last_error_class": None,
                "created_at": _now_iso(),
                "updated_at": _now_iso(),
            })
        except DuplicateKeyError as ex:
            logger.info("store_billing_events claim race event_id=%s: %s", event.event_id, ex)
            return await process_store_event(db, event)
        except Exception as ex:
            logger.exception("store_billing_events insert failed event_id=%s: %s", event.event_id, ex)
            raise HTTPException(502, "Webhook claim insert failed; retry expected.")

    try:
        if event.event_type == EVENT_TEST:
            await _finalize(db, event, STATUS_OK, summary=_summary("test"))
            return 200, {"received": True, "handled": True, "type": event.event_type, "idempotent": False}
        if event.event_type == EVENT_TRANSFER:
            account_ids, parts = await _handle_transfer(db, event)
            await _finalize(db, event, STATUS_OK, summary=_summary(*parts), account_id=",".join(account_ids) or None)
            return 200, {"received": True, "handled": True, "type": event.event_type, "idempotent": False}
        if not event.is_state_event:
            await _finalize(db, event, STATUS_IGNORED, summary=_summary(event.event_type, "not_handled"))
            return 200, {"received": True, "handled": False, "type": event.event_type, "status": STATUS_IGNORED}
        if not event.store:
            await _finalize(db, event, STATUS_IGNORED, summary=_summary(event.event_type, "store_not_sold", event.raw_store))
            return 200, {"received": True, "handled": False, "type": event.event_type, "status": STATUS_IGNORED,
                         "reason": "store_not_sold"}
        if not event.environment:
            await _finalize(db, event, STATUS_IGNORED, summary=_summary(event.event_type, "unknown_environment"))
            return 200, {"received": True, "handled": False, "type": event.event_type, "status": STATUS_IGNORED,
                         "reason": "unknown_environment"}
        state = subscription_state_for(event)
        try:
            plan_code, _cycle = parse_store_product_id(state.effective_product_id or "")
        except ValueError as ex:
            logger.warning("store-subscriptions webhook: %s", ex)
            await _finalize(db, event, STATUS_IGNORED, summary=_summary(event.event_type, "unknown_product",
                                                                          state.effective_product_id))
            return 200, {"received": True, "handled": False, "type": event.event_type, "status": STATUS_IGNORED,
                         "reason": "unknown_product"}
        account_id, owner_user_id = await _resolve_account(db, event, plan_code)
        await _record_ledger_fact(db, event, account_id=account_id, plan_code=plan_code)
        status_label, parts = await _apply_state(db, event, state, account_id=account_id, owner_user_id=owner_user_id)
        # A barn plan whose buyer has already created their barn is that barn's (core.barn_plan): the event may have
        # been filed on their own workspace a moment before the barn existed. Idempotent; a failure here is retried.
        from core import barn_plan
        if plan_code in barn_plan.BARN_TIERS:
            for move in barn_plan.moved_rows(await barn_plan.settle(db, owner_user_id)):
                account_id, parts = move["to_account_id"], (*parts, "moved_to_created_barn")
    except _AccountUnresolved as ex:
        await _finalize(db, event, STATUS_ACCOUNT_UNRESOLVED, summary=_summary(event.event_type, "account_unresolved"))
        raise HTTPException(503, f"Account not yet resolvable; retry expected ({ex}).")
    except HTTPException:
        raise
    except Exception as ex:
        logger.exception("store_billing_events handler crashed event_id=%s type=%s", event.event_id, event.event_type)
        await _finalize(db, event, STATUS_RETRY_502, summary=_summary(event.event_type, "handler_exception"),
                        last_error_class=type(ex).__name__)
        raise HTTPException(502, "Webhook handler transient failure; retry expected.")

    await _finalize(db, event, status_label, summary=_summary(event.event_type, *parts), account_id=account_id)
    return 200, {"received": True, "handled": status_label == STATUS_OK, "type": event.event_type,
                 "status": status_label, "idempotent": False}


async def _finalize(db, event: StoreEvent, status: str, *, summary: str, account_id: Optional[str] = None,
                    last_error_class: Optional[str] = None) -> None:
    await getattr(db, EVENTS_COLLECTION).update_one(
        {"event_id": event.event_id},
        {"$set": {
            "processing_status": status,
            "processed_at": _now_iso(),
            "updated_at": _now_iso(),
            "summary": summary[:SUMMARY_MAX_CHARS],
            "account_id": account_id,
            "last_error_class": last_error_class,
        }},
    )


# ----------------------------------------------------------------------
# Resolution
# ----------------------------------------------------------------------
async def _resolve_user(db, candidate_ids) -> Optional[Dict[str, Any]]:
    for user_id in candidate_ids:
        user = await db.users.find_one({"id": user_id}, {"_id": 0})
        if user:
            return user
    return None


async def _resolve_account(db, event: StoreEvent, plan_code: str) -> tuple[str, str]:
    """The billing account for the event's app user id: the same workspace
    rule the web checkout applies (an individual owner tier bills the owner's
    standalone account, everything else bills the user's barn)."""
    from routes.subscriptions import _billing_workspace_id
    user = await _resolve_user(db, event.candidate_user_ids)
    if not user:
        raise _AccountUnresolved(f"no user for app_user_id {event.app_user_id!r}")
    account_id = _billing_workspace_id(user, plan_code)
    if not account_id:
        raise _AccountUnresolved(f"user {user.get('id')!r} has no billing workspace")
    return account_id, user.get("id")


# ----------------------------------------------------------------------
# Apply
# ----------------------------------------------------------------------
async def _record_ledger_fact(db, event: StoreEvent, *, account_id: str, plan_code: Optional[str] = None) -> None:
    """The per-payment fact for core.subscription_payment_ledger. Recorded
    whatever the arrival order: each fact carries its own event time."""
    from core import store_subscription_events as ev
    from core import subscription_payment_ledger as ledger
    kind = None
    if (event.event_type in (ev.EVENT_INITIAL_PURCHASE, ev.EVENT_RENEWAL) and not event.is_trial
            and (event.period_type or "").upper() != "PROMOTIONAL"):  # a free promotional period is not a payment
        kind = ledger.KIND_PAID
    elif event.event_type == ev.EVENT_CANCELLATION:
        kind = (ledger.KIND_REFUNDED if event.cancel_reason == ev.CANCEL_REASON_REFUND
                else ledger.KIND_PAYMENT_FAILED if event.cancel_reason == ev.CANCEL_REASON_BILLING
                else ledger.KIND_CANCELED)
    elif event.event_type in (ev.EVENT_EXPIRATION, ev.EVENT_SUBSCRIPTION_PAUSED):
        kind = ledger.KIND_CANCELED
    elif event.event_type == ev.EVENT_BILLING_ISSUE:
        kind = ledger.KIND_PAYMENT_FAILED
    if kind:
        await ledger.record(db, key=f"store:{event.event_id}", account_id=account_id, source=ledger.SOURCE_STORE,
                            kind=kind, at=event.event_at,
                            # The plan it is for: a store fact names no subscription, and an account can hold a
                            # personal plan after its barn plan moved to the barn (core.barn_plan).
                            refs={"store": event.store, "environment": event.environment, "event_type": event.event_type,
                                  "plan_tier_code": plan_code,
                                  # membership ended: expired, paused (no entitlement), or a refund that ends it now
                                  "terminal": event.event_type in (ev.EVENT_EXPIRATION, ev.EVENT_SUBSCRIPTION_PAUSED)
                                  or (event.event_type == ev.EVENT_CANCELLATION and event.cancel_reason == ev.CANCEL_REASON_REFUND)})


async def _apply_state(db, event: StoreEvent, state, *, account_id: str, owner_user_id: Optional[str]):
    row_id = store_subscription_row_id(account_id)
    current = await db.subscriptions.find_one({"id": row_id}, {"_id": 0})

    # Ordering: RevenueCat does not guarantee delivery order.
    last_ms = (current or {}).get("store_last_event_at_ms")
    if current and last_ms and event.event_at_ms and event.event_at_ms < last_ms:
        return STATUS_STALE, ("stale_event", f"row_at={last_ms}", f"event_at={event.event_at_ms}")

    status = state.status or (current or {}).get("status") or STATUS_ACTIVE
    if state.status is None and event.is_trial and status == STATUS_ACTIVE:
        status = STATUS_TRIALING
    cancel_flag = state.cancel_at_period_end
    if cancel_flag is None:
        cancel_flag = bool((current or {}).get("cancel_at_period_end"))

    row = subscription_row_from_store_purchase(
        account_id=account_id,
        owner_user_id=owner_user_id or (current or {}).get("owner_user_id"),
        store=event.store,
        product_id=state.effective_product_id,
        status=status,
        environment=event.environment,
        current_period_start=event.purchased_at or (current or {}).get("current_period_start"),
        current_period_end=event.expiration_at or (current or {}).get("current_period_end"),
        cancel_at_period_end=cancel_flag,
        raw_transaction_id=event.original_transaction_id or event.transaction_id,
    )
    row["store_last_event_at_ms"] = event.event_at_ms
    row["store_last_event_type"] = event.event_type
    row["store_period_type"] = event.period_type
    row["pending_store_product_id"] = state.pending_product_id
    row["canceled_at"] = _now_iso() if state.canceled_now else (current or {}).get("canceled_at")
    if current:
        row["created_at"] = current.get("created_at") or row["created_at"]
    plan_code = row["plan_tier_code"]
    parts = [state.label, event.store, event.environment, plan_code, status]

    # One active subscription per account from one source (backstop; the
    # shell refuses the purchase first).
    conflict = None
    if is_active(row):
        barn = await db.barns.find_one({"id": account_id}, {"_id": 0})
        pointed = await current_subscription_for_barn(db, barn)
        if pointed and pointed.get("id") != row_id:
            conflict = active_source_conflict(pointed, STORE_PROVIDER[event.store])
    row["source_conflict"] = conflict

    set_doc = {k: v for k, v in row.items() if k not in ("id", "created_at")}
    await db.subscriptions.update_one(
        {"id": row_id},
        {"$set": set_doc, "$setOnInsert": {"id": row_id, "created_at": row["created_at"]}},
        upsert=True,
    )

    audit_meta = {
        "event_id": event.event_id,
        "event_type": event.event_type,
        "store": event.store,
        "environment": event.environment,
        "product_id": state.effective_product_id,
        "pending_product_id": state.pending_product_id,
        "plan_code": plan_code,
        "status": status,
        "cancel_at_period_end": cancel_flag,
        "current_period_end": row.get("current_period_end"),
    }

    if conflict:
        parts.append("source_conflict:" + conflict["active_provider"])
        await audit.record(
            action=AUDIT_SOURCE_CONFLICT, barn_id=account_id, actor_role="system",
            resource_type="subscription", resource_id=row_id, outcome="failure",
            metadata={**audit_meta, "active_provider": conflict["active_provider"],
                      "active_plan_code": conflict["active_plan_code"]},
            _db=db,
        )
        return STATUS_OK, tuple(parts)

    if is_active(row):
        await db.barns.update_one(
            {"id": account_id},
            {"$set": {
                "subscription_id": row_id,
                "subscription_entitlements": row["entitlements_snapshot"],
                "subscription_updated_at": _now_iso(),
            },
             "$setOnInsert": {"id": account_id, "created_at": _now_iso()}},
            upsert=True,
        )
    else:
        barn = await db.barns.find_one({"id": account_id}, {"_id": 0})
        if barn and barn.get("subscription_id") == row_id:
            await _mirror_inactive_subscription_to_barn(db, barn_id=account_id, stripe_subscription_id=row_id)
    await sync_account_subscription_records(db, row)
    await audit.record(
        action=AUDIT_ACTION_PREFIX + event.event_type.lower(), barn_id=account_id, actor_role="system",
        resource_type="subscription", resource_id=row_id, outcome="success", metadata=audit_meta, _db=db,
    )
    return STATUS_OK, tuple(parts)


async def _handle_transfer(db, event: StoreEvent):
    """Entitlements moved between app user ids: the sending accounts' store
    rows are canceled. The receiving account's row is written by its next
    purchase or renewal event (a TRANSFER carries no product)."""
    from routes.subscriptions import _billing_workspace_id
    account_ids: list[str] = []
    parts: list[str] = ["transfer"]
    for user_id in event.transferred_from:
        user = await db.users.find_one({"id": user_id}, {"_id": 0})
        if not user:
            parts.append(f"from_unknown:{user_id}")
            continue
        for account_id in {_billing_workspace_id(user, None), _billing_workspace_id(user, "individual_owner")}:
            if not account_id:
                continue
            row_id = store_subscription_row_id(account_id)
            current = await db.subscriptions.find_one({"id": row_id}, {"_id": 0})
            if not current or not is_active(current):
                continue
            await db.subscriptions.update_one(
                {"id": row_id},
                {"$set": {"status": STATUS_CANCELED, "cancel_at_period_end": True, "canceled_at": _now_iso(),
                          "store_last_event_at_ms": event.event_at_ms, "store_last_event_type": event.event_type,
                          "updated_at": _now_iso(), "last_event_at": _now_iso()}},
            )
            barn = await db.barns.find_one({"id": account_id}, {"_id": 0})
            if barn and barn.get("subscription_id") == row_id:
                await _mirror_inactive_subscription_to_barn(db, barn_id=account_id, stripe_subscription_id=row_id)
            updated = await db.subscriptions.find_one({"id": row_id}, {"_id": 0})
            await sync_account_subscription_records(db, updated)
            await audit.record(
                action=AUDIT_ACTION_PREFIX + "transfer", barn_id=account_id, actor_role="system",
                resource_type="subscription", resource_id=row_id, outcome="success",
                metadata={"event_id": event.event_id, "direction": "from", "status": STATUS_CANCELED}, _db=db,
            )
            account_ids.append(account_id)
            parts.append(f"canceled:{account_id}")
    return account_ids, parts


__all__ = [
    "build_router",
    "process_store_event",
    "verify_authorization",
    "WEBHOOK_PATH",
    "SECRET_ENV",
    "EVENTS_COLLECTION",
    "STATUS_OK",
    "STATUS_IGNORED",
    "STATUS_STALE",
    "STATUS_ACCOUNT_UNRESOLVED",
    "STATUS_RETRY_502",
    "SHORT_CIRCUIT_STATUSES",
    "REPLAY_STATUSES",
    "AUDIT_SOURCE_CONFLICT",
]
