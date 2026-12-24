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
- The first answer settles it (founder, 24 Dec 2026): a decline closes the wait and the invitation, and a later
  agreement doesn't reopen it. The barn sees "declined", without who or why; the minor is told it didn't go ahead,
  without a reason.
- The invitation's own expiry applies: a wait lapses with its link (expired, withdrawn or sent again), nothing is
  granted, and the ask goes. The barn can send a new invitation.
- A minor still in their own workspace, joining a first barn, waits too (founder, 24 Dec 2026).
- An agreement completes the join later, without the minor, so it checks again then what the minor's own accept
  checked: the link is still open, the account is still current and still the one the invitation names, the barn
  still exists, the guardian still counts, and the account still belongs to a minor. A rider who is no longer a minor
  decides for themselves: the wait lapses and their invitation stays open for their own accept. A decline is checked
  the same way, so a guardian never closes an adult's invitation. When a check fails nothing is granted, and the
  guardian is told in a sentence.
- When a wait lapses, the rider is told once, in the app: one no longer a minor that they can accept for themselves,
  anyone else that it didn't go ahead. Not when a new link is already theirs, nor when their own accept closed it.
  A wait whose rider is no longer a minor lapses wherever it is read (the barn's list, the link's page, a guardian's
  list), so the link opens on the rider's own accept, which joins at once and closes the wait.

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
ANSWER_LEASE_SECONDS = 60         # one answer at a time per wait; a stopped process's lease runs out
ASK_LIMIT = 100                   # waits read per guardian per list
ASK_TEMPLATE = "guardian_join_ask"
ASK_EVENT = "guardian_join_ask"   # the in-app ask's event_type: cleared when its wait closes
NO_LONGER_MINOR = "no_longer_minor"
# Lapses the rider isn't told of: no account to tell, a new link already theirs, or their own accept closed it.
NOT_TOLD = frozenset({"account_gone", "link_changed", "own_accept"})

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


def cant_join_sentence(first_name: str, barn_name: str) -> str:
    """To the guardian when the account or the record changed since the minor accepted. Says no more than that."""
    return (f"{first_name} can't join {barn_name} from this invitation now, so nothing was changed. The barn can send "
            f"a new invitation.")


def own_decision_sentence(first_name: str, barn_name: str) -> str:
    """To the guardian when the rider is no longer a minor: the invitation waits for the rider's own accept."""
    return (f"{first_name} no longer needs a parent or guardian to agree, so nothing was changed. They can accept "
            f"{barn_name}'s invitation themselves.")


def _sentence_start(text: str) -> str:
    return text[:1].upper() + text[1:]


def own_accept_title(barn_name: str) -> str:
    return f"Your invitation to {barn_name}"


def own_accept_summary(barn_name: str) -> str:
    """To a rider no longer a minor, whose wait lapsed: the invitation is theirs to accept."""
    return f"You can now accept {barn_name}'s invitation yourself. Open it to join."


def lapsed_title(barn_name: str) -> str:
    return f"Your request to join {barn_name}"


def lapsed_summary(barn_name: str) -> str:
    """To the rider when their wait lapsed any other way: no reason given."""
    return (f"Your request to join {barn_name} didn't go ahead. {_sentence_start(barn_name)} can send you a new "
            f"invitation.")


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
    """A guardian's answer that can't be recorded, with its status and sentence. With ``lapse``, the wait can't be
    answered again either, and it lapses for that reason."""

    def __init__(self, status: int, message: str, *, lapse: Optional[str] = None) -> None:
        super().__init__(message)
        self.status, self.message, self.lapse = status, message, lapse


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
    if await _already_member(db, user, barn_id):
        await _close_for_own_accept(db, kind, invitation)
        return
    try:
        if not await is_minor(db, user):   # their own accept: it goes ahead, and closes a wait left open
            await _close_for_own_accept(db, kind, invitation)
            return
    except terms_prompt.LinkedAgeUnreadable:
        raise Held(503, "age_unreadable", UNREADABLE)
    name = await barn_name(db, barn_id)
    guardians = await guardians_who_count(db, user)
    if not guardians:
        raise Held(403, "no_guardian", no_guardian_sentence(name))
    wait = await _open_wait(db, kind=kind, invitation=invitation, barn_id=barn_id, user=user, role=role, name=name)
    await _ask(db, wait, guardians, user, name)
    raise Held(409, "awaiting_guardian", waiting_sentence(name))


async def _close_for_own_accept(db, kind: str, invitation: Mapping[str, Any]) -> None:
    row = await db[COLLECTION].find_one({"kind": kind, "invitation_id": invitation.get("id"), "status": WAITING},
                                        {"_id": 0})
    if row:
        await _lapse(db, row, "own_accept")


async def _open_wait(db, *, kind: str, invitation: Mapping[str, Any], barn_id: str, user: Mapping[str, Any],
                     role: Optional[str], name: str) -> Dict[str, Any]:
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
           "role": role, "status": WAITING, "asked": [], "created_at": now,
           "barn_name": name}   # the rider's notice still names a barn gone since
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
        # notice_addresses routes the address: with C47 on, a person the minor rules list is resolved through
        # resolve_delivery_recipients. send_notice sends only to what it returns.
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
    """Take a closed wait's in-app asks out of the guardians' notices: "agree or decline" no longer points at
    anything. With ``guardian``, only that one's ask (they no longer count). The wait is already closed, so a lost
    cleanup is logged, not raised."""
    query: Dict[str, Any] = {"event_type": ASK_EVENT, "event_id": wait_id}
    if guardian:
        query["user_id"] = guardian
    try:
        await db.notifications.delete_many(query)
    except Exception:  # noqa: BLE001
        logger.exception("guardian join ask: clearing the asks of wait %s failed", wait_id)


