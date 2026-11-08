"""The medication given to a horse, as the owner's care page lists it (founder, 8 Nov 2026, item 10).

The founder's words: "Show who (name and profile type), name of medication or supplement, dose size, timestamp, and
any notes (if added)". Whether an active lessee sees the list was not answered, so a lessee is not offered it
(the route refuses them); staff and the owner side are.

A dose given on the Medications screen is a Task Engine completion of a medication task: no screen writes
``medication_logs`` (Care, 7 Nov 2026). So this reads the task path and writes nothing: the medication task events
on the horse, each joined to its completion, which is the one record of the dose. A void removes a dose from the
list, and an outcome correction (core.care_task_outcomes) changes the outcome shown, with nothing to keep in step.

Typed text follows the owner timeline's rule (task_engine.owner_timeline_view): a given dose's note was always shown to
owners there, and the note on a refused, skipped or partial dose waits for the reviewed notes release
(core.care_note_release), which shows "under review" while the barn reviews it. One rule is stricter than the
timeline's: a note the barn moved to a staff note (T5) never reaches the owner side, even on a given dose. The
founder ruled on 1 Nov 2026 05:14Z that the owner is never told of the move. The name and dose come from the task as it
stood when the dose was recorded (the event's snapshot), not from a task edited since.

The giver is named by their name and their profile type at this barn: their home role there, else their first active
membership row's (core.barn_members). That is the role they hold now. A completion does not record the role held
when the dose was given. An email address is never used as a name.

The CARE_OWNER_DOSE_LIST_ENABLED switch starts off. While it is off, the route answers 404 and the owner's page leaves
the section out.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

ENV = "CARE_OWNER_DOSE_LIST_ENABLED"
EVENT_TYPES = ("task.completed", "task.skipped", "task.partial_recorded")
DEFAULT_DAYS = 30
MAX_DAYS = 90
DEFAULT_LIMIT = 50
MAX_LIMIT = 100
# The dose facts read from the task's payload (Medications.jsx, the medication templates' payload_defaults).
DOSE_KEYS = (("med_name", "medication"), ("dose", "dose"), ("unit", "unit"), ("route", "route"))
# Owner-facing names for the profile types a person holds at a barn (core.barn_scope's roles and the owner roles).
PROFILE_TYPES = {
    "admin": "Barn admin", "barn_owner": "Barn owner", "barn_manager": "Barn manager", "trainer": "Trainer",
    "groom": "Groom", "working_student": "Working student", "vet": "Vet", "staff": "Barn staff",
    "farrier": "Farrier", "horse_owner": "Owner", "rider": "Rider",
}
TEXT_LIMIT = 2000


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _text(value: Any) -> Optional[str]:
    if isinstance(value, str) and value.strip():
        return value.strip()[:TEXT_LIMIT]
    return None


def _fact(value: Any) -> Optional[str]:
    """A dose fact as text: a string, or a number (a dose of 5 is "5"). Anything else is not shown."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return format(value, "g")
    return _text(value)


def _texts(event: Dict[str, Any], completion: Dict[str, Any]) -> Dict[str, str]:
    """What was typed with the dose: its note, and a refusal's or skip's reason."""
    raw = event.get("payload_snapshot") or {}
    actual = completion.get("payload_actual") if isinstance(completion.get("payload_actual"), dict) else {}
    out = {}
    if _text(raw.get("notes")):
        out["notes"] = _text(raw.get("notes"))
    if _text(actual.get("reason")):
        out["reason"] = _text(actual.get("reason"))
    return out


def owner_text(event: Dict[str, Any], texts: Dict[str, str]) -> Dict[str, Any]:
    """The typed text the owner side reads for one dose: the texts, the held state, or nothing."""
    from core import care_note_release as release
    from task_engine import OWNER_VISIBLE_CATEGORIES
    if not texts:
        return {}
    if ((event.get(release.REVIEW_FIELD) or {}).get("state")) == "moved":
        return {}  # kept as a staff note: no marker, no placeholder (founder, 1 Nov 2026 05:14Z)
    if event.get("event_type") == "task.completed" and event.get("category") in OWNER_VISIBLE_CATEGORIES:
        return dict(texts)  # a given dose's note: owners always read it on the timeline
    if not release.enabled():
        return {}
    if release.releasable(event, release.event_written_at(event)):
        return dict(texts)
    state = release.held_state(event)
    return {"notes_state": state} if state else {}


