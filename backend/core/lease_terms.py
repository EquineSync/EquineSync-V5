"""core/lease_terms.py — each lease's own rights, requirements and owner notices (FF-07-R002 slice B).

Founder, 3 Nov 2026 (design note ff07-r002-full-grant-path-design-2026-11-03.md): every lease is different. The owner
chooses, for each lease, what the lessee may do with the horse (rights), what the lessee takes on (requirements), and
two notices always stand (care decisions and issues reach the owner; a show organizer receives the owner's name and
contact only with the owner's recorded agreement). The lessee accepts the terms by signing the lease agreement, so
the terms are written while the lease awaits its agreement and are fixed once it is in effect; a change after that is
a new lease and a new agreement.

``permits`` is the read other features ask (Training's lessons and rides, show entry, planned rides): whether a person
may use a leased horse in a given way under the leases in effect on it. A horse with no lease in effect that carries
these terms is not restricted by a lease.

Money (who is invoiced, the lease fee, deposits) is recorded here and acted on only after Finance's review.

Care requests (founder C70, 8 Nov 2026: "yes", a lessee with care rights may send care requests): a right the owner
chooses for each lease (``rights.care_requests``) and the lessee accepts by signing, as every right here. Unlike riding,
it is granted only where a lease in effect says so: a lessee whose lease has no terms here, or one made before the
right existed, may not (HLC, 8 Nov: the record-only ``permitted_uses`` tick is not enforced and is not read). Behind
``CARE_LESSEE_CARE_REQUESTS_ENABLED``, off: the right is not offered, a lease cannot be given it, and nobody holds it.
The standing notice holds: every request a lessee sends is relayed to the owner (core.care_owner_requests).
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Mapping, Optional

RIDING_MODES = ("none", "unlimited", "per_week")
OTHER_RIDERS = ("owner", "barn_trainer", "lesson_students")
COST_CATEGORIES = ("board", "care", "training")
TRAINING_LEVELS = ("half", "full")
OFF_PROPERTY = ("allowed", "approval", "not_allowed")
PROFESSIONALS = ("trainer", "vet", "farrier")
USES = ("ride", "lesson", "training_ride", "compete", "visit", "care_request")
CARE_REQUESTS_ENV = "CARE_LESSEE_CARE_REQUESTS_ENABLED"


def care_requests_offered(env: Optional[Mapping[str, str]] = None) -> bool:
    value = (env if env is not None else os.environ).get(CARE_REQUESTS_ENV) or ""
    return value.strip().lower() in ("1", "true", "yes", "on")
# The wording the owner agrees to before a show organizer receives their name and contact (privacy, lead 3 Nov).
DISCLOSURE_WORDING = ("When the lessee enters this horse in a show, the show organizer receives the owner's name and "
                      "the contact the owner chose to share.")
DISCLOSURE_VERSION = "lease-show-organizer-v1"
STANDING_NOTICES = ("Care decisions and any issue with the horse are always relayed to the owner.",)


class TermsError(ValueError):
    """The terms as entered cannot be stored; the message says which field and why."""


KNOWN_KEYS = {
    "rights": {"riding", "lessons", "compete_and_haul", "visit_at_will", "other_riders", "no_sublease", "care_requests"},
    "rights.riding": {"mode", "rides_per_week", "independent"},
    "rights.other_riders": {*OTHER_RIDERS, "named_user_ids"},
    "requirements": {"costs", "lease_fee", "training_minimum", "ride_notice_hours", "rider_restrictions",
                     "exercise_minimum_per_week", "incident_reporting_hours", "off_property", "deposit", "equipment",
                     "ending", "own_professionals", "custom"},
    "requirements.costs": {"full_care", "categories"},
    "requirements.lease_fee": {"amount_cents", "interval"},
    "requirements.training_minimum": {"level", "trainer_confirms"},
    "requirements.deposit": {"amount_cents", "return_conditions"},
    "requirements.ending": {"notice_days", "trial_days", "return_condition"},
    "requirements.own_professionals": set(PROFESSIONALS),
}


def _obj(raw: Any, field: str) -> Dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise TermsError(f"{field} must be an object")
    known = KNOWN_KEYS.get(field.split("[")[0]) if "[" not in field else {"label", "text"}
    unknown = set(raw) - known if known is not None else set()
    if unknown:   # a misspelt term is refused, never silently dropped
        raise TermsError(f"Unknown {field} terms: " + ", ".join(sorted(unknown)))
    return raw


def _bool(raw: Dict[str, Any], key: str, field: str, default: bool = False) -> bool:
    value = raw.get(key, default)
    if not isinstance(value, bool):
        raise TermsError(f"{field}.{key} must be true or false")
    return value


def _int(raw: Dict[str, Any], key: str, field: str, low: int, high: int, required: bool = False) -> Optional[int]:
    value = raw.get(key)
    if value is None:
        if required:
            raise TermsError(f"{field}.{key} is required")
        return None
    if type(value) is not int or not low <= value <= high:
        raise TermsError(f"{field}.{key} must be a whole number from {low} to {high}")
    return value


def _choice(raw: Dict[str, Any], key: str, field: str, choices, default=None) -> Optional[str]:
    value = raw.get(key, default)
    if value is None:
        return None
    if value not in choices:
        raise TermsError(f"{field}.{key} must be one of: {', '.join(choices)}")
    return value


def _text(raw: Dict[str, Any], key: str, field: str, limit: int) -> Optional[str]:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise TermsError(f"{field}.{key} must be text")
    value = value.strip()
    if len(value) > limit:
        raise TermsError(f"{field}.{key} is longer than {limit} characters")
    return value or None


def _strings(raw: Dict[str, Any], key: str, field: str, *, limit: int, count: int) -> List[str]:
    values = raw.get(key) or []
    if not isinstance(values, list) or len(values) > count or not all(isinstance(v, str) for v in values):
        raise TermsError(f"{field}.{key} must be a list of at most {count} texts")
    out = [v.strip() for v in values if v.strip()]
    if any(len(v) > limit for v in out):
        raise TermsError(f"each of {field}.{key} is at most {limit} characters")
    return out


def clean(raw: Any) -> Dict[str, Any]:
    """The terms as stored. Raises TermsError naming the field on anything that cannot be stored."""
    raw = _obj(raw, "terms")
    unknown = set(raw) - {"rights", "requirements", "note"}
    if unknown:
        raise TermsError("Unknown terms: " + ", ".join(sorted(unknown)))

    r = _obj(raw.get("rights"), "rights")
    riding = _obj(r.get("riding"), "rights.riding")
    mode = _choice(riding, "mode", "rights.riding", RIDING_MODES, default="none")
    per_week = _int(riding, "rides_per_week", "rights.riding", 1, 14, required=mode == "per_week")
    others = _obj(r.get("other_riders"), "rights.other_riders")
    rights = {
        "riding": {"mode": mode, "rides_per_week": per_week if mode == "per_week" else None,
                   "independent": _bool(riding, "independent", "rights.riding", default=True)},
        "lessons": _bool(r, "lessons", "rights"),
        "compete_and_haul": _bool(r, "compete_and_haul", "rights"),
        "visit_at_will": _bool(r, "visit_at_will", "rights"),
        # Founder (3 Nov): the lease decides who besides the lessee may ride the horse while it runs.
        "other_riders": {**{k: _bool(others, k, "rights.other_riders") for k in OTHER_RIDERS},
                         "named_user_ids": _strings(others, "named_user_ids", "rights.other_riders", limit=64, count=10)},
        "no_sublease": _bool(r, "no_sublease", "rights", default=True),
    }
    if care_requests_offered():
        rights["care_requests"] = _bool(r, "care_requests", "rights")
    elif "care_requests" in r:   # not offered: refused as any unknown term, as before
        raise TermsError("Unknown rights terms: care_requests")

    q = _obj(raw.get("requirements"), "requirements")
    costs = _obj(q.get("costs"), "requirements.costs")
    full_care = _bool(costs, "full_care", "requirements.costs")
    categories = costs.get("categories") or []
    if not isinstance(categories, list) or any(c not in COST_CATEGORIES for c in categories):
        raise TermsError("requirements.costs.categories must come from: " + ", ".join(COST_CATEGORIES))
    fee = _obj(q.get("lease_fee"), "requirements.lease_fee")
    training = _obj(q.get("training_minimum"), "requirements.training_minimum")
    deposit = _obj(q.get("deposit"), "requirements.deposit")
    ending = _obj(q.get("ending"), "requirements.ending")
    pros = _obj(q.get("own_professionals"), "requirements.own_professionals")
    custom = q.get("custom") or []
    if not isinstance(custom, list) or len(custom) > 20:
        raise TermsError("requirements.custom must be a list of at most 20 items")
    custom_items = []
    for i, item in enumerate(custom):
        item = _obj(item, f"requirements.custom[{i}]")
        label = _text(item, "label", f"requirements.custom[{i}]", 80)
        if not label:
            raise TermsError(f"requirements.custom[{i}].label is required")
        custom_items.append({"label": label, "text": _text(item, "text", f"requirements.custom[{i}]", 500)})
    level = _choice(training, "level", "requirements.training_minimum", TRAINING_LEVELS)
    if training and not level:
        raise TermsError("requirements.training_minimum.level is required")
    requirements = {
        # "Full care": the lessee pays every cost of the horse. Who is invoiced is Finance's, after its review.
        "costs": {"full_care": full_care,
                  "categories": list(COST_CATEGORIES) if full_care else [c for c in COST_CATEGORIES if c in categories]},
        "lease_fee": ({"amount_cents": _int(fee, "amount_cents", "requirements.lease_fee", 1, 10_000_000, required=True),
                       "interval": _choice(fee, "interval", "requirements.lease_fee", ("month",), default="month")}
                      if fee else None),
        "training_minimum": ({"level": level,
                              "trainer_confirms": _bool(training, "trainer_confirms", "requirements.training_minimum")}
                             if level else None),
        "ride_notice_hours": _int(q, "ride_notice_hours", "requirements", 1, 168),
        "rider_restrictions": _strings(q, "rider_restrictions", "requirements", limit=200, count=10),
        "exercise_minimum_per_week": _int(q, "exercise_minimum_per_week", "requirements", 1, 14),
        "incident_reporting_hours": _int(q, "incident_reporting_hours", "requirements", 1, 168),
        "off_property": _choice(q, "off_property", "requirements", OFF_PROPERTY),
        "deposit": ({"amount_cents": _int(deposit, "amount_cents", "requirements.deposit", 1, 10_000_000, required=True),
                     "return_conditions": _text(deposit, "return_conditions", "requirements.deposit", 500)}
                    if deposit else None),
        "equipment": _text(q, "equipment", "requirements", 500),
        "ending": ({"notice_days": _int(ending, "notice_days", "requirements.ending", 0, 365),
                    "trial_days": _int(ending, "trial_days", "requirements.ending", 0, 365),
                    "return_condition": _text(ending, "return_condition", "requirements.ending", 500)}
                   if ending else None),
        "own_professionals": {k: _bool(pros, k, "requirements.own_professionals") for k in PROFESSIONALS},
        "custom": custom_items,
    }
    return {"rights": rights, "requirements": requirements, "note": _text(raw, "note", "terms", 1000)}


def disclosure_agreed(grant: Dict[str, Any]) -> bool:
    agreement = grant.get("show_disclosure") or {}
    return bool(agreement.get("agreed_at")) and agreement.get("version") == DISCLOSURE_VERSION


def _lessee_allowed(terms: Dict[str, Any], grant: Dict[str, Any], use: str) -> Dict[str, Any]:
    rights = terms.get("rights") or {}
    riding = rights.get("riding") or {}
    if use == "ride":
        if riding.get("mode") == "none":
            return {"allowed": False, "reason": "riding_not_granted"}
        return {"allowed": True, "rides_per_week": riding.get("rides_per_week"),
                "independent": riding.get("independent", True)}
    if use == "lesson":
        return {"allowed": bool(rights.get("lessons")), **({} if rights.get("lessons") else {"reason": "lessons_not_granted"})}
    if use == "compete":
        if not rights.get("compete_and_haul"):
            return {"allowed": False, "reason": "owner_approval_needed"}   # each show then needs the owner's approval
        if not disclosure_agreed(grant):
            return {"allowed": False, "reason": "owner_disclosure_missing"}
        return {"allowed": True}
    if use == "visit":
        return {"allowed": bool(rights.get("visit_at_will")),
                **({} if rights.get("visit_at_will") else {"reason": "visit_not_granted"})}
    if use == "care_request":
        if not care_requests_offered():
            return {"allowed": False, "reason": "care_requests_not_offered"}
        return {"allowed": rights.get("care_requests") is True,
                **({} if rights.get("care_requests") is True else {"reason": "care_requests_not_granted"})}
    return {"allowed": False, "reason": "not_a_lessee_use"}


def lease_answer(lease: Dict[str, Any], use: str) -> Dict[str, Any]:
    """What one lease allows its lessee (and the minors it covers): the answer from that lease alone."""
    terms = lease.get("lease_terms_v2")
    if not terms and use == "care_request":   # granted only where the lease says so
        return {"restricted": True, "allowed": False, "reason": "care_requests_not_granted", "lease_id": lease.get("id")}
    if not terms:
        return {"restricted": False, "allowed": True, "lease_id": lease.get("id")}
    return {"restricted": True, **_lessee_allowed(terms, lease, use), "lease_id": lease.get("id")}


def _other_allowed(terms: Dict[str, Any], *, use: str, person_user_id: str, is_owner: bool, is_trainer: bool) -> bool:
    others = (terms.get("rights") or {}).get("other_riders") or {}
    if person_user_id in (others.get("named_user_ids") or []):
        return True
    if is_owner:
        return bool(others.get("owner"))
    if use == "training_ride":
        return is_trainer and bool(others.get("barn_trainer"))
    if use == "lesson":
        return bool(others.get("lesson_students"))
    return False


async def covering_guardian_leases(db, *, barn_id: Optional[str], person_user_id: str,
                                   leases: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Founder C80 (3 Nov): a guardian's lease covers the minors they are a verified guardian of. Of ``leases``, the
    ones held by a guardian whose own link to this minor stands (the check HLC notices use:
    ``care_item_instructions.guardian_stands_for_minor``). Empty for an adult or a person with no standing guardian."""
    if not leases:
        return []
    from core.care_item_instructions import guardian_stands_for_minor
    from core.minor_communication import guardians_judged_by_the_caller, resolve_minor_recipients
    holders = {r.get("grantee_user_id") for r in leases} - {None}
    covered: List[Dict[str, Any]] = []
    with guardians_judged_by_the_caller():   # each guardian is judged below, with no scope
        minors = await resolve_minor_recipients(db, barn_id=barn_id or "", user_ids=[person_user_id])
    for minor in minors:
        for guardian in minor.get("guardian_user_ids") or []:
            if guardian in holders and await guardian_stands_for_minor(db, guardian, minor):
                covered.extend(r for r in leases if r.get("grantee_user_id") == guardian and r not in covered)
    return covered