async def _lapse(db, row: Mapping[str, Any], reason: str) -> None:
    done = await db[COLLECTION].update_one({"id": row["id"], "status": WAITING},
                                           {"$set": {"status": LAPSED, "lapsed_at": _now().isoformat(),
                                                     "lapsed_reason": reason}})
    await _clear_asks(db, row["id"])
    if getattr(done, "modified_count", 0) and reason not in NOT_TOLD:   # once: only the write that lapsed it tells
        await _tell_minor_lapsed(db, row, reason)


async def _wait_barn_name(db, row: Mapping[str, Any]) -> str:
    name = await barn_name(db, row.get("barn_id"))
    if name == "the barn":   # the barn is gone: the name it had when the wait opened
        return str(row.get("barn_name") or "").strip() or name
    return name


async def _tell_minor_lapsed(db, row: Mapping[str, Any], reason: str) -> None:
    minor = await db.users.find_one({"id": row.get("minor_user_id"), "account_status": {"$ne": "deleted"}},
                                    {"_id": 0, "id": 1})
    if not minor:
        return
    name, now = await _wait_barn_name(db, row), _now().isoformat()
    adult = reason == NO_LONGER_MINOR
    try:
        from core import in_app_notices  # the rider's own rules route it (13 to 17: a guardian copy too)
        await in_app_notices.insert_one(db, {
            "id": f"{row['id']}:lapsed", "user_id": minor["id"], "event_id": row["id"],
            "event_type": "guardian_join_lapsed", "category": "account",
            "title": own_accept_title(name) if adult else lapsed_title(name),
            "summary": own_accept_summary(name) if adult else lapsed_summary(name),
            "task_id": None, "occurred_at": now, "read_at": None, "created_at": now,
        })
    except Exception:  # noqa: BLE001 - the lapse stands
        logger.exception("guardian join: telling the rider of the lapse of wait %s failed", row.get("id"))


async def _minor_still_waits(db, row: Mapping[str, Any], minor: Optional[Dict[str, Any]] = None) -> bool:
    """False, once the wait has lapsed, when its rider is no longer a minor: the link is theirs to accept. An age that
    can't be read keeps the wait, as an account no longer there does (_live lapses it)."""
    if minor is None:
        minor = await db.users.find_one({"id": row.get("minor_user_id"), "account_status": {"$ne": "deleted"}},
                                        {"_id": 0})
    if not minor:
        return True
    try:
        if await is_minor(db, dict(minor)):
            return True
    except terms_prompt.LinkedAgeUnreadable:
        return True
    await _lapse(db, row, NO_LONGER_MINOR)
    return False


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
        if not live or not await _minor_still_waits(db, row, live[1]):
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
    reads: never the guardian, the minor's age or an answer. The rider's age is read only so a wait whose rider is no
    longer a minor lapses, and the link opens on their own accept. Nothing while the switch is off: a wait then holds
    nothing, and the minor's next accept goes ahead."""
    if not enabled():
        return set()
    by_id = {str(i.get("id")): i for i in invitations if i.get("id")}
    if not by_id:
        return set()
    rows = await db[COLLECTION].find({"kind": kind, "invitation_id": {"$in": sorted(by_id)}, "status": WAITING},
                                     {"_id": 0}).to_list(len(by_id))
    now, out = _now(), set()
    for row in rows:
        if _open(row, by_id.get(row["invitation_id"]), now) and await _minor_still_waits(db, row):
            out.add(row["invitation_id"])
    return out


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


async def _still_theirs_to_answer(db, row: Mapping[str, Any], gid: str, *, agree: bool) -> Dict[str, Any]:
    """Under the answer's lease, as things stand now: the guardian still counts, the rider is still a minor, and for an
    agreement the account is still current. Returns the minor's account as read now; raises Refused."""
    from core.account_memberships import principal_is_current
    minor = await db.users.find_one({"id": row.get("minor_user_id"), "account_status": {"$ne": "deleted"}}, {"_id": 0})
    if not minor:
        raise Refused(410, LAPSED_WORDS, lapse="account_gone")
    if gid not in await guardians_who_count(db, minor):
        raise Refused(404, NOT_LISTED)
    name = await barn_name(db, row.get("barn_id"))
    try:
        still_minor = await is_minor(db, minor)
    except terms_prompt.LinkedAgeUnreadable:
        raise Refused(503, UNREADABLE)   # nothing written: the wait stands
    if not still_minor:   # theirs to decide now, by their own accept: the invitation stays open
        raise Refused(409, own_decision_sentence(first_name(minor), name), lapse=NO_LONGER_MINOR)
    if agree and not principal_is_current(minor):
        raise Refused(409, cant_join_sentence(first_name(minor), name), lapse="account_not_current")
    return minor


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
    lease = await _take_lease(db, row, gid)   # whether they still count is read under it (_still_theirs_to_answer)
    now = _now().isoformat()
    try:
        minor = await _still_theirs_to_answer(db, row, gid, agree=agree)
        if agree:
            joined = await complete(db, row, minor, dict(guardian))
        else:   # the first answer settles it: a decline closes the invitation, and no later agreement reopens it
            await _close_invitation(db, row)
            joined = None
        await db[COLLECTION].update_one(
            {"id": row["id"], "status": WAITING, "answering.id": lease},
            {"$set": {"status": AGREED if agree else DECLINED, "answered_by_user_id": gid, "answered_at": now},
             "$unset": {"answering": ""}})
    except BaseException as stopped:
        await db[COLLECTION].update_one({"id": row["id"], "answering.id": lease}, {"$unset": {"answering": ""}})
        if isinstance(stopped, Refused) and stopped.lapse:
            await _lapse(db, row, stopped.lapse)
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
