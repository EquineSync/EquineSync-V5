"""core/horse_identity_requests.py — a change to a horse's identity, asked of its owner (FF-06-R002, founder C83, C84).

Barn management, a barn owner and a trainer don't change identity directly while the horse has an owner: they ask, with
a reason, and the owner side accepts or declines. Accepting applies the change through the same transaction as the
owner's own edit (routes/horses._commit_identity), with the request's reason as the note kept with the passport. With no
owner on file a trainer's request goes to barn management, which acts as the owner.

A request is pending until it is accepted, declined or withdrawn. It goes stale when the field it would change has
changed since, so nobody replaces a value they never saw. There is no link to Claims (founder C84). A person keeps one
pending request per field; someone else may ask about the same field.

The person who asked keeps a durable receipt (founder 14b, 9 Nov 2026): in My Requests (``mine``), and under the horse's
identity change requests while they can still read it (``history_for``). Their outcome notice links to it. If they can
no longer read the horse, they keep a limited receipt of their own request: what they asked, why, and what came of it,
without the horse's values or the owner's explanation.

Saving, notifying and deciding are separate (founder 14b, 9 Nov 2026). ``status`` is the decision. ``notification``
says whether someone who can decide was told: ``notified``, or ``not_notified`` with why: ``no_account`` (no
EquineSync account behind the owner), ``no_guardian`` (the owner is a minor and no guardian who decides for them is
linked), ``owner_inactive`` (the only accounts reached aren't active), ``no_decider`` (no owner on file and nobody at
the barn to decide) or ``delivery_failed`` (the notice wasn't written). A request that wasn't notified still stands,
and its requester may try again, which reuses the saved request (``notify_decider``).

FF-06-R007: the decision's own notice to the person who asked is kept the same way, apart from the decision
(``outcome_notice``: ``sending`` from the decision's own write until it is told, then ``notified``, or ``not_notified``
with ``delivery_failed`` or ``requester_unreachable``). A failure never undoes the decision; whoever decided, or decides
for the horse now, may try again, which reuses it (``tell_the_requester``, ``may_retry_outcome_notice``,
``outcome_notice_retryable``). A request keeps the operation id it was sent with
(``operation_id``: sent again, it is the saved request) and the profile version it was asked against
(``base_profile_version``), checked in the transaction that saves it (``create``, ``bump_serial``).

Behind ``HLC_FEATURES=identity_authority``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import barn_scope, horse_identity_authority as authority

COLLECTION = "horse_identity_requests"
NOTIFIED, NOT_NOTIFIED = "notified", "not_notified"
NO_ACCOUNT, DELIVERY_FAILED = "no_account", "delivery_failed"
NO_GUARDIAN, OWNER_INACTIVE, NO_DECIDER = "no_guardian", "owner_inactive", "no_decider"
ENDED_ACCOUNTS = frozenset({"deleted", "disabled", "suspended", "closed", "inactive"})
log = logging.getLogger(__name__)
PENDING, ACCEPTED, DECLINED, WITHDRAWN, STALE = "pending", "accepted", "declined", "withdrawn", "stale"
DECIDED = frozenset({ACCEPTED, DECLINED, STALE})   # the outcomes the person who asked is told of
REQUESTER_UNREACHABLE = "requester_unreachable"   # the decision's notice found nobody to give it to
SENDING = "sending"   # the decision is saved and its notice is being sent; left so, the send never kept its state
NEVER_KEPT = "never_kept"   # a waiting request whose first send never kept whether the owner was told
LIST_LIMIT = 100
RECEIPT_LIMIT = 200
MY_REQUESTS = "/my-requests"
CATEGORY = "horse_identity"
OUTCOMES = {ACCEPTED: "accepted", DECLINED: "declined", STALE: "not applied, because that detail has changed since you asked"}


def _value_of(horse: Dict[str, Any], field: str) -> Any:
    return authority.stated_birth(horse) if field == "date_of_birth" else authority.as_stored(horse.get(field))


def _asked(horse_id: str, updates: Dict[str, Any], reason: Any) -> str:
    """What a request was sent with, so the same operation id sent again is recognised as the same request."""
    body = json.dumps({"horse_id": horse_id, "updates": updates, "reason": reason}, sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


async def _replayed(db, user: Dict[str, Any], horse: Dict[str, Any], operation_id: str,
                    asked: str, session=None) -> Optional[Dict[str, Any]]:
    """FF-06-R007: a request sent again with its operation id (a retry after a lost answer) is the saved request, as it
    stands now. The same id with a different body, or for the horse at another barn than the one it was asked at, is
    refused, never read as the first: the whole saved request is shown only where it was asked (as ``mine`` does).
    Outside a transaction it reads with majority concern, so a save a failover could still roll back is never answered
    as saved; inside one, at the transaction's own snapshot."""
    from pymongo.read_concern import ReadConcern
    saved = db[COLLECTION] if session is not None else db[COLLECTION].with_options(read_concern=ReadConcern("majority"))
    prior = await saved.find_one({"requester_user_id": user.get("id"), "operation_id": operation_id}, {"_id": 0},
                                 session=session)
    if not prior:
        return None
    if prior.get("asked_sha256") != asked or prior.get("horse_id") != horse.get("id") \
            or prior.get("barn_id") != horse.get("barn_id"):
        raise HTTPException(409, {"code": "operation_id_reused",
                                  "message": "This was already sent as a different request, or for this horse at another "
                                             "barn. Reload the horse and ask again."})
    return {**prior, "replayed": True}


