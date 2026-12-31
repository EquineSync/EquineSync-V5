"""core/minor_contact_restrictions.py — a guardian's request that a named
adult, or the barn as a whole, not contact their minor electronically
(FD-2026-09-20-02, Requirement A of the minor-communication directive;
Safeguarding V1.2 canon §§23 to 32, FD-MSP06 as modified).

The row is the written request. Only an active guardian of the student may
create or withdraw one; Barn Admins and EquineSync Admins may read that a
restriction exists, never the reason, and never create or withdraw. The
platform enforces it on every guarded channel until the guardian withdraws
it: a message whose sender is the restricted adult (or any adult in a
restricted barn) and whose recipients include the minor is refused before
the minor recipient rule runs, so guardian copying can never become a
workaround. Non-conversational system notices are unaffected, and a
guardian's own messages are exempt from barn-wide restrictions but not from
one that names them (a co-guardian named by the other guardian). Emergency communication (canon §31) is not built
in pilot; the refusal text says to reach the guardian or Barn Admin
off-platform. Rows are never deleted; withdrawal is a state change, and the
retention job treats the collection as safeguarding evidence.
"""
from __future__ import annotations
from core.access_editor_commands import update_one as access_update, final_insert, acknowledge_noop

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException

from core import audit
from core.minor_safety import GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION, normalize_minor_status

