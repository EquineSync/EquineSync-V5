"""A rider adds a saved ride's date and duration to a horse's training log (FF-48-R005 PR D, founder FF48-1).

Founder FF48-1 (2026-11-15T12:50:01Z): "FF48-1 duration may be shared". The question offered: the rider may add the
ride's date and length, never heart rate or other readings, to the horse's training log. The lead approved the design
on 22 Nov 2026 (fac-ai-ff48-prd-design-2026-11-22.md):

* **Its own collection, never a row in ``training``.** Eleven modules read ``training`` (three AI draft builders,
  calendar-import duplicate checks, grant counts, metrics, the ledger); each would take a rider's ride as a trainer's
  session. An entry is never a training session (founder TQ1, 2026-11-22T02:40:55Z: "Training sessions only occur
  when trainer is the rider."), never counts toward an agreement's allowance, and never reaches an AI draft or the
  model provider. ``test_ff48_r005_ride_entries.py`` pins which files may name the collection.
* **What it holds:** the barn, the horse, the rider, the barn-local day of the ride's corrected start and its corrected
  duration in seconds, when it was added, and (internally, never shown) the ride it came from. No readings, no device.
* **Only from a saved ride** (the rider's own ``confirmed_ride``), by an active adult (founder L20, 2026-11-19T05:51:45Z:
  "L20 adults only at launch"), with ride sessions still on.
* **Which horses:** ``may_add_to``. Founder RH-1 (2026-11-22T10:56:46Z): "RH-1 a horse they own, lease, or rode in a
  lesson that day". At the barn the request is in (the active barn), never a merged profile.
* **Who reads it on the horse's training log:** ``may_read_horse_log``: barn staff other than trainers, the horse's
  named trainer, and the horse's people (``barn_scope.own_horse_ids``). The rider reads their own in Rider health. An
  entry whose rider's account is deleted is shown to no one, while its removal is pending or a legal hold keeps it.
* **After a deletion:** ``ENTRIES_SURVIVE_RIDE_DELETION``. Founder RH-2 (2026-11-22T10:56:35Z): "RH-2 the entry stays,
  and the rider can remove it any time".
  Account deletion removes the rider's entries (lead ruling, 22 Nov 2026): ``rider_health.purge_for_account``.

Behind ``AI_FEATURES=rider_health``, like every rider-health route.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

COLLECTION = "rider_ride_entries"
LABEL = "Ride added by the rider from their own device"
# Founder RH-2 (2026-11-22T10:56:35Z): "RH-2 the entry stays, and the rider can remove it any time". Whether an entry
# stays when its ride, a reading type or all rider health is deleted is decided here alone.
ENTRIES_SURVIVE_RIDE_DELETION = True
# What any reader sees of an entry. Nothing about the ride beyond its day and length.
READER_FIELDS = ("id", "horse_id", "ride_date", "duration_seconds", "added_at")
OWN_FIELDS = READER_FIELDS + ("removed_at",)

_indexed = False


def _fail(code: str, message: str, status: int = 409):
    raise HTTPException(status, {"code": code, "message": message})


def _now() -> str:
    from datetime import timezone
    return datetime.now(timezone.utc).isoformat()


async def ensure_indexes(db) -> None:
    global _indexed
    if _indexed:
        return
    # Every request id that reached an entry, so each one replays as it first answered.
    await db[COLLECTION].create_index([("rider_user_id", 1), ("request_ids", 1)], unique=True,
                                      name="rider_ride_entry_requests")
    # One entry per ride per horse, however many requests ask for it.
    await db[COLLECTION].create_index([("rider_user_id", 1), ("session_id", 1), ("horse_id", 1)], unique=True,
                                      name="rider_ride_entry_once")
    await db[COLLECTION].create_index([("barn_id", 1), ("horse_id", 1), ("ride_date", -1)], name="rider_ride_entry_by_horse")
    _indexed = True


def _project(row: Dict[str, Any], fields=READER_FIELDS) -> Dict[str, Any]:
    out = {k: row.get(k) for k in fields}
    out["label"] = LABEL
    return out


async def _own_rider_ids(db, person: Dict[str, Any], barn_id: str) -> List[str]:
    """The rider's own rider records at this barn: through the rider's own student profile (``linked_user_id``, or the
    account's ``student_profile_id``), as core/rider_profile reads "my profile". Never ``account_user_id``: that is the
    account that pays for a rider (routes/care.py), who may be another person. Never a child's they act for."""
    profiles = await db.student_profiles.find({"barn_id": barn_id, "linked_user_id": person["id"]},
                                              {"_id": 0, "id": 1}).to_list(50)
    profile_ids = {p["id"] for p in profiles if p.get("id")}
    if person.get("student_profile_id"):
        profile_ids.add(str(person["student_profile_id"]))
    if not profile_ids:
        return []
    rows = await db.riders.find({"barn_id": barn_id, "student_profile_id": {"$in": sorted(profile_ids)}},
                                {"_id": 0, "id": 1}).to_list(50)
    return [r["id"] for r in rows if r.get("id")]


# A lesson the rider didn't ride: cancelled, deleted, a no-show or a late cancel. Attendance and the horse actually
# ridden are read for the lesson's current start only (core/lesson_outcome): a move doesn't clear the stored fields.
NOT_RIDDEN_STATUS = ("cancelled", "canceled", "late_cancelled")
NOT_RIDDEN_ATTENDANCE = ("no_show", "late_cancel")


def _current_actuals(row: Dict[str, Any]) -> Dict[str, Any]:
    current = [e for e in row.get("actuals_history") or []
               if isinstance(e, dict) and e.get("lesson_start_time") == row.get("start_time")]
    return current[-1] if current else {}


# An owner record's own people. Never ``account_user_id``: that is the account that pays, never an owner (founder C27,
# 2 Nov 2026: "Owners only"; CodeRabbit on #1641). The same fields as FF-07-R001's ``leasee_grants.RECORD_PEOPLE_FIELDS``,
# copied so this module imports nothing at load (a test keeps them equal). The owner portal's shared lookup
# (routes/backlog _owner_link_ids_for_user) keeps the account link for its own reads; this is the stricter rule here.
OWN_OWNER_RECORD_FIELDS = ("user_id", "owner_user_id", "linked_user_id", "user_ids")


async def _own_owner_record_ids(db, uid: str, barn_id: str) -> List[str]:
    rows = await db.owners.find({"barn_id": barn_id, "$or": [{f: uid} for f in OWN_OWNER_RECORD_FIELDS]},
                                {"_id": 0, "id": 1}).to_list(50)
    return [uid] + [r["id"] for r in rows if r.get("id")]


async def _owned_or_leased(db, actor: Dict[str, Any], barn_id: str) -> set:
    """RH-1 "own" and "lease": the horses whose owner fields name the person or one of their own owner records
    (co-owners included), and the horses they lease now (``leasee_grants.leased_horse_ids``: an active, unexpired
    lease). Not a horse they are only the assigned rider of, a minor owner's horse they guard, or one whose owner
    record they only pay for: the founder's answer names owning and leasing."""
    from core import leasee_grants
    uid = actor.get("id")
    if not uid:
        return set()
    owner_ids = await _own_owner_record_ids(db, uid, barn_id)
    clauses: List[Dict[str, Any]] = [{"owner_user_id": uid}, {"owner_user_ids": uid}]
    if owner_ids:
        clauses += [{"owner_id": {"$in": owner_ids}}, {"primary_owner_id": {"$in": owner_ids}},
                    {"secondary_owner_ids": {"$in": owner_ids}}]
    leased = await leasee_grants.leased_horse_ids(db, actor)
    if leased:
        clauses.append(leasee_grants.lessee_ids_clause(leased))
    rows = await db.horses.find({"barn_id": barn_id, "$or": clauses}, {"_id": 0, "id": 1}).to_list(500)
    return {r["id"] for r in rows if r.get("id")}


async def may_add_to(db, actor: Dict[str, Any], person: Dict[str, Any], barn_id: str, ride_date: str) -> List[str]:
    """Founder RH-1 (2026-11-22T10:56:46Z): "RH-1 a horse they own, lease, or rode in a lesson that day". At the barn
    the request is in: a horse they own or lease (``_owned_or_leased``), or the horse they rode in a lesson on the
    ride's day (barn time): booked for them or with them as its substitute rider, the horse actually ridden or
    substituted in, not cancelled, deleted, a no-show or a late cancel. A merged profile is never one (FF-06-R005)."""
    from core import barn_clock
    from core.horse_scope import NOT_MERGED
    ids = set(await _owned_or_leased(db, actor, barn_id))
    riders = set(await _own_rider_ids(db, person, barn_id))
    if riders:
        tz = await barn_clock.barn_zone(db, barn_id)
        day = date.fromisoformat(ride_date)
        # A lesson's start_time is stored as it was sent (a barn-local time, "Z" or an offset), so the query reads a
        # few days either side by its date prefix and each lesson's own barn-local day decides.
        lessons = await db.lessons.find(
            {"barn_id": barn_id, "deleted_at": {"$exists": False},
             "$or": [{"rider_id": {"$in": sorted(riders)}}, {"substitute_rider_id": {"$in": sorted(riders)}}],
             "status": {"$nin": list(NOT_RIDDEN_STATUS)},
             "start_time": {"$gte": (day - timedelta(days=2)).isoformat(), "$lt": (day + timedelta(days=3)).isoformat()}},
            {"_id": 0, "rider_id": 1, "substitute_rider_id": 1, "horse_id": 1, "substitute_horse_id": 1,
             "actuals_history": 1, "start_time": 1}).to_list(500)
        from core import lesson_outcome
        for row in lessons:
            if (row.get("substitute_rider_id") or row.get("rider_id")) not in riders:
                continue   # a substitute rode it in this rider's place
            if lesson_outcome.attendance(row) in NOT_RIDDEN_ATTENDANCE:
                continue
            horse = _current_actuals(row).get("actual_horse_id") or row.get("substitute_horse_id") or row.get("horse_id")
            if horse and _local_day(row.get("start_time"), tz) == day:
                ids.add(horse)
    if not ids:
        return []
    rows = await db.horses.find({"barn_id": barn_id, "id": {"$in": sorted(ids)}, **NOT_MERGED}, {"_id": 0, "id": 1}).to_list(500)
    return sorted(r["id"] for r in rows)


def _local_day(value: Any, tz) -> Optional[date]:
    try:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return (at.astimezone(tz) if at.tzinfo else at).date()


async def _ride_day(db, barn_id: str, started_at: str) -> str:
    from core import barn_clock
    tz = await barn_clock.barn_zone(db, barn_id)
    return datetime.fromisoformat(started_at).astimezone(tz).date().isoformat()


async def _saved_ride(db, person: Dict[str, Any], session_id: str) -> Dict[str, Any]:
    from core import rider_health as rh
    session = await rh.own_session(db, person, session_id)
    saved = session.get("confirmed_ride") or {}
    values = saved.get("values") or {}
    if saved.get("status") != "confirmed_by_rider" or not values.get("started_at") or values.get("duration_seconds") is None:
        _fail("rider_health_ride_not_saved", "Save the ride first. Only a saved ride's date and length can be added.")
    if saved.get("consent_checked") is False:
        # Its consent recheck hasn't finished (core/rider_health.confirm_ride): it may yet be taken back, and only
        # saving it again finishes a recheck that stopped.
        _fail("rider_health_ride_saving", "This ride's save hasn't finished. Save the ride again, then add it.")
    return {"session_id": session_id, "started_at": values["started_at"], "duration_seconds": int(values["duration_seconds"])}


async def choices(db, actor: Dict[str, Any], person: Dict[str, Any], session_id: str) -> List[Dict[str, Any]]:
    """The horses this saved ride may be added to, by name, for the rider's picker. ``actor`` is the request's user
    (in the active barn); ``person`` their fresh account row (age and status)."""
    from core.tenancy import resolve_barn_id
    ride = await _saved_ride(db, person, session_id)
    barn_id = resolve_barn_id(actor)
    ids = await may_add_to(db, actor, person, barn_id, await _ride_day(db, barn_id, ride["started_at"]))
    rows = await db.horses.find({"barn_id": barn_id, "id": {"$in": ids}}, {"_id": 0, "id": 1, "name": 1}).to_list(200)
    return sorted(({"id": r["id"], "name": r.get("name") or "A horse"} for r in rows), key=lambda r: r["name"])


async def add(db, actor: Dict[str, Any], person: Dict[str, Any], session_id: str, *, horse_id: str,
              request_id: str) -> Dict[str, Any]:
    """Add a saved ride's date and duration to one horse's training log, at the barn the request is in. Idempotent by
    request id, and once per ride per horse: asking again for the same ride and horse brings that entry up to date with
    the ride as saved now (and puts it back if the rider removed it). ``new`` says whether anything was written."""
    from pymongo.errors import DuplicateKeyError

    from core import rider_health as rh
    from core.tenancy import resolve_barn_id
    await ensure_indexes(db)
    prior = await db[COLLECTION].find_one({"rider_user_id": person["id"], "request_ids": request_id}, {"_id": 0})
    if prior:
        if (prior.get("session_id"), prior.get("horse_id")) != (session_id, horse_id):
            _fail("rider_health_request_conflict", "This request id was used for a different entry.")
        return {"entry": _project(prior, OWN_FIELDS), "label": LABEL, "new": False}
    await rh.require_consent(db, person["id"], ["workout"])
    ride = await _saved_ride(db, person, session_id)
    barn_id = resolve_barn_id(actor)
    day = await _ride_day(db, barn_id, ride["started_at"])
    if horse_id not in await may_add_to(db, actor, person, barn_id, day):
        # Never says whose horse it is or whether it exists: the same answer for every horse not open to this rider.
        _fail("rider_health_horse_unavailable", "This ride can be added only to a horse you own, lease or rode that day.",
              404)
    now = _now()
    current = {"ride_date": day, "duration_seconds": ride["duration_seconds"], "removed_at": None}
    once = {"rider_user_id": person["id"], "session_id": session_id, "horse_id": horse_id}
    row = {"id": "rre_" + uuid.uuid4().hex, "barn_id": barn_id, "horse_id": horse_id, "rider_user_id": person["id"],
           "session_id": ride["session_id"], **current, "added_at": now, "request_ids": [request_id]}
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        # The same request id reached an entry meanwhile (a concurrent request): it answers as that entry does.
        taken = await _by_request(db, person["id"], request_id, session_id, horse_id)
        if taken:
            return taken
        # Already on this horse from this ride: up to date with the ride as saved now (its barn too), back if it was
        # removed, and this request id kept so a replay answers the same.
        try:
            changed = await db[COLLECTION].find_one_and_update(
                once, {"$set": {**current, "barn_id": barn_id, "updated_at": now}, "$addToSet": {"request_ids": request_id}},
                projection={"_id": 0}, return_document=True)
        except DuplicateKeyError:
            changed = None
        if not changed:
            taken = await _by_request(db, person["id"], request_id, session_id, horse_id)
            if taken:
                return taken
            raise
        row = changed
    return {"entry": _project(row, OWN_FIELDS), "label": LABEL, "new": True}


async def _by_request(db, rider_user_id: str, request_id: str, session_id: str, horse_id: str) -> Optional[Dict[str, Any]]:
    """The entry this request id already reached, as a replay answers it; a conflict if it was another ride or horse."""
    row = await db[COLLECTION].find_one({"rider_user_id": rider_user_id, "request_ids": request_id}, {"_id": 0})
    if not row:
        return None
    if (row.get("session_id"), row.get("horse_id")) != (session_id, horse_id):
        _fail("rider_health_request_conflict", "This request id was used for a different entry.")
    return {"entry": _project(row, OWN_FIELDS), "label": LABEL, "new": False}


async def remove(db, own: Dict[str, Any], entry_id: str) -> Dict[str, Any]:
    """The rider takes an entry they added off the horse's log. Kept, marked removed, shown to no one."""
    row = await db[COLLECTION].find_one({"id": entry_id, "rider_user_id": own["id"]}, {"_id": 0})
    if not row:
        _fail("rider_health_entry_unavailable", "Entry not found.", 404)
    new = False
    if not row.get("removed_at"):
        done = await db[COLLECTION].update_one({"id": entry_id, "rider_user_id": own["id"], "removed_at": None},
                                               {"$set": {"removed_at": _now()}})
        new = done.modified_count == 1
        row = await db[COLLECTION].find_one({"id": entry_id}, {"_id": 0})
    return {"entry": _project(row, OWN_FIELDS), "new": new}


async def mine(db, own: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"rider_user_id": own["id"], "removed_at": None}, {"_id": 0}).sort(
        "ride_date", -1).to_list(500)
    return [_project(r, OWN_FIELDS) for r in rows]


