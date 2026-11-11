"""Observational Wellness Pulse (FF-11-R006).

A short, dated account of what has been recorded about one horse over a
window of the barn's calendar days, for the people who already read the
horse's owner view. It summarizes only sources those readers can already
open:

- recorded care: completed care events in the owner-visible categories
  (task_engine.OWNER_VISIBLE_EVENT_TYPES / OWNER_VISIBLE_CATEGORIES, the
  owner timeline's own filter), counted by outcome;
- daily checks: the barn's recorded feed, hay, water, bedding and general
  checks, counted by check and by the status staff recorded (founder, 31 Oct
  2026 15:21Z: owners see every care item and task on their horse, which
  supersedes the Phase 1-C hide). Counts and statuses only here; a check's
  notes are not part of the pulse;
- provider visits: the horse's care-ledger visit entries that are not
  retracted (structured facts only, core/care_provider_visits.py).

Each source states its window, the dates that contributed, how many of the
window's days have a record, and when it was last recorded. With nothing
recorded it says "Not enough recorded information"; with records only
before the window it is "stale" and gives the last date; a source that could
not be read is "unavailable" and the whole pulse is marked partial. It shows
counts of recorded events, never a score, a diagnosis or a conclusion that
the horse is well: a day with nothing recorded is not evidence either way.

Stored timestamps are not all written in one string form, so the window is
applied on parsed times.

Read by: barn management, the trainer assigned to the horse, and anyone the
owner timeline admits to its owner view (owner, co-owner, guardian, rider or
lessee of the horse). Daily checks and provider visits are included only for
the readers those records already have elsewhere (_reads_care_records); for
anyone else they are left out, never shown as empty. A removed custodian is
told the horse does not exist.

Recorded care counts a completion once, at when the care was done, with its
outcome as last corrected; a voided completion is not counted.

Off unless ``CARE_WELLNESS_PULSE_ENABLED`` is true for the environment.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, time, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException

ENV = "CARE_WELLNESS_PULSE_ENABLED"
DEFAULT_DAYS, MAX_DAYS = 7, 30
NOT_ENOUGH = "Not enough recorded information."
NOTE = ("Observations from recorded entries only. A day with nothing recorded is not evidence that care did or did "
        "not happen. This is not a health assessment.")
CATEGORY_LABELS = {"feed": "Feeding", "medication": "Medication", "farrier": "Farrier", "vet": "Vet", "rehab": "Rehab"}
CHECK_LABELS = {"feed": "Feed check", "hay": "Hay check", "hay_net": "Hay net check", "water": "Water check",
                "bedding": "Bedding check", "general": "General observation"}
OUTCOME_LABELS = {"done": "done", "partial": "partially completed", "skipped": "skipped", "refused": "refused",
                  "issue": "noted as an issue"}
STATUS_LABELS = {"ok": "OK", "needs_attention": "Needs attention", "missed": "Missed", "not_applicable": "Not applicable"}
VISIT_LABELS = {"vet": "Vet visit", "farrier": "Farrier visit", "body_worker": "Body work visit",
                "rehab": "Rehab visit", "other": "Provider visit"}
log = logging.getLogger(__name__)


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


async def _reader_horse(db, user: Dict[str, Any], barn_id: str, horse_id: str) -> Dict[str, Any]:
    """The horse, if this reader may see its pulse; otherwise the same 404 as a missing horse."""
    from core import barn_scope
    from core.care_owner_requests import horse_for, reads_all
    horse = await horse_for(db, user, barn_id, horse_id)  # this barn, not archived, never a removed custodian
    if reads_all(user, horse, barn_id):
        return horse
    if not barn_scope.is_barn_staff(user) and horse_id in await barn_scope.own_horse_ids(db, user, barn_id):
        return horse
    raise HTTPException(404, "Horse not found")


async def _reads_care_records(db, user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> bool:
    """Who sees the daily checks and provider visits in the pulse: the readers those records already
    have elsewhere (routes/provider_visits.horse_visits, the ledger history), not every owner-view
    reader: barn management or the assigned trainer; the owner side (owner, linked owner record, a
    minor owner's verified guardian); an active lessee; or same-barn staff with health:read. A rider
    of the horse is not, by riding it."""
    from core.care_item_instructions import speaks_for_horse
    from core.care_owner_requests import reads_all
    from core.permissions import has_capability
    from core.provider_lessee_reads import is_active_lessee
    if reads_all(user, horse, barn_id) or await speaks_for_horse(db, user, horse, barn_id):
        return True
    if user.get("barn_id") == barn_id and has_capability(user, "health:read"):
        return True
    return await is_active_lessee(db, user, horse)


def _days(value: Any) -> int:
    if value is None:
        return DEFAULT_DAYS
    try:
        days = int(value)
    except (TypeError, ValueError):
        days = 0
    if isinstance(value, bool) or not 1 <= days <= MAX_DAYS or str(days) != str(value).strip():
        raise HTTPException(422, f"days must be a whole number from 1 to {MAX_DAYS}.")
    return days


def _parse(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else None


def _source(key: str, label: str, rows: List[Dict[str, Any]], when_field: str, kind, labels: Dict[str, str],
            *, tz, start: datetime, end: datetime, days: int, status=None) -> Dict[str, Any]:
    """One source's account. ``rows`` are this horse's newest records; the window is applied here on parsed
    times, since stored timestamps are not all written in one string form."""
    dated = [(when, row) for row in rows if (when := _parse(row.get(when_field))) and when < end]
    in_window = [(when, row) for when, row in dated if when >= start]
    last = max((when for when, _ in dated), default=None)
    base = {"key": key, "label": label, "last_recorded_at": last.isoformat() if last else None}
    if not in_window:
        if last is None:
            return {**base, "state": "not_enough_information", "message": NOT_ENOUGH, "dates": [],
                    "coverage": {"days_with_records": 0, "days_in_window": days}, "observations": []}
        return {**base, "state": "stale", "message": "Nothing recorded in this window.",
                "last_recorded_day": last.astimezone(tz).date().isoformat(),
                "dates": [], "coverage": {"days_with_records": 0, "days_in_window": days}, "observations": []}
    dates = sorted({when.astimezone(tz).date().isoformat() for when, _ in in_window})
    groups: Dict[str, Dict[str, Any]] = {}
    for when, row in in_window:
        k = kind(row)
        g = groups.setdefault(k, {"kind": k, "label": labels.get(k, labels.get("other", k)), "count": 0, "last_at": None,
                                  "last_day": None})
        g["count"] += 1
        if status is not None:  # the status staff recorded on each entry, counted as recorded
            st = status(row)
            g.setdefault("by_status", {})
            g["by_status"][st] = g["by_status"].get(st, 0) + 1
        if g["last_at"] is None or when > _parse(g["last_at"]):
            g["last_at"], g["last_day"] = when.isoformat(), when.astimezone(tz).date().isoformat()  # the barn's day
    return {**base, "state": "recorded", "message": f"Recorded on {len(dates)} of {days} days.", "dates": dates,
            "coverage": {"days_with_records": len(dates), "days_in_window": days},
            "observations": sorted(groups.values(), key=lambda g: (-g["count"], g["label"]))}


async def pulse(db, *, user: Dict[str, Any], barn_id: str, horse_id: str, days: Any = None,
                now: Optional[datetime] = None) -> Dict[str, Any]:
    from core.barn_clock import barn_zone, local_day_bounds
    from task_engine import DEFAULT_TENANT_ID, OWNER_VISIBLE_CATEGORIES, OWNER_VISIBLE_EVENT_TYPES
    days = _days(days)
    horse = await _reader_horse(db, user, barn_id, horse_id)
    tz = await barn_zone(db, barn_id)
    moment = now or datetime.now(timezone.utc)
    _today_start, end = local_day_bounds(moment, tz)
    # Counted in calendar days, not 24-hour steps, so a daylight-saving change never adds or drops a day.
    today = moment.astimezone(tz).date()
    first = today - timedelta(days=days - 1)
    start = datetime.combine(first, time.min, tzinfo=tz).astimezone(timezone.utc)
    window = {"start": start.isoformat(), "end": end.isoformat(), "days": days, "timezone": str(tz),
              "first_day": first.isoformat(), "last_day": today.isoformat()}
    care_records = await _reads_care_records(db, user, horse, barn_id)

    async def care():
        from core.care_task_outcomes import CORRECTED_EVENT
        base_q = {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "subject_horse_ids": horse_id}
        rows = await db.task_events.find(
            {**base_q, "event_type": {"$in": sorted(OWNER_VISIBLE_EVENT_TYPES)},
             "category": {"$in": sorted(OWNER_VISIBLE_CATEGORIES)}},
            {"_id": 0, "task_id": 1, "category": 1, "occurred_at": 1, "payload_snapshot.outcome": 1,
             "payload_snapshot.completion_id": 1}).sort("occurred_at", -1).to_list(2000)
        ids = sorted({(r.get("payload_snapshot") or {}).get("completion_id") for r in rows} - {None})
        task_ids = sorted({r.get("task_id") for r in rows} - {None})
        # A voided completion is not a record of care; a corrected one counts with its corrected outcome.
        voided = {(e.get("payload_snapshot") or {}).get("voided_completion_id") for e in await db.task_events.find(
            {**base_q, "event_type": "task.voided"}, {"_id": 0, "payload_snapshot.voided_completion_id": 1}).to_list(2000)}
        voided.discard(None)  # an older void event without its id must not drop every unlinked completion
        corrected: Dict[str, str] = {}
        for e in await db.task_events.find({**base_q, "event_type": CORRECTED_EVENT},
                                           {"_id": 0, "occurred_at": 1, "payload_snapshot": 1}
                                           ).sort("occurred_at", 1).to_list(2000):
            snap = e.get("payload_snapshot") or {}
            if snap.get("completion_id") and snap.get("after"):
                corrected[snap["completion_id"]] = snap["after"]  # oldest first, so the latest wins
        # Led by task_id so the (task_id, client_completion_id) index serves it, not a collection scan.
        completions = {c["id"]: c for c in await db.task_completions.find(
            {"task_id": {"$in": task_ids}, "id": {"$in": ids}},
            {"_id": 0, "id": 1, "completed_at": 1, "voided": 1}).to_list(len(ids) or 1)} if ids else {}
        kept = []
        for r in rows:
            snap = r.get("payload_snapshot") or {}
            cid = snap.get("completion_id")
            row = completions.get(cid) or {}
            if (cid and cid in voided) or row.get("voided"):
                continue
            # When the care was done (an offline completion syncs later), else when it was received.
            when = row.get("completed_at") if _parse(row.get("completed_at")) else r.get("occurred_at")
            kept.append({"category": r.get("category"), "at": when,
                         "outcome": corrected.get(cid) or snap.get("outcome") or "done"})
        return _source("recorded_care", "Recorded care", kept, "at", lambda r: r.get("category") or "other",
                       CATEGORY_LABELS, tz=tz, start=start, end=end, days=days,
                       status=lambda r: r["outcome"] if r["outcome"] in OUTCOME_LABELS else "recorded")

    async def checks():
        rows = await db.horse_daily_check_logs.find(
            {"barn_id": barn_id, "horse_id": horse_id},
            {"_id": 0, "check_type": 1, "status": 1, "checked_at": 1}).sort("checked_at", -1).to_list(3000)
        return _source("daily_checks", "Daily checks", rows, "checked_at", lambda r: r.get("check_type") or "general",
                       CHECK_LABELS, tz=tz, start=start, end=end, days=days,
                       status=lambda r: r.get("status") if r.get("status") in STATUS_LABELS else "recorded")

    async def visits():
        from core.care_provider_visits import CATEGORIES
        rows = await db.horse_provider_visit_entries.find(
            {"barn_id": barn_id, "horse_id": horse_id, "retracted": {"$ne": True}},
            {"_id": 0, "category": 1, "completed_at": 1}).sort("completed_at", -1).to_list(500)
        return _source("provider_visits", "Provider visits", rows, "completed_at",
                       lambda r: r.get("category") if r.get("category") in CATEGORIES else "other",
                       VISIT_LABELS, tz=tz, start=start, end=end, days=days)

    sources = []
    reads = [("recorded_care", "Recorded care", care)]
    if care_records:  # never shown as empty to someone they are not shared with: left out
        reads += [("daily_checks", "Daily checks", checks), ("provider_visits", "Provider visits", visits)]
    for key, label, read in reads:
        try:
            sources.append(await read())
        except Exception:  # noqa: BLE001 - one source failing is shown as such, never as "nothing recorded"
            log.exception("wellness pulse source %s for %s failed", key, horse_id)
            sources.append({"key": key, "label": label, "state": "unavailable",
                            "message": "This source could not be loaded. Its records are not shown.",
                            "last_recorded_at": None, "dates": [], "coverage": None, "observations": []})
    partial = any(s["state"] == "unavailable" for s in sources)
    recorded = any(s["state"] == "recorded" for s in sources)
    overall = ("partial" if partial else "recorded" if recorded else
               "stale" if any(s["state"] == "stale" for s in sources) else "not_enough_information")
    return {"horse_id": horse_id, "horse_name": horse.get("name"), "window": window,
            "refreshed_at": moment.isoformat(), "load": "partial" if partial else "complete",
            "state": overall, "message": NOT_ENOUGH if overall == "not_enough_information" else None,
            "sources": sources, "note": NOTE}
