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
from fastapi.responses import JSONResponse

from core import health_module_fence as health_fence
from core import automation_visibility as automation_access
from core import audit
from core import comms_features
from core import report_exports as rx
from core import report_selection as selection
from core.permissions import can, require_capability, require_permission
from core.financial_report_projection import (
    INVOICE_FIELDS, PROVIDER_FIELDS, financial_read_allowed, require_financial_read,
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
                   row_count: int = 0, context=None) -> Response:
    headers = {
        **rx.NO_STORE,
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-EquineSync-Row-Count": str(row_count),
    }
    if context is not None:
        headers["X-EquineSync-Coverage"] = context["coverage_state"]
    if skipped:
        headers["X-EquineSync-Skipped-Sources"] = ",".join(skipped)
    return Response(content=content, media_type=rx.CONTENT_TYPES[fmt], headers=headers)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["report-exports"])

    async def _barn_name(barn_id: str) -> str:
        row = await db.barns.find_one({"id": barn_id}, {"_id": 0, "name": 1})
        return (row or {}).get("name") or ""

    async def _with_provider_names(barn_id, rows):
        # An assignment names its provider by the barn's provider record; the screen shows the provider's name and
        # role (category), and so does the report, never the provider's account id (lead ruling 4b).
        ids = sorted({r.get("provider_id") for r in rows if isinstance(r.get("provider_id"), str)})
        names = {}
        if ids:
            async for p in db.service_providers.find({"barn_id": barn_id, "id": {"$in": ids}},
                                                     {"_id": 0, "id": 1, "name": 1}):
                names[p.get("id")] = p.get("name")
        return [{**r, "provider_name": names.get(r.get("provider_id"))} for r in rows]

    # Invoices are released through their own projection after selection, so a filter sees only the stored fields
    # that projection releases; any other collection, its report view (rx.report_view).
    _PROJECTED = {"invoices": frozenset(INVOICE_FIELDS + ("period_key",)), "provider_invoices": frozenset(PROVIDER_FIELDS)}

    def _filter_view(collection, raw):
        view = rx.report_view(collection, raw)
        shown = _PROJECTED.get(collection)
        return view if shown is None else {k: v for k, v in view.items() if k in shown}

    async def _records(collection, barn_id, filters, sort_field, user, until):
        query = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        if collection == "document_requests":
            query["guardian_envelope_of"] = {"$exists": False}  # FF-30-R006: a guardian's copy is reported through its request
        if collection == automation_access.COLLECTION:
            query = automation_access.query(user, query)
        query = await health_fence.scoped(db, user, collection, query, barn_id)
        async def project(rows):
            if collection == automation_access.COLLECTION:
                rows = automation_access.project(user, rows)
            if collection == "invoices":
                return await invoice_report_rows(db, user, rows)
            if collection == "provider_invoices":
                return provider_invoice_report_rows(user, rows)
            if collection == "horse_provider_assignments":
                return await _with_provider_names(barn_id, rows)
            return rows
        return await selection.select_records(db[collection], query, sort_field,
            lambda raw: _matches_report_filters(_filter_view(collection, raw), filters or {}), project, until=until)

    async def _release(body, request, user, specs, *, kind, fmt, name, description, family=None, skipped=None):
        until = selection.deadline(); started = selection.utc()
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        sheets = []; sources = []; skipped = skipped or []
        for spec in specs:
            records, covered = await _records(spec["collection"], barn_id, body.filters,
                spec["sort_field"], user, until)
            records = rx.fenced_records(spec["collection"], records)
            sheets.append(rx.sheet_from_records(spec["label"], records, spec["columns"],
                source_key=spec["key"], collection=spec["collection"]))
            sources.append(selection.source_context(spec["key"], spec["label"], covered))
        completed = selection.utc(); now = _now()
        context = selection.context(body.filters, sources, skipped, started_at=started,
            completed_at=completed, generated_at=now.isoformat())
        # Read once, so the file and its audit entry agree on whether they carry a fingerprint.
        integrity = comms_features.enabled(comms_features.REPORT_RELEASE_INTEGRITY)
        if integrity:
            context["rows_digest"] = rx.rows_digest(sheets)
        filename = rx.filename_for(name, fmt, now)
        row_count = sum(len(s.rows) for s in sheets)
        async def check():
            fresh = await selection.current_actor(get_current_user, request, user, until=until, db=db)
            require_permission(fresh, REPORTING_READ)
            for spec in specs:
                require_permission(fresh, spec["capability"])
                if spec["capability"] == "financial:read":require_financial_read(fresh)
            return fresh
        barn_name = await selection.bounded(_barn_name(barn_id), until)
        await check()
        if fmt == rx.FORMAT_MANIFEST:
            content = rx.manifest(name, sheets, family=family, generated_at=now, context=context)
            content.update(filename=filename, skipped_sources=skipped)
            content = JSONResponse(content=content, headers=dict(rx.NO_STORE))  # Validate actual JSON bytes before success audit.
        elif fmt == rx.FORMAT_XLSX:
            content = rx.write_xlsx(sheets, title=name, generated_at=now, context=context)
        else:
            content = rx.write_pdf(name, sheets, subtitle=description, generated_at=now,
                barn_name=barn_name, context=context)
        released = content.body if fmt == rx.FORMAT_MANIFEST else content
        fingerprint = ({"released_sha256": rx.bytes_digest(released), "rows_digest": context["rows_digest"]}
                       if integrity else {})
        fresh = await check()
        # Successful generation is recorded only once content actually exists.
        # It is not a claim that a browser received/downloaded it.
        await selection.bounded(audit.record(
            action="report_export.generated", user=fresh, request=request,
            resource_type="report_export", resource_id=filename,
            metadata={"kind": kind, "format": fmt, "filename": filename, "row_count": row_count,
                "sections": [{"title": s.title, "rows": len(s.rows)} for s in sheets],
                "skipped_sources": skipped, "filters": context["criteria"]["visible"],
                "coverage": context["coverage_state"], "delivery": "not_asserted", **fingerprint,
                **({"family": family} if family else {"module_keys": [s["key"] for s in specs]})}), until)
        await check()  # After the last awaited audit/name/read, before release.
        if fmt == rx.FORMAT_MANIFEST:return content
        return _file_response(content, fmt, filename, skipped=skipped, row_count=row_count, context=context)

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
        specs = []; skipped = []
        for source in fam.sources:
            if not can(user, source.read_capability) or (
                    source.read_capability == "financial:read" and not financial_read_allowed(user)):
                skipped.append(source.key); continue
            specs.append({"key": source.key, "label": source.label, "collection": source.collection,
                "capability": source.read_capability, "sort_field": source.sort_field,
                "columns": source.preferred_columns})
        if not specs:raise HTTPException(403, "You do not have read access to any source in this report family.")
        return await _release(body, request, user, specs, kind="family", fmt=fmt,
            name=body.name or f"{fam.label} report", description=fam.description,
            family=fam.key, skipped=skipped)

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
        specs = []
        for key in body.module_keys:
            mod = _module_for(key)
            require_permission(user, mod["read_permission"])
            if mod["read_permission"] == "financial:read":require_financial_read(user)
            field_keys = tuple(f["key"] for f in mod.get("fields") or [])
            specs.append({"key": mod["key"], "label": mod["label"], "collection": mod["collection"],
                "capability": mod["read_permission"], "sort_field": "updated_at",
                "columns": ("id",) + field_keys + ("created_at", "updated_at", "created_by", "updated_by")})
        return await _release(body, request, user, specs, kind="custom", fmt=fmt, name=body.name,
            description=", ".join(s["label"] for s in specs))

    return router
