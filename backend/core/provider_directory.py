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
* **Reviews** (FF-27-R005; the founder, 24 Dec 2026: "only a person with a
  completed visit or a paid invoice with that provider may review", and "every
  review is held until a platform admin publishes it"), behind their own switch
  (``directory_reviews``) so turning listings on does not start collecting
  reviews. Checked when the review is sent, against the records themselves
  (``review_basis``): the payer of one of the provider's paid invoices (paid or
  partly refunded, never void or fully refunded), as the invoice's own access
  rule reads its payer; or, for anyone but barn staff, the owner side of a horse
  (``barn_scope.own_horse_ids``) whose latest result on one of the provider's
  visits reads completed. Staff count only as a payer. Only an adult account
  reviews (``billing_age.eligible``: an unknown age is refused), and each person
  leaves one review of a listing. A review is held until a platform admin
  publishes or rejects it with a reason (both kept), never on their own listing
  and never their own review. A published review shows its rating, its words
  and the month it was written: no name, no horse. Only the admins who moderate
  see who wrote one; the writer sees the decision and its reason, not who made it.
* **Restrictions are records.** A platform reviewer may restrict a listing
  with a reason and a notice the provider sees; it is hidden while
  restricted, and lifting it is recorded too. No reviewer decides, restricts,
  lifts or reads reviews of their own listing.
* **Appeals** (FF-27-R011; the founder, 24 Dec 2026: "one written appeal per
  restriction or rejected review, decided by a different admin than the one who
  decided first. A second appeal is refused. Record both decisions with
  reasons."). The provider appeals a restriction in force; the writer appeals a
  review that wasn't published. Each is appealed once, held by the appeal's own
  key, so two sends at once store one. A platform admin decides it with a
  reason: never the admin who made the first decision, never on their own
  listing and never their own appeal. Overturning lifts the restriction, or
  publishes the review, in the same transaction as the decision; upholding
  changes nothing else. The first decision stays as it was recorded. A rejected
  listing version is edited and sent again, not appealed, and a request to take
  down a published review is a report, not an appeal.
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
from core.barn_scope import is_barn_staff, own_horse_ids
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
REVIEW_HELD, REVIEW_PUBLISHED, REVIEW_REJECTED = "held", "published", "rejected"
# FF-27-R005: an invoice counts once paid, while it is neither void nor fully refunded (a full refund reads "refunded",
# core/legacy_processor_refunds.py; a part refund "partially_refunded").
PAID_INVOICE_STATUSES = ("paid", "partially_refunded")
REVIEW_NOT_ADULT = "Only an adult account can leave a review."
REVIEW_NOT_ELIGIBLE = ("You can review a provider once they've completed a visit with one of your horses, or once you've "
                       "paid one of their invoices.")
REVIEW_ALREADY = "You've already reviewed this provider. Each person leaves one review of a listing."
REVIEW_UNCHECKED = ("This review was left before a review needed a completed visit or a paid invoice, so it can't be "
                    "published.")
# FF-27-R011: appeals. One per restriction and one per rejected review, keyed by what is appealed.
APPEALS = "provider_directory_appeals"
APPEAL_WAITING, APPEAL_UPHELD, APPEAL_OVERTURNED = "waiting", "upheld", "overturned"
APPEAL_CLOSED = "closed"   # shown, never stored: a waiting appeal whose restriction was lifted another way
APPEAL_TEXT_NEEDED = "Write your appeal: what you'd like a platform admin to know."
RESTRICTION_APPEAL_ALREADY = "You've already appealed this restriction. Each restriction is appealed once."
REVIEW_APPEAL_ALREADY = "You've already appealed this decision. Each review is appealed once."
NOTHING_TO_APPEAL = "Your listing isn't restricted, so there's nothing to appeal."
REVIEW_NOT_REJECTED = "Only a review that wasn't published can be appealed."
REVIEW_APPEAL_UNCHECKED = ("This review was left before a review needed a completed visit or a paid invoice, so it can't "
                           "be published, and an appeal can't change that.")
APPEAL_SAME_ADMIN = "The admin who made the first decision doesn't decide its appeal. Another platform admin does."
APPEAL_LIFTED = "The restriction was lifted meanwhile, so the appeal has nothing left to decide."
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
    await db[REVIEWS].create_index([("status", 1), ("created_at", 1)], name="provider_listing_reviews_queue")
    await db[APPEALS].create_index("id", unique=True, name="provider_directory_appeals_id")
    await db[APPEALS].create_index([("status", 1), ("sent_at", 1)], name="provider_directory_appeals_queue")
    await db[APPEALS].create_index([("listing_id", 1), ("kind", 1)], name="provider_directory_appeals_by_listing")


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
    entries = listing.get("restrictions") or []
    appeals = await _appeals_by_subject(db, "restriction", listing["id"])
    # FF-27-R011: each restriction with its appeal, if any (`index` is its place in the record, which only grows).
    restrictions = [{**{k: r.get(k) for k in ("state", "notice", "at", "lifted_at")}, "index": n,
                     "appeal": _appellant_view(appeals.get(n), open_=r.get("state") == "active")}
                    for n, r in enumerate(entries) if isinstance(r, dict)]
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
             "prior_state": listing.get("state")}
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
    back, entries = _lifted(listing, reviewer, why)
    result = await db[LISTINGS].update_one(
        {"id": listing_id, "revision": listing.get("revision")},
        {"$set": {"state": back, "restrictions": entries}, "$inc": {"revision": 1}})
    if result.matched_count != 1:
        raise HTTPException(409, "The listing changed. Reload it and try again.")
    return await db[LISTINGS].find_one({"id": listing_id}, {"_id": 0})


