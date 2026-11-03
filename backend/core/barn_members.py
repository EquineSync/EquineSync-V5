"""Current members of a barn who hold one of some roles there: the one recipient rule for barn notices.

A person belongs to a barn through their home barn (users.barn_id; empty means the primary barn) or through
an active facility membership in ``account_memberships`` (core/active_barn.py). Recipient builders that read
only ``users.barn_id`` leave out a trainer, owner or manager who works at the barn by membership, so such a
person is never told (3 Nov 2026: Care's missed-care notice, C79, and others).

The rule matches core/facility_maintenance.barn_principal: at a person's home barn their home role decides; at
another barn only an active membership's own role counts (a row mirroring the home barn, or one with no role,
does not); pending, suspended, rejected and ended accounts are never included (principal_is_current), nor are
a closed account or a suspended role, which that check lets through and care's missed-care notice never told (C79).
Self-contained on purpose: callers import it at call time, so harnesses that stub other core modules still load.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List

from core.account_memberships import (MEMBERSHIP_STATUS_ACTIVE, PRINCIPAL_STATUS_PROJECTION, SOURCE_USERS_MIRROR,
                                      principal_is_current)
from core.tenancy import PRIMARY_BARN_ID, resolve_barn_id

MEMBERSHIPS = "account_memberships"
_PERSON = {**PRINCIPAL_STATUS_PROJECTION, "barn_id": 1, "role": 1}


def _told(person: dict) -> bool:
    if str(person.get("account_status") or "").strip().lower() == "closed":
        return False
    if str(person.get("role_status") or "").strip().lower() == "suspended":
        return False
    return principal_is_current(person)


def _home_query(barn_id: str) -> dict:
    if barn_id != PRIMARY_BARN_ID:
        return {"barn_id": barn_id}
    return {"$or": [{"barn_id": barn_id}, {"barn_id": {"$in": [None, ""]}}, {"barn_id": {"$exists": False}}]}


async def members(db, barn_id: Any, roles: Iterable[str], *, limit: int = 500) -> Dict[str, str]:
    """{user id: the role held here} for the current members of ``barn_id`` who hold one of ``roles`` there."""
    wanted = sorted({r for r in roles if isinstance(r, str) and r})
    if not isinstance(barn_id, str) or not barn_id or not wanted:
        return {}
    found: Dict[str, str] = {}
    for row in await db.users.find({**_home_query(barn_id), "role": {"$in": wanted}}, _PERSON).to_list(limit):
        if row.get("id") and row.get("role") in wanted and resolve_barn_id(row) == barn_id and _told(row):
            found[row["id"]] = row["role"]
    rows = await db[MEMBERSHIPS].find(
        {"membership_status": MEMBERSHIP_STATUS_ACTIVE, "account_type": "facility", "source": {"$ne": SOURCE_USERS_MIRROR},
         "role": {"$in": wanted}, "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]},
        {"_id": 0, "user_id": 1, "role": 1}).to_list(limit)
    guests: Dict[str, str] = {}
    for m in rows:
        uid = m.get("user_id")
        if isinstance(uid, str) and m.get("role") in wanted and uid not in found:
            guests.setdefault(uid, m["role"])
    if guests:
        for person in await db.users.find({"id": {"$in": sorted(guests)}}, _PERSON).to_list(len(guests)):
            # At their own barn the home role decides (handled above); here only the membership counts.
            if person.get("id") and resolve_barn_id(person) != barn_id and _told(person):
                found[person["id"]] = guests[person["id"]]
    return found


async def member_ids(db, barn_id: Any, roles: Iterable[str], *, limit: int = 500) -> List[str]:
    """Ids of the current members of ``barn_id`` who hold one of ``roles`` there, sorted."""
    return sorted(await members(db, barn_id, roles, limit=limit))
