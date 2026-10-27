"""Restock requests (FF-24-R008). See core/restock_requests.py.

Every route except ``capabilities`` answers 404 unless ``FACILITY_FEATURES``
names ``restock_requests``.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from core import audit
from core import restock_requests as rr


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["restock-requests"])
    root = "/restock-requests"

    def _require_on() -> None:
        if not rr.enabled():
            raise HTTPException(404, "Not found")

    async def _audit(action: str, user, request: Request, resource_id: str, metadata: Dict[str, Any]) -> None:
        await audit.record(action=action, user=user, request=request, resource_type="restock_request",
                           resource_id=resource_id, outcome="success", status_code=200, metadata=metadata, _db=db)

    @router.get(f"{root}/capabilities")
    async def capabilities(user=Depends(get_current_user)):
        return rr.capabilities(user)

    @router.get(root)
    async def list_requests(scope: str = "open", user=Depends(get_current_user)):
        _require_on()
        return await rr.list_requests(db, user, scope)

    @router.post(root)
    async def raise_request(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await rr.raise_request(db, user, body)
        if not row.pop("replayed"):
            await _audit("restock_request.raised", user, request, row["id"], {"kind": row["kind"], "source": "manual"})
        return row

    @router.get(f"{root}/people")
    async def people(user=Depends(get_current_user)):
        _require_on()
        return await rr.people(db, user)

    @router.post(f"{root}/from-thresholds")
    async def from_thresholds(request: Request, user=Depends(get_current_user)):
        _require_on()
        result = await rr.raise_from_thresholds(db, user)
        if result["raised"]:
            await _audit("restock_request.raised_from_thresholds", user, request, "thresholds", {"count": len(result["raised"])})
        return result

    @router.post(f"{root}/{{request_id}}/actions")
    async def act(request_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        _require_on()
        row = await rr.act(db, user, request_id, body)
        await _audit(f"restock_request.{body.get('action')}", user, request, row["id"], {"status": row["status"], "version": row["version"]})
        return row

    return router
