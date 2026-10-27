"""Community Help programs: how members join and which tasks need a
qualification (FF-23-R001, FF-22-R007 / FF-23-R002 in part).

Behind ``FACILITY_FEATURES=help_programs``. QR-080 (accepted): "let the
authorized trainer or barn operator choose invitation only or requests to
join from existing facility/program members, with approval before
participation. Select permitted tasks, participant qualifications and
supervision requirements. Helpers may offer one-time or ongoing availability
and pause or withdraw."

* **Join mode** per program (the facility-wide program, or one trainer's
  roster program): ``open`` (a member opts themselves in, as today),
  ``invitation`` (the operator invites; the member accepts) or ``request``
  (the member asks; the operator approves). In the last two, opting in only
  counts once the member is admitted. Withdrawing is always allowed.
* **Qualifications** are labels the operator names for their program (there
  is no catalogue of qualification types, so none is invented). The operator
  grants labels to admitted members and may require labels for a task type;
  a member without them does not see or report those tasks.

Supervision requirements and one-time versus ongoing availability are not
built; capabilities says so.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

FEATURE = "help_programs"
RULES = "community_help_program_rules"
ADMISSIONS = "community_help_admissions"
JOIN_MODES = ("open", "invitation", "request")
MAX_LABELS = 20
_LABEL = re.compile(r"^[^\x00-\x1f]{1,60}$")
UNAVAILABLE = {
    "supervision": "Supervision requirements for a task are not available yet.",
    "availability": "Offering one-time or ongoing availability is not available yet.",
    "qualification_catalogue": "There is no shared list of qualification types: each program names its own.",
}


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def program_key(scope: str, trainer_user_id: Optional[str]) -> Dict[str, Any]:
    if scope not in ("facility", "trainer"):
        raise HTTPException(422, "scope must be facility or trainer.")
    if scope == "trainer" and (not isinstance(trainer_user_id, str) or not trainer_user_id or len(trainer_user_id) > 100):
        raise HTTPException(422, "A trainer program names its trainer.")
    return {"scope": scope, "trainer_user_id": trainer_user_id if scope == "trainer" else None}


def _labels(value: Any, field: str) -> List[str]:
    if not isinstance(value, list) or len(value) > MAX_LABELS:
        raise HTTPException(422, f"{field} is a list of at most {MAX_LABELS} labels.")
    out: List[str] = []
    for item in value:
        if not isinstance(item, str) or not _LABEL.match(item.strip()):
            raise HTTPException(422, f"Each {field} label is 1 to 60 characters.")
        label = " ".join(item.split())
        if label.lower() not in {x.lower() for x in out}:
            out.append(label)
    return out


def default_rules(barn_id: str, key: Dict[str, Any]) -> Dict[str, Any]:
    return {"barn_id": barn_id, **key, "join_mode": "open", "qualifications": [], "task_requirements": {},
            "version": 0}


async def rules_for(db, barn_id: str, key: Dict[str, Any]) -> Dict[str, Any]:
    row = await db[RULES].find_one({"barn_id": barn_id, **key}, {"_id": 0})
    return row or default_rules(barn_id, key)


def may_operate(user: Dict[str, Any], key: Dict[str, Any]) -> bool:
    """The facility program is run by barn management; a trainer program by its trainer."""
    role = str((user or {}).get("role") or "").strip().lower()
    if key["scope"] == "facility":
        return role in {"admin", "barn_owner", "barn_manager"}
    return role in {"admin", "barn_owner", "barn_manager"} or (role == "trainer" and user.get("id") == key["trainer_user_id"])


async def set_rules(db, user, barn_id: str, key: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    if not may_operate(user, key):
        raise HTTPException(403, "Only the program's operator changes how members join.")
    current = await rules_for(db, barn_id, key)
    version = body.get("version")
    if type(version) is not int or version != current.get("version", 0):
        raise HTTPException(409, {"code": "program_changed", "message": "These program rules changed. Review them first.",
                                  "current": current})
    join_mode = body.get("join_mode", current["join_mode"])
    if join_mode not in JOIN_MODES:
        raise HTTPException(422, "join_mode must be open, invitation or request.")
    qualifications = _labels(body.get("qualifications", current["qualifications"]), "qualifications")
    raw = body.get("task_requirements", current["task_requirements"])
    if not isinstance(raw, dict) or len(raw) > 50:
        raise HTTPException(422, "task_requirements maps task types to labels.")
    requirements: Dict[str, List[str]] = {}
    known = {q.lower() for q in qualifications}
    from core import community_help as ch
    task_types = set(ch.ROUTINE_TASK_CATEGORIES) | set(ch.ROUTINE_CUSTOM_TYPES)
    for task_type, labels in raw.items():
        if not isinstance(task_type, str) or task_type.strip() not in task_types:
            raise HTTPException(422, "A requirement names a routine task type: " + ", ".join(sorted(task_types)) + ".")
        labels = _labels(labels, "task requirement")
        if any(label.lower() not in known for label in labels):
            raise HTTPException(422, "A task can only require this program's own qualifications.")
        if labels:
            requirements[task_type.strip()] = labels
    doc = {**current, "id": current.get("id") or "chp_" + uuid.uuid4().hex[:20], "join_mode": join_mode, "qualifications": qualifications, "task_requirements": requirements,
           "version": current.get("version", 0) + 1, "updated_at": _now(), "updated_by": user.get("id")}
    from pymongo.errors import DuplicateKeyError
    if hasattr(db[RULES], "create_index"):
        # One rules row per program, so two first saves cannot both create one.
        await db[RULES].create_index([("barn_id", 1), ("scope", 1), ("trainer_user_id", 1)], unique=True,
                                     name="community_help_program_rules_key")
    first = not current.get("version")
    query = ({"barn_id": barn_id, **key, "version": {"$exists": False}} if first
             else {"barn_id": barn_id, **key, "version": current["version"]})
    try:
        result = await db[RULES].update_one(query, {"$set": doc}, upsert=first)
    except DuplicateKeyError:
        result = None
    # A first save's upsert inserts (a concurrent first save hits the unique key);
    # a later save that matches nothing lost a race.
    if result is None or (not first and getattr(result, "matched_count", 1) == 0):
        raise HTTPException(409, {"code": "program_changed", "message": "These program rules changed. Review them first."})
    if current["join_mode"] == "open" and join_mode != "open":
        await ensure_admission_index(db)
        doc["carried_over"] = await carry_over_members(db, user, barn_id, key)
    return doc


def _admission_id(barn_id: str, key: Dict[str, Any], user_id: str) -> str:
    return "cha_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{barn_id}|{key['scope']}|{key['trainer_user_id']}|{user_id}").hex


async def admission_for(db, barn_id: str, key: Dict[str, Any], user_id: str) -> Optional[Dict[str, Any]]:
    return await db[ADMISSIONS].find_one({"id": _admission_id(barn_id, key, user_id)}, {"_id": 0})


async def record_admission(db, actor, barn_id: str, key: Dict[str, Any], user_id: str, state: str,
                           qualifications: Optional[List[str]] = None, note: Any = None, *,
                           expected: Optional[str] = None) -> Dict[str, Any]:
    """Move one admission from the state the caller read to ``state``. A
    concurrent change in between is refused, never overwritten."""
    if note is not None and (not isinstance(note, str) or len(note) > 300):
        raise HTTPException(422, "note is text of at most 300 characters.")
    from pymongo.errors import DuplicateKeyError
    aid = _admission_id(barn_id, key, user_id)
    now = _now()
    entry = {"state": state, "at": now, "by_user_id": actor.get("id"), "note": (note or "").strip() or None}
    sets: Dict[str, Any] = {"state": state, "updated_at": now}
    if qualifications is not None:
        sets["qualifications"] = qualifications
    if expected is None:
        try:
            await db[ADMISSIONS].insert_one({"id": aid, "barn_id": barn_id, **key, "user_id": user_id, "qualifications": [],
                                             **sets, "history": [entry]})
        except DuplicateKeyError:
            raise HTTPException(409, "This member's admission changed. Refresh and try again.")
    else:
        result = await db[ADMISSIONS].update_one({"id": aid, "state": expected}, {"$set": sets, "$push": {"history": entry}})
        if getattr(result, "matched_count", 1) != 1:
            raise HTTPException(409, "This member's admission changed. Refresh and try again.")
    return await db[ADMISSIONS].find_one({"id": aid}, {"_id": 0})


async def ensure_admission_index(db) -> None:
    if hasattr(db[ADMISSIONS], "create_index"):
        await db[ADMISSIONS].create_index("id", unique=True, name="community_help_admission_id")


async def carry_over_members(db, actor, barn_id: str, key: Dict[str, Any]) -> int:
    """When an open program starts admitting by invitation or request, the
    members already taking part are admitted, not silently dropped."""
    from core import community_help as ch
    members = await db[ch.MEMBERS_COLLECTION].find({"barn_id": barn_id, "opted_in": True}, {"_id": 0, "user_id": 1}).to_list(5000)
    roster = (await ch.trainer_roster_horse_ids(db, barn_id, key["trainer_user_id"])) if key["scope"] == "trainer" else None
    carried = 0
    for row in members:
        uid = row.get("user_id")
        user = await db.users.find_one({"id": uid}, {"_id": 0, "id": 1, "role": 1, "barn_id": 1}) if uid else None
        if not user:
            continue
        if roster is not None and not (await ch.member_horse_ids(db, barn_id, user)) & roster:
            continue
        if await admission_for(db, barn_id, key, uid):
            continue
        try:
            await record_admission(db, actor, barn_id, key, uid, "approved", None,
                                   "Taking part when the program changed how members join.")
            carried += 1
        except HTTPException:
            pass
    return carried


async def admitted(db, barn_id: str, key: Dict[str, Any], user_id: str, rules: Dict[str, Any]) -> bool:
    row = await admission_for(db, barn_id, key, user_id)
    if rules.get("join_mode", "open") == "open":
        # An open program admits by opting in, unless the member withdrew or was removed.
        return not (row and row.get("state") in ("withdrawn", "revoked"))
    return bool(row and row.get("state") == "approved")


def task_type(task: Dict[str, Any]) -> str:
    """A routine care type (water refill, mucking...) where the task names one, else its category."""
    return str(task.get("routine_care_type") or (task.get("payload") or {}).get("routine_care_type")
               or task.get("category") or "")


def meets_requirements(rules: Dict[str, Any], held: List[str], task: Dict[str, Any]) -> bool:
    required = (rules.get("task_requirements") or {}).get(task_type(task)) or []
    have = {label.lower() for label in held or []}
    return all(label.lower() in have for label in required)


async def apply_admission(db, barn_id: str, user: Dict[str, Any], scope: Dict[str, Any]) -> Dict[str, Any]:
    """Narrow a member's scope to the programs that admitted them. Each
    admitted program keeps its own requirements and the qualifications it
    gave, so one program's labels never satisfy another's."""
    out = dict(scope)
    covered_by = scope.get("covered_by")
    if not covered_by:
        return out
    from core import community_help as ch
    keys: List[Dict[str, Any]] = ([program_key("facility", None)] if covered_by == "facility"
                                  else [program_key("trainer", tid) for tid in scope.get("trainer_user_ids") or []])
    admitted_programs = []
    for key in keys:
        rules = await rules_for(db, barn_id, key)
        if not await admitted(db, barn_id, key, user.get("id"), rules):
            continue
        row = await admission_for(db, barn_id, key, user.get("id"))
        roster = None if key["scope"] == "facility" else sorted(await ch.trainer_roster_horse_ids(db, barn_id, key["trainer_user_id"]))
        admitted_programs.append({**key, "roster": roster, "requirements": rules.get("task_requirements") or {},
                                  "qualifications": (row or {}).get("qualifications") or []})
    out["programs"] = admitted_programs
    if not admitted_programs:
        out.update(mode="not_admitted", horse_ids=None if covered_by == "facility" else [], trainer_user_ids=[])
        return out
    if covered_by == "trainer":
        roster: set = set()
        for program in admitted_programs:
            roster |= set(program["roster"] or [])
        out["trainer_user_ids"] = [p["trainer_user_id"] for p in admitted_programs]
        out["horse_ids"] = sorted(roster & set(scope.get("horse_ids") or []))
    return out


def task_allowed(scope: Dict[str, Any], task: Dict[str, Any]) -> bool:
    """A task is allowed when one admitted program that covers it has its
    requirement met by that same program's qualifications."""
    horses = set(task.get("linked_horse_ids") or [])
    for program in scope.get("programs") or []:
        if program["roster"] is not None and horses and not horses & set(program["roster"]):
            continue
        if meets_requirements({"task_requirements": program["requirements"]}, program["qualifications"], task):
            return True
    return not scope.get("programs")
