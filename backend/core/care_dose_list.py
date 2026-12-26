"""The medication given to a horse, as the owner's care page lists it (founder, 8 Nov 2026, item 10).

The founder's words: "Show who (name and profile type), name of medication or supplement, dose size, timestamp, and
any notes (if added)". Staff and the owner side read it; an active lessee too (founder answer 11, 9 Nov 2026:
"an active leasee may see medication list and the medication given list").

A dose given on the Medications screen is a Task Engine completion of a medication task: no screen writes
``medication_logs`` (Care, 7 Nov 2026). So this reads the task path and writes nothing: the medication task events
on the horse, each joined to its completion, which is the one record of the dose. A void removes a dose from the
list, and an outcome correction (core.care_task_outcomes) changes the outcome shown, with nothing to keep in step.

Typed text: the owner side reads exactly the note the owner timeline shows (task_engine.owner_timeline_view), the
event's own note: a given dose's note as written, and the note on a refused, skipped or partial dose once the reviewed
notes release lets it through (core.care_note_release), "under review" while the barn reviews it. A note the barn moved
to a staff note (T5) never reaches the owner side and leaves no placeholder (founder, 1 Nov 2026 05:14Z). A refusal's
or skip's reason is kept on the completion, where neither the release nor the barn's review reads it, so it is staff
only. A task on several horses has one note for all of them, so an owner who may not read every one of them
(core.task_event_scope.in_part) is told that there is a note, never what it says; the task's title is held from
them too. The medicine's name and a feed's line of supplements are also one text for the whole task, which can name
each horse's own treatment, and the shared-horses rule keeps another family's treatment private (approved 24 Dec
2026), so that reader reads "Medication" and "Supplements" in their place, whatever the outcome (the lead's hold of
24 Dec). The dose, unit and route, whether it was given, and when, stand (the lead's ruling of 24 Dec). A dose with no
medicine typed reads "Medication" on a shared task too, rather than the shared task's title. Barn staff read every
note and reason. The medication and dose come from the task as it stood when the dose was recorded
(the event's snapshot), for every outcome: the founder asked for them (the timeline names only given doses).

The giver is the person who gave the dose: on a community-help report, the member who reported it, not the staff
member who approved it, read from the approved report row that names this completion (routes/community_help writes
it), never from the completion's client-written payload. A report closed because staff did the task (superseded, or
an approval that found a staff completion already standing) names the staff completion but gives the member no
credit (FD-2026-10-09-52), so it is not read; nor is any report when two name the same completion. They are named only if they belong to this barn (their home barn, or an
active membership row there, core.barn_members); anyone else is shown without a name. Their profile type is their role
there by its name (core.constants.ROLE_LABELS), or the facility signup type that holds it (an Equine Facility Manager
holds barn_owner); a role outside that list shows none. That is
the role they hold now: a completion does not record the role held when the dose was given. An email address is never
used as a name.

Supplements given at feed time (lead, 8 Nov 2026: "include them"; founder: "name of medication or supplement"): a feed
task carries the meal's supplements as text (core/feed_schedule ``supplements``; a list of names is joined), and its
completion records the whole feed, not each supplement. So each completion of a feed whose task named supplements is
one row: those supplements "given with the <meal> feed", with who and when from that completion, and for any other
outcome the feed's own (the morning feed not given, partly given, refused): the record says what happened to the
feed, never to each supplement. A partial record and the completion that closes the feed are two rows, as the task
path keeps them. The owner side reads the supplements' text only on a given feed whose every horse they may read;
for any other outcome, and on a feed shared with a horse they may not read (above), it reads "Supplements". Only
what a person recorded: a feed with no supplements on its task is not listed. The text is the task's as the server
recorded the completion: a task edited before a device that recorded offline syncs shows the edited text (the
completion does not keep what the device showed), as for medication.

The CARE_OWNER_DOSE_LIST_ENABLED switch starts off. While it is off, the route answers 404 and the owner's page leaves
the section out.
"""
from __future__ import annotations

