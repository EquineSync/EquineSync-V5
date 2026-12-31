"""Explicit trainer program/engagement authority; no legacy inference or payee writer."""
from datetime import date, datetime, timezone
import hashlib
import json
from uuid import uuid4
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from core import billing_responsibility as br, billing_access, training_features
from core.tenancy import barn_filter, resolve_barn_id
from core.minor_safety import WORKFLOW_PAYMENT, load_verified_guardian_linked_students, minor_status_for_student
from core.rider_access import adult_on_every_record, is_live_record
from core.lesson_coverage_safety import agreement_write

PROGRAMS = 'trainer_billing_programs'
AGREEMENTS = 'trainer_billing_agreements'
GRANTS = 'trainer_billing_action_grants'
RECEIPTS = 'trainer_billing_binding_receipts'
ACTIONS = frozenset({'read_issuer', 'draft_invoice', 'issue_invoice', 'manage_catalog', 'manage_recurring',
    'record_external_payment', 'approve_adjustment', 'approve_refund'})
BINDING_FIELDS = ('trainer_program_id', 'trainer_agreement_id', 'trainer_agreement_version')


def now():
    return datetime.now(timezone.utc).isoformat()


def program_bound(row):
    return bool(row.get('issuer_kind') == 'trainer_program' or any(row.get(k) is not None for k in BINDING_FIELDS))


def hold_program_invoice(row):
    if program_bound(row):
        raise HTTPException(409, 'Trainer program invoices require their separate payee adapter; this facility action is unavailable')


async def current_actor(db, user, *, fence_authority=False):
    billing_access.require_not_minor(user)
    actor = await br.require_adult(db, user, user.get('id'))
    if actor.get('role') != user.get('role'):
        raise HTTPException(409, 'Your operating role changed; refresh this context')
    barn = await db.barns.find_one({'id': resolve_barn_id(user)}, None if fence_authority else {'_id': 0, 'status': 1})
    if barn and barn.get('status') == 'disabled':
        raise HTTPException(403, 'Facility unavailable')
    if fence_authority:
        from core.student_contact_authority import fence
        await fence_withdrawal_party(db, actor)
        if barn:
            await fence(db, 'barns', barn)
    return actor


async def require_trainer(db, user):
    actor = await current_actor(db, user)
    if actor.get('role') != 'trainer':
        raise HTTPException(403, 'A current trainer account is required')
    return actor


async def program(db, user, program_id, *, fence_authority=False):
    await current_actor(db, user, fence_authority=fence_authority)
    row = await db[PROGRAMS].find_one(barn_filter(user, {'id': program_id, 'status': 'active'}), {'_id': 0})
    if not row:
        raise HTTPException(404, 'Program unavailable')
    owner = await br.require_adult(db, user, row['trainer_user_id'])
    if owner.get('role') != 'trainer':
        raise HTTPException(409, 'Program trainer authority is unavailable')
    return row


async def require_program_owner(db, user, program_id, *, fence_authority=False):
    row = await program(db, user, program_id, fence_authority=fence_authority)
    if row['trainer_user_id'] != user['id'] or user.get('role') != 'trainer':
        raise HTTPException(404, 'Program unavailable')
    return row


async def require_action(db, user, program_id, action):
    if action not in ACTIONS:
        raise HTTPException(403, 'That program action is not supported')
    row = await program(db, user, program_id)
    if row['trainer_user_id'] == user['id'] and user.get('role') == 'trainer':
        return row
    from core.barn_scope import is_barn_staff
    if not is_barn_staff(user):
        raise HTTPException(404, 'Program unavailable for this action')
    today = date.today().isoformat()
    grant = await db[GRANTS].find_one(barn_filter(user, {'program_id': program_id, 'grantee_user_id': user['id'],
        'status': 'active', 'actions': action, 'effective_from': {'$lte': today},
        '$or': [{'effective_through': None}, {'effective_through': {'$gte': today}}]}), {'_id': 0})
    if not grant:
        raise HTTPException(404, 'Program unavailable for this action')
    if (grant.get('program_version') != row.get('version') or grant.get('grantor_user_id') != row['trainer_user_id']
            or grant.get('source_reviewed_by') != row['trainer_user_id'] or not grant.get('source_reviewed_at')
            or not str(grant.get('source_reference') or '').strip()):
        raise HTTPException(409, 'Program delegation changed; review the current authority')
    return row


