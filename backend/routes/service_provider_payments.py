"""routes/service_provider_payments.py — provider invoicing, collection, and
payout (G1, Stripe Connect).

Founder decision (6 Sep): provider payments move real money through Stripe
Connect — a provider (vet/farrier/service_provider) onboards a Connected
Account, invoices a horse owner for a visit, and gets paid out by Stripe on
that account's own payout schedule. EquineSync is the merchant of record on
the Checkout Session and takes a platform fee via `application_fee_amount`
(the standard Stripe Connect "destination charge" pattern) — Stripe itself
handles the actual transfer and payout timing once the charge succeeds, so
this file never move money to a bank account directly.

Deliberately scoped out of this first slice (see the PR description, not
guessed at here): a founder-set commission rate (`platform_fee_cents()` in
core/provider_payments.py defaults to 0% until FD-OPS sets one),
enforcing a specific payout cadence (left at Stripe's per-account default
rather than forced from code), and 1099-K / tax-reporting surfaces.

Mixed-auth router: the Stripe webhook is anonymous (signature-verified
instead); everything else requires a logged-in provider or horse owner.
Uses the *_optional_auth facility dependency in server.py, same as
routes/subscriptions.py and routes/membership.py, so the webhook is never
blocked by a disabled/restricted facility.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from core import audit
from core.provider_access import (
    is_provider_user,
    provider_service_provider_ids,
    require_provider_horse_access,
)
from core.provider_payments import (
    CONNECT_STATUS_NOT_STARTED,
    PROVIDER_INVOICE_STATUSES,
    compute_provider_invoice_money,
    connect_status_from_account,
    platform_fee_cents,
    total_cents,
)
from core.stripe_client import (
    construct_webhook_event,
    stripe_client,
    stripe_key_mode,
    stripe_live_session_enabled,
)
from core.tenancy import barn_filter, stamp_barn

logger = logging.getLogger("equinesync.provider_payments")

_LIVE_KEY_MODES = {"restricted_live", "secret_live"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _is_production() -> bool:
    return (os.environ.get("ENVIRONMENT") or os.environ.get("ENV") or "").strip().lower() in {
        "production", "prod",
    }


def _require_provider(user: Dict[str, Any]) -> None:
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")


def _require_live_provider_payments_guard() -> bool:
    """Same founder-readiness shape as checkout/refund/void/credit/dunning:
    a test/dev key is never gated (provable end-to-end first); a live key
    needs STRIPE_LIVE_PROVIDER_PAYMENTS_ENABLED on top of the mode check."""
    mode = stripe_key_mode(os.environ.get("STRIPE_API_KEY"))
    if mode not in _LIVE_KEY_MODES:
        return False
    if not stripe_live_session_enabled("provider_payments"):
        raise HTTPException(
            503, "Live provider payments require founder readiness approval before they can be enabled.")
    return True


class LineItemIn(BaseModel):
    model_config = ConfigDict(extra="allow")
    description: Optional[str] = None
    quantity: Optional[float] = None
    unit_amount: Optional[float] = None
    amount: Optional[float] = None


class ProviderInvoiceIn(BaseModel):
    horse_id: str
    items: List[LineItemIn]
    due_date: Optional[str] = None
    notes: Optional[str] = None
    discount: float = 0.0
    tax_rate: float = 0.0


def _line_amount(li: LineItemIn) -> float:
    for name, val in (("quantity", li.quantity), ("unit_amount", li.unit_amount), ("amount", li.amount)):
        if val is not None and float(val) < 0:
            raise HTTPException(422, f"Line item {name} cannot be negative")
    if li.amount is not None:
        return round(float(li.amount), 2)
    if li.quantity is not None and li.unit_amount is not None:
        return round(float(li.quantity) * float(li.unit_amount), 2)
    raise HTTPException(422, "Each line item needs 'amount', or both 'quantity' and 'unit_amount'")


def _normalize_line(li: LineItemIn) -> dict:
    d = li.model_dump(exclude_none=True)
    d["amount"] = _line_amount(li)
    return d


def _safe_invoice(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in row.items() if k != "_id"}


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["service-provider-payments"])

    # =========================================================================
    # Stripe Connect onboarding — the provider's own person-level identity,
    # stored on their user document (not the barn-scoped `service_providers`
    # catalog row, which may have one row per barn for the same human).
    # =========================================================================

    @router.post("/service-provider/connect/onboarding-link")
    async def create_onboarding_link(request: Request, user=Depends(get_current_user)):
        _require_provider(user)
        is_live = _require_live_provider_payments_guard()
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))

        account_id = user.get("stripe_connect_account_id")
        if not account_id:
            account = client.v1.accounts.create(params={
                "type": "express",
                "email": user.get("email"),
                "business_type": "individual",
                "metadata": {"equinesync_user_id": str(user.get("id") or "")},
            })
            account_obj = account if isinstance(account, dict) else account.to_dict()
            account_id = account_obj.get("id")
            await db.users.update_one(
                {"id": user["id"]},
                {"$set": {
                    "stripe_connect_account_id": account_id,
                    "stripe_connect_status": CONNECT_STATUS_NOT_STARTED,
                    "stripe_connect_created_at": _iso(_now()),
                }},
            )

        base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")
        link = client.v1.account_links.create(params={
            "account": account_id,
            "type": "account_onboarding",
            "refresh_url": f"{base_url}/service-provider/connect/refresh",
            "return_url": f"{base_url}/service-provider/connect/complete",
        })
        link_obj = link if isinstance(link, dict) else link.to_dict()

        await audit.record(
            action="provider.connect.onboarding_link_created", user=user, request=request,
            resource_type="stripe_connect_account", resource_id=account_id,
            metadata={"is_live": is_live},
        )
        return {"url": link_obj.get("url"), "stripe_connect_account_id": account_id}

    @router.get("/service-provider/connect/status")
    async def connect_status(user=Depends(get_current_user)):
        _require_provider(user)
        account_id = user.get("stripe_connect_account_id")
        if not account_id:
            return {"status": CONNECT_STATUS_NOT_STARTED, "stripe_connect_account_id": None}
        return {
            "status": user.get("stripe_connect_status") or CONNECT_STATUS_NOT_STARTED,
            "stripe_connect_account_id": account_id,
        }

    # =========================================================================
    # Provider-created invoices — billed to the horse's owner.
    # =========================================================================

    @router.post("/service-provider/invoices")
    async def create_provider_invoice(body: ProviderInvoiceIn, request: Request,
                                      user=Depends(get_current_user)):
        _require_provider(user)
        horse = await require_provider_horse_access(db, user, body.horse_id)
        owner_id = horse.get("owner_id")
        if not owner_id:
            raise HTTPException(409, "This horse has no owner on file to invoice.")

        items = [_normalize_line(li) for li in body.items]
        if not items:
            raise HTTPException(422, "An invoice needs at least one line item")
        subtotal, discount, tax_rate, tax_amount, total = compute_provider_invoice_money(
            items, body.discount, body.tax_rate)

        provider_ids = await provider_service_provider_ids(db, user)
        invoice_id = f"pinv_{uuid.uuid4().hex[:24]}"
        doc = {
            "id": invoice_id,
            "barn_id": horse.get("barn_id"),
            "provider_user_id": user.get("id"),
            "provider_id": provider_ids[0] if provider_ids else None,
            "provider_name": user.get("full_name") or user.get("email"),
            "horse_id": body.horse_id,
            "horse_name": horse.get("name"),
            "owner_id": owner_id,
            "items": items,
            "subtotal": subtotal,
            "discount": discount,
            "tax_rate": tax_rate,
            "tax_amount": tax_amount,
            "total": total,
            "due_date": body.due_date,
            "notes": body.notes,
            "status": "open",
            "created_at": _iso(_now()),
        }
        stamp_barn(user, doc)
        await db.provider_invoices.insert_one(doc)
        await audit.record(
            action="provider_invoice.created", user=user, request=request,
            resource_type="provider_invoice", resource_id=invoice_id,
            metadata={"amount": total, "horse_id": body.horse_id, "owner_id": owner_id},
        )
        return _safe_invoice(doc)

    @router.get("/service-provider/invoices")
    async def list_provider_invoices(user=Depends(get_current_user)):
        _require_provider(user)
        rows = await db.provider_invoices.find(
            {"provider_user_id": user["id"]}, {"_id": 0},
        ).sort([("created_at", -1)]).to_list(length=500)
        return rows

    # =========================================================================
    # Owner-facing: view and pay a provider invoice.
    # =========================================================================

    @router.get("/provider-invoices")
    async def list_owner_provider_invoices(user=Depends(get_current_user)):
        rows = await db.provider_invoices.find(
            barn_filter(user, {"owner_id": user["id"]}), {"_id": 0},
        ).sort([("created_at", -1)]).to_list(length=500)
        return rows

    @router.post("/provider-invoices/{invoice_id}/checkout")
    async def checkout_provider_invoice(invoice_id: str, request: Request,
                                        user=Depends(get_current_user)):
        scope = barn_filter(user, {"id": invoice_id, "owner_id": user["id"]})
        invoice = await db.provider_invoices.find_one(scope, {"_id": 0})
        if not invoice:
            raise HTTPException(404, "Invoice not found")
        if invoice.get("status") != "open":
            raise HTTPException(409, f"Invoice is {invoice.get('status')}, not open for payment.")

        provider = await db.users.find_one(
            {"id": invoice.get("provider_user_id")}, {"_id": 0, "stripe_connect_account_id": 1,
                                                       "stripe_connect_status": 1})
        connect_account_id = (provider or {}).get("stripe_connect_account_id")
        if not connect_account_id or (provider or {}).get("stripe_connect_status") != "active":
            raise HTTPException(409, "This provider has not completed payment onboarding yet.")

        is_live = _require_live_provider_payments_guard()
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        amount_cents = total_cents(invoice["total"])
        fee_cents = platform_fee_cents(amount_cents)
        base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")

        session = client.v1.checkout.sessions.create(params={
            "mode": "payment",
            "line_items": [{
                "price_data": {
                    "currency": "usd",
                    "product_data": {"name": f"{invoice.get('provider_name') or 'Provider'} — {invoice.get('horse_name') or 'service'}"},
                    "unit_amount": amount_cents,
                },
                "quantity": 1,
            }],
            "payment_intent_data": {
                "application_fee_amount": fee_cents,
                "transfer_data": {"destination": connect_account_id},
                "metadata": {"provider_invoice_id": invoice_id},
            },
            "metadata": {"provider_invoice_id": invoice_id},
            "success_url": f"{base_url}/billing/provider-invoices/{invoice_id}?paid=1",
            "cancel_url": f"{base_url}/billing/provider-invoices/{invoice_id}",
        })
        session_obj = session if isinstance(session, dict) else session.to_dict()

        await db.provider_invoices.update_one(
            scope, {"$set": {"stripe_checkout_session_id": session_obj.get("id")}},
        )
        await audit.record(
            action="provider_invoice.checkout_created", user=user, request=request,
            resource_type="provider_invoice", resource_id=invoice_id,
            metadata={"amount_cents": amount_cents, "fee_cents": fee_cents, "is_live": is_live},
        )
        return {"url": session_obj.get("url"), "stripe_checkout_session_id": session_obj.get("id")}

    # =========================================================================
    # Webhook — anonymous, signature-verified. A SEPARATE Stripe webhook
    # endpoint/secret from subscriptions (routes/subscriptions.py) — these are
    # one-off provider-invoice Checkout Sessions and Connect account updates,
    # not subscription lifecycle events.
    # =========================================================================

    @router.post("/webhook/stripe-provider-payments")
    async def provider_payments_webhook(request: Request):
        payload = await request.body()
        sig = request.headers.get("Stripe-Signature")
        secret = os.environ.get("STRIPE_PROVIDER_WEBHOOK_SECRET")
        api_key = os.environ.get("STRIPE_API_KEY")
        if not api_key and _is_production():
            raise HTTPException(500, "STRIPE_API_KEY is required in production.")

        if secret:
            try:
                ev_obj = construct_webhook_event(payload=payload, sig_header=sig, secret=secret, api_key=api_key)
                event = ev_obj if isinstance(ev_obj, dict) else (
                    ev_obj.to_dict() if hasattr(ev_obj, "to_dict") else dict(ev_obj))
            except Exception as ex:
                logger.warning("stripe-provider-payments webhook signature invalid: %s", ex)
                raise HTTPException(400, "Invalid webhook signature.")
        else:
            if _is_production():
                raise HTTPException(500, "STRIPE_PROVIDER_WEBHOOK_SECRET is required in production.")
            try:
                import json
                event = json.loads(payload or b"{}")
            except Exception as ex:
                logger.warning("stripe-provider-payments webhook parse failed (dev): %s", ex)
                raise HTTPException(400, "Invalid webhook payload.")

        event_id = event.get("id")
        event_type = event.get("type") or ""
        if event_id:
            already = await db.provider_billing_events.find_one({"id": event_id}, {"_id": 0, "id": 1})
            if already:
                return {"ok": True, "duplicate": True}
            await db.provider_billing_events.insert_one({
                "id": event_id, "type": event_type, "received_at": _iso(_now()),
            })

        obj = (event.get("data") or {}).get("object") or {}

        if event_type == "checkout.session.completed":
            invoice_id = (obj.get("metadata") or {}).get("provider_invoice_id")
            if invoice_id:
                await db.provider_invoices.update_one(
                    {"id": invoice_id},
                    {"$set": {
                        "status": "paid",
                        "paid_at": _iso(_now()),
                        "stripe_payment_intent_id": obj.get("payment_intent"),
                    }},
                )

        elif event_type == "account.updated":
            account_id = obj.get("id")
            if account_id:
                status = connect_status_from_account(obj)
                await db.users.update_one(
                    {"stripe_connect_account_id": account_id},
                    {"$set": {
                        "stripe_connect_status": status,
                        "stripe_connect_updated_at": _iso(_now()),
                    }},
                )

        return {"ok": True}

    return router
