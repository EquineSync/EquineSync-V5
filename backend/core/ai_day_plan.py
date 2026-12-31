"""B1 day plan: "What needs attention today?" (FF-38-R011, Barn Operations package).

Behind ``AI_FEATURES=assistant_day_plan``. Founder answer B23 (27 Oct 2026):
barn owners and managers see the whole barn; grooms see only the tasks assigned
to them. Each further source is included only for readers its own route admits:

- open tasks for the barn's day, plus earlier ones still open (``/tasks/today``), less those of a horse whose
  owner removed the reader (FD-27, as ``/tasks/today`` also leaves out with core/horse_scope's ``fence_clause``);
- unacknowledged missed care and active stall rest (``/care/missed``,
  ``/care/stall-rest``: care_lifecycle.STAFF);
- today's shift handoffs (``staff:read``, as the handoff reports).

The model ranks nothing by health and changes nothing; see core/ai_cited_summaries.py.
"""
from __future__ import annotations

from datetime import datetime, timezone

from core.ai_cited_summaries import Spec, fail
from core.ai_features import ASSISTANT_DAY_PLAN
from core.ai_minor_names import barn_minor_names, horse_name_sent, redactor, scrub, task_title_sent
from core.barn_scope import BARN_MANAGEMENT_ROLES, role_of
from core.tenancy import resolve_barn_id

FEATURE = ASSISTANT_DAY_PLAN
GROOM = "groom"
ROLES = BARN_MANAGEMENT_ROLES | {GROOM}
TERMINAL = ("completed", "skipped", "cancelled")
TODAY_TASKS = 25  # today's open tasks always get these slots,
EARLIER_TASKS = 10  # so open work left from earlier days cannot crowd them out
MAX_CARE = 10
MAX_HANDOFFS = 8
TASK_FIELDS = ("title", "category", "status", "priority", "scheduled_at")
HANDOFF_FIELDS = ("area", "summary", "open_items", "priority", "status")


async def actor(db, user):
    from core.ai_workflows import current_actor
    reader = await current_actor(db, user)
    if role_of(reader) not in ROLES:
        fail("The day plan is for barn owners, managers and grooms.", 403)
    return reader


async def _horse_names(db, barn_id, ids, clean):
    """{horse id: its name as it may be sent}"""
    if not ids:
        return {}
    rows = await db.horses.find({"barn_id": barn_id, "id": {"$in": sorted(ids)}}, {"_id": 0, "id": 1, "name": 1, "barn_name": 1}).to_list(500)
    return {row["id"]: horse_name_sent(row.get("barn_name") or row.get("name"), clean) for row in rows}


async def _left_out(collection, query, shown):
    # Counted after the read; a row closed in between must not make it negative.
    return max(0, await collection.count_documents(query) - len(shown))


