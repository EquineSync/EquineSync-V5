"""routes/horse_documents.py — owner horse documents (core/horse_documents.py; D-V11, G1 A9).

    GET    /horses/{horse_id}/documents                       list (owner, facility health:read, granted provider)
    POST   /horses/{horse_id}/documents/upload-intent         owner or granted provider: mint the storage PUT URL
    POST   /horses/{horse_id}/documents/{id}/confirm          the uploader: mark the upload complete
    GET    /horses/{horse_id}/documents/{id}/download         any reader: short-lived signed read URL, audited
    DELETE /horses/{horse_id}/documents/{id}                  the owner: archive (retention removes it later)

No Premium check anywhere: these are the owner's documents (FD-2026-09-20-12).
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from core import audit
from core import horse_documents as hdocs


class UploadIntentIn(BaseModel):
    kind: str = Field(..., min_length=1, max_length=40)
    filename: str = Field(..., min_length=1, max_length=200)
    mime_type: str = Field(..., min_length=1, max_length=120)
    byte_size: int = Field(..., ge=1)
    title: Optional[str] = Field(None, max_length=160)
    issued_at: Optional[str] = Field(None, max_length=32)
    expires_at: Optional[str] = Field(None, max_length=32)
    issuer: Optional[str] = Field(None, max_length=160)
    # G1 WS-E (ES-FEAT-DOCUMENTS-012): a correction replaces a document with a reason.
    supersedes_document_id: Optional[str] = Field(None, max_length=64)
    correction_reason: Optional[str] = Field(None, max_length=1000)


class ReasonIn(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)


class DocumentRequestIn(BaseModel):
    kind: str = Field(..., min_length=1, max_length=40)
    note: Optional[str] = Field(None, max_length=1000)
    due_date: Optional[str] = Field(None, max_length=32)


class ConfirmIn(BaseModel):
    sha256: Optional[str] = Field(None, min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")
    byte_size: Optional[int] = Field(None, ge=1)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["horse-documents"])

    @router.get("/horses/{horse_id}/documents")
    async def list_documents(horse_id: str, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        items = await hdocs.list_for_horse(db, horse, include_pending_for=user.get("id") if viewer != hdocs.VIEWER_FACILITY else None)
        staff_writer = viewer == hdocs.VIEWER_FACILITY and hdocs.has_capability(user, "health:write")
        return {"items": items, "kinds": list(hdocs.DOCUMENT_KINDS), "kind_labels": hdocs.KIND_LABELS,
                "viewer": viewer, "can_upload": viewer in (hdocs.VIEWER_OWNER, hdocs.VIEWER_PROVIDER),
                "can_archive": viewer == hdocs.VIEWER_OWNER,
                # G1 WS-E documents: requests, history and what this viewer may do
                "requests": await hdocs.list_requests_for_horse(db, horse),
                "history": await hdocs.list_history_for_horse(db, horse),
                "can_request": staff_writer, "can_decline": staff_writer,
                "can_revoke": viewer == hdocs.VIEWER_OWNER or staff_writer,
                "can_correct": viewer in (hdocs.VIEWER_OWNER, hdocs.VIEWER_PROVIDER)}

    @router.post("/horses/{horse_id}/documents/upload-intent", status_code=201)
    async def create_upload_intent(horse_id: str, body: UploadIntentIn, request: Request, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        result = await hdocs.create_upload_intent(
            db, user, horse, viewer, kind=body.kind, filename=body.filename, mime_type=body.mime_type,
            supersedes_document_id=body.supersedes_document_id, correction_reason=body.correction_reason,
            byte_size=body.byte_size, title=body.title, issued_at=body.issued_at, expires_at=body.expires_at,
            issuer=body.issuer,
        )
        doc = result["document"]
        await audit.record(
            action="horse.document.upload_intent", user=user, request=request, barn_id=doc["barn_id"],
            resource_type="horse_document", resource_id=doc["id"],
            metadata={"horse_id": horse_id, "kind": doc["kind"], "mime_type": doc["mime_type"],
                      "byte_size": doc["byte_size"], "uploaded_by_role": viewer},
        )
        return result

    @router.post("/horses/{horse_id}/documents/{document_id}/confirm")
    async def confirm_upload(horse_id: str, document_id: str, body: ConfirmIn, request: Request, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        doc = await hdocs.confirm_upload(db, user, horse, document_id, sha256=body.sha256, byte_size=body.byte_size)
        await audit.record(
            action="horse.document.uploaded", user=user, request=request, barn_id=doc["barn_id"],
            resource_type="horse_document", resource_id=document_id,
            metadata={"horse_id": horse_id, "kind": doc["kind"], "sha256_present": bool(body.sha256), "uploaded_by_role": viewer},
        )
        return doc

    @router.get("/horses/{horse_id}/documents/{document_id}/download")
    async def download_document(horse_id: str, document_id: str, request: Request, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        row = await hdocs.document_for_read(db, horse, document_id)
        result = hdocs.read_url(row)
        await audit.record(
            action="horse.document.read", user=user, request=request, barn_id=row.get("barn_id"),
            resource_type="horse_document", resource_id=document_id,
            metadata={"horse_id": horse_id, "kind": row.get("kind"), "viewer": viewer},
        )
        return result

    # ---- G1 WS-E documents (ES-FEAT-DOCUMENTS-006, -009, -010, -011) ----

    @router.post("/horses/{horse_id}/documents/{document_id}/decline")
    async def decline_document(horse_id: str, document_id: str, body: ReasonIn, request: Request, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        doc = await hdocs.decline_document(db, user, horse, viewer, document_id, reason=body.reason)
        await audit.record(action="horse.document.declined", user=user, request=request, barn_id=doc["barn_id"],
                           resource_type="horse_document", resource_id=document_id, metadata={"horse_id": horse_id, "kind": doc["kind"]})
        return doc

    @router.post("/horses/{horse_id}/documents/{document_id}/revoke")
    async def revoke_document(horse_id: str, document_id: str, body: ReasonIn, request: Request, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        doc = await hdocs.revoke_document(db, user, horse, viewer, document_id, reason=body.reason)
        await audit.record(action="horse.document.revoked", user=user, request=request, barn_id=doc["barn_id"],
                           resource_type="horse_document", resource_id=document_id, metadata={"horse_id": horse_id, "kind": doc["kind"], "viewer": viewer})
        return doc

    @router.get("/horses/{horse_id}/document-requests")
    async def list_document_requests(horse_id: str, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        return {"viewer": viewer, "requests": await hdocs.list_requests_for_horse(db, horse)}

    @router.post("/horses/{horse_id}/document-requests", status_code=201)
    async def create_document_request(horse_id: str, body: DocumentRequestIn, request: Request, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        row = await hdocs.request_document(db, user, horse, viewer, kind=body.kind, note=body.note, due_date=body.due_date)
        await audit.record(action="horse.document.requested", user=user, request=request, barn_id=row["barn_id"],
                           resource_type="horse_document_request", resource_id=row["id"], metadata={"horse_id": horse_id, "kind": row["kind"]})
        return row

    @router.post("/horses/{horse_id}/document-requests/{request_id}/cancel")
    async def cancel_document_request(horse_id: str, request_id: str, body: ReasonIn, request: Request, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        row = await hdocs.cancel_request(db, user, horse, viewer, request_id, reason=body.reason)
        await audit.record(action="horse.document.request_cancelled", user=user, request=request, barn_id=row["barn_id"],
                           resource_type="horse_document_request", resource_id=request_id, metadata={"horse_id": horse_id, "kind": row["kind"]})
        return row

    @router.get("/documents/expiring")
    async def list_expiring_documents(days: int = 60, user=Depends(get_current_user)):
        """The barn's documents expiring within `days` or already expired, for staff."""
        if hdocs.is_provider_user(user) or not hdocs.has_capability(user, hdocs.HEALTH_READ):
            raise hdocs.HTTPException(403, "Staff only")
        return {"days": days, "documents": await hdocs.list_expiring_for_barn(db, hdocs.resolve_barn_id(user), days=max(1, min(days, 365)))}

    @router.post("/documents/expiring/sweep")
    async def run_expiry_sweep(user=Depends(get_current_user)):
        """The loop runs this every fifteen minutes; a manager may run it now."""
        if hdocs.is_provider_user(user) or not hdocs.has_capability(user, "health:write"):
            raise hdocs.HTTPException(403, "Staff only")
        return await hdocs.sweep_document_expiry(db)

    @router.delete("/horses/{horse_id}/documents/{document_id}")
    async def archive_document(horse_id: str, document_id: str, request: Request, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        doc = await hdocs.archive_document(db, user, horse, viewer, document_id)
        await audit.record(
            action="horse.document.archived", user=user, request=request, barn_id=doc["barn_id"],
            resource_type="horse_document", resource_id=document_id,
            metadata={"horse_id": horse_id, "kind": doc["kind"]},
        )
        return doc

    return router
