"""A temporary specialty or clinic trainer on a horse (Training plan PR B), behind
``TRAINING_FEATURES=secondary_trainers`` (needs ``programs`` too).

Plan of 8 Nov 2026, "Temporary secondary or specialty trainer, or clinic": a grant on a horse, from its owner side or
from its current lead trainer, to another current trainer here (guest trainers count, through barn_members). It holds a
kind (``specialty`` or ``clinic``), a short label such as "Driving", and a limit: a number of sessions, a date window,
or both, ending at the first reached. Either side may end it early. The owner sees every grant.

* The owner side is Training's: current here and acting as the horse's owner (leasee_grants.acts_as_owner: named, on
  its owner record, or a minor owner's guardian; a known minor's own account never acts, founder C26), as for deciding
  an enrollment or a hand-over (training_programs._owner_agrees).
* The lead trainer is the trainer of an accepted enrollment covering the barn's today, while current here (as
  trainer_authority's G3 reads it: one ended early runs to its end date).
* A grant counts while it is active, its window has not passed, it has sessions left, its trainer is current here and
  its granter still stands: still the owner side, or still a lead trainer of the horse. A grant that can never count
  again (sessions used, window passed) is ended on the row when read.

What it allows (lead ruling L-B1, 10 Nov 2026): it restricts no one. ``POST /training`` stays open to any trainer who
can read the horse (who may log is founder item 19d). A session its trainer logs on a horse they hold a grant for, dated
inside the grant, is marked with ``secondary_grant_id`` and uses one of the grant's sessions in the same transaction
(``mark_session``). Lesson notes (plan item 12c) read that mark. Turnout and care stay with trainer_authority.

A grant may instead repeat (founder 19d, Training plan 19d PR 2): ``recurring: {"sessions": n, "per": "month" |
"quarter" | "year"}`` in place of a number of sessions, as "once every three months" (1 a quarter) or "5 times a year".
Its periods roll from its start date (lead ruling Q6, 11 Nov 2026: 5 a year is 5 in each 12 months from the start), and
each period's allowance is counted on its own, against the session's own day. It never runs out: it ends when either
side ends it, at its end date if it has one, or stops counting when its trainer or granter no longer stands. A session
past its period's allowance is logged unmarked, as one past a one-off grant's last session.
"""
from __future__ import annotations

import calendar
import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import HTTPException

logger = logging.getLogger("equinesync.training_secondary_grants")

GRANTS = "training_secondary_grants"
KINDS = ("specialty", "clinic")
ACTIVE, ENDED = "active", "ended"
AS_OWNER, AS_LEAD = "owner", "lead_trainer"
SESSIONS_USED, WINDOW_PASSED = "sessions_used", "window_passed"
LABEL_LIMIT, SESSION_LIMIT_MAX, REASON_LIMIT = 40, 200, 500
PERIOD_MONTHS = {"month": 1, "quarter": 3, "year": 12}
_PERIOD_KEY = re.compile(r"p[0-9]{8}")   # fullmatch: no trailing newline, no non-ASCII digits

GRANT_REFUSED = "Only the horse's owner or its current lead trainer can give a trainer this permission."
END_REFUSED = "Only the trainer it was given to, whoever gave it, the horse's owner or its lead trainer can end this."
READ_REFUSED = "Only the horse's owner, its trainers or barn management see these."


def enabled() -> bool:
    from core import training_features as tf
    return tf.enabled(tf.PROGRAMS) and tf.enabled(tf.SECONDARY_TRAINERS)


def _tp():
    from core import training_programs
    return training_programs


def _te():
    from core import training_events
    return training_events


async def ensure_indexes(db) -> None:
    # One active grant of a horse to a trainer; a new one replaces it only once it has ended.
    await db[GRANTS].create_index([("barn_id", 1), ("horse_id", 1), ("trainer_user_id", 1), ("state", 1)], unique=True,
                                  name="training_secondary_grants_one_active", partialFilterExpression={"state": ACTIVE})
    await db[GRANTS].create_index([("barn_id", 1), ("create_request_id", 1)], unique=True,
                                  name="training_secondary_grants_create_once")


# ---------------------------------------------------------------- who stands

