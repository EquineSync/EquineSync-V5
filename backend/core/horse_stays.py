"""Arrival and departure of a horse at a barn (FF-12).

A horse's arrival at a barn, and later its departure, are each one case: a
checklist shared by four roles, the horse's owner, the barn's management, its
care staff and the horse's trainer. Every checklist item exists once. Each
role sees a projection of it (whether they see it and whether they can act on
it), so a person who holds two roles sees one item, not two, and no care
occurrence is ever copied (R001).

An arrival case has three stages: pre_arrival, arrival and days_1_5. A
departure case has three more: last_week, departure_day and after_departure.
Four roles across six stages gives the twenty-four projections.

* Pre-arrival (R002): each record the barn needs (identity, contacts, health
  documents, care instructions, planned space, belongings, agreement, billing)
  is an item with a responsible role and a status. Finishing them is readiness
  only. It is not arrival, care acceptance, occupancy or payment.
* Arrival (R003): the actual time, place, the person who received the horse,
  what they observed and the belongings that came with it. It can be recorded
  whatever readiness says, and it keeps the list of what was still open. It
  certifies nothing about the horse's health.
* Days 1 to 5 (R004): five daily reviews, with suggested dates counted from
  the barn-local date of the actual arrival. Each date can be moved. Days pass
  without completing anything: a review is done, or skipped with a reason.

Only the adopted Barn lifecycle V3.1 intake and movement clauses are encoded
(docs/HORSE_ARRIVAL_DEPARTURE.md). Older checklist detail with no adopted
source is not, and ``capabilities`` names what is unavailable and why (R011).

Every change names the version it was made against and a ``request_id``.
Repeating a request returns the recorded result; a change made against an
older version of the same item is refused with the item's current values,
never written over them (R010).
"""
from __future__ import annotations

import hashlib
import logging
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Set

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import barn_clock, barn_scope, hlc_features
from core.leasee_grants import is_assigned_trainer, is_owner_of

log = logging.getLogger(__name__)

COLLECTION = "horse_stays"
ARRIVAL, DEPARTURE = "arrival", "departure"
OPEN, CLOSED, CANCELLED = "open", "closed", "cancelled"

OWNER, MANAGEMENT, CARE_STAFF, TRAINER = "owner", "management", "care_staff", "trainer"
READS_ONLY = "reads_only"   # beside OWNER for a minor owner: not a role an item is ever assigned to
ROLES = (OWNER, MANAGEMENT, CARE_STAFF, TRAINER)
STAGES = {ARRIVAL: ("pre_arrival", "arrival", "days_1_5"),
          DEPARTURE: ("last_week", "departure_day", "after_departure")}
ALL_STAGES = STAGES[ARRIVAL] + STAGES[DEPARTURE]
CARE_STAFF_ROLES = frozenset({"groom", "working_student"})

_ALL = frozenset(ROLES)
_NOT_TRAINER = frozenset({OWNER, MANAGEMENT, CARE_STAFF})
_OWNER_AND_MANAGEMENT = frozenset({OWNER, MANAGEMENT})
DAY_KEYS = tuple(f"day_{n}" for n in range(1, 6))

# key, stage, title, responsible role, roles that see it. Sources: adopted
# Barn lifecycle V3.1, "Horse Intake, Occupancy, and Movement" steps 1 to 5.
ARRIVAL_ITEMS = (
    ("identity", "pre_arrival", "Horse identity confirmed against the horse record", MANAGEMENT, _ALL),
    ("contacts", "pre_arrival", "Owner and emergency contacts current", OWNER, _NOT_TRAINER),
    ("health_documents", "pre_arrival", "Current health documents provided", OWNER, _NOT_TRAINER),
    ("care_instructions", "pre_arrival", "Feeding, medication and restriction instructions provided", OWNER, _ALL),
    ("planned_space", "pre_arrival", "Space planned for the horse", MANAGEMENT, _ALL),
    ("belongings", "pre_arrival", "Belongings and equipment listed", OWNER, _NOT_TRAINER),
    ("agreement", "pre_arrival", "Boarding or program agreement on file", MANAGEMENT, _OWNER_AND_MANAGEMENT),
    ("billing", "pre_arrival", "Billing arrangement confirmed", MANAGEMENT, _OWNER_AND_MANAGEMENT),
    ("isolation", "arrival", "Isolation or quarantine decision recorded", MANAGEMENT, _ALL),
) + tuple((key, "days_1_5", f"Day {n} review", CARE_STAFF, _ALL) for n, key in enumerate(DAY_KEYS, 1))

PHYSICAL, TEMPORARY, SERVICE_ENDING = "physical_departure", "temporary_absence", "service_ending"
DEPARTURE_TYPES = (PHYSICAL, TEMPORARY, SERVICE_ENDING)
_CARE_TEAM = frozenset({OWNER, MANAGEMENT, CARE_STAFF})
_TRAINING = frozenset({TRAINER, OWNER, MANAGEMENT})
_SPACE = frozenset({MANAGEMENT, CARE_STAFF})

# key, stage, title, responsible role, roles that see it, departure types it applies to.
# Source: adopted Barn lifecycle V3.1 steps 7 and 8 (temporary departures;
# departure, transfer, access revocation, record handoff, financial
# reconciliation and space release).
DEPARTURE_ITEMS = (
    ("records_handoff", "last_week", "Records for the receiving party prepared", MANAGEMENT, _OWNER_AND_MANAGEMENT,
     (PHYSICAL, TEMPORARY, SERVICE_ENDING)),
    ("belongings_gathered", "last_week", "Belongings and equipment gathered", CARE_STAFF, _CARE_TEAM, (PHYSICAL, TEMPORARY)),
    ("care_handoff", "last_week", "Care instructions for the receiver prepared", CARE_STAFF, _ALL, (PHYSICAL, TEMPORARY)),
    ("training_handoff", "last_week", "Training handover noted", TRAINER, _TRAINING, (PHYSICAL, SERVICE_ENDING)),
    ("access_review", "last_week", "Access changes reviewed", MANAGEMENT, _OWNER_AND_MANAGEMENT, (PHYSICAL, SERVICE_ENDING)),
    ("financial_followup", "last_week", "Financial follow-up noted (nothing is settled here)", MANAGEMENT,
     _OWNER_AND_MANAGEMENT, (PHYSICAL, SERVICE_ENDING)),
    ("departure_confirmed", "departure_day", "Departure details confirmed with the owner", MANAGEMENT, _ALL,
     (PHYSICAL, TEMPORARY, SERVICE_ENDING)),
    ("space_released", "departure_day", "Space released", MANAGEMENT, _SPACE, (PHYSICAL,)),
    ("space_cleaned", "departure_day", "Space cleaned", CARE_STAFF, _SPACE, (PHYSICAL,)),
    ("space_ready", "departure_day", "Space ready for another horse", MANAGEMENT, _SPACE, (PHYSICAL,)),
    ("follow_up_reviewed", "after_departure", "Open follow-up reviewed", MANAGEMENT, _ALL,
     (PHYSICAL, TEMPORARY, SERVICE_ENDING)),
)
# A service ending is not the horse leaving (FF-46-R007, lead 22 Nov 2026): its words say what happens.
TYPE_TITLES = {SERVICE_ENDING: {"departure_confirmed": "Service end confirmed with the owner"}}
OPENED_TITLES = {PHYSICAL: "Departure planned for {horse}", TEMPORARY: "Temporary absence planned for {horse}",
                 SERVICE_ENDING: "Service ending planned for {horse}"}
NOT_APPLICABLE_REASONS = {TEMPORARY: "Not part of a temporary absence.",
                          SERVICE_ENDING: "Not part of a service ending: the horse stays."}
STILL_OPEN = "Barn management can finish or cancel the open departure; then plan the new one."
# With service_ending_links on, the owner side may also cancel a service ending someone else opened (lead, 22 Nov 2026).
STILL_OPEN_LINKED = ("Barn management can finish or cancel the open departure, and the owner can cancel a service "
                     "ending someone else opened; then plan the new one.")
NOT_PLANNER = "Only barn management or the owner can plan a departure."
NOT_PLANNER_LINKED = ("Only barn management or the owner can plan a departure, or, for a service ending, the trainer "
                      "whose own training ends.")
SERVICE_CARE = "Care, feeding and turnout at this barn continue; only the service ends."
# FF-46-R007 S2, behind HLC_FEATURES=service_ending_links: a service ending may name the engagement that ends, and
# the professional whose engagement it is may open it (lead, 22 Nov 2026). Only {kind, id} is kept.
LINKS_FEATURE = hlc_features.SERVICE_ENDING_LINKS
ENGAGEMENTS = {"training_enrollment": ("training_enrollments", "horse_id", "trainer_user_id"),
               "provider_service_plan": ("provider_service_plans", "subject_id", "offeror_id")}
# FF-46-R007 S3, with PROVIDER_FEATURES=service_ending_wrapup as well: the provider whose own plan ends may open the
# service ending linked to it, and reads only that case's fields about their service (lead, 22 Nov 2026). A provider
# holds no role here; PROVIDER only names the side that opened a case. No checklist item names a provider, so their
# read carries none, and the owner's and management's own items are not theirs to see (lead, 23 Nov 2026).
PROVIDER = "provider"
NO_WRAP_UP = "No wrap-up for this plan."
NOT_THEIRS = "Only the plan's own provider can read its wrap-up."
# Each space step waits for the one before it: a space is never reused dirty.
SPACE_ORDER = {"space_cleaned": "space_released", "space_ready": "space_cleaned"}
OBLIGATION_KINDS = {
    "records": _OWNER_AND_MANAGEMENT, "belongings": _CARE_TEAM, "notes": frozenset({MANAGEMENT, CARE_STAFF, TRAINER}),
    "access": _OWNER_AND_MANAGEMENT, "space": _SPACE, "financial": _OWNER_AND_MANAGEMENT,
}
MAX_OBLIGATIONS = 100
# A last-week item still open at departure becomes a follow-up obligation.
CARRIED_TO_OBLIGATION = {"records_handoff": "records", "belongings_gathered": "belongings",
                         "care_handoff": "notes", "training_handoff": "notes", "access_review": "access",
                         "financial_followup": "financial"}


