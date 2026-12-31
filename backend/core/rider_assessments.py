"""Recording rider assessments against the approved rubric (FF-16-R008, slice 2).

Founder 2026-10-31T10:23Z (lead session): "rubric v2 approved"; the spec is
TRAINING_RIDER_RUBRIC_DRAFT_2026-10-31_v2.md. An assessment is a trainer's signed record
that a rider showed a level's skills on a given day, on a named horse. It records
evidence: it never unlocks horses, lessons, packages or entries, and no AI suggests or
reads its ratings.

* **Who may assess.** Barn management, the rider's trainer of record (their trainer, or
  the trainer who teaches one of their standing lessons), or a staff trainer the barn
  names in its rubric settings. Never the rider, a family member, a payer, other
  staff, a platform admin or any AI feature.
* **Minors.** Assessed only while they have a current verified guardian link, and only by
  management or their trainer of record: a named assessor who does not teach the minor
  may not. A rider is a minor unless every recorded fact says adult (rider_access).
  Founder C34 (2 Nov): barn management may still correct an existing record once the link
  has lapsed; the correction is marked and audited guardian_link_lapsed, and its guardian
  notice is held (one per record) until a link is verified again.
* **The record.** Discipline, level, the day, the horse, the lesson (if any), and every
  criterion of that level rated not_shown, developing or secure, with an optional note.
  It keeps the rubric version, and the barn's settings version, height and criteria wording
  in force on the day assessed. Signed when recorded; never edited. A replay answers only
  the assessor who sent it.
* **Never the assessor:** the rider's own login, their guardian, or anyone who pays for the
  rider (account link, billing responsibility, trainer billing agreement or training package),
  by identity, whatever staff role that person also holds in the barn.
* **Corrections.** A correction is a new version of the record, with a reason; the earlier
  version is kept. Two corrections of the same version cannot both land: (lineage_id,
  version) is unique, and a lineage's current record is its highest version
  (``superseded_by_id`` on the earlier one is informational, never what decides current).
* **Achieved and Mastered** are derived per skill (criterion), never stored, from current
  records by the same or different assessors on any horses (founder C33, 2 Nov): a skill is
  Achieved once rated Secure on one assessment, and Mastered once rated Secure on two
  assessments on different days (two on the same day count once). A level is Achieved when
  every skill is Achieved and Mastered when every skill is Mastered. Eventing level N also
  needs Dressage, Jumping and Cross-country each at that status at N or above. Where the barn
  sets a height for a level, only records at the height it sets now count: a changed height
  starts that level's skills over (founder C39, 2 Nov).

* **Who reads (slice 3).** Barn staff who may assess the rider see everything. Of the family:
  an adult rider's own login sees their full record; a minor's verified guardian sees the
  minor's full record; a minor's own login sees the levels reached only (discipline, level,
  Achieved or Mastered, and the day of each), never skills, ratings, notes, counts or not-yet
  levels; and the account that pays for an
  adult rider sees nothing, not even a level (founder, 31 Oct). Anyone else is answered 404.
"""
from __future__ import annotations

import logging
from contextlib import nullcontext
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import rider_rubric as rr
from core import student_reach

logger = logging.getLogger("equinesync.rider_assessments")
ASSESSMENTS = "rider_assessments"
NOTE_LIMIT = 280
REASON_LIMIT = 500
LIMIT = 500
MANAGEMENT, TRAINER_OF_RECORD, NAMED_ASSESSOR = "management", "trainer_of_record", "named_assessor"


def _te():
    from core import training_events
    return training_events


def _pa():
    from core import practice_assignments
    return practice_assignments


async def _indexes(db) -> None:
    await db[ASSESSMENTS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True,
                                       name="rider_assessments_create_once")
    await db[ASSESSMENTS].create_index([("lineage_id", 1), ("version", 1)], unique=True, name="rider_assessments_one_version")
    await db[ASSESSMENTS].create_index(
        [("barn_id", 1), ("rider_id", 1), ("notice_student_profile_id", 1), ("_id", 1)],
        partialFilterExpression={"notice_work": {"$exists": True}}, name="rider_assessment_pending_notice")
    await db[HELD_NOTICES].create_index([("rider_id", 1), ("barn_id", 1), ("released_at", 1)], name="rider_assessment_held_open")
    await db[HELD_NOTICES].create_index([("barn_id", 1), ("rider_id", 1), ("released_at", 1), ("_id", 1)],
                                        name="rider_assessment_open_pages")


async def _basis(db, user, rider: Dict[str, Any]) -> str:
    """Why this person may assess this rider, or 403. The minor rule is applied by the caller."""
    from core.permissions import can, is_platform_admin
    me = user.get("id")
    if is_platform_admin(user):
        raise HTTPException(403, "Platform admins do not assess riders.")
    if await _is_family(db, user, rider):
        raise HTTPException(403, "A rider is not assessed by their own login, their guardian or anyone who pays for them.")
    if can(user, "barn:manage"):
        return MANAGEMENT
    if (user.get("role") or "").strip().lower() == "trainer" and can(user, "training:write"):
        try:
            await _pa()._require_author(db, user, rider)
            return TRAINER_OF_RECORD
        except HTTPException:
            pass
        settings = await rr.settings(db, rider["barn_id"])
        if me in (settings.get("assessor_user_ids") or []):
            return NAMED_ASSESSOR
    raise HTTPException(403, "Only barn management, the rider's trainer, or a trainer the barn names as an assessor "
                             "assess riders.")


async def _is_family(db, user, rider: Dict[str, Any]) -> bool:
    """The rider's own login, a guardian (a link in any status: pending, active, or ended, since a former
    guardian is still a parent), or anyone who pays for the rider: by identity, whatever staff role the
    person also holds in the barn (a barn manager whose child rides there). Paying is the rider record's
    account link, or, for the rider or their student profile, a pending or active billing responsibility,
    a pending or accepted trainer billing agreement version, or a pending or active training package
    (spec: "May not: a payer or account holder"). One whose effective_through has passed, a revoked
    responsibility, a declined version, or a failed, refunded or used-up package no longer bars."""
    me, sid = user.get("id"), rider.get("student_profile_id")
    if not me:
        return True
    if me in {rider.get("account_user_id"), rider.get("user_id")}:
        return True
    from datetime import date
    current = {"$or": [{"effective_through": None}, {"effective_through": {"$gte": date.today().isoformat()}}]}
    subjects = [{"rider_id": rider["id"]}] + ([{"student_profile_id": sid}] if sid else [])
    if await db.billing_responsibilities.find_one({"payer_user_id": me, "status": {"$in": ["active", "pending"]},
                                                   "barn_id": rider["barn_id"], "$and": [{"$or": subjects}, current]},
                                                  {"_id": 0, "id": 1}):
        return True
    beneficiaries = [{"beneficiary.kind": "rider", "beneficiary.id": rider["id"]}] + (
        [{"beneficiary.kind": "student", "beneficiary.id": sid}] if sid else [])
    if await db.trainer_billing_agreements.find_one({"barn_id": rider["barn_id"], "status": "active", "versions": {"$elemMatch": {
            "payer_user_id": me, "status": {"$in": ["pending", "accepted"]}, "$and": [{"$or": beneficiaries}, current]}}},
            {"_id": 0, "id": 1}):
        return True
    if await db.trainer_package_purchases.find_one({"purchased_by_user_id": me, "rider_id": rider["id"],
                                                    "barn_id": rider["barn_id"], "status": {"$in": ["pending", "active"]}},
                                                   {"_id": 0, "id": 1}):
        return True
    if not sid:
        return False
    if str(user.get("student_profile_id") or "") == str(sid):
        return True
    if await db.student_profiles.find_one({"id": sid, "barn_id": rider["barn_id"],
                                           "$or": [{"linked_user_id": me}, {"user_id": me}]}, {"_id": 0, "id": 1}):
        return True
    return bool(await db.guardian_links.find_one({"student_profile_id": sid, "guardian_user_id": me}, {"_id": 0, "id": 1}))


WHO_PAYS_UNREAD = "who_pays_unreadable"  # whether an adult rider's guardian still acts for them couldn't be read


async def _guardian_links(db, rider: Dict[str, Any], *, limit=100) -> List[Tuple[Dict[str, Any], Optional[str]]]:
    """Each active guardian link of the rider's student profile, with why it fails the lesson workspace's
    verified rule (None when it passes). Pending and ended links are not current guardians and are left out.
    A link must also stand outright (minor_safety.guardian_link_stands, lead 1 Nov: fail closed): an expiry
    that cannot be read, or a restriction of any scope or workflow, fails it. An adult rider's links are
    _adult_links'."""
    from datetime import datetime, timezone
    from core.minor_safety import (AUTHORITY_SCOPE_LESSON_PARTICIPATION, GUARDIAN_LINK_ACTIVE, WORKFLOW_LESSON_READY,
                                   _link_failure_reason, guardian_link_stands, minor_status_for_student)
    sid, barn = rider.get("student_profile_id"), rider.get("barn_id")
    if not sid or not barn:
        return []
    student = await db.student_profiles.find_one({"id": sid, "barn_id": barn}, {"_id": 0})
    if not student or student.get("deleted_at") or student.get("status") in {"deleted", "inactive", "archived"}:
        return []
    now = datetime.now(timezone.utc)
    query = {"student_profile_id": sid, "status": GUARDIAN_LINK_ACTIVE,
             "$or": [{"barn_id": barn}, {"barn_id": None}, {"barn_id": {"$exists": False}}]}
    links = await db.guardian_links.find(query, {"_id": 0} if limit is not None else None).to_list(limit)
    out = []
    for link in links:
        reason = ("consent_not_granted" if link.get("consent_status") != "granted" else
                  _link_failure_reason(link, student=student, barn_id=barn, workflow=WORKFLOW_LESSON_READY,
                                       required_scope=AUTHORITY_SCOPE_LESSON_PARTICIPATION, as_of=now))
        if reason is None and not guardian_link_stands(link, student=student,
                                                      required_scope=AUTHORITY_SCOPE_LESSON_PARTICIPATION, as_of=now):
            reason = "link_does_not_stand"
        out.append((link, reason))
    return await _adult_links(db, barn, student, out) if minor_status_for_student(student) == "adult" else out


async def _adult_links(db, barn_id: str, student: Dict[str, Any], links):
    """Turning 18 changes only the rider's messages with their trainer, so an adult rider's guardian is still told: while
    a link of theirs stands and they still act for the rider (core.rider_billing.guardian_keeps). Anyone else is left
    out, with every link they have, as someone whose link has ended is. A guardian who stays keeps all their links, so a
    restriction on any of them still counts. When who pays can't be read, every link of theirs fails for
    WHO_PAYS_UNREAD, so another link's reason never hides that they may still have to be told."""
    from core import rider_billing
    keeps: Dict[str, bool] = {}
    for link, reason in links:
        guardian = link.get("guardian_user_id")
        if reason is not None or not guardian or guardian in keeps:
            continue
        try:
            if await rider_billing.guardian_keeps(db, barn_id, student, guardian):
                keeps[guardian] = True
        except rider_billing.WhoPaysUnreadable:
            keeps[guardian] = False
    return [(link, reason if keeps[link["guardian_user_id"]] else WHO_PAYS_UNREAD)
            for link, reason in links if link.get("guardian_user_id") in keeps]


