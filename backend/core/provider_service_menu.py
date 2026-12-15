"""A provider's offered-service menu and client service requests (FF-46-R002).
Behind ``PROVIDER_FEATURES=service_menu``.

Founder decision 27 Oct 2026 (FOUNDER_ROW_DECISIONS Part C, superseding A13,
extending QR-076 to providers): "Seller = the provider now (a practice once
G8; the performer may then differ). Location: barn visit, clinic or mobile.
Price type: fixed, estimate or quote. Versioned terms text. The provider
reviews requests. Optional agreement link. A custom request is always
available, and a request never books or charges by itself."

* **The menu.** A provider keeps services: name, description, location type,
  price type (``fixed`` or ``estimate`` with an amount, ``quote`` without),
  an optional agreement link, and terms text that is versioned (changing it
  adds a version; earlier versions are kept). ``seller_kind`` is
  ``provider`` until practices open in G8. A service can be retired; it then
  leaves the menu but stays on the requests that named it.
* **Requests.** A horse's adult owner requests one of the provider's active
  services, or makes a custom request, which is always available. The request
  keeps a snapshot of the service as offered (name, location, price type and
  amount, terms version). The provider reviews it: accepts or declines, with
  a note. The client may withdraw while it is waiting.
* **Never a booking or a charge.** Nothing here creates a visit, an invoice or
  a payment; an accepted request is the provider's agreement to arrange the
  work through its normal flows.
"""
from __future__ import annotations

import math
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import provider_features
from core.account_memberships import principal_is_current
from core.leasee_grants import OWNER_LIST_FIELDS, is_owner_of
from core.minor_communication import resolve_minor_recipients
from core.provider_access import is_provider_user

