"""routes/provider_documents.py — Service Provider Premium document uploads
(core/provider_documents.py).

Provider side (provider roles, grant-scoped, gated by the
``document_uploads`` capability on every write and read):

    GET    /service-provider/documents                   own documents on granted horses
    POST   /service-provider/documents/upload-intent     mint the storage PUT URL, record the row
    POST   /service-provider/documents/{id}/confirm      mark the upload complete
    GET    /service-provider/documents/{id}/download     short-lived signed read URL
    DELETE /service-provider/documents/{id}              archive (retention removes it later)

Facility side (the horse's barn, ``health:read``, the capability of the
horse's care records; no Premium check, the facility did not buy Premium):

    GET /horses/{horse_id}/provider-documents
    GET /horses/{horse_id}/provider-documents/{id}/download

Until ``document_uploads`` joins VERIFIED_CAPABILITIES the provider routes
answer 403 ``premium_required`` for every plan; the facility routes list
nothing because nothing can be uploaded. That is the founder's constraint
(storage verified on Gate D first), not a bug.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_documents as pdocs
from core.permissions import require_capability, require_permission
from core.horse_ledger_grants import is_removed_custodian
from core.leasee_grants import is_owner_of
from core.provider_lessee_reads import is_active_lessee
from core.provider_access import is_provider_user
from core.provider_entitlements import require_provider_capability
from core.tenancy import resolve_barn_id

HEALTH_READ = "health:read"


class UploadIntentIn(BaseModel):
    horse_id: str = Field(..., min_length=1, max_length=120)
    kind: str = Field(..., min_length=1, max_length=40)
    filename: str = Field(..., min_length=1, max_length=200)
    mime_type: str = Field(..., min_length=1, max_length=120)
    byte_size: int = Field(..., ge=1)
    title: Optional[str] = Field(None, max_length=160)


class ConfirmIn(BaseModel):
    sha256: Optional[str] = Field(None, min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")
    byte_size: Optional[int] = Field(None, ge=1)


class HandoffIn(BaseModel):
    horse_id: str = Field(..., min_length=1, max_length=120)
    document_ids: list[str] = Field(..., min_length=1, max_length=10)
    recipient_user_ids: list[str] = Field(..., min_length=1, max_length=10)
    purpose: str = Field(..., min_length=1, max_length=40)
    purpose_note: Optional[str] = Field(None, max_length=500)
    # FF-26-R006: the same create sent again with this id is answered from the stored handoff and tells nobody again
    # (core/provider_document_handoffs.create). An older app sends none.
    request_id: Optional[str] = Field(None, min_length=6, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-documents"])

    def _require_provider(user) -> None:
        if not is_provider_user(user):
            raise HTTPException(403, "Service provider account required")

    async def _gate(user, request: Request, resource_id: Optional[str] = None) -> None:
        _require_provider(user)
        await require_provider_capability(
            db, user, pdocs.CAPABILITY, request=request, resource_type="provider_document",
            resource_id=resource_id,
        )

    async def _viewer(user, horse) -> str:
        from core.care_item_instructions import guardian_of_minor_owner
        if is_owner_of(user, horse) or await guardian_of_minor_owner(db, user, horse, horse.get("barn_id") or "", known_only=True):
            return "owner"
        return "lessee" if await is_active_lessee(db, user, horse) else "facility"

    async def _facility_horse(user, horse_id: str):
        """The horse for a facility read (health:read in its barn) or, per
        FD-2026-09-09-28, for its owner, who sees everything about their
        horse. A provider's reads stay grant-scoped through
        /service-provider/documents, never barn-wide."""
        if is_provider_user(user):
            raise HTTPException(403, "Providers read their documents through /service-provider/documents")
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        if horse and is_owner_of(user, horse):
            return horse
        from core.care_item_instructions import guardian_of_minor_owner  # founder C104: a minor's guardian reads as the owner
        if horse and not is_removed_custodian(user, horse) \
                and await guardian_of_minor_owner(db, user, horse, horse.get("barn_id") or "", known_only=True):
            return horse
        # Founder decision 27 Oct 2026 ("All three"): an active leasee of the horse's current barn reads, read-only.
        if horse and not is_removed_custodian(user, horse) and await is_active_lessee(db, user, horse):
            return horse
        # FD-27: a custodian the owner removed gets the same 404 as another barn's horse.
        if not horse or horse.get("barn_id") != resolve_barn_id(user) or is_removed_custodian(user, horse):
            raise HTTPException(404, "Horse not found")
        require_permission(user, HEALTH_READ)
        return horse

    async def _protected_file(row):
        """The bytes of a document kept in protected recovery storage (a provider dashboard's upload), as a download
        that is never cached. 409 while the row is not marked uploaded; the reader's own refusals pass through."""
        from core.recovery_attachments import raw_file
        from fastapi.responses import Response
        from urllib.parse import quote
        if row.get('status')!='uploaded':raise HTTPException(409,'Document upload is not confirmed')
        meta,content=await raw_file(db,row['private_draft_id'],row['private_attachment_id'])
        return Response(content,media_type=meta['type'],headers={'Cache-Control':'no-store, private','Content-Disposition':"attachment; filename*=UTF-8''"+quote(meta['name'])})

    # ---- provider side ---------------------------------------------------

    @router.get("/service-provider/documents")
    async def list_own_documents(request: Request, horse_id: Optional[str] = None,
                                 user=Depends(get_current_user)):
        await _gate(user, request)
        return {"items": await pdocs.list_for_provider(db, user, horse_id=horse_id),
                "kinds": list(pdocs.DOCUMENT_KINDS)}

    @router.post("/service-provider/documents/upload-intent", status_code=201)
    async def create_upload_intent(body: UploadIntentIn, request: Request, user=Depends(get_current_user)):
        await _gate(user, request, resource_id=body.horse_id)
        result = await pdocs.create_upload_intent(
            db, user, horse_id=body.horse_id, kind=body.kind, filename=body.filename,
            mime_type=body.mime_type, byte_size=body.byte_size, title=body.title,
        )
        doc = result["document"]
        await audit.record(
            action="provider.document.upload_intent", user=user, request=request,
            resource_type="provider_document", resource_id=doc["id"],
            metadata={"horse_id": doc["horse_id"], "kind": doc["kind"], "mime_type": doc["mime_type"],
                      "byte_size": doc["byte_size"], "capability": pdocs.CAPABILITY},
        )
        return result

    @router.post("/service-provider/documents/{document_id}/confirm")
    async def confirm_upload(document_id: str, body: ConfirmIn, request: Request, user=Depends(get_current_user)):
        await _gate(user, request, resource_id=document_id)
        doc = await pdocs.confirm_upload(db, user, document_id, sha256=body.sha256, byte_size=body.byte_size)
        await audit.record(
            action="provider.document.uploaded", user=user, request=request,
            resource_type="provider_document", resource_id=document_id,
            metadata={"horse_id": doc["horse_id"], "kind": doc["kind"], "sha256_present": bool(body.sha256)},
        )
        return doc

    @router.get("/service-provider/documents/{document_id}/download")
    async def download_own_document(document_id: str, request: Request, user=Depends(get_current_user)):
        await _gate(user, request, resource_id=document_id)
        row = await pdocs._own_document(db, user, document_id)
        from core.provider_access import require_provider_horse_access
        if is_provider_user(user):await require_provider_horse_access(db,user,row['horse_id'])
        if row.get('storage_provider')=='protected_recovery':
            response=await _protected_file(row)
            await audit.record(action='provider.document.read',user=user,request=request,resource_type='provider_document',resource_id=document_id,metadata={'horse_id':row['horse_id'],'viewer': 'provider'},_db=db)
            return response
        result = pdocs.read_url(row)
        await audit.record(
            action="provider.document.read", user=user, request=request,
            resource_type="provider_document", resource_id=document_id,
            metadata={"horse_id": row.get("horse_id"), "viewer": "provider"},
        )
        return result

    @router.delete("/service-provider/documents/{document_id}")
    async def archive_own_document(document_id: str, request: Request, user=Depends(get_current_user)):
        await _gate(user, request, resource_id=document_id)
        doc = await pdocs.archive_document(db, user, document_id)
        await audit.record(
            action="provider.document.archived", user=user, request=request,
            resource_type="provider_document", resource_id=document_id,
            metadata={"horse_id": doc["horse_id"]},
        )
        return doc

    # ---- facility side ---------------------------------------------------

    # FD-2026-09-09-28 (G1 A8): the owner reads too, so the capability check
    # moved inside _facility_horse where the owner is recognised first.
    @router.get("/horses/{horse_id}/provider-documents")
    async def list_horse_provider_documents(horse_id: str, user=Depends(get_current_user)):
        horse = await _facility_horse(user, horse_id)
        return {"items": await pdocs.list_for_horse(db, horse), "viewer": await _viewer(user, horse)}

    @router.get("/horses/{horse_id}/provider-documents/{document_id}/download")
    async def download_horse_provider_document(horse_id: str, document_id: str, request: Request,
                                               user=Depends(get_current_user)):
        horse = await _facility_horse(user, horse_id)
        row = await pdocs.facility_document(db, user, horse, document_id)
        from core.provider_access import require_provider_horse_access
        if is_provider_user(user):await require_provider_horse_access(db,user,row['horse_id'])
        if row.get('storage_provider')=='protected_recovery':
            response=await _protected_file(row)
            await audit.record(action='provider.document.read',user=user,request=request,resource_type='provider_document',resource_id=document_id,metadata={'horse_id':row['horse_id'],'viewer': 'provider' if is_provider_user(user) else await _viewer(user,horse)},_db=db)
            return response
        result = pdocs.read_url(row)
        await audit.record(
            action="provider.document.read", user=user, request=request,
            resource_type="provider_document", resource_id=document_id,
            metadata={"horse_id": horse_id, "viewer": await _viewer(user, horse)},
        )
        return result

    # ---- purpose/recipient handoff (FF-26-R006) -------------------------
    # 404 unless PROVIDER_FEATURES names document_handoff. The switch runs as
    # a route dependency, before body validation, so an off route reveals
    # nothing.

    def _handoff_enabled() -> None:
        from core import provider_document_handoffs as handoffs
        if not handoffs.enabled():
            raise HTTPException(404, "Not found")

    _handoff = [Depends(_handoff_enabled)]

    @router.post("/service-provider/document-handoffs", status_code=201, dependencies=_handoff)
    async def create_handoff(body: HandoffIn, request: Request, user=Depends(get_current_user)):
        from core import provider_document_handoffs as handoffs
        await _gate(user, request, resource_id=body.horse_id)
        row = await handoffs.create(db, user, horse_id=body.horse_id, document_ids=body.document_ids,
                                    recipient_user_ids=body.recipient_user_ids, purpose=body.purpose,
                                    purpose_note=body.purpose_note, request_id=body.request_id)
        if handoffs.REPLAYED in row:   # a replay: the first send recorded it, and its readers were told then
            return handoffs.provider_view(row, row[handoffs.REPLAYED])
        await audit.record(
            action="provider.document.handoff_created", user=user, request=request,
            resource_type="provider_document_handoff", resource_id=row["id"], barn_id=row.get("barn_id"),
            metadata={"horse_id": row["horse_id"], "purpose": row["purpose"], "document_ids": row["document_ids"],
                      "recipient_user_ids": row["recipient_user_ids"]},
        )
        # create() refused any document a recipient would not be sent, so every one of them is sent now.
        return handoffs.provider_view(row, len(row["document_ids"]))

    @router.get("/service-provider/document-handoffs", dependencies=_handoff)
    async def list_own_handoffs(request: Request, user=Depends(get_current_user)):
        from core import provider_document_handoffs as handoffs
        # A provider account, not the document uploads capability: recipients keep reading a handoff after the
        # provider's plan stops granting uploads, so the provider must still see it to withdraw it (the withdrawal
        # below asks for the same). Making one, above, still needs the capability.
        _require_provider(user)
        return {"items": await handoffs.list_for_provider(db, user), "purposes": list(handoffs.PURPOSES)}

    @router.post("/service-provider/document-handoffs/{handoff_id}/withdraw", dependencies=_handoff)
    async def withdraw_handoff(handoff_id: str, request: Request, user=Depends(get_current_user)):
        from core import provider_document_handoffs as handoffs
        _require_provider(user)
        row, changed = await handoffs.withdraw(db, user, handoff_id)
        if changed:
            await audit.record(action="provider.document.handoff_withdrawn", user=user, request=request,
                               resource_type="provider_document_handoff", resource_id=handoff_id)
        return row

    @router.get("/me/document-handoffs", dependencies=_handoff)
    async def my_handoffs(user=Depends(get_current_user)):
        from core import provider_document_handoffs as handoffs
        return {"items": await handoffs.list_for_recipient(db, user)}

    @router.get("/me/document-handoffs/{handoff_id}/documents/{document_id}/download", dependencies=_handoff)
    async def download_handed_off(handoff_id: str, document_id: str, request: Request,
                                  user=Depends(get_current_user)):
        from core import provider_document_handoffs as handoffs
        # Who may read is checked first (404 otherwise). A file in object storage is answered with a signed link,
        # made before the read is recorded, as before: no bytes are read here. A file in protected recovery storage
        # is answered with its bytes, and those are read only after the read is recorded.
        row = await handoffs.recipient_download(db, user, handoff_id, document_id)
        protected = row.get("storage_provider") == "protected_recovery"
        link = None if protected else pdocs.read_url(row)
        await audit.record(action="provider.document.read", user=user, request=request,
                           resource_type="provider_document", resource_id=document_id,
                           metadata={"viewer": "handoff_recipient", "handoff_id": handoff_id})
        return await _protected_file(row) if protected else link

    from core.provider_editor_commands import register_documents
    register_documents(router,db,get_current_user)
    return router
