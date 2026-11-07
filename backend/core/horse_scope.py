"""core/horse_scope.py — the removed-custodian read fence outside the ledger
(FD-2026-09-09-27 follow-up; rubric item ``removed_custodian_barn_wide_reads``).

FD-27 lets a horse's owner remove a barn owner, barn manager, or trainer from
the horse. ``routes/horse_ledger.py`` already refuses a removed custodian on
every ledger read (``removed_custodian_user_ids`` on the horse). Until this
module, the barn-scoped reads outside the ledger (the horse list and detail,
passports, the care lists keyed by horse, the onboarding name lists, the
operations horse lookups) still showed the horse to that person because they
scope by ``barn_id`` alone.

These helpers add the exclusion to that scope:

* ``horse_read_filter(user, extra)``: ``tenancy.barn_filter`` plus
  ``removed_custodian_exclusion(user)`` for the ``horses`` collection. A
  removed custodian gets the same 404 as a horse in another barn; nothing
  reveals that the horse exists.
* ``account_horse_read_filter(db, user, ...)``: the same over the BN3C
  account-context filter used by the horse list and detail routes.
* ``fenced_horse_ids(db, user)``: the ids of the horses in the caller's barn
  that removed the caller, for collections keyed by ``horse_id``.
* ``care_read_filter(db, user, extra, horse_id=...)``: ``barn_filter`` plus
  ``horse_id: {"$nin": fenced ids}`` for the care lists; a fenced ``horse_id``
  asked for by name is a 404.

Owners are never removed from their own horse (FD-28), so nothing here fences
anyone named in an owner field, whatever the list says. A removed person who
later receives the horse comes off the list at the transfer; providers read
through their grants (``core/provider_access.py``), which the FD-27
revocation already ends; platform roles reach any record through the
EquineSync Admin assist surface (FD-31), which does not use these helpers.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.account_route_context import account_barn_filter
from core.horse_ledger_grants import REMOVED_FIELD
from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, is_owner_of
from core.tenancy import barn_filter, resolve_barn_id

HORSE_NOT_FOUND = "Horse not found"

# Who stays fenced from what a barn kept when a horse left it: "barn|person". The removal itself is cleared on arrival.
LEFT_BEHIND_FIELD = "left_behind_removals"


def removed_custodian_exclusion(user: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The ``horses`` clause that hides a horse from a custodian its owner removed, never from one of its owners
    (the five fields of ``leasee_grants.is_owner_of``). Add it with ``with_fence``, so a query's own ``$or`` survives."""
    user_id = (user or {}).get("id")
    if not user_id:
        return {}
    return {"$or": [{REMOVED_FIELD: {"$nin": [user_id]}},
                    *({field: user_id} for field in (*OWNER_FIELDS, *OWNER_LIST_FIELDS))]}


