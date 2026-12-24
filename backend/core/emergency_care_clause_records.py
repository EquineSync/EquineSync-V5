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
core/care_item_instructions.stopped_as_a_minor. A contract term is agreed by the child's guardian, once for each child
(the owner's decision, 20 Dec 2026): a guardian is asked for themselves (for a horse of their own) and for each child they
answer for, and a child who becomes their ward later is asked for on their own.
The asking first keeps only the barns and trainers with a current version this person hasn't approved, and checks
standing only for those, stopping at the first horse or link that shows it.

An approval names the exact version and the hash of its words. It counts only while that version is current: a new
version asks everyone again. Approvals are inserted, never changed, one per owner, approver and version: user_id is the
owner it is for (the person themselves, or the child a guardian approved for), approved_by_user_id who approved, and
on_behalf whether those differ. The fixed _id is "clause_id:user_id" for a person's own and
"clause_id:user_id:approved_by_user_id" for one given for a child, held by the unique (clause_id, user_id,
approved_by_user_id) index made at start-up. Which approvals count follows guardian_terms (#1587, the lead's ruling of
20 Dec on #2135):
- a person asked for themselves is covered only by their own approval, never by one a guardian gave for them (so a
  child who turns 18, or is asked for themselves where their age is unknown, approves for themselves);
- a child is covered, where a guardian is asked for them, only by an approval a guardian gave for them while that
  guardian still counts for them here, by the check `_asked_for` makes; never by the child's own. A guardian who
  stops counting leaves the row as history, and the child's other guardians who count are asked again.
Each row holds the time and the IP; the account export lists the approvals a person gave in full, and a child's says
only that a parent or guardian approved, which version and when.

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
from pymongo.errors import DuplicateKeyError, OperationFailure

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
OLD_APPROVALS_INDEX = "clause_id_1_user_id_1"    # one approval per owner and version, until 20 Dec 2026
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
    # A second guardian's approval for the same child needs a row of its own: the index that held one approval per
    # owner and version gives way to one per owner, approver and version. Dropped where it is there (a database made
    # before 20 Dec); a database without it, or without the collection yet, has nothing to drop.
    try:
        await db[APPROVALS].drop_index(OLD_APPROVALS_INDEX)
    except OperationFailure as exc:
        if exc.code not in (26, 27):                # NamespaceNotFound, IndexNotFound
            raise
    await db[APPROVALS].create_index([("clause_id", 1), ("user_id", 1), ("approved_by_user_id", 1)], unique=True)
    await db[APPROVALS].create_index("user_id")
    await db[APPROVALS].create_index("approved_by_user_id", sparse=True)       # the approvals a guardian gave, for export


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


async def approvals_of(db, version: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Who has approved this version, for the barn or trainer: the owner each is for, who approved it (a guardian, for
    a child) and when, never the IP. One given for a child is listed while the guardian who gave it still counts for
    the child; after that it is history, kept but not listed."""
    rows = await db[APPROVALS].find({"clause_id": version["id"]}, {
        "_id": 0, "user_id": 1, "user_name": 1, "approved_by_user_id": 1, "approved_by_name": 1, "on_behalf": 1,
        "approved_at": 1}).sort("approved_at", 1).to_list(CAP)
    party = (version["party"], version["party_id"])
    return [{"user_id": r.get("user_id"), "user_name": r.get("user_name"),
             "approved_by_name": r.get("approved_by_name") or r.get("user_name"), "on_behalf": bool(r.get("on_behalf")),
             "approved_at": r.get("approved_at")} for r in rows
            if not r.get("on_behalf") or await _guardian_counts(db, r.get("approved_by_user_id"), party, r.get("user_id"))]


async def _names(db, ids) -> Dict[str, Optional[str]]:
    ids = sorted({i for i in ids if isinstance(i, str) and i})
    if not ids:
        return {}
    return {u["id"]: u.get("full_name") for u in await db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1,
                                                                                            "full_name": 1}).to_list(len(ids))}


async def provider_view(db, user: Dict[str, Any]) -> Dict[str, Any]:
    party, party_id = await provider_party(db, user)
    current = await current_version(db, party, party_id)
    view = {"party": party, "party_id": party_id, "template_version": clause.TEMPLATE_VERSION,
            "current": _version_view(current), "approvals": await approvals_of(db, current) if current else []}
    if clause.vet_lists_enabled():      # #1588: paragraph 3's "not listed as excluded" is a choice while owners keep lists
        view["exclude_choice_offered"] = True
    return view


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
            raise HTTPException(409, SAVED_SINCE)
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


_RECORD_PEOPLE = ("user_id", "owner_user_id", "account_user_id", "linked_user_id", "user_ids")


async def _candidate_horses(db, user: Dict[str, Any]) -> List[Tuple[Dict[str, Any], Set[str]]]:
    """Horses still at their barn that name this person, an owner record linked to them, or a ward of theirs, each with
    whom of them it names: the candidates whose standing is checked only for a party that has something to ask, and
    only for the people still to approve it."""
    from core import leasee_grants as owners
    from core.care_item_instructions import guardian_ward_ids
    from core.horse_owner_needed import horse_still_here

    uid = user["id"]
    people = {uid} | await guardian_ward_ids(db, user)
    linked: Dict[str, Set[str]] = {}            # owner record id: whom of these people it links
    for r in await db.owners.find({"$or": [{f: {"$in": sorted(people)}} for f in _RECORD_PEOPLE]},
                                  {"_id": 0, "id": 1, **{f: 1 for f in _RECORD_PEOPLE}}).to_list(CAP):
        if r.get("id"):
            linked[r["id"]] = {v for f in _RECORD_PEOPLE for v in (r[f] if isinstance(r.get(f), list) else [r.get(f)])
                               if v in people}
    clauses = [owners.owner_clause(p) for p in sorted(people)]
    if linked:
        clauses.append({"$or": [{"owner_id": {"$in": sorted(linked)}}, {"primary_owner_id": {"$in": sorted(linked)}},
                                {"secondary_owner_ids": {"$in": sorted(linked)}}]})
    fields = {"_id": 0, "id": 1, "barn_id": 1, "lifecycle_state": 1, "archived_at": 1, "life_status": 1, "status": 1,
              "trainer_id": 1, "trainer_user_id": 1, "owner_id": 1, "primary_owner_id": 1, "owner_user_id": 1,
              "secondary_owner_ids": 1, "owner_user_ids": 1}
    out = []
    for h in await db.horses.find({"$or": clauses}, fields).to_list(CAP):
        if not horse_still_here(h):
            continue
        secondary = h.get("secondary_owner_ids") if isinstance(h.get("secondary_owner_ids"), list) else []
        records = {h.get("owner_id"), h.get("primary_owner_id"), *secondary}
        names = {p for p in people if owners.is_owner_of({"id": p}, h)}
        names |= {p for rid in records if isinstance(rid, str) for p in linked.get(rid, ())}
        out.append((h, names))
    return out


async def _candidates(db, user: Dict[str, Any]) -> Dict[Party, Dict[str, list]]:
    """Each barn or trainer this person might be asked about, with the horses (and whom of them each names) and the
    trainer links that could show it. Nothing here is checked yet, apart from never their own."""
    from core.leasee_grants import TRAINER_FIELDS
    from core.trainer_clients import ACTIVE, LINKS

    out: Dict[Party, Dict[str, list]] = {}

    def slot(party: Party) -> Dict[str, list]:
        return out.setdefault(party, {"horses": [], "links": []})

    for horse, names in await _candidate_horses(db, user):
        if horse.get("barn_id"):
            slot((clause.BARN, horse["barn_id"]))["horses"].append((horse, names))
        for trainer_id in {horse.get(f) for f in TRAINER_FIELDS if isinstance(horse.get(f), str) and horse.get(f)}:
            slot((clause.TRAINER, trainer_id))["horses"].append((horse, names))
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


async def _asked_for(db, user: Dict[str, Any], party: Party, found: Dict[str, list], minor_at: Dict[str, bool],
                     wanted: Set[str]) -> Set[str]:
    """Whom, of `wanted`, this person is asked to approve this party's clause for: themselves, through a trainer link
    that counts or a horse they own (never a minor's own login); a child, through a horse the child owns that they
    answer for as its verified guardian with signature authority. The first link or horse that shows each settles it."""
    from core import care_item_instructions as cii
    from core import minor_safety
    from core import trainer_clients

    kind, party_id = party
    uid = user["id"]
    scope = minor_safety.AUTHORITY_SCOPE_DOCUMENT_SIGNATURE
    asked: Set[str] = set()
    if uid in wanted:
        for link in found["links"]:
            if await trainer_clients.relation_counts(db, link["barn_id"], party_id, uid):
                asked.add(uid)
                break
    for horse, names in found["horses"]:
        todo = (names & wanted) - asked
        if not todo:
            continue
        barn_id = horse.get("barn_id")
        if kind == clause.TRAINER and not await trainer_clients.relation_counts(db, barn_id, party_id, uid):
            continue
        if uid in todo and await cii.owner_side_basis(db, user, horse, barn_id, guardian_scope=scope) in (
                cii.OWNER_SIDE_OWNER, cii.OWNER_SIDE_RECORD):
            if barn_id not in minor_at:                 # their own standing: a minor's own login doesn't approve
                minor_at[barn_id] = await cii.stopped_as_a_minor(db, user, barn_id)
            if not minor_at[barn_id]:
                asked.add(uid)
        if todo - {uid}:
            asked |= (todo - {uid}) & set(await cii.guardian_wards_on_horse(db, user, horse, barn_id, guardian_scope=scope))
        if wanted <= asked:
            break
    return asked


def _row_id(clause_id: str, person: str, approver: str) -> str:
    return f"{clause_id}:{person}" if person == approver else f"{clause_id}:{person}:{approver}"


async def _given(db, row_id: str) -> bool:
    return bool(await db[APPROVALS].find_one({"_id": row_id}, {"_id": 1}))


async def _guardian_counts(db, guardian_id: Optional[str], party: Party, child: Optional[str]) -> bool:
    """Whether this guardian still counts for this child at this party, by the check `_asked_for` makes for them: an
    account that is gone, or no longer answers for the child here, doesn't."""
    from core.tenancy import resolve_barn_id
    if not guardian_id or not child:
        return False
    guardian = await db.users.find_one({"id": guardian_id}, {"_id": 0})
    if not guardian:
        return False
    guardian["barn_id"] = resolve_barn_id(guardian)
    return await _asked_about(db, guardian, party, child)


async def _covered(db, user: Dict[str, Any], current: Dict[str, Any], person: str) -> bool:
    """Whether an approval of this version that counts for `person` exists, as `user` is asked for them: for the person
    themselves, only their own; for a child, only one a guardian gave for them while that guardian still counts here
    (one the asker gave counts while they do, and they are asked only while they do)."""
    rows = await db[APPROVALS].find({"clause_id": current["id"], "user_id": person},
                                    {"_id": 0, "approved_by_user_id": 1, "on_behalf": 1}).to_list(CAP)
    if person == user["id"]:
        return any(not r.get("on_behalf") for r in rows)
    party = (current["party"], current["party_id"])
    for r in rows:
        if not r.get("on_behalf"):
            continue                                # the child's own counts only where they are asked for themselves
        if r.get("approved_by_user_id") == user["id"] or await _guardian_counts(db, r.get("approved_by_user_id"),
                                                                               party, person):
            return True
    return False


async def to_approve(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The current versions this person is asked to approve and that aren't approved yet, one for each owner they are
    asked for (themselves, or a child, by name). Only a party with a current version still to approve for someone is
    checked, and only for them; the first horse or link that shows each settles it."""
    if not await _asked_at_all(db, user):
        return []
    uid = user["id"]
    out, minor_at = [], {}
    for party, found in sorted((await _candidates(db, user)).items()):
        current = await current_version(db, *party)
        if not current:
            continue
        named = set().union(*(names for _, names in found["horses"])) | ({uid} if found["links"] else set())
        wanted = {p for p in named if not await _covered(db, user, current, p)}
        if not wanted:
            continue
        for person in await _asked_for(db, user, party, found, minor_at, wanted):
            out.append({**_client_view(current), "for_user_id": person, "for_self": person == uid})
    names = await _names(db, {v["for_user_id"] for v in out if not v["for_self"]})
    for v in out:
        v["for_name"] = None if v["for_self"] else names.get(v["for_user_id"])
    return sorted(out, key=lambda v: (str(v.get("party_name") or "").lower(), v["party"], v["party_id"], not v["for_self"],
                                      str(v["for_name"] or "").lower(), v["for_user_id"]))


async def _asked_about(db, user: Dict[str, Any], party: Party, person: str) -> bool:
    if not await _asked_at_all(db, user):
        return False
    found = (await _candidates(db, user)).get(party)
    return bool(found) and person in await _asked_for(db, user, party, found, {}, {person})


async def approve(db, user: Dict[str, Any], clause_id: str, *, sha256: str, ip: Optional[str],
                  for_user_id: Optional[str] = None, request=None) -> Dict[str, Any]:
    """Record the approval of the version `clause_id`, as shown (its hash), for `for_user_id` (by default the person
    themselves; a guardian names the child): only for a barn or trainer they are asked about for that owner, and only
    its current version. An approval already recorded for that owner is not recorded twice."""
    person = for_user_id or user["id"]
    version = await db[VERSIONS].find_one({"id": clause_id}, {"_id": 0})
    if not version or not await _asked_about(db, user, (version["party"], version["party_id"]), person):
        raise HTTPException(404, "There is no emergency care clause here for you to approve")
    current = await current_version(db, version["party"], version["party_id"])
    if not current or current["id"] != version["id"] or sha256 != version["sha256"]:
        raise HTTPException(409, CHANGED)
    row_id = _row_id(clause_id, person, user["id"])
    if await _given(db, row_id):
        return {"to_approve": await to_approve(db, user)}
    on_behalf = person != user["id"]
    row = {"_id": row_id, "id": str(uuid.uuid4()), "clause_id": clause_id, "party": version["party"],
           "party_id": version["party_id"], "version": version["version"], "sha256": version["sha256"],
           "user_id": person, "user_name": (await _names(db, {person})).get(person) if on_behalf else user.get("full_name"),
           "approved_by_user_id": user["id"], "approved_by_name": user.get("full_name"), "on_behalf": on_behalf,
           "approved_at": _now(), "ip": ip}
    async with audit.required_action(action="care.emergency_clause_approved", user=user, request=request,
                                     resource_type="emergency_care_clause", resource_id=clause_id,
                                     barn_id=_audit_barn(version["party"], version["party_id"]), _db=db,
                                     metadata={"party": version["party"], "party_id": version["party_id"],
                                               "version": version["version"], "sha256": version["sha256"],
                                               "for_user_id": person, "on_behalf": on_behalf}) as act:
        act.effect_started()
        try:
            await db[APPROVALS].insert_one(row)
        except DuplicateKeyError:
            # The same approval, recorded by a request that ran alongside this one: nothing of this one was stored. The
            # answer is still the list (the approval exists), so the outcome says so rather than an exception.
            act.no_effect()
            act.outcome_override = "refused"
    return {"to_approve": await to_approve(db, user)}
