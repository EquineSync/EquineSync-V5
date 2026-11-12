"""Exact-payment ledger refunds using the existing proportional fee doctrine."""
from copy import deepcopy
from datetime import datetime, timezone
from fastapi import HTTPException
from core import financial_journal as journal, invoice_financial_commands as commands
from core.trainer_billing_authority import program_bound


def quote(invoice, payment_entry_id, amount):
    try:
        journal.position(invoice)
        journal.integer(amount)
    except ValueError as error: raise HTTPException(409, str(error)) from None
    if invoice.get('financial_command') or invoice.get('settlement_status') in {'processing', 'awaiting_authorization', 'returned'}:
        raise HTTPException(409, 'The existing financial outcome needs confirmation first')
    entries = invoice['financial_ledger']['entries']
    payment = next((entry for entry in entries if entry['id'] == payment_entry_id and entry['kind'] == 'processor_payment'), None)
    if not payment or not payment.get('evidence_reference') or payment.get('payment_basis') != 'verified_processor_terminal_event':
        raise HTTPException(409, 'Choose an exact confirmed processor payment allocation')
    charged = payment.get('charged_cents')
    if not isinstance(charged, int) or charged <= 0 or str(payment.get('currency')).upper() != 'USD':
        raise HTTPException(409, 'The original payment needs its exact gross amount and currency reconciled')
    # A reversed refund or return (recorded in error) and its reversal no longer stand against the payment.
    undone = journal._reversed(entries)
    refunds = [entry for entry in entries if entry.get('related_entry_id') == payment_entry_id
               and entry.get('kind') != 'reversal' and entry['id'] not in undone]
    if any(entry['kind'] != 'processor_refund' for entry in refunds):
        raise HTTPException(409, 'The original payment has external refund or return evidence that must be reconciled')
    used_gross = sum(entry.get('charged_refund_cents', 0) for entry in refunds)
    used_service = sum(entry['amount_cents'] for entry in refunds)
    if amount <= 0 or amount > charged - used_gross: raise HTTPException(422, 'Amount exceeds the exact payment remaining refundable')
    # The final refund consumes the exact residual; partial refunds use integer
    # half-up proportional allocation so a rounding cent cannot be reused.
    service = payment['amount_cents'] - used_service if amount == charged - used_gross else (payment['amount_cents'] * amount * 2 + charged) // (2 * charged)
    if not 0 <= service <= payment['amount_cents'] - used_service: raise HTTPException(409, 'The refund allocation requires review')
    return {'payment_entry_id': payment_entry_id, 'currency': 'USD', 'payer_refund_cents': amount, 'service_refund_cents': service,
        'fee_refund_cents': amount - service, 'remaining_refundable_cents': charged - used_gross, 'payment_intent': payment['evidence_reference'],
        'destination_account': payment.get('destination_account')}


async def refund(db, user, invoice, body, *, authorize, client, approval=None):
    from core.trainer_program_commands import invoice_authority_lock
    async with invoice_authority_lock(db, user, invoice, action="refund", request_id=body["request_id"]):
        return await _refund(db, user, invoice, body, authorize=authorize, client=client, approval=approval)


async def _refund(db, user, invoice, body, *, authorize, client, approval=None):
    await authorize(invoice)
    from core.finance_editor_commands import assert_source_record
    assert_source_record('invoices', invoice)
    if not body.get('confirmed'): raise HTTPException(422, 'Review and confirm the exact refund preview')
    # FF-34-R002: an approved refund runs once, whoever approves it; checked before anything is quoted or sent.
    if approval and any((entry.get('approval') or {}).get('approval_id') == approval['approval_id']
                        for entry in invoice['financial_ledger']['entries']):
        return {'id': invoice['id'], 'state': 'completed'}
    plan = quote(invoice, body['payment_entry_id'], body['amount_cents'])
    existing = next((entry for entry in invoice['financial_ledger']['entries'] if entry.get('request_id') == body['request_id'] and entry.get('recorded_by') == user['id']), None)
    if existing: return {'id': invoice['id'], 'state': 'completed'}
    claim = await commands.claim(db, invoice, actor_id=user['id'], actor=user, kind='ledger_processor_refund', details={
        'request_id': body['request_id'], 'payment_entry_id': body['payment_entry_id'], 'amount_cents': body['amount_cents'], 'service_refund_cents': plan['service_refund_cents'], 'plan': plan, 'reason': body['reason'],
        **({'approval': approval} if approval else {})})
    try: await authorize(invoice)
    except HTTPException:
        await commands.finish(db, invoice, claim, state='rejected')
        raise
    # An approved refund sends the same parameters on every attempt (the processor refuses a reused key with
    # different ones), so it names its approval, never this attempt's command.
    metadata = ({'equinesync_invoice_id': invoice['id'], 'equinesync_refund_approval_id': approval['approval_id']} if approval
                else {'equinesync_invoice_id': invoice['id'], 'financial_command_id': claim['id']})
    params = {'payment_intent': plan['payment_intent'], 'amount': plan['payer_refund_cents'], 'reason': 'requested_by_customer',
        'metadata': metadata}
    if plan['destination_account']: params.update(reverse_transfer=True, refund_application_fee=True)
    # An approved refund's key is the approval's own, so any rerun of it returns the processor's first refund.
    key = 'invoice-ledger-refund-approval:' + approval['approval_id'] if approval else 'invoice-ledger-refund:' + claim['id']
    result = client().v1.refunds.create(params=params, options={'idempotency_key': key})
    result = result if isinstance(result, dict) else result.to_dict()
    if result.get('id'):
        await db[commands.COLLECTION].update_one({'_id': claim['id']}, {'$set': {'provider_refund_id': result['id']}})
    return await finalize(db, invoice, claim, user['id'], body, plan, result, approval=approval)


