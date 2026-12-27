"""G1 WS-E care (ES-FEAT-CARE-007 stall rest, -016 care-plan changes,
-017 missed care).

Missed care: the task engine derives "overdue" on read and nothing records that a horse's care was missed or tells
anyone. The sweep (run from the materialize loop) stamps `missed_at` on a live task, or on one outside turnout cancelled
under its plan's delete stamp whose window had closed by the stamp's moment (G-092; a closed one whose record is voided
after the delete is cancelled under it too, unless the plan was brought back first, G-129), once its window has closed
plus a grace period, writes one `care_misses` row per task, and puts an inbox notification in front of barn management
(admin, barn owner, barn manager) and each horse's assigned trainer (C79), never anyone the horse's owner removed
(FD-27). Barn management or a trainer acknowledges a miss with what was done about it.

G-122: a task is recorded missed only while no closing record is stored for it when the claim reads, even one whose
task's status is not yet written; the stamp, the miss row and its notices-owed row are one transaction. A miss owes its
notices until everyone is told: a sweep that stops part way leaves the rest to a later sweep, which tells each person
not yet told, once, unless the miss has been acknowledged since.

Stall rest: an order with a reason, restrictions and a review date; the
horse's status becomes stall_rest for its duration and the order is history
when it ends. Owners read their own horse's order.
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from core import care_editor_commands

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

from pymongo.errors import CollectionInvalid, DuplicateKeyError, OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

# The statuses of a task not yet closed or cancelled. The missed-care sweep checks and claims these, and deleting a
# plan cancels these (G-092): one list for both.
LIVE_TASK_STATUSES = ["scheduled", "due", "overdue", "in_progress"]
# G-092: deleting a plan (task_engine.delete_template) stamps here the moment on each instance not cancelled and not yet
# stamped, and cancels each live one under it. A closed one then stays closed until a void of its record cancels it,
# with two exceptions not yet handled (G-130): a turnout one's void reopens it, and so can a correction of its record to
# partial, where core.care_task_outcomes.correct allows one. If the plan is brought back, every one not cancelled loses
# the stamp (G-129, clear_plan_deleted_stamp), and a void then reopens it as on any running plan.
PLAN_DELETED_FIELD = "plan_deleted_at"
MISS_GRACE_MINUTES = 60
# G-122: a miss whose notices are not all written has a row in care_miss_notices_owed (its id, barn, tenant and
# moment), removed once everyone is told, or by a later sweep once the miss is acknowledged or gone. The mark is kept
# off the miss row, which its readers and the acknowledge editor hold whole (core/care_editor_commands), so telling
# never changes the miss row.
# G-122: a later sweep takes up a miss still owing notices once it is this old. Sooner, the sweep that recorded it may
# still be telling, and two sweeps must never both tell one miss.
RESUME_AFTER_MINUTES = 10
STALL_REST_TURNOUT = ("none", "hand_walk", "small_paddock")
# How a miss names a horse that is no longer in its barn. The Manager pulse uses this word too (core/manager_pulse).
NOT_IN_BARN = "A horse no longer in this barn"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _parse(s: str) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:24]}"


_log = logging.getLogger(__name__)


def miss_id(task_id: str) -> str:
    """A task's miss id, derived from the task (G-122), and the miss row's _id: one task never has two miss rows."""
    return "miss_" + hashlib.sha256(f"care_miss:{task_id}".encode()).hexdigest()[:24]


def _notice_id(barn_id: str, user_id: str, missed_at: str, ids: List[str]) -> str:
    """One notice's id, fixed by its reader and the misses it tells, in any order (G-122): writing it again finds it
    stored."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "|".join(["care.missed", barn_id, user_id, missed_at, *sorted(ids)])))


# C79 (founder, 3 Nov 2026): who hears that care was missed, besides each horse's assigned trainer. The same set as
# barn_scope.BARN_MANAGEMENT_ROLES, spelled out here because test harnesses stub barn_scope.
MISS_NOTICE_ROLES = frozenset({"admin", "barn_owner", "barn_manager"})


