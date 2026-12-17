"""How a public signup comes to belong to a barn (FD-2026-10-02-44).

Until this module every public signup was written into one shared barn,
``primary``, alongside every other stranger who signed up and the platform's
own staff accounts (F-30-1, F-30-6). The founder's rule: a public signup
either creates its own barn or asks to join an established one.

So a new signup starts in a private workspace of its own (the standalone
account id the owner-billing code already derives from the user id), where
barn scope isolates it from everyone. From there it can:

* **create a barn**: a new ``barns`` row, with the creator as its manager;
* **join a barn by its invitation**: founder, 15 Nov 2026 (21n): "No profile type may ask to join a barn. Invites
  work one way and that is the originate from the barn". So nobody asks to join any more. A request made before that
  stays as it was written: the barn may decline it and the person may withdraw it, but it can no longer be approved.

Accounts that already exist are not moved.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
import logging
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

from core import barn_clock, barn_scope
from core.account_context import standalone_owner_membership_from_user
from core.account_memberships import backfill_account_memberships_from_users
from core.tenancy import write_barn_profile
from core import transition_editor_commands as te

COLLECTION = "barn_join_requests"
WORKSPACE_PRIVATE = "private"
WORKSPACE_BARN = "barn"
# Who may ASK to join a barn (the one place this rule lives): nobody. Founder 15 Nov 2026 (21n), first for trainers
# ("only invites go from Barn -> Trainer"), then for every role (11:20Z): "No profile type may ask to join a barn.
# Invites work one way and that is the originate from the barn".
JOINABLE_ROLES: frozenset = frozenset()
# The roles 21n took off JOINABLE_ROLES. Only the WORDS below follow this set (who may ask is JOINABLE_ROLES alone):
# a barn owner, who never could ask (20b-1 is unanswered), is not told "barns add trainers by invitation".
INVITED_SINCE_21N = frozenset({"trainer"})
# The words for every account asking (refused) or reading where it stands, whatever its role (lead, 15 Nov 2026), and
# for a barn shown an old request it can no longer approve.
JOIN_BY_INVITATION = "This account joins a barn by the barn's own invitation. Ask the barn to invite you by email."
APPROVE_REFUSED = "Barns add trainers by invitation. Invite this trainer by email instead."
# Lead, 15 Nov 2026 (after review of #1479): for anyone else the words name nothing about the person's account, so the
# barn never learns how they stand elsewhere.
APPROVE_REFUSED_OTHER = "This request can no longer be approved. Invite them by email instead."
OLD_REQUEST = "This barn can no longer approve a trainer's request. Ask them to invite you by email."
# Lead, 15 Nov 2026: the person's own words in the same case.
OLD_REQUEST_OTHER = "This barn can no longer approve this request. Ask them to invite you by email."
# What a deleted account's requests lose (forget_person). The barn, the role, the dates and the barn's answer stay.
CLEARED = {"requester_name": "Deleted User", "requester_email": None, "message": None}
PERSON_FIELDS = ("user_id",)
CREATOR_ROLES = frozenset({"barn_owner", "trainer", "horse_owner"})
FACILITY_TYPES = ("boarding", "training", "lesson", "private", "breeding", "rehab", "show")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def private_workspace_id(user: Dict[str, Any]) -> str:
    """The signup's own workspace: derived from the user id, never shared."""
    return standalone_owner_membership_from_user(user)["account_id"]


def signup_workspace_fields(user: Dict[str, Any]) -> Dict[str, Any]:
    return {"barn_id": private_workspace_id(user), "workspace": WORKSPACE_PRIVATE}


def in_private_workspace(user: Dict[str, Any]) -> bool:
    return (user or {}).get("workspace") == WORKSPACE_PRIVATE


def attach_fields_for_invite(user: Dict[str, Any], invite: Dict[str, Any], barn_id: str, now_iso: str) -> Dict[str, Any]:
    """The user-row change that puts an account still in its private workspace
    into the barn that invited it (FD-2026-10-05-47)."""
    return {"barn_id": barn_id, "role": invite["role"], "workspace": WORKSPACE_BARN,
            "previous_workspace_id": user.get("barn_id"), "joined_barn_at": now_iso,
            "joined_via_invite_id": invite.get("id")}


def _is_minor(user: Dict[str, Any]) -> bool:
    from core.billing_access import is_minor_account
    return is_minor_account(user)


def _require_private(user: Dict[str, Any]) -> None:
    if not in_private_workspace(user):
        raise HTTPException(409, "This account already belongs to a barn")


