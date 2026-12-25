"""A task's title is free text ("Bute for Comet and Willow", "Call Mrs Smith re Comet"), and a task event reaches the
owners of every horse on the task (``notifications._recipients``), so the title said one person's horse, medicine or
contact to another (lead, 15 Nov 2026, after #1508). Unswitched: this only takes text away.

The rule, the care records' own (``core/horse_scope.care_read_filter``, audit finding 12; lead ruling, 15 Nov 2026):

- the reader is put in the event's barn the way a request is (``core.active_barn.apply_active_barn``, which checks the
  membership first); someone who does not belong there reads no horse;
- barn staff (``barn_scope.is_barn_staff``) read every horse but those whose owner removed them
  (``horse_scope.fenced_horse_ids``, the FD-27 fence), exactly as ``care_read_filter`` reads it for staff;
- a provider reads the horses their grants name (``provider_access``), as the care lists do (``routes/care.py``,
  ``_care_scope``);
- anyone else reads only their own horses (``barn_scope.own_horse_ids``: owner, co-owner, guardian, rider, lessee).

A reader who may read every horse on the task gets the task's own words. Anyone else gets the generic ones, from the
category and the horses they may read ("Feed task for Comet"), and the event's horse list cut to those horses. The
horse page's own check is not used: it admits every member of the barn, with a shared view (``routes/horses.py``).

The same reader never gets the event's note or reason either: they were typed once for every horse on the task and can
be about another horse, its owner or its vet. Where the owner side would have read them (the horse timeline and the
medication-given list) it is told that there is a note, never what it says (care_note_release.SHARED_TASK). A turnout
is not held on the timeline: each owner side reads its note and every horse on it, as before (task_engine).
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

# The marker on a bell row whose words were decided here when it was written (a row without one is older).
SCOPED = "title_scope"
NAMES = "__names__"   # memo key: the page's horse names, read once
FULL = "full"
GENERIC = "generic"

# task_engine.CATEGORIES; "custom" and anything unknown read "Task".
CATEGORY_LABELS = {"feed": "Feed", "medication": "Medication", "turnout_out": "Turnout", "turnout_in": "Bring-in",
                   "stall_clean": "Stall cleaning", "farrier": "Farrier", "vet": "Vet", "rehab": "Rehab"}


def applies(event_type: Any) -> bool:
    """Task events carry the task's own title; other events have their own writers and rules."""
    return isinstance(event_type, str) and event_type.startswith("task.")


def event_barn(event: Dict[str, Any]) -> Optional[str]:
    """The barn an event belongs to, as ``notifications._recipients`` reads it (the engine's "default" tenant is none)."""
    tenant = event.get("tenant_id")
    return event.get("barn_id") or (tenant if tenant and tenant != "default" else None)


def _ids(values: Any) -> List[str]:
    out: List[str] = []
    for value in values if isinstance(values, (list, tuple)) else []:
        if isinstance(value, str) and value and value not in out:
            out.append(value)
    return out


