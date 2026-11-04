"""Event document readiness (FF-17-R008), behind ``TRAINING_FEATURES=events``.

An event lists the horse documents it needs (``document_requirements``):
a kind from core/horse_documents.py (Coggins / EIA, CVI, vaccination
certificate) and a purpose. Training never stores or certifies documents; it
reads the horse's own documents, owned by core/horse_documents.py, and records
one thing of its own: that an authorized staff member accepted a specific
document for a specific entry.

Readiness for each entry and requirement, read fresh:

* ``no_horse``         the entry names no horse;
* ``horse_unavailable`` the horse is no longer at the event's barn (its
                        documents are then not this barn's to read), or its
                        owner removed this person, who reads it the same way;
* ``missing``          no current (uploaded) document of that kind;
* ``uncertain``        the document has no expiry date, or the event has no date;
* ``expired_for_event`` it expires before the event's last day;
* ``needs_review``     valid through the event, not yet accepted;
* ``review_required``  accepted earlier, but the current document is different;
* ``accepted``         an authorized reviewer accepted exactly this document.

An entry is ready only when every requirement is ``accepted``. Families
see only ``accepted`` or ``outstanding`` for their own entries: the document
itself, and facts derived from it, stay with the horse documents owner. Nothing
missing, uncertain, expired or unreviewed is ever ready, and there is no
automatic or AI acceptance. Accepting needs training:write and health:read
at that moment, and the document must be the current, valid one.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import horse_documents as hdocs
from core.horse_ledger_grants import REMOVED_FIELD, is_removed_custodian
from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, is_owner_of
from core.permissions import can, require_permission

NO_HORSE, MISSING, UNCERTAIN, EXPIRED, NEEDS_REVIEW, REVIEW_REQUIRED, ACCEPTED = (
    "no_horse", "missing", "uncertain", "expired_for_event", "needs_review", "review_required", "accepted")
HORSE_UNAVAILABLE = "horse_unavailable"
OUTSTANDING = "outstanding"  # the only other state families see
STATES = (NO_HORSE, HORSE_UNAVAILABLE, MISSING, UNCERTAIN, EXPIRED, NEEDS_REVIEW, REVIEW_REQUIRED, ACCEPTED)
MAX_REQUIREMENTS = 10
_KEY = re.compile(r"^[a-z0-9_]{1,40}$")
DOC_FIELDS = ("id", "kind", "status", "issued_at", "expires_at", "uploaded_at")


def clean_requirements(value: Any) -> List[Dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_REQUIREMENTS:
        raise HTTPException(422, f"document_requirements must be a list of at most {MAX_REQUIREMENTS}.")
    out, keys = [], set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"key", "kind", "purpose"}:
            raise HTTPException(422, "Each document requirement has key, kind and purpose only.")
        key = item.get("key")
        if not isinstance(key, str) or not _KEY.match(key) or key in keys:
            raise HTTPException(422, "Each document requirement key must be unique lowercase letters, digits or '_'.")
        keys.add(key)
        if item.get("kind") not in hdocs.DOCUMENT_KINDS:
            raise HTTPException(422, f"Document kind must be one of: {', '.join(hdocs.DOCUMENT_KINDS)}.")
        purpose = item.get("purpose")
        if not isinstance(purpose, str) or not purpose.strip() or len(purpose.strip()) > 200:
            raise HTTPException(422, "Each document requirement needs a purpose of at most 200 characters.")
        out.append({"key": key, "kind": item["kind"], "purpose": purpose.strip()})
    return out


def _event_last_moment(event: Dict[str, Any]) -> Optional[datetime]:
    day = event.get("end_date") or event.get("start_date")
    if not isinstance(day, str):
        return None
    try:
        return datetime.combine(date.fromisoformat(day), time.max, timezone.utc)
    except ValueError:
        return None


def _expiry(document: Dict[str, Any]) -> Optional[datetime]:
    value = document.get("expires_at")
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = datetime.combine(parsed.date(), time.max, timezone.utc) if len(str(value)) <= 10 else parsed.replace(tzinfo=timezone.utc)
    return parsed


# What removed_from reads, for a projection on the horses collection.
FENCE_FIELDS = {REMOVED_FIELD: 1, **{field: 1 for field in (*OWNER_FIELDS, *OWNER_LIST_FIELDS)}}


def removed_from(user, horse: Dict[str, Any]) -> bool:
    """Whether the owner removed this person from the horse (FD-27). To them it reads as a horse that left. As on the
    horse's own documents, the fence never applies to its owner."""
    return is_removed_custodian(user, horse) and not is_owner_of(user, horse)


async def horses_at_barn(db, barn_id: str, horse_ids: List[str], user) -> set:
    """Horses this person may read documents for through the event's barn: those in that barn now, unless removed from."""
    if not horse_ids:
        return set()
    rows = await db.horses.find({"id": {"$in": sorted(set(horse_ids))}, "barn_id": barn_id},
                                {"_id": 0, "id": 1, **FENCE_FIELDS}).to_list(len(set(horse_ids)))
    return {row["id"] for row in rows if not removed_from(user, row)}


