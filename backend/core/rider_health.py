"""Rider health consent ledger and observation store (FF-48-R005, rider half).

Founder decisions, 26 Oct 2026: rider health through iOS HealthKit and an
Apple Watch workout session is the initial-launch focus; horse and other
sensors, Android Health Connect and other watches were deferred then.
Q25, 27 Dec 2026: in scope, built after iPhone and Apple Watch. None of them is
built yet. This module is the server half only. The native HealthKit/watch capture is not built.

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

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import ai_features

CONSENT_EVENTS = "rider_health_consent_events"
CONSENT_STATE = "rider_health_consent_state"
CONSENT_SEQ = "rider_health_consent_seq"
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
# FF-48-R005 PR A: the rider's own corrections and what the device reported it may read, kept on the session (so the
# export and the account deletion cover them with it).
MAX_CORRECTIONS = 50
MAX_PERMISSION_REPORTS = 50
PERMISSION_STATUSES = {"granted", "denied", "not_determined"}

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
    # Consent changes and deletions are separate request-id namespaces.
    await db[CONSENT_EVENTS].create_index([("subject_user_id", 1), ("kind", 1), ("request_id", 1)], unique=True,
                                          name="rider_health_event_request")
    await db[CONSENT_STATE].create_index([("subject_user_id", 1), ("data_type", 1), ("purpose", 1)], unique=True,
                                         name="rider_health_consent_key")
    await db[SESSIONS].create_index([("user_id", 1), ("client_session_id", 1)], unique=True,
                                    name="rider_health_session_client_id")
    await db[SAMPLES].create_index([("user_id", 1), ("source_sample_id", 1)], unique=True,
                                   name="rider_health_sample_source_id")
    await db[SAMPLES].create_index([("user_id", 1), ("session_id", 1)], name="rider_health_samples_by_session")
    # The read-back screen: a ride's readings in time order without an in-memory sort, and counts by type answered
    # from the index (the list of rides, read_session).
    await db[SAMPLES].create_index([("user_id", 1), ("session_id", 1), ("start_at", 1), ("data_type", 1)],
                                   name="rider_health_samples_in_order")
    await db[SAMPLES].create_index([("user_id", 1), ("session_id", 1), ("data_type", 1), ("segment_id", 1)],
                                   name="rider_health_samples_by_type")
    _indexed = True


async def own_account(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """The signed-in person's own row, whatever its status or age.

    Used only for stopping and removing: revoking consent and deleting data
    must work in exactly the states where granting and collecting do not."""
    row = await db.users.find_one({"id": (user or {}).get("id")}, {"_id": 0, "id": 1})
    if not row:
        fail("rider_health_account_unavailable", "This account cannot use rider health.", 403)
    return row


async def current_person(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """Fresh account row; refuses anything but an active adult (grant and collect)."""
    from core.minor_safety import MINOR_STATUS_ADULT, minor_status_for_student
    row = await db.users.find_one({"id": (user or {}).get("id")}, {"_id": 0, "password_hash": 0})
    if not row or row.get("disabled") or str(row.get("status") or row.get("account_status") or "").lower() in {
            "disabled", "suspended", "deleted"}:
        fail("rider_health_account_unavailable", "This account cannot use rider health.", 403)
    if minor_status_for_student(row) != MINOR_STATUS_ADULT:
        # Fail closed: unknown age counts as a minor.
        fail("rider_health_guardian_consent_unavailable",
             "Rider Health is only available to adults for now. A guardian consent path is not available yet.", 403)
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


async def _next_seq(db, subject_user_id: str) -> int:
    if not await db[CONSENT_SEQ].find_one({"_id": subject_user_id}, {"_id": 1}):
        # core/retention removes the counter 90 days after the account's deletion. If it is ever needed again (the
        # account deleted again, or a late retry), it carries on from the ledger's highest number, never from 1.
        top = await db[CONSENT_EVENTS].find({"subject_user_id": subject_user_id, "seq": {"$exists": True}},
                                            {"_id": 0, "seq": 1}).sort("seq", -1).to_list(1)
        if top:
            from pymongo.errors import DuplicateKeyError
            try:
                await db[CONSENT_SEQ].insert_one({"_id": subject_user_id, "seq": int(top[0]["seq"])})
            except DuplicateKeyError:
                pass  # another writer seeded or took it first; the $inc below carries on from there
    row = await db[CONSENT_SEQ].find_one_and_update(
        {"_id": subject_user_id}, {"$inc": {"seq": 1}}, upsert=True, return_document=True)
    return int(row["seq"])


async def _apply_state(db, event: Dict[str, Any]) -> None:
    """Make the state match this event unless a later event already did.

    The guard on seq makes the state follow event order, not write order, and
    lets a retried request re-apply a state write that was lost."""
    from pymongo.errors import DuplicateKeyError
    key = {"subject_user_id": event["subject_user_id"], "data_type": event["data_type"], "purpose": PURPOSE}
    guard = {**key, "$or": [{"seq": {"$lt": event["seq"]}}, {"seq": {"$exists": False}}]}
    change = {"$set": {"action": event["action"], "event_id": event["id"], "seq": event["seq"],
                       "consent_text_version": event["consent_text_version"],
                       "consent_text_status": event["consent_text_status"], "updated_at": event["created_at"]}}
    try:
        await db[CONSENT_STATE].update_one(guard, change, upsert=True)
    except DuplicateKeyError:
        # Another event created the state doc first. It may be older (a racing
        # first grant) or newer; the guarded update decides, now without upsert.
        await db[CONSENT_STATE].update_one(guard, change)
    await _stamp_retention_from(db, key, at=event["created_at"])


async def _holds_data(db, subject_user_id: str, data_type: str) -> bool:
    """Whether readings of this type collected for the person may still be stored."""
    if data_type == "workout":
        return bool(await db[SESSIONS].find_one({"user_id": subject_user_id}, {"_id": 1}))
    if await db[SAMPLES].find_one({"user_id": subject_user_id, "data_type": data_type}, {"_id": 1}):
        return True
    # Figures a confirmed ride copied from these readings are this type's data too (FF-48-R005): while any remain,
    # the grant that authorized them is still relied on and its retention clock does not start.
    return bool(await db[SESSIONS].find_one({"user_id": subject_user_id,
                                             f"confirmed_ride.values.{data_type}": {"$exists": True}}, {"_id": 1}))


async def _stamp_retention_from(db, key: Dict[str, Any], *, at: str) -> None:
    """Mark when each consent event stops being relied on (core/retention keeps the ledger seven years from it).

    A revoke authorizes nothing, so it counts from when it was made (stamped at
    insert; this catches any that missed it). A grant is relied on while it is
    in force and while readings of its type may still be stored, since a
    revoke stops collection but deletes nothing: it is stamped only once a
    later event for the same person, type and purpose (in seq order) has
    replaced it and none of that type's data remains, with the later of the
    replacing event and ``at`` (the deletion or event that made it so). A grant
    still in force, or whose data is still stored, has no retention_from and is
    never a retention candidate. Each stamp is written once and never moved."""
    rows = await db[CONSENT_EVENTS].find(
        {**key, "kind": "consent"}, {"_id": 0, "id": 1, "seq": 1, "action": 1, "created_at": 1, "retention_from": 1},
    ).sort("seq", 1).to_list(None)
    data_gone = None
    for i, row in enumerate(rows):
        if row.get("retention_from"):
            continue
        if row.get("action") == "grant":
            if i + 1 >= len(rows):
                continue  # still in force
            if data_gone is None:
                data_gone = not await _holds_data(db, key["subject_user_id"], key["data_type"])
            if not data_gone:
                continue  # what it authorized may still be stored
            stamp = max(rows[i + 1]["created_at"], at)
        else:
            stamp = row["created_at"]
        await db[CONSENT_EVENTS].update_one({"id": row["id"], "retention_from": {"$exists": False}},
                                            {"$set": {"retention_from": stamp}})


async def _stamp_after_deletion(db, subject_user_id: str, at: str) -> None:
    """Readings were deleted: grants they kept relied on may now count down from this moment."""
    for data_type in DATA_TYPES:
        await _stamp_retention_from(db, {"subject_user_id": subject_user_id, "data_type": data_type,
                                         "purpose": PURPOSE}, at=at)


async def record_consent(db, person: Dict[str, Any], *, request_id: str, data_type: str, action: str,
                         consent_text_version: Optional[str]) -> tuple[Dict[str, Any], bool]:
    """Returns (event, newly_recorded)."""
    if data_type not in DATA_TYPES:
        fail("rider_health_unknown_data_type", "Unknown health data type.", 422)
    if action not in {"grant", "revoke"}:
        fail("rider_health_unknown_action", "Use grant or revoke.", 422)
    await ensure_indexes(db)
    prior = await db[CONSENT_EVENTS].find_one(
        {"subject_user_id": person["id"], "kind": "consent", "request_id": request_id}, {"_id": 0})
    if prior is None:
        if action == "grant" and consent_text_version != CURRENT_TEXT_VERSION:
            fail("rider_health_consent_text_changed", "Read the current consent text and consent again.", 409)
        text = CONSENT_TEXTS.get(consent_text_version or "") or {}
        event = {"id": "rhc_" + uuid.uuid4().hex, "kind": "consent", "subject_user_id": person["id"],
                 "request_id": request_id, "data_type": data_type, "purpose": PURPOSE, "action": action,
                 "granted_by_user_id": person["id"], "relation": "self",
                 "consent_text_version": consent_text_version if action == "grant" else None,
                 "consent_text_status": text.get("status") if action == "grant" else None,
                 "seq": await _next_seq(db, person["id"]), "created_at": now()}
        if action == "revoke":
            event["retention_from"] = event["created_at"]  # a revoke authorizes nothing: it counts from now
        from pymongo.errors import DuplicateKeyError
        try:
            await db[CONSENT_EVENTS].insert_one(dict(event))
            await _apply_state(db, event)
            return event, True
        except DuplicateKeyError:
            prior = await db[CONSENT_EVENTS].find_one(
                {"subject_user_id": person["id"], "kind": "consent", "request_id": request_id}, {"_id": 0})
    expected = consent_text_version if action == "grant" else None
    if not prior or (prior.get("data_type"), prior.get("action"), prior.get("consent_text_version")) != (
            data_type, action, expected):
        fail("rider_health_request_conflict", "This request id was used for a different consent change.")
    await _apply_state(db, prior)  # repairs a state write lost after the event was recorded
    return prior, False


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
        "corrections": list(session.get("corrections") or []), "effective": _effective_times(session),
        "source_permissions": _permissions(session), "confirmed_ride": session.get("confirmed_ride"),
        "corrected_since_confirmed": _corrected_since_confirmed(session),
        "basis": "observation", "proves_ride_occurred": False, "training_record_id": None}


def _corrected_since_confirmed(session: Dict[str, Any]) -> bool:
    """A correction made after the rider confirmed: the confirmed ride shows the times before it. Only corrections:
    a late reading or a deletion is not flagged here (a deletion removes its type from the confirmed ride)."""
    confirmed = (session.get("confirmed_ride") or {}).get("confirmed_at")
    return bool(confirmed) and any(c["created_at"] > confirmed for c in session.get("corrections") or [])


def _gaps(segments: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    ordered = sorted(segments, key=lambda s: s["started_at"])
    return [{"from": a["ended_at"], "to": b["started_at"]} for a, b in zip(ordered, ordered[1:])
            if a.get("ended_at") and a["ended_at"] < b["started_at"]]


def _effective_times(session: Dict[str, Any]) -> Dict[str, Any]:
    """The session's times with the rider's corrections applied in order. The stored times stay as recorded."""
    started, ended = session.get("started_at"), session.get("ended_at")
    segments = {seg["id"]: {"id": seg["id"], "started_at": seg["started_at"], "ended_at": seg.get("ended_at"),
                            "state": seg.get("state")} for seg in session.get("segments") or []}
    for c in session.get("corrections") or []:
        if c["target"] == "session":
            started, ended = c["after"]["started_at"], c["after"]["ended_at"]
        elif c.get("segment_id") in segments:
            segments[c["segment_id"]].update(started_at=c["after"]["started_at"], ended_at=c["after"]["ended_at"])
    ordered = sorted(segments.values(), key=lambda s: s["started_at"])
    return {"started_at": started, "ended_at": ended, "segments": ordered, "missing_segments": _gaps(ordered),
            "corrected": bool(session.get("corrections"))}


def _permissions(session: Dict[str, Any]) -> Dict[str, Any]:
    """The latest status the device reported for each type, and every report in order. Separate from consent: a
    permission is what iOS lets the app read; consent is what the rider agreed EquineSync may store."""
    latest: Dict[str, Dict[str, Any]] = {}
    for report in session.get("source_permissions") or []:  # arrival order
        for data_type, status in report["statuses"].items():
            # By when the device reported it, not when it arrived: a delayed older report never replaces a newer
            # one. Equal times: the later arrival wins.
            if data_type not in latest or report["reported_at"] >= latest[data_type]["reported_at"]:
                latest[data_type] = {"status": status, "reported_at": report["reported_at"]}
    return {"latest": latest, "reports": list(session.get("source_permissions") or [])}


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
        prior = await db[SESSIONS].find_one({"user_id": person["id"], "client_session_id": client_session_id}, {"_id": 0})
        if not prior or (prior["source"]["platform"], prior["source"]["device"], prior["started_at"]) != (
                platform, device, started_at):
            fail("rider_health_request_conflict", "This session id was used for a different session.")
        row = prior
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


def _validate_sample(s: Dict[str, Any]) -> Dict[str, Any]:
    spec = DATA_TYPES[s["data_type"]]
    if s.get("unit") != spec["unit"]:
        fail("rider_health_unit_mismatch", f"{spec['label']} must be sent in {spec['unit']}.", 422)
    value = s.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not spec["min"] <= value <= spec["max"]:
        fail("rider_health_value_out_of_range", f"{spec['label']} value is outside the plausible range.", 422)
    end_at = s.get("end_at") or s["start_at"]
    if end_at < s["start_at"]:
        fail("rider_health_bad_sample_time", "A sample cannot end before it starts.", 422)
    return spec


async def add_samples(db, person, session_id: str, *, segment_id: str, samples: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Samples may arrive after a session closes (HealthKit syncs late), but
    always into an existing segment of one's own session."""
    if not samples or len(samples) > MAX_SAMPLES_PER_REQUEST:
        fail("rider_health_sample_batch", f"Send 1 to {MAX_SAMPLES_PER_REQUEST} samples.", 422)
    types = {s.get("data_type") for s in samples}
    if not types <= SAMPLE_TYPES:
        fail("rider_health_unknown_data_type", "Unknown health data type.", 422)
    specs = [_validate_sample(s) for s in samples]  # the whole batch, before any write
    needed = types | {"workout"}  # samples belong to a ride session
    await require_consent(db, person["id"], needed)
    session = await own_session(db, person, session_id)
    if not any(seg["id"] == segment_id for seg in session.get("segments") or []):
        fail("rider_health_segment_unavailable", "Create the segment before sending its samples.", 404)
    from pymongo.errors import DuplicateKeyError
    stamp, inserted, duplicate, conflicts = now(), [], 0, []
    for s, spec in zip(samples, specs):
        row = {"id": "rhx_" + uuid.uuid4().hex, "user_id": person["id"], "session_id": session_id,
               "segment_id": segment_id, "data_type": s["data_type"], "unit": spec["unit"], "value": s["value"],
               "start_at": s["start_at"], "end_at": s.get("end_at") or s["start_at"],
               "source_sample_id": s["source_sample_id"], "basis": "observation",
               # As the device reported it (0 to 1), else none. A reading's quality, never a judgment about the rider.
               "confidence": s.get("confidence"), "created_at": stamp}
        try:
            await db[SAMPLES].insert_one(row)
            inserted.append(row["id"])
        except DuplicateKeyError:
            prior = await db[SAMPLES].find_one({"user_id": person["id"], "source_sample_id": s["source_sample_id"]}, {"_id": 0})
            same = prior and all(prior.get(k) == row[k]
                                 for k in ("session_id", "data_type", "value", "start_at", "end_at", "confidence"))
            if same:
                duplicate += 1
            else:
                conflicts.append(s["source_sample_id"])  # never overwritten
    # A revoke or a session deletion that landed during the batch wins: take
    # back this batch's rows.
    try:
        await require_consent(db, person["id"], needed)
        await own_session(db, person, session_id)
    except HTTPException:
        if inserted:
            await db[SAMPLES].delete_many({"user_id": person["id"], "id": {"$in": inserted}})
        raise
    return {"stored": len(inserted), "duplicates": duplicate, "conflicts": conflicts}


