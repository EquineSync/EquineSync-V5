"""Standing privileges one barn member holds because another granted it
(FD-2026-10-02-43, items 6 and 8).

Three kinds, one collection (``barn_privilege_grants``):

* ``invoice_authority``: the facility's owner or manager names a staff
  member or a trainer working out of their barn as approved to void, refund,
  credit and mark paid the *facility's* invoices. A trainer always has that
  authority over their own program (the invoices they raised themselves) and
  needs no grant for it. Active when granted; management revokes it.
* ``invoice_draft_preparation``: management delegates unsent draft preparation
  only (BA-P11), without issue/send or financial correction authority.
* ``lesson_cover``: trainer A lets trainer B act on A's lessons and training
  sessions. B must accept before it counts, and either of them (or
  management) can end it at any time.

A grant is a row, never a role change: revoking it removes the power on the
next request.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

from core.access_editor_commands import update_one as access_update, final_insert, acknowledge_noop

from fastapi import HTTPException

from core import barn_scope
from core.account_memberships import (MEMBERSHIP_STATUS_SUSPENDED, PRINCIPAL_STATUS_PROJECTION, membership_status_for_user,
                                      principal_is_current)

COLLECTION = "barn_privilege_grants"
INVOICE_AUTHORITY = "invoice_authority"
LESSON_COVER = "lesson_cover"
_OPEN = ("pending", "active")
# Management holds the authority by role, so the grant is for the rest of the staff.
INVOICE_GRANTEE_ROLES = ("trainer", "groom", "working_student")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _barn(user: Dict[str, Any]) -> str:
    return user.get("barn_id") or "primary"


def _name(person: Dict[str, Any]) -> str:
    return person.get("full_name") or person.get("email") or person.get("id") or ""


async def _trainer_in_barn(db, user: Dict[str, Any], trainer_user_id: str, *, roles=("trainer",)) -> Dict[str, Any]:
    from core.barn_members import first_rows, person_is_current
    from core.tenancy import resolve_barn_id
    barn_id = _barn(user)
    trainer = await db.users.find_one(
        {"id": trainer_user_id}, {**PRINCIPAL_STATUS_PROJECTION, "barn_id": 1, "role": 1, "full_name": 1, "email": 1})
    role = (trainer or {}).get("role")
    if trainer and resolve_barn_id(trainer) != barn_id:  # at another barn the first row there decides, not the home role
        role = (await first_rows(db, barn_id, [trainer_user_id])).get(trainer_user_id, {}).get("role")
    if role not in roles:
        raise HTTPException(404, "That person was not found among this barn's staff" if len(roles) > 1 else "That trainer was not found in this barn")
    if membership_status_for_user(trainer) == MEMBERSHIP_STATUS_SUSPENDED:
        raise HTTPException(409, "That account is suspended")
    # FF-04-R014: read at commit, so a stale editor cannot hand staff
    # authority to an account that ended or lost its role after it opened.
    if not person_is_current(trainer):
        raise HTTPException(409, "That account is not active")
    return trainer


def is_own_program_invoice(user: Dict[str, Any], invoice: Dict[str, Any]) -> bool:
    """A trainer's own program: an invoice that trainer raised."""
    return bool(barn_scope.role_of(user) == "trainer" and user.get("id") and invoice
                and invoice.get("created_by_user_id") == user.get("id"))


async def has_invoice_authority(db, user: Dict[str, Any]) -> bool:
    """Authority over the facility's invoices: management by role; any other
    staff member or trainer only while the facility has named them."""
    if barn_scope.is_barn_management(user):
        return True
    if not barn_scope.is_barn_staff(user) or not user.get("id"):
        return False
    try:
        row = await db[COLLECTION].find_one(
            {"barn_id": _barn(user), "kind": INVOICE_AUTHORITY, "grantee_user_id": user["id"], "status": "active"}, {"_id": 0, "id": 1})
    except Exception:  # a store that cannot answer grants nothing
        return False
    return bool(row)


async def require_invoice_authority(db, user: Dict[str, Any], invoice: Dict[str, Any] = None) -> None:
    from core.trainer_billing_authority import hold_program_invoice
    if invoice:
        hold_program_invoice(invoice)
    if is_own_program_invoice(user, invoice):
        return
    if not await has_invoice_authority(db, user):
        raise HTTPException(403, "Financial role required")


