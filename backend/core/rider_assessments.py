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
* **The record.** Discipline, level, the day, the horse, the lesson (if any), and every
  criterion of that level rated not_shown, developing or secure, with an optional note.
  It keeps the rubric version, the barn's settings version, the height in force and the
  criteria wording that day. Signed when recorded; never edited.
* **Corrections.** A correction is a new version of the record, with a reason; the earlier
  version is kept. Two corrections of the same version cannot both land: (lineage_id,
  version) is unique, and a lineage's current record is its highest version.
* **Achieved** is derived, never stored: every criterion secure in current records on two
  different days, by the same or different assessors, on any horses. Eventing level N also
  needs Dressage, Jumping and Cross-country each achieved at N or above.

What families see, and the guardian's notice when a minor's assessment is signed, are slice 3.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import rider_rubric as rr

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


async def _basis(db, user, rider: Dict[str, Any]) -> str:
    """Why this person may assess this rider, or 403. The minor rule is applied by the caller."""
    from core.permissions import can, is_platform_admin
    me = user.get("id")
    if is_platform_admin(user):
        raise HTTPException(403, "Platform admins do not assess riders.")
    if me and me in {rider.get("account_user_id"), rider.get("user_id")}:
        raise HTTPException(403, "A rider is not assessed by their own login.")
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


async def has_verified_guardian(db, rider: Dict[str, Any]) -> bool:
    """Whether the rider's student profile has a current verified guardian link (the lesson workspace's rule)."""
    from datetime import datetime, timezone
    from core.minor_safety import (AUTHORITY_SCOPE_LESSON_PARTICIPATION, GUARDIAN_LINK_ACTIVE, WORKFLOW_LESSON_READY,
                                   _link_failure_reason, minor_status_for_student)
    sid, barn = rider.get("student_profile_id"), rider.get("barn_id")
    if not sid or not barn:
        return False
    student = await db.student_profiles.find_one({"id": sid, "barn_id": barn}, {"_id": 0})
    if (not student or student.get("deleted_at") or student.get("status") in {"deleted", "inactive", "archived"}
            or minor_status_for_student(student) == "adult"):
        return False
    now = datetime.now(timezone.utc)
    links = await db.guardian_links.find({"student_profile_id": sid, "status": GUARDIAN_LINK_ACTIVE,
                                          "$or": [{"barn_id": barn}, {"barn_id": None}, {"barn_id": {"$exists": False}}]},
                                         {"_id": 0}).to_list(100)
    return any(link.get("consent_status") == "granted"
               and not _link_failure_reason(link, student=student, barn_id=barn, workflow=WORKFLOW_LESSON_READY,
                                            required_scope=AUTHORITY_SCOPE_LESSON_PARTICIPATION, as_of=now)
               for link in links)


async def require_assessor(db, user, rider: Dict[str, Any]) -> str:
    basis = await _basis(db, user, rider)
    if await _pa()._is_minor(db, user, rider):
        if basis == NAMED_ASSESSOR:
            raise HTTPException(403, "A minor is assessed only by barn management or a trainer who teaches them.")
        if not await has_verified_guardian(db, rider):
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


