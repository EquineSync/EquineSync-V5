"""Private selection/review recovery; never retain a transient approval."""
from fastapi import HTTPException

FIELDS = {"ai_care_handoff": {"form", "baseVersion", "pendingCreate"}}
FORM_FIELDS = {"ai_care_handoff": {"reviewedOutputVersion"}}


async def authorize(db, user, context):
    from core.ai_care_handoffs import authorize_recovery
    await authorize_recovery(db, user, context)


def validate_payload(adapter, payload, context=None):
    from core.input_recovery import _object
    _object(payload, FIELDS[adapter])
    _object(payload.get("form", {}), FORM_FIELDS[adapter])
    for value in (payload.get("baseVersion"), payload.get("form", {}).get("reviewedOutputVersion")):
        if value is not None and (not isinstance(value, str) or len(value) > 128):
            raise HTTPException(422, "Invalid care review version.")
    pending = payload.get("pendingCreate")
    if pending is not None:
        _object(pending, {"request_id", "action", "state"})
        if pending.get("action") != "record" or pending.get("state") not in {"unknown", "pending"} or not isinstance(pending.get("request_id"), str) or not 6 <= len(pending["request_id"]) <= 128:
            raise HTTPException(422, "Invalid care action reference.")
