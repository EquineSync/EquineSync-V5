"""R008-a: withdraw one unanswered trainer amendment in the existing agreement store."""
from datetime import datetime
import re

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError

from core import agreement_lifecycle, training_features
from core.tenancy import barn_filter, resolve_barn_id

OPERATION = "withdraw_proposal"
ACCEPTANCE_FIELDS = ("accepted_by", "accepted_source_hash", "accepted_pricing_disclosure_hash")


def available():
    return training_features.enabled(training_features.AGREEMENT_CHANGES)


def recorded_withdrawal(agreement, version):
    """Only our terminal decision is readable as a non-accepted amendment by coverage readers."""
    key = version.get("withdrawal_request_key")
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
        return False
    try:
        decided_at = datetime.fromisoformat(version["responded_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return (version.get("status") == "withdrawn" and type(version.get("version")) is int
            and version["version"] > 1 and decided_at.tzinfo is not None and bool(version.get("reviewed_by"))
            and version["reviewed_by"] == version.get("responded_by") == agreement.get("trainer_user_id")
            and not any(version.get(k) for k in ACCEPTANCE_FIELDS))


def unanswered(version):
    return (version.get("status") == "pending"
            and not any(version.get(k) for k in (*ACCEPTANCE_FIELDS, "responded_by", "responded_at")))


def is_amendment(versions, number):
    return any(v.get("status") == "accepted" and type(v.get("version")) is int and v["version"] < number
               for v in versions)


def comparison_terms(agreement, number, today):
    """Use the lifecycle predecessor for this proposal, including an already accepted renewal."""
    try:
        versions = [{"number": v["version"], "effective_from": v["effective_from"], "ends_on": v.get("effective_through"),
                     "status": agreement_lifecycle.PROPOSED if v["status"] == "pending" else v["status"],
                     "terms_hash": v["source_hash"]} for v in agreement["versions"]]
        compared = agreement_lifecycle.compare({"versions": versions}, number, today=today)
        return next((v for v in agreement["versions"] if v["version"] == compared["current_number"]), None)
    except (KeyError, ValueError, TypeError, OverflowError):
        raise HTTPException(409, "The agreement comparison needs review.") from None


async def check_subject(db, user, version, *, fence_authority=False):
    from core import trainer_billing_authority as tba
    beneficiary = version["beneficiary"]
    await tba.subject(db, user, version["payer_user_id"], beneficiary["kind"], beneficiary["id"],
                      current_guardian=True, fence_authority=fence_authority)


async def check_comparison_subject(db, user, target, comparison, *, fence_authority=False):
    if comparison and (comparison["payer_user_id"] != target["payer_user_id"]
                       or comparison["beneficiary"] != target["beneficiary"]):
        await check_subject(db, user, comparison, fence_authority=fence_authority)


async def _booked_lesson_count(db, user, agreement, target):
    from core import lesson_allowance, lesson_coverage_safety, lesson_outcome, own_lessons

    beneficiary = target["beneficiary"]
    if not lesson_allowance.on() or beneficiary["kind"] not in lesson_allowance.COUNTED_KINDS:
        return None
    rider_key = "id" if beneficiary["kind"] == "rider" else "student_profile_id"

    async def authorized_riders():
        return {r["id"]: r.get("student_profile_id") for r in await own_lessons.visible_riders(db, user)
                if r.get(rider_key) == beneficiary["id"]}

    riders = await authorized_riders()
    if not riders:
        return None
    if target["allowance_period"] == "not_included" or target["allowance_count"] == 0:
        return 0

    trainer = agreement["trainer_user_id"]
    query = barn_filter(user, {
        "rider_id": {"$in": list(riders)}, "deleted_at": None,
        "$or": [{"trainer_id": trainer},
                {"trainer_id": {"$in": [None, ""]}, "trainer_user_id": trainer}],
    })
    fields = ("id", "rider_id", "student_profile_id", "start_time", "status", "cancelled", "completed",
              "group_opening_id", "group_date", "substitution_state", "substitute_rider_id",
              "substitute_trainer_id", "substitute_horse_id")
    zone = await lesson_allowance.allowance_zone(db, user)
    counted = set()
    async for lesson in db.lessons.find(query, {key: 1 for key in fields}):
        if lesson_outcome.booking(lesson) != "scheduled" or lesson.get("status") == "completed":
            continue
        day = lesson_allowance.lesson_day(lesson.get("start_time"), zone)
        if day is None:
            return None
        local_date = day.isoformat()
        end = target.get("effective_through")
        if local_date < target["effective_from"] or (end and local_date > end):
            continue
        if lesson_allowance.is_group(lesson):
            rate = target.get("group_lesson_quarters")
            if rate is None:
                continue
            if type(rate) is not int or rate not in (1, 2):
                return None
        rider_id = lesson.get("rider_id")
        if (not isinstance(rider_id, str) or rider_id not in riders or lesson_coverage_safety.parties_review(lesson)
                or not isinstance(lesson.get("id"), str) or not lesson["id"]
                or lesson.get("student_profile_id") not in (None, "", riders[rider_id])):
            return None
        counted.add(lesson["id"])

    # Use the same post-read visibility fence as the ordinary family schedule.
    return len(counted) if await authorized_riders() == riders else None


async def payer_comparison(db, user, agreement, visible, today):
    """Only join terms that the pending version's payer can currently read on both sides."""
    pending = [v for v in visible if v["payer_user_id"] == user["id"] and unanswered(v)]
    if len(pending) != 1:
        return None
    target = pending[0]
    if not is_amendment(visible, target["version"]):
        return None
    try:
        current = comparison_terms(agreement, target["version"], today)
        if not current or current["payer_user_id"] != user["id"] or current not in visible:
            return None
        await check_subject(db, user, target)
        await check_comparison_subject(db, user, target, current)
    except HTTPException as error:
        if error.status_code not in (403, 404, 409):
            raise
        return None

    from core import trainer_agreement_lifecycle
    pair = trainer_agreement_lifecycle.view({**agreement, "versions": [current, target]}, target["version"])
    compared = agreement_lifecycle.compare(pair, target["version"], today=today)

    def side(stored, projected):
        return {"version": projected["number"], "effective_from": projected["effective_from"],
                "effective_through": projected["ends_on"], "terms": projected["terms"],
                "pricing_disclosure": stored.get("pricing_disclosure")}

    old, new = pair["versions"]
    result = {"current": side(current, old), "proposed": side(target, new),
              "changed_terms": {k: v for k, v in compared["changed"].items() if k in old["terms"] or k in new["terms"]}}
    try:
        count = await _booked_lesson_count(db, user, agreement, target)
    except HTTPException as error:
        if error.status_code not in (403, 404, 409):
            raise
        count = None
    except PyMongoError:
        # A failed optional schedule read cannot establish a zero count.
        count = None
    if count is not None:
        result["booked_lesson_count"] = count
    return result


async def offer(db, user, agreement, visible, today):
    pending = [v for v in agreement["versions"] if v.get("status") == "pending"]
    if len(pending) != 1:
        return {}
    target = pending[0]
    if (target not in visible or not unanswered(target) or target.get("reviewed_by") != user["id"]
            or type(target.get("version")) is not int or not is_amendment(visible, target["version"])):
        return {}
    try:
        comparison = comparison_terms(agreement, target["version"], today)
        if comparison and comparison not in visible:
            return {}
        await check_subject(db, user, target)
        await check_comparison_subject(db, user, target, comparison)
    except HTTPException as error:
        if error.status_code not in (403, 404, 409):
            raise
        return {}
    return {"can_withdraw_proposal": True, "current_version": comparison["version"] if comparison else None}


async def reviewed_target(db, user, agreement_id, number, *, fence_authority=False):
    from core import trainer_billing_authority as tba

    if not available():
        raise HTTPException(404, "Not found")
    agreement = await db[tba.AGREEMENTS].find_one(barn_filter(user, {
        "id": agreement_id, "trainer_user_id": user["id"], "status": "active",
    }), {"_id": 0})
    if not agreement:
        raise HTTPException(404, "Agreement unavailable")
    await tba.require_program_owner(db, user, agreement["program_id"], fence_authority=fence_authority)
    version = next((v for v in agreement["versions"] if v["version"] == number), None)
    if not version or version.get("reviewed_by") != user["id"]:
        raise HTTPException(409, "Reload the proposal you reviewed.")
    await check_subject(db, user, version, fence_authority=fence_authority)
    return agreement, version


async def withdraw(db, user, agreement_id, *, version, revision, comparison_version, request_id, confirmed):
    from core import trainer_billing_authority as tba
    from core.lesson_coverage_safety import _SessionDB, transaction

    agreement, _ = await reviewed_target(db, user, agreement_id, version)
    if not confirmed:
        raise HTTPException(422, "Confirm withdrawal of this proposal.")
    key = tba.request_key(user, request_id)
    command = {"operation": OPERATION, "actor_id": user["id"], "barn_id": resolve_barn_id(user),
               "program_id": agreement["program_id"], "agreement_id": agreement_id,
               "revision": revision, "version": version, "comparison_version": comparison_version, "request_id": request_id}
    prior = await db[tba.RECEIPTS].find_one({"_id": key}, {"_id": 0})
    if prior:
        if any(k not in prior or prior[k] != value for k, value in command.items()):
            raise HTTPException(409, "This request was used for a different agreement action.")
        return await tba.receipt(db, user, request_id, operation=OPERATION)

    async def decide(session):
        store = _SessionDB(db, session)
        row, target = await reviewed_target(store, user, agreement_id, version, fence_authority=True)
        if row["revision"] != revision or row["program_id"] != command["program_id"]:
            raise HTTPException(409, "Agreement changed. Reload the reviewed proposal.")
        if version == 1 or not is_amendment(row["versions"], version):
            raise HTTPException(409, "Only an unanswered amendment can be withdrawn.")
        if not unanswered(target):
            raise HTTPException(409, "This proposal is no longer pending.")
        comparison = comparison_terms(row, version, tba.date.today().isoformat())
        if comparison_version != (comparison["version"] if comparison else None):
            raise HTTPException(409, "The agreement comparison changed. Review the proposal again.")
        try:
            await check_comparison_subject(store, user, target, comparison, fence_authority=True)
        except HTTPException as error:
            if error.status_code not in (403, 404, 409):
                raise
            raise HTTPException(409, "The comparison is unavailable. Reload the agreement.") from None
        # Both writes to the ordinary program claim live in this transaction. An aborted
        # withdrawal cannot leave a claim and a concurrent ordinary claim cannot be cleared.
        program_scope = barn_filter(user, {"id": row["program_id"], "trainer_user_id": user["id"], "status": "active"})
        claim = {"id": key, "action": OPERATION, "actor_id": user["id"], "request_id": request_id}
        acquired = await store[tba.PROGRAMS].update_one({**program_scope, "authority_command": None},
                                                       {"$set": {"authority_command": claim}})
        if acquired.matched_count != 1:
            raise HTTPException(409, "The program has another command. Reload the agreement.")
        # The lifecycle library calls a pending trainer version "proposed".
        item = {"number": version, "proposed_by": target["reviewed_by"], "status": agreement_lifecycle.PROPOSED}
        decided, = agreement_lifecycle.withdraw({"versions": [item]}, version, by=user["id"])["versions"]
        match = {"version": version, "status": "pending", "reviewed_by": user["id"]}
        saved = await store[tba.AGREEMENTS].update_one(
            barn_filter(user, {"id": agreement_id, "program_id": row["program_id"], "status": "active",
                               "revision": revision, "versions": {"$elemMatch": match}}),
            {"$set": {"versions.$.status": decided["status"], "versions.$.responded_by": decided["decided_by"],
                      "versions.$.responded_at": decided["decided_at"], "versions.$.withdrawal_request_key": key},
             "$inc": {"revision": 1}})
        if saved.modified_count != 1:
            raise HTTPException(409, "Agreement changed. Reload before withdrawing.")
        result = {**command, "state": "complete", "created_at": decided["decided_at"]}
        try:
            await store[tba.RECEIPTS].insert_one({"_id": key, **result})
        except DuplicateKeyError:
            raise HTTPException(409, "This request was already used. Check its saved receipt.") from None
        released = await store[tba.PROGRAMS].update_one({**program_scope, "authority_command": claim},
                                                       {"$set": {"authority_command": None}})
        if released.matched_count != 1:
            raise HTTPException(409, "The program command changed. Reload the agreement.")
        return {**result, "effect_ready": False}

    return await transaction(db, user, user["id"], decide)
