"""Explicit, prospective facility payer changes (BIL-R014 / DES-08).

A preview is a bounded snapshot, not permission. Apply rechecks adult acceptance
and every selected item. Each document uses a compare-and-set fence. A batch can
finish partially if another operation wins a race; its durable receipt names
that outcome and must never imply a rollback or a second apply.
"""
from datetime import date
from copy import deepcopy
from hashlib import sha256
import json
from uuid import uuid4
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from core import billing_responsibility as br, invoice_service_periods
from core.tenancy import barn_filter, resolve_barn_id

PREVIEWS = 'billing_payer_change_previews'
RECEIPTS = 'billing_payer_change_receipts'
BINDING = ('owner_id', 'payer_assignment_id', 'payer_assignment_version', 'billing_agreement_id')


def digest(row):
    return sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()


def binding(row):
    return {'owner_id': row['payer_user_id'], 'payer_assignment_id': row['id'],
            'payer_assignment_version': row['version'], 'billing_agreement_id': row['source_reference']}


def revision_filter(row):
    return {'payer_change_revision': row.get('payer_change_revision')} if 'payer_change_revision' in row else {'payer_change_revision': {'$exists': False}}


def is_unissued(row):
    return row.get('status') == 'draft' and not any(row.get(k) for k in (
        'sent_at', 'paid_at', 'last_delivery', 'stripe_payment_intent_id', 'stripe_checkout_session_id',
        'refunds', 'credit_for_invoice_id', 'refunded_at', 'financial_command'))


async def assignments(db, user, body):
    br.require_issuer(user)
    if body['effective_date'] < date.today().isoformat():
        raise HTTPException(409, 'A payer change must be effective today or in the future')
    rows = []
    for which in ('source', 'target'):
        row = await db[br.COLLECTION].find_one(barn_filter(user, {'id': body[f'{which}_assignment_id']}), {'_id': 0})
        if not row or row.get('version') != body[f'{which}_assignment_version']:
            raise HTTPException(409, 'Responsibility changed; refresh and preview again')
        # Source must be currently accepted. A replacement may start later,
        # but its exact terms must already be accepted and cover the effective
        # day. This planning check grants no present read/pay/issue authority.
        await br.resolve_assignment(db, user, {**binding(row), **{k: row.get(k) for k in br.SUBJECT_FIELDS}},
                                    authority_date=date.fromisoformat(body['effective_date']) if which == 'target' else None)
        rows.append(row)
    source, target = rows
    if source['id'] == target['id'] or source['payer_user_id'] == target['payer_user_id']:
        raise HTTPException(422, 'Choose a different, separately accepted adult payer responsibility')
    if not any(source.get(k) for k in br.SUBJECT_FIELDS):
        raise HTTPException(409, 'A payer change needs a recorded horse, rider or student beneficiary; review the service agreement first')
    if any((source.get(k) or None) != (target.get(k) or None) for k in br.SUBJECT_FIELDS):
        raise HTTPException(409, 'Both responsibilities must cover the same exact service subject')
    return source, target


def period_binding(row, period):
    override = (row.get('payer_period_overrides') or {}).get(period)
    return {**row, **(override.get('binding') if override else {})}


