"""Unregistered private Facilities report input; current access stays unbound."""
import json
import re

from fastapi import HTTPException
from core import facility_issues

ADAPTER = facility_issues.ADAPTER
ORIGINAL_SCOPE_ADAPTERS = frozenset({ADAPTER})
FIELDS = {ADAPTER: {"form", "baseVersion", "pendingCreate"}}
FORM_FIELDS = {ADAPTER: set(facility_issues.INPUT_FIELDS)}
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
# Match input_recovery.MAX_BYTES/canonical without importing its application
# dependencies. Count UTF-8 bytes, not expanded ASCII escapes for Unicode.
MAX_PAYLOAD_BYTES = 256 * 1024


def _invalid():
    raise HTTPException(422, {"code": "recovery_schema_invalid",
                              "message": "Invalid private facility report input."})


def validate_payload(adapter, payload, context=None):
    if adapter != ADAPTER or type(payload) is not dict or set(payload) - FIELDS[ADAPTER]:
        _invalid()
    try:
        if len(json.dumps(payload, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode()) > MAX_PAYLOAD_BYTES:
            _invalid()
        facility_issues.validate_report(payload.get("form", {}), draft=True)
    except (ValueError, TypeError, OverflowError, RecursionError):
        _invalid()
    if not facility_issues._text(payload.get("baseVersion")):
        _invalid()
    if context is not None:
        if (type(context) is not dict or set(context) != {"adapter", "subject_id", "record_id", "source_version"}
                or context["adapter"] != ADAPTER or context["record_id"] != "new"
                or not facility_issues._text(context["source_version"], 128)
                or (context["subject_id"] is not None and
                    (type(context["subject_id"]) is not str or len(context["subject_id"]) > 256))):
            _invalid()
    pending = payload.get("pendingCreate")
    if pending is not None:
        if (type(pending) is not dict or set(pending) != {"request_id", "action", "state", "original_scope"}
                or type(pending["request_id"]) is not str or not _REQUEST_ID.fullmatch(pending["request_id"])
                or pending["action"] != facility_issues.ACTION or pending["state"] != "unknown"):
            _invalid()
        scope = pending["original_scope"]
        if (type(scope) is not dict or set(scope) != {"actor_id", "barn_id"}
                or any(not facility_issues._text(v) for v in scope.values())):
            _invalid()
    # Validate without rewriting input or dropping unknown operation markers.


async def authorize(db, user, context):
    # Validation is not key-release authority. No caller role/old receipt or
    # saved opaque handle can opt into a future current-authority binding.
    raise facility_issues.unbound()
