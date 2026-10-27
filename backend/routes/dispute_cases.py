"""routes/dispute_cases.py — dispute cases on provider invoices (FF-27-R008;
founder adoption 27 Oct 2026 of BPF-FD-016, BPF-WF-009, BPF-SM-008). See
core/dispute_cases.py.

All routes 404 unless ``PROVIDER_FEATURES`` names ``disputes``.

  POST /disputes                                  the invoice's payer opens a case (or saves a draft)
  GET  /disputes                                  cases I opened or answer
  GET  /disputes/{id}
  POST /disputes/{id}/submit                      payer: a draft becomes submitted
  POST /disputes/{id}/acknowledge                 provider: received
  POST /disputes/{id}/review                      provider: under review
  POST /disputes/{id}/request-information         provider: awaiting information
  POST /disputes/{id}/information                 payer answers
  POST /disputes/{id}/evidence                    either party, while open
  POST /disputes/{id}/response                    provider's response
  POST /disputes/{id}/outcome                     provider proposes an outcome
  POST /disputes/{id}/outcome/accept              payer accepts: resolved / partially resolved
  POST /disputes/{id}/outcome/appeal              payer appeals: back under review
  POST /disputes/{id}/withdraw                    payer, while open
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from core import audit
from core import dispute_cases as dc


class OpenIn(BaseModel):
    kind: str = Field(..., max_length=40)
    invoice_id: str = Field(..., min_length=1, max_length=120)
    summary: str = Field(..., min_length=1, max_length=2000)
    lines: List[Dict[str, Any]] = Field(default_factory=list, max_length=100)
    links: List[Dict[str, Any]] = Field(default_factory=list, max_length=dc.MAX_LINKS)
    draft: bool = False


class TextIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)


class EvidenceIn(BaseModel):
    note: Optional[str] = Field(None, max_length=2000)
    links: List[Dict[str, Any]] = Field(default_factory=list, max_length=dc.MAX_LINKS)


class OutcomeIn(BaseModel):
    resolution: str = Field(..., max_length=20)
    obligation_treatment: str = Field(..., max_length=20)
    summary: str = Field(..., min_length=1, max_length=2000)
    links: List[Dict[str, Any]] = Field(default_factory=list, max_length=dc.MAX_LINKS)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(prefix="/disputes", tags=["disputes"])

    def _enabled() -> None:
        if not dc.enabled():
            raise HTTPException(404, "Not found")

    gated = [Depends(_enabled)]

    async def _audit(step: str, user, request: Request, row: Dict[str, Any]) -> Dict[str, Any]:
        await audit.record(action=f"dispute_case.{step}", user=user, request=request, barn_id=row.get("barn_id"),
                           resource_type="dispute_case", resource_id=row["id"],
                           metadata={"kind": row.get("kind"), "status": row.get("status"),
                                     "invoice_id": row.get("invoice_id")})
        return row

    @router.post("", status_code=201, dependencies=gated)
    async def open_case(body: OpenIn, request: Request, user=Depends(get_current_user)):
        return await _audit("opened", user, request, await dc.open_case(db, user, body.model_dump()))

    @router.get("", dependencies=gated)
    async def mine(user=Depends(get_current_user)):
        return {"items": await dc.mine(db, user), "kinds": list(dc.KINDS)}

    @router.get("/{case_id}", dependencies=gated)
    async def one(case_id: str, user=Depends(get_current_user)):
        return await dc.get(db, user, case_id)

    @router.post("/{case_id}/submit", dependencies=gated)
    async def submit(case_id: str, request: Request, user=Depends(get_current_user)):
        return await _audit("submitted", user, request, await dc.submit(db, user, case_id))

    @router.post("/{case_id}/acknowledge", dependencies=gated)
    async def acknowledge(case_id: str, request: Request, user=Depends(get_current_user)):
        return await _audit("received", user, request, await dc.acknowledge(db, user, case_id))

    @router.post("/{case_id}/review", dependencies=gated)
    async def review(case_id: str, request: Request, user=Depends(get_current_user)):
        return await _audit("review", user, request, await dc.start_review(db, user, case_id))

    @router.post("/{case_id}/request-information", dependencies=gated)
    async def request_information(case_id: str, body: TextIn, request: Request, user=Depends(get_current_user)):
        return await _audit("information_requested", user, request,
                            await dc.request_information(db, user, case_id, body.text))

    @router.post("/{case_id}/information", dependencies=gated)
    async def information(case_id: str, body: TextIn, request: Request, user=Depends(get_current_user)):
        return await _audit("information_provided", user, request,
                            await dc.provide_information(db, user, case_id, body.text))

    @router.post("/{case_id}/evidence", dependencies=gated)
    async def evidence(case_id: str, body: EvidenceIn, request: Request, user=Depends(get_current_user)):
        return await _audit("evidence", user, request, await dc.add_evidence(db, user, case_id, body.note, body.links))

    @router.post("/{case_id}/response", dependencies=gated)
    async def response(case_id: str, body: TextIn, request: Request, user=Depends(get_current_user)):
        return await _audit("response", user, request, await dc.respond(db, user, case_id, body.text))

    @router.post("/{case_id}/outcome", dependencies=gated)
    async def outcome(case_id: str, body: OutcomeIn, request: Request, user=Depends(get_current_user)):
        return await _audit("outcome_proposed", user, request,
                            await dc.propose_outcome(db, user, case_id, body.model_dump()))

    @router.post("/{case_id}/outcome/accept", dependencies=gated)
    async def accept(case_id: str, request: Request, user=Depends(get_current_user)):
        return await _audit("closed", user, request, await dc.accept_outcome(db, user, case_id))

    @router.post("/{case_id}/outcome/appeal", dependencies=gated)
    async def appeal(case_id: str, body: TextIn, request: Request, user=Depends(get_current_user)):
        return await _audit("appealed", user, request, await dc.appeal_outcome(db, user, case_id, body.text))

    @router.post("/{case_id}/withdraw", dependencies=gated)
    async def withdraw(case_id: str, request: Request, user=Depends(get_current_user)):
        return await _audit("withdrawn", user, request, await dc.withdraw(db, user, case_id))

    return router
