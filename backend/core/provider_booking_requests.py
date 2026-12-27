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
owner does not work with yet, and hands off to it:

* **The provider accepts** a waiting request, with the requested timing or one they confirm instead (not in the
  past); availability then reads ``confirmed``. Accepting re-checks the request's standing, that search still shows
  the listing, and that a menu service's terms are the version the request was sent against. Accepting and planning
  need ``provider_visits`` and the provider's Premium planning capability, as a visit request's accept does.
* **The visit is planned through ``provider_visits.plan``**, once, under ``booking-<id>``: at accept when every horse
  is already reachable (shared, or a grant the provider holds), otherwise by the provider once the owner side has
  shared every horse.
* **The owner side is asked to share at accept** (founder B-Q2: "If owner does not select to share care records with
  request, sent notification to share records when provider accepts") and has 14 days (founder B-Q4, 10:55:04Z, "B-Q4
  14 days"); an accepted request not shared in time lapses ``not_shared_in_time``.
* **A planned request keeps its visit's time**: the request records the timing the visit was planned at, in the same
  fenced write that marks it planned; the plan then re-reads the visit and copies its time again (another plan may
  have moved it since), as does a plan that lost the race, and a planned replay heals a move an interrupted plan
  never copied. An
  accepted request whose visit the provider cancelled before the request read as planned lapses ``visit_cancelled``;
  a retry never links a cancelled visit.
* **The request follows its visit** (lead, 22 Nov 2026, as a group visit request does): when the provider cancels
  or moves the visit through Providers' visit routes, ``visit_changed`` closes an accepted request
  (``visit_cancelled``), marks a planned one ``visit_status: cancelled`` or copies the visit's new time, and tells the
  requester.
* An accepted request is answered: its ``respond_by`` no longer expires it. The requester may withdraw it until the
  visit is planned; the provider does not decline it any more.

* **Opt-in, revocable.** A provider takes booking requests only after opting in on their own listing
  (``booking_requests.open``), and can stop at any time; stopping refuses new requests and leaves waiting ones to
  be answered. Taking requests changes nothing about search: no field, no order, no boost.
* **Only a listing search shows.** A request names a listing that search shows right now
  (``provider_directory.shown_listing``, the same rule as ``search``).
* **Who asks** (founder B-Q1, 22 Nov 2026 10:53:28Z: "the owner side, barn management, and/ or assigned trainer"):
  the horse's owner side as visit requests read it (``provider_visit_requests._speaks``: a direct owner, a person on
  its owner record, a minor owner's guardian only while ``guardian_visit_requests`` is on); the barn's management;
  or the horse's trainer, meaning the horse is in their training program today (``trainer_authority.is_enrolled``),
  re-checked at send and at every later step. A minor never asks.
* **Sharing stays the owner side's choice** (founder B-Q2, 10:54:48Z, and the lead's reading pending B-Q2r): the owner
  side may share the horses' care records with the provider as it sends (``share_records``), one FD-27 provider grant
  per horse from someone who ``decides_as_owner``; when management or a trainer sends, the owner side is told at once
  and asked, and nothing is shared until it chooses (``share``). Nobody else shares.
* **Professional authority is shown, never implied** (founder B-Q3, 10:54:56Z: "yes, with a warning to the owner"):
  the form shows the provider's credential summary as other parties see it (``provider_credentials.summary_for``);
  a credential that reads expired, suspended or revoked does not stop a request, but the sender and the owner side
  see a warning naming it. Nothing here reads as verified or available.
* **Availability is unknown** until the provider answers, and **nothing is fabricated**: a request creates no visit,
  visit request, access request or invoice, and no grant unless the owner side chose to share; the provider's view
  carries no horse id, barn or account id, only the horse names, the requester's name and what was asked
  (FF-27-AC009).
* **What the requester sees:** their own request and, of the provider, only what the listing shows: no account or
  record ids (none in menu services or the credential summary either). A provider account that is no longer current
  reads as ``provider_unavailable``, never as the account's state.
* **One path for an existing relationship.** A provider who already holds a grant on every horse is sent a visit
  request instead (core/provider_visit_requests.py).
* **Answers.** The provider declines with a reason the requester reads; the requester withdraws a waiting request;
  a request not answered by its ``respond_by`` reads ``expired``.
* **Lapse** (FF-27-AC013). A waiting request whose requester no longer stands for every horse on it as they asked
  (a sale, an ownership change, no longer the barn's management, the horse no longer in their program, a horse gone
  from its barn), or whose provider is no longer a current provider account, is
  marked ``lapsed`` the next time either side reads or answers it, once, audited. Its history is kept.
* **Retry** (FF-27-AC014). An ``operation_id`` returns the request already made under it, if it asked for the same
  thing; a different request under it is refused.

