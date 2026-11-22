"""Booking requests from the provider directory (FF-27-R009), first part: the provider's opt-in, the owner side's
request, the provider's decline, withdrawal, expiry and lapse. Behind ``PROVIDER_FEATURES=directory_bookings``,
honoured only while ``directory`` is on too, so it is off wherever the directory is (founder 20b-5, 15 Nov 2026).

Founder decision 27 Oct 2026 (FOUNDER_ROW_DECISIONS row 1, "Build dormant now"): "Build the listing, revision and
review records behind a switch now, off through the pilot. Opt-in listings with neutral, explainable ordering (no
paid placement)." The requirement: a released booking "must resolve actual provider service, date/availability,
recipient and accepted terms through the owning appointment workflow. Discovery presence or paid plan cannot
guarantee availability or clinical authority."

The owning appointment workflow is Providers' own planned visit (core/provider_visits.py, reached today through
core/provider_visit_requests.py). This module is a front door to it from a published listing, for a provider the
owner does not work with yet; the hand-off (the provider accepts, the owner shares the horses, the provider plans
the visit) is the second part and is not here.

* **Opt-in, revocable.** A provider takes booking requests only after opting in on their own listing
  (``booking_requests.open``), and can stop at any time; stopping refuses new requests and leaves waiting ones to
  be answered. Taking requests changes nothing about search: no field, no order, no boost.
* **Only a listing search shows.** A request names a listing that search shows right now
  (``provider_directory.shown_listing``, the same rule as ``search``).
* **Who asks.** The horse's adult owner side: a direct owner or a person on its owner record. Not barn management
  and not a guardian, until the founder rules otherwise (strict default; B-Q1). A minor never asks.
* **Professional authority is shown, never implied.** The form shows the provider's credential summary as other
  parties see it (``provider_credentials.summary_for``). While any credential reads expired, suspended or revoked,
  no new request is taken (strict default; B-Q3). Nothing here reads as verified or available.
* **Availability is unknown** until the provider answers, and **nothing is fabricated**: a request creates no grant,
  visit, visit request, access request or invoice, and the provider's view carries no horse id, barn or account id,
  only the horse names, the requester's name and what was asked (FF-27-AC009).
* **What the requester sees:** their own request and, of the provider, only what the listing shows: no account or
  record ids (none in menu services or the credential summary either). A provider account that is no longer current
  reads as ``provider_unavailable``, never as the account's state.
* **One path for an existing relationship.** A provider who already holds a grant on every horse is sent a visit
  request instead (core/provider_visit_requests.py).
* **Answers.** The provider declines with a reason the requester reads; the requester withdraws a waiting request;
  a request not answered by its ``respond_by`` reads ``expired``.
* **Lapse** (FF-27-AC013). A waiting request whose requester no longer stands for every horse on it (a sale, an
  ownership change, a horse gone from its barn), or whose provider is no longer a current provider account, is
  marked ``lapsed`` the next time either side reads or answers it, once, audited. Its history is kept.
* **Retry** (FF-27-AC014). An ``operation_id`` returns the request already made under it, if it asked for the same
  thing; a different request under it is refused.

No notice is sent yet: there is no screen to send anyone to (the screens come with the directory's own).
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import provider_credentials as pc
from core import provider_directory as pd
from core import provider_features
from core import provider_service_menu as psm
from core import provider_visits as pv
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from core.care_item_instructions import stopped_as_a_minor
from core.provider_access import is_provider_user, provider_grants

logger = logging.getLogger(__name__)

FEATURE = "directory_bookings"
COLLECTION = "provider_booking_requests"
REQUESTED, DECLINED, WITHDRAWN, EXPIRED, LAPSED = "requested", "declined", "withdrawn", "expired", "lapsed"
UNKNOWN = "unknown"   # availability until the provider answers
MAX_OPEN_PER_PROVIDER = 5   # waiting requests one requester holds with one provider
MAX_RESPOND_DAYS = 30       # as visit requests
TITLE_LIMIT, DETAILS_LIMIT, NOTE_LIMIT, REASON_LIMIT = 200, 4000, 2000, 2000
SYSTEM_ACTOR = {"id": None, "full_name": "EquineSync", "role": "system"}
EXPLANATION = ("Sending a request does not book a visit, share your horses or charge anything. Availability is "
               "unknown until the provider answers.")
NOT_TAKING = "This provider is not taking booking requests."
ADVERSE_CREDENTIAL = ("This provider can't take booking requests while a credential reads expired, suspended or "
                      "revoked.")
ALREADY_WORKS = ("This provider already works with these horses. Send them a visit request instead.")
_OPERATION = re.compile(r"^[A-Za-z0-9_-]{8,120}$")
_PROVIDER_FIELDS = {**PRINCIPAL_STATUS_PROJECTION, "role": 1, "full_name": 1, "barn_id": 1, "email": 1,
                    "email_verified": 1}   # provider_grants links a catalogue email only to a proven inbox
_OWNER_SIDE = ("owner", "record")         # care_item_instructions.OWNER_SIDE_OWNER and OWNER_SIDE_RECORD
# What the provider may see of a request before any access is shared (FF-27-AC009).
PROVIDER_KEYS = ("id", "listing_id", "requester_name", "horse_names", "category", "service", "custom_title",
                 "details", "note", "preferred_timing", "respond_by", "availability", "created_at")
# What the requester sees: their own request, and of the provider only what the listing already shows (no account id).
REQUESTER_KEYS = ("id", "listing_id", "provider_name", "requester_name", "barn_id", "horse_ids", "horse_names",
                  "category", "service", "custom_title", "details", "note", "preferred_timing", "respond_by",
                  "availability", "lapsed_reason", "created_at", "updated_at", "withdrawn_at", "lapsed_at")
# A provider account's state is not the requester's to read: search simply stops showing the listing.
_REQUESTER_LAPSE = {"provider_not_current": "provider_unavailable"}
_SERVICE_HIDDEN = ("provider_user_id", "seller_id")   # account ids; the listing names the provider
# The visit categories (core/provider_visits.CATEGORIES) a request may name for each directory category: a vet's own
# work and rehab, a farrier's, and the other specialties for "other" (as provider_service_plans.PLAN_CATEGORIES_FOR).
CATEGORIES_FOR_LISTING = {"vet": ("vet", "rehab"), "farrier": ("farrier",), "other": ("body_worker", "rehab", "other")}


def enabled(env=None) -> bool:
    return pd.enabled(env) and provider_features.enabled(FEATURE, env)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _text(value: Any, limit: int, field: str, *, required: bool = False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise HTTPException(422, f"{field} is text of at most {limit} characters.")
    return value.strip()


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index("id", unique=True, name="provider_booking_requests_id")
    await db[COLLECTION].create_index([("provider_user_id", 1), ("created_at", -1)],
                                      name="provider_booking_requests_by_provider")
    await db[COLLECTION].create_index([("requester_user_id", 1), ("created_at", -1)],
                                      name="provider_booking_requests_by_requester")
    await db[COLLECTION].create_index([("requester_user_id", 1), ("operation_id", 1)], unique=True,
                                      name="provider_booking_requests_operation",
                                      partialFilterExpression={"operation_id": {"$type": "string"}})


def status_of(row: Dict[str, Any], now: Optional[datetime] = None) -> str:
    if row.get("status") == REQUESTED and row.get("respond_by") and (now or _now()).isoformat() > row["respond_by"]:
        return EXPIRED
    return row.get("status")


def public_service(service: Any) -> Any:
    return {k: v for k, v in service.items() if k not in _SERVICE_HIDDEN} if isinstance(service, dict) else service


def public_credentials(summary: Any) -> Any:
    """The credential summary others see, less each credential's record id."""
    if not isinstance(summary, dict):
        return summary
    items = [{k: v for k, v in i.items() if k != "id"} for i in summary.get("credentials") or [] if isinstance(i, dict)]
    return {**summary, "credentials": items}