def _active_restriction(listing: Dict[str, Any]) -> Optional[int]:
    """Where the restriction in force sits in the listing's record, or None."""
    entries = listing.get("restrictions") or []
    return next((n for n in range(len(entries) - 1, -1, -1)
                 if isinstance(entries[n], dict) and entries[n].get("state") == "active"), None)


def _lifted(listing: Dict[str, Any], reviewer, why: str, *, appeal_id: Optional[str] = None):
    """The state and restriction record a listing has once its restriction in force is lifted (lift, and an
    overturned appeal)."""
    entries = [dict(r) if isinstance(r, dict) else r for r in listing.get("restrictions") or []]
    n = _active_restriction(listing)
    if n is None:
        raise HTTPException(409, "The listing's restriction record cannot be read; it needs operator attention.")
    active = entries[n]
    active.update({"state": "lifted", "lifted_at": _now(), "lifted_by": reviewer.get("id"), "lift_reason": why})
    if appeal_id:
        active["lifted_by_appeal"] = appeal_id
    # Back to what it was, except that a listing never returns to search without a published version.
    back = active.get("prior_state") if listing.get("published_version_id") else "unlisted"
    back = back if back in ("listed", "withdrawn", "unlisted") else "unlisted"
    if listing.get("withdrawn") and back == "listed":
        back = "withdrawn"        # withdrawn while restricted: lifting never puts it back in search
    return back, entries   # every entry kept in place: an appeal names its restriction by position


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
    return {"items": [public_view(r) for r in rows], "ordering": ORDERING,
            "filters": {"category": category, "state": state}, "next": nxt}


