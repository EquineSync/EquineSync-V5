"""FF-14-R002 round 1: counting agreement allowances (design note agreed by the lead, 21 Nov 2026; board #1610).

Founder rulings (verbatim):
- A1 "A1 they lapse" (18 Nov 2026 23:55:07Z): unused units lapse at the period's end; no version has a carryover term.
- A2 "A2 the barn's time zone" (18 Nov 2026 23:55:11Z): periods and a lesson's date are read on the barn's clock.
- GP5b "GP5b yes, a paid agreement goes first" (19 Nov 2026 10:39:21Z).
- EX5 "EX5 yes, as a completed lesson, but trainer may select for credits to be returned (this applies for any late
  cancel credit)." (21 Nov 2026 20:39:35Z)

What uses a unit: a lesson with the agreement's trainer, for the agreement's rider or student, dated inside the version
in force, when it is completed or when its family cancels it late. Each use is a row in ``lesson_allowance_uses``,
written in the completion's (or the cancel's) own transaction, which increments the trainer's coverage fence
(core.lesson_coverage_safety.transaction) and the rider's authority rows. A row is never deleted: a reopen, or the
trainer for a late cancel, marks it returned. Remaining = the count of the allowance the lesson's day falls in (see
period_count: its run of days in the period, pro-rated), minus the uses not returned whose lessons fall on those days.
The record is what Finance reads for lessons beyond the allowance (E1); nothing here writes money.

The founder's answers to AQ1-AQ7 (22 Nov 2026, relayed by the lead) are quoted where each is built, one place each.

Off unless ``TRAINING_FEATURES`` names ``allowance_counting`` and ``lessons``. Off, completion and cancel behave as
before and needs_review's refusal stands. On, a horse agreement is out of a lesson's coverage (AQ7; the lead, 22 Nov):
it neither counts nor refuses. Round 1 has no screens. Operational users get no agreement id, terms or payer: a lesson
carries only an opaque use id and its state.
"""
from __future__ import annotations

import calendar
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError

from core.tenancy import barn_filter, resolve_barn_id

COLLECTION = "lesson_allowance_uses"
# AQ7 "Lessons refer to rider and training sessions refer to horse only training" (22 Nov 2026 02:25:37Z): a lesson
# counts against a rider's or student's agreement, never a horse's (horse-only training sessions are a later addendum).
COUNTED_KINDS = frozenset({"rider", "student"})
# Whether a horse agreement in force still refuses a lesson that would use a package credit, as needs_review does with
# the switch off. The lead, 22 Nov 2026, per AQ7: with the switch on it is out of a lesson's coverage, so it neither
# counts nor refuses (an over-refusal the switch removes).
HORSE_AGREEMENTS_HOLD_LESSONS = False
PERIODS = ("weekly", "monthly", "contract_term")
MAX_ROWS = 10000  # as needs_review: more agreements or programs than this is a review, not a partial read
LESSON_FIELDS = ("allowance_use_id", "allowance_state", "allowance_returned_use_id")

REVIEW_CODE = "lesson_coverage_review_required"
REVIEW_MESSAGE = "Completion not recorded — agreement coverage needs review."

# AQ1 "AQ1 no, it counts when completed" (22 Nov 2026 00:38:42Z): a booked lesson holds nothing.
# AQ2 "AQ2 yes, and the trainer can return it" (00:38:55Z): a late cancel uses a unit as a completed lesson does (EX5).
USES = ("completed", "late_cancel")


def on() -> bool:
    from core import training_features as tf
    return tf.enabled(tf.LESSONS) and tf.enabled(tf.ALLOWANCE_COUNTING)


# AQ6 "Trainer decides standard group lesson rate, and it is not required to be a part of the lesson agreement."
# (22 Nov 2026 00:54:23Z). AQ6a: "AQ6a the trainer's group rate when the payer accepted" (02:39:37Z).
def is_group(lesson: Dict[str, Any]) -> bool:
    from core import lesson_group_vacancies
    return lesson_group_vacancies.is_group(lesson)


def counts(lesson: Dict[str, Any]) -> bool:
    """Individual cancellations use the allowance transaction. Groups have their own cancellation path."""
    return on() and not is_group(lesson)


def decided_kinds(lesson: Dict[str, Any]) -> frozenset:
    """The beneficiary kinds needs_review leaves to this module for this lesson (none while the switch is off): the
    counted kinds for a counted lesson, and with the switch on, a horse for any lesson (AQ7: it covers none)."""
    horse = frozenset({"horse"}) if on() and not HORSE_AGREEMENTS_HOLD_LESSONS else frozenset()
    return horse | (COUNTED_KINDS if counts(lesson) else frozenset())


