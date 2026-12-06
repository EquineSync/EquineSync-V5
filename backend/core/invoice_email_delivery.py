"""Provider delivery facts, separate from immutable invoice/send/view receipts.

Only opaque, pre-dispatch tags and exact recipient/message bindings correlate
events. Historical untagged mail is never inferred from an owner or address.
Private recipient digests are pseudonymous data, not anonymized addresses.
"""
import hashlib
from datetime import datetime, timezone

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

TAG = 'invoice_notice_dispatch'
PROTOCOL = 'invoice-email-delivery-v1'
EVENTS = {'email.delivered': 'delivered', 'email.bounced': 'bounced'}


def digest_address(address):
    if not isinstance(address, str) or not address.strip() or len(address) > 320:
        raise ValueError('Invalid recipient')
    return hashlib.sha256(address.strip().casefold().encode()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


async def prepare(db, attempt, deliveries, held_count):
    if len(deliveries) > 100:
        raise ValueError('Invoice recipient limit exceeded')
    ids = []
    for index, delivery in enumerate(deliveries):
        identifier = hashlib.sha256(f'{attempt["_id"]}:{index}'.encode()).hexdigest()
        row = {'_id': identifier, 'protocol': PROTOCOL, 'notice_attempt_id': attempt['_id'],
               'barn_id': attempt['barn_id'], 'invoice_id': attempt['invoice_id'],
               'request_id': attempt['request_id'], 'recipient_user_id': delivery.get('user_id'),
               'recipient_digest': digest_address(delivery['address']),
               'transport_status': 'pending', 'created_at': now()}
        # The send claim already excludes retries. A duplicate preparation is
        # held, not permission to repeat a possibly accepted provider request.
        await db.invoice_email_dispatches.insert_one(row)
        ids.append(identifier)
    await db.invoice_notice_attempts.update_one({'_id': attempt['_id']}, {'$set': {
        'email_dispatch_ids': ids, 'email_dispatch_held_count': held_count}})
    return ids


async def record_transport(db, dispatch_id, outcome):
    """Persist the synchronous result without replacing later delivery facts."""
    values = {'transport_status': outcome['status']}
    provider_id = outcome.get('provider_id')
    if provider_id:
        mapping = {'_id': provider_id, 'dispatch_id': dispatch_id}
        try:
            await db.invoice_email_messages.insert_one(mapping)
        except DuplicateKeyError:
            existing = await db.invoice_email_messages.find_one({'_id': provider_id})
            if not existing or existing.get('dispatch_id') != dispatch_id:
                values['correlation_held'] = True
        values['provider_id'] = provider_id
    scope = {'_id': dispatch_id}
    if provider_id:
        scope['provider_id'] = {'$in': [None, provider_id]}
    result = await db.invoice_email_dispatches.update_one(scope, {'$set': values})
    if result.matched_count != 1:
        await db.invoice_email_dispatches.update_one({'_id': dispatch_id}, {'$set': {'correlation_held': True}})


def parse_event(payload, message_id, body_digest):
    kind = payload.get('type') if isinstance(payload, dict) else None
    if kind not in EVENTS:
        return None
    data = payload.get('data')
    if not isinstance(data, dict):
        raise ValueError('Invalid event')
    provider_id = data.get('email_id')
    if not isinstance(provider_id, str) or not 1 <= len(provider_id) <= 200:
        raise ValueError('Invalid message identity')
    created = payload.get('created_at')
    if not isinstance(created, str):
        raise ValueError('Invalid event time')
    instant = datetime.fromisoformat(created.replace('Z', '+00:00'))
    if instant.tzinfo is None:
        raise ValueError('Unqualified event time')
    tags = data.get('tags')
    tag = tags.get(TAG) if isinstance(tags, dict) else None
    if not isinstance(tag, str) or len(tag) != 64 or any(c not in '0123456789abcdef' for c in tag):
        tag = None
    recipients = data.get('to')
    # Each actual mailer call sends exactly one recipient. A multi-recipient
    # event cannot establish which recipient received/bounced this dispatch.
    recipient = digest_address(recipients[0]) if isinstance(recipients, list) and len(recipients) == 1 else None
    return {'_id': message_id, 'body_sha256': body_digest, 'event_type': kind,
            'event_at': instant.astimezone(timezone.utc).isoformat(), 'provider_id': provider_id,
            'dispatch_id': tag, 'recipient_digest': recipient}


def delivery_projection(attempt, dispatches):
    counts = {k: 0 for k in ('delivered', 'bounced', 'conflicting', 'awaiting_receipt', 'not_sent', 'unknown')}
    for row in dispatches:
        if row.get('correlation_held') or (row.get('delivered_at') and row.get('bounced_at')):
            state = 'conflicting'
        elif row.get('delivered_at'):
            state = 'delivered'
        elif row.get('bounced_at'):
            state = 'bounced'
        elif row.get('transport_status') in {'failed', 'disabled', 'sandbox'}:
            state = 'not_sent'
        elif row.get('transport_status') == 'provider_accepted':
            state = 'awaiting_receipt'
        else:
            state = 'unknown'
        counts[state] += 1
    counts['held'] = int(attempt.get('email_dispatch_held_count') or 0)
    states = [k for k, v in counts.items() if v]
    return {'protocol': PROTOCOL, 'request_id': attempt['request_id'],
            'status': states[0] if len(states) == 1 else 'partial', **counts}


async def project_current(db, invoice):
    """Authorized readback derives current evidence; no cached status can win
    a race against a later event or the original send completion. The caller
    has already filtered the invoice through its existing read authority.
    """
    from core.invoice_notices import current_attempt
    attempt = await current_attempt(db, invoice)
    rows = await bound_dispatches(db, attempt) if attempt else None
    return delivery_projection(attempt, rows) if rows is not None else None


async def read_email_outcomes(db, attempt, delivery):
    """Read transport and subsequent delivery facts from the same prepared recipients."""
    rows = await bound_dispatches(db, attempt)
    if rows is None:
        return delivery, None
    return recover_transport(delivery, attempt, rows), delivery_projection(attempt, rows)


def _unique_by(rows, field):
    """Index recorded identities, leaving repeated identities ambiguous."""
    index = {}
    for row in rows:
        value = row.get(field) if isinstance(row, dict) else None
        if isinstance(value, str) and value:
            index[value] = None if value in index else row
    return index


def _can_fill_transport(row):
    return (row.get('transport_status') in (None, 'pending', 'unknown')
            and not (row.get('delivered_at') or row.get('bounced_at')))


async def _with_recorded_transport(db, attempt, rows):
    """Check message identity and fill lagging dispatch copies for this exact notice."""
    if attempt.get('status') == 'complete':
        delivery = attempt.get('original_delivery')
        if (not isinstance(delivery, dict) or delivery.get('protocol') != attempt['protocol']
                or delivery.get('request_id') != attempt['request_id']):
            return rows
    elif attempt.get('status') == 'processing':
        # finish() saves the per-recipient channel outcomes before freezing the receipt.
        delivery = attempt.get('delivery')
    else:
        return rows
    email = delivery.get('email') if isinstance(delivery, dict) else None
    outcomes = email.get('outcomes') if isinstance(email, dict) else None
    if not isinstance(outcomes, list) or not outcomes:
        return rows
    by_recipient = _unique_by(rows, 'recipient_user_id')
    by_address = _unique_by(rows, 'recipient_digest')
    dispatch_by_message = _unique_by(rows, 'provider_id')
    outcome_by_message = _unique_by(outcomes, 'provider_id')
    outcome_by_recipient = _unique_by(outcomes, 'user_id')
    recovered = {}
    acceptance_candidates = []
    for row in rows:
        if row.get('correlation_held') or (row.get('delivered_at') and row.get('bounced_at')):
            continue
        recipient = row.get('recipient_user_id')
        digest = row.get('recipient_digest')
        if (not isinstance(recipient, str) or by_recipient.get(recipient) is not row
                or not isinstance(digest, str) or by_address.get(digest) is not row):
            continue
        outcome = outcome_by_recipient.get(recipient)
        if not outcome:
            continue
        status = outcome.get('status')
        if status == 'provider_accepted':
            message = outcome.get('provider_id')
            if not isinstance(message, str) or not message:
                continue
            # An event can bind the dispatch before the synchronous outcome is copied.
            dispatch_message = row.get('provider_id')
            if (outcome_by_message.get(message) is outcome and isinstance(dispatch_message, str)
                    and dispatch_message and dispatch_message != message):
                recovered[row['_id']] = {**row, 'correlation_held': True}
                continue
            acceptance_candidates.append((row, outcome))
        elif status in ('disabled', 'sandbox', 'failed') and not row.get('provider_id') and _can_fill_transport(row):
            recovered[row['_id']] = {**row, 'transport_status': status}

    if acceptance_candidates:
        messages = {outcome['provider_id'] for _, outcome in acceptance_candidates}
        bindings = await db.invoice_email_messages.find(
            {'_id': {'$in': list(messages)}}, {'_id': 1, 'dispatch_id': 1}
        ).to_list(length=len(messages))
        bound_dispatch = {binding['_id']: binding.get('dispatch_id') for binding in bindings}
        for row, outcome in acceptance_candidates:
            message = outcome['provider_id']
            if message in bound_dispatch and bound_dispatch[message] != row['_id']:
                recovered[row['_id']] = {**row, 'correlation_held': True}
            elif (_can_fill_transport(row) and outcome_by_message.get(message) is outcome
                  and row.get('provider_id') in (None, message)
                  and (message not in dispatch_by_message or dispatch_by_message[message] is row)):
                recovered[row['_id']] = {**row, 'transport_status': 'provider_accepted'}
    return [recovered.get(row['_id'], row) for row in rows]


async def bound_dispatches(db, attempt):
    """Only the prepared recipient set for this exact notice can supply evidence."""
    ids = attempt.get('email_dispatch_ids')
    if not isinstance(ids, list) or len(ids) > 100:
        return None
    if not ids:
        held = attempt.get('email_dispatch_held_count')
        return [] if isinstance(held, int) and not isinstance(held, bool) and held > 0 else None
    rows = await db.invoice_email_dispatches.find({'_id': {'$in': ids}}).to_list(length=100)
    if len(rows) != len(ids) or any(
            row.get('notice_attempt_id') != attempt['_id'] or row.get('protocol') != PROTOCOL or
            any(row.get(k) != attempt[k] for k in ('barn_id', 'invoice_id', 'request_id')) for row in rows):
        return None
    return await _with_recorded_transport(db, attempt, rows)


def recover_transport(delivery, attempt, rows):
    """An interrupted aggregation may have durable individual transport results."""
    if (delivery.get('email') or {}).get('status') not in {'pending', 'unknown'}:
        return delivery
    counts = {key: 0 for key in ('provider_accepted', 'failed', 'disabled', 'sandbox', 'unknown')}
    counts['held'] = int(attempt.get('email_dispatch_held_count') or 0)
    pending = 0
    for row in rows:
        status = row.get('transport_status')
        if status == 'pending':
            pending += 1
        counts[status if status in {'provider_accepted', 'failed', 'disabled', 'sandbox'} else 'unknown'] += 1
    if pending == len(rows) and not counts['held']:
        return delivery
    states = [key for key, value in counts.items() if value]
    email = {**counts, 'status': states[0] if len(states) == 1 else 'partial'}
    if not pending:
        email['attempted'] = len(rows)
    return {**delivery, 'emails': counts['provider_accepted'], 'email': email}


async def ingest(db, event):
    """One transaction commits event identity, message binding and facts.

    A retry after a lost acknowledgement reads the same immutable event. The
    transaction callback performs no provider operation. No event creates an
    inbox notice, retries mail, changes money, or marks an invoice viewed.
    """
    async def apply(session):
        previous = await db.invoice_email_events.find_one({'_id': event['_id']}, session=session)
        if previous:
            if previous['body_sha256'] != event['body_sha256']:
                raise HTTPException(409, 'Webhook identity conflict')
            return {'received': True, 'status': previous['status']}
        dispatch = await db.invoice_email_dispatches.find_one({'_id': event['dispatch_id']}, session=session) if event['dispatch_id'] else None
        reason = None
        if not dispatch or dispatch.get('protocol') != PROTOCOL:
            reason = 'unmatched_dispatch'
        elif event['recipient_digest'] != dispatch.get('recipient_digest'):
            reason = 'recipient_mismatch'
        elif dispatch.get('provider_id') and dispatch['provider_id'] != event['provider_id']:
            reason = 'message_mismatch'
        elif dispatch.get('correlation_held'):
            reason = 'message_conflict'
        attempt = await db.invoice_notice_attempts.find_one({'_id': dispatch['notice_attempt_id']}, session=session) if dispatch else None
        if not reason and (not attempt or dispatch['_id'] not in attempt.get('email_dispatch_ids', []) or
                           any(dispatch.get(k) != attempt.get(k) for k in ('barn_id', 'invoice_id', 'request_id'))):
            reason = 'attempt_mismatch'
        mapping = await db.invoice_email_messages.find_one({'_id': event['provider_id']}, session=session)
        if not reason and mapping and mapping.get('dispatch_id') != dispatch['_id']:
            reason = 'message_conflict'
        # Never store raw addresses, subjects, HTML, bounce diagnostics or the
        # provider's full payload. The recipient digest is only used in memory.
        stored = {k: v for k, v in event.items() if k != 'recipient_digest'}
        stored.update(status='held' if reason else 'applied', received_at=now())
        if reason:
            stored['reason'] = reason
        await db.invoice_email_events.insert_one(stored, session=session)
        if reason:
            return {'received': True, 'status': 'held'}
        if not mapping:
            await db.invoice_email_messages.insert_one({'_id': event['provider_id'], 'dispatch_id': dispatch['_id']}, session=session)
        field = EVENTS[event['event_type']] + '_at'
        value = min(dispatch.get(field) or event['event_at'], event['event_at'])
        await db.invoice_email_dispatches.update_one({'_id': dispatch['_id']}, {'$set': {
            'provider_id': event['provider_id'], field: value}}, session=session)
        # Readback derives both terminal facts rather than caching a projection
        # that a concurrent completion or event could overwrite. No invoice,
        # original send receipt, inbox or finance collection is written here.
        return {'received': True, 'status': 'applied'}
    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(apply, read_concern=ReadConcern('snapshot'), write_concern=WriteConcern('majority'))
    except PyMongoError:
        raise HTTPException(503, 'Delivery evidence outcome requires retry of the same event') from None
