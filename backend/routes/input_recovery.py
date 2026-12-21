"""Authenticated private recovery API; no provider or business effects."""
from typing import Optional, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import model_validator, BaseModel, ConfigDict, Field
from pymongo.errors import PyMongoError

from core.input_recovery import COLLECTION as RECOVERY_COLLECTION, MAX_BYTES, RecoveryStore, fail

TRANSFER_EDITOR = "care_editor_transfer"


class OpenRecovery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    adapter: str = Field(..., min_length=1, max_length=60)
    subject_id: Optional[str] = Field(None, max_length=256)
    record_id: Optional[str] = Field(None, max_length=256)
    source_version: Optional[str] = Field(None, max_length=200)
    draft_id: Optional[UUID] = None

    @model_validator(mode="after")
    def preserve_existing_context_bounds(self):
        # Only the new participant adapter binds the existing256-char message
        # identifiers. All prior adapter context limits remain200.
        if self.adapter != "participant_reply" and any(value is not None and len(value)>200 for value in (self.subject_id,self.record_id)):
            raise ValueError("Recovery context identifier exceeds the supported length")
        return self


class HeldSave(BaseModel):
    """#1888, the lead's ruling on 4015cd75 (item 2): the held-save exit, asked by the care-plan form's own context (the
    one it opens its draft in), and whether to clear the held save. The daily check's drawer asks it too, by its own
    context, for the queued command its draft holds (#1700)."""
    model_config = ConfigDict(extra="forbid")
    adapter: str = Field(..., min_length=1, max_length=60)
    subject_id: Optional[str] = Field(None, max_length=200)
    record_id: Optional[str] = Field(None, max_length=200)
    source_version: Optional[str] = Field(None, max_length=200)
    clear: bool = Field(False, strict=True)


