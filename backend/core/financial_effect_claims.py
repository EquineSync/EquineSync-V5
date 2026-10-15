"""Serialize provider/package money effects on their authoritative document."""
import hashlib
from datetime import datetime, timezone
from uuid import uuid4
from fastapi import HTTPException

FIELDS = ('status', 'total', 'currency', 'owner_id', 'purchased_by_user_id', 'provider_user_id', 'trainer_user_id',
          'stripe_payment_intent_id', 'stripe_checkout_session_id', 'stripe_destination_account_id',
          'payee_id', 'payee_kind', 'payee_connect_account_id', 'lesson_credit_events', 'amount_charged_cents', 'amount_cents', 'lesson_credits_remaining', 'refunded_credits',
          'refunded_amount_cents', 'refunds', 'settlement_status', 'financial_effect')


async def claim(collection, row, *, user, kind, request_id=None):
    from core.finance_editor_commands import assert_source_record
    assert_source_record('provider_invoices' if row.get('provider_user_id') else 'trainer_package_purchases', row)
    if row.get('financial_effect'):
        raise HTTPException(409, 'A financial action needs confirmation. Check its saved receipt before another action.')
    request_id = request_id or str(uuid4())
    key = hashlib.sha256(f"{row['id']}:{user['id']}:{kind}:{request_id}".encode()).hexdigest()
    event = {'id': key, 'request_id': request_id, 'actor_id': user['id'], 'kind': kind, 'state': 'pending', 'started_at': datetime.now(timezone.utc).isoformat()}
    scope = {'id': row['id'], **{k: row[k] if k in row else {'$exists': False} for k in FIELDS}}
    result = await collection.update_one(scope, {'$set': {'financial_effect': event}})
    if result.matched_count != 1: raise HTTPException(409, 'The financial source changed. Review the current record.')
    return event


async def complete(collection, row, effect, values, *, provider_id=None):
    proof = {**effect, 'state': 'completed', 'completed_at': datetime.now(timezone.utc).isoformat()}
    if provider_id: proof['provider_id'] = provider_id
    changed = await collection.update_one({'id': row['id'], 'financial_effect.id': effect['id']},
        {'$set': {**values, 'financial_effect': None}, '$push': {'financial_effects': proof}})
    if changed.matched_count != 1:
        raise HTTPException(409, 'The financial result is unresolved. Keep this action held for review.')
    return proof
