"""Nonfinancial, current-relationship lesson reads for participants and guardians.

This does not grant invoice access or expose billing records.
Only already recorded package credits and accepted contract allowances are shown.
"""
from datetime import date, datetime, timezone

from fastapi import HTTPException
from pymongo.errors import PyMongoError

from core import barn_clock, billing_responsibility as br, lesson_allowance, lesson_arena, lesson_outcome, package_terms, rider_access
from core.billing_projection import project_package_purchase
from core.minor_safety import (
    AUTHORITY_SCOPE_LESSON_PARTICIPATION, WORKFLOW_LESSON_READY,
    _link_failure_reason, load_verified_guardian_linked_students, minor_status_for_student,
)
from core.tenancy import barn_filter, resolve_barn_id
from core.trainer_billing_authority import version_at, subject

ROLES = frozenset({'parent', 'rider', 'horse_owner'})


def _available(row):
    return bool(row and not row.get('deleted_at') and row.get('status') not in {'deleted', 'inactive', 'archived'})


async def visible_riders(db, user):
    current = await br.member_in_context(db, user, user.get('id'))
    if current.get('role') not in ROLES or current.get('role') != user.get('role'):
        raise HTTPException(403, 'Your lesson workspace is unavailable in this context')
    barn = await db.barns.find_one({'id': resolve_barn_id(user)}, {'_id': 0, 'status': 1})
    if barn and barn.get('status') == 'disabled':
        raise HTTPException(403, 'Your lesson workspace is unavailable in this context')
    # Canonical candidates include the participant, an authorized guardian and
    # the existing adult account link. Staff-wide rider access is never used.
    candidates = await rider_access.riders_visible_to(db, current)
    own_students = await db.student_profiles.find(barn_filter(current, {'linked_user_id': current['id']}), {'_id': 0}).to_list(None)
    students = {s['id'] for s in own_students if _available(s)}
    if current.get('student_profile_id'):
        own = await db.student_profiles.find_one(barn_filter(current, {'id': current['student_profile_id']}), {'_id': 0})
        if _available(own) and own.get('linked_user_id') in (None, current['id']):
            students.add(own['id'])
    for pair in await load_verified_guardian_linked_students(db, barn_id=resolve_barn_id(current), guardian_user_id=current['id']):
        student, link = pair['student'], pair['guardian_link']
        # Read authority uses the same central link restrictions, not a new
        # booking consent. A seeded/old relationship alone does not override a
        # suspension, expiry, dispute or scope restriction.
        if (_available(student) and minor_status_for_student(student) != 'adult'
                and link.get('consent_status') == 'granted'
                and not _link_failure_reason(link, student=student, barn_id=resolve_barn_id(current),
                    workflow=WORKFLOW_LESSON_READY, required_scope=AUTHORITY_SCOPE_LESSON_PARTICIPATION,
                    as_of=datetime.now(timezone.utc))):
            students.add(student['id'])
    out = []
    for r in candidates:
        if not _available(r):
            continue
        if r.get('student_profile_id') in students:
            out.append(r)
        elif r.get('account_user_id') == current['id'] and await rider_access.adult_on_every_record(db, r):
            # A minor is never reached through the paying-account link, even
            # when the rider row wrongly says adult (27 Oct 2026).
            out.append(r)
    return out


async def _trainer_current(db, user, trainer_id):
    from core.barn_members import members
    try:
        await br.require_adult(db, user, trainer_id)
    except HTTPException:
        return False
    return trainer_id in await members(db, resolve_barn_id(user), {'trainer'}, only=[trainer_id])


def _count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


# FF-15-R010 (lead, 3 Nov): the one family projection of a lesson, for GET /my-lessons and a family's GET /lessons,
# so the two cannot drift. An explicit allowlist: no cancellation or safety-stop reason, trainer or completion notes,
# guardian tokens or scope references, package ids or credit counts, request stamps or command proofs.
# actual_horse_id stays (FF-15-R005): a family knows which horse their rider was on.
FAMILY_LESSON_FIELDS = ('id', 'rider_id', 'start_time', 'duration_min', 'trainer_name', 'horse_name', 'actual_horse_id', 'location_name')