async def _current_trainer(db, barn_id: str, user_id: Any) -> bool:
    from core.barn_members import members  # call time: harnesses stub core modules
    tp = _tp()
    return isinstance(user_id, str) and bool(user_id) and user_id in await members(db, barn_id, tp.TRAINER_ROLES, only=[user_id])


async def _grantee_here(db, barn_id: str, user_id: Any) -> bool:
    """A current trainer here (guest trainers through their membership). Only a trainer: the session log records a
    trainer's own sessions as theirs, never a manager's, so a manager's grant could mark nothing."""
    from core.barn_members import members  # call time: harnesses stub core modules
    return isinstance(user_id, str) and bool(user_id) and user_id in await members(db, barn_id, ("trainer",), only=[user_id])


async def lead_trainers(db, horse: Dict[str, Any], today: str) -> Set[str]:
    """Trainers of an accepted enrollment of this horse covering ``today``, while current here."""
    tp = _tp()
    rows = await db[tp.ENROLLMENTS].find(
        {"barn_id": horse["barn_id"], "horse_id": horse["id"], "effective_from": {"$lte": today},
         "$and": [{"$or": [{"state": tp.ACCEPTED}, {"state": tp.ENDED, "ended_from_state": tp.ACCEPTED}]},
                  {"$or": [{"effective_to": None}, {"effective_to": {"$gte": today}}]}]},
        {"_id": 0, "trainer_user_id": 1}).to_list(None)
    out: Set[str] = set()
    for trainer_id in sorted({r.get("trainer_user_id") for r in rows if r.get("trainer_user_id")}):
        if await _current_trainer(db, horse["barn_id"], trainer_id):
            out.add(trainer_id)
    return out


async def _owner_side(db, user: Optional[Dict[str, Any]], horse: Dict[str, Any]) -> bool:
    return bool(user) and await _tp()._owner_agrees(db, user, horse)


async def _person(db, user_id: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(user_id, str) or not user_id:
        return None
    return await db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0, "hashed_password": 0})


async def _granter_stands(db, row: Dict[str, Any], horse: Dict[str, Any], today: str) -> bool:
    if row.get("granted_as") == AS_LEAD:
        return row.get("granted_by_user_id") in await lead_trainers(db, horse, today)
    return await _owner_side(db, await _person(db, row.get("granted_by_user_id")), horse)


def _spent(row: Dict[str, Any], today: str) -> Optional[str]:
    """Why this grant can never count again, if it can't."""
    if row.get("session_limit") is not None and (row.get("sessions_used") or 0) >= row["session_limit"]:
        return SESSIONS_USED
    if row.get("date_to") and row["date_to"] < today:
        return WINDOW_PASSED
    return None


async def _retire(db, row: Dict[str, Any], reason: str, guard: Optional[Dict[str, Any]] = None) -> None:
    """Ended on the row (while ``guard`` still holds there) and on the dict passed in. Safe to repeat: only an active row
    changes."""
    te = _te()
    ended = {"state": ENDED, "ended_reason": reason, "ended_at": te._now(), "ended_by_user_id": None}
    done = await db[GRANTS].update_one({"id": row["id"], "state": ACTIVE, **(guard or {})}, {"$set": ended})
    if done.modified_count == 1 or guard is None:
        row.update(ended)
    else:  # ended by someone else meanwhile, or given a session back: the dict takes what the row says now
        row.update(await db[GRANTS].find_one({"id": row["id"]}, {"_id": 0}) or {})


def _still_spent(reason: str, today: str) -> Dict[str, Any]:
    """The reason checked again on the row itself: a session given back meanwhile keeps the grant running."""
    if reason == SESSIONS_USED:
        return {"$expr": {"$gte": ["$sessions_used", "$session_limit"]}, "session_limit": {"$ne": None}}
    return {"date_to": {"$lt": today}}


async def _in_force(db, row: Dict[str, Any], horse: Dict[str, Any], today: str) -> bool:
    if row.get("state") != ACTIVE:
        return False
    spent = _spent(row, today)
    if spent:
        await _retire(db, row, spent, _still_spent(spent, today))
        if row.get("state") != ACTIVE or _spent(row, today):
            return False
    return (await _grantee_here(db, horse["barn_id"], row.get("trainer_user_id"))
            and row.get("trainer_user_id") not in await lead_trainers(db, horse, today)   # now leads it: their own
            and await _granter_stands(db, row, horse, today))


