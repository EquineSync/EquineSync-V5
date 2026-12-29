"""Dated program work, actual work, completion, exceptions and corrections (FF-13-R003/R004/R005/R008/R010).

Behind ``TRAINING_FEATURES=programs``. Built on accepted enrollments (core/training_programs.py).

* **Work queue (R003).** Staff plan dated work for an accepted enrollment.
  A work item stays open until someone records an outcome: today's queue
  also shows every earlier unresolved item with its original date. Passing a
  clock hour or a day never marks work missed.
* **Actual work (R004).** Completing records who actually did the work (any
  current staff member, who may differ from the person recording), and the
  segments done: ride, lunge, groundwork, hand walk or other, each with
  minutes only when they were measured. Planned work is kept beside it, so
  planned and actual never blur.
* **Notes pending (R005).** A completion may be saved with notes pending.
  Later notes attach to the same completion; there is never a second one.
  A brief update is suggested from the recorded facts (no AI), and the
  trainer accepts or declines it. Publishing it to owners is FF-13-R006.
* **Exceptions (R008).** An exception records its reason and kind, any work
  actually done, and the accepted program's policy version and text at that
  moment. It never changes a fee, a carryover or the weekly commitment.
* **Corrections (R010).** A correction keeps the old value, the new value,
  who, when and why. Nothing is erased; history stays attributed after a
  horse or program relationship ends.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

WORK = "training_program_work"
PLAN_REQUESTS = "training_program_work_requests"  # one record per planning request, created or not
OPEN, COMPLETED, EXCEPTION = "open", "completed", "exception"
CATEGORIES = ("ride", "lunge", "groundwork", "hand_walk", "other")
EXCEPTION_KINDS = ("cancelled_by_trainer", "cancelled_by_owner", "horse_unavailable", "weather", "other")
MAKEUP = ("none", "offered", "per_policy")
CORRECTABLE = ("performer_user_id", "segments", "notes")
CORRECTABLE_EXCEPTION = ("kind", "reason", "makeup", "actual_segments")
SLOTS = (1, 2, 3)  # a day may hold more than one session (twice-daily programs, makeups)
QUEUE_LIMIT = 1000
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _tp():
    from core import training_programs as tp
    return tp


def _te():
    from core import training_events as te
    return te


def _day(value: Any, field: str) -> str:
    try:
        if not isinstance(value, str):
            raise ValueError(value)
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise HTTPException(422, f"{field} must be a date (YYYY-MM-DD).") from None


def clean_segments(value: Any, required: bool) -> List[Dict[str, Any]]:
    if value in (None, []) and not required:
        return []
    if not isinstance(value, list) or not value or len(value) > 12:
        raise HTTPException(422, "segments must list the work done (1 to 12 segments).")
    out = []
    for seg in value:
        if not isinstance(seg, dict) or seg.get("category") not in CATEGORIES:
            raise HTTPException(422, "Each segment's category must be ride, lunge, groundwork, hand_walk or other.")
        minutes = seg.get("measured_minutes")
        if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 480):
            raise HTTPException(422, "measured_minutes, when given, must be a whole number from 1 to 480.")
        out.append({"category": seg["category"], "measured_minutes": minutes})
    return out


async def _performer_members(db, user, only=None):
    from core.barn_members import members
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES
    from core.tenancy import resolve_barn_id
    return await members(db, resolve_barn_id(user), STAFF_ASSIGNMENT_TARGET_ROLES, only=only)


async def _performer(db, user, value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise HTTPException(422, "Name who actually did the work.")
    if value not in await _performer_members(db, user, only=[value]):
        raise HTTPException(422, "The performer must be a current staff member of this barn.")
    return value


async def _barn_today(db, barn_id: str) -> str:
    from datetime import datetime, timezone
    from core import barn_clock
    return datetime.now(timezone.utc).astimezone(await barn_clock.barn_zone(db, barn_id)).date().isoformat()


def _in_period(enrollment, day: str) -> bool:
    return enrollment["effective_from"] <= day and (not enrollment.get("effective_to") or day <= enrollment["effective_to"])


def suggested_update(row: Dict[str, Any]) -> str:
    """A plain summary from the recorded facts only: what was done, by category, on which day."""
    parts = []
    for seg in (row.get("completion") or {}).get("segments") or []:
        label = seg["category"].replace("_", " ")
        parts.append(f"{label} {seg['measured_minutes']} min" if seg.get("measured_minutes") else label)
    return f"{row['date']}: " + (", ".join(parts) if parts else "work completed") + "."


def work_view(row: Dict[str, Any]) -> Dict[str, Any]:
    keys = ("id", "version", "enrollment_id", "program_id", "horse_id", "trainer_user_id", "date", "slot", "planned_category",
            "state", "completion", "exception", "corrections", "goal_links", "goal_link_history", "created_at", "created_by_user_id")
    view = {k: row.get(k) for k in keys}
    if row.get("state") == COMPLETED:
        view["suggested_update"] = suggested_update(row)
    from core.training_program_updates import practice_links_view  # FF-13-R009: shown only while practice lists are on
    view.update(practice_links_view(row))
    return view


async def _settled_work_views(db, user, rows):
    """Resolve display names only for staff IDs already recorded on this authorized dated read."""
    from core.barn_members import member_rows
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES
    from core.tenancy import resolve_barn_id

    views = [work_view(row) for row in rows]
    completed = [view for view in views if view["state"] == COMPLETED and isinstance(view["completion"], dict)]
    fields = {"performer_name": "performer_user_id", "recorder_name": "recorded_by_user_id"}
    actor_ids = {
        actor_id for view in completed for field in fields.values()
        if isinstance(actor_id := view["completion"].get(field), str) and actor_id
    }
    names = {}
    if actor_ids:
        people = await member_rows(db, resolve_barn_id(user), STAFF_ASSIGNMENT_TARGET_ROLES, actor_ids,
                                   {"_id": 0, "id": 1, "full_name": 1})
        names = {person["id"]: name.strip() for person in people
                 if isinstance(name := person.get("full_name"), str) and name.strip()}
    for view in completed:
        view["staff_attribution"] = {
            label: names.get(actor_id) if isinstance(actor_id := view["completion"].get(field), str) else None
            for label, field in fields.items()
        }
    return views


async def _work(db, user, work_id: str, *, scope=None) -> Dict[str, Any]:
    from core.tenancy import barn_filter
    query = barn_filter(user, {**(scope or {}), "id": _te()._id(work_id, "work_id")})
    row = await db[WORK].find_one(query, {"_id": 0})
    if not row:
        raise HTTPException(404, "Work not found")
    return row


async def _accepted_enrollment(db, user, enrollment_id: str) -> Dict[str, Any]:
    tp = _tp()
    enrollment = await tp._enrollment(db, user, enrollment_id)
    tp._require_program_actor(user, {"trainer_user_id": enrollment["trainer_user_id"]})
    if enrollment["state"] not in (tp.ACCEPTED, tp.ENDED) or (enrollment["state"] == tp.ENDED and enrollment.get("ended_from_state") != tp.ACCEPTED):
        raise _te()._changed("not_accepted", "Work is planned only for an enrollment the owner accepted.")
    return enrollment


def _option_page(rows, limit):
    return {"items": rows[:limit], "next_cursor": rows[limit - 1]["id"] if len(rows) > limit else None}


async def planning_options(db, user, cursor: str, limit: int) -> Dict[str, Any]:
    """Enrollment periods the caller can plan, on horses available through the ordinary picker."""
    from core.horse_scope import NOT_MERGED, account_horse_read_filter
    from core.tenancy import barn_filter
    tp = _tp()
    tp._require_program_actor(user)
    scope = {} if tp._manages(user) else {"trainer_user_id": user["id"]}
    query = barn_filter(user, {**scope, "id": {"$gt": cursor}, "$or": [
        {"state": tp.ACCEPTED}, {"state": tp.ENDED, "ended_from_state": tp.ACCEPTED},
    ]})
    horses = await account_horse_read_filter(db, user, extra=NOT_MERGED)
    rows = await db[tp.ENROLLMENTS].aggregate([
        {"$match": query}, {"$sort": {"id": 1}},
        {"$lookup": {"from": "horses", "localField": "horse_id", "foreignField": "id", "as": "horse",
                     "pipeline": [{"$match": horses}, {"$project": {"_id": 0, "name": 1}}]}},
        {"$unwind": "$horse"}, {"$limit": limit + 1},
        {"$project": {"_id": 0, "id": 1, "horse_id": 1, "horse_name": {"$ifNull": ["$horse.name", "$horse_id"]},
                      "label": "$terms.name", "effective_from": 1, "effective_to": {"$ifNull": ["$effective_to", None]}}},
    ]).to_list(limit + 1)
    return _option_page(rows, limit)


async def plan_work(db, user, enrollment_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Plan one dated item, or (with ``week_of``) one item for each committed day of that week."""
    from pymongo.errors import DuplicateKeyError
    te = _te()
    request_id = te.request_id_of(body.get("request_id"))
    enrollment = await _accepted_enrollment(db, user, enrollment_id)
    category = body.get("planned_category", "other")
    if category not in CATEGORIES:
        raise HTTPException(422, "planned_category must be ride, lunge, groundwork, hand_walk or other.")
    slot = body.get("slot", 1)
    if type(slot) is not int or slot not in SLOTS:
        raise HTTPException(422, "slot must be 1, 2 or 3.")
    if ("week_of" in body) == ("date" in body):
        raise HTTPException(422, "Give either date or week_of.")
    if "week_of" in body:
        monday = date.fromisoformat(_day(body["week_of"], "week_of"))
        if monday.weekday() != 0:
            raise HTTPException(422, "week_of must be a Monday.")
        days = enrollment["terms"]["commitment"].get("days") or []
        if not days:
            raise HTTPException(422, "This program's commitment names no days; plan each date instead.")
        dates = [(monday + timedelta(days=DAYS.index(d))).isoformat() for d in days]
    else:
        dates = [_day(body.get("date"), "date")]
    dates = [d for d in dates if _in_period(enrollment, d)]
    if not dates:
        raise te._changed("outside_enrollment", "Those dates are outside the accepted enrollment's period.")
    body_hash = te._digest(["plan", enrollment["id"], body])
    await db[PLAN_REQUESTS].create_index([("barn_id", 1), ("request_id", 1)], unique=True, name="training_program_work_requests_once")
    await db[WORK].create_index([("barn_id", 1), ("enrollment_id", 1), ("date", 1), ("slot", 1)], unique=True,
                                name="training_program_work_one_per_slot")
    await db[WORK].create_index([("barn_id", 1), ("state", 1), ("date", 1), ("trainer_user_id", 1)], name="training_program_work_queue")
    prior = await db[PLAN_REQUESTS].find_one({"barn_id": enrollment["barn_id"], "request_id": request_id}, {"_id": 0})
    if prior and prior["body_hash"] != body_hash:
        raise te._changed("request_id_reused", "This request id was already used to plan different work.")
    created, kept = [], []
    if not prior:
        # Check every day first, so a conflict refuses the whole request and writes nothing.
        existing = {r["date"]: r for r in await db[WORK].find({"barn_id": enrollment["barn_id"], "enrollment_id": enrollment["id"],
                                                                "date": {"$in": dates}, "slot": slot}, {"_id": 0}).to_list(len(dates))}
        clash = next((r for r in existing.values() if r.get("planned_category") != category), None)
        if clash:
            raise te._changed("already_planned", f"{clash['date']} slot {slot} is already planned as {clash['planned_category']}.",
                              work_view(clash))
        now = te._now()
        for day in dates:
            if day in existing:
                kept.append(day)
                continue
            row = {"id": te._new("tpw"), "barn_id": enrollment["barn_id"], "version": 1, "enrollment_id": enrollment["id"],
                   "program_id": enrollment["program_id"], "horse_id": enrollment["horse_id"], "trainer_user_id": enrollment["trainer_user_id"],
                   "terms_version": enrollment["terms_version"], "date": day, "slot": slot, "planned_category": category, "state": OPEN,
                   "completion": None, "exception": None, "corrections": [], "created_at": now, "created_by_user_id": user.get("id"),
                   "create_request_id": request_id, "request_log": []}
            try:
                await db[WORK].insert_one(dict(row))
                created.append(day)
            except DuplicateKeyError:  # a concurrent plan took that day meanwhile
                kept.append(day)
        try:
            await db[PLAN_REQUESTS].insert_one({"barn_id": enrollment["barn_id"], "request_id": request_id, "body_hash": body_hash,
                                                "enrollment_id": enrollment["id"], "created_dates": created, "at": now,
                                                "by_user_id": user.get("id")})
        except DuplicateKeyError:
            raced = await db[PLAN_REQUESTS].find_one({"barn_id": enrollment["barn_id"], "request_id": request_id}, {"_id": 0})
            if raced and raced["body_hash"] != body_hash:
                raise te._changed("request_id_reused", "This request id was already used to plan different work.") from None
    rows = await db[WORK].find({"barn_id": enrollment["barn_id"], "enrollment_id": enrollment["id"], "slot": slot,
                                "date": {"$in": dates}}, {"_id": 0}).sort("date", 1).to_list(len(dates))
    return {"items": [work_view(r) for r in rows], "created_dates": created}  # a replay reports nothing created


