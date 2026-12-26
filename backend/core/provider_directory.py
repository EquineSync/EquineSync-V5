"""The provider directory: opt-in listings, their revisions, neutral search,
held reviews and restriction records (FF-27-R001, R003, R004, R005, R011,
R012). Behind ``PROVIDER_FEATURES=directory``, off through the pilot.

Founder decision 27 Oct 2026 (FOUNDER_ROW_DECISIONS row 1, "Build dormant
now"): "Build the listing, revision and review records behind a switch now,
off through the pilot. Opt-in listings with neutral, explainable ordering (no
paid placement). Review and appeal rules still come to you before the switch
goes on." The pilot protocol's "no public directory"
(PILOT_EVIDENCE_PRIVACY_PROTOCOL.md:191) still holds: the switch stays off.
Canon, Search/Discovery V2.0: L1404 "Public discovery is opt-in, granular,
revocable"; L115 "neutral, explainable, and testable ranking"; L782 paid
placement needs separate founder authorization (none exists, so none here).

* **Opt-in, granular, revocable.** A provider writes a draft of allowlisted
  fields, each with its own ``public`` flag, and submits it. Only public
  fields of the published version are ever shown. The provider can withdraw
  at any time, whatever the listing's state: it leaves search at once, any
  draft or waiting version is cancelled (kept, marked withdrawn), and nothing
  (a later publish, a lifted restriction) puts it back until the provider
  submits again. A listing whose provider is no longer a current provider
  account is not shown (the one account rule, core/account_memberships.py).
* **Revisions.** Versions are draft, submitted, published, rejected or
  superseded. A submitted version is never edited. A platform reviewer
  publishes or rejects it (never their own); publishing a new version
  supersedes the old one. The reviewer's decision is recorded with a reason.
* **Listed only on the Provider plan** (FF-27-R001; the founder, 24 Dec 2026:
  "A listing is for Provider plan holders, trial included"). The plan is what
  ``core/provider_entitlements.py`` resolves (``premium``: active, trialing or
  past due, a held comp too); invited access is the free plan and is never
  listed. It is checked when a version is sent, again when it is published, and
  on every read of a shown listing, so a lapsed plan hides a published listing
  at once and the plan's return shows it again as published. A draft can be
  saved off the plan.
* **Neutral, explained search.** Signed-in users only while dormant (anonymous
  access is a switch-on decision). Filters: category and service-area state.
  One ordering, the case-folded display name in character-code order, then
  listing id, stated in every response with ``paid_placement: false``. Category comes from the provider's role
  (vet, farrier, other: the mapping FD-27 provider grants already use).
* **Reviews are held**, behind their own switch (``directory_reviews``) so
  turning listings on does not start collecting reviews. A signed-in user may
  leave a rating and text; each is stored as ``held`` and never shown in
  search or to the provider (a reviewer never reads reviews of their own
  listing). Review eligibility, moderation and publication are the founder's
  rules.
* **Restrictions are records.** A platform reviewer may restrict a listing
  with a reason and a notice the provider sees; it is hidden while
  restricted, and lifting it is recorded too. No reviewer decides, restricts,
  lifts or reads reviews of their own listing. Appeal rules are the founder's,
  so there is no appeal route.
* **The credential badge shows only reviewed credentials** (FF-27-R002; the
  founder, 24 Dec 2026: "The badge shows only reviewed credentials"). Each
  search result carries ``reviewed_credentials``: the provider's credentials
  whose effective status (``core/provider_credentials.py``, computed at read
  time) is verified, or verified with restrictions, marked as such. A claim
  still pending review, and an expired, suspended or revoked credential, never
  shows as a badge. None shows while ``PROVIDER_FEATURES`` omits
  ``credentials``. No number, evidence or reviewer.
* Booking (FF-27-R009) needs Scheduling's appointment model and is not here.
"""
from __future__ import annotations

import asyncio
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import provider_features
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current, without_terminated_principals
from core.provider_access import is_provider_user

