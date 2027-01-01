"""routes/operations.py — operational records: lessons, training,
messages, service requests, incidents.

Phase-F final extraction (Feb 20 2026). Trivial CRUD over MongoDB
collections, sharing list_collection/clean/new_id helpers. The
service-request approve/decline flows carry their own role gating
(admin/barn_manager/trainer) plus a pending-state guard so re-mutation
returns 409.

Note: invoice/billing routes were extracted to `routes/billing.py` in Phase 3F.
"""
from __future__ import annotations

import re

from core import care_editor_commands, lesson_time_review

import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from core.finance_editor_commands import proven_update
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from core import field_reliability as _fr
from pydantic import BaseModel, Field, field_validator
from core.training_projection import owner_training_summary

from core.minor_communication import (
    apply_message_minor_recipient_rules,
    delivery_policy_record,
    audit_safe_minor_communication_metadata,
    message_guardian_minor_safeguarding_gate,
    message_minor_communication_gate,
    message_response_projection,
    sender_echo,
)
from core.minor_safety import (
    DECISION_ALLOW,
    MINOR_STATUS_ADULT,
    MINOR_STATUS_MINOR_13_TO_17,
    MINOR_STATUS_UNDER_13,
    MINOR_STATUS_UNKNOWN,
    STUDENT_PROFILE_COLLECTION,
    WORKFLOW_EVENT_SIGNUP,
    WORKFLOW_LESSON_READY,
    audit_safe_guardian_minor_metadata,
    guardian_minor_public_error_detail,
    guardian_minor_workflow_gate,
    load_guardian_minor_authority_rows,
    minor_status_for_student,
    normalize_minor_status,
    student_workflow_scope,
)
from core.permissions import require, require_capability
from core.horse_scope import fence_clause, fenced_horse_ids, horse_read_filter
from core.leasee_grants import asks_from_an_owner_record, is_owner_of, lease_stood
from core.provider_lessee_reads import is_active_lessee
from core.tenancy import resolve_barn_id, barn_filter, stamp_barn
from core import audit, barn_grants, barn_scope, incident_owner_notices, incident_reading, lesson_reach
from core import service_request_fence
from core import minor_block_notice as block_notice
from core import provider_messaging as pm
from core.provider_messaging import compose_message
from routes.backlog import _classify_arena_conflicts


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _is_trainer(user: Dict[str, Any]) -> bool:
    return (user.get("role") or "").strip().lower() == "trainer"


def _trainer_owned_filter(user: Dict[str, Any]) -> Dict[str, Any]:
    return barn_filter(user, {"$or": [{"trainer_id": user.get("id")}, {"trainer_user_id": user.get("id")}]})


def _on_local_day(value: Any, local_day: date, zone) -> bool:
    """Whether a stored lesson start falls on the barn's local day (FF-01-R003). As core.own_lessons.with_offset reads
    it: a date alone is that date, a naive time is the barn's own, and an aware time is turned into the barn's zone."""
    if not isinstance(value, str) or not value.strip():
        return False
    text = value.strip()
    try:
        if len(text) <= 10:
            return date.fromisoformat(text) == local_day
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    return moment.astimezone(zone).date() == local_day


def _day_window(local_day: date) -> Dict[str, Any]:
    """The lesson starts a read of one barn-local day takes at all (FF-01-R003), before _on_local_day decides each:
    those written from two days before the day to three after, as a dashed date and as ISO's basic form's compact
    date. One clause for the staff list of a day's lessons and the dashboard's lessons tile, so the two read the same
    starts. Both are string ranges, so a row with no start, or one not text, is never read."""
    first, last = local_day - timedelta(days=2), local_day + timedelta(days=3)
    window = {"$gte": first.isoformat(), "$lt": last.isoformat()}
    basic = {"$type": "string", "$gte": first.isoformat().replace("-", ""),
             "$lt": last.isoformat().replace("-", "")}
    return {"$or": [{"start_time": window}, {"start_time": basic}]}


# FD-27 (FF-01-R003, lead 23 Nov 2026): a lesson names its horse, a substitute and the horse actually ridden.
LESSON_HORSE_FIELDS = ("horse_id", "substitute_horse_id", "actual_horse_id")


def lesson_horse_fence(fenced) -> Dict[str, Any]:
    """The clause that leaves out a lesson naming, in any of its horse fields, a horse in ``fenced`` (the reader's
    core.horse_scope.fenced_horse_ids): top-level keys, one per field, and none for everyone the fence doesn't reach,
    so their query is unchanged. One clause for the staff list of lessons and the dashboard's lessons tile (lead,
    #1700, 28 Nov 23:37Z), so the two can't drift."""
    return {field: {"$nin": list(fenced)} for field in LESSON_HORSE_FIELDS} if fenced else {}


# A day is written YYYY-MM-DD and nothing else (date.fromisoformat would also take 20261123 and a week date).
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _asked_day(day: str) -> Tuple[date, Dict[str, Any]]:
    """The barn-local day a read of lessons asks for, and its _day_window; a 422 for anything else."""
    try:
        if not _DAY.fullmatch(day):
            raise ValueError(day)
        local_day = date.fromisoformat(day)
        return local_day, _day_window(local_day)
    except (ValueError, OverflowError):
        raise HTTPException(422, "day must be a date, YYYY-MM-DD")


def _barn_start(text: str, zone) -> str:
    """start_at for a lesson of the day (one _on_local_day kept): the start as the barn reads it, in the one form a
    screen parses. A date alone is that date, YYYY-MM-DD. A naive time gets the barn's offset, as
    core.own_lessons.with_offset gives it. Every time is written out by isoformat(), so a start stored in ISO's basic
    form or with a space for the T (LessonIn takes both) reads on any browser. A start that cannot be read is sent as
    stored."""
    try:
        if len(text) <= 10:
            return date.fromisoformat(text).isoformat()
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=zone)
    return moment.isoformat()


def _current_participant_record(row: Optional[Dict[str, Any]]) -> bool:
    """Retired participant records cannot authorize a new substitution."""
    return bool(row and not row.get("deleted_at") and not row.get("archived_at")
                and str(row.get("status") or "").lower() not in {"deleted", "archived", "inactive"})


class _TrainerAssignmentRefused(HTTPException):
    """The writer could not assign the trainer shared by all rows of a calendar import."""


async def _assignable_trainers(db, user, ids, projection):
    from core.barn_members import SCHEDULE_TRAINER_ROLES, member_rows  # call time: harnesses stub core modules
    return await member_rows(db, resolve_barn_id(user), SCHEDULE_TRAINER_ROLES, ids, projection)


async def _require_same_barn_trainer(db, user: Dict[str, Any], trainer_id: str) -> Dict[str, Any]:
    trainers = await _assignable_trainers(db, user, [trainer_id], {"_id": 0, "id": 1, "full_name": 1, "email": 1})
    if not trainers:
        raise _TrainerAssignmentRefused(422, "Unknown trainer")
    trainer = trainers[0]
    return trainer


async def _stamp_trainer_identity(db, user: Dict[str, Any], doc: Dict[str, Any]) -> Dict[str, Any]:
    trainer_id = doc.get("trainer_id")
    if _is_trainer(user):
        if trainer_id and trainer_id != user.get("id"):
            raise _TrainerAssignmentRefused(403, "Trainer can only assign their own trainer id")
        doc["trainer_id"] = user.get("id")
        doc["trainer_name"] = user.get("full_name") or user.get("email") or user.get("id")
        return doc
    if trainer_id:
        trainer = await _require_same_barn_trainer(db, user, trainer_id)
        doc["trainer_id"] = trainer["id"]
        doc["trainer_name"] = trainer.get("full_name") or trainer.get("email") or trainer["id"]
        return doc
    doc["trainer_name"] = user.get("full_name")
    return doc


# ---------------- Models ----------------

LESSON_ATTENDANCE = ("attended", "no_show", "late_cancel", "not_recorded")


def _lesson_actuals_view(lesson: Dict[str, Any]) -> Dict[str, Any]:
    """Planned beside actual, and how the actuals came to be (FF-15-R005)."""
    return {"id": lesson.get("id"), "planned_horse_id": lesson.get("horse_id"),
            "substitute_horse_id": lesson.get("substitute_horse_id"),
            "actual_horse_id": lesson.get("actual_horse_id"), "attendance": lesson.get("attendance"),
            "completed": bool(lesson.get("completed")),
            "history": [{k: h.get(k) for k in ("actual_horse_id", "attendance", "reason", "previous", "lesson_start_time", "by_user_id", "at")}
                        for h in lesson.get("actuals_history") or []]}


def _lesson_start(value: str) -> str:
    """Validate an appointment timestamp without changing existing zone semantics."""
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        # fromisoformat also accepts a bare date, which is not a lesson time.
        if "T" not in value and " " not in value:
            raise ValueError()
    except (TypeError, ValueError):
        raise ValueError("start_time must be an ISO-8601 date and time")
    return value


def _scheduled_lesson_creation(value: bool) -> bool:
    # Validate after the existing boolean coercion and before either the
    # ordinary insert or registered QuickAdd claim. Delivery has its own
    # source-checked action, exact event and conditional credit allocation.
    if value:
        raise ValueError("Schedule the lesson first, then use Mark complete to record delivery.")
    return value


class LessonIn(BaseModel):
    rider_id: str
    student_profile_id: Optional[str] = None
    guardian_guard_scope_reference: Optional[str] = None
    guardian_state_token: Optional[str] = None
    horse_id: Optional[str] = None
    trainer_id: Optional[str] = None
    start_time: str
    # The same existing limits govern rescheduling and schedule proposals.
    duration_min: int = Field(default=60, strict=True, ge=1, le=480)
    focus: Optional[str] = None
    notes: Optional[str] = None
    completed: bool = False
    safety_stop: Optional[bool] = False
    suitability_status: Optional[str] = None

    _validate_start = field_validator("start_time")(_lesson_start)
    _validate_scheduled = field_validator("completed")(_scheduled_lesson_creation)


class TrainingSessionIn(BaseModel):
    horse_id: str
    student_profile_id: Optional[str] = None
    guardian_guard_scope_reference: Optional[str] = None
    guardian_state_token: Optional[str] = None
    trainer_id: Optional[str] = None
    date: str
    discipline: Optional[str] = None
    exercises: Optional[str] = None
    notes: Optional[str] = None
    rating: Optional[int] = None
    homework: Optional[str] = None
    safety_stop: Optional[bool] = False
    suitability_status: Optional[str] = None
    # FD-2026-09-18-02 (rehearsal finding F-2): a trainer may publish a session
    # to the owner-facing ledger at creation. Internal by default.
    owner_visible: bool = False


class TrainingShareIn(BaseModel):
    """FD-2026-09-18-02: publish or withdraw one training session on the
    owner-facing ledger. ``owner_visible`` governs only trainer-authored
    session records; it does not make other internal records owner-visible."""
    owner_visible: bool


class LessonCancelIn(BaseModel):
    reason: str
    cancelled_at: Optional[str] = None
    request_id: Optional[str] = None  # FF-15-R010: a retry with the same id answers the lesson as it stands


class SafetyStopIn(BaseModel):
    """G1 A16 (V5F-073): raise a safety stop from a lesson on its horse or
    its rider. The stop outlives the lesson: _enforce_safety_stop refuses
    every later lesson or training entry for that subject until a manager
    lifts it with a reason."""
    subject: str  # "horse" | "rider"
    reason: str


class SafetyStopLiftIn(BaseModel):
    reason: str


SAFETY_STOP_ACTIVE = ["active", "hard_stop"]
RECORD_FLAGS_MAX = 200  # each kind (horses, riders) in GET /safety-stops/record-flags


class LessonSubstitutionIn(BaseModel):
    substitute_trainer_id: Optional[str] = None
    substitute_horse_id: Optional[str] = None
    substitute_rider_id: Optional[str] = None
    guardian_guard_scope_reference: Optional[str] = None
    guardian_state_token: Optional[str] = None
    reason: str


class LessonCoverageChoiceIn(BaseModel):
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    token: str = Field(pattern=r"^[0-9a-f]{64}$")


class LessonCompleteIn(BaseModel):
    completed_at: Optional[str] = None
    notes: Optional[str] = None
    request_id: Optional[str] = None  # FF-15-R010: a retry with the same id answers the lesson as it stands


logger = logging.getLogger("equinesync.operations")

# Manual reschedule (founder 2026-10-31T12:48Z): any conflict blocks a move to a future time.
# Founder 2026-10-31T13:33Z, "Warn, allow the move": where the recheck cannot tell whether a
# participant is free, the trainer is warned and the move goes ahead (AI proposals still block).
UNKNOWN_BLOCKS = False
PARTICIPANT_UNKNOWN = "participant_availability_unknown"


def _require_individual_lesson_move(lesson):
    """A joined group lesson keeps the published occurrence's identity and span."""
    if lesson.get("group_opening_id"):
        raise HTTPException(409, "This booking belongs to a group lesson and cannot be moved individually.")


class LessonRescheduleIn(BaseModel):
    """Founder finding 27 Sep 2026: a lesson may move at any time until the
    trainer marks it complete, including after its start time."""
    start_time: str
    duration_min: Optional[int] = Field(default=None, strict=True, ge=1, le=480)
    reason: Optional[str] = None

    _validate_start = field_validator("start_time")(_lesson_start)


class LessonReopenIn(BaseModel):
    """Undo a completion marked on the wrong lesson; the credit it spent is restored."""
    reason: Optional[str] = None
    request_id: Optional[str] = None  # FF-15-R010: a retry with the same id answers the lesson as it stands


class LessonAllowanceReturnIn(BaseModel):
    """FF-14-R002 (EX5): return the allowance unit a family's late cancel used."""
    request_id: str = Field(min_length=8, max_length=128)  # a retry with the same id answers the lesson as it stands
    reason: Optional[str] = Field(None, max_length=500)


class TrainingCancelIn(BaseModel):
    reason: str
    cancelled_at: Optional[str] = None


class TrainingSubstitutionIn(BaseModel):
    substitute_trainer_id: Optional[str] = None
    substitute_horse_id: Optional[str] = None
    reason: str


class MessageIn(BaseModel):
    horse_id: Optional[str] = None
    selected_recipient_ids: Optional[list[str]] = Field(None, max_length=50)
    recipient_context_version: Optional[str] = None
    request_id: Optional[str] = None
    to_role: Optional[str] = None
    to_user_id: Optional[str] = None
    subject: str
    body: str
    visibility: str = "staff_only"
    student_profile_id: Optional[str] = None
    # At most 50 of each (lead, 3 Nov 2026): every id named is checked, and a list
    # longer than any real message is refused the same way for everyone.
    student_profile_ids: Optional[list[str]] = Field(None, max_length=50)
    participant_user_ids: Optional[list[str]] = Field(None, max_length=50)
    guardian_user_ids: Optional[list[str]] = Field(None, max_length=50)
    # G1 WS-E (ES-FEAT-COMMUNICATIONS-010): the sender's confirmed uploads.
    attachment_ids: Optional[list[str]] = None
    # FF-28-R009 PR 2 (COMMS_FEATURES=message_ack_required): ask the people named to acknowledge it.
    acknowledgment_required: Optional[bool] = None
    # FF-27 D5 (PROVIDER_FEATURES=directory_shares): the directory listing this message shares.
    shared_listing_id: Optional[str] = Field(None, max_length=64)


class AttachmentIntentIn(BaseModel):
    filename: str = Field(..., min_length=1, max_length=200)
    mime_type: str = Field(..., min_length=1, max_length=120)
    byte_size: int = Field(..., ge=1)


class AttachmentConfirmIn(BaseModel):
    byte_size: Optional[int] = None
    sha256: Optional[str] = Field(None, max_length=64)


class ServiceRequestIn(BaseModel):
    horse_id: str
    type: str
    student_profile_id: Optional[str] = None
    guardian_guard_scope_reference: Optional[str] = None
    guardian_state_token: Optional[str] = None
    event_id: Optional[str] = None
    event_policy_version: Optional[str] = None
    details: Optional[str] = None
    requested_date: Optional[str] = None
    requested_time: Optional[str] = None
    rental_duration: Optional[str] = None
    arena_name: Optional[str] = None


class DeclineSRBody(BaseModel):
    reason: Optional[str] = None


class IncidentIn(BaseModel):
    horse_id: Optional[str] = None
    type: str
    title: str
    description: str
    severity: str = "moderate"
    occurred_at: str
    follow_up: Optional[str] = None
    # WS-D4 (FD-2026-09-20-06): the initial report may arrive from the queue.
    client_write_id: Optional[str] = None
    queued_at: Optional[str] = None
    # G1 WS-E (ES-FEAT-INCIDENT-004, -005): two incident types carry their own
    # facts, because "what was given instead of what" and "where the horse
    # was last seen" are what the vet and the search party need first.
    medication_error: Optional[Dict[str, Any]] = None
    loose_horse: Optional[Dict[str, Any]] = None
    lesson_id: Optional[str] = None  # FF-41-R002: the session the incident interrupted


SUBSTITUTE_PREFIX = "Done instead: "


class IncidentCareExceptionIn(BaseModel):
    """FF-41-R002: the care an incident stopped, recorded as not done. There is deliberately no way to say it was done."""
    task_id: str
    reason: str = Field(..., max_length=500)
    substitute_action: Optional[str] = Field(None, max_length=500)


INCIDENT_ESCALATION_LEVELS = ("manager", "owner", "vet", "emergency_services")
INCIDENT_EVIDENCE_KINDS = ("statement", "link", "document")


class MessageAcknowledgeIn(BaseModel):
    expected_version: Optional[int] = Field(default=None, ge=1)


class IncidentEscalateIn(BaseModel):
    level: str
    note: Optional[str] = None


class IncidentResolveIn(BaseModel):
    resolution: str


class IncidentEvidenceIn(BaseModel):
    kind: str
    text: Optional[str] = None
    url: Optional[str] = None
    document_id: Optional[str] = None