async def sources(db, reader):
    from core.barn_clock import barn_zone, local_day_bounds
    from core.helpers import iso
    from core.permissions import can
    from routes.care_lifecycle import STAFF as CARE_READERS
    from task_engine import DEFAULT_TENANT_ID, TaskEngine

    barn_id = resolve_barn_id(reader)
    zone = await barn_zone(db, barn_id)
    now = datetime.now(timezone.utc)
    start, end = local_day_bounds(now, zone)
    own_only = role_of(reader) == GROOM
    from core.horse_scope import fenced_horse_ids
    fenced = await fenced_horse_ids(db, reader)   # FD-27: nothing about a horse whose owner removed the reader
    base = {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "status": {"$nin": list(TERMINAL)}}
    if fenced:
        base["linked_horse_ids"] = {"$nin": fenced}
    if own_only:
        base["assignee_user_id"] = reader["id"]
    today_q = {**base, "scheduled_at": {"$gte": iso(start), "$lt": iso(end)}}
    earlier_q = {**base, "scheduled_at": {"$lt": iso(start)}}
    # The id breaks ties, so the same rows are shown on every read (recurring care shares times).
    by_time = [("scheduled_at", 1), ("id", 1)]
    today = await db.tasks.find(today_q, {"_id": 0}).sort(by_time).limit(TODAY_TASKS).to_list(TODAY_TASKS)
    # The oldest open work is kept in view; anything newer past the cap is counted.
    earlier = await db.tasks.find(earlier_q, {"_id": 0}).sort(by_time).limit(EARLIER_TASKS).to_list(EARLIER_TASKS)
    omitted = await _left_out(db.tasks, today_q, today) + await _left_out(db.tasks, earlier_q, earlier)
    clean = redactor(await barn_minor_names(db, reader))
    names = await _horse_names(db, barn_id, {h for t in today + earlier for h in (t.get("linked_horse_ids") or [])}, clean)
    rows = []
    # Earlier days' open work first (oldest first), then today's in time order.
    for task, earlier_day in [(t, True) for t in earlier] + [(t, False) for t in today]:
        # The Today page's own status, derived from the task's window.
        status = TaskEngine._derive_status(task, now)
        values = {key: clean(task.get(key), 300) for key in TASK_FIELDS if task.get(key) not in (None, "")}
        title = task_title_sent(task.get("title"), task.get("category"), clean)
        if "title" in values:
            values["title"] = clean(title, 300)
        values.update(status=status, overdue=status == "overdue", earlier_day=earlier_day,
                      horses=[names[h] for h in (task.get("linked_horse_ids") or []) if h in names])
        rows.append({"id": "task:" + task["id"], "kind": "open_task", "label": clean(title, 120) or "Open task",
                     "values": values, "as_of": task.get("updated_at")})
    scope = {"barn_day": start.astimezone(zone).date().isoformat(), "timezone": str(zone.key),
             "view": "assigned_tasks" if own_only else "whole_barn"}
    if own_only:
        return {"scope": scrub(scope, clean), "sources": [scrub(row, clean) for row in rows], "omitted": omitted}

    if role_of(reader) in CARE_READERS:
        miss_q, order_q = {"barn_id": barn_id, "acknowledged_at": None}, {"barn_id": barn_id, "ended_at": None}
        if fenced:
            miss_q["horse_ids"], order_q["horse_id"] = {"$nin": fenced}, {"$nin": fenced}
        misses = await db.care_misses.find(miss_q, {"_id": 0}).sort([("missed_at", -1), ("id", 1)]).limit(MAX_CARE).to_list(MAX_CARE)
        orders = await db.stall_rest_orders.find(order_q, {"_id": 0}).sort([("started_at", -1), ("id", 1)]).limit(MAX_CARE).to_list(MAX_CARE)
        omitted += await _left_out(db.care_misses, miss_q, misses) + await _left_out(db.stall_rest_orders, order_q, orders)
        names = await _horse_names(db, barn_id, {h for m in misses for h in (m.get("horse_ids") or [])} | {o.get("horse_id") for o in orders if o.get("horse_id")}, clean)
        for miss in misses:
            missed = task_title_sent(miss.get("task_title"), miss.get("category"), clean) or miss.get("category") or "care"
            rows.append({"id": "miss:" + miss["id"], "kind": "missed_care", "label": clean(f"Missed: {missed}", 120),
                         "values": {"category": clean(miss.get("category"), 100), "scheduled_at": miss.get("scheduled_at"),
                                    "missed_at": miss.get("missed_at"),
                                    "horses": [names[h] for h in (miss.get("horse_ids") or []) if h in names]},
                         "as_of": miss.get("missed_at")})
        for order in orders:
            horse = names.get(order.get("horse_id")) or horse_name_sent(order.get("horse_name"), clean)
            rows.append({"id": "stall_rest:" + order["id"], "kind": "stall_rest", "label": clean(f"Stall rest: {horse or 'a horse'}", 120),
                         "values": {"horse": horse, "reason": clean(order.get("reason"), 300), "review_date": order.get("review_date"),
                                    "turnout": clean((order.get("restrictions") or {}).get("turnout"), 100),
                                    "started_at": order.get("started_at")},
                         "as_of": order.get("created_at")})
    if can(reader, "staff:read"):
        handoff_q = {"barn_id": barn_id, "archived_at": {"$exists": False}, "data.shift_date": scope["barn_day"]}
        handoffs = await db.shift_handoff_reports.find(handoff_q, {"_id": 0}).sort([("id", 1)]).limit(MAX_HANDOFFS).to_list(MAX_HANDOFFS)
        omitted += await _left_out(db.shift_handoff_reports, handoff_q, handoffs)
        for row in handoffs:
            data = row.get("data") or {}
            rows.append({"id": "handoff:" + row["id"], "kind": "recorded_handoff",
                         "label": clean(f"Handoff {data.get('area') or ''}".strip(), 120),
                         "values": {key: clean(data.get(key), 1000) for key in HANDOFF_FIELDS if data.get(key) not in (None, "")},
                         "as_of": row.get("updated_at") or row.get("created_at")})
    return {"scope": scrub(scope, clean), "sources": [scrub(row, clean) for row in rows], "omitted": omitted}


SPEC = Spec(
    kind="day-plan", feature=FEATURE, label="Today's day plan", actor=actor, sources=sources,
    prompt=("List what needs attention today from the separately identified open tasks, missed care, stall-rest "
            "orders and shift handoffs. Put overdue and missed items first, then the rest in time order. "
            "Rank by time and recorded priority only, never by a judgement of a horse's health."),
)
