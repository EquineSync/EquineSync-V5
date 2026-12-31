"""core/provider_messaging.py — Service Provider Premium messaging (G1 A8).

FD-2026-09-09-17: provider and trainer messaging is grant- and ID-scoped.
A provider may write only about a horse they hold an active grant for, and
only to that horse's owner, the horse's assigned trainer, or the barn's
admin and managers. The message is stamped with the horse's barn so the
barn's inbox shows it; the provider reads replies by their own id.

Every send runs the same safeguarding path as any other message
(core/minor_communication.py: the minor-communication gate, the
guardian-minor gate, the recipient rules, the delivery record), through
``compose_message`` below, which routes/operations.py's POST /messages also
uses. Delivery truth (RF13, FD-2026-09-09-15): a message is delivered
in-app; email or SMS only when the founder enables that channel, and the
row records what delivery would do. The route gate is the Premium
capability ``messaging`` (core/provider_entitlements.py).
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import HTTPException, Request

from core import audit
from core import minor_block_notice as block_notice
from core.communication_commands import OUTCOME_BUSY, OUTCOME_NOT_SENT, OUTCOME_UNKNOWN
from core.minor_communication import (
    apply_message_minor_recipient_rules,
    route_minors_named_as_guardians,
    audit_safe_minor_communication_metadata,
    delivery_policy_record,
    message_guardian_minor_safeguarding_gate,
    message_minor_communication_gate,
    message_response_projection,
    sender_echo,
)
from core.minor_safety import (
    audit_safe_guardian_minor_metadata,
    guardian_minor_public_error_detail,
)
from core.provider_access import require_provider_horse_access
from core.tenancy import stamp_barn

logger = logging.getLogger(__name__)
CAPABILITY = "messaging"
# HLF-115: one answer, word for word, whatever leaves nobody the sender chose
# able to receive a message (a guardian withheld by a protected report, a
# guardian whose account ended, a child with no standing guardian), so the
# answer never tells the sender which.
NO_ELIGIBLE_RECIPIENT = {"code": "NO_ELIGIBLE_RECIPIENT",
                         "message": "No one you chose can receive this message. Choose another recipient."}
# A blocked service provider's own send (FF-28-R008, approved 27 Dec 2026): the same code, naming the barn's managers,
# whom a block never stops. Everyone else keeps the words above.
BLOCKED_PROVIDER = {"code": "NO_ELIGIBLE_RECIPIENT",
                    "message": "No one you chose can receive this message. You can still write to the barn's managers."}
RECIPIENT_ROLES = {"admin", "barn_manager"}
# A message with no person addressed reaches every member who may read it;
# only barn management posts one (lead, 2 Nov 2026).
_MEMBERSHIPS = "account_memberships"


async def _memberships_elsewhere(db, user_id: Optional[str], home_barn_id: Optional[str]) -> List[Dict[str, Any]]:
    """This person's active facility memberships outside their home barn, one
    per barn, chosen as core.active_barn chooses them (never the users-mirror
    row; a row's barn_id before its account_id; a current role)."""
    from core.active_barn import other_memberships
    if not user_id:
        return []
    return await other_memberships(db, {"id": user_id, "barn_id": home_barn_id})


async def members_of_barn(db, user_ids, barn_id: Optional[str]) -> set:
    """Which of these ids are current accounts whose home barn, or an active
    membership (selected as core.active_barn selects it), is this barn, or are
    service providers with an active grant on a horse here (an owner replies to
    their farrier or vet by id). One users query and one memberships query for
    them all; the grant check runs only for provider accounts not otherwise
    members (bounded by MessageIn's cap)."""
    from core.account_memberships import principal_is_current
    from core.active_barn import _oldest_first, _role_of
    from core.tenancy import resolve_barn_id
    ids = sorted({str(u).strip() for u in user_ids or [] if str(u or "").strip()})
    if not ids or not barn_id:
        return set()
    rows = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "password_hash": 0}).to_list(len(ids))
    current = {r["id"]: r for r in rows if r.get("id") and not r.get("disabled") and principal_is_current(r)}
    members = {uid for uid, r in current.items() if resolve_barn_id(r) == barn_id}
    rest = [uid for uid in current if uid not in members]
    if rest:
        first: Dict[str, Dict[str, Any]] = {}
        for m in _oldest_first(await db[_MEMBERSHIPS].find({"user_id": {"$in": rest}, "membership_status": "active",
                                                            "account_type": "facility"}, None).to_list(None)):
            here = m.get("barn_id") or m.get("account_id")
            uid = m.get("user_id")
            if (uid in current and here == barn_id and here != resolve_barn_id(current[uid])
                    and m.get("source") != "users_mirror"
                    and str(m.get("role_status") or "active").strip().lower() == "active"):
                first.setdefault(uid, m)
        # The oldest current row decides, as core.active_barn reads it: one with no role is not a membership
        # (lead, 13 Nov 2026; #1465).
        members.update(uid for uid, m in first.items() if _role_of(m))
    from core.provider_access import is_provider_user, provider_grants
    for uid in [u for u in rest if u not in members and is_provider_user(current[u])]:
        if any(g.get("barn_id") == barn_id for g in await provider_grants(db, current[uid])):
            members.add(uid)
    return members


async def minor_without_guardian(db, user: Dict[str, Any], barn_id: Optional[str]) -> bool:
    """A minor never writes alone (founder C103): true for an account or profile that reads as a minor or of unknown age,
    wherever that's recorded, when no guardian can be reached. Every sender on this route, staff roles included."""
    from core.billing_access import is_minor_account
    from core.minor_communication import resolve_minor_recipients
    resolved = await resolve_minor_recipients(db, barn_id=barn_id, user_ids=[str(user.get("id") or "")])
    return (is_minor_account(user) or bool(resolved)) and not any(row.get("guardian_user_ids") for row in resolved)