async def permits(db, *, horse_id: str, person_user_id: str, use: str, now=None, on_date: Optional[str] = None,
                  event_id: Optional[str] = None) -> Dict[str, Any]:
    """Whether a person may use a leased horse in this way under the leases in effect on it.

    For ``compete``, name the show (``event_id`` for a Training event, or ``on_date`` for an outside show): a lessee
    whose lease needs the owner's approval for each show is allowed while an approval covers it (FF-07-R002 slice S,
    ``core.show_approvals``), with ``show_approval_id`` in the answer.

    ``restricted`` is False when no lease in effect carries these terms (nothing here limits anyone). A lessee is
    answered from their own lease's rights, and so is a minor their lease covers (founder C80: a guardian's lease
    covers the minors they are a verified guardian of, for every use it grants; role ``lessee_minor``, with
    ``lessee_user_id``). Anyone else who would ride (``ride``, ``lesson``, ``training_ride``) must be allowed by every
    lease in effect (founder, 3 Nov: the lease decides who else may ride)."""
    from core import leasee_grants as grants
    if use not in USES:
        raise ValueError(f"unknown use: {use}")
    rows = await db[grants.COLLECTION].find(
        {"horse_id": horse_id, "grant_type": grants.GRANT_TYPE, "status": grants.STATUS_ACTIVE}, {"_id": 0}).to_list(50)
    in_effect = [r for r in rows if grants.effective_status(r, now) == grants.STATUS_ACTIVE]
    if use == "care_request":
        # Granted, never assumed: only the person's own lease in effect, only where its terms say so. A guardian's
        # lease does not make its minors senders (a minor's request is made by their guardian).
        horse = await db.horses.find_one({"id": horse_id}, {"_id": 0, "barn_id": 1}) or {}
        # Only a lease at the horse's barn now: one left from a barn it moved from grants nothing.
        own = [lease_answer(r, use) for r in in_effect
               if r.get("grantee_user_id") == person_user_id and r.get("barn_id") == horse.get("barn_id")]
        if not own:
            return {"restricted": True, "allowed": False, "reason": "not_the_lessee"}
        best = next((a for a in own if a["allowed"]), own[0])
        return {"role": "lessee", **best}
    leases = [r for r in in_effect if r.get("lease_terms_v2")]
    if not leases:
        return {"restricted": False, "allowed": True}
    own = [r for r in in_effect if r.get("grantee_user_id") == person_user_id]
    if any(not r.get("lease_terms_v2") for r in own):
        # A lease without its own terms (made before them) limits nothing its lessee does.
        return {"restricted": False, "allowed": True, "role": "lessee"}
    if own:
        answers = [{**_lessee_allowed(r["lease_terms_v2"], r, use), "lease_id": r["id"]} for r in own]
        best = next((a for a in answers if a["allowed"]), answers[0])
        if use == "compete" and not best["allowed"] and (on_date or event_id):
            from core import show_approvals
            approval = await show_approvals.approval_covering(
                db, lease_ids=[a["lease_id"] for a in answers if a.get("reason") in show_approvals.NEEDS_APPROVAL],
                person_user_id=person_user_id, on_date=on_date, event_id=event_id)
            if approval:
                return {"restricted": True, "role": "lessee", "allowed": True, "lease_id": approval["lease_id"],
                        "show_approval_id": approval["id"]}
        return {"restricted": True, "role": "lessee", **best}
    horse = await db.horses.find_one({"id": horse_id}, {"_id": 0}) or {}
    other = await _other_answer(db, horse=horse, leases=leases, person_user_id=person_user_id, use=use)
    guardians = await covering_guardian_leases(db, barn_id=horse.get("barn_id"), person_user_id=person_user_id,
                                               leases=in_effect)
    if not guardians:
        return other
    if any(not r.get("lease_terms_v2") for r in guardians):
        # As for its lessee: a guardian's lease without its own terms limits nothing the minors it covers do.
        return {"restricted": False, "allowed": True, "role": "lessee_minor"}
    answers = [{**_lessee_allowed(r["lease_terms_v2"], r, use), "lease_id": r["id"],
                "lessee_user_id": r.get("grantee_user_id")} for r in guardians]
    best = next((a for a in answers if a["allowed"]), answers[0])
    if use == "compete" and not best["allowed"] and (on_date or event_id):
        # A show the guardian's lease needs approved for: the owner's approval of the guardian's request for that show
        # covers the minors the lease covers (C80 with slice S).
        from core import show_approvals
        for answer in answers:
            if answer.get("reason") not in show_approvals.NEEDS_APPROVAL:
                continue
            approval = await show_approvals.approval_covering(
                db, lease_ids=[answer["lease_id"]], person_user_id=answer["lessee_user_id"], on_date=on_date,
                event_id=event_id)
            if approval:
                return {"restricted": True, "role": "lessee_minor", "allowed": True, "lease_id": answer["lease_id"],
                        "lessee_user_id": answer["lessee_user_id"], "show_approval_id": approval["id"]}
    if not best["allowed"] and (other.get("allowed") or not other.get("restricted")):
        # The guardian's lease only adds: what the minor may do as an owner or a named rider stands (C71, C80).
        return other
    return {"restricted": True, "role": "lessee_minor", **best}


