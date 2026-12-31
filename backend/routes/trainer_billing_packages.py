"""routes/trainer_billing_packages.py — trainer lesson-package purchase,
credit balance, and payout (G1, Stripe Connect).

Built on top of the existing Lessons/Training Plans surface
(routes/operations.py): a trainer defines package offerings here; a client
buys one for a specific rider; routes/operations.py's new
`POST /lessons/{id}/complete` decrements the purchase's remaining credits
by one each time a lesson for that (rider, trainer) pair actually happens.
Cancelled/substituted lessons never reach that endpoint, so nothing is
spent on a lesson that didn't happen.

Money model mirrors routes/service_provider_payments.py's provider payments
exactly (same founder decision, same shape): a Stripe Connect Express
account per trainer, an owner-facing Checkout Session using the standard
"destination charge" pattern, and a separate anonymous webhook. See
core/trainer_billing_packages.py's docstring for what's deliberately
deferred (payout cadence). Guardian-consent gating for a minor rider's
purchase — deferred from the first slice — is now enforced here: a package
purchase collects real money for a specific rider, which is exactly the
case the guardian/minor payment guard exists for, so `purchase_package`
runs the same WORKFLOW_PAYMENT gate routes/billing.py and
routes/recurring_charges.py already run (same closure shape as those two —
there is no shared module-level helper in this codebase; each money
surface carries its own copy next to the code it guards).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import stripe
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, FiniteFloat
from pymongo.errors import DuplicateKeyError

from core import audit
from core import connect_webhook_ledger as ledger
from core import provider_kyc as kyc
from core import barn_clock, billing_access, package_terms, rider_access
from core import provider_payouts as payouts
from core import platform_service_fee as psf
from core import platform_authority
from core import privileged_session
from core.logging_config import mark_platform_gated
from core.permissions import has_platform_role
from core.minor_safety import (
    DECISION_ALLOW,
    MINOR_STATUS_ADULT,
    MINOR_STATUS_MINOR_13_TO_17,
    MINOR_STATUS_UNDER_13,
    MINOR_STATUS_UNKNOWN,
    STUDENT_PROFILE_COLLECTION,
    WORKFLOW_PAYMENT,
    audit_safe_guardian_minor_metadata,
    guardian_minor_public_error_detail,
    guardian_minor_workflow_gate,
    load_guardian_minor_authority_rows,
    minor_status_for_student,
    normalize_minor_status,
    student_workflow_scope,
)
from core.stripe_client import (
    construct_webhook_event,
    construct_webhook_event_any,
    stripe_client,
    stripe_key_mode,
    stripe_live_session_enabled,
)
from core.tenancy import barn_filter, resolve_barn_id, stamp_barn
from core.trainer_billing_packages import (
    ACH_DISCOUNT_BPS,
    ACH_SETTLEMENT_BUSINESS_DAYS,
    MIN_TRAINER_PROCEEDS_CENTS,
    RAIL_BANK_TRANSFER,
    RAIL_CARD,
    RETURNED_PAYMENT_FEE_CENTS,
    SETTLEMENT_RETURNED,
    SETTLEMENT_VERIFICATION_FAILED,
    STRIPE_PAYMENT_METHOD_TYPES,
    ach_authorisation_text,
    charge_for_rail,
    failed_bank_payment_settlement,
    refund_disclosure,
    refund_plan,
    package_pricing,
    proceeds_cents_for,
    total_cents,
    with_pricing,
)

# Reuse the provider-payments Connect status mapping (a pure function over a
# Stripe Account object). The fee schedule is NOT shared any more: since
# FD-2026-09-27-36 trainer packages price with
# core.trainer_billing_packages.package_pricing (7% of proceeds, rounded up,
# no cap), while provider payments keep core.provider_payments.platform_fee_cents.
from core.provider_payments import (
    CONNECT_STATUS_NOT_STARTED,
)

logger = logging.getLogger("equinesync.trainer_billing_packages")

_LIVE_KEY_MODES = {"restricted_live", "secret_live"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


# FF-01-R010 item 3 (lead, 9 Nov 2026): a retry never repeats a write. A buyer's
# double click, a network retry or a second tab reuses the one open pending
# purchase for the same package and rider, and its one Checkout Session.
# The Session is created with an idempotency key built from that purchase's id,
# and its parameters come only from the stored purchase, so the same key always
# carries the same request. An open purchase is reused for CHECKOUT_REUSE_WINDOW;
# its Session expires an hour later (Stripe's expires_at must be at least 30
# minutes ahead when the Session is made) and Stripe keeps a key for 24 hours.
CHECKOUT_REUSE_WINDOW = timedelta(hours=22)
CHECKOUT_SESSION_LIFETIME = timedelta(hours=23)
CHECKOUT_REPLAY_ATTEMPTS = 3


def purchase_attempt_key(user_id: str, package_id: str, rider_id: str) -> str:
    """One open purchase per buyer, package and rider. The rail is one of its terms,
    so choosing another rail supersedes (and expires) the earlier Checkout rather
    than leaving two ways to pay open. Hashed, so the key carries no ids in clear;
    the buyer's id is part of it, so two buyers never share one."""
    raw = "|".join(str(part or "") for part in (user_id, package_id, rider_id))
    return "tpa_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def checkout_idempotency_key(purchase_id: str) -> str:
    return "trainer-package-checkout:" + purchase_id


# Everything the buyer is shown and charged for on this attempt. A reused purchase
# must carry the same terms, or the buyer would get what an earlier click showed.
CHECKOUT_TERM_FIELDS = (
    "package_id", "package_name", "checkout_product_name", "trainer_user_id", "trainer_connect_account_id",
    "rider_id", "payment_rail", "amount_cents", "package_price_cents", "discount_cents",
    "trainer_proceeds_cents", "platform_service_fee_cents", "platform_service_fee_bps",
    "lesson_credits_total", "credit_expiry", "checkout_base_url",
)


def checkout_terms_key(doc: Dict[str, Any]) -> str:
    import json
    terms = {field: doc.get(field) for field in CHECKOUT_TERM_FIELDS}
    return hashlib.sha256(json.dumps(terms, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def stripe_key_in_flight(exc: Exception) -> bool:
    """Stripe answers 409 idempotency_key_in_use while another request holds the key;
    stripe 15 raises that as a plain APIError."""
    return getattr(exc, "http_status", None) == 409 or getattr(exc, "code", None) == "idempotency_key_in_use"


def stripe_error_is_transient(exc: Exception) -> bool:
    """A failure Stripe does not store against the key, so the same key may be retried."""
    return isinstance(exc, (stripe.APIConnectionError, stripe.RateLimitError))


# FF-33-R005 (#1614): a signed event names its purchase in metadata, which says which purchase the payer
# meant, not which payment was made. An event changes a purchase only when its Checkout Session is the one
# saved on the purchase and its amount and currency are the purchase's. Every Session is made in this
# currency from the stored amount (_checkout_params), one line, no tax and no discount, so Stripe's
# amount_total for the purchase's own Session is exactly amount_cents.
PURCHASE_CURRENCY = "usd"


def checkout_evidence_mismatch(purchase: Dict[str, Any], obj: Dict[str, Any]) -> Optional[str]:
    """Why a Checkout Session object is not this purchase's own payment, or None when it is."""
    saved = purchase.get("stripe_checkout_session_id")
    if not saved or obj.get("id") != saved:
        return "session_mismatch"
    amount = obj.get("amount_total")
    # An integer number of cents, as Stripe sends it: never text, a float, or True (which equals 1).
    if type(amount) is not int or amount != purchase.get("amount_cents"):
        return "amount_mismatch"
    if str(obj.get("currency") or "").lower() != PURCHASE_CURRENCY:
        return "currency_mismatch"
    return None


def attempt_is_open(row: Optional[Dict[str, Any]], now: datetime) -> bool:
    """Still reusable: pending, never authorised or paid, and inside its reuse window.
    (The webhook also closes the attempt on completion; this is the second line.)"""
    if not row or row.get("status") != "pending":
        return False
    if row.get("settlement_status") not in (None, "awaiting_authorization") or row.get("authorized_at"):
        return False
    until = row.get("checkout_open_until")
    try:
        return bool(until) and datetime.fromisoformat(str(until)) > now
    except ValueError:
        return False


def _is_production() -> bool:
    return (os.environ.get("ENVIRONMENT") or os.environ.get("ENV") or "").strip().lower() in {
        "production", "prod",
    }


def _money(x: Any) -> float:
    return round(float(x) + 0.0, 2)


def _require_trainer(user: Dict[str, Any]) -> None:
    billing_access.require_not_minor(user)  # Financial routes only; operational trainer access is separate.
    if (user.get("role") or "").strip().lower() != "trainer":
        raise HTTPException(403, "Trainer account required")


def _bank_transfer_available() -> bool:
    """Bank transfer is offered only when its own flag is on for a live key
    (test keys are never gated). The platform endpoint must carry the two
    async Checkout events before the flag is turned on (terms 7.7)."""
    return stripe_live_session_enabled("trainer_package_ach")


def _require_live_trainer_packages_guard() -> bool:
    """Same founder-readiness shape as provider payments: a test/dev key is
    never gated; a live key needs STRIPE_LIVE_TRAINER_PACKAGES_ENABLED."""
    mode = stripe_key_mode(os.environ.get("STRIPE_API_KEY"))
    if mode not in _LIVE_KEY_MODES:
        return False
    if not stripe_live_session_enabled("trainer_packages"):
        raise HTTPException(
            503, "Live trainer packages require founder readiness approval before they can be enabled.")
    return True


class ConnectOnboardingIn(BaseModel):
    """D4 (Provider Onboarding, Connected Accounts, and KYC Policy):
    the Legal-Payee Principle (§3) means the payout recipient should be
    whoever is legally entitled to the money, not assumed to always be an
    individual — a trainer operating as an incorporated business entity is
    the entity, not the person, for Stripe's KYC purposes (§4). This is
    only asked at Connect account *creation*; changing it afterward is a
    material legal-entity change (§25-26) this endpoint deliberately does
    not handle -- that needs its own reviewed flow, not a silent PATCH.
    """
    business_type: Literal["individual", "company"] = "individual"


class TrainerPackageIn(BaseModel):
    """FD-2026-09-27-37: the trainer enters what they are to receive. The
    buyer-facing Package Price is derived (core.trainer_billing_packages).
    `price` is accepted from older clients and read as proceeds in dollars,
    the same reading decision 5 gives packages stored before the change."""
    name: str = Field(..., min_length=1, max_length=200)
    description: Optional[str] = None
    trainer_proceeds_cents: Optional[int] = Field(None, gt=0)
    price: Optional[FiniteFloat] = Field(None, gt=0)
    lesson_credits: int = Field(..., gt=0)
    # FF-14-R006 (founder, 31 Oct 2026): the trainer decides whether credits expire, and
    # what happens at expiry. Checked by core.package_terms.clean; absent means never.
    credit_expiry: Optional[Dict[str, Any]] = None

    def proceeds_cents(self) -> int:
        if self.trainer_proceeds_cents is not None:
            return int(self.trainer_proceeds_cents)
        if self.price is not None:
            return total_cents(self.price)
        raise HTTPException(422, "trainer_proceeds_cents is required.")


class PurchaseIn(BaseModel):
    rider_id: str
    # FD-2026-09-27-37 clause 7.1: the rail is chosen in EquineSync's own UI
    # before the Checkout Session exists, because the amount and the
    # application fee differ by rail and are fixed at Session creation.
    payment_rail: Literal["card", "bank_transfer"] = "card"
    # Guardian/minor payment guard (same request shape routes/operations.py
    # uses for lesson creation): a consented flow passes back the scope and
    # state token it was issued; an adult rider needs neither.
    guardian_guard_scope_reference: Optional[str] = None
    guardian_state_token: Optional[str] = None
    # FF-14-R006 (CodeRabbit, 16 Nov 2026): the expiry terms the shop showed for this package, or none. A purchase
    # keeps expiring terms only if the buyer was shown them (core/package_terms.seen_matches).
    credit_expiry_seen: Optional[Dict[str, Any]] = None


class RefundDueCreditIn(BaseModel):
    """FF-14-R006: confirm the purchase's expired credits held as account credit."""
    refund_due_entry_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=1, max_length=500)


class CreditSettingsIn(BaseModel):
    spend_scope: str = Field(..., min_length=1, max_length=40)


class RemoveCreditsIn(BaseModel):
    """FF-14-R007 (b): remove lesson credits no lesson used (core/package_credit_removal). ``remaining_seen`` is the
    balance the trainer read, so a change since is refused rather than removed against."""
    request_id: str = Field(..., min_length=8, max_length=128)
    credits: int = Field(..., gt=0)
    reason: str = Field(..., min_length=1, max_length=500)
    remaining_seen: int = Field(..., ge=0)


class PurchaseRefundIn(BaseModel):
    """Terms 4.1: the trainer's own cancellation policy decides whether and how
    much of their proceeds go back; Option C decides the fee. `lesson_credits`
    defaults to every remaining credit."""
    lesson_credits: Optional[int] = Field(None, gt=0)
    reason: str = Field(..., min_length=1, max_length=500)
    # FF-14-R006: confirm the refund held at expiry (core.trainer_package_expiry) as cash,
    # naming any one held cash entry; all of the purchase's held cash entries are refunded
    # together, from refund_due_credits, never from `lesson_credits`.
    refund_due_entry_id: Optional[str] = Field(None, min_length=1, max_length=64)


def _safe_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in row.items() if k != "_id"}


