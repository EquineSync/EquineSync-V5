"""core/corrections.py — the common correction record (FF-43-R004 PR 2; the lead's answers on #1672).

One append-only row per correction in ``correction_records``, whatever was corrected: the kind, the record, the fields
that changed, their values before and after where the kind already keeps them, the reason, the signed-in operator and
exactly what allowed it. Each kind keeps its own history for its own screens; this record is what can be read across
kinds. PR 3 moves each kind onto it, a message first (PR 3b). A kind writes here only when both its own switch,
``IDENTITY_FEATURES=correction_record_<kind>``, and ``audit_context`` are on (the owner, 20 Dec, #1672). With either
off, :func:`record` and :func:`write` read, check and write nothing. A caller can :func:`build` a record first, name it
in its audit row (:func:`audit_reference`), then :func:`write` it, inside its own transaction where it has one.

What a record holds, by kind:

- ``dose``, ``expense`` and ``care_task_outcome`` copy the values before and after, as their own histories do.
- ``message`` names versions in the message's own ``correction_versions`` (``before: {version: n}``, ``after:
  {version: n + 1}``), never the text: one copy of a message keeps every message rule in one place.
- ``birthdate`` and ``barn_age`` keep field names only (``before`` and ``after`` are null), so a minor's date of birth
  is stored once. Their values stay in the audit rows' metadata.

One act is recorded under one kind, but two kinds may name one type of record: a medication task's completion
(``task_completion``) can carry an outcome correction (``care_task_outcome``, core/care_task_outcomes.py) and its void
(``dose``, dose C). A reader of what corrected a completion goes by the target, not the kind (the lead, #2165).

``audit_action_id`` names the audit row of the correction: for a kind with one audit row, that row's own id (a
message, a care-task outcome; an expense or a dose in the backlog's routes, its ``backlog_audit_events`` row); for a
kind written under ``core.audit.required_action`` (a barn age, a date of birth), the action id its intent and outcome
rows both carry (``metadata.action_id``).

A reason is required, except for a message, whose author may leave it out today. The operator comes from the
signed-in user, and the authority and the person acted for are checked as an audit context is (core.audit,
FF-43-R004 PR 1). A record that doesn't validate is refused before anything is written.

Where the rows go (the lead, point 2): as each kind's own history does. None of those is in the account export, and
an account's deletion changes none of them, so no export section reads this collection and no deletion pass names it
(tests/test_correction_records.py, test_account_export_scope.py and test_deletion_preview.py).

How long they are kept (the owner, 20 Dec, #1672): a record goes when the record it corrects goes, so its copied values
never outlive their source. Each kind corrects only its own types of record (``KIND_TARGETS``). Where a pass removes
rows of a type (``FOLLOWS``), it removes their records with :func:`forget`, before the rows, so a failure leaves the
rows for the next try: the retention job's purges (core/retention.py: soft-deleted rows, expenses after seven years,
archived dose records on the clinical schedule) and the deletion of a moved horse's medication logs at its old barn
(core/horse_moves.delete_retained). A legal hold that names a record, the person who made it or its barn keeps it in the
retention job, as a hold keeps every record it names. No pass in the app removes rows of the other types
(``KEPT_WITH``), so their records are kept with them (tests/test_correction_record_retention.py). The one other remover
is the sample-barn teardown script (scripts/sample_barn/teardown.py), which takes a whole sample barn, and with its
messages and task completions their records (by ``target.barn_id``; ``CORRECTED_TYPES`` there, widened as each kind
moves), and with its tagged riders and accounts theirs (by ``target.id``; ``TAGGED_TARGETS``, PR 3e). A message
correction writes its record (core/message_corrections.py, FF-43-R004 PR 3b), and so do a care-task outcome's
(core/care_task_outcomes.py, PR 3c), a rider's barn age, on the barn's route and support's rider route
(core/barn_age_corrections.py, PR 3d), an account's date of birth (core/birthdate_corrections.py, PR 3e), and an
expense's correction and a Health Care Logs dose record's correction or archive (routes/backlog.py, PR 3f), and a
medication task's dose void (task_engine.void_completion, dose C), whose record goes with its task completion as the
care-task outcome's does. A medication log's correction and void (routes/care.py) don't yet.
"""
from __future__ import annotations

import copy
import logging
import math
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

import bson
from bson.codec_options import DEFAULT_CODEC_OPTIONS
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError

