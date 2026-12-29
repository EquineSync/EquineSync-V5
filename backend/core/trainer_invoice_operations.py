"""Accepted trainer agreement -> exact program invoice, separate from facilities.

Whole contracted periods only. Never infer a legacy program, prorate a price,
consume lesson credits or route a program invoice through the barn account.
"""
import calendar
import hashlib
import logging
import os
from datetime import date, timedelta
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from core import trainer_billing_authority as tba, financial_journal
from core.trainer_program_commands import authority_lock
from core.tenancy import barn_filter, resolve_barn_id

logger = logging.getLogger(__name__)
# Holds of a run that read a schedule someone then edited or disabled; the next run reads the edit (G-108).
SCHEDULE_CHANGED = 'The schedule was changed'
SCHEDULE_AUTHORITY_CHANGED = 'The scheduled-run authority changed'


def period(version, start, end):
    start, end = date.fromisoformat(start), date.fromisoformat(end)
    cadence = version['cadence']
    if end < start: raise HTTPException(422, 'Service period ends before it begins')
    exact = cadence == 'one_off' and end == start and start.isoformat() == version['effective_from']
    exact |= cadence == 'weekly' and end == start + timedelta(days=6) and (start - date.fromisoformat(version['effective_from'])).days % 7 == 0
    exact |= cadence == 'monthly' and start.day == 1 and end == date(start.year, start.month, calendar.monthrange(start.year, start.month)[1])
    exact |= cadence == 'contract_term' and start.isoformat() == version['effective_from'] and end.isoformat() == version.get('effective_through')
    if not exact: raise HTTPException(409, 'This service period is not one complete contracted price period; an explicit reviewed adjustment is required')


async def resolve(db, user, body, *, action='issue_invoice'):
    agreement = await db[tba.AGREEMENTS].find_one(barn_filter(user, {'id': body['agreement_id'], 'program_id': body['program_id']}), {'_id': 0})
    selected = next((v for v in (agreement or {}).get('versions', []) if v['version'] == body['agreement_version']), None)
    if not selected: raise HTTPException(404, 'Agreement version unavailable')
    record = {'trainer_program_id': body['program_id'], 'trainer_agreement_id': body['agreement_id'], 'trainer_agreement_version': body['agreement_version'],
              'owner_id': selected['payer_user_id'], 'beneficiary': selected['beneficiary']}
    result = await tba.resolve_binding(db, user, record, action=action, service_from=body['service_from'], service_through=body['service_through'])
    period(result['version'], body['service_from'], body['service_through'])
    if date.fromisoformat(body['due_date']) < date.fromisoformat(body['service_from']):
        raise HTTPException(422, 'The invoice due date cannot precede the selected service period')
    return record, result


def invoice_identity(user, body):
    return 'tbi_' + hashlib.sha256(f"{resolve_barn_id(user)}:{body['program_id']}:{body['agreement_id']}:{body['service_from']}:{body['service_through']}".encode()).hexdigest()