def build_router(*, db, get_current_user, list_collection, clean, new_id) -> APIRouter:
    from core.quick_add_commands import QuickAddRoute  # receipts for its Quick Add create route(s)
    router = APIRouter(tags=["operations"], route_class=QuickAddRoute)

    async def _trainer_ids_for(user: Dict[str, Any]) -> List[str]:
        """A trainer acts on their own sessions and on those of a trainer who
        granted them cover and whose offer they accepted (FD-2026-10-02-43 item 8)."""
        return [user.get("id")] + await barn_grants.cover_grantor_ids(db, user)

    async def _session_scope(user: Dict[str, Any], record_id: str) -> Dict[str, Any]:
        """The lesson or training row a writer may act on: management any row
        in the barn; a trainer only their own or a covered trainer's."""
        scope = barn_filter(user, {"id": record_id})
        if _is_trainer(user):
            ids = await _trainer_ids_for(user)
            scope["$or"] = [{"trainer_id": {"$in": ids}}, {"trainer_user_id": {"$in": ids}}]
        return scope

    def _minor_status_from_age(age: Any) -> str:
        try:
            years = int(age)
        except (TypeError, ValueError):
            return MINOR_STATUS_UNKNOWN
        if years < 13:
            return MINOR_STATUS_UNDER_13
        if years < 18:
            return MINOR_STATUS_MINOR_13_TO_17
        return MINOR_STATUS_ADULT

    async def _student_from_profile_id(user: Dict[str, Any], student_profile_id: Optional[str]) -> Optional[Dict[str, Any]]:
        if not student_profile_id:
            return None
        return await db[STUDENT_PROFILE_COLLECTION].find_one(
            barn_filter(user, {"id": student_profile_id}),
            {"_id": 0},
        )

    async def _student_from_rider(user: Dict[str, Any], rider: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not rider:
            return None
        linked_student_id = rider.get("student_profile_id")
        if linked_student_id:
            linked = await _student_from_profile_id(user, linked_student_id)
            if linked:
                return linked
            return {
                "id": linked_student_id,
                "barn_id": rider.get("barn_id") or user.get("barn_id") or "primary",
                "minor_status": MINOR_STATUS_UNKNOWN,
            }
        minor_status = normalize_minor_status(rider.get("minor_status") or MINOR_STATUS_UNKNOWN)
        if minor_status == MINOR_STATUS_UNKNOWN and rider.get("age") is not None:
            minor_status = _minor_status_from_age(rider.get("age"))
        student = {
            "id": f"rider:{rider.get('id')}",
            "barn_id": rider.get("barn_id") or user.get("barn_id") or "primary",
            "birthdate": rider.get("birthdate"),
            "minor_status": minor_status,
        }
        student["minor_status"] = minor_status_for_student(student)
        return student

    async def _students_for_subjects(
        *,
        user: Dict[str, Any],
        student_profile_id: Optional[str] = None,
        rider: Optional[Dict[str, Any]] = None,
        horse: Optional[Dict[str, Any]] = None,
    ) -> list[Dict[str, Any]]:
        students: list[Dict[str, Any]] = []
        explicit_student = await _student_from_profile_id(user, student_profile_id)
        if student_profile_id and not explicit_student:
            students.append({
                "id": student_profile_id,
                "barn_id": user.get("barn_id") or "primary",
                "minor_status": MINOR_STATUS_UNKNOWN,
            })
        elif explicit_student:
            students.append(explicit_student)
        rider_row = rider
        if not rider_row and horse and horse.get("rider_id"):
            rider_row = await db.riders.find_one(
                barn_filter(user, {"id": horse["rider_id"]}),
                {"_id": 0},
            )
        from_rider = await _student_from_rider(user, rider_row)
        if from_rider and explicit_student:
            linked_id = rider_row.get("student_profile_id") if rider_row else None
            if linked_id and linked_id != explicit_student.get("id"):
                students.append(from_rider)
        elif from_rider and from_rider.get("id") not in {student.get("id") for student in students}:
            students.append(from_rider)
        return students

    def _guarded_scope_reference(workflow: str, students: list[Dict[str, Any]], explicit_scope: Optional[str], fallback: str) -> str:
        if explicit_scope and explicit_scope.strip():
            return explicit_scope.strip()
        guarded = [
            student for student in students
            if minor_status_for_student(student) != MINOR_STATUS_ADULT
        ]
        if len(guarded) == 1:
            scoped = student_workflow_scope(guarded[0].get("id"), workflow)
            if scoped:
                return scoped
        return fallback

    async def _enforce_guarded_students(
        *,
        students: list[Dict[str, Any]],
        workflow: str,
        scope_reference: str,
        policy_version: str,
        expected_state_token: Optional[str] = None,
        action: str,
        request: Request,
        user: Dict[str, Any],
        status_code: int = 409,
    ) -> Dict[str, Any]:
        barn_id = user.get("barn_id") or "primary"
        if students and all(minor_status_for_student(student) == MINOR_STATUS_ADULT for student in students):
            links, consents = [], []
        else:
            links, consents = await load_guardian_minor_authority_rows(
                db,
                barn_id=barn_id,
                student_profile_ids=[student.get("id") for student in students],
                workflow=workflow,
            )
        gate = guardian_minor_workflow_gate(
            workflow=workflow,
            students=students,
            guardian_links=links,
            workflow_consents=consents,
            barn_id=barn_id,
            scope_reference=scope_reference,
            policy_version=policy_version,
            expected_state_token=expected_state_token,
            action=action,
        )
        if gate["decision"] == DECISION_ALLOW:
            return gate
        await audit.record(
            action="guardian_minor.workflow_blocked",
            user=user,
            request=request,
            resource_type="guardian_minor_guard",
            resource_id=scope_reference,
            outcome="denied",
            status_code=status_code,
            metadata=audit_safe_guardian_minor_metadata(gate),
            _db=db,
        )
        raise HTTPException(status_code=status_code, detail=guardian_minor_public_error_detail(gate))

    async def _enforce_safety_stop(
        *,
        user: Dict[str, Any],
        horse: Optional[Dict[str, Any]] = None,
        rider: Optional[Dict[str, Any]] = None,
        requested_safety_stop: Optional[bool] = False,
        requested_suitability_status: Optional[str] = None,
    ) -> None:
        suitability = (requested_suitability_status or "").strip().lower()
        if requested_safety_stop or suitability in {"blocked", "not_suitable", "safety_stop"}:
            raise HTTPException(409, "Safety Stop blocks lesson/training participation")

        subject_ids = [
            value for value in [
                horse.get("id") if horse else None,
                rider.get("id") if rider else None,
            ] if value
        ]
        safety_stops = getattr(db, "safety_stops", None)
        if subject_ids and safety_stops is not None:
            active_stop = await safety_stops.find_one(
                barn_filter(user, {
                    "subject_id": {"$in": subject_ids},
                    "status": {"$in": ["active", "hard_stop"]},
                }),
                {"_id": 0, "id": 1, "subject_id": 1, "reason": 1},
            )
            if active_stop:
                raise HTTPException(409, "Safety Stop blocks lesson/training participation")

        for source in (horse or {}, rider or {}):
            # Missing/null flags stay optional; a malformed stored flag or
            # suitability cannot establish "no stop". Never echo the value.
            source_flag = source.get("safety_stop_active")
            source_suitability = source.get("suitability_status")
            if (source_flag is not None and type(source_flag) is not bool) or (
                source_suitability is not None and not isinstance(source_suitability, str)
            ):
                raise HTTPException(409, "Safety status is unavailable. Refresh the horse and rider records before scheduling.")
            if source_flag is True:
                raise HTTPException(409, "Safety Stop blocks lesson/training participation")
            source_suitability = (source_suitability or "").strip().lower()
            if source_suitability in {"blocked", "not_suitable", "safety_stop"}:
                raise HTTPException(409, "Safety Stop blocks lesson/training participation")

    async def _lesson_stop_subjects(user, lesson, rider_id):
        """The rider row and the horse a lesson's stop check reads: the horse it rides (its substitute horse, if any),
        with the stop flags only, and its bare id where the row can't be read here (the stops collection still names it)."""
        rider = await db.riders.find_one(barn_filter(user, {"id": rider_id}), {"_id": 0})
        horse_id = lesson.get("substitute_horse_id") or lesson.get("horse_id")
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}),
                                         {"_id": 0, "id": 1, "safety_stop_active": 1, "suitability_status": 1}) if horse_id else None
        return rider, horse or ({"id": horse_id} if horse_id else None), horse_id

    async def _staff_move_stop_warnings(user, lesson):
        """Founder, 18 Nov 2026 ("Q4 warn"): a staff move of a lesson whose horse or rider has an active safety stop goes
        ahead with a warning. Each is read by the booking's own check (_enforce_safety_stop), so the move warns exactly
        where a booking would refuse. Only which one, and whether its status could be read, is returned: never the
        stop's reason."""
        rider_id = lesson.get("substitute_rider_id") or lesson.get("rider_id")
        rider, horse, _ = await _lesson_stop_subjects(user, lesson, rider_id)
        # As for the horse: a rider whose row can't be read here is still named in the stops collection (review, 19 Nov).
        rider = rider or ({"id": rider_id} if rider_id else None)
        from pymongo.errors import PyMongoError
        warnings = []
        for subject, record in (("horse", horse), ("rider", rider)):
            if not record:
                continue
            try:
                await _enforce_safety_stop(user=user, **{subject: record})
            except HTTPException as refused:   # the check refuses only with 409
                state = "unreadable" if str(refused.detail).startswith("Safety status is unavailable") else "stopped"
                warnings.append({"subject": subject, "state": state})
            except PyMongoError:
                # A failed stop read is a status that couldn't be read: the warning says so and the move goes ahead,
                # as a failed availability read does (CodeRabbit, 19 Nov). Logged, so a recurring failure is seen.
                logger.warning("lesson %s: the %s's safety stops could not be read; the staff move went ahead",
                               lesson.get("id"), subject)
                warnings.append({"subject": subject, "state": "unreadable"})
        return warnings

    async def _record_lesson_training_event(
        collection_name: str,
        record_id: str,
        event_type: str,
        user: Dict[str, Any],
        metadata: Dict[str, Any],
        *, session=None,
    ) -> None:
        await db.lesson_training_events.insert_one({
            "id": new_id(),
            "barn_id": user.get("barn_id") or "primary",
            "collection": collection_name,
            "record_id": record_id,
            "event_type": event_type,
            "metadata": metadata,
            "created_at": _iso(_now_utc()),
            "created_by_user_id": user["id"],
        }, **({"session": session} if session is not None else {}))

    async def _require_same_barn_horse(user: Dict[str, Any], horse_id: Optional[str]) -> Optional[Dict[str, Any]]:
        if not horse_id:
            return None
        horse = await db.horses.find_one(
            horse_read_filter(user, {"id": horse_id}),
            {"_id": 0, "id": 1, "name": 1, "safety_stop_active": 1, "suitability_status": 1},
        )
        if not horse:
            raise HTTPException(404, "Horse not found")
        return horse

    async def _require_same_barn_rider(user: Dict[str, Any], rider_id: Optional[str]) -> Optional[Dict[str, Any]]:
        if not rider_id:
            return None
        rider = await db.riders.find_one(barn_filter(user, {"id": rider_id}), {"_id": 0})
        if not _current_participant_record(rider):
            raise HTTPException(404, "Rider not found")
        return rider

    # ---------------- Lessons ----------------

    @router.get("/lessons")
    async def list_lessons(response: Response, day: Optional[str] = None, user=Depends(get_current_user)):
        if not barn_scope.is_barn_staff(user):
            # Audit finding 3 (2 Oct 2026): a family sees the lessons of the riders it may act for, never the barn's
            # whole schedule. FF-15-R010 (lead, 3 Nov): the same riders, allowlisted projection and order as
            # /my-lessons, never the stored row (reasons, notes, guardian tokens, package fields, request stamps).
            from core.own_lessons import family_lesson_rows, visible_riders
            response.headers["Cache-Control"] = "no-store"
            response.headers["Vary"] = "Authorization, X-Active-Barn"
            local_day = zone = None
            if day is not None:
                from core import barn_clock
                local_day = _asked_day(day)[0]
                zone = await barn_clock.barn_zone(db, resolve_barn_id(user))
            try:
                riders = await visible_riders(db, user)
            except HTTPException as error:
                if error.status_code != 403:
                    raise
                return []  # no lesson workspace in this context, as for any account with no riders of its own
            rows = await family_lesson_rows(db, user, riders)
            return rows if local_day is None else [
                row for row in rows if _on_local_day(row["start_time"], local_day, zone)]
        q = _trainer_owned_filter(user) if _is_trainer(user) else barn_filter(user)
        if _is_trainer(user):
            ids = await _trainer_ids_for(user)  # own, plus the trainers they cover
            q = barn_filter(user, {"$or": [{"trainer_id": {"$in": ids}}, {"trainer_user_id": {"$in": ids}}]})
        # FD-27 (FF-01-R003, lead 23 Nov 2026): none of a lesson's horses may be one whose owner removed this reader
        # (as the barn board, routes/dashboard.py): lesson_horse_fence, the clause the dashboard's lessons tile uses.
        q = {**q, **lesson_horse_fence(await fenced_horse_ids(db, user))}
        # FF-01-R003 (lead, 23 Nov 2026): an optional barn-local day. A coarse start_time window by the written date,
        # then the exact local day: without it the list is the newest 500, which can miss today. Offsets run from -12:00
        # to +14:00, so an aware start's written date can be two days from the barn's: the window is [day-2, day+3), as a
        # dashed date and, for ISO's basic form (which LessonIn also takes), as the same days' compact dates. Both are
        # string ranges, so a row with no start, or one not text, is never read. _day_window builds it, for this list
        # and for the dashboard's lessons tile (routes/dashboard.py) alike.
        local_day = zone = None
        if day is not None:
            local_day, window = _asked_day(day)
            from core import barn_clock
            zone = await barn_clock.barn_zone(db, resolve_barn_id(user))
            q = {"$and": [q, window]}
        if local_day is None:
            rows = await list_collection("lessons", q, sort_field="start_time")
        else:
            # The day is chosen as the window is read, newest first as the list is, before the list's 500 (the day after
            # sorts first), and the read stops at the day's 500th lesson rather than loading the whole window.
            from core.helpers import LIST_LIMIT
            rows = []
            cursor = db.lessons.find(q, {"_id": 0}).sort("start_time", -1)
            try:
                async for row in cursor:
                    if _on_local_day(row.get("start_time"), local_day, zone):
                        rows.append(row)
                        if len(rows) == LIST_LIMIT:
                            break
            finally:
                await cursor.close()
            # The start as the barn reads it (a naive time gets the barn's offset), so a screen never reads it in its own.
            for row in rows:
                row["start_at"] = _barn_start(row["start_time"].strip(), zone)   # _on_local_day kept only strings
        from core import lesson_coverage_safety as coverage
        from core import lesson_outcome
        from core import lesson_coverage_choice as choice
        for row in rows:
            if choice.offered(user, row):
                row["can_choose_coverage"] = True
            row["completion_state"] = await coverage.completion_state(db,user,row)
            row["outcome"] = lesson_outcome.outcome(row, row["completion_state"])  # FF-15-R010 slice 4: derived, no new writes
            condition = await coverage.status(db, user, row)
            if condition:
                row["completion_review"] = condition
        from core import lesson_allowance
        if _is_trainer(user) and lesson_allowance.on():
            await lesson_allowance.attach_trainer_uses(db, user, rows)
        return rows

    @router.get("/horses/{horse_id}/lesson-impact", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def horse_lesson_impact(horse_id: str, start: str, end: Optional[str] = None, user=Depends(get_current_user)):
        """FF-15-R006: the recorded lessons and training a horse is planned for in a day or period.

        Read only, behind TRAINING_FEATURES=lessons. A trainer sees their own
        and covered sessions, as on /lessons. It lists only what is recorded:
        a session with no horse yet cannot be found, and nothing here judges
        another horse suitable or changes any booking.
        """
        from datetime import date as _date, timedelta as _timedelta
        from core import training_features
        if not training_features.enabled(training_features.LESSONS):
            raise HTTPException(404, "Not found")
        # training:write can be delegated; only barn staff read the whole roster's sessions.
        barn_scope.require_barn_staff(user, "Permission denied")
        try:
            first = _date.fromisoformat(start)
            last = _date.fromisoformat(end) if end else first
        except (TypeError, ValueError):
            raise HTTPException(422, "start and end must be dates (YYYY-MM-DD).") from None
        if last < first or (last - first).days > 31:
            raise HTTPException(422, "Choose a period of one day up to 32 days.")
        if not isinstance(horse_id, str) or not horse_id or len(horse_id) > 100:
            raise HTTPException(422, "horse_id is required.")
        # The removed-custodian fence applies, as on every horse read here.
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0, "id": 1, "name": 1})
        if not horse:
            raise HTTPException(404, "Horse not found")
        from core import barn_clock
        zone = await barn_clock.barn_zone(db, resolve_barn_id(user))
        after = (last + _timedelta(days=1)).isoformat()
        uses = {"$or": [{"horse_id": horse_id}, {"substitute_horse_id": horse_id}]}
        # Stored times may be UTC ("Z"), offset or naive: read a day either side, then keep the barn's local days.
        lesson_q = barn_filter(user, {"$and": [uses, {"start_time": {"$gte": (first - _timedelta(days=1)).isoformat(),
                                                                     "$lt": (last + _timedelta(days=2)).isoformat()}}]})
        training_q = barn_filter(user, {"$and": [uses, {"date": {"$gte": first.isoformat(), "$lt": after}}]})
        if _is_trainer(user):
            ids = await _trainer_ids_for(user)  # own, plus the trainers they cover
            mine = {"$or": [{"trainer_id": {"$in": ids}}, {"trainer_user_id": {"$in": ids}}]}
            lesson_q["$and"].append(mine)
            training_q["$and"].append(mine)

        def _role(row):
            if row.get("substitute_horse_id") == horse_id:
                return "substitute"
            if row.get("substitute_horse_id"):
                return "replaced_by_substitute"
            return "planned"

        def _live(row):
            return not (row.get("cancelled") or row.get("status") == "cancelled" or row.get("completed"))

        def _local_day(value):
            if not isinstance(value, str) or len(value) < 10:
                return None
            try:
                moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return value[:10]
            return moment.astimezone(zone).date().isoformat() if moment.tzinfo else value[:10]

        def _in_period(row):
            day = _local_day(row.get("start_time"))
            return day is not None and first.isoformat() <= day <= last.isoformat()

        def _rider(row):
            return row.get("substitute_rider_id") or row.get("rider_id")

        lessons = await db.lessons.find(lesson_q, {"_id": 0}).sort([("start_time", 1), ("id", 1)]).to_list(500)
        training = await db.training.find(training_q, {"_id": 0}).sort([("date", 1), ("id", 1)]).to_list(500)
        lessons = [l for l in lessons if _live(l) and _in_period(l)]
        riders = {r["id"]: r.get("full_name") for r in await db.riders.find(
            barn_filter(user, {"id": {"$in": sorted({_rider(l) for l in lessons if _rider(l)})}}),
            {"_id": 0, "id": 1, "full_name": 1}).to_list(500)}
        return {
            "horse": {"id": horse["id"], "name": horse.get("name")},
            "period": {"start": first.isoformat(), "end": last.isoformat()},
            "lessons": [{"id": l.get("id"), "start_time": l.get("start_time"), "duration_min": l.get("duration_min"),
                         "rider_name": riders.get(_rider(l)), "trainer_name": l.get("trainer_name"),
                         "horse_role": _role(l), "local_day": _local_day(l.get("start_time"))} for l in lessons],
            "training": [{"id": t.get("id"), "date": t.get("date"), "discipline": t.get("discipline"),
                          "trainer_name": t.get("trainer_name"), "horse_role": _role(t)} for t in training if _live(t)],
            "barn_timezone": str(zone),
            "limits": ["Only sessions with this horse recorded are listed; a session with no horse yet cannot be found.",
                       "Standing weekly commitments are not recorded yet, so future weeks may hold more.",
                       "Choosing another horse is a person's judgement of suitability, and any approvals still apply."],
        }

    @router.post("/lessons/{lesson_id}/actuals", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def record_lesson_actuals(lesson_id: str, request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        """FF-15-R005: the horse actually used and the rider's attendance, recorded after the lesson.

        Behind TRAINING_FEATURES=lessons. The planned horse is never overwritten:
        the actual horse and attendance sit beside it, and every change keeps
        the previous value, who, when and why (a correction needs a reason).
        Each record names the start time it belongs to, so a rescheduled lesson
        starts fresh and the earlier occurrence stays in the history.
        Recording actuals never completes a lesson or moves a credit.
        """
        from core import training_features
        from core import training_events as te
        if not training_features.enabled(training_features.LESSONS):
            raise HTTPException(404, "Not found")
        barn_scope.require_barn_staff(user, "Permission denied")
        request_id = te.request_id_of(body.get("request_id"))
        attendance = body.get("attendance")
        if attendance not in LESSON_ATTENDANCE:
            raise HTTPException(422, "attendance must be attended, no_show, late_cancel or not_recorded.")
        actual_horse_id = body.get("actual_horse_id")
        reason = te._text(body.get("reason"), "reason", 500)
        lesson = await db.lessons.find_one(await _session_scope(user, lesson_id), {"_id": 0})
        if not lesson:
            raise HTTPException(404, "Lesson not found")
        history = lesson.get("actuals_history") or []
        entry_key = {"actual_horse_id": actual_horse_id, "attendance": attendance, "reason": reason}
        prior = next((h for h in history if h.get("request_id") == request_id), None)
        if prior:  # an exact replay returns before anything else is judged
            if {k: prior.get(k) for k in entry_key} != entry_key or prior.get("by_user_id") != user.get("id"):
                raise te._changed("request_id_reused", "This request id was already used for different actuals.")
            return _lesson_actuals_view(lesson)
        # Optional (CodeRabbit, 17 Nov, #1559): the start time the caller's form showed. A lesson moved since is refused,
        # so nothing is recorded against a time the person did not see. A caller that sends none is as before.
        seen_start = body.get("lesson_start_time")
        if seen_start is not None:
            if not isinstance(seen_start, str) or len(seen_start) > 64:
                raise HTTPException(422, "lesson_start_time must be the lesson's start time as shown.")
            if seen_start != lesson.get("start_time"):
                raise te._changed("start_changed", "This lesson's time changed since you opened it. Review it, then record again.")
        if actual_horse_id is not None:
            if not isinstance(actual_horse_id, str) or not actual_horse_id or len(actual_horse_id) > 100:
                raise HTTPException(422, "actual_horse_id must be a horse id, or null when not known.")
            if attendance == "late_cancel":
                raise HTTPException(422, "A late cancellation has no actual horse.")
            if not await db.horses.find_one(horse_read_filter(user, {"id": actual_horse_id}), {"_id": 0, "id": 1}):
                raise HTTPException(422, "Choose a horse from this barn.")
        # #1780: the delegator's reach, for every horse the lesson names and the one recorded as ridden
        await lesson_reach.require(db, user, lesson, also=(actual_horse_id,))
        start_time = lesson.get("start_time")
        # Only actuals recorded for this start time are current; a reschedule begins a fresh record.
        current_entries = [h for h in history if h.get("lesson_start_time") == start_time]
        is_correction = bool(current_entries)
        cancelled = lesson.get("cancelled") or lesson.get("status") == "cancelled"
        if cancelled and not is_correction:
            raise te._changed("lesson_cancelled", "A cancelled lesson has no actual horse or attendance.")
        try:
            started = datetime.fromisoformat(str(start_time).replace("Z", "+00:00"))
        except ValueError:
            raise te._changed("start_unknown", "This lesson's start time cannot be read, so nothing actual can be recorded.") from None
        now = datetime.now(timezone.utc)
        if not started.tzinfo:  # a naive time is the barn's wall clock
            from core import barn_clock
            started = started.replace(tzinfo=await barn_clock.barn_zone(db, lesson["barn_id"]))
        # A family's late cancel can be cleared at once: "not recorded" claims nothing about a lesson that won't happen.
        clearing = lesson.get("cancel_late") is True and attendance == "not_recorded" and actual_horse_id is None
        if started > now and attendance != "late_cancel" and not clearing:
            raise te._changed("not_yet", "This lesson has not started yet, so nothing actual is known.")
        current = {"actual_horse_id": lesson.get("actual_horse_id"), "attendance": lesson.get("attendance")} if is_correction else None
        if is_correction and {"actual_horse_id": actual_horse_id, "attendance": attendance} == current:
            raise te._changed("no_change", "Those are already the recorded actuals.")
        if is_correction and not reason:
            raise HTTPException(422, "Give a reason for changing the recorded actuals.")
        entry = {"request_id": request_id, **entry_key, "previous": current, "lesson_start_time": start_time,
                 "by_user_id": user.get("id"), "at": now.isoformat()}
        match = {"id": lesson["id"], "barn_id": lesson["barn_id"],
                 **{k: lesson[k] if k in lesson else {"$exists": False} for k in ("updated_at", "start_time", "actual_horse_id", "attendance")}}
        result = await db.lessons.update_one(match, proven_update({
            "$set": {"actual_horse_id": actual_horse_id, "attendance": attendance, "updated_at": now.isoformat()},
            "$push": {"actuals_history": {"$each": [entry], "$slice": -50}}}))
        if result.modified_count != 1:
            raise te._changed("lesson_changed", "This lesson changed. Review it again.")
        await audit.record(action="lesson.actuals_recorded", user=user, request=request, resource_type="lesson", resource_id=lesson["id"],
                           outcome="success", status_code=200,
                           metadata={"attendance": attendance, "actual_horse_id": actual_horse_id, "correction": is_correction})
        return _lesson_actuals_view(await db.lessons.find_one({"id": lesson["id"], "barn_id": lesson["barn_id"]}, {"_id": 0}))

    async def _lesson_over(doc) -> bool:
        """The lesson has ended (its start plus its length is past): a record of what happened, which an overlap only
        warns of. A start that cannot be read is never over."""
        from core import lesson_leases
        at = await lesson_leases.start_at(db, doc.get("start_time"), doc.get("barn_id"))
        return at is not None and at + timedelta(minutes=doc.get("duration_min") or 60) <= datetime.now(timezone.utc)

    def _busy_wording(entry):
        """What the subject is already booked for, by kind (schedule_participant_availability.KIND), naming no one."""
        kinds = {"lesson": "a lesson", "training_session": "a training session", "planned_ride": "a planned ride"}
        named = [kinds[k] for k in entry.get("with", []) if k in kinds] or ["a lesson"]
        return f"The {entry['subject']} already has {' and '.join(named)} at this time."

    async def _insert_lesson_in_session(user, doc, session, *, refuse_overlaps=False, allow_trainer_overlap=False,
                                        group_join=False):
        """FF-15-R010 slice 3a: the lesson insert, inside the caller's snapshot transaction, fenced against a safety
        stop raised on its rider or horse. Returns the lesson's overlaps (schedule_fences.lesson_overlaps); with
        ``refuse_overlaps`` (an approved lesson request, lead ruling 3 Nov) a recorded trainer, rider or horse
        overlap refuses the lesson (409 trainer_busy / rider_busy / horse_busy), and "unknown" is returned as a
        warning, as a reschedule treats it (founder 2026-10-31T13:33Z). Without it, only a planned ride on the horse
        refuses (409 horse_busy, ``with: ["planned_ride"]``). ``allow_trainer_overlap`` (a calendar import, founder
        FQ-C2 C2-2, 18 Nov 2026: a group lesson imports every rider) leaves the trainer's clash out of what
        ``refuse_overlaps`` refuses when it is a group lesson (_trainer_clash_is_a_group_lesson); the rider's and
        horse's still refuse, and it is still reported in the overlaps.

        The stop check before it reads committed stops; a stop raised after that read would not otherwise stop the
        insert. Both bump the subject's fence (schedule_fences.prepare_subject_fences, which the caller runs before the
        transaction), so the active-stop check here, inside the transaction, cannot be raced. The lessons and
        safety_stops collections must exist before the transaction starts."""
        from core.quick_add_commands import insert_record as insert_quick_record
        from core import schedule_fences
        subjects = schedule_fences.lesson_subjects(doc)
        await schedule_fences.bump_subject_fences(db, user, subjects, session)
        stopped = await db.safety_stops.find_one(
            barn_filter(user, {"subject_id": {"$in": [subject_id for collection, subject_id in subjects
                                                      if collection in ("riders", "horses")]},
                               "status": {"$in": SAFETY_STOP_ACTIVE}}),
            {"_id": 0, "id": 1}, session=session)
        if stopped:
            raise HTTPException(409, "Safety Stop blocks lesson/training participation")
        from core.schedule_participant_availability import group_lesson_rows_filter
        overlap_options = {"lesson_filter": group_lesson_rows_filter()} if group_join else {}
        overlaps = await schedule_fences.lesson_overlaps(db, user, doc, session, **overlap_options)
        busy = [entry for entry in overlaps if entry["state"] == "recorded_conflict"]
        refused = []
        for entry in busy:
            if entry["subject"] == "trainer":
                if group_join:
                    if await _trainer_clash_is_same_group(user, doc, entry, session):
                        continue
                elif allow_trainer_overlap and await _trainer_clash_is_a_group_lesson(user, doc, entry, session):
                    continue
            refused.append(entry)
        if refuse_overlaps and refused:
            raise HTTPException(409, {"code": f"{refused[0]['subject']}_busy", "overlaps": overlaps,
                                      "message": f"{_busy_wording(refused[0])} Choose another time or decline."})
        # Lead ruling 3 Nov: a lessee's planned ride holds the horse even against the trainer's own booking, which only
        # warns of its other overlaps. The ride's rider, time and note are never given. A lesson already over is a
        # record of what happened, so it only warns; one still running could overlap a ride still to come.
        ridden = [entry for entry in busy if entry["subject"] == "horse" and "planned_ride" in entry.get("with", [])]
        if ridden and not await _lesson_over(doc):
            raise HTTPException(409, {"code": "horse_busy", "with": ["planned_ride"],
                                      "message": "The horse has a planned ride at this time. Choose another time or horse."})
        await insert_quick_record(db,"lessons",doc,session=session)
        return overlaps

    async def _trainer_clash_is_a_group_lesson(user, doc, entry, session) -> bool:
        """For ``allow_trainer_overlap`` (founder FQ-C2 C2-2): the trainer's recorded clash is a group lesson only when it
        is solely with lessons at this barn. A clash with any other kind, or the trainer teaching at another barn then
        (core/trainer_elsewhere; this barn's check names that only as "a lesson"), still refuses, and so does an
        elsewhere read that is incomplete or can't be read. Inside the booking's transaction, as the check it narrows."""
        if entry.get("with") != ["lesson"]:
            return False
        from pymongo.errors import PyMongoError
        from core import schedule_fences, trainer_elsewhere
        from core.barn_clock import barn_zone
        from core.schedule_participant_availability import effective_participants
        try:
            trainer = effective_participants(doc).get("trainer")
            span = schedule_fences.window(doc.get("start_time"), doc.get("duration_min"),
                                          await barn_zone(db, resolve_barn_id(user)))
            if not trainer or span is None:
                return False
            start = datetime.fromisoformat(span["start_at"])
            end = start + timedelta(minutes=span["minutes"])
            away = await trainer_elsewhere.read(db, [trainer], resolve_barn_id(user),
                                                *trainer_elsewhere.days_around(start, end), session=session)
        except PyMongoError:
            raise   # the transaction retries or is not confirmed, as the overlap read does
        except Exception:   # noqa: BLE001 - unreadable is never a group lesson
            logger.exception("lesson %s: the trainer's other barns could not be read; the clash is refused", doc.get("id"))
            return False
        return not trainer_elsewhere.busy(away, trainer, start, end, {span["date"], span["end_date"]})

    async def _trainer_clash_is_same_group(user, doc, entry, session) -> bool:
        """A join shares only its exact group/date/span, with every overlap read in the booking transaction.

        The calendar-import permission is deliberately broader. Unknown data,
        truncated reads, another group, private lessons and teaching elsewhere
        never qualify for the join's exception. Rider and horse conflicts are
        still refused by the ordinary participant check.
        """
        from core import schedule_fences
        from core.barn_clock import barn_zone
        from core.schedule_participant_availability import (effective_participants, group_lesson_rows_filter,
                                                               _aware, _inactive, _row_time)
        if not isinstance(doc.get("group_opening_id"), str) or not isinstance(doc.get("group_date"), str):
            return False
        if not await _trainer_clash_is_a_group_lesson(user, doc, entry, session):
            return False
        zone = await barn_zone(db, resolve_barn_id(user))
        span = schedule_fences.window(doc.get("start_time"), doc.get("duration_min"), zone)
        trainer = effective_participants(doc).get("trainer")
        if span is None or not trainer or doc["group_date"] != span["date"]:
            return False
        start = datetime.fromisoformat(span["start_at"])
        end = start + timedelta(minutes=span["minutes"])
        low = (date.fromisoformat(span["date"]) - timedelta(days=1)).isoformat()
        high = (date.fromisoformat(span["end_date"]) + timedelta(days=2)).isoformat()
        rows = await db.lessons.find(barn_filter(user, {**group_lesson_rows_filter(), "$and": [
            {"$or": [{key: trainer} for key in ("trainer_id", "trainer_user_id", "substitute_trainer_id")]},
            {"$or": [{"start_time": {"$gte": low, "$lt": high}},
                     {"start_time": {"$not": {"$regex": r"^\d{4}-\d{2}-\d{2}"}}}]}]}),
            {"_id": 0, "id": 1, "group_opening_id": 1, "group_date": 1, "start_time": 1, "duration_min": 1,
             "trainer_id": 1, "trainer_user_id": 1, "substitute_trainer_id": 1,
             "status": 1, "cancelled": 1, "completed": 1}, session=session).limit(501).to_list(501)
        if len(rows) > 500:
            return False
        found = False
        for row in rows:
            if row.get("id") == doc.get("id") or _inactive(row) or effective_participants(row).get("trainer") != trainer:
                continue
            known_start = _aware(row.get("start_time"))
            if known_start is not None and known_start >= end:
                continue  # A later start cannot overlap, regardless of an unreadable duration.
            if "duration_min" not in row:
                return False  # A legacy default cannot establish an exact recorded group span.
            try:
                other = _row_time("lessons", row, zone).get("window")
            except (TypeError, ValueError, OverflowError):
                return False
            if other is None:
                return False
            at, other_end = other
            if at >= end or start >= other_end:
                continue
            if (row.get("group_opening_id") != doc["group_opening_id"] or row.get("group_date") != doc["group_date"]
                    or at != start or other_end != end):
                return False
            found = True
        return found

    async def _insert_lesson_fenced(user, doc, also=None, refuse_overlaps=False, allow_trainer_overlap=False,
                                    before=None, group_join=False):
        """A lesson insert in its own snapshot transaction (_insert_lesson_in_session). ``also(session, doc)``, when
        given, is the caller's own write in that same transaction (an approved lesson request settling, slice 3b): a
        refusal there leaves no lesson. Returns (the lesson's overlaps, what ``also`` returns)."""
        from core import schedule_fences

        async def apply(session):
            if before is not None:
                from core.lesson_booking_writer import BookingReplay
                replay = await before(session, doc)
                if isinstance(replay, BookingReplay):
                    return [], replay
            overlaps = await _insert_lesson_in_session(user, doc, session, refuse_overlaps=refuse_overlaps,
                                                       allow_trainer_overlap=allow_trainer_overlap, group_join=group_join)
            return overlaps, (await also(session, doc) if also else None)

        return await _lesson_transaction(user, schedule_fences.lesson_subjects(doc), apply,
                                         unconfirmed="Lesson not confirmed. Refresh the lessons list before booking it again.")

    async def _fenced_stop_check(user, subjects, subject_ids, session):
        """Inside a booking's transaction: bump its subjects' fences, then refuse an active safety stop on these riders
        or horses (a stop bumps the same fences, so one raised after the checks before the transaction is seen)."""
        from core import schedule_fences
        await schedule_fences.bump_subject_fences(db, user, subjects, session)
        if subject_ids and await db.safety_stops.find_one(
                barn_filter(user, {"subject_id": {"$in": subject_ids}, "status": {"$in": SAFETY_STOP_ACTIVE}}),
                {"_id": 0, "id": 1}, session=session):
            raise HTTPException(409, "Safety Stop blocks lesson/training participation")

    async def _lesson_transaction(user, subjects, apply, *, unconfirmed):
        """``apply(session)`` in one snapshot transaction on these subjects' fences (core/schedule_fences), seeded here
        and bumped by ``apply``. A transaction that cannot be confirmed is 503 ``unconfirmed``."""
        from pymongo.errors import CollectionInvalid, OperationFailure, PyMongoError
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern
        try:
            for name in ("lessons", "training", "safety_stops"):  # none can be created in the txn
                try:
                    await db.create_collection(name, check_exists=False)
                except CollectionInvalid:
                    pass
                except OperationFailure as error:
                    if error.code != 48:
                        raise
            from core import schedule_fences
            await schedule_fences.prepare_subject_fences(db, user, subjects)
            async with await db.client.start_session() as session:
                return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                                      write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
        except PyMongoError:
            raise HTTPException(503, unconfirmed) from None

    async def _book_lesson(fields: Dict[str, Any], request: Request, user, also, *, allow_trainer_overlap=False,
                            before=None, group_join=False):
        """FF-15-R010 slice 3b: book a lesson from ``fields`` (a POST /lessons body) on create_lesson's own checks and
        fenced insert, with ``also(session, doc)`` committed in the same transaction. The one path an approved lesson
        request books by (core/lesson_booking_writer.py), which never sets ``allow_trainer_overlap``; a calendar import
        sets it (founder FQ-C2 C2-2)."""
        from pydantic import ValidationError
        from core import refusal_detail
        from core.lesson_booking_writer import BookingReplay
        if group_join:
            from core import training_features
            if not (training_features.enabled(training_features.LESSONS)
                    and training_features.enabled(training_features.GROUP_LESSONS)):
                raise HTTPException(404, "Not found")
            if before is None:
                raise HTTPException(503, "Group lesson booking is unavailable.")
        try:
            body = LessonIn(**fields)
        except ValidationError as error:
            raise HTTPException(422, refusal_detail.detail(error.errors())) from None
        doc = await _prepare_lesson(body, request, user)
        overlaps, result = await _insert_lesson_fenced(user, doc, also=also, refuse_overlaps=True,
                                                       allow_trainer_overlap=allow_trainer_overlap,
                                                       before=before, group_join=group_join)
        if isinstance(result, BookingReplay):
            return {**clean(result.lesson), "overlaps": []}, result.result
        from core import lesson_notices
        await lesson_notices.deliver_safely(db, doc["id"], doc.get("barn_id"))
        return {**clean(doc), "overlaps": overlaps}, result

    from core import lesson_booking_writer
    lesson_booking_writer.attach(router, _book_lesson)

    @router.post("/lessons", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def create_lesson(body: LessonIn, request: Request, user=Depends(get_current_user)):
        from core.delegation import ReachUnchecked
        from core.quick_add_commands import refusal_writes_nothing
        # its checks, then one transaction that a refusal aborts; a reach the store couldn't check is read before both
        async with refusal_writes_nothing(also=(ReachUnchecked,)):
            doc = await _prepare_lesson(body, request, user, reach=True)
            overlaps, _ = await _insert_lesson_fenced(user, doc)
        # The insert has committed. A direct booking is the one way to make a lesson that kept no record of who made
        # it; an approved request, a group join and a calendar import keep their own. So management can read it where
        # it reads the rest of the audit trail.
        await audit.record(action="lesson.created", user=user, request=request, resource_type="lesson",
                           resource_id=doc["id"], outcome="success", status_code=200,
                           metadata={"rider_id": doc.get("rider_id"), "trainer_id": doc.get("trainer_id")})
        from core import lesson_notices
        await lesson_notices.deliver_safely(db, doc["id"], doc.get("barn_id"))
        # A trainer's own booking is deliberate (lead ruling 3 Nov): overlaps are reported for a warning, not refused,
        # except a lessee's planned ride on the horse (horse_busy, _insert_lesson_in_session).
        return {**clean(doc), "overlaps": overlaps}

    @router.post("/lessons/allowance-preview", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def preview_lesson_allowance(body: LessonIn, request: Request, response: Response, user=Depends(get_current_user)):
        from core import lesson_allowance, training_features

        if not (training_features.enabled(training_features.LESSON_EXTRAS) and lesson_allowance.on()):
            raise HTTPException(404, "Not found")
        response.headers.update({"Cache-Control": "private, no-store", "Vary": "Authorization, X-Active-Barn"})
        draft = await _validated_lesson_draft(body, request, user, reach=True, action="lesson.allowance_preview")
        if not draft.get("trainer_id"):
            return {"allowance_preview": None}
        candidate = {
            "trainer_user_id": draft["trainer_id"], "rider_id": draft["rider_id"],
            "student_profile_id": draft.get("student_profile_id"), "start_time": draft["start_time"],
        }
        estimate = await lesson_allowance.booking_preview(db, user, candidate, reads={})
        if estimate is None:
            return {"allowance_preview": None}
        # Staff scheduling needs the disposition of this draft. Shared allowance quantities stay with their own reader.
        status = estimate.get("status")
        return {"allowance_preview": {"status": status if status in ("available", "exhausted") else "unavailable"}}

    async def _prepare_lesson(body: LessonIn, request: Request, user, *, reach: bool = False) -> Dict[str, Any]:
        doc = await _validated_lesson_draft(body, request, user, reach=reach, action="lesson.create")
        from core import lesson_notices
        if lesson_notices.on():  # C52: owed with the insert (TRAINING_FEATURES=lesson_notices)
            doc["notice_outbox"] = [lesson_notices.entry("booked", doc["id"], user.get("id"))]
        return doc

    async def _validated_lesson_draft(body: LessonIn, request: Request, user, *, reach: bool, action: str) -> Dict[str, Any]:
        """create_lesson's checks: the rider and horse records, safety stops, the trainer, and the guardian gate.
        Returns the lesson to insert; nothing is written here. ``reach``: the booking is the writer's own, under
        training:write (POST /lessons), so a delegate's reach is asked (#1780). A group join books as the family and an
        approved request or an import as staff who hold training:write by role, so they don't pass it."""
        # #1736: the lesson's own tie to a student profile is barn management's to write, to a current profile in this
        # barn. First, so a writer who may not tie is refused before any other check reads anything.
        from core import student_profile_ties
        tie = await student_profile_ties.check(db, user, body.student_profile_id, record="lesson")
        doc = body.model_dump()
        doc["student_profile_id"] = tie   # as checked: without surrounding spaces, or None
        # Best-effort name resolution so list views render without an extra
        # lookup hop. Missing references are tolerated (operationally a
        # rider record may be added later, after the lesson is sketched in).
        # Phase 4B-3: all enrichment lookups are barn-scoped so a cross-barn id
        # resolves to None (no cross-barn name leak); RF9 now requires stable
        # same-barn references for lesson creates.
        rider = await db.riders.find_one(barn_filter(user, {"id": body.rider_id}), {"_id": 0})
        if not rider:
            raise HTTPException(404, "Rider not found")
        doc["rider_name"] = rider["full_name"] if rider else None
        if body.horse_id:
            horse = await db.horses.find_one(
                horse_read_filter(user, {"id": body.horse_id}),
                {"_id": 0, "id": 1, "name": 1, "safety_stop_active": 1, "suitability_status": 1},
            )
            if not horse:
                raise HTTPException(404, "Horse not found")
            doc["horse_name"] = horse["name"] if horse else None
        else:
            horse = None
        if reach:   # #1780: the delegator's reach, for the horse or, with none, a source that holds it now
            await lesson_reach.require(db, user, {"horse_id": body.horse_id})
        await _enforce_safety_stop(
            user=user,
            horse=horse,
            rider=rider,
            requested_safety_stop=body.safety_stop,
            requested_suitability_status=body.suitability_status,
        )
        from core import lesson_leases
        await lesson_leases.check(db, rider=rider, horse_id=body.horse_id, start_time=body.start_time)  # C68
        await _stamp_trainer_identity(db, user, doc)
        # Who made this lesson: the signed-in person whose act builds the row. Every lesson is built here (a direct
        # booking, an approved request, a group join, a calendar import), so every new lesson keeps its maker. The
        # trainer above is who teaches it, which is not always who made it (founder SC-3t, 28 Nov 2026).
        doc.update({"id": new_id(), "created_at": _iso(_now_utc()), "created_by_user_id": user.get("id")})
        stamp_barn(user, doc)
        students = await _students_for_subjects(
            user=user,
            student_profile_id=tie,
            rider=rider,
        )
        guard_scope = _guarded_scope_reference(
            WORKFLOW_LESSON_READY,
            students,
            body.guardian_guard_scope_reference,
            f"lesson:{doc['id']}",
        )
        gate = await _enforce_guarded_students(
            students=students,
            workflow=WORKFLOW_LESSON_READY,
            scope_reference=guard_scope,
            policy_version="lesson-ready-v1",
            expected_state_token=body.guardian_state_token,
            action=action,
            request=request,
            user=user,
        )
        doc["guardian_guard_scope_reference"] = guard_scope
        doc["guardian_guard_policy_version"] = "lesson-ready-v1"
        doc["guardian_guard_state_token"] = gate.get("state_token")
        return doc

    @router.post("/lessons/{lesson_id}/cancel", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def cancel_lesson(lesson_id: str, body: LessonCancelIn, user=Depends(get_current_user)):
        scope = await _session_scope(user, lesson_id)
        existing = await db.lessons.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Lesson not found")
        await lesson_reach.require(db, user, existing)   # #1780: the delegator's reach, for every horse the lesson names
        from core.finance_editor_commands import assert_source_record
        assert_source_record("lessons", existing)
        from core import lesson_op_identity as op_identity
        op = op_identity.request_of("cancel", lesson_id, body)
        cancelled = bool(existing.get("cancelled") or existing.get("status") == "cancelled")
        from core import lesson_group_vacancies, lesson_notices
        if op_identity.replayed(existing, "cancel", op, user, outcome_holds=cancelled):
            await lesson_notices.deliver_safely(db, lesson_id, existing.get("barn_id"))  # a retry sends what is still owed
            await lesson_group_vacancies.reconcile_safely(db, existing, router)
            return clean(existing)
        if cancelled:
            raise HTTPException(409, "Lesson is already cancelled")
        if (lesson_group_vacancies.available() and lesson_group_vacancies.is_group(existing)
                and (existing.get("completed") or existing.get("status") == "completed")):
            raise HTTPException(409, "This group lesson is already recorded as completed.")
        now = _iso(_now_utc())
        cancelled_at = body.cancelled_at or now
        updates = {
            "status": "cancelled",
            "cancelled": True,
            "cancelled_at": cancelled_at,
            "cancelled_by_user_id": user["id"],
            "cancel_reason": body.reason[:500],
            "cancel_request": op_identity.stamp(op, user) or None,
            "updated_at": now,
        }
        match = {**scope, **{key: existing[key] if key in existing else {"$exists": False} for key in op_identity.CANCEL_FENCE}}

        async def apply(session=None):
            fields = dict(updates)
            if session is not None and await lesson_group_vacancies.fence_existing(db, existing, session):
                fields.update(lesson_group_vacancies.mark(existing))
            txn = {"session": session} if session is not None else {}
            changed = await db.lessons.update_one(match, proven_update(
                lesson_notices.with_owed({"$set": fields}, "cancelled", lesson_id, user["id"])), **txn)
            if changed.matched_count != 1:
                raise HTTPException(409, "This session changed. Review the current record before another action.")
            await _record_lesson_training_event("lessons", lesson_id, "lesson.cancelled", user,
                                               {"reason": body.reason[:500], "cancelled_at": cancelled_at}, **txn)

        if lesson_group_vacancies.mark(existing):
            await lesson_group_vacancies.transaction(db, apply)
        else:
            await apply()
        await lesson_notices.deliver_safely(db, lesson_id, existing.get("barn_id"))
        await lesson_group_vacancies.reconcile_safely(db, existing, router)
        return clean(await db.lessons.find_one(scope, {"_id": 0}))

    async def _raise_stop_fenced(user, scope, lesson, subject, subject_id, stop, reason, now):
        """FF-15-R010 slice 1: a stop joins the subject revision fence lesson completion uses, in one transaction.

        Completion bumps lesson_completion_authority_revision on the rider and horse rows in its snapshot
        transaction (core.lesson_coverage_safety). Bumping the same row here makes a completion and a stop on one
        subject conflict, so one retries and sees the other: a lesson is never completed (and its credit drawn)
        after a stop was raised, nor cancelled by a stop after it was completed. Two stops on one subject conflict
        the same way, so the active-stop check below cannot be raced. The lesson is cancelled only while it is
        neither completed nor cancelled."""
        from pymongo.errors import CollectionInvalid, OperationFailure, PyMongoError
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern
        from core import lesson_group_vacancies, lesson_notices
        collection = "horses" if subject == "horse" else "riders"
        try:
            for name in ("safety_stops", "lessons", "lesson_training_events", collection):  # none can be created in the txn
                try:
                    await db.create_collection(name, check_exists=False)
                except CollectionInvalid:
                    pass
                except OperationFailure as error:
                    if error.code != 48:
                        raise
            from core import schedule_fences
            await schedule_fences.prepare_subject_fences(db, user, [(collection, subject_id)])

            async def apply(session):
                await schedule_fences.bump_subject_fences(db, user, [(collection, subject_id)], session)  # a lesson booked meanwhile (3a)
                # A subject not in this barn (a horse moved away, FD-48/50, or a removed rider record) has no row to
                # fence on; completion refuses such a lesson too, so there is no race to close, and the stop is still
                # raised and the lesson still ends. (Narrow: a horse moved back into this barn during this transaction
                # could let another of its lessons complete alongside the stop; the same lesson is still safe.)
                await db[collection].update_one(barn_filter(user, {"id": subject_id}),
                                                {"$inc": {"lesson_completion_authority_revision": 1}}, session=session)
                already = await db.safety_stops.find_one(
                    barn_filter(user, {"subject_id": subject_id, "status": {"$in": SAFETY_STOP_ACTIVE}}),
                    {"_id": 0, "id": 1}, session=session)
                if already:
                    raise HTTPException(409, f"A safety stop is already active for this {subject}")
                await db.safety_stops.insert_one(dict(stop), session=session)
                active_lesson = {**scope, "completed": {"$ne": True}, "cancelled": {"$ne": True}, "status": {"$ne": "cancelled"}}
                vacancy = {}
                if lesson_group_vacancies.mark(lesson):
                    current = await db.lessons.find_one(active_lesson, session=session)
                    if current and lesson_group_vacancies.is_group(current) and await lesson_group_vacancies.fence_existing(db, current, session):
                        vacancy = lesson_group_vacancies.mark(current)
                await db.lessons.update_one(
                    active_lesson,
                    lesson_notices.with_owed({"$set": {"status": "cancelled", "cancelled": True, "cancelled_at": now,
                              "cancelled_by_user_id": user["id"], "cancel_reason": f"Safety stop: {reason[:480]}",
                              "safety_stop": True, "safety_stop_id": stop["id"], "updated_at": now,
                              **vacancy}},
                                             "stopped", stop["id"], user["id"]),
                    session=session)
                # The training event commits with the stop, so a stop never lacks it (as completion records its own).
                await db.lesson_training_events.insert_one({
                    "id": new_id(), "barn_id": user.get("barn_id") or "primary", "collection": "lessons",
                    "record_id": stop["lesson_id"], "event_type": "lesson.safety_stop",
                    "metadata": {"safety_stop_id": stop["id"], "subject_type": subject, "subject_id": subject_id,
                                 "reason": reason[:500]},
                    "created_at": now, "created_by_user_id": user["id"]}, session=session)

            async with await db.client.start_session() as session:
                await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                               write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
        except HTTPException:
            raise
        except PyMongoError:
            raise HTTPException(503, "Safety stop not confirmed. Refresh the lesson and the stop list before trying again.") from None

    @router.post(
        "/lessons/{lesson_id}/safety-stop",
        dependencies=[Depends(require_capability("safety_stop:raise", get_current_user))],
    )
    async def raise_safety_stop(lesson_id: str, body: SafetyStopIn, request: Request, user=Depends(get_current_user)):
        """G1 A16 (V5F-073). The lesson itself ends now (cancelled with the
        stop as its reason) and the subject is blocked from later lessons and
        training by the existing enforcement, which reads `safety_stops`."""
        # Not `_session_scope`: a safety stop is raised by whoever sees the
        # danger, on any lesson in the barn, with or without cover.
        scope = barn_filter(user, {"id": lesson_id})
        lesson = await db.lessons.find_one(scope, {"_id": 0})
        if not lesson:
            raise HTTPException(404, "Lesson not found")
        subject = (body.subject or "").strip().lower()
        if subject not in {"horse", "rider"}:
            raise HTTPException(422, "Subject must be the lesson's horse or rider")
        reason = (body.reason or "").strip()
        if not reason:
            raise HTTPException(422, "A reason is required to raise a safety stop")
        subject_id = lesson.get(f"{subject}_id")
        if not subject_id:
            raise HTTPException(409, f"This lesson has no {subject} to stop")
        now = _iso(_now_utc())
        stop = {
            "id": new_id(),
            "subject_type": subject,
            "subject_id": subject_id,
            "subject_name": lesson.get(f"{subject}_name"),
            "lesson_id": lesson_id,
            "reason": reason[:500],
            "status": "active",
            "raised_by_user_id": user["id"],
            "raised_by_name": user.get("full_name"),
            "raised_at": now,
        }
        stamp_barn(user, stop)
        from core import lesson_group_vacancies, lesson_notices
        if lesson_notices.on():  # C52: barn management is told of every stop raised
            stop[lesson_notices.STOP_OWED] = True
        await _raise_stop_fenced(user, scope, lesson, subject, subject_id, stop, reason, now)  # records its training event too
        await audit.record(
            action="safety_stop.raised", user=user, request=request,
            resource_type="safety_stop", resource_id=stop["id"], outcome="success", status_code=200,
            metadata={"subject_type": subject, "subject_id": subject_id, "lesson_id": lesson_id}, _db=db,
        )
        await lesson_notices.deliver_safely(db, lesson_id, stop.get("barn_id"))
        try:
            await lesson_notices.deliver_stop(db, stop["id"], stop.get("barn_id"))
        except Exception:
            logger.exception("safety stop %s: management notices not delivered; they stay owed", stop["id"])
        await lesson_group_vacancies.reconcile_safely(db, lesson, router)
        return clean({k: v for k, v in stop.items() if k != lesson_notices.STOP_OWED})

    @router.get(
        "/safety-stops",
        dependencies=[Depends(require_capability("training:read", get_current_user))],
    )
    async def list_safety_stops(status: str = "active", user=Depends(get_current_user)):
        # FD-2026-10-02-43 item 2: the list names stopped riders (who may be
        # minors) and why. Barn management and trainers only.
        barn_scope.require_barn_lead(user)
        extra = {"status": {"$in": SAFETY_STOP_ACTIVE}} if status == "active" else {}
        return await list_collection("safety_stops", barn_filter(user, extra), sort_field="raised_at")

    async def _record_stop_reasons(user, row):
        """Which of a record's own marks a booking refuses, each field read by the booking's own check
        (_enforce_safety_stop) with no id, so no stop row is read: marked_stopped, suitability_<value>,
        status_unreadable."""
        reasons = []
        for field in ("safety_stop_active", "suitability_status"):
            try:
                await _enforce_safety_stop(user=user, horse={field: row.get(field)})
            except HTTPException as refused:
                if str(refused.detail).startswith("Safety status is unavailable"):
                    reasons += [] if "status_unreadable" in reasons else ["status_unreadable"]
                elif field == "safety_stop_active":
                    reasons.append("marked_stopped")
                else:
                    reasons.append("suitability_" + row[field].strip().lower())
        return reasons

    @router.get(
        "/safety-stops/record-flags",
        dependencies=[Depends(require_capability("training:read", get_current_user))],
    )
    async def list_safety_stop_record_flags(user=Depends(get_current_user)):
        """Lead, 19 Nov 2026 (after #1575): the horses and riders whose own record stops a booking (a stop flag, a
        blocked / not_suitable / safety_stop suitability, or marks that can't be read), shown with the barn's stops.
        No screen sets these (imports and older rows do), and a staff move's "Check the stop" warning points here.
        For the same people as the stops list; reason codes only, at most RECORD_FLAGS_MAX of each kind."""
        barn_scope.require_barn_lead(user)
        # A query's $type also matches an array's elements, so an array ([false], ["suitable"]) slips past the "not a
        # bool / string" clauses; the booking check refuses one as unreadable, so arrays are matched as such (CodeRabbit).
        marked = {"$or": [
            {"safety_stop_active": True},
            {"safety_stop_active": {"$exists": True, "$not": {"$type": ["bool", "null"]}}},
            {"safety_stop_active": {"$type": "array"}},
            {"suitability_status": {"$regex": r"^\s*(blocked|not_suitable|safety_stop)\s*$", "$options": "i"}},
            {"suitability_status": {"$exists": True, "$not": {"$type": ["string", "null"]}}},
            {"suitability_status": {"$type": "array"}}]}
        fields = {"_id": 0, "id": 1, "name": 1, "full_name": 1, "safety_stop_active": 1, "suitability_status": 1}
        horses = await db.horses.find(horse_read_filter(user, marked), fields).sort(
            [("name", 1), ("id", 1)]).to_list(RECORD_FLAGS_MAX + 1)
        riders = await db.riders.find(barn_filter(user, {**marked, "deleted_at": {"$exists": False}}), fields).sort(
            [("full_name", 1), ("id", 1)]).to_list(RECORD_FLAGS_MAX + 1)
        flags = []
        for kind, rows in (("horse", horses), ("rider", riders)):
            for row in rows[:RECORD_FLAGS_MAX]:   # the query selects only records with at least one mark
                flags.append({"subject_type": kind, "subject_id": row["id"],
                              "subject_name": row.get("full_name") or row.get("name") or row["id"],
                              "reasons": await _record_stop_reasons(user, row)})
        return {"flags": flags, "truncated": len(horses) > RECORD_FLAGS_MAX or len(riders) > RECORD_FLAGS_MAX}

    @router.post(
        "/safety-stops/{stop_id}/lift",
        dependencies=[Depends(require_capability("safety_stop:lift", get_current_user))],
    )
    async def lift_safety_stop(stop_id: str, body: SafetyStopLiftIn, request: Request, user=Depends(get_current_user)):
        reason = (body.reason or "").strip()
        if not reason:
            raise HTTPException(422, "A reason is required to lift a safety stop")
        scope = barn_filter(user, {"id": stop_id})
        stop = await db.safety_stops.find_one(scope, {"_id": 0})
        if not stop:
            raise HTTPException(404, "Safety stop not found")
        if stop.get("status") not in SAFETY_STOP_ACTIVE:
            raise HTTPException(409, "This safety stop is not active")
        now = _iso(_now_utc())
        from core.finance_editor_commands import assert_source_record
        assert_source_record("safety_stops", stop)
        changed = await db.safety_stops.update_one({**scope, "status": stop["status"]}, {"$set": {
            "status": "lifted", "lifted_at": now, "lifted_by_user_id": user["id"],
            "lifted_by_name": user.get("full_name"), "lift_reason": reason[:500],
        }})
        if changed.matched_count != 1:
            raise HTTPException(409, "This safety stop changed; review its current state")
        await audit.record(
            action="safety_stop.lifted", user=user, request=request,
            resource_type="safety_stop", resource_id=stop_id, outcome="success", status_code=200,
            metadata={"subject_type": stop.get("subject_type"), "subject_id": stop.get("subject_id")}, _db=db,
        )
        return clean(await db.safety_stops.find_one(scope, {"_id": 0}))

    @router.post("/lessons/{lesson_id}/substitute", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def substitute_lesson(lesson_id: str, body: LessonSubstitutionIn, request: Request, user=Depends(get_current_user)):
        scope = await _session_scope(user, lesson_id)
        existing = await db.lessons.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Lesson not found")
        from core.finance_editor_commands import assert_source_record
        assert_source_record("lessons", existing)
        plan = await _substitution_plan(user, existing, body)
        effective_rider, effective_rider_id = plan["rider"], plan["rider"]["id"]
        students = await _students_for_subjects(
            user=user,
            student_profile_id=(existing.get("student_profile_id")
                                if effective_rider_id == existing.get("rider_id") else None),
            rider=effective_rider,
        )
        if not all(_current_participant_record(student) for student in students):
            raise HTTPException(404, "Rider not found")
        guard_scope = _guarded_scope_reference(
            WORKFLOW_LESSON_READY, students, body.guardian_guard_scope_reference,
            f"lesson:{lesson_id}:substitution",
        )
        gate = await _enforce_guarded_students(
            students=students, workflow=WORKFLOW_LESSON_READY,
            scope_reference=guard_scope, policy_version="lesson-ready-v1",
            expected_state_token=body.guardian_state_token,
            action="lesson.substitute", request=request, user=user,
        )
        now = _iso(_now_utc())
        updates = {
            "substitution_state": "substituted",
            "substitution_reason": body.reason[:500],
            "substituted_at": now,
            "substituted_by_user_id": user["id"],
            "updated_at": now,
            # Preserve the original assignment/guard separately from the
            # authority actually checked for this substitution transition.
            "substitution_guardian_guard_scope_reference": guard_scope,
            "substitution_guardian_guard_policy_version": "lesson-ready-v1",
            "substitution_guardian_guard_state_token": gate.get("state_token"),
            **plan["fields"],
        }
        # Bind the actual replacement snapshot as well as its timestamp;
        # clock precision alone cannot distinguish concurrent substitutions.
        source_fields = ("status", "cancelled", "completed", "updated_at", "start_time", "duration_min",
                         "rider_id", "horse_id", "trainer_id", "substitution_state", "substitute_rider_id",
                         "substitute_horse_id", "substitute_trainer_id", "substitution_reason", "substituted_at",
                         "substituted_by_user_id", "substitution_guardian_guard_state_token")
        from core import lesson_openings
        settle_waitlist = ("rider" in plan["changed"] and lesson_openings._group_on()
                           and isinstance(existing.get("group_opening_id"), str)
                           and isinstance(existing.get("group_date"), str))
        if settle_waitlist:
            source_fields += ("group_opening_id", "group_date")
        from core import schedule_fences

        async def apply(session):
            # As a booking: the subjects' fences, then the stop and overlap checks and the write in one snapshot
            # transaction, so a safety stop, a lesson booked or a planned ride made meanwhile on the new horse or rider
            # (the writers that take these fences) is seen, never raced. A training session and a lesson move take no
            # fence yet; the in-transaction read still sees one committed before it.
            await schedule_fences.bump_subject_fences(db, user, plan["subjects"], session)
            stopped = await db.safety_stops.find_one(
                barn_filter(user, {"subject_id": {"$in": [plan["rider"]["id"], *([plan["horse"]["id"]] if plan["horse"] else [])]},
                                   "status": {"$in": SAFETY_STOP_ACTIVE}}), {"_id": 0, "id": 1}, session=session)
            if stopped:
                raise HTTPException(409, "Safety Stop blocks lesson/training participation")
            overlaps = await _refuse_substitution_overlaps(user, existing, plan, session)
            changed = await db.lessons.update_one(
                {**scope, **{key: existing[key] if key in existing else {"$exists": False} for key in source_fields}},
                proven_update({"$set": updates}), session=session,
            )
            if changed.matched_count != 1:
                raise HTTPException(409, "This session changed. Review the current record before another action.")
            if settle_waitlist:
                from core import lesson_group_waitlist
                await lesson_group_waitlist.settle_booked(db, user, {**existing, **plan["fields"]},
                                                         session=session, request=request)
            return overlaps

        overlaps = await _lesson_transaction(user, plan["subjects"], apply,
                                             unconfirmed="Substitution not confirmed. Refresh the lesson before trying again.")
        await _record_lesson_training_event(
            "lessons",
            lesson_id,
            "lesson.substituted",
            user,
            {
                "reason": body.reason[:500],
                "substitute_trainer_id": body.substitute_trainer_id,
                "substitute_horse_id": body.substitute_horse_id,
                "substitute_rider_id": body.substitute_rider_id,
            },
        )
        lesson = clean(await db.lessons.find_one(scope, {"_id": 0}))
        return {**lesson, "overlaps": overlaps} if overlaps else lesson

    async def _substitution_plan(user, existing, body) -> Dict[str, Any]:
        """A substitution's own checks, which write nothing: the replacement records, a safety stop, the lease (C68)
        and, on a new horse or rider, its overlaps. The Lessons screen's command runs them before it is accepted
        (core/lesson_substitution_guard.py), so a refused substitution is a rejected command, never one left pending;
        the route runs them again, and the overlaps once more inside its transaction. The guardian gate, which
        records its decision, runs only in the route."""
        if existing.get("cancelled") or existing.get("status") == "cancelled":
            raise HTTPException(409, "Cancelled lessons cannot be substituted")
        substitute_horse = await _require_same_barn_horse(user, body.substitute_horse_id)
        # #1780: the delegator's reach, for every horse the lesson names and the one it would move to. Here, so the
        # Lessons screen's command is refused before it is accepted (core/lesson_substitution_guard.py).
        await lesson_reach.require(db, user, existing, also=((substitute_horse or {}).get("id"),))
        substitute_rider = await _require_same_barn_rider(user, body.substitute_rider_id)
        substitute_trainer = (
            await _require_same_barn_trainer(db, user, body.substitute_trainer_id)
            if body.substitute_trainer_id else None
        )
        # A substitution is a new participation decision. The original
        # rider's guardian evidence cannot authorize a replacement minor;
        # later horse/trainer changes must also recheck a retained substitute.
        effective_rider_id = (body.substitute_rider_id or existing.get("substitute_rider_id")
                              or existing.get("rider_id"))
        effective_rider = substitute_rider or await _require_same_barn_rider(user, effective_rider_id)
        if not effective_rider:
            raise HTTPException(409, "The current lesson participant needs review before substitution.")
        effective_horse_id = (body.substitute_horse_id or existing.get("substitute_horse_id")
                              or existing.get("horse_id"))
        effective_horse = substitute_horse or await _require_same_barn_horse(user, effective_horse_id)
        await _enforce_safety_stop(user=user, horse=effective_horse, rider=effective_rider)
        # What this substitution changes: an id other than the one the lesson uses now. The Lessons screen sends the
        # current rider and horse with every substitution, so a given id alone is not a change.
        changed = [subject for subject, given in (("horse", body.substitute_horse_id), ("rider", body.substitute_rider_id))
                   if given and given != (existing.get(f"substitute_{subject}_id") or existing.get(f"{subject}_id"))]
        if changed:  # C68: a new rider or horse is asked of the lease
            from core import lesson_leases
            await lesson_leases.check(db, rider=effective_rider, horse_id=(effective_horse or {}).get("id"),
                                      start_time=existing.get("start_time"))
        fields: Dict[str, Any] = {}
        if substitute_trainer:
            fields["substitute_trainer_id"] = substitute_trainer["id"]
            fields["substitute_trainer_name"] = substitute_trainer.get("full_name") or substitute_trainer.get("email")
        if substitute_horse:
            fields["substitute_horse_id"] = substitute_horse["id"]
            fields["substitute_horse_name"] = substitute_horse.get("name")
        if substitute_rider:
            fields["substitute_rider_id"] = substitute_rider["id"]
            fields["substitute_rider_name"] = substitute_rider.get("full_name")
        from core import schedule_fences
        plan = {"rider": effective_rider, "horse": effective_horse, "fields": fields, "changed": changed,
                "subjects": schedule_fences.lesson_subjects({**existing, **fields})}
        await _refuse_substitution_overlaps(user, existing, plan, None)
        return plan

    async def _refuse_substitution_overlaps(user, existing, plan, session):
        """Lead ruling 3 Nov: a new horse or rider already booked then (a lesson, a training session or a lessee's
        planned ride) refuses the substitution, as a move to that time would be (409 horse_busy / rider_busy, the
        kinds only). Other overlaps, and a lesson already over, only warn. Returns the overlaps."""
        from core import schedule_fences
        doc = {**existing, **plan["fields"]}
        overlaps = await schedule_fences.lesson_overlaps(db, user, doc, session)
        busy = [entry for entry in overlaps if entry["state"] == "recorded_conflict" and entry["subject"] in plan["changed"]]
        if busy and not await _lesson_over(doc):
            raise HTTPException(409, {"code": f"{busy[0]['subject']}_busy", "with": busy[0].get("with", []),
                                      "message": f"{_busy_wording(busy[0])} Choose another {busy[0]['subject']}."})
        return overlaps

    async def _choice_lesson(user, lesson_id, session=None):
        from core import lesson_coverage_choice as choice
        if user.get("role") != "trainer" or not choice.enabled():
            raise HTTPException(404, "Not found")
        scope = barn_filter(user, {"id": lesson_id, **lesson_horse_fence(await fenced_horse_ids(db, user))})
        lesson = await db.lessons.find_one(scope, {"_id": 0}, session=session)
        if not lesson or not choice.offered(user, lesson):
            raise HTTPException(404, "Not found")
        await lesson_reach.require(db, user, lesson)
        return lesson

    @router.get("/lessons/{lesson_id}/coverage-choice", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def read_lesson_coverage_choice(lesson_id: str, response: Response, user=Depends(get_current_user)):
        from core import lesson_allowance as allowance, lesson_coverage_choice as choice
        lesson = await _choice_lesson(user, lesson_id)
        opts, _ = await choice.options(db, user, lesson, await allowance.decide(db, user, lesson))
        event = await choice.saved_event(db, user, lesson) if lesson.get("coverage_choice_ref") else None
        current = await _choice_lesson(user, lesson_id)
        if choice.revision(current) != choice.revision(lesson):
            raise choice.ChoiceChanged()
        response.headers["Cache-Control"] = "private, no-store"
        return choice.view(lesson, opts, choice.selected(event, opts))

    @router.post("/lessons/{lesson_id}/coverage-choice", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def save_lesson_coverage_choice(lesson_id: str, body: LessonCoverageChoiceIn, user=Depends(get_current_user)):
        from core import lesson_allowance as allowance, lesson_coverage_choice as choice, lesson_coverage_safety as coverage
        await _choice_lesson(user, lesson_id)
        event_id, now = new_id(), _iso(_now_utc())

        async def save(session):
            lesson = await _choice_lesson(user, lesson_id, session)
            if choice.revision(lesson) != body.revision:
                raise choice.ChoiceChanged()
            await coverage.bind_authority(db, user, lesson, session)
            decision = await allowance.decide(db, user, lesson, session)
            opts, _ = await choice.options(db, user, lesson, decision, session)
            source = next((name for name, token in opts.items() if token == body.token), None)
            if source is None:
                raise choice.ChoiceChanged()
            await db.lesson_training_events.insert_one({
                "id": event_id, "barn_id": resolve_barn_id(user), "collection": "lessons", "record_id": lesson_id,
                "event_type": "lesson.coverage_chosen", "created_at": now, "created_by_user_id": user["id"],
                "metadata": {"source": source, "token": body.token},
            }, session=session)
            updates = {"coverage_choice_ref": event_id, "updated_at": now}
            result = await db.lessons.update_one(barn_filter(user, {"id": lesson_id, "updated_at": lesson.get("updated_at"),
                "coverage_choice_ref": lesson.get("coverage_choice_ref")}), {"$set": updates}, session=session)
            if result.matched_count != 1:
                raise choice.ChoiceChanged()
            return choice.view({**lesson, **updates}, opts, source)

        return await coverage.transaction(db, user, user["id"], save)

    @router.post("/lessons/{lesson_id}/complete",dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def complete_lesson(lesson_id: str, body: LessonCompleteIn, request: Request, user=Depends(get_current_user)):
        """Mark a lesson delivered and, if the rider has an active trainer
        package purchase with this same trainer, decrement one lesson credit
        from it (FIFO across that rider+trainer's active purchases). A
        cancelled lesson is refused. Substituted or uncertain current parties
        require review instead of charging the original assignment. Accepted
        potential contract coverage holds purchased-credit use before delivery
        or financial effects; this does not implement contract consumption.

        Trainer billing packages (routes/trainer_billing_packages.py) own
        the package/purchase collections; this is the one place operations.py
        reaches into them, mirroring how it already reaches into
        db.lesson_training_events for its own audit trail.
        """
        from core import lesson_allowance as allowance
        from core import lesson_coverage_safety as coverage
        from core import lesson_notices
        from core import lesson_op_identity as op_identity
        op = op_identity.request_of("complete", lesson_id, body)
        scope = await _session_scope(user, lesson_id)
        initial = await db.lessons.find_one(scope, {"_id": 0})
        if not initial:
            raise HTTPException(404, "Lesson not found")
        # #1780: the delegator's reach, for every horse the lesson names (and again in the write, for a horse named since)
        await lesson_reach.require(db, user, initial, completion=lesson_id)
        trainer_id = initial.get("trainer_id") or initial.get("trainer_user_id")
        now = _iso(_now_utc())
        completed_at = body.completed_at or now
        event_id = new_id()  # stable across transaction callback retries
        from core.finance_editor_commands import CURRENT_COMMAND
        command_proof = dict(CURRENT_COMMAND.get() or {})

        async def apply(session):
            # Re-resolve current operating scope; no financial program grant or
            # payer's private terms are released to an operational writer.
            current_scope = await _session_scope(user, lesson_id)
            existing = await db.lessons.find_one(current_scope, {"_id": 0}, session=session)
            if not existing:
                raise HTTPException(404, "Lesson not found")
            if (existing.get("trainer_id") or existing.get("trainer_user_id")) != trainer_id:
                raise HTTPException(409, "The lesson trainer changed; refresh this lesson before acting.")
            cancelled = bool(existing.get("cancelled") or existing.get("status") == "cancelled")
            if op_identity.replayed(existing, "complete", op, user, outcome_holds=bool(existing.get("completed")) and not cancelled):
                return existing, existing.get("rider_id"), None  # nothing written; no second audit row
            if cancelled:
                raise HTTPException(409, "Cancelled lessons cannot be marked complete")
            if existing.get("completed"):
                raise HTTPException(409, "Lesson is already marked complete")
            from core.finance_editor_commands import assert_source_record
            try: assert_source_record("lessons", existing)
            except HTTPException:
                coverage.reject(user,lesson_id,"lesson_source_changed","Completion not recorded. The lesson changed; review its current state.")
            # #1780: a horse recorded since the first check is asked too; after the source check, so a Lessons screen
            # command whose lesson changed since its review says so when it is "not applied".
            await lesson_reach.require_again(db, user, initial, existing, completion=lesson_id)
            if coverage.parties_review(existing):
                coverage.reject(user,lesson_id,"lesson_parties_review_required","Completion not recorded — the substituted lesson parties and coverage need review.")
            # FF-14-R002: with allowance_counting on, rider and student agreements are counted, not refused, and
            # decided first (GP5b): the package checks below are for a package credit this lesson will use.
            decision = await allowance.decide(db, user, existing, session) if allowance.on() else None
            if decision is not None and decision.state == "review":
                coverage.reject(user, lesson_id, allowance.REVIEW_CODE, allowance.REVIEW_MESSAGE)
            reviewed_decision = decision
            if existing.get("coverage_choice_ref"):
                from core import lesson_coverage_choice as choice
                decision, purchase = await choice.for_completion(db, user, existing, decision, session)
            else:
                purchase = await coverage.purchase_for(db, user, existing, session) if allowance.package_used(decision) else None
            if purchase:
                if not coverage.protocol_ready():
                    condition=coverage.protocol_review()
                    coverage.reject(user,lesson_id,condition['code'],condition['message'])
                if coverage.package_hold(purchase):
                    coverage.reject(user,lesson_id,"lesson_package_review_required","Completion not recorded — package status needs review.")
            if purchase and await coverage.needs_review(db, user, existing, session, decision=reviewed_decision):
                coverage.reject(user, lesson_id, "lesson_coverage_review_required", coverage.MESSAGE)
            await coverage.bind_authority(db,user,existing,session)
            updates = {"completed": True, "completed_at": completed_at,
                "completed_by_user_id": user["id"], "complete_request": op_identity.stamp(op, user) or None, "updated_at": now,
                # whom this completion told is found by it (lesson_notices.completion_told); notices on only
                **({"completion_notice_ref": event_id} if lesson_notices.on() else {})}
            if body.notes:
                updates["completion_notes"] = body.notes[:2000]
            metadata = {}
            rider_id = existing.get("rider_id")
            if purchase:
                remaining = int(purchase.get("lesson_credits_remaining") or 0) - 1
                # A corrected delivery can retain its original timestamp.
                # Identity comes from the stable server command event, never
                # from that editable time or the callback's wall clock.
                allocation_id = f"{lesson_id}:{event_id}"
                events = list(purchase.get("lesson_credit_events") or [])
                events.append({"id": allocation_id, "lesson_id": lesson_id, "completed_at": completed_at, "restored": False})
                purchase_updates = {"lesson_credits_remaining": remaining, "updated_at": now, "lesson_credit_events": events}
                if remaining <= 0:
                    purchase_updates.update(status="depleted", depleted_at=now)
                allocated = await db.trainer_package_purchases.update_one(
                    barn_filter(user, {"id": purchase["id"], "lesson_credits_remaining": purchase["lesson_credits_remaining"],
                        "status": purchase["status"], "financial_effect": None,
                        "lesson_credit_events": purchase["lesson_credit_events"] if "lesson_credit_events" in purchase else {"$exists": False}}),
                    {"$set": purchase_updates}, session=session)
                if allocated.matched_count != 1:
                    raise HTTPException(409, {"code": "lesson_package_changed", "message": "Completion not recorded. Package credits changed; refresh status before another action.", "effect": "not_recorded"})
                metadata = {"trainer_package_purchase_id": purchase["id"], "package_credit_event_id":allocation_id,
                    "lesson_credits_remaining": remaining}
                updates.update(package_credit_purchase_id=purchase["id"], package_credit_event_id=allocation_id,
                    package_allocation_state="completed", lesson_credits_remaining=remaining)
            if decision is not None and decision.state == "use":
                updates.update(await allowance.allocate(db, user, existing, decision, "completed", at=now, session=session))
                metadata["allowance_use_id"] = updates["allowance_use_id"]
            updates.update(allowance.outcome(decision))
            changed = await db.lessons.update_one({**current_scope, **{key: existing[key] if key in existing else {"$exists": False}
                for key in ("status", "cancelled", "completed", "updated_at", "start_time", "duration_min", "rider_id", "horse_id", "trainer_id", "substitution_state")}},
                proven_update(lesson_notices.with_owed({"$set": updates}, "completed", event_id, user["id"])),
                session=session)
            if changed.matched_count != 1:
                raise HTTPException(409, "This session changed. Review the current record before another action.")
            await db.lesson_training_events.insert_one({"id": event_id, "barn_id": user.get("barn_id") or "primary",
                "collection": "lessons", "record_id": lesson_id, "event_type": "lesson.completed",
                "metadata": {"completed_at": completed_at, "rider_id":rider_id,"trainer_id":trainer_id, **metadata}, "created_at": now,
                "created_by_user_id": user["id"],"editor_proof":command_proof or None}, session=session)
            result = await db.lessons.find_one(current_scope, {"_id": 0}, session=session)
            return result, rider_id, metadata

        if allowance.on() and not initial.get("completed"):  # a completed lesson's retry writes no use
            await allowance.prepare_collection(db)  # best-effort; with the switch off, nothing allowance is touched
        result, rider_id, decrement_metadata = await coverage.transaction(db, user, trainer_id, apply, completion_id=lesson_id)
        await lesson_notices.deliver_safely(db, lesson_id, result.get("barn_id"))  # a retry sends what is still owed
        if decrement_metadata is None:  # a retry of the request that completed this lesson
            return clean(result)
        # The existing audit service is observational/fail-open. Canonical
        # completion, exact credit attribution and its event commit together.
        await audit.record(action="lesson.completed", user=user, request=request,
            resource_type="lesson", resource_id=lesson_id, outcome="success", status_code=200,
            metadata={"rider_id": rider_id, "trainer_id": trainer_id, **decrement_metadata})
        return clean(result)

    # ---------------- Training ----------------

    @router.get("/lessons/{lesson_id}/guardian-time-review")
    async def guardian_time_review(lesson_id: str, response: Response, user=Depends(get_current_user)):
        response.headers["Cache-Control"] = "private, no-store"
        return await lesson_time_review.read(db, user, lesson_id)

    @router.post("/lessons/{lesson_id}/guardian-time-review")
    async def accept_guardian_time(lesson_id: str, body: lesson_time_review.TimeAssent, user=Depends(get_current_user)):
        return await lesson_time_review.assent(db, user, lesson_id, body)

    @router.post("/lessons/{lesson_id}/reschedule", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def reschedule_lesson(lesson_id: str, body: LessonRescheduleIn, request: Request, user=Depends(get_current_user)):
        """Move a lesson to a new time. Allowed until it is marked complete,
        including after its original start; refused for cancelled lessons.
        The previous time is kept in `reschedule_history`."""
        scope = await _session_scope(user, lesson_id)
        existing = await db.lessons.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Lesson not found")
        await lesson_reach.require(db, user, existing)   # #1780: the delegator's reach, for every horse the lesson names
        from core.finance_editor_commands import assert_source_record
        assert_source_record("lessons", existing)
        if existing.get("cancelled") or existing.get("status") == "cancelled":
            raise HTTPException(409, "Cancelled lessons cannot be rescheduled")
        if existing.get("completed"):
            raise HTTPException(409, "Completed lessons cannot be rescheduled; undo the completion first")
        try:
            datetime.fromisoformat(body.start_time.replace("Z", "+00:00"))
        except (TypeError, ValueError):
            raise HTTPException(422, "start_time must be an ISO-8601 date and time")
        if body.duration_min is not None and (body.duration_min <= 0 or body.duration_min > 480):
            raise HTTPException(422, "duration_min must be between 1 and 480")
        checked = await _reschedule_conflicts(user, existing, body.start_time, body.duration_min or existing.get("duration_min"))
        # Q4 (founder 18 Nov, "warn"): a stop doesn't refuse a staff move to a time to come; it warns. A move to a time
        # already past is a correction, as _reschedule_conflicts treats it, so it doesn't warn. The stored start has an offset.
        to_come = datetime.fromisoformat(checked["start_time"].replace("Z", "+00:00")) > datetime.now(timezone.utc)
        stops = await _staff_move_stop_warnings(user, existing) if to_come else []
        moved = await _move_lesson(scope, existing, start_time=checked["start_time"], duration_min=body.duration_min,
                                   reason=body.reason, user=user, request=request)
        if moved.get("state") == lesson_time_review.PENDING_REVIEW:
            return moved
        if checked["warnings"]:
            moved = {**moved, "conflict_warnings": checked["warnings"]}
        return {**moved, "safety_stop_warnings": stops} if stops else moved

    async def _reschedule_conflicts(user, existing, start_time, duration_min):
        """Founder 2026-10-31T12:48Z: a move to a future time is refused when the shared
        recheck (core/lesson_conflicts.py) finds any conflict: a trainer, horse or rider
        already booked, an arena clash, or guardian agreement needed. No override, as for
        AI-applied proposals. A move to a time already past is a correction and is not checked.

        Where the recheck cannot tell whether a participant is free (a session that day with no
        time, a time stored without a zone, no trainer recorded), the move goes ahead with that as
        a warning (founder 2026-10-31T13:33Z). Returns the start to store: a
        wall-clock time is stored with the barn's offset. The check and the write are separate
        steps, as on the AI apply path; the write's compare-and-set covers the lesson itself."""
        _require_individual_lesson_move(existing)
        from core.barn_clock import barn_zone
        from core import lesson_arena
        barn_id = resolve_barn_id(user)
        zone = await barn_zone(db, barn_id)
        parsed = datetime.fromisoformat(start_time.replace("Z", "+00:00"))
        if parsed.tzinfo is None:  # a wall-clock time at the barn, as stored lessons are read
            start = parsed.replace(tzinfo=zone)
            if start.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != parsed:
                raise HTTPException(422, "That local time does not exist at the barn (a clock change). Choose another time.")
            if start.utcoffset() != parsed.replace(tzinfo=zone, fold=1).utcoffset():
                raise HTTPException(422, "That local time happens twice at the barn (a clock change). Give the time with its offset.")
            stored = start.isoformat()
        else:
            start, stored = parsed.astimezone(zone), start_time
        if start <= datetime.now(timezone.utc):
            return {"start_time": stored, "warnings": []}
        from core import lesson_leases
        await lesson_leases.check_lesson(db, existing, start_time=start)  # C68: the lease in effect at the new time
        minutes = duration_min if isinstance(duration_min, int) and not isinstance(duration_min, bool) and duration_min > 0 else 60
        end = start + timedelta(minutes=minutes)
        if end.date() != start.date():
            raise HTTPException(422, "Choose a time that ends on the same local day, so its conflicts can be checked.")
        booked = await lesson_arena.booked_arenas(db, barn_id, [existing])
        arena_data = {"date": start.date().isoformat(), "start_time": start.strftime("%H:%M"), "end_time": end.strftime("%H:%M"),
                      "arena_name": booked.get(existing["id"]) or existing.get("location_name") or "", "booking_mode": "exclusive"}
        # A lesson recorded under trainer_user_id only is that trainer's (as _session_scope reads it).
        subject = {**existing, "trainer_id": existing.get("trainer_id") or existing.get("trainer_user_id")}
        result = await schedule_change_context(user, subject, arena_data, action="lesson.reschedule")
        # Founder 2026-10-31T14:05Z: a failed availability read warns like missing data, and is
        # logged so a recurring failure is visible (the trainer sees only the warning).
        read = (result.get("version_material") or {}).get("participants") or {}
        if read.get("read") == "unavailable" or read.get("truncated"):
            logger.warning("lesson reschedule %s: participant availability %s; the reschedule check continued",
                           existing["id"], "could not be read" if read.get("read") == "unavailable" else "was truncated")
        blocking = [b for b in result["blockers"] if UNKNOWN_BLOCKS or b != PARTICIPANT_UNKNOWN]
        if blocking:
            raise HTTPException(409, {"code": "lesson_conflict_review_required",
                                      "message": "This time has a conflict. Resolve it or choose another time; it cannot be overridden.",
                                      "blockers": blocking, "guardian": result["guardian"], "arena": result["arena"],
                                      "participants": result["participants"]})
        return {"start_time": stored, "warnings": [b for b in result["blockers"] if b not in blocking]}

    async def _reschedule_in_scope(user, lesson_id):
        return bool(await db.lessons.find_one(await _session_scope(user, lesson_id), {"_id": 0, "id": 1}))

    from core import lesson_reschedule_guard
    lesson_reschedule_guard.attach(router, _reschedule_conflicts, _reschedule_in_scope)
    from core import lesson_substitution_guard
    lesson_substitution_guard.attach(router, _substitution_plan, _reschedule_in_scope)

    async def _training_substitution_reach(user, existing, body) -> None:
        """#1780: the delegator's reach for a training substitution, the horse it would move to included, for its
        editor command's preflight; substitute_training asks the same itself, after the same horse lookup."""
        substitute_horse = await _require_same_barn_horse(user, body.substitute_horse_id)
        await lesson_reach.require(db, user, existing, also=((substitute_horse or {}).get("id"),))

    lesson_substitution_guard.attach_training(router, _training_substitution_reach)

    async def _move_lesson(scope, existing, *, start_time, duration_min, reason, user, request, provenance=None, also=None):
        """The one lesson move: compare-and-set on the lesson as read, the time kept in
        reschedule_history, the lesson event and the audit row. ``provenance`` (the
        AI-proposed, trainer-applied path, FF-38-R007) is recorded on all three. ``also(session)``
        (an approved family move request, FF-15-R008 A2a) commits in the move's own transaction."""
        lesson_id = existing["id"]
        now = _iso(_now_utc())
        entry = {
            "from": existing.get("start_time"), "to": start_time,
            "at": now, "by_user_id": user["id"], "reason": (reason or "")[:500] or None,
            **({"provenance": provenance} if provenance else {}),
        }
        updates: Dict[str, Any] = {
            "start_time": start_time,
            "updated_at": now,
            "reschedule_history": [*(existing.get("reschedule_history") or []), entry],
            "rescheduled_at": now,
        }
        if duration_min is not None:
            updates["duration_min"] = duration_min
        # C68: the lease in effect at the new time, for the rider and horse the lesson now has. /reschedule and the
        # Lessons screen ask first (_reschedule_conflicts, so a refused command is rejected, not left pending); the
        # applied AI proposal comes here without that check.
        from core import lesson_leases
        await lesson_leases.check_lesson(db, existing, start_time=start_time)
        from core import schedule_fences
        subjects = schedule_fences.lesson_subjects(existing)
        moved = {**existing, **updates}
        at = await lesson_leases.start_at(db, start_time, existing.get("barn_id"))
        ahead = at is None or at > datetime.now(timezone.utc)

        previous_start = await lesson_leases.start_at(db, existing.get("start_time"), existing.get("barn_id"))
        # A still-incomplete lesson may start in the past. A new future slot
        # requires the same review as any other move to that slot.
        future_time_change = ahead and previous_start != at

        async def apply(session):
            # The stored identity is authoritative, even when a caller's preflight row is older.
            current = await db.lessons.find_one(scope, session=session)
            if current is None:
                raise HTTPException(409, "This session changed. Review the current record before another action.")
            _require_individual_lesson_move(current)
            # As a booking: the lesson's fences, then (for a time still to come; a move to a past time is a correction)
            # its trainer, rider and horse re-read at the new time and the write in one snapshot transaction, so a
            # booking made after the checks above cannot be raced. A recorded conflict refuses, as /reschedule does.
            await schedule_fences.bump_subject_fences(db, user, subjects, session)
            if ahead:
                overlaps = await schedule_fences.lesson_overlaps(db, user, moved, session)
                if any(entry["state"] == "recorded_conflict" for entry in overlaps):
                    raise HTTPException(409, {"code": "lesson_conflict_review_required",
                                              "message": "This time has a conflict. Resolve it or choose another time; it cannot be overridden.",
                                              "blockers": ["participant_conflict_review_required"]})
            review = None
            change_time = start_time != existing.get("start_time")
            pending_review = (current.get("guardian_time_review") or {})
            if future_time_change or (ahead and change_time and pending_review and not pending_review.get("applied")):
                from core.student_contact_authority import Store
                review = await lesson_time_review.prepare_move(Store(db, session), current, start_time,
                    duration_min if duration_min is not None else existing.get("duration_min"),
                    can_propose=also is None and provenance is None)
            pending = review is not None and not review.get("applied")
            changes = dict(updates)
            if pending:
                changes = {"guardian_time_review": review}
            elif review:
                changes.update(guardian_time_review=review, guardian_guard_policy_version=review["version"],
                               guardian_guard_scope_reference="lesson:" + lesson_id)
            elif change_time and current.get("guardian_time_review"):
                changes["guardian_time_review"] = None
            reviewed_fields = ("guardian_time_review", "student_profile_id", "location_name", "trainer_user_id",
                               "status", "cancelled", "completed", "updated_at", "start_time", "duration_min",
                               "rider_id", "horse_id", "trainer_id", "substitution_state", "substitute_rider_id",
                               "substitute_trainer_id", "substitute_horse_id", "group_opening_id", "group_date")
            match = {**scope, **{key: existing.get(key, {"$exists": False}) for key in reviewed_fields}}
            update = proven_update({"$set": changes}, outcome_state=lesson_time_review.PENDING_REVIEW if pending else None)
            changed = await db.lessons.update_one(match, update, session=session)
            if changed.matched_count != 1:
                raise HTTPException(409, "This session changed. Review the current record before another action.")
            if pending:
                return {"id": lesson_id, "state": lesson_time_review.PENDING_REVIEW, "start_time": current["start_time"]}
            if also is not None:
                await also(session)

        pending = await _lesson_transaction(user, subjects, apply,
                                  unconfirmed="Move not confirmed. Refresh the lesson before trying again.")
        if pending:
            return pending
        await _record_lesson_training_event(
            "lessons", lesson_id, "lesson.rescheduled", user,
            {"from": existing.get("start_time"), "to": start_time, "reason": entry["reason"],
             **({"provenance": provenance} if provenance else {})},
        )
        await audit.record(
            action="lesson.rescheduled", user=user, request=request,
            resource_type="lesson", resource_id=lesson_id, outcome="success", status_code=200,
            metadata={"from": existing.get("start_time"), "to": start_time,
                      **({"basis": provenance.get("basis")} if provenance else {})},
        )
        return clean(await db.lessons.find_one(scope, {"_id": 0}))

    async def _move_on_request(lesson_id, seen, start_time, duration_min, reason, request, user, also):
        """FF-15-R008 A2a: an approved family request moves the same lesson by the staff move, with the request settling
        in its transaction (core/lesson_move_requests.py). The lesson must still be as the family saw it (``seen``: its
        start, rider and trainer), with no other rider in it, and not yet begun."""
        scope = await _session_scope(user, lesson_id)
        existing = await db.lessons.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Lesson not found")
        from core.finance_editor_commands import assert_source_record
        assert_source_record("lessons", existing)
        if existing.get("cancelled") or existing.get("status") == "cancelled":
            raise HTTPException(409, {"code": "lesson_cancelled", "message": "This lesson is cancelled. Decline the request with a reason."})
        if existing.get("completed"):
            raise HTTPException(409, {"code": "lesson_completed", "message": "This lesson is completed. Decline the request with a reason."})
        if existing.get("start_time") != seen["start_time"]:
            raise HTTPException(409, {"code": "lesson_moved",
                                      "message": "This lesson's time changed since the request was made. Decline it with a reason."})
        if (existing.get("rider_id") != seen["rider_id"]
                or (existing.get("trainer_id") or existing.get("trainer_user_id")) != seen["trainer_id"]
                or existing.get("substitute_rider_id") not in (None, "", existing.get("rider_id"))):
            raise HTTPException(409, {"code": "lesson_changed",
                                      "message": "This lesson changed since the request was made. Decline it with a reason."})
        from core import lesson_leases
        begins = await lesson_leases.start_at(db, existing.get("start_time"), existing.get("barn_id"))
        if begins is None or begins <= datetime.now(timezone.utc):
            raise HTTPException(409, {"code": "lesson_started",
                                      "message": "This lesson has already started. Decline the request with a reason."})
        # As a booking is checked (_prepare_lesson), and a staff move is not (traced 17 Nov): a family's move doesn't
        # land a lesson whose rider or horse has a safety stop. The stop's reason is never echoed.
        rider, horse, horse_id = await _lesson_stop_subjects(user, existing, existing.get("rider_id"))
        await _enforce_safety_stop(user=user, horse=horse, rider=rider)
        stop_subjects = [subject for subject in (existing.get("rider_id"), horse_id) if subject]

        async def stops_then_settle(session):
            # Active stops again, inside the move's transaction (CodeRabbit, 17 Nov): one written after the check above
            # bumps the same subject fence this move bumps, so it's seen here or the two conflict and this retries.
            if stop_subjects and await db.safety_stops.find_one(
                    barn_filter(user, {"subject_id": {"$in": stop_subjects}, "status": {"$in": ["active", "hard_stop"]}}),
                    {"_id": 0, "id": 1}, session=session):
                raise HTTPException(409, "Safety Stop blocks lesson/training participation")
            await also(session)

        checked = await _reschedule_conflicts(user, existing, start_time, duration_min)
        moved = await _move_lesson(scope, existing, start_time=checked["start_time"], duration_min=duration_min, reason=reason,
                                   user=user, request=request, also=stops_then_settle)
        return moved, checked["warnings"]

    from core import lesson_move_requests
    lesson_move_requests.attach(router, _move_on_request)

    @router.post("/lessons/{lesson_id}/reopen", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def reopen_lesson(lesson_id: str, body: LessonReopenIn, request: Request, user=Depends(get_current_user)):
        """Undo a completion. The lesson returns to scheduled and, when the
        completion spent a package credit, that credit is restored to the
        same purchase (a depleted purchase becomes active again)."""
        from core import lesson_allowance as allowance
        from core import lesson_coverage_safety as coverage
        from core import lesson_notices
        from core import lesson_op_identity as op_identity
        op = op_identity.request_of("reopen", lesson_id, body)
        initial_scope = await _session_scope(user, lesson_id)
        initial = await db.lessons.find_one(initial_scope, {"_id":0})
        if not initial: raise HTTPException(404,"Lesson not found")
        await lesson_reach.require(db, user, initial, completion=lesson_id)   # #1780: the delegator's reach, for every horse the lesson names
        trainer_id = initial.get("trainer_id") or initial.get("trainer_user_id")
        now = _iso(_now_utc())
        event_id = new_id()
        from core.finance_editor_commands import CURRENT_COMMAND
        command_proof = dict(CURRENT_COMMAND.get() or {})
        async def apply(session):
            scope = await _session_scope(user,lesson_id)
            existing = await db.lessons.find_one(scope,{"_id":0},session=session)
            if not existing: raise HTTPException(404,"Lesson not found")
            if (existing.get("trainer_id") or existing.get("trainer_user_id")) != trainer_id:
                coverage.reject(user,lesson_id,"lesson_source_changed","Undo not recorded. The lesson trainer changed; refresh status.")
            if op_identity.replayed(existing,"reopen",op,user,outcome_holds=not existing.get("completed")):
                return existing,None  # nothing written; no second audit row
            if not existing.get("completed"):
                raise HTTPException(409,"Lesson is not marked complete")
            from core.finance_editor_commands import assert_source_record
            try: assert_source_record("lessons",existing)
            except HTTPException:
                coverage.reject(user,lesson_id,"lesson_source_changed","Undo not recorded. The lesson changed; review its current state.")
            await lesson_reach.require_again(db, user, initial, existing, completion=lesson_id)   # #1780: as in complete, after the source check
            if existing.get("reopen_command"):
                coverage.reject(user,lesson_id,"lesson_restore_review_required","An earlier undo still needs review. No new undo was recorded.")
            await coverage.bind_authority(db,user,existing,session)
            restore = {}
            purchase_id = existing.get("package_credit_purchase_id")
            if purchase_id:
                purchase = await db.trainer_package_purchases.find_one(barn_filter(user,{"id":purchase_id,
                    "rider_id":existing.get("rider_id"),"trainer_user_id":trainer_id}),{"_id":0},session=session)
                if not purchase:
                    coverage.reject(user,lesson_id,"lesson_restore_review_required","Undo not recorded. Exact package evidence needs review.")
                if coverage.package_hold(purchase):
                    coverage.reject(user,lesson_id,"lesson_restore_review_required","Undo not recorded. Current package evidence needs review.")
                event_id_to_restore=existing.get("package_credit_event_id")
                events=list(purchase.get("lesson_credit_events") or [])
                # FF-14-R007-b: a credit a late cancel used is given back only by the trainer's return, never by an undo.
                matching=[item for item in events if item.get("id")==event_id_to_restore and item.get("lesson_id")==lesson_id
                          and not item.get("restored") and item.get("kind")!="late_cancel"]
                if len(matching)!=1:
                    coverage.reject(user,lesson_id,"lesson_restore_review_required","Undo not recorded. Exact allocation evidence needs review.")
                # FF-14-R006: after expiry was applied the returned credit is an
                # expired one; it follows the purchase's at-expiry terms (Finance).
                from core import trainer_package_expiry as package_expiry
                returned=package_expiry.returned_credit(purchase,lesson_id=lesson_id,at=now)
                restored=int(purchase.get("lesson_credits_remaining") or 0)+(0 if returned else 1)
                expired_after=package_expiry.expired_out(purchase)+(1 if returned else 0)
                if restored+int(purchase.get("refunded_credits") or 0)+expired_after>int(purchase.get("lesson_credits_total") or 0):
                    coverage.reject(user,lesson_id,"lesson_restore_review_required","Undo not recorded. Restoring this lesson would exceed the purchased balance.")
                revised=[{**item,"restored":True,"restored_at":now} if item.get("id")==event_id_to_restore else item for item in events]
                # Finance's operators are applied verbatim; their "$set" keys join this one (FU-FIN-02).
                extra=dict(returned or {});extra_set=extra.pop("$set",{})
                own_set={"lesson_credits_remaining":restored,"lesson_credit_events":revised,"updated_at":now,
                    **({} if returned else {"status":"active","depleted_at":None})}
                # Training, 1 Nov: an overlap would let one side silently override the other; fail loudly.
                if set(own_set)&set(extra_set):raise RuntimeError(f"Lesson undo and package expiry both set {sorted(set(own_set)&set(extra_set))}")
                credit_update={"$set":{**own_set,**extra_set},**extra}
                changed=await db.trainer_package_purchases.update_one(barn_filter(user,{"id":purchase_id,
                    "lesson_credits_remaining":purchase["lesson_credits_remaining"],"financial_effect":None,"lesson_credit_events":events}),
                    credit_update,session=session)
                if changed.matched_count!=1:
                    coverage.reject(user,lesson_id,"lesson_restore_review_required","Undo not recorded. Package credits changed; refresh status.")
                restore={"trainer_package_purchase_id":purchase_id,"lesson_credits_remaining":restored}
            elif existing.get("package_allocation_state")=="held":
                coverage.reject(user,lesson_id,"lesson_restore_review_required","Delivery is recorded, but its package use needs review before undo.")
            # FF-14-R002: a reopened lesson returns its allowance unit, read from the lesson, so a use written while the
            # switch was on is returned after it is turned off too.
            if existing.get("allowance_use_id"):
                if not await allowance.return_use(db,user,existing,kind="completed",reason="reopened",at=now,session=session):
                    coverage.reject(user,lesson_id,"lesson_restore_review_required","Undo not recorded. Exact allowance evidence needs review.")
                restore["allowance_use_id"]=existing["allowance_use_id"]
            updates={**allowance.cleared(existing),"reopen_command":None,"completed":False,"completed_at":None,"completed_by_user_id":None,
                "package_credit_purchase_id":None,"package_credit_event_id":None,"package_allocation_state":None,
                "package_allocation_reason":None,"lesson_credits_remaining":None,"reopened_at":now,"reopened_by_user_id":user["id"],
                "reopen_reason":(body.reason or "")[:500] or None,"reopen_request":op_identity.stamp(op,user) or None,"updated_at":now,
                **(await lesson_notices.reopen_set(db,existing,user["id"],session))}  # C52/D5: a correction only to those told
            if existing.get("coverage_choice_ref"):
                updates["coverage_choice_ref"] = None
            changed=await db.lessons.update_one({**scope,"completed":True,"completed_at":existing.get("completed_at"),
                "updated_at":existing["updated_at"] if "updated_at" in existing else {"$exists":False}},proven_update({"$set":updates}),session=session)
            if changed.matched_count!=1:
                coverage.reject(user,lesson_id,"lesson_source_changed","Undo not recorded. The lesson changed; refresh status.")
            await db.lesson_training_events.insert_one({"id":event_id,"barn_id":user.get("barn_id") or "primary",
                "collection":"lessons","record_id":lesson_id,"event_type":"lesson.reopened","metadata":{"reason":updates["reopen_reason"],
                    "rider_id":existing.get("rider_id"),"trainer_id":trainer_id,"completed_at":existing.get("completed_at"),
                    "package_credit_event_id":existing.get("package_credit_event_id"),**restore},
                "created_at":now,"created_by_user_id":user["id"],"editor_proof":command_proof or None},session=session)
            return await db.lessons.find_one(scope,{"_id":0},session=session),restore
        result,restore=await coverage.transaction(db,user,trainer_id,apply,completion_id=lesson_id)
        await lesson_notices.deliver_safely(db,lesson_id,result.get("barn_id"))  # a retry sends what is still owed
        if restore is None:  # a retry of the request that reopened this lesson
            return clean(result)
        await audit.record(action="lesson.reopened",user=user,request=request,resource_type="lesson",resource_id=lesson_id,
            outcome="success",status_code=200,metadata={"reason":(body.reason or "")[:500] or None,**restore})
        return clean(result)

    @router.post("/lessons/{lesson_id}/allowance-return", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def return_lesson_allowance(lesson_id: str, body: LessonAllowanceReturnIn, request: Request, user=Depends(get_current_user)):
        """FF-14-R002, EX5 ("trainer may select for credits to be returned (this applies for any late cancel credit)",
        21 Nov 2026 20:39:35Z): return the allowance unit a family's late cancel used, in the trainer's coverage
        transaction. A completed lesson's unit is returned by undoing the completion. Behind allowance_counting, except
        that a unit used while it was on can still be returned after (as reopen returns one). The trainer's lesson list
        offers it (components/LateCancelReturn.jsx)."""
        from core import lesson_allowance as allowance
        from core import lesson_coverage_safety as coverage
        from core.finance_editor_commands import assert_source_record
        from core import package_late_cancel as late_credit
        initial = await db.lessons.find_one(await _session_scope(user, lesson_id), {"_id": 0})
        # Off, only a lesson with a unit or a package credit used, or a return to answer again, reaches the route (as if
        # it weren't there).
        if not allowance.on() and not any((initial or {}).get(field) for field in ("allowance_use_id", "allowance_returned_use_id")) \
                and not late_credit.ever_used(initial):
            raise HTTPException(404, "Not found")
        if not initial:
            raise HTTPException(404, "Lesson not found")
        await lesson_reach.require(db, user, initial)   # #1780: the delegator's reach, for every horse the lesson names
        trainer_id = initial.get("trainer_id") or initial.get("trainer_user_id")
        now = _iso(_now_utc())
        note = (body.reason or "")[:500] or None
        not_returnable = {"code": "lesson_allowance_not_returnable", "effect": "not_recorded",
                          "message": "Nothing to return. Only a lesson cancelled late, with an allowance unit or a package credit used, "
                                     "can have it returned here."}

        async def recorded(existing, session=None) -> bool:
            """Whether this request is the return already recorded on the lesson (same id, actor and note)."""
            if late_credit.recorded(existing, body.request_id, user["id"], note):
                return True
            if not existing.get("allowance_returned_use_id"):
                return False
            prior = await db[allowance.COLLECTION].find_one(barn_filter(user, {
                "id": existing["allowance_returned_use_id"], "lesson_id": lesson_id}), {"_id": 0},
                **({"session": session} if session is not None else {}))
            if not prior or prior.get("return_request_id") != body.request_id:
                return False
            if prior.get("returned_by_user_id") != user["id"] or prior.get("return_note") != note:
                raise HTTPException(409, {"code": "request_id_reused", "effect": "not_recorded",
                                          "message": "This request id was already used for a different return."})
            return True

        # A retry of a recorded return is answered before any write transaction (CodeRabbit on #1642); the check in
        # apply stays for a retry racing the original.
        if await recorded(initial):
            return clean(initial)

        async def credit_back(existing, scope, session):
            """FF-14-R007-b: the package credit a family's late cancel used goes back (core/package_late_cancel)."""
            fields = await late_credit.return_credit(db, user, existing, trainer_id=trainer_id, request_id=body.request_id,
                                                     note=note, at=now, session=session)
            changed = await db.lessons.update_one({**scope, "package_allocation_state": late_credit.USED, "cancel_late": True,
                "package_credit_event_id": existing["package_credit_event_id"],
                "updated_at": existing["updated_at"] if "updated_at" in existing else {"$exists": False}},
                proven_update({"$set": {**fields, "updated_at": now}}), session=session)
            if changed.matched_count != 1:
                raise HTTPException(409, "This session changed. Review the current record before another action.")
            metadata = {"trainer_package_purchase_id": existing["package_credit_purchase_id"],
                        "package_credit_event_id": existing["package_credit_event_id"], "trainer_id": trainer_id}
            await db.lesson_training_events.insert_one({"id": new_id(), "barn_id": user.get("barn_id") or "primary",
                "collection": "lessons", "record_id": lesson_id, "event_type": "lesson.package_credit_returned",
                "metadata": {**metadata, "rider_id": existing.get("rider_id")}, "created_at": now,
                "created_by_user_id": user["id"]}, session=session)
            return await db.lessons.find_one(scope, {"_id": 0}, session=session), ("lesson.package_credit_returned", metadata)

        async def apply(session):
            scope = await _session_scope(user, lesson_id)
            existing = await db.lessons.find_one(scope, {"_id": 0}, session=session)
            if not existing:
                raise HTTPException(404, "Lesson not found")
            await lesson_reach.require_again(db, user, initial, existing)   # #1780: a horse recorded since the first check is asked too
            if (existing.get("trainer_id") or existing.get("trainer_user_id")) != trainer_id:
                raise HTTPException(409, "The lesson trainer changed; refresh this lesson before acting.")
            if await recorded(existing, session):
                return existing, None  # a retry of the return that was recorded: nothing written
            cancelled = bool(existing.get("cancelled") or existing.get("status") == "cancelled")
            unit = (cancelled and existing.get("cancel_late") is True and existing.get("allowance_state") == "used"
                    and bool(existing.get("allowance_use_id")))
            if not unit and not late_credit.returnable(existing):
                raise HTTPException(409, not_returnable)
            assert_source_record("lessons", existing)
            await coverage.bind_authority(db, user, existing, session, check_safety=False)
            if not unit:
                return await credit_back(existing, scope, session)
            use_id = existing["allowance_use_id"]
            if not await allowance.return_use(db, user, existing, kind="late_cancel", reason="trainer_returned", at=now,
                                              session=session, request_id=body.request_id, note=note):
                raise HTTPException(409, not_returnable)
            changed = await db.lessons.update_one({**scope, "allowance_use_id": use_id, "allowance_state": "used", "cancel_late": True,
                "updated_at": existing["updated_at"] if "updated_at" in existing else {"$exists": False}},
                proven_update({"$set": {"allowance_use_id": None, "allowance_state": "returned",
                                        "allowance_returned_use_id": use_id, "updated_at": now}}), session=session)
            if changed.matched_count != 1:
                raise HTTPException(409, "This session changed. Review the current record before another action.")
            await db.lesson_training_events.insert_one({"id": new_id(), "barn_id": user.get("barn_id") or "primary",
                "collection": "lessons", "record_id": lesson_id, "event_type": "lesson.allowance_returned",
                "metadata": {"allowance_use_id": use_id, "rider_id": existing.get("rider_id"), "trainer_id": trainer_id},
                "created_at": now, "created_by_user_id": user["id"]}, session=session)
            return await db.lessons.find_one(scope, {"_id": 0}, session=session), (
                "lesson.allowance_returned", {"allowance_use_id": use_id, "trainer_id": trainer_id})

        result, done = await coverage.transaction(db, user, trainer_id, apply)
        if done is not None:
            action, metadata = done
            await audit.record(action=action, user=user, request=request, resource_type="lesson",
                               resource_id=lesson_id, outcome="success", status_code=200, metadata=metadata)
        return clean(result)

    @router.get("/calendar-import/trainer-options")
    async def calendar_trainer_options(user=Depends(get_current_user)):
        from core import calendar_import, calendar_import_authority as authority
        if not calendar_import.enabled():
            raise HTTPException(404, "Not found")
        people = await authority.current_people(db, resolve_barn_id(user), [user.get("id")])
        if authority.actor_role(user, people) not in calendar_import.IMPORTING_MANAGEMENT:
            raise HTTPException(403, "Only importing managers can choose a trainer.")
        trainers = await _assignable_trainers(db, user, None, {"_id": 0, "id": 1, "full_name": 1})
        options = [{"id": p["id"], "full_name": p.get("full_name") or p["id"]} for p in trainers]
        options.sort(key=lambda p: (p["full_name"].casefold(), p["id"]))
        return {"trainers": options}

    # Founder, 15 Nov 2026: calendar import, step C1 (core/calendar_import): what each event of a calendar file would
    # become. Writes nothing. 404 unless TRAINING_FEATURES names calendar_import.
    @router.post("/calendar-import/preview")
    async def calendar_import_preview(body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        from core import calendar_import
        if not calendar_import.enabled():
            raise HTTPException(404, "Not found")
        if not isinstance(body, dict):
            raise HTTPException(422, "Send the calendar file's text as ics.")
        return await calendar_import.preview(db, user, body.get("ics"), trainer_user_id=body.get("trainer_user_id"))

    # Calendar import, step C2: create the rows the importer confirms, each through the normal path and all of its
    # checks (a lesson by _book_lesson, as an approved lesson request books; past training by _write_training), one at
    # a time, so a refusal stops that row only. Each record keeps the calendar event's key, so a re-import skips it.
    @router.post("/calendar-import/commit", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def calendar_import_commit(request: Request, body: Dict[str, Any] = Body(...), user=Depends(get_current_user)):
        from core import calendar_import, calendar_import_authority as authority
        if not calendar_import.enabled():
            raise HTTPException(404, "Not found")
        if not isinstance(body, dict):
            raise HTTPException(422, "Send the calendar file's text as ics, and the rows to import.")
        plan = await calendar_import.commit_plan(db, user, body.get("ics"), trainer_user_id=body.get("trainer_user_id"),
                                                 choices=body.get("rows"))

        async def guard(session):
            await authority.require_importer(db, user, plan["trainer_id"], session=session)

        return await _finish_calendar_import(plan, request, user, guard)

    async def _finish_calendar_import(plan, request, user, guard=None):
        from core import calendar_import
        results = list(plan["results"])
        status_code = 500
        try:
            await _commit_calendar_rows(plan, results, request, user, guard)
            status_code = 200
        except HTTPException as error:
            status_code = error.status_code
            raise
        finally:   # every commit is audited, one that stopped partway too: rows written before it stopped are counted
            counts: Dict[str, int] = {}
            for row in results:
                counts[row["status"]] = counts.get(row["status"], 0) + 1
            # Founder FQ-C2 C2-1: one summary per person for the lessons this run booked (each lesson's own notice
            # was dropped in its transaction), a run that stopped partway too. Counts only, never titles.
            from core import lesson_notices
            notices = None
            if lesson_notices.on():
                notices = await calendar_import.send_summary(
                    db, user, resolve_barn_id(user),
                    [row["id"] for row in results if row["status"] == "created" and row.get("kind") == calendar_import.LESSON])
            await audit.record(action="calendar_import.committed", user=user, request=request,
                               resource_type="calendar_import", resource_id=plan["trainer_id"],
                               outcome="success" if status_code == 200 else "failure", status_code=status_code,
                               metadata={"trainer_user_id": plan["trainer_id"], "counts": counts,
                                         **({"notices": notices} if notices is not None else {})})
        return {"trainer_user_id": plan["trainer_id"], "results": results, "counts": counts,
                **({"notices": notices} if notices is not None else {})}

    from routes import calendar_private_links
    calendar_private_links.attach(router, db, get_current_user, _finish_calendar_import)

    async def _commit_calendar_rows(plan, results, request, user, guard=None) -> None:
        from pydantic import ValidationError
        from core import calendar_import, refusal_detail
        from core.calendar_import_authority import ImportAuthorityChanged
        for action in plan["actions"]:
            key, kind, stamp = action["key"], action["kind"], action["stamp"]
            try:
                if kind == calendar_import.LESSON:
                    async def also(session, doc, stamp=stamp):   # in the lesson's own transaction
                        if guard is not None:
                            await guard(session)
                        # Re-checked here, after the rider's, horse's and trainer's fences are bumped: two imports of
                        # the same calendar at once collide on them, and the retry sees the other's lesson.
                        # Per trainer, as the preview reads it: an event on two trainers' calendars is each one's.
                        if await db.lessons.find_one({"barn_id": doc["barn_id"], "id": {"$ne": doc["id"]},
                                                      "calendar_event_key": stamp["calendar_event_key"],
                                                      "$or": calendar_import.trainers_records(
                                                          stamp["calendar_trainer_id"])},
                                                     {"_id": 1}, session=session):
                            raise HTTPException(409, calendar_import.ALREADY_IMPORTED)
                        # FQ-C2 C2-1: this lesson's own "Lesson booked" notice is not owed (only that entry); the
                        # run sends one summary instead.
                        await db.lessons.update_one({"id": doc["id"]}, {
                            "$set": stamp, "$pull": {"notice_outbox": {"op": "booked", "ref": doc["id"]}}},
                            session=session)
                    # FQ-C2 C2-2: a group lesson imports every rider; the rider's and horse's clashes still refuse.
                    lesson, _ = await _book_lesson(action["fields"], request, user, also, allow_trainer_overlap=True)
                    results.append({"key": key, "status": "created", "kind": kind, "id": lesson["id"], "reasons": []})
                else:
                    try:
                        session_in = TrainingSessionIn(**action["fields"])
                    except ValidationError as error:
                        raise HTTPException(422, refusal_detail.detail(error.errors())) from None
                    doc = await _write_training(session_in, request, user, extra=stamp, calendar_guard=guard)
                    results.append({"key": key, "status": "created", "kind": kind, "id": doc["id"], "reasons": []})
            except (ImportAuthorityChanged, _TrainerAssignmentRefused):
                raise
            except HTTPException as error:
                # A refusal particular to this row leaves the others eligible.
                results.append({"key": key, "status": "refused", "kind": kind,
                                "detail": calendar_import.refusal_for_import(error.detail), "reasons": []})

    @router.get("/training/loggable-horses", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def loggable_training_horses(date: Optional[str] = None, user=Depends(get_current_user)):
        """Founder 19d: the horses the caller may log a session on for ``date`` (the barn's today when not given).
        ``restricted`` False means any horse the caller can read, as before (the switch is off, or they're management)."""
        from core import training_log_authority as logging_rules
        from core.tenancy import resolve_barn_id
        barn_id = resolve_barn_id(user)
        today = await logging_rules.barn_today(db, barn_id)
        day = await logging_rules.session_day(db, barn_id, date, today, default_today=True)
        if not day:
            raise HTTPException(422, logging_rules.BAD_DATE)
        ids = await logging_rules.loggable(db, user, barn_id, day, today)
        if ids is None:
            return {"restricted": False, "date": day, "horse_ids": None}
        readable = await db.horses.find(horse_read_filter(user, {"id": {"$in": sorted(ids)}}), {"_id": 0, "id": 1}).to_list(None)
        return {"restricted": True, "date": day, "horse_ids": sorted(h["id"] for h in readable if h.get("id"))}

    # Founder 3b-2: at a boarding-and-training barn, the trainers the facility lets log sessions on a horse. 404 unless
    # ``session_logging_restricted`` is on.
    def _log_trainers_on() -> None:
        from core import training_log_authority as logging_rules
        if not logging_rules.enabled():
            raise HTTPException(404, "Not found")

    @router.get("/horses/{horse_id}/log-trainers")
    async def get_log_trainers(horse_id: str, user=Depends(get_current_user)):
        _log_trainers_on()
        from core import training_log_authority as logging_rules
        return await logging_rules.log_trainers(db, user, horse_id)

    @router.put("/horses/{horse_id}/log-trainers")
    async def put_log_trainers(horse_id: str, request: Request, body: Dict[str, Any] = Body(...),
                               user=Depends(get_current_user)):
        _log_trainers_on()
        from core import training_log_authority as logging_rules
        view, before = await logging_rules.set_log_trainers(db, user, horse_id, body)
        if before is not None:
            await audit.record(action="training_log_trainers.set", user=user, request=request, resource_type="horse",
                               resource_id=view["horse_id"], outcome="success", status_code=200,
                               metadata={"trainer_user_ids": view["trainer_user_ids"], "before": before})
        return view

    @router.get("/training")
    async def list_training(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        extra = {"horse_id": horse_id} if horse_id else {}
        if _is_trainer(user):
            extra = {**extra, "$or": [{"trainer_id": user.get("id")}, {"trainer_user_id": user.get("id")}]}
            ids = await _trainer_ids_for(user)
            if len(ids) > 1:
                extra["$or"] = [{"trainer_id": {"$in": ids}}, {"trainer_user_id": {"$in": ids}}]
        elif not barn_scope.is_barn_staff(user):
            # Audit finding 14: an owner reads the sessions shared with owners,
            # on their own horses; internal notes and ratings stay with staff.
            own = await barn_scope.own_horse_ids(db, user, resolve_barn_id(user))
            if horse_id and horse_id not in own:
                return []
            extra = {"horse_id": horse_id or {"$in": own}, "owner_visible": True}
        rows = await list_collection("training", barn_filter(user, extra), sort_field="date")
        if not barn_scope.is_barn_staff(user):
            return [owner_training_summary(row) for row in rows]
        return rows

    @router.post("/training", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def create_training(body: TrainingSessionIn, request: Request, user=Depends(get_current_user)):
        from core.delegation import ReachUnchecked
        from core.quick_add_commands import refusal_writes_nothing
        # its checks, then one transaction that a refusal aborts; a reach the store couldn't check is read before both
        async with refusal_writes_nothing(also=(ReachUnchecked,)):
            doc = await _write_training(body, request, user)
        if doc.get("owner_visible"):
            await _record_lesson_training_event(
                "training", doc["id"], "training.shared_with_owner", user, {"owner_visible": True},
            )
        return clean(doc)

    async def _write_training(body: TrainingSessionIn, request: Request, user,
                              extra: Optional[Dict[str, Any]] = None, *, calendar_guard=None) -> Dict[str, Any]:
        """create_training's checks and fenced insert; returns the session. ``extra``: fields stored with it in the
        same insert (a calendar import's event key), never ones the checks read."""
        doc = body.model_dump()
        horse = await db.horses.find_one(horse_read_filter(user, {"id": body.horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        await lesson_reach.require(db, user, {"horse_id": horse["id"]})   # #1780: the delegator's reach for the horse
        from core import training_log_authority  # founder 19d: with the switch on, only a horse this trainer may log on
        needs_grant = await training_log_authority.require_may_log(db, user, horse, body.date, body.trainer_id)
        doc["horse_name"] = horse["name"] if horse else None
        await _enforce_safety_stop(
            user=user,
            horse=horse,
            requested_safety_stop=body.safety_stop,
            requested_suitability_status=body.suitability_status,
        )
        await _stamp_trainer_identity(db, user, doc)
        doc.update({"id": new_id(), "created_at": _iso(_now_utc())})
        stamp_barn(user, doc)
        students = await _students_for_subjects(
            user=user,
            student_profile_id=body.student_profile_id,
            horse=horse,
        )
        guard_scope = _guarded_scope_reference(
            WORKFLOW_LESSON_READY,
            students,
            body.guardian_guard_scope_reference,
            f"training:{doc['id']}",
        )
        gate = await _enforce_guarded_students(
            students=students,
            workflow=WORKFLOW_LESSON_READY,
            scope_reference=guard_scope,
            policy_version="lesson-ready-v1",
            expected_state_token=body.guardian_state_token,
            action="training.create",
            request=request,
            user=user,
        )
        doc["guardian_guard_scope_reference"] = guard_scope
        doc["guardian_guard_policy_version"] = "lesson-ready-v1"
        doc["guardian_guard_state_token"] = gate.get("state_token")
        doc["visibility"] = "owner_visible" if doc.get("owner_visible") else "internal"
        if doc.get("owner_visible"):
            doc["owner_shared_at"] = doc["created_at"]
            doc["owner_shared_by_user_id"] = user["id"]
        from core import schedule_fences, training_secondary_grants
        subjects = schedule_fences.lesson_subjects(doc)
        # Training plan PR B: a session its trainer logs under a temporary specialty or clinic grant is marked and uses
        # one of the grant's sessions in the same transaction. It refuses no one (lead ruling L-B1).
        secondary_grant = await training_secondary_grants.session_grant(db, user, doc)

        async def apply(session):
            # As a lesson booking: the horse's and trainer's fences, then the stop check and the insert in one snapshot
            # transaction, so a lesson booked, substituted or moved, or a stop raised, on them meanwhile is serialised.
            await _fenced_stop_check(user, subjects, [doc["horse_id"]], session)
            if calendar_guard is not None:
                await calendar_guard(session)
            if extra and extra.get("calendar_event_key"):   # after the fences: two imports at once can't both log it
                from core import calendar_import
                if await db.training.find_one(
                        {"barn_id": doc.get("barn_id"), "calendar_event_key": extra["calendar_event_key"],
                         "$or": calendar_import.trainers_records(extra["calendar_trainer_id"])}, {"_id": 1},
                        session=session):   # per trainer, as the preview reads it
                    raise HTTPException(409, calendar_import.ALREADY_IMPORTED)
                if await calendar_import.training_already_logged(   # CAL-6: the same session under another event ID
                        db, doc.get("barn_id"), extra["calendar_trainer_id"], doc["horse_id"],
                        str(doc.get("date") or "")[:10], session):
                    raise HTTPException(409, calendar_import.ALREADY_TRAINED)
            await training_secondary_grants.mark_session(db, doc, secondary_grant, session)
            if needs_grant and not doc.get("secondary_grant_id"):   # 19d: only that grant let them, and it's used up
                raise HTTPException(403, training_log_authority.GRANT_FULL)
            if extra:   # set after the checks, so nothing they read comes from here
                doc.update({k: v for k, v in extra.items() if k not in doc})
            await db.training.insert_one(doc, session=session)

        await _lesson_transaction(user, subjects, apply,
                                  unconfirmed="Training session not confirmed. Refresh before adding it again.")
        return doc

    async def _release_grant_session(grants, existing: Dict[str, Any]) -> None:
        """The cancelled session's grant session back, in its own transaction. If that can't be confirmed the cancel
        has still landed; cancelling again finishes it."""
        from pymongo.errors import PyMongoError
        unfinished = HTTPException(503, "The session is cancelled, but its specialty or clinic permission wasn't updated. "
                                        "Cancel it again to finish.")
        try:
            await grants.release_session(db, existing)
        except PyMongoError:
            raise unfinished from None
        except HTTPException as error:  # the barn's date couldn't be read: the same answer, the cancel has landed
            if error.status_code != 503:
                raise
            raise unfinished from None

    @router.post("/training/{training_id}/cancel", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def cancel_training(training_id: str, body: TrainingCancelIn, user=Depends(get_current_user)):
        scope = await _session_scope(user, training_id)
        existing = await db.training.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Training session not found")
        await lesson_reach.require(db, user, existing)   # #1780: the delegator's reach, for every horse the session names
        from core.finance_editor_commands import assert_source_record
        assert_source_record("training", existing)
        from core import training_secondary_grants  # PR B: a cancelled session gives its grant session back
        if existing.get("cancelled") or existing.get("status") == "cancelled":
            await _release_grant_session(training_secondary_grants, existing)  # finishes a cancel stopped after landing
            raise HTTPException(409, "Training session is already cancelled")
        now = _iso(_now_utc())
        cancelled_at = body.cancelled_at or now
        updates = {
            "status": "cancelled",
            "cancelled": True,
            "cancelled_at": cancelled_at,
            "cancelled_by_user_id": user["id"],
            "cancel_reason": body.reason[:500],
            "updated_at": now,
        }
        changed = await db.training.update_one({**scope, **{key: existing[key] if key in existing else {"$exists": False} for key in ("status", "cancelled", "completed", "updated_at", "start_time", "duration_min", "rider_id", "horse_id", "trainer_id", "substitution_state")}}, proven_update({"$set": updates}))
        if changed.matched_count != 1:
            raise HTTPException(409, "This session changed. Review the current record before another action.")
        await _record_lesson_training_event(
            "training",
            training_id,
            "training.cancelled",
            user,
            {"reason": body.reason[:500], "cancelled_at": cancelled_at},
        )
        await _release_grant_session(training_secondary_grants, existing)  # after the event: a 503 here loses neither
        return clean(await db.training.find_one(scope, {"_id": 0}))

    @router.post("/training/{training_id}/share", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def share_training_with_owner(training_id: str, body: TrainingShareIn, user=Depends(get_current_user)):
        """FD-2026-09-18-02 (F-2): publish a trainer-authored session to the
        owner's ledger, or withdraw it. The explicit Boolean controls owner
        reads. Correcting its companion visibility text preserves the history
        of the actual share or withdrawal."""
        from pymongo.errors import PyMongoError
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern

        original = None
        visibility = "owner_visible" if body.owner_visible else "internal"

        def has_requested_choice(row):
            return row.get("owner_visible") is body.owner_visible and row.get("visibility") == visibility

        def material_session(row):
            # An ordinary publication can change these fields, including the row's general edit time.
            publication_fields = {"owner_visible", "visibility", "updated_at", "owner_shared_at",
                                  "owner_shared_by_user_id", "owner_unshared_at", "owner_unshared_by_user_id"}
            return {key: value for key, value in row.items() if key not in publication_fields}

        async def apply(session):
            nonlocal original
            scope = await _session_scope(user, training_id)
            existing = await db.training.find_one(scope, {"_id": 0}, session=session)
            if not existing:
                raise HTTPException(404, "Training session not found")
            await lesson_reach.require(db, user, existing)   # #1780: the delegator's reach, for every horse the session names
            if existing.get("cancelled") or existing.get("status") == "cancelled":
                raise HTTPException(409, "Cancelled training sessions cannot be shared with the owner")
            settled = has_requested_choice(existing)
            if original is None:
                original = existing
            elif original != existing:
                # Retry a changed revision only to return a choice settled by another writer
                # for the very same work. A substitution can retain the primary horse and trainer.
                newly_settled = settled and not has_requested_choice(original)
                if not newly_settled or material_session(original) != material_session(existing):
                    raise HTTPException(409, "This session changed. Review the current record before another action.")
            if settled:
                return clean(existing)
            stored_choice = existing.get("owner_visible")
            publication_changed = (stored_choice is True) != body.owner_visible
            now = _iso(_now_utc())
            updates: Dict[str, Any] = {
                "owner_visible": body.owner_visible,
                "visibility": visibility,
                "updated_at": now,
            }
            if publication_changed:
                stamp = "owner_shared" if body.owner_visible else "owner_unshared"
                updates[f"{stamp}_at"] = now
                updates[f"{stamp}_by_user_id"] = user["id"]
            changed = await db.training.update_one(scope, proven_update({"$set": updates}), session=session)
            if changed.matched_count != 1:
                raise HTTPException(409, "This session changed. Review the current record before another action.")
            if publication_changed:
                await _record_lesson_training_event(
                    "training", training_id,
                    "training.shared_with_owner" if body.owner_visible else "training.unshared_from_owner",
                    user, {"owner_visible": body.owner_visible}, session=session,
                )
            return clean(await db.training.find_one(scope, {"_id": 0}, session=session))

        try:
            async with await db.client.start_session() as session:
                return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                                      write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
        except PyMongoError:
            raise HTTPException(503, "Training publication could not be confirmed. Refresh the session before trying again.") from None

    @router.post("/training/{training_id}/substitute", dependencies=[Depends(require_capability("training:write", get_current_user))])
    async def substitute_training(training_id: str, body: TrainingSubstitutionIn, user=Depends(get_current_user)):
        scope = await _session_scope(user, training_id)
        existing = await db.training.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Training session not found")
        from core.finance_editor_commands import assert_source_record
        assert_source_record("training", existing)
        if existing.get("cancelled") or existing.get("status") == "cancelled":
            raise HTTPException(409, "Cancelled training sessions cannot be substituted")
        substitute_horse = await _require_same_barn_horse(user, body.substitute_horse_id)
        # #1780: the delegator's reach, for every horse the session names and the one it would move to
        await lesson_reach.require(db, user, existing, also=((substitute_horse or {}).get("id"),))
        substitute_trainer = (
            await _require_same_barn_trainer(db, user, body.substitute_trainer_id)
            if body.substitute_trainer_id else None
        )
        await _enforce_safety_stop(user=user, horse=substitute_horse)
        now = _iso(_now_utc())
        updates = {
            "substitution_state": "substituted",
            "substitution_reason": body.reason[:500],
            "substituted_at": now,
            "substituted_by_user_id": user["id"],
            "updated_at": now,
        }
        if substitute_trainer:
            updates["substitute_trainer_id"] = substitute_trainer["id"]
            updates["substitute_trainer_name"] = substitute_trainer.get("full_name") or substitute_trainer.get("email")
        if substitute_horse:
            updates["substitute_horse_id"] = substitute_horse["id"]
            updates["substitute_horse_name"] = substitute_horse.get("name")
        from core import schedule_fences, training_secondary_grants
        effective = {**existing, **updates}
        subjects = schedule_fences.lesson_subjects(effective)
        horse_id = effective.get("substitute_horse_id") or effective.get("horse_id")

        async def apply(session):
            # The horse and trainer it now has, fenced as a booking is, with the stop rechecked inside.
            await _fenced_stop_check(user, subjects, [horse_id] if horse_id else [], session)
            changed = await db.training.update_one({**scope, **{key: existing[key] if key in existing else {"$exists": False} for key in ("status", "cancelled", "completed", "updated_at", "start_time", "duration_min", "rider_id", "horse_id", "trainer_id", "substitution_state")}}, proven_update({"$set": updates}), session=session)
            if changed.matched_count != 1:
                raise HTTPException(409, "This session changed. Review the current record before another action.")
            # PR B: a session moved to another trainer or horse is no longer the grant's, so it gives its session back.
            if not training_secondary_grants.still_under_grant(existing, updates):
                await training_secondary_grants.release_session(db, existing, session)

        await _lesson_transaction(user, subjects, apply,
                                  unconfirmed="Substitution not confirmed. Refresh the session before trying again.")
        await _record_lesson_training_event(
            "training",
            training_id,
            "training.substituted",
            user,
            {
                "reason": body.reason[:500],
                "substitute_trainer_id": body.substitute_trainer_id,
                "substitute_horse_id": body.substitute_horse_id,
            },
        )
        return clean(await db.training.find_one(scope, {"_id": 0}))

    # ---------------- Messages ----------------

    from core.participant_inbox import register_read_routes
    register_read_routes(router, db, get_current_user)
    from core.participant_replies import register_reply_routes
    register_reply_routes(router, db, get_current_user)
    from core.ordinary_owner_messages import register_routes as register_ordinary_owner_routes
    register_ordinary_owner_routes(router, db, get_current_user)
    from core.owner_conversations import register_routes as register_owner_conversation_routes
    register_owner_conversation_routes(router, db, get_current_user)
    # FF-28-R011: sent-message corrections, dormant (COMMS_FEATURES=message_corrections).
    from core import message_corrections
    message_corrections.register_routes(router, db, get_current_user)
    # FF-28-R001: the staff Messaging page opens one conversation.
    from core import staff_conversation
    staff_conversation.register_routes(router, db, get_current_user)
    # FF-28-R009: what happened for each person a message names.
    from core import message_outcomes
    message_outcomes.register_routes(router, db, get_current_user)
    # FF-28-R009 PR 1 (dormant, COMMS_FEATURES=opened_state): the staff list carries who opened each message. The
    # route that records an open is mounted in server.py, its switch ahead of the facility gate.
    from core import message_opens
    from core import message_ack_required
    from core import directory_shares

    @router.get("/messages")
    async def list_messages(response: Response, view: Optional[str] = None, user=Depends(get_current_user)):
        # Audit finding 2 (2 Oct 2026): the inbox was the barn's every message.
        from core.minor_communication import with_minor_reader
        user = await with_minor_reader(db, user)   # founder C47: a minor reads only what names them
        # FF-28-R001 Unread (switched): only the rows this reader was sent and hasn't opened. The rows that name them go
        # into the query, so the list's 500-row cap counts only those.
        from core import message_unread
        unread = message_unread.wanted(view)
        visible = barn_scope.message_visibility_clause(user)
        if unread:
            # When this list was read, for Mark all as read (a header: the list's body stays a list).
            response.headers[message_unread.AS_OF_HEADER] = message_unread.read_time()
            named = message_unread.addressed(barn_filter(user, visible), user.get("id"))
            rows = await message_unread.staff_unread_rows(db, named, resolve_barn_id(user), user.get("id"))
        else:
            rows = await list_collection("messages", barn_filter(user, visible), sort_field="created_at")
        # Outside barn staff, a message that names a minor must pass what the participant inbox asks of it.
        from core import participant_message_reads
        rows = await participant_message_reads.readable_rows(db, user, rows)
        from core import attachment_scan
        rows = await attachment_scan.clean_attachments_only(db, rows)   # FF-31-R002 PR B
        items = message_corrections.annotate(user, rows, [sender_echo(message_response_projection(row), row, user.get('id')) for row in rows])
        items = message_ack_required.annotate(rows, items)   # FF-28-R009 PR 2 (switched)
        items = await directory_shares.annotate(db, rows, items)   # FF-27 D5 (switched): each shared listing as shown now
        # FF-28-R009 PR 1 (dormant): opens are recorded just by reading, so who opened what is for barn staff, as the staff
        # conversation view is. A participant calling this route directly gets none (CodeRabbit on #1913).
        return await message_opens.annotate(db, rows, items) if barn_scope.is_barn_staff(user) else items

    @router.get("/messages/recipient-contexts")
    async def message_recipient_contexts(q: Optional[str] = None, user=Depends(get_current_user)):
        from core.message_recipients import authorized_horses
        horses, truncated = await authorized_horses(db, user, search=q)
        from fastapi.responses import JSONResponse
        return JSONResponse({"horses": [{"id": row["id"], "name": row.get("name") or "Horse"} for row in horses], "truncated": truncated}, headers={"Cache-Control": "no-store, private"})

    @router.get("/messages/recipients")
    async def message_recipients(horse_id: str, user=Depends(get_current_user)):
        from core.message_recipients import recipient_scope, public_scope
        from fastapi.responses import JSONResponse
        scope = public_scope(await recipient_scope(db, user, horse_id))
        if message_ack_required.enabled():   # FF-28-R009 PR 2 (switched); recipient_scope admits only barn staff
            scope["can_require_acknowledgment"] = True
        return JSONResponse(scope, headers={"Cache-Control": "no-store, private"})

    @router.post("/messages")
    async def create_message(body: MessageIn, request: Request, user=Depends(get_current_user)):
        # The gates, the recipient rules, the delivery record and the insert
        # live in core/provider_messaging.compose_message since G1 A8, so the
        # provider send path and this one cannot drift apart.
        from core.communication_commands import send_message_once
        payload = body.model_dump()
        message_ack_required.take(payload, user)   # FF-28-R009 PR 2 (switched): an unticked box adds nothing
        directory_shares.take(payload)   # FF-27 D5 (switched): no listing shared adds nothing
        directory_shares.require_request_id(payload)   # FF-27 D5: so a retried share is stored once
        if not payload.get("horse_id"):
            if payload.get("selected_recipient_ids") or payload.get("recipient_context_version"):
                raise HTTPException(422, "Choose the current horse-care context before sending to selected contacts.")
            # A message with no person addressed, or addressed to a role, reaches
            # every member who may read it, so only barn management posts one
            # (lead, 2 Nov 2026). compose_message checks again after the rules.
            # Everyone named must be a current member of this barn (or a provider
            # with a grant here), management included (lead, 3 Nov 2026: anyone can
            # create a barn and manage it), or made-up or outside ids would carry a
            # message to them; naming only yourself names nobody.
            payload["to_user_id"] = str(payload.get("to_user_id") or "").strip() or None
            me = str(user.get("id") or "")
            for key in ("participant_user_ids", "guardian_user_ids"):
                # What is stored is what was checked: trimmed, without blanks or repeats.
                if payload.get(key) is not None:
                    payload[key] = list(dict.fromkeys(str(v).strip() for v in payload[key] if str(v or "").strip()))
            others = {v for key in ("participant_user_ids", "guardian_user_ids") for v in (payload.get(key) or [])} - {me}
            named = ({payload["to_user_id"]} | others) - {me, None}
            if not barn_scope.is_barn_management(user) and (not payload["to_user_id"] or payload.get("to_role") or not named):
                raise HTTPException(403, dict(pm.BARN_NOTICE_MANAGEMENT_ONLY))
            # Preserve existing receipt fingerprints for legacy/general sends.
            for key in ("horse_id", "selected_recipient_ids", "recipient_context_version"):
                payload.pop(key, None)

            compose = compose_message
            if named:
                async def compose(db, user, doc, request, *, new_id):
                    # Lead ruling, 3 Nov: a named person who may not receive it (made up, ended, another barn's, a
                    # provider with no grant here) answers exactly as a guardian withheld by a protected report does
                    # (HLF-115): checked here, under the send command like the withheld case, with the same refusal.
                    barn = resolve_barn_id(user)
                    if (await pm.members_of_barn(db, named, barn) != named or await pm.minor_without_guardian(db, user, barn)
                            or not (barn_scope.is_barn_staff(user) or await pm.may_write_back(db, user, doc.get("to_user_id"), named, barn))):
                        await pm.refuse_no_eligible(db, user, request, doc, doc.get("to_user_id"))
                    return await compose_message(db, user, doc, request, new_id=new_id)
        else:
            async def compose(db, user, doc, request, *, new_id):
                from core.message_recipients import prepare_addressed_message
                current = await prepare_addressed_message(db, user, doc)
                return await compose_message(db, user, current, request, new_id=new_id)
        return await send_message_once(db, user, payload, request, new_id=new_id, compose=compose)

    @router.get("/messages/send-receipts/{request_id}")
    async def message_send_receipt(request_id: str, user=Depends(get_current_user)):
        from core.communication_commands import message_receipt
        from fastapi.responses import JSONResponse
        return JSONResponse(await message_receipt(db, user, request_id), headers={"Cache-Control": "no-store, private"})

    # ---- G1 WS-E communications (ES-FEAT-COMMUNICATIONS-009 read acknowledgment, -010 attachments) ----

    @router.post("/messages/{message_id}/read")
    async def acknowledge_message(message_id: str, body: Optional[MessageAcknowledgeIn] = None, user=Depends(get_current_user)):
        return await pm.acknowledge_message(db, user, message_id, expected_version=body.expected_version if body else None)

    @router.post("/messages/attachments/upload-intent", status_code=201)
    async def message_attachment_intent(body: AttachmentIntentIn, user=Depends(get_current_user)):
        """Mint a storage PUT for a message attachment (PDF, JPEG or PNG, up to
        the document limit). The attachment binds to a message when sent."""
        from storage import build_key, get_provider, validate_upload
        validate_upload("document", body.mime_type, body.byte_size)
        filename = body.filename.strip().replace("/", "_")[:200] or "attachment"
        key = build_key("default", "document", f"message-attachments/{user['id']}", filename, barn_id=resolve_barn_id(user))
        from core import upload_verification
        intent = get_provider().prepare_upload(key=key, mime=body.mime_type, byte_size=body.byte_size, ttl_minutes=15,
                                               **upload_verification.signed_length_kwargs(body.byte_size))
        row = {"id": new_id(), "barn_id": resolve_barn_id(user), "uploader_user_id": user["id"], "filename": filename,
               "mime_type": body.mime_type, "byte_size": int(body.byte_size), "storage_key": intent.storage_key,
               "storage_provider": get_provider().name(), "status": "upload_pending", "message_id": None, "created_at": _iso(_now_utc())}
        await db.message_attachments.insert_one(dict(row))
        return {"attachment": {k: row[k] for k in ("id", "filename", "mime_type", "byte_size", "status")},
                "upload": {"upload_url": intent.upload_url, "upload_method": intent.upload_method, "expires_at": intent.expires_at, "mime_type": body.mime_type}}

    @router.post("/messages/attachments/{attachment_id}/confirm")
    async def message_attachment_confirm(attachment_id: str, body: AttachmentConfirmIn, user=Depends(get_current_user)):
        """FF-31-R002: confirm once. A replay of the same confirmation before the
        attachment is sent returns the recorded upload; a different hash, or any
        confirmation after it is sent, is refused, so a sent file's record never
        changes. With COMMS_FEATURES=verified_uploads the store must hold the
        declared object."""
        from core import upload_verification
        from storage import get_provider
        owned = {"id": attachment_id, "uploader_user_id": user["id"]}
        row = await db.message_attachments.find_one(owned, {"_id": 0})
        if not row:
            raise HTTPException(404, "Attachment not found")
        if body.byte_size is not None and int(body.byte_size) != int(row["byte_size"]):
            raise HTTPException(409, "Uploaded size does not match the intent")
        supplied_hash = body.sha256.strip().lower() if body.sha256 else None

        def replay(current):
            if current.get("message_id"):
                raise HTTPException(409, "This attachment is already part of a sent message")
            if current.get("status") != "uploaded" or (supplied_hash is not None and supplied_hash != current.get("sha256")):
                raise HTTPException(409, "Confirmation does not match the recorded upload")
            return {"attachment": {**{k: current[k] for k in ("id", "filename", "mime_type", "byte_size")}, "status": "uploaded"}}

        if row.get("status") != "upload_pending" or row.get("message_id"):
            return replay(row)
        stored = await upload_verification.require_stored_object(
            get_provider(), row.get("storage_key"), byte_size=row.get("byte_size"), mime=row.get("mime_type"))
        update = {"status": "uploaded", "uploaded_at": _iso(_now_utc())}
        from core import attachment_scan
        update.update(attachment_scan.new_file_fields(update["uploaded_at"]))   # FF-31-R002 PR B: pending its scan
        if supplied_hash is not None:
            update["sha256"] = supplied_hash
        if stored is not None:
            update["storage_verified_at"] = update["uploaded_at"]
            update["storage_etag"] = stored.get("etag")
        result = await db.message_attachments.update_one({**owned, "status": "upload_pending", "message_id": None},
                                                         {"$set": update})
        if getattr(result, "matched_count", 0) != 1:
            # Another confirmation (or a send) got there first: answer from what it recorded.
            current = await db.message_attachments.find_one(owned, {"_id": 0})
            if not current:
                raise HTTPException(404, "Attachment not found")
            return replay(current)
        return {"attachment": {**{k: row[k] for k in ("id", "filename", "mime_type", "byte_size")}, "status": "uploaded"}}

    # FF-31-R002 PR C: the uploader or barn management withholds a sent file (dormant, attachment_read_recheck).
    from core import attachment_withholding
    attachment_withholding.register_routes(router, db, get_current_user)

    @router.get("/messages/{message_id}/attachments/{attachment_id}/download")
    async def message_attachment_download(message_id: str, attachment_id: str, request: Request, user=Depends(get_current_user)):
        """A short-lived signed read for anyone who can read the message."""
        from storage import get_provider
        message = await db.messages.find_one(barn_filter(user, {"id": message_id}), {"_id": 0})
        from core import participant_message_reads
        from core.minor_communication import with_minor_reader
        if not message or not barn_scope.message_visible_to(await with_minor_reader(db, user), message) or not any(a.get("id") == attachment_id for a in (message.get("attachments") or [])) \
                or not await participant_message_reads.readable(db, user, message):
            raise HTTPException(404, "Attachment not found")
        from core import attachment_scan
        row = await attachment_scan.readable_file(db, {"id": attachment_id, "message_id": message_id, "status": "uploaded"})
        from core import attachment_scan_evidence
        if not row or not await attachment_scan_evidence.still_bound(db, row):   # B34: the object scanned, still
            raise HTTPException(404, "Attachment not found")
        if message.get("participant_reply_v1"):
            from core.participant_replies import authorize_asset_read
            await authorize_asset_read(db, user, message, row)
        if row.get("storage_provider") == "protected_recovery":
            from core.recovery_attachments import raw_file
            from fastapi.responses import Response
            from urllib.parse import quote
            metadata, content = await raw_file(db, row["private_draft_id"], row["private_attachment_id"])
            if not await attachment_scan_evidence.served_bytes_hold(db, row, content):   # B34: the bytes scanned
                raise HTTPException(404, "Attachment not found")
            if message.get("participant_reply_v1"):
                await authorize_asset_read(db, user, message, row)
            return Response(content, media_type=metadata["type"], headers={"Cache-Control": "no-store, private", "Content-Disposition": "attachment; filename*=UTF-8''" + quote(metadata["name"])})
        # B34: pinned to the version scanned where the store keeps versions; where it keeps none, the link can't be.
        url = get_provider().prepare_read(key=row["storage_key"], ttl_minutes=15, **attachment_scan_evidence.pinned(row))
        await audit.record(action="message.attachment.read", user=user, request=request, resource_type="message", resource_id=message_id,
                           outcome="success", status_code=200, metadata={"attachment_id": attachment_id, "mime_type": row["mime_type"]}, _db=db)
        return {"url": url, "ttl_minutes": 15, "mime_type": row["mime_type"], "filename": row["filename"]}

    # ---------------- Service Requests ----------------

    def _arena_end_time(start: Optional[str], rental_duration: Optional[str]) -> str:
        duration_map = {
            "30_min": timedelta(minutes=30),
            "1_hour": timedelta(hours=1),
            "half_day": timedelta(hours=4),
            "full_day": timedelta(hours=8),
        }
        if not start:
            return ""
        try:
            base = datetime.combine(datetime.now(timezone.utc).date(), time.fromisoformat(start))
        except ValueError:
            return ""
        return (base + duration_map.get(rental_duration or "", timedelta(hours=1))).time().strftime("%H:%M")

    def _validate_service_request(body: ServiceRequestIn) -> None:
        if body.type != "arena_use":
            return
        allowed = {"30_min", "1_hour", "half_day", "full_day"}
        if body.rental_duration not in allowed:
            raise HTTPException(422, "Arena bookings must use 30 minutes, 1 hour, half day, or full day")
        if not body.requested_date:
            raise HTTPException(422, "Requested date is required for arena bookings")
        # FF-19-R004: a booking without a start time could never be checked
        # against other bookings, so every duration needs one.
        if not body.requested_time:
            raise HTTPException(422, "Start time is required for arena bookings")
        try:
            start = time.fromisoformat(body.requested_time) if re.fullmatch(r"\d{2}:\d{2}", body.requested_time) else None
        except ValueError:
            start = None
        if start is None:
            raise HTTPException(422, "Start time must be HH:MM")
        hours = {"30_min": 0.5, "1_hour": 1, "half_day": 4, "full_day": 8}[body.rental_duration]
        if start.hour * 60 + start.minute + hours * 60 >= 24 * 60:
            raise HTTPException(422, "An arena booking must end the same day; choose an earlier start or a shorter booking")

    @router.get("/service-requests")
    async def list_sr(user=Depends(get_current_user)):
        # Audit finding 15: the roles that approve a request see the barn's
        # list; everyone else sees the ones they raised.
        extra = {} if barn_scope.is_barn_lead(user) else {"requested_by": user.get("id")}
        # FD-27 (lead, #1700, 29 Nov 00:37Z): a request names a horse. A reader whom its owner removed sees no request
        # on it but their own, and that one only as they sent it, by the rule the editor sources share
        # (core/service_request_fence). For everyone the fence doesn't reach the query is unchanged.
        extra, fenced = await service_request_fence.reader_scope(db, user, extra)
        rows = await list_collection("service_requests", barn_filter(user, extra), sort_field="created_at")
        return service_request_fence.as_the_reader_may_see(rows, fenced)

    @router.post("/service-requests")
    async def create_sr(body: ServiceRequestIn, request: Request, user=Depends(get_current_user)):
        _validate_service_request(body)
        doc = body.model_dump()
        horse = await db.horses.find_one(horse_read_filter(user, {"id": body.horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found")
        # G1 A14 (V5F-068): an owner's arena request comes through this route
        # (structured, so approval books the arena) and only for a horse that
        # is theirs: owner, guardian or active lessee. Others 404, no leak.
        # FD-2026-10-02-43 item 4: the same rule for every role that is not staff. Staff may ask about any horse; whether
        # it is theirs says if the request is their own or the barn's, which deleting their account reads.
        staff, uid = barn_scope.is_barn_staff(user), user.get("id")
        from core import care_item_instructions as cii  # B7-5: a verified guardian, never the record alone
        # Cheapest first: the horse's own fields, then the lease, then the guardian lookup.
        mine = (
            is_owner_of(user, horse)
            or horse.get("rider_user_id") == uid
            or uid in (horse.get("rider_user_ids") or [])
            or await is_active_lessee(db, user, horse)  # FF-07-R004: the lease decides
            or (staff and await lease_stood(db, uid, horse["id"], _now_utc()))  # it gives them no access
            or await cii.guardian_of_minor_owner(db, user, horse, horse.get("barn_id") or "")
            # The same gate as authorize_horse, last as it can refuse. It doesn't refuse staff, who may ask either way.
            or await asks_from_an_owner_record(db, user, horse, refuse_a_minor=not staff)
        )
        if not mine and not staff:
            raise HTTPException(404, "Horse not found")
        if "lesson" in (body.type or "").lower():  # the type is free text, and a minor on the staff is still a minor
            from core import lesson_booking_requests
            await lesson_booking_requests.refuse_a_minor(db, user)
        doc["horse_name"] = horse["name"] if horse else None
        doc.update({
            "id": new_id(),
            "requested_by": user["id"],
            "requester_name": user["full_name"],
            service_request_fence.REQUESTED_AS: service_request_fence.OWNER if mine else service_request_fence.STAFF,
            "status": "pending",
            "created_at": _iso(_now_utc()),
        })
        stamp_barn(user, doc)
        if (body.type or "").strip().lower() in {"event_signup", "community_program_signup"}:
            students = await _students_for_subjects(
                user=user,
                student_profile_id=body.student_profile_id,
                horse=horse,
            )
            guard_scope = _guarded_scope_reference(
                WORKFLOW_EVENT_SIGNUP,
                students,
                body.guardian_guard_scope_reference or (f"event:{body.event_id}" if body.event_id else None),
                f"service_request:{doc['id']}",
            )
            gate = await _enforce_guarded_students(
                students=students,
                workflow=WORKFLOW_EVENT_SIGNUP,
                scope_reference=guard_scope,
                policy_version=body.event_policy_version or "event-signup-v1",
                expected_state_token=body.guardian_state_token,
                action="service_request.event_signup.create",
                request=request,
                user=user,
            )
            doc["guardian_guard_scope_reference"] = guard_scope
            doc["guardian_guard_policy_version"] = body.event_policy_version or "event-signup-v1"
            doc["guardian_guard_state_token"] = gate.get("state_token")
        from core.service_editor_commands import active_command
        command=active_command.get()
        if command:doc.update({'_id':command['id'],'id':command['id'],'recovery_request_id':command['request_id']})
        await db.service_requests.insert_one(doc)
        return service_request_fence.shown(clean(doc))

    @router.post(
        "/service-requests/{sr_id}/approve",
        dependencies=[Depends(require_capability("service_request:approve", get_current_user))],
    )
    async def approve_sr(sr_id: str, request: Request, user=Depends(get_current_user)):
        require(user, "service_request:approve")
        # FD-27 (lead, #1700, 29 Nov 01:38Z): a request on a horse whose owner removed the decider is answered as an id
        # that does not exist, before the status check, so the 409 never names its status.
        scope = barn_filter(user, {"id": sr_id, **(await service_request_fence.decision_clause(db, user))})
        existing = await db.service_requests.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Service request not found")
        # #1780 (lead, #1700, 17 Dec): the delegator's reach too, before the status is read
        await service_request_fence.require_decision_reach(db, user, "service_request:approve", existing)
        if existing.get("status") != "pending":
            raise HTTPException(409, f"Request is already {existing.get('status')}")
        now = _iso(_now_utc())
        arena_data = None
        if existing.get("type") == "arena_use":
            arena_data = {
                "arena_name": existing.get("arena_name") or "Arena",
                "title": f"Arena rental · {existing.get('requester_name') or 'Owner'}",
                "date": existing.get("requested_date") or "",
                "start_time": existing.get("requested_time") or "",
                "end_time": _arena_end_time(existing.get("requested_time"), existing.get("rental_duration")),
                "rental_duration": existing.get("rental_duration") or "",
                "status": "reserved",
                "visibility": "shared_with_owners",
                "horse_name": existing.get("horse_name") or "",
                "owner_name": existing.get("requester_name") or "",
                "notes": existing.get("details") or "",
                "source_request_id": sr_id,
            }
        if (existing.get("type") or "").strip().lower() in {"event_signup", "community_program_signup"}:
            horse = None
            if existing.get("horse_id"):
                horse = await db.horses.find_one(horse_read_filter(user, {"id": existing["horse_id"]}), {"_id": 0})
            students = await _students_for_subjects(
                user=user,
                student_profile_id=existing.get("student_profile_id"),
                horse=horse,
            )
            gate = await _enforce_guarded_students(
                students=students,
                workflow=WORKFLOW_EVENT_SIGNUP,
                scope_reference=existing.get("guardian_guard_scope_reference")
                or (f"event:{existing.get('event_id')}" if existing.get("event_id") else f"service_request:{sr_id}"),
                policy_version=existing.get("guardian_guard_policy_version") or existing.get("event_policy_version") or "event-signup-v1",
                expected_state_token=existing.get("guardian_guard_state_token"),
                action="service_request.event_signup.approve",
                request=request,
                user=user,
            )
            await db.service_requests.update_one(
                scope,
                {"$set": {"guardian_guard_state_token": gate.get("state_token")}},
            )
        from core.service_editor_commands import active_command
        command=active_command.get()
        from core.service_editor_commands import version as service_version
        projection=None
        if arena_data:
            block_id=service_version([existing.get('barn_id'),sr_id,'approved-arena-reservation'])
            projection={'state':'pending','block':{'_id':block_id,'id':block_id,'barn_id':existing.get('barn_id') or resolve_barn_id(user),'data':arena_data,'created_at':now,'updated_at':now,'created_by':user['id'],'updated_by':user['id']}}
        fields = {**({"recovery_decision":command} if command else {}),"status": "approved",
                  "approved_at": now,"approved_by_user_id": user["id"]}
        if projection:
            from core import arena_admission
            await arena_admission.approve_request(db,existing,fields,projection)
        else:
            changed = await db.service_requests.update_one({**scope,"status":"pending"}, {"$set": fields})
            if not changed.matched_count:raise HTTPException(409,"The request changed before approval")
        await audit.record(
            action="service_request.approved", user=user, request=request,
            resource_type="service_request", resource_id=sr_id,
            metadata={"type": existing.get("type")},
        )
        approved = await db.service_requests.find_one(scope, {"_id": 0})
        from core.arena_request_notices import finish_decision
        return service_request_fence.shown(await finish_decision(db, approved, "approved"))

    @router.post(
        "/service-requests/{sr_id}/decline",
        dependencies=[Depends(require_capability("service_request:decline", get_current_user))],
    )
    async def decline_sr(sr_id: str, request: Request, body: Optional[DeclineSRBody] = None,
                          user=Depends(get_current_user)):
        require(user, "service_request:decline")
        # FD-27 (lead, #1700, 29 Nov 01:38Z): as for approval, a request on a fenced horse is an id that does not exist.
        scope = barn_filter(user, {"id": sr_id, **(await service_request_fence.decision_clause(db, user))})
        existing = await db.service_requests.find_one(scope, {"_id": 0, "status": 1, "horse_id": 1})
        if not existing:
            raise HTTPException(404, "Service request not found")
        # #1780 (lead, #1700, 17 Dec): as for approval, with decline's own delegators
        await service_request_fence.require_decision_reach(db, user, "service_request:decline", existing)
        if existing.get("status") != "pending":
            raise HTTPException(409, f"Request is already {existing.get('status')}")
        # A decline without a note says so; no reason is invented for it.
        reason = ((body.reason if body else None) or "").strip() or None
        from core.service_editor_commands import active_command
        command=active_command.get()
        changed = await db.service_requests.update_one(
            {**scope,"status":"pending"},
            {"$set": {
                **({"recovery_decision":command} if command else {}),"status": "declined",
                "declined_at": _iso(_now_utc()),
                "declined_by_user_id": user["id"],
                "decline_reason": reason[:500] if reason else None,
            }},
        )
        if not changed.matched_count:raise HTTPException(409,"The request changed before decline")
        await audit.record(
            action="service_request.declined", user=user, request=request,
            resource_type="service_request", resource_id=sr_id,
            metadata={"reason_provided": bool(reason)},
        )
        declined = await db.service_requests.find_one(scope, {"_id": 0})
        from core.arena_request_notices import finish_decision
        return service_request_fence.shown(await finish_decision(db, declined, "declined"))

    # ---------------- Incidents ----------------

    @router.get("/incidents")
    async def list_incidents(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        """Staff read the whole rows. Anyone else reads each through the allowed fields of ``core.incident_reading``
        (FF-41-R003 PR 1). ``horse_id`` narrows the list to one horse, for the Incidents part of the owner's page."""
        clause = await _incident_reader_clause(user)
        if horse_id:
            clause = {"$and": [clause, {"horse_id": horse_id}]}  # the clause carries its own horse_id fence
        rows = await list_collection("incidents", barn_filter(user, clause), sort_field="occurred_at")
        if barn_scope.is_barn_staff(user):
            return rows
        own = await barn_scope.own_horse_ids(db, user, resolve_barn_id(user))
        return [incident_reading.view_for(row, own) for row in rows]

    # ---- G1 WS-E incidents and welfare (ES-FEAT-INCIDENT-004, -005, -011, -012, -013) ----

    def _validate_incident_facts(body: IncidentIn) -> None:
        if body.type == "medication_error":
            facts = body.medication_error or {}
            if not (facts.get("medication_name") or "").strip():
                raise HTTPException(422, "A medication error names the medication involved")
            if not (facts.get("dose_given") or "").strip():
                raise HTTPException(422, "A medication error records what was actually given")
        if body.type == "loose_horse":
            facts = body.loose_horse or {}
            if not (facts.get("last_seen_location") or "").strip():
                raise HTTPException(422, "A loose-horse report records where the horse was last seen")
            if facts.get("containment") not in ("loose", "contained", "unknown"):
                raise HTTPException(422, "A loose-horse report says whether the horse is contained")

    async def _incident_reader_clause(user: Dict[str, Any]) -> Dict[str, Any]:
        """Audit finding 5 (2 Oct 2026): staff read the barn's incidents; anyone
        else reads the ones they reported or that concern their own horse.
        FD-27 (FF-41-R001, #1700): never an incident about a horse whose owner
        removed the reader, for the list and every route that reads one first."""
        fence = await fence_clause(db, user, "horse_id")
        if barn_scope.is_barn_staff(user):
            return fence
        uid = user.get("id")
        own = await barn_scope.own_horse_ids(db, user, resolve_barn_id(user))
        return {"$or": [{"reported_by_user_id": uid}, {"horse_id": {"$in": own}}], **fence}

    async def _incident_or_404(incident_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
        row = await db.incidents.find_one(barn_filter(user, {"id": incident_id, **(await _incident_reader_clause(user))}), {"_id": 0})
        if not row:
            raise HTTPException(404, "Incident not found")
        return row

    async def _emergency_contacts_for(user: Dict[str, Any], horse_name: Optional[str]) -> List[Dict[str, Any]]:
        """The barn's emergency contacts (feature-module records), the incident's
        horse's own contacts first, then the barn-wide ones, by priority."""
        rows = await db.emergency_contacts.find(barn_filter(user, {"archived_at": {"$exists": False}}), {"_id": 0}).to_list(200)
        wanted = (horse_name or "").strip().lower()
        out = []
        for row in rows:
            data = row.get("data") or {}
            contact_horse = (data.get("horse_name") or "").strip().lower()
            scope = "horse" if wanted and contact_horse == wanted else ("barn" if not contact_horse else None)
            if scope is None:
                continue
            out.append({"id": row.get("id"), "scope": scope, "person_name": data.get("person_name"), "relationship": data.get("relationship"),
                        "phone": data.get("phone"), "priority": data.get("priority"), "notes": data.get("notes")})
        return sorted(out, key=lambda c: (0 if c["scope"] == "horse" else 1, float(c["priority"]) if isinstance(c.get("priority"), (int, float)) else 99))

    def _evidence_hash(entry: Dict[str, Any]) -> str:
        import hashlib
        material = "|".join(str(entry.get(k) or "") for k in ("kind", "text", "url", "document_id", "recorded_by_user_id", "recorded_at"))
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    @router.get("/incidents/{incident_id}")
    async def read_incident(incident_id: str, user=Depends(get_current_user)):
        row = await _incident_or_404(incident_id, user)
        if not barn_scope.is_barn_staff(user):  # FF-41-R003 PR 1: the allowed fields, and the care it stopped
            return await _read_for_non_staff(row, user)
        # Evidence statements and the barn's emergency contacts (other
        # families' names and phones) are the staff's working file.
        evidence = await db.incident_evidence.find(barn_filter(user, {"incident_id": incident_id}), {"_id": 0}).sort(
            "recorded_at", 1).to_list(500)
        return {
            **clean(row),
            "care_exceptions": await _care_exceptions_for_reader(row, user),
            "evidence": evidence,
            "emergency_contacts": await _emergency_contacts_for(user, row.get("horse_name")),
            "escalation_levels": list(INCIDENT_ESCALATION_LEVELS),
            "safety_stops": await _lesson_stops(user, row),
            "owners_told": await incident_owner_notices.told(db, row),  # FF-41-R003 PR 2: who was told, and when
        }

    async def _read_for_non_staff(row: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
        """What someone who isn't barn staff reads of an incident: GET /incidents/{id}, and every write's answer to
        them, which never shows more than that read (#2229, lead 8023802158)."""
        own = await barn_scope.own_horse_ids(db, user, resolve_barn_id(user))
        return {**incident_reading.view_for(row, own), "care_exceptions": await _care_exceptions_for_reader(row, user)}

    async def _written(incident_id: str, user: Dict[str, Any], **staff_extra: Any) -> Dict[str, Any]:
        """A write's answer: staff read the whole row (and anything the route adds); anyone else, their own read."""
        row = await _incident_or_404(incident_id, user)
        if not barn_scope.is_barn_staff(user):  # a delegate who isn't staff
            return await _read_for_non_staff(row, user)
        return {**clean(row), **staff_extra}

    async def _care_exceptions(incident_id: str, user: Dict[str, Any]) -> List[Dict[str, Any]]:
        """What the incident stopped. They live in their own collection, not on the incident row, because everyone who
        reads that row isn't someone who reads this care. ``stands`` is false once the task's record has moved on."""
        rows = await db.incident_care_exceptions.find(barn_filter(user, {"incident_id": incident_id}), {"_id": 0}).sort(
            "at", 1).to_list(200)
        fenced = await fenced_horse_ids(db, user)
        if fenced and rows:  # FD-27: an incident with no horse can stop a fenced horse's care; that row isn't shown
            hidden = await db.tasks.find(barn_filter(user, {"id": {"$in": [row["task_id"] for row in rows]},
                                                            "linked_horse_ids": {"$in": fenced}}),
                                         {"_id": 0, "id": 1}).to_list(200)
            rows = [row for row in rows if row["task_id"] not in {task["id"] for task in hidden}]
        live = await db.task_completions.find(barn_filter(user, {
            "id": {"$in": [row["completion_id"] for row in rows]}, "voided": {"$ne": True},
            "outcome": {"$in": ["skipped", "refused"]}}), {"_id": 0, "id": 1}).to_list(200)
        standing = {row["id"] for row in live}
        return [{**row, "stands": row["completion_id"] in standing} for row in rows]

    async def _care_exceptions_for_reader(incident: Dict[str, Any], user: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Staff and the horse's owner side read them, as they read that care. Someone who reported an incident on another
        family's horse doesn't."""
        if not barn_scope.is_barn_staff(user):
            from core.care_item_instructions import speaks_for_horse
            horse_id = incident.get("horse_id")
            horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0}) if horse_id else None
            if not horse or not await speaks_for_horse(db, user, horse, resolve_barn_id(user)):
                return []
        return await _care_exceptions(incident["id"], user)

    async def _lesson_stops(user: Dict[str, Any], incident: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The stops raised on the session this incident interrupted. The stop stays the lesson's own record."""
        if not incident.get("lesson_id") or not barn_scope.is_barn_lead(user):  # as /safety-stops: they name riders
            return []
        return await db.safety_stops.find(barn_filter(user, {"lesson_id": incident["lesson_id"]}), {"_id": 0}).to_list(20)

    @router.post("/incidents/{incident_id}/care-exceptions")
    async def record_care_exception(incident_id: str, body: IncidentCareExceptionIn, request: Request,
                                    user=Depends(get_current_user)):
        """FF-41-R002: an incident stopped this task, so it closes as skipped with the reason, through the Task Engine and
        under the caller's own authority. It can't record the care as done, and it changes no medication or turnout plan."""
        from task_engine import SkipBody, TaskEngine, TERMINAL_TASK_STATUSES
        barn_scope.require_barn_staff(user)
        incident = await _incident_or_404(incident_id, user)
        reason = body.reason.strip()
        if not reason:
            raise HTTPException(422, "A reason is required")
        task = await db.tasks.find_one(barn_filter(user, {"id": body.task_id}), {"_id": 0})
        horse_ids = (task or {}).get("linked_horse_ids") or []
        if not task or set(horse_ids) & set(await fenced_horse_ids(db, user)):
            raise HTTPException(404, "Task not found")
        if incident.get("horse_id") and incident["horse_id"] not in horse_ids:
            raise HTTPException(409, "That task isn't for this incident's horse")
        if task.get("category") in ("turnout_out", "turnout_in"):
            raise HTTPException(409, "Record turnout on the turnout board, where the plan is checked")
        # Every try for this task and incident: a live one is a retry, or a skip whose incident write failed. A void
        # ends a try, so the same exception can be recorded again.
        prefix = f"incident-{incident_id}-{body.task_id}-"
        tries = await db.task_completions.find(barn_filter(user, {
            "task_id": body.task_id, "client_completion_id": {"$regex": f"^{re.escape(prefix)}"}}), {"_id": 0}).to_list(50)
        completion = next((row for row in tries if not row.get("voided")), None)
        if completion:
            recorded = await db.incident_care_exceptions.find_one({"_id": completion["id"]}, {"_id": 0})
            if recorded:
                return {**clean(incident), "care_exceptions": await _care_exceptions(incident_id, user),
                        "care_exception": recorded, "duplicate": True}
            if completion.get("outcome") not in ("skipped", "refused"):  # corrected since, so it no longer says not done
                raise HTTPException(409, "That task is already recorded")
        if incident.get("status") == "resolved":
            raise HTTPException(409, "A resolved incident can't take a care exception; report a new one")
        if not completion:
            if task.get("status") in TERMINAL_TASK_STATUSES:
                raise HTTPException(409, "That task is already recorded")
            substitute = (body.substitute_action or "").strip()
            result = await TaskEngine(db).skip_task(body.task_id, SkipBody(
                client_completion_id=f"{prefix}{len(tries)}", reason=reason,
                notes=f"{SUBSTITUTE_PREFIX}{substitute}" if substitute else None), user)
            if result.get("duplicate_note_appended"):  # someone recorded the task first; theirs stands
                raise HTTPException(409, "That task is already recorded")
            completion = result["completion"]
        notes = completion.get("notes") or ""
        exception = {"id": new_id(), "barn_id": resolve_barn_id(user), "incident_id": incident_id, "task_id": body.task_id,
                     "completion_id": completion["id"], "category": task.get("category"), "outcome": "not_done",
                     "reason": (completion.get("payload_actual") or {}).get("reason") or reason,
                     "substitute_action": notes.removeprefix(SUBSTITUTE_PREFIX) if notes.startswith(SUBSTITUTE_PREFIX) else None,
                     "by_user_id": completion.get("completed_by_user_id"), "at": completion.get("completed_at") or _iso(_now_utc())}
        written = await db.incident_care_exceptions.update_one(  # keyed on the completion, so a double submit writes one
            {"_id": completion["id"]}, {"$setOnInsert": exception}, upsert=True)
        if written.upserted_id is not None:
            await audit.record(action="incident.care_exception", user=user, request=request, resource_type="incident",
                               resource_id=incident_id, outcome="success", status_code=200,
                               metadata={"task_id": body.task_id, "category": task.get("category")}, _db=db)
        rows = await _care_exceptions(incident_id, user)
        return {**clean(incident), "care_exceptions": rows,
                "care_exception": next(row for row in rows if row["completion_id"] == completion["id"])}

    @router.post(
        "/incidents/{incident_id}/escalate",
        dependencies=[Depends(require_capability("incident:escalate", get_current_user))],
    )
    async def escalate_incident(incident_id: str, body: IncidentEscalateIn, request: Request, user=Depends(get_current_user)):
        """ES-FEAT-INCIDENT-012: an escalation is a recorded step (who, when,
        to whom, why) and every admin and barn manager in the barn is told."""
        row = await _incident_or_404(incident_id, user)
        if body.level not in INCIDENT_ESCALATION_LEVELS:
            raise HTTPException(422, "Escalation level must be manager, owner, vet or emergency_services")
        if row.get("status") == "resolved":
            raise HTTPException(409, "A resolved incident cannot be escalated; reopen it by reporting a new one")
        now = _iso(_now_utc())
        step = {"id": new_id(), "level": body.level, "note": (body.note or "").strip()[:1000], "by_user_id": user["id"],
                "by_name": user.get("full_name"), "at": now}
        await care_editor_commands.update_one(db, "incidents", barn_filter(user, {"id": incident_id}), {
            "$push": {"escalations": step},
            "$set": {"status": "escalated", "escalation_level": body.level, "escalated_at": now, "updated_at": now},
        })
        from core.barn_members import member_ids  # home barn and second-barn memberships, current accounts
        managers = await member_ids(db, resolve_barn_id(user), ["admin", "barn_manager"])
        if row.get("horse_id"):  # FD-27: never a notice about a horse whose owner removed the reader
            from core.horse_ledger_grants import FENCE_FIELDS, is_removed_custodian
            horse = await db.horses.find_one({"id": row["horse_id"]}, {"_id": 0, **FENCE_FIELDS}) or {}
            managers = [uid for uid in managers if not is_removed_custodian({"id": uid}, horse)]
        from core.community_help import notify_users
        told = await notify_users(
            db, [uid for uid in managers if uid != user["id"]],
            event_type="incident.escalated", title=f"Incident escalated to {body.level.replace('_', ' ')}: {row.get('title')}",
            summary=(step["note"] or row.get("description") or "")[:240], barn_id=resolve_barn_id(user), resource_id=incident_id,
            horse_ids=[row["horse_id"]] if row.get("horse_id") else None,
        )
        if body.level == "owner":  # FF-41-R003 PR 2: the owner side is told too, as for an urgent report
            await incident_owner_notices.quietly(incident_owner_notices.tell_escalated, db, row, user["id"])
        await audit.record(action="incident.escalated", user=user, request=request, resource_type="incident", resource_id=incident_id,
                           outcome="success", status_code=200, metadata={"level": body.level, "managers_notified": told}, _db=db)
        return await _written(incident_id, user, managers_notified=told)

    @router.post(
        "/incidents/{incident_id}/resolve",
        dependencies=[Depends(require_capability("incident:resolve", get_current_user))],
    )
    async def resolve_incident(incident_id: str, body: IncidentResolveIn, request: Request, user=Depends(get_current_user)):
        row = await _incident_or_404(incident_id, user)
        if not (body.resolution or "").strip():
            raise HTTPException(422, "A resolution is required")
        if row.get("status") == "resolved":
            raise HTTPException(409, "Incident is already resolved")
        now = _iso(_now_utc())
        await care_editor_commands.update_one(db, "incidents", barn_filter(user, {"id": incident_id}), {"$set": {
            "status": "resolved", "resolution": body.resolution.strip()[:2000], "resolved_at": now,
            "resolved_by_user_id": user["id"], "resolved_by_name": user.get("full_name"), "updated_at": now}})
        await audit.record(action="incident.resolved", user=user, request=request, resource_type="incident", resource_id=incident_id,
                           outcome="success", status_code=200, metadata={"had_escalations": bool(row.get("escalations"))}, _db=db)
        return await _written(incident_id, user)

    @router.post(
        "/incidents/{incident_id}/evidence",
        dependencies=[Depends(require_capability("incident:evidence", get_current_user))],
    )
    async def add_incident_evidence(incident_id: str, body: IncidentEvidenceIn, request: Request, user=Depends(get_current_user)):
        """ES-FEAT-INCIDENT-013: evidence is append-only. Each entry is hashed
        with who recorded it and when; there is no route to edit or delete
        one, and preservation seals the set as it stood."""
        await _incident_or_404(incident_id, user)
        if body.kind not in INCIDENT_EVIDENCE_KINDS:
            raise HTTPException(422, "Evidence is a statement, a link or a document")
        text, url, doc_id = (body.text or "").strip(), (body.url or "").strip(), (body.document_id or "").strip()
        if body.kind == "statement" and not text:
            raise HTTPException(422, "A statement needs its text")
        if body.kind == "link" and not url.startswith(("http://", "https://")):
            raise HTTPException(422, "A link must start with http:// or https://")
        if body.kind == "document" and not doc_id:
            raise HTTPException(422, "A document reference needs the document id")
        now = _iso(_now_utc())
        entry = {"id": new_id(), "incident_id": incident_id, "kind": body.kind, "text": text[:5000] or None, "url": url or None,
                 "document_id": doc_id or None, "recorded_by_user_id": user["id"], "recorded_by_name": user.get("full_name"), "recorded_at": now}
        entry["sha256"] = _evidence_hash(entry)
        stamp_barn(user, entry)
        await db.incident_evidence.insert_one(entry)
        await care_editor_commands.update_one(db, "incidents", barn_filter(user, {"id": incident_id}), {"$inc": {"evidence_count": 1}, "$set": {"updated_at": now}})
        await audit.record(action="incident.evidence_added", user=user, request=request, resource_type="incident", resource_id=incident_id,
                           outcome="success", status_code=200, metadata={"kind": body.kind, "sha256": entry["sha256"]}, _db=db)
        if not barn_scope.is_barn_staff(user):  # their read shows no evidence, so the answer names only the entry
            return {**await _written(incident_id, user), "evidence_id": entry["id"]}
        return clean(entry)

    @router.post(
        "/incidents/{incident_id}/preserve",
        dependencies=[Depends(require_capability("incident:resolve", get_current_user))],
    )
    async def preserve_incident_evidence(incident_id: str, request: Request, user=Depends(get_current_user)):
        """Seal the evidence as it stands: a chain hash over every entry's
        hash in order, the count, who sealed it and when. Later entries are
        still accepted and shown as recorded after the seal."""
        import hashlib
        row = await _incident_or_404(incident_id, user)
        if row.get("preserved_at"):
            raise HTTPException(409, "Evidence was already preserved for this incident")
        entries = await db.incident_evidence.find(barn_filter(user, {"incident_id": incident_id}), {"_id": 0, "sha256": 1, "id": 1}).sort("recorded_at", 1).to_list(500)
        chain = hashlib.sha256("|".join(e["sha256"] for e in entries).encode("utf-8")).hexdigest()
        now = _iso(_now_utc())
        seal = {"preserved_at": now, "preserved_by_user_id": user["id"], "preserved_by_name": user.get("full_name"),
                "preserved_evidence_count": len(entries), "preserved_evidence_ids": [e["id"] for e in entries], "preserved_chain_sha256": chain}
        await care_editor_commands.update_one(db, "incidents", barn_filter(user, {"id": incident_id}), {"$set": {**seal, "updated_at": now}})
        await audit.record(action="incident.evidence_preserved", user=user, request=request, resource_type="incident", resource_id=incident_id,
                           outcome="success", status_code=200, metadata={"count": len(entries), "chain_sha256": chain}, _db=db)
        return await _written(incident_id, user)

    @router.post("/incidents")
    async def create_incident(body: IncidentIn, user=Depends(get_current_user)):
        if body.client_write_id is not None and not _fr.valid_client_write_id(body.client_write_id):
            raise HTTPException(422, "client_write_id must be a stable id of 6 to 128 characters.")
        barn_id = resolve_barn_id(user)
        repeat = await _fr.find_repeat(db, "incidents", barn_id, body.client_write_id)
        if repeat:
            _fr.require_replay_author(repeat, "reported_by_user_id", user)
            # FF-41-R003 PR 2: a repeat finishes the job, so a notice lost between the report and it is still sent.
            await incident_owner_notices.quietly(incident_owner_notices.tell_reported, db, repeat)
            fenced = bool(repeat.get("horse_id")) and repeat["horse_id"] in await fenced_horse_ids(db, user)
            if fenced or not barn_scope.is_barn_staff(user):
                # FD-27: the horse's owner removed the reporter since, so the replay is their own receipt (what they
                # sent), never what others have added to the incident. FF-41-R003 PR 1: so is anyone's who isn't staff,
                # since escalation notes and other people's names are the staff's.
                sent = {key: repeat.get(key) for key in IncidentIn.model_fields if key in repeat}
                return {**sent, "id": repeat["id"], "horse_name": None if fenced else repeat.get("horse_name"),
                        "reported_by": repeat.get("reported_by"),
                        "reported_by_user_id": repeat.get("reported_by_user_id"),
                        "created_at": repeat.get("created_at"), "duplicate": True}
            return {**clean(repeat), "duplicate": True}
        doc = body.model_dump()
        queued = _fr.is_queued_write(doc)
        from core.quick_add_commands import refusal_writes_nothing
        async with refusal_writes_nothing():  # a pure check of the report's own facts
            _validate_incident_facts(body)
            if body.lesson_id and not await db.lessons.find_one(barn_filter(user, {"id": body.lesson_id}), {"_id": 1}):
                if not queued:
                    raise HTTPException(404, "Lesson not found")
                # A queued safety report is never dropped: nobody is there to fix the link, so it stays beside the report.
                doc["lesson_id_unmatched"] = doc.pop("lesson_id")
        if not queued:
            doc.pop("client_write_id", None)
            doc.pop("queued_at", None)
        if body.horse_id:
            horse = await db.horses.find_one(horse_read_filter(user, {"id": body.horse_id}), {"_id": 0, "name": 1})
            doc["horse_name"] = horse["name"] if horse else None
        else:
            doc["horse_name"] = None
        fenced = bool(body.horse_id) and body.horse_id in await fenced_horse_ids(db, user)
        doc.update({"id": new_id(),
                    "status": "open",
                    "reported_by": user["full_name"],
                    "reported_by_user_id": user["id"],
                    "escalations": [],
                    "created_at": _iso(_now_utc())})
        stamp_barn(user, doc)
        # WS-D4: a safety report is never dropped. A queued report that matches
        # one for the same horse within five minutes is written and also
        # flagged for review as a possible duplicate.
        possible = None
        if queued and body.horse_id:
            window = _fr.window_bounds(body.occurred_at, _fr.INCIDENT_WINDOW_MINUTES)
            if window:
                possible = await db.incidents.find_one(
                    barn_filter(user, {"horse_id": body.horse_id, "occurred_at": window,
                                       "client_write_id": {"$ne": body.client_write_id}}), {"_id": 0})
        await db.incidents.insert_one(doc)
        out = clean(doc)
        # FF-41-R003 PR 2: an Urgent or Emergency report tells the horse's owner side; a failure never loses it.
        await incident_owner_notices.quietly(incident_owner_notices.tell_reported, db, doc)
        if possible:
            held = await _fr.open_sync_conflict(
                db, kind="incident", barn_id=barn_id, horse_id=body.horse_id, existing=possible,
                incoming={k: v for k, v in doc.items() if k != "_id"}, client_write_id=body.client_write_id,
                queued_at=body.queued_at, user=user, compare_keys=("type", "title", "severity", "description"),
                incoming_written_id=doc["id"], item_label=body.type,
            )
            if not fenced:  # FD-27: held for staff review, but never tells a removed custodian of another incident
                out["possible_duplicate_conflict_id"] = held["id"]
        return out

    from core.finance_editor_commands import register as register_finance_editors
    register_finance_editors(router, db, get_current_user, "operations")

    from core import care_editor_commands as care_editors
    care_editors.register_source(router, db, get_current_user, "incident")
    async def incident_resolve_authority(body, user, context):
        from core.permissions import require as require_cap
        require_cap(user, "incident:resolve")
    # The direct routes' require_capability is a route dependency, which does not run when the editor calls the
    # callback: each action checks its own capability here (1 Nov 2026; before, escalate was covered only because
    # the editor's authorize checks incident:evidence and the two named the same roles).
    async def incident_escalate_authority(body, user, context):
        from core.permissions import require as require_cap
        require_cap(user, "incident:escalate")
    async def incident_evidence_authority(body, user, context):
        from core.permissions import require as require_cap
        require_cap(user, "incident:evidence")
    care_editors.bind(router, db, get_current_user, "incident", "escalate", escalate_incident, model=IncidentEscalateIn, arguments={"incident_id": "subject_id"}, validator=incident_escalate_authority)
    care_editors.bind(router, db, get_current_user, "incident", "resolve", resolve_incident, model=IncidentResolveIn, arguments={"incident_id": "subject_id"}, validator=incident_resolve_authority)
    care_editors.bind(router, db, get_current_user, "incident", "evidence", add_incident_evidence, model=IncidentEvidenceIn, arguments={"incident_id": "subject_id"}, validator=incident_evidence_authority)
    async def incident_care_exception_authority(body, user, context):
        barn_scope.require_barn_staff(user)  # the same check as the direct route, which the editor doesn't run
    care_editors.bind(router, db, get_current_user, "incident", "care_exception", record_care_exception,
                      model=IncidentCareExceptionIn, arguments={"incident_id": "subject_id"},
                      validator=incident_care_exception_authority,
                      project_result=lambda row: {"ok": True, "id": row["id"], "care_exception": row["care_exception"]})
    care_editors.bind(router, db, get_current_user, "incident", "preserve", preserve_incident_evidence, arguments={"incident_id": "subject_id"}, validator=incident_resolve_authority,
                      project_result=lambda row: {"ok": True, "id": row["id"], "preserved_evidence_count": row.get("preserved_evidence_count", 0)})

    from core.service_editor_commands import register as register_service_editors
    register_service_editors(router,db,get_current_user,create_sr,approve_sr,decline_sr,ServiceRequestIn,DeclineSRBody,_validate_service_request)
    # Review creates only a scheduling agreement proposal; existing lesson and
    # arena owners retain every calendar/approval/communication action.
    async def schedule_change_context(actor, lesson, arena_data, *, action="lesson.change_proposal"):
        rider = await db.riders.find_one(barn_filter(actor, {"id": lesson.get("rider_id")}), {"_id": 0})
        students = await _students_for_subjects(user=actor, student_profile_id=lesson.get("student_profile_id"), rider=rider)
        if not students:
            students = [{"id": "unresolved-lesson-participant", "barn_id": resolve_barn_id(actor), "minor_status": MINOR_STATUS_UNKNOWN}]
        scope = _guarded_scope_reference(WORKFLOW_LESSON_READY, students, lesson.get("guardian_guard_scope_reference"), f"lesson:{lesson['id']}")
        policy = lesson.get("guardian_guard_policy_version") or "lesson-ready-v1"
        # One recheck for the proposal context, the AI apply path and (when adopted) /reschedule.
        from core import lesson_conflicts
        result = await lesson_conflicts.recheck(db, actor, lesson, arena_data, students=students, scope_reference=scope,
                                                policy_version=policy, action=action)
        # C68: the lease's answer at the proposed time (a wall-clock start, read at the barn) is a blocker, and part of
        # what the proposal binds, so a proposal the lease would refuse never shows as ready to apply.
        from core import lesson_leases
        lease = await lesson_leases.lesson_refusal(db, lesson, start_time=f"{arena_data['date']}T{arena_data['start_time']}")
        result["version_material"] = {"rider": rider, **result["version_material"]}
        if lease:  # bound only when the lease refuses, so a proposal reviewed with no lease limit keeps its version
            result["blockers"] = [*result["blockers"], lease["code"]]
            result["version_material"]["lease"] = lease["code"]
        return result

    from routes.schedule_change_proposals import build_router as schedule_proposals_router
    async def apply_proposed_move(actor, lesson, *, start_time, duration_min, reason, request, provenance):
        # The same scoped compare-and-set write as /lessons/{id}/reschedule.
        from core.finance_editor_commands import assert_source_record
        assert_source_record("lessons", lesson)
        scope = await _session_scope(actor, lesson["id"])
        return await _move_lesson(scope, lesson, start_time=start_time, duration_min=duration_min, reason=reason,
                                  user=actor, request=request, provenance=provenance)

    router.include_router(schedule_proposals_router(db=db, get_current_user=get_current_user, domain_context=schedule_change_context,
                                                    apply_move=apply_proposed_move))
    return router