REPLAY_TELLS_AFTER = timedelta(seconds=30)   # a first send still telling is not a send that never kept it


def _past_the_grace(since: Any, now: str) -> bool:
    try:
        made = datetime.fromisoformat(str(since).replace("Z", "+00:00"))
        at = datetime.fromisoformat(str(now).replace("Z", "+00:00"))
    except ValueError:
        return False
    return at - made >= REPLAY_TELLS_AFTER


def notice_never_kept(row: Dict[str, Any], now: str) -> bool:
    """A pending request saved long enough ago that its first send should have kept whether anyone was told, and
    didn't (a restart, a lost write). A resend tells then; within the grace the first send may still be telling."""
    if row.get("status") != PENDING or (row.get("notification") or {}).get("state"):
        return False
    return _past_the_grace(row.get("created_at"), now)


def outcome_notice_retryable(row: Dict[str, Any], now: str) -> bool:
    """The decision's notice to the person who asked wasn't confirmed: it failed or reached nobody, or it was still
    being sent long enough ago that the send stopped before keeping its state (a restart, a lost write). A request
    decided before notices were kept says nothing either way, so it isn't offered."""
    notice = row.get("outcome_notice") or {}
    if notice.get("state") == NOT_NOTIFIED:
        return True
    return notice.get("state") == SENDING and _past_the_grace(notice.get("at"), now)


def sending_outcome(now: str) -> Dict[str, Any]:
    """Written with the decision itself, so a decision whose notice never kept its state still says so."""
    return {"state": SENDING, "at": now}


def profile_version(horse: Optional[Dict[str, Any]]) -> int:
    from core.horse_profile_writes import VERSION_FIELD
    try:   # a version written by older code as something other than a number counts from zero
        return int((horse or {}).get(VERSION_FIELD) or 0)
    except (TypeError, ValueError):
        return 0


def _horse_changed() -> HTTPException:
    return HTTPException(409, {"code": "horse_changed", "message": "This horse changed while you were asking. "
                                                                   "Reload it and ask again."})


async def _ensure_operation_index(db) -> None:
    await db[COLLECTION].create_index([("requester_user_id", 1), ("operation_id", 1)], unique=True,
                                      partialFilterExpression={"operation_id": {"$type": "string"}},
                                      name="uniq_identity_request_operation")


SERIALS = "horse_identity_serials"   # one per horse: an identity change and a request save each bump it, in their transactions


async def ensure_serial(db, horse_id: str) -> None:
    """Outside any transaction: the horse's serial exists, so the transactions below only update it."""
    try:
        await db[SERIALS].update_one({"_id": horse_id}, {"$setOnInsert": {"n": 0}}, upsert=True)
    except DuplicateKeyError:   # two first writes at once: the other made it
        pass


async def bump_serial(db, horse_id: str, session) -> None:
    """Inside the transaction that saves a request or changes the horse's identity. Two such transactions on one horse
    both write this document, so they can't commit past each other: the later one is retried and reads what the other
    did (an edit sees the request and stales it; a request sees the edit's version and is refused)."""
    await db[SERIALS].update_one({"_id": horse_id}, {"$inc": {"n": 1}}, session=session)