# AQ3 "AQ3 Monday, and the calendar month" (22 Nov 2026 00:39:28Z), on the barn's clock (A2). A contract term is the
# version's own dates, its end open when the version has none.
def period_bounds(period: str, day: date, version: Dict[str, Any]) -> Tuple[date, Optional[date]]:
    if period == "weekly":
        start = day - timedelta(days=day.weekday())
        return start, start + timedelta(days=min(6, (date.max - start).days))  # the last week of 9999 ends with it
    if period == "monthly":
        return day.replace(day=1), day.replace(day=calendar.monthrange(day.year, day.month)[1])
    through = version.get("effective_through")
    return date.fromisoformat(version["effective_from"]), (date.fromisoformat(through) if through else None)


def period_count(accepted: List[Dict[str, Any]], version: Dict[str, Any], start: date, end: Optional[date],
                 day: date) -> Tuple[Optional[Dict[str, Any]], Optional[int], date, Optional[date]]:
    """The count of the allowance the lesson falls in, the version it comes from, and the first and last days of that
    allowance in the period (no last day for an open-ended term); the count is None when that version can't be read.

    The lesson is judged by ``version``, the one in force on its own date, and its period by that version's allowance
    period. Within the period, an allowance is one uninterrupted run of days: a change of kind ends the old allowance the
    day before the new version and starts the new one that day, each pro-rated by its own days in force (the lead, 22
    Nov 2026), and a kind that resumes later in the period starts a new allowance (CodeRabbit on #1642, per that ruling).
    A count change within a week's or a month's run keeps the count of the version in force at the run's start (the
    lead, 21 Nov). An agreement's first and last periods are pro-rated the same way (AQ4, AQ4b).

    A contract term is its version's own dates, so each term is its own allowance: one cut short by a later version,
    of another kind (the lead, 22 Nov, ruling A) or a new term, is pro-rated by its own days in force over the term's
    days. "An open-ended term has no length to divide by, so it keeps its whole count" (ruling A)."""
    kind = version["allowance_period"]
    if kind == "contract_term" and end is None:
        # Its whole count (ruling A), over its own days only: a later version starts the day it begins, so the term's
        # balance holds no use of that version's (CodeRabbit on #1642). The version in force on the lesson's day began
        # before every later one, so this last day is on or after that day.
        later = [date.fromisoformat(item["effective_from"]) for item in accepted
                 if item["effective_from"] > version["effective_from"]]
        return version, _count(version), start, (min(later) - timedelta(days=1)) if later else None
    first, last = segment(accepted, version, start, end, day)
    counted = _version_on(accepted, first)
    count = _count(counted)
    if count is None:
        return counted, None, first, last
    return counted, prorated_count(count, first, last, start, end, counted), first, last


def _version_on(accepted: List[Dict[str, Any]], day: date) -> Optional[Dict[str, Any]]:
    from core.trainer_billing_authority import version_at
    return version_at({"versions": accepted}, day.isoformat())


def _of_kind(accepted: List[Dict[str, Any]], version: Dict[str, Any], day: date) -> bool:
    """Whether the day belongs to the lesson's allowance: a week's or a month's of the same kind, or the term itself."""
    found = _version_on(accepted, day)
    if found is None:
        return False
    if version["allowance_period"] == "contract_term":  # a term is known by its start and number (_accepted's key)
        return (found["effective_from"], found["version"]) == (version["effective_from"], version["version"])
    return found.get("allowance_period") == version["allowance_period"]


def segment(accepted: List[Dict[str, Any]], version: Dict[str, Any], start: date, end: date, day: date) -> Tuple[date, date]:
    """The uninterrupted run of the lesson's allowance, inside the period and both ends included, that holds the
    lesson's day. The version in force changes only on a version's first day or the day after its last, so the period
    is cut there and only those cuts are looked at: no day is walked, however long a term is."""
    cuts = {start}
    for item in accepted:
        changes = [date.fromisoformat(item["effective_from"])]
        if item.get("effective_through") and date.fromisoformat(item["effective_through"]) < end:  # none past 9999-12-31
            changes.append(date.fromisoformat(item["effective_through"]) + timedelta(days=1))
        cuts.update(change for change in changes if start < change <= end)
    ordered = sorted(cuts)
    spans = [(first, (ordered[index + 1] - timedelta(days=1)) if index + 1 < len(ordered) else end)
             for index, first in enumerate(ordered)]
    here = next(index for index, (first, last) in enumerate(spans) if first <= day <= last)
    low = here
    while low > 0 and _of_kind(accepted, version, spans[low - 1][0]):
        low -= 1
    high = here
    while high < len(spans) - 1 and _of_kind(accepted, version, spans[high + 1][0]):
        high += 1
    return spans[low][0], spans[high][1]


