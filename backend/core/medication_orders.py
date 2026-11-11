"""core/medication_orders.py — the one path that creates a medication order.

POST /api/medications calls it, and so does an accepted provider recommendation (founder 20b, lead ruling 9 Nov 2026):
the order goes through Care's own rules and no dose is ever recorded here. A dose is a separate write
(POST /api/medication-logs) that this module never makes.

A recommendation passes ``source``. The order stores its kind and id only, and a unique partial index on (source.kind,
source.id) means a retry returns the order already made instead of making a second one. The source names its provider
so a malformed call is caught here, but the provider's account id is never stored: owners and barn staff read these
rows whole, and a decider never reads a provider's account id (4b; lead's ruling, 11 Nov 2026). The recommendation
that source.id names already records who made it.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError
from pymongo.errors import DuplicateKeyError

from core import audit, barn_scope, refusal_detail
from core.authorship import author_snapshot, strip_snapshot
from core.helpers import clean, new_id
from core.horse_scope import horse_read_filter
from core.onboarding_import_kinds import MEDICATION_DOSAGE_RE  # shared with the CSV import
from core.provider_access import is_provider_user
from core.tenancy import resolve_barn_id

_log = logging.getLogger(__name__)

SOURCE_KINDS = frozenset({"provider_recommendation"})
SOURCE_INDEX = "medication_order_one_per_source"
_source_index_ready: set = set()


class MedicationIn(BaseModel):
    horse_id: str
    name: str
    dosage: str
    route: Optional[str] = None   # founder C54 (3 Nov 2026): optional, and never filled in for the person
    frequency: str
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    prescribing_vet: Optional[str] = None
    notes: Optional[str] = None
    times: Optional[List[str]] = []


ORDER_FIELDS = tuple(name for name in MedicationIn.model_fields if name != "horse_id")


def require_order_writer(actor: Dict[str, Any]) -> None:
    """Care entries are the barn staff's to write (audit finding 13); a provider writes visit notes instead."""
    if is_provider_user(actor):
        raise HTTPException(403, "Service providers must use provider visit notes for RF10 care entries")
    barn_scope.require_barn_staff(actor, "Only barn staff record care entries")


def validate_dosage(dosage: Optional[str]) -> str:
    value = (dosage or "").strip()
    if not MEDICATION_DOSAGE_RE.match(value):
        raise HTTPException(422, "Medication dosage must be numeric with a supported unit")
    return value


def _order_body(horse_id: str, fields: Dict[str, Any]) -> MedicationIn:
    unknown = sorted(set(fields) - set(ORDER_FIELDS))
    if unknown:
        raise HTTPException(422, f"Medication field not recognised: {', '.join(unknown)}")
    try:
        return MedicationIn(horse_id=horse_id, **fields)
    except ValidationError as error:
        first = refusal_detail.detail(error.errors())[0]   # never the refused value itself
        field = first["loc"][0] if first.get("loc") else "order"
        if first.get("type") == "missing":
            raise HTTPException(422, f"Medication {field} is required")
        raise HTTPException(422, f"Medication {field} is not valid")


def _checked_source(source: Optional[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """The caller's contract, not user input: a malformed source is a bug, so it raises rather than answering 422."""
    if source is None:
        return None
    kind, source_id, provider = source.get("kind"), source.get("id"), source.get("provider_user_id")
    if kind not in SOURCE_KINDS or not isinstance(source_id, str) or not source_id \
            or not isinstance(provider, str) or not provider:
        raise ValueError("medication order source needs a known kind, an id and a provider_user_id")
    return {"kind": kind, "id": source_id}   # never the provider's account id: these rows are read whole


async def ensure_source_index(db) -> None:
    """The index that makes a sourced order one per source. Built on first use; a sourced write refuses without it."""
    key = id(db)
    if key in _source_index_ready:
        return
    try:
        await db.medications.create_index([("source.kind", 1), ("source.id", 1)], unique=True, name=SOURCE_INDEX,
                                          partialFilterExpression={"source.id": {"$type": "string"}})
    except Exception:
        _log.warning("care: could not ensure index %s; sourced orders refused", SOURCE_INDEX, exc_info=True)
        raise HTTPException(503, "Medication orders from a recommendation are unavailable right now")
    _source_index_ready.add(key)


async def _existing_for(db, source: Dict[str, str], horse_id: str, barn_id: str) -> Optional[Dict[str, Any]]:
    row = await db.medications.find_one({"source.kind": source["kind"], "source.id": source["id"]}, {"_id": 0})
    if row is None:
        return None
    if row.get("horse_id") != horse_id:
        raise HTTPException(409, "This recommendation already made a medication order for another horse")
    if row.get("barn_id") != barn_id:   # the horse moved since: the old barn's order stays the old barn's
        raise HTTPException(409, "This recommendation already made a medication order in another barn")
    return strip_snapshot(clean(row))


async def create_medication_order(db, actor: Dict[str, Any], *, horse: Dict[str, Any], fields: Dict[str, Any],
                                  source: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Create one medication order as ``actor`` and return it as POST /api/medications does.

    ``horse`` is read only for its id: the horse is found again under the actor's own barn scope and removed-custodian
    fence. ``fields`` are MedicationIn's names without horse_id. With ``source``, a second call for the same source
    returns the first order and writes nothing. No dose and no medication log is written here.
    """
    require_order_writer(actor)
    checked_source = _checked_source(source)
    horse_id = (horse or {}).get("id")
    found = await db.horses.find_one(horse_read_filter(actor, {"id": horse_id}), {"_id": 0, "id": 1, "barn_id": 1}) \
        if isinstance(horse_id, str) and horse_id else None
    if not found:
        raise HTTPException(404, "Horse not found")
    doc = _order_body(horse_id, fields).model_dump()
    doc["dosage"] = validate_dosage(doc.get("dosage"))
    doc["route"] = (doc.get("route") or "").strip() or None   # a blank route is no route, not an empty word
    if checked_source:
        await ensure_source_index(db)
        existing = await _existing_for(db, checked_source, horse_id, resolve_barn_id(actor))
        if existing is not None:
            return existing
        doc["source"] = checked_source
    doc.update({"id": new_id(), "created_at": datetime.now(timezone.utc).isoformat()})
    doc["barn_id"] = resolve_barn_id(actor)
    doc.update(await author_snapshot(db, actor, barn_id=doc["barn_id"]))
    try:
        await db.medications.insert_one(doc)
    except DuplicateKeyError:
        if not checked_source:
            raise
        existing = await _existing_for(db, checked_source, horse_id, doc["barn_id"])   # a concurrent retry made it first
        if existing is None:
            raise
        return existing
    await audit.record(action="medication.order_created", user=actor, barn_id=doc["barn_id"],
                       resource_type="medication", resource_id=doc["id"],
                       metadata={"horse_id": horse_id,
                                 **({"source_kind": checked_source["kind"], "source_id": checked_source["id"]}
                                    if checked_source else {})}, _db=db)
    return strip_snapshot(clean(doc))   # 14d: stored for the owner's history, not returned