def _barn_card(barn: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": barn.get("id"), "name": barn.get("name"), "facility_type": barn.get("facility_type")}


def _is_real_barn(barn: Optional[Dict[str, Any]]) -> bool:
    """An established facility: named, not disabled, not a personal account row."""
    if not barn or not (barn.get("name") or "").strip():
        return False
    if str(barn.get("id") or "").startswith("acct_owner_") or barn.get("account_type") == "individual_owner":
        return False
    return (barn.get("status") or "").strip().lower() != "disabled"


async def search_barns(db, query: str) -> List[Dict[str, Any]]:
    """Barns a signup may ask to join, by name. Three letters at least, ten
    results at most, and only the name and type: enough to pick the right one."""
    text = (query or "").strip()
    if len(text) < 3:
        return []
    rows = await db.barns.find({"name": {"$regex": re.escape(text), "$options": "i"}}, {"_id": 0}).to_list(50)
    return [_barn_card(b) for b in rows if _is_real_barn(b)][:10]


logger = logging.getLogger(__name__)
NOT_CREATED = "Your barn was not created, and nothing was saved. Please try again."


class BarnNotCreated(Exception):
    """Barn creation is KNOWN not to have happened: it failed before its commit point, or its transaction did not
    commit. A verified outcome, not an unknown one (lead, 14 Nov 2026): the person is where they were, the marker a
    registered command left on their row is cleared, and they can create their barn on the next try. The caller says
    so: the route answers 503, and the editor command releases its receipt as not applied. Only a commit MongoDB
    could not confirm stays held."""


async def _not_created(db, user: Dict[str, Any], error: BaseException, barn_id: str) -> None:
    """Raise ``BarnNotCreated``, once the person's own row shows it. "Nothing happened" is said only when it is so:
    the failure's own account of itself is not enough (a commit can land and its error still carry no "unknown"
    label, or the read that judges an unknown commit can fail in its turn; independent review, 14 Nov 2026). In
    every other case the original failure is raised and the outcome stays held.

    - Under a registered command: the marker is cleared with a filter that matches only a person still in their
      private workspace and still carrying this command's marker. A creation that committed moved them and unset
      it, so the clear matches nothing.
    - On the plain route there is no marker: the person's row is read, and must show them still in their private
      workspace and not in this barn."""
    marker = te.CURRENT.get()
    if marker:
        try:
            cleared = await db.users.update_one(
                {"id": user["id"], "workspace": WORKSPACE_PRIVATE, "pending_barn_create_id": marker},
                {"$unset": {"pending_barn_create_id": "", "barn_creation_intent": ""}})
        except Exception:
            raise error
        if cleared.matched_count != 1:
            raise error
    else:
        # The second of two overlapping requests lands here too: refused inside its transaction (409, the source
        # changed) because the person had already moved. Its row shows them in a barn, so its own refusal is what
        # is raised, not "try again".
        from core import barn_plan
        try:
            placed = await barn_plan.where_the_person_is(db, user["id"])
        except Exception:
            raise error
        if placed.get("workspace") != WORKSPACE_PRIVATE or placed.get("barn_id") == barn_id:
            raise error
    logger.warning("barn creation for user %s did not happen (%s); nothing was saved and it may be tried again",
                   user.get("id"), type(error).__name__)
    raise BarnNotCreated() from error


async def create_own_barn(db, user: Dict[str, Any], *, name: str, facility_type: Optional[str], timezone_name: Optional[str]) -> Dict[str, Any]:
    _require_private(user)
    role = barn_scope.role_of(user)
    if role not in CREATOR_ROLES:
        raise HTTPException(403, "This kind of account joins a barn; it does not create one")
    from core import paywall_gate
    refusal = paywall_gate.barn_creation_refusal(user)      # the route and the editor command ask first; this is the last word
    if refusal:
        raise HTTPException(403, refusal)
    if _is_minor(user):
        raise HTTPException(403, "A barn is created by an adult account")
    name = (name or "").strip()
    if len(name) < 2:
        raise HTTPException(422, "Give the barn a name")
    kind = (facility_type or "boarding").strip().lower()
    if kind not in FACILITY_TYPES:
        raise HTTPException(422, "Unknown facility type")
    if user.get("pending_barn_create_id"): raise HTTPException(409, "A previous facility creation requires a verified outcome.")
    barn_id = f"barn_{uuid.uuid4().hex[:10]}"
    now = _now()
    # The creator's browser sends this. With none the server can read, none is stored: a stored zone says someone chose it,
    # and the barn then reads as the default while setup can still suggest one.
    zone = (timezone_name or "").strip()
    chosen_zone = {"timezone": zone} if barn_clock.valid_timezone(zone) else {}
    if te.CURRENT.get():
        await te.update_one(db, 'users', {'id': user['id'], 'workspace': WORKSPACE_PRIVATE}, {'$set': {'pending_barn_create_id': te.CURRENT.get(), 'barn_creation_intent': {'command_id': next(iter(te.canonical_marker({}))), 'barn_id': barn_id}}})
    from core import barn_plan
    update = {"barn_id": barn_id, "role": "barn_manager", "workspace": WORKSPACE_BARN,
              "previous_workspace_id": user.get("barn_id"), "created_barn_as_role": role, "joined_barn_at": now}
    # Still in their private workspace, on either path: of two overlapping requests the second then matches nothing
    # and aborts, where it used to move the person on to a second barn and leave their plan on the first.
    moved_in = {"id": user["id"], "workspace": WORKSPACE_PRIVATE,
                **({"pending_barn_create_id": te.CURRENT.get()} if te.CURRENT.get() else {})}
    change = {"$set": update, "$unset": {"pending_barn_create_id": ""}}
    plan = None
    profile = {
        "name": name, "facility_type": kind, "disciplines": [], "address": "",
        **chosen_zone,
        "contact_email": user.get("email") or "", "contact_phone": "", "logo_url": "", "banner_url": "",
        "status": "active", "created_by": user.get("id"), "created_at": now, "source": "self_serve_signup",
    }

    async def moved(session):
        # The person first: a request that finds them already moved stops before it writes a barn.
        await te.update_one_in_session(db, "users", moved_in, change, session)
        await write_barn_profile(db, barn_id, profile, session=session)
    try:
        # The commit point. The barn's own record, the person's move into it, and a barn plan this person bought
        # before the barn existed (core.barn_plan) are one transaction: all of it happened, or none of it did. The
        # barn's record is inside it so a creation that does not commit leaves no barn for anyone to find.
        if barn_plan.transactional(db):
            plan = await barn_plan.move_into_barn(db, user["id"], barn_id, moved)
        else:
            await write_barn_profile(db, barn_id, profile)
    except Exception as error:
        if barn_plan.commit_unknown(error) or not barn_plan.transactional(db):
            raise          # not known: the outcome stays held, as before
        await _not_created(db, user, error, barn_id)
    if barn_plan.transactional(db):
        await barn_plan.finish(db, user["id"], plan)
    else:
        await te.update_one(db, "users", moved_in, change)
    await db[COLLECTION].update_many({"user_id": user["id"], "status": "pending"},
                                     {"$set": {"status": "withdrawn", "decided_at": now}})
    await backfill_account_memberships_from_users(db, users=[{**user, **update}])
    await te.record_proof(db,user,{"id":barn_id,"role":"barn_manager","status":"created"})
    return {"barn": {"id": barn_id, "name": name, "facility_type": kind}, "role": "barn_manager"}


async def request_to_join(db, user: Dict[str, Any], *, barn_id: str, message: Optional[str]) -> Dict[str, Any]:
    _require_private(user)
    role = barn_scope.role_of(user)
    if role not in JOINABLE_ROLES:
        raise HTTPException(403, JOIN_BY_INVITATION)
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0})
    if not _is_real_barn(barn):
        raise HTTPException(404, "Barn not found")
    if await db[COLLECTION].find_one({"user_id": user["id"], "barn_id": barn_id, "status": "pending"}, {"_id": 0, "id": 1}):
        raise HTTPException(409, "You have already asked to join this barn")
    row = {
        "id": f"bjr_{uuid.uuid4().hex[:24]}", "barn_id": barn_id, "barn_name": barn.get("name"),
        "user_id": user["id"], "requester_name": user.get("full_name") or user.get("email"),
        "requester_email": user.get("email"), "role": role, "message": (message or "").strip()[:500] or None,
        "status": "pending", "created_at": _now(),
    }
    await te.reserve_creation(db, 'barn_join_destination_claims', user['id'] + ':' + barn_id, row['id'], COLLECTION, {'withdrawn','approved','declined'})
    if te.CURRENT.get():await te.update_one(db, 'users', {'id':user['id'],'workspace':WORKSPACE_PRIVATE}, {'$set': {'last_join_request_id':row['id']}})
    await db[COLLECTION].insert_one(te.proven_row(dict(row), {"id":row["id"],"status":row["status"]}))
    await te.record_proof(db,user,{"id":row["id"],"status":row["status"]})
    return row


