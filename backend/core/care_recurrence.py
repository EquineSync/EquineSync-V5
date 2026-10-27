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
  time), ``occurrence_slot`` (its barn-local date and its place among that
  day's occurrences, e.g. ``2026-10-29#0``) and ``template_revision``.
- A barn lead moving one occurrence marks it an ``occurrence_exception``. It
  keeps its slot: the materializer never fills that slot again, even after
  the template's time changes, so a moved dose is never given twice. Moving
  it back to its original time clears the mark. A template edit never
  deletes an exception.
- A template edit bumps the template's ``revision`` and keeps its stored
  start when none is given, as the preview assumes; occurrences kept from an
  earlier revision say so.
- What is already recorded is honoured whether or not the switch is on, so
  turning it off never brings a moved occurrence's slot back.

Off unless ``CARE_RECURRENCE_ENABLED`` is true for the environment.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

ENV = "CARE_RECURRENCE_ENABLED"
KEY_FIELD = "occurrence_key"
SLOT_FIELD = "occurrence_slot"
REVISION_FIELD = "template_revision"
EXCEPTION_FIELD = "occurrence_exception"
PREVIEW_LIMIT = 30


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _rule(template: Dict[str, Any], tz):
    """The template's rule, anchored exactly as TaskEngine._expand_rrule does."""
    from dateutil.rrule import rrulestr
    from task_engine import now_utc, parse_iso
    rule = template.get("rrule")
    if not rule:
        return None
    raw = template.get("dtstart")
    dtstart = parse_iso(raw) if raw else now_utc()
    if tz is not None:
        dtstart = dtstart.astimezone(tz) if dtstart.tzinfo else dtstart.replace(tzinfo=tz)
    try:
        return rrulestr(rule if rule.upper().startswith("RRULE") else f"RRULE:{rule}", dtstart=dtstart)
    except Exception:
        return None


def slots_for(template: Dict[str, Any], occurrences: List[datetime], tz) -> List[str]:
    """Each occurrence's barn-local date and its place among that day's occurrences."""
    rule = _rule(template, tz)
    out = []
    for occ in occurrences:
        local = occ.astimezone(tz)
        day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        ordinal = len(rule.between(day_start, local, inc=False)) if rule is not None else 0
        out.append(f"{local.date().isoformat()}#{ordinal}")
    return out


def stamp_occurrence(doc: Dict[str, Any], template: Dict[str, Any], slot: Optional[str]) -> Dict[str, Any]:
    doc[KEY_FIELD] = doc["scheduled_at"]
    if slot:
        doc[SLOT_FIELD] = slot
    doc[REVISION_FIELD] = int(template.get("revision") or 0)
    return doc


def taken(rows: List[Dict[str, Any]]):
    """Times and slots the materializer must not fill again."""
    times, slots = set(), set()
    for row in rows:
        for field in ("scheduled_at", KEY_FIELD):
            if row.get(field):
                times.add(row[field])
        if row.get(SLOT_FIELD):
            slots.add(row[SLOT_FIELD])
    return times, slots


def existing_query(tenant_id: str, barn_id: str, template_id: str, cutoff: str) -> Dict[str, Any]:
    """Occurrences that can still collide: by where they are now, or where they began."""
    return {"tenant_id": tenant_id, "barn_id": barn_id, "template_id": template_id,
            "$or": [{"scheduled_at": {"$gte": cutoff}}, {KEY_FIELD: {"$gte": cutoff}}]}


def replaceable_filter() -> Dict[str, Any]:
    """Future occurrences a template edit may replace: never one moved on its own."""
    return {EXCEPTION_FIELD: {"$ne": True}}


async def plan(engine, db, template: Dict[str, Any], *, tenant_id: str, barn_id: str, tz,
               rows: List[Dict[str, Any]], horizon: datetime):
    """The occurrences a materialization would add, with their slots."""
    occurrences = [o.astimezone(timezone.utc) for o in engine._expand_rrule(template, horizon, tz)]
    times, slots = taken(rows)
    use_slots = enabled() or bool(slots)
    occ_slots = slots_for(template, occurrences, tz) if use_slots else [None] * len(occurrences)
    from task_engine import iso
    return [(occ, slot) for occ, slot in zip(occurrences, occ_slots)
            if iso(occ) not in times and not (slot and slot in slots)]


async def preview(engine, db, *, barn_id: str, body, existing: Optional[Dict[str, Any]],
                  now: Optional[datetime] = None, limit: int = PREVIEW_LIMIT) -> Dict[str, Any]:
    from core.barn_clock import barn_zone
    from task_engine import DEFAULT_TENANT_ID, MATERIALIZE_HORIZON_DAYS, iso

    now = now or datetime.now(timezone.utc)
    tz = await barn_zone(db, barn_id)
    proposed = {**body.model_dump(), "id": (existing or {}).get("id") or "preview"}
    if not proposed.get("dtstart"):
        # The save keeps the stored start (or anchors a new template to now).
        proposed["dtstart"] = (existing or {}).get("dtstart") or iso(now)
    tenant_id = (existing or {}).get("tenant_id", DEFAULT_TENANT_ID)
    kept_rows: List[Dict[str, Any]] = []
    replaced: List[Dict[str, Any]] = []
    if existing:
        rows = await db.tasks.find(existing_query(tenant_id, barn_id, existing["id"],
                                                  iso(now - timedelta(days=1))), {"_id": 0}).to_list(2000)
        for row in rows:
            if (row.get("status") == "scheduled" and not row.get(EXCEPTION_FIELD)
                    and row.get("scheduled_at", "") > iso(now)):
                replaced.append(row)
            else:
                kept_rows.append(row)
    horizon = now + timedelta(days=MATERIALIZE_HORIZON_DAYS)
    added = await plan(engine, db, proposed, tenant_id=tenant_id, barn_id=barn_id, tz=tz,
                       rows=kept_rows, horizon=horizon)
    out: Dict[str, Any] = {
        "timezone": str(getattr(tz, "key", tz)),
        "rule": proposed.get("rrule"),
        "horizon_days": MATERIALIZE_HORIZON_DAYS,
        "occurrences": [{"local": o.astimezone(tz).isoformat(), "utc": iso(o),
                         "weekday": o.astimezone(tz).strftime("%A"), "slot": slot,
                         "already_past": o < now} for o, slot in added[:limit]],
        "more": len(added) > limit,
        "writes": "none",
    }
    if existing:
        out["edit"] = {
            "template_id": existing["id"],
            "current_revision": int(existing.get("revision") or 0),
            "would_replace": len(replaced),
            "would_keep": [{"task_id": r["id"], "scheduled_at": r["scheduled_at"], "slot": r.get(SLOT_FIELD),
                            "reason": ("moved on its own" if r.get(EXCEPTION_FIELD)
                                       else f"already {r.get('status')}" if r.get("status") != "scheduled"
                                       else "already due")}
                           for r in kept_rows][:limit],
        }
    return out