def requester_view(row: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: row.get(k) for k in REQUESTER_KEYS}
    out["service"] = public_service(out["service"])
    out["lapsed_reason"] = _REQUESTER_LAPSE.get(out["lapsed_reason"], out["lapsed_reason"])
    out["credentials_at_request"] = public_credentials(row.get("credentials_at_request"))
    decision = row.get("decision") if isinstance(row.get("decision"), dict) else None
    out["decision"] = {k: decision.get(k) for k in ("reason", "at")} if decision else None
    return {**out, "status": status_of(row)}


def provider_view(row: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: row.get(k) for k in PROVIDER_KEYS}
    decision = row.get("decision") if isinstance(row.get("decision"), dict) else None
    return {**out, "horse_count": len(row.get("horse_names") or []), "status": status_of(row),
            "decision": {k: decision.get(k) for k in ("reason", "at")} if decision else None}


def _require_provider(user) -> None:
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")


# ---- the provider's opt-in -----------------------------------------------------------------------------------------

async def bookings_state(db, user) -> Dict[str, Any]:
    _require_provider(user)
    listing = await db[pd.LISTINGS].find_one({"provider_user_id": user.get("id")},
                                             {"_id": 0, "id": 1, "booking_requests": 1})
    return {"open": bool(((listing or {}).get("booking_requests") or {}).get("open")),
            "listing_id": (listing or {}).get("id")}


