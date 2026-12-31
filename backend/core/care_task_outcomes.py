"""Honest task outcomes (FF-21-R004): partial is not done.

Today every ``partial`` and ``issue`` completion marks the task ``completed``,
and an outcome other than done needs no reason. With this lane on:

- A ``partial`` outcome is a progress record. The task stays open
  (``in_progress``), stays on the board, and a later done, skipped or refused
  outcome still closes it. The partial record is kept, marked
  ``progress_record``, and is never the canonical completion: every lookup
  for the completion that closed a task skips it, with the switch on or off,
  so turning the switch off later cannot strand a task. Its event is ``task.partial_recorded``, so owner
  digests and notifications never read it as completed care.
- Every outcome other than ``done`` needs a reason, from
  ``payload_actual.reason`` or the completion notes.
- Category side effects (vet record, farrier history, follow-up scheduling)
  run once, when the task actually closes, not on a partial.
- One closing completion per task (FF-09-R010): a closing row carries a
  ``canonical_claim`` under a partial unique index, so two different
  completion ids racing on one task cannot both close it; the loser is kept
  as a voided duplicate with a note, exactly as a later duplicate is today.
  A void releases the claim.
- Every completion states its outcome (FF-09-R003, FF-21-R005): a single or
  bulk completion with no explicit outcome is refused instead of defaulting
  to done, and each bulk row is validated on its own.
- A recorded outcome is corrected by appending a correction (FF-21-R005,
  FF-09-R007): the ledger keeps the old and new outcome, the reason, who and
  when; the completion keeps its original outcome and evidence. A correction
  never re-runs category side effects and never edits a care plan, so turnout
  (its own fenced writer) and vet/farrier tasks (whose side effects left
  their own records) are not corrected here: void and record again.

The turnout recording path keeps its own outcome rules (FF-09-R004) and is not
changed here. A worker's occurrence outcome never edits a standing care plan:
this module only decides the task's status.

Off unless ``CARE_TASK_OUTCOMES_ENABLED`` is true for the environment.

With ``IDENTITY_FEATURES=audit_context,correction_record_care_task_outcome`` on (FF-43-R004 PR 3c), each correction
also writes its common correction record (core/corrections.py) right after its claim row, before the change, and the
audit row names it. Either switch off: no record, read or written.
"""
from __future__ import annotations

import logging
import os
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Mapping, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from pymongo.errors import DuplicateKeyError

from core import index_ready

ENV = "CARE_TASK_OUTCOMES_ENABLED"
OPEN_OUTCOMES = frozenset({"partial"})
REASON_REQUIRED = frozenset({"partial", "skipped", "refused", "issue"})
OPEN_STATUS = "in_progress"
PROGRESS_FIELD = "progress_record"
CLAIM_FIELD = "canonical_claim"
CLAIM_INDEX = "care_one_closing_completion"
PARTIAL_EVENT = "task.partial_recorded"
CORRECTED_EVENT = "task.outcome_corrected"
CORRECTIONS = "task_outcome_corrections"
OUTCOMES = ("done", "partial", "skipped", "refused", "issue")
MEDICATION_CATEGORY = "medication"   # a dose: corrected and voided under C59 (core/dose_corrections)


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def reason_of(payload_actual: Optional[Dict[str, Any]], notes: Optional[str]) -> Optional[str]:
    reason = (payload_actual or {}).get("reason")
    if isinstance(reason, str) and reason.strip():
        return reason.strip()
    return (notes or "").strip() or None


def require_reason(outcome: str, payload_actual: Optional[Dict[str, Any]], notes: Optional[str]) -> None:
    if outcome in REASON_REQUIRED and not reason_of(payload_actual, notes):
        raise HTTPException(422, {"code": "care_outcome_reason_required",
                                  "message": f"Say why this was {outcome}: add a reason or a note."})


def leaves_open(outcome: str) -> bool:
    return outcome in OPEN_OUTCOMES


def canonical_filter() -> Dict[str, Any]:
    """Completions that can close a task. A progress record never does.

    Applied whether or not the switch is on: rows written before this lane
    carry no marker, so the filter changes nothing for them."""
    return {PROGRESS_FIELD: {"$ne": True}}


_claim_index_ready: set = index_ready.cache()   # G-100: the database handles, never id(db)
_log = logging.getLogger(__name__)


