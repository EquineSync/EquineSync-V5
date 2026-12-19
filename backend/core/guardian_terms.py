"""#1587 PR 4: a verified guardian agrees to the Terms of Service and the Privacy Policy for a child's login.

Behind IDENTITY_FEATURES=guardian_terms, with terms_prompt (which asks the guardian for themselves first). The lead's
answers (#1587, comment 7797977793):
- The guardian agrees, signed in to their own account. Staff can't agree for them.
- A guardian counts by the rule that lets staff issue the login (minor_safety.guardian_counts_for_login), unless they
  are a known minor (core.leasee_grants._known_minor; the lead, #1587 comment 7866281758).
- One row per guardian, child and pair of versions, in its own collection, held by a unique index made at startup, so a
  double press writes one. Never on the child's row: the child's own status stays "not asked" (core.terms_prompt).
- An agreement covers the child while the guardian who gave it still counts. If they stop counting, the record stays as
  history and the child's other guardians who count are asked again.
- A guardian is reminded, never held, for each child with a login and no agreement to the current versions, in every
  barn. A child is a login whose age (core.terms_prompt.recorded_age: its own row, else its linked profile) is one the
  prompt doesn't ask: 13 to 17 or under 13.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from core import signup_requirements as rules
from core import terms_prompt
from core.minor_safety import GUARDIAN_LINK_COLLECTION, STUDENT_PROFILE_COLLECTION, guardian_counts_for_login

logger = logging.getLogger(__name__)

SWITCH = "guardian_terms"
COLLECTION = "guardian_terms_agreements"
SOURCE = "guardian_prompt"
UNIQUE_KEY = ("guardian_user_id", "student_profile_id", "terms_version", "privacy_version")
LINK_LIMIT = 100          # a guardian's links read per request, and a child's links per check
AGREEMENT_LIMIT = 200     # a child's agreements read per check


class NotListed(Exception):
    """The child isn't one this guardian is asked about now."""


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Its own name, and the prompt's, which asks the guardian for themselves."""
    return {terms_prompt.SWITCH, SWITCH} <= terms_prompt._switches(env)


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index([(field, 1) for field in UNIQUE_KEY], unique=True,
                                      name="gta_guardian_child_versions_unique")
    await db[COLLECTION].create_index("student_profile_id", name="gta_student_profile")
    await db[COLLECTION].create_index("child_user_id", name="gta_child_user")


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _child_login(db, profile: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The login behind a profile, as issue-login links them (the profile's linked_user_id, the login's
    student_profile_id), unless it has been deleted."""
    clauses = [{"student_profile_id": profile["id"]}]
    if str(profile.get("linked_user_id") or "").strip():
        clauses.append({"id": profile["linked_user_id"]})
    login = await db.users.find_one({"$or": clauses, "account_status": {"$ne": "deleted"}}, {"_id": 0})
    return login


async def _is_child(db, login: Dict[str, Any]) -> bool:
    """A login the prompt doesn't ask for itself. Its age, when only its profile records it, is read as the prompt
    reads it; a read that fails leaves it off every list, logged once per account in this process."""
    await terms_prompt.load_linked_age(db, login, always=True)
    try:
        return not terms_prompt.asked(login)
    except terms_prompt.LinkedAgeUnreadable:
        if terms_prompt._first_time("guardian-child", login):
            logger.warning("guardian terms: the age of account %s can't be read; left off its guardians' lists",
                           login.get("id"))
        return False


async def _counting_guardians(db, profile: Dict[str, Any], now: datetime,
                              known_minors: Optional[Dict[tuple, bool]] = None) -> Dict[str, str]:
    """Each guardian who counts for this profile now, with the link that makes them count. A guardian who is a known
    minor doesn't: a known minor acts for nobody, a guardian link included (founder #1191 option C; the lead, #1587
    comment 7866281758). That is the app's own reading, core.leasee_grants._known_minor, with the child's profile's
    barn: any live age record of theirs says under 18. Someone whose age isn't recorded counts, as there: treating them
    as a minor would drop adults whose age simply isn't on file. ``known_minors`` keeps each answer for one request,
    so a guardian of several children is read once."""
    from core.leasee_grants import _known_minor
    known_minors = {} if known_minors is None else known_minors
    # Every status is read, as issue-login reads them: the rule decides, not the query.
    links = await db[GUARDIAN_LINK_COLLECTION].find(
        {"student_profile_id": profile["id"]}, {"_id": 0}).to_list(LINK_LIMIT)
    barn_id = str(profile.get("barn_id") or "")
    out: Dict[str, str] = {}
    minors: set = set()
    for link in links:
        guardian = str(link.get("guardian_user_id") or "").strip()
        if not guardian or guardian in out or guardian in minors:
            continue
        if not guardian_counts_for_login(link, student=profile, as_of=now):
            continue
        if (guardian, barn_id) not in known_minors:
            known_minors[(guardian, barn_id)] = await _known_minor(db, guardian, barn_id)
        if known_minors[(guardian, barn_id)]:
            minors.add(guardian)
            continue
        out[guardian] = link.get("id")
    return out


async def _standing(db, profile: Dict[str, Any], counting: Dict[str, str]) -> Dict[str, Any]:
    """Where the child stands: "current" when a guardian who still counts agreed to the current pair, "older" when
    the newest such agreement is to an earlier pair, else "none". Agreements by guardians who no longer count are
    history only."""
    rows = await db[COLLECTION].find(
        {"student_profile_id": profile["id"], "guardian_user_id": {"$in": sorted(counting)}},
        {"_id": 0}).to_list(AGREEMENT_LIMIT) if counting else []
    current = (rules.TERMS_VERSION, rules.PRIVACY_VERSION)
    if any((row.get("terms_version"), row.get("privacy_version")) == current for row in rows):
        return {"state": "current"}
    if not rows:
        return {"state": "none"}
    newest = max(rows, key=lambda row: str(row.get("terms_accepted_at")))
    return {"state": "older", "agreed_terms_version": newest.get("terms_version"),
            "agreed_privacy_version": newest.get("privacy_version")}


async def _asked_about(db, guardian_id: str, profile: Dict[str, Any], now: datetime,
                       known_minors: Optional[Dict[tuple, bool]] = None):
    """(login, link id, standing) when this guardian counts for this profile and its login is a child's, else None."""
    counting = await _counting_guardians(db, profile, now, known_minors)
    if guardian_id not in counting:
        return None
    login = await _child_login(db, profile)
    if not login or not await _is_child(db, login):
        return None
    return login, counting[guardian_id], await _standing(db, profile, counting)


