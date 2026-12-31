"""Recurring provider service plans (FF-46-R006), behind PROVIDER_FEATURES=service_plans.

Founder rule A25 (27 Oct 2026): a recurring provider service arrangement, such
as a monthly farrier or chiropractic plan, gets the same behaviour as lesson
and training agreements under QR-103, QR-104 and QR-106. That is guided change,
"Ending soon", a term then month-to-month, and an agreed pause. A one-off visit
has no agreement. The lifecycle itself is core/agreement_lifecycle.py; this
module is the provider-plan subject.

* The provider offers a plan for one horse they already reach
  (``require_provider_horse_access``). The horse's current owners, adults
  only, are the acceptor side, and any one of them decides for it.
* The terms name the service, its category, the price per period in cents and
  the cadence. A month-to-month continuation discloses its own price and the
  notice to end it. A pause states what happens to charges and to the
  scheduled visits.
* Each read, action and notice is checked live: the provider must still reach
  the horse, and an owner must still own it and be an adult.
* A sale ends the plan (founder, 28 Oct 2026). When none of the owners who were
  asked still owns the horse, the plan is terminated, by the hourly sweep
  (``end_sold_plans``, in core/lifespan.py) or the first time a party opens it,
  and the provider is told once. A horse record that is missing is never taken
  for a sale.
  If the provider still reaches the horse and their ``offer_to_new_owners``
  setting is on (the default), the notice says they may offer the new owner a
  new plan, which is a fresh agreement the new owner must accept. Nothing
  transfers. ``new_owner_range_miles`` (default 75) is stored but not yet
  applied: no location data exists to measure it, so whether the provider still
  serves the horse's barn decides.
* Own specialty only (founder, 28 Oct 2026): a plan's category is one the
  provider's own access to the horse carries, and "other" only for services
  that fit no category. Only the listed term fields are kept, and a reduced
  charge during a pause states its reduced price.
* ``billing_terms`` and ``billable_plan_ids`` are Finance's read of an agreed
  plan, for the recurring invoices it drives (founder, 28 Oct 2026).
* A plan books nothing and charges nothing by itself: recurring invoices stay
  Finance's (core/provider_recurring_invoices.py) and are not wired here.
* Retry: an offer may carry an ``operation_id``. A repeat under it returns the
  plan already made and tells no one again; a different offer under it is
  refused. Each change to a plan is checked against the plan's revision and its
  state (core/agreement_lifecycle.py), so a repeat of one is refused, never made
  twice.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import agreement_lifecycle as al
from core import provider_features
from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, is_owner_of
from core.minor_communication import resolve_minor_recipients
from core.provider_access import is_provider_user, provider_grants, require_provider_horse_access

log = logging.getLogger(__name__)

FEATURE = "service_plans"
# FF-46-R007 S3: a plan's end offers the barn's service-ending wrap-up, linked to the plan; the plan's own provider
# may open one and reads only that case (founder T-Q1 and the lead's rulings, 22 Nov 2026).
WRAPUP_FEATURE = "service_ending_wrapup"
WRAPUP_OFFERED = "provider_service_plan.wrap_up_offered"
COLLECTION = "provider_service_plans"
_OPERATION = re.compile(r"^[A-Za-z0-9_-]{8,120}$")   # as core/provider_booking_requests.py
OFFER_FIELDS = ("horse_id", "terms", "effective_from", "ends_on", "continuation", "continuation_terms")
CATEGORIES = ("vet", "farrier", "body_worker", "rehab", "other")   # as core/provider_visits.CATEGORIES
CADENCES = ("weekly", "every_2_weeks", "every_4_weeks", "monthly", "every_6_weeks", "every_8_weeks", "quarterly")
PAUSE_CHARGES = ("continue", "paused", "reduced")
PAUSE_VISITS = ("skipped", "made_up_later", "held_slot")
MAX_PRICE_CENTS = 10_000_000
# The plan categories an access row's own category allows (core/onboarding_import_kinds.PROVIDER_CATEGORIES on
# assignments; FD-27 grants carry vet, farrier or other). "other" is always open to a provider who reaches the
# horse; a row with no category falls back to the provider's role.
PLAN_CATEGORIES_FOR = {
    "vet": ("vet", "rehab"), "farrier": ("farrier",),
    "body_worker": ("body_worker", "rehab"), "chiropractor": ("body_worker", "rehab"),
    "massage": ("body_worker", "rehab"), "acupuncturist": ("body_worker", "rehab"),
}
ROLE_CATEGORY = {"veterinarian": "vet", "farrier": "farrier"}
# FD-27 ledger grants carry the role's category only (vet, farrier or other); a service provider's own
# signup type (core/signup_requirements.PROVIDER_TYPES) says which specialty that "other" really is.
PROVIDER_TYPE_CATEGORY = {"veterinarian": "vet", "farrier": "farrier", "bodyworker": "body_worker"}


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def wrapup_enabled(env=None) -> bool:
    """S3 needs the plans themselves, its own switch, and HLC's service_ending_links, which the link it offers and
    opens rides on. Off unless all three are named."""
    from core import horse_stays   # HLC's module (call time: it reads plans by collection only)
    return enabled(env) and provider_features.enabled(WRAPUP_FEATURE, env) and horse_stays.links_enabled(env)


def _cents(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_PRICE_CENTS


TERMS_FIELDS = ("service", "category", "price_cents", "cadence", "description")
CONTINUATION_FIELDS = ("price_cents", "notice_days")
PAUSE_FIELDS = ("charges", "visits", "reduced_price_cents", "note")


def _only(given: Dict[str, Any], allowed: tuple, what: str) -> Optional[str]:
    extra = sorted(set(given) - set(allowed))
    return f"{what} may only name: {', '.join(allowed)} (not {', '.join(extra)})." if extra else None


def _check_terms(terms: Dict[str, Any]) -> Optional[str]:
    why = _only(terms, TERMS_FIELDS, "terms")
    if why:
        return why
    if terms.get("description") is not None and (not isinstance(terms["description"], str)
                                                 or len(terms["description"]) > 1000):
        return "terms.description is text of at most 1000 characters."
    if terms.get("category") not in CATEGORIES:
        return f"terms.category is one of: {', '.join(CATEGORIES)}."
    if not isinstance(terms.get("service"), str) or not 1 <= len(terms["service"].strip()) <= 200:
        return "terms.service is a short name of the service."
    if not _cents(terms.get("price_cents")):
        return "terms.price_cents is a whole number of cents."
    if terms.get("cadence") not in CADENCES:
        return f"terms.cadence is one of: {', '.join(CADENCES)}."
    return None


def _check_continuation(cont: Dict[str, Any], terms: Dict[str, Any]) -> Optional[str]:
    why = _only(cont, CONTINUATION_FIELDS, "continuation_terms")
    if why:
        return why
    return None if _cents(cont.get("price_cents")) else "continuation_terms.price_cents is a whole number of cents."


def _check_pause(effects: Dict[str, Any]) -> Optional[str]:
    why = _only(effects, PAUSE_FIELDS, "effects")
    if why:
        return why
    if effects.get("charges") == "reduced" and not _cents(effects.get("reduced_price_cents")):
        return "A reduced charge states effects.reduced_price_cents."
    if effects.get("note") is not None and (not isinstance(effects["note"], str) or len(effects["note"]) > 500):
        return "effects.note is text of at most 500 characters."
    if effects.get("charges") not in PAUSE_CHARGES:
        return f"effects.charges is one of: {', '.join(PAUSE_CHARGES)}."
    if effects.get("visits") not in PAUSE_VISITS:
        return f"effects.visits is one of: {', '.join(PAUSE_VISITS)}."
    return None


SUBJECT = al.Subject(kind="provider_service_plan", terms_keys=("service", "category", "price_cents", "cadence"),
                     pause_effect_keys=("charges", "visits"), continuation_terms_keys=("price_cents", "notice_days"),
                     notice_days_key="notice_days", ending_soon_days=30, validate_terms=_check_terms,
                     validate_continuation=_check_continuation, validate_pause_effects=_check_pause)


def _owner_ids(horse: Dict[str, Any]) -> List[str]:
    ids = [horse.get(f) for f in OWNER_FIELDS] + [i for f in OWNER_LIST_FIELDS for i in (horse.get(f) or [])]
    return sorted({i for i in ids if isinstance(i, str) and i})


async def _adults(db, horse: Dict[str, Any], user_ids: List[str]) -> List[str]:
    minors = await resolve_minor_recipients(db, barn_id=horse.get("barn_id") or "", user_ids=user_ids) \
        if user_ids else []
    young = {m.get("user_id") for m in minors}
    return [u for u in user_ids if u not in young]


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index("id", unique=True, name="provider_service_plans_id")
    await db[COLLECTION].create_index([("offeror_id", 1), ("created_at", -1)], name="provider_service_plans_by_offeror")
    await db[COLLECTION].create_index([("acceptor_ids", 1), ("created_at", -1)],
                                      name="provider_service_plans_by_acceptor")
    await db[COLLECTION].create_index([("versions.status", 1), ("terminated", 1)],
                                      name="provider_service_plans_billable")
    # Partial, not sparse: a sparse compound index still holds every plan (offeror_id is always there), so plans
    # with no operation_id would collide as nulls. Only plans offered with one are indexed.
    await db[COLLECTION].create_index([("offeror_id", 1), ("operation_id", 1)], unique=True,
                                      name="provider_service_plans_operation",
                                      partialFilterExpression={"operation_id": {"$type": "string"}})


async def _load(db, plan_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": plan_id}, {"_id": 0}) if isinstance(plan_id, str) else None
    if not row:
        raise HTTPException(404, "Plan not found")
    return row


def _reaches(grant: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """A grant row reaches the horse where it is now (its barn too, as require_provider_horse_access)."""
    return grant.get("horse_id") == horse.get("id") and (not grant.get("barn_id")
                                                         or grant.get("barn_id") == horse.get("barn_id"))


async def allowed_categories(db, user: Dict[str, Any], horse: Dict[str, Any]) -> set:
    rows = [g for g in await provider_grants(db, user) if _reaches(g, horse)]
    out: set = set()   # "other" only through access whose category fits no plan category
    own_type = ((user.get("provider_type") or (user.get("profile") or {}).get("provider_type") or "")
                .strip().lower())
    for g in rows:
        category = g.get("category") or ROLE_CATEGORY.get((user.get("role") or "").strip().lower(), "other")
        if g.get("source") == "fd27_grant" and category == "other" and own_type in PROVIDER_TYPE_CATEGORY:
            category = PROVIDER_TYPE_CATEGORY[own_type]
        out.update(PLAN_CATEGORIES_FOR.get(category, ("other",)))
    return out


async def _current_acceptors(db, plan: Dict[str, Any], horse: Dict[str, Any]) -> List[str]:
    """The asked owners who still own the horse and are adults, now."""
    still = [a for a in plan.get("acceptor_ids") or [] if is_owner_of({"id": a}, horse)]
    return await _adults(db, horse, still)


async def _provider_reaches(db, plan: Dict[str, Any]) -> bool:
    provider = await db.users.find_one({"id": plan.get("offeror_id")}, {"_id": 0})
    if not provider or not is_provider_user(provider):
        return False
    horse = await db.horses.find_one({"id": plan.get("subject_id")}, {"_id": 0}) or {}
    return any(_reaches(g, horse) for g in await provider_grants(db, provider))


SETTINGS = "provider_service_plan_settings"
RANGE_NOTE = "Not yet applied: we use whether you still serve the horse's barn."
SOLD = "horse_sold"


async def settings_for(db, provider_id: str) -> Dict[str, Any]:
    row = await db[SETTINGS].find_one({"provider_user_id": provider_id}, {"_id": 0}) or {}
    return {"offer_to_new_owners": row.get("offer_to_new_owners", True),
            "new_owner_range_miles": row.get("new_owner_range_miles", 75), "range_note": RANGE_NOTE}


async def save_settings(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    offer_on, miles = body.get("offer_to_new_owners"), body.get("new_owner_range_miles")
    if not isinstance(offer_on, bool):
        raise HTTPException(422, "offer_to_new_owners is true or false.")
    if not isinstance(miles, int) or isinstance(miles, bool) or not 1 <= miles <= 500:
        raise HTTPException(422, "new_owner_range_miles is a whole number from 1 to 500.")
    await db[SETTINGS].update_one({"provider_user_id": user["id"]}, {"$set": {
        "provider_user_id": user["id"], "offer_to_new_owners": offer_on, "new_owner_range_miles": miles,
        "updated_at": datetime.now(timezone.utc).isoformat()}}, upsert=True)
    return await settings_for(db, user["id"])


async def _sold(db, plan: Dict[str, Any], horse: Dict[str, Any]) -> bool:
    """True once none of the asked owners still owns the horse; the first time, the plan is terminated and
    the provider told (once, by the write that records it)."""
    if plan.get("terminated"):
        return True
    if not horse.get("id"):   # a missing horse record is never taken for a sale
        return False
    if any(is_owner_of({"id": a}, horse) for a in plan.get("acceptor_ids") or []):
        return False
    now = datetime.now(timezone.utc).isoformat()
    done = await db[COLLECTION].update_one({"id": plan["id"], "terminated": {"$exists": False}},
                                           {"$set": {"terminated": {"reason": SOLD, "at": now}}})
    plan["terminated"] = {"reason": SOLD, "at": now}
    if done.modified_count == 1:
        settings = await settings_for(db, plan["offeror_id"])
        summary = f"{plan.get('horse_name') or 'The horse'} was sold, so this plan with the previous owner has ended."
        if settings["offer_to_new_owners"] and await _provider_reaches(db, plan):
            summary += " You still serve this horse's barn, so you can offer the new owner a new plan."
        await _notify(db, [plan["offeror_id"]], plan, "provider_service_plan.ended_by_sale",
                      f"Service plan ended: {plan.get('horse_name')}", summary, "/service-provider/service-plans")
    return True


async def _party(db, user: Dict[str, Any], plan_id: str, *, acting: bool = True) -> tuple:
    """(plan, horse) when the caller is still a party now: the provider who still reaches the horse, or an
    adult who still owns it and was an acceptor. Anyone else gets 404. Nobody acts on a plan a sale ended."""
    plan = await _load(db, plan_id)
    uid = user.get("id")
    horse = await db.horses.find_one({"id": plan.get("subject_id")}, {"_id": 0}) or {}
    if uid == plan.get("offeror_id") and is_provider_user(user):
        try:
            await require_provider_horse_access(db, user, plan["subject_id"])
        except HTTPException:
            raise HTTPException(404, "Plan not found") from None
        # Only a party's look records an end (and only the provider is left once owners sold).
        if await _sold(db, plan, horse) and acting:
            raise HTTPException(409, "This plan ended when the horse was sold.")
        return plan, horse
    if uid in (plan.get("acceptor_ids") or []) and is_owner_of(user, horse) and await _adults(db, horse, [uid]):
        return plan, horse
    raise HTTPException(404, "Plan not found")


def _sided(plan: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    """A record with each actor shown as a side, never a user id (an owner may be hidden from the provider)."""
    def side(uid: Any) -> Optional[str]:
        return None if uid is None else "provider" if uid == plan.get("offeror_id") else "owner"
    out = {k: v for k, v in row.items() if k not in ("proposed_by", "decided_by", "by", "agreement_id")}
    for key in ("proposed_by", "decided_by", "by"):
        if key in row:
            out[key.replace("_by", "") + "_side" if key != "by" else "side"] = side(row.get(key))
    if isinstance(row.get("return_review"), dict):
        review = row["return_review"]
        out["return_review"] = {"side": side(review.get("by")), "note": review.get("note"), "at": review.get("at")}
    return out


def view(plan: Dict[str, Any], today: Optional[str] = None) -> Dict[str, Any]:
    keys = ("id", "subject_id", "horse_name", "barn_id", "provider_name", "created_at", "updated_at")
    status = al.state_on(SUBJECT, plan, today)
    if plan.get("terminated"):
        status = {**status, "state": al.ENDED, "ended_reason": plan["terminated"]["reason"]}
    return {**{k: plan.get(k) for k in keys}, "terminated": plan.get("terminated"),
            "versions": [_sided(plan, v) for v in plan.get("versions") or []],
            "pauses": [_sided(plan, p) for p in plan.get("pauses") or []],
            "end_decisions": [_sided(plan, d) for d in plan.get("end_decisions") or []],
            "status": status}


async def _notify(db, user_ids: List[str], plan: Dict[str, Any], event: str, title: str, summary: str,
                  link: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    for uid in user_ids:
        from core import in_app_notices  # C47: the one in-app notice writer (call time)
        await in_app_notices.insert_one(db, {
            "id": str(uuid.uuid4()), "user_id": uid, "event_id": plan["id"], "event_type": event,
            "category": "providers", "title": title, "summary": summary, "link": link, "link_label": "Review",
            "task_id": None, "subject_horse_ids": [plan.get("subject_id")], "occurred_at": now, "read_at": None,
            "created_at": now})


async def _tell_other_side(db, user: Dict[str, Any], plan: Dict[str, Any], event: str, summary: str) -> None:
    """Only to the other side's people who can act on it now (who still own the horse, or still reach it)."""
    horse = await db.horses.find_one({"id": plan.get("subject_id")}, {"_id": 0}) or {}
    if user.get("id") == plan.get("offeror_id"):
        await _notify(db, await _current_acceptors(db, plan, horse), plan, event,
                      f"Service plan: {plan.get('horse_name')}", summary, "/me/service-plans")
    elif await _provider_reaches(db, plan):
        await _notify(db, [plan["offeror_id"]], plan, event, f"Service plan: {plan.get('horse_name')}", summary,
                      "/service-provider/service-plans")


