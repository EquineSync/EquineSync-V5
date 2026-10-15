"""Read-only personal dashboard projection; no view, send or payment effects.

QR-003 / BIL-R035, R062, R068. This deliberately uses the current payer
authority, not the staff invoice list. Designated non-owner payer capability
must be implemented separately before it is enabled here.
"""
from datetime import date
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, HTTPException

from core import billing_access, platform_service_fee as psf
from core.tenancy import barn_filter, find_barn_doc, resolve_barn_id


def _cents(value):
    try:
        amount = Decimal(str(value)) * 100
        if not amount.is_finite() or amount < 0 or amount != amount.to_integral_value():
            raise ValueError
        return int(amount)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Balance requires reconciliation") from None


def summarize_invoices(rows, *, barn_id, as_of):
    """Aggregate the entire authorized projection, never a paginated page.

    Quote each eligible whole USD invoice independently (including minimum
    fees). Credits and partial/pending legacy adjustments require the owning
    ledger projection; do not guess their allocation or call them zero due.
    """
    groups = {}
    review_needed = False
    visible_count = 0
    for row in rows:
        status = row.get("status")
        if status == "draft":
            continue
        visible_count += 1
        if status in {"paid", "void", "refunded", "partially_refunded"}:
            continue
        if status not in {"open", "overdue"} or str(row.get("currency", "USD")).upper() != "USD":
            review_needed = True
            continue
        # A partial/pending payment cannot be safely priced as a new whole
        # invoice. The current checkout contract does not allocate credits.
        if "amount_remaining" in row or any(row.get(key) for key in ("paid_amount", "amount_paid", "payment_pending", "credit_applied", "returned_payment_fee_due_cents")) or row.get("settlement_status") in {"processing", "awaiting_authorization", "returned"}:
            review_needed = True
            continue
        try:
            cents = _cents(row.get("total"))
            raw_day = row.get("due_date")
            due = date.fromisoformat(raw_day)
            if due.isoformat() != raw_day:
                raise ValueError
        except (ValueError, TypeError):
            review_needed = True
            continue
        if not cents:
            continue
        issuer = row.get("created_by_user_id") if row.get("created_by_role") == "trainer" else None
        group = groups.setdefault(("trainer", issuer) if issuer else ("facility", barn_id), {
            "issuer_id": issuer, "issuer_kind": "trainer" if issuer else "facility",
            "currency": "USD", "invoice_count": 0, "amount_due_cents": 0,
            "service_amount_cents": 0, "platform_fee_cents": 0,
            "overdue_cents": 0, "next_due_date": None,
        })
        quote = psf.pricing(psf.SURFACE_BARN_INVOICES, cents)
        group["invoice_count"] += 1
        group["service_amount_cents"] += cents
        group["platform_fee_cents"] += quote["platform_service_fee_cents"]
        group["amount_due_cents"] += quote["buyer_price_cents"]
        if status == "overdue" or due < as_of:
            group["overdue_cents"] += quote["buyer_price_cents"]
        if group["next_due_date"] is None or raw_day < group["next_due_date"]:
            group["next_due_date"] = raw_day
    return {
        "barn_id": barn_id, "as_of_date": as_of.isoformat(),
        "status": "review_required" if review_needed else "ready",
        "has_invoices": visible_count > 0,
        # Withhold an incomplete aggregate rather than imply a partial sum
        # is the full balance. The Billing link remains available.
        "groups": [] if review_needed else list(groups.values()),
        "pricing_version": psf.PRICING_VERSION,
    }


def build_router(*, db, get_current_user):
    router = APIRouter()

    @router.get("/billing/my-summary")
    async def my_summary(as_of_date: date = None, user=Depends(get_current_user)):
        if billing_access.billing_access(user) != "payer":
            raise HTTPException(403, billing_access.REFUSAL)
        # The display day affects only this read projection, never an invoice
        # state or payment eligibility. The web sends its local calendar day.
        day = as_of_date or date.today()
        rows = await db.invoices.find(barn_filter(user, {"owner_id": user["id"]}), {
            "_id": 0, "status": 1, "currency": 1, "total": 1, "due_date": 1,
            "created_by_user_id": 1, "created_by_role": 1,
            "paid_amount": 1, "amount_paid": 1, "payment_pending": 1,
            "credit_applied": 1, "amount_remaining": 1,
            "settlement_status": 1, "returned_payment_fee_due_cents": 1,
        }).to_list(length=None)
        result = summarize_invoices(rows, barn_id=resolve_barn_id(user), as_of=day)
        barn = await find_barn_doc(db, result["barn_id"], {"_id": 0, "name": 1}) or {}
        result["facility_name"] = barn.get("name") or "Current facility"
        for group in result["groups"]:
            issuer = await db.users.find_one(barn_filter(user, {"id": group["issuer_id"]}),
                                           {"_id": 0, "full_name": 1}) if group["issuer_id"] else None
            group["issuer_name"] = (issuer or {}).get("full_name") or ("Training program" if group["issuer_id"] else result["facility_name"])
        return result

    return router
