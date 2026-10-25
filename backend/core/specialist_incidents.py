"""Specialist incident reports (FF-41-R005): biosecurity, fire, weather, evacuation.

A specialist report hangs off an ordinary incident and records facts only:
what was actually observed, where, which horses and locations are affected,
the instructions a qualified person gave (as declared by the person entering
them), planned versus performed movements, and the true state of any
regulatory handoff.

What the software never does here:

* infer a diagnosis, a clearance or transport readiness;
* change a restriction on its own. Only an entered instruction starts or
  ends an isolation or quarantine; time passing changes nothing;
* turn a plan into a movement. A performed movement is its own entry with
  the actual time and performer, and the plan stays as it was;
* treat a draft or a send as a filing. ``sent`` needs the actual send
  evidence and ``acknowledged`` needs the authority's acknowledgement.

These workflows keep their G9 deferral, so the routes are mounted only when
``CARE_SPECIALIST_INCIDENTS_ENABLED`` is true for the environment. Ordinary
incident reporting is unchanged and does not depend on this module.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Mapping, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pymongo import ReturnDocument

COLLECTION = "specialist_incident_reports"
KINDS = ("disease_biosecurity", "quarantine", "fire", "weather", "evacuation")
INSTRUCTION_KINDS = ("restriction_start", "restriction_end", "movement", "other")
HANDOFF_STATES = ("draft", "sent", "acknowledged")
FUTURE_TOLERANCE = timedelta(minutes=5)
MAX_ENTRIES = 200


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get("CARE_SPECIALIST_INCIDENTS_ENABLED") or ""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _instant(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("must include a time zone offset")
        return parsed.astimezone(timezone.utc).isoformat()
    except OverflowError as error:  # a date at the calendar's edge
        raise ValueError("must be a date and time") from error


def _text(value: str, limit: int) -> str:
    value = (value or "").strip()
    if not value:
        raise ValueError("must not be blank")
    if len(value) > limit:
        raise ValueError(f"must be at most {limit} characters")
    return value


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Op(_In):
    # The same 6 to 128 shape as the app's client_write_id.
    operation_id: str = Field(min_length=6, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")


class ReportIn(_Op):
    incident_id: str = Field(min_length=1, max_length=128)
    kind: Literal["disease_biosecurity", "quarantine", "fire", "weather", "evacuation"]
    observed_at: str
    observation: str
    affected_horse_ids: List[str] = Field(default_factory=list, max_length=200)
    affected_locations: List[str] = Field(default_factory=list, max_length=50)

    _observed = field_validator("observed_at")(classmethod(lambda cls, v: _instant(v)))

    @field_validator("observation")
    @classmethod
    def _observation(cls, value: str) -> str:
        return _text(value, 4000)

    @field_validator("affected_locations")
    @classmethod
    def _locations(cls, values: List[str]) -> List[str]:
        return [_text(v, 120) for v in values]

    @model_validator(mode="after")
    def _affected(self) -> "ReportIn":
        if not self.affected_horse_ids and not self.affected_locations:
            raise ValueError("name at least one affected horse or location")
        return self


class _Versioned(_Op):
    # The report version the person saw; a changed report is stale.
    expected_version: int = Field(ge=1)


class ObservationIn(_Versioned):
    observed_at: str
    observation: str

    _observed = field_validator("observed_at")(classmethod(lambda cls, v: _instant(v)))

    @field_validator("observation")
    @classmethod
    def _observation(cls, value: str) -> str:
        return _text(value, 4000)


class InstructionIn(_Versioned):
    kind: Literal["restriction_start", "restriction_end", "movement", "other"]
    text: str
    issued_by_name: str
    issued_by_role: str
    issued_at: str
    instruction_ref: Optional[str] = Field(default=None, max_length=200)
    horse_ids: List[str] = Field(default_factory=list, max_length=200)

    _issued = field_validator("issued_at")(classmethod(lambda cls, v: _instant(v)))

    @field_validator("text")
    @classmethod
    def _t(cls, value: str) -> str:
        return _text(value, 4000)

    @field_validator("issued_by_name", "issued_by_role")
    @classmethod
    def _who(cls, value: str) -> str:
        return _text(value, 120)

    @model_validator(mode="after")
    def _restriction_names_horses(self) -> "InstructionIn":
        if self.kind in ("restriction_start", "restriction_end") and not self.horse_ids:
            raise ValueError("a restriction instruction names the horses it covers")
        return self


class PlannedMoveIn(_Versioned):
    horse_id: str = Field(min_length=1, max_length=128)
    from_location: str
    to_location: str
    planned_for: str
    instruction_id: Optional[str] = Field(default=None, max_length=64)

    _planned = field_validator("planned_for")(classmethod(lambda cls, v: _instant(v)))

    @field_validator("from_location", "to_location")
    @classmethod
    def _loc(cls, value: str) -> str:
        return _text(value, 120)


class PerformedMoveIn(_Versioned):
    horse_id: str = Field(min_length=1, max_length=128)
    from_location: str
    to_location: str
    performed_at: str
    planned_move_id: Optional[str] = Field(default=None, max_length=64)

    _performed = field_validator("performed_at")(classmethod(lambda cls, v: _instant(v)))

    @field_validator("from_location", "to_location")
    @classmethod
    def _loc(cls, value: str) -> str:
        return _text(value, 120)


class HandoffIn(_Versioned):
    authority_name: str
    state: Literal["draft", "sent", "acknowledged"]
    channel: Optional[str] = Field(default=None, max_length=60)
    sent_at: Optional[str] = None
    evidence_ref: Optional[str] = Field(default=None, max_length=200)
    acknowledged_at: Optional[str] = None
    acknowledgement_ref: Optional[str] = Field(default=None, max_length=200)

    @field_validator("authority_name")
    @classmethod
    def _authority(cls, value: str) -> str:
        return _text(value, 200)

    @field_validator("sent_at", "acknowledged_at")
    @classmethod
    def _times(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _instant(value)

    @field_validator("channel", "evidence_ref", "acknowledgement_ref")
    @classmethod
    def _blank_is_missing(cls, value: Optional[str]) -> Optional[str]:
        # Whitespace is not evidence.
        return (value or "").strip() or None

    @model_validator(mode="after")
    def _evidence(self) -> "HandoffIn":
        if self.state in ("sent", "acknowledged") and not (self.sent_at and self.channel and self.evidence_ref):
            raise ValueError("a sent handoff records when, how and the send evidence")
        if self.state == "acknowledged" and not (self.acknowledged_at and self.acknowledgement_ref):
            raise ValueError("an acknowledged handoff records the authority's acknowledgement")
        if self.state == "draft" and any((self.sent_at, self.channel, self.evidence_ref)):
            raise ValueError("a draft has not been sent")
        if self.state != "acknowledged" and (self.acknowledged_at or self.acknowledgement_ref):
            raise ValueError("only an acknowledged handoff carries an acknowledgement")
        return self


def _fingerprint(body: BaseModel) -> str:
    payload = body.model_dump(exclude={"operation_id"})
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _entry_id(report_id: str, actor_id: str, operation_id: str) -> str:
    key = json.dumps([report_id, actor_id, operation_id], separators=(",", ":"))
    return "sie_" + hashlib.sha256(key.encode()).hexdigest()[:24]


def report_id(barn_id: str, actor_id: str, operation_id: str) -> str:
    key = json.dumps([barn_id, actor_id, operation_id], separators=(",", ":"))
    return "sir_" + hashlib.sha256(key.encode()).hexdigest()[:24]


def _not_future(value: str, now: datetime, label: str) -> None:
    if datetime.fromisoformat(value) > now + FUTURE_TOLERANCE:
        raise HTTPException(422, f"{label} cannot be in the future")


def _actor(user: Dict[str, Any]) -> Dict[str, Any]:
    return {"user_id": user["id"], "name": user.get("full_name") or user.get("email"), "role": user.get("role")}


def restrictions(report: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Each horse's restriction as the entered instructions leave it, in entry order.

    Elapsed time is deliberately not an input: nothing here clears itself.
    """
    out: Dict[str, Dict[str, Any]] = {}
    for item in report.get("instructions", []):
        if item["kind"] not in ("restriction_start", "restriction_end"):
            continue
        for horse_id in item["horse_ids"]:
            out[horse_id] = {"restricted": item["kind"] == "restriction_start", "instruction_id": item["id"],
                             "since": item["issued_at"]}
    return out


