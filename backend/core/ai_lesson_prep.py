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

from core import student_reach
from core.ai_cited_summaries import Spec, fail, text
from core.ai_features import ASSISTANT_LESSON_PREP
from core.ai_minor_names import THE_RIDER, barn_minor_names, day, redactor, scrub
from core.barn_scope import role_of

FEATURE = ASSISTANT_LESSON_PREP
ROLES = frozenset({"trainer"})
HISTORY = 5
MAX_RIDERS = 5000


async def actor(db, user):
    from core.ai_workflows import current_actor
    reader = await current_actor(db, user)
    if role_of(reader) not in ROLES:
        fail("Lesson prep is for the trainer who teaches the lesson.", 403)
    return reader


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
    if rider_id:   # a lesson of a rider whose student is withheld from this reader reads as missing
        withheld = await student_reach.withheld_from(db, user_id=reader.get("id"), unread=student_reach.RIDER_UNREAD)
        if withheld.names(rider_id=rider_id) or withheld.holds_rider(rider):
            fail("Lesson not found.", 404)
    minor = bool(rider_id) and rider_id not in await adult_rider_ids(db, reader, [rider_id])
    # Every free-text value and label below goes through this.
    clean = redactor(await barn_minor_names(db, reader, MAX_RIDERS))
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
                         "label": clean(f"Earlier lesson {day(row.get('start_time'))}", 120),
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
                         "label": clean(f"Training {day(row.get('date'))}", 120),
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
                         "label": clean(f"{horse_name}'s lesson {day(row.get('start_time'))}", 120),
                         "values": {"start_time": row.get("start_time"), "focus": clean(row.get("focus"), 300)},
                         "as_of": row.get("updated_at") or row.get("created_at")})

    scope = {"lesson_id": lesson["id"], "start_time": lesson.get("start_time"), "horse": horse_name, "rider": rider_label,
             "rider_name_withheld": minor}
    # Last pass over everything sent: dates, times and names are stored as free
    # text, so every string except record ids and kinds goes through clean.
    return {"scope": scrub(scope, clean), "sources": [scrub(row, clean) for row in rows], "omitted": omitted}


SPEC = Spec(
    kind="lesson-prep", feature=FEATURE, label="Lesson prep note", actor=actor, sources=sources, subject=True,
    notice="A private note drawn from recorded lessons and training. It does not judge the horse fit to work; check the horse yourself.",
    prompt=("Write a short private prep note, 3 to 6 points, for the trainer before this lesson, from the separately "
            "identified records: the lesson, any stall rest or missed care, the rider's goals, earlier lessons with the "
            "rider, and the horse's recent training and lessons. Never judge the horse fit or unfit to work, and say "
            "nothing about health beyond quoting a record. Call the rider 'the rider' unless a record names them. Names of "
            "young riders are replaced with 'the rider' in the records, sometimes in place of an ordinary word; read around it."),
)
