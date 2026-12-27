"""Version-specific review of material care-instruction changes (FF-08-R005).

With ``CARE_INSTRUCTION_REVIEWS_ENABLED`` on, a material change to a horse's
staff-facing instructions asks each worker who carries out that horse's care
to review the new version, one need per worker per version (lead rulings of
3 Nov 2026):

- Material: any staff-executed care-profile field that changes, through the
  reasoned care-plan change or the care-profile edit (both call
  ``material_paths``, so the two cannot drift), and starting or ending stall
  rest. ``NOT_MATERIAL`` lists the descriptive fields that are not
  instructions; anything else, including a field added later, is material.
- Who: the assignee of each open task for the horse due in the next
  ``WINDOW_DAYS`` days, and the current staff holding a role such a task is
  assigned to; never the person who made the change. For a change from one of
  ``UNASSIGNED_COUNTS_AS_EVERYONES``, a task assigned to nobody counts as the
  work of all the barn's current staff, and so does one the change took off
  the plan, or of the person it was assigned to. Someone assigned later
  is given the open need the next time it is read; someone no longer on
  those tasks before reviewing has their need closed as ``unassigned``, never
  as reviewed. An urgent change is the exception for the hold (below): it
  follows its worker for the whole stay, need or no need.
- One need per version: a newer change supersedes every open need for the
  horse, and a review names the version it read. Reviewing a version that is
  no longer current is refused (409 ``instruction_version_superseded``).
- Nothing else closes a need. A shift handoff review, a task completion, a
  missed-care or community-help acknowledgement never touch this table.
- What is shown: every change since the worker last reviewed this horse, so
  a change superseded before they read it is never lost from view; the
  review keeps a digest of all of it.
- Scope: everything is kept per horse and barn, so a horse that moves
  starts with no history in its new barn, and its old barn's open needs
  close as ``unassigned`` when next read. A custodian the owner removed from
  the horse (FD-2026-09-09-27) is never asked, told or shown anything.
- In-app only. Each need sends its worker one inbox notice. A change its
  editor marks urgent also goes, in-app, to the barn's current management
  (``barn_scope.BARN_MANAGEMENT_ROLES``). No SMS (FD-53 is not active) and no
  response time is promised. Reviewing grants nothing.
- Founder, C65 (3 Nov 2026, recommendation (c)), widened by the lead's
  whole-stay rule (ruling (b), 15 Nov 2026): a worker owed an urgent change
  on a horse in its current stay (``_unread_urgent``: an urgent need of
  theirs, open, superseded or closed as ``unassigned``, that they reviewed
  neither at its version nor later, while they are current staff here)
  cannot record that horse's tasks as done or partly done
  (``require_reviewed``, 409 ``instruction_review_required``), whether or not
  they have a need for the current version and wherever their task falls
  due; recording a task not done, refused or as an issue stays open to them.
  A routine need never blocks. Their list (``mine``) shows every horse that
  holds them, and the block lifts only when they review its current version;
  nobody else's review lifts it. A routine change that supersedes an urgent
  one the worker had not reviewed keeps the worker's new need urgent
  (``urgent_carried``): the newest version still contains the urgent change
  they have not read.

Off, nothing here is written and the routes are not mounted.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, OperationFailure

ENV = "CARE_INSTRUCTION_REVIEWS_ENABLED"
HEADS = "care_instruction_heads"
CHANGES = "care_instruction_changes"
REVIEWS = "care_instruction_reviews"
NOTICE_CATEGORY = "care_instruction_review"
WINDOW_DAYS = 7
OPEN_TASK_STATUSES = ("scheduled", "due", "overdue", "in_progress")
# A task its worker recorded (done, skipped, refused...) keeps them on the horse for a day, so recording an outcome
# never closes their need as unassigned; a cancelled or reassigned task does.
RECORDED_TASK_STATUSES = ("completed", "skipped")
RECORDED_GRACE = timedelta(days=1)
OPEN, REVIEWED, SUPERSEDED, UNASSIGNED = "open", "reviewed", "superseded", "unassigned"
# FF-06-R005 on these reviews (the lead, 12 Nov 2026). A merged profile keeps working while a task on it can still be
# completed (merge moves off): needs open, reopen, carry and hold there as on any horse, and reviewing one is its
# ending. A need closed as unassigned on a merged profile records closed_reason "profile_merged" once its worker has
# no task left on it and none still worked that a merge moved off it (design B, below) (a superseded or fenced close
# does not); no read shows the label yet. A review with nothing to review there sends the person to the kept horse.
PROFILE_MERGED = "profile_merged"
MERGED_NOTHING_TO_REVIEW = "there is nothing to review here"
# Outcomes that say the care was done; a need for an urgent version blocks only these (C65).
COMPLETING_OUTCOMES = frozenset({"done", "partial"})
# The hold's refusal, one sentence true in every case (the lead, 15 Nov 2026): the task held may be one whose own
# instructions did not change (an urgent feeding change holds that horse's farrier task), or work moved to the kept
# horse. It names no horse. Turnout's held line prints the same sentence (frontend/src/lib/instructionReviews.js
# HOLD_SENTENCE, pinned to this one by a test). Today and the engine task pages say "Care instructions for {horse}
# changed urgently...", which names the horse whose instructions did change and is true too.
HOLD_MESSAGE = "An urgent care change you have not reviewed yet covers this task. Review it before you mark the task done."
# The same hold met by recording a dose given (Health Care Logs, the legacy medication-log routes): true whichever horse
# held it, including a name that matched no horse (the lead, 15 Nov 2026).
DOSE_HOLD_MESSAGE = "You have an urgent care change you haven't reviewed yet. Review it before you record a dose as given."
SOURCES = ("care_plan_change", "care_profile_edit", "stall_rest_started", "stall_rest_ended", "turnout_request",
           "stall_rest_restrictions",   # FF-10-R007: a revised stall-rest restriction
           "hay_instruction",           # FF-08-R003: a versioned hay instruction set, changed or ended (record_once)
           "merge_care_plan")           # a merge brought a care plan across without a history current here (core/horse_merge_run)
# The sources whose changes ask all of the barn's current staff while one of the horse's tasks is assigned to nobody. A
# hay instruction's feedings always are, unless someone assigns them. Any other change asks nobody about such a task.
UNASSIGNED_COUNTS_AS_EVERYONES = frozenset({"hay_instruction"})
# Whether an ordinary change from one of those does so, or only an urgent one.
UNASSIGNED_ASKS_ON_EVERY_SAVE = True
# Descriptive care-profile fields that are not instructions anyone carries out.
NOT_MATERIAL: Mapping[str, frozenset] = {
    "riding_training": frozenset({"discipline", "current_level", "goals_short_term", "goals_long_term",
                                  "competition_goals"}),
}
MAX_HORSES_PER_READ = 100
_log = logging.getLogger(__name__)
_indexed: set = set()   # database names whose indexes this process has made


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _refuse(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message, **extra})


async def _ensure_indexes(db) -> None:
    name = getattr(db, "name", None)
    if name in _indexed:
        return
    await db[HEADS].create_index([("horse_id", 1), ("barn_id", 1)], unique=True, name="cih_horse_barn_unique")
    # One brought-across change per merge, whatever the workers do: a second insert fails (core/horse_merge_run).
    await db[CHANGES].create_index([("horse_id", 1), ("barn_id", 1), ("source_id", 1)], unique=True, name="cic_merge_once",
                                   partialFilterExpression={"source": "merge_care_plan"})
    # And across barns: a kept horse that moves barns between two workers' reads gets one, not one in each. A backstop
    # only (the merge looks in any barn first), so a store that can't build it (two such changes already sharing a
    # merge) is logged and never stops a care-instruction write.
    try:
        await db[CHANGES].create_index([("source_id", 1)], unique=True, name="cic_merge_once_any_barn",
                                       partialFilterExpression={"source": "merge_care_plan"})
    except OperationFailure:
        _log.warning("care_instruction_reviews: cic_merge_once_any_barn not built", exc_info=True)
    # One change per save of a hay instruction, however often it is tried (record_once).
    await db[CHANGES].create_index([("source", 1), ("source_id", 1)], unique=True, name="cic_hay_save_once",
                                   partialFilterExpression={"source": "hay_instruction"})
    await db[CHANGES].create_index([("horse_id", 1), ("barn_id", 1), ("version", 1)], unique=True,
                                   name="cic_horse_barn_version_unique")
    await db[REVIEWS].create_index([("horse_id", 1), ("barn_id", 1), ("worker_id", 1), ("version", 1)], unique=True,
                                   name="cir_horse_barn_worker_version_unique")
    await db[REVIEWS].create_index([("worker_id", 1), ("barn_id", 1), ("status", 1)], name="cir_worker_barn_status")
    # urgent_horses_of reads which horses in a barn have an urgent change (the lead, on #1509).
    await db[CHANGES].create_index([("barn_id", 1), ("urgent", 1), ("horse_id", 1)], name="cic_barn_urgent_horse")
    _indexed.add(name)


# ---------------- what is material ----------------

def material_paths(before: Optional[Mapping[str, Any]], after: Optional[Mapping[str, Any]],
                   sections: Iterable[str]) -> List[str]:
    """The ``section.field`` paths a care-profile write changed that someone carries out. The one test both
    profile writers use: a field resent with its old value, or a descriptive field, is not a change to review."""
    before, after = before or {}, after or {}
    out = []
    for section in sorted(set(sections)):
        old, new = before.get(section) or {}, after.get(section) or {}
        if not isinstance(old, Mapping) or not isinstance(new, Mapping):
            old, new = {"": old}, {"": new}
        skip = NOT_MATERIAL.get(section, frozenset())
        for key in sorted(set(old) | set(new), key=str):
            # ledger_had: the C72 "Care Ledger had" note (core/care_ledger_turnout), barn management's, not an instruction
            if not isinstance(key, str) or key.startswith("_") or key in skip or key == "ledger_had":
                continue
            if old.get(key) != new.get(key):
                out.append(f"{section}.{key}" if key else section)
    return out


def profile_after(existing: Optional[Mapping[str, Any]], sets: Mapping[str, Any]) -> Dict[str, Any]:
    """The profile as a ``$set`` of whole sections (``section``) or fields (``section.field``) leaves it: computed
    from the profile the write was checked against, not re-read, so another writer's change is never counted."""
    after = {k: (dict(v) if isinstance(v, Mapping) else v) for k, v in (existing or {}).items()}
    for path, value in sets.items():
        section, _, field = path.partition(".")
        if field:
            body = after.get(section)
            after[section] = {**(body if isinstance(body, Mapping) else {}), field: value}
        else:
            after[section] = value
    return after