async def fence_withdrawal_party(store, party):
    """Bind the positive adult and facility membership used in this transaction."""
    from core import billing_age
    from core.student_contact_authority import fence, unique
    await fence(store, 'users', await unique(store, 'users', {'id': party['id']}))
    if party['home_barn_id'] != party['barn_id']:
        membership_id = party.get('active_membership_id')
        if not membership_id:
            raise HTTPException(409, 'The current facility membership needs review')
        membership = await unique(store, 'account_memberships', {'id': membership_id, 'user_id': party['id'],
                                  'membership_status': 'active', 'account_type': 'facility'})
        await fence(store, 'account_memberships', membership)
    # Eligibility already checked these mutable self records in this snapshot.
    # A correction to one must contend with the decision. The declaration is an immutable receipt.
    for collection, query in billing_age.self_age_queries(party).items():
        async for source in store[collection].find(query, {'_id': 1}):
            await fence(store, collection, source)


async def _subject_record(db, user, collection, identity, projection, *, current_guardian):
    query = barn_filter(user, {'id': identity})
    if current_guardian and collection == 'student_profiles':
        profiles = await db.student_profiles.find(query, projection).to_list(2)
        return profiles[0] if len(profiles) == 1 and is_live_record(profiles[0]) else None
    return await db[collection].find_one(query, projection)


async def subject(db, user, payer_id, kind, subject_id, *, current_guardian=False, fence_authority=False):
    payer = await br.require_adult(db, user, payer_id)
    collection = {'horse': 'horses', 'rider': 'riders', 'student': 'student_profiles'}[kind]
    projection = None if fence_authority else {'_id': 0}
    row = await _subject_record(db, user, collection, subject_id, projection, current_guardian=current_guardian)
    if not row or row.get('deleted_at') or row.get('status') in {'deleted', 'inactive', 'archived'}:
        raise HTTPException(409, 'The service beneficiary is unavailable')
    student = row if kind == 'student' else None
    if kind == 'rider':
        if current_guardian and not is_live_record(row):
            raise HTTPException(409, 'The service beneficiary is unavailable')
        if row.get('student_profile_id'):
            student = await _subject_record(db, user, 'student_profiles', row['student_profile_id'], projection,
                                            current_guardian=current_guardian)
            if not student:
                raise HTTPException(409, 'Review the rider identity before recording responsibility')
        elif not await adult_on_every_record(db, row):
            raise HTTPException(409, 'A minor or unknown-age rider needs a verified student and guardian link')
    guardian = None
    needs_guardian = student is not None and minor_status_for_student(student) != 'adult'
    if current_guardian and kind == 'rider' and student and not needs_guardian:
        needs_guardian = not await adult_on_every_record(db, row)
    if needs_guardian:
        links = await load_verified_guardian_linked_students(db, barn_id=resolve_barn_id(user),
            guardian_user_id=payer_id, authority_as_of=datetime.now(timezone.utc) if current_guardian else None,
            include_link_mongo_id=fence_authority, unrestricted_workflow=WORKFLOW_PAYMENT if current_guardian else None)
        guardian = next((link['guardian_link'] for link in links if link['student']['id'] == student['id']), None)
        if not guardian:
            raise HTTPException(409, 'The minor beneficiary requires a current verified guardian payer')
    if fence_authority:
        from core.student_contact_authority import fence
        await fence_withdrawal_party(db, payer)
        await fence(db, collection, row)
        if kind == 'rider' and student:
            await fence(db, 'student_profiles', student)
        if guardian:
            await fence(db, 'guardian_links', guardian)
    return row


