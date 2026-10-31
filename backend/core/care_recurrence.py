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
- A kept task (moved, done or already due) stands in for its slot only
  while that day keeps the same number of occurrences, recorded as
  ``occurrence_day_count``; a rule that adds or drops a time of day falls
  back to exact times, so no slot swallows a different dose.
- What is already recorded is honoured whether or not the switch is on, so
  turning it off never brings a moved occurrence's slot back.

Daylight-saving notes: occurrences are counted once per real instant (a spring-forward day's skipped 02:30 is the
03:30 occurrence itself). A dtstart on the repeated 01:30 of a fall-back day makes its first occurrence at the first
01:30, an hour before it (how dateutil reads an ambiguous start); left as is.

Off unless ``CARE_RECURRENCE_ENABLED`` is true for the environment.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

ENV = "CARE_RECURRENCE_ENABLED"
KEY_FIELD = "occurrence_key"
SLOT_FIELD = "occurrence_slot"
DAY_COUNT_FIELD = "occurrence_day_count"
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


def slots_for(template: Dict[str, Any], occurrences: List[datetime], tz) -> List[tuple]:
    """Each occurrence's (slot, day count): its barn-local date and place among
    that day's occurrences, and how many occurrences that day has."""
    rule = _rule(template, tz)
    out = []
    for occ in occurrences:
        local = occ.astimezone(tz)
        day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        if rule is None:
            ordinal, count = 0, 1
        else:
            # A day runs from its midnight (included) to the next (excluded).
            next_day = day_start + timedelta(days=1)
            day = [o for o in rule.between(day_start, next_day, inc=True) if o < next_day]
            # Ranked by real instant, not clock time: on a spring-forward day the rule's skipped 02:30 is the 03:30
            # occurrence itself, never an earlier one (aware times sharing a zone compare by clock time in Python).
            at = occ.astimezone(timezone.utc)
            ordinal = len([o for o in day if o.astimezone(timezone.utc) < at])
            count = len(day) or 1
        out.append((f"{local.date().isoformat()}#{ordinal}", count))
    return out


def stamp_occurrence(doc: Dict[str, Any], template: Dict[str, Any], slot) -> Dict[str, Any]:
    doc[KEY_FIELD] = doc["scheduled_at"]
    if slot:
        doc[SLOT_FIELD], doc[DAY_COUNT_FIELD] = slot
    doc[REVISION_FIELD] = int(template.get("revision") or 0)
    return doc


def taken(rows: List[Dict[str, Any]]):
    """Times the materializer must not fill again, and recorded slots with the
    day count they were made under."""
    times, slots = set(), {}
    for row in rows:
        for field in ("scheduled_at", KEY_FIELD):
            if row.get(field):
                times.add(row[field])
        if row.get(SLOT_FIELD):
            slots[row[SLOT_FIELD]] = row.get(DAY_COUNT_FIELD)
    return times, slots


def existing_query(tenant_id: str, barn_id: str, template_id: str, cutoff: str) -> Dict[str, Any]:
    """Occurrences that can still collide: by where they are now, or where they began."""
    return {"tenant_id": tenant_id, "barn_id": barn_id, "template_id": template_id,
            "$or": [{"scheduled_at": {"$gte": cutoff}}, {KEY_FIELD: {"$gte": cutoff}}]}


def rows_cutoff(now: datetime, tz) -> datetime:
    """Kept occurrences are read from barn-local midnight of the day the one-day look-back starts in, so a day's
    earlier tasks count against it, not only those inside the last 24 hours."""
    from datetime import time as _time
    start = now - timedelta(days=1)
    if tz is None:
        return start
    return datetime.combine(start.astimezone(tz).date(), _time.min, tzinfo=tz).astimezone(timezone.utc)


def replaceable_filter() -> Dict[str, Any]:
    """Future occurrences a template edit may replace: never one moved on its own."""
    return {EXCEPTION_FIELD: {"$ne": True}}


async def plan(engine, db, template: Dict[str, Any], *, tenant_id: str, barn_id: str, tz,
               rows: List[Dict[str, Any]], horizon: datetime):
    """The occurrences a materialization would add, with their (slot, day count).

    A kept task stands in for its slot only while its day still has the same
    number of occurrences: a time change keeps one task a day, and a rule that
    adds or drops a time of day never lets an old slot swallow a different dose."""
    from task_engine import iso
    occurrences = _distinct([o.astimezone(timezone.utc) for o in engine._expand_rrule(template, horizon, tz)])
    times, slots = taken(rows)
    use_slots = enabled() or bool(slots)
    occ_slots = slots_for(template, occurrences, tz) if use_slots else [None] * len(occurrences)

    def blocked(occ, slot) -> bool:
        if iso(occ) in times:
            return True
        return bool(slot) and slot[0] in slots and slots[slot[0]] == slot[1]

    added = [(occ, slot) for occ, slot in zip(occurrences, occ_slots) if not blocked(occ, slot)]
    if not use_slots and rows:
        from task_engine import now_utc
        start = rows_cutoff(now_utc(), tz)  # whole barn-local days, the same span the kept rows were read for
        added = _within_each_days_count(added, day_counts(template, start, horizon, tz), rows, tz)
    return added


