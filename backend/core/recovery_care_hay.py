"""The private draft of a new versioned hay instruction (FF-08-R010): the days and times typed, and the one save it waits on.

A held save keeps the actor and barn it was sent from, so its receipt is asked for where it was sent. Keeping a draft
grants nothing: the save checks the person again.
"""
import re

from fastapi import HTTPException

ADAPTER = "care_hay_assignment"   # core.care_instruction_versions.ADAPTER, the command the draft is for
ORIGINAL_SCOPE_ADAPTERS = frozenset({ADAPTER})
FIELDS = {ADAPTER: {"form", "baseVersion", "pendingCreate"}}
FORM_FIELDS = {ADAPTER: {"start", "end", "time", "before", "after"}}
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{6,128}")


def _refuse(status, message):
    raise HTTPException(status, {"code": "recovery_denied" if status != 422 else "recovery_schema_invalid",
                                 "message": message})


def validate_payload(adapter, payload, context=None):
    if any(type(value) is not str or len(value) > 32 for value in (payload.get("form") or {}).values()):
        _refuse(422, "Invalid hay instruction draft.")
    if payload.get("baseVersion") not in (None, "new"):
        _refuse(422, "Invalid hay instruction draft.")
    pending = payload.get("pendingCreate")
    if pending is not None and (pending.get("action") != "assign" or pending.get("state") != "unknown"
                                or type(pending.get("request_id")) is not str
                                or not _REQUEST_ID.fullmatch(pending["request_id"])
                                or "original_scope" not in pending):
        _refuse(422, "Invalid hay instruction save.")


async def authorize(db, user, context):
    """The people who may set an instruction, for a horse and meal of the barn they are in, while it is switched on."""
    from core import barn_scope, care_w1_activation as activation
    from core.horse_scope import horse_read_filter
    from core.tenancy import resolve_barn_id

    barn_scope.require_barn_lead(user, "Barn management or a trainer sets hay instructions")
    if not activation.switch_on():
        _refuse(404, "Hay instructions are not available here.")
    horse_id, meal_id = context.get("subject_id"), context.get("record_id")
    if not horse_id or not meal_id or context.get("source_version") != activation.SOURCE_VERSION:
        _refuse(422, "This draft is not of a hay instruction.")
    if not await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0, "id": 1}):
        _refuse(404, "Horse not found")
    if not await db.feed_templates.find_one({"id": meal_id, "barn_id": resolve_barn_id(user)}, {"_id": 0, "id": 1}):
        _refuse(404, "Meal not found")