async def offer(db, user: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """The provider offers a plan for a horse they reach; the horse's adult owners decide."""
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    operation_id = body.get("operation_id")
    if operation_id is not None and (not isinstance(operation_id, str) or not _OPERATION.fullmatch(operation_id)):
        raise HTTPException(422, "operation_id is 8 to 120 letters, digits, _ or -")
    horse_id = body.get("horse_id")
    if not isinstance(horse_id, str):
        raise HTTPException(422, "horse_id is required.")
    await require_provider_horse_access(db, user, horse_id)
    asked = hashlib.sha256(json.dumps({k: body.get(k) for k in OFFER_FIELDS}, sort_keys=True, separators=(",", ":"),
                                      default=str).encode()).hexdigest()

    async def replay(earlier: Dict[str, Any]) -> Dict[str, Any]:
        if earlier.get("operation_asked") != asked:
            raise HTTPException(409, "That operation_id names another offer.")
        return {**await get(db, user, earlier["id"]), "replayed": True}

    if operation_id:   # a repeat returns the plan made under it, as it stands now, and tells no one again
        earlier = await db[COLLECTION].find_one({"offeror_id": user["id"], "operation_id": operation_id}, {"_id": 0})
        if earlier:
            return await replay(earlier)
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0}) or {}
    terms = body.get("terms") if isinstance(body.get("terms"), dict) else {}
    if terms.get("category") in CATEGORIES and terms["category"] not in await allowed_categories(db, user, horse):
        raise HTTPException(422, "A plan's category is one your access to this horse carries.")
    owners = await _adults(db, horse, [o for o in _owner_ids(horse) if o != user.get("id")])
    if not owners:   # never says why (an owner's age is not the provider's to learn)
        raise HTTPException(409, "No plan can be offered for this horse right now.")
    plan = al.new_agreement(SUBJECT, subject_id=horse_id, offeror_id=user["id"], acceptor_ids=owners,
                            terms=body.get("terms"), effective_from=body.get("effective_from"),
                            ends_on=body.get("ends_on"), continuation=body.get("continuation"),
                            continuation_terms=body.get("continuation_terms"))
    plan.update({"horse_name": horse.get("name"), "barn_id": horse.get("barn_id"),
                 "provider_name": user.get("full_name") or user.get("email")})
    if operation_id:
        plan.update({"operation_id": operation_id, "operation_asked": asked})
    await ensure_indexes(db)
    try:
        await db[COLLECTION].insert_one(dict(plan))
    except DuplicateKeyError:   # the same offer raced in under the same operation_id
        earlier = await db[COLLECTION].find_one({"offeror_id": user["id"], "operation_id": operation_id},
                                                {"_id": 0}) if operation_id else None
        if not earlier:
            raise
        return await replay(earlier)
    await _tell_other_side(db, user, plan, "provider_service_plan.offered",
                           f"{plan['provider_name']} offers a {plan['versions'][0]['terms']['service']} plan.")
    return {**view(plan), "replayed": False}