def project(report: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in report.items() if k not in ("_id", "fingerprint", "operations")}
    out["restrictions"] = restrictions(report)
    handoff = report.get("handoff")
    out["filing_status"] = (
        "acknowledged by the authority" if handoff and handoff["state"] == "acknowledged"
        else "sent, not yet acknowledged" if handoff and handoff["state"] == "sent"
        else "not filed")
    # Stated so no reader takes this report for a clearance or a filing.
    out["clinical_clearance_recorded"] = False
    out["transport_readiness_recorded"] = False
    return out


async def create_report(db, *, user, barn_id, incident, body: ReportIn, now: Optional[datetime] = None):
    now = now or datetime.now(timezone.utc)
    _not_future(body.observed_at, now, "The observation time")
    rid = report_id(barn_id, user["id"], body.operation_id)
    fingerprint = _fingerprint(body)
    existing = await db[COLLECTION].find_one({"_id": rid})
    if existing is not None:
        if existing["fingerprint"] != fingerprint:
            raise _reused()
        return {"report": project(existing), "replayed": True}
    horses = sorted(set(body.affected_horse_ids))
    if horses:
        found = await db.horses.count_documents({"id": {"$in": horses}, "barn_id": barn_id})
        if found != len(horses):
            raise HTTPException(404, "An affected horse was not found in this barn")
    stamp = now.isoformat()
    doc = {"_id": rid, "id": rid, "barn_id": barn_id, "incident_id": incident["id"], "kind": body.kind,
           "affected_horse_ids": horses, "affected_locations": body.affected_locations,
           "observations": [{"id": _entry_id(rid, user["id"], body.operation_id), "observed_at": body.observed_at,
                             "observation": body.observation, "recorded_by": _actor(user), "recorded_at": stamp}],
           "instructions": [], "planned_moves": [], "performed_moves": [], "handoff": None,
           "reported_by": _actor(user), "created_at": stamp, "updated_at": stamp, "version": 1,
           "fingerprint": fingerprint, "operations": {}}
    try:
        await db[COLLECTION].insert_one(dict(doc))
    except Exception as error:  # duplicate key from a concurrent retry
        from pymongo.errors import DuplicateKeyError
        if not isinstance(error, DuplicateKeyError):
            raise
        winner = await db[COLLECTION].find_one({"_id": rid})
        if winner["fingerprint"] != fingerprint:
            raise _reused() from error
        return {"report": project(winner), "replayed": True}
    return {"report": project(doc), "replayed": False}