def version_at(agreement, on):
    accepted = [v for v in agreement.get('versions', []) if v.get('status') == 'accepted' and v['effective_from'] <= on]
    selected = max(accepted, key=lambda v: (v['effective_from'], v['version'])) if accepted else None
    return selected if selected and (not selected.get('effective_through') or on <= selected['effective_through']) else None


async def resolve_binding(db, user, record, *, action, service_from, service_through=None):
    """Resolve both period ends; this is not an integrated effect writer."""
    try:
        start = date.fromisoformat(service_from).isoformat()
        end = date.fromisoformat(service_through or service_from).isoformat()
        if end < start:
            raise ValueError
    except (TypeError, ValueError):
        raise HTTPException(409, 'Review a valid service period') from None
    prog = await require_action(db, user, record.get('trainer_program_id'), action)
    agreement = await db[AGREEMENTS].find_one(barn_filter(user, {'id': record.get('trainer_agreement_id'),
        'program_id': prog['id'], 'status': 'active'}), {'_id': 0})
    first, last = version_at(agreement or {}, start), version_at(agreement or {}, end)
    if not first or not last or first['version'] != last['version'] or first['version'] != record.get('trainer_agreement_version'):
        raise HTTPException(409, 'The selected agreement version does not cover this whole service period')
    if record.get('owner_id') != first['payer_user_id'] or record.get('beneficiary') != first['beneficiary']:
        raise HTTPException(409, 'Payer or beneficiary differs from the accepted agreement')
    if first.get('accepted_by') != first['payer_user_id'] or first.get('accepted_source_hash') != first.get('source_hash'):
        raise HTTPException(409, 'The exact agreement terms lack verified adult acceptance')
    if action == 'issue_invoice': require_pricing_acceptance(first)
    beneficiary = first['beneficiary']
    await subject(db, user, first['payer_user_id'], beneficiary['kind'], beneficiary['id'])
    return {'program': prog, 'agreement_id': agreement['id'], 'version': first,
        'effect_ready': action == 'issue_invoice', 'effect_scope': 'exact_accepted_period_issuance_with_current_authority', 'payment_requires_separate_readiness': True}



def pricing_disclosure(price_cents, currency):
    from core import platform_service_fee as psf
    value = {'decision': '2026-10-14', 'price_basis': 'trainer_service_proceeds', 'currency': currency,
             'service_amount_cents': price_cents, 'quote': psf.pricing(psf.SURFACE_TRAINER_AGREEMENT_INVOICES, price_cents) if currency == 'USD' else None}
    value['hash'] = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return value


def require_pricing_acceptance(version):
    expected = pricing_disclosure(version['price_cents'], version['currency'])
    if version.get('pricing_disclosure') != expected or version.get('accepted_pricing_disclosure_hash') != expected['hash']:
        raise HTTPException(409, 'The accepted agreement needs explicit service amount and fee-inclusive price review before invoicing or payment')
    return expected


def request_key(user, request_id):
    return hashlib.sha256(f"{resolve_barn_id(user)}:{user['id']}:{request_id}".encode()).hexdigest()


