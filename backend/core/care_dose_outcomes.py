"""core/care_dose_outcomes.py — what a dose given from a medication task records (FF-10-R003, founder C58).

Founder C58 (3 Nov 2026): "administered, partial, not given, refused and error, each with the actual amount and
time and, where needed, a reason. An error tells barn management and the owner in the app, and the vet only where a
vet holds a grant; it never suggests a treatment."

A dose given on the Medications screen is a Task Engine completion, so the five words sit over the engine's own
outcomes, which every reader already understands: administered = done, partial, not given = skipped, refused, error =
issue. With ``CARE_DOSE_OUTCOMES_ENABLED`` on, a medication task's completion:

- carries the actual amount (``payload_actual.amount``, a number with a supported unit, the order's own rule) when the
  dose was administered, partial or an error, and none when it was not given or refused;
- carries a reason for partial, not given, refused and error;
- is dated by a time with a zone that is not in the future (a missing time is when the server received it).

An error then tells barn management, the owner side and any vet holding an active grant on the horse, in words that
say what was recorded and never what to do about it.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

from fastapi import HTTPException

_log = logging.getLogger(__name__)

ENV = "CARE_DOSE_OUTCOMES_ENABLED"
CATEGORY = "medication"
WORDS = {"done": "administered", "partial": "partial", "skipped": "not given", "refused": "refused", "issue": "error"}
WITH_AMOUNT = frozenset({"done", "partial", "issue"})
WITH_REASON = frozenset({"partial", "skipped", "refused", "issue"})
CLOCK_SKEW = timedelta(minutes=5)
NOTICE_EVENT = "care.dose_error"
NOTICE_CATEGORY = "medication"
# Set on every notice whose title names only its reader's own horses (#1508). A notice written before that named every
# horse on the task, so the bell's list shows it with the generic title instead (notifications.list_notifications).
TITLE_SCOPED = "title_scoped"
GENERIC_TITLE = "Medication error recorded"


def generic_title(row: Mapping[str, Any]) -> str:
    """The generic title for an unscoped notice; a guardian's copy keeps its "For <name>:" prefix."""
    title = row.get("title") if isinstance(row.get("title"), str) else ""
    if row.get("guardian_copy_for") and title.startswith("For ") and ": " in title:
        return f"{title.split(': ', 1)[0]}: {GENERIC_TITLE}"[:200]
    return GENERIC_TITLE

AMOUNT_REQUIRED = "Record the amount actually given, as a number with a unit (for example 2 g or 10 ml)."
AMOUNT_NOT_EXPECTED = "A dose that was not given or was refused has no amount."
REASON_REQUIRED = "Say why: a partial, not given, refused or error dose needs a reason."
TIME_UNREADABLE = "The time given must be a full date and time with its time zone."
TIME_AHEAD = "The time given can't be in the future."


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(ENV, "")
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def is_dose(task: Optional[Mapping[str, Any]]) -> bool:
    return (task or {}).get("category") == CATEGORY


def word(outcome: Optional[str]) -> Optional[str]:
    return WORDS.get(outcome or "done")


def _reason(payload_actual: Mapping[str, Any], notes: Optional[str]) -> str:
    for value in ((payload_actual or {}).get("reason"), notes):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _check_time(value: Any, now: datetime) -> None:
    if value is None:
        return   # the engine dates it when the server receives it
    try:
        moment = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, {"code": "care_dose_time_unreadable", "message": TIME_UNREADABLE})
    if moment.tzinfo is None:
        raise HTTPException(422, {"code": "care_dose_time_unreadable", "message": TIME_UNREADABLE})
    if moment > now + CLOCK_SKEW:
        raise HTTPException(422, {"code": "care_dose_time_ahead", "message": TIME_AHEAD})


ORDER = ("done", "partial", "skipped", "refused", "issue")