def _refund_response_dict(value: Any) -> dict:
    """Normalize a receipt without persisting an arbitrary provider object."""
    try:
        result = value if isinstance(value, dict) else value.to_dict()
    except Exception:
        return {}
    return result if isinstance(result, dict) else {}


def _refund_reference(value: Any) -> Optional[str]:
    # Stripe references are bounded ASCII identifiers, not user-entered text.
    if (isinstance(value, str) and 0 < len(value) <= 255
            and value.isascii() and all(c.isalnum() or c == '_' for c in value)):
        return value
    return None


def _package_refund_receipt(value: Any, *, amount: int, target_field: str,
                            target: str, customer_refund: bool) -> dict:
    """Safe phase evidence; a saved reference alone never proves completion."""
    obj = _refund_response_dict(value)
    currency = obj.get('currency')
    currency = currency if (isinstance(currency, str) and len(currency) == 3
                            and currency.isascii() and currency.isalpha()) else None
    receipt = {
        'id': _refund_reference(obj.get('id')),
        'amount': obj.get('amount') if type(obj.get('amount')) is int else None,
        'currency': currency,
        target_field: _refund_reference(obj.get(target_field)),
    }
    issues = []
    prefix = 're_' if customer_refund else 'trr_'
    if not receipt['id'] or not receipt['id'].startswith(prefix) or len(receipt['id']) == len(prefix):
        issues.append('missing_or_invalid_id')
    if receipt['amount'] != amount:
        issues.append('amount_mismatch')
    if currency != 'usd':
        issues.append('currency_mismatch')
    if receipt[target_field] != target:
        issues.append('target_mismatch')
    if customer_refund:
        status = obj.get('status')
        receipt['status'] = status if isinstance(status, str) and status in {
            'succeeded', 'pending', 'requires_action', 'failed', 'canceled',
        } else 'unknown'
        if receipt['status'] != 'succeeded':
            issues.append('refund_not_succeeded')
    # Reversal receipts have no refund-style status/livemode requirement.
    receipt['validation'] = 'confirmed' if not issues else 'unconfirmed'
    receipt['issues'] = issues
    return receipt


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["trainer-billing-packages"])

    # =========================================================================
    # Stripe Connect onboarding — same fields/shape as
    # routes/service_provider_payments.py, kept as a small local duplicate
    # rather than a cross-module dependency (a trainer is not a "provider").
    # =========================================================================

    @router.post("/trainer/connect/onboarding-link")
    async def create_onboarding_link(request: Request, body: ConnectOnboardingIn = ConnectOnboardingIn(),
                                     user=Depends(get_current_user)):
        _require_trainer(user)
        is_live = _require_live_trainer_packages_guard()
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))

        account_id = user.get("stripe_connect_account_id")
        holder, unused = user, None
        if not account_id:
            try:
                account = client.v1.accounts.create(params={
                        "type": "express",
                    "email": user.get("email"),
                    "business_type": body.business_type,
                    "metadata": {"equinesync_user_id": str(user.get("id") or "")},
                    # Platform destination charges require transfers on the payee.
                    "capabilities": {"transfers": {"requested": True}},
                })
            except stripe.StripeError as exc:
                # The live account has to be enabled as a Stripe Connect platform
                # (cutover plan 4.2, founder prerequisite) before Express accounts
                # can be created. Fail closed with a disclosure-safe message and
                # write nothing, rather than a bare 500.
                logger.warning("trainer connect onboarding refused by Stripe: %s", type(exc).__name__)
                raise HTTPException(503, "Payout onboarding is not available yet: EquineSync's Stripe Connect platform setup is incomplete. Nothing was changed on your account; contact support.")
            account_obj = account if isinstance(account, dict) else account.to_dict()
            account_id = account_obj.get("id")
            holder, unused = await kyc.save_new_account(db.users, user["id"], account_id, {
                "stripe_connect_status": CONNECT_STATUS_NOT_STARTED,
                "stripe_connect_business_type": body.business_type,
                "stripe_connect_created_at": _iso(_now()),
                "payout_eligibility": kyc.initial_eligibility(_now()),
            })
            account_id = holder["stripe_connect_account_id"]

        base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")
        # KYC-1: account_onboarding until Stripe has the details, then
        # account_update for step-up verification (architecture §3.4).
        link = client.v1.account_links.create(params={
            "account": account_id,
            "type": kyc.onboarding_link_type(holder),
            "refresh_url": f"{base_url}/trainer/connect/refresh",
            "return_url": f"{base_url}/trainer/connect/complete",
        })
        link_obj = link if isinstance(link, dict) else link.to_dict()

        await audit.record(
            action="trainer.connect.onboarding_link_created", user=user, request=request,
            resource_type="stripe_connect_account", resource_id=account_id,
            metadata={"is_live": is_live, **({"unused_stripe_account_id": unused} if unused else {})},
        )
        return {"url": link_obj.get("url"), "stripe_connect_account_id": account_id}

    @router.get("/trainer/connect/status")
    async def connect_status(user=Depends(get_current_user)):
        _require_trainer(user)
        account_id = user.get("stripe_connect_account_id")
        eligibility = kyc.eligibility_view(user)
        if not account_id:
            return {"status": CONNECT_STATUS_NOT_STARTED, "stripe_connect_account_id": None,
                    "payout_eligibility": eligibility}
        return {
            "status": user.get("stripe_connect_status") or CONNECT_STATUS_NOT_STARTED,
            "stripe_connect_account_id": account_id,
            "payout_eligibility": eligibility,
            "payouts": await payouts.payout_summary(db, account_id),  # F-27-7
        }

    # =========================================================================
    # Package offerings (trainer-authored) and purchases (client-bought).
    # =========================================================================

    @router.post("/trainer/packages")
    async def create_package(body: TrainerPackageIn, user=Depends(get_current_user)):
        _require_trainer(user)
        proceeds = body.proceeds_cents()
        if proceeds < MIN_TRAINER_PROCEEDS_CENTS:
            raise HTTPException(
                422,
                f"The minimum you can receive for a package is ${MIN_TRAINER_PROCEEDS_CENTS / 100:.2f}.",
            )
        from core import package_terms
        credit_expiry = package_terms.clean(body.credit_expiry)
        pricing = package_pricing(proceeds)
        package_id = f"tpkg_{uuid.uuid4().hex[:24]}"
        doc = {
            "id": package_id,
            "trainer_user_id": user.get("id"),
            "trainer_name": user.get("full_name") or user.get("email"),
            "name": body.name,
            "description": body.description,
            # Package Price in dollars, the regular price shown everywhere (terms 1.5, 2.1).
            "price": _money(pricing["package_price_cents"] / 100),
            "trainer_proceeds_cents": pricing["trainer_proceeds_cents"],
            "platform_service_fee_cents": pricing["platform_service_fee_cents"],
            "platform_service_fee_bps": pricing["platform_service_fee_bps"],
            "package_price_cents": pricing["package_price_cents"],
            "pricing_version": "fd37-fee-inclusive",
            "lesson_credits": body.lesson_credits,
            **({"credit_expiry": credit_expiry} if credit_expiry else {}),
            "active": True,
            "created_at": _iso(_now()),
        }
        stamp_barn(user, doc)
        from core.finance_editor_commands import stamp_creation
        await db.trainer_packages.insert_one(stamp_creation(doc))
        return with_pricing(_safe_row(doc))

    @router.get("/trainer/packages/terms-options")
    async def package_terms_options(user=Depends(get_current_user)):
        """What the package form may offer (FF-14-R006): expiring credits only while
        TRAINING_FEATURES names packages and credit_expiry, so the form never offers terms the API refuses."""
        _require_trainer(user)
        return {"credit_expiry": {"available": package_terms.expiry_on(),
                                  "max_days": package_terms.MAX_DAYS, "at_expiry": list(package_terms.AT_EXPIRY),
                                  "refund_forms": list(package_terms.REFUND_FORMS)}}

    @router.get("/trainer/packages")
    async def list_own_packages(user=Depends(get_current_user)):
        _require_trainer(user)
        rows = await db.trainer_packages.find(
            {"trainer_user_id": user["id"]}, {"_id": 0},
        ).sort([("created_at", -1)]).to_list(length=200)
        return [package_terms.shown_package(with_pricing(r)) for r in rows]

    # ---- who a buyer may buy for (F-25-6, 2 Oct 2026) ----
    # Barn management buys for any rider in the barn (a family paying at the
    # desk). Every other buyer, an owner, a parent, an adult rider, buys only
    # for the riders they may act for (core/rider_access.py): their own record,
    # a child they are a verified guardian of, an adult rider the barn linked to
    # their account. A minor account never buys (FD-2026-10-02-41).
    _BUY_FOR_ANY_RIDER_ROLES = {"admin", "barn_owner", "barn_manager"}

    async def _buyable_riders(user) -> List[Dict[str, Any]]:
        billing_access.require_not_minor(user)
        if user.get("role") in _BUY_FOR_ANY_RIDER_ROLES:
            return await db.riders.find(barn_filter(user, {}), {"_id": 0}).sort("created_at", -1).to_list(length=500)
        return await rider_access.riders_visible_to(db, user)

    @router.get("/trainer-packages/buyable-riders")
    async def list_buyable_riders(user=Depends(get_current_user)):
        """The riders this account may buy a lesson package for: id and name only."""
        return [{"id": r.get("id"), "full_name": r.get("full_name")} for r in await _buyable_riders(user)]

    @router.get("/trainer-packages")
    async def list_available_packages(user=Depends(get_current_user)):
        billing_access.require_not_minor(user)  # FD-2026-10-02-41
        """Owner-facing browse: every active package offered in this barn."""
        rows = await db.trainer_packages.find(
            barn_filter(user, {"active": True}), {"_id": 0},
        ).sort([("created_at", -1)]).to_list(length=200)
        return [package_terms.shown_package(with_pricing(r)) for r in rows]

    @router.get("/trainer/package-purchases")
    async def list_purchases_for_trainer(user=Depends(get_current_user)):
        _require_trainer(user)
        rows = await db.trainer_package_purchases.find(
            {"trainer_user_id": user["id"]}, {"_id": 0},
        ).sort([("created_at", -1)]).to_list(length=500)
        from core.billing_projection import project_package_purchase
        from core.package_credit_history import with_credit_uses
        # FF-14-R007 (a): the lesson each credit was used on, on the clock of that purchase's barn.
        return await with_credit_uses(db, [{**package_terms.shown_purchase(row), "financial_projection": project_package_purchase(row)}
                                           for row in rows], zones=True)

    @router.get("/trainer-package-purchases")
    async def list_own_purchases(user=Depends(get_current_user)):
        """Owner-facing: purchases this account made, with remaining credits."""
        billing_access.require_not_minor(user)
        rows = await db.trainer_package_purchases.find(
            barn_filter(user, {"purchased_by_user_id": user["id"]}), {"_id": 0},
        ).sort([("created_at", -1)]).to_list(length=500)
        from core.billing_projection import project_package_purchase
        # A package's expiry is a cutoff against lesson times, so a family reads it on the barn's clock.
        zone = getattr(await barn_clock.barn_zone(db, resolve_barn_id(user)), "key", None)
        from core.package_credit_history import with_credit_uses
        shown = await with_credit_uses(db, [{**package_terms.shown_purchase(row), "financial_projection": project_package_purchase(row),
                                             "barn_timezone": zone} for row in rows])
        # FF-14-R007 (b): a buyer reads each removal in credit_removals, never the stored record, which names the
        # trainer's account and the request id.
        return [{k: v for k, v in row.items() if k != "credit_corrections"} for row in shown]

    # ---------------- Guardian/minor payment guard ----------------
    # Faithful copy of routes/billing.py's subject-resolution + gate closures,
    # narrowed to this surface's one subject: the rider the package is bought
    # for (plus the buyer's own student profile, if the buyer is themself a
    # rider buying for themself). Fails closed on unknown age, same as every
    # other guarded money path (test_cgp006 GMS-T-001 locks that rule).

    def _minor_status_from_age(age) -> str:
        try:
            years = int(age)
        except (TypeError, ValueError):
            return MINOR_STATUS_UNKNOWN
        if years < 13:
            return MINOR_STATUS_UNDER_13
        if years < 18:
            return MINOR_STATUS_MINOR_13_TO_17
        return MINOR_STATUS_ADULT

    async def _student_from_profile_id(user, student_profile_id):
        if not student_profile_id:
            return None
        return await db[STUDENT_PROFILE_COLLECTION].find_one(
            barn_filter(user, {"id": student_profile_id}), {"_id": 0},
        )

    async def _student_from_rider(user, rider: Optional[Dict[str, Any]]):
        if not rider:
            return None
        if rider.get("student_profile_id"):
            linked = await _student_from_profile_id(user, rider["student_profile_id"])
            if linked:
                return linked
            return {
                "id": rider["student_profile_id"],
                "barn_id": user.get("barn_id") or "primary",
                "minor_status": MINOR_STATUS_UNKNOWN,
            }
        minor_status = normalize_minor_status(rider.get("minor_status") or MINOR_STATUS_UNKNOWN)
        if minor_status == MINOR_STATUS_UNKNOWN and rider.get("age") is not None:
            minor_status = _minor_status_from_age(rider.get("age"))
        student = {
            "id": f"rider:{rider.get('id')}",
            "barn_id": rider.get("barn_id") or user.get("barn_id") or "primary",
            "birthdate": rider.get("birthdate"),
            "minor_status": minor_status,
        }
        student["minor_status"] = minor_status_for_student(student)
        return student

    def _purchase_scope_reference(students: list, explicit: Optional[str], purchase_id: str) -> str:
        explicit = str(explicit or "").strip()
        if explicit:
            return explicit
        guarded = [s for s in students if minor_status_for_student(s) != MINOR_STATUS_ADULT]
        if len(guarded) == 1:
            scoped = student_workflow_scope(guarded[0].get("id"), WORKFLOW_PAYMENT)
            if scoped:
                return scoped
        return f"trainer_package_purchase:{purchase_id}"

    async def _enforce_purchase_payment_guard(*, user, request: Request, rider: Dict[str, Any],
                                              purchase_id: str, body: PurchaseIn) -> Dict[str, Any]:
        students: list = []
        seen: set = set()
        for candidate in (
            await _student_from_rider(user, rider),
            await _student_from_profile_id(user, user.get("student_profile_id")),
        ):
            if candidate and str(candidate.get("id") or "") not in seen:
                students.append(candidate)
                seen.add(str(candidate.get("id") or ""))
        barn_id = user.get("barn_id") or rider.get("barn_id") or "primary"
        scope_reference = _purchase_scope_reference(students, body.guardian_guard_scope_reference, purchase_id)
        if students and all(minor_status_for_student(s) == MINOR_STATUS_ADULT for s in students):
            links, consents = [], []
        else:
            links, consents = await load_guardian_minor_authority_rows(
                db,
                barn_id=barn_id,
                student_profile_ids=[s.get("id") for s in students],
                workflow=WORKFLOW_PAYMENT,
            )
        gate = guardian_minor_workflow_gate(
            workflow=WORKFLOW_PAYMENT,
            students=students,
            guardian_links=links,
            workflow_consents=consents,
            barn_id=barn_id,
            scope_reference=scope_reference,
            policy_version="billing-payment-v1",
            expected_state_token=body.guardian_state_token,
            action="trainer_package.purchase",
        )
        if gate["decision"] == DECISION_ALLOW:
            gate["scope_reference"] = scope_reference
            return gate
        await audit.record(
            action="trainer_package.guardian_minor_payment_blocked",
            user=user,
            request=request,
            resource_type="trainer_package_purchase",
            resource_id=purchase_id,
            outcome="denied",
            status_code=403,
            metadata=audit_safe_guardian_minor_metadata(gate),
            _db=db,
        )
        raise HTTPException(status_code=403, detail=guardian_minor_public_error_detail(gate))

    async def _own_refundable_purchase(user, purchase_id: str, refund_due_entry_id: Optional[str] = None) -> Dict[str, Any]:
        purchase = await db.trainer_package_purchases.find_one(
            {"id": purchase_id, "trainer_user_id": user["id"]}, {"_id": 0})
        if not purchase:
            raise HTTPException(404, "Purchase not found")
        if purchase.get("status") not in ("active", "depleted"):
            raise HTTPException(409, f"A {purchase.get('status')} purchase cannot be refunded.")
        if refund_due_entry_id:
            entry = _refund_due_entry(purchase, refund_due_entry_id)
            if entry is None or entry.get("state") != "due":
                raise HTTPException(409, "That expired-credit refund is not waiting for confirmation.")
            if entry.get("refund_form") != "cash":
                raise HTTPException(409, "Confirm an account-credit refund as account credit, not as cash.")
            if any(type(e.get("credits")) is not int or e["credits"] < 1 or not isinstance(e.get("id"), str) or not e["id"]
                   for e in _held_cash(purchase)):  # checked before Stripe is called
                raise HTTPException(409, "This purchase's held refund needs review before it can be confirmed.")
        elif int(purchase.get("lesson_credits_remaining") or 0) <= 0:
            raise HTTPException(409, "No unused lesson credits remain to refund.")
        if not purchase.get("stripe_payment_intent_id"):
            raise HTTPException(409, "This purchase has no recorded payment to refund.")
        return purchase

    def _refund_due_entry(purchase: Dict[str, Any], entry_id: str) -> Optional[Dict[str, Any]]:
        return next((e for e in purchase.get("refund_due") or [] if e.get("id") == entry_id), None)

    def _held_cash(purchase: Dict[str, Any]) -> list:
        """Every cash refund still held on the purchase. They are confirmed together, so
        Option C sees the whole package (an expiry entry plus one from a later undo)."""
        return [e for e in purchase.get("refund_due") or [] if e.get("state") == "due" and e.get("refund_form") == "cash"]

    def _refund_request(purchase: Dict[str, Any], lesson_credits: Optional[int], refund_due_entry_id: Optional[str]):
        """The credits and plan source for a refund: an expired-credit refund takes the
        held entry's credits; an ordinary one takes the request or every remaining credit."""
        if refund_due_entry_id:
            return sum(e["credits"] for e in _held_cash(purchase)), "refund_due"
        return lesson_credits or int(purchase.get("lesson_credits_remaining") or 0), "remaining"

    @router.get("/trainer/package-purchases/{purchase_id}/refund-preview")
    async def refund_preview(purchase_id: str, lesson_credits: Optional[int] = None,
                             refund_due_entry_id: Optional[str] = None,
                             user=Depends(get_current_user)):
        """What a refund would do before the trainer commits: the buyer's
        refund, the fee refunded or retained, and the disclosure the buyer
        will read (terms 4.2, Option C)."""
        _require_trainer(user)
        purchase = await _own_refundable_purchase(user, purchase_id, refund_due_entry_id)
        credits, source = _refund_request(purchase, lesson_credits, refund_due_entry_id)
        try:
            plan = refund_plan(purchase, credits, source=source)
        except ValueError as ex:
            raise HTTPException(422, str(ex))
        plan["disclosure"] = refund_disclosure(plan, purchase.get("package_name") or "the package")
        return plan

    @router.post("/trainer/package-purchases/{purchase_id}/refund")
    async def refund_purchase(purchase_id: str, body: PurchaseRefundIn, request: Request,
                              user=Depends(get_current_user)):
        _require_trainer(user)
        purchase = await _own_refundable_purchase(user, purchase_id, body.refund_due_entry_id)
        credits, source = _refund_request(purchase, body.lesson_credits, body.refund_due_entry_id)
        try:
            plan = refund_plan(purchase, credits, source=source)
        except ValueError as ex:
            raise HTTPException(422, str(ex))
        if plan["refund_cents"] <= 0:
            raise HTTPException(409, "Nothing is left to refund on this purchase.")

        is_live = _require_live_trainer_packages_guard()
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        from core import financial_effect_claims as effects
        effect = await effects.claim(db.trainer_package_purchases, purchase, user=user, kind="refund", request_id=getattr(request.state, "editor_request_id", None))
        # Evidence-format version only: this is not a new cancellation policy.
        intent = {
            "format_version": "trainer-package-refund-receipt-v1",
            "purchase_id": purchase_id,
            "actor_id": effect["actor_id"],
            "request_id": effect["request_id"],
            "payment_intent": purchase["stripe_payment_intent_id"],
            "currency": "usd",
            "refund_cents": plan["refund_cents"],
            "proceeds_refunded_cents": plan["proceeds_refunded_cents"],
            "credits_to_refund": plan["credits_to_refund"],
            "fee_refunded_cents": plan["fee_refunded_cents"],
            "fee_retained_cents": plan["fee_retained_cents"],
            "full_unused_package": plan["full_unused_package"],
            "refund_due_entry_id": body.refund_due_entry_id,
            # Every held cash entry this confirmation settles, recorded before the refund.
            "refund_due_entry_ids": sorted(e["id"] for e in _held_cash(purchase)) if body.refund_due_entry_id else None,
            "reverse_transfer": plan["full_unused_package"],
            "refund_application_fee": plan["full_unused_package"],
        }
        effect = await effects.observe(db.trainer_package_purchases, purchase, effect,
                                       phase="intent", observation=intent)
        metadata = {
            "trainer_package_purchase_id": purchase_id,
            "equinesync_operation_id": effect["id"],
            "equinesync_reason": body.reason[:500],
            "equinesync_actor_user_id": str(user.get("id") or ""),
            "credits_refunded": str(plan["credits_to_refund"]),
            "fee_retained_cents": str(plan["fee_retained_cents"]),
        }
        # Preserve Option C's existing request: full unused combines the refund,
        # transfer and fee requests; partial refunds retain the platform fee.
        # These flags express intent, not independent fee-settlement receipts.
        refund = client.v1.refunds.create(params={
            "payment_intent": intent["payment_intent"],
            "amount": plan["refund_cents"],
            "reverse_transfer": plan["full_unused_package"],
            "refund_application_fee": plan["full_unused_package"],
            "reason": "requested_by_customer",
            "metadata": metadata,
        }, options={"idempotency_key": "package-refund:" + effect["id"]})
        refund_obj = _package_refund_receipt(
            refund, amount=plan["refund_cents"], target_field="payment_intent",
            target=intent["payment_intent"], customer_refund=True,
        )
        effect = await effects.observe(db.trainer_package_purchases, purchase, effect,
                                       phase="refund", observation=refund_obj)
        if refund_obj["validation"] != "confirmed":
            raise HTTPException(409, "The processor refund is pending or unresolved. The package remains held for receipt review.")

        reversal_id = None
        if not plan["full_unused_package"]:
            # Never perform a second phase until the exact customer refund has
            # been confirmed and durably saved under the original held effect.
            payment = client.v1.payment_intents.retrieve(
                intent["payment_intent"], params={"expand": ["latest_charge"]})
            payment_obj = _refund_response_dict(payment)
            charge = _refund_response_dict(payment_obj.get("latest_charge"))
            transfer_id = _refund_reference(charge.get("transfer"))
            if (payment_obj.get("id") != intent["payment_intent"] or not transfer_id
                    or not transfer_id.startswith("tr_") or len(transfer_id) <= 3):
                raise HTTPException(409, "The refund transfer target is unresolved. The package remains held for review.")
            reversal_intent = {
                "payment_intent": intent["payment_intent"],
                "transfer": transfer_id,
                "amount": plan["proceeds_refunded_cents"],
                "currency": "usd",
            }
            effect = await effects.observe(db.trainer_package_purchases, purchase, effect,
                                           phase="reversal_intent", observation=reversal_intent)
            reversal = client.v1.transfers.reversals.create(
                transfer_id, params={"amount": plan["proceeds_refunded_cents"], "metadata": metadata},
                options={"idempotency_key": "package-refund-reversal:" + effect["id"]})
            reversal_obj = _package_refund_receipt(
                reversal, amount=plan["proceeds_refunded_cents"], target_field="transfer",
                target=transfer_id, customer_refund=False,
            )
            effect = await effects.observe(db.trainer_package_purchases, purchase, effect,
                                           phase="reversal", observation=reversal_obj)
            if reversal_obj["validation"] != "confirmed":
                raise HTTPException(409, "The refund transfer reversal is unresolved. The package remains held for review.")
            reversal_id = reversal_obj["id"]
        ts = _iso(_now())
        remaining_after = plan["credits_remaining_after"]
        entry = {
            "id": str(uuid.uuid4()),
            "at": ts,
            "by_user_id": user.get("id"),
            "reason": body.reason,
            "lesson_credits": plan["credits_to_refund"],
            "refund_cents": plan["refund_cents"],
            "proceeds_refunded_cents": plan["proceeds_refunded_cents"],
            "fee_refunded_cents": plan["fee_refunded_cents"],
            "fee_retained_cents": plan["fee_retained_cents"],
            "stripe_refund_id": refund_obj.get("id"),
            "stripe_transfer_reversal_id": reversal_id,
            "is_live": is_live,
        }
        disclosure = refund_disclosure(plan, purchase.get("package_name") or "the package")
        updates = {
            "lesson_credits_remaining": remaining_after,
            "refunded_credits": int(purchase.get("refunded_credits") or 0) + plan["credits_to_refund"],
            "refunded_amount_cents": int(purchase.get("refunded_amount_cents") or 0) + plan["refund_cents"],
            "platform_fee_retained_cents": plan["fee_retained_cents"],
            "platform_fee_refunded_cents": int(purchase.get("platform_fee_refunded_cents") or 0) + plan["fee_refunded_cents"],
            "last_refunded_at": ts,
            "last_refund_disclosure": disclosure,
            "refunds": list(purchase.get("refunds") or []) + [entry],
        }
        if body.refund_due_entry_id:
            # The held entry is settled; the claim pinned refund_due, so this read is current.
            updates["refund_due_credits"] = int(purchase.get("refund_due_credits") or 0) - plan["credits_to_refund"]
            settled = {e["id"] for e in _held_cash(purchase)}
            updates["refund_due"] = [
                {**e, "state": "refunded", "refunded_at": ts, "refund_entry_id": entry["id"],
                 "stripe_refund_id": entry["stripe_refund_id"]} if e.get("id") in settled else e
                for e in purchase.get("refund_due") or []]
            entry["refund_due_entry_ids"] = sorted(settled)
        if remaining_after == 0 and int(updates.get("refund_due_credits", purchase.get("refund_due_credits") or 0)) == 0:
            updates["status"] = "refunded"
            updates["refunded_at"] = ts
        await effects.complete(db.trainer_package_purchases, purchase, effect, updates, provider_id=refund_obj["id"])

        if purchase.get("purchased_by_user_id"):
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.insert_one(db, {
                "id": str(uuid.uuid4()),
                "user_id": purchase["purchased_by_user_id"],
                "event_id": entry["id"],
                "event_type": "trainer_package.refunded",
                "category": "trainer_packages",
                "title": f"Refund for {purchase.get('package_name') or 'a package'}",
                "summary": disclosure,
                "link": f"/billing/trainer-packages/{purchase_id}",
                "link_label": "View purchase",
                "task_id": None,
                "subject_horse_ids": [],
                "occurred_at": ts,
                "read_at": None,
                "created_at": ts,
            })
        await audit.record(
            action="trainer_package.refunded", user=user, request=request,
            resource_type="trainer_package_purchase", resource_id=purchase_id,
            metadata={k: entry[k] for k in ("lesson_credits", "refund_cents", "fee_refunded_cents", "fee_retained_cents",
                                            "stripe_refund_id", "stripe_transfer_reversal_id", "is_live")},
            _db=db,
        )
        row = await db.trainer_package_purchases.find_one({"id": purchase_id}, {"_id": 0})
        return {"purchase": package_terms.shown_purchase(_safe_row(row or {})), "refund": entry, "disclosure": disclosure}

    # ---------------- account credit (FF-14-R006, FINANCE_FEATURES=account_credit) ----------------

    def _require_account_credit():
        from core import trainer_credit_ledger
        if not trainer_credit_ledger.enabled():
            raise HTTPException(404, "Not found")
        return trainer_credit_ledger

    @router.post("/trainer/package-purchases/{purchase_id}/refund-due/credit")
    async def credit_refund_due(purchase_id: str, body: RefundDueCreditIn, request: Request,
                                user=Depends(get_current_user)):
        """The trainer confirms expired credits held as account credit: the buyer's wallet
        with this trainer is credited and the held entries are settled, in one
        transaction. No money moves and no fee applies. Refused (409) until founder
        question C14 decides what the credit is worth."""
        credit = _require_account_credit()
        _require_trainer(user)
        purchase = await db.trainer_package_purchases.find_one(
            {"id": purchase_id, "trainer_user_id": user["id"]}, {"_id": 0})
        if not purchase:
            raise HTTPException(404, "Purchase not found")
        if purchase.get("status") not in ("active", "depleted"):
            raise HTTPException(409, f"A {purchase.get('status')} purchase cannot be credited.")
        if purchase.get("financial_effect"):
            raise HTTPException(409, "A financial action needs confirmation. Check its saved receipt before another action.")
        held = [e for e in purchase.get("refund_due") or []
                if e.get("state") == "due" and e.get("refund_form") == "account_credit"]
        if body.refund_due_entry_id not in {e.get("id") for e in held}:
            raise HTTPException(409, "That expired-credit refund is not waiting for account credit.")
        if any(type(e.get("credits")) is not int or e["credits"] < 1 or not isinstance(e.get("id"), str) or not e["id"]
               for e in held):
            raise HTTPException(409, "This purchase's held refund needs review before it can be credited.")
        payer = purchase.get("purchased_by_user_id")
        if not payer:
            raise HTTPException(409, "This purchase has no recorded buyer to credit.")
        credits = sum(e["credits"] for e in held)
        try:
            plan = refund_plan(purchase, credits, source="refund_due")
        except ValueError as ex:
            raise HTTPException(422, str(ex))
        try:
            value = credit.credit_value_cents(plan)
        except credit.Undecided as ex:
            raise HTTPException(409, str(ex))
        if value <= 0:  # as the cash route refuses a refund of nothing
            raise HTTPException(409, "These expired credits have no value left to credit; review the purchase.")
        ids = sorted(e["id"] for e in held)
        ts = _iso(_now())
        barn_id = purchase.get("barn_id") or user.get("barn_id") or "primary"
        scope = await credit.spend_scope(db, user["id"])
        await credit.ensure_indexes(db)
        remaining_due = int(purchase.get("refund_due_credits") or 0) - credits
        settled = {
            "refund_due": [{**e, "state": "credited", "credited_at": ts, "credit_cents": value}
                           if e.get("id") in ids else e for e in purchase.get("refund_due") or []],
            "refund_due_credits": remaining_due,
            "last_credited_at": ts,
        }
        if int(purchase.get("lesson_credits_remaining") or 0) == 0 and remaining_due == 0:
            settled.update({"status": "refunded", "refunded_at": ts})
        # Every field this write was decided from must still read the same: a lesson
        # undone, a failed payment or a cash refund since the read makes it a 409.
        pinned = {k: purchase[k] if k in purchase else {"$exists": False}
                  for k in ("refund_due", "refund_due_credits", "refunded_credits", "lesson_credits_remaining",
                            "status", "settlement_status")}

        async def apply(session):
            changed = await db.trainer_package_purchases.update_one(
                {"id": purchase_id, "trainer_user_id": user["id"], "financial_effect": None, **pinned},
                {"$set": settled, "$inc": {"refunded_credits": credits}}, session=session)
            if changed.matched_count != 1:
                raise HTTPException(409, "The purchase changed; review it before crediting again.")
            try:
                issued = await credit.issue(
                    db, session, barn_id=barn_id, trainer_user_id=user["id"], payer_user_id=payer,
                    amount_cents=value, source_ref=f"trainer-package-refund-due:{purchase_id}:{','.join(ids)}",
                    reason=body.reason, at=ts, actor_id=user["id"], spend_scope=scope, require_new=True)
            except credit.DuplicateSource:
                raise HTTPException(409, "This credit was already issued; review the purchase.")
            # The buyer's notice is owed from the moment the credit exists (FU-FIN-01): recorded in
            # the same transaction, pulled once written, resent by the expiry sweep if lost.
            owed = credit.owed_notice(purchase_id=purchase_id, entry=issued, credits=credits,
                                      package_name=purchase.get("package_name"))
            await db.trainer_package_purchases.update_one(
                {"id": purchase_id}, {"$push": {credit.NOTICES_OWED: owed}}, session=session)
            return issued, owed
        entry, owed = await credit.in_transaction(db, apply)
        await audit.record(
            action="trainer_package.account_credit", user=user, request=request,
            resource_type="trainer_package_purchase", resource_id=purchase_id,
            metadata={"credit_cents": value, "lesson_credits": credits, "refund_due_entry_ids": ids,
                      "ledger_entry_id": entry["id"], "wallet_id": entry["wallet_id"]},
            _db=db,
        )
        # The credit is committed; a lost notice must not turn it into an error the trainer
        # retries into a 409. It stays owed on the purchase and the expiry sweep resends it.
        await credit.send_notice(db, owed, at=ts)
        return {"ok": True, "credit_cents": value, "credits": credits, "entry_id": entry["id"],
                "wallet_id": entry["wallet_id"], "refund_due_entry_ids": ids}

    async def _named(wallets, key, name_key):
        """Each wallet with the other party's display name, for the balance lists."""
        ids = sorted({w[key] for w in wallets if w.get(key)})
        rows = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(length=len(ids) or 1) if ids else []
        names = {r["id"]: r.get("full_name") for r in rows}
        return [{**w, name_key: names.get(w.get(key))} for w in wallets]

    @router.post("/trainer/package-purchases/{purchase_id}/remove-credits")
    async def remove_credits(purchase_id: str, body: RemoveCreditsIn, request: Request, user=Depends(get_current_user)):
        """FF-14-R007 (b): the purchase's own trainer removes credits, with a reason the buyer reads. Not refundable after."""
        _require_trainer(user)
        from core import package_credit_removal as removal
        result = await removal.remove(db, user, purchase_id, request_id=body.request_id, credits=body.credits,
                                      reason=body.reason, remaining_seen=body.remaining_seen)
        if result.pop("fresh"):
            await audit.record(
                action="trainer_package.credits_removed", user=user, request=request,
                resource_type="trainer_package_purchase", resource_id=purchase_id,
                metadata={"credits": result["credits_removed"], "remaining_before": result["remaining_before"],
                          "remaining_after": result["remaining_after"], "correction_id": result["correction_id"]},
                _db=db,
            )
        return result

    @router.get("/trainer/credit-wallets")
    async def trainer_credit_wallets(user=Depends(get_current_user)):
        """What this trainer's clients hold as account credit with them."""
        credit = _require_account_credit()
        _require_trainer(user)
        wallets = await credit.wallets(db, trainer_user_id=user["id"])
        return {"wallets": await _named(wallets, "payer_user_id", "payer_name"),
                "spend_scope": await credit.spend_scope(db, user["id"])}

    @router.get("/trainer-credit-wallets")
    async def payer_credit_wallets(user=Depends(get_current_user)):
        """The account credit this person holds with each trainer."""
        credit = _require_account_credit()
        billing_access.require_not_minor(user)
        wallets = await credit.wallets(db, payer_user_id=user["id"])
        return {"wallets": await _named(wallets, "trainer_user_id", "trainer_name")}

    @router.put("/trainer/credit-settings")
    async def set_credit_settings(body: CreditSettingsIn, user=Depends(get_current_user)):
        """The trainer chooses what account credit with them may be spent on (founder).
        Refused (409) until C14 decides the choices."""
        credit = _require_account_credit()
        _require_trainer(user)
        try:
            scope = await credit.set_spend_scope(db, user["id"], body.spend_scope, _iso(_now()))
        except credit.Undecided as ex:
            raise HTTPException(409, str(ex))
        except ValueError as ex:
            raise HTTPException(422, str(ex))
        return {"spend_scope": scope}

    @router.get("/trainer-packages/payment-options")
    async def payment_options(user=Depends(get_current_user)):
        billing_access.require_not_minor(user)  # FD-2026-10-02-41
        """What the buyer's rail chooser shows (terms section 6). Card is
        always offered; bank transfer only when its flag is on."""
        rails = [{"rail": RAIL_CARD, "label": "Card", "discount_bps": 0}]
        if _bank_transfer_available():
            rails.append({
                "rail": RAIL_BANK_TRANSFER,
                "label": "Bank transfer",
                "discount_bps": ACH_DISCOUNT_BPS,
                "settlement_business_days": ACH_SETTLEMENT_BUSINESS_DAYS,
                "returned_payment_fee_cents": RETURNED_PAYMENT_FEE_CENTS,
            })
        return {"rails": rails}

    @router.post("/trainer-packages/{package_id}/purchase")
    async def purchase_package(package_id: str, body: PurchaseIn, request: Request,
                               user=Depends(get_current_user)):
        billing_access.require_not_minor(user)
        package = await db.trainer_packages.find_one(
            barn_filter(user, {"id": package_id, "active": True}), {"_id": 0},
        )
        if not package:
            raise HTTPException(404, "Package not found")
        rider = await db.riders.find_one(barn_filter(user, {"id": body.rider_id}), {"_id": 0})
        # F-25-6: the same generic 404 whether the rider does not exist or this
        # account may not act for them, so a buyer learns nothing about riders
        # outside their own family.
        if not rider or rider.get("id") not in {r.get("id") for r in await _buyable_riders(user)}:
            raise HTTPException(404, "Rider not found")
        # FF-14-R006: the expiry terms this purchase would keep, and whether the buyer was shown them. A shop loaded
        # while credit expiry was off showed none; if it has come on since, refuse before any write or Stripe call.
        kept_terms = package_terms.snapshot(package.get("credit_expiry"))
        if not package_terms.seen_matches(kept_terms, body.credit_expiry_seen):
            if "credit_expiry_seen" not in body.model_fields_set:
                # A client built before #1547 (an old web bundle, or a native app with bundled assets) never sends
                # what it showed, so "Buy again" can't help it (the lead's reviewer, 17 Nov 2026).
                raise HTTPException(409, "This screen is out of date for this package's terms. Reload the page, or "
                                         "update the app, then choose Buy again. Nothing was charged.")
            raise HTTPException(409, "This package's terms changed since you opened it. Review them, then choose Buy "
                                     "again. Nothing was charged.")

        # Guard BEFORE any Stripe call or any write: a blocked purchase must
        # leave no Checkout Session and no pending purchase row behind.
        purchase_id = f"tpp_{uuid.uuid4().hex[:24]}"
        gate = await _enforce_purchase_payment_guard(
            user=user, request=request, rider=rider, purchase_id=purchase_id, body=body,
        )

        trainer = await db.users.find_one(
            {"id": package["trainer_user_id"]},
            {
                "_id": 0, "stripe_connect_account_id": 1, "stripe_connect_status": 1,
                "provider_billing_tier": 1, "provider_billing_fee_bps_override": 1,
                "payout_eligibility": 1,
            },
        )
        connect_account_id = (trainer or {}).get("stripe_connect_account_id")
        # KYC-1: onboarding incomplete, or an admin hold, refuses payment;
        # a step-up in progress does not while Stripe keeps payouts enabled.
        blocked = kyc.checkout_block_reason(trainer)
        if blocked:
            raise HTTPException(409, blocked.replace("This provider", "This trainer"))

        is_live = _require_live_trainer_packages_guard()
        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        # FD-2026-09-27-36/-37: the buyer pays the Package Price, one amount
        # with no fee line; the Platform Service Fee (7% of proceeds, rounded
        # up) is the application fee on the destination charge, so the
        # trainer receives their proceeds exactly. Same derivation as the
        # listing and the receipt.
        pricing = package_pricing(proceeds_cents_for(package))
        if body.payment_rail == RAIL_BANK_TRANSFER and not _bank_transfer_available():
            raise HTTPException(409, "Bank transfer is not available yet; pay by card.")
        charge = charge_for_rail(pricing, body.payment_rail)
        amount_cents = charge["amount_cents"]
        fee_cents = charge["application_fee_cents"]
        base_url = (os.environ.get("APP_BASE_URL") or "http://localhost:3000").rstrip("/")
        now = _now()
        attempt_key = purchase_attempt_key(user.get("id"), package_id, body.rider_id)

        purchase_doc = {
            "id": purchase_id,
            "package_id": package_id,
            "package_name": package["name"],
            "trainer_user_id": package["trainer_user_id"],
            "rider_id": body.rider_id,
            "purchased_by_user_id": user.get("id"),
            # What the buyer pays on the chosen rail; `package_price_cents` is
            # the regular price and `discount_cents` the bank-transfer discount
            # taken out of the fee (clause 2.9).
            "price": _money(amount_cents / 100),
            "amount_cents": amount_cents,
            "package_price_cents": pricing["package_price_cents"],
            "discount_cents": charge["discount_cents"],
            "trainer_proceeds_cents": pricing["trainer_proceeds_cents"],
            "platform_service_fee_cents": fee_cents,
            "platform_service_fee_bps": pricing["platform_service_fee_bps"],
            # FF-33-R003 PR 1 (item 8 on #1670): the fee schedule version this purchase was priced with
            # (package_pricing reads core/platform_service_fee, whose version this is), as barn, provider and agreement
            # invoices record theirs. Evidence only: not one of CHECKOUT_TERM_FIELDS, so an open purchase is reused
            # as before, and a reused one keeps what it recorded.
            "pricing_version": psf.PRICING_VERSION,
            "payment_rail": body.payment_rail,
            "settlement_status": "awaiting_authorization" if body.payment_rail == RAIL_BANK_TRANSFER else None,
            "lesson_credits_total": package["lesson_credits"],
            "lesson_credits_remaining": 0,
            # The expiry terms the buyer was shown, kept as they were (FF-14-R006); none while credit expiry is
            # off, so a purchase made then never expires (core/package_terms.snapshot).
            **({"credit_expiry": kept_terms} if kept_terms else {}),
            "status": "pending",
            "created_at": _iso(now),
            "guardian_guard_scope_reference": gate.get("scope_reference"),
            "guardian_guard_policy_version": "billing-payment-v1",
            "guardian_guard_state_token": gate.get("state_token"),
            # FF-01-R010: what the Checkout Session is made from, so a retry sends the same request.
            "open_attempt_key": attempt_key,
            "checkout_open_until": _iso(now + CHECKOUT_REUSE_WINDOW),
            "checkout_expires_at": int((now + CHECKOUT_SESSION_LIFETIME).timestamp()),
            "checkout_product_name": f"{package['name']} — {package.get('trainer_name') or 'trainer'}",
            "trainer_connect_account_id": connect_account_id,
            "checkout_base_url": base_url,
        }
        purchase_doc["checkout_terms"] = checkout_terms_key(purchase_doc)
        stamp_barn(user, purchase_doc)

        # FF-01-R010: reuse the open purchase for this buyer, package and rider,
        # unless it is no longer open or its terms changed since (then it is closed,
        # and its Session expired so the earlier tab can no longer pay for it).
        existing = await db.trainer_package_purchases.find_one({"open_attempt_key": attempt_key}, {"_id": 0})
        reuse = bool(existing) and attempt_is_open(existing, now) \
            and existing.get("checkout_terms") == purchase_doc["checkout_terms"]
        if reuse and existing.get("stripe_checkout_session_id"):
            # Inside the reuse window the stored Session is handed back only while Stripe still has it
            # open. One expired early (by the API or the dashboard) is dead even if its webhook was lost;
            # a complete one is paid with its webhook on the way. Either way _close_attempt decides:
            # expired or missing starts fresh, complete refuses. If Stripe cannot answer, the stored
            # Session is reused as before: at worst a dead link, never a second payable Session.
            reuse = _stripe_session_status(client, existing["stripe_checkout_session_id"]) \
                not in ("expired", "missing", "complete")
        if existing and not reuse:
            await _close_attempt(client, existing, now)
            existing = None
        if existing is None:
            try:
                await db.trainer_package_purchases.insert_one(dict(purchase_doc))
            except DuplicateKeyError:
                # A second click raced the first: use the row it stored.
                existing = await db.trainer_package_purchases.find_one({"open_attempt_key": attempt_key}, {"_id": 0})
                if existing is None or existing.get("checkout_terms") != purchase_doc["checkout_terms"]:
                    # Gone already, or started on terms that changed in between: never reuse it as this click.
                    raise HTTPException(409, "This purchase is already being started. Try again in a moment.")
        purchase = existing or purchase_doc
        purchase_id = purchase["id"]

        session_obj = await _checkout_session_for(
            client, purchase, user=user, request=request,
            audit_metadata={"amount_cents": purchase["amount_cents"], "fee_cents": purchase["platform_service_fee_cents"],
                            "is_live": is_live},
        )
        return {"url": session_obj.get("url"), "stripe_checkout_session_id": session_obj.get("id"),
                "trainer_package_purchase_id": purchase_id}

    def _checkout_params(purchase: Dict[str, Any]) -> Dict[str, Any]:
        """The Checkout Session request, built only from the stored purchase."""
        purchase_id = purchase["id"]
        rail = purchase.get("payment_rail") or RAIL_CARD
        base_url = purchase.get("checkout_base_url") or "http://localhost:3000"
        params: Dict[str, Any] = {
            "mode": "payment",
            "payment_method_types": STRIPE_PAYMENT_METHOD_TYPES[rail],
            "line_items": [{
                "price_data": {
                    "currency": PURCHASE_CURRENCY,
                    "product_data": {"name": purchase.get("checkout_product_name") or purchase.get("package_name") or "Package"},
                    "unit_amount": purchase["amount_cents"],
                },
                "quantity": 1,
            }],
            "payment_intent_data": {
                "application_fee_amount": purchase["platform_service_fee_cents"],
                "transfer_data": {"destination": purchase.get("trainer_connect_account_id")},
                "metadata": {"trainer_package_purchase_id": purchase_id},
            },
            "metadata": {"trainer_package_purchase_id": purchase_id},
            "success_url": f"{base_url}/billing/trainer-packages/{purchase_id}?paid=1",
            "cancel_url": f"{base_url}/billing/trainer-packages/{purchase_id}",
        }
        if purchase.get("checkout_expires_at"):
            params["expires_at"] = purchase["checkout_expires_at"]
        if rail == RAIL_BANK_TRANSFER:
            # Clauses 3.2 and 3.6: settlement wait and returned-payment fee
            # disclosed beside the authorisation itself.
            params["custom_text"] = {"submit": {"message": ach_authorisation_text({
                "amount_cents": purchase["amount_cents"],
                "discount_cents": purchase.get("discount_cents") or 0,
                "application_fee_cents": purchase["platform_service_fee_cents"],
            })}}
            # F-26-7: instant verification only; manual entry would park the purchase on microdeposits.
            params["payment_method_options"] = dict(psf.BANK_TRANSFER_PAYMENT_METHOD_OPTIONS)
        return params

    def _stripe_session_status(client, session_id: str) -> Optional[str]:
        try:
            found = client.v1.checkout.sessions.retrieve(session_id)
        except stripe.StripeError as exc:
            if getattr(exc, "code", None) == "resource_missing" or getattr(exc, "http_status", None) == 404:
                # Not in this Stripe account or mode (e.g. after a test-to-live key change): nothing payable.
                return "missing"
            logger.warning("trainer package checkout session %s could not be read: %s", session_id, exc)
            return None
        return (found if isinstance(found, dict) else found.to_dict()).get("status")

    async def _close_attempt(client, row: Dict[str, Any], now: datetime) -> None:
        """Stop reusing a purchase. A pending purchase with a Session is closed only
        once Stripe says that Session is expired: an open one is expired first, so an
        earlier tab cannot pay for it; a complete one (paid, perhaps with its webhook
        still on the way) or one Stripe cannot report starts nothing new. Stripe is
        always asked: a Session paid before its expiry stays complete, not expired."""
        session_id = row.get("stripe_checkout_session_id")
        if row.get("status") == "pending" and session_id:
            status = _stripe_session_status(client, session_id)
            if status == "open":
                try:
                    client.v1.checkout.sessions.expire(session_id)
                    status = "expired"
                except stripe.StripeError:
                    status = _stripe_session_status(client, session_id)
            if status not in ("expired", "missing"):
                logger.warning("trainer package checkout %s not closed: Session %s is %s", row.get("id"), session_id, status)
                raise HTTPException(409, "Your earlier checkout for this package may have just gone through. "
                                         "Refresh your purchases before buying again.")
        # Close only the row as read: if another request stored a Session on it since, this
        # matches nothing, the insert that follows hits the open-attempt index, and the click is
        # refused rather than leaving that Session payable beside a new one.
        await db.trainer_package_purchases.update_one(
            {"id": row["id"], "open_attempt_key": row.get("open_attempt_key"),
             "stripe_checkout_session_id": session_id if session_id else {"$exists": False}},
            {"$set": {"open_attempt_key": None, "open_attempt_closed_at": _iso(now)}},
        )

    async def _checkout_session_for(client, purchase: Dict[str, Any], *, user, request: Request,
                                    audit_metadata: Dict[str, Any]) -> Dict[str, Any]:
        """The purchase's one Checkout Session: the stored one, or Stripe's answer
        for its idempotency key. A second request that arrives while the first is
        still talking to Stripe (409 idempotency_key_in_use) waits for the stored
        Session rather than racing it. A failure Stripe stores against the key
        (anything but a connection or rate-limit error) would replay for 24 hours,
        so the Session-less purchase is removed and the next click starts fresh."""
        purchase_id = purchase["id"]
        last_error: Optional[Exception] = None
        for attempt in range(CHECKOUT_REPLAY_ATTEMPTS):
            if purchase.get("stripe_checkout_session_id") and purchase.get("stripe_checkout_url"):
                return {"id": purchase["stripe_checkout_session_id"], "url": purchase["stripe_checkout_url"]}
            try:
                session = client.v1.checkout.sessions.create(
                    params=_checkout_params(purchase),
                    options={"idempotency_key": checkout_idempotency_key(purchase_id)},
                )
            except stripe.StripeError as exc:
                if stripe_key_in_flight(exc):
                    last_error = exc
                    await asyncio.sleep(0.5 * (attempt + 1))
                    purchase = await db.trainer_package_purchases.find_one({"id": purchase_id}, {"_id": 0}) or purchase
                    continue
                if not stripe_error_is_transient(exc):
                    await db.trainer_package_purchases.delete_one(
                        {"id": purchase_id, "stripe_checkout_session_id": {"$exists": False}})
                raise
            session_obj = session if isinstance(session, dict) else session.to_dict()
            stored = await db.trainer_package_purchases.update_one(
                {"id": purchase_id, "stripe_checkout_session_id": {"$exists": False},
                 "open_attempt_key": purchase.get("open_attempt_key")},
                {"$set": {"stripe_checkout_session_id": session_obj.get("id"),
                          "stripe_checkout_url": session_obj.get("url")}},
            )
            if getattr(stored, "matched_count", 1):
                # This request stored the Session, so it records the checkout (once per purchase).
                await audit.record(
                    action="trainer_package.checkout_created", user=user, request=request,
                    resource_type="trainer_package_purchase", resource_id=purchase_id, metadata=audit_metadata,
                )
                return session_obj
            # Not stored by this request: hand back a URL only if the purchase holds this very Session,
            # never one for a purchase another request has removed (paying it would credit nothing).
            current = await db.trainer_package_purchases.find_one({"id": purchase_id}, {"_id": 0})
            if current and current.get("stripe_checkout_session_id") == session_obj.get("id"):
                return session_obj
            # The attempt was closed (terms changed, or removed) while this Session was being made:
            # it must not stay payable beside the newer one.
            try:
                client.v1.checkout.sessions.expire(session_obj.get("id"))
            except stripe.StripeError as exc:
                logger.warning("superseded trainer package checkout %s could not be expired: %s", session_obj.get("id"), exc)
            raise HTTPException(409, "This purchase could not be started. Try again.")
        raise HTTPException(409, "This purchase is already being started. Try again in a moment.") from last_error

    # =========================================================================
    # Webhook — anonymous, signature-verified. A separate Stripe webhook
    # endpoint/secret from subscriptions and provider payments alike.
    # =========================================================================

    async def _tell_trainer_of_purchase(purchase: Dict[str, Any], at: str) -> None:
        """Founder finding 27 Sep 2026: the trainer learns of the purchase at once, with a link
        that opens the schedule sheet for that rider. #1614: the notice is keyed on the purchase
        and written once, so a redelivery after a lost write sends it and never duplicates it."""
        if not purchase.get("trainer_user_id"):
            return
        purchase_id = purchase["id"]
        credits_total = purchase.get("lesson_credits_total") or 0
        rider = await db.riders.find_one({"id": purchase.get("rider_id")}, {"_id": 0, "full_name": 1}) or {}
        rider_name = rider.get("full_name") or "a rider"
        notice = {
            "id": f"trainer-package-purchased-{purchase_id}",
            "user_id": purchase["trainer_user_id"],
            "event_id": purchase_id,
            "event_type": "trainer_package.purchased",
            "category": "trainer_packages",
            "title": f"{rider_name} bought {purchase.get('package_name') or 'a package'}",
            "summary": (f"{rider_name} bought {purchase.get('package_name') or 'a package'} "
                        f"({credits_total} lesson credit{'s' if credits_total != 1 else ''}). Schedule the first lesson, or send your open times."),
            "link": f"/lessons?rider={purchase.get('rider_id')}",
            "link_label": "Schedule now",
            "task_id": None,
            "subject_horse_ids": [],
            "occurred_at": at,
            "read_at": None,
            "created_at": at,
        }
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.update_one(db, {"_id": notice["id"]}, {"$setOnInsert": notice}, upsert=True)

    async def _tell_buyer_of_return(purchase: Dict[str, Any], at: str) -> None:
        """Terms 3.4 and 3.6: the buyer is told the transfer was returned and the fee applies.
        Keyed on the purchase and written once, as the trainer's notice is (#1614)."""
        if not purchase.get("purchased_by_user_id"):
            return
        purchase_id = purchase["id"]
        notice = {
            "id": f"trainer-package-payment-returned-{purchase_id}",
            "user_id": purchase["purchased_by_user_id"],
            "event_id": purchase_id,
            "event_type": "trainer_package.payment_returned",
            "category": "trainer_packages",
            "title": f"Bank transfer returned for {purchase.get('package_name') or 'a package'}",
            "summary": (f"Your bank transfer for {purchase.get('package_name') or 'a package'} was returned unpaid. "
                        f"No lesson credits were issued and the purchase is cancelled. "
                        f"A ${RETURNED_PAYMENT_FEE_CENTS / 100:.2f} returned-payment fee applies."),
            "link": f"/billing/trainer-packages/{purchase_id}",
            "link_label": "View purchase",
            "task_id": None,
            "subject_horse_ids": [],
            "occurred_at": at,
            "read_at": None,
            "created_at": at,
        }
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.update_one(db, {"_id": notice["id"]}, {"$setOnInsert": notice}, upsert=True)

    async def _tell_buyer_not_verified(purchase: Dict[str, Any], at: str) -> None:
        """#1775 (the lead's words, 29 Nov): the bank account could not be verified, so nothing was taken and no fee
        applies. Keyed on the purchase and written once, as the return notice is."""
        if not purchase.get("purchased_by_user_id"):
            return
        purchase_id = purchase["id"]
        notice = {
            "id": f"trainer-package-bank-not-verified-{purchase_id}",
            "user_id": purchase["purchased_by_user_id"],
            "event_id": purchase_id,
            "event_type": "trainer_package.bank_verification_failed",
            "category": "trainer_packages",
            "title": f"Bank account not verified for {purchase.get('package_name') or 'a package'}",
            "summary": ("Your bank account could not be verified, so no payment was taken and no lesson credits were "
                        "issued. No fee applies. You can buy the package again with a card or another bank account."),
            "link": f"/billing/trainer-packages/{purchase_id}",
            "link_label": "View purchase",
            "task_id": None,
            "subject_horse_ids": [],
            "occurred_at": at,
            "read_at": None,
            "created_at": at,
        }
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.update_one(db, {"_id": notice["id"]}, {"$setOnInsert": notice}, upsert=True)

    async def _tell_buyer_of_failure(purchase: Dict[str, Any], at: str) -> None:
        if purchase.get("settlement_status") == SETTLEMENT_VERIFICATION_FAILED:
            await _tell_buyer_not_verified(purchase, at)
        else:
            await _tell_buyer_of_return(purchase, at)

    async def _failed_payment_settlement(purchase: Dict[str, Any], obj: Dict[str, Any]) -> str:
        """#1775: read the PaymentIntent the failure names (else the one the purchase recorded) and classify it. If it
        cannot be read, raise: the delivery fails and Stripe retries it, and nothing is recorded. Never the fee by
        default."""
        intent_id = obj.get("payment_intent") or purchase.get("stripe_payment_intent_id")
        if not intent_id:
            raise RuntimeError(f"failed_payment_intent_unknown {purchase.get('id')}")
        intent = stripe_client(os.environ.get("STRIPE_API_KEY")).v1.payment_intents.retrieve(intent_id)
        return failed_bank_payment_settlement(intent if isinstance(intent, dict) else intent.to_dict())

    async def _activate_purchase(purchase_id: str, obj: Dict[str, Any], *, settled: bool = False, reread: bool = False):
        """Credits issued: on card at checkout.session.completed (paid), on bank
        transfer at checkout.session.async_payment_succeeded (clause 3.5).

        FF-33-R005: only for the purchase's own payment (checkout_evidence_mismatch),
        and only while the purchase is still pending. A repeat of that payment after it
        was applied changes nothing and is ok; a success after the purchase failed
        changes nothing and is failed, for an operator. The write is conditional on
        pending, so of two deliveries one issues the credits; the other reads the
        purchase again and answers from what it now is. The trainer's notice is
        written once, and a repeat writes it if an earlier delivery failed before it."""
        purchase = await db.trainer_package_purchases.find_one({"id": purchase_id}, {"_id": 0})
        if not purchase:
            return ledger.STATUS_FAILED, f"purchase_missing {purchase_id}", purchase_id
        reason = checkout_evidence_mismatch(purchase, obj)
        if reason:
            return ledger.STATUS_FAILED, f"{reason} {purchase_id}", purchase_id
        if purchase.get("status") == "failed":
            return ledger.STATUS_FAILED, f"activation_after_failed {purchase_id}", purchase_id
        if purchase.get("status") != "pending":
            # Its credits were issued by this Session (active, used up or refunded since): nothing
            # is issued again. The notice is written if an earlier delivery failed before it.
            await _tell_trainer_of_purchase(purchase, purchase.get("activated_at") or _iso(_now()))
            return ledger.STATUS_OK, f"purchase_already_activated {purchase_id}", purchase_id
        credits_total = purchase.get("lesson_credits_total") or 0
        ts = _iso(_now())
        update = {
            "status": "active",
            "lesson_credits_remaining": credits_total,
            "activated_at": ts,
            "stripe_payment_intent_id": obj.get("payment_intent") or purchase.get("stripe_payment_intent_id"),
        }
        if package_terms.expiring(purchase):
            # FF-14-R006: credits expire a set time after they are issued, which happens once
            # (#1614: only a pending purchase is activated). Read from the purchase's terms, not the
            # switch: a purchase made while expiry was on keeps its date even if it is paid after.
            try:
                update["credit_expires_at"] = package_terms.expires_at(purchase["credit_expiry"], ts)
            except ValueError:
                # The credits are still issued; with no readable expiry they cover no
                # lesson (package_terms.usable_for fails closed) until the terms are fixed.
                update["credit_expiry_unreadable"] = True
                logger.warning("trainer package purchase %s: expiry terms unreadable", purchase_id)
        if purchase.get("payment_rail") == RAIL_BANK_TRANSFER or settled:
            update["settlement_status"] = "settled"
            update["settled_at"] = ts
        # The saved Session and the amount are written once on a purchase, so what was compared above
        # still holds here; the status is what another delivery can change.
        issued = await db.trainer_package_purchases.update_one(
            {"id": purchase_id, "status": "pending"}, {"$set": update})
        if not getattr(issued, "matched_count", 0):
            # Another delivery (or the operator resync) wrote first: nothing is issued twice. Answer
            # from what the purchase now is; a second miss cannot happen (nothing returns a purchase
            # to pending) and is left failed for an operator.
            if reread:
                return ledger.STATUS_FAILED, f"purchase_changed_during_activation {purchase_id}", purchase_id
            return await _activate_purchase(purchase_id, obj, settled=settled, reread=True)
        await _tell_trainer_of_purchase(purchase, ts)
        return ledger.STATUS_OK, f"purchase_activated {purchase_id}", purchase_id

    async def _authorise_purchase(purchase_id: str, obj: Dict[str, Any], *, reread: bool = False):
        """Terms clause 3.5: on bank transfer checkout.session.completed arrives
        unpaid, at authorisation, while the transfer is still processing. Credits
        wait for checkout.session.async_payment_succeeded. FF-33-R005: only the
        purchase's own Session authorises it, only while it is pending, and the
        first authorisation's time is kept."""
        purchase = await db.trainer_package_purchases.find_one({"id": purchase_id}, {"_id": 0})
        if not purchase:
            return ledger.STATUS_FAILED, f"purchase_missing {purchase_id}", purchase_id
        reason = checkout_evidence_mismatch(purchase, obj)
        if reason:
            return ledger.STATUS_FAILED, f"{reason} {purchase_id}", purchase_id
        if purchase.get("settlement_status") != "processing":
            # The write lands only on the purchase as it was read: still pending, and not yet
            # authorised. Of two overlapping authorisations the first write stands.
            waiting = await db.trainer_package_purchases.update_one(
                {"id": purchase_id, "status": "pending", "settlement_status": purchase.get("settlement_status")},
                {"$set": {
                    "settlement_status": "processing",
                    "authorized_at": _iso(_now()),
                    "stripe_payment_intent_id": obj.get("payment_intent"),
                }},
            )
            if not getattr(waiting, "matched_count", 0):
                # Changed since it was read. Read it once more: another authorisation got there first
                # (answered below as awaiting settlement, the first one's values kept), or the purchase
                # is no longer pending: an older event after the transfer settled or was returned, whose
                # write misses again. Its outcome stands; nothing is set back.
                if reread:
                    return ledger.STATUS_IGNORED, f"authorisation_after_outcome {purchase_id}", purchase_id
                return await _authorise_purchase(purchase_id, obj, reread=True)
        return ledger.STATUS_OK, f"purchase_awaiting_settlement {purchase_id}", purchase_id

    async def _fail_purchase(purchase_id: str, obj: Dict[str, Any], *, settlement: Optional[str] = None,
                             reread: bool = False):
        """Terms clause 3.4 and 3.6: a returned bank transfer cancels the
        purchase, issues no credits, and records the returned-payment fee as
        due (collection is a later directive). The buyer is told. FF-33-R005:
        only for the purchase's own Session and only while it is pending, so
        the fee is recorded and the buyer told once. #1775: a bank account that
        failed microdeposit verification cancels it too, with settlement
        verification_failed and no fee. `settlement` is the caller's reading of
        the PaymentIntent; without it, the PaymentIntent is read here."""
        purchase = await db.trainer_package_purchases.find_one({"id": purchase_id}, {"_id": 0})
        if not purchase:
            return ledger.STATUS_FAILED, f"purchase_missing {purchase_id}", purchase_id
        reason = checkout_evidence_mismatch(purchase, obj)
        if reason:
            return ledger.STATUS_FAILED, f"{reason} {purchase_id}", purchase_id
        if purchase.get("status") == "failed":
            # Already cancelled by this Session: no second fee. The buyer's notice is written if an
            # earlier delivery failed before it.
            await _tell_buyer_of_failure(purchase, purchase.get("failed_at") or _iso(_now()))
            return ledger.STATUS_OK, f"purchase_already_failed {purchase_id}", purchase_id
        if purchase.get("status") != "pending":
            # Credits already issued on a settled payment (active, used up, or since voided); a late
            # failure is a dispute-shaped event for an operator, not an automatic void.
            return ledger.STATUS_FAILED, f"failure_after_activation {purchase_id}", purchase_id
        if settlement is None:
            settlement = await _failed_payment_settlement(purchase, obj)
        ts = _iso(_now())
        fields = {
            "status": "failed",
            "settlement_status": settlement,
            "failed_at": ts,
            "lesson_credits_remaining": 0,
            "stripe_payment_intent_id": obj.get("payment_intent") or purchase.get("stripe_payment_intent_id"),
        }
        if settlement == SETTLEMENT_RETURNED:
            fields.update(returned_payment_fee_due_cents=RETURNED_PAYMENT_FEE_CENTS, returned_payment_fee_status="uncollected")
        cancelled = await db.trainer_package_purchases.update_one({"id": purchase_id, "status": "pending"}, {"$set": fields})
        if not getattr(cancelled, "matched_count", 0):
            # Another delivery wrote first: answer from what the purchase now is (as activation does).
            if reread:
                return ledger.STATUS_FAILED, f"purchase_changed_during_failure {purchase_id}", purchase_id
            return await _fail_purchase(purchase_id, obj, settlement=settlement, reread=True)
        await _tell_buyer_of_failure({**purchase, "settlement_status": settlement}, ts)
        if settlement == SETTLEMENT_VERIFICATION_FAILED:
            return ledger.STATUS_OK, f"purchase_verification_failed {purchase_id}", purchase_id
        return ledger.STATUS_OK, f"purchase_failed {purchase_id}", purchase_id

    @router.post("/admin/billing/trainer-package-purchases/{purchase_id}/resync")
    async def resync_purchase_from_stripe(purchase_id: str, request: Request, user=Depends(get_current_user)):
        """Operator repair (Directive 26 F-26-5, 28 Sep 2026): a settlement
        event that was never delivered, because the endpoint was not
        subscribed when it fired, cannot be resent from Stripe, and Stripe's
        own retries stop after three days. This reads the purchase's Checkout
        Session and PaymentIntent from Stripe and applies the state the
        webhooks would have applied: activated on a paid session, failed with the
        returned-payment fee only for a transfer Stripe shows was returned (a
        completed Checkout whose PaymentIntent then failed), otherwise reported
        unchanged (#1655). Platform billing roles only
        (the founder alone with IDENTITY_FEATURES=platform_role_matrix on);
        audited; a real Stripe read, never a webhook replay."""
        billing_access.require_not_minor(user)
        # FF-42-R001 H3: the platform billing set while IDENTITY_FEATURES=platform_role_matrix is off; the founder
        # alone while it is on. The refusal names the roles actually checked.
        roles = platform_authority.roles("POST /api/admin/billing/trainer-package-purchases/{purchase_id}/resync",
                                         ("super_admin", "platform_admin", "billing_admin"))
        if not has_platform_role(user, *roles):
            raise HTTPException(403, f"Platform billing authority required ({', '.join(roles)}).")
        mark_platform_gated()  # role passed: this request's unnamed audit rows, refusals too, go to the platform
        privileged_session.enforce(user)  # P01-D (D-03)
        privileged_session.touch_activity(user)
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): financial repair, step-up
        purchase = await db.trainer_package_purchases.find_one({"id": purchase_id}, {"_id": 0})
        if not purchase:
            raise HTTPException(404, "Purchase not found")
        if purchase.get("status") not in ("pending", "failed"):
            raise HTTPException(409, f"A {purchase.get('status')} purchase is not resynced; it already reflects a payment outcome.")
        session_id = purchase.get("stripe_checkout_session_id")
        if not session_id:
            raise HTTPException(409, "This purchase has no Checkout Session to read from Stripe.")

        client = stripe_client(os.environ.get("STRIPE_API_KEY"))
        session = client.v1.checkout.sessions.retrieve(session_id)
        session_obj = session if isinstance(session, dict) else session.to_dict()
        payment_status = session_obj.get("payment_status")
        intent_id = session_obj.get("payment_intent") or purchase.get("stripe_payment_intent_id")
        intent_status = None
        intent_failure = None
        if intent_id:
            intent = client.v1.payment_intents.retrieve(intent_id)
            intent_obj = intent if isinstance(intent, dict) else intent.to_dict()
            intent_status = intent_obj.get("status")
            intent_failure = intent_obj.get("last_payment_error")
        session_status = session_obj.get("status")

        synthetic = {"id": session_obj.get("id"), "object": "checkout.session", "payment_intent": intent_id,
                     "payment_status": payment_status, "metadata": session_obj.get("metadata") or {},
                     # FF-33-R005: the same evidence a webhook carries, read from Stripe just now.
                     "amount_total": session_obj.get("amount_total"), "currency": session_obj.get("currency")}
        if payment_status == "paid" or intent_status == "succeeded":
            if purchase.get("status") == "failed":
                raise HTTPException(409, "Stripe reports this payment succeeded but the purchase is recorded failed; review before changing it.")
            outcome, summary, resource_id = await _activate_purchase(purchase_id, synthetic, settled=purchase.get("payment_rail") == RAIL_BANK_TRANSFER)
            applied = "activated" if outcome == ledger.STATUS_OK else "refused"
        # #1655 (the lead, 29 Nov): a failure only when Stripe shows one. The buyer completed the Checkout (so the
        # transfer was authorised) and the PaymentIntent's own payment then failed: requires_payment_method with its
        # last_payment_error, what checkout.session.async_payment_failed reports. A Checkout never authorised,
        # abandoned or expired, or authorised and then cancelled, is answered unchanged, with no fee and no notice.
        # #1775: what the failure was (a return, with the fee, or a failed microdeposit verification, without) is
        # decided by the same classifier the webhook uses.
        elif (session_status == "complete" and intent_status == "requires_payment_method" and intent_failure
              and purchase.get("status") == "pending" and purchase.get("settlement_status") in ("processing", "awaiting_authorization")):
            outcome, summary, resource_id = await _fail_purchase(
                purchase_id, synthetic, settlement=failed_bank_payment_settlement({"last_payment_error": intent_failure}))
            applied = "failed" if outcome == ledger.STATUS_OK else "refused"
        else:
            outcome, summary, resource_id, applied = ledger.STATUS_IGNORED, f"resync_unchanged {purchase_id}", purchase_id, "unchanged"

        # The resync is recorded in the same ledger as the webhooks, under its
        # own synthetic event id, so the row shows what was applied and by whom.
        resync_event = {"id": f"resync_{purchase_id}_{uuid.uuid4().hex[:8]}", "type": "operator.resync",
                        "livemode": bool(session_obj.get("livemode", False)), "data": {"object": synthetic}}
        await ledger.claim(db, "trainer_package_billing_events", resync_event)
        await ledger.finalize(db, "trainer_package_billing_events", resync_event, outcome,
                              summary=f"{summary} (operator resync by {user.get('email') or user.get('id')})", resource_id=resource_id)
        await audit.record(
            action="admin.billing.trainer_package_purchase.resync", user=user, request=request,
            resource_type="trainer_package_purchase", resource_id=purchase_id,
            metadata={"applied": applied, "session_status": session_status, "session_payment_status": payment_status,
                      "intent_status": intent_status,
                      "ledger_event_id": resync_event["id"]},
            _db=db,
        )
        row = await db.trainer_package_purchases.find_one({"id": purchase_id}, {"_id": 0})
        return {"applied": applied, "session_status": session_status, "session_payment_status": payment_status,
                "intent_status": intent_status,
                # Refused: nothing was changed; the reason says why (Stripe's Session is not this
                # purchase's own payment, or the purchase is recorded failed).
                **({"reason": summary} if applied == "refused" else {}),
                "purchase": package_terms.shown_purchase(_safe_row(row or {}))}

    @router.post("/webhook/stripe-trainer-packages")
    async def trainer_packages_webhook(request: Request):
        payload = await request.body()
        sig = request.headers.get("Stripe-Signature")
        secret = os.environ.get("STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET")
        # Stripe delivers account.updated for Express connected accounts only to an
        # endpoint registered to listen on connected accounts, which has its own
        # signing secret; checkout.session.completed for the destination charge
        # arrives on the platform endpoint. Both post here (cutover plan 4.2).
        connect_secret = os.environ.get("STRIPE_TRAINER_PACKAGE_CONNECT_WEBHOOK_SECRET")
        api_key = os.environ.get("STRIPE_API_KEY")
        if not api_key and _is_production():
            raise HTTPException(500, "STRIPE_API_KEY is required in production.")

        if secret or connect_secret:
            if not secret and _is_production():
                raise HTTPException(500, "STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET is required in production.")
            try:
                ev_obj = construct_webhook_event_any(
                    payload=payload, sig_header=sig, secrets=(secret, connect_secret), api_key=api_key)
                event = ev_obj if isinstance(ev_obj, dict) else (
                    ev_obj.to_dict() if hasattr(ev_obj, "to_dict") else dict(ev_obj))
            except Exception as ex:
                logger.warning("stripe-trainer-packages webhook signature invalid: %s", ex)
                raise HTTPException(400, "Invalid webhook signature.")
        else:
            if _is_production():
                raise HTTPException(500, "STRIPE_TRAINER_PACKAGE_WEBHOOK_SECRET is required in production.")
            try:
                import json
                event = json.loads(payload or b"{}")
            except Exception as ex:
                logger.warning("stripe-trainer-packages webhook parse failed (dev): %s", ex)
                raise HTTPException(400, "Invalid webhook payload.")

        event_type = event.get("type") or ""
        if (((event.get("data") or {}).get("object") or {}).get("metadata") or {}).get("trainer_agreement_invoice_id"):
            from core.trainer_invoice_payments import handle_event
            return await handle_event(db, event)
        claim = await ledger.claim(db, "trainer_package_billing_events", event)
        if claim == ledger.CLAIM_DUPLICATE:
            return {"ok": True, "duplicate": True}

        obj = (event.get("data") or {}).get("object") or {}
        outcome, summary, resource_id = ledger.STATUS_IGNORED, f"ignored {event_type}", None
        try:
            if event_type == "checkout.session.completed":
                purchase_id = (obj.get("metadata") or {}).get("trainer_package_purchase_id")
                if not purchase_id:
                    summary = "checkout_without_purchase_metadata"
                elif obj.get("payment_status") == "unpaid":
                    outcome, summary, resource_id = await _authorise_purchase(purchase_id, obj)
                elif obj.get("payment_status") == "paid":
                    outcome, summary, resource_id = await _activate_purchase(purchase_id, obj)
                else:
                    # Stripe sends paid or unpaid here (a package is never free); anything else issues nothing.
                    outcome, summary, resource_id = (
                        ledger.STATUS_FAILED, f"payment_status_unreadable {purchase_id}", purchase_id)

            elif event_type == "checkout.session.async_payment_succeeded":
                purchase_id = (obj.get("metadata") or {}).get("trainer_package_purchase_id")
                if purchase_id:
                    outcome, summary, resource_id = await _activate_purchase(purchase_id, obj, settled=True)
                else:
                    summary = "checkout_without_purchase_metadata"

            elif event_type == "checkout.session.async_payment_failed":
                purchase_id = (obj.get("metadata") or {}).get("trainer_package_purchase_id")
                if purchase_id:
                    outcome, summary, resource_id = await _fail_purchase(purchase_id, obj)
                else:
                    summary = "checkout_without_purchase_metadata"

            elif event_type == "account.updated":
                # KYC-1: writes the seven-state payout_eligibility object plus the
                # legacy four-value status, and handles step-up notification.
                if obj.get("id"):
                    elig = await kyc.apply_account_update(db, obj, request=request)
                    summary = f"account_{'ignored' if elig is None else 'synced'} {obj['id']}"  # ignored: no row is its owner
                    outcome, resource_id = ledger.STATUS_OK, obj["id"]

            elif payouts.is_payout_event(event_type):
                # F-27-7: a trainer's payouts are recorded like a provider's, so the
                # trainer's panel and the admin KYC tab can show where the money went.
                await payouts.record_payout_event(db, event, request=request)
                outcome, summary, resource_id = ledger.STATUS_OK, f"payout_recorded {obj.get('id')}", obj.get("id")

            if event_type in ("checkout.session.completed", "checkout.session.async_payment_succeeded",
                              "checkout.session.async_payment_failed", "checkout.session.expired"):
                # FF-01-R010: a paid, authorised, failed or expired checkout is never reused. Only
                # after the event above was applied: if that raised, the attempt stays open and
                # the next click still refuses, rather than starting fresh beside a payment.
                # FF-33-R005: only by the purchase's own Session, and not by an event that was refused:
                # closed, the attempt would let a second purchase start beside a payment nobody has
                # reconciled (the next click then asks Stripe and refuses while that Session is complete).
                closing_id = (obj.get("metadata") or {}).get("trainer_package_purchase_id")
                if closing_id and obj.get("id") and outcome != ledger.STATUS_FAILED:
                    await db.trainer_package_purchases.update_one(
                        {"id": closing_id, "stripe_checkout_session_id": obj["id"]},
                        {"$set": {"open_attempt_key": None}})
        except Exception as ex:
            logger.exception("stripe-trainer-packages webhook handler failed event=%s type=%s", event.get("id"), event_type)
            await ledger.finalize(db, "trainer_package_billing_events", event, ledger.STATUS_FAILED,
                                  summary=f"handler_exception {event_type}", error_class=type(ex).__name__)
            raise HTTPException(500, "Webhook handler failed; retry expected.")

        await ledger.finalize(db, "trainer_package_billing_events", event, outcome, summary=summary, resource_id=resource_id)
        return {"ok": True}

    from core.finance_editor_commands import register as register_finance_editors
    register_finance_editors(router, db, get_current_user, "packages")

    return router
