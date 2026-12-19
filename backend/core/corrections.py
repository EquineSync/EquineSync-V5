"""core/corrections.py — the common correction record (FF-43-R004 PR 2; the lead's answers on #1672).

One append-only row per correction in ``correction_records``, whatever was corrected: the kind, the record, the fields
that changed, their values before and after where the kind already keeps them, the reason, the signed-in operator and
exactly what allowed it. Each kind keeps its own history for its own screens; this record is what can be read across
kinds. Nothing calls it yet: PR 3 moves each kind onto it behind that kind's own switch, and a kind writes here only
when both that switch and ``IDENTITY_FEATURES=audit_context`` are on. With ``audit_context`` off, :func:`record`
reads, checks and writes nothing.

What a record holds, by kind:

- ``dose``, ``expense`` and ``care_task_outcome`` copy the values before and after, as their own histories do.
- ``message`` names versions in the message's own ``correction_versions`` (``before: {version: n}``, ``after:
  {version: n + 1}``), never the text: one copy of a message keeps every message rule in one place.
- ``birthdate`` and ``barn_age`` keep field names only (``before`` and ``after`` are null), so a minor's date of birth
  is stored once. Their values stay in the audit rows' metadata.

A reason is required, except for a message, whose author may leave it out today. The operator comes from the
signed-in user, and the authority and the person acted for are checked as an audit context is (core.audit,
FF-43-R004 PR 1). A record that doesn't validate is refused before anything is written.

Where the rows go: each kind's own history decides, and today none of those is in the account export and none is
changed by an account's deletion or any clean-up (the lead, point 2; tests/test_correction_records.py,
test_account_export_scope.py and test_deletion_preview.py). So no export section reads this collection, and no
deletion or retention pass names it.
"""
from __future__ import annotations

import copy
import math
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError

from core import audit
from core.logging_config import audit_correlation_var

COLLECTION = "correction_records"

KINDS = frozenset({"dose", "expense", "message", "care_task_outcome", "birthdate", "barn_age"})
VALUE_KINDS = frozenset({"dose", "expense", "care_task_outcome"})
VERSION_KINDS = frozenset({"message"})
NAME_ONLY_KINDS = frozenset({"birthdate", "barn_age"})
# The kinds that may leave the reason out: a message's author may today (core/message_corrections.py).
REASON_OPTIONAL_KINDS = frozenset({"message"})
# The longest reason any kind accepts today (a care-task outcome's, core/care_task_outcomes.CorrectionIn).
MAX_REASON = 1000
# How deeply a copied value may nest.
MAX_DEPTH = 10
# The same limits an audit context's references keep (core.audit), so an audit row can always name a record.
_MAX_TEXT = audit._MAX_STR
_MAX_FIELDS = audit._MAX_LIST
_WHOLE_NUMBERS = audit._VERSION_RANGE
_TARGET_KEYS = frozenset({"resource_type", "id", "barn_id"})


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """The store's switch is the audit context's (the lead, point 5)."""
    return audit.context_enabled(env)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _plain(value: Any, depth: int = 0) -> bool:
    """Data a record can store and an API can send back unchanged: JSON's types, whole numbers that fit in 64 bits,
    finite numbers, and keys that are text not starting with ``$``."""
    if depth > MAX_DEPTH:
        return False
    if value is None or isinstance(value, (bool, str)):
        return True
    if isinstance(value, int):
        return value in _WHOLE_NUMBERS
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_plain(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and not key.startswith("$") and _plain(item, depth + 1)
                   for key, item in value.items())
    return False


def _version(side: Any) -> Optional[int]:
    if isinstance(side, dict) and set(side) == {"version"}:
        number = side["version"]
        if isinstance(number, int) and not isinstance(number, bool) and number >= 1 and number in _WHOLE_NUMBERS:
            return number
    return None


