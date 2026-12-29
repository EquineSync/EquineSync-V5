"""A new message shows in its readers' bell and opens the exact conversation
(FF-28-R001: "notifications open exact thread").

Sending a message (core/provider_messaging.compose_message, the one send path
for composed messages) queues one dispatcher event keyed by the message, so a
retried send adds nothing, and dispatches it before the send returns
(notifications.dispatch_now): the notices exist when the sender gets their
answer, never later, even when a background drain pass got to the event first,
because the send waits for that pass. A pass stuck past the wait makes them
late, and a failed dispatch leaves them to the drain's retries. The dispatcher
delivers it to the inbox only, through the
reader's own notification preferences (inbox_enabled); no email or push comes
from it.

Who is told is exactly who the read path admits, asked of that path itself,
when the message is sent and again when the notice goes out:

* a participant (owner, rider, parent) through the participant inbox's own
  checks (core/participant_inbox.current_context + authorize_row): an adult
  in a current facility membership of the message's barn, addressed by the
  message, past the guardian rules. Minors never use that inbox, so they are
  never told. A service provider's message, or an owner's question to one
  (core/participant_inbox.provider_row), is in it for the people it names,
  as any message is (G-096);
* staff through the staff Messaging page's rule (core/barn_scope
  .message_visible_to), for a message they are addressed by in a barn they
  belong to;
* a service provider through their own messages list, which reads by id
  behind the Premium messaging gate.

The role, barn and workspace asked about are the ones the app would run
their request with in the message's barn (core/active_barn), so someone who
is an owner at home and a trainer elsewhere is asked as a trainer there.

Only the people a message names are considered (never a whole barn or role),
the sender is never told, and anyone the minor-communication rules held the
message from is no longer named on it (core/minor_communication), so they
are never told either. The notice names the sender as the inbox does and
carries the subject only, as the inbox shows it, never the body.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

EVENT_TYPE = "message.received"
CATEGORY = "message"
# Not the task engine's tenant: the staff horse timeline and staff activity list only that one, never these notices.
TENANT = "message_notices"
MAX_SUBJECT = 160


def event_id(message_id: str) -> str:
    return "msgn_" + hashlib.sha256(f"message\x1f{message_id}".encode()).hexdigest()[:32]


def addressees(message: Dict[str, Any]) -> List[str]:
    """Everyone the message names, without its sender."""
    named = set()
    for value in [message.get("to_user_id"), *(message.get("participant_user_ids") or []),
                  *(message.get("guardian_user_ids") or [])]:
        if value:
            named.add(str(value))
    named.discard(str(message.get("from_user_id") or ""))
    return sorted(named)


async def _session(db, user: Dict[str, Any], barn_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """The signed-in user as the app would run their request in this barn
    (core/active_barn.apply_active_barn, which get_current_user calls): the
    home barn as stored, or another barn with the role, workspace and
    membership their current membership there gives. None where they do not
    belong. A user with no membership rows is judged by a membership built
    from their row, so it is never given another barn here."""
    if not barn_id:
        return None
    from core.active_barn import apply_active_barn
    from core.tenancy import resolve_barn_id
    # As get_current_user does first: a legacy row with no barn is in "primary".
    session = {**user, "barn_id": resolve_barn_id(user)}
    try:
        await apply_active_barn(db, session, barn_id)
    except HTTPException:
        return None
    return session


async def _participant_reads(db, session: Dict[str, Any], message: Dict[str, Any]) -> bool:
    """The participant inbox's own checks for this session. A participant reply
    (FF-28-R001 PR 3) is read in its conversation, so its root must pass them too:
    the reply names everyone on the root, guardian copies included, and a guardian
    copy who can't open the root can't read the reply either."""
    from core import participant_inbox as inbox
    from core.participant_replies import MARKER
    try:
        context = await inbox.current_context(db, session)
        if not context:
            return False
        await inbox.authorize_row(db, session, context, message)
        if message.get(MARKER) is True:
            root = await db.messages.find_one({"id": message.get("inbox_root_id"), "barn_id": message.get("barn_id")},
                                              {"_id": 0})
            await inbox.authorize_row(db, session, context, root)
        return True
    except HTTPException:
        return False


async def _provider_reads(db, user: Dict[str, Any]) -> bool:
    """A provider's messages list reads by id what names them, behind the
    Premium messaging gate (routes/provider_messaging; the non-raising half of
    require_provider_capability)."""
    from core.provider_entitlements import capability_granted, resolve_provider_entitlements
    from core.provider_messaging import CAPABILITY
    return capability_granted(await resolve_provider_entitlements(db, user), CAPABILITY)


def _role(user: Dict[str, Any]) -> str:
    return str(user.get("role") or "").strip().lower()


async def admissions(db, message: Dict[str, Any], *, acknowledging: bool = False) -> Dict[str, bool]:
    """The people the message names who can read it in the app now (``readers``), each with whether they read it where
    Acknowledge is offered: the participant inbox or the staff messages page, as the role their membership in the
    message's barn gives. A provider's own session offers no Acknowledge. Only with ``acknowledging`` (FF-28-R009 PR 2,
    a message that asks) is a provider admitted from their own session also looked up here; without it the lookups
    are exactly what they were, and such a provider reads False."""
    from core.account_memberships import principal_is_current
    from core.barn_scope import BARN_STAFF_ROLES, message_visible_to
    from core import participant_inbox as inbox
    from core.provider_access import PROVIDER_ROLES
    ids = addressees(message)
    if not ids:
        return {}
    out: Dict[str, bool] = {}
    for user in await db.users.find({"id": {"$in": ids}}, {"_id": 0, "password_hash": 0}).to_list(len(ids)):
        if not principal_is_current(user):
            continue
        # A provider reads from their own session, whichever barn the message
        # is in; someone may also read it in the message's barn with the role
        # their membership there gives. Either admits them.
        admitted = _role(user) in PROVIDER_ROLES and await _provider_reads(db, user)
        offered = False
        if not admitted or acknowledging:
            session = await _session(db, user, message.get("barn_id"))
            role = _role(session or {})
            if not session:
                here = False
            elif role in inbox.PARTICIPANT_ROLES:
                here = offered = await _participant_reads(db, session, message)
            elif role in BARN_STAFF_ROLES:
                here = offered = message_visible_to(session, message)
            elif role in PROVIDER_ROLES:
                here = admitted or await _provider_reads(db, session)
            else:
                here = False
            admitted = admitted or here
        if admitted:
            out[user["id"]] = offered
    return out


async def readers(db, message: Dict[str, Any]) -> List[str]:
    """The people the message names who can read it in the app now."""
    return sorted(await admissions(db, message))


async def current_readers(db, event: Dict[str, Any]) -> List[str]:
    """Readers of the message when its notice goes out (access may have changed since sending)."""
    message_id = (event.get("payload_snapshot") or {}).get("message_id")
    message = await db.messages.find_one({"id": message_id, "barn_id": event.get("barn_id")}, {"_id": 0}) if message_id else None
    return await readers(db, message) if message else []


async def emit(db, message: Dict[str, Any], sender: Dict[str, Any], audience: Optional[List[str]] = None,
               conversation_id: Optional[str] = None) -> Optional[str]:
    """One notice event per message (a retried send adds nothing). Returns its
    id, or None when no one but the sender can read the message. ``audience``
    is the readers already worked out for this send, if any. ``conversation_id``
    is what the bell opens: the message itself, or for a reply (FF-28-R001 PR 3)
    its conversation's root."""
    from core.participant_inbox import safe_name, text
    if audience is None:
        audience = await readers(db, message)
    if not audience:
        return None
    eid = event_id(message["id"])
    event = {
        "id": eid, "tenant_id": TENANT, "barn_id": message.get("barn_id"), "event_type": EVENT_TYPE, "category": CATEGORY,
        "occurred_at": message.get("created_at") or datetime.now(timezone.utc).isoformat(),
        "actor_user_id": message.get("from_user_id"), "subject_horse_ids": [message["horse_id"]] if message.get("horse_id") else [],
        "recipient_user_ids": audience,
        "payload_snapshot": {"title": f"New message from {safe_name(sender.get('full_name'))}",
                             "subject": text(message.get("subject"))[:MAX_SUBJECT] or "New message",
                             "message_id": message["id"], "conversation_id": conversation_id or message["id"],
                             "priority": "routine"},
    }
    await db.task_events.update_one({"id": eid}, {"$setOnInsert": event}, upsert=True)
    # Delivered in this request through the dispatcher's own path (readers
    # asked again, preferences, bell only), so the notices exist when the send
    # returns and nothing lands later. A pass already holding it is waited for.
    import notifications
    await notifications.dispatch_now(db, eid)
    return eid