async def may_read_horse_log(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """The horse's training-log readers: barn staff other than trainers, the horse's named trainer, and the horse's
    people (owner, co-owner, assigned rider, lessee, a verified guardian of a minor owner)."""
    from core import barn_scope
    uid = (user or {}).get("id")
    role = barn_scope.role_of(user)
    if role == "trainer":
        if uid and uid in {horse.get("trainer_id"), horse.get("trainer_user_id")}:
            return True
    elif barn_scope.is_barn_staff(user):
        return True
    return horse.get("id") in await barn_scope.own_horse_ids(db, user, horse.get("barn_id"))


async def for_horse(db, user: Dict[str, Any], horse_id: str) -> List[Dict[str, Any]]:
    """The entries on one horse's training log, for its readers. Anyone else is answered as if there were no horse."""
    from core.horse_scope import horse_read_filter
    horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
    if not horse or not await may_read_horse_log(db, user, horse):
        _fail("rider_health_horse_unavailable", "Horse not found.", 404)
    rows = await db[COLLECTION].find(await on_log(db, horse.get("barn_id"), horse_id), {"_id": 0}).sort(
        "ride_date", -1).to_list(200)
    return [_project(r) for r in rows]


async def on_log(db, barn_id: Optional[str], horse_id: str) -> Dict[str, Any]:
    """The entries on one horse's training log: not removed by the rider, and not a deleted account's (on their way
    out through the purge, its retry, or a legal hold keeping them). The one rule for the log and for the merge
    preview's count of entries that stay (core/horse_merge_preview), so neither shows more than the other."""
    where: Dict[str, Any] = {"barn_id": barn_id, "horse_id": horse_id, "removed_at": None}
    riders = await db[COLLECTION].distinct("rider_user_id", where)
    gone = [u["id"] for u in await db.users.find({"id": {"$in": riders}, "account_status": "deleted"},
                                                 {"_id": 0, "id": 1}).to_list(len(riders))] if riders else []
    if gone:
        where["rider_user_id"] = {"$nin": gone}
    return where


async def count_on_log(db, barn_id: Optional[str], horse_id: str) -> int:
    return await db[COLLECTION].count_documents(await on_log(db, barn_id, horse_id))


async def after_rides_deleted(db, user_id: str, session_ids: Optional[List[str]]) -> int:
    """Called when rides are deleted (``session_ids`` None: all of them). RH-2 decides here alone."""
    if ENTRIES_SURVIVE_RIDE_DELETION:
        return 0
    query: Dict[str, Any] = {"rider_user_id": user_id}
    if session_ids is not None:
        query["session_id"] = {"$in": session_ids}
    return (await db[COLLECTION].delete_many(query)).deleted_count


async def purge_for_account(db, user_id: str) -> int:
    """Account deletion removes the rider's entries (lead ruling, 22 Nov 2026), whatever RH-2 decides."""
    return (await db[COLLECTION].delete_many({"rider_user_id": user_id})).deleted_count


EXPORT_LIMIT = 5000


async def export_for_account(db, user_id: str) -> Tuple[List[Dict[str, Any]], bool]:
    """The rider's own entries, removed ones included, for the account export, and whether that is all of them."""
    rows = await db[COLLECTION].find({"rider_user_id": user_id}, {"_id": 0}).to_list(EXPORT_LIMIT + 1)
    return rows[:EXPORT_LIMIT], len(rows) <= EXPORT_LIMIT