FEATURE = "directory"
REVIEWS_FEATURE = "directory_reviews"
LISTINGS = "provider_listings"
VERSIONS = "provider_listing_versions"
REVIEWS = "provider_listing_reviews"
# Who reviews (founder, Q24-1, 15 Nov 2026: "platform only"): platform and super admins decide; support admins see
# the queue but don't decide. QUEUE_ROLES read the queue and a listing's reviews; DECIDER_ROLES make every decision.
QUEUE_ROLES = ("super_admin", "platform_admin", "support_admin")
DECIDER_ROLES = ("super_admin", "platform_admin")
CATEGORY_BY_ROLE = {"veterinarian": "vet", "farrier": "farrier", "service_provider": "other"}
CATEGORIES = ("vet", "farrier", "other")
TEXT_FIELDS = {"display_name": 120, "bio": 1000, "phone": 40, "email": 200, "website": 300}
LIST_FIELDS = {"services": (10, 80), "service_area_states": (60, 2)}
FIELDS = tuple(TEXT_FIELDS) + tuple(LIST_FIELDS)
ORDERING = {"basis": "display name (case-folded, character-code order), then listing id",
            "explanation": "Every listing that matches the filters is shown in the same alphabetical order "
                           "of its display name. Nothing is boosted, and there is no paid placement.",
            "paid_placement": False}
_STATE = re.compile(r"^[A-Z]{2}$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_WEBSITE = re.compile(r"^https?://[^\s/$.?#][^\s]*$", re.I)
_PRINCIPAL = {"_id": 0, "id": 1, "role": 1, "barn_id": 1, "account_status": 1, "status": 1,
              "role_status": 1, "disabled": 1}
# What core/provider_entitlements.py reads from a user row to resolve the Provider plan.
_PLAN_FIELDS = {"subscription_plan_code": 1, "membership_tier": 1, "subscription_status": 1}
# FF-27-R001 (the founder, 24 Dec 2026): a listing is for Provider plan holders, the trial included.
NOT_ON_PLAN = ("A directory listing is for providers on the Provider plan, the trial included. You can save a draft now "
               "and send it for review once you're on the plan.")
HIDDEN_OFF_PLAN = ("Hidden from search while you're not on the Provider plan. It shows again as published once you're "
                   "back on the plan.")
PUBLISH_OFF_PLAN = "The provider is not on the Provider plan, so this version can't be published. It stays waiting."


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def reviews_enabled(env=None) -> bool:
    return enabled(env) and provider_features.enabled(REVIEWS_FEATURE, env)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any, limit: int) -> Optional[str]:
    return (value.strip()[:limit] or None) if isinstance(value, str) else None


async def ensure_indexes(db) -> None:
    """Idempotent; called before each write so lifespan.py needs no edit."""
    await db[LISTINGS].create_index("id", unique=True, name="provider_listings_id")
    await db[LISTINGS].create_index("provider_user_id", unique=True, name="provider_listings_one_per_provider")
    await db[LISTINGS].create_index([("state", 1), ("sort_key", 1)], name="provider_listings_search")
    await db[VERSIONS].create_index("id", unique=True, name="provider_listing_versions_id")
    await db[VERSIONS].create_index([("listing_id", 1), ("number", -1)], name="provider_listing_versions_by_listing")
    await db[VERSIONS].create_index([("status", 1), ("submitted_at", 1)], name="provider_listing_versions_queue")
    await db[VERSIONS].create_index([("listing_id", 1), ("number", 1)], unique=True,
                                    name="provider_listing_versions_number")
    for status in ("draft", "submitted"):   # one draft and one waiting version per listing, even under concurrency
        await db[VERSIONS].create_index("listing_id", unique=True, partialFilterExpression={"status": status},
                                        name=f"provider_listing_versions_one_{status}")
    await db[REVIEWS].create_index("id", unique=True, name="provider_listing_reviews_id")
    await db[REVIEWS].create_index([("listing_id", 1), ("created_at", -1)], name="provider_listing_reviews_by_listing")


