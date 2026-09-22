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


class ConfirmIn(BaseModel):
    sha256: Optional[str] = Field(None, min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")
    byte_size: Optional[int] = Field(None, ge=1)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["horse-documents"])

    @router.get("/horses/{horse_id}/documents")
    async def list_documents(horse_id: str, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        items = await hdocs.list_for_horse(db, horse, include_pending_for=user.get("id") if viewer != hdocs.VIEWER_FACILITY else None)
        return {"items": items, "kinds": list(hdocs.DOCUMENT_KINDS), "kind_labels": hdocs.KIND_LABELS,
                "viewer": viewer, "can_upload": viewer in (hdocs.VIEWER_OWNER, hdocs.VIEWER_PROVIDER),
                "can_archive": viewer == hdocs.VIEWER_OWNER}

    @router.post("/horses/{horse_id}/documents/upload-intent", status_code=201)
    async def create_upload_intent(horse_id: str, body: UploadIntentIn, request: Request, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        result = await hdocs.create_upload_intent(
            db, user, horse, viewer, kind=body.kind, filename=body.filename, mime_type=body.mime_type,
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