async def finalize(db, invoice, claim, actor_id, body, plan, result, approval=None):
    if not result.get('id') or result.get('status') != 'succeeded' or result.get('amount') != plan['payer_refund_cents'] or str(result.get('currency', '')).upper() != 'USD' or result.get('payment_intent') != plan['payment_intent']:
        raise HTTPException(409, 'Refund confirmation is pending or differs from the exact request. Check its saved receipt; do not submit again')
    ledger = deepcopy(invoice['financial_ledger'])
    stamp = datetime.now(timezone.utc).isoformat()
    if not any(entry['id'] == 'processor-refund:' + result['id'] for entry in ledger['entries']):
        entry = {'id': 'processor-refund:' + result['id'], 'kind': 'processor_refund', 'currency': 'USD',
            'amount_cents': plan['service_refund_cents'], 'charged_refund_cents': plan['payer_refund_cents'], 'fee_refund_cents': plan['fee_refund_cents'],
            'related_entry_id': body['payment_entry_id'], 'evidence_reference': result['id'], 'reason': body['reason'], 'recorded_at': stamp,
            'recorded_by': actor_id, 'request_id': body['request_id'], 'payment_basis': 'verified_processor_refund'}
        if approval: entry['approval'] = approval  # FF-34-R002: who asked and who approved
        # Preserve the original command actor/source even if a later reader's
        # current role differs. Missing historical capture remains unavailable.
        from core import financial_evidence as evidence
        saved = await db[commands.COLLECTION].find_one({'_id':claim['id'], 'invoice_id':invoice['id'], 'barn_id':invoice['barn_id'], 'actor_id':actor_id})
        captured = (saved or {}).get('evidence')
        if isinstance(captured, dict) and captured.get('version') == evidence.VERSION:
            captured = deepcopy(captured)
            captured.update(action='invoice.processor_refund', state='completed', amount_cents=plan['service_refund_cents'])
            captured['links'] = {**captured.get('links', {}), 'entry_id':entry['id'], 'refund_id':result['id'], 'payment_intent_id':plan['payment_intent']}
            captured['times'] = {'source_at':result.get('created') if type(result.get('created')) is int else None, 'effective_at':None, 'recorded_at':stamp}
            captured['provider'] = {'object_id':result['id'], 'source_created':captured['times']['source_at'], 'received_at':stamp, 'authenticity':'authenticated_provider_response', 'parse_result':'matched_exact_refund'}
            entry['evidence'] = captured
        ledger['entries'].append(entry)
    balance = journal.position({**invoice, 'financial_ledger': ledger})
    changed = await db.invoices.update_one({'id': invoice['id'], 'barn_id': invoice['barn_id'], 'financial_command.id': claim['id']},
        {'$set': {'financial_ledger': ledger, 'status': 'paid' if balance['remaining_service_cents'] == 0 else 'open'}})
    if changed.matched_count != 1: raise HTTPException(409, 'Check the exact refund receipt before another action')
    await commands.finish(db, invoice, claim)
    if invoice.get('trainer_program_id'):
        from core.trainer_program_commands import release_proven
        await release_proven(db, {'id': actor_id, 'barn_id': invoice['barn_id']}, invoice['trainer_program_id'], body['request_id'])
    return {'id': invoice['id'], 'state': 'completed'}


async def reconcile(db, user, invoice, request_id, *, client):
    # Newest first: after a release and a re-approval by the same person, the older claim is the rejected one.
    claim = await db[commands.COLLECTION].find_one({'invoice_id': invoice['id'], 'barn_id': invoice['barn_id'], 'actor_id': user['id'], 'kind': 'ledger_processor_refund', 'details.request_id': request_id},
                                                   sort=[('started_at', -1)])
    if not claim or not claim.get('provider_refund_id') or (invoice.get('financial_command') or {}).get('id') != claim['_id']: return None
    result = client().v1.refunds.retrieve(claim['provider_refund_id'])
    result = result if isinstance(result, dict) else result.to_dict()
    if result.get('id') != claim['provider_refund_id']: return None
    details = claim['details']
    return await finalize(db, invoice, claim, user['id'], details, details['plan'], result, approval=details.get('approval'))