def _fields(raw: Any) -> Dict[str, Dict[str, Any]]:
    """Allowlisted fields, each ``{value, public}``. Unknown fields are refused."""
    if not isinstance(raw, dict) or not raw:
        raise HTTPException(422, "fields is an object of {value, public} entries.")
    unknown = set(raw) - set(FIELDS)
    if unknown:
        raise HTTPException(422, f"Unknown listing fields: {', '.join(sorted(unknown))}.")
    out: Dict[str, Dict[str, Any]] = {}
    for name, entry in raw.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("public"), bool):
            raise HTTPException(422, f"{name} needs a value and public: true or false.")
        if name in TEXT_FIELDS:
            raw_value = entry.get("value")
            value = _text(raw_value, 10_000)
            if not value:
                raise HTTPException(422, f"{name} needs a value.")
            if len(value) > TEXT_FIELDS[name]:
                raise HTTPException(422, f"{name} is at most {TEXT_FIELDS[name]} characters.")
            if name == "email" and not _EMAIL.match(value):
                raise HTTPException(422, "email is an email address.")
            if name == "website" and not _WEBSITE.match(value):
                raise HTTPException(422, "website is an http or https address.")
        else:
            most, length = LIST_FIELDS[name]
            items = entry.get("value")
            if not isinstance(items, list) or not 1 <= len(items) <= most:
                raise HTTPException(422, f"{name} is a list of 1 to {most} entries.")
            value = []
            for item in items:
                text = _text(item, 1000)
                if text and len(text) > 80:
                    raise HTTPException(422, f"Each {name} entry is at most 80 characters.")
                if name == "service_area_states":
                    text = text.upper() if text else None
                    if not text or not _STATE.match(text):
                        raise HTTPException(422, "service_area_states are two-letter state codes.")
                elif not text:
                    raise HTTPException(422, f"Each {name} entry needs text.")
                if text not in value:
                    value.append(text[:length] if name == "service_area_states" else text)
        out[name] = {"value": value, "public": entry["public"]}
    if not out.get("display_name", {}).get("public"):
        raise HTTPException(422, "A listing shows its display name: set display_name public.")
    return out