async def create(db, *, user: Dict[str, Any], horse: Dict[str, Any], updates: Dict[str, Any], reason: Any,
                 now: str, today: date, source: str = "request", operation_id: Optional[str] = None,
                 base_version: Optional[int] = None, current_version: Optional[int] = None) -> Dict[str, Any]:
    """Saves the request. ``operation_id`` is the sender's operation id; ``base_version`` the horse's profile version it
    was asked against. A row marked ``replayed`` is one saved earlier, sent again: nothing new is saved or told.

    The version check and the save are one transaction, with the horse's serial bumped in it (``bump_serial``): only a
    request checked against the horse as it was saved is ever visible, to a replay or anyone else, and an identity
    change committing at the same time either sees it or makes it be read again and refused."""
    from pymongo.errors import PyMongoError
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    from core.horse_profile_writes import VERSION_FIELD
    asked = _asked(horse["id"], updates, reason) if operation_id else None
    if operation_id:
        prior = await _replayed(db, user, horse, operation_id, asked)
        if prior:
            return prior
        await _ensure_operation_index(db)
    if base_version is not None and current_version is not None and base_version != current_version:
        # Asked against details that have changed since: the request would record values the person never saw.
        raise _horse_changed()
    note = authority.clean_note(reason)
    if not note:
        raise HTTPException(422, {"code": "identity_reason_required", "message": "Say why the owner should make this change."})
    # The version the request is checked against: what the person read, else what the caller read the horse at (a
    # passport upload sends neither), so every save compares with the horse as it is saved.
    expected = base_version if base_version is not None else current_version if current_version is not None \
        else profile_version(horse)
    rid = f"hir_{uuid.uuid4().hex[:24]}"   # before the transaction: a commit whose answer is lost can be read back by it

    async def save(session):
        # Sent twice at once, the other send may have saved this very request since the check above: it is that
        # request, whatever has changed on the horse since.
        if operation_id:
            prior = await _replayed(db, user, horse, operation_id, asked, session=session)
            if prior:
                return prior
        # The horse as this transaction reads it: a change since the caller read it refuses the request, and so does
        # a merge (a request on the merged profile could never be decided or withdrawn there).
        now_at = await db.horses.find_one({"id": horse["id"], "lifecycle_state": {"$ne": "merged"}},
                                          {"_id": 0, VERSION_FIELD: 1}, session=session)
        if not now_at or profile_version(now_at) != expected:
            raise _horse_changed()
        wanted, birth = authority.clean_updates(updates, today=today)
        changes, also = authority.changed(horse, wanted, birth)
        if not changes:
            raise HTTPException(422, "Nothing has changed.")
        fields = sorted(changes)
        mine = await db[COLLECTION].find_one({"horse_id": horse["id"], "barn_id": horse.get("barn_id"), "status": PENDING,
                                              "requester_user_id": user.get("id"), "fields": {"$in": fields}},
                                             {"_id": 0, "id": 1}, session=session)
        if mine:
            raise HTTPException(409, {"code": "identity_request_open", "message": "You already asked about this. Withdraw "
                                                                                  "that request to change it."})
        row = {"id": rid, "barn_id": horse.get("barn_id"), "horse_id": horse["id"],
               "status": PENDING, "fields": fields, "updates": changes, "also": also,
               "previous": {f: _value_of(horse, f) for f in fields}, "reason": note, "source": source,
               "requester_user_id": user.get("id"), "requester_name": user.get("full_name"),
               "requester_role": barn_scope.role_of(user), "horse_name": horse.get("name"), "created_at": now,
               "base_profile_version": expected}
        if operation_id:
            row.update(operation_id=operation_id, asked_sha256=asked)
        await db[COLLECTION].insert_one(dict(row), session=session)
        await bump_serial(db, horse["id"], session)
        return row

    try:
        await ensure_serial(db, horse["id"])   # outside the transaction; failing, nothing was saved
        async with await db.client.start_session() as session:
            return await session.with_transaction(save, read_concern=ReadConcern("snapshot"),
                                                  write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except DuplicateKeyError:
        try:   # the same request, sent twice at once
            prior = await _replayed(db, user, horse, operation_id, asked) if operation_id else None
        except PyMongoError:
            prior = None   # not readable: not known to be saved
        if prior:
            return prior
        # The other send's save isn't yet held by a majority (it may still be rolled back), or couldn't be read: not
        # known to be saved.
        raise HTTPException(409, {"code": "identity_request_unknown", "message": "The request may or may not have been "
                                  "saved. Send it again: it won't be asked twice."}) from None
    except PyMongoError as exc:
        if exc.has_error_label("UnknownTransactionCommitResult"):
            # The driver's own retries ended without knowing whether the commit landed: read the request back. Saved,
            # it is the saved request, told as any other; not there (or not readable), the person sends it again.
            try:   # majority: never a write that could still be rolled back
                saved = await db[COLLECTION].with_options(read_concern=ReadConcern("majority")).find_one({"id": rid},
                                                                                                          {"_id": 0})
            except PyMongoError:
                saved = None
            if saved:
                return saved
            raise HTTPException(409, {"code": "identity_request_unknown", "message": "The request may or may not have been "
                                      "saved. Send it again: it won't be asked twice."}) from None
        raise HTTPException(409, {"code": "identity_request_retry",
                                  "message": "The request was not saved. Try again."}) from None


# Stored names that are the date of birth a request asks about (horse_identity_authority.clean_updates).
BIRTH_KEYS = frozenset({"date_of_birth", "dob", "age_range", "date_of_birth_precision"})


def requested_fields_changed(changed: Iterable[str]) -> List[str]:
    """The request fields a change touches: a change to any stored birth key is a change to date_of_birth."""
    changed = set(changed or ())
    out = changed & set(authority.FIELDS)
    if changed & BIRTH_KEYS:
        out.add("date_of_birth")
    return sorted(out)


async def stale_on_change(db, horse: Dict[str, Any], changed: Iterable[str], *, by_user_id: Optional[str], now: str,
                          after: Optional[Dict[str, Any]] = None, session=None) -> List[Dict[str, Any]]:
    """Founder 14b: "If the underlying field changes while a request is pending, require renewed review before applying
    that request." A pending request about a detail that just changed goes stale now, not at accept, so nobody is left
    waiting on a request that can no longer apply. ``horse`` is the horse before the change and ``after`` after it: a
    request goes stale only where the value it was asked against is no longer the value (a correction that restates
    today's value changes nothing). Returns the requests it closed, for their requesters to be told."""
    fields = requested_fields_changed(changed)
    if not fields:
        return []
    after = after if after is not None else horse
    rows = await db[COLLECTION].find({"horse_id": horse["id"], "barn_id": horse.get("barn_id"), "status": PENDING,
                                      "fields": {"$in": fields}}, {"_id": 0}, session=session).to_list(LIST_LIMIT)
    staled = []
    for row in rows:
        hit = sorted(set(row.get("fields") or []) & set(fields) & set(stale_fields(row, after)))
        if not hit:
            continue
        closed = await db[COLLECTION].update_one(
            {"id": row["id"], "status": PENDING},
            {"$set": {"status": STALE, "decided_at": now, "decided_by_user_id": by_user_id, "stale_fields": hit,
                      "outcome_notice": sending_outcome(now)}},
            session=session)
        if closed.modified_count:
            staled.append({**row, "status": STALE, "stale_fields": hit})
    return staled


def stale_fields(row: Dict[str, Any], current: Dict[str, Any]) -> List[str]:
    """The fields that have changed since the request was made."""
    return [f for f in row.get("fields") or [] if _value_of(current, f) != (row.get("previous") or {}).get(f)]


async def pending_for(db, horse: Dict[str, Any], *, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
    query = {"horse_id": horse["id"], "barn_id": horse.get("barn_id"), "status": PENDING}
    if user_id:
        query["requester_user_id"] = user_id
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(LIST_LIMIT)
    return [public(row) for row in rows]


async def open_fields(db, horse: Dict[str, Any]) -> List[str]:
    rows = await db[COLLECTION].find({"horse_id": horse["id"], "barn_id": horse.get("barn_id"), "status": PENDING},
                                     {"_id": 0, "fields": 1}).to_list(LIST_LIMIT)
    return sorted({field for row in rows for field in row.get("fields") or []})


def public(row: Dict[str, Any], now: Optional[str] = None) -> Dict[str, Any]:
    out = {k: row.get(k) for k in ("id", "status", "fields", "updates", "previous", "reason", "requester_user_id",
                                   "requester_name", "requester_role", "created_at", "decided_at", "decision_note",
                                   "notification", "last_reminded_at", "outcome_notice", "operation_id",
                                   "base_profile_version")}
    # FF-06-R007: a waiting request whose first send never kept whether the owner was told (a commit whose answer was
    # lost, a restart) reads as not told once that send has had time, so its requester is offered the retry.
    if notice_never_kept(row, now or datetime.now(timezone.utc).isoformat()):
        out["notification"] = {"state": NOT_NOTIFIED, "reason": NEVER_KEPT}
    return out


async def history_for(db, horse: Dict[str, Any], *, user_id: Optional[str] = None,
                      stored: bool = False) -> List[Dict[str, Any]]:
    """The horse's decided requests, newest first: accepted, declined, withdrawn or stale. ``user_id`` keeps to one
    requester's own, for someone who sees only what they asked. ``stored`` returns the rows as kept, for a check that
    reads more than the public view (who decided), before the caller makes them public."""
    query = {"horse_id": horse["id"], "barn_id": horse.get("barn_id"), "status": {"$ne": PENDING}}
    if user_id:
        query["requester_user_id"] = user_id
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(LIST_LIMIT)
    return rows if stored else [public(row) for row in rows]


LIMITED = ("id", "status", "fields", "updates", "reason", "created_at", "decided_at", "horse_name", "notification",
           "last_reminded_at")


async def mine(db, user: Dict[str, Any], readable_at) -> Tuple[List[Dict[str, Any]], bool]:
    """Founder 14b: the requester's receipts, newest first, every status, and whether older ones were left off.
    ``readable_at(horse_id)`` is the barn the horse is at when they can still read its identity, else None. The whole
    receipt (the horse's values then and the owner's explanation) only while that is the barn the request was made at,
    as on the horse's own Change requests; otherwise a limited one, only what they asked and what came of it."""
    rows = await db[COLLECTION].find({"requester_user_id": user.get("id")}, {"_id": 0}).sort("created_at", -1).to_list(RECEIPT_LIMIT + 1)
    more = len(rows) > RECEIPT_LIMIT
    at: Dict[str, Optional[str]] = {}
    out = []
    for row in rows[:RECEIPT_LIMIT]:
        hid = row.get("horse_id")
        if hid not in at:
            at[hid] = await readable_at(hid) if hid else None
        if at[hid] is not None and at[hid] == row.get("barn_id"):
            out.append({**public(row), "horse_id": hid, "horse_name": row.get("horse_name"), "access": "current"})
        else:
            out.append({**{k: row.get(k) for k in LIMITED}, "access": "ended"})
    return out, more


async def owner_people(db, horse: Dict[str, Any]) -> List[str]:
    """The accounts behind the horse's owner fields, a person or an owner record's own people."""
    from core import leasee_grants as owners
    named = [horse.get(f) for f in owners.OWNER_FIELDS] + [i for f in owners.OWNER_LIST_FIELDS for i in horse.get(f) or []]
    named = sorted({i for i in named if isinstance(i, str) and i})
    if not named:
        return []
    people = {u["id"] for u in await db.users.find({"id": {"$in": named}}, {"_id": 0, "id": 1}).to_list(50)}
    # The same links care_item_instructions.owner_side_basis reads, so whoever can decide is told.
    for record in await db.owners.find({"id": {"$in": named}}, {"_id": 0, "user_id": 1, "owner_user_id": 1, "account_user_id": 1,
                                                                "linked_user_id": 1, "user_ids": 1}).to_list(50):
        people |= {v for v in (record.get("user_id"), record.get("owner_user_id"), record.get("account_user_id"),
                               record.get("linked_user_id"), *(record.get("user_ids") or [])) if isinstance(v, str) and v}
    return sorted(people)


def link_for(role: Optional[str], horse_id: str) -> str:
    """The page this person's role, at this barn, can open that holds the decision."""
    if role in ("horse_owner", "rider"):
        return f"/owner/horses/{horse_id}"
    if role in barn_scope.BARN_LEAD_ROLES:
        return f"/horses/{horse_id}?tab=identity"
    if role in ("groom", "working_student"):
        return f"/horses/{horse_id}?tab=owner"
    return f"/owner-portal?horse={horse_id}"   # a guardian


async def _tell(db, *, barn_id: str, user_ids: Iterable[str], exclude: Iterable[Any], key: str, event: str, title: str,
                summary: str, horse_id: str, now: str, minor_text: Optional[Tuple[str, str]] = None,
                link: Optional[str] = None) -> List[str]:
    """``minor_text`` is what a minor owner reads instead: they are told, and don't decide alone. ``link`` replaces the
    decision page, for a notice whose reader has nothing to decide (the requester's own receipt). Returns who was told
    and can act on it: a minor told alone (``minor_text``) isn't one; their guardian's copy is."""
    from core import barn_members, hlc_notices, in_app_notices
    from core.minor_communication import resolve_minor_recipients
    routed = await hlc_notices.routed(db, barn_id=barn_id, user_ids=user_ids, exclude=exclude)
    ids = [uid for uid, _ in routed]
    roles = {u["id"]: u.get("role") for u in await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "role": 1}).to_list(None)}
    # A person's role here, which may differ from their home role when they work here by a membership.
    roles.update(await barn_members.members(db, barn_id, barn_scope.BARN_LEAD_ROLES | {"groom", "working_student"}))
    minors = {m.get("user_id") for m in await resolve_minor_recipients(db, barn_id=barn_id, user_ids=ids)} if minor_text else set()
    for uid, as_guardian in routed:
        notice_id = f"{key}:{uid}"
        title_here, summary_here = minor_text if uid in minors and not as_guardian else (title, summary)
        await in_app_notices.update_one(db, {"id": notice_id}, {"$setOnInsert": {
            "id": notice_id, "user_id": uid, "barn_id": barn_id, "event_id": key, "event_type": event, "category": CATEGORY,
            "title": hlc_notices.GUARDIAN_TITLE if as_guardian else title_here[:200],
            "summary": hlc_notices.GUARDIAN_SUMMARY if as_guardian else summary_here[:300],
            "link": link or link_for(roles.get(uid), horse_id), "link_label": "Open", "subject_horse_ids": [horse_id], "occurred_at": now,
            "read_at": None, "created_at": now}}, upsert=True, already_routed=True)
    return [uid for uid, as_guardian in routed if as_guardian or uid not in minors]