async def set_bookings_open(db, user, open_: Any) -> Dict[str, Any]:
    """The provider's own switch on their own listing. It is not part of a listing version, so it needs no review
    and never touches the listing's revision (a publish or restriction in flight is not refused by it)."""
    _require_provider(user)
    if not isinstance(open_, bool):
        raise HTTPException(422, "open is true or false.")
    result = await db[pd.LISTINGS].update_one(
        {"provider_user_id": user.get("id")},
        {"$set": {"booking_requests": {"open": open_, "at": _now().isoformat()}}})
    if result.matched_count != 1:
        raise HTTPException(409, "Save a directory listing first.")
    return await bookings_state(db, user)


def _taking(listing: Dict[str, Any]) -> bool:
    return bool((listing.get("booking_requests") or {}).get("open"))


async def _current_provider(db, provider_user_id: Any) -> Optional[Dict[str, Any]]:
    provider = await db.users.find_one({"id": provider_user_id}, _PROVIDER_FIELDS) \
        if isinstance(provider_user_id, str) else None
    return provider if provider and principal_is_current(provider) and is_provider_user(provider) else None


async def booking_form(db, user, listing_id: str) -> Dict[str, Any]:
    """What someone about to ask sees: the listing as search shows it, the provider's menu, their credential summary,
    whether they take requests now, and that sending confirms nothing."""
    listing = await pd.shown_listing(db, listing_id)
    if not listing:
        raise HTTPException(404, "Listing not found")
    provider_id = listing["provider_user_id"]
    credentials = await pc.summary_for(db, provider_id)
    services = [public_service(s) for s in (await psm.public_menu(db, provider_id))["services"]] \
        if psm.enabled() else []
    reason = None if _taking(listing) else "not_taking"
    if reason is None and credentials.get("adverse"):
        reason = "credential"
    return {"listing": pd.public_view(listing), "taking_requests": reason is None, "not_taking_reason": reason,
            "services": services, "custom_request": {"available": True},
            "credentials": public_credentials(credentials),
            "availability": UNKNOWN, "explanation": EXPLANATION}


# ---- the request ------------------------------------------------------------------------------------------------

async def _owner_side(db, user, horse: Dict[str, Any]) -> bool:
    from core import care_item_instructions as cii   # at call time: test harnesses stub core modules
    basis = await cii.owner_side_basis(db, user, horse, horse.get("barn_id") or "", guardian_scope=None)
    return basis in _OWNER_SIDE