async def receipt(db, user, request_id, *, operation='create_binding'):
    await require_trainer(db, user)
    row = await db[RECEIPTS].find_one({'_id': request_key(user, request_id), 'barn_id': resolve_barn_id(user),
        'actor_id': user['id']}, {'_id': 0, 'payload_hash': 0})
    if not row or row.get('operation', 'create_binding') != operation:
        raise HTTPException(404, 'Agreement request receipt not found')
    if row.get('operation') == 'withdraw_proposal':
        from core.trainer_agreement_changes import check_comparison_subject, recorded_withdrawal, reviewed_target
        try:
            agreement, version = await reviewed_target(db, user, row['agreement_id'], row['version'])
            compared = row.get('comparison_version')
            if compared is not None:
                original = next((v for v in agreement['versions'] if v['version'] == compared
                                 and v['status'] == 'accepted' and compared < version['version']), None)
                if not original:
                    raise HTTPException(409, 'Agreement receipt unavailable')
                await check_comparison_subject(db, user, version, original)
        except HTTPException as error:
            if error.status_code not in (403, 404, 409):
                raise
            raise HTTPException(error.status_code, 'Agreement receipt unavailable') from None
        if (agreement['program_id'] != row['program_id'] or not recorded_withdrawal(agreement, version)
                or version.get('withdrawal_request_key') != request_key(user, request_id)):
            raise HTTPException(409, 'The withdrawal receipt needs review')
        return {**row, 'effect_ready': False}
    # The agreement is the authoritative effect, not a possibly lost final
    # receipt update. This lookup performs zero writes.
    if row['state'] == 'processing':
        prog = await db[PROGRAMS].find_one(barn_filter(user, {'id': row['program_id'], 'status': 'active', 'trainer_user_id': user['id']}), {'_id': 0, 'id': 1})
        agreement = await db[AGREEMENTS].find_one(barn_filter(user, {'id': row['agreement_id'], 'program_id': row['program_id'],
            'versions.create_request_key': request_key(user, request_id)}), {'_id': 0, 'versions': 1})
        if prog and agreement and any(v.get('create_request_key') == request_key(user, request_id) and v['version'] == row['version'] for v in agreement['versions']):
            row['state'] = 'complete'
    return {**row, 'effect_ready': False}


async def create_binding(db, user, payload):
    if payload.get('program_id'):
        from core.trainer_program_commands import authority_lock
        await require_program_owner(db, user, payload['program_id'])
        async with authority_lock(db, user, payload['program_id'], action='propose_agreement'):
            return await _create_binding(db, user, payload)
    return await _create_binding(db, user, payload)


