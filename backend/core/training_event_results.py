"""Actual event results, trainer review and deliberate publication (FF-17-R011).

Behind ``TRAINING_FEATURES`` naming both ``events`` and ``results``.

Staff record what actually happened for one entered pair: the outcome
(completed, eliminated, retired, did not start) and, as the discipline uses
them, placing out of a class size, score, time and faults. The result keeps
the entry's stable rider, horse and division ids, never typed names.

Every result names its source: the show office's results, an official
results page, or the trainer's own observation, with a reference a person can
check. A planned ride time, an itinerary or an AI extraction is not a result,
and no source kind exists for them. Nothing is recorded before the event's
first day in the barn's own zone.

A trainer may add feedback and next steps. Families see nothing until staff
publish: publishing freezes a snapshot of the result and the review, and the
family reads that snapshot. Later edits change the staff view only, which
shows that the published snapshot is out of date, until staff publish again.
Publishing makes the snapshot readable in EquineSync; it sends no notice.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

RESULTS = "training_event_results"
OUTCOMES = ("completed", "eliminated", "retired", "did_not_start")
SOURCE_KINDS = ("show_office_results", "official_results_page", "trainer_observed")
NUMBERS = {"placing": (1, 10000, int), "class_size": (1, 10000, int), "score": (0, 100000, float),
           "time_seconds": (0, 86400, float), "faults": (0, 1000, float)}
TEXT_LIMIT = 2000


def _te():
    from core import training_events as te
    return te


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any, field: str, required: bool = False) -> Optional[str]:
    # Whitespace is no reference: a source a person cannot check is no source.
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > TEXT_LIMIT:
        raise HTTPException(422, f"{field} must be text of at most {TEXT_LIMIT} characters.")
    return value.strip() or None


def clean_result(body: Dict[str, Any]) -> Dict[str, Any]:
    outcome = body.get("outcome")
    if outcome not in OUTCOMES:
        raise HTTPException(422, "outcome must be completed, eliminated, retired or did_not_start.")
    source = body.get("source")
    if not isinstance(source, dict) or source.get("kind") not in SOURCE_KINDS:
        raise HTTPException(422, "Name the result's source: the show office's results, an official results page, "
                                 "or your own observation. A planned ride time or an AI extraction is not a result.")
    result: Dict[str, Any] = {"outcome": outcome,
                              "source": {"kind": source["kind"], "reference": _text(source.get("reference"), "source.reference", True)}}
    for key, (low, high, kind) in NUMBERS.items():
        value = body.get(key)
        if value is None:
            result[key] = None
            continue
        if type(value) is bool or not isinstance(value, (int, float)) or (kind is int and type(value) is not int) or not low <= value <= high:
            raise HTTPException(422, f"{key} must be a number from {low} to {high}.")
        result[key] = value
    if result["placing"] is not None and result["class_size"] is not None and result["placing"] > result["class_size"]:
        raise HTTPException(422, "placing cannot be greater than class_size.")
    if outcome != "completed" and result["placing"] is not None:
        raise HTTPException(422, "Only a completed round has a placing.")
    if outcome == "did_not_start" and any(result[k] is not None for k in ("score", "time_seconds", "faults")):
        raise HTTPException(422, "A pair that did not start has no score, time or faults.")
    return result


async def _barn_today(db, barn_id: str) -> str:
    from core import barn_clock
    return _utcnow().astimezone(await barn_clock.barn_zone(db, barn_id)).date().isoformat()


def _started(event, today: str) -> bool:
    first = event.get("start_date")
    return bool(first) and str(first)[:10] <= today


async def _entry(db, event, entry_id: str) -> Dict[str, Any]:
    te = _te()
    entry = await db[te.ENTRIES].find_one({"id": te._id(entry_id, "entry_id"), "event_id": event["id"], "barn_id": event["barn_id"]}, {"_id": 0})
    if not entry:
        raise HTTPException(404, "Entry not found")
    return entry


def _public(record: Dict[str, Any]) -> Dict[str, Any]:
    """What a family may read: the result and the review text, never who recorded it or when."""
    return {"result": {k: v for k, v in (record.get("result") or {}).items() if k not in ("recorded_by_user_id", "recorded_at")},
            "review": {k: (record.get("review") or {}).get(k) for k in ("feedback", "next_steps")}}


async def results_view(db, user, event_id: str) -> Dict[str, Any]:
    te = _te()
    await te.require_family_read(db, user)
    event = await te._event(db, user, te._id(event_id, "event_id"))
    staff = te.is_staff(user)
    if event["status"] == te.DRAFT and not staff:
        raise HTTPException(404, "Event not found")
    records = await db[RESULTS].find({"event_id": event["id"], "barn_id": event["barn_id"]}, {"_id": 0}).sort("entry_id", 1).to_list(5000)
    if not staff:
        own = await te._own_rider_ids(db, user)
        records = [r for r in records if r["rider_id"] in own and r.get("published")]
    entries = [{"rider_id": r["rider_id"], "horse_id": r.get("horse_id")} for r in records]
    names = await te._subject_names(db, user, entries)
    divisions = {d["id"]: d["name"] for d in event.get("divisions") or []}
    rows = []
    for r in records:
        base = {"entry_id": r["entry_id"], "rider_name": names["riders"].get(r["rider_id"]),
                "horse_name": names["horses"].get(r.get("horse_id")) if r.get("horse_id") else None,
                "division": divisions.get(r.get("division_id"))}
        if staff:
            published = r.get("published")
            rows.append({**base, "rider_id": r["rider_id"], "horse_id": r.get("horse_id"), "version": r["version"],
                         "result": r.get("result"), "review": r.get("review"), "published": published,
                         "published_is_current": bool(published) and published["public"] == _public(r)})
        else:
            rows.append({**base, **r["published"]["public"], "published_at": r["published"]["at"]})
    return {"event_id": event["id"], "results": rows,
            "note": "Actual results from a named source. Publishing makes them readable here; no notice is sent."}


async def _step(db, user, event_id, entry_id, body, op, change):
    """One versioned, idempotent change to an entry's result, inside the event fence.

    Withdrawals and cancellations take the same fence, so a result is never
    written for a pair that left, or an event that was cancelled, meanwhile.
    """
    from core.permissions import require_permission
    te = _te()
    require_permission(user, "training:write")
    request_id = te.request_id_of(body.get("request_id"))
    version = te._version(body)
    body_hash = te._digest([op, body])
    event = await te._event(db, user, te._id(event_id, "event_id"))
    entry_id = (await _entry(db, event, entry_id))["id"]
    today = await _barn_today(db, event["barn_id"])
    await db[RESULTS].create_index([("entry_id", 1)], unique=True, name="training_event_results_one_per_entry")

    async def run(session):
        fenced = await te._fence(db, user, event["id"], session)
        entry = await db[te.ENTRIES].find_one({"id": entry_id, "event_id": fenced["id"], "barn_id": fenced["barn_id"]}, {"_id": 0},
                                              session=session)
        record = await db[RESULTS].find_one({"entry_id": entry_id, "barn_id": fenced["barn_id"]}, {"_id": 0}, session=session) or {"version": 0}
        if te._logged(record, request_id, body_hash):
            return
        if version != record["version"]:
            raise te._changed("result_changed", "This result changed. Review it again.")
        if fenced["status"] in (te.DRAFT, te.CANCELLED):
            raise te._changed("event_not_running", "Results are kept only for an event that ran.")
        if not entry or entry["state"] != te.ENTERED or not entry.get("active"):
            raise te._changed("not_entered", "Only an entered pair has a result.")
        # The start date read inside the fence, so a date moved meanwhile is the one judged.
        changes = await change(fenced, entry, record, _started(fenced, today))
        first = record["version"] == 0
        update = {"$set": {**changes, "updated_at": te._now(), "updated_by_user_id": user.get("id")}, "$inc": {"version": 1},
                  "$push": te._push_log(te._log_entry(request_id, op, user, body_hash))}
        if first:
            # The entry's stable subject ids, fixed when the result is first recorded.
            update["$setOnInsert"] = {"id": te._new("ter"), "event_id": fenced["id"], "rider_id": entry["rider_id"],
                                      "horse_id": entry.get("horse_id"), "division_id": entry.get("division_id"),
                                      "created_at": te._now()}
        result = await db[RESULTS].update_one(
            {"entry_id": entry_id, "barn_id": fenced["barn_id"],
             **({"version": {"$exists": False}} if first else {"version": record["version"]})},
            update, upsert=first, session=session)
        if not (result.modified_count == 1 or result.upserted_id):
            raise te._changed("result_changed", "This result changed. Review it again.")

    from pymongo.errors import DuplicateKeyError
    try:
        await te._transaction(db, run)
    except DuplicateKeyError:  # the unique index refused a racing first write: never an overwrite
        raise te._changed("result_changed", "This result changed. Review it again.") from None
    return await results_view(db, user, event["id"])


async def record_result(db, user, event_id: str, entry_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    result = clean_result(body)

    async def change(event, entry, record, started):
        if not started:
            raise te._changed("event_not_started", "This event has not started yet, so there is no actual result to record.")
        return {"result": {**result, "recorded_by_user_id": user.get("id"), "recorded_at": te._now()}}
    return await _step(db, user, event_id, entry_id, body, "result", change)


async def review_result(db, user, event_id: str, entry_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    feedback = _text(body.get("feedback"), "feedback")
    next_steps = _text(body.get("next_steps"), "next_steps")

    async def change(event, entry, record, started):
        if not record.get("result"):
            raise _te()._changed("no_result", "Record the result before reviewing it.")
        return {"review": {"feedback": feedback, "next_steps": next_steps, "reviewed_by_user_id": user.get("id"),
                           "reviewed_at": _te()._now()}}
    return await _step(db, user, event_id, entry_id, body, "review", change)


async def publish_result(db, user, event_id: str, entry_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    async def change(event, entry, record, started):
        if not record.get("result"):
            raise _te()._changed("no_result", "Record the result before publishing it.")
        # Families read this frozen copy; staff see when it no longer matches the record.
        return {"published": {"public": _public(record), "at": _te()._now(), "by_user_id": user.get("id"),
                              "record_version": record["version"]}}
    return await _step(db, user, event_id, entry_id, body, "publish", change)
