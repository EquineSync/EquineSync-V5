"""
EquineSync — Unified Operational Task Engine.

Implements the architecture described in /app/memory/TASK_ENGINE_ARCHITECTURE.md:
    TaskTemplate (recipe) -> Task (occurrence) -> TaskCompletion (immutable log) -> TaskEvent (fan-out)

All side-effects (timeline, analytics, future notifications) MUST flow through
TaskEvent. Routes must not write side-effect logic inline.
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Depends, Query, Request
from pydantic import BaseModel, Field, field_validator
from typing import List, Optional, Dict, Any, Literal
from datetime import date, datetime, timezone, timedelta
from datetime import time as dt_time
import math
import uuid
import logging

from dateutil.rrule import rrulestr
from pymongo.errors import DuplicateKeyError

from core import barn_scope
from core.account_route_context import resolve_read_facility_barn_id
from core.barn_clock import barn_zone, local_day_bounds
from core.schedule_conflict import classify_schedule_conflict
from core.tenancy import PRIMARY_BARN_ID, resolve_barn_id

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
DEFAULT_TENANT_ID = "default"
MATERIALIZE_HORIZON_DAYS = 14

CATEGORIES = (
    "feed", "medication", "turnout_out", "turnout_in",
    "stall_clean", "farrier", "vet", "rehab", "custom",
)

PRIORITIES = ("critical", "standard", "informational")

TASK_STATUSES = (
    "scheduled", "due", "overdue", "in_progress",
    "completed", "skipped", "cancelled",
)

OUTCOMES = ("done", "partial", "skipped", "refused", "issue")

# Categories that owners may see in the curated portal feed.
# Internal staffing workflows (stall_clean, turnout_in/out alone, generic
# operational delays) are intentionally excluded by default. This is a
# configurable visibility layer per the user's directive.
OWNER_VISIBLE_CATEGORIES = {"medication", "farrier", "vet", "rehab", "feed"}
OWNER_VISIBLE_EVENT_TYPES = {
    "task.completed",  # filtered further by category at query time
}
# Founder, 31 Oct 2026 15:21Z: owners see every care item and task on their horse. For the owner side
# (core/care_item_instructions.speaks_for_horse, and an active lessee: founder Q2, 31 Oct 18:21Z) the owner timeline shows every task category and what happened
# to each task. Anything typed while owners never saw it stays held until the reviewed notes release: on an event
# owners did not see before, only structured facts pass, and a category owners never saw shows its label instead
# of its free-text title. Scheduling (task.created) is left out: the timeline is what happened.
OWNER_TIMELINE_EVENT_TYPES = {
    "task.completed", "task.skipped", "task.partial_recorded", "task.voided", "task.outcome_corrected",
    "task.reassigned",
}
_OWNER_SNAPSHOT_FACTS = ("title", "priority", "scheduled_at", "outcome", "completion_id", "after", "before",
                         "voided_completion_id", "evidence_attachment_count")  # media ids are client-typed strings


# What a completed event passes to a reader who may not read every horse on its task (core.task_event_scope.in_part).
# A list, so a fact added later is held until it is named here. Not the cost: it is the whole visit's.
_OWNER_PART_FACTS = tuple(k for k in _OWNER_SNAPSHOT_FACTS if k != "title") + ("vet_name", "farrier_name")

# What an owner timeline item keeps of its stored event (G-123): what the owner's screen reads (CuratedTimeline and the
# ledger's record links), what the route reads after the item is built (who to name, and its order), and its task and
# horses (for a shared task other than a turnout, the route sets the horses this reader may read).
# A list, so a key a writer adds to the row later is left off, as the delivery bookkeeping a send adds is
# (notifications._dispatch_event).
OWNER_TIMELINE_KEYS = ("id", "event_type", "category", "task_id", "occurred_at", "subject_horse_ids", "actor_user_id",
                       "payload_snapshot", "outcome_word")


# What "Show notes" adds to an event: only text typed when it happened (core.care_note_release.event_texts). The
# task's title and payload were written when the task was made, often long before, so they keep the held view's rules.


# FF-06-R003: when the work itself happened, where the event carries it (a device's or a member's report of the
# completion); otherwise the event is its own occurrence and happened when it was entered. A reported time is
# client-typed, so it is believed only within HAPPENED_WINDOW before the entry (an offline device syncing late), never
# after it: a fast clock or a typo cannot pin an item above everything or bury it, and the entry stands instead.
_HAPPENED_AT_KEYS = ("completed_at", "performed_at")
HAPPENED_WINDOW = timedelta(days=30)


def _instant(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def timeline_order(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """FF-06-R003: Activity & History in the order things happened. Each item gains ``happened_at`` (the work's own
    time where the event carries one, else its entry), ``entered_at`` (when it was recorded) and ``time_known``.
    Ordered by happened, then entered, then the stable id, all newest first; an item whose time cannot be read is
    kept (never a failed list), labelled unknown and ordered after the others by entry, then id."""
    known, unknown = [], []
    for event in items:
        snap = event.get("payload_snapshot") or {}
        entered = _instant(event.get("occurred_at"))
        reported = next((t for t in (_instant(snap.get(k)) for k in _HAPPENED_AT_KEYS) if t), None)
        # Without a server time to bound it, a reported time is not believed: the item is unknown, not dated by it.
        believable = reported and entered is not None and entered - HAPPENED_WINDOW <= reported <= entered
        # A life fact states its own day (core.horse_history), which may be years before it was recorded.
        happened = _instant(event.get("asserted_at")) or (reported if believable else entered)
        row = {**event, "entered_at": event.get("occurred_at") if entered else None,
               "happened_at": happened.isoformat() if happened else None, "time_known": happened is not None}
        (known if happened else unknown).append((happened, entered, str(event.get("id") or ""), row))
    floor = datetime.min.replace(tzinfo=timezone.utc)
    known.sort(key=lambda t: (t[0], t[1] or floor, t[2]), reverse=True)
    unknown.sort(key=lambda t: (t[1] or floor, t[2]), reverse=True)
    return [t[3] for t in known] + [t[3] for t in unknown]


FILTERED_READ_LIMIT = 5000


def _history_span(from_date: Optional[str], to_date: Optional[str], zone) -> Optional[tuple]:
    """FF-06-R003 (founder C82): inclusive barn-local dates as the UTC instants they cover, end exclusive, and the last
    instant an entry for them could have been made. Either end may be left open. A bad date is refused rather than
    read as no filter."""
    if not from_date and not to_date:
        return None
    try:
        first = date.fromisoformat(from_date) if from_date else None
        last = date.fromisoformat(to_date) if to_date else None
        if first and last and first > last:
            raise HTTPException(422, "from cannot be after to")
        start = local_day_bounds(datetime.combine(first, dt_time(12), zone), zone)[0] if first else datetime.min.replace(tzinfo=timezone.utc)
        end = local_day_bounds(datetime.combine(last, dt_time(12), zone), zone)[1] if last else datetime.now(timezone.utc) + timedelta(days=1)
        return start, end, end + HAPPENED_WINDOW
    except (ValueError, OverflowError):   # a date at the calendar's edge has no instants, so it is refused too
        raise HTTPException(422, "from and to are dates (YYYY-MM-DD)") from None


def _page(items: List[Dict[str, Any]], span: Optional[tuple], cap: int, unread: bool) -> Dict[str, Any]:
    """The items inside the span, up to the cap; an item with no known time cannot be said to be inside it, so it is
    left out. ``more`` says the dates hold more than this: unread is true when the read itself stopped short."""
    if span is None:
        return {"items": items[:cap]}
    kept = [e for e in items if e.get("time_known") and span[0] <= _instant(e.get("happened_at")) < span[1]]
    page: Dict[str, Any] = {"items": kept[:cap]}
    if unread or len(kept) > cap:
        page["more"] = True
    return page


def owner_timeline_view(event: Dict[str, Any], show_notes: bool = False, *, in_part: bool = False) -> Dict[str, Any]:
    """One task event as the owner side sees it. show_notes: the owner side tapped "Show notes" (owner transparency
    T4, founder Q1-Q4, 31 Oct 2026 18:21Z): the event's note and reason as written when core.care_note_release
    releases them; under review otherwise. The earliest of the server time and the time the text was typed (a
    device's completed_at, a recovered reassignment or a replayed correction) dates it.

    in_part: the task names a horse this reader may not read (core.task_event_scope.in_part). Its title, payload, note
    and reason were typed once for every horse on it, so none of them passes: where the note would have been shown,
    the view says there is one (care_note_release.SHARED_TASK)."""
    if in_part:
        from core import task_event_scope
        event = task_event_scope.without_title(event)
    # The barn's review of a legacy note is staff-side: the owner is never told a note was released or kept as a
    # staff note (founder, 1 Nov 2026 05:14Z). The rule below reads the marker; the view never carries it.
    shown = {k: event[k] for k in OWNER_TIMELINE_KEYS if k in event}   # its marker is not one of them (G-123)
    already = event.get("event_type") == "task.completed" and event.get("category") in OWNER_VISIBLE_CATEGORIES
    if already and not in_part:
        return shown
    raw = event.get("payload_snapshot") or {}
    if already:   # shown whole to a reader of every horse on it, its note with no tap
        snap = {k: raw[k] for k in _OWNER_PART_FACTS if k in raw}
        if _instant(raw.get("completed_at")):   # client-typed: passes only as the time it dates the work by
            snap["completed_at"] = raw["completed_at"]
        from core import care_note_release
        if care_note_release.event_texts(event) and care_note_release.held_state(event):   # None: a staff note now
            shown["notes_state"] = care_note_release.SHARED_TASK
        return {**shown, "payload_snapshot": snap}
    snap = {k: raw[k] for k in _OWNER_SNAPSHOT_FACTS if k in raw}
    if event.get("category") not in OWNER_VISIBLE_CATEGORIES:
        snap["title"] = None  # a title owners never saw may name people; the category label stands in
    if show_notes:
        from core import care_note_release
        texts = care_note_release.event_texts(event)
        if texts and care_note_release.enabled():
            if care_note_release.releasable(event, care_note_release.event_written_at(event)):
                if in_part:
                    shown["notes_state"] = care_note_release.SHARED_TASK
                else:
                    snap.update(texts)
            elif care_note_release.held_state(event):
                shown["notes_state"] = care_note_release.held_state(event)
    return {**shown, "payload_snapshot": snap}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def parse_iso(s: str) -> datetime:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def new_id() -> str:
    return str(uuid.uuid4())


TERMINAL_TASK_STATUSES = {"completed", "skipped", "cancelled"}


def completion_event_id(completion_id: str) -> str:
    """The id of the event a completion writes, so a first attempt and its resend write it once (G-103)."""
    return "evt_" + completion_id


def void_event_id(completion_id: str) -> str:
    """The id of the event a void of this completion writes. A completion is withdrawn once (G-102)."""
    return "evt_void_" + completion_id


def _task_conflict_row(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row.get("id"),
        "title": row.get("title"),
        "category": row.get("category"),
        "status": row.get("status"),
        "scheduled_at": row.get("scheduled_at"),
        "window_start": row.get("window_start"),
        "window_end": row.get("window_end"),
    }


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class TaskTemplateIn(BaseModel):
    category: Literal["feed", "medication", "turnout_out", "turnout_in",
                       "stall_clean", "farrier", "vet", "rehab", "custom"]
    title: str
    description: Optional[str] = None
    linked_horse_ids: List[str] = Field(default_factory=list)
    linked_location_id: Optional[str] = None
    default_assignee_role: Optional[str] = None
    default_assignee_user_id: Optional[str] = None
    rrule: Optional[str] = None  # RFC 5545 RRULE string; None = one-off
    dtstart: Optional[str] = None  # ISO datetime; anchor for the recurrence
    window_minutes_before: int = 30
    window_minutes_after: int = 120
    priority: Literal["critical", "standard", "informational"] = "standard"
    payload_schema: Dict[str, Any] = Field(default_factory=dict)
    payload_defaults: Dict[str, Any] = Field(default_factory=dict)
    active: bool = True

    @field_validator("rrule")
    @classmethod
    def _validate_rrule(cls, v: Optional[str]) -> Optional[str]:
        if not v:
            return v
        try:
            # Quick syntactic validation; full materialization happens later.
            rrulestr(v if v.upper().startswith("RRULE") else f"RRULE:{v}",
                     dtstart=datetime.now(timezone.utc))
        except Exception as exc:
            raise ValueError("That repeat rule isn't valid.") from exc
        return v


class TaskTemplateOut(TaskTemplateIn):
    id: str
    tenant_id: str
    created_by: Optional[str] = None
    created_at: str
    updated_at: str


class AdHocTaskIn(BaseModel):
    """Create a one-off task without a template."""
    category: Literal["feed", "medication", "turnout_out", "turnout_in",
                       "stall_clean", "farrier", "vet", "rehab", "custom"]
    title: str
    linked_horse_ids: List[str] = Field(default_factory=list)
    linked_location_id: Optional[str] = None
    assignee_user_id: Optional[str] = None
    assignee_role: Optional[str] = None
    scheduled_at: str  # ISO
    priority: Literal["critical", "standard", "informational"] = "standard"
    payload: Dict[str, Any] = Field(default_factory=dict)
    window_minutes_before: int = 30
    window_minutes_after: int = 120
    notes: Optional[str] = None
    allow_schedule_conflict: bool = False
    # G1 WS-E (ES-FEAT-TASKS-013): an override is recorded with its reason.
    conflict_override_reason: Optional[str] = None


class TaskPatch(BaseModel):
    title: Optional[str] = None
    assignee_user_id: Optional[str] = None
    assignee_role: Optional[str] = None
    scheduled_at: Optional[str] = None
    priority: Optional[Literal["critical", "standard", "informational"]] = None
    notes: Optional[str] = None
    payload: Optional[Dict[str, Any]] = None
    allow_schedule_conflict: bool = False
    # G1 WS-E (ES-FEAT-TASKS-013): an override is recorded with its reason.
    conflict_override_reason: Optional[str] = None


class CompleteBody(BaseModel):
    turnout_source_version: Optional[str] = None
    client_completion_id: str
    completed_at: Optional[str] = None  # client-reported; defaults to now
    outcome: Literal["done", "partial", "skipped", "refused", "issue"] = "done"
    payload_actual: Dict[str, Any] = Field(default_factory=dict)
    media_ids: List[str] = Field(default_factory=list)
    evidence_attachments: List[Dict[str, Any]] = Field(default_factory=list)
    notes: Optional[str] = None
    # Siri: the instruction binding read back (core/voice_features.py).
    voice_review_binding: Optional[str] = None

    @field_validator("client_completion_id")
    @classmethod
    def _ccid_non_empty(cls, v: str) -> str:
        if not v or len(v) < 6:
            raise ValueError("client_completion_id must be a non-empty stable id (>=6 chars)")
        return v


class BulkCompleteItem(BaseModel):
    task_id: str
    client_completion_id: str
    completed_at: Optional[str] = None
    outcome: Literal["done", "partial", "skipped", "refused", "issue"] = "done"
    payload_actual: Dict[str, Any] = Field(default_factory=dict)
    media_ids: List[str] = Field(default_factory=list)
    evidence_attachments: List[Dict[str, Any]] = Field(default_factory=list)
    notes: Optional[str] = None
    # Siri: the instruction binding read back (core/voice_features.py).
    voice_review_binding: Optional[str] = None


class BulkCompleteBody(BaseModel):
    items: List[BulkCompleteItem]
    shared_note: Optional[str] = None


class SkipBody(BaseModel):
    turnout_source_version: Optional[str] = None
    client_completion_id: str
    reason: Optional[str] = None
    refused: bool = False  # True => outcome=refused; False => skipped
    notes: Optional[str] = None
    voice_review_binding: Optional[str] = None
    completed_at: Optional[str] = None  # client-reported, like CompleteBody: when a skip's note was typed (owner T4)


class ReassignBody(BaseModel):
    assignee_user_id: Optional[str] = None
    assignee_role: Optional[str] = None
    # Read only with CARE_REASSIGNMENT_ENABLED (core/care_task_reassignment.py).
    reason: Optional[str] = None
    client_reassign_id: Optional[str] = None
    # What the task had when the caller read it: its person, its role, or both. The move is stale if either differs.
    expected_assignee_user_id: Optional[str] = None
    expected_assignee_role: Optional[str] = None


# ---------------------------------------------------------------------------
# Engine — pure functions on a Mongo db handle
# ---------------------------------------------------------------------------

class TaskEngine:
    """Owns lifecycle, materialization, completion, and event fan-out.

    Stateless besides the db handle; safe to instantiate per-request.
    """

    def __init__(self, db, analytics_track=None):
        self.db = db
        self._track = analytics_track or (lambda *a, **kw: None)

    @staticmethod
    def build_w1_hay_occurrences(plan, plan_digest, *, staged_at):
        """Pure bounded W1 postimages. No clock/default/rrule/DB fallbacks."""
        from core.care_instruction_versions import _id, utc, stamp, MARKER, CareAssignmentHeld
        instants, keys = plan["occurrences"], plan["occurrence_keys"]
        if len(instants) != len(keys) or len(instants) > 15 or len(set(keys)) != len(keys):
            raise CareAssignmentHeld("invalid_frozen_occurrence_inventory")
        tasks, events = [], []
        for instant, key in zip(instants, keys):
            expected = _id("occurrence", [plan["tenant_id"], plan["barn_id"], plan["template_id"], instant])
            if key != expected or not utc(plan["effective_from"]) <= utc(instant) < utc(plan["effective_until"]):
                raise CareAssignmentHeld("occurrence_identity_or_version_interval_changed")
            task = {"_id": key, "id": key, "tenant_id": plan["tenant_id"], "barn_id": plan["barn_id"],
                    "template_id": plan["template_id"], "category": "feed", "title": "Hay care",
                    "linked_horse_ids": [plan["horse_id"]], "linked_location_id": None,
                    "assignee_user_id": None, "assignee_role": None,
                    "scheduled_at": instant,
                    "window_start": stamp(utc(instant) - timedelta(minutes=plan["window_minutes_before"])),
                    "window_end": stamp(utc(instant) + timedelta(minutes=plan["window_minutes_after"])),
                    "priority": "standard", "status": "scheduled", "notes": None,
                    "client_completion_id": None, "created_at": staged_at, "updated_at": staged_at,
                    MARKER: plan["binding_id"], "instruction_version_id": plan["version_id"],
                    "payload": {**plan["source"]["content"], "instruction_version_id": plan["version_id"],
                                "instruction_plan_digest": plan_digest}}
            event_id = _id("event", [key, "task.created"])
            event = {"_id": event_id, "id": event_id, "tenant_id": plan["tenant_id"], "barn_id": plan["barn_id"],
                     "event_type": "task.created", "task_id": key, "category": "feed",
                     "subject_horse_ids": [plan["horse_id"]], "location_id": None,
                     "actor_user_id": None, "occurred_at": staged_at,
                     "payload_snapshot": {"title": task["title"], "scheduled_at": instant,
                                          "payload": dict(task["payload"]), "priority": task["priority"]}}
            tasks.append(task)
            events.append(event)
        return tasks, events

    # -- index bootstrap --------------------------------------------------
    async def ensure_indexes(self):
        await self.db.tasks.create_index([("tenant_id", 1), ("scheduled_at", 1), ("status", 1)])
        await self.db.tasks.create_index([("tenant_id", 1), ("linked_horse_ids", 1), ("scheduled_at", -1)])
        await self.db.tasks.create_index([("tenant_id", 1), ("assignee_user_id", 1), ("status", 1)])
        await self.db.tasks.create_index([("tenant_id", 1), ("template_id", 1), ("scheduled_at", 1)])
        await self.db.task_templates.create_index([("tenant_id", 1), ("active", 1), ("category", 1)])
        await self.db.task_completions.create_index(
            [("task_id", 1), ("client_completion_id", 1)], unique=True,
        )
        await self.db.task_completions.create_index([("tenant_id", 1), ("completed_at", -1)])
        await self.db.task_events.create_index([("tenant_id", 1), ("subject_horse_ids", 1), ("occurred_at", -1)])
        await self.db.task_events.create_index([("tenant_id", 1), ("actor_user_id", 1), ("occurred_at", -1)])
        await self.db.task_events.create_index([("tenant_id", 1), ("event_type", 1), ("occurred_at", -1)])
        await self.db.task_events.create_index("id")   # the bell list reads a page's events by id on every poll
        # Phase-B: indexes for engine-projected health collections
        await self.db.vet_records.create_index([("horse_id", 1), ("date", -1)])
        await self.db.vet_records.create_index([("linked_task_id", 1)])
        await self.db.farrier_history.create_index([("horse_id", 1), ("date", -1)])
        await self.db.farrier_history.create_index([("linked_task_id", 1)])
        from core import care_task_reassignment
        await care_task_reassignment.ensure_indexes(self.db)  # FF-21-R003 planned carries
        # FF-09-R010, FF-10-R002: one closing completion per task and one log per dose. Built switch or no switch, as a
        # dose takes the claim either way. Both are partial, so rows that carry no claim can't fail the build. Only the
        # lane's own switch makes a failure stop what follows: a switched-off environment boots as it did.
        from core import care_task_outcomes
        await care_task_outcomes.ensure_claim_index(self.db, strict=care_task_outcomes.enabled())
        await care_task_outcomes.ensure_med_occurrence_index(self.db)
        # FF-21-R002: find a moved occurrence by where it began, without a scan.
        from core import care_recurrence
        if care_recurrence.enabled():
            await self.db.tasks.create_index([("tenant_id", 1), ("template_id", 1), ("occurrence_key", 1)])

    # -- materialization --------------------------------------------------
    def _expand_rrule(self, template: dict, horizon: datetime, tz=None) -> List[datetime]:
        rule = template.get("rrule")
        dtstart_raw = template.get("dtstart")
        if not rule:
            # one-off: emit a single occurrence at dtstart (if in horizon window)
            if dtstart_raw:
                return [parse_iso(dtstart_raw)]
            return []
        dtstart = parse_iso(dtstart_raw) if dtstart_raw else now_utc()
        # G1 WS-E (ES-FEAT-TASKS-014): a template's clock time is the barn's
        # local time, so "07:00 daily" stays 07:00 across a DST change.
        if tz is not None:
            dtstart = dtstart.astimezone(tz) if dtstart.tzinfo else dtstart.replace(tzinfo=tz)
        rrule_str = rule if rule.upper().startswith("RRULE") else f"RRULE:{rule}"
        try:
            rule_obj = rrulestr(rrule_str, dtstart=dtstart)
        except Exception:
            logger.exception("Invalid rrule for template %s", template.get("id"))
            return []
        # Bound by 14-day horizon AND a sane upper count to avoid runaway loops.
        start_window = now_utc() - timedelta(days=1)
        return [o for o in rule_obj.between(start_window, horizon, inc=True)][:500]

    @staticmethod
    def _build_task_doc(template: dict, occ: datetime, tenant_id: str, barn_id: str) -> dict:
        wb = int(template.get("window_minutes_before", 30) or 0)
        wa = int(template.get("window_minutes_after", 120) or 0)
        now_iso = iso(now_utc())
        return {
            "id": new_id(),
            "tenant_id": tenant_id,
            "barn_id": barn_id,
            "template_id": template["id"],
            "category": template["category"],
            "title": template["title"],
            "linked_horse_ids": list(template.get("linked_horse_ids", [])),
            "linked_location_id": template.get("linked_location_id"),
            "assignee_user_id": template.get("default_assignee_user_id"),
            "assignee_role": template.get("default_assignee_role"),
            "scheduled_at": iso(occ),
            "window_start": iso(occ - timedelta(minutes=wb)),
            "window_end": iso(occ + timedelta(minutes=wa)),
            "priority": template.get("priority", "standard"),
            "status": "scheduled",
            "payload": dict(template.get("payload_defaults") or {}),
            "notes": None,
            "client_completion_id": None,
            "created_at": now_iso,
            "updated_at": now_iso,
        }

    async def materialize_template(self, template: dict) -> int:
        """Create future Task occurrences for this template up to the horizon.
        Idempotent: existing tasks at the same scheduled_at are kept untouched.
        """
        if "care_instruction_binding_id" in template:
            raise HTTPException(409, "Care rolling materialization requires its protected instruction contract")
        if not template.get("active", True):
            return 0
        horizon = now_utc() + timedelta(days=MATERIALIZE_HORIZON_DAYS)
        tz = await barn_zone(self.db, template.get("barn_id") or PRIMARY_BARN_ID)

        tenant_id = template.get("tenant_id", DEFAULT_TENANT_ID)
        # `or`, not a two-arg .get(): a template carrying an explicit
        # barn_id: null must not propagate that null into every task
        # materialized from it (the backfill only ever stamps null ->
        # primary, so primary is the one value it can legitimately mean).
        barn_id = template.get("barn_id") or PRIMARY_BARN_ID
        # FF-21-R002: an occurrence's original time and slot stay taken once
        # recorded (switch on or off); only the stamping below is switched.
        from core import care_recurrence
        rows = await self.db.tasks.find(
            care_recurrence.existing_query(tenant_id, barn_id, template["id"],
                                           iso(care_recurrence.rows_cutoff(now_utc(), tz))),
            {"_id": 0, "scheduled_at": 1, care_recurrence.KEY_FIELD: 1, care_recurrence.SLOT_FIELD: 1,
             care_recurrence.DAY_COUNT_FIELD: 1, care_recurrence.RULE_DAY_COUNT: 1},
        ).to_list(2000)
        planned = await care_recurrence.plan(self, self.db, template, tenant_id=tenant_id, barn_id=barn_id,
                                             tz=tz, rows=rows, horizon=horizon)
        new_docs = [self._build_task_doc(template, occ, tenant_id, barn_id) for occ, _ in planned]
        counts = care_recurrence.day_counts(template, care_recurrence.rows_cutoff(now_utc(), tz), horizon, tz)
        for doc, (occ, _) in zip(new_docs, planned):
            care_recurrence.stamp_rule_day_count(doc, counts, occ, tz)
        from core import care_task_reassignment
        if not new_docs:
            await care_task_reassignment.resolve_pending_carries(self.db, self, template, tz)
            return 0
        if care_recurrence.enabled():
            for doc, (_, slot) in zip(new_docs, planned):
                care_recurrence.stamp_occurrence(doc, template, slot)
        await self.db.tasks.insert_many(new_docs)
        for doc in new_docs:
            await self.emit_event(
                tenant_id=tenant_id,
                event_type="task.created",
                task=doc,
                actor_user_id=None,
            )
        await care_task_reassignment.resolve_pending_carries(self.db, self, template, tz)
        return len(new_docs)

    async def materialize_all(self, tenant_id: str = DEFAULT_TENANT_ID,
                              barn_id: Optional[str] = None) -> int:
        q: Dict[str, Any] = {"tenant_id": tenant_id, "active": True,
                             "care_instruction_binding_id": {"$exists": False}}
        if barn_id is not None:
            q["barn_id"] = barn_id
        templates = await self.db.task_templates.find(
            q,
            {"_id": 0},
        ).to_list(500)
        total = 0
        for tpl in templates:
            if "care_instruction_binding_id" in tpl:
                # Its frozen horizon is truthful. Holding continuation must
                # not starve the ordinary templates in this same batch.
                continue
            total += await self.materialize_template(tpl)
        return total

    # -- lifecycle helpers ------------------------------------------------
    @staticmethod
    def _derive_status(task: dict, current: Optional[datetime] = None) -> str:
        """Lazy status derivation for the read path. Persisted status wins
        for terminal states; for live tasks we compute against the wall clock.
        """
        persisted = task.get("status", "scheduled")
        if persisted in ("completed", "skipped", "cancelled", "in_progress"):
            return persisted
        now = current or now_utc()
        ws = parse_iso(task["window_start"]) if task.get("window_start") else None
        we = parse_iso(task["window_end"]) if task.get("window_end") else None
        if we and now > we:
            return "overdue"
        if ws and now >= ws:
            return "due"
        return "scheduled"

    # -- event fan-out ---------------------------------------------------
    async def emit_event(self, *, tenant_id: str, event_type: str, task: dict,
                         actor_user_id: Optional[str],
                         extra: Optional[dict] = None, event_id: Optional[str] = None):
        # subject horses are always the task's linked horses (denormalized).
        # A caller-chosen event_id is also the _id, so a retry cannot write it twice.
        event_doc = {
            **({"_id": event_id} if event_id else {}),
            "id": event_id or new_id(),
            "tenant_id": tenant_id,
            "barn_id": task.get("barn_id") or PRIMARY_BARN_ID,
            "event_type": event_type,
            "task_id": task.get("id"),
            "category": task.get("category"),
            "actor_user_id": actor_user_id,
            "subject_horse_ids": list(task.get("linked_horse_ids", []) or []),
            "location_id": task.get("linked_location_id"),
            "occurred_at": iso(now_utc()),
            "payload_snapshot": {
                "title": task.get("title"),
                "priority": task.get("priority"),
                "scheduled_at": task.get("scheduled_at"),
                "payload": task.get("payload"),
                **(extra or {}),
            },
        }
        await self.db.task_events.insert_one(event_doc)

    # -- completion helpers ---------------------------------------------
    @staticmethod
    def _build_completion_doc(task_id: str, body: CompleteBody, user: dict,
                              tenant_id: str, barn_id: str) -> dict:
        completed_at = body.completed_at or iso(now_utc())
        payload_media = body.payload_actual.get("media_ids") if isinstance(body.payload_actual, dict) else []
        media_ids = list(dict.fromkeys([*(body.media_ids or []), *((payload_media or []) if isinstance(payload_media, list) else [])]))
        return {
            "id": new_id(),
            "tenant_id": tenant_id,
            "barn_id": barn_id,
            "task_id": task_id,
            "completed_by_user_id": user["id"],
            "completed_at": completed_at,
            "server_received_at": iso(now_utc()),
            "outcome": body.outcome,
            "payload_actual": body.payload_actual,
            "notes": body.notes,
            "media_ids": media_ids,
            "evidence_attachments": body.evidence_attachments,
            "client_completion_id": body.client_completion_id,
            "voided": False,
            "voided_by_user_id": None,
            "voided_reason": None,
        }

    async def _record_task_evidence(self, task: dict, completion: dict, body: CompleteBody,
                                    user: dict, tenant_id: str, barn_id: str) -> List[dict]:
        from core.recovery_attachments import accept_task_references
        await accept_task_references(self.db, user, task["id"], completion["id"], body.evidence_attachments)
        rows: List[dict] = []
        linked_horse_ids = list(task.get("linked_horse_ids") or [])
        now = iso(now_utc())

        for media_id in completion.get("media_ids") or []:
            if not media_id:
                continue
            rows.append({
                "id": new_id(),
                "tenant_id": tenant_id,
                "barn_id": barn_id,
                "task_id": task["id"],
                "completion_id": completion["id"],
                "evidence_type": "media",
                "media_id": media_id,
                "source": "task_completion",
                "created_at": now,
                "created_by_user_id": user["id"],
                "linked_horse_ids": linked_horse_ids,
            })

        for item in body.evidence_attachments or []:
            if not isinstance(item, dict):
                continue
            rows.append({
                "id": new_id(),
                "tenant_id": tenant_id,
                "barn_id": barn_id,
                "task_id": task["id"],
                "completion_id": completion["id"],
                "evidence_type": item.get("type") or "attachment",
                "media_id": item.get("media_id"),
                "document_url": item.get("document_url") or item.get("url"),
                "private_draft_id": item.get("private_draft_id"),
                "private_attachment_id": item.get("private_attachment_id"),
                "label": item.get("label"),
                "metadata": item.get("metadata") or {},
                "source": "task_completion",
                "created_at": now,
                "created_by_user_id": user["id"],
                "linked_horse_ids": linked_horse_ids,
            })

        for row in rows:
            await self.db.task_evidence.insert_one(row)
        return rows

    @staticmethod
    def _outcome_to_status(outcome: str) -> str:
        # refused behaves operationally as skipped; outcome preserved on completion.
        if outcome in ("skipped", "refused"):
            return "skipped"
        return "completed"

    async def _append_duplicate_note(self, canonical: dict, body: CompleteBody, user: dict):
        completed_at = body.completed_at or iso(now_utc())
        extra_note = (
            f"Also marked {body.outcome} by {user.get('full_name', 'user')} @ {completed_at}"
        )
        existing_notes = canonical.get("notes") or ""
        new_notes = (existing_notes + ("\n" if existing_notes else "") + extra_note)[:2000]
        await self.db.task_completions.update_one(
            {"id": canonical["id"],
             "tenant_id": canonical.get("tenant_id", DEFAULT_TENANT_ID),
             "barn_id": canonical.get("barn_id", PRIMARY_BARN_ID)},
            {"$set": {"notes": new_notes}},
        )

    # -- category post-completion hooks ------------------------------
    # Phase-B (Feb 20 2026): vet/farrier completions write back to the legacy
    # historical collections so the existing Health page + analytics see the
    # outcome immediately. Engine remains source of truth; these rows are
    # denormalized projections for read-paths that haven't migrated yet.

    @staticmethod
    def _require_finite_cost(task: dict, body: CompleteBody) -> None:
        """A vet or farrier record reads this cost on done or partial, and float() takes "inf" and "NaN" from a dict body. It's checked
        before the completion is written, as is an integer too large for a float. Anything else float() can't read, such as a word, keeps its old path: the record is dropped and the completion stands."""
        if task.get("category") not in ("vet", "farrier") or body.outcome not in ("done", "partial"):
            return
        try:
            cost = float((body.payload_actual or {}).get("cost") or 0)
        except (TypeError, ValueError):
            return
        except OverflowError:
            cost = math.inf
        if not math.isfinite(cost):
            raise HTTPException(422, "cost must be a number")

    @staticmethod
    def _build_vet_record(task: dict, body: CompleteBody, completion_id: str, barn_id: str) -> dict:
        pa = body.payload_actual or {}
        snap = task.get("payload") or {}
        horse_ids = task.get("linked_horse_ids") or []
        return {
            "id": new_id(),
            "barn_id": barn_id,
            "horse_id": horse_ids[0] if horse_ids else None,
            "horse_ids": horse_ids,  # multi-horse support without breaking single-horse readers
            "type": pa.get("type") or snap.get("type") or "exam",
            "title": task.get("title") or "Vet visit",
            "date": (body.completed_at or iso(now_utc())).split("T")[0],
            "vet_name": pa.get("vet_name") or snap.get("vet_name"),
            "notes": pa.get("notes") or body.notes,
            "document_url": pa.get("document_url"),
            "cost": float(pa.get("cost") or 0),
            "follow_up_due": pa.get("follow_up_due"),
            "linked_task_id": task.get("id"),
            "linked_completion_id": completion_id,
            "source": "task_engine",
            "created_at": iso(now_utc()),
        }

    @staticmethod
    def _build_farrier_record(task: dict, body: CompleteBody, completion_id: str, barn_id: str) -> dict:
        pa = body.payload_actual or {}
        snap = task.get("payload") or {}
        horse_ids = task.get("linked_horse_ids") or []
        return {
            "id": new_id(),
            "barn_id": barn_id,
            "horse_id": horse_ids[0] if horse_ids else None,
            "horse_ids": horse_ids,
            "farrier_name": pa.get("farrier_name") or snap.get("farrier_name"),
            "shoes_on": pa.get("shoes_on") or snap.get("shoes_on") or [],
            "trim_notes": pa.get("trim_notes") or body.notes,
            "cost": float(pa.get("cost") or 0),
            "date": (body.completed_at or iso(now_utc())).split("T")[0],
            "next_visit_due": pa.get("next_visit_due"),
            "linked_task_id": task.get("id"),
            "linked_completion_id": completion_id,
            "source": "task_engine",
            "created_at": iso(now_utc()),
        }

    async def _auto_schedule_follow_up(self, task: dict, follow_up_due: str,
                                       tenant_id: str, actor_user_id: Optional[str]):
        """Create a one-off task occurrence for the next scheduled vet/farrier visit."""
        if not follow_up_due:
            return None
        # Parse to ISO; accept either YYYY-MM-DD or full ISO
        try:
            if "T" in follow_up_due:
                sched = parse_iso(follow_up_due)
            else:
                sched = datetime.fromisoformat(f"{follow_up_due}T09:00:00+00:00")
        except Exception:
            logger.warning("follow_up_due unparseable: %r", follow_up_due)
            return None
        wb = 60 * 24  # 24h before
        wa = 60 * 24 * 2  # 48h after — vet/farrier visits often slip
        doc = {
            "id": new_id(),
            "tenant_id": tenant_id,
            "barn_id": task.get("barn_id") or PRIMARY_BARN_ID,
            "template_id": None,
            "category": task.get("category"),
            "title": f"Follow-up: {task.get('title')}",
            "linked_horse_ids": list(task.get("linked_horse_ids") or []),
            "linked_location_id": task.get("linked_location_id"),
            "assignee_user_id": task.get("assignee_user_id"),
            "assignee_role": task.get("assignee_role"),
            "scheduled_at": iso(sched),
            "window_start": iso(sched - timedelta(minutes=wb)),
            "window_end": iso(sched + timedelta(minutes=wa)),
            "priority": task.get("priority", "standard"),
            "status": "scheduled",
            "payload": dict(task.get("payload") or {}),
            "notes": "Auto-scheduled from prior visit",
            "client_completion_id": None,
            "created_at": iso(now_utc()),
            "updated_at": iso(now_utc()),
            "parent_task_id": task.get("id"),
        }
        await self.db.tasks.insert_one(doc)
        await self.emit_event(
            tenant_id=tenant_id,
            event_type="task.created",
            task=doc,
            actor_user_id=actor_user_id,
            extra={"reason": "follow_up_auto_scheduled"},
        )
        return doc["id"]

    async def _post_complete_hooks(self, task: dict, body: CompleteBody,
                                    completion: dict, user: dict, tenant_id: str) -> dict:
        """Run category-specific side effects. All failures are logged but never
        block the completion path — operational realism over strict consistency.
        Returns a dict of side-effect outputs to enrich the TaskEvent snapshot.
        """
        side_effects: Dict[str, Any] = {}
        cat = task.get("category")
        barn_id = task.get("barn_id") or PRIMARY_BARN_ID
        try:
            if cat == "vet" and body.outcome in ("done", "partial"):
                rec = self._build_vet_record(task, body, completion["id"], barn_id)
                # FF-06-R008 and 14d: the person who completed the visit recorded it, as they were then.
                from core.authorship import author_snapshot  # read when used: harnesses load task_engine with admitted sources only
                rec.update(await author_snapshot(self.db, user, barn_id=barn_id))
                await self.db.vet_records.insert_one(rec)
                side_effects["vet_record_id"] = rec["id"]
                side_effects["cost"] = rec["cost"]
                side_effects["vet_name"] = rec["vet_name"]
                if rec["follow_up_due"]:
                    side_effects["follow_up_task_id"] = await self._auto_schedule_follow_up(
                        task, rec["follow_up_due"], tenant_id, user["id"],
                    )
            elif cat == "farrier" and body.outcome in ("done", "partial"):
                rec = self._build_farrier_record(task, body, completion["id"], barn_id)
                await self.db.farrier_history.insert_one(rec)
                side_effects["farrier_record_id"] = rec["id"]
                side_effects["cost"] = rec["cost"]
                side_effects["farrier_name"] = rec["farrier_name"]
                if rec["next_visit_due"]:
                    side_effects["follow_up_task_id"] = await self._auto_schedule_follow_up(
                        task, rec["next_visit_due"], tenant_id, user["id"],
                    )
        except Exception:
            logger.exception("post-complete hook failed for task=%s category=%s",
                              task.get("id"), cat)
        # FD-2026-10-09-52 (F-35-10): a member's report waiting on this task
        # closes as superseded when staff record the task done first.
        try:
            from core.community_help import supersede_pending_reports
            closed = await supersede_pending_reports(self.db, task=task, completion=completion, actor=user)
            if closed:
                side_effects["community_reports_superseded"] = closed
        except Exception:
            logger.exception("community-help supersession failed for task=%s", task.get("id"))
        return side_effects

    # -- completion ------------------------------------------------------
    async def _emit_once(self, **event) -> bool:
        """Write an event under a caller-chosen id. A second write of that id finds it written and stops.

        True when this call wrote it, False when another attempt of the same record already had."""
        try:
            await self.emit_event(**event)
        except DuplicateKeyError:
            return False   # a resend of the same record wrote it first
        return True

    async def _finish_resent_completion(self, task: dict, completion: dict, tenant_id: str, barn_id: str) -> dict:
        """G-103: a resend of a stored completion finishes what its first attempt left undone, once.

        The first attempt stores the completion, then sets the task's status, then writes its event, with no
        transaction. A resend sets the status the completion gives unless the task is closed (a progress record
        never reopens one), and writes the event under the completion's own id when none was written for it.
        A voided or duplicate record is left as it is. The evidence, the post-completion hooks and the limits
        check are not run again: they create records.
        """
        from core import care_task_outcomes
        if completion.get("voided"):
            return task
        progress = bool(completion.get(care_task_outcomes.PROGRESS_FIELD))
        status = care_task_outcomes.OPEN_STATUS if progress else self._outcome_to_status(completion.get("outcome"))
        if task.get("status") not in TERMINAL_TASK_STATUSES and task.get("status") != status:
            task_set = {"status": status, "updated_at": iso(now_utc()),
                        **({} if progress else {"client_completion_id": completion.get("client_completion_id")})}
            task_scope = {"id": task["id"], "tenant_id": tenant_id, "barn_id": barn_id}
            moved = await self.db.tasks.update_one(
                {**task_scope, "status": {"$nin": sorted(TERMINAL_TASK_STATUSES)}}, {"$set": task_set})
            if moved.matched_count:
                task = {**task, **task_set}
            else:   # closed meanwhile: answer with the task as it now stands
                task = await self.db.tasks.find_one(task_scope, {"_id": 0}) or task
        # Its own id finds an event written since events took the completion's id. One written before has another
        # id: look that up by the completion, on this task, among events since the completion was received.
        kinds = ["task.completed", "task.skipped", care_task_outcomes.PARTIAL_EVENT]
        received = completion.get("server_received_at")
        if not await self.db.task_events.find_one({"_id": completion_event_id(completion["id"])}, {"_id": 1}) \
                and not await self.db.task_events.find_one(
                    {"tenant_id": tenant_id, "barn_id": barn_id, "task_id": task["id"], "event_type": {"$in": kinds},
                     **({"occurred_at": {"$gte": received}} if received else {}),
                     "payload_snapshot.completion_id": completion["id"]}, {"_id": 1}):
            await self._emit_once(
                tenant_id=tenant_id,
                event_type=care_task_outcomes.PARTIAL_EVENT if progress else (
                    "task.skipped" if status == "skipped" else "task.completed"),
                task=task,
                actor_user_id=completion.get("completed_by_user_id"),
                event_id=completion_event_id(completion["id"]),
                extra={"outcome": completion.get("outcome"), "completion_id": completion["id"],
                       "notes": completion.get("notes"),
                       "completed_at": completion.get("completed_at"),
                       "media_ids": completion.get("media_ids", []),
                       "evidence_attachment_count": len(completion.get("evidence_attachments") or [])},
            )
        return task

    async def complete_task(self, task_id: str, body: CompleteBody, user: dict,
                            tenant_id: str = DEFAULT_TENANT_ID, *, turnout_review=None,
                            server_minted_key: bool = False) -> dict:
        category_row = await self.db.tasks.find_one({"id": task_id, "tenant_id": tenant_id, "barn_id": resolve_barn_id(user)}, {"category": 1, "linked_horse_ids": 1, "window_start": 1, "scheduled_at": 1, "id": 1, "template_id": 1})
        from core import care_instruction_reviews  # FF-08-R005 / C65: an unreviewed urgent change holds "done"
        if category_row and care_instruction_reviews.enabled() and not await self.db.task_completions.find_one(
                {"task_id": task_id, "tenant_id": tenant_id, "client_completion_id": body.client_completion_id}, {"_id": 1}):
            await care_instruction_reviews.require_reviewed(self.db, user, resolve_barn_id(user),
                                                            category_row.get("linked_horse_ids") or [], body.outcome,
                                                            body.completed_at, category_row)
        if body.turnout_source_version is not None or (category_row or {}).get("category") in {"turnout_out", "turnout_in"}:
            from core.turnout_recording import record
            return await record(self, task_id, body, user, tenant_id, review=turnout_review)
        barn_id = resolve_barn_id(user)
        task = await self.db.tasks.find_one(
            {"id": task_id, "tenant_id": tenant_id, "barn_id": barn_id}, {"_id": 0},
        )
        if not task:
            raise HTTPException(404, "Task not found")

        from core import care_hay_fed   # FF-08-R003: one feeding a day, when one off the plan is recorded all the same

        async def _put_right(row):
            # The feeding as it is stored once its day is right, whoever put it so: this request, its first try or
            # another person's meanwhile. Any other task is answered as it is here.
            if not care_hay_fed.change.follows(row):
                return row
            await care_hay_fed.settle(self, row, actor_id=user["id"])
            return await self.db.tasks.find_one({"id": task_id, "tenant_id": tenant_id, "barn_id": barn_id},
                                                {"_id": 0}) or row
        # Idempotency: same (task_id, client_completion_id) — return existing.
        existing = await self.db.task_completions.find_one(
            {"task_id": task_id, "tenant_id": tenant_id, "barn_id": barn_id,
             "client_completion_id": body.client_completion_id},
            {"_id": 0},
        )
        if existing:
            # A device's key answers only its author. A key the server mints
            # for a shared review (community help) may be replayed by any
            # reviewer the calling route already authorized.
            if not server_minted_key:
                from core.field_reliability import require_replay_author
                require_replay_author(existing, "completed_by_user_id", user)
            task = await self._finish_resent_completion(task, existing, tenant_id, barn_id)
            from core import care_dose_outcomes  # C58: a replay tells whoever its first attempt missed
            await care_dose_outcomes.after_record(self.db, task, existing, user)
            return {"task": await _put_right(task), "completion": existing, "deduped": True}

        self._require_finite_cost(task, body)

        # FF-21-R004 (CARE_TASK_OUTCOMES_ENABLED): partial is not done.
        from core import care_task_outcomes
        honest = care_task_outcomes.enabled()
        if honest:
            care_task_outcomes.require_reason(body.outcome, body.payload_actual, body.notes)
        from core import care_dose_outcomes  # FF-10-R003 / C58: a dose says what was given, when, and why not
        care_dose_outcomes.check(task, outcome=body.outcome, payload_actual=body.payload_actual, notes=body.notes,
                                 completed_at=body.completed_at)

        from core.recovery_attachments import validate_task_references
        await validate_task_references(self.db, user, task_id, body.evidence_attachments)

        canonical = await self.db.task_completions.find_one(
            {"task_id": task_id, "tenant_id": tenant_id, "barn_id": barn_id,
             "voided": {"$ne": True}, **care_task_outcomes.canonical_filter()}, {"_id": 0},
        )
        completion = self._build_completion_doc(task_id, body, user, tenant_id, barn_id)
        stays_open = honest and care_task_outcomes.leaves_open(body.outcome)
        if stays_open:
            completion[care_task_outcomes.PROGRESS_FIELD] = True

        async def _replay_same_key():
            # The same client_completion_id raced in (a queued retry): replay it.
            existing = await self.db.task_completions.find_one(
                {"task_id": task_id, "tenant_id": tenant_id, "barn_id": barn_id,
                 "client_completion_id": body.client_completion_id}, {"_id": 0})
            if not existing:
                return None
            if not server_minted_key:
                from core.field_reliability import require_replay_author
                require_replay_author(existing, "completed_by_user_id", user)
            # G-103: the attempt that stored it may yet fail before its status or event; finish them here too.
            finished = await self._finish_resent_completion(task, existing, tenant_id, barn_id)
            # C58: as a resend found by the lookup does, it tells whoever its first attempt missed, and no one twice.
            await care_dose_outcomes.after_record(self.db, task, existing, user)
            return {"task": await _put_right(finished), "completion": existing, "deduped": True}

        async def _as_duplicate(canonical_row):
            # G-134: the record this one duplicates may have stopped before its status or event. Finish them first,
            # once, so this one is stored only after they stand: a resend of this one then finds the record again.
            nonlocal task
            task = await self._finish_resent_completion(task, canonical_row, tenant_id, barn_id)
            completion["voided"] = True
            completion["voided_reason"] = "duplicate_concurrent_completion"
            completion.pop(care_task_outcomes.CLAIM_FIELD, None)
            completion.pop("_id", None)
            try:
                await self.db.task_completions.insert_one(completion)
            except DuplicateKeyError:
                replay = await _replay_same_key()
                if replay is None:
                    raise
                return replay
            completion.pop("_id", None)
            await self._append_duplicate_note(canonical_row, body, user)
            await care_dose_outcomes.after_record(self.db, task, completion, user)   # a second dose is still an error
            return {"task": await _put_right(task), "completion": canonical_row, "deduped": False,
                    "duplicate_note_appended": True}

        # Concurrency: a different completion already canonicalized this task.
        if canonical:
            return await _as_duplicate(canonical)

        if (honest or task.get("category") == "medication") and not stays_open:
            # FF-09-R010: one closing completion per task, enforced by the index. A dose takes it whatever the
            # switch says (FF-10-R002): it is the one record two people must never both commit.
            if await care_task_outcomes.ensure_claim_index(self.db):
                completion[care_task_outcomes.CLAIM_FIELD] = task_id
        try:
            await self.db.task_completions.insert_one(completion)
        except DuplicateKeyError as error:
            if not care_task_outcomes.is_claim_conflict(error):
                replay = await _replay_same_key()
                if replay is None:
                    raise
                return replay
            # Another completion id closed this task between our read and write.
            winner = await self.db.task_completions.find_one(
                {"task_id": task_id, "tenant_id": tenant_id, "barn_id": barn_id, "voided": {"$ne": True},
                 care_task_outcomes.CLAIM_FIELD: task_id, **care_task_outcomes.canonical_filter()}, {"_id": 0})
            if not winner:
                raise
            return await _as_duplicate(winner)
        completion.pop("_id", None)
        await self._record_task_evidence(task, completion, body, user, tenant_id, barn_id)

        new_status = care_task_outcomes.OPEN_STATUS if stays_open else self._outcome_to_status(body.outcome)
        task_set = {"status": new_status, "updated_at": iso(now_utc())}
        task_scope = {"id": task_id, "tenant_id": tenant_id, "barn_id": barn_id}
        if stays_open:
            # A progress record never reopens a task another outcome just closed.
            moved = await self.db.tasks.update_one(
                {**task_scope, "status": {"$nin": sorted(TERMINAL_TASK_STATUSES)}}, {"$set": task_set})
            if not moved.matched_count:
                current = await self.db.tasks.find_one(task_scope, {"_id": 0, "status": 1}) or {}
                new_status = current.get("status") or new_status
        else:
            task_set["client_completion_id"] = body.client_completion_id
            await self.db.tasks.update_one(task_scope, {"$set": task_set})
        task["status"] = new_status

        # Phase-B post-completion hooks (vet → vet_record; farrier → farrier_history;
        # follow-up auto-scheduling). Side-effect outputs ride along on the event.
        # A partial progress record runs none: they run once, when the task closes.
        side_effects = {} if stays_open else await self._post_complete_hooks(task, body, completion, user, tenant_id)
        from core import care_rehab_limits  # FF-10-R007: what was observed, against the limits in force
        limits_check = await care_rehab_limits.after_completion(self.db, task, completion, user,
                                                                closing=not stays_open)
        if limits_check is not None:
            completion["limits_check"] = limits_check

        if stays_open:
            event_type = care_task_outcomes.PARTIAL_EVENT
        else:
            event_type = "task.skipped" if new_status == "skipped" else "task.completed"
        written = await self._emit_once(
            tenant_id=tenant_id,
            event_type=event_type,
            task=task,
            actor_user_id=user["id"],
            event_id=completion_event_id(completion["id"]),
            extra={"outcome": body.outcome, "completion_id": completion["id"],
                   "notes": body.notes,
                   "completed_at": completion.get("completed_at"),  # the device time: dates the note (T4)
                   "media_ids": completion.get("media_ids", []),
                   "evidence_attachment_count": len(completion.get("evidence_attachments") or []),
                   **side_effects},
        )
        if not written and side_effects:
            # A resend wrote this record's event while the hooks ran (G-103): their facts still go on it.
            await self.db.task_events.update_one(
                {"_id": completion_event_id(completion["id"])},
                {"$set": {f"payload_snapshot.{key}": value for key, value in side_effects.items()}})
        if not stays_open:  # C58: a medication error tells management, the owner side and a vet with a grant
            await care_dose_outcomes.after_record(self.db, task, completion, user)
        task = await _put_right(task)
        try:
            res = self._track(f"task.{body.outcome}", {"task_id": task_id, "category": task.get("category")}, user["id"])
            # _track may be sync or async depending on how the engine was wired.
            if hasattr(res, "__await__"):
                await res
        except Exception:
            logger.debug("analytics track failed", exc_info=True)
        return {"task": task, "completion": completion, "deduped": False}

    async def skip_task(self, task_id: str, body: SkipBody, user: dict,
                        tenant_id: str = DEFAULT_TENANT_ID) -> dict:
        comp = CompleteBody(
            turnout_source_version=body.turnout_source_version,
            client_completion_id=body.client_completion_id,
            outcome="refused" if body.refused else "skipped",
            payload_actual={"reason": body.reason} if body.reason else {},
            notes=body.notes,
            completed_at=body.completed_at,
        )
        return await self.complete_task(task_id, comp, user, tenant_id)

    async def void_completion(self, task_id: str, reason: str, user: dict,
                              tenant_id: str = DEFAULT_TENANT_ID, *, client_void_id=None, expected_completion_id=None) -> dict:
        barn_id = resolve_barn_id(user)
        category_row = await self.db.tasks.find_one({"id": task_id, "tenant_id": tenant_id, "barn_id": barn_id}, {
            "category": 1, "id": 1, "barn_id": 1, "care_instruction_binding_id": 1})
        if (category_row or {}).get("category") in {"turnout_out", "turnout_in"}:
            from core.turnout_recording import void
            return await void(self, task_id, reason or "voided", user, tenant_id, client_void_id=client_void_id, expected_completion_id=expected_completion_id)
        from core import care_task_outcomes  # a partial progress record is not what closed the task
        dose = (category_row or {}).get("category") == care_task_outcomes.MEDICATION_CATEGORY
        void_id = expected = None
        if not dose:
            reason = reason or "voided"   # other care keeps its rule: a void needs no reason
            # G-102: a resent void answers with the first one, and a void withdraws only the record it names.
            # An id that is not text of turnout's lengths is left out, as before.
            if isinstance(client_void_id, str) and 6 <= len(client_void_id) <= 128:
                void_id = client_void_id
            if isinstance(expected_completion_id, str) and 1 <= len(expected_completion_id) <= 128:
                expected = expected_completion_id
            if void_id:
                resent = await self._resent_void(task_id, void_id, reason, user, tenant_id, barn_id)
                if resent:
                    return resent
        live = {"task_id": task_id, "voided": {"$ne": True}, "tenant_id": tenant_id, "barn_id": barn_id}
        canonical = await self.db.task_completions.find_one(
            {**live, **care_task_outcomes.canonical_filter()}, {"_id": 0},
        )
        from core import care_hay_fed   # FF-08-R003: what a record off the plan stood down is work again without it
        if not canonical:
            # Nothing closed the task; a partial recorded by mistake can still be voided.
            canonical = await self.db.task_completions.find_one(
                {**live, care_task_outcomes.PROGRESS_FIELD: True}, {"_id": 0},
            )
            # Unless a first try withdrew a hay feeding's record and stopped on the way: that one is finished here.
            finished = await care_hay_fed.settle(self, category_row or {}, actor_id=user["id"])
            if finished and expected in (None, finished):   # G-102: only the record this one names
                return {"ok": True, "voided_completion_id": finished}
        if not canonical:
            raise HTTPException(404, "No active completion to void")
        if expected and expected != canonical["id"]:
            # The record this void names is not the one it would withdraw: withdraw nothing, as when none is live.
            raise HTTPException(404, "No active completion to void")
        if dose and expected_completion_id and expected_completion_id != canonical["id"]:
            # The record this void was written about is no longer the live one: never void another dose instead.
            raise HTTPException(409, {"code": "care_dose_record_changed",
                                      "message": "This dose record just changed. Reload it and try again."})
        if dose:
            # Founder C59: voiding a dose is a correction. Whoever recorded it, within 24 hours, or barn management;
            # a reason always. The record stays, marked void with who, when and why.
            from core import dose_corrections
            dose_corrections.require_corrector(user, recorded_by=canonical.get("completed_by_user_id"),
                                               recorded_at=canonical.get("server_received_at"))
            reason = dose_corrections.require_reason(reason)
        void_scope = {"id": canonical["id"], "tenant_id": tenant_id, "barn_id": barn_id, "voided": {"$ne": True}}
        void_update = {"$set": {
            "voided": True,
            "voided_by_user_id": user["id"],
            "voided_reason": reason or "voided",
            **({"voided_at": iso(now_utc())} if dose else {}),
            **({"client_void_id": void_id} if void_id else {}),   # G-102: what a resend of this void finds
        }, "$unset": {care_task_outcomes.CLAIM_FIELD: ""}}  # a void releases the task's closing claim
        if dose and dose_corrections.records_on():
            # FF-43-R004 dose C: with audit_context and correction_record_dose on, the void and its correction record
            # are written in one transaction, all or none.
            voided = await self._void_dose_with_record(
                void_scope, void_update, dose_corrections.void_record_plan(user, canonical, reason))
        else:
            voided = await self.db.task_completions.update_one(void_scope, void_update)
        if dose and not voided.matched_count:   # someone voided it between this read and this write
            raise HTTPException(409, {"code": "care_dose_record_changed",
                                      "message": "This dose record just changed. Reload it and try again."})
        if not voided.matched_count:
            # G-102: another void withdrew it between this read and this write. This one withdraws nothing,
            # unless it is that void resent.
            resent = void_id and await self._resent_void(task_id, void_id, reason, user, tenant_id, barn_id)
            if resent:
                return resent
            raise HTTPException(404, "No active completion to void")
        await self._settle_after_void(task_id, canonical["id"], reason, user, tenant_id, barn_id)
        return {"ok": True, "voided_completion_id": canonical["id"]}

    async def _void_dose_with_record(self, scope: dict, update: dict, record: dict):
        """FF-43-R004 dose C: a dose's void and its correction record, in one transaction. Answers as update_one does,
        so the caller reads ``matched_count`` as before: a void another one beat writes neither (matched 0, the 409 the
        caller gives). A store error is answered 503 with the dose correction's words: "wasn't saved", or "may have
        been saved" when the commit's answer was lost."""
        from pymongo.errors import PyMongoError
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern

        from core import corrections as records
        from core import dose_corrections
        result = {}

        class _Beaten(Exception):
            """Another void landed first: nothing is written, and the transaction ends."""

        async def execute(session):
            voided = await self.db.task_completions.update_one(scope, update, session=session)
            if not voided.matched_count:
                raise _Beaten()
            await records.write(self.db, record, session=session)
            result["voided"] = voided

        try:
            async with await self.db.client.start_session() as session:
                await session.with_transaction(execute, read_concern=ReadConcern("snapshot"),
                                               write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
        except _Beaten:
            return type("NotVoided", (), {"matched_count": 0})()
        except PyMongoError as error:
            raise dose_corrections.unsaved_answer(error) from None
        return result["voided"]

    async def _settle_after_void(self, task_id: str, withdrawn_id: str, reason: str, user: dict, tenant_id: str,
                                 barn_id: str, *, resend: bool = False) -> None:
        """After a void, the task's status from what still stands, then the void's event, written once (G-102).

        A task that still carries its plan's deletion stamp (G-092), and that this would give a live status, is
        cancelled under that stamp instead, as the deletion cancels one a void reopened before it, and the missed-care
        sweep owes it only if its window had closed by the stamp's moment (G-129). A hay feeding's (FF-08-R003) is
        finished by core/care_hay_fed.settle: its status and its day's other feedings, then the event."""
        from core import care_hay_fed, care_task_outcomes
        from core.care_hay_change import as_read, settled
        from core.care_lifecycle import PLAN_DELETED_FIELD
        live = {"task_id": task_id, "voided": {"$ne": True}, "tenant_id": tenant_id, "barn_id": barn_id}
        task = await self.db.tasks.find_one(
            {"id": task_id, "tenant_id": tenant_id, "barn_id": barn_id}, {"_id": 0})
        if not task:
            return
        # revert task status to overdue/due based on time. A resend never reopens a task closed again since, nor one
        # its plan's deletion cancelled since (G-092): the first attempt left it as it was before the void, reopened it,
        # or cancelled it, under its plan's deletion stamp (G-129) or as a hay feeding off the plan
        # (care_hay_change.settled).
        if not (resend and await self.db.task_completions.find_one(
                {**live, **care_task_outcomes.canonical_filter()}, {"_id": 0, "id": 1})):
            new_status = self._derive_status({**task, "status": "scheduled"})
            if await self.db.task_completions.find_one(
                    {**live, care_task_outcomes.PROGRESS_FIELD: True}, {"_id": 0, "id": 1}):
                new_status = care_task_outcomes.OPEN_STATUS  # another partial still stands
            new_status = settled(task, new_status)   # a hay feeding taken off the plan is off it again
            scope = {"id": task_id, "tenant_id": tenant_id, "barn_id": barn_id, **as_read(task)}
            # Both writes miss when a revival of the plan clears the stamp between them; on a resend once the task is
            # cancelled with no stamp, which nothing here changes; and when a hay feeding is no longer on or off the
            # plan as it was read (care_hay_fed.settle below goes by what is stored). When both miss, they run once
            # more, in order: in the first case the task then reopens, or is cancelled if a deletion has stamped it
            # since, so it is not left closed with its record withdrawn. Two such changes inside one void are not
            # covered (G-132).
            for _round in range(2):
                moved = await self.db.tasks.update_one(
                    {**scope, PLAN_DELETED_FIELD: {"$exists": False},
                     **({"status": {"$ne": "cancelled"}} if resend else {})},
                    {"$set": {"status": new_status, "updated_at": iso(now_utc())}},
                )
                if moved.matched_count:
                    task["status"] = new_status
                    break
                if (await self.db.tasks.update_one(   # its plan was deleted before this write, or while it ran
                        {**scope, PLAN_DELETED_FIELD: {"$exists": True}},
                        {"$set": {"status": "cancelled", "updated_at": iso(now_utc())}})).matched_count:
                    task["status"] = "cancelled"
                    break
        if care_hay_fed.change.follows(task):
            await care_hay_fed.settle(self, task, actor_id=user["id"])
            return
        await self._emit_once(
            tenant_id=tenant_id,
            event_type="task.voided",
            task=task,
            actor_user_id=user["id"],
            event_id=void_event_id(withdrawn_id),
            extra={"reason": reason, "voided_completion_id": withdrawn_id},
        )

    async def _resent_void(self, task_id: str, void_id: str, reason: str, user: dict, tenant_id: str,
                           barn_id: str) -> Optional[dict]:
        """The void this person sent on this task with this id, finished if its first attempt stopped short.

        None when there is none. The first attempt withdraws the record, then sets the task's status, then writes
        the void's event, with no transaction: a resend that finds no event finishes them (G-102)."""
        first = await self.db.task_completions.find_one(
            {"task_id": task_id, "tenant_id": tenant_id, "barn_id": barn_id, "voided": True,
             "client_void_id": void_id, "voided_by_user_id": user["id"]}, {"_id": 0, "id": 1, "voided_reason": 1})
        if not first:
            return None
        if not await self.db.task_events.find_one({"_id": void_event_id(first["id"])}, {"_id": 1}):
            await self._settle_after_void(task_id, first["id"], first.get("voided_reason") or reason, user,
                                          tenant_id, barn_id, resend=True)
        return {"ok": True, "voided_completion_id": first["id"], "deduped": True}


# ---------------------------------------------------------------------------
# Router factory — wires the engine into FastAPI
# ---------------------------------------------------------------------------

def build_router(db, get_current_user, analytics_track=None, require_active_facility=None) -> APIRouter:
    engine = TaskEngine(db, analytics_track)
    router = APIRouter()
    enforce_active_facility = require_active_facility or get_current_user

    async def _classify_task_schedule_conflict(
        *,
        barn_id: str,
        window_start: str,
        window_end: str,
        allow_override: bool,
        exclude_task_id: Optional[str] = None,
        assignee_user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        query: Dict[str, Any] = {
            "tenant_id": DEFAULT_TENANT_ID,
            "barn_id": barn_id,
            "status": {"$nin": list(TERMINAL_TASK_STATUSES)},
            "$or": [
                {"window_start": {"$lt": window_end}, "window_end": {"$gt": window_start}},
                {"window_start": {"$exists": False}, "scheduled_at": {"$gte": window_start, "$lt": window_end}},
                {"window_end": {"$exists": False}, "scheduled_at": {"$gte": window_start, "$lt": window_end}},
            ],
        }
        if exclude_task_id:
            query["id"] = {"$ne": exclude_task_id}
        if assignee_user_id:
            # A "schedule conflict" means the same person is double-booked, not
            # that two unrelated tasks merely fall in the same barn-wide time
            # window. Scoping to the shared assignee keeps unrelated staff's
            # overlapping tasks from spuriously requiring review. Tasks with no
            # assignee_user_id (role-only assignment) keep the prior barn-wide
            # check since there's no specific person to scope the conflict to.
            query["assignee_user_id"] = assignee_user_id
        overlaps = [
            _task_conflict_row(row)
            for row in await db.tasks.find(query, {"_id": 0}).sort("scheduled_at", 1).to_list(25)
        ]
        return classify_schedule_conflict(
            overlaps=overlaps,
            allow_override=allow_override,
            reason="task_schedule_overlap",
        )

    # -- templates ------------------------------------------------------
    @router.get("/task-templates")
    async def list_templates(user=Depends(get_current_user),
                             account_id: Optional[str] = None,
                             category: Optional[str] = None,
                             active: Optional[bool] = None):
        barn_scope.require_barn_staff(user)  # audit batch 3: the task board is the staff's
        barn_id = await resolve_read_facility_barn_id(db, user, account_id=account_id)
        q: Dict[str, Any] = {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id}
        if category:
            q["category"] = category
        if active is not None:
            q["active"] = active
        items = await db.task_templates.find(q, {"_id": 0}).sort("created_at", -1).to_list(500)
        return {"items": items}

    @router.post("/task-templates")
    async def create_template(body: TaskTemplateIn, user=Depends(get_current_user),
                              _active=Depends(enforce_active_facility)):
        barn_scope.require_barn_lead(user)  # audit batch 3: management or a trainer
        doc = body.model_dump()
        from core import care_rehab_limits  # FF-10-R007: rehab limits come from whoever manages stall rest
        doc["payload_defaults"] = care_rehab_limits.check_authored_limits(user, doc.get("category"),
                                                                          doc.get("payload_defaults"))
        from core import care_plan_authority  # FF-09-R004 PR 2: a turnout plan is decided under QR-094
        doc["payload_defaults"] = await care_plan_authority.check_turnout_task_plan(
            db, user, barn_id=resolve_barn_id(user), horse_ids=doc.get("linked_horse_ids") or [],
            category=doc.get("category"), payload=doc.get("payload_defaults"))
        doc.update({
            "id": new_id(),
            "tenant_id": DEFAULT_TENANT_ID,
            "barn_id": resolve_barn_id(user),
            "created_by": user["id"],
            "created_at": iso(now_utc()),
            "updated_at": iso(now_utc()),
        })
        if not doc.get("dtstart"):
            doc["dtstart"] = iso(now_utc())
        await db.task_templates.insert_one(doc)
        created = await db.task_templates.find_one({"id": doc["id"]}, {"_id": 0})
        # Immediately materialize so the Today view reflects it.
        created_count = await engine.materialize_template(created)
        return {"template": created, "materialized": created_count}

    def _ended_double(duplicate_of: Any) -> HTTPException:
        from core.horse_merge_same_work import ended_double_refusal
        return ended_double_refusal(duplicate_of)

    @router.patch("/task-templates/{tpl_id}")
    async def update_template(tpl_id: str, body: TaskTemplateIn, user=Depends(get_current_user),
                              _active=Depends(enforce_active_facility)):
        barn_scope.require_barn_lead(user)  # audit batch 3: management or a trainer
        barn_id = resolve_barn_id(user)
        scope = {"id": tpl_id, "tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id}
        existing = await db.task_templates.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Template not found")
        if "care_instruction_binding_id" in existing:
            raise HTTPException(409, "Care instruction templates require a participating revision writer")
        if existing.get("duplicate_of") and existing.get("active") is False and body.active:
            # 21k: a horse merge paused this as an exact double of the kept horse's own schedule. An edit (whose
            # active defaults to True) would restart the double, so it is refused; an edit keeping it paused is fine
            # (the lead's review of #1531, 17 Nov 2026).
            raise _ended_double(existing["duplicate_of"])
        updates = body.model_dump()
        from core import care_rehab_limits  # FF-10-R007: rehab limits come from whoever manages stall rest
        updates["payload_defaults"] = care_rehab_limits.check_authored_limits(
            user, updates.get("category"), updates.get("payload_defaults"), existing.get("payload_defaults"))
        from core import care_plan_authority  # FF-09-R004 PR 2: a turnout plan is decided under QR-094
        updates["payload_defaults"] = await care_plan_authority.check_turnout_task_plan(
            db, user, barn_id=barn_id,
            horse_ids=[*(existing.get("linked_horse_ids") or []), *(updates.get("linked_horse_ids") or [])],
            category=updates.get("category"), payload=updates.get("payload_defaults"),
            previous_category=existing.get("category"), previous=existing.get("payload_defaults"),
            horses=updates.get("linked_horse_ids") or [], previous_horses=existing.get("linked_horse_ids") or [])
        updates["updated_at"] = iso(now_utc())
        from core import care_recurrence
        op: Dict[str, Any] = {"$set": updates}
        if care_recurrence.enabled():
            # FF-21-R002: each edit is a new revision, and an edit that names no
            # start keeps the stored one, as the preview shows.
            op["$inc"] = {"revision": 1}
            if not updates.get("dtstart"):
                updates["dtstart"] = existing.get("dtstart")
        # The write holds the condition too, so a merge pausing this as a double after the read above still stands.
        not_an_ended_double = {"$or": [{"duplicate_of": {"$exists": False}}, {"active": {"$ne": False}}]} if body.active else {}
        written = await db.task_templates.update_one({**scope, **not_an_ended_double}, op)
        if written.matched_count == 0:
            now_row = await db.task_templates.find_one(scope, {"_id": 0, "duplicate_of": 1})
            if not now_row:
                raise HTTPException(404, "Template not found")
            raise _ended_double(now_row.get("duplicate_of"))
        if body.active:
            # G-129: this edit leaves the plan running, so every instance not cancelled loses its delete stamp, even when
            # the plan read as running above and a deletion landed between that read and the write.
            from core.care_lifecycle import clear_plan_deleted_stamp
            await clear_plan_deleted_stamp(db, tenant_id=DEFAULT_TENANT_ID, barn_id=barn_id, template_id=tpl_id)
        # Re-materialize future, untouched occurrences.
        # Delete future scheduled (not yet started) tasks; preserve any that
        # are in_progress/completed/skipped/cancelled or have a completion.
        future_cutoff = iso(now_utc())
        replaced = {
            "tenant_id": DEFAULT_TENANT_ID,
            "barn_id": barn_id,
            "template_id": tpl_id,
            "status": "scheduled",
            "scheduled_at": {"$gt": future_cutoff},
            # ...and an occurrence moved on its own keeps its date (switch on or off).
            **care_recurrence.replaceable_filter(),
        }
        # FF-21-R003: a reassigned occurrence is re-made with the edit and keeps its person.
        from core import care_task_reassignment
        refreshed = await db.task_templates.find_one(scope, {"_id": 0})
        new_count = await care_task_reassignment.replace_occurrences(
            db, engine, old_template=existing, template=refreshed, replaced=replaced,
            tz=await barn_zone(db, barn_id), user=user)
        return {"template": refreshed, "rematerialized": new_count}

    @router.delete("/task-templates/{tpl_id}")
    async def delete_template(tpl_id: str, user=Depends(get_current_user),
                              _active=Depends(enforce_active_facility)):
        barn_scope.require_barn_lead(user)  # audit batch 3: management or a trainer
        barn_id = resolve_barn_id(user)
        existing = await db.task_templates.find_one(
            {"id": tpl_id, "tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id},
            {"_id": 0, "care_instruction_binding_id": 1})
        if existing is not None and "care_instruction_binding_id" in existing:
            raise HTTPException(409, "Care instruction templates require a participating retirement writer")
        # soft-delete: set active=False
        r = await db.task_templates.update_one(
            {"id": tpl_id, "tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id},
            {"$set": {"active": False, "updated_at": iso(now_utc())}},
        )
        if r.matched_count == 0:
            raise HTTPException(404, "Template not found")
        # G-092: deleting a plan cancels every instance whose status is live (LIVE_TASK_STATUSES), however it got
        # there, and stamps each with the moment (PLAN_DELETED_FIELD). Records already made are left as they are, and
        # nothing is recorded here. One outside turnout whose window had closed by then is still owed: the missed-care
        # sweep checks it at the same window end plus grace as a live one, and records it as missed only if no closing
        # record has landed (core.care_lifecycle._owed). A turnout one is never checked, since turnout refuses a
        # record on a cancelled task.
        # G-129: first, every instance not cancelled and not yet stamped takes the stamp, with its status unchanged. A
        # closed one stays closed, so a void of its record later ends it as this ends a live one
        # (TaskEngine._settle_after_void), unless the plan is brought back first. Not yet a turnout one, whose void
        # reopens it (core.turnout_recording.void); and a correction of a record to partial, where
        # core.care_task_outcomes.correct allows one, can reopen the task too (_settle_status there): G-130. One a
        # record closes between these two writes is stamped already. A repeated delete moves no closed one's stamp; the
        # cancel below stamps each live one with its own moment. Only the stamp is written: a closed task's updated_at
        # reads as the day it was recorded (core.care_instruction_reviews._worked). One already cancelled is not stamped
        # here, so the sweep's rule for a cancelled task matches it only if an earlier deletion of this plan stamped it
        # (core.care_lifecycle._owed).
        from core.care_lifecycle import LIVE_TASK_STATUSES, PLAN_DELETED_FIELD
        stamp = iso(now_utc())
        await db.tasks.update_many(
            {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "template_id": tpl_id,
             "status": {"$ne": "cancelled"}, PLAN_DELETED_FIELD: {"$exists": False}},
            {"$set": {PLAN_DELETED_FIELD: stamp}},
        )
        await db.tasks.update_many(
            {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "template_id": tpl_id,
             "status": {"$in": LIVE_TASK_STATUSES}},
            {"$set": {"status": "cancelled", PLAN_DELETED_FIELD: stamp, "updated_at": stamp}},
        )
        return {"ok": True}

    # -- tasks ----------------------------------------------------------
    @router.get("/tasks")
    async def list_tasks(user=Depends(get_current_user),
                         account_id: Optional[str] = None,
                         start: Optional[str] = None,
                         end: Optional[str] = None,
                         horse_id: Optional[str] = None,
                         task_id: Optional[str] = None,
                         category: Optional[str] = None,
                         assignee_user_id: Optional[str] = None,
                         status_: Optional[str] = Query(None, alias="status"),
                         priority: Optional[str] = None,
                         categories: Optional[str] = None,
                         open_only: bool = False,
                         order: Optional[str] = None,
                         limit: int = 200):
        barn_scope.require_barn_staff(user)  # audit batch 3: the task board is the staff's
        barn_id = await resolve_read_facility_barn_id(db, user, account_id=account_id)
        q: Dict[str, Any] = {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id}
        if task_id:
            q["id"] = task_id
        if start or end:
            q["scheduled_at"] = {}
            if start:
                q["scheduled_at"]["$gte"] = start
            if end:
                q["scheduled_at"]["$lte"] = end
        if horse_id:
            q["linked_horse_ids"] = horse_id
        if category:
            q["category"] = category
        elif categories:
            # FF-01-R003: several categories, matched in the query, so the limit below counts only them.
            wanted = [c.strip() for c in categories.split(",") if c.strip()][:10]
            if wanted:
                q["category"] = {"$in": wanted}
        if open_only:
            # FF-01-R003: open work only (a stored end state never comes back), in the query, before the limit.
            q["status"] = {"$nin": ["completed", "skipped", "cancelled"]}
        if assignee_user_id:
            q["assignee_user_id"] = assignee_user_id
        if priority:
            q["priority"] = priority
        if not (open_only or task_id or status_ == "cancelled"):
            # G-091: a cancelled task is no work, and the feed, medication and rehab pages offer what this lists. A
            # cancelled move stays, its status unchanged: the turnout page shows it on purpose. Asked for by its status
            # or its id, any cancelled task is found. Under $and, so no other clause of the query can replace it.
            from core.recovery_turnout import CATEGORIES as TURNOUT_CATEGORIES   # the turnout writer's categories
            q.setdefault("$and", []).append(
                {"$or": [{"status": {"$ne": "cancelled"}}, {"category": {"$in": sorted(TURNOUT_CATEGORIES)}}]})
        from core.horse_scope import fence_clause   # FD-27: nothing for a horse whose owner removed the reader
        fence = await fence_clause(db, user, "linked_horse_ids", barn_id)
        if fence:
            q = {"$and": [q, fence]}
        now = now_utc()
        urgent = order == "urgency" and open_only
        if urgent:
            # The database keeps milliseconds, so the rank and the derived status share a `now` floored to them.
            now = now.replace(microsecond=now.microsecond // 1000 * 1000)
            size = max(1, min(limit, 1000))
            # FF-01-R003 (R003-2a): open work in urgency order *before* the limit, ranked as _derive_status decides,
            # with the same `now`: a stored in_progress row is in hand (1); past window_end it is overdue (0); at or
            # after window_start it is due (1); otherwise upcoming (2). Window times are compared as dates, so their
            # string formats can't skew the order; an unreadable one counts as missing. Ties: scheduled_at, then id.
            def window(field):
                return {"$dateFromString": {"dateString": f"${field}", "onError": None, "onNull": None}}
            page = [
                {"$addFields": {"_urgency_we": window("window_end"), "_urgency_ws": window("window_start")}},
                {"$addFields": {"_urgency": {"$switch": {"branches": [
                    {"case": {"$eq": ["$status", "in_progress"]}, "then": 1},
                    {"case": {"$and": [{"$ne": ["$_urgency_we", None]}, {"$gt": [now, "$_urgency_we"]}]}, "then": 0},
                    {"case": {"$and": [{"$ne": ["$_urgency_ws", None]}, {"$gte": [now, "$_urgency_ws"]}]}, "then": 1},
                ], "default": 2}}}},
                {"$sort": {"_urgency": 1, "scheduled_at": 1, "id": 1}},
                {"$limit": size},
                {"$project": {"_id": 0, "_urgency": 0, "_urgency_we": 0, "_urgency_ws": 0}},
            ]
            # The lead: the count comes from the same query as the list, fence included. One read: the page and the
            # count are branches over the very same matched rows, so a visit closing mid-read can't make them disagree.
            # A result document is capped at 16 MiB (notes have no length cap), so the page leaves the pipeline as one
            # document per task, each carrying the count; an empty page leaves one document with no task. The $facet
            # itself is still held in memory under mongod's own ceiling (about 100 MiB by default), so a page of up to
            # 1000 rows averaging over 100 KiB each would still fail.
            rows = await db.tasks.aggregate([
                {"$match": q},
                {"$facet": {"page": page, "count": [{"$count": "n"}]}},
                {"$project": {"page": 1, "n": {"$ifNull": [{"$arrayElemAt": ["$count.n", 0]}, 0]}}},
                {"$unwind": {"path": "$page", "preserveNullAndEmptyArrays": True}},
            ]).to_list(size)
            items = [row["page"] for row in rows if "page" in row]
            # `status` filters after the limit, so with it a count of the query would not be a count of the list.
            matching = None if status_ else (rows[0]["n"] if rows else 0)
        else:
            items = await db.tasks.find(q, {"_id": 0}).sort("scheduled_at", 1).to_list(min(limit, 1000))
        # lazy status derivation
        for t in items:
            t["status"] = engine._derive_status(t, now)
        if status_:
            items = [t for t in items if t["status"] == status_]
        from core import recovery_turnout
        items = await recovery_turnout.decorate(db, {**user, "barn_id": barn_id}, items)
        from core import care_rehab_limits  # FF-10-R007: the limits in force, read now
        items = await care_rehab_limits.decorate(db, user, barn_id, items)
        from core import care_dose_outcomes  # C58: the word a recorded dose was given (switch on only)
        items = await care_dose_outcomes.decorate_tasks(db, items)
        if urgent and matching is not None:
            # `matching` counts every row of the query before the limit and before decoration (which can drop a turnout
            # row whose horse has gone; never a vet, farrier or rehab visit); `total` stays the rows returned.
            return {"items": items, "total": len(items), "matching": matching, "more": matching > len(items)}
        return {"items": items, "total": len(items)}

    @router.get("/tasks/{task_id}/completion-receipts/{completion_id}")
    async def turnout_receipt(task_id: str, completion_id: str, user=Depends(get_current_user)):
        barn_scope.require_barn_staff(user)
        from core import recovery_turnout
        current = await recovery_turnout.current_task(db, user, task_id)
        completion = await db.task_completions.find_one({"task_id": task_id, "tenant_id": DEFAULT_TENANT_ID,
            "barn_id": resolve_barn_id(user), "client_completion_id": completion_id, "completed_by_user_id": user["id"]}, {"_id": 0})
        if not completion:
            raise HTTPException(404, "This recorded outcome is not available yet. Keep the original saved action for review.")
        return {"state": await recovery_turnout.receipt_state(db, current, completion, await recovery_turnout.active_receipts(db, current)), "completion": completion}

    @router.get("/tasks/{task_id}/void-receipts/{operation_id}")
    async def turnout_void_receipt(task_id: str, operation_id: str, user=Depends(get_current_user)):
        barn_scope.require_barn_staff(user)
        from core.turnout_recording import read_void_receipt
        return await read_void_receipt(db, task_id, operation_id, user)

    @router.get("/tasks/conflicts")
    async def list_schedule_conflicts(user=Depends(get_current_user), account_id: Optional[str] = None):
        barn_scope.require_barn_staff(user)  # audit batch 3: the task board is the staff's
        """G1 WS-E (ES-FEAT-TASKS-013): live tasks scheduled over a conflict, with the override reason."""
        barn_id = await resolve_read_facility_barn_id(db, user, account_id=account_id)
        rows = await db.tasks.find(
            {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id, "schedule_conflict_state": {"$in": ["override_accepted", "review_required"]},
             "status": {"$nin": list(TERMINAL_TASK_STATUSES)}},
            {"_id": 0},
        ).sort("scheduled_at", 1).to_list(200)
        now = now_utc()
        for t in rows:
            t["status"] = engine._derive_status(t, now)
        return {"items": rows}

    @router.get("/care/dose-outcomes")
    async def dose_outcomes(user=Depends(get_current_user)):
        """FF-10-R003 / C58: the dose words and what each asks for, where CARE_DOSE_OUTCOMES_ENABLED is on (404 off)."""
        barn_scope.require_barn_staff(user)
        from core import care_dose_outcomes
        if not care_dose_outcomes.enabled():
            raise HTTPException(404, "Not found")
        return care_dose_outcomes.rules()

    @router.get("/tasks/today")
    async def today_view(user=Depends(get_current_user),
                         account_id: Optional[str] = None,
                         date: Optional[str] = None):
        barn_scope.require_barn_staff(user)  # audit batch 3: the task board is the staff's
        """Returns urgency-grouped Today view. The day is the barn's local
        day (G1 WS-E, ES-FEAT-TASKS-014), not the UTC day."""
        anchor = parse_iso(date) if date else now_utc()
        barn_id = await resolve_read_facility_barn_id(db, user, account_id=account_id)
        tz = await barn_zone(db, barn_id)
        start, end = local_day_bounds(anchor, tz)
        from core.horse_scope import fence_clause   # FD-27: nothing for a horse whose owner removed the reader
        fence = await fence_clause(db, user, "linked_horse_ids", barn_id)
        items = await db.tasks.find(
            {
                "tenant_id": DEFAULT_TENANT_ID,
                "barn_id": barn_id,
                "scheduled_at": {"$gte": iso(start), "$lt": iso(end)},
                # G-090: a cancelled task is no work, as the earlier days' read below says too. The grouping has no
                # branch for it, so it would read as upcoming with Complete offered.
                "status": {"$ne": "cancelled"},
                **fence,
            },
            {"_id": 0},
        ).sort("scheduled_at", 1).to_list(1000)
        now = now_utc()
        # also pull any overdue from prior days that aren't terminal
        overdue_prior = await db.tasks.find(
            {
                "tenant_id": DEFAULT_TENANT_ID,
                "barn_id": barn_id,
                "scheduled_at": {"$lt": iso(start)},
                "status": {"$nin": ["completed", "skipped", "cancelled"]},
                **fence,
            },
            {"_id": 0},
        ).sort("scheduled_at", 1).to_list(500)
        for t in items + overdue_prior:
            t["status"] = engine._derive_status(t, now)
        from core import care_rehab_limits  # FF-10-R007: the limits in force, read now
        await care_rehab_limits.decorate(db, user, barn_id, items + overdue_prior)

        groups = {
            "overdue_critical": [],
            "due_now": [],
            "upcoming_next_4h": [],
            "later_today": [],
            "completed_today": [],
            "informational": [],
        }
        soon_cutoff = now + timedelta(hours=4)
        for t in overdue_prior + items:
            st = t["status"]
            prio = t.get("priority", "standard")
            sched = parse_iso(t["scheduled_at"])
            if prio == "informational":
                groups["informational"].append(t)
            elif st in ("completed", "skipped"):
                groups["completed_today"].append(t)
            elif st == "in_progress":
                # Partly done (FF-21-R004): still work in hand, never "upcoming".
                groups["due_now"].append(t)
            elif st == "overdue" and prio == "critical":
                groups["overdue_critical"].append(t)
            elif st == "overdue":
                # treat non-critical overdue as due_now visually but still surface
                groups["due_now"].append(t)
            elif st == "due":
                groups["due_now"].append(t)
            elif sched <= soon_cutoff:
                groups["upcoming_next_4h"].append(t)
            else:
                groups["later_today"].append(t)
        from core import care_task_reassignment, manager_pulse
        return {"anchor_date": iso(start), "timezone": str(tz.key), "local_date": start.astimezone(tz).date().isoformat(),
                "groups": groups, "counts": {k: len(v) for k, v in groups.items()},
                # FF-21-R003: the board offers Reassign only while the move is governed (a reason, a staff check, a
                # compare-and-set and a reassignment record); off, POST /tasks/{id}/reassign moves a task with none of
                # them (only the task's event log notes the move).
                "care_reassignment_enabled": care_task_reassignment.enabled(),
                # FF-29-R005 (the lead, #1701 comment 7667143793): Today mounts the manager pulse only while this says
                # it is on, so with COMMS_FEATURES=manager_pulse off no pulse read is sent and nothing is drawn.
                "manager_pulse_enabled": manager_pulse.enabled()}

    @router.post("/tasks")
    async def create_task(body: AdHocTaskIn, user=Depends(get_current_user),
                          _active=Depends(enforce_active_facility)):
        barn_scope.require_barn_staff(user)  # audit batch 3: the task board is the staff's
        barn_id = resolve_barn_id(user)
        sched = parse_iso(body.scheduled_at)
        window_start = sched - timedelta(minutes=body.window_minutes_before)
        window_end = sched + timedelta(minutes=body.window_minutes_after)
        conflict = await _classify_task_schedule_conflict(
            barn_id=barn_id,
            window_start=iso(window_start),
            window_end=iso(window_end),
            allow_override=body.allow_schedule_conflict,
            assignee_user_id=body.assignee_user_id,
        )
        if conflict["requires_review"]:
            raise HTTPException(409, {"code": "schedule_conflict_review_required", **conflict})
        if conflict["state"] == "override_accepted" and not (body.conflict_override_reason or "").strip():
            raise HTTPException(422, "Scheduling over a conflict needs its reason")
        from core import care_rehab_limits  # FF-10-R007: rehab limits come from whoever manages stall rest
        payload = care_rehab_limits.check_authored_limits(user, body.category, body.payload)
        from core import care_plan_authority  # FF-09-R004 PR 2: a turnout plan is decided under QR-094
        payload = await care_plan_authority.check_turnout_task_plan(
            db, user, barn_id=barn_id, horse_ids=body.linked_horse_ids, category=body.category, payload=payload)
        doc = {
            "id": new_id(),
            "tenant_id": DEFAULT_TENANT_ID,
            "barn_id": barn_id,
            "template_id": None,
            "category": body.category,
            "title": body.title,
            "linked_horse_ids": body.linked_horse_ids,
            "linked_location_id": body.linked_location_id,
            "assignee_user_id": body.assignee_user_id,
            "assignee_role": body.assignee_role,
            "scheduled_at": iso(sched),
            "window_start": iso(window_start),
            "window_end": iso(window_end),
            # Persisted (not just used to compute window_start/end above) so a
            # later scheduled_at-only patch recomputes the window from the
            # task's own configured margins instead of silently falling back
            # to the 30/120 defaults via existing.get(..., default).
            "window_minutes_before": body.window_minutes_before,
            "window_minutes_after": body.window_minutes_after,
            "priority": body.priority,
            "status": "scheduled",
            "payload": payload,
            "notes": body.notes,
            "client_completion_id": None,
            "created_at": iso(now_utc()),
            "updated_at": iso(now_utc()),
        }
        if conflict["state"] != "clear":
            doc["schedule_conflict_state"] = conflict["state"]
            doc["schedule_conflict_details"] = conflict
            doc["schedule_conflict_override_reason"] = (body.conflict_override_reason or "").strip()[:1000]
            doc["schedule_conflict_override_by_user_id"] = user["id"]
            doc["schedule_conflict_override_by_name"] = user.get("full_name")
        await db.tasks.insert_one(doc)
        await engine.emit_event(
            tenant_id=DEFAULT_TENANT_ID,
            event_type="task.created",
            task=doc,
            actor_user_id=user["id"],
        )
        out = await db.tasks.find_one({"id": doc["id"]}, {"_id": 0})
        return {"task": out}

    @router.patch("/tasks/{task_id}")
    async def patch_task(task_id: str, body: TaskPatch, user=Depends(get_current_user),
                         _active=Depends(enforce_active_facility)):
        barn_scope.require_barn_staff(user)  # audit batch 3: the task board is the staff's
        scope = {"id": task_id, "tenant_id": DEFAULT_TENANT_ID, "barn_id": resolve_barn_id(user)}
        existing = await db.tasks.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Task not found")
        if existing.get("status") in ("completed", "cancelled"):
            raise HTTPException(400, "Cannot edit a completed or cancelled task; void first")
        updates: Dict[str, Any] = {"updated_at": iso(now_utc())}
        unset: Dict[str, Any] = {}
        data = body.model_dump(exclude_unset=True)
        from core import care_task_reassignment
        if care_task_reassignment.enabled():  # FF-21-R003: a move needs its reason, through /reassign
            await care_task_reassignment.refuse_patch_reassignment(existing, data)
        if "scheduled_at" in data and data["scheduled_at"]:
            sched = parse_iso(data["scheduled_at"])
            window_start = sched - timedelta(minutes=int(existing.get("window_minutes_before", 30) or 30))
            window_end = sched + timedelta(minutes=int(existing.get("window_minutes_after", 120) or 120))
            conflict = await _classify_task_schedule_conflict(
                barn_id=scope["barn_id"],
                window_start=iso(window_start),
                window_end=iso(window_end),
                allow_override=body.allow_schedule_conflict,
                exclude_task_id=task_id,
                assignee_user_id=data.get("assignee_user_id", existing.get("assignee_user_id")),
            )
            if conflict["requires_review"]:
                raise HTTPException(409, {"code": "schedule_conflict_review_required", **conflict})
            updates["scheduled_at"] = iso(sched)
            updates["window_start"] = iso(window_start)
            updates["window_end"] = iso(window_end)
            from core import care_recurrence
            if (care_recurrence.enabled() and existing.get("template_id")
                    and "care_instruction_binding_id" not in existing
                    and updates["scheduled_at"] != existing.get("scheduled_at")):
                # FF-21-R002: one occurrence moved; the rest of the series is untouched.
                barn_scope.require_barn_lead(user, "Barn management or a trainer moves one occurrence of a recurring task")
                original = existing.get(care_recurrence.KEY_FIELD) or existing.get("scheduled_at")
                updates[care_recurrence.KEY_FIELD] = original
                if updates["scheduled_at"] == original:
                    updates[care_recurrence.EXCEPTION_FIELD] = False  # back where the series put it
                else:
                    updates[care_recurrence.EXCEPTION_FIELD] = True
            if conflict["state"] != "clear":
                updates["schedule_conflict_state"] = conflict["state"]
                updates["schedule_conflict_details"] = conflict
            else:
                unset["schedule_conflict_state"] = ""
                unset["schedule_conflict_details"] = ""
        for f in ("title", "assignee_user_id", "assignee_role", "priority", "notes", "payload"):
            if f in data and data[f] is not None:
                updates[f] = data[f]
        if "payload" in updates:
            from core import care_rehab_limits  # FF-10-R007: rehab limits come from whoever manages stall rest
            updates["payload"] = care_rehab_limits.check_authored_limits(
                user, existing.get("category"), updates["payload"], existing.get("payload"))
            from core import care_plan_authority  # FF-09-R004 PR 2: a turnout plan is decided under QR-094
            updates["payload"] = await care_plan_authority.check_turnout_task_plan(
                db, user, barn_id=scope["barn_id"], horse_ids=existing.get("linked_horse_ids") or [],
                category=existing.get("category"), payload=updates["payload"],
                previous_category=existing.get("category"), previous=existing.get("payload"))
        op: Dict[str, Any] = {"$set": updates}
        if unset:
            op["$unset"] = unset
        await db.tasks.update_one(scope, op)
        updated = await db.tasks.find_one(scope, {"_id": 0})
        return {"task": updated}

    async def _voice_feed_review(request, task_id, client_completion_id, binding, user):
        # Siri carries no review screen, so the server holds the feed rule.
        from core import voice_features
        if voice_features.origin_of(request.headers):
            await voice_features.require_feed_review(engine.db, task_id=task_id, user=user,
                tenant_id=DEFAULT_TENANT_ID, client_completion_id=client_completion_id, binding=binding)

    @router.post("/tasks/{task_id}/complete")
    async def complete(task_id: str, body: CompleteBody, request: Request, user=Depends(get_current_user),
                       _active=Depends(enforce_active_facility)):
        barn_scope.require_barn_staff(user)  # audit batch 3: the task board is the staff's
        from core import care_task_outcomes
        if care_task_outcomes.enabled():  # FF-09-R003: never default to done
            care_task_outcomes.require_explicit_outcome(body.model_fields_set)
        await _voice_feed_review(request, task_id, body.client_completion_id, body.voice_review_binding, user)
        return await engine.complete_task(task_id, body, user)

    @router.post("/tasks/bulk-complete")
    async def bulk_complete(body: BulkCompleteBody, request: Request, user=Depends(get_current_user),
                            _active=Depends(enforce_active_facility)):
        barn_scope.require_barn_staff(user)  # audit batch 3: the task board is the staff's
        from core import care_task_outcomes
        explicit = care_task_outcomes.enabled()  # FF-21-R005: each row states its own outcome
        results = []
        for item in body.items:
            try:
                if explicit:
                    care_task_outcomes.require_explicit_outcome(item.model_fields_set)
                await _voice_feed_review(request, item.task_id, item.client_completion_id,
                                         item.voice_review_binding, user)
                comp = CompleteBody(
                    client_completion_id=item.client_completion_id,
                    completed_at=item.completed_at,
                    outcome=item.outcome,
                    payload_actual=item.payload_actual,
                    media_ids=item.media_ids,
                    evidence_attachments=item.evidence_attachments,
                    notes=item.notes or body.shared_note,
                )
                res = await engine.complete_task(item.task_id, comp, user)
                results.append({"task_id": item.task_id, "ok": True,
                                 "deduped": res.get("deduped", False)})
            except HTTPException as he:
                results.append({"task_id": item.task_id, "ok": False, "error": he.detail})
            except Exception as e:
                logger.exception("bulk complete failed for %s", item.task_id)
                results.append({"task_id": item.task_id, "ok": False, "error": str(e)})
        succeeded = sum(1 for r in results if r["ok"])
        return {"results": results, "succeeded": succeeded, "total": len(results)}

    @router.post("/tasks/{task_id}/skip")
    async def skip(task_id: str, body: SkipBody, request: Request, user=Depends(get_current_user),
                   _active=Depends(enforce_active_facility)):
        barn_scope.require_barn_staff(user)  # audit batch 3: the task board is the staff's
        await _voice_feed_review(request, task_id, body.client_completion_id, body.voice_review_binding, user)
        return await engine.skip_task(task_id, body, user)

    @router.post("/tasks/{task_id}/void")
    async def void(task_id: str, body: Dict[str, Any] = None, user=Depends(get_current_user),
                   _active=Depends(enforce_active_facility)):
        barn_scope.require_barn_staff(user)  # audit batch 3: the task board is the staff's
        reason = (body or {}).get("reason") if isinstance(body, dict) else None
        return await engine.void_completion(task_id, reason, user, client_void_id=(body or {}).get("client_void_id"), expected_completion_id=(body or {}).get("expected_completion_id"))

    @router.post("/tasks/{task_id}/reassign")
    async def reassign(task_id: str, body: ReassignBody, user=Depends(get_current_user),
                       _active=Depends(enforce_active_facility)):
        barn_scope.require_barn_lead(user)  # audit batch 3: management or a trainer
        scope = {"id": task_id, "tenant_id": DEFAULT_TENANT_ID, "barn_id": resolve_barn_id(user)}
        from core import care_task_reassignment
        if care_task_reassignment.enabled():
            return await care_task_reassignment.reassign(db, engine, user=user, barn_id=scope["barn_id"], scope=scope,
                                                         body=body, terminal_statuses=TERMINAL_TASK_STATUSES)
        existing = await db.tasks.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Task not found")
        updates = {"updated_at": iso(now_utc())}
        data = body.model_dump(exclude_unset=True)
        if "assignee_user_id" in data:
            updates["assignee_user_id"] = data["assignee_user_id"]
        if "assignee_role" in data:
            updates["assignee_role"] = data["assignee_role"]
        await db.tasks.update_one(scope, {"$set": updates})
        updated = await db.tasks.find_one(scope, {"_id": 0})
        await engine.emit_event(
            tenant_id=DEFAULT_TENANT_ID,
            event_type="task.reassigned",
            task=updated,
            actor_user_id=user["id"],
            extra={"previous_assignee_user_id": existing.get("assignee_user_id")},
        )
        return {"task": updated}

    @router.post("/tasks/materialize")
    async def force_materialize(user=Depends(get_current_user),
                                _active=Depends(enforce_active_facility)):
        barn_scope.require_barn_lead(user)  # audit batch 3: management or a trainer
        n = await engine.materialize_all(barn_id=resolve_barn_id(user))
        return {"created": n}

    # -- timelines / activity -----------------------------------------
    @router.get("/horses/{horse_id}/timeline")
    async def horse_timeline(horse_id: str,
                              user=Depends(get_current_user),
                              account_id: Optional[str] = None,
                              limit: int = 100,
                              owner_view: bool = False,
                              notes: bool = False,
                              from_date: Optional[str] = Query(None, alias="from"),
                              to_date: Optional[str] = Query(None, alias="to")):
        barn_id = await resolve_read_facility_barn_id(db, user, account_id=account_id)
        from core.horse_scope import fenced_horse_ids   # FD-27: a removed custodian gets the same 404 as any other horse
        if horse_id in await fenced_horse_ids(db, user, barn_id):
            raise HTTPException(404, "Horse not found")
        q: Dict[str, Any] = {
            "tenant_id": DEFAULT_TENANT_ID,
            "barn_id": barn_id,
            "subject_horse_ids": horse_id,
        }
        # Audit batch 3: only horse_owner was narrowed, so a rider or parent
        # read the staff timeline of any horse. Anyone who is not staff reads
        # the owner view, and only for a horse that is theirs.
        if not barn_scope.is_barn_staff(user):
            if horse_id not in await barn_scope.own_horse_ids(db, user, barn_id):
                raise HTTPException(404, "Horse not found")
            owner_view = True
        owner = owner_view or user.get("role") == "horse_owner"
        wide = speaks = False
        horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0})
        if owner:
            from core.care_item_instructions import speaks_for_horse
            from core.provider_lessee_reads import is_active_lessee
            speaks = bool(horse) and await speaks_for_horse(db, user, horse, barn_id)
            wide = speaks or (bool(horse) and await is_active_lessee(db, user, horse))
        zone = await barn_zone(db, barn_id)
        span = _history_span(from_date, to_date, zone)
        if span:   # an entry is never before the work it records, and at most HAPPENED_WINDOW after it
            q["occurred_at"] = {"$gte": span[0].isoformat(), "$lt": span[2].isoformat()}
        if owner and wide:  # the owner side: every task and what happened to it
            q["event_type"] = {"$in": sorted(OWNER_TIMELINE_EVENT_TYPES)}
            q["category"] = {"$in": list(CATEGORIES)}  # task categories only, never an internal stream
        elif owner:  # a rider who only rides, or another owner-view reader, keeps the curated view
            q["event_type"] = {"$in": list(OWNER_VISIBLE_EVENT_TYPES)}
            q["category"] = {"$in": list(OWNER_VISIBLE_CATEGORIES)}
        # The newest `limit` entries (by when they were recorded, the id breaking ties), then ordered by when each
        # happened (FF-06-R003). The window counts entries: a device syncing many late completions can push earlier
        # entries past the limit.
        # With dates, the cap applies after the filter: the window holds later entries too, and capping first would
        # lose the very days asked for on a busy horse.
        cap = 500 if span else min(limit, 500)
        reading = FILTERED_READ_LIMIT if span else cap
        items = await db.task_events.find(q, {"_id": 0}).sort([("occurred_at", -1), ("id", -1)]).to_list(reading)
        unread = bool(span) and len(items) == reading
        from core.turnout_exceptions import for_horse  # FF-09-R004: a turnout read for this horse, held or moved
        items = [for_horse(e, horse_id) for e in items]
        from core import care_dose_outcomes  # C58: a dose's event says its word (switch on only)
        care_dose_outcomes.decorate_events(items)
        # Founder C82: identity, passport and lifecycle events join the history, for staff and the owner side. Staff
        # get the reason; a lessee or a rider on the curated view does not get these (core/horse_history).
        from core import horse_history, history_people
        staff_read = barn_scope.is_barn_staff(user)
        # FF-06-R003 (Q6): who did each thing and who recorded it, for staff and the owner side only.
        named = await history_people.reads_names(db, user, horse, staff=staff_read)
        named_kinds = (*CATEGORIES, horse_history.CATEGORY)   # the history's own records; any other row stays unnamed
        joined = []
        if horse and (not owner or speaks or staff_read):   # only a horse of this barn: staff reach here for any id
            joined = await horse_history.events(db, horse_id=horse_id, barn_id=barn_id, zone=zone, staff=not owner,
                                                passport_reader=barn_scope.is_barn_management(user),
                                                people=named and owner)
        # "Show notes" is the owner side's (founder Q2); a rider who only rides keeps the curated view.
        if not owner:
            page = _page(timeline_order([*items, *joined]), span, cap, unread)
            if named:   # on the page's items only: a filtered read takes up to 5000 rows and returns at most one page
                page["items"] = await history_people.attach(db, page["items"], barn_id=barn_id, kinds=named_kinds)
            return {**page, "barn_timezone": zone.key}
        from core import care_note_release
        # A task's own text can name horses and people (core/task_event_scope; lead, 16 Nov 2026): on an event naming a
        # horse this reader may not read, the category's label stands in for the title, as it does for a category
        # owners never saw, and its note is only said to be there. A turnout is not held: each owner side reads its note
        # and every horse on it, as before, since the owners of horses out together are to know it. Its title is never
        # read here: turnout is not a category owners see whole (OWNER_VISIBLE_CATEGORIES). Who did a shared turnout
        # can still be the other family (a member's accepted report), so it names people as a held item does (G-067).
        from core import task_event_scope as scope
        from core.care_task_outcomes import TURNOUT_CATEGORIES
        may = await scope.may_read(db, user["id"], barn_id, items, horse_field="subject_horse_ids",
                                   own=await barn_scope.own_horse_ids(db, user, barn_id))
        # Ordered after the owner's view, so a time typed on an event owners never saw does not reach them (T4).
        views, held = [], set()
        for e in items:
            shared = scope.in_part(e, may, horse_field="subject_horse_ids")
            part = shared and e.get("category") not in TURNOUT_CATEGORIES
            seen = owner_timeline_view(e, show_notes=notes and wide, in_part=part)
            if part:   # the other family's horses go unnamed, by id too (core/task_event_scope)
                seen["subject_horse_ids"] = scope.readable_ids(e, may, horse_field="subject_horse_ids")
            if shared:   # who did it and who recorded it: only staff and the reader are named, a turnout's too
                held.add(e.get("id"))
            views.append(seen)
        out = _page(timeline_order([*views, *joined]), span, cap, unread)
        if named:
            out["items"] = await history_people.attach(db, out["items"], barn_id=barn_id, kinds=named_kinds)
            # The owner side reads a name, never the account: a history item gave its recorder only to be named.
            out["items"] = [{k: v for k, v in e.items() if k != "actor_user_id"} if str(e.get("id") or "").startswith("identity-")
                            else e for e in out["items"]]
        if held:   # who did and who recorded a shared task can be the other family: only staff and the reader are named
            out["items"] = await scope.part_people(db, out["items"], held, barn_id=barn_id, reader_id=user.get("id"),
                                                   kinds=named_kinds if named else ())
        out["barn_timezone"] = zone.key   # days and times read on the barn's clock, as the dates are filtered (C82)
        if wide and care_note_release.enabled():
            out["notes_available"] = True  # said only when true: a dormant response is shaped as before
        return out

    @router.get("/staff/{user_id}/activity")
    async def staff_activity(user_id: str, user=Depends(get_current_user),
                             account_id: Optional[str] = None, limit: int = 100):
        if user_id != user.get("id"):
            barn_scope.require_barn_lead(user)  # audit batch 3: your own activity, or management's view of anyone's
        else:
            barn_scope.require_barn_staff(user)
        barn_id = await resolve_read_facility_barn_id(db, user, account_id=account_id)
        items = await db.task_events.find(
            {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id,
             "actor_user_id": user_id},
            {"_id": 0},
        ).sort("occurred_at", -1).to_list(min(limit, 500))
        return {"items": items}

    # -- analytics rollup ---------------------------------------------
    @router.get("/tasks/analytics/summary")
    async def analytics_summary(user=Depends(get_current_user),
                                 account_id: Optional[str] = None,
                                 days: int = 7):
        barn_scope.require_barn_staff(user)  # audit batch 3: the task board is the staff's
        since = iso(now_utc() - timedelta(days=days))
        barn_id = await resolve_read_facility_barn_id(db, user, account_id=account_id)
        from core import recovery_turnout
        completions, source_integrity = await recovery_turnout.completion_summary(
            db, {**user, "barn_id": barn_id}, since,
        )
        overdue = 0
        live = await db.tasks.find(
            {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id,
             "status": {"$nin": ["completed", "skipped", "cancelled"]}},
            {"_id": 0, "window_end": 1},
        ).to_list(2000)
        now = now_utc()
        for t in live:
            we = parse_iso(t["window_end"]) if t.get("window_end") else None
            if we and now > we:
                overdue += 1

        # per category counts over window
        pipeline = [
            {"$match": {"tenant_id": DEFAULT_TENANT_ID, "barn_id": barn_id,
                        "occurred_at": {"$gte": since}}},
            {"$group": {"_id": {"event_type": "$event_type", "category": "$category"},
                          "count": {"$sum": 1}}},
        ]
        agg = await db.task_events.aggregate(pipeline).to_list(200)
        by_event_category = [
            {"event_type": r["_id"].get("event_type"),
             "category": r["_id"].get("category"),
             "count": r["count"]}
            for r in agg
        ]
        return {
            "window_days": days,
            "completions": completions,
            "source_integrity": source_integrity,
            "currently_overdue": overdue,
            "by_event_category": by_event_category,
        }

    return router


async def seed_starter_templates(db, owner_user_id: Optional[str] = None) -> Dict[str, int]:
    """Launch-safe compatibility hook.

    Startup still calls this after ensuring task indexes. It intentionally does
    not create templates automatically; real barns configure routines during
    onboarding or from scheduling/task screens.
    """
    return {"templates_created": 0, "skipped": True}