tell = _tell


FOR_UNREACHABLE_OWNER = "profile_manager_for_unreachable_owner"   # who decided, in the request's history


async def owner_reachable(db, horse: Dict[str, Any], *, exclude: Optional[str] = None) -> bool:
    """An active EquineSync account stands behind the owner on file, or, for a minor owner, a standing guardian's does
    (they decide for the minor, as hlc_notices.routed resolves them). ``exclude`` is the person who asked: never the
    one who decides it, so they don't make the owner reachable either."""
    people = [p for p in await owner_people(db, horse) if p != exclude]
    if not people:
        return False
    if await _any_active(db, people):
        return True
    from core import hlc_notices
    routed = await hlc_notices.routed(db, barn_id=horse.get("barn_id"), user_ids=people, exclude=[exclude] if exclude else ())
    return await _any_active(db, [uid for uid, as_guardian in routed if as_guardian])


async def _deciders(db, row: Dict[str, Any], horse: Dict[str, Any]) -> List[str]:
    """The owner side; barn management while there is no owner on file; and, founder answer 18, whoever made the
    horse's profile while the owner on file isn't enrolled or isn't active (core/horse_profile_creators)."""
    from core import barn_members, horse_profile_creators
    if authority.no_owner_on_file(horse):
        return await barn_members.member_ids(db, row["barn_id"], barn_scope.BARN_MANAGEMENT_ROLES)
    if await owner_reachable(db, horse, exclude=row.get("requester_user_id")):
        return await owner_people(db, horse)
    return await horse_profile_creators.profile_managers(db, horse, exclude=row.get("requester_user_id"))


