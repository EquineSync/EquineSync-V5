"""Horse life events (FF-06-R006) and the identity capability table (FF-06-R011).

Life-event routes answer 404 unless ``HLC_FEATURES`` names
``lifecycle_facts``. The capability table is always available: it says
truthfully which identity and lifecycle actions exist here, who holds them,
and why the others are unavailable.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit, hlc_features
from core import horse_life_facts as life
from core.horse_scope import account_horse_read_filter, horse_read_filter
from core.leasee_grants import may_write_as_owner
from core.permissions import has_capability
from core.provider_access import grant_horse_filter, is_provider_user, provider_grants


class LifeFactIn(BaseModel):
    request_id: str
    event: str
    source: str
    asserted_date: str
    source_detail: str = Field(max_length=500)
    note: Optional[str] = Field(default=None, max_length=1000)


class LifeFactCorrectionIn(BaseModel):
    request_id: str
    reason: str = Field(max_length=500)
    event: Optional[str] = None
    source: Optional[str] = None
    asserted_date: Optional[str] = None
    source_detail: Optional[str] = Field(default=None, max_length=500)
    note: Optional[str] = Field(default=None, max_length=1000)


def _row(action: str, route: Optional[str], who: str, available: bool, yours: bool,
         reason: Optional[str]) -> Dict[str, Any]:
    return {"action": action, "route": route, "who": who, "available": available,
            "available_to_you": available and yours, "reason": None if available else reason}


def capability_table(user: Dict[str, Any], horse: Dict[str, Any], *, owner: bool, may_record: bool) -> list:
    # Each row uses the same test as the route it describes.
    manage = has_capability(user, "barn:manage") and user.get("barn_id") == horse.get("barn_id")
    staged = hlc_features.enabled(hlc_features.STAGED_TRANSFERS)
    facts = hlc_features.enabled(life.FEATURE)
    from core.horse_identity_authority import no_owner_on_file
    identity_owner_decides = hlc_features.enabled(hlc_features.IDENTITY_AUTHORITY)
    correction = _row(
        "identity_correction", "POST /horses/{id}/corrections",
        "barn management, while no owner is on file" if identity_owner_decides else "barn management",
        True, manage and (not identity_owner_decides or no_owner_on_file(horse)), None,
    )
    if not correction["available_to_you"]:
        correction["denial_reason"] = (
            "An owner is on file, so identity changes require owner review." if manage
            else "Direct corrections require barn management access."
        )
    rows = [
        correction,
        _row("passport", "POST /horses/{id}/passport", "barn management", True, manage, None),
        _row("duplicate_merge", "POST /horses/{id}/merge", "barn management", True, manage, None),
        _row("ownership_transfer", "POST /horse-transfers", "current owner", True, owner, None),
        _row("ownership_recorded_by_management", "POST /horses/{id}/transfer (completed)", "barn management",
             not staged, manage,
             "Ownership changes only when the new owner accepts a transfer started by the current owner."),
        _row("life_events", "POST /horses/{id}/life-facts", "owner or barn management", facts, may_record,
             "Recording birth, retirement, disappearance, return and death is not switched on in this environment."),
    ]
    rows += [_row(item["action"], None, "nobody yet", False, False, item["reason"]) for item in life.UNAVAILABLE]
    return rows


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["horse-life-facts"])

    def _on() -> None:
        if not hlc_features.enabled(life.FEATURE):
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, horse_id: str, state) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="horse", resource_id=horse_id,
                           outcome="success", status_code=200,
                           metadata={"life_status": state["effective"]["life_status"],
                                     "basis_fact_id": state["effective"]["basis_fact_id"]}, _db=db)

    @router.get("/horses/{horse_id}/identity-capabilities")
    async def identity_capabilities(horse_id: str, user=Depends(get_current_user)):
        if is_provider_user(user):
            grants = await provider_grants(db, user)
            if not any(grant.get("horse_id") == horse_id for grant in grants):
                raise HTTPException(404, "Horse not found")
            # Both scopes must match the stored horse used for the capability decision.
            scope = {"$and": [
                grant_horse_filter(grants, horse_id),
                horse_read_filter(user, {"id": horse_id}),
            ]}
        else:
            scope = await account_horse_read_filter(db, user, extra={"id": horse_id})
        horse = await db.horses.find_one(scope, {"_id": 0})
        if not horse or not (life.may_read(user, horse) or await life.may_record(db, user, horse)):
            raise HTTPException(404, "Horse not found")
        return {"horse_id": horse_id, "actions": capability_table(user, horse, owner=await may_write_as_owner(db, user, horse),
                                                                 may_record=await life.may_record(db, user, horse))}

    @router.get("/horses/{horse_id}/life-facts")
    async def list_facts(horse_id: str, user=Depends(get_current_user)):
        _on()
        return await life.view(db, user, horse_id)

    @router.post("/horses/{horse_id}/life-facts")
    async def record_fact(horse_id: str, body: LifeFactIn, request: Request, user=Depends(get_current_user)):
        _on()
        state = await life.record(db, user, horse_id, request_id=life.request_id_of(body.request_id),
                                  event=body.event, source=body.source, asserted_date=body.asserted_date,
                                  source_detail=body.source_detail, note=body.note)
        await _audit("horse.life_fact_recorded", user, request, horse_id, state)
        return state

    @router.post("/horses/{horse_id}/life-facts/{fact_id}/correct")
    async def correct_fact(horse_id: str, fact_id: str, body: LifeFactCorrectionIn, request: Request,
                           user=Depends(get_current_user)):
        _on()
        state = await life.correct(db, user, horse_id, fact_id, request_id=life.request_id_of(body.request_id),
                                   reason=body.reason, event=body.event, source=body.source,
                                   asserted_date=body.asserted_date, source_detail=body.source_detail,
                                   note=body.note)
        await _audit("horse.life_fact_corrected", user, request, horse_id, state)
        return state

    return router
