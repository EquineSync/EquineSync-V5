"""TR-5 version producer. Scalar allowance and invoice readers must not spend against a partial roster."""
from datetime import date

from fastapi import HTTPException

from core import trainer_billing_authority as tba
from core.lesson_coverage_safety import _SessionDB, transaction
from core.student_contact_authority import fence, unique
from core.tenancy import barn_filter, resolve_barn_id


COLLECTION = 'trainer_named_rider_agreements'
PREFIX = 'tban_'
_DECISION_FIELDS = frozenset({'source_hash', 'status', 'reviewed_by', 'reviewed_at', 'accepted_by',
                              'accepted_source_hash', 'accepted_pricing_disclosure_hash', 'responded_by', 'responded_at'})


async def _rider_names(store, user, payer, roster, *, writing):
    names = []
    for rider_id in roster['rider_ids']:
        try:
            row = await tba.subject(store, user, payer, 'rider', rider_id,
                                    current_guardian=True, fence_authority=writing)
        except HTTPException as error:
            if error.status_code not in (403, 404, 409):
                raise
            raise HTTPException(409, 'The named riders or payer are unavailable for this agreement') from None
        names.append(row.get('full_name') or row.get('name') or rider_id)
    return names


async def _program(store, user, program_id, trainer_id, *, writing):
    prog = await tba.program(store, user, program_id, fence_authority=writing)
    if prog['trainer_user_id'] != trainer_id:
        raise HTTPException(404, 'Program unavailable')
    if writing:
        if prog.get('authority_command'):
            raise HTTPException(409, 'A program change needs confirmation')
        await fence(store, tba.PROGRAMS, await unique(store, tba.PROGRAMS, barn_filter(user, {'id': program_id})))
        trainer = await tba.br.require_adult(store, user, trainer_id)
        await tba.fence_withdrawal_party(store, trainer)


async def propose(db, user, payload):
    await tba.require_trainer(db, user)
    terms = dict(payload)
    request_id = terms.pop('request_id')
    terms.pop('issuer_review_confirmed')
    key = tba.request_key(user, request_id)
    fingerprint = tba._terms_hash(terms)
    program_id = terms.pop('program_id') or 'tbp_' + key
    previous_id = terms.pop('agreement_id')
    identity = previous_id or PREFIX + key
    if not identity.startswith(PREFIX):
        raise HTTPException(422, 'Use a new agreement for different parties')
    program_name = terms.pop('program_name')
    terms['pricing_disclosure'] = tba.pricing_disclosure(terms['price_cents'], terms['currency'])
    roster = terms['beneficiary']
    payer = terms['payer_user_id']

    async def save(session):
        store = _SessionDB(db, session)
        actor = await tba.current_actor(store, user, fence_authority=True)
        if actor['role'] != 'trainer':
            raise HTTPException(403, 'A current trainer account is required')
        names = await _rider_names(store, user, payer, roster, writing=True)
        prior = await store[tba.RECEIPTS].find_one({'_id': key})
        if prior:
            if prior.get('operation') != 'named_rider_proposal' or prior['payload_hash'] != fingerprint:
                raise HTTPException(409, 'This request already contains different agreement terms')
            await _program(store, user, program_id, user['id'], writing=True)
            return _receipt(prior)
        if payload.get('program_id'):
            await _program(store, user, program_id, user['id'], writing=True)
        else:
            await store[tba.PROGRAMS].insert_one({
                '_id': program_id, 'id': program_id, 'barn_id': resolve_barn_id(user), 'trainer_user_id': user['id'],
                'name': program_name, 'issuer_kind': 'trainer_program', 'version': 1, 'status': 'active',
                'created_at': tba.now(), 'creation_basis': 'trainer_explicit_own_program_review'})
        scope = barn_filter(user, {'id': identity, 'trainer_user_id': user['id'], 'program_id': program_id})
        number = 1
        if previous_id:
            agreement = await store[COLLECTION].find_one(scope)
            if not agreement:
                raise HTTPException(404, 'Agreement unavailable')
            prior_version = agreement['versions'][-1]
            if payer != prior_version['payer_user_id'] or roster['rider_ids'] != prior_version['beneficiary']['rider_ids']:
                raise HTTPException(422, 'Use a new agreement for different parties')
            if prior_version['status'] == 'pending':
                raise HTTPException(409, 'Resolve the pending version before proposing another')
            if terms['effective_from'] < date.today().isoformat() or any(
                    v['status'] == 'accepted' and v['effective_from'] >= terms['effective_from'] for v in agreement['versions']):
                raise HTTPException(409, 'Choose a later effective date for this amendment')
            number = prior_version['version'] + 1
        snapshot = {**terms, 'rider_names': names, 'version': number}
        version = {**snapshot, 'source_hash': tba._terms_hash([identity, program_id, snapshot]),
                   'status': 'pending', 'reviewed_by': user['id'], 'reviewed_at': tba.now()}
        if previous_id:
            result = await store[COLLECTION].update_one({**scope, 'revision': agreement['revision']},
                                                        {'$push': {'versions': version}, '$inc': {'revision': 1}})
            if result.modified_count != 1:
                raise HTTPException(409, 'Reload the current agreement')
        else:
            await store[COLLECTION].insert_one({'_id': identity, 'id': identity, 'barn_id': resolve_barn_id(user),
                'program_id': program_id, 'trainer_user_id': user['id'], 'revision': 1, 'versions': [version]})
        receipt = {'_id': key, 'operation': 'named_rider_proposal', 'state': 'complete', 'actor_id': user['id'],
                   'barn_id': resolve_barn_id(user), 'request_id': request_id, 'program_id': program_id,
                   'agreement_id': identity, 'version': number, 'payload_hash': fingerprint}
        await store[tba.RECEIPTS].insert_one(receipt)
        return _receipt(receipt)

    return await transaction(db, user, user['id'], save)


