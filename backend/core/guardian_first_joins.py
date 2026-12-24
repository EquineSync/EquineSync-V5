"""Founder, 24 Dec 2026 ("Guardian agrees first"): a rider under 18 who already has a login, and accepts an invitation
to another barn, joins only once a parent or guardian agrees, asked in the app and by email. Until then the barn sees
an invitation awaiting the guardian and none of the minor's records, as a child's first login waits for a guardian's
agreement (#2102). Behind IDENTITY_FEATURES=guardian_first_joins.

Two accepts make an existing account a member of a barn, and both wait here: a barn's invitation (routes/invites.py,
POST /invites/accept) and an owner record's invitation (core/owner_record_links.accept). A horse move or a transfer is
not held here: a guardian already acts for a minor owner there (founder C104).

The Care and Safety lead's rulings (24 Dec 2026):
- A minor is someone the terms prompt doesn't ask (core.terms_prompt: the account's own age, else its linked profile's):
  13 to 17, or under 13. An unknown age is not a minor. A linked profile that can't be read refuses the accept with a
  try-again sentence, and nothing is written.
- A guardian counts as for a child's Terms agreement (core.guardian_terms: minor_safety.guardian_counts_for_login, and
  not a known minor), on any profile behind the login. With none, the accept is refused with a sentence, nothing is
  written, and the invitation stays open until it expires.
- Every guardian who counts is asked once per wait, even when the minor accepts again. The first agreement completes
  the join, and the others' asks clear. An ask that can't be sent changes nothing: the wait stands.
- FIRST_ANSWER_SETTLES (for Rian to confirm): a decline closes the wait and the invitation, and a later agreement
  doesn't reopen it. The barn sees "declined", without who or why; the minor is told it didn't go ahead, without a
  reason.
- The invitation's own expiry applies: a wait lapses with its link (expired, withdrawn or sent again), nothing is
  granted, and the ask goes. The barn can send a new invitation.
- PRIVATE_WORKSPACE_WAITS (for Rian to confirm): a minor still in their own workspace, joining a first barn, waits too.

What a guardian is asked names the child and the barn, and nobody else; it carries no link.
"""
from __future__ import annotations

import html
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional

from pymongo.errors import DuplicateKeyError

from core import terms_prompt

logger = logging.getLogger(__name__)

SWITCH = "guardian_first_joins"
COLLECTION = "guardian_join_waits"
BARN_INVITE, OWNER_RECORD = "barn_invite", "owner_record"
KINDS = (BARN_INVITE, OWNER_RECORD)
WAITING, AGREED, DECLINED, LAPSED = "waiting", "agreed", "declined", "lapsed"
# The invitation status a decline leaves, on either kind of invitation: the barn's list reads it as "Declined".
INVITATION_DECLINED = "declined"
# Two of the rulings are Rian's to confirm (Care and Safety lead, 24 Dec 2026). Each is this one condition.
FIRST_ANSWER_SETTLES = True       # a decline closes the wait; a later agreement doesn't reopen it
PRIVATE_WORKSPACE_WAITS = True    # a minor in their own workspace, joining a first barn, waits too
ANSWER_LEASE_SECONDS = 60         # one answer at a time per wait; a stopped process's lease runs out
ASK_LIMIT = 100                   # waits read per guardian per list
ASK_TEMPLATE = "guardian_join_ask"
ASK_EVENT = "guardian_join_ask"   # the in-app ask's event_type: cleared when its wait closes

UNREADABLE = "We couldn't check your account just now. Try again in a few minutes."
NOT_LISTED = "This request isn't on your list any more. Reload the page to see the current list."
ANSWERED = "This request was already answered."
LAPSED_WORDS = "This invitation has expired or was withdrawn, so there's nothing to answer. The barn can send a new one."
BUSY = "Another answer is being recorded. Try again in a moment."


