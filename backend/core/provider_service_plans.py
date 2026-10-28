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
  the horse, and an owner must still own it and be an adult. When none of the
  owners who were asked still owns the horse (a sale), the plan is suspended:
  the provider can no longer act on it and its view says the owners changed
  (whether such a plan ends or the new owner is asked is a founder question).
* A plan's category is one the provider's own access to the horse carries.
  Only the listed term fields are kept, and a reduced charge during a pause
  states its reduced price.
* A plan books nothing and charges nothing by itself: recurring invoices stay
  Finance's (core/provider_recurring_invoices.py) and are not wired here.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import agreement_lifecycle as al
from core import provider_features
from core.leasee_grants import OWNER_FIELDS, OWNER_LIST_FIELDS, is_owner_of
from core.minor_communication import resolve_minor_recipients
from core.provider_access import is_provider_user, provider_grants, require_provider_horse_access

FEATURE = "service_plans"
COLLECTION = "provider_service_plans"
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


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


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
    out = {"other"} if rows else set()
    for g in rows:
        category = g.get("category") or ROLE_CATEGORY.get((user.get("role") or "").strip().lower(), "other")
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


async def _party(db, user: Dict[str, Any], plan_id: str, *, acting: bool = True) -> tuple:
    """(plan, horse) when the caller is still a party now: the provider who still reaches the horse, or an
    adult who still owns it and was an acceptor. Anyone else gets 404. The provider cannot act on a plan
    none of whose asked owners still owns the horse (suspended)."""
    plan = await _load(db, plan_id)
    uid = user.get("id")
    horse = await db.horses.find_one({"id": plan.get("subject_id")}, {"_id": 0}) or {}
    if uid == plan.get("offeror_id") and is_provider_user(user):
        try:
            await require_provider_horse_access(db, user, plan["subject_id"])
        except HTTPException:
            raise HTTPException(404, "Plan not found") from None
        if acting and not await _current_acceptors(db, plan, horse):
            raise HTTPException(409, "The owners who agreed this plan no longer own the horse; it is suspended.")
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


def view(plan: Dict[str, Any], today: Optional[str] = None, *, suspended: bool = False) -> Dict[str, Any]:
    keys = ("id", "subject_id", "horse_name", "barn_id", "provider_name", "created_at", "updated_at")
    return {**{k: plan.get(k) for k in keys}, "suspended": suspended,
            "versions": [_sided(plan, v) for v in plan.get("versions") or []],
            "pauses": [_sided(plan, p) for p in plan.get("pauses") or []],
            "end_decisions": [_sided(plan, d) for d in plan.get("end_decisions") or []],
            "status": al.state_on(SUBJECT, plan, today)}


async def _notify(db, user_ids: List[str], plan: Dict[str, Any], event: str, title: str, summary: str,
                  link: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    for uid in user_ids:
        await db.notifications.insert_one({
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
    horse_id = body.get("horse_id")
    if not isinstance(horse_id, str):
        raise HTTPException(422, "horse_id is required.")
    await require_provider_horse_access(db, user, horse_id)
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
    await ensure_indexes(db)
    await db[COLLECTION].insert_one(dict(plan))
    await _tell_other_side(db, user, plan, "provider_service_plan.offered",
                           f"{plan['provider_name']} offers a {plan['versions'][0]['terms']['service']} plan.")
    return view(plan)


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
        out.append(view(row, suspended=not await _current_acceptors(db, row, horse)))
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
    plan, horse = await _party(db, user, plan_id, acting=False)
    return view(plan, suspended=not await _current_acceptors(db, plan, horse))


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
    return await _apply(db, user, plan_id, lambda p: al.end_on_agreed_date(SUBJECT, p, by=user["id"]),
                        "provider_service_plan.ending", "This plan ends on its agreed date.")


async def propose_pause(db, user, plan_id: str, body: Dict[str, Any]):
    days = body.get("end_date_effect_days", 0)
    return await _apply(db, user, plan_id, lambda p: al.propose_pause(
        SUBJECT, p, by=user["id"], starts_on=body.get("starts_on"), expected_return_on=body.get("expected_return_on"),
        effects=body.get("effects"), end_date_effect_days=days),
        "provider_service_plan.pause_proposed", "A pause to this plan is waiting for your decision.")


async def decide_pause(db, user, plan_id: str, pause_id: str, *, accept: bool, effects_hash: Optional[str]):
    return await _apply(db, user, plan_id, lambda p: al.decide_pause(p, pause_id, by=user["id"], accept=accept,
                                                                     effects_hash_seen=effects_hash),
                        "provider_service_plan.pause_decided", "Pause accepted." if accept else "Pause declined.")


async def withdraw_pause(db, user, plan_id: str, pause_id: str):
    return await _apply(db, user, plan_id, lambda p: al.withdraw_pause(p, pause_id, by=user["id"]),
                        "provider_service_plan.pause_withdrawn", "A proposed pause was withdrawn.")


async def record_return(db, user, plan_id: str, pause_id: str, *, review: Any):
    today = datetime.now(timezone.utc).date().isoformat()
    return await _apply(db, user, plan_id, lambda p: al.record_return(p, pause_id, by=user["id"], returned_on=today,
                                                                      review=review),
                        "provider_service_plan.returned", "The plan resumed after its pause.")
