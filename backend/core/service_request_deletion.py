"""What deleting an account clears from ``service_requests``, which holds two kinds of row told apart by ``source``.

* A request to the barn (routes/operations.py); the person is ``requested_by``. Their name and details go, and a
  waiting one is declined by the system. An approval copies the name and details onto the barn's calendar, a later
  booking that overlaps it copies its title, and the barn's change log keeps each booking as it was before and after a
  change, so those copies go too. The booking, its horse, type and times stay, and so does every line of the log. One
  raised by barn staff about a horse that isn't theirs is the barn's: only the name goes, and a waiting one stays open.
* An owner's care message about a horse (routes/horse_ledger.py); the person is ``owner_user_id``. Their words go and
  an open one is resolved. The request, its dates and the barn's reply stay with the horse.

Each row is stamped ``CLEARED_AT`` last, once nothing of the person's is left on it or its copies. The hourly pass
looks for rows without the stamp, so a failure part-way is finished later and a message the barn reopens stays open.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.service_request_fence import OWNER, REQUESTED_AS, STAFF

COLLECTION = "service_requests"
CALENDAR = "arena_schedule_blocks"   # core.arena_admission.BLOCKS
LOG = "backlog_audit_events"   # routes/backlog.py: who changed one of the barn's records, when, and what it was
CARE = "owner_care_ledger"
PERSON_FIELDS = ("requested_by", "owner_user_id")
COPIED_TO = (CALENDAR, LOG)   # the other collections ``copies`` names rows in
CLEARED_AT = "sender_deleted_at"
DELETED_NAME = "Deleted User"
SYSTEM_ACTOR = {"id": None, "full_name": "EquineSync", "role": "system"}   # as core/account_lifecycle.py
CARE_OPEN = ("new", "in_progress")
GUARDIAN_LEFT = "guardian_account_deleted"   # why core/account_lifecycle.py ended a guardian link
# The owner portal writes what was asked for as the first line of the message, and for most kinds nowhere else
# (core/service_editor_commands.register_owner): that line is the request's type, not the owner's words.
TYPE_LINES = frozenset("Service type: " + kind for kind in (
    "extra ride", "grooming", "body clip", "hand walk", "lesson", "hauling", "show prep"))
# Where a booking keeps the titles of the bookings it overlaps: on the calendar, and in the copy of its calendar entry
# that its own request keeps.
_OVERLAPS = ((CALENDAR, "data.conflict_details.overlaps"),
             (COLLECTION, "arena_projection.block.data.conflict_details.overlaps"))
_LOGGED = ("before.data", "after.data")   # the two copies of a calendar entry that a line of the log keeps
_LOGGED_OVERLAPS = tuple((LOG, f"{at}.conflict_details.overlaps") for at in _LOGGED)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _to_the_barn(people: Any) -> Dict[str, Any]:
    return {"requested_by": people, "source": {"$ne": CARE}, CLEARED_AT: None}


def _care(people: Any) -> Dict[str, Any]:
    return {"owner_user_id": people, "source": CARE, CLEARED_AT: None}


def unforgotten(people: Any) -> Dict[str, Any]:
    """The rows still to clear for ``people``, a deleted account's id or a filter on one."""
    return {"$or": [_to_the_barn(people), _care(people)]}


def kept_message(message: Any) -> str:
    """What stays of a care message: its "Service type" line, when that is exactly one the owner portal writes."""
    first = message.split("\n", 1)[0] if isinstance(message, str) else ""
    return first if first in TYPE_LINES else ""


async def _staff_in(db, person: Dict[str, Any], barn_id: str, moment: datetime) -> bool:
    """Whether the person was on this barn's staff at ``moment``. Someone in more than one barn has a role in each
    (core/active_barn.py), which counts only once it is current; the copy of their home barn's role never does. The
    deletion ends those memberships too, and only one that ended before it has ``ended_at``."""
    from core import barn_scope
    from core.account_memberships import MEMBERSHIP_COLLECTION, MEMBERSHIP_STATUS_ENDED, SOURCE_USERS_MIRROR
    from core.leasee_grants import parse_iso
    from core.tenancy import PRIMARY_BARN_ID
    if (person.get("barn_id") or PRIMARY_BARN_ID) == barn_id:
        return barn_scope.is_barn_staff(person)
    for row in await db[MEMBERSHIP_COLLECTION].find({"user_id": person["id"], "barn_id": barn_id}, {"_id": 0}).to_list(
            None):
        current = str(row.get("role_status") or "active").strip().lower() == "active"
        if not current or row.get("source") == SOURCE_USERS_MIRROR or not barn_scope.is_barn_staff(row):
            continue
        ended = parse_iso(row.get("ended_at") or row.get("updated_at"))
        if row.get("membership_status") != MEMBERSHIP_STATUS_ENDED or (ended and ended >= moment):
            return True
    return False