async def review_basis(db, user, provider_user_id: Any) -> Optional[str]:
    """Why this person may review this provider now, or None (FF-27-R005). The caller has checked they are an adult.

    ``paid_invoice``: they are the payer of one of the provider's paid invoices, as the invoice's own access rule reads
    its payer (core/provider_payer_designation.provider_invoice_access: the designated payer while that holds, else the
    horse owner). ``completed_visit``: anyone but barn staff, on the owner side of a horse (``own_horse_ids``) whose
    latest result on one of the provider's visits, not cancelled, reads completed. A correction that undoes the result
    undoes the basis. Staff count only as a payer."""
    from core import provider_payer_designation as ppd   # read when used: it imports the billing modules
    paid = await ppd.visible_provider_invoices(
        db, user, {"provider_user_id": provider_user_id, "status": {"$in": list(PAID_INVOICE_STATUSES)}})
    if any((row.get("payer_access") or {}).get("access") == "payer" for row in paid):
        return "paid_invoice"
    if is_barn_staff(user):
        return None
    horses = await own_horse_ids(db, user)
    if not horses:
        return None
    from core.provider_visits import latest_results
    visits = await db.provider_visits.find(
        {"provider_user_id": provider_user_id, "horse_ids": {"$in": horses}, "status": {"$ne": "cancelled"},
         "results": {"$elemMatch": {"horse_id": {"$in": horses}, "outcome": "completed"}}},
        {"_id": 0, "results": 1}).to_list(200)
    if any((latest_results(visit).get(horse) or {}).get("outcome") == "completed"
           for visit in visits for horse in horses):
        return "completed_visit"
    return None


async def leave_review(db, user, listing_id: str, *, rating: Any, text: Any) -> Dict[str, Any]:
    if isinstance(rating, bool) or not isinstance(rating, int) or not 1 <= rating <= 5:
        raise HTTPException(422, "rating is a whole number from 1 to 5.")
    body = _text(text, 2000)
    listing = await shown_listing(db, listing_id)   # FF-27-R001: a listing hidden from search takes no review
    if not listing:
        raise HTTPException(404, "Listing not found")
    provider_id = listing.get("provider_user_id")
    if provider_id == user.get("id"):
        raise HTTPException(403, "A provider does not review their own listing.")
    if await db[REVIEWS].find_one({"listing_id": listing_id, "author_user_id": user.get("id")}, {"_id": 1}):
        raise HTTPException(409, REVIEW_ALREADY)   # one review per person per listing, a review from before included
    from core import billing_access, billing_age   # read when used, as the payer rule does
    if billing_access.is_minor_account(user) or not await billing_age.eligible(db, user):
        raise HTTPException(403, REVIEW_NOT_ADULT)
    basis = await review_basis(db, user, provider_id)
    if not basis:
        raise HTTPException(403, REVIEW_NOT_ELIGIBLE)
    row = {"id": f"plr_{uuid.uuid4().hex[:24]}", "listing_id": listing_id, "provider_user_id": provider_id,
           "author_user_id": user.get("id"), "rating": rating, "text": body, "status": REVIEW_HELD, "basis": basis,
           "created_at": _now(), "decisions": []}
    await ensure_indexes(db)
    try:   # the key is the rule: two sends at once store one review
        await db[REVIEWS].insert_one({"_id": f"one:{listing_id}:{user.get('id')}", **row})
    except DuplicateKeyError:
        raise HTTPException(409, REVIEW_ALREADY) from None
    return row


def _writer_view(row: Dict[str, Any]) -> Dict[str, Any]:
    """The writer's own review: the decision and its reason, never which admin made it (as for listing versions)."""
    decisions = [d for d in row.pop("decisions", None) or [] if isinstance(d, dict)]
    last = decisions[-1] if decisions else None
    row.pop("basis", None)
    row["decision"] = {"decision": last.get("decision"), "reason": last.get("reason"), "at": last.get("at")} if last else None
    return row