def waiting_sentence(barn_name: str) -> str:
    return (f"We've asked your parent or guardian to agree before you join {barn_name}. You'll join as soon as one of "
            f"them agrees.")


def no_guardian_sentence(barn_name: str) -> str:
    return (f"A parent or guardian needs to agree before you join {barn_name}, and none is linked to your account yet. "
            f"Ask the barn to link your parent or guardian, then accept the invitation again.")


def ask_title(first_name: str, barn_name: str) -> str:
    return f"{first_name} wants to join {barn_name}"


def ask_summary(first_name: str, barn_name: str) -> str:
    return (f"{first_name} accepted an invitation to join {barn_name} on EquineSync. As their parent or guardian, you "
            f"decide whether they join. Open EquineSync to agree or decline.")


def declined_title(barn_name: str) -> str:
    return f"Your invitation to {barn_name} didn't go ahead"


def declined_summary(barn_name: str) -> str:
    return f"You won't join {barn_name} from this invitation."


class Held(Exception):
    """The accept waits, or is refused, with this status and sentence. The caller shapes its own answer from them."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class Refused(Exception):
    """A guardian's answer that can't be recorded, with its status and sentence."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    return SWITCH in terms_prompt._switches(env)


async def ensure_indexes(db) -> None:
    # One open wait per invitation, so a double press opens one; a settled wait leaves the index.
    await db[COLLECTION].create_index([("kind", 1), ("invitation_id", 1)], unique=True,
                                      partialFilterExpression={"status": WAITING}, name="gjw_one_waiting_per_invitation")
    await db[COLLECTION].create_index([("asked", 1), ("status", 1)], name="gjw_asked_guardian")
    await db[COLLECTION].create_index("minor_user_id", name="gjw_minor")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _when(value: Any) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def first_name(user: Mapping[str, Any]) -> str:
    full = str(user.get("full_name") or user.get("name") or "").strip()
    return full.split()[0] if full else "Your rider"


async def barn_name(db, barn_id: Optional[str]) -> str:
    from core.tenancy import find_barn_doc
    try:
        barn = await find_barn_doc(db, barn_id, {"_id": 0, "name": 1}) if barn_id else None
    except Exception:  # noqa: BLE001 - the words still name a barn
        barn = None
    return str((barn or {}).get("name") or "").strip() or "the barn"


async def is_minor(db, user: Dict[str, Any]) -> bool:
    """The terms prompt's own reading: a login it doesn't ask. Raises terms_prompt.LinkedAgeUnreadable when the linked
    profile couldn't be read."""
    await terms_prompt.load_linked_age(db, user, always=True)
    return not terms_prompt.asked(user)


async def guardians_who_count(db, user: Mapping[str, Any]) -> Dict[str, str]:
    """Each guardian who counts now for a profile behind this login (its own student_profile_id, or any profile whose
    linked_user_id is the login), with the link that makes them count, as the child's Terms agreement counts them."""
    from core import guardian_terms
    from core.minor_safety import STUDENT_PROFILE_COLLECTION
    uid = str(user.get("id") or "").strip()
    if not uid:
        return {}
    clauses: List[Dict[str, Any]] = [{"linked_user_id": uid}]
    own = str(user.get("student_profile_id") or "").strip()
    if own:
        clauses.append({"id": own})
    profiles = await db[STUDENT_PROFILE_COLLECTION].find(
        {"$or": clauses, "deleted_at": {"$in": [None, ""]}}, {"_id": 0}).to_list(guardian_terms.LINK_LIMIT)
    now, known_minors, out = guardian_terms._now(), {}, {}
    for profile in sorted(profiles, key=lambda p: str(p.get("id"))):
        for guardian, link in (await guardian_terms._counting_guardians(db, profile, now, known_minors)).items():
            out.setdefault(guardian, link)
    return out


