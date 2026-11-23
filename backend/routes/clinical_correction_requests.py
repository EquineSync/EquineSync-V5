"""routes/clinical_correction_requests.py: the owner side's requests for a clinical correction (FF-06-R008-B).

Behind ``HLC_FEATURES=clinical_corrections``: every route here is 404 while it's off. The rules are in
core/clinical_correction_requests.py. A barn entry's request is accepted through R008-A's own correction or marking
(routes/care.py, with ``request_id``), so the barn's correction form, its checks and its history are the same either way.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from core import clinical_correction_requests as ccr

PRIVATE = {"Cache-Control": "no-store, private"}


# Every field is read as sent and checked by core/clinical_correction_requests.py after its switch, so with the switch
# off a malformed body is a 404 like any other.
class AskIn(BaseModel):
    collection: Any = None
    record_id: Any = None
    kind: Any = None
    changes: Any = None
    state: Any = None
    result_version: Any = None
    reason: Any = None
    attachment_ids: Any = None
    operation_id: Any = None


class DeclineIn(BaseModel):
    explanation: Any = None


class AnswerIn(BaseModel):
    version: Optional[Any] = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter()

    @router.post("/horses/{horse_id}/clinical-correction-requests")
    async def ask_for_a_correction(horse_id: str, body: AskIn, user=Depends(get_current_user)):
        request, created = await ccr.ask(db, user, horse_id, body.model_dump(), now=_now())
        return JSONResponse({"request": request}, status_code=201 if created else 200, headers=PRIVATE)

    @router.get("/horses/{horse_id}/clinical-correction-requests")
    async def horse_correction_requests(horse_id: str, user=Depends(get_current_user)):
        return JSONResponse(await ccr.for_horse(db, user, horse_id), headers=PRIVATE)

    @router.get("/clinical-correction-requests")
    async def barn_correction_requests(user=Depends(get_current_user)):
        return JSONResponse({"requests": await ccr.for_staff(db, user)}, headers=PRIVATE)

    @router.get("/me/clinical-correction-requests")
    async def my_correction_requests(user=Depends(get_current_user)):
        return JSONResponse({"requests": await ccr.mine(db, user)}, headers=PRIVATE)

    @router.post("/clinical-correction-requests/{request_id}/decline")
    async def decline_correction_request(request_id: str, body: Optional[DeclineIn] = None,
                                         user=Depends(get_current_user)):
        saved = await ccr.decline(db, user, request_id, (body or DeclineIn()).explanation, now=_now())
        return JSONResponse({"request": saved}, headers=PRIVATE)

    @router.post("/clinical-correction-requests/{request_id}/answer")
    async def answer_correction_request(request_id: str, body: Optional[AnswerIn] = None,
                                        user=Depends(get_current_user)):
        saved = await ccr.answer(db, user, request_id, (body or AnswerIn()).version, now=_now())
        return JSONResponse({"request": saved}, headers=PRIVATE)

    @router.post("/clinical-correction-requests/{request_id}/withdraw")
    async def withdraw_correction_request(request_id: str, user=Depends(get_current_user)):
        return JSONResponse({"request": await ccr.withdraw(db, user, request_id, now=_now())}, headers=PRIVATE)

    @router.get("/clinical-correction-requests/{request_id}/evidence/{attachment_id}")
    async def correction_request_evidence(request_id: str, attachment_id: str, request: Request,
                                          user=Depends(get_current_user)):
        return await ccr.evidence(db, user, request_id, attachment_id, request=request)

    return router