def _reused():
    return HTTPException(409, {"code": "specialist_incident_operation_reused",
                               "message": "This operation was already saved with different details."})


def _stale():
    return HTTPException(409, {"code": "specialist_incident_stale",
                               "message": "This report changed. Reload it before saving."})


def _already_done(report, user, body: _Versioned) -> Optional[Dict[str, Any]]:
    """The replay of an operation this report already holds, checked before any
    state rule: a retry of a saved restriction end or handoff is not a conflict."""
    done = report.get("operations", {}).get(_entry_id(report["id"], user["id"], body.operation_id))
    if done is None:
        return None
    if done != _fingerprint(body):
        raise _reused()
    return {"report": project(report), "replayed": True}


async def append(db, *, user, report, section: str, entry: Dict[str, Any], body: _Versioned,
                 now: datetime, set_fields: Optional[Dict[str, Any]] = None):
    """Append one attributed entry under the report's version, at most once per operation."""
    entry_id = _entry_id(report["id"], user["id"], body.operation_id)
    fingerprint = _fingerprint(body)
    replay = _already_done(report, user, body)
    if replay is not None:
        return replay
    if report["version"] != body.expected_version:
        raise _stale()
    counted = "handoff_history" if section == "handoff" else section
    if len(report.get(counted) or []) >= MAX_ENTRIES:
        raise HTTPException(409, "This report has reached its entry limit")
    stamp = now.isoformat()
    row = {"id": entry_id, **entry, "recorded_by": _actor(user), "recorded_at": stamp}
    update: Dict[str, Any] = {"$set": {"updated_at": stamp, f"operations.{entry_id}": fingerprint,
                                       **(set_fields or {})},
                              "$inc": {"version": 1}}
    if section != "handoff":
        update["$push"] = {section: row}
    else:
        update["$set"]["handoff"] = row
        update["$push"] = {"handoff_history": row}
    updated = await db[COLLECTION].find_one_and_update(
        {"_id": report["_id"], "version": body.expected_version}, update, return_document=ReturnDocument.AFTER)
    if updated is None:
        # Lost the race. If it was this same operation, report it as a replay.
        latest = await db[COLLECTION].find_one({"_id": report["_id"]})
        if latest and latest.get("operations", {}).get(entry_id) == fingerprint:
            return {"report": project(latest), "replayed": True}
        raise _stale()
    return {"report": project(updated), "replayed": False}