async def queue(db, user, day: str) -> Dict[str, Any]:
    """Open work dated on or before ``day``, oldest first, each with its own date; and what is settled for that day."""
    from core.tenancy import barn_filter
    tp = _tp()
    tp._require_program_actor(user)
    day = _day(day, "date")
    scope = {} if tp._manages(user) else {"trainer_user_id": user.get("id")}
    open_rows = await db[WORK].find(barn_filter(user, {**scope, "state": OPEN, "date": {"$lte": day}}), {"_id": 0}
                                    ).sort([("date", 1), ("slot", 1), ("id", 1)]).to_list(QUEUE_LIMIT + 1)
    truncated = len(open_rows) > QUEUE_LIMIT
    open_rows = open_rows[:QUEUE_LIMIT]
    enrollment_ids = sorted({r["enrollment_id"] for r in open_rows})
    enrollments = {e["id"]: e for e in await db[tp.ENROLLMENTS].find(barn_filter(user, {"id": {"$in": enrollment_ids}}), {"_id": 0}
                                                                      ).to_list(len(enrollment_ids) or 1)}
    current, lapsed = [], []
    for r in open_rows:
        e = enrollments.get(r["enrollment_id"])
        (current if e and _in_period(e, r["date"]) else lapsed).append(r)
    settled = await db[WORK].find(barn_filter(user, {**scope, "state": {"$in": [COMPLETED, EXCEPTION]}, "date": day}), {"_id": 0}
                                  ).sort([("slot", 1), ("id", 1)]).to_list(QUEUE_LIMIT + 1)
    truncated = truncated or len(settled) > QUEUE_LIMIT
    settled = settled[:QUEUE_LIMIT]
    return {"date": day,
            "open": [{**work_view(r), "carried_from_earlier_day": r["date"] < day} for r in current],
            # Planned before the enrollment ended: record an exception for each; it is never marked missed.
            "outside_enrollment": [work_view(r) for r in lapsed],
            "settled_for_this_day": await _settled_work_views(db, user, settled),
            "truncated": truncated,
            "note": "Work stays open until someone records an outcome; time passing never marks it missed."}


