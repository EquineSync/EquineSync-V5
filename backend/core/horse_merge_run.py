"""core/horse_merge_run.py — moving a duplicate's records to the kept horse (founder C81, C92 to C95).

The merge itself stays one transaction (routes/horses.py). With ``HLC_FEATURES=merge_moves_records`` that transaction also
writes a run, and this job moves the records afterwards:

- **Safe to repeat.** Each pass selects rows still naming the duplicate in this barn, so there is no cursor to lose.
- **One worker.** A timed claim on the run. The screen drives bounded passes, and a sweep picks up a run whose claim has
  expired, so it finishes with nobody watching.
- **Recorded.** Each moved row writes a journal row in its own small transaction: the exact place changed, down to the list
  position, and the id it replaced. That is what a later undo of the merge would replay: none is built yet (only
  ``restore_ended``, which reopens what 21k ended). Only the horse reference changes.
- **Reference fields only.** Outside lessons and training sessions (whose times and horse the checks read), and tasks
  and task templates (which 21k matches against the kept horse's own work, horse_merge_same_work.READS), a move reads
  nothing but the fields the registry names, so the text of a record (a staff note, a roster entry's need) is never
  read, journalled or shown. What 21k reads it only compares: the journal holds ids and changed fields, never text.
- **An exact double ends, never moves** (21k, horse_merge_same_work): the merged profile's copy is cancelled or paused
  where it is, with ``duplicate_of``, journalled "ended" with the instances it cancelled, so ``restore_ended`` can
  reopen them. The kept horse's copy gets a stamp, ``merge_double_checked_at`` with a fresh ``merge_lock`` (not journalled,
  as a keyed close's holder isn't), so a change to it during the move is a write conflict. Anything short of exact moves as today, for
  the preview to list.
- **A lesson is a booking on the kept horse.** It bumps that horse's fence like any other booking, so one made at the same
  moment conflicts and retries instead of landing beside it unseen.
- **Generators first.** Templates and schedules move before anything else, so no new rows land on the duplicate.
- **A clash stays put.** A booking that would overlap one on the kept horse, a row a unique index refuses, or one the database
  won't take is listed for a person and doesn't stop the run. A one-per-horse record the kept horse already has stays where it is.
- **A key that names the horse follows it** (registry ``KEYED_BY_HORSE``), journalled like the reference. Where the kept
  horse already holds that key, the moved row closes into the holder instead, also journalled, and its module tells
  whoever it concerns once the move commits.
- **Everyone hears, late if need be.** The history entry commits with the finish, and the sweep retries a notice that failed,
  the run's own and a keyed close's.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Hashable
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from pymongo import ReturnDocument
from pymongo.errors import BulkWriteError, ConnectionFailure, DuplicateKeyError, OperationFailure
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import horse_merge_preview as preview
from core import horse_merge_registry as registry
from core import horse_merge_same_work as same_work

logger = logging.getLogger("equinesync.horse_merge_run")
COLLECTION, ITEMS = "horse_merge_runs", "horse_merge_move_items"
RUNNING, COMPLETED, ITEMS_LEFT = "running", "completed", "completed_with_items_left"
PASS_SIZE, CLAIM_SECONDS = 200, 120
# Whatever makes new rows goes first.
GENERATORS = ("task_templates", "provider_care_schedules", "recurring_orders")   # planned rides generate nothing, and stay
# A copy of the horse's name kept for display beside its reference: it names the kept horse once the row moves, and is
# journalled with the reference as one more change (lead, 11 Nov 2026).
NAMED_COPY = {"lesson_booking_requests": "horse_name"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _order() -> List[str]:
    rest = sorted(c for c in registry.MOVES if c not in GENERATORS)
    return [*GENERATORS, *rest]


def new_run(*, merge: Dict[str, Any], user: Dict[str, Any], target: Dict[str, Any], source: Dict[str, Any], preview_version: str) -> Dict[str, Any]:
    now = _now().isoformat()
    return {"id": merge["id"], "merge_id": merge["id"], "barn_id": target.get("barn_id"), "target_horse_id": target["id"],
            "source_horse_id": source["id"], "state": RUNNING, "moved": 0, "left": 0, "preview_version": preview_version,
            "claim_until": None, "claim_token": None, "told_at": None, "started_by": {"id": user.get("id"), "role": user.get("role")},
            "created_at": now, "updated_at": now}


def public(run: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not run:
        return None
    return {k: run.get(k) for k in ("id", "state", "moved", "left", "ended", "target_horse_id", "source_horse_id", "created_at", "finished_at")}


class _Stays(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _places(value: Any, steps: List[str], at: Tuple[str, ...] = ()) -> Iterator[Tuple[str, Any]]:
    """(dotted path with list positions, value) for every place a field path reaches."""
    if not steps:
        yield ".".join(at), value
        return
    name = steps[0].removesuffix("[]")
    if not isinstance(value, dict) or name not in value:
        return
    if not steps[0].endswith("[]"):
        yield from _places(value[name], steps[1:], (*at, name))
    elif isinstance(value[name], list):
        for position, item in enumerate(value[name]):
            yield from _places(item, steps[1:], (*at, name, str(position)))


def rewrite_row(row: Dict[str, Any], fields: Tuple[str, ...], source: str, target: str) -> List[Dict[str, Any]]:
    """{"path", "before", "after"} for every place on this row naming the duplicate. The read and the write share a
    transaction, so a list position is exact and nothing beside the reference is read or rewritten."""
    changes: List[Dict[str, Any]] = []
    for field in fields:
        places = list(_places(row, field.split(".")))
        for path, value in places:
            if value == source:
                if "[]" in field and any(other == target for _, other in places):
                    raise _Stays("the kept horse is already on it")   # two entries for one horse; a person picks
                changes.append({"path": path, "before": source, "after": target})
            elif isinstance(value, list) and source in value:
                after: List[Any] = []
                for item in value:
                    item = target if item == source else item
                    if item not in after:   # never twice in a list
                        after.append(item)
                changes.append({"path": path, "before": value, "after": after})
    return changes


async def _key_changes(db, collection: str, row: Dict[str, Any], keyed: Dict[str, Any], source: str, target: str,
                       session) -> Tuple[List[Dict[str, Any]], bool]:
    """The key's own change, or the close into the row already holding it on the kept horse: (changes, closed)."""
    field = keyed["key"]
    key = row.get(field)
    if not isinstance(key, str):
        return [], False   # nothing holds a key (a closed row)
    parts = key.split(":")
    if source not in parts:
        raise _Stays("its key doesn't name the horse")
    after = ":".join(target if part == source else part for part in parts)
    held = await db[collection].find_one({field: after}, {"_id": 1, "id": 1}, session=session)
    if not held:
        return [{"path": field, "before": key, "after": after}], False
    fill = {registry.HELD: held.get("id"), registry.NOW: _now().isoformat()}
    # A snapshot read alone doesn't conflict with a later write: writing the holder does, so if it closes meanwhile the
    # transaction is retried and this row moves with its own key. Not a reference, so not journalled.
    touched = await db[collection].update_one(
        {"_id": held["_id"], field: after},
        {"$set": {name: fill.get(value, value) for name, value in keyed["touch_held"].items()}}, session=session)
    if touched.matched_count != 1:
        raise _Stays("the open record on the kept horse changed during the move")
    closing = [{"path": name, "before": row.get(name), "after": fill.get(value, value)} for name, value in keyed["close"].items()]
    return [{"path": field, "before": key, "after": None}, *closing], True


