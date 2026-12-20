"""#1597: a barn's or a trainer's emergency veterinary care clause, and its clients' approvals.

Behind CARE_EMERGENCY_CLAUSE_ENABLED (core/emergency_care_clause_records): with it off every route answers 404.

- GET  /emergency-care-clause/mine             the barn's (owner or manager) or the trainer's own: the current version,
                                                who has approved it, and the template's version
- POST /emergency-care-clause/preview          the words a set of blanks makes, without saving anything
- POST /emergency-care-clause                  save the blanks as a new version (the same blanks add nothing), naming
                                                in based_on the party and version the page was opened on (409 if
                                                either has changed since)
- GET  /emergency-care-clause/to-approve       the current versions this person is asked to approve and hasn't
- POST /emergency-care-clause/{id}/approve     approve that version as shown (its hash), with the box ticked, for
                                                for_user_id (a guardian's child; by default themselves)
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool

from core import emergency_care_clause as clause
from core import emergency_care_clause_records as records
from core.client_ip import client_ip


class ApprovalIn(BaseModel):
    sha256: str = Field(..., max_length=64)
    agreed: StrictBool
    for_user_id: Optional[str] = Field(None, max_length=200)    # a guardian names the child; by default, themselves


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["emergency-care-clause"])

    @router.get("/emergency-care-clause/mine")
    async def my_clause(user=Depends(get_current_user)):
        records.require_enabled()
        return await records.provider_view(db, user)

    @router.post("/emergency-care-clause/preview")
    async def preview_clause(body: Dict[str, Any] = Body(default_factory=dict), user=Depends(get_current_user)):
        records.require_enabled()
        party, _ = await records.provider_party(db, user)
        title, paragraphs = clause.render(party, clause.validate(party, body))
        return {"title": title, "paragraphs": paragraphs}

    @router.post("/emergency-care-clause")
    async def save_clause(request: Request, body: Dict[str, Any] = Body(default_factory=dict),
                          user=Depends(get_current_user)):
        records.require_enabled()
        return await records.save_version(db, user, body, request=request)

    @router.get("/emergency-care-clause/to-approve")
    async def clauses_to_approve(user=Depends(get_current_user)):
        records.require_enabled()
        return {"to_approve": await records.to_approve(db, user)}

    @router.post("/emergency-care-clause/{clause_id}/approve")
    async def approve_clause(clause_id: str, body: ApprovalIn, request: Request, user=Depends(get_current_user)):
        records.require_enabled()
        if body.agreed is not True:
            raise HTTPException(422, {"code": "clause_not_agreed", "message": "Tick the box to approve the clause."})
        return await records.approve(db, user, clause_id, sha256=body.sha256, ip=client_ip(request),
                                     for_user_id=body.for_user_id, request=request)

    return router