def family_status(row) -> str:
    return 'cancelled' if row.get('cancelled') or row.get('status') == 'cancelled' else 'completed' if row.get('completed') else 'scheduled'


def with_offset(value, zone):
    """A start stored with no offset is the barn's wall clock, so a family's screen is told which instant that is.
    A date alone stays as stored: it is not a time, and readers tell a person they could not read one."""
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return value
    if moment.tzinfo or len(value) <= 10:
        return value
    return moment.replace(tzinfo=zone).isoformat()


async def family_lessons(db, user, rows):
    from core import lesson_openings, lesson_group_vacancies as vacancies, package_late_cancel
    groups_visible = lesson_openings._group_on()
    group_rules = vacancies.available()
    rows = [row for row in rows if not row.get('deleted_at')]
    zone = await barn_clock.barn_zone(db, resolve_barn_id(user))
    # An arena move changes the Facilities booking, not the lesson (FF-15-R007).
    arenas = await lesson_arena.booked_arenas(db, resolve_barn_id(user), rows)
    return [{k: row.get(k) for k in FAMILY_LESSON_FIELDS}
            | ({'group': True} if groups_visible and vacancies.is_group(row) else {})
            | ({'group_cancel_policy': 'waitlist' if row.get('group_waitlist_entry_id') else 'direct'}
               if group_rules and vacancies.is_group(row) else {})
            # FF-14-R007-b: a late cancel of this lesson uses what the lesson would have used, so the family is told:
            # an agreement's unit while allowances count (FF-14-R002), and a package credit too while packages are on.
            | ({'late_cancel_counts': True} if lesson_allowance.counts(row) else {})
            | ({'late_cancel_credits': True} if package_late_cancel.counts(row) else {})
            | dict(zip(('location_name', 'location_source'), lesson_arena.location(row, arenas, row.get('location_name'))))
            | {'start_time': with_offset(row.get('start_time'), zone), 'status': family_status(row), 'completed': bool(row.get('completed')),
               # FF-15-R010 slice 4 (lead, 3 Nov): the booking state (a stop shows "stopped", never why) and attendance.
               'outcome': lesson_outcome.family_outcome(row)}
            for row in rows]


async def family_lesson_rows(db, user, riders):
    """A family's lessons, for GET /my-lessons and a family's GET /lessons: only the riders visible_riders allows
    (the current role, granted consent, a current in-scope guardian link, an available record), the shared
    projection in start order, and the visibility fence again after the reads."""
    rider_ids = [r['id'] for r in riders]
    if not rider_ids:
        return []
    lessons = await db.lessons.find(barn_filter(user, {'rider_id': {'$in': rider_ids}}), {'_id': 0}).sort('start_time', 1).to_list(None)
    rows = await family_lessons(db, user, lessons)
    allowed = {r['id'] for r in await visible_riders(db, user)}
    return [row for row in rows if row['rider_id'] in allowed]


