"""Who decides turnout and living locations, and who carries them out (FF-18-R004).

Behind ``FACILITY_FEATURES=turnout_plans``.

QR-094 (accepted with explicit planning and execution authority): "Only Barn
managers, Barn owners, Trainers, or an individual designated by one of those
operators may determine or change a horse's turnout group or assigned turnout
location, including a pasture-boarded horse's living pasture or drylot. Apply
this within the actor's current horse/facility/program authority. Authorized
staff, individual owners, community-help members and the named operators carry
out already-decided daytime/nighttime turnout and bring-in instructions. ...
Executing or recording the approved move does not grant group, destination or
permanent living-location edit authority. Preserve per-horse exceptions and
actual location history."

* **Plan changes** are a pasture block's pasture, group, horses, times and
  weather rule, and creating or ending a stall (living-location) assignment.
  They need plan authority: barn management (barn-wide), a trainer (horses on
  their roster), or a designee of one of those (with the designator's scope).
* **Carrying out** a plan is changing only a pasture block's status
  (planned, active, weather hold, complete). Anyone who works operations may
  do that; each change is kept in the block's move history.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException

FEATURE = "turnout_plans"
DESIGNEES = "turnout_plan_designees"
OPERATORS = {"admin", "barn_owner", "barn_manager"}
PLAN_FIELDS = ("pasture", "group_name", "horse_names", "start_time", "end_time", "weather_rule")
REFUSAL = ("Only barn managers, barn owners, trainers or someone they designate decide turnout groups and "
           "living locations. You can carry out the plan by updating its status.")
# QR-094 limits plan authority to the trainer's "current ... program authority". A lesson
# makes its horse current for this many days either side of it; a training-log entry does
# not count (founder C101, 4 Nov 2026).
CURRENT_LESSON_WINDOW_DAYS = 7


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return str((user or {}).get("role") or "").strip().lower()


def _today() -> date:
    return datetime.now(timezone.utc).date()


async def _roster(db, barn_id: str, trainer_id: str) -> Set[str]:
    from core import trainer_authority
    if trainer_authority.enabled():  # C72: the founder's grounds replace the lesson window
        from core import community_help as ch
        return set(await ch.trainer_roster_horse_ids(db, barn_id, trainer_id))
    """The horses a trainer currently works with (QR-094): horses assigned to the
    trainer, horses in an accepted training-program enrollment that covers today,
    and horses on a lesson the trainer teaches that is not cancelled and falls
    within CURRENT_LESSON_WINDOW_DAYS of today. A past, cancelled or handed-over
    lesson, an enrollment whose period is over or a training-log entry grants
    nothing, unlike the wider community_help.trainer_roster_horse_ids."""
    if not trainer_id:
        return set()
    trainer = {"$or": [{"trainer_id": trainer_id}, {"trainer_user_id": trainer_id}]}
    today = _today()
    ids: Set[str] = set()
    for row in await db.horses.find({"barn_id": barn_id, **trainer}, {"_id": 0, "id": 1}).to_list(1000):
        ids.add(row.get("id"))
    from core import training_programs as tp
    # An enrollment ended early still runs to its end date (as training_programs treats it).
    for row in await db[tp.ENROLLMENTS].find(
            {"barn_id": barn_id, "trainer_user_id": trainer_id, "effective_from": {"$lte": today.isoformat()},
             "$and": [{"$or": [{"state": tp.ACCEPTED}, {"state": tp.ENDED, "ended_from_state": tp.ACCEPTED}]},
                      {"$or": [{"effective_to": None}, {"effective_to": {"$gte": today.isoformat()}}]}]},
            {"_id": 0, "horse_id": 1}).to_list(1000):
        ids.add(row.get("horse_id"))
    # A substituted lesson belongs to whoever teaches it, on the horse actually used.
    window = timedelta(days=CURRENT_LESSON_WINDOW_DAYS)
    for row in await db.lessons.find(
            {"barn_id": barn_id, "deleted_at": {"$exists": False}, "status": {"$ne": "cancelled"}, "cancelled": {"$ne": True},
             "start_time": {"$gte": (today - window).isoformat(), "$lt": (today + window + timedelta(days=1)).isoformat()},
             "$or": [{"trainer_id": trainer_id}, {"trainer_user_id": trainer_id}, {"substitute_trainer_id": trainer_id}]},
            {"_id": 0, "horse_id": 1, "substitute_horse_id": 1, "trainer_id": 1, "trainer_user_id": 1,
             "substitute_trainer_id": 1}).to_list(1000):
        teacher = row.get("substitute_trainer_id") or row.get("trainer_id") or row.get("trainer_user_id")
        if teacher == trainer_id:
            ids.add(row.get("substitute_horse_id") or row.get("horse_id"))
    ids.discard(None)
    return ids


async def _designator_role(db, barn_id: str, user_id: Any) -> Optional[str]:
    """The role the designator holds here now, if they still may designate."""
    from core.facility_maintenance import barn_principal
    person = await barn_principal(db, barn_id, user_id)
    role = (person or {}).get("role")
    return role if role in OPERATORS | {"trainer"} else None


async def authority(db, barn_id: str, user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The plan authority this person holds here: barn-wide, a roster, or none.
    Designations count only while their designator still holds an operator or
    trainer role here; a barn-wide designation wins, otherwise rosters add up."""
    role = _role(user)
    if role in OPERATORS:
        return {"scope": "barn"}
    roster: Set[str] = await _roster(db, barn_id, user.get("id")) if role == "trainer" else set()
    granted = role == "trainer"
    for row in await db[DESIGNEES].find({"barn_id": barn_id, "user_id": user.get("id"), "revoked_at": None}, {"_id": 0}).to_list(50):
        by_role = await _designator_role(db, barn_id, row.get("designated_by"))
        if by_role in OPERATORS:
            return {"scope": "barn"}
        if by_role == "trainer":
            roster |= await _roster(db, barn_id, row.get("designated_by"))
            granted = True
    return {"scope": "roster", "horse_ids": roster} if granted else None


