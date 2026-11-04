"""Facts about a horse's life: birth, retirement, disappearance, return and
death (FF-06-R006).

Each fact keeps four things apart: what happened (the event), whether the
person recording it saw it or is reporting it (observed or reported), the
date it is said to have happened (asserted, which may be partial: a year or a
month), and where the claim comes from (the source). The horse's effective
life status follows from the facts with the latest asserted date; it is
stored on the horse as ``life_status`` and never in the operational
``status`` field.

Nothing here is inferred. Age, inactivity, an unpaid account or a scheduled
event never records a fact. A correction is a new fact that supersedes the
old one, with a reason; the original stays readable.

Only the horse's owner or the management of the barn it is at records facts.
Behind ``HLC_FEATURES=lifecycle_facts``.
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import barn_scope
from core.horse_scope import horse_read_filter
from core.leasee_grants import is_owner_of

COLLECTION = "horse_life_facts"
FEATURE = "lifecycle_facts"
# event -> the life status it makes effective
EVENTS = {"birth": "alive", "retirement": "retired", "return_to_work": "alive",
          "disappearance": "missing", "found": "alive", "death": "deceased"}
SOURCES = ("observed", "reported")
_PARTIAL_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")

# Requirement scopes with no adopted design: shown as unavailable (R011).
UNAVAILABLE = (
    {"action": "breeding_records", "reason": "Breeding records have no adopted design yet."},
    {"action": "material_rights", "reason": "Material and image rights have no adopted design yet."},
    {"action": "milestones", "reason": "Milestones have no adopted design yet."},
    {"action": "qr_identity", "reason": "QR identity tags have no adopted design yet."},
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def request_id_of(value: Any) -> str:
    if not isinstance(value, str) or not _REQUEST_ID.fullmatch(value):
        raise HTTPException(422, "A request_id of 6 to 128 letters, digits, '-' or '_' is required.")
    return value


def asserted_date_of(value: Any) -> str:
    """A year, a year and month, or a full date; never in the future."""
    if not isinstance(value, str) or not _PARTIAL_DATE.fullmatch(value):
        raise HTTPException(422, "The date must be a year (2019), a month (2019-05) or a day (2019-05-14).")
    parts = [int(p) for p in value.split("-")]
    try:
        first = date(parts[0], parts[1] if len(parts) > 1 else 1, parts[2] if len(parts) > 2 else 1)
    except ValueError as exc:
        raise HTTPException(422, "That date does not exist.") from exc
    if first > datetime.now(timezone.utc).date():
        raise HTTPException(422, "A life event cannot be dated in the future.")
    return value


async def may_record(db, user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """Founder C103 and C104: never a minor alone, and their guardian for them."""
    from core.leasee_grants import may_write_as_owner
    return (barn_scope.is_barn_management(user) and user.get("barn_id") == horse.get("barn_id")) or await may_write_as_owner(db, user, horse)


def bounds(asserted: str):
    """The earliest and latest day a year, month or day can mean (ISO strings)."""
    parts = [int(p) for p in asserted.split("-")]
    if len(parts) == 3:
        day = date(*parts).isoformat()
        return day, day
    if len(parts) == 2:
        nxt = date(parts[0] + (parts[1] == 12), parts[1] % 12 + 1, 1)
        return date(parts[0], parts[1], 1).isoformat(), (nxt - timedelta(days=1)).isoformat()
    return date(parts[0], 1, 1).isoformat(), date(parts[0], 12, 31).isoformat()


def _sort_key(fact: Dict[str, Any]):
    # A partial date sorts at its earliest day; ties go to the later record.
    return (bounds(fact["asserted_date"])[0], fact["recorded_at"])


def effective(facts: List[Dict[str, Any]]) -> Dict[str, Any]:
    current = [f for f in facts if not f.get("superseded_by")]
    if not current:
        return {"life_status": "unknown", "basis_fact_id": None,
                "meaning": "No life events recorded. Nothing is assumed from age or activity."}
    latest = max(current, key=_sort_key)
    return {"life_status": EVENTS[latest["event"]], "basis_fact_id": latest["id"], "meaning": None}


def may_read(user: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    return is_owner_of(user, horse) or (
        barn_scope.is_barn_staff(user) and user.get("barn_id") == horse.get("barn_id"))


async def _horse_for(db, user, horse_id: str) -> Dict[str, Any]:
    # horse_read_filter keeps people removed from the horse (FD-27) out.
    horse = await db.horses.find_one(horse_read_filter(user, {"id": horse_id}), {"_id": 0})
    if not horse or not (may_read(user, horse) or await may_record(db, user, horse)):
        raise HTTPException(404, "Horse not found")
    return horse


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index([("recorded_by_user_id", 1), ("request_id", 1)], unique=True,
                                      name="uniq_life_fact_request")
    await db[COLLECTION].create_index([("horse_id", 1), ("recorded_at", 1)], name="life_facts_by_horse")


async def _facts(db, horse_id: str, session=None) -> List[Dict[str, Any]]:
    return await db[COLLECTION].find({"horse_id": horse_id}, {"_id": 0}, session=session).sort("recorded_at", 1).to_list(500)


def _check(event: str, asserted: str, current: List[Dict[str, Any]]) -> None:
    """A new fact must fit the facts already standing. Partial dates are
    ranges: a fact is refused only where the ranges certainly conflict."""
    if event not in EVENTS:
        raise HTTPException(422, "Choose birth, retirement, return to work, disappearance, found or death.")
    first, last = bounds(asserted)
    births = [f for f in current if f["event"] == "birth"]
    deaths = [f for f in current if f["event"] == "death"]
    others = [f for f in current if f["event"] not in ("birth", "death")]
    if event == "birth" and births:
        raise HTTPException(409, "A birth is already recorded. Correct it instead.")
    if event == "death" and deaths:
        raise HTTPException(409, "A death is already recorded. Correct it instead.")
    if event != "birth" and births and last < bounds(births[0]["asserted_date"])[0]:
        raise HTTPException(422, "A life event cannot be dated before the recorded birth.")
    if event == "birth" and any(bounds(f["asserted_date"])[1] < first for f in current):
        raise HTTPException(422, "A birth cannot be dated after other recorded life events.")
    if deaths and event not in ("birth", "death") and first > bounds(deaths[0]["asserted_date"])[1]:
        raise HTTPException(409, "The horse is recorded as dead by then. Correct the death record if it is wrong.")
    if event == "death" and any(bounds(f["asserted_date"])[0] > last for f in others):
        raise HTTPException(409, "Other life events are recorded after that date. Correct them first.")


async def _sync_horse(db, horse_id: str, session=None) -> Dict[str, Any]:
    state = effective(await _facts(db, horse_id, session))
    # The counter makes every fact write touch the horse, so two concurrent
    # writes always conflict and one re-checks against the other.
    await db.horses.update_one({"id": horse_id}, {"$set": {"life_status": state["life_status"],
                                                           "life_status_fact_id": state["basis_fact_id"]},
                                                  "$inc": {"life_rev": 1}}, session=session)
    return state


async def _in_transaction(db, apply):
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    async with await db.client.start_session() as session:
        return await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                              write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


async def _replayed(db, user, request_id: str, op: str, horse_id: str) -> Optional[Dict[str, Any]]:
    prior = await db[COLLECTION].find_one({"recorded_by_user_id": user.get("id"), "request_id": request_id}, {"_id": 0})
    if not prior:
        return None
    if prior.get("op") != op or prior.get("horse_id") != horse_id:
        raise HTTPException(409, {"code": "request_id_reused", "message": "That request id was already used."})
    return prior


def _fact(user, horse, *, request_id, op, event, source, asserted_date, source_detail, note) -> Dict[str, Any]:
    if source not in SOURCES:
        raise HTTPException(422, "Say whether you saw it (observed) or it was reported to you (reported).")
    detail = (source_detail or "").strip()
    if not detail:
        raise HTTPException(422, "Say where this comes from (for example: vet's report, owner's statement).")
    return {"id": f"hlf_{uuid.uuid4().hex[:24]}", "horse_id": horse["id"], "barn_id": horse.get("barn_id"),
            "event": event, "source": source, "asserted_date": asserted_date_of(asserted_date),
            "source_detail": detail[:500], "note": (note or "").strip()[:1000] or None,
            "recorded_by_user_id": user.get("id"),
            "recorded_by_name": user.get("full_name") or user.get("email"), "recorded_at": _now(),
            "request_id": request_id, "op": op, "supersedes": None, "superseded_by": None, "correction_reason": None}


async def record(db, user, horse_id: str, *, request_id: str, event: str, source: str, asserted_date: str,
                 source_detail: str, note: Optional[str] = None) -> Dict[str, Any]:
    horse = await _horse_for(db, user, horse_id)
    if not await may_record(db, user, horse):   # before the replay check, so nothing waits between that and the write
        raise HTTPException(403, "Only the horse's owner or its barn's management records life events.")
    if await _replayed(db, user, request_id, "record", horse_id):
        return await view(db, user, horse_id)
    fact = _fact(user, horse, request_id=request_id, op="record", event=event, source=source,
                 asserted_date=asserted_date, source_detail=source_detail, note=note)
    await ensure_indexes(db)

    async def apply(session):
        current = [f for f in await _facts(db, horse_id, session) if not f.get("superseded_by")]
        _check(event, fact["asserted_date"], current)
        await db[COLLECTION].insert_one(dict(fact), session=session)
        await _sync_horse(db, horse_id, session)
    try:
        await _in_transaction(db, apply)
    except DuplicateKeyError:
        if await _replayed(db, user, request_id, "record", horse_id):
            return await view(db, user, horse_id)
        raise
    return await view(db, user, horse_id)


async def correct(db, user, horse_id: str, fact_id: str, *, request_id: str, reason: str,
                  event: Optional[str] = None, source: Optional[str] = None, asserted_date: Optional[str] = None,
                  source_detail: Optional[str] = None, note: Optional[str] = None) -> Dict[str, Any]:
    """A successor fact with a reason. The original stays, marked superseded."""
    horse = await _horse_for(db, user, horse_id)
    if not await may_record(db, user, horse):   # before the replay check, so nothing waits between that and the write
        raise HTTPException(403, "Only the horse's owner or its barn's management corrects life events.")
    if await _replayed(db, user, request_id, "correct", horse_id):
        return await view(db, user, horse_id)
    if not (reason or "").strip():
        raise HTTPException(422, "Give the reason for the correction.")
    old = await db[COLLECTION].find_one({"id": fact_id, "horse_id": horse_id}, {"_id": 0})
    if not old:
        raise HTTPException(404, "Life event not found")
    if old.get("superseded_by"):
        raise HTTPException(409, "That record was already corrected. Correct the newer record.")
    fact = _fact(user, horse, request_id=request_id, op="correct", event=event or old["event"],
                 source=source or old["source"], asserted_date=asserted_date or old["asserted_date"],
                 source_detail=source_detail if source_detail is not None else old["source_detail"],
                 note=note if note is not None else old.get("note"))
    fact.update(supersedes=old["id"], correction_reason=reason.strip()[:500])
    await ensure_indexes(db)

    async def apply(session):
        claimed = await db[COLLECTION].update_one({"id": old["id"], "superseded_by": None},
                                                  {"$set": {"superseded_by": fact["id"]}}, session=session)
        if claimed.matched_count != 1:
            raise HTTPException(409, "That record was just corrected by someone else. Review it again.")
        current = [f for f in await _facts(db, horse_id, session) if not f.get("superseded_by")]
        _check(fact["event"], fact["asserted_date"], current)
        await db[COLLECTION].insert_one(dict(fact), session=session)
        await _sync_horse(db, horse_id, session)
    try:
        await _in_transaction(db, apply)
    except (DuplicateKeyError, HTTPException):
        if await _replayed(db, user, request_id, "correct", horse_id):  # this same correction already landed
            return await view(db, user, horse_id)
        raise
    return await view(db, user, horse_id)


async def view(db, user, horse_id: str) -> Dict[str, Any]:
    horse = await _horse_for(db, user, horse_id)
    facts = await _facts(db, horse_id)
    shown = [{k: f.get(k) for k in ("id", "event", "source", "asserted_date", "source_detail", "note",
                                    "recorded_by_name", "recorded_at", "supersedes", "superseded_by",
                                    "correction_reason")} for f in facts]
    return {"horse_id": horse_id, "facts": shown, "effective": effective(facts),
            "can_record": await may_record(db, user, horse), "events": list(EVENTS), "sources": list(SOURCES),
            "unavailable": list(UNAVAILABLE)}