async def may_write_back(db, user: Dict[str, Any], to_user_id: Optional[str], named: set, barn_id: Optional[str]) -> bool:
    """Someone who isn't barn staff writes here only inside a conversation (lead, 4 Nov 2026): the addressee wrote to them
    in this barn, and everyone else named is on what the addressee wrote. An owner answers their farrier this way. Starting
    one takes a route that checks standing (core.owner_conversations). Addressing yourself is never a reply: the rows that
    match would be your own. A provider's standing ends with their horse grant here, as on /service-provider/messages;
    anyone else's lasts while they're a current member, which the route has already checked."""
    from core.provider_access import is_provider_user, provider_grants
    me = str(user.get("id") or "")
    if not to_user_id or to_user_id == me:
        return False
    if is_provider_user(user) and not any(grant.get("barn_id") == barn_id for grant in await provider_grants(db, user)):
        return False
    rows = await db.messages.find(
        {"barn_id": barn_id, "from_user_id": to_user_id,
         "$or": [{"to_user_id": me}, {"participant_user_ids": me}, {"guardian_user_ids": me}]},
        {"_id": 0, "from_user_id": 1, "to_user_id": 1, "participant_user_ids": 1, "guardian_user_ids": 1}).to_list(200)
    allowed = {str(uid) for row in rows
               for uid in [row.get("from_user_id"), row.get("to_user_id"), *(row.get("participant_user_ids") or []), *(row.get("guardian_user_ids") or [])]}
    if not (bool(rows) and set(named) <= allowed):
        return False
    # FF-28-R008 PR 3 (COMMS_FEATURES=current_contact_replies; lead, #1701 comment 7666995650): and everyone on it still
    # has a current tie to the sender. Off, nothing more is read.
    from core import current_contact_replies
    if not current_contact_replies.enabled():
        return True
    return not await current_contact_replies.untied(db, user, {to_user_id, *named}, barn_id)


async def manages_barn(db, user: Dict[str, Any], barn_id: Optional[str]) -> bool:
    """Barn management in the barn a message is sent in: the active barn's
    role, or for a message pinned to another barn, the sender's role there
    (their home role there, or an active membership's)."""
    from core.barn_scope import BARN_MANAGEMENT_ROLES, is_barn_management
    from core.tenancy import resolve_barn_id
    if not barn_id or barn_id == resolve_barn_id(user):
        return is_barn_management(user)
    home = user.get("home_barn_id") or user.get("barn_id")
    if home == barn_id:
        return str(user.get("home_role") or "").strip().lower() in BARN_MANAGEMENT_ROLES
    return any(m.get("barn_id") == barn_id and str(m.get("role") or "").strip().lower() in BARN_MANAGEMENT_ROLES
               for m in await _memberships_elsewhere(db, user.get("id"), home))


BARN_NOTICE_MANAGEMENT_ONLY = {"code": "BARN_NOTICE_MANAGEMENT_ONLY",
                               "message": "Only barn management can post a message that is not addressed to a person. Choose a horse and the people you want to reach."}
MAX_SUBJECT, MAX_BODY = 160, 4000


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


async def refuse_no_eligible(db, user: Dict[str, Any], request: Optional[Request], doc: Dict[str, Any],
                             submitted_to: Optional[str]) -> None:
    """The one HLF-115 refusal, for every cause nobody named may receive a message (a withheld guardian, an ended,
    made-up or outside id): the same 422 body and the same lead-visible audit row, whose metadata is only the
    message's own addressee and student profiles (as the sender gave them, or on the horse-care path as
    prepare_addressed_message set them), never the minors the recipient rules resolved, so the row itself never tells
    the causes apart (lead review)."""
    profiles = sorted({str(x) for x in [doc.get("student_profile_id"), *(doc.get("student_profile_ids") or [])] if x})
    await audit.record(action="minor_communication.no_eligible_recipient", user=user, request=request,
                       resource_type="student_profile", resource_id=(doc.get("student_profile_id") or None),
                       outcome="denied", status_code=422,
                       metadata={"submitted_to_user_id": submitted_to, "student_profile_ids": profiles})
    raise HTTPException(status_code=422, detail=dict(NO_ELIGIBLE_RECIPIENT))


async def require_sender_for_minors(db, actor: Dict[str, Any], doc: Dict[str, Any], request: Optional[Request]) -> None:
    """Founder C47: a message naming a minor as a recipient comes only from a
    trainer, or barn management who runs a training program, in the barn it is
    sent in (core/minor_sender_policy.py). Checked before the guardian gates."""
    from core.minor_communication import _clean_ids, resolve_minor_recipients
    from core import minor_sender_policy
    from core.tenancy import resolve_barn_id
    if not minor_sender_policy.in_effect():
        return                                   # C47 off: no resolver round trips for nothing
    # guardian_user_ids too: the client sends that list, and a minor listed there would otherwise be
    # delivered to without the sender being checked (C47 review, 3 Nov).
    named = set(_clean_ids(doc.get("participant_user_ids"))) | set(_clean_ids(doc.get("guardian_user_ids")))
    if str(doc.get("to_user_id") or "").strip():
        named.add(str(doc["to_user_id"]).strip())
    named.discard(str(actor.get("id") or ""))
    if not named:
        return
    barn = resolve_barn_id(actor)
    resolved = await resolve_minor_recipients(db, barn_id=barn, user_ids=sorted(named))
    await minor_sender_policy.require_may_message(db, barn_id=barn, user=actor,
                                                  minors=minor_sender_policy.minors_among(resolved, actor.get("id")), request=request)


ATTACHMENT_NOT_CLAIMABLE = "An attachment was not found, not finished uploading, or already sent"
# FF-31-R002 PR A: the commit's answer was lost and the message is not (yet) in the store, so the commit may still have
# applied: the sender is told to check, never that the message failed, nor that it can be sent again. Its send
# command stays pending (core.communication_commands), so the receipt says "not yet confirmed" until the message is
# found. The composer keeps the draft on a 503, and its button then checks the receipt instead of sending ("Check
# message"; frontend/src/hooks/useCommunicationDraft.js), which completes the draft once the message is found.
MESSAGE_SEND_UNKNOWN = {"code": OUTCOME_UNKNOWN,
                        "message": "We couldn't confirm this message was sent. Check the message to see whether it "
                                   "went through."}
# A database error before the commit, or a commit the server aborted: nothing was stored. The send command is declined
# as any refused send is, so the draft can be sent again: the composer's button checks the receipt ("Check message"),
# which says nothing was stored and frees the draft, and the next press sends it.
MESSAGE_NOT_SENT = {"code": OUTCOME_NOT_SENT,
                    "message": "This message wasn't sent: it couldn't be stored just now. Check the message, then send "
                               "it again."}
# Another unfinished transaction holds one of the files (a send in progress, or a process that died holding it, which
# the server ends after the transaction's lifetime, 60 s by default). Nothing was stored.
ATTACHMENT_BUSY = {"code": OUTCOME_BUSY,
                   "message": "One of these files is still held by a send that hasn't finished. Try again in a minute."}
