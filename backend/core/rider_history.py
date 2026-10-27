"""FF-16-R009: compare selected pieces of a rider's actual history, with no invented score.

Behind ``TRAINING_FEATURES=practice``; event results join only while ``results`` is on too.

The history is what EquineSync recorded, each piece with its date, discipline and source:

* an event result (FF-17-R011): the outcome and the numbers the show office, an official
  results page or the trainer recorded. Families see only the published copy; staff see
  the current record and whether it is published;
* a lesson the trainer recorded as completed. Lessons record no discipline, and the
  trainer's rating stays with staff;
* a practice self-report: the rider's own account, never an assessment.

A comparison sets the chosen pieces side by side, grouped by discipline. A number one piece
has and another lacks is ``unknown`` for the other, never zero. Nothing combines pieces
into a score, across disciplines or within one, and nothing draws a clinical or safety
conclusion. Access follows the practice list: management or the rider's trainer, or the
rider's family under the lesson-workspace rule, where a minor's guardian reads for them.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Tuple

from fastapi import HTTPException

from core.tenancy import barn_filter

RESULT_NUMBERS = ("placing", "class_size", "score", "time_seconds", "faults")
SELECT_MIN, SELECT_MAX = 2, 8
LIMIT = 200
NO_DISCIPLINE = "Not recorded"
NOTE = ("Each piece is shown as recorded, with its source. A value one piece has and another lacks is unknown, not zero. "
        "There is no overall score, and nothing here is a clinical or safety judgement.")


def _local_day(value: Any, zone) -> Any:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value[:10]
    return (moment.astimezone(zone) if moment.tzinfo else moment).date().isoformat()


async def _reader(db, user, rider_id: str) -> Tuple[Dict[str, Any], bool]:
    """The rider and whether the reader is staff, by the practice list's own access rules."""
    from core import practice_assignments as practice
    from core.rider_access import is_rider_staff
    if is_rider_staff(user):
        rider = await practice._rider(db, user, rider_id)
        await practice._require_author(db, user, rider)
        return rider, True
    return await practice._family_rider(db, user, rider_id), False


async def _event_results(db, rider, staff: bool) -> List[Dict[str, Any]]:
    from core import training_event_results as ter
    from core import training_events as te
    records = await db[ter.RESULTS].find({"barn_id": rider["barn_id"], "rider_id": rider["id"]}, {"_id": 0}
                                         ).sort([("event_id", 1), ("id", 1)]).to_list(LIMIT)
    if not staff:
        records = [r for r in records if r.get("published")]
    events = {e["id"]: e for e in await db[te.EVENTS].find(
        {"barn_id": rider["barn_id"], "id": {"$in": sorted({r["event_id"] for r in records})}}, {"_id": 0}).to_list(LIMIT)}
    out = []
    for record in records:
        event = events.get(record["event_id"])
        if not event or event.get("status") == te.DRAFT:
            continue
        result = (record.get("result") if staff else (record["published"]["public"].get("result"))) or {}
        if not result:
            continue
        divisions = {d.get("id"): d.get("name") for d in event.get("divisions") or []}
        piece = {"key": f"event_result:{record['id']}", "kind": "event_result",
                 "date": str(event.get("start_date") or "")[:10] or None,
                 "discipline": event.get("discipline") or None,
                 "title": event.get("title"), "division": divisions.get(record.get("division_id")),
                 "source": {"kind": (result.get("source") or {}).get("kind"), "reference": (result.get("source") or {}).get("reference")},
                 "values": {"outcome": result.get("outcome"), **{k: result.get(k) for k in RESULT_NUMBERS}}}
        if staff:
            published = record.get("published")
            piece["published"] = bool(published)
            piece["published_is_current"] = bool(published) and published["public"] == ter._public(record)
        out.append(piece)
    return out


