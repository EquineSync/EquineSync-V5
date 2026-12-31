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
from core import report_selection as selection
from core.provider_access import (catalog_email_clause, grant_care_filter, grant_note_filter, grant_horse_filter, provider_grants,
                                  redact_for_grants)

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
                "next_visit_due", "shoes_on", "correction_state")   # FF-06-R008-A: the label, never the history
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


async def covered_provider_grants(db, user, *, until):
    """Conservative report-local coverage guard; shared provider policy unchanged.

    Mirror only literal resolver queries. Bounds/errors hold the report rather
    than widen or guess the shared resolver's incomplete/current scope.
    """
    from core import horse_ledger_grants as hlg
    uid = user.get("id")
    clauses = []
    if uid:clauses += [{"provider_user_id": uid}, {"user_id": uid}, {"linked_user_id": uid}]
    clauses += await selection.bounded(catalog_email_clause(db, user), until)   # its flag read, bounded as the rest
    async def probe(collection, query, limit):
        rows = await selection.bounded(collection.find(query, {"_id": 0}).max_time_ms(selection.SERVER_MS).to_list(limit + 1), until)
        if len(rows) > limit:raise selection.unavailable()
        return rows
    async def bounds():
        catalog = [] if not clauses else await probe(db.service_providers,
            {"$or": clauses, "status": {"$ne": "archived"}}, 500)
        provider_ids = list(dict.fromkeys(row.get("id") for row in catalog if row.get("id")))
        links = []
        if uid:links += [{"provider_user_id": uid}, {"provider_user_ids": uid}]
        if provider_ids:links.append({"provider_id": {"$in": provider_ids}})
        if links:await probe(db.horse_provider_assignments, {"status": "active", "$or": links}, 1000)
        ledger = getattr(db, hlg.COLLECTION, None)
        if ledger is not None:
            await probe(ledger, {"grant_type": hlg.GRANT_TYPE, "grantee_user_id": uid, "status": hlg.STATUS_ACTIVE}, 500)
    try:
        await bounds()
        grants = await selection.bounded(provider_grants(db, user), until)
        await bounds()
        barn_ids = list(dict.fromkeys(row.get("barn_id") for row in grants if row.get("barn_id")))
        if barn_ids:
            barns = await probe(db.barns, {"id": {"$in": barn_ids}}, 1000)
            # Do not inherit the shared resolver's fail-open disabled lookup.
            if {row.get("id") for row in barns} != set(barn_ids) or any(
                    (row.get("status") or "").strip().lower() == "disabled" for row in barns):
                raise selection.unavailable()
        return grants
    except Exception:raise selection.unavailable() from None


async def build_family_sheets(db, user: Dict[str, Any], family_key: str,
                              filters: Optional[Dict[str, Any]] = None, *, until=None):
    fam = FAMILIES[family_key]; until = until or selection.deadline(); filters = filters or {}
    uid = user.get("id"); sheets = []; sources = []
    # Own invoices are independently scoped, with no grant requirement.
    grants = [] if fam.key == "invoices" else await covered_provider_grants(db, user, until=until)
    meta = {"scope_basis": "own_provider" if fam.key == "invoices" else "current_covered_grants",
            "_scope_stamp": selection.scope_stamp(grants)}
    if fam.key != "invoices":
        meta.update(active_grants=len(grants), granted_horses=len({g.get("horse_id") for g in grants if g.get("horse_id")}))
    async def add(title, collection, query, sort_field, columns, project, date_field, extra=lambda raw: True):
        if query is None:rows, covered = [], selection.coverage(0, True)
        else:
            rows, covered = await selection.select_records(getattr(db, collection), query, sort_field,
                lambda raw: extra(raw) and (not date_field or _in_range(raw.get(date_field),
                    str(filters.get("start_date") or "") or None, str(filters.get("end_date") or "") or None)),
                lambda batch: [project(raw) for raw in batch], until=until)
        sheets.append(_sheet(title, rows, columns, collection))
        sources.append(selection.source_context(collection, title, covered, date_field=date_field, filters=filters))
    if fam.key == "invoices":
        await add("Invoices", "provider_invoices", {"provider_user_id": uid}, "created_at", INVOICE_COLUMNS + ("line_items",), safe_invoice, fam.date_field)
    elif fam.key == "visits":
        await add("Visit notes", "provider_visit_notes", await grant_note_filter(db, grants) if grants else None,
            "created_at", VISIT_COLUMNS, safe_visit, fam.date_field, lambda raw: raw.get("provider_user_id") == uid)
    elif fam.key == "care":
        from core.clinical_corrections import NOT_ON_THE_WRONG_HORSE   # FF-06-R008-A condition 1
        # G-082 (core/shared_visit_records): as in the operating center, a visit for several horses is listed where any
        # granted horse is on it, once, under a granted horse; where another horse is on it too, it is held.
        from core import shared_visit_records as svr
        for title, collection in [("Vet records", "vet_records"), ("Farrier records", "farrier_history")]:
            query = svr.listing_every_horse(grant_care_filter(grants)) if grants else None
            if query is not None and collection == "vet_records":
                query = {**query, **NOT_ON_THE_WRONG_HORSE}
            await add(title, collection, query, "date", CARE_COLUMNS,
                      lambda raw, c=collection: safe_care(svr.for_providers([raw], grants, c)[0]), fam.date_field)
    elif fam.key == "horses":
        await add("Horses", "horses", grant_horse_filter(grants) if grants else None, "name", HORSE_COLUMNS,
            lambda raw: safe_horse(redact_for_grants(raw, grants)), None)
        rows = date_filter([safe_grant(g) for g in grants], fam.date_field, filters)
        covered = selection.coverage(min(len(rows), selection.CAP + 1), len(rows) <= selection.CAP)
        sheets.append(_sheet("Grants", rows[:selection.CAP], GRANT_COLUMNS, "horse_provider_assignments"))
        sources.append(selection.source_context("horse_provider_assignments", "Grants", covered, date_field=fam.date_field, filters=filters))
    meta["_sources"] = sources
    return sheets, meta


def render(fam: ProviderFamily, sheets: Sequence[rx.Sheet], fmt: str, *, name: str, generated_at,
           provider_name: str, filters: Optional[Dict[str, Any]] = None, context=None) -> Any:
    if fmt == rx.FORMAT_MANIFEST:
        payload = rx.manifest(name, sheets, family=f"provider:{fam.key}", generated_at=generated_at,
                              filters=filters or {}, context=context)
        payload["capability"] = CAPABILITY
        return payload
    if fmt == rx.FORMAT_XLSX:
        return rx.write_xlsx(sheets, title=name, generated_at=generated_at, context=context)
    return rx.write_pdf(name, sheets, subtitle=fam.description, generated_at=generated_at,
                        barn_name=provider_name, context=context)
