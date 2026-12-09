"""Client-wide broadcasts: send in-app, private replies, accountable handlers.

FF-28-R004 to R007, dormant behind ``COMMS_FEATURES=broadcasts``. Founder row
B37 (27 Oct 2026): a broadcast is delivered in-app at once; email and SMS stay
held until each channel's own staging proof and switch value.

* Sending recomputes the audience (core/broadcast_audiences.py) and needs the
  review token of exactly that recomputed list (FF-28-R005): if anyone joined
  or left since the sender reviewed, the send is refused with the new review.
  A repeated request id returns the broadcast already sent.
* Each recipient gets an inbox notice and a private copy. Recipients never
  see each other; the copy carries no recipient list.
* A reply (FF-28-R006) opens, or reuses, a private thread between that one
  client and the broadcast's current handlers, with the client's required
  guardians when the client is a minor. Nobody else sees it: no default
  access for all staff or management.
* Handlers (FF-28-R007) are the sender at first. The sender or barn
  management may add a current staff member of the barn, or remove a handler
  (at least one stays). Every change is recorded with who, when and why.
  Removal ends future access; what the handler wrote stays in the thread.
* The guardian stop-contact rule (FD-2026-09-20-02) is checked again for a
  handler writing to a minor's thread.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import audit, barn_scope
from core import broadcast_audiences as audiences
from core import minor_communication as minors
from core import minor_contact_restrictions as restrictions
from core.communication_commands import require_active

BROADCASTS = "broadcasts"
RECEIPTS = "broadcast_receipts"
THREADS = "broadcast_threads"
THREAD_MESSAGES = "broadcast_thread_messages"
MAX_SUBJECT = 160
MAX_BODY = 5000
CHANNEL_STATE = {"in_app": "delivered", "email": "held_pending_proof", "sms": "held_pending_proof"}
UNAVAILABLE = "This broadcast is unavailable."
# A delivery renews its lease before every recipient; a lease that has run
# out means the delivering request died or stalled and may be taken over.
RECOVERY_AFTER_SECONDS = 60


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _key(prefix: str, *parts: Any) -> str:
    raw = "\x1f".join(str(p) for p in parts)
    return f"{prefix}_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _text(value: Any, limit: int, label: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > limit:
        raise HTTPException(422, f"{label} must be 1 to {limit} characters.")
    return text


def _fingerprint(barn_id: str, subject: str, body: str, criteria: Dict[str, Any]) -> str:
    raw = json.dumps({"barn": barn_id, "subject": subject, "body": body, "criteria": criteria}, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def _notify(db, user_id: str, *, key: str, event_type: str, title: str, summary: str, link: str,
                  barn_id: str) -> None:
    """An inbox notice in the shape the bell reads, once per key."""
    now = _now()
    from core import in_app_notices  # C47: the one in-app notice writer (call time); already routed: the audience already applied the minor rules
    await in_app_notices.update_one(db, {"_id": key}, {"$setOnInsert": {
        "id": key, "user_id": user_id, "barn_id": barn_id, "event_type": event_type, "category": "communication",
        "title": title, "summary": summary, "link": link, "link_label": "Open", "subject_horse_ids": [],
        "occurred_at": now, "read_at": None, "created_at": now}}, upsert=True, already_routed=True)


def _sender_view(row: Dict[str, Any]) -> Dict[str, Any]:
    return {key: row.get(key) for key in ("id", "subject", "body", "criteria", "recipient_count", "minor_rule",
                                          "held_by_guardian_restriction", "channels", "handler_user_ids",
                                          "handler_history", "sender_user_id", "sender_name", "sent_at",
                                          "delivery_state", "delivered_count", "dropped_count")}


def _handler_view(row: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    """Only the sender sees who a named audience named; other handlers see a count."""
    view = _sender_view(row)
    criteria = dict(view.get("criteria") or {})
    if str(user.get("id")) != row.get("sender_user_id") and "user_ids" in criteria:
        criteria["user_ids"] = None
        criteria["named_count"] = len(row.get("criteria", {}).get("user_ids") or [])
        view["criteria"] = criteria
    return view


def _recipient_view(row: Dict[str, Any], receipt: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": row["id"], "subject": row["subject"], "body": row["body"], "sender_name": row.get("sender_name"),
            "barn_id": row["barn_id"], "sent_at": row["sent_at"], "read_at": receipt.get("read_at")}


# ---- send -------------------------------------------------------------------

def _lease(now: Optional[datetime] = None) -> str:
    return ((now or datetime.now(timezone.utc)) + timedelta(seconds=RECOVERY_AFTER_SECONDS)).isoformat()


async def _deliver(db, row: Dict[str, Any], recipient_ids: List[str], token: str) -> bool:
    """Write every receipt and inbox notice (idempotent keys), renewing this
    delivery's lease before each one, then mark the broadcast delivered. A
    request that has lost its token (another took the delivery over after it
    stalled) stops at once, so it never delivers to someone the takeover left
    out. Returns whether this request finished the delivery. Counts come from
    the receipts that exist, so they match what recipients see."""
    bid, barn_id, now = row["id"], row["barn_id"], row["sent_at"]
    for uid in recipient_ids:
        renewed = await db[BROADCASTS].update_one({"_id": bid, "delivery_token": token},
                                                  {"$set": {"delivery_lease_until": _lease()}})
        if getattr(renewed, "matched_count", 0) != 1:
            return False
        await db[RECEIPTS].update_one({"_id": _key("bcr", bid, uid)}, {"$setOnInsert": {
            "broadcast_id": bid, "user_id": uid, "barn_id": barn_id, "delivered_at": now, "read_at": None}},
            upsert=True)
        await _notify(db, uid, key=_key("ntf", bid, uid), event_type="broadcast.received", barn_id=barn_id,
                      title=row["subject"], summary=f"{row['sender_name']}: {row['subject']}",
                      link=f"/broadcasts/received/{bid}")
    return await _finish(db, row, token, "delivered")


async def _finish(db, row: Dict[str, Any], token: str, state: str) -> bool:
    delivered = await db[RECEIPTS].count_documents({"broadcast_id": row["id"]})
    stored = row.get("recipient_ids") or []
    done = await db[BROADCASTS].update_one({"_id": row["id"], "delivery_token": token}, {"$set": {
        "delivery_state": state, "delivered_count": delivered, "dropped_count": max(len(stored) - delivered, 0)},
        "$unset": {"delivery_token": "", "delivery_lease_until": ""}})
    return getattr(done, "matched_count", 0) == 1


async def _audit_sent(db, user: Dict[str, Any], row: Dict[str, Any], *, action: str = "broadcast.sent") -> None:
    await audit.record(action=action, user=user, resource_type="broadcast", resource_id=row["id"], _db=db,
                       metadata={"recipient_count": row["recipient_count"], "criteria_kind": row["criteria"]["kind"],
                                 "delivered_count": row.get("delivered_count"), "dropped_count": row.get("dropped_count"),
                                 "minor_rule": row.get("minor_rule"),
                                 "held_by_guardian_restriction": row.get("held_by_guardian_restriction")})


async def _existing(db, user: Dict[str, Any], bid: str, fingerprint: str) -> Optional[Dict[str, Any]]:
    """The broadcast this request id already made, finishing it if its
    delivery was interrupted. A delivery holds a token and a lease it renews
    as it goes; only once that lease has run out (the request died or stalled)
    may a retry claim the delivery, whether it was delivering or recovering.
    A duplicate request during a live delivery just returns the broadcast."""
    row = await db[BROADCASTS].find_one({"_id": bid})
    if not row:
        return None
    if row.get("fingerprint") != fingerprint:
        raise HTTPException(409, "This request id was already used for a different broadcast.")
    if row.get("delivery_state") in ("delivering", "recovering"):
        token = _key("dlv", bid, datetime.now(timezone.utc).isoformat())
        claimed = await db[BROADCASTS].update_one(
            {"_id": bid, "delivery_state": {"$in": ["delivering", "recovering"]},
             "delivery_lease_until": {"$lte": datetime.now(timezone.utc).isoformat()}},
            {"$set": {"delivery_state": "recovering", "delivery_token": token, "delivery_lease_until": _lease()}})
        if getattr(claimed, "matched_count", 0) == 1:
            await _recover(db, user, row, token)
        row = await db[BROADCASTS].find_one({"_id": bid})
    row.pop("_id", None)
    return _sender_view(row)


async def _recover(db, user: Dict[str, Any], row: Dict[str, Any], token: str) -> None:
    """Finish an interrupted send only to stored recipients who are still in
    the audience now. If the audience cannot be computed any more (the
    sender's role changed, or it grew past its bounds) the rest of the send
    is abandoned, on the record, rather than delivered unchecked. Any other
    failure leaves the lease to run out, so a later retry can claim it."""
    stored = row.get("recipient_ids") or []
    try:
        current = await audiences.compute(db, user, row["barn_id"], row["criteria"])
    except HTTPException:
        if await _finish(db, row, token, "abandoned"):
            await _audit_sent(db, user, await db[BROADCASTS].find_one({"_id": row["id"]}),
                              action="broadcast.delivery_abandoned")
        return
    still = {r["user_id"] for r in current["recipients"]}
    if await _deliver(db, row, [u for u in stored if u in still], token):
        await _audit_sent(db, user, await db[BROADCASTS].find_one({"_id": row["id"]}))


async def send(db, user: Dict[str, Any], barn_id: str, *, subject: Any, body: Any, criteria: Any,
               reviewed_token: str, request_id: str) -> Dict[str, Any]:
    subject, body = _text(subject, MAX_SUBJECT, "Subject"), _text(body, MAX_BODY, "Message")
    criteria = audiences.normalize_criteria(criteria)
    bid = _key("bc", barn_id, user.get("id"), request_id)
    fingerprint = _fingerprint(barn_id, subject, body, criteria)
    existing = await _existing(db, user, bid, fingerprint)
    if existing:
        return existing
    review = await audiences.compute(db, user, barn_id, criteria)
    if reviewed_token != review["review_token"]:
        raise HTTPException(409, {"code": "audience_changed", "message": "The audience changed. Review it again.",
                                  "review": review})
    recipients = [r["user_id"] for r in review["recipients"]]
    if not recipients:
        raise HTTPException(422, "No one is in this audience.")
    now = _now()
    sender = str(user.get("id"))
    row = {"_id": bid, "id": bid, "barn_id": barn_id, "sender_user_id": sender,
           "sender_name": user.get("full_name") or "Your barn", "subject": subject, "body": body,
           "criteria": criteria, "request_id": request_id, "fingerprint": fingerprint,
           "recipient_ids": recipients, "delivery_state": "delivering",
           "delivery_token": _key("dlv", bid, now), "delivery_lease_until": _lease(),
           "recipient_count": len(recipients), "minor_rule": review["minor_rule"],
           "held_by_guardian_restriction": review["held_by_guardian_restriction"],
           "channels": dict(CHANNEL_STATE), "handler_user_ids": [sender],
           "handler_history": [{"action": "add", "user_id": sender, "by": sender, "at": now, "reason": "sender"}],
           "sent_at": now}
    try:
        await db[BROADCASTS].insert_one(dict(row))
    except DuplicateKeyError:
        return await _existing(db, user, bid, fingerprint)
    if await _deliver(db, row, recipients, row["delivery_token"]):
        await _audit_sent(db, user, await db[BROADCASTS].find_one({"_id": bid}))
    row = await db[BROADCASTS].find_one({"_id": bid})
    row.pop("_id")
    return _sender_view(row)


# ---- reads ------------------------------------------------------------------

async def received(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    receipts = await db[RECEIPTS].find({"user_id": user.get("id")}, {"_id": 0}).sort("delivered_at", -1).to_list(200)
    by_id = {r["broadcast_id"]: r for r in receipts}
    rows = await db[BROADCASTS].find({"id": {"$in": list(by_id)}}, {"_id": 0}).sort("sent_at", -1).to_list(200)
    return [_recipient_view(row, by_id[row["id"]]) for row in rows]


async def received_one(db, user: Dict[str, Any], broadcast_id: str) -> Dict[str, Any]:
    receipt = await db[RECEIPTS].find_one({"_id": _key("bcr", broadcast_id, user.get("id"))}, {"_id": 0})
    row = await db[BROADCASTS].find_one({"id": broadcast_id}, {"_id": 0}) if receipt else None
    if not row:
        raise HTTPException(404, UNAVAILABLE)
    if not receipt.get("read_at"):
        receipt["read_at"] = _now()
        await db[RECEIPTS].update_one({"_id": _key("bcr", broadcast_id, user.get("id")), "read_at": None},
                                      {"$set": {"read_at": receipt["read_at"]}})
    return _recipient_view(row, receipt)


async def _handled(db, user: Dict[str, Any], barn_id: str, broadcast_id: str) -> Dict[str, Any]:
    row = await db[BROADCASTS].find_one({"id": broadcast_id, "barn_id": barn_id}, {"_id": 0})
    if not row or str(user.get("id")) not in (row.get("handler_user_ids") or []):
        raise HTTPException(404, UNAVAILABLE)
    return row


async def _account_current(db, user_id: Any) -> bool:
    """The account can sign in at all (a suspended or ended one reads nothing: get_current_user refuses it)."""
    from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, principal_is_current
    return principal_is_current(await db.users.find_one({"id": user_id}, PRINCIPAL_STATUS_PROJECTION,
                                                        sort=[("_id", 1)]))


async def _staff_row_here(db, user_id: Any, barn_id: str) -> bool:
    """An active staff membership row in this barn: the fact a handler's reads rest on (_require_current_staff)."""
    rows = await db.account_memberships.find({
        "user_id": user_id, "account_type": "facility", **audiences.placed_at(barn_id),
        "membership_status": "active", "role": {"$in": sorted(barn_scope.BARN_STAFF_ROLES)}},
        {"_id": 0, "role_status": 1}).to_list(10)
    return any(str(r.get("role_status") or "active").lower() == "active" for r in rows)


async def _require_current_staff(db, user: Dict[str, Any], barn_id: str) -> None:
    """A handler acts only while they are current staff of the barn."""
    require_active(user)
    barn_scope.require_barn_staff(user, UNAVAILABLE)
    if not await _staff_row_here(db, user.get("id"), barn_id):
        raise HTTPException(404, UNAVAILABLE)


async def handled(db, user: Dict[str, Any], barn_id: str) -> List[Dict[str, Any]]:
    await _require_current_staff(db, user, barn_id)
    rows = await db[BROADCASTS].find({"barn_id": barn_id, "handler_user_ids": user.get("id")},
                                     {"_id": 0}).sort("sent_at", -1).to_list(200)
    out = []
    for row in rows:
        view = _handler_view(row, user)
        view["read_count"] = await db[RECEIPTS].count_documents({"broadcast_id": row["id"], "read_at": {"$ne": None}})
        view["thread_count"] = await db[THREADS].count_documents({"broadcast_id": row["id"]})
        out.append(view)
    return out


# ---- handlers (FF-28-R007) ----------------------------------------------------

async def change_handler(db, user: Dict[str, Any], barn_id: str, broadcast_id: str, *, target_user_id: str,
                         action: str, reason: Any) -> Dict[str, Any]:
    await _require_current_staff(db, user, barn_id)
    row = await db[BROADCASTS].find_one({"id": broadcast_id, "barn_id": barn_id}, {"_id": 0})
    if not row:
        raise HTTPException(404, UNAVAILABLE)
    actor = str(user.get("id"))
    if actor != row["sender_user_id"] and not barn_scope.is_barn_management(user):
        raise HTTPException(403, "Only the sender or barn management changes who handles replies.")
    reason = _text(reason, 300, "Reason")
    handlers = list(row.get("handler_user_ids") or [])
    if action == "add":
        if not await audiences.current_staff(db, barn_id, only=[target_user_id]):
            raise HTTPException(422, "Choose a current staff member of this barn.")
        if target_user_id in handlers:
            return _handler_view(row, user)
        update = {"$push": {"handler_user_ids": target_user_id}}
    elif action == "remove":
        if target_user_id not in handlers:
            raise HTTPException(404, "That person does not handle this broadcast.")
        if len(handlers) == 1:
            raise HTTPException(422, "Add another handler before removing the last one.")
        update = {"$pull": {"handler_user_ids": target_user_id}}
    else:
        raise HTTPException(422, "Action must be add or remove.")
    entry = {"action": action, "user_id": target_user_id, "by": actor, "at": _now(), "reason": reason}
    update.setdefault("$push", {})
    update["$push"] = {**update["$push"], "handler_history": entry}
    written = await db[BROADCASTS].update_one({"id": broadcast_id, "handler_user_ids": row.get("handler_user_ids")},
                                              update)
    if getattr(written, "matched_count", 0) != 1:
        raise HTTPException(409, "Handlers changed meanwhile. Reload and try again.")
    await audit.record(action=f"broadcast.handler_{'added' if action == 'add' else 'removed'}", user=user,
                       resource_type="broadcast", resource_id=broadcast_id, _db=db,
                       metadata={"target_user_id": target_user_id})
    return _handler_view(await db[BROADCASTS].find_one({"id": broadcast_id}, {"_id": 0}), user)


# ---- private replies (FF-28-R006) ---------------------------------------------

async def _guardians_for(db, barn_id: str, client_user_id: str) -> List[str]:
    resolved = await minors.resolve_minor_recipients(db, barn_id=barn_id, user_ids=[client_user_id])
    return sorted({g for r in resolved for g in (r.get("guardian_user_ids") or [])})


def _thread_view(thread: Dict[str, Any], messages: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"id": thread["id"], "broadcast_id": thread["broadcast_id"], "subject": thread.get("subject"),
            "client_user_id": thread["client_user_id"], "created_at": thread["created_at"],
            "messages": [{key: m.get(key) for key in ("id", "author_user_id", "author_name", "body", "created_at")}
                         for m in messages]}


async def _post(db, thread: Dict[str, Any], user: Dict[str, Any], body: str, request_id: str):
    """Write one message (idempotent per author and request id). Returns
    (message, created)."""
    mid = _key("bcm", thread["id"], user.get("id"), request_id)
    message = {"_id": mid, "id": mid, "thread_id": thread["id"], "author_user_id": str(user.get("id")),
               "author_name": user.get("full_name") or "", "body": body, "created_at": _now()}
    try:
        await db[THREAD_MESSAGES].insert_one(dict(message))
    except DuplicateKeyError:
        message = await db[THREAD_MESSAGES].find_one({"_id": mid})
        if message.get("body") != body:
            raise HTTPException(409, "This request id was already used for a different reply.") from None
        return message, False
    return message, True


async def _notify_reply(db, thread: Dict[str, Any], broadcast: Dict[str, Any], message: Dict[str, Any],
                        author: str) -> None:
    for uid in set(await _audience_of(db, thread, broadcast)) - {author}:
        await _notify(db, uid, key=_key("ntf", message["id"], uid), event_type="broadcast.reply",
                      barn_id=broadcast["barn_id"], title=broadcast["subject"],
                      summary=f"A reply to \"{broadcast['subject']}\"", link=f"/broadcast-threads/{thread['id']}")


async def _still_reachable(db, user_id: str, barn_id: str) -> bool:
    """FF-28-R008: a client whose place in the barn ended cannot write through
    an old broadcast. A current client of the barn, or a current guardian of a
    student there, still can."""
    if await audiences._facility_clients(db, barn_id, only=[user_id]):
        return True
    links = [l for l in await restrictions.active_guardian_links_for(db, user_id) if l.get("barn_id") == barn_id]
    students = [l.get("student_profile_id") for l in links if l.get("student_profile_id")]
    if not students:
        return False
    profiles = await db.student_profiles.find({"id": {"$in": students}}, {"_id": 0}).to_list(50)
    linked = await db.users.find({"student_profile_id": {"$in": students}}, {"_id": 0, "id": 1}).to_list(50)
    student_users = audiences._ids([*(p.get(f) for p in profiles for f in ("user_id", *audiences.RIDER_USER_FIELDS)),
                                    *(u.get("id") for u in linked)])
    # The guardian is reachable through a student who is still a client here.
    return bool(student_users) and bool(await audiences._facility_clients(db, barn_id, only=student_users))


async def _refuse_if_blocked(db, broadcast: Dict[str, Any], thread_id: str, author: str, request_id: str, *,
                             readers=None, thread: Optional[Dict[str, Any]] = None) -> None:
    """FF-28-R008 (dormant, COMMS_FEATURES=contact_blocks): a new message in a thread read by someone who has blocked
    its author gets the neutral refusal. A retry of one already written is answered as before. ``readers``: who will
    read it, or ``thread``'s audience now."""
    from core import contact_blocks
    if not contact_blocks.enabled():
        return
    if await db[THREAD_MESSAGES].find_one({"_id": _key("bcm", thread_id, author, request_id)}, {"_id": 1}):
        return
    if readers is None:
        readers = await _audience_of(db, thread, broadcast)
    blocked = await contact_blocks.blocked_among(db, barn_id=broadcast["barn_id"], sender_id=author,
                                                 recipient_ids=readers)
    handlers = set(broadcast.get("handler_user_ids") or [])
    for uid in blocked:
        # A handler reads the thread only while their account is current and thread_detail's own staff check holds
        # (the same rows); one who no longer does reads nothing, so their block reaches nothing.
        if uid not in handlers or (await _account_current(db, uid)
                                   and await _staff_row_here(db, uid, broadcast["barn_id"])):
            raise contact_blocks.refusal()


async def _audience_of(db, thread: Dict[str, Any], broadcast: Dict[str, Any]) -> List[str]:
    """Who may read this thread now: the client, current handlers, and the
    client's guardians as of now (never a stale snapshot)."""
    guardians = await _guardians_for(db, broadcast["barn_id"], thread["client_user_id"])
    return sorted({thread["client_user_id"], *(broadcast.get("handler_user_ids") or []), *guardians})


async def reply_as_recipient(db, user: Dict[str, Any], broadcast_id: str, *, body: Any,
                             request_id: str) -> Dict[str, Any]:
    require_active(user)
    body = _text(body, MAX_BODY, "Reply")
    receipt = await db[RECEIPTS].find_one({"_id": _key("bcr", broadcast_id, user.get("id"))}, {"_id": 0})
    broadcast = await db[BROADCASTS].find_one({"id": broadcast_id}, {"_id": 0}) if receipt else None
    if not broadcast:
        raise HTTPException(404, UNAVAILABLE)
    client = str(user.get("id"))
    if not await _still_reachable(db, client, broadcast["barn_id"]):
        raise HTTPException(403, "You can no longer reply to this broadcast.")
    tid = _key("bct", broadcast_id, client)
    guardians = await _guardians_for(db, broadcast["barn_id"], client)
    await _refuse_if_blocked(db, broadcast, tid, client, request_id,
                             readers={client, *(broadcast.get("handler_user_ids") or []), *guardians})
    now = _now()
    await db[THREADS].update_one({"_id": tid}, {
        "$setOnInsert": {"id": tid, "broadcast_id": broadcast_id, "barn_id": broadcast["barn_id"],
                         "client_user_id": client, "subject": broadcast["subject"], "created_at": now},
        "$set": {"guardian_user_ids": guardians, "updated_at": now}}, upsert=True)
    thread = await db[THREADS].find_one({"_id": tid}, {"_id": 0})
    message, _created = await _post(db, thread, user, body, request_id)
    # Idempotent per message: a retry after a crash fills in any missing notice.
    await _notify_reply(db, thread, broadcast, message, client)
    return await thread_detail(db, user, tid)


async def thread_detail(db, user: Dict[str, Any], thread_id: str) -> Dict[str, Any]:
    thread = await db[THREADS].find_one({"id": thread_id}, {"_id": 0})
    broadcast = await db[BROADCASTS].find_one({"id": thread["broadcast_id"]}, {"_id": 0}) if thread else None
    uid = str(user.get("id"))
    if not broadcast or uid not in await _audience_of(db, thread, broadcast):
        raise HTTPException(404, UNAVAILABLE)
    if uid in (broadcast.get("handler_user_ids") or []):
        await _require_current_staff(db, user, broadcast["barn_id"])
    elif uid != thread["client_user_id"]:
        # A guardian reads only while they are still the client's guardian.
        if uid not in await _guardians_for(db, broadcast["barn_id"], thread["client_user_id"]):
            raise HTTPException(404, UNAVAILABLE)
    messages = await db[THREAD_MESSAGES].find({"thread_id": thread_id}, {"_id": 0}).sort("created_at", 1).to_list(500)
    return _thread_view(thread, messages)


async def threads_for(db, user: Dict[str, Any], broadcast_id: Optional[str] = None) -> List[Dict[str, Any]]:
    uid = str(user.get("id"))
    handled_rows = await db[BROADCASTS].find({"handler_user_ids": uid}, {"_id": 0, "id": 1, "barn_id": 1}).to_list(500)
    current_barns = set()
    for barn in {row["barn_id"] for row in handled_rows}:
        try:
            await _require_current_staff(db, user, barn)
            current_barns.add(barn)
        except HTTPException:
            continue
    handled_ids = [row["id"] for row in handled_rows if row["barn_id"] in current_barns]
    clauses: List[Dict[str, Any]] = [{"client_user_id": uid}, {"guardian_user_ids": uid}]
    if handled_ids:
        clauses.append({"broadcast_id": {"$in": handled_ids}})
    query: Dict[str, Any] = {"$or": clauses}
    if broadcast_id:
        query = {"$and": [query, {"broadcast_id": broadcast_id}]}
    rows = await db[THREADS].find(query, {"_id": 0}).sort("updated_at", -1).to_list(200)
    out = []
    for r in rows:
        if r["client_user_id"] != uid and r["broadcast_id"] not in handled_ids:
            # Listed as a guardian: only while they are still the client's guardian.
            if uid not in await _guardians_for(db, r["barn_id"], r["client_user_id"]):
                continue
        out.append({key: r.get(key) for key in ("id", "broadcast_id", "subject", "client_user_id", "created_at",
                                                 "updated_at")})
    return out


async def reply_in_thread(db, user: Dict[str, Any], thread_id: str, *, body: Any, request_id: str) -> Dict[str, Any]:
    require_active(user)
    body = _text(body, MAX_BODY, "Reply")
    thread = await db[THREADS].find_one({"id": thread_id}, {"_id": 0})
    broadcast = await db[BROADCASTS].find_one({"id": thread["broadcast_id"]}, {"_id": 0}) if thread else None
    uid = str(user.get("id"))
    if not broadcast or uid not in await _audience_of(db, thread, broadcast):
        raise HTTPException(404, UNAVAILABLE)
    if uid in (broadcast.get("handler_user_ids") or []):
        await _require_current_staff(db, user, broadcast["barn_id"])
        # A handler writing to a minor's thread honours a guardian stop-contact request.
        resolved = await minors.resolve_minor_recipients(db, barn_id=broadcast["barn_id"],
                                                          user_ids=[thread["client_user_id"]])
        await restrictions.enforce_for_sender(db, actor_user=user, resolved=resolved)
        # Founder C47: only a trainer, or management who runs a training program, writes to a minor.
        from core import minor_sender_policy
        await minor_sender_policy.require_may_message(db, barn_id=broadcast["barn_id"], user=user,
                                                      minors=minor_sender_policy.minors_among(resolved, uid))
        # The minor rule as at send: never to a minor alone or to a guardian-only minor.
        for item in resolved:
            if item.get("rule") == minors.RULE_GUARDIAN_ONLY or not item.get("guardian_user_ids"):
                raise HTTPException(403, "This client can now be reached only through their guardians.")
    elif uid != thread["client_user_id"]:
        # In the audience and neither handler nor client: a current guardian (live check above).
        pass
    elif not await _still_reachable(db, uid, broadcast["barn_id"]):
        raise HTTPException(403, "You can no longer reply to this broadcast.")
    await _refuse_if_blocked(db, broadcast, thread["id"], uid, request_id, thread=thread)
    message, created = await _post(db, thread, user, body, request_id)
    if created:
        await db[THREADS].update_one({"id": thread_id}, {"$set": {"updated_at": _now()}})
    await _notify_reply(db, thread, broadcast, message, uid)
    return await thread_detail(db, user, thread_id)