class SaveRecovery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(..., ge=0, le=2**53 - 2, strict=True)
    write_id: str = Field(..., min_length=6, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    nonce_b64: str = Field(..., min_length=16, max_length=16)
    ciphertext_b64: str = Field(..., min_length=24, max_length=((MAX_BYTES + 18) // 3) * 4)


class RestoreRecovery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, le=2**53-2, strict=True)


class AttachmentCipher(BaseModel):
    model_config = ConfigDict(extra="forbid")
    nonce_b64: str = Field(min_length=16, max_length=16)
    ciphertext_b64: str = Field(min_length=24, max_length=350000)


class AttachmentReference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: Literal["task_evidence", "message", "provider_logo"]
    target_id: str = Field(min_length=1, max_length=200, pattern=r"^[a-zA-Z0-9_.:-]+$")


class DispositionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_ids: list[UUID] = Field(max_length=100)


def build_router(*, db, get_current_user):
    router = APIRouter(prefix="/recovery-drafts", tags=["private-input-recovery"])
    store = RecoveryStore(db)

    async def _only_a_transfer_draft(user, adapter) -> None:
        """FF-07-R007: the gate lets these through on a read-only barn for the transfer editor's drafts, and nothing else."""
        from core.tenancy import OPEN_DRAFT_ADAPTERS, read_only_refusal
        # Dunning's refusal, or a workspace read-only after its free period ended (slice 1b). The drafts the payment
        # gate keeps open to an account it refuses are not narrowed for a free period: no more than when it is locked.
        refusal = None if adapter == TRANSFER_EDITOR else await read_only_refusal(
            db, user, free_period=adapter not in OPEN_DRAFT_ADAPTERS)
        if refusal is not None:
            raise refusal

    async def _adapter_of(draft_id: str, user) -> Optional[str]:
        row = await db[RECOVERY_COLLECTION].find_one({"draft_id": draft_id, "user_id": user.get("id")}, {"_id": 0, "adapter": 1})
        return (row or {}).get("adapter")

    async def respond(response, action):
        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        try:
            return await action
        except PyMongoError:
            fail(503, "recovery_storage_unavailable", "Private recovery could not be confirmed. Retain your input and retry the same save.")

    @router.post("/open")
    async def open_recovery(body: OpenRecovery, response: Response, user=Depends(get_current_user)):
        await _only_a_transfer_draft(user, body.adapter)
        return await respond(response, store.open(user, body.model_dump(mode="json")))

    @router.post("/held-save")
    async def held_save(body: HeldSave, response: Response, user=Depends(get_current_user)):
        """#1888, the lead's ruling on 4015cd75 (item 2): what is known of a held care-plan save that tells the owner
        (saved, not saved or not confirmed; the ruling on 6c169ce1), for someone who may no longer tell the owner, and,
        with ``clear``, clearing it (core/input_recovery.held_save). Also a daily check's held command (#1700)."""
        # A read-only barn refuses this before it runs (it is not in core/tenancy.ALLOWED_WHILE_READ_ONLY); checked
        # here as well, as for a discard, so listing it there later would still clear nothing on a read-only barn.
        await _only_a_transfer_draft(user, body.adapter)
        context = body.model_dump(mode="json", exclude={"clear"})
        return await respond(response, store.held_save(user, context, clear=body.clear))

    @router.get("")
    async def discover_recovery(response: Response, adapter: str = Query(...), after: Optional[UUID] = Query(None), subject_id: Optional[str] = Query(None, min_length=1, max_length=256), device_check: bool = Query(False), user=Depends(get_current_user)):
        return await respond(response, store.discover(user, adapter, str(after) if after else None, subject_id=subject_id, device_check=device_check))

    @router.get("/catalogue")
    async def catalogue_recovery(response: Response, state: Literal["active", "discarded"] = "active", after: Optional[UUID] = None, user=Depends(get_current_user)):
        from core.recovery_custody import catalogue
        return await respond(response, catalogue(db, user, state=state, after=str(after) if after else None))

    @router.post("/dispositions")
    async def recovery_dispositions(body: DispositionRequest, response: Response, user=Depends(get_current_user)):
        from core.recovery_custody import disposition_receipts
        return await respond(response, disposition_receipts(db, user, [str(v) for v in body.draft_ids]))

    @router.get("/{draft_id}/attachments")
    async def attachment_list(draft_id: UUID, response: Response, after: UUID | None = None, user=Depends(get_current_user)):
        from core.recovery_attachments import list_files
        return await respond(response, list_files(db, user, str(draft_id), str(after) if after else None))

    @router.put("/{draft_id}/attachments/{attachment_id}")
    async def attachment_manifest(draft_id: UUID, attachment_id: UUID, body: AttachmentCipher, response: Response, user=Depends(get_current_user)):
        from core.recovery_attachments import put_manifest
        return await respond(response, put_manifest(db, user, str(draft_id), str(attachment_id), body.model_dump()))

    @router.put("/{draft_id}/attachments/{attachment_id}/chunks/{index}")
    async def attachment_chunk(draft_id: UUID, attachment_id: UUID, index: int, body: AttachmentCipher, response: Response, user=Depends(get_current_user)):
        from core.recovery_attachments import put_chunk
        return await respond(response, put_chunk(db, user, str(draft_id), str(attachment_id), index, body.model_dump()))

    @router.get("/{draft_id}/attachments/{attachment_id}/chunks/{index}")
    async def attachment_read_chunk(draft_id: UUID, attachment_id: UUID, index: int, response: Response, user=Depends(get_current_user)):
        from core.recovery_attachments import get_chunk
        return await respond(response, get_chunk(db, user, str(draft_id), str(attachment_id), index))

    @router.post("/{draft_id}/attachments/{attachment_id}/complete")
    async def attachment_complete(draft_id: UUID, attachment_id: UUID, response: Response, user=Depends(get_current_user)):
        from core.recovery_attachments import finish
        return await respond(response, finish(db, user, str(draft_id), str(attachment_id)))

    @router.delete("/{draft_id}/attachments/{attachment_id}")
    async def attachment_discard(draft_id: UUID, attachment_id: UUID, response: Response, user=Depends(get_current_user)):
        from core.recovery_attachments import discard
        return await respond(response, discard(db, user, str(draft_id), str(attachment_id)))

    @router.post("/{draft_id}/attachments/{attachment_id}/message-attachment")
    async def message_attachment(draft_id: UUID, attachment_id: UUID, response: Response, user=Depends(get_current_user)):
        from core.recovery_attachments import prepare_message_attachment
        return await respond(response, prepare_message_attachment(db,user,str(draft_id),str(attachment_id)))

    @router.post("/{draft_id}/attachments/{attachment_id}/reference")
    async def attachment_reference(draft_id: UUID, attachment_id: UUID, body: AttachmentReference, response: Response, user=Depends(get_current_user)):
        from core.recovery_attachments import prepare_reference
        return await respond(response, prepare_reference(db,user,str(draft_id),str(attachment_id),body.purpose,body.target_id))

    @router.get("/{draft_id}/attachments/{attachment_id}/export")
    async def attachment_export(draft_id: UUID, attachment_id: UUID, user=Depends(get_current_user)):
        from core.recovery_attachments import raw_file
        from core.recovery_custody import exportable_row
        from urllib.parse import quote
        await exportable_row(db,user,str(draft_id))
        metadata,content=await raw_file(db,str(draft_id),str(attachment_id))
        return Response(content,media_type=metadata['type'] or 'application/octet-stream',headers={"Cache-Control":"no-store, private","Content-Disposition":"attachment; filename*=UTF-8''"+quote(metadata['name'])})

    @router.get("/{draft_id}/export")
    async def export_recovery(draft_id: UUID, response: Response, user=Depends(get_current_user)):
        from core.recovery_custody import export_draft
        response.headers["Content-Disposition"] = f'attachment; filename="private-draft-{draft_id}.json"'
        return await respond(response, export_draft(db, user, str(draft_id)))

    @router.get("/{draft_id}/ai-history")
    async def historical_ai_review(draft_id: UUID, response: Response, user=Depends(get_current_user)):
        from core.ai_historical_recovery import historical_review
        return await respond(response, historical_review(db, user, str(draft_id)))

    @router.post("/{draft_id}/restore")
    async def restore_recovery(draft_id: UUID, body: RestoreRecovery, response: Response, user=Depends(get_current_user)):
        from core.recovery_custody import restore_draft
        return await respond(response, restore_draft(db, user, str(draft_id), body.expected_revision))

    @router.get("/{draft_id}")
    async def get_recovery(draft_id: UUID, response: Response, user=Depends(get_current_user)):
        return await respond(response, store.get(str(draft_id), user))

    @router.put("/{draft_id}")
    async def save_recovery(draft_id: UUID, body: SaveRecovery, response: Response, user=Depends(get_current_user)):
        await _only_a_transfer_draft(user, await _adapter_of(str(draft_id), user))
        return await respond(response, store.save(str(draft_id), user, body.model_dump()))

    @router.delete("/{draft_id}")
    async def discard_recovery(draft_id: UUID, response: Response, expected_revision: int = Query(..., ge=0), user=Depends(get_current_user)):
        await _only_a_transfer_draft(user, await _adapter_of(str(draft_id), user))
        return await respond(response, store.discard(str(draft_id), user, expected_revision))

    return router