async def withdraw(db, user: Dict[str, Any], request_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": request_id, "user_id": user["id"]}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Request not found")
    if row.get("status") != "pending":
        raise HTTPException(409, "This request has already been answered")
    await te.claim_join(db, row)
    await te.update_one(db, COLLECTION, {"id": request_id}, te.proven_update({"$set": {"status": "withdrawn", "decided_at": _now()}, "$unset": {"editor_effect_request_id": ""}}, {"id":request_id,"status":"withdrawn"}))
    await te.record_proof(db,user,{"id":row["id"],"status":"withdrawn"})
    return {**row, "status": "withdrawn"}


async def my_access(db, user: Dict[str, Any]) -> Dict[str, Any]:
    private = in_private_workspace(user)
    role = barn_scope.role_of(user)
    barn = None if private else await db.barns.find_one({"id": user.get("barn_id")}, {"_id": 0})
    mine = [_with_approvable(r, own_request_note(r, user), user) for r in await db[COLLECTION].find({"user_id": user["id"]}, {"_id": 0, "requester_email": 0}).sort("created_at", -1).to_list(50)]
    from core import paywall_gate
    cannot_create = paywall_gate.barn_creation_refusal(user) if private else None
    return {
        "workspace": WORKSPACE_PRIVATE if private else WORKSPACE_BARN,
        "barn": _barn_card(barn) if barn else None,
        "can_create_barn": private and role in CREATOR_ROLES and not _is_minor(user) and not cannot_create,
        # Why a horse owner is offered no barn to create, in the server's words (the screen shows these, never its own).
        "cannot_create_barn_note": cannot_create["message"] if cannot_create else None,
        "can_request_to_join": private and role in JOINABLE_ROLES,
        # A person in their private workspace who may not ask: the screen says a barn must invite them.
        "joins_by_invitation": private and role not in JOINABLE_ROLES,
        # The words for it, for every account on its own (the screen shows these, never its own).
        "join_by_invitation_note": JOIN_BY_INVITATION if private and role not in JOINABLE_ROLES else None,
        "facility_types": list(FACILITY_TYPES),
        "requests": mine,
    }


