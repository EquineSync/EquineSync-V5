"""routes/report_exports.py — native Excel and PDF report downloads (FD-2026-09-09-14).

Founder decision, 9 Sep 2026: export formats for launch are manifest
download, native Excel, and PDF for customer-facing finance, provider,
horse, task, inventory, and compliance reports. The generators are
core/report_exports.py; these are the surfaces:

* ``GET /reports/families`` — the six report families, their sources, and
  the formats each offers.
* ``POST /reports/families/{family}/export`` — one family as a real
  ``.xlsx`` or ``.pdf`` download (``format`` ``xlsx`` or ``pdf``), or as the
  JSON manifest (``format`` ``manifest``). Every source in the family is
  barn-scoped, skips archived rows, honours the same simple filters the
  custom builder takes, and needs the source's own read capability on top
  of ``reporting:read``; a source the caller may not read is left out and
  named in the ``X-EquineSync-Skipped-Sources`` header (and the manifest).
* ``POST /reports/export/file`` — the custom-builder selection
  (``module_keys`` from the feature backlog) as a real ``.xlsx`` or
  ``.pdf``. The existing ``POST /reports/export`` manifest stays as it is.

Every download is audited (``report_export.generated``) with the family or
module keys, the format, and the row count; never the rows.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from core import automation_visibility as automation_access
from core import audit
from core import report_exports as rx
from core.permissions import can, require_capability, require_permission
from core.financial_report_projection import (
    financial_read_allowed, require_financial_read,
    invoice_report_rows, provider_invoice_report_rows,
)
from routes.backlog import DEFAULT_BARN_ID, MODULES, _matches_report_filters, _module_for

REPORTING_READ = "reporting:read"


def _now() -> datetime:
    return datetime.now(timezone.utc)


class FamilyExportIn(BaseModel):
    format: str = Field(rx.FORMAT_XLSX, description="xlsx, pdf, or manifest")
    filters: Dict[str, Any] = Field(default_factory=dict)
    name: Optional[str] = Field(None, max_length=120)


class CustomFileExportIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    module_keys: List[str] = Field(default_factory=list)
    filters: Dict[str, Any] = Field(default_factory=dict)
    format: str = Field(rx.FORMAT_XLSX, description="xlsx or pdf")


def _normalise_format(value: Optional[str], *, allow_manifest: bool) -> str:
    fmt = (value or rx.FORMAT_XLSX).strip().lower()
    allowed = rx.FORMATS if allow_manifest else (rx.FORMAT_XLSX, rx.FORMAT_PDF)
    if fmt not in allowed:
        raise HTTPException(422, f"format must be one of: {', '.join(allowed)}")
    return fmt


def _file_response(content: bytes, fmt: str, filename: str, *, skipped: Optional[List[str]] = None,
                   row_count: int = 0) -> Response:
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-EquineSync-Row-Count": str(row_count),
    }
    if skipped:
        headers["X-EquineSync-Skipped-Sources"] = ",".join(skipped)
    return Response(content=content, media_type=rx.CONTENT_TYPES[fmt], headers=headers)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["report-exports"])

    async def _barn_name(barn_id: str) -> str:
        row = await db.barns.find_one({"id": barn_id}, {"_id": 0, "name": 1})
        return (row or {}).get("name") or ""

    async def _records(collection: str, barn_id: str, filters: Dict[str, Any], sort_field: str,
                       user=None) -> List[Dict[str, Any]]:
        query = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        if collection == automation_access.COLLECTION:query = automation_access.query(user, query)
        rows = await db[collection].find(query, {"_id": 0}).sort(sort_field, -1).to_list(rx.MAX_ROWS_PER_SOURCE)
        if collection == automation_access.COLLECTION:rows = automation_access.project(user, rows)
        return [r for r in rows if _matches_report_filters(r, filters or {})]

    async def _family_sheets(fam: rx.Family, user: Dict[str, Any], filters: Dict[str, Any]):
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        sheets: List[rx.Sheet] = []
        skipped: List[str] = []
        for source in fam.sources:
            if not can(user, source.read_capability) or (
                source.read_capability == "financial:read" and not financial_read_allowed(user)
            ):
                skipped.append(source.key)
                continue
            records = await _records(source.collection, barn_id, filters, source.sort_field)
            if source.collection == "invoices":
                records = await invoice_report_rows(db, user, records)
            elif source.collection == "provider_invoices":
                records = provider_invoice_report_rows(user, records)
            sheets.append(rx.sheet_from_records(source.label, records, source.preferred_columns,
                                                source_key=source.key, collection=source.collection))
        if not sheets:
            raise HTTPException(403, "You do not have read access to any source in this report family.")
        return sheets, skipped

    async def _audit(user, request, *, kind: str, fmt: str, filename: str, row_count: int,
                     sheets: List[rx.Sheet], skipped: List[str], **extra) -> None:
        await audit.record(
            action="report_export.generated", user=user, request=request,
            resource_type="report_export", resource_id=filename,
            metadata={"kind": kind, "format": fmt, "filename": filename, "row_count": row_count,
                      "sections": [{"title": s.title, "rows": len(s.rows)} for s in sheets],
                      "skipped_sources": skipped, **extra},
        )

    @router.get(
        "/reports/families",
        dependencies=[Depends(require_capability(REPORTING_READ, get_current_user))],
    )
    async def list_report_families(user=Depends(get_current_user)):
        require_permission(user, REPORTING_READ)
        items = []
        for fam in rx.FAMILIES.values():
            view = rx.family_view(fam)
            for src in view["sources"]:
                src["readable"] = can(user, src["read_capability"]) and (
                    src["read_capability"] != "financial:read" or financial_read_allowed(user)
                )
            view["readable"] = any(src["readable"] for src in view["sources"])
            items.append(view)
        return {"items": items, "count": len(items), "formats": list(rx.FORMATS),
                "content_types": dict(rx.CONTENT_TYPES)}

    @router.post(
        "/reports/families/{family}/export",
        dependencies=[Depends(require_capability(REPORTING_READ, get_current_user))],
    )
    async def export_report_family(family: str, body: FamilyExportIn, request: Request,
                                   user=Depends(get_current_user)):
        require_permission(user, REPORTING_READ)
        fam = rx.FAMILIES.get((family or "").strip().lower())
        if not fam:
            raise HTTPException(404, f"Unknown report family; choose one of: {', '.join(rx.FAMILY_KEYS)}")
        fmt = _normalise_format(body.format, allow_manifest=True)
        sheets, skipped = await _family_sheets(fam, user, body.filters)
        now = _now()
        name = body.name or f"{fam.label} report"
        filename = rx.filename_for(name, fmt, now)
        row_count = sum(len(s.rows) for s in sheets)
        await _audit(user, request, kind="family", fmt=fmt, filename=filename, row_count=row_count,
                     sheets=sheets, skipped=skipped, family=fam.key, filters=body.filters)
        if fmt == rx.FORMAT_MANIFEST:
            payload = rx.manifest(name, sheets, family=fam.key, generated_at=now, filters=body.filters)
            payload["filename"] = filename
            payload["skipped_sources"] = skipped
            return payload
        barn_name = await _barn_name(user.get("barn_id") or DEFAULT_BARN_ID)
        if fmt == rx.FORMAT_XLSX:
            content = rx.write_xlsx(sheets, title=name, generated_at=now)
        else:
            content = rx.write_pdf(name, sheets, subtitle=fam.description, generated_at=now, barn_name=barn_name)
        return _file_response(content, fmt, filename, skipped=skipped, row_count=row_count)

    @router.post(
        "/reports/export/file",
        dependencies=[Depends(require_capability(REPORTING_READ, get_current_user))],
    )
    async def export_custom_report_file(body: CustomFileExportIn, request: Request,
                                        user=Depends(get_current_user)):
        """The custom builder's selection as a real file. Same sources,
        scoping, filters, and per-module read permission as the manifest
        endpoint in routes/backlog.py; one sheet per module."""
        require_permission(user, REPORTING_READ)
        fmt = _normalise_format(body.format, allow_manifest=False)
        if not body.module_keys:
            raise HTTPException(422, "Choose at least one data source")
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        sheets: List[rx.Sheet] = []
        for key in body.module_keys:
            mod = _module_for(key)
            require_permission(user, mod["read_permission"])
            if mod["read_permission"] == "financial:read":
                require_financial_read(user)
            records = await _records(mod["collection"], barn_id, body.filters, "updated_at", user=user)
            field_keys = tuple(f["key"] for f in mod.get("fields") or [])
            preferred = ("id",) + field_keys + ("created_at", "updated_at", "created_by", "updated_by")
            sheets.append(rx.sheet_from_records(mod["label"], records, preferred, source_key=mod["key"],
                                                collection=mod["collection"]))
        now = _now()
        filename = rx.filename_for(body.name, fmt, now)
        row_count = sum(len(s.rows) for s in sheets)
        await _audit(user, request, kind="custom", fmt=fmt, filename=filename, row_count=row_count,
                     sheets=sheets, skipped=[], module_keys=body.module_keys, filters=body.filters)
        barn_name = await _barn_name(barn_id)
        if fmt == rx.FORMAT_XLSX:
            content = rx.write_xlsx(sheets, title=body.name, generated_at=now)
        else:
            labels = ", ".join(MODULES[k]["label"] for k in body.module_keys)
            content = rx.write_pdf(body.name, sheets, subtitle=labels, generated_at=now, barn_name=barn_name)
        return _file_response(content, fmt, filename, row_count=row_count)

    return router
