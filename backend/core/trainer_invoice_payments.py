"""Dedicated trainer agreement collection; never creates lesson package credits.

Founder pricing approval 2026-10-14. Production and ACH activation are separate
kill switches; the existing signed trainer webhook dispatches distinct metadata.
"""
import os
from copy import deepcopy
from datetime import date, datetime, timezone
from uuid import UUID
from fastapi import HTTPException
from core import trainer_billing_authority as tba, invoice_financial_commands as commands, platform_service_fee as psf
from core import provider_kyc as kyc
from core import connect_webhook_ledger as events
from core.billing_projection import enrich_invoices, project_invoice
from core.financial_journal import position
from core.tenancy import barn_filter
from core.stripe_client import stripe_client, stripe_live_session_enabled
from core.trainer_program_commands import authority_lock


async def require_payer(db, user, row, *, pay=False):
    await tba.current_actor(db, user)
    if row.get('issuer_kind') != 'trainer_program' or row.get('owner_id') != user['id'] or row.get('status') == 'draft':
        raise HTTPException(404, 'Trainer invoice unavailable')
    prog = await tba.program(db, user, row.get('trainer_program_id'))
    if row.get('issuer_payee_user_id') != prog['trainer_user_id']:
        raise HTTPException(409, 'The original trainer payee needs reconciliation')
    agreement = await db[tba.AGREEMENTS].find_one(barn_filter(user, {'id': row['trainer_agreement_id'], 'program_id': prog['id']}), {'_id':0})
    issued = next((v for v in (agreement or {}).get('versions', []) if v['version'] == row['trainer_agreement_version']), None)
    if not issued or issued.get('payer_user_id') != user['id'] or issued.get('beneficiary') != row.get('beneficiary') or issued.get('accepted_source_hash') != row.get('agreement_source_hash') or issued.get('accepted_by') != user['id']:
        raise HTTPException(409, 'The issued agreement acceptance needs reconciliation')
    pricing = tba.require_pricing_acceptance(issued)
    if row.get('accepted_pricing_disclosure') != pricing:
        raise HTTPException(409, 'The issued invoice fee disclosure needs source review before payment')
    await tba.subject(db, user, user['id'], row['beneficiary']['kind'], row['beneficiary']['id'])
    if pay:
        current = tba.version_at(agreement, date.today().isoformat())
        if agreement.get('status') != 'active' or not current or current.get('payer_user_id') != user['id'] or current.get('beneficiary') != row.get('beneficiary') or current.get('accepted_source_hash') != current.get('source_hash'):
            raise HTTPException(409, 'Current billing responsibility must be reviewed before payment')
    return prog


async def current_payment_projection(db, user, row):
    """Authorize fresh raw evidence before the shared linked-credit lookup.

    Duplicate identities are a hold, even when the other row is not disclosed
    to this payer. This is a point-in-time read, not a lock on legacy credits.
    The owning invoice CAS still guards its exact ledger and payment fields.
    """
    current = await db.invoices.find_one(barn_filter(user, {'id': row['id'], 'issuer_kind': 'trainer_program'}), {'_id': 0})
    if not current:
        raise HTTPException(404, 'Invoice unavailable')
    prog = await require_payer(db, user, current, pay=True)
    identities = await db.invoices.find(barn_filter(user, {'id': current['id']}), {'_id': 0}).to_list(length=2)
    if not identities:
        raise HTTPException(404, 'Invoice unavailable')
    if len(identities) != 1:
        prog = await require_payer(db, user, current, pay=True)
        return current, prog, project_invoice(current, duplicate=True)
    current = identities[0]
    prog = await require_payer(db, user, current, pay=True)
    projection = (await enrich_invoices(db, [current]))[0]['financial_projection']
    prog = await require_payer(db, user, current, pay=True)
    return current, prog, projection


async def preview(db, user, row):
    row, prog, projection = await current_payment_projection(db, user, row)
    trainer = await tba.br.require_adult(db, user, prog['trainer_user_id'])
    hold = (kyc.checkout_block_reason(trainer) or '').replace('provider', 'trainer') or None  # in checkout's words
    return {'invoice_id': row['id'], 'financial_projection': projection, 'collection_hold': projection['collection_hold'] or hold,
        'payment_options': psf.payment_options(stripe_live_session_enabled('trainer_agreement_ach')),
        'collectable': projection['collectable'] and not hold,
        'pending_claim': pending_claim_observation(row, projection)}


