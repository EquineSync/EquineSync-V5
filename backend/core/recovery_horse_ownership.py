"""Dormant private HLC input validation; no current key-release binding yet.

Care owns the central import/tuple registration. Even if registered early, this
module refuses authorization before DB access: historic participation, restored
form fields and matching operation IDs are not current proof-read permission.
"""
import json
import re

from fastapi import HTTPException

ADAPTER = "horse_ownership_completion"
# Opt into Care's exact four-field marker for this adapter only.
# Selectors do not authorize recovery or release a snapshot/key.
ORIGINAL_SCOPE_ADAPTERS = frozenset({ADAPTER})
FIELDS = {ADAPTER: {"form", "baseVersion", "pendingCreate"}}
FORM_FIELDS = {ADAPTER: {"reason", "toOwnerId", "effectiveDate"}}
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
MAX_PAYLOAD_BYTES = 8192


def _invalid():
    raise HTTPException(422, {"code": "recovery_schema_invalid",
                              "message": "Invalid private ownership input."})


def validate_payload(adapter, payload, context=None):
    """Validate original input only; never synthesize intent or restore consent."""
    if adapter != ADAPTER or type(payload) is not dict or set(payload) - FIELDS[ADAPTER]:
        _invalid()
    try:
        encoded = json.dumps(payload, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError, OverflowError, RecursionError):
        _invalid()
    if len(encoded.encode()) > MAX_PAYLOAD_BYTES:
        _invalid()
    form = payload.get("form", {})
    if type(form) is not dict or set(form) - FORM_FIELDS[ADAPTER]:
        _invalid()
    for field, value in form.items():
        if type(value) is not str or len(value) > (2000 if field == "reason" else 256):
            _invalid()
    base_version = payload.get("baseVersion")
    if type(base_version) is not str or not _DIGEST.fullmatch(base_version):
        _invalid()
    pending = payload.get("pendingCreate")
    if pending is not None:
        if type(pending) is not dict or set(pending) != {"request_id", "action", "state", "original_scope"}:
            _invalid()
        if (type(pending["request_id"]) is not str
                or not _REQUEST_ID.fullmatch(pending["request_id"])
                or type(pending["action"]) is not str
                or pending["action"] not in {"accept", "complete"}
                or pending["state"] != "unknown"):
            _invalid()
        if pending["action"] == "accept" and set(form) - {"reason"}:
            _invalid()
    if context is not None:
        if type(context) is not dict or context.get("adapter") != ADAPTER:
            _invalid()
        for name in ("subject_id", "record_id", "source_version"):
            value = context.get(name)
            if type(value) is not str or not value.strip() or len(value) > (128 if name == "source_version" else 256):
                _invalid()
        if pending and pending["action"] == "complete" and context["record_id"] != "new":
            _invalid()
    if pending is not None:
        # This adapter opts into P0's original-scope protocol. Old markers are
        # preserved in storage but cannot be reinterpreted using current scope.
        # These are selectors only; authorization below remains closed.
        scope = pending["original_scope"]
        if (type(scope) is not dict or set(scope) != {"actor_id", "barn_id"}
                or any(type(v) is not str or not v.strip() or len(v) > 256 for v in scope.values())):
            _invalid()
    # Do not mutate payload, reset an unknown marker, infer completion, or claim
    # that an opaque source_version is a certified current-source witness.


async def authorize(db, user, context):
    raise HTTPException(503, {"code": "ownership_recovery_unbound",
                              "message": "Current ownership recovery access is not yet bound."})