The one notice so far asks the owner side to choose when someone else sent; it links to the booking screen, which
comes with the directory's own screens, and the switch stays off until then.
"""
from __future__ import annotations

import hashlib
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
from core import provider_visit_requests as vr
from core import provider_visits as pv
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from core.care_item_instructions import stopped_as_a_minor
from core.provider_access import is_provider_user, provider_grants

logger = logging.getLogger(__name__)

FEATURE = "directory_bookings"
COLLECTION = "provider_booking_requests"
REQUESTED, DECLINED, WITHDRAWN, EXPIRED, LAPSED = "requested", "declined", "withdrawn", "expired", "lapsed"
ACCEPTED, PLANNED = "accepted", "planned"
UNKNOWN, CONFIRMED = "unknown", "confirmed"   # availability until, and once, the provider answers
SHARE_DAYS = 14   # founder B-Q4: how long an accepted request waits for the owner side to share
MAX_OPEN_PER_PROVIDER = 5   # waiting requests one requester holds with one provider
MAX_RESPOND_DAYS = 30       # as visit requests
TITLE_LIMIT, DETAILS_LIMIT, NOTE_LIMIT, REASON_LIMIT = 200, 4000, 2000, 2000
SYSTEM_ACTOR = {"id": None, "full_name": "EquineSync", "role": "system"}
EXPLANATION = ("Sending a request does not book a visit, share your horses or charge anything. Availability is "
               "unknown until the provider answers.")
NOT_TAKING = "This provider is not taking booking requests."
OWNER_SIDE, MANAGEMENT, TRAINER = "owner", "management", "trainer"   # requested_as
ONLY_OWNER_SHARES = "Only the horse's owner side can share its care records."
BROUGHT_IN_VIA = "booking_request"   # core/provider_brought_in: how the owner side brought the provider in
ALREADY_WORKS = ("This provider already works with these horses. Send them a visit request instead.")
_OPERATION = re.compile(r"^[A-Za-z0-9_-]{8,120}$")
_PROVIDER_FIELDS = {**PRINCIPAL_STATUS_PROJECTION, "role": 1, "full_name": 1, "barn_id": 1, "email": 1,
                    "email_verified": 1}   # provider_grants links a catalogue email only to a proven inbox
# What the provider may see of a request before any access is shared (FF-27-AC009).
PROVIDER_KEYS = ("id", "listing_id", "requester_name", "horse_names", "category", "service", "custom_title",
                 "details", "note", "preferred_timing", "respond_by", "availability", "accepted_timing", "share_by",
                 "visit_id", "visit_status", "created_at")
# What the requester sees: their own request, and of the provider only what the listing already shows (no account id).
REQUESTER_KEYS = ("id", "listing_id", "provider_name", "requester_name", "requested_as", "barn_id", "horse_ids",
                  "horse_names", "category", "service", "custom_title", "details", "note", "preferred_timing",
                  "respond_by", "availability", "credential_warning", "shared_horse_ids", "accepted_timing",
                  "share_by", "visit_id", "visit_status", "visit_cancelled_at", "lapsed_reason", "created_at",
                  "updated_at", "withdrawn_at", "lapsed_at", "accepted_at", "planned_at")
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


def credential_warning(summary: Any) -> List[Dict[str, Any]]:
    """The credentials that read expired, suspended or revoked, named for the warning (founder B-Q3), no record ids."""
    items = (summary or {}).get("credentials") if isinstance(summary, dict) else None
    return [{k: i.get(k) for k in ("kind", "credential_label", "jurisdiction", "status")}
            for i in items or [] if isinstance(i, dict) and i.get("status") in pc.ADVERSE]


def _warning_text(warning: List[Dict[str, Any]]) -> str:
    named = "; ".join(f"{w.get('credential_label') or w.get('kind')} ({w.get('jurisdiction') or 'no jurisdiction'}) "
                      f"reads {w.get('status')}" for w in warning)
    return f"Warning: {named}." if named else ""


SHARE_ASKED_EVENT = "provider_booking_request.share_asked"   # the owner side's notice (_ask_owner_side)


def _notice_warning(warning: List[Dict[str, Any]]) -> str:
    """The warning as an owner's stored notice carries it (the lead, 24 Nov 2026, #1711): each credential by its
    kind's readable name, its jurisdiction and its status word, for every provider. A stored notice never holds the
    label the provider typed, so nothing in it needs rewriting when the provider's account is deleted. The booking
    form's own warning (``_warning_text``) is a live read and keeps the label."""
    named = "; ".join(f"{pc.kind_name(w.get('kind'))} ({w.get('jurisdiction') or 'no jurisdiction'}) "
                      f"reads {w.get('status')}" for w in warning)
    return f"Warning: {named}." if named else ""


def _label_rewrite(row: Dict[str, Any]) -> Optional[tuple]:
    """For a notice stored before notices stopped carrying the label: (the warning as that notice carries it, the
    warning as a notice carries it now), or None when the two read the same or nothing was warned."""
    warning = [w for w in row.get("credential_warning") or [] if isinstance(w, dict)]
    written, without = _warning_text(warning), _notice_warning(warning)
    return (written, without) if written and written != without else None


async def _warned_requests(db, provider_user_id: str) -> List[Dict[str, Any]]:
    return await db[COLLECTION].find(
        {"provider_user_id": provider_user_id, "credential_warning.0": {"$exists": True}},
        {"_id": 0, "id": 1, "credential_warning": 1}).to_list(None)


async def notices_a_deletion_rewrites(db, provider_user_id: str) -> Optional[Dict[str, Any]]:
    """A filter for the delivered notices ``forget_credential_labels`` would still change for this provider, or None
    when there are none: the legal-hold check reads it, so a hold covering such a notice stops the deletion (21f).
    A notice already rewritten is not among them, so a hold on it keeps nothing waiting. They are found by the test
    the rewrite itself uses (the warning as written is in the summary), never by a database pattern: a label holds
    whatever the provider typed, a null character included."""
    from core import in_app_notices
    ids = []
    for row in await _warned_requests(db, provider_user_id):
        rewrite = _label_rewrite(row)
        if not rewrite:
            continue
        async for notice in db[in_app_notices.COLLECTION].find(
                {"event_id": row["id"], "event_type": SHARE_ASKED_EVENT}, {"_id": 1, "summary": 1}):
            if rewrite[0] in (notice.get("summary") or ""):
                ids.append(notice["_id"])
    return {"_id": {"$in": ids}} if ids else None


async def forget_credential_labels(db, provider_user_id: str) -> int:
    """At a provider's deletion (board #1708; the lead, 24 Nov 2026): an owner's delivered notice stays as written,
    warning included, as their own history (the Founder's F-4), except what goes beyond the credential's kind,
    jurisdiction and status word. Notices no longer carry the label the provider typed (``_notice_warning``); this
    exists for the ones stored before that, which name a credential by its label: in each such notice of this
    provider's requests the label gives way to the kind's name and the rest stays. It can go once no stored notice
    carries a label (staging only: bookings are held in production). Run before the request's own
    ``credential_warning`` is emptied; run again, it finds nothing to change. Returns the notices changed."""
    changed = 0
    for row in await _warned_requests(db, provider_user_id):
        rewrite = _label_rewrite(row)
        if rewrite:
            changed += await _rewrite_notices(db, row["id"], *rewrite)
    return changed


async def _rewrite_notices(db, request_id: str, written: str, without: str) -> int:
    """In the delivered notices of one request, the warning as written gives way to the one without the typed label."""
    from core import in_app_notices
    changed = 0
    async for notice in db[in_app_notices.COLLECTION].find(
            {"event_id": request_id, "event_type": SHARE_ASKED_EVENT}, {"_id": 1, "summary": 1}):
        summary = notice.get("summary") or ""
        if written in summary:
            await db[in_app_notices.COLLECTION].update_one(
                {"_id": notice["_id"]}, {"$set": {"summary": summary.replace(written, without)}})
            changed += 1
    return changed


