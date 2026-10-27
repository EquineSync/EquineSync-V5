"""Testimonial consent records (FF-45-R005), behind PROVIDER_FEATURES=testimonial_consents.

Founder decisions 27 Oct 2026 (FOUNDER_ROW_DECISIONS A11 + B10, "Build consent
in-app"): each testimonial needs the person's written consent naming the
testimonial itself, the media (quote, photo, video), the channels (site,
social, ads), the audience and an end date. It is revocable at any time. A
minor's testimonial needs a guardian's authorization and the minor's own
assent. No payment or credit is given in exchange for a testimonial; any other
incentive is disclosed.

Flow:
* platform staff record a request for one person (an EquineSync account);
* the person signs it by typing their name against the exact terms shown
  (``terms_hash``), or declines;
* for a minor (core.minor_communication.resolve_minor_recipients, which reads
  the person's own records and only current guardians), the signature is the
  minor's assent and a current guardian must also authorize; it is in force
  only with both;
* the person, a current guardian, or staff recording a revocation received
  elsewhere can revoke it at any time, and that is final;
* ``usable`` answers whether a given medium and channel may be used on a date.

The terms of a request are fixed once recorded; a change is a new request.
EquineSync does not publish anything: this is the record marketing checks.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import provider_features
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from core.minor_communication import resolve_minor_recipients

FEATURE = "testimonial_consents"
COLLECTION = "testimonial_consents"
MEDIA = ("quote", "photo", "video")
CHANNELS = ("site", "social", "ads")
STAFF_ROLES = ("super_admin", "platform_admin")
INCENTIVES = ("none", "non_monetary")
REFUSED_INCENTIVES = ("payment", "credit")   # founder: never in exchange for a testimonial
MAX_TERM_DAYS = 5 * 366   # a sanity bound on the end date, not a policy
REQUESTED, ACTIVE, DECLINED, REVOKED, WITHDRAWN = "requested", "active", "declined", "revoked", "withdrawn"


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


def _choices(value: Any, allowed: tuple, field: str) -> List[str]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        raise HTTPException(422, f"{field} lists one or more of: {', '.join(allowed)}.")
    picked = sorted(set(value))
    if any(v not in allowed for v in picked):
        raise HTTPException(422, f"{field} lists one or more of: {', '.join(allowed)}.")
    return picked


def _end_date(value: Any) -> str:
    try:
        day = date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        day = None
    today = datetime.now(timezone.utc).date()
    if not day or day <= today:
        raise HTTPException(422, "ends_on is a date (YYYY-MM-DD) after today.")
    if day > today + timedelta(days=MAX_TERM_DAYS):
        raise HTTPException(422, "ends_on is at most five years away.")
    return day.isoformat()


def _incentive(value: Any) -> Dict[str, Any]:
    raw = value if isinstance(value, dict) else {"type": "none"} if value is None else None
    if raw is None:
        raise HTTPException(422, "incentive is an object with a type.")
    kind = raw.get("type")
    if kind in REFUSED_INCENTIVES:
        raise HTTPException(422, "No payment or credit is given in exchange for a testimonial.")
    if kind not in INCENTIVES:
        raise HTTPException(422, f"incentive type is one of: {', '.join(INCENTIVES)}.")
    if kind == "none":
        return {"type": "none", "disclosure": None}
    disclosure = _text(raw.get("disclosure"), 1000, "incentive disclosure", required=True)
    return {"type": kind, "disclosure": disclosure}


TERM_KEYS = ("subject_user_id", "testimonial", "media", "channels", "audience", "ends_on", "incentive")


def terms_hash(row: Dict[str, Any]) -> str:
    """The exact terms the person agrees to; signing names this hash."""
    terms = {k: row.get(k) for k in TERM_KEYS}
    return hashlib.sha256(json.dumps(terms, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in row.items() if k not in ("_id",)}


async def _person(db, user_id: Any) -> Dict[str, Any]:
    if not isinstance(user_id, str) or not user_id:
        raise HTTPException(422, "subject_user_id is required.")
    person = await db.users.find_one({"id": user_id}, {**PRINCIPAL_STATUS_PROJECTION, "full_name": 1, "barn_id": 1})
    if not person or not principal_is_current(person):
        raise HTTPException(404, "Person not found")
    return person


async def _minor(db, person: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The person's minor classification and their current guardians, or None for an adult."""
    found = await resolve_minor_recipients(db, barn_id=person.get("barn_id") or "", user_ids=[person["id"]])
    return found[0] if found else None