async def cover_grantor_ids(db, user: Dict[str, Any]) -> List[str]:
    """The trainers whose lessons this trainer may act on right now."""
    if barn_scope.role_of(user) != "trainer" or not user.get("id"):
        return []
    try:
        rows = await db[COLLECTION].find(
            {"barn_id": _barn(user), "kind": LESSON_COVER, "grantee_user_id": user["id"], "status": "active"},
            {"_id": 0, "grantor_user_id": 1},
        ).to_list(200)
        grantors = sorted({r["grantor_user_id"] for r in rows if r.get("grantor_user_id")})
        # FF-04-R009 (founder decision, 25 Oct 2026): cover exists because the
        # trainer is unavailable, so a suspension keeps it working; only a
        # grantor known to have ENDED (deleted or disabled) stops it. Accounts
        # are tombstoned, never removed, so a missing row is not an end.
        # Keep this import local: test_lesson_completion_current_safety
        # extracts this function's source alone into a stub module.
        from core.account_memberships import (MEMBERSHIP_STATUS_ENDED, PRINCIPAL_STATUS_PROJECTION,
                                              membership_status_for_user)
        ended = {u["id"] for u in await db.users.find({"id": {"$in": grantors}}, PRINCIPAL_STATUS_PROJECTION)
                 .to_list(len(grantors) or 1) if membership_status_for_user(u) == MEMBERSHIP_STATUS_ENDED}
    except Exception:  # a store that cannot answer grants nothing
        return []
    return [r["grantor_user_id"] for r in rows if r.get("grantor_user_id") and r["grantor_user_id"] not in ended]


async def _create(db, user, *, kind: str, grantor: Dict[str, Any], grantee: Dict[str, Any], status: str) -> Dict[str, Any]:
    existing = await db[COLLECTION].find_one(
        {"barn_id": _barn(user), "kind": kind, "grantor_user_id": grantor["id"], "grantee_user_id": grantee["id"],
         "status": {"$in": list(_OPEN)}}, {"_id": 0})
    if existing:
        raise HTTPException(409, "This privilege is already granted or waiting to be accepted")
    now = _now()
    row = {
        "id": f"bpg_{uuid.uuid4().hex[:24]}", "barn_id": _barn(user), "kind": kind, "status": status,
        "grantor_user_id": grantor["id"], "grantor_name": _name(grantor),
        "grantee_user_id": grantee["id"], "grantee_name": _name(grantee),
        "created_by_user_id": user.get("id"), "created_at": now,
    }
    if status == "active":
        row["accepted_at"] = now
    await final_insert(db, COLLECTION, row)
    return row


async def grant_invoice_authority(db, user: Dict[str, Any], trainer_user_id: str) -> Dict[str, Any]:
    barn_scope.require_barn_management(user, "Only the facility's owner or manager grants invoice authority")
    person = await _trainer_in_barn(db, user, trainer_user_id, roles=INVOICE_GRANTEE_ROLES)
    return await _create(db, user, kind=INVOICE_AUTHORITY, grantor=user, grantee=person, status="active")


async def grant_invoice_draft_preparation(db, user, trainer_user_id):
    from core import billing_draft_preparation as draft
    await draft.require_management(db, user)
    person = await draft.current_adult(db, {**user, "id": trainer_user_id})
    if person.get("role") not in draft.GRANTEE_ROLES:
        raise HTTPException(404, "That person is not current staff in this facility")
    target = await db.users.find_one({"id": trainer_user_id}, {**PRINCIPAL_STATUS_PROJECTION, "full_name": 1})
    # FF-04-R014: the same commit-time read as _trainer_in_barn; a pending or
    # rejected role is not current staff either.
    if not principal_is_current(target):
        raise HTTPException(409, "That account is not active")
    return await _create(db, user, kind=draft.KIND, grantor=user, grantee=target, status="active")


