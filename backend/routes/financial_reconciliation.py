"""Source-reviewed external allocations and explicit read-only disclosure."""
from datetime import date
from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from core import financial_journal as journal, financial_disclosure as disclosure
from core import billing_responsibility as br, trainer_billing_authority as tba
from core.tenancy import barn_filter


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class ExternalPaymentMetadata(Strict):
    # Optional on input so old completed requests and historical evidence remain readable/replayable.
    payment_method: Optional[Literal['cash', 'check', 'external']] = None
    received_date: Optional[str] = Field(None, pattern=r'^\d{4}-\d{2}-\d{2}$')


class AdjustmentIn(ExternalPaymentMetadata):
    request_id: str = Field(min_length=8, max_length=128)
    # waiver/write_off are accepted only to be refused with their reason (FF-34-R002 not built).
    kind: Literal['external_payment', 'credit', 'external_refund', 'payment_returned', 'returned_fee', 'returned_fee_payment', 'waive_returned_fee',
                  'discount', 'reversal', 'waiver', 'write_off']
    amount_cents: int = Field(gt=0, le=journal.MAX_CENTS, strict=True)
    reason: str = Field(min_length=3, max_length=1000)
    evidence_reference: str = Field(min_length=3, max_length=500)
    related_entry_id: Optional[str] = Field(None, max_length=128)
    credit_note_id: Optional[str] = Field(None, max_length=128)
    # FF-34-R001: the token of the preview the reviewer confirmed; a changed invoice is a 409.
    # The app always sends it; it is enforced whenever present.
    preview_token: Optional[str] = Field(None, min_length=64, max_length=64)
    confirmed: bool


class ReconciliationEntry(ExternalPaymentMetadata):
    id: str = Field(min_length=1, max_length=128)
    kind: Literal['external_payment', 'credit', 'external_refund', 'payment_returned', 'returned_fee', 'returned_fee_payment', 'waive_returned_fee']
    amount_cents: int = Field(gt=0, le=journal.MAX_CENTS, strict=True)
    evidence_reference: str = Field(min_length=3, max_length=500)
    related_entry_id: Optional[str] = Field(None, max_length=128)
    credit_note_id: Optional[str] = Field(None, max_length=128)


class LegacyReconciliation(Strict):
    request_id: str = Field(min_length=8, max_length=128)
    reason: str = Field(min_length=3, max_length=1000)
    evidence_reference: str = Field(min_length=3, max_length=500)
    entries: list[ReconciliationEntry] = Field(max_length=500)
    confirmed: bool


class ProcessorRefundIn(Strict):
    request_id: str = Field(min_length=8, max_length=128)
    payment_entry_id: str = Field(min_length=1, max_length=128)
    amount_cents: int = Field(gt=0, le=journal.MAX_CENTS, strict=True)
    reason: str = Field(min_length=3, max_length=1000)
    confirmed: bool


class DisclosureIn(Strict):
    request_id: str = Field(min_length=8, max_length=128)
    recipient_id: str = Field(min_length=1, max_length=100)
    source_reference: str = Field(min_length=3, max_length=500)
    reason: str = Field(min_length=3, max_length=1000)
    effective_through: Optional[date] = None
    confirmed: bool


class DisclosureEnd(Strict):
    request_id: Optional[str] = Field(None, min_length=8, max_length=128)
    revision: int = Field(gt=0)
    reason: str = Field(min_length=3, max_length=500)
    confirmed: bool