async def close_session(db, person, session_id: str, *, ended_at: str) -> Dict[str, Any]:
    session = await own_session(db, person, session_id)
    if session["state"] == "closed":
        if session.get("ended_at") == ended_at:
            return await read_session(db, person, session_id)
        fail("rider_health_session_closed", "This session is already closed.")
    if ended_at < session["started_at"]:
        fail("rider_health_bad_session_time", "A session cannot end before it starts.", 422)
    segments = [dict(s, state="partial") if s["state"] == "open" else s for s in session.get("segments") or []]
    result = await db[SESSIONS].update_one(
        {"id": session_id, "user_id": person["id"], "state": "open", "updated_at": session["updated_at"]},
        {"$set": {"state": "closed", "ended_at": ended_at, "segments": segments, "updated_at": now()}})
    if result.matched_count != 1:
        fail("rider_health_session_changed", "The session changed. Retry.")
    return await read_session(db, person, session_id)


async def read_session(db, person, session_id: str) -> Dict[str, Any]:
    session = await own_session(db, person, session_id)
    counts = {}
    for data_type in SAMPLE_TYPES:
        counts[data_type] = await db[SAMPLES].count_documents(
            {"user_id": person["id"], "session_id": session_id, "data_type": data_type})
    return _project(session, counts)


