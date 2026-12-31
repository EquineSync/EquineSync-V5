"""routes/backlog.py — additive feature-backlog foundations.

The goal of this module is not to finish every advanced workflow in one pass.
It creates stable, audit-friendly collections, RBAC gates, module metadata,
CRUD shells, and integration readiness contracts so UI and deeper services can grow
without disturbing existing Emergent-built routes.
"""
from __future__ import annotations

import math
import re
import json
from html import escape
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Set

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from core import automation_visibility as automation_access
from core import minor_communication as minor_comms
from core import leasee_grants as fd08
from core.permissions import ADMIN_ROLES, STAFF_ROLES, STAFF_ASSIGNMENT_TARGET_ROLES, can, require_capability, require_permission
from core import launch_migrations
from pymongo.errors import DuplicateKeyError
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from core import health_module_fence as health_fence
from core import module_reach
from core import care_record_receipts
from core import barn_scope, billing_access, facility_locations, invoice_aging, payroll_rules, tack_loans, turnout_plans
from core.training_projection import owner_plan_summary, owner_ride_summary, owner_show_summary, owner_training_summary
from storage import build_key, get_provider, validate_upload


DEFAULT_BARN_ID = "primary"


_FINANCIAL_MODULES = frozenset({"payments", "recurring-billing", "expenses"})
_REPORT_LIMIT = 1000
_REPORT_MAX_CENTS = 9007199254740991


def _require_module_permission(user, mod, action="read"):
    require_permission(user, mod[action + "_permission"])
    if mod["key"] in _FINANCIAL_MODULES:
        from core.financial_report_projection import require_financial_read
        require_financial_read(user)


def _expense_report_rows(records):
    """Legacy expense input is USD unless an explicit currency is recorded."""
    from core.expense_corrections import report_fields
    rows = []
    identities = [record.get("id") for record in records]
    for record in records:
        data = record.get("data") if isinstance(record.get("data"), dict) else {}
        row = {"id": record.get("id"), "vendor": data.get("vendor"), "category": data.get("category"),
               "spent_at": data.get("spent_at") or record.get("created_at"),
               "memo": data.get("notes") or "", "attachment_url": data.get("receipt_url") or "",
               "currency": str(data.get("currency") or "USD").upper(), "amount_cents": None, "collection_hold": None}
        row.update(report_fields(record))  # FF-36-R005: a corrected expense keeps showing what was first recorded
        try:
            if not record.get("id") or identities.count(record["id"]) != 1: raise ValueError()
            raw = data.get("amount")
            if raw is None or isinstance(raw, bool): raise ValueError()
            amount = Decimal(str(raw)) * 100
            if not amount.is_finite() or amount != amount.to_integral_value() or abs(amount) > _REPORT_MAX_CENTS: raise ValueError()
            if not re.fullmatch(r"[A-Z]{3}", row["currency"]): raise ValueError()
            row["amount_cents"] = int(amount)
        except (ArithmeticError, ValueError, TypeError):  # InvalidOperation and Overflow (a stored "1e999999") alike
            row["collection_hold"] = "Expense amount or currency needs review."
        rows.append(row)
    return rows


# FF-37-R009 PR 2 (AC009, the lead's Q30 ruling on #1701): a held invoice withholds only its own currency's totals, and
# the report says why in words. A hold that can't be put in one currency still withholds every group, for these reasons.
_WITHHELD_EVERYWHERE = {
    "row_limit": "The report reached its row limit, so it may be missing records in any currency.",
    "expense": "An expense needs review, and its hold can't be placed in one currency.",
    "invoice_currency": "A held invoice's currency can't be read.",
    "currency_evidence": "A held invoice's payment records name another currency, or can't be read.",
    "overflow": "A currency total is larger than the report can show exactly.",
}


def _checkout_still_with_stripe(raw, row):
    """Whether the checkout claim holding this bill is still with Stripe. The payer's reader
    ``pending_claim_observation`` decides it, unchanged: a ``checkout`` claim (only routes/billing.py's checkout takes
    one), processing or waiting on Stripe, on an open bill whose settlement Stripe hasn't answered. One check more: a
    claim waiting on Stripe must still name the bill's own session. The barn webhooks record Stripe's answer, then
    release the claim in a second write; when that release fails after an expiry, the claim names a session the bill no
    longer has (after paid or returned, the reader already refuses it). A claim taken before Stripe answered has no
    session yet and reads as pending, as the reader does (the lead on #1701: A, keep it pending)."""
    from core.trainer_invoice_payments import pending_claim_observation
    if pending_claim_observation(raw, {"state": row.get("projection_state"), "collection_hold": row.get("collection_hold")}) is None:
        return False
    command = raw["financial_command"]
    return command.get("state") != "provider_pending" or bool(
        command.get("session_id") and command["session_id"] == raw.get("stripe_checkout_session_id"))


def _payment_attempt_pending(raw, row):
    """A held open bill whose hold is a payment attempt not yet received: a settlement Stripe hasn't confirmed or a
    checkout session with no answer (the shared projection's pending_settlement and pending_confirmation holds, as
    core/payment_recovery reads them), or a checkout claim still with Stripe. Any other writer's claim is an adjustment
    awaiting confirmation, not a payment attempt."""
    from core.invoice_financial_commands import BUSY
    if row.get("status") not in {"open", "overdue"}:
        return False
    if row.get("collection_hold") == BUSY:
        return _checkout_still_with_stripe(raw, row)
    return row.get("projection_state") in {"pending_settlement", "pending_confirmation"}


def _confirmed_remaining(raw, row):
    """What remains after confirmed payments only: the allocation ledger's position, which the projection computed
    before it held the bill. A bill with no ledger has no recorded payment, so its issued amount remains, unless it
    records a refund. None when it isn't known."""
    if raw.get("financial_ledger"):
        from core.financial_journal import position
        try:
            remaining = position(raw)["remaining_service_cents"]
        except (ArithmeticError, ValueError, TypeError, KeyError, AttributeError):
            return None
    elif raw.get("refunded_amount") or raw.get("refunds"):
        # The projection stops at a pending hold before it reads refunds, so a refund recorded here was never checked:
        # money came in, and what remains isn't known (review of 6c131570).
        return None
    else:
        remaining = row.get("issued_service_amount_cents")
    return remaining if type(remaining) is int and 0 <= remaining <= _REPORT_MAX_CENTS else None


def _names_another_currency(raw, currency):
    """Whether a held bill's money evidence names a currency other than its own, or can't be read, as the shared
    projection reads it: the allocation ledger and each of its entries (core/financial_journal.position), and on a bill
    with no ledger each refund (core/billing_projection.project_invoice)."""
    ledger = raw.get("financial_ledger")
    if ledger:
        if not isinstance(ledger, dict) or ledger.get("currency") != currency or not isinstance(ledger.get("entries"), list):
            return True
        return any(not isinstance(entry, dict) or entry.get("currency") != currency for entry in ledger["entries"])
    refunds = raw.get("refunds") or []
    if not isinstance(refunds, list):
        return True
    return any(not isinstance(refund, dict) or str(refund.get("currency", "")).upper() != currency for refund in refunds)


def _dashboard_hold_row(row, raws):
    """Where a held invoice row's hold goes: its own currency (returned) when that currency and the bill's money
    evidence (``raws``, the loaded bills with its id) are readable in it; otherwise every group, with the reason's key.
    A payment attempt still pending also gets, on the row, its words and what remains after confirmed payments. The
    balance column keeps its meaning (still none while held), so the report export's row is unchanged. Writes nothing."""
    currency = row.get("currency")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        return None, "invoice_currency"
    if not raws or any(_names_another_currency(raw, currency) for raw in raws):
        return None, "currency_evidence"
    if row.get("id") and len(raws) == 1 and _payment_attempt_pending(raws[0], row):
        remaining = _confirmed_remaining(raws[0], row)
        if remaining is not None:
            row.update(payment_attempt="pending", confirmed_remaining_service_amount_cents=remaining,
                       payment_attempt_summary=f"{_report_money(remaining, currency)} remaining, payment attempt pending, not received")
    return currency, None


def _report_money(cents, currency):
    amount = format(Decimal(cents) / 100, ",.2f")
    return f"${amount}" if currency == "USD" else f"{amount} {currency}"


def _withheld_groups(withheld):
    """Each currency withheld by a held invoice, with its counts and its reason in words."""
    def invoices(count, one, many):
        return f"{count} invoice {one}" if count == 1 else f"{count} invoices {many}"
    named = []
    for currency, (held, pending) in sorted(withheld.items()):
        parts = ([f"{invoices(pending, 'has', 'have')} a payment attempt pending, not received"] if pending else []) + (
            [f"{invoices(held - pending, 'needs', 'need')} review"] if held - pending else [])
        named.append({"currency": currency, "held_invoice_count": held, "pending_attempt_count": pending,
                      "reason": f"{currency} totals are withheld: {'; '.join(parts)}."})
    return named


def _financial_report_summary(invoices, expenses, *, as_of=None, truncated=False, raw_invoices=()):
    # Return the same selected calendar projection used by each total; never
    # mutate persisted rows or label a historical report day as live now.
    invoices = [{**row, "aging_projection": invoice_aging.for_report(row.get("aging_projection"), as_of)} for row in invoices]
    keys = ("issued_service_amount_cents", "remaining_service_amount_cents", "recorded_payment_cents",
            "recorded_credit_cents", "recorded_discount_cents", "recorded_refund_cents", "recorded_return_cents", "returned_payment_fee_due_cents")
    groups = {}; held = int(truncated)
    everywhere = {"row_limit"} if truncated else set()  # holds that can't be put in one currency
    withheld = {}  # currency -> [held invoices, of which payment attempts pending]
    loaded = {}
    for raw in raw_invoices:
        # Every loaded bill, the program-bound ones the rows leave out included: an id that isn't text can't be a
        # row's, and keying by it would stop the whole report (review of 6c131570).
        if isinstance(raw.get("id"), str):
            loaded.setdefault(raw["id"], []).append(raw)
    def group(currency):
        return groups.setdefault(currency, {"currency": currency, **{k: 0 for k in keys},
            "overdue_service_amount_cents": 0, "expense_amount_cents": 0, "invoice_count": 0,
            "aging_status": "ready", "aging_review_count": 0, "aging_bases": []})
    for row in invoices:
        if row.get("status") in {"draft", "void", "credit"}: continue
        if row.get("collection_hold") or any(type(row.get(k)) is not int or row[k] < 0 or row[k] > _REPORT_MAX_CENTS for k in keys):
            held += 1
            ident = row.get("id")
            currency, reason = _dashboard_hold_row(row, loaded.get(ident, []) if isinstance(ident, str) else [])
            if currency is None:
                everywhere.add(reason)
            else:
                counts = withheld.setdefault(currency, [0, 0])
                counts[0] += 1; counts[1] += row.get("payment_attempt") == "pending"
            continue
        g = group(row["currency"]); g["invoice_count"] += 1
        for k in keys: g[k] += row[k]
        if row["remaining_service_amount_cents"]:
            aging = invoice_aging.for_report(row.get("aging_projection"), as_of)
            basis = invoice_aging.aging_bases([{"aging_projection": aging}])[0]
            if basis not in g["aging_bases"]: g["aging_bases"].append(basis)
            if aging.get("state") not in {"current", "due", "past_due"}:
                g["aging_status"] = "unavailable"; g["aging_review_count"] += 1
            elif aging["state"] == "past_due":
                # FF-34-R005 C2: an open dispute's amount is not overdue; the undisputed rest is (BPF-REQ-053).
                disputed = row.get("disputed_amount_cents") if type(row.get("disputed_amount_cents")) is int else 0
                g["overdue_service_amount_cents"] += max(0, row["remaining_service_amount_cents"] - disputed)
    for row in expenses:
        # One expense hold text covers both a bad amount and a bad currency, so it can't be put in one currency.
        if row.get("collection_hold"): held += 1; everywhere.add("expense"); continue
        group(row["currency"])["expense_amount_cents"] += row["amount_cents"]
    if any(abs(v) > _REPORT_MAX_CENTS for g in groups.values() for k,v in g.items() if k.endswith("_cents")):
        held += 1; everywhere.add("overflow")
    if not groups and not held: group("USD")
    for g in groups.values():
        if g["aging_review_count"]: g["overdue_service_amount_cents"] = None
    return {"status": "review_required" if held else "ready",
            "groups": [] if everywhere else [g for currency, g in groups.items() if currency not in withheld],
            "withheld_groups": [] if everywhere else _withheld_groups(withheld),
            "all_withheld_reason": " ".join(["No currency totals are shown."] + [text for key, text in _WITHHELD_EVERYWHERE.items()
                                                                                 if key in everywhere]) if everywhere else None,
            "review_required_count": held, "as_of_date": as_of.isoformat() if as_of else None,
            "as_of_instant": datetime.now(timezone.utc).isoformat(),
            "clock_basis": "explicit_report_calendar_date" if as_of is not None else "server_instant",
            "aging_bases": invoice_aging.aging_bases(invoices), "profit_loss_available": False,
            "invoice_rows": invoices, "expense_rows": expenses,
            "message": "Issued service amounts, recorded payments and expenses are separate measures; no profit or processor settlement is inferred."}


def _report_decimal(cents):
    return format(Decimal(cents) / 100, ".2f")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class FeatureRecordIn(BaseModel):
    data: Dict[str, Any] = Field(default_factory=dict)
    reason: Optional[str] = Field(None, max_length=500)   # a dose record's correction says why (C59); others ignore it
    seen_updated_at: Optional[str] = Field(None, max_length=64)   # FF-36-R005: the expense version a correction was made from; others ignore it


class ExpenseReviewIn(BaseModel):
    seen_updated_at: Optional[str] = Field(None, max_length=64)   # FF-36-R005: the version the reviewer looked at


class FeatureArchiveIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)
    seen_updated_at: Optional[str] = Field(None, max_length=64)   # FF-36-R005: the expense version an archive was made from


class CustomReportIn(BaseModel):
    name: str
    module_keys: List[str] = Field(default_factory=list)
    filters: Dict[str, Any] = Field(default_factory=dict)


class ReportExportIn(CustomReportIn):
    format: str = "xlsx"


class PayrollExportIn(BaseModel):
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    staff_user_id: Optional[str] = None
    staff_name: Optional[str] = None


class CalendarExportIn(BaseModel):
    sources: List[str] = Field(default_factory=list)


QUICKBOOKS_MAPPING_UNAVAILABLE = {
    "code": "accounting_mapping_unavailable",
    "message": "Accounting mappings are unavailable. Refresh before exporting.",
}


class QuickBooksMappingPreview(BaseModel):
    mapping_version: str
    mapping_preview: List[Dict[str, str]]
    unmapped_items: List[Dict[str, Any]]

    @classmethod
    def from_manifest(cls, manifest):
        # Preserve typed legacy IDs through JavaScript's JSON number conversion.
        # Only the review projection is encoded. CSV rows keep the source ID.
        items = []
        for item in manifest["unmapped_items"]:
            identity = item["transaction_id"]
            if isinstance(identity, str):
                items.append(item)
            else:
                items.append({
                    **item,
                    "transaction_id": json.dumps(identity, sort_keys=True, ensure_ascii=False),
                    "transaction_id_encoding": "json",
                })
        return cls(mapping_version=manifest["mapping_version"], mapping_preview=manifest["mapping_preview"],
                   unmapped_items=items)

    def review_basis(self):
        # Ties in transaction dates may change the display order between reads.
        return (
            self.mapping_version,
            sorted(json.dumps(rule, sort_keys=True) for rule in self.mapping_preview),
            sorted(json.dumps(item, sort_keys=True) for item in self.unmapped_items),
        )


class QuickBooksExportIn(BaseModel):
    include_expenses: bool = True
    include_invoices: bool = True
    reviewed_mapping: Optional[QuickBooksMappingPreview] = None


class PushPreviewIn(BaseModel):
    include_group_messages: bool = True
    include_owner_updates: bool = True


class DocumentScanUploadIn(BaseModel):
    filename: str
    mime_type: str
    byte_size: int
    document_type: str = "other"
    horse_name: Optional[str] = None
    linked_module: Optional[str] = "document-scans"
    notes: Optional[str] = None


class BarnLocationShareIn(BaseModel):
    enabled: bool = True
    title: str = "Barn Location Board"
    note: Optional[str] = None


class ArenaScheduleShareIn(BaseModel):
    enabled: bool = True
    title: str = "Arena Schedule"
    note: Optional[str] = None


def _module(
    key: str,
    group: str,
    label: str,
    collection: str,
    read: str,
    write: str,
    fields: List[Dict[str, Any]],
    features: List[str],
    placeholder: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "key": key,
        "group": group,
        "label": label,
        "collection": collection,
        "read_permission": read,
        "write_permission": write,
        "fields": fields,
        "features": features,
        "placeholder": placeholder,
    }


TEXT = "text"
DATE = "date"
NUMBER = "number"
SELECT = "select"
TEXTAREA = "textarea"