async def _already_member(db, user: Mapping[str, Any], barn_id: str) -> bool:
    from core import barn_joining
    from core.account_memberships import MEMBERSHIP_COLLECTION
    if not barn_joining.in_private_workspace(user) and user.get("barn_id") == barn_id:
        return True
    return bool(await db[MEMBERSHIP_COLLECTION].find_one(
        {"user_id": user.get("id"), "barn_id": barn_id, "membership_status": "active"}, {"_id": 0, "id": 1}))


def _same_link(row: Mapping[str, Any], invitation: Mapping[str, Any]) -> bool:
    """A link sent again has a new deadline (routes/invites.py resend); a new owner invitation is a new row."""
    return str(row.get("expires_at") or "") == str(invitation.get("expires_at") or "")


async def hold(db, *, kind: str, invitation: Dict[str, Any], barn_id: str, user: Dict[str, Any],
               role: Optional[str] = None) -> None:
    """Called by an accept after its own checks and before anything is granted. Returns when the accept goes on: the
    switch off, an account already a member of that barn, or one that isn't a minor. Otherwise raises Held: waiting
    (409), no guardian who counts (403), or an age that can't be read (503). Only a wait is written, never a grant."""
    if not enabled():
        return
    from core import barn_joining
    if await _already_member(db, user, barn_id):
        return
    if barn_joining.in_private_workspace(user) and not PRIVATE_WORKSPACE_WAITS:
        return
    try:
        if not await is_minor(db, user):
            return
    except terms_prompt.LinkedAgeUnreadable:
        raise Held(503, "age_unreadable", UNREADABLE)
    name = await barn_name(db, barn_id)
    guardians = await guardians_who_count(db, user)
    if not guardians:
        raise Held(403, "no_guardian", no_guardian_sentence(name))
    wait = await _open_wait(db, kind=kind, invitation=invitation, barn_id=barn_id, user=user, role=role)
    await _ask(db, wait, guardians, user, name)
    raise Held(409, "awaiting_guardian", waiting_sentence(name))


async def _open_wait(db, *, kind: str, invitation: Mapping[str, Any], barn_id: str, user: Mapping[str, Any],
                     role: Optional[str]) -> Dict[str, Any]:
    key = {"kind": kind, "invitation_id": invitation["id"], "status": WAITING}
    row = await db[COLLECTION].find_one(key, {"_id": 0})
    if row and _same_link(row, invitation) and row.get("minor_user_id") == user.get("id"):
        return row
    now = _now().isoformat()
    if row:   # its link was sent again since: that wait lapsed with the old link, and this accept opens a new one
        await db[COLLECTION].update_one({"id": row["id"], "status": WAITING},
                                        {"$set": {"status": LAPSED, "lapsed_at": now, "lapsed_reason": "link_changed"}})
        await _clear_asks(db, row["id"])
    doc = {"id": f"gjw_{uuid.uuid4().hex}", "kind": kind, "invitation_id": invitation["id"],
           "expires_at": invitation.get("expires_at"), "barn_id": barn_id, "minor_user_id": user.get("id"),
           "role": role, "status": WAITING, "asked": [], "created_at": now}
    try:
        await db[COLLECTION].insert_one(dict(doc))
    except DuplicateKeyError:   # a second press opened it meanwhile
        row = await db[COLLECTION].find_one(key, {"_id": 0})
        if row:
            return row
        raise
    return doc


async def _ask(db, wait: Mapping[str, Any], guardians: Mapping[str, str], minor: Mapping[str, Any], name: str) -> None:
    """Each guardian who counts and hasn't been asked in this wait is marked, then told. Marked first, so a second
    accept never asks twice; a notice that can't be sent is logged and the wait stands."""
    for guardian in sorted(guardians):
        marked = await db[COLLECTION].update_one({"id": wait["id"], "status": WAITING, "asked": {"$ne": guardian}},
                                                 {"$push": {"asked": guardian}})
        if not marked.modified_count:
            continue
        await _tell_guardian(db, guardian, wait, first_name(minor), name)


