"""Where a barn's or a trainer's emergency veterinary care clause is kept, and its clients' approvals (#1597).

Behind CARE_EMERGENCY_CLAUSE_ENABLED (off unless set): with it off the routes answer 404 and nothing is shown.

Who fills it in:
- A barn: its owner or manager (core/permissions SETUP_ROLES: admin, barn_owner, barn_manager), for the barn they are
  working in. A barn that is someone's own workspace (account_type "individual_owner") has no clause of its own.
- A trainer: the trainer, for themselves, whichever barn they work in.

Each save that changes a blank is a new version: rows are inserted, never changed, numbered 1, 2, 3 per party. The
current version is the highest. A save with the same blanks as the current version adds nothing.

Who is asked to approve: a horse's owner (named on the horse, or on an owner record the horse names that is linked to
their account), or the verified guardian of a minor who owns it (core/care_item_instructions.owner_side_basis), for
- the barn the horse is at (horses.barn_id), and
- the trainer the horse names (horses.trainer_id / trainer_user_id), or a trainer they are an active client of
  (trainer_client_links).
A child's own login is not asked (core/terms_prompt.asked): a contract term is agreed by the child's guardian.

An approval names the exact version and the hash of its words. It counts only while that version is current: a new
version asks everyone again. Approvals are inserted, never changed, one per person and version, with the time and the
IP; they are the person's own data (their account export lists them) and the audit log records each one.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import emergency_care_clause as clause

logger = logging.getLogger(__name__)
SWITCH_ENV = "CARE_EMERGENCY_CLAUSE_ENABLED"
VERSIONS = "emergency_care_clause_versions"
APPROVALS = "emergency_care_clause_approvals"
BARN_ROLES = ("admin", "barn_owner", "barn_manager")
TRAINER_ROLE = "trainer"
CAP = 500


def enabled() -> bool:
    return str(os.environ.get(SWITCH_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


def require_enabled() -> None:
    if not enabled():
        raise HTTPException(404, "Not Found")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return str(user.get("role") or "").strip().lower()


async def provider_party(db, user: Dict[str, Any]) -> Tuple[str, str]:
    """The clause this person fills in: their barn's (as its owner or manager) or their own (as a trainer)."""
    role = _role(user)
    if role in BARN_ROLES:
        barn_id = user.get("barn_id")
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "id": 1, "account_type": 1}) if barn_id else None
        if not barn or barn.get("account_type") == "individual_owner":
            raise HTTPException(403, "Only a barn's owner or manager fills in the barn's emergency care clause")
        return clause.BARN, barn_id
    if role == TRAINER_ROLE and user.get("id"):
        return clause.TRAINER, user["id"]
    raise HTTPException(403, "A barn's owner or manager, or a trainer, fills in an emergency care clause")


async def current_version(db, party: str, party_id: str) -> Optional[Dict[str, Any]]:
    rows = await db[VERSIONS].find({"party": party, "party_id": party_id}, {"_id": 0}) \
        .sort("version", -1).limit(1).to_list(1)
    return rows[0] if rows else None


