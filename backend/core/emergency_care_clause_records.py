"""Where a barn's or a trainer's emergency veterinary care clause is kept, and its clients' approvals (#1597).

Behind CARE_EMERGENCY_CLAUSE_ENABLED (off unless set): with it off the routes answer 404 and nothing is shown.

Who fills it in:
- A barn: its owner or manager (core/permissions SETUP_ROLES: admin, barn_owner, barn_manager), for the barn they are
  working in (found through core/tenancy.find_barn_doc, so a barn not yet migrated counts). A person's own workspace
  (core/billing_workspace.is_personal_row) has no clause of its own.
- A trainer: the trainer, for themselves, whichever barn they work in.

Each save that changes a blank is a new version: rows are inserted, never changed, numbered 1, 2, 3 per party, with the
fixed _id "party:party_id:version", so of two saves made at the same moment only one stores that number. The current
version is the highest. A save with the same blanks on the same wording as the current version adds nothing. A save
names the party and version its page was opened on, and is refused if the person now works in another barn or
another version is current (save_version).

Who is asked to approve: a horse's owner (named on the horse, or on an owner record the horse names that is linked to
their account), or the verified guardian of a minor who owns it whose link carries document-signature authority
(core/care_item_instructions.owner_side_basis), for a horse still at its barn (core/horse_owner_needed.horse_still_here):
- the barn the horse is at (horses.barn_id);
- the trainer the horse names (horses.trainer_id / trainer_user_id), and a trainer they are an active client of
  (trainer_client_links), each while core/trainer_clients.relation_counts holds at that barn: the trainer still a
  trainer there, the person a current member there who is not a minor's own account.
Never their own: not a barn they manage (any barn they manage, not only the one they are working in), nor a trainer
about their own clause. A child's own login is not asked: the age comes from their own row or the profile linked to
their login (core/terms_prompt.load_linked_age and asked_or_not_when_unreadable), and for each barn from
core/care_item_instructions.stopped_as_a_minor. A contract term is agreed by the child's guardian.
The asking first keeps only the barns and trainers with a current version this person hasn't approved, and checks
standing only for those, stopping at the first horse or link that shows it.

An approval names the exact version and the hash of its words. It counts only while that version is current: a new
version asks everyone again. Approvals are inserted, never changed, one per person and version (the fixed _id
"clause_id:user_id"), with the time and the IP; they are the person's own data (their account export lists them).

Each save and each approval is a required audit action (core/audit.required_action): its intent before anything is
stored and its outcome after, each attempt with rows of its own. An error once the insert has started is logged
`uncertain` (the row may be there); a save that loses the race for its number is `refused`. A barn's are in that barn's log; a trainer's in the
platform's own (audit.PLATFORM_AUDIT_BARN_ID), never a client's home barn.
"""
from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import audit
from core import emergency_care_clause as clause

logger = logging.getLogger(__name__)
SWITCH_ENV = "CARE_EMERGENCY_CLAUSE_ENABLED"
VERSIONS = "emergency_care_clause_versions"
APPROVALS = "emergency_care_clause_approvals"
BARN_ROLES = ("admin", "barn_owner", "barn_manager")
TRAINER_ROLE = "trainer"
CAP = 500
Party = Tuple[str, str]
CHANGED = {"code": "clause_changed", "message": "This clause has changed. Reload the page to read the current version."}
SAVED_SINCE = {"code": "clause_saved_since",
               "message": "Someone saved a new version since you opened this page. Load it to see its answers, then "
                          "change what you need and save again."}
PARTY_CHANGED = {"code": "clause_party_changed",
                 "message": "You are now working in a different barn from the one this page was opened for. Nothing "
                            "was saved. Reload the page to fill in the clause for the barn you are in."}
BASED_ON = "Name the version this save was based on: based_on, with its party, party_id and version (0 for none)"


async def ensure_indexes(db) -> None:
    """At start-up (core/lifespan). The fixed _ids already keep one version per number and one approval per person and
    version; these serve the reads and refuse a duplicate the same way."""
    await db[VERSIONS].create_index([("party", 1), ("party_id", 1), ("version", 1)], unique=True)
    await db[VERSIONS].create_index("id", unique=True)
    await db[APPROVALS].create_index([("clause_id", 1), ("user_id", 1)], unique=True)
    await db[APPROVALS].create_index("user_id")