# ---------------- who must review ----------------

def _worked(now: datetime) -> Dict[str, Any]:
    """Tasks that make someone the horse's worker: open and due within the window, or recorded in the last day
    (scheduled then, or recorded then, so an overdue task done late still counts)."""
    horizon = (now + timedelta(days=WINDOW_DAYS)).isoformat()
    return {"scheduled_at": {"$lte": horizon},
            "$or": [{"status": {"$in": list(OPEN_TASK_STATUSES)}},
                    {"status": {"$in": list(RECORDED_TASK_STATUSES)},
                     "$or": [{"scheduled_at": {"$gte": (now - RECORDED_GRACE).isoformat()}},
                             {"updated_at": {"$gte": (now - RECORDED_GRACE).isoformat()}}]}]}


def _removed(horse: Mapping[str, Any]) -> set:
    from core.horse_documents import owner_user_ids
    from core.horse_scope import REMOVED_FIELD
    return set(horse.get(REMOVED_FIELD) or []) - set(owner_user_ids(horse))


async def _current_people(db, barn_id: str, ids: List[str], roles: Iterable[str], *, session=None) -> List[str]:
    """Of these ids, the current members of the barn whose role here is one of ``roles``. ``session``: read inside the
    caller's transaction. A failed read raises: never read as "nobody"."""
    from core.facility_maintenance import barn_principals
    allowed = set(roles)
    current = await barn_principals(db, barn_id, ids, **({"session": session} if session is not None else {}))
    return [uid for uid in dict.fromkeys(ids) if (current.get(uid) or {}).get("role") in allowed]


async def _role_holders(db, barn_id: str, roles: List[str]) -> List[str]:
    """Current members holding one of ``roles`` in this barn, by home barn or an active second-barn membership."""
    if not roles:
        return []
    from core.facility_maintenance import MEMBERSHIPS
    ids = [r["id"] for r in await db.users.find({"barn_id": barn_id, "role": {"$in": roles}},
                                                {"_id": 0, "id": 1}).to_list(500) if r.get("id")]
    async for m in db[MEMBERSHIPS].find(
            {"membership_status": "active", "account_type": "facility", "source": {"$ne": "users_mirror"},
             "role": {"$in": roles}, "$or": [{"barn_id": barn_id}, {"account_id": barn_id}]},
            {"_id": 0, "user_id": 1}).limit(500):
        if isinstance(m.get("user_id"), str):
            ids.append(m["user_id"])
    return await _current_people(db, barn_id, ids, roles)


# ---------------- design B: work a merge moved off a profile still follows its change ----------------
# The lead's ruling of 13 Nov 2026. With HLC_FEATURES=merge_moves_records on, a merge moves a profile's open tasks
# and its task templates to the kept horse, journalled by core/horse_merge_run. A task moved off profile S, or an
# occurrence of a template moved off S, is still S's work: its worker is asked to review S's current change and held
# on S's urgent one, as on a task of S's own. The hold follows the journal, not the merge switch (the lead, 14 Nov
# 2026): with reviews on, these lookups read it whatever HLC_FEATURES says, so turning merge moves off after a merge
# ran never releases anyone held on work that already moved. A journal with nothing in it changes nothing.

MOVED_WORK = ("tasks", "task_templates")
TASKS_TENANT = "default"   # the task engine's one tenant (task_engine.DEFAULT_TENANT_ID); every tasks index leads with it


def _still_worked(now: datetime) -> Dict[str, Any]:
    """A task moved off a profile keeps its worker on that profile while it is open, at any due date (a worker due in
    ten days is asked now), or recorded in the last day, as ``_worked`` keeps one on the horse's own tasks. With no
    horizon here, "recorded in the last day" is bounded both ways: a task due in three weeks and skipped today
    keeps them a day, not three weeks."""
    since, now_iso = (now - RECORDED_GRACE).isoformat(), now.isoformat()
    return {"$or": [{"status": {"$in": list(OPEN_TASK_STATUSES)}},
                    {"status": {"$in": list(RECORDED_TASK_STATUSES)},
                     "$or": [{"scheduled_at": {"$gte": since, "$lte": now_iso}},
                             {"updated_at": {"$gte": since, "$lte": now_iso}}]}]}


async def sources_of(db, barn_id: str, rows: Iterable[Mapping[str, Any]], collection: str = "tasks") -> Dict[str, List[str]]:
    """{source profile id: [row id, ...]}: the merged profiles each of these rows (as stored, with ``_id``) came from,
    by its own move or, for a task, its template's. ``barn_id`` is the rows' barn."""
    from core import horse_merge_run as journal
    rows = [r for r in rows if r.get("_id") is not None]
    out: Dict[str, List[str]] = {}

    def add(sources: Iterable[str], row: Mapping[str, Any]) -> None:
        for source in sources:
            named = out.setdefault(source, [])
            if row.get("id") not in named:
                named.append(row.get("id"))

    own = await journal.moved_from(db, collection, [r["_id"] for r in rows], barn_id=barn_id) if rows else {}
    templates: Dict[str, List[str]] = {}
    if collection == "tasks":
        names = [r["template_id"] for r in rows if isinstance(r.get("template_id"), str) and r["template_id"]]
        templates = await journal.moved_from(db, "task_templates", names, barn_id=barn_id) if names else {}
    for row in rows:
        add(own.get(row["_id"], []), row)
        add(templates.get(row.get("template_id"), []) if isinstance(row.get("template_id"), str) else [], row)
    return out


async def _moved_work(db, horse: Mapping[str, Any], now: datetime) -> Optional[Dict[str, Any]]:
    """The query for the tasks in the horse's barn that came from this merged profile and are still worked: moved off
    it, or an occurrence of a template moved off it, read by the journal's own ``_id``s. None when nothing moved."""
    from core import horse_merge_run as journal
    barn_id = horse["barn_id"]
    moved = await journal.moved_out_of(db, horse["id"], MOVED_WORK)
    clauses: List[Dict[str, Any]] = []
    if moved["tasks"]:
        clauses.append({"_id": {"$in": moved["tasks"]}})
    if moved["task_templates"]:
        names = [t["id"] for t in await db.task_templates.find(
            {"_id": {"$in": moved["task_templates"]}, "barn_id": barn_id}, {"_id": 0, "id": 1}).to_list(None)
                 if isinstance(t.get("id"), str) and t["id"]]
        if names:
            clauses.append({"template_id": {"$in": names}})
    if not clauses:
        return None
    return {"tenant_id": TASKS_TENANT, "barn_id": barn_id, "$and": [{"$or": clauses}, _still_worked(now)],
            "archived_at": {"$exists": False}}