def pending_claim_observation(row, projection):
    """Minimal concurrency metadata, only after the caller's payer authorization."""
    command = row.get('financial_command') or {}
    revision = row.get('financial_revision')
    if (not isinstance(command, dict) or command.get('kind') != 'checkout' or command.get('state') not in {'processing', 'provider_pending'}
            or row.get('status') not in {'open', 'overdue'}
            or row.get('settlement_status') not in {None, 'awaiting_authorization', 'processing'}
            or type(revision) is not int or revision <= 0
            or projection.get('state') != 'pending_confirmation' or projection.get('collection_hold') != commands.BUSY):
        return None
    try:
        key = str(UUID(command['id']))
    except (ValueError, TypeError, AttributeError, KeyError):
        return None
    return {'id': key, 'financial_revision': revision}


async def reject_pending_observation(db, user, row, expected):
    """A pending observation cannot become permission to start a new attempt.

    Re-read the invoice and its current authority. Every exit denies before
    acquiring any lock or effect, including when expiry wins the read race.
    This is a point-in-time observation, not a reservation of pending state.
    """
    current, prog, projection = await current_payment_projection(db, user, row)
    trainer = await tba.br.require_adult(db, user, prog['trainer_user_id'])
    hold = kyc.checkout_block_reason(trainer)
    if hold:
        raise HTTPException(409, hold.replace('provider', 'trainer'))
    if current.get('issuer_connect_account_id') and current['issuer_connect_account_id'] != trainer.get('stripe_connect_account_id'):
        raise HTTPException(409, 'The trainer payout account changed; the issuer must review this invoice')
    observed = pending_claim_observation(current, projection)
    if observed is None or observed != expected:
        raise HTTPException(409, {'code': 'payment_observation_changed',
            'message': 'The observed payment attempt changed. Refresh this bill before reviewing any further action.'})
    # Use the same authoritative projection and denial as ordinary Checkout.
    raise HTTPException(409, projection['collection_hold'])