async def correct_session(db, person, session_id: str, *, request_id: str, target: str, segment_id: Optional[str],
                          started_at: str, ended_at: str, reason: str) -> Dict[str, Any]:
    """The rider corrects a closed session's start and stop, or one segment's (a pause recorded late, a missed
    stop). The recorded times are never overwritten: each correction keeps the times before and after, the reason,
    who made it and when, and ``effective`` applies them in order. Idempotent by request id."""
    if target not in {"session", "segment"} or (target == "segment") != bool(segment_id):
        fail("rider_health_bad_correction", "Correct the session, or one segment by its id.", 422)
    if ended_at < started_at:
        fail("rider_health_bad_correction_time", "A correction cannot end before it starts.", 422)
    reason = (reason or "").strip()
    if not reason:
        fail("rider_health_correction_reason", "Say why the times are being corrected.", 422)
    session = await own_session(db, person, session_id)
    corrections = list(session.get("corrections") or [])
    prior = next((c for c in corrections if c["request_id"] == request_id), None)
    asked = {"target": target, "segment_id": segment_id, "after": {"started_at": started_at, "ended_at": ended_at},
             "reason": reason}
    if prior:
        if {k: prior.get(k) for k in asked} == asked:
            return _project(session)  # exact replay, as the other writes answer one
        fail("rider_health_request_conflict", "This request id was used for a different correction.")
    await require_consent(db, person["id"], ["workout"])
    if session["state"] != "closed":
        fail("rider_health_session_open", "Close the session before correcting its times.")
    if len(corrections) >= MAX_CORRECTIONS:
        fail("rider_health_correction_limit", "This session has too many corrections.", 422)
    effective = _effective_times(session)
    if target == "segment":
        current = next((seg for seg in effective["segments"] if seg["id"] == segment_id), None)
        if not current:
            fail("rider_health_segment_unavailable", "Segment not found.", 404)
        before = {"started_at": current["started_at"], "ended_at": current.get("ended_at")}
        others = [seg for seg in effective["segments"] if seg["id"] != segment_id]
        inside = (effective["started_at"] <= started_at
                  and (not effective["ended_at"] or ended_at <= effective["ended_at"]))
        overlaps = any(started_at < (seg.get("ended_at") or seg["started_at"]) and seg["started_at"] < ended_at
                       for seg in others)
        if not inside or overlaps:
            fail("rider_health_correction_out_of_bounds",
                 "A segment stays inside the session and does not overlap another segment.", 422)
    else:
        before = {"started_at": effective["started_at"], "ended_at": effective["ended_at"]}
        if any(seg["started_at"] < started_at or (seg.get("ended_at") or seg["started_at"]) > ended_at
               for seg in effective["segments"]):
            fail("rider_health_correction_out_of_bounds", "The session must still contain every segment.", 422)
    corrections.append({"id": "rhk_" + uuid.uuid4().hex, "request_id": request_id, **asked, "before": before,
                        "by_user_id": person["id"], "created_at": now()})
    result = await db[SESSIONS].update_one(
        {"id": session_id, "user_id": person["id"], "updated_at": session["updated_at"]},
        {"$set": {"corrections": corrections, "updated_at": now()}})
    if result.matched_count != 1:
        fail("rider_health_session_changed", "The session changed. Retry.")
    return _project(await own_session(db, person, session_id))


