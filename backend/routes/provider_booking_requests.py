"""routes/provider_booking_requests.py — booking requests from the provider directory, first part (FF-27-R009).
See core/provider_booking_requests.py.

All routes 404 unless ``PROVIDER_FEATURES`` names both ``directory`` and ``directory_bookings``.

The provider:
  GET  /service-provider/directory/listing/bookings                 whether they take booking requests
  PUT  /service-provider/directory/listing/bookings                 {open: true|false}
  GET  /service-provider/booking-requests
  POST /service-provider/booking-requests/{request_id}/decline      {reason}
  POST /service-provider/booking-requests/{request_id}/accept       optional {timing}; plans the visit if it can
  POST /service-provider/booking-requests/{request_id}/plan         once every horse is shared; optional {timing}

The horse's owner side, the barn's management, or the horse's trainer (founder B-Q1):
  GET  /directory/providers/{listing_id}/booking                    the form: listing, menu, credentials, warning
  POST /directory/providers/{listing_id}/booking-requests           optional operation_id; share_records (owner side)
  GET  /me/booking-requests
  GET  /me/booking-requests/{request_id}
  POST /me/booking-requests/{request_id}/withdraw

The owner side of a horse on a request (founder B-Q2):
  GET  /booking-requests/{request_id}                               the requester, or the owner side for its horses
  POST /booking-requests/{request_id}/share                         shares its horses' care records with the provider
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from core import audit
from core import provider_booking_requests as bk
from core import provider_visits as pv
from core.provider_entitlements import require_provider_capability


class OpenIn(BaseModel):
    open: Any = None


class RequestIn(BaseModel):
    horse_ids: List[Any] = Field(..., max_length=40)
    service_id: Optional[str] = Field(None, max_length=120)
    custom_title: Optional[str] = Field(None, max_length=1000)
    details: Optional[str] = Field(None, max_length=10000)
    category: Optional[str] = Field(None, max_length=40)
    preferred_timing: Dict[str, Any]
    respond_by: Optional[str] = Field(None, max_length=40)
    note: Optional[str] = Field(None, max_length=10000)
    operation_id: Optional[str] = Field(None, max_length=200)
    share_records: Any = None   # checked in core: true or false


class DeclineIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=10000)


class AcceptIn(BaseModel):
    timing: Optional[Dict[str, Any]] = None


logger = logging.getLogger(__name__)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["provider-booking-requests"])

    def _enabled() -> None:
        if not bk.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    async def _audit(action: str, user, request: Request, row: Dict[str, Any]) -> None:
        await audit.record(action=f"provider_booking_request.{action}", user=user, request=request,
                           barn_id=row.get("barn_id"), resource_type="provider_booking_request",
                           resource_id=row["id"], metadata={"listing_id": row.get("listing_id"),
                                                            "status": row.get("status")})

    @router.get("/service-provider/directory/listing/bookings", dependencies=gated)
    async def bookings_state(user=Depends(get_current_user)):
        return await bk.bookings_state(db, user)

    @router.put("/service-provider/directory/listing/bookings", dependencies=gated)
    async def set_bookings(body: OpenIn, request: Request, user=Depends(get_current_user)):
        out = await bk.set_bookings_open(db, user, body.open)
        await audit.record(action="provider_directory.bookings_opened" if out["open"] else
                           "provider_directory.bookings_closed", user=user, request=request,
                           resource_type="provider_listing", resource_id=out.get("listing_id"))
        return out

    @router.get("/directory/providers/{listing_id}/booking", dependencies=gated)
    async def form(listing_id: str, user=Depends(get_current_user)):
        return await bk.booking_form(db, user, listing_id)

    @router.post("/directory/providers/{listing_id}/booking-requests", status_code=201, dependencies=gated)
    async def create(listing_id: str, body: RequestIn, request: Request, user=Depends(get_current_user)):
        row = await bk.create(db, user, listing_id, body.model_dump())
        if not row.get("replayed"):   # a retry under the same operation_id was recorded the first time
            await _audit("created", user, request, row)
            if row.get("shared_horse_ids"):
                await _audit("shared", user, request, row)
        return row

    @router.get("/booking-requests/{request_id}", dependencies=gated)
    async def owner_side_read(request_id: str, user=Depends(get_current_user)):
        return await bk.get_for_owner_side(db, user, request_id)

    @router.post("/booking-requests/{request_id}/share", dependencies=gated)
    async def share(request_id: str, request: Request, user=Depends(get_current_user)):
        row = await bk.share(db, user, request_id)
        await _audit("shared", user, request, row)
        return row

    @router.get("/me/booking-requests", dependencies=gated)
    async def mine(user=Depends(get_current_user)):
        return {"items": await bk.mine(db, user)}

    @router.get("/me/booking-requests/{request_id}", dependencies=gated)
    async def get_one(request_id: str, user=Depends(get_current_user)):
        return await bk.get_mine(db, user, request_id)

    @router.post("/me/booking-requests/{request_id}/withdraw", dependencies=gated)
    async def withdraw(request_id: str, request: Request, user=Depends(get_current_user)):
        row = await bk.withdraw(db, user, request_id)
        await _audit("withdrawn", user, request, row)
        return row

    @router.get("/service-provider/booking-requests", dependencies=gated)
    async def provider_list(user=Depends(get_current_user)):
        return {"items": await bk.for_provider(db, user)}

    @router.post("/service-provider/booking-requests/{request_id}/decline", dependencies=gated)
    async def decline(request_id: str, body: DeclineIn, request: Request, user=Depends(get_current_user)):
        row = await bk.decline(db, user, request_id, reason=body.reason)
        stored = await db[bk.COLLECTION].find_one({"id": request_id}, {"_id": 0, "barn_id": 1, "listing_id": 1})
        await _audit("declined", user, request, {**row, **(stored or {})})
        return row

    async def _record_once(step: str, user, request: Request, stored: Dict[str, Any], **entry: Any) -> None:
        """Write one progress audit row at most once. The row's id is stable for the request and the step, so the
        store itself refuses a second one, from a retry or from one running now. Nothing is written before the row,
        so a write that fails or stops part way leaves nothing that keeps a later retry from writing it.
        ``stored`` is the caller's own request (``_record_progress`` reads it scoped to them)."""
        try:
            row = audit.build_entry(user=user, request=request, barn_id=stored.get("barn_id"), **entry)
            await db.audit_log.insert_one({**row, "_id": f"provider_booking_request:{stored['id']}:{step}"})
        except DuplicateKeyError:
            return   # written already
        except Exception:  # noqa: BLE001 - the accept or plan stands (fail-open, as before); a retry writes the row
            logger.exception("booking request %s: the %s audit row was not written", stored.get("id"), step)

    async def _record_progress(user, request: Request, request_id: str) -> None:
        """Audit what the caller's own request has reached, each step once: a retry that recovers an interrupted accept
        or plan writes the steps it missed, and never one twice, even when retries overlap."""
        stored = await db[bk.COLLECTION].find_one({"id": request_id, "provider_user_id": user.get("id")}, {"_id": 0})
        if not stored or not stored.get("accepted_at"):   # ever accepted, even if it closed since (a racing withdraw)
            return

        def booking(action: str) -> Dict[str, Any]:   # the step and when it happened, from the request itself
            return {"action": f"provider_booking_request.{action}", "resource_type": "provider_booking_request",
                    "resource_id": request_id, "metadata": {"listing_id": stored.get("listing_id"), "status": action,
                                                            "at": stored.get(f"{action}_at")}}
        await _record_once("accepted", user, request, stored, **booking("accepted"))
        if stored.get("status") != bk.PLANNED:
            return
        await _record_once("planned", user, request, stored, **booking("planned"))
        if stored.get("visit_id"):
            await _record_once("visit_planned", user, request, stored, action="provider.visit.planned",
                               resource_type="provider_visit", resource_id=stored["visit_id"],
                               metadata={"horse_ids": stored.get("horse_ids"), "booking_request_id": request_id})

    @router.post("/service-provider/booking-requests/{request_id}/accept", dependencies=gated)
    async def accept(request_id: str, request: Request, body: Optional[AcceptIn] = None,
                     user=Depends(get_current_user)):
        # Planning is a Premium capability, as for a visit request's accept (routes/provider_visit_requests.py).
        await require_provider_capability(db, user, pv.CAPABILITY, request=request,
                                          resource_type="provider_booking_request", resource_id=request_id)
        try:
            row, _newly = await bk.accept(db, user, request_id, timing=(body.timing if body else None))
        except HTTPException:
            await _record_progress(user, request, request_id)   # an accept that stood before its plan failed
            raise
        await _record_progress(user, request, request_id)
        return row

    @router.post("/service-provider/booking-requests/{request_id}/plan", dependencies=gated)
    async def plan(request_id: str, request: Request, body: Optional[AcceptIn] = None, user=Depends(get_current_user)):
        await require_provider_capability(db, user, pv.CAPABILITY, request=request,
                                          resource_type="provider_booking_request", resource_id=request_id)
        row, _newly = await bk.plan(db, user, request_id, timing=(body.timing if body else None))
        await _record_progress(user, request, request_id)
        return row

    return router