async def my_reviews(db, user) -> List[Dict[str, Any]]:
    rows = await db[REVIEWS].find({"author_user_id": user.get("id")}, {"_id": 0}).sort("created_at", -1).to_list(200)
    found = await db[APPEALS].find({"kind": "review", "subject": {"$in": [r.get("id") for r in rows]},
                                    "appellant_user_id": user.get("id")}, {"_id": 0}).to_list(len(rows) or 1)
    appeals = {a.get("subject"): a for a in found}
    out = []
    for row in rows:
        appeal = appeals.get(row.get("id"))
        # FF-27-R011: a review that wasn't published may be appealed once, unless an appeal can't publish it.
        appealable = row.get("status") == REVIEW_REJECTED and not appeal and bool(row.get("basis"))
        out.append({**_writer_view(row), "appeal": _appellant_view(appeal, open_=True), "appealable": appealable})
    return out


async def published_reviews(db, listing_id: Any) -> List[Dict[str, Any]]:
    """A listing's published reviews while search shows it, newest first: the rating, the words and the month written.
    No name, no horse and no id: nothing that says who wrote it."""
    if not await shown_listing(db, listing_id):
        raise HTTPException(404, "Listing not found")
    rows = await db[REVIEWS].find({"listing_id": listing_id, "status": REVIEW_PUBLISHED},
                                  {"_id": 0, "rating": 1, "text": 1, "created_at": 1}).sort("created_at", -1).to_list(200)
    return [{"rating": r.get("rating"), "text": r.get("text"), "month": str(r.get("created_at") or "")[:7] or None}
            for r in rows]


