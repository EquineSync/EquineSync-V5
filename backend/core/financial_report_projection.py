"""Existing finance reports share current invoice truth, never raw evidence.

This does not grant reporting or payment authority. Callers retain their own
report/source capability checks. Financial sources additionally apply FD41.
"""
from fastapi import HTTPException

from core import billing_access, invoice_service_periods
from core.billing_projection import enrich_invoices, project_provider_invoice
from core.permissions import can, require_permission
from core.trainer_billing_authority import program_bound


def financial_read_allowed(user):
    barn_id = (user or {}).get("barn_id")
    return (isinstance(barn_id, str) and bool(barn_id.strip())
            and not billing_access.is_minor_account(user) and can(user, "financial:read"))


def require_financial_read(user):
    billing_access.require_not_minor(user)
    require_permission(user, "financial:read")
    _current_barn(user)


def _current_barn(user):
    barn_id = (user or {}).get("barn_id")
    if not isinstance(barn_id, str) or not barn_id.strip():
        raise HTTPException(403, "An active facility is required")
    return barn_id


INVOICE_FIELDS = (
    "id", "barn_id", "invoice_number", "owner_id", "owner_name", "horse_id",
    "horse_name", "rider_id", "rider_name", "status", "issue_date", "due_date",
    "service_from", "service_through", "created_at", "paid_at", "aging_projection",
)
PROVIDER_FIELDS = INVOICE_FIELDS + ("provider_user_id", "provider_name", "billed_by")
PROJECTION_FIELDS = (
    "currency", "issuer_kind", "issuer_id", "recorded_payment_cents",
    "recorded_credit_cents", "recorded_discount_cents", "recorded_refund_cents", "recorded_return_cents",
    "returned_payment_fee_due_cents", "collection_hold", "payment_basis", "disputed_amount_cents",
)
# Read by the financial dashboard's totals (routes/backlog, founder 11 Nov), not report columns: exports drop them.
DISPUTE_TIMING_FIELDS = ("in_dispute", "dispute_before_due")


def _public_row(row, projection, fields):
    result = {key: row[key] for key in fields if key in row}
    result.update({key: projection.get(key) for key in PROJECTION_FIELDS})
    result["issued_service_amount_cents"] = projection.get("issued_amount_cents")
    result["remaining_service_amount_cents"] = (
        None if projection.get("collection_hold") else projection.get("remaining_service_amount_cents")
    )
    result["projection_state"] = projection.get("state")
    return result


async def invoice_report_rows(db, user, rows):
    """Project only already-permitted facility records with current evidence.

    A host facility report does not grant access to a trainer program. Original
    issued amount and remaining balance are distinct; holds remain explicit.
    Nested allocation evidence, private notes, command proofs and historical
    mapping snapshots are deliberately not part of a downloadable report.
    """
    require_financial_read(user)
    barn_id = _current_barn(user)
    scoped = [row for row in rows if row.get("barn_id") == barn_id and not program_bound(row)]
    projected = await enrich_invoices(db, scoped)
    return [{**_public_row(row, row["financial_projection"], INVOICE_FIELDS + ("period_key",)),
             **{key: row["financial_projection"].get(key) for key in DISPUTE_TIMING_FIELDS},
             "service_periods": invoice_service_periods.public_periods(row)} for row in projected]


def provider_invoice_report_rows(user, rows):
    require_financial_read(user)
    barn_id = _current_barn(user)
    return [_public_row(row, project_provider_invoice(row), PROVIDER_FIELDS)
            for row in rows if row.get("barn_id") == barn_id]