def _assigned_trainer(horse: Dict[str, Any]) -> Optional[str]:
    """The horse's current trainer: trainer_id, which every writer sets (the horse page, a trainer move); a legacy
    trainer_user_id only when no trainer_id is recorded."""
    return horse.get("trainer_id") or horse.get("trainer_user_id")


def _owed() -> Dict[str, Any]:
    """The tasks a miss can be recorded for: live ones, and (G-092) one cancelled under its plan's delete stamp, by the
    delete or by a void of its record after it (G-129), whose window had closed by the stamp's moment, which is owed as
    a live one is. A closing record moves a task out of both. A cancelled task with no delete stamp never matches the
    second: in $expr a missing field compares below any string, so below every window end. Turnout is left out of the
    second: its own rule refuses a record on a cancelled task (core/turnout_recording.py), so none could close it. Its
    categories are the set that rule reads."""
    from core.recovery_turnout import CATEGORIES as TURNOUT_CATEGORIES
    return {"$or": [
        {"status": {"$in": LIVE_TASK_STATUSES}},
        {"status": "cancelled", "category": {"$nin": sorted(TURNOUT_CATEGORIES)},
         "$expr": {"$lte": ["$window_end", "$" + PLAN_DELETED_FIELD]}},
    ]}


async def clear_plan_deleted_stamp(db, *, tenant_id: str, barn_id: str, template_id: str) -> None:
    """G-129: a deleted plan brought back runs again (an edit, task_engine.update_template, or a meal switched on,
    feed_schedule.set_horse_meal), so its instances not cancelled lose the delete stamp, and a void of a closed one's
    record reopens it, as on any running plan. A cancelled one keeps the stamp: bringing the plan back reopens nothing,
    and the sweep still owes one outside turnout whose window had closed by the delete. Only the stamp is written: a
    closed task's updated_at reads as the day it was recorded, so moving it would count its people as working the horse
    again. Nothing orders this against a delete of the same plan at the same moment: the stamps then stand as whichever
    request wrote them last."""
    await db.tasks.update_many(
        {"tenant_id": tenant_id, "barn_id": barn_id, "template_id": template_id,
         "status": {"$ne": "cancelled"}, PLAN_DELETED_FIELD: {"$exists": True}},
        {"$unset": {PLAN_DELETED_FIELD: ""}},
    )


