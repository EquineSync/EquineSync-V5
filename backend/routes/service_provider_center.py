"""RF10 service-provider operating center.

This route is grant-scoped and provider-role scoped. It reads explicit active
horse-provider assignments and projects only provider-safe horse/care context.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from fastapi.responses import JSONResponse

from core import audit
from core import provider_features
from core import provider_reports as pr
from core import report_exports as rx
from core import report_selection as selection
from core.horse_scope import NOT_MERGED
from core.provider_entitlements import require_provider_capability, resolve_provider_entitlements
from core.provider_access import (
    grant_care_filter,
    grant_note_filter,
    grant_horse_filter,
    is_provider_user,
    provider_grants,
    redact_for_grants,
    require_provider_horse_access,
)
from core.retained_archive import not_archived


PROVIDER_NOTE_CATEGORIES = {"vet", "farrier", "body_worker", "rehab", "other"}


class ProviderVisitNoteIn(BaseModel):
    horse_id: str
    category: str = "other"
    title: str
    visit_date: Optional[str] = None
    notes: Optional[str] = None
    follow_up_due: Optional[str] = None


def _require_provider(user: Dict[str, Any]) -> None:
    if not is_provider_user(user):
        raise HTTPException(status_code=403, detail="Service provider account required")


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_horse(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row.get("id"),
        "barn_id": row.get("barn_id"),
        "name": row.get("name"),
        "breed": row.get("breed"),
        "age": row.get("age"),
        "sex": row.get("sex"),
        "status": row.get("status"),
        "discipline": row.get("discipline"),
        "allergies": row.get("allergies") or [],
    }


def _safe_vet(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row.get("id"),
        "horse_id": row.get("horse_id"),
        "type": row.get("type"),
        "title": row.get("title"),
        "date": row.get("date"),
        "vet_name": row.get("vet_name"),
        "correction_state": row.get("correction_state"),   # FF-06-R008-A: the label, never the history
        "follow_up_due": row.get("follow_up_due"),
    }


def _safe_farrier(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row.get("id"),
        "horse_id": row.get("horse_id"),
        "date": row.get("date"),
        "farrier_name": row.get("farrier_name"),
        "next_visit_due": row.get("next_visit_due"),
        "shoes_on": row.get("shoes_on") or [],
    }


def _safe_note(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row.get("id"),
        "horse_id": row.get("horse_id"),
        "category": row.get("category"),
        "title": row.get("title"),
        "visit_date": row.get("visit_date"),
        "follow_up_due": row.get("follow_up_due"),
        "created_at": row.get("created_at"),
    }


def _safe_grant(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row.get("id"),
        "horse_id": row.get("horse_id"),
        "barn_id": row.get("barn_id"),
        "provider_id": row.get("provider_id"),
        "category": row.get("category"),
        "status": row.get("status"),
        "last_service_date": row.get("last_service_date"),
        "next_due_date": row.get("next_due_date"),
        "interval_days": row.get("interval_days"),
        "is_primary_for_horse": bool(row.get("is_primary_for_horse")),
    }


class ProviderReportExportIn(BaseModel):
    format: str = Field(rx.FORMAT_XLSX, description="xlsx, pdf, or manifest")
    filters: Dict[str, Any] = Field(default_factory=dict)
    name: Optional[str] = Field(None, max_length=120)


def build_router(*, db, get_current_user, new_id) -> APIRouter:
    router = APIRouter(prefix="/service-provider", tags=["service-provider"])

    @router.get("/operating-center")
    async def operating_center(user=Depends(get_current_user)):
        _require_provider(user)
        grants = await provider_grants(db, user)
        horses = [redact_for_grants(h, grants) for h in  # FD-27 identity redactions
                  await db.horses.find({**grant_horse_filter(grants), **NOT_MERGED}, {"_id": 0}).sort("name", 1).to_list(500)]
        from core.clinical_corrections import NOT_ON_THE_WRONG_HORSE   # FF-06-R008-A condition 1
        # G-082 (core/shared_visit_records): a vet or farrier visit for several horses lists under each granted horse on
        # it, and where another horse is on it too (or one granted at another barn only) its title is held ("Vet
        # visit") and only the granted horse is named.
        from core import shared_visit_records as svr
        listed = svr.listing_every_horse(grant_care_filter(grants))
        vet_records = svr.for_providers(await db.vet_records.find(not_archived({**listed, **NOT_ON_THE_WRONG_HORSE}),
                                                                  {"_id": 0})
                                        .sort("date", -1).to_list(50), grants, svr.VET)
        farrier = svr.for_providers(await db.farrier_history.find(not_archived(listed),
                                                                  {"_id": 0}).sort("date", -1).to_list(50),
                                    grants, svr.FARRIER)
        # Another provider's note (its title, category and dates are typed words too) shows only on a horse this
        # provider holds through a share the owner side issued (the founder, 31 Oct: "only shared at owner's
        # approval"; the lead, 15 Nov 2026). This provider's own notes show on every granted horse.
        from core import horse_ledger_grants as hlg
        mine = {"provider_user_id": user.get("id")}
        owner_shared = await hlg.owner_shared_provider_grants(db, grants)
        others = {"$or": [mine, await grant_note_filter(db, owner_shared)]} if owner_shared else mine
        note_query = {"$and": [await grant_note_filter(db, grants), others]} if grants else await grant_note_filter(db, grants)
        notes = await db.provider_visit_notes.find(note_query, {"_id": 0}).sort("created_at", -1).to_list(50)
        # Plan and per-capability state for the UI gate (core/provider_entitlements.py).
        # Never widens access: grants above still decide what is visible.
        entitlements = await resolve_provider_entitlements(db, user)
        return {
            "provider": {
                "id": user.get("id"),
                "name": user.get("full_name") or user.get("email"),
                "role": user.get("role"),
            },
            "entitlements": entitlements,
            "handovers_enabled": provider_features.enabled("succession"),   # so the screens offer what's really there
            **({"recommendations_enabled": True} if provider_features.enabled("provider_recommendations") else {}),
            "counts": {
                "active_grants": len(grants),
                "shared_horses": len(horses),
                "recent_vet_records": len(vet_records),
                "recent_farrier_records": len(farrier),
                "visit_notes": len(notes),
            },
            "grants": [_safe_grant(row) for row in grants[:100]],
            "shared_horses": [_safe_horse(row) for row in horses],
            "recent_vet_records": [_safe_vet(row) for row in vet_records[:12]],
            "recent_farrier_records": [_safe_farrier(row) for row in farrier[:12]],
            "visit_notes": [_safe_note(row) for row in notes[:12]],
            # Provider invoicing shipped with G1 (Stripe Connect); documents
            # and messaging shipped too (core/provider_documents.py and
            # core/provider_messaging.py, both verified Premium capabilities,
            # FF-26-R006), so nothing here is deferred any more. Whether this
            # provider may use each one is in entitlements.capabilities.
            "available": {
                "provider_invoices": "/service-provider/invoices (Stripe Connect)",
                "provider_connect_onboarding": "/service-provider/connect/onboarding-link",
                "provider_documents": "/service-provider/documents (Premium: document_uploads)",
                "provider_messaging": "/service-provider/messages (Premium: messaging)",
            },
            "deferred": {},
        }

    @router.get("/roster")
    async def location_roster(barn_id: Optional[str] = None, user=Depends(get_current_user)):
        """FF-26-R001: every currently granted horse, by location, complete.
        404 unless PROVIDER_FEATURES names location_roster."""
        from core import provider_roster
        if not provider_roster.enabled():
            raise HTTPException(404, "Not found")
        _require_provider(user)
        return await provider_roster.location_roster(db, user, barn_id=barn_id)

    @router.post("/visit-notes")
    async def create_visit_note(body: ProviderVisitNoteIn, request: Request, user=Depends(get_current_user)):
        _require_provider(user)
        # Visit notes / client notes are a Service Provider Premium capability
        # (founder decision, 8 Sep 2026). Entitlement is checked before the
        # grant so a Free provider gets a clear "premium_required", and the
        # grant is still checked after so Premium never widens access.
        await require_provider_capability(
            db, user, "client_notes", request=request, resource_type="provider_visit_note",
        )
        if body.category not in PROVIDER_NOTE_CATEGORIES:
            raise HTTPException(422, "category must be a known provider note type")
        horse = await require_provider_horse_access(db, user, body.horse_id)
        doc = body.model_dump()
        from core import provider_visits as pv   # 14a: who made the note and their practice, as they were now
        from core.authorship import author_snapshot
        doc.update(await author_snapshot(db, user, org_name=await pv.practice_name(db, user)))
        doc.update({
            "id": new_id(),
            "provider_user_id": user.get("id"),
            "provider_name": user.get("full_name") or user.get("email"),
            "barn_id": horse.get("barn_id"),
            "horse_name": horse.get("name"),
            "created_at": _iso_now(),
        })
        await db.provider_visit_notes.insert_one(doc)
        await audit.record(
            action="provider.visit_note.created", user=user, request=request,
            resource_type="provider_visit_note", resource_id=doc["id"],
            metadata={"horse_id": body.horse_id, "category": body.category, "capability": "client_notes"},
        )
        return _safe_note(doc)

    # Advanced reporting is the second verified Service Provider Premium
    # capability (core/provider_reports.py). The family list is readable by
    # any provider so the UI can show the locked state honestly; the export
    # itself is gated, audited, and scoped to the caller's own invoices,
    # notes, and granted horses. Premium never widens access.
    @router.get("/reports")
    async def list_provider_reports(user=Depends(get_current_user)):
        _require_provider(user)
        entitlements = await resolve_provider_entitlements(db, user)
        return {
            "capability": pr.CAPABILITY,
            "state": entitlements["capabilities"].get(pr.CAPABILITY),
            "premium": entitlements["premium"],
            "items": [pr.family_view(fam) for fam in pr.FAMILIES.values()],
            "formats": list(rx.FORMATS),
        }

    @router.post("/reports/{family}/export")
    async def export_provider_report(family: str, body: ProviderReportExportIn, request: Request,
                                     user=Depends(get_current_user)):
        _require_provider(user)
        fam = pr.FAMILIES.get((family or "").strip().lower())
        if not fam:
            raise HTTPException(404, f"Unknown provider report; choose one of: {', '.join(pr.FAMILY_KEYS)}")
        fmt = (body.format or rx.FORMAT_XLSX).strip().lower()
        if fmt not in rx.FORMATS:
            raise HTTPException(422, f"format must be one of: {', '.join(rx.FORMATS)}")
        await require_provider_capability(
            db, user, "advanced_reporting", request=request, resource_type="provider_report",
            resource_id=fam.key,
        )
        until = selection.deadline(); started = selection.utc()
        sheets, meta = await pr.build_family_sheets(db, user, fam.key, body.filters, until=until)
        completed = selection.utc(); scope = meta.pop("_scope_stamp"); sources = meta.pop("_sources")
        now = datetime.now(timezone.utc)
        name = body.name or f"{fam.label} report"
        filename = rx.filename_for(name, fmt, now)
        row_count = sum(len(s.rows) for s in sheets)
        context = selection.context(body.filters, sources, [], started_at=started,
            completed_at=completed, generated_at=now.isoformat(),
            effective_filters={key: value for key, value in body.filters.items() if key in {"start_date", "end_date"}})
        async def check():
            fresh = await selection.current_actor(get_current_user, request, user, until=until, db=db)
            _require_provider(fresh)
            await selection.bounded(require_provider_capability(db, fresh, "advanced_reporting",
                request=request, resource_type="provider_report", resource_id=fam.key), until)
            if fam.key != "invoices":
                current_grants = await pr.covered_provider_grants(db, fresh, until=until)
                if selection.scope_stamp(current_grants) != scope:
                    raise HTTPException(403, "Report access changed. Reopen under your current account.")
            return fresh
        fresh = await check()
        provider_name = fresh.get("full_name") or fresh.get("email") or ""
        content = pr.render(fam, sheets, fmt, name=name, generated_at=now, provider_name=provider_name,
                            filters=body.filters, context=context)
        if fmt == rx.FORMAT_MANIFEST:
            content["filename"] = filename
            content = JSONResponse(content=content, headers=dict(rx.NO_STORE))
        fresh = await check()
        await selection.bounded(audit.record(
            action="report_export.generated", user=fresh, request=request,
            resource_type="provider_report", resource_id=filename,
            metadata={"kind": "provider_family", "family": fam.key, "format": fmt, "filename": filename,
                "row_count": row_count, "capability": pr.CAPABILITY,
                "filters": context["criteria"]["visible"], "coverage": context["coverage_state"],
                "delivery": "not_asserted", "sections": [{"title": s.title, "rows": len(s.rows)} for s in sheets], **meta}), until)
        await check()
        if fmt == rx.FORMAT_MANIFEST:return content
        return Response(content=content, media_type=rx.CONTENT_TYPES[fmt],
            headers={**rx.NO_STORE, "Content-Disposition": f'attachment; filename="{filename}"',
                     "X-EquineSync-Row-Count": str(row_count),
                     "X-EquineSync-Coverage": context["coverage_state"]})

    return router