# ---------------------------------------------------------------- reading

async def _may_end(db, user: Dict[str, Any], row: Dict[str, Any], horse: Dict[str, Any], today: str) -> bool:
    uid = user.get("id")
    if not uid or row.get("state") != ACTIVE:
        return False
    if uid in (row.get("trainer_user_id"), row.get("granted_by_user_id")):
        return True
    return await _owner_side(db, user, horse) or uid in await lead_trainers(db, horse, today)


# ---------------------------------------------------------------- repeating grants

def _add_months(start: date, months: int) -> date:
    """``start`` moved on by whole months, kept to the last day of a shorter month (31 Jan + 1 month is 28 or 29 Feb)."""
    years, month0 = divmod(start.month - 1 + months, 12)
    year, month = start.year + years, month0 + 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))


def period_of(row: Dict[str, Any], day: Optional[str]) -> Optional[Tuple[str, str]]:
    """(first day, last day) of a repeating grant's period holding ``day``, or None (not repeating, or before its
    start). Period k starts k steps of months after the grant's start, always counted from the start itself, so a
    start on the 31st keeps falling on each month's last day rather than drifting to the 28th."""
    recurring = row.get("recurring")
    if not isinstance(recurring, dict) or recurring.get("per") not in PERIOD_MONTHS or not day or not row.get("date_from"):
        return None
    try:
        start, target = date.fromisoformat(row["date_from"]), date.fromisoformat(day)
    except (TypeError, ValueError):
        return None
    if target < start:
        return None
    step = PERIOD_MONTHS[recurring["per"]]
    # Whole steps between the start's month and the day's: never too few (period k + 1 starts in a later month than the
    # day), and at most one too many: when the day falls in a period's first month but before that period's first day
    # (the start's day, kept to the month's end). So step back while period k starts after the day.
    k = ((target.year - start.year) * 12 + target.month - start.month) // step
    while k > 0 and _add_months(start, k * step) > target:
        k -= 1
    return _add_months(start, k * step).isoformat(), (_add_months(start, (k + 1) * step) - timedelta(days=1)).isoformat()


def _period_key(first_day: str) -> str:
    return "p" + first_day.replace("-", "")


def _this_period(row: Dict[str, Any], today: Optional[str]) -> Optional[Dict[str, Any]]:
    """For an active repeating grant, its current period: its days (to its end date at most), the allowance and how
    much of it is used. None for a grant that has ended, or hasn't started."""
    if row.get("state") != ACTIVE:
        return None
    period = period_of(row, today)
    if not period:
        return None
    last = min(period[1], row["date_to"]) if row.get("date_to") else period[1]
    used = (row.get("period_used") or {}).get(_period_key(period[0])) or 0
    return {"from": period[0], "to": last, "allowed": row["recurring"].get("sessions"), "used": used}


def _recurring(raw: Any) -> Optional[Dict[str, Any]]:
    if raw is None:
        return None
    te = _te()
    if not isinstance(raw, dict) or set(raw) != {"sessions", "per"}:
        raise te._bad('recurring must be {"sessions": a number, "per": "month", "quarter" or "year"}.')
    sessions, per = raw["sessions"], raw["per"]
    if type(sessions) is not int or not 1 <= sessions <= SESSION_LIMIT_MAX:
        raise te._bad(f"recurring.sessions must be a whole number from 1 to {SESSION_LIMIT_MAX}.")
    if not isinstance(per, str) or per not in PERIOD_MONTHS:
        raise te._bad("recurring.per must be month, quarter or year.")
    return {"sessions": sessions, "per": per}


def _view(row: Dict[str, Any], names: Dict[str, str], today: Optional[str] = None) -> Dict[str, Any]:
    out = {k: row.get(k) for k in ("id", "horse_id", "trainer_user_id", "kind", "label", "session_limit", "sessions_used",
                                   "recurring", "date_from", "date_to", "granted_as", "granted_by_user_id", "granted_at",
                                   "state", "ended_reason", "ended_at", "ended_by_user_id")}
    out["this_period"] = _this_period(row, today)
    out["trainer_name"] = names.get(row.get("trainer_user_id"))
    return out


