"""FD-27 for the health feature modules: someone a horse's owner removed reads and writes its records as if they weren't there.

These records name a horse in free text (``data.horse_name``), so the fence judges the name. A name is open to a fenced
person only when it matches at least one horse in the barn and none of those horses is fenced for them. So a name shared
with a fenced horse, a name matching nothing and a missing name all stay closed to them, while two unfenced horses sharing
a name stay open. A top-level ``horse_id`` is server-written and decides its row outright, unless ``horse_ids`` names a
fenced horse too (a visit to several horses). ``data.horse_id`` is whatever a client sent, so it can hide a row but never
open one. Someone with no fence gets ``None`` here and an untouched query.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import HTTPException

from core import delegation
from core.horse_scope import HORSE_NOT_FOUND, fenced_horse_ids
from core.permissions import CAPABILITIES, user_role
from core.retained_archive import not_archived

logger = logging.getLogger(__name__)

COLLECTIONS = frozenset({
    "health_reminders",
    "health_documents",
    "farrier_history",
    "medication_administration_logs",
    "injury_lameness_cases",
    "weight_condition_entries",
})


ID_FIELDS: Tuple[str, ...] = ("horse_id", "horse_ids", "data.horse_id", "data.horse_ids")


def _normal(name: Any) -> str:
    """A name as people read it: Unicode compatibility forms folded (NFKC: fullwidth letters, ligatures), invisible
    format characters dropped (Cf: zero-width spaces and joiners, direction marks), spacing collapsed, case ignored.
    So a look-alike name is the same name, for the fence and for the urgent hold on a dose (the lead, 15 Nov 2026)."""
    import unicodedata
    text = unicodedata.normalize("NFKC", str(name or ""))
    return " ".join("".join(ch for ch in text if unicodedata.category(ch) != "Cf").split()).lower()


def _ids(value: Any) -> Set[str]:
    values = value if isinstance(value, (list, tuple, set)) else [value]
    return {item for item in values if isinstance(item, str) and item}


def _named_ids(row: Dict[str, Any]) -> Set[str]:
    data = row.get("data") or {}
    return (_ids(row.get("horse_id")) | _ids(row.get("horse_ids"))
            | _ids(data.get("horse_id")) | _ids(data.get("horse_ids")))


class Fence:
    """The horses one person is fenced from, and which horses each name in the barn could be."""

    def __init__(self, fenced: Set[str], by_name: Dict[str, Set[str]]):
        self.fenced = fenced
        self.by_name = by_name

    def name_open(self, name: Any) -> bool:
        horses = self.by_name.get(_normal(name))
        return bool(horses) and not horses & self.fenced

    def hides(self, row: Dict[str, Any]) -> bool:
        if _named_ids(row) & self.fenced:
            return True
        horse_id = row.get("horse_id")
        return not (isinstance(horse_id, str) and horse_id) and not self.name_open((row.get("data") or {}).get("horse_name"))

    def hides_audit(self, event: Dict[str, Any]) -> bool:
        if event.get("collection") not in COLLECTIONS:
            return False
        versions = [row for row in (event.get("before"), event.get("after")) if row]
        return not versions or any(self.hides(row) for row in versions)

    def check_change(self, previous: Dict[str, Any], data: Dict[str, Any]) -> None:
        """A record the person can reach can't be moved onto a horse they can't. The same refusal as a new record."""
        name = data.get("horse_name")
        renamed = _normal(name) != _normal(previous.get("horse_name"))
        if _named_ids({"data": data}) & self.fenced or (renamed and not self.name_open(name)):
            raise HTTPException(404, HORSE_NOT_FOUND)

    async def scope(self, db, collection: str, query: Dict[str, Any]) -> Dict[str, Any]:
        """``query`` limited to the rows ``hides`` lets through, for a find or a count."""
        if collection not in COLLECTIONS:
            return query
        names = await db[collection].distinct("data.horse_name", not_archived(query))
        fenced = sorted(self.fenced)
        return {"$and": [query, {
            **{field: {"$nin": fenced} for field in ID_FIELDS},
            "$or": [{"horse_id": {"$type": "string", "$ne": ""}},
                    {"data.horse_name": {"$in": [name for name in names if self.name_open(name)],
                                         "$not": {"$type": "array"}}}],
        }]}


async def load(db, user: Optional[Dict[str, Any]], barn_id: str) -> Optional[Fence]:
    fenced = await fenced_horse_ids(db, user, barn_id)
    if not fenced:
        return None
    by_name: Dict[str, Set[str]] = {}
    # Archived horses included: their records keep their names, and a fenced horse stays fenced after it leaves the list.
    horses = await db.horses.find({"barn_id": barn_id}, {"_id": 0, "id": 1, "name": 1, "barn_name": 1}).to_list(None)
    for horse in horses:
        for name in (horse.get("name"), horse.get("barn_name")):
            if _normal(name):
                by_name.setdefault(_normal(name), set()).add(horse["id"])
    return Fence(set(fenced), by_name)


def client_horse_ids(data: Optional[Dict[str, Any]]) -> Set[str]:
    """The horse ids a client sent in a record's data. They only ever add a horse (never decide or release one)."""
    data = data or {}
    return _ids(data.get("horse_id")) | _ids(data.get("horse_ids"))


