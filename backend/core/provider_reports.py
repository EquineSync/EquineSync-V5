"""core/provider_reports.py — Service Provider Premium advanced reporting.

The second Premium capability verified under the founder's launch constraint
(route gate, UI gate, audit coverage, tests): a provider's own reporting,
as native Excel, PDF, or the JSON manifest through core/report_exports.py.

Four families, every one scoped to the provider and never wider than the
grants that scope the operating center itself:

    invoices  the provider's own invoices (provider_user_id == the caller)
    visits    the visit notes the provider authored, on horses they still hold
              a grant for
    care      vet and farrier records on the horses the provider holds grants
              for (the same grant_care_filter the operating center uses)
    horses    the horses the provider holds grants for, with the grant terms

Rows are built from the same safe projections the operating center returns,
so a report can never carry a field the provider cannot already see on
screen. A Premium subscription does not widen access: a family the provider
holds no grants for is an empty sheet, not a wider query.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core import report_exports as rx
from core.provider_access import grant_care_filter, grant_horse_filter, provider_grants

CAPABILITY = "advanced_reporting"


@dataclass(frozen=True)
class ProviderFamily:
    key: str
    label: str
    description: str
    date_field: str          # the column the start_date / end_date filters compare against
    sources: Tuple[str, ...]


FAMILIES: Dict[str, ProviderFamily] = {
    "invoices": ProviderFamily(
        key="invoices", label="Invoices",
        description="Every invoice you issued: status, horse, totals, and dates.",
        date_field="created_at", sources=("provider_invoices",),
    ),
    "visits": ProviderFamily(
        key="visits", label="Visit notes",
        description="Visit notes you authored on the horses you hold grants for.",
        date_field="visit_date", sources=("provider_visit_notes",),
    ),
    "care": ProviderFamily(
        key="care", label="Care records",
        description="Vet and farrier records on the horses you hold grants for.",
        date_field="date", sources=("vet_records", "farrier_history"),
    ),
    "horses": ProviderFamily(
        key="horses", label="Horses and grants",
        description="The horses you hold grants for, with each grant's category, schedule, and status.",
        date_field="last_service_date", sources=("horses", "horse_provider_assignments"),
    ),
}
FAMILY_KEYS = tuple(FAMILIES)

INVOICE_COLUMNS = ("id", "status", "horse_name", "horse_id", "owner_id", "subtotal", "discount", "tax_rate",
                   "tax_amount", "total", "due_date", "created_at", "paid_at", "payee_kind", "billed_by")
VISIT_COLUMNS = ("id", "horse_name", "horse_id", "category", "title", "visit_date", "follow_up_due", "created_at")
CARE_COLUMNS = ("id", "horse_id", "type", "title", "date", "vet_name", "farrier_name", "follow_up_due",
                "next_visit_due", "shoes_on")
HORSE_COLUMNS = ("id", "name", "barn_id", "breed", "age", "sex", "status", "discipline", "allergies")
GRANT_COLUMNS = ("id", "horse_id", "barn_id", "category", "status", "last_service_date", "next_due_date",
                 "interval_days", "is_primary_for_horse")


def family_view(fam: ProviderFamily) -> Dict[str, Any]:
    return {
        "key": fam.key, "label": fam.label, "description": fam.description,
        "date_field": fam.date_field, "sources": list(fam.sources), "formats": list(rx.FORMATS),
    }


def _pick(row: Dict[str, Any], columns: Sequence[str]) -> Dict[str, Any]:
    return {c: row.get(c) for c in columns if c in row}


def safe_invoice(row: Dict[str, Any]) -> Dict[str, Any]:
    out = _pick(row, INVOICE_COLUMNS)
    payee = row.get("payee") or {}
    if isinstance(payee, dict):
        out["payee_kind"] = payee.get("kind") or row.get("payee_kind")
        out["billed_by"] = payee.get("name") or row.get("billed_by")
    out["line_items"] = len(row.get("items") or [])
    return out


def safe_visit(row: Dict[str, Any]) -> Dict[str, Any]:
    return _pick(row, VISIT_COLUMNS)


def safe_care(row: Dict[str, Any]) -> Dict[str, Any]:
    return _pick(row, CARE_COLUMNS)


def safe_horse(row: Dict[str, Any]) -> Dict[str, Any]:
    return _pick(row, HORSE_COLUMNS)


def safe_grant(row: Dict[str, Any]) -> Dict[str, Any]:
    out = _pick(row, GRANT_COLUMNS)
    out["is_primary_for_horse"] = bool(row.get("is_primary_for_horse"))
    return out


def _in_range(value: Any, start: Optional[str], end: Optional[str]) -> bool:
    if not start and not end:
        return True
    text = str(value or "")
    if start and (not text or text[:10] < start[:10]):
        return False
    if end and (not text or text[:10] > end[:10]):
        return False
    return True


def date_filter(rows: List[Dict[str, Any]], field: str, filters: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    filters = filters or {}
    start = str(filters.get("start_date") or "") or None
    end = str(filters.get("end_date") or "") or None
    return [r for r in rows if _in_range(r.get(field), start, end)]


def _sheet(title: str, rows: List[Dict[str, Any]], columns: Sequence[str], source: str) -> rx.Sheet:
    return rx.sheet_from_records(title, rows, columns, source_key=source, collection=source)


async def _find(db, collection: str, query: Dict[str, Any], sort_field: str) -> List[Dict[str, Any]]:
    coll = getattr(db, collection)
    return await coll.find(query, {"_id": 0}).sort(sort_field, -1).to_list(rx.MAX_ROWS_PER_SOURCE)


async def build_family_sheets(db, user: Dict[str, Any], family_key: str,
                              filters: Optional[Dict[str, Any]] = None) -> Tuple[List[rx.Sheet], Dict[str, Any]]:
    """The sheets for one family, scoped to ``user`` (a provider). Returns
    ``(sheets, meta)`` where meta carries the grant and horse counts the audit
    entry records."""
    fam = FAMILIES[family_key]
    uid = user.get("id")
    grants = await provider_grants(db, user)
    granted_horse_ids = {g.get("horse_id") for g in grants if g.get("horse_id")}
    meta: Dict[str, Any] = {"active_grants": len(grants), "granted_horses": len(granted_horse_ids)}
    sheets: List[rx.Sheet] = []

    if fam.key == "invoices":
        rows = await _find(db, "provider_invoices", {"provider_user_id": uid}, "created_at")
        rows = date_filter([safe_invoice(r) for r in rows], fam.date_field, filters)
        sheets.append(_sheet("Invoices", rows, INVOICE_COLUMNS + ("line_items",), "provider_invoices"))
    elif fam.key == "visits":
        rows = [] if not grants else await _find(db, "provider_visit_notes", grant_care_filter(grants), "created_at")
        rows = [safe_visit(r) for r in rows if r.get("provider_user_id") == uid]
        sheets.append(_sheet("Visit notes", date_filter(rows, fam.date_field, filters), VISIT_COLUMNS,
                             "provider_visit_notes"))
    elif fam.key == "care":
        vet = [] if not grants else await _find(db, "vet_records", grant_care_filter(grants), "date")
        farrier = [] if not grants else await _find(db, "farrier_history", grant_care_filter(grants), "date")
        sheets.append(_sheet("Vet records", date_filter([safe_care(r) for r in vet], fam.date_field, filters),
                             CARE_COLUMNS, "vet_records"))
        sheets.append(_sheet("Farrier records",
                             date_filter([safe_care(r) for r in farrier], fam.date_field, filters),
                             CARE_COLUMNS, "farrier_history"))
    elif fam.key == "horses":
        horses = [] if not grants else await _find(db, "horses", grant_horse_filter(grants), "name")
        sheets.append(_sheet("Horses", [safe_horse(r) for r in horses], HORSE_COLUMNS, "horses"))
        grant_rows = date_filter([safe_grant(g) for g in grants], fam.date_field, filters)
        sheets.append(_sheet("Grants", grant_rows, GRANT_COLUMNS, "horse_provider_assignments"))
    return sheets, meta


def render(fam: ProviderFamily, sheets: Sequence[rx.Sheet], fmt: str, *, name: str, generated_at,
           provider_name: str, filters: Optional[Dict[str, Any]] = None) -> Any:
    """Bytes for xlsx / pdf, the manifest dict for manifest."""
    if fmt == rx.FORMAT_MANIFEST:
        payload = rx.manifest(name, sheets, family=f"provider:{fam.key}", generated_at=generated_at,
                              filters=filters or {})
        payload["capability"] = CAPABILITY
        return payload
    if fmt == rx.FORMAT_XLSX:
        return rx.write_xlsx(sheets, title=name, generated_at=generated_at)
    return rx.write_pdf(name, sheets, subtitle=fam.description, generated_at=generated_at,
                        barn_name=provider_name)
