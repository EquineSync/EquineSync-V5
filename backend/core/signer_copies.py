"""A signer reads the exact agreement text they were sent (FF-30-R013, and
R002's "exact language remains downloadable").

Dormant behind ``COMMS_FEATURES=signer_document_copies``: off, nothing here
is reachable and My Documents is unchanged.

When an agreement goes out through DocuSign, the copy that is sent records
the stored text version it was made from, twice: in its send record
(``docusign_send.sent.text``) and in its receipt (``agreement_text_envelope``),
both written by core/docusign_envelopes.send. Both must name the same version
and hash.
The copy a person was sent is one actually sent through DocuSign for them to sign (its send record says sent and
names them as a signer; a draft from the older sandbox-envelope route never counts; a sandbox-mode send counts, and
the reply says it went to the test inbox):

* the request itself, for the adult who is its subject; or
* their own guardian copy (core/guardian_envelopes), for a minor's agreement.

Nobody else's copy is ever read, and the text is read back from
``agreement_text_versions`` only after its hash checks pass and the hash
matches the one the copy recorded when it was sent.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, Optional, Set
import logging

logger = logging.getLogger(__name__)

FEATURE = "signer_document_copies"


class SignerCopyError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def enabled() -> bool:
    from core import comms_features
    return comms_features.enabled(FEATURE)


def _went_to(row: Dict[str, Any], user_id: str, *, guardian_copy: bool) -> bool:
    """This copy was actually sent through DocuSign (not a draft) for this person to sign.

    The send record (docusign_envelopes.send) lists the signers it was sent to; it must name this person. When an
    earlier envelope was adopted and the list is unknown, a guardian copy is its guardian's and the request is its
    subject's. (The barn's countersigner is on the list too; a countersigner holds a management role, which the
    route refuses, unless their role has changed since, and then they were sent it.) A sandbox-mode send counts, and
    says so: its email went to the test inbox, not to the person.
    """
    from core import docusign_envelopes as envelopes
    if not user_id or not row.get("provider_envelope_id"):
        return False
    send = row.get(envelopes.SEND_FIELD) or {}
    if send.get("state") != envelopes.SENT:
        return False
    signers = (send.get("sent") or {}).get("signers")
    if signers is not None:
        return any(str(s.get("user_id") or "") == user_id for s in signers)
    if guardian_copy:
        return str(row.get("guardian_user_id") or "") == user_id
    return str(row.get("subject_user_id") or "") == user_id


MISSING, MISMATCH = "missing", "mismatch"


def _text_check(row: Dict[str, Any]):
    """(reference, None) for the stored text version the copy was made from, when the send record and the receipt
    both name it with its hash and agree; (None, MISSING) when it wasn't recorded; (None, MISMATCH) when they
    disagree, so neither can be trusted."""
    from core import agreement_text_receipts as receipts
    from core import docusign_envelopes as envelopes
    text = ((row.get(envelopes.SEND_FIELD) or {}).get("sent") or {}).get("text") or {}
    receipt = row.get(receipts.ENVELOPE_FIELD) or {}
    if receipt.get("state") != receipts.RECORDED or not text.get("version_id") or not text.get("sha256"):
        return None, MISSING
    if str(receipt.get("version_id")) != str(text["version_id"]) or receipt.get("sha256") != text["sha256"]:
        return None, MISMATCH
    return text, None


def _text_sent(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return _text_check(row)[0]


async def sent_copy(db, *, request: Dict[str, Any], user_id: str) -> Optional[Dict[str, Any]]:
    """The row whose envelope this person was sent to sign, or None."""
    from core import guardian_envelopes
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
    if not user_id:
        return None
    if _went_to(request, user_id, guardian_copy=False):
        return request
    copy = await db[DOCUMENT_REQUESTS_COLLECTION].find_one(
        {guardian_envelopes.PARENT_FIELD: request["id"], "barn_id": request["barn_id"],
         "guardian_user_id": user_id, "provider_envelope_id": {"$ne": None}}, {"_id": 0})
    return copy if copy and _went_to(copy, user_id, guardian_copy=True) else None


async def readable_ids(db, *, requests: Iterable[Dict[str, Any]], user_id: str) -> Set[str]:
    """Which of these requests have a copy this person was sent whose text can be read back."""
    from core import guardian_envelopes
    from core.document_workflows import DOCUMENT_REQUESTS_COLLECTION
    rows = list(requests)
    if not user_id or not rows:
        return set()
    readable = {str(r["id"]) for r in rows if _went_to(r, user_id, guardian_copy=False) and _text_sent(r)}
    by_barn: Dict[str, list] = {}
    for r in rows:
        by_barn.setdefault(r["barn_id"], []).append(r["id"])
    for barn_id, ids in by_barn.items():
        copies = await db[DOCUMENT_REQUESTS_COLLECTION].find(
            {guardian_envelopes.PARENT_FIELD: {"$in": ids}, "barn_id": barn_id, "guardian_user_id": user_id,
             "provider_envelope_id": {"$ne": None}}, {"_id": 0}).to_list(None)
        readable |= {str(c[guardian_envelopes.PARENT_FIELD]) for c in copies
                     if _went_to(c, user_id, guardian_copy=True) and _text_sent(c)}
    return readable


async def read(db, *, request: Dict[str, Any], user_id: str) -> Dict[str, Any]:
    """The exact text this person's copy was made from, checked, with its version and hash."""
    from core import agreement_texts as texts
    from core import docusign_envelopes as envelopes
    copy = await sent_copy(db, request=request, user_id=user_id)
    if not copy:
        raise SignerCopyError(404, "not_sent_to_you", "This agreement hasn't been sent to you to sign.")
    failed = SignerCopyError(409, "agreement_text_integrity_failed",
                             "The stored text of the copy you were sent fails its check, so it can't be shown.")
    reference, problem = _text_check(copy)
    if problem == MISMATCH:
        raise failed
    if not reference:
        raise SignerCopyError(409, "no_recorded_text",
                              "The text of the copy you were sent wasn't recorded, so it can't be shown here.")
    try:
        row = await texts.get(db, barn_id=copy["barn_id"], version_id=str(reference["version_id"]))
    except texts.AgreementTextError:
        raise failed
    if not row:
        raise SignerCopyError(409, "agreement_text_missing",
                              "The stored text of the copy you were sent can't be found, so it can't be shown.")
    if row.get("sha256") != reference["sha256"]:
        raise failed
    result = {
        "request_id": request["id"],
        "title": str(request.get("display_name") or "Agreement"),
        "version": row["version"],
        "sha256": row["sha256"],
        "sent_at": (copy.get(envelopes.SEND_FIELD) or {}).get("sent_at"),
        # Sandbox: DocuSign's email went to the test inbox, not to this person (docusign_envelopes.send).
        "test_mode": ((copy.get(envelopes.SEND_FIELD) or {}).get("sent") or {}).get("mode") == envelopes.MODE_SANDBOX,
        "text": row["text"],
    }
    from core import comms_features
    if comms_features.enabled(comms_features.SIGNER_COPY_VERSION_NOTICE):
        result.update(await _current_version(db, copy=copy, row=row))
    return result


async def _current_version(db, *, copy: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    """FF-30-R013 PR A: the agreement's current version (the template's newest intact one), whether it is newer than
    the copy sent, and the status of this reader's own copy (a guardian's copy can be voided or declined while the
    agreement is completed or still open, core/guardian_envelopes.settle). The version and whether it is newer are None
    when it can't be read (a version fails its check, a malformed row, or the read fails): the copy is never said to be
    current then, and the notice never fails the read of the copy itself. The newest version is never older than the
    copy's, which is one of its versions, so it is newer exactly when its text differs: a later version with the same
    text is not a change. The copy sent stays what is shown and what is signed."""
    from core import agreement_texts as texts
    own = {"copy_status": copy.get("local_status") or copy.get("status")}
    try:
        latest = await texts.latest(db, barn_id=copy["barn_id"], template_id=str(row.get("template_id") or ""))
    except Exception:
        logger.exception("current agreement version not read for request %s", copy.get("id"))
        latest = None
    if not latest:
        return {"current_version": None, "newer_version_since_sent": None, **own}
    return {"current_version": latest["version"], "newer_version_since_sent": latest.get("sha256") != row.get("sha256"),
            **own}