def _may_approve(row: Dict[str, Any], asker: Optional[Dict[str, Any]]) -> bool:
    """A request may be approved only while the role it was made with and the person's role now may both still ask
    (a rider who asked and has since become a trainer elsewhere joins by invitation too), and while the person is still
    in their private workspace: one who has since joined a barn another way (an owner-record link, a horse move,
    another barn's invitation) would otherwise fail after the claim (reviews of #1479). With no account to read, only
    the request's role is judged; decide refuses after the claim as before."""
    if row.get("role") not in JOINABLE_ROLES:
        return False
    return asker is None or (barn_scope.role_of(asker) in JOINABLE_ROLES and in_private_workspace(asker))


def _trainer_words(row: Dict[str, Any], asker: Optional[Dict[str, Any]]) -> bool:
    """The one rule for the words a request that can no longer be approved gets: the trainer words when the request's
    role or the person's role now is one 21n took off (INVITED_SINCE_21N); otherwise words that name nothing about the
    person's account (lead, 15 Nov 2026)."""
    return row.get("role") in INVITED_SINCE_21N or (asker is not None and barn_scope.role_of(asker) in INVITED_SINCE_21N)


def approve_refusal(row: Dict[str, Any], asker: Optional[Dict[str, Any]]) -> str:
    """The barn's words for a request it can no longer approve."""
    return APPROVE_REFUSED if _trainer_words(row, asker) else APPROVE_REFUSED_OTHER


def own_request_note(row: Dict[str, Any], asker: Optional[Dict[str, Any]]) -> str:
    """The person's own words for their request the barn can no longer approve."""
    return OLD_REQUEST if _trainer_words(row, asker) else OLD_REQUEST_OTHER