async def _tell_guardian(db, guardian: str, wait: Mapping[str, Any], child: str, name: str) -> None:
    now = _now().isoformat()
    title, summary = ask_title(child, name), ask_summary(child, name)
    try:
        from core import in_app_notices  # the one in-app notice writer (call time)
        await in_app_notices.insert_one(db, {
            "id": f"{wait['id']}:ask:{guardian}", "user_id": guardian, "event_id": wait["id"],
            "event_type": ASK_EVENT, "category": "account", "title": title, "summary": summary,
            "link": "/", "task_id": None, "occurred_at": now, "read_at": None, "created_at": now,
        })
    except Exception:  # noqa: BLE001 - the wait stands, and the ask shows in the guardian's list
        logger.exception("guardian join ask: the in-app notice for wait %s failed", wait.get("id"))
    try:
        # The direct-notice chokepoint (minor_communication.notice_addresses, then send_notice): with C47 on, an
        # address the recipient rules list goes where they say.
        import email_look
        from core.minor_communication import notice_addresses, send_notice
        from mailer import send as send_email
        person = await db.users.find_one({"id": guardian}, {"_id": 0, "email": 1})
        address = str((person or {}).get("email") or "").strip()
        if not address:
            return
        routed = await notice_addresses(db, user_id=guardian, address=address, template=ASK_TEMPLATE,
                                        source={"kind": "guardian_join_wait", "id": wait["id"]})
        body = email_look.message(f"<p>{html.escape(summary)}</p><p>— EquineSync</p>", picture=False)   # no link
        outcome = await send_notice(routed, lambda to: send_email(to=to, subject=title, text=f"{summary}\n\n— EquineSync",
                                                                  html=body, preserve_ambiguity=True),
                                    accepted=lambda result: (result or {}).get("status") != "error")
        if outcome.get("failed"):
            logger.warning("guardian join ask: the email for wait %s wasn't sent", wait.get("id"))
    except Exception:  # noqa: BLE001 - the wait stands, and the ask shows in the guardian's list
        logger.exception("guardian join ask: the email for wait %s failed", wait.get("id"))