import math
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
# Barn roles core.constants.ROLE_LABELS does not name. Any other role shows no profile type.
EXTRA_ROLE_LABELS = {"barn_owner": "Barn Owner", "vet": "Veterinarian", "staff": "Barn Staff"}
# The signup types whose label says more than the role: a facility's owner and its manager both hold barn_owner.
# Others (an owner's "Other", a rider's age bracket) are not shown.
SIGNUP_LABELS = frozenset({"equine_facility_owner", "equine_facility_manager"})
# core.community_help.REPORTS_COLLECTION and REPORT_APPROVED, named here so this read imports nothing that writes
# (a test pins them).
REPORTS_COLLECTION = "community_help_reports"
REPORT_APPROVED = "approved"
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
        return format(value, "g") if math.isfinite(value) else None
    return _text(value)


def _supplements(value: Any) -> Optional[str]:
    """A feed's supplements as one line: its text, or a list of names joined."""
    if isinstance(value, list):
        value = ", ".join(v.strip() for v in value if isinstance(v, str) and v.strip())
    return _text(value)


def _actual(completion: Dict[str, Any]) -> Dict[str, Any]:
    actual = completion.get("payload_actual")
    return actual if isinstance(actual, dict) else {}


def staff_text(event: Dict[str, Any], completion: Dict[str, Any]) -> Dict[str, str]:
    """Everything typed with the dose, for barn staff: the event's note and a refusal's or skip's reason."""
    out = {}
    if _text((event.get("payload_snapshot") or {}).get("notes")):
        out["notes"] = _text(event["payload_snapshot"]["notes"])
    if _text(_actual(completion).get("reason")):
        out["reason"] = _text(_actual(completion)["reason"])
    return out


def owner_text(event: Dict[str, Any], *, in_part: bool = False) -> Dict[str, Any]:
    """The typed text the owner side reads for one dose: the event's note, its held state, or nothing. in_part: the
    task names a horse this reader may not read, so a note they would have read is only said to be there."""
    from core import care_note_release as release
    from task_engine import OWNER_VISIBLE_CATEGORIES
    note = _text((event.get("payload_snapshot") or {}).get("notes"))
    if not note:
        return {}
    texts = {"notes_state": release.SHARED_TASK} if in_part else {"notes": note}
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


def giver_id(completion: Dict[str, Any], reporters: Dict[str, str]) -> Optional[str]:
    """Who gave the dose: the member of the community-help report that names this completion (its approver completed
    it), else whoever completed it. ``reporters``: completion id to reporter, from the report rows."""
    by = reporters.get(completion.get("id")) or completion.get("completed_by_user_id")
    return by if isinstance(by, str) and by else None


async def _reporters(db, barn_id: str, completion_ids: List[str]) -> Dict[str, str]:
    if not completion_ids:
        return {}
    rows = await db[REPORTS_COLLECTION].find(
        {"barn_id": barn_id, "completion_id": {"$in": completion_ids}, "status": REPORT_APPROVED,
         "superseded_by_staff_completion": {"$ne": True}},
        {"_id": 0, "completion_id": 1, "reported_by_user_id": 1}).to_list(None)
    found: Dict[str, List[str]] = {}
    for r in rows:
        if isinstance(r.get("completion_id"), str) and isinstance(r.get("reported_by_user_id"), str):
            found.setdefault(r["completion_id"], []).append(r["reported_by_user_id"])
    return {cid: ids[0] for cid, ids in found.items() if len(ids) == 1}   # two reports for one dose: neither


def profile_type(role: str, signup_type: Any) -> Optional[str]:
    """The owner-facing name of the role a person holds at the barn: their signup profile type where it is that
    role (an Equine Facility Manager holds barn_owner), else the role's name; None for a role outside the list."""
    from core import signup_profile_types
    from core.constants import ROLE_LABELS
    chosen = signup_profile_types.get(signup_type) if signup_type in SIGNUP_LABELS else None
    if chosen is not None and chosen.role == role:
        return chosen.label
    return {**ROLE_LABELS, **EXTRA_ROLE_LABELS}.get(role)