async def _my_moved_work(db, barn_id: str, who: List[Dict[str, Any]], now: datetime) -> Dict[str, List[str]]:
    """{merged profile: [task id, ...]}: this worker's tasks (theirs, or their role's) still worked that came from a
    profile merged in this barn. Looked up from the journal's side, never from a capped read of the worker's own
    tasks, so no number of other tasks can push one out; and in one pass for every merged profile in the barn (a runs
    read on the source index, a journal read, a templates read and a tasks read), however many there are, since the
    worker's list is read on every focus. The runs and journal rows are read with the filters moved_out_of uses
    (core/horse_merge_run, its own collections, read only). A chain names each profile it came from."""
    from core import horse_merge_run as journal
    merged = [h["id"] for h in await db.horses.find({"barn_id": barn_id, "lifecycle_state": "merged"},
                                                     {"_id": 0, "id": 1}).to_list(None) if isinstance(h.get("id"), str)]
    if not merged:
        return {}
    runs = {r["id"]: r["source_horse_id"] for r in await db[journal.COLLECTION].find(
        {"source_horse_id": {"$in": merged}}, {"_id": 0, "id": 1, "source_horse_id": 1}).to_list(None)}
    if not runs:
        return {}
    moved_tasks: Dict[Any, set] = {}
    moved_templates: Dict[Any, set] = {}
    for item in await db[journal.ITEMS].find(
            {"merge_id": {"$in": list(runs)}, "collection": {"$in": list(MOVED_WORK)}, "state": "moved"},
            {"_id": 0, "merge_id": 1, "collection": 1, "row_id": 1}).to_list(None):
        into = moved_tasks if item["collection"] == "tasks" else moved_templates
        into.setdefault(item["row_id"], set()).add(runs[item["merge_id"]])
    by_name: Dict[str, set] = {}
    if moved_templates:
        for t in await db.task_templates.find({"_id": {"$in": list(moved_templates)}, "barn_id": barn_id},
                                              {"_id": 1, "id": 1}).to_list(None):
            if isinstance(t.get("id"), str) and t["id"]:
                by_name.setdefault(t["id"], set()).update(moved_templates[t["_id"]])
    clauses: List[Dict[str, Any]] = []
    if moved_tasks:
        clauses.append({"_id": {"$in": list(moved_tasks)}})
    if by_name:
        clauses.append({"template_id": {"$in": sorted(by_name)}})
    if not clauses:
        return {}
    out: Dict[str, set] = {}
    async for t in db.tasks.find({"tenant_id": TASKS_TENANT, "barn_id": barn_id, "archived_at": {"$exists": False},
                                  "$and": [{"$or": clauses}, _still_worked(now), {"$or": who}]},
                                 {"_id": 1, "id": 1, "template_id": 1}):
        if not isinstance(t.get("id"), str):
            continue
        for source in moved_tasks.get(t["_id"], set()) | by_name.get(t.get("template_id"), set()):
            out.setdefault(source, set()).add(t["id"])
    return {source: sorted(ids) for source, ids in out.items()}


async def _asks_everyone(db, horse: Mapping[str, Any], change: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """The newest change of the horse's current stay, up to ``change``, from one of ``UNASSIGNED_COUNTS_AS_EVERYONES``:
    ``change`` itself, or an earlier one that it superseded. None when there is none."""
    if not change or change.get("source") in UNASSIGNED_COUNTS_AS_EVERYONES:
        return dict(change) if change else None
    rows = await db[CHANGES].find(
        {**_scope(horse), **_this_stay(horse), "source": {"$in": sorted(UNASSIGNED_COUNTS_AS_EVERYONES)},
         "version": {"$lt": change["version"]}}, {"_id": 0}).sort("version", -1).limit(1).to_list(1)
    return rows[0] if rows else None


async def _unread_everyones(db, barn_id: str, worker_id: Any) -> List[str]:
    """The horses in this barn with a change from one of ``UNASSIGNED_COUNTS_AS_EVERYONES``, not made by this worker,
    that they have not reviewed at its version or later: it may ask them though no task names them (``settle``
    decides)."""
    async def latest(collection: str, query: Mapping[str, Any]) -> Dict[str, int]:
        return {r["_id"]: r["version"] for r in await db[collection].aggregate([
            {"$match": {"barn_id": barn_id, **query}},
            {"$group": {"_id": "$horse_id", "version": {"$max": "$version"}}}]).to_list(None)}
    changed = await latest(CHANGES, {"source": {"$in": sorted(UNASSIGNED_COUNTS_AS_EVERYONES)},
                                     "created_by": {"$ne": worker_id}})
    read = await latest(REVIEWS, {"worker_id": worker_id, "status": REVIEWED}) if changed else {}
    return sorted(h for h, version in changed.items() if isinstance(h, str) and read.get(h, 0) < version)


async def affected_workers(db, horse: Mapping[str, Any], now: Optional[datetime] = None,
                           change: Optional[Mapping[str, Any]] = None) -> List[str]:
    """Current staff of the horse's barn on its open tasks due within the window: each task's assignee, and the
    current holders of a role a task is assigned to. On a merged profile, also those on work a merge moved off it
    (design B), at any due date. A suspended or departed person, or a custodian the owner removed from the horse,
    is never asked.

    ``change``: what they are to review. When it comes from one of ``UNASSIGNED_COUNTS_AS_EVERYONES``, a feeding a hay
    change took off the plan is still its person's work, from a day before it was due (it can be recorded from a page
    opened earlier); and a task of either kind that is assigned to nobody is the work of all the barn's current staff,
    for an ordinary change only with ``UNASSIGNED_ASKS_ON_EVERY_SAVE``. A later change of another kind supersedes their
    needs, so it asks those of them again who had not read the earlier one, but for its author."""
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES
    barn_id, now = horse["barn_id"], now or _now()
    queries = [{"tenant_id": TASKS_TENANT, "linked_horse_ids": horse["id"], "barn_id": barn_id, **_worked(now),
                "archived_at": {"$exists": False}}]
    if horse.get("lifecycle_state") == "merged":
        moved = await _moved_work(db, horse, now)
        if moved:
            queries.append(moved)

    async def on_them(matching: List[Dict[str, Any]], everyone: bool) -> List[str]:
        # One pass, assignees and roles gathered in the database, not a capped read of tasks: moved work has no due-date
        # window, so a horse can have far more matching tasks than any cap, and a worker left out would be closed as
        # unassigned. Each branch leads with the tenant, as every tasks index does.
        rows = await db.tasks.aggregate([
            {"$match": matching[0] if len(matching) == 1 else {"$or": matching}},
            {"$group": {"_id": None, "people": {"$addToSet": "$assignee_user_id"},
                        "roles": {"$addToSet": "$assignee_role"},
                        "nobodys": {"$max": {"$and": [{"$eq": [{"$ifNull": [f"$assignee_{who}", None]}, None]}
                                                      for who in ("user_id", "role")]}}}},
        ]).to_list(1)
        seen = rows[0] if rows else {}
        people = sorted(p for p in seen.get("people") or [] if isinstance(p, str))
        roles = sorted(STAFF_ASSIGNMENT_TARGET_ROLES if everyone and seen.get("nobodys") else {
            r for r in seen.get("roles") or [] if isinstance(r, str) and r in STAFF_ASSIGNMENT_TARGET_ROLES})
        return (await _current_people(db, barn_id, people, STAFF_ASSIGNMENT_TARGET_ROLES)
                + await _role_holders(db, barn_id, roles))
    found = await on_them(queries, False)
    asks = await _asks_everyone(db, horse, change)
    if asks:
        from core.care_hay_change import taken_off_between
        off = taken_off_between((now - RECORDED_GRACE).isoformat(), (now + timedelta(days=WINDOW_DAYS)).isoformat())
        more = await on_them([*queries, {"tenant_id": TASKS_TENANT, "linked_horse_ids": horse["id"], "barn_id": barn_id,
                                         **off}], bool(asks.get("urgent")) or UNASSIGNED_ASKS_ON_EVERY_SAVE)
        read = set() if asks["version"] == change["version"] else {asks.get("created_by")} | set(
            await db[REVIEWS].distinct("worker_id", {**_needs_this_stay(horse), "status": REVIEWED,
                                                     "version": {"$gte": asks["version"]}}))
        found += [uid for uid in more if uid not in read]
    removed = _removed(horse)
    return [uid for uid in dict.fromkeys(found) if uid not in removed]


# ---------------- notices: in-app only ----------------

async def _notify(db, *, key: str, event: str, horse: Mapping[str, Any], recipients: Iterable[str], title: str,
                  summary: str, urgent: bool = False, missed: Optional[List[str]] = None) -> int:
    """One inbox notice per recipient and key (a retry writes nothing new). Never raises: the change it describes
    already stands, and the need is listed whether or not its notice was delivered. The review page is the
    frontend PR that follows this one; the switch stays off until it lands. ``urgent``: the change is urgent, which
    the row says for phone notifications (a review notice for an urgent change is a safety push). ``missed``: whose
    notice was not written is added to it, for a caller that tries again."""
    written, recipients = 0, list(recipients)
    left = set(recipients)
    try:
        stamp = _now().isoformat()
        from core import phone_notifications   # call time: harnesses stub core modules
        flagged = phone_notifications.flags(urgent=urgent)
        for uid in recipients:
            nid = "ntf_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{key}|{event}|{uid}").hex
            try:   # one recipient at a time: a failed notice for one never costs the rest theirs (the lead, 15 Nov)
                from core import in_app_notices  # C47: the one in-app notice writer (call time)
                await in_app_notices.insert_one(db, {
                    "_id": nid, "id": nid, "user_id": uid, "event_id": key, "barn_id": horse.get("barn_id"),
                    "event_type": f"{NOTICE_CATEGORY}.{event}", "category": NOTICE_CATEGORY,
                    "title": title[:200], "summary": summary[:200], "link": "/care/instruction-reviews",
                    "link_label": "Review the change", "task_id": None, "subject_horse_ids": [horse["id"]],
                    "occurred_at": stamp, "read_at": None, "created_at": stamp, **flagged})
                written += 1
                left.discard(uid)
            except DuplicateKeyError:
                left.discard(uid)
                continue
            except Exception:  # noqa: BLE001 - logged; the next recipient is still told
                _log.exception("Instruction review notice %s for %s to %s failed", event, key, uid)
    except Exception:  # noqa: BLE001 - logged; the need itself stands
        _log.exception("Instruction review notice %s for %s failed", event, key)
    if missed is not None:
        missed.extend(sorted(left))
    return written


