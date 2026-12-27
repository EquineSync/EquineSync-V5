"""FF-10-R010 (plan #1700, G-007; the lead's word on #1700, 7884348577): one vet record per intended create.

Behind CARE_ORDER_OPERATIONS_ENABLED, the care family's switch for create keys, on #2056's model
(core/medication_orders.py): a person's vet record create can carry a ``request_id``. A retry with the same id returns
the record it already made, and writes nothing, only after the person's standing for the horse has been decided again
exactly as the first write decided it (routes/care.create_vet checks the role and the horse first). The same id for
other words or another horse is refused (409 ``vet_request_reused``), and for a record made in another barn too (409
``vet_request_other_barn``). A unique partial index on (created_by_user_id, request_id) makes each person's ids their
own, and two creates at once one record. Off, a request id is ignored, as it was before, and no index is made.

No request record is kept (the lead's word, point 2): a replay finds the record itself. So a retry after the record is
deleted makes a new one, and a retry after a horse merge or move answers 409, not the first record. After a move that
holds only while the old barn keeps its record: once it deletes what it kept (horse_moves.delete_retained), a retry by
someone who reaches the horse in its new barn makes a new record beside the carried copy. Retries come seconds after the
first send, so these are edges. A horse move's copy carries only ``horse_moves.CARRIED_FIELDS``, never the request id,
so it can't collide with the index. A retry after a clinical correction is matched against the record as first written,
and gets the record as it reads now.

No screen creates vet records today (the sample-barn script is the only caller), so the key is server-side only until a
screen sends one."""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core.medication_orders import operations_enabled, valid_request_id   # the same switch and the same id pattern
from core.retained_archive import not_archived

log = logging.getLogger(__name__)

REQUEST_INDEX = "vet_record_one_per_request"
# What a retry must match: the record's own words, fixed, so a field added to VetRecordIn later is added here on
# purpose.
REQUEST_FIELDS = ("horse_id", "type", "title", "date", "vet_name", "notes", "document_url", "cost")
REQUEST_ID_INVALID = "Vet record request_id is not valid"
REQUEST_REUSED_CODE = "vet_request_reused"
REQUEST_REUSED = "This request already made a different vet record"
REQUEST_OTHER_BARN_CODE = "vet_request_other_barn"
REQUEST_OTHER_BARN = "This request already made a vet record in another barn"
INDEX_UNAVAILABLE = "Vet records can't be saved right now. Nothing was saved; try again shortly."

_request_index_ready: set = set()


async def ensure_request_index(db) -> None:
    """The index that makes each person's request ids their own, made on first use as #2056's is. Without it a request
    is refused, so it is never written twice."""
    if id(db) in _request_index_ready:
        return
    try:
        await db.vet_records.create_index([("created_by_user_id", 1), ("request_id", 1)], unique=True,
                                          name=REQUEST_INDEX,
                                          partialFilterExpression={"request_id": {"$type": "string"}})
    except Exception as error:   # noqa: BLE001 - any failure to make it refuses the save
        log.error("vet_records: the request index could not be made (%s, code %s)", type(error).__name__,
                  getattr(error, "code", None))
        raise HTTPException(503, INDEX_UNAVAILABLE) from None
    _request_index_ready.add(id(db))


def _entered(value: Any) -> Any:
    """A field as a retry compares it: words trimmed, a cost as a number."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return value


def request_filter(actor_id: str, request_id: str) -> Dict[str, Any]:
    """The record a person's request made, read through the request index: MongoDB uses a partial index only for a query
    that implies its filter, and an equality alone doesn't imply ``$type: "string"`` (the review of a6e1d74a)."""
    return {"created_by_user_id": actor_id, "request_id": {"$eq": request_id, "$type": "string"}}


def _as_first_written(row: Dict[str, Any]) -> Dict[str, Any]:
    """The record's words as its create wrote them. A clinical correction rewrites them in place and keeps what each
    replaced (core/clinical_corrections.correct, ``corrections[].before``), so the newest is undone first."""
    first = dict(row)
    for entry in reversed(row.get("corrections") or []):
        if isinstance(entry, dict) and isinstance(entry.get("before"), dict):
            first.update(entry["before"])
    return first


async def _existing(db, actor_id: str, request_id: str, doc: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    row = await db.vet_records.find_one(not_archived(request_filter(actor_id, request_id)), {"_id": 0})
    if row is None:
        return None
    written = _as_first_written(row)
    if any(_entered(written.get(field)) != _entered(doc.get(field)) for field in REQUEST_FIELDS):
        raise HTTPException(409, {"code": REQUEST_REUSED_CODE, "message": REQUEST_REUSED})
    if row.get("barn_id") != doc.get("barn_id"):
        raise HTTPException(409, {"code": REQUEST_OTHER_BARN_CODE, "message": REQUEST_OTHER_BARN})
    return row


async def create_vet_record(db, user: Dict[str, Any], doc: Dict[str, Any], *, request_id: Any = None) -> Dict[str, Any]:
    """Write ``doc``, the record as routes/care.create_vet built it (its id, barn and author), once per request.

    Call it only after the person's standing for the horse is decided. Off, or with no request id, it writes ``doc`` as
    before. On, an unusable id is a 422; a retry returns the first record as it is stored; a different command under the
    same id is a 409. Two creates at once with one id leave one record, and the second is answered as a retry."""
    request = request_id if operations_enabled() else None
    if request is None:
        await db.vet_records.insert_one(doc)
        return doc
    if not valid_request_id(request):
        raise HTTPException(422, REQUEST_ID_INVALID)
    await ensure_request_index(db)
    actor_id = user.get("id")
    existing = await _existing(db, actor_id, request, doc)
    if existing is not None:
        return existing
    doc["request_id"] = request
    try:
        await db.vet_records.insert_one(doc)
    except DuplicateKeyError:   # a concurrent retry made it first
        existing = await _existing(db, actor_id, request, doc)
        if existing is None:
            raise
        return existing
    return doc