async def _claim(db, task: Dict[str, Any], tenant_id: str, stamp: str, cutoff: str) -> Optional[Dict[str, Any]]:
    """Stamp a task missed and write its miss row and notices-owed row, in one transaction (G-122), while it is still
    owed (_owed) and no closing record is stored for it when the claim reads. A closing record is stored before its
    task's status is written (task_engine.TaskEngine.complete_task), so the status alone can still read owed. A
    part-given record or a voided one closes nothing (care_task_outcomes.canonical_filter, as the status is settled).
    Each day of a hay feeding is put right first, in the same transaction (G-125): its horse may have had that day's
    hay from the feeding this one replaced, or the day may have another in its place, and the request that recorded or
    withdrew it may not have got that far. It is then read again, and is claimed only if its window, which that can have
    written anew, closed before ``cutoff``. None: not claimed."""
    from core import care_hay_change, care_hay_fed
    from core.care_task_outcomes import canonical_filter

    def miss_of(row):
        return {
            "id": miss_id(row["id"]),
            "barn_id": row.get("barn_id"),
            "tenant_id": tenant_id,
            "task_id": row["id"],
            "task_title": row.get("title"),
            "category": row.get("category"),
            "horse_ids": list(row.get("linked_horse_ids") or []),
            "scheduled_at": row.get("scheduled_at"),
            "window_end": row.get("window_end"),
            "assignee_user_id": row.get("assignee_user_id"),
            "missed_at": stamp,
            "acknowledged_at": None,
        }

    async def work(session):
        owed = task
        if care_hay_change.follows(task):
            await care_hay_fed.settle_day(db, task, session)
            owed = await db.tasks.find_one({"id": task["id"], "window_end": {"$lt": cutoff}}, {"_id": 0}, session=session)
            if not owed:
                return None
        miss = miss_of(owed)
        closing = await db.task_completions.find_one(
            {"task_id": task["id"], "tenant_id": tenant_id, "voided": {"$ne": True}, **canonical_filter()},
            {"_id": 1}, session=session)
        if closing:
            return None
        claimed = await db.tasks.update_one(
            {"id": task["id"], "missed_at": None, **_owed()},
            {"$set": {"missed_at": stamp, "updated_at": stamp}}, session=session)
        if not claimed.matched_count:   # another sweep stamped it first, or since the read it is no longer owed
            return None
        await db.care_misses.insert_one({"_id": miss["id"], **miss}, session=session)
        await db.care_miss_notices_owed.insert_one(
            {"_id": miss["id"], "id": miss["id"], "tenant_id": tenant_id, "barn_id": task.get("barn_id"),
             "missed_at": stamp}, session=session)
        return miss

    async with await db.client.start_session() as session:
        try:
            return await session.with_transaction(work, read_concern=ReadConcern("snapshot"),
                                                  write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
        except DuplicateKeyError:   # its miss row is already written
            _log.warning("care: a task owed care already has its miss row; it is left as it is")
            return None


async def _told(db, people: List[str], ids: List[str]) -> Dict[str, set]:
    """Which of these misses each person was already told of, by their own notice from an earlier sweep (miss_ids).
    A guardian's copy (C47) does not count: it is written before the person's own row, so a copy can be stored while
    their own row is not. Telling them again writes the same copy, by its fixed id, while the misses they are told of
    are the same; if one was acknowledged since, or the person's horses changed, the copy names the misses it now
    covers and is a new one."""
    rows = await db.notifications.find(
        {"event_type": "care.missed", "miss_ids": {"$in": ids}, "user_id": {"$in": people},
         "guardian_copy_for": {"$exists": False}},
        {"_id": 0, "user_id": 1, "miss_ids": 1}).to_list(None)
    told: Dict[str, set] = {}
    for row in rows:
        told.setdefault(row["user_id"], set()).update(row.get("miss_ids") or [])
    return told


async def _tell(db, barn_id: str, missed_at: str, misses: List[Dict[str, Any]], now: datetime, *, resumed: bool,
                failures: List[BaseException]) -> bool:
    """Tell one sweep's misses in one barn to barn management and each horse's trainer (C79), one notice each, as
    core.community_help.notify_users writes it, plus the misses it tells (miss_ids). A resumed batch leaves out what
    each person was told already. The notice keeps its sweep's moment and its first miss, which the Manager pulse
    matches (core/manager_pulse). True: everyone was told."""
    # C79 (founder, 3 Nov 2026): barn management (admin, barn owner, barn manager) and each horse's assigned
    # trainer, in this barn. FD-27: nobody is told about a horse whose owner removed them.
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    from core.horse_ledger_grants import FENCE_FIELDS, is_removed_custodian
    horse_ids = sorted({h for m in misses for h in m["horse_ids"]})
    horses = {h["id"]: h for h in await db.horses.find(
        {"id": {"$in": horse_ids}},
        {"_id": 0, "id": 1, "trainer_user_id": 1, "trainer_id": 1, **FENCE_FIELDS}).to_list(len(horse_ids))
    } if horse_ids else {}
    from core.barn_members import member_ids  # home barn and second-barn memberships, current accounts (call time)
    managers = await member_ids(db, barn_id, MISS_NOTICE_ROLES)
    named = {_assigned_trainer(h) for h in horses.values()} - {None, ""}
    trainers = named & set(await member_ids(db, barn_id, ["trainer"])) if named else set()

    def removed(uid: str, miss: Dict[str, Any]) -> bool:
        return any(is_removed_custodian({"id": uid}, horses.get(h, {})) for h in miss["horse_ids"])

    def trains(uid: str, miss: Dict[str, Any]) -> bool:
        return any(_assigned_trainer(horses.get(h, {})) == uid for h in miss["horse_ids"])

    people = list(dict.fromkeys(managers + sorted(trainers - set(managers))))
    told = await _told(db, people, [m["id"] for m in misses]) if resumed and people else {}
    complete = True
    for uid in people:
        own = [m for m in misses if not removed(uid, m) and (uid in managers or trains(uid, m))
               and m["id"] not in told.get(uid, ())]
        if not own:
            continue
        titles = ", ".join(m["task_title"] or m["category"] or "care task" for m in own[:4])
        more = f" and {len(own) - 4} more" if len(own) > 4 else ""
        nid = _notice_id(barn_id, uid, missed_at, [m["id"] for m in own])
        doc = {"_id": nid, "id": nid, "user_id": uid, "event_id": own[0]["id"], "event_type": "care.missed",
               "category": "community_help", "title": f"{len(own)} care task{'s' if len(own) != 1 else ''} missed",
               "summary": f"{titles}{more}. Open Today's Tasks to acknowledge each one.", "task_id": None,
               "subject_horse_ids": sorted({h for m in own for h in m["horse_ids"]}),
               "miss_ids": [m["id"] for m in own], "occurred_at": missed_at, "read_at": None,
               "created_at": _iso(now), **({"barn_id": barn_id} if barn_id else {})}
        try:
            await in_app_notices.insert_one(db, doc)
        except DuplicateKeyError:   # this very notice is stored
            pass
        except PyMongoError as error:
            failures.append(error)
            complete = False
    return complete


async def sweep_missed_care(db, *, tenant_id: str, now: Optional[datetime] = None,
                            grace_minutes: int = MISS_GRACE_MINUTES, barn_id: Optional[str] = None) -> int:
    """Stamp every owed task (_owed) whose window closed more than
    `grace_minutes` ago, write its miss row, and tell barn management and
    each horse's trainer once (C79). Idempotent: a task is stamped once, even
    by two sweeps at the same time, and only while it is still owed and no
    closing record is stored when its claim reads, so a closing record stored
    first leaves no miss (G-122). A miss earlier sweeps did not finish telling,
    and at least RESUME_AFTER_MINUTES old, is told first, to each person not
    yet told; one acknowledged since owes nothing more. The loop sweeps the
    tenant; a person running it now sweeps only their own barn (barn_id). A
    write that fails is left to the next sweep, and the first such failure is
    raised once the rest is done. A withdrawal or a correction of a hay
    feeding's record that stopped on the way is finished first (G-142), and
    staff are asked about each hay change whose review is still owed
    (FF-08-R005). One that fails is left to the next sweep too, and neither
    stops a miss. A failed claim, its re-check included, is
    counted with the failed claims, and a failed notice write, the writer's
    guardian-routing reads included (C47), with the failed writes. The
    writer's barn-name read fails open: the notice is written without the
    barn's name (core.in_app_notices._named). A failed read of the marks, the
    misses or the owed tasks, or of a batch's horses, members or earlier
    notices, raises at once."""
    now = now or _now()
    cutoff = _iso(now - timedelta(minutes=grace_minutes))
    query = {"tenant_id": tenant_id, "missed_at": None, "window_end": {"$lt": cutoff}, **_owed()}
    owed = {"tenant_id": tenant_id, "missed_at": {"$lt": _iso(now - timedelta(minutes=RESUME_AFTER_MINUTES))}}
    if barn_id is not None:
        query["barn_id"] = barn_id
        owed["barn_id"] = barn_id
    failures: List[BaseException] = []
    for name in ("care_misses", "care_miss_notices_owed"):   # written in a transaction: each must exist first
        try:
            await db.create_collection(name, check_exists=False)
        except CollectionInvalid:
            pass
        except OperationFailure as error:
            if error.code != 48:   # NamespaceExists
                raise
    marks = await db.care_miss_notices_owed.find(owed, {"_id": 0, "id": 1}).sort("missed_at", 1).to_list(2000)
    earlier: List[Dict[str, Any]] = []
    if marks:
        found = await db.care_misses.find({"id": {"$in": [m["id"] for m in marks]}}, {"_id": 0}).to_list(len(marks))
        # A miss acknowledged since owes nothing more: its notice would ask for an acknowledgement already given.
        earlier = sorted((m for m in found if not m.get("acknowledged_at")),
                         key=lambda m: (m["missed_at"], m.get("scheduled_at") or ""))
        settled = sorted({m["id"] for m in marks} - {m["id"] for m in earlier})
        if settled:
            try:
                await db.care_miss_notices_owed.delete_many({"id": {"$in": settled}})
            except PyMongoError as error:
                failures.append(error)
    # G-142: first, so that a feeding this makes work again is owed below if its window has closed.
    from core import care_hay_fed, care_hay_notices
    try:
        failures.extend(await care_hay_fed.finish_stopped(db, tenant_id=tenant_id, now=now, barn_id=barn_id))
    except Exception as error:   # one read for every barn's hay: it never stops another task's miss
        failures.append(error)
    try:   # FF-08-R005: an urgent hay change holds nobody until its review is written
        await care_hay_notices.ask_again(db, barn_id=barn_id)
    except Exception as error:
        failures.append(error)
    rows = await db.tasks.find(query, {"_id": 0}).sort("scheduled_at", 1).to_list(2000)
    claimed: List[Dict[str, Any]] = []
    stamp = _iso(now)
    unclaimed = 0
    for task in rows:
        try:
            miss = await _claim(db, task, tenant_id, stamp, cutoff)
        except Exception as error:   # whatever it was, one task's claim never stops the others'
            failures.append(error)
            unclaimed += 1
            continue
        if miss is not None:
            claimed.append(miss)
    if unclaimed:
        _log.warning("care: %d missed-care claims failed; the next sweep tries them again", unclaimed)
    batches: Dict[tuple, List[Dict[str, Any]]] = {}
    for resumed, misses in ((True, earlier), (False, claimed)):   # earlier sweeps' first
        for miss in misses:
            batches.setdefault((miss.get("barn_id") or "primary", miss["missed_at"], resumed), []).append(miss)
    for (barn, missed_at, resumed), misses in batches.items():
        if await _tell(db, barn, missed_at, misses, now, resumed=resumed, failures=failures):
            try:
                await db.care_miss_notices_owed.delete_many({"id": {"$in": [m["id"] for m in misses]}})
            except PyMongoError as error:
                failures.append(error)
        else:
            _log.warning("care: a missed-care notice was not written; a later sweep tells whoever it missed")
    if failures:
        raise failures[0]
    return len(claimed)


def name_miss(miss: Dict[str, Any], here: Dict[str, Any]) -> Dict[str, Any]:
    """Name a miss for reading, in place: the one rule Today's missed care and the Manager pulse share (the lead, #1996
    comment 7706543935). ``here`` maps the ids of horses in the miss's barn now to their names.

    * Its horses are named within this barn. One no longer in it is never named from another barn's record: it reads
      NOT_IN_BARN, said once however many left. A horse here keeps its name, even one that reads like NOT_IN_BARN. An
      empty entry is kept as it was.
    * A task's title may name its horse (a feed task's always does, core/feed_schedule.task_template_doc), so a miss
      naming any horse no longer here is titled by its category alone ("Feed task"). Only what is returned changes; the
      stored miss keeps its title."""
    names: List[Any] = []
    left = False
    for h in miss.get("horse_ids") or []:
        if not h:
            names.append(h)
        elif h in here:
            names.append(here[h] or h)
        elif not left:
            names.append(NOT_IN_BARN)
            left = True
    miss["horse_names"] = names
    if left:
        category = str(miss.get("category") or "").strip()
        miss["task_title"] = f"{category.replace('_', ' ').capitalize() if category else 'Care'} task"
    return miss


async def list_misses(db, barn_id: str, *, include_acknowledged: bool = False, limit: int = 200,
                      fenced_horse_ids: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """The barn's missed care, less any naming a horse whose owner removed the reader (FD-27). Its horses are named
    from this barn only (the lead, #1994 comment 7701493343): one that moved away is never named from its new barn."""
    q: Dict[str, Any] = {"barn_id": barn_id}
    fenced = list(fenced_horse_ids)
    if fenced:
        q["horse_ids"] = {"$nin": fenced}
    if not include_acknowledged:
        q["acknowledged_at"] = None
    rows = await db.care_misses.find(q, {"_id": 0}).sort("missed_at", -1).to_list(limit)
    horse_ids = sorted({h for r in rows for h in (r.get("horse_ids") or []) if h})
    here = {}
    if horse_ids:
        # Every row: two rows with one horse's id must not crowd another horse out of the read.
        for h in await db.horses.find({"barn_id": barn_id, "id": {"$in": horse_ids}},
                                      {"_id": 0, "id": 1, "name": 1}).to_list(None):
            here[h["id"]] = h.get("name")
    for r in rows:
        name_miss(r, here)
    return rows


async def acknowledge_miss(db, miss: Dict[str, Any], user: Dict[str, Any], *, reason: str, action_taken: str) -> Dict[str, Any]:
    now = _iso(_now())
    await care_editor_commands.update_one(db, "care_misses", {"id": miss["id"]}, {"$set": {
        "acknowledged_at": now, "acknowledged_by_user_id": user.get("id"), "acknowledged_by_name": user.get("full_name"),
        "reason": reason[:1000], "action_taken": action_taken[:1000],
    }})
    return await db.care_misses.find_one({"id": miss["id"]}, {"_id": 0})


async def current_stall_rest(db, horse_id: str) -> Optional[Dict[str, Any]]:
    return await db.stall_rest_orders.find_one({"horse_id": horse_id, "ended_at": None}, {"_id": 0})


async def start_stall_rest(db, horse: Dict[str, Any], user: Dict[str, Any], *, reason: str, review_date: Optional[str],
                           turnout: str, hand_walk_minutes: Optional[int], restrictions_notes: Optional[str],
                           started_at: Optional[str]) -> Dict[str, Any]:
    now = _iso(_now())
    order = {
        "id": new_id("sro"),
        "barn_id": horse.get("barn_id"),
        "horse_id": horse["id"],
        "horse_name": horse.get("name"),
        "reason": reason[:1000],
        "review_date": review_date,
        "restrictions": {"turnout": turnout, "hand_walk_minutes": hand_walk_minutes, "notes": (restrictions_notes or "")[:1000]},
        "previous_status": horse.get("status"),
        "started_at": started_at or now,
        "started_by_user_id": user.get("id"),
        "started_by_name": user.get("full_name"),
        "ended_at": None,
        "created_at": now,
    }
    await db.stall_rest_orders.insert_one(order)
    await care_editor_commands.update_one(db, "horses", {"id": horse["id"]}, {"$set": {
        "status": "stall_rest",
        "stall_rest": {"order_id": order["id"], "reason": order["reason"], "review_date": review_date, "restrictions": order["restrictions"], "started_at": order["started_at"]},
        "updated_at": now,
    }})
    order.pop("_id", None)
    return order


async def end_stall_rest(db, horse: Dict[str, Any], order: Dict[str, Any], user: Dict[str, Any], *, reason: str, outcome: str) -> Dict[str, Any]:
    now = _iso(_now())
    await care_editor_commands.update_one(db, "stall_rest_orders", {"id": order["id"]}, {"$set": {
        "ended_at": now, "ended_by_user_id": user.get("id"), "ended_by_name": user.get("full_name"),
        "end_reason": reason[:1000], "outcome": outcome,
    }})
    restored = order.get("previous_status") if order.get("previous_status") not in (None, "stall_rest") else "active"
    # FF-06-R005: on a merged profile the order ends with its true outcome, but rehab is a new phase: the merged
    # profile's status is restored as in any ending, never set to rehab. Nothing here starts rehab on the kept horse;
    # that is for staff to do there.
    rehab = outcome == "to_rehab" and horse.get("lifecycle_state") != "merged"
    await care_editor_commands.update_one(db, "horses", {"id": horse["id"]}, {"$set": {"status": "rehab" if rehab else restored, "updated_at": now}, "$unset": {"stall_rest": ""}})
    return await db.stall_rest_orders.find_one({"id": order["id"]}, {"_id": 0})