async def issue(db, user, body):
    if not body.get('confirmed'): raise HTTPException(422, 'Confirm the exact agreement version, period and amount')
    record, resolved = await resolve(db, user, body)
    invoice_id = invoice_identity(user, body)
    from core import trainer_invoice_drafts as drafts
    await drafts.check_issue(db, user, body, resolved)
    existing = await db.invoices.find_one({'_id': invoice_id}, {'_id': 0})
    if existing:
        if existing.get('trainer_agreement_version') != body['agreement_version'] or existing.get('due_date') != body['due_date']:
            raise HTTPException(409, 'This contracted service period already has an invoice with different reviewed terms')
        return {'id': invoice_id, 'status': existing['status'], 'state': 'completed', 'created': False}
    async with authority_lock(db, user, body['program_id'], action='issue_invoice', request_id=body['request_id']):
        record, resolved = await resolve(db, user, body)
        await drafts.check_issue(db, user, body, resolved)
        if body.get('_schedule_id'):
            active = await db.trainer_invoice_schedules.find_one({'id': body['_schedule_id'], 'version': body['_schedule_revision'], 'enabled': True})
            if not active: raise HTTPException(409, SCHEDULE_AUTHORITY_CHANGED)
            await tba.require_action(db, user, body['program_id'], 'manage_recurring')
        version, program = resolved['version'], resolved['program']
        trainer = await tba.br.require_adult(db, user, program['trainer_user_id'])
        row = {'_id': invoice_id, 'id': invoice_id, 'barn_id': resolve_barn_id(user), **record,
               'issuer_kind': 'trainer_program', 'issuer_id': program['id'], 'issuer_name': program['name'],
               'created_by_user_id': trainer['id'], 'created_by_role': 'trainer', 'issued_by_user_id': user['id'],
               'agreement_source_hash': version['accepted_source_hash'], 'accepted_pricing_disclosure': version['pricing_disclosure'], 'agreement_source_reference': version['source_reference'],
               'service_from': body['service_from'], 'service_through': body['service_through'], 'due_date': body['due_date'],
               'currency': version['currency'], 'total': version['price_cents'] / 100, 'subtotal': version['price_cents'] / 100,
               'items': [{'description': f"{program['name']} · {body['service_from']} through {body['service_through']}", 'amount': version['price_cents'] / 100}],
               'status': 'open', 'created_at': tba.now(), 'issued_at': tba.now(), 'request_id': body['request_id'],
               'issuer_payee_user_id': trainer['id'], 'issuer_connect_account_id': trainer.get('stripe_connect_account_id'),
               'online_payment_state': 'requires_current_payer_and_payee_readiness',
               'delivery': {'inbox': 'not_requested', 'email': {'status': 'not_requested'}}}
        row['financial_ledger'] = financial_journal.initialize(row)
        if body.get('_draft_id'):
            from core.finance_editor_commands import stamp_creation
            row.update(trainer_draft_id=body['_draft_id'], trainer_draft_version=body['_draft_version'], trainer_draft_source_hash=body['_draft_source_hash'])
            stamp_creation(row)
        try: await db.invoices.insert_one(row)
        except DuplicateKeyError:
            existing = await db.invoices.find_one({'_id': invoice_id}, {'_id': 0})
            if not existing or existing.get('agreement_source_hash') != row['agreement_source_hash'] or existing.get('due_date') != row['due_date']:
                raise HTTPException(409, 'The service period invoice changed; review its existing record') from None
            return {'id': invoice_id, 'status': existing['status'], 'state': 'completed', 'created': False}
        # The invoice is committed once before notices. Unknown notice results
        # remain visible and never cause a second invoice or automatic resend.
        from routes.billing import notify_owner_billing
        await db.invoices.update_one({'_id': invoice_id}, {'$set': {'last_delivery': {'inbox': False, 'email': {'status': 'unknown'}, 'state': 'pending'}}})
        delivery = await notify_owner_billing(db, owner_id=row['owner_id'], title=f"Invoice from {program['name']}",
            summary=f"{row['currency']} {version['pricing_disclosure']['quote']['buyer_price_cents'] / 100:.2f} including the platform service fee, due {row['due_date']}. Open My Bills to review your trainer invoice." if version['pricing_disclosure'].get('quote') else f"Service amount {row['currency']} {row['total']:.2f}; payment pricing requires review. Open My Bills.",
            event_type='trainer_invoice.issued', event_id=invoice_id, horse_id=row['beneficiary']['id'] if row['beneficiary']['kind'] == 'horse' else None,
            actor=user, new_id=lambda: 'notice_' + invoice_id, source_kind='trainer_invoice', barn_name=program['name'])
        await db.invoices.update_one({'_id': invoice_id}, {'$set': {'last_delivery': delivery, 'sent_at': tba.now()}})
        return {'id': invoice_id, 'status': 'open', 'state': 'completed', 'created': True}


async def list_invoices(db, user):
    await tba.current_actor(db, user)
    rows = await db.invoices.find(barn_filter(user, {'issuer_kind': 'trainer_program'}), {'_id': 0}).sort('created_at', -1).to_list(length=1000)
    authorized = []
    for row in rows:
        try:
            if row.get('owner_id') == user['id']:
                beneficiary = row['beneficiary']
                await tba.subject(db, user, user['id'], beneficiary['kind'], beneficiary['id'])
                # Exact payer access is tied to the issued version, never a
                # replacement payer or a trainer profile shortcut.
                agreement = await db[tba.AGREEMENTS].find_one(barn_filter(user, {'id': row['trainer_agreement_id']}), {'_id': 0})
                accepted = next((v for v in (agreement or {}).get('versions', []) if v['version'] == row['trainer_agreement_version']), {})
                if accepted.get('payer_user_id') != user['id'] or accepted.get('accepted_source_hash') != row.get('agreement_source_hash'): continue
            else: await tba.require_action(db, user, row['trainer_program_id'], 'read_issuer')
        except HTTPException: continue
        authorized.append(row)
    # Keep duplicate and linked-credit holds on the complete authorized raw
    # set. Payer minimization below must not precede financial projection.
    from core.billing_projection import enrich_invoices
    projected = await enrich_invoices(db, authorized)
    visible = []
    for row, enriched in zip(authorized, projected):
        issuer_view = {key: value for key, value in row.items() if key not in {'editor_proofs', 'legacy_program_binding'}}
        if row.get('legacy_program_binding'):
            issuer_view['legacy_program_binding'] = {key: value for key, value in row['legacy_program_binding'].items() if key != 'original'}
        safe = issuer_view if row.get('owner_id') != user['id'] else {key: row.get(key) for key in ('id', 'barn_id', 'owner_id', 'invoice_number', 'currency', 'total', 'subtotal', 'items', 'status', 'due_date', 'created_at', 'issued_at', 'sent_at', 'issuer_kind', 'issuer_id', 'issuer_name', 'trainer_program_id', 'service_from', 'service_through')}
        visible.append({**safe, 'financial_projection': enriched['financial_projection']})
    return visible