async def _ask(db, horse: Mapping[str, Any], change: Mapping[str, Any], workers: Iterable[str],
               missed: Optional[List[str]] = None) -> int:
    """Tell these workers that they have this change to review, each once."""
    verb = "Urgent: care instructions changed" if change.get("urgent") else "Care instructions changed"
    return await _notify(db, key=change["id"], event="review_needed", horse=horse, recipients=workers,
                         title=f"{verb} for {horse.get('name') or 'a horse'}",
                         summary=f"Review the new version ({_paths_label(change.get('paths') or [])}).",
                         urgent=bool(change.get("urgent")), missed=missed)


def _paths_label(paths: Iterable[str]) -> str:
    sections = sorted({p.split(".", 1)[0].replace("_", " ") for p in paths})
    return ", ".join(sections) or "care instructions"


# ---------------- versions and needs ----------------

def _need_id(change_id: str, worker_id: str) -> str:
    """One worker's need for one change. Taken from the change's own id, never from the horse and version: a merge
    moves needs by rewriting their horse (core/horse_merge_run), and the profile it left can number a fresh version 1,
    so a horse-and-version id would be shared by the moved need and the new one (the lead's blocker, 14 Nov 2026)."""
    return "cir_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{change_id}|{worker_id}").hex


def _need(horse: Mapping[str, Any], change: Mapping[str, Any], worker_id: str, at: str) -> Dict[str, Any]:
    """This worker's open need for this change."""
    return {"id": _need_id(change["id"], worker_id), **_scope(horse),
            "worker_id": worker_id, "version": change["version"], "change_id": change["id"], "status": OPEN,
            "urgent": bool(change.get("urgent")), "urgent_carried": False,
            "urgent_since": change["created_at"] if change.get("urgent") else None,
            "opened_at": at, "closed_at": None,
            "reviewed_at": None, "review_digest": None, "superseded_by_version": None}


def _digest(changes: Iterable[Mapping[str, Any]]) -> str:
    keys = ("horse_id", "barn_id", "version", "source", "source_id", "paths", "reason", "urgent")
    shown = [{k: c.get(k) for k in keys} for c in changes]
    return hashlib.sha256(json.dumps(shown, sort_keys=True, default=str).encode()).hexdigest()


def _scope(horse: Mapping[str, Any]) -> Dict[str, str]:
    return {"horse_id": horse["id"], "barn_id": horse["barn_id"]}


def _this_stay(horse: Mapping[str, Any]) -> Dict[str, Any]:
    """Changes from the horse's current stay in this barn: a horse that moved away and came back
    (``core/horse_moves``) is not asked about what was changed before it left."""
    arrived = horse.get("moved_at")
    return {"created_at": {"$gte": arrived}} if isinstance(arrived, str) and arrived else {}


async def _current_change(db, horse: Mapping[str, Any], session=None) -> Optional[Dict[str, Any]]:
    """The newest recorded change for the horse in this barn during its current stay. Read from the changes, not
    the counter, so a version number taken by a writer that failed before recording it is skipped rather than
    leaving the horse stuck. ``session``: read at a transaction's snapshot (urgent_change_held)."""
    rows = await db[CHANGES].find({**_scope(horse), **_this_stay(horse)},
                                  {"_id": 0}, session=session).sort("version", -1).limit(1).to_list(1)
    return rows[0] if rows else None


def _needs_this_stay(horse: Mapping[str, Any]) -> Dict[str, Any]:
    """Needs opened in the horse's current stay (_close_earlier_stay closes only open ones, so a superseded row from
    an earlier stay would otherwise still match)."""
    arrived = horse.get("moved_at")
    return {**_scope(horse), **({"opened_at": {"$gte": arrived}} if isinstance(arrived, str) and arrived else {})}


async def urgent_horses_of(db, barn_id: str, worker_id: str) -> List[str]:
    """The horses in this barn that could hold this worker for an urgent change, for a caller that can't tell which
    horse a record is about and must fail closed (a dose whose horse name matches no horse: the lead, 15 Nov 2026):
    - every horse where they have an urgent need of any status that could still hold them (open, superseded or
      unassigned);
    - every horse with an urgent change recorded in this barn, so a worker put on its work after the change, who has
      no need there yet, is found too (CodeRabbit on #1509).
    ``require_reviewed`` settles each (so that worker is given their need) and decides which hold them now. Which
    horses, never the rows, so it is bounded by the barn's horses. Reads only."""
    if not isinstance(worker_id, str) or not worker_id:
        return []
    await _ensure_indexes(db)
    ids = set(await db[REVIEWS].distinct("horse_id", {"worker_id": worker_id, "barn_id": barn_id, "urgent": True,
                                                      "status": {"$in": [OPEN, SUPERSEDED, UNASSIGNED]}}))
    ids |= set(await db[CHANGES].distinct("horse_id", {"barn_id": barn_id, "urgent": True}))
    return sorted(h for h in ids if isinstance(h, str) and h)


async def _unread_urgent(db, horse: Mapping[str, Any], version: int, *, below: bool = False,
                         worker_id: Optional[str] = None, session=None) -> Dict[str, Optional[str]]:
    """{worker: when the urgency began}, from ``_unread_urgent_needs``: the earliest urgency of each worker's unread
    urgent needs. The one predicate for "this worker has an urgent change they have not read": the carry
    (``_carriers``), the hold (``require_reviewed``), the review (``review``) and the merge's tick
    (``urgent_change_held``) all read it."""
    out: Dict[str, Optional[str]] = {}
    for u in await _unread_urgent_needs(db, horse, version, below=below, worker_id=worker_id, session=session):
        since, prior = u.get("urgent_since"), out.get(u["worker_id"])
        out[u["worker_id"]] = min(x for x in (since, prior) if x) if (since or prior) else None
    return out


async def _unread_urgent_needs(db, horse: Mapping[str, Any], version: int, *, below: bool = False,
                               worker_id: Optional[str] = None, session=None) -> List[Dict[str, Any]]:
    """The urgent needs on this horse in its current stay, up to
    ``version`` (below it, with ``below``), that they have reviewed neither at its version nor at any later one: open
    (not yet superseded: record_change's supersede is not transactional, and after_write never raises), superseded, or
    closed as unassigned while they were off the work (the lead, 15 Nov 2026: an urgent change follows the worker for
    the whole stay, whether or not anyone read the horse meanwhile; _supersede_stale supersedes open needs only, so an
    unassigned one is never superseded), each row {worker_id, version, urgent_since}; one worker's with
    ``worker_id``. Reads only."""
    stay = _needs_this_stay(horse)
    urgent = await db[REVIEWS].find(
        {**stay, "status": {"$in": [OPEN, SUPERSEDED, UNASSIGNED]}, "urgent": True,
         "version": {"$lt" if below else "$lte": version}, **({"worker_id": worker_id} if worker_id else {})},
        {"_id": 0, "worker_id": 1, "version": 1, "urgent_since": 1}, session=session).to_list(None)
    if not urgent:
        return []
    reviewed: Dict[str, int] = {}
    for r in await db[REVIEWS].find(
            {**stay, "status": REVIEWED, "worker_id": {"$in": sorted({u["worker_id"] for u in urgent})}},
            {"_id": 0, "worker_id": 1, "version": 1}, session=session).to_list(None):
        reviewed[r["worker_id"]] = max(reviewed.get(r["worker_id"], 0), r["version"])
    unread = [u for u in urgent if reviewed.get(u["worker_id"], 0) < u["version"]]
    if not unread:
        return []
    # Only while the worker is current staff of the horse's barn, by affected_workers' own rule (_current_people,
    # then never a custodian the owner removed): someone who left, was suspended or removed is never brought back to
    # be held, so they keep no merge asking (the lead, 15 Nov 2026). Someone merely off the horse's work still counts,
    # and someone who rejoins counts again: the rows stay, this only reads. Read at the caller's snapshot; a failed
    # read raises, and the hold stands.
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES
    staff = set(await _current_people(db, horse["barn_id"], sorted({u["worker_id"] for u in unread}),
                                      STAFF_ASSIGNMENT_TARGET_ROLES, session=session))
    removed = _removed(horse)
    return [u for u in unread if u["worker_id"] in staff and u["worker_id"] not in removed]


