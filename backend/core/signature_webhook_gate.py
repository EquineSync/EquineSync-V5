"""Verified DocuSign webhook reconciliation (FF-30-R010, FF-30-R007).

Dormant behind ``COMMS_FEATURES=signature_webhook_gate``; DocuSign webhook
processing itself stays behind its own readiness guard. Once the route has
verified the HMAC, the Connect configuration and the account, this decides
what an event may change on the local request:

* status only moves forward: draft, then sent, then viewed, then one terminal
  state (completed, declined, voided, expired). A duplicate, a stale event
  (older status time than the one recorded), a step backwards, or a second,
  different terminal state never changes the request; each is answered and
  audited as ignored with its reason;
* the write is a compare-and-set on the status the decision was made from, so
  two events racing cannot both apply; the loser gets 409 and DocuSign
  retries it later against the new state;
* an unrecognised provider status never overwrites the local status; it only
  marks the request for provider attention;
* a delivery failure is recorded on its own (``delivery_state``) and changes no
  status: a bounced email is not a decline and not a lack of response
  (``expired``);
* "completed" from a callback is recorded with
  ``provider_completion_evidence: "callback_only"``: no certificate or
  document hash has been checked, so it is not full executed evidence;
* an envelope with no local request is quarantined, keyed by envelope, status
  and status time, with no payload, document or signer detail, so an operator
  can see it; a repeat only bumps its count.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, Dict, Optional

QUARANTINE_COLLECTION = "docusign_webhook_quarantine"
ATTENTION = "provider_attention"
TERMINAL = frozenset({"completed", "declined", "voided", "expired"})
RANK = {"draft": 0, "sent": 1, "viewed": 2, **{status: 3 for status in TERMINAL}}
# Connect events that report an undeliverable recipient email.
DELIVERY_FAILURE_EVENTS = frozenset({"recipient-autoresponded", "recipient-delivery-failed"})

APPLY = "applied"
DUPLICATE = "duplicate"
STALE = "stale"
REGRESSION = "regression"
TERMINAL_CONFLICT = "terminal_conflict"
UNKNOWN_STATUS = "unknown_provider_status"
DELIVERY_FAILURE = "delivery_failure"


def _instant(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def current_status(doc: Dict[str, Any]) -> str:
    return str(doc.get("local_status") or doc.get("status") or "draft")


def decide(doc: Dict[str, Any], *, local_status: str, changed_at: Optional[str], event: str = "") -> str:
    """The outcome for one verified event on one local request."""
    if (event or "").strip().lower() in DELIVERY_FAILURE_EVENTS:
        return DELIVERY_FAILURE
    if local_status == ATTENTION or local_status not in RANK:
        return UNKNOWN_STATUS
    current = current_status(doc)
    incoming_at, recorded_at = _instant(changed_at), _instant(doc.get("provider_status_changed_at"))
    if current == local_status:
        return DUPLICATE
    if incoming_at and recorded_at and incoming_at < recorded_at:
        return STALE
    if current in TERMINAL:
        return TERMINAL_CONFLICT
    if RANK[local_status] < RANK.get(current, 0):
        return REGRESSION
    return APPLY


def quarantine_key(envelope_id: str, provider_status: str, changed_at: Optional[str]) -> str:
    raw = "\x1f".join((envelope_id, provider_status, changed_at or ""))
    return "dsq_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


async def quarantine(db, *, envelope_id: str, provider_status: str, changed_at: Optional[str], now: str) -> None:
    """Record an event for an envelope with no local request. Idempotent."""
    await db[QUARANTINE_COLLECTION].update_one(
        {"_id": quarantine_key(envelope_id, provider_status, changed_at)},
        {"$setOnInsert": {"envelope_id": envelope_id, "provider_status": provider_status,
                          "provider_status_changed_at": changed_at, "reason": "unknown_envelope",
                          "first_received_at": now},
         "$set": {"last_received_at": now}, "$inc": {"count": 1}},
        upsert=True,
    )