def rules() -> Dict[str, Any]:
    """What the Medications screen asks for each word: the server's rule, so the screen never guesses it. A dose is
    queued on the device and sent later, so the screen checks the amount by this same pattern before queueing it."""
    from core.onboarding_import_kinds import MEDICATION_DOSAGE_RE
    return {"outcomes": [{"outcome": o, "word": WORDS[o], "amount": o in WITH_AMOUNT, "reason": o in WITH_REASON}
                         for o in ORDER],
            "amount_pattern": MEDICATION_DOSAGE_RE.pattern, "clock_skew_seconds": int(CLOCK_SKEW.total_seconds())}


def check(task: Mapping[str, Any], *, outcome: str, payload_actual: Dict[str, Any], notes: Optional[str],
          completed_at: Any, now: Optional[datetime] = None) -> None:
    """Refuse a medication completion that doesn't say what C58 asks for. Writes nothing; trims the amount in place."""
    if not (enabled() and is_dose(task)):
        return
    from core.onboarding_import_kinds import MEDICATION_DOSAGE_RE  # the order's own rule (read when used)
    amount = payload_actual.get("amount")
    if outcome in WITH_AMOUNT:
        if not isinstance(amount, str) or not MEDICATION_DOSAGE_RE.match(amount):
            raise HTTPException(422, {"code": "care_dose_amount_required", "message": AMOUNT_REQUIRED})
        payload_actual["amount"] = amount.strip()
    elif amount not in (None, ""):
        raise HTTPException(422, {"code": "care_dose_amount_not_expected", "message": AMOUNT_NOT_EXPECTED})
    if outcome in WITH_REASON and not _reason(payload_actual, notes):
        raise HTTPException(422, {"code": "care_dose_reason_required", "message": REASON_REQUIRED})
    _check_time(completed_at, now or datetime.now(timezone.utc))


def check_correction(task: Mapping[str, Any], before: Optional[str], after: str) -> None:
    """A correction carries a reason but no new amount, so with the switch on it may change only what the recorded
    amount still says: between not given and refused (no amount), or an administered or partial dose found to be an
    error (the amount given stays what was given; only the verdict changes). An amount recorded with an error is never
    carried into a recorded dose (lead ruling, 10 Nov 2026): whoever records it states the real amount again. So error
    to administered or partial, administered and partial (they differ in the amount itself), and any move between an
    amount and none are voided (founder C59) and recorded again, and the original stays."""
    if not (enabled() and is_dose(task)):
        return
    before = before or "done"
    without = {before, after} <= (set(WORDS) - WITH_AMOUNT)
    found_an_error = before in ("done", "partial") and after == "issue"
    if not (without or found_an_error):
        raise HTTPException(409, {"code": "care_dose_correction_by_void",
                                  "message": "Void this dose record and record it again, so the amount given is "
                                             "recorded too."})


def correction_targets(task: Mapping[str, Any], before: Optional[str]) -> List[str]:
    """The outcomes a correction may give this recorded dose, in their usual order: each one :func:`check_correction`
    lets through, so a screen offers only what the correction route accepts and never repeats the amount rule. With
    the switch on: an administered or partial dose found to be an error, or not given and refused swapped; an error
    offers nothing (it is voided and recorded again). With it off, every other outcome."""
    targets: List[str] = []
    for after in WORDS:
        if after == before:
            continue   # the route refuses a correction that changes nothing
        try:
            check_correction(task, before, after)
        except HTTPException:
            continue
        targets.append(after)
    return targets


# ---------------- the words where a dose is read (slice 3) ----------------

_EVENT_OUTCOME = {"task.completed": "outcome", "task.skipped": "outcome", "task.partial_recorded": "outcome",
                  "task.outcome_corrected": "after"}


