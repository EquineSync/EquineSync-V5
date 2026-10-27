"""Rider health consent ledger and observation store (FF-48-R005, rider half).

Founder decisions, 26 Oct 2026: rider health through iOS HealthKit and an
Apple Watch workout session is the initial-launch focus; horse and other
sensors, Android Health Connect and other watches are deferred. This module is
the server half only. The native HealthKit/watch capture is not built.

Switch: ``AI_FEATURES`` must name ``rider_health``; off, every route is 404.

Rules this module keeps:
- Rider health is the person's own data. It is stored by user, never by barn,
  and no staff, trainer, owner or guardian read path exists.
- Consent is per data type and purpose, recorded as append-only events with
  the exact consent text version. Only an adult may consent for themself. A
  minor, or a person whose age is unknown, is refused: a guardian's health
  consent needs Identity's guardian authority scope, which does not exist yet.
- The consent text is a placeholder until legal review. Consents given to the
  placeholder never carry over: a newly published text version requires the
  person to consent again.
- Each write rechecks consent for every data type it stores. Revoking stops
  collection; deletion is a separate, explicit request.
- Values are observations with fixed units. Nothing here interprets them, and
  a session is never evidence that a ride or training session happened.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import ai_features

CONSENT_EVENTS = "rider_health_consent_events"
CONSENT_STATE = "rider_health_consent_state"
SESSIONS = "rider_health_sessions"
SAMPLES = "rider_health_samples"

PURPOSE = "ride_session_observations"
# Canonical unit per data type, with a plausible range for one sample.
DATA_TYPES = {
    "workout": {"unit": None, "label": "Ride sessions (start, stop, pauses)"},
    "heart_rate": {"unit": "count/min", "min": 20, "max": 250, "label": "Heart rate"},
    "active_energy": {"unit": "kcal", "min": 0, "max": 2000, "label": "Active energy"},
}
SAMPLE_TYPES = {k for k, v in DATA_TYPES.items() if v["unit"]}
PLATFORMS = {"ios_healthkit"}
DEVICES = {"apple_watch", "iphone"}
MAX_SAMPLES_PER_REQUEST = 500
MAX_SEGMENTS = 50

# Placeholder until legal review (COPPA, Washington My Health My Data, FTC
# Health Breach Notification Rule). Publishing an approved text means adding a
# new version here and pointing CURRENT_TEXT_VERSION at it.
CONSENT_TEXTS = {
    "rider-health-placeholder-v0": {
        "status": "placeholder_pending_legal_review",
        "text": ("PLACEHOLDER pending legal review. EquineSync would store the heart rate, active energy and "
                 "ride session times you choose to share from Apple Health, only for you to see your own rides. "
                 "You can stop sharing or delete this data at any time."),
    },
}
CURRENT_TEXT_VERSION = "rider-health-placeholder-v0"

_indexed = False


def enabled() -> bool:
    return ai_features.enabled(ai_features.RIDER_HEALTH)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def fail(code: str, message: str, status: int = 409):
    raise HTTPException(status, {"code": code, "message": message})


async def ensure_indexes(db) -> None:
    global _indexed
    if _indexed:
        return
    await db[CONSENT_EVENTS].create_index([("subject_user_id", 1), ("request_id", 1)], unique=True,
                                          name="rider_health_consent_request")
    await db[CONSENT_STATE].create_index([("subject_user_id", 1), ("data_type", 1), ("purpose", 1)], unique=True,
                                         name="rider_health_consent_key")
    await db[SESSIONS].create_index([("user_id", 1), ("client_session_id", 1)], unique=True,
                                    name="rider_health_session_client_id")
    await db[SAMPLES].create_index([("user_id", 1), ("source_sample_id", 1)], unique=True,
                                   name="rider_health_sample_source_id")
    await db[SAMPLES].create_index([("user_id", 1), ("session_id", 1)], name="rider_health_samples_by_session")
    _indexed = True


async def current_person(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """Fresh account row; refuses anything but an active adult."""
    from core.minor_safety import MINOR_STATUS_ADULT, minor_status_for_student
    row = await db.users.find_one({"id": (user or {}).get("id")}, {"_id": 0, "password_hash": 0})
    if not row or row.get("disabled") or str(row.get("status") or row.get("account_status") or "").lower() in {
            "disabled", "suspended", "deleted"}:
        fail("rider_health_account_unavailable", "This account cannot use rider health.", 403)
    if minor_status_for_student(row) != MINOR_STATUS_ADULT:
        # Fail closed: unknown age counts as a minor.
        fail("rider_health_guardian_consent_unavailable",
             "Rider health is only available to adults for now. A guardian consent path is not available yet.", 403)
    return row


# ---------------------------------------------------------------- consents

async def consent_states(db, user_id: str) -> List[Dict[str, Any]]:
    rows = await db[CONSENT_STATE].find({"subject_user_id": user_id, "purpose": PURPOSE}, {"_id": 0}).to_list(20)
    by_type = {r["data_type"]: r for r in rows}
    out = []
    for data_type, spec in DATA_TYPES.items():
        row = by_type.get(data_type) or {}
        out.append({"data_type": data_type, "label": spec["label"], "purpose": PURPOSE,
                    "state": row.get("action") or "not_given",
                    "consent_text_version": row.get("consent_text_version"),
                    "effective": _effective(row), "updated_at": row.get("updated_at")})
    return out


def _effective(row: Optional[Dict[str, Any]]) -> bool:
    # A grant counts only for the text currently published.
    return bool(row and row.get("action") == "grant" and row.get("consent_text_version") == CURRENT_TEXT_VERSION)


async def record_consent(db, person: Dict[str, Any], *, request_id: str, data_type: str, action: str,
                         consent_text_version: Optional[str]) -> Dict[str, Any]:
    if data_type not in DATA_TYPES:
        fail("rider_health_unknown_data_type", "Unknown health data type.", 422)
    if action not in {"grant", "revoke"}:
        fail("rider_health_unknown_action", "Use grant or revoke.", 422)
    if action == "grant" and consent_text_version != CURRENT_TEXT_VERSION:
        fail("rider_health_consent_text_changed", "Read the current consent text and consent again.", 409)
    await ensure_indexes(db)
    stamp = now()
    text = CONSENT_TEXTS.get(consent_text_version or "") or {}
    event = {"id": "rhc_" + uuid.uuid4().hex, "subject_user_id": person["id"], "request_id": request_id,
             "data_type": data_type, "purpose": PURPOSE, "action": action,
             "granted_by_user_id": person["id"], "relation": "self",
             "consent_text_version": consent_text_version if action == "grant" else None,
             "consent_text_status": text.get("status") if action == "grant" else None,
             "created_at": stamp}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[CONSENT_EVENTS].insert_one(dict(event))
    except DuplicateKeyError:
        prior = await db[CONSENT_EVENTS].find_one({"subject_user_id": person["id"], "request_id": request_id}, {"_id": 0})
        if not prior or (prior["data_type"], prior["action"], prior.get("consent_text_version")) != (
                data_type, action, event["consent_text_version"]):
            fail("rider_health_request_conflict", "This request id was used for a different consent change.")
        return prior
    await db[CONSENT_STATE].update_one(
        {"subject_user_id": person["id"], "data_type": data_type, "purpose": PURPOSE},
        {"$set": {"action": action, "event_id": event["id"], "consent_text_version": event["consent_text_version"],
                  "consent_text_status": event["consent_text_status"], "updated_at": stamp}},
        upsert=True)
    return event


async def require_consent(db, user_id: str, data_types) -> None:
    rows = await db[CONSENT_STATE].find(
        {"subject_user_id": user_id, "purpose": PURPOSE, "data_type": {"$in": sorted(set(data_types))}},
        {"_id": 0}).to_list(20)
    have = {r["data_type"] for r in rows if _effective(r)}
    missing = sorted(set(data_types) - have)
    if missing:
        raise HTTPException(403, {"code": "rider_health_consent_required",
                                  "message": "Sharing is off for: " + ", ".join(DATA_TYPES[m]["label"] for m in missing) + ".",
                                  "data_types": missing})


# ---------------------------------------------------------------- sessions

def _project(session: Dict[str, Any], counts: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    segments = sorted(session.get("segments") or [], key=lambda s: s["started_at"])
    gaps = []
    for before, after in zip(segments, segments[1:]):
        if before.get("ended_at") and before["ended_at"] < after["started_at"]:
            gaps.append({"from": before["ended_at"], "to": after["started_at"]})
    return {k: session.get(k) for k in ("id", "client_session_id", "source", "started_at", "ended_at", "state",
                                        "created_at", "updated_at")} | {
        "segments": segments, "missing_segments": gaps, "sample_counts": counts or {},
        "basis": "observation", "proves_ride_occurred": False, "training_record_id": None}


async def open_session(db, person, *, client_session_id: str, platform: str, device: str,
                       started_at: str, app_version: Optional[str]) -> Dict[str, Any]:
    if platform not in PLATFORMS or device not in DEVICES:
        fail("rider_health_unsupported_source", "Only iOS HealthKit from an iPhone or Apple Watch is supported.", 422)
    await require_consent(db, person["id"], ["workout"])
    await ensure_indexes(db)
    stamp = now()
    row = {"id": "rhs_" + uuid.uuid4().hex, "user_id": person["id"], "client_session_id": client_session_id,
           "source": {"platform": platform, "device": device, "app_version": app_version},
           "started_at": started_at, "ended_at": None, "state": "open", "segments": [],
           "created_at": stamp, "updated_at": stamp}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[SESSIONS].insert_one(dict(row))
    except DuplicateKeyError:
        row = await db[SESSIONS].find_one({"user_id": person["id"], "client_session_id": client_session_id}, {"_id": 0})
    return _project(row)


async def own_session(db, person, session_id: str) -> Dict[str, Any]:
    row = await db[SESSIONS].find_one({"id": session_id, "user_id": person["id"]}, {"_id": 0})
    if not row:
        fail("rider_health_session_unavailable", "Session not found.", 404)
    return row


async def put_segment(db, person, session_id: str, *, segment_id: str, started_at: str,
                      ended_at: Optional[str], state: str) -> Dict[str, Any]:
    if state not in {"open", "complete", "partial"}:
        fail("rider_health_bad_segment_state", "Use open, complete or partial.", 422)
    if ended_at and ended_at < started_at:
        fail("rider_health_bad_segment_time", "A segment cannot end before it starts.", 422)
    await require_consent(db, person["id"], ["workout"])
    session = await own_session(db, person, session_id)
    if session["state"] != "open":
        fail("rider_health_session_closed", "This session is closed.")
    segments = list(session.get("segments") or [])
    existing = next((s for s in segments if s["id"] == segment_id), None)
    if existing:
        if existing["state"] != "open":
            if (existing["started_at"], existing.get("ended_at"), existing["state"]) == (started_at, ended_at, state):
                return _project(session)  # exact replay
            fail("rider_health_segment_final", "This segment is already final.")
        existing.update(started_at=started_at, ended_at=ended_at, state=state)
    else:
        if len(segments) >= MAX_SEGMENTS:
            fail("rider_health_segment_limit", "This session has too many segments.", 422)
        segments.append({"id": segment_id, "started_at": started_at, "ended_at": ended_at, "state": state})
    result = await db[SESSIONS].update_one(
        {"id": session_id, "user_id": person["id"], "updated_at": session["updated_at"], "state": "open"},
        {"$set": {"segments": segments, "updated_at": now()}})
    if result.matched_count != 1:
        fail("rider_health_session_changed", "The session changed. Retry.")
    return _project(await own_session(db, person, session_id))


async def add_samples(db, person, session_id: str, *, segment_id: str, samples: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not samples or len(samples) > MAX_SAMPLES_PER_REQUEST:
        fail("rider_health_sample_batch", f"Send 1 to {MAX_SAMPLES_PER_REQUEST} samples.", 422)
    types = {s.get("data_type") for s in samples}
    if not types <= SAMPLE_TYPES:
        fail("rider_health_unknown_data_type", "Unknown health data type.", 422)
    await require_consent(db, person["id"], types)
    session = await own_session(db, person, session_id)
    if not any(s["id"] == segment_id for s in session.get("segments") or []):
        fail("rider_health_segment_unavailable", "Create the segment before sending its samples.", 404)
    from pymongo.errors import DuplicateKeyError
    stamp, stored, duplicate, conflicts = now(), 0, 0, []
    for s in samples:
        spec = DATA_TYPES[s["data_type"]]
        if s.get("unit") != spec["unit"]:
            fail("rider_health_unit_mismatch", f"{spec['label']} must be sent in {spec['unit']}.", 422)
        value = s.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not spec["min"] <= value <= spec["max"]:
            fail("rider_health_value_out_of_range", f"{spec['label']} value is outside the plausible range.", 422)
        row = {"id": "rhx_" + uuid.uuid4().hex, "user_id": person["id"], "session_id": session_id,
               "segment_id": segment_id, "data_type": s["data_type"], "unit": spec["unit"], "value": value,
               "start_at": s["start_at"], "end_at": s.get("end_at") or s["start_at"],
               "source_sample_id": s["source_sample_id"], "basis": "observation", "created_at": stamp}
        try:
            await db[SAMPLES].insert_one(row)
            stored += 1
        except DuplicateKeyError:
            prior = await db[SAMPLES].find_one({"user_id": person["id"], "source_sample_id": s["source_sample_id"]}, {"_id": 0})
            same = prior and all(prior.get(k) == row[k] for k in ("session_id", "data_type", "value", "start_at", "end_at"))
            if same:
                duplicate += 1
            else:
                conflicts.append(s["source_sample_id"])  # never overwritten
    return {"stored": stored, "duplicates": duplicate, "conflicts": conflicts}


async def close_session(db, person, session_id: str, *, ended_at: str) -> Dict[str, Any]:
    session = await own_session(db, person, session_id)
    if session["state"] == "closed":
        if session.get("ended_at") == ended_at:
            return await read_session(db, person, session_id)
        fail("rider_health_session_closed", "This session is already closed.")
    if ended_at < session["started_at"]:
        fail("rider_health_bad_session_time", "A session cannot end before it starts.", 422)
    segments = [dict(s, state="partial") if s["state"] == "open" else s for s in session.get("segments") or []]
    await db[SESSIONS].update_one({"id": session_id, "user_id": person["id"], "state": "open"},
                                  {"$set": {"state": "closed", "ended_at": ended_at, "segments": segments,
                                            "updated_at": now()}})
    return await read_session(db, person, session_id)


async def read_session(db, person, session_id: str) -> Dict[str, Any]:
    session = await own_session(db, person, session_id)
    counts = {}
    for data_type in SAMPLE_TYPES:
        counts[data_type] = await db[SAMPLES].count_documents(
            {"user_id": person["id"], "session_id": session_id, "data_type": data_type})
    return _project(session, counts)


async def list_sessions(db, person, limit: int = 50) -> List[Dict[str, Any]]:
    rows = await db[SESSIONS].find({"user_id": person["id"]}, {"_id": 0}).sort("started_at", -1).limit(limit).to_list(limit)
    return [_project(r) for r in rows]


async def delete_data(db, person, *, request_id: str, data_types: List[str]) -> Dict[str, Any]:
    """Explicit deletion. Sample types delete their samples; workout deletes
    sessions and every sample in them. The consent ledger keeps a record."""
    chosen = set(data_types or [])
    if not chosen or not chosen <= set(DATA_TYPES):
        fail("rider_health_unknown_data_type", "Choose the health data to delete.", 422)
    await ensure_indexes(db)
    deleted = {}
    if "workout" in chosen:
        deleted["samples"] = (await db[SAMPLES].delete_many({"user_id": person["id"]})).deleted_count
        deleted["sessions"] = (await db[SESSIONS].delete_many({"user_id": person["id"]})).deleted_count
    else:
        deleted["samples"] = (await db[SAMPLES].delete_many(
            {"user_id": person["id"], "data_type": {"$in": sorted(chosen)}})).deleted_count
    from pymongo.errors import DuplicateKeyError
    try:
        await db[CONSENT_EVENTS].insert_one({"id": "rhd_" + uuid.uuid4().hex, "subject_user_id": person["id"],
            "request_id": request_id, "action": "delete_data", "data_types": sorted(chosen), "purpose": PURPOSE,
            "deleted_counts": deleted, "granted_by_user_id": person["id"], "relation": "self", "created_at": now()})
    except DuplicateKeyError:
        pass  # a replayed deletion request; deleting again is harmless
    return {"deleted": deleted, "data_types": sorted(chosen)}
