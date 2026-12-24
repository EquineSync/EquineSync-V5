"""core/clinical_correction_requests.py: the owner side asks for a correction of a clinical entry (FF-06-R008-B).

Behind ``HLC_FEATURES=clinical_corrections``, with R008-A (core/clinical_corrections.py).

Founder 14c (2026-11-09T01:54:27Z): "Owners can request corrections, supply evidence, and dispute entries. Horse
ownership should not authorize rewriting another professional's clinical judgment. If no authorized reviewer is
available, retain the request and show it as unresolved". "Review authority should follow the source of the record".
14a: "If the underlying field changes while a request is pending, require renewed review before applying that
request." 14b: a durable receipt in "My Requests"; "Saving, notifying, and deciding are separate statuses."

Who asks: the owner side only (``authorship.reads_as_owner``: an owner, or a guardian for a minor owner), about a vet
record, an injury or a provider visit's result on a horse they own.

Who decides, by source:
- a barn entry (an injury, or a vet record's transcription: "typed wrong", or a marking): whoever R008-A lets correct
  it (``clinical_corrections.refusal``: the recorder, barn management or the horse's trainer, at the barn that entered
  it), never anyone the owner side removed (FD-27). They accept it through R008-A's own correction or marking, with the
  request's id, and both commit in one transaction; or they decline it with an explanation.
- "the vet's finding is wrong": nobody here. A vet record names its vet in text, with no account, so the request is
  unresolved at once and says why.
- a provider's result: the provider who recorded it, while their grant on the horse stands; otherwise unresolved. A
  newer result alone never answers it (the lead, 2026-11-23T20:39Z): it is answered only when the provider links the
  result that answers it, or declines with an explanation.

A barn request goes stale when its entry changes before it is applied (any correction or marking moves the entry's
version on), and is never applied then. ``status`` is the decision; ``notification`` (were the deciders told) and
``outcome_notice`` (was the requester told) are kept apart from it, as FF-06-R007 does.

Evidence is the message-attachment upload (intent, PUT, confirm once). The request claims the requester's own
finished files no message or other request holds, before it is stored, and releases them if it isn't. They are read
only through this module's private read, by the request's own people, with an audit row for each read.
"""
from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import barn_scope, clinical_corrections as cc
from core.helpers import new_id
from core.retained_archive import not_archived

log = logging.getLogger(__name__)

COLLECTION = "clinical_correction_requests"
PENDING, APPLIED, DECLINED, STALE, UNRESOLVED, WITHDRAWN = (
    "pending", "applied", "declined", "stale", "unresolved", "withdrawn")
TYPED_WRONG, MARKING, FINDING, RESULT = "typed_wrong", "marking", "finding", "result"
BARN, PROVIDER, NOBODY = "barn", "provider", "nobody"   # who decides it
VET_NOT_HERE, PROVIDER_GONE, NO_REVIEWER_HERE = "vet_not_on_equinesync", "provider_without_grant", "no_reviewer"
NOTIFIED, NOT_NOTIFIED = "notified", "not_notified"
BARN_ROWS = ("vet_records", "injuries")
PROVIDER_ROWS = "provider_visits"
ASKABLE = (*BARN_ROWS, PROVIDER_ROWS)
KINDS = {"vet_records": (TYPED_WRONG, MARKING, FINDING), "injuries": (TYPED_WRONG, MARKING)}
VALUE_LIMIT = 4000
ATTACHMENT_LIMIT = 5
MY_REQUESTS = "/my-requests"
ASKED, ANSWERED = "clinical_correction.requested", "clinical_correction.answered"
CATEGORY = "clinical_correction"
_OPERATION = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
ENDED_ACCOUNTS = ("deleted", "disabled", "suspended", "closed", "inactive")

# What the person who asked reads.
WAITING_FOR_THE_BARN = "Waiting for the barn"
MOVED_WORDS = ("The horse has moved barns since you asked, so this can't be applied here. Withdraw it, and ask about the "
               "entry at its new barn.")
WITH_THE_PROVIDER = "With the provider"
NEWER_RESULT = "A newer result was recorded on {day}; your request is still open."
CORRECTED_WORDS = "Corrected."
MARKED_WORDS = "Marked as {label}."
NOT_AS_ASKED = " It wasn't changed exactly as you asked: the entry's history shows what was changed, and why."
CHANGED_SINCE_WORDS = ("That entry has changed since you asked, so your request can't be applied as it is. The barn may "
                       "decline it, or you can withdraw it and ask again.")
NOT_TOLD = " It's saved, but nobody who can review it has been told yet: let them know it's waiting."
PROVIDER_ANSWERED = "Corrected: the provider recorded a new result on {day}."
DECLINED_WORDS = "Not changed. {explanation}"
DECLINED_LIMITED_WORDS = "Not changed."
STALE_WORDS = "Not applied, because that entry has changed since you asked."
MOVED_STALE_WORDS = ("Not applied, because the horse moved barns after you asked. You can ask about the entry at its new "
                     "barn.")
# Neither says which came first: a request can be asked on a profile already merged away, before its entry has moved.
MERGED_WORDS = ("This horse's profile was merged into another, so this can't be applied here. Withdraw it, and ask "
                "again on the profile that was kept.")
MERGED_STALE_WORDS = ("Not applied, because this horse's profile was merged into another. You can ask again on the "
                      "profile that was kept.")
STALE_BECAUSE = {"moved": MOVED_STALE_WORDS, "merged": MERGED_STALE_WORDS}
WITHDRAWN_WORDS = "Withdrawn."
VET_FINDING_WORDS = ("The vet who wrote this isn't on EquineSync, so nobody here can change their finding. Ask their "
                     "practice for an amended report; the barn can then record it.")
PROVIDER_GONE_WORDS = ("The provider who recorded this no longer works with this horse on EquineSync, so nobody here can "
                       "change their result. Ask them directly; a new provider can record their own assessment.")
NO_REVIEWER = ("Nobody who may correct this entry can review it on EquineSync, so your request is kept here, "
               "unresolved.")
UNRESOLVED_WORDS = {VET_NOT_HERE: VET_FINDING_WORDS, PROVIDER_GONE: PROVIDER_GONE_WORDS, NO_REVIEWER_HERE: NO_REVIEWER}

# Refusals.
OWNERS_ASK = "The horse's owner asks for a correction here. Staff and providers correct their own entries."
NOT_ASKABLE = "Ask about a vet record, an injury or a provider's visit result."
NOT_A_KIND = "Say what's wrong: it was typed wrong, it should be marked, or (for a vet record) the vet's finding is wrong."
NOTHING_ASKED = "Say how the entry should read: at least one of its details, changed."
NOT_ASKED_FIELD = "Only these can be asked about: {fields}."
VALUE_TOO_LONG = f"Keep each detail to {VALUE_LIMIT} characters."
RESULT_CHANGED = "This result changed since you opened it. Reload it and try again."
ALREADY_ASKED = "You already asked about this entry, and it's still waiting. Withdraw it to ask again."
OPERATION_USED = "That operation id was used for another request."
BAD_OPERATION = "operation_id must be 8 to 80 letters, digits, '-' or '_'."
FILES_NOT_USABLE = "A file wasn't found, hasn't finished uploading, or is already used."
FILE_WITHHELD = "This file was withheld, so it can't be attached."
TOO_MANY_FILES = f"Add up to {ATTACHMENT_LIMIT} files."
NOT_YOURS_TO_DECIDE = "The barn, or the provider who recorded it, decides this request."
NOT_WAITING = "This request was already answered or withdrawn."
NOBODY_DECIDES = "Nobody here can review this request."
EXPLANATION_REQUIRED = "Say why it isn't being changed: the owner reads it."
NOT_AN_ANSWER = "Link the newer result you recorded that answers this request."
STALE_FOR_THE_DECIDER = ("This entry changed since the owner asked, so their request can't be applied. They've been "
                         "told, and may ask again.")
