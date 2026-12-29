"""FF-16-R001: a rider's profile and context, read-only.

Behind ``TRAINING_FEATURES=practice``. One read, two audiences:

* administrators, barn owners, barn managers and trainers for a rider in their barn.
  Only admins, barn managers and trainers see the date of birth and the guardians.
* a family member for a rider they may act for under the lesson-workspace rule
  (core/own_lessons.visible_riders): their own record, a verified, consented guardian's
  ward, or an adult rider linked to their account. No horse ownership is needed.

It shows who the rider is (name and age band), how the reader relates to them,
their trainer, their lessons, the horses recorded on those lessons (names only), and
for staff the rider's current guardians. It never shows the date of birth to a family,
trainer notes, lesson prices or invoices, the emergency contact or medical details:
those keep their own screens and their own access. A minor's own login gets no
practice counts, the same rule the practice list keeps (FF-16-R007).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core.rider_access import RIDER_MANAGE_ROLES, RIDER_STAFF_ROLES
from core.tenancy import barn_filter

RECENT_DAYS = 90
# The roles that read guardian links (routes/student_guardians.py STUDENT_MANAGER_ROLES).
GUARDIAN_READERS = frozenset({"admin", "barn_manager", "trainer"})
NOT_RIDDEN = frozenset({"no_show", "late_cancel"})


def _active_person(row) -> bool:
    """The same account checks as billing_responsibility.member_in_context."""
    # A found row counts as present even when it records none of these fields (absent means active):
    # ``bool(row)`` would wrongly fail an empty projection such as ``{}``.
    return row is not None and not row.get("disabled") and (row.get("account_status") or "active") == "active" \
        and (row.get("status") or "active") not in {"deleted", "suspended", "disabled", "inactive"}
LESSON_LIMIT = 300
NOT_INCLUDED = [
    "Trainer notes and lesson notes",
    "Lesson prices, packages and invoices",
    "Emergency contact and medical details",
]


def _instant(value: Any, zone) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=zone)  # a naive time is barn-local


def _live(row: Dict[str, Any]) -> bool:
    return not (row.get("deleted_at") or row.get("cancelled") or row.get("status") == "cancelled"
                or row.get("attendance") in NOT_RIDDEN)


def _ridden_horse(row: Dict[str, Any]):
    """The horse the rider was on: the recorded actual horse, else the substitute, else the planned one."""
    actual = row.get("actual_horse_id")
    if actual:
        named = {row.get("horse_id"): row.get("horse_name"), row.get("substitute_horse_id"): row.get("substitute_horse_name")}
        return actual, named.get(actual)  # a horse not named on the lesson stays unnamed here
    if row.get("substitute_horse_id"):
        return row["substitute_horse_id"], row.get("substitute_horse_name")
    return row.get("horse_id"), row.get("horse_name")


async def _reader_rider(db, user, rider_id: str, *, staff_roles=RIDER_STAFF_ROLES):
    """Resolve the rider or return 404. Lesson actions recognize all staff for their direct-booking refusal."""
    from core import practice_assignments as practice
    from core.own_lessons import visible_riders
    if not isinstance(rider_id, str) or not rider_id or len(rider_id) > 100:
        raise HTTPException(404, "Rider not found")
    if user.get("role") in staff_roles:
        from core import student_reach
        rider = await db.riders.find_one(barn_filter(user, {"id": rider_id}), {"_id": 0})
        if not rider or rider.get("deleted_at"):
            raise HTTPException(404, "Rider not found")
        # A rider whose student is withheld from this person reads as missing (db may be a snapshot session's store).
        await student_reach.refuse_rider(db, user, rider, missing="Rider not found", unread=student_reach.RIDER_UNREAD)
        return rider, "staff"
    try:
        visible = await visible_riders(db, user)
    except HTTPException as error:
        if error.status_code == 503:  # it couldn't be checked, which isn't "not found"
            raise
        raise HTTPException(404, "Rider not found") from None
    rider = next((r for r in visible if r.get("id") == rider_id), None)
    if not rider:
        raise HTTPException(404, "Rider not found")
    if await _own_profile(db, user, rider):
        return rider, "self"
    if await practice._is_minor(db, user, rider):
        # A minor is reached only through a verified, consented guardian link, never an
        # account link, even when the rider record's own label wrongly says adult.
        if await _verified_guardian(db, user, rider):
            return rider, "guardian"
        raise HTTPException(404, "Rider not found")
    if rider.get("account_user_id") == user.get("id"):
        return rider, "account_holder"
    # An adult rider's guardian goes on until the rider has taken over the billing (core.rider_billing).
    if await _verified_guardian(db, user, rider):
        return rider, "guardian"
    raise HTTPException(404, "Rider not found")


async def _own_profile(db, user, rider) -> bool:
    sid = str(rider.get("student_profile_id") or "")
    if not sid:
        return False
    if str(user.get("student_profile_id") or "") == sid:
        return True
    return bool(await db.student_profiles.find_one(barn_filter(user, {"id": sid, "linked_user_id": user.get("id")}), {"_id": 0, "id": 1}))


async def _verified_guardian(db, user, rider) -> bool:
    """The reader's guardian link to this rider passes the lesson workspace's own rule."""
    from core import rider_billing
    from core.minor_safety import (AUTHORITY_SCOPE_LESSON_PARTICIPATION, WORKFLOW_LESSON_READY, _link_failure_reason,
                                   load_verified_guardian_linked_students)
    from core.tenancy import resolve_barn_id
    sid, barn = rider.get("student_profile_id"), resolve_barn_id(user)
    now = datetime.now(timezone.utc)
    for pair in await load_verified_guardian_linked_students(db, barn_id=barn, guardian_user_id=user.get("id")):
        student, link = pair["student"], pair["guardian_link"]
        if (sid and student.get("id") == sid and not student.get("deleted_at")
                and student.get("status") not in {"deleted", "inactive", "archived"}
                and link.get("consent_status") == "granted"
                and not _link_failure_reason(link, student=student, barn_id=barn, workflow=WORKFLOW_LESSON_READY,
                                             required_scope=AUTHORITY_SCOPE_LESSON_PARTICIPATION, as_of=now)
                and await rider_billing.guardian_keeps(db, barn, student, user.get("id"))):
            return True
    return False


async def _guardians(db, rider: Dict[str, Any], student: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Current guardians under the central link rule: barn-proven, active, unexpired, not suspended or disputed. An adult
    rider's guardian is listed until the rider has taken over the billing and that guardian pays nothing for them."""
    from core import rider_billing
    from core.minor_safety import _link_failure_reason, load_guardian_minor_authority_rows
    sid = rider.get("student_profile_id")
    if not sid:
        return []
    links, _ = await load_guardian_minor_authority_rows(db, barn_id=rider["barn_id"], student_profile_ids=[sid], workflow="")
    now = datetime.now(timezone.utc)
    current = [l for l in links if not _link_failure_reason(l, student=student, barn_id=rider["barn_id"], workflow="",
                                                            required_scope="", as_of=now)]
    ids = sorted({str(l["guardian_user_id"]) for l in current})
    users = {u["id"]: u for u in await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "account_status": 1, "status": 1, "disabled": 1}).to_list(50)}
    out = []
    for link in sorted(current, key=lambda l: str(l.get("id") or "")):
        person = users.get(str(link["guardian_user_id"]))
        if not _active_person(person) or not await rider_billing.guardian_keeps(db, rider["barn_id"], student or {}, person["id"]):
            continue
        scopes = link.get("authority_scopes")
        out.append({"name": person.get("full_name"), "consent": link.get("consent_status") or "unknown",
                    "scopes": sorted(str(x) for x in scopes) if isinstance(scopes, list) else []})
    return out


