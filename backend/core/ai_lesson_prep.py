"""T1 lesson prep: "What should I know before my 4 p.m.?" (FF-38-R011, Trainer package).

Behind ``AI_FEATURES=assistant_lesson_prep``; the subject is one lesson id. Only
the trainer who teaches the lesson, or covers for its trainer (the same
``/lessons`` rule), may ask. Founder answer B21 (27 Oct 2026): the note may read
the rider's goals and this trainer's earlier lessons with them; for a rider not
known to be an adult, the rider's name is replaced with "the rider" in
everything sent to the provider.

Sources, most important first: the lesson; the horse's active stall rest and
unacknowledged missed care; the rider's goals; earlier lessons this trainer
(or the covered trainer) taught the rider; the horse's recent training; the
horse's recent lessons (date and focus only: other riders' notes and names stay
out). The note judges no horse fit or unfit; see core/ai_cited_summaries.py.
"""
from __future__ import annotations

import re
import unicodedata

from core.ai_cited_summaries import Spec, fail, text
from core.ai_features import ASSISTANT_LESSON_PREP
from core.barn_scope import role_of

FEATURE = ASSISTANT_LESSON_PREP
ROLES = frozenset({"trainer"})
HISTORY = 5
MAX_RIDERS = 5000
THE_RIDER = "the rider"


async def actor(db, user):
    from core.ai_workflows import current_actor
    reader = await current_actor(db, user)
    if role_of(reader) not in ROLES:
        fail("Lesson prep is for the trainer who teaches the lesson.", 403)
    return reader


# Letters that do not decompose into a base letter plus an accent.
_FOLD = str.maketrans({"ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "đ": "d", "Đ": "D", "ß": "ss", "æ": "ae", "Æ": "AE",
                       "œ": "oe", "Œ": "OE", "þ": "th", "Þ": "Th", "ı": "i"})


def _plain(value: str) -> str:
    """Accents removed, so "José" or "Søren" in a note matches a stored "Jose" or "Soren" and the reverse."""
    return "".join(c for c in unicodedata.normalize("NFKD", value.translate(_FOLD)) if not unicodedata.combining(c))


def _redactor(riders):
    """Replaces the names of riders not known to be adults in free text.

    Whole names and each part (split on spaces, hyphens, apostrophes and dots)
    are matched case- and accent-insensitively; text is redacted before it is
    shortened, so a cut name cannot leave a fragment behind."""
    parts = set()
    for rider in riders:
        for name in (rider.get("full_name"), rider.get("preferred_name"), rider.get("name")):
            if isinstance(name, str) and name.strip():
                whole = _plain(name.strip())
                parts.add(whole)
                parts.update(p for p in re.split(r"[\s\-'\u2019.]+", whole) if len(p) >= 2)
    if not parts:
        return lambda value, limit=1000: text(value, limit)
    pattern = re.compile(r"(?<!\w)(" + "|".join(re.escape(p) for p in sorted(parts, key=len, reverse=True)) + r")(?!\w)",
                         re.IGNORECASE)

    def clean(value, limit=1000):
        if not isinstance(value, str):
            return text(value, limit)
        return text(pattern.sub(THE_RIDER, _plain(value)), limit)
    return clean


async def _barn_minor_names(db, reader):
    """Every rider in the barn not known to be an adult. Their names are withheld
    from everything sent, wherever they appear (founder B21, applied barn-wide so a
    name in any note, reason or title cannot slip through)."""
    from core.tenancy import barn_filter
    from core.training_event_guardians import adult_rider_ids
    everyone = barn_filter(reader, {})
    if await db.riders.count_documents(everyone) > MAX_RIDERS:
        # Never a partial list: a name the check could not cover must not be sent.
        fail("This barn has too many riders to check names safely. Use the lesson records directly.", 422)
    riders = await db.riders.find(everyone, {"_id": 0, "id": 1, "full_name": 1, "preferred_name": 1, "name": 1,
                                             "barn_id": 1, "student_profile_id": 1, "minor_status": 1,
                                             "age": 1, "birthdate": 1}).to_list(MAX_RIDERS)
    adults = await adult_rider_ids(db, reader, [r["id"] for r in riders if r.get("id")])
    return [r for r in riders if r.get("id") not in adults]


NOT_CANCELLED = {"cancelled": {"$ne": True}, "status": {"$ne": "cancelled"}}