async def _to_reader(db, row: Dict[str, Any], view: Dict[str, Any], *, gone: Optional[set] = None) -> Dict[str, Any]:
    """A request's view as an owner or barn reads it. Once the provider's account is deleted, the copy of their
    credential summary and the warning made from it are left out, whether or not the deletion's own step has emptied
    the stored copy yet (board #1708): the account is read here, so a step that failed shows nothing."""
    provider = row.get("provider_user_id")
    deleted = (provider in gone) if gone is not None else await pc.provider_account_deleted(db, provider)
    if deleted:
        view["credentials_at_request"], view["credential_warning"] = pc.summary([]), []
    return view


def requester_view(row: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: row.get(k) for k in REQUESTER_KEYS}
    out["shared_horse_ids"] = list(row.get("shared_horse_ids") or [])
    out["credential_warning"] = list(row.get("credential_warning") or [])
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
            "shared_horse_count": len(row.get("shared_horse_ids") or []),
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
    warning = credential_warning(credentials)
    return {"listing": pd.public_view(listing), "taking_requests": reason is None, "not_taking_reason": reason,
            "services": services, "custom_request": {"available": True},
            "credentials": public_credentials(credentials), "credential_warning": warning,
            "credential_warning_text": _warning_text(warning) or None,
            "availability": UNKNOWN, "explanation": EXPLANATION}


# ---- the request ------------------------------------------------------------------------------------------------

async def _stands_as(db, user, horses: List[Dict[str, Any]], requested_as: Optional[str]) -> bool:
    """Whether this person still asks about every one of these horses in the same way (founder B-Q1)."""
    if not horses or not user.get("id"):
        return False
    barn_id = horses[0].get("barn_id")
    if requested_as == MANAGEMENT:
        return vr._is_management(user, barn_id)
    if requested_as == TRAINER:
        from core import trainer_authority as ta   # at call time: test harnesses stub core modules
        return all([await ta.is_enrolled(db, barn_id, user["id"], h["id"]) for h in horses])
    return all([await vr._speaks(db, user, h) for h in horses])


async def _standing(db, user, horses: List[Dict[str, Any]]) -> Optional[str]:
    """How this person may ask about every one of these horses, the owner side first, or None."""
    for kind in (OWNER_SIDE, MANAGEMENT, TRAINER):
        if await _stands_as(db, user, horses, kind):
            return kind
    return None


async def _deciding(db, user, horses: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The horses this person may share access to: they authorise access as the owner side (FD-27; C104)."""
    from core import horse_ledger_grants as hlg   # at call time: test harnesses stub core modules
    return [h for h in horses if await hlg.decides_as_owner(db, user, h)]


async def _share(db, user, row: Dict[str, Any], horses: List[Dict[str, Any]],
                 provider: Dict[str, Any]) -> List[str]:
    """One FD-27 provider grant per horse not shared yet (an existing active grant counts), recorded on the request."""
    from core import horse_ledger_grants as hlg
    grant_ids: List[str] = []
    new_ids: List[str] = []
    for horse in horses:
        # An active grant makes a share a no-op; a share whose grant has since been revoked is given again.
        existing = await db[hlg.COLLECTION].find_one(
            {"horse_id": horse["id"], "grantee_user_id": provider["id"], "grant_type": hlg.GRANT_TYPE,
             "status": hlg.STATUS_ACTIVE}, {"_id": 0, "id": 1})
        if existing:
            grant_ids.append(existing["id"])
            if horse["id"] in (row.get("shared_horse_ids") or []):
                continue
        else:
            doc = await hlg.grant(db, horse=horse, grantor=user, grantor_kind=hlg.grantor_role(user, horse, owner=True),
                                  category=hlg.CATEGORY_PROVIDER, grantee=provider, grantee_email=None, redactions=[],
                                  ends_at=None, note=f"Shared with booking request {row['id']}",
                                  brought_in_via=BROUGHT_IN_VIA)
            grant_ids.append(doc["id"])
        new_ids.append(horse["id"])
    if new_ids:
        ts = _now().isoformat()
        await db[COLLECTION].update_one(
            {"id": row["id"]},
            {"$addToSet": {"shared_horse_ids": {"$each": new_ids}, "share_grant_ids": {"$each": grant_ids}},
             "$push": {"shares": {"by_user_id": user.get("id"), "at": ts, "horse_ids": new_ids}},
             "$set": {"updated_at": ts}})
    return new_ids


async def _ask_owner_side(db, row: Dict[str, Any], horses: List[Dict[str, Any]], sender) -> int:
    """When management or a trainer sent, each horse's owner side hears at once and is asked to choose (lead's
    reading of B-Q2, pending B-Q2r). In-app, one notice per person for the horses they decide for."""
    from core import in_app_notices   # C47: the one in-app notice writer (call time)
    from core.provider_dormancy import deciders
    people: Dict[str, List[Dict[str, Any]]] = {}
    for horse in horses:
        for uid in await deciders(db, horse):
            if uid and uid != sender.get("id"):
                people.setdefault(uid, []).append(horse)
    warning = _notice_warning([w for w in row.get("credential_warning") or [] if isinstance(w, dict)])
    now = _now().isoformat()
    for uid, theirs in sorted(people.items()):
        names = ", ".join(h.get("name") or "a horse" for h in theirs)
        await in_app_notices.insert_one(db, {
            "id": str(uuid.uuid4()), "user_id": uid, "event_id": row["id"],
            "event_type": SHARE_ASKED_EVENT, "category": "providers",
            "title": f"{row.get('requester_name') or 'Someone'} asked {row.get('provider_name')} about {names}",
            "summary": " ".join(x for x in (f"Nothing is shared with {row.get('provider_name')} unless you choose to "
                                             f"share the care records.", warning) if x),
            "link": f"/booking-requests/{row['id']}", "link_label": "Open", "task_id": None,
            "subject_horse_ids": [h["id"] for h in theirs], "occurred_at": now, "read_at": None, "created_at": now})
    return len(people)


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
        earlier = await _settle(db, earlier)
        return {**await _to_reader(db, earlier, requester_view(earlier)), "replayed": True}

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
    share_records = body.get("share_records")
    if share_records not in (None, True, False):
        raise HTTPException(422, "share_records is true or false.")

    horses = [await db.horses.find_one({"id": i}, {"_id": 0}) for i in ids]
    if not all(horses):
        raise HTTPException(404, "Horse not found")
    requested_as = await _standing(db, user, horses)
    if not requested_as:
        raise HTTPException(404, "Horse not found")
    barn_id = horses[0].get("barn_id")
    if len({h.get("barn_id") for h in horses}) != 1:
        raise HTTPException(422, "One request covers horses in one barn.")
    if await stopped_as_a_minor(db, user, barn_id or ""):
        raise HTTPException(403, "A booking request comes from an adult.")
    if share_records and (requested_as != OWNER_SIDE or len(await _deciding(db, user, horses)) != len(horses)):
        raise HTTPException(403, ONLY_OWNER_SHARES)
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
           "respond_by": respond_by, "status": REQUESTED, "availability": UNKNOWN, "requested_as": requested_as,
           "credentials_at_request": credentials, "credential_warning": credential_warning(credentials),
           "shared_horse_ids": [], "decision": None, "lapsed_reason": None,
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
    if share_records:
        await _share(db, user, row, horses, provider)
    elif requested_as != OWNER_SIDE:
        await _ask_owner_side(db, row, horses, user)
    stored = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}) or row
    return {**await _to_reader(db, stored, requester_view(stored)), "replayed": False}


# ---- standing and lapse (FF-27-AC013) -------------------------------------------------------------------------------

async def _lapse_reason(db, row: Dict[str, Any]) -> Optional[str]:
    if not await _current_provider(db, row.get("provider_user_id")):
        return "provider_not_current"
    requester = await db.users.find_one({"id": row.get("requester_user_id")}, {"_id": 0}) \
        if row.get("requester_user_id") else None
    if not requester or not principal_is_current(requester):
        return "requester_not_current"
    horses = []
    for horse_id in row.get("horse_ids") or []:
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        if not horse or horse.get("barn_id") != row.get("barn_id"):
            return "horse_moved"
        horses.append(horse)
    if not await _stands_as(db, requester, horses, row.get("requested_as")) \
            or await stopped_as_a_minor(db, requester, row.get("barn_id") or ""):
        return "requester_no_longer_owner_side" if row.get("requested_as") in (None, OWNER_SIDE) \
            else "requester_no_longer_stands"
    if row.get("status") == ACCEPTED and row.get("share_by") and _now().isoformat() > row["share_by"] \
            and not await _all_reachable(db, row):
        return "not_shared_in_time"
    if row.get("status") == ACCEPTED and await _booking_visit_cancelled(db, row):
        return "visit_cancelled"
    return None


async def _booking_visit(db, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The visit planned for this request, read with the request's own provider (operation ids are unique per provider
    only)."""
    return await db[pv.COLLECTION].find_one({"provider_user_id": row.get("provider_user_id"),
                                             "operation_id": f"booking-{row['id']}"},
                                            {"_id": 0, "status": 1, "revision": 1})