def _respond_by(value: Any, now: datetime) -> str:
    try:
        when = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        when = None
    if not when or when.tzinfo is None or when <= now or when > now + timedelta(days=MAX_RESPOND_DAYS):
        raise HTTPException(422, f"respond_by is a time with an offset, from now to {MAX_RESPOND_DAYS} days away.")
    return when.astimezone(timezone.utc).isoformat()


def _canonical_time(value: Any) -> Optional[str]:
    """A time as stored (UTC isoformat), or None; no bounds, so an unchanged retry compares equal later on."""
    try:
        when = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return when.astimezone(timezone.utc).isoformat() if when and when.tzinfo else None


def _same(row: Dict[str, Any], listing_id: str, ids: List[str], fields: Dict[str, Any]) -> bool:
    return (row.get("listing_id") == listing_id and row.get("horse_ids") == ids
            and all(row.get(k) == v for k, v in fields.items()))


async def create(db, user, listing_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    uid = user.get("id")
    if is_provider_user(user):
        raise HTTPException(403, "A provider does not send booking requests.")
    operation_id = body.get("operation_id")
    if operation_id is not None and (not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id)):
        raise HTTPException(422, "operation_id is 8 to 120 letters, digits, _ or -")
    raw_ids = body.get("horse_ids")
    if not isinstance(raw_ids, list) or not all(isinstance(i, str) for i in raw_ids):
        raise HTTPException(422, f"Choose 1 to {pv.MAX_HORSES} horses.")
    ids = list(dict.fromkeys(raw_ids))
    if not 1 <= len(ids) <= pv.MAX_HORSES:
        raise HTTPException(422, f"Choose 1 to {pv.MAX_HORSES} horses.")
    service_id = body.get("service_id") or None
    custom_title = _text(body.get("custom_title"), TITLE_LIMIT, "custom_title")
    details = _text(body.get("details"), DETAILS_LIMIT, "details")
    if not service_id and not custom_title:
        raise HTTPException(422, "Choose a service from the menu, or give the custom request a title.")
    if not service_id and not details:
        raise HTTPException(422, "Describe the custom request in details.")
    note = _text(body.get("note"), NOTE_LIMIT, "note")
    timing = pv.normalize_timing(body.get("preferred_timing"))
    category = body.get("category")
    if category is not None and category not in pv.CATEGORIES:
        raise HTTPException(422, f"category must be one of: {', '.join(pv.CATEGORIES)}")
    now = _now()

    asked = {"service_id": service_id, "custom_title": None if service_id else custom_title,
             "details": details, "note": note, "preferred_timing": timing,
             "respond_by": _canonical_time(body.get("respond_by"))}
    if category is not None:   # left out, the listing's category was used; given, it must match
        asked["category"] = category

    async def replay(earlier: Dict[str, Any]) -> Dict[str, Any]:
        if not _same(earlier, listing_id, ids, asked):
            raise HTTPException(409, "That operation_id names another booking request.")
        return {**requester_view(await _settle(db, earlier)), "replayed": True}

    if operation_id:   # a retry returns what was made, without re-checking a deadline that has since moved on
        earlier = await db[COLLECTION].find_one({"requester_user_id": uid, "operation_id": operation_id}, {"_id": 0})
        if earlier:
            return await replay(earlier)

    listing = await pd.shown_listing(db, listing_id)
    if not listing:
        raise HTTPException(404, "Listing not found")
    provider = await _current_provider(db, listing["provider_user_id"])
    if not provider:
        raise HTTPException(404, "Listing not found")
    if not _taking(listing):
        raise HTTPException(409, NOT_TAKING)
    if category is not None and category not in CATEGORIES_FOR_LISTING.get(listing.get("category"), ()):
        raise HTTPException(422, "category is not one this provider's listing offers.")
    credentials = await pc.summary_for(db, provider["id"])
    if credentials.get("adverse"):
        raise HTTPException(409, ADVERSE_CREDENTIAL)

    horses = [await db.horses.find_one({"id": i}, {"_id": 0}) for i in ids]
    for horse in horses:
        if not horse or not await _owner_side(db, user, horse):
            raise HTTPException(404, "Horse not found")
    barn_id = horses[0].get("barn_id")
    if len({h.get("barn_id") for h in horses}) != 1:
        raise HTTPException(422, "One request covers horses in one barn.")
    if await stopped_as_a_minor(db, user, barn_id or ""):
        raise HTTPException(403, "A booking request comes from an adult owner.")
    ends = await pv.timing_ends(db, timing, barn_id)
    if ends is not None and ends <= now:
        raise HTTPException(422, "preferred_timing is in the past.")
    respond_by = _respond_by(body.get("respond_by"), now)

    service = None
    if service_id:
        if not psm.enabled():
            raise HTTPException(404, "That service is not on this provider's menu.")
        offered = await db[psm.SERVICES].find_one({"id": service_id, "provider_user_id": provider["id"],
                                                   "active": True}, {"_id": 0})
        if not offered:
            raise HTTPException(404, "That service is not on this provider's menu.")
        service, custom_title = psm._snapshot(offered), None

    granted = {g.get("horse_id") for g in await provider_grants(db, provider)}
    if all(i in granted for i in ids):
        raise HTTPException(409, ALREADY_WORKS)
    waiting = await db[COLLECTION].count_documents({"requester_user_id": uid, "provider_user_id": provider["id"],
                                                    "status": REQUESTED, "respond_by": {"$gt": now.isoformat()}})
    if waiting >= MAX_OPEN_PER_PROVIDER:
        raise HTTPException(409, f"You have {MAX_OPEN_PER_PROVIDER} requests waiting with this provider; withdraw "
                                 "one or wait for an answer.")

    ts = now.isoformat()
    row = {"id": f"pbk_{uuid.uuid4().hex[:24]}", "listing_id": listing["id"], "provider_user_id": provider["id"],
           "provider_name": (listing.get("public_fields") or {}).get("display_name") or provider.get("full_name"),
           "requester_user_id": uid, "requester_name": user.get("full_name"), "barn_id": barn_id,
           "horse_ids": ids, "horse_names": [h.get("name") for h in horses],
           "category": category or listing.get("category"), "service_id": service_id, "service": service,
           "custom_title": custom_title, "details": details, "note": note, "preferred_timing": timing,
           "respond_by": respond_by, "status": REQUESTED, "availability": UNKNOWN,
           "credentials_at_request": credentials, "decision": None, "lapsed_reason": None,
           "operation_id": operation_id, "version": 1, "created_at": ts, "updated_at": ts}
    await ensure_indexes(db)
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:   # the same operation raced in
        earlier = await db[COLLECTION].find_one({"requester_user_id": uid, "operation_id": operation_id}, {"_id": 0}) \
            if operation_id else None
        if not earlier:
            raise
        return await replay(earlier)
    return {**requester_view(row), "replayed": False}