async def _givers(db, barn_id: str, user_ids: List[str]) -> Dict[str, Dict[str, Optional[str]]]:
    from core import barn_members
    from core.tenancy import resolve_barn_id
    if not user_ids:
        return {}
    people = await db.users.find({"id": {"$in": sorted(set(user_ids))}},
                                 {"_id": 0, "id": 1, "full_name": 1, "display_name": 1, "role": 1, "barn_id": 1,
                                  "profile_type": 1}).to_list(None)
    first = await barn_members.first_rows(db, barn_id, [p["id"] for p in people if p.get("id")])
    out: Dict[str, Dict[str, Optional[str]]] = {}
    for person in people:
        home = resolve_barn_id(person) == barn_id
        if not home and person["id"] not in first:
            continue  # not of this barn: shown without a name
        role = person.get("role") if home else (first.get(person["id"]) or {}).get("role")
        role = str(role or "").strip().lower()
        out[person["id"]] = {"name": _text(person.get("display_name")) or _text(person.get("full_name")),
                             # A signup profile type describes the home account, so it names only the home role.
                             "profile_type": profile_type(role, person.get("profile_type") if home else None)}
    return out


async def _held_givers_named(db, barn_id: str, events: List[Dict[str, Any]], may, completions: Dict[str, Any],
                             reporters: Dict[str, str], reader: Optional[Dict[str, Any]]) -> set:
    """Who may be named as the giver on a dose naming a horse this reader may not read (task_event_scope.in_part):
    the barn's current staff and the reader, as on the owner timeline (task_event_scope.part_people). Anyone else
    can be the other horse's family."""
    from core import barn_members, barn_scope, task_event_scope as scope
    ids = set()
    for event in events:
        completion = completions.get((event.get("payload_snapshot") or {}).get("completion_id"))
        if completion is not None and scope.in_part(event, may, horse_field="subject_horse_ids"):
            ids.add(giver_id(completion, reporters))
    ids.discard(None)
    named = set(await barn_members.members(db, barn_id, barn_scope.BARN_STAFF_ROLES, only=ids)) if ids else set()
    return named | ({(reader or {}).get("id")} & ids)


READ_LIMIT = MAX_LIMIT * 4


