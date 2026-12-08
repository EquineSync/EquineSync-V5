"""Explicit soft removal of one confirmed, bound message file (FF-31-R011)."""
from __future__ import annotations

from uuid import uuid4

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictStr
from pymongo import ReturnDocument

from core import barn_scope
from core.communication_commands import require_active
from core.message_recipients import current_facility_memberships
from core.minor_communication import with_minor_reader
from core.retention import SOFT_DELETE_RECOVERY_DAYS, _current_attachment_removal

# Evaluated by Mongo inside the conditional write, including the deadline check.
DATABASE_NOW = "$$NOW"


class RemoveAttachment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: StrictStr = Field(pattern=r"^[A-Za-z0-9_-]{6,128}$")
    previous_generation: StrictStr | None = Field(max_length=64)


class RestoreAttachment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    generation: StrictStr = Field(min_length=1, max_length=64)


def unavailable():
    return HTTPException(404, "Attachment not found", headers={"Cache-Control": "no-store, private"})


def changed():
    return HTTPException(409, "This attachment cannot make that change. Check its current removal receipt.")


async def one(collection, query):
    rows = await collection.find(query).to_list(2)
    if len(rows) != 1:
        raise unavailable()
    return rows[0]


async def authorized_file(db, user, message_id, attachment_id):
    barn = user["barn_id"]
    person = await one(db.users, {"id": user["id"]})
    require_active(person)
    memberships = await current_facility_memberships(db, person, barn)
    if (person.get("role_status", "active") != "active"
            or len(memberships) != 1 or memberships[0].get("role") != user.get("role")):
        raise unavailable()
    facility = await one(db.barns, {"id": barn})
    if str(facility.get("status") or "active").lower() != "active":
        raise unavailable()
    message = await one(db.messages, {"id": message_id, "barn_id": barn})
    row = await one(db.message_attachments, {"id": attachment_id, "barn_id": barn})
    refs = message.get("attachments")
    if (row.get("uploader_user_id") != user["id"] or row.get("status") != "uploaded"
            or row.get("message_id") != message_id
            or not isinstance(refs, list)
            or sum(isinstance(ref, dict) and ref.get("id") == attachment_id for ref in refs) != 1
            or message.get("deleted_at") or message.get("status") in ("draft", "discarded", "deleted")
            or not barn_scope.message_visible_to(await with_minor_reader(db, user), message)):
        raise unavailable()
    from core import participant_inbox, participant_replies
    from core.provider_access import is_provider_user, provider_grants
    if is_provider_user(user):
        grants = await provider_grants(db, user)
        if not any(grant.get("barn_id") == barn and
                   (not message.get("horse_id") or grant.get("horse_id") == message["horse_id"]) for grant in grants):
            raise unavailable()
    if message.get("participant_reply_v1"):
        # Check root, reply and membership without returning a hidden attachment.
        await participant_replies.authorize_asset_read(db, user, message, row, scan_filter=False)
    elif user.get("role") in participant_inbox.PARTICIPANT_ROLES:
        context = await participant_inbox.current_context(db, user)
        if context is None:
            raise unavailable()
        await participant_inbox.authorize_row(db, user, context, message)
    return row


def commit_time():
    return {"$dateToString": {"date": DATABASE_NOW, "format": "%Y-%m-%dT%H:%M:%S.%L+00:00", "timezone": "UTC"}}


def restore_receipt(row):
    stored = row["retention_restore"]
    return {"generation": row["removal_generation"], "restored_at": stored["restored_at"]}


async def transition(db, user, message_id, attachment_id, command):
    # A conditional write can lose to an identical concurrent request. Re-read
    # authority and the committed receipt once, without issuing a second write.
    for attempt in range(2):
        row = await authorized_file(db, user, message_id, attachment_id)
        generation = row.get("removal_generation")
        current = row.get("retention_removal")
        restored = row.get("retention_restore")
        match = {key: row[key] for key in ("_id", "id", "barn_id", "status", "message_id", "uploader_user_id")}
        match["removal_generation"] = generation if generation is not None else {"$exists": False}
        if (restored is not None and not isinstance(restored, dict)) or (
                current is not None and _current_attachment_removal(row) is None):
            raise changed()
        if isinstance(command, RemoveAttachment):
            prior = current if current is not None else (restored or {}).get("removal")
            if isinstance(prior, dict) and prior.get("request_id") == command.request_id:
                if prior.get("previous_generation") == command.previous_generation and prior.get("generation") == generation:
                    return prior
                raise changed()
            if ("retention_removal" in row or generation != command.previous_generation
                    or (generation is not None and not restored)):
                raise changed()
            match["retention_removal"] = {"$exists": False}
            fresh = str(uuid4())
            update = [{"$set": {"removal_generation": fresh, "retention_removal": {
                "generation": fresh, "request_id": command.request_id, "previous_generation": generation,
                "removed_at": commit_time()}}}, {"$unset": "retention_restore"}]
        else:
            if generation != command.generation:
                raise changed()
            if ("retention_removal" not in row and isinstance(restored, dict)
                    and isinstance(restored.get("removal"), dict) and restored["removal"].get("generation") == generation):
                return restore_receipt(row)
            removed_at = _current_attachment_removal(row)
            if removed_at is None:
                raise changed()
            match["retention_removal"] = current
            # Check both ends against Mongo's clock in the update, even if a
            # request waited for a lock or crossed midnight after admission.
            match["$expr"] = {"$and": [{"$gte": [DATABASE_NOW, removed_at]}, {"$lt": [DATABASE_NOW, {
                "$dateAdd": {"startDate": removed_at, "unit": "day", "amount": SOFT_DELETE_RECOVERY_DAYS}}]}]}
            update = [{"$set": {"retention_restore": {"removal": "$retention_removal", "restored_at": commit_time()}}},
                      {"$unset": "retention_removal"}]
        if attempt:
            break
        committed = await db.message_attachments.find_one_and_update(match, update, return_document=ReturnDocument.AFTER)
        if committed is not None:
            return committed["retention_removal"] if isinstance(command, RemoveAttachment) else restore_receipt(committed)
    raise changed()


def register_routes(router, db, get_current_user):
    @router.post("/messages/{message_id}/attachments/{attachment_id}/remove")
    async def remove(message_id: str, attachment_id: str, body: RemoveAttachment, user=Depends(get_current_user)):
        return await transition(db, user, message_id, attachment_id, body)

    @router.post("/messages/{message_id}/attachments/{attachment_id}/restore")
    async def restore(message_id: str, attachment_id: str, body: RestoreAttachment, user=Depends(get_current_user)):
        return await transition(db, user, message_id, attachment_id, body)
