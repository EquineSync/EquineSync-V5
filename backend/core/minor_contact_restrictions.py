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
workaround. Non-conversational system notices and the guardian's own
messages are unaffected. Emergency communication (canon §31) is not built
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
from core.minor_safety import GUARDIAN_LINK_ACTIVE, GUARDIAN_LINK_COLLECTION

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


async def create_restriction(db, *, guardian_user: Dict[str, Any], student_profile_id: str, scope: str,
                             adult_user_id: Optional[str] = None, reason: Optional[str] = None,
                             new_id, request=None) -> Dict[str, Any]:
    gid = str(guardian_user.get("id") or "")
    if not await is_active_guardian_of(db, gid, student_profile_id):
        raise HTTPException(403, "Only an active guardian of this student may record a contact restriction.")
    student = await _find_one(db[STUDENT_PROFILE_COLLECTION], {"id": str(student_profile_id)})
    if not student:
        raise HTTPException(404, "Student profile not found.")
    if scope not in SCOPES:
        raise HTTPException(422, "scope must be adult or organization.")
    if scope == SCOPE_ADULT:
        if not adult_user_id:
            raise HTTPException(422, "adult_user_id is required for an adult-scope restriction.")
        if str(adult_user_id) == gid:
            raise HTTPException(422, "A guardian cannot restrict themselves.")
        adult = await _find_one(db.users, {"id": str(adult_user_id)}, {"_id": 0, "id": 1})
        if not adult:
            raise HTTPException(404, "Adult user not found.")
        duplicate = await _find_one(db[COLLECTION], {
            "student_profile_id": str(student_profile_id), "scope": SCOPE_ADULT,
            "adult_user_id": str(adult_user_id), "status": STATUS_ACTIVE})
    else:
        adult_user_id = None
        duplicate = await _find_one(db[COLLECTION], {
            "student_profile_id": str(student_profile_id), "scope": SCOPE_ORGANIZATION, "status": STATUS_ACTIVE})
    if duplicate:
        return await acknowledge_noop(db, COLLECTION, duplicate)
    row = {
        "id": new_id(),
        "student_profile_id": str(student_profile_id),
        "guardian_user_id": gid,
        "scope": scope,
        "adult_user_id": str(adult_user_id) if adult_user_id else None,
        "barn_id": student.get("barn_id"),
        "reason": (reason or "").strip() or None,
        "status": STATUS_ACTIVE,
        "created_at": _now(),
        "withdrawn_at": None,
        "withdrawn_by": None,
    }
    await final_insert(db, COLLECTION, row)
    await audit.record(
        action="minor_contact_restriction.created", user=guardian_user, request=request,
        resource_type="minor_contact_restriction", resource_id=row["id"],
        metadata={"student_profile_id": row["student_profile_id"], "scope": scope,
                  "adult_user_id": row["adult_user_id"], "barn_id": row["barn_id"]},
    )
    return row


async def withdraw_restriction(db, *, guardian_user: Dict[str, Any], restriction_id: str,
                               request=None) -> Dict[str, Any]:
    row = await _find_one(db[COLLECTION], {"id": str(restriction_id)})
    if not row:
        raise HTTPException(404, "Restriction not found.")
    gid = str(guardian_user.get("id") or "")
    if not await is_active_guardian_of(db, gid, row["student_profile_id"]):
        raise HTTPException(403, "Only an active guardian of this student may withdraw a contact restriction.")
    if row.get("status") == STATUS_WITHDRAWN:
        return await acknowledge_noop(db, COLLECTION, row)
    update = {"status": STATUS_WITHDRAWN, "withdrawn_at": _now(), "withdrawn_by": gid}
    await access_update(db, COLLECTION, {"id": row["id"]}, {"$set": update}, final_result={**row,**update})
    row.update(update)
    await audit.record(
        action="minor_contact_restriction.withdrawn", user=guardian_user, request=request,
        resource_type="minor_contact_restriction", resource_id=row["id"],
        metadata={"student_profile_id": row["student_profile_id"], "scope": row.get("scope"),
                  "adult_user_id": row.get("adult_user_id"), "barn_id": row.get("barn_id")},
    )
    return row


async def list_for_guardian(db, guardian_user: Dict[str, Any]) -> List[Dict[str, Any]]:
    gid = str(guardian_user.get("id") or "")
    student_ids = {str(l.get("student_profile_id")) for l in await active_guardian_links_for(db, gid)}
    rows = await _rows(db[COLLECTION], {"guardian_user_id": gid})
    rows = [r for r in rows if r.get("student_profile_id") in student_ids or r.get("guardian_user_id") == gid]
    return [public_view(r, include_reason=True) for r in sorted(rows, key=lambda r: r.get("created_at") or "", reverse=True)]


async def list_for_admin(db, admin_user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Existence only, for the barn the admin runs; never the reason."""
    barn_id = admin_user.get("barn_id") or "primary"
    rows = await _rows(db[COLLECTION], {"barn_id": barn_id})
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
    ``organization`` for the sender's barn. The guardian's own messages and a
    minor sender are exempt. Never raises; the callers decide what refusal
    looks like on their path."""
    sender_id = str(actor_user.get("id") or "")
    minors = [r for r in resolved if r.get("student_profile_id") and str(r.get("user_id")) != sender_id]
    if not minors:
        return []
    if (actor_user.get("minor_status") or "").strip().lower() in ADULT_MINOR_STATUSES_EXEMPT:
        return []
    restrictions = await active_for_students(db, [m["student_profile_id"] for m in minors])
    if not restrictions:
        return []
    guarded = {str(l.get("student_profile_id")) for l in await active_guardian_links_for(db, sender_id)}
    sender_barn = actor_user.get("barn_id") or "primary"
    hits: List[Dict[str, Any]] = []
    for rule in restrictions:
        if rule["student_profile_id"] in guarded:
            continue
        if rule.get("scope") == SCOPE_ADULT and str(rule.get("adult_user_id")) == sender_id:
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