async def doses_for_horse(db, horse: Dict[str, Any], *, staff: bool, reader: Optional[Dict[str, Any]] = None,
                          days: int = DEFAULT_DAYS, limit: int = DEFAULT_LIMIT,
                          now: Optional[datetime] = None) -> Dict[str, Any]:
    """The doses recorded for ``horse`` in the last ``days`` days, newest first, as ``staff`` or the owner side reads
    them: {"items": [...]}, with "more": true when the window holds doses past ``limit`` (or more entries than one
    read takes), so a short list is never read as everything. Each row: the medication, dose, unit and route; the
    outcome as it stands now; when it was given and recorded; who gave it; and the typed text this reader may read.
    ``reader``: the owner-side account, whose own horses decide which tasks they read whole."""
    from core import barn_scope, task_event_scope as scope
    from task_engine import DEFAULT_TENANT_ID, timeline_order
    days = max(1, min(int(days or DEFAULT_DAYS), MAX_DAYS))
    limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    barn_id = horse["barn_id"]
    since = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    events = await db.task_events.find(
        {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "subject_horse_ids": horse["id"],
         "event_type": {"$in": list(EVENT_TYPES)}, "occurred_at": {"$gte": since.isoformat()},
         # a medication task, or a feed whose task named supplements (as recorded with the event)
         "$or": [{"category": "medication"},
                 {"category": "feed", "payload_snapshot.payload.supplements": {"$nin": [None, ""]}}]},
        {"_id": 0}).sort([("occurred_at", -1), ("id", -1)]).to_list(READ_LIMIT + 1)
    more = len(events) > READ_LIMIT  # the window holds more entries than one read takes
    events = events[:READ_LIMIT]
    ids = [e["payload_snapshot"]["completion_id"] for e in events
           if isinstance((e.get("payload_snapshot") or {}).get("completion_id"), str)]
    completions = {c["id"]: c for c in await db.task_completions.find(
        {"id": {"$in": ids}, "barn_id": barn_id, "voided": {"$ne": True}}, {"_id": 0}).to_list(None)}
    reporters = await _reporters(db, barn_id, sorted(completions))
    givers = await _givers(db, barn_id, [g for g in (giver_id(c, reporters) for c in completions.values()) if g])
    may = {horse["id"]}   # the route has settled that they read this one
    if not staff:
        if reader:
            may.update(await barn_scope.own_horse_ids(db, reader, barn_id))
        may = await scope.may_read(db, (reader or {}).get("id"), barn_id, events, own=may,
                                   horse_field="subject_horse_ids")
    named = await _held_givers_named(db, barn_id, events, may, completions, reporters, reader) if not staff else set()
    rows, seen = [], set()
    for event in timeline_order(events):
        completion_id = (event.get("payload_snapshot") or {}).get("completion_id")
        completion = completions.get(completion_id)
        if completion is None or completion_id in seen:
            continue  # voided, or a second event for the same dose
        payload = (event.get("payload_snapshot") or {}).get("payload")
        payload = payload if isinstance(payload, dict) else {}
        supplements = _supplements(payload.get("supplements")) if event.get("category") == "feed" else None
        if event.get("category") == "feed" and supplements is None:
            continue   # a feed that named nothing: no dose to show (checked before the page fills, so "more" is true)
        if len(rows) >= limit:
            more = True  # one more dose than the page holds
            break
        seen.add(completion_id)
        in_part = not staff and scope.in_part(event, may, horse_field="subject_horse_ids")
        row: Dict[str, Any] = {"id": completion_id, "task_id": event.get("task_id")}
        if event.get("category") == "feed":
            if in_part or (not staff and event.get("event_type") != "task.completed"):
                supplements = "Supplements"   # their text only on a given feed whose every horse they may read
            meal = _text(payload.get("meal"))
            row.update({"kind": "supplement", "medication": supplements, "dose": None, "unit": None, "route": None,
                        "with_feed": meal.lower() if meal else None})
        else:
            row["kind"] = "medication"
            for key, name in DOSE_KEYS:   # the dose, unit and route stand on a shared task too (part B)
                row[name] = _fact(payload.get(key))
            if in_part:   # one medicine line for every horse on the task: it can name another horse's treatment
                row["medication"] = "Medication"
            elif row["medication"] is None:   # no medicine typed: the task's own title
                title = (event.get("payload_snapshot") or {}).get("title")
                row["medication"] = _text(title)
        row["outcome"] = completion.get("outcome")
        if row["kind"] == "medication":
            from core import care_dose_outcomes   # C58: the founder's word for it, where the switch is on
            said = care_dose_outcomes.word(row["outcome"]) if care_dose_outcomes.enabled() else None
            if said:
                row["outcome_word"] = said
        row["corrected"] = bool(completion.get("corrected_at"))
        row["given_at"] = event.get("happened_at")
        row["recorded_at"] = event.get("entered_at")
        row["time_known"] = event.get("time_known")
        who = giver_id(completion, reporters)
        giver = givers.get(who) or {}
        if in_part and who not in named:
            giver = {}   # who gave a shared dose can be the other horse's family: shown as one the list cannot name
        row["given_by"] = {"name": giver.get("name"), "profile_type": giver.get("profile_type")}
        row.update(staff_text(event, completion) if staff else owner_text(event, in_part=in_part))
        rows.append(row)
    return {"items": rows, **({"more": True} if more else {})}