async def _theirs(db, person: Dict[str, Any], horse: Dict[str, Any], moment: datetime) -> bool:
    """Whether the horse was the person's own at ``moment``, by the test routes/operations.create_sr makes when a
    request is sent, except that a guardian named in an open protected report counts here: this gives them nothing. A
    lease or guardian link that the deletion ended counts, so neither the order of its steps nor a later pass changes
    the answer."""
    from core import care_item_instructions as cii, leasee_grants as grants, minor_safety
    uid = person["id"]
    riders = [horse.get("rider_user_id"), *(horse.get("rider_user_ids") or [])]
    if grants.is_owner_of(person, horse) or uid in riders:
        return True
    if await grants.asks_from_an_owner_record(db, person, horse, refuse_a_minor=False) or await grants.lease_stood(
            db, uid, horse["id"], moment):
        return True
    barn_id = horse.get("barn_id") or ""
    wards, _records, _people = await cii._minor_owners(db, horse, barn_id)
    for ward in await cii._wards_who_count(db, wards, barn_id):
        sid = ward["student_profile_id"]
        student = await db[minor_safety.STUDENT_PROFILE_COLLECTION].find_one({"id": sid}, {"_id": 0})
        links = await db[minor_safety.GUARDIAN_LINK_COLLECTION].find(
            {"student_profile_id": sid, "guardian_user_id": uid}, {"_id": 0}).to_list(None)
        links = [{**link, "status": minor_safety.GUARDIAN_LINK_ACTIVE}
                 if link.get("revoked_reason") == GUARDIAN_LEFT else link for link in links]
        if student and not any(cii._link_blocks(link) for link in links) and any(
                minor_safety.guardian_link_stands(link, student=student, as_of=moment) for link in links):
            return True
    return False


async def _raised_as(db, person: Dict[str, Any], row: Dict[str, Any]) -> str:
    """Whether a request to the barn was the person's own or the barn's. One sent before that was saved with it is
    the barn's only if they were on its staff when the account was deleted and the horse wasn't theirs."""
    if row.get(REQUESTED_AS) in (OWNER, STAFF):
        return row[REQUESTED_AS]
    from core.leasee_grants import parse_iso
    from core.tenancy import PRIMARY_BARN_ID
    moment = parse_iso(person.get("deleted_at")) or datetime.now(timezone.utc)
    if not await _staff_in(db, person, row.get("barn_id") or PRIMARY_BARN_ID, moment):
        return OWNER
    horse = await db.horses.find_one({"id": row["horse_id"]}, {"_id": 0}) if row.get("horse_id") else None
    return OWNER if horse and await _theirs(db, person, horse, moment) else STAFF


def _title(name: Optional[str]) -> str:
    return f"Arena rental · {name or 'Owner'}"   # as routes/operations.py writes it when a request is approved


async def _entry_ids(db, requests: List[Dict[str, Any]], session=None) -> List[str]:
    """The calendar entries made from these requests. One archived long enough ago is gone from the calendar
    (core/retention.py), but its request still has its id if it was approved since 14 Oct 2026, and other bookings
    their copy of its title."""
    entries = await db[CALENDAR].find({"data.source_request_id": {"$in": [row["id"] for row in requests]}},
                                      {"_id": 0, "id": 1}, session=session).to_list(None)
    blocks = [(row.get("arena_projection") or {}).get("block") or {} for row in requests]
    return sorted({entry["id"] for entry in [*entries, *blocks] if entry.get("id")})


async def copies(db, uid: str) -> Dict[str, List[Dict[str, Any]]]:
    """Collection -> filters for the other rows ``forget_person`` may change: the calendar entries made from this
    person's requests, other bookings that keep the title of one, and the lines of the barn's change log that keep
    either. A legal hold on one stops the deletion."""
    rows = await db[COLLECTION].find(_to_the_barn(uid), {"_id": 0, "id": 1, "arena_projection.block.id": 1}).to_list(
        None)
    asked = [row for row in rows if row.get("id")]
    if not asked:
        return {}
    ids = {"$in": [row["id"] for row in asked]}
    out: Dict[str, List[Dict[str, Any]]] = {
        CALENDAR: [{"data.source_request_id": ids}],
        LOG: [{"collection": CALENDAR, f"{at}.source_request_id": ids} for at in _LOGGED]}
    entries = await _entry_ids(db, asked)
    if entries:
        for name, path in (*_OVERLAPS, *_LOGGED_OVERLAPS):
            out.setdefault(name, []).append({f"{path}.id": {"$in": entries}})
    return out


async def _clear_titles(db, places, barn_id: str, name: str, entries: List[str], session=None) -> None:
    """Take the person out of the titles that other bookings keep of these entries. The title looked for is the one the
    approval wrote, as staff may have changed the entry's since, and the id must match too: two people can have one
    name."""
    copy = {"id": {"$in": entries}, "title": _title(name)}
    for collection, path in places:
        await db[collection].update_many(
            {"barn_id": {"$in": [barn_id, None]}, path: {"$elemMatch": copy}},
            {"$set": {f"{path}.$[copy].title": _title(DELETED_NAME)}},
            array_filters=[{f"copy.{key}": value for key, value in copy.items()}], session=session)


