"""core/report_exports.py — native Excel and PDF report files (FD-2026-09-09-14).

Founder decision, 9 Sep 2026: export formats for launch are manifest
download, native Excel, and PDF for customer-facing finance, provider,
horse, task, inventory, and compliance reports. CSV may remain a
support/admin utility; customer-facing export claims should be Excel/PDF
where reports are sold as business records. Until this module, the advanced
reports produced audited export manifests only (RF12); the manifest stays,
and the two binary formats are generated here.

Two generators and one table model:

* ``write_xlsx(sheets)`` writes a real ``.xlsx`` workbook (Office Open XML
  SpreadsheetML, one worksheet per sheet, inline strings, numbers as
  numbers) with the standard library only, so no new dependency is needed
  to produce a file Excel, Numbers, and LibreOffice open natively.
* ``write_pdf(title, sheets, ...)`` writes a landscape PDF with PyMuPDF,
  which the backend already depends on: a title block, one section per
  sheet with a header row and wrapped-or-truncated cells, page numbers.
* ``Sheet`` is ``(title, columns, rows)`` where rows are lists aligned to
  ``columns``. ``sheet_from_records`` flattens Mongo records into that
  shape: top-level scalars plus ``data.*`` scalars (the backlog module
  shape), lists joined, nested dicts serialised, secret-shaped keys
  dropped, preferred columns first.

The six report families (``FAMILIES``) name the collections each one reads,
the read capability each source needs, and the preferred columns. Barn
scoping and the ``archived_at`` rule are applied by the route, not here.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
import textwrap
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

from core.barn_scope import BARN_MANAGEMENT_ROLES

FORMAT_XLSX = "xlsx"
FORMAT_PDF = "pdf"
FORMAT_MANIFEST = "manifest"
FORMATS = (FORMAT_XLSX, FORMAT_PDF, FORMAT_MANIFEST)

# FF-31-R006: an export carries barn or provider records (health, finance), so no browser, proxy or shared cache
# may store it. Every export response sends this, the barn's and the provider's alike.
NO_STORE = {"Cache-Control": "no-store, private"}

CONTENT_TYPES = {
    FORMAT_XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    FORMAT_PDF: "application/pdf",
    FORMAT_MANIFEST: "application/json",
}

# Keys never exported, whatever collection they sit in.
SECRET_KEY_PATTERN = re.compile(r"(password|secret|token|api_key|apikey|_hash$|^hash$|private_key|client_secret)", re.I)
# Keys that are internal plumbing rather than business-record columns.
INTERNAL_KEYS = frozenset({"_id", "tenant_id"})
# Lead ruling 4b (11 Nov 2026): owners and staff never read a provider's account id. A provider is named by name and
# role; their account id stays out of every report, at any depth (an assignment, a provider row, an invoice, a
# medication order's source), whatever the collection or path.
PROVIDER_ACCOUNT_KEYS = frozenset({"provider_user_id", "provider_user_ids"})


def _withheld(key: str) -> bool:
    return key in INTERNAL_KEYS or key in PROVIDER_ACCOUNT_KEYS or bool(SECRET_KEY_PATTERN.search(key))


_STAMPS = ("id", "created_at", "updated_at")
# FF-37 export fences (lead, 11 Nov 2026): a report of health or financial records releases only the fields the
# people who may read them already see on their screens, never "every stored field". Rows are free-form (a module
# record's ``data`` takes any key a client sends), so a field that is not named here never leaves, and new fields
# stay out until someone adds them on purpose. Shared by the family exports, the custom-builder file and the legacy
# manifest (routes/report_exports.py, routes/backlog.py). Account ids (``created_by``, ``recorded_by``, a
# correction's ``by_user_id``) are not on those screens, so they are not here.
ALLOWED_FIELDS: Dict[str, Tuple[str, ...]] = {
    # Finance. Owner and provider invoices have their own projection (core/financial_report_projection.py).
    # A refund or dispute can leave ``status`` as it was, so their own fields stay, or a refunded payment would read
    # as paid in full: Stripe's webhooks (routes/subscriptions_webhook_handlers.py) and an admin refund
    # (routes/admin_billing_actions.py) each record it under their own names.
    "payments": ("id", "subscription_id", "amount_cents", "currency", "status", "processed_at",
                 "stripe_payment_intent_id", "failure_message", "stripe_amount_refunded_cents", "stripe_refunded_at",
                 "refunded_amount_cents", "last_refunded_at", "stripe_dispute_status", "stripe_disputed_at"),
    "expenses": _STAMPS + ("vendor", "category", "amount", "currency", "spent_at", "expense_date", "receipt_url",
                           "notes", "status",
                           # FF-36-R005 (Finance, 11 Nov): what the Expenses screen and the financial dashboard show
                           # for a corrected expense: its original amount and currency and which version that is
                           # (ORIGINAL_SHOWN), how many corrections, and whether it was reviewed. Server-written
                           # fields only (see SERVER_FIELDS). The corrections themselves are not on a screen.
                           "original", "correction_count", "review_status"),
    "payment_profiles": _STAMPS + ("owner_name", "provider", "autopay_status", "customer_ref", "notes"),
    "recurring_billing_rules": _STAMPS + ("name", "owner_name", "horse_name", "amount", "frequency",
                                          "next_run_date", "status"),
    # Health.
    "health_reminders": _STAMPS + ("horse_name", "reminder_type", "due_date", "provider", "status", "notes"),
    "health_documents": _STAMPS + ("horse_name", "document_type", "document_url", "shared_with", "expires_at",
                                   "notes"),
    # Module records and the care engine's farrier visits share the collection.
    "farrier_history": _STAMPS + ("horse_id", "horse_name", "farrier_name", "service_type", "scheduled_at",
                                  "completed_at", "status", "notes", "date", "shoes_on", "cost", "next_visit_due",
                                  "trim_notes"),
    "medication_administration_logs": _STAMPS + ("horse_name", "medication_name", "dosage", "administered_at",
                                                 "administered_by", "status", "notes", "corrections"),
    "injury_lameness_cases": _STAMPS + ("horse_name", "case_title", "severity", "observed_at", "status",
                                        "care_plan", "notes"),
    "weight_condition_entries": _STAMPS + ("horse_name", "recorded_at", "weight_lbs", "body_condition", "notes"),
    # Providers: named by name and role (category), never by account (PROVIDER_ACCOUNT_KEYS).
    "service_providers": ("id", "name", "company", "category", "provider_type", "email", "phone", "address", "notes",
                          "is_primary_for_barn", "status", "created_at"),
    "horse_provider_assignments": ("id", "horse_id", "provider_id", "provider_name", "category", "status",
                                   "interval_days", "is_primary_for_horse", "last_service_date", "next_due_date",
                                   "notes", "created_at"),
    # FF-37-R011: these drafts come from fixed rules, so the number they carry is not a confidence; it is not exported.
    "automation_suggestions": _STAMPS + ("suggestion_type", "subject", "summary", "status"),
    # Compliance (lead's review of #1950): what Forms & Signatures and My Documents show of a request, and its template
    # (the report has always led with it). An acknowledgement offered in the app is reported as those screens say it,
    # its state and version (core/acknowledgement_receipts.report_fields, with that switch on). Never the
    # acknowledgement itself (who offered, who answered and how, the hashes), who must sign or has, the guardian copies,
    # the DocuSign attempt, the signed copy's storage, the boarding term or any account id (core/document_workflows
    # PRIVATE_DOCUMENT_FIELDS and more).
    "document_requests": _STAMPS + ("template_id", "display_name", "document_type", "minor_status",
                                    "required_signer_count", "status", "purpose", "due_at", "expires_at",
                                    "acknowledgement_state", "acknowledgement_version"),
}
# Fields a source carries only while a switch is on (added by the export route); off, they aren't offered as columns.
def _switched_fields() -> Dict[str, Tuple[Tuple[str, ...], bool]]:
    from core import acknowledgement_receipts   # call time: harnesses stub core modules
    return {"document_requests": (("acknowledgement_state", "acknowledgement_version"), acknowledgement_receipts.enabled())}


def allowed_now(collection: Optional[str]) -> Optional[Tuple[str, ...]]:
    """``ALLOWED_FIELDS`` for a source, less the fields its switch keeps out while off."""
    allowed = ALLOWED_FIELDS.get(collection or "")
    if allowed is None:
        return None
    fields, on = _switched_fields().get(collection or "", ((), True))
    return allowed if on else tuple(f for f in allowed if f not in fields)


# What a dose correction shows on screen: when, what, why, and the values before and after; not who (an account id).
CORRECTION_FIELDS = ("at", "action", "reason", "before", "after")
# Fields only the server writes, kept beside a record's ``data``. A same-named key a client typed into ``data`` never
# stands in for them in a report: it is dropped, and the record's own field (when there is one) is used.
SERVER_FIELDS: Dict[str, Tuple[str, ...]] = {
    "expenses": ("original", "correction_count", "review_status"),   # FF-36-R005
}
# An expense's kept original shows only what its screens show: the amount, its currency and which version it is
# (FF-36-R005). Anything else kept in it, such as the account that saved it, never leaves.
ORIGINAL_SHOWN = ("amount", "currency", "basis")

MAX_ROWS_PER_SOURCE = 2000
MAX_CELL_CHARS = 2000


@dataclass
class Source:
    key: str
    label: str
    collection: str
    read_capability: str
    preferred_columns: Tuple[str, ...] = ()
    sort_field: str = "created_at"
    # Beyond the capability, the only roles whose own screens show these records; None: everyone who holds it.
    roles: Optional[FrozenSet[str]] = None


@dataclass
class Family:
    key: str
    label: str
    description: str
    sources: List[Source] = field(default_factory=list)


@dataclass
class Sheet:
    title: str
    columns: List[str]
    rows: List[List[Any]]
    source_key: Optional[str] = None
    collection: Optional[str] = None
    is_context: bool = False


FAMILIES: Dict[str, Family] = {
    "finance": Family(
        "finance", "Finance",
        "Owner invoices, subscription payments, expenses, and provider invoices for the barn.",
        [
            Source("invoices", "Owner invoices", "invoices", "financial:read",
                   ("id", "invoice_number", "owner_id", "horse_id", "status", "total", "due_date", "paid_at",
                    "created_at")),
            Source("payments", "Payments", "payments", "financial:read",
                   ("id", "subscription_id", "amount_cents", "status", "processed_at", "stripe_payment_intent_id")),
            Source("expenses", "Expenses", "expenses", "financial:read",
                   ("id", "vendor", "category", "amount", "spent_at", "expense_date", "status", "notes", "created_at")),
            Source("provider_invoices", "Provider invoices", "provider_invoices", "financial:read",
                   ("id", "billed_by", "provider_name", "horse_name", "owner_id", "status", "total",
                    "platform_fee_cents", "paid_at", "created_at")),
        ],
    ),
    "provider": Family(
        "provider", "Provider",
        "Service providers, their horse assignments, service requests, and the invoices they issued.",
        [
            Source("service_providers", "Service providers", "service_providers", "operations:read",
                   ("id", "name", "category", "provider_type", "email", "phone", "status", "created_at")),
            Source("horse_provider_assignments", "Horse assignments", "horse_provider_assignments",
                   "operations:read", ("id", "horse_id", "provider_id", "provider_name", "category", "status",
                                       "created_at")),
            Source("service_requests", "Service requests", "service_requests", "operations:read",
                   ("id", "horse_id", "provider_id", "category", "status", "requested_for", "created_at")),
            Source("provider_invoices", "Provider invoices", "provider_invoices", "financial:read",
                   ("id", "billed_by", "provider_name", "horse_name", "status", "total", "paid_at", "created_at")),
        ],
    ),
    "horse": Family(
        "horse", "Horse",
        "The horse roster with vaccine and Coggins reminders, farrier history, medication logs, and injury cases.",
        [
            Source("horses", "Horses", "horses", "operations:read",
                   ("id", "name", "breed", "age", "sex", "owner_id", "trainer_id", "stall", "status", "created_at"),
                   sort_field="name"),
            Source("health_reminders", "Vaccines & Coggins", "health_reminders", "health:read",
                   ("id", "horse_name", "reminder_type", "due_date", "provider", "status", "notes")),
            Source("farrier_history", "Farrier history", "farrier_history", "health:read",
                   ("id", "horse_name", "farrier_name", "scheduled_at", "completed_at", "service_type", "status",
                    "notes")),
            Source("medication_logs", "Medication logs", "medication_administration_logs", "health:read",
                   ("id", "horse_name", "medication_name", "dosage", "administered_at", "administered_by", "status",
                    "notes")),
            Source("injury_cases", "Injury & lameness", "injury_lameness_cases", "health:read",
                   ("id", "horse_name", "case_title", "severity", "observed_at", "status", "care_plan", "created_at")),
        ],
    ),
    "task": Family(
        "task", "Task",
        "Task Engine tasks and staff shifts.",
        [
            Source("tasks", "Tasks", "tasks", "operations:read",
                   ("id", "title", "category", "status", "priority", "assignee_user_id", "assignee_role",
                    "scheduled_at", "completed_at", "created_at"), sort_field="scheduled_at"),
            Source("staff_shifts", "Staff shifts", "staff_shifts", "staff:read",
                   ("id", "staff_name", "staff_user_id", "role", "shift_date", "start_time", "end_time", "status")),
        ],
    ),
    "inventory": Family(
        "inventory", "Inventory",
        "Supply inventory and equipment.",
        [
            Source("inventory", "Inventory", "inventory", "operations:read",
                   ("id", "name", "category", "quantity", "unit", "reorder_at", "vendor", "status", "updated_at"),
                   sort_field="name"),
            Source("equipment", "Equipment & tack", "equipment_items", "operations:read",
                   ("id", "name", "category", "assigned_to", "condition", "location", "serial_number")),
        ],
    ),
    "compliance": Family(
        "compliance", "Compliance",
        "Health documents with expiry dates, document requests and their acknowledgement state, and digital forms.",
        [
            Source("health_documents", "Health documents", "health_documents", "health:read",
                   ("id", "horse_name", "document_type", "expires_at", "shared_with", "notes", "created_at")),
            # The lead's review of #1962: an export shows a reader no more than their own screens show them. Forms &
            # Signatures lists the barn's requests to its management only (routes/document_signatures
            # DOCUMENT_MANAGER_ROLES), so only they are offered this source. After its id (every source leads with
            # it), it names a request as that screen does, all fields its fence keeps (ALLOWED_FIELDS).
            Source("document_requests", "Document requests", "document_requests", "document_forms:read",
                   ("id", "display_name", "document_type", "status", "acknowledgement_state", "acknowledgement_version",
                    "due_at", "expires_at", "purpose", "minor_status", "required_signer_count", "created_at",
                    "updated_at", "template_id"),
                   roles=BARN_MANAGEMENT_ROLES),
            Source("digital_forms", "Forms & signatures", "digital_forms", "document_forms:read",
                   ("id", "form_name", "recipient", "status", "signed_at", "created_at")),
        ],
    ),
}
FAMILY_KEYS = tuple(FAMILIES)

# FD-27 (the lead on #1700, 16 Dec 2026): an export shows a reader no more than their own screens show them (#1962). The
# sources keyed by a horse, and the field each names it by: a custodian the horse's owner removed exports none of that
# horse's rows, their own service requests on it included, and a task naming it at all is left out, as /tasks/today
# leaves it out. The barn's own records (invoices, provider invoices, expenses, providers, shifts, inventory and
# equipment) keep the barn's full view. Document requests and forms follow their own screens, which don't fence. The
# health sources keep core/health_module_fence.
HORSE_FENCED_FIELDS: Dict[str, str] = {
    "horses": "id",
    "horse_provider_assignments": "horse_id",
    "service_requests": "horse_id",
    "tasks": "linked_horse_ids",
}


async def horse_fence_scoped(db, user: Optional[Dict[str, Any]], collection: str, query: Dict[str, Any],
                             barn_id: Optional[str]) -> Dict[str, Any]:
    """``query`` for an export of ``collection``, less the horses whose owner removed the reader. In the query, so the
    rows, the counts, the filters and the preview all agree. The same query for anyone the fence doesn't reach."""
    field = HORSE_FENCED_FIELDS.get(collection)
    if not field:
        return query
    from core.horse_scope import fence_clause   # call time: harnesses stub core modules
    clause = await fence_clause(db, user, field, barn_id)
    if not clause:
        return query
    return {"$and": [query, clause]} if field in query else {**query, **clause}


