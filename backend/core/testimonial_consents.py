"""Testimonial consent records (FF-45-R005), behind PROVIDER_FEATURES=testimonial_consents.

Founder decisions 27 Oct 2026 (FOUNDER_ROW_DECISIONS A11 + B10, "Build consent
in-app"): each testimonial needs the person's written consent naming the
testimonial itself, the media (quote, photo, video), the channels (site,
social, ads), the audience and an end date. It is revocable at any time. A
minor's testimonial needs a guardian's authorization and the minor's own
assent ("affirmative parent or guardian permission for any marketing use",
FD-2026-09-20-22). No payment or credit is given in exchange for a
testimonial; any other incentive is disclosed.

Flow:
* platform staff record a request for one person (an EquineSync account);
* the person signs it by typing their name against the exact terms shown
  (``terms_hash``), or declines;
* for a minor the signature is the minor's assent and an eligible guardian
  must also authorize; it is in force only with both. One guardian's
  authorization is enough (founder, 27 Oct 2026, P2a); every other current
  guardian is told when it is given and can revoke it at any time, which takes
  the testimonial down;
* any typed name is accepted (P2b); each mark stores the signed-in account,
  that account's own name and the date and time beside the typed name;
* the person, an eligible guardian, or staff recording a revocation received
  elsewhere can revoke it at any time, and that is final;
* ``usable`` answers whether a given medium and channel may be used on a date.

Minor status and guardian eligibility are decided live at every step
(``_live``), never from what was true when the request was recorded: the
person is classified from their own records (core.minor_communication), and a
guardian is eligible only through a link that passes the media-release check
(core.minor_safety: active, not expired, suspended, disputed or restricted
from media release, holding the MEDIA_RELEASE scope), whose own account is
current and who is not named in an open protected report about the minor. So
a guardian who loses that standing stops counting, even for an authorization
they gave, and a person reclassified as a minor needs a guardian's
authorization before the consent is in force or usable.

The terms of a request are fixed once recorded; a change is a new request.
EquineSync does not publish anything: this is the record marketing checks.
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import provider_features
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from core.minor_communication import resolve_minor_recipients
from core.minor_safety import (AUTHORITY_SCOPE_MEDIA_RELEASE, WORKFLOW_MEDIA_RELEASE, _link_failure_reason,
                               load_guardian_minor_authority_rows)

logger = logging.getLogger(__name__)

FEATURE = "testimonial_consents"
COLLECTION = "testimonial_consents"
MEDIA = ("quote", "photo", "video")
CHANNELS = ("site", "social", "ads")
STAFF_ROLES = ("super_admin", "platform_admin")
INCENTIVES = ("none", "non_monetary")
REFUSED_INCENTIVES = ("payment", "credit")   # founder: never in exchange for a testimonial
MAX_TERM_DAYS = 5 * 366   # a sanity bound on the end date, not a policy
REQUESTED, ACTIVE, DECLINED, REVOKED, WITHDRAWN = "requested", "active", "declined", "revoked", "withdrawn"
STATUSES = (REQUESTED, ACTIVE, DECLINED, REVOKED, WITHDRAWN)
_STUDENT_USER_FIELDS = ("user_id", "rider_user_id", "minor_user_id", "student_user_id")


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today() -> date:
    return datetime.now(timezone.utc).date()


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
    today = _today()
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


TERM_KEYS = ("subject_user_id", "subject_name", "testimonial", "media", "channels", "audience", "ends_on",
             "incentive")


def terms_hash(row: Dict[str, Any]) -> str:
    """The exact terms the person agrees to; signing names this hash."""
    terms = {k: row.get(k) for k in TERM_KEYS}
    return hashlib.sha256(json.dumps(terms, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def _person(db, user_id: Any) -> Dict[str, Any]:
    if not isinstance(user_id, str) or not user_id:
        raise HTTPException(422, "subject_user_id is required.")
    person = await db.users.find_one({"id": user_id}, {**PRINCIPAL_STATUS_PROJECTION, "full_name": 1, "barn_id": 1})
    if not person or not principal_is_current(person):
        raise HTTPException(404, "Person not found")
    return person


async def _live(db, subject_user_id: Any) -> Dict[str, Any]:
    """Is the person a minor now, and which guardians may give media-release permission now."""
    person = await db.users.find_one({"id": subject_user_id}, {**PRINCIPAL_STATUS_PROJECTION, "barn_id": 1})
    if not person:   # fail closed: no one can stand in for, or be, a person who is gone
        return {"minor": True, "minor_status": "unknown", "guardians": [], "any_guardians": [], "current": False}
    current = principal_is_current(person)
    found = await resolve_minor_recipients(db, barn_id=person.get("barn_id") or "", user_ids=[person["id"]])
    if not found:
        return {"minor": False, "minor_status": "adult", "guardians": [], "any_guardians": [], "current": current}
    item = found[0]
    # Current accounts, minus anyone named in an open protected report about the minor.
    candidates = list(item.get("guardian_user_ids") or [])
    spid = item.get("student_profile_id") or ""
    student = (await db.student_profiles.find_one({"id": spid}, {"_id": 0}) if spid else None) \
        or {"id": spid, "barn_id": person.get("barn_id")}
    barn_id = student.get("barn_id") or person.get("barn_id") or ""
    links, _ = await load_guardian_minor_authority_rows(db, barn_id=barn_id, student_profile_ids=[spid],
                                                        workflow=WORKFLOW_MEDIA_RELEASE) if spid else ([], [])
    now = datetime.now(timezone.utc)
    eligible = {link.get("guardian_user_id") for link in links
                if not _link_failure_reason(link, student=student, barn_id=barn_id, workflow=WORKFLOW_MEDIA_RELEASE,
                                            required_scope=AUTHORITY_SCOPE_MEDIA_RELEASE, as_of=now)}
    return {"minor": True, "minor_status": item.get("minor_status"), "current": current,
            # who may authorize marketing use: media-release standing
            "guardians": [g for g in candidates if g in eligible and g != subject_user_id],
            # who may see, decline or revoke it (the safe direction): any current guardian
            "any_guardians": [g for g in candidates if g != subject_user_id]}


def _missing(row: Dict[str, Any], live: Dict[str, Any]) -> List[str]:
    """What the consent still lacks to be in force, judged against the live classification."""
    out = []
    if not live.get("current", True):
        out.append("a current account for the person")
    if terms_hash(row) != row.get("terms_hash"):
        out.append("the stored terms do not match what was signed")
    mark = row.get("subject_signature") or {}
    if mark.get("terms_hash") != row.get("terms_hash") or mark.get("by") != row.get("subject_user_id"):
        out.append("the person's signature on these terms")
    if live["minor"]:
        auth = row.get("guardian_authorization") or {}
        if auth.get("terms_hash") != row.get("terms_hash") or auth.get("by") not in live["guardians"]:
            out.append("an eligible guardian's authorization on these terms")
    return out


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
    live = await _live(db, person["id"])
    row.update({
        "terms_hash": terms_hash(row), "status": REQUESTED, "minor_at_request": live["minor"],
        "subject_signature": None, "guardian_authorization": None, "decision": None, "revocation": None,
        "requested_by": staff.get("id"), "created_at": _now(), "updated_at": _now(), "version": 1,
    })
    await ensure_indexes(db)
    await db[COLLECTION].insert_one(dict(row))
    warnings = (["The person is a minor and has no guardian who can give media-release permission now; "
                 "this consent cannot come into force until one can."]
                if live["minor"] and not live["guardians"] else [])
    return {**_staff_view(row), "warnings": warnings}


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index("id", unique=True, name="testimonial_consents_id")
    await db[COLLECTION].create_index([("subject_user_id", 1), ("created_at", -1)],
                                      name="testimonial_consents_by_subject")
    await db[COLLECTION].create_index([("status", 1), ("created_at", -1)], name="testimonial_consents_by_status")


def _staff_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in row.items() if k != "_id"}


def _party_view(row: Dict[str, Any], role: str, uid: str) -> Dict[str, Any]:
    """What the person or a guardian sees: the terms, the state and their own mark, no one else's ids."""
    keys = ("id", "subject_name", "testimonial", "media", "channels", "audience", "ends_on", "incentive",
            "terms_hash", "status", "created_at")
    mine = row.get("subject_signature") if role == "subject" else row.get("guardian_authorization")
    other = row.get("guardian_authorization") if role == "subject" else row.get("subject_signature")
    return {**{k: row.get(k) for k in keys}, "your_role": role,
            "your_mark": mine if (mine or {}).get("by") == uid else None, "other_party_signed": bool(other)}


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
    return await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0})