async def held_reviews(db, reviewer) -> List[Dict[str, Any]]:
    """Held reviews, oldest first, for the admins who moderate them: each with its author's name (only they see who
    wrote a review) and its listing's display name. Never a review of the reader's own listing."""
    rows = await db[REVIEWS].find({"status": REVIEW_HELD}, {"_id": 0}).sort("created_at", 1).to_list(200)
    ids = sorted({r.get("listing_id") for r in rows if r.get("listing_id")})
    listings = {row["id"]: row for row in await db[LISTINGS].find(
        {"id": {"$in": ids}}, {"_id": 0, "id": 1, "provider_user_id": 1, "public_fields": 1}).to_list(len(ids) or 1)}
    people = sorted({r.get("author_user_id") for r in rows if r.get("author_user_id")})
    names = {row["id"]: row.get("full_name") for row in await db.users.find(
        {"id": {"$in": people}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(len(people) or 1)}
    out = []
    for row in rows:
        listing = listings.get(row.get("listing_id"))
        if not listing or listing.get("provider_user_id") == reviewer.get("id"):
            continue
        out.append({**row, "listing_name": (listing.get("public_fields") or {}).get("display_name"),
                    "author_name": names.get(row.get("author_user_id")), "checked": bool(row.get("basis"))})
    return out


async def decide_review(db, reviewer, review_id: str, *, decision: str, reason: Any) -> Dict[str, Any]:
    """Publish or reject a held review, with a reason (FF-27-R005). Each decision is kept, and who made it: an appeal
    is decided by another admin."""
    if decision not in ("publish", "reject"):
        raise HTTPException(422, "decision is publish or reject.")
    why = _text(reason, 1000)
    if not why:
        raise HTTPException(422, "Record the reason for the decision.")
    row = await db[REVIEWS].find_one({"id": review_id}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Review not found.")
    listing = await db[LISTINGS].find_one({"id": row.get("listing_id")}, {"_id": 0, "provider_user_id": 1})
    if not listing:
        raise HTTPException(404, "Listing not found.")
    if listing.get("provider_user_id") == reviewer.get("id"):
        raise HTTPException(403, "A reviewer does not decide reviews of their own listing.")
    if row.get("author_user_id") == reviewer.get("id"):
        raise HTTPException(403, "A reviewer does not decide their own review.")
    if row.get("status") != REVIEW_HELD:
        raise HTTPException(409, "Only a held review is decided.")
    if decision == "publish" and not row.get("basis"):
        raise HTTPException(409, REVIEW_UNCHECKED)
    at = _now()
    record = {"by": reviewer.get("id"), "at": at, "decision": decision, "reason": why}
    status = REVIEW_PUBLISHED if decision == "publish" else REVIEW_REJECTED
    result = await db[REVIEWS].update_one({"id": review_id, "status": REVIEW_HELD},
                                          {"$set": {"status": status, "decided_at": at}, "$push": {"decisions": record}})
    if result.matched_count != 1:
        raise HTTPException(409, "Only a held review is decided.")
    return await db[REVIEWS].find_one({"id": review_id}, {"_id": 0})


async def reviews_for(db, reviewer, listing_id: str) -> List[Dict[str, Any]]:
    listing = await db[LISTINGS].find_one({"id": listing_id}, {"_id": 0, "provider_user_id": 1})
    if not listing:
        raise HTTPException(404, "Listing not found")
    if listing.get("provider_user_id") == reviewer.get("id"):
        raise HTTPException(403, "A reviewer does not read reviews of their own listing.")
    return await db[REVIEWS].find({"listing_id": listing_id}, {"_id": 0}).sort("created_at", -1).to_list(500)


# FF-27-R011: appeals. ------------------------------------------------------------------------------------------------

def _appeal_text(value: Any) -> str:
    text = _text(value, 2000)
    if not text:
        raise HTTPException(422, APPEAL_TEXT_NEEDED)
    return text


def _appellant_view(appeal: Optional[Dict[str, Any]], *, open_: bool) -> Optional[Dict[str, Any]]:
    """The appeal as the person who sent it sees it: what they wrote, where it stands and, once decided, the outcome
    and its reason. Never which admin decided. A waiting appeal on a restriction lifted another way reads closed."""
    if not appeal:
        return None
    status = appeal.get("status")
    if status == APPEAL_WAITING and not open_:
        status = APPEAL_CLOSED
    decision = appeal.get("decision") if isinstance(appeal.get("decision"), dict) else None
    return {"id": appeal.get("id"), "status": status, "text": appeal.get("text"), "sent_at": appeal.get("sent_at"),
            "decision": {k: decision.get(k) for k in ("outcome", "reason", "at")} if decision else None}


async def _appeals_by_subject(db, kind: str, listing_id: Any) -> Dict[Any, Dict[str, Any]]:
    rows = await db[APPEALS].find({"kind": kind, "listing_id": listing_id}, {"_id": 0}).to_list(200)
    return {row.get("subject"): row for row in rows}


async def _store_appeal(db, key: str, row: Dict[str, Any], already: str) -> Dict[str, Any]:
    await ensure_indexes(db)
    try:
        await db[APPEALS].insert_one({"_id": key, **row})
    except DuplicateKeyError:
        raise HTTPException(409, already)
    return row


async def appeal_restriction(db, user, *, text: Any) -> Dict[str, Any]:
    """The provider's one written appeal of the restriction in force on their listing."""
    _require_provider(user)
    words = _appeal_text(text)
    listing = await _listing_for(db, user)
    if not listing or listing.get("state") != "restricted":
        raise HTTPException(409, NOTHING_TO_APPEAL)
    n = _active_restriction(listing)
    if n is None:
        raise HTTPException(409, "The listing's restriction record cannot be read; it needs operator attention.")
    entry = listing["restrictions"][n]
    row = {"id": str(uuid.uuid4()), "kind": "restriction", "listing_id": listing["id"], "subject": n,
           "appellant_user_id": user.get("id"), "text": words, "sent_at": _now(), "status": APPEAL_WAITING,
           "first": {"by": entry.get("by"), "at": entry.get("at"), "reason": entry.get("reason"),
                     "notice": entry.get("notice")}}
    await _store_appeal(db, f"restriction:{listing['id']}:{n}", row, RESTRICTION_APPEAL_ALREADY)
    return _appellant_view(row, open_=True)


async def appeal_review(db, user, review_id: str, *, text: Any) -> Dict[str, Any]:
    """The writer's one written appeal of the decision not to publish their review."""
    words = _appeal_text(text)
    review = await db[REVIEWS].find_one({"id": review_id}, {"_id": 0})
    if not review or review.get("author_user_id") != user.get("id"):
        raise HTTPException(404, "Review not found.")
    if review.get("status") != REVIEW_REJECTED:
        raise HTTPException(409, REVIEW_NOT_REJECTED)
    if not review.get("basis"):
        raise HTTPException(409, REVIEW_APPEAL_UNCHECKED)
    first = next((d for d in reversed(review.get("decisions") or [])
                  if isinstance(d, dict) and d.get("decision") == "reject"), {})
    row = {"id": str(uuid.uuid4()), "kind": "review", "listing_id": review.get("listing_id"), "subject": review_id,
           "appellant_user_id": user.get("id"), "text": words, "sent_at": _now(), "status": APPEAL_WAITING,
           "first": {"by": first.get("by"), "at": first.get("at"), "reason": first.get("reason")}}
    await _store_appeal(db, f"review:{review_id}", row, REVIEW_APPEAL_ALREADY)
    return _appellant_view(row, open_=True)


def _restriction_open(listing: Dict[str, Any], index: Any) -> bool:
    entries = listing.get("restrictions") or []
    return (listing.get("state") == "restricted" and isinstance(index, int) and 0 <= index < len(entries)
            and isinstance(entries[index], dict) and entries[index].get("state") == "active")


async def waiting_appeals(db, reviewer) -> List[Dict[str, Any]]:
    """Waiting appeals, oldest first, that the reader may decide: never one on their own listing, their own, or one
    whose first decision they made. Review appeals only while reviews are switched on. Each comes with what was
    appealed: the restriction's notice and reason, or the review."""
    kinds = ["restriction", "review"] if reviews_enabled() else ["restriction"]
    rows = await db[APPEALS].find({"status": APPEAL_WAITING, "kind": {"$in": kinds}},
                                  {"_id": 0}).sort("sent_at", 1).to_list(200)
    ids = sorted({r.get("listing_id") for r in rows if r.get("listing_id")})
    listings = {row["id"]: row for row in await db[LISTINGS].find(
        {"id": {"$in": ids}}, {"_id": 0, "id": 1, "provider_user_id": 1, "public_fields": 1, "state": 1,
                               "restrictions": 1}).to_list(len(ids) or 1)}
    reviewed = [r.get("subject") for r in rows if r.get("kind") == "review"]
    reviews = {row["id"]: row for row in await db[REVIEWS].find(
        {"id": {"$in": reviewed}}, {"_id": 0, "id": 1, "rating": 1, "text": 1, "created_at": 1, "status": 1}
    ).to_list(len(reviewed) or 1)}
    people = sorted({r.get("appellant_user_id") for r in rows if r.get("appellant_user_id")})
    names = {row["id"]: row.get("full_name") for row in await db.users.find(
        {"id": {"$in": people}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(len(people) or 1)}
    me, out = reviewer.get("id"), []
    for row in rows:
        listing = listings.get(row.get("listing_id"))
        first = row.get("first") if isinstance(row.get("first"), dict) else {}
        if (not listing or listing.get("provider_user_id") == me or row.get("appellant_user_id") == me
                or first.get("by") == me):
            continue
        item = {k: row.get(k) for k in ("id", "kind", "listing_id", "appellant_user_id", "text", "sent_at", "status")}
        item.update(listing_name=(listing.get("public_fields") or {}).get("display_name"),
                    appellant_name=names.get(row.get("appellant_user_id")),
                    first={k: first.get(k) for k in ("at", "reason", "notice") if k in first})
        if row.get("kind") == "restriction":
            if not _restriction_open(listing, row.get("subject")):
                continue   # lifted another way: nothing is left to decide
        else:
            review = reviews.get(row.get("subject"))
            if not review or review.get("status") != REVIEW_REJECTED:
                continue
            item["review"] = {"rating": review.get("rating"), "text": review.get("text"),
                              "month": str(review.get("created_at") or "")[:7] or None}
        out.append(item)
    return out


async def decide_appeal(db, reviewer, appeal_id: str, *, outcome: str, reason: Any) -> Dict[str, Any]:
    """Uphold or overturn a waiting appeal, with a reason. Overturning lifts the restriction or publishes the review,
    in one transaction with the decision; the first decision stays as it was recorded."""
    if outcome not in ("uphold", "overturn"):
        raise HTTPException(422, "outcome is uphold or overturn.")
    why = _text(reason, 1000)
    if not why:
        raise HTTPException(422, "Record the reason for the decision.")
    appeal = await db[APPEALS].find_one({"id": appeal_id}, {"_id": 0})
    if not appeal:
        raise HTTPException(404, "Appeal not found.")
    kind = appeal.get("kind")
    if kind == "review" and not reviews_enabled():
        raise HTTPException(404, "Not found")
    listing = await db[LISTINGS].find_one({"id": appeal.get("listing_id")}, {"_id": 0})
    if not listing:
        raise HTTPException(404, "Listing not found.")
    me = reviewer.get("id")
    if listing.get("provider_user_id") == me:
        raise HTTPException(403, "A reviewer does not decide appeals on their own listing.")
    if appeal.get("appellant_user_id") == me:
        raise HTTPException(403, "A reviewer does not decide their own appeal.")
    if (appeal.get("first") or {}).get("by") == me:
        raise HTTPException(403, APPEAL_SAME_ADMIN)
    if appeal.get("status") != APPEAL_WAITING:
        raise HTTPException(409, "Only a waiting appeal is decided.")
    subject = appeal.get("subject")
    if kind == "restriction" and not _restriction_open(listing, subject):
        raise HTTPException(409, APPEAL_LIFTED)
    review = None
    if kind == "review":
        review = await db[REVIEWS].find_one({"id": subject}, {"_id": 0})
        if not review or review.get("status") != REVIEW_REJECTED:
            raise HTTPException(409, "The review changed meanwhile. Read the appeals again.")
        if outcome == "overturn" and not review.get("basis"):
            raise HTTPException(409, REVIEW_UNCHECKED)
    at = _now()
    record = {"by": me, "at": at, "outcome": outcome, "reason": why}
    status = APPEAL_OVERTURNED if outcome == "overturn" else APPEAL_UPHELD
    from core.provider_client_decisions import _transaction

    async def settle(session):
        claimed = await db[APPEALS].update_one({"id": appeal_id, "status": APPEAL_WAITING},
                                               {"$set": {"status": status, "decision": record}}, session=session)
        if claimed.matched_count != 1:
            raise HTTPException(409, "Only a waiting appeal is decided.")
        if outcome != "overturn":
            return
        if kind == "restriction":
            back, entries = _lifted(listing, reviewer, why, appeal_id=appeal_id)
            moved = await db[LISTINGS].update_one(
                {"id": listing["id"], "revision": listing.get("revision"), "state": "restricted"},
                {"$set": {"state": back, "restrictions": entries}, "$inc": {"revision": 1}}, session=session)
            if moved.matched_count != 1:
                raise HTTPException(409, "The listing changed. Reload it and try again.")
        else:
            entry = {"by": me, "at": at, "decision": "publish", "reason": why, "appeal_id": appeal_id}
            moved = await db[REVIEWS].update_one(
                {"id": subject, "status": REVIEW_REJECTED},
                {"$set": {"status": REVIEW_PUBLISHED, "decided_at": at}, "$push": {"decisions": entry}},
                session=session)
            if moved.matched_count != 1:
                raise HTTPException(409, "The review changed meanwhile. Read the appeals again.")
    await _transaction(db, settle)
    return await db[APPEALS].find_one({"id": appeal_id}, {"_id": 0})