async def ensure_claim_index(db, *, strict: bool = False) -> bool:
    """Whether the partial unique index behind one closing completion per task stands.

    Only rows that carry the claim are indexed, so rows written before this
    lane never conflict. Built at startup (``strict``: a failure surfaces in
    the index bootstrap) and checked again before a claimed write; there a
    failure is logged and the completion goes through with no claim, rather
    than failing the person recording care, so unindexed claims can't pile up
    duplicates that would stop the index ever building."""
    if db in _claim_index_ready:
        return True
    try:
        await db.task_completions.create_index(
            [("tenant_id", 1), ("barn_id", 1), (CLAIM_FIELD, 1)], unique=True, name=CLAIM_INDEX,
            partialFilterExpression={CLAIM_FIELD: {"$exists": True}})
    except Exception:
        if strict:
            raise
        _log.warning("care: could not ensure index %s; closing completions are unguarded", CLAIM_INDEX,
                     exc_info=True)
        return False
    _claim_index_ready.add(db)
    return True


# FF-10-R002: a medication log that took its dose without an override claims it here, so two people can't both commit one
# dose. A void gives the claim back. Rows written before this carry none, and the overlap check still sees them.
MED_OCCURRENCE_FIELD = "occurrence_key"
MED_OCCURRENCE_INDEX = "medication_log_one_per_occurrence"
_med_occurrence_index_ready: set = index_ready.cache()


async def ensure_med_occurrence_index(db, *, strict: bool = False) -> bool:
    """Whether the partial unique index behind one log per dose stands. Built at startup and checked before a claimed
    write. A failure is logged and the caller writes no claim: the dose is still recorded, and an unindexed key can't pile
    up duplicates that would stop the index ever building."""
    if db in _med_occurrence_index_ready:
        return True
    try:
        await db.medication_logs.create_index(MED_OCCURRENCE_FIELD, unique=True, name=MED_OCCURRENCE_INDEX,
                                              partialFilterExpression={MED_OCCURRENCE_FIELD: {"$type": "string"}})
    except Exception:
        if strict:
            raise
        _log.warning("care: could not ensure index %s; doses are unguarded", MED_OCCURRENCE_INDEX, exc_info=True)
        return False
    _med_occurrence_index_ready.add(db)
    return True


def is_claim_conflict(error) -> bool:
    """Whether a DuplicateKeyError came from the closing-claim index."""
    details = getattr(error, "details", None) or {}
    if CLAIM_FIELD in (details.get("keyPattern") or {}):
        return True
    return CLAIM_INDEX in str(error)


def require_explicit_outcome(fields_set) -> None:
    if "outcome" not in fields_set:
        raise HTTPException(422, {"code": "care_outcome_required",
                                  "message": "Choose what happened: done, partial, skipped, refused or issue."})


class CorrectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_correction_id: str = Field(min_length=6, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    completion_id: str = Field(min_length=1, max_length=128)
    outcome: Literal["done", "partial", "skipped", "refused", "issue"]
    reason: str

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        value = (value or "").strip()
        if not value:
            raise ValueError("must not be blank")
        if len(value) > 1000:
            raise ValueError("must be at most 1000 characters")
        return value


def _public(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in row.items() if k not in ("_id", RECORD_BASIS)}


# Corrections are refused where another writer owns the record or a side
# effect already left its own record.
TURNOUT_CATEGORIES = frozenset({"turnout_out", "turnout_in"})  # core/turnout_recording.py
HOOK_CATEGORIES = frozenset({"vet", "farrier"})  # vet_records / farrier_history and follow-ups
OWN_RECORD_CATEGORIES = TURNOUT_CATEGORIES | HOOK_CATEGORIES
NOT_SUPPORTED_CODE = "care_correction_not_supported"
NOT_YOURS = "Only the person who recorded it, barn management or a trainer can correct it"

# Where a record this route never corrects is put right, as Today's ``recorded`` block and this route's refusal both
# say it (Care and Safety review, 24 Dec 2026, 8029153504 and 8029664425). Each line says what main's screens do today:
# a vet record this outcome made is corrected on the horse's Health tab while clinical corrections are on
# (core/clinical_corrections: the recorder, barn management or the horse's trainer). No screen corrects or voids a
# farrier record, a turnout record or a task's dose yet (gap #2268 for a dose).
DOSE_NOT_HERE = "A dose isn't corrected here."
TURNOUT_NOT_HERE = "A turnout record isn't corrected here."
FARRIER_NOT_HERE = "A farrier record isn't corrected here."
VET_NOT_HERE = "A vet visit isn't corrected here."
VET_ON_HEALTH_TAB = "Correct the vet record on the horse's Health tab."
VET_RECORD_OUTCOMES = frozenset({"done", "partial"})   # TaskEngine._post_complete_hooks writes a vet record only then


async def reader_lines(db, barn_id: str, pairs: List[tuple], user: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """The line each (task, completion) gives this reader, keyed by task id: :func:`corrected_where`, except that the
    vet line names the Health tab only to a reader the clinical rule (``clinical_corrections.refusal``, the rule that
    tab asks) lets correct the vet record this outcome made. Another reader gets no line, since the record can be
    corrected, just not by them (Care and Safety review, 24 Dec 2026, 8030257152). A vet record nobody at the barn can
    correct (none was written, it is marked, or its horse is now at another barn) reads as one no screen corrects."""
    lines = {task["id"]: corrected_where(task, completion) for task, completion in pairs}
    vet = [(t, c) for t, c in pairs if lines[t["id"]] == VET_ON_HEALTH_TAB and isinstance((c or {}).get("id"), str)]
    if not vet:
        return lines
    from core import clinical_corrections
    records = await db.vet_records.find(
        {"barn_id": barn_id, "linked_completion_id": {"$in": [c["id"] for _, c in vet]}}, {"_id": 0}).to_list(None)
    made = {r.get("linked_completion_id"): r for r in records}
    horse_ids = sorted({r["horse_id"] for r in records if isinstance(r.get("horse_id"), str) and r["horse_id"]})
    horses = {h["id"]: h for h in await db.horses.find({"id": {"$in": horse_ids}}, {"_id": 0}).to_list(None)} \
        if horse_ids else {}
    for task, completion in vet:
        record = made.get(completion["id"])
        horse = horses.get((record or {}).get("horse_id"))
        if not record or not horse or horse.get("barn_id") != record.get("barn_id") \
                or record.get("correction_state") in clinical_corrections.MARKED:
            lines[task["id"]] = VET_NOT_HERE
        elif clinical_corrections.refusal(user, record, horse) is not None:
            lines[task["id"]] = None
    return lines


def corrected_where(task: Dict[str, Any], completion: Optional[Dict[str, Any]]) -> Optional[str]:
    """The line for a recorded outcome that is not corrected here, or None for one that is."""
    category = task.get("category")
    if category == MEDICATION_CATEGORY:
        return DOSE_NOT_HERE
    if category in TURNOUT_CATEGORIES:
        return TURNOUT_NOT_HERE
    if category == "farrier":
        return FARRIER_NOT_HERE
    if category == "vet":
        from core import clinical_corrections
        made = bool(completion) and completion.get("outcome") in VET_RECORD_OUTCOMES and bool(task.get("linked_horse_ids"))
        return VET_ON_HEALTH_TAB if made and clinical_corrections.enabled() else VET_NOT_HERE
    return None


def not_supported(task: Dict[str, Any], completion: Optional[Dict[str, Any]]) -> Dict[str, str]:
    return {"code": NOT_SUPPORTED_CODE, "message": corrected_where(task, completion)}


def correction_refusal(task: Dict[str, Any], completion: Optional[Dict[str, Any]], user: Dict[str, Any], *,
                       is_lead: bool) -> Optional[tuple]:
    """Why this person may not correct this recorded outcome, as the (status, detail) :func:`correct` refuses with, or
    None. Today's read asks the same question for its Correct button (FF-21-R005 PR 2), so the screen never offers
    what the route refuses and never repeats the role rule. What only the new outcome decides (no change, C58, the C65
    hold, another record already closing the task) is checked when the correction is sent."""
    if task.get("category") in OWN_RECORD_CATEGORIES:
        return 409, not_supported(task, completion)
    if not completion or completion.get("voided"):
        return 404, "Recorded outcome not found"
    if task.get("category") == MEDICATION_CATEGORY:
        # Founder C59: a dose is corrected by whoever recorded it, within 24 hours of recording it (the server's
        # time), or by barn management at any time, always with a reason. A trainer is not management here.
        from core import dose_corrections
        refusal = dose_corrections.corrector_refusal(user, recorded_by=completion.get("completed_by_user_id"),
                                                     recorded_at=completion.get("server_received_at"))
        return (403, refusal) if refusal else None
    if not is_lead and completion.get("completed_by_user_id") != user["id"]:
        return 403, NOT_YOURS
    return None


def correction_key(task_id: str, barn_id: str, user_id: str, client_correction_id: str) -> str:
    raw = json.dumps([task_id, barn_id, user_id, client_correction_id])
    return "correction_" + hashlib.sha256(raw.encode()).hexdigest()[:32]


# FF-43-R004 PR 3c (the owner, 20 Dec, #1672 7880560922, answer 3): the correction's common record. Its before, after
# and reason are the claim's, so a resend with another reason still replays, as today; its retry key is the claim's key.
RECORD_KIND = "care_task_outcome"
RECORD_FIELDS = ("outcome", PROGRESS_FIELD)
# What allowed a correction when its claim was made (the authority, and the author's role), kept on the claim while the
# record is on, so a resend's record names the check that passed, whatever the author's role is by then. No answer
# shows it (_public).
RECORD_BASIS = "record_basis"


def audit_row_id(key: str) -> str:
    """The id of a correction's audit row, which its record names before the row is written: an ObjectId's text taken
    from the claim's key, so every attempt of one correction names one row (audit.record's ``row_id``)."""
    return hashlib.sha256(("audit:" + key).encode()).hexdigest()[:24]


def _authority(task: Dict[str, Any], user: Dict[str, Any], is_lead: bool) -> Dict[str, str]:
    """What allowed the correction, as :func:`correct` checks it: barn management on a dose (founder C59), or a barn
    lead (management or a trainer) on any other task, by their role; otherwise the person who recorded the outcome,
    correcting their own."""
    from core import barn_scope
    lead = barn_scope.is_barn_management(user) if task.get("category") == MEDICATION_CATEGORY else is_lead
    if lead:
        return {"kind": "barn_role", "ref": barn_scope.role_of(user)}
    return {"kind": "self", "ref": user["id"]}


def _basis(task: Dict[str, Any], user: Dict[str, Any], is_lead: bool) -> Dict[str, Any]:
    return {"authority": _authority(task, user, is_lead), "role": user.get("role"),
            "platform_role": user.get("platform_role")}


def _record_query(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"kind": RECORD_KIND, "target.id": row["completion_id"], "retry_key": row["id"]}


async def _record_of(db, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The correction record a claim wrote, or None. Read only with both switches on (audit_link, and a retry key met
    in _record_the_claim)."""
    from core import corrections
    return await db[corrections.COLLECTION].find_one(_record_query(row), {"_id": 0})


async def _record_the_claim(db, task: Dict[str, Any], row: Dict[str, Any], user: Dict[str, Any],
                            is_lead: bool) -> None:
    """The claim's correction record, written before the change, so while both switches stay on a correction isn't
    applied without it. Once: its retry key is the claim's key, so a resume, or a second attempt at once, meets the
    stored record under it and takes it as its own (corrections.write answers with the first). A record that can't be
    made or stored refuses the attempt (503) before the change, and the claim stays applying for a resend. The record
    can describe a correction still applying until the change is made.

    It names what allowed the correction when the claim was made (``RECORD_BASIS``), and is timed as the correction is
    (the claim's ``corrected_at``). A claim made with a switch off has no basis: what allows the author now is named."""
    from core import corrections
    if not corrections.kind_enabled(RECORD_KIND):
        return
    basis = row.get(RECORD_BASIS) or _basis(task, user, is_lead)
    author = {**user, "role": basis["role"], "platform_role": basis["platform_role"]}
    record = corrections.build(
        kind=RECORD_KIND,
        target={"resource_type": "task_completion", "id": row["completion_id"], "barn_id": row["barn_id"]},
        fields=list(RECORD_FIELDS), before=dict(row["before"]), after=dict(row["after"]),
        reason={"text": row["reason"]}, user=author, authority=dict(basis["authority"]), retry_key=row["id"],
        audit_action_id=audit_row_id(row["id"]))
    try:
        await corrections.write(db, {**record, "at": row["corrected_at"]})
    except corrections.CorrectionRetryKeyReused:
        # Another attempt of this same correction (the key names it) stored its record first, built with what allowed
        # its author then: it is this claim's record.
        if not await _record_of(db, row):
            raise


async def _forget_the_claim(db, row: Dict[str, Any]) -> None:
    """The record of a correction whose claim this attempt marked conflicted goes, unless its change is on the
    completion after all (a resend applied it): it never changed the outcome. A removal that fails is logged; the
    claim still says conflict. A kind's own writes and removals run only while both switches are on (a record left by
    a conflict met with a switch off stays); the retention passes' ``corrections.forget`` runs whatever they say,
    since it follows the corrected row's own removal."""
    from pymongo.errors import PyMongoError

    from core import corrections
    if not corrections.kind_enabled(RECORD_KIND):
        return
    try:
        current = await db.task_completions.find_one({"id": row["completion_id"], "barn_id": row["barn_id"]},
                                                     {"_id": 0, "correction_ids": 1}) or {}
        if row["id"] in (current.get("correction_ids") or []):
            return
        await db[corrections.COLLECTION].delete_one(_record_query(row))
    except PyMongoError as error:
        _log.error("care: the record of correction %s, which never applied, wasn't removed: %s", row["id"],
                   type(error).__name__)


async def audit_link(db, row: Dict[str, Any]):
    """The audit row's context and id for a correction: with its record, the author's authority and the record it
    names, under the id the record names, so a repeat of the row stores one. Either switch off: (None, None), as
    before. A record that can't be read leaves the row without context, under its id; that is logged."""
    from pymongo.errors import PyMongoError

    from core import corrections
    if not corrections.kind_enabled(RECORD_KIND):
        return None, None
    try:
        record = await _record_of(db, row)
    except PyMongoError as error:
        _log.warning("care: the record of correction %s wasn't read for its audit row: %s", row["id"],
                     type(error).__name__)
        record = None
    if record is None:
        return None, audit_row_id(row["id"])
    return ({"authority": dict(record["authority"]), "after": corrections.audit_reference(record)},
            record["audit_action_id"])


async def _settle_status(db, engine, task: Dict[str, Any], barn_id: str, stamp: str) -> str:
    """The task's status from its live completions, written and then re-checked."""
    scope = {"id": task["id"], "barn_id": barn_id}
    for _ in range(2):
        closing = await db.task_completions.find_one(
            {"task_id": task["id"], "barn_id": barn_id, "voided": {"$ne": True}, **canonical_filter()},
            {"_id": 0, "outcome": 1})
        progress = await db.task_completions.find_one(
            {"task_id": task["id"], "barn_id": barn_id, "voided": {"$ne": True}, PROGRESS_FIELD: True},
            {"_id": 0, "id": 1})
        if closing:
            status = engine._outcome_to_status(closing["outcome"])
        elif progress:
            status = OPEN_STATUS
        else:
            status = engine._derive_status({**task, "status": "scheduled"})
        from core.care_hay_change import as_read, settled   # FF-08-R003: one taken off the plan is never work again
        status = settled(task, status)
        await db.tasks.update_one({**scope, **as_read(task)}, {"$set": {"status": status, "updated_at": stamp}})
        # A completion that landed meanwhile wins: read again and settle once more.
        again = await db.task_completions.find_one(
            {"task_id": task["id"], "barn_id": barn_id, "voided": {"$ne": True}, **canonical_filter()},
            {"_id": 0, "outcome": 1})
        if (again or {}).get("outcome") == (closing or {}).get("outcome"):
            return status
    return status


async def _meet_the_hold(db, user: Dict[str, Any], barn_id: str, task_id: str, before: Optional[str],
                         after: str) -> None:
    """C65 (the lead's ruling of 13 Nov 2026): a correction that turns an outcome the urgent-instruction hold does not
    cover (or a partial, which leaves the task open) into done or partial meets the hold exactly as recording that
    outcome would, with the same 409
    ``instruction_review_required``. The device-time exception is the same rule: it reads a time the request reports
    for the act it records, and a correction reports none (it is made now, online), so like a completion sent without
    one it has no exception. The stored ``completed_at`` is not used: it falls back to the server's time when no device
    sent one, which would excuse a correction made after the change. A correction away from done is never held. The
    task is read with its stored ``_id`` for the hold, so work a merge moved off a profile counts too (design B)."""
    from core import care_instruction_reviews as cir
    # Partial to done is held too (the lead, 15 Nov 2026): with outcomes on, a partial is a progress record and the
    # task stays open, so correcting it to done completes it. Only done itself, and a move away from a covered
    # outcome (done to partial reopens the task), go unheld.
    if after not in cir.COMPLETING_OUTCOMES or (before or "done") == "done" or not cir.enabled():
        return
    task = await db.tasks.find_one({"id": task_id, "barn_id": barn_id},
                                   {"_id": 1, "id": 1, "template_id": 1, "linked_horse_ids": 1, "window_start": 1,
                                    "scheduled_at": 1})
    if task:
        await cir.require_reviewed(db, user, barn_id, task.get("linked_horse_ids") or [], after, None, task)


async def fenced_from_task(db, *, barn_id: str, task_id: str, user: Dict[str, Any]) -> bool:
    """FD-27 for one task by id, the fence Today's read applies (``horse_scope.fence_clause`` on ``linked_horse_ids``):
    True when the task names any horse whose owner removed this reader. Both correction routes then answer as for a
    task id that isn't here, so the answer never confirms that the task exists (#2282). A reader no owner removed is
    never fenced, and what they read is unchanged."""
    from core.horse_scope import fence_clause
    fence = await fence_clause(db, user, "linked_horse_ids", barn_id)
    if not fence:
        return False
    scope = {"id": task_id, "barn_id": barn_id}
    return bool(await db.tasks.find_one(scope, {"_id": 0, "id": 1})) \
        and not await db.tasks.find_one({**scope, **fence}, {"_id": 0, "id": 1})


async def correct(db, engine, *, user: Dict[str, Any], barn_id: str, task_id: str, body: CorrectionIn,
                  is_lead: bool, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Append a correction to one recorded outcome and settle the task's status.

    The ledger row is written first, under an id derived from the task, barn,
    author and client id, so a retry after any failure resumes the same
    correction instead of losing it."""
    task = await db.tasks.find_one({"id": task_id, "barn_id": barn_id}, {"_id": 0})
    if not task or await fenced_from_task(db, barn_id=barn_id, task_id=task_id, user=user):
        raise HTTPException(404, "Task not found")   # FD-27: a removed reader gets what an unknown id gets
    if task.get("category") in OWN_RECORD_CATEGORIES:   # a resend too: checked before the ledger is read
        named = await db.task_completions.find_one(
            {"id": body.completion_id, "task_id": task_id, "barn_id": barn_id}, {"_id": 0, "id": 1, "outcome": 1})
        # The record it names, and who is asking, decide the vet line, as on Today. A reader the clinical rule refuses
        # is told that rule's own words instead: the record can be corrected, just not by them.
        line = (await reader_lines(db, barn_id, [(task, named)], user))[task["id"]]
        if line is None:
            from core import clinical_corrections
            line = clinical_corrections.NOT_YOURS
        raise HTTPException(409, {"code": NOT_SUPPORTED_CODE, "message": line})
    from core import care_dose_outcomes
    key = correction_key(task_id, barn_id, user["id"], body.client_correction_id)
    row = await db[CORRECTIONS].find_one({"_id": key})
    if row is None:
        completion = await db.task_completions.find_one(
            {"id": body.completion_id, "task_id": task_id, "barn_id": barn_id}, {"_id": 0})
        refusal = correction_refusal(task, completion, user, is_lead=is_lead)
        if refusal:
            raise HTTPException(*refusal)
        if task.get("category") == MEDICATION_CATEGORY:
            from core import dose_corrections
            dose_corrections.require_reason(body.reason)
        before = completion.get("outcome")
        if body.outcome == before:
            raise HTTPException(409, {"code": "care_correction_no_change",
                                      "message": f"It is already recorded as {before}."})
        care_dose_outcomes.check_correction(task, before, body.outcome)   # C58: only what the record can still say
        await _meet_the_hold(db, user, barn_id, task_id, before, body.outcome)
        was_progress = bool(completion.get(PROGRESS_FIELD))
        becomes_progress = leaves_open(body.outcome)
        if was_progress and not becomes_progress and await db.task_completions.find_one(
                {"task_id": task_id, "barn_id": barn_id, "voided": {"$ne": True}, "id": {"$ne": completion["id"]},
                 **canonical_filter()}, {"_id": 0, "id": 1}):
            raise HTTPException(409, {"code": "care_correction_task_closed",
                                      "message": "Another recorded outcome already closed this task; correct that one."})
        row = {"_id": key, "id": key, "task_id": task_id, "barn_id": barn_id, "completion_id": completion["id"],
               "client_correction_id": body.client_correction_id, "state": "applying",
               "before": {"outcome": before, PROGRESS_FIELD: was_progress},
               "after": {"outcome": body.outcome, PROGRESS_FIELD: becomes_progress},
               "reason": body.reason, "corrected_by_user_id": user["id"],
               "corrected_by_name": user.get("full_name") or user.get("email"),
               "corrected_at": (now or datetime.now(timezone.utc)).isoformat()}
        from core import corrections
        if corrections.kind_enabled(RECORD_KIND):
            row[RECORD_BASIS] = _basis(task, user, is_lead)   # FF-43-R004 PR 3c: what allowed it, for its record
        try:
            await db[CORRECTIONS].insert_one(dict(row))
            replayed = False
        except DuplicateKeyError:  # the same correction raced in; continue as its replay
            row = await db[CORRECTIONS].find_one({"_id": key})
            replayed = True
    else:
        replayed = True
    if (row["completion_id"], row["after"]["outcome"]) != (body.completion_id, body.outcome):
        raise HTTPException(409, {"code": "care_correction_operation_reused",
                                  "message": "That correction id was already used for a different change."})
    if row["state"] == "applied":
        await _tell_if_error(db, task, row, user, barn_id)   # a resend tells whoever the first attempt missed
        return {"correction": _public(row), "replayed": True}
    if row["state"] == "conflict":
        raise HTTPException(409, {"code": "care_correction_conflict",
                                  "message": "This outcome changed while you were correcting it. Reload and try again."})
    # FF-43-R004 PR 3c: the claim's correction record, before the change (nothing is read or written with either switch
    # off).
    await _record_the_claim(db, task, row, user, is_lead)

    stamp = row["corrected_at"]
    completion = await db.task_completions.find_one({"id": row["completion_id"], "barn_id": barn_id}, {"_id": 0}) or {}
    if key not in (completion.get("correction_ids") or []):
        update: Dict[str, Any] = {
            "outcome": row["after"]["outcome"], PROGRESS_FIELD: row["after"][PROGRESS_FIELD], "corrected_at": stamp,
            # Guarded on the outcome this correction was made against.
            "correction_ids": [*(completion.get("correction_ids") or []), key]}
        if "original_outcome" not in completion:
            update["original_outcome"] = row["before"]["outcome"]
        change: Dict[str, Any] = {"$set": update}
        # FF-09-R010: a row that stops closing the task releases its claim;
        # a partial that now closes it takes the claim, under the same index.
        if row["after"][PROGRESS_FIELD]:
            change["$unset"] = {CLAIM_FIELD: ""}
        elif row["before"][PROGRESS_FIELD]:
            if await ensure_claim_index(db):
                update[CLAIM_FIELD] = task_id
        try:
            moved = await db.task_completions.update_one(
                {"id": row["completion_id"], "barn_id": barn_id, "outcome": row["before"]["outcome"],
                 "voided": {"$ne": True}}, change)
        except DuplicateKeyError:
            marked = await db[CORRECTIONS].update_one({"_id": key, "state": "applying"},
                                                      {"$set": {"state": "conflict"}})
            if getattr(marked, "modified_count", 0):
                await _forget_the_claim(db, row)
            raise HTTPException(409, {"code": "care_correction_task_closed",
                                      "message": "Another recorded outcome already closed this task; correct that one."})
        if not moved.matched_count:
            # A resend of this same correction may have applied it first.
            current = await db.task_completions.find_one({"id": row["completion_id"], "barn_id": barn_id},
                                                         {"_id": 0, "correction_ids": 1}) or {}
            if key not in (current.get("correction_ids") or []):
                marked = await db[CORRECTIONS].update_one({"_id": key, "state": "applying"},
                                                          {"$set": {"state": "conflict"}})
                if getattr(marked, "modified_count", 0):
                    await _forget_the_claim(db, row)
                raise HTTPException(409, {"code": "care_correction_conflict",
                                          "message": "This outcome changed while you were correcting it. "
                                                     "Reload and try again."})
    status = await _settle_status(db, engine, task, barn_id, stamp)
    task["status"] = status
    from core import care_hay_fed   # FF-08-R003: one feeding a day, when one off the plan now counts as given, or no longer
    if care_hay_fed.change.follows(task):
        await care_hay_fed.settle(engine, task, actor_id=user["id"])
        stored = await db.tasks.find_one({"id": task_id, "barn_id": barn_id}, {"_id": 0, "status": 1}) or {}
        task["status"] = status = stored.get("status") or status
    # The event is written before the row is marked applied, under an id taken
    # from the correction, so a retry or a resend neither loses nor repeats it.
    event_id = "evt_" + key
    if not await db.task_events.find_one({"_id": event_id}, {"_id": 1}):
        try:
            await engine.emit_event(tenant_id=task.get("tenant_id") or "default", event_type=CORRECTED_EVENT,
                                    task=task, actor_user_id=user["id"], event_id=event_id,
                                    extra={"completion_id": row["completion_id"], "correction_id": key,
                                           "before": row["before"]["outcome"], "after": row["after"]["outcome"],
                                           "reason": row["reason"],
                                           "corrected_at": row["corrected_at"]})  # when typed (owner T4)
        except DuplicateKeyError:
            pass  # a resend of this correction wrote it first
    await _tell_if_error(db, task, row, user, barn_id)   # before "applied", so a crash here is retried by a resend
    await db[CORRECTIONS].update_one({"_id": key, "state": "applying"},
                                     {"$set": {"state": "applied", "task_status": status}})
    row = {**row, "state": "applied", "task_status": status}
    return {"correction": _public(row), "replayed": replayed, "task_status": status}


async def _tell_if_error(db, task: Dict[str, Any], row: Dict[str, Any], user: Dict[str, Any], barn_id: str) -> None:
    """C58: a dose corrected to an error tells the people it names. Idempotent (one notice per record and person), and
    it never raises, so it can run on every attempt of the same correction."""
    if row["after"]["outcome"] != "issue":
        return
    from core import care_dose_outcomes
    if not (care_dose_outcomes.enabled() and care_dose_outcomes.is_dose(task)):
        return
    corrected = await db.task_completions.find_one({"id": row["completion_id"], "barn_id": barn_id}, {"_id": 0})
    if corrected:
        await care_dose_outcomes.after_record(db, task, corrected, user)


# FF-21-R004: what Today shows a recorded task as. A task closed by an issue reads "completed", and with this switch off
# a partial closes one too, so the status alone would call either complete.
RECORDED_FIELD = "recorded_outcome"
_RECORDED_STATUSES = frozenset({"completed", "skipped", OPEN_STATUS})


RECORDED_BLOCK = "recorded"   # FF-21-R005 PR 2: which record speaks, and whether this reader may correct it

# How a recorded outcome is put right, as the ``recorded`` block names it (Care and Safety review, 24 Dec 2026): a
# correction here; not here for a task that keeps its own record (turnout, vet, farrier) or for a dose (C58/C59), with
# ``corrected_where`` saying where, or that no screen does yet. A string, so a later kind is a new value, not a flag.
CORRECTED_BY_CORRECTION = "correction"
CORRECTED_BY_OWN_RECORD = "own_record"
CORRECTED_BY_MEDICATIONS = "medications"


def corrected_by(task: Dict[str, Any]) -> str:
    category = task.get("category")
    if category == MEDICATION_CATEGORY:
        return CORRECTED_BY_MEDICATIONS
    if category in OWN_RECORD_CATEGORIES:
        return CORRECTED_BY_OWN_RECORD
    return CORRECTED_BY_CORRECTION


def recorded_block(task: Dict[str, Any], completion: Dict[str, Any], user: Dict[str, Any], *,
                   is_lead: bool, where: Optional[str]) -> Dict[str, Any]:
    """What a screen needs to offer a correction: the record that speaks for the task, how it is put right
    (:func:`corrected_by`), whether this person may correct it here, by :func:`correction_refusal`, the rule the
    correction route applies, and the line this reader is given (:func:`reader_lines`). Only a ``correction`` task is
    ever corrected from this block."""
    way = corrected_by(task)
    return {"completion_id": completion["id"], "outcome": completion["outcome"],
            "can_correct": way == CORRECTED_BY_CORRECTION
            and correction_refusal(task, completion, user, is_lead=is_lead) is None,
            "corrected_by": way, "corrected_where": where}


async def decorate_recorded(db, barn_id: str, tasks: List[Dict[str, Any]], user: Optional[Dict[str, Any]] = None,
                            *, is_lead: bool = False) -> None:
    """Set ``recorded_outcome`` on each task a live record speaks for: the outcome of the completion that closed it, or,
    on a task still open, ``partial`` where a live progress record stands. Read whatever the switch says, since a
    partial recorded with it off closed its task. A task with no live record gets no field, and nothing is written.

    Given the reader, and with the switch on (the correction routes are mounted only then), also set ``recorded``:
    :func:`recorded_block` for that record, the latest progress record on a task still open."""
    ids = [t["id"] for t in tasks if t.get("status") in _RECORDED_STATUSES and isinstance(t.get("id"), str)]
    if not ids:
        return
    rows = await db.task_completions.find(
        {"barn_id": barn_id, "task_id": {"$in": ids}, "voided": {"$ne": True}},
        {"_id": 0, "id": 1, "task_id": 1, "outcome": 1, PROGRESS_FIELD: 1, "server_received_at": 1,
         "completed_by_user_id": 1},
    ).sort("server_received_at", 1).to_list(None)
    closing: Dict[str, Dict[str, Any]] = {}
    progress: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        if row.get("outcome") not in OUTCOMES:
            continue
        if row.get(PROGRESS_FIELD):
            progress[row["task_id"]] = row   # the latest one received stands for the task's progress
        else:
            closing.setdefault(row["task_id"], row)   # the first live one closed it; a later one is a duplicate
    blocks = user is not None and enabled()
    speaking_for: List[tuple] = []
    for task in tasks:
        if task.get("status") == OPEN_STATUS:
            speaking = progress.get(task.get("id"))
            if speaking:
                task[RECORDED_FIELD] = "partial"
        elif task.get("status") in _RECORDED_STATUSES:
            speaking = closing.get(task.get("id"))
            if speaking:
                task[RECORDED_FIELD] = speaking["outcome"]
        else:
            speaking = None
        if speaking and blocks and isinstance(speaking.get("id"), str):
            speaking_for.append((task, speaking))
    if not speaking_for:
        return
    lines = await reader_lines(db, barn_id, speaking_for, user)
    for task, speaking in speaking_for:
        task[RECORDED_BLOCK] = recorded_block(task, speaking, user, is_lead=is_lead, where=lines[task["id"]])


async def recorded_for(db, *, barn_id: str, task_id: str, user: Dict[str, Any], is_lead: bool) -> Optional[Dict[str, Any]]:
    """The ``recorded`` block for one task, as Today's read gives it, or None (no such task here, or no live record)."""
    task = await db.tasks.find_one({"id": task_id, "barn_id": barn_id}, {"_id": 0})
    if not task:
        return None
    await decorate_recorded(db, barn_id, [task], user, is_lead=is_lead)
    return task.get(RECORDED_BLOCK)


async def mark_audited(db, key: str) -> None:
    await db[CORRECTIONS].update_one({"_id": key}, {"$set": {"audited": True}})


async def history(db, *, barn_id: str, task_id: str) -> List[Dict[str, Any]]:
    rows = await db[CORRECTIONS].find({"task_id": task_id, "barn_id": barn_id, "state": "applied"}, {"_id": 0}) \
        .sort("corrected_at", 1).to_list(200)
    return [_public(r) for r in rows]
