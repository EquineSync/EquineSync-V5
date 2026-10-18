from datetime import date
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, Request, Response, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from core import trainer_invoice_operations as ops

class IssueIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(min_length=8, max_length=128)
    program_id: str
    agreement_id: str
    agreement_version: int = Field(gt=0, strict=True)
    service_from: date
    service_through: date
    due_date: date
    confirmed: bool

class ScheduleIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(min_length=8, max_length=128)
    program_id: str
    agreement_id: str
    agreement_version: int = Field(gt=0, strict=True)
    starts_on: date
    due_day: int = Field(ge=1, le=31, strict=True)
    enabled: bool
    expected_revision: int | None = Field(None, gt=0, strict=True)
    confirmed: bool

class PendingClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    financial_revision: int = Field(gt=0, strict=True)

class DraftIssueIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: str = Field(min_length=8, max_length=128)
    program_id: str
    expected_version: int = Field(gt=0, strict=True)
    expected_source_hash: str = Field(pattern=r'^[a-f0-9]{64}$')
    confirmed: bool = Field(strict=True)

class DraftIn(IssueIn):
    confirmed: bool = Field(strict=True)

class CheckoutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payment_rail: Literal["card", "bank_transfer"] = "card"
    expected_pending_claim: PendingClaimIn | None = None

    @field_validator('expected_pending_claim', mode='before')
    @classmethod
    def explicit_observation_cannot_be_null(cls, value):
        if value is None:
            raise ValueError('An explicit pending payment observation is required')
        return value

def build_router(*, db, get_current_user, payment_guard):
    router = APIRouter()
    @router.get('/billing/trainer-invoices')
    async def invoices(user=Depends(get_current_user)):
        return await ops.list_invoices(db, user)
    @router.post('/billing/trainer-invoices')
    async def issue(body: IssueIn, user=Depends(get_current_user)):
        return await ops.issue(db, user, body.model_dump(mode='json'))
    from core import trainer_invoice_drafts as drafts
    @router.get('/billing/trainer-invoice-drafts')
    async def retained_drafts(program_id: str, response: Response, user=Depends(get_current_user)):
        response.headers['Cache-Control'] = 'private, no-store'
        return await drafts.list_drafts(db, user, program_id)
    @router.post('/billing/trainer-invoice-drafts')
    async def save_draft(body: DraftIn, user=Depends(get_current_user)):
        return await drafts.save(db, user, body.model_dump(mode='json'))
    @router.post('/billing/trainer-invoice-drafts/{draft_id}/issue')
    async def issue_draft(draft_id: str, body: DraftIssueIn, user=Depends(get_current_user)):
        return await drafts.issue(db, user, draft_id, body.model_dump(mode='json'))
    @router.post('/billing/trainer-invoice-schedules')
    async def schedule(body: ScheduleIn, user=Depends(get_current_user)):
        return await ops.configure_schedule(db, user, body.model_dump(mode='json'))
    @router.get('/billing/trainer-invoice-schedules/{program_id}')
    async def schedules(program_id: str, user=Depends(get_current_user)):
        await ops.tba.require_action(db, user, program_id, 'manage_recurring')
        return await db.trainer_invoice_schedules.find(ops.barn_filter(user, {'program_id': program_id}), {'_id': 0}).to_list(length=500)
    from core import trainer_invoice_payments as payments
    async def payable_invoice(user, invoice_id):
        row = await db.invoices.find_one(ops.barn_filter(user, {'id': invoice_id, 'issuer_kind': 'trainer_program'}), {'_id':0})
        if not row: raise HTTPException(404, 'Invoice unavailable')
        return row
    @router.get('/billing/trainer-invoices/{invoice_id}/payment-preview')
    async def preview(invoice_id: str, user=Depends(get_current_user)):
        return await payments.preview(db,user,await payable_invoice(user,invoice_id))
    @router.post('/billing/trainer-invoices/{invoice_id}/checkout')
    async def checkout(invoice_id: str, body: CheckoutIn, request: Request, user=Depends(get_current_user)):
        return await payments.checkout(db,user,await payable_invoice(user,invoice_id),body.model_dump(mode='json', exclude_none=True),request,payment_guard=payment_guard)
    from core.finance_editor_commands import register
    register(router, db, get_current_user, "trainer_invoice")
    return router
