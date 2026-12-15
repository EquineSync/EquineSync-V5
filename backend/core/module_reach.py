"""#1780, the delegator's reach for a feature module's record (the acting lead's decision of 7 Dec on #1780): delegated
authority reaches no further than the delegator's own, checked per horse when it is used.

With ``IDENTITY_FEATURES=delegated_reach``, creating, changing or archiving a record needs the module's write capability
for every horse each version of the record may be about, each judged on its own
(``core.delegation.require_for_horse_ids``). The actor holds it for a horse by their own role, or by a live delegation
whose delegator holds it for that horse now (``core.delegation.holds_for_horse``). So a delegate writes no record that
is about, as read below, a horse their delegator was removed from, and a delegator demoted to a role without the
capability passes on nothing. (An archive reads the record as it stands: a stamped row by its stamp, not its name. A
change reads its names too, as below, so a status-only change of a stamped row whose name reads as a fenced horse is
refused where its archive is not: conservative, never wider than the delegator.)

Names are read against this barn's horses only. An id is that horse wherever it is now, as in every family
(``require_for_horse_ids`` reads horses by id in any barn), so a row stamped with a horse that has since moved is still
that horse's. These modules have no fence, so the delegator writes their records by role whatever horse they name, and
a name left here by a horse now in another barn is not read as that horse: it answers to no horse here, so it reads as
below. The delegate may be refused it where the delegator is not, never the reverse. The health modules differ, as their
fence closes such a name to a delegator removed from that horse in any barn, and their reach reads it so.

The six health modules keep their own reading (``core.health_module_fence.require_reach``), which mirrors their fence.
This module adds the six that are written under ``operations:write`` or ``training:write`` and name a horse: stall map,
waitlist and pasture schedule; training plans, competitions and ride GPS. They have no fence, so their horses are read
from what the record says:
- a server-written top-level ``horse_id`` (a stall row's stamp) or ``horse_ids`` (a pasture block's) decides;
- otherwise every horse in the barn, archived ones included, whose name or barn name is one of the record's names (a
  pasture block lists several, split as turnout plans split them);
- a name that answers to no horse here could be any horse here (``Comet.`` for Comet), so every horse here someone
  was removed from (the health modules read such a name, and a blank one, instead as every horse, in any barn, that
  someone who delegates health writes here was removed from, other than one that person owns); except on the waitlist,
  whose names may be horses not yet in the barn, where it names no horse;
- a name that isn't text is read for the text names it holds (a list), or else as any horse here someone was removed
  from;
- for a change, the new version's names read the same way too, whatever ids the row stored, as the change may store
  its horses again from them (turnout plans re-resolve a pasture block; a renamed stall row is stamped again);
- any horse a client named by id (a training plan's verified ``horse_id`` among them);
- and, for a horse merged into another, that horse too (a merge is followed among this barn's horses).

A record that names no horse at all still needs the capability from a source that holds it now. Someone who writes by
their own role is not asked: these modules have no fence of their own. A refusal is ``core.permissions.require``'s own
403, raised as ``ReachRefused`` so a setup command that already claimed its receipt may release it. A store that cannot
answer refuses with 503 (``ReachUnchecked``). Both are raised by a read before any write. With the switch off it reads
nothing and changes nothing."""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Set

from fastapi import HTTPException

from core import delegation
from core import health_module_fence as health_fence
from core.health_module_fence import _ids, _normal, client_horse_ids
from core.horse_ledger_grants import FENCE_FIELDS, fences_nobody
from core.permissions import CAPABILITIES, user_role

logger = logging.getLogger(__name__)

# The feature modules written under a delegable capability whose records name a horse, by the field that names it.
NAME_FIELDS: Dict[str, str] = {
    "stall-map": "horse_name",
    "waitlist": "horse_name",
    "pasture-schedule": "horse_names",
    "training-plans": "horse_name",
    "competitions": "horse_name",
    "ride-gps": "horse_name",
}
# Where a name may be a horse that isn't in the barn yet, so one that answers to no horse here names no horse.
PROSPECTIVE = frozenset({"waitlist"})


