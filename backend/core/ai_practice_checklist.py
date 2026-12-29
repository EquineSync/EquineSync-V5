"""Draft practice checklist items from a trainer's own material (FF-16-R003, founder C88, 4 Nov 2026).

Behind ``AI_FEATURES=assistant_practice_checklist`` and ``TRAINING_FEATURES=practice``; the subject is one lesson id.
Only the trainer teaching the lesson may ask: its substitute if it has one, otherwise its trainer or someone covering
for them. The trainer picks what is sent; the recorded lesson facts always go with it:

* Facts: when, how long, the lesson's focus and horse.
* Picked, one record at a time: this lesson's notes and earlier lessons' notes, only where this trainer taught them
  (another trainer's notes are never offered, including on a lesson being covered), and an adult rider's recorded
  goals. A minor's goals stay out: a guardian can write them, so they aren't the trainer's own.
* Never read: staff-private notes, health or care records, other riders' lessons. A lesson's focus and notes are
  written at booking for the booked rider, so a lesson a substitute rode gives neither: not to the substitute (only
  its time, length, rider and horse) and not to the booked rider, who didn't ride it. Riders not known to be adults
  are "the rider" throughout, and every other young rider's name in the barn is withheld (core/ai_minor_names).

The practice list's own rules apply before anything is sent: this person must be able to keep the rider's list (so
someone covering by a grant alone can't draft), and a guardian's contact restriction stops the draft as it would stop
the save (core/practice_assignments).

Up to eight items, each citing what it came from. An item that makes a safety, suitability, readiness or workload
judgement is left out and counted (``judges``; the prompt is the first line, this is the check behind it). Nothing
reaches a rider here: the trainer
edits and confirms each item, which saves it through core/practice_assignments.add_item (who may author, contact
restrictions, once-only) with a reference to the draft and the item in it, checked by ``draft_reference``. The saved
item keeps that item's citations, so it can be traced later (lead, 4 Nov 2026); staff see them. Riders see only the
confirmed text and the small note in core/practice_assignments.AI_NOTE.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from core.ai_cited_summaries import CONTEXT_KEY, SOURCE_TYPE, Spec, Summaries, current_summary_actor, fail
from core.ai_features import ASSISTANT_PRACTICE_CHECKLIST
from core.ai_minor_names import THE_RIDER, barn_minor_names, day, redactor, scrub
from core.barn_scope import role_of
from core.tenancy import resolve_barn_id

FEATURE = ASSISTANT_PRACTICE_CHECKLIST
KIND = "practice-checklist"
ROLES = frozenset({"trainer"})
MAX_ITEMS = 8
HISTORY = 8
MAX_RIDERS = 5000
SELECTABLE = frozenset({"rider_goals", "lesson_notes", "earlier_lesson_notes"})
STANDS = {"deleted_at": {"$exists": False}, "cancelled": {"$ne": True}, "status": {"$ne": "cancelled"}}
# Founder C88: no safety, suitability, readiness or workload judgement. A false drop only costs one draft item.
_JUDGES = re.compile(
    r"\b(safe(ly|r|st|ty)?|unsafe\w*|danger\w*|hazard\w*|risk\w*|suitab\w*|unsuit\w*|(in)?appropriate\w*|ready|readiness|unready|"
    r"not prepared|unprepared|fit|unfit|fitness|soundness|lame\w*|sore\w*|tired|fatigue\w*|exhaust\w*|strain\w*|injur\w*|pain(ful)?|"
    r"cleared|clearance|capab\w*|incapable|unable|not able|(strong|good|experienced|confident|skilled) enough|"
    r"beyond (your|their|the rider)|your (level|ability)|work[ -]?loads?|overload\w*|overwork\w*|overdo\w*|"
    r"too\s+(hard|much|many|long|soon|advanced|difficult|tough|challenging|old|young|green)|too\s+\w+\s+for\s+(you|him|her|them|the)|"
    r"ought not|must not|should not|may not|could not|can not|cannot|(must|should|can|could)n?['\u2019]t)\b", re.IGNORECASE)


def judges(text: str) -> bool:
    return bool(_JUDGES.search(text or ""))


async def actor(db, user):
    from core import training_features
    from core.ai_workflows import current_actor
    if not training_features.enabled(training_features.PRACTICE):
        fail("This summary is not available.", 404)
    reader = await current_actor(db, user)
    if role_of(reader) not in ROLES:
        fail("Practice checklist drafts are for the trainer who teaches the lesson.", 403)
    return reader


async def _lesson(db, reader, lesson_id) -> Dict[str, Any]:
    from core import barn_grants
    from core.tenancy import barn_filter
    teachers = [reader["id"]] + list(await barn_grants.cover_grantor_ids(db, reader))
    taught = {"$or": [{"substitute_trainer_id": reader["id"]},
                      {"substitute_trainer_id": {"$in": [None, ""]},
                       "$or": [{"trainer_id": {"$in": teachers}}, {"trainer_user_id": {"$in": teachers}}]}]}
    lesson = await db.lessons.find_one(barn_filter(reader, {"id": lesson_id, "deleted_at": {"$exists": False}, **taught}), {"_id": 0})
    if not lesson:
        fail("Lesson not found.", 404)
    if lesson.get("cancelled") or lesson.get("status") == "cancelled":
        fail("This lesson is cancelled.", 409)
    return lesson


def _rider_id(lesson: Dict[str, Any]) -> Optional[str]:
    return lesson.get("substitute_rider_id") or lesson.get("rider_id")


def _own(reader, lesson: Dict[str, Any]) -> bool:
    return reader["id"] in (lesson.get("trainer_id"), lesson.get("trainer_user_id"))


async def sources(db, reader, lesson_id):
    from core import practice_assignments as pa
    from core.horse_scope import horse_read_filter
    from core.tenancy import barn_filter

    lesson = await _lesson(db, reader, lesson_id)
    rider_id = _rider_id(lesson)
    if not rider_id:
        fail("This lesson has no rider to draft for.", 422)
    from core import student_reach
    withheld = await student_reach.withheld_from(db, user_id=reader.get("id"), unread=student_reach.RIDER_UNREAD)
    if withheld.names(rider_id=rider_id):
        fail("Lesson not found.", 404)   # a lesson of a rider whose student is withheld from this reader reads as missing
    rider = await pa._rider(db, reader, rider_id)
    await pa._require_author(db, reader, rider)
    await pa._guard_minor_contact(db, reader, rider)
    minors = await barn_minor_names(db, reader, MAX_RIDERS)
    minor = any(m.get("id") == rider["id"] for m in minors)
    clean = redactor(minors)
    rider_label = THE_RIDER if minor else (rider.get("full_name") or THE_RIDER)
    booked = lesson.get("rider_id") == rider_id  # False when a substitute rode it
    horse_id = lesson.get("substitute_horse_id") or lesson.get("horse_id")
    horse = await db.horses.find_one(horse_read_filter(reader, {"id": horse_id}), {"_id": 0, "name": 1, "barn_name": 1}) if horse_id else None
    horse_name = (horse or {}).get("barn_name") or (horse or {}).get("name")

    rows = [{"id": "lesson:" + lesson["id"], "kind": "lesson", "label": "This lesson",
             "values": {"start_time": lesson.get("start_time"), "duration_min": lesson.get("duration_min"),
                        "focus": clean(lesson.get("focus"), 300) if booked else None, "rider": rider_label, "horse": horse_name},
             "as_of": lesson.get("updated_at") or lesson.get("created_at")}]
    if not minor and isinstance(rider.get("goals"), str) and rider["goals"].strip():
        rows.append({"id": "rider_goals:" + rider["id"], "kind": "rider_goals", "label": "Rider's goals",
                     "values": {"goals": clean(rider["goals"], 1000)}, "as_of": rider.get("updated_at")})
    if booked and _own(reader, lesson) and isinstance(lesson.get("notes"), str) and lesson["notes"].strip():
        rows.append({"id": "lesson_notes:" + lesson["id"], "kind": "lesson_notes", "label": "Notes on this lesson",
                     "values": {"notes": clean(lesson["notes"], 1000)}, "as_of": lesson.get("updated_at")})
    mine = {"$or": [{"trainer_id": reader["id"]}, {"trainer_user_id": reader["id"]}]}
    earlier = await db.lessons.find(barn_filter(reader, {"$and": [
        {"rider_id": rider_id, "substitute_rider_id": {"$in": [None, "", rider_id]}}, mine, {"id": {"$ne": lesson["id"]}},
        {"start_time": {"$lt": str(lesson.get("start_time") or "")}}, {"notes": {"$nin": [None, ""]}}, STANDS]}), {"_id": 0}
    ).sort([("start_time", -1), ("id", 1)]).limit(HISTORY).to_list(HISTORY)
    for row in earlier:
        rows.append({"id": "lesson_notes:" + row["id"], "kind": "earlier_lesson_notes",
                     "label": clean(f"Notes, {day(row.get('start_time'))}", 120),
                     "values": {"focus": clean(row.get("focus"), 300), "notes": clean(row.get("notes"), 800)},
                     "as_of": row.get("updated_at") or row.get("created_at")})
    scope = {"lesson_id": lesson["id"], "start_time": lesson.get("start_time"), "rider": rider_label, "rider_name_withheld": minor}
    return {"scope": scrub(scope, clean), "sources": [scrub(row, clean) for row in rows], "omitted": 0}


async def _cited(db, reader, job_id: str, point: Any) -> List[Dict[str, Any]]:
    """The records one draft item cites, as the review step showed them: same filter, same cap, same order."""
    points = (await Summaries(db).read(reader, KIND, job_id))["summary"]["points"]
    if type(point) is not int or not 0 <= point < len(points):
        fail("That item is not in this draft.", 422)
    return points[point]["sources"]


async def draft_reference(db, user, rider_id: str, reference: Any) -> Dict[str, Any]:
    """What a confirmed item records about the draft it came from, after checking the lane is on and the draft is
    this trainer's and for this rider, on a lesson they still teach. The citations are the server's own, read from the
    draft by the item's position in the list the trainer was shown; a client never supplies them. Saving without a
    draft is the plain trainer path."""
    _spec, reader = await current_summary_actor(db, user, KIND)
    job_id = reference.get("job_id") if isinstance(reference, dict) else None
    job = await db.ai_draft_jobs.find_one(
        {"id": job_id, "user_id": reader["id"], "barn_id": resolve_barn_id(reader), "source_type": SOURCE_TYPE,
         CONTEXT_KEY + ".kind": KIND}, {"_id": 0, "id": 1, "status": 1, "deleted_at": 1, CONTEXT_KEY: 1}) if isinstance(job_id, str) else None
    if not job or job.get("deleted_at") or job.get("status") not in ("draft_ready", "draft_needs_manual_review"):
        fail("This draft is not available.", 404)
    if _rider_id(await _lesson(db, reader, (job.get(CONTEXT_KEY) or {}).get("subject"))) != rider_id:
        fail("This draft is for another rider.")
    return {"ai_drafted": True, "ai_draft_job_id": job["id"], "ai_sources": await _cited(db, reader, job["id"], reference.get("point"))}


SPEC = Spec(
    kind=KIND, feature=FEATURE, label="Practice checklist draft", actor=actor, sources=sources, subject=True,
    selectable=SELECTABLE, max_points=MAX_ITEMS, refuse=judges,
    notice="A draft for you to edit. Nothing reaches the rider until you confirm it.",
    prompt=("Draft up to eight short practice checklist items for the rider to work on between lessons, from the "
            "separately identified records: the lesson, and any goals or notes the trainer chose. Each point is one "
            "plain, doable item written to the rider. Use only what the records say. Do not judge safety, suitability, "
            "readiness, fitness or workload, do not say what the rider or horse can or cannot handle, and do not add "
            "exercises the records don't mention. Call the rider 'you' or 'the rider'; names of young riders are "
            "replaced with 'the rider' in the records, sometimes in place of an ordinary word; read around it."),
)