STATUSES = ("open", "done", "needs_info", "not_applicable", "skipped")
SETTLED = ("done", "not_applicable", "skipped")
_REASONED = ("not_applicable", "skipped")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{6,128}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
REQUEST_LOG = 50
ITEM_HISTORY = 50
EARLIEST_ARRIVAL_DAYS = 366 * 5

# What the adopted source does not specify, so nothing here pretends to (R011).
UNAVAILABLE = (
    {"action": "quarantine_period", "reason": "Isolation or quarantine is recorded as a decision. Periods, tests and "
     "release rules have no adopted source, so none are set or tracked here."},
    {"action": "named_documents", "reason": "Health documents are recorded as provided or not. A list of required "
     "named documents (for example a particular test certificate) has no adopted source."},
    {"action": "fitness_certification", "reason": "Recording an arrival never certifies a horse's health or fitness."},
    {"action": "occupancy_and_billing", "reason": "Readiness and arrival do not start occupancy, care acceptance or "
     "charges. Those stay with the barn's existing stall, care and billing records."},
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime] = None) -> str:
    return (value or _now()).isoformat()


def _name(person: Optional[Dict[str, Any]]) -> Optional[str]:
    return (person or {}).get("full_name") or (person or {}).get("email")


def request_id_of(value: Any) -> str:
    if not isinstance(value, str) or not _REQUEST_ID.fullmatch(value):
        raise HTTPException(422, "A request_id of 6 to 128 letters, digits, '-' or '_' is required.")
    return value


def _date_of(value: Any, field: str) -> Optional[str]:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise HTTPException(422, f"{field} must be a date (YYYY-MM-DD).")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(422, f"{field} must be a real date.") from exc
    return value


def roles_for(user: Dict[str, Any], horse: Dict[str, Any], barn_id: str) -> Set[str]:
    """The roles this person holds for this horse at this barn, now."""
    roles: Set[str] = set()
    if is_owner_of(user, horse):
        roles.add(OWNER)
    if user.get("barn_id") == barn_id:
        if barn_scope.is_barn_management(user):
            roles.add(MANAGEMENT)
        if barn_scope.role_of(user) in CARE_STAFF_ROLES:
            roles.add(CARE_STAFF)
        if is_assigned_trainer(user, horse):
            roles.add(TRAINER)
    return roles


def _new_item(key, stage, title, responsible, visible) -> Dict[str, Any]:
    return {"key": key, "stage": stage, "title": title, "responsible_role": responsible,
            "visible_to": sorted(visible), "status": "open", "rev": 0, "reason": None, "note": None,
            "link": None, "suggested_date": None, "updated_at": None, "updated_by_user_id": None,
            "history": []}


def _departure_items(departure_type: str) -> List[Dict[str, Any]]:
    titles = TYPE_TITLES.get(departure_type, {})
    return [_new_item(key, stage, titles.get(key, title), responsible, visible)
            for key, stage, title, responsible, visible, types in DEPARTURE_ITEMS if departure_type in types]


def _not_applicable(case: Dict[str, Any], stage: str, roles: Set[str]) -> List[Dict[str, Any]]:
    """The departure items this kind of ending leaves out, in this stage, that this person would otherwise see. It is
    a list to read, not items: nothing in it can be ticked or completed (FF-46-AC007)."""
    kind = case.get("departure_type")
    if case["kind"] != DEPARTURE or kind not in NOT_APPLICABLE_REASONS:
        return []
    return [{"key": key, "title": title, "reason": NOT_APPLICABLE_REASONS[kind]}
            for key, item_stage, title, _responsible, visible, types in DEPARTURE_ITEMS
            if item_stage == stage and kind not in types and roles & visible]


def links_enabled(env=None) -> bool:
    return hlc_features.enabled(LINKS_FEATURE, env)


def _still_open() -> str:
    """Who can clear the way for a new departure, true of what is switched on."""
    return STILL_OPEN_LINKED if links_enabled() else STILL_OPEN


async def _engagement(db, raw: Any, horse: Dict[str, Any], barn_id: str):
    """The engagement a service ending ends, as ``({kind, id}, record)``, checked here against the record itself: it
    exists, names this horse and belongs to this barn. Nothing of the record is copied onto the case. Only called with
    service_ending_links on (the caller ignores the field otherwise)."""
    if raw is None:
        return None, None
    if not isinstance(raw, dict) or set(raw) != {"kind", "id"} or not isinstance(raw.get("kind"), str) \
            or raw["kind"] not in ENGAGEMENTS \
            or not isinstance(raw.get("id"), str) or not 1 <= len(raw["id"]) <= 120:
        raise HTTPException(422, "engagement is {kind, id}, kind training_enrollment or provider_service_plan.")
    collection, horse_key, party_key = ENGAGEMENTS[raw["kind"]]
    record = await db[collection].find_one({"id": raw["id"]}, {"_id": 0, "id": 1, horse_key: 1, "barn_id": 1,
                                                               party_key: 1, "state": 1, "ended_from_state": 1})
    if not record or record.get(horse_key) != horse.get("id") or record.get("barn_id") != barn_id:
        raise HTTPException(422, "That engagement is not this horse's at this barn.")
    return {"kind": raw["kind"], "id": record["id"]}, record


async def _own_training(db, user, roles: Set[str], horse: Dict[str, Any], barn_id: str,
                        raw: Any) -> Optional[Dict[str, str]]:
    """The link a professional whose own engagement is ending may open a service ending with (lead, 22 Nov 2026):
    the horse's assigned trainer, for their own training enrollment, accepted or ended after being accepted. Never a
    different professional. Only that one record is looked up, by its trainer, horse and barn, so a miss of any kind
    reads the same. A provider's own plan comes with their read (S3)."""
    if not links_enabled() or TRAINER not in _acts(roles) or not user.get("id"):
        return None
    if not isinstance(raw, dict) or set(raw) != {"kind", "id"} or raw.get("kind") != "training_enrollment" \
            or not isinstance(raw.get("id"), str) or not 1 <= len(raw["id"]) <= 120:
        return None
    record = await db.training_enrollments.find_one(
        {"id": raw["id"], "trainer_user_id": user["id"], "horse_id": horse.get("id"), "barn_id": barn_id,
         "$or": [{"state": "accepted"}, {"state": "ended", "ended_from_state": "accepted"}]}, {"_id": 0, "id": 1})
    return {"kind": "training_enrollment", "id": record["id"]} if record else None


async def _own_plan(db, user, horse: Dict[str, Any], barn_id: Optional[str], raw: Any) -> Optional[Dict[str, str]]:
    """The link the provider whose own plan is ending may open a service ending with (lead, 22 Nov 2026: "the
    provider for their plan"). Providers decides whose plan it is and whether they still reach the horse; this only
    reads the shape. Behind service_ending_links and service_ending_wrapup; any miss is None."""
    from core import provider_service_plans as sp   # Providers' module (call time)
    if not sp.wrapup_enabled() or not isinstance(raw, dict) or set(raw) != {"kind", "id"} \
            or raw.get("kind") != "provider_service_plan" \
            or not isinstance(raw.get("id"), str) or not 1 <= len(raw["id"]) <= 120:
        return None
    plan_id = await sp.own_plan_for_wrap_up(db, user, raw["id"], horse, barn_id)
    return {"kind": "provider_service_plan", "id": plan_id} if plan_id else None


def provider_projection(case: Dict[str, Any]) -> Dict[str, Any]:
    """A provider's read of the service-ending case for their own plan: its stage, its dates and the link to their
    plan. No checklist item, and never the horse's other stages, the owner's notes, the barn's internal notes, people
    or the horse's record (lead, 22 and 23 Nov 2026)."""
    departure = case.get("departure") or {}
    return {"id": case["id"], "kind": case["kind"], "departure_type": case.get("departure_type"),
            "status": case["status"], "stage": "service_ended" if departure else "planned",
            "planned_date": case.get("planned_date"), "service_ended_on": departure.get("local_date"),
            "engagement": case.get("engagement")}


async def for_provider(db, user, plan_id: Any) -> Dict[str, Any]:
    """The latest case linked to this provider's own plan, as ``provider_projection``. Only a service ending carries
    a link (``_create_departure`` refuses one elsewhere and ``change_plan`` drops it), so the link finds it. The plan
    is theirs and they still reach the horse, checked at each read; anyone else gets the same 403 (lead, 23 Nov
    2026). With a switch off it is not there at all."""
    from core import provider_service_plans as sp   # Providers' module (call time)
    if not sp.wrapup_enabled():
        raise HTTPException(404, "Not found")
    if not await sp.provider_may_read(db, user, plan_id):
        raise HTTPException(403, NOT_THEIRS)
    case = await db[COLLECTION].find_one({"engagement.kind": "provider_service_plan", "engagement.id": plan_id},
                                         {"_id": 0}, sort=[("created_at", -1)])
    if not case:
        raise HTTPException(404, NO_WRAP_UP)
    return provider_projection(case)


async def _provider_case(db, user, case_id: str) -> Dict[str, Any]:
    """A provider's read of one case they opened (a retry of their own open), checked as ``for_provider``: the switch,
    then that the plan it links is theirs and they still reach the horse. A case re-planned as a departure links no
    plan, so it is not theirs to read."""
    from core import provider_service_plans as sp   # Providers' module (call time)
    if not sp.wrapup_enabled():
        raise HTTPException(404, "Not found")
    case = await db[COLLECTION].find_one({"id": case_id}, {"_id": 0}) or {}
    if not case or not await sp.provider_may_read(db, user, (case.get("engagement") or {}).get("id")):
        raise HTTPException(403, NOT_THEIRS)
    return provider_projection(case)