async def children_to_agree_for(db, guardian: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The guardian's children, in every barn, with a login and no agreement to the current versions from a guardian
    who still counts. Sorted by name."""
    guardian_id = str(guardian.get("id") or "").strip()
    if not guardian_id:
        return []
    now = _now()
    links = await db[GUARDIAN_LINK_COLLECTION].find(
        {"guardian_user_id": guardian_id}, {"_id": 0, "student_profile_id": 1}).to_list(LINK_LIMIT)
    profile_ids = sorted({str(link.get("student_profile_id") or "").strip() for link in links} - {""})
    items, known_minors = [], {}
    for profile in await db[STUDENT_PROFILE_COLLECTION].find({"id": {"$in": profile_ids}}, {"_id": 0}).to_list(
            LINK_LIMIT) if profile_ids else []:
        asked = await _asked_about(db, guardian_id, profile, now, known_minors)
        if asked and asked[2]["state"] != "current":
            items.append({"student_profile_id": profile["id"], "name": profile.get("display_name"), **asked[2]})
    return sorted(items, key=lambda item: (str(item["name"] or "").casefold(), item["student_profile_id"]))


async def agree(db, guardian: Dict[str, Any], profile_id: str, *, ip: Optional[str]) -> Optional[Dict[str, Any]]:
    """Record this guardian's agreement for this child to the current pair: the route has checked the versions shown
    and both yeses. Raises NotListed unless the guardian counts for the child now and the child's login is a child's.
    Returns the row written, or None when this guardian's agreement to this pair is already on record."""
    from pymongo.errors import DuplicateKeyError
    guardian_id = str(guardian.get("id") or "").strip()
    profile = await db[STUDENT_PROFILE_COLLECTION].find_one({"id": profile_id}, {"_id": 0}) if guardian_id else None
    asked = await _asked_about(db, guardian_id, profile, _now()) if profile else None
    if not asked:
        raise NotListed(profile_id)
    login, link_id, standing = asked
    at = _now().isoformat()
    row = {
        "id": f"gta_{uuid.uuid4().hex}",
        "guardian_user_id": guardian_id,
        "student_profile_id": profile["id"],
        "child_user_id": login["id"],
        "barn_id": profile.get("barn_id"),
        "guardian_link_id": link_id,
        "terms_version": rules.TERMS_VERSION,
        "privacy_version": rules.PRIVACY_VERSION,
        "versions_presented": True,
        "terms_accepted_at": at,
        "privacy_accepted_at": at,
        "source": SOURCE,
        "prior_state": standing["state"],
        "ip": ip,
    }
    try:
        await db[COLLECTION].insert_one(dict(row))
    except DuplicateKeyError:
        return None
    return row


# What a child's own export says of an agreement a guardian gave for them: that one did, when, and to which versions.
# Never the guardian's account id, email or the address they agreed from (the lead, #1587, 17 Dec, point 3).
ABOUT_ME = "a parent or guardian"


def about_me(row: Dict[str, Any]) -> Dict[str, Any]:
    return {"terms_version": row.get("terms_version"), "privacy_version": row.get("privacy_version"),
            "agreed_at": row.get("terms_accepted_at"), "agreed_by": ABOUT_ME}
