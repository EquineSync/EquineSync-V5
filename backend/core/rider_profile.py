"""FF-16-R001: a rider's profile and context, read-only.

Behind ``TRAINING_FEATURES=practice``. One read, two audiences:

* barn staff (core/rider_access.py RIDER_STAFF_ROLES) for a rider in their barn;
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

from core.tenancy import barn_filter

RECENT_DAYS = 90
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
    return not (row.get("deleted_at") or row.get("cancelled") or row.get("status") == "cancelled")


async def _reader_rider(db, user, rider_id: str):
    """The rider and how the reader relates to them, or 404."""
    from core import rider_access
    from core import practice_assignments as practice
    from core.own_lessons import visible_riders
    if not isinstance(rider_id, str) or not rider_id or len(rider_id) > 100:
        raise HTTPException(404, "Rider not found")
    if rider_access.is_rider_staff(user):
        rider = await db.riders.find_one(barn_filter(user, {"id": rider_id}), {"_id": 0})
        if not rider or rider.get("deleted_at"):
            raise HTTPException(404, "Rider not found")
        return rider, "staff"
    rider = next((r for r in await visible_riders(db, user) if r.get("id") == rider_id), None)
    if not rider:
        raise HTTPException(404, "Rider not found")
    if await _own_profile(db, user, rider):
        return rider, "self"
    if rider.get("account_user_id") == user.get("id"):
        # An account link to a rider whose profile says minor is the minor themself:
        # the paying-account link never reaches a minor (core/rider_access.py).
        return rider, "self" if await practice._is_minor(db, user, rider) else "account_holder"
    return rider, "guardian"


async def _own_profile(db, user, rider) -> bool:
    sid = str(rider.get("student_profile_id") or "")
    if not sid:
        return False
    if str(user.get("student_profile_id") or "") == sid:
        return True
    return bool(await db.student_profiles.find_one(barn_filter(user, {"id": sid, "linked_user_id": user.get("id")}), {"_id": 0, "id": 1}))


async def _guardians(db, rider: Dict[str, Any]) -> List[Dict[str, Any]]:
    sid = rider.get("student_profile_id")
    if not sid:
        return []
    links = await db.guardian_links.find({"barn_id": rider["barn_id"], "student_profile_id": sid, "status": "active"},
                                         {"_id": 0}).sort("id", 1).to_list(20)
    ids = sorted({l.get("guardian_user_id") for l in links if l.get("guardian_user_id")})
    names = {u["id"]: u.get("full_name") for u in await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(20)}
    return [{"name": names.get(l.get("guardian_user_id")), "consent": l.get("consent_status") or "unknown",
             "scopes": sorted(l.get("authority_scopes") or [])} for l in links if l.get("guardian_user_id")]


async def profile(db, user, rider_id: str) -> Dict[str, Any]:
    from core import barn_clock
    from core import practice_assignments as practice
    from core import training_event_guardians as guardians
    rider, relation = await _reader_rider(db, user, rider_id)
    staff = relation == "staff"
    zone = await barn_clock.barn_zone(db, rider["barn_id"])
    now = datetime.now(timezone.utc)
    age_band = guardians.band(await guardians.student_for_rider(db, user, rider))

    trainer = None
    if rider.get("trainer_id"):
        row = await db.users.find_one({"id": rider["trainer_id"], "barn_id": rider["barn_id"]}, {"_id": 0, "full_name": 1})
        trainer = {"name": (row or {}).get("full_name")} if row else None

    rows = await db.lessons.find({"barn_id": rider["barn_id"], "$or": [{"rider_id": rider["id"]}, {"substitute_rider_id": rider["id"]}]},
                                 {"_id": 0}).sort([("start_time", -1), ("id", 1)]).to_list(LESSON_LIMIT)
    # Only lessons this rider rides: a substitute rider takes the rider's place.
    rows = [r for r in rows if _live(r) and (r.get("substitute_rider_id") or r.get("rider_id")) == rider["id"]]
    timed = [(r, _instant(r.get("start_time"), zone)) for r in rows]
    upcoming = sorted([(r, t) for r, t in timed if t and t >= now and not r.get("completed")], key=lambda p: p[1])
    recent = [(r, t) for r, t in timed if t and now - timedelta(days=RECENT_DAYS) <= t < now]

    horses: Dict[str, Dict[str, Any]] = {}
    for r, t in upcoming + recent:
        hid = r.get("substitute_horse_id") or r.get("horse_id")
        if not hid:
            continue
        name = r.get("substitute_horse_name") if r.get("substitute_horse_id") else r.get("horse_name")
        entry = horses.setdefault(hid, {"id": hid, "name": name, "lessons": 0, "source": "recorded_lessons"})
        entry["name"] = entry["name"] or name
        entry["lessons"] += 1

    view: Dict[str, Any] = {
        "rider": {"id": rider["id"], "full_name": rider.get("full_name"), "age_band": age_band},
        "relationship": relation,
        "trainer": trainer,
        "lessons": {"upcoming": len(upcoming), "recent_days": RECENT_DAYS, "recent": len(recent),
                    "next_start_time": upcoming[0][0].get("start_time") if upcoming else None,
                    "truncated": len(rows) >= LESSON_LIMIT},
        "horses": sorted(horses.values(), key=lambda h: (-h["lessons"], h["name"] or "", h["id"])),
        "horses_note": "Horses recorded on this rider's lessons in the last 90 days and ahead. Riding a horse is not owning it.",
        "not_included": NOT_INCLUDED,
    }
    if staff:
        view["rider"].update({"birthdate": rider.get("birthdate"), "minor_status_recorded": rider.get("minor_status")})
        view["guardians"] = await _guardians(db, rider) if age_band != "adult" else []
    if not (relation == "self" and age_band != "adult"):  # a minor's own login gets no practice detail
        active = await db[practice.ITEMS].count_documents({"barn_id": rider["barn_id"], "rider_id": rider["id"], "status": "active"})
        view["practice"] = {"active_items": active}
    return view