def family_view(fam: Family) -> Dict[str, Any]:
    return {
        "key": fam.key, "label": fam.label, "description": fam.description,
        "formats": list(FORMATS),
        "sources": [{"key": s.key, "label": s.label, "collection": s.collection,
                     "read_capability": s.read_capability} for s in fam.sources],
    }


# --- records → table ------------------------------------------------------------------------

def sanitize_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): sanitize_value(v) for k, v in value.items() if not _withheld(str(k))}
    if isinstance(value, (list, tuple)):
        return [sanitize_value(v) for v in value]
    return value


def _cell(value: Any) -> Any:
    value = sanitize_value(value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, (list, tuple)):
        return "; ".join(str(_cell(v)) for v in value)[:MAX_CELL_CHARS]
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True, default=str)[:MAX_CELL_CHARS]
    return str(value)[:MAX_CELL_CHARS]


def flatten_record(record: Dict[str, Any]) -> Dict[str, Any]:
    """Top-level fields plus the backlog ``data.*`` fields, secrets and
    internals dropped. ``data`` keys win over a top-level key of the same
    name only when the top-level one is empty."""
    out: Dict[str, Any] = {}
    for key, value in (record or {}).items():
        if key == "data" or _withheld(key):
            continue
        out[key] = value
    data = (record or {}).get("data")
    for key, value in (data if isinstance(data, dict) else {}).items():
        if _withheld(key):
            continue
        if key not in out or out[key] in (None, ""):
            out[key] = value
    return out