from core import audit
from core.logging_config import audit_correlation_var

logger = logging.getLogger(__name__)

COLLECTION = "correction_records"

KINDS = frozenset({"dose", "expense", "message", "care_task_outcome", "birthdate", "barn_age"})
VALUE_KINDS = frozenset({"dose", "expense", "care_task_outcome"})
VERSION_KINDS = frozenset({"message"})
NAME_ONLY_KINDS = frozenset({"birthdate", "barn_age"})
# The kinds that may leave the reason out: a message's author may today (core/message_corrections.py).
REASON_OPTIONAL_KINDS = frozenset({"message"})
# The longest reason any kind accepts today (a care-task outcome's, core/care_task_outcomes.CorrectionIn).
MAX_REASON = 1000
# Each kind's own switch, an IDENTITY_FEATURES token (the owner, 20 Dec, #1672).
KIND_SWITCHES = {kind: f"correction_record_{kind}" for kind in KINDS}
# The types of record each kind corrects: a dose is a Health Care Logs record, a medication log or a medication task's
# completion; a care task's outcome is its completion.
KIND_TARGETS = {
    "dose": frozenset({"medication_administration_log", "medication_log", "task_completion"}),
    "expense": frozenset({"expense"}), "message": frozenset({"message"}),
    "care_task_outcome": frozenset({"task_completion"}), "birthdate": frozenset({"user"}),
    "barn_age": frozenset({"rider"}),
}
# Collection -> the type of record its rows are. A pass removes rows of these, and their records go with them.
FOLLOWS = {"expenses": "expense", "medication_administration_logs": "medication_administration_log",
           "medication_logs": "medication_log"}
# No pass in the app removes rows of these, so their records are kept (the sample-barn teardown takes a sample barn's).
KEPT_WITH = {"messages": "message", "task_completions": "task_completion", "users": "user", "riders": "rider"}
# MongoDB's largest document: a record over it is refused before anything is written.
MAX_RECORD_BYTES = 16 * 1024 * 1024
# The same limits an audit context's references keep (core.audit), so an audit row can always name a record.
_MAX_TEXT = audit._MAX_STR
_MAX_FIELDS = audit._MAX_LIST
_WHOLE_NUMBERS = audit._VERSION_RANGE
_TARGET_KEYS = frozenset({"resource_type", "id", "barn_id"})


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """The store's switch is the audit context's (the lead, point 5)."""
    return audit.context_enabled(env)


def _switched_off(kind: Any) -> bool:
    """A known kind whose own switch is off: it writes nothing and nothing of it is checked."""
    return isinstance(kind, str) and kind in KINDS and not kind_enabled(kind)


def kind_enabled(kind: Any, env: Optional[Mapping[str, str]] = None) -> bool:
    """Whether ``kind`` writes its records: its own switch and the store's both on."""
    if not isinstance(kind, str) or kind not in KIND_SWITCHES:
        return False
    raw = (env if env is not None else os.environ).get(audit.CONTEXT_ENV_VAR) or ""
    tokens = {part.strip().lower() for part in raw.split(",") if part.strip()}
    return audit.CONTEXT_FEATURE in tokens and KIND_SWITCHES[kind] in tokens


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


# What BSON raises for a value it can't encode: an object it doesn't know or a key with a NUL or that isn't text
# (InvalidDocument), a whole number past 64 bits (OverflowError), text that isn't valid UTF-8, such as a lone
# surrogate (UnicodeEncodeError, a ValueError), nesting deeper than Python goes (RecursionError).
_UNSTORABLE = (bson.errors.InvalidDocument, OverflowError, RecursionError, TypeError, ValueError)