# ---- standing and lapse (FF-27-AC013) -------------------------------------------------------------------------------

async def _lapse_reason(db, row: Dict[str, Any]) -> Optional[str]:
    if not await _current_provider(db, row.get("provider_user_id")):
        return "provider_not_current"
    requester = await db.users.find_one({"id": row.get("requester_user_id")}, {"_id": 0}) \
        if row.get("requester_user_id") else None
    if not requester or not principal_is_current(requester):
        return "requester_not_current"
    for horse_id in row.get("horse_ids") or []:
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        if not horse or horse.get("barn_id") != row.get("barn_id"):
            return "horse_moved"
        if not await _owner_side(db, requester, horse):
            return "requester_no_longer_owner_side"
    if await stopped_as_a_minor(db, requester, row.get("barn_id") or ""):
        return "requester_no_longer_owner_side"
    return None


async def _settle(db, row: Dict[str, Any]) -> Dict[str, Any]:
    """A waiting request whose standing is gone is marked lapsed, once; nothing else about it changes."""
    if status_of(row) != REQUESTED:
        return row
    reason = await _lapse_reason(db, row)
    if not reason:
        return row
    ts = _now().isoformat()
    done = await db[COLLECTION].update_one(
        {"id": row["id"], "status": REQUESTED, "version": row.get("version")},
        {"$set": {"status": LAPSED, "lapsed_reason": reason, "lapsed_at": ts, "updated_at": ts},
         "$inc": {"version": 1}})
    fresh = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})
    if done.modified_count == 1:
        # A lapse is a time-driven state change, not a person's decision; its evidence (status, lapsed_reason,
        # lapsed_at) is on the row from the fenced update above, so the audit row stays fail-open and never undoes
        # or hides it (lead, 22 Nov 2026; as provider_visit_requests._close_if_lapsed).
        from core import audit   # at call time: test harnesses stub core modules
        try:
            await audit.record(action="provider_booking_request.lapsed", user=SYSTEM_ACTOR,
                               barn_id=row.get("barn_id"), resource_type="provider_booking_request",
                               resource_id=row["id"],
                               metadata={"reason": reason, "provider_user_id": row.get("provider_user_id"),
                                         "requester_user_id": row.get("requester_user_id")})
        except Exception:  # noqa: BLE001 - the lapse stands
            logger.exception("lapse audit for booking request %s was not written", row["id"])
    return fresh or row