COLLECTION = "minor_contact_restrictions"
SCOPE_ADULT = "adult"
SCOPE_ORGANIZATION = "organization"
SCOPES = (SCOPE_ADULT, SCOPE_ORGANIZATION)
STATUS_ACTIVE = "active"
STATUS_WITHDRAWN = "withdrawn"
REASON_CODE = "guardian_contact_restriction"
REFUSAL_MESSAGE = (
    "A guardian has asked that this minor not be contacted electronically. "
    "The message was not sent. If this is an emergency, contact the guardian or the Barn Admin off-platform."
)
STUDENT_PROFILE_COLLECTION = "student_profiles"
ADMIN_READ_ROLES = {"admin", "barn_owner", "barn_manager"}
ADULT_MINOR_STATUSES_EXEMPT = {"minor_13_to_17", "under_13"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _find_one(coll, filt, projection=None):
    if coll is None:
        return None
    row = await coll.find_one(filt, projection or {"_id": 0})
    return dict(row) if row else None


async def _rows(coll, filt, limit=500):
    if coll is None:
        return []
    return [dict(r) for r in await coll.find(filt, {"_id": 0}).to_list(limit)]


async def active_guardian_links_for(db, guardian_user_id: str) -> List[Dict[str, Any]]:
    links = await _rows(db[GUARDIAN_LINK_COLLECTION], {"guardian_user_id": guardian_user_id})
    return [l for l in links if (l.get("status") or "").strip().lower() == GUARDIAN_LINK_ACTIVE]


async def is_active_guardian_of(db, guardian_user_id: str, student_profile_id: str) -> bool:
    return any(str(l.get("student_profile_id")) == str(student_profile_id)
               for l in await active_guardian_links_for(db, guardian_user_id))


def public_view(row: Dict[str, Any], *, include_reason: bool) -> Dict[str, Any]:
    """What a caller may see. The reason text is the guardian's alone."""
    out = {k: row.get(k) for k in (
        "id", "student_profile_id", "guardian_user_id", "scope", "adult_user_id", "barn_id",
        "status", "created_at", "withdrawn_at", "withdrawn_by")}
    if include_reason:
        out["reason"] = row.get("reason")
    return out


async def _fence_current_guardian(store, guardian_id, student_id):
    from core.student_contact_authority import fence
    links = await store[GUARDIAN_LINK_COLLECTION].find({
        "guardian_user_id": guardian_id, "student_profile_id": str(student_id), "status": GUARDIAN_LINK_ACTIVE,
    }).to_list(501)
    if not links:
        raise HTTPException(403, "Only an active guardian of this student may change a contact restriction.")
    if len(links) > 500:
        raise HTTPException(409, "The current guardian source needs review before this change can be made.")
    for link in links:
        await fence(store, GUARDIAN_LINK_COLLECTION, link)


async def create_restriction(db, *, guardian_user: Dict[str, Any], student_profile_id: str, scope: str,
                             adult_user_id: Optional[str] = None, reason: Optional[str] = None,
                             new_id, request=None) -> Dict[str, Any]:
    from core.student_contact_authority import mutate
    gid = str(guardian_user.get("id") or "")
    if not await is_active_guardian_of(db, gid, student_profile_id):
        raise HTTPException(403, "Only an active guardian of this student may record a contact restriction.")
    student = await _find_one(db[STUDENT_PROFILE_COLLECTION], {"id": str(student_profile_id)})
    if not student:
        raise HTTPException(404, "Student profile not found.")
    identity, stamp = new_id(), _now()

    async def apply(store, current_student):
        await _fence_current_guardian(store, gid, student_profile_id)
        if scope not in SCOPES:
            raise HTTPException(422, "scope must be adult or organization.")
        target = str(adult_user_id) if adult_user_id else None
        if scope == SCOPE_ADULT:
            if not target:
                raise HTTPException(422, "adult_user_id is required for an adult-scope restriction.")
            if target == gid:
                raise HTTPException(422, "A guardian cannot restrict themselves.")
            if not await _find_one(store.users, {"id": target}, {"_id": 0, "id": 1}):
                raise HTTPException(404, "Adult user not found.")
        else:
            target = None
        query = {"student_profile_id": str(student_profile_id), "scope": scope, "status": STATUS_ACTIVE}
        if scope == SCOPE_ADULT:
            query["adult_user_id"] = target
        duplicate = await _find_one(store[COLLECTION], query)
        if duplicate:
            return await acknowledge_noop(store, COLLECTION, duplicate), False
        row = {
            "id": identity, "student_profile_id": str(student_profile_id), "guardian_user_id": gid,
            "scope": scope, "adult_user_id": target, "barn_id": current_student.get("barn_id"),
            "reason": (reason or "").strip() or None, "status": STATUS_ACTIVE, "created_at": stamp,
            "withdrawn_at": None, "withdrawn_by": None,
        }
        await final_insert(store, COLLECTION, row)
        return row, True

    row, created = await mutate(db, actor=guardian_user, barn_id=student.get("barn_id"),
        student_id=str(student_profile_id), apply=apply, project_result=lambda result: result[0], actor_scope='guardian')
    if created:
        await audit.record(action="minor_contact_restriction.created", user=guardian_user, request=request,
            resource_type="minor_contact_restriction", resource_id=row["id"],
            metadata={"student_profile_id": row["student_profile_id"], "scope": scope,
                      "adult_user_id": row["adult_user_id"], "barn_id": row["barn_id"]})
    return row


async def withdraw_restriction(db, *, guardian_user: Dict[str, Any], restriction_id: str,
                               request=None) -> Dict[str, Any]:
    from core.student_contact_authority import mutate
    existing = await _find_one(db[COLLECTION], {"id": str(restriction_id)})
    if not existing:
        raise HTTPException(404, "Restriction not found.")
    gid, stamp = str(guardian_user.get("id") or ""), _now()
    if not await is_active_guardian_of(db, gid, existing["student_profile_id"]):
        raise HTTPException(403, "Only an active guardian of this student may withdraw a contact restriction.")

    async def apply(store, student):
        row = await _find_one(store[COLLECTION], {"id": str(restriction_id), "student_profile_id": student["id"]})
        if not row:
            raise HTTPException(404, "Restriction not found.")
        if str(row.get("adult_user_id") or "") == gid:
            # A co-guardian named by a restriction cannot lift it themselves.
            raise HTTPException(403, "A restriction that names you can only be withdrawn by another guardian.")
        await _fence_current_guardian(store, gid, row["student_profile_id"])
        if row.get("status") == STATUS_WITHDRAWN:
            return await acknowledge_noop(store, COLLECTION, row), False
        update = {"status": STATUS_WITHDRAWN, "withdrawn_at": stamp, "withdrawn_by": gid}
        await access_update(store, COLLECTION, {"id": str(restriction_id)}, {"$set": update}, final_result={**row, **update})
        return {**row, **update}, True

    row, changed = await mutate(db, actor=guardian_user, barn_id=existing.get("barn_id"),
        student_id=existing["student_profile_id"], apply=apply, project_result=lambda result: result[0], actor_scope='guardian')
    if changed:
        await audit.record(action="minor_contact_restriction.withdrawn", user=guardian_user, request=request,
            resource_type="minor_contact_restriction", resource_id=row["id"],
            metadata={"student_profile_id": row["student_profile_id"], "scope": row.get("scope"),
                      "adult_user_id": row.get("adult_user_id"), "barn_id": row.get("barn_id")})
    return row


async def list_for_guardian(db, guardian_user: Dict[str, Any]) -> List[Dict[str, Any]]:
    gid = str(guardian_user.get("id") or "")
    student_ids = {str(l.get("student_profile_id")) for l in await active_guardian_links_for(db, gid)}
    rows = await _rows(db[COLLECTION], {"guardian_user_id": gid})
    rows = [r for r in rows if r.get("student_profile_id") in student_ids or r.get("guardian_user_id") == gid]
    return [public_view(r, include_reason=True) for r in sorted(rows, key=lambda r: r.get("created_at") or "", reverse=True)]


async def list_for_admin(db, admin_user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Existence only, for the barn the admin runs; never the reason. A person withheld from a student doesn't see the
    rows naming that student (core/student_reach.py)."""
    from core import student_reach
    barn_id = admin_user.get("barn_id") or "primary"
    withheld = await student_reach.withheld_from(db, user_id=admin_user.get("id"), unread=student_reach.RIDER_UNREAD)
    rows = await _rows(db[COLLECTION], student_reach.fenced(
        {"barn_id": barn_id}, student_reach.subject_clause(withheld, rider_field=None)))
    return [public_view(r, include_reason=False) for r in sorted(rows, key=lambda r: r.get("created_at") or "", reverse=True)]


async def active_for_students(db, student_profile_ids: Iterable[Any]) -> List[Dict[str, Any]]:
    ids = sorted({str(s) for s in student_profile_ids if s})
    if not ids:
        return []
    return await _rows(db[COLLECTION], {"student_profile_id": {"$in": ids}, "status": STATUS_ACTIVE})


async def find_violations(db, *, actor_user: Dict[str, Any], resolved: Iterable[Dict[str, Any]]
                          ) -> List[Dict[str, Any]]:
    """The active restrictions this sender would breach by reaching these
    resolved minors: scope ``adult`` naming the sender, or scope
    ``organization`` for the sender's barn. A guardian's own messages are exempt
    from barn-wide restrictions, but not from one that names them; a minor
    sender is exempt. Never raises; the callers decide what refusal
    looks like on their path."""
    sender_id = str(actor_user.get("id") or "")
    minors = [r for r in resolved if r.get("student_profile_id") and str(r.get("user_id")) != sender_id]
    if not minors:
        return []
    # A band that isn't text reads as unknown (#1587 PR 2), so that sender isn't exempt as a minor.
    if normalize_minor_status(actor_user.get("minor_status")) in ADULT_MINOR_STATUSES_EXEMPT:
        return []
    restrictions = await active_for_students(db, [m["student_profile_id"] for m in minors])
    if not restrictions:
        return []
    guarded = {str(l.get("student_profile_id")) for l in await active_guardian_links_for(db, sender_id)}
    sender_barn = actor_user.get("barn_id") or "primary"
    hits: List[Dict[str, Any]] = []
    for rule in restrictions:
        named = rule.get("scope") == SCOPE_ADULT and str(rule.get("adult_user_id")) == sender_id
        # A restriction that names this sender binds them even when they are also a
        # guardian of the student (another guardian recorded it). The family exemption
        # covers barn-wide restrictions only.
        if named and str(rule.get("guardian_user_id") or "") != sender_id:
            hits.append(rule)
            continue
        if rule["student_profile_id"] in guarded:
            continue
        if named:
            hits.append(rule)
        elif rule.get("scope") == SCOPE_ORGANIZATION and (rule.get("barn_id") or "primary") == sender_barn:
            hits.append(rule)
    return hits


async def enforce_for_sender(db, *, actor_user: Dict[str, Any], resolved: Iterable[Dict[str, Any]],
                             request=None) -> None:
    """Refuse the write when the sender is a restricted adult (or any adult
    in a restricted barn) and a resolved recipient is the restricted minor.
    Runs before the minor recipient rule."""
    hits = await find_violations(db, actor_user=actor_user, resolved=list(resolved))
    if not hits:
        return
    rule = hits[0]
    sid = rule["student_profile_id"]
    await audit.record(
        action="minor_communication.blocked", user=actor_user, request=request,
        resource_type="student_profile", resource_id=sid, outcome="denied", status_code=403,
        metadata={"reason": REASON_CODE, "student_profile_id": sid, "scope": rule.get("scope"),
                  "restriction_id": rule.get("id"), "actor_user_id": str(actor_user.get("id") or "")},
    )
    raise HTTPException(status_code=403, detail={"code": REASON_CODE, "message": REFUSAL_MESSAGE,
                                                 "student_profile_id": sid, "scope": rule.get("scope")})