async def report_permissions(db, person, session_id: str, *, reported_at: str,
                             statuses: Dict[str, str]) -> Dict[str, Any]:
    """What the device says the app may read for each type (iOS HealthKit authorization), as reported during a
    session. Appended, never edited. Only the types EquineSync knows, with the three statuses iOS has."""
    if not statuses or set(statuses) - set(DATA_TYPES) or set(statuses.values()) - PERMISSION_STATUSES:
        fail("rider_health_bad_permission_report", "Report granted, denied or not_determined for known types.", 422)
    session = await own_session(db, person, session_id)
    report = {"reported_at": reported_at, "statuses": dict(sorted(statuses.items()))}
    if report in (session.get("source_permissions") or []):
        return _project(session)  # exact replay
    await require_consent(db, person["id"], ["workout"])
    # One atomic append that leaves updated_at alone, so a report during a ride never makes a segment write or the
    # close retry (it is not part of what a ride draft's version covers).
    result = await db[SESSIONS].update_one(
        {"id": session_id, "user_id": person["id"], "source_permissions": {"$ne": report},
         f"source_permissions.{MAX_PERMISSION_REPORTS - 1}": {"$exists": False}},
        {"$push": {"source_permissions": report}})
    if result.matched_count != 1:
        fresh = await own_session(db, person, session_id)
        if report in (fresh.get("source_permissions") or []):
            return _project(fresh)
        fail("rider_health_permission_limit", "This session has too many permission reports.", 422)
    return _project(await own_session(db, person, session_id))