def _storable(value: Any) -> bool:
    """Whether the store can hold ``value``. ``before`` is copied from a kind's own stored record, so anything that
    store can hold is accepted (NaN, a date, bytes): refusing it would refuse the very correction that repairs it."""
    try:
        bson.encode({"value": value})
    except _UNSTORABLE:
        return False
    return True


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
            if not _storable(values):
                return f"{side}: a value can't be stored"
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
    if target["resource_type"] not in KIND_TARGETS[kind]:
        return "target: not a type of record this kind corrects"
    found = _values_problem(kind, fields, before, after) or _reason_problem(kind, reason)
    if found:
        return found
    given = {"authority": authority, **({"on_behalf_of": on_behalf_of} if on_behalf_of is not None else {})}
    found = (audit.context_problem(given, user) or _optional_text_problem("retry_key", retry_key)
             or _optional_text_problem("audit_action_id", audit_action_id))
    if found:
        return found
    operator = _operator(user, on_behalf_of)
    for part, value in (("target", target), ("fields", fields), ("reason", reason), ("authority", authority),
                        ("on_behalf_of", on_behalf_of), ("retry_key", retry_key),
                        ("audit_action_id", audit_action_id), ("operator", operator)):
        if not _storable(value):
            return f"{part}: a value can't be stored"
    # The id and the time are as long here as in the row build() makes, and the store adds an _id as it inserts.
    candidate = _row(kind, target, fields, before, after, reason, operator, authority, retry_key, audit_action_id,
                     row_id="0" * 32, at="0" * 32)
    if len(bson.encode({"_id": bson.ObjectId(), **candidate})) > MAX_RECORD_BYTES:
        return "the record is too large to store"
    return None


def _operator(user: Dict[str, Any], on_behalf_of: Optional[Dict[str, str]]) -> Dict[str, Any]:
    operator = {"user_id": user["id"], "role": user.get("role"), "platform_role": user.get("platform_role")}
    if on_behalf_of is not None:
        operator["on_behalf_of"] = dict(on_behalf_of)
    return operator


def _row(kind, target, fields, before, after, reason, operator, authority, retry_key, audit_action_id, *,
         row_id: str, at: str) -> Dict[str, Any]:
    return {
        "id": row_id,
        "kind": kind,
        "target": {"resource_type": target["resource_type"], "id": target["id"], "barn_id": target.get("barn_id")},
        "fields": list(fields),
        "before": before,
        "after": after,
        "reason": dict(reason) if reason is not None else None,
        "operator": operator,
        "authority": dict(authority),
        "at": at,
        "correlation_id": audit_correlation_var.get() or None,
        "retry_key": retry_key,
        "audit_action_id": audit_action_id,
    }


class CorrectionRecordInvalid(HTTPException):
    """A correction's record didn't validate: refused before anything is written, like a fail-closed audit row."""

    def __init__(self, why: str):
        super().__init__(status_code=503, detail={
            "code": "correction_record_invalid", "why": why,
            "message": "The record of this correction was incomplete, so the correction wasn't saved."})
        self.why = why


class CorrectionRecordUnavailable(HTTPException):
    """The store did not take a correction's record."""

    def __init__(self):
        super().__init__(status_code=503, detail={
            "code": "correction_record_unavailable",
            "message": "The record of this correction could not be stored."})


class CorrectionRetryKeyReused(HTTPException):
    """A retry key already names another correction of this kind and record: refused, as the kinds with retry keys
    refuse a reused key today (core/care_task_outcomes.py, core/message_corrections.py)."""

    def __init__(self):
        super().__init__(status_code=409, detail={
            "code": "correction_retry_key_reused",
            "message": "This retry key was already used for a different correction, so nothing was stored."})


def build(*, kind: str, target: Dict[str, Any], fields: List[str], before: Any, after: Any,
          reason: Optional[Dict[str, str]], user: Dict[str, Any], authority: Dict[str, str],
          on_behalf_of: Optional[Dict[str, str]] = None, retry_key: Optional[str] = None,
          audit_action_id: Optional[str] = None) -> Dict[str, Any]:
    """The row :func:`record` writes (pure, but for its log). Raises :class:`CorrectionRecordInvalid` for one that
    doesn't validate, logged naming the part, never a value. The row keeps its own copies of what it is given."""
    why = problem(kind=kind, target=target, fields=fields, before=before, after=after, reason=reason, user=user,
                  authority=authority, on_behalf_of=on_behalf_of, retry_key=retry_key,
                  audit_action_id=audit_action_id)
    if why:
        logger.error("correction record refused (%s)", why)
        raise CorrectionRecordInvalid(why)
    return _row(kind, target, fields, copy.deepcopy(before), copy.deepcopy(after), reason,
                _operator(user, on_behalf_of), authority, retry_key, audit_action_id, row_id=uuid.uuid4().hex,
                at=_now().isoformat())


# What makes a retry the same correction: everything but the row's own id, time and request ids.
_SAME_CORRECTION = ("kind", "target", "fields", "before", "after", "reason", "operator", "authority")


