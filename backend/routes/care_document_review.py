"""The barn's horse-document review queue and accepting a document (FF-10-R007, slice 3). See
core/care_document_review.py.

Mounted only when ``CARE_DOCUMENT_REVIEW_ENABLED`` is true for the environment. Whoever may both read and write the
barn's health records reads the queue and accepts a document through an editor command with a receipt. Acceptance is
audited.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from core import care_document_review as review
from core import horse_documents as docs
from core import recovery_documents as recovery
from core import document_editor_effects as effects
from core.document_editor_commands import record_audit
from core.editor_commands import register_editor_command
from core.tenancy import resolve_barn_id


class Accept(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_id: str = Field(min_length=1, max_length=128)
    uploaded_at: str = Field(min_length=1, max_length=64)   # the version read
    sha256: Optional[str] = Field(None, max_length=64)   # None for an upload confirmed without a content hash


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-document-review"])

    @router.get("/documents/review-queue")
    async def review_queue(user=Depends(get_current_user)):
        return await review.queue(db, user, resolve_barn_id(user))

    async def preflight(body, user, context, base):
        horse, viewer = await docs.resolve_horse_for_reader(db, user, context["subject_id"])
        await review.accept_source(db, user, horse, viewer, body)

    async def execute(body, request, user, context, base, request_id):
        horse, viewer = await docs.resolve_horse_for_reader(db, user, context["subject_id"])
        result = await review.accept(db, user, horse, viewer, body, request_id)
        if result.get("written"):
            await record_audit(db, user, request, horse, result, "reviewed")
        return result

    async def reconcile(user, context, receipt):
        return await effects.reconcile(db, user, context["subject_id"], "accept", receipt["request_id"])

    register_editor_command(router, db=db, get_current_user=get_current_user, adapter="document_editor_review",
                            action="accept", model=Accept, authorize=recovery.authorize, execute=execute,
                            preflight=preflight, reconcile=reconcile,
                            project_result=lambda result: {"id": result["id"], "review": result.get("review")})
    return router