async def request(db, staff: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    person = await _person(db, body.get("subject_user_id"))
    row: Dict[str, Any] = {
        "id": f"tcs_{uuid.uuid4().hex[:24]}", "subject_user_id": person["id"], "subject_name": person.get("full_name"),
        "testimonial": _text(body.get("testimonial"), 4000, "testimonial", required=True),
        "media": _choices(body.get("media"), MEDIA, "media"),
        "channels": _choices(body.get("channels"), CHANNELS, "channels"),
        "audience": _text(body.get("audience"), 500, "audience", required=True),
        "ends_on": _end_date(body.get("ends_on")),
        "incentive": _incentive(body.get("incentive")),
    }
    minor = await _minor(db, person)
    row.update({
        "terms_hash": terms_hash(row), "status": REQUESTED,
        "minor": bool(minor), "minor_status": minor.get("minor_status") if minor else "adult",
        # Who may see and act as a guardian; checked again, live, at every guardian step.
        "guardian_user_ids": list(minor.get("guardian_user_ids") or []) if minor else [],
        "subject_signature": None, "guardian_authorization": None, "decision": None, "revocation": None,
        "requested_by": staff.get("id"), "created_at": _now(), "updated_at": _now(), "version": 1,
    })
    await ensure_indexes(db)
    await db[COLLECTION].insert_one(dict(row))
    return _view(row)


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index("id", unique=True, name="testimonial_consents_id")
    await db[COLLECTION].create_index([("subject_user_id", 1), ("created_at", -1)],
                                      name="testimonial_consents_by_subject")
    await db[COLLECTION].create_index("guardian_user_ids", name="testimonial_consents_by_guardian")
    await db[COLLECTION].create_index([("status", 1), ("created_at", -1)], name="testimonial_consents_by_status")


async def _load(db, consent_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": consent_id}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Consent not found")
    return row


async def _write(db, row: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
    """Applied only if nobody changed the record since it was read."""
    result = await db[COLLECTION].update_one(
        {"id": row["id"], "version": row.get("version")},
        {"$set": {**updates, "updated_at": _now(), "version": (row.get("version") or 0) + 1}})
    if result.matched_count != 1:
        raise HTTPException(409, "The consent changed. Reload it and try again.")
    return _view(await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0}))


async def _role(db, user: Dict[str, Any], row: Dict[str, Any]) -> Optional[str]:
    """'subject', 'guardian' (a guardian of a minor subject, current now) or None."""
    uid = user.get("id")
    if uid and uid == row.get("subject_user_id"):
        return "subject"
    if row.get("minor") and uid in (row.get("guardian_user_ids") or []):
        person = await db.users.find_one({"id": row["subject_user_id"]}, {"_id": 0, "id": 1, "barn_id": 1})
        minor = await _minor(db, person) if person else None
        if minor and uid in (minor.get("guardian_user_ids") or []):
            return "guardian"
    return None