# It names the profiles and never points ("this one", "here"): it can be read on either profile's page, or on a list
# of many horses.
MERGED_FOR_THE_DECIDER = ("The owner asked this on a profile that was merged into another, and this entry is now on the "
                          "profile that was kept, so their request can't be applied. They've been told, and may ask "
                          "again on the profile that was kept.")
NOT_SAVED = "The request wasn't answered. Reload it and try again."
FILE_UNREADABLE = "This file can't be opened right now. Try again later."
NOT_FOUND = "Request not found"


def enabled() -> bool:
    return cc.enabled()


def _gate() -> None:
    if not enabled():
        raise HTTPException(404, "Not found")


require_enabled = _gate


async def _ensure_indexes(db) -> None:
    """Idempotent. One waiting request per person per entry, and one request per operation id."""
    await db[COLLECTION].create_index(
        [("requested_by_user_id", 1), ("operation_id", 1)], unique=True, name="uniq_clinical_request_operation",
        partialFilterExpression={"operation_id": {"$type": "string"}})
    await db[COLLECTION].create_index(
        [("requested_by_user_id", 1), ("collection", 1), ("record_id", 1), ("horse_id", 1)], unique=True,
        name="uniq_clinical_request_waiting", partialFilterExpression={"status": PENDING})
    await db[COLLECTION].create_index([("horse_id", 1), ("created_at", -1)], name="clinical_requests_by_horse")


def _is_staff_or_provider(user: Dict[str, Any]) -> bool:
    from core.provider_access import is_provider_user
    return barn_scope.is_barn_staff(user) or is_provider_user(user)


def _fenced(user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """FD-27: the owner side removed this person from the horse (the shared rule, which never reaches an owner)."""
    from core.horse_ledger_grants import is_removed_custodian
    return is_removed_custodian(user, horse)


def _operation(value: Any) -> Optional[str]:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not _OPERATION.fullmatch(value):
        raise HTTPException(422, BAD_OPERATION)
    return value


def _explanation(text: Any) -> str:
    why = text.strip() if isinstance(text, str) else ""
    if not why:
        raise HTTPException(422, EXPLANATION_REQUIRED)
    if len(why) > cc.REASON_LIMIT:
        raise HTTPException(422, cc.REASON_TOO_LONG)
    return why


def _changes(collection: str, row: Dict[str, Any], changes: Any) -> Dict[str, Any]:
    """How the owner says the entry should read: details the barn entered, at least one different from now."""
    fields = cc.FIELDS[collection]
    if not isinstance(changes, dict) or not changes:
        raise HTTPException(422, NOTHING_ASKED)
    if set(changes) - set(fields):
        raise HTTPException(422, NOT_ASKED_FIELD.format(fields=", ".join(f.replace("_", " ") for f in fields)))
    for value in changes.values():
        if value is not None and (isinstance(value, bool) or not isinstance(value, (str, int, float))):
            raise HTTPException(422, NOTHING_ASKED)
        if isinstance(value, float) and not math.isfinite(value):   # JSON parses Infinity and NaN; no answer can hold them
            raise HTTPException(422, NOTHING_ASKED)
        if isinstance(value, int) and not -2 ** 63 <= value < 2 ** 63:   # nor a whole number the store can't hold
            raise HTTPException(422, NOTHING_ASKED)
        if isinstance(value, str) and len(value) > VALUE_LIMIT:
            raise HTTPException(422, VALUE_TOO_LONG)
    asked = {f: v for f, v in changes.items() if not cc._same(v, row.get(f))}
    if not asked:
        raise HTTPException(422, NOTHING_ASKED)
    return asked


async def _users(db, query: Dict[str, Any]) -> List[Dict[str, Any]]:
    return await db.users.find({**query, "account_status": {"$nin": list(ENDED_ACCOUNTS)}, "disabled": {"$ne": True}},
                               {"_id": 0, "password_hash": 0}).to_list(500)


async def barn_deciders(db, row: Dict[str, Any], horse: Dict[str, Any]) -> List[str]:
    """Everyone R008-A lets correct this entry, but anyone the owner side removed (FD-27): each read with the role they
    hold at the horse's barn, home or by a membership, as they would be when they work there (core/active_barn.py)."""
    from core import barn_members
    barn = horse.get("barn_id")
    here = await barn_members.members(db, barn, barn_scope.BARN_STAFF_ROLES)   # refusal() admits staff only
    people = await _users(db, {"id": {"$in": sorted(here)}}) if here else []
    return sorted(u["id"] for u in people if not _fenced(u, horse)
                  and cc.refusal({**u, "barn_id": barn, "role": here[u["id"]]}, row, horse) is None)


async def _provider_with_grant(db, provider_user_id: Any, horse_id: str) -> Optional[Dict[str, Any]]:
    from core.provider_access import require_provider_horse_access
    if not isinstance(provider_user_id, str) or not provider_user_id:
        return None
    found = await _users(db, {"id": provider_user_id})
    if not found:
        return None
    provider = found[0]
    try:
        await require_provider_horse_access(db, provider, horse_id)
    except HTTPException:
        return None
    return provider


def _latest(visit: Dict[str, Any], horse_id: str) -> Optional[Dict[str, Any]]:
    mine = [r for r in visit.get("results") or [] if r.get("horse_id") == horse_id]
    return max(mine, key=lambda r: r.get("version") or 0) if mine else None


async def _claim(db, user: Dict[str, Any], request_id: str, ids: Any, session=None) -> List[Dict[str, Any]]:
    """The requester's own finished files, held by no message and no other request, claimed in the transaction that
    stores the request (``_save``). A file is one request's or one message's, never both (FF-31-R002's claim)."""
    if ids in (None, []):
        return []
    if not isinstance(ids, list) or not all(isinstance(i, str) and i for i in ids):
        raise HTTPException(422, FILES_NOT_USABLE)
    wanted = sorted(set(ids))
    if len(wanted) > ATTACHMENT_LIMIT:
        raise HTTPException(422, TOO_MANY_FILES)
    from core import attachment_scan
    claimable = {"id": {"$in": wanted}, "uploader_user_id": user["id"], "status": "uploaded",
                 "message_id": None, "inbox_root_id": None, "storage_provider": {"$ne": "protected_recovery"},
                 **attachment_scan.clean_clause()}   # FF-31-R002 PR B: evidence is a clean file, with the gate on
    claimed = await db.message_attachments.update_many({**claimable, "correction_request_id": None},
                                                       {"$set": {"correction_request_id": request_id}}, session=session)
    if claimed.modified_count != len(wanted):
        # The owner's own unused files, whatever their scan says (clean, with the recheck only a clean state bound to
        # the bytes scanned: B34; or infected) and whether or not someone withheld them.
        judged = ("scan_state", "scan_result.evidence.bound", "$nor", "withheld")
        theirs = {**{k: v for k, v in claimable.items() if k not in judged}, "correction_request_id": None}
        # Only when every file named is the owner's to use but for its scan or a withhold: a missing or used file is
        # the problem to tell them about first, as the composer and a reply do. Then a withheld one, which will never
        # be attached, whatever its scan says (the lead on #2110); then, with the gate on, one not found clean.
        files = db.message_attachments
        if claimed.modified_count + await files.count_documents(theirs, session=session) == len(wanted):
            if await files.count_documents({**theirs, "withheld": {"$exists": True}}, session=session):
                raise HTTPException(422, FILE_WITHHELD)
            if attachment_scan.enabled():
                raise HTTPException(422, attachment_scan.NOT_CLEAN)   # the owner's own file, not found clean
        raise HTTPException(422, FILES_NOT_USABLE)   # the transaction ends here, and with it any file it changed
    rows = await db.message_attachments.find({"correction_request_id": request_id},
                                             {"_id": 0, "id": 1, "filename": 1, "mime_type": 1},
                                             session=session).to_list(len(wanted))
    return sorted(rows, key=lambda r: wanted.index(r["id"]))


def _distinct(ids: Any) -> Any:
    """Each file id once, in the order named. Anything but a list of ids is passed on as it is, for the claim to
    refuse."""
    if isinstance(ids, list) and all(isinstance(i, str) and i for i in ids):
        return list(dict.fromkeys(ids))
    return ids


async def _recheck_objects(db, user: Dict[str, Any], ids: Any) -> None:
    """FF-31-R002 PR C (B34, review 5): with both switches on, each of the owner's clean files named is checked against
    the object retained now (one stat each) before the claim, so an object replaced since its verdict goes stale
    (pending) and the claim then refuses it as not clean. Malformed ids are left to the claim to refuse."""
    from core import attachment_scan_evidence
    if (not attachment_scan_evidence.rechecking() or not isinstance(ids, list) or not ids
            or len(ids) > ATTACHMENT_LIMIT or not all(isinstance(i, str) and i for i in ids)):
        return
    rows = await db.message_attachments.find(
        {"id": {"$in": sorted(set(ids))}, "uploader_user_id": user["id"], "status": "uploaded", "message_id": None,
         "correction_request_id": None}, {"_id": 0}).to_list(None)
    await attachment_scan_evidence.still_hold(db, rows)


async def _store(db, row: Dict[str, Any], session=None) -> None:
    await db[COLLECTION].insert_one(dict(row), session=session)


async def _transact(db, apply: Callable[[Any], Awaitable[None]]) -> None:
    """One transaction, as R008-A's writes run theirs. It needs a replica set."""
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    async with await db.client.start_session() as session:
        await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                       write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


async def _replayed(db, user: Dict[str, Any], operation_id: Optional[str], collection: str, record_id: str,
                    horse_id: str) -> Optional[Dict[str, Any]]:
    if not operation_id:
        return None
    saved = await db[COLLECTION].find_one({"requested_by_user_id": user["id"], "operation_id": operation_id}, {"_id": 0})
    if saved and (saved.get("collection"), saved.get("record_id"), saved.get("horse_id")) != (collection, record_id,
                                                                                               horse_id):
        raise HTTPException(409, OPERATION_USED)
    return saved


async def ask(db, user: Dict[str, Any], horse_id: str, body: Dict[str, Any], *, now: str) -> tuple:
    """Returns (request as its requester reads it, created)."""
    _gate()
    if _is_staff_or_provider(user):
        raise HTTPException(403, OWNERS_ASK)
    from core.authorship import reads_as_owner
    from core.horse_ledger_grants import owns_in_own_right
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    if not horse or not await reads_as_owner(db, user, horse):
        raise HTTPException(404, "Horse not found")
    collection, record_id = body.get("collection"), body.get("record_id")
    if collection not in ASKABLE or not isinstance(record_id, str) or not record_id:
        raise HTTPException(422, NOT_ASKABLE)
    reason = cc._reason(body.get("reason"))
    operation_id = _operation(body.get("operation_id"))
    await _ensure_indexes(db)
    saved = await _replayed(db, user, operation_id, collection, record_id, horse_id)
    if saved:
        return await for_requester(db, user, await _resumed(db, saved, horse, now=now)), False
    row: Dict[str, Any] = {
        "id": new_id(), "horse_id": horse_id, "horse_name": horse.get("name"), "collection": collection,
        "record_id": record_id, "reason": reason, "requested_by_user_id": user["id"],
        "requested_by_name": user.get("full_name") or None,
        "requested_as": "owner" if await owns_in_own_right(db, user, horse) else "guardian",
        "operation_id": operation_id, "status": PENDING, "created_at": now, "updated_at": now}
    if collection == PROVIDER_ROWS:
        row.update(await _provider_part(db, horse, record_id, body.get("result_version")))
    else:
        from core import shared_visit_records   # G-071: the entry as this requester was shown it
        reader = user if collection == shared_visit_records.VET else None
        row.update(await _barn_part(db, horse, collection, record_id, body, reader=reader))
    if row["status"] == UNRESOLVED:   # nobody here can review it: asking the same again is the one already kept
        kept = await db[COLLECTION].find_one(
            {"requested_by_user_id": user["id"], "collection": collection, "record_id": record_id, "horse_id": horse_id,
             "kind": row.get("kind"), "changes": row.get("changes"), "state": row.get("state"),   # the same question
             "status": UNRESOLVED, "unresolved_because": row.get("unresolved_because")},
            {"_id": 0})
        if kept:
            return await for_requester(db, user, kept), False
    try:
        await _save(db, user, row, body.get("attachment_ids"))
    except (HTTPException, DuplicateKeyError) as refused:
        # The same operation sent twice at once: the first one saved is this request (its files are its own).
        saved = await _replayed(db, user, operation_id, collection, record_id, horse_id)
        if saved:
            return await for_requester(db, user, await _resumed(db, saved, horse, now=now)), False
        if isinstance(refused, DuplicateKeyError):
            raise HTTPException(409, ALREADY_ASKED) from None
        raise
    if row["status"] == PENDING:
        row = await _after_saving(db, row, horse, now=now)
    return await for_requester(db, user, row), True


async def _after_saving(db, row: Dict[str, Any], horse: Dict[str, Any], *, now: str) -> Dict[str, Any]:
    """What follows a waiting request's commit, which never fails the saved request. Its entry is read again (14a: a
    correction that moved it on while this was saved makes it stale), then the request as stored: a reviewer quicker
    than this read may have answered it already, and that is what it says. Only a request read back as still waiting
    tells anyone it was asked. If it can't be read back, its status is unknown: it is answered as saved and nobody is
    told on a status nobody verified; sending it again (the same operation) tells them then (``_resumed``), and
    meanwhile its receipt reads as not told (``_not_told``)."""
    try:
        if await _changed_while_saving(db, row):
            await went_stale(db, [row], now=now)
        stored = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})
    except Exception:  # noqa: BLE001
        log.exception("clinical correction request: the saved request could not be read back")
        return row
    if not stored:
        return row
    if stored["status"] != PENDING:
        return stored
    # Each reviewer is told only while it still waits (``_write_while_waiting``), and it is answered as stored after
    # that: a decision landing while they were being told is what it says.
    state = await _notify_deciders(db, stored, horse, now=now)
    try:
        return await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}) or {**stored, "notification": state}
    except Exception:  # noqa: BLE001
        log.exception("clinical correction request: the saved request could not be read back after its notices")
        return {**stored, "notification": state}