async def snapshot(db, user, item, source, target, effective):
    collection = 'invoices' if item['kind'] == 'draft_invoice' else 'recurring_charges'
    row = await db[collection].find_one(barn_filter(user, {'id': item['id']}), {'_id': 0})
    if not row:
        raise HTTPException(409, 'A selected item is unavailable; refresh the affected-item list')
    day = row.get('issue_date')
    applied = row
    if item['kind'] == 'draft_invoice':
        if not is_unissued(row):
            raise HTTPException(409, 'Only an unissued draft may change payer; issued history is immutable')
    else:
        period = item['period']
        try:
            bill_day = int(row.get('day_of_month') or 1)
            if not 1 <= bill_day <= 28:
                raise ValueError
            day = date.fromisoformat(f"{period}-{bill_day:02d}").isoformat()
        except (ValueError, TypeError):
            raise HTTPException(409, 'The recurring bill day needs issuer correction before a payer change') from None
        from routes.recurring_charges import _eligible_for_period
        year, month = map(int, period.split('-'))
        if not _eligible_for_period(row, year, month):
            raise HTTPException(409, 'This recurring charge is not active for the selected period')
        if (row.get('payer_period_locks') or {}).get(period):
            raise HTTPException(409, 'This period has started billing; review its existing invoice or held run')
        exists = await db.invoices.find_one(barn_filter(user, {'source': 'recurring', 'recurring_charge_id': row['id'], 'period_key': period}), {'_id': 0, 'id': 1})
        if exists:
            raise HTTPException(409, 'This period already has an invoice; select an unissued draft explicitly instead')
        applied = period_binding(row, period)
    try:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError
    except (ValueError, TypeError):
        raise HTTPException(409, 'The selected service date needs issuer correction') from None
    try:
        service_days = invoice_service_periods.authority_dates(applied, day)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(409, 'The selected service dates need issuer correction') from None
    if any(service_day < effective for service_day in service_days):
        raise HTTPException(409, 'Every selected service period must be on or after the effective date')
    if any(applied.get(k) != v for k, v in binding(source).items()):
        raise HTTPException(409, 'A selected item no longer has the source responsibility')
    await br.resolve_assignment(db, user, applied)
    await br.resolve_assignment(db, user, {**applied, **binding(target)}, service_date=day, authority_date=date.fromisoformat(effective))
    # Full source snapshot catches amount, subject, terms, date and future
    # adjustment changes, not just the payer's display name.
    return {'item': item, 'fingerprint': digest(row), 'row': row,
            'summary': {'kind': item['kind'], 'id': item['id'], 'period': item.get('period'),
                        'label': row.get('invoice_number') or row.get('description') or row['id'],
                        'service_date': min(service_days), 'service_periods': invoice_service_periods.public_periods(applied),
                        'service_date_basis': 'provided_service_dates' if invoice_service_periods.public_periods(applied)['status'] == 'known' else 'includes_legacy_issue_date_fallback',
                        'total': row.get('total'),
                        'from_payer': source.get('payer_name') or source['payer_user_id'],
                        'to_payer': target.get('payer_name') or target['payer_user_id']}}


async def candidates(db, user, source_id):
    br.require_issuer(user)
    source = await db[br.COLLECTION].find_one(barn_filter(user, {'id': source_id}), {'_id': 0})
    if not source:
        raise HTTPException(404, 'Responsibility not found')
    result = []
    for kind, collection in [('draft_invoice', 'invoices'), ('recurring_period', 'recurring_charges')]:
        query = {'payer_assignment_id': source_id} if kind == 'draft_invoice' else {
            '$or': [{'payer_assignment_id': source_id}, {'payer_period_overrides': {'$exists': True}}]}
        rows = await db[collection].find(barn_filter(user, query), {'_id': 0}).to_list(length=None)
        for row in rows:
            assigned_periods = [period for period, override in (row.get('payer_period_overrides') or {}).items()
                                if (override.get('binding') or {}).get('payer_assignment_id') == source_id]
            recurring_match = row.get('active') and (row.get('payer_assignment_id') == source_id or assigned_periods)
            if (kind == 'draft_invoice' and is_unissued(row)) or (kind == 'recurring_period' and recurring_match):
                result.append({'kind': kind, 'id': row['id'], 'label': row.get('invoice_number') or row.get('description') or row['id'],
                               'service_date': row.get('service_from') or row.get('issue_date'),
                               'service_periods': invoice_service_periods.public_periods(row),
                               'day_of_month': row.get('day_of_month'),
                               'total': row.get('total'), 'assigned_periods': assigned_periods,
                               'default_assignment': row.get('payer_assignment_id') == source_id})
    return {'items': result, 'history_access': 'No historical disclosure is granted by a payer change. Issued invoices and receipts remain unchanged.'}


async def preview(db, user, body):
    source, target = await assignments(db, user, body)
    snapshots = [await snapshot(db, user, i, source, target, body['effective_date']) for i in body['items']]
    row = {'id': str(uuid4()), 'barn_id': resolve_barn_id(user), 'actor_id': user['id'],
           'created_at': br.now(), 'command': body, 'snapshots': snapshots,
           'source_fingerprint': digest(source), 'target_fingerprint': digest(target)}
    await db[PREVIEWS].insert_one(dict(row))
    return {'preview_id': row['id'], 'effective_date': body['effective_date'], 'items': [r['summary'] for r in snapshots],
            'history_access': 'Unchanged. This does not grant either payer access to historical records.',
            'scope': 'Only the selected drafts and recurring periods change. Unselected periods keep their current payer.'}


