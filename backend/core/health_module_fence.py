"""FD-27 for the health feature modules: someone a horse's owner removed reads and writes its records as if they weren't there.

These records name a horse in free text (``data.horse_name``), so the fence judges the name. A name is open to a fenced
person only when it matches at least one horse in the barn and none of those horses is fenced for them. So a name shared
with a fenced horse, a name matching nothing and a missing name all stay closed to them, while two unfenced horses sharing
a name stay open. A top-level ``horse_id`` is server-written and decides its row outright; ``data.horse_id`` is whatever a
client sent, so it can hide a row but never open one. Someone with no fence gets ``None`` here and an untouched query.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Set

from fastapi import HTTPException

from core.horse_scope import HORSE_NOT_FOUND, fenced_horse_ids

COLLECTIONS = frozenset({
    "health_reminders",
    "health_documents",
    "farrier_history",
    "medication_administration_logs",
    "injury_lameness_cases",
    "weight_condition_entries",
})


def _normal(name: Any) -> str:
    return " ".join(str(name or "").split()).lower()


class Fence:
    """The horses one person is fenced from, and which horses each name in the barn could be."""

    def __init__(self, fenced: Set[str], by_name: Dict[str, Set[str]]):
        self.fenced = fenced
        self.by_name = by_name

    def name_open(self, name: Any) -> bool:
        horses = self.by_name.get(_normal(name))
        return bool(horses) and not horses & self.fenced

    def hides(self, row: Dict[str, Any]) -> bool:
        data = row.get("data") or {}
        horse_id = row.get("horse_id")
        if horse_id in self.fenced or data.get("horse_id") in self.fenced:
            return True
        return not horse_id and not self.name_open(data.get("horse_name"))

    def hides_audit(self, event: Dict[str, Any]) -> bool:
        if event.get("collection") not in COLLECTIONS:
            return False
        versions = [row for row in (event.get("before"), event.get("after")) if row]
        return not versions or any(self.hides(row) for row in versions)

    def check_rename(self, previous: Dict[str, Any], data: Dict[str, Any]) -> None:
        """A record the person can reach can't be moved onto a name they can't. The same refusal as a new record."""
        name = data.get("horse_name")
        if _normal(name) != _normal(previous.get("horse_name")) and not self.name_open(name):
            raise HTTPException(404, HORSE_NOT_FOUND)

    async def scope(self, db, collection: str, query: Dict[str, Any]) -> Dict[str, Any]:
        """``query`` limited to the rows ``hides`` lets through, for a find or a count."""
        if collection not in COLLECTIONS:
            return query
        names = await db[collection].distinct("data.horse_name", query)
        opened = [name for name in names if self.name_open(name)]
        closed = [name for name in names if not self.name_open(name)]
        fenced = sorted(self.fenced)
        return {"$and": [query, {
            "horse_id": {"$nin": fenced},
            "data.horse_id": {"$nin": fenced},
            "$or": [{"horse_id": {"$nin": [None, ""]}}, {"data.horse_name": {"$in": opened, "$nin": closed}}],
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


async def for_store(db, user: Optional[Dict[str, Any]], collection: str, barn_id: str) -> Optional[Fence]:
    return await load(db, user, barn_id) if collection in COLLECTIONS else None


async def scoped(db, user: Optional[Dict[str, Any]], collection: str, query: Dict[str, Any]) -> Dict[str, Any]:
    fence = await for_store(db, user, collection, query["barn_id"])
    return await fence.scope(db, collection, query) if fence else query


async def check_new(db, user: Optional[Dict[str, Any]], collection: str, barn_id: str, data: Dict[str, Any]) -> None:
    """The refusal is the same for a fenced horse and a name that matches nothing, so it confirms neither."""
    fence = await for_store(db, user, collection, barn_id)
    if fence and not fence.name_open(data.get("horse_name")):
        raise HTTPException(404, HORSE_NOT_FOUND)
