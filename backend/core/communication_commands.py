"""Stable online communications intents. Receipts contain no message bodies."""
import hashlib
import json
import re
from datetime import datetime, timezone
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from core.tenancy import resolve_barn_id

# FF-31-R002 PR A (a send with files; core.provider_messaging): the refusal code of a send whose outcome could not be
# confirmed, which leaves its command pending, and the codes of a send known to have stored nothing (not sent, or a
# file busy), whose command is declined with that reason so its receipt says so.
OUTCOME_UNKNOWN = 'message_send_unknown'
OUTCOME_NOT_SENT = 'message_not_sent'
OUTCOME_BUSY = 'attachment_busy'
NOT_STORED = frozenset({OUTCOME_NOT_SENT, OUTCOME_BUSY})
NOT_STORED_RECEIPT = "This send didn't go through and nothing was stored. Send it again when you're ready."
# Time for recording such a decline: the send's own transaction may still be open on the server, holding the
# command's row (the commit was never reached and the abort couldn't reach the server), or the database be gone.
NOT_STORED_WRITE_SECONDS = 2.0
# The request's own wait for that write: a little longer, so the driver's limit ends the write on the server (freeing
# Motor's worker thread) and this one only covers a call still waiting for a free thread.
NOT_STORED_WAIT_SECONDS = NOT_STORED_WRITE_SECONDS + 1.0
# A decline made in the background (one that couldn't land at once, or the decline after a cancelled request) is tried
# again, after these pauses (the last one repeated), until it lands or DECLINE_LATER_SECONDS have passed: past the
# server's ending of the send's own open transaction (its 60 s lifetime, found by a periodic check) and a brief outage.
# Each try is bounded by the driver (pymongo.timeout), within what is left of that time, so one blocked behind that
# transaction never holds a Motor worker thread for long; one still queued for a thread when its time is spent fails as
# soon as it runs.
DECLINE_TRY_SECONDS = 5.0
DECLINE_PAUSES = (1.0, 2.0, 4.0, 8.0, 15.0)
DECLINE_LATER_SECONDS = 150.0


def require_active(user):
    if not user.get('id') or user.get('disabled') or any(str(user.get(k) or '').strip().lower() in {'disabled', 'deleted', 'suspended'} for k in ('status', 'account_status')):
        raise HTTPException(403, 'This communication context is unavailable.')


def request_key(user, request_id, action):
    require_active(user)
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{6,128}", request_id):
        raise HTTPException(422, "request_id must be a stable identifier of 6 to 128 characters")
    return hashlib.sha256(json.dumps([resolve_barn_id(user), user['id'], action, request_id]).encode()).hexdigest()


