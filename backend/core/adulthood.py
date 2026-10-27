"""Adulthood transition (FF-04-R013).

Founder decisions, 27 Oct 2026:
- Under the age of majority a person is a minor unless verified authority says
  otherwise. Reaching it opens a transition case with notices 30, 15 and 3
  days before; the identity stays the same, and guardian access ends unless a
  continuing basis exists (IDENTITY-FD-010, adopted with additions).
- A guardian may opt in before the birthday to stay on for the rider's
  billing and/or horse care. It takes effect at adulthood and the adult rider
  can end it at any time.
- At adulthood the SafeSport communication restrictions lift: a guardian is no
  longer required for electronic communication between trainer and rider.
  That follows from the stored status becoming adult (the minor messaging
  rules read it); this module does not touch the messaging code.
- Stop-contact requests a guardian made on the minor's behalf end at
  adulthood; the rider is told which ended and can make their own.

Why a case and not a recompute: `minor_status_for_student` keeps the stricter of
the stored status and the birthdate, so a status stored at 15 never relaxes on
its own. Completing the case is the one controlled place where the stored
status becomes adult, with history.

Thresholds are versioned per jurisdiction and never one global truth; until
legal input names any jurisdiction, every case uses the default and records
the version it used.

Behind ``IDENTITY_FEATURES=adulthood_transition``. While it is off nothing here
runs and the older lazy release in core/minor_safety.py is unchanged.
"""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from core.minor_safety import (
    CONSENT_GRANTED,
    GUARDIAN_LINK_ACTIVE,
    GUARDIAN_LINK_COLLECTION,
    GUARDIAN_LINK_REVOKED,
    GUARDIAN_WORKFLOW_CONSENT_COLLECTION,
    MINOR_STATUS_ADULT,
    STUDENT_PROFILE_COLLECTION,
)

ENV_VAR = "IDENTITY_FEATURES"
FEATURE = "adulthood_transition"
COLLECTION = "adulthood_transitions"
RESTRICTIONS = "minor_contact_restrictions"

# Versioned, per jurisdiction. Legal input will add entries; none is guessed.
THRESHOLDS: Dict[str, Any] = {"version": "majority-2026-10-27-v1", "default_age": 18, "by_jurisdiction": {}}
NOTICE_DAYS: Tuple[int, ...] = (30, 15, 3)
WINDOW_DAYS = max(NOTICE_DAYS)
_indexed = False

# A guardian link that continues past adulthood leaves "active": every existing
# guardian check (visibility, messaging, consents) reads "active" only, so a
# continuing link grants none of those. What continues is named on the link and
# carried by its own records: horse care by horses.guardian_user_ids, billing by
# the guardian's existing billing_responsibilities rows (Finance-owned; listed
# on the case for review, never ended here).
LINK_CONTINUING = "continuing"