# Tries of the claim-and-insert transaction while another transaction holds a file (a write conflict), and the pauses
# between them: about 0.6 s in all, so a file held by a dead process is answered as busy, never retried in a tight
# loop. FF-31-R012 PR 2: a transient transaction error is tried again within the same tries too (a lost connection or a
# primary stepdown before the commit, or a commit the server aborted): a write inside a transaction is never retried by
# the driver, and every send with a request id now stores in one. A server that can't be reached at all
# (a selection timeout, labelled transient by the driver) is not: each try would wait out server selection again.
TRANSACTION_ATTEMPTS = 4
_TRANSACTION_PAUSES = (0.05, 0.15, 0.4)
_WRITE_CONFLICT = 112
# Asks of a commit whose answer was lost (pymongo allows a commit to be asked again) before the store is read.
COMMIT_ATTEMPTS = 3
# Time, from a commit's first ask, for asking it again and for reading the store. Past it the outcome stays unknown:
# an ask that waited out server selection (pymongo's own retry can, then raises the first connection error, about
# 30 s later) is not followed by another such wait. Longer than the commit's own limit (max_commit_time_ms, 10 s), so
# a commit refused for running out of time (code 50) is still read back. The first ask itself, like the operations
# before it, has only the driver's own limits (server selection; no socket timeout is set for the app's client).
COMMIT_SECONDS = 15.0
# Time for an abort before the server is left to end the transaction (after its lifetime): one that meets a database
# out of reach would otherwise wait out server selection (30 s by default) before the sender hears the answer, and
# hold shutdown's drain as long. pymongo ignores an abort's own error. It bounds the driver's call, not a wait for a
# free Motor worker thread.
ABORT_SECONDS = 2.0
_MAX_TIME_EXPIRED = 50
# IllegalOperation: a server that isn't a replica set member refuses transactions, so every send with files, or with a
# request id (FF-31-R012 PR 2), fails. A fault to fix (logged as an error), not one that passes.
_ILLEGAL_OPERATION = 20
_LOGGED_LABELS = ("TransientTransactionError", "UnknownTransactionCommitResult", "RetryableWriteError")
_BIND_FIELDS = {"message_id", "barn_id"}


def _log_database_error(doc: Dict[str, Any], outcome: str, exc: Exception) -> None:
    # Class, code and labels only: a database error's text can carry key values and host names.
    labels = [label for label in _LOGGED_LABELS if getattr(exc, "has_error_label", lambda _l: False)(label)]
    log = logger.error if getattr(exc, "code", None) == _ILLEGAL_OPERATION else logger.warning
    log("message %s %s: %s code=%s labels=%s", doc["id"], outcome, type(exc).__name__, getattr(exc, "code", None),
        labels)


async def claim_attachments(db, user: Dict[str, Any], attachment_ids: List[str], *, bind: Dict[str, Any], session) -> None:
    """FF-31-R002 PR A: bind the sender's own confirmed, unsent files to one message, inside the caller's transaction.

    ``bind`` is what the files are stamped with: the message's id (required, since a file without one stays claimable
    by any later send) and optionally its barn; nothing else. ``session`` must be in a transaction. Raises 422 unless
    every file was claimed; the caller's transaction then aborts, so a partial claim is never committed and nothing has
    to be released. A file bound to a protected participant reply (``inbox_root_id``), or held as a clinical correction
    request's evidence (``correction_request_id``, FF-06-R008-B), is never claimed here."""
    if not bind.get("message_id") or set(bind) - _BIND_FIELDS:
        raise ValueError("claim_attachments binds files to a message: bind takes the message's id and its barn only")
    if session is None or not session.in_transaction:
        raise ValueError("claim_attachments runs inside the caller's transaction, which aborts a partial claim")
    from core import attachment_scan
    claimable = {"id": {"$in": attachment_ids}, "uploader_user_id": user["id"], "status": "uploaded",
                 "message_id": None, "inbox_root_id": None, "correction_request_id": None,
                 **attachment_scan.clean_clause()}   # FF-31-R002 PR B: only a clean file, with the gate on
    claimed = await db.message_attachments.update_many(claimable, {"$set": dict(bind)}, session=session)
    if claimed.modified_count != len(set(attachment_ids)):
        raise HTTPException(422, ATTACHMENT_NOT_CLAIMABLE)


def _now() -> float:
    import time
    return time.monotonic()


def _within(deadline: float):
    """What is left of the commit's time, for one driver operation (server selection included). Motor carries it to
    its worker thread; an operation that runs out fails as the database's error, so the outcome stays unknown."""
    import pymongo
    return pymongo.timeout(max(deadline - _now(), 0.001))


class _TryAgain(Exception):
    """FF-31-R012 PR 2: a transient transaction error other than a write conflict, met before the commit or answered by
    the server at it: nothing was stored, so the send is tried again (``_store_with_attachments``)."""


class _CommitNeverSent(Exception):
    """The commit's first ask found no server: pymongo raises a selection timeout only when a call's first server
    selection fails, so no commit was sent and the transaction can't have committed."""


async def _commit(session, deadline: float) -> None:
    """Commit, asking again while the answer is lost (pymongo allows a commit to be retried; it is applied once), but
    not when no server could be reached to ask, nor once the commit's time (``deadline``) is spent: each such ask would
    wait out server selection (30 s by default) again. An ask again runs within what is left of that time. A first ask
    that finds no server raises ``_CommitNeverSent``."""
    from pymongo.errors import PyMongoError, ServerSelectionTimeoutError
    for attempt in range(COMMIT_ATTEMPTS):
        try:
            if attempt == 0:
                await session.commit_transaction()
            else:
                with _within(deadline):
                    await session.commit_transaction()
            return
        except PyMongoError as exc:
            if attempt == 0 and isinstance(exc, ServerSelectionTimeoutError):
                raise _CommitNeverSent() from exc
            if (attempt + 1 < COMMIT_ATTEMPTS and exc.has_error_label("UnknownTransactionCommitResult")
                    and getattr(exc, "code", None) != _MAX_TIME_EXPIRED
                    and not isinstance(exc, ServerSelectionTimeoutError) and _now() < deadline):
                continue
            raise


def _raised_at(exc: BaseException) -> str:
    """Where a failure was raised, so a fault can be found, never its text: the last frame's folder, file and line,
    and the last one in this application's ``core`` (the step that failed) when that is another."""
    import traceback
    from pathlib import Path

    def where(place) -> str:
        return f"{'/'.join(Path(place[0]).parts[-2:])}:{place[1]}"
    # The frames' files and lines only: no source line is read, so nothing waits on the disk.
    frames = [(frame.f_code.co_filename, line) for frame, line in traceback.walk_tb(exc.__traceback__)]
    if not frames:
        return "unknown"
    ours = [place for place in frames if Path(place[0]).parent.name == "core"]
    return where(frames[-1]) + (f" via {where(ours[-1])}" if ours and ours[-1] is not frames[-1] else "")


