"""core/horse_merge_same_work.py — 21k: after a merge the work stays live and nothing is doubled.

The founder (15 Nov 2026): "21k move, no doubles". The lead's rulings the same day, behind
``HLC_FEATURES=merge_moves_records``:

- **What a pair is.** Recurring work (task templates) and one-off open tasks, each against the kept horse's own.
  Feed ignores the title, which names the horse (core/feed_schedule.task_template_doc): a pair is the same meal.
  Other work is the same category and the same title after trimming and case-folding. A task made by a template
  follows its template, so only tasks with no template are paired, on the same slot.
- **When a pair is the same.** Everything else equal too: for a template the recurrence, the time on the barn's clock
  (task_engine._expand_rrule reads ``dtstart`` that way), the window, the assignee, the description and the payload
  (the ration, for feed, with supplements compared as a set); for a task the slot, window, assignee, note and payload.
- **What ends.** A same pair whose rows are each on their own horse only (linked and, for feed, fed), both in the kept
  horse's barn, both still open (a template active, a task scheduled, not started), neither care-bound, and the kept
  template already started (one still to start would leave a gap until it does). The merged profile's copy ends where
  it is; the kept horse's stays live. Anything else moves as today and is listed for a person ("check").
- **How it ends.** As a template's delete does (task_engine.delete_template): a task is cancelled, a template paused
  and its open future instances cancelled, each with ``cancel_reason`` "merged_duplicate" and ``duplicate_of``.
- **Reads.** Only the fields matching needs (``READS``). The journal holds ids and changed fields, never text, and
  nothing here logs a row. A title reaches the preview only where the merging person reads both rows (barn staff, no
  horse on either row fenced from them, core/horse_scope.fenced_horse_ids); otherwise the preview says only its time.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

REASON = "merged_duplicate"
TOO_MANY = "it has too many open tasks to end in one step; a person ends it"   # a template left whole, its tasks with it
# A feed template that follows a hay instruction, or meets one, is never merged into the kept horse's own for that meal:
# it is left whole with its tasks, and the kept horse's own stands (FF-08-R001/R003).
CARE_BOUND_STAYS = "the kept horse already has its own feed task for this meal, and one of them follows a hay instruction"
LEFT_WITH_TASKS = (TOO_MANY, CARE_BOUND_STAYS)
_FAR = datetime.max.replace(tzinfo=timezone.utc)
CARE_MARKER = "care_instruction_binding_id"   # core/care_instruction_versions.MARKER: a care-bound template or task
OPEN_TASK = ("scheduled", "in_progress")
INSTANCES_MAX = 2000   # a template's open future instances ended with it in one transaction; more is left for a person
_COMMON = ("_id", "id", "barn_id", "category", "title", "linked_horse_ids", CARE_MARKER)
READS: Dict[str, Tuple[str, ...]] = {
    "task_templates": (*_COMMON, "feed_horse_id", "active", "rrule", "dtstart", "window_minutes_before",
                       "window_minutes_after", "default_assignee_user_id", "default_assignee_role", "description",
                       "payload_defaults", "priority", "linked_location_id"),
    "tasks": (*_COMMON, "template_id", "status", "scheduled_at", "window_start", "window_end", "assignee_user_id",
              "assignee_role", "notes", "payload", "priority", "linked_location_id",
              # whether a person touched it, and its place in its series (care_recurrence.EXCEPTION_FIELD, KEY_FIELD)
              "occurrence_exception", "last_reassignment.id", "occurrence_key"),   # the id only: never its reason
}


def projection(collection: str) -> Dict[str, int]:
    return {field: 1 for field in READS[collection]}


def _fold(value: Any) -> str:
    return str(value or "").strip().casefold()


def _supplements(value: Any) -> List[str]:
    parts = value if isinstance(value, list) else str(value or "").split(",")
    return sorted({_fold(part) for part in parts} - {""})


def _payload(row: Dict[str, Any], field: str) -> Dict[str, Any]:
    payload = row.get(field)
    payload = dict(payload) if isinstance(payload, dict) else {}
    if "supplements" in payload:
        payload["supplements"] = _supplements(payload["supplements"])
    return payload


def _is_feed(row: Dict[str, Any], field: str) -> bool:
    payload = row.get(field)
    return row.get("category") == "feed" and isinstance(payload, dict) and bool(payload.get("meal"))


def _parse(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def clock_time(row: Dict[str, Any], zone: Any) -> Optional[str]:
    """A template's time on the barn's clock ("HH:MM"), as materialising reads its dtstart; None if unreadable."""
    start = _parse(row.get("dtstart"))
    if start is None or zone is None:
        return None
    try:
        return start.astimezone(zone).strftime("%H:%M")
    except (OverflowError, ValueError, OSError):
        return None   # a date the barn's clock can't hold


def start_phase(row: Dict[str, Any], zone: Any) -> Optional[str]:
    """What of a template's start its rule takes its days from (dateutil): nothing for a plain FREQ=DAILY, the weekday
    for a plain FREQ=WEEKLY, the start date for any other rule (an interval, a monthly day, a count). Two rules that
    differ here run on different days, so they are never the same (CodeRabbit on #1531)."""
    rule = str(row.get("rrule") or "").strip().upper().removeprefix("RRULE:")
    if rule == "FREQ=DAILY":
        return ""
    start = _parse(row.get("dtstart"))
    if start is None or zone is None:
        return None
    try:
        local = start.astimezone(zone)
    except (OverflowError, ValueError, OSError):
        return None
    return local.strftime("%a") if rule == "FREQ=WEEKLY" else local.date().isoformat()


def _pair_key(collection: str, row: Dict[str, Any]) -> Optional[Tuple[Any, ...]]:
    field = "payload_defaults" if collection == "task_templates" else "payload"
    head = ("feed", _fold(row[field]["meal"])) if _is_feed(row, field) else (row.get("category"), _fold(row.get("title")))
    if collection == "tasks":
        slot = _parse(row.get("scheduled_at"))
        return (*head, slot) if slot is not None else None
    return head


def _same_key(collection: str, row: Dict[str, Any], zone: Any) -> Tuple[Any, ...]:
    if collection == "task_templates":
        # A feed template's description is its ration as text (feed_schedule.ration_text, supplements as typed), so
        # only the ration itself counts there, with supplements as a set.
        notes = None if _is_feed(row, "payload_defaults") else row.get("description")
        return (row.get("rrule"), clock_time(row, zone), start_phase(row, zone), row.get("window_minutes_before"), row.get("window_minutes_after"),
                row.get("default_assignee_user_id"), row.get("default_assignee_role"), notes,
                _payload(row, "payload_defaults"), *_where_and_how_urgent(row))
    return (_parse(row.get("window_start")), _parse(row.get("window_end")), row.get("assignee_user_id"),
            row.get("assignee_role"), row.get("notes"), _payload(row, "payload"), *_where_and_how_urgent(row))


def _where_and_how_urgent(row: Dict[str, Any]) -> Tuple[Any, Any]:
    """The place and the priority, which the materializer copies into every task (task_engine._build_task_doc): a
    critical one bypasses quiet hours, so two that differ here are different work (the lead's review of #1531). A
    missing priority is the engine's own default."""
    return (row.get("priority") or "standard", row.get("linked_location_id"))


def classify(collection: str, dup: Dict[str, Any], kept: Dict[str, Any], *, zone: Any, barn_id: str, source: str,
             target: str) -> Optional[str]:
    """None when the two rows are not a pair at all; "same" when the merged profile's copy ends; otherwise why the
    pair is only listed: "care_bound", "shared", "other_barn", "started", "differs" (first that applies)."""
    if collection == "tasks" and (dup.get("template_id") or kept.get("template_id")):
        return None   # a template's task follows its template
    key = _pair_key(collection, dup)
    if key is None or key != _pair_key(collection, kept):
        return None
    if CARE_MARKER in dup or CARE_MARKER in kept:
        return "care_bound"
    # "This horse only" reads both references a row can hold: its linked horses and, for feed, the horse it feeds
    # (a template edit can leave them naming different horses; CodeRabbit on #1531).
    if (dup.get("linked_horse_ids") != [source] or kept.get("linked_horse_ids") != [target]
            or dup.get("feed_horse_id") not in (None, source) or kept.get("feed_horse_id") not in (None, target)):
        return "shared"
    if dup.get("barn_id") != barn_id or kept.get("barn_id") != barn_id:
        return "other_barn"
    if collection == "tasks" and (dup.get("status"), kept.get("status")) != ("scheduled", "scheduled"):
        return "started"
    if collection == "task_templates" and clock_time(dup, zone) is None:
        return "differs"   # its time can't be read, so it can't be shown to be the same
    if collection == "task_templates":
        kept_start, dup_start = _parse(kept.get("dtstart")) or _FAR, _parse(dup.get("dtstart")) or _FAR
        if kept_start > max(dup_start, datetime.now(timezone.utc)):
            # The kept one hasn't started yet: ending this one would leave nothing until it does (reviews on #1531).
            # One that started later and runs now is a double like any other. The verdict turns once, at that start,
            # and the preview's version then asks again.
            return "differs"
    if _same_key(collection, dup, zone) != _same_key(collection, kept, zone):
        return "differs"
    return "same"


def open_query(collection: str, horse_id: str) -> Dict[str, Any]:
    """The live work a horse has, in any barn: an active template, an open task with no template."""
    if collection == "task_templates":   # a feed template names its horse in feed_horse_id too (the move's own fields)
        return {"$or": [{"linked_horse_ids": horse_id}, {"feed_horse_id": horse_id}], "active": {"$ne": False}}
    return {"linked_horse_ids": horse_id, "status": {"$in": list(OPEN_TASK)}, "template_id": {"$in": [None]}}


def best(collection: str, dup: Dict[str, Any], candidates: List[Dict[str, Any]], **context) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """The verdict on this row against the kept horse's work: "same" with the row it doubles, else the first reason it
    is listed, else (None, None). Candidates are taken in id order, so the answer doesn't depend on read order."""
    listed: Tuple[Optional[str], Optional[Dict[str, Any]]] = (None, None)
    for kept in sorted(candidates, key=lambda row: str(row.get("id"))):
        verdict = classify(collection, dup, kept, **context)
        if verdict == "same":
            return verdict, kept
        if verdict and listed[0] is None:
            listed = (verdict, kept)
    return listed


async def kept_work(db, collection: str, target: str, session=None, not_ids: Optional[List[Any]] = None) -> List[Dict[str, Any]]:
    query = open_query(collection, target)
    if not_ids:
        query["_id"] = {"$nin": not_ids}
    return await db[collection].find(query, projection(collection), session=session).to_list(5000)


# An occurrence a person touched: moved on its own (FF-21-R002) or reassigned (FF-21-R003). A template edit keeps them
# (task_engine.update_template, care_recurrence.replaceable_filter, care_task_reassignment), so a merge never ends one
# with its template: it moves with the horse and the preview lists it (the lead's review of #1531, 17 Nov 2026).
REASSIGNED_FIELD = "last_reassignment"


def ended_double_refusal(duplicate_of: Any):
    """21k: a horse merge paused this template as an exact double of the kept horse's own schedule. Switching it back
    on would restart the double, so every writer that can (the template edit, the feed switch) refuses with this."""
    from fastapi import HTTPException
    return HTTPException(409, {"code": "template_ended_as_duplicate", "duplicate_of": duplicate_of,
                               "message": "This schedule was paused when its horse was merged, because the kept "
                                          "horse already has the same one. To change this one, keep it paused "
                                          "while you edit it, or edit the kept horse's schedule instead."})


def ended_double(template: Optional[Dict[str, Any]]) -> bool:
    return bool(template and template.get("duplicate_of") and template.get("active") is False)


def _exception_field() -> str:
    from core import care_recurrence
    return care_recurrence.EXCEPTION_FIELD


def untouched_filter() -> Dict[str, Any]:
    return {_exception_field(): {"$ne": True}, REASSIGNED_FIELD: {"$exists": False}}


def touched(row: Dict[str, Any]) -> bool:
    return row.get(_exception_field()) is True or REASSIGNED_FIELD in row


def slot_of(row: Dict[str, Any]) -> Any:
    """The occurrence's place in its series: where the series put it (occurrence_key), else when it is."""
    from core import care_recurrence
    return row.get(care_recurrence.KEY_FIELD) or row.get("scheduled_at")


def slot_minute(row: Dict[str, Any]) -> Optional[str]:
    """The slot's minute in UTC, as task_engine.iso writes it (YYYY-MM-DDTHH:MM): two templates made with starts some
    seconds apart (create_template keeps the seconds) still name one slot (the lead's review of #1567)."""
    moment = _parse(slot_of(row))
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M") if moment else None


# A kept slot is filled only by work that is to be done or was done. Refused or skipped (task_engine: a refusal is
# "skipped"), missed or cancelled leaves it open: the merged copy moves, so a dose can still be given that day (the
# lead's review of #1567, round 2).
FILLS_SLOT = ("scheduled", "in_progress", "completed")


async def kept_slot(db, barn_id: Any, kept_template_id: Any, row: Dict[str, Any], session=None) -> Optional[Dict[str, Any]]:
    """The kept template's own occurrence at this row's slot, at the minute, while it fills it (FILLS_SLOT). A kept
    occurrence is placed by its series key first (where the series put it), and by its time only when it has no key:
    one moved 10:00 -> 08:00 stands for 10:00 (CodeRabbit on #1567). None when the kept template doesn't fill it."""
    import re
    from core import care_recurrence
    minute = slot_minute(row)
    if not minute:
        return None
    prefix = {"$regex": "^" + re.escape(minute)}
    key = care_recurrence.KEY_FIELD
    return await db.tasks.find_one(
        {"barn_id": barn_id, "template_id": kept_template_id, "status": {"$in": list(FILLS_SLOT)},
         "$or": [{key: prefix}, {key: {"$in": [None, ""]}, "scheduled_at": prefix}]},
        {"_id": 1, "id": 1, "status": 1}, session=session)


async def future_instances(db, template: Dict[str, Any], now: datetime, session=None) -> List[Dict[str, Any]]:
    """A template's open, untouched future instances: scheduled, after now, never moved or reassigned by a person.
    Never a started, finished or skipped one. The future is in the query (task_engine.iso stores UTC ISO), so the
    caller's INSTANCES_MAX check counts only these."""
    after = now.astimezone(timezone.utc).isoformat()
    rows = await db.tasks.find({"barn_id": template.get("barn_id"), "template_id": template.get("id"), "status": "scheduled",
                                "scheduled_at": {"$gt": after}, **untouched_filter()},
                               {"_id": 1, "id": 1, "status": 1, "scheduled_at": 1}, session=session).to_list(INSTANCES_MAX + 1)
    return [row for row in rows if (_parse(row.get("scheduled_at")) or now) > now]


async def touched_instances(db, template: Dict[str, Any], session=None) -> List[Dict[str, Any]]:
    """A template's open occurrences a person touched, past or future: these move with the horse. Not by time, so the
    preview's version doesn't change as time passes."""
    from core import care_recurrence
    return await db.tasks.find({"barn_id": template.get("barn_id"), "template_id": template.get("id"), "status": "scheduled",
                                "$or": [{_exception_field(): True}, {REASSIGNED_FIELD: {"$exists": True}}]},
                               {"_id": 0, "id": 1, "title": 1, "scheduled_at": 1, "linked_horse_ids": 1,
                                care_recurrence.KEY_FIELD: 1, REASSIGNED_FIELD + ".id": 1}, session=session).to_list(INSTANCES_MAX)


def ending_changes(collection: str, row: Dict[str, Any], kept_id: Any) -> List[Dict[str, Any]]:
    if collection == "task_templates":
        return [{"path": "active", "before": row.get("active", True), "after": False},
                {"path": "duplicate_of", "before": None, "after": kept_id}]
    return [{"path": "status", "before": row.get("status"), "after": "cancelled"},
            {"path": "cancel_reason", "before": None, "after": REASON},
            {"path": "duplicate_of", "before": None, "after": kept_id}]


def _visible(user: Optional[Dict[str, Any]], fenced: set, *rows: Dict[str, Any]) -> bool:
    from core import barn_scope
    if not user or not barn_scope.is_barn_staff(user):
        return False
    # Both references a row holds: a feed template's title names the horse it feeds (CodeRabbit on #1531).
    return not any({*(row.get("linked_horse_ids") or []), row.get("feed_horse_id")} & fenced for row in rows)


async def care_bound_meal(db, row_id: Any, target: str, session=None) -> bool:
    """This feed template and the kept horse's own for the same meal, when either follows a hay instruction: moving it
    would give the kept horse two feed tasks for one meal, one of them read as its own instruction. Such a template is
    left whole on the old profile with its tasks (CARE_BOUND_STAYS), and the preview lists the meal for a person."""
    row = await db.task_templates.find_one({"_id": row_id}, {"_id": 0, "barn_id": 1, "feed_template_id": 1,
                                                             CARE_MARKER: 1}, session=session)
    meal = (row or {}).get("feed_template_id")
    if not isinstance(meal, str):
        return False
    kept = await db.task_templates.find(
        {"barn_id": row.get("barn_id"), "feed_horse_id": target, "feed_template_id": meal},
        {"_id": 0, CARE_MARKER: 1}, session=session).to_list(5)
    return bool(kept) and (CARE_MARKER in row or any(CARE_MARKER in k for k in kept))


async def care_bound_stays(db, *, barn_id: str, source: str, target: str, session=None) -> List[Dict[str, Any]]:
    """Every template of the old profile the run leaves for a hay instruction: chosen as the run chooses templates (by
    either field that names the horse, switched on or off), so the preview names each one the run will leave."""
    rows = await db.task_templates.find(
        {"barn_id": barn_id, "$or": [{"linked_horse_ids": source}, {"feed_horse_id": source}]},
        {"_id": 1, "id": 1, "feed_template_id": 1}, session=session).to_list(None)
    return [row for row in rows if await care_bound_meal(db, row["_id"], target, session)]


async def care_bound_meals(db, rows: List[Dict[str, Any]], barn_id: str) -> List[Dict[str, Any]]:
    """Those templates as the preview lists them, by the meal's own name."""
    out: List[Dict[str, Any]] = []
    for row in rows:
        meal = await db.feed_templates.find_one({"id": row.get("feed_template_id"), "barn_id": barn_id},
                                                {"_id": 0, "meal": 1}) or {}
        out.append({"kind": "recurring", "why": "hay_instruction_stays", "meal": meal.get("meal")})
    return out


async def _still_feeds(db, barn_id: str, template: Dict[str, Any], now: datetime, session=None) -> bool:
    """Whether feedings are still to come from this feed template: an ordinary one goes on making them while it is on,
    a hay instruction's while it is in force, whatever became of the one planned there (G-138: one stood down comes back
    when a record is withdrawn), and any one's planned feedings count until their window opens. Ending an instruction
    leaves none of these."""
    from core import care_hay_fed
    if CARE_MARKER in template:
        if await care_hay_fed.still_planned(db, barn_id=barn_id, binding_id=template[CARE_MARKER], now=now,
                                            session=session):
            return True
    elif template.get("active") is not False:
        return True
    rows = await db.tasks.find({"template_id": template.get("id"), "status": "scheduled"},
                               {"_id": 0, "window_start": 1, "scheduled_at": 1}, session=session).to_list(None)
    return any((_parse(row.get("window_start")) or _parse(row.get("scheduled_at")) or _FAR) > now for row in rows)


async def care_bound_refusals(db, *, barn_id: str, source: str, target: str,
                              now: Optional[datetime] = None, session=None) -> List[Dict[str, str]]:
    """What a merge would leave feeding the old profile for a hay instruction: that horse is the kept one, so the meal
    would be given twice, or only from a profile nobody opens. One refusal for each thing a person has to do first,
    naming its meals. Keeping the other profile is offered only where that merge would not be refused the same way."""
    now = now or datetime.now(timezone.utc)
    fields = {"_id": 0, "id": 1, "active": 1, CARE_MARKER: 1}
    ending: List[str] = []
    switching: List[str] = []
    finished: List[str] = []   # as switching, but this horse's own instruction has nothing left to give
    other_way = True
    for row in await care_bound_stays(db, barn_id=barn_id, source=source, target=target, session=session):
        kept = await db.task_templates.find({"barn_id": barn_id, "feed_horse_id": target,
                                             "feed_template_id": row.get("feed_template_id")}, fields,
                                            session=session).to_list(5)
        feeds = [await _still_feeds(db, barn_id, own, now, session) for own in kept]
        other_way = other_way and not any(feeds)   # of every such meal: that merge would be asked about each of them
        left = await db.task_templates.find_one({"_id": row["_id"]}, fields, session=session) or {}
        if not left or not await _still_feeds(db, barn_id, left, now, session):
            continue
        meal = await db.feed_templates.find_one({"id": row.get("feed_template_id"), "barn_id": barn_id},
                                                {"_id": 0, "meal": 1}, session=session) or {}
        (ending if CARE_MARKER in left else switching if any(feeds) else finished).append(
            str(meal.get("meal") or "same").strip())

    def meals(names: List[str]) -> str:
        names = sorted(set(names))
        return f"{' and '.join([', '.join(names[:-1]), names[-1]] if names[1:] else names)} meal{'s' if names[1:] else ''}"

    out: List[Dict[str, str]] = []
    if ending:
        many = len(set(ending)) > 1
        out.append({"code": "hay_instruction_left", "message": (
            f"The other profile has its own hay instruction{'s' if many else ''} for the {meals(ending)}. "
            f"End {'them' if many else 'it'} there first{', or keep that profile' if other_way else ''}.")})
    if switching:
        many = len(set(switching)) > 1
        out.append({"code": "hay_meal_left", "message": (
            f"This horse follows {'hay instructions' if many else 'a hay instruction'} for the {meals(switching)}, and "
            f"the other profile has its own feed task{'s' if many else ''} for {'them' if many else 'it'}. Switch "
            f"{'those' if many else 'that one'} off on the other profile first.")})
    if finished:
        many = len(set(finished)) > 1
        out.append({"code": "hay_instruction_finished", "message": (
            f"This horse's hay instruction{'s' if many else ''} for the {meals(finished)} {'have' if many else 'has'} no "
            f"feedings still to come, and the other profile has its own feed task{'s' if many else ''} for "
            f"{'them' if many else 'it'}. " + ("Keep that profile instead." if other_way else (
                f"Switch {'those' if many else 'that one'} off on the other profile first. This horse will then have no "
                f"feedings planned for {'those meals' if many else 'that meal'}.")))})
    return out


async def preview(db, *, barn_id: str, source: str, target: str, user: Optional[Dict[str, Any]], zone: Any) -> Dict[str, Any]:
    """The preview's ``same_work``: what will end as an exact double, the pairs to check, and the older feed tasks that
    move as they are (counted, never matched). Inside the preview's version, so a double that appears or goes since
    makes the merge ask again."""
    from core.horse_scope import fenced_horse_ids
    fenced = set(await fenced_horse_ids(db, user)) if user else set()
    will_end: List[Dict[str, Any]] = []
    check: List[Dict[str, Any]] = []
    context = {"zone": zone, "barn_id": barn_id, "source": source, "target": target}
    # Left whole for a hay instruction, with their tasks: listed once, by meal, never paired or ended as a double.
    staying = await care_bound_stays(db, barn_id=barn_id, source=source, target=target)
    staying_ids = {row.get("id") for row in staying} | {row["_id"] for row in staying}
    for collection in ("task_templates", "tasks"):
        candidates = await kept_work(db, collection, target)
        mine = {**open_query(collection, source), "barn_id": barn_id}
        for dup in await db[collection].find(mine, projection(collection)).to_list(5000):
            verdict, kept = best(collection, dup, candidates, **context)
            if verdict is None:
                continue
            if (dup.get("_id") in staying_ids if collection == "task_templates"
                    else dup.get("template_id") in staying_ids):
                continue
            item: Dict[str, Any] = {"kind": "recurring" if collection == "task_templates" else "task",
                                    "title": dup.get("title") if _visible(user, fenced, dup, kept) else None}
            if collection == "task_templates":
                item.update({"time": clock_time(dup, zone), "rrule": dup.get("rrule")})
            else:
                item["at"] = dup.get("scheduled_at")
            if verdict == "same":   # no count of its instances: the version must not change as time passes
                will_end.append(item)
                if collection == "task_templates":   # a touched occurrence: listed to check
                    for task in await touched_instances(db, dup):
                        # Where the kept template fills its slot it ends; otherwise it moves. A reassignment on it is
                        # not carried to the kept task (the lead's round-2 ruling): the reader checks that task's person.
                        fills = await kept_slot(db, barn_id, kept.get("id"), task)
                        check.append({"kind": "task", "at": task.get("scheduled_at"),
                                      "why": "touched_slot_kept" if fills else "touched",
                                      **({"person_not_carried": True} if fills and REASSIGNED_FIELD in task else {}),
                                      "title": task.get("title") if _visible(user, fenced, task, kept) else None})
            else:
                check.append({**item, "why": verdict})
    check.extend(await care_bound_meals(db, staying, barn_id))
    order = lambda item: (item["kind"], str(item.get("time") or item.get("at") or ""), str(item.get("title") or ""))  # noqa: E731
    older = await db.feed_tasks.count_documents({"barn_id": barn_id, "horse_id": source, "completed": {"$ne": True}})
    return {"will_end": sorted(will_end, key=order), "check": sorted(check, key=order), "older_feed_tasks": older}