async def list_sessions(db, person, limit: int = 50) -> List[Dict[str, Any]]:
    rows = await db[SESSIONS].find({"user_id": person["id"]}, {"_id": 0}).sort("started_at", -1).limit(limit).to_list(limit)
    counts: Dict[str, Dict[str, int]] = {r["id"]: {t: 0 for t in sorted(SAMPLE_TYPES)} for r in rows}
    if rows:  # which types each listed ride saved, in one read
        async for g in db[SAMPLES].aggregate([
                {"$match": {"user_id": person["id"], "session_id": {"$in": sorted(counts)}}},
                {"$group": {"_id": {"session_id": "$session_id", "data_type": "$data_type"}, "n": {"$sum": 1}}}]):
            key = g["_id"]
            if key.get("session_id") in counts and key.get("data_type") in SAMPLE_TYPES:
                counts[key["session_id"]][key["data_type"]] = int(g["n"])
    return [_project(r, counts.get(r["id"])) for r in rows]


# One session's readings, for the person's own read-back screen. More than this many readings in one session (about
# five hours of one-second heart rate plus energy) comes back in part, with truncated: true.
READINGS_LIMIT = 20000


def _seconds(start: Optional[str], end: Optional[str]) -> Optional[int]:
    if not start or not end:
        return None
    try:
        return max(0, int((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()))
    except ValueError:
        return None


def _summary(readings: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Plain arithmetic over the stored readings: no zones, no judgement, no advice."""
    out: Dict[str, Any] = {}
    hr = [r["value"] for r in readings.get("heart_rate") or []]
    if hr:
        out["heart_rate"] = {"unit": DATA_TYPES["heart_rate"]["unit"], "count": len(hr), "min": min(hr),
                             "mean": round(sum(hr) / len(hr), 1), "max": max(hr)}
    energy = [r["value"] for r in readings.get("active_energy") or []]
    if energy:
        out["active_energy"] = {"unit": DATA_TYPES["active_energy"]["unit"], "count": len(energy),
                                "total": round(sum(energy), 1)}
    return out


async def _stored_counts(db, user_id: str, session_id: str) -> Dict[str, Dict[str, int]]:
    """How many readings of each type are stored, by segment, for one of the person's sessions."""
    out: Dict[str, Dict[str, int]] = {}
    async for g in db[SAMPLES].aggregate([
            {"$match": {"user_id": user_id, "session_id": session_id}},
            {"$group": {"_id": {"segment_id": "$segment_id", "data_type": "$data_type"}, "n": {"$sum": 1}}}]):
        key = g["_id"]
        if key.get("data_type") in SAMPLE_TYPES:
            out.setdefault(key.get("segment_id"), {})[key["data_type"]] = int(g["n"])
    return out


async def read_readings(db, person, session_id: str) -> Dict[str, Any]:
    """The person's own session with its readings, by segment and type, in time order, and per-segment and
    per-session min, mean and max (heart rate) and totals (active energy). Revoked types still show: revoking stops
    collection, and the readings stay the person's until they delete them. ``collecting`` says which types are being
    collected now. A ride with more than READINGS_LIMIT readings comes back in time order up to the limit, with
    ``truncated`` true and ``readings_cut`` on each segment whose readings were cut; ``sample_counts`` is always what is
    stored, as on the list and the session read, and ``returned_counts`` what came back."""
    await ensure_indexes(db)
    session = _project(await own_session(db, person, session_id))
    rows = await db[SAMPLES].find(
        {"user_id": person["id"], "session_id": session_id},
        {"_id": 0, "segment_id": 1, "data_type": 1, "value": 1, "start_at": 1, "end_at": 1, "confidence": 1},
    ).sort([("start_at", 1), ("data_type", 1)]).limit(READINGS_LIMIT + 1).to_list(READINGS_LIMIT + 1)
    truncated = len(rows) > READINGS_LIMIT
    stored = await _stored_counts(db, person["id"], session_id)
    by_segment: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    for row in rows[:READINGS_LIMIT]:
        if row.get("data_type") in SAMPLE_TYPES:
            by_segment.setdefault(row["segment_id"], {}).setdefault(row["data_type"], []).append(
                {"at": row["start_at"], "end_at": row.get("end_at") or row["start_at"], "value": row["value"],
                 "confidence": row.get("confidence")})
    every: Dict[str, List[Dict[str, Any]]] = {}
    segments = []
    for seg in session["segments"]:
        readings = by_segment.get(seg["id"]) or {}
        for data_type, values in readings.items():
            every.setdefault(data_type, []).extend(values)
        kept = {t: len(readings.get(t) or []) for t in SAMPLE_TYPES}
        # Only a truncated read cuts a segment: a late sync landing between the two reads is not a cut.
        cut = truncated and any(kept[t] < (stored.get(seg["id"]) or {}).get(t, 0) for t in SAMPLE_TYPES)
        segments.append({**seg, "duration_seconds": _seconds(seg.get("started_at"), seg.get("ended_at")),
                         "readings": readings, "summary": _summary(readings), "readings_cut": cut})
    stored_counts = {t: sum(by_type.get(t, 0) for by_type in stored.values()) for t in sorted(SAMPLE_TYPES)}
    returned = {t: len(every.get(t) or []) for t in sorted(SAMPLE_TYPES)}
    states = {s["data_type"]: s["effective"] for s in await consent_states(db, person["id"])}
    return {"session": {**session, "segments": segments, "sample_counts": stored_counts, "returned_counts": returned,
                        "duration_seconds": _seconds(session.get("started_at"), session.get("ended_at")),
                        "summary": _summary(every)},
            "collecting": {t: bool(states.get(t)) for t in DATA_TYPES}, "truncated": truncated}


RIDE_DRAFT_LABEL = "Observation, not proof: from your own device's readings. Not a judgement about you or your ride."
# Where a confirmed ride goes, true of the code (lead, 15 Nov 2026): the rider's own rider-health store, nowhere else.
CONFIRMED_RIDE_LABEL = "Saved to your rider health. Only you can see it."


async def ride_draft(db, person, session_id: str) -> Dict[str, Any]:
    """A ride draft from one of the person's closed sessions (FF-48-R005), built in code. No AI model reads it:
    health readings never leave EquineSync for a model provider, as the consent text promises they are only for
    the rider. Times use the rider's corrections; the readings are summed as stored. Every field names where it
    came from (the session, its segments, how many readings, the device), and the whole is an observation, never
    proof that a ride happened or a judgement about the rider. Reading it changes nothing."""
    data = await read_readings(db, person, session_id)
    session = data["session"]
    if session["state"] != "closed":
        fail("rider_health_session_open", "Close the session before drafting the ride.")
    effective = session["effective"]
    segments = effective["segments"]
    device = (session.get("source") or {}).get("device")
    counts = session.get("sample_counts") or {}

    def field(value, **provenance):
        return {"value": value, "provenance": {"session_id": session["id"], "device": device, "basis": "observation",
                                               **provenance}}

    every_segment = [seg["id"] for seg in segments]
    moving = [_seconds(seg["started_at"], seg.get("ended_at")) for seg in segments]
    summary = session.get("summary") or {}
    fields = {
        "started_at": field(effective["started_at"], corrected=effective["corrected"]),
        "ended_at": field(effective["ended_at"], corrected=effective["corrected"]),
        "duration_seconds": field(_seconds(effective["started_at"], effective["ended_at"]),
                                  corrected=effective["corrected"]),
        "moving_seconds": field(sum(m for m in moving if m is not None) if segments else None,
                                segment_ids=every_segment, open_segments=sum(1 for m in moving if m is None)),
        "pauses": field(len(effective["missing_segments"]), segment_ids=every_segment),
        "missing_segments": field(effective["missing_segments"], segment_ids=every_segment),
    }
    for data_type in sorted(SAMPLE_TYPES):
        if summary.get(data_type):
            fields[data_type] = field(summary[data_type], segment_ids=every_segment,
                                      readings=int(counts.get(data_type) or 0),
                                      readings_cut=bool(data.get("truncated")))
    # The version covers the figures the rider reads: a correction or a late reading that changes them changes it.
    # Permission reports are not confirmed and leave updated_at alone, so they do not.
    version = hashlib.sha256(json.dumps({"updated_at": session.get("updated_at"),
                                         "values": {k: v["value"] for k, v in fields.items()}},
                                        sort_keys=True, default=str).encode()).hexdigest()
    return {"session_id": session["id"], "state": "draft", "version": version,
            "session_updated_at": session.get("updated_at"), "fields": fields, "label": RIDE_DRAFT_LABEL,
            "corrections_applied": len(session.get("corrections") or []),
            "source_permissions": session["source_permissions"]["latest"],
            "basis": "observation", "proves_ride_occurred": False, "model_used": False,
            "training_record_id": None}


async def confirm_ride(db, person, session_id: str, *, request_id: str, version: str) -> Dict[str, Any]:
    """The rider confirms the ride draft they read. It is kept on the session, in their rider-health store and
    nowhere else (lead, 15 Nov 2026): the values as drafted, "confirmed by rider", who and when. It stays an
    observation (proves_ride_occurred false) and is linked to no training record; anything leaving the private store
    waits for the founder. ``version`` is the draft's: a correction or a late reading since then refuses, so the
    rider confirms what they saw. Idempotent by request id; confirming again later replaces the earlier one."""
    session = await own_session(db, person, session_id)
    prior = session.get("confirmed_ride") or {}
    if prior.get("request_id") == request_id:
        if prior.get("draft_version") != version:
            fail("rider_health_request_conflict", "This request id was used for a different confirmation.")
        # Exact replay. A failure between the earlier write and its recheck (a database error, a restart) may have
        # left figures the recheck would have taken back. A confirmation whose recheck never finished finishes it
        # now, consent included. A finished one takes back only deleted readings, never a later revoke: a revoke
        # after confirming keeps the figures (lead, 15 Nov 2026).
        copied = sorted(set(prior.get("values") or {}) & SAMPLE_TYPES)
        if prior.get("consent_checked") is False:
            await _finish_check(db, person, session_id, request_id, copied)
        else:
            await _take_back(db, person, session_id, request_id, copied, still=None)
        # A stamp that failed after an earlier take-back is retried here: the types already taken back are in
        # left_out, not in values. Stamping is idempotent and leaves a grant in force alone.
        await _restamp(db, person, set(prior.get("values") or {}) | set(prior.get("left_out") or []))
        return await _stored_confirmation(db, person, session_id)
    await require_consent(db, person["id"], ["workout"])
    draft = await ride_draft(db, person, session_id)
    if draft["version"] != version:
        fail("rider_health_draft_changed", "The ride changed since you read it. Read the draft again.")
    # A confirmed ride copies figures: only for types whose consent is in force now (a revoked type is left out).
    in_force = {c["data_type"] for c in await consent_states(db, person["id"]) if c["effective"]}
    values = {name: f["value"] for name, f in draft["fields"].items() if name not in SAMPLE_TYPES or name in in_force}
    confirmed = {"request_id": request_id, "status": "confirmed_by_rider", "draft_version": version,
                 "values": values, "left_out": sorted(set(draft["fields"]) & SAMPLE_TYPES - in_force),
                 "corrections_applied": draft["corrections_applied"], "basis": "observation",
                 "proves_ride_occurred": False, "training_record_id": None,
                 "confirmed_by_user_id": person["id"], "confirmed_at": now(),
                 "consent_checked": False}  # set once the recheck below has finished
    result = await db[SESSIONS].update_one(
        {"id": session_id, "user_id": person["id"], "updated_at": draft["session_updated_at"]},
        {"$set": {"confirmed_ride": confirmed, "updated_at": now()}})
    if result.matched_count != 1:
        fail("rider_health_draft_changed", "The ride changed since you read it. Read the draft again.")
    # A deletion or a revoke that landed during the confirmation wins, as in add_samples: neither changes updated_at,
    # so the guard above cannot see it. Recheck now: ride consent, then each copied type.
    await _finish_check(db, person, session_id, request_id, sorted(set(values) & SAMPLE_TYPES))
    return await _stored_confirmation(db, person, session_id)


async def _finish_check(db, person, session_id: str, request_id: str, copied: List[str]) -> None:
    """The confirmation's recheck. Ride consent withdrawn since the check before the write: nothing of the
    confirmation is kept (403). Otherwise each copied type whose consent is no longer in force or whose readings are
    gone is taken back, and the confirmation is marked checked, so a replay after a failure here finishes the check
    instead of skipping it."""
    still = {c["data_type"] for c in await consent_states(db, person["id"]) if c["effective"]}
    # Only while the confirmation is still unchecked: another replay that finished the check first wins, and a revoke
    # after that is a revoke after confirming, which keeps the figures (lead, 15 Nov 2026). Each update below both
    # applies the consent result and marks the check done, so it happens once; a failure before it leaves the
    # confirmation unchecked for the next replay.
    unchecked = {"id": session_id, "user_id": person["id"], "confirmed_ride.request_id": request_id,
                 "confirmed_ride.consent_checked": False}
    if "workout" not in still:
        removed = await db[SESSIONS].update_one(unchecked, {"$unset": {"confirmed_ride": ""}})
        if removed.matched_count == 1:
            await _restamp(db, person, copied)  # its last figures may have gone with it
            fail("rider_health_consent_required", "Ride sharing was turned off while saving. Nothing was kept.", 403)
        await _take_back(db, person, session_id, request_id, copied, still=None)
        return
    gone = [t for t in copied if t not in still
            or not await db[SAMPLES].find_one({"user_id": person["id"], "session_id": session_id, "data_type": t},
                                              {"_id": 1})]
    change: Dict[str, Any] = {"$set": {"confirmed_ride.consent_checked": True}}
    if gone:
        change["$unset"] = {f"confirmed_ride.values.{t}": "" for t in gone}
        change["$addToSet"] = {"confirmed_ride.left_out": {"$each": gone}}
    claimed = await db[SESSIONS].update_one(unchecked, change)
    if claimed.matched_count != 1:
        # Checked by another request meanwhile: from here this is a checked replay, readings only.
        await _take_back(db, person, session_id, request_id, copied, still=None)
        return
    await _restamp(db, person, gone)


async def _take_back(db, person, session_id: str, request_id: str, types: List[str], *,
                     still: Optional[set]) -> None:
    """Unset from this confirmation the copied types whose readings in this session are gone (and, given ``still``,
    the types whose consent is in force, any not in it), recording them in ``left_out``. Pinned to the request id, so
    a newer confirmation is never touched."""
    if not types:
        return
    still = set(types) if still is None else still
    gone = [t for t in types if t not in still
            or not await db[SAMPLES].find_one({"user_id": person["id"], "session_id": session_id, "data_type": t},
                                              {"_id": 1})]
    if gone:
        await db[SESSIONS].update_one(
            {"id": session_id, "user_id": person["id"], "confirmed_ride.request_id": request_id},
            {"$unset": {f"confirmed_ride.values.{t}": "" for t in gone},
             "$addToSet": {"confirmed_ride.left_out": {"$each": gone}}})
        await _restamp(db, person, gone)


async def _restamp(db, person, types) -> None:
    """The last copied figures of these types may have gone: a grant they kept relied on (one already replaced) may
    now count down, as after a deletion. A grant in force, or one whose data is still stored, is left as it is."""
    for data_type in sorted(set(types) & SAMPLE_TYPES):
        await _stamp_retention_from(db, {"subject_user_id": person["id"], "data_type": data_type,
                                         "purpose": PURPOSE}, at=now())


async def _stored_confirmation(db, person, session_id: str) -> Dict[str, Any]:
    """What is stored now, which may be a newer confirmation. A ride deleted while it was being saved answers 410:
    nothing of it is kept."""
    row = await db[SESSIONS].find_one({"id": session_id, "user_id": person["id"]}, {"_id": 0, "confirmed_ride": 1})
    if not row:
        fail("rider_health_session_deleted", "This ride was deleted while it was being saved. Nothing of it is kept.",
             410)
    return {"confirmed_ride": row.get("confirmed_ride"), "label": CONFIRMED_RIDE_LABEL}

async def delete_data(db, person, *, request_id: str, data_types: List[str]) -> Dict[str, Any]:
    """Explicit deletion. Sample types delete their samples; workout deletes
    sessions and every sample in them. Each deletion is recorded (counts only)
    before it runs, so the ledger never misses one."""
    chosen = sorted(set(data_types or []))
    if not chosen or not set(chosen) <= set(DATA_TYPES):
        fail("rider_health_unknown_data_type", "Choose the health data to delete.", 422)
    await ensure_indexes(db)
    from pymongo.errors import DuplicateKeyError
    key = {"subject_user_id": person["id"], "kind": "delete", "request_id": request_id}
    at = now()
    event = {"id": "rhd_" + uuid.uuid4().hex, **key, "action": "delete_data", "data_types": chosen,
             "purpose": PURPOSE, "granted_by_user_id": person["id"], "relation": "self",
             "state": "started", "created_at": at, "retention_from": at}  # a deletion record counts from when it ran
    try:
        await db[CONSENT_EVENTS].insert_one(dict(event))
    except DuplicateKeyError:
        prior = await db[CONSENT_EVENTS].find_one(key, {"_id": 0})
        if not prior or prior.get("data_types") != chosen:
            fail("rider_health_request_conflict", "This request id was used for a different deletion.")
        if prior.get("state") == "completed":
            return {"deleted": prior.get("deleted_counts") or {}, "data_types": chosen}  # the original result
        event = prior  # an interrupted deletion: finish it
    deleted = await _delete(db, person["id"], chosen)
    done = now()
    await db[CONSENT_EVENTS].update_one({"id": event["id"], "state": "started"}, {"$set": {
        "state": "completed", "deleted_counts": deleted, "completed_at": done}})
    await _stamp_after_deletion(db, person["id"], done)
    return {"deleted": deleted, "data_types": chosen}


async def _delete(db, user_id: str, chosen: List[str]) -> Dict[str, int]:
    if "workout" in chosen:
        out = {"samples": (await db[SAMPLES].delete_many({"user_id": user_id})).deleted_count,
               "sessions": (await db[SESSIONS].delete_many({"user_id": user_id})).deleted_count}
        # PR D: whether a ride's training-log entries go with it is RH-2, decided in core/rider_ride_entries alone.
        from core import rider_ride_entries
        await rider_ride_entries.after_rides_deleted(db, user_id, None)
        return out
    samples = (await db[SAMPLES].delete_many({"user_id": user_id, "data_type": {"$in": chosen}})).deleted_count
    # A confirmed ride holds figures summed from these readings: they go with them (FF-48-R005).
    await db[SESSIONS].update_many({"user_id": user_id, "confirmed_ride": {"$exists": True}},
                                   {"$unset": {f"confirmed_ride.values.{t}": "" for t in chosen}})
    return {"samples": samples}


async def _has_collections(db) -> bool:
    """Whether any rider-health collection exists (nothing to do otherwise)."""
    try:
        names = set(await db.list_collection_names())
    except AttributeError:  # in-memory test doubles without collection listing
        return False
    from core.rider_ride_entries import COLLECTION as RIDE_ENTRIES
    return bool(names & {CONSENT_EVENTS, CONSENT_STATE, SESSIONS, SAMPLES, RIDE_ENTRIES})


async def purge_for_account(db, user_id: str, *, at: str) -> Dict[str, int]:
    """Account deletion: health data does not outlive the account. Consent and
    deletion events stay as the ledger (ids and versions only, no values)."""
    if not await _has_collections(db):
        return {}
    await ensure_indexes(db)  # the revoke events below rely on the unique request index when two purges overlap
    deleted = await _delete(db, user_id, ["workout"])
    # PR D: the rider's training-log entries go with the account (lead ruling, 22 Nov 2026), whatever RH-2 decides.
    from core import rider_ride_entries
    deleted["ride_entries"] = await rider_ride_entries.purge_for_account(db, user_id)
    # A revoke event per type keeps the ledger and the state in agreement.
    from pymongo.errors import DuplicateKeyError
    for data_type in DATA_TYPES:
        event = {"id": "rhc_" + uuid.uuid4().hex, "kind": "consent", "subject_user_id": user_id,
                 "request_id": f"account_deleted_{data_type}", "data_type": data_type, "purpose": PURPOSE,
                 "action": "revoke", "granted_by_user_id": None, "relation": "account_deletion",
                 "consent_text_version": None, "consent_text_status": None,
                 "seq": await _next_seq(db, user_id), "created_at": at, "retention_from": at}
        try:
            await db[CONSENT_EVENTS].insert_one(dict(event))
        except DuplicateKeyError:
            event = await db[CONSENT_EVENTS].find_one(
                {"subject_user_id": user_id, "kind": "consent", "request_id": event["request_id"]}, {"_id": 0})
        await _apply_state(db, event)
    return deleted


async def export_for_account(db, user_id: str) -> Optional[Dict[str, Any]]:
    """The person's own health records for the account export, or None when
    there are none (so exports without rider health are unchanged)."""
    if not await _has_collections(db):
        return None
    # Rows go out whole ({"_id": 0}). If this ever selects fields or redacts, keep the session's corrections,
    # source_permissions and confirmed_ride and the sample's confidence (Reliability, 15 Nov 2026).
    out, complete = {}, True
    for name, collection, field, limit in (("consent_events", CONSENT_EVENTS, "subject_user_id", 5000),
                                           ("sessions", SESSIONS, "user_id", 5000),
                                           ("samples", SAMPLES, "user_id", 200000)):
        rows = await db[collection].find({field: user_id}, {"_id": 0}).to_list(limit + 1)
        if len(rows) > limit:
            rows, complete = rows[:limit], False
        out[name] = rows
    # PR D: the rider's training-log entries, removed ones included, kept even after their rides are deleted (RH-2).
    from core import rider_ride_entries
    out["ride_entries"], every_entry = await rider_ride_entries.export_for_account(db, user_id)
    complete = complete and every_entry
    if not any(out.values()):
        return None
    out["complete"] = complete  # false means the export was capped; support can export the rest
    return out