def _with_approvable(row: Dict[str, Any], note: str, asker: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A request as a screen shows it: whether the barn may still approve it, and, when not, the words for whoever
    reads it. A request is never rewritten."""
    approvable = _may_approve(row, asker)
    return {**row, "approvable": approvable, **({} if approvable else {"not_approvable_note": note})}


async def list_for_barn(db, user: Dict[str, Any]) -> Dict[str, Any]:
    barn_scope.require_barn_management(user)
    found = await db[COLLECTION].find({"barn_id": user.get("barn_id")}, {"_id": 0}).sort("created_at", -1).to_list(200)
    asking = sorted({r.get("user_id") for r in found if r.get("status") == "pending" and r.get("user_id")})
    askers = {u["id"]: u for u in await db.users.find({"id": {"$in": asking}}, {"_id": 0, "id": 1, "role": 1, "workspace": 1}).to_list(None)} if asking else {}
    rows = [_with_approvable(r, approve_refusal(r, askers.get(r.get("user_id"))), askers.get(r.get("user_id")))
            for r in found]
    return {"pending": [r for r in rows if r.get("status") == "pending"],
            "answered": [r for r in rows if r.get("status") != "pending"][:50]}


async def decide(db, user: Dict[str, Any], request_id: str, *, approve: bool, reason: Optional[str] = None) -> Dict[str, Any]:
    barn_scope.require_barn_management(user)
    row = await db[COLLECTION].find_one({"id": request_id, "barn_id": user.get("barn_id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Request not found")
    if row.get("status") != "pending":
        raise HTTPException(409, "This request has already been answered")
    # Before anything is claimed (lead, 15 Nov 2026): a request from a role that may no longer ask (a trainer's, made
    # before 21n), or from someone no longer in their private workspace, cannot be approved. Decline and the person's
    # own withdraw still work.
    if approve:
        asker = await db.users.find_one({"id": row.get("user_id")}, {"_id": 0, "id": 1, "role": 1, "workspace": 1})
        if not _may_approve(row, asker):
            raise HTTPException(409, approve_refusal(row, asker))
    await te.claim_join(db, row)
    now = _now()
    decision = {"decided_at": now, "decided_by_user_id": user.get("id"), "decided_by_name": user.get("full_name") or user.get("email")}
    if not approve:
        # Only while it still waits: withdrawn since it was read above, by the person or by their account's deletion,
        # it stays withdrawn.
        declined = await te.update_one(db, COLLECTION, {"id": request_id, "status": "pending"}, te.proven_update({"$set": {**decision, "status": "declined", "decline_reason": (reason or "").strip()[:500] or None}, "$unset": {"editor_effect_request_id": ""}}, {"id":request_id,"status":"declined"}))
        if not declined.matched_count:
            raise HTTPException(409, "This request has already been answered")
        await te.record_proof(db,user,{"id":request_id,"status":"declined"})
        return await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})
    requester = await db.users.find_one({"id": row["user_id"]}, {"_id": 0, "password_hash": 0})
    if not requester or (requester.get("account_status") or "").lower() == "suspended":
        raise HTTPException(409, "That account is no longer available")
    if not in_private_workspace(requester):
        raise HTTPException(409, "That account has joined a barn since it asked")
    update = {"barn_id": row["barn_id"], "workspace": WORKSPACE_BARN, "previous_workspace_id": requester.get("barn_id"),
              "joined_barn_at": now, "joined_via_request_id": request_id}
    await te.update_one(db, "users", {"id": requester["id"], "workspace": WORKSPACE_PRIVATE}, {"$set": update})
    moved = {**requester, **update}
    await backfill_account_memberships_from_users(db, users=[moved])
    # As an accepted invite does: grants issued to this person on the barn's
    # horses become active once the account is in the barn.
    from core import horse_ledger_grants, leasee_grants
    await leasee_grants.activate_pending_grants(db, moved)
    await horse_ledger_grants.activate_pending_grants(db, moved)
    await db[COLLECTION].update_many({"id": {"$ne": request_id}, "user_id": requester["id"], "status": "pending"}, {"$set": {"status": "withdrawn", "decided_at": now}})
    await te.update_one(db, COLLECTION, {"id": request_id}, te.proven_update({"$set": {**decision, "status": "approved"}, "$unset": {"editor_effect_request_id": ""}}, {"id":request_id,"status":"approved"}))
    await te.record_proof(db,user,{"id":request_id,"status":"approved"})
    return await db[COLLECTION].find_one({"id": request_id}, {"_id": 0})


# ---- Moving the accounts already in the old shared barn (FD-2026-10-04-46) ---

SHARED_BARN_ID = "primary"
MOVE_AUDIT_ACTION = "operator.user_moved_to_private_workspace"
# Collections that would hold a barn's working records. The shared barn was
# never a real barn; if any of these has rows there, the move stops so nothing
# is stranded behind an account that has left.
_BARN_RECORD_COLLECTIONS = ("horses", "riders", "invoices", "lessons", "training", "medications", "owners", "student_profiles")
# A staff role belongs to a barn; alone in a private workspace it means
# nothing. Such an account is reported, not moved.
_MOVABLE_ROLES = frozenset({"horse_owner", "rider", "parent", "trainer", "barn_owner", "service_provider", "veterinarian", "farrier"})


def _in_shared_barn(user: Dict[str, Any]) -> bool:
    return (user.get("barn_id") or SHARED_BARN_ID) == SHARED_BARN_ID and user.get("workspace") != WORKSPACE_PRIVATE


async def move_shared_barn_accounts(db, *, apply: bool, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Give every non-suspended account still in the old shared barn the
    private workspace a new signup gets. Ids, roles and counts only in the
    report. Each move writes its own audit row (SR-05). Suspended accounts
    stay where they are. A second run finds nothing to do."""
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    report: Dict[str, Any] = {"apply": apply, "moved": [], "skipped_suspended": [], "skipped_staff_role": [],
                              "blocked_by_barn_records": {}}
    for name in _BARN_RECORD_COLLECTIONS:
        count = await db[name].count_documents({"barn_id": SHARED_BARN_ID})
        if count:
            report["blocked_by_barn_records"][name] = count
    if report["blocked_by_barn_records"]:
        return report  # nothing is moved while the shared barn holds working records
    users = await db.users.find({"$or": [{"barn_id": SHARED_BARN_ID}, {"barn_id": None}, {"barn_id": ""}]},
                                {"_id": 0, "password_hash": 0}).to_list(length=10000)
    for user in users:
        if not user.get("id") or not _in_shared_barn(user):
            continue
        role = barn_scope.role_of(user)
        if (user.get("account_status") or "").strip().lower() == "suspended":
            report["skipped_suspended"].append({"user_id": user["id"], "role": role})
            continue
        if role not in _MOVABLE_ROLES:
            report["skipped_staff_role"].append({"user_id": user["id"], "role": role})
            continue
        fields = signup_workspace_fields(user)
        before = {"barn_id": user.get("barn_id"), "workspace": user.get("workspace")}
        after = {"barn_id": fields["barn_id"], "workspace": fields["workspace"]}
        report["moved"].append({"user_id": user["id"], "role": role, "platform_role": user.get("platform_role") or None,
                                "from_barn_id": before["barn_id"], "to_workspace_id": after["barn_id"]})
        if not apply:
            continue
        result = await db.users.update_one(
            {"id": user["id"], "barn_id": user.get("barn_id")},  # guarded on the value that was read
            {"$set": {**fields, "previous_workspace_id": SHARED_BARN_ID, "moved_from_shared_barn_at": stamp}})
        if getattr(result, "matched_count", 1) == 0:
            report["moved"][-1]["skipped_changed_since_read"] = True
            continue
        await db.audit_log.insert_one({
            "ts": stamp, "action": MOVE_AUDIT_ACTION, "actor_email": "(operator)", "actor_role": "(operator)",
            "resource_type": "user", "resource_id": user["id"], "barn_id": SHARED_BARN_ID, "outcome": "success",
            "metadata": {"decision": "FD-2026-10-04-46", "fields": {k: {"before": before[k], "after": after[k]} for k in after},
                         "script": "scripts/move_shared_barn_accounts.py"},
        })
        await backfill_account_memberships_from_users(db, users=[{**user, **fields}])
    return report


def unforgotten(people: Any) -> Dict[str, Any]:
    """The requests still to clear for ``people``, a deleted account's id or a filter on one: those that still hold
    their name, address or message, or still wait."""
    return {"user_id": people, "$or": [{"status": "pending"},
                                       *({field: {"$ne": value}} for field, value in CLEARED.items())]}


async def forget_person(db, uid: str) -> None:
    """Clear a person whose account is being deleted from the requests they made to join a barn. A waiting one is
    withdrawn in the same write, as ``withdraw`` does; an answered one keeps its answer. ``user_id`` stays: the hourly
    pass and the legal holds find the rows by it."""
    await db[COLLECTION].update_many(
        {"user_id": uid, "status": "pending"},
        {"$set": {**CLEARED, "status": "withdrawn", "decided_at": _now()}, "$unset": {"editor_effect_request_id": ""}})
    await db[COLLECTION].update_many(
        {"user_id": uid, "$or": [{field: {"$ne": value}} for field, value in CLEARED.items()]}, {"$set": CLEARED})
