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
from typing import Any, Dict, Optional, Set, Tuple

from fastapi import HTTPException

from core import delegation
from core.horse_scope import HORSE_NOT_FOUND, fenced_horse_ids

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
        names = await db[collection].distinct("data.horse_name", query)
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


async def require_reach(db, user: Dict[str, Any], collection: str, barn_id: str, *rows: Dict[str, Any]) -> None:
    """#1780, with ``IDENTITY_FEATURES=delegated_reach``: writing one of these records needs ``health:write`` for every
    horse each version of it (``rows``: the record as it stands, and as it will be) may be about. The horses are read as
    the urgent hold reads them (``horses_named_by``), wider than the fence's reading, so it fails toward refusing; each is
    judged on its own (``core.delegation.require_for_horse_ids``), and a record naming no known horse still needs it from
    a source that holds it now. A store that cannot say which horses those are refuses with 503. With the switch off it
    reads nothing and changes nothing."""
    if collection not in COLLECTIONS or not delegation.reach_enforced():
        return
    horse_ids: Set[str] = set()
    try:
        for row in rows:
            horse_ids |= await horses_named_by(db, barn_id, row)
    except Exception:
        logger.exception("the horses a health record names could not be read")
        raise HTTPException(503, delegation.AUTHORITY_UNCHECKED) from None
    await delegation.require_for_horse_ids(db, user, "health:write", horse_ids)