def _note_stored(stop, doc: Dict[str, Any]) -> bool:
    if stop.is_set():
        # Stored together with its files and its completed send command, but the request is gone: its notices and
        # outcomes were not recorded.
        logger.warning("message %s was stored after its request was cancelled; its notices were not sent", doc["id"])
    return True


async def _end_session(session, limit: Optional[float] = None) -> None:
    """Abort what never reached its commit (nothing is stored), then end the session. Only the transaction's own task
    calls this, once its last operation has finished, so the session is never touched while an operation runs on it.
    If the event loop cancels the task (shutdown) while the abort itself is still running on Motor's worker thread,
    the session is left to the server, never aborted again or ended from the loop."""
    import asyncio
    import contextlib
    import pymongo
    from pymongo.errors import PyMongoError
    if session.in_transaction:
        try:
            # ``limit`` bounds the abort, server selection included; Motor carries it to its worker thread.
            with (pymongo.timeout(limit) if limit is not None else contextlib.nullcontext()):
                await session.abort_transaction()
        except asyncio.CancelledError:
            logger.warning("a message transaction's abort was cancelled; its session is left to the server to end")
            raise
        except PyMongoError:
            pass  # the server ends a transaction it never committed after its lifetime
    session.delegate.end_session()  # no transaction is left by now, so this only returns the session to the pool


async def _stored(db, doc: Dict[str, Any], deadline: float) -> bool:
    """Whether the message is in the store, read at majority within what is left of the commit's time; a read that
    fails or runs out proves nothing (False)."""
    from pymongo.errors import PyMongoError
    from pymongo.read_concern import ReadConcern
    try:
        with _within(deadline):
            found = await db.messages.with_options(read_concern=ReadConcern("majority")).find_one({"id": doc["id"]}, {"_id": 1})
    except PyMongoError:
        return False
    return found is not None


async def _transaction(db, user: Dict[str, Any], doc: Dict[str, Any], attachment_ids: List[str], stop) -> Optional[bool]:
    """One transaction, in a task of its own that owns the session from start to end: True once the claim (if there are
    files) and the message, with its send command's completion, are stored together; False if another unfinished
    transaction holds a file or the command (a write conflict; nothing stored); None if the request was cancelled before
    the commit (``stop``; nothing stored); ``_TryAgain`` for another transient error that stored nothing. Any other
    outcome raises the sender's answer. Motor runs each operation on a worker thread that a cancellation does not stop,
    so a cancelled request only sets ``stop``: the operation in flight finishes, the transaction stops at its next
    step, and its session is aborted and ended here, never while an operation is still using it."""
    import asyncio
    from pymongo.errors import OperationFailure, PyMongoError, ServerSelectionTimeoutError
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern

    try:
        session = await db.client.start_session()
    except PyMongoError as exc:
        _log_database_error(doc, "not stored", exc)
        stop.nothing_stored = True  # read by a request cancelled after this try ended
        if stop.is_set() and doc.get("send_command_key"):
            # The request was cancelled while the session was being started: no transaction began and nothing was
            # stored, so its send command is declined as such.
            await _decline_unsent(db, doc)
        raise HTTPException(503, dict(MESSAGE_NOT_SENT)) from None
    left_to_the_server, nothing_stored = False, True  # nothing is stored until the commit is asked for
    try:
        try:
            if stop.is_set():
                return None
            session.start_transaction(read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
                                      max_commit_time_ms=10000)
            if attachment_ids:   # FF-31-R012 PR 2: a send with a command and no files has nothing to claim
                await claim_attachments(db, user, attachment_ids,
                                        bind={"message_id": doc["id"], "barn_id": doc.get("barn_id")}, session=session)
                if stop.is_set():
                    return None
            await db.messages.insert_one(doc, session=session)
            if doc.get("send_command_key"):
                # The send command completes with the message, so a message stored after its request was cancelled,
                # or whose commit's answer was lost, still reads as sent (the receipt and the staff conversation view
                # need a completed command). FF-31-R012 PR 2: only a command still pending. One already settled as
                # not sent (a try that stalled past its window, core.communication_commands.settle_from_store) stores
                # nothing, so no duplicate can arrive after "send again".
                completed = await db.message_send_commands.update_one(
                    {"_id": doc["send_command_key"], "state": "pending"},
                    {"$set": {"state": "completed", "resource_id": doc["id"]}}, session=session)
                if not completed.matched_count:
                    logger.warning("message %s not stored: its send command was already settled", doc["id"])
                    raise HTTPException(503, dict(MESSAGE_NOT_SENT))
            if stop.is_set():
                return None
        except PyMongoError as exc:
            # The transaction never reached its commit, so nothing was stored.
            if getattr(exc, "code", None) == _WRITE_CONFLICT:
                return False
            if exc.has_error_label("TransientTransactionError") and not isinstance(exc, ServerSelectionTimeoutError):
                _log_database_error(doc, "not stored, tried again", exc)
                raise _TryAgain() from None
            _log_database_error(doc, "not stored", exc)
            raise HTTPException(503, dict(MESSAGE_NOT_SENT)) from None
        except HTTPException:
            raise  # a refusal (a file that can't be claimed): nothing stored, answered as it is
        except Exception as exc:
            # Any other failure before the commit (bson refusing the document, or a fault) stored nothing either. Its
            # class and where it was raised are logged, never its text; a fault is logged as an error, so it doesn't
            # pass for the database's.
            from bson.errors import BSONError
            log = logger.warning if isinstance(exc, BSONError) else logger.error
            log("message %s not stored: %s raised at %s", doc["id"], type(exc).__name__, _raised_at(exc))
            raise HTTPException(503, dict(MESSAGE_NOT_SENT)) from None
        nothing_stored = False
        deadline = _now() + COMMIT_SECONDS
        try:
            await _commit(session, deadline)
        except _CommitNeverSent as never:
            # Nothing was stored. The transaction stays open on the server, holding the files and the command's row,
            # until the server ends it (after its lifetime, or when its session is next used): the send's decline,
            # bounded and then made in the background, lands after that.
            nothing_stored = True
            _log_database_error(doc, "not stored", never.__cause__)
            raise HTTPException(503, dict(MESSAGE_NOT_SENT)) from None
        except PyMongoError as exc:
            if (isinstance(exc, OperationFailure) and exc.has_error_label("TransientTransactionError")
                    and not exc.has_error_label("UnknownTransactionCommitResult")):
                # The server aborted it: nothing was stored. Only the server's own answer says so: pymongo labels any
                # failure to pick a server inside a transaction transient too (a closed client, a server of another
                # version), even in its own retry of an ask whose answer was lost, which may have applied.
                nothing_stored = True
                if getattr(exc, "code", None) == _WRITE_CONFLICT:
                    return False
                # FF-31-R012 PR 2: any other abort the server answered (NoSuchTransaction after a primary stepdown)
                # is tried again too.
                _log_database_error(doc, "not stored, tried again", exc)
                raise _TryAgain() from None
            # The commit's answer was lost: the message itself says whether it applied, unless no server could be
            # reached or the commit's time is spent (the read would wait out server selection again).
            if not isinstance(exc, ServerSelectionTimeoutError) and _now() < deadline and await _stored(db, doc, deadline):
                return _note_stored(stop, doc)
            _log_database_error(doc, "not confirmed", exc)
            raise HTTPException(503, dict(MESSAGE_SEND_UNKNOWN)) from None
        return _note_stored(stop, doc)
    except asyncio.CancelledError:
        # Only the event loop at shutdown, or the shutdown drain at its time limit, cancels this task; an operation may
        # still be running on the session, so it is left to the server, which ends its transaction after the
        # transaction's lifetime (60 s by default).
        left_to_the_server = True
        logger.warning("message %s: its transaction was cancelled and is left to the server to end", doc["id"])
        raise
    finally:
        if not left_to_the_server:
            await _end_session(session, ABORT_SECONDS)
            stop.nothing_stored = nothing_stored  # read by a request cancelled after this try ended
            if nothing_stored and stop.is_set() and doc.get("send_command_key"):
                # The request was cancelled and this try stored nothing (it stopped, was refused, failed before its
                # commit, or the server aborted the commit), so its send command is declined as such.
                await _decline_unsent(db, doc)


