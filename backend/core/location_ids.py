"""Which horse a location-board row is about, by id (FF-18-R003, the id part).

Always on: the stall-row id, the owners' rule and the staff mark below. Behind
``FACILITY_FEATURES=location_ids``: staff also see two horses of the same name
apart on the board, rows carry their horse ids in the board payload, and the
R006 fence (facility_locations) compares stored ids.

Stall-map and pasture rows record the horse as a typed name. Two horses of a
barn can share a name, and the board then had no way to tell them apart: an
owner reading the board saw the other horse's stall as well as their own, and
staff saw the two horses collapse into one location.

* **A row's horse.** A stall row carries the id of the horse it names
  (``horse_id``, server-derived when the row is saved, never taken from the
  request unless it names that same horse). A pasture row carries one id per
  name when ``turnout_plans`` resolved them (``horse_ids``). A row without a
  stored id (saved before this) is matched at read time. Either way a
  name resolves only when exactly one current horse of the barn has it, as name
  or barn name; a shared or unknown name is never guessed.
* **Merges.** Stall rows stay on a merged duplicate (horse_merge_registry
  STAYS), so a stored id that names a merged horse is read as the horse it was
  merged into.
* **Owners** see a row only when its horse is one of theirs, by id. A row that
  resolves to no one horse (a shared or unknown name, no stored id) is shown to
  no owner: until staff retype it with a name only one horse has, its owner
  doesn't see it either.
* **Staff** see every row, and a row whose name more than one horse goes by is
  marked so the screen can say it is not matched and owners don't see it.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

FEATURE = "location_ids"


def enabled() -> bool:
    from core import facility_features
    return facility_features.enabled(FEATURE)


def key(name: Any) -> str:
    return " ".join(str(name or "").split()).lower()


class Index:
    """The barn's current horses by name key, and where merged horses went."""

    def __init__(self, horses: Iterable[Dict[str, Any]], merged: Dict[str, str]):
        self.by_name: Dict[str, Set[str]] = {}
        self.ids: Set[str] = set()
        for h in horses:
            self.ids.add(h["id"])
            for value in (h.get("name"), h.get("barn_name")):
                if key(value):
                    self.by_name.setdefault(key(value), set()).add(h["id"])
        self.merged = merged

    def recorded_ids(self, current_ids):
        """Stored identities whose current horse belongs to this audience."""
        return set(current_ids) | {hid for hid in self.merged if self.current(hid) in current_ids}

    def shared(self, name: Any) -> bool:
        return len(self.by_name.get(key(name), ())) > 1

    def by_typed_name(self, name: Any) -> Optional[str]:
        ids = self.by_name.get(key(name)) or set()
        return next(iter(ids)) if len(ids) == 1 else None

    def current(self, horse_id: Any) -> Optional[str]:
        """A stored id, followed through a merge; None when it names no current horse."""
        seen: Set[str] = set()
        hid = str(horse_id) if horse_id else None
        while hid and hid in self.merged and hid not in seen:
            seen.add(hid)
            hid = self.merged[hid]
        return hid if hid in self.ids else None

    def confirmed(self, horse_id: Any, name: Any) -> Optional[str]:
        """An id that came with a request is used only when its horse goes by the row's name; otherwise the name decides."""
        hid = self.current(horse_id)
        if hid and hid in (self.by_name.get(key(name)) or set()):
            return hid
        return self.by_typed_name(name)

    def stored(self, horse_id: Any, name: Any) -> Optional[str]:
        """An id the server stored when the row was saved (set again when a record edit renames the row or names
        the horse by id) is the row's horse, followed through a merge; it outranks the name, so a row keeps its
        horse when the barn later gets a second horse of that name. A row without one is matched by its name."""
        return self.current(horse_id) if horse_id else self.by_typed_name(name)


async def index(db, barn_id: str, *, unbounded: bool = False, session=None) -> Index:
    rows = await db.horses.find({"barn_id": barn_id}, {"_id": 0, "id": 1, "name": 1, "barn_name": 1, "archived_at": 1,
                                                       "lifecycle_state": 1, "merged_into_horse_id": 1},
                                 **({"session": session} if session is not None else {})).to_list(None if unbounded else 5000)
    merged = {r["id"]: r["merged_into_horse_id"] for r in rows
              if r.get("lifecycle_state") == "merged" and r.get("merged_into_horse_id")}
    current = [r for r in rows if not r.get("archived_at") and r.get("lifecycle_state") != "merged"]
    return Index(current, merged)


def stall_horse(record: Dict[str, Any], idx: Index) -> Optional[str]:
    data = record.get("data") or {}
    if record.get("horse_id"):
        return idx.stored(record["horse_id"], data.get("horse_name"))
    return idx.confirmed(data.get("horse_id"), data.get("horse_name"))


def pasture_horses(record: Dict[str, Any], names: List[str], idx: Index) -> List[Optional[str]]:
    """One id (or None) per listed name. turnout_plans stores one id per name, in order, or None when any name
    did not resolve; stored ids are used only when they line up one per name."""
    stored = record.get("horse_ids")
    stored = stored if isinstance(stored, list) and len(stored) == len(names) else [None] * len(names)
    return [idx.stored(hid, name) for hid, name in zip(stored, names)]


async def stamp_stall(db, barn_id: str, data: Dict[str, Any]) -> Optional[str]:
    """The id a stall row saved now should carry: the horse it names, if exactly one (or the request's id, when
    that horse goes by the name)."""
    return (await index(db, barn_id)).confirmed(data.get("horse_id"), data.get("horse_name"))
