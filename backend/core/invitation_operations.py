"""One in-flight invitation per facility and normalized address.

A unique Mongo _id reserves the destination before an invitation or email is
created. Uncertain writes retain their slot; only a proven terminal invitation
allows a new operation. Historical invitation documents are not rewritten.
"""
import hashlib
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

COLLECTION = 'invitation_destination_claims'

# What an invitation route answers its sender with: never the token hash, and never whether the address already has
# an account (Reliability R1(b), lead 12 Nov 2026): not before acceptance (existing_user_id, still on rows written before
# then) and not after it (accepted_existing_user, which the accept step records for its own audit).
RESPONSE_PROJECTION = {'_id': 0, 'token_hash': 0, 'existing_user_id': 0, 'accepted_existing_user': 0}

# A claim whose invitation never appeared (its insert failed after the claim was written) is taken over once it is
# this old: younger, it may still be the write in flight, and keeps its slot (lead, 14 Nov 2026). Against the request:
# the invitation's insert follows the claim within the same request, and the Mongo client waits at most 30 seconds to
# select a server (Motor's default; core/db sets no other timeout). No socket timeout is set, so a write hung on a dead
# connection could in principle outlast ten minutes; then a takeover leaves two pending invitations from the same barn
# to the same address (a duplicate, never another barn's slot).
STALE_CLAIM = timedelta(minutes=10)


def _stale(previous, now):
    stamp = previous.get('reserved_at')
    if not stamp:
        return True                      # written before claims were stamped: never newer than this change
    try:
        when = datetime.fromisoformat(str(stamp))
    except ValueError:
        return False                     # unreadable: keep the slot
    return now - (when if when.tzinfo else when.replace(tzinfo=timezone.utc)) >= STALE_CLAIM


async def reserve(db, barn_id, email, invitation_id):
    key = hashlib.sha256((barn_id + '\0' + email.strip().lower()).encode()).hexdigest()
    now = datetime.now(timezone.utc)
    row = {'_id': key, 'barn_id': barn_id, 'invitation_id': invitation_id, 'reserved_at': now.isoformat()}
    try:
        await db[COLLECTION].insert_one(row)
        return
    except DuplicateKeyError:
        previous = await db[COLLECTION].find_one({'_id': key})
    prior = await db.invites.find_one({'id': previous['invitation_id'], 'barn_id': barn_id}, {'status': 1})
    never_appeared = prior is None and _stale(previous, now)
    if not never_appeared and (not prior or prior.get('status') not in {'revoked', 'accepted', 'expired'}):
        raise HTTPException(409, 'An invitation to this address is pending or awaiting a verified outcome. Review it before sending another.')
    result = await db[COLLECTION].update_one({'_id': key, 'invitation_id': previous['invitation_id']},
                                             {'$set': {'invitation_id': invitation_id, 'reserved_at': now.isoformat()}})
    if not result.matched_count:
        raise HTTPException(409, 'Another invitation is already being prepared for this address.')
