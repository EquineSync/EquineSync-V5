"""Unsent program invoice preparation; issue remains a separate owning action.

These retained operational drafts are not invoices, ledger entries or provider
claims. Current program authority gates every release. No automatic expiry or
deletion policy is introduced; raw unfinished input stays in input recovery.
"""
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from core import trainer_billing_authority as tba, trainer_invoice_operations as ops
from core.editor_commands import version
from core.finance_editor_commands import EXPECTED_SOURCE, stamp_creation
from core.tenancy import barn_filter, resolve_barn_id
from core.trainer_program_commands import authority_lock

COLLECTION = 'trainer_invoice_drafts'
INPUT_FIELDS = ('program_id', 'agreement_id', 'agreement_version', 'service_from', 'service_through', 'due_date')


def draft_id(user, body):
    return 'tid_' + ops.invoice_identity(user, body)[4:]


def source_material(body, resolved):
    prog, terms = resolved['program'], resolved['version']
    return {'selection': {key: body[key] for key in INPUT_FIELDS},
            'program': {key: prog.get(key) for key in ('id', 'version', 'trainer_user_id', 'name', 'status')},
            'terms': {key: terms.get(key) for key in ('version', 'payer_user_id', 'beneficiary', 'price_cents', 'currency', 'cadence', 'effective_from', 'effective_through', 'source_reference', 'source_hash', 'accepted_source_hash', 'accepted_by', 'pricing_disclosure', 'accepted_pricing_disclosure_hash')}}


def require_snapshot(user, row, body, resolved):
    """The displayed saved amount and identities must match the issuing source."""
    terms, program = resolved['version'], resolved['program']
    expected = {'id': draft_id(user, body), 'invoice_id': ops.invoice_identity(user, body),
                'barn_id': resolve_barn_id(user), 'owner_id': terms['payer_user_id'],
                'beneficiary': terms['beneficiary'], 'trainer_user_id': program['trainer_user_id'],
                'program_name': program['name'], 'amount_cents': terms['price_cents'],
                'currency': terms['currency'], 'agreement_source_hash': terms['accepted_source_hash'],
                'agreement_source_reference': terms['source_reference'],
                'source_hash': version(source_material(body, resolved)),
                **{key: body[key] for key in INPUT_FIELDS}}
    if any(row.get(key) != value for key, value in expected.items()):
        raise HTTPException(409, 'The retained draft preview or accepted source changed; no invoice was issued')


async def current_terms(db, user, body, *, action):
    await tba.require_action(db, user, body['program_id'], 'read_issuer')
    record, resolved = await ops.resolve(db, user, body, action=action)
    tba.require_pricing_acceptance(resolved['version'])
    # The lock changes only authority_command. Other program/term changes after
    # the registered editor's preflight still invalidate that reviewed source.
    expected = EXPECTED_SOURCE.get()
    if expected:
        for collection, current in ((tba.PROGRAMS, resolved['program']),):
            previous = next((r for r in expected.get(collection, []) if r.get('id') == current['id']), None)
            without_lock = lambda row: {k: v for k, v in row.items() if k not in {'_id', 'authority_command'}}
            if previous is None or without_lock(previous) != without_lock(current):
                raise HTTPException(409, 'The reviewed program changed; retain this draft and review current terms')
        agreement = await db[tba.AGREEMENTS].find_one(barn_filter(user, {'id': body['agreement_id'], 'program_id': body['program_id']}), {'_id': 0})
        if agreement not in expected.get(tba.AGREEMENTS, []):
            raise HTTPException(409, 'The reviewed agreement changed; retain this draft and review current terms')
    return record, resolved