async def _decline_unsent(db, doc: Dict[str, Any]) -> None:
    """A cancelled request whose try stored nothing (it stopped, was refused, failed before its commit, found no
    server to ask to commit, or the server aborted the commit): its send command is declined as such (only while
    still pending), rather than left "not yet confirmed" for good. Runs once the transaction's session has ended; tried
    again for a while, each try bounded, if it can't land at once."""
    from core import communication_commands
    await communication_commands._decline_later(db, doc["send_command_key"],
                                                {"state": "rejected", "reason": "not_stored"})


async def drain_transactions(timeout: Optional[float] = None) -> None:
    """Wait for the transactions still running, including any whose request was cancelled (shutdown, tests), and the
    background declines they started. With ``timeout`` (seconds, possibly none left), those still running once it is
    spent are cancelled, as the event loop cancels any task at shutdown (one whose driver operation is still running
    leaves its session to the server), and their cancellations are waited for at most 1 s more."""
    import asyncio
    loop = asyncio.get_running_loop()
    deadline = None if timeout is None else loop.time() + timeout
    while _TRANSACTIONS:
        running = list(_TRANSACTIONS)
        if deadline is None:
            await asyncio.gather(*running, return_exceptions=True)
        elif deadline > loop.time():
            await asyncio.wait(running, timeout=deadline - loop.time())
        else:
            stop_by = loop.time() + 1
            while _TRANSACTIONS and loop.time() < stop_by:
                running = list(_TRANSACTIONS)
                for task in running:
                    task.cancel()
                await asyncio.wait(running, timeout=max(stop_by - loop.time(), 0.001))
            return


# Transaction tasks that are still running, kept referenced until they end: one outlives its request when the request
# is cancelled, and the event loop keeps only weak references to tasks.
_TRANSACTIONS: set = set()


def _hold(task) -> None:
    """Keep a task referenced until it ends (shutdown drains these too), and read its outcome when it does. A failure
    the task didn't handle (its send may stay pending) is logged by its class only."""
    _TRANSACTIONS.add(task)

    def _done(finished) -> None:
        _TRANSACTIONS.discard(finished)
        error = None if finished.cancelled() else finished.exception()
        if error is not None:
            logger.error("a message send's background work failed: %s", type(error).__name__)
    task.add_done_callback(_done)


def _ended(stop, done) -> None:
    _TRANSACTIONS.discard(done)
    # An outcome is always read here, so asyncio never logs it with a database error's text. One nobody awaits any
    # more (the request was cancelled) is logged by its class only.
    error = None if done.cancelled() else done.exception()
    if error is not None and stop.is_set():
        logger.warning("a message transaction ended after its request was cancelled: %s", type(error).__name__)


async def _try_to_store(db, user: Dict[str, Any], doc: Dict[str, Any], attachment_ids: List[str]) -> Optional[bool]:
    import asyncio
    from functools import partial
    stop = asyncio.Event()
    work = asyncio.ensure_future(_transaction(db, user, doc, attachment_ids, stop))
    _TRANSACTIONS.add(work)
    work.add_done_callback(partial(_ended, stop))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        stop.set()  # the transaction stops at its next step and ends its own session
        if work.done() and getattr(stop, "nothing_stored", False) and doc.get("send_command_key"):
            # The try ended, storing nothing, before it could see the cancellation: the send is declined here.
            _hold(asyncio.ensure_future(_decline_unsent(db, doc)))
        elif work.done() and not work.cancelled() and work.exception() is None and work.result():
            _note_stored(stop, doc)  # the try stored the message before it could see the cancellation
        raise