async def receipt(db, user, preview_id):
    br.require_issuer(user)
    row = await db[RECEIPTS].find_one(barn_filter(user, {'preview_id': preview_id, 'actor_id': user['id']}), {'_id': 0})
    if not row:
        raise HTTPException(404, 'Payer change receipt not found')
    return row


async def apply(db, user, preview_id):
    br.require_issuer(user)
    previous = await db[RECEIPTS].find_one(barn_filter(user, {'preview_id': preview_id, 'actor_id': user['id']}), {'_id': 0})
    if previous:
        return previous
    plan = await db[PREVIEWS].find_one(barn_filter(user, {'id': preview_id, 'actor_id': user['id']}), {'_id': 0})
    if not plan:
        raise HTTPException(404, 'Payer change preview not found')
    source, target = await assignments(db, user, plan['command'])
    if digest(source) != plan['source_fingerprint'] or digest(target) != plan['target_fingerprint']:
        raise HTTPException(409, 'Responsibility changed after preview; create a new preview')
    for saved in plan['snapshots']:
        current = await snapshot(db, user, saved['item'], source, target, plan['command']['effective_date'])
        if current['fingerprint'] != saved['fingerprint']:
            raise HTTPException(409, 'A selected item changed after preview; create a new preview')
    key = digest([resolve_barn_id(user), user['id'], preview_id])
    record = {'_id': key, 'preview_id': preview_id, 'actor_id': user['id'], 'barn_id': resolve_barn_id(user),
              'status': 'processing', 'created_at': br.now(), 'outcomes': []}
    try:
        await db[RECEIPTS].insert_one(dict(record))
    except DuplicateKeyError:
        return await receipt(db, user, preview_id)
    outcomes = []
    applied_rows = {}
    for saved in plan['snapshots']:
        item = saved['item']
        row_key = (item['kind'], item['id'])
        row = applied_rows.get(row_key, saved['row'])
        try:
            # Recheck immediately before every per-item mutation. Revocation
            # or a changed beneficiary stops only unapplied items.
            await assignments(db, user, plan['command'])
            collection = 'invoices' if item['kind'] == 'draft_invoice' else 'recurring_charges'
            # Exact full snapshot means every mutable field participates in CAS.
            scope = barn_filter(user, {'id': row['id'], **{k: v for k, v in row.items() if k not in {'id', 'barn_id'}}, **revision_filter(row)})
            event = {'preview_id': preview_id, 'actor_id': user['id'], 'at': br.now(),
                     'effective_date': plan['command']['effective_date'], 'from': binding(source), 'to': binding(target)}
            if item['kind'] == 'draft_invoice':
                scope['status'] = 'draft'
                scope['financial_command'] = None
                update = {'$set': {**binding(target), 'payer_changed_at': event['at']}, '$inc': {'payer_change_revision': 1}, '$push': {'payer_change_history': event}}
            else:
                period = item['period']
                scope[f'payer_period_locks.{period}'] = {'$exists': False}
                update = {'$set': {f'payer_period_overrides.{period}': {'binding': binding(target), **event}}, '$inc': {'payer_change_revision': 1}}
            result = await db[collection].update_one(scope, update)
            if result.matched_count:
                next_row = deepcopy(row)
                next_row['payer_change_revision'] = row.get('payer_change_revision', 0) + 1
                if item['kind'] == 'draft_invoice':
                    next_row.update(binding(target), payer_changed_at=event['at'])
                    next_row.setdefault('payer_change_history', []).append(event)
                else:
                    next_row.setdefault('payer_period_overrides', {})[period] = {'binding': binding(target), **event}
                applied_rows[row_key] = next_row
            outcome = {**item, 'status': 'applied' if result.matched_count else 'not_applied',
                       'reason': None if result.matched_count else 'Item changed concurrently; create a new preview for this item'}
        except HTTPException as exc:
            outcome = {**item, 'status': 'not_applied', 'reason': str(exc.detail)}
        outcomes.append(outcome)
        await db[RECEIPTS].update_one({'_id': key}, {'$set': {'outcomes': outcomes}})
    status = 'complete' if all(r['status'] == 'applied' for r in outcomes) else 'partial' if any(r['status'] == 'applied' for r in outcomes) else 'not_applied'
    await db[RECEIPTS].update_one({'_id': key}, {'$set': {'status': status, 'outcomes': outcomes, 'completed_at': br.now(),
        'history_access': 'No historical access granted. Issued invoices, delivery receipts and payment history were not changed.'}})
    return await receipt(db, user, preview_id)
