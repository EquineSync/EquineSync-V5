"""FF-14-R010 (c): the person who pays for an agreement sees the lessons it was used on, while they pay.

The payer is the one the agreement's version in force today names, by their own acceptance of those exact terms, while
they are a current adult here, the agreement is active and its trainer and whom it serves still stand. A former or
proposed payer isn't one. The count and the uses are My Lessons' own (core/own_lessons), read for this one agreement.

Which lessons are named: those of a rider record the agreement covers that is adult on every record, or that My Lessons
shows this person. Paying alone never opens a minor's lesson times, or those of a rider whose age is unknown. Any other
covered record's uses are only added up, as on My Lessons.

``pays_for`` is the one rule for asking the lesson's trainer as the payer (core/lesson_questions): the control, the
send, the trainer's list and the answer all ask it."""
from fastapi import HTTPException

from core import barn_clock, lesson_allowance, lesson_questions, own_lessons, rider_access
from core import trainer_billing_authority as tba
from core.tenancy import barn_filter, resolve_barn_id

PRIVATE = {'Cache-Control': 'no-store, private'}
ALLOWANCE = 'contract:'   # how a page names an agreement's allowance (own_lessons.agreement_allowance)


async def _paid(db, user, agreement_id):
    """The agreement, its version in force, its program, the day and the barn's clock while ``user`` pays for it."""
    try:
        await tba.current_actor(db, user)
    except HTTPException:
        return None
    row = await db[tba.AGREEMENTS].find_one(barn_filter(user, {'id': agreement_id, 'status': 'active'}), {'_id': 0})
    if not row:
        return None
    day, zone = await own_lessons.allowance_day(db, user)
    version = own_lessons.version_in_force(row, day)
    if not version or version.get('payer_user_id') != user.get('id'):
        return None
    program = await own_lessons.agreement_program(db, user, row, version)
    return (row, version, program, day, zone) if program else None


async def _covered(db, user, version):
    """The current rider records the version serves: the rider it names, or every record of the student it names."""
    beneficiary = version['beneficiary']
    key = {'rider': 'id', 'student': 'student_profile_id'}.get(beneficiary['kind'])
    if not key:
        return []
    rows = await db.riders.find(barn_filter(user, {key: beneficiary['id']}), {'_id': 0}).to_list(None)
    return [row for row in rows if own_lessons._available(row)]


async def _readable(db, user, agreement_id):
    """What _paid found, with the ids of the riders whose lessons this payer may read by name; None when there are none."""
    found = await _paid(db, user, agreement_id)
    if not found or own_lessons.included_count(found[1]) is None:
        return None
    riders = await _covered(db, user, found[1])
    named = {row['id'] for row in riders if await rider_access.adult_on_every_record(db, row)}
    if len(named) < len(riders):
        try:
            followed = {row['id'] for row in await own_lessons.visible_riders(db, user)}
        except HTTPException:
            followed = set()   # someone My Lessons isn't for follows nobody there
        named |= followed & {row['id'] for row in riders}
    return (*found, named) if named else None


async def shown(db, user, agreement_id):
    """The agreement's allowance as its payer's page shows it now, with its version; None for anyone else."""
    if not lesson_allowance.on():
        return None
    found = await _readable(db, user, agreement_id)
    if not found:
        return None
    row, version, program, day, zone, named = found
    allowance = await own_lessons.agreement_allowance(db, user, row, version, program, min(named), day, zone)
    if not allowance:
        return None
    await own_lessons._name_used_lessons(db, user, [allowance], named)
    # Read again at the end: someone who stopped paying, or may no longer read this rider, while it was read gets nothing.
    if await _readable(db, user, agreement_id) != found:
        return None
    return {k: v for k, v in allowance.items() if k not in ('rider_id', 'source')}, version['version']


async def uses(db, user, agreement_id):
    found = await shown(db, user, agreement_id)
    if not found:
        raise HTTPException(404, 'Agreement unavailable', headers=PRIVATE)
    allowance, version = found
    await lesson_questions.mark_uses(db, user, [allowance])
    zone = await barn_clock.barn_zone(db, resolve_barn_id(user))
    return {'agreement_id': agreement_id, 'version': version, 'allowance': allowance,
            'barn_timezone': getattr(zone, 'key', None)}


async def pays_for(db, user, allowance_id, rider) -> bool:
    """Whether ``user`` pays today for the agreement this allowance is, and it covers this rider, an adult on every record."""
    if not isinstance(allowance_id, str) or not allowance_id.startswith(ALLOWANCE):
        return False
    found = await _paid(db, user, allowance_id[len(ALLOWANCE):])
    return bool(found and rider.get('id') in {row['id'] for row in await _covered(db, user, found[1])}
                and await rider_access.adult_on_every_record(db, rider))
