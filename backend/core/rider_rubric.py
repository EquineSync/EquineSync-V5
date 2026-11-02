"""The rider assessment rubric and each barn's rubric settings (FF-16-R008, slice 1).

Founder 2026-10-31T10:23Z (lead session): "rubric v2 approved". The approved spec is
TRAINING_RIDER_RUBRIC_DRAFT_2026-10-31_v2.md; the criteria below are its wording, one
list item per criterion. Levels and criteria are EquineSync's own. The frameworks named
in the spec are orientation only, and nothing here claims a level from those bodies.

* Seven disciplines, Levels 1 to 5. Eventing has no criteria grid of its own: Eventing
  level N needs Dressage, Jumping and Cross-country each achieved at N or above, plus the
  event-craft criteria.
* A barn may switch a discipline off (Eventing goes off with any of its phases), and may
  set its own jump and fence heights. Defaults 45/70/85/100 cm. The settings are versioned
  with their history, so an assessment can record the heights in force that day.
* A barn may name other staff trainers as assessors (``assessor_user_ids``, slice 2); see
  core/rider_assessments.py for who else may assess.

Behind ``TRAINING_FEATURES=assessments``. Recording assessments and who reads them are
later slices; nothing here scores a rider.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, List

from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.permissions import require_permission
from core.tenancy import resolve_barn_id

RUBRIC_VERSION = "rider-rubric-2026-10-31-v2"
SETTINGS = "rider_rubric_settings"
LEVELS = (1, 2, 3, 4, 5)
RATINGS = ("not_shown", "developing", "secure")
HEIGHTED = ("jumping", "cross_country")
DEFAULT_HEIGHTS = {2: 45, 3: 70, 4: 85, 5: 100}
HEIGHT_RANGE = (20, 200)  # cm
EVENTING_PHASES = ("dressage", "jumping", "cross_country")
HISTORY = 50
ASSESSORS_LIMIT = 50

H = "{height} cm"  # filled from the barn's heights for this discipline and level

DISCIPLINES: List[Dict[str, Any]] = [
    {"key": "flatwork", "label": "Flatwork", "levels": {
        1: ["Balanced position at walk", "Walk–halt–walk under control", "Steers simple figures",
            "Brief rising trot in an enclosed arena"],
        2: ["Mounts and dismounts unaided", "Correct diagonal on both reins", "20 m trot circles",
            "Transitions at a marker", "Short canter on a named lead"],
        3: ["Sitting trot", "Canter on both leads with correct transitions", "Changes of rein with change of diagonal",
            "Lengthens and shortens trot"],
        4: ["Leg-yield", "Simple changes", "Steady contact", "Rides an unfamiliar horse competently"],
        5: ["Lateral work", "Counter-canter", "Flying changes where trained", "Improves a horse's way of going"],
    }},
    {"key": "jumping", "label": "Jumping", "levels": {
        1: ["Two-point at walk and trot", "Trot poles straight", "Trot poles in rhythm"],
        2: [f"Small grid and cross-poles ({H})", "Stays straight", "Lands and rides away in balance"],
        3: [f"Small course in canter ({H})", "Keeps rhythm", "Correct leads", "Rides related distances"],
        4: [f"Course of {H}", "Adjusts stride", "Turns and fillers", "Recovers from a poor approach safely"],
        5: [f"Courses of {H} or more", "Jump-off turns", "Rides to improve a horse"],
    }},
    {"key": "horse_care", "label": "Horse care and handling", "levels": {
        1: ["Leads a quiet horse with supervision", "Basic grooming", "Names the main tack parts"],
        2: ["Tacks up and checks fit", "Picks out feet", "Ties up safely", "Reads a relaxed or worried horse"],
        3: ["Boots or bandages", "Rugs a horse", "Basic feeding principles", "Spots and reports lameness or discomfort"],
        4: ["Plans a daily routine", "Recognises and reports common health concerns", "Helps prepare for travel"],
        5: ["Manages care for several horses", "Judges fitness and condition", "Supervises others safely"],
    }},
    {"key": "dressage", "label": "Dressage", "levels": {
        1: ["Rides an Introductory-style walk–trot test from memory", "Halts square-ish at markers", "Round 20 m circles"],
        2: ["Rides a Training-level-style test", "Working gaits", "Canter on both leads", "Free walk on a long rein",
            "Consistent rhythm"],
        3: ["Rides a First-level-style test", "Lengthenings in trot and canter", "Leg-yield", "15 m and 10 m figures",
            "Steady contact"],
        4: ["Rides a Second-level-style test", "Shoulder-in and travers", "Simple changes", "Collected and medium gaits",
            "Counter-canter"],
        5: ["Rides a Third-level-style test or above", "Flying changes", "Half-pass", "Extensions",
            "A horse that is through and on the aids"],
    }},
    {"key": "cross_country", "label": "Cross-country", "levels": {
        1: ["Rides in the open at walk and trot in balance", "Up and down gentle slopes", "Steps over logs and ditches at walk"],
        2: [f"Trots and canters small logs and natural fences ({H})", "Water entry at walk and trot", "Keeps a safe pace"],
        3: [f"Course at a steady canter ({H}, Starter-like)", "Steps up and down", "Small ditches", "Water at canter",
            "Rides to a set speed"],
        4: [f"Course of {H} (Beginner Novice-like)", "Combinations", "Banks", "Corners at a low level",
            "Judged pace and reasonable time"],
        5: [f"Course of {H} (Novice/Training-like)", "Skinnies", "Angled questions", "Accurate minute-markers",
            "A horse kept confident"],
    }},
    {"key": "western", "label": "Western", "levels": {
        1: ["Neck reins at walk", "Correct Western position", "Walk–jog transitions", "Halts and stands quietly"],
        2: ["Jog and lope on both leads", "Simple lead change through the jog", "A basic horsemanship pattern",
            "Opens and closes a gate from the saddle"],
        3: ["Lope with a controlled speed change", "Backs straight", "Trail obstacles (bridge, back-through, side-pass)",
            "90-degree turns on the haunches"],
        4: ["Flying lead changes", "Beginner spins and rollbacks", "Balanced stops", "A reining pattern accurate at modest speed"],
        5: ["Spins with cadence (a full reining pattern element)", "Sliding stops (a full reining pattern element)",
            "Fast-to-slow circles (a full reining pattern element)", "Rundowns (a full reining pattern element)",
            "Explains the aids"],
    }},
    {"key": "eventing", "label": "Eventing", "requires": EVENTING_PHASES, "levels": {
        level: ["Walks and plans the course", "Warms up for each phase", "Checks tack and equipment between phases",
                "Follows the competition's safety and conduct rules", "Cares for the horse between and after phases"]
        for level in LEVELS
    }},
]
KEYS = tuple(d["key"] for d in DISCIPLINES)


def enabled() -> bool:
    from core import training_features
    return training_features.enabled(training_features.ASSESSMENTS)


def require_enabled() -> None:
    if not enabled():
        raise HTTPException(404, "Not found")


def _te():
    from core import training_events
    return training_events


def default_settings(barn_id: str) -> Dict[str, Any]:
    return {"barn_id": barn_id, "version": 0, "disciplines_off": [],
            "heights": {key: {str(level): cm for level, cm in DEFAULT_HEIGHTS.items()} for key in HEIGHTED},
            "assessor_user_ids": [], "history": []}


async def settings(db, barn_id: str) -> Dict[str, Any]:
    # One document per barn, keyed by the barn id itself: a racing first save collides.
    row = await db[SETTINGS].find_one({"_id": barn_id}, {"_id": 0})
    return row or default_settings(barn_id)


def _settings_view(row: Dict[str, Any]) -> Dict[str, Any]:
    view = {k: deepcopy(row.get(k)) for k in ("barn_id", "version", "disciplines_off", "heights", "history", "updated_at")}
    return {**view, "assessor_user_ids": list(row.get("assessor_user_ids") or [])}


def rubric(row: Dict[str, Any]) -> Dict[str, Any]:
    """The rubric as this barn uses it: its disciplines, and criteria with its heights."""
    off = set(row.get("disciplines_off") or [])
    out = []
    for discipline in DISCIPLINES:
        if discipline["key"] in off:
            continue
        heights = (row.get("heights") or {}).get(discipline["key"]) or {}
        levels = [{"level": level, "criteria": [{"index": i, "text": text.replace("{height}", str(heights.get(str(level), "")))}
                                                 for i, text in enumerate(criteria)],
                   **({"height_cm": heights[str(level)]} if str(level) in heights else {})}
                  for level, criteria in discipline["levels"].items()]
        out.append({"key": discipline["key"], "label": discipline["label"], "levels": levels,
                    **({"requires_achieved": list(discipline["requires"])} if discipline.get("requires") else {})})
    return {"rubric_version": RUBRIC_VERSION, "settings_version": row.get("version", 0), "ratings": list(RATINGS),
            "achieved_rule": "A skill is Achieved when it is rated Secure on one assessment. A level is Achieved when "
                             "every skill is Achieved.",
            "mastered_rule": "A skill is Mastered when it is rated Secure on two assessments on different days; two on "
                             "the same day count once. A level is Mastered when every skill is Mastered.",
            "height_rule": "Where the barn sets a height for a level, only assessments at the height it sets now count; "
                           "changing the height starts that level's skills over.",
            "eventing_rule": "Eventing level N needs Dressage, Jumping and Cross-country each Achieved (or Mastered) at "
                             "level N or above, plus the event-craft skills at level N.",
            "orientation_only": "Levels are EquineSync's own and are not the certifications of any riding body.",
            "disciplines": out}


def _clean(body: Dict[str, Any], current: Dict[str, Any]) -> Dict[str, Any]:
    unknown = set(body) - {"request_id", "version", "disciplines_off", "heights", "assessor_user_ids"}
    if unknown:
        raise HTTPException(422, f"Unknown rubric settings: {', '.join(sorted(unknown))}.")
    off = body.get("disciplines_off", current.get("disciplines_off") or [])
    if not isinstance(off, list) or any(k not in KEYS for k in off) or len(set(off)) != len(off):
        raise HTTPException(422, f"disciplines_off lists disciplines from: {', '.join(KEYS)}.")
    if "eventing" not in off and any(phase in off for phase in EVENTING_PHASES):
        raise HTTPException(422, "Eventing needs Dressage, Jumping and Cross-country; switch Eventing off with them.")
    heights = deepcopy(current.get("heights") or default_settings("")["heights"])
    given = body.get("heights")
    if given is not None:
        if not isinstance(given, dict) or set(given) - set(HEIGHTED):
            raise HTTPException(422, f"heights are set for {', '.join(HEIGHTED)} only.")
        for key, levels in given.items():
            if not isinstance(levels, dict) or set(levels) != {str(level) for level in DEFAULT_HEIGHTS}:
                raise HTTPException(422, f"heights.{key} gives a height for levels 2 to 5.")
            values = [levels[str(level)] for level in sorted(DEFAULT_HEIGHTS)]
            if any(type(v) is not int or not HEIGHT_RANGE[0] <= v <= HEIGHT_RANGE[1] for v in values):
                raise HTTPException(422, f"heights are whole centimetres from {HEIGHT_RANGE[0]} to {HEIGHT_RANGE[1]}.")
            if any(b <= a for a, b in zip(values, values[1:])):
                raise HTTPException(422, f"heights.{key} rise with each level.")
            heights[key] = {str(level): levels[str(level)] for level in sorted(DEFAULT_HEIGHTS)}
    assessors = body.get("assessor_user_ids", current.get("assessor_user_ids") or [])
    if (not isinstance(assessors, list) or len(assessors) > ASSESSORS_LIMIT or len(set(map(str, assessors))) != len(assessors)
            or any(not isinstance(a, str) or not a or len(a) > 100 for a in assessors)):
        raise HTTPException(422, f"assessor_user_ids lists up to {ASSESSORS_LIMIT} different staff trainers.")
    return {"disciplines_off": sorted(off, key=KEYS.index), "heights": heights, "assessor_user_ids": sorted(assessors)}


async def _require_staff_trainers(db, barn_id: str, user_ids: List[str]) -> None:
    """A named assessor is a current trainer in this barn: by their home barn, or through an active
    membership here (FD-50, a trainer who works in several barns). Anyone else (a delegate, a groom,
    a parent, an ended account, a platform admin) is refused: the same test rider_assessments._basis
    makes when they assess."""
    from core.active_barn import apply_active_barn
    from core.permissions import can, is_platform_admin
    missing = []
    for uid in user_ids:
        person = await db.users.find_one({"id": uid}, {"_id": 0})
        if (not person or person.get("disabled")
                or str(person.get("account_status") or "active").lower() in {"deleted", "disabled", "suspended"}):
            missing.append(uid)
            continue
        person["barn_id"] = resolve_barn_id(person)  # as get_current_user does: a legacy record's barn is the primary
        try:
            await apply_active_barn(db, person, barn_id)  # their role here: home, or this barn's membership
        except HTTPException:
            missing.append(uid)
            continue
        if (person.get("barn_id") != barn_id or person.get("role") != "trainer" or not can(person, "training:write")
                or is_platform_admin(person)):
            missing.append(uid)
    if missing:
        raise HTTPException(422, f"Only this barn's current trainers are named as assessors: {', '.join(sorted(missing))}.")


async def update_settings(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    """Change a barn's disciplines or heights: barn management only, versioned, one request id once."""
    te = _te()
    require_permission(user, "barn:manage")
    barn_id = resolve_barn_id(user)
    request_id = te.request_id_of(body.get("request_id"))
    version = te._version(body)
    body_hash = te._digest(["settings", body])
    current = await settings(db, barn_id)
    if te._logged(current, request_id, body_hash):
        return _settings_view(current)
    if version != current.get("version", 0):
        raise te._changed("rubric_settings_changed", "The rubric settings changed. Review the current settings.", _settings_view(current))
    fields = _clean(body, current)
    if fields == {"disciplines_off": current.get("disciplines_off") or [], "heights": current.get("heights"),
                  "assessor_user_ids": sorted(current.get("assessor_user_ids") or [])}:
        raise te._changed("no_change", "Those are the current settings.")
    # Only names being added are checked: one who has since left keeps no authority (rider_assessments
    # checks the assessor's own role), and must not block unrelated changes until removed.
    added = set(fields["assessor_user_ids"]) - set(current.get("assessor_user_ids") or [])
    await _require_staff_trainers(db, barn_id, sorted(added))
    now = te._now()
    # The settings this save replaces, and who replaced them when (the last 50 are kept).
    earlier = {"version": current.get("version", 0), "disciplines_off": current.get("disciplines_off") or [],
               "heights": current.get("heights"), "assessor_user_ids": current.get("assessor_user_ids") or [],
               "until": now, "ended_by_user_id": user.get("id")}
    change = {"$set": {**fields, "barn_id": barn_id, "updated_at": now, "updated_by_user_id": user.get("id")},
              "$inc": {"version": 1},
              "$push": {"history": {"$each": [earlier], "$slice": -HISTORY},
                        **te._push_log(te._log_entry(request_id, "settings", user, body_hash))}}
    key = {"_id": barn_id, "version": {"$exists": False}} if version == 0 else {"_id": barn_id, "version": version}
    try:
        updated = await db[SETTINGS].find_one_and_update(key, change, upsert=version == 0, projection={"_id": 0},
                                                         return_document=ReturnDocument.AFTER)
    except DuplicateKeyError:  # another first save won
        updated = None
    if not updated:
        latest = await settings(db, barn_id)
        if te._logged(latest, request_id, body_hash):  # the same request, applied by a retry that won
            return _settings_view(latest)
        raise te._changed("rubric_settings_changed", "The rubric settings changed. Review the current settings.")
    return _settings_view(updated)


async def read(db, user) -> Dict[str, Any]:
    """The rubric for those who may assess or run the barn. Not training:read: parents and
    owners hold that. What families see is a later slice."""
    from core.permissions import can
    if not (can(user, "training:write") or can(user, "barn:manage")):
        raise HTTPException(403, "The rubric is for the barn's trainers and management.")
    return rubric(await settings(db, resolve_barn_id(user)))


async def read_settings(db, user) -> Dict[str, Any]:
    require_permission(user, "barn:manage")
    return _settings_view(await settings(db, resolve_barn_id(user)))