# ---- reading and answering ---------------------------------------------------------------------------------------

async def for_provider(db, user) -> List[Dict[str, Any]]:
    _require_provider(user)
    rows = await db[COLLECTION].find({"provider_user_id": user.get("id")}, {"_id": 0}) \
        .sort("created_at", -1).to_list(500)
    return [provider_view(await _settle(db, r)) for r in rows]


async def mine(db, user) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"requester_user_id": user.get("id")}, {"_id": 0}) \
        .sort("created_at", -1).to_list(500)
    return [requester_view(await _settle(db, r)) for r in rows]


async def get_mine(db, user, request_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": request_id, "requester_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Booking request not found")
    return requester_view(await _settle(db, row))


async def decline(db, user, request_id: str, *, reason: Any) -> Dict[str, Any]:
    _require_provider(user)
    why = _text(reason, REASON_LIMIT, "reason", required=True)
    row = await db[COLLECTION].find_one({"id": request_id, "provider_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Booking request not found")
    row = await _settle(db, row)
    if status_of(row) != REQUESTED:
        raise HTTPException(409, "This request is no longer waiting for an answer.")
    ts = _now().isoformat()
    result = await db[COLLECTION].update_one(
        {"id": request_id, "status": REQUESTED, "version": row.get("version"), "respond_by": {"$gt": ts}},
        {"$set": {"status": DECLINED, "decision": {"by": user.get("id"), "at": ts, "reason": why},
                  "updated_at": ts}, "$inc": {"version": 1}})
    if result.matched_count != 1:
        raise HTTPException(409, "This request changed meanwhile; reload it.")
    return provider_view(await db[COLLECTION].find_one({"id": request_id}, {"_id": 0}))


async def withdraw(db, user, request_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": request_id, "requester_user_id": user.get("id")}, {"_id": 0})
    if row:
        await _settle(db, row)   # a request whose standing is gone reads lapsed, as it would to the provider
    ts = _now().isoformat()
    result = await db[COLLECTION].update_one(
        {"id": request_id, "requester_user_id": user.get("id"), "status": REQUESTED, "respond_by": {"$gt": ts}},
        {"$set": {"status": WITHDRAWN, "withdrawn_at": ts, "updated_at": ts}, "$inc": {"version": 1}})
    if result.matched_count != 1:
        raise HTTPException(409, "Only your own waiting request can be withdrawn.")
    return requester_view(await db[COLLECTION].find_one({"id": request_id}, {"_id": 0}))