async def save(db, user, body):
    if not body.get('confirmed'):
        raise HTTPException(422, 'Review the exact accepted period and amount before saving the unsent draft')
    _, resolved = await current_terms(db, user, body, action='draft_invoice')
    key = draft_id(user, body)
    async with authority_lock(db, user, body['program_id'], action='draft_invoice', request_id=body['request_id']):
        _, resolved = await current_terms(db, user, body, action='draft_invoice')
        if await db.invoices.find_one({'_id': ops.invoice_identity(user, body)}, {'_id': 1}):
            raise HTTPException(409, 'This contracted period already has an invoice; no draft was created')
        source_hash = version(source_material(body, resolved))
        previous = await db[COLLECTION].find_one({'_id': key})
        if previous:
            if previous['source_hash'] != source_hash:
                raise HTTPException(409, 'This period already has a draft with different reviewed terms; retain it for review')
            require_snapshot(user, previous, body, resolved)
            return {'id': key, 'status': 'draft', 'state': 'completed', 'created': False}
        terms, program = resolved['version'], resolved['program']
        row = {'_id': key, 'id': key, 'barn_id': resolve_barn_id(user), **{k: body[k] for k in INPUT_FIELDS},
               'invoice_id': ops.invoice_identity(user, body), 'version': 1, 'source_hash': source_hash,
               'owner_id': terms['payer_user_id'], 'beneficiary': terms['beneficiary'],
               'trainer_user_id': program['trainer_user_id'], 'program_name': program['name'],
               'amount_cents': terms['price_cents'], 'currency': terms['currency'],
               'agreement_source_hash': terms['accepted_source_hash'], 'agreement_source_reference': terms['source_reference'],
               'status': 'draft', 'created_at': tba.now(), 'created_by_user_id': user['id'],
               'created_by_role': user['role'], 'request_id': body['request_id']}
        stamp_creation(row)
        try:
            await db[COLLECTION].insert_one(row)
        except DuplicateKeyError:
            previous = await db[COLLECTION].find_one({'_id': key})
            if not previous or previous.get('source_hash') != source_hash:
                raise HTTPException(409, 'The contracted period draft changed; review the retained draft') from None
            require_snapshot(user, previous, body, resolved)
        return {'id': key, 'status': 'draft', 'state': 'completed', 'created': True}


async def selected(db, user, key, body):
    await tba.require_action(db, user, body['program_id'], 'read_issuer')
    await tba.require_action(db, user, body['program_id'], 'issue_invoice')
    row = await db[COLLECTION].find_one(barn_filter(user, {'id': key, 'program_id': body['program_id']}), {'_id': 0})
    if not row:
        raise HTTPException(404, 'Program draft unavailable')
    if row.get('version') != body['expected_version'] or row.get('source_hash') != body['expected_source_hash']:
        raise HTTPException(409, 'The exact reviewed draft changed; reopen it before issuance')
    _, resolved = await current_terms(db, user, row, action='issue_invoice')
    require_snapshot(user, row, row, resolved)
    return row


async def issue(db, user, key, body):
    if not body.get('confirmed'):
        raise HTTPException(422, 'Separately confirm issuing this exact draft and notifying the adult payer')
    row = await selected(db, user, key, body)
    return await ops.issue(db, user, {**{k: row[k] for k in INPUT_FIELDS}, 'request_id': body['request_id'], 'confirmed': True,
        '_draft_id': row['id'], '_draft_version': row['version'], '_draft_source_hash': row['source_hash']})


async def check_issue(db, user, body, resolved):
    """Called both before and within the existing program issuance lock."""
    row = await db[COLLECTION].find_one({'_id': draft_id(user, body)}, {'_id': 0})
    if not row:
        if body.get('_draft_id'):
            raise HTTPException(409, 'The retained draft is unavailable; no invoice was issued')
        return
    if not body.get('_draft_id') or body.get('_schedule_id'):
        raise HTTPException(409, 'This period has an unsent draft. Review and explicitly issue that draft; automatic issuance is held')
    if (row['id'] != body['_draft_id'] or row['version'] != body['_draft_version']
            or row['source_hash'] != body['_draft_source_hash']
            or version(source_material(body, resolved)) != row['source_hash']):
        raise HTTPException(409, 'The retained draft or accepted source changed; no invoice was issued')
    require_snapshot(user, row, body, resolved)
    await current_terms(db, user, body, action='issue_invoice')


async def list_drafts(db, user, program_id):
    await tba.require_action(db, user, program_id, 'read_issuer')
    rows = await db[COLLECTION].find(barn_filter(user, {'program_id': program_id}), {'_id': 0}).sort('created_at', -1).to_list(length=501)
    if len(rows) > 500:
        raise HTTPException(409, 'This draft history requires a bounded review')
    result = []
    for row in rows:
        safe = {k: v for k, v in row.items() if k not in {'editor_proofs', 'request_id'}}
        issued = await db.invoices.find_one(barn_filter(user, {'id': row['invoice_id'], 'trainer_draft_id': row['id'], 'trainer_draft_source_hash': row['source_hash']}), {'_id': 0, 'id': 1})
        safe.update(status='issued' if issued else 'draft', issued_invoice_id=issued['id'] if issued else None,
                    can_issue=False, current_source_status='requires_review')
        try:
            await selected(db, user, row['id'], {'program_id': program_id, 'expected_version': row['version'], 'expected_source_hash': row['source_hash']})
            safe.update(can_issue=not bool(issued), current_source_status='current')
        except HTTPException:
            pass
        result.append(safe)
    await tba.require_action(db, user, program_id, 'read_issuer')
    can_save = False
    try:
        await tba.require_action(db, user, program_id, 'draft_invoice')
        can_save = True
    except HTTPException:
        pass
    return {'drafts': result, 'can_save_draft': can_save}
