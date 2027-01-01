"""Guardian review of a future individual time change; a pending proposal reserves no slot."""
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field, StrictBool

from core import minor_safety as safety
from core.student_contact_authority import Store, current_actor, fence, mutate, unique
from core.tenancy import barn_filter, resolve_barn_id


PENDING_REVIEW = "guardian_time_review_required"


class TimeAssent(BaseModel):
    version: str = Field(min_length=1, max_length=100)
    start_time: str = Field(min_length=1, max_length=100)
    confirm: StrictBool


def unavailable():
    return HTTPException(404, "Lesson time review unavailable")


def facts(lesson, student_id):
    fields = ("barn_id", "id", "rider_id", "trainer_id", "trainer_user_id", "duration_min",
              "location_name", "horse_id", "substitution_state", "substitute_rider_id",
              "substitute_trainer_id", "substitute_horse_id")
    return {**{field: lesson.get(field) for field in fields}, "student_id": student_id}


async def participants(store, lesson):
    barn = lesson["barn_id"]
    if lesson.get("substitute_rider_id") not in (None, lesson.get("rider_id")):
        raise HTTPException(409, "Review the current participant before changing the lesson time")
    rider = await unique(store, "riders", {"barn_id": barn, "id": lesson["rider_id"]})
    ids = {v for v in (lesson.get("student_profile_id"), rider.get("student_profile_id")) if v}
    if not ids:
        # Mirror the existing lesson subject resolver for older, age-only adult rider rows.
        status = safety.normalize_minor_status(rider.get("minor_status"))
        if status == safety.MINOR_STATUS_UNKNOWN:
            from core.rider_access import minor_status_for_rider_fields
            status = minor_status_for_rider_fields(rider.get("age"), rider.get("birthdate"))
        if safety.minor_status_for_student({**rider, "minor_status": status}) == safety.MINOR_STATUS_ADULT:
            return rider, None
    if len(ids) != 1:
        raise HTTPException(409, "Review the lesson participant before changing the time")
    student = await unique(store, "student_profiles", {"barn_id": lesson["barn_id"], "id": ids.pop()})
    for row in (rider, student):
        if row.get("deleted_at") or row.get("archived_at") or row.get("status") in {"inactive", "archived", "deleted"}:
            raise unavailable()
    return rider, student


def matches(lesson, review, student):
    if not review or not student or review.get("facts") != facts(lesson, student["id"]):
        return False
    expected = review["start_time"] if review.get("applied") else review["from"]
    return lesson.get("start_time") == expected and not (
        lesson.get("cancelled") or lesson.get("completed") or lesson.get("deleted_at")
        or lesson.get("status") == "cancelled" or lesson.get("group_opening_id"))


def receipt_scope(lesson, review, student):
    return {
        "barn_id": lesson["barn_id"], "student_profile_id": student["id"],
        "workflow": safety.WORKFLOW_LESSON_READY, "policy_version": review["version"],
        "scope_reference": "lesson:" + lesson["id"], "reviewed_start_time": review["start_time"],
        "review_source": "guardian_lesson_time",
    }


async def decision(store, lesson, review, student, guardian_id=None, *, writing=False):
    """Only a receipt from the personal review surface can authorize this move."""
    scope = receipt_scope(lesson, review, student)
    links_query = {"barn_id": {"$in": [lesson["barn_id"], None]}, "student_profile_id": student["id"],
                   "consent_status": "granted", "status": "active"}
    if guardian_id is not None:
        links_query["guardian_user_id"] = guardian_id
        scope["guardian_user_id"] = guardian_id
    links = await store.guardian_links.find(links_query).to_list(None)
    receipts = [r async for r in store.guardian_workflow_consents.find(scope)
                if r.get("guardian_user_id") and r.get("guardian_user_id") == r.get("granted_by_user_id")]
    inputs = dict(workflow=safety.WORKFLOW_LESSON_READY, students=[student], barn_id=lesson["barn_id"],
                  scope_reference=scope["scope_reference"], policy_version=review["version"])
    can_review = False
    for link in links:
        eligible = safety.guardian_minor_workflow_gate(**inputs, guardian_links=[link], consent_required=False)
        signer = link.get("guardian_user_id")
        if signer not in eligible["qualifying_guardian_user_ids"]:
            continue
        can_review = True
        if writing and guardian_id:
            await fence(store, "guardian_links", link)
        applicable = [r for r in receipts if r["guardian_user_id"] == signer]
        gate = safety.guardian_minor_workflow_gate(**inputs, guardian_links=[link], workflow_consents=applicable)
        if gate["consent_ids"]:
            if writing and guardian_id is None:
                try:
                    principal = await current_actor(store, {"id": signer}, lesson["barn_id"], "guardian")
                except HTTPException as error:
                    if error.status_code in (403, 404):
                        continue
                    raise
                for collection, row in principal:
                    await fence(store, collection, row)
                await fence(store, "guardian_links", link)
            if writing:
                receipt = next(r for r in applicable if r["id"] in gate["consent_ids"])
                await fence(store, "guardian_workflow_consents", receipt)
            return True
    if guardian_id and not can_review:
        raise unavailable()
    return False


