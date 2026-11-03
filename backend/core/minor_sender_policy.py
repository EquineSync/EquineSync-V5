"""Who may message a minor (founder C47, 2 Nov 2026; design approved as C49).

"Staff doesn't need to be able to message minors. The only person who should
be able to message minors are trainers, barn owners who also run their own
training program, or managers who also run a training program. Any
communication with minor must always have guardian attached regardless of
sender."

A minor is anyone the recipient rules treat as needing a guardian: 13 to 17,
under 13, or unknown age (core.minor_communication.resolve_minor_recipients).
The sender is judged by the role they hold in the barn the message is sent in
(core.facility_maintenance.barn_principal: home barn, or an active second-barn
membership), so ended staff never qualify:

- a current trainer of the barn may (C49 Q2: any trainer in the barn);
- a barn owner, barn manager or barn admin may when they run a training
  program here: the "Runs a training program" setting below, or an active
  training program naming them as its trainer;
- anyone else may not: grooms, working students (C49 Q3: also when they are the
  minor's guardian), service providers, owners, riders and parents.

The setting lives in its own collection, one row per barn and person, because
a home barn's management has only the users-mirror membership row, which the
startup backfill rebuilds. The barn owner sets it for themselves and for the
barn's managers and admins (C49 Q1: an owner may self-attest); a barn admin
sets it for managers; nobody else sets it, and a manager never sets their own.

Behind ``COMMS_FEATURES`` (core.comms_features), off by default, so a promotion
changes nothing until the founder turns it on: with ``minor_sender_policy``
unset every sender may name a minor as before, no reader is marked
``minor_reader``, and the C47 holds and echo scope do not apply.
``minor_sender_policy_setup`` opens only the setting and the age prompt.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException

COLLECTION = "training_program_runners"
MANAGEMENT_ROLES = frozenset({"admin", "barn_owner", "barn_manager"})

NOT_PERMITTED = {
    "code": "MINOR_MESSAGING_NOT_PERMITTED",
    "message": ("Only trainers, and barn owners or managers who run a training program, can message a rider "
                "under 18. You can message their guardian instead."),
}
HINT_OWNER = 'If you run a training program, turn on "Runs a training program" for your account in Staff.'
HINT_STAFF_MANAGEMENT = 'If you run a training program, ask the barn owner to turn on "Runs a training program" for you in Staff.'


def in_effect() -> bool:
    from core import comms_features
    return comms_features.enabled(comms_features.MINOR_SENDER_POLICY)


def setup_open() -> bool:
    from core import comms_features
    return in_effect() or comms_features.enabled(comms_features.MINOR_SENDER_POLICY_SETUP)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _key(barn_id: str, user_id: str) -> str:
    return f"tpr:{barn_id}:{user_id}"


async def role_here(db, barn_id: Optional[str], user: Dict[str, Any]) -> Optional[str]:
    """The role this person holds in this barn now, or None if they are not a current member."""
    from core.facility_maintenance import barn_principal  # call time: harnesses stub core modules
    if not barn_id or not user.get("id"):
        return None
    person = await barn_principal(db, barn_id, user.get("id"))
    return str((person or {}).get("role") or "").strip().lower() or None


async def runs_training_program(db, barn_id: str, user_id: str) -> bool:
    if await getattr(db, COLLECTION).find_one({"_id": _key(barn_id, user_id), "on": True}, {"_id": 1}):
        return True
    return bool(await db.training_programs.find_one(
        {"barn_id": barn_id, "trainer_user_id": user_id, "status": "active"}, {"_id": 0, "id": 1}))


async def may_message_minors(db, barn_id: Optional[str], user: Dict[str, Any]) -> bool:
    if not in_effect():
        return True                       # the rule is off: every sender may, as before C47
    return await eligible_to_message_minors(db, barn_id, user)


async def eligible_to_message_minors(db, barn_id: Optional[str], user: Dict[str, Any]) -> bool:
    """The rule's answer whether or not it is in effect, for a record that must hold once it is
    (an owner update's ``author_may_reach_minors``, stamped at publish: C47 row 13)."""
    role = await role_here(db, barn_id, user)
    if role == "trainer":
        return True
    return role in MANAGEMENT_ROLES and await runs_training_program(db, barn_id, user["id"])


def minors_among(resolved: Iterable[Dict[str, Any]], sender_id: Optional[str]) -> List[Dict[str, Any]]:
    """The resolved minors who would receive it (never the sender, whose own guardians are copied)."""
    return [item for item in resolved or [] if str(item.get("user_id") or "") != str(sender_id or "")]


async def require_may_message(db, *, barn_id: Optional[str], user: Dict[str, Any], minors: List[Dict[str, Any]],
                              request: Any = None) -> None:
    """Refuse (403, ids-only audit) when a sender who may not message minors names one."""
    if not minors or await may_message_minors(db, barn_id, user):
        return
    from core import audit  # call time, as for the other core modules
    role = await role_here(db, barn_id, user)
    await audit.record(
        action="minor_communication.sender_not_permitted", user=user, request=request,
        resource_type="student_profile", resource_id=None, outcome="denied", status_code=403,
        metadata={"sender_role": role, "student_profile_ids": sorted({str(m.get("student_profile_id"))
                                                                    for m in minors if m.get("student_profile_id")})},
    )
    detail: Dict[str, Any] = dict(NOT_PERMITTED)
    if role == "barn_owner":
        detail["hint"] = HINT_OWNER
    elif role in MANAGEMENT_ROLES:
        detail["hint"] = HINT_STAFF_MANAGEMENT
    raise HTTPException(status_code=403, detail=detail)


# ---------------------------------------------------------------- the setting

def may_set(actor_id: str, actor_role: Optional[str], person_id: str, person_role: Optional[str]) -> bool:
    if person_role not in MANAGEMENT_ROLES:
        return False
    if actor_role == "barn_owner":
        return True                       # themselves (C49 Q1), managers and admins
    if actor_role == "admin":
        return person_role == "barn_manager" and person_id != actor_id
    return False                          # a manager never sets theirs; staff never set any


async def list_people(db, barn_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
    """Barn management's view: each current owner, manager and admin, whether the setting is on, and
    whether this viewer may change it."""
    from core.facility_maintenance import barn_principals
    actor_role = await role_here(db, barn_id, user)
    if actor_role not in MANAGEMENT_ROLES:
        raise HTTPException(403, "Only barn management sees who runs a training program.")
    candidates = {r["id"] for r in await db.users.find({"barn_id": barn_id, "role": {"$in": sorted(MANAGEMENT_ROLES)}},
                                                        {"_id": 0, "id": 1}).to_list(500) if r.get("id")}
    candidates |= {r["user_id"] for r in await db.account_memberships.find(
        {"account_type": "facility", "membership_status": "active", "role": {"$in": sorted(MANAGEMENT_ROLES)},
         "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]}, {"_id": 0, "user_id": 1}).to_list(500) if r.get("user_id")}
    people = await barn_principals(db, barn_id, sorted(candidates))
    rows = {r["user_id"]: r for r in await db[COLLECTION].find({"barn_id": barn_id}, {"_id": 0}).to_list(500)}
    out = []
    for uid, person in sorted(people.items(), key=lambda kv: (kv[1].get("name") or "", kv[0])):
        role = str(person.get("role") or "").lower()
        if role not in MANAGEMENT_ROLES:
            continue
        row = rows.get(uid) or {}
        program = bool(await db.training_programs.find_one(
            {"barn_id": barn_id, "trainer_user_id": uid, "status": "active"}, {"_id": 0, "id": 1}))
        out.append({"user_id": uid, "name": person.get("name") or "Member", "role": role,
                    "on": bool(row.get("on")), "version": int(row.get("version") or 0),
                    "has_active_program": program,
                    "can_change": may_set(user["id"], actor_role, uid, role)})
    return {"people": out}


async def set_on(db, barn_id: str, user: Dict[str, Any], person_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    from core.facility_maintenance import barn_principal
    actor_role = await role_here(db, barn_id, user)
    person = await barn_principal(db, barn_id, person_id)
    person_role = str((person or {}).get("role") or "").lower() or None
    if not person or person_role not in MANAGEMENT_ROLES:
        raise HTTPException(422, "Choose a current barn owner, manager or admin of this barn.")
    if not may_set(user["id"], actor_role, person_id, person_role):
        raise HTTPException(403, "Only the barn owner, or an admin for a barn manager, sets this.")
    on = body.get("on")
    if not isinstance(on, bool):
        raise HTTPException(422, "on must be true or false")
    version = body.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 0:
        raise HTTPException(422, "version must be the version you saw")
    key = _key(barn_id, person_id)
    current = await db[COLLECTION].find_one({"_id": key}, {"_id": 0, "on": 1, "version": 1}) or {}
    if int(current.get("version") or 0) != version:
        raise HTTPException(409, "This changed since you looked. Refresh and try again.")
    from pymongo.errors import DuplicateKeyError
    try:
        result = await db[COLLECTION].update_one(
            # A first write only creates (a row someone else just made collides on _id: 409).
            {"_id": key, "version": version} if version else {"_id": key, "version": {"$exists": False}},
            {"$set": {"barn_id": barn_id, "user_id": person_id, "on": on, "set_by_user_id": user["id"],
                      "set_by_role": actor_role, "set_at": _now_iso()}, "$inc": {"version": 1}},
            upsert=not version)
    except DuplicateKeyError:
        raise HTTPException(409, "This changed since you looked. Refresh and try again.") from None
    if getattr(result, "matched_count", 1) == 0 and not getattr(result, "upserted_id", None):
        raise HTTPException(409, "This changed since you looked. Refresh and try again.")
    return {"user_id": person_id, "on": on, "previous": bool(current.get("on")), "version": version + 1,
            "set_by_role": actor_role}
