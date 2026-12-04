"""Which stored agreement text version a document request carried (FF-30-R012).

Founder decision 27 Oct 2026 (row 17): record which version each signer saw.
DocuSign stays the signing service; this only carries a version reference
on the request.

- When the DocuSign envelope is created, the request records the newest
  stored text version of its template (``agreement_text_envelope``): its id,
  version number, hash, and the DocuSign template id the envelope uses. When
  there is none, it fails its check, or it was added against a different
  DocuSign template than the one this envelope uses, the request records
  that state instead; nothing is guessed.
- When the request becomes sent, viewed or completed (signed), the request
  records a receipt for that event (``agreement_text_receipts.<event>``)
  copying the envelope's reference. A text version added later is never
  cited. Each receipt is written once and never changed; a repeated or late
  event leaves it as it was.

What this records is the barn's stored copy of what it sends. EquineSync
cannot read the DocuSign template, and a draft envelope can still be edited
in DocuSign before it is sent, so the receipt is evidence of the version the
barn declared, not proof of the pixels a signer saw. Receipts are per request
event, shared by every signer on the envelope.

Recording never changes the DocuSign flow: a failure to record is logged and
the envelope or status update goes ahead as before.

Behind ``AI_FEATURES=agreement_explanation``. While it is off nothing is read
or written here.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any, Dict, Optional

from core import agreement_texts as texts

log = logging.getLogger(__name__)

ENVELOPE_FIELD = "agreement_text_envelope"
RECEIPTS_FIELD = "agreement_text_receipts"
PENDING_SIGNED = "docusign_send.pending_signed_receipt"
RECEIPT_ENVELOPES = "docusign_send.receipt_envelopes"  # private provider references
FIRST_PROGRESS = "docusign_send.first_progress"
PROGRESS_STATUSES = {"sent", "viewed"}
# Local request status -> receipt event.
EVENTS = {"sent": "sent", "viewed": "viewed", "completed": "signed"}

RECORDED = "recorded"
NO_STORED_TEXT = "no_stored_text"
INTEGRITY_FAILED = "integrity_failed"
PROVIDER_TEMPLATE_MISMATCH = "provider_template_mismatch"
LOOKUP_FAILED = "lookup_failed"
NOT_RECORDED_AT_ENVELOPE = "not_recorded_at_envelope_creation"


def enabled() -> bool:
    return texts.enabled()


async def envelope_reference(db, *, barn_id: str, template_id: str, provider_template_id: Optional[str],
                             now: str) -> Dict[str, Any]:
    """The stored version an envelope is created against, or why there is none."""
    base = {"provider_template_id": provider_template_id, "recorded_at": now}
    try:
        row = await texts.latest(db, barn_id=barn_id, template_id=template_id)
    except texts.AgreementTextError:
        return {"state": INTEGRITY_FAILED, **base}
    except Exception:  # noqa: BLE001 - recording must never block the envelope
        log.exception("agreement text lookup failed for template %s", template_id)
        return {"state": LOOKUP_FAILED, **base}
    if not row:
        return {"state": NO_STORED_TEXT, **base}
    if str(row.get("provider_template_id") or "").strip() != str(provider_template_id or "").strip():
        # Added as a copy of another DocuSign template: not what this envelope sends.
        return {"state": PROVIDER_TEMPLATE_MISMATCH, "version_provider_template_id": row.get("provider_template_id"), **base}
    return {"state": RECORDED, **texts.reference(row), **base}


def _receipt(doc: Dict[str, Any], now: str) -> Dict[str, Any]:
    envelope = doc.get(ENVELOPE_FIELD)
    if not isinstance(envelope, dict) or not envelope.get("state"):
        return {"state": NOT_RECORDED_AT_ENVELOPE, "recorded_at": now}
    if envelope.get("state") != RECORDED:
        return {"state": envelope.get("state"), "recorded_at": now}
    return {**{key: envelope.get(key) for key in ("state", "version_id", "template_id", "version", "sha256",
                                                  "provider_template_id")},
            "recorded_at": now}


def boarding_receipt(doc, now, changed_at):
    return {**_receipt(doc, now), "provider_status_changed_at": changed_at}


def first_progress_observation(doc, status):
    """Original arrival and event time on the request's one attached dated envelope."""
    observations = (doc.get("docusign_send") or {}).get("first_progress") or {}
    if status in observations:
        return observations[status]
    # Before the separate first observation, an applied callback on this
    # attachment carried both facts. A status or ordering time alone did not.
    applied = doc.get("webhook_last_applied") or {}
    if (doc.get("local_status") == status == applied.get("status")
            and applied.get("at") and "changed_at" in applied):
        return {"at": applied["at"], "changed_at": applied["changed_at"]}
    return None