async def access(db, user_id: Optional[str], barn_id: Optional[str], horse_ids: Iterable[str],
                 memo: Optional[Dict[Any, Any]] = None) -> Tuple[bool, Set[str]]:
    """(the reader is barn staff there, the horses among ``horse_ids`` they may read). Anything that fails reads
    nothing: the generic words are the safe side. ``memo``: one answer per reader, barn and horses within a call."""
    ids = _ids(list(horse_ids))
    if memo is not None:
        key = (user_id, barn_id, tuple(sorted(ids)))
        if key not in memo:
            memo[key] = await access(db, user_id, barn_id, ids)
        return memo[key]
    if not user_id or not barn_id:
        return False, set()
    try:
        from fastapi import HTTPException
        from core import barn_scope
        from core.active_barn import apply_active_barn
        from core.horse_scope import fenced_horse_ids
        from core.provider_access import grant_horse_filter, is_provider_user, provider_grants
        from core.tenancy import resolve_barn_id
        user = await db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0})
        if not user:
            return False, set()
        reader = dict(user)
        reader["barn_id"] = resolve_barn_id(reader)   # as core.auth does: a legacy user with no barn is in "primary"
        try:
            await apply_active_barn(db, reader, barn_id)   # their home barn, or a membership it checks
        except HTTPException:
            return False, set()
        if str(reader.get("barn_id") or "") != str(barn_id):
            return False, set()
        if is_provider_user(reader):
            if not ids:
                return False, set()
            grants = await provider_grants(db, reader)
            rows = await db.horses.find({"$and": [grant_horse_filter(grants), {"id": {"$in": ids}}]},
                                        {"_id": 0, "id": 1}).to_list(len(ids))
            return False, {r["id"] for r in rows}
        if barn_scope.is_barn_staff(reader):   # care_read_filter's staff rule: every horse but the fenced ones
            if not ids:
                return True, set()
            return True, set(ids) - set(await fenced_horse_ids(db, reader))
        own = set(await barn_scope.own_horse_ids(db, reader, barn_id))
        return False, own & set(ids)
    except Exception:  # noqa: BLE001 - fail closed
        logger.exception("task event scope: access for %s in %s could not be read", user_id, barn_id)
        return False, set()


async def readable(db, user_ids: Iterable[str], barn_id: Optional[str], horse_ids: Iterable[str],
                   memo: Optional[Dict[Any, Any]] = None) -> Tuple[bool, List[str]]:
    """For one reader, or a guardian standing for several young people (any of whom may read): (the task's own words,
    the horses named). The task's own words need every horse on it; a task with no horse, barn staff only."""
    ids = _ids(list(horse_ids))
    full, seen = False, set()
    for uid in _ids(list(user_ids)):
        staff, may = await access(db, uid, barn_id, ids, memo)
        seen |= may
        if (ids and set(ids) <= may) or (not ids and staff):
            full = True
    return full, [h for h in ids if h in seen]


async def _names(db, horse_ids: List[str], memo: Optional[Dict[Any, Any]] = None) -> List[str]:
    """The horses' names, from the page's one read (``memo["names"]``, filled by ``for_reader``) when there is one."""
    if not horse_ids:
        return []
    known = (memo or {}).get(NAMES)
    if known is not None and all(h in known for h in horse_ids):
        by_id = known
    else:
        rows = await db.horses.find({"id": {"$in": horse_ids}}, {"_id": 0, "id": 1, "name": 1}).to_list(len(horse_ids))
        by_id = {r["id"]: r.get("name") for r in rows}
    return [n.strip() for n in (by_id.get(h) for h in horse_ids) if isinstance(n, str) and n.strip()]


