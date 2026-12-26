"""routes/provider_service_menu.py — a provider's offered-service menu and
client service requests (FF-46-R002; founder decision 27 Oct 2026, Part C).
See core/provider_service_menu.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``service_menu``.

Provider:
  GET  /service-provider/service-menu                      own services, active and retired
  POST /service-provider/service-menu                      add a service
  PUT  /service-provider/service-menu/{service_id}         edit; new terms text adds a terms version
  POST /service-provider/service-menu/{service_id}/retire
  GET  /service-provider/service-requests                  requests to review
  POST /service-provider/service-requests/{id}/decision    accept or decline (books and charges nothing)

Client (a horse's adult owner, or a minor owner's verified guardian):
  GET  /provider-menus/{provider_user_id}                  active services and the custom request
  POST /provider-menus/{provider_user_id}/requests         request a service, or a custom request
  GET  /me/provider-service-requests
  GET  /me/provider-service-requests/eligibility?horse_id=   whether a request for this horse would be accepted, and
                                                           the providers with a current grant on it
  POST /me/provider-service-requests/{id}/withdraw
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from core import audit
from core import provider_service_menu as menu


class ServiceIn(BaseModel):
    name: Optional[str] = Field(None, max_length=200)
    description: Optional[str] = Field(None, max_length=4000)
    location_type: Optional[str] = Field(None, max_length=20)
    price_type: Optional[str] = Field(None, max_length=20)
    price: Optional[Any] = None
    agreement_link: Optional[str] = Field(None, max_length=1000)
    terms: Optional[str] = Field(None, max_length=20_000)
    revision: Optional[int] = None   # on an edit: the revision the form was loaded at


class RequestIn(BaseModel):
    horse_id: str = Field(..., min_length=1, max_length=120)
    service_id: Optional[str] = Field(None, max_length=120)
    custom_title: Optional[str] = Field(None, max_length=400)
    details: Optional[str] = Field(None, max_length=8000)
    operation_id: Optional[str] = Field(None, max_length=120)


class DecisionIn(BaseModel):
    decision: str = Field(..., max_length=20)
    note: Optional[str] = Field(None, max_length=4000)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-service-menu"])

    def _enabled() -> None:
        if not menu.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    async def _audit(action: str, user, request: Request, resource_type: str, row: Dict[str, Any]) -> None:
        await audit.record(action=f"provider_service_menu.{action}", user=user, request=request,
                           barn_id=row.get("barn_id"), resource_type=resource_type, resource_id=row["id"],
                           metadata={"provider_user_id": row.get("provider_user_id")})

    @router.get("/service-provider/service-menu", dependencies=gated)
    async def own(user=Depends(get_current_user)):
        return {"items": await menu.own_menu(db, user), "location_types": list(menu.LOCATIONS),
                "price_types": list(menu.PRICE_TYPES)}

    @router.post("/service-provider/service-menu", status_code=201, dependencies=gated)
    async def create(body: ServiceIn, request: Request, user=Depends(get_current_user)):
        row = await menu.create_service(db, user, body.model_dump())
        await _audit("service_added", user, request, "provider_service", row)
        return row

    @router.put("/service-provider/service-menu/{service_id}", dependencies=gated)
    async def update(service_id: str, body: ServiceIn, request: Request, user=Depends(get_current_user)):
        row = await menu.update_service(db, user, service_id, body.model_dump(exclude_unset=True))
        await _audit("service_updated", user, request, "provider_service", row)
        return row

    @router.post("/service-provider/service-menu/{service_id}/retire", dependencies=gated)
    async def retire(service_id: str, request: Request, user=Depends(get_current_user)):
        row = await menu.retire_service(db, user, service_id)
        if row.pop("_retired_now"):
            await _audit("service_retired", user, request, "provider_service", row)
        return row

    @router.get("/service-provider/service-requests", dependencies=gated)
    async def provider_requests(status: Optional[str] = Query(None, max_length=20),
                                user=Depends(get_current_user)):
        return {"items": await menu.provider_requests(db, user, status=status)}

    @router.post("/service-provider/service-requests/{request_id}/decision", dependencies=gated)
    async def decide(request_id: str, body: DecisionIn, request: Request, user=Depends(get_current_user)):
        row = await menu.decide(db, user, request_id, decision=body.decision, note=body.note)
        await _audit(f"request_{row['status']}", user, request, "provider_service_request", row)
        return (await menu.for_provider(db, user, [row]))[0]

    @router.get("/provider-menus/{provider_user_id}", dependencies=gated)
    async def public(provider_user_id: str, user=Depends(get_current_user)):
        return await menu.public_menu(db, provider_user_id)

    @router.post("/provider-menus/{provider_user_id}/requests", status_code=201, dependencies=gated)
    async def request_service(provider_user_id: str, body: RequestIn, request: Request,
                              user=Depends(get_current_user)):
        row = await menu.request_service(db, user, provider_user_id, body.model_dump())
        created = row.pop("_created", True)
        row = menu._request_view(row)
        if created:   # a replay writes no second row
            await _audit("request_submitted", user, request, "provider_service_request", row)
        return row

    @router.get("/me/provider-service-requests", dependencies=gated)
    async def mine(user=Depends(get_current_user)):
        return {"items": await menu.my_requests(db, user)}

    # Read-only: the request route's own checks (menu.request_eligibility), so a screen offers the form only where
    # a request would be accepted. A refusal has the request's status and words.
    @router.get("/me/provider-service-requests/eligibility", dependencies=gated)
    async def eligibility(horse_id: str = Query(..., min_length=1, max_length=120), user=Depends(get_current_user)):
        return await menu.request_eligibility(db, user, horse_id)

    @router.post("/me/provider-service-requests/{request_id}/withdraw", dependencies=gated)
    async def withdraw(request_id: str, request: Request, user=Depends(get_current_user)):
        row = await menu.withdraw(db, user, request_id)
        await _audit("request_withdrawn", user, request, "provider_service_request", row)
        return row

    return router
