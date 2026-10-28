"""Owner purchase proposals into care (FF-11-R003). See core/care_purchase_proposals.py.

Mounted only when ``CARE_PURCHASE_PROPOSALS_ENABLED`` is true for the
environment. Barn management and trainers review what owners bought; the
proposals themselves arrive from Facilities through
``care_purchase_proposals.propose()``, never from this router.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from core import audit
from core import barn_scope
from core import care_purchase_proposals as proposals
from core.tenancy import resolve_barn_id


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["care-purchase-proposals"])

    @router.get("/care/purchase-proposals")
    async def list_pending(user=Depends(get_current_user)):
        barn_scope.require_barn_lead(user, "Barn management or a trainer reviews owner purchases")
        return {"items": await proposals.pending(db, barn_id=resolve_barn_id(user),
                                                 management=barn_scope.is_barn_management(user))}

    @router.post("/care/purchase-proposals/{proposal_id}/decision")
    async def decide(proposal_id: str, body: proposals.DecisionIn, request: Request,
                     user=Depends(get_current_user)):
        barn_scope.require_barn_lead(user, "Barn management or a trainer decides owner purchases")
        barn_id = resolve_barn_id(user)
        result = await proposals.decide(db, barn_id=barn_id, proposal_id=proposal_id, user=user, body=body,
                                        management=barn_scope.is_barn_management(user))
        if not result["replayed"]:
            row = result["proposal"]
            await audit.record(action=f"care.purchase_proposal.{row['state']}", user=user, barn_id=barn_id,
                               request=request, resource_type="care_purchase_proposal", resource_id=row["id"],
                               metadata={"horse_id": row["horse_id"], "kind": row["kind"],
                                         "linked_instruction": row.get("linked_instruction")})
        return result

    return router