async def profile(db, user, rider_id: str) -> Dict[str, Any]:
    from core import barn_clock
    from core import practice_assignments as practice
    from core import training_event_guardians as guardians
    rider, relation = await _reader_rider(db, user, rider_id, staff_roles=RIDER_MANAGE_ROLES)
    staff = relation == "staff"
    zone = await barn_clock.barn_zone(db, rider["barn_id"])
    now = datetime.now(timezone.utc)
    student = await guardians.student_for_rider(db, user, rider)
    age_band = guardians.band(student)

    trainer = None
    if rider.get("trainer_id"):
        from core.barn_members import ANY_ROLE, member_rows
        rows = await member_rows(db, rider["barn_id"], ANY_ROLE, [rider["trainer_id"]], {"_id": 0, "full_name": 1, "account_status": 1, "status": 1, "disabled": 1})
        trainer = {"name": rows[0].get("full_name")} if rows and _active_person(rows[0]) else None

    # From the day before the recent window: ISO date prefixes order correctly whatever the time suffix.
    since = (now.astimezone(zone) - timedelta(days=RECENT_DAYS + 1)).date().isoformat()
    rows = await db.lessons.find({"barn_id": rider["barn_id"], "start_time": {"$gte": since},
                                  "$or": [{"rider_id": rider["id"]}, {"substitute_rider_id": rider["id"]}]},
                                 {"_id": 0}).sort([("start_time", 1), ("id", 1)]).to_list(LESSON_LIMIT)
    truncated = len(rows) >= LESSON_LIMIT
    # Only lessons this rider rides: a substitute rider takes the rider's place.
    rows = [r for r in rows if _live(r) and (r.get("substitute_rider_id") or r.get("rider_id")) == rider["id"]]
    timed = [(r, _instant(r.get("start_time"), zone)) for r in rows]
    upcoming = sorted([(r, t) for r, t in timed if t and t >= now and not r.get("completed")], key=lambda p: p[1])
    recent = [(r, t) for r, t in timed if t and now - timedelta(days=RECENT_DAYS) <= t < now]

    horses: Dict[str, Dict[str, Any]] = {}
    for r, t in upcoming + recent:
        hid, name = _ridden_horse(r)
        if not isinstance(hid, str) or not hid:
            continue
        entry = horses.setdefault(hid, {"id": hid, "name": name, "lessons": 0, "source": "recorded_lessons"})
        entry["name"] = entry["name"] or name
        entry["lessons"] += 1

    view: Dict[str, Any] = {
        "rider": {"id": rider["id"], "full_name": rider.get("full_name"), "age_band": age_band},
        "relationship": relation,
        "trainer": trainer,
        "lessons": {"upcoming": len(upcoming), "recent_days": RECENT_DAYS, "recent": len(recent),
                    "next_start_time": upcoming[0][1].isoformat() if upcoming else None,
                    "truncated": truncated},
        "horses": sorted(horses.values(), key=lambda h: (-h["lessons"], h["name"] or "", h["id"])),
        "barn_timezone": getattr(zone, "key", None),
        "horses_note": "Horses recorded on this rider's lessons in the last 90 days and ahead. Riding a horse is not owning it.",
        "not_included": NOT_INCLUDED,
    }
    if staff and user.get("role") in GUARDIAN_READERS:
        view["rider"].update({"birthdate": rider.get("birthdate"), "minor_status_recorded": rider.get("minor_status")})
        view["guardians"] = await _guardians(db, rider, student)
    if not (relation == "self" and await practice._is_minor(db, user, rider)):  # a minor's own login gets no practice detail
        active = await db[practice.ITEMS].count_documents({"barn_id": rider["barn_id"], "rider_id": rider["id"], "status": "active"})
        view["practice"] = {"active_items": active}
    return view
