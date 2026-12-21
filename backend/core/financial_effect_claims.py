"""Serialize provider/package money effects on their authoritative document."""
import hashlib
from datetime import datetime, timezone
from uuid import uuid4
from fastapi import HTTPException

FIELDS = ('status', 'total', 'currency', 'owner_id', 'purchased_by_user_id', 'provider_user_id', 'trainer_user_id',
          'stripe_payment_intent_id', 'stripe_checkout_session_id', 'stripe_destination_account_id',
          'payee_id', 'payee_kind', 'payee_connect_account_id', 'lesson_credit_events', 'amount_charged_cents', 'amount_cents', 'lesson_credits_remaining', 'refunded_credits',
          'refunded_amount_cents', 'refunds', 'settlement_status', 'financial_effect',
          # Trainer-package expiry (FF-14-R006): a claim fails if these change after the read.
          'forfeited_credits', 'refund_due_credits', 'refund_due')


async def claim(collection, row, *, user, kind, request_id=None, release_on_failure=False):
    """Hold the document for this money effect.

    ``release_on_failure`` (a provider checkout only, before Stripe is called; the lead on #1670, 7799748398): when
    the hold's write fails, or lands with its answer lost, this attempt's own hold is released and the payer is told
    the payment didn't start (``core/payment_not_recorded``). Every other effect keeps today's behaviour.
    """
    from core.finance_editor_commands import assert_source_record
    assert_source_record('provider_invoices' if row.get('provider_user_id') else 'trainer_package_purchases', row)
    if row.get('financial_effect'):
        raise HTTPException(409, 'A financial action needs confirmation. Check its saved receipt before another action.')
    request_id = request_id or str(uuid4())
    key = hashlib.sha256(f"{row['id']}:{user['id']}:{kind}:{request_id}".encode()).hexdigest()
    event = {'id': key, 'request_id': request_id, 'actor_id': user['id'], 'kind': kind, 'state': 'pending', 'started_at': datetime.now(timezone.utc).isoformat()}
    scope = {'id': row['id'], **{k: row[k] if k in row else {'$exists': False} for k in FIELDS}}
    try:
        result = await collection.update_one(scope, {'$set': {'financial_effect': event}})
    except Exception as exc:
        if not release_on_failure:
            raise
        from core import payment_not_recorded

        async def release_hold():
            await collection.update_one({'id': row['id'], 'financial_effect.id': key},
                                        {'$set': {'financial_effect': None}})
        raise await payment_not_recorded.released([release_hold], bill_id=row['id'], attempt_id=key, error=exc) from exc
    if result.matched_count != 1: raise HTTPException(409, 'The financial source changed. Review the current record.')
    return event


async def complete(collection, row, effect, values, *, provider_id=None):
    proof = {**effect, 'state': 'completed', 'completed_at': datetime.now(timezone.utc).isoformat()}
    if provider_id: proof['provider_id'] = provider_id
    scope = {'id': row['id'], 'financial_effect.id': effect['id']}
    if 'observations' in effect:
        # Observed effects must archive exactly the phase facts last saved.
        # Existing callers without observations retain their original contract.
        scope['financial_effect'] = effect
    changed = await collection.update_one(scope,
        {'$set': {**values, 'financial_effect': None}, '$push': {'financial_effects': proof}})
    if ('observations' in effect and getattr(changed, 'acknowledged', None) is False) or changed.matched_count != 1:
        raise HTTPException(409, 'The financial result is unresolved. Keep this action held for review.')
    return proof


async def observe(collection, row, effect, *, phase, observation):
    """Append an immutable phase fact to this exact held effect, never release it.

    A lost acknowledgement is unresolved even if the write landed. Callers must
    stop before another external effect; a missing read-back is not permission
    to retry. This method neither retrieves provider evidence nor dispatches it.
    """
    from copy import deepcopy

    if not effect.get('id') or effect.get('state') != 'pending':
        raise HTTPException(409, 'The financial action is not held for observation.')
    if phase not in {'intent', 'refund', 'reversal_intent', 'reversal'}:
        raise ValueError('Unsupported financial observation phase')
    observations = deepcopy(effect.get('observations') or {})
    if phase in observations and observations[phase] != observation:
        raise HTTPException(409, 'The saved financial observation conflicts. Keep this action held for review.')
    observations[phase] = deepcopy(observation)
    updated = {**effect, 'observations': observations}
    changed = await collection.update_one(
        {'id': row['id'], 'financial_effect': effect},
        {'$set': {'financial_effect': updated}},
    )
    # PyMongo matched_count is readable only for acknowledged writes. Keep
    # compatibility with small existing fakes exposing that same count alone.
    if getattr(changed, 'acknowledged', None) is False or changed.matched_count != 1:
        raise HTTPException(409, 'The financial observation is unresolved. Keep this action held for review.')
    return updated