async def _step(db, user, work_id: str, body: Dict[str, Any], op: str, change) -> Dict[str, Any]:
    te, tp = _te(), _tp()
    row = await _work(db, user, work_id)
    tp._require_program_actor(user, {"trainer_user_id": row["trainer_user_id"]})
    request_id = te.request_id_of(body.get("request_id"))
    version = te._version(body)
    body_hash = te._digest([op, body])
    if te._logged(row, request_id, body_hash):
        return work_view(row)
    if version != row["version"]:
        raise te._changed("work_changed", "This work changed. Review it again.", work_view(row))
    update = await change(row)
    update.setdefault("$set", {}).update({"updated_at": te._now(), "updated_by_user_id": user.get("id")})
    update["$inc"] = {"version": 1}
    update["$push"] = {**update.get("$push", {}), **te._push_log(te._log_entry(request_id, op, user, body_hash))}
    result = await db[WORK].update_one({"id": row["id"], "barn_id": row["barn_id"], "version": row["version"]}, update)
    if result.modified_count != 1:
        raise te._changed("work_changed", "This work changed. Review it again.")
    return work_view(await _work(db, user, work_id))


async def _require_completable(db, user, row):
    te = _te()
    if row["state"] != OPEN:
        raise te._changed("not_open", "This work already has an outcome.")
    enrollment = await _tp()._enrollment(db, user, row["enrollment_id"])
    if not _in_period(enrollment, row["date"]):
        raise te._changed("outside_enrollment", "The enrollment ended before this date; record an exception instead.")
    if row["date"] > await _barn_today(db, row["barn_id"]):
        raise te._changed("not_yet", "This work's date has not come yet, so there is no actual work to record.")


