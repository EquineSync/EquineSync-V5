"""Authenticated private recovery API; no provider or business effects."""
from typing import Optional, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import PyMongoError

from core.input_recovery import MAX_BYTES, RecoveryStore, fail


class OpenRecovery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    adapter: str = Field(..., min_length=1, max_length=60)
    subject_id: Optional[str] = Field(None, max_length=200)
    record_id: Optional[str] = Field(None, max_length=200)
    source_version: Optional[str] = Field(None, max_length=200)
    draft_id: Optional[UUID] = None


class SaveRecovery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(..., ge=0, le=2**53 - 2, strict=True)
    write_id: str = Field(..., min_length=6, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    nonce_b64: str = Field(..., min_length=16, max_length=16)
    ciphertext_b64: str = Field(..., min_length=24, max_length=((MAX_BYTES + 18) // 3) * 4)


class RestoreRecovery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=0, le=2**53-2, strict=True)


class DispositionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_ids: list[UUID] = Field(max_length=100)


def build_router(*, db, get_current_user):
    router = APIRouter(prefix="/recovery-drafts", tags=["private-input-recovery"])
    store = RecoveryStore(db)

    async def respond(response, action):
        response.headers["Cache-Control"] = "no-store, private"
        response.headers["Pragma"] = "no-cache"
        try:
            return await action
        except PyMongoError:
            fail(503, "recovery_storage_unavailable", "Private recovery could not be confirmed. Retain your input and retry the same save.")

    @router.post("/open")
    async def open_recovery(body: OpenRecovery, response: Response, user=Depends(get_current_user)):
        return await respond(response, store.open(user, body.model_dump(mode="json")))

    @router.get("")
    async def discover_recovery(response: Response, adapter: str = Query(...), after: Optional[UUID] = Query(None), user=Depends(get_current_user)):
        return await respond(response, store.discover(user, adapter, str(after) if after else None))

    @router.get("/catalogue")
    async def catalogue_recovery(response: Response, state: Literal["active", "discarded"] = "active", after: Optional[UUID] = None, user=Depends(get_current_user)):
        from core.recovery_custody import catalogue
        return await respond(response, catalogue(db, user, state=state, after=str(after) if after else None))

    @router.post("/dispositions")
    async def recovery_dispositions(body: DispositionRequest, response: Response, user=Depends(get_current_user)):
        from core.recovery_custody import disposition_receipts
        return await respond(response, disposition_receipts(db, user, [str(v) for v in body.draft_ids]))

    @router.get("/{draft_id}/export")
    async def export_recovery(draft_id: UUID, response: Response, user=Depends(get_current_user)):
        from core.recovery_custody import export_draft
        response.headers["Content-Disposition"] = f'attachment; filename="private-draft-{draft_id}.json"'
        return await respond(response, export_draft(db, user, str(draft_id)))

    @router.post("/{draft_id}/restore")
    async def restore_recovery(draft_id: UUID, body: RestoreRecovery, response: Response, user=Depends(get_current_user)):
        from core.recovery_custody import restore_draft
        return await respond(response, restore_draft(db, user, str(draft_id), body.expected_revision))

    @router.get("/{draft_id}")
    async def get_recovery(draft_id: UUID, response: Response, user=Depends(get_current_user)):
        return await respond(response, store.get(str(draft_id), user))

    @router.put("/{draft_id}")
    async def save_recovery(draft_id: UUID, body: SaveRecovery, response: Response, user=Depends(get_current_user)):
        return await respond(response, store.save(str(draft_id), user, body.model_dump()))

    @router.delete("/{draft_id}")
    async def discard_recovery(draft_id: UUID, response: Response, expected_revision: int = Query(..., ge=0), user=Depends(get_current_user)):
        return await respond(response, store.discard(str(draft_id), user, expected_revision))

    return router
