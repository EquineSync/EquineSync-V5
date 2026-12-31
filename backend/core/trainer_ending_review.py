"""Read-only fixed-term review on the current adult payer's agreement."""
from datetime import datetime

from fastapi import HTTPException
from pymongo.errors import PyMongoError

from core import agreement_lifecycle, lesson_allowance, own_lessons, trainer_agreement_lifecycle
from core import trainer_agreement_changes, trainer_billing_authority
from core import lesson_coverage_safety, lesson_outcome, training_features
from core.tenancy import barn_filter


async def _visible_beneficiary(db, user, beneficiary):
    key = "id" if beneficiary["kind"] == "rider" else "student_profile_id"
    return {row["id"]: row.get("student_profile_id") for row in await own_lessons.visible_riders(db, user)
            if row.get(key) == beneficiary["id"]}


async def _bookings_after_end(db, user, trainer, riders, end, zone):
    query = barn_filter(user, {"rider_id": {"$in": list(riders)}, "deleted_at": None,
                               "$or": [{"trainer_id": trainer},
                                       {"trainer_id": {"$in": [None, ""]}, "trainer_user_id": trainer}]})
    fields = ("id", "rider_id", "student_profile_id", "start_time", "status", "completed", "cancelled",
              "substitution_state", "substitute_rider_id", "substitute_trainer_id", "substitute_horse_id")
    ids = set()
    async for row in db.lessons.find(query, dict.fromkeys(fields, 1)):
        if lesson_outcome.booking(row) != "scheduled" or row.get("status") == "completed":
            continue
        day = lesson_allowance.lesson_day(row.get("start_time"), zone)
        if day is None:
            return None
        if day.isoformat() <= end:
            continue
        rider = row.get("rider_id")
        if (not isinstance(rider, str) or rider not in riders or lesson_coverage_safety.parties_review(row)
                or row.get("student_profile_id") not in (None, "", riders[rider])
                or not isinstance(row.get("id"), str) or not row["id"]):
            return None
        ids.add(row["id"])
    return len(ids)


async def _remaining(db, user, agreement, version, day, zone, end):
    beneficiary = version["beneficiary"]
    if not training_features.enabled(training_features.LESSONS) or beneficiary["kind"] not in lesson_allowance.COUNTED_KINDS:
        return {}
    if not await own_lessons._trainer_current(db, user, agreement["trainer_user_id"]):
        return {}
    riders = await _visible_beneficiary(db, user, beneficiary)
    if not riders:
        return {}
    result = {}
    count = await _bookings_after_end(db, user, agreement["trainer_user_id"], riders, end, zone)
    if count is not None:
        result["booked_after_end_count"] = count
    if lesson_allowance.on() and version["allowance_period"] != "not_included" and version["allowance_count"]:
        period = await lesson_allowance.current_period(db, user, agreement, version, day, zone)
        if period:
            result["remaining_allowance"] = {key: period[key] for key in ("remaining_quarters", "start", "end")}
    return result if riders == await _visible_beneficiary(db, user, beneficiary) else {}


async def payer_review(db, user, agreement, visible):
    if not any(v.get("payer_user_id") == user["id"] and v.get("status") == "accepted"
               and v.get("effective_through") for v in visible):
        return None
    try:
        zone = await lesson_allowance.allowance_zone(db, user)
        day = datetime.now(zone).date()
        version = trainer_billing_authority.version_at(agreement, day.isoformat())
        if (not version or version not in visible or version["payer_user_id"] != user["id"]
                or not version.get("source_hash") or version.get("accepted_source_hash") != version["source_hash"]
                or version.get("accepted_by") != user["id"]):
            return None
        projection = trainer_agreement_lifecycle.view(agreement, version["version"])
        status = agreement_lifecycle.state_on(trainer_agreement_lifecycle.SUBJECT, projection, day.isoformat())
        if status["state"] != agreement_lifecycle.ENDING_SOON or status["version"] != version["version"]:
            return None
        await trainer_agreement_changes.check_subject(db, user, version)
        review = {"version": version["version"], "ends_on": status["ends_on"]}
        try:
            review.update(await _remaining(db, user, agreement, version, day, zone, status["ends_on"]))
        except HTTPException as error:
            if error.status_code not in (403, 404, 409):
                raise
            pass
        except PyMongoError:
            pass
        # A concurrent agreement or authority change cannot release the earlier summary.
        fresh = await db.trainer_billing_agreements.find_one(
            barn_filter(user, {"id": agreement["id"], "revision": agreement["revision"], "status": "active"}),
            {"_id": 0, "versions.withdrawal_request_key": 0})
        if fresh != agreement:
            return None
        program = await trainer_billing_authority.program(db, user, agreement["program_id"])
        if program["trainer_user_id"] != agreement["trainer_user_id"]:
            return None
        await trainer_agreement_changes.check_subject(db, user, version)
        return review
    except HTTPException as error:
        if error.status_code not in (403, 404, 409):
            raise
    except (KeyError, TypeError, ValueError, OverflowError, PyMongoError):
        # Unreadable historical terms or an unavailable optional read provide no summary.
        pass
    return None