def _target_problem(target: Any) -> Optional[str]:
    if not (isinstance(target, dict) and set(target) <= _TARGET_KEYS and _text(target.get("resource_type"))
            and _text(target.get("id")) and (target.get("barn_id") is None or _text(target.get("barn_id")))):
        return "target: needs resource_type and id as text, and barn_id as text or null"
    if any(len(target[key]) > _MAX_TEXT for key in _TARGET_KEYS if target.get(key) is not None):
        return f"target: each part must be at most {_MAX_TEXT} characters"
    return None


def _fields_problem(fields: Any) -> Optional[str]:
    if not (isinstance(fields, list) and 1 <= len(fields) <= _MAX_FIELDS and all(_text(name) for name in fields)
            and len(set(fields)) == len(fields)):
        return f"fields: needs a list of distinct names, from 1 to {_MAX_FIELDS}"
    if any(len(name) > _MAX_TEXT for name in fields):
        return f"fields: a name must be at most {_MAX_TEXT} characters"
    return None


def _values_problem(kind: str, fields: List[str], before: Any, after: Any) -> Optional[str]:
    if kind in VALUE_KINDS:
        for side, values in (("before", before), ("after", after)):
            if not isinstance(values, dict) or set(values) != set(fields):
                return f"{side}: needs a value for exactly each field"
            if not _plain(values):
                return f"{side}: a value is not plain data"
        return None
    if kind in VERSION_KINDS:
        number = _version(before)
        if number is None:
            return "before: needs exactly version, a whole number from 1"
        if _version(after) != number + 1:
            return "after: needs exactly the next version"
        return None
    for side, values in (("before", before), ("after", after)):
        if values is not None:
            return f"{side}: must be null for this kind"
    return None


def _reason_problem(kind: str, reason: Any) -> Optional[str]:
    if reason is None:
        return None if kind in REASON_OPTIONAL_KINDS else "reason: missing"
    if not isinstance(reason, dict) or set(reason) != {"text"} or not _text(reason["text"]):
        return "reason: needs exactly text, as text"
    if len(reason["text"]) > MAX_REASON:
        return f"reason: at most {MAX_REASON} characters"
    return None


def _optional_text_problem(name: str, value: Any) -> Optional[str]:
    if value is not None and not (_text(value) and len(value) <= _MAX_TEXT):
        return f"{name}: must be text of at most {_MAX_TEXT} characters"
    return None


def problem(*, kind: Any, target: Any, fields: Any, before: Any, after: Any, reason: Any,
            user: Optional[Dict[str, Any]], authority: Any, on_behalf_of: Any = None, retry_key: Any = None,
            audit_action_id: Any = None) -> Optional[str]:
    """Why this correction can't be recorded, or None. The words name the part, never a value. A kind that can't write
    its change and its record in one transaction calls this before writing either (the lead, point 3)."""
    if not isinstance(kind, str) or kind not in KINDS:
        return "kind: unknown"
    found = _target_problem(target) or _fields_problem(fields)
    if found:
        return found
    found = _values_problem(kind, fields, before, after) or _reason_problem(kind, reason)
    if found:
        return found
    given = {"authority": authority, **({"on_behalf_of": on_behalf_of} if on_behalf_of is not None else {})}
    return (audit.context_problem(given, user) or _optional_text_problem("retry_key", retry_key)
            or _optional_text_problem("audit_action_id", audit_action_id))


class CorrectionRecordInvalid(HTTPException):
    """A correction's record didn't validate: refused before anything is written, like a fail-closed audit row."""

    def __init__(self, why: str):
        super().__init__(status_code=503, detail={
            "code": "correction_record_invalid", "why": why,
            "message": "The record of this correction was incomplete, so it was not stored."})
        self.why = why


class CorrectionRecordUnavailable(HTTPException):
    """The store did not take a correction's record."""

    def __init__(self):
        super().__init__(status_code=503, detail={
            "code": "correction_record_unavailable",
            "message": "The record of this correction could not be stored."})