def fence_fields(collection: Optional[str], fields: Dict[str, Any]) -> Dict[str, Any]:
    """Keep only a fenced collection's allowed fields (``ALLOWED_FIELDS``); any other collection's fields pass."""
    allowed = ALLOWED_FIELDS.get(collection or "")
    if allowed is None:
        return fields
    out = {key: fields[key] for key in allowed if key in fields}
    if isinstance(out.get("original"), dict):
        out["original"] = {k: out["original"][k] for k in ORIGINAL_SHOWN if k in out["original"]}
    if isinstance(out.get("corrections"), list):
        # A correction's before and after hold whichever record fields changed; only allowed ones are shown here.
        out["corrections"] = [{k: ({f: v for f, v in c[k].items() if f in allowed} if isinstance(c[k], dict) else c[k])
                               for k in CORRECTION_FIELDS if k in c}
                              for c in out["corrections"] if isinstance(c, dict)]
    return out


def _issuer_named_by_kind(fields: Dict[str, Any]) -> Dict[str, Any]:
    # A provider invoice's projection names its issuer by account (core/billing_projection.py: issuer_id is the
    # provider's user id). The report keeps the kind and the provider's name, not the account (ruling 4b).
    if fields.get("issuer_kind") == "provider":
        return {k: v for k, v in fields.items() if k != "issuer_id"}
    return fields