def _role(user: Dict[str, Any], row: Dict[str, Any], live: Dict[str, Any]) -> Optional[str]:
    """'subject', 'guardian' (a current guardian of a minor subject, now) or None. Any current
    guardian may see, decline or revoke; only one with media-release standing may authorize."""
    uid = user.get("id")
    if uid and uid == row.get("subject_user_id"):
        return "subject"
    if uid and live["minor"] and uid in (live.get("any_guardians") or []):
        return "guardian"
    return None


async def _wards(db, uid: str) -> List[str]:
    """User ids of the minors this user has any guardian link to (eligibility is checked per consent)."""
    spids = [link.get("student_profile_id") for link in
             await db.guardian_links.find({"guardian_user_id": uid}, {"_id": 0, "student_profile_id": 1}).to_list(200)
             if link.get("student_profile_id")]
    if not spids:
        return []
    ids = {u["id"] for u in await db.users.find({"student_profile_id": {"$in": spids}}, {"_id": 0, "id": 1})
           .to_list(200)}
    for profile in await db.student_profiles.find({"id": {"$in": spids}}, {"_id": 0}).to_list(200):
        ids.update(profile.get(f) for f in _STUDENT_USER_FIELDS if profile.get(f))
    ids.discard(uid)
    return sorted(ids)