async def _unread_urgent_workers(db, horse: Mapping[str, Any], version: int, session=None) -> List[str]:
    """Workers Care would hold for an urgent change on this horse in its current stay, now or at the next settle
    (``_unread_urgent`` up to ``version``, the current one). True of the next settle since the carry reads the same
    predicate. Reads only."""
    return sorted(await _unread_urgent(db, horse, version, session=session))


async def urgent_change_held(db, horse: Mapping[str, Any], session=None) -> Optional[Dict[str, Any]]:
    """The urgent change Care is still asking about on this horse in its current stay, or None. Reads only (it never
    settles), with ``session`` when given, so a caller inside a transaction reads it at that transaction's snapshot.

    - The current change (``_current_change``'s rule: the newest version in the horse's barn during its stay) when it
      is itself urgent: returned with ``carried`` False.
    - Otherwise, while Care would hold anyone for an urgent change there, now or as soon as they are back on its work
      (``_unread_urgent_workers``: an urgent need up to the current version, open, superseded or closed as
      unassigned, that its worker, still current staff here, never reviewed at its version or later; the lead's wider
      rule, 13 and 15 Nov 2026), the newest change of the stay that was
      itself urgent, returned with ``carried`` True because a later change followed it; the current change, carried,
      when none is found, so it is never None while someone is held.

    The one definition for anyone outside this module who must know whether Care is still holding people for an
    urgent change (a merge's tick, a care plan brought across in a merge: core/horse_merge_preview, horse_merge_run)."""
    stay = {**_scope(horse), **_this_stay(horse)}
    current = await _current_change(db, horse, session=session)
    if not current:
        return None
    if current.get("urgent"):
        return {**current, "carried": False}
    if not await _unread_urgent_workers(db, horse, current["version"], session=session):
        return None
    earlier = await db[CHANGES].find({**stay, "urgent": True, "version": {"$lt": current["version"]}}, {"_id": 0},
                                     session=session).sort("version", -1).limit(1).to_list(1)
    return {**(earlier[0] if earlier else current), "carried": True}   # (A): never None while someone is held


async def _close_earlier_stay(db, horse: Mapping[str, Any], at: str) -> None:
    """A need opened before the horse's current stay began (it left and came back) is closed as ``unassigned``:
    that stay's changes are no longer current, so it can neither be reviewed nor hold anyone."""
    arrived = horse.get("moved_at")
    if isinstance(arrived, str) and arrived:
        await db[REVIEWS].update_many({**_scope(horse), "status": OPEN, "opened_at": {"$lt": arrived}},
                                      {"$set": {"status": UNASSIGNED, "closed_at": at}})