async def _booking_visit_cancelled(db, row: Dict[str, Any]) -> bool:
    """The visit an interrupted plan wrote for this request, cancelled by the provider before the request read as
    planned: the provider backed out, so the request closes rather than waiting on a visit that will not happen."""
    visit = await _booking_visit(db, row)
    return bool(visit) and visit.get("status") == "cancelled"


async def _tell_cancelled(db, row: Dict[str, Any]) -> None:
    """The requester hears the provider cancelled the visit, once per cancel, from whichever comes first: the visit
    route's hook, or a read or retry that finds the request closed or planned by it (a hook that never ran)."""
    visit = await _booking_visit(db, row)
    if visit and visit.get("status") == "cancelled":
        await _tell_visit(db, row, "cancelled", visit)


async def _settle(db, row: Dict[str, Any]) -> Dict[str, Any]:
    """A waiting or accepted request whose standing is gone is marked lapsed, once; a planned one follows its visit
    (``_follow_visit``). Nothing else about it changes."""
    if row.get("status") == PLANNED:
        return await _follow_visit(db, row)
    if row.get("status") == LAPSED and row.get("lapsed_reason") == "visit_cancelled":
        await _tell_cancelled(db, row)   # a read that closed it may have stopped before telling
        return row
    if status_of(row) not in (REQUESTED, ACCEPTED):
        return row
    reason = await _lapse_reason(db, row)
    if not reason:
        return row
    ts = _now().isoformat()
    done = await db[COLLECTION].update_one(
        {"id": row["id"], "status": row["status"], "version": row.get("version")},
        {"$set": {"status": LAPSED, "lapsed_reason": reason, "lapsed_at": ts, "updated_at": ts},
         "$inc": {"version": 1}})
    fresh = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})
    if done.modified_count == 1 and row.get("status") == ACCEPTED:
        await _cancel_unfinished(db, row)   # a visit an interrupted plan left behind goes with the request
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
        if reason == "visit_cancelled":
            await _tell_cancelled(db, fresh or row)
    if (fresh or {}).get("status") == PLANNED:   # planned meanwhile (a plan finished first): it follows its visit
        return await _follow_visit(db, fresh)
    return fresh or row


async def _follow_visit(db, row: Dict[str, Any], *, recheck: bool = False) -> Dict[str, Any]:
    """A planned request reads what its visit is now. A cancelled visit shows on it (``visit_status: cancelled``) and
    its requester is told, once; a moved visit gives it the visit's time. Every read and retry runs this, so a cancel or
    move whose ``visit_changed`` never ran (the route stopped after saving it, or the hook failed) still reaches the
    request. ``recheck`` (writes and replays) always compares with what the request holds now; a read compares with
    the row it read."""
    visit = await db[pv.COLLECTION].find_one(
        {"id": row.get("visit_id"), "provider_user_id": row.get("provider_user_id")},
        {"_id": 0, "status": 1, "revision": 1, "timing": 1})
    if not visit:
        return row
    if visit.get("status") != "cancelled":
        if recheck or visit.get("timing") != row.get("accepted_timing"):
            kept = await _keep_visit_time(db, row)
            if not recheck and kept.get("accepted_timing") != row.get("accepted_timing"):
                await _tell_visit(db, kept, "rescheduled", visit)   # a move whose hook never ran (same key as it)
            return kept
        return row
    if row.get("visit_status") != "cancelled":
        ts = _now().isoformat()
        await db[COLLECTION].update_one({"id": row["id"], "status": PLANNED, "visit_id": row.get("visit_id"),
                                         "visit_status": {"$ne": "cancelled"}},
                                        {"$set": {"visit_status": "cancelled", "visit_cancelled_at": ts,
                                                  "updated_at": ts}})
        row = await _stored(db, row["id"]) or row
    await _tell_visit(db, row, "cancelled", visit)   # once per cancel: made up for here if the hook never ran
    return row


