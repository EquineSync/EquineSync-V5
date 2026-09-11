"""RevenueCat webhook events for store subscriptions (FD-2026-09-11-03, slice 2).

Pure mapping, no I/O: a RevenueCat webhook body becomes a ``StoreEvent``, and
a ``StoreEvent`` becomes the subscription state the Stripe webhook would have
produced for the same thing (``active`` / ``trialing`` / ``past_due`` /
``paused`` / ``canceled`` plus ``cancel_at_period_end``), so the entitlement
code downstream never learns which source sold the subscription.

RevenueCat webhook contract (API version 1.0) as relied on here:

- the body is ``{"api_version": "1.0", "event": {...}}``;
- authorization is the value configured in the RevenueCat dashboard, sent
  verbatim in the ``Authorization`` header (no HMAC); the receiver compares it
  in constant time with ``REVENUECAT_WEBHOOK_SECRET``;
- ``event.id`` is unique per event and is the idempotency key;
- ``event.app_user_id`` is the id the shell logged in with (the EquineSync
  user id); ``aliases`` and ``original_app_user_id`` carry the anonymous ids a
  purchase may have started under;
- ``store`` is ``APP_STORE`` / ``MAC_APP_STORE`` / ``PLAY_STORE`` for the
  stores we sell through; other values (``STRIPE``, ``PROMOTIONAL``,
  ``AMAZON``, ``RC_BILLING``) are not sold and are acknowledged without a
  state change;
- ``environment`` is ``SANDBOX`` or ``PRODUCTION`` (FD-2026-09-11-04);
- timestamps are epoch milliseconds (``event_timestamp_ms``,
  ``purchased_at_ms``, ``expiration_ms``); ``expiration_ms`` already includes
  a grace period when one applies;
- ``transaction_id`` / ``original_transaction_id`` are raw store identifiers:
  they are hashed by ``core.store_subscriptions.transaction_hash`` and never
  stored or echoed.

Event types and what each does to the row:

  INITIAL_PURCHASE, RENEWAL,
  UNCANCELLATION, SUBSCRIPTION_EXTENDED  active (trialing for a trial period),
                                         auto-renew on, plan from product_id
  PRODUCT_CHANGE                         the change is scheduled, not in
                                         effect: pending_store_product_id is
                                         recorded, the plan moves on the
                                         RENEWAL that carries the new product
  CANCELLATION                           auto-renew off; UNSUBSCRIBE and the
                                         like keep access until expiration,
                                         BILLING_ERROR is past_due,
                                         CUSTOMER_SUPPORT (a refund) revokes
                                         access now
  BILLING_ISSUE                          past_due for the store's grace period
  SUBSCRIPTION_PAUSED                    paused (Google Play), no entitlement
                                         until the RENEWAL that resumes it
  EXPIRATION                             canceled
  TRANSFER                               the sending accounts' rows are
                                         canceled; the receiving account's
                                         row arrives with its next purchase
                                         or renewal event
  TEST                                   acknowledged, nothing changes

Everything else RevenueCat can send (NON_RENEWING_PURCHASE,
SUBSCRIBER_ALIAS, TEMPORARY_ENTITLEMENT_GRANT, INVOICE_ISSUANCE,
VIRTUAL_CURRENCY_TRANSACTION) is acknowledged and ignored.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from core.store_subscriptions import (
    STORE_APP_STORE,
    STORE_ENV_PRODUCTION,
    STORE_ENV_SANDBOX,
    STORE_PLAY,
)

REVENUECAT_API_VERSION = "1.0"

# RevenueCat's store names mapped onto ours; anything else is not a store we
# sell through.
REVENUECAT_STORES = {
    "APP_STORE": STORE_APP_STORE,
    "MAC_APP_STORE": STORE_APP_STORE,
    "PLAY_STORE": STORE_PLAY,
}
REVENUECAT_ENVIRONMENTS = {
    "SANDBOX": STORE_ENV_SANDBOX,
    "PRODUCTION": STORE_ENV_PRODUCTION,
}

EVENT_TEST = "TEST"
EVENT_INITIAL_PURCHASE = "INITIAL_PURCHASE"
EVENT_RENEWAL = "RENEWAL"
EVENT_PRODUCT_CHANGE = "PRODUCT_CHANGE"
EVENT_CANCELLATION = "CANCELLATION"
EVENT_UNCANCELLATION = "UNCANCELLATION"
EVENT_BILLING_ISSUE = "BILLING_ISSUE"
EVENT_SUBSCRIPTION_PAUSED = "SUBSCRIPTION_PAUSED"
EVENT_SUBSCRIPTION_EXTENDED = "SUBSCRIPTION_EXTENDED"
EVENT_EXPIRATION = "EXPIRATION"
EVENT_TRANSFER = "TRANSFER"

# Events that change one account's subscription row.
STATE_EVENTS = (
    EVENT_INITIAL_PURCHASE,
    EVENT_RENEWAL,
    EVENT_PRODUCT_CHANGE,
    EVENT_CANCELLATION,
    EVENT_UNCANCELLATION,
    EVENT_BILLING_ISSUE,
    EVENT_SUBSCRIPTION_PAUSED,
    EVENT_SUBSCRIPTION_EXTENDED,
    EVENT_EXPIRATION,
)
HANDLED_EVENTS = STATE_EVENTS + (EVENT_TRANSFER, EVENT_TEST)
IGNORED_EVENTS = (
    "NON_RENEWING_PURCHASE",
    "SUBSCRIBER_ALIAS",
    "TEMPORARY_ENTITLEMENT_GRANT",
    "INVOICE_ISSUANCE",
    "VIRTUAL_CURRENCY_TRANSACTION",
)

PERIOD_TRIAL = "TRIAL"
CANCEL_REASON_REFUND = "CUSTOMER_SUPPORT"
CANCEL_REASON_BILLING = "BILLING_ERROR"

STATUS_ACTIVE = "active"
STATUS_TRIALING = "trialing"
STATUS_PAST_DUE = "past_due"
STATUS_PAUSED = "paused"
STATUS_CANCELED = "canceled"


def _ms_to_iso(value: Any) -> Optional[str]:
    try:
        ms = int(value)
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat()


def _ms(value: Any) -> Optional[int]:
    try:
        ms = int(value)
    except (TypeError, ValueError):
        return None
    return ms if ms > 0 else None


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


@dataclass(frozen=True)
class StoreEvent:
    """One RevenueCat event, reduced to the fields the receiver acts on."""

    event_id: str
    event_type: str
    app_user_id: Optional[str]
    candidate_user_ids: tuple[str, ...]
    store: Optional[str]                 # ours: app_store / play, or None
    raw_store: Optional[str]             # RevenueCat's name, for the summary
    environment: Optional[str]           # sandbox / production, or None
    product_id: Optional[str]
    new_product_id: Optional[str]
    period_type: Optional[str]
    event_at: Optional[str]
    event_at_ms: Optional[int]
    purchased_at: Optional[str]
    expiration_at: Optional[str]
    cancel_reason: Optional[str]
    expiration_reason: Optional[str]
    transaction_id: Optional[str]        # raw; hashed before it is stored
    original_transaction_id: Optional[str]
    transferred_from: tuple[str, ...] = field(default_factory=tuple)
    transferred_to: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_state_event(self) -> bool:
        return self.event_type in STATE_EVENTS

    @property
    def is_trial(self) -> bool:
        return (self.period_type or "").upper() == PERIOD_TRIAL


def parse_revenuecat_webhook(body: Mapping[str, Any] | None) -> StoreEvent:
    """Reduce a RevenueCat webhook body to a ``StoreEvent``; ValueError when
    the body is not a RevenueCat event with an id and a type."""
    if not isinstance(body, Mapping):
        raise ValueError("body is not an object")
    event = body.get("event")
    if not isinstance(event, Mapping):
        raise ValueError("body carries no event")
    event_id = _text(event.get("id"))
    event_type = (_text(event.get("type")) or "").upper()
    if not event_id:
        raise ValueError("event has no id")
    if not event_type:
        raise ValueError("event has no type")

    app_user_id = _text(event.get("app_user_id"))
    candidates: list[str] = []
    for value in [app_user_id, _text(event.get("original_app_user_id")), *(event.get("aliases") or [])]:
        text = _text(value)
        if text and text not in candidates:
            candidates.append(text)

    raw_store = (_text(event.get("store")) or "").upper() or None
    raw_env = (_text(event.get("environment")) or "").upper() or None

    def _ids(value: Any) -> tuple[str, ...]:
        if not isinstance(value, (list, tuple)):
            return tuple()
        return tuple(t for t in (_text(v) for v in value) if t)

    return StoreEvent(
        event_id=event_id,
        event_type=event_type,
        app_user_id=app_user_id,
        candidate_user_ids=tuple(candidates),
        store=REVENUECAT_STORES.get(raw_store or ""),
        raw_store=raw_store,
        environment=REVENUECAT_ENVIRONMENTS.get(raw_env or ""),
        product_id=_text(event.get("product_id")),
        new_product_id=_text(event.get("new_product_id")),
        period_type=(_text(event.get("period_type")) or "").upper() or None,
        event_at=_ms_to_iso(event.get("event_timestamp_ms")),
        event_at_ms=_ms(event.get("event_timestamp_ms")),
        purchased_at=_ms_to_iso(event.get("purchased_at_ms")),
        expiration_at=_ms_to_iso(event.get("expiration_ms")),
        cancel_reason=(_text(event.get("cancel_reason")) or "").upper() or None,
        expiration_reason=(_text(event.get("expiration_reason")) or "").upper() or None,
        transaction_id=_text(event.get("transaction_id")),
        original_transaction_id=_text(event.get("original_transaction_id")),
        transferred_from=_ids(event.get("transferred_from")),
        transferred_to=_ids(event.get("transferred_to")),
    )


@dataclass(frozen=True)
class StoreSubscriptionState:
    """What a state event does to the account's subscription row.

    ``status`` None means "keep the row's current status" (a cancellation that
    only turns auto-renew off); ``cancel_at_period_end`` None means "keep the
    row's current flag". ``effective_product_id`` is the product the plan
    follows; ``pending_product_id`` is a scheduled change not yet in effect.
    """

    status: Optional[str]
    cancel_at_period_end: Optional[bool]
    effective_product_id: Optional[str]
    pending_product_id: Optional[str]
    canceled_now: bool
    label: str


def subscription_state_for(event: StoreEvent) -> StoreSubscriptionState:
    """The Stripe-shaped state a state event maps to. ValueError for events
    that carry no subscription state (TEST, TRANSFER, the ignored kinds)."""
    kind = event.event_type
    if kind not in STATE_EVENTS:
        raise ValueError(f"{kind} carries no subscription state")
    active = STATUS_TRIALING if event.is_trial else STATUS_ACTIVE

    if kind in (EVENT_INITIAL_PURCHASE, EVENT_RENEWAL, EVENT_UNCANCELLATION, EVENT_SUBSCRIPTION_EXTENDED):
        return StoreSubscriptionState(active, False, event.product_id, None, False, kind.lower())
    if kind == EVENT_PRODUCT_CHANGE:
        # Scheduled, not in effect (RevenueCat: "this does not mean the new
        # subscription is in effect immediately"). The RENEWAL that follows
        # carries the new product id and moves the plan.
        return StoreSubscriptionState(None, None, event.product_id, event.new_product_id, False, "product_change_pending")
    if kind == EVENT_CANCELLATION:
        if event.cancel_reason == CANCEL_REASON_REFUND:
            return StoreSubscriptionState(STATUS_CANCELED, True, event.product_id, None, True, "refund")
        if event.cancel_reason == CANCEL_REASON_BILLING:
            return StoreSubscriptionState(STATUS_PAST_DUE, True, event.product_id, None, False, "cancellation_billing_error")
        return StoreSubscriptionState(None, True, event.product_id, None, False,
                                      f"cancellation_{(event.cancel_reason or 'unknown').lower()}")
    if kind == EVENT_BILLING_ISSUE:
        return StoreSubscriptionState(STATUS_PAST_DUE, None, event.product_id, None, False, "billing_issue")
    if kind == EVENT_SUBSCRIPTION_PAUSED:
        return StoreSubscriptionState(STATUS_PAUSED, None, event.product_id, None, False, "paused")
    # EVENT_EXPIRATION
    return StoreSubscriptionState(STATUS_CANCELED, True, event.product_id, None, True,
                                  f"expiration_{(event.expiration_reason or 'unknown').lower()}")