def _names(value: Any) -> List[str]:
    from routes.backlog import _split_horse_names
    return [n for n in _split_horse_names(value) if n]


async def _known_horse_ids(db, barn_id: str, names: List[str]) -> Set[str]:
    """The horses among these names that are on record; names matching none (free text, a renamed horse) drop out."""
    found: Set[str] = set()
    for name in sorted({" ".join(n.split()).lower() for n in names}):  # as _horse_ids_for matches them
        found |= (await _horse_ids_for(db, barn_id, [name])) or set()
    return found


async def _horse_ids_for(db, barn_id: str, names: List[str]) -> Optional[Set[str]]:
    """The horses these names refer to, or None when any name matches no horse
    (a roster-scoped planner cannot plan for a horse they cannot identify)."""
    if not names:
        return set()
    rows = await db.horses.find({"barn_id": barn_id}, {"_id": 0, "id": 1, "name": 1, "barn_name": 1}).to_list(2000)
    by_name: Dict[str, Set[str]] = {}
    for row in rows:
        for key in (row.get("name"), row.get("barn_name")):
            if key:
                by_name.setdefault(" ".join(str(key).split()).lower(), set()).add(row["id"])
    out: Set[str] = set()
    for name in names:
        ids = by_name.get(" ".join(name.split()).lower())
        if not ids:
            return None
        out |= ids
    return out


async def resolve_horse_ids(db, barn_id: str, value: Any) -> Optional[List[str]]:
    """The horses a pasture block's names refer to, one id per name in order, for
    anything that must count by horse (FF-37-R007). None when any name matches no
    current horse or more than one: an ambiguous name is never guessed. The names
    themselves stay the record."""
    names = _names(value)
    if not names:
        return []
    rows = await db.horses.find({"barn_id": barn_id, "archived_at": {"$exists": False}, "lifecycle_state": {"$ne": "merged"}},
                                {"_id": 0, "id": 1, "name": 1, "barn_name": 1}).to_list(2000)
    by_name: Dict[str, Set[str]] = {}
    for row in rows:
        for key in (row.get("name"), row.get("barn_name")):
            if key:
                by_name.setdefault(" ".join(str(key).split()).lower(), set()).add(row["id"])
    out: List[str] = []
    for name in names:
        ids = by_name.get(" ".join(name.split()).lower()) or set()
        if len(ids) != 1:
            return None
        out.append(next(iter(ids)))
    return out


OCCUPYING = {"occupied", "hold"}


def _occupying(data: Dict[str, Any]) -> bool:
    return str((data or {}).get("status") or "occupied").lower() in OCCUPYING