async def _clear_copies(db, row: Dict[str, Any], *, words: bool) -> None:
    """Take the person off the calendar entry made from this request. Staff can edit an entry, so each field changes
    only while it still holds what the approval copied. All in the transaction every arena booking is made in: one made
    at the same moment either comes first, and its copy of the title is found here, or copies the cleared title. The
    log comes next, because an edit writes its line once it has been saved. The request's own name and words go last of
    all (``_forget_barn_request``): a copy is known by them, so a run that stops part-way can still be finished."""
    from core import arena_admission
    from core.tenancy import PRIMARY_BARN_ID
    barn_id = row.get("barn_id") or PRIMARY_BARN_ID
    name, details = row.get("requester_name"), row.get("details")
    if not name or name == DELETED_NAME:
        name = None
    changes = [("title", _title(name), _title(DELETED_NAME)), ("owner_name", name, DELETED_NAME)] if name else []
    if words and details:
        changes.append(("notes", details, ""))
    if not changes:
        return

    async def apply(session) -> None:
        of_request = {"data.source_request_id": row["id"]}
        for field, copied, cleared in changes:
            # The request's own copy first: an unfinished approval writes the entry from it.
            at = f"arena_projection.block.data.{field}"
            await db[COLLECTION].update_one({"_id": row["_id"], at: copied}, {"$set": {at: cleared}}, session=session)
            at = f"data.{field}"
            await db[CALENDAR].update_many({**of_request, at: copied}, {"$set": {at: cleared}}, session=session)
        entries = await _entry_ids(db, [row], session)
        if name and entries:
            await _clear_titles(db, _OVERLAPS, barn_id, name, entries, session)
    try:
        await arena_admission.transaction(db, barn_id, apply)
    except HTTPException as exc:   # worded for someone booking an arena, not for someone deleting an account
        raise RuntimeError("the arena calendar's copies of a deleted person's request were not cleared") from exc
    for at in _LOGGED:
        of_request = {"collection": CALENDAR, "barn_id": {"$in": [barn_id, None]},
                      f"{at}.source_request_id": row["id"]}
        for field, copied, cleared in changes:
            await db[LOG].update_many({**of_request, f"{at}.{field}": copied}, {"$set": {f"{at}.{field}": cleared}})
    entries = await _entry_ids(db, [row])
    if name and entries:
        await _clear_titles(db, _LOGGED_OVERLAPS, barn_id, name, entries)


async def _forget_barn_request(db, row: Dict[str, Any], *, staff: bool) -> None:
    if row.get("status") == "pending" and not staff:
        now = _now()
        declined = await db[COLLECTION].update_one({"_id": row["_id"], "status": "pending"}, {"$set": {
            "status": "declined", "declined_at": now, "declined_by_user_id": None, "decline_reason": None}})
        if declined.modified_count:
            from core import audit
            await audit.record(action="service_request.declined", user=SYSTEM_ACTOR, barn_id=row.get("barn_id"),
                               resource_type="service_request", resource_id=row.get("id"),
                               metadata={"reason_provided": False, "because": "requester_account_deleted"}, _db=db)
    # Read again: an approval that came first has put copies on the calendar.
    row = await db[COLLECTION].find_one({"_id": row["_id"]})
    if not row:
        return
    if row.get("type") == "arena_use" or row.get("arena_projection"):
        await _clear_copies(db, row, words=not staff)
    cleared: Dict[str, Any] = {CLEARED_AT: _now()}
    if row.get("requester_name"):
        cleared["requester_name"] = DELETED_NAME
    if not staff and row.get("details"):
        cleared["details"] = None
    # A staff member's waiting request can be approved between the copies being cleared and this write, which would put
    # the name back on the calendar: the row is then cleared from the start, as it now stands.
    done = await db[COLLECTION].update_one({"_id": row["_id"], "status": row.get("status")}, {"$set": cleared})
    if not done.matched_count:
        await _forget_barn_request(db, row, staff=staff)


async def _forget_care_message(db, row: Dict[str, Any]) -> None:
    now = _now()
    cleared = {"message": kept_message(row.get("message")), "preferred_contact": "app", CLEARED_AT: now}
    resolved = await db[COLLECTION].update_one({"_id": row["_id"], "status": {"$in": list(CARE_OPEN)}}, {"$set": {
        **cleared, "status": "resolved", "resolved_at": now, "resolved_by_user_id": None, "updated_at": now}})
    if not resolved.matched_count:   # resolved already: when, and by whom, stays
        await db[COLLECTION].update_one({"_id": row["_id"]}, {"$set": cleared})


async def forget_person(db, uid: str) -> None:
    """Clear a person whose account is being deleted from their requests to a barn and their care messages."""
    person = await db.users.find_one({"id": uid}, {"_id": 0, "id": 1, "role": 1, "barn_id": 1, "deleted_at": 1})
    for row in await db[COLLECTION].find(_to_the_barn(uid)).to_list(None):
        await _forget_barn_request(db, row, staff=await _raised_as(db, person or {"id": uid}, row) == STAFF)
    for row in await db[COLLECTION].find(_care(uid)).to_list(None):
        await _forget_care_message(db, row)
