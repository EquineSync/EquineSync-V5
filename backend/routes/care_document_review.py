"""The barn's horse-document review queue and accepting a document (FF-10-R007, slice 3). See
core/care_document_review.py.

Mounted only when ``CARE_DOCUMENT_REVIEW_ENABLED`` is true for the environment. Whoever ``may_review`` a horse reads its
documents in the queue and accepts one through an editor command with a receipt. Acceptance is audited.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from core import audit
from core import care_document_review as review
from core import care_health_review_grant as grants
from core import care_review_delegation as delegation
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

    @router.get("/horses/{horse_id}/health-review-grant")
    async def read_grant(horse_id: str, user=Depends(get_current_user)):
        return await grants.view(db, user, resolve_barn_id(user), horse_id)

    @router.put("/horses/{horse_id}/health-review-grant")
    async def write_grant(horse_id: str, request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        out = await grants.set_grant(db, user, barn_id, horse_id, body or {})
        await audit.record(action="care.health_review_grant.set", user=user, barn_id=out["barn_id"], request=request, resource_type="horse",
                           resource_id=horse_id, outcome="success", status_code=200,
                           metadata={"granted": out["granted"], "version": out["version"]}, _db=db)
        return out

    @router.get("/care/review-delegates")
    async def read_delegates(user=Depends(get_current_user)):
        return await delegation.view(db, user, resolve_barn_id(user))

    @router.put("/care/review-delegates/{delegate_id}")
    async def write_delegate(delegate_id: str, request: Request, body: dict = Body(...), user=Depends(get_current_user)):
        barn_id = resolve_barn_id(user)
        out = await delegation.set_delegation(db, user, barn_id, delegate_id, body or {})
        await audit.record(action="care.health_review_delegation.set", user=user, barn_id=barn_id, request=request, resource_type="user",
                           resource_id=delegate_id, outcome="success", status_code=200,
                           metadata={"delegated": out["delegated"], "version": out["version"]}, _db=db)
        return out

    async def preflight(body, user, context, base):
        horse, viewer = await docs.resolve_horse_for_reader(db, user, context["subject_id"], for_review=True)
        await review.accept_source(db, user, horse, viewer, body)

    async def execute(body, request, user, context, base, request_id):
        horse, viewer = await docs.resolve_horse_for_reader(db, user, context["subject_id"], for_review=True)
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