async def _invitation(db, row: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    if row.get("kind") == OWNER_RECORD:
        from core import owner_record_links
        return await db[owner_record_links.COLLECTION].find_one({"id": row.get("invitation_id")}, {"_id": 0})
    return await db.invites.find_one({"id": row.get("invitation_id")}, {"_id": 0})


def _open(row: Mapping[str, Any], invitation: Optional[Mapping[str, Any]], now: datetime) -> bool:
    """The invitation can still be accepted on the link the minor used: pending (a barn invitation an accept holds a
    moment counts too), the same deadline, and not past it."""
    if not invitation:
        return False
    statuses = {"pending"} if row.get("kind") == OWNER_RECORD else {"pending", "accepting"}
    deadline = _when(invitation.get("expires_at"))
    return (invitation.get("status") in statuses and _same_link(row, invitation)
            and deadline is not None and deadline > now)


async def _clear_asks(db, wait_id: str, *, guardian: Optional[str] = None) -> None:
    """Take a closed wait's in-app asks out of the guardians' notices, as staff_reviews.clear_notices does for a
    review that went: "agree or decline" no longer points at anything. With ``guardian``, only that one's ask (they
    no longer count). The wait is already closed, so a lost cleanup is logged, not raised."""
    query: Dict[str, Any] = {"event_type": ASK_EVENT, "event_id": wait_id}
    if guardian:
        query["user_id"] = guardian
    try:
        await db.notifications.delete_many(query)
    except Exception:  # noqa: BLE001
        logger.exception("guardian join ask: clearing the asks of wait %s failed", wait_id)


async def _lapse(db, row: Mapping[str, Any], reason: str) -> None:
    await db[COLLECTION].update_one({"id": row["id"], "status": WAITING},
                                    {"$set": {"status": LAPSED, "lapsed_at": _now().isoformat(),
                                              "lapsed_reason": reason}})
    await _clear_asks(db, row["id"])


async def _live(db, row: Mapping[str, Any]):
    """(invitation, minor) while the wait can still be answered; else the wait lapses and None."""
    invitation = await _invitation(db, row)
    if not _open(row, invitation, _now()):
        await _lapse(db, row, "invitation_closed")
        return None
    minor = await db.users.find_one({"id": row.get("minor_user_id"), "account_status": {"$ne": "deleted"}}, {"_id": 0})
    if not minor:
        await _lapse(db, row, "account_gone")
        return None
    return invitation, minor


async def asks_for(db, guardian: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """The waits this guardian was asked about and still counts for, oldest first. A wait whose link closed lapses
    here, so its ask goes."""
    gid = str(guardian.get("id") or "").strip()
    if not gid:
        return []
    rows = await db[COLLECTION].find({"asked": gid, "status": WAITING}, {"_id": 0}).sort(
        [("created_at", 1), ("id", 1)]).to_list(ASK_LIMIT)
    items = []
    for row in rows:
        live = await _live(db, row)
        if not live:
            continue
        if gid not in await guardians_who_count(db, live[1]):   # their link ended: their ask goes, the others' stay
            await _clear_asks(db, row["id"], guardian=gid)
            continue
        minor = live[1]
        items.append({"id": row["id"], "child_name": str(minor.get("full_name") or "").strip() or first_name(minor),
                      "barn_name": await barn_name(db, row.get("barn_id")), "role": row.get("role"),
                      "asked_at": row.get("created_at"), "expires_at": row.get("expires_at")})
    return items


async def awaiting_ids(db, kind: str, invitations: List[Mapping[str, Any]]) -> set:
    """The invitations among these that a minor's accept is waiting on now, on the link each still has. What the barn
    reads: never the guardian, the minor's age or an answer. Nothing while the switch is off: a wait then holds
    nothing, and the minor's next accept goes ahead."""
    if not enabled():
        return set()
    by_id = {str(i.get("id")): i for i in invitations if i.get("id")}
    if not by_id:
        return set()
    rows = await db[COLLECTION].find({"kind": kind, "invitation_id": {"$in": sorted(by_id)}, "status": WAITING},
                                     {"_id": 0, "kind": 1, "invitation_id": 1, "expires_at": 1}).to_list(len(by_id))
    now = _now()
    return {row["invitation_id"] for row in rows if _open(row, by_id.get(row["invitation_id"]), now)}


async def _take_lease(db, row: Mapping[str, Any], guardian: str) -> str:
    lease, now = uuid.uuid4().hex, _now()
    taken = await db[COLLECTION].update_one(
        {"id": row["id"], "status": WAITING,
         "$or": [{"answering": {"$exists": False}}, {"answering.until": {"$lt": now.isoformat()}}]},
        {"$set": {"answering": {"id": lease, "by": guardian,
                                "until": (now + timedelta(seconds=ANSWER_LEASE_SECONDS)).isoformat()}}})
    if not taken.modified_count:
        current = await db[COLLECTION].find_one({"id": row["id"]}, {"_id": 0, "status": 1})
        raise Refused(409, BUSY if (current or {}).get("status") == WAITING else ANSWERED)
    return lease


async def _close_invitation(db, row: Mapping[str, Any]) -> None:
    """A decline closes the invitation on the link the minor used, so it can't be accepted again."""
    now = _now().isoformat()
    if row.get("kind") == OWNER_RECORD:
        from core import owner_record_links
        coll, statuses = db[owner_record_links.COLLECTION], ["pending"]
    else:
        coll, statuses = db.invites, ["pending"]
    closed = await coll.update_one({"id": row.get("invitation_id"), "status": {"$in": statuses},
                                    "expires_at": row.get("expires_at")},
                                   {"$set": {"status": INVITATION_DECLINED, "declined_at": now, "updated_at": now}})
    if not closed.matched_count:   # being accepted again this moment, withdrawn or sent again: answered on a re-read
        raise Refused(409, BUSY)


async def _tell_minor_declined(db, row: Mapping[str, Any], minor: Mapping[str, Any]) -> None:
    name, now = await barn_name(db, row.get("barn_id")), _now().isoformat()
    try:
        from core import in_app_notices  # the minor's own rules route it (13 to 17: a guardian copy too)
        await in_app_notices.insert_one(db, {
            "id": f"{row['id']}:declined", "user_id": minor.get("id"), "event_id": row["id"],
            "event_type": "guardian_join_declined", "category": "account", "title": declined_title(name),
            "summary": declined_summary(name), "task_id": None, "occurred_at": now, "read_at": None, "created_at": now,
        })
    except Exception:  # noqa: BLE001 - the decline stands
        logger.exception("guardian join: telling the minor of the decline on wait %s failed", row.get("id"))


Complete = Callable[[Any, Dict[str, Any], Dict[str, Any], Dict[str, Any]], Awaitable[Dict[str, Any]]]


async def answer(db, guardian: Mapping[str, Any], wait_id: str, *, agree: bool, complete: Complete) -> Dict[str, Any]:
    """One guardian's answer. ``complete(db, wait, minor, guardian)`` makes the join the invitation would have made,
    and raises Refused when its invitation closed meanwhile. Raises Refused: 404 not on this guardian's list, 409
    answered or being answered, 410 its link closed."""
    gid = str(guardian.get("id") or "").strip()
    row = await db[COLLECTION].find_one({"id": wait_id}, {"_id": 0}) if gid else None
    if not row or gid not in (row.get("asked") or []):
        raise Refused(404, NOT_LISTED)
    if row.get("status") != WAITING:
        raise Refused(409, ANSWERED) if row.get("status") in (AGREED, DECLINED) else Refused(410, LAPSED_WORDS)
    live = await _live(db, row)
    if not live:
        raise Refused(410, LAPSED_WORDS)
    minor = live[1]
    if gid not in await guardians_who_count(db, minor):
        raise Refused(404, NOT_LISTED)
    lease = await _take_lease(db, row, gid)
    now = _now().isoformat()
    try:
        if agree:
            joined = await complete(db, row, minor, dict(guardian))
        else:
            # FIRST_ANSWER_SETTLES: the first decline closes it. Were it False, a decline would only take this
            # guardian's ask off the wait, and the wait would close when no guardian who counts is left to answer.
            await _close_invitation(db, row)
            joined = None
        await db[COLLECTION].update_one(
            {"id": row["id"], "status": WAITING, "answering.id": lease},
            {"$set": {"status": AGREED if agree else DECLINED, "answered_by_user_id": gid, "answered_at": now},
             "$unset": {"answering": ""}})
    except BaseException:
        await db[COLLECTION].update_one({"id": row["id"], "answering.id": lease}, {"$unset": {"answering": ""}})
        raise
    await _clear_asks(db, row["id"])   # every guardian's ask: this one's is answered, the others' go (Gap 2)
    from core import audit
    # Filed with the platform: under the barn it would say which guardian answered, which the barn isn't told.
    await audit.record(action="guardian.join_answered", user=dict(guardian), barn_id=audit.PLATFORM_AUDIT_BARN_ID,
                       resource_type="guardian_join_wait", resource_id=row["id"],
                       metadata={"answer": "agreed" if agree else "declined", "kind": row.get("kind"),
                                 "invitation_id": row.get("invitation_id"), "minor_user_id": minor.get("id")}, _db=db)
    if not agree:
        await _tell_minor_declined(db, row, minor)
    name = await barn_name(db, row.get("barn_id"))
    return {"id": row["id"], "answer": "agreed" if agree else "declined", "barn_name": name,
            "child_name": first_name(minor), "joined": joined}
