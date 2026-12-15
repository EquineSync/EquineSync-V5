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
own is the lead's question on #1906. With the switch off, nothing here reads anything.

In the Lessons screen's completion command (a completion or its undo), a refusal or a store that cannot answer comes
before the write or inside its aborted transaction, so nothing is written: the command is "not applied"
(``core.lesson_coverage_safety.reject``), as #1906's module commands are, rather than held."""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, Optional, Set

from fastapi import HTTPException

from core import delegation
from core.permissions import CAPABILITIES, has_capability, user_role

logger = logging.getLogger(__name__)

CAPABILITY = "training:write"
# A lesson names its horse, a substitute and the horse actually ridden (operations.LESSON_HORSE_FIELDS); a training
# session names its horse and a substitute.
HORSE_FIELDS = ("horse_id", "substitute_horse_id", "actual_horse_id")
OUT_OF_REACH = ("The training authority delegated to you doesn't reach this horse, so its sessions can't be imported "
                "here.")


def horse_ids(*rows: Optional[Dict[str, Any]], also: Iterable[Any] = ()) -> Set[str]:
    """Every horse the rows name in ``HORSE_FIELDS``, and the ids in ``also`` (a horse a change would add). A list stored
    there names the ids in it, as the lessons list's fence reads it (``routes.operations.lesson_horse_fence``: ``$nin``
    matches a list's elements, though not those of a list inside it, and nor does this). Any other value that is not
    an id (an object) names no horse anyone can check, as that fence hides no lesson for it either; the route's own
    checks answer for it. Training sessions have no such fence (``GET /training`` reads none), so for a session this
    follows the lessons' reading."""
    named = []
    for value in (row.get(field) for row in rows if isinstance(row, dict) for field in HORSE_FIELDS):
        named += value if isinstance(value, list) else [value]
    return {i for i in [*named, *also] if isinstance(i, str) and i}


def asked(user: Dict[str, Any]) -> bool:
    """Whether this check applies: the switch is on and ``user`` doesn't hold training:write by their own role. It
    reads nothing."""
    return delegation.reach_enforced() and user_role(user) not in CAPABILITIES[CAPABILITY]


async def require(db, user: Dict[str, Any], *rows: Optional[Dict[str, Any]], also: Iterable[Any] = (),
                  completion: Optional[str] = None) -> None:
    """Refuse ``user`` unless they hold training:write for every horse ``rows`` name, and those in ``also``. A route
    asks it once it has found the lesson or session in its own scope, so not finding it stays a 404, and before
    anything is written. ``completion``: the lesson a completion or its undo asks for (see ``_not_applied``)."""
    if not asked(user):
        return
    try:
        await delegation.require_for_horse_ids(db, user, CAPABILITY, horse_ids(*rows, also=also))
    except HTTPException as error:
        if completion is not None:
            _not_applied(user, completion, error)
        raise


def _not_applied(user: Dict[str, Any], lesson_id: str, error: HTTPException) -> None:
    """In the Lessons screen's completion command, ``error`` (a refusal, or a store that cannot answer) came before the
    write or inside its aborted transaction: the command is "not applied", with the refusal's words. Anywhere else,
    a direct call included, it is left to be raised as it is."""
    from core.finance_editor_commands import CURRENT_COMMAND
    command = CURRENT_COMMAND.get() or {}
    if command.get("adapter") == "lesson_completion" and command.get("action") in {"complete", "reopen"}:
        from core import lesson_coverage_safety
        lesson_coverage_safety.reject(user, lesson_id, "lesson_reach_refused",
                                      error.detail if isinstance(error.detail, str) else None)


async def require_again(db, user: Dict[str, Any], checked: Optional[Dict[str, Any]],
                        current: Optional[Dict[str, Any]], completion: Optional[str] = None) -> None:
    """In a write that reads its lesson again after ``require`` asked about ``checked``: ask about ``current`` too when
    the horses it names changed in between (another writer recorded one), so nothing is written for a horse nobody
    asked about. The same lesson naming the same horses asks nothing more, and nothing is read or compared for someone
    this check doesn't ask."""
    if not asked(user):
        return
    if horse_ids(current) != horse_ids(checked):
        await require(db, user, current, completion=completion)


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
    # Call time, as in core.delegation: importing horse_ledger_grants loads core.db, and recovery_finance imports this
    # module in harnesses that run without a database.
    from core.horse_ledger_grants import FENCE_FIELDS, fences_nobody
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