async def mine(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    uid = user.get("id")
    rows = await db[COLLECTION].find({"$or": [{"subject_user_id": uid}, {"guardian_user_ids": uid}]},
                                     {"_id": 0}).sort("created_at", -1).to_list(200)
    out = []
    for row in rows:
        role = await _role(db, user, row)
        if role:
            out.append({**_view(row), "your_role": role})
    return out


async def _party_row(db, user: Dict[str, Any], consent_id: str) -> tuple:
    row = await db[COLLECTION].find_one({"id": consent_id}, {"_id": 0})
    role = await _role(db, user, row) if row else None
    if not role:
        raise HTTPException(404, "Consent not found")
    return row, role


async def sign(db, user: Dict[str, Any], consent_id: str, *, terms: Any, typed_name: Any) -> Dict[str, Any]:
    """The person signs (for a minor, their assent) or a current guardian authorizes."""
    row, role = await _party_row(db, user, consent_id)
    name = _text(typed_name, 200, "typed_name", required=True)
    if row.get("status") != REQUESTED:
        raise HTTPException(409, "Only a consent waiting for a signature can be signed.")
    if terms != row.get("terms_hash") or terms_hash(row) != row.get("terms_hash"):
        raise HTTPException(409, "These are not the terms on record. Reload them and sign again.")
    mark = {"by": user["id"], "typed_name": name, "terms_hash": row["terms_hash"], "at": _now()}
    key = "subject_signature" if role == "subject" else "guardian_authorization"
    if row.get(key):
        raise HTTPException(409, "Already signed.")
    after = {**row, key: mark}
    complete = bool(after.get("subject_signature")) and (
        not row.get("minor") or bool(after.get("guardian_authorization")))
    return await _write(db, row, {key: mark, **({"status": ACTIVE, "active_from": _now()} if complete else {})})


async def decline(db, user: Dict[str, Any], consent_id: str, *, reason: Any) -> Dict[str, Any]:
    row, role = await _party_row(db, user, consent_id)
    if row.get("status") != REQUESTED:
        raise HTTPException(409, "Only a consent waiting for a signature can be declined.")
    return await _write(db, row, {"status": DECLINED, "decision": {
        "by": user["id"], "role": role, "reason": _text(reason, 1000, "reason"), "at": _now()}})


def _revocation(user: Dict[str, Any], role: str, reason: Optional[str]) -> Dict[str, Any]:
    return {"by": user["id"], "role": role, "reason": reason, "at": _now()}


async def revoke(db, user: Dict[str, Any], consent_id: str, *, reason: Any) -> Dict[str, Any]:
    """The person or a current guardian revokes, at any time, without a reason."""
    row, role = await _party_row(db, user, consent_id)
    if row.get("status") not in (REQUESTED, ACTIVE):
        raise HTTPException(409, "This consent is not in force or waiting.")
    return await _write(db, row, {"status": REVOKED,
                                  "revocation": _revocation(user, role, _text(reason, 1000, "reason"))})


async def staff_revoke(db, staff: Dict[str, Any], consent_id: str, *, reason: Any) -> Dict[str, Any]:
    """Staff record a revocation the person gave elsewhere (email, phone): a reason is required."""
    row = await _load(db, consent_id)
    text = _text(reason, 1000, "reason", required=True)
    if row.get("status") not in (REQUESTED, ACTIVE):
        raise HTTPException(409, "This consent is not in force or waiting.")
    return await _write(db, row, {"status": REVOKED, "revocation": _revocation(staff, "staff", text)})


async def withdraw(db, staff: Dict[str, Any], consent_id: str) -> Dict[str, Any]:
    """Staff withdraw a request nobody has signed yet."""
    row = await _load(db, consent_id)
    if row.get("status") != REQUESTED or row.get("subject_signature") or row.get("guardian_authorization"):
        raise HTTPException(409, "Only an unsigned request can be withdrawn; revoke a signed one.")
    return await _write(db, row, {"status": WITHDRAWN})


async def get(db, consent_id: str) -> Dict[str, Any]:
    return _view(await _load(db, consent_id))


async def listing(db, *, status: Optional[str] = None) -> List[Dict[str, Any]]:
    query = {"status": status} if status else {}
    return [_view(r) for r in await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(500)]


def usable(row: Dict[str, Any], *, medium: Any, channel: Any, on: Any = None) -> Dict[str, Any]:
    """Whether this medium may be used on this channel on a date (default today), and why not."""
    try:
        day = date.fromisoformat(on) if isinstance(on, str) and on else datetime.now(timezone.utc).date()
    except ValueError:
        raise HTTPException(422, "on is a date (YYYY-MM-DD).") from None
    reasons = []
    if row.get("status") != ACTIVE:
        reasons.append(f"the consent is {row.get('status')}")
    if terms_hash(row) != row.get("terms_hash"):
        reasons.append("the stored terms do not match what was signed")
    if row.get("ends_on") and day.isoformat() > row["ends_on"]:
        reasons.append("the consent ended on " + row["ends_on"])
    if medium not in (row.get("media") or []):
        reasons.append(f"the consent does not cover {medium}")
    if channel not in (row.get("channels") or []):
        reasons.append(f"the consent does not cover the {channel} channel")
    return {"usable": not reasons, "reasons": reasons, "audience": row.get("audience"),
            "incentive": row.get("incentive"), "ends_on": row.get("ends_on")}