def fingerprint(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


def receipt(user, request_id, action, body, resource_id, version=None):
    return {'key': request_key(user, request_id, action), 'request_id': request_id, 'actor_id': user['id'],
            'action': action, 'source_version': version, 'fingerprint': fingerprint(body), 'resource_id': resource_id}


def existing_receipt(row, user, request_id, action, body=None):
    key = request_key(user, request_id, action)
    found = next((r for r in row.get('recovery_receipts', []) if r.get('key') == key), None)
    if found and body is not None and found['fingerprint'] != fingerprint(body):
        raise HTTPException(409, 'This request identifier belongs to different input')
    return found


async def send_message_once(db, user, body, request, *, new_id, compose):
    request_id = body.pop('request_id', None)
    if not request_id:
        return await compose(db, user, body, request, new_id=new_id)
    key = request_key(user, request_id, 'message')
    # FF-31-R012 PR 2: the claim also records when it was made and which files the body asks for, so a send left
    # pending can be settled from what is stored once no try of it can still finish (``settle_from_store``).
    claim = {'_id': key, 'barn_id': resolve_barn_id(user), 'actor_id': user['id'], 'fingerprint': fingerprint(body),
             'state': 'pending', 'claimed_at': _utc_now().isoformat(), 'attachment_ids': _asked_files(body)}
    try:
        await db.message_send_commands.insert_one(dict(claim))
    except DuplicateKeyError:
        existing = await db.message_send_commands.find_one({'_id': key})
        if not existing or existing.get('fingerprint') != claim['fingerprint']:
            raise HTTPException(409, 'This request identifier belongs to different input')
        sent = await _stored_message(db, user, key, {'_id': 0})
        # The same send, retried: a pending command old enough is settled from what is stored. It never sends again.
        if await settle_from_store(db, user, existing, sent) and not sent:
            # A try may have stored its message meanwhile: its command is then completed, and this answers it.
            sent = await _stored_message(db, user, key, {'_id': 0})
        if sent:
            from core.minor_communication import message_response_projection
            from core import attachment_scan
            return message_response_projection(await attachment_scan.clean_attachments_of(db, sent), viewer_id=user.get('id'))
        raise HTTPException(409, {'code': 'command_pending', 'message': 'This send has already been attempted. Check its receipt; it will not be sent again.'})
    try:
        # Internal command identity is stamped only after the current guardian
        # and recipient gates, before insertion. No guardian consent is cached.
        result = await compose(db, user, {**body, 'send_command_key': key}, request, new_id=new_id)
        # FF-31-R012 PR 2: only a command still pending (compose_message has already completed it with its message,
        # in the same transaction); one settled meanwhile is never moved.
        await db.message_send_commands.update_one({'_id': key, 'state': 'pending'}, {'$set': {'state': 'completed', 'resource_id': result['id']}})
        return result
    except HTTPException as error:
        code = error.detail.get('code') if isinstance(error.detail, dict) else None
        if code == OUTCOME_UNKNOWN:
            raise  # FF-31-R002 PR A: the message may have been stored, so the command stays pending, never "declined"
        rejected = {'state': 'rejected', 'status_code': error.status_code}
        if isinstance(code, str) and code in NOT_STORED:
            rejected['reason'] = 'not_stored'
            await _decline_not_stored(db, key, rejected)
            raise
        # FF-31-R012 PR 2 (Q6): pending-only, as the completion is: a command already settled keeps its ending.
        await db.message_send_commands.update_one({'_id': key, 'state': 'pending'}, {'$set': rejected})
        raise


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _asked_files(body):
    """The files a send's body asks for, as compose_message reads them: sorted, each once."""
    return sorted({str(a) for a in (body.get('attachment_ids') or []) if a})


async def _stored_message(db, user, key, projection):
    """The message stored with this command's key, by this sender, in this barn."""
    return await db.messages.find_one({'send_command_key': key, 'from_user_id': user['id'], 'barn_id': resolve_barn_id(user)}, projection)


def _past_the_window(claimed_at) -> bool:
    """Whether a claim was made more than DECLINE_LATER_SECONDS ago. A claim with no readable time (one made before
    FF-31-R012 PR 2 recorded it) is never guessed at."""
    if not isinstance(claimed_at, str):
        return False
    try:
        at = datetime.fromisoformat(claimed_at)
    except ValueError:
        return False
    return at.tzinfo is not None and (_utc_now() - at).total_seconds() > DECLINE_LATER_SECONDS


async def settle_from_store(db, user, claim, sent=None) -> bool:
    """FF-31-R012 PR 2 (``send_receipt_reconcile``): settle a send left pending from what is stored, once it was claimed
    more than DECLINE_LATER_SECONDS ago. Called only when its receipt is read or the same send is retried, never at
    startup or as a sweep; it never sends, resends, notifies or audits.

    * Its message is stored (this sender, this barn): the command is completed with it.
    * No message, and every file the claim asked for is free and this sender's own: the command is declined as not
      stored, so its receipt says nothing was stored and the draft (and its files) can be sent again.
    * Anything else stays pending ("The send outcome is not yet confirmed."): a file bound elsewhere, gone or another
      uploader's, or a claim with no recorded time or files.

    Both writes match only a command still pending. Every send with a command stores its message and completes its
    command in one transaction whose completion is pending-only too (core.provider_messaging), so a late try and this
    settle can't both win. Each write is bounded as the not-stored decline is: one that can't land in time (a try's
    transaction may still hold the command's row) leaves the send pending. ``sent`` is the stored message if the
    caller has read it. Returns whether it wrote."""
    if claim.get('state') != 'pending' or not _past_the_window(claim.get('claimed_at')):
        return False
    key = claim['_id']
    if sent is None:
        sent = await _stored_message(db, user, key, {'id': 1})
    if sent:
        return await _settle_write(db, key, {'state': 'completed', 'resource_id': sent['id']})
    files = claim.get('attachment_ids')
    if not isinstance(files, list):
        return False
    if files:
        free = await db.message_attachments.count_documents(
            {'id': {'$in': files}, 'uploader_user_id': user['id'], 'message_id': None})
        if free != len(set(files)):
            return False
    return await _settle_write(db, key, {'state': 'rejected', 'reason': 'not_stored'})


async def _settle_write(db, key, changes) -> bool:
    """One settling write, pending-only, within NOT_STORED_WRITE_SECONDS (the driver's limit, and the request's own
    wait). False, with the send left pending, when it can't land in time; a failure is logged by class only."""
    import asyncio
    import logging
    import pymongo
    from pymongo.errors import PyMongoError
    try:
        with pymongo.timeout(NOT_STORED_WRITE_SECONDS):
            await asyncio.wait_for(db.message_send_commands.update_one({'_id': key, 'state': 'pending'}, {'$set': changes}),
                                   NOT_STORED_WAIT_SECONDS)
    except (PyMongoError, asyncio.TimeoutError) as exc:
        logging.getLogger(__name__).warning("send command %s not settled: %s; left pending", key[:12], type(exc).__name__)
        return False
    return True


async def _decline_not_stored(db, key, rejected):
    """FF-31-R002 PR A: decline a send known to have stored nothing, within NOT_STORED_WRITE_SECONDS and only while it
    is still pending. Both the driver's call and the request's wait for it are bounded (the call can also wait for a
    free Motor worker thread), so the refusal is answered at once. A decline that can't land in time (the send's own
    transaction may still be open on the server, holding the command's row) is made again in the background, as after
    a cancelled request (``_decline_later``: tried again for up to DECLINE_LATER_SECONDS, after which the command
    may stay pending), so it lands once the server has ended that transaction. So is one whose request is cancelled while
    it waits (a call still queued for a worker thread never runs once cancelled), and the cancellation then goes on.
    Either write can only move a command still pending, and a failure is logged by class only."""
    import asyncio
    import pymongo
    from pymongo.errors import PyMongoError
    try:
        with pymongo.timeout(NOT_STORED_WRITE_SECONDS):
            await asyncio.wait_for(
                db.message_send_commands.update_one({'_id': key, 'state': 'pending'}, {'$set': rejected}),
                NOT_STORED_WAIT_SECONDS)
    except (PyMongoError, asyncio.TimeoutError) as exc:
        _decline_in_the_background(db, key, rejected, type(exc).__name__)
        if _cancelled_meanwhile():  # the request was cancelled as the write failed (3.11's wait_for drops it)
            raise asyncio.CancelledError() from None
    except asyncio.CancelledError:
        _decline_in_the_background(db, key, rejected, 'request cancelled')
        raise
    else:
        if _cancelled_meanwhile():  # the decline landed as the request was cancelled (3.11's wait_for drops it)
            raise asyncio.CancelledError()


def _cancelled_meanwhile() -> bool:
    """Whether this task was cancelled while its last operation finished. On Python 3.11 ``asyncio.wait_for`` then
    raises that operation's own outcome (here, its error) and drops the cancellation, which ``Task.cancelling()``
    still counts."""
    import asyncio
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def _decline_in_the_background(db, key, rejected, why):
    import asyncio
    import logging
    logging.getLogger(__name__).warning("send command %s not declined as not stored yet: %s; declining it in the "
                                        "background", key[:12], why)
    from core import provider_messaging  # call time: provider_messaging imports this module
    provider_messaging._hold(asyncio.ensure_future(_decline_later(db, key, rejected)))


def _now() -> float:
    import time
    return time.monotonic()


async def _pause(seconds: float) -> None:
    import asyncio
    await asyncio.sleep(seconds)


async def _decline_later(db, key, rejected):
    """A decline of a send known to have stored nothing, made in the background (held, and drained at shutdown): one
    that couldn't land at once, or the decline after a cancelled request. Each try runs within DECLINE_TRY_SECONDS, or
    what is left of DECLINE_LATER_SECONDS if less (the driver's limit, and the wait 1 s past it), and a try that fails
    is made again after a pause, until one lands (or finds the command no longer pending), or DECLINE_LATER_SECONDS
    are spent or one more pause would pass them. The command may then stay pending, never shown as sent; that is
    logged by class only."""
    import asyncio
    import logging
    import pymongo
    from pymongo.errors import PyMongoError
    log = logging.getLogger(__name__)
    give_up_at, tries, failed = _now() + DECLINE_LATER_SECONDS, 0, None
    try:
        while True:
            limit = min(DECLINE_TRY_SECONDS, max(give_up_at - _now(), 0.001))
            try:
                with pymongo.timeout(limit):
                    # The wait is bounded too (1 s past the driver's limit, which ends a call on the server first), so
                    # a try still queued for a worker thread can't outlive the decline's time.
                    await asyncio.wait_for(
                        db.message_send_commands.update_one({'_id': key, 'state': 'pending'}, {'$set': rejected}),
                        limit + 1.0)
                return
            except (PyMongoError, asyncio.TimeoutError) as exc:
                if _cancelled_meanwhile():  # shutdown's drain cancelled it as the write failed: stop, don't try again
                    raise asyncio.CancelledError() from None
                pause = DECLINE_PAUSES[min(tries, len(DECLINE_PAUSES) - 1)]
                tries, failed = tries + 1, type(exc).__name__
            if _now() + pause >= give_up_at:
                break
            await _pause(pause)
            if _now() >= give_up_at:  # the pause itself overran the decline's time
                break
        # The last try may still land (one that ran out in flight, or whose answer was lost), only while pending.
        log.warning("send command %s: its decline as not stored wasn't confirmed after %d tries: %s; it may stay "
                    "pending", key[:12], tries, failed)
    except asyncio.CancelledError:
        # Shutdown's drain: a try in flight may still land (only while the command is pending), so this isn't known.
        log.warning("send command %s: its decline as not stored was cancelled, not confirmed; it may stay pending",
                    key[:12])
        raise


async def message_receipt(db, user, request_id):
    key = request_key(user, request_id, 'message')
    sent = await _stored_message(db, user, key, {'id': 1})
    claim = await db.message_send_commands.find_one({'_id': key, 'actor_id': user['id'], 'barn_id': resolve_barn_id(user)})
    if claim and await settle_from_store(db, user, claim, sent):
        # As the settle left it, or as a try that finished first did.
        claim = await db.message_send_commands.find_one({'_id': key, 'actor_id': user['id'], 'barn_id': resolve_barn_id(user)})
        sent = sent or await _stored_message(db, user, key, {'id': 1})
    if sent:
        return {'state': 'completed', 'result': {'id': sent['id']}}
    if not claim:
        raise HTTPException(404, 'Receipt not found')
    if claim['state'] == 'rejected' and claim.get('reason') == 'not_stored':
        return {'state': 'rejected', 'message': NOT_STORED_RECEIPT}
    return {'state': 'rejected' if claim['state'] == 'rejected' else 'pending', 'message': 'The send was declined. Review the current recipient and guardian requirements before sending again.' if claim['state'] == 'rejected' else 'The send outcome is not yet confirmed.'}