async def decides_for_unreachable_owner(db, user: Dict[str, Any], horse: Dict[str, Any],
                                        row: Optional[Dict[str, Any]] = None) -> bool:
    """Founder answer 18: with the owner on file unreachable, the profile's manager decides. Never their own request."""
    from core import horse_profile_creators
    if authority.no_owner_on_file(horse) or await owner_reachable(db, horse, exclude=(row or {}).get("requester_user_id")):
        return False
    managers = await horse_profile_creators.profile_managers(db, horse, exclude=(row or {}).get("requester_user_id"))
    return user.get("id") in managers


def _reference(row: Dict[str, Any]) -> str:
    """FF-06-R007: the request a notice is about, so the person can name it to the barn."""
    return f" Request {row['id']}."


async def notify_decider(db, row: Dict[str, Any], horse: Dict[str, Any], *, now: str) -> Dict[str, Any]:
    """Tell whoever decides, and keep on the request whether they were told. A failure leaves the request standing and
    says why; trying again tells only who wasn't told (each notice is written once per person). The request is saved
    before this runs, so nothing here, the first read included, turns into an error answer."""
    try:
        current = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0, "status": 1, "notification": 1})
        if current and current.get("status") != PENDING:   # decided meanwhile: nothing left to tell anyone about
            return current.get("notification") or {}
        told = await tell_the_decider(db, row, horse, now=now)
        state = {"state": NOTIFIED, "at": now} if await _any_active(db, told) else \
            {"state": NOT_NOTIFIED, "reason": await _why_not(db, row, horse, told), "at": now}
        if not authority.no_owner_on_file(horse) and not await owner_reachable(db, horse, exclude=row.get("requester_user_id")):
            state["via"] = "profile_manager"   # founder answer 18: the owner can't be reached, so the profile's manager decides
        elif not authority.no_owner_on_file(horse):
            await _tell_the_profile_manager(db, row, horse, now=now)
    except Exception:  # noqa: BLE001 - the request is saved; the person is told it wasn't sent
        log.exception("horse identity request notice failed")
        state = {"state": NOT_NOTIFIED, "reason": DELIVERY_FAILED, "at": now}
    keep = {"id": row["id"], "status": PENDING}
    if state["state"] != NOTIFIED:   # an owner told stays told: a slower send that failed never says otherwise
        keep["notification.state"] = {"$ne": NOTIFIED}
    try:
        written = await db[COLLECTION].update_one(keep, {"$set": {"notification": state}, "$inc": {"notify_attempts": 1}})
        if state["state"] != NOTIFIED and not getattr(written, "matched_count", 1):
            kept = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0, "notification": 1})
            if ((kept or {}).get("notification") or {}).get("state") == NOTIFIED:
                return kept["notification"]
    except Exception:  # noqa: BLE001 - the answer still says what happened; the next read shows the last state kept
        log.exception("horse identity request notice state not kept")
    return state