async def _store_with_attachments(db, user: Dict[str, Any], doc: Dict[str, Any], attachment_ids: List[str]) -> None:
    """FF-31-R002 PR A, for every send with files: the claim (with the barn stamp) and the message insert commit
    together or not at all, so a process that dies between them leaves the files free and no message stored.
    FF-31-R012 PR 2 (option (c), the owner's answer to Q1): every send with a command key too, with files or without,
    whose command completes in the same transaction, only while still pending. Transactions need a replica set; a
    server without them answers "not sent" (503) and stores nothing.

    Motor's ``with_transaction`` is not used: it retries any transient error immediately for up to two minutes
    (a dead process's held file, or a database that can't be reached, alike) and commits outside its own retry loop.
    Here a write conflict, or another transient error that stored nothing, is tried again, a few times with short
    pauses. Files held by another transaction at every try are answered as busy (409); with no file, or once another
    transient error was met, the send is answered "not sent" (503, declined). A failure known to have stored nothing is
    answered "not sent" (503, declined); a commit whose answer is lost is asked again, then the store is read, and only
    a message that can't be found there is answered as unknown (503, pending)."""
    import asyncio

    # A try that met another transient error may have left its own transaction open on the server (its abort lost
    # too), holding the files, so the conflicts that follow don't show another send holding them.
    transient = False
    for attempt in range(TRANSACTION_ATTEMPTS):
        try:
            if await _try_to_store(db, user, doc, attachment_ids):
                return
        except _TryAgain:
            transient = True
        if attempt + 1 < TRANSACTION_ATTEMPTS:
            try:
                await asyncio.sleep(_TRANSACTION_PAUSES[attempt])
            except asyncio.CancelledError:
                # Cancelled between tries: no try is running and nothing was stored, so the send is declined as such,
                # from a task of its own (this one is being cancelled), held until it ends.
                if doc.get("send_command_key"):
                    _hold(asyncio.ensure_future(_decline_unsent(db, doc)))
                raise
    if attachment_ids and not transient:
        raise HTTPException(409, dict(ATTACHMENT_BUSY))   # every try met a file another transaction holds
    raise HTTPException(503, dict(MESSAGE_NOT_SENT))


async def compose_message(db, user: Dict[str, Any], doc: Dict[str, Any], request: Optional[Request], *,
                          new_id, barn_id: Optional[str] = None) -> Dict[str, Any]:
    """The one send path: gates, recipient rules, delivery record, insert.
    ``barn_id`` pins the message to a barn other than the sender's (a
    provider writing about a horse in the horse's barn); the gates then see
    the sender in that barn's context."""
    if doc.get("shared_listing_id") is not None:
        # FF-27 D5 (switched): a shared listing must be one the directory shows now, or nothing is stored. Under the
        # send command, so a send already stored is answered from what is stored.
        from core import directory_shares  # call time: harnesses stub core modules
        await directory_shares.require_shown(db, doc)
    actor = {**user, "barn_id": barn_id} if barn_id else user
    # A minor listed as a guardian moves to the participants first, so the C47 sender check and every gate after
    # it see each minor however they were named (lead, 3 Nov 2026).
    doc = await route_minors_named_as_guardians(db, actor_user=actor, message=doc)
    await require_sender_for_minors(db, actor, doc, request)
    gate = await message_minor_communication_gate(db=db, actor_user=actor, message=doc)
    if gate["decision"] != "allow":
        await audit.record(
            action="minor_communication.blocked", user=user, request=request,
            resource_type="student_profile", resource_id=(doc.get("student_profile_id") or None),
            outcome="denied", status_code=403, metadata=audit_safe_minor_communication_metadata(gate),
        )
        notice = await block_notice.notify_sender(
            db, actor_user=user, internal_reason=gate.get("reason_code"),
            student_profile_ids=gate.get("student_profile_ids") or [])
        raise HTTPException(status_code=403, detail={
            "code": "COMMUNICATION_BLOCKED", "message": "Guardian must be included", "notice": notice})
    v11_gate = await message_guardian_minor_safeguarding_gate(db=db, actor_user=actor, message=doc)
    if v11_gate["decision"] != "allow":
        await audit.record(
            action="minor_communication.blocked", user=user, request=request,
            resource_type="student_profile", resource_id=(doc.get("student_profile_id") or None),
            outcome="denied", status_code=403, metadata=audit_safe_guardian_minor_metadata(v11_gate), _db=db,
        )
        detail = dict(guardian_minor_public_error_detail(v11_gate))
        detail["notice"] = await block_notice.notify_sender(
            db, actor_user=user, internal_reason=v11_gate.get("internal_reason_code"),
            student_profile_ids=v11_gate.get("student_profile_ids") or [])
        raise HTTPException(status_code=403, detail=detail)
    message_submitted_to = str(doc.get("to_user_id") or "") or None
    doc, recipient_policy = await apply_message_minor_recipient_rules(db=db, actor_user=actor, message=doc, request=request)
    if recipient_policy and not doc.get("to_user_id"):
        # HLF-115: the rules left nobody the sender chose to receive it (a withheld
        # guardian, or a child whose only guardian is withheld or no longer
        # current), or a message naming a minor came with no addressee at all.
        # Refused with the same words for every cause, since a report behind it
        # is protected, and never stored unaddressed, which would reach the
        # barn (a withheld guardian included). Safeguarding leads see the
        # refused attempt (ids only).
        await refuse_no_eligible(db, user, request, doc, message_submitted_to)
    # FF-28-R008 (dormant, COMMS_FEATURES=contact_blocks): a message that would reach someone who has blocked the
    # sender in this barn is refused with the same words as above, before this writes anything for it, so no reason
    # is stored and no audit row or notice says why. (A send command the caller recorded stays, marked rejected, as
    # for the refusal above.) A service provider's send is also told the barn's managers can still be written to
    # (BLOCKED_PROVIDER): a block never stops those messages. Their own route marks it provider_message; on any
    # other route the sender's role in this request says so.
    from core import contact_blocks
    from core.message_notices import addressees
    from core.provider_access import is_provider_user
    from core.tenancy import resolve_barn_id
    try:
        await contact_blocks.refuse_if_blocked(db, barn_id=barn_id or resolve_barn_id(user),
                                               sender_id=user.get("id"),
                                               recipient_ids=addressees({**doc, "from_user_id": user.get("id")}))
    except HTTPException as refused:
        provider = doc.get("provider_message") or is_provider_user(user)
        if provider and refused.status_code == 422 and refused.detail == NO_ELIGIBLE_RECIPIENT:
            raise HTTPException(status_code=422, detail=dict(BLOCKED_PROVIDER)) from None
        raise
    if recipient_policy:
        await audit.record(
            action="minor_communication.recipients_adjusted", user=user, request=request,
            resource_type="student_profile", resource_id=(doc.get("student_profile_id") or None),
            metadata=recipient_policy,
        )
    if not str(doc.get("to_user_id") or "").strip() and not await manages_barn(db, user, barn_id):
        # Nobody is addressed once the rules ran (or none was given): stored,
        # it would reach every member as a barn-wide notice.
        raise HTTPException(status_code=403, detail=dict(BARN_NOTICE_MANAGEMENT_ONLY))
    doc.update({"id": new_id(), "from_user_id": user["id"], "from_name": user.get("full_name") or user.get("email"),
                "created_at": _now_iso(), "read": False, "read_by": []})
    # FF-28-R001 Unread (the lead, #1978 comment 7689191370): stamped before the waits below and the insert, so no mark
    # covers it until it is stored and marked visible (core/message_unread.mark_visible).
    from core import message_unread
    visibility = message_unread.pending_visibility()
    doc.update(visibility)
    # G1 WS-E (ES-FEAT-COMMUNICATIONS-010): attachments are the sender's own
    # confirmed uploads, bound to this message once and never re-usable.
    attachment_ids = [str(a) for a in (doc.pop("attachment_ids", None) or []) if a]
    doc["attachments"] = []
    if attachment_ids:
        rows = await db.message_attachments.find(
            {"id": {"$in": attachment_ids}, "uploader_user_id": user["id"], "status": "uploaded", "message_id": None}, {"_id": 0}
        ).to_list(50)
        if len(rows) != len(set(attachment_ids)):
            raise HTTPException(422, "An attachment was not found, not finished uploading, or already sent")
        if any(r.get("inbox_root_id") for r in rows):
            raise HTTPException(422, "This attachment belongs to a protected participant reply.")
        from core import attachment_scan
        # FF-31-R002 PR B: any file not found clean (pending, unavailable, infected or unscanned), and only when the
        # claim could take every file but for its scan. With a file a correction request holds among them, the send
        # can't happen whatever the scans say, so the claim refuses it as not claimable, as with the switch off.
        held_elsewhere = any(r.get("correction_request_id") for r in rows)
        if not held_elsewhere and not all(attachment_scan.is_clean(r) for r in rows):
            raise HTTPException(422, attachment_scan.NOT_CLEAN)
        # FF-31-R002 PR C (B34, review 5): with both switches on, each clean file's object is checked at the send too
        # (one stat each), so an object replaced since its verdict, and not yet scanned again, goes stale here and is
        # never published to new readers.
        from core import attachment_scan_evidence
        if not held_elsewhere and not await attachment_scan_evidence.still_hold(db, rows):
            raise HTTPException(422, attachment_scan.NOT_CLEAN)
        doc["attachments"] = [{"id": r["id"], "filename": r["filename"], "mime_type": r["mime_type"], "byte_size": r["byte_size"]} for r in rows]
    recipient_ids = set(doc.get("participant_user_ids") or [])
    if doc.get("to_user_id"):
        recipient_ids.add(str(doc["to_user_id"]))
    recipient_ids.discard(str(user.get("id") or ""))
    doc["delivery_recipient_policy"] = await delivery_policy_record(
        db, recipient_user_ids=sorted(recipient_ids), source={"kind": "message", "id": doc["id"]},
        actor_user=actor, request=request)
    if barn_id:
        doc["barn_id"] = barn_id
    else:
        stamp_barn(user, doc)
    if attachment_ids or doc.get("send_command_key"):
        # FF-31-R002 PR A: the claim of the sender's own confirmed, unsent files (with the barn stamp) and the message
        # commit together or not at all, so a process that dies between them leaves the files free and no message.
        # FF-31-R012 PR 2 (option (c)): a send with a command key (a request id), with files or without, stores its
        # message and completes its command in that one transaction, so a try whose command was settled as not sent
        # stores nothing. A send without one (POST /messages without a request id, send_provider_message,
        # provider_service_closure.ask_question) keeps the plain insert.
        await _store_with_attachments(db, user, doc, attachment_ids)
    else:
        await db.messages.insert_one(doc)
    await message_unread.mark_visible(db, {"id": doc["id"], "barn_id": doc.get("barn_id")}, visibility)
    # FF-28-R001 / FF-28-R009: who can read it, what happened for each person
    # it names, and its readers' bell notice. The message is sent either way.
    audience = None
    try:
        from core import message_notices
        from core.message_ack_required import FIELD
        # FF-28-R009 PR 2: a message that asks also learns, in the same pass, who reads it where Acknowledge is offered.
        seen = await message_notices.admissions(db, doc, acknowledging=doc.get(FIELD) is True)
        audience = sorted(seen)
        from core import message_outcomes
        await message_outcomes.record_send(db, doc, seen)
    except Exception:
        logger.exception("message outcomes not recorded for %s", doc["id"])
    try:
        from core import message_notices
        await message_notices.emit(db, doc, user, audience=audience)
    except Exception:
        logger.exception("message notice not queued for %s", doc["id"])
    # HLF-115: the sender's own response shows the addressee they chose; the stored row keeps the real one.
    doc = sender_echo(dict(doc), doc, user.get("id"))
    return message_response_projection(doc)


