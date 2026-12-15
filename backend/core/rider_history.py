"""FF-16-R009: compare selected pieces of a rider's actual history, with no invented score.

Behind ``TRAINING_FEATURES=practice``; event results join only while ``events`` and ``results`` are on too.

The history is what EquineSync recorded, each piece with its date, discipline and source:

* an event result (FF-17-R011): the outcome and the numbers the show office, an official
  results page or the trainer recorded. Families see only the published copy; staff see
  the current record and whether it is published;
* a lesson the trainer recorded as completed. Lessons record no discipline. Management
  and the trainer who taught or covers that lesson see the rating, or an unknown value.
  Other history readers see the same withheld field for every completed lesson;
* a practice self-report: the rider's own account, never an assessment.

A comparison sets the chosen pieces side by side, grouped by discipline and kind. A value one
piece has and another of the same kind lacks is ``unknown`` for the other, never zero; one
the result's own outcome rules out (no placing without a completed round) is ``not_applicable``. Nothing combines pieces
into a score, across disciplines or within one, and nothing draws a clinical or safety
conclusion. Access follows the practice list: management or the rider's trainer, or the
rider's family under the lesson-workspace rule, where a minor's guardian reads for them.
"""
from __future__ import annotations

from datetime import datetime
from math import isfinite
from typing import Any, Dict, List, Tuple

from fastapi import HTTPException

from core.tenancy import barn_filter

RESULT_NUMBERS = ("placing", "class_size", "score", "time_seconds", "faults")
SELECT_MIN, SELECT_MAX = 2, 8
LIMIT = 200
NO_DISCIPLINE = "Not recorded"
CAPPED = "Only the {n} most recent {what} are listed."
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


async def _event_results(db, rider, staff: bool, gaps: List[str]) -> List[Dict[str, Any]]:
    from core import training_event_results as ter
    from core import training_events as te
    query = {"barn_id": rider["barn_id"], "rider_id": rider["id"]}
    if not staff:
        query["published.public"] = {"$exists": True}  # families read only what staff published
    records = await db[ter.RESULTS].find(query, {"_id": 0}).sort([("created_at", -1), ("id", 1)]).to_list(LIMIT)
    if len(records) >= LIMIT:
        gaps.append(CAPPED.format(n=LIMIT, what="event results"))
    events = {e["id"]: e for e in await db[te.EVENTS].find(
        {"barn_id": rider["barn_id"], "archived_at": None, "id": {"$in": sorted({str(r.get("event_id")) for r in records})}},
        {"_id": 0}).to_list(LIMIT)}
    out = []
    for record in records:
        event = events.get(record.get("event_id"))
        if not event or event.get("status") == te.DRAFT or not record.get("id"):
            continue
        public = (record.get("published") or {}).get("public") or {}
        result = (record.get("result") if staff else public.get("result")) or {}
        if not isinstance(result, dict) or not result.get("outcome"):
            continue
        divisions = {d.get("id"): d.get("name") for d in event.get("divisions") or []}
        piece = {"key": f"event_result:{record['id']}", "kind": "event_result",
                 "date": str(event.get("start_date") or "")[:10] or None,
                 "discipline": event.get("discipline") or None,
                 "title": event.get("title"), "division": divisions.get(record.get("division_id")),
                 "source": {"kind": (result.get("source") or {}).get("kind"), "reference": (result.get("source") or {}).get("reference")},
                 "values": {"outcome": result.get("outcome"), **{k: result.get(k) for k in RESULT_NUMBERS}},
                 "not_applicable": _ruled_out(result)}
        if staff:
            published = record.get("published")
            piece["published"] = bool(published)
            piece["published_is_current"] = bool(published) and (published or {}).get("public") == ter._public(record)
        out.append(piece)
    return out


def _ruled_out(result: Dict[str, Any]) -> List[str]:
    """Values the outcome itself rules out (core/training_event_results.clean_result): not unknown, not applicable."""
    if result.get("outcome") == "did_not_start":
        return ["placing", "score", "time_seconds", "faults"]
    if result.get("outcome") != "completed":
        return ["placing"]
    return []


async def _rating_trainers(db, user, staff: bool):
    """Whose lesson ratings this reader may see: management all, a trainer their own and those they cover, families none."""
    from core import barn_grants
    from core.practice_assignments import MANAGEMENT_ROLES
    if not staff:
        return set()
    if (user.get("role") or "").strip().lower() in MANAGEMENT_ROLES:
        return None  # every rating
    return {user.get("id")} | set(await barn_grants.cover_grantor_ids(db, user))