async def _performer_candidates(db, barn_id: str, after: str, size: int) -> List[str]:
    """Next ordered IDs to check for this barn. A candidate membership does not establish its role."""
    from core.account_memberships import MEMBERSHIP_STATUS_ACTIVE, SOURCE_USERS_MIRROR
    from core.barn_members import MEMBERSHIPS, _home_query, placed_at
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES

    roles = {"$in": sorted(STAFF_ASSIGNMENT_TARGET_ROLES)}
    guests = await db[MEMBERSHIPS].find({
        **placed_at(barn_id), "account_type": "facility", "membership_status": MEMBERSHIP_STATUS_ACTIVE,
        "source": {"$ne": SOURCE_USERS_MIRROR}, "role": roles, "user_id": {"$gt": after},
    }, {"_id": 0, "user_id": 1}).sort("user_id", 1).limit(size).to_list(size)

    # More guest IDs may follow the last one seen. Even when duplicates fill this
    # batch, neither the home scan nor the continuation may jump over those IDs.
    home_ids = {"$gt": after}
    if len(guests) == size:
        home_ids["$lte"] = guests[-1]["user_id"]
    home = await db.users.find({**_home_query(barn_id), "role": roles, "id": home_ids},
                               {"_id": 0, "id": 1}).sort("id", 1).limit(size).to_list(size)
    return sorted({r["id"] for r in home} | {r["user_id"] for r in guests})[:size]