FEATURE = "service_menu"
SERVICES = "provider_services"
REQUESTS = "provider_service_requests"
LOCATIONS = ("barn_visit", "clinic", "mobile")
PRICE_TYPES = ("fixed", "estimate", "quote")
PRICED = ("fixed", "estimate")
MAX_SERVICES = 100
MAX_TERMS_VERSIONS = 50
MAX_OPEN_REQUESTS = 20   # waiting requests one client holds with one provider
OPEN, WITHDRAWN = "submitted", "withdrawn"
# A request the server ends itself (FF-46-R002, the next change to this file, stores it). Nothing writes it yet: it is
# read here first, so the version before that change already serves such a row as it should (the lead, 15 Dec 2026).
CLOSED = "closed"   # served as WITHDRAWN (_served_status)
# What a deleted account's requests lose (forget_person). ``on_behalf_of_user_ids`` is that change's too.
CLEARED = {"requester_name": "Deleted User", "details": None, "custom_title": None, "on_behalf_of_user_ids": None}
PERSON_FIELDS = ("requester_user_id", "on_behalf_of_user_ids")
_URL = re.compile(r"^https?://[^\s/$.?#][^\s]*$", re.I)
_PRINCIPAL = {"_id": 0, "id": 1, "role": 1, "barn_id": 1, "full_name": 1, "account_status": 1, "status": 1,
              "role_status": 1, "disabled": 1}


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any, limit: int, field: str, *, required: bool = False) -> Optional[str]:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise HTTPException(422, f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise HTTPException(422, f"{field} is text.")
    text = value.strip()
    if len(text) > limit:
        raise HTTPException(422, f"{field} is at most {limit} characters.")
    return text


def _amount_cents(value: Any) -> int:
    # The range checks come first: math.isfinite overflows on an int too large for a float.
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0 or value > 1_000_000 \
            or not math.isfinite(value):
        raise HTTPException(422, "price is an amount above zero.")
    cents = int(round(float(value) * 100))
    if cents < 1:   # checked after rounding, so 0.001 is not stored as a zero price
        raise HTTPException(422, "price is an amount above zero.")
    return cents


async def ensure_indexes(db) -> None:
    """Idempotent; called before each write so lifespan.py needs no edit."""
    await db[SERVICES].create_index("id", unique=True, name="provider_services_id")
    await db[SERVICES].create_index([("provider_user_id", 1), ("active", 1)], name="provider_services_by_provider")
    await db[REQUESTS].create_index("id", unique=True, name="provider_service_requests_id")
    await db[REQUESTS].create_index([("provider_user_id", 1), ("created_at", -1)],
                                    name="provider_service_requests_by_provider")
    await db[REQUESTS].create_index([("requester_user_id", 1), ("created_at", -1)],
                                    name="provider_service_requests_by_requester")
    await db[REQUESTS].create_index([("requester_user_id", 1), ("operation_id", 1)], unique=True,
                                    partialFilterExpression={"operation_id": {"$type": "string"}},
                                    name="provider_service_requests_operation")


def _fields(body: Dict[str, Any], *, partial: bool = False) -> Dict[str, Any]:
    """The service's own fields; on an edit, only those sent."""
    out: Dict[str, Any] = {}
    if not partial or "name" in body:
        out["name"] = _text(body.get("name"), 120, "name", required=True)
    if not partial or "description" in body:
        out["description"] = _text(body.get("description"), 2000, "description")
    if not partial or "location_type" in body:
        if body.get("location_type") not in LOCATIONS:
            raise HTTPException(422, f"location_type is one of: {', '.join(LOCATIONS)}")
        out["location_type"] = body["location_type"]
    if not partial or "agreement_link" in body:
        link = _text(body.get("agreement_link"), 500, "agreement_link")
        if link and not _URL.match(link):
            raise HTTPException(422, "agreement_link is an http or https address.")
        out["agreement_link"] = link
    if not partial or "price_type" in body or "price" in body:
        price_type = body.get("price_type")
        if price_type not in PRICE_TYPES:
            raise HTTPException(422, f"price_type is one of: {', '.join(PRICE_TYPES)}")
        if price_type in PRICED:
            out["price_cents"] = _amount_cents(body.get("price"))
        elif body.get("price") is not None:
            raise HTTPException(422, "A quote has no price until the provider quotes it.")
        else:
            out["price_cents"] = None
        out["price_type"] = price_type
    return out


def _require_provider(user) -> None:
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")


def _versions(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    stored = row.get("terms_versions")
    return [t for t in stored if isinstance(t, dict)] if isinstance(stored, list) else []


def _view(row: Dict[str, Any]) -> Dict[str, Any]:
    current = next((t for t in _versions(row) if t.get("version") == row.get("terms_version")), None)
    keys = ("id", "provider_user_id", "seller_kind", "seller_id", "name", "description", "location_type",
            "price_type", "price_cents", "agreement_link", "active", "terms_version", "revision", "created_at",
            "updated_at")
    return {**{k: row.get(k) for k in keys}, "terms": current.get("text") if current else None}


async def create_service(db, user, body: Dict[str, Any]) -> Dict[str, Any]:
    _require_provider(user)
    fields = _fields(body)
    terms = _text(body.get("terms"), 10_000, "terms", required=True)
    uid = user.get("id")
    if await db[SERVICES].count_documents({"provider_user_id": uid, "active": True}) >= MAX_SERVICES:
        raise HTTPException(409, f"A menu holds at most {MAX_SERVICES} active services.")
    ts = _now()
    row = {"id": f"psv_{uuid.uuid4().hex[:24]}", "provider_user_id": uid, "seller_kind": "provider", "seller_id": uid,
           **fields, "terms_version": 1, "terms_versions": [{"version": 1, "text": terms, "at": ts}],
           "active": True, "revision": 1, "created_at": ts, "updated_at": ts}
    await ensure_indexes(db)
    await db[SERVICES].insert_one(dict(row))
    return _view(row)


async def _own_service(db, user, service_id: str) -> Dict[str, Any]:
    _require_provider(user)
    row = await db[SERVICES].find_one({"id": service_id, "provider_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Service not found")
    return row


async def update_service(db, user, service_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    row = await _own_service(db, user, service_id)
    if not row.get("active"):
        raise HTTPException(409, "A retired service is not edited; add a new one.")
    if body.get("revision") is not None and body.get("revision") != row.get("revision"):
        raise HTTPException(409, "The service changed. Reload it and try again.")
    updates = _fields({k: v for k, v in body.items() if k not in ("terms", "revision")}, partial=True)
    push: Dict[str, Any] = {}
    if "terms" in body:
        text = _text(body.get("terms"), 10_000, "terms", required=True)
        versions = _versions(row)
        current = next((t for t in versions if t.get("version") == row.get("terms_version")), {})
        if text != current.get("text"):   # a new terms version only when the text changes; earlier ones are kept
            if len(versions) >= MAX_TERMS_VERSIONS:
                raise HTTPException(409, f"A service keeps at most {MAX_TERMS_VERSIONS} terms versions.")
            version = max([row.get("terms_version") if isinstance(row.get("terms_version"), int) else 0]
                          + [t.get("version") for t in versions if isinstance(t.get("version"), int)]) + 1
            updates["terms_version"] = version
            entry = {"version": version, "text": text, "at": _now()}
            if isinstance(row.get("terms_versions"), list):
                push = {"terms_versions": entry}
            else:   # a malformed stored value cannot take a $push; keep what is readable and add the new one
                updates["terms_versions"] = versions + [entry]
    if not updates:
        return _view(row)
    updates["updated_at"] = _now()
    update: Dict[str, Any] = {"$set": updates, "$inc": {"revision": 1}}
    if push:
        update["$push"] = push
    result = await db[SERVICES].update_one({"id": service_id, "revision": row.get("revision")}, update)
    if result.matched_count != 1:
        raise HTTPException(409, "The service changed. Reload it and try again.")
    return _view(await db[SERVICES].find_one({"id": service_id}, {"_id": 0}))


async def retire_service(db, user, service_id: str) -> Dict[str, Any]:
    """Idempotent: ``_retired_now`` is false when the service was already retired, so it is audited once."""
    row = await _own_service(db, user, service_id)
    result = await db[SERVICES].update_one({"id": service_id, "active": True},
                                           {"$set": {"active": False, "retired_at": _now()},
                                            "$inc": {"revision": 1}})
    view = _view(await db[SERVICES].find_one({"id": row["id"]}, {"_id": 0}))
    return {**view, "_retired_now": result.modified_count == 1}


async def own_menu(db, user) -> List[Dict[str, Any]]:
    _require_provider(user)
    rows = await db[SERVICES].find({"provider_user_id": user.get("id")}, {"_id": 0}) \
        .sort([("active", -1), ("created_at", -1)]).to_list(MAX_SERVICES * 4)   # active, then newest, first
    return [_view(r) for r in rows]


async def _current_provider(db, provider_user_id: str) -> Dict[str, Any]:
    provider = await db.users.find_one({"id": provider_user_id}, _PRINCIPAL)
    if not provider or not principal_is_current(provider) or not is_provider_user(provider):
        raise HTTPException(404, "Provider not found")
    return provider


async def public_menu(db, provider_user_id: str) -> Dict[str, Any]:
    """What a client sees: the provider's active services and the custom request, always."""
    provider = await _current_provider(db, provider_user_id)
    rows = await db[SERVICES].find({"provider_user_id": provider_user_id, "active": True}, {"_id": 0}) \
        .sort("created_at", 1).to_list(MAX_SERVICES)
    return {"provider": {"id": provider["id"], "name": provider.get("full_name")},
            "services": [_view(r) for r in rows],
            "custom_request": {"available": True,
                               "note": "Describe what you need; the provider reviews it like any request."}}


def _snapshot(service: Dict[str, Any]) -> Dict[str, Any]:
    view = _view(service)
    keys = ("id", "name", "location_type", "price_type", "price_cents", "agreement_link", "terms_version", "terms",
            "seller_kind", "seller_id")
    return {k: view.get(k) for k in keys}


# Who may request, in two steps that request_service runs in this order with its replay and provider lookup
# between them, and that request_eligibility runs together for the screen: each check is written once.
async def _requester_allowed(db, user) -> None:
    if is_provider_user(user):
        raise HTTPException(403, "A provider does not request a provider's services here.")
    if await resolve_minor_recipients(db, barn_id=user.get("barn_id"), user_ids=[user.get("id")]):
        raise HTTPException(403, "A minor's request is made by a guardian, which is not built yet.")


async def _requester_horse(db, user, horse_id: Any) -> Dict[str, Any]:
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
    if not horse or not _owns(user, horse):
        raise HTTPException(404, "Horse not found")
    return horse


async def request_eligibility(db, user, horse_id: Any) -> Dict[str, Any]:
    """Whether this person may request a provider's service for this horse: the same checks, statuses and words
    as request_service. Read-only; a refusal is raised exactly as a request would be refused."""
    await _requester_allowed(db, user)
    horse = await _requester_horse(db, user, horse_id)
    return {"horse_id": horse["id"], "may_request": True}


async def request_service(db, user, provider_user_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    uid = user.get("id")
    await _requester_allowed(db, user)
    operation_id = _text(body.get("operation_id"), 120, "operation_id")
    if operation_id:
        earlier = await db[REQUESTS].find_one({"requester_user_id": uid, "operation_id": operation_id}, {"_id": 0})
        if earlier:
            return _replay(earlier, provider_user_id, body)
    provider = await _current_provider(db, provider_user_id)
    horse = await _requester_horse(db, user, body.get("horse_id"))
    details = _text(body.get("details"), 4000, "details")
    service_id = body.get("service_id")
    if service_id:
        service = await db[SERVICES].find_one({"id": service_id, "provider_user_id": provider_user_id,
                                               "active": True}, {"_id": 0})
        if not service:
            raise HTTPException(404, "That service is not on this provider's menu.")
        snapshot, custom = _snapshot(service), None
    else:   # the custom request, always available
        title = _text(body.get("custom_title"), 200, "custom_title", required=True)
        if not details:
            raise HTTPException(422, "Describe the custom request in details.")
        snapshot, custom = None, title
    if await db[REQUESTS].count_documents({"requester_user_id": uid, "provider_user_id": provider["id"],
                                           "status": OPEN}) >= MAX_OPEN_REQUESTS:
        raise HTTPException(409, f"You have {MAX_OPEN_REQUESTS} requests waiting with this provider; "
                                 "withdraw one or wait for a decision.")
    ts = _now()
    row = {"id": f"psr_{uuid.uuid4().hex[:24]}", "provider_user_id": provider["id"],
           "provider_name": provider.get("full_name"), "service_id": service_id or None, "service": snapshot,
           "custom_title": custom, "horse_id": horse["id"], "horse_name": horse.get("name"),
           "barn_id": horse.get("barn_id"), "requester_user_id": uid, "requester_name": user.get("full_name"),
           "details": details, "status": OPEN, "decision": None, "operation_id": operation_id, "revision": 1,
           "created_at": ts, "updated_at": ts}
    await ensure_indexes(db)
    try:
        await db[REQUESTS].insert_one(dict(row))
    except DuplicateKeyError:   # a concurrent retry with the same operation_id wrote it first
        earlier = await db[REQUESTS].find_one({"requester_user_id": uid, "operation_id": operation_id}, {"_id": 0})
        return _replay(earlier, provider_user_id, body)
    return {**row, "_created": True}


def _replay(earlier: Dict[str, Any], provider_user_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """A retry returns the earlier request only when it asked for the same thing."""
    same = (earlier.get("provider_user_id") == provider_user_id and earlier.get("horse_id") == body.get("horse_id")
            and (earlier.get("service_id") or None) == (body.get("service_id") or None)
            and (earlier.get("custom_title") or None) == (None if body.get("service_id") else
                                                          _text(body.get("custom_title"), 200, "custom_title"))
            and (earlier.get("details") or None) == _text(body.get("details"), 4000, "details"))
    if not same:
        raise HTTPException(409, "This operation_id was used for a different request.")
    return {**earlier, "_created": False}


def _owns(user, horse: Dict[str, Any]) -> bool:
    # A stored owner list that is not a list is ignored (a string would match a substring); the
    # scalar owner fields still count.
    clean = {k: v for k, v in horse.items() if k not in OWNER_LIST_FIELDS or isinstance(v, list)}
    return is_owner_of(user, clean)


_NEVER_SHOWN = ("_id", "operation_id", "requested_through", "on_behalf_of_user_ids", "closed_reason", "closed_at")


def _served_status(row: Dict[str, Any]) -> Any:
    """Every reader is served one status for a request that ended without an answer. The stored row keeps its own."""
    return WITHDRAWN if row.get("status") == CLOSED else row.get("status")


def provider_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return _request_view(row, for_provider=True)


def _request_view(row: Dict[str, Any], *, for_provider: bool = False) -> Dict[str, Any]:
    hidden = _NEVER_SHOWN + (("barn_id",) if for_provider else ())
    return {**{k: v for k, v in row.items() if k not in hidden}, "status": _served_status(row)}


async def provider_requests(db, user, *, status: Optional[str] = None) -> List[Dict[str, Any]]:
    _require_provider(user)
    query: Dict[str, Any] = {"provider_user_id": user.get("id")}
    if status:
        query["status"] = {"$in": [WITHDRAWN, CLOSED]} if status == WITHDRAWN else status
    rows = await db[REQUESTS].find(query, {"_id": 0}).sort("created_at", -1).to_list(500)
    return [_request_view(r, for_provider=True) for r in rows if not status or _served_status(r) == status]


async def my_requests(db, user) -> List[Dict[str, Any]]:
    rows = await db[REQUESTS].find({"requester_user_id": user.get("id")}, {"_id": 0}) \
        .sort("created_at", -1).to_list(500)
    return [_request_view(r) for r in rows]


async def decide(db, user, request_id: str, *, decision: str, note: Any) -> Dict[str, Any]:
    """The provider reviews a request. Accepting books nothing and charges nothing."""
    _require_provider(user)
    if decision not in ("accept", "decline"):
        raise HTTPException(422, "decision is accept or decline.")
    text = _text(note, 2000, "note")
    if decision == "decline" and not text:
        raise HTTPException(422, "Give the client a reason for declining.")
    row = await db[REQUESTS].find_one({"id": request_id, "provider_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Request not found")
    status = "accepted" if decision == "accept" else "declined"
    result = await db[REQUESTS].update_one(
        {"id": request_id, "status": OPEN},
        {"$set": {"status": status, "decision": {"by": user.get("id"), "at": _now(), "note": text},
                  "updated_at": _now()}, "$inc": {"revision": 1}})
    if result.matched_count != 1:
        raise HTTPException(409, "This request has already been decided or withdrawn.")
    return _request_view(await db[REQUESTS].find_one({"id": request_id}, {"_id": 0}))   # the route trims it


async def withdraw(db, user, request_id: str) -> Dict[str, Any]:
    result = await db[REQUESTS].update_one(
        {"id": request_id, "requester_user_id": user.get("id"), "status": OPEN},
        {"$set": {"status": WITHDRAWN, "updated_at": _now()}, "$inc": {"revision": 1}})
    if result.matched_count != 1:
        raise HTTPException(409, "Only your own waiting request can be withdrawn.")
    return _request_view(await db[REQUESTS].find_one({"id": request_id}, {"_id": 0}))


def unforgotten(people: Any) -> Dict[str, Any]:
    """The requests still to clear for ``people``, a deleted account's id or a filter on one: their own that still hold
    their words or still wait, and any made for them."""
    left = [{"status": OPEN}, *({field: {"$ne": value}} for field, value in CLEARED.items())]
    return {"$or": [{"requester_user_id": people, "$or": left}, {"on_behalf_of_user_ids": people}]}


async def forget_person(db, uid: str) -> None:
    """Clear a person whose account is being deleted, whether or not the feature is on. A waiting request is withdrawn
    in the same write, on the status a decision also asks for, so a provider answering at that moment either wins or
    gets the normal refusal. An answered one keeps its answer. The service, the horse and the dates stay with the
    provider. ``requester_user_id`` stays: the hourly pass and the legal holds find the rows by it."""
    await db[REQUESTS].update_many(
        {"requester_user_id": uid, "status": OPEN},
        {"$set": {**CLEARED, "status": WITHDRAWN, "updated_at": _now()}, "$inc": {"revision": 1}})
    await db[REQUESTS].update_many(
        {"requester_user_id": uid, "$or": [{field: {"$ne": value}} for field, value in CLEARED.items()]},
        {"$set": CLEARED})
    await db[REQUESTS].update_many({"on_behalf_of_user_ids": uid}, {"$pull": {"on_behalf_of_user_ids": uid}})