def with_server_fields(collection: Optional[str], record: Dict[str, Any], fields: Dict[str, Any]) -> Dict[str, Any]:
    """``fields`` with the collection's server-only fields taken from the record itself, never from typed data."""
    names = SERVER_FIELDS.get(collection or "", ())
    if not names:
        return fields
    out = {k: v for k, v in fields.items() if k not in names}
    out.update({k: (record or {})[k] for k in names if k in (record or {})})
    return out


def report_view(collection: Optional[str], record: Dict[str, Any]) -> Dict[str, Any]:
    """One record as a report may show it: flattened (secrets, internals and provider account ids dropped), then
    held to the collection's allowed fields when it has them. Report filters match this view too, so a filter on a
    field the report withholds matches nothing rather than telling which rows hold a guessed value."""
    return fence_fields(collection, _issuer_named_by_kind(with_server_fields(collection, record, flatten_record(record))))


def fenced_records(collection: Optional[str], records: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [report_view(collection, r) for r in records]


def sheet_from_records(title: str, records: Iterable[Dict[str, Any]], preferred: Sequence[str] = (),
                       *, source_key: Optional[str] = None, collection: Optional[str] = None) -> Sheet:
    flat = [flatten_record(r) for r in records]
    seen: Dict[str, None] = {}
    for row in flat:
        for key in row:
            seen.setdefault(key, None)
    columns = [c for c in preferred if c in seen] + sorted(k for k in seen if k not in preferred)
    rows = [[_cell(row.get(c)) for c in columns] for row in flat]
    return Sheet(title=title, columns=columns, rows=rows, source_key=source_key, collection=collection)


def rows_digest(sheets: Sequence[Sheet]) -> str:
    """FF-37-R011 (``report_release_integrity``): one digest of what a report released, whatever its format: each
    sheet's title, columns and cells in order, as canonical JSON. The same rows give the same digest in an Excel file,
    a PDF and a manifest, so a file someone holds can be checked against the audit entry of its release."""
    payload = [{"title": s.title, "columns": list(s.columns), "rows": s.rows} for s in sheets if not s.is_context]
    text = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def bytes_digest(content: bytes) -> str:
    """The sha256 of the exact bytes released."""
    return "sha256:" + hashlib.sha256(content).hexdigest()


def context_lines(context: Dict[str, Any]) -> List[str]:
    lines = ["Report selection and coverage (" + context["version"] + ")",
             "Effective criteria: " + json.dumps(context["criteria"], sort_keys=True, ensure_ascii=True),
             "Requested criteria: " + json.dumps(context["requested_criteria"], sort_keys=True, ensure_ascii=True),
             "Read window UTC: " + context["read_started_at_utc"] + " to " + context["read_completed_at_utc"],
             "Generated UTC: " + context["generated_at_utc"],
             "As of: " + context["as_of"], context["timezone_basis"],
             "Coverage: " + context["coverage_state"], "Totals: " + context["totals_basis"],
             "Skipped sources: " + (", ".join(context["skipped_sources"]) or "None"),
             context["pdf_cell_text"]]
    if context.get("period"):  # FF-37-R002 (report_settings)
        p = context["period"]
        lines.append("Period: " + p["label"] + (f" ({p['start_local']} to {p['end_local']})" if p.get("start_local") else "")
                     + "; time zone " + p["timezone"])
    if context.get("view"):
        v = context["view"]
        lines.append("View: " + v["view"] + (f", grouped by {v['group_by']}" if v.get("group_by") else ""))
    if context.get("rows_digest"):
        lines.append("Rows digest: " + context["rows_digest"])
    lines.extend(json.dumps(source, sort_keys=True, ensure_ascii=True) for source in context["sources"])
    return lines


# --- XLSX (SpreadsheetML, standard library only) ---------------------------------------------

_SHEET_TITLE_BAD = re.compile(r"[\[\]\*\?/\\:]")


def _sheet_title(title: str, index: int, used: set) -> str:
    base = _SHEET_TITLE_BAD.sub(" ", title or f"Sheet{index}").strip()[:31] or f"Sheet{index}"
    name, n = base, 2
    while name.lower() in used:
        suffix = f" ({n})"
        name = base[:31 - len(suffix)] + suffix
        n += 1
    used.add(name.lower())
    return name


def _col_letter(index: int) -> str:
    letters = ""
    n = index + 1
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _xml_text(value: Any) -> str:
    # XML 1.0 forbids most control characters; strip them rather than fail the file.
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value))
    return escape(text)


