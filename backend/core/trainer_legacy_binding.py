"""Explicit trainer legacy association; no repricing, payee inference or payment.

The historical record is compared as complete BSON at the final write. Missing
payer, beneficiary, service period or payee evidence remains a review hold.
"""
import hashlib
import json
from copy import deepcopy
from fastapi import HTTPException
from core import trainer_billing_authority as tba, trainer_invoice_operations as invoices
from core.tenancy import barn_filter
from core.trainer_program_commands import authority_lock
from core.billing_projection import cents


def source_hash(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


async def original(db, user, invoice_id):
    await tba.require_trainer(db, user)
    row = await db.invoices.find_one(barn_filter(user, {'id': invoice_id, 'created_by_user_id': user['id']}))
    if not row: raise HTTPException(404, 'Legacy invoice unavailable')
    # Creator attribution is only a review-inventory hint. It does not establish
    # financial read or payee authority; require explicit original payee evidence.
    if row.get('issuer_payee_user_id') != user['id']:
        raise HTTPException(409, 'The original record needs explicit trainer payee evidence before it can be reviewed or bound')
    if row.get('created_by_role') != 'trainer' or row.get('issuer_kind') not in {None, 'trainer', 'trainer_program'}:
        raise HTTPException(409, 'This record has a different issuer basis; it cannot be relabeled as a trainer invoice')
    return row


async def review(db, user, invoice_id):
    row = await original(db, user, invoice_id)
    keys = ('id','invoice_number','created_at','status','owner_id','beneficiary','horse_id','rider_id','student_profile_id',
            'service_from','service_through','total','currency','items','issuer_payee_user_id','issuer_kind',
            'trainer_program_id','trainer_agreement_id','trainer_agreement_version')
    return {'invoice': {k:row.get(k) for k in keys}, 'source_hash': source_hash(row),
            'payee_account_recorded': bool(row.get('issuer_connect_account_id')),
            'already_bound': bool(row.get('legacy_program_binding')), 'money_movement': False}


def beneficiary(row):
    explicit = row.get('beneficiary')
    candidates = [explicit] if isinstance(explicit,dict) and set(explicit)=={'kind','id'} else []
    candidates += [{'kind':kind,'id':row[field]} for kind,field in [('horse','horse_id'),('rider','rider_id'),('student','student_profile_id')] if row.get(field)]
    if not candidates or any(item!=candidates[0] for item in candidates):
        raise HTTPException(409, 'The original beneficiary is missing or conflicting; review its source before binding')
    return candidates[0]


async def bind(db, user, invoice_id, body):
    if body.get('confirmed') is not True: raise HTTPException(422, 'Confirm the original invoice and exact accepted terms')
    request_fingerprint=source_hash(body)
    row = await original(db,user,invoice_id)
    previous = row.get('legacy_program_binding')
    if previous:
        if previous.get('request_id') == body['request_id'] and previous.get('reviewed_by') == user['id'] and previous.get('request_fingerprint')==request_fingerprint:
            return {'id':invoice_id,'status':'bound','state':'completed'}
        raise HTTPException(409, 'This invoice already has a reviewed program binding')
    if any(row.get(key) is not None for key in tba.BINDING_FIELDS) or row.get('issuer_kind')=='trainer_program':
        raise HTTPException(409, 'Existing or partial program bindings require their own source review')
    if source_hash(row)!=body['original_source_hash']:raise HTTPException(409, 'The original invoice changed; review its current values')
    if row.get('financial_command') or row.get('settlement_status') in {'processing','awaiting_authorization'} or row.get('payment_pending'):
        raise HTTPException(409, 'A payment outcome is pending; confirm it before associating this invoice')
    if row.get('status') not in {'open','overdue','paid','refunded','partially_refunded'}:
        raise HTTPException(409, 'Only an issued invoice with a known financial status can be associated')
    async with authority_lock(db,user,body['program_id'],action='legacy_bind',request_id=body['request_id']):
        program = await tba.require_program_owner(db,user,body['program_id'])
        # The selected historic period must already be present on the source;
        # an entered date is not evidence that an old invoice covered it.
        if row.get('service_from')!=body['service_from'] or row.get('service_through')!=body['service_through']:
            raise HTTPException(409, 'The selected period does not match the original recorded service dates')
        selected = {'trainer_program_id':program['id'],'trainer_agreement_id':body['agreement_id'],
                    'trainer_agreement_version':body['agreement_version'],'owner_id':row.get('owner_id'),'beneficiary':beneficiary(row)}
        resolved = await tba.resolve_binding(db,user,selected,action='issue_invoice',service_from=body['service_from'],service_through=body['service_through'])
        version = resolved['version'];invoices.period(version,body['service_from'],body['service_through'])
        try: original_cents=cents(row.get('total'))
        except ValueError: raise HTTPException(409,'The original invoice amount needs source reconciliation') from None
        if str(row.get('currency') or '').upper()!=version['currency'] or original_cents!=version['price_cents']:
            raise HTTPException(409, 'Original amount and currency must exactly match the accepted whole-period terms')
        trainer = await tba.require_trainer(db,user)
        account = row.get('issuer_connect_account_id')
        if not account or account!=trainer.get('stripe_connect_account_id') or row['issuer_payee_user_id']!=program['trainer_user_id']:
            raise HTTPException(409, 'The original trainer payee/account is missing or differs; no payout account was inferred')
        binding = {'request_id':body['request_id'],'reviewed_by':user['id'],'reviewed_at':tba.now(),
                   'request_fingerprint':request_fingerprint,
                   'source_reference':body['source_reference'],'reason':body['reason'],
                   'original_source_hash':body['original_source_hash'],'original':deepcopy(row),
                   'program_id':program['id'],'agreement_id':body['agreement_id'],'agreement_version':body['agreement_version']}
        values = {**selected,'issuer_kind':'trainer_program','issuer_id':program['id'],
                  'agreement_source_hash':version['accepted_source_hash'],'agreement_source_reference':version['source_reference'],
                  'accepted_pricing_disclosure':deepcopy(version['pricing_disclosure']),
                  'legacy_program_binding':binding}
        from core.finance_editor_commands import proven_update
        changed = await db.invoices.update_one({'$and':[{'id':invoice_id,'barn_id':row['barn_id']},
            {'$expr':{'$eq':['$$ROOT',{'$literal':row}]}}]},proven_update({'$set':values,'$inc':{'financial_revision':1}}))
        if changed.matched_count!=1:raise HTTPException(409,'The invoice changed while saving; review the retained association before continuing')
        # Neither totals/status/ledger nor existing payee evidence is rewritten.
        return {'id':invoice_id,'status':'bound','state':'completed'}