def build_router(*, db, get_current_user, payment_guard):
    router = APIRouter()

    async def invoice_for_issuer(user, invoice_id):
        row = await db.invoices.find_one(barn_filter(user, {'id': invoice_id}), {'_id': 0})
        if not row: raise HTTPException(404, 'Invoice unavailable')
        if tba.program_bound(row): await tba.require_action(db, user, row["trainer_program_id"], "read_issuer")
        else: await disclosure.require_issuer(db, user, row)
        return row

    @router.get('/billing/my-history')
    async def history(response: Response, user=Depends(get_current_user)):
        response.headers['Cache-Control'] = 'no-store'
        return await disclosure.historical_invoices(db, user)

    @router.post('/invoices/{invoice_id}/historical-disclosure')
    async def disclose(invoice_id: str, body: DisclosureIn, user=Depends(get_current_user)):
        return await disclosure.grant(db, user, invoice_id, body.model_dump(mode='json'))

    @router.get('/invoices/{invoice_id}/historical-disclosures')
    async def disclosures(invoice_id: str, user=Depends(get_current_user)):
        await invoice_for_issuer(user, invoice_id)
        return await db[disclosure.COLLECTION].find(barn_filter(user, {'invoice_id': invoice_id}), {'_id': 0, 'payload_hash': 0, 'identity_hash': 0}).to_list(length=500)

    @router.post('/billing/historical-disclosures/{grant_id}/revoke')
    async def revoke(grant_id: str, body: DisclosureEnd, user=Depends(get_current_user)):
        if not body.confirmed: raise HTTPException(422, 'Confirm ending this historical disclosure')
        return await disclosure.revoke(db, user, grant_id, revision=body.revision, reason=body.reason, request_id=body.request_id)

    @router.get('/invoices/{invoice_id}/financial-ledger')
    async def ledger(invoice_id: str, response: Response, user=Depends(get_current_user)):
        row = await invoice_for_issuer(user, invoice_id)
        response.headers['Cache-Control'] = 'no-store'
        from core.billing_projection import enrich_invoices
        credits = await db.invoices.find(barn_filter(user, {'credit_for_invoice_id': invoice_id, 'status': 'credit', 'owner_id': row.get('owner_id')}), {'_id': 0, 'id': 1, 'total': 1, 'currency': 1}).to_list(length=500)
        return {'invoice_id': invoice_id, 'credit_notes': credits, 'has_ledger': bool(row.get('financial_ledger')), 'entries': (row.get('financial_ledger') or {}).get('entries', []),
                'projection': (await enrich_invoices(db, [row]))[0]['financial_projection']}

    @router.get('/invoices/{invoice_id}/financial-evidence')
    async def financial_evidence(invoice_id: str, response: Response, user=Depends(get_current_user)):
        from core import financial_evidence as evidence
        row = await invoice_for_issuer(user, invoice_id)
        result = await evidence.project(db, row)
        current = await invoice_for_issuer(user, invoice_id)
        # A delayed join cannot survive a changed payer/program/source.
        from core.editor_commands import version
        if version(current) != version(row):
            raise HTTPException(409, 'Invoice evidence changed. Load its current history.')
        response.headers['Cache-Control'] = 'private, no-store'
        return result

    @router.get('/invoices/{invoice_id}/financial-receipts/{request_id}')
    async def receipt(invoice_id: str, request_id: str, response: Response, user=Depends(get_current_user)):
        row = await invoice_for_issuer(user, invoice_id)
        response.headers['Cache-Control'] = 'no-store'
        return await journal.receipt(db, user, row, request_id)

    from fastapi import Request

    @router.get('/invoices/{invoice_id}/financial-adjustment-preview')
    async def adjustment_preview(invoice_id: str, response: Response, kind: str, amount_cents: int,
                                 related_entry_id: Optional[str] = None, credit_note_id: Optional[str] = None,
                                 evidence_reference: Optional[str] = None, user=Depends(get_current_user)):
        """FF-34-R001: the monetary and nonmonetary effect of one adjustment, before it is confirmed."""
        row = await invoice_for_issuer(user, invoice_id)
        response.headers['Cache-Control'] = 'no-store'
        return journal.preview(row, {'kind': kind, 'amount_cents': amount_cents, 'related_entry_id': related_entry_id,
                                     'credit_note_id': credit_note_id, 'evidence_reference': evidence_reference})

    @router.post('/invoices/{invoice_id}/financial-adjustments')
    async def adjust(invoice_id: str, body: AdjustmentIn, request: Request, user=Depends(get_current_user)):
        row = await invoice_for_issuer(user, invoice_id)
        async def authority(current):
            if not tba.program_bound(current): await disclosure.require_issuer(db, user, current)
            if tba.program_bound(current):
                action = 'record_external_payment' if body.kind == 'external_payment' else 'approve_refund' if body.kind == 'external_refund' else 'approve_adjustment'
                await tba.require_action(db, user, current['trainer_program_id'], action)
            if body.kind == 'external_payment':
                await payment_guard(user=user, request=request, invoice_doc=current, action='invoice.external_payment')
        return await journal.record(db, user, row, body.model_dump(mode='json'), authorize=authority)


    @router.post('/invoices/{invoice_id}/reconcile-legacy')
    async def reconcile_legacy(invoice_id: str, body: LegacyReconciliation, user=Depends(get_current_user)):
        row = await invoice_for_issuer(user, invoice_id)
        async def authority(current):
            if tba.program_bound(current): await tba.require_action(db, user, current['trainer_program_id'], 'approve_adjustment')
            else: await disclosure.require_issuer(db, user, current)
        return await journal.reconcile_legacy(db, user, row, body.model_dump(mode='json'), authorize=authority)


    @router.get('/invoices/{invoice_id}/legacy-processor-refund-receipt')
    async def legacy_refund_receipt(invoice_id: str, response: Response, user=Depends(get_current_user)):
        response.headers['Cache-Control'] = 'no-store'
        row = await invoice_for_issuer(user, invoice_id)
        from core import legacy_processor_refunds
        from routes.billing import stripe_client
        return await legacy_processor_refunds.reconcile(db, row, client=stripe_client)

    @router.get('/invoices/{invoice_id}/processor-refund-preview')
    async def processor_refund_preview(invoice_id: str, payment_entry_id: str, amount_cents: int, user=Depends(get_current_user)):
        from core import financial_processor_refunds as refunds
        row = await invoice_for_issuer(user, invoice_id)
        plan = refunds.quote(row, payment_entry_id, amount_cents)
        return {key: value for key, value in plan.items() if key not in {'payment_intent', 'destination_account'}}

    @router.post('/invoices/{invoice_id}/processor-ledger-refund')
    async def processor_refund(invoice_id: str, body: ProcessorRefundIn, request: Request, user=Depends(get_current_user)):
        from core import financial_processor_refunds as refunds
        from routes.billing import stripe_client
        row = await invoice_for_issuer(user, invoice_id)
        async def authority(current):
            if tba.program_bound(current): await tba.require_action(db, user, current['trainer_program_id'], 'approve_refund')
            else: await disclosure.require_issuer(db, user, current)
            await payment_guard(user=user, request=request, invoice_doc=current, action='invoice.refund')
        return await refunds.refund(db, user, row, body.model_dump(mode='json'), authorize=authority, client=stripe_client)

    from core.finance_editor_commands import register
    register(router, db, get_current_user, "reconciliation")
    return router
