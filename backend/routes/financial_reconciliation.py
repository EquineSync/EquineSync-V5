"""Source-reviewed external allocations and explicit read-only disclosure."""
import logging
from copy import deepcopy
from datetime import date
from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from core import financial_journal as journal, financial_disclosure as disclosure
from core import billing_responsibility as br, trainer_billing_authority as tba
from core.tenancy import barn_filter

logger = logging.getLogger(__name__)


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


class RefundApprovalCloseIn(Strict):
    note: Optional[str] = Field(None, max_length=500)


class OverpaymentIn(Strict):
    request_id: str = Field(min_length=8, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    amount_received_cents: int = Field(gt=0, le=journal.MAX_CENTS, strict=True)
    payment_method: Literal['cash', 'check', 'external']
    received_date: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    reason: str = Field(min_length=3, max_length=1000)
    evidence_reference: str = Field(min_length=3, max_length=500)
    confirmed: bool


class ApplyBarnCreditIn(Strict):
    request_id: str = Field(min_length=8, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    amount_cents: int = Field(gt=0, le=journal.MAX_CENTS, strict=True)
    reason: str = Field(min_length=3, max_length=1000)
    confirmed: bool


class BarnCreditTransferIn(Strict):
    request_id: str = Field(min_length=8, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    recipient_user_id: str = Field(min_length=1, max_length=128)
    amount_cents: int = Field(gt=0, le=journal.MAX_CENTS, strict=True)
    reason: str = Field(min_length=3, max_length=1000)
    confirmed: bool


class BarnCreditRefundIn(Strict):
    request_id: str = Field(min_length=8, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    surplus_entry_id: str = Field(min_length=1, max_length=128)
    amount_cents: int = Field(gt=0, le=journal.MAX_CENTS, strict=True)
    refund_date: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    reason: str = Field(min_length=3, max_length=1000)
    evidence_reference: str = Field(min_length=3, max_length=500)
    confirmed: bool


class SurplusReturnedIn(Strict):
    request_id: str = Field(min_length=8, max_length=128, pattern=r'^[A-Za-z0-9_-]+$')
    payment_entry_id: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=3, max_length=1000)
    evidence_reference: str = Field(min_length=3, max_length=500)
    confirmed: bool


class BarnCreditTransferAnswer(Strict):
    confirmed: bool


class DisputeLineIn(Strict):
    index: int = Field(ge=0, le=500, strict=True)
    amount_cents: int = Field(gt=0, le=journal.MAX_CENTS, strict=True)


class DisputeOpenIn(Strict):
    """FF-34-R005 C2: the payer disputes named lines of their invoice."""
    kind: Literal['invoice_dispute', 'unauthorized_payment_report']
    lines: list[DisputeLineIn] = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=3, max_length=1000)
    evidence_references: list[str] = Field(default_factory=list, max_length=10)


class DisputeEvidenceIn(Strict):
    reference: str = Field(min_length=1, max_length=500)


class DisputeResponseIn(Strict):
    message: str = Field(min_length=3, max_length=2000)


class DisputeCloseIn(Strict):
    outcome: Literal['no_change', 'adjusted']
    adjustment_entry_id: Optional[str] = Field(None, max_length=128)
    note: str = Field(min_length=3, max_length=2000)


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


    # ---------------- barn credit (FF-34-R004, FINANCE_FEATURES=barn_credit) ----------------
    def _remaining(row):
        try:
            return journal.position({**row, 'financial_ledger': journal.initialize(row)})['remaining_service_cents']
        except ValueError as error:
            raise HTTPException(409, str(error)) from None

    def _barn_issuer_authority(user, request, *, payment: bool):
        async def authority(current):
            if tba.program_bound(current):
                raise HTTPException(409, "Barn credit is held with a barn; a trainer's invoice is not covered")
            await disclosure.require_issuer(db, user, current)
            if payment:
                await payment_guard(user=user, request=request, invoice_doc=current, action='invoice.external_payment')
        return authority

    @router.post('/invoices/{invoice_id}/overpayment')
    async def record_overpayment(invoice_id: str, body: OverpaymentIn, request: Request, user=Depends(get_current_user)):
        from core import barn_credit_ledger as credit
        credit.require_enabled()
        if not body.confirmed:
            raise HTTPException(422, 'Confirm the amount received and its exact supporting record')
        row = await invoice_for_issuer(user, invoice_id)
        authority = _barn_issuer_authority(user, request, payment=True)
        await authority(row)

        async def record(entry):
            return await journal.record(db, user, await invoice_for_issuer(user, invoice_id), entry, authorize=authority)
        result = await credit.record_overpayment(db, user, row, body.model_dump(mode='json'), remaining_cents=_remaining,
                                                 record=record, current=lambda: invoice_for_issuer(user, invoice_id))
        from core import audit
        await audit.record(action='invoice.overpayment_to_credit', user=user, request=request, resource_type='invoice',
                           resource_id=row['id'], metadata={'credit_entry_id': result['credit']['id'],
                                                            'credit_cents': result['credit']['amount_cents']}, _db=db)
        return result

    @router.post('/invoices/{invoice_id}/apply-barn-credit')
    async def apply_barn_credit(invoice_id: str, body: ApplyBarnCreditIn, request: Request, user=Depends(get_current_user)):
        from core import barn_credit_ledger as credit
        credit.require_enabled()
        if not body.confirmed:
            raise HTTPException(422, 'Confirm the credit to apply')
        row = await invoice_for_issuer(user, invoice_id)
        authority = _barn_issuer_authority(user, request, payment=False)
        await authority(row)

        async def record(entry, guard):
            async def authorize(current):
                await authority(current)
                await guard(current)
            return await journal.record(db, user, await invoice_for_issuer(user, invoice_id), entry, authorize=authorize)
        return await credit.apply_credit(db, user, row, body.model_dump(mode='json'), remaining_cents=_remaining,
                                         record=record, current=lambda: invoice_for_issuer(user, invoice_id))

    @router.get('/invoices/{invoice_id}/barn-credit')
    async def invoice_payer_barn_credit(invoice_id: str, response: Response, user=Depends(get_current_user)):
        """The issuer's view of this invoice's payer's credit with the barn."""
        from core import barn_credit_ledger as credit
        credit.require_enabled()
        row = await invoice_for_issuer(user, invoice_id)
        if tba.program_bound(row):
            raise HTTPException(404, 'Not found')  # barn credit is the barn's; a program's trainer does not read it
        await disclosure.require_issuer(db, user, row)
        response.headers['Cache-Control'] = 'no-store'
        payer = row.get('owner_id')
        wallet = (await credit.wallets(db, barn_id=row['barn_id'], payer_user_id=payer)) if payer else []
        body = {'payer_user_id': payer, 'balance_cents': (wallet[0]['balance_cents'] if wallet else 0),
                'entries': await credit.entries(db, barn_id=row['barn_id'], payer_user_id=payer, issuer=True) if payer else []}
        if payer:
            body.update(await _guard_answers(user, row))
        return body

    # FF-34-R004 PR 2 (the lead on #1670, 7903775290): recording an overpayment and proposing a transfer each add the
    # payment guard to the invoice authority this read checks. The guard looks at the invoice's students, not at who
    # asks, so the read runs each route's own guard and says whether it would let this invoice through; the panel then
    # shows those controls only where it would. The routes keep their own guard.
    # FF-34-R004 PR 3: refunding credit, deciding a refund approval, recording that a surplus payment came back and
    # releasing its hold all add payment_guard(action='invoice.refund') (_credit_refund_authority), so one answer.
    GUARDED_CONTROLS = (('can_record_overpayment', 'invoice.external_payment'),
                        ('can_propose_transfer', 'barn_credit.transfer'),
                        ('can_refund', 'invoice.refund'))

    async def _guard_answers(user, row):
        answers = {}
        for field, action in GUARDED_CONTROLS:
            try:
                # A copy: on an allowed answer the guard writes its scope reference and state token onto the
                # document it is given, and a read neither returns nor saves them. record_denial=False: a read
                # refuses nothing, so it audits no denial.
                await payment_guard(user=user, request=None, invoice_doc=deepcopy(row), action=action,
                                    record_denial=False)
                answers[field] = True
            except HTTPException as refused:
                if refused.status_code == 403:
                    answers[field] = False
                # any other refusal is not an answer: the field is left out, and the panel shows neither control
            except Exception:   # nor is a failure to reach an answer at all
                logger.warning("barn credit read: payment guard gave no answer for %s on invoice %s", action, row.get('id'),
                               exc_info=True)
        return answers

    @router.get('/billing/my-barn-credit')
    async def my_barn_credit(response: Response, user=Depends(get_current_user)):
        """The payer's own credit with the barn they are working in, and with any other barn that holds
        some: credit stays with the barn it was paid to after a horse is sold or moved, so a payer who has
        left that barn still sees it. Whatever horses they own now."""
        from core import barn_credit_ledger as credit
        from core import billing_access
        from core.tenancy import find_barn_doc
        credit.require_enabled()
        billing_access.require_not_minor(user)
        barn = user.get('barn_id') or 'primary'  # the active barn (core.auth applies the switcher's choice)
        held = await credit.wallets_for_payer(db, user['id'])
        here = next((w for w in held if w['barn_id'] == barn), None)
        others = []
        for wallet in held:
            if wallet['barn_id'] != barn and wallet['balance_cents']:
                doc = await find_barn_doc(db, wallet['barn_id'], {'_id': 0, 'name': 1}) or {}
                others.append({'barn_id': wallet['barn_id'], 'barn_name': doc.get('name'),
                               'balance_cents': wallet['balance_cents'],
                               'entries': await credit.entries(db, barn_id=wallet['barn_id'], payer_user_id=user['id'])})
        response.headers['Cache-Control'] = 'no-store'
        return {'barn_id': barn, 'balance_cents': here['balance_cents'] if here else 0,
                'entries': await credit.entries(db, barn_id=barn, payer_user_id=user['id']), 'other_barns': others}

    def _credit_refund_authority(user, request):
        async def authority(current):
            if tba.program_bound(current):
                raise HTTPException(409, "Barn credit is held with a barn; a trainer's invoice is not covered")
            await disclosure.require_issuer(db, user, current)
            await payment_guard(user=user, request=request, invoice_doc=current, action='invoice.refund')
        return authority

    @router.post('/invoices/{invoice_id}/barn-credit-refunds')
    async def refund_barn_credit(invoice_id: str, body: BarnCreditRefundIn, request: Request, user=Depends(get_current_user)):
        """The barn paid some of this invoice's surplus back by the payment's own method (FF-34-R004)."""
        from core import audit, barn_credit_ledger as credit
        credit.require_enabled()
        if not body.confirmed:
            raise HTTPException(422, 'Confirm the refund amount and its exact supporting record')
        row = await invoice_for_issuer(user, invoice_id)
        await _credit_refund_authority(user, request)(row)
        result = await credit.refund_credit(db, user, row, body.model_dump(mode='json'))
        if not result.pop('created'):
            return result  # a replay: audited when it was first made
        kept = result['state'] == 'awaiting_second_approval'
        await audit.record(action='barn_credit.refund_approval_requested' if kept else 'barn_credit.refunded', user=user,
                           request=request, resource_type='invoice', resource_id=row['id'],
                           metadata={'amount_cents': body.amount_cents, 'surplus_entry_id': body.surplus_entry_id}, _db=db)
        return result

    @router.get('/invoices/{invoice_id}/barn-credit-refund-approvals')
    async def barn_credit_refund_approvals(invoice_id: str, response: Response, user=Depends(get_current_user)):
        from core import barn_credit_ledger as credit
        credit.require_enabled()
        row = await invoice_for_issuer(user, invoice_id)
        if tba.program_bound(row):
            raise HTTPException(404, 'Not found')
        await disclosure.require_issuer(db, user, row)
        response.headers['Cache-Control'] = 'no-store'
        return await credit.credit_refund_approvals(db, row['id'])

    @router.post('/invoices/{invoice_id}/barn-credit-refund-approvals/{approval_id}/{decision}')
    async def decide_barn_credit_refund(invoice_id: str, approval_id: str, decision: Literal['approve', 'close'],
                                        request: Request, user=Depends(get_current_user)):
        """Another person with the barn's billing authority approves it; the requester withdraws or another
        person declines it."""
        from core import audit, barn_credit_ledger as credit
        credit.require_enabled()
        row = await invoice_for_issuer(user, invoice_id)
        await _credit_refund_authority(user, request)(row)
        if decision == 'approve':
            result = await credit.approve_credit_refund(db, user, row, approval_id)
            action, state = 'barn_credit.refund_approved', 'approved'
        else:
            result = await credit.close_credit_refund(db, user, row, approval_id)
            action, state = 'barn_credit.refund_approval_closed', result['state']
        await audit.record(action=action, user=user, request=request, resource_type='invoice', resource_id=row['id'],
                           metadata={'approval_id': approval_id, 'state': state}, _db=db)
        return result

    @router.post('/invoices/{invoice_id}/barn-credit-surplus-returned')
    async def barn_credit_surplus_returned(invoice_id: str, body: SurplusReturnedIn, request: Request,
                                           user=Depends(get_current_user)):
        """A payment whose excess became credit came back: take the credit back, then record the return
        (FF-34-R004 B2)."""
        from core import audit, barn_credit_ledger as credit
        credit.require_enabled()
        if not body.confirmed:
            raise HTTPException(422, 'Confirm the returned payment and its exact supporting record')
        row = await invoice_for_issuer(user, invoice_id)
        authority = _credit_refund_authority(user, request)
        await authority(row)

        async def record_on(target_id, entry):
            return await journal.record(db, user, await invoice_for_issuer(user, target_id), entry, authorize=authority)
        result = await credit.claw_back(db, user, row, body.model_dump(mode='json'), record_on=record_on,
                                        current_of=lambda target_id: invoice_for_issuer(user, target_id))
        if not result.pop('changed'):
            return result  # a replay: audited when it was done
        await audit.record(action='barn_credit.surplus_returned', user=user, request=request, resource_type='invoice',
                           resource_id=row['id'], metadata={'payment_entry_id': body.payment_entry_id,
                                                            'credit_entry_id': result['credit']['id']}, _db=db)
        return result

    @router.post('/invoices/{invoice_id}/barn-credit-surplus-returned/release')
    async def release_barn_credit_hold(invoice_id: str, body: SurplusReturnedIn, request: Request,
                                       user=Depends(get_current_user)):
        """A return that stopped for good left this payment's credit held: release it, with a reason and a
        record, so the payer may use it again (FF-34-R004 B2 switch-on item, lead 2 Nov)."""
        from core import audit, barn_credit_ledger as credit
        credit.require_enabled()
        if not body.confirmed:
            raise HTTPException(422, 'Confirm that the payment was not returned, or that its return cannot be finished')
        row = await invoice_for_issuer(user, invoice_id)
        await _credit_refund_authority(user, request)(row)
        result = await credit.release_hold(db, user, row, body.model_dump(mode='json'))
        if not result.pop('changed'):
            return result  # a replay: audited when it was done
        await audit.record(action='barn_credit.hold_released', user=user, request=request, resource_type='invoice',
                           resource_id=row['id'], metadata={'payment_entry_id': body.payment_entry_id,
                                                            'credit_entry_id': result['credit']['id'],
                                                            'reopened_invoice_ids': result['reopened_invoice_ids'],
                                                            'reason': body.reason, 'evidence_reference': body.evidence_reference}, _db=db)
        return result

    @router.post('/invoices/{invoice_id}/barn-credit-transfers')
    async def propose_barn_credit_transfer(invoice_id: str, body: BarnCreditTransferIn, request: Request,
                                           user=Depends(get_current_user)):
        """The barn asks this invoice's payer to move some of their credit to another person (FF-34-R004)."""
        from core import audit, barn_credit_ledger as credit
        credit.require_enabled()
        if not body.confirmed:
            raise HTTPException(422, 'Confirm the person and amount to propose')
        row = await invoice_for_issuer(user, invoice_id)
        await _barn_issuer_authority(user, request, payment=False)(row)
        await payment_guard(user=user, request=request, invoice_doc=row, action='barn_credit.transfer')  # lead, #947 review
        result, created = await credit.propose_transfer(db, user, row, body.model_dump(mode='json'))
        if not created:
            return result
        await audit.record(action='barn_credit.transfer_proposed', user=user, request=request, resource_type='invoice',
                           resource_id=row['id'], metadata={'transfer_id': result['id'], 'amount_cents': result['amount_cents']}, _db=db)
        return result

    @router.get('/billing/barn-credit-transfers')
    async def my_barn_credit_transfers(response: Response, user=Depends(get_current_user)):
        """Transfers of the payer's own credit waiting for the payer's answer."""
        from core import barn_credit_ledger as credit, billing_access
        credit.require_enabled()
        billing_access.require_not_minor(user)
        response.headers['Cache-Control'] = 'no-store'
        return {'transfers': await credit.pending_transfers(db, user['id'])}

    @router.post('/billing/barn-credit-transfers/{transfer_id}/{answer}')
    async def answer_barn_credit_transfer(transfer_id: str, answer: Literal['accept', 'decline'], body: BarnCreditTransferAnswer,
                                          request: Request, user=Depends(get_current_user)):
        """Only the payer answers; accepting is their consent and moves the credit."""
        from core import audit, barn_credit_ledger as credit
        credit.require_enabled()
        if not body.confirmed:
            raise HTTPException(422, 'Confirm your answer')
        result, changed = await credit.decide_transfer(db, user, transfer_id, accept=answer == 'accept')
        if not changed:
            return result  # the same answer again: audited when it was first given
        await audit.record(action=f'barn_credit.transfer_{result["status"]}', user=user, request=request,
                           resource_type='barn_credit_transfer', resource_id=result['id'],
                           metadata={'amount_cents': result['amount_cents']}, _db=db)
        return result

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
        authority = refund_authority(user, request)
        payload = body.model_dump(mode='json')
        from core import refund_approval
        if refund_approval.enabled() and not tba.program_bound(row):
            plan = refunds.quote(row, body.payment_entry_id, body.amount_cents)
            if refund_approval.needs_second(row, plan):  # FF-34-R002: kept for a second approver
                await authority(row)
                if not body.confirmed:
                    raise HTTPException(422, 'Review and confirm the exact refund preview')
                kept, created = await refund_approval.request(db, user, row, payload, plan)
                if created:
                    from core import audit
                    await audit.record(action='invoice.refund_approval_requested', user=user, request=request, resource_type='invoice',
                                       resource_id=row['id'], metadata={'approval_id': kept['id'],
                                                                        'service_refund_cents': kept['service_refund_cents']}, _db=db)
                return {'id': row['id'], 'state': 'awaiting_second_approval', 'approval': kept}
        return await refunds.refund(db, user, row, payload, authorize=authority, client=stripe_client)

    def refund_authority(user, request):
        async def authority(current):
            if tba.program_bound(current): await tba.require_action(db, user, current['trainer_program_id'], 'approve_refund')
            else: await disclosure.require_issuer(db, user, current)
            await payment_guard(user=user, request=request, invoice_doc=current, action='invoice.refund')
        return authority

    # ---------------- refund approval (FF-34-R002, FINANCE_FEATURES=refund_approval) ----------------
    @router.get('/invoices/{invoice_id}/refund-approvals')
    async def refund_approvals(invoice_id: str, response: Response, user=Depends(get_current_user)):
        from core import refund_approval
        if not refund_approval.enabled():
            raise HTTPException(404, 'Not found')
        row = await invoice_for_issuer(user, invoice_id)
        await disclosure.require_issuer(db, user, row)
        response.headers['Cache-Control'] = 'no-store'
        return await refund_approval.for_invoice(db, row['id'])

    @router.post('/invoices/{invoice_id}/refund-approvals/{approval_id}/approve')
    async def approve_refund(invoice_id: str, approval_id: str, request: Request, user=Depends(get_current_user)):
        from core import financial_processor_refunds as refunds, refund_approval
        from routes.billing import stripe_client
        if not refund_approval.enabled():
            raise HTTPException(404, 'Not found')
        row = await invoice_for_issuer(user, invoice_id)
        if tba.program_bound(row):
            raise HTTPException(404, 'Refund approval not found')
        authority = refund_authority(user, request)
        await authority(row)

        async def execute(body, approval):
            current = await invoice_for_issuer(user, invoice_id)  # the invoice as it is now, re-quoted inside
            return await refunds.refund(db, user, current, body, authorize=authority, client=stripe_client, approval=approval)
        result = await refund_approval.approve(db, user, row, approval_id, execute=execute)
        from core import audit
        await audit.record(action='invoice.refund_approved', user=user, request=request, resource_type='invoice', resource_id=row['id'],
                           metadata={'approval_id': approval_id, 'requested_by': result['approval']['requested_by']}, _db=db)
        return result

    @router.post('/invoices/{invoice_id}/refund-approvals/{approval_id}/reconcile')
    async def reconcile_refund_approval(invoice_id: str, approval_id: str, request: Request, user=Depends(get_current_user)):
        from core import refund_approval
        from routes.billing import stripe_client
        if not refund_approval.enabled():
            raise HTTPException(404, 'Not found')
        row = await invoice_for_issuer(user, invoice_id)
        if tba.program_bound(row):
            raise HTTPException(404, 'Refund approval not found')
        await disclosure.require_issuer(db, user, row)
        result = await refund_approval.reconcile(db, row, approval_id, client=stripe_client)
        from core import audit
        await audit.record(action='invoice.refund_approval_reconciled', user=user, request=request, resource_type='invoice',
                           resource_id=row['id'], metadata={'approval_id': approval_id, 'state': result['state']}, _db=db)
        return result

    @router.post('/invoices/{invoice_id}/refund-approvals/{approval_id}/close')
    async def close_refund_approval(invoice_id: str, approval_id: str, body: RefundApprovalCloseIn, request: Request,
                                    user=Depends(get_current_user)):
        from core import refund_approval
        if not refund_approval.enabled():
            raise HTTPException(404, 'Not found')
        row = await invoice_for_issuer(user, invoice_id)
        if tba.program_bound(row):
            raise HTTPException(404, 'Refund approval not found')
        await disclosure.require_issuer(db, user, row)
        result = await refund_approval.close(db, user, row, approval_id, body.note)
        from core import audit
        await audit.record(action=f"invoice.refund_approval_{result['state']}", user=user, request=request, resource_type='invoice',
                           resource_id=row['id'], metadata={'approval_id': approval_id}, _db=db)
        return result

    # ---------------- invoice disputes (FF-34-R005 C2, FINANCE_FEATURES=invoice_disputes) ----------------
    from core import invoice_disputes as disputes

    async def payer_invoice(user, invoice_id):
        """The payer's own invoice, read exactly as their bill reads it: a trainer program's invoice
        through its payer check (agreement and acceptance), any other through the personal-bill rule."""
        disputes.require_enabled()
        row = await db.invoices.find_one(barn_filter(user, {'id': invoice_id, 'owner_id': user.get('id')}), {'_id': 0})
        if not row:
            raise HTTPException(404, 'Invoice unavailable')
        if tba.program_bound(row):
            from core.trainer_invoice_payments import require_payer
            await require_payer(db, user, row)
            return row
        caps = await br.capabilities(db, user)
        if not caps.get('my_bills') or not await br.can_read_personal(db, user, row):
            raise HTTPException(404, 'Invoice unavailable')
        return row

    async def issuer_acting(user, invoice_id):
        """The issuer acting on a dispute: the same authority that records an adjustment."""
        disputes.require_enabled()
        row = await invoice_for_issuer(user, invoice_id)
        if tba.program_bound(row): await tba.require_action(db, user, row['trainer_program_id'], 'approve_adjustment')
        else: await disclosure.require_issuer(db, user, row)
        return row

    @router.post('/billing/my-invoices/{invoice_id}/disputes')
    async def open_dispute(invoice_id: str, body: DisputeOpenIn, request: Request, user=Depends(get_current_user)):
        invoice = await payer_invoice(user, invoice_id)
        result = await disputes.open_case(db, user, invoice, body.model_dump(mode='json'))
        from core import audit
        await audit.record(action='invoice.dispute_opened', user=user, request=request, resource_type='invoice',
                           resource_id=invoice_id, metadata={'case_id': result['id'], 'kind': result['kind']}, _db=db)
        return result

    @router.get('/billing/my-invoices/{invoice_id}/disputes')
    async def my_disputes(invoice_id: str, response: Response, user=Depends(get_current_user)):
        await payer_invoice(user, invoice_id)
        response.headers['Cache-Control'] = 'no-store'
        return await disputes.cases_for_invoice(db, invoice_id, payer_user_id=user['id'])

    async def payer_case_now(user, case_id):
        """A case-id action by its payer, who must still read the invoice as their bill."""
        case = await disputes.payer_case(db, user, case_id)
        await payer_invoice(user, case['barn_invoice_id'])
        return case

    @router.post('/billing/invoice-disputes/{case_id}/evidence')
    async def dispute_evidence(case_id: str, body: DisputeEvidenceIn, request: Request, user=Depends(get_current_user)):
        disputes.require_enabled()
        case = await payer_case_now(user, case_id)
        result = await disputes.add_evidence(db, user, case_id, body.reference)
        from core import audit
        await audit.record(action='invoice.dispute_evidence', user=user, request=request, resource_type='invoice',
                           resource_id=case['barn_invoice_id'], metadata={'case_id': case_id}, _db=db)
        return result

    @router.post('/billing/invoice-disputes/{case_id}/withdraw')
    async def withdraw_dispute(case_id: str, request: Request, user=Depends(get_current_user)):
        disputes.require_enabled()
        await payer_case_now(user, case_id)
        result = await disputes.withdraw(db, user, case_id)
        from core import audit
        await audit.record(action='invoice.dispute_withdrawn', user=user, request=request, resource_type='invoice',
                           resource_id=result['barn_invoice_id'], metadata={'case_id': case_id}, _db=db)
        return result

    @router.get('/invoices/{invoice_id}/disputes')
    async def invoice_disputes(invoice_id: str, response: Response, user=Depends(get_current_user)):
        disputes.require_enabled()
        await invoice_for_issuer(user, invoice_id)
        response.headers['Cache-Control'] = 'no-store'
        return await disputes.cases_for_invoice(db, invoice_id)

    @router.post('/invoices/{invoice_id}/disputes/{case_id}/respond')
    async def respond_dispute(invoice_id: str, case_id: str, body: DisputeResponseIn, user=Depends(get_current_user)):
        invoice = await issuer_acting(user, invoice_id)
        result = await disputes.respond(db, user, invoice, case_id, body.message)
        from core import audit
        await audit.record(action='invoice.dispute_responded', user=user, resource_type='invoice',
                           resource_id=invoice_id, metadata={'case_id': case_id}, _db=db)
        return result

    @router.post('/invoices/{invoice_id}/disputes/{case_id}/close')
    async def close_dispute(invoice_id: str, case_id: str, body: DisputeCloseIn, request: Request, user=Depends(get_current_user)):
        invoice = await issuer_acting(user, invoice_id)
        result = await disputes.close(db, user, invoice, case_id, body.model_dump(mode='json'))
        from core import audit
        await audit.record(action='invoice.dispute_closed', user=user, request=request, resource_type='invoice',
                           resource_id=invoice_id, metadata={'case_id': case_id, 'outcome': body.outcome}, _db=db)
        return result

    # Unauthorized-payment reports also get a platform review (lead, 1 Nov): a platform admin may close one.
    PLATFORM_CLOSERS = ('super_admin', 'platform_admin', 'billing_admin')

    def require_platform_closer(user):
        disputes.require_enabled()
        from core import privileged_session
        from core.permissions import has_platform_role
        if not has_platform_role(user, *PLATFORM_CLOSERS):
            raise HTTPException(403, 'A platform billing role is required')
        from core.logging_config import mark_platform_gated
        mark_platform_gated()  # role passed: this request's unnamed audit rows, refusals too, go to the platform
        privileged_session.enforce(user)  # P01-D (D-03): an MFA-proven platform session
        privileged_session.touch_activity(user)

    @router.get("/platform/invoice-dispute-reviews")
    async def dispute_reviews(response: Response, user=Depends(get_current_user)):
        require_platform_closer(user)
        response.headers['Cache-Control'] = 'no-store'
        return await disputes.platform_reviews(db)

    @router.get("/platform/invoice-dispute-reviews/{case_id}")
    async def dispute_review_case(case_id: str, response: Response, request: Request, user=Depends(get_current_user)):
        """What the reviewer decides on: the payer's claim, its lines and evidence, the issuer's responses."""
        require_platform_closer(user)
        case = await disputes._current(db, case_id)
        if case.get('kind') != 'unauthorized_payment_report':
            raise HTTPException(404, 'Review not found')
        from core import audit
        await audit.record(action='invoice.dispute_review_read', user=user, request=request, resource_type='invoice',
                           resource_id=case.get('barn_invoice_id'), metadata={'case_id': case_id, 'barn_id': case.get('barn_id')}, _db=db)
        response.headers['Cache-Control'] = 'no-store'
        return disputes.view(case)

    @router.post("/platform/invoice-dispute-reviews/{case_id}/close")
    async def platform_close_dispute(case_id: str, body: DisputeCloseIn, request: Request, user=Depends(get_current_user)):
        from core import privileged_session
        from core.permissions import has_platform_role
        if not has_platform_role(user, *PLATFORM_CLOSERS):
            raise HTTPException(403, 'A platform billing role is required')
        from core.logging_config import mark_platform_gated
        mark_platform_gated()  # role passed: this request's unnamed audit rows, refusals too, go to the platform
        privileged_session.enforce_step_up(user)  # P01-D (D-03 (4)): a financial decision, step-up first
        require_platform_closer(user)
        case = await disputes._current(db, case_id)
        invoice = await db.invoices.find_one({'id': case.get('barn_invoice_id'), 'barn_id': case.get('barn_id')}, {'_id': 0})
        if not invoice:
            raise HTTPException(404, 'Invoice unavailable')
        result = await disputes.close(db, user, invoice, case_id, body.model_dump(mode='json'), by='platform')
        from core import audit
        await audit.record(action='invoice.dispute_closed_by_platform', user=user, request=request, resource_type='invoice',
                           resource_id=invoice['id'], metadata={'case_id': case_id, 'outcome': body.outcome}, _db=db)
        return result

    from core.finance_editor_commands import register
    register(router, db, get_current_user, "reconciliation")
    return router