async def _left_out(collection, query, shown):
    return max(0, await collection.count_documents(query) - len(shown))


async def sources(db, reader, lesson_id):
    from core import barn_grants
    from core.horse_scope import horse_read_filter
    from core.tenancy import barn_filter
    from core.training_event_guardians import adult_rider_ids

    teachers = [reader["id"]] + list(await barn_grants.cover_grantor_ids(db, reader))
    taught = {"$or": [{"trainer_id": {"$in": teachers}}, {"trainer_user_id": {"$in": teachers}}]}
    lesson = await db.lessons.find_one(barn_filter(reader, {"id": lesson_id, **taught}), {"_id": 0})
    if not lesson:
        fail("Lesson not found.", 404)
    if lesson.get("cancelled") or lesson.get("status") == "cancelled":
        fail("This lesson is cancelled.", 409)

    rider_id = lesson.get("substitute_rider_id") or lesson.get("rider_id")
    rider = await db.riders.find_one(barn_filter(reader, {"id": rider_id}), {"_id": 0}) if rider_id else None
    minor = bool(rider_id) and rider_id not in await adult_rider_ids(db, reader, [rider_id])
    # Every free-text value and label below goes through this.
    clean = _redactor(await _barn_minor_names(db, reader))
    rider_label = THE_RIDER if minor or not rider else (rider.get("full_name") or THE_RIDER)
    # The horse actually being ridden, after any substitution (as the lesson routes read it).
    horse_id = lesson.get("substitute_horse_id") or lesson.get("horse_id")
    horse = await db.horses.find_one(horse_read_filter(reader, {"id": horse_id}), {"_id": 0, "id": 1, "name": 1, "barn_name": 1}) if horse_id else None
    horse_name = (horse or {}).get("barn_name") or (horse or {}).get("name")
    start = str(lesson.get("start_time") or "")

    rows = [{"id": "lesson:" + lesson["id"], "kind": "lesson", "label": "This lesson",
             "values": {"start_time": lesson.get("start_time"), "duration_min": lesson.get("duration_min"),
                        "focus": clean(lesson.get("focus"), 300), "notes": clean(lesson.get("notes"), 1000),
                        "rider": rider_label, "horse": horse_name, "safety_stop": bool(lesson.get("safety_stop")),
                        "suitability_status": clean(lesson.get("suitability_status"), 100)},
             "as_of": lesson.get("updated_at") or lesson.get("created_at")}]
    omitted = 0

    if horse:
        order = await db.stall_rest_orders.find_one(barn_filter(reader, {"horse_id": horse["id"], "ended_at": None}), {"_id": 0})
        if order:
            rows.append({"id": "stall_rest:" + order["id"], "kind": "stall_rest", "label": clean(f"Stall rest: {horse_name}", 120),
                         "values": {"reason": clean(order.get("reason"), 300), "review_date": order.get("review_date"),
                                    "turnout": clean((order.get("restrictions") or {}).get("turnout"), 100),
                                    "started_at": order.get("started_at")},
                         "as_of": order.get("created_at")})
        miss_q = barn_filter(reader, {"horse_ids": horse["id"], "acknowledged_at": None})
        misses = await db.care_misses.find(miss_q, {"_id": 0}).sort([("missed_at", -1), ("id", 1)]).limit(3).to_list(3)
        omitted += await _left_out(db.care_misses, miss_q, misses)
        for miss in misses:
            rows.append({"id": "miss:" + miss["id"], "kind": "missed_care",
                         "label": clean(f"Missed: {miss.get('task_title') or miss.get('category') or 'care'}", 120),
                         "values": {"category": clean(miss.get("category"), 100), "scheduled_at": miss.get("scheduled_at"),
                                    "missed_at": miss.get("missed_at")},
                         "as_of": miss.get("missed_at")})

    if rider and isinstance(rider.get("goals"), str) and rider["goals"].strip():
        rows.append({"id": "rider_goals:" + rider["id"], "kind": "rider_goals", "label": "Rider's goals",
                     "values": {"goals": clean(rider["goals"], 1000)}, "as_of": rider.get("updated_at")})

    if rider_id:
        earlier_q = barn_filter(reader, {"$and": [
            {"$or": [{"rider_id": rider_id}, {"substitute_rider_id": rider_id}]}, taught,
            {"id": {"$ne": lesson["id"]}}, {"start_time": {"$lt": start}}, NOT_CANCELLED]})
        earlier = await db.lessons.find(earlier_q, {"_id": 0}).sort([("start_time", -1), ("id", 1)]).limit(HISTORY).to_list(HISTORY)
        omitted += await _left_out(db.lessons, earlier_q, earlier)
        for row in earlier:
            rows.append({"id": "past_lesson:" + row["id"], "kind": "earlier_lesson_with_rider",
                         "label": clean(f"Earlier lesson {str(row.get('start_time') or '')[:10]}", 120),
                         "values": {"start_time": row.get("start_time"), "focus": clean(row.get("focus"), 300),
                                    "notes": clean(row.get("notes"), 800), "completed": bool(row.get("completed"))},
                         "as_of": row.get("updated_at") or row.get("created_at")})

    if horse:
        # This trainer's own and covered sessions only, as GET /training gives a trainer.
        training_q = barn_filter(reader, {"$and": [{"$or": [{"horse_id": horse["id"]}, {"substitute_horse_id": horse["id"]}]},
                                                    taught, NOT_CANCELLED]})
        training = await db.training.find(training_q, {"_id": 0}).sort([("date", -1), ("id", 1)]).limit(HISTORY).to_list(HISTORY)
        omitted += await _left_out(db.training, training_q, training)
        for row in training:
            rows.append({"id": "training:" + row["id"], "kind": "horse_training",
                         "label": clean(f"Training {str(row.get('date') or '')[:10]}", 120),
                         "values": {"date": row.get("date"), "discipline": clean(row.get("discipline"), 100),
                                    "exercises": clean(row.get("exercises"), 500), "notes": clean(row.get("notes"), 800),
                                    "homework": clean(row.get("homework"), 300), "safety_stop": bool(row.get("safety_stop")),
                                    "suitability_status": clean(row.get("suitability_status"), 100)},
                         "as_of": row.get("created_at")})
        horse_q = barn_filter(reader, {"$and": [
            {"$or": [{"horse_id": horse["id"]}, {"substitute_horse_id": horse["id"]}]},
            {"id": {"$ne": lesson["id"]}}, {"start_time": {"$lt": start}}, NOT_CANCELLED]})
        horse_lessons = await db.lessons.find(horse_q, {"_id": 0}).sort([("start_time", -1), ("id", 1)]).limit(HISTORY).to_list(HISTORY)
        omitted += await _left_out(db.lessons, horse_q, horse_lessons)
        for row in horse_lessons:
            # Other riders' lessons: when and what was worked on, never who or their notes.
            rows.append({"id": "horse_lesson:" + row["id"], "kind": "horse_lesson",
                         "label": clean(f"{horse_name}'s lesson {str(row.get('start_time') or '')[:10]}", 120),
                         "values": {"start_time": row.get("start_time"), "focus": clean(row.get("focus"), 300)},
                         "as_of": row.get("updated_at") or row.get("created_at")})

    scope = {"lesson_id": lesson["id"], "start_time": lesson.get("start_time"), "horse": horse_name, "rider": rider_label,
             "rider_name_withheld": minor}
    # Last pass over everything sent: dates, times and names are stored as free
    # text, so every string except record ids and kinds goes through clean.
    return {"scope": _scrub(scope, clean), "sources": [_scrub(row, clean) for row in rows], "omitted": omitted}


def _scrub(value, clean, key=None):
    if key in ("id", "kind", "lesson_id"):
        return value
    if isinstance(value, dict):
        return {k: _scrub(v, clean, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, clean) for v in value]
    if isinstance(value, str):
        return clean(value, max(len(value), 1))
    return value


SPEC = Spec(
    kind="lesson-prep", feature=FEATURE, label="Lesson prep note", actor=actor, sources=sources, subject=True,
    notice="A private note drawn from recorded lessons and training. It does not judge the horse fit to work; check the horse yourself.",
    prompt=("Write a short private prep note, 3 to 6 points, for the trainer before this lesson, from the separately "
            "identified records: the lesson, any stall rest or missed care, the rider's goals, earlier lessons with the "
            "rider, and the horse's recent training and lessons. Never judge the horse fit or unfit to work, and say "
            "nothing about health beyond quoting a record. Call the rider 'the rider' unless a record names them. Names of "
            "young riders are replaced with 'the rider' in the records, sometimes in place of an ordinary word; read around it."),
)