async def reviewed_credentials(db, provider_ids: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    """FF-27-R002: per provider, the credentials a platform reviewer checked against the licensing authority and that
    are current now. Built from ``provider_credentials.summary``, so the effective status is the one every other reader
    sees; only verified and verified-with-restrictions pass."""
    from core import provider_credentials as pc
    if not provider_ids or not pc.enabled():
        return {}
    rows = await db[pc.COLLECTION].find(
        {"provider_user_id": {"$in": list(provider_ids)}, "status": {"$nin": list(pc.HIDDEN_FROM_SUMMARY)},
         pc.DELETED_AT: None}, {"_id": 0}).sort("created_at", 1).to_list(None)
    now = pc.now_utc()
    out: Dict[str, List[Dict[str, Any]]] = {}
    for pid in provider_ids:
        items = pc.summary([r for r in rows if r.get("provider_user_id") == pid], now)["credentials"]
        out[pid] = [{"kind": item.get("kind"), "label": item.get("credential_label"),
                     "jurisdiction": item.get("jurisdiction"),
                     "restricted": item["status"] == pc.EFFECTIVE_RESTRICTED or bool(item.get("restricted")),
                     "expires_at": item.get("expires_at")}
                    for item in items if item.get("status") in (pc.EFFECTIVE_VERIFIED, pc.EFFECTIVE_RESTRICTED)]
    return out


def public_view(listing: Dict[str, Any]) -> Dict[str, Any]:
    """What search shows: the listing id, its category, and public fields only."""
    fields = listing.get("public_fields") or {}
    return {"listing_id": listing.get("id"), "category": listing.get("category"), **fields}


def _projection(fields: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    return {name: entry["value"] for name, entry in fields.items() if entry.get("public")}


async def _listing_for(db, user, *, create: bool = False) -> Optional[Dict[str, Any]]:
    uid = user.get("id")
    row = await db[LISTINGS].find_one({"provider_user_id": uid}, {"_id": 0})
    if row or not create:
        return row
    category = CATEGORY_BY_ROLE.get((user.get("role") or "").strip().lower(), "other")
    row = {"id": f"pls_{uuid.uuid4().hex[:24]}", "provider_user_id": uid, "category": category,
           "state": "unlisted", "published_version_id": None, "public_fields": None, "sort_key": None,
           "restrictions": [], "withdrawn": False, "revision": 1, "created_at": _now()}
    await ensure_indexes(db)
    try:
        await db[LISTINGS].insert_one(dict(row))
    except DuplicateKeyError:  # one listing per provider: a concurrent first save already made it
        row = await db[LISTINGS].find_one({"provider_user_id": uid}, {"_id": 0})
    return row


def _require_provider(user) -> None:
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")


async def on_plan(db, provider: Optional[Dict[str, Any]]) -> bool:
    """FF-27-R001: whether this provider's user row (read with ``_PLAN_FIELDS``) holds the Provider plan now."""
    if not provider:
        return False
    from core.provider_entitlements import resolve_provider_entitlements
    return bool((await resolve_provider_entitlements(db, provider)).get("premium"))


async def _plan_holder(db, user_id: Any) -> bool:
    row = await db.users.find_one({"id": user_id}, {**_PRINCIPAL, **_PLAN_FIELDS})
    return await on_plan(db, row)


async def save_draft(db, user, raw_fields: Any) -> Dict[str, Any]:
    _require_provider(user)
    fields = _fields(raw_fields)
    listing = await _listing_for(db, user, create=True)
    draft = await db[VERSIONS].find_one({"listing_id": listing["id"], "status": "draft"}, {"_id": 0})
    ts = _now()
    if draft:
        result = await db[VERSIONS].update_one({"id": draft["id"], "status": "draft"},
                                               {"$set": {"fields": fields, "updated_at": ts}})
        if result.matched_count != 1:
            raise HTTPException(409, "The draft was submitted meanwhile; reload it.")
        return await db[VERSIONS].find_one({"id": draft["id"]}, {"_id": 0})
    latest = await db[VERSIONS].find({"listing_id": listing["id"]}, {"_id": 0, "number": 1}) \
        .sort("number", -1).limit(1).to_list(1)
    row = {"id": f"plv_{uuid.uuid4().hex[:24]}", "listing_id": listing["id"], "provider_user_id": user.get("id"),
           "number": (latest[0]["number"] if latest else 0) + 1, "fields": fields, "status": "draft",
           "created_at": ts, "updated_at": ts, "submitted_at": None, "decision": None}
    try:
        await db[VERSIONS].insert_one(dict(row))
    except DuplicateKeyError:   # a concurrent save made the draft first
        raise HTTPException(409, "A draft was saved meanwhile; reload it.") from None
    return row


async def submit(db, user) -> Dict[str, Any]:
    _require_provider(user)
    listing = await _listing_for(db, user)
    draft = listing and await db[VERSIONS].find_one({"listing_id": listing["id"], "status": "draft"}, {"_id": 0})
    if not draft:
        raise HTTPException(409, "There is no draft to submit.")
    if await db[VERSIONS].find_one({"listing_id": listing["id"], "status": "submitted"}, {"_id": 1}):
        raise HTTPException(409, "A version is already waiting for review.")
    if not await _plan_holder(db, user.get("id")):
        raise HTTPException(403, NOT_ON_PLAN)
    from core.provider_client_decisions import _transaction

    async def send(session):
        # One transaction: the draft becomes the waiting version and, since submitting is opting in
        # again, the listing stops being withdrawn. Neither happens without the other.
        result = await db[VERSIONS].update_one({"id": draft["id"], "status": "draft"},
                                               {"$set": {"status": "submitted", "submitted_at": _now()}},
                                               session=session)
        if result.matched_count != 1:
            raise HTTPException(409, "The draft changed. Reload it and try again.")
        await db[LISTINGS].update_one({"id": listing["id"]},
                                      {"$set": {"withdrawn": False, "withdrawn_reason": None}, "$inc": {"revision": 1}},
                                      session=session)
    try:
        await _transaction(db, send)
    except DuplicateKeyError:   # a concurrent submit won
        raise HTTPException(409, "A version is already waiting for review.") from None
    return await db[VERSIONS].find_one({"id": draft["id"]}, {"_id": 0})


async def withdraw(db, user, *, reason: Optional[str] = None) -> Dict[str, Any]:
    """Revocable in every state: the listing leaves search at once, any draft or
    waiting version is cancelled (kept, marked withdrawn), and nothing puts it
    back until the provider submits again. Every version is kept. ``reason`` is
    set only by the platform (``provider_dormant``, core/provider_dormancy.py)."""
    _require_provider(user)
    listing = await _listing_for(db, user)
    if not listing:
        raise HTTPException(409, "There is no listing to withdraw.")
    if listing.get("withdrawn"):
        raise HTTPException(409, "The listing is already withdrawn.")
    from core.provider_client_decisions import _transaction
    ts = _now()
    updates: Dict[str, Any] = {"withdrawn": True, "withdrawn_at": ts, "withdrawn_reason": reason}
    if listing.get("state") == "listed":
        updates["state"] = "withdrawn"
    entries = [dict(r) for r in listing.get("restrictions") or [] if isinstance(r, dict)]
    active = next((r for r in reversed(entries) if r.get("state") == "active"), None)
    if active:
        # Withdrawn while restricted: lifting returns it to "withdrawn", even after a later submit.
        active["prior_state"] = "withdrawn"
        updates["restrictions"] = entries

    async def leave(session):
        # One transaction: the listing (fenced on its revision) and its waiting versions move together,
        # so a refused withdrawal has cancelled nothing.
        result = await db[LISTINGS].update_one({"id": listing["id"], "revision": listing.get("revision")},
                                               {"$set": updates, "$inc": {"revision": 1}}, session=session)
        if result.matched_count != 1:
            raise HTTPException(409, "The listing changed. Reload it and try again.")
        await db[VERSIONS].update_many({"listing_id": listing["id"], "status": {"$in": ["draft", "submitted"]}},
                                       {"$set": {"status": "withdrawn", "withdrawn_at": ts}}, session=session)
    await _transaction(db, leave)
    return await own(db, user)


async def own(db, user) -> Dict[str, Any]:
    _require_provider(user)
    listing = await _listing_for(db, user)
    if not listing:
        return {"listing": None, "versions": []}
    versions = await db[VERSIONS].find({"listing_id": listing["id"]}, {"_id": 0}).sort("number", -1).to_list(50)
    for version in versions:   # the provider sees the decision and its reason, not which reviewer made it
        if isinstance(version.get("decision"), dict):
            version["decision"] = {k: v for k, v in version["decision"].items() if k != "by"}
    restrictions = [{k: r.get(k) for k in ("state", "notice", "at", "lifted_at")}
                    for r in listing.get("restrictions") or [] if isinstance(r, dict)]
    shown = {k: listing.get(k) for k in ("id", "category", "state", "published_version_id", "public_fields",
                                         "withdrawn")}
    # FF-27-R001: added fields, so an older app's card reads the listing as before.
    planned = await _plan_holder(db, user.get("id"))
    words = None if planned else (HIDDEN_OFF_PLAN if listing.get("state") == "listed" else NOT_ON_PLAN)
    return {"listing": {**shown, "restrictions": restrictions}, "versions": versions,
            "on_provider_plan": planned, "plan_words": words}


async def decide(db, reviewer, version_id: str, *, decision: str, reason: Any) -> Dict[str, Any]:
    if decision not in ("publish", "reject"):
        raise HTTPException(422, "decision is publish or reject.")
    why = _text(reason, 1000)
    if not why:
        raise HTTPException(422, "Record the reason for the decision.")
    version = await db[VERSIONS].find_one({"id": version_id}, {"_id": 0})
    if not version:
        raise HTTPException(404, "Version not found.")
    if version.get("provider_user_id") == reviewer.get("id"):
        raise HTTPException(403, "A reviewer does not decide their own listing.")
    listing = await db[LISTINGS].find_one({"id": version.get("listing_id")}, {"_id": 0})
    if not listing:
        raise HTTPException(404, "Listing not found.")
    record = {"by": reviewer.get("id"), "at": _now(), "decision": decision, "reason": why}
    if decision == "reject":
        result = await db[VERSIONS].update_one({"id": version_id, "status": "submitted"},
                                               {"$set": {"status": "rejected", "decision": record}})
        if result.matched_count != 1:
            raise HTTPException(409, "Only a submitted version is decided.")
        return await db[VERSIONS].find_one({"id": version_id}, {"_id": 0})
    provider = await db.users.find_one({"id": version.get("provider_user_id")}, {**_PRINCIPAL, **_PLAN_FIELDS})
    if not principal_is_current(provider) or not is_provider_user(provider):
        raise HTTPException(409, "The provider's account is not a current provider account.")
    if not await on_plan(db, provider):
        raise HTTPException(409, PUBLISH_OFF_PLAN)
    from core.provider_client_decisions import _transaction
    previous = listing.get("published_version_id")

    async def publish(session):
        # One snapshot transaction: the version, the one it supersedes and the listing move together,
        # fenced on the listing's revision so a restriction or withdrawal in between wins. The
        # fields are read inside it, from the submitted version itself.
        current = await db[VERSIONS].find_one({"id": version_id, "status": "submitted"}, {"_id": 0},
                                              session=session)
        if not current:
            raise HTTPException(409, "Only a submitted version is decided.")
        shown = _projection(current.get("fields") or {})
        claimed = await db[VERSIONS].update_one({"id": version_id, "status": "submitted"},
                                                {"$set": {"status": "published", "decision": record}},
                                                session=session)
        moved = await db[LISTINGS].update_one(
            {"id": listing["id"], "revision": listing.get("revision"), "state": {"$ne": "restricted"},
             "withdrawn": {"$ne": True}},
            {"$set": {"state": "listed", "published_version_id": version_id, "public_fields": shown,
                      "sort_key": (shown.get("display_name") or "").casefold(), "published_at": record["at"]},
             "$inc": {"revision": 1}}, session=session)
        if claimed.matched_count != 1:
            raise HTTPException(409, "Only a submitted version is decided.")
        if moved.matched_count != 1:
            raise HTTPException(409, "The listing is restricted, withdrawn, or changed meanwhile; reload it.")
        if previous and previous != version_id:
            await db[VERSIONS].update_one({"id": previous, "status": "published"},
                                          {"$set": {"status": "superseded", "superseded_by": version_id}},
                                          session=session)
    await _transaction(db, publish)
    return await db[VERSIONS].find_one({"id": version_id}, {"_id": 0})


async def queue(db) -> List[Dict[str, Any]]:
    return await db[VERSIONS].find({"status": "submitted"}, {"_id": 0}).sort("submitted_at", 1).to_list(200)


async def restrict(db, reviewer, listing_id: str, *, reason: Any, notice: Any) -> Dict[str, Any]:
    why, told = _text(reason, 1000), _text(notice, 1000)
    if not why or not told:
        raise HTTPException(422, "A restriction records its reason and the notice the provider sees.")
    listing = await db[LISTINGS].find_one({"id": listing_id}, {"_id": 0})
    if not listing:
        raise HTTPException(404, "Listing not found")
    if listing.get("provider_user_id") == reviewer.get("id"):
        raise HTTPException(403, "A reviewer does not restrict their own listing.")
    if listing.get("state") == "restricted":
        raise HTTPException(409, "The listing is already restricted.")
    entry = {"state": "active", "reason": why, "notice": told, "by": reviewer.get("id"), "at": _now(),
             "prior_state": listing.get("state"), "appeal": "rules pending the founder's decision"}
    result = await db[LISTINGS].update_one(
        {"id": listing_id, "revision": listing.get("revision")},
        {"$set": {"state": "restricted"}, "$push": {"restrictions": entry}, "$inc": {"revision": 1}})
    if result.matched_count != 1:
        raise HTTPException(409, "The listing changed. Reload it and try again.")
    return await db[LISTINGS].find_one({"id": listing_id}, {"_id": 0})


async def lift(db, reviewer, listing_id: str, *, reason: Any) -> Dict[str, Any]:
    why = _text(reason, 1000)
    if not why:
        raise HTTPException(422, "Record why the restriction is lifted.")
    listing = await db[LISTINGS].find_one({"id": listing_id}, {"_id": 0})
    if not listing:
        raise HTTPException(404, "Listing not found")
    if listing.get("provider_user_id") == reviewer.get("id"):
        raise HTTPException(403, "A reviewer does not lift a restriction on their own listing.")
    if listing.get("state") != "restricted":
        raise HTTPException(409, "The listing is not restricted.")
    entries = [dict(r) for r in listing.get("restrictions") or [] if isinstance(r, dict)]
    active = next((r for r in reversed(entries) if r.get("state") == "active"), None)
    if not active:
        raise HTTPException(409, "The listing's restriction record cannot be read; it needs operator attention.")
    active.update({"state": "lifted", "lifted_at": _now(), "lifted_by": reviewer.get("id"), "lift_reason": why})
    # Back to what it was, except that a listing never returns to search without a published version.
    back = active.get("prior_state") if listing.get("published_version_id") else "unlisted"
    back = back if back in ("listed", "withdrawn", "unlisted") else "unlisted"
    if listing.get("withdrawn") and back == "listed":
        back = "withdrawn"        # withdrawn while restricted: lifting never puts it back in search
    result = await db[LISTINGS].update_one(
        {"id": listing_id, "revision": listing.get("revision")},
        {"$set": {"state": back, "restrictions": entries}, "$inc": {"revision": 1}})
    if result.matched_count != 1:
        raise HTTPException(409, "The listing changed. Reload it and try again.")
    return await db[LISTINGS].find_one({"id": listing_id}, {"_id": 0})


async def shown_listing(db, listing_id: Any) -> Optional[Dict[str, Any]]:
    """The listing if search shows it right now, else None: listed, with a published version, and its provider a
    current provider account on the Provider plan (the same rule as ``search``). Booking requests
    (core/provider_booking_requests.py) and reviews name only such a listing."""
    if not isinstance(listing_id, str):
        return None
    row = await db[LISTINGS].find_one({"id": listing_id, "state": "listed", "published_version_id": {"$ne": None}},
                                      {"_id": 0})
    if not row:
        return None
    provider = await db.users.find_one({"id": row.get("provider_user_id")},
                                       {**_PRINCIPAL, **PRINCIPAL_STATUS_PROJECTION, **_PLAN_FIELDS})
    if not provider or not principal_is_current(provider) or not is_provider_user(provider):
        return None
    if not await on_plan(db, provider):
        return None
    return row


async def search(db, *, category: Optional[str] = None, state: Optional[str] = None,
                 limit: int = 50, after: Optional[str] = None) -> Dict[str, Any]:
    query: Dict[str, Any] = {"state": "listed", "published_version_id": {"$ne": None}}
    if category is not None:
        if category not in CATEGORIES:
            raise HTTPException(422, f"category is one of: {', '.join(CATEGORIES)}")
        query["category"] = category
    if state is not None:
        code = state.strip().upper()
        if not _STATE.match(code):
            raise HTTPException(422, "state is a two-letter code.")
        query["public_fields.service_area_states"] = code   # only a provider who made their area public
    if after:
        key, _, lid = after.rpartition("|")     # ids never contain "|"; a display name may
        query["$or"] = [{"sort_key": {"$gt": key}}, {"sort_key": key, "id": {"$gt": lid}}]
    size = max(1, min(limit, 100))
    rows = await db[LISTINGS].find(query, {"_id": 0}).sort([("sort_key", 1), ("id", 1)]).to_list(size)
    nxt = f"{rows[-1].get('sort_key')}|{rows[-1].get('id')}" if len(rows) == size else None
    # A provider who is no longer a current account, or not on the Provider plan, is not shown (filtered after the
    # page, so a page may be short).
    current = set(await without_terminated_principals(db, [r.get("provider_user_id") for r in rows]))
    users = [u for u in await db.users.find(
        {"id": {"$in": sorted(current)}}, {"_id": 0, "id": 1, "role": 1, **_PLAN_FIELDS}).to_list(len(current) or 1)
        if is_provider_user(u)]
    planned = await asyncio.gather(*(on_plan(db, u) for u in users))
    providers = {u["id"] for u, yes in zip(users, planned) if yes}
    rows = [r for r in rows if r.get("provider_user_id") in providers]
    # FF-27-R002: an added field on each item, so an older app's page reads the results as before.
    badges = await reviewed_credentials(db, sorted({r.get("provider_user_id") for r in rows}))
    items = [{**public_view(r), "reviewed_credentials": badges.get(r.get("provider_user_id"), [])} for r in rows]
    return {"items": items, "ordering": ORDERING,
            "filters": {"category": category, "state": state}, "next": nxt}


async def leave_review(db, user, listing_id: str, *, rating: Any, text: Any) -> Dict[str, Any]:
    if isinstance(rating, bool) or not isinstance(rating, int) or not 1 <= rating <= 5:
        raise HTTPException(422, "rating is a whole number from 1 to 5.")
    body = _text(text, 2000)
    listing = await shown_listing(db, listing_id)   # FF-27-R001: a listing hidden from search takes no review
    if not listing:
        raise HTTPException(404, "Listing not found")
    if listing.get("provider_user_id") == user.get("id"):
        raise HTTPException(403, "A provider does not review their own listing.")
    earlier = await db[REVIEWS].find_one({"listing_id": listing_id, "author_user_id": user.get("id"),
                                         "superseded_by": None}, {"_id": 0, "id": 1})
    row = {"id": f"plr_{uuid.uuid4().hex[:24]}", "listing_id": listing_id, "author_user_id": user.get("id"),
           "rating": rating, "text": body, "status": "held", "superseded_by": None,
           "supersedes": earlier["id"] if earlier else None, "created_at": _now(),
           "note": "Held: review eligibility, moderation and publication rules are the founder's to set."}
    await ensure_indexes(db)
    await db[REVIEWS].insert_one(dict(row))
    if earlier:
        await db[REVIEWS].update_one({"id": earlier["id"]}, {"$set": {"superseded_by": row["id"]}})
    return row


async def my_reviews(db, user) -> List[Dict[str, Any]]:
    return await db[REVIEWS].find({"author_user_id": user.get("id")}, {"_id": 0}).sort("created_at", -1).to_list(200)


async def reviews_for(db, reviewer, listing_id: str) -> List[Dict[str, Any]]:
    listing = await db[LISTINGS].find_one({"id": listing_id}, {"_id": 0, "provider_user_id": 1})
    if not listing:
        raise HTTPException(404, "Listing not found")
    if listing.get("provider_user_id") == reviewer.get("id"):
        raise HTTPException(403, "A reviewer does not read reviews of their own listing.")
    return await db[REVIEWS].find({"listing_id": listing_id}, {"_id": 0}).sort("created_at", -1).to_list(500)