def enabled() -> bool:
    return str(os.environ.get(SWITCH_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


def require_enabled() -> None:
    if not enabled():
        raise HTTPException(404, "Not Found")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _role(user: Dict[str, Any]) -> str:
    return str(user.get("role") or "").strip().lower()


def _audit_barn(party: str, party_id: str) -> str:
    return party_id if party == clause.BARN else audit.PLATFORM_AUDIT_BARN_ID


async def provider_party(db, user: Dict[str, Any]) -> Party:
    """The clause this person fills in: their barn's (as its owner or manager) or their own (as a trainer)."""
    from core.billing_workspace import is_personal_row
    from core.tenancy import find_barn_doc
    role = _role(user)
    if role in BARN_ROLES:
        barn_id = user.get("barn_id")
        barn = await find_barn_doc(db, barn_id) if barn_id else None
        if not barn or is_personal_row(barn):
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
    """The barn's or trainer's own view of a version, blanks included."""
    if not row:
        return None
    return {k: row.get(k) for k in ("id", "party", "party_id", "party_name", "version", "template_version", "blanks",
                                    "title", "paragraphs", "sha256", "created_at", "created_by_name")}


def _client_view(row: Dict[str, Any]) -> Dict[str, Any]:
    """What a client's card shows of a version, and what approving it names: no blanks, nobody's name."""
    return {k: row.get(k) for k in ("id", "party", "party_id", "party_name", "version", "title", "paragraphs", "sha256")}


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
        from core.tenancy import find_barn_doc
        barn = await find_barn_doc(db, party_id)
        return (barn or {}).get("name") or "Your barn"
    person = await db.users.find_one({"id": party_id}, {"_id": 0, "full_name": 1})
    return (person or {}).get("full_name") or "Your trainer"


def _based_on(body: Any) -> Tuple[Dict[str, Any], Tuple[str, str, int]]:
    """The blanks, and the party and version number the page that sends them was opened on (`based_on`)."""
    if not isinstance(body, dict):
        return body, ("", "", -1)
    blanks = {k: v for k, v in body.items() if k != "based_on"}
    based = body.get("based_on")
    if not isinstance(based, dict) or not all(isinstance(based.get(k), str) and based.get(k) for k in ("party", "party_id")) \
            or isinstance(based.get("version"), bool) or not isinstance(based.get("version"), int) or based["version"] < 0:
        raise HTTPException(422, BASED_ON)
    return blanks, (based["party"], based["party_id"], based["version"])


async def save_version(db, user: Dict[str, Any], body: Dict[str, Any], *, request=None) -> Dict[str, Any]:
    """A new version with these blanks, unless they are the current version's on the current wording.

    The save names the party and the version its page was opened on (`based_on`). It is refused (409), storing nothing,
    when the person is now working in a different barn from that page's, or when a version other than the one the page
    showed is current: a retry of a save whose answer was lost then can't make older answers current again. A retry
    while the version it made is still current adds nothing, so trying again is safe."""
    party, party_id = await provider_party(db, user)
    blanks, (base_party, base_party_id, base_version) = _based_on(body)
    clean = clause.validate(party, blanks)
    if (base_party, base_party_id) != (party, party_id):
        raise HTTPException(409, PARTY_CHANGED)
    current = await current_version(db, party, party_id)
    if current and current.get("blanks") == clean and current.get("template_version") == clause.TEMPLATE_VERSION:
        return await provider_view(db, user)
    if (current or {}).get("version", 0) != base_version:
        raise HTTPException(409, SAVED_SINCE)
    title, paragraphs = clause.render(party, clean)
    version = (current or {}).get("version", 0) + 1
    row = {"_id": f"{party}:{party_id}:{version}", "id": str(uuid.uuid4()), "party": party, "party_id": party_id,
           "party_name": await _party_name(db, party, party_id), "version": version,
           "template_version": clause.TEMPLATE_VERSION, "blanks": clean, "title": title, "paragraphs": paragraphs,
           "sha256": clause.sha256(title, paragraphs), "created_by_user_id": user.get("id"),
           "created_by_name": user.get("full_name"), "created_at": _now()}
    async with audit.required_action(action="care.emergency_clause_saved", user=user, request=request,
                                     resource_type="emergency_care_clause", resource_id=row["id"],
                                     barn_id=_audit_barn(party, party_id), _db=db,
                                     metadata={"party": party, "party_id": party_id, "version": version,
                                               "sha256": row["sha256"]}) as act:
        act.effect_started()            # from here an error may follow a stored row: logged `uncertain`
        try:
            await db[VERSIONS].insert_one(row)
        except DuplicateKeyError:
            act.no_effect()             # the other save holds this number: nothing of this one was stored
            raise HTTPException(409, "Someone else saved a new version just now. Reload to see it, then try again.")
    return await provider_view(db, user)


# ------------------------------------------------------------------ who is asked

async def _managed_barns(db, user: Dict[str, Any]) -> Set[str]:
    """Every barn this person manages, by the rule the app uses to let them work there (core/active_barn.barns_for):
    their home barn by their home role, and any other by their oldest current facility membership there and that row's
    own role, never the users-mirror row (the home barn itself). A failed read of the memberships is raised, so nobody
    is asked about a barn they manage because the read failed."""
    from core.active_barn import barns_for
    return {entry["barn_id"] for entry in await barns_for(db, user, strict=True)
            if entry.get("barn_id") and str(entry.get("role") or "").strip().lower() in BARN_ROLES}


async def _candidate_horses(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Horses still at their barn that name this person, an owner record linked to them, or a ward of theirs: the
    candidates whose standing is checked only for a party that has something to ask."""
    from core import leasee_grants as owners
    from core.care_item_instructions import guardian_ward_ids
    from core.horse_owner_needed import horse_still_here

    uid = user["id"]
    people = {uid} | await guardian_ward_ids(db, user)
    linked = [r["id"] for r in await db.owners.find(
        {"$or": [{f: {"$in": sorted(people)}} for f in ("user_id", "owner_user_id", "account_user_id", "linked_user_id",
                                                         "user_ids")]}, {"_id": 0, "id": 1}).to_list(CAP) if r.get("id")]
    clauses = [owners.owner_clause(p) for p in sorted(people)]
    if linked:
        clauses.append({"$or": [{"owner_id": {"$in": linked}}, {"primary_owner_id": {"$in": linked}},
                                {"secondary_owner_ids": {"$in": linked}}]})
    fields = {"_id": 0, "id": 1, "barn_id": 1, "lifecycle_state": 1, "archived_at": 1, "life_status": 1, "status": 1,
              "trainer_id": 1, "trainer_user_id": 1, "owner_id": 1, "primary_owner_id": 1, "owner_user_id": 1,
              "secondary_owner_ids": 1, "owner_user_ids": 1}
    return [h for h in await db.horses.find({"$or": clauses}, fields).to_list(CAP) if horse_still_here(h)]


async def _candidates(db, user: Dict[str, Any]) -> Dict[Party, Dict[str, list]]:
    """Each barn or trainer this person might be asked about, with the horses and trainer links that could show it.
    Nothing here is checked yet, apart from never their own."""
    from core.leasee_grants import TRAINER_FIELDS
    from core.trainer_clients import ACTIVE, LINKS

    out: Dict[Party, Dict[str, list]] = {}

    def slot(party: Party) -> Dict[str, list]:
        return out.setdefault(party, {"horses": [], "links": []})

    for horse in await _candidate_horses(db, user):
        if horse.get("barn_id"):
            slot((clause.BARN, horse["barn_id"]))["horses"].append(horse)
        for trainer_id in {horse.get(f) for f in TRAINER_FIELDS if isinstance(horse.get(f), str) and horse.get(f)}:
            slot((clause.TRAINER, trainer_id))["horses"].append(horse)
    for link in await db[LINKS].find({"client_user_id": user["id"], "live": True, "state": ACTIVE},
                                     {"_id": 0, "barn_id": 1, "trainer_user_id": 1}).to_list(CAP):
        if link.get("trainer_user_id") and link.get("barn_id"):
            slot((clause.TRAINER, link["trainer_user_id"]))["links"].append(link)
    out.pop((clause.TRAINER, user["id"]), None)                     # never their own clause
    for barn_id in await _managed_barns(db, user):                  # nor a barn they manage
        out.pop((clause.BARN, barn_id), None)
    return out


async def _asked_at_all(db, user: Dict[str, Any]) -> bool:
    """A child's own login is never asked: their age from their own row, or else the profile linked to their login."""
    from core import terms_prompt
    if not user.get("id"):
        return False
    await terms_prompt.load_linked_age(db, user, always=True)
    return terms_prompt.asked_or_not_when_unreadable(user)


async def _shows(db, user: Dict[str, Any], party: Party, found: Dict[str, list], minor_at: Dict[str, bool]) -> bool:
    """Whether one of these links or horses shows that this person is asked about this party: the first that does
    settles it."""
    from core import care_item_instructions as cii
    from core import minor_safety
    from core import trainer_clients

    kind, party_id = party
    for link in found["links"]:
        if await trainer_clients.relation_counts(db, link["barn_id"], party_id, user["id"]):
            return True
    for horse in found["horses"]:
        barn_id = horse.get("barn_id")
        if kind == clause.TRAINER and not await trainer_clients.relation_counts(db, barn_id, party_id, user["id"]):
            continue
        basis = await cii.owner_side_basis(db, user, horse, barn_id,
                                           guardian_scope=minor_safety.AUTHORITY_SCOPE_DOCUMENT_SIGNATURE)
        if not basis:
            continue
        if basis != cii.OWNER_SIDE_GUARDIAN:        # their own standing: a minor's own login doesn't approve
            if barn_id not in minor_at:
                minor_at[barn_id] = await cii.stopped_as_a_minor(db, user, barn_id)
            if minor_at[barn_id]:
                continue
        return True
    return False


async def to_approve(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The current versions this person is asked to approve and hasn't, by name. Only a party with a current version
    they haven't approved is checked, and the first horse or link that shows it settles it."""
    if not await _asked_at_all(db, user):
        return []
    out, minor_at = [], {}
    for party, found in sorted((await _candidates(db, user)).items()):
        current = await current_version(db, *party)
        if not current or await db[APPROVALS].find_one({"_id": f"{current['id']}:{user['id']}"}, {"_id": 1}):
            continue
        if await _shows(db, user, party, found, minor_at):
            out.append(_client_view(current))
    return sorted(out, key=lambda v: (str(v.get("party_name") or "").lower(), v["party"], v["party_id"]))


async def _asked_about(db, user: Dict[str, Any], party: Party) -> bool:
    if not await _asked_at_all(db, user):
        return False
    found = (await _candidates(db, user)).get(party)
    return bool(found) and await _shows(db, user, party, found, {})


async def approve(db, user: Dict[str, Any], clause_id: str, *, sha256: str, ip: Optional[str], request=None) -> Dict[str, Any]:
    """Record this person's approval of the version `clause_id`, as shown (its hash): only for a barn or trainer they
    are asked about, and only its current version. An approval already recorded is not recorded twice."""
    version = await db[VERSIONS].find_one({"id": clause_id}, {"_id": 0})
    if not version or not await _asked_about(db, user, (version["party"], version["party_id"])):
        raise HTTPException(404, "There is no emergency care clause here for you to approve")
    current = await current_version(db, version["party"], version["party_id"])
    if not current or current["id"] != version["id"] or sha256 != version["sha256"]:
        raise HTTPException(409, CHANGED)
    if await db[APPROVALS].find_one({"_id": f"{clause_id}:{user['id']}"}, {"_id": 1}):
        return {"to_approve": await to_approve(db, user)}
    row = {"_id": f"{clause_id}:{user['id']}", "id": str(uuid.uuid4()), "clause_id": clause_id, "party": version["party"],
           "party_id": version["party_id"], "version": version["version"], "sha256": version["sha256"],
           "user_id": user["id"], "user_name": user.get("full_name"), "approved_at": _now(), "ip": ip}
    async with audit.required_action(action="care.emergency_clause_approved", user=user, request=request,
                                     resource_type="emergency_care_clause", resource_id=clause_id,
                                     barn_id=_audit_barn(version["party"], version["party_id"]), _db=db,
                                     metadata={"party": version["party"], "party_id": version["party_id"],
                                               "version": version["version"], "sha256": version["sha256"]}) as act:
        act.effect_started()
        try:
            await db[APPROVALS].insert_one(row)
        except DuplicateKeyError:
            pass        # the same person's approval, recorded by a request that ran alongside this one
    return {"to_approve": await to_approve(db, user)}