async def workspace(db, user):
    riders = await visible_riders(db, user)
    rider_ids = [r['id'] for r in riders]
    if not rider_ids:
        return {'riders': [], 'lessons': [], 'allowances': []}
    # Each projection is an explicit allowlist; notes, payment amounts, payer
    # identities, invoice references and provider identifiers never leave here.
    lesson_rows = await family_lesson_rows(db, user, riders)
    allowances = []
    purchases = await db.trainer_package_purchases.find(barn_filter(user, {'rider_id': {'$in': rider_ids}, 'status': {'$in': ['active', 'depleted']}}), {'_id': 0}).to_list(None)
    for row in purchases:
        projection = project_package_purchase(row)
        if projection['hold'] or not await _trainer_current(db, user, row.get('trainer_user_id')):
            continue
        latest = await db.trainer_package_purchases.find_one(barn_filter(user, {'id': row['id']}), {'_id': 0})
        if latest != row:
            continue  # refund, settlement or credit use changed during review
        allowances.append({'id': 'package:' + row['id'], 'rider_id': row['rider_id'], 'kind': 'package_credits',
            'label': row.get('package_name') or 'Lesson package', 'total': row['lesson_credits_total'],
            'remaining': projection['available_credits'],
            # FF-14-R006: when the credits expire, as the buyer accepted; None means never, and so does
            # terms not in force (bought while credit expiry was off, or it is off now).
            'expires_at': row.get('credit_expires_at') if package_terms.in_force(row) else None,
            'expired': not package_terms.usable_for(row, None)})  # always usable when not in force
    student_riders = {r['student_profile_id']: r['id'] for r in riders if r.get('student_profile_id')}
    agreements = await db.trainer_billing_agreements.find(barn_filter(user, {'status': 'active', '$or': [
        {'versions': {'$elemMatch': {'beneficiary.kind': 'rider', 'beneficiary.id': {'$in': rider_ids}}}},
        {'versions': {'$elemMatch': {'beneficiary.kind': 'student', 'beneficiary.id': {'$in': list(student_riders)}}}}
    ]}), {'_id': 0}).to_list(None)
    zone = None
    if agreements and lesson_allowance.on():
        try:
            zone = await lesson_allowance.allowance_zone(db, user)
        except PyMongoError:
            pass  # Keep the existing terms view when the allowance clock is unavailable.
    day = datetime.now(timezone.utc).astimezone(zone).date() if zone else date.today()
    today = day.isoformat()
    for row in agreements:
        try:
            version = version_at(row, today)
        except (KeyError, TypeError, ValueError):
            continue  # incomplete legacy terms cannot support an allowance claim
        if not version or version.get('accepted_source_hash') != version.get('source_hash') or not version.get('source_hash'):
            continue
        beneficiary = version.get('beneficiary') or {}
        rid = beneficiary.get('id') if beneficiary.get('kind') == 'rider' else student_riders.get(beneficiary.get('id')) if beneficiary.get('kind') == 'student' else None
        count = _count(version.get('allowance_count'))
        if rid not in rider_ids or count is None or count == 0 or version.get('allowance_period') not in {'weekly', 'monthly', 'contract_term'}:
            continue
        program = await db.trainer_billing_programs.find_one(barn_filter(user, {'id': row.get('program_id'), 'status': 'active'}), {'_id': 0})
        if not program or not await _trainer_current(db, user, program.get('trainer_user_id')):
            continue
        if row.get('trainer_user_id') != program.get('trainer_user_id') or version.get('accepted_by') != version.get('payer_user_id'):
            continue
        try:
            await subject(db, user, version['payer_user_id'], beneficiary['kind'], beneficiary['id'])
        except HTTPException:
            continue
        period = await lesson_allowance.current_period(db, user, row, version, day, zone) if zone else None
        latest = await db.trainer_billing_agreements.find_one(barn_filter(user, {'id': row['id'], 'status': 'active'}), {'_id': 0})
        if latest != row:
            continue  # terms changed while their current parties were checked
        allowances.append({'id': 'contract:' + row['id'], 'rider_id': rid, 'kind': 'contract_allowance',
            'label': program.get('name') or 'Training agreement', 'count': count, 'unit': version.get('allowance_unit') or 'lessons',
            'period': version['allowance_period'], 'effective_from': version.get('effective_from'),
            'effective_through': version.get('effective_through'), **({'current_period': period} if period else {})})
    # A relationship revoked while these reads were pending cannot release old
    # data. This is a read fence, not a transaction or mutation authorization.
    allowed = {r['id'] for r in await visible_riders(db, user)}
    return {'riders': [{'id': r['id'], 'name': r.get('full_name') or 'Rider'} for r in riders if r['id'] in allowed],
        'lessons': [r for r in lesson_rows if r['rider_id'] in allowed],
        'allowances': [r for r in allowances if r['rider_id'] in allowed]}
