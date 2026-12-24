"""One feeding a day, when one a changed hay instruction took off the plan is recorded all the same (FF-08-R003).

At 6:50 a change moves this morning's hay from 7:00 to 8:00. Someone at the stall still has the page that says 7:00:
they feed the horse and record it. That is what happened, so the record stands. The 8:00 feeding that replaced it must
then stop being work, or the horse is fed twice, and must be work again if the record turns out to be a mistake.

``settle`` runs after anything that changes whether a feeding counts as given: ``TaskEngine.complete_task``,
``void_completion`` and an outcome correction (core/care_task_outcomes.py). It goes by what is stored for that day and
not by what its caller did, so running it again changes nothing, and a resend finishes what a first try left undone.

* **Given** is one off the plan that stands recorded as completed. One skipped or refused gave no hay. A partial leaves
  the day's own feeding as work, as a partial on the plan leaves its feeding open (CARE_TASK_OUTCOMES_ENABLED).
* **What stops being work** is the instruction's own feeding for that day, unless someone started or recorded it: then
  both records stand. Being given to a person, or having a note, does not keep it: the horse has been fed, and both
  are still on it if it comes back.
* **It comes back** when nothing off the plan stands as given that day, the instruction still has that day and no later
  change has planned another feeding for it. It goes to the horse its template is on, and stays with whoever had it
  while they can still be given it.
* A feeding a person moved onto that day from another, or off it, is where they put it: it is left alone.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional
from zoneinfo import ZoneInfo

from pymongo import WriteConcern
from pymongo.read_concern import ReadConcern

from core import care_hay_change as change
from core import care_instruction_versions as w1

WAITING = frozenset({"scheduled", "due", "overdue"})   # to do, and not started; a withdrawn record stores the last two


def _planned_id(version: Mapping[str, Any], day: date, *, barn_id: str, template_id: str) -> Optional[str]:
    """The id of the feeding this version plans on that day, wherever a person has moved it since."""
    start = datetime(day.year, day.month, day.day, tzinfo=ZoneInfo(version["zone"]))
    first, last = w1.stamp(start), w1.stamp(start + timedelta(days=1))
    try:
        due = w1.due_instants(SimpleNamespace(effective_from=first, as_of=first, effective_until=last, horizon=last,
                                              zone=version["zone"], local_time=version["local_time"]))
    except w1.CareAssignmentHeld:   # that clock time doesn't happen, or happens twice, that day: it was never planned
        return None
    return w1._id("occurrence", [w1.TENANT, barn_id, template_id, due[0]]) if due else None


def decide(rows: List[Dict[str, Any]], own: set, covered) -> Dict[str, Optional[Dict[str, Any]]]:
    """{"given", "down", "back"}: what was given off the plan, and the feeding that so stops or starts being work.
    ``rows``: every feeding standing on the day; ``own``: the ids planned for it; ``covered``: whether the instruction
    still has the moment a feeding stands at."""
    given = next((r for r in rows if r.get("status") == "completed" and r.get("cancel_reason") in change.OURS), None)
    if given:
        return {"given": given, "back": None,
                "down": next((r for r in rows if r["_id"] in own and r.get("status") in WAITING), None)}
    has_one = any(r["_id"] in own and not change.fed_nobody(r) for r in rows)
    back = [r for r in rows if r["_id"] in own and r.get("status") == "cancelled"
            and r.get("cancel_reason") == change.FED_REASON and covered(r)]
    return {"given": None, "down": None, "back": back[-1] if back and not has_one else None}


async def settle(db, task: Mapping[str, Any], *, actor_id: Optional[str]) -> None:
    """Put that feeding's day right. Nothing for any task but one a hay change took off the plan."""
    if not isinstance(task.get(w1.MARKER), str):
        return
    scope = {"tenant_id": w1.TENANT, "barn_id": task["barn_id"], w1.MARKER: task[w1.MARKER]}
    # Read again: a change may have taken it off the plan while it was being recorded.
    row = await db.tasks.find_one({**scope, "id": task["id"]}, {"_id": 0, "cancel_reason": 1})
    if (row or {}).get("cancel_reason") not in change.OURS:
        return

    async def apply(session):
        await _settle_once(db, scope, task["id"], actor_id, session)
    async with await db.client.start_session() as session:
        await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                       write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