async def _lessons(db, rider, staff: bool, zone) -> List[Dict[str, Any]]:
    rows = await db.lessons.find({"barn_id": rider["barn_id"], "completed": True, "deleted_at": {"$exists": False},
                                  "$or": [{"rider_id": rider["id"]}, {"substitute_rider_id": rider["id"]}]}, {"_id": 0}
                                 ).sort([("start_time", -1), ("id", 1)]).to_list(LIMIT)
    out = []
    for row in rows:
        if (row.get("substitute_rider_id") or row.get("rider_id")) != rider["id"]:
            continue  # a substitute rode it in this rider's place
        piece = {"key": f"lesson:{row['id']}", "kind": "lesson_completed_by_trainer", "date": _local_day(row.get("start_time"), zone),
                 "discipline": None, "title": row.get("focus") or "Lesson",
                 "source": {"kind": "trainer_record", "reference": row.get("substitute_trainer_name") or row.get("trainer_name")},
                 "values": {}}
        if staff and type(row.get("rating")) is int:
            piece["values"] = {"trainer_rating": row["rating"]}
        out.append(piece)
    return out


async def _self_reports(db, rider) -> List[Dict[str, Any]]:
    from core import practice_assignments as practice
    rows = await db[practice.REPORTS].find({"barn_id": rider["barn_id"], "rider_id": rider["id"]}, {"_id": 0}
                                           ).sort([("practiced_on", -1), ("id", 1)]).to_list(LIMIT)
    items = {i["id"]: i for i in await db[practice.ITEMS].find(
        {"barn_id": rider["barn_id"], "id": {"$in": sorted({r["item_id"] for r in rows})}}, {"_id": 0}).to_list(LIMIT)}
    out = []
    for row in rows:
        item = items.get(row["item_id"]) or {}
        versions = {v.get("text_version"): v.get("text") for v in item.get("versions") or []}
        text = item.get("text") if item.get("text_version") == row["item_version"] else versions.get(row["item_version"])
        out.append({"key": f"practice_report:{row['id']}", "kind": "self_report", "date": row.get("practiced_on"),
                    "discipline": None, "title": text, "source": {"kind": "rider_self_report", "reference": None,
                                                                 "item_version": row["item_version"]},
                    "values": {}})
    return out


async def history(db, user, rider_id: str) -> Dict[str, Any]:
    from core import barn_clock, training_features
    rider, staff = await _reader(db, user, rider_id)
    zone = await barn_clock.barn_zone(db, rider["barn_id"])
    pieces: List[Dict[str, Any]] = []
    gaps: List[str] = []
    if training_features.enabled(training_features.RESULTS):
        pieces += await _event_results(db, rider, staff)
    else:
        gaps.append("Event results are not switched on here.")
    pieces += await _lessons(db, rider, staff, zone)
    pieces += await _self_reports(db, rider)
    pieces.sort(key=lambda p: p["key"])
    pieces.sort(key=lambda p: str(p["date"] or ""), reverse=True)  # newest first; a stable sort keeps key order within a day
    return {"rider_id": rider["id"], "pieces": pieces, "gaps": gaps, "score": None, "note": NOTE}


async def compare(db, user, rider_id: str, select: Any) -> Dict[str, Any]:
    keys = [k.strip() for k in select.split(",")] if isinstance(select, str) else []
    if not SELECT_MIN <= len(keys) <= SELECT_MAX or len(set(keys)) != len(keys) or any(not k or len(k) > 120 for k in keys):
        raise HTTPException(422, f"Choose {SELECT_MIN} to {SELECT_MAX} different pieces of history to compare.")
    found = {p["key"]: p for p in (await history(db, user, rider_id))["pieces"]}
    if any(k not in found for k in keys):
        raise HTTPException(404, "A chosen piece of history was not found.")
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for key in keys:
        piece = found[key]
        groups.setdefault(piece["discipline"] or NO_DISCIPLINE, []).append(piece)
    out = []
    for discipline in sorted(groups):
        members = groups[discipline]
        recorded = sorted({k for p in members for k, v in p["values"].items() if v is not None})
        out.append({"discipline": discipline,
                    "fields": recorded,
                    "pieces": [{**p, "unknown": [k for k in recorded if p["values"].get(k) is None]} for p in members]})
    notes = [NOTE]
    if len(out) > 1:
        notes.append("These pieces come from different disciplines, or record none, so they are shown in separate groups and not set against each other.")
    return {"rider_id": rider_id, "groups": out, "score": None, "notes": notes}
