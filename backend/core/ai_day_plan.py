"""B1 day plan: "What needs attention today?" (FF-38-R011, Barn Operations package).

Behind ``AI_FEATURES=assistant_day_plan``. Founder answer B23 (27 Oct 2026):
barn owners and managers see the whole barn; grooms see only the tasks assigned
to them. Each further source is included only for readers its own route admits:

- open tasks for the barn's day, plus earlier ones still open (``/tasks/today``);
- unacknowledged missed care and active stall rest (``/care/missed``,
  ``/care/stall-rest``: care_lifecycle.STAFF);
- today's shift handoffs (``staff:read``, as the handoff reports).

The model ranks nothing by health and changes nothing; see core/ai_cited_summaries.py.
"""
from __future__ import annotations

from datetime import datetime, timezone

from core.ai_cited_summaries import Spec, fail, text
from core.ai_features import ASSISTANT_DAY_PLAN
from core.barn_scope import BARN_MANAGEMENT_ROLES, role_of
from core.tenancy import resolve_barn_id

FEATURE = ASSISTANT_DAY_PLAN
GROOM = "groom"
ROLES = BARN_MANAGEMENT_ROLES | {GROOM}
TERMINAL = ("completed", "skipped", "cancelled")
MAX_TASKS = 40
MAX_CARE = 15
MAX_HANDOFFS = 10
TASK_FIELDS = ("title", "category", "status", "priority", "scheduled_at")
HANDOFF_FIELDS = ("area", "summary", "open_items", "priority", "status")


async def actor(db, user):
    from core.ai_workflows import current_actor
    reader = await current_actor(db, user)
    if role_of(reader) not in ROLES:
        fail("The day plan is for barn owners, managers and grooms.", 403)
    return reader


async def _horse_names(db, barn_id, ids):
    if not ids:
        return {}
    rows = await db.horses.find({"barn_id": barn_id, "id": {"$in": sorted(ids)}}, {"_id": 0, "id": 1, "name": 1, "barn_name": 1}).to_list(500)
    return {row["id"]: row.get("barn_name") or row.get("name") for row in rows}


async def sources(db, reader):
    from core.barn_clock import barn_zone, local_day_bounds
    from core.helpers import iso
    from core.permissions import can
    from routes.care_lifecycle import STAFF as CARE_READERS
    from task_engine import DEFAULT_TENANT_ID

    barn_id = resolve_barn_id(reader)
    zone = await barn_zone(db, barn_id)
    now = datetime.now(timezone.utc)
    start, end = local_day_bounds(now, zone)
    own_only = role_of(reader) == GROOM
    query = {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "status": {"$nin": list(TERMINAL)},
             "scheduled_at": {"$lt": iso(end)}}
    if own_only:
        query["assignee_user_id"] = reader["id"]
    tasks = await db.tasks.find(query, {"_id": 0}).to_list(1000)
    # Overdue first, then by time; the cap keeps the oldest open work in view.
    tasks.sort(key=lambda t: (str(t.get("scheduled_at") or "") >= iso(start), str(t.get("scheduled_at") or ""), t["id"]))
    shown = tasks[:MAX_TASKS]
    omitted = len(tasks) - len(shown)
    names = await _horse_names(db, barn_id, {h for t in shown for h in (t.get("linked_horse_ids") or [])})
    rows = []
    for task in shown:
        values = {key: text(task.get(key), 300) for key in TASK_FIELDS if task.get(key) not in (None, "")}
        values["overdue"] = str(task.get("scheduled_at") or "") < iso(now)
        values["horses"] = [names[h] for h in (task.get("linked_horse_ids") or []) if h in names]
        rows.append({"id": "task:" + task["id"], "kind": "open_task", "label": task.get("title") or "Open task",
                     "values": values, "as_of": task.get("updated_at")})
    scope = {"barn_day": start.astimezone(zone).date().isoformat(), "timezone": str(zone.key),
             "view": "assigned_tasks" if own_only else "whole_barn"}
    if own_only:
        return {"scope": scope, "sources": rows, "omitted": omitted}

    if role_of(reader) in CARE_READERS:
        misses = await db.care_misses.find({"barn_id": barn_id, "acknowledged_at": None}, {"_id": 0}).sort("missed_at", -1).to_list(MAX_CARE)
        orders = await db.stall_rest_orders.find({"barn_id": barn_id, "ended_at": None}, {"_id": 0}).sort("started_at", -1).to_list(MAX_CARE)
        names = await _horse_names(db, barn_id, {h for m in misses for h in (m.get("horse_ids") or [])} | {o.get("horse_id") for o in orders if o.get("horse_id")})
        for miss in misses:
            rows.append({"id": "miss:" + miss["id"], "kind": "missed_care", "label": f"Missed: {miss.get('task_title') or miss.get('category') or 'care'}",
                         "values": {"category": text(miss.get("category"), 100), "scheduled_at": miss.get("scheduled_at"),
                                    "missed_at": miss.get("missed_at"),
                                    "horses": [names[h] for h in (miss.get("horse_ids") or []) if h in names]},
                         "as_of": miss.get("missed_at")})
        for order in orders:
            horse = names.get(order.get("horse_id")) or order.get("horse_name")
            rows.append({"id": "stall_rest:" + order["id"], "kind": "stall_rest", "label": f"Stall rest: {horse or 'a horse'}",
                         "values": {"horse": horse, "reason": text(order.get("reason"), 300), "review_date": order.get("review_date"),
                                    "turnout": text((order.get("restrictions") or {}).get("turnout"), 100),
                                    "started_at": order.get("started_at")},
                         "as_of": order.get("created_at")})
    if can(reader, "staff:read"):
        today = scope["barn_day"]
        handoffs = await db.shift_handoff_reports.find({"barn_id": barn_id, "archived_at": {"$exists": False},
                                                        "data.shift_date": today}, {"_id": 0}).to_list(100)
        for row in sorted(handoffs, key=lambda r: r["id"])[:MAX_HANDOFFS]:
            data = row.get("data") or {}
            rows.append({"id": "handoff:" + row["id"], "kind": "recorded_handoff",
                         "label": f"Handoff {data.get('area') or ''}".strip(),
                         "values": {key: text(data.get(key), 1000) for key in HANDOFF_FIELDS if data.get(key) not in (None, "")},
                         "as_of": row.get("updated_at") or row.get("created_at")})
    return {"scope": scope, "sources": rows, "omitted": omitted}


SPEC = Spec(
    kind="day-plan", feature=FEATURE, label="Today's day plan", actor=actor, sources=sources,
    prompt=("List what needs attention today from the separately identified open tasks, missed care, stall-rest "
            "orders and shift handoffs. Put overdue and missed items first, then the rest in time order. "
            "Rank by time and recorded priority only, never by a judgement of a horse's health."),
)
