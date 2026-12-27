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
  POST /disputes/{id}/outcome/accept              payer accepts (closes it unless a correction is due)
  POST /disputes/{id}/outcome/appeal              payer appeals: back under review
  POST /disputes/{id}/outcome/reopen              either party: an accepted outcome that became impossible
  POST /disputes/{id}/correction                  provider records the refund / void / credit / rework done
  POST /disputes/{id}/correction/confirm          payer confirms a correction that cannot be checked
  POST /disputes/{id}/correction/reject           payer says it was not done: back to the provider
  POST /disputes/{id}/withdraw                    payer, while open

Service complaints (FF-46-R010), settled by remedies instead of an outcome:
  POST /disputes/{id}/remedies                           provider offers rework, an apology or a correction
  POST /disputes/{id}/remedies/{remedy_id}/decision      client accepts or declines each one
  POST /disputes/{id}/remedies/{remedy_id}/fulfil        provider links the new visit or the refund
  POST /disputes/{id}/remedies/{remedy_id}/confirm       client confirms a credit, or says it was not given
  POST /disputes/{id}/close                              client closes once nothing accepted is still owed
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from core import audit
from core import dispute_cases as dc


class OpenIn(BaseModel):
    kind: str = Field(..., max_length=40)
    invoice_id: Optional[str] = Field(None, min_length=1, max_length=120)
    visit_id: Optional[str] = Field(None, min_length=1, max_length=120)   # a service complaint about a visit
    horse_id: Optional[str] = Field(None, max_length=120)
    summary: str = Field(..., min_length=1, max_length=2000)
    lines: List[Dict[str, Any]] = Field(default_factory=list, max_length=100)
    links: List[Dict[str, Any]] = Field(default_factory=list, max_length=dc.MAX_LINKS)
    draft: bool = False
    operation_id: Optional[str] = Field(None, max_length=120)


class QuestionIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=1000)


class AnswerIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


class ResponseIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    request_id: Optional[str] = Field(None, min_length=1, max_length=120)   # a repeat of the same send adds nothing


class CorrectionIn(BaseModel):
    note: Optional[str] = Field(None, max_length=2000)
    links: List[Dict[str, Any]] = Field(default_factory=list, max_length=dc.MAX_LINKS)


class EvidenceIn(BaseModel):
    note: Optional[str] = Field(None, max_length=2000)
    links: List[Dict[str, Any]] = Field(default_factory=list, max_length=dc.MAX_LINKS)
    request_id: Optional[str] = Field(None, min_length=1, max_length=120)   # a repeat of the same send adds nothing


class AcceptIn(BaseModel):
    proposal_at: Optional[str] = Field(None, min_length=1, max_length=64)   # the proposal read: its ``at``


class ConfirmIn(BaseModel):
    correction_at: Optional[str] = Field(None, min_length=1, max_length=64)   # the correction read: its ``recorded_at``


class OutcomeIn(BaseModel):
    resolution: str = Field(..., max_length=20)
    obligation_treatment: str = Field(..., max_length=20)
    summary: str = Field(..., min_length=1, max_length=2000)
    links: List[Dict[str, Any]] = Field(default_factory=list, max_length=dc.MAX_LINKS)
    amount: Optional[Any] = None    # refund or credit: the accepted amount; checked in core


class RemedyIn(BaseModel):
    kind: str = Field(..., max_length=30)
    detail: str = Field(..., min_length=1, max_length=2000)
    method: Optional[str] = Field(None, max_length=20)
    amount: Optional[Any] = None
    request_id: Optional[str] = Field(None, min_length=1, max_length=120)   # a repeat of the same offer adds nothing


class RemedyDecisionIn(BaseModel):
    decision: str = Field(..., max_length=20)
    reason: Optional[str] = Field(None, max_length=1000)
    fulfilled_at: Optional[str] = Field(None, min_length=1, max_length=64)   # release: the record read (null: none)


class RemedyFulfilIn(BaseModel):
    note: Optional[str] = Field(None, max_length=2000)
    links: List[Dict[str, Any]] = Field(default_factory=list, max_length=dc.MAX_LINKS)
    request_id: Optional[str] = Field(None, min_length=1, max_length=120)   # a repeat of the same record adds nothing