def word_for_event(event: Mapping[str, Any]) -> Optional[str]:
    """The C58 word for a medication task's event, where the switch is on; None for anything else."""
    if not (enabled() and event.get("category") == CATEGORY):
        return None
    key = _EVENT_OUTCOME.get(event.get("event_type"))
    if not key:
        return None
    value = (event.get("payload_snapshot") or {}).get(key)
    if value is None and event.get("event_type") == "task.completed":
        value = "done"   # a completion recorded before outcomes were explicit was a done
    return WORDS.get(value) if value is not None else None


def decorate_events(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Adds outcome_word to medication events (in place) where the switch is on; a dormant read is shaped as before."""
    if enabled():
        for item in items:
            said = word_for_event(item)
            if said:
                item["outcome_word"] = said
    return items


async def decorate_tasks(db, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Adds dose_word to each medication task a live completion closed or progressed, where the switch is on."""
    if not enabled():
        return items
    ids = [t["id"] for t in items if t.get("category") == CATEGORY and t.get("status") in
           ("completed", "skipped", "in_progress") and t.get("id")]
    if not ids:
        return items
    from core.care_task_outcomes import PROGRESS_FIELD
    closing: Dict[str, str] = {}
    progress: Dict[str, str] = {}
    async for row in db.task_completions.find({"task_id": {"$in": ids}, "voided": {"$ne": True}},
                                              {"_id": 0, "task_id": 1, "outcome": 1, "server_received_at": 1,
                                               PROGRESS_FIELD: 1}).sort("server_received_at", 1):
        # The record that closed the task says what happened; while it is open, the latest progress record does.
        (progress if row.get(PROGRESS_FIELD) else closing)[row["task_id"]] = row.get("outcome") or "done"
    for t in items:
        said = closing.get(t.get("id")) if t.get("status") != "in_progress" else progress.get(t.get("id"))
        said = said or closing.get(t.get("id")) or progress.get(t.get("id"))
        if said:
            t["dose_word"] = word(said)
    return items


# ---------------- an error tells the people C58 names ----------------

async def _vets_with_a_grant(db, horse: Mapping[str, Any]) -> List[str]:
    from core import horse_ledger_grants as hlg
    grants = await db[hlg.COLLECTION].find(
        {"horse_id": horse["id"], "grant_type": hlg.GRANT_TYPE, "category": hlg.CATEGORY_PROVIDER,
         "status": hlg.STATUS_ACTIVE}, {"_id": 0}).to_list(200)
    ids = sorted({g["grantee_user_id"] for g in grants
                  if isinstance(g.get("grantee_user_id"), str) and hlg.effective_status(g) == hlg.STATUS_ACTIVE
                  and (not g.get("barn_id") or g.get("barn_id") == horse.get("barn_id"))})
    if not ids:
        return []
    return [u["id"] for u in await db.users.find({"id": {"$in": ids}, "role": "veterinarian"},
                                                 {"_id": 0, "id": 1}).to_list(len(ids))]


async def _removed(db, horses: Iterable[Mapping[str, Any]]) -> set:
    from core.horse_ledger_grants import REMOVED_FIELD, is_removed_custodian
    return {u for h in horses for u in (h.get(REMOVED_FIELD) or []) if is_removed_custodian({"id": u}, h)}


async def _notify(db, uid: str, *, event_id: str, barn_id: str, title: str, summary: str,
                  link: Optional[str], horse_ids: List[str], task_id: Optional[str], stamp: str) -> None:
    nid = f"{NOTICE_EVENT}:{event_id}:{uid}"
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.update_one(db, {"_id": nid}, {"$setOnInsert": {
        "id": nid, "user_id": uid, "event_id": event_id, "event_type": NOTICE_EVENT, "category": NOTICE_CATEGORY,
        "barn_id": barn_id, "title": title[:200], TITLE_SCOPED: True, "summary": summary[:200], "link": link, "link_label": "See it",
        "task_id": task_id, "subject_horse_ids": horse_ids, "occurred_at": stamp, "read_at": None,
        "created_at": stamp}}, upsert=True)


DUPLICATE_REASON = "duplicate_concurrent_completion"


async def after_record(db, task: Mapping[str, Any], completion: Mapping[str, Any], user: Mapping[str, Any]) -> List[str]:
    """After a medication error is committed: one notice for each person C58 names. The dose record stands whatever
    happens here: nothing is raised, and a retry of the same record (a replay) tells whoever was missed and no one
    twice. An error recorded on top of a dose already given (a concurrent duplicate) is still an error, so it tells
    them too. Returns who was told."""
    if not (enabled() and is_dose(task) and completion.get("outcome") == "issue"):
        return []
    if completion.get("voided") and completion.get("voided_reason") != DUPLICATE_REASON:
        return []   # withdrawn: nothing to tell
    try:
        return await _tell(db, task, completion, user)
    except Exception:  # noqa: BLE001 - the dose is recorded; the next replay of it tries again
        _log.exception("care: medication error notices not sent for completion %s", completion.get("id"))
        return []


async def _tell(db, task: Mapping[str, Any], completion: Mapping[str, Any], user: Mapping[str, Any]) -> List[str]:
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    from core.barn_members import member_ids   # current members by home barn or an active second-barn membership
    from core.turnout_approvals import owner_side_recipients
    barn_id = completion.get("barn_id") or task.get("barn_id")
    horse_ids = [h for h in (task.get("linked_horse_ids") or []) if isinstance(h, str)]
    horses = await db.horses.find({"id": {"$in": horse_ids}, "barn_id": barn_id}, {"_id": 0}).to_list(20)
    removed = await _removed(db, horses)
    payload = task.get("payload") or {}
    # Never the task's own title: it is free text and can name horses a recipient is not told about (#1508 review).
    medicine = str(payload.get("med_name") or "a medication")[:80]
    recorder = str(user.get("full_name") or "Barn staff")
    stamp = completion.get("server_received_at") or datetime.now(timezone.utc).isoformat()
    told: Dict[str, Optional[str]] = {}
    # Each person is told about the horses they are told for, never the others on the same task: a task can link
    # horses with different owners, and the bell shows the title (review of #1508, 15 Nov 2026). Barn management is
    # told about all of them.
    about: Dict[str, List[Dict[str, Any]]] = {}
    management = set(await member_ids(db, barn_id, BARN_MANAGEMENT_ROLES))
    for uid in sorted(management):
        told.setdefault(uid, "/medications")
        about[uid] = list(horses)
    for horse in horses:
        for uid in await owner_side_recipients(db, barn_id, horse):
            told.setdefault(uid, f"/owner/horses/{horse['id']}")
            if horse not in about.setdefault(uid, []):
                about[uid].append(horse)
        for uid in await _vets_with_a_grant(db, horse):
            told.setdefault(uid, None)
            if horse not in about.setdefault(uid, []):
                about[uid].append(horse)
    told.pop(user.get("id"), None)   # the person who recorded it knows
    for uid in removed:
        told.pop(uid, None)
    from core.account_memberships import without_terminated_principals   # an ended or suspended account hears nothing
    current = set(await without_terminated_principals(db, list(told)))
    told = {uid: link for uid, link in told.items() if uid in current}
    summary = f"{recorder} recorded an error with this dose. The barn is following it up."
    written: List[str] = []
    for uid, link in sorted(told.items()):
        theirs = about.get(uid) or []
        names = ", ".join(h.get("name") or "a horse" for h in theirs) or "a horse"
        title = f"Medication error recorded: {medicine} for {names}"
        ids = horse_ids if uid in management else [h["id"] for h in theirs if h.get("id")]
        try:
            await _notify(db, uid, event_id=completion["id"], barn_id=barn_id, title=title, summary=summary,
                          link=link, horse_ids=ids, task_id=task.get("id"), stamp=stamp)
            written.append(uid)
        except Exception:  # noqa: BLE001 - the dose is recorded; one lost notice never blocks the others
            _log.warning("care: medication error notice not written for %s", uid, exc_info=True)
    return written
