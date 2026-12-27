"""FF-40-R007: a critical notice's urgent text, behind ``RELIABILITY_FEATURES=sms_notices`` (off by default).

The row: "Email, urgent SMS and push adapters consume authorized recipient/channel envelopes. Domain policy,
consent/STOP status and current guardian routing are rechecked before dispatch; queue accepted is not delivered.
Disabled adapter returns unavailable and preserves retry-safe intent." The lead's answers on #2398 (8128541380):

- **Which notices:** critical-priority ones only (``payload_snapshot.priority == "critical"``), at any hour.
- **Rechecked before dispatch:** the route is resolved here, on each pass, just before the sends, through the same
  chokepoint every email and text goes through (``minor_communication.resolve_delivery_recipients``, channel
  ``sms``). Its SMS address is the person's stored consent as it stands at that moment: enabled, ``opted_in`` and a
  number (``minor_communication._address_for``). A STOP that landed after the notice was built has already turned
  that off, so it wins. The guardian route is read in the same call: an under-13 recipient's guardians stand in, a
  13 to 17 recipient's are copied where the rules say, and a restricted pair is held, each guardian on their own
  consent.
- **Queue accepted is not delivered:** ``accepted`` is Twilio taking the text. Nothing records that it reached a
  phone, and no screen reads these rows yet (``delivery_ledger_view`` reads email, inbox and push only).
- **Disabled adapter:** with sending off (``TWILIO_SMS_ENABLED``) or Twilio not configured, each text the route
  allows is recorded ``not_configured`` under its stable operation id, and nothing is sent. That record is final:
  turning sending on later never sends an old critical notice; a fresh notice gets its own pass.

One record per notice, person and channel, in ``notifications.DELIVERY_COLLECTION`` under
``notifications._delivery_key(event, person, "sms")``, which is also its ``operation_id``. A retry never texts twice:
``accepted``, ``outcome_unknown`` and ``not_configured`` are final, and a record left ``sending`` by a pass that
stopped part way becomes ``outcome_unknown``, never a second send. ``failed`` (Twilio refused it) may be tried again
on a later pass of the same notice. ``held`` and ``not_sent`` say why no text went.

The record keeps no phone number and no text: the person, the state, its reason, and a digest of Twilio's message id.
"""
from __future__ import annotations

import logging
import os
import uuid
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Iterable, Mapping, Optional, Tuple

import httpx
from pymongo.errors import DuplicateKeyError

from core import reliability_features

logger = logging.getLogger(__name__)

CHANNEL = "sms"
TEMPLATE = "task_event_notice"   # the dispatcher's own template, on the notice allowlist, as its email uses
# The one sentence every text says. Nothing of the notice itself goes in a text. On the words card before it lands.
BODY = "EquineSync: You have an urgent notice. Open EquineSync to read it. Reply STOP to opt out. Reply HELP for help."

ACCEPTED = "accepted"
SENDING = "sending"
FAILED = "failed"
UNKNOWN = "outcome_unknown"
HELD = "held"
NOT_SENT = "not_sent"
NOT_CONFIGURED = "not_configured"
FINAL = (ACCEPTED, SENDING, UNKNOWN, NOT_CONFIGURED)   # never sent again
SENDING_OFF = "sending_off"
TWILIO_NOT_CONFIGURED = "twilio_not_configured"
TIMEOUT_SECONDS = 15

Send = Callable[[str, str], Awaitable[Tuple[str, Dict[str, Any]]]]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_critical(event: Mapping[str, Any]) -> bool:
    return (event.get("payload_snapshot") or {}).get("priority") == "critical"


def unavailable() -> Optional[str]:
    """Why no text can be handed to Twilio now, or None when it can."""
    import notifications as N   # call time: notifications imports the routes that import core modules
    if not N._sms_send_enabled():
        return SENDING_OFF
    if not N._is_sms_configured():
        return TWILIO_NOT_CONFIGURED
    return None


async def twilio_send(phone: str, body: str, *, transport: Optional[httpx.AsyncBaseTransport] = None
                      ) -> Tuple[str, Dict[str, Any]]:
    """Hand one text to Twilio. The state is what Twilio answered, never more:
    ``accepted`` (a 2xx; only a digest of its message id is kept), ``failed`` (a refusal, or Twilio unreachable
    before anything was handed over) or ``outcome_unknown`` (no answer, or a 5xx: it may have been taken)."""
    import notifications as N
    data = {"To": phone, "MessagingServiceSid": os.environ["TWILIO_MESSAGING_SERVICE_SID"], "Body": body}
    if os.environ.get("TWILIO_STATUS_CALLBACK_URL"):
        data["StatusCallback"] = os.environ["TWILIO_STATUS_CALLBACK_URL"]
    url = f"https://api.twilio.com/2010-04-01/Accounts/{os.environ['TWILIO_ACCOUNT_SID']}/Messages.json"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=transport) as client:
            resp = await client.post(url, data=data, auth=N._twilio_basic_auth())
    except httpx.ConnectError:
        return FAILED, {"reason": "twilio_unreachable"}
    except httpx.HTTPError:
        return UNKNOWN, {"reason": "no_answer"}
    if 200 <= resp.status_code < 300:
        try:
            sid = (resp.json() or {}).get("sid")
        except ValueError:
            sid = None
        return ACCEPTED, {"provider_status": resp.status_code, "provider_sid_digest": N._hash_value(sid)}
    if resp.status_code >= 500:
        return UNKNOWN, {"provider_status": resp.status_code}
    return FAILED, {"provider_status": resp.status_code}