# ---- reading and answering ---------------------------------------------------------------------------------------

async def for_provider(db, user) -> List[Dict[str, Any]]:
    _require_provider(user)
    rows = await db[COLLECTION].find({"provider_user_id": user.get("id")}, {"_id": 0}) \
        .sort("created_at", -1).to_list(500)
    return [provider_view(await _settle(db, r)) for r in rows]


async def mine(db, user) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"requester_user_id": user.get("id")}, {"_id": 0}) \
        .sort("created_at", -1).to_list(500)
    rows = [await _settle(db, r) for r in rows]
    gone = await pc.deleted_provider_ids(db, (r.get("provider_user_id") for r in rows))
    return [await _to_reader(db, r, requester_view(r), gone=gone) for r in rows]


async def get_mine(db, user, request_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": request_id, "requester_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Booking request not found")
    row = await _settle(db, row)
    return await _to_reader(db, row, requester_view(row))


async def _theirs(db, user, row: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The horses on this request this person is the owner side of, still at the request's barn."""
    horses = [await db.horses.find_one({"id": i}, {"_id": 0}) for i in row.get("horse_ids") or []]
    return [h for h in horses if h and h.get("barn_id") == row.get("barn_id") and await vr._speaks(db, user, h)]


def _owner_side_view(row: Dict[str, Any], horses: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The request as one owner side sees it: only their own horses on it."""
    out = requester_view(row)
    mine = [h["id"] for h in horses]
    names = dict(zip(row.get("horse_ids") or [], row.get("horse_names") or []))
    out["horse_ids"], out["horse_names"] = mine, [names.get(i) for i in mine]
    out["shared_horse_ids"] = [i for i in out["shared_horse_ids"] if i in mine]
    return out


async def get_for_owner_side(db, user, request_id: str) -> Dict[str, Any]:
    """The requester reads their own request; the owner side of a horse on it reads its own horses' part."""
    row = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})
    if row and row.get("requester_user_id") == user.get("id"):
        row = await _settle(db, row)
        return await _to_reader(db, row, requester_view(row))
    theirs = await _theirs(db, user, row) if row else []
    if not theirs:
        raise HTTPException(404, "Booking request not found")
    row = await _settle(db, row)
    return await _to_reader(db, row, _owner_side_view(row, theirs))


async def share(db, user, request_id: str) -> Dict[str, Any]:
    """The owner side shares its horses' care records with the provider while the request waits (founder B-Q2)."""
    row = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})
    theirs = await _theirs(db, user, row) if row else []
    if not theirs:
        raise HTTPException(404, "Booking request not found")
    row = await _settle(db, row)
    if status_of(row) not in (REQUESTED, ACCEPTED):
        raise HTTPException(409, "This request is no longer waiting for an answer.")
    deciding = await _deciding(db, user, theirs)
    if not deciding:
        raise HTTPException(403, ONLY_OWNER_SHARES)
    provider = await _current_provider(db, row.get("provider_user_id"))
    if not provider:
        raise HTTPException(409, "This request is no longer waiting for an answer.")
    await _share(db, user, row, deciding, provider)
    fresh = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})
    if fresh.get("status") == ACCEPTED and await _all_reachable(db, fresh):   # the provider can plan now
        await _notify(db, fresh["provider_user_id"], fresh, "provider_booking_request.ready_to_plan",
                      "Care records shared: you can plan the visit", f"{_label(fresh)} for "
                      f"{', '.join(n for n in fresh.get('horse_names') or [] if n)}.", "/service-provider/booking-requests",
                      [])
    return await _to_reader(db, fresh, _owner_side_view(fresh, theirs))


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
        {"id": request_id, "requester_user_id": user.get("id"),
         "$or": [{"status": REQUESTED, "respond_by": {"$gt": ts}}, {"status": ACCEPTED}]},
        {"$set": {"status": WITHDRAWN, "withdrawn_at": ts, "updated_at": ts}, "$inc": {"version": 1}})
    if result.matched_count != 1:
        raise HTTPException(409, "Only your own waiting request can be withdrawn.")
    if row:   # a visit an interrupted plan left behind goes with the request (a no-op without one)
        await _cancel_unfinished(db, row)
    saved = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})
    return await _to_reader(db, saved, requester_view(saved))


# ---- the hand-off: accept, share, plan (B2) ----------------------------------------------------------------------

async def _all_reachable(db, row: Dict[str, Any]) -> bool:
    """Every horse on the request is reachable by its provider now: an active grant they hold, whether the owner side
    shared it through this request or gave it before. A share whose grant has since been revoked no longer counts."""
    provider = await _current_provider(db, row.get("provider_user_id"))
    if not provider:
        return False
    reach = {g.get("horse_id") for g in await provider_grants(db, provider)}
    return all(i in reach for i in row.get("horse_ids") or [])


def _label(row: Dict[str, Any]) -> str:
    return ((row.get("service") or {}).get("name") or row.get("custom_title") or "Requested service")[:200]


async def _notify(db, user_id: str, row: Dict[str, Any], event: str, title: str, summary: str, link: str,
                  horse_ids: List[str], *, event_id: Optional[str] = None, at: Optional[str] = None,
                  extra: Optional[Dict[str, Any]] = None) -> bool:
    """``at`` dates the notice at its event rather than its write (the bell lists by ``created_at``). ``extra``: fields
    the row also carries (core/phone_notifications.flags)."""
    from core import in_app_notices   # C47: the one in-app notice writer (call time)
    eid = event_id or row["id"]
    if await db.notifications.find_one({"user_id": user_id, "event_id": eid, "event_type": event}, {"_id": 1}):
        return False   # once per person, request and event: a retry never repeats it
    # A stable id, so the store itself refuses a second one from an overlapping call; a guardian's copy takes its id
    # from this one (core.in_app_notices), so it is written once too (as provider_visit_requests.tell_owner_side).
    nid = "pbk_" + hashlib.sha256(f"{user_id}|{eid}|{event}".encode()).hexdigest()[:32]
    now = at or _now().isoformat()
    try:
        await in_app_notices.insert_one(db, {
            "_id": nid, "id": nid, "user_id": user_id, "event_id": eid, "event_type": event,
            "category": "providers", "title": title, "summary": summary, "link": link, "link_label": "Open",
            "task_id": None, "subject_horse_ids": horse_ids, "occurred_at": now, "read_at": None, "created_at": now,
            **(extra or {})})
    except DuplicateKeyError:
        return False   # an overlapping call wrote it first
    return True


