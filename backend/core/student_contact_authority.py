"""Atomic canonical student-contact authority changes; no contact activation.

Every admitted callback is database-only. The existing student safeguarding
revision is a shared write fence; positive current actor/context rows are also
fenced. No transaction-unsupported sequential path exists.
"""
from datetime import datetime, timezone

from fastapi import HTTPException
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core.communication_commands import require_active
from core.message_recipients import current_facility_memberships

SERIAL = 'student_contact_authority_revision'


class Collection:
    def __init__(self, collection, session):
        self.collection, self.session = collection, session

    def __getattr__(self, name):
        method = getattr(self.collection, name)
        def bound(*args, **kwargs):
            return method(*args, **kwargs, session=self.session)
        return bound


class Store:
    _student_contact_transaction = True

    def __init__(self, db, session):
        self.db, self.session = db, session

    def __getitem__(self, name):
        return Collection(self.db[name], self.session)

    def __getattr__(self, name):
        return self[name]


def unavailable(status=409):
    raise HTTPException(status, 'This student authority changed. Review the current record before trying again.')


async def unique(db, collection, query):
    rows = await db[collection].find(query).to_list(2)
    if len(rows) != 1:
        unavailable(404)
    return rows[0]


async def fence(store, collection, row):
    """Fence an existing positive authority row inside the owning session."""
    from core.care_editor_commands import guarded_source
    guarded_source(collection, row)
    result = await store[collection].update_one({'_id': row['_id']}, {'$inc': {SERIAL: 1}})
    if result.matched_count != 1:
        unavailable()


async def current_actor(store, actor, barn_id, actor_scope):
    person = await unique(store, 'users', {'id': actor['id']})
    require_active(person)
    if actor_scope in {'guardian', 'own_account'}:
        # A guardian acts through their link; an invited rider acts for their
        # own existing account. The callback must bind the student and signer
        # in this session. Neither action requires membership in the new barn.
        return [('users', person)]
    if str(person.get('role_status') or 'active').lower() != 'active':
        unavailable(403)
    current = await current_facility_memberships(store, person, barn_id)
    matching = [m for m in current if m.get('role') == actor.get('role')]
    if not matching:
        unavailable(403)
    facility = await unique(store, 'barns', {'id': barn_id})
    if str(facility.get('status') or 'active').lower() in {'disabled', 'deleted', 'suspended', 'inactive'}:
        unavailable(403)
    rows = [('users', person), ('barns', facility)]
    stored = await store.account_memberships.find({'user_id': actor['id']}).to_list(101)
    if len(stored) > 100:
        unavailable()
    if stored:
        ids = {m.get('id') for m in matching}
        positive = [m for m in stored if m.get('id') in ids]
        if not positive:
            unavailable(403)
        rows.extend(('account_memberships', m) for m in positive)
    # Existing canonical compatibility membership is derived from this exact
    # user row only when no explicit rows exist; the user write fences it.
    return rows


async def mutate(db, *, actor, barn_id, student_id, apply, project_result=lambda result: result, actor_scope='facility'):
    """Stable inputs/IDs are prepared by callers before retryable execution.

    apply(store, original_student) must recheck its owning current authority
    and preserve the reviewed source. Audit/notification work follows commit.
    """
    from core import care_editor_commands as editors
    from core.access_editor_commands import proven_update
    stamp = datetime.now(timezone.utc).isoformat()

    async def execute(session):
        store = Store(db, session)
        student = await unique(store, 'student_profiles', {'id': student_id, 'barn_id': barn_id})
        editors.guarded_source('student_profiles', student)
        if actor_scope not in {'facility', 'guardian', 'own_account'}:
            unavailable()
        authority = await current_actor(store, actor, barn_id, actor_scope)
        for collection, row in authority:
            result = await db[collection].update_one({'_id': row['_id']}, {'$inc': {SERIAL: 1}}, session=session)
            if result.matched_count != 1:
                unavailable()
        result = await db.student_profiles.update_one({'_id': student['_id']}, {
            '$inc': {'guardian_safeguarding_version': 1}, '$set': {'updated_at': stamp}}, session=session)
        if result.matched_count != 1:
            unavailable()
        result = await apply(store, student)
        # The original command proof lives on a final canonical effect, not
        # an early preflight. Reading the reviewed baseline never consumes its
        # ContextVar entry, so a transaction retry cannot shed that baseline.
        proof_update = proven_update({'$set': {'updated_at': stamp}}, project_result(result))
        await db.student_profiles.update_one({'_id': student['_id']}, proof_update, session=session)
        return result

    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(execute, read_concern=ReadConcern('snapshot'),
                write_concern=WriteConcern('majority'), max_commit_time_ms=10000)
    except PyMongoError:
        raise HTTPException(503, {'code': 'student_authority_outcome_unknown',
            'message': 'The authority change could not be confirmed. Keep the original action and review its receipt or current record; do not automatically submit another change.'}) from None
