"""Recurrence preview and one-occurrence exceptions (FF-21-R002).

QR-028: barns schedule recurring care routines. Before a recurring care task
is published or edited, the people setting it up see the actual local dates
and times it will produce and what an edit would replace. Changing one
occurrence preserves every other date and the template version that
occurrence was made from.

With the lane on:

- ``POST /api/task-templates/preview`` returns the next occurrences of a
  proposed template in the barn's own time zone (and UTC), the rule's end if
  it has one, and, for an edit of an existing template, which future
  occurrences the edit would replace and which it keeps: anything started,
  done or moved on its own. It writes nothing.
- Every materialized occurrence records ``occurrence_key`` (its original
  slot) and ``template_revision``. Moving one occurrence marks it an
  ``occurrence_exception``; the materializer never re-creates its original
  slot, and a template edit never deletes it.
- A template edit bumps the template's ``revision``; occurrences kept from an
  earlier revision say so.

Off unless ``CARE_RECURRENCE_ENABLED`` is true for the environment.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

ENV = "CARE_RECURRENCE_ENABLED"
KEY_FIELD = "occurrence_key"
REVISION_FIELD = "template_revision"
EXCEPTION_FIELD = "occurrence_exception"
PREVIEW_LIMIT = 30


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def stamp_occurrence(doc: Dict[str, Any], template: Dict[str, Any]) -> Dict[str, Any]:
    """Record the slot an occurrence was made for and the template revision."""
    doc[KEY_FIELD] = doc["scheduled_at"]
    doc[REVISION_FIELD] = int(template.get("revision") or 0)
    return doc


def taken_slots(rows: List[Dict[str, Any]]) -> set:
    """Slots the materializer must not fill again: where a task is now, and
    where a moved occurrence was originally scheduled."""
    slots = set()
    for row in rows:
        if row.get("scheduled_at"):
            slots.add(row["scheduled_at"])
        if row.get(KEY_FIELD):
            slots.add(row[KEY_FIELD])
    return slots


def replaceable_filter() -> Dict[str, Any]:
    """Future occurrences a template edit may replace: untouched ones only."""
    return {EXCEPTION_FIELD: {"$ne": True}}


async def preview(engine, db, *, barn_id: str, body, existing: Optional[Dict[str, Any]],
                  now: Optional[datetime] = None, limit: int = PREVIEW_LIMIT) -> Dict[str, Any]:
    from core.barn_clock import barn_zone
    from task_engine import iso, parse_iso

    now = now or datetime.now(timezone.utc)
    tz = await barn_zone(db, barn_id)
    proposed = body.model_dump()
    if not proposed.get("dtstart"):
        proposed["dtstart"] = (existing or {}).get("dtstart") or iso(now)
    horizon = now + timedelta(days=366)
    times = [o.astimezone(timezone.utc) for o in engine._expand_rrule({**proposed, "id": "preview"}, horizon, tz)]
    times = [t for t in times if t >= now - timedelta(minutes=1)]
    out: Dict[str, Any] = {
        "timezone": str(getattr(tz, "key", tz)),
        "rule": proposed.get("rrule"),
        "occurrences": [{"local": t.astimezone(tz).isoformat(), "utc": iso(t),
                         "weekday": t.astimezone(tz).strftime("%A")} for t in times[:limit]],
        "more": len(times) > limit,
        "writes": "none",
    }
    if existing:
        future = await db.tasks.find(
            {"tenant_id": existing.get("tenant_id", "default"), "barn_id": barn_id,
             "template_id": existing["id"], "scheduled_at": {"$gt": iso(now)}},
            {"_id": 0}).to_list(2000)
        replaced = [r for r in future if r.get("status") == "scheduled" and not r.get(EXCEPTION_FIELD)]
        kept = [r for r in future if r not in replaced]
        out["edit"] = {
            "template_id": existing["id"],
            "current_revision": int(existing.get("revision") or 0),
            "would_replace": len(replaced),
            "would_keep": [{"task_id": r["id"], "scheduled_at": r["scheduled_at"],
                            "reason": "moved on its own" if r.get(EXCEPTION_FIELD) else f"already {r.get('status')}"}
                           for r in kept][:limit],
        }
    return out