def _error_name(error: Exception) -> str:
    """The store error's class and code, never its message: a duplicate key's message carries the key's values."""
    code = getattr(error, "code", None)
    return type(error).__name__ + (f" code={code}" if code is not None else "")


def _as_stored(value: Any, options) -> Any:
    """``value`` as the store would give it back: a time to the millisecond, a pair as a list."""
    return bson.decode(bson.encode({"value": value}, codec_options=options), codec_options=options)["value"]


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, float) and isinstance(b, float) and math.isnan(a) and math.isnan(b):
        return True
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[key], b[key]) for key in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


async def _first_of_retry(rows, row: Dict[str, Any], session: Any, error: DuplicateKeyError) -> Dict[str, Any]:
    """The first row of a retried correction, read back after the store refused its retry key a second time."""
    kind = row["kind"]
    if row["retry_key"] is None:
        logger.error("correction record not stored kind=%s: a duplicate with no retry key", kind)
        raise CorrectionRecordUnavailable() from error
    try:
        first = await rows.find_one({"kind": kind, "target.id": row["target"]["id"], "retry_key": row["retry_key"]},
                                    {"_id": 0}, session=session)
    except PyMongoError as read_error:
        logger.error("correction record not stored kind=%s: its retry key's first row could not be read (%s)", kind,
                     _error_name(read_error))
        raise CorrectionRecordUnavailable() from read_error
    if first is None:
        logger.error("correction record not stored kind=%s: its retry key's first row is not there", kind)
        raise CorrectionRecordUnavailable() from error
    options = getattr(rows, "codec_options", DEFAULT_CODEC_OPTIONS)
    if not all(_same(first.get(key), _as_stored(row[key], options)) for key in _SAME_CORRECTION):
        logger.error("correction record refused kind=%s: its retry key names another correction", kind)
        raise CorrectionRetryKeyReused()
    return first


async def record(db, *, kind: str, target: Dict[str, Any], fields: List[str], before: Any, after: Any,
                 reason: Optional[Dict[str, str]], user: Dict[str, Any], authority: Dict[str, str],
                 on_behalf_of: Optional[Dict[str, str]] = None, retry_key: Optional[str] = None,
                 audit_action_id: Optional[str] = None, session: Any = None) -> Optional[Dict[str, Any]]:
    """Build one correction's record and append it, as :func:`write` does; None, with nothing read, checked or
    written, while ``kind``'s switch or ``audit_context`` is off. With ``audit_context`` on, a kind that isn't one of
    :data:`KINDS` is refused, so a mistyped kind never drops its record."""
    if not enabled() or _switched_off(kind):
        return None
    row = build(kind=kind, target=target, fields=fields, before=before, after=after, reason=reason, user=user,
                authority=authority, on_behalf_of=on_behalf_of, retry_key=retry_key, audit_action_id=audit_action_id)
    return await _insert(db, row, session)


# A row's id as build() makes it (uuid4().hex).
_ID = re.compile(r"[0-9a-f]{32}")


def _zoned_time(value: Any) -> bool:
    """An ISO time with its zone, as build() writes ``at``."""
    if not isinstance(value, str) or len(value) > _MAX_TEXT:
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


# The keys of a row build() makes, and the operator's.
_ROW_KEYS = frozenset({"id", "kind", "target", "fields", "before", "after", "reason", "operator", "authority", "at",
                       "correlation_id", "retry_key", "audit_action_id"})
_OPERATOR_KEYS = frozenset({"user_id", "role", "platform_role"})


def _row_problem(row: Dict[str, Any]) -> Optional[str]:
    """Why ``row`` isn't one :func:`build` would make, or None."""
    if set(row) != _ROW_KEYS:
        return "the row's parts are not a record's"
    if not (isinstance(row["id"], str) and _ID.fullmatch(row["id"])):
        return "the row's id is not one build() makes"
    if not _zoned_time(row["at"]):
        return "the row's time is not one build() makes"
    if row["correlation_id"] is not None and not (_text(row["correlation_id"])
                                                  and len(row["correlation_id"]) <= _MAX_TEXT):
        return "the row's correlation id must be text"
    operator = row["operator"]
    if not isinstance(operator, dict) or not _OPERATOR_KEYS <= set(operator) <= _OPERATOR_KEYS | {"on_behalf_of"}:
        return "the row's operator is not one build() makes"
    user = {"id": operator["user_id"], "role": operator["role"], "platform_role": operator["platform_role"]}
    found = problem(kind=row["kind"], target=row["target"], fields=row["fields"], before=row["before"],
                    after=row["after"], reason=row["reason"], user=user, authority=row["authority"],
                    on_behalf_of=operator.get("on_behalf_of"), retry_key=row["retry_key"],
                    audit_action_id=row["audit_action_id"])
    if found:
        return found
    if "barn_id" not in row["target"]:
        return "the row's target is not one build() makes"
    if operator != _operator(user, operator.get("on_behalf_of")):
        return "the row's operator is not one build() makes"
    return None


