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
import hashlib
import json
import uuid
from typing import Any, Dict, List, Optional

from pymongo.errors import DuplicateKeyError

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from fastapi.responses import JSONResponse

from core import health_module_fence as health_fence
from core import automation_visibility as automation_access
from core import audit
from core import barn_scope
from core import comms_features
from core import report_exports as rx
from core import report_pending_attempts as pending_attempts
from core import report_selection as selection
from core import report_settings as rs
from core.barn_clock import barn_zone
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
    # FF-37-R002, only with COMMS_FEATURES=report_settings (core/report_settings.py); refused while it is off.
    view: Optional[str] = Field(None, description="detail or summary")
    period: Optional[Dict[str, Any]] = Field(None, description='{"kind": all|this_month|last_30_days|custom, '
                                                               '"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}')
    columns: Optional[Dict[str, List[str]]] = Field(None, description="source key -> permitted columns")
    group_by: Optional[str] = Field(None, max_length=80)


class ReportSettingIn(BaseModel):
    """A named setting: one person's saved definition of a family download (never its rows)."""
    name: str = Field(..., min_length=1, max_length=rs.NAME_LIMIT)
    family: str = Field(..., max_length=40)
    filters: Dict[str, Any] = Field(default_factory=dict)
    view: Optional[str] = None
    period: Optional[Dict[str, Any]] = None
    columns: Optional[Dict[str, List[str]]] = None
    group_by: Optional[str] = Field(None, max_length=80)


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
        if collection == "document_requests":
            # The fields the report adds (project, below) are matched as they are released.
            from core import acknowledgement_receipts   # call time: harnesses stub core modules
            if acknowledgement_receipts.enabled():
                view = {**view, **acknowledgement_receipts.report_fields(raw)}
        shown = _PROJECTED.get(collection)
        return view if shown is None else {k: v for k, v in view.items() if k in shown}

    def _selects(collection, raw, filters, period, zone):
        view = _filter_view(collection, raw)
        return _matches_report_filters(view, filters or {}) and (
            period is None or rs.in_period(collection, view, period, zone))

    async def _records(collection, barn_id, filters, sort_field, user, until, period=None, zone=None):
        query = {"barn_id": barn_id, "archived_at": {"$exists": False}}
        if collection == "document_requests":
            query["guardian_envelope_of"] = {"$exists": False}  # FF-30-R006: a guardian's copy is reported through its request
        if collection == automation_access.COLLECTION:
            query = automation_access.query(user, query)
        query = await health_fence.scoped(db, user, collection, query, barn_id)
        query = await rx.horse_fence_scoped(db, user, collection, query, barn_id)   # FD-27: the horse-keyed sources
        # FF-37-R014 (a), only with COMMS_FEATURES=report_pending_attempts: read once, so every batch agrees.
        attempts = collection == "invoices" and pending_attempts.enabled()
        async def project(rows):
            if collection == automation_access.COLLECTION:
                rows = automation_access.project(user, rows)
            if collection == "invoices":
                released = await invoice_report_rows(db, user, rows)
                return pending_attempts.with_columns(released, rows) if attempts else released
            if collection == "provider_invoices":
                return provider_invoice_report_rows(user, rows)
            if collection == "horse_provider_assignments":
                return await _with_provider_names(barn_id, rows)
            if collection == "document_requests":
                from core import acknowledgement_receipts   # call time: harnesses stub core modules
                if acknowledgement_receipts.enabled():
                    return [{**r, **acknowledgement_receipts.report_fields(r)} for r in rows]
            return rows
        return await selection.select_records(db[collection], query, sort_field,
            lambda raw: _selects(collection, raw, filters, period, zone), project, until=until)

    async def _recheck(request, user, specs, until):
        fresh = await selection.current_actor(get_current_user, request, user, until=until, db=db)
        require_permission(fresh, REPORTING_READ)
        for spec in specs:
            require_permission(fresh, spec["capability"])
            if spec["capability"] == "financial:read":require_financial_read(fresh)
        return fresh

    async def _preview(request, user, specs, sheets, context, *, family, skipped, until):
        """FF-37-R014: what a download would hold, on screen first: the first rows of each source and every count,
        under the same selection, fences and access re-checks as the download itself. Nothing is stored."""
        await _recheck(request, user, specs, until)
        sections = [{"title": s.title, "source_key": s.source_key, "columns": s.columns, "row_count": len(s.rows),
                     "rows": [dict(zip(s.columns, r)) for r in s.rows[:rs.PREVIEW_ROWS]]} for s in sheets]
        content = JSONResponse(content={
            "family": family, "preview": True, "preview_rows": rs.PREVIEW_ROWS, "context": context,
            "skipped_sources": skipped, "sections": sections, "row_count": sum(len(s.rows) for s in sheets),
        }, headers=dict(rx.NO_STORE))
        fresh = await _recheck(request, user, specs, until)
        await selection.bounded(audit.record(
            action="report_preview.generated", user=fresh, request=request,
            resource_type="report_export", resource_id=f"preview:{family}",
            metadata={"family": family, "row_count": sum(len(s.rows) for s in sheets),
                "sections": [{"title": s.title, "rows": len(s.rows)} for s in sheets],
                "skipped_sources": skipped, "filters": context["criteria"]["visible"],
                "coverage": context["coverage_state"], "period": context.get("period"), "view": context.get("view"),
                "delivery": "not_asserted"}), until)
        await _recheck(request, user, specs, until)  # After the last awaited write, before release.
        return content

    async def _release(body, request, user, specs, *, kind, fmt, name, description, family=None, skipped=None,
                       defn=None, zone=None):
        until = selection.deadline(); started = selection.utc()
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        sheets = []; sources = []; skipped = skipped or []
        for spec in specs:
            records, covered = await _records(spec["collection"], barn_id, body.filters,
                spec["sort_field"], user, until, period=defn.period if defn else None, zone=zone)
            records = rx.fenced_records(spec["collection"], records)
            source = selection.source_context(spec["key"], spec["label"], covered)
            if defn is None:
                sheets.append(rx.sheet_from_records(spec["label"], records, spec["columns"],
                    source_key=spec["key"], collection=spec["collection"]))
            else:  # FF-37-R002: the chosen view, columns and group-by, within what this source may release
                permitted = rs.permitted_columns(spec["collection"], spec["columns"])
                source["date_basis"] = rs.date_basis(spec["collection"], defn.period)
                if defn.view == "summary":
                    sheets.append(rs.summary_sheet(spec["label"], records, defn, permitted,
                        source_key=spec["key"], collection=spec["collection"]))
                else:
                    sheets.append(rx.sheet_from_records(spec["label"], rs.shape_rows(records, defn, spec["key"], permitted),
                        defn.columns.get(spec["key"]) or spec["columns"], source_key=spec["key"],
                        collection=spec["collection"]))
            sources.append(source)
        completed = selection.utc(); now = _now()
        context = selection.context(body.filters, sources, skipped, started_at=started,
            completed_at=completed, generated_at=now.isoformat())
        if defn is not None:
            context.update(period=defn.period.describe(), view=defn.describe(),
                as_of=f"{completed} (when the read completed; no atomic snapshot)",
                timezone_basis=f"Report dates are barn-local in {defn.period.timezone}; generation timestamps are UTC")
        if fmt == "preview":
            return await _preview(request, user, specs, sheets, context, family=family, skipped=skipped, until=until)
        # Read once, so the file and its audit entry agree on whether they carry a fingerprint.
        integrity = comms_features.enabled(comms_features.REPORT_RELEASE_INTEGRITY)
        if integrity:
            context["rows_digest"] = rx.rows_digest(sheets)
        filename = rx.filename_for(name, fmt, now)
        row_count = sum(len(s.rows) for s in sheets)
        async def check():
            return await _recheck(request, user, specs, until)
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
                **({"period": context["period"], "view": context["view"]} if defn is not None else {}),
                **({"family": family} if family else {"module_keys": [s["key"] for s in specs]})}), until)
        await check()  # After the last awaited audit/name/read, before release.
        if fmt == rx.FORMAT_MANIFEST:return content
        return _file_response(content, fmt, filename, skipped=skipped, row_count=row_count, context=context)

    def _source_readable(user, source):
        # Its capability, and (for a source only some roles' screens show) the reader's role (rx.Source.roles). A role
        # that changes before release is refused there (report_selection.current_actor compares the actor's stamp).
        capability = source.read_capability
        return can(user, capability) and (capability != "financial:read" or financial_read_allowed(user)) and (
            source.roles is None or barn_scope.role_of(user) in source.roles)

    def _family(family):
        fam = rx.FAMILIES.get((family or "").strip().lower())
        if not fam:
            raise HTTPException(404, f"Unknown report family; choose one of: {', '.join(rx.FAMILY_KEYS)}")
        return fam

    def _all_sources(fam):
        return [{"key": x.key, "collection": x.collection, "columns": x.preferred_columns} for x in fam.sources]

    def _family_specs(family, user):
        return _specs(_family(family), user)

    def _specs(fam, user):
        specs = []; skipped = []
        for source in fam.sources:
            if not _source_readable(user, source):
                skipped.append(source.key); continue
            specs.append({"key": source.key, "label": source.label, "collection": source.collection,
                "capability": source.read_capability, "sort_field": source.sort_field,
                "columns": source.preferred_columns})
        if not specs:raise HTTPException(403, "You do not have read access to any source in this report family.")
        return fam, specs, skipped

    @router.get(
        "/reports/families",
        dependencies=[Depends(require_capability(REPORTING_READ, get_current_user))],
    )
    async def list_report_families(user=Depends(get_current_user)):
        require_permission(user, REPORTING_READ)
        items = []
        for fam in rx.FAMILIES.values():
            view = rx.family_view(fam)
            for source, src in zip(fam.sources, view["sources"]):
                src["readable"] = _source_readable(user, source)
            view["readable"] = any(src["readable"] for src in view["sources"])
            items.append(view)
        out = {"items": items, "count": len(items), "formats": list(rx.FORMATS),
               "content_types": dict(rx.CONTENT_TYPES)}
        if rs.enabled():  # FF-37-R002: what the screen may offer; nothing changes while the switch is off
            for view, fam in zip(items, rx.FAMILIES.values()):
                for src, source in zip(view["sources"], fam.sources):
                    src["permitted_columns"] = list(rs.permitted_columns(source.collection, source.preferred_columns))
                    src["date_fields"] = list(rs.DATE_FIELDS.get(source.collection, ()))
            out["settings"] = {"views": list(rs.VIEWS), "periods": list(rs.PERIOD_KINDS),
                               "preview_rows": rs.PREVIEW_ROWS, "default_group_by": rs.DEFAULT_GROUP_BY}
        return out

    @router.post(
        "/reports/families/{family}/export",
        dependencies=[Depends(require_capability(REPORTING_READ, get_current_user))],
    )
    async def export_report_family(family: str, body: FamilyExportIn, request: Request,
                                   user=Depends(get_current_user)):
        require_permission(user, REPORTING_READ)
        fam = _family(family)
        fmt = _normalise_format(body.format, allow_manifest=True)
        fam, specs, skipped = _specs(fam, user)
        defn = zone = None
        if rs.requested(body):
            if not rs.enabled():
                raise HTTPException(422, "Report periods, views and columns are not available yet.")
            zone = await barn_zone(db, user.get("barn_id") or DEFAULT_BARN_ID)
            defn = rs.definition(body, specs, zone, _now(), _all_sources(fam))
        return await _release(body, request, user, specs, kind="family", fmt=fmt,
            name=body.name or f"{fam.label} report", description=fam.description,
            family=fam.key, skipped=skipped, defn=defn, zone=zone)

    @router.post(
        "/reports/families/{family}/preview",
        dependencies=[Depends(require_capability(REPORTING_READ, get_current_user))],
    )
    async def preview_report_family(family: str, body: FamilyExportIn, request: Request,
                                    user=Depends(get_current_user)):
        """FF-37-R014: the authorized preview before a download (``report_settings``)."""
        if not rs.enabled():
            raise HTTPException(404, "Not found")
        require_permission(user, REPORTING_READ)
        fam, specs, skipped = _family_specs(family, user)
        zone = await barn_zone(db, user.get("barn_id") or DEFAULT_BARN_ID)
        defn = rs.definition(body, specs, zone, _now(), _all_sources(fam))
        return await _release(body, request, user, specs, kind="family", fmt="preview",
            name=f"{fam.label} report", description=fam.description,
            family=fam.key, skipped=skipped, defn=defn, zone=zone)

    # --- FF-37-R002 named settings: one person's own definitions, in the current barn -----------------------------

    def _settings_on():
        if not rs.enabled():
            raise HTTPException(404, "Not found")

    def _public_setting(doc, user):
        definition = doc.get("definition") or {}
        fam = rx.FAMILIES.get(definition.get("family"))
        readable = bool(fam) and any(_source_readable(user, s) for s in fam.sources)
        return {"id": doc.get("id"), "name": doc.get("name"), "definition": definition, "readable": readable,
                "created_at": doc.get("created_at"), "updated_at": doc.get("updated_at")}

    @router.get(
        "/reports/settings",
        dependencies=[Depends(require_capability(REPORTING_READ, get_current_user))],
    )
    async def list_report_settings(user=Depends(get_current_user)):
        _settings_on()
        require_permission(user, REPORTING_READ)
        rows = await db.report_settings.find(
            {"barn_id": user.get("barn_id") or DEFAULT_BARN_ID, "owner_user_id": user.get("id")},
            {"_id": 0}).sort("name", 1).to_list(rs.SETTINGS_PER_PERSON)
        items = [_public_setting(r, user) for r in rows]
        return JSONResponse(content={"items": items, "count": len(items)}, headers=dict(rx.NO_STORE))

    @router.post(
        "/reports/settings",
        dependencies=[Depends(require_capability(REPORTING_READ, get_current_user))],
    )
    async def save_report_setting(body: ReportSettingIn, request: Request, user=Depends(get_current_user)):
        _settings_on()
        require_permission(user, REPORTING_READ)
        name = rs.clean_name(body.name)
        fam, specs, _ = _family_specs(body.family, user)
        barn_id = user.get("barn_id") or DEFAULT_BARN_ID
        rs.definition(body, specs, await barn_zone(db, barn_id), _now(), _all_sources(fam))  # refuse what this family cannot do
        mine = {"barn_id": barn_id, "owner_user_id": user.get("id")}
        stored = rs.stored_definition(fam.key, body)
        if await db.report_settings.count_documents(mine) >= rs.SETTINGS_PER_PERSON:
            raise HTTPException(409, f"You can keep up to {rs.SETTINGS_PER_PERSON} report settings. Delete one first.")
        stamp = _now().isoformat()
        doc = {"id": f"rset_{uuid.uuid4().hex[:24]}", **mine, "name": name, "name_key": name.lower(),
               "definition": stored, "created_at": stamp, "updated_at": stamp}
        # One name per person per barn, held by the store itself: a double submit cannot make two.
        key = json.dumps([barn_id, user.get("id"), name.lower()])
        try:
            await db.report_settings.insert_one({"_id": hashlib.sha256(key.encode()).hexdigest(), **doc})
        except DuplicateKeyError:
            raise HTTPException(409, "You already have a report setting with that name.") from None
        await audit.record(action="report_setting.saved", user=user, request=request, resource_type="report_setting",
                           resource_id=doc["id"], metadata={"family": fam.key, "view": stored["view"],
                                                            "period": stored["period"].get("kind")})
        return JSONResponse(content=_public_setting(doc, user), headers=dict(rx.NO_STORE))

    @router.delete(
        "/reports/settings/{setting_id}",
        dependencies=[Depends(require_capability(REPORTING_READ, get_current_user))],
    )
    async def delete_report_setting(setting_id: str, request: Request, user=Depends(get_current_user)):
        _settings_on()
        require_permission(user, REPORTING_READ)
        result = await db.report_settings.delete_one({"id": setting_id, "owner_user_id": user.get("id"),
                                                      "barn_id": user.get("barn_id") or DEFAULT_BARN_ID})
        if not getattr(result, "deleted_count", 0):
            raise HTTPException(404, "Report setting not found.")
        await audit.record(action="report_setting.deleted", user=user, request=request,
                           resource_type="report_setting", resource_id=setting_id, metadata={})
        return JSONResponse(content={"ok": True, "id": setting_id}, headers=dict(rx.NO_STORE))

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
