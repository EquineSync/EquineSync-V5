"""core/medication_givers.py — who may give a medication order's doses (C54 and C56, 3 Nov 2026; FF-10-R001 with part of
FF-10-R002), behind CARE_ORDER_GIVERS_ENABLED (off).

C54: the order form makes "who is authorized to give the medicine" quick to enter, and nothing is filled in for the
person. C56: approved staff, the facility owner or manager, the trainer, or the owner may give a dose, and this is
checked again when the dose is recorded. With the switch on:

* An order may name who may give it (``givers``: user ids), chosen from the horse's pool (``giver_pool``): the barn's
  current staff, the horse's trainer and its owner side. Never filled in: an order that names no one stores no
  ``givers``.
* When a dose is recorded, the person it is recorded for is judged against the order and the pool as they stand then
  (``check_at_recording``). The order's names come on top of C56's list (27 Dec 2026, "Your list"):
  - named on the order, and still in the pool: ``giver_check: "named"``;
  - barn management, the horse's trainer, or its owner side (a minor's guardian through a link that stands, never the
    minor), whether or not the order names anyone: ``"by_role"``;
  - anyone else, such as a staff member the order doesn't name (staff need naming until barn management can mark them,
    G-157), or someone who no longer qualifies: ``"held"``. The dose is recorded as given by them all the same, never
    refused (27 Dec 2026, "Record and hold"), and held for barn management to review (``giver_hold``). Barn
    management and any vet holding a grant on the horse are told in the app.
* A held dose counts as given wherever doses are read: it is the same dose record, marked, never hidden.
* A dose queued before the person's access to the horse ended (FD-27; the main lead and the Care and Safety lead,
  27 Dec 2026) is recorded and held the same way (``queued_before_access_ended``), though they may no longer reach
  the horse. They get back their own receipt only, are never told, and never see the review. Such a dose holds no
  slot: it never blocks another giver's dose for the same time, which is recorded with it noted. Anything else after
  their access ended meets the fence's 404 as before, with nothing stored.

The dose writes this reaches are the ones that name an order: POST /api/medication-logs with its queued replay, and the
held queued dose a sync-conflict resolve writes, which is the queued person's. A medication task (the Medications
screen, Today) and a Health Care Logs entry name no order, so it can't reach them yet (G-156). Off, ``givers`` is
ignored where sent, nothing here is read, and the review is not there (404).
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

_log = logging.getLogger(__name__)

GIVERS_ENV = "CARE_ORDER_GIVERS_ENABLED"
MAX_GIVERS = 100
NAMED = "named"
BY_ROLE = "by_role"
HELD = "held"
OPEN = "open"
REVIEWED = "reviewed"
ROLE_BASES = frozenset({"management", "trainer", "owner_side"})
NOTICE_EVENT = "care.dose_giver_held"
NOTICE_CATEGORY = "medication"
GIVERS_INVALID = "Medication givers is not valid"
NOT_A_GIVER = "Choose who may give it from the people listed for this horse."
NOT_LISTED_CODE = "medication_givers_not_listed"   # checked only after a retry finds no order made: never made
HELD_TITLE = "Dose held for review: {medicine} for {horse}"
HELD_SUMMARY = ("{recorder} recorded this dose but isn't one of the people who may give it, "
                "so barn management will review it.")


def enabled() -> bool:
    return str(os.environ.get(GIVERS_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalized(value: Any) -> Optional[List[str]]:
    """The givers an order names, as stored: distinct ids, sorted; None for none. Another shape is refused."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > MAX_GIVERS or not all(_an_id(uid) for uid in value):
        raise HTTPException(422, GIVERS_INVALID)
    return sorted(set(value)) or None