# AQ4a-r (22 Nov 04:44:55Z): count each Monday-Sunday week touched by a partial month
# as one quarter of its allowance. TR-3 (10:47:36Z) keeps full and custom choices too.
def prorated_count(count: int, first: date, last: date, start: date, end: date, version: Dict[str, Any]) -> int:
    method = proration_method(version)
    if (first == start and last == end) or method == "full":
        return count
    if method == "custom":
        return version["custom_count"]
    if method == "by_week" and version["allowance_period"] == "monthly":
        weeks = 1 + (first.weekday() + (last - first).days) // 7
        return min(count, round_share(count * weeks, 4))
    return round_share(count * ((last - first).days + 1), (end - start).days + 1)


def proration_method(version: Dict[str, Any]) -> str:
    return version.get("proration_method", "by_day")


def valid_part_period_terms(method: str, custom: Optional[int], period: str, count: int) -> bool:
    if method == "custom":
        return period != "not_included" and type(custom) is int and 0 <= custom <= count
    if custom is not None:
        return False
    if method == "by_week":
        return period in ("weekly", "monthly")
    return method == "by_day" or (method == "full" and period != "not_included")


def round_share(numerator: int, denominator: int) -> int:
    """AQ4a: always round up (integers only)."""
    return -(-numerator // denominator)


# AQ5 "AQ5 yes, lessons go on" (22 Nov 2026 00:42:38Z): an unpaid period invoice doesn't stop an accepted, in-force
# version covering lessons; the invoice follows the normal unpaid path.
def in_good_standing(agreement: Dict[str, Any], version: Dict[str, Any]) -> bool:
    return True


@dataclass(frozen=True)
class Decision:
    """What one lesson's counted agreements say: ``none`` (no counted agreement covers it), ``use`` (a unit is left),
    ``none_left`` (a counted agreement covers it with no unit left) or ``review`` (the agreements can't be resolved)."""
    state: str
    agreement: Optional[Dict[str, Any]] = None
    version: Optional[Dict[str, Any]] = None
    count_version: Optional[Dict[str, Any]] = None
    start: Optional[date] = None
    end: Optional[date] = None
    day: Optional[date] = None
    segment_start: Optional[date] = None  # the first day of the allowance holding the lesson, in the period
    segment_end: Optional[date] = None  # its last day (none for an open-ended term)
    zone: Optional[str] = None
    count: int = 0
    unit_quarters: int = 4
    used_quarters: int = 0


NONE = Decision("none")
REVIEW = Decision("review")


# GP5b, "a paid agreement goes first", round 1 builds its first step only: a unit left covers the lesson and no package
# credit is used; with none left, the package credit is used as before. Group credits and the fraction are round 2.
def package_used(decision: Optional[Decision]) -> bool:
    return decision is None or decision.state != "use"


def review() -> Dict[str, str]:
    return {"code": REVIEW_CODE, "message": REVIEW_MESSAGE, "effect": "not_recorded"}


def lesson_day(start_time: Any, zone) -> Optional[date]:
    """The lesson's start date on the barn's clock; a start with no offset is the barn's wall clock already."""
    try:
        parsed = datetime.fromisoformat(str(start_time).replace("Z", "+00:00"))
        return (parsed.astimezone(zone) if parsed.tzinfo else parsed).date()
    except (TypeError, ValueError, OverflowError):  # past the date range on the barn's clock: no day, a review
        return None


def _date(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _accepted(row: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """The agreement's accepted versions, or None when any version can't be read (as needs_review, which refuses)."""
    versions = row.get("versions")
    if not isinstance(versions, list):
        return None
    accepted = []
    for version in versions:
        if not isinstance(version, dict):
            return None
        status = version.get("status")
        if status == "withdrawn":
            from core.trainer_agreement_changes import recorded_withdrawal
            if recorded_withdrawal(row, version):
                continue
        if not isinstance(status, str) or status not in {"pending", "accepted", "declined"}:
            return None
        if status != "accepted":
            continue
        first, through = _date(version.get("effective_from")), version.get("effective_through")
        last = _date(through) if through is not None else None
        if not first or (through is not None and not last) or (last and last < first):
            return None
        if not isinstance(version.get("version"), int) or isinstance(version.get("version"), bool):
            return None
        accepted.append({**version, "effective_from": first, "effective_through": last})
    keys = [(v["effective_from"], v["version"]) for v in accepted]
    return accepted if len(keys) == len(set(keys)) else None


def _count(version: Optional[Dict[str, Any]]) -> Optional[int]:
    """A version's count for a period: 0 for none included, None when it can't be read."""
    if version is None:
        return None
    count, period = version.get("allowance_count"), version.get("allowance_period")
    if type(count) is not int or not valid_part_period_terms(
            proration_method(version), version.get("custom_count"), period, count):
        return None
    if period == "not_included":
        return 0 if count == 0 else None
    return count if period in PERIODS and 0 <= count <= MAX_ROWS else None


async def allowance_zone(db, user, session=None):
    from core import barn_clock
    from core.lesson_coverage_safety import _SessionDB
    from core.tenancy import find_barn_doc
    store = _SessionDB(db, session) if session is not None else db
    return barn_clock.zone_for(((await find_barn_doc(store, resolve_barn_id(user))) or {}).get("timezone"))


async def open_uses(db, user, agreement_id: str, first: date, last: Optional[date], session=None, *, rider_id=None) -> Optional[int]:
    """Quarter-units not returned of one allowance: the agreement's uses whose lesson falls on its days, first to last.

    A use belongs to the allowance its lesson's date falls in as the agreement reads now, not the one recorded when it
    was written: each lesson is judged by the version in force on its own date (the lead, 21 Nov), so a version accepted
    later that covers a used lesson's date takes that use into its own balance (CodeRabbit on #1642)."""
    dates = {"$gte": first.isoformat(), **({"$lte": last.isoformat()} if last else {})}
    match = barn_filter(user, {"agreement_id": agreement_id, "lesson_date": dates, "state": "used"})
    if rider_id is not None:
        match["rider_id"] = rider_id
    # Uses recorded before fractions were introduced each consumed one whole unit.
    groups = db[COLLECTION].aggregate([
        {"$match": match},
        {"$group": {"_id": {"$ifNull": ["$unit_quarters", 4]}, "uses": {"$sum": 1}}},
    ], **({"session": session} if session is not None else {}))
    total = 0
    async for group in groups:
        rate = group["_id"]
        if type(rate) is not int or rate not in (1, 2, 4):
            return None
        total += rate * group["uses"]
    return total



async def period_uses(db, user, agreement_id: str, first: date, last: Optional[date], *, rider_id=None) -> Optional[List[Dict[str, Any]]]:
    """FF-14-R010 (a): each use of one allowance on its days, first to last, returned ones too, oldest lesson first.

    Matched as open_uses matches, so the uses not returned add up to its count. None when a use's units can't be read,
    as open_uses answers then: the list is not shown rather than shown wrong."""
    dates = {"$gte": first.isoformat(), **({"$lte": last.isoformat()} if last else {})}
    match = barn_filter(user, {"agreement_id": agreement_id, "lesson_date": dates, "state": {"$in": ["used", "returned"]}})
    if rider_id is not None:
        match["rider_id"] = rider_id
    fields = {"_id": 0, "id": 1, "lesson_id": 1, "rider_id": 1, "lesson_date": 1, "kind": 1, "state": 1, "unit_quarters": 1,
              "version": 1}
    out = []
    async for use in db[COLLECTION].find(match, fields).sort([("lesson_date", 1), ("used_at", 1), ("id", 1)]):
        rate = 4 if use.get("unit_quarters") is None else use["unit_quarters"]
        if type(rate) is not int or rate not in (1, 2, 4):
            return None
        out.append({"lesson_id": use.get("lesson_id"), "rider_id": use.get("rider_id"),
                    "kind": "late_cancel" if use.get("kind") == "late_cancel" else "lesson",
                    "returned": use.get("state") == "returned", "quarters": rate, "version": use.get("version")})
    return out

def _evidenced(version: Dict[str, Any]) -> bool:
    """The version's acceptance evidence, as needs_review reads it: the payer accepted these very terms."""
    return bool(version.get("source_hash") and version.get("accepted_source_hash") == version.get("source_hash")
                and version.get("payer_user_id") and version.get("accepted_by") == version.get("payer_user_id"))


def named_allowances_on():
    from core import training_features
    return on() and training_features.enabled(training_features.CONTRACT_PARTIES)


def _use_scope(version, rider_id):
    roster = version.get("beneficiary") or {}
    if roster.get("kind") == "named_riders" and roster["allowance_mode"] == "per_rider":
        return {"rider_id": rider_id}
    return {}


async def named_terms_current(db, user, row, version, accepted, session=None):
    """Verify the immutable parties, source and current payer authority using the producer's rules."""
    from core import trainer_named_rider_agreements as named
    from core.lesson_coverage_safety import _SessionDB

    roster = version["beneficiary"]
    ids = roster.get("rider_ids")
    if (not isinstance(row.get("id"), str) or not row["id"].startswith(named.PREFIX)
            or not isinstance(row.get("program_id"), str) or not isinstance(ids, list) or len(ids) != 2
            or not all(isinstance(i, str) and i for i in ids) or len(set(ids)) != 2):
        return False
    for item in accepted:
        beneficiary = item.get("beneficiary") or {}
        if (not isinstance(beneficiary, dict) or beneficiary.get("kind") != "named_riders"
                or beneficiary.get("rider_ids") != ids
                or beneficiary.get("allowance_mode") not in ("shared", "per_rider")
                or item.get("payer_user_id") != version.get("payer_user_id") or not _evidenced(item)):
            return False
        snapshot = {k: v for k, v in item.items() if k not in named._DECISION_FIELDS}
        if named.tba._terms_hash([row["id"], row["program_id"], snapshot]) != item["source_hash"]:
            return False
    store = _SessionDB(db, session) if session is not None else db
    try:
        await named._rider_names(store, user, version["payer_user_id"], roster, writing=session is not None)
    except HTTPException as error:
        if error.status_code in (403, 404, 409):
            return False
        raise
    return True


async def current_period(db, user, row, version, day, zone, *, rider_id=None):
    """Balance for a family-visible, accepted rider or student agreement, in quarter-units."""
    accepted = _accepted(row)
    if not accepted or not _evidenced(version) or _count(version) is None:
        return None
    if (version.get("beneficiary") or {}).get("kind") == "named_riders":
        if rider_id not in version["beneficiary"]["rider_ids"]:
            return None
    elif any(v.get("beneficiary") != version.get("beneficiary") or
           v.get("payer_user_id") != version.get("payer_user_id") for v in accepted):
        return None  # A family read cannot aggregate another beneficiary's history.
    start, end = period_bounds(version["allowance_period"], day, version)
    counted, count, first, last = period_count(accepted, version, start, end, day)
    if count is None or not _evidenced(counted):
        return None
    used = await open_uses(db, user, row["id"], first, last, **_use_scope(version, rider_id))
    if used is None:
        return None
    return {"start": first.isoformat(), "end": last.isoformat() if last else None, "zone": zone.key,
            "total_quarters": count * 4, "used_quarters": used, "remaining_quarters": max(0, count * 4 - used)}


async def attach_trainer_uses(db, user, lessons):
    """Return only the signed-in trainer's recorded uses on their current lesson and rider."""
    def assignment(row):
        trainer = row.get("substitute_trainer_id") or row.get("trainer_id") or row.get("trainer_user_id")
        rider = row.get("substitute_rider_id") or row.get("rider_id")
        return trainer, rider

    owned = {row["id"]: row for row in lessons if assignment(row)[0] == user["id"]}
    histories = {}
    if not owned:
        return
    fields = ("id", "lesson_id", "agreement_id", "version", "kind", "state", "unit_quarters")
    query = barn_filter(user, {"trainer_user_id": user["id"], "lesson_id": {"$in": list(owned)}})
    projection = {key: 1 for key in (*fields, "rider_id")}
    async for use in db[COLLECTION].find(query, projection).sort([("used_at", 1), ("id", 1)]):
        lesson = owned.get(use["lesson_id"])
        if not lesson or not use.get("rider_id") or use["rider_id"] != assignment(lesson)[1]:
            continue
        rate = use.get("unit_quarters", 4)
        if type(rate) is not int or rate not in (1, 2, 4) or use.get("state") not in ("used", "returned"):
            continue
        history = {key: use.get(key) for key in fields}
        history["unit_quarters"] = rate
        histories.setdefault(lesson["id"], []).append(history)
    if histories:
        fields = ("id", "trainer_id", "trainer_user_id", "substitute_trainer_id", "rider_id", "substitute_rider_id")
        query = barn_filter(user, {"id": {"$in": list(histories)}})
        async for current in db.lessons.find(query, {key: 1 for key in fields}):
            lesson = owned[current["id"]]
            if assignment(current) == assignment(lesson):
                lesson["allowance_uses"] = histories[current["id"]]


async def _read(cache, key, load):
    if cache is None:
        return await load()
    if key not in cache:
        cache[key] = await load()
    return cache[key]


async def decide(db, user, lesson: Dict[str, Any], session=None, *, booking_reads=None) -> Decision:
    """What this lesson's rider and student agreements say, read in the caller's transaction when it passes one.
    Checks the agreement rows as needs_review does, so whatever it would refuse is a review here too."""
    if not on():
        return NONE
    from core.trainer_billing_authority import version_at
    opts = {"session": session} if session is not None else {}
    trainer = lesson.get("trainer_id") or lesson.get("trainer_user_id")
    if not trainer:
        return NONE
    programs = await _read(booking_reads, ("programs", trainer), lambda:
        db.trainer_billing_programs.find(barn_filter(user, {"trainer_user_id": trainer}), {"_id": 0},
                                         **opts).to_list(MAX_ROWS + 1))
    if len(programs) > MAX_ROWS or any(not p.get("id") for p in programs):
        return REVIEW
    query = {"$or": [{"trainer_user_id": trainer}, {"program_id": {"$in": [p["id"] for p in programs]}}]}
    group = is_group(lesson)
    if group:
        query["versions"] = {"$elemMatch": {"status": "accepted", "group_lesson_quarters": {"$exists": True}}}
    rows = await _read(booking_reads, ("agreements", trainer, group), lambda:
        db.trainer_billing_agreements.find(barn_filter(user, query), {"_id": 0}, **opts).to_list(MAX_ROWS + 1))
    if len(rows) > MAX_ROWS:
        return REVIEW
    named_rows = []
    if named_allowances_on():
        from core.trainer_named_rider_agreements import COLLECTION as named_collection
        named_rows = await _read(booking_reads, ("named_agreements", trainer, group), lambda:
            db[named_collection].find(barn_filter(user, query), {"_id": 0}, **opts).to_list(MAX_ROWS + 1))
    if len(rows) + len(named_rows) > MAX_ROWS:
        return REVIEW
    if group and not rows and not named_rows:
        return NONE
    rider_id = lesson.get("rider_id")
    if booking_reads is not None and not isinstance(rider_id, str):
        return REVIEW
    rider = await _read(booking_reads, ("rider", rider_id), lambda:
        db.riders.find_one(barn_filter(user, {"id": rider_id}), {"_id": 0}, **opts))
    if not rider or not isinstance(rider.get("id"), str) or not rider["id"] or rider["id"] != lesson.get("rider_id"):
        return REVIEW  # a list or empty id still matches the lookup; a legacy row is a review, never an error
    if lesson.get("student_profile_id") and lesson["student_profile_id"] != rider.get("student_profile_id"):
        return REVIEW
    zone = await _read(booking_reads, ("zone",), lambda: allowance_zone(db, user, session))
    day = lesson_day(lesson.get("start_time"), zone)
    if day is None:
        return REVIEW
    student = rider.get("student_profile_id")
    if student not in (None, "") and not isinstance(student, str):  # a legacy row is a review, never an error
        return REVIEW
    subjects = {("rider", rider["id"])}
    if student:
        subjects.add(("student", student))
    found = []
    candidates = [(row, False) for row in rows]
    candidates.extend((row, True) for row in named_rows)
    for row, named_row in candidates:
        if row.get("status") is not None and not isinstance(row["status"], str):
            return REVIEW
        if row.get("status") in {"revoked", "declined"}:
            continue
        accepted = _accepted(row)
        if accepted is None:
            return REVIEW
        version = version_at({"versions": accepted}, day.isoformat())
        if version is None or (group and "group_lesson_quarters" not in version):
            continue
        beneficiary = version.get("beneficiary")
        if named_row:
            if not isinstance(beneficiary, dict) or not isinstance(beneficiary.get("rider_ids"), list):
                return REVIEW
            if rider_id not in beneficiary["rider_ids"]:
                continue
            if not await _read(booking_reads, ("named_terms", row.get("id"), version["version"]), lambda:
                    named_terms_current(db, user, row, version, accepted, session)):
                return REVIEW
        else:
            if (not isinstance(beneficiary, dict) or not isinstance(beneficiary.get("kind"), str)
                    or beneficiary["kind"] not in {"rider", "student", "horse"}):  # a legacy row is a review
                return REVIEW
            if beneficiary["kind"] not in COUNTED_KINDS:  # a horse: needs_review's, whatever its id
                continue
            if not isinstance(beneficiary.get("id"), str) or not beneficiary["id"]:
                return REVIEW
            if (beneficiary["kind"], beneficiary["id"]) not in subjects:
                continue
        program = next((p for p in programs if p["id"] == row.get("program_id")), None)
        if not program or program.get("status") != "active" or row.get("trainer_user_id") != trainer:
            return REVIEW
        if not _evidenced(version):
            return REVIEW
        count = _count(version)
        if count is None:
            return REVIEW
        if count == 0 or not in_good_standing(row, version):
            continue
        if not isinstance(row.get("id"), str) or not row["id"]:
            return REVIEW
        found.append((row, version, accepted))
    if not found:
        return NONE
    if len(found) > 1:  # which agreement goes first is not decided yet
        return REVIEW
    row, version, accepted = found[0]
    start, end = period_bounds(version["allowance_period"], day, version)
    counted, count, segment_start, segment_end = period_count(accepted, version, start, end, day)
    if count is None or not _evidenced(counted):  # the count's own version, when an earlier one starts the run
        return REVIEW
    rate = version["group_lesson_quarters"] if group else 4
    if group and (type(rate) is not int or rate not in (1, 2)):
        return REVIEW
    scope = _use_scope(version, rider_id)
    used = await _read(booking_reads, ("used", row["id"], segment_start, segment_end, scope.get("rider_id")), lambda:
        open_uses(db, user, row["id"], segment_start, segment_end, session, **scope))
    if used is None:
        return REVIEW
    return Decision("use" if used + rate <= 4 * count else "none_left", agreement=row, version=version, count_version=counted,
                    start=start, end=end, day=day, segment_start=segment_start, segment_end=segment_end,
                    zone=getattr(zone, "key", str(zone)),
                    count=count, unit_quarters=rate, used_quarters=used)


async def _booked_quarters(db, user, request, decision, reads):
    from core import barn_clock, lesson_coverage_choice, lesson_coverage_safety

    first, last = decision.segment_start, decision.segment_end
    agreement_id = decision.agreement["id"]
    trainer_id = request["trainer_user_id"]
    beneficiary = decision.version["beneficiary"]
    kind, subject_id = beneficiary["kind"], beneficiary.get("id")
    # A changed beneficiary could have bookings outside the current subject in this segment.
    accepted = [v for v in decision.agreement["versions"] if v.get("status") == "accepted"]
    if kind == "named_riders":
        # The producer keeps the roster fixed. Verify the election at the start of the
        # segment and at every later version start within it, including a switch back.
        accepted = [_version_on(accepted, first), *(v for v in accepted
                    if first.isoformat() < v["effective_from"] and (last is None or v["effective_from"] <= last.isoformat()))]
    if any(not v or v.get("beneficiary") != beneficiary for v in accepted):
        return None
    rider_filter = subject_id
    if kind == "named_riders":
        subject_id = (agreement_id, request["rider_id"] if beneficiary["allowance_mode"] == "per_rider" else None)
        rider_filter = request["rider_id"] if subject_id[1] else {"$in": beneficiary["rider_ids"]}
    if kind == "student":
        linked = await _read(reads, ("student_riders", subject_id), lambda: db.riders.find(
            barn_filter(user, {"student_profile_id": subject_id}), {"_id": 0, "id": 1}
        ).limit(501).to_list(501))
        if len(linked) > 500 or any(not isinstance(row.get("id"), str) or not row["id"] for row in linked):
            return None
        ids = [row["id"] for row in linked]
        if request["rider_id"] not in ids:
            return None
        rider_filter = {"$in": ids}
    zone = barn_clock.zone_for(decision.zone)
    bookings = await _read(reads, ("bookings", trainer_id, kind, subject_id), lambda: db.lessons.find(barn_filter(user, {
        "rider_id": rider_filter,
        "$or": [{"trainer_id": trainer_id}, {"trainer_id": {"$in": [None, ""]}, "trainer_user_id": trainer_id}],
        "status": {"$nin": ["cancelled", "completed"]},
        "deleted_at": None,
        "cancelled": {"$ne": True},
        "completed": {"$ne": True},
    }), {"_id": 0}).limit(501).to_list(501))
    if len(bookings) > 500:
        return None
    scope = _use_scope(decision.version, request["rider_id"])
    uses = await _read(reads, ("period_uses", agreement_id, first, last, scope.get("rider_id")), lambda:
        period_uses(db, user, agreement_id, first, last, **scope))
    if uses is None:
        return None
    open_records = [use for use in uses if not use["returned"]]
    if sum(use["quarters"] for use in open_records) != decision.used_quarters:
        return None
    recorded = {use["lesson_id"] for use in open_records}

    booked = 0
    for lesson in bookings:
        if lesson.get("id") in recorded:
            continue
        day = lesson_day(lesson.get("start_time"), zone)
        if day is None:
            return None
        if day < first or (last is not None and day > last):
            continue
        if lesson_coverage_safety.parties_review(lesson):
            return None
        candidate = await decide(db, user, lesson, booking_reads=reads)
        if candidate.state == "review":
            return None
        if lesson.get("coverage_choice_ref"):
            try:
                candidate, purchase = await lesson_coverage_choice.for_completion(db, user, lesson, candidate)
            except lesson_coverage_choice.ChoiceChanged:
                return None
            if purchase is not None:
                continue
        if (candidate.agreement and candidate.agreement["id"] == agreement_id
                and candidate.segment_start == first and candidate.segment_end == last):
            booked += candidate.unit_quarters
    return booked


async def booking_preview(db, user, request: Dict[str, Any], *, reads) -> Optional[Dict[str, Any]]:
    """Estimate a new booking with reads shared only within the current staff list."""
    unavailable = {"status": "unavailable"}
    try:
        decision = await decide(db, user, request, booking_reads=reads)
        if decision.state == "none":
            return None
        if decision.state == "review":
            return unavailable
        first, last = decision.segment_start, decision.segment_end
        key = ("booked", request["trainer_user_id"], request["rider_id"], decision.agreement["id"], first, last)
        booked = await _read(reads, key, lambda: _booked_quarters(db, user, request, decision, reads))
        if booked is None:
            return unavailable
    except PyMongoError:
        return unavailable

    total = decision.count * 4
    remaining = max(0, total - decision.used_quarters - booked)
    return {
        "status": "available" if remaining >= decision.unit_quarters else "exhausted",
        "period_start": first.isoformat(),
        "period_end": last.isoformat() if last is not None else None,
        "timezone": decision.zone,
        "total_quarters": total,
        "used_quarters": decision.used_quarters,
        "booked_quarters": booked,
        "remaining_quarters": remaining,
        "required_quarters": decision.unit_quarters,
    }


async def prepare_collection(db) -> None:
    """Make the collection ahead of a transaction that may write a use, where none exists yet (two first writes in
    transactions can race on making it). Best-effort: it is normally there from startup, and a transaction that finds
    it missing still makes it, so a failed check refuses nothing. Only called with the switch on."""
    from pymongo.errors import CollectionInvalid, PyMongoError
    try:
        await db.create_collection(COLLECTION, check_exists=False)
    except (CollectionInvalid, PyMongoError):
        pass


async def at_startup(db) -> None:
    """core/lifespan's step: with the switch on, the indexes; with it off, nothing, as on main, so an unreachable Mongo
    costs startup no wait for this module. A change to the switch restarts the service, so the start that turns
    counting on makes them."""
    if on():
        await ensure_indexes(db)


async def ensure_indexes(db) -> None:
    """At startup (core/lifespan), never on a request: one use not returned per lesson, a backstop to the trainer's
    coverage fence, and the balance lookup by lesson date. The collection is made here too, and ahead of a transaction
    that may write a use (prepare_collection)."""
    await db[COLLECTION].create_index([("barn_id", 1), ("lesson_id", 1)], unique=True, name="one_open_use_per_lesson",
                                      partialFilterExpression={"state": "used"})
    await db[COLLECTION].create_index([("barn_id", 1), ("agreement_id", 1), ("lesson_date", 1), ("state", 1)],
                                      name="uses_by_lesson_date")


async def allocate(db, user, lesson: Dict[str, Any], decision: Decision, kind: str, *, at: str, session) -> Dict[str, Any]:
    """Write one use in the caller's transaction; returns the lesson fields that name it.

    Its period, segment and count fields are as written: the allowance the lesson fell in when it was used. The balance
    that counts a use is decided by its lesson_date as the agreement reads now (open_uses), so a version accepted later
    can move a use to another allowance. Readers (Finance, round 2) go by lesson_date and state."""
    if decision.state != "use" or kind not in USES or session is None:
        raise RuntimeError("An allowance use is written only for a unit left, by a counted event, in a transaction")
    use_id = "alu_" + uuid.uuid4().hex
    row, version = decision.agreement, decision.version
    use = {"_id": use_id, "id": use_id, "barn_id": resolve_barn_id(user), "agreement_id": row["id"],
           "program_id": row.get("program_id"), "trainer_user_id": row.get("trainer_user_id"),
           "version": version["version"], "count_version": decision.count_version["version"],
           "beneficiary": (dict(version["beneficiary"]) if version["beneficiary"]["kind"] == "named_riders"
                           else {"kind": version["beneficiary"]["kind"], "id": version["beneficiary"]["id"]}),
           "rider_id": lesson.get("rider_id"), "lesson_id": lesson["id"], "lesson_date": decision.day.isoformat(),
           "period": version["allowance_period"], "period_start": decision.start.isoformat(),
           "period_end": decision.end.isoformat() if decision.end else None,
           "segment_start": decision.segment_start.isoformat(),
           "segment_end": decision.segment_end.isoformat() if decision.segment_end else None,
           "zone": decision.zone, "count": decision.count, "unit_quarters": decision.unit_quarters,
           "kind": kind, "state": "used", "used_at": at, "used_by_user_id": user["id"],
           "returned_at": None, "returned_by_user_id": None, "return_reason": None}
    try:
        await db[COLLECTION].insert_one(use, session=session)
    except DuplicateKeyError:  # this lesson already has a use not returned
        raise HTTPException(409, review()) from None
    return {"allowance_use_id": use_id, "allowance_state": "used"}


def outcome(decision: Optional[Decision]) -> Dict[str, Any]:
    """The lesson field for a counted agreement that used nothing (Finance's "beyond the allowance" reads none_left)."""
    if decision is not None and decision.state == "none_left":
        return {"allowance_state": "none_left"}
    return {}


async def return_use(db, user, lesson: Dict[str, Any], *, kind: str, reason: str, at: str, session,
                     request_id: Optional[str] = None, note: Optional[str] = None) -> bool:
    """Mark the lesson's use returned, once. False when no use of that kind, not yet returned, matches."""
    changes = {"state": "returned", "returned_at": at, "returned_by_user_id": user["id"], "return_reason": reason}
    if request_id is not None:
        changes.update(return_request_id=request_id, return_note=note)
    changed = await db[COLLECTION].update_one(barn_filter(user, {
        "id": lesson.get("allowance_use_id"), "lesson_id": lesson["id"], "kind": kind, "state": "used"}),
        {"$set": changes}, session=session)
    return changed.matched_count == 1


def cleared(lesson: Dict[str, Any]) -> Dict[str, None]:
    """The allowance fields a reopen clears; only those the lesson has, so an uncounted lesson gains none."""
    return {field: None for field in LESSON_FIELDS if field in lesson}