class RemedyConfirmIn(BaseModel):
    confirmed: bool
    reason: Optional[str] = Field(None, max_length=1000)
    fulfilled_at: Optional[str] = Field(None, min_length=1, max_length=64)   # the record read: its ``fulfilled_at``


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

    async def _audit_once(step: str, user, request: Request, row: Dict[str, Any]) -> Dict[str, Any]:
        # A repeat of a request that already landed writes no second row, as a replayed open writes none.
        return row if row.pop("_replayed", False) else await _audit(step, user, request, row)

    @router.post("", status_code=201, dependencies=gated)
    async def open_case(body: OpenIn, request: Request, user=Depends(get_current_user)):
        row = await dc.open_case(db, user, body.model_dump())
        created = row.pop("_created", True)
        return await _audit("opened", user, request, row) if created else row     # a replay writes no second row

    @router.get("", dependencies=gated)
    async def mine(limit: int = Query(100, ge=1, le=200), before: Optional[str] = Query(None, max_length=40),
                   user=Depends(get_current_user)):
        return {"items": await dc.mine(db, user, limit=limit, before=before), "kinds": list(dc.KINDS)}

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
    async def request_information(case_id: str, body: QuestionIn, request: Request, user=Depends(get_current_user)):
        return await _audit("information_requested", user, request,
                            await dc.request_information(db, user, case_id, body.text))

    @router.post("/{case_id}/information", dependencies=gated)
    async def information(case_id: str, body: AnswerIn, request: Request, user=Depends(get_current_user)):
        return await _audit("information_provided", user, request,
                            await dc.provide_information(db, user, case_id, body.text))

    @router.post("/{case_id}/evidence", dependencies=gated)
    async def evidence(case_id: str, body: EvidenceIn, request: Request, user=Depends(get_current_user)):
        return await _audit_once("evidence", user, request,
                                 await dc.add_evidence(db, user, case_id, body.note, body.links, body.request_id))

    @router.post("/{case_id}/response", dependencies=gated)
    async def response(case_id: str, body: ResponseIn, request: Request, user=Depends(get_current_user)):
        return await _audit_once("response", user, request,
                                 await dc.respond(db, user, case_id, body.text, body.request_id))

    @router.post("/{case_id}/outcome", dependencies=gated)
    async def outcome(case_id: str, body: OutcomeIn, request: Request, user=Depends(get_current_user)):
        return await _audit("outcome_proposed", user, request,
                            await dc.propose_outcome(db, user, case_id, body.model_dump()))

    @router.post("/{case_id}/outcome/accept", dependencies=gated)
    async def accept(case_id: str, request: Request, body: Optional[AcceptIn] = None,
                     user=Depends(get_current_user)):
        # No body, or no name in it, accepts whatever proposal is pending, as before; the screen always names it.
        return await _audit("outcome_accepted", user, request,
                            await dc.accept_outcome(db, user, case_id, body.proposal_at if body else None))

    @router.post("/{case_id}/outcome/appeal", dependencies=gated)
    async def appeal(case_id: str, body: AnswerIn, request: Request, user=Depends(get_current_user)):
        return await _audit("appealed", user, request, await dc.appeal_outcome(db, user, case_id, body.text))

    @router.post("/{case_id}/correction", dependencies=gated)
    async def correction(case_id: str, body: CorrectionIn, request: Request, user=Depends(get_current_user)):
        return await _audit("correction_recorded", user, request,
                            await dc.record_correction(db, user, case_id, links=body.links, note=body.note))

    @router.post("/{case_id}/outcome/reopen", dependencies=gated)
    async def reopen(case_id: str, body: AnswerIn, request: Request, user=Depends(get_current_user)):
        return await _audit("outcome_reopened", user, request, await dc.reopen_outcome(db, user, case_id, body.text))

    @router.post("/{case_id}/correction/reject", dependencies=gated)
    async def reject(case_id: str, body: AnswerIn, request: Request, user=Depends(get_current_user)):
        return await _audit("correction_disputed", user, request,
                            await dc.reject_correction(db, user, case_id, body.text))

    @router.post("/{case_id}/correction/confirm", dependencies=gated)
    async def confirm(case_id: str, request: Request, body: Optional[ConfirmIn] = None,
                      user=Depends(get_current_user)):
        return await _audit("correction_confirmed", user, request,
                            await dc.confirm_correction(db, user, case_id, body.correction_at if body else None))

    @router.post("/{case_id}/remedies", dependencies=gated)
    async def offer_remedy(case_id: str, body: RemedyIn, request: Request, user=Depends(get_current_user)):
        row = await dc.offer_remedy(db, user, case_id, body.model_dump())
        return await _audit_once("remedy_offered", user, request, row)

    @router.post("/{case_id}/remedies/{remedy_id}/decision", dependencies=gated)
    async def decide_remedy(case_id: str, remedy_id: str, body: RemedyDecisionIn, request: Request,
                            user=Depends(get_current_user)):
        named = {"fulfilled_at": body.fulfilled_at} if "fulfilled_at" in body.model_fields_set else {}
        row = await dc.decide_remedy(db, user, case_id, remedy_id, decision=body.decision, reason=body.reason, **named)
        return await _audit("remedy_decided", user, request, row)

    @router.post("/{case_id}/remedies/{remedy_id}/fulfil", dependencies=gated)
    async def fulfil_remedy(case_id: str, remedy_id: str, body: RemedyFulfilIn, request: Request,
                            user=Depends(get_current_user)):
        row = await dc.fulfil_remedy(db, user, case_id, remedy_id, links=body.links, note=body.note,
                                     request_id=body.request_id)
        return await _audit_once("remedy_fulfilled", user, request, row)

    @router.post("/{case_id}/remedies/{remedy_id}/confirm", dependencies=gated)
    async def confirm_remedy(case_id: str, remedy_id: str, body: RemedyConfirmIn, request: Request,
                             user=Depends(get_current_user)):
        row = await dc.confirm_remedy(db, user, case_id, remedy_id, confirmed=body.confirmed, reason=body.reason,
                                      fulfilled_at=body.fulfilled_at)
        return await _audit("remedy_confirmed", user, request, row)

    @router.post("/{case_id}/close", dependencies=gated)
    async def close(case_id: str, request: Request, user=Depends(get_current_user)):
        return await _audit("closed", user, request, await dc.close_complaint(db, user, case_id))

    @router.post("/{case_id}/withdraw", dependencies=gated)
    async def withdraw(case_id: str, request: Request, user=Depends(get_current_user)):
        return await _audit("withdrawn", user, request, await dc.withdraw(db, user, case_id))

    return router
