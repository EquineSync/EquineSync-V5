"""Current members of a barn who hold one of some roles there: the one recipient rule for barn notices.

A person belongs to a barn through their home barn (users.barn_id; empty means the primary barn) or through
an active facility membership in ``account_memberships`` (core/active_barn.py). Recipient builders that read
only ``users.barn_id`` leave out a trainer, owner or manager who works at the barn by membership, so such a
person is never told (3 Nov 2026: Care's missed-care notice, C79, and others).

The rule is the read path's (core/active_barn.py), so nobody is told about what they can't open: at a person's
home barn their home role decides; at another barn the person's first active row there decides, oldest first, and
only by its own role (a person with two rows acts by the first, not whichever matches). account_id places a row only
when it has no barn_id: a corrected row belongs to its barn_id (F-30-10). A row mirroring the home barn, or one whose
role isn't active, doesn't count. A role-less first row tells nobody: the read path would fall back to the home role,
a leniency that shouldn't widen a notice. Pending, suspended, rejected and ended accounts are never
included (principal_is_current), nor are a closed account or a suspended role, which that check lets through and
care's missed-care notice never told (C79). Everyone is read: a cap here would silently leave people out.
Self-contained on purpose: callers import it at call time, so harnesses that stub other core modules still load.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from core.account_memberships import (MEMBERSHIP_STATUS_ACTIVE, PRINCIPAL_STATUS_PROJECTION, SOURCE_USERS_MIRROR,
                                      principal_is_current)
from core.tenancy import PRIMARY_BARN_ID, resolve_barn_id

MEMBERSHIPS = "account_memberships"
ANY_ROLE = object()  # members(): everyone who holds a role here, whichever it is
SCHEDULE_TRAINER_ROLES = frozenset({"trainer"})
PERSON_PROJECTION = {**PRINCIPAL_STATUS_PROJECTION, "barn_id": 1, "role": 1}


def person_is_current(person: dict) -> bool:
    if str(person.get("account_status") or "").strip().lower() == "closed":
        return False
    if str(person.get("role_status") or "").strip().lower() == "suspended":
        return False
    return principal_is_current(person)


def _home_query(barn_id: str) -> dict:
    if barn_id != PRIMARY_BARN_ID:
        return {"barn_id": barn_id}
    return {"$or": [{"barn_id": barn_id}, {"barn_id": {"$in": [None, ""]}}, {"barn_id": {"$exists": False}}]}


def placed_at(barn_id: Any) -> dict:
    """The query placing a membership row at ``barn_id``: account_id counts only when the row has no barn_id."""
    return {"$or": [{"barn_id": barn_id}, {"barn_id": {"$in": [None, ""]}, "account_id": barn_id}]}


async def first_rows(db, barn_id: Any, user_ids: Optional[Iterable[str]] = None, *,
                     session=None) -> Dict[str, Dict[str, Any]]:
    """{user id: {"role": ...}} from each person's first membership row at ``barn_id`` by the read path's rule: the
    row that decides for them there, oldest first, whatever its role. The row carries no role key if it has none.
    ``session``: read inside the caller's transaction (who is staff, read at a horse merge's own snapshot)."""
    query = {"membership_status": MEMBERSHIP_STATUS_ACTIVE, "account_type": "facility", "source": {"$ne": SOURCE_USERS_MIRROR},
             **placed_at(barn_id)}
    if user_ids is not None:
        query["user_id"] = {"$in": sorted(user_ids)}
    rows = await db[MEMBERSHIPS].find(query, {"_id": 0, "user_id": 1, "role": 1, "role_status": 1},
                                      **({"session": session} if session is not None else {})).sort("_id", 1).to_list(None)
    first: Dict[str, Dict[str, Any]] = {}
    for m in rows:  # one row per person, whatever its role: the read path uses the first
        if isinstance(m.get("user_id"), str) and str(m.get("role_status") or "active").strip().lower() == "active":
            first.setdefault(m["user_id"], {k: m[k] for k in ("role",) if k in m})
    return first


async def members(db, barn_id: Any, roles: Any, only: Optional[Iterable[str]] = None, *,
                  session=None) -> Dict[str, str]:
    """{user id: the role held here} for the current members of ``barn_id`` who hold one of ``roles`` there (or any
    role, with ANY_ROLE), among ``only`` when given. ``session``: read inside the caller's transaction."""
    within = {"session": session} if session is not None else {}
    wanted = None if roles is ANY_ROLE else sorted({r for r in roles if isinstance(r, str) and r})
    if not isinstance(barn_id, str) or not barn_id or wanted == []:
        return {}
    def holds(role: Any) -> bool:
        return bool(role) if wanted is None else role in wanted
    ids = None if only is None else sorted({u for u in only if isinstance(u, str) and u})
    among = {} if ids is None else {"id": {"$in": ids}}
    role_query = {} if wanted is None else {"role": {"$in": wanted}}
    found: Dict[str, str] = {}
    for row in await db.users.find({**_home_query(barn_id), **role_query, **among}, PERSON_PROJECTION, **within).to_list(None):
        if row.get("id") and holds(row.get("role")) and resolve_barn_id(row) == barn_id and person_is_current(row):
            found[row["id"]] = row["role"]
    first = await first_rows(db, barn_id, ids, session=session)
    guests = {uid: m.get("role") for uid, m in first.items() if holds(m.get("role")) and uid not in found}
    if guests:
        for person in await db.users.find({"id": {"$in": sorted(guests)}}, PERSON_PROJECTION, **within).to_list(None):
            # At their own barn the home role decides (handled above); here only the membership counts.
            if person.get("id") and resolve_barn_id(person) != barn_id and person_is_current(person):
                found[person["id"]] = guests[person["id"]]
    return found


async def member_rows(db, barn_id: Any, roles: Iterable[str], ids: Optional[Iterable[str]], projection: dict) -> List[Dict[str, Any]]:
    """Project current members holding a requested role here. Pass ids to check specific people, or None for all."""
    here = await members(db, barn_id, roles, only=ids)
    if not here:
        return []
    return await db.users.find({"id": {"$in": sorted(here)}}, projection).to_list(None)


async def member_ids(db, barn_id: Any, roles: Iterable[str]) -> List[str]:
    """Ids of the current members of ``barn_id`` who hold one of ``roles`` there, sorted."""
    return sorted(await members(db, barn_id, roles))
