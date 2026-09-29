"""Care reminders to a client under the provider's name (FD-2026-09-28-38 item 4).

Nothing in EquineSync computed that a visit was due before this: barn
assignments carry a next-due date only barn staff may write, a visit note's
follow-up date was stored and never read, and no job fired on a due date. A
provider on the Provider plan now keeps a **care schedule** per horse they hold
a grant on: what it is (farrier cycle, vaccine, dental, deworming, other), the
last service date and the interval. The next due date is computed. A daily
pass reminds the horse's owner in their inbox and by email, under the
provider's name, seven days before the due date and on the day, once each;
the email goes through the minor-safety chokepoint. The owner may mute a
provider's reminders; muting never touches the grant. The provider sees their
upcoming due visits, which is the value they pay for.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core import leasee_grants as fd08

COLLECTION = "provider_care_schedules"
CAPABILITY = "care_reminders"
KINDS = ("farrier", "vaccine", "dental", "deworming", "bodywork", "other")
KIND_LABEL = {"farrier": "farrier visit", "vaccine": "vaccination", "dental": "dental check",
              "deworming": "deworming", "bodywork": "bodywork session", "other": "care visit"}
DEFAULT_REMIND_DAYS_BEFORE = 7
MIN_INTERVAL_DAYS, MAX_INTERVAL_DAYS = 1, 730


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def parse_day(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def compute_next_due(last_service: Optional[date], interval_days: int) -> Optional[date]:
    if last_service is None:
        return None
    return last_service + timedelta(days=int(interval_days))


def new_schedule(*, provider: Dict[str, Any], horse: Dict[str, Any], kind: str, label: Optional[str],
                 interval_days: int, last_service_date: Optional[date], remind_days_before: int,
                 now: datetime) -> Dict[str, Any]:
    ts = iso(now)
    next_due = compute_next_due(last_service_date, interval_days)
    return {
        "id": f"pcs_{uuid.uuid4().hex[:24]}",
        "provider_user_id": provider.get("id"),
        "provider_name": provider.get("full_name") or provider.get("email"),
        "horse_id": horse.get("id"),
        "horse_name": horse.get("name"),
        "barn_id": horse.get("barn_id"),
        "owner_user_ids": owner_user_ids(horse),
        "kind": kind,
        "label": (label or "").strip()[:80] or KIND_LABEL.get(kind, "care visit"),
        "interval_days": int(interval_days),
        "last_service_date": last_service_date.isoformat() if last_service_date else None,
        "next_due_date": next_due.isoformat() if next_due else None,
        "remind_days_before": int(remind_days_before),
        "active": True,
        "muted_by_owner": False,
        "reminders_sent": {},
        "created_at": ts,
        "updated_at": ts,
    }


def owner_user_ids(horse: Dict[str, Any]) -> List[str]:
    ids: List[str] = []
    for f in fd08.OWNER_FIELDS:
        if horse.get(f) and horse[f] not in ids:
            ids.append(horse[f])
    for f in fd08.OWNER_LIST_FIELDS:
        for v in horse.get(f) or []:
            if v and v not in ids:
                ids.append(v)
    return ids


def mark_serviced(schedule: Dict[str, Any], on: date) -> Dict[str, Any]:
    """The provider did the visit: the last service date moves, the next due
    date follows, and the sent-reminder stamps for the old due date are left
    in place so history stays honest."""
    next_due = compute_next_due(on, schedule["interval_days"])
    return {"last_service_date": on.isoformat(), "next_due_date": next_due.isoformat() if next_due else None}


def reminders_due(schedule: Dict[str, Any], today: date) -> List[str]:
    """Which of the two reminders ('soon', 'due') fall on or before today for
    the current due date and have not been sent for it."""
    if not schedule.get("active", True) or schedule.get("muted_by_owner"):
        return []
    due = parse_day(schedule.get("next_due_date"))
    if due is None:
        return []
    sent = (schedule.get("reminders_sent") or {}).get(due.isoformat(), {})
    out: List[str] = []
    soon_from = due - timedelta(days=int(schedule.get("remind_days_before") or DEFAULT_REMIND_DAYS_BEFORE))
    if today >= soon_from and today < due and "soon_at" not in sent:
        out.append("soon")
    if today >= due and "due_at" not in sent:
        out.append("due")
    return out


def reminder_text(schedule: Dict[str, Any], stage: str, today: date) -> Dict[str, str]:
    due = parse_day(schedule.get("next_due_date"))
    horse = schedule.get("horse_name") or "your horse"
    label = schedule.get("label") or KIND_LABEL.get(schedule.get("kind") or "other", "care visit")
    who = schedule.get("provider_name") or "Your provider"
    if stage == "soon":
        days = (due - today).days if due else 0
        title = f"{horse}'s {label} is due in {days} day{'s' if days != 1 else ''}"
        summary = f"{who}: {horse}'s {label} is due on {due.isoformat() if due else 'soon'}. Reply to {who} to book a time."
    else:
        overdue = (today - due).days if due else 0
        title = f"{horse}'s {label} is due today" if overdue == 0 else f"{horse}'s {label} is {overdue} day{'s' if overdue != 1 else ''} overdue"
        summary = f"{who}: {horse}'s {label} was due on {due.isoformat() if due else 'today'}. Book a time with {who} when you can."
    return {"title": title, "summary": summary}


async def run_reminder_pass(db, *, today: Optional[date] = None, now: Optional[datetime] = None,
                            deliver=None) -> Dict[str, int]:
    """Send every reminder that is due today and not yet sent. `deliver` is an
    async callable (schedule, stage, text) -> None supplied by the router so
    the inbox row and the chokepointed email live beside the other provider
    notifications; the pass itself only decides and stamps."""
    current = now or now_utc()
    day = today or current.date()
    rows = await db[COLLECTION].find({"active": True, "muted_by_owner": {"$ne": True}}, {"_id": 0}).to_list(length=5000)
    sent = skipped = 0
    for row in rows:
        stages = reminders_due(row, day)
        if not stages:
            skipped += 1
            continue
        due_key = row["next_due_date"]
        stamps = dict((row.get("reminders_sent") or {}).get(due_key, {}))
        for stage in stages:
            text = reminder_text(row, stage, day)
            if deliver is not None:
                await deliver(row, stage, text)
            stamps[f"{stage}_at"] = iso(current)
            sent += 1
        await db[COLLECTION].update_one({"id": row["id"]}, {"$set": {f"reminders_sent.{due_key}": stamps, "updated_at": iso(current)}})
    return {"schedules": len(rows), "sent": sent, "skipped": skipped, "day": day.isoformat()}
