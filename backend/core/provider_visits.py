"""Planned provider visits: timing, rescheduling, and per-horse results
(FF-26-R002 flexible visit timing, FF-26-R005 per-horse results and
follow-ups). Behind ``PROVIDER_FEATURES=provider_visits``.

**Timing** is one of three modes, kept as given:

* ``exact``: a time (``at``);
* ``window``: an arrival window (``window_start`` to ``window_end``);
* ``day``: a calendar day only (``day``), in the barn's time zone
  (``barn_clock.barn_zone``).

A planned visit with no recorded result reads ``missed`` only once its own
timing has passed: after ``at``, after ``window_end``, or after the end of
that day in the barn. A day-only visit is never missed at an invented hour.
Rescheduling keeps the mode unless a new one is given, and the earlier timing
stays in ``timing_history``. A visit with recorded results cannot be
rescheduled.

**Results** are per horse, with the actual service, date, notes, remaining
work and follow-up date, and one of ``completed``, ``partial``, ``deferred``
or ``not_seen``. A correction is a new version that names the version it
corrects; earlier versions are kept. A visit summarises completed and
unresolved horses separately, and it reads ``completed`` only when every
horse's latest result is ``completed``.

**Who.** A provider plans, reschedules, cancels and records results only for
horses they currently hold a grant for, and only on their own visits; the
Premium capability is the same one visit notes use (``client_notes``). The
horse's owner and the barn's staff with ``health:read`` read the visits on
that horse (``/horses/{id}/provider-visits``), including unresolved work,
whether or not the provider still holds a grant: a provider leaving does not
hide what remains to be done: the outcome and the follow-up date. Barn staff
do not see what the provider typed (notes, service performed, remaining work).

A client ``operation_id`` makes a create or a result write safe to retry: the
same id returns the record already written. With CARE_ORDER_OPERATIONS_ENABLED
on, a create under an id the server plans under is refused instead (below).

**FF-10-R010 PR 2** (``CARE_ORDER_OPERATIONS_ENABLED``, the switch of core/medication_orders): a replayed operation
returns what it wrote only after the provider's grant for its horses is decided again, as a new write decides it. Each
change keeps, on the visit, which fields it changed (``change_log``, read by no reader), so a change sent with a stale
``expected_revision`` is refused naming the fields changed since (code ``provider_visit_changed``). A visit planned
directly can't take an operation id the server plans under (``visit-request-`` and ``booking-``): 422. Off, all three
are as before.
"""
from __future__ import annotations

import logging
import os
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import provider_features
from core.barn_clock import barn_zone
from core.provider_access import require_provider_horse_access

FEATURE = "provider_visits"
COLLECTION = "provider_visits"
CAPABILITY = "client_notes"
# What the provider types on a result: the owner side reads it, barn management does not (for_horse).
PROVIDER_WORDS = ("notes", "service_performed", "remaining_work")
MODES = ("exact", "window", "day")
OUTCOMES = ("completed", "partial", "deferred", "not_seen")
UNRESOLVED = ("partial", "deferred", "not_seen")
CATEGORIES = ("vet", "farrier", "body_worker", "rehab", "other")
MAX_HORSES = 30
# A visit planned by accepting a visit request carries the operation id ``visit-request-<request id>``
# (core/provider_visit_requests._operation); its request lives in this collection.
REQUEST_OPERATION_PREFIX, REQUESTS = "visit-request-", "provider_visit_requests"
# The operation ids the server plans visits under: a visit request's accept (above) and a booking request's plan
# (``booking-<request id>``, core/provider_booking_requests._plan). With CARE_ORDER_OPERATIONS_ENABLED on, a visit
# planned directly can't take one (the lead on #2073); both server paths still plan under them, through ``plan``.
SERVER_OPERATION_PREFIXES = (REQUEST_OPERATION_PREFIX, "booking-")
SERVER_OPERATION_REFUSED = "Choose another operation id."
# Timing outside these years is refused: far-future values cannot be compared.
EARLIEST, LATEST = datetime(2000, 1, 1, tzinfo=timezone.utc), datetime(2100, 1, 1, tzinfo=timezone.utc)
_OPERATION = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
# FF-10-R010 (plan #1700): one switch for order and visit retries and stale changes (core/medication_orders).
OPERATIONS_ENV = "CARE_ORDER_OPERATIONS_ENABLED"
STALE = "This visit changed since you loaded it. Reload and try again."
CHANGED_CODE = "provider_visit_changed"
# What a stale change is told, in this order; the fields are the visit's own.
CHANGE_WORDS = (("timing", "its time changed"), ("status", "it was cancelled"), ("results", "a result was recorded"))


