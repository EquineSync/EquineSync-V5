"""Stored agreement template text versions (FF-30-R012). See core/agreement_texts.py.

Document managers of the barn only. For a signed-in caller every route is
404 while ``AI_FEATURES=agreement_explanation`` is off (sign-in is checked
first). The text itself is returned only by the single-version read, never
in a list or a template row. Every answer, refusals included, is no-store.
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from core import agreement_texts as texts
from core import audit
from core.document_workflows import DOCUMENT_TEMPLATES_COLLECTION
from core.tenancy import barn_filter, resolve_barn_id
from routes.document_signatures import DOCUMENT_MANAGER_ROLES

PRIVATE = {"Cache-Control": "no-store, private", "Vary": "Authorization, X-Active-Barn"}
STATUS = {"agreement_text_integrity_failed": 409, "agreement_text_changed": 409, "agreement_text_unchanged": 409,
          "template_archived": 409, "agreement_text_empty": 422, "agreement_text_too_long": 422,
          "agreement_text_invalid": 422, "agreement_text_not_failed": 409}


class VersionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str  # length is checked by core.agreement_texts, so a refusal never echoes the text
    # The latest version the author reviewed; 0 when the template had none.
    expected_latest_version: int = Field(ge=0)
    # Only when the latest version fails its check: its id, to supersede it.
    supersede_failed_version_id: Optional[str] = Field(default=None, max_length=80)


def _refuse(exc: texts.AgreementTextError):
    raise HTTPException(STATUS.get(exc.code, 409), {"code": exc.code, "message": exc.message}, headers=PRIVATE)


def build_router(*, db, get_current_user) -> APIRouter:
    async def manager(response: Response, user=Depends(get_current_user)):
        if not texts.enabled():
            raise HTTPException(404, "Not found", headers=PRIVATE)
        if (user or {}).get("role") not in DOCUMENT_MANAGER_ROLES:
            raise HTTPException(403, "Admin/Manager only", headers=PRIVATE)
        response.headers.update(PRIVATE)
        return user

    async def template_or_404(user, template_id: str):
        template = await db[DOCUMENT_TEMPLATES_COLLECTION].find_one(barn_filter(user, {"id": template_id}), {"_id": 0})
        if not template:
            raise HTTPException(404, "Document template not found", headers=PRIVATE)
        return template

    router = APIRouter(prefix="/document-signatures", tags=["agreement-texts"])

    @router.get("/templates/{template_id}/texts")
    async def list_versions(template_id: str, user=Depends(manager)):
        await template_or_404(user, template_id)
        return {"template_id": template_id,
                "versions": await texts.list_versions(db, barn_id=resolve_barn_id(user), template_id=template_id)}

    @router.post("/templates/{template_id}/texts", status_code=201)
    async def add_version(template_id: str, body: VersionCreate, request: Request, user=Depends(manager)):
        template = await template_or_404(user, template_id)
        try:
            row = await texts.add_version(db, template=template, text=body.text, created_by=user.get("id"),
                                          expected_latest_version=body.expected_latest_version,
                                          supersede_failed_version_id=body.supersede_failed_version_id)
        except texts.AgreementTextError as exc:
            _refuse(exc)
        await audit.record(
            action="agreement_text.version_added", user=user, request=request,
            resource_type="document_template", resource_id=template_id,
            metadata={"version_id": row["id"], "version": row["version"], "sha256": row["sha256"],
                      "text_length": row["text_length"],
                      "supersedes_failed_version_id": row["supersedes_failed_version_id"]},
            _db=db,
        )
        return texts.summary(row)

    @router.get("/agreement-texts/{version_id}")
    async def read_version(version_id: str, user=Depends(manager)):
        try:
            row: Optional[dict] = await texts.get(db, barn_id=resolve_barn_id(user), version_id=version_id)
        except texts.AgreementTextError as exc:
            _refuse(exc)
        if not row:
            raise HTTPException(404, "Agreement text version not found", headers=PRIVATE)
        return {**texts.summary(row), "text": row["text"]}

    return router
