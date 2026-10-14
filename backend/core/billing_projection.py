"""Read-only invoice financial truth shared by list, summary and collection.

BIL-R035/036/039/062/068. The issued total is never rewritten. Existing
whole-invoice status is a bookkeeping fact, not proof of bank settlement.
Legacy partial balances, account credit notes and returned fees have no
allocation/collection contract in this runtime: expose an explicit hold,
never infer a residual or price the original total again. No provider calls.
"""
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation

from core import platform_service_fee as psf
from core.invoice_financial_commands import BUSY

VERSION = "invoice-financial-projection-v1"
MAX_CENTS = 9007199254740991


def cents(value, *, signed=False):
    """Reject rounded, non-finite, boolean and unsafe money representations."""
    try:
        if isinstance(value, bool):
            raise ValueError
        amount = Decimal(str(value)) * 100
        if not amount.is_finite() or amount != amount.to_integral_value() or abs(amount) > MAX_CENTS:
            raise ValueError
        if not signed and amount < 0:
            raise ValueError
        return int(amount)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("The invoice amount needs issuer reconciliation.") from None


def _integer_cents(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_CENTS:
        raise ValueError("The payment amount needs issuer reconciliation.")
    return value


def project_invoice(row, *, linked_credit=False, duplicate=False):
    """Project an already-authorized row. This function never grants access."""
    currency = row.get("currency", "USD")
    currency = currency.upper() if isinstance(currency, str) else None
    trainer = row.get("created_by_role") == "trainer"
    result = {
        "version": VERSION, "invoice_id": row.get("id"),
        "issuer_kind": "trainer" if trainer else "facility",
        "issuer_id": row.get("created_by_user_id") if trainer else row.get("barn_id", "primary"),
        "currency": currency, "issued_amount_cents": None,
        "remaining_service_amount_cents": None, "quote": None,
        "state": "review_required", "collectable": False, "collection_hold": None,
        "payment_basis": "invoice_record", "settlement_status": row.get("settlement_status"),
        "recorded_refund_cents": None, "confirmed_refund_cents": None,
        "returned_payment_fee_due_cents": None,
    }

    def hold(reason, state="review_required"):
        result.update(state=state, collection_hold=reason)
        return result

    if duplicate:
        return hold("Duplicate invoice identity needs issuer reconciliation.")
    if trainer and not result["issuer_id"]:
        return hold("The invoice's training program needs issuer reconciliation.")
    if currency != "USD":
        return hold("This invoice currency is not supported for an authoritative payment quote.")
    try:
        result["issued_amount_cents"] = cents(row.get("total"), signed=row.get("status") == "credit")
    except ValueError as exc:
        return hold(str(exc))
    amount = result["issued_amount_cents"]
    status = row.get("status")
    if status == "draft":
        result["state"] = "draft"
        return result
    if status == "credit" or linked_credit:
        return hold("An account credit needs issuer allocation before another payment.")
    if any(k in row for k in ("amount_remaining", "paid_amount", "amount_paid", "credit_applied", "allocations", "payment_allocations")):
        return hold("Partial payment or credit allocation needs an authoritative remaining balance.")
    if row.get("financial_command"):
        return hold(BUSY, "pending_confirmation")
    if row.get("settlement_status") in {"processing", "awaiting_authorization"} or row.get("payment_pending"):
        return hold("Payment confirmation is pending; do not pay again.", "pending_settlement")
    if row.get("settlement_status") == "returned" or row.get("returned_payment_fee_due_cents"):
        try:
            if "returned_payment_fee_due_cents" in row:
                result["returned_payment_fee_due_cents"] = _integer_cents(row["returned_payment_fee_due_cents"])
        except ValueError as exc:
            return hold(str(exc))
        return hold("The returned payment and any fee need issuer reconciliation before another payment.", "returned_payment")
    if row.get("settlement_status") not in {None, "settled"}:
        return hold("The payment settlement state needs issuer reconciliation.")
    # A created Checkout session is not payment proof. Card authorizations
    # also need a terminal result before another attempt is offered.
    if status in {"open", "overdue"} and (row.get("stripe_checkout_session_id") or row.get("stripe_payment_intent_id")):
        return hold("A payment attempt needs confirmation before another payment.", "pending_confirmation")
    try:
        recorded_refund = cents(row.get("refunded_amount") or 0)
        refund_limit = _integer_cents(row["amount_charged_cents"]) if row.get("paid_via") == "stripe_connect" and row.get("amount_charged_cents") is not None else amount
        if recorded_refund > refund_limit:
            raise ValueError("Refund records exceed the issued amount and need issuer reconciliation.")
        result["recorded_refund_cents"] = recorded_refund
        refunds = row.get("refunds") or []
        if not isinstance(refunds, list):
            raise ValueError("Refund records need issuer reconciliation.")
        seen, confirmed = set(), 0
        for refund in refunds:
            if not isinstance(refund, dict) or not refund.get("id") or refund["id"] in seen:
                raise ValueError("Duplicate or incomplete refund evidence needs issuer reconciliation.")
            seen.add(refund["id"])
            if str(refund.get("currency", "")).upper() != currency:
                raise ValueError("Refund currency needs issuer reconciliation.")
            if refund.get("status") != "succeeded":
                return hold("Refund confirmation is pending or unsuccessful; the issuer must reconcile it.", "refund_review")
            confirmed += cents(refund.get("amount"))
        if refunds and confirmed != recorded_refund:
            raise ValueError("Refund evidence and the recorded refund total disagree.")
        result["confirmed_refund_cents"] = confirmed if refunds else None
    except ValueError as exc:
        return hold(str(exc))
    if status in {"paid", "void", "refunded", "partially_refunded"}:
        result.update(state="history", remaining_service_amount_cents=0,
                      payment_basis="processor_record" if row.get("paid_via") == "stripe_connect" else "bookkeeping_record")
        return result
    if status not in {"open", "overdue"}:
        return hold("The invoice status needs issuer reconciliation.")
    if recorded_refund:
        return hold("An open invoice with a recorded refund needs issuer reconciliation.")
    try:
        due = date.fromisoformat(row.get("due_date"))
        if due.isoformat() != row["due_date"]:
            raise ValueError
    except (ValueError, TypeError):
        return hold("The invoice due date needs correction by its issuer.")
    quote = psf.pricing(psf.SURFACE_BARN_INVOICES, amount) if amount else None
    if quote:
        try:
            for key, value in quote.items():
                if key.endswith("_cents"):
                    _integer_cents(value)
        except ValueError:
            return hold("The payment quote exceeds the supported exact amount and needs issuer reconciliation.")
    result.update(state="payable" if amount else "zero_balance", remaining_service_amount_cents=amount,
                  collectable=bool(amount), quote=quote)
    return result


def project_rows(rows, *, linked_credit_ids=()):
    """Stable IDs must not count twice. Missing historical IDs stay isolated."""
    counts = Counter((r.get("barn_id", "primary"), r["id"]) for r in rows if r.get("id"))
    return [{**row, "financial_projection": project_invoice(
        row, linked_credit=(row.get("barn_id", "primary"), row.get("id")) in linked_credit_ids,
        duplicate=bool(row.get("id") and counts[(row.get("barn_id", "primary"), row["id"])] > 1),
    )} for row in rows]


async def enrich_invoices(db, rows):
    """Load only linked credit evidence for already-scoped invoices.

    Do not return credit parties/amounts; a linked adjustment that no longer
    has payer disclosure authority can still make collection unsafe.
    """
    groups = {}
    linked = set()
    for row in rows:
        if row.get("id"):
            groups.setdefault(row.get("barn_id", "primary"), set()).add(row["id"])
    for barn_id, ids in groups.items():
        credits = await db.invoices.find({"barn_id": barn_id, "credit_for_invoice_id": {"$in": sorted(ids)}, "status": "credit"},
                                         {"_id": 0, "credit_for_invoice_id": 1}).to_list(length=None)
        linked.update((barn_id, credit["credit_for_invoice_id"]) for credit in credits)
    return project_rows(rows, linked_credit_ids=linked)