async def for_provider(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The provider's plans on horses they still reach (checked live, as each read is)."""
    if not is_provider_user(user):
        raise HTTPException(403, "Service provider account required")
    grants = await provider_grants(db, user)
    rows = await db[COLLECTION].find({"offeror_id": user.get("id")}, {"_id": 0}).sort("created_at", -1).to_list(500)
    out = []
    for row in rows:
        horse = await db.horses.find_one({"id": row.get("subject_id")}, {"_id": 0}) or {}
        if not any(_reaches(g, horse) for g in grants):
            continue
        await _sold(db, row, horse)
        out.append(view(row))
    return out


async def for_owner(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"acceptor_ids": user.get("id")}, {"_id": 0}).sort("created_at", -1) \
        .to_list(500)
    out = []
    for row in rows:
        horse = await db.horses.find_one({"id": row.get("subject_id")}, {"_id": 0}) or {}
        if is_owner_of(user, horse):   # a horse sold since is no longer theirs to see
            out.append(view(row))
    return out


async def get(db, user: Dict[str, Any], plan_id: str) -> Dict[str, Any]:
    plan, _ = await _party(db, user, plan_id, acting=False)
    return view(plan)


async def compare(db, user: Dict[str, Any], plan_id: str, number: int) -> Dict[str, Any]:
    plan, _ = await _party(db, user, plan_id, acting=False)
    return al.compare(plan, number)