async def _settle_once(db, scope: Dict[str, Any], task_id: str, actor_id: Optional[str], session) -> None:
    from core import care_task_outcomes as outcomes

    now = w1.stamp(datetime.now(timezone.utc))
    row = await db.tasks.find_one({**scope, "id": task_id}, session=session) or {}
    # Written, not only read: every change of this instruction writes its template too, so one saved at this moment
    # and this can't both go by the day as it was.
    template = await db.task_templates.find_one_and_update(
        {**scope, "id": row.get("template_id")}, {"$set": {"updated_at": now}}, session=session)
    versions = {v["id"]: v for v in await db.care_instruction_versions.find(scope, session=session).to_list(None)}
    version = versions.get(row.get("instruction_version_id"))
    if not template or not version:
        return
    clock, at = ZoneInfo(version["zone"]), w1.utc(row["scheduled_at"])
    day = at.astimezone(clock).date()
    near = await db.tasks.find({**scope, "template_id": template["id"], "scheduled_at": {
        "$gte": w1.stamp(at - timedelta(days=2)), "$lt": w1.stamp(at + timedelta(days=2))}}, session=session).to_list(None)
    rows = sorted((r for r in near if w1.utc(r["scheduled_at"]).astimezone(clock).date() == day),
                  key=lambda r: w1.utc(r["scheduled_at"]))
    own = {_planned_id(v, day, barn_id=scope["barn_id"], template_id=template["id"]) for v in versions.values()}
    selection = await db.care_instruction_selections.find_one(scope, session=session) or {}

    def covered(feeding):
        when = w1.utc(feeding["scheduled_at"])
        return any(w1.utc(i["from"]) <= when < w1.utc(i["until"]) for i in selection.get("intervals") or [])
    found = decide(rows, own, covered)
    if found["down"]:
        moved, write = found["down"], {"$set": {"status": "cancelled", "cancel_reason": change.FED_REASON, "updated_at": now}}
    elif found["back"]:
        moved = found["back"]
        started = await db.task_completions.find_one(
            {"task_id": moved["id"], "barn_id": scope["barn_id"], "voided": {"$ne": True}, outcomes.PROGRESS_FIELD: True},
            {"_id": 1}, session=session)
        horse = await db.horses.find_one({"id": template["feed_horse_id"], "barn_id": scope["barn_id"]}, session=session)
        fields = {"status": outcomes.OPEN_STATUS if started else "scheduled", "updated_at": now,
                  "linked_horse_ids": [template["feed_horse_id"]]}
        person = moved.get("assignee_user_id")
        if person and person not in await change.can_act(db, scope["barn_id"], horse, [moved], session):
            fields["assignee_user_id"] = None
        write = {"$set": fields, "$unset": {"cancel_reason": ""}}
    else:
        return
    await db.tasks.update_one({"_id": moved["_id"]}, write, session=session)
    event_id = "ev_" + uuid.uuid4().hex
    await db.task_events.insert_one({
        "_id": event_id, "id": event_id, "tenant_id": w1.TENANT, "barn_id": scope["barn_id"],
        "event_type": change.EVENT_TYPE, "task_id": moved["id"], "category": change.EVENT_CATEGORY,
        "subject_horse_ids": [template["feed_horse_id"]], "location_id": None, "actor_user_id": actor_id,
        "occurred_at": now, "payload_snapshot": {"status": write["$set"]["status"],
                                                 "given_task_id": (found["given"] or {}).get("id")}}, session=session)
