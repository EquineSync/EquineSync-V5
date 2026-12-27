"""routes/care.py — care records: owners, riders, medications,
vet, farrier, injuries, wellness, feed-tasks.

Phase-F final sweep extraction (Feb 20 2026). All handlers are trivial
CRUD over MongoDB collections; they share the `list_collection`, `clean`
and `new_id` helpers from server.py. Models live here too because they
are not shared with any other route module.

Note: horse-profile CRUD was extracted to `routes/horses.py` in Phase 3C.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from pymongo.errors import DuplicateKeyError

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from core import field_reliability as _fr
from pydantic import BaseModel, EmailStr, Field, FiniteFloat

from core.provider_access import (
    grant_care_filter,
    is_provider_user,
    provider_grants,
    require_provider_horse_access,
)
from core.schedule_conflict import classify_schedule_conflict
from core.authorship import AUTHOR_FIELDS, SNAPSHOT_FIELDS, author_snapshot, strip_snapshot, without_snapshot  # FF-06-R008, 14d
from core.authorship import authors_for_the_owner_side
from core.horse_scope import care_read_filter, fenced_horse_ids, horse_read_filter
from core import clinical_correction_requests, clinical_corrections, dose_corrections, medication_orders, vet_records
from core.medication_orders import MedicationIn  # moved to the one order path; kept importable here
from core import medication_givers
from core.tenancy import barn_filter, resolve_barn_id, stamp_barn
from core import audit, barn_scope, billing_access, care_task_outcomes, health_module_fence, rider_access
from core.care_task_outcomes import MED_OCCURRENCE_FIELD


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


# ---------------- Models ----------------

class OwnerIn(BaseModel):
    full_name: str
    email: Optional[EmailStr] = None
    phone: Optional[str] = None
    horses: Optional[List[str]] = []
    photo_url: Optional[str] = None


class OnboardingOwnerIn(OwnerIn):
    # Descriptive contact/billing preferences are not payment mandates or
    # signed-waiver evidence. The old wizard silently dropped these fields.
    emergency_contact: Optional[str] = None
    billing_preferences: Optional[str] = None


class RiderIn(BaseModel):
    full_name: str
    age: Optional[int] = None
    birthdate: Optional[str] = None
    minor_status: Optional[str] = None
    student_profile_id: Optional[str] = None
    skill_level: str = "beginner"
    goals: Optional[str] = None
    trainer_id: Optional[str] = None
    emergency_contact: Optional[str] = None
    photo_url: Optional[str] = None


class RiderProfileLinkIn(BaseModel):
    student_profile_id: Optional[str] = Field(max_length=256)
    expected_version: int = Field(ge=0)
    request_id: str = Field(min_length=6, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")


class RiderAgeIn(BaseModel):
    """F-25-1: record or correct a rider's age or date of birth. A correction (an age already on record) needs a
    reason (founder answer 23; core/barn_age_corrections)."""
    age: Optional[int] = None
    birthdate: Optional[str] = None
    reason: Optional[str] = Field(None, max_length=500)


class RiderAccountIn(BaseModel):
    """The account that pays for an adult rider (an owner or a parent in the
    barn), or null to clear it. A minor is reached only through a verified
    guardian link, never through this."""
    account_user_id: Optional[str] = None


class MedLogIn(BaseModel):
    medication_id: str
    scheduled_time: str
    status: str
    notes: Optional[str] = None
    allow_schedule_conflict: bool = False
    # Phase 6B: optional client-supplied idempotency key. When provided, repeat
    # posts with the same (barn, client_log_id) return the same log instead of
    # inserting a duplicate. Omitting it preserves the original insert behavior.
    client_log_id: Optional[str] = None
    # WS-D4 (FD-2026-09-20-06): the shared queue sends client_write_id and
    # queued_at; client_write_id doubles as client_log_id when that is absent.
    client_write_id: Optional[str] = None
    queued_at: Optional[str] = None


MED_LOG_NOTE_LIMIT = 5000
# A rider record's fields that only staff read (GET /riders): who made it (#1736).
_STAFF_ONLY_RIDER_FIELDS = frozenset({"created_by"})


class MedLogPatchIn(BaseModel):
    scheduled_time: Optional[str] = Field(None, max_length=64)
    status: Optional[str] = None
    notes: Optional[str] = None
    allow_schedule_conflict: bool = False
    reason: Optional[str] = Field(None, max_length=500)


class MedLogVoidIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)


class VetRecordIn(BaseModel):
    horse_id: str
    type: str
    title: str
    date: str
    vet_name: Optional[str] = None
    notes: Optional[str] = None
    document_url: Optional[str] = None
    cost: Optional[FiniteFloat] = 0


class VetRecordCreateIn(VetRecordIn):
    """A vet record create (FF-10-R010, G-007): ``request_id``, read only while CARE_ORDER_OPERATIONS_ENABLED is on
    (core/vet_records.py). A subclass, so VetRecordIn, which also validates clinical corrections, is unchanged. ``Any``,
    so a bad value reaches the module's own 422, and is still ignored with the switch off."""
    request_id: Optional[Any] = None


class InjuryIn(BaseModel):
    horse_id: str
    title: str
    description: Optional[str] = None
    status: str = "active"
    severity: str = "mild"
    start_date: Optional[str] = None
    rehab_plan: Optional[str] = None


class ClinicalCorrectionIn(BaseModel):
    """FF-06-R008-A: a "typed wrong" correction of a vet record or an injury (core/clinical_corrections.py)."""
    version: Any = None
    changes: Dict[str, Any]
    reason: Optional[str] = None
    evidence_url: Optional[str] = None
    evidence_on_file: bool = False
    request_id: Optional[str] = None   # FF-06-R008-B: the owner side's request this answers


class ClinicalMarkingIn(BaseModel):
    """FF-06-R008-A: entered in error, a duplicate, or recorded on the wrong horse."""
    version: Any = None
    state: str
    reason: Optional[str] = None
    replaced_by: Any = None
    request_id: Optional[str] = None   # FF-06-R008-B


class WellnessIn(BaseModel):
    horse_id: str
    appetite: int = 5
    water_intake: int = 5
    energy: int = 5
    body_condition: FiniteFloat = 5.0
    coat_quality: int = 5
    notes: Optional[str] = None
    status: str = "normal"


class FeedTaskIn(BaseModel):
    horse_id: str
    meal: str
    ration: str
    instructions: Optional[str] = None
    completed: bool = False
    completed_by: Optional[str] = None


def without_author(rows: List[Dict[str, Any]], *, keep_barn: Optional[str] = None) -> List[Dict[str, Any]]:
    """Who at a barn recorded an entry is that barn's own record: a provider never reads it, and a barn reading rows
    another barn kept (a horse that moved) doesn't either. ``keep_barn`` keeps the id and name on that barn's own rows.
    The author's role and organisation then (14d) go to the owner side only, so they leave every row here."""
    return [{k: v for k, v in row.items()
             if k not in (SNAPSHOT_FIELDS if keep_barn and row.get("barn_id") == keep_barn else AUTHOR_FIELDS)}
            for row in rows]