async def _any_active(db, user_ids: List[str]) -> bool:
    if not user_ids:
        return False
    return bool(await db.users.find_one({"id": {"$in": list(user_ids)}, "account_status": {"$nin": list(ENDED_ACCOUNTS)},
                                         "disabled": {"$ne": True}}, {"_id": 0, "id": 1}))


async def _why_not(db, row: Dict[str, Any], horse: Dict[str, Any], told: List[str]) -> str:
    """Why nobody who can decide was reached, so the requester is told the right next step. Someone was told but no
    account behind them is active: the owner's own account (owner_inactive), a minor owner's guardian (no_guardian),
    or a link to an account that doesn't exist (no_account)."""
    if authority.no_owner_on_file(horse) or not await owner_reachable(db, horse, exclude=row.get("requester_user_id")):
        return NO_DECIDER   # the barn, or the profile's manager, decides, and nobody there who can is reachable
    if told:
        known = {u["id"] for u in await db.users.find({"id": {"$in": list(told)}}, {"_id": 0, "id": 1}).to_list(None)}
        if not known:
            return NO_ACCOUNT
        return OWNER_INACTIVE if known & set(await owner_people(db, horse)) else NO_GUARDIAN
    return NO_GUARDIAN if await owner_people(db, horse) else NO_ACCOUNT


async def tell_the_decider(db, row: Dict[str, Any], horse: Dict[str, Any], *, now: str) -> List[str]:
    """Who was told and can decide: nobody means the request waits with nobody told who could act on it. The profile's
    manager, deciding because the owner can't be reached (founder answer 18), is told why."""
    rerouted = not authority.no_owner_on_file(horse) and not await owner_reachable(db, horse, exclude=row.get("requester_user_id"))
    why = " Its owner can't be reached in EquineSync, so you decide." if rerouted else ""
    return await _tell(db, barn_id=row["barn_id"], user_ids=await _deciders(db, row, horse), exclude=[row.get("requester_user_id")],
                key=f"identity_request:{row['id']}", event="horse_identity.requested",
                title=f"A change to {horse.get('name') or ('a horse' if rerouted else 'your horse')} is waiting for you",
                summary=f"{row.get('requester_name') or 'The barn'} asked to change {_named(row)}.{why}{_reference(row)}", horse_id=horse["id"],
                now=now, minor_text=(f"A change to {horse.get('name') or 'your horse'} was asked for", "Your guardian decides this."))