def is_plan_change(module_key: str, data: Dict[str, Any], previous: Optional[Dict[str, Any]], archive: bool) -> bool:
    if previous is None or archive:
        return True  # creating or ending a plan or a living-location assignment
    if module_key == "pasture-schedule":
        return any((data.get(k) or None) != (previous.get(k) or None) for k in PLAN_FIELDS)
    if module_key == "stall-map":
        # Housing a horse in a stall, or ending its stay there, is a living-location decision.
        return (any((data.get(k) or None) != (previous.get(k) or None) for k in ("stall_id", "horse_name", "horse_id"))
                or _occupying(data) != _occupying(previous))
    return False


async def check(db, user: Dict[str, Any], barn_id: str, module_key: str, data: Dict[str, Any], *,
                previous: Optional[Dict[str, Any]] = None, archive: bool = False) -> None:
    """Refuse a plan change by someone without plan authority for its horses."""
    if not enabled() or module_key not in ("pasture-schedule", "stall-map"):
        return
    if not is_plan_change(module_key, data, previous, archive):
        return
    from core import turnout_approvals
    if turnout_approvals.enabled():  # C72: the owner decides, or the barn under the owner's standing authority
        field = "horse_names" if module_key == "pasture-schedule" else "horse_name"
        names = _names((data or {}).get(field)) + _names((previous or {}).get(field))
        ids = await _known_horse_ids(db, barn_id, names)
        await turnout_approvals.gate(db, user, barn_id, ids, names_given=bool(names),  # location (founder 11:33Z)
                                     all_known=await _horse_ids_for(db, barn_id, names) is not None,
                                     what="a turnout plan" if module_key == "pasture-schedule" else "a stall assignment")
        return
    auth = await authority(db, barn_id, user)
    if auth is None:
        raise HTTPException(403, {"code": "plan_authority_required", "message": REFUSAL})
    if auth["scope"] == "barn":
        return
    field = "horse_names" if module_key == "pasture-schedule" else "horse_name"
    names = _names((data or {}).get(field)) + _names((previous or {}).get(field))
    ids = await _horse_ids_for(db, barn_id, names)
    if not names or ids is None or not ids <= auth["horse_ids"]:
        # A plan naming no horse is barn-wide planning, beyond a roster.
        raise HTTPException(403, {"code": "plan_authority_scope",
                                  "message": "A trainer (or their designee) plans turnout only for horses on that trainer's roster."})


