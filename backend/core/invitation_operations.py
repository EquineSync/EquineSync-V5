"""One in-flight invitation per facility and normalized address.

A unique Mongo _id reserves the destination before an invitation or email is
created. Uncertain writes retain their slot; only a proven terminal invitation
allows a new operation. Historical invitation documents are not rewritten.
"""
import hashlib
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

COLLECTION = 'invitation_destination_claims'

# What an invitation route answers its sender with: never the token hash, and never whether the address already has
# an account (Reliability R1(b), lead 12 Nov 2026): not before acceptance (existing_user_id, still on rows written before
# then) and not after it (accepted_existing_user, which the accept step records for its own audit).
RESPONSE_PROJECTION = {'_id': 0, 'token_hash': 0, 'existing_user_id': 0, 'accepted_existing_user': 0,
                       'held_for_guardian': 0}   # C47 silent hold: never shown to the sender (core/invite_holds)

async def reserve(db, barn_id, email, invitation_id):
    key = hashlib.sha256((barn_id + '\0' + email.strip().lower()).encode()).hexdigest()
    row = {'_id': key, 'barn_id': barn_id, 'invitation_id': invitation_id}
    try:
        await db[COLLECTION].insert_one(row)
        return
    except DuplicateKeyError:
        previous = await db[COLLECTION].find_one({'_id': key})
    prior = await db.invites.find_one({'id': previous['invitation_id'], 'barn_id': barn_id}, {'status': 1})
    if not prior or prior.get('status') not in {'revoked', 'accepted', 'expired'}:
        raise HTTPException(409, 'An invitation to this address is pending or awaiting a verified outcome. Review it before sending another.')
    result = await db[COLLECTION].update_one({'_id': key, 'invitation_id': previous['invitation_id']}, {'$set': {'invitation_id': invitation_id}})
    if not result.matched_count:
        raise HTTPException(409, 'Another invitation is already being prepared for this address.')


# FF-04-R001: an acceptance's claim on the invitation (core/invite_acceptance) is never shown to the sender or the
# invitee. Added here, below, so the projection above keeps its own lines.
RESPONSE_PROJECTION['accept_claim'] = 0
