"""Coordinate the canonical rider/account association with contact authority.

This is a DB-only snapshot/majority transaction. It does not admit a new
message intent or establish an identity uniqueness constraint. Existing raw
and registered finance actions call this same writer; no sequential fallback.
"""
from fastapi import HTTPException
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import billing_access, rider_access, student_reach
from core.communication_commands import require_active
from core.finance_editor_commands import assert_source_record, proven_update
from core.student_contact_authority import Store, current_actor, fence, unique, unavailable
from core.tenancy import barn_filter, resolve_barn_id


async def set_account(db, actor, rider_id, account_id):
    if actor.get('role') not in rider_access.RIDER_MANAGE_ROLES:
        raise HTTPException(403, 'Only barn staff can link a rider to an account')
    barn_id = resolve_barn_id(actor)
    # A person withheld from a student gets the same 404 as for a rider row that isn't there (core/student_reach.py).
    withheld = await student_reach.withheld_from(db, user_id=actor.get('id'), unread=student_reach.RIDER_UNREAD)

    async def execute(session):
        store = Store(db, session)
        rider = await unique(store, 'riders', barn_filter(actor, {'id': rider_id}))
        if rider.get('id') != rider_id or withheld.holds_rider(rider):
            unavailable(404)
        # This ContextVar read never consumes the finance preflight baseline.
        # On a transaction retry the same reviewed source must still match.
        assert_source_record('riders', rider)
        authority = await current_actor(store, actor, barn_id, 'facility')
        principals = {(collection, row['_id']): (collection, row) for collection, row in authority}
        if account_id:
            if not await rider_access.adult_on_every_record(store, rider):
                raise HTTPException(409, "A minor rider is linked through a verified guardian, not a paying account. If the rider is an adult, correct their age or date of birth and their student profile so every record says adult.")
            account = await unique(store, 'users', barn_filter(actor, {'id': account_id}))
            if account.get('id') != account_id or account.get('role') not in billing_access.PAYER_ROLES or billing_access.is_minor_account(account):
                raise HTTPException(404, 'Choose an owner or parent account in this barn')
            require_active(account)
            principals[('users', account['_id'])] = ('users', account)
        old_id = rider.get('account_user_id')
        if isinstance(old_id, str) and old_id and old_id != account_id:
            prior = await store.users.find({'id': old_id}).to_list(2)
            if len(prior) > 1:
                unavailable()
            if prior:
                # Removal must remain possible for disabled/deleted old
                # accounts; fencing an extant old row needs no fresh grant.
                principals[('users', prior[0]['_id'])] = ('users', prior[0])
        for collection, row in principals.values():
            await fence(store, collection, row)
        query = {'_id': rider['_id'], **barn_filter(actor, {'id': rider_id}),
                 **{key: rider[key] if key in rider else {'$exists': False}
                    for key in ('age', 'birthdate', 'minor_status', 'account_user_id')}}
        changed = await store.riders.update_one(query, proven_update({'$set': {'account_user_id': account_id}}))
        if changed.matched_count != 1:
            raise HTTPException(409, 'Rider identity changed; review the current record.')
        return {'id': rider_id, 'account_user_id': account_id}

    try:
        async with await db.client.start_session() as session:
            return await session.with_transaction(execute, read_concern=ReadConcern('snapshot'),
                write_concern=WriteConcern('majority'), max_commit_time_ms=10000)
    except PyMongoError:
        raise HTTPException(503, {'code': 'rider_account_outcome_unknown',
            'message': 'This account change could not be confirmed. Keep the original action and review its receipt or current record; do not automatically submit another change.'}) from None
