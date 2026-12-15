"""Client-wide broadcast audiences: review before anything is sent.

FF-28-R004 (client-wide audience review) and FF-28-R005 (reusable named and
dynamic audiences), dormant behind ``COMMS_FEATURES=broadcasts``. Nothing here
delivers a message; core/broadcasts.py sends. Founder row B37 (27 Oct 2026),
"In-app now; email+SMS after proofs": a broadcast is delivered in-app at once
when the switch is on; email and SMS each stay held until that channel's own
staging proof and switch value.

Who may address clients, and which clients (founder, 27 Oct 2026, row B36
"Managers + own trainers"):

* barn owners, managers and admins: every current client of their barn;
* trainers: only their own program's clients, i.e. the owners of horses they
  currently train and the riders of their live (not cancelled or deleted)
  lessons;
* grooms and working students have no client audience (they can still message
  staff through the ordinary composer).

A client is someone with an active membership row placed at the barn as horse
owner, parent or rider, whose account is current. A row that moved to another
barn doesn't count, even with a stale account_id (F-30-10), and a closed account
or a suspended role is out. It stays a row rule on purpose (4 Nov 2026): home
clients are reached through their mirror row, and a trainer who also owns a horse
here is a client of the barn, so core/barn_members.py alone would be wrong here
in both directions. Leasees hold the same roles
(``leasee_grants.LESSEE_ROLES``), so they are clients of the barn too. Identity search never grants reach: named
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
of the audience rather than refusing everyone. A minor who would receive it
with no current guardian (13 to 17 with every guardian ended or withheld) is
held too: nothing goes to a minor alone (canon section 27).

An audience is bounded: a barn or program larger than ``MAX_CANDIDATES``
clients, or a source read that reaches its row cap, is refused rather than
reviewed on a partial list.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import HTTPException

from core import barn_scope
from core import minor_communication as minors
from core import minor_contact_restrictions as restrictions
from core.barn_members import placed_at
from core.communication_commands import require_active
from core.horse_documents import owner_user_ids
from core.tenancy import resolve_barn_id

COLLECTION = "broadcast_audiences"
CLIENT_ROLES = frozenset({"horse_owner", "parent", "rider"})
KIND_FACILITY_CLIENTS = "facility_clients"
KIND_PROGRAM_CLIENTS = "program_clients"
KIND_NAMED = "named"
KINDS = (KIND_FACILITY_CLIENTS, KIND_PROGRAM_CLIENTS, KIND_NAMED)
# In-app now; email and SMS stay held until each channel's staging proof (founder row B37).
CHANNELS = ("in_app",)
HELD_CHANNELS = ("email", "sms")
MAX_NAMED = 500
MAX_NAME = 120
MAX_CANDIDATES = 1000
MAX_SAVED = 100
# The fields that link a rider record to an account (as minor_communication reads them).
RIDER_USER_FIELDS = ("user_id", "rider_user_id", "minor_user_id", "student_user_id")
SOURCE_CAP = 5000
# Missing, null or empty: the same "not deleted" form message_recipients uses.
LIVE = {"deleted_at": {"$in": [None, ""]}, "archived_at": {"$in": [None, ""]}}
UNAVAILABLE = "This audience is unavailable."


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _ids(values: Iterable[Any]) -> List[str]:
    return sorted({str(value) for value in values or [] if value})


def _too_large() -> HTTPException:
    return HTTPException(422, {"code": "audience_too_large",
                               "message": "This audience is too large to review. Narrow it with named people."})


async def _bounded(cursor) -> List[Dict[str, Any]]:
    rows = await cursor.to_list(SOURCE_CAP + 1)
    if len(rows) > SOURCE_CAP:
        raise _too_large()
    return rows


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
        "user_id": user.get("id"), "account_type": "facility", **placed_at(barn_id),
        "membership_status": "active", "role": barn_scope.role_of(user),
    }, {"_id": 0, "role_status": 1}).to_list(10)
    if not any(str(r.get("role_status") or "active").lower() == "active" for r in rows):
        raise HTTPException(403, UNAVAILABLE)
    return barn_id


async def _row_holders(db, barn_id: str, roles: Iterable[str], only: Optional[List[str]] = None) -> List[str]:
    query = {"account_type": "facility", "membership_status": "active", "role": {"$in": sorted(roles)}, **placed_at(barn_id)}
    if only is not None:
        query["user_id"] = {"$in": list(only)}
    rows = await _bounded(db.account_memberships.find(query, {"_id": 0, "user_id": 1, "role_status": 1}))
    return _ids(r.get("user_id") for r in rows if str(r.get("role_status") or "active").lower() == "active")


async def _facility_clients(db, barn_id: str, only: Optional[List[str]] = None) -> List[str]:
    """Current clients of the barn; with ``only``, just which of those ids are."""
    from core.barn_members import PERSON_PROJECTION, person_is_current  # call time: harnesses stub other core modules
    held = await _row_holders(db, barn_id, CLIENT_ROLES, only)
    if not held:
        return []
    rows = await db.users.find({"id": {"$in": held}}, PERSON_PROJECTION).to_list(len(held))
    current = {row["id"] for row in rows if person_is_current(row)}
    return [uid for uid in held if uid in current]


async def current_staff(db, barn_id: str, only: Optional[List[str]] = None) -> List[str]:
    """Who may handle replies: the list the screen offers and the check a change makes are this one read. Unlike a client,
    a handler acts through the app, so they must also be staff by the read path: a home role decides at the home barn."""
    from core.barn_members import members  # call time: harnesses stub other core modules
    held = await _row_holders(db, barn_id, barn_scope.BARN_STAFF_ROLES, only)
    if not held:
        return []
    current = await members(db, barn_id, barn_scope.BARN_STAFF_ROLES, only=held)
    return [uid for uid in held if uid in current]


async def _program_clients(db, user: Dict[str, Any], barn_id: str) -> List[str]:
    trainer = user.get("id")
    horses = await _bounded(db.horses.find(
        {"barn_id": barn_id, "$or": [{"trainer_id": trainer}, {"trainer_user_id": trainer}], **LIVE}, {"_id": 0}))
    # Whoever the horse names as owner stays in the audience: the removed list never reaches a listed owner.
    owners = [uid for horse in horses for uid in owner_user_ids(horse)]
    lessons = await _bounded(db.lessons.find(
        {"barn_id": barn_id, "$or": [{"trainer_id": trainer}, {"trainer_user_id": trainer}],
         "cancelled": {"$ne": True}, "status": {"$ne": "cancelled"}, **LIVE},
        {"_id": 0, "rider_id": 1}))
    rider_ids = _ids(lesson.get("rider_id") for lesson in lessons)
    # A lesson names a rider record; the rider's account, where one exists, is
    # the client. A rider record's id may itself be the account id.
    riders = await _bounded(db.riders.find({"id": {"$in": rider_ids}, "deleted_at": LIVE["deleted_at"]}, {"_id": 0}))
    rider_users = [*(r.get("id") for r in riders), *(r.get(field) for r in riders for field in RIDER_USER_FIELDS)]
    # Only people who are also current clients of this barn are reachable.
    return await _facility_clients(db, barn_id, only=_ids([*owners, *rider_users]))


async def _reachable(db, user: Dict[str, Any], barn_id: str, only: Optional[List[str]] = None) -> List[str]:
    if sender_scope(user) == "facility":
        candidates = await _facility_clients(db, barn_id, only=only)
    else:
        candidates = await _program_clients(db, user, barn_id)
        if only is not None:
            named = set(only)
            candidates = [uid for uid in candidates if uid in named]
    return [uid for uid in candidates if uid != user.get("id")]


async def eligible_clients(db, user: Dict[str, Any], barn_id: str, only: Optional[List[str]] = None) -> List[str]:
    """The clients this sender may currently address, recomputed now; with
    ``only`` (a named audience), just which of those ids are. The size bound
    applies to whole-barn and whole-program audiences only."""
    candidates = await _reachable(db, user, barn_id, only)
    if only is None and len(candidates) > MAX_CANDIDATES:
        raise _too_large()
    return candidates


async def people(db, user: Dict[str, Any], barn_id: str) -> Dict[str, Any]:
    """Who this sender may name, and who may handle replies. Reach comes from the rules a send uses. A minor's holds
    (a guardian's stop-contact, no guardian left) are shown at review instead, per audience. Not size-bound: naming people
    is how a sender narrows an audience too large to review. Names are for the sender only."""
    clients = await _reachable(db, user, barn_id)
    # FF-28-R008 (dormant, COMMS_FEATURES=contact_blocks): someone who has blocked the sender isn't offered, as a
    # client who isn't one is not, so the list and the review agree and neither says why.
    from core import contact_blocks
    blocked = set(await contact_blocks.blocked_among(db, barn_id=barn_id, sender_id=str(user.get("id")),
                                                     recipient_ids=clients))
    clients = [uid for uid in clients if uid not in blocked]
    staff = await current_staff(db, barn_id)
    wanted = sorted(set(clients) | set(staff))
    names = {row["id"]: row.get("full_name") or "" for row in await db.users.find(
        {"id": {"$in": wanted}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(len(wanted) or 1)}

    def rows(ids_: List[str]) -> List[Dict[str, str]]:
        return sorted(({"user_id": uid, "name": names.get(uid, "")} for uid in ids_), key=lambda r: (r["name"].lower(), r["user_id"]))
    return {"scope": sender_scope(user), "clients": rows(clients), "staff": rows(staff)}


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
    if criteria["kind"] == KIND_PROGRAM_CLIENTS and sender_scope(user) != "program":
        raise HTTPException(422, "Barn management addresses every client of the barn (facility_clients).")
    named = criteria["user_ids"] if criteria["kind"] == KIND_NAMED else None
    eligible = await eligible_clients(db, user, barn_id, only=named)
    if criteria["kind"] == KIND_NAMED:
        allowed = set(eligible)
        chosen = [uid for uid in criteria["user_ids"] if uid in allowed]
        not_eligible = [uid for uid in criteria["user_ids"] if uid not in allowed]
    else:
        chosen, not_eligible = list(eligible), []
    resolved = await minors.resolve_minor_recipients(db, barn_id=barn_id, user_ids=chosen)
    # FF-28-R008 (dormant, COMMS_FEATURES=contact_blocks): someone who has blocked the sender leaves the audience at
    # review, at send and when an interrupted send is finished. Taken out before the minor rules run, a blocker reads
    # as a client who isn't in the audience (named: not eligible), and a guardian who blocked reads as a guardian who
    # no longer stands, so the review's counts never say why.
    from core import contact_blocks
    blocked = set(await contact_blocks.blocked_among(
        db, barn_id=barn_id, sender_id=str(user.get("id")),
        recipient_ids=[*chosen, *(g for r in resolved for g in (r.get("guardian_user_ids") or []))]))
    if blocked:
        if criteria["kind"] == KIND_NAMED:
            not_eligible = [uid for uid in criteria["user_ids"] if uid in blocked or uid in set(not_eligible)]
        chosen = [uid for uid in chosen if uid not in blocked]
        # A minor who blocked leaves the list whole, as one who isn't a client would (and as a minor a guardian's
        # stop-contact request holds out does, below): HLF-115 withholds a guardian for the minors on the list, so
        # one withheld only for this minor is reached again for another ward. Keeping it withheld would drop that
        # ward too, and tell the sender a blocker from someone who isn't a client.
        resolved = [{**r, "guardian_user_ids": [g for g in (r.get("guardian_user_ids") or []) if g not in blocked]}
                    for r in resolved if str(r.get("user_id")) not in blocked]
    violations = await restrictions.find_violations(db, actor_user=user, resolved=resolved)
    restricted_students = {str(v.get("student_profile_id")) for v in violations}
    restricted_ids = {str(r.get("user_id")) for r in resolved
                      if str(r.get("student_profile_id")) in restricted_students}
    chosen = [uid for uid in chosen if uid not in restricted_ids]
    allowed_resolved = [r for r in resolved if str(r.get("user_id")) not in restricted_ids]
    recipients, policy = minors.apply_recipient_list_rules(chosen, allowed_resolved, drop_withheld_guardians=True)
    # Nothing goes to a minor alone: one left with no current guardian is held.
    alone = {str(r.get("user_id")) for r in allowed_resolved if not r.get("guardian_user_ids")}
    held_alone = [uid for uid in recipients if uid in alone]
    recipients = sorted(set(uid for uid in recipients if uid not in alone))
    # Founder C47: a sender who may not message minors did not pick the child here, so an audience
    # send reaches the minor's guardians (already added by the rule) instead of the minor.
    from core import minor_sender_policy
    minor_ids = {str(r.get("user_id")) for r in allowed_resolved}
    through_guardians = []
    if minor_ids & set(recipients) and not await minor_sender_policy.may_message_minors(db, barn_id, user):
        through_guardians = [uid for uid in recipients if uid in minor_ids]
        recipients = [uid for uid in recipients if uid not in minor_ids]
    names = {row["id"]: row.get("full_name") or "" for row in await db.users.find(
        {"id": {"$in": recipients}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(len(recipients) or 1)}
    minor_rule = {"held": len(policy.get("held_from_user_ids") or []) + len(held_alone),
                  "guardian_copies": len(policy.get("guardian_copies_added") or [])}
    if minor_sender_policy.in_effect():
        minor_rule["through_guardians"] = len(through_guardians)   # the shape is main's while C47 is off
    return {
        "criteria": criteria,
        "count": len(recipients),
        "recipients": [{"user_id": uid, "name": names.get(uid, "")} for uid in recipients],
        "not_eligible_user_ids": not_eligible,
        "minor_rule": minor_rule,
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
    if await db[COLLECTION].count_documents({"barn_id": barn_id, "owner_user_id": user.get("id"),
                                             "archived_at": {"$exists": False}}) >= MAX_SAVED:
        raise HTTPException(422, f"Archive an audience first: at most {MAX_SAVED} are kept.")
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
                                     {"_id": 0}).sort("updated_at", -1).to_list(MAX_SAVED)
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
