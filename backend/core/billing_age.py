"""Self-declared age eligibility for ordinary billing only.

The confirmation is not legal identity verification, a guardian relationship,
protected-participant eligibility, or financial authority. No date of birth or
date-of-birth hash is retained in the immutable evidence/command receipt.
"""
import hashlib
import math
from datetime import date, datetime, timezone

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core.active_barn import apply_active_barn
from core.billing_access import is_minor_account
from core.minor_safety import minor_status_from_birthdate, minor_status_for_student
from core.tenancy import resolve_barn_id

COLLECTION = 'billing_age_confirmations'
POLICY_ID = 'billing-age-self-declaration-v1'
CONFIRMING_ROLES = frozenset({'horse_owner', 'parent'})
UNAVAILABLE = {'disabled', 'deleted', 'suspended', 'revoked'}
PERSON_FIELDS = {'_id': 0, 'id': 1, 'role': 1, 'barn_id': 1, 'minor_status': 1,
                 'birthdate': 1, 'student_profile_id': 1, 'disabled': 1,
                 'status': 1, 'account_status': 1, 'role_status': 1}


def available(person):
    return bool(person and not person.get('disabled') and not any(
        str(person.get(field) or '').lower() in UNAVAILABLE
        for field in ('status', 'account_status', 'role_status')))


def evidence_key(person_id, barn_id):
    return hashlib.sha256(f'billing-age:{person_id}:{barn_id}'.encode()).hexdigest()


async def current_person(db, user, *, require_context=True):
    person = await db.users.find_one({'id': user.get('id')}, PERSON_FIELDS)
    if not available(person):
        raise HTTPException(403, 'Billing age eligibility is unavailable for this account')
    person['barn_id'] = resolve_barn_id(person)
    if require_context:
        try:
            await apply_active_barn(db, person, resolve_barn_id(user))
        except HTTPException:
            raise HTTPException(403, 'Billing age eligibility is unavailable in this context') from None
    return person


def self_age_queries(person):
    """Identity links used for ordinary billing age, excluding dependents and paying-account links."""
    self_fields = ('user_id', 'rider_user_id', 'minor_user_id', 'student_user_id')
    student_query = [{field: person['id']} for field in self_fields]
    if person.get('student_profile_id'):
        student_query.append({'id': person['student_profile_id']})
    return {'student_profiles': {'$or': student_query},
            'riders': {'$or': [{field: person['id']} for field in ('id', *self_fields)]}}


async def age_conflict(db, person, *, supplied_birthdate=None):
    queries = self_age_queries(person)
    records = [person]
    records += await db.student_profiles.find(queries['student_profiles'],
        {'_id': 0, 'minor_status': 1, 'birthdate': 1}).to_list(length=None)
    records += await db.riders.find(queries['riders'],
        {'_id': 0, 'minor_status': 1, 'birthdate': 1, 'age': 1}).to_list(length=None)
    for record in records:
        if is_minor_account(record):
            return True
        born = record.get('birthdate')
        if isinstance(born, str):
            born = born.strip()
        if born:
            if supplied_birthdate and str(born).strip()[:10] != supplied_birthdate:
                return True
        elif record.get('age') is not None:
            try:
                years = float(record['age'])
                if not math.isfinite(years) or years < 18 or years > 120:
                    return True
            except (TypeError, ValueError):
                return True
        elif record is not person and minor_status_for_student(record) != 'adult':
            return True
    return False


async def eligible(db, user, *, require_context=True):
    try:
        person = await current_person(db, user, require_context=require_context)
    except HTTPException:
        return False
    if await age_conflict(db, person):
        return False
    if person.get('minor_status') == 'adult':
        return True
    if require_context and person.get('role') not in CONFIRMING_ROLES:
        return False
    # Exact-record history can survive ended membership. Its caller supplies
    # the record's scope, never a new ordinary billing authority or role.
    evidence_barn = resolve_barn_id(person if require_context else user)
    row = await db[COLLECTION].find_one({'_id': evidence_key(person['id'], evidence_barn),
        'actor_id': person['id'], 'barn_id': evidence_barn,
        'policy_id': POLICY_ID, 'status': 'active', 'method': 'self_declared',
        'confirmed_role': {'$in': list(CONFIRMING_ROLES)},
        'declared_age_band': 'adult', 'accuracy_attested': True}, {'_id': 1})
    return bool(row)