SCHEDULED = "scheduled"
COMPLETED = "completed"
ENDED_AT_ADULTHOOD = "ended_at_adulthood"
CONTINUATION_ENDED = "continuation_ended_by_rider"


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def today_utc() -> date:
    return datetime.now(timezone.utc).date()


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _birthdate(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def majority_age(jurisdiction: Optional[str] = None) -> Tuple[int, str]:
    by = THRESHOLDS["by_jurisdiction"]
    key = (jurisdiction or "").strip().upper()
    return int(by.get(key, THRESHOLDS["default_age"])), THRESHOLDS["version"]


def adult_on(born: date, age: int) -> date:
    """The first day the person is ``age``; a 29 February birthday counts
    from 1 March in a common year, as minor_status_from_birthdate does."""
    try:
        return born.replace(year=born.year + age)
    except ValueError:
        return date(born.year + age, 3, 1)


def case_view(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    return None if row is None else {k: v for k, v in row.items() if k != "_id"}


async def _active_links(db, profile_id: str) -> List[Dict[str, Any]]:
    return await db[GUARDIAN_LINK_COLLECTION].find(
        {"student_profile_id": profile_id, "status": GUARDIAN_LINK_ACTIVE}, {"_id": 0}).to_list(50)


async def _notify(db, user_id: Optional[str], *, case_id: str, event_type: str, title: str, summary: str) -> None:
    if not user_id:
        return
    now = _iso_now()
    await db.notifications.insert_one({
        "id": str(uuid.uuid4()), "user_id": user_id, "event_id": case_id, "event_type": event_type,
        "category": "adulthood_transition", "title": title, "summary": summary, "task_id": None,
        "subject_horse_ids": [], "occurred_at": now, "read_at": None, "created_at": now,
    })


async def open_case(db, profile: Dict[str, Any], *, today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """The case for this profile, created if its adulthood falls within the
    notice window (or has passed). None without a usable birthdate."""
    today = today or today_utc()
    born = _birthdate(profile.get("birthdate"))
    if not born or born > today:
        return None
    age, version = majority_age(profile.get("jurisdiction"))
    on = adult_on(born, age)
    if (on - today).days > WINDOW_DAYS:
        return None
    pid = profile["id"]
    existing = await db[COLLECTION].find_one({"student_profile_id": pid}, {"_id": 0})
    if existing:
        return existing
    row = {
        "id": f"adt_{uuid.uuid4().hex[:16]}", "student_profile_id": pid, "barn_id": profile.get("barn_id"),
        "linked_user_id": profile.get("linked_user_id"), "majority_age": age, "threshold_version": version,
        "adult_on": on.isoformat(), "status": SCHEDULED, "notices": {}, "continuations": {},
        "created_at": _iso_now(), "history": [{"action": "opened", "at": _iso_now()}],
    }
    await db[COLLECTION].update_one({"student_profile_id": pid}, {"$setOnInsert": row}, upsert=True)
    return await db[COLLECTION].find_one({"student_profile_id": pid}, {"_id": 0})


async def _send_due_notice(db, case: Dict[str, Any], *, today: date) -> Optional[int]:
    """At most one notice per sweep: the latest stage that is due and unsent.
    A case opened late skips the stages it missed rather than sending them all."""
    on = date.fromisoformat(case["adult_on"])
    left = (on - today).days
    if left <= 0:
        return None
    due = [d for d in NOTICE_DAYS if left <= d]
    if not due:
        return None
    stage = min(due)
    key = f"d{stage}"
    if (case.get("notices") or {}).get(key):
        return None
    claimed = await db[COLLECTION].update_one(
        {"id": case["id"], "status": SCHEDULED, f"notices.{key}": {"$exists": False}},
        {"$set": {f"notices.{key}": _iso_now()}})
    if claimed.modified_count != 1:
        return None
    summary = (f"This rider reaches adulthood on {case['adult_on']}. Guardian access then ends, except billing "
               "or horse care a guardian chooses to continue; the rider can end that at any time.")
    for link in await _active_links(db, case["student_profile_id"]):
        await _notify(db, link.get("guardian_user_id"), case_id=case["id"], event_type=f"adulthood_notice_{stage}",
                      title=f"Adulthood in {left} days", summary=summary)
    await _notify(db, case.get("linked_user_id"), case_id=case["id"], event_type=f"adulthood_notice_{stage}",
                  title=f"Your account becomes an adult account in {left} days",
                  summary=f"On {case['adult_on']} your account becomes an adult account. Your guardian has been told too.")
    return stage


async def set_continuation(db, case: Dict[str, Any], link: Dict[str, Any], *, billing: bool, horse_care: bool,
                           actor_id: str) -> Dict[str, Any]:
    if case.get("status") != SCHEDULED:
        raise ValueError("closed")
    choice = {"billing": bool(billing), "horse_care": bool(horse_care), "guardian_user_id": link["guardian_user_id"],
              "chosen_by": actor_id, "chosen_at": _iso_now()}
    await db[COLLECTION].update_one(
        {"id": case["id"], "status": SCHEDULED},
        {"$set": {f"continuations.{link['id']}": choice},
         "$push": {"history": {"action": "continuation_set", "at": choice["chosen_at"], "link_id": link["id"],
                               "billing": choice["billing"], "horse_care": choice["horse_care"]}}})
    return case_view(await db[COLLECTION].find_one({"id": case["id"]}, {"_id": 0}))


async def _pull_horse_guardian(db, owner_user_id: Optional[str], guardian_user_id: str) -> int:
    if not owner_user_id:
        return 0
    result = await db.horses.update_many(
        {"owner_id": owner_user_id, "guardian_user_ids": guardian_user_id},
        {"$pull": {"guardian_user_ids": guardian_user_id}})
    await db.horses.update_many(
        {"owner_id": owner_user_id, "guardian_user_id": guardian_user_id}, {"$set": {"guardian_user_id": None}})
    return result.modified_count


async def _end_link(db, link: Dict[str, Any], *, reason: str, now: str) -> None:
    await db[GUARDIAN_LINK_COLLECTION].update_one(
        {"id": link["id"], "status": {"$in": [GUARDIAN_LINK_ACTIVE, LINK_CONTINUING]}},
        {"$set": {"status": GUARDIAN_LINK_REVOKED, "revoked_at": now, "revoked_reason": reason, "updated_at": now},
         "$inc": {"version": 1}})
    await db[GUARDIAN_WORKFLOW_CONSENT_COLLECTION].update_many(
        {"student_profile_id": link["student_profile_id"], "guardian_user_id": link.get("guardian_user_id"),
         "status": CONSENT_GRANTED},
        {"$set": {"status": "revoked", "revoked_at": now, "updated_at": now}, "$inc": {"version": 1}})


async def complete(db, case: Dict[str, Any], *, today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    today = today or today_utc()
    if case.get("status") != SCHEDULED or date.fromisoformat(case["adult_on"]) > today:
        return None
    claimed = await db[COLLECTION].update_one({"id": case["id"], "status": SCHEDULED},
                                              {"$set": {"status": "completing", "completing_at": _iso_now()}})
    if claimed.modified_count != 1:
        return None
    now, pid, linked = _iso_now(), case["student_profile_id"], case.get("linked_user_id")
    source = {"minor_status": MINOR_STATUS_ADULT, "minor_status_source": "adulthood_transition",
              "adult_since": case["adult_on"], "updated_at": now}
    await db[STUDENT_PROFILE_COLLECTION].update_one(
        {"id": pid}, {"$set": source, "$push": {"status_history": {"minor_status": MINOR_STATUS_ADULT, "at": now,
                                                                   "reason": "adulthood_transition",
                                                                   "case_id": case["id"]}}})
    if linked:
        await db.users.update_one({"id": linked}, {"$set": {"minor_status": MINOR_STATUS_ADULT, "adult_since": case["adult_on"]}})
    await db.riders.update_many({"student_profile_id": pid}, {"$set": {"minor_status": MINOR_STATUS_ADULT}})

    continuations = case.get("continuations") or {}
    kept, ended = [], []
    for link in await _active_links(db, pid):
        choice = continuations.get(link["id"]) or {}
        if not choice.get("horse_care"):
            await _pull_horse_guardian(db, linked, link.get("guardian_user_id"))
        if choice.get("billing") or choice.get("horse_care"):
            await db[GUARDIAN_LINK_COLLECTION].update_one(
                {"id": link["id"], "status": GUARDIAN_LINK_ACTIVE},
                {"$set": {"status": LINK_CONTINUING, "authority_scopes": [],
                          "continuation": {"billing": bool(choice.get("billing")),
                                           "horse_care": bool(choice.get("horse_care")),
                                           "since": case["adult_on"], "case_id": case["id"]},
                          "updated_at": now},
                 "$inc": {"version": 1}})
            await db[GUARDIAN_WORKFLOW_CONSENT_COLLECTION].update_many(
                {"student_profile_id": pid, "guardian_user_id": link.get("guardian_user_id"), "status": CONSENT_GRANTED},
                {"$set": {"status": "revoked", "revoked_at": now, "updated_at": now}, "$inc": {"version": 1}})
            kept.append(link["id"])
        else:
            await _end_link(db, link, reason="minor_reached_18", now=now)
            ended.append(link["id"])
    guardian_ids = [link.get("guardian_user_id") for link in await db[GUARDIAN_LINK_COLLECTION].find(
        {"student_profile_id": pid}, {"_id": 0, "guardian_user_id": 1}).to_list(50)]
    rider_ids = [r["id"] for r in await db.riders.find({"student_profile_id": pid}, {"_id": 0, "id": 1}).to_list(20)]
    payer_rows = await db.billing_responsibilities.find(
        {"payer_user_id": {"$in": [g for g in guardian_ids if g]},
         "$or": [{"student_profile_id": pid}, {"rider_id": {"$in": rider_ids}}]},
        {"_id": 0, "id": 1}).to_list(100)

    restrictions = await db[RESTRICTIONS].find({"student_profile_id": pid, "status": "active"},
                                               {"_id": 0, "id": 1, "adult_user_id": 1}).to_list(200)
    if restrictions:
        await db[RESTRICTIONS].update_many(
            {"student_profile_id": pid, "status": "active"},
            {"$set": {"status": ENDED_AT_ADULTHOOD, "ended_at": now, "ended_reason": "rider_reached_adulthood"}})
    names = []
    for row in restrictions:
        person = await db.users.find_one({"id": row.get("adult_user_id")}, {"_id": 0, "full_name": 1})
        names.append((person or {}).get("full_name") or "a contact")
    if restrictions:
        await _notify(db, linked, case_id=case["id"], event_type="adulthood_restrictions_ended",
                      title="Contact limits your guardian set have ended",
                      summary=("These ended when you became an adult: " + ", ".join(names)
                               + ". You can set your own limit on any of them in your messaging settings."))
    await _notify(db, linked, case_id=case["id"], event_type="adulthood_completed",
                  title="Your account is now an adult account",
                  summary=("Messages no longer copy a guardian. A guardian who chose to continue for billing or horse "
                           "care stays on for that only, and you can end it at any time."))
    for link_id, choice in continuations.items():
        if link_id in kept:
            await _notify(db, choice.get("guardian_user_id"), case_id=case["id"], event_type="adulthood_completed",
                          title="Your continued access has started",
                          summary="You stay on for the rider's billing and/or horse care until the rider ends it.")
    outcome = {"kept_link_ids": kept, "ended_link_ids": ended,
               "ended_restriction_ids": [r["id"] for r in restrictions],
               "billing_responsibility_ids_for_review": [r["id"] for r in payer_rows]}
    await db[COLLECTION].update_one(
        {"id": case["id"]},
        {"$set": {"status": COMPLETED, "completed_at": now, "outcome": outcome},
         "$push": {"history": {"action": "completed", "at": now, **outcome}}})
    return outcome


async def end_continuation(db, link: Dict[str, Any], *, actor_id: str) -> None:
    """The adult rider ends a guardian's continued access."""
    now = _iso_now()
    case = await db[COLLECTION].find_one({"student_profile_id": link["student_profile_id"]}, {"_id": 0})
    await _pull_horse_guardian(db, (case or {}).get("linked_user_id") or actor_id, link.get("guardian_user_id"))
    await _end_link(db, link, reason=CONTINUATION_ENDED, now=now)
    await _notify(db, link.get("guardian_user_id"), case_id=(case or {}).get("id") or link["id"],
                  event_type="adulthood_continuation_ended", title="Your continued access has ended",
                  summary="The rider has ended your access for billing and horse care.")


async def sweep(db, *, today: Optional[date] = None) -> Dict[str, int]:
    """Open cases inside the window, send due notices, complete due cases."""
    global _indexed
    counts = {"opened": 0, "notices": 0, "completed": 0}
    if not enabled():
        return counts
    if not _indexed:
        await ensure_indexes(db)
        _indexed = True
    today = today or today_utc()
    latest_birthdate = adult_on(today, -THRESHOLDS["default_age"]) + timedelta(days=WINDOW_DAYS)
    profiles = await db[STUDENT_PROFILE_COLLECTION].find(
        {"birthdate": {"$exists": True, "$ne": None, "$lte": latest_birthdate.isoformat()},
         "minor_status": {"$ne": MINOR_STATUS_ADULT}},
        {"_id": 0}).to_list(2000)
    for profile in profiles:
        had = await db[COLLECTION].count_documents({"student_profile_id": profile["id"]})
        case = await open_case(db, profile, today=today)
        if not case:
            continue
        counts["opened"] += 0 if had else 1
        if case.get("status") != SCHEDULED:
            continue
        if await _send_due_notice(db, case, today=today):
            counts["notices"] += 1
        if await complete(db, case, today=today) is not None:
            counts["completed"] += 1
    return counts


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index("student_profile_id", unique=True, name="adt_profile_unique")
    await db[COLLECTION].create_index([("status", 1), ("adult_on", 1)], name="adt_status_due")
