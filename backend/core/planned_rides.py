"""core/planned_rides.py — a lessee's planned rides on a leased horse (FF-07-R002 slice R).

Founder, 3 Nov 2026: when a lease requires notice before riding, the lessee needs a way to schedule rides and notify
the owner; the same serves limited leases that pay per ride. Founder choices: a ride booked with less notice than the
lease requires is allowed and flagged to the owner; a per-week ride limit counts over a rolling 7 days. Dormant behind
``HLC_FEATURES=planned_rides``.

A planned ride is its own record, never a lesson. It books on the same fenced path as a lesson (core/schedule_fences):
one snapshot transaction bumps the horse's and the rider's fences, re-checks active safety stops, reads overlaps with
lessons, training sessions and other planned rides, and refuses a recorded conflict (409 horse_busy / rider_busy;
"unknown" is returned as a warning, as a lesson does). Training adds the lesson-side refusal of a lesson that overlaps a
planned ride in its own PR (lead, 3 Nov).

Who: the lessee of an active lease on the horse books for themselves; barn management may book on a lessee's behalf.
A minor the lease covers (founder C80: a guardian's lease covers the minors they are a verified guardian of) books on
it too, and the guardian may book for them. What the lease allows comes from ``core.lease_terms.permits(use="ride")``.
The owner is told of every booking and cancellation. The rolling limit counts the rides on the lessee's lease (their
own and their covered minors', ``lessee_user_id``) on the horse across a renewal of the lease (founder C76: the same
arrangement continuing does not restart the count).

Per-ride charging is Finance's to build (founder C74: a per-ride lease is charged when the ride is marked ridden; a
cancellation inside the lease's notice window may be charged, the owner deciding each time). The facts it charges from
are recorded here: ``status`` ridden with ``outcome_at``; ``cancelled_at`` with ``cancelled_inside_notice`` against the
``notice_hours_required`` the ride was booked under. Two notes for Finance: a ride cancelled after its start is
inside the window (a no-show is late); a ride recorded ``not_ridden`` (only possible after its start) is always inside
it; a ride booked at short notice and cancelled is inside it too, the owner deciding each time.

When a lease ends (revoked or expired), its future planned rides are cancelled as ``lease_ended``: they free the horse,
stop counting toward a later lease's limit, and are never a late cancellation by the lessee.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import leasee_grants as grants
from core import lease_terms
from core.tenancy import resolve_barn_id

COLLECTION = "planned_rides"
STATUS_PLANNED, STATUS_CANCELLED, STATUS_RIDDEN, STATUS_NOT_RIDDEN = "planned", "cancelled", "ridden", "not_ridden"
COUNTED = (STATUS_PLANNED, STATUS_RIDDEN)   # rides that use the lease's allowance
SAFETY_STOP_ACTIVE = ("active", "hard_stop")
WEEK = timedelta(days=7)


def enabled() -> bool:
    from core import hlc_features
    return hlc_features.enabled(hlc_features.PLANNED_RIDES)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _parse_start(value: Any) -> datetime:
    try:
        start = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise HTTPException(422, "start_time must be a date and time with its time zone (ISO 8601)") from None
    if start.tzinfo is None:
        raise HTTPException(422, "start_time must include its time zone")
    return start


def view(ride: Dict[str, Any]) -> Dict[str, Any]:
    return {k: ride.get(k) for k in ("id", "horse_id", "lease_id", "rider_user_id", "start_time", "duration_min", "note",
                                     "status", "short_notice", "notice_hours_required", "created_by_user_id",
                                     "created_at", "updated_at", "cancelled_at", "cancelled_inside_notice",
                                     "cancelled_reason", "outcome_at")}


def over_rolling_limit(starts: List[datetime], new_start: datetime, limit: int) -> bool:
    """Whether adding ``new_start`` puts more than ``limit`` rides in some 7-day window (founder: rolling 7 days)."""
    times = sorted([*starts, new_start])
    for i, first in enumerate(times):
        if sum(1 for t in times[i:] if t < first + WEEK) > limit and first <= new_start < first + WEEK:
            return True
    return False


async def _covering(db, horse: Dict[str, Any], rider_id: str, in_effect: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """C80: the leases in effect of guardians whose link to this minor stands and who are still the horse's lessee
    (the same lessee test a lessee's own booking passes)."""
    from core.provider_lessee_reads import is_active_lessee
    covering = await lease_terms.covering_guardian_leases(db, barn_id=horse.get("barn_id"), person_user_id=rider_id,
                                                          leases=in_effect)
    kept = []
    for lease in covering:
        guardian = await db.users.find_one({"id": lease.get("grantee_user_id")}, {"_id": 0}) or {}
        if guardian and await is_active_lessee(db, guardian, horse):
            kept.append(lease)
    return kept


async def _in_effect(db, horse: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await db[grants.COLLECTION].find(
        {"horse_id": horse["id"], "grant_type": grants.GRANT_TYPE, "status": grants.STATUS_ACTIVE},
        {"_id": 0}).to_list(50)
    return [r for r in rows if grants.effective_status(r) == grants.STATUS_ACTIVE]


async def _lessee_lease(db, horse: Dict[str, Any], rider: Dict[str, Any],
                        holder_id: Optional[str] = None) -> Dict[str, Any]:
    """The rider's own lease on the horse, or (founder C80) the lease of a guardian whose link to this minor stands;
    ``holder_id`` prefers that guardian's lease (a guardian booking for their minor books on their own lease)."""
    from core.provider_lessee_reads import is_active_lessee
    refused = HTTPException(403, "Planned rides are for the lessee of an active lease on this horse, or a minor it covers.")
    in_effect = await _in_effect(db, horse)
    own = [r for r in in_effect if r.get("grantee_user_id") == rider["id"]]
    if own and await is_active_lessee(db, rider, horse):
        return next((r for r in own if r.get("lease_terms_v2")), own[0])
    covering = await _covering(db, horse, rider["id"], [r for r in in_effect if r not in own])
    if holder_id and any(r.get("grantee_user_id") == holder_id for r in covering):
        covering = [r for r in covering if r.get("grantee_user_id") == holder_id]
    if not covering:
        raise refused
    return next((r for r in covering if r.get("lease_terms_v2")), covering[0])


async def _guardian_covers(db, horse: Dict[str, Any], guardian_id: Optional[str], rider_id: Optional[str]) -> bool:
    """Whether this guardian's lease covers this minor now (their link still stands; C80)."""
    if not guardian_id or not rider_id or guardian_id == rider_id:
        return False
    return any(r.get("grantee_user_id") == guardian_id for r in await _covering(db, horse, rider_id, await _in_effect(db, horse)))


async def may_plan(db, horse: Dict[str, Any], user: Dict[str, Any]) -> bool:
    """Whether this person books rides on the horse for themselves: its lessee, or a minor a lease covers (C80)."""
    me = await db.users.find_one({"id": user.get("id")}, {"_id": 0}) or user
    try:
        await _lessee_lease(db, horse, me)
    except HTTPException:
        return False
    return True


async def _owner_notice(db, horse: Dict[str, Any], *, event: str, title: str, summary: str, ride_id: str) -> None:
    from core.horse_documents import owner_user_ids
    await _notice_to(db, horse, owner_user_ids(horse), event=event, title=title, summary=summary, ride_id=ride_id)


async def _notice_to(db, horse: Dict[str, Any], user_ids: List[str], *, event: str, title: str, summary: str,
                     ride_id: str) -> None:
    """Notices through the minor rules (a minor's go with their guardians)."""
    from core import hlc_notices
    stamp = now_utc().isoformat()
    notices = [{"user_id": uid, "event_type": f"planned_ride.{event}", "category": "leasee_access", "title": title,
                "summary": summary, "event_id": ride_id, "task_id": None, "subject_horse_ids": [horse["id"]],
                "occurred_at": stamp, "created_at": stamp, "read_at": None} for uid in user_ids if uid]
    routed = await hlc_notices.route_notice_batch(db, horse=horse, notices=notices)
    if routed:
        from core import in_app_notices  # C47: the one in-app notice writer (call time); already routed: hlc_notices.route_notice_batch
        await in_app_notices.insert_many(db, [{**n, "id": uuid.uuid4().hex} for n in routed], already_routed=True)


async def book(db, *, actor: Dict[str, Any], horse: Dict[str, Any], rider_user_id: Optional[str], start_time: Any,
               duration_min: Optional[int], note: Optional[str], request_id: Optional[str] = None) -> Dict[str, Any]:
    from core import schedule_fences
    from pymongo.errors import CollectionInvalid, OperationFailure, PyMongoError
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern
    rider_id = rider_user_id or actor.get("id")
    manages = grants.has_oversight(actor) and resolve_barn_id(actor) == horse.get("barn_id")
    if request_id:
        earlier = await db[COLLECTION].find_one({"barn_id": horse.get("barn_id"), "horse_id": horse["id"],
                                                 "request_id": request_id, "created_by_user_id": actor.get("id")},
                                                {"_id": 0})
        if earlier:   # a retried booking answers with the ride it already made
            return {"ride": view(earlier), "overlaps": [], "replayed": True}
    rider = await db.users.find_one({"id": rider_id}, {"_id": 0}) or {"id": rider_id}
    lease = await _lessee_lease(db, horse, rider, holder_id=None if rider_id == actor.get("id") else actor.get("id"))
    # Someone else books only as barn management, or as the lessee for a minor their lease covers (C80).
    if rider_id != actor.get("id") and not manages and lease.get("grantee_user_id") != actor.get("id"):
        raise HTTPException(403, "Only the lessee (for themselves or a minor their lease covers), or barn management "
                                 "on their behalf, plans a ride.")
    allowed = await lease_terms.permits(db, horse_id=horse["id"], person_user_id=rider_id, use="ride")
    if allowed.get("restricted") and not allowed.get("allowed"):
        raise HTTPException(409, {"code": allowed.get("reason") or "riding_not_granted",
                                  "message": "This lease does not include riding the horse."})
    if allowed.get("lease_id") and allowed["lease_id"] != lease["id"]:
        # The lease that allowed the ride is the one whose limit and notice apply, and the one the ride belongs to,
        # when it is held by the same person (another holder's lease is never booked on, C80).
        other = await db[grants.COLLECTION].find_one({"id": allowed["lease_id"]}, {"_id": 0})
        if other and other.get("grantee_user_id") == lease.get("grantee_user_id"):
            lease = other
        else:
            # Another holder's lease allowed it; the ride is on this lease, so this lease's own answer decides.
            allowed = lease_terms.lease_answer(lease, "ride")
            if allowed.get("restricted") and not allowed.get("allowed"):
                raise HTTPException(409, {"code": allowed.get("reason") or "riding_not_granted",
                                          "message": "This lease does not include riding the horse."})
    start = _parse_start(start_time)
    current = now_utc()
    if start <= current:
        raise HTTPException(422, "A planned ride is in the future.")
    lease_end = grants.parse_iso(lease.get("ends_at"))
    if lease_end and start >= lease_end:
        raise HTTPException(409, {"code": "after_lease_ends",
                                  "message": "That time is after the lease ends; a renewal makes later rides possible."})
    minutes = 60 if duration_min is None else duration_min
    if type(minutes) is not int or not 15 <= minutes <= 480:
        raise HTTPException(422, "duration_min is a whole number of minutes from 15 to 480")
    note = (note or "").strip()[:500] or None
    terms = lease.get("lease_terms_v2") or {}
    limit = allowed.get("rides_per_week")
    notice_hours = (terms.get("requirements") or {}).get("ride_notice_hours")
    short_notice = bool(notice_hours) and start - current < timedelta(hours=notice_hours)
    rider_row = await db.riders.find_one({"barn_id": horse.get("barn_id"), "user_id": rider_id}, {"_id": 0, "id": 1})
    stamp = current.isoformat()
    doc = {"id": f"pr_{uuid.uuid4().hex[:24]}", "barn_id": horse.get("barn_id"), "horse_id": horse["id"],
           "lease_id": lease["id"], "lessee_user_id": lease.get("grantee_user_id"), "rider_user_id": rider_id,
           "rider_id": (rider_row or {}).get("id"),
           "start_time": start.astimezone(timezone.utc).isoformat(), "duration_min": minutes, "note": note, "status": STATUS_PLANNED,
           "short_notice": short_notice, "notice_hours_required": notice_hours, "request_id": request_id,
           "created_by_user_id": actor.get("id"), "created_at": stamp, "updated_at": stamp}
    subjects = [("horses", horse["id"])] + ([("riders", doc["rider_id"])] if doc["rider_id"] else [])
    fence_actor = {**actor, "barn_id": horse.get("barn_id")}
    try:
        for name in (COLLECTION, "safety_stops", "lessons", "training"):   # none can be created inside the transaction
            try:
                await db.create_collection(name, check_exists=False)
            except CollectionInvalid:
                pass
            except OperationFailure as error:
                if error.code != 48:
                    raise
        await schedule_fences.prepare_subject_fences(db, fence_actor, subjects)

        async def apply(session):
            await schedule_fences.bump_subject_fences(db, fence_actor, subjects, session)
            stopped = await db.safety_stops.find_one(
                {"barn_id": horse.get("barn_id"), "subject_id": {"$in": [i for _c, i in subjects]},
                 "status": {"$in": list(SAFETY_STOP_ACTIVE)}}, {"_id": 0, "id": 1}, session=session)
            fresh = await db.horses.find_one({"id": horse["id"]}, {"_id": 0, "safety_stop_active": 1,
                                                                  "suitability_status": 1}, session=session) or {}
            from core.onboarding_import_kinds import horse_safety_blocked
            if stopped or horse_safety_blocked(fresh):
                raise HTTPException(409, {"code": "safety_stop", "message": "A Safety Stop blocks riding this horse."})
            if limit:
                # Read inside the transaction, after the horse fence is bumped: two bookings at once serialise on the
                # fence, and the retried one counts the other (a rolling 7-day limit, founder 3 Nov).
                nearby = await db[COLLECTION].find(
                    # Founder C76: the rides on the lessee's lease on this horse, across a renewal of the lease;
                    # C80: a covered minor's rides count toward the same limit (rides before C80 carry the lessee
                    # only as their rider).
                    {"horse_id": horse["id"], "barn_id": horse.get("barn_id"), "status": {"$in": list(COUNTED)},
                     "$or": [{"lessee_user_id": doc["lessee_user_id"]}, {"rider_user_id": doc["lessee_user_id"]}]},
                    {"_id": 0, "start_time": 1}, session=session).to_list(500)
                starts = [s for s in (_safe_start(r.get("start_time")) for r in nearby) if s and abs(s - start) < WEEK]
                if over_rolling_limit(starts, start, limit):
                    raise HTTPException(409, {"code": "ride_limit_reached",
                                              "message": f"This lease allows {limit} rides in any 7 days."})
            overlaps = await schedule_fences.lesson_overlaps(db, fence_actor, doc, session)
            busy = [entry["subject"] for entry in overlaps if entry["state"] == "recorded_conflict"]
            if busy:
                raise HTTPException(409, {"code": f"{busy[0]}_busy", "overlaps": overlaps,
                                          "message": f"The {busy[0]} is already booked at this time. Choose another time."})
            await db[COLLECTION].insert_one(dict(doc), session=session)
            return overlaps

        async with await db.client.start_session() as session:
            overlaps = await session.with_transaction(apply, read_concern=ReadConcern("snapshot"),
                                                      write_concern=WriteConcern("majority"), max_commit_time_ms=10000)
    except PyMongoError:
        raise HTTPException(503, "The ride was not confirmed. Refresh the planned rides before booking it again.") from None
    when = await _barn_time(db, horse, start)
    flag = (f" This is less than the {notice_hours} hours' notice the lease asks for." if short_notice else "")
    minor = rider_id != lease.get("grantee_user_id")
    by = ("A minor on the lessee's lease plans a ride" if minor and rider_id == actor.get("id")
          else "The lessee planned a ride for a minor on their lease" if minor and actor.get("id") == lease.get("grantee_user_id")
          else "The lessee plans a ride" if rider_id == actor.get("id")
          else "Barn management planned a ride for the lessee")
    await _owner_notice(db, horse, event="booked", ride_id=doc["id"],
                        title=f"A ride is planned on {horse.get('name') or 'your horse'}",
                        summary=f"{by} on {when} for {minutes} minutes.{flag}")
    if rider_id != actor.get("id"):
        await _notice_to(db, horse, [rider_id], event="booked_for_you", ride_id=doc["id"],
                         title=f"A ride on {horse.get('name') or 'the horse'} was planned for you",
                         summary=(f"Your guardian planned your ride on {when} for {minutes} minutes."
                                  if actor.get("id") == lease.get("grantee_user_id") and not manages
                                  else f"Barn management planned your ride on {when} for {minutes} minutes."))
    return {"ride": view(doc), "overlaps": overlaps, "replayed": False}


async def _barn_time(db, horse: Dict[str, Any], start: datetime) -> str:
    """The ride's time as the barn reads its clock (never the booker's own offset)."""
    from core.barn_clock import barn_zone
    try:
        zone = await barn_zone(db, horse.get("barn_id"))
    except (TypeError, ValueError):
        zone = timezone.utc
    return start.astimezone(zone).strftime("%a %d %b, %H:%M")


def _safe_start(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else None


async def end_lease_rides(db, *, lease_id: Optional[str], now: Optional[datetime] = None) -> int:
    """A lease that ended cancels its rides still to come (``lease_ended``). Safe to repeat. Returns how many."""
    if not lease_id:
        return 0
    current = now or now_utc()
    stamp = current.isoformat()
    rows = await db[COLLECTION].find({"lease_id": lease_id, "status": STATUS_PLANNED},
                                     {"_id": 0, "id": 1, "start_time": 1}).to_list(500)
    ended = 0
    for row in rows:
        start = _safe_start(row.get("start_time"))
        if start is not None and start <= current:
            continue   # one that has started keeps its own outcome
        await db[COLLECTION].update_one({"id": row["id"], "status": STATUS_PLANNED}, {"$set": {
            "status": STATUS_CANCELLED, "cancelled": True, "cancelled_at": stamp, "cancelled_reason": "lease_ended",
            "cancelled_inside_notice": False, "updated_at": stamp}})
        ended += 1
    return ended


async def _may_change(db, actor: Dict[str, Any], horse: Dict[str, Any], ride: Dict[str, Any]) -> bool:
    """The rider, whoever booked it for themselves, barn management, or (C80) the guardian whose lease covers the
    minor rider now: a guardian whose link no longer stands changes nothing."""
    me, rider = actor.get("id"), ride.get("rider_user_id")
    if me == rider or (grants.has_oversight(actor) and resolve_barn_id(actor) == horse.get("barn_id")):
        return True
    if ride.get("lessee_user_id"):
        # Someone else on the ride's lease: only its holder, as a guardian whose lease covers the minor now.
        return me == ride["lessee_user_id"] and await _guardian_covers(db, horse, me, rider)
    return me == ride.get("created_by_user_id")   # a ride from before C80: whoever booked it


async def cancel(db, *, actor: Dict[str, Any], horse: Dict[str, Any], ride: Dict[str, Any]) -> Dict[str, Any]:
    if not await _may_change(db, actor, horse, ride):
        raise HTTPException(403, "Only the lessee, or barn management, cancels this ride.")
    if ride.get("status") == STATUS_CANCELLED:
        return view(ride)
    current = now_utc()
    stamp = current.isoformat()
    # Founder C74: whether this cancellation fell inside the lease's notice window (a fact Finance may charge from,
    # the owner deciding each time); a ride booked under no notice requirement is never inside one.
    start, hours = _safe_start(ride.get("start_time")), ride.get("notice_hours_required")
    inside = bool(hours) and start is not None and start - current < timedelta(hours=hours)
    # cancelled/True as well as the status, so the participant check (_inactive) skips it.
    result = await db[COLLECTION].update_one({"id": ride["id"], "status": STATUS_PLANNED}, {"$set": {
        "status": STATUS_CANCELLED, "cancelled": True, "cancelled_at": stamp, "cancelled_by_user_id": actor.get("id"),
        "cancelled_inside_notice": inside, "updated_at": stamp}})
    if not getattr(result, "matched_count", 1):
        raise HTTPException(409, "Only a planned ride can be cancelled.")
    by_guardian = (actor.get("id") == ride.get("lessee_user_id") and actor.get("id") != ride.get("rider_user_id")
                   and not (grants.has_oversight(actor) and resolve_barn_id(actor) == horse.get("barn_id")))
    await _owner_notice(db, horse, event="cancelled", ride_id=ride["id"],
                        title=f"A planned ride on {horse.get('name') or 'your horse'} was cancelled",
                        summary=("The lessee cancelled their planned ride." if actor.get("id") == ride.get("rider_user_id")
                                 else "The lessee cancelled a minor's planned ride on their lease." if by_guardian
                                 else "Barn management cancelled the lessee's planned ride."))
    if actor.get("id") != ride.get("rider_user_id"):
        await _notice_to(db, horse, [ride.get("rider_user_id")], event="cancelled_for_you", ride_id=ride["id"],
                         title=f"Your planned ride on {horse.get('name') or 'the horse'} was cancelled",
                         summary=("Your guardian cancelled your planned ride." if by_guardian
                                  else "Barn management cancelled your planned ride."))
    return view(await db[COLLECTION].find_one({"id": ride["id"]}, {"_id": 0}))


async def record_outcome(db, *, actor: Dict[str, Any], horse: Dict[str, Any], ride: Dict[str, Any],
                         ridden: bool) -> Dict[str, Any]:
    """The lessee (or management) says whether the ride happened. Recording it ridden is refused under a Safety Stop
    on the horse or rider (Training's review)."""
    if not await _may_change(db, actor, horse, ride):
        raise HTTPException(403, "Only the lessee, or barn management, records this ride.")
    if ride.get("status") not in (STATUS_PLANNED, STATUS_RIDDEN, STATUS_NOT_RIDDEN):
        raise HTTPException(409, "A cancelled ride has no outcome.")
    start = _safe_start(ride.get("start_time"))
    if start is None or start > now_utc():
        # A future ride is cancelled, not marked: so the owner is told and the time is freed.
        raise HTTPException(409, {"code": "not_yet", "message": "A ride's outcome is recorded once it has started; "
                                                               "cancel a ride that will not happen."})
    if ridden:
        subject_ids = [i for i in (ride.get("horse_id"), ride.get("rider_id")) if i]
        stopped = await db.safety_stops.find_one({"barn_id": horse.get("barn_id"), "subject_id": {"$in": subject_ids},
                                                  "status": {"$in": list(SAFETY_STOP_ACTIVE)}}, {"_id": 0, "id": 1})
        from core.onboarding_import_kinds import horse_safety_blocked
        if stopped or horse_safety_blocked(horse):
            raise HTTPException(409, {"code": "safety_stop", "message": "A Safety Stop blocks recording this ride."})
    stamp = now_utc().isoformat()
    status = STATUS_RIDDEN if ridden else STATUS_NOT_RIDDEN
    await db[COLLECTION].update_one({"id": ride["id"], "status": {"$ne": STATUS_CANCELLED}}, {"$set": {
        "status": status, "outcome_at": stamp, "outcome_by_user_id": actor.get("id"), "updated_at": stamp}})
    return view(await db[COLLECTION].find_one({"id": ride["id"]}, {"_id": 0}))


async def rides_for(db, *, actor: Dict[str, Any], horse: Dict[str, Any], owner: bool) -> List[Dict[str, Any]]:
    """The owner and barn management see every planned ride on the horse; a lessee sees their own and those of the
    minors their lease covers (C80); a minor sees their own."""
    query: Dict[str, Any] = {"horse_id": horse["id"], "barn_id": horse.get("barn_id")}
    if not (owner or (grants.has_oversight(actor) and resolve_barn_id(actor) == horse.get("barn_id"))):
        query["$or"] = [{"rider_user_id": actor.get("id")}, {"lessee_user_id": actor.get("id")}]
        rows = await db[COLLECTION].find(query, {"_id": 0}).sort("start_time", 1).to_list(500)
        # A minor's rides on the viewer's lease show only while the viewer's lease covers that minor now (C80).
        covers: Dict[str, bool] = {}
        for minor in {r.get("rider_user_id") for r in rows if r.get("rider_user_id") != actor.get("id")}:
            covers[minor] = await _guardian_covers(db, horse, actor.get("id"), minor)
        return [view(r) for r in rows if r.get("rider_user_id") == actor.get("id") or covers.get(r.get("rider_user_id"))]
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("start_time", 1).to_list(500)
    return [view(r) for r in rows]