async def _apply(db, user: Dict[str, Any], plan_id: str, change, event: Optional[str] = None,
                 summary: Optional[str] = None) -> Dict[str, Any]:
    plan, _ = await _party(db, user, plan_id)
    saved = await al.save(db, COLLECTION, plan, change(plan))
    if event:
        await _tell_other_side(db, user, saved, event, summary or "")
    return view(saved)


async def propose(db, user, plan_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    plan, _ = await _party(db, user, plan_id)   # a non-party learns nothing, the category included
    first = (plan.get("versions") or [{}])[0].get("terms") or {}
    if isinstance(body.get("terms"), dict) and body["terms"].get("category") != first.get("category"):
        raise HTTPException(422, "A plan keeps its category; offer a new plan for another service.")
    latest = max((v for v in plan.get("versions") or [] if v.get("status") == al.ACCEPTED),
                 key=lambda v: v["number"], default=None)
    end = al.effective_end(plan, latest) if latest else None
    starts = body.get("effective_from") if isinstance(body.get("effective_from"), str) else ""
    if latest and latest.get("continuation") == al.MONTH_TO_MONTH and end and starts > end \
            and isinstance(body.get("terms"), dict) \
            and body["terms"].get("price_cents") != latest["terms"].get("price_cents"):
        # While continuing, the continuation price is what bills: change that, never the term price.
        raise HTTPException(422, "This plan is continuing month to month; change continuation_terms.price_cents, "
                                 "not the term price.")
    keep = {k: body[k] if k in body else al.KEEP for k in ("ends_on", "continuation", "continuation_terms")}
    return await _apply(db, user, plan_id, lambda p: al.propose(
        SUBJECT, p, by=user["id"], terms=body.get("terms"), effective_from=body.get("effective_from"),
        supersede=bool(body.get("supersede")), **keep),
        "provider_service_plan.change_proposed", "A change to this plan is waiting for your decision.")


async def decide(db, user, plan_id: str, number: int, *, accept: bool, terms_hash: Optional[str]):
    return await _apply(db, user, plan_id, lambda p: al.decide(p, number, by=user["id"], accept=accept,
                                                               terms_hash_seen=terms_hash),
                        "provider_service_plan.decided", "Accepted." if accept else "Declined.")


async def withdraw(db, user, plan_id: str, number: int):
    return await _apply(db, user, plan_id, lambda p: al.withdraw(p, number, by=user["id"]),
                        "provider_service_plan.withdrawn", "A proposed change was withdrawn.")


async def end(db, user, plan_id: str):
    ended = await _apply(db, user, plan_id, lambda p: al.end_on_agreed_date(SUBJECT, p, by=user["id"]),
                         "provider_service_plan.ending", "This plan ends on its agreed date.")
    if wrapup_enabled():
        await _offer_wrap_up(db, plan_id)
    return ended


async def _offer_wrap_up(db, plan_id: str) -> int:
    """Founder T-Q1, 22 Nov 2026: "T-Q1 yes, offered but never opened by itself". Once a plan's end on its agreed
    date is recorded, the horse's owner side and barn management, as horse_stays reads them now, are offered a
    service-ending wrap-up linked to the plan. Nothing is opened. One notice per person and end, however often this
    runs, and nothing here can fail the end, which has already happened. A sale ends a plan another way and offers
    nothing: the horse is leaving."""
    from core import horse_stays, in_app_notices   # call time; in_app_notices is the one notice writer (C47)
    sent = 0
    try:
        plan = await _load(db, plan_id)
        decision = next((d for d in reversed(plan.get("end_decisions") or [])
                         if d.get("status") == al.ACCEPTED and d.get("choice") == al.END_ON_AGREED_DATE), None)
        horse = await db.horses.find_one({"id": plan.get("subject_id")}, {"_id": 0})
        if not decision or not horse or plan.get("terminated"):
            return 0
        name = horse.get("name") or "the horse"
        version = next((v for v in reversed(plan.get("versions") or []) if v.get("status") == al.ACCEPTED), {})
        service = (version.get("terms") or {}).get("service") or "service"
        summary = (f"{plan.get('provider_name') or 'The provider'}'s {service} plan for {name} ends on "
                   f"{decision['ends_on']}. You can open a service-ending wrap-up linked to it; nothing opens until "
                   f"you do.")
        now = datetime.now(timezone.utc).isoformat()
        # Once per person and end: end_on_agreed_date refuses a second end for the same version before this runs,
        # and the stable id makes the store refuse an overlapping write.
        for uid in await horse_stays.people_for_wrap_up(db, horse):
            nid = "pswu_" + hashlib.sha256(f"{uid}|{plan['id']}|{decision['id']}".encode()).hexdigest()[:32]
            try:
                await in_app_notices.insert_one(db, {
                    "_id": nid, "id": nid, "user_id": uid, "event_id": plan["id"], "event_type": WRAPUP_OFFERED,
                    "category": "providers", "title": f"Service ending: {name}", "summary": summary,
                    "link": "/horse-stays", "link_label": "Open", "task_id": None,
                    "subject_horse_ids": [plan.get("subject_id")], "occurred_at": now, "read_at": None,
                    "created_at": now})
                sent += 1
            except DuplicateKeyError:
                continue   # an overlapping call wrote it first
    except Exception:  # noqa: BLE001 - the plan's end stands; a missing offer is only a missing notice
        log.exception("wrap-up offer for plan %s failed", plan_id)
    return sent


async def own_plan_for_wrap_up(db, user: Dict[str, Any], plan_id: Any, horse: Dict[str, Any],
                               barn_id: Optional[str]) -> Optional[str]:
    """The plan a provider may open a service ending for (lead, 22 Nov 2026: "the provider for their plan"): their
    own agreed plan for this horse at this barn, as horse_stays' own link check requires of a plan, not ended by a
    sale, while they still reach the horse. A horse-level grant reaches it at any barn, so the plan's barn is
    checked too. The plan id, or None for any miss. Only a provider offers a plan, and ``_provider_reaches``
    re-reads the offeror as one."""
    if not barn_id or not user.get("id") or not isinstance(plan_id, str):
        return None
    plan = await db[COLLECTION].find_one({"id": plan_id}, {"_id": 0})
    if (not plan or plan.get("offeror_id") != user["id"] or plan.get("subject_id") != horse.get("id")
            or plan.get("barn_id") != barn_id
            or not any(v.get("status") == al.ACCEPTED for v in plan.get("versions") or [])):
        return None
    if await _sold(db, plan, horse):   # a sale ends it, recorded or not yet: this look records it, as any party's does
        return None
    return plan["id"] if await _provider_reaches(db, plan) else None


async def provider_may_read(db, user: Dict[str, Any], plan_id: Any) -> bool:
    """Whether this person may read the wrap-up for this plan now: it is their own plan, and they still reach the
    horse (the owner's FD-27 grant, or an assignment), checked at each read."""
    if not user.get("id") or not isinstance(plan_id, str):
        return False
    plan = await db[COLLECTION].find_one({"id": plan_id}, {"_id": 0})
    return bool(plan) and plan.get("offeror_id") == user["id"] and await _provider_reaches(db, plan)


# --- The price a day bills at, and a reduced charge below it (FF-46-R006 Q10, approved 28 Dec 2026) -------------

def _continuing(plan: Dict[str, Any], version: Dict[str, Any], day: str) -> bool:
    """Whether ``day`` is in ``version``'s month-to-month continuation: past its end, as the days its agreed pauses
    added moved it. Continuing is a matter of dates, whatever the state shows (notice given during it reads
    ending_soon)."""
    end = al.effective_end(plan, version)
    return bool(end) and day > end and version.get("continuation") == al.MONTH_TO_MONTH


def _price_on(plan: Dict[str, Any], version: Dict[str, Any], day: str) -> Any:
    """The price invoices charge on ``day`` under ``version``: the continuation's price once it continues month to
    month, else the term's price."""
    if _continuing(plan, version, day):
        return (version.get("continuation_terms") or {}).get("price_cents")
    return version["terms"]["price_cents"]


REDUCED_NOT_BELOW = "A reduced charge must be lower than the plan's price when the pause starts."
REDUCED_NO_LONGER_BELOW = ("The plan's price when this pause starts is no longer above its reduced charge. "
                           "Decline this pause, then propose a new one with a lower reduced charge.")


def _reduced_not_below(plan: Dict[str, Any], pause: Dict[str, Any]) -> bool:
    """Whether a reduced-charge pause asks as much as the plan's price on its start date, or more: the price the
    version governing that day bills at. A pause's own days added to the end never move its start across the end
    (only a pause inside the term may add any), so the plan before or after this pause gives the same price."""
    effects = pause.get("effects") or {}
    if effects.get("charges") != "reduced":
        return False
    version = al.governing_version(plan, pause["starts_on"])
    price = _price_on(plan, version, pause["starts_on"]) if version else None
    return _cents(price) and effects.get("reduced_price_cents") >= price


async def propose_pause(db, user, plan_id: str, body: Dict[str, Any]):
    days = body.get("end_date_effect_days", 0)

    def change(plan):
        after = al.propose_pause(SUBJECT, plan, by=user["id"], starts_on=body.get("starts_on"),
                                 expected_return_on=body.get("expected_return_on"), effects=body.get("effects"),
                                 end_date_effect_days=days)
        if _reduced_not_below(after, after["pauses"][-1]):
            raise HTTPException(422, REDUCED_NOT_BELOW)
        return after
    return await _apply(db, user, plan_id, change,
                        "provider_service_plan.pause_proposed", "A pause to this plan is waiting for your decision.")


async def decide_pause(db, user, plan_id: str, pause_id: str, *, accept: bool, effects_hash: Optional[str]):
    def change(plan):
        after = al.decide_pause(plan, pause_id, by=user["id"], accept=accept, effects_hash_seen=effects_hash)
        # Checked again on accept: a price change agreed while the pause waited can bring the start-date price down
        # to its reduced charge. A reduced charge is agreed only here, so a decline or a return is never refused.
        if accept and _reduced_not_below(plan, next(p for p in plan["pauses"] if p["id"] == pause_id)):
            raise HTTPException(409, REDUCED_NO_LONGER_BELOW)
        return after
    return await _apply(db, user, plan_id, change,
                        "provider_service_plan.pause_decided", "Pause accepted." if accept else "Pause declined.")


async def withdraw_pause(db, user, plan_id: str, pause_id: str):
    return await _apply(db, user, plan_id, lambda p: al.withdraw_pause(p, pause_id, by=user["id"]),
                        "provider_service_plan.pause_withdrawn", "A proposed pause was withdrawn.")


async def record_return(db, user, plan_id: str, pause_id: str, *, review: Any):
    today = datetime.now(timezone.utc).date().isoformat()
    return await _apply(db, user, plan_id, lambda p: al.record_return(p, pause_id, by=user["id"], returned_on=today,
                                                                      review=review),
                        "provider_service_plan.returned", "The plan resumed after its pause.")


# --- Finance's read of an agreed plan (founder, 28 Oct 2026: a plan drives the provider's recurring invoices) --

async def billing_terms(db, plan_or_id: Any, on: str) -> Optional[Dict[str, Any]]:
    """What an agreed plan bills on day ``on``, or None when nothing is billable: not started, ended (a sold
    horse included), the provider no longer reaches the horse, or no asked adult owner still owns it. Read-only.
    Finance bills each period at the terms governing on its start day, keyed on (plan_id, period_start), and
    applies payer designation on top of ``owner_user_id``."""
    plan = await _load(db, plan_or_id) if isinstance(plan_or_id, str) else plan_or_id
    if not plan or plan.get("terminated"):
        return None
    horse = await db.horses.find_one({"id": plan.get("subject_id")}, {"_id": 0}) or {}
    current = await _current_acceptors(db, plan, horse)
    if not current or not await _provider_reaches(db, plan):
        return None
    status = al.state_on(SUBJECT, plan, on)
    version = al.governing_version(plan, on)
    if not version or status["state"] in (al.NOT_STARTED, al.ENDED):
        return None
    end = al.effective_end(plan, version)
    continuing = _continuing(plan, version, on)
    accepting = version["proposed_by"] if version.get("proposed_by") in (plan.get("acceptor_ids") or []) \
        else version.get("decided_by")
    owner = accepting if accepting in current else current[0]   # the accepting owner first, else another asked one
    terms = version["terms"]
    price = _price_on(plan, version, on)   # the same price a pause's reduced charge must be lower than
    pause = status.get("pause")
    return {
        "plan_id": plan["id"], "horse_id": plan.get("subject_id"), "barn_id": horse.get("barn_id"),
        "provider_user_id": plan["offeror_id"], "payee_user_id": plan["offeror_id"], "owner_user_id": owner,
        "payer_user_id": owner, "version": version["number"], "terms_ref": version["terms_hash"],
        "service": terms["service"], "category": terms["category"], "cadence": terms["cadence"],
        "price_cents": price, "effective_from": version["effective_from"],
        # the fixed term's end while in it (Finance clips its last period here; the continuation starts after)
        "term_ends_on": None if continuing else end,
        "anchor": (date.fromisoformat(end) + timedelta(days=1)).isoformat() if continuing and end
        else _cadence_anchor(plan, version),
        "state": al.PAUSED if status["state"] == al.PAUSED else status["state"],
        "pause": {"charges": pause["effects"].get("charges"),
                  "reduced_price_cents": pause["effects"].get("reduced_price_cents"),
                  "starts_on": pause["starts_on"], "returns_on": pause.get("expected_return_on")} if pause else None,
    }


def _cadence_anchor(plan: Dict[str, Any], version: Dict[str, Any]) -> str:
    """Where the billing cadence runs from: the start of the run of governing versions with this version's
    cadence within one term, so a price change mid-term keeps the period chain (no period billed twice). A
    cadence change, a renewal (back to back or after a lapse) and the start of a continuation each begin
    their own chain."""
    governed = sorted({v["effective_from"]: v for v in plan.get("versions") or [] if v.get("status") == al.ACCEPTED
                       and (al.governing_version(plan, v["effective_from"]) or {}).get("number") == v["number"]
                       }.values(), key=lambda v: v["effective_from"])
    anchor, later = version["effective_from"], version
    for v in reversed([g for g in governed if g["effective_from"] < version["effective_from"]]):
        if v["terms"].get("cadence") != version["terms"].get("cadence"):
            break
        end = al.effective_end(plan, v)
        day_before = (date.fromisoformat(later["effective_from"]) - timedelta(days=1)).isoformat()
        if end and v.get("continuation") != al.MONTH_TO_MONTH and end <= day_before:
            break   # its term ended before the next began (back to back, or after a gap): a renewal starts its
            # own chain, so the last term period is clipped at term_ends_on whenever the renewal was accepted
        if end and v.get("continuation") == al.MONTH_TO_MONTH and later["effective_from"] > end:
            # it was continuing when the next began: the chain is the continuation's, from its own start
            anchor = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
            break
        anchor, later = v["effective_from"], v
    return anchor


async def billable_plan_ids(db, on: str) -> List[str]:
    """Plans that may bill on ``on``: agreed and not ended by a sale (billing_terms decides each). Every one,
    in a stable order."""
    rows = await db[COLLECTION].find({"versions.status": al.ACCEPTED, "terminated": {"$exists": False}},
                                     {"_id": 0, "id": 1}).sort("id", 1).to_list(None)
    return [r["id"] for r in rows]


async def end_sold_plans(db) -> Dict[str, int]:
    """The hourly sweep: end each plan none of whose asked owners still owns the horse, telling the provider."""
    counts = {"checked": 0, "ended": 0}
    async for plan in db[COLLECTION].find({"terminated": {"$exists": False}}, {"_id": 0}):
        counts["checked"] += 1
        horse = await db.horses.find_one({"id": plan.get("subject_id")}, {"_id": 0}) or {}
        if await _sold(db, plan, horse):
            counts["ended"] += 1
    return counts