def _terms_hash(terms):
    return hashlib.sha256(json.dumps(terms, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _latest_accepted(agreement):
    return max((v for v in agreement['versions'] if v['status'] == 'accepted'),
               key=lambda v: (v['effective_from'], v['version']), default=None)


def _require_same_parties(agreement, terms):
    # A first proposal can be declined before the agreement has an accepted version.
    versions = agreement['versions']
    prior = _latest_accepted(agreement) or (versions[0] if versions else {})
    beneficiary = prior.get('beneficiary') or {}
    if (prior.get('payer_user_id') != terms['payer_user_id']
            or any(beneficiary.get(key) != terms['beneficiary'][key] for key in ('kind', 'id'))):
        # A 409 puts the form into receipt recovery. This validation precedes any claim.
        raise HTTPException(422, 'Start a new agreement to change the payer or beneficiary.')


def _resolve_amended_group_rate(terms, agreement):
    if 'group_lesson_quarters' in terms:
        if terms['group_lesson_quarters'] is None:
            del terms['group_lesson_quarters']  # private-only versions have no group rate
        return
    if not terms['allowance_count'] or terms['beneficiary']['kind'] not in ('rider', 'student'):
        return
    prior = _latest_accepted(agreement)
    if (not prior or 'group_lesson_quarters' not in prior or prior['beneficiary'] != terms['beneficiary']
            or prior['payer_user_id'] != terms['payer_user_id']):
        return
    rate = prior['group_lesson_quarters']
    if (type(rate) is not int or rate not in (1, 2) or not prior.get('source_hash')
            or prior.get('accepted_source_hash') != prior['source_hash'] or prior.get('accepted_by') != prior['payer_user_id']):
        raise HTTPException(409, 'Review the previous group lesson rate before proposing this amendment')
    terms['group_lesson_quarters'] = rate


async def _create_binding(db, user, payload):
    await require_trainer(db, user)
    raw = dict(payload)
    request_id = raw.pop('request_id')
    raw.pop('issuer_review_confirmed')
    raw['pricing_disclosure'] = pricing_disclosure(raw['price_cents'], raw['currency'])
    # Receipts identify the submitted request even when the amendment retains an accepted term.
    fingerprint = _terms_hash(raw)
    key = request_key(user, request_id)
    previous = await db[RECEIPTS].find_one({'_id': key})
    if previous:
        if previous.get('payload_hash') != fingerprint:
            raise HTTPException(409, 'This request already contains different agreement terms')
        return await receipt(db, user, request_id)
    beneficiary = raw['beneficiary']
    beneficiary_row = await subject(db, user, raw['payer_user_id'], beneficiary['kind'], beneficiary['id'])
    prog = await require_program_owner(db, user, raw['program_id']) if raw.get('program_id') else None
    agreement = None
    if raw.get('agreement_id'):
        agreement = await db[AGREEMENTS].find_one(barn_filter(user, {'id': raw['agreement_id'], 'program_id': (prog or {}).get('id'), 'status': 'active'}), {'_id': 0})
        if not agreement:
            raise HTTPException(404, 'Agreement unavailable')
        if raw['effective_from'] < date.today().isoformat():
            raise HTTPException(409, 'An amendment requires a current or future effective date; past corrections need separate review')
        if any(v['status'] == 'pending' for v in agreement['versions']):
            raise HTTPException(409, 'Resolve the pending version before proposing another')
        if any(v['status'] == 'accepted' and v['effective_from'] >= raw['effective_from'] for v in agreement['versions']):
            raise HTTPException(409, 'An amendment must begin after the previously accepted version')
        if training_features.enabled(training_features.AGREEMENT_CHANGES):
            _require_same_parties(agreement, raw)
        _resolve_amended_group_rate(raw, agreement)
    program_id = prog['id'] if prog else f'tbp_{key}'
    agreement_id = agreement['id'] if agreement else f'tba_{key}'
    number = len(agreement['versions']) + 1 if agreement else 1
    version = {k: raw[k] for k in ('payer_user_id', 'beneficiary', 'source_reference', 'source_version', 'reviewed_terms',
        'price_cents', 'currency', 'cadence', 'allowance_count', 'allowance_unit', 'allowance_period', 'effective_from', 'effective_through', 'pricing_disclosure')}
    version['proration_method'] = raw.get('proration_method', 'by_day')
    for term in ('custom_count', 'group_lesson_quarters'):
        if term in raw:
            version[term] = raw[term]
    version.update(version=number, status='pending', reviewed_by=user['id'], reviewed_at=now(), source_hash=_terms_hash(raw),
        beneficiary_name=beneficiary_row.get('name') or beneficiary_row.get('full_name') or beneficiary['id'],
        legal_signature_claim=False, evidence_kind='reviewed_source_and_separate_payer_acceptance', create_request_key=key)
    receipt_row = {'_id': key, 'barn_id': resolve_barn_id(user), 'actor_id': user['id'], 'request_id': request_id,
        'payload_hash': fingerprint, 'program_id': program_id, 'agreement_id': agreement_id, 'version': number,
        'state': 'processing', 'created_at': now()}
    try:
        await db[RECEIPTS].insert_one(receipt_row)
    except DuplicateKeyError:
        previous = await db[RECEIPTS].find_one({'_id': key})
        if not previous or previous.get('payload_hash') != fingerprint:
            raise HTTPException(409, 'Request outcome needs review; check its receipt') from None
        return await receipt(db, user, request_id)
    # A claimed command is never replayed. The complete proposal is one atomic
    # agreement write. Crashes before/after it are distinguishable by its key;
    # new programs remain inactive until that write is known to have completed.
    try:
        await require_trainer(db, user)
        if prog:
            await require_program_owner(db, user, prog['id'])
        await subject(db, user, raw['payer_user_id'], beneficiary['kind'], beneficiary['id'])
        if not prog:
            await db[PROGRAMS].insert_one({'_id': program_id, 'id': program_id, 'barn_id': resolve_barn_id(user),
                'trainer_user_id': user['id'], 'name': raw['program_name'], 'issuer_kind': 'trainer_program',
                'version': 1, 'status': 'pending_binding', 'created_at': now(), 'creation_basis': 'trainer_explicit_own_program_review'})
        if agreement:
            changed = await agreement_write(db, user, user['id'], 'update_one', {'_id': agreement_id, 'revision': agreement['revision'], 'status': 'active'},
                {'$push': {'versions': version}, '$inc': {'revision': 1}})
            if changed.matched_count != 1:
                await db[RECEIPTS].update_one({'_id': key, 'state': 'processing'}, {'$set': {'state': 'rejected', 'reason': 'Agreement changed before this proposal was recorded'}})
                raise HTTPException(409, 'Agreement changed; reload before proposing this amendment')
        else:
            await agreement_write(db, user, user['id'], 'insert_one', {'_id': agreement_id, 'id': agreement_id, 'barn_id': resolve_barn_id(user),
                'program_id': program_id, 'trainer_user_id': user['id'], 'status': 'active', 'revision': 1,
                'versions': [version], 'created_at': now()})
        if not prog:
            await db[PROGRAMS].update_one({'_id': program_id, 'status': 'pending_binding'}, {'$set': {'status': 'active'}})
        await db[RECEIPTS].update_one({'_id': key, 'state': 'processing'}, {'$set': {'state': 'complete'}})
    except HTTPException:
        raise
    except Exception as error:
        # No blind compensation or effect retry after an ambiguous write.
        raise HTTPException(409, 'Agreement outcome is unresolved; check the original request receipt') from error
    return await receipt(db, user, request_id)


async def respond(db, user, agreement_id, number, accept):
    await current_actor(db, user)
    agreement = await db[AGREEMENTS].find_one(barn_filter(user, {'id': agreement_id, 'status': 'active'}), {'_id': 0})
    version = next((v for v in (agreement or {}).get('versions', []) if v['version'] == number and v['payer_user_id'] == user['id']), None)
    if not version:
        raise HTTPException(404, 'Agreement unavailable')
    await program(db, user, agreement['program_id'])
    beneficiary = version['beneficiary']
    await subject(db, user, user['id'], beneficiary['kind'], beneficiary['id'])
    desired = 'accepted' if accept else 'declined'
    if version['status'] == desired:
        return {'status': desired, 'version': number, 'effect_ready': False}
    if version['status'] != 'pending':
        raise HTTPException(409, 'This agreement version has already been answered')
    if accept and number > 1 and version['effective_from'] < date.today().isoformat():
        # QR-103 (lead LQ3, 22 Nov 2026): a change is accepted only before it takes effect, so a late acceptance never
        # rewrites days already lived or extends an expired agreement. Creation holds amendments to the same date rule;
        # a first version may still record an arrangement already under way, as creation allows.
        raise HTTPException(409, "This change's start date has passed, so it can't be accepted now. "
                                 "Decline it, and the trainer can propose it again with a new date.")
    fields = {'versions.$[v].status': desired, 'versions.$[v].responded_at': now(), 'versions.$[v].responded_by': user['id']}
    if accept:
        expected = pricing_disclosure(version['price_cents'], version['currency'])
        if version.get('pricing_disclosure') != expected:
            raise HTTPException(409, 'Ask the trainer for a version that explicitly discloses its service amount and fee-inclusive price before accepting')
        fields['versions.$[v].accepted_pricing_disclosure_hash'] = expected['hash']
        fields.update({'versions.$[v].accepted_by': user['id'], 'versions.$[v].accepted_source_hash': version['source_hash']})
    from core.trainer_program_commands import authority_lock
    async with authority_lock(db, user, agreement['program_id'], action='respond_agreement'):
        result = await agreement_write(db, user, agreement['trainer_user_id'], 'update_one', {'_id': agreement_id, 'revision': agreement['revision'], 'status': 'active'},
            {'$set': fields, '$inc': {'revision': 1}}, array_filters=[{'v.version': number, 'v.status': 'pending'}])
        if not result.matched_count:
            raise HTTPException(409, 'Agreement changed; reload before responding')
        return {'status': desired, 'version': number, 'effect_ready': False}


async def workspace(db, user):
    await current_actor(db, user)
    owned = await db[PROGRAMS].find(barn_filter(user, {'trainer_user_id': user['id'], 'status': 'active'}), {'_id': 0}).to_list(length=None) if user.get('role') == 'trainer' else []
    accessible = list(owned)
    delegated = await db[GRANTS].find(barn_filter(user, {'grantee_user_id': user['id'], 'status': 'active', 'actions': 'read_issuer'}), {'_id': 0, 'program_id': 1}).to_list(length=500)
    for delegation in delegated:
        try:
            resolved = await require_action(db, user, delegation['program_id'], 'read_issuer')
            if not any(p['id'] == resolved['id'] for p in accessible):
                accessible.append({k: v for k, v in resolved.items() if k != 'authority_command'})
        except HTTPException: continue
    rows = await db[AGREEMENTS].find(barn_filter(user, {'$or': [{'program_id': {'$in': [p['id'] for p in accessible]}},
        {'versions.payer_user_id': user['id']}]}), {'_id': 0, 'versions.withdrawal_request_key': 0}).to_list(length=None)
    from core import trainer_agreement_changes
    visible = []
    accessible_ids = {p['id'] for p in accessible}
    for row in rows:
        try:
            prog = await program(db, user, row['program_id'])
        except HTTPException:
            continue
        payer_read = row['program_id'] not in accessible_ids
        versions = []
        if row.get('status') == 'active':
            for version in row['versions']:
                if payer_read and version['payer_user_id'] != user['id']:
                    continue
                try:
                    beneficiary = version['beneficiary']
                    await subject(db, user, version['payer_user_id'], beneficiary['kind'], beneficiary['id'],
                                  current_guardian=payer_read and version.get('status') == 'withdrawn')
                except HTTPException:
                    continue
                versions.append(version)
        # Revoked rows expose only status to their already known party; no
        # historical financial-disclosure entitlement is inferred.
        if versions or (row.get('status') == 'revoked' and not payer_read):
            item = {'id': row['id'], 'program_id': row['program_id'], 'program_name': prog['name'],
                    'status': row['status'], 'revision': row['revision'], 'versions': versions}
            if (trainer_agreement_changes.available() and user.get('role') == 'trainer'
                    and row.get('trainer_user_id') == prog['trainer_user_id'] == user['id']):
                item.update(await trainer_agreement_changes.offer(db, user, row, versions, date.today().isoformat()))
            if versions and trainer_agreement_changes.available():
                comparison = await trainer_agreement_changes.payer_comparison(
                    db, user, row, versions, date.today().isoformat())
                if comparison is not None:
                    item["amendment_comparison"] = comparison
                if row.get('trainer_user_id') == prog['trainer_user_id']:
                    from core.trainer_ending_review import payer_review
                    ending = await payer_review(db, user, row, versions)
                    if ending is not None:
                        item["ending_review"] = ending
            visible.append(item)
    rows = visible
    from core import lesson_allowance, training_features as tf
    candidates = await br.adult_members(db, user) if user.get('role') == 'trainer' else []
    beneficiaries = []
    if user.get('role') == 'trainer':
        for kind, collection in [('horse', 'horses'), ('rider', 'riders')]:
            found = await db[collection].find(barn_filter(user, {}), {'_id': 0, 'id': 1, 'name': 1, 'full_name': 1}).to_list(length=None)
            beneficiaries += [{'kind': kind, 'id': r['id'], 'name': r.get('name') or r.get('full_name') or r['id']} for r in found]
    return {'programs': accessible, 'agreements': rows, 'payers': [{k: p.get(k) for k in ('id', 'full_name', 'role')} for p in candidates],
        'beneficiaries': beneficiaries, 'can_operate': bool(accessible), 'can_review': user.get('role') == 'trainer', 'effect_ready': False,
        # FF-14-R002 (AQ6, AQ6a): the trainer's form offers a group rate only while one can be counted.
        'group_lesson_rates': lesson_allowance.on() and tf.enabled(tf.GROUP_LESSONS),
        'held_reason': 'Recording or accepting terms does not issue invoices or collect payment. Use a separately confirmed program action; payment requires current payer authority and trainer payout readiness.'}


async def can_discover_workspace(db, user):
    """A navigation hint for the current trainer or exact current adult party.

    This is deliberately separate from invoice read, issue and payment rights.
    The workspace rechecks the same authority before returning any terms.
    """
    from core.billing_age import eligible
    if not await eligible(db, user):
        return False
    try:
        await current_actor(db, user)
    except HTTPException:
        return False
    if user.get('role') == 'trainer':
        return True
    grants = await db[GRANTS].find(barn_filter(user, {'grantee_user_id': user['id'], 'status': 'active', 'actions': 'read_issuer'}), {'_id': 0, 'program_id': 1}).to_list(length=500)
    for grant in grants:
        try:
            await require_action(db, user, grant['program_id'], 'read_issuer')
            return True
        except HTTPException: continue
    from core.trainer_agreement_changes import recorded_withdrawal
    rows = await db[AGREEMENTS].find(barn_filter(user, {'status': 'active',
        'versions': {'$elemMatch': {'payer_user_id': user['id'], 'status': {'$in': ['pending', 'accepted', 'withdrawn']}}}}),
        {'_id': 0, 'program_id': 1, 'trainer_user_id': 1, 'versions': 1}).to_list(length=None)
    for row in rows:
        try:
            prog = await program(db, user, row['program_id'])
        except HTTPException:
            continue
        for version in row['versions']:
            if version['payer_user_id'] != user['id']:
                continue
            if version['status'] not in {'pending', 'accepted'}:
                if row.get('trainer_user_id') != prog['trainer_user_id'] or not recorded_withdrawal(row, version):
                    continue
            try:
                beneficiary = version['beneficiary']
                await subject(db, user, user['id'], beneficiary['kind'], beneficiary['id'],
                              current_guardian=version['status'] == 'withdrawn')
            except HTTPException:
                continue
            return True
    return False


async def legacy_review(db, user, *, after='', limit=50):
    await require_trainer(db, user)
    # Attribution selects a content-free review inventory, never authority.
    rows = await db.invoices.find(barn_filter(user, {'created_by_user_id': user['id'], 'id': {'$gt': after}}),
        {'_id': 0, 'id': 1, **{k: 1 for k in BINDING_FIELDS}, 'issuer_kind': 1}).sort('id', 1).to_list(length=limit + 1)
    return {'items': [{'invoice_id': r['id'], 'state': 'needs_review', 'reason': 'Explicit program, accepted agreement, beneficiary, service period and separate payee mapping required',
        'has_binding_fields': program_bound(r)} for r in rows[:limit]], 'next_after': rows[limit - 1]['id'] if len(rows) > limit else None,
        'automatic_mapping': False}


async def require_recovery_authority(db, user, context):
    await require_trainer(db, user)
    if any(context.get(k) is not None for k in ('subject_id', 'record_id', 'source_version')):
        raise HTTPException(422, 'Agreement draft creation does not accept an unreviewed record binding')