def current_wording(row: Dict[str, Any]) -> int:
    """The version a reader acknowledges now. Rows never corrected are version 1."""
    return row.get("correction_version") if isinstance(row.get("correction_version"), int) else 1


def acknowledged_current(row: Dict[str, Any], user_id: Any) -> bool:
    """FF-28-R011 / FF-29-R012: once a message is corrected, an acknowledgment of an earlier wording stays on record but
    does not count for the current one."""
    version = current_wording(row)
    return any(r.get("user_id") == user_id and (r.get("version") or 1) >= version for r in (row.get("read_by") or []))


async def readable_message(db, user: Dict[str, Any], message_id: str) -> Dict[str, Any]:
    """The stored message ``user`` may act on as a reader: acknowledging it, or (FF-28-R009) opening it. It must be in
    their barn and visible to them. A participant answers to the inbox's own access rule, not the wider message rule,
    so nobody can write to a record their inbox denies."""
    row = await db.messages.find_one({"id": message_id, "barn_id": user.get("barn_id")}, {"_id": 0})
    from core.barn_scope import message_visible_to
    from core.minor_communication import with_minor_reader
    if not row or not message_visible_to(await with_minor_reader(db, user), row):  # audit finding 2; C47
        raise HTTPException(404, "Message not found")
    from core import participant_inbox as inbox  # call time: harnesses stub other core modules
    if user.get("role") in inbox.PARTICIPANT_ROLES:
        context = await inbox.current_context(db, user)
        if context is None:
            inbox.deny()
        await inbox.authorize_row(db, user, context, row)
    return row