async def _ask_to_share_on_accept(db, row: Dict[str, Any]) -> int:
    """At accept, each unshared horse's owner side is asked to share by the deadline (founder B-Q2 and B-Q4)."""
    from core.provider_dormancy import deciders
    provider = await _current_provider(db, row.get("provider_user_id"))
    reach = {g.get("horse_id") for g in await provider_grants(db, provider)} if provider else set()
    people: Dict[str, List[Dict[str, Any]]] = {}
    for horse_id in row.get("horse_ids") or []:
        if horse_id in reach:   # an active grant now; a share whose grant was revoked is asked for again
            continue
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0})
        for uid in await deciders(db, horse) if horse else []:
            if uid:
                people.setdefault(uid, []).append(horse)
    by = (row.get("share_by") or "")[:10]
    for uid, theirs in sorted(people.items()):
        names = ", ".join(h.get("name") or "a horse" for h in theirs)
        await _notify(db, uid, row, "provider_booking_request.share_asked_on_accept",
                      f"{row.get('provider_name')} can come for {names}",
                      f"Share the care records by {by} so they can plan the visit.", f"/booking-requests/{row['id']}",
                      [h["id"] for h in theirs])
    return len(people)


async def _cancel_unfinished(db, row: Dict[str, Any]) -> bool:
    """A visit planned for this request that the request no longer stands behind (it closed in a race)."""
    visit = await db[pv.COLLECTION].find_one({"provider_user_id": row["provider_user_id"],
                                              "operation_id": f"booking-{row['id']}"}, {"_id": 0})
    if not visit or visit.get("status") != "planned" or visit.get("results"):
        return False
    try:
        await pv.cancel(db, {"id": row["provider_user_id"]}, visit["id"], reason="The booking request closed.",
                        expected_revision=visit.get("revision", 0))
    except HTTPException:
        return False
    return True


# ---- when the person who asked deletes their account (core/account_lifecycle._request_modules) ----------------------

PERSON_FIELDS = ("requester_user_id",)
COPIED_TO = (pv.COLLECTION,)   # the other collections ``copies`` names rows in
DELETED_NAME = "Deleted User"
WORDS = ("custom_title", "details", "note")   # what they typed
CANCEL_DUE = "visit_cancel_due"   # on a request a deletion withdrew, until the visit planned for it is dealt with


def _still_open(people: Any) -> Dict[str, Any]:
    """Their requests that ``withdraw`` would still close. One past its deadline has already ended."""
    return {"requester_user_id": people, "$or": [{"status": REQUESTED, "respond_by": {"$gt": _now().isoformat()}},
                                                 {"status": ACCEPTED}]}


def _own_words(people: Any) -> Dict[str, Any]:
    """Their requests that still hold their words. One sent as a barn's management holds the barn's words, which
    stay, as on a visit request."""
    return {"requester_user_id": people, "requested_as": {"$ne": MANAGEMENT},
            "$or": [{field: {"$ne": None}} for field in WORDS]}


def unforgotten(people: Any) -> Dict[str, Any]:
    """The requests still to clear for ``people``, a deleted account's id or a filter on one."""
    return {"requester_user_id": people, "$or": [{"requester_name": {"$nin": [None, DELETED_NAME]}}, {CANCEL_DUE: True},
                                                 _own_words(people), _still_open(people)]}


async def copies(db, uid: str) -> Dict[str, List[Dict[str, Any]]]:
    """Collection -> filters for the other rows ``forget_person`` may change: the visits planned by an answer that
    never finished, with nothing recorded on them. A legal hold on one stops the deletion."""
    rows = await db[COLLECTION].find({"$or": [_still_open(uid), {"requester_user_id": uid, CANCEL_DUE: True}]},
                                     {"_id": 0, "id": 1}).to_list(None)
    return {pv.COLLECTION: [{"operation_id": {"$in": [f"booking-{row['id']}" for row in rows]}, "status": "planned",
                             "results.0": {"$exists": False}}]} if rows else {}


async def _finish_cancel(db, row: Dict[str, Any]) -> None:
    """Cancel the visit planned for a request a deletion withdrew, then take its mark off. The request is withdrawn
    either way: a failure leaves the mark, and the hourly pass tries again."""
    try:
        await _cancel_unfinished(db, row)
        await db[COLLECTION].update_one({"id": row["id"]}, {"$unset": {CANCEL_DUE: ""}})
    except Exception:
        logger.exception("Could not cancel the visit planned for booking request %s", row["id"])


async def forget_person(db, uid: str) -> None:
    """Clear a person whose account is being deleted, whether or not the feature is on. Each request still open is
    withdrawn as ``withdraw`` does, one sent for a barn included: nobody else can withdraw it. A provider's answer or
    plan at that moment either wins or finds it closed. Then their name and words go. The service, the horses and the
    times stay, and so does a planned visit, whose title says what it was for: the provider's name for the service, or
    the one typed in the request."""
    for row in await db[COLLECTION].find({"requester_user_id": uid, CANCEL_DUE: True}, {"_id": 0}).to_list(None):
        await _finish_cancel(db, row)   # left by an earlier try
    for row in await db[COLLECTION].find(_still_open(uid), {"_id": 0}).to_list(None):
        ts = _now().isoformat()
        ended = await db[COLLECTION].update_one(
            {"id": row["id"], **_still_open(uid)},
            {"$set": {"status": WITHDRAWN, "withdrawn_at": ts, "updated_at": ts, CANCEL_DUE: True},
             "$inc": {"version": 1}})
        if ended.modified_count == 1:
            await _finish_cancel(db, row)
    await db[COLLECTION].update_many(_own_words(uid), {"$set": {field: None for field in WORDS}})
    await db[COLLECTION].update_many({"requester_user_id": uid, "requester_name": {"$nin": [None, DELETED_NAME]}},
                                     {"$set": {"requester_name": DELETED_NAME}})


