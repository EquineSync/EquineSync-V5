"""Which stored agreement text version a document request carried (FF-30-R012).

Founder decision 27 Oct 2026 (row 17): record which version each signer saw.
DocuSign stays the signing service; this only carries a version reference
on the request.

- When the DocuSign envelope is created, the request records the newest
  stored text version of its template (``agreement_text_envelope``): its id,
  version number and hash. When there is none, or it fails its hash check,
  the request records that state instead; nothing is guessed.
- When the request becomes sent, viewed or completed (signed), the request
  records a receipt for that event (``agreement_text_receipts.<event>``)
  copying the envelope's reference. The envelope's content does not change
  after it is created, so every signer on it saw that version. Each receipt
  is written once and never changed; a repeated or late event leaves it as
  it was.

Behind ``AI_FEATURES=agreement_explanation``. While it is off nothing is read
or written here.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from core import agreement_texts as texts

ENVELOPE_FIELD = "agreement_text_envelope"
RECEIPTS_FIELD = "agreement_text_receipts"
# Local request status -> receipt event.
EVENTS = {"sent": "sent", "viewed": "viewed", "completed": "signed"}

RECORDED = "recorded"
NO_STORED_TEXT = "no_stored_text"
INTEGRITY_FAILED = "integrity_failed"
NOT_RECORDED_AT_ENVELOPE = "not_recorded_at_envelope_creation"


def enabled() -> bool:
    return texts.enabled()


async def envelope_reference(db, *, barn_id: str, template_id: str, now: str) -> Dict[str, Any]:
    """The stored version an envelope is created against, or why there is none."""
    try:
        row = await texts.latest(db, barn_id=barn_id, template_id=template_id)
    except texts.AgreementTextError:
        return {"state": INTEGRITY_FAILED, "recorded_at": now}
    if not row:
        return {"state": NO_STORED_TEXT, "recorded_at": now}
    return {"state": RECORDED, **texts.reference(row), "recorded_at": now}


def _receipt(doc: Dict[str, Any], now: str) -> Dict[str, Any]:
    envelope = doc.get(ENVELOPE_FIELD)
    if not isinstance(envelope, dict):
        return {"state": NOT_RECORDED_AT_ENVELOPE, "recorded_at": now}
    if envelope.get("state") != RECORDED:
        return {"state": envelope.get("state"), "recorded_at": now}
    return {**{key: envelope.get(key) for key in ("state", "version_id", "template_id", "version", "sha256")},
            "recorded_at": now}


async def record_receipt(db, collection: str, doc: Dict[str, Any], *, local_status: str,
                         now: str) -> Optional[Dict[str, Any]]:
    """Write the receipt for this status once. Returns the stored receipt."""
    event = EVENTS.get(local_status)
    if not event or not enabled():
        return None
    existing = (doc.get(RECEIPTS_FIELD) or {}).get(event)
    if existing:
        return existing
    key = f"{RECEIPTS_FIELD}.{event}"
    receipt = _receipt(doc, now)
    result = await db[collection].update_one(
        {"id": doc["id"], "barn_id": doc.get("barn_id"), key: {"$exists": False}},
        {"$set": {key: receipt}},
    )
    if result.modified_count:
        return receipt
    current = await db[collection].find_one({"id": doc["id"], "barn_id": doc.get("barn_id")}, {"_id": 0, key: 1})
    return ((current or {}).get(RECEIPTS_FIELD) or {}).get(event)
