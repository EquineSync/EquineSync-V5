"""R008-a: withdraw one unanswered trainer amendment in the existing agreement store."""
from datetime import datetime
import re

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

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


def may_offer(versions, actor):
    return any(unanswered(v) and v.get("reviewed_by") == actor
               and type(v.get("version")) is int and v["version"] > 1 and is_amendment(versions, v["version"])
               for v in versions)


async def reviewed_target(db, user, agreement_id, number, *, fence_guardian=False):
    from core import trainer_billing_authority as tba

    if not available():
        raise HTTPException(404, "Not found")
    agreement = await db[tba.AGREEMENTS].find_one(barn_filter(user, {
        "id": agreement_id, "trainer_user_id": user["id"], "status": "active",
    }), {"_id": 0})
    if not agreement:
        raise HTTPException(404, "Agreement unavailable")
    await tba.require_program_owner(db, user, agreement["program_id"])
    version = next((v for v in agreement["versions"] if v["version"] == number), None)
    if not version or version.get("reviewed_by") != user["id"]:
        raise HTTPException(409, "Reload the proposal you reviewed.")
    beneficiary = version["beneficiary"]
    await tba.subject(db, user, version["payer_user_id"], beneficiary["kind"], beneficiary["id"],
                      current_guardian=True, fence_guardian=fence_guardian)
    return agreement, version


async def withdraw(db, user, agreement_id, *, version, revision, request_id, confirmed):
    from core import trainer_billing_authority as tba
    from core.lesson_coverage_safety import _SessionDB, transaction
    from core.trainer_program_commands import authority_lock

    agreement, _ = await reviewed_target(db, user, agreement_id, version)
    if not confirmed:
        raise HTTPException(422, "Confirm withdrawal of this proposal.")
    key = tba.request_key(user, request_id)
    command = {"operation": OPERATION, "actor_id": user["id"], "barn_id": resolve_barn_id(user),
               "program_id": agreement["program_id"], "agreement_id": agreement_id,
               "revision": revision, "version": version, "request_id": request_id}
    prior = await db[tba.RECEIPTS].find_one({"_id": key}, {"_id": 0})
    if prior:
        if any(prior.get(k) != value for k, value in command.items()):
            raise HTTPException(409, "This request was used for a different agreement action.")
        return await tba.receipt(db, user, request_id, operation=OPERATION)

    async def decide(session):
        store = _SessionDB(db, session)
        row, target = await reviewed_target(store, user, agreement_id, version, fence_guardian=True)
        if row["revision"] != revision or row["program_id"] != command["program_id"]:
            raise HTTPException(409, "Agreement changed. Reload the reviewed proposal.")
        if version == 1 or not is_amendment(row["versions"], version):
            raise HTTPException(409, "Only an unanswered amendment can be withdrawn.")
        if not unanswered(target):
            raise HTTPException(409, "This proposal is no longer pending.")
        current = tba.current_terms(row)
        if current and (current["payer_user_id"] != target["payer_user_id"]
                        or current["beneficiary"] != target["beneficiary"]):
            # The governing comparison can have a different subject from the proposed terms.
            beneficiary = current["beneficiary"]
            try:
                await tba.subject(store, user, current["payer_user_id"], beneficiary["kind"], beneficiary["id"],
                                  current_guardian=True, fence_guardian=True)
            except HTTPException as error:
                if error.status_code not in (403, 404, 409):
                    raise
                raise HTTPException(409, "The current terms are unavailable. Reload the agreement.") from None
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
        released = await store[tba.PROGRAMS].update_one(barn_filter(user, {
            "id": row["program_id"], "trainer_user_id": user["id"], "status": "active",
            "authority_command.id": claim_id, "authority_command.action": OPERATION,
            "authority_command.actor_id": user["id"], "authority_command.request_id": request_id,
        }), {"$set": {"authority_command": None}})
        if released.matched_count != 1:
            raise HTTPException(409, "The program command changed. Reload the agreement.")
        return {**result, "effect_ready": False}

    # The existing acceptance/revocation lock and agreement_write's coverage transaction.
    # Commit the decision, its receipt and the release of this exact claim together.
    async with authority_lock(db, user, agreement["program_id"], action=OPERATION, request_id=request_id) as claim_id:
        return await transaction(db, user, user["id"], decide)