async def readiness(db, user):
    base = {'eligible': False, 'can_confirm': False, 'evidence_method': None, 'policy_id': POLICY_ID}
    try:
        person = await current_person(db, user)
    except HTTPException:
        return {**base, 'status': 'unavailable', 'reason': 'Billing age eligibility is unavailable in this account context.'}
    if await age_conflict(db, person):
        return {**base, 'status': 'review_required', 'reason': 'Existing age information needs review before billing age eligibility can be confirmed.'}
    if person.get('minor_status') == 'adult':
        return {**base, 'status': 'eligible', 'eligible': True, 'evidence_method': 'established_adult', 'reason': 'Age eligibility is established; each billing action still requires its own authority.'}
    row = await db[COLLECTION].find_one({'_id': evidence_key(person['id'], resolve_barn_id(person))}, {'_id': 0})
    if row:
        if await eligible(db, person):
            return {**base, 'status': 'eligible', 'eligible': True, 'evidence_method': 'self_declared', 'reason': 'Your confirmed age declaration applies to ordinary billing only.'}
        return {**base, 'status': 'review_required', 'reason': 'The previous billing age declaration needs review.'}
    if person.get('role') not in CONFIRMING_ROLES:
        return {**base, 'status': 'unavailable', 'reason': 'This account cannot use the ordinary owner or guardian age-confirmation step.'}
    return {**base, 'status': 'confirmation_required', 'can_confirm': True,
            'reason': 'Confirm your own date of birth to establish age eligibility for ordinary billing.'}


async def receipt(db, user, request_id):
    person = await current_person(db, user)
    row = await db[COLLECTION].find_one({'_id': evidence_key(person['id'], resolve_barn_id(person)),
        'actor_id': person['id'], 'barn_id': resolve_barn_id(person), 'request_id': request_id}, {'_id': 0, 'request_id': 1})
    if not row:
        raise HTTPException(404, 'Billing age confirmation receipt not found')
    return {'state': 'completed', 'request_id': row['request_id'], 'eligibility': await readiness(db, user)}


async def _recorded_receipt(db, user, request_id):
    try:
        return await receipt(db, user, request_id)
    except HTTPException:
        # Evidence already exists. A concurrent access change must not turn
        # that durable write into a definitive "nothing was applied" refusal.
        raise HTTPException(503, 'The declaration was recorded, but its current status could not be verified. Check the original request receipt before submitting another confirmation.') from None


async def confirm(db, user, body):
    person = await current_person(db, user)
    if person.get('role') not in CONFIRMING_ROLES:
        raise HTTPException(403, 'Only this owner or guardian account can confirm its own billing age eligibility')
    if body['policy_id'] != POLICY_ID or body['confirm_accuracy'] is not True:
        raise HTTPException(422, 'Review and explicitly confirm the current billing age declaration')
    born = body['birthdate']
    try:
        if date.fromisoformat(born).isoformat() != born:
            raise ValueError()
    except (TypeError, ValueError):
        raise HTTPException(422, 'Enter a valid date of birth') from None
    if minor_status_from_birthdate(born) != 'adult':
        raise HTTPException(422, 'This date does not establish adult age eligibility for ordinary billing')
    if await age_conflict(db, person, supplied_birthdate=born):
        raise HTTPException(409, 'Existing age information needs review; no billing age declaration was applied')
    key = evidence_key(person['id'], resolve_barn_id(person))
    existing = await db[COLLECTION].find_one({'_id': key}, {'_id': 0})
    if existing:
        if existing.get('request_id') != body['request_id'] or existing.get('policy_id') != POLICY_ID or existing.get('status') != 'active':
            raise HTTPException(409, 'A billing age declaration already exists; review its current status')
        return await _recorded_receipt(db, person, body['request_id'])
    if person.get('minor_status') == 'adult':
        raise HTTPException(409, 'Age eligibility is already established; no new declaration is needed')
    # The evidence row IS the durable immutable audit/command receipt. The
    # semantic command is confirmed adult eligibility, not a DOB correction.
    row = {'_id': key, 'actor_id': person['id'], 'barn_id': resolve_barn_id(person),
           'request_id': body['request_id'], 'policy_id': POLICY_ID, 'status': 'active',
           'method': 'self_declared', 'source': 'authenticated_self_confirmed_birthdate',
           'confirmed_role': person['role'],
           'declared_age_band': 'adult', 'accuracy_attested': True,
           'event_type': 'billing.age_eligibility.self_confirmed',
           'recorded_at': datetime.now(timezone.utc).isoformat(),
           'authority_scope': 'ordinary_billing_age_only', 'identity_verification': False,
           'guardian_authority': False, 'financial_relationship_grant': False}
    try:
        await db[COLLECTION].insert_one(row)
    except DuplicateKeyError:
        return await confirm(db, user, body)
    return await _recorded_receipt(db, person, body['request_id'])
