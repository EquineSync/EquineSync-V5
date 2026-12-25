"""G-071: a vet or farrier visit for several horses, read by someone who may not read every one of them.

Completing a vet or farrier task on several horses writes one record (``task_engine._build_vet_record`` and
``_build_farrier_record``): ``horse_id`` is the first horse, ``horse_ids`` every horse, and the title, the note, the
cost and the document are the whole visit's, typed once. The shared-horses rule (approved 24 Dec 2026, parts B and
D) keeps each horse's vet records, bills and money to its own side: such a visit is "only on the same chore list". So
a reader who may not read every horse on the record (the owner side, a provider, a ledger share) gets, by the Care and
Safety lead's ruling of 24 Dec 2026:

- the date, the type, the vet or farrier, the follow-up date, and the shoes a farrier recorded;
- no title, document or cost: the title reads "Vet visit" or "Farrier visit" (still text, as older screens expect),
  and the cost and the document link are null;
- in place of a note, part D's sentence, with ``notes_state`` "shared_task" (``care_note_release.SHARED_TASK``);
- the record's horse ids cut to their own horses, and the record listed under each of them, not just the first.

Barn staff read the record as before. Nothing here is switched: it only takes text away, and lists a record where its
own reader's horse is on it. A record is never split at write time: the hold at read time covers every record written,
and a horse that moves or is sold takes a copy cut for it alone (core/horse_moves.carry_health_history), since the copy
names that horse only.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set

from core.care_note_release import SHARED_TASK

SHARED_NOTE = "The barn recorded a note on a task shared with other horses. Ask the barn about it."
VET, FARRIER = "vet_records", "farrier_history"
TITLES = {VET: "Vet visit", FARRIER: "Farrier visit"}
# Where a note is typed: a farrier visit's is trim_notes (task_engine._build_farrier_record); notes is held too.
NOTE_FIELDS = {VET: ("notes",), FARRIER: ("trim_notes", "notes")}
# What another family's side typed once for every horse on the visit, or what it cost: held (null) where present.
HELD = ("cost", "document_url", "horse_name")


def named_horses(row: Dict[str, Any]) -> List[Any]:
    """The horses a record is on: ``horse_ids`` when it lists any, else its one ``horse_id``."""
    many = row.get("horse_ids")
    if isinstance(many, (list, tuple)) and many:
        return list(many)
    if many not in (None, [], ()):   # stored but not a list (shared_for reads it as another horse's)
        return [many]
    one = row.get("horse_id")
    return [one] if one is not None else []


def shared_for(row: Dict[str, Any], may: Set[str]) -> bool:
    """The record names a horse outside ``may``. Anything that is not a horse id counts as another family's horse: the
    safe side, as core/task_event_scope.in_part reads a task's horses, and so does a horse list that is not a list."""
    many = row.get("horse_ids")
    if many not in (None, [], ()) and not isinstance(many, (list, tuple)):
        return True
    return any(not (isinstance(h, str) and h) or h not in may for h in named_horses(row))


def _version(entry: Any, held: Iterable[str]) -> Any:
    """An earlier version as a reader of the cut record may see it: no held field before or after, and no reason (it
    was typed about the whole visit)."""
    if not isinstance(entry, dict):
        return entry
    out = {k: v for k, v in entry.items() if k != "reason"}
    for side in ("before", "after"):
        if isinstance(out.get(side), dict):
            out[side] = {k: v for k, v in out[side].items() if k not in held}
    return out


def for_reader(row: Dict[str, Any], may: Set[str], collection: str, *, prefer: Optional[str] = None) -> Dict[str, Any]:
    """The record as this reader may read it. Every key stays; only what was typed or paid for the whole visit is
    replaced. A record whose every horse is the reader's comes back as it is. Its ``horse_id`` is ``prefer`` (the horse
    being read) where that is one of the reader's horses on it; otherwise it stays where it is one of them."""
    if not isinstance(row, dict) or not shared_for(row, may):
        return row
    out = dict(row)
    mine = [h for h in named_horses(row) if isinstance(h, str) and h in may]
    if "horse_ids" in out:
        out["horse_ids"] = mine
    if "horse_id" in out:
        out["horse_id"] = (prefer if prefer in mine else row["horse_id"] if row["horse_id"] in mine
                           else (mine[0] if mine else None))
    notes = NOTE_FIELDS[collection]
    held = {"title", *notes, *HELD}
    if "title" in out or collection == VET:
        out["title"] = TITLES[collection]
    for key in HELD:
        if key in out:
            out[key] = None
    for note in notes:
        if isinstance(out.get(note), str) and out[note].strip():
            out[note] = SHARED_NOTE
            out["notes_state"] = SHARED_TASK
    if isinstance(out.get("corrections"), list):
        out["corrections"] = [_version(e, held) for e in out["corrections"]]
    return out


