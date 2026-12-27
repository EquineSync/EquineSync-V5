"""FF-29-R011 PR 1: evidenced delivery of a notification email, kept apart from the email service accepting it.

Behind ``COMMS_FEATURES=email_delivery_evidence``, and only with ``dispatch_ledger`` on as well, since the evidence is
kept on the dispatcher's delivery ledger (``notifications.DELIVERY_COLLECTION``).

The row (the lead, 8128195844): "Track independently in-app creation, email/provider acceptance, evidenced delivery
and human read/ack. A successful channel never erases another permanent failure or missing guardian route."

- **Acceptance stays the mailer's answer.** A ledger row's ``state`` is still what the mailer answered
  (``notifications._email_outcome``). Nothing here changes it.
- **Binding.** When an email is accepted, its ledger row keeps the email service's message id and a digest of the one
  address it went to (``bind``), and ``notification_email_messages`` maps that message id to the row. A message id
  already mapped to another row is held: no event for it is ever recorded.
- **Evidence.** Only a signed ``email.delivered`` or ``email.bounced`` event (routes/notification_email_webhook.py)
  whose message id is mapped to a row, for exactly one recipient whose digest is that row's, on a row the service
  accepted, records ``evidence_delivered_at`` or ``evidence_bounced_at``: the first time each is seen, never
  overwritten. A row with both reads ``conflicting``. Anything else is ignored and writes nothing but the event's own
  receipt, so a replayed event changes nothing.
- **Nothing else counts.** An in-app notice, its read or a push never says an email was delivered, and a delivered
  email never covers another recipient's failure or a notice held because no guardian could receive it: each is
  counted on its own line (core/delivery_ledger_view.py).

No address is stored: only its sha256 digest, as core/invoice_email_delivery does.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from pymongo.errors import DuplicateKeyError

MESSAGES = "notification_email_messages"
EVENTS = "notification_email_events"
KINDS = {"email.delivered": "delivered", "email.bounced": "bounced"}
FIELD = {"delivered": "evidence_delivered_at", "bounced": "evidence_bounced_at"}
DELIVERED, BOUNCED, CONFLICTING = "delivered", "bounced", "conflicting"


def enabled() -> bool:
    from core import comms_features
    return (comms_features.enabled(comms_features.EMAIL_DELIVERY_EVIDENCE)
            and comms_features.enabled("dispatch_ledger"))


def digest_address(address: Any) -> Optional[str]:
    if not isinstance(address, str) or not address.strip() or len(address) > 320:
        return None
    return hashlib.sha256(address.strip().casefold().encode()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def bind(db, collection: str, key: str, provider_id: Any, address: Any) -> bool:
    """Keep the accepted email's message id and address digest on its ledger row, and map the id to the row. Never
    raises: the email has gone either way, and an unbound row simply never shows evidence."""
    digest = digest_address(address)
    if not enabled() or not isinstance(provider_id, str) or not 1 <= len(provider_id) <= 200 or digest is None:
        return False
    try:
        try:
            await db[MESSAGES].insert_one({"_id": provider_id, "delivery_key": key, "recipient_digest": digest,
                                           "created_at": _now()})
        except DuplicateKeyError:
            mapped = await db[MESSAGES].find_one({"_id": provider_id}) or {}
            if mapped.get("delivery_key") != key:
                # One message id for two rows: neither can be told apart, so no event for it is recorded.
                await db[MESSAGES].update_one({"_id": provider_id}, {"$set": {"correlation_held": True}})
                return False
        await db[collection].update_one({"_id": key}, {"$set": {"provider_message_id": provider_id,
                                                                 "recipient_digest": digest}})
        return True
    except Exception:  # noqa: BLE001 - logged by the caller's logger; the send itself already stands
        import logging
        logging.getLogger(__name__).exception("could not bind a notification email to its delivery row")
        return False


def parse_event(payload: Any, event_id: Any, body_digest: str) -> Optional[Dict[str, Any]]:
    """The fields of a delivery event this records, or None for every other kind. Raises ValueError on a malformed
    one of these kinds."""
    kind = payload.get("type") if isinstance(payload, dict) else None
    if kind not in KINDS:
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("Invalid event")
    provider_id = data.get("email_id")
    if not isinstance(provider_id, str) or not 1 <= len(provider_id) <= 200:
        raise ValueError("Invalid message identity")
    created = payload.get("created_at")
    if not isinstance(created, str):
        raise ValueError("Invalid event time")
    instant = datetime.fromisoformat(created.replace("Z", "+00:00"))
    if instant.tzinfo is None:
        raise ValueError("Unqualified event time")
    recipients = data.get("to")
    # Each notification email goes to one address; an event naming several can't say which one this was.
    recipient = digest_address(recipients[0]) if isinstance(recipients, list) and len(recipients) == 1 else None
    return {"_id": event_id, "body_sha256": body_digest, "kind": KINDS[kind],
            "event_at": instant.astimezone(timezone.utc).isoformat(), "provider_id": provider_id,
            "recipient_digest": recipient}


async def ingest(db, collection: str, event: Dict[str, Any]) -> Dict[str, Any]:
    """Record one event's evidence on its ledger row, once. The event's own receipt is kept by its id first, so a
    replay records nothing again."""
    receipt = {**event, "received_at": _now()}
    try:
        await db[EVENTS].insert_one(receipt)
    except DuplicateKeyError:
        return {"received": True, "status": "replayed"}
    mapped = await db[MESSAGES].find_one({"_id": event["provider_id"]})
    if not mapped or mapped.get("correlation_held"):
        return await _outcome(db, event, "unmatched")
    if not event.get("recipient_digest") or event["recipient_digest"] != mapped.get("recipient_digest"):
        return await _outcome(db, event, "recipient_mismatch")
    field = FIELD[event["kind"]]
    done = await db[collection].update_one(
        {"_id": mapped["delivery_key"], "state": "accepted", "provider_message_id": event["provider_id"],
         "recipient_digest": event["recipient_digest"], field: {"$exists": False}},
        {"$set": {field: event["event_at"]}})
    return await _outcome(db, event, "recorded" if done.modified_count else "not_recorded")


async def _outcome(db, event, status):
    await db[EVENTS].update_one({"_id": event["_id"]}, {"$set": {"status": status}})
    return {"received": True, "status": status}


def evidence_of(row: Dict[str, Any]) -> Optional[str]:
    """What a ledger row's evidence says: delivered, bounced, conflicting (both), or None (none)."""
    delivered, bounced = bool(row.get(FIELD["delivered"])), bool(row.get(FIELD["bounced"]))
    if delivered and bounced:
        return CONFLICTING
    return DELIVERED if delivered else BOUNCED if bounced else None