async def _lessons(db, user, rider, staff: bool, zone, gaps: List[str]) -> List[Dict[str, Any]]:
    rows = await db.lessons.find({"barn_id": rider["barn_id"], "completed": True, "deleted_at": {"$exists": False},
                                  "cancelled": {"$ne": True}, "status": {"$ne": "cancelled"},
                                  "$or": [{"rider_id": rider["id"]}, {"substitute_rider_id": rider["id"]}]}, {"_id": 0}
                                 ).sort([("start_time", -1), ("id", 1)]).to_list(LIMIT)
    if len(rows) >= LIMIT:
        gaps.append(CAPPED.format(n=LIMIT, what="completed lessons"))
    raters = await _rating_trainers(db, user, staff)
    out = []
    for row in rows:
        if not row.get("id") or (row.get("substitute_rider_id") or row.get("rider_id")) != rider["id"]:
            continue  # a substitute rode it in this rider's place
        piece = {"key": f"lesson:{row['id']}", "kind": "lesson_completed_by_trainer", "date": _local_day(row.get("start_time"), zone),
                 "discipline": None, "title": row.get("focus") or "Lesson",
                 "source": {"kind": "trainer_record", "reference": row.get("substitute_trainer_name") or row.get("trainer_name")},
                 "values": {}}
        taught_by = row.get("substitute_trainer_id") or row.get("trainer_id") or row.get("trainer_user_id")
        # The withheld projection is identical whether this lesson was rated or not.
        if raters is not None and (not taught_by or taught_by not in raters):
            piece["withheld"] = ["trainer_rating"]
        else:
            rating = row.get("rating")
            if isinstance(rating, (int, float)) and not isinstance(rating, bool) and isfinite(rating):
                piece["values"] = {"trainer_rating": rating}
            else:
                piece["unknown"] = ["trainer_rating"]
        out.append(piece)
    return out


async def _self_reports(db, rider, gaps: List[str]) -> List[Dict[str, Any]]:
    from core import practice_assignments as practice
    rows = await db[practice.REPORTS].find({"barn_id": rider["barn_id"], "rider_id": rider["id"]}, {"_id": 0}
                                           ).sort([("practiced_on", -1), ("id", 1)]).to_list(LIMIT)
    if len(rows) >= LIMIT:
        gaps.append(CAPPED.format(n=LIMIT, what="practice reports"))
    # The text the rider reported against, as stored on the report: no rebuild from the
    # item's history, which the family's own practice view does not show.
    return [{"key": f"practice_report:{row['id']}", "kind": "self_report", "date": row.get("practiced_on"),
             "discipline": None, "title": row.get("item_text_at_report"),
             "source": {"kind": "rider_self_report", "reference": None, "item_version": row.get("item_version")},
             "values": {}} for row in rows if row.get("id")]


async def history(db, user, rider_id: str) -> Dict[str, Any]:
    from core import barn_clock, training_features
    rider, staff = await _reader(db, user, rider_id)
    zone = await barn_clock.barn_zone(db, rider["barn_id"])
    pieces: List[Dict[str, Any]] = []
    gaps: List[str] = []
    if training_features.enabled(training_features.EVENTS) and training_features.enabled(training_features.RESULTS):
        pieces += await _event_results(db, rider, staff, gaps)
    else:
        gaps.append("Event results are not switched on here.")
    pieces += await _lessons(db, user, rider, staff, zone, gaps)
    pieces += await _self_reports(db, rider, gaps)
    pieces.sort(key=lambda p: p["key"])
    pieces.sort(key=lambda p: str(p["date"] or ""), reverse=True)  # newest first; a stable sort keeps key order within a day
    return {"rider_id": rider["id"], "pieces": pieces, "gaps": gaps, "score": None, "note": NOTE}


async def compare(db, user, rider_id: str, select: Any) -> Dict[str, Any]:
    keys = [k.strip() for k in select.split(",")] if isinstance(select, str) else []
    if not SELECT_MIN <= len(keys) <= SELECT_MAX or len(set(keys)) != len(keys) or any(not k or len(k) > 120 for k in keys):
        raise HTTPException(422, f"Choose {SELECT_MIN} to {SELECT_MAX} different pieces of history to compare.")
    view = await history(db, user, rider_id)
    found = {p["key"]: p for p in view["pieces"]}
    if any(k not in found for k in keys):
        raise HTTPException(404, "A chosen piece of history was not found.")
    # One group per discipline and kind: a lesson is never "missing" a show score.
    groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for key in keys:
        piece = found[key]
        groups.setdefault((piece["discipline"] or NO_DISCIPLINE, piece["kind"]), []).append(piece)
    out = []
    for discipline, kind in sorted(groups):
        members = groups[(discipline, kind)]
        fields = {k for p in members for k, v in p["values"].items() if v is not None}
        if kind == "lesson_completed_by_trainer":
            fields.add("trainer_rating")
        ordered = sorted(fields)
        out.append({"discipline": discipline, "kind": kind, "fields": ordered,
                    "pieces": [{**p, "unknown": [k for k in ordered if p["values"].get(k) is None
                                                 and k not in p.get("withheld", [])
                                                 and k not in (p.get("not_applicable") or [])]} for p in members]})
    notes = [NOTE]
    if len(out) > 1:
        notes.append("These pieces differ in discipline or kind, so they are shown in separate groups and not set against each other.")
    return {"rider_id": view["rider_id"], "groups": out, "score": None, "notes": notes}
