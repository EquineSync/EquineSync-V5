"""Care availability for operators (FF-08/09/10/11-R011).

Read-only. Management and trainers see which Care lanes are available and,
for a held lane, the reason and the prerequisite it waits for. Nothing here
changes what any route allows.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Response

from core import barn_scope
from core import care_capability_matrix as matrix


def build_router(*, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-capabilities"])

    @router.get("/care/capability-matrix")
    async def read_capability_matrix(response: Response, family: Optional[str] = None,
                                     user=Depends(get_current_user)):
        barn_scope.require_barn_lead(user, "Barn management or a trainer reviews Care availability")
        if family is not None and family not in matrix.FAMILIES:
            raise HTTPException(404, "Unknown Care family")
        response.headers["Cache-Control"] = "no-store"
        return matrix.operator_view(family)

    return router
