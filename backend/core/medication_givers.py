"""core/medication_givers.py — who may give a medication order's doses (C54 and C56, 3 Nov 2026; FF-10-R001 with part of
FF-10-R002), behind CARE_ORDER_GIVERS_ENABLED (off).

C54: the order form makes "who is authorized to give the medicine" quick to enter, and nothing is filled in for the
person. C56: approved staff, the facility owner or manager, the trainer, or the owner may give a dose, and this is
checked again when the dose is recorded. With the switch on:

* An order may name who may give it (``givers``: user ids), chosen from the horse's pool (``giver_pool``). Naming a
  staff member on the order is that member's approval for it: no separate mark exists. Never filled in: an order that
  names no one stores no ``givers``.
* When a dose of an order that names givers is recorded, the person it is recorded for is checked again, against the
  order and against the pool as it stands then. A named giver who still qualifies gets ``giver_check: "named"`` on the
  dose. The dose writes that name an order: POST /api/medication-logs with its queued replay, and the held queued dose
  a sync-conflict resolve writes, which is the queued person's.
* Not decided yet, so unchanged: a dose recorded by someone the order doesn't name, or who no longer qualifies, and what
  an order that names no one allows. Those doses are recorded as before, with no ``giver_check``.

A medication task (the Medications screen, Today) and a Health Care Logs entry name no order, so this can't reach them.
Off, ``givers`` is ignored where sent and nothing here is read.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

GIVERS_ENV = "CARE_ORDER_GIVERS_ENABLED"
MAX_GIVERS = 20
NAMED = "named"
GIVERS_INVALID = "Medication givers is not valid"
NOT_A_GIVER = "Choose who may give it from the people listed for this horse."


def enabled() -> bool:
    return str(os.environ.get(GIVERS_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


def normalized(value: Any) -> Optional[List[str]]:
    """The givers an order names, as stored: distinct ids, sorted; None for none. Another shape is refused."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > MAX_GIVERS or not all(_an_id(uid) for uid in value):
        raise HTTPException(422, GIVERS_INVALID)
    return sorted(set(value)) or None


def _an_id(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip() and len(value) <= 128


def draft_givers_fit(value: Any) -> bool:
    """A private draft's givers: a list of ids, as many as the form takes (core/medication_orders.draft_problem)."""
    return isinstance(value, list) and len(value) <= MAX_GIVERS and all(_an_id(uid) for uid in value)


async def giver_pool(db, horse: Dict[str, Any]) -> Dict[str, str]:
    """{user id: basis} for who may be named to give this horse's doses (C56): the current staff of the horse's barn
    ("management" for its admin, owner or manager, else "staff"), the horse's trainer ("trainer"), and its owner side
    ("owner_side": the people named on it or on its owner records, a minor's verified guardians in the minor's place).
    Someone the owner removed from the horse is never in it, nor anyone whose account has ended."""
    from core import barn_members
    from core.account_memberships import principal_is_current
    from core.barn_scope import BARN_MANAGEMENT_ROLES, BARN_STAFF_ROLES
    from core.community_help import assigned_trainer_id
    from core.horse_ledger_grants import is_removed_custodian
    from core.turnout_approvals import owner_side_recipients
    barn_id = horse.get("barn_id")
    if not isinstance(barn_id, str) or not barn_id:
        return {}
    pool: Dict[str, str] = {}
    for uid in await owner_side_recipients(db, barn_id, horse):
        pool[uid] = "owner_side"
    for uid, role in (await barn_members.members(db, barn_id, BARN_STAFF_ROLES)).items():
        pool[uid] = "management" if role in BARN_MANAGEMENT_ROLES else "staff"
    trainer = await assigned_trainer_id(db, barn_id, horse)
    if trainer:
        pool[trainer] = "trainer"
    people = await db.users.find({"id": {"$in": sorted(pool)}}, {"_id": 0}).to_list(None) if pool else []
    current = {p["id"] for p in people if principal_is_current(p) and not is_removed_custodian(p, horse)}
    return {uid: basis for uid, basis in pool.items() if uid in current}


async def require_in_pool(db, horse: Dict[str, Any], givers: List[str]) -> None:
    """Refuses a new order naming anyone who isn't in the horse's pool now."""
    pool = await giver_pool(db, horse)
    if any(uid not in pool for uid in givers):
        raise HTTPException(422, NOT_A_GIVER)


async def offered(db, horse: Dict[str, Any]) -> List[Dict[str, Optional[str]]]:
    """The quick-entry form's choices: each person in the pool with their name and the role label they hold at the
    horse's barn (core/care_dose_list's, as a dose's giver is shown), by name. Nobody is chosen for the person."""
    from core import barn_members
    from core.care_dose_list import profile_type
    pool = await giver_pool(db, horse)
    if not pool:
        return []
    people = await db.users.find({"id": {"$in": sorted(pool)}},
                                 {"_id": 0, "id": 1, "full_name": 1, "display_name": 1, "role": 1, "barn_id": 1,
                                  "profile_type": 1}).to_list(None)
    rows = await barn_members.members(db, horse["barn_id"], barn_members.ANY_ROLE, only=sorted(pool))
    out = []
    for person in people:
        name = (person.get("display_name") or person.get("full_name") or "").strip()
        role = rows.get(person["id"])
        home = person.get("barn_id") == horse["barn_id"]
        out.append({"id": person["id"], "name": name or None,
                    "role": profile_type(str(role or "").strip().lower(), person.get("profile_type") if home else None)
                    if role else None})
    return sorted(out, key=lambda p: ((p["name"] or "").lower(), p["id"]))


async def check_at_recording(db, order: Dict[str, Any], person_id: Any) -> Optional[str]:
    """What a dose of ``order`` recorded for ``person_id`` keeps of the giver check, read when the dose is recorded:
    ``NAMED`` when the order names this person and they are still in the horse's pool; else None, and the dose is
    recorded as before (a refusal, and what an order that names no one allows, are not decided yet)."""
    if not enabled() or not isinstance(person_id, str) or not person_id:
        return None
    row = await db.medications.find_one({"id": order.get("id"), "barn_id": order.get("barn_id")},
                                        {"_id": 0, "givers": 1, "horse_id": 1})
    givers = (row or {}).get("givers")
    if not isinstance(givers, list) or person_id not in givers:
        return None
    horse = await db.horses.find_one({"id": row.get("horse_id") or order.get("horse_id")}, {"_id": 0})
    if not horse or person_id not in await giver_pool(db, horse):
        return None
    return NAMED