async def has_verified_guardian(db, rider: Dict[str, Any]) -> bool:
    """Whether the rider's student profile has a current verified guardian link (the lesson workspace's rule)."""
    return any(reason is None for _, reason in await _guardian_links(db, rider))


async def require_assessor(db, user, rider: Dict[str, Any], *, correcting: bool = False) -> str:
    """Founder C34 (2 Nov): barn management may correct an existing record of a minor whose guardian link has
    lapsed; a new assessment, and anyone else's correction, still needs a current verified link."""
    basis = await _basis(db, user, rider)
    if await _pa()._is_minor(db, user, rider):
        if basis == NAMED_ASSESSOR:
            raise HTTPException(403, "A minor is assessed only by barn management or a trainer who teaches them.")
        if not await has_verified_guardian(db, rider) and not (correcting and basis == MANAGEMENT):
            raise HTTPException(409, {"code": "guardian_link_required",
                                      "message": "A minor is assessed only while they have a current verified guardian link."})
    return basis


def _level_criteria(settings: Dict[str, Any], discipline: Any, level: Any) -> Tuple[str, int, Dict[str, Any]]:
    if not isinstance(discipline, str) or discipline not in rr.KEYS:
        raise HTTPException(422, f"discipline is one of: {', '.join(rr.KEYS)}.")
    if type(level) is not int or level not in rr.LEVELS:
        raise HTTPException(422, "level is a whole number from 1 to 5.")
    used = next((d for d in rr.rubric(settings)["disciplines"] if d["key"] == discipline), None)
    if not used:
        raise HTTPException(409, {"code": "discipline_off", "message": "This barn has switched that discipline off."})
    return discipline, level, used["levels"][level - 1]


