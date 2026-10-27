"""Client-wide broadcast audiences: review before anything is sent.

FF-28-R004 (client-wide audience review) and FF-28-R005 (reusable named and
dynamic audiences), dormant behind ``COMMS_FEATURES=broadcasts``. Nothing here
delivers a message: FD-2026-09-09-15 holds Group Messaging as "logged locally
and held" until a delivery provider is proven, and whether a broadcast may be
delivered in-app is a founder question (asked 27 Oct 2026).

Who may address clients, and which clients:

* barn owners, managers and admins: every current client of their barn;
* trainers: only their own program's clients, i.e. the owners of horses they
  train and the riders they teach;
* grooms and working students have no program, so no client audience
  (fail-closed until the founder says otherwise).

A client is a current facility member whose role is horse owner, parent or
rider, whose account is current. Identity search never grants reach: named
people outside the sender's eligible set are reported as not eligible and left
out, never added.

Before every send (and on every review) the audience is recomputed from the
saved criteria. A saved definition is private to its sender and is never a peer
group: recipients never see each other, and only the sender sees the list. The
existing minor rules apply to the recomputed list exactly as they do to Group
Messaging custom audiences (FD-2026-09-09-16): a 13 to 17 client keeps their
place and their guardians are added, an under-13 or unknown-age client is
replaced by their guardians, and a minor whose guardian has recorded a
stop-contact request against this sender or barn (FD-2026-09-20-02) is held out
of the audience rather than refusing everyone.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List

from fastapi import HTTPException

from core import barn_scope
from core import minor_communication as minors
from core import minor_contact_restrictions as restrictions
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
from core.communication_commands import require_active
from core.horse_documents import owner_user_ids
from core.tenancy import resolve_barn_id

COLLECTION = "broadcast_audiences"
CLIENT_ROLES = frozenset({"horse_owner", "parent", "rider"})
KIND_FACILITY_CLIENTS = "facility_clients"
KIND_PROGRAM_CLIENTS = "program_clients"
KIND_NAMED = "named"
KINDS = (KIND_FACILITY_CLIENTS, KIND_PROGRAM_CLIENTS, KIND_NAMED)
# Only in-app is offered; email and SMS stay held (FD-2026-09-09-15, FD-2026-09-20-03).
CHANNELS = ("in_app",)
HELD_CHANNELS = ("email", "sms")
MAX_NAMED = 500
MAX_NAME = 120
UNAVAILABLE = "This audience is unavailable."


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ids(values: Iterable[Any]) -> List[str]:
    return sorted({str(value) for value in values or [] if value})


def sender_scope(user: Dict[str, Any]) -> str:
    """"facility", "program", or "" (no client audience)."""
    role = barn_scope.role_of(user)
    if role in barn_scope.BARN_MANAGEMENT_ROLES:
        return "facility"
    if role == "trainer":
        return "program"
    return ""


async def require_sender(db, user: Dict[str, Any]) -> str:
    """The sender's barn, once they are a current staff member of it with a client audience."""
    require_active(user)
    barn_scope.require_barn_staff(user, UNAVAILABLE)
    if not sender_scope(user):
        raise HTTPException(403, "Your role has no client audience.")
    barn_id = resolve_barn_id(user)
    rows = await db.account_memberships.find({
        "user_id": user.get("id"), "account_type": "facility",
        "$or": [{"barn_id": barn_id}, {"account_id": barn_id}],
        "membership_status": "active", "role": barn_scope.role_of(user),
    }, {"_id": 0, "role_status": 1}).to_list(10)
    if not any(str(r.get("role_status") or "active").lower() == "active" for r in rows):
        raise HTTPException(403, UNAVAILABLE)
    return barn_id


async def _facility_clients(db, barn_id: str) -> List[str]:
    rows = await db.account_memberships.find({
        "account_type": "facility", "$or": [{"barn_id": barn_id}, {"account_id": barn_id}],
        "membership_status": "active", "role": {"$in": sorted(CLIENT_ROLES)},
    }, {"_id": 0, "user_id": 1, "role_status": 1}).to_list(5000)
    return _ids(r.get("user_id") for r in rows if str(r.get("role_status") or "active").lower() == "active")