def operations_enabled() -> bool:
    return str(os.environ.get(OPERATIONS_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def refuse_server_operation(operation_id: Optional[str]) -> None:
    """For a visit planned directly (POST /service-provider/visits): with the switch on, an id the server plans under is
    refused. Off, as before."""
    if operations_enabled() and isinstance(operation_id, str) and operation_id.startswith(SERVER_OPERATION_PREFIXES):
        raise HTTPException(422, SERVER_OPERATION_REFUSED)


# Founder 14a (9 Nov 2026): every visit row an authorized reader sees names the provider and their practice, as they
# were when the visit was made. Written always (as core/authorship); shown only with this switch on.
ATTRIBUTION_FEATURE = "visit_attribution"
log = logging.getLogger(__name__)


# Lead ruling (9 Nov 2026, for founder 20f): a visit is in person or virtual. Named visit_mode because ``timing`` already
# has a ``mode`` (exact, window or day). Every visit stores one (in person unless the provider says virtual); the screens
# read and set it only with PROVIDER_FEATURES=visit_modes on.
VISIT_MODES = ("in_person", "virtual")
MODES_FEATURE = "visit_modes"


def modes_enabled(env=None) -> bool:
    return provider_features.enabled(MODES_FEATURE, env)


def _visit_mode(value: Optional[str]) -> str:
    if value is None or value == "in_person":
        return "in_person"
    if not modes_enabled():
        raise HTTPException(422, "A visit can't be marked virtual right now.")
    if value not in VISIT_MODES:
        raise HTTPException(422, f"visit_mode must be one of: {', '.join(VISIT_MODES)}")
    return value


async def completed_visit_since(db, provider_user_id: Any, horse_id: Any, since: str) -> bool:
    """20f's "next visit": the provider has completed a visit with the horse since ``since``, in person or virtual. On
    that visit, their first result for the horse was recorded after ``since`` (a correction to an earlier visit's result
    is no new visit) and their latest result for it is still completed (a correction can undo one). A cancelled visit
    never counts."""
    visits = await db.provider_visits.find(
        {"provider_user_id": provider_user_id, "horse_ids": horse_id, "status": {"$ne": "cancelled"},
         "results": {"$elemMatch": {"horse_id": horse_id, "outcome": "completed", "recorded_at": {"$gt": since}}}},
        {"_id": 0, "results": 1}).sort("created_at", -1).to_list(50)
    for visit in visits:
        mine = sorted((r for r in visit.get("results") or [] if r.get("horse_id") == horse_id),
                      key=lambda r: r.get("version") or 0)
        if mine and mine[-1].get("outcome") == "completed" and str(mine[0].get("recorded_at") or "") > since:
            return True
    return False


def shown_mode(row: Dict[str, Any]) -> Dict[str, str]:
    """The visit's mode for a reader, switch on only; a visit from before it is in person."""
    return {"visit_mode": row.get("visit_mode") or "in_person"} if modes_enabled() else {}


def attribution_enabled(env=None) -> bool:
    return provider_features.enabled(ATTRIBUTION_FEATURE, env)


async def practice_name(db, user: Dict[str, Any]) -> Optional[str]:
    """The practice a provider records a visit for, as they say it: their one active practice membership's name, else
    their branding's business name. Several memberships name no practice, since a visit doesn't say which one. Never an
    email address or phone number. A label: a failed read records none and never stops the visit."""
    from core import provider_branding, provider_practices as practices
    from core.participant_inbox import safe_name
    uid = user.get("id")
    if not uid:
        return None
    try:
        if practices.practice_accounts_enabled():
            members = await db.provider_practice_memberships.find(
                {"user_id": uid, "status": practices.STATUS_ACTIVE}, {"_id": 0, "practice_id": 1}).to_list(2)
            if len(members) == 1:
                practice = await db.provider_practices.find_one({"id": members[0].get("practice_id")}, {"_id": 0, "name": 1})
                named = safe_name((practice or {}).get("name"), fallback=None)
                if named:
                    return named
        branding = await provider_branding.get_branding(db, uid) or {}
        return safe_name(branding.get("business_name"), fallback=None)
    except Exception:  # noqa: BLE001 - a label, as authorship's barn name
        log.warning("practice_name: unread for %s; the visit records no practice", uid, exc_info=True)
        return None


def attribution(row: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """Who made a visit row and for which practice, as recorded then: None where it wasn't recorded (the screen says
    so). A row from before 14a has no snapshot: its stored name stands if it isn't an email or phone number, and it
    never gains today's practice."""
    from core.participant_inbox import safe_name
    if "created_by_name" in row or "created_by_org" in row:
        return {"name": safe_name(row.get("created_by_name"), fallback=None),
                "practice": safe_name(row.get("created_by_org"), fallback=None)}
    return {"name": safe_name(row.get("provider_name"), fallback=None), "practice": None}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _instant(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(422, f"{field} is required")
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
        parsed = parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise HTTPException(422, f"{field} must be an ISO 8601 time with its offset") from None
    if not EARLIEST <= parsed < LATEST:
        raise HTTPException(422, f"{field} must be between 2000 and 2099")
    return parsed


def _day(value: Any, field: str = "day") -> str:
    try:
        parsed = date.fromisoformat(str(value).strip())
    except (ValueError, TypeError):
        raise HTTPException(422, f"{field} must be a date (YYYY-MM-DD)") from None
    if not EARLIEST.year <= parsed.year < LATEST.year:
        raise HTTPException(422, f"{field} must be between 2000 and 2099")
    return parsed.isoformat()


def normalize_timing(timing: Optional[Dict[str, Any]], *, keep_mode: Optional[str] = None) -> Dict[str, Any]:
    timing = dict(timing or {})
    mode = timing.get("mode") or keep_mode
    if mode not in MODES:
        raise HTTPException(422, f"timing.mode must be one of: {', '.join(MODES)}")
    if mode == "exact":
        return {"mode": mode, "at": _iso(_instant(timing.get("at"), "timing.at"))}
    if mode == "window":
        start = _instant(timing.get("window_start"), "timing.window_start")
        end = _instant(timing.get("window_end"), "timing.window_end")
        if end <= start:
            raise HTTPException(422, "timing.window_end must be after timing.window_start")
        return {"mode": mode, "window_start": _iso(start), "window_end": _iso(end)}
    return {"mode": mode, "day": _day(timing.get("day"), "timing.day")}


async def timing_ends(db, timing: Dict[str, Any], barn_id: Optional[str], zones=None) -> Optional[datetime]:
    """The instant after which an unrecorded visit has been missed, or None
    when the stored timing cannot be read (then it is never called missed)."""
    try:
        if timing["mode"] == "exact":
            return datetime.fromisoformat(timing["at"])
        if timing["mode"] == "window":
            return datetime.fromisoformat(timing["window_end"])
        zones = {} if zones is None else zones
        if barn_id not in zones:
            zones[barn_id] = await barn_zone(db, barn_id)
        local_end = datetime.fromisoformat(timing["day"]).replace(tzinfo=zones[barn_id]) + timedelta(days=1)
        return local_end.astimezone(timezone.utc)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _starts(timing: Dict[str, Any]) -> Optional[datetime]:
    """When a timing begins: its time, or its window's start. None for a day, which has no time to move later."""
    mode = (timing or {}).get("mode")
    if mode == "exact":
        return datetime.fromisoformat(timing["at"])
    if mode == "window":
        return datetime.fromisoformat(timing["window_start"])
    return None


async def moved_later_today(db, visit: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """Phone notifications PR 1 (the lead's answer 2, 24 Dec 2026): whether this visit's last move put it later on
    the day it was set for, that day being today in the barn's time zone. Read from the visit as saved: its timing and
    the one that move replaced. False whenever that can't be told, so a doubtful move is never pushed."""
    try:
        row = visit
        if not row.get("timing_history") or not row.get("barn_id"):
            if not visit.get("id"):
                return False
            row = await db[COLLECTION].find_one({"id": visit["id"]},
                                                {"_id": 0, "timing": 1, "timing_history": 1, "barn_id": 1}) or {}
        history = row.get("timing_history") or []
        if not history:
            return False
        before, after = _starts(history[-1].get("timing") or {}), _starts(row.get("timing") or {})
        if before is None or after is None or after <= before:
            return False
        zone = await barn_zone(db, row.get("barn_id"))
        today = (now or _now()).astimezone(zone).date()
        return before.astimezone(zone).date() == after.astimezone(zone).date() == today
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return False


async def _missed(db, row: Dict[str, Any], now: datetime, zones=None) -> bool:
    ends = await timing_ends(db, row.get("timing") or {}, row.get("barn_id"), zones)
    return ends is not None and now > ends


def latest_results(row: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for result in row.get("results") or []:
        current = out.get(result["horse_id"])
        if current is None or result["version"] > current["version"]:
            out[result["horse_id"]] = result
    return out


async def view(db, row: Dict[str, Any], *, now: Optional[datetime] = None, zones=None) -> Dict[str, Any]:
    latest = latest_results(row)
    horses = row.get("horse_ids") or []
    completed = [h for h in horses if (latest.get(h) or {}).get("outcome") == "completed"]
    unresolved = [h for h in horses if (latest.get(h) or {}).get("outcome") in UNRESOLVED]
    if row.get("status") == "cancelled":
        state = "cancelled"
    elif horses and len(completed) == len(horses):
        state = "completed"
    elif latest:
        state = "recorded_with_unresolved" if unresolved else "in_progress"
    elif await _missed(db, row, now or _now(), zones):
        state = "missed"
    else:
        state = "planned"
    return {
        **{k: row.get(k) for k in ("id", "provider_user_id", "provider_name", "barn_id", "horse_ids", "category",
                                   "service", "timing", "timing_history", "status", "cancel_reason", "created_at",
                                   "updated_at", "revision")},
        "state": state, **shown_mode(row),
        "summary": {"horses": len(horses), "completed": completed, "unresolved": unresolved,
                    "not_recorded": [h for h in horses if h not in latest]},
        "results": [latest[h] for h in horses if h in latest],
        "result_history": sorted(row.get("results") or [], key=lambda r: (r["horse_id"], r["version"])),
    }


def _operation(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not _OPERATION.fullmatch(value):
        raise HTTPException(422, "operation_id must be 8 to 80 letters, digits, '-' or '_'.")
    return value


async def _granted_horses(db, user: Dict[str, Any], horse_ids: List[str]) -> List[Dict[str, Any]]:
    return [await require_provider_horse_access(db, user, h) for h in horse_ids]


REUSED_PLAN = "That operation id was used for another visit."


def _same_plan(row: Dict[str, Any], horse_ids: List[str], category: str, service: str) -> bool:
    """Whether a plan sent again names the visit its operation planned: its horses, category and service (the lead on
    #2054). The timing isn't compared: a booking request plans again with a new time on purpose."""
    return (set(row.get("horse_ids") or []) == set(horse_ids or []) and row.get("category") == category
            and row.get("service") == (service or "").strip()[:200])


async def _replayed(db, user: Dict[str, Any], row: Dict[str, Any], sent: tuple) -> Dict[str, Any]:
    """The visit an operation already planned, returned only to a provider who may still plan for its horses, and only
    for the same plan: another plan under that operation is refused, as a result for another horse is."""
    if operations_enabled():
        await _granted_horses(db, user, row.get("horse_ids") or [])   # first: a refusal says nothing of the visit
        if not _same_plan(row, *sent):
            raise HTTPException(409, REUSED_PLAN)
    return row


async def ensure_indexes(db) -> None:
    """Idempotent; called before each write, as core/horse_life_facts does."""
    await db[COLLECTION].create_index(
        [("provider_user_id", 1), ("operation_id", 1)], unique=True, name="uniq_provider_visit_operation",
        partialFilterExpression={"operation_id": {"$type": "string"}})
    await db[COLLECTION].create_index([("provider_user_id", 1), ("created_at", -1)], name="provider_visits_by_provider")
    await db[COLLECTION].create_index([("horse_ids", 1), ("barn_id", 1)], name="provider_visits_by_horse")


async def plan(db, user: Dict[str, Any], *, horse_ids: List[str], category: str, service: str,
               timing: Dict[str, Any], operation_id: Optional[str], visit_mode: Optional[str] = None):
    """Returns (row, created); a replayed operation returns the first row."""
    op = _operation(operation_id)
    await ensure_indexes(db)
    if op:
        prior = await db[COLLECTION].find_one({"provider_user_id": user.get("id"), "operation_id": op}, {"_id": 0})
        if prior:
            return await _replayed(db, user, prior, (horse_ids, category, service)), False
    ids = list(dict.fromkeys(horse_ids or []))
    if not 1 <= len(ids) <= MAX_HORSES:
        raise HTTPException(422, f"Choose 1 to {MAX_HORSES} horses.")
    if category not in CATEGORIES:
        raise HTTPException(422, f"category must be one of: {', '.join(CATEGORIES)}")
    label = (service or "").strip()
    if not label:
        raise HTTPException(422, "Name the service.")
    horses = await _granted_horses(db, user, ids)
    barns = {h.get("barn_id") for h in horses}
    if len(barns) != 1:
        raise HTTPException(422, "One visit covers horses in one barn.")
    ts = _iso(_now())
    from core.authorship import author_snapshot   # at call time: harnesses stub core modules
    author = await author_snapshot(db, user, org_name=await practice_name(db, user))
    row = {
        **author,   # who made it and their practice, as they were now (14a)
        "id": f"pvisit_{uuid.uuid4().hex[:24]}", "operation_id": op,
        "provider_user_id": user.get("id"), "provider_name": user.get("full_name") or user.get("email"),
        "barn_id": barns.pop(), "horse_ids": ids, "category": category, "service": label[:200],
        "visit_mode": _visit_mode(visit_mode),
        "timing": normalize_timing(timing), "timing_history": [], "status": "planned", "results": [],
        "created_at": ts, "updated_at": ts, "revision": 0,
    }
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        prior = await db[COLLECTION].find_one({"provider_user_id": user.get("id"), "operation_id": op}, {"_id": 0})
        if prior is None:
            raise
        return await _replayed(db, user, prior, (horse_ids, category, service)), False
    return row, True


async def _own(db, user: Dict[str, Any], visit_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": visit_id, "provider_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Visit not found")
    return row


async def _write(db, row: Dict[str, Any], expected_revision: int, update: Dict[str, Any],
                 fields: List[str]) -> Dict[str, Any]:
    """One change over the revision the provider read; ``fields`` are the visit fields it changes."""
    ops = operations_enabled()
    update.setdefault("$set", {})["updated_at"] = _iso(_now())
    update["$inc"] = {"revision": 1}
    if ops:   # which fields this revision changed, for a change sent later over an earlier revision
        update.setdefault("$push", {})["change_log"] = {"revision": expected_revision + 1, "fields": sorted(fields)}
    result = await db[COLLECTION].update_one({"id": row["id"], "revision": expected_revision}, update)
    if result.matched_count != 1:
        if not ops:
            raise HTTPException(409, STALE)
        raise HTTPException(409, await _stale(db, row["id"], expected_revision))
    return await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})


async def _over(db, row: Dict[str, Any], expected_revision: int) -> None:
    """With the switch on, a change sent over an earlier revision is refused saying what changed since, before any reason
    the visit as it is now gives for refusing it (a result recorded, a cancel), which a stale change would otherwise get."""
    if operations_enabled() and row.get("revision") != expected_revision:
        raise HTTPException(409, await _stale(db, row["id"], expected_revision))


async def _stale(db, visit_id: str, expected_revision: int) -> Dict[str, Any]:
    """The fields changed after ``expected_revision``, or None where a revision since kept no record of them."""
    now = await db[COLLECTION].find_one({"id": visit_id}, {"_id": 0, "revision": 1, "change_log": 1}) or {}
    since = range(expected_revision + 1, int(now.get("revision") or 0) + 1)
    logged = {e.get("revision"): e.get("fields") or [] for e in now.get("change_log") or []}
    if not since or any(r not in logged for r in since):
        return {"code": CHANGED_CODE, "changed_fields": None, "message": STALE}
    changed = sorted({f for r in since for f in logged[r]})
    words = "; ".join(w for f, w in CHANGE_WORDS if f in changed)
    return {"code": CHANGED_CODE, "changed_fields": changed,
            "message": f"This visit changed since you loaded it ({words}). Reload and try again."}


async def reschedule(db, user: Dict[str, Any], visit_id: str, *, timing: Dict[str, Any], reason: Optional[str],
                     expected_revision: int) -> Dict[str, Any]:
    row = await _own(db, user, visit_id)
    await _over(db, row, expected_revision)
    if row.get("status") != "planned" or row.get("results"):
        raise HTTPException(409, "Only a planned visit with no recorded results can be rescheduled.")
    await _granted_horses(db, user, row["horse_ids"])
    new = normalize_timing(timing, keep_mode=row["timing"]["mode"])
    entry = {"timing": row["timing"], "replaced_at": _iso(_now()), "by": user.get("id"),
             "reason": (reason or "").strip()[:500] or None}
    return await _write(db, row, expected_revision, {"$set": {"timing": new}, "$push": {"timing_history": entry}},
                        ["timing"])


async def cancel(db, user: Dict[str, Any], visit_id: str, *, reason: Optional[str],
                 expected_revision: int) -> Dict[str, Any]:
    row = await _own(db, user, visit_id)
    await _over(db, row, expected_revision)
    if row.get("status") != "planned" or row.get("results"):
        raise HTTPException(409, "Only a planned visit with no recorded results can be cancelled.")
    return await _write(db, row, expected_revision, {"$set": {
        "status": "cancelled", "cancelled_at": _iso(_now()), "cancel_reason": (reason or "").strip()[:500] or None}},
        ["status"])


async def record_result(db, user: Dict[str, Any], visit_id: str, *, horse_id: str, outcome: str,
                        service_performed: Optional[str], notes: Optional[str], remaining_work: Optional[str],
                        follow_up_due: Optional[str], performed_on: Optional[str], corrects_version: Optional[int],
                        operation_id: Optional[str], expected_revision: int, repair=None):
    """Returns (row, created); a replayed operation for the same horse
    returns the visit as it is, and the same id for another horse is refused.
    ``repair``: awaited with the visit when a replay is refused (404) because
    the provider may no longer record for the horse, so what the first send
    owed (the care ledger's entry: routes/provider_visits) is still written."""
    op = _operation(operation_id)
    row = await _own(db, user, visit_id)
    replay = [r for r in row.get("results") or [] if op and r.get("operation_id") == op]
    if replay:
        if replay[0]["horse_id"] != horse_id:
            raise HTTPException(409, "That operation id was used for another horse.")
        if operations_enabled():   # returned only to a provider who may still record for this horse
            try:
                await require_provider_horse_access(db, user, horse_id)
            except HTTPException as refused:
                # The lead on #2054: a result sent again is how a failed care-ledger write is repaired. The entry is
                # written from the result as it was saved; the answer is the same refusal. Only a refusal (404): an
                # access check that couldn't be made (503) has decided nothing yet.
                if repair is not None and refused.status_code == 404:
                    try:
                        await repair(row)
                    except Exception:
                        logging.getLogger(__name__).exception("Repair after a refused replay failed on visit %s",
                                                              row.get("id"))
                raise
        return row, False
    await _over(db, row, expected_revision)   # after a replay: a replay carries the revision it was first sent over
    if row.get("status") == "cancelled":
        raise HTTPException(409, "This visit was cancelled.")
    if horse_id not in row["horse_ids"]:
        raise HTTPException(404, "That horse is not on this visit.")
    if outcome not in OUTCOMES:
        raise HTTPException(422, f"outcome must be one of: {', '.join(OUTCOMES)}")
    await require_provider_horse_access(db, user, horse_id)
    remaining = (remaining_work or "").strip() or None
    if outcome in UNRESOLVED and not remaining:
        raise HTTPException(422, "Say what remains to be done for a horse that was not fully seen.")
    mine = [r for r in row.get("results") or [] if r["horse_id"] == horse_id]
    latest = max((r["version"] for r in mine), default=0)
    if mine and corrects_version != latest:
        raise HTTPException(409, f"This horse already has a result; correct version {latest} explicitly.")
    if not mine and corrects_version is not None:
        raise HTTPException(409, "There is no earlier result to correct.")
    entry = {
        "horse_id": horse_id, "version": latest + 1, "corrects_version": corrects_version,
        "outcome": outcome, "service_performed": (service_performed or "").strip()[:500] or None,
        "notes": (notes or "").strip()[:4000] or None, "remaining_work": remaining,
        "follow_up_due": _day(follow_up_due, "follow_up_due") if follow_up_due else None,
        "performed_on": _day(performed_on, "performed_on") if performed_on else None,
        "recorded_at": _iso(_now()), "recorded_by": user.get("id"), "operation_id": op,
    }
    return await _write(db, row, expected_revision, {"$push": {"results": entry}}, ["results"]), True


async def for_provider(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"provider_user_id": user.get("id")}, {"_id": 0}) \
        .sort("created_at", -1).to_list(500)
    now, zones = _now(), {}
    return [await view(db, r, now=now, zones=zones) for r in rows]


async def _name_requests(db, rows: List[Dict[str, Any]], out: List[Dict[str, Any]]) -> None:
    """``request_id`` on each visit a visit request planned, so a reader who keeps the request (Care's group
    visits) finds its visit. Only where the request names this visit back and asked about this horse: the
    provider chooses the operation id of a visit they plan directly, so the id alone proves nothing (as
    provider_visit_requests.visit_changed), and a visit planned first under a request's id is then the one its
    accept returns. With CARE_ORDER_OPERATIONS_ENABLED on, a visit planned directly can't take a request's id
    (refuse_server_operation); one planned under it before the switch went on is returned only when it is the same plan
    (horses, category, service), and another plan refuses the accept with 409 (plan, _same_plan)."""
    asked = {r["id"]: r["operation_id"][len(REQUEST_OPERATION_PREFIX):] for r in rows
             if isinstance(r.get("operation_id"), str) and r["operation_id"].startswith(REQUEST_OPERATION_PREFIX)}
    if not asked:
        return
    found = await db[REQUESTS].find({"id": {"$in": sorted(set(asked.values()))}},
                                    {"_id": 0, "id": 1, "visit_id": 1, "horse_ids": 1}).to_list(len(asked))
    named = {(r.get("id"), r.get("visit_id")): r.get("horse_ids") or [] for r in found}
    for item in out:
        rid = asked.get(item["id"])
        if rid and item["horse_id"] in named.get((rid, item["id"]), ()):
            item["request_id"] = rid


async def for_horse(db, horse: Dict[str, Any], *, owner: bool, provider_words: bool) -> List[Dict[str, Any]]:
    """This horse's part of each visit, and nothing about any other horse on
    a group visit: no group counts, no revision, no reasons, and a state from
    this horse's own result and the timing only.

    The owner sees every visit the horse has been on, in any barn, so a move
    does not hide open work. Barn staff see the visits made in their barn.

    ``provider_words`` is whether the reader sees what the provider typed on a
    result (``PROVIDER_WORDS``: notes, service performed, remaining work): the
    owner side and an active leasee do; barn management reads the structured
    rest (outcome, date worked, follow-up date, the planned service label) and
    not the typed words, which stay guarded until the owner shares them
    (founder 31 Oct 2026 13:10Z; lead decision 31 Oct, as Care's ledger).
    A result the owner side shared (FF-46-R008-F1, ``provider_word_sharing``)
    shows its words to that reader too, marked ``shared_words``.

    ``request_id`` names the visit request that planned the visit, or None: an opaque id. The request itself is
    read only by the provider it was sent to and by whoever may act on it (its requester, or for a barn's own
    request the barn's current management).
    """
    hid = horse.get("id")
    query: Dict[str, Any] = {"horse_ids": hid}
    if not owner:
        query["barn_id"] = horse.get("barn_id")
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(500)
    now, zones = _now(), {}
    out = []
    for row in rows:
        mine = sorted((r for r in row.get("results") or [] if r["horse_id"] == hid), key=lambda r: r["version"])
        if not provider_words:
            mine = [{k: v for k, v in r.items() if k not in PROVIDER_WORDS} for r in mine]
        own = mine[-1] if mine else None
        if row.get("status") == "cancelled":
            state = "cancelled"
        elif own:
            state = "completed" if own["outcome"] == "completed" else "unresolved"
        elif await _missed(db, row, now, zones):
            state = "missed"
        else:
            state = "planned"
        out.append({
            "id": row.get("id"), "horse_id": hid, "barn_id": row.get("barn_id"),
            "provider_user_id": row.get("provider_user_id"), "provider_name": row.get("provider_name"),
            "category": row.get("category"), "service": row.get("service"), "timing": row.get("timing"), **shown_mode(row),
            "rescheduled": bool(row.get("timing_history")), "created_at": row.get("created_at"),
            "state": state, "result": own, "result_history": mine, "request_id": None,
            **({"attribution": attribution(row)} if attribution_enabled() else {}),
        })
    await _name_requests(db, rows, out)
    if not provider_words:
        from core import provider_word_sharing as ws   # imports this module
        shares = await ws.standing(db, rows, hid)
        if shares:
            ws.apply_standing(out, {r.get("id"): [x for x in r.get("results") or [] if x.get("horse_id") == hid]
                                    for r in rows}, shares)
    return out
