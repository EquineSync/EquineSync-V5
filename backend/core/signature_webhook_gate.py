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
  marks a request that is still open for provider attention (after a terminal
  state it is ignored, so a late odd event cannot raise a flag that nothing
  could clear);
* DocuSign's ``recipient-autoresponded`` event (the recipient's mail server
  answered automatically: a bounce or an out-of-office reply) is recorded on
  its own as ``delivery_state: autoresponded`` and changes no status: a
  possible delivery problem is not a decline and not a lack of response
  (``expired``). A later viewed or completed status marks it
  ``recipient_engaged``. Once the recipient has viewed the envelope, or after
  a terminal state, it is ignored (an out-of-office reply to an email that
  was opened is not a delivery problem);
* an event with no readable status that does not change the envelope's
  state (one recipient's ``recipient-sent``, ``-resent``, ``-delivered`` or
  ``-completed``, and the sender's ``envelope-resent`` or ``-corrected``)
  changes nothing and raises no attention flag; the envelope's state comes in
  its ``envelope-*`` event. ``recipient-declined`` is a decline: one
  recipient declining ends the envelope;
* "completed" from a callback is recorded with
  ``provider_completion_evidence: "callback_only"``: no certificate or
  document hash has been checked, so it is not full executed evidence;
* an envelope with no local request is quarantined, keyed by envelope, status
  and status time, with no payload, document or signer detail, so an operator
  can see it; a repeat only bumps its count.

Staleness compares DocuSign's envelope status-change times only, never the
Connect generation time, and only against a time this gate recorded itself.
The applied event is stamped on the request in the same write as the status,
so the state change carries its own evidence even if the audit write after it
fails; a duplicate retry re-runs the (write-once) agreement text receipt.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, Dict, Optional

QUARANTINE_COLLECTION = "docusign_webhook_quarantine"
ATTENTION = "provider_attention"
TERMINAL = frozenset({"completed", "declined", "voided", "expired"})
RANK = {"draft": 0, "sent": 1, "viewed": 2, **{status: 3 for status in TERMINAL}}
# DocuSign Connect's event for an automatic reply from the recipient's mail
# server (a bounce or an out-of-office reply).
AUTORESPONDED_EVENTS = frozenset({"recipient-autoresponded"})
# Events that leave the envelope's status as it is (one signer's progress, or a
# sender resending or correcting); the state comes in the envelope-* event.
NO_STATUS_EVENTS = frozenset({"recipient-sent", "recipient-resent", "recipient-delivered", "recipient-completed",
                              "envelope-resent", "envelope-corrected"})
CHANGED_AT_BASIS = "envelope_status_changed"

APPLY = "applied"
DUPLICATE = "duplicate"
STALE = "stale"
REGRESSION = "regression"
TERMINAL_CONFLICT = "terminal_conflict"
UNKNOWN_STATUS = "unknown_provider_status"
DELIVERY_AUTORESPONDED = "delivery_autoresponded"
AUTORESPONDED_AFTER_ENGAGEMENT = "autoresponded_after_engagement"
NO_STATUS_CHANGE = "no_status_change"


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


def status_changed_at(payload: Dict[str, Any]) -> Optional[str]:
    """The envelope's own status-change time, without the generation-time fallback."""
    summary = ((payload or {}).get("data") or {}).get("envelopeSummary") or {}
    value = summary.get("statusChangedDateTime")
    return str(value).strip() if value else None


def envelope_status_time(summary, status):
    """The provider's time for this envelope state. A notification generation time can be later."""
    for key in (f"{status}DateTime", "statusChangedDateTime"):
        value = summary.get(key)
        if isinstance(value, str) and _instant(value):
            return value.strip()
    return None


def event_time(payload: Dict[str, Any]) -> Optional[str]:
    """When this Connect event was generated, if it is a valid timezone-aware time."""
    value = (payload or {}).get("generatedDateTime")
    return str(value).strip() if isinstance(value, str) and _instant(value) else None


def boarding_observation(payload):
    """The envelope transition and its own provider time on a dated offer."""
    from core.document_signing import DOCUSIGN_ENVELOPE_EVENT_STATUS, docusign_webhook_status
    event = str(payload.get("event") or "").strip().lower()
    # A recipient notice describes that signer. Only a decline ends the envelope.
    if event in NO_STATUS_EVENTS or (event.startswith("recipient-") and event != "recipient-declined"):
        return event, None
    summary = (payload.get("data") or {}).get("envelopeSummary") or {}
    status = DOCUSIGN_ENVELOPE_EVENT_STATUS.get(event) or docusign_webhook_status(payload)
    if summary.get("status") and str(summary["status"]).strip().lower() != status:
        if status in TERMINAL:
            return None, None
        return status, None
    return status, envelope_status_time(summary, status)


def current_observation_time(doc):
    applied = doc.get("webhook_last_applied") or {}
    if doc.get("local_status") in {"sent", "viewed"} and applied.get("status") == doc["local_status"]:
        # Earlier gated rows kept the previous ordering bound in the top-level
        # field when the applied event arrived without a provider timestamp.
        return applied.get("changed_at")
    return doc.get("provider_status_changed_at")


def decide(doc: Dict[str, Any], *, local_status: str, changed_at: Optional[str], event: str = "",
           ordering_time: Optional[str] = None) -> str:
    """The outcome for one verified event on one local request.

    ``changed_at`` must be the envelope status-change time (status_changed_at)."""
    current = current_status(doc)
    if (event or "").strip().lower() in AUTORESPONDED_EVENTS:
        if current in TERMINAL:
            return TERMINAL_CONFLICT
        return AUTORESPONDED_AFTER_ENGAGEMENT if current == "viewed" else DELIVERY_AUTORESPONDED
    if local_status == ATTENTION or local_status not in RANK:
        if (event or "").strip().lower() in NO_STATUS_EVENTS:
            return NO_STATUS_CHANGE
        return TERMINAL_CONFLICT if current in TERMINAL else UNKNOWN_STATUS
    recorded = doc.get("provider_status_changed_at") if doc.get("provider_status_changed_basis") == CHANGED_AT_BASIS else None
    incoming_at, recorded_at = _instant(changed_at), _instant(ordering_time or recorded)
    if current == local_status:
        return DUPLICATE
    if incoming_at and recorded_at and incoming_at < recorded_at:
        return STALE
    if current in TERMINAL:
        return TERMINAL_CONFLICT
    if RANK[local_status] < RANK.get(current, 0):
        return REGRESSION
    return APPLY


def quarantine_key(envelope_id: str, provider_status: str, changed_at: Optional[str], account: Optional[str] = None) -> str:
    parts = [envelope_id, provider_status, changed_at or ""]
    if account:
        parts.append(account)
    raw = "\x1f".join(parts)
    return "dsq_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


async def quarantine(db, *, envelope_id: str, provider_status: str, changed_at: Optional[str], now: str,
                     completion_account: Optional[str] = None) -> None:
    """Record an event for an envelope with no local request. Idempotent."""
    key = quarantine_key(envelope_id, provider_status, changed_at, completion_account)
    record = {"envelope_id": envelope_id, "provider_status": provider_status, "provider_status_changed_at": changed_at,
              "reason": "unknown_envelope", "first_received_at": now}
    if completion_account:
        record["completion_account"] = completion_account
    await db[QUARANTINE_COLLECTION].update_one(
        {"_id": key},
        {"$setOnInsert": record,
         "$set": {"last_received_at": now}, "$inc": {"count": 1}},
        upsert=True,
    )


async def observed_completion(db, envelope_id, account, *, lookup_completed_at=None):
    """Only a completion observed by Connect in this envelope's account."""
    if not account:
        return None
    match = {"envelope_id": envelope_id, "provider_status": "completed", "completion_account": account}
    projection = {"_id": 0, "provider_status_changed_at": 1, "first_received_at": 1}
    events = db[QUARANTINE_COLLECTION]
    row = await events.find_one(match, projection, sort=[("first_received_at", 1)])
    if not row:
        return None
    received = row["first_received_at"]
    changed = row.get("provider_status_changed_at")
    if not _instant(changed):
        timed = await events.find_one({**match, "provider_status_changed_at": {"$type": "string", "$ne": ""}},
                                      projection, sort=[("first_received_at", 1)])
        changed = (timed or {}).get("provider_status_changed_at")
        if not _instant(changed):
            changed = None
    completed_at = changed or lookup_completed_at
    return {"status": "completed", "local_status": "completed", "provider_status": "completed",
            "provider_completion_evidence": "callback_only", "provider_event_at": changed or received,
            "provider_status_changed_at": completed_at, "provider_status_changed_basis": CHANGED_AT_BASIS if completed_at else None,
            "webhook_last_applied": {"status": "completed", "changed_at": changed, "at": received}}