def with_fence(query: Dict[str, Any], user: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """``query`` narrowed by the exclusion, alongside whatever it already holds."""
    clause = removed_custodian_exclusion(user)
    if clause:
        query["$and"] = [*query.get("$and", []), clause]
    return query


async def take_off_the_list(db, horse_id: Optional[str], user_id: Optional[str], *, session=None) -> None:
    """The owner removed this person, and now they are the owner, by account or through an owner record, in every barn
    the horse left them behind in. Its own write, matched on the list: a move leaves the field null, and ``$pull`` on null
    fails, which would refuse the transfer."""
    if not user_id:
        return
    from core.leasee_grants import people_behind
    options = {"session": session} if session else {}
    people = {user_id, *await people_behind(db, [user_id])}
    for person in people:
        await db.horses.update_one({"id": horse_id, REMOVED_FIELD: person}, {"$pull": {REMOVED_FIELD: person}}, **options)
    row = await db.horses.find_one({"id": horse_id}, {"_id": 0, LEFT_BEHIND_FIELD: 1}, **options) or {}
    behind = [entry for entry in row.get(LEFT_BEHIND_FIELD) or [] if entry.rsplit("|", 1)[-1] in people]
    if behind:
        await db.horses.update_one({"id": horse_id}, {"$pull": {LEFT_BEHIND_FIELD: {"$in": behind}}}, **options)


# FF-06-R005: a list a person picks a horse from leaves out a profile merged into another, so nothing new is recorded on
# it. The merged profile itself still reads by id, and its records stay on it.
NOT_MERGED: Dict[str, Any] = {"lifecycle_state": {"$ne": "merged"}}


def horse_read_filter(user: Optional[Dict[str, Any]], extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """``barn_filter`` for the ``horses`` collection with the removed-custodian exclusion."""
    return with_fence(barn_filter(user, extra), user)


async def account_horse_read_filter(
    db, user: Dict[str, Any], *, account_id: Optional[str] = None, extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """``account_barn_filter`` for the ``horses`` collection with the exclusion."""
    return with_fence(await account_barn_filter(db, user, account_id=account_id, extra=extra), user)


def left_behind(barn_id: Optional[str], user_id: Optional[str]) -> str:
    """One entry of ``LEFT_BEHIND_FIELD``: this person stays fenced from what this barn kept when the horse moved on."""
    return f"{barn_id}|{user_id}"


async def fenced_horse_ids(db, user: Optional[Dict[str, Any]], barn_id: Optional[str] = None) -> List[str]:
    """Ids of the horses in the caller's barn (or ``barn_id``, the facility a read resolved) whose owner removed the
    caller, and of horses that have left it with that removal standing, whose rows stayed behind there (FD-27 with
    FD-49). A horse the caller owns is never one of them."""
    user_id = (user or {}).get("id")
    if not user_id:
        return []
    barn = barn_id or resolve_barn_id(user)
    fields = {"_id": 0, "id": 1, **{field: 1 for field in (*OWNER_FIELDS, *OWNER_LIST_FIELDS)}}
    rows = await db.horses.find({"barn_id": barn, REMOVED_FIELD: user_id}, fields).to_list(1000)
    rows += await db.horses.find({LEFT_BEHIND_FIELD: left_behind(barn, user_id)}, fields).to_list(1000)
    return list(dict.fromkeys(row["id"] for row in rows if row.get("id") and not is_owner_of(user, row)))


async def fence_clause(db, user: Optional[Dict[str, Any]], field: str, barn_id: Optional[str] = None) -> Dict[str, Any]:
    """FD-27 for a barn-wide read of rows naming horses in ``field`` (a horse id or a list of them): leave out the
    horses whose owner removed the reader. Empty for everyone else, so their query is unchanged."""
    fenced = await fenced_horse_ids(db, user, barn_id)
    return {field: {"$nin": fenced}} if fenced else {}


async def care_read_filter(
    db, user: Optional[Dict[str, Any]], extra: Optional[Dict[str, Any]] = None, *, horse_id: Optional[str] = None,
) -> Dict[str, Any]:
    """``barn_filter`` for a collection keyed by ``horse_id`` with the fenced horses excluded.

    ``horse_id`` (or ``extra["horse_id"]``) naming a fenced horse raises the
    same 404 the horse routes give, so a list filtered to that horse cannot
    confirm it exists.
    """
    query = barn_filter(user, extra)
    if horse_id is not None:
        query["horse_id"] = horse_id
    # Audit finding 12 (2 Oct 2026): barn scope alone gave every member every
    # horse's health records. Anyone who is not barn staff reads only the
    # records of their own horses; another horse asked for by id is the same 404.
    from core import barn_scope
    if not barn_scope.is_barn_staff(user):
        own = await barn_scope.own_horse_ids(db, user, resolve_barn_id(user))
        requested = query.get("horse_id")
        if requested is None:
            query["horse_id"] = {"$in": own}
        elif not isinstance(requested, str) or requested not in own:
            raise HTTPException(404, HORSE_NOT_FOUND)
        return query
    fenced = await fenced_horse_ids(db, user)
    if not fenced:
        return query
    requested = query.get("horse_id")
    if requested is None:
        query["horse_id"] = {"$nin": fenced}
    elif isinstance(requested, str) and requested in fenced:
        raise HTTPException(404, HORSE_NOT_FOUND)
    return query