async def configure_schedule(db, user, body):
    if not body.get('confirmed'): raise HTTPException(422, 'Confirm the separate scheduled-run setting')
    await tba.require_action(db, user, body['program_id'], 'manage_recurring')
    key = 'tis_' + hashlib.sha256(f"{resolve_barn_id(user)}:{body['program_id']}:{body['agreement_id']}".encode()).hexdigest()
    async with authority_lock(db, user, body['program_id'], action='configure_recurring', request_id=body['request_id']):
        await tba.require_action(db, user, body['program_id'], 'manage_recurring')
        current = await db.trainer_invoice_schedules.find_one({'_id': key})
        if current and body.get('expected_revision') != current['version']:
            raise HTTPException(409, 'The scheduled-run setting changed; review its current version')
        if current and not body['enabled']:
            # Ending this exact schedule must remain possible after its old
            # accepted terms expire or are revoked. No billing terms change.
            row = {k: current[k] for k in ('program_id', 'agreement_id', 'agreement_version', 'starts_on', 'due_day', 'trainer_user_id', 'source_hash')}
            row.update(enabled=False)
        else:
            record, resolved = await resolve(db, user, {**body, 'service_from': body['starts_on'],
                'service_through': date.fromisoformat(body['starts_on']).replace(day=calendar.monthrange(date.fromisoformat(body['starts_on']).year, date.fromisoformat(body['starts_on']).month)[1]).isoformat(),
                'due_date': date.fromisoformat(body['starts_on']).replace(day=min(body['due_day'], calendar.monthrange(date.fromisoformat(body['starts_on']).year, date.fromisoformat(body['starts_on']).month)[1])).isoformat()})
            if resolved['version']['cadence'] != 'monthly': raise HTTPException(409, 'Automatic monthly runs require accepted monthly terms')
            row = {k: body[k] for k in ('program_id', 'agreement_id', 'agreement_version', 'starts_on', 'due_day', 'enabled')}
            row.update(trainer_user_id=resolved['program']['trainer_user_id'], source_hash=resolved['version']['accepted_source_hash'])
        row.update(id=key, barn_id=resolve_barn_id(user), activated_by=user['id'], version=(current or {}).get('version', 0) + 1,
            updated_at=tba.now(), request_id=body['request_id'])
        if current:
            changed = await db.trainer_invoice_schedules.update_one({'_id': key, 'version': current['version']}, {'$set': row})
            if changed.matched_count != 1: raise HTTPException(409, 'The schedule changed')
        else:
            if body.get('expected_revision') is not None: raise HTTPException(409, 'The prior schedule is unavailable')
            try: await db.trainer_invoice_schedules.insert_one({'_id': key, **row})
            except DuplicateKeyError: raise HTTPException(409, 'The schedule changed; reload it') from None
        return {'id': key, 'status': 'enabled' if row['enabled'] else 'disabled', 'version': row['version']}