async def _tell_closed(db, keyed: Dict[str, Any], record_id: Any) -> None:
    """After the commit, and from the sweep for a close still untold. The close stands either way: a notice that fails is
    logged, never a failed move, and the told module marks the row told only once its notice is written."""
    import importlib
    try:
        await importlib.import_module(keyed["told"]).tell_merged(db, record_id)
    except Exception:  # noqa: BLE001
        logger.exception("merge close notice failed for %s %s", keyed["told"], record_id)


async def _commit(db, apply) -> None:
    async with await db.client.start_session() as session:
        await session.with_transaction(apply, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


async def _kept_horse_flags(db, run: Dict[str, Any], session) -> Optional[str]:
    """The kept horse record's own safety flags, as booking or substituting a lesson or training session reads them
    (routes/operations._enforce_safety_stop): a malformed one can't establish "no stop"."""
    horse = await db.horses.find_one({"id": run["target_horse_id"], "barn_id": run["barn_id"]},
                                     {"_id": 0, "id": 1, "safety_stop_active": 1, "suitability_status": 1}, session=session)
    if not horse:   # not where the run expects it: its safety can't be read, so nothing lands on it
        return "the kept horse's safety status couldn't be read"
    flag, suitability = horse.get("safety_stop_active"), horse.get("suitability_status")
    if (flag is not None and type(flag) is not bool) or (suitability is not None and not isinstance(suitability, str)):
        return "the kept horse's safety status couldn't be read"
    if flag is True or (suitability or "").strip().lower() in {"blocked", "not_suitable", "safety_stop"}:
        return "a safety stop is active on the kept horse"
    return None


async def _booking_clash(db, run: Dict[str, Any], after: Dict[str, Any], user: Dict[str, Any], session) -> Optional[str]:
    """Why this lesson can't land on the kept horse, as a booking's own checks would find. Only the horse: a rider's or a
    trainer's own clash was there before the merge and isn't this move's to settle."""
    from core import schedule_fences, schedule_participant_availability as availability
    target = run["target_horse_id"]
    if availability.effective_participants(after)["horse"] != target:
        return None   # another horse is standing in, so this lesson books nothing on the kept one
    await schedule_fences.bump_subject_fences(db, user, [("horses", target)], session)
    stops = {"barn_id": run["barn_id"], "subject_id": target, **registry.HOLDS["safety_stops"]["open"]}
    if await db.safety_stops.find_one(stops, {"_id": 1}, session=session):
        return "a safety stop is active on the kept horse"
    flags = await _kept_horse_flags(db, run, session)   # as POST /lessons refuses (lead, 11 Nov 2026)
    if flags:
        return flags
    for entry in await schedule_fences.lesson_overlaps(db, user, after, session):
        if entry.get("subject") == "horse":
            return "overlaps a booking on the kept horse" if entry["state"] == availability.CONFLICT else "couldn't confirm the kept horse is free"
    return None


async def _training_clash(db, run: Dict[str, Any], after: Dict[str, Any], user: Dict[str, Any], session) -> Optional[str]:
    """Why this training session can't land on the kept horse: the kept horse's fenced safety-stop check, as
    /training/{id}/substitute makes (lead, 11 Nov 2026). A session has a day, not a window, so there is no overlap to
    read; only the horse, as for a lesson."""
    from core import schedule_fences, schedule_participant_availability as availability
    target = run["target_horse_id"]
    if availability.effective_participants(after)["horse"] != target:
        return None   # another horse is standing in, so the session uses nothing of the kept one
    await schedule_fences.bump_subject_fences(db, user, [("horses", target)], session)
    stops = {"barn_id": run["barn_id"], "subject_id": target, **registry.HOLDS["safety_stops"]["open"]}
    if await db.safety_stops.find_one(stops, {"_id": 1}, session=session):
        return "a safety stop is active on the kept horse"
    return await _kept_horse_flags(db, run, session)


def _passing(error: Exception) -> bool:
    """The database having a bad moment, not this row: the pass stops, and the row is tried again next time."""
    return isinstance(error, OperationFailure) and (
        error.code == 50 or error.has_error_label("TransientTransactionError") or error.has_error_label("UnknownTransactionCommitResult"))


async def _move_row(db, run: Dict[str, Any], collection: str, row_id: Any, query: Dict[str, Any], fields: Tuple[str, ...],
                    user: Dict[str, Any]) -> Optional[bool]:
    """One row and its journal entry, together. False: it stays, and the journal says why. None: it no longer qualifies.

    The row is read inside the transaction, so an edit since the pass selected it is kept, a task finished meanwhile
    stays as evidence, and a second worker finds nothing left to do."""
    source, target = run["source_horse_id"], run["target_horse_id"]
    entry = {"merge_id": run["merge_id"], "barn_id": run["barn_id"], "collection": collection, "row_id": row_id}
    moved, closed = [False], [None]
    zone = None
    reads = None if collection in ("lessons", "training") else {field.replace("[]", ""): 1 for field in fields}   # the checks read the whole booking
    matching = collection in same_work.READS   # 21k: tasks and templates are compared with the kept horse's work
    if matching:
        reads = {**reads, **same_work.projection(collection)}
        zone = await preview.barn_zone_or_none(db, run["barn_id"])
        taken = await _moved_ids(db, run, collection)   # rows this merge brought across are not the kept horse's own
        ended_templates = await _ended_templates(db, run) if collection == "tasks" else {}
    ahead = registry.MOVE_SCOPES.get(collection, {}).get("ahead")
    if ahead:
        zone = await preview.barn_zone_or_none(db, run["barn_id"])
    keyed = registry.KEYED_BY_HORSE.get(collection)
    if collection in NAMED_COPY and reads is not None:
        reads[NAMED_COPY[collection]] = 1
    if keyed and reads is not None:
        reads.update({"id": 1, keyed["key"]: 1, **{name: 1 for name in keyed["close"]}})

    async def apply(session):
        moved[0], closed[0] = False, None
        row = await db[collection].find_one({**query, "_id": row_id}, reads, session=session)
        if not row:
            return
        if ahead:   # read again here: a session that has started since the pass chose it is evidence now (C93)
            if zone is None:
                raise _Stays("the barn's time zone couldn't be read")
            start = preview.starts_at(row.get(ahead), zone)
            if start is None:
                raise _Stays("its date couldn't be read")
            if start <= _now():
                return
        if matching and await _end_if_doubled(db, run, collection, row, zone, taken, entry, session, ended_templates):
            moved[0] = True   # progress for the pass; the journal counts it as ended, not moved
            return
        if collection == "task_templates" and await _meets_a_care_bound_meal(db, row_id, target, session):
            raise _Stays(same_work.CARE_BOUND_STAYS)
        changes = rewrite_row(row, fields, source, target)
        if not changes:
            raise _Stays("its reference to the horse couldn't be read")
        named = NAMED_COPY.get(collection)
        if named and isinstance(row.get(named), str):   # the display copy names the kept horse now (lead, 11 Nov 2026)
            kept = await db.horses.find_one({"id": target}, {"_id": 0, "name": 1}, session=session) or {}
            if isinstance(kept.get("name"), str) and kept["name"] and kept["name"] != row[named]:
                changes = [*changes, {"path": named, "before": row[named], "after": kept["name"]}]
        if keyed:
            extra, closes = await _key_changes(db, collection, row, keyed, source, target, session)
            changes = [*changes, *extra]
            closed[0] = row.get("id") if closes else None
        if collection == "lessons":
            clash = await _booking_clash(db, run, {**row, **{c["path"]: c["after"] for c in changes}}, user, session)
            if clash:
                raise _Stays(clash)
        if collection == "training":
            clash = await _training_clash(db, run, {**row, **{c["path"]: c["after"] for c in changes}}, user, session)
            if clash:
                raise _Stays(clash)
        # A place must still hold what was read: a list item that isn't an object shifts a projected position.
        written = await db[collection].update_one({"_id": row_id, **{c["path"]: c["before"] for c in changes}},
                                                  {"$set": {c["path"]: c["after"] for c in changes}}, session=session)
        if written.matched_count != 1:
            raise _Stays("its reference to the horse couldn't be read")
        await db[ITEMS].insert_one({**entry, "id": uuid.uuid4().hex, "state": "moved", "at": _now().isoformat(), "changes": changes}, session=session)
        moved[0] = True

    try:
        if collection in ("lessons", "training"):
            from core import schedule_fences
            await schedule_fences.prepare_subject_fences(db, user, [("horses", target)])   # seeded outside the transaction
        await _commit(db, apply)
        if moved[0] and closed[0] is not None:
            await _tell_closed(db, keyed, closed[0])
        return True if moved[0] else None
    except _Stays as stays:
        reason = stays.reason
    except DuplicateKeyError:
        reason = "a record like it already exists on the kept horse"
    except (OperationFailure, TypeError, ValueError) as error:
        if _passing(error):
            raise
        logger.exception("horse merge run %s could not move a row of %s", run["id"], collection)
        reason = "the move couldn't be completed on this record"
    try:
        await db[ITEMS].insert_one({**entry, "id": uuid.uuid4().hex, "state": "left", "reason": reason, "changes": [], "at": _now().isoformat()})
    except DuplicateKeyError:
        pass   # another worker recorded it first
    return False


async def _ended_templates(db, run: Dict[str, Any]) -> Dict[str, Any]:
    """{template id: the kept template it doubled} for the templates this merge ended."""
    entries = await db[ITEMS].find({"merge_id": run["merge_id"], "collection": "task_templates", "state": "ended"},
                                   {"_id": 0, "row_id": 1, "changes": 1}).to_list(None)
    kept = {e["row_id"]: next((c["after"] for c in e["changes"] if c["path"] == "duplicate_of"), None) for e in entries}
    rows = await db.task_templates.find({"_id": {"$in": list(kept)}}, {"_id": 1, "id": 1}).to_list(None) if kept else []
    return {row.get("id"): kept[row["_id"]] for row in rows if row.get("id")}


async def _end_if_doubled(db, run: Dict[str, Any], collection: str, row: Dict[str, Any], zone: Any, taken: List[Any],
                          entry: Dict[str, Any], session, ended_templates: Optional[Dict[str, Any]] = None) -> bool:
    """21k: end this row where it is when the kept horse already has the same work (horse_merge_same_work.classify),
    in the move's own transaction, journalled "ended". False: it isn't an exact double, so it moves as today."""
    if collection == "task_templates" and row.get("active") is False:
        return False   # a paused template does no work, so there is nothing to double
    if collection == "tasks" and row.get("template_id") in (ended_templates or {}):
        # An occurrence of a template this merge ended. A started or finished one moves as today (evidence, or work
        # under way). Paired by slot with the kept template's own, at the minute (same_work.kept_slot):
        # - one a person touched (moved on its own, reassigned), or one due or overdue: where the kept template fills
        #   its slot (same_work.kept_slot: to do, under way or done) it is a double and ends; otherwise it is open work
        #   the kept horse lacks (or a retry of a refused dose), and it moves (the lead's review of #1567: a dose is
        #   never given twice, never lost, and finished work never comes back overdue). A reassignment is not carried
        #   to the kept task: the journal and the owners' notice say so (the lead's round-2 ruling);
        # - one ahead and untouched: made after its template ended (the generator read it before the pause), it ends
        #   with it (CodeRabbit on #1531).
        if row.get("status") != "scheduled":
            return False
        now = _now()
        kept_id = ended_templates[row.get("template_id")]
        touched = same_work.touched(row)
        pair = None
        if touched or (same_work._parse(row.get("scheduled_at")) or now) <= now:
            pair = await same_work.kept_slot(db, run["barn_id"], kept_id, row, session=session)
            if not pair:
                return False
            # Written as read, as the run writes every kept row it ends work against: a change to it meanwhile (a
            # cancellation, a completion) conflicts and the step is tried again, or it no longer matches and this
            # occurrence moves as open work (CodeRabbit on #1567). Never both ended.
            held_pair = await db.tasks.update_one(
                {"_id": pair["_id"], "status": pair.get("status")},
                {"$set": {"merge_double_checked_at": now.isoformat(), "merge_lock": uuid.uuid4().hex}}, session=session)
            if held_pair.matched_count != 1:
                return False
        # Otherwise, ahead: made after its template ended (the generator read it before the pause), it ends with it
        # (CodeRabbit on #1531).
        # The kept template must still run, written as read so a pause meanwhile conflicts (as the template's own
        # ending writes it): one paused since leaves this task where it is, for a person (CodeRabbit on #1531).
        held = await db.task_templates.update_one(
            {"id": kept_id, "barn_id": run["barn_id"], "active": {"$ne": False}},
            {"$set": {"merge_double_checked_at": now.isoformat(), "merge_lock": uuid.uuid4().hex}}, session=session)
        if held.matched_count != 1:
            raise _Stays("the kept horse's own copy changed during the move")
        # Still the same work as the template this task was made from (a ration changed since makes it different work):
        # compared again here, as the template's own ending did (CodeRabbit on #1531).
        templates = {t.get("id"): t for t in await db.task_templates.find(
            {"id": {"$in": [row.get("template_id"), kept_id]}, "barn_id": run["barn_id"]},
            same_work.projection("task_templates"), session=session).to_list(None)}
        made_from, kept = templates.get(row.get("template_id")), templates.get(kept_id)
        if not made_from or not kept or same_work.classify(
                "task_templates", made_from, kept, zone=zone, barn_id=run["barn_id"],
                source=run["source_horse_id"], target=run["target_horse_id"]) != "same":
            raise _Stays("the kept horse's own copy changed during the move")
        written = await db.tasks.update_one(
            {"_id": row["_id"], "status": "scheduled"},
            {"$set": {"status": "cancelled", "cancel_reason": same_work.REASON, "duplicate_of": kept_id, "updated_at": now.isoformat()}},
            session=session)
        if written.matched_count != 1:
            raise _Stays("it changed while it was ending")
        not_carried = {"reassignment_not_carried": True} if pair and same_work.REASSIGNED_FIELD in row else {}
        # The template it was made for, by id: restore reads it from here, so a template deleted since still holds it.
        await db[ITEMS].insert_one({**entry, "id": uuid.uuid4().hex, "state": "ended", "at": now.isoformat(),
                                    "changes": same_work.ending_changes("tasks", row, kept_id), "cancelled": [],
                                    "template_id": row.get("template_id"), **not_carried}, session=session)
        return True
    candidates = await same_work.kept_work(db, collection, run["target_horse_id"], session=session, not_ids=taken)
    verdict, kept = same_work.best(collection, row, candidates, zone=zone, barn_id=run["barn_id"],
                                   source=run["source_horse_id"], target=run["target_horse_id"])
    if verdict != "same":
        return False
    now = _now()
    # Write the kept row too, still as read (live), so a change to it during the move (a manager pausing it, a task
    # finished) is a write conflict and the row is tried again, never ended against work that no longer runs (as a
    # keyed close writes its holder, registry "touch_held").
    live = {"active": {"$ne": False}} if collection == "task_templates" else {"status": "scheduled"}
    held = await db[collection].update_one({"_id": kept["_id"], **live}, {"$set": {"merge_double_checked_at": now.isoformat(), "merge_lock": uuid.uuid4().hex}},
                                           session=session)
    if held.matched_count != 1:
        raise _Stays("the kept horse's own copy changed during the move")
    changes = same_work.ending_changes(collection, row, kept.get("id"))
    stamp = {"updated_at": now.isoformat()}
    if collection == "task_templates":
        written = await db.task_templates.update_one({"_id": row["_id"], "active": {"$ne": False}},
                                                     {"$set": {"active": False, "duplicate_of": kept.get("id"), **stamp}}, session=session)
        instances = await same_work.future_instances(db, row, now, session=session)
        if len(instances) > same_work.INSTANCES_MAX:
            raise _Stays(same_work.TOO_MANY)
        if instances:
            ended = await db.tasks.update_many(
                {"_id": {"$in": [i["_id"] for i in instances]}, "status": "scheduled"},
                {"$set": {"status": "cancelled", "cancel_reason": same_work.REASON, "duplicate_of": kept.get("id"), **stamp}},
                session=session)
            if ended.matched_count != len(instances):
                raise _Stays("its open tasks changed while it was ending")
        cancelled = [{"id": i.get("id"), "before": i.get("status")} for i in instances]
    else:
        written = await db.tasks.update_one(
            {"_id": row["_id"], "status": "scheduled"},
            {"$set": {"status": "cancelled", "cancel_reason": same_work.REASON, "duplicate_of": kept.get("id"), **stamp}},
            session=session)
        cancelled = []
    if written.matched_count != 1:
        raise _Stays("it changed while it was ending")
    await db[ITEMS].insert_one({**entry, "id": uuid.uuid4().hex, "state": "ended", "at": now.isoformat(),
                                "changes": changes, "cancelled": cancelled}, session=session)
    return True


async def restore_ended(db, merge_id: str) -> Dict[str, int]:
    """Reopen what this merge ended as doubles (21k), from its journal: a template active again, with its instances
    still in the future and still ended by this merge; a task likewise. A row changed since (another cancel, a time
    passed) is skipped, never overwritten. Each journal entry is restored once: a second call does nothing."""
    restored = skipped = 0
    now = _now()
    # Templates first, and a task made for a template this merge ended (its entry names the template) reopens only
    # once that template runs again: the journal's order is not promised, and a template may be gone (CodeRabbit on #1531).
    entries = await db[ITEMS].find({"merge_id": merge_id, "state": "ended", "restored_at": None}, {"_id": 0}).to_list(None)
    for entry in sorted(entries, key=lambda e: e["collection"] != "task_templates"):
        counts = [0, 0]

        async def apply(session, entry=entry, counts=counts):
            # One transaction per entry: the restore and its mark land together, so a failure part-way leaves the
            # entry to restore again, and a second call (or a second caller) finds it marked.
            counts[0] = counts[1] = 0
            claimed = await db[ITEMS].update_one({"id": entry["id"], "restored_at": None},
                                                 {"$set": {"restored_at": now.isoformat()}}, session=session)
            if claimed.modified_count != 1:
                return   # another call restored it
            kept_id = next((c["after"] for c in entry["changes"] if c["path"] == "duplicate_of"), None)
            ours = {"duplicate_of": kept_id}
            # Each row as this merge left it, stamped with the journal's own time: a row edited since is skipped
            # (CodeRabbit on #1531), never reopened as it now stands.
            as_left = {**ours, "updated_at": entry["at"]}
            if entry["collection"] == "task_templates":
                back = await db.task_templates.update_one(
                    {"_id": entry["row_id"], "active": False, **as_left},
                    {"$set": {"active": True, "updated_at": now.isoformat()}, "$unset": {"duplicate_of": ""}}, session=session)
                tasks = [(i["id"], i["before"]) for i in entry.get("cancelled") or []]
                if back.modified_count != 1:   # gone or changed since: its tasks stay as they are
                    counts[1] += 1 + len(tasks)
                    return
                counts[0] += 1
            else:
                row = await db.tasks.find_one({"_id": entry["row_id"]}, {"_id": 0, "id": 1}, session=session)
                before = next((c["before"] for c in entry["changes"] if c["path"] == "status"), "scheduled")
                tasks = [((row or {}).get("id"), before)]
                late_of = entry.get("template_id")   # a late task: reopened only with its template there and running
            for task_id, before in tasks:
                row = await db.tasks.find_one({"id": task_id, "status": "cancelled", "cancel_reason": same_work.REASON, **as_left},
                                              {"_id": 1, "scheduled_at": 1}, session=session) if task_id else None
                checked = _now()   # read at each check, so a task that came due meanwhile (or on a retry) stays ended
                if not row or (same_work._parse(row.get("scheduled_at")) or checked) <= checked:
                    counts[1] += 1
                    continue
                if entry["collection"] == "tasks" and late_of:
                    # Written as read, just before the reopen, so a person pausing it meanwhile conflicts and this
                    # tries again (as the ending writes the kept template; CodeRabbit on #1531). A fresh merge_lock on
                    # each attempt: two late tasks of one template share `now`, and the same value twice is a no-op the
                    # database lets pass without a conflict.
                    running = await db.task_templates.update_one(
                        {"id": late_of, "barn_id": entry["barn_id"], "active": {"$ne": False}, "duplicate_of": {"$exists": False}},
                        {"$set": {"restore_checked_at": now.isoformat(), "merge_lock": uuid.uuid4().hex}}, session=session)
                    if running.matched_count != 1:
                        counts[1] += 1
                        continue
                back = await db.tasks.update_one({"_id": row["_id"], "status": "cancelled", "cancel_reason": same_work.REASON},
                                                 {"$set": {"status": before, "updated_at": now.isoformat()},
                                                  "$unset": {"cancel_reason": "", "duplicate_of": ""}}, session=session)
                counts[0] += back.modified_count
                counts[1] += 1 - back.modified_count

        await _commit(db, apply)
        restored, skipped = restored + counts[0], skipped + counts[1]
    return {"restored": restored, "skipped": skipped}


async def _move_unit(db, run: Dict[str, Any], unit: Tuple[str, ...]) -> Tuple[int, int]:
    """(rows moved, rows left) for the care plan and its instruction history, by ``preview.care_plan_decision``: the
    plan moves when the kept horse has none; the head, with its changes and review needs, moves only when the kept horse
    has neither. What moves, moves in one transaction that reads the kept horse again, so a plan or head it gains
    meanwhile keeps everything in place (journalled "left" with why). Then, if the plan came across without its head,
    the change is recorded on the kept horse (``_record_care_plan_brought_across``): on every pass until it is, so a run
    stopped after the move and resumed still records it, and only once."""
    source, target, barn_id = run["source_horse_id"], run["target_horse_id"], run["barn_id"]
    decision = await preview.care_plan_decision(db, barn_id, source, target)
    followers = registry.FOLLOWS_HEAD
    done = {c: {*await _moved_ids(db, run, c), *await _left_ids(db, run, c)} for c in (*unit, *followers)}
    rows: List[Tuple[str, Any]] = []
    picked = [c for c, go in (("horse_care_profiles", decision["move_plan"]), ("care_instruction_heads", decision["move_head"])) if go]
    for collection in picked:
        for row in await db[collection].find(preview.unit_query(collection, barn_id, source), {"_id": 1}).to_list(None):
            if row["_id"] not in done[collection]:
                rows.append((collection, row["_id"]))
    if any(c == "care_instruction_heads" for c, _ in rows):
        for collection in followers:
            for row in await db[collection].find({"horse_id": source, "barn_id": barn_id}, {"_id": 1}).to_list(None):
                if row["_id"] not in done[collection]:
                    rows.append((collection, row["_id"]))
    if not rows:
        await _settle_brought_across(db, run)
        return 0, 0
    entry = {"merge_id": run["merge_id"], "barn_id": barn_id}
    if len(rows) > UNIT_MAX_ROWS:   # past what one transaction should carry: left whole, for a person
        await _journal_left(db, entry, rows, "this care history is too long to move in one step; move it by hand")
        return 0, len(rows)

    async def apply(session):
        def kept_has(collection):
            return db[collection].find_one(preview.unit_query(collection, barn_id, target), {"_id": 1}, session=session)
        if decision["move_plan"] and await kept_has("horse_care_profiles"):
            raise _Stays("the kept horse gained its own care plan while this one moved")
        if decision["move_head"] and (await kept_has("care_instruction_heads") or await kept_has("horse_care_profiles")):
            raise _Stays("the kept horse gained its own care plan or instruction history while this one moved")
        # One update per collection and one journal write, so even a long history is a handful of operations.
        by_collection: Dict[str, List[Any]] = {}
        for collection, row_id in rows:
            by_collection.setdefault(collection, []).append(row_id)
        for collection, ids in by_collection.items():
            written = await db[collection].update_many({"_id": {"$in": ids}, "horse_id": source}, {"$set": {"horse_id": target}},
                                                       session=session)
            if written.matched_count != len(ids):
                raise _Stays("part of it changed while it was moving")
        at = _now().isoformat()
        await db[ITEMS].insert_many([{**entry, "collection": collection, "row_id": row_id, "id": uuid.uuid4().hex,
                                      "state": "moved", "at": at, "changes": [{"path": "horse_id", "before": source, "after": target}]}
                                     for collection, row_id in rows], session=session)

    try:
        await _commit(db, apply)
    except _Stays as stays:
        reason = stays.reason
    except DuplicateKeyError:
        reason = "a record like it already exists on the kept horse, so this one stays whole"
    except BulkWriteError as error:   # the journal's insert_many: another worker journalled these rows first
        if not _only_duplicates(error):
            logger.exception("horse merge run %s could not move a unit %s", run["id"], unit)
            reason = "the move couldn't be completed on this record"
        else:
            reason = "another worker journalled these rows first"
    except (OperationFailure, TypeError, ValueError) as error:
        if _passing(error):
            raise
        logger.exception("horse merge run %s could not move a unit %s", run["id"], unit)
        reason = "the move couldn't be completed on this record"
    else:
        await _settle_brought_across(db, run)
        return len(rows), 0
    await _journal_left(db, entry, rows, reason)
    return 0, len(rows)


def _only_duplicates(error: BulkWriteError) -> bool:
    """A journal insert_many that failed only because another worker journalled the same rows first. A write-concern
    error (the write not confirmed, a time-limited write among them) never counts, even with no write error."""
    details = error.details or {}
    return not details.get("writeConcernErrors") and all(e.get("code") == 11000 for e in details.get("writeErrors", []))


async def _journal_left(db, entry: Dict[str, Any], rows: List[Tuple[str, Any]], reason: str) -> None:
    """Every row of a unit that stays, in one write; a row another worker journalled first is skipped."""
    at = _now().isoformat()
    try:
        await db[ITEMS].insert_many([{**entry, "collection": c, "row_id": r, "id": uuid.uuid4().hex, "state": "left",
                                      "reason": reason, "changes": [], "at": at} for c, r in rows], ordered=False)
    except BulkWriteError as error:
        if not _only_duplicates(error):
            raise


UNIT_MAX_ROWS = 20_000   # a care plan with its history beyond this is left for a person, not moved in one transaction
RECORD_TRIES = 3   # passes that may fail to record a brought-across change before the run gives it up as "left"


async def _settle_brought_across(db, run: Dict[str, Any]) -> None:
    """Record the brought-across change, retrying on later passes (raising leaves the run running); after
    ``RECORD_TRIES`` failed passes it is journalled "left" with why, so a lasting fault can't keep the run from ending."""
    row_id = f"brought_across:{run['merge_id']}"
    if await db[ITEMS].find_one({"merge_id": run["merge_id"], "collection": "care_instruction_changes", "row_id": row_id}, {"_id": 1}):
        return   # given up already
    try:
        await _record_care_plan_brought_across(db, run)
    except Exception as error:
        if isinstance(error, ConnectionFailure) or (isinstance(error, OperationFailure) and _passing(error)):
            raise   # the database having a bad moment (a failover, a timeout): tried again, not counted as a failure
        tries = await db[COLLECTION].find_one_and_update({"id": run["id"]}, {"$inc": {"record_tries": 1}},
                                                         return_document=ReturnDocument.AFTER, projection={"record_tries": 1})
        if (tries or {}).get("record_tries", 0) < RECORD_TRIES:
            raise
        logger.exception("horse merge run %s gave up recording the care plan brought across", run["id"])
        try:
            await db[ITEMS].insert_one({"merge_id": run["merge_id"], "barn_id": run["barn_id"], "collection": "care_instruction_changes",
                                        "row_id": row_id, "id": uuid.uuid4().hex, "state": "left", "changes": [], "at": _now().isoformat(),
                                        "reason": "the care plan came across, but its change for staff to review couldn't be recorded"})
        except DuplicateKeyError:
            pass


async def _record_care_plan_brought_across(db, run: Dict[str, Any]) -> None:
    """When this run brought the other profile's care plan across without its head, or with a head whose history is all
    from before the kept horse arrived in the barn (so not current there, preview.history_before_arrival), record that
    once on the kept horse as a change for its staff to review. It is urgent, with a moved head, if the newest moved
    change was urgent; otherwise if an urgent change is still in play on the other profile (urgent_change_held: its
    current change is urgent, or someone is held for an earlier one, or held with none found). Only while care-instruction reviews are on. Exactly once: a change with this merge as its source is looked for first, and the
    database refuses a second (care_instruction_reviews' cic_merge_once index) if two workers get here together.
    Raising leaves the run running, so the next pass tries again."""
    from core import care_instruction_reviews as cir
    if not cir.enabled():
        return
    merge_id, source, target = run["merge_id"], run["source_horse_id"], run["target_horse_id"]
    if not await db[ITEMS].find_one({"merge_id": merge_id, "collection": "horse_care_profiles", "state": "moved"}, {"_id": 1}):
        return
    head_moved = bool(await db[ITEMS].find_one({"merge_id": merge_id, "collection": "care_instruction_heads", "state": "moved"},
                                               {"_id": 1}))
    # The changes this run brought across, not the kept horse's own: staff may edit it between passes.
    moved = await _moved_ids(db, run, cir.CHANGES) if head_moved else []
    if head_moved and not await preview.history_before_arrival(db, run["barn_id"], target, target, moved):
        return   # it came with its history, and the moved head's current version opens the kept horse's needs
    kept = await db.horses.find_one({"id": target}, cir._HORSE_FIELDS)
    # Looked for in any barn: the kept horse may have moved barns since an earlier pass recorded it. A fast path only:
    # the unique indexes on a merge's own change (cic_merge_once, cic_merge_once_any_barn) decide, and a second record
    # they refuse is taken as recorded (the DuplicateKeyError below).
    if not kept or await db[cir.CHANGES].find_one({"horse_id": target, "source": "merge_care_plan", "source_id": merge_id},
                                                  {"_id": 1}):
        return
    plan = await db.horse_care_profiles.find_one({"horse_id": target}, {"_id": 0}) or {}
    paths = cir.material_paths({}, plan, [k for k, v in plan.items() if isinstance(v, dict) and not k.startswith("_")])
    if not paths:
        return   # only descriptive fields came across: nothing for anyone to carry out
    other = await db.horses.find_one({"id": source}, cir._HORSE_FIELDS)
    # With the head moved, the other profile's changes and their review needs are on the kept horse now, so its
    # current one is read here by its own stay, and only its own flag counts. Not yet urgent_change_held's carried
    # case (a need moved with its head): a condition on the switch (the lead, 13 Nov 2026).
    if head_moved:
        current = (await db[cir.CHANGES].find({"_id": {"$in": moved}, "horse_id": target, "barn_id": run["barn_id"],
                                               **cir._this_stay(other or {})},
                                              {"_id": 0, "urgent": 1}).sort("version", -1).limit(1).to_list(1) or [None])[0]
        urgent = bool((current or {}).get("urgent"))
    else:   # the tick's own definition (care_instruction_reviews.urgent_change_held): urgent, or still held for one.
        # Any change it returns means the tick is asked, whatever that change's own flag (its fallback is the current,
        # routine change, carried), so the brought-across change is urgent exactly when the tick would be asked.
        urgent = bool(await cir.urgent_change_held(db, other)) if other else False
    by = (run.get("started_by") or {}).get("id")
    person = await db.users.find_one({"id": by}, {"_id": 0, "id": 1, "full_name": 1}) if by else None
    try:
        await cir.record_change(db, horse=kept, actor=person or {"id": by}, source="merge_care_plan", source_id=merge_id,
                                paths=paths, reason=f"Care plan brought across from {(other or {}).get('name') or 'the merged profile'} in a merge",
                                urgent=urgent)
    except DuplicateKeyError:
        return   # another worker recorded it first


async def _left_ids(db, run: Dict[str, Any], collection: str) -> List[Any]:
    rows = await db[ITEMS].find({"merge_id": run["merge_id"], "collection": collection, "state": "left"}, {"_id": 0, "row_id": 1}).to_list(None)
    return [row["row_id"] for row in rows]


async def _meets_a_care_bound_meal(db, row_id: Any, target: str, session) -> bool:
    """This feed template and the kept horse's own for the same meal, when either follows a hay instruction: moving it
    would give the kept horse two feed tasks for one meal, one of them read as its own instruction."""
    row = await db.task_templates.find_one({"_id": row_id}, {"_id": 0, "barn_id": 1, "feed_template_id": 1,
                                                             same_work.CARE_MARKER: 1}, session=session)
    meal = (row or {}).get("feed_template_id")
    if not isinstance(meal, str):
        return False
    kept = await db.task_templates.find(
        {"barn_id": row.get("barn_id"), "feed_horse_id": target, "feed_template_id": meal},
        {"_id": 0, same_work.CARE_MARKER: 1}, session=session).to_list(5)
    return bool(kept) and (same_work.CARE_MARKER in row or any(same_work.CARE_MARKER in k for k in kept))


async def _left_whole_templates(db, run: Dict[str, Any]) -> List[str]:
    """The ids of templates left whole on the duplicate, with their tasks: too many open tasks to end (CodeRabbit on
    #1531), or a feed template that follows a hay instruction meeting the kept horse's own for that meal."""
    row_ids = [e["row_id"] for e in await db[ITEMS].find(
        {"merge_id": run["merge_id"], "collection": "task_templates", "state": "left",
         "reason": {"$in": list(same_work.LEFT_WITH_TASKS)}},
        {"_id": 0, "row_id": 1}).to_list(None)]
    rows = await db.task_templates.find({"_id": {"$in": row_ids}}, {"_id": 0, "id": 1}).to_list(None) if row_ids else []
    return [row["id"] for row in rows if row.get("id")]


async def _ended_ids(db, run: Dict[str, Any], collection: str) -> List[Any]:
    rows = await db[ITEMS].find({"merge_id": run["merge_id"], "collection": collection, "state": "ended"}, {"_id": 0, "row_id": 1}).to_list(None)
    return [row["row_id"] for row in rows]


async def _moved_ids(db, run: Dict[str, Any], collection: str) -> List[Any]:
    rows = await db[ITEMS].find({"merge_id": run["merge_id"], "collection": collection, "state": "moved"},
                                {"_id": 0, "row_id": 1}).to_list(None)
    return [row["row_id"] for row in rows]


async def moved_from(db, collection: str, row_ids: Iterable[Any], *, barn_id: Optional[str]) -> Dict[Any, List[str]]:
    """For Care's hold after a merge (design B): which profiles each of these rows was moved off, by any run, as
    {row_id: [source_horse_id, ...]}, oldest run first, so a row moved twice (S into K, then K into L) gives [S, K].
    A row no run moved is left out.

    The answer is only ever about rows in ``barn_id``, the asking row's barn. Every key asked is first resolved to a
    row of ``collection`` in that barn, by its ``_id`` or, for a string, by its ``id`` field (how a task names its
    template); a key that names no row there is left out, so a row in another barn never answers for it, whichever
    way it was asked. Nothing makes ``id`` unique across barns (tasks and task_templates have no index on it), and a
    collection may hold string ``_id``s, so neither way of asking is safe without the barn. The answer is keyed by
    each way a row was asked, so a row asked for the other way is never read as unmoved, and a row whose ``_id`` is
    its own ``id`` is answered once; a profile is named once per key, at its oldest place. Pass an ``_id`` as it is
    stored (an ObjectId, not its string); a key that can't be hashed (a list, a dict) names no row and is left out. For a collection whose rows carry no barn (horse_merge_registry's no-barn
    collections), pass ``barn_id=None``, which matches rows with no ``barn_id``. A medication request's record
    (medication_order_requests) names a barn the horse may have left; nothing asks about it here.

    Run rows are never deleted (horse_merge_registry.STAYS; no code removes them), so a journal row whose run is
    missing should not happen; it is logged and left out. Reads only; the index (collection, row_id, state) is made in
    ensure_indexes."""
    ids = list(dict.fromkeys(i for i in row_ids if isinstance(i, Hashable)))
    if not ids:
        return {}
    wanted = set(ids)
    named = [i for i in ids if isinstance(i, str)]
    names = set(named)
    ways: List[Dict[str, Any]] = [{"_id": {"$in": ids}}] + ([{"id": {"$in": named}}] if named else [])
    asked: Dict[Any, List[Any]] = {}   # journal row_id (a row in the barn) -> every key it was asked by
    for row in await db[collection].find({"barn_id": barn_id, "$or": ways}, {"_id": 1, "id": 1}).to_list(None):
        keys = asked.setdefault(row["_id"], [])
        own, field = row["_id"], row.get("id")
        # By _id for any key; by the id field only for a string asked (a missing id is None, which names no row).
        for key, was_asked in ((own, isinstance(own, Hashable) and own in wanted),
                               (field, isinstance(field, str) and field in names)):
            if was_asked and key not in keys:   # each way asked, once
                keys.append(key)
    if not asked:
        return {}
    items = await db[ITEMS].find({"collection": collection, "row_id": {"$in": list(asked)}, "state": "moved"},
                                 {"_id": 0, "merge_id": 1, "row_id": 1}).to_list(None)
    if not items:
        return {}
    runs = await db[COLLECTION].find({"id": {"$in": list({item["merge_id"] for item in items})}},
                                     {"_id": 0, "id": 1, "source_horse_id": 1, "created_at": 1}).to_list(None)
    by_merge = {run["id"]: run for run in runs}
    orphans = sorted({i["merge_id"] for i in items if i["merge_id"] not in by_merge})
    if orphans:
        logger.warning("horse merge journal: moved rows whose run is missing, read as unmoved: %s", orphans)
    out: Dict[Any, List[str]] = {}
    for item in sorted((i for i in items if i["merge_id"] in by_merge),
                       key=lambda i: (str(by_merge[i["merge_id"]].get("created_at") or ""), i["merge_id"])):
        source = by_merge[item["merge_id"]]["source_horse_id"]
        for key in asked[item["row_id"]]:
            sources = out.setdefault(key, [])
            if source not in sources:   # two rows answering one key, moved off one profile: named once
                sources.append(source)
    return out


async def moved_out_of(db, source_horse_id: str, collections: Iterable[str]) -> Dict[str, List[Any]]:
    """For Care's hold after a merge (design B): every row of these collections that any run moved off this profile,
    as {collection: [row_id, ...]}, oldest run first; each collection asked for is present, empty if none moved. The
    row ids are the rows' own ``_id``s, as the journal records them: read the rows by ``_id``, never by ``id``. Reads
    only; the runs are found by source (index on source_horse_id), their rows by the journal's own (merge_id,
    collection, row_id) index."""
    wanted = list(dict.fromkeys(collections))
    out: Dict[str, List[Any]] = {collection: [] for collection in wanted}
    if not wanted:
        return out
    runs = await db[COLLECTION].find({"source_horse_id": source_horse_id}, {"_id": 0, "id": 1, "created_at": 1}).to_list(None)
    order = {run["id"]: (str(run.get("created_at") or ""), run["id"]) for run in runs}
    if not order:
        return out
    items = await db[ITEMS].find({"merge_id": {"$in": list(order)}, "collection": {"$in": wanted}, "state": "moved"},
                                 {"_id": 0, "merge_id": 1, "collection": 1, "row_id": 1}).to_list(None)
    for item in sorted(items, key=lambda i: order[i["merge_id"]]):
        out[item["collection"]].append(item["row_id"])
    return out


async def _head_moved(db, run: Dict[str, Any]) -> bool:
    """Across passes: a head can move at the end of one and its history at the start of the next."""
    return bool(await db[ITEMS].find_one({"merge_id": run["merge_id"], "collection": "care_instruction_heads", "state": "moved"}, {"_id": 1}))


async def _one_pass(db, run: Dict[str, Any], user: Dict[str, Any], budget: int, token: str) -> Tuple[int, int, int]:
    """(rows moved, rows left, budget remaining). Each row renews the claim, so a slow pass keeps it; a lost one stops here."""
    moved = left = 0
    source, barn_id = run["source_horse_id"], run["barn_id"]
    work = [(c, registry.MOVES[c][1], registry.MOVE_SCOPES.get(c, {})) for c in _order()]
    in_units = {c for unit in registry.ONE_PER_HORSE_UNITS for c in unit}
    moved_here = {c: await _moved_ids(db, run, c) for c in registry.ONE_PER_HORSE if c not in in_units}
    held = await preview.kept_horse_holds(db, barn_id, run["target_horse_id"], moved_here)
    for collection in registry.ONE_PER_HORSE:
        if collection not in in_units and collection not in held:
            work.append((collection, ("horse_id",), {}))
    # A unit moves whole in one transaction, or stays whole (horse_merge_registry.ONE_PER_HORSE_UNITS).
    work.extend(("", unit, {"unit": True}) for unit in registry.ONE_PER_HORSE_UNITS)
    work.extend((c, ("horse_id",), {"with_head": True}) for c in registry.FOLLOWS_HEAD)
    for collection, fields, scope in work:
        if scope.get("unit"):
            if budget <= 0:
                return moved, left, 0
            if not await _reclaim(db, run["id"], token):
                return moved, left, 0
            outcome = await _move_unit(db, run, fields)
            # A unit moves whole even past the pass's budget (it is one transaction); the pass then ends.
            if outcome == (0, 0):          # nothing of it left to do here: it costs the pass nothing
                continue
            moved, left, budget = moved + outcome[0], left + outcome[1], max(budget - (outcome[0] + outcome[1]), 0)
            if budget <= 0:
                return moved, left, 0
            continue
        if scope.get("with_head") and not await _head_moved(db, run):
            continue
        query: Dict[str, Any] = {**preview.names_the_horse(fields, source), **scope.get("only", {})}
        if not scope.get("no_barn"):
            query["barn_id"] = barn_id
        skip = [*await _left_ids(db, run, collection), *await _ended_ids(db, run, collection)]   # an ended row stays put
        if skip:
            query["_id"] = {"$nin": skip}
        if collection == "tasks":   # a template left whole (too many open tasks to end) keeps its tasks with it
            whole = await _left_whole_templates(db, run)
            if whole:
                query["template_id"] = {"$nin": whole}
        if scope.get("ahead"):   # only sessions still to come, and any whose time can't be read (left for a person)
            later, unreadable = await preview.ahead(db, collection, barn_id, query, scope["ahead"], _now())
            rows = [{"_id": row_id} for row_id in [*later, *unreadable][:budget]]
        else:
            rows = await db[collection].find(query, {"_id": 1}).to_list(budget)
        for row in rows:
            if not await _reclaim(db, run["id"], token):
                return moved, left, 0
            outcome = await _move_row(db, run, collection, row["_id"], query, fields, user)
            if outcome is True:
                moved += 1
            elif outcome is False:
                left += 1
            budget -= 1
        if budget <= 0:
            return moved, left, 0
    return moved, left, budget


async def _finish(db, run: Dict[str, Any], *, token: str) -> Dict[str, Any]:
    now = _now().isoformat()
    state = ITEMS_LEFT if run.get("left") else COMPLETED
    finished: List[Optional[Dict[str, Any]]] = [None]

    async def apply(session):
        finished[0] = await db[COLLECTION].find_one_and_update(
            {"id": run["id"], "claim_token": token, "state": RUNNING}, {"$set": {"state": state, "finished_at": now, "claim_until": None, "updated_at": now}},
            return_document=ReturnDocument.AFTER, projection={"_id": 0}, session=session)
        if finished[0]:
            await db.horse_lifecycle_events.insert_one({
                "id": uuid.uuid4().hex, "barn_id": run["barn_id"], "horse_id": run["target_horse_id"], "event_type": "horse.merge_records_moved",
                "payload": {"merge_id": run["merge_id"], "moved": finished[0].get("moved"), "left": finished[0].get("left"),
                            "ended": finished[0].get("ended") or 0},
                "actor_user_id": (run.get("started_by") or {}).get("id"), "created_at": now}, session=session)

    await _commit(db, apply)
    return await _tell_people(db, finished[0]) if finished[0] else run


async def _tell_people(db, run: Dict[str, Any]) -> Dict[str, Any]:
    """The owner side and anyone leasing the horse now (founder C94). The key makes a retry tell nobody twice."""
    from core import horse_identity_requests as requests
    from core import leasee_grants
    now = _now().isoformat()
    try:
        horse = await db.horses.find_one({"id": run["target_horse_id"]}, {"_id": 0}) or {}
        people = {*await requests.owner_people(db, horse), *await leasee_grants.active_lessee_ids(db, horse)}
        await requests.tell(db, barn_id=run["barn_id"], user_ids=sorted(people), exclude=[(run.get("started_by") or {}).get("id")],
                            key=f"horse_merge:{run['id']}", event="horse_merge.completed", title=f"Records were combined for {horse.get('name') or 'your horse'}",
                            summary="A duplicate profile was merged into this horse, and its records now show here."
                                    + (" Work this horse already had was kept once, not doubled." if run.get("ended") else "")
                                    + (" A task reassigned on the merged profile was not carried over: check who the kept "
                                       "task is assigned to." if await db[ITEMS].find_one(
                                           {"merge_id": run.get("merge_id"), "state": "ended",
                                            "reassignment_not_carried": True}, {"_id": 1}) else ""),
                            horse_id=run["target_horse_id"], now=now)
    except Exception:  # noqa: BLE001 - the move stands, and the sweep tries the notice again
        logger.exception("horse merge notice failed for %s", run["id"])
        return run
    await db[COLLECTION].update_one({"id": run["id"]}, {"$set": {"told_at": now}})
    return {**run, "told_at": now}


async def ensure_indexes(db) -> None:
    """Before the merge's transaction: these collections must exist by then, and one row is journalled once."""
    await db[COLLECTION].create_index([("id", 1)], unique=True, name="horse_merge_runs_id")
    await db[COLLECTION].create_index([("state", 1), ("claim_until", 1)], name="horse_merge_runs_open")
    await db[COLLECTION].create_index([("target_horse_id", 1), ("created_at", -1)], name="horse_merge_runs_target")
    await db[ITEMS].create_index([("merge_id", 1), ("collection", 1), ("row_id", 1)], unique=True, name="horse_merge_items_once")
    # Care's hold after a merge (moved_from, moved_out_of): rows looked up in any run, and runs by their source.
    await db[ITEMS].create_index([("collection", 1), ("row_id", 1), ("state", 1)], name="horse_merge_items_moved")
    await db[COLLECTION].create_index([("source_horse_id", 1)], name="horse_merge_runs_source")


async def advance(db, run_id: str) -> Optional[Dict[str, Any]]:
    """One bounded pass. Whoever holds the claim works; anyone else reads where it stands."""
    now = _now()
    token = uuid.uuid4().hex
    run = await db[COLLECTION].find_one_and_update(
        {"id": run_id, "state": RUNNING, "$or": [{"claim_until": None}, {"claim_until": {"$lte": now.isoformat()}}]},
        {"$set": {"claim_token": token, "claim_until": (now + timedelta(seconds=CLAIM_SECONDS)).isoformat(), "updated_at": now.isoformat()}},
        return_document=ReturnDocument.AFTER, projection={"_id": 0})
    if not run:
        return await db[COLLECTION].find_one({"id": run_id}, {"_id": 0})
    actor = {**(run.get("started_by") or {}), "barn_id": run["barn_id"]}
    try:
        moved, left, remaining = await _one_pass(db, run, actor, PASS_SIZE, token)
    finally:
        run = await _settle(db, run, token)
    if remaining > 0 and moved == 0 and left == 0:   # a whole pass with nothing to do: finished
        run = await _finish(db, {**run, "claim_token": token}, token=token) if await _reclaim(db, run_id, token) else run
    return run


async def _settle(db, run: Dict[str, Any], token: str) -> Dict[str, Any]:
    """The journal is the count, so a pass that died part-way loses neither a moved row nor one left for a person."""
    counts = {state: await db[ITEMS].count_documents({"merge_id": run["merge_id"], "state": state}) for state in ("moved", "left", "ended")}
    return await db[COLLECTION].find_one_and_update({"id": run["id"], "claim_token": token}, {"$set": {**counts, "claim_until": None}},
                                                    return_document=ReturnDocument.AFTER, projection={"_id": 0}) or run


async def _reclaim(db, run_id: str, token: str) -> bool:
    result = await db[COLLECTION].update_one({"id": run_id, "state": RUNNING, "claim_token": token}, {"$set": {"claim_until": (_now() + timedelta(seconds=CLAIM_SECONDS)).isoformat()}})
    return result.matched_count == 1


AFTER_FINISH_HOURS = 24   # how long after a run finishes the sweep still looks for its ended templates' late occurrences


async def _after_finish(db) -> int:
    """The materializer can read a template before this merge paused it and insert after the run's last pass: such an
    occurrence would sit on the merged profile, open, under a paused template (the lead's review of #1531, 17 Nov
    2026). For runs finished in the last day, each open occurrence of a template the run ended, still on the merged
    profile, goes through the move's own row step: it ends with its template (journalled, so restore reopens it), or,
    touched by a person, moves with the horse. The run's counts are taken again from the journal."""
    since = (_now() - timedelta(hours=AFTER_FINISH_HOURS)).isoformat()
    caught = 0
    fields = registry.MOVES["tasks"][1]
    # Every run in the window, oldest first: one finished in the last day is few, and a burst must not hide a later one
    # behind runs that need nothing (CodeRabbit on #1567).
    async for run in db[COLLECTION].find({"state": {"$in": [COMPLETED, ITEMS_LEFT]}, "finished_at": {"$gte": since}},
                                         {"_id": 0}).sort("finished_at", 1):
        ended = await _ended_templates(db, run)
        if not ended:
            continue
        # Open, scheduled or already started (a started one moves as open work; a finished one stays as evidence).
        query = {**preview.names_the_horse(fields, run["source_horse_id"]), "barn_id": run["barn_id"],
                 "template_id": {"$in": list(ended)}, "status": {"$in": list(same_work.OPEN_TASK)}}
        skip = [*await _left_ids(db, run, "tasks"), *await _ended_ids(db, run, "tasks")]
        if skip:
            query["_id"] = {"$nin": skip}
        actor = {**(run.get("started_by") or {}), "barn_id": run["barn_id"]}
        rows = await db.tasks.find(query, {"_id": 1}).to_list(PASS_SIZE)
        for row in rows:
            try:
                if await _move_row(db, run, "tasks", row["_id"], query, fields, actor) is not None:
                    caught += 1
            except Exception:  # noqa: BLE001 - the next sweep tries again
                logger.exception("horse merge run %s: a late occurrence could not be settled", run["id"])
        # Taken again every time, not only when rows were settled now: a count write that failed after its row
        # committed is put right on the next sweep. The state follows _finish's rule.
        counts = {state: await db[ITEMS].count_documents({"merge_id": run["merge_id"], "state": state})
                  for state in ("moved", "left", "ended")}
        state = ITEMS_LEFT if counts["left"] else COMPLETED
        if any(run.get(k) != v for k, v in counts.items()) or run.get("state") != state:
            await db[COLLECTION].update_one({"id": run["id"], "state": {"$in": [COMPLETED, ITEMS_LEFT]}},
                                            {"$set": {**counts, "state": state}})
    return caught


async def sweep(db) -> Dict[str, int]:
    """Runs left running with no live claim, so a move finishes with nobody watching, and notices that didn't go."""
    failed = 0
    rows = await db[COLLECTION].find({"state": RUNNING, "$or": [{"claim_until": None}, {"claim_until": {"$lte": _now().isoformat()}}]},
                                     {"_id": 0, "id": 1}).sort("updated_at", 1).to_list(20)   # longest waiting first, so a stuck one can't hold the rest back
    for row in rows:
        try:
            await advance(db, row["id"])
        except Exception:  # noqa: BLE001 - it stays running and is tried again
            logger.exception("horse merge run %s stopped", row["id"])
            failed += 1
    untold = await db[COLLECTION].find({"state": {"$in": [COMPLETED, ITEMS_LEFT]}, "told_at": None}, {"_id": 0}).to_list(20)
    for run in untold:
        if not (await _tell_people(db, run)).get("told_at"):
            failed += 1
    for collection, keyed in registry.KEYED_BY_HORSE.items():   # a keyed close whose notice was lost (or held while off)
        for row in await db[collection].find({keyed["untold"]: False}, {"_id": 0, "id": 1}).to_list(20):
            await _tell_closed(db, keyed, row.get("id"))
    try:
        if await _after_finish(db):
            logger.info("horse merge sweep settled late occurrences of ended templates")
    except Exception:  # noqa: BLE001 - tried again on the next sweep
        logger.exception("horse merge sweep: late occurrences of ended templates could not be read")
        failed += 1
    return {"runs": len(rows), "failed": failed}