def _version_view(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    return {k: row.get(k) for k in ("id", "party", "party_id", "party_name", "version", "template_version", "blanks",
                                    "title", "paragraphs", "sha256", "created_at", "created_by_name")}


async def approvals_of(db, version_id: str) -> List[Dict[str, Any]]:
    """Who has approved this version, for the barn or trainer: names and times, never the IP."""
    rows = await db[APPROVALS].find({"clause_id": version_id}, {"_id": 0, "user_id": 1, "user_name": 1,
                                                                 "approved_at": 1}).sort("approved_at", 1).to_list(CAP)
    return [{k: r.get(k) for k in ("user_id", "user_name", "approved_at")} for r in rows]


async def provider_view(db, user: Dict[str, Any]) -> Dict[str, Any]:
    party, party_id = await provider_party(db, user)
    current = await current_version(db, party, party_id)
    return {"party": party, "party_id": party_id, "template_version": clause.TEMPLATE_VERSION,
            "current": _version_view(current), "approvals": await approvals_of(db, current["id"]) if current else []}


async def _party_name(db, party: str, party_id: str) -> str:
    if party == clause.BARN:
        barn = await db.barns.find_one({"id": party_id}, {"_id": 0, "name": 1})
        return (barn or {}).get("name") or "Your barn"
    person = await db.users.find_one({"id": party_id}, {"_id": 0, "full_name": 1})
    return (person or {}).get("full_name") or "Your trainer"


async def save_version(db, user: Dict[str, Any], blanks: Dict[str, Any], *, audit_record) -> Dict[str, Any]:
    """A new version with these blanks, unless they are the current version's. `audit_record` is
    core.audit.record_required with the request bound: it runs before the insert, so a refusal records nothing."""
    party, party_id = await provider_party(db, user)
    clean = clause.validate(party, blanks)
    current = await current_version(db, party, party_id)
    if current and current.get("blanks") == clean and current.get("template_version") == clause.TEMPLATE_VERSION:
        return await provider_view(db, user)
    title, paragraphs = clause.render(party, clean)
    row = {"id": str(uuid.uuid4()), "party": party, "party_id": party_id,
           "party_name": await _party_name(db, party, party_id),
           "version": (current or {}).get("version", 0) + 1, "template_version": clause.TEMPLATE_VERSION,
           "blanks": clean, "title": title, "paragraphs": paragraphs, "sha256": clause.sha256(title, paragraphs),
           "created_by_user_id": user.get("id"), "created_by_name": user.get("full_name"), "created_at": _now()}
    await audit_record(action="care.emergency_clause_saved", resource_type="emergency_care_clause",
                       resource_id=row["id"],
                       metadata={"party": party, "party_id": party_id, "version": row["version"], "sha256": row["sha256"]})
    try:
        await db[VERSIONS].insert_one(dict(row))
    except DuplicateKeyError:
        raise HTTPException(409, "Someone else saved a new version just now. Reload to see it, then try again.")
    return await provider_view(db, user)


async def _horses_on_my_side(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Horses this person may speak for as their owner or a minor owner's guardian (owner_side_basis decides)."""
    from core import leasee_grants as owners
    from core.care_item_instructions import guardian_ward_ids, owner_side_basis

    uid = user["id"]
    people = {uid} | await guardian_ward_ids(db, user)
    linked = [r["id"] for r in await db.owners.find(
        {"$or": [{f: {"$in": sorted(people)}} for f in ("user_id", "owner_user_id", "account_user_id", "linked_user_id",
                                                         "user_ids")]}, {"_id": 0, "id": 1}).to_list(CAP) if r.get("id")]
    clauses = [owners.owner_clause(p) for p in sorted(people)]
    if linked:
        clauses.append({"$or": [{"owner_id": {"$in": linked}}, {"primary_owner_id": {"$in": linked}},
                                {"secondary_owner_ids": {"$in": linked}}]})
    fields = {"_id": 0, "id": 1, "barn_id": 1, "lifecycle_state": 1, "trainer_id": 1, "trainer_user_id": 1,
              "owner_id": 1, "primary_owner_id": 1, "owner_user_id": 1, "secondary_owner_ids": 1, "owner_user_ids": 1}
    horses = await db.horses.find({"$or": clauses}, fields).to_list(CAP)
    mine = []
    for horse in horses:
        if horse.get("lifecycle_state") == "merged":
            continue
        if await owner_side_basis(db, user, horse, horse.get("barn_id")):
            mine.append(horse)
    return mine


async def my_parties(db, user: Dict[str, Any]) -> Set[Tuple[str, str]]:
    """The barns and trainers whose clause this person is asked to approve."""
    from core import terms_prompt
    from core.leasee_grants import TRAINER_FIELDS

    if not user.get("id") or not terms_prompt.asked(user):
        return set()
    parties: Set[Tuple[str, str]] = set()
    for horse in await _horses_on_my_side(db, user):
        if horse.get("barn_id"):
            parties.add((clause.BARN, horse["barn_id"]))
        parties |= {(clause.TRAINER, horse[f]) for f in TRAINER_FIELDS if isinstance(horse.get(f), str) and horse[f]}
    links = await db.trainer_client_links.find({"client_user_id": user["id"], "state": "active"},
                                               {"_id": 0, "trainer_user_id": 1}).to_list(CAP)
    parties |= {(clause.TRAINER, l["trainer_user_id"]) for l in links if l.get("trainer_user_id")}
    return parties


async def to_approve(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The current versions this person is asked to approve and hasn't, oldest party name first."""
    waiting = []
    for party, party_id in sorted(await my_parties(db, user)):
        current = await current_version(db, party, party_id)
        if not current:
            continue
        if await db[APPROVALS].find_one({"clause_id": current["id"], "user_id": user["id"]}, {"_id": 0, "id": 1}):
            continue
        waiting.append(_version_view(current))
    return sorted(waiting, key=lambda v: (str(v.get("party_name") or "").lower(), v["party"], v["party_id"]))


async def approve(db, user: Dict[str, Any], clause_id: str, *, sha256: str, ip: Optional[str], audit_record) -> Dict[str, Any]:
    """Record this person's approval of the version `clause_id`, as shown (its hash). Only the current version of a
    barn or trainer they are a client of; an approval already recorded is not recorded twice."""
    version = await db[VERSIONS].find_one({"id": clause_id}, {"_id": 0})
    if not version or (version["party"], version["party_id"]) not in await my_parties(db, user):
        raise HTTPException(404, "There is no emergency care clause here for you to approve")
    current = await current_version(db, version["party"], version["party_id"])
    if not current or current["id"] != version["id"] or sha256 != version["sha256"]:
        raise HTTPException(409, {"code": "clause_changed",
                                  "message": "This clause has changed. Reload the page to read the current version."})
    if await db[APPROVALS].find_one({"clause_id": clause_id, "user_id": user["id"]}, {"_id": 0, "id": 1}):
        return {"to_approve": await to_approve(db, user)}
    row = {"id": str(uuid.uuid4()), "clause_id": clause_id, "party": version["party"], "party_id": version["party_id"],
           "version": version["version"], "sha256": version["sha256"], "user_id": user["id"],
           "user_name": user.get("full_name"), "approved_at": _now(), "ip": ip}
    await audit_record(action="care.emergency_clause_approved", resource_type="emergency_care_clause",
                       resource_id=clause_id,
                       metadata={"party": version["party"], "party_id": version["party_id"], "version": version["version"],
                                 "sha256": version["sha256"]})
    try:
        await db[APPROVALS].insert_one(dict(row))
    except DuplicateKeyError:
        pass        # the same person's approval, recorded by a request that ran alongside this one
    return {"to_approve": await to_approve(db, user)}
