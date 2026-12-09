"""#1780 (the acting lead's decision of 7 Dec 2026), the fourth family's second slice: lessons and training sessions.

Delegated authority reaches no further than the delegator's own. With ``IDENTITY_FEATURES=delegated_reach``, someone
who holds ``training:write`` only by delegation needs it now for every horse a lesson or training session names (its
horse, its substitute horse and the horse actually ridden: ``HORSE_FIELDS``), before and after the change, each judged
on its own (``core.delegation.require_for_horse_ids``). So a delegate books, changes and records nothing on a horse
their delegator was removed from, or they were, and a delegator demoted to a role without ``training:write`` passes on
nothing, for a lesson that names no horse too. A refusal is ``core.permissions.require``'s own (403, "Insufficient
permissions", with its denial audit); a store that cannot answer refuses with 503 (``delegation.ReachUnchecked``).

Someone who holds ``training:write`` by their own role is not asked here: their trainer, assignment and cover rules,
and the read fence that hides a horse from a removed custodian, are as before. Whether they get a write fence of their
own is the lead's question on #1906. With the switch off, nothing here reads anything."""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, Optional, Set

from core import delegation
from core.horse_ledger_grants import FENCE_FIELDS, fences_nobody
from core.permissions import CAPABILITIES, has_capability, user_role

logger = logging.getLogger(__name__)

CAPABILITY = "training:write"
# A lesson names its horse, a substitute and the horse actually ridden (operations.LESSON_HORSE_FIELDS); a training
# session names its horse and a substitute.
HORSE_FIELDS = ("horse_id", "substitute_horse_id", "actual_horse_id")
OUT_OF_REACH = ("The training authority delegated to you doesn't reach this horse, so its sessions can't be imported "
                "here.")


def horse_ids(*rows: Optional[Dict[str, Any]], also: Iterable[Any] = ()) -> Set[str]:
    """Every horse the rows name in ``HORSE_FIELDS``, and the ids in ``also`` (a horse a change would add)."""
    named = {row.get(field) for row in rows if isinstance(row, dict) for field in HORSE_FIELDS}
    return {i for i in (named | set(also)) if isinstance(i, str) and i}


def asked(user: Dict[str, Any]) -> bool:
    """Whether this check applies: the switch is on and ``user`` doesn't hold training:write by their own role. It
    reads nothing."""
    return delegation.reach_enforced() and user_role(user) not in CAPABILITIES[CAPABILITY]


async def require(db, user: Dict[str, Any], *rows: Optional[Dict[str, Any]], also: Iterable[Any] = ()) -> None:
    """Refuse ``user`` unless they hold training:write for every horse ``rows`` name, and those in ``also``. A route
    asks it once it has found the lesson or session in its own scope, so not finding it stays a 404, and before
    anything is written."""
    if not asked(user):
        return
    await delegation.require_for_horse_ids(db, user, CAPABILITY, horse_ids(*rows, also=also))


async def require_again(db, user: Dict[str, Any], checked: Optional[Dict[str, Any]],
                        current: Optional[Dict[str, Any]]) -> None:
    """In a write that reads its lesson again after ``require`` asked about ``checked``: ask about ``current`` too when
    the horses it names changed in between (another writer recorded one), so nothing is written for a horse nobody
    asked about. The same lesson naming the same horses asks nothing more."""
    if horse_ids(current) != horse_ids(checked):
        await require(db, user, current)


async def out_of_reach(db, user: Dict[str, Any], ids: Iterable[Any]) -> Set[str]:
    """For an import: the horses among ``ids`` that ``user`` doesn't hold training:write for, each judged on its own
    (the horses nobody was removed from share one answer, as in ``require_for_horse_ids``). Empty, without reading
    anything, with the switch off, for a role holder, and for someone who doesn't hold training:write at all (the
    import's own permission check refuses them). A store that cannot answer refuses the import with 503."""
    if not asked(user) or not has_capability(user, CAPABILITY):
        return set()
    wanted = sorted({i for i in ids if isinstance(i, str) and i})
    if not wanted:
        return set()
    try:
        rows = await db.horses.find({"id": {"$in": wanted}}, {"_id": 0, "id": 1, **FENCE_FIELDS}).to_list(None)
        on_file = {row["id"]: row for row in rows if isinstance(row, dict) and row.get("id")}
        shared: Optional[bool] = None   # the answer for every horse nobody was removed from
        refused: Set[str] = set()
        for horse_id in wanted:
            horse = on_file.get(horse_id) or {"id": horse_id}
            if fences_nobody(horse):
                if shared is None:
                    shared = await delegation.holds_for_horse(db, user, CAPABILITY, horse)
                held = shared
            else:
                held = await delegation.holds_for_horse(db, user, CAPABILITY, horse)
            if not held:
                refused.add(horse_id)
    except Exception:
        logger.exception("delegated reach check failed for an import")
        raise delegation.ReachUnchecked(delegation.REACH_UNCHECKED if len(wanted) == 1
                                        else delegation.REACH_UNCHECKED_HORSES) from None
    return refused