def same_name(a: Any, b: Any) -> bool:
    """Two horse names read the same, as the fence and the hold read them (``_normal``)."""
    return _normal(a) == _normal(b)


async def horses_named_by(db, barn_id: str, row: Dict[str, Any], *, client_ids: bool = True) -> Set[str]:
    """The horses a record may be about, for holding whoever records it (C65's urgent hold on a dose given; the lead,
    15 Nov 2026). It fails toward holding, so it is wider than the fence's reading:
    - a server-written top-level ``horse_id`` (or ``horse_ids``) decides;
    - otherwise every horse in the barn whose name or barn name is the record's ``horse_name``, normalised as the
      fence normalises it, archived horses included;
    - a client's ``data.horse_id`` (or ``horse_ids``) only adds a horse, never takes one away;
    - a name matching no horse gives none; a caller that must fail closed asks with ``client_ids=False``, so a client
      id naming no horse can't stand in for a match (CodeRabbit on #1509)."""
    data = row.get("data") or {}
    ids = _ids(row.get("horse_id")) | _ids(row.get("horse_ids"))
    name = _normal(data.get("horse_name"))
    if not ids and name:
        async for horse in db.horses.find({"barn_id": barn_id}, {"_id": 0, "id": 1, "name": 1, "barn_name": 1}):
            if name in (_normal(horse.get("name")), _normal(horse.get("barn_name"))) and isinstance(horse.get("id"), str):
                ids.add(horse["id"])
    return ids | client_horse_ids(data) if client_ids else ids


async def for_store(db, user: Optional[Dict[str, Any]], collection: str, barn_id: str) -> Optional[Fence]:
    return await load(db, user, barn_id) if collection in COLLECTIONS else None


async def scoped(db, user: Optional[Dict[str, Any]], collection: str, query: Dict[str, Any], barn_id: str) -> Dict[str, Any]:
    fence = await for_store(db, user, collection, barn_id)
    return await fence.scope(db, collection, query) if fence else query


async def check_new(db, user: Optional[Dict[str, Any]], collection: str, barn_id: str, data: Dict[str, Any]) -> None:
    """The refusal is the same for a fenced horse and a name that matches nothing, so it confirms neither."""
    fence = await for_store(db, user, collection, barn_id)
    if fence and (_named_ids({"data": data}) & fence.fenced or not fence.name_open(data.get("horse_name"))):
        raise HTTPException(404, HORSE_NOT_FOUND)


async def _barn_horses(db, barn_id: str):
    """Every horse in the barn, archived ones included, with its names."""
    return await db.horses.find({"barn_id": barn_id}, {"_id": 0, "id": 1, "name": 1, "barn_name": 1}).to_list(None)


