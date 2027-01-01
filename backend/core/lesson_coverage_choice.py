"""QR-016. A trainer can select a currently eligible source for an individual lesson."""
import hashlib
import json

from fastapi import HTTPException

from core import lesson_allowance as allowance, lesson_coverage_safety as coverage, training_features
from core.tenancy import barn_filter


def enabled():
    return allowance.on() and training_features.enabled(training_features.LESSON_EXTRAS)


def applicable(lesson):
    return not (allowance.is_group(lesson) or coverage.parties_review(lesson) or lesson.get("completed")
                or lesson.get("cancelled") or lesson.get("status") == "cancelled")


def offered(user, lesson):
    return (enabled() and user.get("role") == "trainer"
            and user["id"] == (lesson.get("trainer_id") or lesson.get("trainer_user_id")) and applicable(lesson))


def digest(parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def revision(lesson):
    return digest([lesson["id"], lesson.get("updated_at"), lesson.get("coverage_choice_ref")])


class ChoiceChanged(HTTPException):
    def __init__(self):
        super().__init__(409, {"code": "lesson_coverage_choice_changed",
                              "message": "Review the current lesson coverage before recording delivery.",
                              "effect": "not_recorded"})


async def options(db, user, lesson, decision, session=None, *, only=None):
    choices = {}
    if not enabled() or not applicable(lesson) or decision is None or decision.state == "review":
        return choices, None
    context = [lesson.get(k) for k in ("barn_id", "id", "trainer_id", "trainer_user_id", "rider_id",
                                        "student_profile_id", "horse_id", "start_time", "duration_min")]
    if decision.state == "use":
        choices["allowance"] = digest([context, "allowance", decision.agreement["id"], decision.version["version"],
                                       decision.count_version["version"], decision.version["accepted_source_hash"]])
    purchase = None
    if only != "allowance" and coverage.protocol_ready():
        purchase = await coverage.purchase_for(db, user, lesson, session)
        if (purchase and purchase.get("id") and not coverage.package_hold(purchase)
                and not await coverage.needs_review(db, user, lesson, session, decision=decision)):
            choices["package"] = digest([context, "package", purchase["id"]])
    return choices, purchase


async def saved_event(db, user, lesson, session=None):
    return await db.lesson_training_events.find_one(barn_filter(user, {
        "id": lesson["coverage_choice_ref"], "record_id": lesson["id"], "collection": "lessons",
        "event_type": "lesson.coverage_chosen",
        "created_by_user_id": lesson.get("trainer_id") or lesson.get("trainer_user_id"),
    }), {"_id": 0, "metadata": 1}, session=session)


def _stored_selection(event):
    metadata = event.get("metadata") if isinstance(event, dict) else None
    if isinstance(metadata, dict):
        source, token = metadata.get("source"), metadata.get("token")
        if source in ("allowance", "package") and isinstance(token, str):
            return source, token
    return None, None


def selected(event, choices):
    source, token = _stored_selection(event)
    return source if source and choices.get(source) == token else None


def view(lesson, choices, source):
    return {"revision": revision(lesson), "options": [{"source": k, "token": v} for k, v in choices.items()],
            "selected": source, "needs_review": bool(lesson.get("coverage_choice_ref") and not source)}


async def for_completion(db, user, lesson, decision, session=None):
    event = await saved_event(db, user, lesson, session)
    requested, token = _stored_selection(event)
    if requested is None:
        raise ChoiceChanged()
    choices, purchase = await options(db, user, lesson, decision, session, only=requested)
    if choices.get(requested) != token:
        raise ChoiceChanged()
    if requested == "allowance":
        return decision, None
    # A selected credit supersedes an available allowance for this lesson. Keep a genuine exhaustion outcome.
    return (None if decision.state == "use" else decision), purchase
