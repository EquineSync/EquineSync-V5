"""Providers Phase 4a (founder 14b and 20a–20c, 9 Nov 2026): a provider's recommendation on a horse they serve.

A provider may recommend a change to a horse's care. It never changes active care by itself (20c): the owner side
decides, with barn management too where barn staff carry the change out (20a; lead, 9 Nov 2026), and an accepted
medication becomes an order only through Care's own path, never a dose (20b; Phase 4c). This module is the record and
the provider's side of it: making one, reading their own with its status, and withdrawing one (20c). Deciding is 4b.

Behind PROVIDER_FEATURES=provider_recommendations (every route is 404 while it is off). A recommendation records who
made it and their practice as they were then (14a, core/authorship.author_snapshot), as a visit does.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import provider_features
from core.provider_access import is_provider_user, require_provider_horse_access

FEATURE = "provider_recommendations"
COLLECTION = "provider_recommendations"
OPEN, ACCEPTED, DECLINED, WITHDRAWN = "open", "accepted", "declined", "withdrawn"
# A duplicate horse profile was merged into one that already had the same provider's open recommendation of this kind:
# this one closed into that one (core/horse_merge_registry.KEYED_BY_HORSE; lead, 9 Nov 2026).
MERGED = "merged"
# What a provider may recommend. Barn staff carry out the first five, so barn management decides those too; exercise
# and training are the owner side's alone, and the horse's trainer is told (lead, 9 Nov 2026, for 20a).
KINDS = ("medication", "feed", "turnout", "handling", "restriction", "exercise", "training")
BARN_WORK = frozenset({"medication", "feed", "turnout", "handling", "restriction"})
KIND_LABELS = {"medication": "Medication", "feed": "Feed", "turnout": "Turnout", "handling": "Handling",
               "restriction": "Stall rest or rehab restriction", "exercise": "Exercise", "training": "Training"}
TEXT_LIMIT = 2000
# A medication is recommended in the fields Care's order takes (core/medication_orders, #1304), so accepting it can
# become an order without anyone retyping it. Care validates them again when the order is made (4c).
MEDICATION_FIELDS = ("name", "dosage", "frequency", "route", "start_date", "end_date")
MEDICATION_REQUIRED = ("name", "dosage", "frequency")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# The provider's own view: never the decision trail's people (a grant may hide who owns the horse).
PROVIDER_FIELDS = ("id", "horse_id", "horse_name", "kind", "text", "medication", "status", "created_at", "decided_at",
                   "withdrawn_at", "decline_explanation", "merged_at")


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index("id", unique=True, name="provider_recommendations_id")
    # One open recommendation of a kind per provider per horse (20c: it stays open until decided or withdrawn).
    await db[COLLECTION].create_index("open_key", unique=True, name="provider_recommendations_one_open",
                                      partialFilterExpression={"open_key": {"$type": "string"}})
    await db[COLLECTION].create_index([("provider_user_id", 1), ("created_at", -1)], name="provider_recommendations_mine")
    await db[COLLECTION].create_index([("horse_id", 1), ("created_at", -1)], name="provider_recommendations_by_horse")


def _text(value: Any, field: str, limit: int, *, required: bool = False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise HTTPException(422, f"{field} is text of at most {limit} characters.")
    return value.strip()


def _medication(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise HTTPException(422, "A medication recommendation names the medication, its dosage and how often.")
    unknown = set(value) - set(MEDICATION_FIELDS)
    if unknown:
        raise HTTPException(422, f"medication takes only: {', '.join(MEDICATION_FIELDS)}.")
    out: Dict[str, Any] = {}
    for key in MEDICATION_FIELDS:
        text = _text(value.get(key), f"medication.{key}", 200, required=key in MEDICATION_REQUIRED)
        if text is not None:
            if key in ("start_date", "end_date") and not _DAY.match(text):
                raise HTTPException(422, f"medication.{key} is a date (YYYY-MM-DD).")
            out[key] = text
    if out.get("start_date") and out.get("end_date") and out["end_date"] < out["start_date"]:
        raise HTTPException(422, "medication.end_date is on or after its start date.")
    return out


def provider_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: row.get(k) for k in PROVIDER_FIELDS} | {"kind_label": KIND_LABELS.get(row.get("kind"), row.get("kind")),
                                                       "barn_decides": row.get("kind") in BARN_WORK}


async def create(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """A provider recommends a change on a horse they currently serve (their grant or assignment)."""
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    kind = body.get("kind")
    if kind not in KINDS:
        raise HTTPException(422, f"kind must be one of: {', '.join(KINDS)}")
    horse = await require_provider_horse_access(db, user, body.get("horse_id"))
    text = _text(body.get("text"), "text", TEXT_LIMIT, required=kind != "medication")
    medication = _medication(body.get("medication")) if kind == "medication" else None
    if kind != "medication" and body.get("medication") is not None:
        raise HTTPException(422, "Only a medication recommendation carries medication fields.")
    from core import provider_visits as pv   # at call time: harnesses stub core modules
    from core.authorship import author_snapshot
    author = await author_snapshot(db, user, org_name=await pv.practice_name(db, user))
    horse_id = horse.get("id")
    now = _now()
    row = {
        **author,
        "id": f"prec_{uuid.uuid4().hex[:24]}", "horse_id": horse_id, "horse_name": horse.get("name"),
        "barn_id": horse.get("barn_id"), "provider_user_id": user["id"], "kind": kind, "text": text,
        "medication": medication, "status": OPEN, "open_key": f"{user['id']}:{horse_id}:{kind}",
        "owner_decision": None, "management_decision": None, "decided_at": None, "withdrawn_at": None,
        "decline_explanation": None, "created_at": now, "updated_at": now, "version": 1,
    }
    await ensure_indexes(db)
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        raise HTTPException(409, f"You already have an open {KIND_LABELS[kind].lower()} recommendation for this horse. "
                                 "Withdraw it first, or wait for a decision.") from None
    return provider_view(row)


async def mine(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The provider's own recommendations with their status (20c), newest first."""
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    rows = await db[COLLECTION].find({"provider_user_id": user.get("id")}, {"_id": 0}).sort("created_at", -1).to_list(200)
    return [provider_view(r) for r in rows]