async def watches_for_owner(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """Answer 18 part A: while an owner on file can be reached, whoever manages the horse's profile (and isn't on the
    owner side) sees its pending requests, to remind the owner. Not the closed ones, and not with no owner on file."""
    from core import horse_profile_creators
    if authority.no_owner_on_file(horse) or not await owner_reachable(db, horse):
        return False
    if user.get("id") in await owner_people(db, horse):
        return False
    return user.get("id") in await horse_profile_creators.profile_managers(db, horse)


async def _tell_the_profile_manager(db, row: Dict[str, Any], horse: Dict[str, Any], *, now: str) -> None:
    """Founder answer 18, part A: with an owner who can be reached, the profile's manager is told the request waits for
    the owner, and may remind them. Once per person; a failure here never changes whether the owner was told."""
    from core import horse_profile_creators
    try:
        managers = await horse_profile_creators.profile_managers(db, horse, exclude=row.get("requester_user_id"))
        owners = await owner_people(db, horse)
        await _tell(db, barn_id=row["barn_id"], user_ids=[m for m in managers if m not in owners],
                    exclude=[row.get("requester_user_id")], key=f"identity_request:{row['id']}:profile_manager",
                    event="horse_identity.waiting_for_owner",
                    title=f"A change to {horse.get('name') or 'a horse'} is waiting for its owner",
                    summary=f"{row.get('requester_name') or 'The barn'} asked to change {_named(row)}. The owner decides; "
                            f"you can remind them.{_reference(row)}", horse_id=horse["id"], now=now)
    except Exception:  # noqa: BLE001 - the owner's notice and the request's state stand
        log.exception("horse identity request: telling the profile's manager failed")


REMIND_EVERY_HOURS = 24


class RemindedRecently(Exception):
    """A reminder went out less than REMIND_EVERY_HOURS ago; ``again_at`` is when the next one may go."""

    def __init__(self, again_at: str):
        super().__init__(again_at)
        self.again_at = again_at


class NobodyToRemind(Exception):
    """No one on the owner side could be reached with this reminder (a minor owner with no guardian standing, say)."""


class NoLongerPending(Exception):
    """The request was decided, withdrawn or went stale meanwhile."""


def _again_after(stamp: str) -> str:
    from datetime import datetime, timedelta
    return (datetime.fromisoformat(str(stamp).replace("Z", "+00:00")) + timedelta(hours=REMIND_EVERY_HOURS)).isoformat()


async def may_remind(db, user: Dict[str, Any], horse: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """Founder answer 18, part A: with an owner who can be reached, the profile's manager is told and may nudge them,
    but doesn't decide (that stays the owner's). Never the requester, who has their own retry while nobody was told."""
    if authority.no_owner_on_file(horse) or row.get("requester_user_id") == user.get("id"):
        return False
    if user.get("id") in await owner_people(db, horse):
        return False   # the owner side decides; there is nobody for them to remind
    if not await owner_reachable(db, horse, exclude=row.get("requester_user_id")):
        return False   # then the profile's manager decides, so there is nobody to remind
    from core import horse_profile_creators
    return user.get("id") in await horse_profile_creators.profile_managers(db, horse, exclude=row.get("requester_user_id"))


async def remind_owner(db, row: Dict[str, Any], horse: Dict[str, Any], *, by: Dict[str, Any], now: str) -> Dict[str, Any]:
    """Send the owner side a fresh reminder of a request still waiting for them, at most once every
    REMIND_EVERY_HOURS per request. The reminder is claimed on the request first, so two at once send one."""
    from datetime import datetime
    from pymongo import ReturnDocument
    last = row.get("last_reminded_at")
    if last and datetime.fromisoformat(now.replace("Z", "+00:00")) < datetime.fromisoformat(_again_after(last)):
        raise RemindedRecently(_again_after(last))
    claimed = await db[COLLECTION].find_one_and_update(
        {"id": row["id"], "status": PENDING, "last_reminded_at": last} if last else
        {"id": row["id"], "status": PENDING, "last_reminded_at": {"$in": [None]}},
        {"$set": {"last_reminded_at": now}, "$push": {"reminders": {"at": now, "by_user_id": by.get("id")}}},
        projection={"_id": 0, "reminders": 1}, return_document=ReturnDocument.AFTER)
    if not claimed:
        current = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0, "status": 1, "last_reminded_at": 1}) or {}
        if current.get("status") != PENDING:
            raise NoLongerPending()
        raise RemindedRecently(_again_after(current.get("last_reminded_at") or now))

    async def undo():   # nobody was reminded: the claim goes, so the receipt never says they were
        await db[COLLECTION].update_one({"id": row["id"], "last_reminded_at": now},
                                        {"$set": {"last_reminded_at": last}, "$pull": {"reminders": {"at": now}}})

    count = len(claimed.get("reminders") or [])
    try:
        told = await _tell(db, barn_id=row["barn_id"], user_ids=await owner_people(db, horse),
                           exclude=[row.get("requester_user_id"), by.get("id")],
                           key=f"identity_request:{row['id']}:reminder:{count}", event="horse_identity.reminded",
                           title=f"A reminder: a change to {horse.get('name') or 'your horse'} is waiting for you",
                           summary=f"{by.get('full_name') or 'The barn'} asks you to look at the request to change "
                                   f"{_named(row)}. You decide.{_reference(row)}",
                           horse_id=horse["id"], now=now,
                           minor_text=(f"A reminder about a change to {horse.get('name') or 'your horse'}",
                                       "Your guardian decides this."))
    except Exception:
        await undo()
        raise
    if not told:
        await undo()
        raise NobodyToRemind()
    return {"reminded_at": now, "told": told}


async def tell_the_decider_it_was_withdrawn(db, row: Dict[str, Any], horse: Dict[str, Any], *, now: str) -> None:
    """FF-06-R007: whoever was asked to decide hears that there's nothing left to decide."""
    await _tell(db, barn_id=row["barn_id"], user_ids=await _deciders(db, row, horse), exclude=[row.get("requester_user_id")],
                key=f"identity_request:{row['id']}:withdrawn", event="horse_identity.withdrawn",
                title=f"A change to {horse.get('name') or 'your horse'} was withdrawn",
                summary=f"{row.get('requester_name') or 'The barn'} withdrew the request to change {_named(row)}, so there's nothing "
                        f"to decide.{_reference(row)}", horse_id=horse["id"], now=now,
                minor_text=(f"A change to {horse.get('name') or 'your horse'} was withdrawn", "Nothing changes."))