async def write(db, row: Any, *, session: Any = None) -> Optional[Dict[str, Any]]:
    """Append a record :func:`build` made and return it, so the caller's audit row can name it before it is written;
    None, with nothing read, checked or written, while its kind's switch or ``audit_context`` is off. With
    ``audit_context`` on, anything that isn't a row of one of :data:`KINDS` is refused.

    A row :func:`build` would not make raises :class:`CorrectionRecordInvalid` before the store is touched; a store
    that doesn't take it raises :class:`CorrectionRecordUnavailable`, with the store's error as its cause. Both are
    logged, naming the part, or the kind and the error's class: never a value, and no traceback. A retry of the same
    correction (the same ``retry_key``, kind and record, and the same content) writes nothing and returns the first
    row; the key reused for another correction raises :class:`CorrectionRetryKeyReused`.

    With ``session`` inside a transaction, the row is written in it, and any error of the store's is raised unchanged
    for the caller's transaction to settle (core/message_corrections.py tries a write conflict again; for a repeated
    retry key the server has already ended the transaction). A session with no transaction open is treated as none."""
    if not enabled() or _switched_off(row.get("kind") if isinstance(row, dict) else None):
        return None
    why = _row_problem(row) if isinstance(row, dict) else "the row is not a record"
    if why:
        logger.error("correction record refused (%s)", why)
        raise CorrectionRecordInvalid(why)
    return await _insert(db, row, session)


async def _insert(db, row: Dict[str, Any], session: Any) -> Dict[str, Any]:
    rows = db[COLLECTION]
    in_transaction = bool(getattr(session, "in_transaction", False))
    try:
        await rows.insert_one(dict(row), session=session)
        return row
    except DuplicateKeyError as error:
        if in_transaction:
            raise
        return await _first_of_retry(rows, row, session, error)
    except (PyMongoError, bson.errors.InvalidDocument) as error:
        if in_transaction:
            raise
        logger.error("correction record not stored kind=%s (%s)", row["kind"], _error_name(error))
        raise CorrectionRecordUnavailable() from error


async def forget(db, collection: str, ids: List[str], *, keep: Optional[List[Dict[str, Any]]] = None) -> int:
    """Remove the records of rows of ``collection`` that a pass is about to remove, and return how many went. Called
    before the rows go, so a failure here leaves them for the next try. Whatever the switches say: records written
    while they were on are removed too. A collection no pass removes (not in ``FOLLOWS``) has nothing to forget.
    ``keep`` are query clauses for records to leave, such as those a legal hold names."""
    ids = [ids] if isinstance(ids, str) else list(ids)
    if collection not in FOLLOWS or not ids:
        return 0
    query: Dict[str, Any] = {"target.resource_type": FOLLOWS[collection], "target.id": {"$in": ids}}
    if keep:
        query = {"$and": [query, {"$nor": list(keep)}]}
    result = await db[COLLECTION].delete_many(query)
    return int(getattr(result, "deleted_count", 0) or 0)