async def _program_clients(db, user: Dict[str, Any], barn_id: str) -> List[str]:
    trainer = user.get("id")
    horses = await db.horses.find(
        {"barn_id": barn_id, "$or": [{"trainer_id": trainer}, {"trainer_user_id": trainer}]},
        {"_id": 0}).to_list(2000)
    owners = [uid for horse in horses for uid in owner_user_ids(horse)]
    lessons = await db.lessons.find(
        {"barn_id": barn_id, "trainer_id": trainer, "cancelled": {"$ne": True}, "status": {"$ne": "cancelled"}},
        {"_id": 0, "rider_id": 1}).to_list(5000)
    rider_ids = _ids(lesson.get("rider_id") for lesson in lessons)
    # A lesson names a rider record; the rider's account, where one exists, is
    # the client. The link fields are the ones minor_communication reads.
    riders = await db.riders.find({"id": {"$in": rider_ids}}, {"_id": 0}).to_list(5000)
    rider_users = [*rider_ids, *(r.get(field) for r in riders for field in minors._RIDER_USER_FIELDS)]
    # Only people who are also current clients of this barn are reachable.
    clients = set(await _facility_clients(db, barn_id))
    return _ids(uid for uid in [*owners, *rider_users] if uid in clients)


async def eligible_clients(db, user: Dict[str, Any], barn_id: str) -> List[str]:
    """Every client this sender may currently address, recomputed now."""
    if sender_scope(user) == "facility":
        candidates = await _facility_clients(db, barn_id)
    else:
        candidates = await _program_clients(db, user, barn_id)
    candidates = [uid for uid in candidates if uid != user.get("id")]
    if not candidates:
        return []
    rows = await db.users.find({"id": {"$in": candidates}}, PRINCIPAL_STATUS_PROJECTION).to_list(len(candidates))
    current = {row["id"] for row in rows if principal_is_current(row)}
    return [uid for uid in candidates if uid in current]