async def mine(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    uid = user.get("id")
    subjects = [uid] + await _wards(db, uid)
    rows = await db[COLLECTION].find({"subject_user_id": {"$in": subjects}}, {"_id": 0}) \
        .sort("created_at", -1).to_list(200)
    out, lives = [], {}
    for row in rows:
        sid = row["subject_user_id"]
        if sid not in lives:
            lives[sid] = await _live(db, sid)
        role = _role(user, row, lives[sid])
        if role:
            out.append(_party_view(row, role, uid))
    return out


async def _party_row(db, user: Dict[str, Any], consent_id: str) -> tuple:
    row = await db[COLLECTION].find_one({"id": consent_id}, {"_id": 0})
    live = await _live(db, row["subject_user_id"]) if row else None
    role = _role(user, row, live) if row else None
    if not role:
        raise HTTPException(404, "Consent not found")
    return row, role, live


async def sign(db, user: Dict[str, Any], consent_id: str, *, terms: Any, typed_name: Any) -> Dict[str, Any]:
    """The person signs (for a minor, their assent) or an eligible guardian authorizes."""
    row, role, live = await _party_row(db, user, consent_id)
    name = _text(typed_name, 200, "typed_name", required=True)
    if row.get("status") != REQUESTED:
        raise HTTPException(409, "Only a consent waiting for a signature can be signed.")
    if row.get("ends_on") and _today().isoformat() > row["ends_on"]:
        raise HTTPException(409, "This request's end date has passed; ask for a new one.")
    if terms != row.get("terms_hash") or terms_hash(row) != row.get("terms_hash"):
        raise HTTPException(409, "These are not the terms on record. Reload them and sign again.")
    key = "subject_signature" if role == "subject" else "guardian_authorization"
    if role == "guardian" and user["id"] not in live["guardians"]:
        raise HTTPException(403, "You can decline or revoke this; authorizing marketing use needs media-release "
                                 "authority for this child.")
    existing = row.get(key) or {}
    if existing.get("by") == user["id"]:
        raise HTTPException(409, "Already signed.")
    if role == "guardian" and existing.get("by") in live["guardians"]:
        raise HTTPException(409, "Another guardian has already authorized this.")
    account = await db.users.find_one({"id": user["id"]}, {"_id": 0, "full_name": 1}) or {}
    mark = {"by": user["id"], "account_name": account.get("full_name"), "typed_name": name,
            "terms_hash": row["terms_hash"], "at": _now()}
    after = {**row, key: mark}
    updates: Dict[str, Any] = {key: mark}
    if not _missing(after, live):
        updates.update({"status": ACTIVE, "active_from": _now()})
    saved = await _write(db, row, updates)
    if role == "guardian":   # every other current guardian is told, and may revoke it
        for other in sorted(set(live.get("any_guardians") or []) - {user["id"]}):
            # No guardian is named (each party's mark stays their own, as in _party_view).
            child = saved.get("subject_name") or "your child"
            state = ("It is now in force." if saved.get("status") == ACTIVE else
                     f"It comes into force only once {child} has also agreed.")
            await _tell(db, other, saved, f"A guardian authorized marketing use of {child}'s testimonial. {state} "
                                          "You can revoke it at any time, which takes it down.")
    return _party_view(saved, role, user["id"])


async def _tell(db, user_id: str, row: Dict[str, Any], summary: str, *,
                event_type: str = "testimonial_consent.guardian_authorized",
                title: str = "A testimonial was authorized", link: Optional[str] = "/me/testimonial-consents",
                link_label: Optional[str] = "Review") -> None:
    now = _now()
    from core import in_app_notices  # C47: the one in-app notice writer (call time)
    await in_app_notices.insert_one(db, {
        "id": str(uuid.uuid4()), "user_id": user_id, "event_id": row["id"],
        "event_type": event_type, "category": "account",
        "title": title, "summary": summary, "link": link,
        "link_label": link_label, "task_id": None, "subject_horse_ids": [], "occurred_at": now, "read_at": None,
        "created_at": now})


# FF-43-R005 (b), the lead on #1672 (8131759562): the person who asked is told when the subject or a guardian revokes
# or declines. A guardian is never named (each party's mark stays their own, as in _party_view): the words name the
# child. No link yet: the staff screen for these records is the row's own later PR.
SYSTEM_ROLE = "system"   # who ended a consent at the subject's account deletion (end_for_deleted_account)
REQUESTER_NOTICES = {
    "revoked": ("testimonial_consent.revoked", "A testimonial consent was revoked", {
        "subject": "{name} revoked their permission to use their testimonial. Take it down wherever it appears.",
        "guardian": "A guardian revoked the permission to use {name}'s testimonial. Take it down wherever it appears.",
    }),
    "declined": ("testimonial_consent.declined", "A testimonial request was declined", {
        "subject": "{name} declined the request to use their testimonial.",
        "guardian": "A guardian declined the request to use {name}'s testimonial.",
    }),
    # B5 (the lead, 8135494029; its title as approved in the product answer of 29 Dec 2026, 8175279150): a consent
    # in force that the subject's account deletion revoked (end_for_deleted_account).
    "ended": ("testimonial_consent.ended", "A testimonial consent ended", {
        SYSTEM_ROLE: "A testimonial consent ended because the account was closed. Take it down wherever it appears.",
    }),
}
NAME_UNKNOWN = {"subject": "The person", "guardian": "the person"}   # a request whose subject had no name on file


async def _tell_requester(db, row: Dict[str, Any], action: str, role: str, actor_id: Any) -> None:
    """The requester's notice; best effort: the revoke or decline has already been saved and stands."""
    requester = row.get("requested_by")
    event_type, title, summaries = REQUESTER_NOTICES[action]
    if not isinstance(requester, str) or not requester or requester == actor_id or role not in summaries:
        return
    name = row.get("subject_name") or NAME_UNKNOWN.get(role, "")
    try:
        await _tell(db, requester, row, summaries[role].format(name=name), event_type=event_type, title=title,
                    link=None, link_label=None)
    except Exception:   # noqa: BLE001 - the notice never undoes the saved decision
        logger.exception("testimonial consent %s: the requester's %s notice was not written", row.get("id"), action)


async def decline(db, user: Dict[str, Any], consent_id: str, *, reason: Any) -> Dict[str, Any]:
    row, role, _ = await _party_row(db, user, consent_id)
    if row.get("status") != REQUESTED:
        raise HTTPException(409, "Only a consent waiting for a signature can be declined.")
    out = await _write(db, row, {"status": DECLINED, "decision": {
        "by": user["id"], "role": role, "reason": _text(reason, 1000, "reason"), "at": _now()}})
    await _tell_requester(db, out, "declined", role, user["id"])
    return _party_view(out, role, user["id"])


def _revocation(user: Dict[str, Any], role: str, reason: Optional[str]) -> Dict[str, Any]:
    return {"by": user["id"], "role": role, "reason": reason, "at": _now()}


async def revoke(db, user: Dict[str, Any], consent_id: str, *, reason: Any) -> Dict[str, Any]:
    """The person or an eligible guardian revokes, at any time, without a reason."""
    row, role, _ = await _party_row(db, user, consent_id)
    if row.get("status") not in (REQUESTED, ACTIVE):
        raise HTTPException(409, "This consent is not in force or waiting.")
    out = await _write(db, row, {"status": REVOKED,
                                 "revocation": _revocation(user, role, _text(reason, 1000, "reason"))})
    await _tell_requester(db, out, "revoked", role, user["id"])
    return _party_view(out, role, user["id"])


async def staff_revoke(db, staff: Dict[str, Any], consent_id: str, *, reason: Any) -> Dict[str, Any]:
    """Staff record a revocation the person gave elsewhere (email, phone): a reason is required."""
    row = await _load(db, consent_id)
    text = _text(reason, 1000, "reason", required=True)
    if row.get("status") not in (REQUESTED, ACTIVE):
        raise HTTPException(409, "This consent is not in force or waiting.")
    return _staff_view(await _write(db, row, {"status": REVOKED, "revocation": _revocation(staff, "staff", text)}))


async def withdraw(db, staff: Dict[str, Any], consent_id: str) -> Dict[str, Any]:
    """Staff withdraw a request nobody has signed yet."""
    row = await _load(db, consent_id)
    if row.get("status") != REQUESTED or row.get("subject_signature") or row.get("guardian_authorization"):
        raise HTTPException(409, "Only an unsigned request can be withdrawn; revoke a signed one.")
    return _staff_view(await _write(db, row, {"status": WITHDRAWN}))


# FF-43-R005 (e): what an account's deletion does to the consents its person is the subject of
# (core/account_lifecycle.anonymize_and_deactivate_user, finished by end_consents_of_deleted_accounts there).
ACCOUNT_ENDED = "Account ended"   # core.account_lifecycle.ACCOUNT_ENDED_REASON's words (that module imports this one)
RETENTION_FROM = "retention_from"


async def end_for_deleted_account(db, subject_user_id: str, *, at: str) -> int:
    """At the subject's account deletion: one still requested or in force is revoked, with the reason "Account ended"
    and no one named as revoking it, and every one of theirs is stamped ``retention_from`` with the deletion time, so
    the record of what was permitted is kept from then on as the register's legal class is. A guardian's own deletion
    changes nothing here: the consent already fails closed without them (_missing).

    Each write is fenced on the version it read; a row that changed in between is read again and ended as it then
    stands. Safe to run again: a stamped row is not touched twice. Returns how many rows it changed."""
    changed = 0
    open_rows = {"subject_user_id": subject_user_id, RETENTION_FROM: None}
    for _ in range(5):
        rows = await db[COLLECTION].find(open_rows, {"_id": 0}).to_list(None)
        if not rows:
            return changed
        for row in rows:
            updates: Dict[str, Any] = {RETENTION_FROM: at, "updated_at": at, "version": (row.get("version") or 0) + 1}
            if row.get("status") in (REQUESTED, ACTIVE):
                updates["status"] = REVOKED
                updates["revocation"] = {"by": None, "role": SYSTEM_ROLE, "reason": ACCOUNT_ENDED, "at": at}
            result = await db[COLLECTION].update_one(
                {"id": row["id"], "version": row.get("version"), RETENTION_FROM: None}, {"$set": updates})
            ended = int(getattr(result, "modified_count", 0) or 0)
            changed += ended
            if ended and row.get("status") == ACTIVE:
                # B5: a consent in force may be in use, so whoever asked for it is told to take it down. One still
                # waiting for a signature was never usable, so nothing is sent for it.
                await _tell_requester(db, {**row, **updates}, "ended", SYSTEM_ROLE, None)
    if await db[COLLECTION].count_documents(open_rows):
        # Rows kept changing under it: the caller records the step as unfinished and the hourly pass tries again.
        raise RuntimeError("testimonial consents kept changing while the account was being deleted")
    return changed


async def get(db, consent_id: str) -> Dict[str, Any]:
    """The stored record plus whether it is in force now (the stored status says what was signed;
    ``in_force`` and ``missing`` say what holds today)."""
    row = await _load(db, consent_id)
    missing = _missing(row, await _live(db, row.get("subject_user_id")))
    return {**_staff_view(row), "in_force": row.get("status") == ACTIVE and not missing, "missing": missing}


async def listing(db, *, status: Optional[str] = None) -> List[Dict[str, Any]]:
    if status is not None and status not in STATUSES:
        raise HTTPException(422, f"status is one of: {', '.join(STATUSES)}.")
    query = {"status": status} if status else {}
    return [_staff_view(r) for r in await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(500)]


async def usable(db, row: Dict[str, Any], *, medium: Any, channel: Any, on: Any = None) -> Dict[str, Any]:
    """Whether this medium may be used on this channel on a date (default today), and why not.
    Signatures and the person's minor status are checked again now, not trusted from the status."""
    try:
        day = date.fromisoformat(on) if isinstance(on, str) and on else _today()
    except ValueError:
        raise HTTPException(422, "on is a date (YYYY-MM-DD).") from None
    reasons = []
    if row.get("status") != ACTIVE:
        reasons.append(f"the consent is {row.get('status')}")
    reasons += ["missing " + m if not m.startswith("the stored") else m
                for m in _missing(row, await _live(db, row.get("subject_user_id")))]
    if row.get("active_from") and day.isoformat() < row["active_from"][:10]:
        reasons.append("the consent was not yet in force on " + day.isoformat())
    if row.get("ends_on") and day.isoformat() > row["ends_on"]:
        reasons.append("the consent ended on " + row["ends_on"])
    if medium not in (row.get("media") or []):
        reasons.append(f"the consent does not cover {medium}")
    if channel not in (row.get("channels") or []):
        reasons.append(f"the consent does not cover the {channel} channel")
    return {"usable": not reasons, "reasons": reasons, "audience": row.get("audience"),
            "incentive": row.get("incentive"), "ends_on": row.get("ends_on")}