async def _removed_from_by_grantors(db, barn_id: str, capability: str) -> Set[str]:
    """The horses, in this barn or any other, that the fence keeps from someone who delegates ``capability`` here.

    A delegate holds a capability only through such people (``core.delegation.holds_for_horse`` reads only the
    delegations at the actor's barn, and the routes write only in the actor's barn), and each one's own fence keeps from
    them every name that answers to no horse here once they were removed from a horse anywhere: a horse that moved away
    leaves its name behind. So these are the horses such a name could be, for the delegate, read as each one's own fence
    reads them (``fenced_horse_ids``: any barn, never a horse they own). Every active delegation of it here that has not
    yet ended counts, whoever it is to, as the search may reach any of them, and whether or not it has started. The time
    is read from the search's own clock (``core.delegation._now``), and the search reads it later: a delegation ended
    then has ended now, so by the clock this is never narrower than the search it stands for. The store can still
    change between the two reads: a delegation made live after this one (an offer accepted meanwhile), or a removal
    recorded meanwhile, is not seen here, as with any read before a write. A horse that fences none of the delegate's
    own delegators passes the per-horse check anyway."""
    found = await db[delegation.COLLECTION].distinct("from_user_id", {
        "barn_id": barn_id, "status": "active", "capabilities": capability,
        "ends_at": {"$gt": delegation._now().isoformat()}})
    horses: Set[str] = set()
    for grantor in sorted({grantor for grantor in found if isinstance(grantor, str) and grantor}):
        horses.update(await fenced_horse_ids(db, {"id": grantor}))
    return horses


async def require_reach(db, user: Dict[str, Any], collection: str, barn_id: str, record: Dict[str, Any], *,
                        before: Optional[Dict[str, Any]] = None) -> None:
    """#1780, with ``IDENTITY_FEATURES=delegated_reach``: writing one of these records (``record``, as it will be, and
    for a change ``before``, as it stands) needs ``health:write`` for every horse it may be about, each judged on its own
    (``core.delegation.require_for_horse_ids``). So a delegate writes no record their delegator's own fence keeps from
    them. The horses are read as the fence reads them (``Fence.hides``, ``check_change``): a server-written
    ``horse_id`` decides, with any ``horse_ids`` beside it; otherwise every horse here, archived ones included, that
    answers to the name, with any ``horse_ids`` the record holds; a name that answers to no
    horse here (or no name, or one that isn't text) could be any horse, so every horse, here or in another barn, that
    someone who delegates health:write here was removed from (``_removed_from_by_grantors``, read only for such a
    name), as a delegator's own fence closes that name to them for a removal anywhere; for a renamed record, the new
    name read the same way too; and any horse a client named by id.

    Someone who writes by their own role is not asked: their own removal from each of those horses is the fence's to
    judge, and the route asks it first. A store that cannot answer refuses with 503 (``ReachUnchecked``). With the switch
    off it reads nothing and changes nothing."""
    if collection not in COLLECTIONS or not delegation.reach_enforced():
        return
    if user_role(user) in CAPABILITIES["health:write"]:
        return
    try:
        horses = await _barn_horses(db, barn_id)
    except Exception:
        logger.exception("the horses a health record may be about could not be read")
        raise delegation.ReachUnchecked(delegation.AUTHORITY_UNCHECKED) from None
    by_name: Dict[str, Set[str]] = {}
    for horse in horses:
        if not isinstance(horse.get("id"), str):
            continue
        for name in (horse.get("name"), horse.get("barn_name")):
            if _normal(name):
                by_name.setdefault(_normal(name), set()).add(horse["id"])
    any_of: List[Set[str]] = []   # read once, and only for a name that answers to no horse here

    async def any_horse() -> Set[str]:
        if not any_of:
            try:
                any_of.append(await _removed_from_by_grantors(db, barn_id, "health:write"))
            except Exception:
                logger.exception("the horses a health record naming no horse here may be about could not be read")
                raise delegation.ReachUnchecked(delegation.AUTHORITY_UNCHECKED) from None
        return set(any_of[0])

    async def about(row: Dict[str, Any], *, by_its_name: bool) -> Set[str]:
        data = row.get("data") or {}
        ids = set() if by_its_name else _ids(row.get("horse_id")) | _ids(row.get("horse_ids"))
        horse_id = row.get("horse_id")
        if by_its_name or not (isinstance(horse_id, str) and horse_id):   # only a horse_id decides alone (Fence.hides)
            ids |= set(by_name.get(_normal(data.get("horse_name")), ())) or await any_horse()
        return ids | client_horse_ids(data)

    horse_ids = await about(record, by_its_name=False)
    if before is not None:
        horse_ids |= await about(before, by_its_name=False)
        if not same_name((before.get("data") or {}).get("horse_name"), (record.get("data") or {}).get("horse_name")):
            horse_ids |= await about(record, by_its_name=True)
    await delegation.require_for_horse_ids(db, user, "health:write", horse_ids)