MODULES: Dict[str, Dict[str, Any]] = {
    "stall-map": _module(
        "stall-map", "Operations", "Stall Map", "stall_assignments",
        "operations:read", "operations:write",
        [
            {"key": "stall_id", "label": "Stall", "type": TEXT, "required": True},
            {"key": "horse_name", "label": "Horse", "type": TEXT, "required": True},
            {"key": "barn_area", "label": "Barn area", "type": TEXT},
            {"key": "row", "label": "Row", "type": NUMBER},
            {"key": "column", "label": "Column", "type": NUMBER},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["occupied", "open", "hold", "maintenance"]},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
            # FF-18-R006 (FACILITY_FEATURES=locations): why a restricted or quarantined place is still right.
            {"key": "location_override_reason", "label": "Reason for a restricted place", "type": TEXTAREA},
        ],
        ["Drag-and-drop ready row/column positions", "Occupancy status", "Barn area grouping"],
    ),
    "waitlist": _module(
        "waitlist", "Operations", "Waitlist", "waitlist_entries",
        "operations:read", "operations:write",
        [
            {"key": "client_name", "label": "Client", "type": TEXT, "required": True},
            {"key": "horse_name", "label": "Horse", "type": TEXT},
            {"key": "service_type", "label": "Service", "type": SELECT, "options": ["board", "training", "lesson", "rehab"]},
            {"key": "priority", "label": "Priority", "type": SELECT, "options": ["low", "normal", "high"]},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["new", "contacted", "offered", "scheduled", "closed"]},
            {"key": "target_date", "label": "Target date", "type": DATE},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Priority queue", "Service category", "Move-in target date"],
    ),
    "pasture-schedule": _module(
        "pasture-schedule", "Operations", "Pasture Scheduling", "pasture_schedules",
        "operations:read", "operations:write",
        [
            {"key": "pasture", "label": "Pasture", "type": TEXT, "required": True},
            {"key": "group_name", "label": "Group", "type": TEXT},
            {"key": "horse_names", "label": "Horses", "type": TEXTAREA},
            {"key": "start_time", "label": "Start", "type": TEXT},
            {"key": "end_time", "label": "End", "type": TEXT},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["planned", "active", "weather_hold", "complete"]},
            {"key": "weather_rule", "label": "Weather rule", "type": TEXTAREA},
        ],
        ["Turnout block planning", "Group scheduling", "Weather-rule notes"],
    ),
    "arena-schedule": _module(
        "arena-schedule", "Operations", "Arena Schedule", "arena_schedule_blocks",
        "operations:read", "barn:manage",
        [
            {"key": "arena_name", "label": "Arena", "type": TEXT, "required": True},
            {"key": "title", "label": "Title", "type": TEXT, "required": True},
            {"key": "date", "label": "Date", "type": DATE, "required": True},
            {"key": "start_time", "label": "Start", "type": TEXT},
            {"key": "end_time", "label": "End", "type": TEXT},
            {"key": "rental_duration", "label": "Duration", "type": SELECT, "options": ["30_min", "1_hour", "half_day", "full_day"]},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["open", "requested", "reserved", "lesson", "maintenance", "private"]},
            {"key": "visibility", "label": "Visibility", "type": SELECT, "options": ["shared_with_owners", "staff_only"]},
            {"key": "horse_name", "label": "Horse", "type": TEXT},
            {"key": "owner_name", "label": "Owner", "type": TEXT},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
            {"key": "lesson_id", "label": "Lesson", "type": TEXT},  # FF-19-R005: core/arena_requests checks it
        ],
        ["Owner-visible arena availability", "Rental duration tracking", "Approved request booking"],
    ),
    "equipment": _module(
        "equipment", "Operations", "Equipment & Tack", "equipment_items",
        "operations:read", "operations:write",
        [
            {"key": "name", "label": "Item", "type": TEXT, "required": True},
            {"key": "category", "label": "Category", "type": SELECT, "options": ["tack", "equipment", "blanket", "vehicle", "tool"]},
            {"key": "assigned_to", "label": "Assigned to", "type": TEXT},
            {"key": "condition", "label": "Condition", "type": SELECT, "options": ["excellent", "good", "repair", "retired"]},
            {"key": "location", "label": "Location", "type": TEXT},
            {"key": "serial_number", "label": "Serial / tag", "type": TEXT},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Assignment tracking", "Condition status", "Tag/serial capture"],
    ),
    "supply-inventory": _module(
        "supply-inventory", "Operations", "Supply Inventory", "supply_inventory_items",
        "operations:read", "operations:write",
        [
            {"key": "name", "label": "Item", "type": TEXT, "required": True},
            {"key": "category", "label": "Category", "type": SELECT, "options": ["feed", "hay", "bedding", "supplement", "medical", "other"]},
            {"key": "quantity", "label": "Quantity", "type": NUMBER},
            {"key": "unit", "label": "Unit", "type": TEXT},
            {"key": "reorder_at", "label": "Reorder at", "type": NUMBER},
            {"key": "vendor", "label": "Vendor", "type": TEXT},
            {"key": "location", "label": "Location", "type": TEXT},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["in_stock", "low", "ordered", "out"]},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Feed inventory tracking", "Hay/bedding/supplement stock", "Reorder workflow"],
    ),
    "health-reminders": _module(
        "health-reminders", "Health", "Vaccines & Coggins", "health_reminders",
        "health:read", "health:write",
        [
            {"key": "horse_name", "label": "Horse", "type": TEXT, "required": True},
            {"key": "reminder_type", "label": "Type", "type": SELECT, "options": ["vaccine", "coggins", "dental", "deworming"]},
            {"key": "due_date", "label": "Due date", "type": DATE, "required": True},
            {"key": "provider", "label": "Provider", "type": TEXT},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["scheduled", "due", "complete", "expired"]},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Vaccination reminders", "Coggins expiration tracking", "Health due-date queue"],
    ),
    "health-documents": _module(
        "health-documents", "Health", "Health Documents", "health_documents",
        "health:read", "health:write",
        [
            {"key": "horse_name", "label": "Horse", "type": TEXT, "required": True},
            {"key": "document_type", "label": "Type", "type": SELECT, "options": ["coggins", "vaccine", "vet_report", "insurance", "other"]},
            {"key": "document_url", "label": "File URL", "type": TEXT},
            {"key": "shared_with", "label": "Shared with", "type": TEXT},
            {"key": "expires_at", "label": "Expires", "type": DATE},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Storage-provider ready", "Owner sharing metadata", "Expiration tracking"],
        "Uploads use the existing storage abstraction when credentials are available.",
    ),
    "farrier-history": _module(
        "farrier-history", "Health", "Farrier History", "farrier_history",
        "health:read", "health:write",
        [
            {"key": "horse_name", "label": "Horse", "type": TEXT, "required": True},
            {"key": "farrier_name", "label": "Farrier", "type": TEXT},
            {"key": "scheduled_at", "label": "Scheduled", "type": TEXT},
            {"key": "completed_at", "label": "Completed", "type": TEXT},
            {"key": "service_type", "label": "Service", "type": SELECT, "options": ["trim", "front_shoes", "full_set", "reset", "therapeutic"]},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["scheduled", "complete", "missed", "follow_up"]},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Farrier scheduling", "Service history", "Follow-up tracking"],
    ),
    "medication-logs": _module(
        "medication-logs", "Health", "Medication Administration Logs", "medication_administration_logs",
        "health:read", "health:write",
        [
            {"key": "horse_name", "label": "Horse", "type": TEXT, "required": True},
            {"key": "medication_name", "label": "Medication", "type": TEXT, "required": True},
            {"key": "dosage", "label": "Dosage", "type": TEXT},
            {"key": "administered_at", "label": "Administered", "type": TEXT},
            {"key": "administered_by", "label": "Administered by", "type": TEXT},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["scheduled", "administered", "missed", "held"]},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Medication administration logs", "Missed/held medication tracking", "Care audit trail"],
    ),
    "injury-tracking": _module(
        "injury-tracking", "Health", "Injury & Lameness Tracking", "injury_lameness_cases",
        "health:read", "health:write",
        [
            {"key": "horse_name", "label": "Horse", "type": TEXT, "required": True},
            {"key": "case_title", "label": "Case", "type": TEXT, "required": True},
            {"key": "severity", "label": "Severity", "type": SELECT, "options": ["watch", "mild", "moderate", "urgent"]},
            {"key": "observed_at", "label": "Observed", "type": TEXT},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["open", "monitoring", "vet_called", "resolved"]},
            {"key": "care_plan", "label": "Care plan", "type": TEXTAREA},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Injury tracking", "Lameness observations", "Health-risk alert input"],
    ),
    "weight-trends": _module(
        "weight-trends", "Health", "Weight & Body Condition", "weight_condition_entries",
        "health:read", "health:write",
        [
            {"key": "horse_name", "label": "Horse", "type": TEXT, "required": True},
            {"key": "recorded_at", "label": "Date", "type": DATE, "required": True},
            {"key": "weight_lbs", "label": "Weight lbs", "type": NUMBER},
            {"key": "body_condition", "label": "Body condition", "type": NUMBER},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Trend-ready entries", "Body-condition scoring", "Health analytics input"],
    ),
    "payments": _module(
        "payments", "Financial", "Payments & Auto-Pay", "payment_profiles",
        "financial:read", "financial:write",
        [
            {"key": "owner_name", "label": "Owner", "type": TEXT, "required": True},
            {"key": "provider", "label": "Provider", "type": SELECT, "options": ["stripe", "manual"]},
            {"key": "autopay_status", "label": "Auto-pay", "type": SELECT, "options": ["not_enrolled", "invited", "enrolled", "paused"]},
            {"key": "customer_ref", "label": "Customer ref", "type": TEXT},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Stripe-ready provider refs", "Auto-pay enrollment structure", "Manual fallback"],
        "No payment credentials are stored here; live checkout is a later Stripe service integration.",
    ),
    "recurring-billing": _module(
        "recurring-billing", "Financial", "Recurring Billing", "recurring_billing_rules",
        "financial:read", "financial:write",
        [
            {"key": "name", "label": "Rule", "type": TEXT, "required": True},
            {"key": "owner_name", "label": "Owner", "type": TEXT},
            {"key": "horse_name", "label": "Horse", "type": TEXT},
            {"key": "amount", "label": "Amount", "type": NUMBER, "required": True},
            {"key": "frequency", "label": "Frequency", "type": SELECT, "options": ["monthly", "weekly", "per_lesson", "custom"]},
            {"key": "next_run_date", "label": "Next run", "type": DATE},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["active", "paused", "draft"]},
        ],
        ["Recurring charge rules", "Invoice automation-ready", "Owner/horse association"],
    ),
    "expenses": _module(
        "expenses", "Financial", "Expenses", "expenses",
        "financial:read", "financial:write",
        [
            {"key": "vendor", "label": "Vendor", "type": TEXT, "required": True},
            {"key": "category", "label": "Category", "type": SELECT, "options": ["feed", "bedding", "labor", "vet", "farrier", "maintenance", "show", "other"]},
            {"key": "amount", "label": "Amount", "type": NUMBER, "required": True},
            {"key": "spent_at", "label": "Date", "type": DATE},
            {"key": "receipt_url", "label": "Receipt URL", "type": TEXT},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Expense capture", "Receipt/document reference", "P/L dashboard input"],
    ),
    "group-messaging": _module(
        "group-messaging", "Communication", "Group Messaging", "group_messages",
        "communication:read", "communication:write",
        [
            {"key": "subject", "label": "Subject", "type": TEXT, "required": True},
            {"key": "audience", "label": "Audience", "type": SELECT, "options": ["all_staff", "owners", "trainers", "custom"]},
            {"key": "body", "label": "Message", "type": TEXTAREA, "required": True},
            {"key": "channel", "label": "Channel", "type": SELECT, "options": ["in_app", "email", "push_ready"]},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["draft", "queued", "sent"]},
            {"key": "recipient_user_ids", "label": "Recipient user IDs", "type": TEXT, "placeholder": "Comma-separated user IDs for custom or guardian-visible messages"},
        ],
        ["Group announcements", "Push-ready channel metadata", "Owner/staff audience targeting"],
    ),
    "owner-updates": _module(
        "owner-updates", "Communication", "Photo & Video Updates", "owner_media_updates",
        "communication:read", "communication:write",
        [
            {"key": "horse_name", "label": "Horse", "type": TEXT, "required": True},
            {"key": "owner_name", "label": "Owner", "type": TEXT},
            {"key": "caption", "label": "Caption", "type": TEXTAREA},
            {"key": "media_url", "label": "Media URL", "type": TEXT},
            {"key": "visibility", "label": "Visibility", "type": SELECT, "options": ["owner_only", "staff", "barn"]},
        ],
        ["Owner portal update stream", "Photo/video storage reference", "Visibility controls"],
    ),
    "forms-signatures": _module(
        "forms-signatures", "Communication", "Forms & Signatures", "digital_forms",
        "document_forms:read", "document_forms:write",
        [
            {"key": "form_name", "label": "Form", "type": TEXT, "required": True},
            {"key": "recipient_name", "label": "Recipient", "type": TEXT},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["draft", "sent", "signed", "expired"]},
            {"key": "signature_provider", "label": "Provider", "type": SELECT, "options": ["internal", "docusign_ready"]},
            {"key": "signed_at", "label": "Signed at", "type": DATE},
        ],
        ["Digital form tracking", "Signature-provider readiness", "Status workflow"],
    ),
    "emergency-contacts": _module(
        "emergency-contacts", "Communication", "Emergency Contacts", "emergency_contacts",
        "communication:read", "communication:write",
        [
            {"key": "person_name", "label": "Name", "type": TEXT, "required": True},
            {"key": "relationship", "label": "Relationship", "type": TEXT},
            {"key": "phone", "label": "Phone", "type": TEXT, "required": True},
            {"key": "horse_name", "label": "Horse", "type": TEXT},
            {"key": "priority", "label": "Priority", "type": NUMBER},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Emergency workflow directory", "Horse/contact association", "Priority ordering"],
    ),
    "emergency-workflows": _module(
        "emergency-workflows", "Communication", "Emergency Workflows", "emergency_workflows",
        "communication:read", "communication:write",
        [
            {"key": "horse_name", "label": "Horse", "type": TEXT, "required": True},
            {"key": "emergency_type", "label": "Type", "type": SELECT, "options": ["colic", "injury", "cast", "transport", "weather", "other"]},
            {"key": "primary_contact", "label": "Primary contact", "type": TEXT},
            {"key": "vet_status", "label": "Vet", "type": SELECT, "options": ["not_called", "called", "en_route", "on_site", "complete"]},
            {"key": "owner_status", "label": "Owner", "type": SELECT, "options": ["not_contacted", "left_message", "confirmed", "authorized"]},
            {"key": "workflow_status", "label": "Status", "type": SELECT, "options": ["open", "stabilizing", "resolved", "closed"]},
            {"key": "started_at", "label": "Started", "type": TEXT},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Emergency contact workflow", "Vet/owner status", "Resolution handoff notes"],
    ),
    "training-plans": _module(
        "training-plans", "Training", "Training Plans & Goals", "training_plans",
        "training:read", "training:write",
        [
            {"key": "horse_name", "label": "Horse", "type": TEXT, "required": True},
            {"key": "trainer_name", "label": "Trainer", "type": TEXT},
            {"key": "goal", "label": "Goal", "type": TEXT, "required": True},
            {"key": "plan_notes", "label": "Plan", "type": TEXTAREA},
            {"key": "target_date", "label": "Target date", "type": DATE},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["planned", "active", "achieved", "paused"]},
        ],
        ["Training plans", "Trainer assignment workflow", "Goal tracking"],
    ),
    "competitions": _module(
        "competitions", "Training", "Competitions & Show Entries", "show_entries",
        "training:read", "training:write",
        [
            {"key": "show_name", "label": "Show", "type": TEXT, "required": True},
            {"key": "horse_name", "label": "Horse", "type": TEXT},
            {"key": "rider_name", "label": "Rider", "type": TEXT},
            {"key": "start_date", "label": "Start", "type": DATE},
            {"key": "entry_status", "label": "Entry", "type": SELECT, "options": ["planning", "submitted", "accepted", "scratched"]},
            {"key": "results", "label": "Results", "type": TEXTAREA},
        ],
        ["Competition calendar", "Show-entry tracking", "Performance analytics input"],
    ),
    "ride-gps": _module(
        "ride-gps", "Mobile & Integrations", "Ride Log", "ride_gps_tracks",
        "training:read", "training:write",
        [
            {"key": "horse_name", "label": "Horse", "type": TEXT, "required": True},
            {"key": "rider_name", "label": "Rider", "type": TEXT},
            {"key": "started_at", "label": "Started", "type": TEXT},
            {"key": "distance_miles", "label": "Distance", "type": NUMBER},
            {"key": "duration_minutes", "label": "Minutes", "type": NUMBER},
            {"key": "track_url", "label": "Ride link", "type": TEXT},
        ],
        ["Rides typed in by hand", "Distance and time totals"],
        "Rides are typed in by hand. This page doesn't use GPS or track anyone's location.",
    ),
    "staff-scheduling": _module(
        "staff-scheduling", "Staff", "Staff Scheduling", "staff_shifts",
        "staff:read", "staff:write",
        [
            {"key": "staff_name", "label": "Staff", "type": TEXT, "required": True},
            {"key": "role", "label": "Role", "type": TEXT},
            {"key": "shift_start", "label": "Start", "type": TEXT, "required": True},
            {"key": "shift_end", "label": "End", "type": TEXT},
            {"key": "area", "label": "Area", "type": TEXT},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Staff scheduling", "Shift notes", "Payroll export source"],
    ),
    "staff-tasks": _module(
        "staff-tasks", "Staff", "Task Assignments", "staff_task_assignments",
        "staff:read", "staff:write",
        [
            {"key": "title", "label": "Task", "type": TEXT, "required": True},
            {"key": "assigned_to", "label": "Assigned to", "type": TEXT},
            {"key": "due_at", "label": "Due", "type": TEXT},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["open", "in_progress", "complete", "blocked"]},
            {"key": "handoff_notes", "label": "Handoff notes", "type": TEXTAREA},
        ],
        ["Assignment tracking", "Completion workflow", "Shift handoff reports"],
    ),
    "handoff-reports": _module(
        "handoff-reports", "Staff", "Shift Handoff Reports", "shift_handoff_reports",
        "staff:read", "staff:write",
        [
            {"key": "shift_date", "label": "Shift date", "type": DATE, "required": True},
            {"key": "outgoing_staff", "label": "Outgoing staff", "type": TEXT},
            {"key": "incoming_staff", "label": "Incoming staff", "type": TEXT},
            {"key": "area", "label": "Area", "type": TEXT},
            {"key": "summary", "label": "Summary", "type": TEXTAREA, "required": True},
            {"key": "open_items", "label": "Open items", "type": TEXTAREA},
            {"key": "linked_task_ids", "label": "Linked task IDs", "type": TEXTAREA},
            {"key": "evidence_completion_ids", "label": "Evidence completion IDs", "type": TEXTAREA},
            {"key": "signoff_user_ids", "label": "Signoff user IDs", "type": TEXTAREA},
            {"key": "priority", "label": "Priority", "type": SELECT, "options": ["low", "normal", "high"]},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["draft", "submitted", "reviewed"]},
        ],
        ["Shift notes", "Handoff reports", "Open task snapshot"],
    ),
    "time-clock": _module(
        "time-clock", "Staff", "Time Clock", "time_clock_entries",
        "staff:read", "staff:write",
        [
            {"key": "staff_name", "label": "Staff", "type": TEXT, "required": True},
            {"key": "clock_in", "label": "Clock in", "type": TEXT, "required": True},
            {"key": "clock_out", "label": "Clock out", "type": TEXT},
            {"key": "break_minutes", "label": "Break minutes", "type": NUMBER},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Time clock", "Payroll export basis", "Audit trail"],
    ),
    "ai-automation": _module(
        "ai-automation", "AI & Automation", "AI Automation", "automation_suggestions",
        "automation:read", "automation:write",
        [
            {"key": "suggestion_type", "label": "Type", "type": SELECT, "options": ["care_summary", "health_risk", "schedule_reminder", "owner_update", "billing_recommendation"]},
            {"key": "subject", "label": "Subject", "type": TEXT, "required": True},
            {"key": "summary", "label": "Summary", "type": TEXTAREA, "required": True},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["draft", "reviewed", "approved", "dismissed"]},
        ],
        ["AI-generated care summaries", "Health-risk alerts", "Natural-language reporting"],
        "Generated text remains review-first and does not provide veterinary advice.",
    ),
    "integrations": _module(
        "integrations", "Mobile & Integrations", "Integration Readiness", "integration_connections",
        "integration:read", "integration:write",
        [
            {"key": "provider", "label": "Provider", "type": SELECT, "options": ["quickbooks", "stripe", "google_calendar", "push_notifications", "wearables", "document_scanning", "qr_horse_id"]},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["not_configured", "ready", "connected", "paused"]},
            {"key": "external_ref", "label": "External ref", "type": TEXT},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["QuickBooks readiness", "Google Calendar sync readiness", "Wearables/scanning/QR hooks"],
    ),
    "offline-sync": _module(
        "offline-sync", "Mobile & Integrations", "Offline Sync Queue", "offline_sync_queue",
        "integration:read", "integration:write",
        [
            {"key": "action_type", "label": "Action", "type": SELECT, "options": ["create", "update", "complete_task", "upload_document"]},
            {"key": "target_module", "label": "Target module", "type": TEXT, "required": True},
            {"key": "payload_summary", "label": "Payload summary", "type": TEXTAREA, "required": True},
            {"key": "captured_at", "label": "Captured", "type": TEXT},
            {"key": "sync_status", "label": "Status", "type": SELECT, "options": ["queued", "ready", "synced", "failed"]},
        ],
        ["Offline-ready queue shape", "Mobile replay workflow", "Audit-friendly sync state"],
        "This stores offline action metadata only. Native background sync and conflict resolution remain app-layer work.",
    ),
    "document-scans": _module(
        "document-scans", "Mobile & Integrations", "Document Scanning", "document_scan_jobs",
        "integration:read", "integration:write",
        [
            {"key": "document_type", "label": "Type", "type": SELECT, "options": ["receipt", "coggins", "waiver", "insurance", "other"]},
            {"key": "horse_name", "label": "Horse", "type": TEXT},
            {"key": "file_url", "label": "File URL", "type": TEXT, "required": True},
            {"key": "linked_module", "label": "Linked module", "type": TEXT},
            {"key": "scan_status", "label": "Status", "type": SELECT, "options": ["captured", "reviewed", "attached", "rejected"]},
            {"key": "notes", "label": "Notes", "type": TEXTAREA},
        ],
        ["Document scanning workflow", "Receipt/health doc intake", "Storage-provider handoff"],
        "Actual OCR, image cleanup, and file storage provider wiring are deferred to integration credentials.",
    ),
    "qr-horse-id": _module(
        "qr-horse-id", "Mobile & Integrations", "QR Horse Identification", "qr_horse_ids",
        "integration:read", "integration:write",
        [
            {"key": "horse_name", "label": "Horse", "type": TEXT, "required": True},
            {"key": "qr_code", "label": "QR code", "type": TEXT, "required": True},
            {"key": "profile_url", "label": "Profile URL", "type": TEXT},
            {"key": "stall_location", "label": "Stall/location", "type": TEXT},
            {"key": "status", "label": "Status", "type": SELECT, "options": ["draft", "printed", "active", "retired"]},
        ],
        ["QR horse identification", "Stall card workflow", "Mobile profile handoff"],
        "QR codes are deterministic text records here; printable image generation can be wired later.",
    ),
}

BACKLOG_AUDIT_COLLECTION = "backlog_audit_events"
BACKLOG_LOCATION_SHARE_COLLECTION = "barn_location_share_settings"
BACKLOG_ARENA_SHARE_COLLECTION = "arena_schedule_share_settings"
BACKLOG_COLLECTIONS = sorted({mod["collection"] for mod in MODULES.values()})
BACKLOG_SUPPORT_COLLECTIONS = [BACKLOG_AUDIT_COLLECTION, BACKLOG_LOCATION_SHARE_COLLECTION, BACKLOG_ARENA_SHARE_COLLECTION]
BACKLOG_RESET_COLLECTIONS = sorted({*BACKLOG_COLLECTIONS, *BACKLOG_SUPPORT_COLLECTIONS})


def _module_for(key: str) -> Dict[str, Any]:
    mod = MODULES.get(key)
    if not mod:
        raise HTTPException(404, "Unknown feature module")
    return mod


def _required_fields(mod: Dict[str, Any]) -> List[str]:
    return [f["key"] for f in mod["fields"] if f.get("required")]


def _exact_name_query(name: Optional[str]) -> Dict[str, str]:
    return {"$regex": f"^{re.escape(name or '')}$", "$options": "i"}


def _not_finite(value: Any) -> bool:
    try:
        return not math.isfinite(float(value))
    except (TypeError, ValueError):
        return False
    except OverflowError:
        return True


def _validate_record(mod: Dict[str, Any], data: Dict[str, Any]):
    if not isinstance(data, dict) or not data:
        raise HTTPException(422, "Record data is required")
    missing = [key for key in _required_fields(mod) if data.get(key) in (None, "")]
    if missing:
        raise HTTPException(422, f"Missing required field(s): {', '.join(missing)}")


def _require_finite_numbers(mod: Dict[str, Any], sent: Dict[str, Any]):
    # Only what this request sent: a value already stored must not stop an edit of another field.
    for field in mod["fields"]:
        if field.get("type") == NUMBER and _not_finite(sent.get(field["key"])):
            raise HTTPException(422, f"{field['label']} must be a number")


def _split_id_list(value: Any) -> List[str]:
    if isinstance(value, list):
        raw_values = value
    else:
        raw_values = str(value or "").replace("\n", ",").split(",")
    return _dedupe([str(item).strip() for item in raw_values if str(item).strip()])


def _normalize_handoff_report_data(data: Dict[str, Any]) -> Dict[str, Any]:
    normalized = dict(data)
    normalized["linked_task_ids"] = _split_id_list(
        normalized.get("linked_task_ids") or normalized.get("task_ids")
    )
    normalized["evidence_completion_ids"] = _split_id_list(
        normalized.get("evidence_completion_ids") or normalized.get("completion_ids")
    )
    normalized["signoff_user_ids"] = _split_id_list(normalized.get("signoff_user_ids"))
    normalized["handoff_state"] = normalized.get("status") or "draft"
    return normalized


async def _check_handoff_change(db, user: Dict[str, Any], data: Dict[str, Any],
                                previous: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """FF-22-R004/R005: what a handoff links to must exist in this barn, and
    the person handing off does not review their own handoff.

    Only newly added links are checked, so an existing record whose task was
    later removed can still be edited. Returns the data with who reviewed
    it and when, once it is first marked reviewed.
    """
    previous = previous or {}
    barn_id = user.get("barn_id") or DEFAULT_BARN_ID
    out = dict(data)
    new_tasks = [t for t in out.get("linked_task_ids") or [] if t not in (previous.get("linked_task_ids") or [])]
    for task_id in new_tasks:
        live = {"archived_at": {"$exists": False}}
        found = (await db.tasks.find_one({"id": task_id, "barn_id": barn_id, **live}, {"_id": 0, "id": 1})
                 or await db.staff_task_assignments.find_one({"id": task_id, "barn_id": barn_id, **live}, {"_id": 0, "id": 1}))
        if not found:
            raise HTTPException(422, f"Linked task {task_id} is not a task in this barn")
    new_completions = [c for c in out.get("evidence_completion_ids") or []
                       if c not in (previous.get("evidence_completion_ids") or [])]
    for completion_id in new_completions:
        completion = await db.task_completions.find_one({"id": completion_id, "voided": {"$ne": True}}, {"_id": 0, "task_id": 1})
        task = completion and await db.tasks.find_one({"id": completion.get("task_id"), "barn_id": barn_id}, {"_id": 0, "id": 1})
        if not task:
            raise HTTPException(422, f"Evidence {completion_id} is not a completion recorded in this barn")
    new_signoffs = [u for u in out.get("signoff_user_ids") or [] if u not in (previous.get("signoff_user_ids") or [])]
    for signoff_user_id in new_signoffs:
        if not await _staff_user_lookup(db, user, signoff_user_id):
            raise HTTPException(422, f"Sign-off {signoff_user_id} is not a current staff member of this barn")
    review_keys = ("reviewed_by_user_id", "reviewed_by_name", "reviewed_at")
    # Who reviewed is the server's record, never the client's.
    for key in review_keys:
        out.pop(key, None)
    was_reviewed = previous.get("status") == "reviewed"
    authors = {previous.get("outgoing_staff_user_id"), out.get("outgoing_staff_user_id")} - {None, ""}
    if was_reviewed:
        # A review vouches for the handoff as it was reviewed. Changing what
        # it says (or who handed off) sends it back for review.
        # Display names are refreshed from the user record on every edit; the
        # staff ids already say who handed off, so names alone never reset a review.
        compared = [k for k in set(out) | set(previous)
                    if k not in review_keys + ("status", "handoff_state", "outgoing_staff", "incoming_staff")]
        if any(out.get(k) != previous.get(k) for k in compared):
            out["status"] = "submitted"
            out["handoff_state"] = "submitted"
            out["review_reset_at"] = _now_iso()
            out["review_reset_by_user_id"] = user.get("id")
            return out
    if out.get("status") == "reviewed" and not was_reviewed:
        if user.get("id") and user.get("id") in authors:
            raise HTTPException(403, "The person handing off cannot review their own handoff")
        out["reviewed_by_user_id"] = user.get("id")
        out["reviewed_by_name"] = user.get("full_name") or user.get("email") or user.get("id")
        out["reviewed_at"] = _now_iso()
    elif out.get("status") == "reviewed" and was_reviewed:
        for key in review_keys:
            if key in previous:
                out[key] = previous[key]
    return out


async def _sync_handoff_links(db, *, new_id, user: dict, record: Dict[str, Any]) -> None:
    data = record.get("data") or {}
    barn_id = record.get("barn_id") or user.get("barn_id") or DEFAULT_BARN_ID
    # The new links are written before the old ones are removed, so a failure
    # part-way leaves extra links to reconcile, never a handoff with none.
    old_ids = [row["id"] for row in await db.shift_handoff_links.find(
        {"barn_id": barn_id, "handoff_report_id": record["id"]}, {"_id": 0, "id": 1}).to_list(None)]
    now = _now_iso()
    rows: List[Dict[str, Any]] = []
    for task_id in data.get("linked_task_ids") or []:
        rows.append({
            "id": new_id(),
            "barn_id": barn_id,
            "handoff_report_id": record["id"],
            "link_type": "task",
            "task_id": task_id,
            "created_at": now,
            "created_by_user_id": user["id"],
        })
    for completion_id in data.get("evidence_completion_ids") or []:
        rows.append({
            "id": new_id(),
            "barn_id": barn_id,
            "handoff_report_id": record["id"],
            "link_type": "completion",
            "completion_id": completion_id,
            "created_at": now,
            "created_by_user_id": user["id"],
        })
    for signoff_user_id in data.get("signoff_user_ids") or []:
        rows.append({
            "id": new_id(),
            "barn_id": barn_id,
            "handoff_report_id": record["id"],
            "link_type": "signoff",
            "user_id": signoff_user_id,
            "created_at": now,
            "created_by_user_id": user["id"],
        })
    for row in rows:
        await db.shift_handoff_links.insert_one(row)
    if old_ids:
        await db.shift_handoff_links.delete_many({"barn_id": barn_id, "handoff_report_id": record["id"], "id": {"$in": old_ids}})


def _minutes(value: Any) -> Optional[int]:
    try:
        parsed = datetime.strptime(str(value or "").strip(), "%H:%M")
    except ValueError:
        return None
    return parsed.hour * 60 + parsed.minute


def _overlaps(a_start: Optional[int], a_end: Optional[int], b_start: Optional[int], b_end: Optional[int]) -> bool:
    if None in (a_start, a_end, b_start, b_end):
        return False
    return int(a_start) < int(b_end) and int(b_start) < int(a_end)


def _allowed_overlap_mode(value: Any) -> bool:
    return str(value or "").strip().lower() in {
        "group_lesson",
        "trainer_authorized_overlap",
        "buffer_window",
        "tack_up",
        "warm_up",
        "cool_down",
        "shared_arena",
    }


def _capacity_breached(data: Dict[str, Any]) -> bool:
    try:
        count = int(data.get("capacity_count") or data.get("participant_count") or 0)
        limit = int(data.get("capacity_limit") or data.get("arena_capacity") or 0)
    except (TypeError, ValueError):
        return False
    return bool(limit and count > limit)


def _arena_count(data: Dict[str, Any], primary: str, alternate: str) -> Optional[int]:
    value = data.get(primary)
    if value is None:
        value = data.get(alternate)
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().isdigit():
        try:
            value = int(value.strip())
        except ValueError:
            return None
    return value if isinstance(value, int) and value >= 0 else None


def _arena_peak_capacity(data, overlapping_rows, start, end):
    """Count only simultaneous occupancy inside the proposed half-open interval.

    The caller still owns authorization/overlap overrides. This is a conflict
    calculation, not an atomic reservation or a new capacity policy.
    """
    limits = [_arena_count(row, "capacity_limit", "arena_capacity")
              for row in [data, *(r.get("data") or {} for r in overlapping_rows)]]
    limits = [limit for limit in limits if limit]
    if not limits:
        return None
    limit = min(limits)
    unknown = False
    events = {}
    intervals = [(data, start, end)] + [
        (row.get("data") or {}, max(start, _minutes((row.get("data") or {}).get("start_time"))),
         min(end, _minutes((row.get("data") or {}).get("end_time"))))
        for row in overlapping_rows
    ] if start is not None and end is not None and start < end else []
    if not intervals:
        unknown = True
    for row, begins, ends in intervals:
        count = _arena_count(row, "capacity_count", "participant_count")
        if count is None:
            unknown = True
            continue
        events[begins] = events.get(begins, 0) + count
        events[ends] = events.get(ends, 0) - count
    current = peak = 0
    for minute in sorted(events):
        # Summing deltas at a boundary releases endings before counting starts;
        # adjacent reservations therefore never count as simultaneous work.
        current += events[minute]
        peak = max(peak, current)
    return {"limit": limit, "peak_count": peak, "unknown_count": unknown,
            "requires_review": unknown or peak > limit}


def _classify_arena_conflicts(data: Dict[str, Any], existing_records: List[Dict[str, Any]], *, exclude_record_id=None) -> Dict[str, Any]:
    start = _minutes(data.get("start_time"))
    end = _minutes(data.get("end_time"))
    # FF-19-R001/R004, behind FACILITY_FEATURES=arena_holds: a booking whose
    # times cannot be read is not "clear", and "shared" with no capacity is
    # not unlimited. A hold is a 409 that only a conflict override reason
    # passes, so legacy untimed blocks must be fixed before the switch is on.
    from core import facility_features
    holds = facility_features.enabled("arena_holds")
    times_unknown = holds and (start is None or end is None or start >= end)
    overlaps = []
    overlapping_rows = []
    for row in existing_records:
        row_data = row.get("data") or {}
        if ((exclude_record_id is not None and row.get("id") == exclude_record_id)
                or row.get("archived_at")
                or str(row.get("status") or "").lower() in {"cancelled", "canceled", "declined", "rejected"}
                or str(row_data.get("status") or "").lower() in {"cancelled", "canceled", "declined", "rejected"}):
            continue
        if row_data.get("date") != data.get("date"):
            continue
        if str(row_data.get("arena_name") or "").strip().lower() != str(data.get("arena_name") or "").strip().lower():
            continue
        row_start, row_end = _minutes(row_data.get("start_time")), _minutes(row_data.get("end_time"))
        row_unknown = holds and (row_start is None or row_end is None or row_start >= row_end)
        if row_unknown:
            # Same arena, same day, unreadable times: it may overlap, so it is shown.
            overlaps.append({"id": row.get("id"), "title": row_data.get("title"), "status": row_data.get("status"),
                             "times_unknown": True})
        elif _overlaps(start, end, row_start, row_end):
            overlaps.append({"id": row.get("id"), "title": row_data.get("title"), "status": row_data.get("status")})
            overlapping_rows.append(row)

    allowed_overlap = _allowed_overlap_mode(data.get("booking_mode") or data.get("overlap_policy"))
    capacity = _arena_peak_capacity(data, overlapping_rows, start, end)
    capacity_breached = _capacity_breached(data) or bool(capacity and capacity["requires_review"])
    capacity_details = {"capacity": capacity} if capacity else {}
    override_reason = str(data.get("conflict_override_reason") or "").strip()

    # FF-19-R001: "shared" with no capacity configured anywhere is not a
    # licence for unlimited overlap; the limit is unknown, so it is held.
    mode = str(data.get("booking_mode") or data.get("overlap_policy") or "").strip().lower()
    capacity_unconfigured = holds and mode == "shared_arena" and bool(overlapping_rows) and capacity is None
    if not overlaps and not capacity_breached and not times_unknown:
        return {"state": "clear", "overlaps": [], "requires_review": False, **capacity_details}
    if override_reason:
        return {
            "state": "override_accepted",
            "overlaps": overlaps,
            "requires_review": False,
            "override_reason": override_reason[:500],
            **capacity_details,
        }
    unknown_overlap = times_unknown or any(o.get("times_unknown") for o in overlaps)
    if allowed_overlap and not capacity_breached and not capacity_unconfigured and not unknown_overlap:
        return {"state": "allowed_overlap", "overlaps": overlaps, "requires_review": False, **capacity_details}
    reason = ("times_unknown" if unknown_overlap else "capacity_not_configured" if capacity_unconfigured
              else "exclusive_or_capacity_conflict")
    return {
        "state": "review_required",
        "overlaps": overlaps,
        "requires_review": True,
        "reason": reason,
        **capacity_details,
    }


# FF-10-R010: the Health Care Logs stores. A status change or archive names the version the person read, so a
# change someone else saved in between is shown to them instead of being overwritten.
CARE_RECORD_VERSION_MODULES = frozenset({"farrier-history", "medication-logs", "injury-tracking"})
CARE_RECORD_VERSIONS_ENV = "CARE_RECORD_VERSIONS_ENABLED"


def _care_record_versions_on() -> bool:
    import os
    return str(os.environ.get(CARE_RECORD_VERSIONS_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


def _versions_required(module_key: str) -> bool:
    """FF-25-R010, behind FACILITY_FEATURES=equipment_versions: an equipment
    edit or archive must name the version it read, so two people changing
    the same item cannot silently overwrite each other."""
    from core import facility_features
    # FF-18-R010, behind FACILITY_FEATURES=locations: stall-map and pasture writes too.
    # FF-10-R010, behind CARE_RECORD_VERSIONS_ENABLED: farrier, medication-log and injury writes too.
    return ((module_key == "equipment" and facility_features.enabled("equipment_versions"))
            or (module_key in {"stall-map", "pasture-schedule"} and facility_features.enabled("locations"))
            or (module_key in CARE_RECORD_VERSION_MODULES and _care_record_versions_on()))


# The workspace editor's pages whose save reads only, until it marks request.state.editor_write_started: every step of
# update_record and archive_record before that mark returns early or reads for these modules. A refusal there releases
# the person's held action (core/editor_commands.ModuleActionNotApplied). Check those steps before adding a module.
# After the mark, only two refusals release it, because each proves nothing of the action is saved: the conditional
# write matched nothing (commands.FieldConflict) and the archive was put back whole (tack_loans.ArchiveUndone).
# So no step after the item's own write in _update_record or _archive_record may raise FieldConflict (a second
# cas_fields there would): the item would be saved and the person told that nothing was.
SAVES_THAT_MARK_THEIR_WRITE = frozenset({"arena-schedule", "equipment"})


MEDICATION_LOG_MODULE = "medication-logs"
# FF-10-R003 / C59: a Health Care Logs entry is a dose record once it carries an outcome; before that it is a plan.
MEDICATION_LOG_OUTCOMES = frozenset({"administered", "missed", "held"})


MEDICATION_LOG_STATUSES = frozenset({"scheduled"}) | MEDICATION_LOG_OUTCOMES


def _check_medication_log_horse_name(module_key: str, sent: Dict[str, Any]) -> None:
    """A Health Care Logs record names its horse in text. A list or an object would match no horse by name, so the
    urgent hold and the fence could not read it (the lead, 15 Nov 2026): refused."""
    name = sent.get("horse_name") if isinstance(sent, dict) else None
    if module_key == MEDICATION_LOG_MODULE and name is not None and not isinstance(name, str):
        raise HTTPException(422, "The horse's name must be text")


def _check_medication_log_status(module_key: str, sent: Dict[str, Any]) -> None:
    """A status a request sends must be one of the four, exactly: another word would never count as a dose record."""
    status = sent.get("status") if isinstance(sent, dict) else None
    if module_key == MEDICATION_LOG_MODULE and "status" in sent and (
            not isinstance(status, str) or status not in MEDICATION_LOG_STATUSES):
        raise HTTPException(422, "Medication log status must be scheduled, administered, missed or held")


def _export_provenance_on() -> bool:
    from core import finance_features
    return finance_features.enabled(finance_features.EXPORT_PROVENANCE)


def _expense_corrections_on() -> bool:
    from core import finance_features
    return finance_features.enabled(finance_features.EXPENSE_CORRECTIONS)


def _is_dose_record(module_key: str, data: Any) -> bool:
    return (module_key == MEDICATION_LOG_MODULE and isinstance(data, dict)
            and str(data.get("status") or "").strip().lower() in MEDICATION_LOG_OUTCOMES)


def _was_dose_record(module_key: str, existing: Dict[str, Any]) -> bool:
    """A record stays a dose record once it was one: setting it back to a plan never frees it from C59."""
    return module_key == MEDICATION_LOG_MODULE and (
        _is_dose_record(module_key, existing.get("data"))
        or any(existing.get(key) for key in ("recorded_by", "recorded_at", "corrections")))


async def _meet_the_dose_hold(db, user: Dict[str, Any], barn_id: str, module_key: str, data: Dict[str, Any],
                              existing: Optional[Dict[str, Any]] = None) -> None:
    """C65 (the lead, 15 Nov 2026): recording a Health Care Logs dose as administered, by creating it that way or by
    changing a record that was not, meets the urgent-instruction hold exactly as marking its task done would (409
    ``instruction_review_required``). The horse is found by ``health_module_fence.horses_named_by``, before and after
    the change, so renaming the record within one change never releases one. A dose not given (missed, held), a plan, and an edit of a
    dose already given are not held, unless the edit points it at another horse, which is held on that horse. The administered time is typed, not a device's report, so it excuses nothing."""
    if module_key != MEDICATION_LOG_MODULE:
        return
    from core import care_instruction_reviews as cir
    status = lambda row: str(((row or {}).get("data") or {}).get("status") or "").strip().lower()
    if not cir.enabled() or status({"data": data}) != "administered":
        return
    top = {k: (existing or {}).get(k) for k in ("horse_id", "horse_ids")}
    given_before = status(existing) == "administered"
    owed: List[Set[str]] = []

    async def fallback() -> Set[str]:   # every horse here that could hold this worker, read once per request
        if not owed:
            owed.append(set(await cir.urgent_horses_of(db, barn_id, user.get("id"))))
        return owed[0]
    renamed = not existing or not health_fence.same_name((existing.get("data") or {}).get("horse_name"), data.get("horse_name"))
    # Decided on the name and a server id alone: a client id naming no horse can't stand in for a match (CodeRabbit).
    ids = await health_fence.horses_named_by(db, barn_id, {**top, "data": data}, client_ids=False)
    if not ids and (not given_before or renamed):
        # A name that matches no horse fails closed (the lead): every horse here that could hold this worker. A dose
        # already given only meets it when its name is changed, since otherwise the edit points it at no new horse.
        ids = set(await fallback())
    ids |= health_fence.client_horse_ids(data)
    # Decided on the stored name and server id alone too: the stored record's client id can't stand in for a match.
    before = await health_fence.horses_named_by(db, barn_id, existing, client_ids=False) if existing else set()
    if existing and not given_before and not before:
        # The stored name matched no horse either, so it could be any horse that holds this worker: becoming a dose
        # given meets them all, whatever the new name says (CodeRabbit on #1509). A dose already given is left out:
        # taking an uncertain set away below could release a horse that holds them.
        before = set(await fallback())
    if existing:
        before |= health_fence.client_horse_ids(existing.get("data"))
    # A dose already given is held only on a horse the edit points it at (the independent review, 15 Nov 2026): it is
    # then a dose given on that horse. Otherwise the horses before and after the change both count.
    ids = ids - before if given_before else ids | before
    if not ids:
        return
    try:
        await cir.require_reviewed(db, user, barn_id, sorted(ids), "done")
    except HTTPException as refusal:   # a dose, not a task: the same hold in words true of a dose
        detail = refusal.detail if isinstance(refusal.detail, dict) else {}
        if refusal.status_code == 409 and detail.get("code") == "instruction_review_required":
            raise HTTPException(409, {**detail, "message": cir.DOSE_HOLD_MESSAGE}) from None
        raise


def _changed_keys(previous: Dict[str, Any], data: Dict[str, Any]) -> List[str]:
    """Keys whose value or presence differs: a key added as null is a change."""
    return sorted(key for key in set(previous) | set(data)
                  if (key in previous) != (key in data) or previous.get(key) != data.get(key))


def _update_metadata(body, conflict, dose_fields, expense_fields, clinical_fields) -> Dict[str, Any]:
    """The metadata of a record_updated audit row."""
    return {
        "updated_fields": sorted(body.data.keys()),
        **({"conflict_state": conflict["state"]} if conflict else {}),
        **({"correction_reason": dose_fields["corrections"][-1]["reason"]}
           if dose_fields and dose_fields.get("corrections") else {}),
        **({"correction_reason": expense_fields["corrections"][-1]["reason"]}
           if expense_fields and expense_fields.get("corrections") else {}),
        **({"correction_reason": clinical_fields["corrections"][-1]["reason"]}
           if clinical_fields and clinical_fields.get("corrections") else {}),
    }


def _dose_correction(module_key: str, existing: Dict[str, Any], data: Dict[str, Any], user: Dict[str, Any],
                     reason: Optional[str], *, now: str) -> Optional[Dict[str, Any]]:
    """The fields a Health Care Logs change adds (C59). A dose record changes only by its recorder within 24 hours, or
    by barn management, with a reason, and keeps what it held before; a plan becoming a dose record says who recorded
    it and when. ``None`` for any other module."""
    if module_key != MEDICATION_LOG_MODULE:
        return None
    from core import dose_corrections
    previous = existing.get("data") or {}
    changed = _changed_keys(previous, data)
    if not changed:
        return {}   # the route writes nothing
    if _was_dose_record(module_key, existing):
        dose_corrections.require_corrector(user, recorded_by=existing.get("recorded_by"),
                                           recorded_at=existing.get("recorded_at"))
        why = dose_corrections.require_reason(reason)
        entry = dose_corrections.entry(previous, data, user, action="corrected", reason=why, at=now, keys=changed)
        return {"corrections": [*(existing.get("corrections") or []), entry]}
    if _is_dose_record(module_key, data):   # first recorded now; a recorder once stamped is never replaced
        return {"recorded_by": user["id"], "recorded_at": now}
    return {}


async def _expected_record_version(db, user, module_key: str, request: Request, existing: Dict[str, Any]) -> Optional[str]:
    from core import onboarding_commands as commands
    expected = getattr(request.state, "editor_record_version", None)
    if _versions_required(module_key):
        # Only a write to a versioned module with its switch on reads If-Match: the bare
        # version, or a quoted / weak ETag form of it.
        raw = (request.headers.get("if-match") or "").strip()
        if raw.startswith("W/"):
            raw = raw[2:]
        expected = expected or raw.strip('"') or None
        if not expected:
            raise HTTPException(428, {"code": "record_version_required",
                                      "message": "Name the version you read (If-Match) before changing this item."})
        if commands.version(existing) != expected:
            if module_key in CARE_RECORD_VERSION_MODULES:
                # The conflict includes the stored record. Check the current read scope before returning it.
                mod = _module_for(module_key)
                _require_module_permission(user, mod)
                barn_scope.require_barn_staff(user, "Permission denied")
                await module_reach.require_reach(db, user, mod, existing["barn_id"], existing)
            raise HTTPException(409, {"code": "record_changed", "message": "This item changed. Review the current record.",
                                      "current": {**_clean_doc(existing), "record_version": commands.version(existing)}})
    return expected


def _base_doc(*, user: dict, new_id, data: Dict[str, Any], barn_id: str = DEFAULT_BARN_ID) -> Dict[str, Any]:
    now = _now_iso()
    return {
        "id": new_id(),
        "barn_id": user.get("barn_id") or barn_id,
        "data": data,
        "created_at": now,
        "updated_at": now,
        "created_by": user["id"],
        "updated_by": user["id"],
    }


def _safe_filename(value: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", value.strip()).strip("-").lower()
    return name or "equinesync-report"


def _matches_report_filters(record: Dict[str, Any], filters: Dict[str, Any]) -> bool:
    data = record.get("data") or {}
    for key, expected in filters.items():
        actual = record.get(key, data.get(key))
        if isinstance(expected, list):
            if actual not in expected:
                return False
        elif str(actual).lower() != str(expected).lower():
                return False
    return True


def _parse_datetime(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _entry_hours(data: Dict[str, Any]) -> Dict[str, Any]:
    """FF-22-R002: hours derived from one time entry, with why there are none.

    ``open`` has no clock-out yet; ``invalid`` has a time that cannot be read,
    an end at or before the start, or an unreadable break. Neither is zero
    hours, and both are counted separately rather than folded into totals.
    These are derived hours, not approved payroll: no paid-break, rounding,
    overtime or pay-period rule is applied (none is adopted).
    """
    start = _parse_datetime(data.get("clock_in"))
    if not data.get("clock_out"):
        return {"hours": None, "state": "open" if start else "invalid"}
    end = _parse_datetime(data.get("clock_out"))
    if not start or not end or end <= start:
        return {"hours": None, "state": "invalid"}
    raw_break = data.get("break_minutes")
    try:
        break_minutes = float(raw_break) if raw_break not in (None, "") else 0.0
    except (TypeError, ValueError):
        return {"hours": None, "state": "invalid"}
    worked = ((end - start).total_seconds() / 3600) - (break_minutes / 60)
    if not math.isfinite(break_minutes) or break_minutes < 0 or worked < 0:  # NaN passes both comparisons
        return {"hours": None, "state": "invalid"}
    return {"hours": round(worked, 2), "state": "complete"}


def _payroll_hours(data: Dict[str, Any]) -> float:
    start = _parse_datetime(data.get("clock_in"))
    end = _parse_datetime(data.get("clock_out"))
    if not start or not end or end <= start:
        return 0.0
    try:
        break_minutes = float(data.get("break_minutes") or 0)
    except (TypeError, ValueError):
        break_minutes = 0.0
    return round(max(0.0, ((end - start).total_seconds() / 3600) - (break_minutes / 60)), 2)


def _ics_escape(value: Any) -> str:
    text = str(value or "")
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


def _calendar_stamp(value: Optional[str], *, all_day: bool = False, default_hours: int = 1) -> Dict[str, Any]:
    parsed = _parse_datetime(value)
    if parsed:
        if all_day:
            return {
                "start": parsed.date().isoformat(),
                "end": (parsed.date() + timedelta(days=1)).isoformat(),
                "ics_start": parsed.strftime("%Y%m%d"),
                "ics_end": (parsed + timedelta(days=1)).strftime("%Y%m%d"),
                "all_day": True,
            }
        end = parsed + timedelta(hours=default_hours)
        return {
            "start": parsed.isoformat(),
            "end": end.isoformat(),
            "ics_start": parsed.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
            "ics_end": end.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
            "all_day": False,
        }
    if value:
        safe_date = str(value)[:10]
        try:
            date_value = datetime.fromisoformat(safe_date).date()
        except ValueError:
            date_value = datetime.now(timezone.utc).date()
        return {
            "start": date_value.isoformat(),
            "end": (date_value + timedelta(days=1)).isoformat(),
            "ics_start": date_value.strftime("%Y%m%d"),
            "ics_end": (date_value + timedelta(days=1)).strftime("%Y%m%d"),
            "all_day": True,
        }
    now = datetime.now(timezone.utc)
    return {
        "start": now.isoformat(),
        "end": (now + timedelta(hours=default_hours)).isoformat(),
        "ics_start": now.strftime("%Y%m%dT%H%M%SZ"),
        "ics_end": (now + timedelta(hours=default_hours)).strftime("%Y%m%dT%H%M%SZ"),
        "all_day": False,
    }


def _calendar_event(*, source: str, record: Dict[str, Any], title: str, start: Optional[str], end: Optional[str] = None, all_day: bool = False, description: str = "") -> Dict[str, Any]:
    stamp = _calendar_stamp(start, all_day=all_day)
    if end:
        end_stamp = _calendar_stamp(end, all_day=all_day)
        stamp["end"] = end_stamp["end"] if all_day else end_stamp["start"]
        stamp["ics_end"] = end_stamp["ics_end"] if all_day else end_stamp["ics_start"]
    return {
        "uid": f"{source}-{record.get('id') or _safe_filename(title)}@equinesync.local",
        "source": source,
        "record_id": record.get("id"),
        "title": title,
        "description": description,
        **stamp,
    }


# FF-40-R003: the calendar export is one-way. Nothing reads a calendar back and
# there is no two-way sync, so the export says exactly that.
CALENDAR_EXPORT_DIRECTION = (
    "One-way export: import this .ics file into your calendar. Changes made in your "
    "calendar do not come back to EquineSync, and later changes here need a new export."
)


def _events_to_ics(events: List[Dict[str, Any]]) -> str:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//EquineSync//Backlog Calendar Export//EN",
        "CALSCALE:GREGORIAN",
    ]
    generated = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for event in events:
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:{_ics_escape(event.get('uid'))}",
            f"DTSTAMP:{generated}",
            f"SUMMARY:{_ics_escape(event.get('title'))}",
        ])
        if event.get("all_day"):
            lines.append(f"DTSTART;VALUE=DATE:{event.get('ics_start')}")
            lines.append(f"DTEND;VALUE=DATE:{event.get('ics_end')}")
        else:
            lines.append(f"DTSTART:{event.get('ics_start')}")
            lines.append(f"DTEND:{event.get('ics_end')}")
        if event.get("description"):
            lines.append(f"DESCRIPTION:{_ics_escape(event.get('description'))}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


def _accounting_amount(value: Any) -> str:
    try:
        return f"{float(value or 0):.2f}"
    except (TypeError, ValueError):
        return "0.00"


def _accounting_label(value: Any) -> str:
    return str(value or "uncategorized").replace("_", " ").strip() or "uncategorized"


def _push_payload(*, source: str, record: Dict[str, Any], title: str, body: str, audience: str, metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    clean_title = str(title or "EquineSync update").strip()[:80]
    clean_body = str(body or "Open EquineSync for the latest update.").strip()[:180]
    return {
        "source": source,
        "record_id": record.get("id"),
        "title": clean_title,
        "body": clean_body,
        "audience": str(audience or "custom").replace("_", " "),
        "delivery_status": "preview_only",
        "metadata": metadata or {},
    }


def _split_horse_names(value: Any) -> List[str]:
    return [name.strip() for name in str(value or "").replace("\n", ",").split(",") if name.strip()]


def _share_state(share: Dict[str, Any], *, owner_view: bool) -> Dict[str, Any]:
    enabled = bool((share or {}).get("enabled"))
    return {
        "enabled": enabled,
        "state": "published" if enabled else "private",
        "audience": "owner_parent" if owner_view else "staff",
        "source": "barn_admin_share_setting",
    }


def _share_payload(share: Dict[str, Any], *, owner_view: bool) -> Dict[str, Any]:
    if not owner_view:
        return dict(share or {})
    return {
        "id": (share or {}).get("id"),
        "enabled": bool((share or {}).get("enabled")),
        "title": (share or {}).get("title") or "",
        "note": (share or {}).get("note") or "",
        "share_path": (share or {}).get("share_path") or "",
        "updated_at": (share or {}).get("updated_at"),
    }


def _location_board_payload(*, share: Dict[str, Any], stalls: List[Dict[str, Any]], pastures: List[Dict[str, Any]], owner_view: bool = False,
                            visible_horse_names: Optional[Set[str]] = None, ids: Any = None,
                            visible_horse_ids: Optional[Set[str]] = None, apart: bool = True) -> Dict[str, Any]:
    """visible_horse_names: for an owner view, the normalized names of the
    reader's own horses (FD-2026-09-09-24: owners see what they are granted,
    not the whole barn). None leaves every horse visible (staff).

    ids (FF-18-R003): a core.location_ids.Index. Each row's horse is then matched
    by id (core.location_ids: a stored id, else a name exactly one current horse
    goes by), an owner sees the rows whose horse is in visible_horse_ids, a row
    tied to no one horse is shown to no owner, and staff see such a row marked
    name_shared when more than one horse goes by its name. apart
    (FACILITY_FEATURES=location_ids): staff also see two horses of the same name
    apart, and rows carry their horse ids."""
    from core import location_ids

    def visible(name: Any, hid: Optional[str] = None) -> bool:
        if ids is not None and visible_horse_ids is not None:
            return hid is not None and hid in visible_horse_ids
        return visible_horse_names is None or str(name or "").strip().lower() in visible_horse_names

    def place_key(name: Any, hid: Optional[str]) -> str:
        return f"id:{hid}" if hid and ids is not None and apart else str(name).strip().lower()

    def matched(row: Dict[str, Any], name: Any, hid: Optional[str]) -> Dict[str, Any]:
        if ids is None:
            return row
        if apart:
            row["horse_id"] = hid
        if not owner_view and hid is None and ids.shared(name):
            row["name_shared"] = True  # more than one horse of the barn goes by this name: not matched to either
        return row

    stall_rows = []
    horse_locations: Dict[str, Dict[str, Any]] = {}
    for record in stalls:
        data = record.get("data") or {}
        hid = location_ids.stall_horse(record, ids) if ids is not None else None
        if not visible(data.get("horse_name"), hid):
            continue
        row = {
            "id": record.get("id"),
            "horse_name": data.get("horse_name") or "",
            "location_type": "stall",
            "stall_id": data.get("stall_id") or "",
            "barn_area": data.get("barn_area") or "",
            "row": data.get("row"),
            "column": data.get("column"),
            "status": data.get("status") or "occupied",
        }
        if not owner_view:
            row["notes"] = data.get("notes") or ""
        stall_rows.append(matched(row, row["horse_name"], hid))
        if row["horse_name"]:
            horse_locations[place_key(row["horse_name"], hid)] = row

    pasture_rows = []
    for record in pastures:
        data = record.get("data") or {}
        names = _split_horse_names(data.get("horse_names"))
        named = list(zip(names, location_ids.pasture_horses(record, names, ids) if ids is not None else [None] * len(names)))
        named = [(name, hid) for name, hid in named if visible(name, hid)]
        horses = [name for name, _ in named]
        if (visible_horse_names is not None or visible_horse_ids is not None) and not horses:
            continue
        row = {
            "id": record.get("id"),
            "location_type": "pasture",
            "pasture": data.get("pasture") or "",
            "group_name": data.get("group_name") or "",
            "horse_names": horses,
            "start_time": data.get("start_time") or "",
            "end_time": data.get("end_time") or "",
            "status": data.get("status") or "planned",
        }
        if not owner_view:
            row["weather_rule"] = data.get("weather_rule") or ""
        if ids is not None and apart:
            row["horse_ids"] = [hid for _, hid in named]
        pasture_rows.append(row)
        for horse_name, hid in named:
            if row["status"] not in ("active", "planned", "weather_hold"):
                continue
            turnout = {
                "horse_name": horse_name,
                "location_type": "pasture",
                "pasture": row["pasture"],
                "group_name": row["group_name"],
                "start_time": row["start_time"],
                "end_time": row["end_time"],
                "status": row["status"],
            }
            matched(turnout, horse_name, hid)
            # FF-18-R003: only a turnout marked active says where the horse is
            # now. A planned or weather-held one is a plan, shown beside the
            # stall assignment rather than replacing it.
            key = place_key(horse_name, hid)
            current = horse_locations.get(key)
            if row["status"] == "active" or current is None:
                kept = ({"planned_turnout": current["planned_turnout"]} if current and current.get("planned_turnout")
                        else {"planned_turnout": {k: v for k, v in current.items() if k != "planned"}}
                        if current and current.get("planned") and row["status"] == "active" else {})
                horse_locations[key] = {**turnout, "planned": row["status"] != "active", **kept}
            else:
                horse_locations[key] = {**current, "planned_turnout": turnout}

    if ids is not None and not owner_view:
        # A name with an unlinked row is marked on its horse entry whichever row the entry shows; a copy, so the
        # linked stall row it may be keeps its own (unmarked) state in the stall list.
        unlinked = {place_key(r.get("horse_name"), None) for r in stall_rows if r.get("name_shared")}
        for key, entry in list(horse_locations.items()):
            if key in unlinked and not entry.get("name_shared"):
                horse_locations[key] = {**entry, "name_shared": True}
    return {
        "share": _share_payload(share, owner_view=owner_view),
        "share_state": _share_state(share, owner_view=owner_view),
        "stalls": sorted(stall_rows, key=lambda item: (str(item.get("barn_area") or ""), str(item.get("stall_id") or ""))),
        "pastures": sorted(pasture_rows, key=lambda item: (str(item.get("pasture") or ""), str(item.get("start_time") or ""))),
        "horse_locations": sorted(horse_locations.values(), key=lambda item: str(item.get("horse_name") or "")),
        "stats": {
            "stalls": len(stall_rows),
            "pasture_blocks": len(pasture_rows),
            "horses_located": len(horse_locations),
        },
        "generated_at": _now_iso(),
    }


def _arena_schedule_payload(*, share: Dict[str, Any], records: List[Dict[str, Any]], owner_view: bool = False) -> Dict[str, Any]:
    owner_titles = {
        "open": "Open",
        "requested": "Requested",
        "reserved": "Reserved",
        "lesson": "Lesson",
        "maintenance": "Maintenance",
    }
    blocks = []
    for record in records:
        data = record.get("data") or {}
        row = {
            "id": record.get("id"),
            "arena_name": data.get("arena_name") or "",
            "title": data.get("title") or "",
            "date": data.get("date") or "",
            "start_time": data.get("start_time") or "",
            "end_time": data.get("end_time") or "",
            "rental_duration": data.get("rental_duration") or "",
            "status": data.get("status") or "open",
            "visibility": data.get("visibility") or "shared_with_owners",
            "horse_name": data.get("horse_name") or "",
            "source_request_id": data.get("source_request_id") or "",
        }
        if owner_view:
            # Keep occupancy without disclosing private titles or associations.
            # The route still owns current barn/share authorization.
            status = data.get("status")
            if (data.get("visibility", "shared_with_owners") != "shared_with_owners"
                    or type(status) is not str or status not in owner_titles):
                status = "unavailable"
            row = {key: row[key] for key in ("id", "arena_name", "date", "start_time", "end_time")}
            row.update(title=owner_titles.get(status, "Unavailable"), status=status)
        else:
            row["owner_name"] = data.get("owner_name") or ""
            row["notes"] = data.get("notes") or ""
            from core import arena_requests
            if arena_requests.enabled():
                row["lesson_id"] = data.get("lesson_id") or ""  # FF-19-R005: staff see which lesson a booking is for
        blocks.append(row)
    blocks = sorted(blocks, key=lambda item: (str(item.get("date") or ""), str(item.get("start_time") or ""), str(item.get("arena_name") or "")))
    return {
        "share": _share_payload(share, owner_view=owner_view),
        "share_state": _share_state(share, owner_view=owner_view),
        "blocks": blocks,
        "stats": {
            "blocks": len(blocks),
            "open": sum(1 for row in blocks if row.get("status") == "open"),
            "reserved": sum(1 for row in blocks if row.get("status") == "reserved"),
            "maintenance": sum(1 for row in blocks if row.get("status") == "maintenance"),
        },
        "generated_at": _now_iso(),
    }


def _qr_preview_matrix(code: str, size: int = 17) -> List[List[bool]]:
    source = code or "EquineSync"
    matrix: List[List[bool]] = []
    for y in range(size):
        row = []
        for x in range(size):
            finder = (
                (x < 5 and y < 5)
                or (x >= size - 5 and y < 5)
                or (x < 5 and y >= size - 5)
            )
            if finder:
                edge = x in (0, 4, size - 5, size - 1) or y in (0, 4, size - 5, size - 1)
                center = (1 <= x % (size - 5) <= 3) and (1 <= y % (size - 5) <= 3)
                row.append(edge or center)
                continue
            char = ord(source[(x + y * size) % len(source)])
            row.append(((char + x * 11 + y * 17) % 5) in (0, 2, 4))
        matrix.append(row)
    return matrix


def _stall_card_svg(data: Dict[str, Any]) -> str:
    horse_name = escape(str(data.get("horse_name") or "Horse"))
    qr_code = escape(str(data.get("qr_code") or "EQSYNC"))
    profile_url = escape(str(data.get("profile_url") or "Open EquineSync profile"))
    stall_location = escape(str(data.get("stall_location") or "Stall TBD"))
    matrix = _qr_preview_matrix(str(data.get("qr_code") or horse_name))
    cell = 10
    qr_origin_x = 210
    qr_origin_y = 92
    modules = []
    for y, row in enumerate(matrix):
        for x, on in enumerate(row):
            if on:
                modules.append(
                    f'<rect x="{qr_origin_x + x * cell}" y="{qr_origin_y + y * cell}" width="{cell}" height="{cell}" fill="#111827"/>'
                )
    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="600" height="360" viewBox="0 0 600 360" role="img" aria-label="EquineSync stall card for {horse_name}">
  <rect width="600" height="360" rx="20" fill="#fbfaf7"/>
  <rect x="20" y="20" width="560" height="320" rx="16" fill="#ffffff" stroke="#d6c7ae" stroke-width="2"/>
  <text x="48" y="70" font-family="Georgia, serif" font-size="22" fill="#7a5a2f" letter-spacing="3">EquineSync</text>
  <text x="48" y="128" font-family="Georgia, serif" font-size="48" fill="#1f2937">{horse_name}</text>
  <text x="50" y="172" font-family="Arial, sans-serif" font-size="18" fill="#6b7280">Stall / location</text>
  <text x="50" y="205" font-family="Arial, sans-serif" font-size="30" font-weight="700" fill="#1f2937">{stall_location}</text>
  <text x="50" y="265" font-family="Arial, sans-serif" font-size="16" fill="#6b7280">Identifier</text>
  <text x="50" y="291" font-family="Arial, sans-serif" font-size="20" font-weight="700" fill="#1f2937">{qr_code}</text>
  <rect x="194" y="76" width="202" height="202" rx="14" fill="#ffffff" stroke="#d1d5db"/>
  {''.join(modules)}
  <text x="210" y="310" font-family="Arial, sans-serif" font-size="14" fill="#6b7280">{profile_url}</text>
  <text x="405" y="112" font-family="Arial, sans-serif" font-size="15" fill="#6b7280">Open this horse's</text>
  <text x="405" y="134" font-family="Arial, sans-serif" font-size="15" fill="#6b7280">EquineSync profile</text>
  <text x="405" y="170" font-family="Arial, sans-serif" font-size="12" fill="#9ca3af">Generated locally.</text>
  <text x="405" y="188" font-family="Arial, sans-serif" font-size="12" fill="#9ca3af">Replace preview grid with</text>
  <text x="405" y="206" font-family="Arial, sans-serif" font-size="12" fill="#9ca3af">a QR encoder when enabled.</text>
</svg>'''


def _clean_doc(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not doc:
        return None
    return {k: v for k, v in doc.items() if k != "_id"}


def _dedupe(values: List[Optional[str]]) -> List[str]:
    seen = set()
    clean_values: List[str] = []
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        clean_values.append(value)
    return clean_values


def _split_user_ids(value: Any) -> List[str]:
    if isinstance(value, list):
        raw_values = value
    else:
        raw_values = str(value or "").replace("\n", ",").split(",")
    return _dedupe([str(item).strip() for item in raw_values if str(item).strip()])


def _normalize_group_message_data(module_key: str, data: Dict[str, Any]) -> Dict[str, Any]:
    if module_key != "group-messaging":
        return data
    normalized = dict(data)
    recipient_ids = _split_user_ids(normalized.get("recipient_user_ids"))
    if recipient_ids:
        normalized["recipient_user_ids"] = recipient_ids
    else:
        normalized.pop("recipient_user_ids", None)
    return normalized


GROUP_MESSAGE_DELIVERY_STATE_HELD = "logged_and_held"


async def _apply_group_message_minor_rules(db, user: Dict[str, Any], module_key: str,
                                           data: Dict[str, Any]) -> Dict[str, Any]:
    """FD-2026-09-09-16 on a Group Messaging custom audience: a recipient
    under 13 (or of unknown age) is replaced by their active guardians, a
    recipient of 13 to 17 keeps their place and their guardians are added;
    the row records what was done. FD-2026-09-09-15: a record marked
    ``sent`` is logged locally and held; the row says so."""
    if module_key != "group-messaging":
        return data
    normalized = dict(data)
    recipient_ids = _split_user_ids(normalized.get("recipient_user_ids"))
    if recipient_ids:
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        resolved = await minor_comms.resolve_minor_recipients(db, barn_id=barn_id, user_ids=recipient_ids)
        # FD-2026-09-20-02: a restricted adult-minor pair is refused before the rule runs.
        from core import minor_contact_restrictions as mcr
        await mcr.enforce_for_sender(db, actor_user=user, resolved=resolved)
        # Founder C47: the sender picked these people, so one who may not message a minor is refused.
        from core import minor_sender_policy
        await minor_sender_policy.require_may_message(db, barn_id=barn_id, user=user,
                                                      minors=minor_sender_policy.minors_among(resolved, user.get("id")))
        recipient_ids, policy = minor_comms.apply_recipient_list_rules(recipient_ids, resolved, drop_withheld_guardians=True)
        normalized["recipient_user_ids"] = recipient_ids
        if policy:
            normalized["minor_recipient_policy"] = policy
        else:
            normalized.pop("minor_recipient_policy", None)
        # FD-2026-09-20-03: the delivery policy per channel sits beside the
        # recipient policy as evidence; the record stays logged_and_held.
        normalized["delivery_recipient_policy"] = await minor_comms.delivery_policy_record(
            db, recipient_user_ids=recipient_ids, source={"kind": "group_message", "id": normalized.get("id")},
            actor_user=user)
    if (normalized.get("status") or "") == "sent":
        normalized["delivery_state"] = GROUP_MESSAGE_DELIVERY_STATE_HELD
    else:
        normalized.pop("delivery_state", None)
    return normalized


def _normalize_digital_form_data(module_key: str, data: Dict[str, Any]) -> Dict[str, Any]:
    if module_key != "forms-signatures":
        return data
    normalized = dict(data)
    provider = str(normalized.get("signature_provider") or "internal").strip() or "internal"
    normalized["signature_provider"] = provider
    if provider == "internal":
        normalized["signature_scope"] = "local_acknowledgement_only"
        normalized["legal_signature_status"] = "not_legal_signature"
    elif provider == "docusign_ready":
        normalized["signature_scope"] = "provider_readiness_only"
        normalized["legal_signature_status"] = "provider_not_sent"
    return normalized


async def _owner_link_ids_for_user(db, user: Dict[str, Any], barn_id: str) -> List[str]:
    user_id = user.get("id")
    if not user_id:
        return []
    owner_docs = await db.owners.find(
        {
            "barn_id": barn_id,
            "$or": [
                {"user_id": user_id},
                {"owner_user_id": user_id},
                {"account_user_id": user_id},
                {"linked_user_id": user_id},
                {"user_ids": user_id},
            ],
        },
        {"_id": 0, "id": 1},
    ).to_list(50)
    return _dedupe([user_id] + [o.get("id") for o in owner_docs])


async def _owned_horse_ids_for_user(db, user: Dict[str, Any], barn_id: str) -> List[str]:
    user_id = user.get("id")
    owner_ids = await _owner_link_ids_for_user(db, user, barn_id)
    if not user_id and not owner_ids:
        return []
    clauses: List[Dict[str, Any]] = []
    if owner_ids:
        clauses.extend([
            {"owner_id": {"$in": owner_ids}},
            {"primary_owner_id": {"$in": owner_ids}},
            {"secondary_owner_ids": {"$in": owner_ids}},
        ])
    if user_id:
        clauses.extend([
            {"owner_user_id": user_id},
            {"owner_user_ids": user_id},
            {"rider_user_id": user_id},
            {"rider_user_ids": user_id},
            fd08.lessee_ids_clause(await fd08.leased_horse_ids(db, user)),  # FD-08, through the lease (FF-07-R004)
        ])
        # A parent reaches a minor owner's horse as a verified guardian, through a link that stands; the horse
        # record's guardian fields alone are not enough (founder B7-5; lead, 1 Nov 2026).
        if str(user.get("role") or "").lower() == "parent":
            from core import care_item_instructions as cii  # read when used: harnesses stub core modules
            guarded = await cii.guardian_horse_ids(db, user, barn_id)
            if guarded:
                clauses.append({"id": {"$in": guarded}})
    horse_docs = await db.horses.find(
        {"barn_id": barn_id, "$or": clauses},
        {"_id": 0, "id": 1},
    ).to_list(500)
    return _dedupe([h.get("id") for h in horse_docs])


def _owner_account_clauses(owner_ids: List[str], user_id: Optional[str]) -> List[Dict[str, Any]]:
    clauses: List[Dict[str, Any]] = []
    if user_id:
        for field in (
            "owner_user_id",
            "payer_user_id",
            "recipient_user_id",
            "data.owner_user_id",
            "data.payer_user_id",
            "data.recipient_user_id",
            "data.shared_user_ids",
        ):
            clauses.append({field: user_id})
    if owner_ids:
        for field in (
            "owner_id",
            "primary_owner_id",
            "payer_owner_id",
            "recipient_owner_id",
            "data.owner_id",
            "data.primary_owner_id",
            "data.payer_owner_id",
            "data.recipient_owner_id",
        ):
            clauses.append({field: {"$in": owner_ids}})
    return clauses


def _owner_announcement_clauses(user: Dict[str, Any]) -> List[Dict[str, Any]]:
    user_id = user.get("id")
    if not user_id:
        return []
    targeted_fields = (
        "data.recipient_user_id",
        "data.recipient_user_ids",
        "data.owner_user_id",
        "data.owner_user_ids",
        "data.guardian_user_id",
        "data.guardian_user_ids",
        "data.parent_user_id",
        "data.parent_user_ids",
    )
    clauses = [{field: user_id} for field in targeted_fields]
    if user.get("role") == "horse_owner" and not user.get("minor_reader"):
        # Founder C47: an announcement to every owner is not addressed with a minor owner's guardian.
        clauses.append({"data.audience": "owners"})
    return clauses


# What an owner or parent reads of an announcement (G-124): what it says, and when. A list, so the recipient list, its
# policies and any key a writer adds to the row later are left off. Staff read the row as stored.
_OWNER_ANNOUNCEMENT_KEYS = ("id", "created_at", "updated_at")
_OWNER_ANNOUNCEMENT_DATA_KEYS = ("subject", "body", "audience", "channel", "status")


def _owner_announcement(row: Dict[str, Any]) -> Dict[str, Any]:
    data = row.get("data") if isinstance(row.get("data"), dict) else {}
    return {**{k: row[k] for k in _OWNER_ANNOUNCEMENT_KEYS if k in row},
            "data": {k: data[k] for k in _OWNER_ANNOUNCEMENT_DATA_KEYS if k in data}}


# FF-31-R006: the fields that name a horse on a record, as core.health_module_fence.ID_FIELDS. Only the singular two
# open a record to the horse's owner, as before; any of them can close one.
_OPENING_HORSE_FIELDS = ("horse_id", "data.horse_id")
_NAMING_HORSE_FIELDS = ("horse_id", "horse_ids", "data.horse_id", "data.horse_ids")
_NO_HORSE = [None, "", []]


def _names_only(field: str, allowed: List[Any]) -> Dict[str, Any]:
    """``field`` is absent, empty, or names only horses in ``allowed``, whether it holds one id or a list."""
    return {"$and": [{field: {"$not": {"$elemMatch": {"$nin": allowed}}}},
                     {"$or": [{field: {"$exists": False}}, {field: {"$type": "array"}}, {field: {"$in": allowed}}]}]}


def _owner_horse_context_clauses(owner_ids: List[str], horse_ids: List[str], user_id: Optional[str]) -> List[Dict[str, Any]]:
    """The ``$or`` alternatives an owner (or parent) reads a horse-context record through.

    FF-31-R006: a record that names a horse is read only while every horse it names is the reader's, so the seller
    of a horse, or anyone named on it, stops reading it once the horse is no longer theirs. The person fields (who a
    record was addressed to, or shared with) open a record that names no horse or only the reader's own horses. As
    in core.health_module_fence, a horse field a client sent can close a row; as before, horse_id and data.horse_id
    also open one to the horse's owners."""
    clauses: List[Dict[str, Any]] = []
    allowed = list(horse_ids) + _NO_HORSE
    person = _owner_account_clauses(owner_ids, user_id)
    if person:
        clauses.append({"$and": [{"$or": person}, *(_names_only(f, allowed) for f in _NAMING_HORSE_FIELDS)]})
    if horse_ids:
        clauses.append({"$and": [{"$or": [{f: {"$in": horse_ids}} for f in _OPENING_HORSE_FIELDS]},
                                 *(_names_only(f, allowed) for f in _NAMING_HORSE_FIELDS)]})
    return clauses


def _staff_shift_clauses(user_id: Optional[str]) -> List[Dict[str, Any]]:
    if not user_id:
        return []
    return [
        {"staff_user_id": user_id},
        {"data.staff_user_id": user_id},
        {"data.staff_user_ids": user_id},
    ]


def _staff_task_clauses(user_id: Optional[str]) -> List[Dict[str, Any]]:
    if not user_id:
        return []
    return [
        {"assigned_user_id": user_id},
        {"assigned_staff_user_id": user_id},
        {"data.assigned_user_id": user_id},
        {"data.assigned_to_user_id": user_id},
        {"data.assigned_staff_user_id": user_id},
        {"data.assigned_user_ids": user_id},
        {"data.assigned_staff_user_ids": user_id},
    ]


def _staff_handoff_clauses(user_id: Optional[str]) -> List[Dict[str, Any]]:
    if not user_id:
        return []
    return [
        {"data.incoming_staff_user_id": user_id},
        {"data.outgoing_staff_user_id": user_id},
        {"data.incoming_staff_user_ids": user_id},
        {"data.outgoing_staff_user_ids": user_id},
    ]


def _staff_time_clock_clauses(user_id: Optional[str]) -> List[Dict[str, Any]]:
    if not user_id:
        return []
    return [
        {"staff_user_id": user_id},
        {"data.staff_user_id": user_id},
    ]


async def _staff_user_lookup(db, user: Dict[str, Any], staff_user_id: Optional[str], *,
                             require_current: bool = True) -> Optional[Dict[str, Any]]:
    if not staff_user_id:
        return None
    fence = {
        "barn_id": user.get("barn_id") or DEFAULT_BARN_ID,
        "role": {"$in": sorted(STAFF_ASSIGNMENT_TARGET_ROLES)},
    } if require_current else {}
    row = await db.users.find_one(
        {"id": staff_user_id, **fence},
        {**PRINCIPAL_STATUS_PROJECTION, "full_name": 1, "email": 1, "role": 1},
    )
    # FF-22-R008: a suspended, pending or ended account takes no new shifts,
    # handoffs or time entries. Its existing records keep their stable id and
    # stay editable (require_current=False), so they can still be closed out,
    # including a guest's clock-in and those of staff whose home barn has moved:
    # the caller only passes False for an id already on a record of this barn.
    if not row or (require_current and not principal_is_current(row)):
        return None
    return {key: row.get(key) for key in ("id", "full_name", "email", "role")}


async def _trainer_user_lookup(db, user: Dict[str, Any], trainer_user_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not trainer_user_id:
        return None
    from core.barn_members import member_rows
    rows = await member_rows(db, user.get("barn_id") or DEFAULT_BARN_ID, {"trainer"}, [trainer_user_id],
                             {"_id": 0, "id": 1, "full_name": 1, "email": 1, "role": 1})
    return rows[0] if rows else None


async def _horse_lookup(db, user: Dict[str, Any], horse_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if not horse_id:
        return None
    return await db.horses.find_one(
        {"id": horse_id, "barn_id": user.get("barn_id") or DEFAULT_BARN_ID},
        {"_id": 0, "id": 1, "name": 1},
    )


RF8_STAFF_IDENTITY_FIELDS: Dict[str, List[tuple[str, str]]] = {
    "staff-scheduling": [("staff_user_id", "staff_name")],
    "staff-tasks": [("assigned_user_id", "assigned_to")],
    "handoff-reports": [("outgoing_staff_user_id", "outgoing_staff"), ("incoming_staff_user_id", "incoming_staff")],
    "time-clock": [("staff_user_id", "staff_name")],
}


async def _normalize_staff_identity_data(
    db,
    user: Dict[str, Any],
    module_key: str,
    data: Dict[str, Any],
    *,
    creating: bool = False,
    previous: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    normalized = dict(data or {})
    identity_fields = RF8_STAFF_IDENTITY_FIELDS.get(module_key, [])

    if creating and identity_fields:
        missing_ids = [id_key for id_key, _ in identity_fields if not normalized.get(id_key)]
        if missing_ids:
            raise HTTPException(422, f"Missing required stable staff id field(s): {', '.join(missing_ids)}")

    for id_key, name_key in identity_fields:
        if creating and normalized.get(name_key) and not normalized.get(id_key):
            raise HTTPException(422, f"{name_key} requires {id_key}")

    async def apply_user_id(id_key: str, name_key: str) -> None:
        staff_user_id = normalized.get(id_key)
        if not staff_user_id:
            return
        # Only a newly named person must be current; an unchanged historical id stays valid.
        unchanged = previous is not None and (previous or {}).get(id_key) == staff_user_id
        staff_user = await _staff_user_lookup(db, user, staff_user_id, require_current=not unchanged)
        if not staff_user:
            raise HTTPException(422, f"Unknown staff user for {id_key}")
        normalized[id_key] = staff_user["id"]
        normalized[name_key] = staff_user.get("full_name") or staff_user.get("email") or staff_user["id"]

    for id_key, name_key in identity_fields:
        await apply_user_id(id_key, name_key)

    return normalized


async def _normalize_training_plan_identity_data(
    db,
    user: Dict[str, Any],
    module_key: str,
    data: Dict[str, Any],
    *,
    creating: bool = False,
    previous: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    normalized = dict(data or {})
    if module_key != "training-plans":
        return normalized

    if creating:
        missing = [key for key in ("horse_id", "trainer_user_id") if not normalized.get(key)]
        if missing:
            raise HTTPException(422, f"Missing required stable training plan field(s): {', '.join(missing)}")

    horse_id = normalized.get("horse_id")
    if horse_id:
        horse = await _horse_lookup(db, user, horse_id)
        if not horse:
            raise HTTPException(422, "Unknown horse for training plan")
        normalized["horse_id"] = horse["id"]
        normalized["horse_name"] = horse.get("name") or horse["id"]

    trainer_user_id = normalized.get("trainer_user_id")
    from core.training_plan_notes import MANAGEMENT_ROLES, plan_holder
    role = (user.get("role") or "").strip().lower()
    manages = role in MANAGEMENT_ROLES  # anyone else with training:write holds it by delegation
    holder = (previous or {}).get("trainer_user_id")
    # A plan another trainer holds isn't taken by naming yourself or clearing them: may_set would then read the new name as
    # its only trainer, and the holder's private notes could reach owners. Moving a plan is management's.
    if role == "trainer":
        if trainer_user_id and trainer_user_id != user.get("id"):
            raise HTTPException(403, "Trainer can only assign their own trainer id")
        if plan_holder(previous or {}) not in (None, "", user.get("id")):
            raise HTTPException(403, "This plan belongs to another trainer. Barn management can move it.")
        trainer_user_id = user.get("id")
        normalized["trainer_user_id"] = trainer_user_id
    elif not manages and previous is None:
        from core.training_programs import _delegated_trainers  # call time: harnesses stub core modules
        if not isinstance(trainer_user_id, str) or trainer_user_id not in await _delegated_trainers(db, user):
            raise HTTPException(403, "A plan can only be created for a trainer who delegated to you.")
    elif not manages and (trainer_user_id or None) != (holder or None):
        raise HTTPException(403, "Barn management can move this plan.")
    if trainer_user_id:
        trainer = await _trainer_user_lookup(db, user, trainer_user_id)
        if trainer:
            normalized["trainer_user_id"] = trainer["id"]
            normalized["trainer_name"] = trainer.get("full_name") or trainer.get("email") or trainer["id"]
        elif previous is not None and previous.get("trainer_user_id") == trainer_user_id and previous.get("horse_id") == horse_id:
            # Only a newly named trainer must be here now: a plan stays editable after its trainer leaves,
            # on its own horse, and keeps the name recorded for them.
            normalized.pop("trainer_name", None)
            if previous.get("trainer_name"):
                normalized["trainer_name"] = previous["trainer_name"]
        else:
            raise HTTPException(422, "Unknown trainer for training plan")
    else:
        # A name with no id behind it isn't typed in, and one whose trainer was cleared goes with them. Only a plan that
        # never had an id keeps the name it was written with.
        normalized.pop("trainer_name", None)
        if previous is not None and not previous.get("trainer_user_id") and previous.get("trainer_name"):
            normalized["trainer_name"] = previous["trainer_name"]

    # With no verified trainer named, the legacy id says who holds a plan, so a request can't write one. It stays until
    # management names a verified trainer, which replaces it.
    normalized.pop("trainer_id", None)
    replaced = manages and trainer_user_id and trainer_user_id != holder
    if previous is not None and previous.get("trainer_id") and not replaced:
        normalized["trainer_id"] = previous["trainer_id"]

    return normalized


def _automation_draft(*, suggestion_type: str, subject: str, summary: str, confidence: float, generated_key: str) -> Dict[str, Any]:
    return {
        "suggestion_type": suggestion_type,
        "subject": subject,
        "summary": summary,
        "confidence": confidence,
        "status": "draft",
        "source": "deterministic_generator",
        "generated_key": generated_key,
    }


async def ensure_backlog_indexes(db):
    for mod in MODULES.values():
        coll = db[mod["collection"]]
        await coll.create_index([("barn_id", 1), ("created_at", -1)])
        await coll.create_index([("barn_id", 1), ("updated_at", -1)])
    await db[BACKLOG_AUDIT_COLLECTION].create_index([("barn_id", 1), ("created_at", -1)])
    await db[BACKLOG_AUDIT_COLLECTION].create_index([("record_id", 1), ("created_at", -1)])
    await db[BACKLOG_LOCATION_SHARE_COLLECTION].create_index([("barn_id", 1)], unique=True)
    await db[BACKLOG_ARENA_SHARE_COLLECTION].create_index([("barn_id", 1)], unique=True)


async def seed_starter_backlog(db, new_id, actor_id: Optional[str] = None):
    """Compatibility hook retained for older imports.

    Launch builds must not create starter backlog records. New barns start empty
    and use onboarding plus module-specific add flows.
    """
    return {"records_created": 0, "skipped": True}


def build_router(*, db, get_current_user, new_id) -> APIRouter:
    from core.quick_add_commands import QuickAddRoute  # receipts for its Quick Add create route(s)
    router = APIRouter(tags=["feature-backlog"], route_class=QuickAddRoute)

    async def write_audit(
        *,
        action: str,
        user: dict,
        collection: str,
        record_id: Optional[str] = None,
        module_key: Optional[str] = None,
        before: Optional[Dict[str, Any]] = None,
        after: Optional[Dict[str, Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        entry_id: Optional[str] = None,
        session: Any = None,
    ):
        """``entry_id`` and ``session``: a correction's row, stored in its transaction under the id its correction
        record names (FF-43-R004 PR 3f)."""
        now = _now_iso()
        await db[BACKLOG_AUDIT_COLLECTION].insert_one({
            "id": entry_id or new_id(),
            "barn_id": user.get("barn_id") or DEFAULT_BARN_ID,
            "action": action,
            "module_key": module_key,
            "collection": collection,
            "record_id": record_id,
            "actor_id": user.get("id"),
            "actor_name": user.get("full_name"),
            "actor_role": user.get("role"),
            "before": _clean_doc(before),
            "after": _clean_doc(after),
            "metadata": metadata or {},
            "created_at": now,
        }, **({"session": session} if session is not None else {}))   # without one, the call is as before

    async def _correction_record(module_key: str, existing: Dict[str, Any], entry: Optional[Dict[str, Any]], user):
        """FF-43-R004 PR 3f: the correction record of an expense correction or a dose record's correction or archive,
        with IDENTITY_FEATURES=audit_context and the kind's own switch on: built from the entry its own history keeps,
        and checked, before anything is written. None with either switch off, or for no correction."""
        if entry is None:
            return None
        if module_key == "expenses":
            from core import expense_corrections
            if not expense_corrections.records_on():
                return None
            return expense_corrections.record_plan(user, existing, entry,
                                                   await expense_corrections.authority(db, user), audit_row_id=new_id())
        if module_key == MEDICATION_LOG_MODULE:
            from core import dose_corrections
            if not dose_corrections.records_on():
                return None
            return dose_corrections.record_plan(
                user, existing, entry, dose_corrections.authority(user, recorded_by=existing.get("recorded_by")),
                audit_row_id=new_id())
        return None

    async def _store_with_record(module_key: str, rows, write_scope: Dict[str, Any], existing: Dict[str, Any],
                                 fields: Dict[str, Any], record: Dict[str, Any], *, read: Dict[str, Any],
                                 audit: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The change, its correction record and the backlog's audit row of it, in one transaction: all or none. The
        audit row is stored under the id the record names (``audit_action_id``) and names the record. Returns the row
        as stored. A stale write raises FieldConflict (409) as before; a store error is answered 503, "wasn't saved",
        or "may have been saved" when the commit's answer was lost."""
        from pymongo.errors import PyMongoError
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern

        from core import corrections as records
        from core import dose_corrections, expense_corrections
        await commands.ensure_identity_index(rows)   # no index can be made inside the transaction
        stored: Dict[str, Any] = {}

        async def execute(session):
            await commands.cas_fields(rows, write_scope, existing, fields, session=session)
            await records.write(db, record, session=session)
            stored["row"] = await rows.find_one(read, {"_id": 0}, session=session)
            named = {"correction_record": {"id": record["id"], "fields": list(record["fields"])}}
            await write_audit(**{**audit, "metadata": {**(audit.get("metadata") or {}), **named}},
                              after=stored["row"], entry_id=record["audit_action_id"], session=session)

        kind = expense_corrections if module_key == "expenses" else dose_corrections
        try:
            async with await db.client.start_session() as session:
                await session.with_transaction(execute, read_concern=ReadConcern("snapshot"),
                                               write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
        except PyMongoError as error:
            raise kind.unsaved_answer(error) from None
        return stored["row"]

    @router.get("/feature-modules")
    async def list_modules(user=Depends(get_current_user)):
        rows = []
        fence = await health_fence.load(db, user, user.get("barn_id") or DEFAULT_BARN_ID)
        for mod in MODULES.values():
            from core.financial_report_projection import financial_read_allowed
            if not can(user, mod["read_permission"]) or (mod["key"] in _FINANCIAL_MODULES and not financial_read_allowed(user)):
                continue
            query = {"barn_id": user.get("barn_id") or DEFAULT_BARN_ID, "archived_at": {"$exists": False}}
            if mod["key"] == automation_access.MODULE:
                query = automation_access.query(user, query)
            if fence:
                query = await fence.scope(db, mod["collection"], query)
            count = await db[mod["collection"]].count_documents(query)
            rows.append({k: v for k, v in mod.items() if k != "collection"} | {"record_count": count})
        return rows

    @router.get(
        "/staff-portal/staff-directory",
        dependencies=[Depends(require_capability("staff:read", get_current_user))],
    )
    async def staff_portal_staff_directory(user=Depends(get_current_user)):
        require_permission(user, "staff:read")
        rows = await db.users.find(
            {
                "barn_id": user.get("barn_id") or DEFAULT_BARN_ID,
                "role": {"$in": sorted(STAFF_ASSIGNMENT_TARGET_ROLES)},
            },
            {**PRINCIPAL_STATUS_PROJECTION, "full_name": 1, "email": 1, "role": 1},
        ).sort("full_name", 1).to_list(500)
        # FF-22-R008: only current accounts are offered for new work.
        return {"items": [{key: row.get(key) for key in ("id", "full_name", "email", "role")}
                          for row in rows if principal_is_current(row)]}

    @router.get("/feature-modules/{module_key}")
    async def get_module(module_key: str, user=Depends(get_current_user)):
        mod = _module_for(module_key)
        _require_module_permission(user, mod)
        # Audit finding 6: this returns the barn's whole collection, so it is
        # the staff surface. Owners and guardians read through /owner-portal/*,
        # care providers through their grants.
        barn_scope.require_barn_staff(user, "Permission denied")
        q = {"barn_id": user.get("barn_id") or DEFAULT_BARN_ID, "archived_at": {"$exists": False}}
        if module_key == automation_access.MODULE:
            q = automation_access.query(user, q)
        q = await health_fence.scoped(db, user, mod["collection"], q, user.get("barn_id") or DEFAULT_BARN_ID)
        records = await db[mod["collection"]].find(q, {"_id": 0}).sort("updated_at", -1).to_list(501 if module_key == "expenses" else 500)
        if module_key == automation_access.MODULE:
            records = automation_access.project(user, records)
        result = {
            "module": {k: v for k, v in mod.items() if k != "collection"},
            "records": ([{**r, "record_version": commands.version(r)} for r in records[:500]]
                        if _versions_required(module_key) else records[:500]),
        }
        if module_key == "expenses":
            result["expense_report"] = _financial_report_summary([], _expense_report_rows(records[:500]),
                as_of=datetime.now(timezone.utc).date(), truncated=len(records) > 500)
            if _export_provenance_on():
                result["export_preview_enabled"] = True
            if _expense_corrections_on():
                result["corrections_enabled"] = True  # FF-36-R005: the screen offers Correct; off, the response is unchanged
        from core import clinical_corrections
        if module_key in clinical_corrections.MODULES and clinical_corrections.enabled():
            # FF-06-R008-A (lead ruling L4): a change is a correction, with a reason, by whoever may make it.
            result["corrections_enabled"] = True
            horses = await clinical_corrections.live_horses(db, user.get("barn_id") or DEFAULT_BARN_ID) \
                if barn_scope.role_of(user) == "trainer" else []
            result["records"] = [{**r, "can_correct": await clinical_corrections.module_refusal(db, user, r, horses=horses)
                                  is None} for r in result["records"]]
        return result

    @router.post("/feature-modules/{module_key}/records")
    async def create_record(module_key: str, body: FeatureRecordIn, user=Depends(get_current_user)):
        mod = _module_for(module_key)
        _require_module_permission(user, mod, "write")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        financial_automation = module_key == automation_access.MODULE and automation_access.require_write(user, body.data)
        data = await _normalize_staff_identity_data(db, user, module_key, body.data, creating=True)
        from core.delegation import ReachUnchecked
        from core.quick_add_commands import refusal_writes_nothing
        async with refusal_writes_nothing():  # it only reads, so a Quick Add claim isn't left held
            data = await _normalize_training_plan_identity_data(db, user, module_key, data, creating=True)
        data = _normalize_group_message_data(module_key, data)
        data = await _apply_group_message_minor_rules(db, user, module_key, data)
        data = _normalize_digital_form_data(module_key, data)
        if module_key == "handoff-reports":
            data = await _check_handoff_change(db, user, _normalize_handoff_report_data(data))
        _validate_record(mod, data)
        # A pure check, so a Quick Add claim isn't left held; nor by the reach check's 503, raised by a read before any write.
        async with refusal_writes_nothing(also=(ReachUnchecked,)):
            _check_medication_log_status(module_key, body.data)
            _check_medication_log_horse_name(module_key, body.data)
            _require_finite_numbers(mod, data)
            await health_fence.check_new(db, user, mod["collection"], barn_id, data)
            # #1780: the delegator's reach too, for every horse the new record may be about
            await module_reach.require_reach(db, user, mod, barn_id, {"data": data})
            await _meet_the_dose_hold(db, user, barn_id, module_key, data)   # writes no record when it refuses
        # FF-18-R004 (turnout_plans): deciding turnout and living locations needs plan authority.
        await turnout_plans.check(db, user, user.get("barn_id") or DEFAULT_BARN_ID, module_key, data)
        conflict = None
        doc = _base_doc(user=user, new_id=new_id, data=data)
        if _is_dose_record(module_key, data):  # C59: who recorded the dose, and when, for its 24 hours to correct it
            doc.update({"recorded_by": user["id"], "recorded_at": doc["created_at"]})
        if module_key == "expenses" and _expense_corrections_on():  # FF-36-R005: who entered it, how, and unreviewed
            from core import expense_corrections
            doc.update(expense_corrections.new_expense_fields(user))
        if module_key == "pasture-schedule" and turnout_plans.enabled():
            # The names stay the record; the resolved ids (None when any name is unknown or
            # shared) let others count by horse (FF-37-R007). Server-derived, never in data.
            horse_ids = await turnout_plans.resolve_horse_ids(db, doc["barn_id"], data.get("horse_names"))
            doc["horse_ids"] = horse_ids
            doc["move_history"] = [turnout_plans.move_entry(None, data, user, horse_ids)]
        if module_key == "stall-map":
            from core import location_ids
            # FF-18-R003: the horse this row names, by id (None when no one current horse goes by the name).
            # Server-derived, outside data, so it holds when the barn later gets another horse of that name.
            doc["horse_id"] = await location_ids.stamp_stall(db, doc["barn_id"], data)
            if doc["data"].get("horse_id") and doc["data"]["horse_id"] != doc["horse_id"]:
                doc["data"].pop("horse_id")  # an id that isn't this row's horse is not kept to be read later
        if financial_automation:doc["financial_context"] = True
        if module_key == "arena-schedule":
            from core import arena_admission
            async with refusal_writes_nothing():  # one transaction that a refusal aborts
                doc = await arena_admission.create(db, doc)
            conflict = doc["data"]["conflict_details"]
        elif module_key == "stall-map" and facility_locations.enabled():
            # FF-18-R006: place status, capacity and one place per horse, inside a fence.
            doc = await facility_locations.save_assignment(db, doc["barn_id"], db[mod["collection"]], doc)
        else:
            await db[mod["collection"]].insert_one(doc)
        clean = _clean_doc(doc)
        from core import turnout_approvals  # C72: owner notices for a direct change written under standing authority
        await turnout_approvals.send_owner_notices(db)
        if module_key == "handoff-reports":
            await _sync_handoff_links(db, new_id=new_id, user=user, record=clean)
        await write_audit(
            action="record_created",
            user=user,
            collection=mod["collection"],
            module_key=module_key,
            record_id=doc["id"],
            after=clean,
            metadata={"conflict_state": conflict["state"]} if conflict else None,
        )
        return clean

    # FF-10-R010 (B11): with CARE_RECORD_VERSIONS_ENABLED, a Health Care Logs write that carries X-Editor-Request-ID
    # is saved at most once; the same request sent again after its answer was lost is answered from its receipt
    # (core/care_record_receipts), and still is once the switch is off. The workspace editor's command calls
    # _update_record and _archive_record directly, under its own receipt.
    def _care_receipt_mode(module_key: str, request: Request) -> Optional[str]:
        # "claim" with the switch on; with it off, only an answer already given is kept ("answered_before").
        if module_key not in CARE_RECORD_VERSION_MODULES or not care_record_receipts.requested(request):
            return None
        return "claim" if _care_record_versions_on() else "answered_before"

    async def _care_record_answered_again(user, mod, record_id: str) -> Dict[str, Any]:
        # The entry as it is now, behind the checks a refused stale write passes before it shows the entry.
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        current = await db[mod["collection"]].find_one({"id": record_id, "barn_id": barn_id}, {"_id": 0})
        fence = await health_fence.for_store(db, user, mod["collection"], barn_id)
        if not current or current.get("archived_at") or (fence and fence.hides(current)):
            raise HTTPException(404, "Current record not found")
        _require_module_permission(user, mod)
        barn_scope.require_barn_staff(user, "Permission denied")
        await module_reach.require_reach(db, user, mod, current["barn_id"], current)
        return current

    @router.patch("/feature-modules/{module_key}/records/{record_id}")
    async def update_record(module_key: str, record_id: str, body: FeatureRecordIn, request: Request,
                            user=Depends(get_current_user)):
        mode = _care_receipt_mode(module_key, request)
        if not mode:
            return await _update_record(module_key, record_id, body, request, user)
        mod = _module_for(module_key)
        _require_module_permission(user, mod, "write")

        async def current():
            return await _care_record_answered_again(user, mod, record_id)

        async def replay(_result):
            return await current()
        kwargs = dict(module_key=module_key, record_id=record_id, action="update", request=request, replay=replay,
                      write=lambda: _update_record(module_key, record_id, body, request, user))
        if mode == "answered_before":
            return await care_record_receipts.answered_before(db, user, current=current, **kwargs)
        return await care_record_receipts.run(db, user, current=current, **kwargs)

    async def _update_record(module_key: str, record_id: str, body: FeatureRecordIn, request: Request, user):
        mod = _module_for(module_key)
        _require_module_permission(user, mod, "write")
        source_query = {"id": record_id, "barn_id": user.get("barn_id") or DEFAULT_BARN_ID}
        if module_key == automation_access.MODULE:source_query = automation_access.query(user, source_query)
        existing = await db[mod["collection"]].find_one(source_query, {"_id": 0})
        if module_key == automation_access.MODULE and existing and not automation_access.visible(user, existing):
            existing = None
        fence = await health_fence.for_store(db, user, mod["collection"], user.get("barn_id") or DEFAULT_BARN_ID)
        if fence and existing and fence.hides(existing):
            existing = None
        if not existing or existing.get("archived_at"):
            raise HTTPException(404, "Current record not found")
        expected = await _expected_record_version(db, user, module_key, request, existing)
        if expected and commands.version(existing) != expected:
            raise HTTPException(409, "The record changed while this action was being submitted.")
        financial_automation = module_key == automation_access.MODULE and automation_access.require_write(
            user, {**(existing.get("data") or {}), **body.data}, existing)
        data = await _normalize_staff_identity_data(db, user, module_key, {**(existing.get("data") or {}), **body.data},
                                                    previous=existing.get("data") or {})
        data = await _normalize_training_plan_identity_data(db, user, module_key, data, previous=existing.get("data") or {})
        data = _normalize_group_message_data(module_key, data)
        data = await _apply_group_message_minor_rules(db, user, module_key, data)
        data = _normalize_digital_form_data(module_key, data)
        if module_key == "handoff-reports":
            data = await _check_handoff_change(db, user, _normalize_handoff_report_data(data),
                                               previous=_normalize_handoff_report_data(existing.get("data") or {}))
        _validate_record(mod, data)
        _check_medication_log_status(module_key, body.data)
        _check_medication_log_horse_name(module_key, body.data)
        _require_finite_numbers(mod, body.data)
        if fence:
            fence.check_change(existing.get("data") or {}, data)
        # #1780: the delegator's reach too, for every horse the record may be about, before the change and after it
        await module_reach.require_reach(db, user, mod, existing["barn_id"], {**existing, "data": data}, before=existing)
        await turnout_plans.check(db, user, existing["barn_id"], module_key, data, previous=existing.get("data") or {})
        now = _now_iso()
        dose_fields = _dose_correction(module_key, existing, data, user, body.reason, now=now)
        if module_key == MEDICATION_LOG_MODULE and not _changed_keys(existing.get("data") or {}, data):
            return existing  # nothing changed: nothing written, nothing to explain
        await _meet_the_dose_hold(db, user, existing["barn_id"], module_key, data, existing)   # before any write
        expense_fields = None
        from core import expense_corrections
        if module_key == "expenses" and (_expense_corrections_on() or expense_corrections.carries_state(existing)):
            # FF-36-R005: a change needs a reason; the first-recorded values and every correction are kept.
            # An expense that already carries that state keeps the rule with the switch off.
            # A correction names the version it was made from, so it never stacks on one the person did not see.
            expense_corrections.require_seen_version(existing, body.seen_updated_at, "correction")
            expense_fields = expense_corrections.correction_fields(existing, data, user, body.reason, now=now)
            if not expense_fields:
                return existing  # nothing changed: nothing written, nothing to explain
        clinical_fields = None
        from core import clinical_corrections
        if module_key in clinical_corrections.MODULES and clinical_corrections.enabled():
            # FF-06-R008-A (lead ruling L4): an Injury & lameness case or a health document is no longer overwritten in
            # place by any health:write holder. A change is a correction by whoever recorded it or manages its care,
            # with a reason, made from the version they saw, and the version it replaces is kept. Off: as before.
            horses = await clinical_corrections.live_horses(db, existing["barn_id"])
            refused = await clinical_corrections.module_refusal(db, user, existing, horses=horses)
            if refused:
                raise HTTPException(403, refused)
            clinical_corrections.require_seen(existing, body.seen_updated_at)
            clinical_fields = clinical_corrections.module_correction_fields(existing, data, user, body.reason, now=now,
                                                                            horses=horses)
            if not clinical_fields:
                return existing  # nothing changed: nothing written, nothing to explain
        conflict = None
        write_scope = {"id": record_id, "barn_id": existing["barn_id"]}
        if module_key == automation_access.MODULE:
            write_scope = automation_access.query(user, write_scope)
        fields = {"data": data, "updated_at": now, "updated_by": user["id"], **(dose_fields or {}), **(expense_fields or {}),
                  **(clinical_fields or {}),
                  **({"financial_context": True} if financial_automation else {})}
        # FF-43-R004 PR 3f: the correction's record, built before anything is written; None with a switch off.
        made = (expense_fields or dose_fields or {}).get("corrections")
        record = await _correction_record(module_key, existing, made[-1] if made else None, user)
        if module_key == "pasture-schedule" and turnout_plans.enabled():
            horse_ids = await turnout_plans.resolve_horse_ids(db, existing["barn_id"], data.get("horse_names"))
            fields["horse_ids"] = horse_ids
            from core.facility_movement_occupancy import roster_evidence
            fields["roster_changes"] = await roster_evidence(db, existing, horse_ids, now, data)
            move = turnout_plans.move_entry(existing.get("data") or {}, data, user, horse_ids)
            if move:  # the actual location history of a carried-out plan
                fields["move_history"] = [*(existing.get("move_history") or []), move][-200:]
        elif module_key == "pasture-schedule":
            if "horse_ids" in existing and data.get("horse_names") != (existing.get("data") or {}).get("horse_names"):
                fields["horse_ids"] = None
            if existing.get("move_history"):
                from core.facility_movement_occupancy import roster_evidence
                fields["roster_changes"] = await roster_evidence(
                    db, existing, fields.get("horse_ids", existing.get("horse_ids")), now, data, tracking=False)
        if module_key == "stall-map":
            from core import location_ids
            before = existing.get("data") or {}
            renamed = location_ids.key(data.get("horse_name")) != location_ids.key(before.get("horse_name"))
            relinked = bool(data.get("horse_id")) and data.get("horse_id") != before.get("horse_id")
            if renamed or relinked or not existing.get("horse_id"):
                # FF-18-R003: matched again only when the row names another horse, the edit names the horse by id,
                # or it had none yet, so a notes edit never drops a horse whose name the barn has since given to a
                # second horse.
                stamped = await location_ids.stamp_stall(db, existing["barn_id"], data)
                if data.get("horse_id") and data["horse_id"] != stamped:
                    # An id that isn't this row's horse is not kept to be read later, and an edit that sends one
                    # neither unlinks the row nor drops the id the row already had.
                    if relinked and not renamed and before.get("horse_id"):
                        data["horse_id"] = before["horse_id"]
                    else:
                        data.pop("horse_id")
                    if relinked and not renamed:
                        stamped = existing.get("horse_id") or await location_ids.stamp_stall(db, existing["barn_id"], data)
                fields["horse_id"] = stamped
        if module_key == "training-plans":
            from core.training_plan_notes import reassignment_reset
            fields.update(reassignment_reset(existing, data, user))
        if module_key == "arena-schedule":
            from core import arena_admission
            updated = await arena_admission.update(db, existing, fields)  # its refusals abort the transaction: nothing saved
            request.state.editor_write_started = True
            conflict = updated["data"]["conflict_details"]
        elif module_key == "stall-map" and facility_locations.enabled():
            request.state.editor_write_started = True
            updated = await facility_locations.update_assignment(db, existing["barn_id"], db[mod["collection"]], existing, fields)
        else:
            request.state.editor_write_started = True
            if record is None:
                await commands.cas_fields(db[mod["collection"]], write_scope, existing, fields)
                updated = await db[mod["collection"]].find_one(source_query, {"_id": 0})
            else:
                updated = await _store_with_record(
                    module_key, db[mod["collection"]], write_scope, existing, fields, record, read=source_query,
                    audit={"action": "record_updated", "user": user, "collection": mod["collection"],
                           "module_key": module_key, "record_id": record_id, "before": existing,
                           "metadata": _update_metadata(body, None, dose_fields, expense_fields, clinical_fields)})
        from core import turnout_approvals  # C72: owner notices for a direct change written under standing authority
        await turnout_approvals.send_owner_notices(db)
        if module_key == automation_access.MODULE and (not updated or not automation_access.visible(user, updated)):
            raise HTTPException(409, "The record changed while this action was being submitted.")
        if module_key == "handoff-reports":
            await _sync_handoff_links(db, new_id=new_id, user=user, record=updated)
        if record is None:   # with a record, its row was written in the record's transaction
            await write_audit(
                action="record_updated",
                user=user,
                collection=mod["collection"],
                module_key=module_key,
                record_id=record_id,
                before=existing,
                after=updated,
                metadata=_update_metadata(body, conflict, dose_fields, expense_fields, clinical_fields),
            )
        return updated

    @router.post("/feature-modules/expenses/records/{record_id}/review")
    async def review_expense(record_id: str, body: ExpenseReviewIn, request: Request, user=Depends(get_current_user)):
        """FF-36-R005: mark the version of an expense the reviewer looked at reviewed. Behind expense_corrections,
        or for an expense that already carries a review status."""
        from core import expense_corrections
        mod = _module_for("expenses")
        _require_module_permission(user, mod, "write")
        barn_scope.require_barn_staff(user, "Permission denied")
        source_query = {"id": record_id, "barn_id": user.get("barn_id") or DEFAULT_BARN_ID}
        existing = await db[mod["collection"]].find_one(source_query, {"_id": 0})
        if not existing or existing.get("archived_at") or not (
                _expense_corrections_on() or expense_corrections.carries_state(existing)):
            raise HTTPException(404, "Current record not found")
        expense_corrections.require_seen_version(existing, body.seen_updated_at)
        expected = await _expected_record_version(db, user, "expenses", request, existing)
        if expected and commands.version(existing) != expected:
            raise HTTPException(409, "The record changed while this action was being submitted.")
        fields = expense_corrections.review_fields(existing, user, now=_now_iso())
        await commands.cas_fields(db[mod["collection"]], {"id": record_id, "barn_id": existing["barn_id"]}, existing, fields)
        updated = await db[mod["collection"]].find_one(source_query, {"_id": 0})
        await write_audit(action="expense_reviewed", user=user, collection=mod["collection"], module_key="expenses",
                          record_id=record_id, before=existing, after=updated,
                          metadata={"correction_count": fields["reviewed_correction_count"]})
        return updated

    @router.delete("/feature-modules/{module_key}/records/{record_id}")
    async def archive_record(module_key: str, record_id: str, request: Request, user=Depends(get_current_user),
                             body: Optional[FeatureArchiveIn] = None):
        mode = _care_receipt_mode(module_key, request)
        if not mode:
            return await _archive_record(module_key, record_id, request, user, body)
        mod = _module_for(module_key)
        _require_module_permission(user, mod, "write")

        async def current():
            return await _care_record_answered_again(user, mod, record_id)

        async def replay(result):
            return {"ok": result["ok"], "archived": result["archived"]}
        kwargs = dict(module_key=module_key, record_id=record_id, action="archive", request=request, replay=replay,
                      write=lambda: _archive_record(module_key, record_id, request, user, body))
        if mode == "answered_before":
            return await care_record_receipts.answered_before(db, user, current=current, **kwargs)
        return await care_record_receipts.run(db, user, current=current, **kwargs)

    async def _archive_record(module_key: str, record_id: str, request: Request, user,
                              body: Optional[FeatureArchiveIn] = None):
        mod = _module_for(module_key)
        _require_module_permission(user, mod, "write")
        source_query = {"id": record_id, "barn_id": user.get("barn_id") or DEFAULT_BARN_ID}
        if module_key == automation_access.MODULE:source_query = automation_access.query(user, source_query)
        existing = await db[mod["collection"]].find_one(source_query, {"_id": 0})
        if module_key == automation_access.MODULE and existing and not automation_access.visible(user, existing):
            existing = None
        fence = await health_fence.for_store(db, user, mod["collection"], user.get("barn_id") or DEFAULT_BARN_ID)
        if fence and existing and fence.hides(existing):
            existing = None
        if not existing or existing.get("archived_at"):
            raise HTTPException(404, "Current record not found")
        expected = await _expected_record_version(db, user, module_key, request, existing)
        if expected and commands.version(existing) != expected:
            raise HTTPException(409, "The record changed while this action was being submitted.")
        # #1780: the delegator's reach too, for every horse the record may be about
        await module_reach.require_reach(db, user, mod, existing["barn_id"], existing)
        from core import clinical_corrections
        if module_key in clinical_corrections.MODULES and clinical_corrections.enabled():
            # FF-06-R008-A: archiving takes a case or a document out of use, so the same people as a correction.
            refused = await clinical_corrections.module_refusal(db, user, existing)
            if refused:
                raise HTTPException(403, refused)
        expense_reason = None
        if module_key == "expenses":
            # FF-36-R005 (founder 12 Nov 2026): a reason for removing an expense is optional but recommended; a reason
            # given is kept with the expense and, through the archived record, in the audit entry. The switch is read
            # once, so the checks below and the write agree.
            from core import expense_corrections
            if _expense_corrections_on():
                # An archive names the version it was made from, as a correction does, so it never removes (or writes
                # a reason against) a version the person did not see.
                expense_corrections.require_seen_version(existing, body.seen_updated_at if body else None, "archive")
                expense_reason = expense_corrections.removal_reason(body.reason if body else None)
            elif expense_corrections.removal_reason(body.reason if body else None):
                # With the switch off a reason would not be kept: refuse, rather than archive and drop what was typed.
                raise HTTPException(409, expense_corrections.REASON_NOT_KEPT)
        write_scope = {"id": record_id, "barn_id": existing["barn_id"]}
        if module_key == automation_access.MODULE:
            write_scope = automation_access.query(user, write_scope)
        await turnout_plans.check(db, user, existing["barn_id"], module_key, existing.get("data") or {},
                                  previous=existing.get("data") or {}, archive=True)
        # FF-25-R004 (tack_loans): an item out on loan stays until its return is recorded.
        await tack_loans.check_archive(db, existing["barn_id"], module_key, record_id)
        if module_key == "training-plans":  # the workspace editor's archive doesn't serve this module
            from core.training_plan_notes import check_archive
            await check_archive(db, user, existing)
        fields = {"archived_at": _now_iso(), "updated_at": _now_iso(), "updated_by": user["id"]}
        if _was_dose_record(module_key, existing):
            # C59: archiving a dose record takes it off the log, so it is a correction: same people, a reason, kept.
            from core import dose_corrections
            dose_corrections.require_corrector(user, recorded_by=existing.get("recorded_by"),
                                               recorded_at=existing.get("recorded_at"))
            why = dose_corrections.require_reason(body.reason if body else None)
            fields["archive_reason"] = why
            fields["corrections"] = [*(existing.get("corrections") or []), dose_corrections.entry(
                existing, fields, user, action="archived", reason=why, at=fields["archived_at"], keys=["archived_at"])]
        if expense_reason:
            fields["archive_reason"] = expense_reason
        # FF-43-R004 PR 3f: a dose record's archive is a correction, so it writes its record; an expense's is not.
        record = await _correction_record(module_key, existing, fields["corrections"][-1], user) \
            if _was_dose_record(module_key, existing) else None
        if module_key == "stall-map" and facility_locations.enabled():
            # FF-18-R006: an assignment ends with a reason; it stays as history.
            fields["ended_reason"] = (getattr(request.state, "editor_end_reason", None)
                                      or facility_locations.end_reason(request))
        if module_key == "arena-schedule":
            from core import arena_admission
            archived = await arena_admission.update(db, existing, fields)  # its refusals abort the transaction: nothing saved
            request.state.editor_write_started = True
        elif record is not None:
            request.state.editor_write_started = True
            archived = await _store_with_record(
                module_key, db[mod["collection"]], write_scope, existing, fields, record, read={"id": record_id},
                audit={"action": "record_archived", "user": user, "collection": mod["collection"],
                       "module_key": module_key, "record_id": record_id, "before": existing})
        else:
            request.state.editor_write_started = True
            await commands.cas_fields(db[mod["collection"]], write_scope, existing, fields)
            await tack_loans.undo_archive_if_on_loan(db, existing, fields, module_key)
            archived = await db[mod["collection"]].find_one({"id": record_id}, {"_id": 0})
        from core import turnout_approvals  # C72: owner notices for a direct change written under standing authority
        await turnout_approvals.send_owner_notices(db)
        if record is None:   # with a record, its row was written in the record's transaction
            await write_audit(
                action="record_archived",
                user=user,
                collection=mod["collection"],
                module_key=module_key,
                record_id=record_id,
                before=existing,
                after=archived,
            )
        return {"ok": True, "archived": True}

    @router.post("/barn-location-share")
    async def update_barn_location_share(body: BarnLocationShareIn, user=Depends(get_current_user)):
        if user.get("role") not in ADMIN_ROLES:
            raise HTTPException(403, "Permission denied")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        existing = await db[BACKLOG_LOCATION_SHARE_COLLECTION].find_one({"barn_id": barn_id}, {"_id": 0})
        now = _now_iso()
        share = {
            "id": existing.get("id") if existing else new_id(),
            "barn_id": barn_id,
            "enabled": body.enabled,
            "title": body.title.strip() or "Barn Location Board",
            "note": body.note or "",
            "share_path": "/barn-locations",
            "created_at": existing.get("created_at") if existing else now,
            "updated_at": now,
            "created_by": existing.get("created_by") if existing else user["id"],
            "updated_by": user["id"],
        }
        await db[BACKLOG_LOCATION_SHARE_COLLECTION].update_one(
            {"barn_id": barn_id},
            {"$set": share},
            upsert=True,
        )
        await write_audit(
            action="barn_location_share_updated",
            user=user,
            collection=BACKLOG_LOCATION_SHARE_COLLECTION,
            record_id=share["id"],
            before=existing,
            after=share,
            metadata={"enabled": share["enabled"]},
        )
        return share

    @router.get("/barn-location-share")
    async def barn_location_share(user=Depends(get_current_user)):
        role = user.get("role")
        # FF-18-R009: a barn owner sees their own facility's board.
        if role not in STAFF_ROLES and role not in ADMIN_ROLES and role not in ("horse_owner", "parent"):
            raise HTTPException(403, "Permission denied")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        share = await db[BACKLOG_LOCATION_SHARE_COLLECTION].find_one({"barn_id": barn_id}, {"_id": 0})
        if not share:
            share = {
                "id": "default",
                "barn_id": barn_id,
                # G1 A14: before the barn publishes, the board is private for
                # every role. (It read enabled for admins, so the admin page
                # said "Live" while owners were refused.)
                "enabled": False,
                "title": "Barn Location Board",
                "note": "",
                "share_path": "/barn-locations",
                "created_at": None,
                "updated_at": None,
            }
        if role in ("horse_owner", "parent") and not share.get("enabled"):
            raise HTTPException(403, "Barn location sharing is not enabled")

        q = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        stalls = await db.stall_assignments.find(q, {"_id": 0}).sort("data.stall_id", 1).to_list(500)
        pastures = await db.pasture_schedules.find(q, {"_id": 0}).sort("data.start_time", 1).to_list(500)
        owner_view = role in ("horse_owner", "parent")
        from core import facility_placements, location_ids
        placements_on = facility_locations.enabled()
        ids = await location_ids.index(db, barn_id, unbounded=True)
        visible_ids = None
        if owner_view:
            visible_ids = await facility_placements.board_horse_ids(db, user, barn_id, ids.ids)
        payload = _location_board_payload(share=share, stalls=stalls, pastures=pastures, owner_view=owner_view,
                                          ids=ids, apart=location_ids.enabled(), visible_horse_ids=visible_ids)
        if placements_on:
            payload["planned_occupancy"] = await facility_placements.board(
                db, user, barn_id, visible_ids if owner_view else ids.ids,
                bool(payload["stalls"] or payload["pastures"]), ids)
        return payload

    @router.post("/arena-schedule-share")
    async def update_arena_schedule_share(body: ArenaScheduleShareIn, user=Depends(get_current_user)):
        if user.get("role") not in ADMIN_ROLES:
            raise HTTPException(403, "Permission denied")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        existing = await db[BACKLOG_ARENA_SHARE_COLLECTION].find_one({"barn_id": barn_id}, {"_id": 0})
        now = _now_iso()
        share = {
            "id": existing.get("id") if existing else new_id(),
            "barn_id": barn_id,
            "enabled": body.enabled,
            "title": body.title.strip() or "Arena Schedule",
            "note": body.note or "",
            "share_path": "/arena-schedule",
            "created_at": existing.get("created_at") if existing else now,
            "updated_at": now,
            "created_by": existing.get("created_by") if existing else user["id"],
            "updated_by": user["id"],
        }
        await db[BACKLOG_ARENA_SHARE_COLLECTION].update_one(
            {"barn_id": barn_id},
            {"$set": share},
            upsert=True,
        )
        await write_audit(
            action="arena_schedule_share_updated",
            user=user,
            collection=BACKLOG_ARENA_SHARE_COLLECTION,
            record_id=share["id"],
            before=existing,
            after=share,
            metadata={"enabled": share["enabled"]},
        )
        return share

    @router.get("/arena-schedule-share")
    async def arena_schedule_share(user=Depends(get_current_user)):
        role = user.get("role")
        # FF-19-R009: a barn owner sees their own facility's schedule.
        if role not in STAFF_ROLES and role not in ADMIN_ROLES and role not in ("horse_owner", "parent"):
            raise HTTPException(403, "Permission denied")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        share = await db[BACKLOG_ARENA_SHARE_COLLECTION].find_one({"barn_id": barn_id}, {"_id": 0})
        if not share:
            share = {
                "id": "default",
                "barn_id": barn_id,
                # G1 A14: before the barn publishes, the board is private for
                # every role. (It read enabled for admins, so the admin page
                # said "Live" while owners were refused.)
                "enabled": False,
                "title": "Arena Schedule",
                "note": "",
                "share_path": "/arena-schedule",
                "created_at": None,
                "updated_at": None,
            }
        owner_view = role in ("horse_owner", "parent")
        if owner_view and not share.get("enabled"):
            raise HTTPException(403, "Arena schedule sharing is not enabled")

        q = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        records = await db.arena_schedule_blocks.find(q, {"_id": 0}).sort([("data.date", 1), ("data.start_time", 1)]).to_list(500)
        payload = _arena_schedule_payload(share=share, records=records, owner_view=owner_view)
        from core import arena_requests
        if arena_requests.enabled() and not owner_view:
            payload["lesson_links"] = True  # FF-19-R005: the page shows booking-to-lesson links
        from core import arena_resources
        if arena_resources.enabled():
            # FF-19-R002: each arena's mode and limit, and the zone its times are in.
            payload.update(await arena_resources.schedule_context(db, barn_id, records))
        return payload

    # RF static source marker: @router.get("/integrations/placeholders")
    @router.get(
        "/integrations/placeholders",
        dependencies=[Depends(require_capability("integration:read", get_current_user))],
    )
    async def integration_placeholders(user=Depends(get_current_user)):
        require_permission(user, "integration:read")
        return [
            {"provider": "stripe", "status": "credentials_required", "ready_for": ["checkout", "autopay", "webhooks"]},
            {"provider": "quickbooks", "status": "credentials_required", "ready_for": ["expense_export", "invoice_sync"]},
            {"provider": "google_calendar", "status": "credentials_required", "ready_for": ["one_way_ics_export"]},
            {"provider": "push_notifications", "status": "app_token_required", "ready_for": ["owner_updates", "task_alerts"]},
            {"provider": "wearables", "status": "partner_required", "ready_for": ["vitals", "activity"]},
            {"provider": "qr_horse_id", "status": "internal_ready", "ready_for": ["horse_profile_link", "stall_card"]},
            {"provider": "document_scanning", "status": "storage_required", "ready_for": ["receipt_upload", "health_docs"]},
        ]

    # RF static source marker: @router.post("/integrations/{provider}/prepare")
    @router.post(
        "/integrations/{provider}/prepare",
        dependencies=[Depends(require_capability("integration:write", get_current_user))],
    )
    async def prepare_integration(provider: str, user=Depends(get_current_user)):
        require_permission(user, "integration:write")
        await write_audit(
            action="integration_prepare_requested",
            user=user,
            collection="integration_connections",
            module_key="integrations",
            metadata={"provider": provider},
        )
        return {
            "provider": provider,
            "status": "configuration_ready",
            # Google Calendar has no live sync to configure: its only direction is the export.
            "message": CALENDAR_EXPORT_DIRECTION if provider == "google_calendar"
            else "Credentials and webhook configuration are required before live sync is enabled.",
        }

    # RF static source marker: @router.post("/integrations/google-calendar/export")
    @router.post(
        "/integrations/google-calendar/export",
        dependencies=[Depends(require_capability("integration:read", get_current_user))],
    )
    async def export_google_calendar(body: CalendarExportIn, user=Depends(get_current_user)):
        require_permission(user, "integration:read")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        allowed_sources = {"competitions", "staff-scheduling", "health-reminders"}
        sources = body.sources or sorted(allowed_sources)
        invalid = [source for source in sources if source not in allowed_sources]
        if invalid:
            raise HTTPException(422, f"Unsupported calendar source(s): {', '.join(invalid)}")

        events: List[Dict[str, Any]] = []
        if "competitions" in sources:
            rows = await db.show_entries.find(
                {"barn_id": barn_id, "archived_at": {"$exists": False}},
                {"_id": 0},
            ).sort("data.start_date", 1).to_list(500)
            for record in rows:
                data = record.get("data") or {}
                if not data.get("start_date"):
                    continue
                detail = " · ".join(part for part in [
                    data.get("horse_name"),
                    data.get("rider_name"),
                    data.get("entry_status"),
                ] if part)
                events.append(_calendar_event(
                    source="competitions",
                    record=record,
                    title=f"Show: {data.get('show_name') or 'Competition'}",
                    start=data.get("start_date"),
                    all_day=True,
                    description=detail,
                ))

        if "staff-scheduling" in sources:
            rows = await db.staff_shifts.find(
                {"barn_id": barn_id, "archived_at": {"$exists": False}},
                {"_id": 0},
            ).sort("data.shift_start", 1).to_list(500)
            for record in rows:
                data = record.get("data") or {}
                if not data.get("shift_start"):
                    continue
                events.append(_calendar_event(
                    source="staff-scheduling",
                    record=record,
                    title=f"Shift: {data.get('staff_name') or 'Staff'}",
                    start=data.get("shift_start"),
                    end=data.get("shift_end"),
                    description=" · ".join(part for part in [data.get("area"), data.get("role"), data.get("notes")] if part),
                ))

        if "health-reminders" in sources:
            rows = await db.health_reminders.find(
                await health_fence.scoped(db, user, "health_reminders",
                                          {"barn_id": barn_id, "archived_at": {"$exists": False}}, barn_id),
                {"_id": 0},
            ).sort("data.due_date", 1).to_list(500)
            for record in rows:
                data = record.get("data") or {}
                if not data.get("due_date"):
                    continue
                reminder_type = str(data.get("reminder_type") or "Health reminder").replace("_", " ")
                events.append(_calendar_event(
                    source="health-reminders",
                    record=record,
                    title=f"{data.get('horse_name') or 'Horse'}: {reminder_type}",
                    start=data.get("due_date"),
                    all_day=True,
                    description=" · ".join(part for part in [data.get("provider"), data.get("status"), data.get("notes")] if part),
                ))

        events.sort(key=lambda item: item.get("start") or "")
        filename = f"equinesync-google-calendar-{_now_iso()[:10]}.ics"
        manifest = {
            "status": "calendar_export_ready",
            "provider": "google_calendar",
            "filename": filename,
            "content_type": "text/calendar",
            "generated_at": _now_iso(),
            "sources": sources,
            "event_count": len(events),
            "events": events,
            "ics": _events_to_ics(events),
            "message": CALENDAR_EXPORT_DIRECTION,
        }
        await write_audit(
            action="calendar_export_requested",
            user=user,
            collection="integration_connections",
            module_key="integrations",
            metadata={"provider": "google_calendar", "sources": sources, "event_count": len(events), "filename": filename},
        )
        return manifest

    async def quickbooks_manifest(body: QuickBooksExportIn, user, *, provenance_on: bool):
        from core.financial_report_projection import invoice_report_rows
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        rows = []; totals = {}
        def append(row):
            key = (row["transaction_type"], row["currency"])
            totals[key] = totals.get(key, 0) + row.pop("_amount_cents")
            if abs(totals[key]) > _REPORT_MAX_CENTS: raise HTTPException(409, "Export amount exceeds the supported exact range.")
            rows.append(row)
        if body.include_expenses:
            records = await db.expenses.find({"barn_id": barn_id, "archived_at": {"$exists": False}}, {"_id": 0}).sort("data.spent_at", -1).to_list(_REPORT_LIMIT + 1)
            if len(records) > _REPORT_LIMIT: raise HTTPException(409, "Expense export exceeds the complete report limit; narrow the source before exporting.")
            # _expense_report_rows keeps one row per record, in order, so each row's own record is beside it.
            for raw_record, record in zip(records, _expense_report_rows(records)):
                if record["collection_hold"]: raise HTTPException(409, "Expense amounts need review before export.")
                append({"source": "expense", "transaction_type": "Expense", "transaction_id": record["id"],
                    "transaction_date": record["spent_at"] or "", "name": record["vendor"] or "Vendor TBD",
                    "account": _accounting_label(record["category"]), "item": "", "currency": record["currency"],
                    "amount": _report_decimal(record["amount_cents"]), "_amount_cents": record["amount_cents"],
                    "status": "recorded", "memo": record["memo"], "attachment_url": record["attachment_url"],
                    # FF-36-R005: a corrected expense also shows its original amount (reads are not switched).
                    **({"original_amount": "" if record["original_amount_cents"] is None else _report_decimal(record["original_amount_cents"]),
                        "original_currency": record["original_currency"], "original_basis": record["original_basis"],
                        "correction_count": record["correction_count"]}
                       if "correction_count" in record else {}),
                    # FF-36-R004: the row carries its own facts to stamp(), which removes these keys; off, never added.
                    **({"_created_at": raw_record.get("created_at"), "_category": record["category"]} if provenance_on else {})})
        if body.include_invoices:
            raw = await db.invoices.find({"barn_id": barn_id, "archived_at": {"$exists": False}}, {"_id": 0}).sort("due_date", -1).to_list(_REPORT_LIMIT + 1)
            if len(raw) > _REPORT_LIMIT: raise HTTPException(409, "Invoice export exceeds the complete report limit; narrow the source before exporting.")
            for invoice in await invoice_report_rows(db, user, raw):
                if invoice.get("status") in {"draft", "void", "credit"}: continue
                if invoice.get("collection_hold"): raise HTTPException(409, "Invoice balances need reconciliation before export.")
                issued = invoice["issued_service_amount_cents"]
                append({"source": "invoice", "transaction_type": "Invoice", "transaction_id": invoice["id"],
                    "transaction_date": invoice.get("issue_date") or "",
                    "service_from": invoice.get("service_from") or "", "service_through": invoice.get("service_through") or "",
                    "billing_period": invoice.get("period_key") or "",
                    "service_periods": json.dumps(invoice.get("service_periods"), sort_keys=True), "name": invoice.get("owner_name") or "Assigned payer",
                    "account": "accounts receivable", "item": invoice.get("horse_name") or invoice.get("rider_name") or "Services",
                    "currency": invoice["currency"], "amount": _report_decimal(issued), "_amount_cents": issued,
                    **{key: invoice.get(key) for key in ("issued_service_amount_cents", "remaining_service_amount_cents", "recorded_payment_cents", "recorded_credit_cents", "recorded_discount_cents", "recorded_refund_cents", "recorded_return_cents", "returned_payment_fee_due_cents", "payment_basis")},
                    "status": invoice.get("status"), "memo": "Original issued service amount; recorded adjustments and remaining balance are separate columns.", "attachment_url": "",
                    **({"_created_at": invoice.get("created_at")} if provenance_on else {})})
        rows.sort(key=lambda item: str(item.get("transaction_date") or ""), reverse=True)
        corrected = any("correction_count" in row for row in rows)  # FF-36-R005: shown only when an expense was corrected
        filename = f"equinesync-quickbooks-export-{_now_iso()[:10]}.csv"
        manifest = {"status": "quickbooks_export_ready", "provider": "quickbooks", "filename": filename,
            "content_type": "text/csv", "generated_at": _now_iso(),
            "filters": {"include_expenses": body.include_expenses, "include_invoices": body.include_invoices},
            "columns": ["source", "transaction_type", "transaction_id", "transaction_date", "service_from", "service_through", "billing_period", "service_periods", "name", "account", "item", "currency", "amount", "status", "issued_service_amount_cents", "remaining_service_amount_cents", "recorded_payment_cents", "recorded_credit_cents", "recorded_discount_cents", "recorded_refund_cents", "recorded_return_cents", "returned_payment_fee_due_cents", "payment_basis", "memo", "attachment_url",
                        *(("original_amount", "original_currency", "original_basis", "correction_count") if corrected else ())],
            "row_count": len(rows), "rows": rows,
            "totals": [{"transaction_type": kind, "currency": currency, "amount_cents": cents} for (kind,currency),cents in sorted(totals.items())],
            "message": "Manual review export; Invoice amount is original issued service value. Payments, credits and remaining balances are separate evidence; no QuickBooks sync, profit or processor settlement is implied."}
        if provenance_on:
            from core import accounting_export_provenance as provenance
            barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "name": 1}) or {}
            manifest.update(provenance.stamp(rows, barn_id=barn_id, barn_name=barn.get("name")))
            manifest["columns"] = provenance.columns(manifest["columns"])

        return manifest

    @router.get(
        "/integrations/quickbooks/export/preview",
        dependencies=[Depends(require_capability("financial:read", get_current_user))],
    )
    async def preview_quickbooks(user=Depends(get_current_user)):
        from core.financial_report_projection import require_financial_read
        require_financial_read(user)
        if not _export_provenance_on():
            raise HTTPException(404, detail=QUICKBOOKS_MAPPING_UNAVAILABLE)
        manifest = await quickbooks_manifest(QuickBooksExportIn(), user, provenance_on=True)
        return QuickBooksMappingPreview.from_manifest(manifest)

    @router.post(
        "/integrations/quickbooks/export",
        dependencies=[Depends(require_capability("financial:read", get_current_user))],
    )
    async def export_quickbooks(body: QuickBooksExportIn, user=Depends(get_current_user)):
        from core.financial_report_projection import require_financial_read
        require_financial_read(user)
        provenance_on = _export_provenance_on()
        if body.reviewed_mapping is not None and not provenance_on:
            raise HTTPException(409, detail=QUICKBOOKS_MAPPING_UNAVAILABLE)
        manifest = await quickbooks_manifest(body, user, provenance_on=provenance_on)
        # Omission is the existing API contract. Explicit null comes from an
        # Expenses page that has no preview to confirm yet.
        if provenance_on and "reviewed_mapping" in body.model_fields_set:
            current_preview = QuickBooksMappingPreview.from_manifest(manifest)
            if body.reviewed_mapping is None or current_preview.review_basis() != body.reviewed_mapping.review_basis():
                raise HTTPException(409, detail={
                    "code": "accounting_mapping_changed",
                    "preview": current_preview.model_dump(),
                })
        if "reviewed_mapping" in body.model_fields_set:
            for row in manifest["rows"]:
                identity = row["transaction_id"]
                if isinstance(identity, (int, float)) and not isinstance(identity, bool):
                    row["transaction_id_text"] = format(Decimal(str(identity)), "f")
        await write_audit(
            action="quickbooks_export_requested",
            user=user,
            collection="integration_connections",
            module_key="integrations",
            metadata={
                "provider": "quickbooks",
                "row_count": manifest["row_count"],
                "totals": manifest["totals"],
                "filename": manifest["filename"],
            },
        )
        return manifest

    @router.post(
        "/integrations/push-notifications/preview",
        dependencies=[Depends(require_capability("communication:write", get_current_user))],
    )
    async def preview_push_notifications(body: PushPreviewIn, user=Depends(get_current_user)):
        require_permission(user, "communication:write")  # audit finding 7: the preview lists every recipient
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        payloads: List[Dict[str, Any]] = []

        if body.include_group_messages:
            messages = await db.group_messages.find(
                {
                    "barn_id": barn_id,
                    "archived_at": {"$exists": False},
                    "$or": [
                        {"data.channel": "push_ready"},
                        {"data.status": {"$in": ["queued", "sent"]}},
                    ],
                },
                {"_id": 0},
            ).sort("updated_at", -1).to_list(250)
            for record in messages:
                data = record.get("data") or {}
                recipient_ids = _split_user_ids(data.get("recipient_user_ids"))
                payloads.append(_push_payload(
                    source="group_messages",
                    record=record,
                    title=data.get("subject") or "Barn announcement",
                    body=data.get("body") or "",
                    audience=data.get("audience") or "custom",
                    metadata={
                        "channel": data.get("channel") or "in_app",
                        "message_status": data.get("status") or "draft",
                        "delivery_claim": "preview_only_no_external_delivery",
                        "recipient_user_ids": recipient_ids,
                        "recipient_count": len(recipient_ids),
                    },
                ))

        if body.include_owner_updates:
            updates = await db.owner_media_updates.find(
                {
                    "barn_id": barn_id,
                    "archived_at": {"$exists": False},
                    "data.visibility": "owner_only",
                },
                {"_id": 0},
            ).sort("created_at", -1).to_list(250)
            for record in updates:
                data = record.get("data") or {}
                horse_name = data.get("horse_name") or "your horse"
                payloads.append(_push_payload(
                    source="owner_media_updates",
                    record=record,
                    title=f"New update for {horse_name}",
                    body=data.get("caption") or "A new photo/video update is ready.",
                    audience="owners",
                    metadata={
                        "horse_name": data.get("horse_name"),
                        "owner_name": data.get("owner_name"),
                        "media_url": data.get("media_url"),
                    },
                ))

        filename = f"equinesync-push-preview-{_now_iso()[:10]}.json"
        manifest = {
            "status": "push_preview_ready",
            "provider": "push_notifications",
            "filename": filename,
            "content_type": "application/json",
            "generated_at": _now_iso(),
            "filters": {
                "include_group_messages": body.include_group_messages,
                "include_owner_updates": body.include_owner_updates,
            },
            "payload_count": len(payloads),
            "payloads": payloads,
            "message": "Preview only. APNs/FCM credentials and device tokens are required before live delivery is enabled.",
        }
        await write_audit(
            action="push_preview_requested",
            user=user,
            collection="integration_connections",
            module_key="integrations",
            metadata={
                "provider": "push_notifications",
                "payload_count": len(payloads),
                "filename": filename,
            },
        )
        return manifest

    @router.get(
        "/integrations/qr-horse-id/{record_id}/stall-card",
        dependencies=[Depends(require_capability("integration:read", get_current_user))],
    )
    async def qr_horse_stall_card(record_id: str, user=Depends(get_current_user)):
        require_permission(user, "integration:read")
        record = await db.qr_horse_ids.find_one(
            {
                "id": record_id,
                "barn_id": user.get("barn_id") or DEFAULT_BARN_ID,
                "archived_at": {"$exists": False},
            },
            {"_id": 0},
        )
        if not record:
            raise HTTPException(404, "QR horse ID not found")
        data = record.get("data") or {}
        filename = f"{_safe_filename(data.get('horse_name') or data.get('qr_code') or 'horse')}-stall-card.svg"
        manifest = {
            "status": "stall_card_ready",
            "provider": "qr_horse_id",
            "filename": filename,
            "content_type": "image/svg+xml",
            "generated_at": _now_iso(),
            "record_id": record_id,
            "horse_name": data.get("horse_name"),
            "qr_code": data.get("qr_code"),
            "profile_url": data.get("profile_url"),
            "svg": _stall_card_svg(data),
            "message": "Printable stall-card SVG generated locally. A true QR encoder can replace the preview grid when a QR dependency is enabled.",
        }
        await write_audit(
            action="qr_stall_card_generated",
            user=user,
            collection="qr_horse_ids",
            module_key="qr-horse-id",
            record_id=record_id,
            after=record,
            metadata={"filename": filename, "horse_name": data.get("horse_name")},
        )
        return manifest

    @router.post(
        "/integrations/document-scans/prepare-upload",
        dependencies=[Depends(require_capability("integration:write", get_current_user))],
    )
    async def prepare_document_scan_upload(body: DocumentScanUploadIn, user=Depends(get_current_user)):
        require_permission(user, "integration:write")
        validate_upload("document", body.mime_type, body.byte_size)
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        subject = body.horse_name or body.document_type or "document"
        key = build_key("default", "document", _safe_filename(subject), body.filename, barn_id=barn_id)
        intent = get_provider().prepare_upload(key=key, mime=body.mime_type, byte_size=body.byte_size)
        manifest = {
            "status": "upload_intent_ready",
            "provider": get_provider().name(),
            "storage_claim": "upload_intent_only_no_external_file_mutation_by_rf14",
            "filename": body.filename,
            "mime_type": body.mime_type,
            "byte_size": body.byte_size,
            "upload": {
                "media_id": intent.media_id,
                "upload_url": intent.upload_url,
                "upload_method": intent.upload_method,
                "storage_key": intent.storage_key,
                "expires_at": intent.expires_at,
            },
            # FF-31-R006: no saveable scan record is handed back. It carried a durable, unsigned public address that
            # could not be revoked, and nothing links a saved scan to this upload; scans are filed through the
            # document editor, which reads them through an access-checked route.
            "message": "Upload intent only. Store through upload_url only when a real storage provider is configured. "
                       "This does not file a document scan.",
        }
        await write_audit(
            action="document_scan_upload_prepared",
            user=user,
            collection="document_scan_jobs",
            module_key="document-scans",
            metadata={
                "filename": body.filename,
                "mime_type": body.mime_type,
                "byte_size": body.byte_size,
                "provider": manifest["provider"],
                "storage_key": intent.storage_key,
            },
        )
        return manifest

    @router.post(
        "/automation/generate-drafts",
        dependencies=[Depends(require_capability("automation:write", get_current_user))],
    )
    async def generate_automation_drafts(user=Depends(get_current_user)):
        require_permission(user, "automation:write")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        today_key = datetime.now(timezone.utc).date().isoformat()

        health_due = await db.health_reminders.count_documents(await health_fence.scoped(db, user, "health_reminders", {
            "barn_id": barn_id,
            "archived_at": {"$exists": False},
            "data.status": {"$in": ["due", "expired"]},
        }, barn_id))
        open_injuries = await db.injury_lameness_cases.count_documents(await health_fence.scoped(
            db, user, "injury_lameness_cases", {
                "barn_id": barn_id,
                "archived_at": {"$exists": False},
                "data.status": {"$in": ["open", "monitoring", "vet_called"]},
            }, barn_id))
        open_staff_tasks = await db.staff_task_assignments.count_documents({
            "barn_id": barn_id,
            "archived_at": {"$exists": False},
            "data.status": {"$in": ["open", "in_progress", "blocked"]},
        })
        owner_updates = await db.owner_media_updates.count_documents({
            "barn_id": barn_id,
            "archived_at": {"$exists": False},
            "data.visibility": "owner_only",
        })
        from core.financial_report_projection import financial_read_allowed
        finance_allowed = financial_read_allowed(user)
        overdue_invoices = autopay_open = None
        if finance_allowed:
            from core.trainer_billing_authority import BINDING_FIELDS
            overdue_invoices = await db.invoices.count_documents({
                "barn_id": barn_id, "status": "overdue", "archived_at": {"$exists": False},
                "issuer_kind": {"$ne": "trainer_program"}, **{field: None for field in BINDING_FIELDS},
            })
            autopay_open = await db.payment_profiles.count_documents({
                "barn_id": barn_id, "archived_at": {"$exists": False},
                "data.autopay_status": {"$in": ["not_enrolled", "invited"]},
            })
        active_plans = await db.training_plans.count_documents({
            "barn_id": barn_id,
            "archived_at": {"$exists": False},
            "data.status": "active",
        })
        upcoming_shows = await db.show_entries.count_documents({
            "barn_id": barn_id,
            "archived_at": {"$exists": False},
            "data.entry_status": {"$in": ["planning", "submitted", "accepted"]},
        })

        candidates = [
            _automation_draft(
                suggestion_type="care_summary",
                subject="Daily barn care summary",
                summary=(
                    f"Draft summary: {active_plans} active training plan(s), {open_staff_tasks} open staff task(s), "
                    f"and {health_due} health reminder(s) due or expired. Review and edit before sharing."
                ),
                confidence=0.68,
                generated_key=f"{today_key}:care_summary",
            ),
            _automation_draft(
                suggestion_type="health_risk",
                subject="Health review queue",
                summary=(
                    f"Review-first alert: {health_due} reminder(s) are due/expired and {open_injuries} injury or lameness case(s) remain open. "
                    "This is an operational prompt only, not veterinary guidance."
                ),
                confidence=0.74 if health_due or open_injuries else 0.5,
                generated_key=f"{today_key}:health_risk",
            ),
            _automation_draft(
                suggestion_type="schedule_reminder",
                subject="Predictive scheduling reminders",
                summary=(
                    f"There are {open_staff_tasks} open staff task(s) and {upcoming_shows} upcoming show-entry workflow(s). "
                    "Review staffing, transport, and prep timing before approving reminders."
                ),
                confidence=0.64,
                generated_key=f"{today_key}:schedule_reminder",
            ),
            _automation_draft(
                suggestion_type="owner_update",
                subject="Owner update opportunity",
                summary=(
                    f"{owner_updates} owner-visible media update(s) are currently queued or shared. "
                    "Consider preparing a concise owner-facing recap for horses with recent work."
                ),
                confidence=0.61,
                generated_key=f"{today_key}:owner_update",
            ),
        ]
        if finance_allowed:
            candidates.append(_automation_draft(
                suggestion_type="billing_recommendation",
                subject="Smart billing review",
                summary=(
                    f"Billing review: {overdue_invoices} overdue invoice(s) and {autopay_open} owner payment profile(s) still not fully enrolled. "
                    "Review before sending reminders or changing billing status."
                ),
                confidence=0.7 if overdue_invoices or autopay_open else 0.52,
                generated_key=f"{today_key}:billing_recommendation",
            ))

        created = []
        skipped = []
        for data in candidates:
            existing = await db.automation_suggestions.find_one(automation_access.query(user, {
                "barn_id": barn_id,
                "archived_at": {"$exists": False},
                "data.generated_key": data["generated_key"],
            }), {"_id": 0})
            if existing:
                if automation_access.visible(user, existing):skipped.append(existing)
                continue
            doc = _base_doc(user=user, new_id=new_id, data=data)
            if not automation_access.operational_data(data):doc["financial_context"] = True
            await db.automation_suggestions.insert_one(doc)
            created.append({k: v for k, v in doc.items() if k != "_id"})
        return {
            "created": len(created),
            "skipped": len(skipped),
            "records": created,
            "message": "Drafts generated for review. Nothing is sent or approved automatically.",
        }

    @router.get("/owner-portal/media-updates")
    async def owner_portal_media_updates(user=Depends(get_current_user)):
        role = user.get("role")
        q: Dict[str, Any] = {
            "barn_id": user.get("barn_id") or DEFAULT_BARN_ID,
            "archived_at": {"$exists": False},
        }
        if role in ("horse_owner", "parent"):
            owner_ids = await _owner_link_ids_for_user(db, user, q["barn_id"])
            horse_ids = await _owned_horse_ids_for_user(db, user, q["barn_id"])
            owner_clauses = _owner_horse_context_clauses(owner_ids, horse_ids, user.get("id"))
            if not owner_clauses:
                return []
            q.update({"data.visibility": "owner_only", "$or": owner_clauses})
        elif role not in ("admin", "barn_manager", "trainer"):
            raise HTTPException(403, "Permission denied")
        rows = await db.owner_media_updates.find(q, {"_id": 0}).sort("created_at", -1).to_list(100)
        if role in ("horse_owner", "parent"):
            # FF-31-R009 (F5a-1, founder 3e-3): the previous owner's media stay theirs after a sale.
            # Owner records linked to the reader say who owns now and never exempt (lead, 16 Nov 22:03Z); a horse a
            # parent reaches only as a verified guardian is judged as their wards.
            from core import ownership_period
            guarded, wards = [], []
            if role == "parent":
                from core import care_item_instructions as cii
                guarded = await cii.guardian_horse_ids(db, user, q["barn_id"])
                wards = sorted(await cii.guardian_ward_ids(db, user)) if guarded else []
            rows = await ownership_period.legacy_media_readable(db, rows, reader_ids=[user.get("id")], owner_links=owner_ids,
                                                                guarded_horses=guarded, wards=wards)
        return rows

    @router.get("/owner-portal/forms")
    async def owner_portal_forms(user=Depends(get_current_user)):
        role = user.get("role")
        q: Dict[str, Any] = {
            "barn_id": user.get("barn_id") or DEFAULT_BARN_ID,
            "archived_at": {"$exists": False},
            "data.status": {"$in": ["sent", "signed", "expired"]},
        }
        if role in ("horse_owner", "parent"):
            owner_ids = await _owner_link_ids_for_user(db, user, q["barn_id"])
            owner_clauses = _owner_account_clauses(owner_ids, user.get("id"))
            if not owner_clauses:
                return []
            q["$or"] = owner_clauses
        elif role not in ("admin", "barn_manager", "trainer"):
            raise HTTPException(403, "Permission denied")
        rows = await db.digital_forms.find(q, {"_id": 0}).sort("updated_at", -1).to_list(100)
        return rows

    @router.post("/owner-portal/forms/{record_id}/sign")
    async def sign_owner_portal_form(record_id: str, user=Depends(get_current_user)):
        role = user.get("role")
        if role not in ("horse_owner", "parent"):
            raise HTTPException(403, "Permission denied")
        q: Dict[str, Any] = {
            "id": record_id,
            "barn_id": user.get("barn_id") or DEFAULT_BARN_ID,
            "archived_at": {"$exists": False},
            "data.status": "sent",
        }
        owner_ids = await _owner_link_ids_for_user(db, user, q["barn_id"])
        owner_clauses = _owner_account_clauses(owner_ids, user.get("id"))
        if not owner_clauses:
            raise HTTPException(404, "Form not found or not ready for signature")
        q["$or"] = owner_clauses
        existing = await db.digital_forms.find_one(q, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Form not found or not ready for signature")
        data = {
            **(existing.get("data") or {}),
            "status": "signed",
            "signed_at": datetime.now(timezone.utc).date().isoformat(),
            "signed_by": user["id"],
            "signed_by_name": user.get("full_name"),
            "signature_scope": "local_acknowledgement_only",
            "legal_signature_status": "not_legal_signature",
            "signed_claim": "local_acknowledgement_not_legal_signature",
        }
        await db.digital_forms.update_one(
            {"id": record_id},
            {"$set": {"data": data, "updated_at": _now_iso(), "updated_by": user["id"]}},
        )
        updated = await db.digital_forms.find_one({"id": record_id}, {"_id": 0})
        await write_audit(
            action="owner_form_signed",
            user=user,
            collection="digital_forms",
            module_key="forms-signatures",
            record_id=record_id,
            before=existing,
            after=updated,
        )
        return updated

    @router.get("/owner-portal/health-documents")
    async def owner_portal_health_documents(user=Depends(get_current_user)):
        role = user.get("role")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        q: Dict[str, Any] = {
            "barn_id": barn_id,
            "archived_at": {"$exists": False},
        }
        if role in ("horse_owner", "parent"):
            owner_ids = await _owner_link_ids_for_user(db, user, barn_id)
            horse_ids = await _owned_horse_ids_for_user(db, user, barn_id)
            share_clauses = _owner_horse_context_clauses(owner_ids, horse_ids, user.get("id"))
            if not share_clauses:
                return []
            q["$or"] = share_clauses
        elif role not in ("admin", "barn_manager", "trainer"):  # audit finding 17: providers read through grants
            raise HTTPException(403, "Permission denied")
        if role not in ("horse_owner", "parent"):
            q = await health_fence.scoped(db, user, "health_documents", q, barn_id)
        rows = await db.health_documents.find(q, {"_id": 0}).sort("updated_at", -1).to_list(100)
        if role in ("horse_owner", "parent"):   # FF-06-R008-A: a correction's values and date, never its reason or who
            from core import clinical_corrections
            rows = clinical_corrections.for_a_module_reader(rows)
        return rows

    @router.get("/owner-portal/health-summary")
    async def owner_portal_health_summary(user=Depends(get_current_user)):
        role = user.get("role")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        reminder_q: Dict[str, Any] = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        weight_q: Dict[str, Any] = {"barn_id": barn_id, "archived_at": {"$exists": False}}

        if role in ("horse_owner", "parent"):
            horse_ids = await _owned_horse_ids_for_user(db, user, barn_id)
            if not horse_ids:
                return {"reminders": [], "weight_entries": []}
            horse_filter = {"$in": horse_ids}
            reminder_q["$or"] = [{"horse_id": horse_filter}, {"data.horse_id": horse_filter}]
            weight_q["$or"] = [{"horse_id": horse_filter}, {"data.horse_id": horse_filter}]
        elif role not in ("admin", "barn_manager", "trainer"):  # audit finding 17: providers read through grants
            raise HTTPException(403, "Permission denied")
        else:
            reminder_q = await health_fence.scoped(db, user, "health_reminders", reminder_q, barn_id)
            weight_q = await health_fence.scoped(db, user, "weight_condition_entries", weight_q, barn_id)

        reminders = await db.health_reminders.find(reminder_q, {"_id": 0}).sort("data.due_date", 1).to_list(100)
        weight_entries = await db.weight_condition_entries.find(weight_q, {"_id": 0}).sort("data.recorded_at", -1).to_list(100)
        return {"reminders": reminders, "weight_entries": weight_entries}

    @router.get("/owner-portal/emergency")
    async def owner_portal_emergency(user=Depends(get_current_user)):
        role = user.get("role")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        contact_q: Dict[str, Any] = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        workflow_q: Dict[str, Any] = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        if role in ("horse_owner", "parent"):
            owner_ids = await _owner_link_ids_for_user(db, user, barn_id)
            horse_ids = await _owned_horse_ids_for_user(db, user, barn_id)
            contact_clauses = _owner_horse_context_clauses(owner_ids, horse_ids, user.get("id"))
            workflow_clauses = _owner_horse_context_clauses(owner_ids, horse_ids, user.get("id"))
            if not contact_clauses and not workflow_clauses:
                return {"contacts": [], "workflows": []}
            contact_q["$or"] = contact_clauses
            workflow_q["$or"] = workflow_clauses
        elif role not in ("admin", "barn_manager", "trainer"):  # audit finding 17: providers read through grants
            raise HTTPException(403, "Permission denied")
        contacts = await db.emergency_contacts.find(contact_q, {"_id": 0}).sort("data.priority", 1).to_list(100)
        workflows = await db.emergency_workflows.find(workflow_q, {"_id": 0}).sort("updated_at", -1).to_list(100)
        return {"contacts": contacts, "workflows": workflows}

    @router.get("/owner-portal/training-performance")
    async def owner_portal_training_performance(user=Depends(get_current_user)):
        role = user.get("role")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        plan_q: Dict[str, Any] = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        show_q: Dict[str, Any] = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        ride_q: Dict[str, Any] = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        legacy_training_q: Dict[str, Any] = {"barn_id": barn_id}

        if role in ("horse_owner", "parent"):
            horse_ids = await _owned_horse_ids_for_user(db, user, barn_id)
            if not horse_ids:
                return {"plans": [], "shows": [], "rides": [], "ride_logs": []}
            horse_filter = {"$in": horse_ids}
            plan_q["$or"] = [{"horse_id": horse_filter}, {"data.horse_id": horse_filter}]
            show_q["$or"] = [{"horse_id": horse_filter}, {"data.horse_id": horse_filter}]
            ride_q["$or"] = [{"horse_id": horse_filter}, {"data.horse_id": horse_filter}]
            legacy_training_q = {
                "barn_id": barn_id,
                "$or": [{"horse_id": horse_filter}, {"data.horse_id": horse_filter}],
                "owner_visible": True,
            }
        elif role not in ("admin", "barn_manager", "trainer"):
            raise HTTPException(403, "Permission denied")

        plans = await db.training_plans.find(plan_q, {"_id": 0}).sort("updated_at", -1).to_list(100)
        shows = await db.show_entries.find(show_q, {"_id": 0}).sort("data.start_date", 1).to_list(100)
        rides = await db.ride_gps_tracks.find(ride_q, {"_id": 0}).sort("data.started_at", -1).to_list(100)
        ride_logs = await db.training.find(legacy_training_q, {"_id": 0}).sort("date", -1).to_list(100)
        if role in ("horse_owner", "parent"):
            # Scalar query equality also matches arrays containing True; only
            # an explicit Boolean publication may cross the response boundary.
            ride_logs = [owner_training_summary(row) for row in ride_logs if row.get("owner_visible") is True]
            # Plans: the horse ledger's owner fields only; plan notes and staff metadata stay internal.
            plans = [owner_plan_summary(row) for row in plans]
            # Shows and rides: allowlisted fields; no GPS track or location, no staff metadata.
            shows = [owner_show_summary(row) for row in shows]
            rides = [owner_ride_summary(row) for row in rides]
        return {"plans": plans, "shows": shows, "rides": rides, "ride_logs": ride_logs}

    @router.get("/owner-portal/billing")
    async def owner_portal_billing(user=Depends(get_current_user)):
        from core import billing_access as _billing_access
        _billing_access.require_not_minor(user)  # FD-2026-10-02-41
        role = user.get("role")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        invoice_q: Dict[str, Any] = {"barn_id": barn_id}
        payment_q: Dict[str, Any] = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        recurring_q: Dict[str, Any] = {"barn_id": barn_id, "archived_at": {"$exists": False}}

        if role in ("horse_owner", "parent"):
            owner_ids = await _owner_link_ids_for_user(db, user, barn_id)
            invoice_clauses = _owner_account_clauses(owner_ids, user.get("id"))
            if not invoice_clauses:
                return {"invoices": [], "payment_profiles": [], "recurring_rules": [], "payment_provider": "stripe_ready"}
            invoice_q["$or"] = invoice_clauses
            invoice_q["status"] = {"$ne": "draft"}
            payment_q["$or"] = invoice_clauses
            recurring_q["$or"] = invoice_clauses
        elif role not in ("admin", "barn_manager"):
            raise HTTPException(403, "Permission denied")

        cursor = db.invoices.find(invoice_q, {"_id": 0}).sort("due_date", -1)
        payment_profiles = await db.payment_profiles.find(payment_q, {"_id": 0}).sort("updated_at", -1).to_list(50)
        recurring_rules = await db.recurring_billing_rules.find(recurring_q, {"_id": 0}).sort("data.next_run_date", 1).to_list(100)
        from core.financial_evidence import payer_invoice, public_invoice
        if role in ("horse_owner", "parent"):
            from core.billing_responsibility import can_read_personal
            from core.trainer_billing_authority import program_bound
            visible = []
            try:
                while len(visible) < 100:
                    batch = await cursor.to_list(100)
                    for row in batch:
                        if program_bound(row):
                            continue
                        assigned = row.get("payer_assignment_id") is not None or row.get("payer_assignment_version") is not None
                        if assigned and not row.get("payer_assignment_id"):
                            continue
                        if (assigned or row.get("tax_details")) and not await can_read_personal(db, user, row):
                            continue
                        # Historical unassigned invoices use the existing owner links above.
                        visible.append(payer_invoice(row))
                        if len(visible) == 100:
                            break
                    if len(batch) < 100:
                        break
            finally:
                if getattr(cursor, "alive", False):
                    await cursor.close()
        else:
            invoices = await cursor.to_list(100)
            visible = [public_invoice(row) for row in invoices]
        return {
            "invoices": visible,
            "payment_profiles": payment_profiles,
            "recurring_rules": recurring_rules,
            "payment_provider": "stripe_ready",
        }

    @router.post("/owner-portal/billing/{invoice_id}/prepare-payment")
    async def prepare_owner_portal_payment(invoice_id: str, user=Depends(get_current_user)):
        billing_access.require_not_minor(user)  # audit finding 26 (FD-2026-10-02-41)
        role = user.get("role")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        invoice_q: Dict[str, Any] = {"id": invoice_id, "barn_id": barn_id}
        if role in ("horse_owner", "parent"):
            owner_ids = await _owner_link_ids_for_user(db, user, barn_id)
            invoice_clauses = _owner_account_clauses(owner_ids, user.get("id"))
            if not invoice_clauses:
                raise HTTPException(404, "Invoice not found")
            invoice_q["$or"] = invoice_clauses
        elif role not in ("admin", "barn_manager"):
            raise HTTPException(403, "Permission denied")

        invoice = await db.invoices.find_one(invoice_q, {"_id": 0})
        if not invoice:
            raise HTTPException(404, "Invoice not found")
        await write_audit(
            action="payment_prepare_requested",
            user=user,
            collection="invoices",
            record_id=invoice["id"],
            after=invoice,
            metadata={"provider": "stripe", "amount": invoice.get("total") or 0},
        )
        return {
            "invoice_id": invoice["id"],
            "provider": "stripe",
            "status": "configuration_ready",
            "amount": invoice.get("total") or 0,
            "message": "Stripe checkout credentials are required before live payment collection is enabled.",
        }

    @router.get("/owner-portal/announcements")
    async def owner_portal_announcements(user=Depends(get_current_user)):
        role = user.get("role")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        q: Dict[str, Any] = {
            "barn_id": barn_id,
            "archived_at": {"$exists": False},
            "data.status": "sent",
            "data.audience": {"$in": ["owners", "custom"]},
        }
        if role in ("horse_owner", "parent"):
            from core.minor_communication import with_minor_reader
            clauses = _owner_announcement_clauses(await with_minor_reader(db, user))
            if not clauses:
                return []
            q["$or"] = clauses
        elif role not in ("admin", "barn_manager", "trainer"):
            raise HTTPException(403, "Permission denied")
        rows = await db.group_messages.find(q, {"_id": 0}).sort("updated_at", -1).to_list(100)
        if role in ("horse_owner", "parent"):
            return [_owner_announcement(row) for row in rows]   # what it says, not who it went to (G-124)
        return rows

    @router.get("/staff-portal/my-work")
    async def staff_portal_my_work(user=Depends(get_current_user)):
        if user.get("role") not in STAFF_ROLES:
            raise HTTPException(403, "Permission denied")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        user_id = user.get("id")
        base_q = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        shift_clauses = _staff_shift_clauses(user_id)
        task_clauses = _staff_task_clauses(user_id)
        handoff_clauses = _staff_handoff_clauses(user_id)
        time_clauses = _staff_time_clock_clauses(user_id)
        if not any([shift_clauses, task_clauses, handoff_clauses, time_clauses]):
            return {"shifts": [], "tasks": [], "handoffs": [], "time_entries": []}
        shifts = await db.staff_shifts.find(
            {**base_q, "$or": shift_clauses},
            {"_id": 0},
        ).sort("data.shift_start", 1).to_list(50)
        tasks = await db.staff_task_assignments.find(
            {**base_q, "$or": task_clauses},
            {"_id": 0},
        ).sort("data.due_at", 1).to_list(100)
        handoffs = await db.shift_handoff_reports.find(
            {**base_q, "$or": handoff_clauses},
            {"_id": 0},
        ).sort("updated_at", -1).to_list(25)
        time_entries = await db.time_clock_entries.find(
            {**base_q, "$or": time_clauses},
            {"_id": 0},
        ).sort("data.clock_in", -1).to_list(25)
        return {
            "shifts": shifts,
            "tasks": tasks,
            "handoffs": handoffs,
            "time_entries": time_entries,
        }

    @router.patch("/staff-portal/tasks/{record_id}/status")
    async def staff_portal_task_status(record_id: str, body: FeatureRecordIn, user=Depends(get_current_user)):
        if user.get("role") not in STAFF_ROLES:
            raise HTTPException(403, "Permission denied")
        status = body.data.get("status")
        if status not in {"open", "in_progress", "blocked", "complete"}:
            raise HTTPException(422, "Invalid task status")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        q: Dict[str, Any] = {
            "id": record_id,
            "barn_id": barn_id,
            "archived_at": {"$exists": False},
        }
        if user.get("role") not in ("admin", "barn_manager"):
            staff_clauses = _staff_task_clauses(user.get("id"))
            if not staff_clauses:
                raise HTTPException(404, "Task not found")
            q["$or"] = staff_clauses
        existing = await db.staff_task_assignments.find_one(q, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Task not found")
        data = {**(existing.get("data") or {}), "status": status}
        if status == "complete":
            data["completed_at"] = _now_iso()
            data["completed_by_user_id"] = user.get("id")
            data["completed_by_name"] = user.get("full_name")
        await db.staff_task_assignments.update_one(
            {"id": record_id},
            {"$set": {"data": data, "updated_at": _now_iso(), "updated_by": user["id"]}},
        )
        updated = await db.staff_task_assignments.find_one({"id": record_id}, {"_id": 0})
        await write_audit(
            action="staff_task_status_updated",
            user=user,
            collection="staff_task_assignments",
            module_key="staff-tasks",
            record_id=record_id,
            before=existing,
            after=updated,
            metadata={"status": status},
        )
        return updated

    @router.post("/staff-portal/time-clock/clock-in")
    async def staff_portal_clock_in(user=Depends(get_current_user)):
        if user.get("role") not in STAFF_ROLES:
            raise HTTPException(403, "Permission denied")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        time_clauses = _staff_time_clock_clauses(user.get("id"))
        if not time_clauses:
            raise HTTPException(403, "Permission denied")
        open_query = {
            "barn_id": barn_id,
            "archived_at": {"$exists": False},
            "$or": time_clauses,
            "data.clock_out": {"$in": [None, ""]},
        }
        existing = await db.time_clock_entries.find_one(open_query, {"_id": 0})
        if existing:
            return existing
        doc = _base_doc(
            user=user,
            new_id=new_id,
            data={
                "staff_user_id": user.get("id"),
                "staff_name": user.get("full_name"),
                "clock_in": _now_iso(),
                "clock_out": "",
                "break_minutes": 0,
                "notes": "Staff portal clock-in.",
            },
        )
        # FF-22-R002: portal clock-ins never open a second entry for a person
        # (a manager's manual add is a separate path). The lock row names the
        # open entry; a racer that loses the lock returns the winner's entry. A
        # lock naming an entry that is no longer open (closed by a manager,
        # archived, or never written) is taken over with a compare-and-set.
        lock_id = f"{barn_id}:{user.get('id')}"
        for _ in range(3):
            lock = await db.time_clock_locks.find_one({"_id": lock_id})
            held = (lock or {}).get("open_entry_id")
            if held:
                current = await db.time_clock_entries.find_one({"barn_id": barn_id, "id": held}, {"_id": 0})
                # An entry reassigned to someone else no longer holds this person's lock.
                mine = bool(current) and user.get("id") in (current.get("staff_user_id"),
                                                            (current.get("data") or {}).get("staff_user_id"))
                if mine and not current.get("archived_at") and not (current.get("data") or {}).get("clock_out"):
                    return current
                if current is None:
                    # The holder may not have written its entry yet; only a lock
                    # left behind by a failed clock-in (older than a minute) is stale.
                    stamped = _parse_datetime((lock or {}).get("at"))
                    if stamped and datetime.now(timezone.utc) - stamped < timedelta(minutes=1):
                        raise HTTPException(409, "Clock-in is already in progress. Refresh in a moment.")
                taken = await db.time_clock_locks.update_one({"_id": lock_id, "open_entry_id": held},
                                                             {"$set": {"open_entry_id": doc["id"], "at": _now_iso()}})
                if taken.modified_count == 1:
                    break
                continue
            try:
                if lock is None:
                    await db.time_clock_locks.insert_one({"_id": lock_id, "open_entry_id": doc["id"], "at": _now_iso()})
                    break
                taken = await db.time_clock_locks.update_one({"_id": lock_id, "open_entry_id": None},
                                                             {"$set": {"open_entry_id": doc["id"], "at": _now_iso()}})
                if taken.modified_count == 1:
                    break
            except DuplicateKeyError:
                continue
        else:
            raise HTTPException(409, "Clock-in is already in progress. Refresh and try again.")
        existing = await db.time_clock_entries.find_one(open_query, {"_id": 0})
        if existing:  # an entry opened another way (manual add) while we took the lock
            await db.time_clock_locks.update_one({"_id": lock_id, "open_entry_id": doc["id"]},
                                                 {"$set": {"open_entry_id": existing["id"]}})
            return existing
        await db.time_clock_entries.insert_one(doc)
        clean = _clean_doc(doc)
        await write_audit(
            action="staff_clocked_in",
            user=user,
            collection="time_clock_entries",
            module_key="time-clock",
            record_id=doc["id"],
            after=clean,
        )
        return clean

    @router.post("/staff-portal/time-clock/{record_id}/clock-out")
    async def staff_portal_clock_out(record_id: str, user=Depends(get_current_user)):
        if user.get("role") not in STAFF_ROLES:
            raise HTTPException(403, "Permission denied")
        q = {
            "id": record_id,
            "barn_id": user.get("barn_id") or DEFAULT_BARN_ID,
            "archived_at": {"$exists": False},
            "$or": _staff_time_clock_clauses(user.get("id")),
        }
        if not q["$or"]:
            raise HTTPException(403, "Permission denied")
        existing = await db.time_clock_entries.find_one(q, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Time entry not found")
        if (existing.get("data") or {}).get("clock_out"):
            # FF-22-R002: a second clock-out never replaces the first.
            raise HTTPException(409, "This entry is already clocked out. A manager can correct it with a reason.")
        data = {**(existing.get("data") or {}), "clock_out": _now_iso()}
        result = await db.time_clock_entries.update_one(
            {"id": record_id, "barn_id": q["barn_id"], "data.clock_out": {"$in": [None, ""]}},
            {"$set": {"data": data, "updated_at": _now_iso(), "updated_by": user["id"]}},
        )
        if result.modified_count != 1:
            raise HTTPException(409, "This entry is already clocked out. A manager can correct it with a reason.")
        await db.time_clock_locks.update_one({"_id": f"{q['barn_id']}:{user.get('id')}", "open_entry_id": record_id},
                                             {"$set": {"open_entry_id": None, "at": _now_iso()}})
        updated = await db.time_clock_entries.find_one({"id": record_id}, {"_id": 0})
        await write_audit(
            action="staff_clocked_out",
            user=user,
            collection="time_clock_entries",
            module_key="time-clock",
            record_id=record_id,
            before=existing,
            after=updated,
        )
        return updated

    # RF static source marker: @router.post("/staff-portal/payroll-export")
    @router.post(
        "/staff-portal/payroll-export",
        dependencies=[Depends(require_capability("staff:read", get_current_user))],
    )
    async def staff_payroll_export(body: PayrollExportIn, user=Depends(get_current_user)):
        require_permission(user, "staff:read")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        q: Dict[str, Any] = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        if body.staff_user_id:
            q["data.staff_user_id"] = body.staff_user_id
        # FD-25: the legacy staff-name filter is retired once the applied
        # staff-identity backfill verified that no time-clock row is name-only
        # (core/launch_migrations.py records that signal). Until then it stays
        # for admin reporting compatibility; after, staff_user_id is the only
        # selector and a name filter is refused rather than silently ignored.
        staff_name_filter_retired = await launch_migrations.payroll_name_filter_retired(db)
        if body.staff_name and staff_name_filter_retired:
            raise HTTPException(
                410,
                "The payroll staff-name filter is retired (FD-2026-09-09-25); filter by staff_user_id.",
            )
        if body.staff_name:
            q["data.staff_name"] = _exact_name_query(body.staff_name)

        start_at = _parse_datetime(body.start_date)
        end_at = _parse_datetime(body.end_date)
        # FF-22-R009: a date-only end date includes that whole day.
        if end_at and len(str(body.end_date or "").strip()) == 10:
            end_at = end_at + timedelta(days=1) - timedelta(microseconds=1)
        # Every matching entry is read: a row cap silently dropped older
        # entries from a period that asked for them.
        records = await db.time_clock_entries.find(q, {"_id": 0}).sort("data.clock_in", -1).to_list(None)
        archived_rows = await db.time_clock_entries.find(
            {**{k: v for k, v in q.items() if k != "archived_at"}, "archived_at": {"$exists": True}},
            {"_id": 0, "data.clock_in": 1}).to_list(None)

        def _in_period(clock_in: Optional[datetime]) -> bool:
            return bool(clock_in) and not (start_at and clock_in < start_at) and not (end_at and clock_in > end_at)
        archived = sum(1 for row in archived_rows
                       if not (start_at or end_at) or _in_period(_parse_datetime((row.get("data") or {}).get("clock_in"))))
        rows: List[Dict[str, Any]] = []
        unreadable_clock_in = 0
        for record in records:
            data = record.get("data") or {}
            clock_in = _parse_datetime(data.get("clock_in"))
            if (start_at or end_at) and not clock_in:
                unreadable_clock_in += 1
                continue
            if start_at and clock_in < start_at:
                continue
            if end_at and clock_in > end_at:
                continue
            derived = _entry_hours(data)
            if payroll_rules.enabled():
                # FF-22-R003 (founder, 27 Oct, final): the export always carries the raw exact minutes.
                exact = payroll_rules.recorded_minutes(data)
                extra = {"recorded_minutes": "" if exact is None else f"{exact:.2f}"}
            else:
                extra = {}
            rows.append({
                "staff_user_id": data.get("staff_user_id") or "",
                "staff_name": data.get("staff_name") or "",
                "clock_in": data.get("clock_in") or "",
                "clock_out": data.get("clock_out") or "",
                "break_minutes": data.get("break_minutes") or 0,
                "hours": "" if derived["hours"] is None else f"{derived['hours']:.2f}",
                "hours_state": derived["state"],
                "entry_id": record.get("id"),
                **extra,
            })

        filename = f"equinesync-payroll-export-{_now_iso()[:10]}.csv"
        manifest = {
            "status": "payroll_export_ready",
            "filename": filename,
            "content_type": "text/csv",
            "generated_at": _now_iso(),
            "filters": {
                "start_date": body.start_date,
                "end_date": body.end_date,
                "staff_user_id": body.staff_user_id,
                "staff_name": body.staff_name,
                "staff_name_filter": "retired" if staff_name_filter_retired else "legacy_until_backfill_verified",
            },
            # Free-text notes stay out of the export (FF-22-R009 privacy).
            "columns": ["staff_user_id", "staff_name", "clock_in", "clock_out", "break_minutes", "hours", "hours_state", "entry_id",
                        *(["recorded_minutes"] if payroll_rules.enabled() else [])],
            "row_count": len(rows),
            # Complete entries only; open and unreadable ones are counted, never added as zero.
            "total_hours": round(sum(float(row["hours"]) for row in rows if row["hours"]), 2),
            "hours_basis": "derived_not_approved",
            "hours_basis_note": "Clock-out minus clock-in minus recorded break. No paid-break, rounding, overtime or pay-period rule is applied.",
            "entries_open": sum(1 for row in rows if row["hours_state"] == "open"),
            "entries_needing_review": sum(1 for row in rows if row["hours_state"] == "invalid"),
            "entries_excluded_unreadable_clock_in": unreadable_clock_in,
            "entries_excluded_archived": archived,
            "rows": rows,
        }
        await write_audit(
            action="payroll_export_requested",
            user=user,
            collection="time_clock_entries",
            module_key="time-clock",
            metadata={
                "row_count": manifest["row_count"],
                "total_hours": manifest["total_hours"],
                "filters": manifest["filters"],
                "filename": filename,
            },
        )
        return manifest

    @router.get("/audit/backlog")
    async def backlog_audit_log(user=Depends(get_current_user)):
        if user.get("role") not in ADMIN_ROLES:
            raise HTTPException(403, "Permission denied")
        rows = await db[BACKLOG_AUDIT_COLLECTION].find(
            {"barn_id": user.get("barn_id") or DEFAULT_BARN_ID},
            {"_id": 0},
        ).sort("created_at", -1).to_list(250)
        fence = await health_fence.load(db, user, user.get("barn_id") or DEFAULT_BARN_ID)
        return [row for row in rows if automation_access.audit_visible(user, row)
                and not (fence and fence.hides_audit(row))]

    @router.get(
        "/reports/backlog-dashboard",
        dependencies=[Depends(require_capability("reporting:read", get_current_user))],
    )
    async def backlog_dashboard(as_of_date: Optional[str] = None, user=Depends(get_current_user)):
        require_permission(user, "reporting:read")
        from core.financial_report_projection import financial_read_allowed, invoice_report_rows
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        try: as_of = date.fromisoformat(as_of_date) if as_of_date else None
        except ValueError: raise HTTPException(422, "Use a valid report date.") from None
        financial = {"status": "not_authorized", "groups": [], "profit_loss_available": False}
        if financial_read_allowed(user):
            raw = await db.invoices.find({"barn_id": barn_id, "archived_at": {"$exists": False}}, {"_id": 0}).to_list(_REPORT_LIMIT + 1)
            expenses = await db.expenses.find({"barn_id": barn_id, "archived_at": {"$exists": False}}, {"_id": 0}).to_list(_REPORT_LIMIT + 1)
            financial = _financial_report_summary(await invoice_report_rows(db, user, raw[:_REPORT_LIMIT]),
                _expense_report_rows(expenses[:_REPORT_LIMIT]), as_of=as_of,
                truncated=len(raw)>_REPORT_LIMIT or len(expenses)>_REPORT_LIMIT, raw_invoices=raw[:_REPORT_LIMIT])
        # FF-37-R003: an ended assignment (archived_at set when it is ended) is history, not occupancy.
        stall_rows = await db.stall_assignments.find({"barn_id": barn_id, "archived_at": {"$exists": False}}, {"_id": 0}).to_list(500)
        health_due = await db.health_reminders.count_documents(await health_fence.scoped(
            db, user, "health_reminders", {"barn_id": barn_id, "data.status": {"$in": ["due", "expired"]}}, barn_id))
        occupied = sum(1 for s in stall_rows if (s.get("data") or {}).get("status") == "occupied")
        return {"occupancy": {"occupied": occupied, "total_stalls": len(stall_rows)}, "financial": financial,
                "health": {"due_or_expired": health_due}, "exports": {"excel": "export_ready", "pdf": "export_ready"}}

    @router.post(
        "/reports/custom-builder",
        dependencies=[Depends(require_capability("reporting:write", get_current_user))],
    )
    async def custom_report(body: CustomReportIn, user=Depends(get_current_user)):
        require_permission(user, "reporting:write")
        selected = [_module_for(k) for k in body.module_keys]
        return {
            "name": body.name,
            "module_keys": body.module_keys,
            "filters": body.filters,
            "columns": ["id", "created_at", "updated_at", "created_by", "data"],
            "status": "definition_valid",
            "collections": [m["collection"] for m in selected],
            "export_formats": ["xlsx", "pdf"],
        }

    @router.post(
        "/reports/export",
        dependencies=[Depends(require_capability("reporting:read", get_current_user))],
    )
    async def export_report(body: ReportExportIn, request: Request, response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "no-store, private"  # FF-31-R006: an export is never cached
        require_permission(user, "reporting:read")
        export_format = (body.format or "xlsx").lower()
        if export_format not in ("xlsx", "pdf"):
            raise HTTPException(422, "Export format must be xlsx or pdf")
        if not body.module_keys:
            raise HTTPException(422, "Choose at least one data source")

        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        selected = []
        # Each source once: a repeated key would scan it again and repeat its rows.
        for module_key in dict.fromkeys(body.module_keys):
            mod = _module_for(module_key)
            _require_module_permission(user, mod)
            selected.append(mod)

        # REP01a / FF-37-R010: filter first, then cap, through the same bounded
        # selection the native file export uses. The old path read the 250
        # most recently updated records per source, filtered those, and still
        # said "ready", so matching older records vanished without notice.
        from core import report_selection as selection
        from core import report_exports as rx
        until = selection.deadline()
        rows: List[Dict[str, Any]] = []
        sources: List[Dict[str, Any]] = []
        for mod in selected:
            query = {"barn_id": barn_id, "archived_at": {"$exists": False}}
            if mod["key"] == automation_access.MODULE:query = automation_access.query(user, query)
            query = await health_fence.scoped(db, user, mod["collection"], query, barn_id)
            def project(batch, mod=mod):
                return automation_access.project(user, batch) if mod["key"] == automation_access.MODULE else batch
            records, covered = await selection.select_records(
                db[mod["collection"]], query, "updated_at",
                # Filters see only what the report releases (core/report_exports.report_view).
                lambda raw, mod=mod: _matches_report_filters(rx.report_view(mod["collection"], raw), body.filters),
                project, until=until)
            sources.append({"module_key": mod["key"], "coverage": covered})
            # FF-37 export fences: the same fields the file exports release (core/report_exports.ALLOWED_FIELDS),
            # with secrets and provider account ids dropped at any depth. A fenced (health or financial) source
            # names no account in created_by / updated_by either: those are not on its screens.
            fenced = mod["collection"] in rx.ALLOWED_FIELDS
            for record in records:
                data = record.get("data") if isinstance(record.get("data"), dict) else {}
                rows.append({
                    "module_key": mod["key"],
                    "module_label": mod["label"],
                    "collection": mod["collection"],
                    "id": record.get("id"),
                    "created_at": record.get("created_at"),
                    "updated_at": record.get("updated_at"),
                    "created_by": None if fenced else record.get("created_by"),
                    "updated_by": None if fenced else record.get("updated_by"),
                    # FF-36-R005: a fenced source's server-only fields (an expense's kept original and corrections)
                    # are released through the same field list as the file exports, never from typed data.
                    "data": rx.fence_fields(mod["collection"], rx.sanitize_value(
                        rx.with_server_fields(mod["collection"], record, data))),
                })
        complete = all(source["coverage"]["exhaustive"] for source in sources)

        download_format = "csv" if export_format == "xlsx" else "json"
        # A partial file says so in its name, so it stays marked after download.
        partial_tag = "" if complete else "-partial"
        filename = f"{_safe_filename(body.name)}-{_now_iso()[:10]}{partial_tag}.{download_format}"
        manifest = {
            "name": body.name,
            # A capped source makes the manifest partial, never "ready".
            "status": "export_manifest_ready" if complete else "export_manifest_partial",
            "complete": complete,
            "sources": sources,
            "format": export_format,
            "download_format": download_format,
            "filename": filename,
            "content_type": "text/csv" if download_format == "csv" else "application/json",
            "generated_at": _now_iso(),
            "module_keys": [mod["key"] for mod in selected],
            "filters": body.filters,
            "columns": ["module_key", "module_label", "collection", "id", "created_at", "updated_at", "created_by", "updated_by", "data"],
            "row_count": len(rows),
            "rows": rows,
            "message": "Use this manifest for spreadsheet/PDF generation; no third-party export service is required to preview the data."
                       if complete else
                       f"Partial: a source matched more than {selection.CAP} records, so only the {selection.CAP} most "
                       "recently updated matches from it are included. Narrow the filters for a complete export.",
        }
        async def check():
            # FF-37-R001: the account, facility, role and grants are read again, uncached, before the rows leave, as the
            # native file export's release does (routes/report_exports.py). Access that changed while the sources were
            # read stops the export; the entry check alone would let it through.
            fresh = await selection.current_actor(get_current_user, request, user, until=until, db=db)
            require_permission(fresh, "reporting:read")
            for mod in selected:
                _require_module_permission(fresh, mod)
            return fresh
        fresh = await check()
        await write_audit(
            action="report_export_requested",
            user=fresh,
            collection=BACKLOG_AUDIT_COLLECTION,
            metadata={
                "format": export_format,
                "module_keys": [mod["key"] for mod in selected],
                "row_count": len(rows),
                "complete": complete,
                "filename": filename,
            },
        )
        await check()  # After the last awaited write, before release.
        return manifest

    from core import onboarding_commands as commands

    def setup_module_preflight(module_key):
        async def check(body, user, source_version):
            if source_version != "new": raise HTTPException(409, "This create requires a new setup editor.")
            mod = _module_for(module_key)
            _require_module_permission(user, mod, "write")
            _validate_record(mod, body.data)
            _require_finite_numbers(mod, body.data)
            allowed = {field["key"] for field in mod["fields"]}
            if set(body.data) - allowed: raise HTTPException(422, "This setup editor cannot change those fields.")
            # #1780: the delegator's reach, for every horse the row names, before the receipt is claimed
            await module_reach.require_reach(db, user, mod, user.get("barn_id") or DEFAULT_BARN_ID, {"data": body.data})
            if module_key == "stall-map" and facility_locations.enabled():
                await facility_locations.check_assignment(db, user.get("barn_id") or DEFAULT_BARN_ID, body.data)
            # Refused before the setup editor claims its receipt.
            await turnout_plans.check(db, user, user.get("barn_id") or DEFAULT_BARN_ID, module_key, body.data)
        return check

    from core.delegation import ReachUnchecked
    for module_key in ("stall-map", "pasture-schedule", "supply-inventory", "equipment"):
        # The create checks the reach again before any write, so its refusal, or a store that cannot answer it, then
        # releases the claim.
        commands.register_command(router, db=db, get_current_user=get_current_user, action=module_key, model=FeatureRecordIn,
                                  execute=commands.legacy_execute(create_record, extra={"module_key": module_key}), preflight=setup_module_preflight(module_key),
                                  refused_before_write=(ReachUnchecked, module_reach.ReachRefused))

    async def location_share_source(user):
        return await db[BACKLOG_LOCATION_SHARE_COLLECTION].find_one({"barn_id": user.get("barn_id") or DEFAULT_BARN_ID}, {"_id": 0})

    @router.get("/onboarding/sources/location-share")
    async def get_location_share_source(response: Response, user=Depends(get_current_user)):
        await commands.require_action(db, user, "location-share")
        response.headers["Cache-Control"] = "no-store"
        current = await location_share_source(user)
        return {"data": current or {"enabled": False, "title": "Barn Location Board", "note": "", "share_path": "/barn-locations"},
                "source_version": commands.version(current)}

    async def check_share(body, user, source_version):
        if user.get("role") not in ADMIN_ROLES: raise HTTPException(403, "Permission denied")
        if commands.version(await location_share_source(user)) != source_version:
            raise HTTPException(409, "Sharing settings changed. Review the current settings before publishing.")

    async def save_share(body, request, user, source_version):
        await check_share(body, user, source_version)
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        current = await db[BACKLOG_LOCATION_SHARE_COLLECTION].find_one({"barn_id": barn_id})
        if commands.version({k: v for k, v in current.items() if k != "_id"} if current else None) != source_version:
            raise HTTPException(409, "Sharing settings changed while saving.")
        stamp = _now_iso()
        fields = {"id": current["id"] if current else new_id(), "barn_id": barn_id, "enabled": body.enabled,
                  "title": body.title.strip() or "Barn Location Board", "note": body.note or "", "share_path": "/barn-locations",
                  "created_at": current.get("created_at") if current else stamp, "created_by": current.get("created_by") if current else user["id"],
                  "updated_at": stamp, "updated_by": user["id"]}
        await commands.cas_fields(db[BACKLOG_LOCATION_SHARE_COLLECTION], {"barn_id": barn_id}, current, fields, identity_field="barn_id")
        await write_audit(action="barn_location_share_updated", user=user, collection=BACKLOG_LOCATION_SHARE_COLLECTION,
                          record_id=fields["id"], before=current, after=fields, metadata={"enabled": fields["enabled"]})
        return {"id": fields["id"], "source_version": commands.version(await location_share_source(user))}

    commands.register_command(router, db=db, get_current_user=get_current_user, action="location-share", model=BarnLocationShareIn,
                              execute=save_share, preflight=check_share, data_fields={"enabled", "title", "note"})
    async def arena_share_source(user):
        return await db[BACKLOG_ARENA_SHARE_COLLECTION].find_one({"barn_id": user.get("barn_id") or DEFAULT_BARN_ID}, {"_id": 0})

    @router.get("/onboarding/sources/arena-share")
    async def get_arena_share_source(response: Response, user=Depends(get_current_user)):
        await commands.require_action(db, user, "arena-share")
        response.headers["Cache-Control"] = "no-store"
        current = await arena_share_source(user)
        return {"data": current or {"enabled": False, "title": "Arena Schedule", "note": "", "share_path": "/arena-schedule"},
                "source_version": commands.version(current)}

    async def check_arena_share(body, user, source_version):
        if user.get("role") not in ADMIN_ROLES: raise HTTPException(403, "Permission denied")
        if commands.version(await arena_share_source(user)) != source_version:
            raise HTTPException(409, "Sharing settings changed. Review the current settings before publishing.")

    async def save_arena_share(body, request, user, source_version):
        await check_arena_share(body, user, source_version)
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        current = await db[BACKLOG_ARENA_SHARE_COLLECTION].find_one({"barn_id": barn_id})
        if commands.version({k: v for k, v in current.items() if k != "_id"} if current else None) != source_version:
            raise HTTPException(409, "Sharing settings changed while saving.")
        stamp = _now_iso()
        fields = {"id": current["id"] if current else new_id(), "barn_id": barn_id, "enabled": body.enabled,
                  "title": body.title.strip() or "Arena Schedule", "note": body.note or "", "share_path": "/arena-schedule",
                  "created_at": current.get("created_at") if current else stamp, "created_by": current.get("created_by") if current else user["id"],
                  "updated_at": stamp, "updated_by": user["id"]}
        await commands.cas_fields(db[BACKLOG_ARENA_SHARE_COLLECTION], {"barn_id": barn_id}, current, fields, identity_field="barn_id")
        await write_audit(action="arena_schedule_share_updated", user=user, collection=BACKLOG_ARENA_SHARE_COLLECTION,
                          record_id=fields["id"], before=current, after=fields, metadata={"enabled": fields["enabled"]})
        return {"id": fields["id"], "source_version": commands.version(await arena_share_source(user))}

    commands.register_command(router, db=db, get_current_user=get_current_user, action="arena-share", model=ArenaScheduleShareIn,
                              execute=save_arena_share, preflight=check_arena_share, data_fields={"enabled", "title", "note"})
    from core import recovery_workspace as workspace
    from core.editor_commands import register_editor_command

    class ModuleActionBody(BaseModel):
        target_id: str
        data: Dict[str, Any] = {}

    async def workspace_module_source(user, context):
        await workspace.authorize(db, user, context)
        mod = _module_for(context["subject_id"])
        rows=await db[mod["collection"]].find({"barn_id": user.get("barn_id") or DEFAULT_BARN_ID, "archived_at": {"$exists": False}}, {"_id": 0}).sort("id", 1).to_list(10001)
        if len(rows)>10000:raise HTTPException(409,'The current record review exceeds its safe bound.')
        return rows

    @router.get("/editor-sources/workspace_module")
    async def workspace_module_version(subject_id: str, response: Response, review: bool=False, user=Depends(get_current_user)):
        context = {"adapter": "workspace_module", "subject_id": subject_id, "source_version": workspace.SOURCE_VERSION}
        response.headers["Cache-Control"] = "no-store"
        rows=await workspace_module_source(user, context)
        result={"source_version":commands.version(rows)}
        if review:
            allowed={f['key'] for f in _module_for(subject_id)['fields']}
            result['review']=[{'label':'record','values':{'id':row['id'],**{k:v for k,v in row.get('data',{}).items() if k in allowed}}} for row in rows]
        return result

    def register_module_action(action):
        async def preflight(parsed, user, context, base):
            rows = await workspace_module_source(user, context)
            if base != commands.version(rows): raise HTTPException(409, "The module changed. Review current records before acting.")
            target = next((row for row in rows if row["id"] == parsed.target_id), None)
            if not target: raise HTTPException(404, "Current record not found.")
            stalls = context["subject_id"] == "stall-map" and facility_locations.enabled()
            if action != "update":  # FF-25-R004: refused before the receipt is claimed
                await tack_loans.check_archive(db, target["barn_id"], context["subject_id"], target["id"])
            if action == "update":
                mod = _module_for(context["subject_id"])
                allowed = {field["key"] for field in mod["fields"]}
                if set(parsed.data) - allowed: raise HTTPException(422, "This editor cannot change those fields.")
                _validate_record(mod, {**target.get("data", {}), **parsed.data})
                if context["subject_id"] == "arena-schedule":
                    # The save's own checks, which only read: their refusals come before the receipt is claimed, with
                    # their reason, instead of holding every action on the page. The save still checks in its transaction.
                    from core import arena_admission
                    await arena_admission.classify(db, target["barn_id"], {**target.get("data", {}), **parsed.data}, None,
                                                   exclude_record_id=target["id"], previous=target.get("data") or {})
                if stalls:  # FF-18-R006 refusals come before the receipt is claimed
                    await facility_locations.check_assignment(db, target["barn_id"], {**target.get("data", {}), **parsed.data}, existing=target)
            elif stalls:
                if set(parsed.data) - {"end_reason"} or not str(parsed.data.get("end_reason") or "").strip():
                    raise HTTPException(422, {"code": "end_reason_required", "message": "Say why this assignment is ending."})
            elif parsed.data: raise HTTPException(422, "Archiving does not edit record fields.")
        async def execute(parsed, request, user, context, base, request_id):
            from core.editor_commands import ModuleActionNotApplied
            from core.tenancy import resolve_barn_id
            def nothing_saved(refusal, message=None):  # the receipt says so, and the page is free again
                return ModuleActionNotApplied({"actor_id": user["id"], "barn_id": resolve_barn_id(user), "request_id": request_id,
                    "action": action, "subject_id": context["subject_id"], "target_id": parsed.target_id,
                    "effect": "not_recorded"}, message or refusal.detail)
            try:  # these only read, as they do before the claim
                await preflight(parsed, user, context, base)
                rows = await workspace_module_source(user, context)
                if commands.version(rows) != base: raise HTTPException(409, "The current record changed.")
            except HTTPException as refusal:
                if 400 <= refusal.status_code < 500 and context["subject_id"] in SAVES_THAT_MARK_THEIR_WRITE:
                    raise nothing_saved(refusal) from refusal
                raise
            target = next(row for row in rows if row["id"] == parsed.target_id)
            request.state.editor_record_version = commands.version(target)
            if parsed.data.get("end_reason"): request.state.editor_end_reason = str(parsed.data["end_reason"]).strip()[:500]
            request.state.editor_write_started = False
            try:
                if action == "update": await _update_record(context["subject_id"], parsed.target_id, FeatureRecordIn(data=parsed.data), request, user)
                else: await _archive_record(context["subject_id"], parsed.target_id, request, user)
            except HTTPException as refusal:
                if context["subject_id"] not in SAVES_THAT_MARK_THEIR_WRITE: raise
                # FF-25-R010: someone else's change landed between this save's read and its write, so it wrote nothing.
                if isinstance(refusal, commands.FieldConflict):
                    raise nothing_saved(refusal, "The record changed while this action was being submitted.") from refusal
                if isinstance(refusal, tack_loans.ArchiveUndone): raise nothing_saved(refusal) from refusal
                # Otherwise only where every step before the write is known to read, and only while the save says it
                # hasn't begun.
                if 400 <= refusal.status_code < 500 and getattr(request.state, "editor_write_started", True) is False:
                    raise nothing_saved(refusal) from refusal
                raise
            return {"id": parsed.target_id, "ok": True}
        register_editor_command(router, db=db, get_current_user=get_current_user, adapter="workspace_module", action=action,
            model=ModuleActionBody, authorize=workspace.authorize, execute=execute, preflight=preflight)

    register_module_action("update")
    register_module_action("archive")
    return router