async def _resumed(db, saved: Dict[str, Any], horse: Dict[str, Any], *, now: str) -> Dict[str, Any]:
    """A saved request sent again: if it still waits and its first send never told anyone (it stopped after the commit),
    the reviewers are told now, read as every send reads them (``_notify_deciders``): someone the owner side removed
    before that read, or a provider whose grant has ended, is not told (FD-27). A request that can no longer be
    applied is closed first (``_repaired``). Each notice is written once per person, so a repeat tells nobody twice."""
    saved = await _repaired(db, saved)
    if saved.get("status") != PENDING or saved.get("route") not in (BARN, PROVIDER) or saved.get("notification"):
        return saved
    state = await _notify_deciders(db, saved, horse, now=now)
    return {**saved, "notification": state}


async def _save(db, user: Dict[str, Any], row: Dict[str, Any], attachment_ids: Any) -> None:
    """Claims the files and stores the request in one transaction: both commit or neither does. So a file is never held
    by a request that doesn't exist, a stored request never loses a file, and there is nothing to release, whatever
    fails and whenever (CodeRabbit on #1702). Two sends racing for one file meet in the transaction: the later one is
    refused once the first commits, and ``ask`` then answers it with the request the first saved."""
    if row["status"] == PENDING and await db[COLLECTION].find_one(
            {"requested_by_user_id": user["id"], "collection": row["collection"], "record_id": row["record_id"],
             "horse_id": row["horse_id"], "status": PENDING}, {"_id": 1}):
        raise HTTPException(409, ALREADY_ASKED)

    from core import horse_identity_requests as identity
    # 4972799289: the files named, each once, so the recheck and the claim judge the same list. A file named six times
    # is one file, under the limit: it must not skip the recheck that the claim, counting it once, then trusts.
    attachment_ids = _distinct(attachment_ids)
    await _recheck_objects(db, user, attachment_ids)

    async def apply(session) -> None:
        files = await _claim(db, user, row["id"], attachment_ids, session=session)
        row.update(attachment_ids=[f["id"] for f in files], attachments=files)
        await _store(db, row, session=session)
        # A merge of this profile writes the horse's serial in its own transaction too (routes/horses.merge_horse), so
        # the two can't commit past each other: a merge that is the later one starts again. Where a merge moves
        # records (merge_moves_records on), it then reads a waiting request, which holds it; a waiting request saved
        # after the merge is closed when next read, once the merge's run has moved its entry (``_repaired``). Where
        # it moves none, it reads no hold, and a waiting request stays where it was asked, to be decided there. A
        # request kept unresolved from the start holds no merge and is never closed: it stays as a record.
        await identity.bump_serial(db, row["horse_id"], session)

    try:
        await identity.ensure_serial(db, row["horse_id"])   # outside the transaction, which then only updates it
        await _transact(db, apply)
    except (HTTPException, DuplicateKeyError):
        raise
    except Exception:
        # The commit's answer may have been lost. If the request is there, it and its files stand; if it isn't, the
        # transaction left nothing behind.
        if await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 1}):
            return
        raise