def _ratings(value: Any, criteria: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    te = _te()
    if not isinstance(value, list) or len(value) != len(criteria):
        raise HTTPException(422, f"ratings rates each of this level's {len(criteria)} criteria once.")
    out: Dict[int, Dict[str, Any]] = {}
    for item in value:
        if not isinstance(item, dict) or set(item) - {"index", "rating", "note"}:
            raise HTTPException(422, "Each rating gives index, rating and an optional note.")
        index = item.get("index")
        if type(index) is not int or not 0 <= index < len(criteria) or index in out:
            raise HTTPException(422, f"ratings rates each of this level's {len(criteria)} criteria once.")
        if item.get("rating") not in rr.RATINGS:
            raise HTTPException(422, f"rating is one of: {', '.join(rr.RATINGS)}.")
        out[index] = {"index": index, "text": criteria[index]["text"], "rating": item["rating"],
                      "note": te._text(item.get("note"), "note", NOTE_LIMIT)}
    return [out[i] for i in range(len(criteria))]


async def _evidence(db, user, rider: Dict[str, Any], body: Dict[str, Any],
                    recorded: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The day, horse and lesson, checked against the barn's own records. For a correction (``recorded``),
    only what the correction changes is checked: a horse or lesson changed since stays as recorded."""
    from core.tenancy import barn_filter
    te, pa = _te(), _pa()
    # A correction form may resend every field: only a value that differs from the record is a change.
    given = (lambda key: True) if recorded is None else (lambda key: key in body and body[key] != recorded.get(key))
    out = {k: recorded.get(k) for k in ("date", "horse_id", "lesson_id")} if recorded else {}
    if given("date"):
        day = te._date(body.get("date"), "date")
        if not day:
            raise HTTPException(422, "date is required.")
        if day > await pa._barn_today(db, rider["barn_id"]):
            raise HTTPException(422, "An assessment records a day that has happened.")
        out["date"] = day
    if given("horse_id"):
        horse_id = te._id(body.get("horse_id"), "horse_id")
        horse = await db.horses.find_one(barn_filter(user, {"id": horse_id}), {"_id": 0, "id": 1, "deleted_at": 1})
        if not horse or horse.get("deleted_at"):
            raise HTTPException(422, "horse_id is a horse in this barn.")
        out["horse_id"] = horse_id
    if given("lesson_id"):
        out["lesson_id"] = None if body.get("lesson_id") is None else te._id(body.get("lesson_id"), "lesson_id")
    if out["lesson_id"] and (given("lesson_id") or given("date")):
        lesson = await db.lessons.find_one(barn_filter(user, {
            "id": out["lesson_id"], "deleted_at": {"$exists": False}, "cancelled": {"$ne": True}, "status": {"$ne": "cancelled"},
            "$or": [{"rider_id": rider["id"]}, {"substitute_rider_id": rider["id"]}]}), {"_id": 0})
        if not lesson or (lesson.get("substitute_rider_id") or lesson.get("rider_id")) != rider["id"]:
            raise HTTPException(422, "lesson_id is a standing lesson this rider rode.")
        if await pa._barn_day(db, rider["barn_id"], lesson.get("start_time")) != out["date"]:
            raise HTTPException(422, "date is the day of that lesson.")
    return out


async def _settings_on(db, barn_id: str, day: str) -> Dict[str, Any]:
    """The barn's rubric settings in force at the end of that barn-local day (the heights the rider jumped).
    A version is in force until the ``until`` its history entry records. Only the last 50 versions are
    kept, so a day before the oldest kept one gets the oldest kept version."""
    from datetime import date, datetime, time, timedelta, timezone
    from core import barn_clock
    current = await rr.settings(db, barn_id)
    zone = await barn_clock.barn_zone(db, barn_id)
    end = datetime.combine(date.fromisoformat(day) + timedelta(days=1), time(0), tzinfo=zone).astimezone(timezone.utc)
    for entry in sorted(current.get("history") or [], key=lambda e: e.get("version", 0)):
        try:
            until = datetime.fromisoformat(str(entry.get("until")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if (until if until.tzinfo else until.replace(tzinfo=timezone.utc)) > end:
            return {**current, "version": entry.get("version", 0), "heights": entry.get("heights") or current.get("heights")}
    return current


def view(row: Dict[str, Any], *, current: bool = True) -> Dict[str, Any]:
    keys = ("id", "lineage_id", "version", "rider_id", "discipline", "level", "date", "horse_id", "lesson_id", "rubric_version",
            "settings_version", "height_cm", "criteria", "all_secure", "assessor_user_id", "assessor_basis", "signed_at",
            "corrects_id", "correction_reason")
    return {**{k: row.get(k) for k in keys}, "current": current,
            **({"guardian_link_lapsed": True} if row.get("guardian_link_lapsed") else {})}


async def _insert(db, row: Dict[str, Any], body_hash: str) -> Dict[str, Any]:
    te = _te()
    try:
        await db[ASSESSMENTS].insert_one(dict(row))
    except DuplicateKeyError:
        winner = await db[ASSESSMENTS].find_one({"barn_id": row["barn_id"], "create_request_id": row["create_request_id"]},
                                                {"_id": 0})
        if winner and winner.get("create_body_hash") == body_hash and winner.get("assessor_user_id") == row["assessor_user_id"]:
            return winner  # this request, recorded by a retry that won
        if winner:
            raise te._changed("request_id_reused", "This request id was already used for a different assessment.") from None
        raise te._changed("assessment_changed", "This assessment was corrected meanwhile. Review it again.") from None
    return row


async def _replayed(db, user, barn_id: str, request_id: str, body_hash: str) -> Optional[Dict[str, Any]]:
    """An earlier answer to this request, for the assessor who sent it (callers authorize first)."""
    prior = await db[ASSESSMENTS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if prior and (prior.get("create_body_hash") != body_hash or prior.get("assessor_user_id") != user.get("id")):
        raise _te()._changed("request_id_reused", "This request id was already used for a different assessment.")
    return prior


async def record(db, user, rider_id: str, body: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    """Sign one assessment of one rider at one discipline and level: (the record, whether this call signed it)."""
    te, pa = _te(), _pa()
    rider = await pa._rider(db, user, rider_id)
    unknown = set(body) - {"request_id", "discipline", "level", "date", "horse_id", "lesson_id", "ratings"}
    if unknown:
        raise HTTPException(422, f"Unknown assessment fields: {', '.join(sorted(unknown))}.")
    request_id = te.request_id_of(body.get("request_id"))
    body_hash = te._digest(["record", rider["id"], body])
    basis = await require_assessor(db, user, rider)
    await _indexes(db)
    prior = await _replayed(db, user, rider["barn_id"], request_id, body_hash)
    if prior:
        return view(prior), False
    evidence = await _evidence(db, user, rider, body)
    # A discipline switched off now takes no new assessments; the heights are those of the day assessed.
    _level_criteria(await rr.settings(db, rider["barn_id"]), body.get("discipline"), body.get("level"))
    settings = await _settings_on(db, rider["barn_id"], evidence["date"])
    discipline, level, used = _level_criteria({**settings, "disciplines_off": []}, body.get("discipline"), body.get("level"))
    criteria = _ratings(body.get("ratings"), used["criteria"])
    assessment_id = te._new("ras")
    now = te._now()
    row = {"id": assessment_id, "lineage_id": assessment_id, "version": 1, "barn_id": rider["barn_id"], "rider_id": rider["id"],
           "discipline": discipline, "level": level, **evidence, "rubric_version": rr.RUBRIC_VERSION,
           "settings_version": settings.get("version", 0), "height_cm": used.get("height_cm"), "criteria": criteria,
           "all_secure": all(c["rating"] == "secure" for c in criteria), "assessor_user_id": user.get("id"),
           "assessor_basis": basis, "signed_at": now, "corrects_id": None, "correction_reason": None,
           "create_request_id": request_id, "create_body_hash": body_hash}
    saved = await _insert(db, row, body_hash)
    return view(saved), saved["id"] == assessment_id


async def correct(db, user, assessment_id: str, body: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
    """A new version of a signed assessment, with a reason. Discipline and level stay as recorded:
    a record at the wrong level is corrected to all not_shown with that reason, and a new one recorded."""
    te = _te()
    unknown = set(body) - {"request_id", "version", "reason", "date", "horse_id", "lesson_id", "ratings"}
    if unknown:
        raise HTTPException(422, f"Unknown correction fields: {', '.join(sorted(unknown))}.")
    request_id = te.request_id_of(body.get("request_id"))
    assessment_id = te._id(assessment_id, "assessment_id")
    body_hash = te._digest(["correct", assessment_id, body])
    # Index creation is an authorized preflight outside the transaction. The signature
    # itself uses current authority again inside the transaction that fences the rider.
    await _correction_source(db, user, assessment_id)
    await _indexes(db)
    try:
        return await _notice_transaction(db, _sign_correction, user, assessment_id, body, request_id, body_hash)
    except DuplicateKeyError:
        # A duplicate insert aborts its transaction. Authorize the caller and read the winner in a new snapshot.
        return await _notice_transaction(db, _sign_correction, user, assessment_id, body, request_id, body_hash,
                                         replay_only=True)


async def _correction_source(db, user, assessment_id):
    from core.tenancy import barn_filter

    earlier = await db[ASSESSMENTS].find_one(barn_filter(user, {"id": assessment_id}), {"_id": 0})
    if not earlier:
        raise HTTPException(404, "Assessment not found")
    riders = await db.riders.find(barn_filter(user, {"id": earlier["rider_id"]})).to_list(2)
    if len(riders) != 1:
        raise HTTPException(404, "Rider not found")
    # An assessment of a rider whose student is withheld from this person reads as missing.
    rider = await student_reach.refuse_rider(db, user, riders[0], missing="Assessment not found", unread=student_reach.RIDER_UNREAD)
    basis = await require_assessor(db, user, rider, correcting=True)
    if basis != MANAGEMENT and earlier.get("assessor_user_id") != user.get("id"):
        raise HTTPException(403, "An assessment is corrected by its assessor or by barn management.")
    return earlier, rider, basis


async def _sign_correction(db, user, assessment_id, body, request_id, body_hash, *, replay_only=False):
    te, pa = _te(), _pa()
    earlier, rider, basis = await _correction_source(db, user, assessment_id)
    prior = await _replayed(db, user, earlier["barn_id"], request_id, body_hash)
    if prior:
        return view(prior), False
    if replay_only:
        raise te._changed("assessment_changed", "This assessment was corrected meanwhile. Review it again.")
    await _lock_recheck_source(db, "riders", rider)
    latest = await _latest_notice_version(db, rider, earlier["lineage_id"])
    if te._version(body) != earlier["version"] or latest["id"] != earlier["id"]:
        raise te._changed("assessment_changed", "This assessment was corrected meanwhile. Review it again.", view(latest))
    # Only management passes require_assessor for a minor with no current verified link (C34): mark it.
    lapsed = (basis == MANAGEMENT and await pa._is_minor(db, user, rider) and not await has_verified_guardian(db, rider))
    reason = te._text(body.get("reason"), "reason", REASON_LIMIT, required=True)
    # The criteria as recorded that day, so a later rubric or height change never rewrites them.
    criteria = _ratings(body.get("ratings"), [{"text": c["text"]} for c in earlier["criteria"]])
    evidence = await _evidence(db, user, rider, body, recorded=earlier)
    if lapsed and any(evidence.get(k) != earlier.get(k) for k in evidence):
        # Lead ruling under C34 (2 Nov): with the link lapsed a correction changes ratings and notes only; a new day,
        # horse or lesson would be a new assessment, which still needs a current verified link.
        raise HTTPException(409, {"code": "lapsed_correction_ratings_only",
                                  "message": "While the guardian link has lapsed, a correction may change only the "
                                             "ratings and notes, not the day, horse or lesson."})
    if evidence["date"] != earlier["date"] and (await _settings_on(db, rider["barn_id"], evidence["date"])).get(
            "version", 0) != earlier.get("settings_version"):
        # The heights and wording kept are those of the recorded day; another day's may differ.
        raise te._changed("settings_differ_that_day", "The barn's rubric settings were different on that day. "
                                                      "Correct this record to all not_shown and record that day anew.")
    if criteria == earlier["criteria"] and all(evidence[k] == earlier.get(k) for k in evidence):
        raise te._changed("no_change", "That is the assessment as recorded.")
    now = te._now()
    row = {**{k: earlier[k] for k in ("lineage_id", "barn_id", "rider_id", "discipline", "level", "rubric_version",
                                      "settings_version", "height_cm")},
           "id": te._new("ras"), "version": earlier["version"] + 1, **evidence, "criteria": criteria,
           "notice_student_profile_id": rider.get("student_profile_id"),
           "all_secure": all(c["rating"] == "secure" for c in criteria), "assessor_user_id": user.get("id"),
           "assessor_basis": basis, "signed_at": now, "corrects_id": earlier["id"], "correction_reason": reason,
           "create_request_id": request_id, "create_body_hash": body_hash,
           **({"guardian_link_lapsed": True} if lapsed else {})}
    if lapsed and row["notice_student_profile_id"]:
        row.update(notice_work="first_callback", notice_signer_role=user.get("role"), notice_latest_only=True)
    await db[ASSESSMENTS].insert_one(dict(row))
    supersede = {"$set": {"superseded_by_id": row["id"], "superseded_at": row["signed_at"]}}
    if earlier.get("notice_work") == "first_callback":
        # The previous version never completed its ordinary callback. A late request
        # for it must not start that delivery after the newer correction is signed.
        supersede["$unset"] = {"notice_work": "", "notice_signer_role": ""}
    # The highest version was verified under the rider fence, independently of its informational pointer.
    await db[ASSESSMENTS].update_one({"id": earlier["id"], "barn_id": earlier["barn_id"],
                                      "lineage_id": row["lineage_id"], "version": earlier["version"]}, supersede)
    return view(row), True


STATUSES = ("not_yet", "achieved", "mastered")


def _skills(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each skill (criterion) of one discipline and level: Achieved on its first Secure day, Mastered on its
    second different Secure day (founder C33, 2 Nov: two on the same day count once)."""
    by_index: Dict[int, Dict[str, Any]] = {}
    for row in sorted(rows, key=lambda r: (r["date"], r.get("signed_at") or "")):
        for c in row.get("criteria") or []:
            skill = by_index.setdefault(c["index"], {"index": c["index"], "days": set()})
            skill["text"] = c.get("text")  # the wording on the latest day it was assessed
            if c.get("rating") == "secure":
                skill["days"].add(row["date"])
    out = []
    for index in sorted(by_index):
        days = sorted(by_index[index]["days"])
        out.append({"index": index, "text": by_index[index]["text"],
                    "status": STATUSES[min(len(days), 2)],
                    "achieved_on": days[0] if days else None, "mastered_on": days[1] if len(days) > 1 else None})
    return out


def _same_height(a: Any, b: Any) -> bool:
    """Heights are whole centimetres (rider_rubric._clean accepts plain ints only): anything else never matches,
    so 50.9, "50" or True is never taken for a height (lead, 2 Nov)."""
    return type(a) is int and type(b) is int and a == b


def standing(current: List[Dict[str, Any]], heights: Optional[Dict[str, Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Per discipline and level assessed, from current records only: each skill's status, and the level's.
    A level is Achieved once every skill is Achieved, and Mastered once every skill is Mastered (on the last
    skill's day). Eventing level N also needs Dressage, Jumping and Cross-country each at that status at
    level N or above. Founder C39 (2 Nov): where the barn sets a height for a level, only records at the
    height it sets now count, so a changed height starts that level's skills over (`heights` is the barn's
    current settings; records keep the height of their day)."""
    groups: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    for row in current:
        groups.setdefault((row["discipline"], row["level"]), []).append(row)
    now = {key: ((heights or {}).get(key[0]) or {}).get(str(key[1])) for key in groups}
    counted = {key: [r for r in rows if now[key] is None or _same_height(r.get("height_cm"), now[key])]
               for key, rows in groups.items()}
    skills = {key: _skills(rows) for key, rows in counted.items()}

    def own_day(key, status: str) -> Optional[str]:  # the day every skill of this level reached `status`
        days = [s[f"{status}_on"] for s in skills[key]]
        return max(days) if days and all(days) else None

    def phase_day(phase: str, level: int, status: str) -> Optional[str]:  # first day the phase stood there
        days = [own_day(k, status) for k in skills if k[0] == phase and k[1] >= level]
        days = [d for d in days if d]
        return min(days) if days else None

    out = []
    for key in sorted(groups, key=lambda k: (rr.KEYS.index(k[0]), k[1])):
        discipline, level = key
        reached: Dict[str, Optional[str]] = {}
        waiting: Dict[str, List[str]] = {}
        for status in ("achieved", "mastered"):
            phases = {p: phase_day(p, level, status) for p in rr.EVENTING_PHASES} if discipline == "eventing" else {}
            waiting[status] = [p for p, day in phases.items() if day is None]
            own = own_day(key, status)
            reached[status] = max([own, *phases.values()]) if own and not waiting[status] else None
        status = "mastered" if reached["mastered"] else "achieved" if reached["achieved"] else "not_yet"
        out.append({"discipline": discipline, "level": level, "status": status,
                    "achieved": reached["achieved"] is not None, "achieved_on": reached["achieved"],
                    "mastered": reached["mastered"] is not None, "mastered_on": reached["mastered"],
                    "assessments": len(counted[key]), "skills": skills[key],
                    **({"height_cm": now[key]} if now[key] is not None else {}),
                    **({"phases_not_yet_achieved": waiting["achieved"], "phases_not_yet_mastered": waiting["mastered"]}
                       if discipline == "eventing" else {})})
    return out


async def _assessor_names(db, rows: List[Dict[str, Any]]) -> Dict[str, str]:
    ids = sorted({r.get("assessor_user_id") for r in rows if r.get("assessor_user_id")})
    users = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "name": 1}).to_list(len(ids) or 1)
    return {u["id"]: u.get("full_name") or u.get("name") or "" for u in users}


async def _full(db, rider: Dict[str, Any]) -> Dict[str, Any]:
    """Current records, earlier versions and standing: what staff, an adult rider and a minor's guardian read."""
    # Newest signature first: a later version is always signed after the one it corrects, so a cap
    # never keeps an earlier version of a record without its later one.
    rows = await db[ASSESSMENTS].find({"barn_id": rider["barn_id"], "rider_id": rider["id"]}, {"_id": 0}
                                      ).sort([("signed_at", -1), ("id", 1)]).to_list(LIMIT)
    top: Dict[str, int] = {}
    for row in rows:
        top[row["lineage_id"]] = max(top.get(row["lineage_id"], 0), row["version"])
    current = [r for r in rows if r["version"] == top[r["lineage_id"]]]
    names = await _assessor_names(db, rows)
    return {"rider_id": rider["id"], "rubric_version": rr.RUBRIC_VERSION,
            "assessments": [{**view(r, current=r["version"] == top[r["lineage_id"]]),
                             "assessor_name": names.get(r.get("assessor_user_id"), "")} for r in rows],
            "standing": standing(current, (await rr.settings(db, rider["barn_id"])).get("heights") or {}),
            "capped": len(rows) >= LIMIT,
            "note": "An assessment records what a trainer saw on a day. It is not a riding clearance or a safety certificate."}


async def staff_view(db, user, rider_id: str) -> Dict[str, Any]:
    """The rider's assessments for those who may assess them: current records, earlier versions, and standing."""
    rider = await _pa()._rider(db, user, rider_id)
    await _basis(db, user, rider)
    await release_held_notices(db, user, rider, staff_read=True)
    return {**await _full(db, rider), "reader": "staff"}


async def _own_login(db, user, rider: Dict[str, Any]) -> bool:
    """The rider's own login: their student profile is linked to this person (never the paying-account link).
    A user record naming the profile counts only while the profile names no one else (as own_lessons does)."""
    sid, me = rider.get("student_profile_id"), user.get("id")
    if not sid or not me:
        return False
    from core.own_lessons import _available
    profile = await db.student_profiles.find_one({"id": sid, "barn_id": rider["barn_id"]}, {"_id": 0})
    if not _available(profile):  # a profile no longer in use is no one's own login (as own_lessons)
        return False
    if profile.get("linked_user_id") == me:
        return True
    return str(user.get("student_profile_id") or "") == str(sid) and profile.get("linked_user_id") in (None, "")


def _login_says_minor(user: Dict[str, Any]) -> bool:
    """The reader's own login records them as a minor: issued logins copy the profile's status and birth date."""
    from core.minor_safety import MINOR_STATUS_ADULT, minor_status_from_birthdate
    status = str(user.get("minor_status") or "").strip().lower()
    if status and status not in (MINOR_STATUS_ADULT, "unknown"):
        return True
    return bool(user.get("birthdate")) and minor_status_from_birthdate(user.get("birthdate")) != MINOR_STATUS_ADULT


async def _visible_family_rider(db, user, wanted):
    from core.own_lessons import ROLES as WORKSPACE_ROLES, _available, visible_riders
    from core.tenancy import barn_filter
    if (user.get("role") or "").strip().lower() in WORKSPACE_ROLES:
        return next((r for r in await visible_riders(db, user) if r.get("id") == wanted), None)
    # Staff keep their family rights. The caller must still establish the relationship.
    rider = await db.riders.find_one(barn_filter(user, {"id": wanted}), {"_id": 0})
    return rider if _available(rider) else None


async def family_view(db, user, rider_id: str) -> Dict[str, Any]:
    """What the rider's family reads: see "Who reads" above. A reader who may not read is answered 404.
    Barn staff who are also family (a manager whose child rides) read exactly this view as family."""
    pa = _pa()
    rider = await _visible_family_rider(db, user, _te()._id(rider_id, "rider_id"))
    if not rider:
        raise HTTPException(404, "Rider not found")
    minor = await pa._is_minor(db, user, rider)
    if await _own_login(db, user, rider):
        if not (minor or _login_says_minor(user)):  # every recorded fact, the reader's own login included
            return {**await _full(db, rider), "reader": "rider"}
        full = await _full(db, rider)
        labels = {d["key"]: d["label"] for d in rr.DISCIPLINES}
        achieved = [{"discipline": s["discipline"], "discipline_label": labels[s["discipline"]], "level": s["level"],
                     "status": s["status"], "achieved_on": s["achieved_on"], "mastered_on": s["mastered_on"],
                     **({"height_cm": s["height_cm"]} if s.get("height_cm") is not None else {})}
                    for s in full["standing"] if s["achieved"]]
        return {"rider_id": rider["id"], "reader": "rider", "levels_achieved": achieved,
                "note": "Levels achieved in EquineSync's own rubric. They are not the certifications of any riding body."}
    # An adult rider's guardian reads on, and is told, until the rider has taken over the billing (pa.verified_guardian,
    # guardian_audience).
    if await pa.verified_guardian(db, user, rider):
        return {**await _full(db, rider), "reader": "guardian"}
    # The account that pays for an adult rider, or anyone else the lesson workspace lets see the rider.
    raise HTTPException(404, "Rider not found")


NOTICE_PREFIX = "rider-assessment-signed"


async def notify_guardians(db, user, signed: Dict[str, Any], *, fresh: bool, request=None) -> Dict[str, List[str]]:
    """Tell each verified guardian of a minor, and of an adult rider while that guardian still acts for them
    (_adult_links), that an assessment was signed or corrected (lead, 31 Oct: an in-app notice until a Messages
    guardian-thread send path exists). The notice names the rider and links to the record; it carries none of the
    assessment.

    * A guardian is told only when they could open the record: their account is usable and they pass the
      same verified-guardian rule the family read uses. A link that restricts communication or messaging,
      or fails that rule (suspended, disputed, expired, restricted, consent not granted), is skipped, and
      the skip audited once, on the call that signed.
    * One notice per signed version and guardian, keyed on _id, so a replay or a retry tells no one twice.
      A write that fails is logged and audited; it is made good only if the client retries the request.
    * A parked correction uses the lineage release transaction, which reports the released lineage.
    * Nothing here raises: the signature stands whatever happens to the notice."""
    from core import audit
    from core.tenancy import resolve_barn_id
    corrected = (signed.get("version") or 1) > 1
    try:
        if corrected:
            return await _notice_transaction(db, _correction_notice, user, signed, fresh=fresh, request=request)
        return await _notify(db, user, signed, fresh=fresh, request=request)
    except Exception:
        logger.warning("Assessment guardian notice recipients could not be confirmed")
        # The correction's party lookup may itself have failed.
        await audit.record(action="rider_assessment.guardian_notice_failed", barn_id=resolve_barn_id(user),
                           user=None if corrected else user, request=None if corrected else request,
                           resource_type="rider_assessment", resource_id=signed.get("id"), outcome="failed",
                           metadata={"stage": "recipients"}, _db=db)
        return {"notified": [], "skipped": [], "failed": ["*"]}


def _restricts_communication(link: Dict[str, Any]) -> bool:
    from core.minor_safety import AUTHORITY_SCOPE_COMMUNICATION, WORKFLOW_MESSAGING
    scopes = {str(x).strip().upper() for x in (link.get("restricted_scopes") or [])}
    workflows = {str(x).strip().lower() for x in (link.get("restricted_workflows") or [])}
    return AUTHORITY_SCOPE_COMMUNICATION in scopes or WORKFLOW_MESSAGING in workflows


async def guardian_audience(db, rider: Dict[str, Any], *, assessment=False, lock_sources=False) -> Dict[str, Any]:
    """Which of a rider's guardians may be told about them, by the student profile (C47, HLF-115, C48): a minor's, and
    an adult's while that guardian still acts for them (_adult_links).

    ``{"reasons": {guardian: None (tell) or why not}, "cases": {guardian: case id}, "uncertain": bool,
    "verified": bool}``. A guardian is told only when their own link stands for lesson participation (consent
    granted, not restricted or expired), their account is usable, communication is not restricted, they are a
    verified guardian of the rider, and safeguarding.notice_cases withholds no one from them. When that read fails,
    every guardian is withheld (``uncertain``): no one is told while it cannot be known who is withheld. A guardian
    for whom who pays can't be read is not told either, and that is ``uncertain`` too. Shared by assessment notices and
    lesson notices (FF-15-R010 slice 5)."""
    snapshot = await _guardian_links(db, rider, limit=None if assessment else 100)
    uncertain = False
    # HLF-115: a guardian an open protected report names is never told (as messages, the inbox and adulthood do).
    try:
        from core.safeguarding import notice_cases
        withheld, cases = await notice_cases(db, rider.get("student_profile_id"))   # one read decides both
    except Exception as error:  # fail closed: no guardian is told while it cannot be known who is withheld
        if lock_sources and isinstance(error, PyMongoError) and error.has_error_label("TransientTransactionError"):
            raise
        logger.warning("Protected-report holds could not be read for guardian notices")
        withheld, cases, uncertain = set(), {}, True
    audience = await _audience_from_snapshot(db, rider, snapshot, withheld, cases, uncertain,
                                             assessment=assessment, lock_sources=lock_sources)
    if lock_sources:
        for link, _ in snapshot:
            uid = link.get("guardian_user_id")
            if uid and audience["reasons"][str(uid)] is None:
                await _lock_recheck_source(db, "guardian_links", link)
    return audience


async def _audience_from_snapshot(db, rider, snapshot, withheld, cases, uncertain, *, assessment=False, lock_sources=False):
    from core.rider_billing import WhoPaysUnreadable
    pa = _pa()
    by_guardian: Dict[str, List[Tuple[Dict[str, Any], Optional[str]]]] = {}
    for link, reason in snapshot:
        if link.get("guardian_user_id"):
            by_guardian.setdefault(str(link["guardian_user_id"]), []).append((link, reason))
    reasons: Dict[str, Optional[str]] = {}
    for guardian, links in by_guardian.items():
        account = await db.users.find_one({"id": guardian}, {"password_hash": 0} if assessment else {"_id": 0})
        if uncertain or guardian in withheld:
            reason = "exceptions_unreadable" if uncertain else "guardian_notice_exception"
        elif (not account or account.get("disabled")
                or str(account.get("account_status") or "active").lower() in {"disabled", "deleted", "suspended"}):
            if assessment and lock_sources and account:
                # Reinstatement writes this same user row before it looks for waiting assessments.
                await _lock_recheck_source(db, "users", account)
            reason = "account_unavailable"
        elif any(_restricts_communication(link) for link, _ in links):
            reason = "communication_restricted"
        elif not any(r is None for _, r in links):  # this guardian's own link must stand, not a sibling's
            reason = next((r for _, r in links if r), None) or "not_verified"
        else:
            try:
                reads = (await _assessment_reader(db, account, rider, lock_sources=lock_sources) if assessment else
                         await pa.verified_guardian(db, {**account, "barn_id": rider["barn_id"]}, rider))
                reason = None if reads else "not_verified"
            except WhoPaysUnreadable:
                reason = WHO_PAYS_UNREAD
        reasons[guardian] = reason
    return {"reasons": reasons, "cases": cases, "uncertain": uncertain or WHO_PAYS_UNREAD in reasons.values(),
            "verified": any(reason is None for _, reason in snapshot)}


async def _assessment_reader(db, account, rider, *, lock_sources):
    """Resolve the guardian in the assessment barn with the same role and rider visibility as a family read."""
    from core.account_memberships import principal_is_current
    from core.active_barn import apply_active_barn, strict_membership_reads
    from core.auth import pending_account_blocked
    from core.config import user_verification_ok
    from core.guardian_managed_login import guardian_managed
    from core.rider_access import is_live_record
    from core.tenancy import make_require_active_facility, resolve_barn_id

    if (not rr.enabled() or not principal_is_current(account) or pending_account_blocked(account, None)
            or not user_verification_ok(account) or await guardian_managed(db, account, in_transaction=lock_sources)):
        return False
    barn_id = rider["barn_id"]
    reader = {**account, "barn_id": resolve_barn_id(account)}
    try:
        with strict_membership_reads():
            await apply_active_barn(db, reader, barn_id)
            # The mounted facility gate treats a direct call as a read (including in read-only mode).
            await make_require_active_facility(db, lambda: None)(user=reader, request=None)
            visible = await _visible_family_rider(db, reader, rider["id"])
    except HTTPException as error:
        if error.status_code in (402, 403, 409):
            return False
        raise
    if (not reader.get("role") or not visible or not is_live_record(visible)
            or visible.get("student_profile_id") != rider.get("student_profile_id")
            or await _own_login(db, reader, visible) or not await _pa().verified_guardian(db, reader, visible)):
        return False
    if lock_sources:
        await _lock_recheck_source(db, "users", account)
        barn = await db.barns.find_one({"id": barn_id})
        if barn:
            await _lock_recheck_source(db, "barns", barn)
        if reader["home_barn_id"] != barn_id:
            # The oldest current guest row decides the effective role. An older row can also be reinstated.
            matches = {"user_id": reader["id"], "account_type": "facility", "source": {"$ne": "users_mirror"},
                       "$or": [{"barn_id": barn_id}, {"barn_id": {"$in": [None, ""]}, "account_id": barn_id}]}
            async for member in db.account_memberships.find(matches).sort("_id", 1):
                await _lock_recheck_source(db, "account_memberships", member)
    return True


def _assessment_notice(rider, signed, guardian, now):
    name = (rider.get("full_name") or "your rider").strip()
    corrected = (signed.get("version") or 1) > 1
    return {
        "id": f"{NOTICE_PREFIX}-{signed['id']}-{guardian}",
        "user_id": guardian,
        "barn_id": rider["barn_id"],
        "event_id": signed["id"],
        "event_type": "rider_assessment.corrected" if corrected else "rider_assessment.signed",
        "category": "training",
        "title": f"An assessment of {name} was {'corrected' if corrected else 'signed'}",
        "summary": "Review it in EquineSync.",
        "link": f"/my-assessments/{rider['id']}",
        "link_label": "Review",
        "task_id": None,
        "subject_horse_ids": [],
        "occurred_at": signed.get("signed_at") or now,
        "read_at": None,
        "created_at": now,
    }


async def _deliver_assessment_notice(db, notice):
    """Return True for this recipient's inbox row, False for a policy hold. Unconfirmed writes must retry."""
    from core import in_app_notices
    from core.minor_communication import fence_recipient_age_sources
    from core.student_contact_authority import Store

    identity = {key: notice[key] for key in ("id", "barn_id", "event_id", "event_type", "user_id")}
    identity["_id"] = notice["id"]
    if await db.notifications.find_one(identity, {"_id": 1}):
        return await in_app_notices.direct_inbox_available(db, notice, notified_guardians=set())
    scope = fence_recipient_age_sources(db, _lock_recheck_source) if isinstance(db, Store) else nullcontext()
    with scope:
        result = await in_app_notices.update_one(db, {"_id": notice["id"]}, {"$setOnInsert": notice},
                                                 upsert=True, notified_guardians=set())
    if not result.acknowledged:
        raise RuntimeError("Assessment inbox write unconfirmed")
    if in_app_notices.outcome(result) is not None:
        return False
    if not await db.notifications.find_one(identity, {"_id": 1}):
        raise RuntimeError("Assessment inbox row unconfirmed")
    return True


async def _interrupted_notice_outcome(db, notice, receipts):
    """Resolve a lost writer reply from current direct-inbox policy and the canonical receipts."""
    from core import in_app_notices

    try:
        if not await in_app_notices.direct_inbox_available(db, notice, notified_guardians=set()):
            return "skipped"
    except Exception as error:
        if isinstance(error, PyMongoError) and error.has_error_label("TransientTransactionError"):
            raise
        return "uncertain"
    return "notified" if notice["user_id"] in receipts else "failed"


def _failed_notice_audit(actor, request, rider, signed_id, uid, cases):
    if uid in cases:
        return {"action": "safeguarding.guardian_notice_failed", "barn_id": rider["barn_id"],
                "resource_type": "safeguarding_report", "resource_id": cases[uid], "metadata": {"failed": 1}}
    return {"action": "rider_assessment.guardian_notice_failed", "user": actor, "request": request,
            "barn_id": rider["barn_id"], "resource_type": "rider_assessment", "resource_id": signed_id,
            "outcome": "failed", "metadata": {"guardian_user_id": uid}}


async def _record_notice_skips(db, rider, signed, audience, cases, actor, request, *, delivered=None, candidates=None):
    from core import audit

    deferred = candidates is not None
    skipped = [(uid, reason) for uid, reason in audience["reasons"].items()
               if reason is not None and (not deferred or uid in candidates)]
    if not skipped and not deferred:
        return
    if signed.get("version", 1) > 1:
        if delivered is None:
            delivered = await _confirmed_recipients(db, rider, signed["id"])
        told = set(delivered)
        skipped = [(uid, reason) for uid, reason in skipped if uid not in told]
        if not skipped and not deferred:
            return
        signature = {"id": signed["id"], "version": signed["version"], "barn_id": rider["barn_id"],
                     "rider_id": rider["id"], "lineage_id": signed["lineage_id"], "notice_skips_recorded": {"$ne": True}}
        if audience["uncertain"]:
            # Only this fresh callback saw these candidates. Keep their identities private
            # until an authoritative check can classify them for this exact signature.
            await db[ASSESSMENTS].update_one({**signature, "notice_work": {"$ne": "skip_recheck"}}, {
                "$set": {"notice_work": "skip_recheck", "notice_skip_candidates": [uid for uid, _ in skipped],
                         "notice_latest_only": True}})
            return
        changes = {"$set": {"notice_skips_recorded": True}}
        if deferred:
            signature["notice_work"] = "skip_recheck"
            changes["$unset"] = {"notice_work": "", "notice_skip_candidates": ""}
        claimed = await db[ASSESSMENTS].update_one(signature, changes)
        if not claimed.modified_count:
            return
    for uid, reason in skipped:
        if uid in cases:
            entry = {"action": "safeguarding.guardian_notice_held", "resource_type": "safeguarding_report",
                     "resource_id": cases[uid], "metadata": {"held": 1}}
        else:
            entry = {"action": "rider_assessment.guardian_notice_skipped", "user": actor, "request": request,
                     "resource_type": "rider_assessment", "resource_id": signed["id"],
                     "metadata": {"guardian_user_id": uid, "reason": reason}}
        if deferred:
            # The verified exclusion and its completion marker must commit together.
            await db.audit_log.insert_one(audit.build_entry(**entry, barn_id=rider["barn_id"]))
        else:
            await audit.record(**entry, barn_id=rider["barn_id"], _db=db)


async def _notice_audit_parties(db, rider, audience, actor, request, *, anonymous=False):
    parties = await _release_case_parties(db, rider, audience["cases"], [*audience["reasons"], actor.get("id")])
    if anonymous or audience["uncertain"] or actor.get("id") in parties:
        return parties, None, None
    return parties, actor, request


async def _notify(db, user, signed: Dict[str, Any], *, fresh: bool, request=None, rider=None,
                  lapsed_at_signing=False, rechecking_delivery=False) -> Dict[str, List[str]]:
    from core import audit
    from core.tenancy import barn_filter
    pa = _pa()
    if rider is None:
        rider = await db.riders.find_one(barn_filter(user, {"id": signed["rider_id"]}), {"_id": 0})
    out: Dict[str, List[str]] = {"notified": [], "skipped": [], "failed": []}
    if not rider:
        return out
    minor = await pa._is_minor(db, user, rider)
    corrected = (signed.get("version") or 1) > 1
    now = _te()._now()
    audience = await guardian_audience(db, rider, assessment=True, lock_sources=corrected)
    if not minor and not audience["reasons"]:  # an adult rider with no guardian who still acts for them
        return out
    verified, cases = audience["verified"], audience["cases"]  # the hold decision uses this same read
    actor, audit_request = user, request
    if corrected:
        cases, actor, audit_request = await _notice_audit_parties(db, rider, audience, user, request)
    if audience["uncertain"]:
        out["uncertain"] = ["guardian_notice_exceptions"]
        if fresh:  # once, on the call that signed; a release retry during an outage writes none
            await audit.record(action="rider_assessment.guardian_notice_failed", user=actor, request=audit_request,
                               barn_id=rider["barn_id"],
                               resource_type="rider_assessment", resource_id=signed["id"], outcome="failed",
                               metadata={"stage": "guardian_notice_exceptions"}, _db=db)
    # This correction's fenced transaction sees its own inbox inserts, including a write whose
    # acknowledgement was lost. A successful availability check on an older row has no such delta.
    receipts = set(await _confirmed_recipients(db, rider, signed["id"])) if corrected else set()
    if fresh:
        await _record_notice_skips(db, rider, signed, audience, cases, actor, audit_request, delivered=receipts)
    interrupted = []
    for guardian, reason in audience["reasons"].items():
        if reason is not None:
            out["skipped"].append(guardian)
            continue
        notice = _assessment_notice(rider, signed, guardian, now)
        try:
            if await _deliver_assessment_notice(db, notice):
                out["notified"].append(guardian)
            else:
                out["skipped"].append(guardian)
        except Exception as error:
            if corrected and isinstance(error, PyMongoError) and error.has_error_label("TransientTransactionError"):
                raise
            logger.warning("Assessment guardian inbox write could not be confirmed")
            if corrected:
                interrupted.append(notice)
                continue
            out["failed"].append(guardian)
            await audit.record(**_failed_notice_audit(actor, audit_request, rider, signed["id"], guardian, cases), _db=db)
    if not corrected:
        return out
    attempted = {uid for uid, reason in audience["reasons"].items() if reason is None}
    missing = attempted - receipts
    if missing:
        receipts = set(await _confirmed_recipients(db, rider, signed["id"]))
        inserted = sorted(missing & receipts)
        if inserted:
            saved = await db[ASSESSMENTS].update_one(
                {"id": signed["id"], "version": signed["version"], "barn_id": rider["barn_id"],
                 "lineage_id": signed["lineage_id"], "rider_id": rider["id"]},
                {"$addToSet": {"ordinary_notice_recipients": {"$each": inserted}}})
            if not saved.matched_count:
                raise RuntimeError("Correction notice source unavailable")

    # Book an interrupted C34 attempt for recheck only while the receipt is missing
    # and a policy refusal has not settled the attempt.
    needs_recheck = False
    for notice in interrupted:
        uid = notice["user_id"]
        outcome = await _interrupted_notice_outcome(db, notice, receipts)
        out.setdefault(outcome, []).append(uid)
        if outcome == "failed":
            await audit.record(**_failed_notice_audit(actor, audit_request, rider, signed["id"], uid, cases), _db=db)
        if outcome in ("failed", "uncertain") and uid not in receipts:
            needs_recheck = lapsed_at_signing
    if not minor:  # only a minor's notice waits for a verified guardian: an adult rider needs none
        return out
    link_lapsed = not verified and not out["notified"] and not out["failed"]
    recover_unreached = (lapsed_at_signing and rechecking_delivery and verified and not out["notified"]
                         and not receipts.issuperset(audience["reasons"]))
    if needs_recheck or link_lapsed or recover_unreached:
        waiting = recover_unreached and not needs_recheck and not audience["uncertain"]
        held = await _hold(db, signed, rider, waiting=waiting)
        out["held"] = [signed["id"]] if held else []
        if fresh and held and link_lapsed:
            await audit.record(action="rider_assessment.guardian_notice_held", user=actor, request=audit_request,
                               barn_id=rider["barn_id"],
                               resource_type="rider_assessment", resource_id=signed["id"], outcome="success",
                               metadata={"rider_id": rider["id"], "lineage_id": signed.get("lineage_id")}, _db=db)
    return out


HELD_NOTICES = "rider_assessment_held_notices"


def _covered_notice(held, signed):
    """The single lineage row guards against parking or sending an already handled version."""
    if not held:
        return False
    if (held.get("version") or 1) >= signed["version"]:
        return True
    if not held.get("released_at"):
        return False
    completed = held.get("completed_notice")
    if completed:
        return (signed["version"] < completed["version"] or
                (signed["version"] == completed["version"] and signed["id"] == completed["assessment_id"]))
    # Older superseded closures may name a successor in their receipt checkpoint.
    # Preserve that exact replay guard without constructing a completion identity from receipts.
    checkpoint = held.get("release_receipt_checkpoint") or {}
    return (held.get("outcome") == "superseded" and checkpoint.get("assessment_id") == signed["id"]
            and checkpoint.get("version") == signed["version"])


async def _hold(db, signed: Dict[str, Any], rider: Dict[str, Any], *, waiting=False) -> bool:
    """Settle the old open version, advance the hold, and settle any saved receipt for the new version."""
    from pymongo import ReturnDocument

    lineage, version = signed.get("lineage_id") or signed["id"], signed.get("version") or 1
    key = {"_id": lineage, "barn_id": rider["barn_id"], "rider_id": rider["id"]}
    previous = await db[HELD_NOTICES].find_one(key)
    if _covered_notice(previous, signed):
        return False
    if previous and not previous.get("released_at"):
        await _account_parked_sources(db, previous, rider)
    # All correction writers hold the rider fence in this same transaction.
    fields = {"assessment_id": signed["id"], "version": version, "student_profile_id": rider.get("student_profile_id"),
              "held_at": _te()._now(), "released_at": None, "legacy_receipt_source": None}
    unset = {"outcome": "", "completed_notice": ""}
    if waiting:
        fields.update(state=WAITING_NO_GUARDIAN, waiting_since=fields["held_at"])
    else:
        unset.update(state="", waiting_since="")
    held = await db[HELD_NOTICES].find_one_and_update(key, {
        "$set": fields, "$setOnInsert": {"id": lineage}, "$unset": unset},
        upsert=True, return_document=ReturnDocument.AFTER)
    await _account_parked_sources(db, held, rider)
    return True


WAITING_NO_GUARDIAN = "waiting_no_guardian"
RECHECK_WAITING = "recheck_waiting"


def _release_audits(actor, request, rider, signed_id, outcome, guardians, cases, *, anonymous):
    """Case parties cannot learn who was told through assessment audits or personal exports."""
    case_counts = {}
    for uid in guardians:
        if uid in cases:
            case_counts[cases[uid]] = case_counts.get(cases[uid], 0) + 1
    for case, count in sorted(case_counts.items()):
        yield {"action": "safeguarding.guardian_notice_released", "user": None, "barn_id": rider["barn_id"],
               "resource_type": "safeguarding_report", "resource_id": case,
               "metadata": {"outcome": outcome, "guardians": count}}
    if anonymous:
        actor, request, others = None, None, len(guardians)
    else:
        if actor.get("id") in cases:
            actor, request = None, None
        others = [uid for uid in guardians if uid not in cases]
        if case_counts and not others:
            return
    yield {"action": "rider_assessment.guardian_notice_released", "user": actor, "request": request,
           "barn_id": rider["barn_id"], "resource_type": "rider_assessment", "resource_id": signed_id,
           "metadata": {"rider_id": rider["id"], "outcome": outcome, "guardians": others}}


async def _account_release_receipts(store, held, rider, signed_id, version, outcome, cases, actor, request,
                                    anonymous, recipients, *, source, unproven=False):
    """Account the supplied canonical receipts once per version, in the same transaction as their source."""
    from core import audit, safeguarding

    checkpoint = held.get("release_receipt_checkpoint") or {}
    if version < checkpoint.get("version", 0):
        return
    counted = set(checkpoint["guardians"]) if signed_id == checkpoint.get("assessment_id") else set()
    signing_receipts = (source or {}).get("ordinary_notice_recipients") or ()
    uncounted = sorted(set(recipients).difference(counted, signing_receipts))
    if not uncounted:
        return
    if unproven:
        # A legacy inbox key proves a delivery, but not the household it belonged to.
        # Keep only a private version count; no ordinary or guessed case audit is appropriate.
        key = {"barn_id": rider["barn_id"], "rider_id": rider["id"], "lineage_id": held["_id"],
               "assessment_id": signed_id, "version": version}
        await store.rider_assessment_unattributed_receipt_counts.update_one(
            {"_id": key}, {"$inc": {"guardians": len(uncounted)}}, upsert=True)
    else:
        if cases is None:
            _, cases = await safeguarding.notice_cases(store, rider.get("student_profile_id"))
        parties = await _release_case_parties(store, rider, cases, [*uncounted, actor.get("id")])
        for entry in _release_audits(actor, request, rider, signed_id, outcome, uncounted, parties, anonymous=anonymous):
            await store.audit_log.insert_one(audit.build_entry(**entry))
    student = rider.get("student_profile_id")
    if counted and checkpoint.get("student_profile_id") != student:
        student = None  # The deduplication list still includes receipts with unproven origin.
    checkpoint = {"assessment_id": signed_id, "version": version, "student_profile_id": student,
                  "guardians": sorted(counted.union(uncounted))}
    await store[HELD_NOTICES].update_one({"_id": held["_id"]}, {"$set": {"release_receipt_checkpoint": checkpoint}})
    held["release_receipt_checkpoint"] = checkpoint


async def _account_parked_sources(store, held, rider, cases=None, anonymous=False):
    """Only the saved predecessor and the actual open version establish historical parked scope.
    Existing receipts establish whom the version reached, but do not identify the writer."""
    from core.safeguarding import advance_admission_fence

    original = held.get("legacy_receipt_source")
    sources = [held]
    if original and original["barn_id"] == rider["barn_id"] and original["rider_id"] == rider["id"]:
        sources.insert(0, original)
    for source in sources:
        signed_id, version = source["assessment_id"], source.get("version") or 1
        recipients = await _confirmed_recipients(store, rider, signed_id)
        if not recipients:
            continue
        signed = await _notice_version(store, rider, held["_id"], signed_id, version)
        origin = await _notice_student(store, rider, signed, source)
        origin_cases = cases if origin and origin == rider.get("student_profile_id") else None
        if origin and origin != rider.get("student_profile_id"):
            await advance_admission_fence(store.db, rider["barn_id"], origin, session=store.session)
        await _account_release_receipts(store, held, {**rider, "student_profile_id": origin}, signed_id, version,
                                        "sent", origin_cases, {}, None, anonymous, recipients, source=signed,
                                        unproven=not origin)
    if original:
        await store[HELD_NOTICES].update_one({"_id": held["_id"]}, {"$set": {"legacy_receipt_source": None}})
    return recipients


async def _notice_rows(collection, query, projection):
    """Visit a fixed rider's work in key order. Bound each fetch and stop at the observed upper key."""
    last = await collection.find_one(query, {"_id": 1}, sort=[("_id", -1)])
    if not last:
        return
    bounds = {"$lte": last["_id"]}
    while True:
        page = await collection.find({**query, "_id": bounds}, projection).sort("_id", 1).to_list(100)
        if not page:
            return
        for row in page:
            yield row
        if page[-1]["_id"] == last["_id"]:
            return
        bounds = {**bounds, "$gt": page[-1]["_id"]}


async def release_held_notices(db, user, rider: Dict[str, Any], request=None, *, include_waiting: bool = False,
                               staff_read=False) -> int:
    """Send each held correction notice of this rider once a guardian link is verified again (C34). Called when a
    link is created or a restriction lifted, or a student profile's status changes
    (``include_waiting``), and lazily on the rider's next assessment write or staff read. Idempotent: the notice
    is keyed on its version and guardian. Never raises; returns how many records were released.

    A row that finds a standing link but no guardian who may be told is parked (state waiting_no_guardian, lead
    2 Nov): only an eligibility change retries its delivery. Staff reads may still account prior receipts after a
    household move. Staff reads and eligibility changes also finish pending callbacks bound to this student."""
    released = 0
    try:
        scope = {"rider_id": rider["id"], "barn_id": rider["barn_id"]}
        sid = rider.get("student_profile_id")
        query = {**scope, "released_at": None}
        if not include_waiting:
            query["$or"] = [{"state": {"$ne": WAITING_NO_GUARDIAN}}, {"student_profile_id": {"$nin": [None, sid]}}]
        actor = {**(user or {}), "barn_id": rider["barn_id"]}
        projection = {"assessment_id": 1, "version": 1, "student_profile_id": 1}
        async for row in _notice_rows(db[HELD_NOTICES], query, projection):
            if not row.get("assessment_id"):
                continue
            work = {**scope, "released_at": None, "_id": row["_id"], "assessment_id": row["assessment_id"],
                    "version": row.get("version"), "student_profile_id": row.get("student_profile_id")}
            released += await _ordinary_release(db, work, rider, actor, request, include_waiting=include_waiting) or 0
        if sid and (staff_read or include_waiting):
            pending = {**scope, "notice_student_profile_id": sid, "notice_work": {"$exists": True}}
            identity = {"id": 1, "lineage_id": 1, "version": 1, "rider_id": 1}
            async for row in _notice_rows(db[ASSESSMENTS], pending, identity):
                try:
                    await _notice_transaction(db, _correction_notice, actor, row, fresh=False, request=None, recovery=True)
                except Exception:
                    logger.warning("Pending assessment callback could not be confirmed")
    except Exception:
        logger.warning("Held assessment notices could not be read")
    return released


async def _notice_transaction(db, operation, *args, **kwargs):
    from core.student_contact_authority import Store

    async def apply(session):
        return await operation(Store(db, session), *args, **kwargs)

    async with await db.client.start_session() as session:
        return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                              write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


async def _ordinary_release(db, query, rider, actor, request, *, include_waiting):
    try:
        same_student = query["student_profile_id"] in (None, rider.get("student_profile_id"))
        if include_waiting and same_student:
            # Keep this eligibility trigger discoverable even if the following transaction aborts.
            # Preserve the original waiting_since until the authoritative check settles the work.
            holds = db[HELD_NOTICES].with_options(write_concern=WriteConcern("majority"))
            await holds.update_one({**query, "state": WAITING_NO_GUARDIAN}, {"$set": {"state": RECHECK_WAITING}})
        ready = {**query, "state": {"$ne": WAITING_NO_GUARDIAN}} if same_student else query
        return await _notice_transaction(db, _release_lineage, ready, rider.get("student_profile_id"), actor, request,
                                         ordinary=True)
    except Exception:
        logger.warning("Held assessment notice release could not be confirmed")
        return None


async def _notice_version(store, rider, lineage, signed_id, version):
    return await store[ASSESSMENTS].find_one(
        {"id": signed_id, "version": version, "lineage_id": lineage, "rider_id": rider["id"], "barn_id": rider["barn_id"]},
        {"_id": 0, "id": 1, "version": 1, "notice_student_profile_id": 1, "notice_skips_recorded": 1,
         "guardian_link_lapsed": 1, "ordinary_notice_recipients": 1, "notice_work": 1, "notice_skip_candidates": 1,
         "notice_latest_only": 1, "notice_callback_claimed": 1, "assessor_user_id": 1, "notice_signer_role": 1,
         "signed_at": 1})


async def _latest_notice_version(store, rider, lineage):
    return await store[ASSESSMENTS].find_one(
        {"barn_id": rider["barn_id"], "rider_id": rider["id"], "lineage_id": lineage}, sort=[("version", -1)])


async def _close_hold(store, held, outcome, *, completed=None):
    fields = {"released_at": _te()._now(), "outcome": outcome}
    unset = {"state": "", "waiting_since": ""}
    if completed is None:
        unset["completed_notice"] = ""
    else:
        fields["completed_notice"] = {"assessment_id": completed["id"], "version": completed["version"]}
    await store[HELD_NOTICES].update_one({"_id": held["_id"]}, {"$set": fields, "$unset": unset})


async def _notice_student(store, rider, signed, held, *, for_delivery=False):
    """A signature records its origin. An unmarked version's exact hold can establish only its delivery target."""
    if not signed:
        return None
    if "notice_student_profile_id" in signed:
        return signed["notice_student_profile_id"]
    student = rider.get("student_profile_id")
    if not for_delivery or not held or held.get("released_at") is not None:
        return None
    if not student or held.get("student_profile_id") != student:
        return None
    version = signed.get("version")
    if (signed.get("id") and held.get("assessment_id") == signed["id"]
            and isinstance(version, int) and version > 1 and held.get("version") == version
            and signed.get("lineage_id") and held.get("_id") == signed["lineage_id"]
            and signed.get("rider_id") and held.get("rider_id") == signed["rider_id"] == rider.get("id")
            and signed.get("barn_id") and held.get("barn_id") == signed["barn_id"] == rider.get("barn_id")):
        return student
    return None


async def _settle_deferred_skips(store, rider, signed, candidates):
    """Account today's provable exclusions for the recipients observed by this one callback."""
    from core.rider_access import is_live_record
    from core.safeguarding import advance_admission_fence

    sid, barn = rider["student_profile_id"], rider["barn_id"]
    profiles = await store.student_profiles.find({"id": sid}).to_list(2)
    if len(profiles) != 1 or profiles[0].get("barn_id") != barn or not is_live_record(rider):
        return
    await advance_admission_fence(store.db, barn, sid, session=store.session)
    await _lock_recheck_source(store, "student_profiles", profiles[0])
    await _lock_recheck_source(store, "riders", rider)
    audience = await guardian_audience(store, rider, assessment=True, lock_sources=True)
    if audience["uncertain"]:
        return
    parties = await _release_case_parties(store, rider, audience["cases"], candidates)
    await _record_notice_skips(store, rider, signed, audience, parties, None, None, candidates=set(candidates))


async def _correction_notice(store, user, signed, *, fresh, request, recovery=False):
    """Park, release or send from one snapshot, contending with other deliveries even before a held row exists."""
    from core.rider_access import is_live_record
    from core.safeguarding import advance_admission_fence
    from core.tenancy import barn_filter

    result = {"notified": [], "skipped": [], "failed": []}
    riders = await store.riders.find(barn_filter(user, {"id": signed["rider_id"]})).to_list(2)
    if len(riders) != 1:
        return result
    rider = riders[0]
    barn, sid = rider["barn_id"], rider.get("student_profile_id")
    query = {"_id": signed.get("lineage_id") or signed["id"], "barn_id": barn, "rider_id": rider["id"]}
    held = await store[HELD_NOTICES].find_one(query)
    same_version = held and held["assessment_id"] == signed["id"]
    source = await _notice_version(store, rider, query["_id"], signed["id"], signed["version"])
    if source is None:
        return result
    origin = await _notice_student(store, rider, source, held)
    phase = source.get("notice_work")
    key = {"barn_id": barn, "rider_id": rider["id"], "lineage_id": query["_id"],
           "id": signed["id"], "version": signed["version"]}
    if recovery and (phase not in ("first_callback", "skip_recheck") or origin != sid or not sid):
        return result
    if phase == "skip_recheck" and origin == sid and sid:
        await _settle_deferred_skips(store, rider, signed, source["notice_skip_candidates"])
        if recovery:
            return result
        latest = await _latest_notice_version(store, rider, query["_id"])
        if not latest or latest["version"] > signed["version"]:
            return result
        fresh = False  # A public replay can still check delivery; the original skip candidates are already saved.
    signing_effects = fresh and not source.get("notice_callback_claimed")
    if phase == "first_callback" and origin == sid and sid:
        # Keep the claim in the notice transaction, including when nobody was skipped.
        # A later caller can recheck delivery without charging new exclusions to the signer.
        await store[ASSESSMENTS].update_one({**key, "notice_work": phase},
                                            {"$set": {"notice_callback_claimed": True},
                                             "$unset": {"notice_work": "", "notice_signer_role": ""}})
        signing_effects = True
        if not fresh:
            user = {"id": source["assessor_user_id"], "role": source.get("notice_signer_role"), "barn_id": barn}
            signed = {**signed, "signed_at": source["signed_at"]}
            request = None
    fresh_for_student = signing_effects and sid and origin == sid and not source.get("notice_skips_recorded")
    # An exact open hold goes through the release path, including its legacy receipt reconciliation.
    if not same_version or held.get("released_at"):
        if not sid or origin != sid:
            return result
        # Finished or newer held work cannot authorize another send. The signing callback
        # may still owe its own one-time skip accounting for this student.
        finished = _covered_notice(held, signed)
        if not finished:
            latest = await _latest_notice_version(store, rider, query["_id"])
            if latest and latest["version"] > signed["version"]:
                # Rechecking this signature can account its own exclusions after replacement.
                # It can no longer start a new ordinary delivery for the old version.
                finished = source.get("notice_latest_only") or await _notice_student(store, rider, latest, held) != sid
        if finished and not fresh_for_student:
            return result
        # _release_lineage takes these fences for a parked version. Take them here
        # before either sending normally or creating its first park in this snapshot.
        await advance_admission_fence(store.db, barn, sid, session=store.session)
        if finished:
            profiles = await store.student_profiles.find({"id": sid}).to_list(2)
            if (len(profiles) != 1 or profiles[0].get("barn_id") != barn
                    or not is_live_record(profiles[0]) or not is_live_record(rider)):
                return result
            profile = profiles[0]
        else:
            profile = await store.student_profiles.find_one({"id": sid, "barn_id": barn})
        if profile:
            await _lock_recheck_source(store, "student_profiles", profile)
        await _lock_recheck_source(store, "riders", rider)
        if finished:
            audience = await guardian_audience(store, rider, assessment=True, lock_sources=True)
            parties, actor, audit_request = await _notice_audit_parties(store, rider, audience, user, request)
            await _record_notice_skips(store, rider, signed, audience, parties, actor, audit_request)
            return result
        if held and not held.get("released_at") and held.get("student_profile_id") != sid:
            # This newer signature supersedes the previous student's work. Settle its own
            # evidence before making room for a hold, if this correction actually needs one.
            await _account_parked_sources(store, held, rider)
            await _close_hold(store, held, "superseded")
        # No open hold for this version: the ordinary writer uses today's authorized audience on
        # both first delivery and replay. A signing-time lapse alone cannot establish a release.
        return await _notify(store, user, signed, rider=rider, fresh=signing_effects, request=request,
                             rechecking_delivery=not fresh,
                             lapsed_at_signing=source.get("guardian_link_lapsed") is True)

    released = await _release_lineage(store, {**query, "assessment_id": signed["id"], "released_at": None},
                                      sid, {**user, "barn_id": barn}, request, ordinary=True,
                                      fresh_signature=signed if fresh_for_student else None)
    if released is None:
        result["failed"] = ["*"]
    elif released:
        result["released"] = [query["_id"]]
    return result


async def release_held_notices_for_rider(db, user, rider_id: str, request=None) -> int:
    """After an assessment write: the rider's held notices, if a link is verified now. Never raises."""
    try:
        rider = await db.riders.find_one({"id": rider_id, "barn_id": user.get("barn_id")}, {"_id": 0})
    except Exception:
        logger.warning("Rider could not be read for held assessment notices")
        return 0
    return await release_held_notices(db, user, rider, request=request) if rider else 0


async def release_held_notices_for_guardian(db, actor, guardian_user_id: str, request=None) -> int:
    """The account-reinstatement hook (Reliability's reactivate_user, lead 2 Nov): when a guardian's account is
    active again, look again at held and parked notices for every student they have an active link to. Checks the
    account itself rather than trusting the caller; idempotent (a notice is keyed on its version and guardian, so a
    retried reactivation sends nothing new); never raises; returns how many records were released."""
    try:
        account = await db.users.find_one({"id": guardian_user_id}, {"_id": 0, "account_status": 1, "disabled": 1})
        if (not account or account.get("disabled")
                or str(account.get("account_status") or "active").lower() != "active"):
            return 0
        links = await db.guardian_links.find({"guardian_user_id": guardian_user_id, "status": "active"},
                                             {"_id": 0, "barn_id": 1, "student_profile_id": 1}).to_list(200)
        students = set()
        for link in links:
            sid, barn = link.get("student_profile_id"), link.get("barn_id")
            if sid and not barn:
                # A legacy link with no barn may still stand (minor_safety._legacy_link_barn_proven); the student's
                # own barn is where its riders and held notices are, and guardian_link_stands decides the rest.
                barn = ((await db.student_profiles.find_one({"id": sid}, {"_id": 0, "barn_id": 1})) or {}).get("barn_id")
            if sid and barn:
                students.add((barn, sid))  # stored values as they are, so the student release matches them
        total = 0
        for barn, sid in students:
            total += await release_held_notices_for_student(db, actor, barn, sid, request=request)
        return total
    except Exception:
        logger.warning("Guardian assessment notice recheck could not be confirmed")
        return 0


async def release_held_notices_for_student(db, user, barn_id: str, student_profile_id: str, request=None) -> int:
    """The guardian-link routes' hook: release for every rider of this student profile. Never raises."""
    try:
        riders = await db.riders.find({"barn_id": barn_id, "student_profile_id": student_profile_id}, {"_id": 0}).to_list(20)
    except Exception:
        logger.warning("Student riders could not be read for held assessment notices")
        return 0
    total = 0
    for rider in riders:
        total += await release_held_notices(db, user, rider, request=request, include_waiting=True)
    return total


async def decision_recheck_page(store, barn_id, student_id, after, size):
    """Page open lineages of riders currently tied to this student, including older holds without a student id."""
    query = {"barn_id": barn_id, "released_at": None}
    if after is not None:
        query["_id"] = {"$gt": after}
    pipeline = [
        {"$match": query}, {"$sort": {"_id": 1}},
        {"$lookup": {"from": "riders", "localField": "rider_id", "foreignField": "id",
                     "pipeline": [{"$match": {"barn_id": barn_id, "student_profile_id": student_id}},
                                  {"$limit": 1}, {"$project": {"_id": 1}}], "as": "current_rider"}},
        {"$match": {"current_rider.0": {"$exists": True}}}, {"$limit": size + 1}, {"$project": {"_id": 1}},
    ]
    return await store[HELD_NOTICES].aggregate(pipeline).to_list(size + 1)


async def _lock_recheck_source(store, collection, row):
    """Acquire a real write lock without publishing a case-related revision on someone’s ordinary record."""
    from core.student_contact_authority import SERIAL, fence

    # A Store belongs to exactly one transaction attempt. The age resolver can
    # select the same account or profile already fenced by the family reader.
    locked = vars(store).setdefault("_assessment_source_locks", set())
    key = (collection, row["_id"])
    if key in locked:
        return
    await fence(store, collection, row)
    restore = {"$set": {SERIAL: row[SERIAL]}} if SERIAL in row else {"$unset": {SERIAL: ""}}
    await store[collection].update_one({"_id": row["_id"]}, restore)
    locked.add(key)


async def _confirmed_recipients(store, rider, signed_id):
    """Read only canonical inbox receipts for this version. The two bounds delimit its _id prefix."""
    base = f"{NOTICE_PREFIX}-{signed_id}"
    receipts = store.notifications.find({
        "_id": {"$gte": base + "-", "$lt": base + "."}, "barn_id": rider["barn_id"],
        "link": f"/my-assessments/{rider['id']}",
        "event_id": signed_id, "event_type": "rider_assessment.corrected",
    }, {"user_id": 1, "id": 1})
    return [row["user_id"] async for row in receipts.sort("_id", 1)
            if row.get("user_id") and row["_id"] == row.get("id") == f"{base}-{row['user_id']}"]


async def _release_case_parties(store, rider, subjects, people):
    """A guardian who filed a report in this case is a party too. Use the original case for its private count."""
    if not subjects:
        return subjects
    parties = dict(subjects)
    matching_case = {"barn_id": rider["barn_id"], "student_profile_id": rider["student_profile_id"],
                     "about_user_id": {"$in": list(subjects)}}
    for uid in sorted(uid for uid in set(people) if uid and uid not in subjects):
        report = await store.safeguarding_reports.find_one(
            {**matching_case, "reported_by_user_id": uid},
            {"about_user_id": 1}, sort=[("created_at", 1), ("id", 1)])
        if report:
            parties[uid] = subjects[report["about_user_id"]]
    return parties


async def _release_recipients(store, rider, audience, signed):
    """Only current authority permits a write. Each confirmed write survives a partial failure."""
    notified = False
    interrupted = []
    now = _te()._now()
    for uid, reason in sorted(audience["reasons"].items()):
        if reason is not None:
            continue
        notice = _assessment_notice(rider, signed, uid, now)
        try:
            if await _deliver_assessment_notice(store, notice):
                notified = True
        except Exception as error:
            if isinstance(error, PyMongoError) and error.has_error_label("TransientTransactionError"):
                raise  # Let the driver retry the entire authorization and delivery transaction.
            interrupted.append(notice)
            logger.warning("Assessment guardian inbox write could not be confirmed")

    receipts = set(await _confirmed_recipients(store, rider, signed["id"]))
    retry = []
    for notice in interrupted:
        outcome = await _interrupted_notice_outcome(store, notice, receipts)
        if outcome == "notified":
            notified = True
        elif outcome in ("failed", "uncertain"):
            retry.append(notice["user_id"])
    return notified, retry, receipts


async def _release_lineage(store, query, sid, actor, request, *, ordinary=False, fresh_signature=None):
    """Return one for a committed release, zero for a definite no-op, None for an incomplete attempt."""
    held = await store[HELD_NOTICES].find_one(query)
    if not held:
        return 0
    if held.get("student_profile_id") not in (None, sid):
        if ordinary:
            # A move changes the family that may receive new notices. It cannot change
            # which version and household a previously committed parked receipt belonged to.
            riders = await store.riders.find({"id": held["rider_id"], "barn_id": actor["barn_id"]}).to_list(2)
            if len(riders) == 1 and riders[0].get("student_profile_id") == sid:
                await _lock_recheck_source(store, "riders", riders[0])
                await _account_parked_sources(store, held, riders[0])
        return 0
    result = await _recheck_held(store, held, sid, actor, request, ordinary=ordinary, fresh_signature=fresh_signature)
    if result == 0 and held.get("state") == RECHECK_WAITING:
        # This includes losing the last verified link. An incomplete check keeps its retry intent.
        await store[HELD_NOTICES].update_one({"_id": held["_id"], "released_at": None, "state": RECHECK_WAITING},
                                             {"$set": {"state": WAITING_NO_GUARDIAN}})
    return result


async def _recheck_held(store, held, sid, actor, request, *, ordinary, fresh_signature):
    from core import audit, safeguarding
    from core.rider_access import is_live_record

    barn = actor["barn_id"]
    riders = await store.riders.find({"id": held["rider_id"], "barn_id": barn}).to_list(2)
    if len(riders) > 1:
        return None
    if not riders or riders[0].get("student_profile_id") != sid or not is_live_record(riders[0]):
        return 0
    rider = riders[0]
    if sid:
        profiles = await store.student_profiles.find({"id": sid}).to_list(2)
        if len(profiles) > 1:
            return None
        if not profiles or profiles[0].get("barn_id") != barn or not is_live_record(profiles[0]):
            return 0
        await safeguarding.advance_admission_fence(store.db, barn, sid, session=store.session)
        await _lock_recheck_source(store, "student_profiles", profiles[0])
    await _lock_recheck_source(store, "riders", rider)
    await _lock_recheck_source(store, HELD_NOTICES, held)

    signed_id, version, outcome = held["assessment_id"], held.get("version") or 1, "rider_adult"
    # Ordinary C48 releases historically fall back to an anonymous count if their case lookup fails.
    # Delivery still requires a successful independent authority read in this very transaction.
    anonymous = False
    try:
        withheld, cases = await safeguarding.notice_cases(store, sid)
    except Exception as error:
        if not ordinary or (isinstance(error, PyMongoError) and error.has_error_label("TransientTransactionError")):
            raise
        anonymous = True
        try:
            withheld, cases = await safeguarding.notice_cases(store, sid)
        except Exception as again:
            if not fresh_signature or (isinstance(again, PyMongoError) and again.has_error_label("TransientTransactionError")):
                raise
            if not await _pa()._is_minor(store, actor, rider):
                raise
            # The release is incomplete. Preserve only the recipients this fresh
            # callback actually withheld, under the exact parked signature.
            links = await _guardian_links(store, rider, limit=None)
            audience = await _audience_from_snapshot(store, rider, links, set(), {}, True,
                                                     assessment=True, lock_sources=True)
            await _record_notice_skips(store, rider, fresh_signature, audience, {}, None, None)
            return None

    parked_receipts = await _account_parked_sources(store, held, rider, cases, anonymous)

    links = await _guardian_links(store, rider, limit=None)
    minor = await _pa()._is_minor(store, actor, rider)
    if not minor and any(reason == WHO_PAYS_UNREAD for _, reason in links):
        return None  # whether this adult rider's guardian is still told isn't known: the check stays owed
    # An adult rider's waiting notice still goes to a guardian who acts for them. With none, it is closed below.
    if minor or any(reason is None for _, reason in links):
        audience = await _audience_from_snapshot(store, rider, links, withheld, cases, False, assessment=True, lock_sources=True)
        if fresh_signature:
            parties, signer, audit_request = await _notice_audit_parties(store, rider, audience, actor, request,
                                                                         anonymous=anonymous)
            await _record_notice_skips(store, rider, fresh_signature, audience, parties, signer, audit_request,
                                       delivered=parked_receipts)
        latest = await _latest_notice_version(store, rider, held["_id"])
        if latest:
            # Only the held version itself can use an explicit legacy target.
            target = await _notice_student(store, rider, latest, held, for_delivery=True)
            if not target or target != sid:
                if latest["id"] == held["assessment_id"]:
                    await store[HELD_NOTICES].update_one({"_id": held["_id"]}, {
                        "$set": {"state": WAITING_NO_GUARDIAN}, "$min": {"waiting_since": _te()._now()}})
                    return 0
                await _close_hold(store, held, "superseded")
                return 0
            signed_id, version = latest["id"], latest.get("version") or 1
            outcome = "sent" if signed_id == held["assessment_id"] else "superseded"
        if not audience["verified"]:
            return 0
        if not latest:
            return None
        for link, _ in links:
            uid = link.get("guardian_user_id")
            if uid and audience["reasons"][str(uid)] is None:
                await _lock_recheck_source(store, "guardian_links", link)
        # Only a new receipt in this transaction proves that this release wrote it.
        # An ordinary signature can have written the same key for the superseding version.
        before = parked_receipts
        if signed_id != held["assessment_id"]:
            before = await _confirmed_recipients(store, rider, signed_id)
        notified, retry, recipients = await _release_recipients(store, rider, audience, latest)
        await _account_release_receipts(store, held, rider, signed_id, version, outcome, cases, actor, request,
                                        anonymous, recipients.difference(before), source=latest)
        if retry:
            if held.get("state") in (WAITING_NO_GUARDIAN, RECHECK_WAITING):
                await store[HELD_NOTICES].update_one({"_id": held["_id"]}, {"$unset": {"state": "", "waiting_since": ""}})
            failed = [uid for uid in retry if uid not in recipients]
            if ordinary and failed:
                parties = await _release_case_parties(store, rider, cases, [*failed, actor.get("id")])
                if actor.get("id") in parties:
                    actor, request = None, None
                for uid in failed:
                    entry = _failed_notice_audit(actor, request, rider, signed_id, uid, parties)
                    await store.audit_log.insert_one(audit.build_entry(**entry))
            return None
        if not notified:
            await store[HELD_NOTICES].update_one({"_id": held["_id"]}, {
                "$set": {"state": WAITING_NO_GUARDIAN}, "$min": {"waiting_since": _te()._now()}})
            return 0

        if not recipients:
            return None
        # Current delivery was confirmed. The release may have found every receipt already in place.
        await _close_hold(store, held, outcome, completed=latest)
    else:
        # Release writes (including partial superseding deliveries) commit their checkpoint and audit
        # together. A later signing receipt on its own supplies no further release provenance.
        source = await _notice_version(store, rider, held["_id"], signed_id, version)
        if not sid or await _notice_student(store, rider, source, held) != sid:
            actor, request = {}, None
        parties = await _release_case_parties(store, rider, cases, [actor.get("id")])
        for entry in _release_audits(actor, request, rider, signed_id, outcome, [], parties, anonymous=anonymous):
            await store.audit_log.insert_one(audit.build_entry(**entry))

        await _close_hold(store, held, outcome)
    return 1


async def recheck_decision_lineage(store, work):
    actor = {"id": work["actor_id"], "role": work["actor_role"], "barn_id": work["barn_id"]}
    query = {"_id": work["held_id"], "barn_id": work["barn_id"], "released_at": None}
    result = await _release_lineage(store, query, work["student_id"], actor, None)
    return result is not None