def _sheet_xml(sheet: Sheet) -> str:
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">']
    if sheet.columns:
        out.append("<cols>")
        for i, col in enumerate(sheet.columns):
            longest = max([len(str(col))] + [len(str(r[i])) for r in sheet.rows[:200] if i < len(r)])
            width = min(max(10, longest + 2), 60)
            out.append(f'<col min="{i + 1}" max="{i + 1}" width="{width}" customWidth="1"/>')
        out.append("</cols>")
    out.append("<sheetData>")
    header = "".join(
        f'<c r="{_col_letter(i)}1" t="inlineStr" s="1"><is><t>{_xml_text(col)}</t></is></c>'
        for i, col in enumerate(sheet.columns))
    out.append(f'<row r="1">{header}</row>')
    for r_index, row in enumerate(sheet.rows, start=2):
        cells = []
        for c_index, value in enumerate(row):
            ref = f"{_col_letter(c_index)}{r_index}"
            if isinstance(value, bool):
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{"yes" if value else "no"}</t></is></c>')
            elif isinstance(value, (int, float)) and value == value and abs(value) != float("inf"):
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            elif value in (None, ""):
                continue
            else:
                alignment = ' s="2"' if sheet.is_context else ''
                cells.append(f'<c r="{ref}"{alignment} t="inlineStr"><is><t xml:space="preserve">{_xml_text(value)}</t></is></c>')
        height = ' ht="60" customHeight="1"' if sheet.is_context else ''
        out.append(f'<row r="{r_index}"{height}>{"".join(cells)}</row>')
    out.append("</sheetData></worksheet>")
    return "".join(out)