# Every materialized task records how many occurrences its rule had that barn-local day. A day is held to that number
# only while every kept task on it was made under the same count: a rule that adds or drops a time of day falls back
# to exact times, as slots do. A separate field from DAY_COUNT_FIELD, so stamping it never turns slots on.
RULE_DAY_COUNT = "rule_day_count"


def day_counts(template: Dict[str, Any], start: datetime, horizon: datetime, tz) -> Dict[Any, int]:
    """The rule's number of occurrences on each barn-local day from ``start``, each day counted in full: the horizon's
    own day runs to its local midnight, so a day half past the horizon is never counted short."""
    from datetime import time as _time
    last = (horizon.astimezone(tz) if tz else horizon).date() + timedelta(days=1)
    end = datetime.combine(last, _time.min, tzinfo=tz).astimezone(timezone.utc) if tz else \
        datetime.combine(last, _time.min, tzinfo=timezone.utc)
    counts: Dict[Any, int] = {}
    for occ in _expand_from(template, start, end, tz):
        d = occ.astimezone(tz).date() if tz else occ.date()
        counts[d] = counts.get(d, 0) + 1
    return counts


def stamp_rule_day_count(doc: Dict[str, Any], counts: Dict[Any, int], occ: datetime, tz) -> None:
    d = occ.astimezone(tz).date() if tz else occ.date()
    if d in counts:
        doc[RULE_DAY_COUNT] = counts[d]


def _expand_from(template: Dict[str, Any], start: datetime, horizon: datetime, tz) -> List[datetime]:
    """The rule's occurrences from ``start``, in the barn's time, the way task_engine._expand_rrule reads them."""
    from dateutil.rrule import rrulestr
    from task_engine import parse_iso
    rule, raw = template.get("rrule"), template.get("dtstart")
    if not rule or not raw:
        return [parse_iso(raw)] if raw else []
    dtstart = parse_iso(raw)
    if tz is not None:
        dtstart = dtstart.astimezone(tz) if dtstart.tzinfo else dtstart.replace(tzinfo=tz)
    try:
        found = rrulestr(rule if rule.upper().startswith("RRULE") else f"RRULE:{rule}", dtstart=dtstart)
    except Exception:
        return []
    return _distinct([o.astimezone(timezone.utc) for o in found.between(start, horizon, inc=True)])[:2000]


def _distinct(occurrences: List[datetime]) -> List[datetime]:
    """One occurrence per real instant. On a spring-forward day a rule's skipped clock time (02:30) is the same instant
    as the hour after it (03:30), so a rule naming both, or an hourly one, would otherwise make two tasks at once."""
    seen, out = set(), []
    for occ in occurrences:
        if occ not in seen:
            seen.add(occ)
            out.append(occ)
    return out


def _within_each_days_count(added, wanted, rows, tz):
    """Without slots a kept task blocks only its own exact time, so an edited time used to land beside the day's kept
    task: a second dose that day (overdue at once when the new time had passed). A barn-local day whose kept tasks were
    all made under the rule's current count of occurrences that day now never holds more than that count; a day the
    edit emptied (its old time was still ahead) gets its new time. A day with a task made under another count (a time
    of day added or dropped), or made before counts were recorded, keeps exact times, as with slots. Future
    occurrences fill a day's free places first."""
    from collections import Counter
    from task_engine import now_utc, parse_iso

    def day(value):
        return value.astimezone(tz).date() if tz else value.date()

    kept = Counter()
    same_count = {}
    for row in rows:
        try:
            d = day(parse_iso(row["scheduled_at"]))
        except (KeyError, TypeError, ValueError):
            continue
        kept[d] += 1
        same_count[d] = same_count.get(d, True) and row.get(RULE_DAY_COUNT) == wanted.get(d)
    now = now_utc()
    room = {d: wanted[d] - kept[d] for d in wanted}
    out = []
    for occ, slot in sorted(added, key=lambda pair: (pair[0] < now, pair[0])):  # future first, then past
        d = day(occ)
        if not same_count.get(d, True):  # a kept task from another count, or from before counts: exact times
            out.append((occ, slot))
        elif room.get(d, 0) > 0:
            room[d] -= 1
            out.append((occ, slot))
    return sorted(out, key=lambda pair: pair[0])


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
                                                  iso(rows_cutoff(now, tz))), {"_id": 0}).to_list(2000)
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
                         "weekday": o.astimezone(tz).strftime("%A"), "slot": slot[0] if slot else None,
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