async def _provider_opener(db, case: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """The provider who opened this case, with the page they can open, while they may still read it; else None. It
    runs after the change it reports was saved, so it can never fail that change."""
    from core import provider_service_plans as sp   # Providers' module (call time)
    if case.get("opened_as") != PROVIDER or not sp.wrapup_enabled():
        return None
    try:
        opener = await db.users.find_one({"id": case.get("created_by_user_id")}, {"_id": 0, "password_hash": 0})
        if not opener or not await sp.provider_may_read(db, opener, (case.get("engagement") or {}).get("id")):
            return None
    except Exception:  # noqa: BLE001 - the cancel stands; only the provider's notice is missed
        log.exception("reading the provider who opened %s failed", case.get("id"))
        return None
    return {opener["id"]: "/service-provider/service-plans"}


async def people_for_wrap_up(db, horse: Dict[str, Any]) -> List[str]:
    """Who a plan's end offers the wrap-up to: the horse's owner side and its barn's management, as they stand now
    (founder T-Q1, 22 Nov 2026)."""
    return await _current_people(db, {"barn_id": horse.get("barn_id")}, horse, {OWNER, MANAGEMENT})


def _departed_title(case: Dict[str, Any], horse: Dict[str, Any]) -> str:
    name = horse.get("name")
    if case.get("departure_type") == SERVICE_ENDING:
        return f"{name}'s service has ended; {name} stays at the barn" if name \
            else "A service has ended; the horse stays at the barn"
    return f"{name or 'The horse'} has left"


def _obligation(kind: str, description: str, responsible_role: str, *, source_item: Optional[str] = None,
                by_user_id: Optional[str] = None) -> Dict[str, Any]:
    return {"id": f"hob_{uuid.uuid4().hex[:16]}", "kind": kind, "description": description[:500],
            "responsible_role": responsible_role, "visible_to": sorted(OBLIGATION_KINDS[kind]),
            "status": "open", "rev": 0, "disposition": None, "reason": None, "source_item": source_item,
            "created_at": _iso(), "created_by_user_id": by_user_id, "updated_at": None,
            "updated_by_user_id": None, "history": []}


def _changed(code: str, message: str, current: Any = None) -> HTTPException:
    detail: Dict[str, Any] = {"code": code, "message": message}
    if current is not None:
        detail["current"] = current
    return HTTPException(409, detail)


# ---- reading ---------------------------------------------------------------

async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index(
        [("horse_id", 1), ("barn_id", 1), ("kind", 1)], unique=True,
        partialFilterExpression={"status": OPEN}, name="uniq_open_horse_stay")
    await db[COLLECTION].create_index([("barn_id", 1), ("kind", 1), ("status", 1)], name="horse_stays_by_barn")
    # FF-46-R007 S3: the requests a provider was answered with their existing wrap-up for (only those cases carry one)
    await db[COLLECTION].create_index([("request_aliases.request_id", 1), ("request_aliases.by_user_id", 1)],
                                      sparse=True, name="horse_stays_request_aliases")


async def _horse(db, horse_id: str) -> Dict[str, Any]:
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    if not horse:
        raise HTTPException(404, "Horse not found")
    return horse


async def acting_roles(db, user, horse: Dict[str, Any], barn_id: str) -> Set[str]:
    """``roles_for``, then founder C103 and C104: a minor owner reads as the owner and acts on nothing, and their guardian
    holds the owner's place."""
    from core.leasee_grants import may_write_as_owner
    roles = roles_for(user, horse, barn_id)
    if OWNER in roles:
        if not await may_write_as_owner(db, user, horse):
            roles.add(READS_ONLY)
    elif await may_write_as_owner(db, user, horse):   # whatever else they are here: a groom can be a parent
        roles.add(OWNER)
    return roles


def _acts(roles: Set[str]) -> Set[str]:
    """The roles this person writes with."""
    return roles - {OWNER} if READS_ONLY in roles else roles


async def load(db, user, stay_id: str):
    """The case, the horse and this person's roles; 404 to anyone without one."""
    case = await db[COLLECTION].find_one({"id": stay_id}, {"_id": 0})
    horse = await db.horses.find_one({"id": case["horse_id"]}, {"_id": 0}) if case else None
    roles = await acting_roles(db, user, horse, case["barn_id"]) if horse else set()
    if not roles:
        raise HTTPException(404, "Arrival or departure not found")
    return case, horse, roles


async def local_today(db, barn_id: str) -> str:
    return _now().astimezone(await barn_clock.barn_zone(db, barn_id)).date().isoformat()


def _flags(item: Dict[str, Any], case: Dict[str, Any], today: str) -> List[str]:
    flags: List[str] = []
    suggested = item.get("suggested_date")
    if item["stage"] == "days_1_5" and item["status"] == "open":
        if not case.get("arrival"):
            flags.append("waits_for_arrival")
        elif suggested and suggested < today:
            flags.append("date_passed_unrecorded")
        planned = case.get("planned_departure_date")
        if suggested and planned and suggested > planned:
            flags.append("after_planned_departure")
    if case["kind"] == DEPARTURE and item["status"] == "open":
        if item["stage"] in ("departure_day", "after_departure") and item["key"] != "departure_confirmed" \
                and not case.get("departure"):
            flags.append("waits_for_departure")
        before = SPACE_ORDER.get(item["key"])
        if before and _item(case, before)["status"] != "done":
            flags.append("waits_for_" + before)
    if item.get("review_after_correction"):
        flags.append("review_after_correction")
    return flags


def _item(case: Dict[str, Any], key: str) -> Dict[str, Any]:
    return next(i for i in case["items"] if i["key"] == key)


def _allowed_statuses(item: Dict[str, Any], case: Dict[str, Any], today: str) -> List[str]:
    if item["stage"] == "days_1_5":
        if not case.get("arrival"):
            return []
        # A review is done on or after its day; days passing never complete it.
        allowed = ["skipped", "not_applicable"]
        if item.get("suggested_date") and item["suggested_date"] <= today:
            allowed.insert(0, "done")
        return allowed + (["open"] if item["status"] != "open" else [])
    if case["kind"] == DEPARTURE:
        departed = bool(case.get("departure"))
        if item["stage"] == "last_week" and departed:
            return []  # still-open work became a follow-up obligation at departure
        if item["stage"] in ("departure_day", "after_departure") and item["key"] != "departure_confirmed" \
                and not departed:
            return []
        before = SPACE_ORDER.get(item["key"])
        after = next((k for k, v in SPACE_ORDER.items() if v == item["key"]), None)
        # A later space step that is done keeps the earlier ones done.
        reopen = ["open"] if item["status"] != "open" and not (after and _item(case, after)["status"] == "done") else []
        if before:
            # A space is released, then cleaned, then ready: never reused dirty.
            if _item(case, before)["status"] != "done":
                return reopen
            return (["done"] if item["status"] != "done" else []) + reopen
        if item["key"] == "space_released":
            return [s for s in ("done", "needs_info") if s != item["status"]] + reopen
    allowed = ["done", "needs_info", "not_applicable"]
    return allowed + (["open"] if item["status"] != "open" else [])


def _may_update(item: Dict[str, Any], roles: Set[str]) -> bool:
    return bool(_acts(roles) & {item["responsible_role"], MANAGEMENT}) and bool(roles & set(item["visible_to"]))


def _item_view(item: Dict[str, Any], case: Dict[str, Any], roles: Set[str], today: str) -> Dict[str, Any]:
    may = case["status"] == OPEN and _may_update(item, roles)
    return {
        **{k: item.get(k) for k in ("key", "stage", "title", "responsible_role", "status", "rev", "reason",
                                    "note", "link", "suggested_date", "updated_at", "updated_by_user_id")},
        "flags": _flags(item, case, today),
        "can_update": may,
        "allowed_statuses": _allowed_statuses(item, case, today) if may else [],
        "can_move_date": may and item["stage"] == "days_1_5" and bool(case.get("arrival")),
        "corrections": len(item.get("history") or []),
    }


def _arrival_view(arrival: Optional[Dict[str, Any]], roles: Set[str]) -> Optional[Dict[str, Any]]:
    if not arrival:
        return None
    public = {k: arrival.get(k) for k in ("actual_at", "local_date", "location", "received_by_name", "recorded_at")}
    if roles & _NOT_TRAINER:
        public.update({k: arrival.get(k) for k in ("received_by_user_id", "observations", "belongings_received",
                                                   "readiness_open_at_arrival", "recorded_by_user_id")})
    return public


def _readiness(case: Dict[str, Any], roles: Set[str]) -> Dict[str, Any]:
    """Counted over the items this person sees, so hidden items stay hidden."""
    items = [i for i in case["items"] if i["stage"] == "pre_arrival" and roles & set(i["visible_to"])]
    settled = [i["key"] for i in items if i["status"] in ("done", "not_applicable")]
    return {"settled": len(settled), "total": len(items),
            "open": [i["key"] for i in items if i["status"] == "open"],
            "needs_info": [i["key"] for i in items if i["status"] == "needs_info"],
            "meaning": "Readiness only. It is not arrival, care acceptance, occupancy or payment."}


def project(case: Dict[str, Any], horse: Dict[str, Any], roles: Set[str], today: str) -> Dict[str, Any]:
    """One view of the case for this person. Each item appears once, however
    many roles the person holds; ``role_views`` says which items each of their
    roles would see on its own."""
    stages = STAGES[case["kind"]]
    visible = [i for i in case["items"] if roles & set(i["visible_to"])]
    return {
        **{k: case.get(k) for k in ("id", "kind", "horse_id", "barn_id", "status", "version", "created_at",
                                    "expected_date", "planned_departure_date", "closed_at")},
        "horse_name": horse.get("name"),
        "my_roles": sorted(roles - {READS_ONLY}),
        "stages": [{"stage": s, "items": [_item_view(i, case, roles, today) for i in visible if i["stage"] == s],
                    "not_applicable": _not_applicable(case, s, roles)}
                   for s in stages],
        "role_views": {r: {s: [i["key"] for i in case["items"] if i["stage"] == s and r in i["visible_to"]]
                           for s in stages} for r in sorted(roles - {READS_ONLY})},
        "arrival": _arrival_view(case.get("arrival"), roles) if case["kind"] == ARRIVAL else None,
        "readiness": _readiness(case, roles) if case["kind"] == ARRIVAL else None,
        "can_record_arrival": case["kind"] == ARRIVAL and case["status"] == OPEN and not case.get("arrival")
        and bool(roles & {MANAGEMENT, CARE_STAFF}),
        "can_close": case["status"] == OPEN and MANAGEMENT in roles and bool(case.get(case["kind"])),
        **(_departure_projection(case, roles) if case["kind"] == DEPARTURE else {}),
    }


def _obligation_view(ob: Dict[str, Any], case: Dict[str, Any], roles: Set[str]) -> Dict[str, Any]:
    may = case["status"] != CANCELLED and bool(_acts(roles) & {ob["responsible_role"], MANAGEMENT})
    return {**{k: ob.get(k) for k in ("id", "kind", "description", "responsible_role", "status", "rev",
                                      "disposition", "reason", "source_item", "created_at", "updated_at")},
            "can_update": may, "allowed_statuses": [s for s in ("resolved", "waived", "open")
                                                   if s != ob["status"]] if may else []}


def _sees_engagement(case: Dict[str, Any], roles: Set[str]) -> bool:
    return links_enabled() and bool(case.get("engagement")) and bool(roles & _OWNER_AND_MANAGEMENT)


def _departure_projection(case: Dict[str, Any], roles: Set[str]) -> Dict[str, Any]:
    departure = case.get("departure")
    public = None
    if departure:
        public = {k: departure.get(k) for k in ("actual_at", "local_date", "location", "recorded_at")}
        if roles & _NOT_TRAINER:
            public.update({k: departure.get(k) for k in ("departed_with", "belongings_sent", "records_handed",
                                                         "open_at_departure", "recorded_by_name")})
    obligations = [o for o in case.get("obligations") or [] if roles & set(o["visible_to"])]
    return {
        "plan": {**{k: case.get(k) for k in ("departure_type", "planned_date", "destination",
                                             *(("notice_reference", "transfer_id", "move_id")
                                               if roles & _OWNER_AND_MANAGEMENT else ()))},
                 **({"engagement": case.get("engagement")} if _sees_engagement(case, roles) else {})},
        "departure": public,
        "care_continues": None if departure else SERVICE_CARE if case.get("departure_type") == SERVICE_ENDING else
        "Current care, feeding and turnout continue at this barn until the departure is recorded.",
        "obligations": [_obligation_view(o, case, roles) for o in obligations],
        "open_obligations": sum(1 for o in obligations if o["status"] == "open"),
        "can_record_departure": case["status"] == OPEN and not departure and bool(roles & {MANAGEMENT, CARE_STAFF}),
        "can_change_plan": case["status"] == OPEN and not departure and bool(_acts(roles) & {MANAGEMENT, OWNER}),
        "can_add_obligation": case["status"] != CANCELLED and MANAGEMENT in roles,
    }


async def list_for(db, user, *, kind: Optional[str], status: str, horse_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Barn people see their barn's cases; an owner sees their own horses'."""
    clauses: List[Dict[str, Any]] = []
    if barn_scope.is_barn_staff(user) and user.get("barn_id"):
        clauses.append({"barn_id": user["barn_id"]})
    owned = await db.horses.find({"$or": [{f: user.get("id")} for f in (
        "owner_id", "primary_owner_id", "owner_user_id", "secondary_owner_ids", "owner_user_ids")]},
        {"_id": 0, "id": 1}).to_list(500)
    from core import care_item_instructions as cii  # a guardian sees the horses they act for (founder C104)
    mine = [*[h["id"] for h in owned], *await cii.guardian_horse_ids(db, user, user.get("barn_id") or "")]
    if mine:
        clauses.append({"horse_id": {"$in": mine}})
    if not clauses:
        return []
    query: Dict[str, Any] = {"$or": clauses, "status": status}
    if kind:
        query["kind"] = kind
    if horse_id:
        query["horse_id"] = horse_id
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(200)
    out = []
    for case in rows:
        horse = await db.horses.find_one({"id": case["horse_id"]}, {"_id": 0})
        # Only for a horse that's theirs: a list of the barn's cases doesn't ask about guardians once per row.
        roles = (await acting_roles(db, user, horse, case["barn_id"]) if case["horse_id"] in mine else roles_for(user, horse, case["barn_id"])) if horse else set()
        if roles:
            out.append(project(case, horse, roles, await local_today(db, case["barn_id"])))
    return out


# ---- changing --------------------------------------------------------------

def _logged(case: Dict[str, Any], request_id: str, op: str, user) -> bool:
    """Whether this exact request (same id, same action, same person) was
    already applied. The same id used for anything else is refused."""
    for entry in case.get("request_log") or []:
        if entry.get("request_id") == request_id:
            if entry.get("op") == op and entry.get("by_user_id") == user.get("id"):
                return True
            raise HTTPException(409, {"code": "request_id_reused",
                                      "message": "That request id was already used for a different change."})
    return False


def _log(request_id: str, op: str, user) -> Dict[str, Any]:
    return {"$each": [{"request_id": request_id, "op": op, "by_user_id": user.get("id"), "at": _iso()}],
            "$slice": -REQUEST_LOG}


async def _view(db, user, stay_id: str) -> Dict[str, Any]:
    case, horse, roles = await load(db, user, stay_id)
    view = project(case, horse, roles, await local_today(db, case["barn_id"]))
    if roles & _OWNER_AND_MANAGEMENT:
        view["notices"] = await notice_outcomes(db, case, roles)
    corrections = list((case.get(case["kind"]) or {}).get("corrections") or [])
    # Who corrected and why is for the people who hold the record; others see that it was corrected.
    view["corrections"] = corrections if roles & _NOT_TRAINER else [
        {"at": c["at"], "previous": {k: c["previous"].get(k) for k in ("actual_at", "local_date", "location")}}
        for c in corrections]
    view["can_correct"] = MANAGEMENT in roles and bool(case.get(case["kind"])) and case["status"] != CANCELLED
    if links_enabled() and case["kind"] == DEPARTURE:
        view["can_owner_cancel"] = MANAGEMENT not in roles and _owner_may_cancel(case, horse, user, roles)
    return view


async def create(db, user, *, horse_id: str, kind: str, request_id: str, expected_date: Optional[str] = None,
                 planned_departure_date: Optional[str] = None,
                 departure: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Barn management opens an arrival for a horse that is at their barn or
    has a facility move open to it."""
    from core import horse_moves
    if kind == DEPARTURE:
        return await _create_departure(db, user, horse_id=horse_id, request_id=request_id, **(departure or {}))
    if kind != ARRIVAL:
        raise HTTPException(422, "Choose an arrival or a departure.")
    prior = await db[COLLECTION].find_one({"create_request_id": request_id, "created_by_user_id": user.get("id")},
                                          {"_id": 0, "id": 1, "horse_id": 1, "kind": 1})
    if prior:
        if prior["horse_id"] != horse_id or prior.get("kind") != kind:
            raise HTTPException(409, {"code": "request_id_reused",
                                      "message": "That request id was already used for a different horse."})
        return await _view(db, user, prior["id"])
    barn_id = user.get("barn_id")
    horse = await _horse(db, horse_id)
    if not (barn_id and barn_scope.is_barn_management(user)):
        raise HTTPException(403, "Only barn management can open an arrival.")
    coming = await db[horse_moves.COLLECTION].find_one(
        {"horse_id": horse_id, "kind": horse_moves.KIND_FACILITY, "destination_barn_id": barn_id,
         "status": {"$in": list(horse_moves.OPEN_STATUSES)}}, {"_id": 0, "id": 1})
    if horse.get("barn_id") != barn_id and not coming:
        raise HTTPException(404, "Horse not found")
    now = _iso()
    case = {
        "id": f"hst_{uuid.uuid4().hex[:24]}", "kind": kind, "horse_id": horse_id, "barn_id": barn_id,
        "status": OPEN, "version": 1, "created_at": now, "created_by_user_id": user.get("id"),
        "create_request_id": request_id, "move_id": (coming or {}).get("id"),
        "expected_date": _date_of(expected_date, "expected_date"),
        "planned_departure_date": _date_of(planned_departure_date, "planned_departure_date"),
        "items": [_new_item(*spec) for spec in ARRIVAL_ITEMS], "arrival": None,
        "request_log": [{"request_id": request_id, "op": "create", "by_user_id": user.get("id"), "at": now}],
    }
    await ensure_indexes(db)
    try:
        await db[COLLECTION].insert_one(dict(case))
    except DuplicateKeyError:
        raise HTTPException(409, "This horse already has an open arrival at this barn.") from None
    await notify(db, case, horse, event_key="opened", title=f"Arrival opened for {horse.get('name') or 'a horse'}",
                 roles_wanted={OWNER, MANAGEMENT}, actor=user)
    return await _view(db, user, case["id"])


async def _refused(db, user, stay_id: str, request_id: str, op: str, fallback: HTTPException) -> Dict[str, Any]:
    """A write matched nothing: the same request already applied, or a conflict."""
    case, _, _ = await load(db, user, stay_id)
    if _logged(case, request_id, op, user):
        return await _view(db, user, stay_id)
    raise fallback


async def update_item(db, user, stay_id: str, key: str, *, request_id: str, rev: int,
                      status: Optional[str] = None, reason: Optional[str] = None, note: Optional[str] = None,
                      suggested_date: Optional[str] = None) -> Dict[str, Any]:
    case, horse, roles = await load(db, user, stay_id)
    if _logged(case, request_id, f"item:{key}", user):
        return await _view(db, user, stay_id)
    item = next((i for i in case["items"] if i["key"] == key), None)
    if not item or not roles & set(item["visible_to"]):
        raise HTTPException(404, "Checklist item not found")
    if case["status"] != OPEN:
        raise HTTPException(409, f"This {case['kind']} is {case['status']}.")
    if case["kind"] == DEPARTURE and case.get("departure") and item["stage"] == "last_week":
        when = "when the service ended" if case.get("departure_type") == SERVICE_ENDING else "at departure"
        raise HTTPException(409, f"Last-week work still open {when} is now follow-up. Update the follow-up instead.")
    today = await local_today(db, case["barn_id"])
    view = _item_view(item, case, roles, today)
    if not view["can_update"]:
        raise HTTPException(403, "This item is not yours to update.")
    if rev != item["rev"]:
        raise _changed("stay_item_changed", "Someone changed this item. Review its current state.", view)
    changes: Dict[str, Any] = {}
    if status is not None and status != item["status"]:
        if status not in view["allowed_statuses"]:
            raise HTTPException(422, "That status is not available for this item now.")
        if status in _REASONED and not (reason or "").strip():
            raise HTTPException(422, "Give a reason.")
        if item["status"] in SETTLED and not (reason or "").strip():
            # R008: changing a recorded outcome is a correction, with its reason kept.
            raise HTTPException(422, "Give the reason for changing a recorded outcome.")
        changes.update(status=status, reason=((reason or "").strip()[:500] or None) if status in _REASONED else None)
    if suggested_date is not None and suggested_date != item.get("suggested_date"):
        if not view["can_move_date"]:
            raise HTTPException(422, "This item has no date to move.")
        moved = _date_of(suggested_date, "suggested_date")
        if moved is None:
            raise HTTPException(422, "Choose a date.")
        if moved < case["arrival"]["local_date"]:
            raise HTTPException(422, "A review cannot be before the arrival date.")
        changes["suggested_date"] = moved
    if note is not None and (note.strip()[:1000] or None) != item.get("note"):
        changes["note"] = note.strip()[:1000] or None
    # A review flagged after a correction is confirmed by re-saving its status.
    confirming = bool(item.get("review_after_correction")) and status == item["status"]
    if not changes and not confirming:
        raise HTTPException(422, "Nothing to change.")
    now = _iso()
    previous = {k: item.get(k) for k in ("status", "reason", "note", "suggested_date", "updated_at", "updated_by_user_id")}
    if "status" in changes and item["status"] in SETTLED:
        previous["correction_reason"] = (reason or "").strip()[:500]
    update = {f"items.$.{k}": v for k, v in changes.items()}
    if "status" in changes or confirming:
        update["items.$.review_after_correction"] = False
    update.update({"items.$.rev": item["rev"] + 1, "items.$.updated_at": now,
                   "items.$.updated_by_user_id": user.get("id")})
    # Ordered space steps also require their neighbours unchanged since read.
    neighbours = [SPACE_ORDER.get(key)] + [k for k, v in SPACE_ORDER.items() if v == key]
    guards = [{"items": {"$elemMatch": {"key": n, "rev": _item(case, n)["rev"]}}}
              for n in neighbours if n and any(i["key"] == n for i in case["items"])]
    result = await db[COLLECTION].update_one(
        {"$and": [{"id": stay_id, "status": OPEN, "items": {"$elemMatch": {"key": key, "rev": item["rev"]}},
                   "request_log.request_id": {"$ne": request_id}}, *guards]},
        {"$set": update, "$inc": {"version": 1},
         "$push": {"items.$.history": {"$each": [previous], "$slice": -ITEM_HISTORY},
                   "request_log": _log(request_id, f"item:{key}", user)}})
    if result.matched_count != 1:
        return await _refused(db, user, stay_id, request_id, f"item:{key}", _changed(
            "stay_item_changed", "Someone changed this item. Review its current state."))
    if changes.get("status") == "needs_info":
        await notify(db, case, horse, event_key=f"needs_info:{key}:{item['rev'] + 1}",
                     title=f"Information needed: {item['title']}", roles_wanted={item["responsible_role"], MANAGEMENT},
                     actor=user, visible_to=item["visible_to"])
    return await _view(db, user, stay_id)


def _parse_instant(value: Any) -> datetime:
    try:
        instant = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(422, "actual_at must be a date and time.") from exc
    if instant.tzinfo is None:
        raise HTTPException(422, "actual_at must include a time zone.")
    if instant > _now() + timedelta(minutes=5):
        raise HTTPException(422, "That time is in the future.")
    if instant < _now() - timedelta(days=EARLIEST_ARRIVAL_DAYS):
        raise HTTPException(422, "That time is too far in the past.")
    return instant.astimezone(timezone.utc)


async def record_arrival(db, user, stay_id: str, *, request_id: str, version: int, actual_at: str,
                         location: str, observations: Optional[str] = None, belongings_received: Optional[str] = None,
                         received_by_user_id: Optional[str] = None) -> Dict[str, Any]:
    """What actually happened when the horse arrived, whatever readiness says."""
    case, horse, roles = await load(db, user, stay_id)
    if _logged(case, request_id, "arrival", user):
        return await _view(db, user, stay_id)
    today = await local_today(db, case["barn_id"])
    if not project(case, horse, roles, today)["can_record_arrival"]:
        raise HTTPException(403 if case["status"] == OPEN and not case.get("arrival") else 409,
                            "The arrival cannot be recorded here.")
    if not (location or "").strip():
        raise HTTPException(422, "Say where the horse arrived.")
    instant = _parse_instant(actual_at)
    receiver = user
    if received_by_user_id and received_by_user_id != user.get("id"):
        receiver = await db.users.find_one({"id": received_by_user_id, "barn_id": case["barn_id"]},
                                           {"_id": 0, "id": 1, "role": 1, "full_name": 1, "email": 1})
        if not receiver or not barn_scope.is_barn_staff(receiver):
            raise HTTPException(422, "The receiver must be on this barn's staff.")
    local_date = instant.astimezone(await barn_clock.barn_zone(db, case["barn_id"])).date()
    items = []
    for item in case["items"]:
        if item["key"] in DAY_KEYS and item["status"] == "open" and not item.get("suggested_date"):
            item = {**item, "suggested_date": (local_date + timedelta(days=DAY_KEYS.index(item["key"]))).isoformat()}
        items.append(item)
    arrival = {
        "actual_at": instant.isoformat(), "local_date": local_date.isoformat(), "location": location.strip()[:200],
        "received_by_user_id": receiver.get("id"), "received_by_name": _name(receiver),
        "observations": (observations or "").strip()[:2000] or None,
        "belongings_received": (belongings_received or "").strip()[:2000] or None,
        "readiness_open_at_arrival": [i["key"] for i in case["items"]
                                      if i["stage"] == "pre_arrival" and i["status"] not in ("done", "not_applicable")],
        "recorded_by_user_id": user.get("id"), "recorded_at": _iso(),
    }
    # Guarded on what the arrival changes (no arrival yet, and the day items
    # exactly as read), not on the case version: an unrelated checklist edit
    # must not stop the arrival being recorded.
    days_before = [i for i in case["items"] if i["key"] in DAY_KEYS]
    days_after = {i["key"]: i for i in items if i["key"] in DAY_KEYS}
    day_guard = [{"items": {"$elemMatch": {"key": d["key"], "rev": d["rev"]}}} for d in days_before]
    result = await db[COLLECTION].update_one(
        {"$and": [{"id": stay_id, "status": OPEN, "arrival": None, "request_log.request_id": {"$ne": request_id}},
                  *day_guard]},
        {"$set": {"arrival": arrival,
                  **{f"items.$[d{k[-1]}].suggested_date": days_after[k]["suggested_date"] for k in DAY_KEYS}},
         "$inc": {"version": 1},
         "$push": {"request_log": _log(request_id, "arrival", user)}},
        array_filters=[{f"d{k[-1]}.key": k} for k in DAY_KEYS])
    if result.matched_count != 1:
        return await _refused(db, user, stay_id, request_id, "arrival", _changed(
            "stay_changed", "The arrival was recorded by someone else. Review it."))
    await notify(db, case, horse, event_key="arrival", title=f"{horse.get('name') or 'A horse'} has arrived",
                 roles_wanted=set(ROLES), actor=user)
    return await _view(db, user, stay_id)


async def finish(db, user, stay_id: str, *, request_id: str, version: int, outcome: str,
                 reason: Optional[str] = None) -> Dict[str, Any]:
    """Management closes a case after the arrival or departure happened, or
    cancels one that did not. Items and follow-up still open stay open and
    are listed, not completed; follow-up stays workable after closing."""
    case, horse, roles = await load(db, user, stay_id)
    if _logged(case, request_id, outcome, user):
        return await _view(db, user, stay_id)
    noun = case["kind"]  # "arrival" or "departure", which is also the event's field
    owner_cancel = outcome == "cancelled" and MANAGEMENT not in roles and _owner_may_cancel(case, horse, user, roles)
    if MANAGEMENT not in roles and not owner_cancel:
        if links_enabled() and case["kind"] == DEPARTURE:
            raise HTTPException(403, "Only barn management can close a departure; the owner can cancel a service "
                                     "ending someone else opened, until it is recorded.")
        raise HTTPException(403, f"Only barn management can close a {noun}.")
    if case["status"] != OPEN:
        raise HTTPException(409, f"This {noun} is already {case['status']}.")
    if outcome == "closed" and not case.get(noun):
        raise HTTPException(409, f"Record the {noun} before closing it, or cancel it.")
    if outcome == "cancelled":
        if case.get(noun):
            raise HTTPException(409, f"A {noun} that happened is closed, not cancelled.")
        if not (reason or "").strip():
            raise HTTPException(422, "Give a reason.")
    elif outcome != "closed":
        raise HTTPException(422, "Choose closed or cancelled.")
    if version != case["version"]:
        raise _changed("stay_changed", f"This {noun} changed since you opened it. Review it again.")
    status = CLOSED if outcome == "closed" else CANCELLED
    result = await db[COLLECTION].update_one(
        {"id": stay_id, "version": version, "status": OPEN, "request_log.request_id": {"$ne": request_id}},
        {"$set": {"status": status, "closed_at": _iso(), "closed_by_user_id": user.get("id"),
                  "close_reason": (reason or "").strip()[:500] or None, "version": version + 1,
                  "left_open": [i["key"] for i in case["items"] if i["status"] in ("open", "needs_info")]
                  + [o["id"] for o in case.get("obligations") or [] if o["status"] == "open"]},
         "$push": {"request_log": _log(request_id, outcome, user)}})
    if result.matched_count != 1:
        return await _refused(db, user, stay_id, request_id, outcome, _changed(
            "stay_changed", f"This {noun} changed since you opened it. Review it again."))
    if owner_cancel:   # the professional who opened it is told (lead, 22 Nov 2026)
        await notify(db, case, horse, event_key="cancelled_by_owner",
                     title=f"The owner cancelled the service ending for {horse.get('name') or 'a horse'}",
                     roles_wanted=set(ROLES), actor=user, only={case.get("created_by_user_id")},
                     visible_to={OWNER, MANAGEMENT, TRAINER}, extra=await _provider_opener(db, case))
    return await _view(db, user, stay_id)


def _opened_side(case: Dict[str, Any], horse: Dict[str, Any]) -> str:
    """Which side opened the case: recorded at creation, or for an older case, whether its opener owns the horse."""
    if case.get("opened_as"):
        return case["opened_as"]
    return OWNER if case.get("created_by_user_id") in owner_ids(horse) else "other"


def _owner_may_cancel(case: Dict[str, Any], horse: Dict[str, Any], user, roles: Set[str]) -> bool:
    """FF-46-R007, lead ruling 22 Nov 2026 (option a), behind service_ending_links: the owner side may cancel an open
    service ending it did not open, while no departure is recorded, so an owner is never left unable to plan their
    own horse's departure. Everything already worked stays on the record, with who cancelled and when. Once the
    departure is recorded it is management's call, as before. "It did not open": a case the owner side opened (any
    co-owner) is not the owner side's to cancel (HLC review, 22 Nov 2026). "A service ending": the case was opened as
    one, so re-planning a departure as a service ending never makes it the owner side's to cancel. A case from before
    ``opened_type`` was recorded is not (independent review of 822fae62)."""
    return (links_enabled() and OWNER in _acts(roles) and case["kind"] == DEPARTURE
            and case.get("departure_type") == SERVICE_ENDING and case.get("opened_type") == SERVICE_ENDING
            and case["status"] == OPEN and not case.get("departure")
            and bool(user.get("id")) and case.get("created_by_user_id") != user.get("id")
            and _opened_side(case, horse) != OWNER)


# ---- departures (FF-12 R005 to R007) -------------------------------------------

def _plan_fields(departure_type, planned_date, destination, notice_reference) -> Dict[str, Any]:
    if departure_type not in DEPARTURE_TYPES:
        raise HTTPException(422, "Choose a physical departure, a temporary absence or a service ending.")
    planned = _date_of(planned_date, "planned_date")
    if not planned:
        raise HTTPException(422, "Give the planned date. It can be changed later.")
    return {"departure_type": departure_type, "planned_date": planned,
            "destination": (destination or "").strip()[:200] or None,
            # A reference to notice or terms that already exist; nothing new is created.
            "notice_reference": (notice_reference or "").strip()[:300] or None}


async def _create_departure(db, user, *, horse_id: str, request_id: str, departure_type: Optional[str] = None,
                            planned_date: Optional[str] = None, destination: Optional[str] = None,
                            notice_reference: Optional[str] = None, transfer_id: Optional[str] = None,
                            engagement: Any = None) -> Dict[str, Any]:
    """Barn management, or the owner, plans a departure from the barn the horse
    is at. Planning changes nothing about the horse or its care. With
    ``service_ending_links`` on, a service ending may name the engagement that
    ends, and the trainer whose own enrollment it is may open it too. With
    ``service_ending_wrapup`` on as well, so may the provider whose own plan it is
    (S3), who holds no role here and gets back only their own read."""
    from core import horse_moves
    prior = await db[COLLECTION].find_one({"create_request_id": request_id, "created_by_user_id": user.get("id")},
                                          {"_id": 0, "id": 1, "horse_id": 1, "kind": 1, "opened_as": 1})
    if prior:
        if prior["horse_id"] != horse_id or prior.get("kind") != DEPARTURE:
            raise HTTPException(409, {"code": "request_id_reused",
                                      "message": "That request id was already used for a different horse."})
        if prior.get("opened_as") == PROVIDER:
            return await _provider_case(db, user, prior["id"])   # the case this request opened, not the plan's latest
        return await _view(db, user, prior["id"])
    # A request a provider was answered with their existing wrap-up for (below) replays that answer, however long the
    # case runs and whoever else used the same id; sent for another horse, it is the same reused-id 409 (CodeRabbit).
    alias = await db[COLLECTION].find_one(
        {"request_aliases": {"$elemMatch": {"request_id": request_id, "by_user_id": user.get("id")}}},
        {"_id": 0, "id": 1, "horse_id": 1, "kind": 1})
    if alias:
        if alias["horse_id"] != horse_id or alias.get("kind") != DEPARTURE:
            raise HTTPException(409, {"code": "request_id_reused",
                                      "message": "That request id was already used for a different horse."})
        return await _provider_case(db, user, alias["id"])
    horse = await _horse(db, horse_id)
    barn_id = horse.get("barn_id")
    roles = await acting_roles(db, user, horse, barn_id) if barn_id else set()
    provider_link = None
    if not roles:
        # A provider holds no role here (FF-12-R001). Only the plan's own provider, for a service ending linked to
        # that plan, with nothing they could not read back, gets further; every miss reads as it does today.
        provider_link = await _own_plan(db, user, horse, barn_id, engagement) \
            if departure_type == SERVICE_ENDING and not transfer_id and not (notice_reference or "").strip() \
            and not (destination or "").strip() else None
        if not provider_link:
            raise HTTPException(404, "Horse not found")
    if provider_link:
        link = provider_link
        plan = _plan_fields(departure_type, planned_date, None, None)
    elif _acts(roles) & {MANAGEMENT, OWNER}:
        plan = _plan_fields(departure_type, planned_date, destination, notice_reference)
        if not links_enabled():
            engagement = None   # dormant: ignored, as before FF-46-R007, and nothing says why
        if engagement is not None and plan["departure_type"] != SERVICE_ENDING:
            raise HTTPException(422, "Only a service ending names the engagement that ends.")
        link, _record = await _engagement(db, engagement, horse, barn_id)
    else:
        # Authority before the body: only the ending professional's own service ending, with nothing they could not
        # read (no transfer, no notice reference), and the same refusal for every miss.
        link = await _own_training(db, user, roles, horse, barn_id, engagement) \
            if departure_type == SERVICE_ENDING and not transfer_id and not (notice_reference or "").strip() else None
        if not link:
            raise HTTPException(403, NOT_PLANNER_LINKED if links_enabled() else NOT_PLANNER)
        plan = _plan_fields(departure_type, planned_date, destination, None)
    if transfer_id and not await db.horse_transfer_requests.find_one({"id": transfer_id, "horse_id": horse_id},
                                                                    {"_id": 0, "id": 1}):
        raise HTTPException(422, "That transfer is not for this horse.")
    leaving = await db[horse_moves.COLLECTION].find_one(
        {"horse_id": horse_id, "kind": horse_moves.KIND_FACILITY, "source_barn_id": barn_id,
         "status": {"$in": list(horse_moves.OPEN_STATUSES)}}, {"_id": 0, "id": 1})
    now = _iso()
    case = {
        "id": f"hst_{uuid.uuid4().hex[:24]}", "kind": DEPARTURE, "horse_id": horse_id, "barn_id": barn_id,
        "status": OPEN, "version": 1, "created_at": now, "created_by_user_id": user.get("id"),
        "create_request_id": request_id, **plan, "transfer_id": transfer_id, "move_id": (leaving or {}).get("id"),
        **({"engagement": link} if link else {}),
        # the side that opened it, read by the owner side's cancel: the owner side first, then management, then the
        # trainer; a provider, who holds no role here, is named as one
        "opened_as": PROVIDER if provider_link else OWNER if OWNER in _acts(roles) else MANAGEMENT
        if MANAGEMENT in roles else TRAINER,
        "opened_type": plan["departure_type"],   # as opened; a re-plan changes departure_type only
        "items": _departure_items(plan["departure_type"]), "departure": None, "obligations": [],
        "request_log": [{"request_id": request_id, "op": "create", "by_user_id": user.get("id"), "at": now}],
    }
    await ensure_indexes(db)
    try:
        await db[COLLECTION].insert_one(dict(case))
    except DuplicateKeyError:
        if provider_link:   # what the barn has open is not theirs to learn: a miss, as for any provider today
            mine = await db[COLLECTION].find_one(
                {"horse_id": horse_id, "barn_id": barn_id, "kind": DEPARTURE, "status": OPEN,
                 "engagement.kind": provider_link["kind"], "engagement.id": provider_link["id"]}, {"_id": 0})
            if mine:   # unless it is the wrap-up for their own plan, opened under another request (HLC review)
                await db[COLLECTION].update_one({"id": mine["id"]}, {"$addToSet": {"request_aliases": {
                    "request_id": request_id, "by_user_id": user.get("id")}}})   # this request's answer, kept
                return provider_projection(mine)
            raise HTTPException(404, "Horse not found") from None
        raise HTTPException(409, f"This horse already has an open departure from this barn. {_still_open()}") from None
    await notify(db, case, horse, event_key="opened",
                 title=OPENED_TITLES[plan["departure_type"]].format(horse=horse.get("name") or "a horse"),
                 roles_wanted={OWNER, MANAGEMENT}, actor=user)
    if provider_link:
        return provider_projection(case)
    return await _view(db, user, case["id"])


async def change_plan(db, user, stay_id: str, *, request_id: str, version: int, planned_date: Optional[str] = None,
                      departure_type: Optional[str] = None, destination: Optional[str] = None,
                      notice_reference: Optional[str] = None) -> Dict[str, Any]:
    """The last week is a plan, not a waiting period: its date moves freely.
    The kind of ending changes only before any item has been worked on."""
    case, horse, roles = await load(db, user, stay_id)
    if _logged(case, request_id, "plan", user):
        return await _view(db, user, stay_id)
    if case["kind"] != DEPARTURE or case["status"] != OPEN or case.get("departure"):
        raise HTTPException(409, "This departure can no longer be re-planned.")
    if not _acts(roles) & {MANAGEMENT, OWNER}:
        raise HTTPException(403, "Only barn management or the owner can change the plan.")
    if version != case["version"]:
        raise _changed("stay_changed", "This departure changed since you opened it. Review it again.")
    plan = _plan_fields(departure_type or case["departure_type"], planned_date or case["planned_date"],
                        destination if destination is not None else case.get("destination"),
                        notice_reference if notice_reference is not None else case.get("notice_reference"))
    update: Dict[str, Any] = dict(plan)
    if plan["departure_type"] != case["departure_type"]:
        if any(i["rev"] for i in case["items"]):
            raise HTTPException(409, f"Work has started on this checklist, so its kind can't change. {_still_open()}")
        update["items"] = _departure_items(plan["departure_type"])
        if plan["departure_type"] != SERVICE_ENDING:
            update["engagement"] = None   # what ends belongs to a service ending only
    result = await db[COLLECTION].update_one(
        {"id": stay_id, "version": version, "status": OPEN, "departure": None,
         "request_log.request_id": {"$ne": request_id}},
        {"$set": {**update, "version": version + 1}, "$push": {"request_log": _log(request_id, "plan", user)}})
    if result.matched_count != 1:
        return await _refused(db, user, stay_id, request_id, "plan", _changed(
            "stay_changed", "This departure changed since you opened it. Review it again."))
    return await _view(db, user, stay_id)


async def record_departure(db, user, stay_id: str, *, request_id: str, actual_at: str, location: Optional[str] = None,
                           departed_with: Optional[str] = None, belongings_sent: Optional[str] = None,
                           records_handed: Optional[str] = None) -> Dict[str, Any]:
    """What actually happened on the day: the horse left (or the service
    ended). Care at this barn continued until now; nothing else is changed.
    Last-week items still open become follow-up obligations."""
    case, horse, roles = await load(db, user, stay_id)
    if _logged(case, request_id, "departure", user):
        return await _view(db, user, stay_id)
    if case["kind"] != DEPARTURE or case["status"] != OPEN or case.get("departure"):
        raise HTTPException(409, "The departure cannot be recorded here.")
    if not roles & {MANAGEMENT, CARE_STAFF}:
        raise HTTPException(403, "Only barn management or care staff record a departure.")
    if records_handed not in (None, "yes", "partly", "no"):
        raise HTTPException(422, "Records handed over must be yes, partly or no.")
    instant = _parse_instant(actual_at)
    local_date = instant.astimezone(await barn_clock.barn_zone(db, case["barn_id"])).date()
    open_items = [i for i in case["items"] if i["stage"] == "last_week" and i["status"] in ("open", "needs_info")]
    still = "Still open when the service ended" if case.get("departure_type") == SERVICE_ENDING \
        else "Still open at departure"
    obligations = [_obligation(CARRIED_TO_OBLIGATION[i["key"]], f"{still}: {i['title']}",
                               i["responsible_role"], source_item=i["key"], by_user_id=user.get("id"))
                   for i in open_items if i["key"] in CARRIED_TO_OBLIGATION]
    departure = {
        "actual_at": instant.isoformat(), "local_date": local_date.isoformat(),
        "location": (location or "").strip()[:200] or None, "departed_with": (departed_with or "").strip()[:200] or None,
        "belongings_sent": (belongings_sent or "").strip()[:2000] or None, "records_handed": records_handed,
        "open_at_departure": [i["key"] for i in open_items],
        "recorded_by_user_id": user.get("id"), "recorded_by_name": _name(user), "recorded_at": _iso(),
    }
    # Follow-up is built from the items as read, so any change since then
    # (every item write bumps the version) refuses this write.
    result = await db[COLLECTION].update_one(
        {"id": stay_id, "version": case["version"], "status": OPEN, "departure": None,
         "request_log.request_id": {"$ne": request_id}},
        {"$set": {"departure": departure}, "$push": {"obligations": {"$each": obligations},
                                                     "request_log": _log(request_id, "departure", user)},
         "$inc": {"version": 1}})
    if result.matched_count != 1:
        return await _refused(db, user, stay_id, request_id, "departure", _changed(
            "stay_changed", "The checklist changed while you were recording. Review it and record again."))
    await notify(db, case, horse, event_key="departure",
                 title=_departed_title(case, horse), roles_wanted=set(ROLES), actor=user)
    return await _view(db, user, stay_id)


async def add_obligation(db, user, stay_id: str, *, request_id: str, kind: str, description: str,
                         responsible_role: str) -> Dict[str, Any]:
    case, horse, roles = await load(db, user, stay_id)
    if _logged(case, request_id, "obligation:add", user):
        return await _view(db, user, stay_id)
    if case["kind"] != DEPARTURE or case["status"] == CANCELLED or MANAGEMENT not in roles:
        raise HTTPException(403, "Only barn management adds follow-up to a departure.")
    if kind not in OBLIGATION_KINDS or responsible_role not in ROLES or responsible_role not in OBLIGATION_KINDS[kind]:
        raise HTTPException(422, "Choose a follow-up kind and a responsible role that can see it.")
    if not (description or "").strip():
        raise HTTPException(422, "Describe what is outstanding.")
    ob = _obligation(kind, description.strip(), responsible_role, by_user_id=user.get("id"))
    result = await db[COLLECTION].update_one(
        {"id": stay_id, "status": {"$ne": CANCELLED}, f"obligations.{MAX_OBLIGATIONS - 1}": {"$exists": False},
         "request_log.request_id": {"$ne": request_id}},
        {"$push": {"obligations": ob, "request_log": _log(request_id, "obligation:add", user)}, "$inc": {"version": 1}})
    if result.matched_count != 1:
        return await _refused(db, user, stay_id, request_id, "obligation:add", HTTPException(
            409, "This departure was cancelled or has too much open follow-up to add more."))
    await notify(db, case, horse, event_key=f"obligation:{ob['id']}", title=f"Follow-up assigned: {ob['description']}",
                 roles_wanted={responsible_role}, actor=user, visible_to=ob["visible_to"])
    return await _view(db, user, stay_id)


async def update_obligation(db, user, stay_id: str, obligation_id: str, *, request_id: str, rev: int, status: str,
                            disposition: Optional[str] = None, reason: Optional[str] = None) -> Dict[str, Any]:
    """Follow-up keeps its responsible role and status until it is settled,
    even after the checklist is closed. Resolving financial follow-up records
    what happened; it does not settle or refund anything."""
    case, horse, roles = await load(db, user, stay_id)
    op = f"obligation:{obligation_id}"
    if _logged(case, request_id, op, user):
        return await _view(db, user, stay_id)
    ob = next((o for o in case.get("obligations") or [] if o["id"] == obligation_id), None)
    if not ob or not roles & set(ob["visible_to"]):
        raise HTTPException(404, "Follow-up not found")
    view = _obligation_view(ob, case, roles)
    if not view["can_update"]:
        raise HTTPException(403, "This follow-up is not yours to update.")
    if rev != ob["rev"]:
        raise _changed("obligation_changed", "Someone changed this follow-up. Review it.", view)
    if status not in view["allowed_statuses"]:
        raise HTTPException(422, "That status is not available for this follow-up.")
    if status == "resolved" and not (disposition or "").strip():
        raise HTTPException(422, "Say how it was settled (for example: records sent to the new barn).")
    if status == "waived" and not (reason or "").strip():
        raise HTTPException(422, "Give the reason it is no longer needed.")
    previous = {k: ob.get(k) for k in ("status", "disposition", "reason", "updated_at", "updated_by_user_id")}
    result = await db[COLLECTION].update_one(
        {"id": stay_id, "obligations": {"$elemMatch": {"id": obligation_id, "rev": rev}},
         "request_log.request_id": {"$ne": request_id}},
        {"$set": {"obligations.$.status": status,
                  "obligations.$.disposition": (disposition or "").strip()[:1000] or None,
                  "obligations.$.reason": (reason or "").strip()[:500] or None,
                  "obligations.$.rev": rev + 1, "obligations.$.updated_at": _iso(),
                  "obligations.$.updated_by_user_id": user.get("id")},
         "$push": {"obligations.$.history": {"$each": [previous], "$slice": -ITEM_HISTORY},
                   "request_log": _log(request_id, op, user)},
         "$inc": {"version": 1}})
    if result.matched_count != 1:
        return await _refused(db, user, stay_id, request_id, op, _changed(
            "obligation_changed", "Someone changed this follow-up. Review it."))
    return await _view(db, user, stay_id)


# ---- notices and corrections (FF-12 R008) ---------------------------------------

INACTIVE_ACCOUNTS = ("suspended", "closed", "deleted")


async def _current_people(db, case: Dict[str, Any], horse: Dict[str, Any], roles_wanted: Set[str]) -> List[str]:
    """Everyone who holds one of these roles for this case now. A person with
    several roles is listed once; relationships are re-read, not remembered.
    Staff come from the barn's current members (core/barn_members), so someone
    who works here by a second-barn membership is told, by the role held here."""
    from core import barn_members
    barn_id = case["barn_id"]
    staff_roles: Set[str] = set()
    if MANAGEMENT in roles_wanted:
        staff_roles |= set(barn_scope.BARN_MANAGEMENT_ROLES)
    if CARE_STAFF in roles_wanted:
        staff_roles |= set(CARE_STAFF_ROLES)
    if TRAINER in roles_wanted:
        staff_roles.add("trainer")
    held = await barn_members.members(db, barn_id, staff_roles) if staff_roles else {}
    wanted = {*held, *(owner_ids(horse) if OWNER in roles_wanted else [])}
    if not wanted:
        return []
    rows = await db.users.find({"id": {"$in": sorted(wanted)}, "account_status": {"$nin": list(INACTIVE_ACCOUNTS)}},
                               {"_id": 0, "password_hash": 0}).to_list(None)
    here = [{**p, "barn_id": barn_id, "role": held[p["id"]]} if p.get("id") in held else p for p in rows]
    people = {p["id"] for p in here if p.get("id") and roles_for(p, horse, barn_id) & roles_wanted}
    if OWNER in roles_wanted:   # a minor owner's guardian holds the owner's place (founder C104)
        from core.leasee_grants import may_write_as_owner, owner_guardians
        people |= {g for g in await owner_guardians(db, owner_ids(horse), barn_id) if await may_write_as_owner(db, {"id": g}, horse)}
    return sorted(people)


def owner_ids(horse: Dict[str, Any]) -> List[str]:
    from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS
    out: List[str] = []
    for value in [horse.get(f) for f in OWNER_FIELDS] + [v for f in OWNER_LIST_FIELDS for v in horse.get(f) or []]:
        if value and value not in out:
            out.append(value)
    return out


def _checklist_name(case: Dict[str, Any]) -> str:
    if case["kind"] == ARRIVAL:
        return "Arrival"
    return "Service-ending" if case.get("departure_type") == SERVICE_ENDING else "Departure"


def _notice_id(case_id: str, event_key: str, uid: str) -> str:
    return "hstn_" + hashlib.sha256(f"{case_id}|{event_key}|{uid}".encode()).hexdigest()[:24]


async def notify(db, case: Dict[str, Any], horse: Dict[str, Any], *, event_key: str, title: str,
                 roles_wanted: Set[str], actor, visible_to: Optional[Iterable[str]] = None,
                 only: Optional[Set[Any]] = None, extra: Optional[Dict[str, str]] = None) -> None:
    """One in-app notice per person, however many roles they hold, and the
    same event never twice. The case records the notice as pending before
    sending, so a crash leaves a visible pending notice, not a silent gap.
    Nothing here can fail the change it describes: it has already happened.
    ``visible_to`` limits who sees this notice's title in the case's record.
    ``only`` limits it further to these people, among those the roles reach now.
    ``extra`` adds people no role reaches, each with the link they can open
    (a provider opener, S3), checked by the caller."""
    now = _iso()
    entry = {"event_key": event_key, "title": title[:200], "at": now, "outcome": "pending", "notice_ids": [],
             "visible_to": sorted(visible_to or roles_wanted)}
    try:
        pushed = await db[COLLECTION].update_one({"id": case["id"], "notices.event_key": {"$ne": event_key}},
                                                 {"$push": {"notices": {"$each": [entry], "$slice": -200}}})
        if pushed.matched_count != 1:
            return  # this event was already noticed
    except Exception:  # noqa: BLE001 - the event stands
        log.exception("recording notice %s for %s failed", event_key, case.get("id"))
        return
    try:
        links = dict(extra or {})
        reached = await _current_people(db, case, horse, roles_wanted)
        recipients = [uid for uid in [*reached, *sorted(set(links) - set(reached))]
                      if uid != actor.get("id") and (only is None or uid in only)]
        ids = [_notice_id(case["id"], event_key, uid) for uid in recipients]
        await db[COLLECTION].update_one({"id": case["id"], "notices.event_key": event_key},
                                        {"$set": {"notices.$.notice_ids": ids}})
        for uid, notice_id in zip(recipients, ids):
            from core import in_app_notices  # C47: the one in-app notice writer (call time)
            await in_app_notices.update_one(db, {"id": notice_id}, {"$setOnInsert": {
                "id": notice_id, "user_id": uid, "barn_id": case["barn_id"], "event_id": case["id"],
                "event_type": f"horse_stay.{event_key.split(':')[0]}",
                "category": "horse_stay", "title": title[:200],
                "summary": f"{_checklist_name(case)} checklist for {horse.get('name') or 'a horse'}",
                "link": links.get(uid) or f"/horse-stays/{case['id']}",
                "link_label": "Open" if uid in links else "Open checklist",
                "subject_horse_ids": [case["horse_id"]], "occurred_at": now, "read_at": None, "created_at": now}},
                upsert=True)
        outcome = "queued" if recipients else "no_current_recipient"
    except Exception:  # noqa: BLE001 - the event stands; the missing notice is shown
        log.exception("horse stay notice %s for %s failed", event_key, case.get("id"))
        outcome = "failed"
    try:
        await db[COLLECTION].update_one({"id": case["id"], "notices.event_key": event_key},
                                        {"$set": {"notices.$.outcome": outcome}})
    except Exception:  # noqa: BLE001 - an entry left "pending" already says it is unconfirmed
        log.exception("recording notice outcome %s for %s failed", event_key, case.get("id"))


async def notice_outcomes(db, case: Dict[str, Any], roles: Set[str]) -> List[Dict[str, Any]]:
    """What was sent about this case and whether it was read, limited to the
    notices this person may see. A notice is in-app only, never email or SMS."""
    out = []
    for entry in case.get("notices") or []:
        if not roles & set(entry.get("visible_to") or ROLES):
            continue
        read = await db.notifications.count_documents({"id": {"$in": entry["notice_ids"]}, "read_at": {"$ne": None}}) \
            if entry["notice_ids"] else 0
        out.append({"event_key": entry["event_key"], "title": entry["title"], "at": entry["at"],
                    "outcome": entry["outcome"], "recipients": len(entry["notice_ids"]), "read": read})
    return out


async def correct_event(db, user, stay_id: str, *, request_id: str, version: int, actual_at: Optional[str] = None,
                        location: Optional[str] = None, reason: str = "") -> Dict[str, Any]:
    """Correct the recorded arrival or departure. The original is kept with the
    reason; reviews already recorded keep their dates and are flagged for a
    second look; open reviews follow the corrected date."""
    case, horse, roles = await load(db, user, stay_id)
    op = "correct:" + case["kind"]
    if _logged(case, request_id, op, user):
        return await _view(db, user, stay_id)
    event = case.get(case["kind"])
    if not event or case["status"] == CANCELLED:
        raise HTTPException(409, f"There is no recorded {case['kind']} to correct.")
    if MANAGEMENT not in roles:
        raise HTTPException(403, "Only barn management corrects a recorded arrival or departure.")
    if not (reason or "").strip():
        raise HTTPException(422, "Give the reason for the correction.")
    if version != case["version"]:
        raise _changed("stay_changed", "This record changed since you opened it. Review it again.")
    fields: Dict[str, Any] = {}
    if actual_at is not None:
        instant = _parse_instant(actual_at)
        fields["actual_at"] = instant.isoformat()
        fields["local_date"] = instant.astimezone(await barn_clock.barn_zone(db, case["barn_id"])).date().isoformat()
    if location is not None:
        if case["kind"] == ARRIVAL and not location.strip():
            raise HTTPException(422, "Say where the horse arrived.")
        fields["location"] = location.strip()[:200] or None
    fields = {k: v for k, v in fields.items() if v != event.get(k)}
    if not fields or set(fields) == {"local_date"}:
        raise HTTPException(422, "Nothing to correct.")
    original = {k: event.get(k) for k in ("actual_at", "local_date", "location")}
    correction = {"at": _iso(), "by_user_id": user.get("id"), "by_name": _name(user), "reason": reason.strip()[:500],
                  "previous": original}
    updated = {**event, **fields, "corrections": list(event.get("corrections") or []) + [correction]}
    items = case["items"]
    if case["kind"] == ARRIVAL and fields.get("local_date"):
        old0, day0 = date.fromisoformat(event["local_date"]), date.fromisoformat(fields["local_date"])
        items = []
        for item in case["items"]:
            if item["key"] in DAY_KEYS:
                offset = timedelta(days=DAY_KEYS.index(item["key"]))
                if item["status"] == "open" and item.get("suggested_date") == (old0 + offset).isoformat():
                    # Still on its suggested date: it follows the corrected arrival.
                    item = {**item, "suggested_date": (day0 + offset).isoformat(), "rev": item["rev"] + 1}
                else:
                    # Recorded, or moved by hand: kept as it is, for someone to look at again.
                    item = {**item, "review_after_correction": True, "rev": item["rev"] + 1}
            items.append(item)
    result = await db[COLLECTION].update_one(
        {"id": stay_id, "version": version, "request_log.request_id": {"$ne": request_id}},
        {"$set": {case["kind"]: updated, "items": items, "version": version + 1},
         "$push": {"request_log": _log(request_id, op, user)}})
    if result.matched_count != 1:
        return await _refused(db, user, stay_id, request_id, op, _changed(
            "stay_changed", "This record changed since you opened it. Review it again."))
    await notify(db, case, horse, event_key=f"correction:{case['kind']}:{len(updated['corrections'])}",
                 title=f"{_checklist_name(case)} record corrected for {horse.get('name') or 'a horse'}",
                 roles_wanted={OWNER, MANAGEMENT, CARE_STAFF}, actor=user)
    return await _view(db, user, stay_id)