def build_router(*, db, get_current_user, list_collection, clean, new_id) -> APIRouter:
    from core.quick_add_commands import QuickAddRoute  # receipts for its Quick Add create route(s)
    router = APIRouter(tags=["care"], route_class=QuickAddRoute)

    _MED_LOG_STATUSES = {"scheduled", "given", "completed", "missed", "skipped", "voided"}
    _MED_LOG_TERMINAL_STATUSES = {"given", "completed", "missed", "skipped", "voided"}

    # ---------------- Phase 6A: care input integrity helpers ----------------
    # Validate that a referenced id belongs to the caller's barn BEFORE writing
    # a care record. Cross-barn and absent ids return the same generic 404 so
    # there is no existence leak (consistent with the 4E isolation contract).

    async def _provider_care_scope(user, horse_id: Optional[str] = None) -> Dict:
        grants = await provider_grants(db, user)
        if horse_id and not any(row.get("horse_id") == horse_id for row in grants):
            raise HTTPException(404, "Horse not found")
        return grant_care_filter(grants, horse_id)

    async def _care_scope(user, horse_id: Optional[str] = None) -> Dict:
        if is_provider_user(user):
            return await _provider_care_scope(user, horse_id)
        # FD-27 fence: a custodian the owner removed sees no rows for that horse.
        return await care_read_filter(db, user, horse_id=horse_id)

    async def _require_horse(user, horse_id: str) -> Dict:
        if is_provider_user(user):
            return await require_provider_horse_access(db, user, horse_id)
        horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0, "id": 1, "barn_id": 1, "name": 1})
        if not horse:
            raise HTTPException(404, "Horse not found")
        return horse

    def _reject_provider_care_write(user) -> None:
        if is_provider_user(user):
            raise HTTPException(403, "Service providers must use provider visit notes for RF10 care entries")
        # Audit finding 13 (2 Oct 2026): care entries are the barn staff's to
        # write. Before this any rider or owner could log a dose on any horse.
        barn_scope.require_barn_staff(user, "Only barn staff record care entries")

    def _validate_med_log_status(status: str) -> str:
        value = (status or "").strip().lower()
        if value not in _MED_LOG_STATUSES:
            raise HTTPException(422, "Medication log status invalid")
        return value

    def _validate_med_log_transition(current: str, requested: str) -> None:
        cur = _validate_med_log_status(current)
        nxt = _validate_med_log_status(requested)
        if cur == nxt:
            return
        if cur == "voided":
            raise HTTPException(422, "Voided medication logs cannot change status")
        if cur in _MED_LOG_TERMINAL_STATUSES and nxt != "voided":
            raise HTTPException(422, "Terminal medication logs cannot return to active status")

    _MED_LOG_GIVEN = frozenset({"given", "completed"})

    async def _meet_the_dose_hold(user, barn_id: str, horse_ids, status: str, before: Optional[str] = None, *,
                                  queued_at: Optional[str] = None, scheduled_time: Optional[str] = None) -> None:
        """C65 (the lead, 15 Nov 2026): recording a dose given here meets the urgent-instruction hold as marking its
        task done would, on the log's own horse (the medication's, stamped by the server, so exact). Only a dose
        that becomes given or completed; a log already given, a dose not given and a void are never held. A queued
        write's queue time is the device time, judged against the dose's scheduled time as a task's window is. These
        routes are kept, and held, until a later PR retires them (the lead: not before promotion 78)."""
        if status not in _MED_LOG_GIVEN or str(before or "").strip().lower() in _MED_LOG_GIVEN:
            return   # the stored status as _validate_med_log_status reads it: a held queued dose keeps " Given"
        ids = [h for h in dict.fromkeys(horse_ids or []) if isinstance(h, str) and h]
        if not ids:
            return
        from core import care_instruction_reviews
        from core.quick_add_commands import refusal_writes_nothing
        async with refusal_writes_nothing():   # a refusal here writes no log
            try:
                await care_instruction_reviews.require_reviewed(
                    db, user, barn_id, ids, "done", queued_at, {"scheduled_at": scheduled_time} if queued_at else None)
            except HTTPException as refusal:   # a dose, not a task: the same hold in words true of a dose
                detail = refusal.detail if isinstance(refusal.detail, dict) else {}
                if refusal.status_code == 409 and detail.get("code") == "instruction_review_required":
                    raise HTTPException(409, {**detail, "message": care_instruction_reviews.DOSE_HOLD_MESSAGE}) from None
                raise

    def _require_med_log_amender(user, existing_log: Dict) -> None:
        """C59: the person who logged the dose, within 24 hours of logging it, or barn management at any time."""
        dose_corrections.require_corrector(user, recorded_by=existing_log.get("completed_by"),
                                           recorded_at=existing_log.get("completed_at"))

    def _med_log_correction_reason(value: Optional[str]) -> str:
        return dose_corrections.require_reason(value)

    def _med_log_correction(existing: Dict, user, *, action: str, reason: str, after: Dict) -> Dict:
        """FF-10-R003: what changed, kept beside the record it changed, so a correction never loses what was first written."""
        return {"id": new_id(), "action": action, "reason": reason, "at": _iso(_now_utc()), "by_user_id": user.get("id"),
                "before": {key: existing.get(key) for key in after}, "after": after}

    def _med_log_for_reader(row: Dict, user) -> Dict:
        """How a record changed is for barn staff and the owner side (founder, 31 Oct 2026; FD-28; see list_med_logs). Anyone
        else who reads the record, such as a provider, a rider or a lessee, reads it as it stands. A held dose's review
        is barn management's (C56): anyone else reads it marked held, without the review."""
        if barn_scope.is_barn_staff(user):
            return row
        return {k: v for k, v in row.items() if k not in ("corrections", "void_reason", "giver_hold")}

    async def _owner_side_medication_ids(user, meds: List[Dict]) -> set:
        """Of these medications, those on a horse this person speaks for: riding or leasing it doesn't make them one."""
        from core import care_item_instructions as ci  # read when used: harnesses stub core modules
        ids = sorted({m["horse_id"] for m in meds if m.get("horse_id")})
        horses = await db.horses.find({"id": {"$in": ids}}, {"_id": 0}).to_list(len(ids) or 1)
        own = {h["id"] for h in horses if await ci.speaks_for_horse(db, user, h, h.get("barn_id") or "")}
        return {m["id"] for m in meds if m.get("id") and m.get("horse_id") in own}

    def _med_log_note_fits(note: Optional[str], existing: Dict) -> None:
        """A correction stores a note twice, so a row can't grow without limit. A longer note already on the record can
        still be corrected: fixing a word mustn't mean cutting a clinical record."""
        if len(note or "") > max(MED_LOG_NOTE_LIMIT, len(existing.get("notes") or "")):
            raise HTTPException(422, f"Keep this note under {MED_LOG_NOTE_LIMIT} characters.")

    async def _write_med_log_correction(user, existing: Dict, op: Dict) -> None:
        """Against the version read: two corrections made at once can't each record a stale "before"."""
        done = await db.medication_logs.update_one(
            barn_filter(user, {"id": existing["id"], "amended_at": existing.get("amended_at")}), op)
        if not done.matched_count:
            raise HTTPException(409, {"code": "medication_log_changed", "message": "This record just changed. Reload it and try again."})

    def _med_instant(scheduled_time: Optional[str]) -> Optional[str]:
        """One spelling per instant, so ``Z``, ``+00:00`` and ``.000`` name one dose. A time with no zone, or one that
        doesn't parse, is kept as written: the zone it meant can't be guessed."""
        try:
            moment = datetime.fromisoformat(str(scheduled_time).strip().replace("Z", "+00:00"))
            return moment.astimezone(timezone.utc).isoformat() if moment.tzinfo else scheduled_time
        except (TypeError, ValueError, OverflowError):  # near the calendar's ends a shift to UTC can't be made
            return scheduled_time

    def _med_occurrence(barn_id: Optional[str], medication_id: Optional[str], scheduled_time: Optional[str]) -> str:
        return f"{barn_id}|{medication_id}|{_med_instant(scheduled_time)}"

    def _med_log_field_paths(body: Dict) -> List[str]:
        return [f"medication_logs.{key}" for key in sorted(body.keys())]

    async def _emit_med_log_audit(med: Dict, user, *, action: str, field_paths: List[str]) -> None:
        await db.horse_ledger_audit.insert_one({
            "id": f"hla_{new_id()}",
            "horse_id": med.get("horse_id"),
            "barn_id": med.get("barn_id"),
            "ts": _iso(_now_utc()),
            "actor_user_id": user.get("id"),
            "actor_role": user.get("role"),
            "section": "medication_logs",
            "action": action,
            "field_paths": sorted(field_paths),
            "sensitivity": "staff_only",
            "owner_visible_eligible": False,
        })

    async def _require_medication(user, medication_id: str) -> Dict:
        if is_provider_user(user):
            grants = await provider_grants(db, user)
            med = await db.medications.find_one(
                {"id": medication_id, **grant_care_filter(grants)},
                {"_id": 0, "id": 1, "horse_id": 1, "barn_id": 1},
            )
            if not med:
                raise HTTPException(404, "Medication not found")
            return med
        med = await db.medications.find_one(barn_filter(user, {"id": medication_id}), {"_id": 0, "id": 1, "horse_id": 1, "barn_id": 1})
        if not med or med.get("horse_id") in await fenced_horse_ids(db, user, med.get("barn_id")):  # FD-27: no forward access
            raise HTTPException(404, "Medication not found")
        return med

    async def _require_log_medication(user, log: Dict) -> Dict:
        """The medication behind a log, answering as a missing log does: a fenced one mustn't confirm it exists."""
        try:
            return await _require_medication(user, log.get("medication_id"))
        except HTTPException as exc:
            if exc.status_code == 404:
                raise HTTPException(404, "Medication log not found")
            raise

    def _medication_log_conflict_row(row: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": row.get("id"),
            "medication_id": row.get("medication_id"),
            "scheduled_time": row.get("scheduled_time"),
            "status": row.get("status"),
        }

    async def _classify_medication_log_conflict(
        *,
        barn_id: str,
        medication_id: str,
        scheduled_time: str,
        allow_override: bool,
        exclude_log_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        query: Dict[str, Any] = {
            "barn_id": barn_id,
            "medication_id": medication_id,
            # The same instant written another way holds the dose through its key; older rows carry none.
            "$or": [{"scheduled_time": scheduled_time},
                    {MED_OCCURRENCE_FIELD: _med_occurrence(barn_id, medication_id, scheduled_time)}],
            # A voided log was administratively invalidated (never happened /
            # a duplicate entry) — it must not permanently block the slot it
            # was voided to free up. Mirrors task_engine's exclusion of
            # TERMINAL_TASK_STATUSES from its own overlap query.
            "status": {"$ne": "voided"},
        }
        if exclude_log_id:
            query["id"] = {"$ne": exclude_log_id}
        # C56 with FD-27: a dose held from a person whose access to the horse ended never blocks another dose for its
        # slot. It is noted on that dose ("noted"), so barn management sees both. Each is read on its own, so no
        # number of such doses can crowd out one that does block.
        apart = "giver_hold." + medication_givers.AFTER_ACCESS_ENDED
        overlaps = [_medication_log_conflict_row(row) for row in await db.medication_logs.find(
            {**query, apart: {"$ne": True}}, {"_id": 0}).sort("scheduled_time", 1).to_list(25)]
        held_apart = [_medication_log_conflict_row(row) for row in await db.medication_logs.find(
            {**query, apart: True}, {"_id": 0}).sort("scheduled_time", 1).to_list(25)]
        verdict = classify_schedule_conflict(
            overlaps=overlaps,
            allow_override=allow_override,
            reason="medication_schedule_overlap",
        )
        if held_apart:
            verdict["noted"] = classify_schedule_conflict(overlaps=held_apart, allow_override=False,
                                                          reason="medication_schedule_overlap")
        return verdict

    def _overlap_on_record(conflict: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """What a dose stored for a slot notes of the other doses there: an overlap that would block it, accepted;
        else the doses held from a person whose access ended; else nothing."""
        noted = conflict.get("noted")
        if conflict["state"] != "clear":
            kept = {k: v for k, v in conflict.items() if k != "noted"}
            return {**kept, "overlaps": kept["overlaps"] + noted["overlaps"]} if noted else kept
        return noted

    def _provider_medication_log_filter(meds: List[Dict]) -> Dict:
        clauses = [
            {"medication_id": row["id"], "barn_id": row["barn_id"]}
            for row in meds
            if row.get("id") and row.get("barn_id")
        ]
        if not clauses:
            return {"medication_id": "__no_provider_medications__"}
        return clauses[0] if len(clauses) == 1 else {"$or": clauses}

    # ---------------- Owners ----------------

    @router.get("/owners")
    async def list_owners(user=Depends(get_current_user)):
        if is_provider_user(user):
            return []
        # Audit finding 9 (2 Oct 2026): the directory (names, emails, phones) is
        # for management and trainers. Anyone else gets only the owner record
        # linked to their own account.
        if not barn_scope.is_barn_lead(user):
            uid = user.get("id")
            mine = {"$or": [{"user_id": uid}, {"owner_user_id": uid}, {"account_user_id": uid}, {"linked_user_id": uid}, {"user_ids": uid}]}
            return [clean(r) for r in await db.owners.find(barn_filter(user, mine), {"_id": 0}).sort("created_at", -1).to_list(50)]
        # Phase 6C: deterministic newest-first ordering (created_at desc).
        return await list_collection("owners", barn_filter(user), sort_field="created_at")

    @router.post("/owners")
    async def create_owner(body: OwnerIn, user=Depends(get_current_user)):
        if is_provider_user(user):
            raise HTTPException(403, "Service providers cannot manage owner records")
        barn_scope.require_barn_management(user, "Only barn management adds owner records")  # audit finding 9
        # Phase 6A: every referenced horse must belong to the caller's barn.
        for horse_id in (body.horses or []):
            await _require_horse(user, horse_id)
        doc = body.model_dump()
        doc.update({"id": new_id(), "created_at": _iso(_now_utc())})
        stamp_barn(user, doc)
        from core.quick_add_commands import insert_record as insert_quick_record
        await insert_quick_record(db,"owners",doc)
        return clean(doc)

    # ---------------- Riders ----------------

    @router.get("/riders")
    async def list_riders(user=Depends(get_current_user)):
        if is_provider_user(user):
            return []
        if user.get("role") in rider_access.RIDER_MANAGE_ROLES:
            rows = await db.riders.find(barn_filter(user), {"_id": 0}).sort("created_at", -1).to_list(length=500)
        else:
            related = await rider_access.riders_visible_to(
                db, user, guardian_authority_as_of=datetime.now(timezone.utc),
            )
            # The family projection withholds who created the rider record (#1736).
            rows = [{k: v for k, v in r.items() if k not in _STAFF_ONLY_RIDER_FIELDS} for r in related]
        # F-25-1: older records may carry no age; staff see which ones need it.
        return [{**r, "needs_age": rider_access.rider_needs_age(r)} for r in rows]

    @router.put("/riders/{rider_id}/age")
    async def set_rider_age(rider_id: str, body: RiderAgeIn, request: Request, user=Depends(get_current_user)):
        """Record or correct a rider's age or date of birth (F-25-1). Staff
        only. If the rider turns out to be a minor, a paying-account link is
        removed: a minor is reached through a verified guardian.

        A correction (founder answer 23; core/barn_age_corrections): a reason, a trainer only for riders in their
        programs, a required audit row with the old and new age and date before the change, and the guardians of a
        minor told (in a held task the response does not wait for). For a rider who is a minor today (or, with no age
        on the row, whose linked records say so), the barn may not move them to a looser band or bring their next
        birthday boundary within a year: EquineSync support's (founder 23-1). With IDENTITY_FEATURES=audit_context and
        correction_record_barn_age on, a correction also writes its correction record, with the change, in one
        transaction (FF-43-R004 PR 3d; core/barn_age_corrections.record_plan)."""
        if user.get("role") not in rider_access.RIDER_MANAGE_ROLES:
            raise HTTPException(403, "Only barn staff can edit rider records")
        rider = await db.riders.find_one(barn_filter(user, {"id": rider_id}), {"_id": 0})
        if not rider:
            raise HTTPException(404, "Rider not found")
        from core import barn_age_corrections as corrections
        from core.finance_editor_commands import assert_source_record, proven_update
        assert_source_record("riders", rider)
        status = rider_access.minor_status_for_rider_fields(body.age, body.birthdate)
        if status == "unknown":
            raise HTTPException(422, "Enter a valid age or date of birth")
        reason = corrections.reason_for(rider, body.reason)
        await corrections.refuse_if_not_theirs(db, user, rider)
        before = await corrections.before_for(db, rider)   # today's band, or the strictest linked record's
        old_status = before.band
        corrections.refuse_support_only(before, new_status=status, new_age=body.age,   # founder 23-1
                                        new_birthdate=body.birthdate)
        update = {"age": body.age, "birthdate": body.birthdate, "minor_status": status}
        if status != "adult" and rider.get("account_user_id"):
            update["account_user_id"] = None
        # The row's own fields the checks read are pinned (CodeRabbit on #1504): the row given another trainer, or
        # pointed at another profile or account, between the check and the write matches nothing, and the 409 below
        # refuses it. A change on the linked profile or account itself, or a trainer-client link ended meanwhile, is
        # not caught here.
        guard = corrections.write_guard(rider, barn_filter(user, {"id": rider_id}))

        if reason is None:
            changed = await db.riders.update_one(guard, proven_update({"$set": update}))
            if changed.matched_count != 1:
                raise HTTPException(409, "Rider identity changed; review the current record.")
            await audit.record(action="rider.age_recorded", user=user, resource_type="rider", resource_id=rider_id,
                               metadata={"minor_status": status, "account_unlinked": "account_user_id" in update})
        else:
            # FF-43-R004 PR 3d (IDENTITY_FEATURES=audit_context and correction_record_barn_age): the correction's
            # record, stored in one transaction with the change, and both audit rows naming it under the action id the
            # record carries. Either switch off: no record and no context, as before.
            record = context = None
            if corrections.records_on():
                record, context = corrections.record_plan(user, rider, update, reason,
                                                          await corrections.barn_authority(db, user, rider))
            async with corrections.answered_if_not_stored(), audit.required_action(
                    action=corrections.AUDIT_ACTION, user=user, request=request, resource_type="rider",
                    resource_id=rider_id,
                    metadata={"old_age": rider.get("age"), "old_birthdate": rider.get("birthdate"),
                              "old_minor_status": old_status, "new_age": body.age, "new_birthdate": body.birthdate,
                              "new_minor_status": status, "reason": reason,
                              "account_unlinked": "account_user_id" in update},
                    action_id=record["audit_action_id"] if record else None, context=context) as act:
                act.effect_started()   # R-420-02: the write can commit even if its acknowledgement is lost
                if record is None:
                    changed = await db.riders.update_one(guard, proven_update({"$set": update}))
                    applied = changed.matched_count == 1
                else:
                    from pymongo.errors import PyMongoError
                    try:
                        applied = await corrections.apply_with_record(db, guard, proven_update({"$set": update}),
                                                                      record)
                    except PyMongoError as error:
                        raise corrections.not_stored(act, error) from None
                if not applied:
                    act.external_started_at = None   # matched nothing, so nothing was written: a plain refusal
                    raise HTTPException(409, "Rider identity changed; review the current record.")
            if corrections.is_minor(old_status) or corrections.is_minor(status):
                async def tell():
                    import logging
                    log = logging.getLogger(__name__)
                    told, guardians, failed = 0, [], False
                    try:
                        guardians = await corrections.guardians_for_rider(db, {**rider, **update})
                        told = await corrections.tell_guardians(db, {**rider, **update}, guardians, new_status=status,
                                                                corrected_by=user)
                    except Exception:
                        failed = True   # not "no guardian": the read failed, so who should be told is unknown
                        log.exception("rider age correction: guardians of %s not told", rider_id)
                    if not guardians and not failed:
                        log.warning("rider age correction: rider %s has no guardian to tell", rider_id)
                    # Counts only, no names (lead, 15 Nov 2026): support can see whether anyone was told.
                    await audit.record(action=corrections.AUDIT_ACTION + ".notice", user=user, resource_type="rider",
                                       resource_id=rider_id,
                                       metadata={"guardians": len(guardians), "told": told,
                                                 **({"failed": True} if failed else {})})
                corrections.spawn(tell())
        from core import hlc_notices
        from core.minor_communication import _RIDER_USER_FIELDS
        await hlc_notices.an_age_was_recorded(db, user_ids=[rider.get(field) for field in _RIDER_USER_FIELDS])
        return {"id": rider_id, **update, "needs_age": False}

    @router.put("/riders/{rider_id}/account")
    async def set_rider_account(rider_id: str, body: RiderAccountIn, user=Depends(get_current_user)):
        """Link an adult rider to the account that pays for them, so that
        account can see the rider and buy lessons for them. Staff only."""
        from core.rider_account_authority import set_account
        account_id = (body.account_user_id or "").strip() or None
        result = await set_account(db, user, rider_id, account_id)
        await audit.record(action="rider.account_linked" if account_id else "rider.account_unlinked", user=user,
                           resource_type="rider", resource_id=rider_id, metadata={"account_user_id": account_id})
        return result

    @router.get("/rider-profile-links")
    async def rider_profile_link_directory(after: Optional[str] = None, rider_id: Optional[str] = None,
                                          limit: int = Query(50, ge=1, le=100),
                                          user=Depends(get_current_user)):
        from core import rider_profile_links
        return await rider_profile_links.directory(db, user, after, limit, rider_id)

    @router.get("/rider-profile-links/students")
    async def rider_profile_link_students(after: Optional[str] = None, limit: int = Query(50, ge=1, le=100),
                                         user=Depends(get_current_user)):
        from core import rider_profile_links
        return await rider_profile_links.students(db, user, after, limit)

    @router.put("/rider-profile-links/{rider_id}")
    async def change_rider_profile_link(rider_id: str, body: RiderProfileLinkIn, user=Depends(get_current_user)):
        from core import rider_profile_links
        return await rider_profile_links.write(db, user, rider_id, body.student_profile_id,
                                              expected=body.expected_version, request_id=body.request_id)

    @router.post("/riders")
    async def create_rider(body: RiderIn, user=Depends(get_current_user)):
        if is_provider_user(user):
            raise HTTPException(403, "Service providers cannot manage rider records")
        # Safeguarding, 2 Oct 2026: a rider record is created by the barn's staff.
        if user.get("role") not in rider_access.RIDER_MANAGE_ROLES:
            raise HTTPException(403, "Only barn staff can add rider records")
        # Phase 6A backlog (deferred): rider.trainer_id references a user/staff
        # record (cross-domain into `users`), outside the care-records boundary.
        # Validating trainer barn membership is tracked for a later phase.
        # F-25-1 (Directive 25): a rider with no age was accepted here and then
        # silently refused on every payment path, because an unknown age fails
        # closed. The age or date of birth is required at creation.
        status = rider_access.minor_status_for_rider_fields(body.age, body.birthdate)
        from core import student_profile_ties
        from core.quick_add_commands import refusal_writes_nothing
        async with refusal_writes_nothing():  # checks of the form's own fields, and one read; nothing is written yet
            if status == "unknown":
                raise HTTPException(422, "Enter the rider's age or date of birth. It decides whether a guardian is needed before any payment.")
            # #1736: the tie to a student profile is barn management's to write, to a current profile in this barn.
            tie = await student_profile_ties.check(db, user, body.student_profile_id, record="rider record")
        doc = body.model_dump()
        doc["student_profile_id"] = tie   # as checked: without surrounding spaces, or None
        doc["minor_status"] = status
        doc.update({"id": new_id(), "created_at": _iso(_now_utc()), "created_by": user.get("id")})
        stamp_barn(user, doc)
        from core.quick_add_commands import insert_record as insert_quick_record
        if tie:
            from core import rider_profile_links
            async with refusal_writes_nothing(also=(rider_profile_links.NoRiderInsert,)):
                await rider_profile_links.write(db, user, doc["id"], tie, new_rider=doc)
        else:
            await insert_quick_record(db, "riders", doc)
        return clean(doc)

    async def _authors_for_readers(user, rows):
        """Barn staff read who recorded their own barn's entries; anyone else only on a horse whose owner side they
        are (core/authorship.authors_for_the_owner_side)."""
        if barn_scope.is_barn_staff(user):
            return rows
        return await authors_for_the_owner_side(db, user, rows)

    # ---------------- Medications ----------------

    @router.get("/medications")
    async def list_meds(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        if is_provider_user(user):
            return without_author(await list_collection("medications", await _care_scope(user, horse_id), sort_field="created_at"))
        # Phase 6C: deterministic newest-first ordering (created_at desc).
        # FD-27 fence: fenced horses drop out; a fenced horse_id asked for is 404.
        return await _authors_for_readers(user, without_snapshot(await list_collection("medications", await care_read_filter(db, user, horse_id=horse_id), sort_field="created_at")))

    @router.post("/medications")
    async def create_med(body: medication_orders.MedicationOrderIn, user=Depends(get_current_user)):
        # The one order path (core/medication_orders.py); an accepted provider recommendation uses it too (20b).
        # request_id: FF-10-R010's retry, read there only while CARE_ORDER_OPERATIONS_ENABLED is on; givers: C56's, read
        # there only while CARE_ORDER_GIVERS_ENABLED is on.
        return await medication_orders.create_medication_order(
            db, user, horse={"id": body.horse_id}, fields=body.model_dump(exclude={"horse_id", "request_id", "givers"}),
            request_id=body.request_id, givers=body.givers)

    @router.get("/care/order-entry")
    async def order_entry(horse_id: str, user=Depends(get_current_user)):
        # C54 quick entry: whether the horse profile offers the order form to this person (404 while the switch is off).
        if not medication_orders.quick_entry_enabled():
            raise HTTPException(404, "Not found")
        return await medication_orders.quick_entry(db, user, horse_id)

    async def _giver_hold_scope(user) -> Dict:
        """The barn's held doses the reader may see. FD-27: none of a horse whose owner removed them, reached through
        the dose's horse and, as on the medication log list, its medication."""
        scope = barn_filter(user)
        fenced = await fenced_horse_ids(db, user)
        if fenced:
            fenced_meds = [m["id"] for m in await db.medications.find(
                barn_filter(user, {"horse_id": {"$in": fenced}}), {"_id": 0, "id": 1}).to_list(None)]
            scope = {**scope, "horse_id": {"$nin": fenced}, "medication_id": {"$nin": fenced_meds}}
        return scope

    @router.get("/care/giver-holds")
    async def list_giver_holds(user=Depends(get_current_user)):
        """C56 with C57: doses recorded by someone outside the order's givers, waiting for barn management's review
        (core/medication_givers; 404 while CARE_ORDER_GIVERS_ENABLED is off)."""
        if not medication_givers.enabled():
            raise HTTPException(404, "Not found")
        barn_scope.require_barn_management(user)
        return {"items": await medication_givers.held_doses(db, await _giver_hold_scope(user))}

    @router.post("/care/giver-holds/{log_id}/review")
    async def review_giver_hold(log_id: str, user=Depends(get_current_user)):
        """Barn management marks a held dose reviewed. The dose itself stands as recorded."""
        if not medication_givers.enabled():
            raise HTTPException(404, "Not found")
        barn_scope.require_barn_management(user)
        return clean(await medication_givers.review(db, await _giver_hold_scope(user), log_id, user))

    @router.get("/medication-logs")
    async def list_med_logs(medication_id: Optional[str] = None, user=Depends(get_current_user)):
        if is_provider_user(user):
            if medication_id:
                med = await _require_medication(user, medication_id)
                rows = await list_collection("medication_logs", {"medication_id": medication_id, "barn_id": med.get("barn_id")}, sort_field="scheduled_time")
                return [_med_log_for_reader(row, user) for row in rows]
            meds = await db.medications.find(await _care_scope(user), {"_id": 0, "id": 1, "barn_id": 1}).to_list(1000)
            if not meds:
                return []
            rows = await list_collection("medication_logs", _provider_medication_log_filter(meds), sort_field="scheduled_time")
            return [_med_log_for_reader(row, user) for row in rows]
        if not barn_scope.is_barn_staff(user):
            # Audit finding 12: a log row carries no horse id, so a non-staff
            # reader is scoped through the medications of their own horses.
            own_meds = await db.medications.find(await care_read_filter(db, user), {"_id": 0, "id": 1, "horse_id": 1}).to_list(1000)
            ids = [m["id"] for m in own_meds if m.get("id")]
            if medication_id and medication_id not in ids:
                return []
            rows = await list_collection(
                "medication_logs", barn_filter(user, {"medication_id": medication_id or {"$in": ids}}), sort_field="scheduled_time")
            owner_side = await _owner_side_medication_ids(user, own_meds)
            return [medication_givers.for_reader(row) if row.get("medication_id") in owner_side
                    else _med_log_for_reader(row, user) for row in rows]
        # Phase 6C: optional barn-scoped medication_id filter (parity with the
        # horse_id filter on the other care lists). A foreign/unknown id simply
        # returns an empty array (barn_filter scopes it) — no 404, no leak.
        extra = {"medication_id": medication_id} if medication_id else {}
        # FD-27: a log row carries no horse id, so the fence reaches it through its medication.
        fenced = await fenced_horse_ids(db, user)
        if fenced:
            fenced_meds = [m["id"] for m in await db.medications.find(
                barn_filter(user, {"horse_id": {"$in": fenced}}), {"_id": 0, "id": 1}).to_list(None)]
            if medication_id in fenced_meds:
                return []
            extra.setdefault("medication_id", {"$nin": fenced_meds})
        return await list_collection(
            "medication_logs", await care_read_filter(db, user, extra), sort_field="scheduled_time"
        )

    async def _dose_queued_before_access_ended(user, body: MedLogIn, med: Dict) -> Dict:
        """C56 with FD-27 (the main lead and the Care and Safety lead, 27 Dec 2026): a dose queued before the person's
        access to the horse ended (medication_givers.queued_before_access_ended) is recorded as theirs and held for
        barn management's review, as any held dose is. They get back their own receipt only, as the incident route
        gives one: what they sent, the dose's id, and who recorded it and when. No horse name, no order details, no
        held or review state, nothing others added; a repeat gives the same receipt and stores nothing twice. Anything
        here that main refuses for everyone, storing nothing, answers as the fence does, with nothing stored: the
        receipt or the fence's 404 are all they ever see. Only a dose given (given or completed) is held: a void, a
        miss or a skip from them meets the fence."""
        fence = HTTPException(404, "Medication not found")
        if body.client_write_id and not body.client_log_id:
            body.client_log_id = body.client_write_id
        sent = {k: v for k, v in body.model_dump().items() if k != "allow_schedule_conflict"}

        def receipt(row: Dict, repeat: bool) -> Dict:
            return {**sent, "id": row.get("id"), "completed_by": row.get("completed_by"),
                    "completed_at": row.get("completed_at"), **({"duplicate": True} if repeat else {})}

        key = barn_filter(user, {"client_log_id": body.client_log_id})
        try:
            sent_before = await db.medication_logs.find_one(key, {"_id": 0})
            if sent_before:
                _fr.require_replay_author(sent_before, "completed_by", user)
                await medication_givers.after_write(db, sent_before)   # whoever the first send missed
                return receipt(sent_before, True)
            if await _fr.held_repeat(db, kind="medication_log", barn_id=med["barn_id"],
                                     client_write_id=body.client_write_id, user=user):
                raise fence   # an earlier send of it is already held for staff
            instant = _med_instant(body.scheduled_time)
            # Someone else's voided dose held after their access ended never held the slot, so its void closes nothing.
            if any(_med_instant(row.get("scheduled_time")) == instant
                   and (not medication_givers.held_after_access_ended(row) or row.get("completed_by") == user["id"])
                   for row in await db.medication_logs.find(
                       barn_filter(user, {"medication_id": body.medication_id, "status": "voided"}),
                       {"_id": 0, "scheduled_time": 1, "giver_hold": 1, "completed_by": 1}).to_list(500)):
                raise fence   # the slot was voided since: never recorded again
            status = _validate_med_log_status(body.status)
            if status not in _MED_LOG_GIVEN:   # Q16 protects doses given: never a void, a miss or a skip here
                raise fence
            await _meet_the_dose_hold(user, med["barn_id"], [med.get("horse_id")], status,
                                      queued_at=body.queued_at, scheduled_time=body.scheduled_time)
            doc = {**sent, "status": status, "id": new_id(), "horse_id": med.get("horse_id"),
                   "completed_by": user["id"], "completed_at": _iso(_now_utc())}
            medication_givers.mark(doc, medication_givers.HELD, after_access_ended=True)
            stamp_barn(user, doc)
            # It holds no slot (never the occurrence key), so it never blocks another giver's dose. Every other dose
            # for the slot is noted on it, never a reason to lose it: management sees both.
            conflict = await _classify_medication_log_conflict(
                barn_id=med["barn_id"], medication_id=body.medication_id, scheduled_time=body.scheduled_time,
                allow_override=False)
            others = conflict["overlaps"] + (conflict.get("noted") or {}).get("overlaps", [])
            if others:
                noted = classify_schedule_conflict(overlaps=others, allow_override=False,
                                                   reason="medication_schedule_overlap")
                doc.update(schedule_conflict_state=noted["state"], schedule_conflict_details=noted)
            try:
                await db.medication_logs.update_one(key, {"$setOnInsert": doc}, upsert=True)
            except DuplicateKeyError:
                if not await db.medication_logs.find_one(key, {"_id": 1}):
                    raise
                # the same send landed first: its receipt, below
            row = await db.medication_logs.find_one(key, {"_id": 0})
            if row.get("id") != doc["id"]:
                _fr.require_replay_author(row, "completed_by", user)
                return receipt(row, True)
        except (HTTPException, DuplicateKeyError):
            raise fence from None
        await medication_givers.after_write(db, row)
        return receipt(row, False)

    @router.post("/medication-logs")
    async def create_med_log(body: MedLogIn, user=Depends(get_current_user)):
        _reject_provider_care_write(user)
        try:
            med = await _require_medication(user, body.medication_id)
        except HTTPException as refusal:
            held = refusal.status_code == 404 and await medication_givers.queued_before_access_ended(
                db, user, body.model_dump())
            if not held:
                raise
            return await _dose_queued_before_access_ended(user, body, held)
        if body.client_write_id and not body.client_log_id:
            body.client_log_id = body.client_write_id
        queued = bool(body.client_write_id and body.queued_at)
        if body.client_log_id:
            existing = await db.medication_logs.find_one(
                barn_filter(user, {"client_log_id": body.client_log_id}),
                {"_id": 0},
            )
            if existing:
                _fr.require_replay_author(existing, "completed_by", user)
                await medication_givers.after_write(db, existing)   # a retry tells whoever a lost reply left untold
                return {**clean(existing), "duplicate": True} if queued else clean(existing)
        if queued:
            held = await _fr.held_repeat(db, kind="medication_log", barn_id=med["barn_id"],
                                         client_write_id=body.client_write_id, user=user)
            if held:
                return JSONResponse(status_code=held[0], content=held[1])
            # A queued dose that lands after the slot was voided is refused, not replayed.
            # A void gives up the key, so the voided slot is found by its instant, however either time was written.
            instant = _med_instant(body.scheduled_time)
            # A voided dose held from a person whose access ended never held the slot, so its void closes it to no one
            # else; it still closes it to that person's later sends, as any void does.
            voided = next((row for row in await db.medication_logs.find(
                barn_filter(user, {"medication_id": body.medication_id, "status": "voided"}),
                {"_id": 0, "id": 1, "scheduled_time": 1, "giver_hold": 1, "completed_by": 1}).to_list(500)
                if _med_instant(row.get("scheduled_time")) == instant
                and (not medication_givers.held_after_access_ended(row) or row.get("completed_by") == user["id"])), None)
            if voided:
                raise HTTPException(409, {"code": "medication_log_slot_voided", "voided_log_id": voided["id"],
                                          "message": "This dose was voided after your note was queued; it was not recorded again."})
        await _meet_the_dose_hold(user, med["barn_id"], [med.get("horse_id")], _validate_med_log_status(body.status),
                                  queued_at=body.queued_at if queued else None, scheduled_time=body.scheduled_time)
        conflict = await _classify_medication_log_conflict(
            barn_id=med["barn_id"],
            medication_id=body.medication_id,
            scheduled_time=body.scheduled_time,
            allow_override=body.allow_schedule_conflict,
        )
        async def refuse_overlap(conflict: Dict):
            if not queued:
                raise HTTPException(409, {"code": "schedule_conflict_review_required", **conflict})
            # WS-D4: a queued note cannot answer a review prompt; hold it.
            overlaps = conflict.get("overlaps") or []
            match = await db.medication_logs.find_one(
                barn_filter(user, {"id": overlaps[0]["id"]}), {"_id": 0}) if overlaps and overlaps[0].get("id") else None
            match = match or {"id": None}
            held = await _fr.open_sync_conflict(
                db, kind="medication_log", barn_id=med["barn_id"], horse_id=med.get("horse_id"),
                existing=match, incoming={k: v for k, v in body.model_dump().items() if k != "allow_schedule_conflict"},
                client_write_id=body.client_write_id, queued_at=body.queued_at, user=user,
                compare_keys=("status", "notes", "scheduled_time"), item_label=body.medication_id,
            )
            return JSONResponse(status_code=202, content=_fr.conflict_response(held))

        if conflict["requires_review"]:
            return await refuse_overlap(conflict)
        doc = body.model_dump()
        doc.pop("allow_schedule_conflict", None)
        if not queued:
            doc.pop("client_write_id", None)
            doc.pop("queued_at", None)
        doc["status"] = _validate_med_log_status(doc.get("status"))
        doc.update({"id": new_id(), "horse_id": med.get("horse_id"), "completed_by": user["id"],
                    "completed_at": _iso(_now_utc())})
        # C56, checked again as the dose is recorded (core/medication_givers; CARE_ORDER_GIVERS_ENABLED). Never refused:
        # a dose from someone outside the order's givers is recorded as theirs and held for barn management's review.
        medication_givers.mark(doc, await medication_givers.check_at_recording(db, med, user["id"]))
        if not is_provider_user(user):
            stamp_barn(user, doc)
        noted = _overlap_on_record(conflict)
        if noted:
            doc["schedule_conflict_state"] = noted["state"]
            doc["schedule_conflict_details"] = noted
        if conflict["state"] == "clear" and doc["status"] != "voided" and \
                await care_task_outcomes.ensure_med_occurrence_index(db):
            doc[MED_OCCURRENCE_FIELD] = _med_occurrence(med["barn_id"], body.medication_id, body.scheduled_time)
        async def lost_the_dose():
            """Someone took this dose between the overlap check and the write."""
            if body.client_log_id:
                row = await db.medication_logs.find_one(barn_filter(user, {"client_log_id": body.client_log_id}), {"_id": 0})
                if row:
                    _fr.require_replay_author(row, "completed_by", user)
                    return {**clean(row), "duplicate": True}
            held_by = await _classify_medication_log_conflict(
                barn_id=med["barn_id"], medication_id=body.medication_id, scheduled_time=body.scheduled_time,
                allow_override=False)
            return await refuse_overlap({**held_by, "state": "review_required", "requires_review": True,
                                         "reason": "medication_schedule_overlap"})
        # Phase 6B: opt-in idempotency. With a client_log_id, atomically upsert
        # keyed by (barn_id, client_log_id) so repeat submits return the first
        # log and never duplicate. Without it, behave exactly as before.
        if body.client_log_id:
            key = barn_filter(user, {"client_log_id": body.client_log_id})
            try:
                await db.medication_logs.update_one(key, {"$setOnInsert": doc}, upsert=True)
            except DuplicateKeyError:
                return await lost_the_dose()
            row = clean(await db.medication_logs.find_one(key, {"_id": 0}))
            if row.get("id") != doc["id"]:
                # A concurrent request stored this key first; it answers only its author.
                _fr.require_replay_author(row, "completed_by", user)
                return {**row, "duplicate": True}
            await medication_givers.after_write(db, row)
            return row
        # No key: preserve the original shape — don't persist/return client_log_id: null.
        doc.pop("client_log_id", None)
        try:
            await db.medication_logs.insert_one(doc)
        except DuplicateKeyError:
            return await lost_the_dose()
        await medication_givers.after_write(db, doc)
        return clean(doc)

    @router.patch("/medication-logs/{log_id}")
    async def patch_med_log(log_id: str, body: MedLogPatchIn, user=Depends(get_current_user)):
        _reject_provider_care_write(user)
        existing = await db.medication_logs.find_one(barn_filter(user, {"id": log_id}), {"_id": 0})
        if not existing:
            raise HTTPException(404, "Medication log not found")
        med = await _require_log_medication(user, existing)
        _require_med_log_amender(user, existing)
        incoming = body.model_dump(exclude_unset=True)
        reason = _med_log_correction_reason(incoming.get("reason"))
        _med_log_note_fits(incoming.get("notes"), existing)
        updates = {}
        unset = {}
        if "scheduled_time" in incoming:
            conflict = await _classify_medication_log_conflict(
                barn_id=med["barn_id"],
                medication_id=existing.get("medication_id"),
                scheduled_time=incoming["scheduled_time"],
                allow_override=body.allow_schedule_conflict,
                exclude_log_id=log_id,
            )
            if conflict["requires_review"]:
                raise HTTPException(409, {"code": "schedule_conflict_review_required", **conflict})
            noted = _overlap_on_record(conflict)
            if noted:
                updates["schedule_conflict_state"] = noted["state"]
                updates["schedule_conflict_details"] = noted
            else:
                unset["schedule_conflict_state"] = ""
                unset["schedule_conflict_details"] = ""
            if conflict["state"] != "clear" or medication_givers.held_after_access_ended(existing):
                unset[MED_OCCURRENCE_FIELD] = ""   # a dose held from a person whose access ended holds no slot
            else:
                if await care_task_outcomes.ensure_med_occurrence_index(db):
                    updates[MED_OCCURRENCE_FIELD] = _med_occurrence(med["barn_id"], existing.get("medication_id"),
                                                                    incoming["scheduled_time"])
                else:  # never left holding the dose it just moved off
                    unset[MED_OCCURRENCE_FIELD] = ""
        if "status" in incoming:
            status = _validate_med_log_status(incoming["status"])
            _validate_med_log_transition(existing.get("status"), status)
            await _meet_the_dose_hold(user, med["barn_id"], [existing.get("horse_id"), med.get("horse_id")], status,
                                      existing.get("status"))
            updates["status"] = status
        if updates.get("status", existing.get("status")) == "voided":  # a voided log holds no dose, whatever else changed
            updates.pop(MED_OCCURRENCE_FIELD, None)
            unset[MED_OCCURRENCE_FIELD] = ""
        for key in ("scheduled_time", "notes"):
            if key in incoming:
                updates[key] = incoming[key]
        if not updates:
            raise HTTPException(422, "No editable fields supplied")
        changed = ("status", "scheduled_time", "notes", "schedule_conflict_state", "schedule_conflict_details")
        correction = _med_log_correction(existing, user, action="corrected", reason=reason,
                                         after={k: updates.get(k) for k in changed if k in updates or k in existing and k in unset})
        updates["amended_at"] = _iso(_now_utc())
        updates["amended_by_user_id"] = user.get("id")
        op = {"$set": updates, "$push": {"corrections": correction}}
        if unset:
            op["$unset"] = unset
        try:
            await _write_med_log_correction(user, existing, op)
        except DuplicateKeyError:  # someone took that dose after the overlap check
            raise HTTPException(409, {"code": "schedule_conflict_review_required", "state": "review_required",
                                      "overlaps": [], "requires_review": True, "reason": "medication_schedule_overlap"})
        await _emit_med_log_audit(
            med,
            user,
            action="updated",
            field_paths=_med_log_field_paths(updates),
        )
        return _med_log_for_reader(await db.medication_logs.find_one(barn_filter(user, {"id": log_id}), {"_id": 0}), user)

    @router.post("/medication-logs/{log_id}/void")
    async def void_med_log(log_id: str, body: MedLogVoidIn, user=Depends(get_current_user)):
        _reject_provider_care_write(user)
        existing = await db.medication_logs.find_one(barn_filter(user, {"id": log_id}), {"_id": 0})
        if not existing:
            raise HTTPException(404, "Medication log not found")
        med = await _require_log_medication(user, existing)
        _require_med_log_amender(user, existing)
        if existing.get("status") == "voided":
            return _med_log_for_reader(existing, user)
        reason = _med_log_correction_reason(body.reason)
        updates = {
            "status": "voided",
            "voided_at": _iso(_now_utc()),
            "voided_by_user_id": user.get("id"),
            "void_reason": reason,
            "amended_at": _iso(_now_utc()),
            "amended_by_user_id": user.get("id"),
        }
        correction = _med_log_correction(existing, user, action="voided", reason=reason, after={"status": "voided"})
        await _write_med_log_correction(user, existing, {"$set": updates, "$push": {"corrections": correction},
                                                         "$unset": {MED_OCCURRENCE_FIELD: ""}})
        await _emit_med_log_audit(
            med,
            user,
            action="voided",
            field_paths=_med_log_field_paths({"status": "voided", "void_reason": None}),
        )
        return _med_log_for_reader(await db.medication_logs.find_one(barn_filter(user, {"id": log_id}), {"_id": 0}), user)

    # ---------------- Feed Tasks (legacy collection — kept for back-compat) ----------------

    @router.get("/feed-tasks")
    async def list_feed(date_str: Optional[str] = None, user=Depends(get_current_user)):
        if is_provider_user(user):
            return []
        extra = {"date": date_str} if date_str else {}
        # Phase 6C: deterministic newest-first ordering (created_at desc).
        return await list_collection("feed_tasks", await care_read_filter(db, user, extra), sort_field="created_at")

    @router.post("/feed-tasks/{task_id}/complete")
    async def complete_feed(task_id: str, user=Depends(get_current_user)):
        _reject_provider_care_write(user)
        scope = barn_filter(user, {"id": task_id})
        feed_task = await db.feed_tasks.find_one(scope)   # with _id: a moved one finds its profile by it (design B)
        if not feed_task:
            raise HTTPException(404, "Feed task not found")
        from core import care_instruction_reviews  # FF-08-R005 / C65: an unreviewed urgent change holds "done"
        if not feed_task.get("completed"):
            await care_instruction_reviews.require_reviewed(db, user, resolve_barn_id(user), [feed_task.get("horse_id")],
                                                            task=feed_task, collection="feed_tasks")
        # Phase 6B: idempotent completion — only set fields when not already
        # completed, so a re-complete preserves the original completer/timestamp.
        # Response shape is unchanged (still the feed-task doc).
        await db.feed_tasks.update_one(
            barn_filter(user, {"id": task_id, "completed": {"$ne": True}}),
            {"$set": {"completed": True, "completed_by": user["full_name"], "completed_at": _iso(_now_utc())}},
        )
        return await db.feed_tasks.find_one(scope, {"_id": 0})

    # ---------------- Vet records ----------------

    @router.get("/vet-records")
    async def list_vet(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        if is_provider_user(user):   # FF-06-R008-A condition 3: current values and the label only
            return without_author(clinical_corrections.for_a_provider(
                await list_collection("vet_records", await _care_scope(user, horse_id), sort_field="date")))
        # Phase 4B-7: read now barn-scoped — the task_engine completion hooks
        # stamp barn_id on engine-written vet_records (and the startup backfill
        # covers legacy rows), so barn_filter no longer hides engine-projected rows.
        extra = {"horse_id": horse_id} if horse_id else None
        rows = await _authors_for_readers(user, without_snapshot(await list_collection("vet_records", await care_read_filter(db, user, extra), sort_field="date")))
        return await _clinical_for_readers(user, rows)

    @router.post("/vet-records")
    async def create_vet(body: VetRecordCreateIn, user=Depends(get_current_user)):
        _reject_provider_care_write(user)
        horse = await _require_horse(user, body.horse_id)
        doc = body.model_dump(exclude={"request_id"})
        doc.update({"id": new_id(), "created_at": _iso(_now_utc())})
        doc["barn_id"] = horse.get("barn_id") if is_provider_user(user) else stamp_barn(user, doc)["barn_id"]
        doc.update(await author_snapshot(db, user, barn_id=doc["barn_id"]))
        # FF-10-R010: once per request, after the role and the horse are decided again (core/vet_records.py).
        doc = await vet_records.create_vet_record(db, user, doc, request_id=body.request_id)
        return strip_snapshot(clean(doc))   # 14d: stored for the owner's history, not returned

    # ---------------- Farrier history (engine-projected) ----------------

    @router.get("/farrier-history")
    async def list_farrier(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        if is_provider_user(user):
            return await list_collection("farrier_history", await _care_scope(user, horse_id), sort_field="date")
        # Phase 4B-7: read now barn-scoped — engine-written farrier_history rows
        # stamp barn_id (+ startup backfill for legacy rows). See vet-records note.
        # Phase 6C: harmonized to route through list_collection (date desc) — same
        # behavior as the bespoke .find().sort().to_list(500) it replaced.
        extra = {"horse_id": horse_id} if horse_id else None
        query = await care_read_filter(db, user, extra)
        if barn_scope.is_barn_staff(user):
            # Staff read the whole store, which also holds the Farrier History module's rows with no horse id. Everyone
            # else reads their own horses by id, so a visit shared with a fenced horse stays visible to its owner.
            query = await health_module_fence.scoped(db, user, "farrier_history", query, query["barn_id"])
        return await list_collection("farrier_history", query, sort_field="date")

    # ---------------- Injuries ----------------

    @router.get("/injuries")
    async def list_injuries(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        if is_provider_user(user):   # FF-06-R008-A condition 3: current values and the label only
            return without_author(clinical_corrections.for_a_provider(
                await list_collection("injuries", await _care_scope(user, horse_id), sort_field="created_at")))
        extra = {"horse_id": horse_id} if horse_id else {}
        # Phase 6C: deterministic newest-first ordering (created_at desc).
        rows = await _authors_for_readers(user, without_snapshot(await list_collection("injuries", await care_read_filter(db, user, extra), sort_field="created_at")))
        return await _clinical_for_readers(user, rows)

    @router.post("/injuries")
    async def create_injury(body: InjuryIn, user=Depends(get_current_user)):
        _reject_provider_care_write(user)
        horse = await _require_horse(user, body.horse_id)
        doc = body.model_dump()
        doc.update({"id": new_id(), "created_at": _iso(_now_utc())})
        doc["barn_id"] = horse.get("barn_id") if is_provider_user(user) else stamp_barn(user, doc)["barn_id"]
        doc.update(await author_snapshot(db, user, barn_id=doc["barn_id"]))
        await db.injuries.insert_one(doc)
        return strip_snapshot(clean(doc))   # 14d: stored for the owner's history, not returned

    # ---------------- Corrections of vet records and injuries (FF-06-R008-A) ----------------

    async def _clinical_for_readers(user, rows):
        """Staff read their barn's rows whole, with what they may do to each; anyone else reads them as
        core/clinical_corrections.for_a_reader says (a wrong-horse row reads as removed)."""
        return await clinical_corrections.with_can_correct(db, user, await clinical_corrections.for_a_reader(db, user, rows))

    _CLINICAL_MODELS = {"vet_records": VetRecordIn, "injuries": InjuryIn}

    async def _clinical_row(user, collection: str, record_id: str):
        """The row and its horse, for someone who could read it here; behind the switch, as nothing at all."""
        if not clinical_corrections.enabled():
            raise HTTPException(404, "Not found")
        _reject_provider_care_write(user)
        row = await db[collection].find_one(await care_read_filter(db, user, {"id": record_id}), {"_id": 0})
        if not row:
            raise HTTPException(404, "Record not found")
        horse = await db.horses.find_one({"id": row.get("horse_id")}, {"_id": 0}) if row.get("horse_id") else None
        return row, horse

    async def _clinical_answer(user, row):
        return (await clinical_corrections.with_can_correct(db, user, [strip_snapshot(clean(row))]))[0]

    async def _correct_clinical(collection: str, record_id: str, body: ClinicalCorrectionIn, user):
        row, horse = await _clinical_row(user, collection, record_id)
        fields = clinical_corrections.FIELDS[collection]
        unknown = sorted(set(body.changes) - set(fields))
        if unknown:
            raise HTTPException(422, "Only these can be corrected: " + ", ".join(f.replace("_", " ") for f in fields)
                                + ". A record on the wrong horse is marked instead.")
        current = {f: row.get(f) for f in fields if row.get(f) is not None}
        try:   # the store's own input rules, read on the record as it would stand
            checked = _CLINICAL_MODELS[collection](horse_id=row.get("horse_id") or "", **{**current, **body.changes}).model_dump()
        except ValueError as exc:
            raise HTTPException(422, f"That correction can't be saved: {exc}") from None
        now = _iso(_now_utc())
        request = await _answering(user, collection, row, horse, body.request_id, now)
        saved = await clinical_corrections.correct(
            db, user, collection, row, horse, values={f: checked[f] for f in body.changes}, reason=body.reason,
            evidence_url=body.evidence_url, evidence_on_file=body.evidence_on_file, expected_version=body.version,
            now=now, request=request)
        # FF-06-R008-B, once the change has committed (it never fails the saved change): the request it answered tells
        # its requester, and the entry's other requests go stale.
        await clinical_correction_requests.follow_up(db, collection, saved, answered=request, now=now)
        return await _clinical_answer(user, saved)

    async def _answering(user, collection, row, horse, request_id, now):
        """FF-06-R008-B: the request a correction or marking answers, still waiting on the entry as it was."""
        if request_id is None:
            return None
        return await clinical_correction_requests.to_apply(db, user, collection, row, horse, request_id, now=now)

    async def _mark_clinical(collection: str, record_id: str, body: ClinicalMarkingIn, user):
        row, horse = await _clinical_row(user, collection, record_id)
        now = _iso(_now_utc())
        request = await _answering(user, collection, row, horse, body.request_id, now)
        saved = await clinical_corrections.mark(db, user, collection, row, horse, state=body.state, reason=body.reason,
                                                replaced_by=body.replaced_by, expected_version=body.version,
                                                now=now, request=request)
        # As for a correction; a replacement's claim moved its version on too, so its requests go stale with it.
        await clinical_correction_requests.follow_up(db, collection, saved, answered=request, now=now)
        return await _clinical_answer(user, saved)

    @router.post("/vet-records/{record_id}/correction")
    async def correct_vet(record_id: str, body: ClinicalCorrectionIn, user=Depends(get_current_user)):
        return await _correct_clinical("vet_records", record_id, body, user)

    @router.post("/vet-records/{record_id}/marking")
    async def mark_vet(record_id: str, body: ClinicalMarkingIn, user=Depends(get_current_user)):
        return await _mark_clinical("vet_records", record_id, body, user)

    @router.post("/injuries/{record_id}/correction")
    async def correct_injury(record_id: str, body: ClinicalCorrectionIn, user=Depends(get_current_user)):
        return await _correct_clinical("injuries", record_id, body, user)

    @router.post("/injuries/{record_id}/marking")
    async def mark_injury(record_id: str, body: ClinicalMarkingIn, user=Depends(get_current_user)):
        return await _mark_clinical("injuries", record_id, body, user)

    # ---------------- Wellness ----------------

    @router.get("/wellness")
    async def list_wellness(horse_id: Optional[str] = None, user=Depends(get_current_user)):
        if is_provider_user(user):
            return await list_collection("wellness", await _care_scope(user, horse_id), sort_field="created_at")
        extra = {"horse_id": horse_id} if horse_id else {}
        return await list_collection("wellness", await care_read_filter(db, user, extra), sort_field="created_at")

    @router.post("/wellness")
    async def create_wellness(body: WellnessIn, user=Depends(get_current_user)):
        _reject_provider_care_write(user)
        # Phase 6A: reject a foreign/absent horse_id up front (no record written).
        horse = await _require_horse(user, body.horse_id)
        doc = body.model_dump()
        doc.update({"id": new_id(), "created_at": _iso(_now_utc())})
        doc["barn_id"] = horse.get("barn_id") if is_provider_user(user) else stamp_barn(user, doc)["barn_id"]
        await db.wellness.insert_one(doc)
        # Bump horse wellness_score using the same heuristic as before.
        # Phase 4B-2: scope the horse update by barn so a cross-barn horse_id
        # can never trigger a side effect on another barn's horse.
        avg = (body.appetite + body.water_intake + body.energy + body.coat_quality) * 5
        horse_scope = {"id": body.horse_id, "barn_id": horse.get("barn_id")} if is_provider_user(user) else barn_filter(user, {"id": body.horse_id})
        await db.horses.update_one(horse_scope, {"$set": {"wellness_score": min(100, avg)}})
        return clean(doc)

    from core import onboarding_commands as commands

    async def rider_setup_preflight(body, user, source_version):
        if source_version != "new": raise HTTPException(409, "This create requires a new rider editor.")
        if rider_access.minor_status_for_rider_fields(body.age, body.birthdate) == "unknown":
            raise HTTPException(422, "Enter the rider's age or date of birth.")

    commands.register_command(router, db=db, get_current_user=get_current_user, action="owners", model=OnboardingOwnerIn,
                              execute=commands.legacy_execute(create_owner),
                              data_fields={"full_name", "email", "phone", "emergency_contact", "billing_preferences"})
    commands.register_command(router, db=db, get_current_user=get_current_user, action="riders", model=RiderIn,
                              execute=commands.legacy_execute(create_rider), preflight=rider_setup_preflight,
                              data_fields={"full_name", "age", "skill_level", "goals", "emergency_contact"})
    from core.finance_editor_commands import register as register_finance_editors
    register_finance_editors(router, db, get_current_user, "care")

    return router