def for_readers(rows: Iterable[Dict[str, Any]], may: Set[str], collection: str, *,
                prefer: Optional[str] = None) -> List[Dict[str, Any]]:
    return [for_reader(row, may, collection, prefer=prefer) for row in rows]


def _positive(condition: Any) -> bool:
    """A horse condition naming horses to include. A ``$nin`` or ``$ne`` one is left alone: on ``horse_ids`` it would
    match every record that lists none, which is how a fence is read."""
    if isinstance(condition, str):
        return True
    return isinstance(condition, dict) and set(condition) == {"$in"} and isinstance(condition["$in"], (list, tuple))


def listing_every_horse(query: Any) -> Any:
    """The query with each ``horse_id`` condition that names horses also matching a record's ``horse_ids``, so a visit
    for several horses lists under each of them. A new dict: the caller's query is not changed."""
    if not isinstance(query, dict):
        return query
    out: Dict[str, Any] = {}
    wider: List[Dict[str, Any]] = []
    for key, value in query.items():
        if key in ("$or", "$and") and isinstance(value, list):
            out[key] = [listing_every_horse(part) for part in value]
        elif key == "horse_id" and _positive(value):
            wider.append({"$or": [{"horse_id": value}, {"horse_ids": value}]})
        else:
            out[key] = value
    if wider:
        if "$or" in out:
            out["$and"] = [*out.get("$and", []), *wider]
        else:
            out["$or"] = wider[0]["$or"]
    return out


async def own_horses(db, user: Dict[str, Any], barn_id: Optional[str] = None) -> Set[str]:
    """The reader's own horses, as core/horse_scope.care_read_filter reads them for anyone who is not barn staff."""
    from core import barn_scope
    from core.tenancy import resolve_barn_id
    return set(await barn_scope.own_horse_ids(db, user, barn_id or resolve_barn_id(user)))


# The other barns read for one answer's rows; a horse at a barn past these stays another family's (held).
OTHER_BARNS = 20


async def own_horses_on(db, user: Dict[str, Any], rows: Iterable[Dict[str, Any]],
                        barn_id: Optional[str] = None) -> Set[str]:
    """The reader's own horses among those these rows name. ``own_horses`` reads one barn, so a horse of theirs that
    has moved to another barn is read there, by the same rule: an owner of every horse on a visit reads it whole."""
    from core import barn_scope
    from core.tenancy import resolve_barn_id
    here = barn_id or resolve_barn_id(user)
    mine = await own_horses(db, user, here)
    others = sorted({h for row in rows if isinstance(row, dict) for h in named_horses(row)
                     if isinstance(h, str) and h and h not in mine})
    if not others:
        return mine
    found = await db.horses.find({"id": {"$in": others}}, {"_id": 0, "barn_id": 1}).to_list(len(others))
    barns = sorted({h.get("barn_id") for h in found if isinstance(h.get("barn_id"), str) and h.get("barn_id") != here})
    for barn in barns[:OTHER_BARNS]:
        mine |= set(await barn_scope.own_horse_ids(db, user, barn))
    return mine


def granted_at(grants: Iterable[Dict[str, Any]], barn_id: Optional[str]) -> Set[str]:
    """The horses a provider's grants cover at this barn, as core/provider_access.grant_care_filter reads them: a
    grant for a barn covers its horse there only, and one that names no barn covers its horse anywhere."""
    return {g["horse_id"] for g in grants if isinstance(g.get("horse_id"), str) and g["horse_id"]
            and (not g.get("barn_id") or g.get("barn_id") == barn_id)}


def for_providers(rows: Iterable[Dict[str, Any]], grants: Iterable[Dict[str, Any]],
                  collection: str, *, prefer: Optional[str] = None) -> List[Dict[str, Any]]:
    """Each record as a provider reads it, against the horses their grants cover at that record's barn."""
    grants = list(grants)
    return [for_reader(row, granted_at(grants, row.get("barn_id") if isinstance(row, dict) else None), collection,
                       prefer=prefer) for row in rows]