def normalize_criteria(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise HTTPException(422, "Choose an audience.")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise HTTPException(422, f"Audience kind must be one of: {', '.join(KINDS)}")
    if kind != KIND_NAMED:
        if set(raw) - {"kind"}:
            raise HTTPException(422, "This audience kind takes no other fields.")
        return {"kind": kind}
    named = raw.get("user_ids")
    if not isinstance(named, list) or not named or len(named) > MAX_NAMED or not all(
            isinstance(v, str) and 0 < len(v) <= 128 for v in named):
        raise HTTPException(422, f"Name between 1 and {MAX_NAMED} people.")
    if set(raw) - {"kind", "user_ids"}:
        raise HTTPException(422, "A named audience takes only user_ids.")
    return {"kind": KIND_NAMED, "user_ids": _ids(named)}


def review_token(*, barn_id: str, sender_id: str, criteria: Dict[str, Any], recipient_ids: List[str]) -> str:
    """Binds a review to exactly this sender, barn, criteria and recomputed list."""
    raw = json.dumps({"barn": barn_id, "sender": sender_id, "criteria": criteria, "recipients": recipient_ids},
                     sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def compute(db, user: Dict[str, Any], barn_id: str, criteria: Any) -> Dict[str, Any]:
    """Recompute the audience for these criteria now. Never writes."""
    criteria = normalize_criteria(criteria)
    if criteria["kind"] == KIND_FACILITY_CLIENTS and sender_scope(user) != "facility":
        raise HTTPException(403, "Only barn management can address every client of the barn.")
    eligible = await eligible_clients(db, user, barn_id)
    if criteria["kind"] == KIND_NAMED:
        allowed = set(eligible)
        chosen = [uid for uid in criteria["user_ids"] if uid in allowed]
        not_eligible = [uid for uid in criteria["user_ids"] if uid not in allowed]
    else:
        chosen, not_eligible = list(eligible), []
    resolved = await minors.resolve_minor_recipients(db, barn_id=barn_id, user_ids=chosen)
    violations = await restrictions.find_violations(db, actor_user=user, resolved=resolved)
    restricted_students = {str(v.get("student_profile_id")) for v in violations}
    restricted_ids = {str(r.get("user_id")) for r in resolved
                      if str(r.get("student_profile_id")) in restricted_students}
    chosen = [uid for uid in chosen if uid not in restricted_ids]
    allowed_resolved = [r for r in resolved if str(r.get("user_id")) not in restricted_ids]
    recipients, policy = minors.apply_recipient_list_rules(chosen, allowed_resolved)
    recipients = sorted(set(recipients))
    names = {row["id"]: row.get("full_name") or "" for row in await db.users.find(
        {"id": {"$in": recipients}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(len(recipients) or 1)}
    return {
        "criteria": criteria,
        "count": len(recipients),
        "recipients": [{"user_id": uid, "name": names.get(uid, "")} for uid in recipients],
        "not_eligible_user_ids": not_eligible,
        "minor_rule": {"held": len(policy.get("held_from_user_ids") or []),
                       "guardian_copies": len(policy.get("guardian_copies_added") or [])},
        "held_by_guardian_restriction": len(restricted_ids),
        "channels": list(CHANNELS),
        "held_channels": list(HELD_CHANNELS),
        "delivery": "not_sent",
        "recipients_visible_to_each_other": False,
        "computed_at": _now(),
        "review_token": review_token(barn_id=barn_id, sender_id=str(user.get("id")), criteria=criteria,
                                     recipient_ids=recipients),
    }


def _public(row: Dict[str, Any]) -> Dict[str, Any]:
    return {key: row.get(key) for key in ("id", "name", "criteria", "reviewed_count", "reviewed_at",
                                          "created_at", "updated_at")}


async def _own(db, user: Dict[str, Any], barn_id: str, audience_id: str) -> Dict[str, Any]:
    row = await db[COLLECTION].find_one({"id": audience_id, "barn_id": barn_id, "owner_user_id": user.get("id"),
                                         "archived_at": {"$exists": False}}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Audience not found")
    return row


def _clean_name(name: Any) -> str:
    text = name.strip() if isinstance(name, str) else ""
    if not text or len(text) > MAX_NAME:
        raise HTTPException(422, f"Name the audience (1 to {MAX_NAME} characters).")
    return text


def _changed(result: Dict[str, Any]) -> HTTPException:
    return HTTPException(409, {"code": "audience_changed", "message": "The audience changed. Review it again.",
                               "review": result})


async def save(db, user: Dict[str, Any], barn_id: str, *, name: Any, criteria: Any,
               reviewed_token: str) -> Dict[str, Any]:
    """Save a definition once its current audience has been reviewed."""
    name = _clean_name(name)
    result = await compute(db, user, barn_id, criteria)
    if reviewed_token != result["review_token"]:
        raise _changed(result)
    now = _now()
    row = {"id": f"aud_{uuid.uuid4().hex[:24]}", "barn_id": barn_id, "owner_user_id": user.get("id"),
           "name": name, "criteria": result["criteria"],
           "reviewed_member_ids": [r["user_id"] for r in result["recipients"]],
           "reviewed_count": result["count"], "reviewed_at": now, "created_at": now, "updated_at": now}
    await db[COLLECTION].insert_one(dict(row))
    return _public(row)


async def list_own(db, user: Dict[str, Any], barn_id: str) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"barn_id": barn_id, "owner_user_id": user.get("id"),
                                      "archived_at": {"$exists": False}},
                                     {"_id": 0}).sort("updated_at", -1).to_list(200)
    return [_public(row) for row in rows]


async def review(db, user: Dict[str, Any], barn_id: str, audience_id: str) -> Dict[str, Any]:
    """Recompute a saved audience and show what changed since it was last reviewed."""
    row = await _own(db, user, barn_id, audience_id)
    result = await compute(db, user, barn_id, row["criteria"])
    before = set(row.get("reviewed_member_ids") or [])
    now_ids = {r["user_id"] for r in result["recipients"]}
    added, removed = sorted(now_ids - before), sorted(before - now_ids)
    return {**result, "audience": _public(row), "added_user_ids": added, "removed_user_ids": removed,
            "review_required": bool(added or removed)}


async def confirm_review(db, user: Dict[str, Any], barn_id: str, audience_id: str,
                         reviewed_token: str) -> Dict[str, Any]:
    """Accept the recomputed set as the reviewed audience (compare-and-set)."""
    row = await _own(db, user, barn_id, audience_id)
    result = await compute(db, user, barn_id, row["criteria"])
    if reviewed_token != result["review_token"]:
        raise _changed(result)
    now = _now()
    update = {"reviewed_member_ids": [r["user_id"] for r in result["recipients"]],
              "reviewed_count": result["count"], "reviewed_at": now, "updated_at": now}
    written = await db[COLLECTION].update_one({"id": row["id"], "updated_at": row["updated_at"]}, {"$set": update})
    if getattr(written, "matched_count", 0) != 1:
        raise HTTPException(409, {"code": "audience_changed", "message": "The audience changed. Review it again."})
    return _public({**row, **update})


async def archive(db, user: Dict[str, Any], barn_id: str, audience_id: str) -> Dict[str, Any]:
    row = await _own(db, user, barn_id, audience_id)
    now = _now()
    await db[COLLECTION].update_one({"id": row["id"]}, {"$set": {"archived_at": now, "updated_at": now}})
    return {"id": row["id"], "archived_at": now}