async def left_behind(db, collection: str, *, limit: int, keep: Optional[List[Dict[str, Any]]] = None,
                      held: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """Records of rows of ``collection`` that are gone, the first ``limit`` by id: what a purge kept because a legal
    hold named them (FF-43-R004 PR 3g), or any a removal left. Each as ``{"id", "target_id"}``. A record whose row is
    still there is never one, and neither is one whose target id isn't text. ``keep``: clauses for records to leave
    out, such as those a current hold names; ``held``: only records matching one of these clauses."""
    if collection not in FOLLOWS or limit <= 0:
        return []
    if await db[COLLECTION].find_one({"target.resource_type": FOLLOWS[collection]}, {"_id": 1}) is None:
        return []   # no record of this type at all (the usual run until a kind writes them): nothing to look up
    clauses: List[Dict[str, Any]] = [{"target.resource_type": FOLLOWS[collection], "target.id": {"$type": "string"}}]
    if keep:
        clauses.append({"$nor": list(keep)})
    if held is not None:
        if not held:
            return []
        clauses.append({"$or": list(held)})
    pipeline = [
        {"$match": {"$and": clauses}},
        {"$sort": {"id": 1}},
        {"$lookup": {"from": collection, "let": {"row": "$target.id"}, "as": "row", "pipeline": [
            {"$match": {"$expr": {"$eq": ["$id", "$$row"]}}}, {"$limit": 1}, {"$project": {"_id": 1}}]}},
        {"$match": {"row": {"$size": 0}}},
        {"$limit": limit},
        {"$project": {"_id": 0, "id": 1, "target_id": "$target.id"}},
    ]
    return await db[COLLECTION].aggregate(pipeline).to_list(limit)


async def forget_left_behind(db, collection: str, record_ids: List[str], *,
                             keep: Optional[List[Dict[str, Any]]] = None) -> int:
    """Remove these records that ``left_behind`` found for ``collection``, and return how many went. ``keep`` as
    there: a record a current hold names stays, whatever it is asked."""
    if collection not in FOLLOWS or not record_ids:
        return 0
    query: Dict[str, Any] = {"id": {"$in": list(record_ids)}, "target.resource_type": FOLLOWS[collection]}
    if keep:
        query = {"$and": [query, {"$nor": list(keep)}]}
    result = await db[COLLECTION].delete_many(query)
    return int(getattr(result, "deleted_count", 0) or 0)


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
    # The records a removed row takes with it (forget).
    await rows.create_index([("target.resource_type", 1), ("target.id", 1)], name="correction_target")


# --- A correction and its record that a transaction didn't store (a kind under core.audit.required_action) ----------
# Used by a barn age (PR 3d) and a date of birth (PR 3e), each with its own words.

class NotStored(Exception):
    """A correction and its record the store didn't take: raised out of the required_action block once its outcome row
    is written, then answered 503 with ``detail`` (answered_if_not_stored)."""

    def __init__(self, detail: Dict[str, str]):
        super().__init__(detail["code"])
        self.detail = detail


def not_stored(act, error: Exception, *, not_saved: Dict[str, str], unconfirmed: Dict[str, str], what: str,
               log: logging.Logger) -> NotStored:
    """A store error from a correction's transaction. Unless its commit's answer was lost (the driver's
    UnknownTransactionCommitResult), the transaction ended unapplied: nothing was stored, so the outcome row says
    ``failed`` and the answer is ``not_saved``. A lost answer may have been applied: ``uncertain``, and the answer is
    ``unconfirmed``. Logged to the kind's own ``log`` as ``what``, with the error's class and code, never its
    message."""
    name = f"{type(error).__name__} code={getattr(error, 'code', None)}"
    if _answer_lost(error):
        log.error("%s not confirmed (%s)", what, name)
        return NotStored(unconfirmed)
    act.no_effect()
    log.error("%s not saved (%s)", what, name)
    return NotStored(not_saved)


def _answer_lost(error: Exception) -> bool:
    return bool(getattr(error, "has_error_label", lambda _label: False)("UnknownTransactionCommitResult"))


def unsaved_answer(error: Exception, *, not_saved: Dict[str, str], unconfirmed: Dict[str, str], what: str,
                   log: logging.Logger) -> HTTPException:
    """not_stored's answer for a correction written outside a required_action (an expense, a dose in the backlog's
    routes, PR 3f): 503 ``not_saved`` when the transaction ended unapplied, or ``unconfirmed`` when its commit's answer
    was lost. Logged to the kind's own ``log`` as ``what``, with the error's class and code, never its message."""
    name = f"{type(error).__name__} code={getattr(error, 'code', None)}"
    if _answer_lost(error):
        log.error("%s not confirmed (%s)", what, name)
        return HTTPException(503, unconfirmed)
    log.error("%s not saved (%s)", what, name)
    return HTTPException(503, not_saved)


@asynccontextmanager
async def answered_if_not_stored():
    """Around a correction's required_action block: NotStored, raised out of it, is answered 503."""
    try:
        yield
    except NotStored as failure:
        raise HTTPException(503, failure.detail) from None