class ReachRefused(HTTPException):
    """The reach check's 403, ``core.permissions.require``'s refusal word for word. It is raised by a read before any
    write, so a setup command that claimed its receipt releases it (``refused_before_write``)."""

    def __init__(self, detail: Any) -> None:
        super().__init__(403, detail)


async def _barn_horses(db, barn_id: str):
    """Every horse in the barn, archived and merged ones included, with its names and what fences it."""
    return await db.horses.find({"barn_id": barn_id}, {"_id": 0, "id": 1, "name": 1, "barn_name": 1,
                                                       "merged_into_horse_id": 1, **FENCE_FIELDS}).to_list(None)


def _names(module_key: str, value: Any) -> Optional[List[str]]:
    """The names a record gives its horses, or ``None`` when it holds something that is not a name at all."""
    if value is None:
        return []
    from routes.backlog import _split_horse_names  # call time: routes.backlog imports this module
    out: List[str] = []
    for item in value if isinstance(value, (list, tuple)) else [value]:
        if item is None:
            continue
        if not isinstance(item, str):
            return None
        out += _split_horse_names(item) if NAME_FIELDS[module_key] == "horse_names" else [item]
    return out


async def require_reach(db, user: Dict[str, Any], mod: Dict[str, Any], barn_id: str, record: Dict[str, Any], *,
                        before: Optional[Dict[str, Any]] = None) -> None:
    """Refuse ``user`` writing ``record`` (as it will be, and for a change ``before``, as it stands) in module ``mod``
    unless they hold its write capability for every horse it may be about. See the module's docstring."""
    if mod.get("collection") in health_fence.COLLECTIONS:
        await health_fence.require_reach(db, user, mod["collection"], barn_id, record, before=before)
        return
    key = mod.get("key")
    if key not in NAME_FIELDS or not delegation.reach_enforced():
        return
    capability = mod["write_permission"]
    if user_role(user) in CAPABILITIES[capability]:
        return
    try:
        horses = await _barn_horses(db, barn_id)
    except Exception:
        logger.exception("the horses a feature record may be about could not be read")
        raise delegation.ReachUnchecked(delegation.AUTHORITY_UNCHECKED) from None
    by_name: Dict[str, Set[str]] = {}
    merged: Dict[str, str] = {}
    anyone_removed: Set[str] = set()
    for horse in horses:
        horse_id = horse.get("id")
        if not isinstance(horse_id, str) or not horse_id:
            continue
        for name in (horse.get("name"), horse.get("barn_name")):
            if _normal(name):
                by_name.setdefault(_normal(name), set()).add(horse_id)
        into = horse.get("merged_into_horse_id")
        if isinstance(into, str) and into:
            merged[horse_id] = into
        if not fences_nobody(horse):
            anyone_removed.add(horse_id)
    field = NAME_FIELDS[key]

    def named(row: Dict[str, Any]) -> Any:
        return (row.get("data") or {}).get(field)

    def about(row: Dict[str, Any], *, by_its_name: bool) -> Set[str]:
        ids = set() if by_its_name else _ids(row.get("horse_id")) | _ids(row.get("horse_ids"))
        if not ids:
            names = _names(key, named(row))
            if names is None:
                ids = set(anyone_removed)
            else:
                for name in names:
                    horses = by_name.get(_normal(name))
                    if horses:
                        ids |= horses
                    elif _normal(name) and key not in PROSPECTIVE:
                        ids |= anyone_removed   # no horse's name here: it could be any of them
        return ids | client_horse_ids(row.get("data"))

    horse_ids = about(record, by_its_name=False)
    if before is not None:
        horse_ids |= about(before, by_its_name=False) | about(record, by_its_name=True)
    following = set(horse_ids)
    while following:   # a horse merged into another: that one too, as a stored id is followed through a merge
        following = {merged[horse_id] for horse_id in following if horse_id in merged} - horse_ids
        horse_ids |= following
    try:
        await delegation.require_for_horse_ids(db, user, capability, horse_ids)
    except delegation.ReachUnchecked:
        raise
    except HTTPException as refusal:
        if refusal.status_code != 403:
            raise
        raise ReachRefused(refusal.detail) from None
