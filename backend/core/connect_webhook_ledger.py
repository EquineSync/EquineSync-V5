"""A processing record for the three Connect webhook routers (F-25-5).

Before 27 Sep 2026 each router kept a dedupe row of id, type and received
time only, so a delivery that processed wrongly was indistinguishable from one
that processed well, and nothing recorded which connected account or object an
event concerned. Every router now claims an event with a `processing` row,
finalises it as `ok`, `ignored` or `failed`, and lets Stripe replay a failed
delivery instead of answering it as a duplicate.

Row shape (all three collections): id, type, received_at, account (the
connected account for connected-account events), object_id, object_type,
livemode, processing_status, summary, resource_id, processed_at, retry_count,
last_error_class.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

STATUS_PROCESSING = "processing"
STATUS_OK = "ok"
STATUS_IGNORED = "ignored"
STATUS_FAILED = "failed"

CLAIM_NEW = "new"
CLAIM_REPLAY = "replay"
CLAIM_DUPLICATE = "duplicate"

REPLAYABLE = {STATUS_FAILED, STATUS_PROCESSING}
SUMMARY_MAX = 200


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def claim(db, collection: str, event: Dict[str, Any], *, delivery_evidence: Optional[Dict[str, Any]] = None) -> str:
    """Record the delivery. Returns CLAIM_DUPLICATE when the event already
    processed (ok or ignored), CLAIM_REPLAY when a prior delivery failed or
    never finished (the row is reclaimed and retry_count incremented), else
    CLAIM_NEW. An event without an id is processed but never recorded."""
    event_id = event.get("id")
    if not event_id:
        return CLAIM_NEW
    coll = db[collection]
    existing = await coll.find_one({"id": event_id}, {"_id": 0, "processing_status": 1, "first_delivery": 1})
    now = _now_iso()
    if existing:
        if delivery_evidence is not None:
            # A replay never rewrites the first received facts, including a
            # historically absent integrity reference. Last attempt is separate.
            await coll.update_one({"id": event_id}, {"$set": {"last_delivery": delivery_evidence, "last_delivery_matches_first": (existing.get("first_delivery", {}).get("raw_sha256") == delivery_evidence.get("raw_sha256")) if existing.get("first_delivery") else None}, "$inc": {"delivery_count": 1}})
        status = existing.get("processing_status")
        if status in REPLAYABLE:
            await coll.update_one({"id": event_id}, {"$set": {"processing_status": STATUS_PROCESSING, "updated_at": now}, "$inc": {"retry_count": 1}})
            return CLAIM_REPLAY
        return CLAIM_DUPLICATE
    obj = (event.get("data") or {}).get("object") or {}
    await coll.insert_one({
        **({"first_delivery": delivery_evidence, "last_delivery": delivery_evidence, "delivery_count": 1} if delivery_evidence is not None else {}),
        "id": event_id,
        "type": event.get("type") or "",
        "received_at": now,
        "account": event.get("account"),
        "object_id": obj.get("id"),
        "object_type": obj.get("object"),
        "livemode": bool(event.get("livemode", False)),
        "processing_status": STATUS_PROCESSING,
        "summary": "",
        "resource_id": None,
        "processed_at": None,
        "retry_count": 0,
        "last_error_class": None,
        "updated_at": now,
    })
    return CLAIM_NEW


async def finalize(db, collection: str, event: Dict[str, Any], status: str, *,
                   summary: str = "", resource_id: Optional[str] = None,
                   error_class: Optional[str] = None) -> None:
    event_id = event.get("id")
    if not event_id:
        return
    now = _now_iso()
    await db[collection].update_one({"id": event_id}, {"$set": {
        "processing_status": status,
        "summary": (summary or "")[:SUMMARY_MAX],
        "resource_id": resource_id,
        "processed_at": now,
        "last_error_class": error_class,
        "updated_at": now,
    }})