def _an_id(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and value == value.strip() and len(value) <= 128


def draft_givers_fit(value: Any) -> bool:
    """A private draft's givers: a list of ids, as many as the form takes (core/medication_orders.draft_problem)."""
    return isinstance(value, list) and len(value) <= MAX_GIVERS and all(_an_id(uid) for uid in value)


async def _owner_side(db, horse: Dict[str, Any], person: Dict[str, Any]) -> bool:
    """On the horse's owner side by the rule an order's author is judged by (C55, core/medication_orders): its owner,
    or a verified guardian of a minor who owns it through a link that still stands; never the minor's own account."""
    from core.care_item_instructions import speaks_for_horse, stopped_as_a_minor
    barn_id = horse["barn_id"]
    return await speaks_for_horse(db, person, horse, barn_id) and not await stopped_as_a_minor(db, person, barn_id)


async def _basis(db, horse: Dict[str, Any], person: Dict[str, Any], staff_role: Optional[str],
                 trainer: Optional[str]) -> Optional[str]:
    from core.barn_members import person_is_current
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    from core.horse_ledger_grants import is_removed_custodian
    if not person_is_current(person) or is_removed_custodian(person, horse):
        return None
    if staff_role in BARN_MANAGEMENT_ROLES:
        return "management"
    if trainer and person["id"] == trainer:
        return "trainer"
    if await _owner_side(db, horse, person):
        return "owner_side"
    return "staff" if staff_role else None


async def giver_pool(db, horse: Dict[str, Any]) -> Dict[str, str]:
    """{user id: basis} for who may be named to give this horse's doses (C56), in this order: "management" (the
    barn's admin, owner or manager), "trainer" (the horse's own), "owner_side" (see _owner_side), "staff" (anyone else
    on the barn's staff, another trainer included). Someone the owner removed from the horse is never in it, nor anyone
    whose account is closed, suspended or ended."""
    from core import barn_members
    from core.barn_scope import BARN_STAFF_ROLES
    from core.community_help import assigned_trainer_id
    from core.turnout_approvals import owner_side_recipients
    barn_id = horse.get("barn_id")
    if not isinstance(barn_id, str) or not barn_id:
        return {}
    staff = await barn_members.members(db, barn_id, BARN_STAFF_ROLES)
    trainer = await assigned_trainer_id(db, barn_id, horse)
    candidates = set(staff) | set(await owner_side_recipients(db, barn_id, horse)) | ({trainer} if trainer else set())
    people = await db.users.find({"id": {"$in": sorted(candidates)}}, {"_id": 0}).to_list(None) if candidates else []
    pool: Dict[str, str] = {}
    for person in people:
        basis = await _basis(db, horse, person, staff.get(person["id"]), trainer)
        if basis:
            pool[person["id"]] = basis
    return pool


async def require_in_pool(db, horse: Dict[str, Any], givers: List[str]) -> None:
    """Refuses a new order naming anyone who isn't in the horse's pool now. Its code tells the form the order was
    never made (create_medication_order checks this after a retry's lookup), so a held save is let go, not kept."""
    pool = await giver_pool(db, horse)
    if any(uid not in pool for uid in givers):
        raise HTTPException(422, {"code": NOT_LISTED_CODE, "message": NOT_A_GIVER})


async def offered(db, horse: Dict[str, Any]) -> List[Dict[str, Optional[str]]]:
    """The quick-entry form's choices: each person in the pool with their name and the role label they hold at the
    horse's barn (core/care_dose_list's, as a dose's giver is shown), by name. Nobody is chosen for the person."""
    from core import barn_members
    from core.care_dose_list import profile_type
    from core.tenancy import resolve_barn_id
    pool = await giver_pool(db, horse)
    if not pool:
        return []
    people = await db.users.find({"id": {"$in": sorted(pool)}},
                                 {"_id": 0, "id": 1, "full_name": 1, "display_name": 1, "role": 1, "barn_id": 1,
                                  "profile_type": 1}).to_list(None)
    rows = await barn_members.members(db, horse["barn_id"], barn_members.ANY_ROLE, only=sorted(pool))
    out = []
    for person in people:
        name = (person.get("display_name") or person.get("full_name") or "").strip()
        role = rows.get(person["id"])
        home = resolve_barn_id(person) == horse["barn_id"]
        out.append({"id": person["id"], "name": name or None,
                    "role": profile_type(str(role or "").strip().lower(), person.get("profile_type") if home else None)
                    if role else None})
    return sorted(out, key=lambda p: ((p["name"] or "").lower(), p["id"]))


async def check_at_recording(db, order: Dict[str, Any], person_id: Any) -> Optional[str]:
    """How a dose of ``order`` recorded for ``person_id`` meets C56, read now (``NAMED``, ``BY_ROLE`` or ``HELD``; see
    the module docstring); None with the switch off. Never refuses: a held dose is still recorded."""
    if not enabled() or not isinstance(person_id, str) or not person_id:
        return None
    row = await db.medications.find_one({"id": order.get("id"), "barn_id": order.get("barn_id")},
                                        {"_id": 0, "givers": 1, "horse_id": 1}) or {}
    horse = await db.horses.find_one({"id": row.get("horse_id") or order.get("horse_id")}, {"_id": 0})
    if not horse or not isinstance(horse.get("barn_id"), str) or not horse["barn_id"]:
        return HELD
    pool = await giver_pool(db, horse)
    basis = pool.get(person_id)
    givers = row.get("givers")
    if basis and isinstance(givers, list) and person_id in givers:
        return NAMED
    if basis in ROLE_BASES:
        return BY_ROLE
    if basis is None:
        # The pool's owner side is who hears about the horse; a guardian kept past a ward's 18th birthday isn't on that
        # list, so the owner-side rule itself decides for them.
        person = await db.users.find_one({"id": person_id}, {"_id": 0})
        if person and await _basis(db, horse, person, None, None) == "owner_side":
            return BY_ROLE
    return HELD


# On the hold of a dose recorded after its giver's access to the horse ended (queued_before_access_ended): such a
# dose never blocks another giver's dose for its slot, before or after its review (the Care and Safety lead, 27 Dec
# 2026). Staff only, as the whole hold is.
AFTER_ACCESS_ENDED = "recorded_after_access_ended"


def mark(doc: Dict[str, Any], verdict: Optional[str], after_access_ended: bool = False) -> None:
    """Writes the check's answer on a dose about to be stored; a held dose opens its review."""
    if not verdict:
        return
    doc["giver_check"] = verdict
    if verdict == HELD:
        doc["giver_hold"] = {"state": OPEN, "held_at": _now()}
        if after_access_ended:
            doc["giver_hold"][AFTER_ACCESS_ENDED] = True


def held_after_access_ended(row: Dict[str, Any]) -> bool:
    """A dose recorded after its giver's access to the horse ended: it holds no slot (mark)."""
    hold = row.get("giver_hold")
    return isinstance(hold, dict) and hold.get(AFTER_ACCESS_ENDED) is True


def _instant(value: Any, zoned: bool = False) -> Optional[datetime]:
    """An ISO time, a time with no zone read as UTC; with ``zoned`` such a time can't be read (a dose's own time keeps
    the zone it was written in: routes/care.py _med_instant)."""
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo:
        return moment
    return None if zoned else moment.replace(tzinfo=timezone.utc)


async def _access_ended_at(db, horse_id: str, user_id: str) -> Optional[datetime]:
    """When the server recorded the removal that fences this person from the horse now taking effect: the latest of
    their removals from it still in effect (the Care and Safety lead, 27 Dec 2026). One that was undone decides
    nothing, so a dose queued while they were back on the horse is held, never lost. None when a removal in effect
    has no time on record, or there is none (the fence's answer then stands)."""
    from core import horse_ledger_grants as hlg
    rows = await db[hlg.REMOVAL_COLLECTION].find(
        {"horse_id": horse_id, "target_user_id": user_id, "status": {"$in": list(hlg.FENCE_DATED)}},
        {"_id": 0, "status": 1, "effective_at": 1}).to_list(200)
    times = [_instant(r.get("effective_at")) if r.get("effective_at") else None
             for r in rows if r.get("status") != hlg.REMOVAL_UNDONE]
    return max(times) if times and all(times) else None


async def queued_before_access_ended(db, user: Dict[str, Any], sent: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """C56 with FD-27 and Q16 (the main lead and the Care and Safety lead, 27 Dec 2026): a dose queued before the
    person's access to the horse ended is recorded and held. Only a queued write (field_reliability.is_queued_write)
    counts, only when its queued time is before the time the server recorded for that access ending
    (``_access_ended_at``), and only when that queued time falls in the dose's own window, judged as C65 judges a
    queued write (care_instruction_reviews.COMPLETED_AT_GRACE before the dose's time, or later): a queued time is the
    device's word, so a dose given early, inside its window, is held, and, as in C65, a late one has no limit.
    Otherwise, with no such time on record, or with the switch off, the fence's 404 stands. Returns the order (id,
    horse_id, barn_id) to record it against, or None."""
    from core import field_reliability as fr
    from core.care_instruction_reviews import COMPLETED_AT_GRACE
    from core.horse_scope import fenced_horse_ids
    from core.tenancy import barn_filter
    if not enabled() or not fr.is_queued_write(sent):
        return None
    med = await db.medications.find_one(barn_filter(user, {"id": sent.get("medication_id")}),
                                        {"_id": 0, "id": 1, "horse_id": 1, "barn_id": 1})
    if not med or med.get("horse_id") not in await fenced_horse_ids(db, user, med.get("barn_id")):
        return None
    ended = await _access_ended_at(db, med["horse_id"], user["id"])
    queued, due = _instant(sent.get("queued_at"), zoned=True), _instant(sent.get("scheduled_time"), zoned=True)
    if not ended or not queued or queued >= ended:
        return None   # queued after the access ended, or no time (with its zone) to judge by
    if not due or due - queued > COMPLETED_AT_GRACE:   # two instants: no date is too early to subtract from
        return None   # queued before the dose's window opened, or a dose time whose zone can't be known
    return med


def for_reader(row: Dict[str, Any]) -> Dict[str, Any]:
    """A dose as a reader who isn't barn staff reads it: marked held (giver_check), never who reviewed it or when. The
    review is barn management's."""
    return {k: v for k, v in row.items() if k != "giver_hold"}


async def after_write(db, row: Dict[str, Any]) -> List[str]:
    """After a held dose is stored: one in-app notice for each person in barn management and each vet holding a grant
    on the horse (C57's held record). The dose stands whatever happens here: nothing is raised, and a retry tells
    whoever was missed and no one twice. Returns who was told. Nothing while the switch is off: a replay of a dose held
    while it was on tells no one of a review that now answers 404."""
    if (not enabled() or (row.get("giver_hold") or {}).get("state") != OPEN or row.get("giver_check") != HELD
            or row.get("status") == "voided"):   # a voided dose holds nothing to review (C59)
        return []
    try:
        return await _tell(db, row)
    except Exception:  # noqa: BLE001 - the dose is recorded; its review list still shows it
        _log.exception("care: held dose notices not sent for medication log %s", row.get("id"))
        return []


async def _tell(db, row: Dict[str, Any]) -> List[str]:
    from core import in_app_notices
    from core.account_memberships import without_terminated_principals
    from core.barn_members import member_ids
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    from core.care_dose_outcomes import _vets_with_a_grant   # C58's rule for "a vet holding a grant" on the horse
    from core.horse_ledger_grants import is_removed_custodian
    barn_id = row.get("barn_id")
    horse = await db.horses.find_one({"id": row.get("horse_id"), "barn_id": barn_id}, {"_id": 0}) or {}
    order = await db.medications.find_one({"id": row.get("medication_id"), "barn_id": barn_id},
                                          {"_id": 0, "name": 1}) or {}
    recorder = await db.users.find_one({"id": row.get("completed_by")}, {"_id": 0, "full_name": 1}) or {}
    told = set(await member_ids(db, barn_id, BARN_MANAGEMENT_ROLES))
    if horse.get("id"):
        told |= set(await _vets_with_a_grant(db, horse))
    told = {uid for uid in told if not (horse and is_removed_custodian({"id": uid}, horse))}
    told = set(await without_terminated_principals(db, sorted(told)))
    title = HELD_TITLE.format(medicine=str(order.get("name") or "a medication")[:80],
                              horse=str(horse.get("name") or "a horse")[:80])
    summary = HELD_SUMMARY.format(recorder=str(recorder.get("full_name") or "Barn staff")[:80])
    stamp = (row.get("giver_hold") or {}).get("held_at") or _now()
    written = []
    for uid in sorted(told):
        nid = f"{NOTICE_EVENT}:{row['id']}:{uid}"
        try:
            await in_app_notices.update_one(db, {"_id": nid}, {"$setOnInsert": {
                "id": nid, "user_id": uid, "event_id": row["id"], "event_type": NOTICE_EVENT,
                "category": NOTICE_CATEGORY, "barn_id": barn_id, "title": title[:200], "summary": summary[:200],
                "link": None, "subject_horse_ids": [horse["id"]] if horse.get("id") else [],
                "occurred_at": stamp, "read_at": None, "created_at": stamp}}, upsert=True)
            written.append(uid)
        except Exception:  # noqa: BLE001 - one lost notice never blocks the others
            _log.warning("care: held dose notice not written for %s", uid, exc_info=True)
    return written


async def held_doses(db, scope: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The barn's doses waiting for review, oldest first, each with its horse, medicine and who recorded it. A voided
    dose holds nothing to review (C59)."""
    rows = await db.medication_logs.find({**scope, "giver_hold.state": OPEN, "status": {"$ne": "voided"}}, {"_id": 0}) \
        .sort("giver_hold.held_at", 1).to_list(200)
    horses = {h["id"]: h.get("name") for h in await db.horses.find(
        {"id": {"$in": sorted({r.get("horse_id") for r in rows if r.get("horse_id")})}},
        {"_id": 0, "id": 1, "name": 1}).to_list(None)} if rows else {}
    orders = {m["id"]: m.get("name") for m in await db.medications.find(
        {"id": {"$in": sorted({r.get("medication_id") for r in rows if r.get("medication_id")})}},
        {"_id": 0, "id": 1, "name": 1}).to_list(None)} if rows else {}
    people = {u["id"]: u.get("full_name") for u in await db.users.find(
        {"id": {"$in": sorted({r.get("completed_by") for r in rows if r.get("completed_by")})}},
        {"_id": 0, "id": 1, "full_name": 1}).to_list(None)} if rows else {}
    return [{**r, "horse_name": horses.get(r.get("horse_id")), "medication_name": orders.get(r.get("medication_id")),
             "recorded_by_name": people.get(r.get("completed_by"))} for r in rows]


async def review(db, scope: Dict[str, Any], log_id: str, user: Dict[str, Any]) -> Dict[str, Any]:
    """Barn management closes a held dose's review. The dose itself is unchanged. Reviewing one already reviewed
    answers with that review."""
    from core import audit
    now = _now()
    done = await db.medication_logs.update_one(
        {**scope, "id": log_id, "giver_hold.state": OPEN, "status": {"$ne": "voided"}},
        {"$set": {"giver_hold.state": REVIEWED, "giver_hold.reviewed_by": user["id"],
                  "giver_hold.reviewed_at": now}})
    row = await db.medication_logs.find_one({**scope, "id": log_id}, {"_id": 0})
    hold = row.get("giver_hold") if row else None
    if not isinstance(hold, dict) or (row.get("status") == "voided" and hold.get("state") == OPEN):
        raise HTTPException(404, "Medication log not found")   # never held, or voided before anyone reviewed it
    if done.modified_count:
        await audit.record(action="medication_log.giver_hold_reviewed", user=user, barn_id=row.get("barn_id"),
                           resource_type="medication_log", resource_id=log_id,
                           metadata={"horse_id": row.get("horse_id"), "medication_id": row.get("medication_id"),
                                     "recorded_by": row.get("completed_by")})
    return row