async def _timing_ahead(db, row: Dict[str, Any], timing: Any) -> Dict[str, Any]:
    """The time to plan with: one the provider gives now, or the one they confirmed; never one already past."""
    chosen = pv.normalize_timing(timing) if timing is not None else (row.get("accepted_timing") or row["preferred_timing"])
    ends = await pv.timing_ends(db, chosen, row.get("barn_id"))
    if ends is not None and ends <= _now():
        raise HTTPException(422 if timing is not None else 409,
                            "The timing is in the past." if timing is not None else
                            "The confirmed time has passed; give a new time to plan the visit.")
    return chosen


async def _plan(db, provider, row: Dict[str, Any], timing: Optional[Dict[str, Any]] = None, *,
                move: bool = False) -> Dict[str, Any]:
    """Plan the visit once, through Providers' own visit workflow, with the timing the provider confirmed. A visit an
    interrupted plan already wrote is moved only to a time the provider gives now (``move``); a retry that gives none
    keeps the visit's own time, which the provider may have changed since."""
    wanted = timing or row.get("accepted_timing") or row["preferred_timing"]
    visit, created = await pv.plan(db, provider, horse_ids=row["horse_ids"], category=row["category"],
                                   service=_label(row), timing=wanted, operation_id=f"booking-{row['id']}")
    if visit.get("status") != "planned":
        # An interrupted plan wrote this visit and the provider cancelled it since: never link it. The request closes
        # (visit_cancelled) through the same settle every read uses.
        stored = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})
        await _settle(db, stored or row)
        raise HTTPException(409, "The visit planned for this request was cancelled, so the request closed.")
    if move and not created and visit.get("timing") != pv.normalize_timing(wanted, keep_mode=None):
        # An interrupted plan already wrote this visit at another time: move it, through the visit's own checks.
        visit = await pv.reschedule(db, provider, visit["id"], timing=wanted, reason="Confirmed for the booking request.",
                                    expected_revision=visit.get("revision", 0))
    ts = _now().isoformat()
    moved = await db[COLLECTION].update_one(   # the request records the time its visit is planned at
        {"id": row["id"], "status": ACCEPTED},
        {"$set": {"status": PLANNED, "visit_id": visit["id"], "accepted_timing": visit.get("timing"),
                  "visit_status": "planned", "planned_at": ts, "updated_at": ts},
         "$inc": {"version": 1}})
    fresh = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})
    if moved.matched_count != 1:
        if (fresh or {}).get("status") != PLANNED:   # closed meanwhile: the visit just planned is not wanted
            await _cancel_unfinished(db, row)
            raise HTTPException(409, "This request closed before the visit was planned.")
        return await _follow_visit(db, fresh, recheck=True)
    fresh = await _follow_visit(db, fresh, recheck=True)   # the visit may have moved, or been cancelled, since
    await _tell_planned(db, fresh)
    return fresh


KEEP_TIME_TRIES = 5


async def _visit_timing(db, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    visit = await db[pv.COLLECTION].find_one(
        {"id": row.get("visit_id"), "provider_user_id": row.get("provider_user_id")}, {"_id": 0, "timing": 1})
    return visit.get("timing") if visit else None


async def _keep_visit_time(db, row: Dict[str, Any]) -> Dict[str, Any]:
    """The visit may have moved since this plan read it (another plan, or one interrupted after moving it): the
    request copies the visit's time again, so a planned request always reads the time its visit is at. Each copy
    applies only while the request still holds the time this copy read, and is checked again after, so overlapping
    copies can't leave an older time behind."""
    for _ in range(KEEP_TIME_TRIES):
        timing = await _visit_timing(db, row)
        row = await _stored(db, row["id"]) or row   # what the request holds now, read after the visit
        if timing is None or timing == row.get("accepted_timing"):
            return row
        await db[COLLECTION].update_one({"id": row["id"], "status": PLANNED, "visit_id": row.get("visit_id"),
                                         "accepted_timing": row.get("accepted_timing")},
                                        {"$set": {"accepted_timing": timing}})
    return await _stored(db, row["id"]) or row


async def _stored(db, request_id: str) -> Optional[Dict[str, Any]]:
    return await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})


async def _tell_planned(db, row: Dict[str, Any]) -> None:
    """The requester hears the visit is planned (once: a replay sends it only if it never went). Not once the visit
    is cancelled: they hear that instead. The visit is read here, just before the notice, since a cancel can land
    after the caller read the request; and the notice is dated when the visit was planned, so a cancel landing even
    after this read is dated later and reads after it, whichever notice is written first."""
    status = await _visit_status(db, row)
    if not status or status == "cancelled":
        return
    await _notify(db, row["requester_user_id"], row, "provider_booking_request.planned",
                  f"{row.get('provider_name')} planned the visit", f"{_label(row)} is planned.",
                  f"/me/booking-requests/{row['id']}", list(row.get("horse_ids") or []), at=row.get("planned_at"))


async def _visit_status(db, row: Dict[str, Any]) -> Optional[str]:
    visit = await db[pv.COLLECTION].find_one(
        {"id": row.get("visit_id"), "provider_user_id": row.get("provider_user_id")}, {"_id": 0, "status": 1})
    return visit.get("status") if visit else None


# What the requester hears when the provider changes the visit (event key, title, summary).
VISIT_EVENTS = {
    "cancelled": ("provider_booking_request.visit_cancelled", "{provider} cancelled the visit",
                  "{label} won't go ahead. Send a new request to book again."),
    "rescheduled": ("provider_booking_request.visit_moved", "{provider} moved the visit",
                    "{label} has a new time. Open the request to see it."),
}


async def visit_changed(db, visit: Dict[str, Any], event: str) -> int:
    """After the provider cancels or reschedules a visit (routes/provider_visits.py), the booking request it was
    planned for follows it and the requester is told, as a group visit's owner side is
    (provider_visit_requests.visit_changed; lead, 22 Nov 2026). The visit names its request through the operation id
    ``booking-<id>``, read with the visit's own provider, since operation ids are unique per provider only. Never
    raises: the provider's change is saved. Returns how many were told."""
    op = visit.get("operation_id")
    if not enabled() or event not in VISIT_EVENTS or not isinstance(op, str) or not op.startswith("booking-"):
        return 0
    try:
        row = await db[COLLECTION].find_one({"id": op[len("booking-"):],
                                             "provider_user_id": visit.get("provider_user_id")}, {"_id": 0})
        if not row:
            return 0
        if event == "cancelled":
            # Through the same settle every read uses: an accepted request closes (a plan still finishing finds it
            # closed; one that finished first reads planned and follows), a planned one shows the cancel, and the
            # requester is told once per cancel. A read or retry does the same if this hook never runs.
            await _settle(db, row)
            return 1
        if row.get("status") != PLANNED or row.get("visit_id") != visit.get("id"):
            return 0
        row = await _keep_visit_time(db, row)
        return await _tell_visit(db, row, event, visit)
    except Exception:  # noqa: BLE001 - the provider's change stands; the request catches up on the next change
        logger.exception("booking request for visit %s did not follow its %s", visit.get("id"), event)
        return 0


