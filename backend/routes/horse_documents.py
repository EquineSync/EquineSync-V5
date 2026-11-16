"""routes/horse_documents.py — owner horse documents (core/horse_documents.py; D-V11, G1 A9).

    GET    /horses/{horse_id}/documents                       list (owner, facility health:read, granted provider)
    POST   /horses/{horse_id}/documents/upload-intent         owner, granted provider, or (switch on) barn health staff: mint the PUT URL
    POST   /horses/{horse_id}/documents/{id}/confirm          the uploader: mark the upload complete
    GET    /horses/{horse_id}/documents/{id}/download         any reader: short-lived signed read URL, audited
    DELETE /horses/{horse_id}/documents/{id}                  the owner: archive (retention removes it later)

No Premium check anywhere: these are the owner's documents (FD-2026-09-20-12).
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from core import audit
from core import care_document_review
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
    # FF-10-R007 slice 3 (CARE_DOCUMENT_REVIEW_ENABLED): "unknown" in place of an expiry date. Off, ignored as before.
    expiry: Any = None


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
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id, for_review=True)
        # Reviewing through the owner's grant lists, opens and accepts. It shows no requests, history or export.
        review_only = hdocs.is_review_only(user, viewer)
        items = await hdocs.list_for_horse(db, horse, include_pending_for=user.get("id") if viewer != hdocs.VIEWER_FACILITY else None)
        staff_writer = viewer == hdocs.VIEWER_FACILITY and hdocs.has_capability(user, "health:write") and not review_only
        may_file = hdocs.may_upload(user, viewer) and not review_only
        if viewer == hdocs.VIEWER_FACILITY:
            # Lead, 7 Nov 2026: the screen offers no accept or decline on what this reader filed.
            items = [{**d, "filed_by_viewer": True} if hdocs.filed_by(user, d) else d for d in items]
        if may_file and viewer == hdocs.VIEWER_FACILITY:
            # D-V11: which of these barn staff may correct, so the screen offers Correct only where it will be accepted.
            items = [{**d, "staff_may_correct": hdocs.staff_may_correct(d, horse)} for d in items]
        return {"items": items, "kinds": list(hdocs.DOCUMENT_KINDS), "kind_labels": hdocs.KIND_LABELS,
                "viewer": viewer, "can_upload": may_file,
                "can_archive": viewer == hdocs.VIEWER_OWNER,
                # G1 WS-E documents: requests, history and what this viewer may do
                "requests": [] if review_only else await hdocs.list_requests_for_horse(db, horse),
                "history": [] if review_only else await hdocs.list_history_for_horse(db, horse),
                "can_request": staff_writer, "can_decline": staff_writer,
                "can_revoke": viewer == hdocs.VIEWER_OWNER or staff_writer,
                "can_correct": may_file,
                # D-V11 staff filing: barn staff correct only what barn staff filed (hdocs.require_may_correct).
                **({"can_correct_staff_filed_only": True} if may_file and viewer == hdocs.VIEWER_FACILITY else {}),
                # FF-31-R010: present only while the export is switched on.
                **({"can_export": True} if _media_export_on() and not review_only and viewer != hdocs.VIEWER_MINOR_OWNER else {}),
                # FF-10-R007 slice 3: present only while document review is switched on.
                **(await care_document_review.list_flags(db, user, horse, viewer))}

    def _media_export_on() -> bool:
        from core import media_export
        return media_export.enabled()

    # FF-31-R010 (COMMS_FEATURES=media_export): every original this reader can
    # download, with checksums and links, and every file left out with why.
    @router.get("/horses/{horse_id}/documents/export-manifest")
    async def export_manifest(horse_id: str, request: Request, response: Response, user=Depends(get_current_user)):
        from core import media_export
        if not media_export.enabled():
            raise hdocs.HTTPException(404, "Not found")
        manifest = await media_export.horse_manifest(db, user, horse_id)
        # Which documents were handed out, so "who read document X" finds exports too.
        await audit.record(
            action="horse.documents.exported", user=user, request=request, barn_id=manifest.pop("barn_id", None),
            resource_type="horse", resource_id=horse_id,
            metadata={"viewer": manifest["viewer"], "included": manifest["counts"]["included"],
                      "omitted": manifest["counts"]["omitted"], "complete": manifest["complete"],
                      "document_ids": [e["id"] for e in manifest["included"]]}, _db=db,
        )
        response.headers["Cache-Control"] = "no-store, private"
        return manifest

    @router.post("/horses/{horse_id}/documents/upload-intent", status_code=201)
    async def create_upload_intent(horse_id: str, body: UploadIntentIn, request: Request, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)
        # FF-10-R007 slice 3: source dates required, when on
        review_fields = care_document_review.upload_fields(body.issued_at, body.expires_at, body.expiry)
        result = await hdocs.create_upload_intent(
            db, user, horse, viewer, kind=body.kind, filename=body.filename, mime_type=body.mime_type,
            supersedes_document_id=body.supersedes_document_id, correction_reason=body.correction_reason,
            byte_size=body.byte_size, title=body.title, issued_at=body.issued_at, expires_at=body.expires_at,
            issuer=body.issuer, review_fields=review_fields,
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
        hdocs.refuse_minor_owner(viewer)
        doc = await hdocs.confirm_upload(db, user, horse, document_id, sha256=body.sha256, byte_size=body.byte_size)
        await audit.record(
            action="horse.document.uploaded", user=user, request=request, barn_id=doc["barn_id"],
            resource_type="horse_document", resource_id=document_id,
            metadata={"horse_id": horse_id, "kind": doc["kind"], "sha256_present": bool(body.sha256), "uploaded_by_role": viewer},
        )
        return doc

    @router.get("/horses/{horse_id}/documents/{document_id}/download")
    async def download_document(horse_id: str, document_id: str, request: Request, user=Depends(get_current_user)):
        horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id, for_review=True)
        row = await hdocs.document_for_read(db, horse, document_id)
        if hdocs.is_review_only(user, viewer) and row.get("status") not in hdocs.LISTED_STATUSES:
            raise hdocs.HTTPException(404, "Document not found")   # opens what it lists, never the history
        if row.get("storage_provider") == "protected_recovery":
            from core.recovery_attachments import raw_file
            from fastapi.responses import Response
            from urllib.parse import quote
            if row.get("status") not in {hdocs.STATUS_UPLOADED,hdocs.STATUS_DECLINED}:
                raise hdocs.HTTPException(409, "This document is not available for download")
            metadata,content=await raw_file(db,row["private_draft_id"],row["private_attachment_id"])
            name=await hdocs.download_name(db,horse,row,metadata["name"])
            await audit.record(
                action="horse.document.read", user=user, request=request, barn_id=row.get("barn_id"),
                resource_type="horse_document", resource_id=document_id,
                metadata={"horse_id": horse_id, "kind": row.get("kind"), "viewer": viewer},
            )
            return Response(content,media_type=metadata["type"],headers={"Cache-Control":"no-store, private","Content-Disposition":"attachment; filename*=UTF-8''"+quote(name)})
        if await hdocs.filename_withheld(db, horse, row):
            # FD11: the filename is withheld from this horse's readers, and the storage key (so any signed link) ends
            # in it, so the API serves the bytes itself under a neutral name.
            from fastapi.responses import Response
            from urllib.parse import quote
            content = await hdocs.read_bytes(row)
            await audit.record(
                action="horse.document.read", user=user, request=request, barn_id=row.get("barn_id"),
                resource_type="horse_document", resource_id=document_id,
                metadata={"horse_id": horse_id, "kind": row.get("kind"), "viewer": viewer},
            )
            return Response(content, media_type=row.get("mime_type") or "application/octet-stream",
                            headers={"Cache-Control": "no-store, private",
                                     "Content-Disposition": "attachment; filename*=UTF-8''" + quote(hdocs.neutral_filename(row))})
        result = await hdocs.read_url_view(db, horse, row)
        await audit.record(
            action="horse.document.read", user=user, request=request, barn_id=row.get("barn_id"),
            resource_type="horse_document", resource_id=document_id,
            metadata={"horse_id": horse_id, "kind": row.get("kind"), "viewer": viewer},
        )
        return result

    @router.post("/horses/{horse_id}/documents/{document_id}/share")
    async def share_document(horse_id: str, document_id: str, request: Request, user=Depends(get_current_user)):
        import secrets,hashlib
        from datetime import datetime,timedelta,timezone
        horse,viewer=await hdocs.resolve_horse_for_reader(db,user,horse_id)
        hdocs.refuse_minor_owner(viewer)
        row=await hdocs.document_for_read(db,horse,document_id)
        # FD11: a withheld filename's row gets the API's own share link below, never a signed storage link.
        if row.get('storage_provider')!='protected_recovery' and not await hdocs.filename_withheld(db, horse, row):
            # FF-31-R006: a storage-backed share hands out a signed link anyone holding it can use until it expires,
            # so it is audited like the protected share below.
            result=await hdocs.read_url_view(db, horse, row)
            await audit.record(action='horse.document.share',user=user,request=request,barn_id=row.get('barn_id'),resource_type='horse_document',resource_id=document_id,metadata={'horse_id':horse_id,'viewer':viewer,'link':'signed_storage_url','ttl_minutes':result.get('ttl_minutes')})
            return result
        if row.get('status') not in {hdocs.STATUS_UPLOADED,hdocs.STATUS_DECLINED}:raise hdocs.HTTPException(409,'Document is not available for sharing')
        token=secrets.token_urlsafe(32)
        await db.private_document_share_links.insert_one({'_id':hashlib.sha256(token.encode()).hexdigest(),'horse_id':horse_id,'document_id':document_id,'shared_by':user['id'],'expires_at':(datetime.now(timezone.utc)+timedelta(minutes=15)).isoformat()})
        await audit.record(action='horse.document.share',user=user,request=request,barn_id=row.get('barn_id'),resource_type='horse_document',resource_id=document_id,metadata={'horse_id':horse_id,'viewer':viewer})
        return {'url':str(request.base_url).rstrip('/')+'/api/shared-horse-document/'+token,'ttl_minutes':15}

    @router.get('/shared-horse-document/{token}')
    async def shared_document(token:str, request: Request):
        import hashlib
        from datetime import datetime,timezone
        from core.recovery_disposition import _date
        from core.recovery_attachments import raw_file
        from fastapi.responses import Response
        from urllib.parse import quote
        if not 40<=len(token)<=100:raise hdocs.HTTPException(404,'Shared document unavailable')
        link_id=hashlib.sha256(token.encode()).hexdigest()
        grant=await db.private_document_share_links.find_one({'_id':link_id})
        if not grant or _date(grant['expires_at'])<=datetime.now(timezone.utc):raise hdocs.HTTPException(404,'Shared document unavailable')
        sharer=await db.users.find_one({'id':grant['shared_by']})
        if not sharer or sharer.get('disabled') or sharer.get('deleted_at') or sharer.get('account_status') in {'suspended','disabled','deleted'}:raise hdocs.HTTPException(404,'Shared document unavailable')
        try:
            horse,viewer=await hdocs.resolve_horse_for_reader(db,sharer,grant['horse_id'])
            hdocs.refuse_minor_owner(viewer)
        except hdocs.HTTPException:raise hdocs.HTTPException(404,'Shared document unavailable')
        row=await hdocs.document_for_read(db,horse,grant['document_id'])
        if row.get('status') not in {hdocs.STATUS_UPLOADED,hdocs.STATUS_DECLINED}:raise hdocs.HTTPException(404,'Shared document unavailable')
        if row.get('storage_provider')=='protected_recovery':
            metadata,content=await raw_file(db,row['private_draft_id'],row['private_attachment_id'])
        else:   # FD11: a storage-backed row shared through this link (its filename is withheld)
            content=await hdocs.read_bytes(row)
            metadata={'type':row.get('mime_type') or 'application/octet-stream','name':row.get('filename') or hdocs.neutral_filename(row)}
        name=await hdocs.download_name(db,horse,row,metadata['name'])
        # FF-31-R006: every use of a share link is audited. The reader has no account, so the row names the link (a
        # prefix of its stored hash, never the token), who shared it, and the request's address and user agent.
        await audit.record(action='horse.document.shared_read',user=None,request=request,barn_id=row.get('barn_id'),resource_type='horse_document',resource_id=row.get('id'),metadata={'horse_id':grant['horse_id'],'shared_by':grant['shared_by'],'link_id':link_id[:16]})
        return Response(content,media_type=metadata['type'],headers={'Cache-Control':'no-store, private','Referrer-Policy':'no-referrer','Content-Disposition':"attachment; filename*=UTF-8''"+quote(name)})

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
        barn_id = hdocs.resolve_barn_id(user)
        from core.horse_scope import fenced_horse_ids
        return {"days": days, "documents": await hdocs.list_expiring_for_barn(
            db, barn_id, days=max(1, min(days, 365)), fenced_horse_ids=await fenced_horse_ids(db, user, barn_id))}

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

    from core.document_editor_commands import register
    register(router, db, get_current_user)
    return router