async def _evidence(db, user, rider: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """The day, horse and lesson, checked against the barn's own records."""
    from core.tenancy import barn_filter
    te, pa = _te(), _pa()
    day = te._date(body.get("date"), "date")
    if not day:
        raise HTTPException(422, "date is required.")
    if day > await pa._barn_today(db, rider["barn_id"]):
        raise HTTPException(422, "An assessment records a day that has happened.")
    horse_id = te._id(body.get("horse_id"), "horse_id")
    horse = await db.horses.find_one(barn_filter(user, {"id": horse_id}), {"_id": 0, "id": 1, "deleted_at": 1})
    if not horse or horse.get("deleted_at"):
        raise HTTPException(422, "horse_id is a horse in this barn.")
    lesson_id = body.get("lesson_id")
    if lesson_id is not None:
        lesson_id = te._id(lesson_id, "lesson_id")
        lesson = await db.lessons.find_one(barn_filter(user, {
            "id": lesson_id, "deleted_at": {"$exists": False}, "cancelled": {"$ne": True}, "status": {"$ne": "cancelled"},
            "$or": [{"rider_id": rider["id"]}, {"substitute_rider_id": rider["id"]}]}), {"_id": 0})
        if not lesson or (lesson.get("substitute_rider_id") or lesson.get("rider_id")) != rider["id"]:
            raise HTTPException(422, "lesson_id is a standing lesson this rider rode.")
        if await pa._barn_day(db, rider["barn_id"], lesson.get("start_time")) != day:
            raise HTTPException(422, "date is the day of that lesson.")
    return {"date": day, "horse_id": horse_id, "lesson_id": lesson_id}


def view(row: Dict[str, Any], *, current: bool = True) -> Dict[str, Any]:
    keys = ("id", "lineage_id", "version", "rider_id", "discipline", "level", "date", "horse_id", "lesson_id", "rubric_version",
            "settings_version", "height_cm", "criteria", "all_secure", "assessor_user_id", "assessor_basis", "signed_at",
            "corrects_id", "correction_reason")
    return {**{k: row.get(k) for k in keys}, "current": current}


async def _insert(db, row: Dict[str, Any], body_hash: str) -> Dict[str, Any]:
    te = _te()
    try:
        await db[ASSESSMENTS].insert_one(dict(row))
    except DuplicateKeyError:
        winner = await db[ASSESSMENTS].find_one({"barn_id": row["barn_id"], "create_request_id": row["create_request_id"]},
                                                {"_id": 0})
        if winner and winner.get("create_body_hash") == body_hash:
            return winner  # this request, recorded by a retry that won
        if winner:
            raise te._changed("request_id_reused", "This request id was already used for a different assessment.") from None
        raise te._changed("assessment_changed", "This assessment was corrected meanwhile. Review it again.") from None
    return row


async def _replayed(db, barn_id: str, request_id: str, body_hash: str) -> Optional[Dict[str, Any]]:
    prior = await db[ASSESSMENTS].find_one({"barn_id": barn_id, "create_request_id": request_id}, {"_id": 0})
    if prior and prior.get("create_body_hash") != body_hash:
        raise _te()._changed("request_id_reused", "This request id was already used for a different assessment.")
    return prior


async def record(db, user, rider_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Sign one assessment of one rider at one discipline and level."""
    te, pa = _te(), _pa()
    rider = await pa._rider(db, user, rider_id)
    unknown = set(body) - {"request_id", "discipline", "level", "date", "horse_id", "lesson_id", "ratings"}
    if unknown:
        raise HTTPException(422, f"Unknown assessment fields: {', '.join(sorted(unknown))}.")
    request_id = te.request_id_of(body.get("request_id"))
    body_hash = te._digest(["record", rider["id"], body])
    await _indexes(db)
    prior = await _replayed(db, rider["barn_id"], request_id, body_hash)
    if prior:
        return view(prior)
    basis = await require_assessor(db, user, rider)
    settings = await rr.settings(db, rider["barn_id"])
    discipline, level, used = _level_criteria(settings, body.get("discipline"), body.get("level"))
    criteria = _ratings(body.get("ratings"), used["criteria"])
    evidence = await _evidence(db, user, rider, body)
    assessment_id = te._new("ras")
    now = te._now()
    row = {"id": assessment_id, "lineage_id": assessment_id, "version": 1, "barn_id": rider["barn_id"], "rider_id": rider["id"],
           "discipline": discipline, "level": level, **evidence, "rubric_version": rr.RUBRIC_VERSION,
           "settings_version": settings.get("version", 0), "height_cm": used.get("height_cm"), "criteria": criteria,
           "all_secure": all(c["rating"] == "secure" for c in criteria), "assessor_user_id": user.get("id"),
           "assessor_basis": basis, "signed_at": now, "corrects_id": None, "correction_reason": None,
           "create_request_id": request_id, "create_body_hash": body_hash}
    return view(await _insert(db, row, body_hash))


async def correct(db, user, assessment_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """A new version of a signed assessment, with a reason. Discipline and level stay as recorded:
    a record at the wrong level is corrected to all not_shown with that reason, and a new one recorded."""
    from core.tenancy import barn_filter
    te, pa = _te(), _pa()
    unknown = set(body) - {"request_id", "version", "reason", "date", "horse_id", "lesson_id", "ratings"}
    if unknown:
        raise HTTPException(422, f"Unknown correction fields: {', '.join(sorted(unknown))}.")
    request_id = te.request_id_of(body.get("request_id"))
    earlier = await db[ASSESSMENTS].find_one(barn_filter(user, {"id": te._id(assessment_id, "assessment_id")}), {"_id": 0})
    if not earlier:
        raise HTTPException(404, "Assessment not found")
    body_hash = te._digest(["correct", earlier["id"], body])
    await _indexes(db)
    prior = await _replayed(db, earlier["barn_id"], request_id, body_hash)
    if prior:
        return view(prior)
    rider = await pa._rider(db, user, earlier["rider_id"])
    basis = await require_assessor(db, user, rider)
    if basis != MANAGEMENT and earlier.get("assessor_user_id") != user.get("id"):
        raise HTTPException(403, "An assessment is corrected by its assessor or by barn management.")
    latest = await db[ASSESSMENTS].find({"lineage_id": earlier["lineage_id"]}, {"_id": 0}).sort("version", -1).limit(1).to_list(1)
    if te._version(body) != earlier["version"] or latest[0]["id"] != earlier["id"]:
        raise te._changed("assessment_changed", "This assessment was corrected meanwhile. Review it again.", view(latest[0]))
    reason = te._text(body.get("reason"), "reason", REASON_LIMIT, required=True)
    # The criteria as recorded that day, so a later rubric or height change never rewrites them.
    criteria = _ratings(body.get("ratings"), [{"text": c["text"]} for c in earlier["criteria"]])
    evidence = await _evidence(db, user, rider, {"date": earlier["date"], "horse_id": earlier["horse_id"],
                                                 "lesson_id": earlier.get("lesson_id"),
                                                 **{k: body[k] for k in ("date", "horse_id", "lesson_id") if k in body}})
    if criteria == earlier["criteria"] and all(evidence[k] == earlier.get(k) for k in evidence):
        raise te._changed("no_change", "That is the assessment as recorded.")
    now = te._now()
    row = {**{k: earlier[k] for k in ("lineage_id", "barn_id", "rider_id", "discipline", "level", "rubric_version",
                                      "settings_version", "height_cm")},
           "id": te._new("ras"), "version": earlier["version"] + 1, **evidence, "criteria": criteria,
           "all_secure": all(c["rating"] == "secure" for c in criteria), "assessor_user_id": user.get("id"),
           "assessor_basis": basis, "signed_at": now, "corrects_id": earlier["id"], "correction_reason": reason,
           "create_request_id": request_id, "create_body_hash": body_hash}
    saved = await _insert(db, row, body_hash)
    await db[ASSESSMENTS].update_one({"id": earlier["id"], "superseded_by_id": {"$exists": False}},
                                     {"$set": {"superseded_by_id": saved["id"], "superseded_at": saved["signed_at"]}})
    return view(saved)


def standing(current: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Per discipline and level assessed: whether it is achieved, and on which day, from current records only."""
    groups: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    for row in current:
        groups.setdefault((row["discipline"], row["level"]), []).append(row)
    secure_days = {key: sorted({r["date"] for r in rows if r.get("all_secure")}) for key, rows in groups.items()}
    # The day a discipline and level was achieved on its own records: its second secure day.
    second_day = {key: days[1] for key, days in secure_days.items() if len(days) >= 2}

    def phase_day(phase: str, level: int) -> Optional[str]:  # the first day the phase stood at this level or above
        days = [day for (d, lv), day in second_day.items() if d == phase and lv >= level]
        return min(days) if days else None

    out = []
    for key in sorted(groups, key=lambda k: (rr.KEYS.index(k[0]), k[1])):
        discipline, level = key
        phases = {p: phase_day(p, level) for p in rr.EVENTING_PHASES} if discipline == "eventing" else {}
        waiting = [p for p, day in phases.items() if day is None]
        achieved_on = max([second_day[key], *phases.values()]) if key in second_day and not waiting else None
        out.append({"discipline": discipline, "level": level, "achieved": achieved_on is not None,
                    "assessments": len(groups[key]), "secure_days": secure_days[key], "achieved_on": achieved_on,
                    **({"phases_not_yet_achieved": waiting} if discipline == "eventing" else {})})
    return out


async def staff_view(db, user, rider_id: str) -> Dict[str, Any]:
    """The rider's assessments for those who may assess them: current records, earlier versions, and standing."""
    rider = await _pa()._rider(db, user, rider_id)
    await _basis(db, user, rider)
    rows = await db[ASSESSMENTS].find({"barn_id": rider["barn_id"], "rider_id": rider["id"]}, {"_id": 0}
                                      ).sort([("date", -1), ("lineage_id", 1), ("version", -1)]).to_list(LIMIT)
    top: Dict[str, int] = {}
    for row in rows:
        top[row["lineage_id"]] = max(top.get(row["lineage_id"], 0), row["version"])
    current = [r for r in rows if r["version"] == top[r["lineage_id"]]]
    return {"rider_id": rider["id"], "rubric_version": rr.RUBRIC_VERSION,
            "assessments": [view(r, current=r["version"] == top[r["lineage_id"]]) for r in rows],
            "standing": standing(current),
            "capped": len(rows) >= LIMIT,
            "note": "An assessment records what a trainer saw on a day. It is not a riding clearance or a safety certificate."}