async def record_receipt(db, collection: str, doc: Dict[str, Any], *, local_status: str,
                         now: str) -> Optional[Dict[str, Any]]:
    """Write the receipt for this status once. Returns the stored receipt.

    Never raises: the caller has already acted on DocuSign's answer.
    """
    event = EVENTS.get(local_status)
    if not event or not enabled():
        return None
    try:
        return await _record(db, collection, doc, event, now)
    except Exception:  # noqa: BLE001
        log.exception("agreement text receipt not recorded for request %s", doc.get("id"))
        return None


async def _record(db, collection: str, doc: Dict[str, Any], event: str, now: str) -> Optional[Dict[str, Any]]:
    held = doc.get(RECEIPTS_FIELD)
    existing = held.get(event) if isinstance(held, dict) else None
    if existing:
        return existing
    key = f"{RECEIPTS_FIELD}.{event}"
    scope = {"id": doc["id"], "barn_id": doc.get("barn_id")}
    update = {}
    pending = (doc.get("docusign_send") or {}).get("pending_signed_receipt")
    dated_event = (pending or doc.get("boarding_term")) and doc.get("provider_envelope_id")
    if dated_event:
        scope.update({"provider_envelope_id": doc["provider_envelope_id"], ENVELOPE_FIELD: doc.get(ENVELOPE_FIELD)})
    changed_at = doc.get("provider_status_changed_at")
    if dated_event and event in PROGRESS_STATUSES:
        observation = first_progress_observation(doc, event)
        attempt = ((doc.get("docusign_send") or {}).get("sent") or {}).get("attempt_id")
        if not observation or not attempt:
            return None
        now, changed_at = observation["at"], observation["changed_at"]
        scope["docusign_send.sent.attempt_id"] = attempt
    if dated_event and event == "signed":
        update["$unset"] = {PENDING_SIGNED: ""}
        if pending:
            if pending["envelope_id"] != doc["provider_envelope_id"]:
                return None
            now = pending["at"]
            changed_at = pending.get("provider_status_changed_at", changed_at)
    receipt = boarding_receipt(doc, now, changed_at) if dated_event else _receipt(doc, now)
    update["$set"] = {key: receipt}
    if dated_event:
        update["$set"][f"{RECEIPT_ENVELOPES}.{event}"] = doc["provider_envelope_id"]
    result = await db[collection].update_one({**scope, key: {"$exists": False}}, update)
    if result.modified_count:
        return receipt
    # A concurrent writer may have stored it first on this binding.
    current = await db[collection].find_one(scope, {"_id": 0, key: 1})
    held = (current or {}).get(RECEIPTS_FIELD)
    return held.get(event) if isinstance(held, dict) else None


async def retry_recovered_signed(db, collection, *, now, limit):
    """Retry only receipts journaled when the original envelope reported completion."""
    if not enabled():
        return
    due = f"{PENDING_SIGNED}.next_at"
    requests = db[collection]
    scope = {due: {"$lte": now.isoformat()}, "local_status": "completed"}
    projection = {"_id": 0, "id": 1, "barn_id": 1, "provider_envelope_id": 1, "provider_status_changed_at": 1,
                  ENVELOPE_FIELD: 1, RECEIPTS_FIELD: 1, PENDING_SIGNED: 1}
    rows = await requests.find(scope, projection).sort(due, 1).to_list(limit)
    for row in rows:
        work = row["docusign_send"]["pending_signed_receipt"]
        key = {"id": row["id"], "barn_id": row["barn_id"], "provider_envelope_id": work["envelope_id"],
               "local_status": "completed", PENDING_SIGNED: work}
        if (row.get(RECEIPTS_FIELD) or {}).get("signed"):
            await requests.update_one(key, {"$unset": {PENDING_SIGNED: ""}})
            continue
        claim = await requests.update_one(key, {"$set": {due: (now + timedelta(hours=1)).isoformat()}})
        if claim.matched_count:
            await record_receipt(db, collection, row, local_status="completed", now=work["at"])