async def run_scheduled(db, *, today=None):
    # Deployment is not activation. This independent opt-in also protects callers
    # outside lifespan, while existing per-program activation remains required.
    if os.environ.get('ENABLE_TRAINER_INVOICE_AUTOMATION', 'false').lower() not in {'1', 'true', 'yes'}:
        return {'created': 0, 'skipped': 0, 'held': 0, 'disabled': True}
    today = today or date.today()
    start = today.replace(day=1)
    end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    rows = await db.trainer_invoice_schedules.find({'enabled': True, 'starts_on': {'$lte': start.isoformat()}}, {'_id': 0}).to_list(length=10000)
    result = {'created': 0, 'skipped': 0, 'held': 0}
    for row in rows:
        try:
            actor = await db.users.find_one({'id': row['activated_by']}, {'_id': 0})
            if not actor: raise HTTPException(409, 'The schedule actor is unavailable')
            actor = {**actor, 'barn_id': row['barn_id']}
            await tba.require_action(db, actor, row['program_id'], 'manage_recurring')
            current = await db.trainer_invoice_schedules.find_one({'id': row['id'], 'enabled': True, 'version': row['version']}, {'_id': 0})
            if not current: raise HTTPException(409, SCHEDULE_CHANGED)
            outcome = await issue(db, actor, {'request_id': f"schedule-{row['id']}-{start.isoformat()}", 'program_id': row['program_id'], 'agreement_id': row['agreement_id'],
                'agreement_version': row['agreement_version'], 'service_from': start.isoformat(), 'service_through': end.isoformat(),
                'due_date': start.replace(day=min(row['due_day'], end.day)).isoformat(), 'confirmed': True, '_schedule_id': row['id'], '_schedule_revision': row['version']})
            result['created' if outcome.get('created') else 'skipped'] += 1
            await db.trainer_invoice_schedules.update_one({'id': row['id'], 'version': row['version']}, {'$set': {'last_period': start.isoformat(), 'last_state': 'completed', 'last_checked_at': tba.now()}})
        except HTTPException as error:
            result['held'] += 1
            await db.trainer_invoice_schedules.update_one({'id': row['id'], 'version': row['version']}, {'$set': {'last_state': 'held', 'last_reason': str(error.detail), 'last_checked_at': tba.now()}})
            if error.detail not in (SCHEDULE_CHANGED, SCHEDULE_AUTHORITY_CHANGED):
                await _tell_hold(db, row, start, end)
    return result


def _hold_summary(agreement, row, start, end):
    """The terms wording only while an accepted version other than the schedule's is in force in the month."""
    month = start.strftime('%B %Y')
    in_force = {v['version'] for v in (tba.version_at(agreement, start.isoformat()),
                                       tba.version_at(agreement, end.isoformat())) if v}
    if agreement.get('status') == 'active' and in_force - {row['agreement_version']}:
        return (f"The {month} invoice was not sent because the accepted terms changed. Set the schedule again from the "
                "new terms' first month. For a month already past, issue its invoice by hand.")
    return f"The {month} invoice was not sent automatically. Open the schedule to see why it is held."


async def _tell_hold(db, row, start, end):
    """G-108: a held month is told to the program's trainer and to whoever set the schedule, each only while they
    may still manage it and open the page the notice links to (read_issuer). One notice per person, schedule and
    month: its fixed id is the claim, so a rerun writes nothing new and a lost write lands on the next run. The id is
    hashed to stay under the bell's id limit (routes/notification_reads.MAX_ID_LENGTH). The notice carries the
    schedule's barn, so the bell opens the page there. A notice that can't be written is logged; the hold stands."""
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    try:
        program = await db[tba.PROGRAMS].find_one({'id': row['program_id'], 'barn_id': row['barn_id']}, {'_id': 0})
        agreement = await db[tba.AGREEMENTS].find_one({'id': row['agreement_id'], 'barn_id': row['barn_id']}, {'_id': 0})
        version = next(v for v in agreement['versions'] if v['version'] == row['agreement_version'])
        title = f"Monthly invoice not sent: {program['name']} for {version['beneficiary_name']}"
        summary = _hold_summary(agreement, row, start, end)
        people = dict.fromkeys((program['trainer_user_id'], row['activated_by']))
    except Exception:
        logger.warning('Held schedule %s for %s: nobody told; its records could not be read', row['id'],
                       start.isoformat(), exc_info=True)
        return
    for user_id in people:
        try:
            person = await db.users.find_one({'id': user_id}, {'_id': 0})
            if not person:
                continue
            try:
                manager = {**person, 'barn_id': row['barn_id']}
                for action in ('manage_recurring', 'read_issuer'):
                    await tba.require_action(db, manager, row['program_id'], action)
            except HTTPException:
                continue
            at = tba.now()
            key = hashlib.sha256(f"{row['id']}:{start:%Y-%m}:{user_id}".encode()).hexdigest()
            notice = {'id': f'trainer-invoice-schedule-held-{key}', 'user_id': user_id, 'barn_id': row['barn_id'],
                'event_id': row['id'], 'event_type': 'trainer_invoice.schedule_held', 'category': 'billing',
                'title': title, 'summary': summary,
                'link': '/billing/trainer-agreements', 'link_label': 'Review Schedule',
                'task_id': None, 'subject_horse_ids': [], 'occurred_at': at, 'read_at': None, 'created_at': at}
            await in_app_notices.update_one(db, {'_id': notice['id']}, {'$setOnInsert': notice}, upsert=True)
        except Exception:
            logger.warning('Held schedule %s for %s: a notice was not written', row['id'], start.isoformat(),
                           exc_info=True)
