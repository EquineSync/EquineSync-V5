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

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException

FEATURE = "turnout_plans"
DESIGNEES = "turnout_plan_designees"
OPERATORS = {"admin", "barn_owner", "barn_manager"}
PLAN_FIELDS = ("pasture", "group_name", "horse_names", "start_time", "end_time", "weather_rule")
REFUSAL = ("Only barn managers, barn owners, trainers or someone they designate decide turnout groups and "
           "living locations. You can carry out the plan by updating its status.")


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return str((user or {}).get("role") or "").strip().lower()


async def _roster(db, barn_id: str, trainer_id: str) -> Set[str]:
    from core import community_help as ch
    return set(await ch.trainer_roster_horse_ids(db, barn_id, trainer_id))


async def authority(db, barn_id: str, user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The plan authority this person holds here: barn-wide, a roster, or none."""
    role = _role(user)
    if role in OPERATORS:
        return {"scope": "barn"}
    if role == "trainer":
        return {"scope": "roster", "horse_ids": await _roster(db, barn_id, user.get("id"))}
    row = await db[DESIGNEES].find_one({"barn_id": barn_id, "user_id": user.get("id"), "revoked_at": None}, {"_id": 0})
    if not row:
        return None
    if row.get("designated_by_role") == "trainer":
        return {"scope": "roster", "horse_ids": await _roster(db, barn_id, row.get("designated_by"))}
    return {"scope": "barn"}


def _names(value: Any) -> List[str]:
    from routes.backlog import _split_horse_names
    return [n for n in _split_horse_names(value) if n]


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


def is_plan_change(module_key: str, data: Dict[str, Any], previous: Optional[Dict[str, Any]], archive: bool) -> bool:
    if previous is None or archive:
        return True  # creating or ending a plan or a living-location assignment
    if module_key == "pasture-schedule":
        return any((data.get(k) or None) != (previous.get(k) or None) for k in PLAN_FIELDS)
    if module_key == "stall-map":
        return any((data.get(k) or None) != (previous.get(k) or None) for k in ("stall_id", "horse_name", "horse_id"))
    return False


async def check(db, user: Dict[str, Any], barn_id: str, module_key: str, data: Dict[str, Any], *,
                previous: Optional[Dict[str, Any]] = None, archive: bool = False) -> None:
    """Refuse a plan change by someone without plan authority for its horses."""
    if not enabled() or module_key not in ("pasture-schedule", "stall-map"):
        return
    if not is_plan_change(module_key, data, previous, archive):
        return
    auth = await authority(db, barn_id, user)
    if auth is None:
        raise HTTPException(403, {"code": "plan_authority_required", "message": REFUSAL})
    if auth["scope"] == "barn":
        return
    field = "horse_names" if module_key == "pasture-schedule" else "horse_name"
    names = _names((data or {}).get(field)) + _names((previous or {}).get(field))
    ids = await _horse_ids_for(db, barn_id, names)
    if ids is None or not ids <= auth["horse_ids"]:
        raise HTTPException(403, {"code": "plan_authority_scope",
                                  "message": "A trainer (or their designee) plans turnout only for horses on that trainer's roster."})


def move_entry(previous: Dict[str, Any], data: Dict[str, Any], user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """A carried-out move, kept as history (QR-094: "actual location history")."""
    before, after = (previous or {}).get("status"), (data or {}).get("status")
    if before == after:
        return None
    return {"from": before, "to": after, "at": _now(), "by_user_id": user.get("id"),
            "by_name": user.get("full_name") or "Staff"}


async def list_designees(db, user, barn_id: str) -> List[Dict[str, Any]]:
    if _role(user) not in OPERATORS | {"trainer"}:
        raise HTTPException(403, "Only operators see turnout designees.")
    query: Dict[str, Any] = {"barn_id": barn_id, "revoked_at": None}
    if _role(user) == "trainer":
        query["designated_by"] = user.get("id")
    return await db[DESIGNEES].find(query, {"_id": 0}).to_list(500)


async def designate(db, user, barn_id: str, target_id: Any, revoke: bool = False) -> Dict[str, Any]:
    """An operator designates (or stops designating) a current staff member of this barn."""
    role = _role(user)
    if role not in OPERATORS | {"trainer"}:
        raise HTTPException(403, "Only barn managers, barn owners or trainers designate someone.")
    from core.facility_maintenance import _staff_member
    member = await _staff_member(db, barn_id, target_id, "user_id")
    key = {"barn_id": barn_id, "user_id": member["user_id"], "designated_by": user.get("id")}
    now = _now()
    if revoke:
        result = await db[DESIGNEES].update_one({**key, "revoked_at": None}, {"$set": {"revoked_at": now, "revoked_by": user.get("id")}})
        if getattr(result, "matched_count", 1) != 1:
            raise HTTPException(409, "That person is not your designee.")
        return {**key, "revoked_at": now}
    doc = {**key, "name": member["name"], "designated_by_role": role, "designated_at": now, "revoked_at": None}
    await db[DESIGNEES].update_one({**key, "revoked_at": None}, {"$setOnInsert": doc}, upsert=True)
    return doc