async def _changed_while_saving(db, row: Dict[str, Any]) -> bool:
    """A barn entry read again once its request is stored: a correction that committed in between ran its own stale
    scan before this row existed, so this one is checked here. One committing after this read finds the stored row."""
    if row.get("route") != BARN:
        return False
    entry = await db[row["collection"]].find_one({"id": row["record_id"]}, {"_id": 0, "correction_version": 1})
    return bool(entry) and cc.version(entry) != row.get("record_version")


async def _barn_part(db, horse: Dict[str, Any], collection: str, record_id: str, body: Dict[str, Any], *,
                     reader: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from core import shared_visit_records as svr
    here = {"id": record_id, "horse_id": horse["id"]}
    # G-071: a vet visit for several horses is stored once, under its first horse; the owner of any horse on it asks
    listed = svr.listing_every_horse(here) if collection == svr.VET else here
    entry = await db[collection].find_one(not_archived(listed),
                                          {"_id": 0})
    if not entry or entry.get("correction_state") == cc.WRONG_HORSE or entry.get(cc.REMOVED_COPY):
        raise HTTPException(404, "Record not found")   # read as removed, or not this horse's
    if entry.get("correction_state") in cc.MARKED:
        raise HTTPException(409, cc.MARKED_ALREADY.format(label=cc.LABELS[entry["correction_state"]]))
    kind = body.get("kind")
    if kind not in KINDS[collection]:
        raise HTTPException(422, NOT_A_KIND)
    part: Dict[str, Any] = {"kind": kind, "barn_id": entry.get("barn_id"), "record_version": cc.version(entry)}
    if kind == TYPED_WRONG:
        # G-071: what the request differs from is the entry as the requester (``reader``) reads it: this horse, which
        # they may ask about, and their own horses. On a visit shared with another family's horse its held fields read
        # as held, so a request is never refused for matching a value the requester was not shown: the refusal would
        # say what that value is.
        seen = entry
        if reader is not None:
            mine = await svr.own_horses_on(db, reader, [entry], horse.get("barn_id")) | {horse["id"]}
            seen = svr.for_reader(entry, mine, collection, prefer=horse["id"])
        part["changes"] = _changes(collection, seen, body.get("changes"))
    elif kind == MARKING:
        if body.get("state") not in cc.MARKED:
            raise HTTPException(422, cc.NOT_A_MARK)
        part["state"] = body["state"]
    if kind == FINDING:
        return {**part, "route": NOBODY, "status": UNRESOLVED, "unresolved_because": VET_NOT_HERE}
    deciders = await barn_deciders(db, entry, horse)
    if not deciders:
        return {**part, "route": NOBODY, "status": UNRESOLVED, "unresolved_because": NO_REVIEWER_HERE}
    return {**part, "route": BARN, "decider_user_ids": deciders}


async def _provider_part(db, horse: Dict[str, Any], visit_id: str, result_version: Any) -> Dict[str, Any]:
    visit = await db[PROVIDER_ROWS].find_one({"id": visit_id, "horse_ids": horse["id"]}, {"_id": 0})
    latest = _latest(visit, horse["id"]) if visit else None
    if not latest:
        raise HTTPException(404, "Result not found")
    if result_version != latest.get("version") or isinstance(result_version, bool):
        raise HTTPException(409, RESULT_CHANGED)
    part = {"kind": RESULT, "barn_id": visit.get("barn_id"), "record_version": latest["version"],
            "result_version": latest["version"], "service": visit.get("service")}
    provider = await _provider_with_grant(db, visit.get("provider_user_id"), horse["id"])
    if not provider:
        return {**part, "route": NOBODY, "status": UNRESOLVED, "unresolved_because": PROVIDER_GONE}
    return {**part, "route": PROVIDER, "decider_user_ids": [provider["id"]]}


# ---------------- Telling people ----------------

def _what(row: Dict[str, Any]) -> str:
    if row.get("collection") == PROVIDER_ROWS:
        return f"a visit result ({row.get('service') or 'a visit'})"
    return "a vet record" if row.get("collection") == "vet_records" else "an injury"


async def _tell(db, row: Dict[str, Any], *, user_ids: List[str], event: str, title: str, summary: str,
                link: Callable[[str], str], now: str, while_waiting: bool = False) -> List[str]:
    """A bell notice to each person, through the minor rules (hlc_notices.routed). Once per person per event. Returns
    who was told: one notice that fails never undoes another already written (it raises only if none was).
    ``while_waiting``: each notice is written only while the request still waits (``_write_while_waiting``), and once
    it doesn't, nobody else is told."""
    from core import hlc_notices, in_app_notices
    routed = await hlc_notices.routed(db, barn_id=row.get("barn_id"), user_ids=user_ids)
    key = f"clinical_request:{row['id']}"
    told, failed = [], None
    for uid, as_guardian in routed:
        notice = {"id": f"{key}:{event}:{uid}", "user_id": uid, "barn_id": row.get("barn_id"), "event_id": key,
                  "event_type": event, "category": CATEGORY,
                  "title": hlc_notices.GUARDIAN_TITLE if as_guardian else title[:200],
                  "summary": hlc_notices.GUARDIAN_SUMMARY if as_guardian else summary[:300],
                  "link": link(uid), "link_label": "Open", "subject_horse_ids": [row["horse_id"]], "occurred_at": now,
                  "read_at": None, "created_at": now}
        try:
            if while_waiting:
                if not await _write_while_waiting(db, row["id"], notice):
                    break   # answered or withdrawn meanwhile
            else:
                await in_app_notices.update_one(db, {"id": notice["id"]}, {"$setOnInsert": notice}, upsert=True,
                                                already_routed=True)
            told.append(uid)
        except Exception as exc:  # noqa: BLE001 - the others are still told
            log.exception("clinical correction request: a notice was not written")
            failed = exc
    if failed is not None and not told:
        raise failed
    return told


async def _write_while_waiting(db, request_id: str, notice: Dict[str, Any]) -> bool:
    """One reviewer's "a correction was asked for" notice, written only while the request still waits: in one
    transaction with a write to the request itself. So a decision or withdrawal landing at the same moment either comes
    first, and this person is never told of a request already closed, or comes after the notice. False when it no
    longer waits."""
    from core import in_app_notices
    waiting = {"still": True}

    async def apply(session) -> None:
        held = await db[COLLECTION].update_one({"id": request_id, "status": PENDING}, {"$inc": {"notify_serial": 1}},
                                               session=session)
        waiting["still"] = bool(held.matched_count)
        if waiting["still"]:
            await in_app_notices.update_one(db, {"id": notice["id"]}, {"$setOnInsert": notice}, upsert=True,
                                            already_routed=True, session=session)

    await _transact(db, apply)
    return waiting["still"]


async def _keep(db, row: Dict[str, Any], field: str, state: Dict[str, Any]) -> None:
    """A notice's state, kept beside the decision: a failure to keep it never fails the request or decision already
    saved (the receipt then reads as never kept, ``_not_told``)."""
    try:
        await db[COLLECTION].update_one({"id": row["id"]}, {"$set": {field: state}})
    except Exception:  # noqa: BLE001
        log.exception("clinical correction request: the %s state was not kept", field)


async def _reviewers_now(db, row: Dict[str, Any]) -> List[str]:
    """Who may review a waiting request, read now: the provider it went to, while their grant on the horse stands, or
    whoever may correct the barn's entry as the entry and its horse stand."""
    if row.get("route") == PROVIDER:
        provider = (row.get("decider_user_ids") or [None])[0]
        return [provider] if await _provider_with_grant(db, provider, row["horse_id"]) else []
    entry, horse = await _entry_and_horse(db, row)
    return await barn_deciders(db, entry, horse) if entry and horse else []


async def _notify_deciders(db, row: Dict[str, Any], horse: Dict[str, Any], *, now: str) -> Dict[str, Any]:
    """Saving and notifying are separate (14b): the request stands whatever happens here, a failed read of its
    reviewers included (it is kept as not told). Who is told is read here, once, just before the first notice, on the
    first send and on a resend alike (FD-27; CodeRabbit on #1702): for a barn entry whoever may correct it now, not the
    list kept when it was asked (``decider_user_ids``); for a provider's result the provider kept there, only while
    their grant stands. Someone removed before that read is not told. Someone removed after it still is (each notice's
    transaction checks only that the request waits), and a notice already written is not taken back."""
    who = "A guardian of the owner" if row.get("requested_as") == "guardian" else "The owner"
    provider = row.get("route") == PROVIDER
    try:
        told = await _tell(
            db, row, user_ids=await _reviewers_now(db, row), event=ASKED, while_waiting=True,
            title=f"{horse.get('name') or 'A horse'}: a correction was asked for",
            summary=f"{who} ({row.get('requested_by_name') or 'owner'}) asked about {_what(row)}: {row['reason']}",
            link=(lambda _u: "/dashboard/service-provider") if provider else (
                lambda _u: f"/horses/{row['horse_id']}?tab=health"), now=now)
        state = {"state": NOTIFIED, "at": now} if told else {"state": NOT_NOTIFIED, "reason": "no_decider", "at": now}
    except Exception:  # noqa: BLE001 - the request is saved; it says it wasn't sent
        log.exception("clinical correction request: telling the deciders failed")
        state = {"state": NOT_NOTIFIED, "reason": "delivery_failed", "at": now}
    await _keep(db, row, "notification", state)
    return state


async def _tell_the_requester(db, row: Dict[str, Any], *, now: str) -> None:
    """The decision's own notice, kept apart from it: a failure never undoes the decision."""
    try:
        # Someone who no longer reads the horse as its owner side is told no more than their receipt says.
        limited = await _limited(db, row)
        horse = "a horse you can no longer open" if limited else (row.get("horse_name") or "your horse")
        told = await _tell(db, row, user_ids=[row["requested_by_user_id"]], event=ANSWERED,
                           title=f"Your correction request for {horse} was answered",
                           summary=_words(row, limited=limited), link=lambda _u: MY_REQUESTS, now=now)
        state = {"state": NOTIFIED, "at": now} if told else {"state": NOT_NOTIFIED, "reason": "requester_unreachable",
                                                             "at": now}
    except Exception:  # noqa: BLE001
        log.exception("clinical correction request: telling the requester failed")
        state = {"state": NOT_NOTIFIED, "reason": "delivery_failed", "at": now}
    await _keep(db, row, "outcome_notice", state)


# ---------------- What each reader sees ----------------

def _waiting(row: Dict[str, Any], newer: Optional[Dict[str, Any]], state: str) -> str:
    """A waiting request, as its requester reads it. ``state``: why it can't be decided as asked, if it can't."""
    if state == "gone":
        return PROVIDER_GONE_WORDS
    if state == "merged":
        return MERGED_WORDS
    if state == "moved":
        return MOVED_WORDS
    if state == "changed":
        return CHANGED_SINCE_WORDS
    if state == "nobody":
        return NO_REVIEWER
    if row.get("route") == PROVIDER:
        words = NEWER_RESULT.format(day=str(newer.get("recorded_at") or "")[:10]) if newer else WITH_THE_PROVIDER
    else:
        words = WAITING_FOR_THE_BARN
    return words + (NOT_TOLD if _not_told(row) else "")


NOTICE_GRACE = timedelta(minutes=2)


def _not_told(row: Dict[str, Any]) -> bool:
    """14b: nobody who decides it was told, or the send never kept whether it told anyone (it stopped between saving
    the request and keeping its notice state) once it has had time to."""
    state = (row.get("notification") or {}).get("state")
    if state:
        return state == NOT_NOTIFIED
    try:
        saved = datetime.fromisoformat(str(row.get("created_at")).replace("Z", "+00:00"))
    except ValueError:
        return True
    saved = saved if saved.tzinfo else saved.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - saved > NOTICE_GRACE


def _words(row: Dict[str, Any], *, limited: bool, newer: Optional[Dict[str, Any]] = None, state: str = "") -> str:
    status, decision = row.get("status"), row.get("decision") or {}
    if status == PENDING:
        return _waiting(row, newer, state)
    if status == APPLIED:
        if row.get("route") == PROVIDER:   # a limited receipt shows no later result, not even its date
            return CORRECTED_WORDS if limited else PROVIDER_ANSWERED.format(day=str(decision.get("answered_at") or "")[:10])
        result = decision.get("result")
        words = MARKED_WORDS.format(label=cc.LABELS[result]) if result in cc.LABELS else CORRECTED_WORDS
        return words + ("" if decision.get("as_asked", True) or limited else NOT_AS_ASKED)
    if status == DECLINED:
        return DECLINED_LIMITED_WORDS if limited else DECLINED_WORDS.format(explanation=decision.get("explanation"))
    if status == UNRESOLVED:
        return UNRESOLVED_WORDS.get(row.get("unresolved_because"), NO_REVIEWER)
    if status == STALE:   # a limited receipt says nothing of a move
        return STALE_WORDS if limited else STALE_BECAUSE.get(row.get("stale_because"), STALE_WORDS)
    return WITHDRAWN_WORDS


SHOWN = ("id", "horse_id", "horse_name", "collection", "record_id", "result_version", "kind", "changes", "state",
         "reason", "status", "created_at", "updated_at")


async def _newer(db, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A waiting provider request whose result has a newer version: 14a's renewed review, not an answer."""
    if row.get("route") != PROVIDER or row.get("status") != PENDING:
        return None
    visit = await db[PROVIDER_ROWS].find_one({"id": row["record_id"]}, {"_id": 0, "results": 1})
    latest = _latest(visit or {}, row["horse_id"])
    if latest and (latest.get("version") or 0) > (row.get("result_version") or 0):
        return {"version": latest["version"], "recorded_at": latest.get("recorded_at")}
    return None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _cant_apply(row: Dict[str, Any], entry: Dict[str, Any], horse: Optional[Dict[str, Any]]) -> str:
    """Why a waiting barn request can never be applied as asked, or "" when it can: its entry is no longer on the
    request's horse ("merged": a duplicate merge moved the entry to the profile that was kept, CodeRabbit on #1702);
    its horse has left the barn that entered the entry ("moved"); or the entry changed since it was asked
    ("changed", 14a). A visit for several horses is on each of them (G-071): its ``horse_ids`` count, as a merge
    rewrites them too."""
    others = entry.get("horse_ids")
    if row.get("horse_id") not in {entry.get("horse_id"), *(others if isinstance(others, list) else [])}:
        return "merged"
    if horse and entry.get("barn_id") != horse.get("barn_id"):
        return "moved"
    return "changed" if cc.version(entry) != row.get("record_version") else ""


async def _repaired(db, row: Dict[str, Any]) -> Dict[str, Any]:
    """14a's recovery, when a waiting barn request is read by someone who may read it. It is made stale here, and its
    requester told, when it can never be applied as asked (``_cant_apply``): its entry was merged onto another profile
    (whose staff correct it there, on a request asked there), its horse left the barn that entered the entry (R008-A
    lets nobody correct it then), or its entry has changed and the change's own follow-up missed it. For the first
    two the words say which, and where to ask again. So it never stays stored as waiting, holding a merge or refusing
    a new ask. Returns the request as stored now. A failure leaves it as it was: it still reads as merged, moved or
    changed (``_blocked``) and can never be applied (``to_apply``)."""
    if row.get("status") != PENDING or row.get("route") != BARN:
        return row
    try:
        entry, horse = await _entry_and_horse(db, row)
        why = _cant_apply(row, entry, horse) if entry else ""
        if not why:
            return row
        await went_stale(db, [row], now=_now(), because=None if why == "changed" else why)
        return await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}) or row
    except Exception:  # noqa: BLE001
        log.exception("clinical correction request: a changed request could not be made stale")
        return row


