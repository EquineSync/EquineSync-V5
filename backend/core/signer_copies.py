"""A signer reads the exact agreement text they were sent (FF-30-R013, and
R002's "exact language remains downloadable").

Dormant behind ``COMMS_FEATURES=signer_document_copies``: off, nothing here
is reachable and My Documents is unchanged.

When an agreement goes out through DocuSign, the copy that is sent records
the stored text version it was made from (``agreement_text_envelope`` on that
row: version id, number and sha256, written by core/docusign_envelopes.send).
The copy a person was sent is:

* the request itself, for the adult who is its subject; or
* their own guardian copy (core/guardian_envelopes), for a minor's agreement.

Nobody else's copy is ever read, and the text is read back from
``agreement_text_versions`` only after its hash checks pass and the hash
matches the one the copy recorded when it was sent.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Optional, Set

FEATURE = "signer_document_copies"


class SignerCopyError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def enabled() -> bool:
    from core import comms_features
    return comms_features.enabled(FEATURE)


def _recorded(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The text reference a sent copy recorded, or None (not sent, or the lookup failed at sending)."""
    from core import agreement_text_receipts as receipts
    if not row.get("provider_envelope_id"):
        return None
    reference = row.get(receipts.ENVELOPE_FIELD) or {}
    if reference.get("state") != receipts.RECORDED or not reference.get("version_id"):
        return None
    return reference


async def sent_copy(db, *, request: Dict[str, Any], user_id: str) -> Optional[Dict[str, Any]]:
    """The row whose envelope this person was sent, or None."""
    from core import guardian_envelopes
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
    if not user_id:
        return None
    if str(request.get("subject_user_id") or "") == user_id and request.get("provider_envelope_id"):
        return request
    return await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
        {guardian_envelopes.PARENT_FIELD: request["id"], "barn_id": request["barn_id"],
         "guardian_user_id": user_id, "provider_envelope_id": {"$ne": None}}, {"_id": 0})


async def readable_ids(db, *, requests: Iterable[Dict[str, Any]], user_id: str) -> Set[str]:
    """Which of these requests have a copy this person was sent whose text was recorded."""
    from core import agreement_text_receipts as receipts
    from core import guardian_envelopes
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
    rows = list(requests)
    if not user_id or not rows:
        return set()
    readable = {str(r["id"]) for r in rows
                if str(r.get("subject_user_id") or "") == user_id and _recorded(r)}
    by_barn: Dict[str, list] = {}
    for r in rows:
        by_barn.setdefault(r["barn_id"], []).append(r["id"])
    for barn_id, ids in by_barn.items():
        copies = await db[DOCUMENT_REQUESTS_COLLECTION].find(
            {guardian_envelopes.PARENT_FIELD: {"$in": ids}, "barn_id": barn_id, "guardian_user_id": user_id,
             "provider_envelope_id": {"$ne": None}, f"{receipts.ENVELOPE_FIELD}.state": receipts.RECORDED},
            {"_id": 0, guardian_envelopes.PARENT_FIELD: 1, "provider_envelope_id": 1, receipts.ENVELOPE_FIELD: 1},
        ).to_list(None)
        readable |= {str(c[guardian_envelopes.PARENT_FIELD]) for c in copies if _recorded(c)}
    return readable


async def read(db, *, request: Dict[str, Any], user_id: str) -> Dict[str, Any]:
    """The exact text this person's copy was made from, checked, with its version and hash."""
    from core import agreement_texts as texts
    from core import docusign_envelopes as envelopes
    copy = await sent_copy(db, request=request, user_id=user_id)
    if not copy:
        raise SignerCopyError(404, "not_sent_to_you", "This agreement hasn't been sent to you to sign.")
    reference = _recorded(copy)
    if not reference:
        raise SignerCopyError(409, "no_recorded_text",
                              "The text of the copy you were sent wasn't recorded, so it can't be shown here.")
    failed = SignerCopyError(409, "agreement_text_integrity_failed",
                             "The stored text of the copy you were sent fails its check, so it can't be shown.")
    try:
        row = await texts.get(db, barn_id=copy["barn_id"], version_id=str(reference["version_id"]))
    except texts.AgreementTextError:
        raise failed
    if not row:
        raise SignerCopyError(409, "agreement_text_missing",
                              "The stored text of the copy you were sent can't be found, so it can't be shown.")
    if reference.get("sha256") and reference["sha256"] != row.get("sha256"):
        raise failed
    return {
        "request_id": request["id"],
        "title": str(request.get("display_name") or "Agreement"),
        "version": row["version"],
        "sha256": row["sha256"],
        "sent_at": (copy.get(envelopes.SEND_FIELD) or {}).get("sent_at"),
        "text": row["text"],
    }