async def settle(db, horse: Mapping[str, Any], now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """Every read and the hold start here: close an earlier stay's needs, then bring the current change's needs up
    to date. Returns the current change, or None."""
    now = now or _now()
    await _close_earlier_stay(db, horse, now.isoformat())
    change = await _current_change(db, horse)
    if change:
        await reconcile(db, horse, now=now, change=change)
    return change


async def _supersede_stale(db, horse: Mapping[str, Any], version: int, at: str) -> int:
    """Close every open need for an earlier version than ``version`` as superseded by it."""
    done = await db[REVIEWS].update_many(
        {**_scope(horse), "status": OPEN, "version": {"$lt": version}},
        {"$set": {"status": SUPERSEDED, "superseded_by_version": version, "closed_at": at}})
    return done.modified_count


async def _carriers(db, horse: Mapping[str, Any], version: int) -> Dict[str, Optional[str]]:
    """Workers with an urgent change below ``version`` they have not read, with when that urgency began: every
    open, superseded or unassigned urgent need of theirs in the stay that they reviewed neither at its version nor
    later, not only one superseded by ``version`` itself. So a worker off the horse's work for the whole of an
    intermediate version keeps the carry (the lead, 13 Nov 2026). The one predicate the merge's urgent_change_held
    reads too (``_unread_urgent``), so the two never drift."""
    return await _unread_urgent(db, horse, version, below=True)


async def _apply_carry(db, horse: Mapping[str, Any], version: int) -> None:
    """Lead-confirmed (3 Nov): a worker whose urgent need was superseded unread keeps an urgent need on the newer
    version. Applied to the open need wherever it came from (this pass, another reader's, or one opened before the
    supersede landed), so neither ordering of a reader and a writer loses the hold."""
    for uid, since in (await _carriers(db, horse, version)).items():
        need = {**_scope(horse), "worker_id": uid, "version": version, "status": OPEN}
        await db[REVIEWS].update_one({**need, "urgent": {"$ne": True}},
                                     {"$set": {"urgent": True, "urgent_carried": True, "urgent_since": since}})
        if since:   # already urgent in its own right: the hold began with the earlier unread change
            await db[REVIEWS].update_one({**need, "urgent": True, "urgent_since": {"$gt": since}},
                                         {"$set": {"urgent_since": since}})


async def _owe_everyones(db, horse: Mapping[str, Any], change: Mapping[str, Any], workers: Iterable[str],
                         at: str) -> None:
    """Give each of these workers of ``change`` a need for each change from one of ``UNASSIGNED_COUNTS_AS_EVERYONES`` it
    follows and they have none for, superseded by ``change``: they joined since, or the pass that opens its needs
    stopped. Reviewing ``change`` counts as reviewing those too, so it must show them (``_shown_changes``), and carry
    one that is urgent (``_carriers``). The newest for the same paths counts, unless ``change`` is one of those
    changes too and for the same paths; and never one that the worker made."""
    newest = await db[CHANGES].aggregate([
        {"$match": {**_scope(horse), **_this_stay(horse), "source": {"$in": sorted(UNASSIGNED_COUNTS_AS_EVERYONES)},
                    "version": {"$lt": change["version"]}}},
        {"$group": {"_id": "$paths", "version": {"$max": "$version"}}}]).to_list(None)
    again = change["paths"] if change.get("source") in UNASSIGNED_COUNTS_AS_EVERYONES else None
    versions = sorted(r["version"] for r in newest if r["_id"] != again)
    if not versions:
        return
    workers = sorted(workers)
    have = {(r["worker_id"], r["version"]) for r in await db[REVIEWS].find(
        {**_scope(horse), "version": {"$in": versions}, "worker_id": {"$in": workers}},
        {"_id": 0, "worker_id": 1, "version": 1}).to_list(None)}
    for earlier in await db[CHANGES].find({**_scope(horse), "version": {"$in": versions}}, {"_id": 0}).to_list(None):
        for uid in workers:
            if uid != earlier.get("created_by") and (uid, earlier["version"]) not in have:
                try:
                    await db[REVIEWS].insert_one({**_need(horse, earlier, uid, at), "status": SUPERSEDED,
                                                  "closed_at": at, "superseded_by_version": change["version"]})
                except DuplicateKeyError:
                    continue   # another reader gave it


async def reconcile(db, horse: Mapping[str, Any], *, now: Optional[datetime] = None,
                    change: Optional[Mapping[str, Any]] = None) -> Dict[str, int]:
    """Bring the current version's needs in line with who works the horse now: open one for each affected worker
    who has none, reopen an ``unassigned`` one for a worker who is back, and close an open one as ``unassigned``
    for a worker no longer on the horse's tasks. A reviewed need is never changed. Each move is a compare-and-set
    on the status it read, so two readers at once cannot both apply it; and once done, any open need left on an
    earlier version (one this pass opened while a newer change landed) is superseded."""
    change = change or await _current_change(db, horse)
    if not change:
        return {"opened": 0, "reopened": 0, "unassigned": 0}
    version, at = change["version"], (now or _now()).isoformat()
    workers = set(await affected_workers(db, horse, now, change))
    # Both before the carry is read, so an earlier open need counts, and one a worker never had.
    await _supersede_stale(db, horse, version, at)
    await _owe_everyones(db, horse, change, workers, at)
    carriers = await _carriers(db, horse, version)
    # The author is not asked about their own change, unless an urgent change they had not read carries into it.
    workers -= {change.get("created_by")} - set(carriers)
    rows = {r["worker_id"]: r for r in await db[REVIEWS].find(
        {**_scope(horse), "version": version}, {"_id": 0}).to_list(None)}
    opened, reopened, closed, told = 0, 0, 0, []
    merged = horse.get("lifecycle_state") == "merged"
    for uid in sorted(workers):
        row = rows.get(uid)
        if row is None:
            try:
                await db[REVIEWS].insert_one(_need(horse, change, uid, at))
                opened += 1
                told.append(uid)
            except DuplicateKeyError:
                continue   # another reader opened it
        elif row["status"] == UNASSIGNED:
            done = await db[REVIEWS].update_one({**_scope(horse), "worker_id": uid, "version": version,
                                                 "id": row["id"], "status": UNASSIGNED},
                                                {"$set": {"status": OPEN, "closed_at": None, "reopened_at": at},
                                                 # keyed on the horse this request read, not the row read
                                                 # earlier, so a label written meanwhile is dropped too when the
                                                 # horse was seen merged; never on an unmerged horse
                                                 **({"$unset": {"closed_reason": ""}} if merged else {})})
            reopened += done.modified_count
    ended = {"closed_reason": PROFILE_MERGED} if merged else {}
    for uid, row in rows.items():
        if uid not in workers and row["status"] == OPEN:
            done = await db[REVIEWS].update_one({**_scope(horse), "worker_id": uid, "version": version,
                                                 "id": row["id"], "status": OPEN},
                                                {"$set": {"status": UNASSIGNED, "closed_at": at, **ended}})
            closed += done.modified_count
    newest = await _current_change(db, horse) or change
    await _supersede_stale(db, horse, newest["version"], at)   # also one opened here while a newer change landed
    await _apply_carry(db, horse, version)
    if newest["version"] > version:
        await _apply_carry(db, horse, newest["version"])       # an urgent need superseded just now carries on
        told = []                                              # the newer change's own pass tells them
    if told:
        await _ask(db, horse, change, told)
    return {"opened": opened, "reopened": reopened, "unassigned": closed}


async def record_change(db, *, horse: Mapping[str, Any], actor: Mapping[str, Any], source: str,
                        source_id: Optional[str], paths: List[str], reason: Optional[str] = None,
                        urgent: bool = False, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """A material change has been written: take the next version for the horse in its barn, record what changed,
    supersede every open need for an earlier version, and open the new version's needs. None when nothing
    material changed. Versions come from one counter per horse and barn, so two writers never share a number."""
    if source not in SOURCES:
        raise ValueError(f"unknown instruction review source {source!r}")
    if not paths:
        return None
    await _ensure_indexes(db)
    now = now or _now()
    head = await db[HEADS].find_one_and_update(
        _scope(horse), {"$inc": {"version": 1}}, upsert=True, return_document=ReturnDocument.AFTER,
        projection={"_id": 1, "version": 1})
    version = int(head["version"])
    change = {
        # From the counter row's own _id, never the horse: a head moved in a merge keeps its _id, and the profile it
        # left starts a fresh one at version 1, so the two version 1s never share an id (or their notices' keys).
        "id": "cic_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{head['_id']}|{version}").hex,
        **_scope(horse), "version": version, "source": source,
        "source_id": source_id, "paths": sorted(paths), "reason": (reason or "")[:1000] or None,
        "urgent": bool(urgent), "created_by": actor.get("id"), "created_by_name": actor.get("full_name"),
        "created_at": now.isoformat(),
    }
    await db[CHANGES].insert_one(dict(change))
    superseded, escalated = 0, 0
    try:
        await _close_earlier_stay(db, horse, now.isoformat())   # never carried into this stay's first change
        superseded = await _supersede_stale(db, horse, version, now.isoformat())
        counts = await reconcile(db, horse, now=now, change=change)
    finally:
        # The change stands once it is recorded, so management hears of an urgent one whatever follows the record
        # raises (the lead, 15 Nov 2026); the error still goes up to after_write.
        if change["urgent"]:
            escalated = await _tell_managers(db, horse, change)
    return {"version": version, "change_id": change["id"], "superseded": superseded,
            "escalated": escalated, **counts}


async def _tell_managers(db, horse: Mapping[str, Any], change: Mapping[str, Any],
                         missed: Optional[List[str]] = None) -> int:
    """Tell barn management of an urgent change, each once (_notify), but never whoever made it."""
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    skip = _removed(horse) | {change.get("created_by")}
    managers = [u for u in await _role_holders(db, horse["barn_id"], sorted(BARN_MANAGEMENT_ROLES)) if u not in skip]
    return await _notify(db, key=change["id"], event="urgent_change", horse=horse, recipients=managers,
                         title=f"Urgent care instruction change for {horse.get('name') or 'a horse'}",
                         summary=f"{_paths_label(change['paths'])}: {(change['reason'] or 'no reason given')[:150]}",
                         missed=missed)


async def record_once(db, *, horse: Mapping[str, Any], source: str, source_id: str, **change) -> None:
    """``record_change`` for a source whose index allows one change per ``source_id``, called until it returns: it has
    then asked each of its workers, and told each who has not read it since, and management for an urgent one, once,
    whichever try got how far. A notice that was not written raises. All of it is the recorded change's own even when a
    later one has followed it: an urgent one unread carries into that (``reconcile``)."""
    made = {"source": source, "source_id": source_id}
    if not await db[CHANGES].find_one(made, {"_id": 1}):
        try:
            await record_change(db, horse=horse, source=source, source_id=source_id, **change)
        except DuplicateKeyError:   # another try recorded it meanwhile
            if not await db[CHANGES].find_one(made, {"_id": 1}):
                raise   # another index refused it, and nothing was recorded
    stored = await db[CHANGES].find_one({**made, **_scope(horse), **_this_stay(horse)}, {"_id": 0})
    if stored:
        await _close_earlier_stay(db, horse, _now().isoformat())
        await reconcile(db, horse, change=stored)
        asked = set(await db[REVIEWS].distinct("worker_id", {**_scope(horse), "change_id": stored["id"],
                                                             "status": {"$in": [OPEN, SUPERSEDED]}}))
        read = await db[REVIEWS].distinct("worker_id", {**_scope(horse), "status": REVIEWED,
                                                        "version": {"$gte": stored["version"]}})
        unread = asked.intersection(await affected_workers(db, horse, change=stored)) - set(read)
        missed: List[str] = []
        await _ask(db, horse, stored, sorted(unread), missed)
        if stored["urgent"]:
            await _tell_managers(db, horse, stored, missed)
        if missed:
            raise RuntimeError(f"{len(missed)} notices of instruction change {stored['id']} were not written")


async def after_write(db, **kwargs) -> Optional[Dict[str, Any]]:
    """``record_change`` for a writer whose own change has already landed. A failure here is logged and reported
    on the writer's response (``recorded: False``) instead of failing a change that stands."""
    if not enabled():
        return None
    try:
        out = await record_change(db, **kwargs)
        return None if out is None else {"recorded": True, **out}
    except Exception:  # noqa: BLE001 - the change stands; the gap is logged and returned
        _log.exception("Instruction review for horse %s (%s) was not recorded",
                       (kwargs.get("horse") or {}).get("id"), kwargs.get("source"))
        return {"recorded": False}


# ---------------- reads ----------------

_HORSE_FIELDS = {"_id": 0, "id": 1, "barn_id": 1, "name": 1, "removed_custodian_user_ids": 1, "moved_at": 1,
                 "owner_id": 1, "primary_owner_id": 1, "owner_user_id": 1, "secondary_owner_ids": 1, "owner_user_ids": 1,
                 "lifecycle_state": 1, "merged_into_horse_id": 1}


async def _merged_into(db, user: Mapping[str, Any], horse: Mapping[str, Any]) -> Dict[str, Any]:
    """Where a merged profile went: the kept horse's id and name, both only when the person can read it (the lead,
    15 Nov 2026); otherwise neither, and the screen says "another horse"."""
    from core.horse_scope import horse_read_filter
    kept_id = horse.get("merged_into_horse_id")
    kept = await db.horses.find_one(horse_read_filter(dict(user), {"id": kept_id}), {"_id": 0, "id": 1, "name": 1}) \
        if kept_id else None
    if not kept:
        return {"id": None, "name": None}
    name = kept.get("name")
    return {"id": kept_id, "name": name.strip() if isinstance(name, str) and name.strip() else None}


async def _nothing_to_review(db, user: Mapping[str, Any], horse: Mapping[str, Any]) -> HTTPException:
    """No review waiting for this person here. On a merged profile that answer sends them to the kept horse
    (409 ``horse_merged``); otherwise it is the 404 it has always been."""
    from core.horse_scope import refuse_merged
    await refuse_merged(db, dict(user), dict(horse), then=MERGED_NOTHING_TO_REVIEW)
    return _refuse(404, "instruction_review_not_needed", "There is no review waiting for you on this horse.")


def _horse_query(user: Mapping[str, Any], barn_id: str, extra: Mapping[str, Any]) -> Dict[str, Any]:
    from core.horse_scope import with_fence
    return with_fence({**extra, "barn_id": barn_id}, dict(user))


async def _horse(db, user: Mapping[str, Any], barn_id: str, horse_id: str) -> Dict[str, Any]:
    horse = await db.horses.find_one(_horse_query(user, barn_id, {"id": horse_id}), _HORSE_FIELDS)
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


def _require_staff(user: Mapping[str, Any]) -> None:
    from core import barn_scope
    barn_scope.require_barn_staff(dict(user))


def _change_view(change: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if not change:
        return None
    return {k: change.get(k) for k in ("id", "version", "source", "paths", "reason", "urgent", "created_by_name",
                                       "created_at")}


async def _shown_changes(db, horse: Mapping[str, Any], worker_id: str, version: int) -> List[Dict[str, Any]]:
    """What the worker reviews for ``version``: every change after the last version they reviewed on this horse
    (or after the version before their first need here), up to ``version``, newest first, at most 20; and always every
    urgent change this worker is still owed (``_unread_urgent_needs``), however far back: reviewing ``version`` clears
    them all, so they are always shown and always in the digest (the lead, 15 Nov 2026)."""
    mine_rows = await db[REVIEWS].find({**_scope(horse), "worker_id": worker_id},
                                       {"_id": 0, "version": 1, "status": 1}).to_list(None)
    reviewed = [r["version"] for r in mine_rows if r["status"] == REVIEWED and r["version"] < version]
    since = max(reviewed) if reviewed else min([r["version"] for r in mine_rows] + [version]) - 1
    shown = await db[CHANGES].find({**_scope(horse), **_this_stay(horse), "version": {"$gt": since, "$lte": version}},
                                   {"_id": 0}).sort("version", -1).to_list(20)
    owed = {u["version"] for u in await _unread_urgent_needs(db, horse, version, worker_id=worker_id)}
    missing = sorted(owed - {c["version"] for c in shown})
    if missing:
        shown += await db[CHANGES].find({**_scope(horse), **_this_stay(horse), "version": {"$in": missing}},
                                        {"_id": 0}).to_list(None)
        shown.sort(key=lambda c: c["version"], reverse=True)
    return shown


async def _my_horse_ids(db, user: Mapping[str, Any], barn_id: str, now: datetime) -> Tuple[List[str], Dict[str, List[str]]]:
    """The horses this worker works, and (design B) {merged profile: [task id, ...]} for their tasks that came from
    one. Those profiles come first, so the cap never leaves out the profile a held task names."""
    from core.facility_maintenance import barn_principal
    me = await barn_principal(db, barn_id, user.get("id"))
    who = [{"assignee_user_id": user.get("id")}]
    if me and me.get("role"):
        who.append({"assignee_role": me["role"]})
    ids: List[str] = []
    async for t in db.tasks.find(
            {"barn_id": barn_id, "$and": [_worked(now), {"$or": who}], "archived_at": {"$exists": False}},
            {"_id": 0, "linked_horse_ids": 1}).limit(1000):
        ids.extend(h for h in t.get("linked_horse_ids") or [] if isinstance(h, str))
    came_from = await _my_moved_work(db, barn_id, who, now)   # from the journal side: no cap can drop one
    return list(dict.fromkeys(list(came_from) + ids))[:MAX_HORSES_PER_READ], came_from


async def mine(db, user: Mapping[str, Any], barn_id: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The worker's open needs, after bringing each horse they work up to date (so a task assigned since the change
    shows its need now), and every horse the whole-stay rule holds them on with no open need, at its current version.
    So whatever ``require_reviewed`` refuses, this lists. A need for a horse no longer in this barn, or no longer
    theirs to see, closes as ``unassigned``."""
    _require_staff(user)
    await _ensure_indexes(db)
    now, uid = now or _now(), user.get("id")
    # Which horses the worker's open needs name, never a page of them: unreviewed routine changes pile up as open needs,
    # and a capped page could leave out the urgent one while the hold refuses on it (the lead's follow-up to #1478).
    held = [{"horse_id": h} for h in await db[REVIEWS].distinct("horse_id", {"worker_id": uid, "barn_id": barn_id,
                                                                            "status": OPEN}) if isinstance(h, str)]
    # The whole-stay rule (the lead's ruling (b), 15 Nov 2026): the hold names a worker with an unread urgent need
    # whatever its status, so the list must show those horses too, or no screen could clear the hold.
    # Which horses those rows name, never a page of the rows: old ones pile up (cleared, earlier stays, horses gone),
    # nothing prunes them, and a capped page could leave out the horse that holds them (the lead, 15 Nov 2026). The
    # horses read below are this barn's, so the list is bounded by the barn's horses.
    owed_on = await db[REVIEWS].distinct("horse_id", {"worker_id": uid, "barn_id": barn_id, "urgent": True,
                                                      "status": {"$in": [SUPERSEDED, UNASSIGNED]}})
    worked, came_from = await _my_horse_ids(db, user, barn_id, now)
    horse_ids = list(dict.fromkeys([r["horse_id"] for r in held] + worked + [h for h in owed_on if isinstance(h, str)]
                                   + await _unread_everyones(db, barn_id, uid)))
    horses = {h["id"]: h for h in await db.horses.find(_horse_query(user, barn_id, {"id": {"$in": horse_ids}}),
                                                        _HORSE_FIELDS).to_list(None)}
    gone = sorted({r["horse_id"] for r in held} - set(horses))
    if gone:
        await db[REVIEWS].update_many({"worker_id": uid, "barn_id": barn_id, "horse_id": {"$in": gone}, "status": OPEN},
                                      {"$set": {"status": UNASSIGNED, "closed_at": now.isoformat()}})
    current: Dict[str, Dict[str, Any]] = {}
    for horse in horses.values():
        change = await settle(db, horse, now)
        if change:
            current[horse["id"]] = change
    rows = await db[REVIEWS].find({"worker_id": uid, "barn_id": barn_id, "status": OPEN,
                                   "horse_id": {"$in": sorted(horses)}}, {"_id": 0}).sort("opened_at", 1).to_list(None)
    # Held with no open need (_unread_urgent names them at the current version, as require_reviewed reads it): listed
    # at the current version, which is the version review() takes from them, with every change they are owed.
    open_on = {r["horse_id"] for r in rows}
    for horse_id, change in current.items():
        if horse_id in open_on:
            continue
        owed = await _unread_urgent(db, horses[horse_id], change["version"], worker_id=uid)
        if uid in owed:
            rows.append({"horse_id": horse_id, "version": change["version"], "urgent": True,
                         "opened_at": owed[uid] or now.isoformat()})
    items = []
    for r in rows:
        horse = horses[r["horse_id"]]
        item = {"horse_id": r["horse_id"], "horse_name": horse.get("name"), "version": r["version"],
                "urgent": r.get("urgent", False), "opened_at": r["opened_at"],
                "changes": [_change_view(c) for c in await _shown_changes(db, horse, uid, r["version"])]}
        if horse.get("lifecycle_state") == "merged":
            # Design B: where the profile went (named only when the worker can read it), and the worker's tasks
            # that came from it, which a screen holds as it holds this horse's own.
            item["merged_into"] = await _merged_into(db, user, horse)
            item["task_ids"] = came_from.get(r["horse_id"], [])
        items.append(item)
    return {"items": items}


# ---------------- the review ----------------

def _superseded(current: Optional[Mapping[str, Any]]) -> HTTPException:
    return _refuse(409, "instruction_version_superseded",
                   "These instructions have changed again. Review the current version.",
                   current_version=(current or {}).get("version", 0))


async def review(db, user: Mapping[str, Any], barn_id: str, horse_id: str, version: Any,
                 now: Optional[datetime] = None) -> Dict[str, Any]:
    """The worker has read this version, which must be the current one. An open need for it is reviewed; so is the
    current version for a worker the whole-stay rule holds (``_unread_urgent``) with no open need, written reviewed
    in one step. Anyone else (no need, or one closed as ``unassigned`` and owed nothing urgent) is refused as having
    nothing to review. The review keeps a digest of every change it covered, which is what ``mine`` showed."""
    _require_staff(user)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise _refuse(422, "instruction_version_invalid", "Say which version you reviewed.")
    horse = await _horse(db, user, barn_id, horse_id)
    await _ensure_indexes(db)
    now = now or _now()
    current = await settle(db, horse, now)
    if not current:   # nothing changed in this stay (an earlier stay's need was just closed)
        raise await _nothing_to_review(db, user, horse)
    if version != current["version"]:
        raise _superseded(current)
    need = {**_scope(horse), "worker_id": user.get("id"), "version": version}
    row = await db[REVIEWS].find_one(need, {"_id": 0})
    if row is None or row["status"] == UNASSIGNED:
        # The whole-stay rule (the lead's ruling (b), 15 Nov 2026): a worker still owed an urgent change is held
        # whatever their need's status, so they may review it here with no open need, or the hold could never clear.
        uid = user.get("id")
        owed = await _unread_urgent(db, horse, version, worker_id=uid)
        if uid not in owed:
            raise await _nothing_to_review(db, user, horse)
        # Written as reviewed in one step, never opened first: an open need here could be closed again as unassigned
        # by a concurrent settle before the review lands (the lead's low, 15 Nov 2026).
        shown = await _shown_changes(db, horse, uid, version)
        reviewed = {"status": REVIEWED, "reviewed_at": now.isoformat(), "closed_at": now.isoformat(),
                    "review_digest": _digest(shown), "reviewed_versions": [c["version"] for c in shown]}
        if row is None:
            doc = {"id": _need_id(current["id"], uid), **_scope(horse), "worker_id": uid, "version": version,
                   "change_id": current["id"], "urgent": True, "urgent_carried": True, "urgent_since": owed[uid],
                   "opened_at": now.isoformat(), "superseded_by_version": None, **reviewed}
            try:
                await db[REVIEWS].insert_one(dict(doc))
                return {"replayed": False, "review": doc}
            except DuplicateKeyError:
                pass   # another request wrote it: read below what it wrote
        else:
            done = await db[REVIEWS].find_one_and_update(
                {**need, "id": row["id"], "status": UNASSIGNED}, {"$set": reviewed, "$unset": {"closed_reason": ""}},
                return_document=ReturnDocument.AFTER, projection={"_id": 0})
            if done is not None:
                return {"replayed": False, "review": done}
        row = await db[REVIEWS].find_one(need, {"_id": 0}) or {}
        if row.get("status") in (None, UNASSIGNED):   # changed meanwhile: the hold stands, ask them to try again
            raise await _nothing_to_review(db, user, horse)
    if row["status"] == REVIEWED:
        return {"replayed": True, "review": row}
    if row["status"] == SUPERSEDED:
        raise _superseded(await _current_change(db, horse))
    shown = await _shown_changes(db, horse, user.get("id"), version)
    done = await db[REVIEWS].find_one_and_update(
        {**need, "status": OPEN},
        {"$set": {"status": REVIEWED, "reviewed_at": now.isoformat(), "closed_at": now.isoformat(),
                  "review_digest": _digest(shown), "reviewed_versions": [c["version"] for c in shown]}},
        return_document=ReturnDocument.AFTER, projection={"_id": 0})
    if done is None:
        latest = await db[REVIEWS].find_one(need, {"_id": 0}) or {}
        if latest.get("status") == REVIEWED:
            return {"replayed": True, "review": latest}
        if latest.get("status") == UNASSIGNED:
            # A settle closed it while this review read it. A worker still owed the urgent change is held whatever the
            # need's status, so the review is written in one step from unassigned, as above (the lead's low, 15 Nov),
            # but only while this version is still current: a newer one that landed meanwhile is the one to review
            # (CodeRabbit on #1478).
            moved = await _current_change(db, horse)
            if moved and moved.get("version") != version:
                raise _superseded(moved)
            if user.get("id") in await _unread_urgent(db, horse, version, worker_id=user.get("id")):
                done = await db[REVIEWS].find_one_and_update(
                    {**need, "id": latest["id"], "status": UNASSIGNED},
                    {"$set": {"status": REVIEWED, "reviewed_at": now.isoformat(), "closed_at": now.isoformat(),
                              "review_digest": _digest(shown), "reviewed_versions": [c["version"] for c in shown]},
                     "$unset": {"closed_reason": ""}},
                    return_document=ReturnDocument.AFTER, projection={"_id": 0})
                if done is not None:
                    return {"replayed": False, "review": done}
            raise await _nothing_to_review(db, user, horse)
        raise _superseded(await _current_change(db, horse))
    return {"replayed": False, "review": done}


# ---------------- C65: an urgent version blocks completing the horse's tasks ----------------

def _instant(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


COMPLETED_AT_GRACE = timedelta(hours=1)


async def require_reviewed(db, user: Mapping[str, Any], barn_id: str, horse_ids: Iterable[Any],
                           outcome: str = "done", completed_at: Optional[str] = None,
                           task: Optional[Mapping[str, Any]] = None, collection: str = "tasks") -> None:
    """Refuse (409 ``instruction_review_required``) to record a task on these horses as done or partly done while
    this worker is owed an urgent change on one of them: an open urgent need, or the whole-stay rule
    (``_unread_urgent`` at the current version, whatever their need's status). Each horse's needs are brought up to
    date first, so a worker assigned since the change is held too. Design B: the
    merged profiles the task came from (``task`` as stored, with ``_id``, from ``collection`` in this barn) are held
    on the same way. The refusal names horse ids only. Off, or for any other outcome, nothing is checked."""
    if not enabled() or outcome not in COMPLETING_OUTCOMES or not isinstance(user.get("id"), str):
        return
    ids = [h for h in dict.fromkeys(horse_ids or []) if isinstance(h, str)]
    if task is not None:
        ids = list(dict.fromkeys(ids + list(await sources_of(db, barn_id, [task], collection))))
    if not ids:
        return
    await _ensure_indexes(db)
    horses = await db.horses.find({"id": {"$in": ids}, "barn_id": barn_id}, _HORSE_FIELDS).to_list(None)
    now = _now()
    current: Dict[str, int] = {}
    for horse in horses:
        change = await settle(db, horse, now)
        if change:
            current[horse["id"]] = change["version"]
    held = await db[REVIEWS].find({"worker_id": user["id"], "barn_id": barn_id, "horse_id": {"$in": ids},
                                   "status": OPEN, "urgent": True},
                                  {"_id": 0, "horse_id": 1, "version": 1, "urgent_since": 1}).to_list(None)
    # The whole-stay rule (the lead's ruling (b), 15 Nov 2026): held whatever their need's status. A worker whose only
    # task here is beyond the window, or who has no need for the current version, is still held while
    # _unread_urgent names them; they review the current version to clear it.
    for horse in horses:
        if horse["id"] in current:
            owed = await _unread_urgent(db, horse, current[horse["id"]], worker_id=user["id"])
            if user["id"] in owed:
                held.append({"horse_id": horse["id"], "version": current[horse["id"]], "urgent_since": owed[user["id"]]})
    # Work recorded on a device before the urgent change existed (a queued completion syncing late) is the truth
    # about what was done then; it is not held. The device's time counts only when it is plausible for the task:
    # not in the future, and no earlier than an hour before the task's window opened. Otherwise it is held.
    done_at = _instant(completed_at)
    opens = [t for t in (_instant((task or {}).get("window_start")), _instant((task or {}).get("scheduled_at"))) if t]
    if done_at and (not opens or done_at < min(opens) - COMPLETED_AT_GRACE or done_at > now + timedelta(minutes=5)):
        done_at = None
    held = [r for r in held if not (done_at and _instant(r.get("urgent_since")) and done_at < _instant(r["urgent_since"]))]
    if held:
        raise _refuse(409, "instruction_review_required", HOLD_MESSAGE, horse_ids=sorted({r["horse_id"] for r in held}),
                      versions={r["horse_id"]: current.get(r["horse_id"], r["version"]) for r in held})


# ---------------- management's view ----------------

async def horse_status(db, user: Mapping[str, Any], barn_id: str, horse_id: str,
                       now: Optional[datetime] = None) -> Dict[str, Any]:
    """Barn management or a trainer: the current version, each worker's need for it, and recent changes in this
    barn."""
    from core import barn_scope
    from core.facility_maintenance import barn_principals
    barn_scope.require_barn_lead(dict(user))
    horse = await _horse(db, user, barn_id, horse_id)
    await _ensure_indexes(db)
    change = await settle(db, horse, now)
    needs = await db[REVIEWS].find({**_scope(horse), "version": (change or {}).get("version", 0)},
                                   {"_id": 0}).to_list(None)
    names = await barn_principals(db, barn_id, [n["worker_id"] for n in needs])
    history = await db[CHANGES].find({**_scope(horse), **_this_stay(horse)}, {"_id": 0}).sort("version", -1).to_list(20)
    return {"horse_id": horse_id, "horse_name": horse.get("name"), "current": _change_view(change),
            "needs": [{"worker_id": n["worker_id"], "worker_name": (names.get(n["worker_id"]) or {}).get("name"),
                       "status": n["status"], "urgent": n.get("urgent", False), "opened_at": n["opened_at"],
                       "reviewed_at": n.get("reviewed_at"), "closed_at": n.get("closed_at")}
                      for n in sorted(needs, key=lambda n: n["opened_at"])],
            "history": [_change_view(c) for c in history],
            **({"merged_into": await _merged_into(db, user, horse)} if horse.get("lifecycle_state") == "merged" else {})}
