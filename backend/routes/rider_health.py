"""Rider health consent and observation routes (FF-48-R005). See core/rider_health.py.

Every route answers 404 unless ``AI_FEATURES`` names ``rider_health``. Every
route is the signed-in person's own data; there is no staff or guardian read.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, FiniteFloat, field_validator

from core import audit
from core import rider_health as rh
from core import rider_ride_entries as entries

RequestId = Field(min_length=8, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")


def _iso(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise ValueError("Use an ISO 8601 timestamp with a time zone")
    if parsed.tzinfo is None:
        raise ValueError("Use an ISO 8601 timestamp with a time zone")
    # Stored and compared as UTC strings, so watch and phone offsets agree.
    try:
        return parsed.astimezone(timezone.utc).isoformat()
    except OverflowError:
        raise ValueError("Timestamp is out of range")


class ConsentIn(BaseModel):
    request_id: str = RequestId
    data_type: str = Field(max_length=40)
    action: Literal["grant", "revoke"]
    consent_text_version: Optional[str] = Field(default=None, max_length=80)


class SessionIn(BaseModel):
    client_session_id: str = RequestId
    platform: str = Field(max_length=40)
    device: str = Field(max_length=40)
    started_at: str
    app_version: Optional[str] = Field(default=None, max_length=40)

    @field_validator("started_at")
    @classmethod
    def started(cls, value):  # noqa: N805
        return _iso(value)


class SegmentIn(BaseModel):
    started_at: str
    ended_at: Optional[str] = None
    state: Literal["open", "complete", "partial"]

    @field_validator("started_at", "ended_at")
    @classmethod
    def times(cls, value):  # noqa: N805
        return None if value is None else _iso(value)


class SampleIn(BaseModel):
    source_sample_id: str = Field(min_length=8, max_length=100)
    data_type: str = Field(max_length=40)
    unit: str = Field(max_length=20)
    value: FiniteFloat
    start_at: str
    end_at: Optional[str] = None
    confidence: Optional[FiniteFloat] = Field(default=None, ge=0, le=1)  # as the device reports it

    @field_validator("start_at", "end_at")
    @classmethod
    def times(cls, value):  # noqa: N805
        return None if value is None else _iso(value)


class SamplesIn(BaseModel):
    segment_id: str = RequestId
    samples: List[SampleIn] = Field(min_length=1, max_length=rh.MAX_SAMPLES_PER_REQUEST)


class CloseIn(BaseModel):
    ended_at: str

    @field_validator("ended_at")
    @classmethod
    def time(cls, value):  # noqa: N805
        return _iso(value)


class CorrectionIn(BaseModel):
    request_id: str = RequestId
    target: Literal["session", "segment"]
    segment_id: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,100}$")
    started_at: str
    ended_at: str
    reason: str = Field(min_length=1, max_length=300)

    @field_validator("started_at", "ended_at")
    @classmethod
    def times(cls, value):  # noqa: N805
        return _iso(value)


class PermissionsIn(BaseModel):
    reported_at: str
    statuses: dict = Field(min_length=1, max_length=len(rh.DATA_TYPES))

    @field_validator("reported_at")
    @classmethod
    def time(cls, value):  # noqa: N805
        return _iso(value)


class ConfirmRideIn(BaseModel):
    request_id: str = RequestId
    version: str = Field(pattern=r"^[a-f0-9]{64}$")  # the draft's version, as read


class RideEntryIn(BaseModel):
    request_id: str = RequestId
    horse_id: str = Field(min_length=1, max_length=100)


class DeleteIn(BaseModel):
    request_id: str = RequestId
    data_types: List[str] = Field(min_length=1, max_length=len(rh.DATA_TYPES))


def build_router(*, db, get_current_user) -> APIRouter:
    async def gate(response: Response):
        if not rh.enabled():
            raise HTTPException(404, "Not found")
        response.headers["Cache-Control"] = "no-store, private"

    router = APIRouter(prefix="/rider-health", tags=["rider-health"], dependencies=[Depends(gate)])

    async def person(user):
        # Granting and collecting: an active adult only.
        return await rh.current_person(db, user)

    async def own(user):
        # Reading, revoking and deleting one's own data: any state or age.
        return await rh.own_account(db, user)

    async def note(action, user, request, resource_id, metadata):
        # Counts and identifiers only; never values. Filed under no barn (lead, 9 Nov 2026): that a named rider
        # turned heart rate on is itself health data, and a barn's audit read (barn admin, manager) must not show
        # it. The rider's own export and EquineSync support read audit rows by actor, so they still see them.
        try:
            await audit.record(action=action, user=user, request=request, resource_type="rider_health",
                               resource_id=resource_id, outcome="success", status_code=200, metadata=metadata,
                               barn_id=audit.PLATFORM_AUDIT_BARN_ID, _db=db)
        except Exception:  # noqa: BLE001 - the ledger is the durable record
            pass

    @router.get("/consent-text")
    async def consent_text(user=Depends(get_current_user)):
        await own(user)
        text = rh.CONSENT_TEXTS[rh.CURRENT_TEXT_VERSION]
        return {"version": rh.CURRENT_TEXT_VERSION, "status": text["status"], "text": text["text"],
                "purpose": rh.PURPOSE,
                "data_types": [{"data_type": k, "label": v["label"], "unit": v["unit"]} for k, v in rh.DATA_TYPES.items()]}

    @router.get("/consents")
    async def consents(user=Depends(get_current_user)):
        me = await own(user)
        return {"consents": await rh.consent_states(db, me["id"]), "current_text_version": rh.CURRENT_TEXT_VERSION}

    @router.post("/consents")
    async def change_consent(body: ConsentIn, request: Request, user=Depends(get_current_user)):
        me = await (person(user) if body.action == "grant" else own(user))
        event, new = await rh.record_consent(db, me, request_id=body.request_id, data_type=body.data_type,
                                             action=body.action, consent_text_version=body.consent_text_version)
        if new:
            await note(f"rider_health.consent.{body.action}", user, request, event["id"],
                       {"data_type": body.data_type, "consent_text_version": event.get("consent_text_version")})
        return {"event": {k: event.get(k) for k in ("id", "data_type", "action", "consent_text_version",
                                                   "consent_text_status", "created_at")},
                "consents": await rh.consent_states(db, me["id"])}

    @router.post("/sessions", status_code=201)
    async def open_session(body: SessionIn, user=Depends(get_current_user)):
        me = await person(user)
        return {"session": await rh.open_session(db, me, client_session_id=body.client_session_id,
                                                 platform=body.platform, device=body.device,
                                                 started_at=body.started_at, app_version=body.app_version)}

    @router.get("/sessions")
    async def sessions(limit: int = Query(default=50, ge=1, le=100), user=Depends(get_current_user)):
        me = await own(user)
        return {"sessions": await rh.list_sessions(db, me, limit)}

    @router.get("/sessions/{session_id}")
    async def session(session_id: str, user=Depends(get_current_user)):
        me = await own(user)
        return {"session": await rh.read_session(db, me, session_id)}

    @router.get("/sessions/{session_id}/readings")
    async def readings(session_id: str, user=Depends(get_current_user)):
        # The person's own readings back (lead 9 Nov 2026, read-back plan part A). Reading one's own data works
        # whatever the account's age or status, like the other reads; no one else has a path here.
        me = await own(user)
        return await rh.read_readings(db, me, session_id)

    @router.put("/sessions/{session_id}/segments/{segment_id}")
    async def segment(session_id: str, segment_id: str, body: SegmentIn, user=Depends(get_current_user)):
        me = await person(user)
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", segment_id):
            raise HTTPException(422, "Invalid segment id")
        return {"session": await rh.put_segment(db, me, session_id, segment_id=segment_id, started_at=body.started_at,
                                                ended_at=body.ended_at, state=body.state)}

    @router.post("/sessions/{session_id}/samples")
    async def samples(session_id: str, body: SamplesIn, user=Depends(get_current_user)):
        me = await person(user)
        return await rh.add_samples(db, me, session_id, segment_id=body.segment_id,
                                    samples=[s.model_dump() for s in body.samples])

    @router.post("/sessions/{session_id}/close")
    async def close(session_id: str, body: CloseIn, user=Depends(get_current_user)):
        me = await own(user)  # stopping needs no consent and works in any state
        return {"session": await rh.close_session(db, me, session_id, ended_at=body.ended_at)}

    @router.post("/sessions/{session_id}/corrections")
    async def correct(session_id: str, body: CorrectionIn, user=Depends(get_current_user)):
        me = await person(user)
        return {"session": await rh.correct_session(db, me, session_id, request_id=body.request_id, target=body.target,
                                                    segment_id=body.segment_id, started_at=body.started_at,
                                                    ended_at=body.ended_at, reason=body.reason)}

    @router.post("/sessions/{session_id}/source-permissions")
    async def permissions(session_id: str, body: PermissionsIn, user=Depends(get_current_user)):
        me = await person(user)
        return {"session": await rh.report_permissions(db, me, session_id, reported_at=body.reported_at,
                                                       statuses={str(k): str(v) for k, v in body.statuses.items()})}

    @router.get("/sessions/{session_id}/ride-draft")
    async def ride_draft(session_id: str, user=Depends(get_current_user)):
        # Built in code from the person's own readings; no model call (FF-48-R005, lead 15 Nov 2026).
        me = await own(user)
        return {"draft": await rh.ride_draft(db, me, session_id)}

    @router.post("/sessions/{session_id}/ride-draft/confirm")
    async def confirm_ride(session_id: str, body: ConfirmRideIn, user=Depends(get_current_user)):
        # Kept in the rider's own rider-health store only; never a barn ride or training record (lead, 15 Nov 2026).
        me = await person(user)
        return await rh.confirm_ride(db, me, session_id, request_id=body.request_id, version=body.version)

    # FF-48-R005 PR D (founder FF48-1): a saved ride's date and duration on a horse's training log. Its own collection,
    # never a training session or an AI draft's input (core/rider_ride_entries.py).
    @router.get("/sessions/{session_id}/ride-entry-horses")
    async def ride_entry_horses(session_id: str, user=Depends(get_current_user)):
        me = await person(user)
        # The request's user is in the active barn (get_current_user); the fresh row is the home one.
        return {"horses": await entries.choices(db, user, me, session_id)}

    @router.post("/sessions/{session_id}/ride-entries")
    async def add_ride_entry(session_id: str, body: RideEntryIn, request: Request, user=Depends(get_current_user)):
        me = await person(user)
        result = await entries.add(db, user, me, session_id, horse_id=body.horse_id, request_id=body.request_id)
        if result.pop("new"):
            await note("rider_health.ride_entry.add", user, request, result["entry"]["id"], {"horse_id": body.horse_id})
        return result

    @router.get("/ride-entries")
    async def my_ride_entries(user=Depends(get_current_user)):
        me = await own(user)
        return {"entries": await entries.mine(db, me)}

    @router.post("/ride-entries/{entry_id}/remove")
    async def remove_ride_entry(entry_id: str, request: Request, user=Depends(get_current_user)):
        me = await own(user)  # taking one's own entry off always works, whatever the account's age or status
        result = await entries.remove(db, me, entry_id)
        if result.pop("new"):
            await note("rider_health.ride_entry.remove", user, request, entry_id, {})
        return result

    @router.get("/horses/{horse_id}/ride-entries")
    async def horse_ride_entries(horse_id: str, user=Depends(get_current_user)):
        # The horse's training-log readers, not the rider's own data: no rider-health account check here.
        return {"entries": await entries.for_horse(db, user, horse_id)}

    @router.post("/data/delete")
    async def delete(body: DeleteIn, request: Request, user=Depends(get_current_user)):
        me = await own(user)
        result = await rh.delete_data(db, me, request_id=body.request_id, data_types=body.data_types)
        await note("rider_health.data.delete", user, request, me["id"], result)
        return result

    return router