async def _names(db, rows: List[Dict[str, Any]]) -> Dict[str, str]:
    ids = sorted({r["trainer_user_id"] for r in rows if r.get("trainer_user_id")})
    users = await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "name": 1}).to_list(len(ids) or 1)
    return {u["id"]: u.get("full_name") or u.get("name") for u in users}


async def _reader(db, user: Dict[str, Any], horse: Dict[str, Any], today: str) -> Optional[str]:
    """``all`` for the owner side, barn management and the lead trainer; ``own`` for a trainer here; else refused."""
    from core import barn_scope, leasee_grants
    from core.barn_members import person_is_current  # call time: harnesses stub core modules
    tp = _tp()
    if tp._is_owner(user, horse) or (person_is_current(user) and await leasee_grants.reads_as_owner(db, user, horse)):
        return "all"
    if barn_scope.is_barn_management(user) or user.get("id") in await lead_trainers(db, horse, today):
        return "all"
    if await _current_trainer(db, horse["barn_id"], user.get("id")):
        return "own"
    raise HTTPException(403, READ_REFUSED)


async def list_grants(db, user: Dict[str, Any], horse_id: Any) -> Dict[str, Any]:
    tp = _tp()
    horse = await tp._horse(db, user, horse_id)
    today = await tp._today(db, horse["barn_id"])
    scope = await _reader(db, user, horse, today)
    query: Dict[str, Any] = {"barn_id": horse["barn_id"], "horse_id": horse["id"]}
    if scope == "own":
        query["trainer_user_id"] = user.get("id")
    rows = await db[GRANTS].find(query, {"_id": 0}).sort([("granted_at", -1), ("id", 1)]).to_list(200)
    names = await _names(db, rows)
    items = []
    for row in rows:
        in_force = await _in_force(db, row, horse, today)
        items.append({**_view(row, names, today), "in_force": in_force,
                      "can": {"end": await _may_end(db, user, row, horse, today)}})
    return {"horse_id": horse["id"], "today": today, "can": {"grant": await _grants_as(db, user, horse, today) is not None},
            "items": items}


# ---------------------------------------------------------------- giving and ending

async def _grants_as(db, user: Dict[str, Any], horse: Dict[str, Any], today: str) -> Optional[str]:
    """The owner side is asked first: a lead trainer who also owns the horse gives it as its owner."""
    if await _owner_side(db, user, horse):
        return AS_OWNER
    if user.get("id") and user["id"] in await lead_trainers(db, horse, today):
        return AS_LEAD
    return None


def _limit(body: Dict[str, Any], today: str) -> tuple:
    tp, te = _tp(), _te()
    raw = body.get("session_limit")
    if raw is not None and (type(raw) is not int or not 1 <= raw <= SESSION_LIMIT_MAX):
        raise te._bad(f"session_limit must be a whole number from 1 to {SESSION_LIMIT_MAX}.")
    recurring = _recurring(body.get("recurring"))
    if raw is not None and recurring is not None:
        raise te._bad("Give a number of sessions or a repeating allowance, not both.")
    date_from = tp._date(body.get("date_from"), "date_from") or today
    date_to = tp._date(body.get("date_to"), "date_to")
    if raw is None and recurring is None and not date_to:
        raise te._bad("Give a number of sessions, a repeating allowance or an end date.")
    if date_from < today:
        raise te._bad("A permission can't start before today.")
    if date_to and date_to < date_from:
        raise te._bad("The end date can't be before the start date.")
    return raw, date_from, date_to, recurring


