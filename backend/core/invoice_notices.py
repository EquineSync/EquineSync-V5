"""Versioned invoice notice evidence. Inbox repair never sends or reissues.

A deterministic Mongo _id permits an inbox insert to be reconciled after a
lost acknowledgement. Legacy random notification IDs cannot use this path.
The original send outcome remains immutable; later inbox repair is separate.
"""
import copy
import hashlib
from datetime import datetime, timezone

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

PROTOCOL = 'invoice-channels-v1'
BINDING = ('owner_id', 'payer_assignment_id', 'payer_assignment_version', 'billing_agreement_id',
           'horse_id', 'rider_id', 'student_profile_id')
RECONCILABLE_INBOX = ('pending', 'unknown', 'failed')


def key(barn_id, invoice_id, request_id):
    return hashlib.sha256(f'{barn_id}:{invoice_id}:{request_id}'.encode()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def pending(request_id, sent_at):
    return {'protocol': PROTOCOL, 'request_id': request_id, 'inbox': False, 'emails': 0,
            'in_app': {'status': 'pending'}, 'email': {'status': 'pending'}, 'requested_at': sent_at}


async def current_attempt(db, invoice):
    """Resolve only the saved current Send with this invoice's recipient binding."""
    request_id = (invoice.get('last_delivery') or {}).get('request_id')
    if not isinstance(request_id, str) or not request_id:
        return None
    barn = invoice.get('barn_id') or 'primary'
    scope = {'_id': key(barn, invoice['id'], request_id), 'barn_id': barn, 'invoice_id': invoice['id'],
             'request_id': request_id, 'protocol': PROTOCOL}
    attempt = await db.invoice_notice_attempts.find_one({**scope, 'binding.owner_id': invoice.get('owner_id')})
    if not attempt or any(attempt.get(k) != v for k, v in scope.items()):
        return None
    if attempt.get('binding') != {k: invoice.get(k) for k in BINDING}:
        return None
    if 'sent_at' in attempt and attempt['sent_at'] != invoice.get('sent_at'):
        return None
    return attempt


async def recover_inbox(db, attempt, delivery):
    """Observe the addressed payer's bell after an interrupted channel acknowledgement."""
    if (delivery.get('in_app') or {}).get('status') not in RECONCILABLE_INBOX:
        return delivery
    document = attempt.get('notification')
    recipient = attempt['binding'].get('owner_id')
    if not isinstance(document, dict) or document.get('guardian_copy_for') is not None:
        return delivery
    if not isinstance(recipient, str) or not recipient:
        return delivery
    identifier = 'invoice-notice:' + attempt['_id']
    expected = {'_id': identifier, 'id': identifier, 'barn_id': attempt['barn_id'],
                'user_id': recipient, 'event_id': attempt['invoice_id'], 'invoice_notice_attempt': attempt['_id']}
    if any(document.get(k) != v for k, v in expected.items()):
        return delivery
    fields = dict.fromkeys((*expected, 'guardian_copy_for'), 1)
    stored = await db.notifications.find_one({**expected, 'guardian_copy_for': None}, fields)
    if not stored or stored.get('guardian_copy_for') is not None:
        return delivery
    if any(stored.get(k) != v for k, v in expected.items()):
        return delivery
    return {**delivery, 'inbox': True, 'in_app': {'status': 'created', 'notification_id': identifier},
            'inbox_reconciliation_available': False}


def projection(attempt):
    value = copy.deepcopy(attempt['delivery'])
    value.update(protocol=PROTOCOL, request_id=attempt['request_id'])
    value['inbox_reconciliation_available'] = bool(attempt.get('notification') and
        value['in_app']['status'] in RECONCILABLE_INBOX)
    return value


async def current_delivery(db, attempt, cached):
    """Read live channel outcomes from the bound attempt, including subsequent inbox repair."""
    delivery = dict(cached)
    recorded = attempt.get('delivery')
    if not isinstance(recorded, dict):
        return await recover_inbox(db, attempt, cached)
    for channel, count in (('in_app', 'inbox'), ('email', 'emails')):
        outcome = recorded.get(channel)
        if not isinstance(outcome, dict) or not isinstance(outcome.get('status'), str) or not outcome['status']:
            continue
        prior = cached.get(channel) or {}
        if outcome['status'] in ('pending', 'unknown') and (
                cached.get(count) or prior.get('status') not in (None, 'pending', 'unknown')):
            continue
        delivery[channel] = outcome
        if count in recorded:
            delivery[count] = recorded[count]
    if recorded.get('attempted_at'):
        delivery['attempted_at'] = recorded['attempted_at']
    inbox_status = (delivery.get('in_app') or {}).get('status')
    if inbox_status:
        delivery['inbox_reconciliation_available'] = bool(
            attempt.get('notification') and inbox_status in RECONCILABLE_INBOX)
    return await recover_inbox(db, attempt, delivery)


async def publish(db, attempt):
    value = projection(attempt)
    # A delayed completion cannot overwrite a newer deliberate send's view.
    scope = {'id': attempt['invoice_id'], 'barn_id': attempt['barn_id'],
             'last_delivery.request_id': attempt['request_id']}
    if 'sent_at' in attempt:
        scope['sent_at'] = attempt['sent_at']
    if value['in_app']['status'] != 'created':
        scope['last_delivery.in_app.status'] = {'$ne': 'created'}
    await db.invoices.update_one(scope, {'$set': {'last_delivery': value}})
    return value


async def begin(db, invoice, actor, request_id, *, held_delivery=None):
    barn = actor.get('barn_id') or 'primary'
    identifier = key(barn, invoice['id'], request_id)
    row = {'_id': identifier, 'invoice_id': invoice['id'], 'barn_id': barn,
           'request_id': request_id, 'actor_id': actor.get('id'), 'protocol': PROTOCOL,
           'binding': {k: invoice.get(k) for k in BINDING}, 'sent_at': invoice.get('sent_at'), 'status': 'processing',
           'created_at': now(), 'delivery': {'inbox': False, 'emails': 0,
               'in_app': {'status': 'pending'}, 'email': {'status': 'pending'}, 'attempted_at': now()}}
    if held_delivery is not None:
        row['delivery'] = dict(held_delivery)
    reservation = invoice.get('last_delivery') or {}
    if (row['sent_at'] and reservation.get('request_id') == request_id
            and reservation.get('requested_at') == row['sent_at']):
        row['delivery']['requested_at'] = row['sent_at']
    if held_delivery is not None:
        # Preserve the hold even if publishing last_delivery is interrupted.
        row.update(status='complete', completed_at=now(), original_delivery=projection(row))
    try:
        await db.invoice_notice_attempts.insert_one(row)
    except DuplicateKeyError:
        prior = await db.invoice_notice_attempts.find_one({'_id': identifier})
        if not prior or prior.get('binding') != row['binding']:
            raise HTTPException(409, 'Invoice notice identity needs review') from None
        return prior, False
    binding = {'id': invoice['id'], 'barn_id': barn, **row['binding']}
    scope = {**binding, 'sent_at': row['sent_at']}
    if 'request_id' in reservation:
        scope['last_delivery.request_id'] = request_id
    else:
        # Recurring and legacy callers can start an unkeyed invoice. A Send
        # that has since reserved another key must still win at write time.
        scope['$or'] = [{'last_delivery.request_id': request_id}, {'last_delivery.request_id': {'$exists': False}}]
    result = await db.invoices.update_one(scope, {'$set': {'last_delivery': projection(row)}})
    if result.matched_count != 1 and held_delivery is None:
        if not await db.invoices.find_one(binding, {'_id': 1}):
            raise HTTPException(409, 'Invoice recipient changed before notification')
        # This request lost its generation before dispatch. Preserve its own
        # outcome without publishing over the later request or sending again.
        row['delivery'].update(in_app={'status': 'held', 'reason': 'superseded_send'},
                               email={'status': 'not_attempted'})
        row.update(status='complete', completed_at=now(), original_delivery=projection(row))
        await db.invoice_notice_attempts.update_one({'_id': identifier}, {'$set': {
            k: row[k] for k in ('delivery', 'status', 'completed_at', 'original_delivery')}})
        return row, False
    return row, True


async def channel(db, attempt, name, outcome):
    query = {'_id': attempt['_id']}
    if name == 'in_app' and outcome['status'] != 'created':
        query['delivery.in_app.status'] = {'$ne': 'created'}
    values = {f'delivery.{name}': outcome}
    values['delivery.inbox' if name == 'in_app' else 'delivery.emails'] = (
        outcome['status'] == 'created' if name == 'in_app' else outcome.get('provider_accepted', 0))
    await db.invoice_notice_attempts.update_one(query, {'$set': values})
    current = await db.invoice_notice_attempts.find_one({'_id': attempt['_id']})
    await publish(db, current)
    return current


async def inbox(db, attempt, notification=None):
    if notification is not None:
        notification = {**notification, '_id': 'invoice-notice:' + attempt['_id'],
                        'id': 'invoice-notice:' + attempt['_id'], 'barn_id': attempt['barn_id'],
                        'invoice_notice_attempt': attempt['_id']}
        await db.invoice_notice_attempts.update_one({'_id': attempt['_id'], 'notification': None},
                                                  {'$set': {'notification': notification}})
        attempt = await db.invoice_notice_attempts.find_one({'_id': attempt['_id']})
        # Expose the safe identity before insertion can stall or lose its reply.
        # These remain separate writes, not an atomic crash-recovery guarantee.
        await publish(db, attempt)
    document = attempt.get('notification')
    if not document:
        raise HTTPException(409, 'This notice has no safely repeatable inbox identity')
    expected = {k: document[k] for k in ('_id', 'id', 'barn_id', 'user_id', 'event_id', 'invoice_notice_attempt')}
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    try:
        written = await in_app_notices.insert_one(db, copy.deepcopy(document))
    except Exception:
        # A duplicate or lost write acknowledgement is not evidence of failure.
        try:
            stored = await db.notifications.find_one({'_id': document['_id']})
        except Exception:
            stored = None
        outcome = {'status': 'created', 'notification_id': document['id']} if stored and all(
            stored.get(k) == v for k, v in expected.items()) else {'status': 'unknown'}
    else:
        outcome = _in_app_outcome(in_app_notices.outcome(written), document)
    current = await channel(db, attempt, 'in_app', outcome)
    return current['delivery']['in_app']


def _in_app_outcome(routed, document):
    """What the bell write did (founder C47 PR 2): a notice for a minor with no guardian who may receive it is
    held, and one only their guardians got is not the payer's own row; neither is recorded as created."""
    if routed == 'held':
        return {'status': 'held', 'reason': 'minor_without_guardian'}
    if routed == 'guardian_only':
        return {'status': 'guardian_copies', 'reason': 'minor_guardian_only'}
    return {'status': 'created', 'notification_id': document['id']}


async def finish(db, attempt, email):
    current = await channel(db, attempt, 'email', email)
    original = projection(current)
    await db.invoice_notice_attempts.update_one({'_id': attempt['_id'], 'status': 'processing'},
        {'$set': {'status': 'complete', 'original_delivery': original, 'completed_at': now()}})
    return original


async def repair(db, attempt, actor):
    """Atomically bind the current invoice to one deterministic inbox row.

    Role/adult/assignment authority is checked by the route at action time.
    The invoice's payer fields and latest notice identity are fenced here;
    this does not claim an atomic lock on separate membership/assignment docs.
    """
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    from pymongo.errors import PyMongoError
    document = attempt.get('notification')
    if not document:
        raise HTTPException(409, 'This notice has no safely repeatable inbox identity')
    scope = {'id': attempt['invoice_id'], 'barn_id': attempt['barn_id'], **attempt['binding'],
             'last_delivery.request_id': attempt['request_id'], 'status': {'$in': ['open', 'overdue']}}
    if 'sent_at' in attempt:
        scope['sent_at'] = attempt['sent_at']

    async def apply(session):
        invoice = await db.invoices.find_one(scope, session=session)
        if not invoice or not invoice.get('sent_at'):
            raise HTTPException(409, 'Invoice or recipient changed; inbox repair is held')
        requested_at = invoice['last_delivery'].get('requested_at')
        if requested_at is not None and requested_at != invoice['sent_at']:
            raise HTTPException(409, 'Invoice or recipient changed; inbox repair is held')
        if 'sent_at' not in attempt and requested_at is None:
            # An ordinary Send claims its request with the same timestamp it writes
            # to the invoice. A newer claim can precede replacement of the old pointer.
            superseding = await db.invoice_send_attempts.find_one({
                'barn_id': attempt['barn_id'], 'invoice_id': attempt['invoice_id'],
                'created_at': invoice['sent_at'], 'request_id': {'$ne': attempt['request_id']},
            }, {'_id': 1}, session=session)
            if superseding:
                raise HTTPException(409, 'Invoice or recipient changed; inbox repair is held')
        # A write conflict with reassignment/new sending aborts this transaction.
        locked = await db.invoices.update_one(scope, {'$inc': {'notice_repair_revision': 1}}, session=session)
        if locked.matched_count != 1:
            raise HTTPException(409, 'Invoice or recipient changed; inbox repair is held')
        stored = await db.notifications.find_one({'_id': document['_id']}, session=session)
        in_app = {'status': 'created', 'notification_id': document['id']}
        if stored is None:
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            # Rows (and any guardian copies) are written in this session; the ids-free routing audit row is
            # not, so a retried or aborted transaction can leave an extra one (fail-open, like every audit).
            written = await in_app_notices.insert_one(db, copy.deepcopy(document), session=session)
            in_app = _in_app_outcome(in_app_notices.outcome(written), document)
        elif any(stored.get(k) != document[k] for k in ('id', 'barn_id', 'user_id', 'event_id', 'invoice_notice_attempt')):
            raise HTTPException(409, 'Inbox identity needs review')
        await db.invoice_notice_attempts.update_one({'_id': attempt['_id']}, {'$set': {
            'delivery.in_app': in_app,
            'delivery.inbox': in_app['status'] == 'created', 'inbox_reconciled_at': now(),
            'inbox_reconciled_by': actor['id']}}, session=session)
        current = await db.invoice_notice_attempts.find_one({'_id': attempt['_id']}, session=session)
        value = projection(current)
        await db.invoices.update_one(scope, {'$set': {'last_delivery': value}}, session=session)
        return value
    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(apply, read_concern=ReadConcern('snapshot'), write_concern=WriteConcern('majority'))
    except PyMongoError:
        raise HTTPException(503, 'Inbox repair outcome needs confirmation. Check this same notice again; no email was sent.') from None