async def checkout(db, user, row, body, request, *, payment_guard, client=None):
    client = client or stripe_client
    if not stripe_live_session_enabled('trainer_agreement_invoices'): raise HTTPException(503, 'Live trainer agreement payments require separate readiness activation')
    rail = body['payment_rail']
    if rail == psf.RAIL_BANK_TRANSFER and not stripe_live_session_enabled('trainer_agreement_ach'): raise HTTPException(409, 'Bank transfer is not available; choose card')
    if 'expected_pending_claim' in body:
        await reject_pending_observation(db, user, row, body['expected_pending_claim'])
    row, _, projection = await current_payment_projection(db, user, row)
    if not projection['collectable']: raise HTTPException(409, projection['collection_hold'] or 'This invoice has no collectable balance')
    program_id = row['trainer_program_id']
    async with authority_lock(db, user, program_id, action='payer_checkout') as program_command:
        row, prog, projection = await current_payment_projection(db, user, row)
        if row['trainer_program_id'] != program_id:
            raise HTTPException(409, 'The invoice program changed; refresh this bill before payment')
        trainer = await tba.br.require_adult(db, user, prog['trainer_user_id'])
        hold = kyc.checkout_block_reason(trainer)
        if hold: raise HTTPException(409, hold.replace('provider','trainer'))
        account = trainer.get('stripe_connect_account_id')
        if row.get('issuer_connect_account_id') and row['issuer_connect_account_id'] != account: raise HTTPException(409, 'The trainer payout account changed; the issuer must review this invoice')
        if not projection['collectable']: raise HTTPException(409, projection['collection_hold'] or 'This invoice has no collectable balance')
        beneficiary = row['beneficiary']
        guarded = {**row, {'horse': 'horse_id', 'rider': 'rider_id', 'student': 'student_profile_id'}[beneficiary['kind']]: beneficiary['id'], 'billing_agreement_id': row['trainer_agreement_id']}
        await payment_guard(user=user, request=request, invoice_doc=guarded, action='invoice.checkout')
        charge = psf.charge_for_rail(projection['quote'], rail)
        # Before Stripe is called, a record that can't be saved releases its own hold (the lead on #1670, 7799748398).
        claim = await commands.claim(db, row, actor_id=user['id'], kind='checkout', release_on_failure=True, details={'payer_id':user['id'],
            'program_command_id': program_command, 'trainer_program_id': prog['id'], 'agreement_id':row['trainer_agreement_id'], 'agreement_version':row['trainer_agreement_version'],
            'destination_account_id':account,'amount_cents':charge['amount_cents'],'proceeds_cents':projection['remaining_service_amount_cents']})
        base = (os.environ.get('APP_BASE_URL') or 'http://localhost:3000').rstrip('/')
        metadata = {'trainer_agreement_invoice_id':row['id'],'trainer_program_id':prog['id'],'trainer_user_id':prog['trainer_user_id'],'financial_command_id':claim['id']}
        params = {'mode':'payment','payment_method_types':psf.STRIPE_PAYMENT_METHOD_TYPES[rail],
            'line_items':[{'price_data':{'currency':'usd','product_data':{'name':f"{prog['name']} — agreement invoice"},'unit_amount':charge['amount_cents']},'quantity':1}],
            'payment_intent_data':{'application_fee_amount':charge['application_fee_cents'],'transfer_data':{'destination':account},'metadata':metadata},
            'metadata':metadata,'success_url':base+'/my-bills?payment=checking','cancel_url':base+'/my-bills'}
        if rail == psf.RAIL_BANK_TRANSFER:
            params.update(custom_text={'submit':{'message':psf.ach_authorisation_text('This payment')}},payment_method_options=dict(psf.BANK_TRANSFER_PAYMENT_METHOD_OPTIONS))
        result = client(os.environ.get('STRIPE_API_KEY')).v1.checkout.sessions.create(params=params, options={'idempotency_key':'trainer-agreement-checkout:'+claim['id']})
        result = result if isinstance(result,dict) else result.to_dict()
        if not result.get('id') or not result.get('url'): raise RuntimeError('Checkout outcome unknown; retain its financial claim')
        changed = await db.invoices.update_one({'id':row['id'],'barn_id':row['barn_id'],'financial_command.id':claim['id']},{'$set':{
            'stripe_checkout_session_id':result['id'],'stripe_destination_account_id':account,'amount_charged_cents':charge['amount_cents'],
            'platform_service_fee_cents':charge['application_fee_cents'],'payment_rail':rail,'settlement_status':'awaiting_authorization',
            'pricing_version':psf.PRICING_VERSION,'trainer_pricing_decision':'2026-10-14'}})
        if changed.matched_count != 1: raise RuntimeError('Checkout write outcome unknown')
        await commands.finish(db,row,claim,state='provider_pending',session_id=result['id'],release=False)
        return {'url':result['url'],'invoice_id':row['id'],'amount_cents':charge['amount_cents'],'payment_status':'pending'}