async def _blocked(db, row: Dict[str, Any], *, reviewers: bool = False) -> str:
    """Why a waiting request can't be decided as asked, read now: its provider no longer holds a grant on the horse
    ("gone"), its entry was merged onto another profile ("merged"), its horse has left the barn that entered the entry
    ("moved"), the entry changed since ("changed", 14a, however it changed: a move's copy writes its version too), or,
    read for its requester (``reviewers``), nobody who may correct it is left (the owner side removed them, say:
    "nobody", 14c). Empty when it can."""
    if row.get("status") != PENDING:
        return ""
    if row.get("route") == PROVIDER:
        provider = (row.get("decider_user_ids") or [None])[0]
        return "" if await _provider_with_grant(db, provider, row["horse_id"]) else "gone"
    if row.get("route") != BARN:
        return ""
    entry, horse = await _entry_and_horse(db, row)
    if not entry or not horse:
        return ""
    why = _cant_apply(row, entry, horse)
    if why:
        return why
    return "nobody" if reviewers and not await barn_deciders(db, entry, horse) else ""


async def _shown(db, row: Dict[str, Any], *, limited: bool, requester: bool = False) -> Dict[str, Any]:
    # A limited receipt says nothing the horse's records have shown since: no newer result, no move, no change.
    newer = None if limited else await _newer(db, row)
    decision = row.get("decision") or {}
    words = _words(row, limited=limited, newer=newer,
                   state="" if limited else await _blocked(db, row, reviewers=requester))
    from core import attachment_scan   # FF-31-R002 PR B: evidence is listed only once it's clean, with the gate on
    files = await attachment_scan.clean_attachments_of(
        db, {"attachments": [dict(a) for a in row.get("attachments") or []]})
    out = {**{k: row.get(k) for k in SHOWN if row.get(k) is not None and not (limited and k == "horse_name")},
           "attachments": files["attachments"], "words": words,
           "decided_at": decision.get("at"), "limited": limited}
    if newer:
        out["newer_result"] = newer
    if not limited and row.get("status") == DECLINED:
        out["explanation"] = decision.get("explanation")
    return out