def move_entry(previous: Optional[Dict[str, Any]], data: Dict[str, Any], user: Dict[str, Any],
               horse_ids: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """A carried-out move, kept as history (QR-094: "actual location history"),
    with where the horses were at that moment: their names as written and, when
    every name resolved to one horse, their ids (resolve_horse_ids; None = unknown)."""
    before, after = (previous or {}).get("status"), (data or {}).get("status")
    if previous is not None and before == after:
        return None
    return {"from": before, "to": after, "at": _now(), "by_user_id": user.get("id"),
            "by_name": user.get("full_name") or "Staff",
            "pasture": data.get("pasture"), "group_name": data.get("group_name"), "horse_names": data.get("horse_names"),
            "start_time": data.get("start_time"), "end_time": data.get("end_time"),
            "horse_ids": horse_ids}


def _plan_value(value: Any) -> Any:
    """A plan field's value for comparison: None, empty and whitespace-only text all mean "not set", so writing one
    over another is no change (no authority check, no owner notice)."""
    if isinstance(value, str):
        return value.strip() or None
    return value


def _changed_plan_fields(horse: Dict[str, Any], updates: Dict[str, Any]) -> List[str]:
    return [k for k in ("turnout_group", "stall", "turnout_schedule")
            if k in updates and _plan_value(updates[k]) != _plan_value(horse.get(k))]


async def check_horse_record(db, user: Dict[str, Any], barn_id: str, horse: Dict[str, Any], updates: Dict[str, Any]) -> None:
    """The horse record's own turnout group and stall fields are plan fields too."""
    if not enabled() or not _changed_plan_fields(horse, updates):
        return
    from core import turnout_approvals
    if turnout_approvals.enabled():  # C72: the owner decides, or the barn under the owner's standing authority
        changed = _changed_plan_fields(horse, updates)
        await turnout_approvals.gate(db, user, barn_id, {horse["id"]}, names_given=True,
                                     time_change=any(not turnout_approvals.is_location("horse", k) for k in changed),
                                     what=" and ".join(k.replace("_", " ") for k in changed))
        return
    auth = await authority(db, barn_id, user)
    if auth is None or (auth["scope"] == "roster" and horse.get("id") not in auth["horse_ids"]):
        raise HTTPException(403, {"code": "plan_authority_required", "message": REFUSAL})


async def list_designees(db, user, barn_id: str) -> List[Dict[str, Any]]:
    if _role(user) not in OPERATORS | {"trainer"}:
        raise HTTPException(403, "Only operators see turnout designees.")
    query: Dict[str, Any] = {"barn_id": barn_id, "revoked_at": None}
    if _role(user) == "trainer":
        query["designated_by"] = user.get("id")
    return await db[DESIGNEES].find(query, {"_id": 0}).to_list(500)


def designee_capabilities(user) -> Dict[str, Any]:
    """Under C72 a trainer's or designee's change is a request, and a designee can't raise one (care_plan_authority.plan_editor),
    so a designation has no effect while it's on: designees are superseded there (lead, 4 Nov 2026)."""
    from core import turnout_approvals
    on = enabled()
    return {"enabled": on, "can_designate": on and _role(user) in OPERATORS | {"trainer"},
            "superseded": on and turnout_approvals.enabled()}


async def designee_people(db, user, barn_id: str) -> List[Dict[str, Any]]:
    """Whom this person can designate, by the check ``designate`` makes: staff here at home or by membership, which the
    staff directory can't offer. Operators plan anyway, so they aren't offered, and nor is the reader."""
    if _role(user) not in OPERATORS | {"trainer"}:
        raise HTTPException(403, "Only operators see turnout designees.")
    from core.barn_members import members  # call time: harnesses stub core modules
    from core.facility_maintenance import barn_principals
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES
    roles = set(STAFF_ASSIGNMENT_TARGET_ROLES) - OPERATORS
    people = await barn_principals(db, barn_id, list(await members(db, barn_id, roles)))
    return sorted(({"id": p["id"], "name": p["name"], "role": p["role"]} for p in people.values()
                   if p.get("role") in roles and p["id"] != user.get("id")), key=lambda p: (str(p["name"]).lower(), p["id"]))


async def designate(db, user, barn_id: str, target_id: Any, revoke: bool = False, designated_by: Any = None) -> Dict[str, Any]:
    """An operator or trainer designates a current staff member of this barn.
    A designator ends their own designations; an operator may end any, or the one ``designated_by`` names."""
    role = _role(user)
    if role not in OPERATORS | {"trainer"}:
        raise HTTPException(403, "Only barn managers, barn owners or trainers designate someone.")
    now = _now()
    if revoke:
        if not isinstance(target_id, str) or not target_id or len(target_id) > 100:
            raise HTTPException(422, "user_id names the designee.")
        query = {"barn_id": barn_id, "user_id": target_id, "revoked_at": None}
        if role not in OPERATORS:
            query["designated_by"] = user.get("id")
        elif isinstance(designated_by, str) and designated_by:
            query["designated_by"] = designated_by
        ended = sorted({r.get("designated_by") for r in await db[DESIGNEES].find(query, {"_id": 0, "designated_by": 1}).to_list(None)})
        result = await db[DESIGNEES].update_many(query, {"$set": {"revoked_at": now, "revoked_by": user.get("id")}})
        if not getattr(result, "matched_count", 0):
            raise HTTPException(409, "There is no designation of that person for you to end.")
        return {"barn_id": barn_id, "user_id": target_id, "designated_by": user.get("id"), "revoked_at": now, "ended_for": ended}
    from core.facility_maintenance import _staff_member
    member = await _staff_member(db, barn_id, target_id, "user_id")
    if hasattr(db[DESIGNEES], "create_index"):
        await db[DESIGNEES].create_index([("barn_id", 1), ("user_id", 1), ("designated_by", 1)], unique=True,
                                         partialFilterExpression={"revoked_at": None}, name="turnout_designee_active")
    key = {"barn_id": barn_id, "user_id": member["user_id"], "designated_by": user.get("id")}
    doc = {**key, "name": member["name"], "designated_by_role": role, "designated_at": now, "revoked_at": None}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[DESIGNEES].update_one({**key, "revoked_at": None}, {"$setOnInsert": doc}, upsert=True)
    except DuplicateKeyError:
        pass  # a concurrent identical designation
    return await db[DESIGNEES].find_one({**key, "revoked_at": None}, {"_id": 0}) or doc