async def apply_event(db, event):
    obj=(event.get('data') or {}).get('object') or {};meta=obj.get('metadata') or {};invoice_id=meta.get('trainer_agreement_invoice_id')
    row=await db.invoices.find_one({'id':invoice_id,'issuer_kind':'trainer_program'},{'_id':0})
    if not row: return events.STATUS_FAILED,'trainer_invoice_missing',invoice_id
    command = row.get('financial_command') or {}
    exact_pending = command.get('kind') == 'checkout' and meta.get('financial_command_id') == command.get('id') and row.get('stripe_checkout_session_id') == obj.get('id')
    # A receipt failure can follow expiry's session clear. Recover only the exact
    # expired attempt and claim; the matcher also requires expired/unpaid status.
    expired_retry = event.get('type') == 'checkout.session.expired' and meta.get('financial_command_id') == command.get('id')
    if meta.get('trainer_program_id')!=row.get('trainer_program_id') or meta.get('trainer_user_id')!=row.get('issuer_payee_user_id') or not (commands.webhook_matches(row,obj,expired=expired_retry) or exact_pending):
        return events.STATUS_FAILED,'trainer_invoice_binding_mismatch',invoice_id
    if obj.get('amount_total') != row.get('amount_charged_cents') or str(obj.get('currency','')).lower()!='usd':
        return events.STATUS_FAILED,'trainer_invoice_amount_mismatch',invoice_id
    kind=event.get('type');stamp=datetime.now(timezone.utc).isoformat();values={};state=None
    if kind=='checkout.session.completed' and obj.get('payment_status')=='unpaid': values={'settlement_status':'processing','stripe_payment_intent_id':obj.get('payment_intent')}
    elif kind in {'checkout.session.completed','checkout.session.async_payment_succeeded'} and obj.get('payment_status')=='paid':
        if row.get('status')=='paid': await commands.finish_webhook(db,row,obj,state='settled');return events.STATUS_OK,'trainer_invoice_already_paid',invoice_id
        claim=await db[commands.COLLECTION].find_one({'_id':(row.get('financial_command') or {}).get('id')})
        amount=(claim or {}).get('details',{}).get('proceeds_cents')
        if amount!=position(row)['remaining_service_cents'] or not obj.get('payment_intent'):return events.STATUS_FAILED,'trainer_invoice_allocation_mismatch',invoice_id
        ledger=deepcopy(row['financial_ledger']);ledger['entries'].append({'id':'processor:'+obj['id'],'kind':'processor_payment','currency':'USD',
            'amount_cents':amount,'charged_cents':row['amount_charged_cents'],'destination_account':row['stripe_destination_account_id'],
            'evidence_reference':obj['payment_intent'],'recorded_at':stamp,'payment_basis':'verified_processor_terminal_event'})
        position({**row,'financial_ledger':ledger})
        values={'financial_ledger':ledger,'status':'paid','settlement_status':'settled','paid_at':stamp,'stripe_payment_intent_id':obj['payment_intent']};state='settled'
    elif kind=='checkout.session.async_payment_failed':
        if row.get('status') not in {'open','overdue'}:return events.STATUS_FAILED,'trainer_invoice_return_state_mismatch',invoice_id
        ledger=deepcopy(row['financial_ledger']);fee_id='returned-fee:'+obj['id']
        if not any(e['id']==fee_id for e in ledger['entries']):ledger['entries'].append({'id':fee_id,'kind':'returned_fee','currency':'USD','amount_cents':psf.RETURNED_PAYMENT_FEE_CENTS,'evidence_reference':obj['id'],'recorded_at':stamp,'payment_basis':'verified_processor_terminal_event'})
        ledger['terminal_attempts']=[*(ledger.get('terminal_attempts') or []),{'session_id':obj['id'],'state':'returned','verified_at':stamp}]
        values={'financial_ledger':ledger,'settlement_status':'returned','returned_payment_fee_due_cents':position({**row,'financial_ledger':ledger})['returned_fee_due_cents']};state='returned'
    elif kind=='checkout.session.expired' and obj.get('status')=='expired' and obj.get('payment_status')=='unpaid':
        values={'stripe_checkout_session_id':None,'last_expired_checkout_session_id':obj['id'],'payment_attempt_status':'expired','settlement_status':None};state='expired'
    else:return events.STATUS_IGNORED,'trainer_invoice_event_ignored',invoice_id
    changed=await db.invoices.update_one(commands.webhook_scope(row),{'$set':values})
    if changed.matched_count!=1:return events.STATUS_FAILED,'trainer_invoice_changed',invoice_id
    if state and command:
        await commands.finish(db,row,command,state=state,session_id=obj['id'])
        claim = await db[commands.COLLECTION].find_one({'_id':command['id']})
        program_command_id = (claim or {}).get('details',{}).get('program_command_id')
        if program_command_id: await db[tba.PROGRAMS].update_one({'id':row['trainer_program_id'],'barn_id':row['barn_id'],'authority_command.id':program_command_id},{'$set':{'authority_command':None}})
    return events.STATUS_OK,'trainer_invoice_'+(state or 'processing'),invoice_id


async def handle_event(db,event):
    if await events.claim(db,'trainer_agreement_billing_events',event)==events.CLAIM_DUPLICATE:return {'ok':True,'duplicate':True}
    try: outcome,summary,resource=await apply_event(db,event)
    except Exception as error:
        await events.finalize(db,'trainer_agreement_billing_events',event,events.STATUS_FAILED,summary='trainer_invoice_handler_exception',error_class=type(error).__name__)
        raise HTTPException(500,'Payment confirmation needs a verified event retry') from None
    await events.finalize(db,'trainer_agreement_billing_events',event,outcome,summary=summary,resource_id=resource)
    return {'ok':True}