async def current_documents(db, horse_ids: List[str]) -> Dict[tuple, Dict[str, Any]]:
    """Newest uploaded document per (horse, kind); declined/revoked/superseded never count."""
    if not horse_ids:
        return {}
    rows = await db[hdocs.COLLECTION].find(
        {"horse_id": {"$in": sorted(set(horse_ids))}, "status": hdocs.STATUS_UPLOADED, "archived_at": None},
        {"_id": 0, "horse_id": 1, **{k: 1 for k in DOC_FIELDS}}).to_list(2000)
    newest: Dict[tuple, Dict[str, Any]] = {}
    for row in rows:
        key = (row["horse_id"], row.get("kind"))
        if key not in newest or str(row.get("uploaded_at") or "") > str(newest[key].get("uploaded_at") or ""):
            newest[key] = row
    return newest


def requirement_fingerprint(requirement: Dict[str, Any]) -> str:
    return f"{requirement['kind']}|{requirement['purpose']}"


def requirement_state(event, entry, requirement, documents, at_barn=None) -> Dict[str, Any]:
    if not entry.get("horse_id"):
        return {"state": NO_HORSE}
    if at_barn is not None and entry["horse_id"] not in at_barn:
        return {"state": HORSE_UNAVAILABLE}
    document = documents.get((entry["horse_id"], requirement["kind"]))
    if not document:
        return {"state": MISSING}
    summary = {k: document.get(k) for k in DOC_FIELDS}
    last, expiry = _event_last_moment(event), _expiry(document)
    if last is None or expiry is None:
        return {"state": UNCERTAIN, "document": summary}
    if expiry < last:
        return {"state": EXPIRED, "document": summary}
    accepted = (entry.get("document_acceptances") or {}).get(requirement["key"])
    if not accepted:
        return {"state": NEEDS_REVIEW, "document": summary}
    if (accepted.get("document_id") != document["id"] or accepted.get("document_uploaded_at") != document.get("uploaded_at")
            or accepted.get("requirement") != requirement_fingerprint(requirement)):
        return {"state": REVIEW_REQUIRED, "document": summary}
    return {"state": ACCEPTED, "document": summary,
            "accepted_by_user_id": accepted.get("by_user_id"), "accepted_at": accepted.get("at")}


def entry_readiness(event, entry, documents, at_barn=None) -> Dict[str, Any]:
    requirements = event.get("document_requirements") or []
    rows = [{"key": r["key"], "kind": r["kind"], "purpose": r["purpose"], **requirement_state(event, entry, r, documents, at_barn)}
            for r in requirements]
    return {"ready": bool(rows) and all(row["state"] == ACCEPTED for row in rows) if requirements else None,
            "requirements": rows}


async def readiness_view(db, event: Dict[str, Any], entries: List[Dict[str, Any]], user, *, staff: bool) -> List[Dict[str, Any]]:
    horse_ids = [e["horse_id"] for e in entries if e.get("horse_id")]
    at_barn = await horses_at_barn(db, event["barn_id"], horse_ids, user)
    documents = await current_documents(db, sorted(at_barn))
    out = []
    for entry in entries:
        readiness = entry_readiness(event, entry, documents, at_barn)
        if not staff:
            # Families see accepted or outstanding only: document details and
            # derived facts (missing, expired) stay with the horse documents
            # owner, who does not let guardians read them.
            readiness = {"ready": readiness["ready"],
                         "requirements": [{"key": row["key"], "kind": row["kind"], "purpose": row["purpose"],
                                           "state": ACCEPTED if row["state"] == ACCEPTED else OUTSTANDING}
                                          for row in readiness["requirements"]]}
        out.append({"entry_id": entry["id"], **readiness})
    return out


def require_reviewer(user) -> None:
    require_permission(user, "training:write")
    require_permission(user, hdocs.HEALTH_READ)


def can_see_documents(user) -> bool:
    return can(user, "training:write") and can(user, hdocs.HEALTH_READ)


async def acceptance_change(db, event, entry, requirement_key: str, document_id: Any, user) -> Dict[str, Any]:
    """The entry change recording that this reviewer accepted this document."""
    requirement = next((r for r in event.get("document_requirements") or [] if r["key"] == requirement_key), None)
    if requirement is None:
        raise HTTPException(404, "Document requirement not found")
    at_barn = await horses_at_barn(db, event["barn_id"], [entry["horse_id"]] if entry.get("horse_id") else [], user)
    documents = await current_documents(db, sorted(at_barn))
    state = requirement_state(event, entry, requirement, documents, at_barn)
    if state["state"] not in (NEEDS_REVIEW, REVIEW_REQUIRED, ACCEPTED):
        raise HTTPException(409, {"code": "document_not_acceptable",
                                  "message": f"This document cannot be accepted: {state['state'].replace('_', ' ')}."})
    if not isinstance(document_id, str) or state["document"]["id"] != document_id:
        raise HTTPException(409, {"code": "document_changed", "message": "The horse's current document is different. Review it again."})
    acceptances = dict(entry.get("document_acceptances") or {})
    acceptances[requirement_key] = {"document_id": document_id, "document_uploaded_at": state["document"].get("uploaded_at"),
                                    "requirement": requirement_fingerprint(requirement),
                                    "by_user_id": user.get("id"), "at": datetime.now(timezone.utc).isoformat()}
    return {"document_acceptances": acceptances}