def _receipt(row):
    return {**{k: v for k, v in row.items() if k not in ('_id', 'payload_hash')}, 'effect_ready': False}


async def _authorize_version(store, user, row, version, *, responding=False, writing=False):
    if not version or (user['id'] != version['payer_user_id'] and
                       (responding or user['role'] != 'trainer' or user['id'] != row['trainer_user_id'])):
        raise HTTPException(404, 'Agreement unavailable')
    snapshot = {k: v for k, v in version.items() if k not in _DECISION_FIELDS}
    if tba._terms_hash([row['id'], row['program_id'], snapshot]) != version.get('source_hash'):
        raise HTTPException(409, 'The reviewed version is unavailable')
    await _program(store, user, row['program_id'], row['trainer_user_id'], writing=writing)
    await _rider_names(store, user, version['payer_user_id'], version['beneficiary'], writing=writing)



async def _target(store, user, identity, number, *, responding=False, writing=False):
    await tba.current_actor(store, user, fence_authority=writing)
    row = await store[COLLECTION].find_one(barn_filter(user, {'id': identity}))
    version = next((v for v in (row or {}).get('versions', []) if v['version'] == number), None)
    await _authorize_version(store, user, row, version, responding=responding, writing=writing)
    return row, version


async def receipt(db, user, request_id):
    await tba.require_trainer(db, user)
    async with await db.client.start_session(snapshot=True) as session:
        store = _SessionDB(db, session)
        row = await store[tba.RECEIPTS].find_one(barn_filter(user, {'_id': tba.request_key(user, request_id),
            'actor_id': user['id'], 'operation': 'named_rider_proposal'}))
        if not row:
            raise HTTPException(404, 'Agreement request receipt not found')
        await _target(store, user, row['agreement_id'], row['version'])
        return _receipt(row)


async def read_version(db, user, identity, number):
    # The terms and the two independent eligibility decisions come from one committed snapshot.
    async with await db.client.start_session(snapshot=True) as session:
        _, version = await _target(_SessionDB(db, session), user, identity, number)
        return version


async def visible_versions(db, user):
    """Locators only. Legacy invoice and allowance consumers still receive only scalar agreements."""
    async with await db.client.start_session(snapshot=True) as session:
        store = _SessionDB(db, session)
        party = [{'versions.payer_user_id': user['id']}]
        if user.get('role') == 'trainer':
            party.append({'trainer_user_id': user['id']})
        locators = []
        query = barn_filter(user, {'$or': party})
        await tba.current_actor(store, user)
        async for row in store[COLLECTION].find(query):
            for item in row['versions']:
                try:
                    await _authorize_version(store, user, row, item)
                except HTTPException as error:
                    if error.status_code not in (403, 404, 409):
                        raise
                    continue
                locators.append({'agreement_id': row['id'], 'version': item['version']})
        return locators


async def respond(db, user, identity, body):
    row, _ = await _target(db, user, identity, body.version, responding=True)
    desired = 'accepted' if body.accept else 'declined'

    async def save(session):
        store = _SessionDB(db, session)
        agreement, version = await _target(store, user, identity, body.version, responding=True, writing=True)
        if not body.source_hash or version['source_hash'] != body.source_hash:
            raise HTTPException(409, 'Review this exact version before responding')
        answer = {'status': desired, 'version': body.version, 'effect_ready': False}
        if version['status'] == desired:
            return answer
        if version['status'] != 'pending':
            raise HTTPException(409, 'This agreement version has already been answered')
        if body.accept and body.version > 1 and version['effective_from'] < date.today().isoformat():
            raise HTTPException(409, 'The proposed start date has passed')
        fields = {'versions.$.status': desired, 'versions.$.responded_by': user['id'], 'versions.$.responded_at': tba.now()}
        if body.accept:
            pricing = tba.pricing_disclosure(version['price_cents'], version['currency'])
            if pricing != version['pricing_disclosure']:
                raise HTTPException(409, 'Review the current pricing disclosure')
            fields.update({'versions.$.accepted_by': user['id'], 'versions.$.accepted_source_hash': body.source_hash,
                           'versions.$.accepted_pricing_disclosure_hash': pricing['hash']})
        result = await store[COLLECTION].update_one(barn_filter(user, {
            'id': identity, 'revision': agreement['revision'], 'versions': {'$elemMatch': {
                'version': body.version, 'status': 'pending', 'payer_user_id': user['id'], 'source_hash': body.source_hash}}}),
            {'$set': fields, '$inc': {'revision': 1}})
        if result.modified_count != 1:
            raise HTTPException(409, 'Reload the current agreement')
        return answer

    return await transaction(db, user, row['trainer_user_id'], save)
