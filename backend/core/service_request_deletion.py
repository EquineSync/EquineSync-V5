"""What deleting an account clears from ``service_requests``, which holds two kinds of row told apart by ``source``.

* A request to the barn (routes/operations.py); the person is ``requested_by``. Their name and details go, and a
  waiting one is declined by the system. An approval copies the name and details onto the barn's calendar, and a later
  booking that overlaps it copies its title, so those copies go too. The booking, its horse, type and times stay. One
  raised by barn staff is the barn's: only the name goes, and a waiting one stays open.
* An owner's care message about a horse (routes/horse_ledger.py); the person is ``owner_user_id``. Their words go and
  an open one is resolved. The request, its dates and the barn's reply stay with the horse.

Each row is stamped ``CLEARED_AT`` last, once nothing of the person's is left on it or its copies. The hourly pass
looks for rows without the stamp, so a failure part-way is finished later and a message the barn reopens stays open.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

COLLECTION = "service_requests"
CALENDAR = "arena_schedule_blocks"   # core.arena_admission.BLOCKS
CARE = "owner_care_ledger"
PERSON_FIELDS = ("requested_by", "owner_user_id")
COPIED_TO = (CALENDAR,)   # the other collections ``copies`` names rows in
CLEARED_AT = "sender_deleted_at"
DELETED_NAME = "Deleted User"
SYSTEM_ACTOR = {"id": None, "full_name": "EquineSync", "role": "system"}   # as core/account_lifecycle.py
CARE_OPEN = ("new", "in_progress")
# The owner portal writes what was asked for as the first line of the message, and for most kinds nowhere else
# (core/service_editor_commands.register_owner): that line is the request's type, not the owner's words.
TYPE_LINES = frozenset("Service type: " + kind for kind in (
    "extra ride", "grooming", "body clip", "hand walk", "lesson", "hauling", "show prep"))
# Where a booking keeps the titles of the bookings it overlaps: on the calendar, and in the copy of its calendar entry
# that its own request keeps.
_OVERLAPS = ((CALENDAR, "data.conflict_details.overlaps"),
             (COLLECTION, "arena_projection.block.data.conflict_details.overlaps"))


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


def _title(name: Optional[str]) -> str:
    return f"Arena rental · {name or 'Owner'}"   # as routes/operations.py writes it when a request is approved


async def _entry_ids(db, query: Dict[str, Any], session=None) -> List[str]:
    rows = await db[CALENDAR].find(query, {"_id": 0, "id": 1}, session=session).to_list(None)
    return [row["id"] for row in rows if row.get("id")]


async def copies(db, uid: str) -> Dict[str, List[Dict[str, Any]]]:
    """Collection -> filters for the other rows ``forget_person`` may change: the calendar entries made from this
    person's requests, and other bookings that keep the title of one. A legal hold on one stops the deletion."""
    rows = await db[COLLECTION].find(_to_the_barn(uid), {"_id": 0, "id": 1}).to_list(None)
    asked = [row["id"] for row in rows if row.get("id")]
    if not asked:
        return {}
    out: Dict[str, List[Dict[str, Any]]] = {CALENDAR: [{"data.source_request_id": {"$in": asked}}]}
    entries = await _entry_ids(db, out[CALENDAR][0])
    if entries:
        for name, path in _OVERLAPS:
            out.setdefault(name, []).append({f"{path}.id": {"$in": entries}})
    return out


async def _clear_copies(db, row: Dict[str, Any], *, words: bool) -> None:
    """Take the person off the calendar entry made from this request. Staff can edit an entry, so each field changes
    only while it still holds what the approval copied. All in the transaction every arena booking is made in: one made
    at the same moment either comes first, and its copy of the title is found here, or copies the cleared title."""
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
        entries = await _entry_ids(db, of_request, session)
        if not (name and entries):
            return
        copy = {"id": {"$in": entries}, "title": _title(name)}
        for collection, path in _OVERLAPS:
            await db[collection].update_many(
                {"barn_id": {"$in": [barn_id, None]}, path: {"$elemMatch": copy}}, {"$set": {
                    f"{path}.$[copy].title": _title(DELETED_NAME)}},
                array_filters=[{f"copy.{key}": value for key, value in copy.items()}], session=session)
    try:
        await arena_admission.transaction(db, barn_id, apply)
    except HTTPException as exc:   # worded for someone booking an arena, not for someone deleting an account
        raise RuntimeError("the arena calendar's copies of a deleted person's request were not cleared") from exc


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
    from core import barn_scope
    person = await db.users.find_one({"id": uid}, {"_id": 0, "role": 1})
    for row in await db[COLLECTION].find(_to_the_barn(uid)).to_list(None):
        await _forget_barn_request(db, row, staff=barn_scope.is_barn_staff(person))
    for row in await db[COLLECTION].find(_care(uid)).to_list(None):
        await _forget_care_message(db, row)
