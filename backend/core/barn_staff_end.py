"""A barn ends one person's staff membership there (FF-22-R008 offboarding; Identity).

Founder decision, 2026-10-31T10:24Z: ending a staff member whose home barn is
this barn moves them to a private workspace of their own. They keep their
login and history, can be invited back or join another barn, and nothing is
deleted. A member whose home is elsewhere loses only this barn.

What ``end_barn_staff_membership`` does, for one person in one barn:

- Their staff membership rows here end (kept, with ``ended_at``,
  ``ended_reason``, ``ended_by``; the reason itself is in the audit row). A
  later invite reactivates the same row
  (``account_memberships.upsert_invite_membership`` unsets the ending). Rows of
  other kinds here (rider, parent, owner) stay.
- Home barn: the account moves to its FD-44 private workspace
  (``barn_joining.signup_workspace_fields``) with ``previous_workspace_id``, the
  membership mirror follows it, and its sessions end (refresh tokens revoked,
  ``session_version`` bumped) so the next sign-in lands in the workspace. Its
  role is kept.
- Grants in this barn, under the 25 Oct 2026 grantor rule for an ended
  grantor (core/account_lifecycle._staff_grant_queries, barn-scoped): every
  staff grant they received here; lesson cover and trainer billing-program
  grants they gave here; delegations given or received here. Invoice authority
  and draft preparation they gave follow the grantee and stay. Owner horse
  grants (leases, ledger viewers) are not staff grants and are not touched
  here. One exception, made by the caller and not by this module: staff
  offboarding (core/staff_offboarding_apply) ends the grants a trainer holds
  from horse owners (founder, Facilities session, 4 Nov 2026, received before
  19:52:01Z: "Yes, add it"). The 25 Oct rule above is about a granter ending;
  this is the person holding the grant leaving, which it doesn't cover.
- A second barn needs nothing for sessions: every request re-checks the
  membership (core/active_barn), so the barn drops out on the next one.

Behind ``IDENTITY_FEATURES=barn_staff_end``. Barn management of the barn only;
nobody ends themselves, the barn's owner (role ``barn_owner``, its creator or
its recorded owner), or the barn's last management account. Safe to repeat: a
home move goes first and only while the account is still this barn's home
staff; every later step can run again, so a second call finishes an end that
failed part way, and otherwise finds no membership and changes nothing.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional

from core import audit, barn_scope
from core.account_memberships import (MEMBERSHIP_STATUS_ACTIVE, MEMBERSHIP_STATUS_ENDED, SOURCE_USERS_MIRROR,
                                      backfill_account_memberships_from_users)
from core.tenancy import PRIMARY_BARN_ID, resolve_barn_id

ENV_VAR = "IDENTITY_FEATURES"
FEATURE = "barn_staff_end"
ENDED_REASON = "staff_ended_by_barn"
HOME_BARN = "home_barn"
SECOND_BARN = "second_barn"
ENDED = "ended"
NOT_A_MEMBER = "not_a_member"
# The account changed between the decision and the move (moved elsewhere, role
# changed): nothing was ended; read it again and decide again.
CHANGED = "changed"
STAFF_ROLES = sorted(barn_scope.BARN_STAFF_ROLES)


class BarnStaffEndDisabled(RuntimeError):
    """The switch is off."""


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def _in_barn(barn_id: str) -> Dict[str, Any]:
    """A membership row of this barn (as core/horse_moves): account_id only
    counts when the row has no barn_id."""
    from core.barn_members import placed_at  # call time: harnesses stub core modules
    return placed_at(barn_id)


def _role(user: Dict[str, Any]) -> str:
    return str((user or {}).get("role") or "").strip().lower()


def _is_home_staff(person: Dict[str, Any], barn_id: str) -> bool:
    from core.barn_joining import in_private_workspace
    return (not in_private_workspace(person) and resolve_barn_id(person) == barn_id
            and _role(person) in barn_scope.BARN_STAFF_ROLES)


async def _staff_rows_here(db, person: Dict[str, Any], barn_id: str) -> List[str]:
    return [r["id"] for r in await _staff_row_docs(db, person, barn_id) if r.get("id")]


async def _staff_row_docs(db, person: Dict[str, Any], barn_id: str) -> List[Dict[str, Any]]:
    # Any staff row not already ended: a suspended or pending one too, so an
    # unsuspend later cannot bring staff access back.
    return await db.account_memberships.find(
        {"user_id": person["id"], "membership_status": {"$ne": MEMBERSHIP_STATUS_ENDED}, "role": {"$in": STAFF_ROLES},
         "source": {"$ne": SOURCE_USERS_MIRROR}, **_in_barn(barn_id)}, {"_id": 0, "id": 1, "role": 1}).to_list(50)


async def _roles_here(db, person: Dict[str, Any], barn_id: str, here: str) -> set:
    """The roles the person holds in this barn: the home role for home staff,
    and their staff rows here (a co-owner or co-manager invited from elsewhere)."""
    roles = {str(r.get("role") or "").strip().lower() for r in await _staff_row_docs(db, person, barn_id)}
    if here == HOME_BARN:
        roles.add(_role(person))
    return roles


async def membership_here(db, person: Dict[str, Any], barn_id: str) -> Optional[str]:
    """``home_barn``, ``second_barn``, or None when they are not staff here."""
    if _is_home_staff(person, barn_id):
        return HOME_BARN
    return SECOND_BARN if await _staff_rows_here(db, person, barn_id) else None


async def _end_grants_here(db, uid: str, barn_id: str, actor: Dict[str, Any], now: str) -> Dict[str, int]:
    from core import barn_grants, delegation, trainer_billing_authority as billing_authority

    who = actor.get("full_name") or "Barn management"
    privileges = await db[barn_grants.COLLECTION].update_many(
        {"barn_id": barn_id, "status": {"$in": list(barn_grants._OPEN)},
         "$or": [{"grantee_user_id": uid}, {"grantor_user_id": uid, "kind": barn_grants.LESSON_COVER}]},
        {"$set": {"status": "revoked", "revoked_at": now, "revoked_by_user_id": actor.get("id"),
                  "revoked_by_name": who, "revoke_reason": ENDED_REASON}})
    billing = await db[billing_authority.GRANTS].update_many(
        {"barn_id": barn_id, "status": "active", "$or": [{"grantee_user_id": uid}, {"grantor_user_id": uid}]},
        {"$set": {"status": "revoked", "revoked_by": actor.get("id"), "revoked_at": now,
                  "revocation_reason": ENDED_REASON}, "$inc": {"version": 1}})
    delegations = await db[delegation.COLLECTION].update_many(  # FF-04-R004: offers not yet answered end too
        {"barn_id": barn_id, "status": {"$in": list(delegation.OPEN_STATUSES)},
         "$or": [{"from_user_id": uid}, {"to_user_id": uid}]},
        {"$set": {"status": "revoked", "revoked_at": now, "revoked_by_user_id": actor.get("id"),
                  "revoked_by_name": who, "revoke_reason": ENDED_REASON}})
    from core.care_review_delegation import end_for
    await end_for(db, uid, barn_id=barn_id)
    count = lambda r: int(getattr(r, "modified_count", 0) or 0)  # noqa: E731
    return {"staff_grants": count(privileges), "billing_program_grants": count(billing),
            "delegations": count(delegations)}


async def _is_last_management(db, person: Dict[str, Any], barn_id: str) -> bool:
    """Whether no other current management account would be left in the barn."""
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    roles = sorted(barn_scope.BARN_MANAGEMENT_ROLES)
    # A legacy account with no barn_id belongs to the primary barn (resolve_barn_id).
    in_barn = {"$or": [{"barn_id": barn_id}, {"barn_id": None}]} if barn_id == PRIMARY_BARN_ID else {"barn_id": barn_id}
    others = {u["id"] for u in await db.users.find(
        {**in_barn, "role": {"$in": roles}, "id": {"$ne": person["id"]},
         "workspace": {"$ne": "private"}}, PRINCIPAL_STATUS_PROJECTION).to_list(100) if principal_is_current(u)}
    for row in await db.account_memberships.find(
            {"membership_status": MEMBERSHIP_STATUS_ACTIVE, "role": {"$in": roles}, "user_id": {"$ne": person["id"]},
             "source": {"$ne": SOURCE_USERS_MIRROR}, **_in_barn(barn_id)}, {"_id": 0, "user_id": 1}).to_list(100):
        if row.get("user_id"):
            others.add(row["user_id"])
    if not others:
        return True
    current = [u for u in await db.users.find({"id": {"$in": sorted(others)}}, PRINCIPAL_STATUS_PROJECTION).to_list(100)
               if principal_is_current(u)]
    return not current


async def _unfinished(db, person: Dict[str, Any], barn_id: str) -> bool:
    """After a home move: whether any step is still to do (the mirror row still
    in the barn, a staff row, or an open grant there). Refresh tokens are not a
    sign: after the move the person signs in again, and that session is theirs."""
    from core import barn_grants, care_review_delegation, delegation, trainer_billing_authority as billing_authority
    uid = person["id"]
    if await db.account_memberships.find_one({"user_id": uid, "source": SOURCE_USERS_MIRROR, "barn_id": barn_id,
                                             "membership_status": MEMBERSHIP_STATUS_ACTIVE}, {"_id": 1}):
        return True
    if await _staff_rows_here(db, person, barn_id):
        return True
    checks = (
        (barn_grants.COLLECTION, {"status": {"$in": list(barn_grants._OPEN)},
                                  "$or": [{"grantee_user_id": uid}, {"grantor_user_id": uid, "kind": barn_grants.LESSON_COVER}]}),
        (billing_authority.GRANTS, {"status": "active", "$or": [{"grantee_user_id": uid}, {"grantor_user_id": uid}]}),
        (delegation.COLLECTION, {"status": {"$in": list(delegation.OPEN_STATUSES)},  # FF-04-R004: offers too
                                 "$or": [{"from_user_id": uid}, {"to_user_id": uid}]}),
        (care_review_delegation.COLLECTION, {"delegated": True, "$or": [{"delegate_user_id": uid}, {"set_by_user_id": uid}]}),
    )
    for collection, query in checks:
        if await db[collection].find_one({"barn_id": barn_id, **query}, {"_id": 1}):
            return True
    return False


async def resumable(db, person: Dict[str, Any], barn_id: str) -> bool:
    """Their home move landed but an end here didn't finish: a call is still owed, though they've left the staff list."""
    from core.barn_joining import in_private_workspace
    return (in_private_workspace(person) and person.get("staff_ended_from_barn_id") == barn_id
            and await _unfinished(db, person, barn_id))


async def _finish(db, person: Dict[str, Any], barn_id: str, actor: Dict[str, Any], stamp: str,
                  ended_by: Dict[str, Any]) -> Dict[str, Any]:
    """Every step after the decision, each safe to repeat, so a retry finishes
    an end that failed part way: grants, then the staff rows (last for a second
    barn, so a retry still finds the person), then a home move's mirror row and
    sessions."""
    grants = await _end_grants_here(db, person["id"], barn_id, actor, stamp)
    ids = await _staff_rows_here(db, person, barn_id)
    if ids:
        await db.account_memberships.update_many(
            {"id": {"$in": ids}, "membership_status": {"$ne": MEMBERSHIP_STATUS_ENDED}},
            {"$set": {"membership_status": MEMBERSHIP_STATUS_ENDED, "ended_at": stamp, "ended_reason": ENDED_REASON,
                      "ended_by": ended_by, "updated_at": stamp}})
    return {"grants": grants, "ended_membership_ids": ids}


async def check_barn_staff_end(db, *, person: Dict[str, Any], barn_id: str, actor: Dict[str, Any],
                               reason: Optional[str] = None) -> Dict[str, Any]:
    """Read-only: every guard ``end_barn_staff_membership`` applies, with the
    same errors, and no write. A caller that moves the person's work first
    (Facilities' offboarding) checks here before it does. Returns the stored
    account and how it would be ended: ``membership_here`` (``home_barn``,
    ``second_barn``, or None when there is nothing to end) and ``resuming``.
    ``reason`` is checked only when given."""
    if not enabled():
        raise BarnStaffEndDisabled("Ending a barn staff membership is not switched on")
    if not barn_scope.is_barn_management(actor) or resolve_barn_id(actor) != barn_id:
        raise PermissionError("Only this barn's management may end a staff membership here")
    if reason is not None and not reason.strip():
        raise ValueError("A reason is required")
    # The stored account, not the caller's copy: a request-resolved user carries
    # "primary" for a legacy row with no barn_id and an active-barn overlay.
    stored = await db.users.find_one({"id": (person or {}).get("id")}, {"_id": 0, "password_hash": 0}) if (person or {}).get("id") else None
    if not stored:
        raise LookupError("No such account")
    if stored["id"] == actor.get("id"):
        raise PermissionError("Ending your own staff membership is not done here")
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "owner_user_id": 1, "created_by": 1}) or {}
    if stored["id"] in {barn.get("owner_user_id"), barn.get("created_by")}:
        raise PermissionError("The barn's owner cannot be ended as staff")
    resuming = await resumable(db, stored, barn_id)
    here = HOME_BARN if resuming else await membership_here(db, stored, barn_id)
    if here:
        # The roles they hold in this barn decide, not their home role in another one.
        held = await _roles_here(db, stored, barn_id, here)
        if "barn_owner" in held:
            raise PermissionError("The barn's owner cannot be ended as staff")
        if not resuming and held & barn_scope.BARN_MANAGEMENT_ROLES and await _is_last_management(db, stored, barn_id):
            raise PermissionError("The barn's last management account cannot be ended")
    return {"person": stored, "membership_here": here, "resuming": resuming}


async def end_barn_staff_membership(db, *, person: Dict[str, Any], barn_id: str, actor: Dict[str, Any],
                                    reason: str, request=None, now: Optional[datetime] = None) -> Dict[str, Any]:
    reason = (reason or "").strip()
    checked = await check_barn_staff_end(db, person=person, barn_id=barn_id, actor=actor, reason=reason)
    person, here, resuming = checked["person"], checked["membership_here"], checked["resuming"]
    if not here:
        return {"outcome": NOT_A_MEMBER, "membership_here": None, "ended_membership_ids": [],
                "moved_to_private_workspace": False, "grants": {}, "sessions_ended": False}
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    ended_by = {"user_id": actor.get("id"), "role": _role(actor)}

    moved = sessions_ended = False
    if here == HOME_BARN:
        if not resuming:
            # The move comes first and only while they are still this barn's home
            # staff; everything after it is safe to repeat (``resuming``), so a
            # failure part way is finished by calling again.
            from core.barn_joining import signup_workspace_fields
            fields = {**signup_workspace_fields(person), "previous_workspace_id": barn_id,
                      "staff_ended_at": stamp, "staff_ended_from_barn_id": barn_id}  # who ended it: the audit row
            moved_row = await db.users.update_one(
                {"id": person["id"], "barn_id": person.get("barn_id"), "role": person.get("role"),
                 "workspace": {"$ne": "private"}},
                # The counter bump refuses their remembered devices at sign-in, so the list is emptied in the same
                # write (FF-03-R003 (2), the lead's 8145105059), as every other bump does: GET /auth/devices then
                # lists none.
                {"$set": {**fields, "mfa_trusted_devices": []}, "$inc": {"session_version": 1}})
            if not getattr(moved_row, "modified_count", 0):
                return {"outcome": CHANGED, "membership_here": here, "ended_membership_ids": [],
                        "moved_to_private_workspace": False, "grants": {}, "sessions_ended": False}
            person = {**person, **fields}
            moved = True
            # Straight after the move (the session_version bump already refuses
            # older access tokens); not on a resume, which would end the new session.
            from auth_security import revoke_all_user_refresh_tokens
            await revoke_all_user_refresh_tokens(db, person["id"])
            sessions_ended = True
        else:
            # A resume after a revoke that failed: only tokens issued before the
            # move's session_version bump; a sign-in since then is theirs.
            await db.refresh_tokens.update_many(
                {"user_id": person["id"], "revoked": False, "session_version": {"$lt": int(person.get("session_version") or 0)}},
                {"$set": {"revoked": True}})
        await backfill_account_memberships_from_users(db, users=[person])
    done = await _finish(db, person, barn_id, actor, stamp, ended_by)
    await audit.record(
        action="membership.staff_ended", user=actor, request=request, barn_id=barn_id,
        resource_type="user", resource_id=person["id"],
        metadata={"membership_here": here, "ended_membership_ids": done["ended_membership_ids"],
                  "moved_to_private_workspace": moved or resuming, "resumed": resuming, "grants": done["grants"],
                  "sessions_ended": sessions_ended, "reason": reason[:500]},
    )
    return {"outcome": ENDED, "membership_here": here, "ended_membership_ids": done["ended_membership_ids"],
            "moved_to_private_workspace": moved or resuming, "grants": done["grants"],
            "sessions_ended": sessions_ended}
