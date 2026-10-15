"""Exact-record historical disclosure, independent of current payment authority.

An issuer-reviewed grant may disclose the named issued record to an adult.
It never changes its payer, its agreement, or its collection authorization.
"""
import hashlib
import json
from datetime import date
from fastapi import HTTPException
from core import billing_access, billing_responsibility as br, trainer_billing_authority as tba
from core.tenancy import barn_filter, resolve_barn_id

COLLECTION = 'financial_disclosure_grants'
IDENTITY = ('id', 'barn_id', 'owner_id', 'issuer_kind', 'trainer_program_id', 'trainer_agreement_id',
            'trainer_agreement_version', 'payer_assignment_id', 'payer_assignment_version',
            'billing_agreement_id', 'created_by_user_id', 'created_by_role', 'currency', 'total')


def identity(row):
    return hashlib.sha256(json.dumps({k: row.get(k) for k in IDENTITY}, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


async def require_issuer(db, user, row):
    await tba.current_actor(db, user)
    if tba.program_bound(row):
        await tba.require_program_owner(db, user, row.get('trainer_program_id'))
    else:
        from core.barn_grants import require_invoice_authority
        await require_invoice_authority(db, user, row)


async def grant(db, user, invoice_id, body):
    row = await db.invoices.find_one(barn_filter(user, {'id': invoice_id}), {'_id': 0})
    if not row or row.get('status') == 'draft':
        raise HTTPException(404, 'An issued invoice is required')
    await require_issuer(db, user, row)
    from core.finance_editor_commands import assert_source_record
    assert_source_record("invoices", row)
    # A former payer can be named after facility membership ended. The
    # explicit historical grant, not current membership, supplies read scope.
    recipient = await db.users.find_one({'id': body['recipient_id']}, {'_id': 0})
    if not recipient or recipient.get('minor_status') != 'adult' or recipient.get('disabled') or recipient.get('status') in {'deleted', 'disabled', 'suspended'} or recipient.get('account_status') in {'deleted', 'disabled', 'suspended'}:
        raise HTTPException(409, 'Choose an available verified adult account')
    if not body.get('confirmed') or not body.get('source_reference', '').strip() or len(body.get('reason', '').strip()) < 3:
        raise HTTPException(422, 'Review and confirm the source of this exact historical disclosure')
    if body.get('effective_through') and body['effective_through'] < date.today().isoformat():
        raise HTTPException(422, 'The disclosure end date is in the past')
    key = hashlib.sha256(f"{resolve_barn_id(user)}:{invoice_id}:{body['recipient_id']}:{body['request_id']}".encode()).hexdigest()
    content = {k: body.get(k) for k in ('recipient_id', 'source_reference', 'reason', 'effective_through')}
    fingerprint = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    existing = await db[COLLECTION].find_one({'_id': key}, {'_id': 0})
    if existing:
        if existing['payload_hash'] != fingerprint: raise HTTPException(409, 'This disclosure request has different content')
        return {'id': key, 'status': existing['status'], 'revision': existing['revision']}
    document = {**content, '_id': key, 'id': key, 'barn_id': resolve_barn_id(user), 'invoice_id': invoice_id,
                'issuer_user_id': user['id'], 'request_id': body['request_id'], 'identity_hash': identity(row), 'payload_hash': fingerprint,
                'status': 'active', 'revision': 1, 'created_at': br.now(), 'payment_authority': False}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[COLLECTION].insert_one(document)
    except DuplicateKeyError:
        return await grant(db, user, invoice_id, body)
    return {'id': key, 'status': 'active', 'revision': 1}


async def revoke(db, user, grant_id, *, revision, reason, request_id=None):
    grant_row = await db[COLLECTION].find_one(barn_filter(user, {'id': grant_id}), {'_id': 0})
    if not grant_row: raise HTTPException(404, 'Historical disclosure unavailable')
    invoice = await db.invoices.find_one(barn_filter(user, {'id': grant_row['invoice_id']}), {'_id': 0})
    if not invoice: raise HTTPException(404, 'Invoice unavailable')
    await require_issuer(db, user, invoice)
    from core.finance_editor_commands import assert_source_record, proven_update
    assert_source_record('financial_disclosure_grants', grant_row)
    result = await db[COLLECTION].update_one({'_id': grant_id, 'revision': revision, 'status': 'active'},
        proven_update({'$set': {'status': 'revoked', 'revoked_by': user['id'], 'reason_ended': reason, 'revoked_at': br.now(), 'revoke_request_id': request_id}, '$inc': {'revision': 1}}))
    if result.matched_count != 1: raise HTTPException(409, 'Disclosure changed; review its current version')
    return {'id': grant_id, 'status': 'revoked'}


async def historical_invoices(db, user):
    billing_access.require_not_minor(user)
    actor = await db.users.find_one({'id': user['id']}, {'_id': 0})
    if not actor or actor.get('minor_status') != 'adult' or actor.get('disabled') or actor.get('status') in {'deleted', 'disabled', 'suspended'} or actor.get('account_status') in {'deleted', 'disabled', 'suspended'}:
        raise HTTPException(403, 'Historical financial access unavailable')
    day = date.today().isoformat()
    grants = await db[COLLECTION].find({'recipient_id': user['id'], 'status': 'active',
        '$or': [{'effective_through': None}, {'effective_through': {'$gte': day}}]}, {'_id': 0}).to_list(length=1000)
    results, seen = [], set()
    for item in grants:
        key = (item['barn_id'], item['invoice_id'])
        if key in seen: continue
        row = await db.invoices.find_one({'id': item['invoice_id'], 'barn_id': item['barn_id']}, {'_id': 0})
        if not row or row.get('status') == 'draft' or identity(row) != item['identity_hash']: continue
        seen.add(key)
        results.append({k: row.get(k) for k in ('id', 'barn_id', 'invoice_number', 'owner_id', 'currency', 'total', 'status', 'due_date', 'items', 'issued_at', 'sent_at', 'created_at', 'issuer_kind', 'trainer_program_id') } | {'historical_read_only': True, 'payment_authority': False, 'disclosure_id': item['id']})
    return results