async def withdraw(db, user: Dict[str, Any], recommendation_id: str) -> Dict[str, Any]:
    """The provider may withdraw their own open recommendation (20c). A decided one stays as decided."""
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    if not isinstance(recommendation_id, str):
        raise HTTPException(404, "Recommendation not found")
    now = _now()
    done = await db[COLLECTION].update_one(
        {"id": recommendation_id, "provider_user_id": user.get("id"), "status": OPEN},
        {"$set": {"status": WITHDRAWN, "withdrawn_at": now, "updated_at": now, "open_key": None}, "$inc": {"version": 1}})
    row = await db[COLLECTION].find_one({"id": recommendation_id, "provider_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Recommendation not found")
    if not done.modified_count:
        raise HTTPException(409, "This recommendation has already been decided, withdrawn or combined with another.")
    return provider_view(row)


async def tell_merged(db, recommendation_id: str) -> None:
    """After a horse merge closed this recommendation into the provider's open one on the kept horse: tell the provider,
    once (a stable id), then mark it told. Only while the feature is on, since the page it points to is off otherwise;
    until then it stays untold and the merge sweep (core/horse_merge_run.sweep) tells them once it is on."""
    if not enabled():
        return
    row = await db[COLLECTION].find_one({"id": recommendation_id, "status": MERGED},
                                        {"_id": 0, "provider_user_id": 1, "barn_id": 1, "kind": 1, "horse_name": 1,
                                         "merged_into": 1})
    if not row:
        return
    held = await db[COLLECTION].find_one({"id": row.get("merged_into")}, {"_id": 0, "horse_id": 1, "horse_name": 1}) or {}
    kind = KIND_LABELS.get(row.get("kind"), "care").lower()
    horse = held.get("horse_name") or row.get("horse_name") or "a horse"
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    now = _now()
    notice_id = f"prec_merged_{recommendation_id}"
    try:
        await in_app_notices.insert_one(db, {
            "_id": notice_id, "id": notice_id, "user_id": row.get("provider_user_id"), "barn_id": row.get("barn_id"),
            "event_id": recommendation_id,
            "event_type": "provider.recommendation.merged", "category": "providers",
            "title": f"Two of your {kind} recommendations for {horse} were combined",
            # Only what was true when the merge committed: the one it closed into may be decided or withdrawn by the time
            # a late notice (the sweep) is read, so this never says it is still open.
            "summary": (f"The barn merged a duplicate profile into {horse}'s. You already had an open {kind} "
                        f"recommendation for {horse}, so the one on the duplicate was combined into it."),
            "link": "/service-provider/recommendations", "link_label": "Open", "task_id": None,
            "subject_horse_ids": [h for h in (held.get("horse_id"),) if h], "occurred_at": now, "read_at": None,
            "created_at": now})
    except DuplicateKeyError:
        pass   # told already
    except Exception:  # noqa: BLE001 - the close stands; the sweep tries again
        logging.getLogger(__name__).exception("Merged-recommendation notice failed for %s", recommendation_id)
        return
    await db[COLLECTION].update_one({"id": recommendation_id, "merge_told": False}, {"$set": {"merge_told": True}})
