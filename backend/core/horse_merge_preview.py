"""core/horse_merge_preview.py — what merging a duplicate into this horse would do (founder C81). Read only.

The manager sees what moves, what stays on the old profile, what a person has to settle, and anything that refuses the
merge, before anything happens. Counts are this barn's (but a care plan, one per horse, is found wherever it was last edited): rows at another barn stay where they are. ``version`` changes when
the picture does, so the run can refuse a preview that no longer holds.

Behind ``HLC_FEATURES=merge_moves_records``.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from core import hlc_features
from core import horse_merge_registry as registry

FEATURE = hlc_features.MERGE_MOVES_RECORDS
IDENTITY_FIELDS = ("name", "breed", "color", "age", "height_hands", "microchip_number", "tattoo_number", "registry_numbers",
                   "date_of_birth", "sex")


def enabled() -> bool:
    return hlc_features.enabled(FEATURE)


def names_the_horse(fields: Tuple[str, ...], horse_id: str) -> Dict[str, Any]:
    """Rows naming this horse in any of the fields. Mongo reads a list or a "roster.horse_id" path the same way."""
    clauses = [{field.replace("[]", ""): horse_id} for field in fields]
    return clauses[0] if len(clauses) == 1 else {"$or": clauses}


async def _count(db, collection: str, barn_id: str, query: Dict[str, Any]) -> int:
    return await db[collection].count_documents({"barn_id": barn_id, **query})


_KEPT = object()   # the kept horse itself: a profile merged straight into it counts in its run's barn, whatever that was


async def merged_away(db, horse_id: str) -> List[Dict[str, Any]]:
    """Where a merge into this horse would have moved a row before evidence stayed (founder C93): one
    {"horse_id", "barn_id"} clause per profile merged in, in the barn its merge run moved rows in. A reader that showed
    such a row once it moved reads it through the kept horse with these, so it sees exactly what it saw then (lead,
    11 Nov 2026), whatever barn the kept horse is in now. Only a merge run moved rows (none while the move switch was
    off), and only the merge route writes runs. Along a chain a row reached this horse only if every merge on the way
    ran in its barn. A run moved only the rows written before it finished."""
    clauses: List[Dict[str, Any]] = []
    # A run's barn as _one_pass used it: a run with none moved the rows with none ({"barn_id": None} matches those).
    # A run moved the rows there until it finished (the sweep advances running runs only), so a row written on the
    # profile after its run finished never moved; along a chain, the earliest finish on the way bounds it.
    seen, frontier = {horse_id}, {horse_id: (_KEPT, None)}
    while frontier:
        runs = await db.horse_merge_runs.find({"target_horse_id": {"$in": list(frontier)}},
                                              {"_id": 0, "source_horse_id": 1, "target_horse_id": 1, "barn_id": 1,
                                               "finished_at": 1}).sort("source_horse_id", 1).to_list(None)
        reached: Dict[str, Any] = {}
        for run in runs:
            source, barn = run.get("source_horse_id"), run.get("barn_id")
            onward, bound = frontier[run["target_horse_id"]]   # the query asked for these targets only
            if not source or source in seen or (onward is not _KEPT and barn != onward):
                continue
            finished = run.get("finished_at") if isinstance(run.get("finished_at"), str) else None
            until = min(b for b in (bound, finished) if b) if (bound or finished) else None
            seen.add(source)
            reached[source] = (barn, until)
            clauses.append({"horse_id": source, "barn_id": barn,
                            **({"created_at": {"$not": {"$gt": until}}} if until else {})})
        frontier = reached
    return clauses


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def barn_zone_or_none(db, barn_id: str):
    """The barn's own time zone, read as schedule availability reads it: an invalid stored name is None, never a guessed
    zone that could shift a session across the barn's midnight. A barn with no zone set uses the default zone, as
    availability does. A database failure isn't swallowed: it stops the pass, and the run stays running for the merge
    sweep (or the next continue) to try again."""
    from zoneinfo import ZoneInfoNotFoundError
    from core import schedule_participant_availability as availability
    try:
        return await availability._zone(db, barn_id)
    except (ZoneInfoNotFoundError, ValueError, TypeError, OSError):
        return None


def starts_at(value: Any, zone: Any) -> Optional[datetime]:
    """When a session starts, as an instant: an exact time as stored; a time with no zone, in the barn's zone; a bare
    date, the start of that day in the barn's zone (lead, 11 Nov 2026). None when it can't be read."""
    if isinstance(value, datetime):   # a BSON date reads back as naive UTC
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        if len(value) == 10:   # a bare date; anything longer is a time (fromisoformat takes "T", a space or "t")
            return datetime.combine(date.fromisoformat(value[:10]), time(0), tzinfo=zone)
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)


def ahead_until(collection: str, value: Any, zone: Any) -> Optional[datetime]:
    """Until when a row of ``collection`` counts as still to come. A session counts until it starts (``starts_at``, the
    lead's 11 Nov 2026 rule). A planned day off ("whole_day" in its move scope) is a plan in force for the whole of its
    day, so it counts until its day ends in the barn's zone: a bare date only (lead, 24 Dec 2026, FF-13-R002 C3). None
    when it can't be read."""
    if not registry.MOVE_SCOPES.get(collection, {}).get("whole_day"):
        return starts_at(value, zone)
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return datetime.combine(day + timedelta(days=1), time(0), tzinfo=zone)


async def ahead(db, collection: str, barn_id: str, query: Dict[str, Any], field: str, now: datetime,
                limit: Optional[int] = None) -> Tuple[List[Any], List[Any]]:
    """The rows of ``query`` still to come after ``now`` (their ``_id``s, judged by ``ahead_until``), and those whose date
    can't be read. With the barn's time zone unreadable, every row is unreadable: none is judged in a zone the barn didn't
    set."""
    zone = await barn_zone_or_none(db, barn_id)
    later, unreadable = [], []
    for row in await db[collection].find(query, {"_id": 1, field: 1}).to_list(limit):
        if zone is None:
            unreadable.append(row["_id"])
            continue
        until = ahead_until(collection, row.get(field), zone)
        if until is None:
            unreadable.append(row["_id"])
        elif until > now:
            later.append(row["_id"])
    return later, unreadable


async def _moving(db, collection: str, barn_id: str, horse_id: str, now: Optional[datetime] = None) -> int:
    _group, fields = registry.MOVES[collection]
    scope = registry.MOVE_SCOPES.get(collection, {})
    query = {**names_the_horse(fields, horse_id), **scope.get("only", {})}
    if scope.get("ahead"):
        later, _unreadable = await ahead(db, collection, barn_id, {"barn_id": barn_id, **query}, scope["ahead"],
                                         now or _now())
        return len(later)
    return await (db[collection].count_documents(query) if scope.get("no_barn") else _count(db, collection, barn_id, query))


def _hold_query(hold: Dict[str, Any], barn_id: Optional[str], source_id: str) -> Dict[str, Any]:
    barn_field = hold.get("barn", "barn_id")   # None: matched by the horse alone (FF-06-R008-B)
    return {**({barn_field: barn_id} if barn_field else {}), hold.get("field", "horse_id"): source_id, **hold["open"]}


def _hold_refusal(collection: str, hold: Dict[str, Any]) -> Dict[str, str]:
    """A hold that names its switch (``switch``, ``while_off``) can be ended by nobody while that switch is off, so
    its refusal says that then and never to end it first. A hold that names none reads as it always has."""
    off = bool(hold.get("switch")) and not hlc_features.enabled(hold["switch"])
    then = f"Keep that profile instead: {hold['while_off']}" if off else "Keep that profile instead, or end it first."
    return {"code": f"open_{collection}", "message": f"{hold['message']}. {then}"}


async def hold_now(db, collection: str, *, target: Dict[str, Any], source: Dict[str, Any],
                   session=None) -> Optional[Dict[str, str]]:
    """One of the register's holds, read again in the merge's own transaction: what ``refusals`` says of it, or None."""
    hold = registry.HOLDS[collection]
    found = await db[collection].find_one(_hold_query(hold, target.get("barn_id"), source["id"]), {"_id": 1},
                                          session=session)
    return _hold_refusal(collection, hold) if found else None


async def refusals(db, *, target: Dict[str, Any], source: Dict[str, Any]) -> List[Dict[str, str]]:
    """What stops this merge: authority or an open process on the duplicate, or a clash a person has to settle."""
    from core.horse_owner_needed import a_minor_would_come_across, owners_differ
    barn_id, source_id, target_id = target.get("barn_id"), source["id"], target["id"]
    refused: List[Dict[str, str]] = []
    if await owners_differ(db, target, source):
        refused.append({"code": "owners_differ", "message": "These profiles name different owners. Settle who owns the horse first."})
    if await a_minor_would_come_across(db, target, source):
        refused.append({"code": "minor_owner", "message": "The other profile's owner is a minor, so they can't come across in a merge. "
                                                          "Their guardian needs to accept a transfer of this horse first."})
    if await db.horse_merge_runs.count_documents({"target_horse_id": source_id, "state": "running"}):
        refused.append({"code": "records_still_moving", "message": "Records are still moving onto this profile from an earlier merge. Try again when that has finished."})
    for collection, hold in registry.HOLDS.items():
        if await db[collection].count_documents(_hold_query(hold, barn_id, source_id)):
            refused.append(_hold_refusal(collection, hold))
    if source.get("transfer_state") in registry.OPEN_TRANSFER_STATES:
        refused.append({"code": "open_transfer_state", "message": "This profile has an open transfer. Keep that profile instead, or end it first."})
    for collection, (message, open_filter) in registry.ACTIVE_ON_BOTH.items():
        both = [await _count(db, collection, barn_id, {"horse_id": h, **open_filter}) for h in (source_id, target_id)]
        if all(both):
            refused.append({"code": f"both_{collection}", "message": f"{message}. A person needs to end one first."})
    from core import horse_merge_same_work as same_work
    refused.extend(await same_work.care_bound_refusals(db, barn_id=barn_id, source=source_id, target=target_id))
    if await _hay_notice_left_owed(db, barn_id, source_id):
        refused.append({"code": "hay_notice_owed", "message": "The other profile's owners haven't yet been told about "
                                                              "a hay instruction. Try the merge again once that notice "
                                                              "has been sent."})
    return refused


async def _hay_notice_left_owed(db, barn_id: str, source_id: str) -> bool:
    """A notice a hay instruction still owes is sent before the merge: the owners are owed it whatever the merge does,
    one left behind would never be read again (core/care_hay_notices.settle_for_horse reads by horse), and one moved
    across would read as the kept horse's. The merge waits only while one still can't be written."""
    from core import care_hay_notices
    owed = {"barn_id": barn_id, "horse_id": source_id, "state": "owed"}
    if not await db[care_hay_notices.OWED].find_one(owed, {"_id": 1}):
        return False
    await care_hay_notices.settle_for_horse(db, barn_id=barn_id, horse_id=source_id)
    return bool(await db[care_hay_notices.OWED].find_one(owed, {"_id": 1}))


async def _count_all(db, collection: str, barn_id: str, horse_id: str) -> int:
    return await db[collection].count_documents(unit_query(collection, barn_id, horse_id))


async def kept_horse_holds(db, barn_id: str, target_id: str,
                           moved: Optional[Dict[str, List[Any]]] = None) -> set:
    """The one-per-horse records the kept horse already holds: each of these stays on the old profile. (The care plan and
    its instruction history follow their own rules: ``care_plan_decision``.) The one decision for the preview and the run, so the preview can't say one
    thing while the run does another. ``moved``: per collection, the rows this merge has already moved across, which are
    the other profile's, not the kept horse's own (a unit can move over two passes)."""
    held = set()
    for collection in registry.ONE_PER_HORSE:
        if await db[collection].find_one(unit_query(collection, barn_id, target_id, (moved or {}).get(collection)), {"_id": 1}):
            held.add(collection)
    return held


async def _instructions_in(db, cir, horse_id: str) -> List[str]:
    """The paths in a horse's care plan that someone carries out (what a brought-across change would record)."""
    plan = await db.horse_care_profiles.find_one({"horse_id": horse_id}, {"_id": 0}) or {}
    return cir.material_paths({}, plan, [k for k, v in plan.items() if isinstance(v, dict) and not k.startswith("_")])


async def care_plan_decision(db, barn_id: str, source_id: str, target_id: str) -> Dict[str, bool]:
    """What a merge does with the care plan and its instruction history (the lead, 12 Nov 2026, option b). The one
    decision for the preview and the run:
    - the plan moves when the other profile has one and this horse has none;
    - the head, with the changes and review needs that follow it, moves only when this horse has neither a head nor a
      plan, so a change history never lands under another plan and this horse's own log is never overwritten;
    - when the plan moves without its head, the move is recorded as one change on this horse, for its staff to review
      (``record``; horse_merge_run._record_care_plan_brought_across). So it is when the head moves too but none of
      its history is current for this horse (``history_before_arrival``: empty, or all from before it arrived), so on
      its own it would ask nobody."""
    async def has(collection: str, horse_id: str) -> bool:
        return bool(await db[collection].find_one(unit_query(collection, barn_id, horse_id), {"_id": 1}))
    kept_plan, kept_head = await has("horse_care_profiles", target_id), await has("care_instruction_heads", target_id)
    dup_plan, dup_head = await has("horse_care_profiles", source_id), await has("care_instruction_heads", source_id)
    move_plan = dup_plan and not kept_plan
    move_head = dup_head and not kept_head and not kept_plan
    record = move_plan and (not move_head or await history_before_arrival(db, barn_id, source_id, target_id))
    return {"kept_plan": kept_plan, "kept_head": kept_head, "dup_plan": dup_plan, "dup_head": dup_head,
            "move_plan": move_plan, "move_head": move_head, "record": record}


async def history_before_arrival(db, barn_id: str, history_horse_id: str, kept_id: str,
                                 only_ids: Optional[List[Any]] = None) -> bool:
    """Whether none of the instruction history held under ``history_horse_id`` in this barn is current for the kept
    horse, as Care counts it (care_instruction_reviews._this_stay): a change counts only in the horse's own barn, and
    only from its arrival there (``moved_at``) when it has one. So a history in a barn the kept horse has since left,
    one from before it arrived, or an empty one, opens no review need for it, and the plan is recorded instead.
    ``only_ids`` limits it to those changes: after the move, the ones the run brought across, so an edit made on the
    kept horse since doesn't count as the imported history being current."""
    kept = await db.horses.find_one({"id": kept_id}, {"_id": 0, "barn_id": 1, "moved_at": 1}) or {}
    if kept.get("barn_id") != barn_id:
        return True
    query: Dict[str, Any] = {"horse_id": history_horse_id, "barn_id": barn_id}
    arrived = kept.get("moved_at")
    if isinstance(arrived, str) and arrived:
        query["created_at"] = {"$gte": arrived}
    if only_ids is not None:
        query["_id"] = {"$in": only_ids}
    return not await db.care_instruction_changes.find_one(query, {"_id": 1})


async def other_urgent_change(db, own_plan_stays: bool, source: Dict[str, Any], session=None) -> Optional[Dict[str, Any]]:
    """The other profile's urgent care change, when its plan stays behind (the lead, 13 Nov 2026). Set only when this
    horse keeps its own plan, so the other's stays on the old profile (``own_care_plan_stays``), and Care is still
    asking about an urgent change there (care_instruction_reviews.urgent_change_held, Care's one definition): the
    other profile's current change, by its own stay, is urgent; or a later, routine change superseded an urgent one
    that a worker there has not read, so Care still holds them for it (then the urgent change is shown, with
    ``followed_by_later_change``). People working on this horse's own tasks will not be asked about it, so the person
    merging reads it first. None in every other case.

    Its id and version are part of the preview version, so a change made after the preview refuses the stale merge.
    ``changed_at`` is the barn's local date. Shown with its typed text to everyone who may merge: they all pass today's
    read rule for a care change (care_instruction_reviews.horse_status: a barn lead, in the horse's barn, past the
    removed-custodian fence). In tests/test_merge_urgent_change.py, condition 1's test pins the roles and that
    barn:manage can't be delegated; the fenced-manager test pins the fence (the other profile is read through
    horse_read_filter, so a custodian removed from it gets 404).

    ``session``: read inside the merge's own transaction, so a change committed after the preview check and before
    the transaction's snapshot (its first read) is seen there too, by the same definition (urgent_change_held takes
    the session).

    What the tick cannot cover (the lead, 13 Nov 2026): a care request in flight across the merge, which read the
    other profile before the merge committed and records its change after. That is the length of a request, not of
    the transaction. It includes a change committed after the transaction's snapshot and before its commit: the merge
    and a care change write no document in common, so nothing conflicts (and the merge does not write Care's head to
    make one: a care write must never fail because of a merge beside it). Its change lands on the other profile and stays there, whichever way the plan went: on its own
    head when that stayed, or on a fresh head when the whole history moved (a run that has finished takes no more
    passes). Management is told at once (care_instruction_reviews.record_change, urgent), once #1468's fix is on main: until then,
    when the whole history moved, the fresh head's change shares its id with the moved one and its notice is dropped as
    a duplicate (the lead, 14 Nov 2026). Workers are asked only
    by Care's hold after a merge (design B, #1468): the request's own reconcile reads the profile as it was before
    the merge, and the work it would find has moved to the kept horse. So merge_moves_records does not go on
    without #1468 (the promotion checklist).

    Nor can it cover a plan the kept horse gains after the merge commits (the lead, 13 Nov 2026, a condition on the
    switch): the run reads the plan decision afresh on each pass (horse_merge_run._move_unit), so a plan gained then
    leaves the other plan and its urgent change behind though the preview said the plan comes across. The run's own
    check keeps the unit whole (tests C9), but nobody is told the urgent change stayed behind; longer when more than one
    pass is needed (PASS_SIZE rows)."""
    if not own_plan_stays:
        return None
    from core import care_instruction_reviews as cir
    # Read again only in the barn the caller was allowed to read it in (``source`` is the caller's own read): a horse
    # moved to another barn since gives None, never that barn's typed care text. The merge is then refused: as stale
    # when an urgent change had been shown, otherwise because the horse is no longer where it was read ("That horse
    # was already merged", routes/horses.py, when its update matches nothing).
    if not source.get("barn_id"):
        return None
    other = await db.horses.find_one({"id": source["id"], "barn_id": source["barn_id"]}, cir._HORSE_FIELDS, session=session)
    if not other:
        return None
    change = await cir.urgent_change_held(db, other, session=session)
    if not change:
        return None
    from core.barn_clock import barn_zone
    try:
        at = datetime.fromisoformat(str(change.get("created_at")))
        at = at if at.tzinfo else at.replace(tzinfo=timezone.utc)
        day = at.astimezone(await barn_zone(db, other["barn_id"])).date().isoformat()
    except (ValueError, OverflowError):   # a change always carries created_at; one that can't be read shows no date
        day = None
    return {"change_id": change.get("id"), "change_version": change.get("version"),
            "what": cir._paths_label(change.get("paths") or []), "reason": change.get("reason"), "changed_at": day,
            "followed_by_later_change": bool(change.get("carried")),
            # False only in urgent_change_held's fallback: someone is held, no urgent change is found, and the change
            # shown is the current routine one, so the screen must not call it urgent (#1469's follow-up).
            "urgent": bool(change.get("urgent"))}


async def own_plan_stays_now(db, barn_id: str, source_id: str, target_id: str, session=None) -> bool:
    """``own_care_plan_stays`` from reads made now (in the merge's transaction, with its session), by the preview's
    own condition (care_plan_decision: both profiles have a plan): a plan the kept horse gains after the preview
    check changes the answer, so the other profile's urgent change is looked for again and the merge refuses as stale."""
    async def has(horse_id: str) -> bool:
        return bool(await db.horse_care_profiles.find_one(unit_query("horse_care_profiles", barn_id, horse_id),
                                                          {"_id": 1}, session=session))
    return await has(source_id) and await has(target_id)


def urgent_change_key(change: Optional[Dict[str, Any]]) -> Optional[Tuple[Any, Any]]:
    """Which urgent change, if any: what the merge compares inside its transaction with what the preview showed."""
    return (change.get("change_id"), change.get("change_version")) if change else None


def unit_query(collection: str, barn_id: str, horse_id: str, not_ids: Optional[List[Any]] = None) -> Dict[str, Any]:
    """A one-per-horse collection's rows for a horse: in any barn for those that are one per horse wherever written (a
    care plan keeps the barn it was last edited in), else in this barn."""
    query: Dict[str, Any] = {"horse_id": horse_id}
    if collection not in registry.HELD_IN_ANY_BARN:
        query["barn_id"] = barn_id
    if not_ids:
        query["_id"] = {"$nin": not_ids}
    return query


async def build(db, *, target: Dict[str, Any], source: Dict[str, Any], user: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from core.horse_owner_needed import owners_to_copy
    barn_id, source_id, target_id = target.get("barn_id"), source["id"], target["id"]
    moves: Dict[str, int] = {}
    for collection, (group, _fields) in registry.MOVES.items():
        count = await _moving(db, collection, barn_id, source_id)
        if count:
            moves[group] = moves.get(group, 0) + count
    refused = await refusals(db, target=target, source=source)
    kept_holds = await kept_horse_holds(db, barn_id, target_id)
    in_units = {c for unit in registry.ONE_PER_HORSE_UNITS for c in unit}
    kept_as_they_are = [c for c in registry.ONE_PER_HORSE if c not in in_units
                        and c in kept_holds and await db[c].find_one(unit_query(c, barn_id, source_id), {"_id": 1})]
    # The care plan and its instruction history: the run's own rules (care_plan_decision), never inferred by the screen.
    plan = await care_plan_decision(db, barn_id, source_id, target_id)
    if plan["dup_plan"] and not plan["move_plan"]:
        kept_as_they_are.append("horse_care_profiles")
    if plan["dup_head"] and not plan["move_head"]:
        kept_as_they_are.append("care_instruction_heads")
    kept_as_they_are = [c for c in registry.ONE_PER_HORSE if c in kept_as_they_are]
    if plan["move_plan"]:
        moves["care"] = moves.get("care", 0) + await _count_all(db, "horse_care_profiles", barn_id, source_id)
    if plan["move_head"]:    # the head's history (its changes and needs) moves with it, and only then
        moves["care"] = moves.get("care", 0) + await _count_all(db, "care_instruction_heads", barn_id, source_id) + sum(
            [await _count(db, c, barn_id, {"horse_id": source_id}) for c in registry.FOLLOWS_HEAD])
    from core import care_instruction_reviews
    care_plan = {
        # This horse has a plan, so the other's stays (the first sentence).
        "own_care_plan_stays": plan["dup_plan"] and plan["kept_plan"],
        # This horse has none, so the other's comes across without a history current here, recorded as a change here.
        "care_plan_comes_across": plan["record"],
        "other_history_stays": plan["record"] and plan["dup_head"] and not plan["move_head"],
        # Only while care-instruction reviews are on, and only if the plan holds anything someone carries out.
        "staff_asked_to_review": plan["record"] and care_instruction_reviews.enabled()
        and bool(await _instructions_in(db, care_instruction_reviews, source_id)),
        # The other plan stays and an urgent change is still in play there (urgent_change_held: the current change is
        # urgent, or someone is held for an earlier one, carried, or with none found, the fallback): the merge waits
        # for the tick (urgent_change_read).
        "other_urgent_change": await other_urgent_change(db, plan["dup_plan"] and plan["kept_plan"], source),
    }
    from core import rider_ride_entries  # FF-48-R005 PR D: counted as its training log shows it (CodeRabbit on #1641)

    async def staying(c, field):
        if c == rider_ride_entries.COLLECTION:
            return await rider_ride_entries.count_on_log(db, barn_id, source_id)
        return await _count(db, c, barn_id, {field: source_id})
    stays = {c: n for c, n in [(c, await staying(c, field)) for c, field in registry.SHOWN_STAYING.items()] if n}
    running = {c: n for c, n in [(c, await _count(db, c, barn_id, {field: source_id})) for c, field in registry.RUNNING_MONEY.items()] if n}
    differences = [f for f in IDENTITY_FIELDS if source.get(f) not in (None, "", []) and source.get(f) != target.get(f)]
    medicines = await db.medications.find({"barn_id": barn_id, "horse_id": {"$in": [source_id, target_id]}, "status": "active"},
                                          {"_id": 0, "horse_id": 1, "name": 1}).to_list(200)
    named = {h: {str(m.get("name") or "").strip().lower() for m in medicines if m.get("horse_id") == h} for h in (source_id, target_id)}
    flagged = sorted((named[source_id] & named[target_id]) - {""})
    # 21k: exact doubles end on this side, near ones are listed (horse_merge_same_work); titles only where the person reads both.
    from core import horse_merge_same_work as same_work
    same = await same_work.preview(db, barn_id=barn_id, source=source_id, target=target_id, user=user,
                                   zone=await barn_zone_or_none(db, barn_id))
    picture = {"moves": moves, "refused": refused, "kept_as_they_are": kept_as_they_are, "same_work": same,
               **care_plan, "stays": stays, "running_money": running,
               "differences": differences, "same_medications": flagged, "owner_comes_across": bool(owners_to_copy(target, source))}
    return {**picture, "name_only_note": "Older records that hold only a typed name stay as they are.",
            "version": hashlib.sha256(json.dumps(picture, sort_keys=True, default=str).encode()).hexdigest()}