def _key(event: Mapping[str, Any], user_id: str) -> str:
    import notifications as N
    return N._delivery_key(event["id"], user_id, CHANNEL)


def _collection(db):
    import notifications as N
    return db[N.DELIVERY_COLLECTION]


def _on_insert(event, user_id, key, kind, now):
    return {"event_id": event["id"], "user_id": user_id, "channel": CHANNEL, "operation_id": key,
            "delivery_kind": kind, "created_at": now}


async def _note(db, event, user_id: str, state: str, *, reason: str, kind: Optional[str] = None) -> bool:
    """Record why no text went (held, not_sent, not_configured), unless a final record is already there."""
    key, now = _key(event, user_id), _now()
    try:
        result = await _collection(db).update_one(
            {"_id": key, "state": {"$nin": list(FINAL)}},
            {"$set": {"state": state, "reason": reason, "updated_at": now},
             "$setOnInsert": _on_insert(event, user_id, key, kind, now)},
            upsert=True)
    except DuplicateKeyError:
        return False   # a final record is there
    return bool(getattr(result, "matched_count", 0) or getattr(result, "upserted_id", None))


async def _send_one(db, event, delivery: Mapping[str, Any], send: Send) -> str:
    user_id, key = delivery["user_id"], _key(event, delivery["user_id"])
    coll, now = _collection(db), _now()
    existing = await coll.find_one({"_id": key}, {"_id": 0, "state": 1})
    state = (existing or {}).get("state")
    if state in (ACCEPTED, UNKNOWN, NOT_CONFIGURED):
        return state
    if state == SENDING:
        # A pass stopped part way: the text may have been handed over. Never send it again.
        await coll.update_one({"_id": key, "state": SENDING}, {"$set": {"state": UNKNOWN, "updated_at": now}})
        return UNKNOWN
    token = uuid.uuid4().hex
    try:
        taken = await coll.update_one(
            {"_id": key, "state": {"$nin": list(FINAL)}},
            {"$set": {"state": SENDING, "attempt_token": token, "updated_at": now},
             "$unset": {"reason": ""},
             "$setOnInsert": _on_insert(event, user_id, key, delivery.get("as"), now),
             "$inc": {"attempts": 1}},
            upsert=True)
    except DuplicateKeyError:
        return UNKNOWN   # another pass holds this text
    if not getattr(taken, "matched_count", 0) and getattr(taken, "upserted_id", None) is None:
        return UNKNOWN
    try:
        outcome, fields = await send(delivery["address"], BODY)
    except Exception:
        logger.exception("sms notice: the send raised for event=%s", event.get("id"))
        outcome, fields = UNKNOWN, {"reason": "send_raised"}   # it may have been handed over
    if outcome not in (ACCEPTED, FAILED, UNKNOWN):
        outcome, fields = UNKNOWN, {"reason": "unrecognised_answer"}
    await coll.update_one({"_id": key, "attempt_token": token},
                          {"$set": {"state": outcome, "updated_at": _now(), **fields}})
    return outcome


async def dispatch(db, event: Mapping[str, Any], recipient_ids: Iterable[Any], *, send: Optional[Send] = None
                   ) -> Dict[str, int]:
    """One pass of a notice's texts: counts by state. Nothing at all while the switch is off or the notice is not
    critical."""
    if not reliability_features.enabled(reliability_features.SMS_NOTICES) or not is_critical(event):
        return {}
    ids = [str(uid) for uid in recipient_ids or () if uid]
    if not ids or not event.get("id"):
        return {}
    import notifications as N
    N._safe_sms_body(BODY)   # the brand, STOP and HELP, no sensitive terms: refused here rather than sent
    from core.minor_communication import HELD_NO_ADDRESS, resolve_delivery_recipients
    actor = None
    if event.get("actor_user_id"):
        actor = await db.users.find_one({"id": event["actor_user_id"]},
                                        {"_id": 0, "id": 1, "barn_id": 1, "role": 1, "minor_status": 1})
    # Read now, just before the sends: consent, STOP and the guardian route as they stand at this moment.
    resolution = await resolve_delivery_recipients(
        db, channel=CHANNEL, recipient_user_ids=ids, source={"kind": "task_event", "id": event["id"]},
        template=TEMPLATE, actor_user=actor)
    counts: Counter = Counter()
    for held in resolution.get("held") or []:
        state = NOT_SENT if held.get("reason") == HELD_NO_ADDRESS else HELD
        if await _note(db, event, str(held["user_id"]), state, reason=held.get("reason") or state):
            counts[state] += 1
    off = unavailable()
    for delivery in resolution.get("deliveries") or []:
        if off:
            if await _note(db, event, str(delivery["user_id"]), NOT_CONFIGURED, reason=off, kind=delivery.get("as")):
                counts[NOT_CONFIGURED] += 1
            continue
        counts[await _send_one(db, event, delivery, send or twilio_send)] += 1
    return dict(counts)