# When the person who asked deletes their account (core/account_lifecycle._request_modules): the name goes, and a
# waiting request is withdrawn. What was asked and why stay, with the horse.
PERSON_FIELDS = ("requester_user_id",)
DELETED_NAME = "Deleted User"


def unforgotten(people: Any) -> Dict[str, Any]:
    """The requests still to clear for ``people``, a deleted account's id or a filter on one."""
    return {"requester_user_id": people,
            "$or": [{"status": PENDING}, {"requester_name": {"$nin": [None, DELETED_NAME]}}]}


async def _withdraw_for_deleted(db, row: Dict[str, Any]) -> None:
    """Withdraw a waiting request as the system, with its entry in the horse's history in the same transaction, as the
    person's own withdrawal has (routes/horses.py). A decision at that moment either wins or finds it closed."""
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    now = datetime.now(timezone.utc).isoformat()

    async def close(session):
        closed = await db[COLLECTION].update_one(
            {"id": row["id"], "status": PENDING},
            {"$set": {"status": WITHDRAWN, "decided_at": now, "decided_by_user_id": None, "decision_note": None}},
            session=session)
        if closed.modified_count:
            await db.horse_lifecycle_events.insert_one({
                "id": str(uuid.uuid4()), "barn_id": row["barn_id"], "horse_id": row["horse_id"], "actor_user_id": None,
                "event_type": "horse.identity_request_withdrawn", "created_at": now,
                "payload": {"source": "identity_request", "request_id": row["id"], "fields": row.get("fields")}},
                session=session)
    async with await db.client.start_session() as session:
        await session.with_transaction(close, read_concern=ReadConcern("snapshot"),
                                       write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


async def forget_person(db, uid: str) -> None:
    """Clear a person whose account is being deleted from the changes they asked for. Nobody is told: the request reads
    as withdrawn wherever it is shown."""
    for row in await db[COLLECTION].find({"requester_user_id": uid, "status": PENDING}, {"_id": 0}).to_list(None):
        await _withdraw_for_deleted(db, row)
    await db[COLLECTION].update_many({"requester_user_id": uid, "requester_name": {"$nin": [None, DELETED_NAME]}},
                                     {"$set": {"requester_name": DELETED_NAME}})


async def tell_the_requester(db, row: Dict[str, Any], horse: Dict[str, Any], *, outcome: str, now: str) -> Dict[str, Any]:
    """FF-06-R007: the decision's own notice to the person who asked. Whether it reached them is kept on the request
    (``outcome_notice``), apart from the decision: a failure never undoes or hides the decision, and whoever decided
    may try again, which reuses it (``may_retry_outcome_notice``). The notice is written once per person and outcome."""
    try:
        told = await _tell(db, barn_id=row["barn_id"], user_ids=[row.get("requester_user_id")], exclude=[],
                           key=f"identity_request:{row['id']}:{outcome}", event=f"horse_identity.{outcome}",
                           title=f"Your change to {horse.get('name') or 'a horse'} was {OUTCOMES[outcome]}",
                           summary=f"The change to {_named(row)} was {OUTCOMES[outcome]}.{_reference(row)}",
                           horse_id=horse["id"], now=now,
                           link=f"{MY_REQUESTS}?request={row['id']}")   # founder 14b: the notice opens the durable receipt
        # Told means an active account was reached, as for the decider (a disabled or deleted inbox reads nothing).
        state = {"state": NOTIFIED, "at": now} if await _any_active(db, told) else \
            {"state": NOT_NOTIFIED, "reason": REQUESTER_UNREACHABLE, "at": now}
    except Exception:  # noqa: BLE001 - the decision stands; the request says its notice wasn't written
        log.exception("horse identity outcome notice failed")
        state = {"state": NOT_NOTIFIED, "reason": DELIVERY_FAILED, "at": now}
    state["outcome"] = outcome
    keep = {"id": row["id"]}
    if state["state"] != NOTIFIED:   # a person told stays told: a slower send that failed never says otherwise
        keep["outcome_notice.state"] = {"$ne": NOTIFIED}
    try:
        written = await db[COLLECTION].update_one(keep, {"$set": {"outcome_notice": state},
                                                         "$inc": {"outcome_notice_attempts": 1}})
        if not written.matched_count and state["state"] != NOTIFIED:
            told = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0, "outcome_notice": 1})
            return (told or {}).get("outcome_notice") or state
    except Exception:  # noqa: BLE001 - the answer still says what happened
        log.exception("horse identity outcome notice state not kept")
    return state


async def may_retry_outcome_notice(db, user: Dict[str, Any], horse: Dict[str, Any], row: Dict[str, Any],
                                   acting: Optional[str]) -> bool:
    """Who may try the decision's notice again: whoever decided it, or anyone who decides for this horse now (the owner
    side, management while no owner is on file, the profile's manager while the owner can't be reached). Never the
    person who asked, and only once it is decided."""
    if row.get("status") not in DECIDED or row.get("requester_user_id") == user.get("id"):
        return False
    if acting or row.get("decided_by_user_id") == user.get("id"):
        return True
    return await decides_for_unreachable_owner(db, user, horse, row)


def _named(row: Dict[str, Any]) -> str:
    return ", ".join(f.replace("_", " ") for f in row.get("fields") or []) or "its details"
