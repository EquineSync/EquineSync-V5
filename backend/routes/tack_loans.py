"""Tack and equipment loans (FF-25-R004/R005). See core/tack_loans.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``tack_loans``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import tack_loans as tl


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["tack-loans"])
    root = "/tack-loans"

    def _require_on() -> None:
        if not tl.enabled():
            raise HTTPException(404, "Not found")

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        on = tl.enabled()
        return {"enabled": on, "return_conditions": list(tl.RETURN_CONDITIONS) if on else [],
                "can_run_overdue": on and tl._role(user) in tl.MANAGERS,
                "unavailable": dict(tl.UNAVAILABLE) if on else {}}

    @router.get(f"{root}/items")
    async def items(user=Depends(get_current_user)):
        _require_on()
        return await tl.lendable_items(db, user)

    @router.get(f"{root}/members")
    async def members(user=Depends(get_current_user)):
        """Who an item can be lent to or kept by: only for people who keep loan settings or lend."""
        _require_on()
        if not await tl.may_pick_members(db, user):
            return []
        from core.tenancy import resolve_barn_id
        rows = await tl.barn_members(db, resolve_barn_id(user))
        return [{"id": uid, "name": name} for uid, name in sorted(rows.items(), key=lambda x: x[1].lower())]

    @router.put(f"{root}/items/{{item_id}}")
    async def set_profile(item_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await tl.set_profile(db, user, item_id, body)
        await audit.record(action="tack_loan.profile_set", user=user, request=request, resource_type="equipment_item",
                           resource_id=item_id, outcome="success", status_code=200,
                           metadata={"ownership": row["ownership"], "loanable": row["loanable"],
                                     "custodians": len(row["custodians"]), "version": row["version"]}, _db=db)
        return row

    @router.get(root)
    async def loans(state: str = "all", user=Depends(get_current_user)):
        _require_on()
        return await tl.list_loans(db, user, state)

    @router.post(root)
    async def checkout(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await tl.checkout(db, user, body)
        if not row.pop("replayed"):
            await audit.record(action="tack_loan.checked_out", user=user, request=request, resource_type="tack_loan",
                               resource_id=row["id"], outcome="success", status_code=200,
                               metadata={"item_id": row["item_id"], "holder_id": row["holder"]["id"]}, _db=db)
        return row

    @router.post(f"{root}/{{loan_id}}/return")
    async def record_return(loan_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await tl.record_return(db, user, loan_id, body)
        if not row.pop("replayed"):
            await audit.record(action="tack_loan.returned", user=user, request=request, resource_type="tack_loan",
                               resource_id=row["id"], outcome="success", status_code=200,
                               metadata={"condition": row["return"]["condition"]}, _db=db)
        return row

    @router.post(f"{root}/{{loan_id}}/review")
    async def record_review(loan_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await tl.record_review(db, user, loan_id, body)
        await audit.record(action="tack_loan.reviewed", user=user, request=request, resource_type="tack_loan",
                           resource_id=row["id"], outcome="success", status_code=200, metadata={"outcome": "ready"}, _db=db)
        return row

    @router.post(f"{root}/{{loan_id}}/corrections")
    async def correct_return(loan_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await tl.correct_return(db, user, loan_id, body)
        if not row.pop("replayed"):
            await audit.record(action="tack_loan.return_corrected", user=user, request=request, resource_type="tack_loan",
                               resource_id=row["id"], outcome="success", status_code=200,
                               metadata={"corrections": len(row["corrections"])}, _db=db)
        return row

    @router.post(f"{root}/overdue/run")
    async def run_overdue(request: Request, user=Depends(get_current_user)):
        """Management: send this barn's overdue notices now (the background job does it when enabled)."""
        _require_on()
        if tl._role(user) not in tl.MANAGERS:
            raise HTTPException(403, "Barn management only.")
        from core.tenancy import resolve_barn_id
        result = await tl.run_overdue_tick(db, barn_id=resolve_barn_id(user))
        await audit.record(action="tack_loan.overdue_run", user=user, request=request, resource_type="tack_loan",
                           resource_id=resolve_barn_id(user), outcome="success", status_code=200,
                           metadata=result["stats"], _db=db)
        return result

    return router
