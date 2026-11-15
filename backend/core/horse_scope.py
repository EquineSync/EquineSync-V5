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
    """The owner removed this person, and now they are the owner, by account or through an owner record. Its own write,
    matched on the list: a move leaves the field null, and ``$pull`` on null fails, which would refuse the transfer."""
    if not user_id:
        return
    from core.leasee_grants import people_behind
    for person in {user_id, *await people_behind(db, [user_id])}:
        await db.horses.update_one({"id": horse_id, REMOVED_FIELD: person}, {"$pull": {REMOVED_FIELD: person}},
                                   **({"session": session} if session else {}))


# FF-06-R005: a list a person picks a horse from leaves out a profile merged into another, so nothing new is recorded on
# it. The merged profile itself still reads by id, and its records stay on it.
NOT_MERGED: Dict[str, Any] = {"lifecycle_state": {"$ne": "merged"}}


def horse_read_filter(user: Optional[Dict[str, Any]], extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """``barn_filter`` for the ``horses`` collection with the removed-custodian exclusion."""
    return with_fence(barn_filter(user, extra), user)


async def refuse_merged(db, user: Dict[str, Any], horse: Optional[Dict[str, Any]], *,
                        then: str = "make the change there") -> None:
    """FF-06-R005: a profile merged into another keeps its record as it was, so nothing new is written to it and no
    provider is granted it (the lead, 11 Nov 2026, from #1371). One rule for the horse ledger's routes and the care
    editor commands bound to them; an ending (a grant archived, an alert closed) is the caller's to let through, and a
    permission refusal comes before this. The person is sent to the kept horse, named only when they can read it."""
    if not horse or horse.get("lifecycle_state") != "merged":
        return
    from fastapi import HTTPException
    kept_id = horse.get("merged_into_horse_id")
    kept = await db.horses.find_one(horse_read_filter(user, {"id": kept_id}), {"_id": 0, "name": 1}) if kept_id else None
    name = (kept or {}).get("name")
    name = name.strip() if isinstance(name, str) and name.strip() else "another horse"
    raise HTTPException(409, {"code": "horse_merged", "message": f"This profile was merged into {name}; {then}."})


async def hold_unmerged(db, horse_id: Any, *, session) -> bool:
    """FF-06-R005 for a writer whose own write lands somewhere other than the horse (a profile, a request row): inside
    that writer's transaction, a real write on the horse under the merge's own condition (``lifecycle_state != merged``).

    A check-then-act read conflicts with nothing, and an update that changes nothing conflicts with nothing either, so
    this sets ``updated_at``. Then:
    - a merge that committed before this transaction's snapshot leaves it matching nothing (False: the caller aborts);
    - a merge that commits after the snapshot makes it a write conflict, and with_transaction retries the caller, whose
      retry matches nothing;
    - a merge that starts after this write conflicts with it, and the merge is the one that retries.
    Call it last in the transaction, after the writer's own reads and writes."""
    from datetime import datetime, timezone
    done = await db.horses.update_one({"id": horse_id, "lifecycle_state": {"$ne": "merged"}},
                                      {"$set": {"updated_at": datetime.now(timezone.utc).isoformat()}}, session=session)
    return bool(done.matched_count)


async def in_transaction(db, apply):
    """Run ``apply(session)`` in one snapshot transaction, majority-committed, as the merge itself runs."""
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    async with await db.client.start_session() as session:
        return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                              write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


async def account_horse_read_filter(
    db, user: Dict[str, Any], *, account_id: Optional[str] = None, extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """``account_barn_filter`` for the ``horses`` collection with the exclusion."""
    return with_fence(await account_barn_filter(db, user, account_id=account_id, extra=extra), user)


async def fenced_horse_ids(db, user: Optional[Dict[str, Any]], barn_id: Optional[str] = None) -> List[str]:
    """Ids of the horses whose owner removed the caller, in any barn: a horse that has moved leaves rows behind in the
    barn the caller is reading (FD-27 is about the person, not the barn). A horse the caller owns is never one of them."""
    user_id = (user or {}).get("id")
    if not user_id:
        return []
    rows = await db.horses.find(
        {REMOVED_FIELD: user_id},
        {"_id": 0, "id": 1, **{field: 1 for field in (*OWNER_FIELDS, *OWNER_LIST_FIELDS)}},
    ).to_list(1000)
    return [row["id"] for row in rows if row.get("id") and not is_owner_of(user, row)]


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