def build(*, kind: str, target: Dict[str, Any], fields: List[str], before: Any, after: Any,
          reason: Optional[Dict[str, str]], user: Dict[str, Any], authority: Dict[str, str],
          on_behalf_of: Optional[Dict[str, str]] = None, retry_key: Optional[str] = None,
          audit_action_id: Optional[str] = None) -> Dict[str, Any]:
    """The row :func:`record` writes (pure). Raises :class:`CorrectionRecordInvalid` for one that doesn't validate. The
    row keeps its own copies of what it is given."""
    why = problem(kind=kind, target=target, fields=fields, before=before, after=after, reason=reason, user=user,
                  authority=authority, on_behalf_of=on_behalf_of, retry_key=retry_key,
                  audit_action_id=audit_action_id)
    if why:
        raise CorrectionRecordInvalid(why)
    operator = {"user_id": user["id"], "role": user.get("role"), "platform_role": user.get("platform_role")}
    if on_behalf_of is not None:
        operator["on_behalf_of"] = dict(on_behalf_of)
    return {
        "id": uuid.uuid4().hex,
        "kind": kind,
        "target": {"resource_type": target["resource_type"], "id": target["id"], "barn_id": target.get("barn_id")},
        "fields": list(fields),
        "before": copy.deepcopy(before),
        "after": copy.deepcopy(after),
        "reason": dict(reason) if reason is not None else None,
        "operator": operator,
        "authority": dict(authority),
        "at": _now().isoformat(),
        "correlation_id": audit_correlation_var.get() or None,
        "retry_key": retry_key,
        "audit_action_id": audit_action_id,
    }


async def record(db, *, kind: str, target: Dict[str, Any], fields: List[str], before: Any, after: Any,
                 reason: Optional[Dict[str, str]], user: Dict[str, Any], authority: Dict[str, str],
                 on_behalf_of: Optional[Dict[str, str]] = None, retry_key: Optional[str] = None,
                 audit_action_id: Optional[str] = None, session: Any = None) -> Optional[Dict[str, Any]]:
    """Append one correction's record and return it; None, with nothing read, checked or written, while
    ``audit_context`` is off.

    A record that doesn't validate raises :class:`CorrectionRecordInvalid` before the store is touched; a store that
    doesn't take it raises :class:`CorrectionRecordUnavailable`. A retry with the same ``retry_key`` for the same kind
    and record writes nothing and returns the first row. With ``session``, the row is written in that transaction, and
    a repeated retry key is raised as the store's ``DuplicateKeyError``: the server has already ended the transaction,
    so the caller settles it."""
    if not enabled():
        return None
    row = build(kind=kind, target=target, fields=fields, before=before, after=after, reason=reason, user=user,
                authority=authority, on_behalf_of=on_behalf_of, retry_key=retry_key, audit_action_id=audit_action_id)
    rows = db[COLLECTION]
    try:
        await rows.insert_one(dict(row), session=session)
        return row
    except DuplicateKeyError:
        if session is not None:
            raise
        if retry_key is None:
            raise CorrectionRecordUnavailable() from None
        try:
            first = await rows.find_one({"kind": kind, "target.id": target["id"], "retry_key": retry_key}, {"_id": 0})
        except PyMongoError:
            raise CorrectionRecordUnavailable() from None
        if first is None:
            raise CorrectionRecordUnavailable() from None
        return first
    except PyMongoError:
        raise CorrectionRecordUnavailable() from None


def audit_reference(row: Dict[str, Any]) -> Dict[str, Any]:
    """How an audit row's context names a correction's record (core.audit ``before``/``after``)."""
    return {"resource_type": "correction_record", "id": row["id"], "fields": list(row["fields"])}


async def ensure_indexes(db) -> None:
    """A retry of one correction writes one row: unique on (kind, target.id, retry_key), only where there is a retry
    key, so two corrections of a kind with none (a dose) are two rows (the lead's correction to the index)."""
    rows = db[COLLECTION]
    await rows.create_index("id", unique=True, name="correction_id")
    await rows.create_index([("kind", 1), ("target.id", 1), ("retry_key", 1)], unique=True,
                            name="correction_retry_key", partialFilterExpression={"retry_key": {"$type": "string"}})
