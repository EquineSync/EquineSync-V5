"""Completed provider visits in the horse's care ledger (FF-08; Providers FF-46-R008).

Founder, 31 Oct 2026 (via the lead): once a provider marks a visit complete,
what the visit already shows the owner goes into the horse's care ledger
automatically. Providers authorizes the provider and the completion and calls
``record_completed_visit`` once per horse; Care keeps the entry, tagged with
its provenance (source ``provider_visit``, source id the visit, author the
provider), and the ledger history shows it as ``provider_visit``.

Only the owner-visible facts are accepted: category, services, the per-horse
result and follow-up, and the provider's name. There is no notes field, so a
provider's internal notes cannot be recorded here. One entry per (barn, visit,
horse): a retry with the same content is a replay and writes nothing; the same
key with different content is refused, never overwritten (corrections are a
later ledger change).

Inert unless Providers calls it (Providers' own switch decides that).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

COLLECTION = "horse_provider_visit_entries"


def _bad(message: str) -> HTTPException:
    return HTTPException(422, {"code": "provider_visit_entry_invalid", "message": message})


def _text(value: Any, field: str, limit: int, *, required: bool) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise _bad(f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise _bad(f"{field} must be text.")
    value = value.strip()
    if len(value) > limit:
        raise _bad(f"{field} must be at most {limit} characters.")
    return value


def _instant(value: Any) -> str:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise _bad("completed_at must be an ISO 8601 date and time.")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise _bad("completed_at must include a time zone offset.")
    return parsed.astimezone(timezone.utc).isoformat()


def view(row: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("id", "horse_id", "visit_id", "category", "services", "result", "follow_up", "provider_name",
            "completed_at", "source")
    return {k: row.get(k) for k in keep}


async def record_completed_visit(db, *, barn_id: str, visit_id: str, horse_id: str, provider: Dict[str, Any],
                                 completed_at: str, category: str, services: List[str],
                                 result: Optional[str] = None, follow_up: Optional[str] = None) -> Dict[str, Any]:
    visit_id = _text(visit_id, "visit_id", 128, required=True)
    if not isinstance(provider, dict) or not provider.get("user_id"):
        raise _bad("provider names the provider's user_id and name.")
    if not isinstance(services, list) or len(services) > 20:
        raise _bad("services is a list of at most 20.")
    clean = {"horse_id": horse_id, "visit_id": visit_id,
             "category": _text(category, "category", 60, required=True),
             "services": [_text(s, "services[]", 120, required=True) for s in services],
             "result": _text(result, "result", 1000, required=False),
             "follow_up": _text(follow_up, "follow_up", 1000, required=False),
             "provider_user_id": str(provider["user_id"]),
             "provider_name": _text(provider.get("name") or "Provider", "provider.name", 160, required=True),
             "completed_at": _instant(completed_at)}
    horse = await db.horses.find_one({"id": horse_id, "barn_id": barn_id}, {"_id": 0, "id": 1})
    if not horse:
        raise HTTPException(404, "Horse not found")
    key = "cpv_" + hashlib.sha256(json.dumps(["provider_visit", barn_id, visit_id, horse_id]).encode()).hexdigest()[:32]
    fingerprint = hashlib.sha256(json.dumps(clean, sort_keys=True).encode()).hexdigest()
    prior = await db[COLLECTION].find_one({"_id": key})
    if prior is not None:
        if prior.get("fingerprint") != fingerprint:
            raise HTTPException(409, {"code": "provider_visit_entry_changed",
                                      "message": "This visit's ledger entry was recorded with different details."})
        return {"entry": view(prior), "replayed": True}
    row = {"_id": key, "id": key, "barn_id": barn_id, **clean, "fingerprint": fingerprint,
           "source": {"system": "provider_visit", "source_id": visit_id, "author_user_id": clean["provider_user_id"]},
           "recorded_at": datetime.now(timezone.utc).isoformat()}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:  # the same call raced in
        return await record_completed_visit(db, barn_id=barn_id, visit_id=visit_id, horse_id=horse_id,
                                            provider=provider, completed_at=completed_at, category=category,
                                            services=services, result=result, follow_up=follow_up)
    return {"entry": view(row), "replayed": False}