async def _tell_visit(db, row: Dict[str, Any], event: str, visit: Dict[str, Any]) -> int:
    """One notice per requester, request, change and visit revision: a replay writes nothing new."""
    kind, title, summary = VISIT_EVENTS[event]
    words = {"provider": row.get("provider_name") or "Your provider", "label": _label(row)}
    from core import phone_notifications   # call time: harnesses stub core modules
    extra = None
    if event == "rescheduled" and phone_notifications.enabled() and \
            await pv.moved_later_today(db, {**visit, "id": visit.get("id") or row.get("visit_id")}):
        extra = phone_notifications.flags(moved_later_today=True)   # a same-day push (the lead's answer 2)
    told = await _notify(db, row["requester_user_id"], row, kind, title.format(**words), summary.format(**words),
                         f"/me/booking-requests/{row['id']}", list(row.get("horse_ids") or []),
                         event_id=f"{row['id']}:{event}:{visit.get('revision', 0)}", extra=extra)
    return 1 if told else 0


async def _own_request(db, user, request_id: str) -> Dict[str, Any]:
    _require_provider(user)
    row = await db[COLLECTION].find_one({"id": request_id, "provider_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Booking request not found")
    return row


async def accept(db, user, request_id: str, *, timing: Any = None):
    """The provider accepts: availability is confirmed, and the visit is planned now if every horse is reachable.
    Returns (view, newly accepted); a retry returns what was done."""
    row = await _own_request(db, user, request_id)
    if row.get("status") == PLANNED:
        row = await _follow_visit(db, row, recheck=True)   # a cancel or move whose hook or copy never ran
        await _tell_planned(db, row)   # a notice an interrupted accept never sent
        return provider_view(row), False
    if row.get("status") == ACCEPTED:   # a retry heals an accept that stopped before planning or telling anyone
        row = await _settle(db, row)
        if status_of(row) == ACCEPTED:
            await _tell_accepted(db, row)
            if await _all_reachable(db, row):
                if not pv.enabled():
                    raise HTTPException(409, "Provider visits are not switched on.")
                row = await _plan(db, user, row, await _timing_ahead(db, row, None))
        return provider_view(row), False
    row = await _settle(db, row)
    if status_of(row) != REQUESTED:
        raise HTTPException(409, "This request is no longer waiting for an answer.")
    if not pv.enabled():
        raise HTTPException(409, "Provider visits are not switched on.")
    if not await pd.shown_listing(db, row.get("listing_id")):
        raise HTTPException(409, "Your directory listing is not shown now, so the request can't be accepted.")
    if row.get("service_id"):
        offered = await db[psm.SERVICES].find_one({"id": row["service_id"], "provider_user_id": user.get("id"),
                                                   "active": True}, {"_id": 0, "terms_version": 1})
        if not offered or offered.get("terms_version") != (row.get("service") or {}).get("terms_version"):
            raise HTTPException(409, "The service's terms changed since this request was sent; ask the client to "
                                     "send it again.")
    chosen = pv.normalize_timing(timing) if timing is not None else row["preferred_timing"]
    ends = await pv.timing_ends(db, chosen, row.get("barn_id"))
    now = _now()
    if ends is not None and ends <= now:
        raise HTTPException(422, "The timing is in the past.")
    ts = now.isoformat()
    result = await db[COLLECTION].update_one(
        {"id": request_id, "status": REQUESTED, "version": row.get("version"), "respond_by": {"$gt": ts}},
        {"$set": {"status": ACCEPTED, "availability": CONFIRMED, "accepted_timing": chosen, "accepted_at": ts,
                  "share_by": (now + timedelta(days=SHARE_DAYS)).isoformat(), "updated_at": ts},
         "$inc": {"version": 1}})
    if result.matched_count != 1:
        stored = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0, "status": 1})
        if (stored or {}).get("status") in (ACCEPTED, PLANNED):   # a concurrent accept won: its result, as a retry
            return await accept(db, user, request_id, timing=timing)
        raise HTTPException(409, "This request changed meanwhile; reload it.")
    fresh = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})
    if await _all_reachable(db, fresh):
        try:
            fresh = await _plan(db, user, fresh)
        except HTTPException:
            stored = await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})
            if (stored or {}).get("status") == ACCEPTED:   # accepted stands: the requester and owner side still hear
                await _tell_accepted(db, stored)
            raise
    else:
        await _tell_accepted(db, fresh)
    return provider_view(fresh), True


async def _tell_accepted(db, row: Dict[str, Any]) -> None:
    """The requester hears the request was accepted, and the owner side of each unshared horse is asked to share."""
    await _notify(db, row["requester_user_id"], row, "provider_booking_request.accepted",
                  f"{row.get('provider_name')} can come", f"{_label(row)}: the visit is planned once every horse's care "
                  "records are shared.", f"/me/booking-requests/{row['id']}", list(row.get("horse_ids") or []))
    await _ask_to_share_on_accept(db, row)


async def plan(db, user, request_id: str, *, timing: Any = None):
    """The provider plans an accepted request's visit once every horse has been shared, at the time they confirmed
    or a new one if that has passed. Returns (view, newly planned)."""
    row = await _own_request(db, user, request_id)
    if row.get("status") == PLANNED:
        row = await _follow_visit(db, row, recheck=True)   # a cancel or move whose hook or copy never ran
        await _tell_planned(db, row)   # a notice an interrupted plan never sent
        return provider_view(row), False
    row = await _settle(db, row)
    if status_of(row) != ACCEPTED:
        raise HTTPException(409, "Only an accepted request is planned.")
    if not pv.enabled():
        raise HTTPException(409, "Provider visits are not switched on.")
    if not await _all_reachable(db, row):
        raise HTTPException(409, "Not every horse's care records are shared yet.")
    chosen = await _timing_ahead(db, row, timing)   # kept on the request by the plan's own fenced write
    return provider_view(await _plan(db, user, row, chosen, move=timing is not None)), True