async def prepare_move(store, lesson, start, duration, *, can_propose):
    rider, student = await participants(store, lesson)
    if student is None or safety.minor_status_for_student(student) == safety.MINOR_STATUS_ADULT:
        return None
    if duration != lesson.get("duration_min"):
        raise HTTPException(409, "Review a change of lesson duration separately")
    await fence(store, "riders", rider)
    await fence(store, "student_profiles", student)
    review = lesson.get("guardian_time_review")
    if matches(lesson, review, student) and not review.get("applied") and review["start_time"] == start:
        if await decision(store, lesson, review, student, writing=True):
            return dict(review, applied=True)
        if can_propose:
            return review
    if not can_propose:
        raise HTTPException(409, "Request guardian review from the lesson before moving it")
    return {"version": "lesson-time-" + uuid4().hex, "start_time": start, "from": lesson["start_time"],
            "facts": facts(lesson, student["id"])}


async def review_view(store, user, lesson, *, writing=False):
    review = lesson.get("guardian_time_review")
    if not review or datetime.fromisoformat(review["start_time"].replace("Z", "+00:00")) <= datetime.now(timezone.utc):
        raise unavailable()
    rider, student = await participants(store, lesson)
    if not matches(lesson, review, student) or safety.minor_status_for_student(student) == safety.MINOR_STATUS_ADULT:
        raise unavailable()
    if writing:
        await fence(store, "riders", rider)
        await fence(store, "lessons", lesson)
    approved = await decision(store, lesson, review, student, user["id"], writing=writing)
    if review.get("applied") and not approved:
        raise unavailable()
    return {"lesson_id": lesson["id"], "version": review["version"], "start_time": review["start_time"],
            "state": "approved" if approved else "pending"}


async def read(db, user, lesson_id):
    async with await db.client.start_session(snapshot=True) as session:
        store = Store(db, session)
        await current_actor(store, user, resolve_barn_id(user), "guardian")
        lesson = await unique(store, "lessons", barn_filter(user, {"id": lesson_id}))
        return await review_view(store, user, lesson)


async def assent(db, user, lesson_id, body):
    scope = barn_filter(user, {"id": lesson_id})
    row = await unique(db, "lessons", scope)
    if not row.get("guardian_time_review"):
        raise unavailable()
    barn = resolve_barn_id(user)
    student_id = row["guardian_time_review"]["facts"]["student_id"]

    async def apply(store, student):
        lesson = await unique(store, "lessons", scope)
        view = await review_view(store, user, lesson, writing=True)
        if (not body.confirm or view["version"] != body.version or view["start_time"] != body.start_time
                or lesson["guardian_time_review"]["facts"]["student_id"] != student["id"]):
            raise HTTPException(409, "Review the current proposed lesson time first")
        if view["state"] == "approved":
            return view
        stamp = datetime.now(timezone.utc).isoformat()
        await store.guardian_workflow_consents.insert_one({
            **receipt_scope(lesson, lesson["guardian_time_review"], student),
            "id": "ltc_" + uuid4().hex, "guardian_user_id": user["id"], "granted_by_user_id": user["id"],
            "grantor_authority_scope": safety.AUTHORITY_SCOPE_LESSON_PARTICIPATION, "status": "granted",
            "version": 1, "effective_at": stamp, "created_at": stamp, "updated_at": stamp,
        })
        return dict(view, state="approved")

    return await mutate(db, actor=user, barn_id=barn, student_id=student_id, apply=apply, actor_scope="guardian")