async def offer_lesson_cover(db, user: Dict[str, Any], trainer_user_id: str) -> Dict[str, Any]:
    if barn_scope.role_of(user) != "trainer":
        raise HTTPException(403, "Only a trainer offers cover for their own lessons")
    if trainer_user_id == user.get("id"):
        raise HTTPException(422, "Choose another trainer")
    trainer = await _trainer_in_barn(db, user, trainer_user_id)
    return await _create(db, user, kind=LESSON_COVER, grantor=user, grantee=trainer, status="pending")


async def _load(db, user: Dict[str, Any], grant_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": grant_id, "barn_id": _barn(user)}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Privilege not found")
    return row


async def _set(db, grant_id: str, fields: Dict[str, Any]) -> Dict[str, Any]:
    await access_update(db, COLLECTION, {"id": grant_id}, {"$set": fields}, final_result={"id":grant_id, **fields})
    return await db[COLLECTION].find_one({"id": grant_id}, {"_id": 0})


async def respond(db, user: Dict[str, Any], grant_id: str, *, accept: bool) -> Dict[str, Any]:
    """The trainer asked to cover accepts or declines. Nobody answers for them."""
    row = await _load(db, user, grant_id)
    if row.get("kind") != LESSON_COVER or row.get("grantee_user_id") != user.get("id"):
        raise HTTPException(404, "Privilege not found")
    if row.get("status") != "pending":
        raise HTTPException(409, "This offer is no longer waiting for an answer")
    now = _now()
    return await _set(db, grant_id, {"status": "active", "accepted_at": now} if accept else {"status": "declined", "declined_at": now})


async def revoke(db, user: Dict[str, Any], grant_id: str) -> Dict[str, Any]:
    row = await _load(db, user, grant_id)
    party = user.get("id") in (row.get("grantor_user_id"), row.get("grantee_user_id"))
    if row.get("kind") == "invoice_draft_preparation":
        from core.billing_draft_preparation import require_management
        await require_management(db, user)
    if row.get("kind") in {INVOICE_AUTHORITY, "invoice_draft_preparation"}:
        allowed = barn_scope.is_barn_management(user)
    else:
        allowed = party or barn_scope.is_barn_management(user)
    if not allowed:
        raise HTTPException(404 if not party else 403, "Privilege not found" if not party else "Only the facility's owner or manager removes invoice authority")
    if row.get("status") not in _OPEN:
        raise HTTPException(409, "This privilege has already ended")
    return await _set(db, grant_id, {"status": "revoked", "revoked_at": _now(), "revoked_by_user_id": user.get("id"),
                                     "revoked_by_name": _name(user)})


async def list_for(db, user: Dict[str, Any]) -> Dict[str, Any]:
    """Management sees the barn's grants; a trainer sees the ones they are in."""
    role = barn_scope.role_of(user)
    management = barn_scope.is_barn_management(user)
    if not management and role != "trainer":
        raise HTTPException(403, "Barn management or a trainer only")
    query: Dict[str, Any] = {"barn_id": _barn(user)}
    if not management:
        query["$or"] = [{"grantor_user_id": user.get("id")}, {"grantee_user_id": user.get("id")}]
    rows = await db[COLLECTION].find(query, {"_id": 0}).sort("created_at", -1).to_list(300)
    from core.barn_members import members
    here = await members(db, _barn(user), INVOICE_GRANTEE_ROLES)
    people = await db.users.find({"id": {"$in": sorted(here)}}, {"_id": 0, "id": 1, "full_name": 1, "email": 1}).to_list(None)
    staff = [{**p, "role": here[p["id"]]} for p in people]
    trainers = [p for p in staff if p.get("role") == "trainer"]
    return {
        "invoice_draft_preparation": [r for r in rows if r.get("kind") == "invoice_draft_preparation"],
        "can_grant_invoice_draft_preparation": management,
        "invoice_authority": [r for r in rows if r.get("kind") == INVOICE_AUTHORITY],
        "lesson_cover": [r for r in rows if r.get("kind") == LESSON_COVER],
        "trainers": [{"id": t["id"], "full_name": _name(t)} for t in trainers if t.get("id") != user.get("id")],
        "staff": [{"id": t["id"], "full_name": _name(t), "role": t.get("role")} for t in staff if t.get("id") != user.get("id")],
        "can_grant_invoice_authority": management,
        "can_offer_lesson_cover": role == "trainer",
        "my_invoice_authority": await has_invoice_authority(db, user),
    }
