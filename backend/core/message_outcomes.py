"""What happened for each person a message names (FF-28-R009: "Sending,
provider accepted, evidenced delivered, failed, read and required
acknowledgment are separate ... recipient failure is actionable without false
all-delivered").

One record per (message, recipient), written when the message is sent and
updated only forwards, so a retried send or a repeated dispatch never adds a
second record or moves a state back. Each state is its own field:

* ``in_app``: ``available`` when the read path admitted them at send time
  (core/message_notices.readers, the same functions the inboxes use), else
  ``not_available``; a minor the recipient rules held the message from shows
  as ``guardian_instead`` (the guardians named on the message read it).
* ``notice``: the bell. ``notified`` when the dispatcher wrote their notice,
  ``not_notified_preference`` when their own settings turned it off; unset
  until the dispatcher has decided.
* ``channels``: email and SMS are not live for messages, so each is
  ``not_requested``, with the reason the delivery policy would hold it, if
  any (core/minor_communication.delivery_policy_record). A provider state
  is never implied.
* Acknowledgment is read from the message itself (``read_by`` with its
  correction version, FF-28-R011), so it can never disagree with it.

The sender, and the barn's management (who read the barn's whole inbox),
read these through GET /messages/{id}/outcomes, with counts kept per state
and an action for every recipient the message did not reach.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse

COLLECTION = "message_recipient_outcomes"
CHANNELS = ("email", "sms")
PRIVATE = {"Cache-Control": "no-store, private"}
UNAVAILABLE = "These outcomes are not available here."

# What the sender can do about a recipient the message did not reach.
ACTIONS = {
    "not_available": "They cannot read messages in this barn now. Check that they are a current member here.",
    "guardian_instead": "Their guardian receives this message instead.",
    "not_notified_preference": "They turned off message notices; the message is still in their inbox.",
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
    from). Idempotent: an existing record is left as it is."""
    from core.message_notices import addressees
    admitted = {str(r) for r in readers}
    named = addressees(message)
    held_from = [str(u) for u in ((message.get("minor_recipient_policy") or {}).get("held_from_user_ids") or []) if u]
    written = 0
    for uid in list(dict.fromkeys([*named, *held_from])):
        if uid == str(message.get("from_user_id") or ""):
            continue
        in_app = "available" if uid in admitted else ("guardian_instead" if uid in held_from else "not_available")
        doc = {"_id": outcome_key(message["id"], uid), "message_id": message["id"], "barn_id": message.get("barn_id"),
               "recipient_user_id": uid, "in_app": in_app, "channels": _channel_states(message, uid),
               "recorded_at": _now()}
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


async def view(db, message: Dict[str, Any]) -> Dict[str, Any]:
    """The per-recipient outcomes of one message, for its sender or management."""
    from core.participant_inbox import safe_name
    rows = await db[COLLECTION].find({"message_id": message["id"]}, {"_id": 0}).to_list(500)
    names = {u["id"]: safe_name(u.get("full_name")) for u in await db.users.find(
        {"id": {"$in": [r["recipient_user_id"] for r in rows]}}, {"_id": 0, "id": 1, "full_name": 1}).to_list(500)}
    recipients: List[Dict[str, Any]] = []
    counts = {"recipients": 0, "available": 0, "not_available": 0, "guardian_instead": 0,
              "notified": 0, "not_notified": 0, "acknowledged": 0}
    for row in sorted(rows, key=lambda r: names.get(r["recipient_user_id"], "Member").lower()):
        uid = row["recipient_user_id"]
        acknowledged_at = _acknowledged(message, uid)
        notice = row.get("notice")
        actions = [ACTIONS[row["in_app"]]] if row["in_app"] in ACTIONS else []
        if notice == "not_notified_preference":
            actions.append(ACTIONS["not_notified_preference"])
        channels = {}
        for channel, state in (row.get("channels") or {}).items():
            channels[channel] = {"state": state.get("state"), "held": HOLD_ACTIONS.get(state.get("held_reason"))
                                 if state.get("held_reason") else None}
        recipients.append({"user_id": uid, "name": names.get(uid, "Member"), "in_app": row["in_app"],
                           "notice": notice, "acknowledged_at": acknowledged_at, "channels": channels,
                           "actions": actions})
        counts["recipients"] += 1
        counts[row["in_app"]] = counts.get(row["in_app"], 0) + 1
        if notice == "notified":
            counts["notified"] += 1
        elif notice == "not_notified_preference":
            counts["not_notified"] += 1
        if acknowledged_at:
            counts["acknowledged"] += 1
    return {"message_id": message["id"], "recorded": bool(rows), "counts": counts, "recipients": recipients,
            "channels_note": "Email and text are not sent for messages; people read them in EquineSync."}


def register_routes(router, db, get_current_user) -> None:
    @router.get("/messages/{message_id}/outcomes")
    async def message_outcomes(message_id: str, user=Depends(get_current_user)):
        from core import barn_scope
        from core.tenancy import resolve_barn_id
        unavailable = HTTPException(404, UNAVAILABLE, headers=PRIVATE)
        row = await db.messages.find_one({"id": message_id}, {"_id": 0})
        if not row:
            raise unavailable
        sender = row.get("from_user_id") == user.get("id")
        management = barn_scope.is_barn_management(user) and row.get("barn_id") == resolve_barn_id(user)
        if not (sender or management):
            raise unavailable
        return JSONResponse(await view(db, row), headers=PRIVATE)