async def _other_answer(db, *, horse: Dict[str, Any], leases: List[Dict[str, Any]], person_user_id: str,
                        use: str) -> Dict[str, Any]:
    """The answer for someone who holds no lease in effect on the horse: the owner, or another rider."""
    from core import leasee_grants as grants
    from core.helpers import USER_SECRET_FIELDS
    person = await db.users.find_one({"id": person_user_id}, {"_id": 0, **{f: 0 for f in USER_SECRET_FIELDS}}) \
        or {"id": person_user_id}
    is_owner = await grants.acts_as_owner(db, person, horse)   # the same owner test the lease routes use
    if use in ("compete", "visit"):
        if is_owner:   # a lease never limits the owner seeing or showing their own horse
            return {"restricted": False, "allowed": True, "role": "owner"}
        return {"restricted": True, "role": "other", "allowed": False, "reason": "not_the_lessee"}
    is_trainer = grants.is_assigned_trainer(person, horse) or (
        (person.get("role") or "").strip().lower() == "trainer" and person.get("barn_id") == horse.get("barn_id"))
    blocked = [r["id"] for r in leases if not _other_allowed(r["lease_terms_v2"], use=use, person_user_id=person_user_id,
                                                             is_owner=is_owner, is_trainer=is_trainer)]
    if blocked:
        return {"restricted": True, "role": "other", "allowed": False, "reason": "rider_not_allowed_by_lease",
                "lease_id": blocked[0]}
    return {"restricted": True, "role": "other", "allowed": True}