async def acknowledge_message(db, user: Dict[str, Any], message_id: str, expected_version: Optional[int] = None) -> Dict[str, Any]:
    """ES-FEAT-COMMUNICATIONS-009: a reader acknowledges a message once; the
    sender sees who read it and when. The sender's own message is not
    acknowledged by the sender. ``expected_version`` is the wording the reader's
    screen shows: an acknowledgment is of what they read, so a newer correction
    refuses it. Who may acknowledge is ``readable_message``."""
    row = await readable_message(db, user, message_id)
    if row.get("from_user_id") == user.get("id"):
        raise HTTPException(409, "You sent this message")
    # FF-29-R012 PR 3 (COMMS_FEATURES=preference_version_check): while messages can be corrected, an acknowledgment
    # says which wording it is of, so one that names none can't count for a correction its reader never saw.
    from core import comms_features
    if expected_version is None and comms_features.enabled(comms_features.PREFERENCE_VERSION_CHECK) \
            and comms_features.enabled(comms_features.MESSAGE_CORRECTIONS):
        raise HTTPException(422, "Say which wording of this message you read, then acknowledge again.")
    if expected_version is not None and expected_version != current_wording(row):
        raise HTTPException(409, "This message was just corrected. Read the current wording and acknowledge again.")
    version = current_wording(row)
    if acknowledged_current(row, user.get("id")):
        from core import attachment_scan
        return message_response_projection(await attachment_scan.clean_attachments_of(db, row), viewer_id=user.get('id'))
    entry = {"user_id": user.get("id"), "name": user.get("full_name") or user.get("email"), "role": user.get("role"), "at": _now_iso()}
    if version > 1:
        entry["version"] = version
    update = {"$push": {"read_by": entry}}
    if not row.get("to_user_id") or row.get("to_user_id") == user.get("id"):
        update["$set"] = {"read": True}
    result = await db.messages.update_one(
        {"id": message_id, "correction_version": row.get("correction_version") if version > 1 else {"$in": [None, 1]}}, update)
    if result.matched_count != 1:
        raise HTTPException(409, "This message was just corrected. Read the current wording and acknowledge again.")
    from core import attachment_scan
    return message_response_projection(await attachment_scan.clean_attachments_of(
        db, await db.messages.find_one({"id": message_id}, {"_id": 0})), viewer_id=user.get('id'))


async def recipients_for_horse(db, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    """The horse (grant required) and the people a provider may write to about it."""
    horse = await require_provider_horse_access(db, user, horse_id)
    ids: List[str] = []
    people: List[Dict[str, Any]] = []
    seen = set()

    async def add(uid: Optional[str], relation: str):
        if not uid or uid in seen or uid == user.get("id"):
            return
        row = await db.users.find_one({"id": uid}, {"_id": 0, "id": 1, "full_name": 1, "role": 1})
        if not row:
            return
        seen.add(uid); ids.append(uid)
        people.append({"user_id": uid, "name": row.get("full_name") or "Member", "role": row.get("role"), "relation": relation})

    from core.provider_care_reminders import owner_user_ids  # call time: harnesses stub core modules
    for owner_id in owner_user_ids(horse):   # every owner; a redacted owner identity has no fields left here
        await add(owner_id, "owner")
    await add(horse.get("trainer_id"), "trainer")
    staff = db.users.find({"barn_id": horse.get("barn_id"), "role": {"$in": sorted(RECIPIENT_ROLES)}},
                          {"_id": 0, "id": 1}).sort("full_name", 1)
    async for row in staff:
        await add(row.get("id"), "barn_staff")
    from core import minor_sender_policy
    if ids and not await minor_sender_policy.may_message_minors(db, horse.get("barn_id"), user):
        # Founder C47: a provider never messages a rider under 18 (they hold no role in the barn); a minor
        # contact is offered through their guardians instead, and the minor is not listed.
        from core.minor_communication import resolve_minor_recipients
        for item in await resolve_minor_recipients(db, barn_id=horse.get("barn_id"), user_ids=list(ids)):
            minor_id = str(item.get("user_id") or "")
            relation = next((p["relation"] for p in people if p["user_id"] == minor_id), "contact")
            ids[:] = [uid for uid in ids if uid != minor_id]
            people[:] = [p for p in people if p["user_id"] != minor_id]
            for gid in item.get("guardian_user_ids") or []:
                await add(gid, f"guardian_of_{relation}")
    return {"horse": {"id": horse.get("id"), "name": horse.get("name"), "barn_id": horse.get("barn_id")},
            "recipients": people, "recipient_ids": ids}


async def send_provider_message(db, user: Dict[str, Any], *, horse_id: str, to_user_id: str, subject: str, body: str,
                                request: Optional[Request], new_id, shared_listing_id: Optional[str] = None) -> Dict[str, Any]:
    subject = (subject or "").strip()[:MAX_SUBJECT]
    body = (body or "").strip()[:MAX_BODY]
    if not subject or not body:
        raise HTTPException(422, "subject and body are required")
    scope = await recipients_for_horse(db, user, horse_id)
    if to_user_id not in scope["recipient_ids"]:
        raise HTTPException(403, "You can write only to this horse's owner, trainer, or the barn's admin and managers.")
    doc = {
        "to_user_id": to_user_id, "subject": subject, "body": body, "visibility": "provider",
        "participant_user_ids": [to_user_id, user["id"]],
        "horse_id": scope["horse"]["id"], "horse_name": scope["horse"]["name"],
        "provider_user_id": user["id"], "provider_message": True,
    }
    if shared_listing_id is not None:
        # FF-27 D5 (switched): a listing shared from the provider's keyed send (provider_editor_commands); an empty
        # field is dropped. compose_message checks the directory shows it before anything is stored.
        from core import directory_shares
        shared = {directory_shares.FIELD: shared_listing_id}
        directory_shares.take(shared)
        if shared.get(directory_shares.FIELD):
            doc[directory_shares.FIELD] = shared[directory_shares.FIELD]
    return await compose_message(db, user, doc, request, new_id=new_id, barn_id=scope["horse"]["barn_id"])


async def list_provider_messages(db, user: Dict[str, Any], *, horse_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
    """Messages the provider sent or received, by id, never by barn."""
    uid = user.get("id")
    query: Dict[str, Any] = {"$or": [{"from_user_id": uid}, {"to_user_id": uid}, {"participant_user_ids": uid}]}
    if horse_id:
        query["horse_id"] = horse_id
    rows = await db.messages.find(query, {"_id": 0}).sort("created_at", -1).to_list(max(1, min(int(limit or 200), 500)))
    from core import attachment_scan
    rows = await attachment_scan.clean_attachments_only(db, rows)   # FF-31-R002 PR B
    from core import directory_shares  # FF-27 D5 (switched): each shared listing as shown now
    return await directory_shares.annotate(db, rows, [message_response_projection(r, viewer_id=user.get('id')) for r in rows])