_CONTENT_TYPES_HEAD = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    '<Override PartName="/xl/styles.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
    '<Override PartName="/docProps/core.xml" '
    'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
    '<Override PartName="/docProps/app.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
)
_ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="xl/workbook.xml"/>'
    '<Relationship Id="rId2" '
    'Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" '
    'Target="docProps/core.xml"/>'
    '<Relationship Id="rId3" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" '
    'Target="docProps/app.xml"/>'
    '</Relationships>'
)
_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment wrapText="1" vertical="top"/></xf></cellXfs>'
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    '</styleSheet>'
)


def write_xlsx(sheets: Sequence[Sheet], *, title: str = "EquineSync report",
               generated_at: Optional[datetime] = None, context: Optional[Dict[str, Any]] = None) -> bytes:
    """A complete ``.xlsx`` package. Every sheet gets a bold header row and
    column widths; strings are inline (no shared-string table), numbers
    are numeric cells."""
    if not sheets:
        sheets = [Sheet("Report", ["note"], [["No rows"]])]
    if context is not None:
        sheets = list(sheets) + [Sheet("Report context", ["Selection and coverage"],
            [[part] for line in context_lines(context) for part in textwrap.wrap(line, width=120,
                replace_whitespace=False, drop_whitespace=False, break_on_hyphens=False)], is_context=True)]
    stamp = (generated_at or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    used: set = set()
    names = [_sheet_title(s.title, i + 1, used) for i, s in enumerate(sheets)]
    content_types = [_CONTENT_TYPES_HEAD]
    workbook_sheets, wb_rels = [], []
    for i, name in enumerate(names, start=1):
        content_types.append(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
        workbook_sheets.append(f'<sheet name="{_xml_text(name)}" sheetId="{i}" r:id="rId{i}"/>')
        wb_rels.append(
            f'<Relationship Id="rId{i}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            f'Target="worksheets/sheet{i}.xml"/>')
    styles_rid = len(names) + 1
    wb_rels.append(
        f'<Relationship Id="rId{styles_rid}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>')
    content_types.append("</Types>")
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets>{"".join(workbook_sheets)}</sheets></workbook>')
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'{"".join(wb_rels)}</Relationships>')
    core = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f'<dc:title>{_xml_text(title)}</dc:title><dc:creator>EquineSync</dc:creator>'
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{stamp}</dcterms:created>'
        f'<dcterms:modified xsi:type="dcterms:W3CDTF">{stamp}</dcterms:modified>'
        '</cp:coreProperties>')
    app = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
        '<Application>EquineSync</Application></Properties>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "".join(content_types))
        zf.writestr("_rels/.rels", _ROOT_RELS)
        zf.writestr("docProps/core.xml", core)
        zf.writestr("docProps/app.xml", app)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/styles.xml", _STYLES)
        for i, sheet in enumerate(sheets, start=1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", _sheet_xml(sheet))
    return buf.getvalue()


# --- PDF (PyMuPDF) ------------------------------------------------------------------------------

PAGE_W, PAGE_H = 842.0, 595.0  # A4 landscape, points
MARGIN = 36.0
FONT = "helv"
BODY_SIZE = 8.0
HEADER_SIZE = 8.5
TITLE_SIZE = 16.0
LINE_H = 11.0


def _fit(text: str, width: float, size: float, measure) -> str:
    text = " ".join(str(text).split())
    if measure(text, size) <= width:
        return text
    ell = "…"
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if measure(text[:mid] + ell, size) <= width:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + ell


def write_pdf(title: str, sheets: Sequence[Sheet], *, subtitle: str = "",
              generated_at: Optional[datetime] = None, barn_name: str = "",
              context: Optional[Dict[str, Any]] = None) -> bytes:
    """A landscape PDF: title block, then each sheet as a section with a
    bold header row and one line per record, cells truncated to their
    column with an ellipsis, page numbers in the footer."""
    import pymupdf  # backend dependency (requirements.txt); imported lazily so the XLSX path never needs it

    stamp = (generated_at or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    doc = pymupdf.open()
    usable = PAGE_W - 2 * MARGIN
    state = {"page": None, "y": 0.0, "n": 0}

    def measure(text: str, size: float) -> float:
        return pymupdf.get_text_length(text, fontname=FONT, fontsize=size)

    def footer(page, n):
        text = f"EquineSync · {title} · generated {stamp} · page {n}"
        page.insert_text((MARGIN, PAGE_H - MARGIN / 2), text, fontsize=7, fontname=FONT, color=(0.4, 0.4, 0.4))

    def new_page():
        state["n"] += 1
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        footer(page, state["n"])
        state["page"] = page
        state["y"] = MARGIN
        if context is not None:
            brief = "Coverage: " + context["coverage_state"] + "; business counts exclude report context."
            page.insert_text((MARGIN, state["y"] + 8), brief, fontsize=7, fontname=FONT)
            state["y"] += 14
        return page

    def ensure(height: float):
        if state["page"] is None or state["y"] + height > PAGE_H - MARGIN - 12:
            new_page()

    page = new_page()
    page.insert_text((MARGIN, state["y"] + TITLE_SIZE), title, fontsize=TITLE_SIZE, fontname=FONT)
    state["y"] += TITLE_SIZE + 6
    meta = " · ".join(x for x in (barn_name, subtitle, f"Generated {stamp}") if x)
    page.insert_text((MARGIN, state["y"] + 9), _fit(meta, usable, 9, measure), fontsize=9, fontname=FONT,
                     color=(0.3, 0.3, 0.3))
    state["y"] += 18

    if context is not None:
        for line in context_lines(context):
            # Full selection criteria wrap, unlike ordinary shortened data cells.
            remaining = line
            while remaining:
                end = len(remaining)
                while end > 1 and measure(remaining[:end], BODY_SIZE) > usable:
                    end -= 1
                ensure(LINE_H)
                state["page"].insert_text((MARGIN, state["y"] + 8), remaining[:end], fontsize=BODY_SIZE, fontname=FONT)
                state["y"] += LINE_H
                remaining = remaining[end:]
        state["y"] += LINE_H

    for sheet in sheets:
        ensure(LINE_H * 4)
        page = state["page"]
        state["y"] += 8
        page.insert_text((MARGIN, state["y"] + 11), f"{sheet.title} ({len(sheet.rows)} rows)", fontsize=11,
                         fontname=FONT)
        state["y"] += 16
        if not sheet.columns:
            page.insert_text((MARGIN, state["y"] + 8), "No columns", fontsize=BODY_SIZE, fontname=FONT)
            state["y"] += LINE_H
            continue
        # Column widths: proportional to the longest value seen, bounded.
        weights = []
        for i, col in enumerate(sheet.columns):
            longest = max([len(str(col))] + [len(str(r[i])) for r in sheet.rows[:200] if i < len(r)])
            weights.append(min(max(longest, 6), 40))
        total = float(sum(weights)) or 1.0
        widths = [usable * w / total for w in weights]

        def header_row():
            ensure(LINE_H * 2)
            pg = state["page"]
            x = MARGIN
            for col, w in zip(sheet.columns, widths):
                pg.insert_text((x + 2, state["y"] + 9), _fit(col, w - 4, HEADER_SIZE, measure),
                               fontsize=HEADER_SIZE, fontname=FONT)
                x += w
            pg.draw_line((MARGIN, state["y"] + LINE_H + 1), (MARGIN + usable, state["y"] + LINE_H + 1),
                         color=(0.2, 0.2, 0.2), width=0.6)
            state["y"] += LINE_H + 4

        header_row()
        if not sheet.rows:
            state["page"].insert_text((MARGIN + 2, state["y"] + 8), "No rows", fontsize=BODY_SIZE, fontname=FONT,
                                      color=(0.4, 0.4, 0.4))
            state["y"] += LINE_H
        for row in sheet.rows:
            if state["y"] + LINE_H > PAGE_H - MARGIN - 12:
                new_page()
                header_row()
            pg = state["page"]
            x = MARGIN
            for value, w in zip(row, widths):
                text = "" if value in (None, "") else str(value)
                if text:
                    pg.insert_text((x + 2, state["y"] + 8), _fit(text, w - 4, BODY_SIZE, measure),
                                   fontsize=BODY_SIZE, fontname=FONT)
                x += w
            state["y"] += LINE_H
    out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return out


# --- manifest -------------------------------------------------------------------------------------

def manifest(name: str, sheets: Sequence[Sheet], *, family: Optional[str] = None,
             generated_at: Optional[datetime] = None, filters: Optional[Dict[str, Any]] = None,
             context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The JSON form of the same table set: the manifest download that the
    founder kept alongside the two binary formats."""
    stamp = (generated_at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    return {
        "name": name,
        "family": family,
        "status": "export_manifest_ready",
        "format": FORMAT_MANIFEST,
        "generated_at": stamp,
        "filters": context["criteria"]["visible"] if context is not None else filters or {},
        **({"context": context} if context is not None else {}),
        "sections": [
            {"title": s.title, "source_key": s.source_key, "collection": s.collection, "columns": s.columns,
             "row_count": len(s.rows), "rows": [dict(zip(s.columns, r)) for r in s.rows]}
            for s in sheets
        ],
        "row_count": sum(len(s.rows) for s in sheets),
        "native_formats": [FORMAT_XLSX, FORMAT_PDF],
    }


def safe_filename(value: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", (value or "").strip()).strip("-").lower()
    return name or "equinesync-report"


def filename_for(name: str, fmt: str, when: Optional[datetime] = None) -> str:
    day = (when or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    ext = {FORMAT_XLSX: "xlsx", FORMAT_PDF: "pdf", FORMAT_MANIFEST: "json"}[fmt]
    return f"{safe_filename(name)}-{day}.{ext}"
