"""What happened for each person a message names (FF-28-R009: "Sending,
provider accepted, evidenced delivered, failed, read and required
acknowledgment are separate ... recipient failure is actionable without false
all-delivered").

One record per (message, recipient), written when the message is sent and
updated only forwards, so a retried send or a repeated dispatch never adds a
second record or moves a state back. Each state is its own field:

* ``in_app``: ``available`` when the read path admitted them at send time
  (core/message_notices.readers, the same functions the inboxes use), else
  ``not_available`` (said to the sender as "may not be able to", since a few
  roles read through other pages); a minor the recipient rules held the
  message from shows as ``guardian_instead`` (the guardians named on the
  message read it).
* ``notice``: the bell. ``notified`` when the dispatcher wrote their notice,
  ``not_notified_preference`` when their own settings turned it off; unset
  until the dispatcher has decided.
* ``channels``: email and SMS are not live for messages, so each is
  ``not_requested``, with the reason the delivery policy would hold it, if
  any (core/minor_communication.delivery_policy_record). A provider state
  is never implied. Stored for Part B; not returned to the sender, since a
  hold reason tells them about a recipient's contact details.
* Acknowledgment is read from the message itself (``read_by`` with its
  correction version, FF-28-R011), so it can never disagree with it.
* ``acknowledge_offered`` (FF-28-R009 PR 2, only on a message that asks
  people to acknowledge it): whether they read it where Acknowledge is
  offered, at send time. Only they are counted as asked.

The sender (while still in the message's barn, or a provider, whose messages
live in the horse's barn) and the barn's management (who read the barn's
whole inbox) read these through GET /messages/{id}/outcomes, with counts kept
per state and an action for every recipient the message did not reach. A
message with no named recipients says what it was (sent barn-wide, to a role,
a reply) rather than claiming outcomes were lost. Rows carry no user ids. A
guardian the rules copied in is named to the sender too (founder, 2 Nov
2026, ~13:05Z: "Show the name"); ``guardian_copy`` records that they were
added by the rules.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse

COLLECTION = "message_recipient_outcomes"
CHANNELS = ("email", "sms")
PRIVATE = {"Cache-Control": "no-store, private"}
UNAVAILABLE = "These outcomes are not available here."

# What the sender can do about a recipient the message did not reach.
ACTIONS = {
    "not_available": "They may not be able to read messages in this barn. Check that they are a current member here.",
    "guardian_instead": "Their guardian receives this message instead.",
    "not_notified_preference": "They turned off message notices; the message is still in their inbox.",
}
SCOPE_NOTES = {
    "barn_wide": "Sent to everyone who can see this barn's messages; individual recipients are not tracked for announcements.",
    "role": "Sent to everyone with that role here; individual recipients are not tracked for role messages.",
    "reply": "A reply in a conversation; recipient details are tracked for the message that started it.",
    "not_recorded": "Recipient details were not recorded for this message.",
}
HOLD_ACTIONS = {
    "held_no_address": "No contact address on file.",
    "held_duplicate_address": "Shares a contact address with another recipient.",
    "held_minor_rule": "Goes to their guardian instead.",
    "held_guardian_undeliverable": "Their guardian has no contact address on file.",
    "guardian_contact_restriction": "Held by a guardian contact restriction.",
}


def outcome_key(message_id: str, user_id: str) -> str:
    return "mro_" + hashlib.sha256(f"{message_id}\x1f{user_id}".encode()).hexdigest()[:32]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _channel_states(message: Dict[str, Any], user_id: str) -> Dict[str, Dict[str, Optional[str]]]:
    policy = message.get("delivery_recipient_policy") or {}
    out = {}
    for channel in CHANNELS:
        held = {str(h.get("user_id")): h.get("reason") for h in (policy.get(channel) or {}).get("held") or []}
        out[channel] = {"state": "not_requested", "held_reason": held.get(user_id)}
    return out


async def record_send(db, message: Dict[str, Any], readers: Iterable[str]) -> int:
    """One record per person the message names (and per minor it was held
    from). Idempotent: an existing record is left as it is. ``readers`` are
    who can read it in the app; the send passes message_notices.admissions,
    which also says, for each, whether Acknowledge is offered to them."""
    from core.message_notices import addressees
    # FF-28-R009 PR 2 (switched): a message that asks records, for each person, whether they read it where Acknowledge
    # is offered. Only they are counted as asked (core/message_ack_required.outcome_state), fixed as it is sent. Given
    # only ids, it is worked out here, so nobody is ever recorded as not offered by mistake.
    from core.message_ack_required import FIELD
    asks = message.get(FIELD) is True
    if asks and not isinstance(readers, Mapping):
        from core.message_notices import admissions
        readers = await admissions(db, message, acknowledging=True)
    offered = {str(u) for u, ok in readers.items() if ok} if asks else set()
    admitted = {str(r) for r in readers}
    named = addressees(message)
    policy = message.get("minor_recipient_policy") or {}
    held_from = [str(u) for u in (policy.get("held_from_user_ids") or []) if u]
    guardian_copies = {str(u) for u in (policy.get("guardian_copies_added") or []) if u}
    # HLF-115: a guardian withheld by an open protected report about the student
    # gets no record, wherever the message still names them: a row (even
    # "may not be able to read it") would hint at the report.
    withheld = {str(u) for u in (policy.get("guardian_notice_exceptions") or []) if u}
    written = 0
    for uid in list(dict.fromkeys([*named, *held_from])):
        if uid == str(message.get("from_user_id") or "") or uid in withheld:
            continue
        in_app = "available" if uid in admitted else ("guardian_instead" if uid in held_from else "not_available")
        doc = {"_id": outcome_key(message["id"], uid), "message_id": message["id"], "barn_id": message.get("barn_id"),
               "recipient_user_id": uid, "in_app": in_app, "channels": _channel_states(message, uid),
               "guardian_copy": uid in guardian_copies, "recorded_at": _now()}
        if asks:
            doc["acknowledge_offered"] = uid in offered
        result = await db[COLLECTION].update_one({"_id": doc["_id"]}, {"$setOnInsert": doc}, upsert=True)
        written += 1 if getattr(result, "upserted_id", None) is not None else 0
    return written


async def record_notice(db, message_id: Optional[str], user_id: str, notified: bool) -> None:
    """The dispatcher's decision for one reader's bell. ``notified`` is final:
    a later pass never turns it back."""
    if not message_id:
        return
    key = outcome_key(message_id, user_id)
    if notified:
        await db[COLLECTION].update_one({"_id": key}, {"$set": {"notice": "notified", "notice_at": _now()}})
    else:
        await db[COLLECTION].update_one({"_id": key, "notice": {"$ne": "notified"}},
                                        {"$set": {"notice": "not_notified_preference", "notice_at": _now()}})


def _acknowledged(message: Dict[str, Any], user_id: str) -> Optional[str]:
    current = message.get("correction_version") or 1
    for entry in message.get("read_by") or []:
        if entry.get("user_id") == user_id and (entry.get("version") or 1) >= current:
            return entry.get("at")
    return None


def _scope(message: Dict[str, Any], recorded: bool) -> str:
    if recorded:
        return "addressed"
    if message.get("inbox_root_id") or message.get("participant_reply_v1"):
        return "reply"
    if message.get("to_role"):
        return "role"
    if not (message.get("to_user_id") or message.get("participant_user_ids") or message.get("guardian_user_ids")):
        return "barn_wide"
    return "not_recorded"


async def view(db, message: Dict[str, Any]) -> Dict[str, Any]:
    """The per-recipient outcomes of one message, for its sender or management."""
    from core.participant_inbox import safe_name
    rows = await db[COLLECTION].find({"message_id": message["id"]}, {"_id": 0}).to_list(None)
    names = {u["id"]: safe_name(u.get("full_name")) for u in await db.users.find(
        {"id": {"$in": [r["recipient_user_id"] for r in rows]}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(None)}
    recipients: List[Dict[str, Any]] = []
    counts = {"recipients": 0, "available": 0, "not_available": 0, "guardian_instead": 0,
              "notified": 0, "not_notified": 0, "acknowledged": 0}
    from core import message_ack_required  # FF-28-R009 PR 2 (switched): who was asked against who has acknowledged
    asked = message_ack_required.requested(message)
    tally = {"requested": 0, "acknowledged": 0, "outstanding": 0}
    for row in sorted(rows, key=lambda r: names.get(r["recipient_user_id"], "Member").lower()):
        uid = row["recipient_user_id"]
        acknowledged_at = _acknowledged(message, uid)
        notice = row.get("notice")
        actions = [ACTIONS[row["in_app"]]] if row["in_app"] in ACTIONS else []
        if notice == "not_notified_preference":
            actions.append(ACTIONS["not_notified_preference"])
        # The row's place in this list: nothing a reader could match back to a person.
        recipients.append({"key": str(len(recipients)), "name": names.get(uid, "Member"),
                           "in_app": row["in_app"], "notice": notice, "acknowledged_at": acknowledged_at,
                           "actions": actions})
        if asked:
            state = message_ack_required.outcome_state(acknowledged_at, row)
            recipients[-1]["acknowledgment"] = state
            if state != "not_counted":
                tally["requested"] += 1
                tally[state] += 1
        counts["recipients"] += 1
        counts[row["in_app"]] = counts.get(row["in_app"], 0) + 1
        if notice == "notified":
            counts["notified"] += 1
        elif notice == "not_notified_preference":
            counts["not_notified"] += 1
        if acknowledged_at:
            counts["acknowledged"] += 1
    scope = _scope(message, bool(rows))
    out = {"message_id": message["id"], "recorded": bool(rows), "scope": scope, "scope_note": SCOPE_NOTES.get(scope),
           "counts": counts, "recipients": recipients,
           "channels_note": "Email and text are not sent for messages; people read them in EquineSync."}
    if asked:
        out["acknowledgment"] = tally
    return out


def register_routes(router, db, get_current_user) -> None:
    @router.get("/messages/{message_id}/outcomes")
    async def message_outcomes(message_id: str, user=Depends(get_current_user)):
        from core import barn_scope
        from core.provider_access import PROVIDER_ROLES
        from core.tenancy import resolve_barn_id
        unavailable = HTTPException(404, UNAVAILABLE, headers=PRIVATE)
        row = await db.messages.find_one({"id": message_id}, {"_id": 0})
        if not row or row.get("deleted_at"):
            raise unavailable
        in_barn = row.get("barn_id") == resolve_barn_id(user)
        # A sender who has left the barn has lost the message with it; a
        # provider's message lives in the horse's barn, never their own.
        sender = row.get("from_user_id") == user.get("id") and (in_barn or barn_scope.role_of(user) in PROVIDER_ROLES)
        management = barn_scope.is_barn_management(user) and in_barn
        if not (sender or management):
            raise unavailable
        return JSONResponse(await view(db, row), headers=PRIVATE)