async def grant(db, user: Dict[str, Any], horse_id: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    tp, te = _tp(), _te()
    request_id = te.request_id_of(body.get("request_id"))
    horse = await tp._horse(db, user, horse_id)
    today = await tp._today(db, horse["barn_id"])
    granted_as = await _grants_as(db, user, horse, today)
    if not granted_as:
        raise HTTPException(403, GRANT_REFUSED)
    body_hash = te._digest(["secondary_grant", horse["id"], body])
    prior = await db[GRANTS].find_one({"barn_id": horse["barn_id"], "create_request_id": request_id}, {"_id": 0})
    if prior:  # an exact replay by the same person returns what the first call created
        if prior.get("create_body_hash") != body_hash or prior.get("granted_by_user_id") != user.get("id"):
            raise te._changed("request_id_reused", "This request id was already used for a different permission.")
        return {**await _respond(db, user, horse, prior["id"], today), "replayed": True}
    kind = body.get("kind")
    if kind not in KINDS:
        raise te._bad("kind must be specialty or clinic.")
    label = te._text(body.get("label"), "label", LABEL_LIMIT, required=True)
    session_limit, date_from, date_to, recurring = _limit(body, today)
    trainer_id = te._id(body.get("trainer_user_id"), "trainer_user_id")
    if trainer_id == user.get("id"):
        raise te._bad("Choose another trainer.")
    if not await _grantee_here(db, horse["barn_id"], trainer_id):
        raise te._bad("Choose a current trainer at this barn.")
    if trainer_id in await lead_trainers(db, horse, today):  # their own sessions would be marked as a specialist's
        raise te._bad("This trainer already trains this horse.")
    await ensure_indexes(db)
    live = await db[GRANTS].find_one({"barn_id": horse["barn_id"], "horse_id": horse["id"], "trainer_user_id": trainer_id,
                                      "state": ACTIVE}, {"_id": 0})
    if live:
        if await _in_force(db, live, horse, today):
            raise te._changed("already_granted", "This trainer already has a permission for this horse. End it first.")
        if live.get("state") == ACTIVE:  # one that no longer counts (its granter or trainer no longer stands)
            await _retire(db, live, "replaced")
    row = {"id": te._new("tsg"), "barn_id": horse["barn_id"], "horse_id": horse["id"], "trainer_user_id": trainer_id,
           "kind": kind, "label": label, "session_limit": session_limit, "sessions_used": 0, "recurring": recurring,
           "period_used": {}, "date_from": date_from,
           "date_to": date_to, "granted_as": granted_as, "granted_by_user_id": user.get("id"), "granted_at": te._now(),
           "state": ACTIVE, "ended_reason": None, "ended_at": None, "ended_by_user_id": None,
           "create_request_id": request_id, "create_body_hash": body_hash}
    from pymongo.errors import DuplicateKeyError
    try:
        await db[GRANTS].insert_one(dict(row))
    except DuplicateKeyError:
        again = await db[GRANTS].find_one({"barn_id": horse["barn_id"], "create_request_id": request_id}, {"_id": 0})
        if again and again.get("create_body_hash") == body_hash and again.get("granted_by_user_id") == user.get("id"):
            return {**await _respond(db, user, horse, again["id"], today), "replayed": True}
        if again:
            raise te._changed("request_id_reused", "This request id was already used for a different permission.") from None
        raise te._changed("already_granted", "This trainer already has a permission for this horse. End it first.") from None
    return {**await _respond(db, user, horse, row["id"], today), "replayed": False}


async def _respond(db, user: Dict[str, Any], horse: Dict[str, Any], grant_id: str, today: str) -> Dict[str, Any]:
    row = await db[GRANTS].find_one({"id": grant_id}, {"_id": 0})
    in_force = await _in_force(db, row, horse, today)
    return {**_view(row, await _names(db, [row]), today), "in_force": in_force,
            "can": {"end": await _may_end(db, user, row, horse, today)}}


async def end_grant(db, user: Dict[str, Any], grant_id: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    tp, te = _tp(), _te()
    from core.tenancy import barn_filter
    row = await db[GRANTS].find_one(barn_filter(user, {"id": te._id(grant_id, "grant_id")}), {"_id": 0})
    if not row:
        raise HTTPException(404, "Permission not found")
    horse = await tp._horse(db, user, row["horse_id"])
    today = await tp._today(db, horse["barn_id"])
    reason = te._text(body.get("reason"), "reason", REASON_LIMIT)
    if row.get("state") != ACTIVE:  # answered only to someone who may read it
        if await _reader(db, user, horse, today) == "own" and row.get("trainer_user_id") != user.get("id"):
            raise HTTPException(403, READ_REFUSED)
        return {**await _respond(db, user, horse, row["id"], today), "replayed": True}
    if not await _may_end(db, user, row, horse, today):
        raise HTTPException(403, END_REFUSED)
    done = await db[GRANTS].update_one({"id": row["id"], "state": ACTIVE}, {"$set": {
        "state": ENDED, "ended_reason": "ended_early", "end_note": reason, "ended_at": te._now(),
        "ended_by_user_id": user.get("id")}})
    return {**await _respond(db, user, horse, row["id"], today), "replayed": not done.modified_count}


# ---------------------------------------------------------------- the session log

def _session_day(value: Any, zone) -> Optional[str]:
    """The barn-local day of a session's ``date``: a plain day as given, a time with an offset in the barn's zone."""
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (moment.astimezone(zone) if moment.tzinfo else moment).date().isoformat()
    except (ValueError, OverflowError):  # not a date, or one the barn's zone can't reach: unmarked
        return None


async def session_grant(db, user: Dict[str, Any], doc: Dict[str, Any]) -> Optional[str]:
    """Before the session log's transaction: the grant a session ``user`` logs as its own trainer would use, if any. Read
    here because the standing checks read other collections; ``mark_session`` then uses it atomically. Logging never
    waits on this: anything that can't be read leaves the session unmarked."""
    if not enabled():
        return None
    uid = user.get("id")
    if not uid or doc.get("trainer_id") != uid or not doc.get("barn_id") or not doc.get("horse_id"):
        return None
    try:
        row = await db[GRANTS].find_one({"barn_id": doc["barn_id"], "horse_id": doc["horse_id"], "trainer_user_id": uid,
                                         "state": ACTIVE}, {"_id": 0})
        if not row:
            return None
        horse = await db.horses.find_one({"id": doc["horse_id"], "barn_id": doc["barn_id"]}, {"_id": 0})
        if not horse:
            return None
        from core import barn_clock
        tp = _tp()
        today = await tp._today(db, horse["barn_id"])
        day = _session_day(doc.get("date"), barn_clock.zone_for(((await tp._barn_doc(db, horse["barn_id"])) or {}).get("timezone")))
        if not day or day < row["date_from"] or (row.get("date_to") and day > row["date_to"]):
            return None
        return row["id"] if await _in_force(db, row, horse, today) else None
    except Exception:  # e.g. the barn's date can't be read: logging never waits on this, the session goes in unmarked
        logger.exception("session %s: its specialty or clinic grant couldn't be read; logged unmarked", doc.get("id"))
        return None


async def mark_session(db, doc: Dict[str, Any], grant_id: Optional[str], session) -> None:
    """Inside the session log's transaction: use one of the grant's sessions and mark the session, or leave it unmarked
    when the last one went meanwhile. Clears the mark first, so a retried transaction starts clean.

    A repeating grant counts the session against the period its own day falls in (``secondary_grant_period`` on the
    session, so cancelling it gives that period's session back), and only while that period has some left."""
    doc.pop("secondary_grant_id", None)
    doc.pop("secondary_grant_period", None)
    if not grant_id:
        return
    row = await db[GRANTS].find_one({"id": grant_id}, {"_id": 0, "recurring": 1, "date_from": 1}, session=session)
    if not row:
        return
    if row.get("recurring"):
        period = await _session_period(db, row, doc)
        if not period:
            return
        key = _period_key(period[0])
        done = await db[GRANTS].update_one(
            {"id": grant_id, "state": ACTIVE,
             "$expr": {"$lt": [{"$ifNull": [f"$period_used.{key}", 0]}, "$recurring.sessions"]}},
            {"$inc": {f"period_used.{key}": 1, "sessions_used": 1}}, session=session)
        if done.modified_count == 1:
            doc["secondary_grant_id"], doc["secondary_grant_period"] = grant_id, key
        return
    done = await db[GRANTS].update_one(
        {"id": grant_id, "state": ACTIVE,
         "$or": [{"session_limit": None}, {"$expr": {"$lt": ["$sessions_used", "$session_limit"]}}]},
        {"$inc": {"sessions_used": 1}}, session=session)
    if done.modified_count == 1:
        doc["secondary_grant_id"] = grant_id


async def _session_period(db, row: Dict[str, Any], doc: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """The repeating grant's period holding the session's barn-local day, or None when that can't be read (the session
    then goes in unmarked, as session_grant leaves it)."""
    from core import barn_clock
    try:
        barn = await _tp()._barn_doc(db, doc.get("barn_id")) or {}
        return period_of(row, _session_day(doc.get("date"), barn_clock.zone_for(barn.get("timezone"))))
    except Exception:
        logger.exception("session %s: its repeating grant's period couldn't be read; logged unmarked", doc.get("id"))
        return None


async def release_session(db, existing: Dict[str, Any], session=None) -> None:
    """A marked session was cancelled, or substituted to another trainer or horse: it no longer took place under the
    grant, so its mark goes and the grant gets the session back, together and once (the mark goes only once). Inside the
    caller's transaction when given one (substitution); otherwise in its own, so a stop gives back all or nothing.

    A grant that had ended only because its sessions were used runs again, unless its window has passed or a newer
    grant to the same trainer on the horse exists, whatever that one's state: an owner's later grant, or their ending
    it early, is never undone."""
    grant_id = existing.get("secondary_grant_id")
    if not grant_id:
        return
    if session is not None:  # a substitution, which this mustn't refuse: unread, the barn's date revives nothing
        try:
            today = await _tp()._today(db, existing.get("barn_id"))
        except HTTPException:
            today = None
        await _release(db, grant_id, existing["id"], existing.get("horse_id"), today, session,
                       existing.get("secondary_grant_period"))
        return
    # A cancel: an unread barn date answers 503 before anything is given back, so cancelling again finishes it.
    today = await _tp()._today(db, existing.get("barn_id"))
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern

    async def apply(own):
        await _release(db, grant_id, existing["id"], existing.get("horse_id"), today, own,
                       existing.get("secondary_grant_period"))
    async with await db.client.start_session() as own_session:
        await own_session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                           write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


async def _release(db, grant_id: str, session_id: str, horse_id: Optional[str], today: Optional[str], session,
                   period: Optional[str] = None) -> None:
    unmarked = await db.training.update_one({"id": session_id, "secondary_grant_id": grant_id},
                                            {"$unset": {"secondary_grant_id": "", "secondary_grant_period": ""}},
                                            session=session)
    if unmarked.modified_count != 1:
        return
    await db[GRANTS].update_one({"id": grant_id, "sessions_used": {"$gt": 0}}, {"$inc": {"sessions_used": -1}},
                                session=session)
    if isinstance(period, str) and _PERIOD_KEY.fullmatch(period):  # a repeating grant: that period gets its session back
        await db[GRANTS].update_one({"id": grant_id, f"period_used.{period}": {"$gt": 0}},
                                    {"$inc": {f"period_used.{period}": -1}}, session=session)
    row = await db[GRANTS].find_one({"id": grant_id, "state": ENDED, "ended_reason": SESSIONS_USED}, {"_id": 0},
                                    session=session)
    if not row or today is None or (row.get("date_to") and row["date_to"] < today):
        return
    if row["horse_id"] != horse_id:  # the session moved off the grant's horse (a duplicate merge): nothing comes back there
        return
    newer = await db[GRANTS].find_one(
        {"barn_id": row["barn_id"], "horse_id": row["horse_id"], "trainer_user_id": row["trainer_user_id"],
         "id": {"$ne": row["id"]}, "$or": [{"state": ACTIVE}, {"granted_at": {"$gt": row["granted_at"]}}]},
        {"_id": 0, "id": 1}, session=session)
    if newer:
        return
    await db[GRANTS].update_one(
        {"id": grant_id, "state": ENDED, "ended_reason": SESSIONS_USED},
        {"$set": {"state": ACTIVE, "ended_reason": None, "ended_at": None, "ended_by_user_id": None}}, session=session)


def still_under_grant(existing: Dict[str, Any], updates: Dict[str, Any]) -> bool:
    """After a substitution, the session is still the grant's: the same trainer on the same horse."""
    trainer = updates.get("substitute_trainer_id") or existing.get("trainer_id")
    horse = updates.get("substitute_horse_id") or existing.get("horse_id")
    return trainer == existing.get("trainer_id") and horse == existing.get("horse_id")