async def _givers(db, barn_id: str, user_ids: List[str]) -> Dict[str, Dict[str, Optional[str]]]:
    from core import barn_members
    from core.tenancy import resolve_barn_id
    if not user_ids:
        return {}
    people = await db.users.find({"id": {"$in": sorted(set(user_ids))}},
                                 {"_id": 0, "id": 1, "full_name": 1, "display_name": 1, "role": 1, "barn_id": 1}
                                 ).to_list(None)
    first = await barn_members.first_rows(db, barn_id, [p["id"] for p in people if p.get("id")])
    out: Dict[str, Dict[str, Optional[str]]] = {}
    for person in people:
        if resolve_barn_id(person) == barn_id:
            role = person.get("role")
        else:
            role = (first.get(person["id"]) or {}).get("role")
        role = str(role or "").strip().lower()
        out[person["id"]] = {"name": _text(person.get("display_name")) or _text(person.get("full_name")),
                             "profile_type": PROFILE_TYPES.get(role) or (role.replace("_", " ").capitalize() or None)}
    return out


async def doses_for_horse(db, horse: Dict[str, Any], *, staff: bool, days: int = DEFAULT_DAYS,
                          limit: int = DEFAULT_LIMIT, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """The doses recorded for ``horse`` in the last ``days`` days, newest first, as ``staff`` or the owner side reads
    them. Each row: the medication, dose, unit and route; the outcome as it stands now; when it was given and
    recorded; who gave it; and the typed text this reader may read."""
    from task_engine import DEFAULT_TENANT_ID, timeline_order
    days = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    barn_id = horse["barn_id"]
    since = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    events = await db.task_events.find(
        {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "subject_horse_ids": horse["id"],
         "category": "medication", "event_type": {"$in": list(EVENT_TYPES)},
         "occurred_at": {"$gte": since.isoformat()}},
        {"_id": 0}).sort([("occurred_at", -1), ("id", -1)]).to_list(MAX_LIMIT * 4)
    ids = [e["payload_snapshot"]["completion_id"] for e in events
           if isinstance((e.get("payload_snapshot") or {}).get("completion_id"), str)]
    completions = {c["id"]: c for c in await db.task_completions.find(
        {"id": {"$in": ids}, "barn_id": barn_id, "voided": {"$ne": True}}, {"_id": 0}).to_list(None)}
    givers = await _givers(db, barn_id, [c.get("completed_by_user_id") for c in completions.values()
                                         if isinstance(c.get("completed_by_user_id"), str)])
    rows, seen = [], set()
    for event in timeline_order(events):
        completion_id = (event.get("payload_snapshot") or {}).get("completion_id")
        completion = completions.get(completion_id)
        if completion is None or completion_id in seen:
            continue  # voided, or a second event for the same dose
        seen.add(completion_id)
        payload = (event.get("payload_snapshot") or {}).get("payload")
        payload = payload if isinstance(payload, dict) else {}
        row: Dict[str, Any] = {"id": completion_id, "task_id": event.get("task_id")}
        for key, name in DOSE_KEYS:
            row[name] = _fact(payload.get(key))
        if row["medication"] is None:
            row["medication"] = _text((event.get("payload_snapshot") or {}).get("title"))
        row["outcome"] = completion.get("outcome")
        row["corrected"] = bool(completion.get("corrected_at"))
        row["given_at"] = event.get("happened_at")
        row["recorded_at"] = event.get("entered_at")
        row["time_known"] = event.get("time_known")
        giver = givers.get(completion.get("completed_by_user_id")) or {}
        row["given_by"] = {"name": giver.get("name"), "profile_type": giver.get("profile_type")}
        texts = _texts(event, completion)
        row.update(texts if staff else owner_text(event, texts))
        rows.append(row)
        if len(rows) >= limit:
            break
    return rows