async def performer_options(db, user, work_id: str, cursor: str, limit: int) -> Dict[str, Any]:
    from core.barn_members import member_rows
    from core.permissions import STAFF_ASSIGNMENT_TARGET_ROLES
    from core.tenancy import resolve_barn_id

    tp = _tp()
    tp._require_program_actor(user)
    scope = {} if tp._manages(user) else {"trainer_user_id": user["id"]}
    row = await _work(db, user, work_id, scope=scope)
    await _require_completable(db, user, row)
    barn_id = resolve_barn_id(user)
    size = max(32, limit + 1)
    rows = []
    while len(rows) <= limit:
        ids = await _performer_candidates(db, barn_id, cursor, size)
        if not ids:
            break
        current = await member_rows(db, barn_id, STAFF_ASSIGNMENT_TARGET_ROLES, ids, {"_id": 0, "id": 1, "full_name": 1})
        rows.extend(sorted(current, key=lambda person: person["id"]))
        cursor = ids[-1]
    return _option_page([{"id": r["id"], "full_name": r.get("full_name") or r["id"]} for r in rows], limit)


async def complete(db, user, work_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    segments = clean_segments(body.get("segments"), required=True)
    notes = te._text(body.get("notes"), "notes", 4000)

    async def change(row):
        await _require_completable(db, user, row)
        performer = await _performer(db, user, body.get("performer_user_id"))
        return {"$set": {"state": COMPLETED, "completion": {
            "performer_user_id": performer, "segments": segments, "notes": notes, "notes_pending": notes is None,
            "recorded_by_user_id": user.get("id"), "recorded_at": te._now(), "brief_update": None}}}
    return await _step(db, user, work_id, body, "complete", change)


async def add_notes(db, user, work_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te = _te()
    notes = te._text(body.get("notes"), "notes", 4000, required=True)

    async def change(row):
        completion = row.get("completion") or {}
        if row["state"] != COMPLETED:
            raise te._changed("not_completed", "Notes attach to a completed session.")
        if not completion.get("notes_pending"):
            raise te._changed("notes_recorded", "Notes are already recorded; correct them instead.")
        return {"$set": {"completion.notes": notes, "completion.notes_pending": False, "completion.notes_added_at": te._now(),
                         "completion.notes_added_by_user_id": user.get("id")}}
    return await _step(db, user, work_id, body, "notes", change)


async def brief_update(db, user, work_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The trainer accepts (as suggested, or edited) or declines the brief completion update."""
    te = _te()
    decision = body.get("decision")
    if decision not in ("accept", "decline"):
        raise HTTPException(422, "decision must be accept or decline.")
    text = te._text(body.get("text"), "text", 1000)
    if decision == "decline" and text is not None:
        raise HTTPException(422, "A declined update has no text.")

    async def change(row):
        if row["state"] != COMPLETED:
            raise te._changed("not_completed", "A brief update follows a completed session.")
        prior = (row.get("completion") or {}).get("brief_update")
        if prior and not prior.get("stale"):  # a stale one (the work was corrected) is decided again
            raise te._changed("already_decided", "The brief update was already accepted or declined.")
        chosen = (text or suggested_update(row)) if decision == "accept" else None
        return {"$set": {"completion.brief_update": {"state": "accepted" if decision == "accept" else "declined", "text": chosen,
                                                     "decided_by_user_id": user.get("id"), "decided_at": te._now(),
                                                     "published": False, "stale": False}}}
    return await _step(db, user, work_id, body, "brief_update", change)


async def record_exception(db, user, work_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    te, tp = _te(), _tp()
    kind = body.get("kind")
    if kind not in EXCEPTION_KINDS:
        raise HTTPException(422, "kind must be cancelled_by_trainer, cancelled_by_owner, horse_unavailable, weather or other.")
    reason = te._text(body.get("reason"), "reason", 1000, required=True)
    makeup = body.get("makeup", "per_policy")
    if makeup not in MAKEUP:
        raise HTTPException(422, "makeup must be none, offered or per_policy.")
    segments = clean_segments(body.get("actual_segments"), required=False)

    async def change(row):
        if row["state"] != OPEN:
            raise te._changed("not_open", "This work already has an outcome.")
        enrollment = await tp._enrollment(db, user, row["enrollment_id"])
        return {"$set": {"state": EXCEPTION, "exception": {
            "kind": kind, "reason": reason, "makeup": makeup, "actual_segments": segments,
            "policy": {"terms_version": enrollment["terms_version"], "text": enrollment["terms"]["exception_policy"]},
            "fees_changed": False, "commitment_changed": False,
            "recorded_by_user_id": user.get("id"), "recorded_at": te._now()}}}
    return await _step(db, user, work_id, body, "exception", change)


async def correct(db, user, work_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """Correct a completed session or a recorded exception; the old value, who, when and why are kept."""
    te = _te()
    field = body.get("field")
    reason = te._text(body.get("reason"), "reason", 1000, required=True)

    async def change(row):
        if row["state"] == COMPLETED:
            if field not in CORRECTABLE:
                raise HTTPException(422, "field must be performer_user_id, segments or notes.")
            record, prefix = row["completion"], "completion"
            if field == "notes" and record.get("notes_pending"):
                raise te._changed("notes_pending", "Notes are still pending; add them instead of correcting.")
            if field == "performer_user_id":
                new = await _performer(db, user, body.get("value"))
            elif field == "segments":
                new = clean_segments(body.get("value"), required=True)
            else:
                new = te._text(body.get("value"), "value", 4000, required=True)
        elif row["state"] == EXCEPTION:
            if field not in CORRECTABLE_EXCEPTION:
                raise HTTPException(422, "field must be kind, reason, makeup or actual_segments.")
            record, prefix = row["exception"], "exception"
            value = body.get("value")
            if field == "kind" and value not in EXCEPTION_KINDS:
                raise HTTPException(422, "kind is not a recognised exception kind.")
            if field == "makeup" and value not in MAKEUP:
                raise HTTPException(422, "makeup must be none, offered or per_policy.")
            new = (clean_segments(value, required=False) if field == "actual_segments"
                   else te._text(value, "value", 1000, required=True) if field == "reason" else value)
        else:
            raise te._changed("not_settled", "Only a completed session or a recorded exception is corrected.")
        old = record.get(field)
        if new == old:
            raise te._changed("no_change", "That is already the recorded value.")
        entry = {"record": prefix, "field": field, "old": old, "new": new, "reason": reason, "by_user_id": user.get("id"), "at": te._now()}
        sets = {f"{prefix}.{field}": new}
        brief = (row.get("completion") or {}).get("brief_update") or {}
        if prefix == "completion" and brief.get("state") == "accepted":
            sets["completion.brief_update.stale"] = True  # its text no longer matches the record; confirm again before sharing
        return {"$set": sets, "$push": {"corrections": entry}}
    return await _step(db, user, work_id, body, "correct", change)