async def add_observation(db, *, user, report, body: ObservationIn, now=None):
    now = now or datetime.now(timezone.utc)
    replay = _already_done(report, user, body)
    if replay is not None:
        return replay
    _not_future(body.observed_at, now, "The observation time")
    return await append(db, user=user, report=report, section="observations", body=body, now=now,
                        entry={"observed_at": body.observed_at, "observation": body.observation})


async def add_instruction(db, *, user, report, body: InstructionIn, now=None):
    now = now or datetime.now(timezone.utc)
    replay = _already_done(report, user, body)
    if replay is not None:
        return replay
    _not_future(body.issued_at, now, "The instruction time")
    unknown = set(body.horse_ids) - set(report["affected_horse_ids"])
    if unknown:
        raise HTTPException(422, "An instruction can only cover horses this report names")
    if body.kind == "restriction_end":
        current = restrictions(report)
        if any(not current.get(h, {}).get("restricted") for h in body.horse_ids):
            raise HTTPException(409, "Only a horse under a recorded restriction can have it ended")
    return await append(db, user=user, report=report, section="instructions", body=body, now=now, entry={
        "kind": body.kind, "text": body.text, "issued_by_name": body.issued_by_name,
        "issued_by_role": body.issued_by_role, "issued_at": body.issued_at, "instruction_ref": body.instruction_ref,
        "horse_ids": sorted(set(body.horse_ids)), "provenance": "declared_by_recorder"})


async def plan_move(db, *, user, report, body: PlannedMoveIn, now=None):
    now = now or datetime.now(timezone.utc)
    replay = _already_done(report, user, body)
    if replay is not None:
        return replay
    if body.horse_id not in report["affected_horse_ids"]:
        raise HTTPException(422, "A planned move is for a horse this report names")
    if body.instruction_id and not any(i["id"] == body.instruction_id for i in report["instructions"]):
        raise HTTPException(404, "Instruction not found on this report")
    return await append(db, user=user, report=report, section="planned_moves", body=body, now=now, entry={
        "horse_id": body.horse_id, "from_location": body.from_location, "to_location": body.to_location,
        "planned_for": body.planned_for, "instruction_id": body.instruction_id})


async def record_move(db, *, user, report, body: PerformedMoveIn, now=None):
    """The person recording is the performer: record your own moves."""
    now = now or datetime.now(timezone.utc)
    replay = _already_done(report, user, body)
    if replay is not None:
        return replay
    _not_future(body.performed_at, now, "The move time")
    if body.horse_id not in report["affected_horse_ids"]:
        raise HTTPException(422, "A recorded move is for a horse this report names")
    if body.planned_move_id:
        plan = next((p for p in report["planned_moves"] if p["id"] == body.planned_move_id), None)
        if plan is None or plan["horse_id"] != body.horse_id:
            raise HTTPException(404, "Planned move not found for this horse")
    return await append(db, user=user, report=report, section="performed_moves", body=body, now=now, entry={
        "horse_id": body.horse_id, "from_location": body.from_location, "to_location": body.to_location,
        "performed_at": body.performed_at, "performed_by": _actor(user), "planned_move_id": body.planned_move_id})


_HANDOFF_ORDER = {"draft": 0, "sent": 1, "acknowledged": 2}


async def set_handoff(db, *, user, report, body: HandoffIn, now=None):
    now = now or datetime.now(timezone.utc)
    replay = _already_done(report, user, body)
    if replay is not None:
        return replay
    for value, label in ((body.sent_at, "The send time"), (body.acknowledged_at, "The acknowledgement time")):
        if value:
            _not_future(value, now, label)
    current = report.get("handoff")
    if current and _HANDOFF_ORDER[body.state] < _HANDOFF_ORDER[current["state"]]:
        raise HTTPException(409, "A handoff that was sent or acknowledged cannot go back")
    return await append(db, user=user, report=report, section="handoff", body=body, now=now, entry={
        "authority_name": body.authority_name, "state": body.state, "channel": body.channel,
        "sent_at": body.sent_at, "evidence_ref": body.evidence_ref, "acknowledged_at": body.acknowledged_at,
        "acknowledgement_ref": body.acknowledgement_ref})