def _join(names: List[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


async def generic_title(db, category: Any, horse_ids: List[str], memo: Optional[Dict[Any, Any]] = None) -> str:
    """The words without the task's own: its category and the horses the reader may read ("Feed task for Comet")."""
    label = CATEGORY_LABELS.get(category) if isinstance(category, str) else None
    base = f"{label} task" if label else "Task"
    names = await _names(db, horse_ids, memo)
    return f"{base} for {_join(names)}" if names else base


async def words_for(db, event: Dict[str, Any], user_ids: Iterable[str], memo: Optional[Dict[Any, Any]] = None) -> Dict[str, Any]:
    """What one reader is told of a task event: ``{"full": bool, "title": str or None, "horse_ids": [...]}``. With
    ``full``, the title is None (the task's own) and the horse ids are the event's."""
    horses = _ids(event.get("subject_horse_ids"))
    full, named = await readable(db, user_ids, event_barn(event), horses, memo)
    if full:
        return {"full": True, "title": None, "horse_ids": horses}
    return {"full": False, "title": await generic_title(db, event.get("category"), named, memo), "horse_ids": named}


def without_title(event: Dict[str, Any]) -> Dict[str, Any]:
    """The event as a reader without the task's own words sees it: no title in its snapshot, and none of the task's
    own payload either. ``task_engine.emit_event`` copies the task's whole ``payload`` (any dict an ad hoc task was
    given) into the snapshot, where it can repeat the title or name the other horses (CodeRabbit on #1562). No owner
    screen or digest line reads that nested payload through this view. Two owner-side readers read the task's payload
    themselves: the medication-given list (core.care_dose_list), which for a reader who may not read every horse on
    the task passes on only the dose, unit, route and meal, and the dose-error notice (core.care_dose_outcomes), which
    names the typed medicine only to barn management and to anyone told about every horse on the task."""
    snap = dict(event.get("payload_snapshot") or {})
    snap.pop("title", None)
    snap.pop("payload", None)
    return {**event, "payload_snapshot": snap}


async def may_read(db, user_id: Optional[str], barn_id: Optional[str], items: List[Dict[str, Any]], *,
                   horse_field: str, own: Iterable[str] = ()) -> Set[str]:
    """The horses these items name that this reader may read, from one access read for the whole list. ``own``: the
    horses the caller already found are the reader's (a record owner need not be a member of the barn)."""
    wanted = {h for item in items for h in _ids(item.get(horse_field))}
    known = set(_ids(list(own)))
    if wanted <= known:
        return known
    _staff, may = await access(db, user_id, barn_id, wanted - known)
    return may | known


def in_part(item: Dict[str, Any], may: Set[str], *, horse_field: str) -> bool:
    """The item names a horse outside ``may``, so what was typed once for all of it (its title, a note, a reason) is
    not this reader's: the text can be about the other horse, its owner or its vet. A list holding anything that is
    not a horse id, or a horse field that is not a list, counts as naming another horse: the safe side."""
    named = item.get(horse_field)
    if named is None:
        return False
    if not isinstance(named, (list, tuple)) or any(not (isinstance(h, str) and h) for h in named):
        return True
    return not set(named) <= may


def readable_ids(item: Dict[str, Any], may: Set[str], *, horse_field: str) -> List[str]:
    """The item's horses this reader may read, in its order: the list an owner-side reader is given, so no other
    family's horse is named to them, by id either."""
    return [h for h in _ids(item.get(horse_field)) if h in may]


async def part_people(db, items: List[Dict[str, Any]], held: Set[Any], *, barn_id: str, reader_id: Optional[str],
                      kinds: Iterable[str]) -> List[Dict[str, Any]]:
    """The owner timeline's items, where those in ``held`` (ids of items naming a horse this reader may not read) name
    only barn staff and the reader as who did it and who recorded it (core/history_people). Either can be the other
    horse's family: a member's accepted report, or a save of their own. Anyone else is left off the item, as someone
    the history cannot name is; ``kinds``: the categories the history names people on (none: nobody is named). A held
    item never carries its account id. Every other item is returned as it was."""
    from core import barn_members, barn_scope, history_people
    from core.care_dose_list import _reporters
    kinds = set(kinds)
    records = [i for i in items if i.get("id") in held and i.get("category") in kinds]
    completions = sorted({c for c in ((i.get("payload_snapshot") or {}).get("completion_id") for i in records
                                      if i.get("event_type") in history_people.REPORTED_WORK) if isinstance(c, str) and c})
    reporters = await _reporters(db, barn_id, completions) if records else {}
    ids = {p for i in records for p in history_people.performer_and_recorder(i, reporters) if p}
    allowed = set(await barn_members.members(db, barn_id, barn_scope.BARN_STAFF_ROLES, only=ids)) if ids else set()
    allowed |= {reader_id} & ids
    names = await history_people._names(db, allowed)
    out = []
    for item in items:
        if item.get("id") not in held:
            out.append(item)
            continue
        kept = {k: v for k, v in item.items() if k not in ("people", "actor_user_id")}
        people = history_people.people_for(item, reporters, names) if item.get("category") in kinds else None
        out.append({**kept, "people": people} if people else kept)
    return out


async def strip_unreadable(db, user_id: str, barn_id: Optional[str], items: List[Dict[str, Any]], *,
                           horse_field: str, own: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """The owner digest and recap: an event or task naming a horse this reader may not read loses its own title, so
    the line falls back to its category words. A reader of the event's note needs more: ``owner_timeline_view``."""
    may = await may_read(db, user_id, barn_id, items, horse_field=horse_field, own=own)
    out = []
    for item in items:
        if not in_part(item, may, horse_field=horse_field):
            out.append(item)
        elif "payload_snapshot" in item:
            out.append(without_title(item))
        else:
            task = {k: v for k, v in item.items() if k != "title"}
            if isinstance(task.get("payload"), dict):
                task["payload"] = {k: v for k, v in task["payload"].items() if k != "title"}
            out.append(task)
    return out


_GUARDIAN_PREFIX = re.compile(r"^(For [^:]+):\s*")


async def for_reader(db, rows: List[Dict[str, Any]], summarize: Any) -> List[Dict[str, Any]]:
    """The bell list: each task row's words decided again from its event and the reader's access now (lead, 15 Nov
    2026), so a row written before this, or before a horse was sold or a reader removed, says no more than they may
    read. A guardian's copy reads as the young person it is for, keeps its "For <name>" prefix, and is never raised
    back to the task's own words (whether they still guard that young person is not re-checked here). A row whose
    event is gone reads its category's neutral words, with no outcome. ``summarize``: ``notifications._summarize``."""
    picked = [r for r in rows if applies(r.get("event_type"))]
    if not picked:
        return rows
    ids = sorted({r.get("event_id") for r in picked if isinstance(r.get("event_id"), str)})
    events = {e["id"]: e for e in await db.task_events.find({"id": {"$in": ids}}, {"_id": 0}).to_list(len(ids))} if ids else {}
    memo: Dict[Any, Any] = {}
    horses = sorted({h for e in events.values() for h in _ids(e.get("subject_horse_ids"))})
    if horses:   # one names read for the page, not one per row
        rows_ = await db.horses.find({"id": {"$in": horses}}, {"_id": 0, "id": 1, "name": 1}).to_list(len(horses))
        memo[NAMES] = {h: None for h in horses} | {r["id"]: r.get("name") for r in rows_}
    out = []
    for row in rows:
        if not applies(row.get("event_type")):
            out.append(row)
            continue
        out.append(await _row_for_reader(db, row, events.get(row.get("event_id")), summarize, memo))
    return out


async def _row_for_reader(db, row: Dict[str, Any], event: Optional[Dict[str, Any]], summarize: Any,
                          memo: Dict[Any, Any]) -> Dict[str, Any]:
    ward = row.get("guardian_copy_for")
    who = [ward] if ward else [row.get("user_id")]
    prefix = ""
    if ward and isinstance(row.get("title"), str):
        found = _GUARDIAN_PREFIX.match(row["title"])
        prefix = f"{found.group(1)}: " if found else ""
    if event is None:   # nothing to decide from: the category's words, and no outcome (C58: never "done" unseen)
        title = await generic_title(db, row.get("category"), [], memo)
        return {**row, "title": f"{prefix}{title}", "summary": title, "subject_horse_ids": [], SCOPED: GENERIC}
    words = await words_for(db, event, who, memo)
    if words["full"]:
        if row.get(SCOPED) == GENERIC and not ward:   # written when they could read less: the task's own words now
            own = (event.get("payload_snapshot") or {}).get("title") or event.get("event_type")
            return {**row, "title": f"{prefix}{own}", "summary": summarize(event),
                    "subject_horse_ids": words["horse_ids"], SCOPED: FULL}
        return row
    return {**row, "title": f"{prefix}{words['title']}", "summary": summarize(event, title=words["title"]),
            "subject_horse_ids": words["horse_ids"], SCOPED: GENERIC}