async def _limited(db, row: Dict[str, Any], user: Optional[Dict[str, Any]] = None) -> bool:
    """Whether the requester no longer reads the horse as its owner side."""
    from core.authorship import reads_as_owner
    if user is None:
        found = await _users(db, {"id": row.get("requested_by_user_id")})
        if not found:
            return True
        user = found[0]
    horse = await db.horses.find_one({"id": row.get("horse_id")}, {"_id": 0})
    return not horse or not await reads_as_owner(db, user, horse)


async def for_requester(db, user: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    """The requester's receipt. Once they no longer read the horse as its owner side, a limited one: what they asked,
    why and what came of it, without the barn's or the provider's words."""
    return await _shown(db, row, limited=await _limited(db, row, user), requester=True)


async def _entry_and_horse(db, row: Dict[str, Any]):
    horse = await db.horses.find_one({"id": row.get("horse_id")}, {"_id": 0})
    entry = await db[row["collection"]].find_one({"id": row.get("record_id")}, {"_id": 0}) \
        if row.get("collection") in BARN_ROWS else None
    return entry, horse


async def sees_as_decider(db, user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """Staff who may correct the entry (never anyone the owner side removed) read a barn request, or one nobody here can
    review; the provider it went to reads theirs while their grant stands."""
    if row.get("route") == PROVIDER:
        return user.get("id") in (row.get("decider_user_ids") or []) and \
            await _provider_with_grant(db, user.get("id"), row["horse_id"]) is not None
    if row.get("collection") not in BARN_ROWS or not barn_scope.is_barn_staff(user):
        return False
    entry, horse = await _entry_and_horse(db, row)
    return bool(entry and horse and not _fenced(user, horse) and cc.refusal(user, entry, horse) is None)


async def _fenced_on_the_visit(db, user: Dict[str, Any], entry: Dict[str, Any]) -> bool:
    """FD-27, as the correction reads the entry (routes/care.py, _clinical_row): one naming a horse whose owner removed
    this member of staff is closed to their corrections under every horse on it."""
    from core import shared_visit_records as svr
    from core.horse_scope import fenced_horse_ids
    return bool(set(await fenced_horse_ids(db, user)) & set(svr.named_horses(entry)))


async def for_decider(db, user: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    out = await _shown(db, row, limited=False)
    out.update(requested_by_name=row.get("requested_by_name"), requested_as=row.get("requested_as"),
               record_version=row.get("record_version"),
               can_decide=row.get("status") == PENDING and row.get("route") in (BARN, PROVIDER))
    if row.get("collection") in BARN_ROWS:
        entry, horse = await _entry_and_horse(db, row)
        out["changed_since"] = bool(entry) and cc.version(entry) != row.get("record_version")
        # 3b, the screen half: how much of the request this reader may apply, judged on its horse as applying it is. A
        # marking labels every horse's record, so it needs ALL.
        level = await cc.apply_level(db, user, row["collection"], entry, horse) \
            if entry and out["can_decide"] and barn_scope.is_barn_staff(user) else None
        if level and await _fenced_on_the_visit(db, user, entry):
            level = None
        only_held = row.get("kind") == MARKING or cc.asks_only_held(row["collection"], row.get("changes"))
        if level == cc.SHARED and only_held:
            level = None   # someone with the request's horse alone may decline it, not apply it
        if level:
            out["can_apply"] = level
    return out


async def for_horse(db, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    """The horse's requests, as this reader may see them. The owner side reads its own, and whether it may ask."""
    _gate()
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    rows = await db[COLLECTION].find({"horse_id": horse_id}, {"_id": 0}).sort("created_at", -1).to_list(200)
    from core.provider_access import is_provider_user, require_provider_horse_access
    if barn_scope.is_barn_staff(user):
        if user.get("barn_id") != horse.get("barn_id") or _fenced(user, horse):
            raise HTTPException(404, "Horse not found")
        # Recovery only on the requests this reader may read.
        seen = [await _repaired(db, r) for r in rows if await sees_as_decider(db, user, r)]
        return {"can_ask": False, "requests": [await for_decider(db, user, r) for r in seen]}
    if is_provider_user(user):
        await require_provider_horse_access(db, user, horse_id)
        return {"can_ask": False, "requests": [await for_decider(db, user, r) for r in rows
                                               if r.get("route") == PROVIDER and await sees_as_decider(db, user, r)]}
    from core.authorship import reads_as_owner
    if not await reads_as_owner(db, user, horse):
        raise HTTPException(404, "Horse not found")
    own = [await _repaired(db, r) for r in rows if r.get("requested_by_user_id") == user.get("id")]
    return {"can_ask": True, "requests": [await _shown(db, r, limited=False, requester=True) for r in own]}


async def for_staff(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The barn's waiting and unresolved requests on its own entries that this member of staff would see on each horse:
    one read for a screen listing many horses."""
    _gate()
    if not barn_scope.is_barn_staff(user):
        raise HTTPException(404, "Not found")
    rows = await db[COLLECTION].find({"barn_id": user.get("barn_id"), "collection": {"$in": list(BARN_ROWS)},
                                      "status": {"$in": [PENDING, UNRESOLVED]}}, {"_id": 0}) \
        .sort("created_at", -1).to_list(500)
    # Recovery only on the requests this reader may read; one it closes leaves the list.
    seen = [await _repaired(db, r) for r in rows if await sees_as_decider(db, user, r)]
    return [await for_decider(db, user, r) for r in seen if r.get("status") in (PENDING, UNRESOLVED)]


RECEIPT_LIMIT = 200
BAD_CURSOR = "That page of requests can't be read. Open My Requests again."


def _cursor(row: Dict[str, Any]) -> str:
    return f"{row.get('created_at') or ''}|{row.get('id') or ''}"


def _before(cursor: Any) -> Dict[str, Any]:
    """Receipts older than the last one a page showed: by when it was asked, then by id."""
    if not isinstance(cursor, str) or "|" not in cursor or len(cursor) > 200:
        raise HTTPException(422, BAD_CURSOR)
    at, _, last = cursor.partition("|")
    return {"$or": [{"created_at": {"$lt": at}}, {"created_at": at, "id": {"$lt": last}}]}


def _page(waiting: List[Dict[str, Any]], rest: List[Dict[str, Any]]) -> tuple:
    """(one page's rows, newest first; the cursor of the next page, or None). ``rest`` is read one past the limit. A
    request that stopped waiting between the two reads is in both: it is listed once, as the later read has it."""
    shown = rest[:RECEIPT_LIMIT]
    later = {r["id"] for r in rest}
    rows = sorted([r for r in waiting if r["id"] not in later] + shown,
                  key=lambda r: (str(r.get("created_at") or ""), str(r.get("id") or "")), reverse=True)
    return rows, (_cursor(shown[-1]) if len(rest) > RECEIPT_LIMIT else None)


async def mine(db, user: Dict[str, Any], before: Any = None) -> tuple:
    """My Requests: (receipts, newest first, on any horse; the cursor of the next page, or None). The first page lists
    every waiting request, so one never drops off while it can be withdrawn (one per person per entry, so they're
    bounded), and the newest ``RECEIPT_LIMIT`` of the rest (decided, withdrawn, stale, or kept unresolved). ``before``
    is a cursor a page returned: the next ``RECEIPT_LIMIT`` of the rest, so every receipt can be reached."""
    _gate()
    mine_only = {"requested_by_user_id": user.get("id")}
    older = _before(before) if before not in (None, "") else {}
    waiting = [] if older else [await _repaired(db, r) for r in await db[COLLECTION].find(
        {**mine_only, "status": PENDING}, {"_id": 0}).to_list(None)]
    rest = await db[COLLECTION].find({**mine_only, "status": {"$ne": PENDING}, **older}, {"_id": 0}) \
        .sort([("created_at", -1), ("id", -1)]).to_list(RECEIPT_LIMIT + 1)
    rows, following = _page(waiting, rest)
    return [await for_requester(db, user, r) for r in rows], following


# ---------------- Deciding ----------------

async def _readable(db, user: Dict[str, Any], request_id: str) -> Dict[str, Any]:
    """The request, for someone who reads it: its requester, or whoever it went to. Anyone else: not found."""
    _gate()
    row = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})
    if not row:
        raise HTTPException(404, NOT_FOUND)
    if row.get("requested_by_user_id") == user.get("id"):
        return row
    if not await sees_as_decider(db, user, row):
        raise HTTPException(404, NOT_FOUND)
    return row


async def _deciding(db, user: Dict[str, Any], request_id: str, route: Optional[str] = None) -> Dict[str, Any]:
    row = await _readable(db, user, request_id)
    if row.get("requested_by_user_id") == user.get("id"):
        raise HTTPException(403, NOT_YOURS_TO_DECIDE)
    if row.get("route") == NOBODY:
        raise HTTPException(409, NOBODY_DECIDES)
    if route and row.get("route") != route:
        raise HTTPException(404, NOT_FOUND)
    if row.get("status") != PENDING:
        raise HTTPException(409, NOT_WAITING)
    return row


def _decision(user: Dict[str, Any], now: str, **more) -> Dict[str, Any]:
    return {"by_user_id": user.get("id"), "by_name": user.get("full_name") or None, "by_role": user.get("role") or None,
            "at": now, **more}


async def _close(db, row: Dict[str, Any], status: str, decision: Dict[str, Any], *, now: str) -> Dict[str, Any]:
    done = await db[COLLECTION].update_one({"id": row["id"], "status": PENDING}, {"$set": {
        "status": status, "decision": decision, "updated_at": now, "outcome_notice": {"state": "sending", "at": now}}})
    if not done.matched_count:
        raise HTTPException(409, NOT_WAITING)
    saved = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})
    await _tell_the_requester(db, saved, now=now)
    return saved


async def decline(db, user: Dict[str, Any], request_id: str, explanation: Any, *, now: str) -> Dict[str, Any]:
    row = await _deciding(db, user, request_id)
    why = _explanation(explanation)
    return await for_decider(db, user, await _close(db, row, DECLINED, _decision(user, now, explanation=why), now=now))


async def answer(db, user: Dict[str, Any], request_id: str, version: Any, *, now: str) -> Dict[str, Any]:
    """The provider links the newer result they recorded that answers the request."""
    row = await _deciding(db, user, request_id, route=PROVIDER)
    visit = await db[PROVIDER_ROWS].find_one({"id": row["record_id"]}, {"_id": 0, "results": 1})
    linked = [r for r in (visit or {}).get("results") or [] if r.get("horse_id") == row["horse_id"]
              and r.get("version") == version and not isinstance(version, bool)]
    if not linked or version <= (row.get("result_version") or 0):
        raise HTTPException(422, NOT_AN_ANSWER)
    decision = _decision(user, now, answered_by_version=version, answered_at=linked[0].get("recorded_at") or now)
    return await for_decider(db, user, await _close(db, row, APPLIED, decision, now=now))


async def withdraw(db, user: Dict[str, Any], request_id: str, *, now: str) -> Dict[str, Any]:
    _gate()
    row = await db[COLLECTION].find_one({"id": request_id, "requested_by_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, NOT_FOUND)
    done = await db[COLLECTION].update_one({"id": request_id, "status": PENDING},
                                           {"$set": {"status": WITHDRAWN, "updated_at": now, "withdrawn_at": now}})
    if not done.matched_count:
        raise HTTPException(409, NOT_WAITING)
    return await for_requester(db, user, await db[COLLECTION].find_one({"id": request_id}, {"_id": 0}))


# ---------------- When the person who asked deletes their account (core/account_lifecycle._request_modules) ----------
# An applied request is part of the entry's history and stays whole. On any other, the name and the reason go; what was
# asked for stays, with the decision and its explanation.
PERSON_FIELDS = ("requested_by_user_id",)
DELETED_NAME = "Deleted User"


def unforgotten(people: Any) -> Dict[str, Any]:
    """The requests still to clear for ``people``, a deleted account's id or a filter on one."""
    return {"requested_by_user_id": people, "status": {"$ne": APPLIED},
            "$or": [{"status": PENDING}, {"requested_by_name": {"$nin": [None, DELETED_NAME]}},
                    {"reason": {"$ne": None}}]}


async def forget_person(db, uid: str) -> None:
    """Clear a person whose account is being deleted, whether or not the feature is on. A waiting request is withdrawn
    in the same write, as ``withdraw`` does and with nobody told. One applied at that moment wins, and stays whole."""
    now = _now()
    cleared = {"requested_by_name": DELETED_NAME, "reason": None}
    await db[COLLECTION].update_many({"requested_by_user_id": uid, "status": PENDING}, {
        "$set": {**cleared, "status": WITHDRAWN, "updated_at": now, "withdrawn_at": now}})
    await db[COLLECTION].update_many(unforgotten(uid), {"$set": cleared})


# ---------------- Accepting through R008-A ----------------

async def to_apply(db, user: Dict[str, Any], collection: str, entry: Dict[str, Any], horse: Optional[Dict[str, Any]],
                   request_id: Any, *, now: str) -> Dict[str, Any]:
    """The request a correction or marking of ``entry`` answers. It must still wait, and the entry must be as it was when
    asked (14a): otherwise it goes stale, its requester is told, and nothing is written. On a visit for several horses
    it is judged on the horse it was asked from, whose people apply it (3b), so they get this far."""
    row = await db[COLLECTION].find_one({"id": request_id, "collection": collection, "record_id": entry["id"]},
                                        {"_id": 0}) if isinstance(request_id, str) else None
    asked_on = await cc.asked_horse(db, row, horse)
    refused = cc.refusal(user, entry, horse)
    if refused and (asked_on is horse or cc.refusal(user, entry, asked_on)):
        raise HTTPException(403, refused)
    if not row:
        raise HTTPException(404, NOT_FOUND)
    if row.get("route") != BARN:
        raise HTTPException(409, NOBODY_DECIDES)
    if row.get("status") != PENDING:
        raise HTTPException(409, NOT_WAITING)
    why = _cant_apply(row, entry, asked_on)   # merged onto another profile, its horse moved, or changed since asked
    if why:
        await went_stale(db, [row], now=now, because=None if why == "changed" else why)
        raise HTTPException(409, MERGED_FOR_THE_DECIDER if why == "merged" else STALE_FOR_THE_DECIDER)
    return row   # who may write it is checked by the write itself (clinical_corrections.correct and mark)


async def as_its_asker_reads(db, request: Dict[str, Any], collection: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    """The entry as the request's asker reads it (G-071). A vet visit shared with another family's horse reads held for
    them, and their request was read against what they were shown (``_barn_part``), so whether it now reads as they
    asked (``as_asked``) is judged on that too: a held field never reads as asked, whatever is stored."""
    from core import shared_visit_records as svr
    asked_on = request.get("horse_id")
    if collection != svr.VET or not svr.shared_for(entry, {asked_on}):
        return entry
    asker = await db.users.find_one({"id": request.get("requested_by_user_id")}, {"_id": 0})
    mine = (await svr.own_horses_on(db, asker, [entry], entry.get("barn_id")) if asker else set()) | {asked_on}
    return svr.for_reader(entry, mine, collection, prefer=asked_on)


def as_asked(request: Dict[str, Any], result: str, entry: Dict[str, Any]) -> bool:
    """Whether the entry now reads as the owner asked: every value they asked for, or the marking they asked for."""
    if request.get("kind") == TYPED_WRONG:
        return result == cc.CORRECTED and all(cc._same(entry.get(k), v) for k, v in (request.get("changes") or {}).items())
    return request.get("kind") == MARKING and result == request.get("state")


def answered_in(db, request: Dict[str, Any], user: Dict[str, Any], *, result: str, now: str,
                asked: bool = True) -> Callable[[Any], Awaitable[None]]:
    """The request's answer, written inside the correction's own transaction: a request no longer waiting rolls the
    correction back. ``asked``: whether it was done as the owner asked, so their receipt never says more than happened."""
    async def apply(session) -> None:
        done = await db[COLLECTION].update_one({"id": request["id"], "status": PENDING}, {"$set": {
            "status": APPLIED, "decision": _decision(user, now, result=result, as_asked=asked), "updated_at": now,
            "outcome_notice": {"state": "sending", "at": now}}}, session=session)
        if not done.matched_count:
            raise HTTPException(409, NOT_WAITING)
    return apply


async def went_stale(db, rows: List[Dict[str, Any]], *, now: str, because: Optional[str] = None) -> None:
    """``because``: "moved" when the horse left the barn that entered the entry, "merged" when the entry was merged
    onto another profile, so the words say that and not that the entry changed."""
    why = {"stale_because": because} if because else {}
    for row in rows:
        done = await db[COLLECTION].update_one({"id": row["id"], "status": PENDING}, {"$set": {
            "status": STALE, "updated_at": now, "outcome_notice": {"state": "sending", "at": now}, **why}})
        if done.matched_count:
            await _tell_the_requester(db, {**row, "status": STALE, **why}, now=now)


async def _replacement(db, collection: str, entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The entry a marking named as its replacement, as it stands: its claim moved its version on too."""
    if not entry.get("replaced_by"):
        return None
    return await db[collection].find_one(not_archived({"id": entry["replaced_by"]}), {"_id": 0})


async def follow_up(db, collection: str, entry: Dict[str, Any], *, answered: Optional[Dict[str, Any]], now: str) -> None:
    """Everything that follows a committed correction or marking of ``entry``, and never fails it: the change is saved,
    so its answer is too. Each step stands alone: telling the requester and staling the entry's other requests; then
    the same for the replacement a marking named. A step that fails is logged; a request it missed is made stale when
    it is next read (``_repaired``) and can never be applied meanwhile (``to_apply``)."""
    try:
        await after_change(db, collection, entry, answered=answered, now=now)
    except Exception:  # noqa: BLE001
        log.exception("clinical correction requests: follow-up after a change failed")
    try:
        replacement = await _replacement(db, collection, entry)
        if replacement:   # read now, so timed now: a request asked of it since the marking is never closed before it began
            await after_change(db, collection, replacement, answered=None, now=_now())
    except Exception:  # noqa: BLE001
        log.exception("clinical correction requests: follow-up for a replacement failed")


async def after_change(db, collection: str, entry: Dict[str, Any], *, answered: Optional[Dict[str, Any]],
                       now: str) -> None:
    """After a correction or marking of ``entry``: the request it answered tells its requester; every other request
    still waiting on the entry as it was is stale (14a)."""
    if answered:
        saved = await db[COLLECTION].find_one({"id": answered["id"]}, {"_id": 0})
        if saved:
            await _tell_the_requester(db, saved, now=now)
    # Older than the version this change committed: a request asked of a newer one since stands.
    waiting = await db[COLLECTION].find({"collection": collection, "record_id": entry["id"], "status": PENDING,
                                         "record_version": {"$lt": cc.version(entry)}}, {"_id": 0}).to_list(200)
    await went_stale(db, waiting, now=now)


# ---------------- Evidence ----------------

async def evidence(db, user: Dict[str, Any], request_id: str, attachment_id: str, *, request=None):
    """A file the request holds, served by the API itself (never a link to the store), to the request's own people,
    with an audit row acknowledged before anything is sent."""
    from fastapi.responses import Response
    from urllib.parse import quote
    from core import audit
    from storage import get_provider
    row = await _readable(db, user, request_id)
    if attachment_id not in (row.get("attachment_ids") or []):
        raise HTTPException(404, "File not found")
    from core import attachment_scan
    held = await attachment_scan.readable_file(db, {"id": attachment_id, "correction_request_id": request_id,
                                                    "status": "uploaded"})
    from core import attachment_scan_evidence
    if not held or not await attachment_scan_evidence.still_bound(db, held):   # B34: the object scanned, still
        raise HTTPException(404, "File not found")
    try:   # B34: the version scanned, where the store keeps versions
        content = await get_provider().fetch(held["storage_key"], **attachment_scan_evidence.pinned(held))
    except Exception:  # noqa: BLE001 - a store that can't read it now (an object never stored, a blip): not a 500
        log.exception("clinical correction request: evidence fetch failed")
        content = None
    if content is None:
        raise HTTPException(503, FILE_UNREADABLE)
    if not await attachment_scan_evidence.served_bytes_hold(db, held, content):   # B34: only the bytes scanned
        raise HTTPException(404, "File not found")
    await audit.record_required(action="clinical_correction_request.evidence.read", user=user, request=request,
                                barn_id=row.get("barn_id"), resource_type="clinical_correction_request",
                                resource_id=request_id, metadata={"attachment_id": attachment_id,
                                                                  "mime_type": held.get("mime_type")}, _db=db)
    name = held.get("filename") or "evidence"
    return Response(content, media_type=held.get("mime_type") or "application/octet-stream",
                    headers={"Cache-Control": "no-store, private",
                             "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)})


def evidence_path(request_id: str, attachment_id: str) -> str:
    """The request's own read path: an app path, which R008-A's evidence link accepts."""
    return f"/api/clinical-correction-requests/{request_id}/evidence/{attachment_id}"
