"""Provider document handoff: chosen documents, a named purpose, named
recipients (FF-26-R006). Behind ``PROVIDER_FEATURES=document_handoff``.

A provider who currently holds a grant for a horse selects some of their own
uploaded documents on that horse, says what they are for, and names who
receives them. Recipients come from exactly the people provider messaging
may write to about that horse (``provider_messaging.recipients_for_horse``:
the owner, the trainer, the barn's admin and managers), never the provider.

What the handoff carries is document metadata and the purpose. Reading a
document goes one of two ways, by where its file is kept: a short-lived
signed URL minted per request (``provider_documents.read_url``) for a file
in object storage, or the file's bytes for one kept in protected recovery
storage, which is where a provider dashboard's upload goes (the route,
``routes/provider_documents.py``, sends them). Invoice attachments are never
handed off: financial data travels with the invoice, not as a shared document.

Minors are never recipients. Every named recipient goes through the same
minor resolution provider messaging uses
(``minor_communication.resolve_minor_recipients``); a minor or unknown-age
student is refused here rather than given documents directly, and the check
runs again on every read. Messaging can list a minor's guardians in the
minor's place; a handoff does not substitute them. A guardian named as a
recipient reads nothing unless they are themselves one of the people below.

A recipient can read a handoff only while all of these hold, rechecked on
every read:
* their own account is current (``account_memberships.principal_is_current``);
* they are not a minor;
* they are still connected to the horse in the barn the handoff was made in
  (owner, trainer, or that barn's admin or manager);
* the provider has not withdrawn the handoff and the document is not archived.

The provider's own later grant change does not erase what was already handed
off (the attributable history stays), but the provider can withdraw it: the
provider's list keeps such a handoff, answered from what it stored when it was
made (``ended_view``), with nothing read now about the horse, its documents or
its people, and no id of any of them.
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import provider_documents as pdocs
from core import provider_features
from core import provider_messaging as pm
from core.account_memberships import principal_is_current
from core.horse_ledger_grants import FENCE_FIELDS, is_owner_of, is_removed_custodian
from core.minor_communication import resolve_minor_recipients

FEATURE = "document_handoff"
COLLECTION = "provider_document_handoffs"
PURPOSES = ("visit_results", "certificate", "care_instructions", "follow_up", "other")
EXCLUDED_KINDS = ("invoice_attachment",)
STATUS_ACTIVE = "active"
STATUS_WITHDRAWN = "withdrawn"
MAX_DOCUMENTS = 10
MAX_RECIPIENTS = 10
_PRINCIPAL = {"_id": 0, "id": 1, "role": 1, "barn_id": 1, "account_status": 1, "status": 1,
              "role_status": 1, "disabled": 1}


def enabled(env=None) -> bool:
    return provider_features.enabled(FEATURE, env)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _has_stored_file(row: Dict[str, Any]) -> bool:
    """A file a recipient could be sent: one in object storage (a storage key), or one kept in protected recovery
    storage, where a provider dashboard's upload goes."""
    return bool(row.get("storage_key")) or row.get("storage_provider") == "protected_recovery"


def provider_view(row: Dict[str, Any], openable: Optional[int] = None) -> Dict[str, Any]:
    """The provider's own row. ``openable_documents`` is how many of its documents still meet their own conditions
    (``_sendable``: same horse, barn and provider, uploaded, not archived, not an invoice attachment, a stored file
    recorded). It does not cover whether the horse is still at the handoff's barn, whether each recipient is still
    connected to it, or whether the file's bytes are still there, so it bounds what can be opened from above.
    Only an active handoff carries it: nothing is opened through a withdrawn one."""
    view = {k: row.get(k) for k in ("id", "horse_id", "horse_name", "barn_id", "purpose", "purpose_note",
                                    "document_ids", "recipient_user_ids", "status", "created_at",
                                    "withdrawn_at")}
    view["openable_documents"] = openable if row.get("status") == STATUS_ACTIVE else None
    return view


# What a row on a horse the provider no longer holds a grant for carries: the handoff's own stored fields, counts of
# its stored lists, and the mark. A field added to provider_view does not reach it.
ENDED_FIELDS = ("id", "horse_name", "purpose", "purpose_note", "status", "created_at", "withdrawn_at")


def ended_view(row: Dict[str, Any]) -> Dict[str, Any]:
    """The provider's own row once their grant on its horse has ended. It is kept so they can withdraw it (its
    recipients keep reading it until then), and it is answered from the stored row alone: the horse's name as stored
    when it was handed off, and how many documents and recipients it named. No id of the horse, its barn, its
    documents or its people leaves here, and nothing about them is read now."""
    view = {k: row.get(k) for k in ENDED_FIELDS}
    view["document_count"] = len(row.get("document_ids") or [])
    view["recipient_count"] = len(row.get("recipient_user_ids") or [])
    view["access_ended"] = True
    return view


# A create sent again with the same request id (its answer was lost, say) is answered from the handoff the first one
# stored, and tells nobody again. The key is the provider's and the request id's, kept as the row's _id, so two sends
# racing each other meet at the insert. The same id on a different handoff is refused.
REPLAYED = "replayed_openable"
OTHER_REQUEST = "That request id belongs to a different handoff."


def _request_key(user: Dict[str, Any], request_id: Optional[str]) -> Optional[str]:
    if not request_id:
        return None
    raw = json.dumps(["document_handoff", user.get("id"), request_id], separators=(",", ":"))
    return "pdh_req_" + hashlib.sha256(raw.encode()).hexdigest()


async def _prior(db, key: str, user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    return await db[COLLECTION].find_one({"_id": key, "provider_user_id": user.get("id")}, {"_id": 0})


async def _replayed(db, prior: Dict[str, Any], user: Dict[str, Any], asked: Dict[str, Any]) -> Dict[str, Any]:
    """The stored handoff a replay is answered with, and how many of its documents still open (as the list counts
    them); a 409 when the same request id named a different handoff."""
    if any(prior.get(k) != v for k, v in asked.items()):
        raise HTTPException(409, OTHER_REQUEST)
    ids = prior.get("document_ids") or []
    found = await db[pdocs.COLLECTION].find({"id": {"$in": ids}, "provider_user_id": user.get("id")},
                                            {"_id": 0}).to_list(len(ids))
    docs = {d["id"]: d for d in found}
    return {**prior, REPLAYED: sum(1 for did in ids if _sendable(docs.get(did), prior))}


async def create(db, user: Dict[str, Any], *, horse_id: str, document_ids: List[str], recipient_user_ids: List[str],
                 purpose: str, purpose_note: Optional[str], request_id: Optional[str] = None) -> Dict[str, Any]:
    if purpose not in PURPOSES:
        raise HTTPException(422, f"purpose must be one of: {', '.join(PURPOSES)}")
    note = (purpose_note or "").strip() or None
    if purpose == "other" and not note:
        raise HTTPException(422, "Say what the documents are for.")
    doc_ids = list(dict.fromkeys(document_ids or []))
    to_ids = list(dict.fromkeys(recipient_user_ids or []))
    if not 1 <= len(doc_ids) <= MAX_DOCUMENTS or not 1 <= len(to_ids) <= MAX_RECIPIENTS:
        raise HTTPException(422, f"Choose 1 to {MAX_DOCUMENTS} documents and 1 to {MAX_RECIPIENTS} recipients.")
    # The grant, the horse and the permitted recipients, from the messaging rule.
    scope = await pm.recipients_for_horse(db, user, horse_id)
    horse = scope["horse"]
    key = _request_key(user, request_id)
    asked = {"horse_id": horse["id"], "document_ids": doc_ids, "recipient_user_ids": to_ids, "purpose": purpose,
             "purpose_note": note}
    if key and (prior := await _prior(db, key, user)) is not None:
        return await _replayed(db, prior, user, asked)
    allowed = set(scope["recipient_ids"])
    if any(uid not in allowed for uid in to_ids):
        raise HTTPException(403, "A recipient is not connected to this horse.")
    people = await db.users.find({"id": {"$in": to_ids}}, _PRINCIPAL).to_list(len(to_ids))
    if {p["id"] for p in people if principal_is_current(p)} != set(to_ids):
        raise HTTPException(409, "A recipient's account is not active.")
    if await resolve_minor_recipients(db, barn_id=horse.get("barn_id"), user_ids=to_ids):
        # resolve_minor_recipients lists a student whose age is not recorded with the minors (unknown age fails
        # closed), so the refusal is worded to be true of either.
        raise HTTPException(422, "Documents are not handed to a minor or to a student whose age is not recorded.")
    rows = await db[pdocs.COLLECTION].find({"id": {"$in": doc_ids}}, {"_id": 0}).to_list(len(doc_ids))
    by_id = {r["id"]: r for r in rows}
    for did in doc_ids:
        row = by_id.get(did)
        if (not row or row.get("provider_user_id") != user.get("id") or row.get("horse_id") != horse["id"]
                or row.get("barn_id") != horse.get("barn_id") or row.get("archived_at")):
            raise HTTPException(404, "Document not found")
        if row.get("status") != pdocs.STATUS_UPLOADED:
            raise HTTPException(409, "Only uploaded documents can be handed off.")
        if row.get("kind") in EXCLUDED_KINDS:
            raise HTTPException(422, "Invoice attachments travel with the invoice, not as a handoff.")
        if not _has_stored_file(row):
            raise HTTPException(409, "This document has no stored file to hand off.")
    ts = _now()
    doc = {
        "id": f"pdh_{key[8:32] if key else uuid.uuid4().hex[:24]}",
        "provider_user_id": user.get("id"),
        "provider_name": user.get("full_name") or user.get("email"),
        "horse_id": horse["id"], "horse_name": horse.get("name"), "barn_id": horse.get("barn_id"),
        "purpose": purpose, "purpose_note": note,
        "document_ids": doc_ids, "recipient_user_ids": to_ids,
        "status": STATUS_ACTIVE, "created_at": ts, "withdrawn_at": None,
        "history": [{"at": ts, "event": "handed_off", "actor_user_id": user.get("id")}],
    }
    try:
        await db[COLLECTION].insert_one({**doc, "_id": key} if key else dict(doc))
    except DuplicateKeyError:
        if not key:
            raise
        prior = await _prior(db, key, user)   # the other send of this request stored it first, and told its readers
        if prior is None:
            raise
        return await _replayed(db, prior, user, asked)
    # Each named recipient who can read it is told, in the app and by email (core/document_handoff_notices). That
    # never raises, so the handoff stands whatever a notice or an email does.
    from core import document_handoff_notices  # call time: it imports this module
    await document_handoff_notices.tell(db, doc, user)
    return doc


async def list_for_provider(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The provider's own handoffs. A row on a horse they no longer hold a grant for stays, so they can still
    withdraw it, and is answered from what it stored (``ended_view``); the others as ``provider_view``."""
    from core.provider_access import provider_granted_horse_ids
    granted = set(await provider_granted_horse_ids(db, user))
    rows = await db[COLLECTION].find({"provider_user_id": user.get("id")}, {"_id": 0}) \
        .sort("created_at", -1).to_list(200)
    # One read for the documents of every active row whose grant holds, then each row counted against its own horse
    # and barn. Nothing is read for a row whose grant has ended.
    wanted = sorted({did for r in rows if r.get("status") == STATUS_ACTIVE and r.get("horse_id") in granted
                     for did in r.get("document_ids") or []})
    docs: Dict[str, Dict[str, Any]] = {}
    if wanted:
        found = await db[pdocs.COLLECTION].find({"id": {"$in": wanted}, "provider_user_id": user.get("id")},
                                                {"_id": 0}).to_list(len(wanted))
        docs = {d["id"]: d for d in found}
    return [provider_view(r, sum(1 for did in r.get("document_ids") or [] if _sendable(docs.get(did), r)))
            if r.get("horse_id") in granted else ended_view(r) for r in rows]


async def withdraw(db, user: Dict[str, Any], handoff_id: str):
    """Returns (view, changed); a repeat withdraw changes nothing. Withdrawing needs no grant; the provider's grants
    are read first only to choose the answer's shape (a row on a horse no longer granted answers as the list shows it),
    so a failed read withdraws nothing and the route owes no audit row."""
    from core.provider_access import provider_granted_horse_ids
    granted = set(await provider_granted_horse_ids(db, user))
    ts = _now()
    result = await db[COLLECTION].update_one(
        {"id": handoff_id, "provider_user_id": user.get("id"), "status": STATUS_ACTIVE},
        {"$set": {"status": STATUS_WITHDRAWN, "withdrawn_at": ts},
         "$push": {"history": {"at": ts, "event": "withdrawn", "actor_user_id": user.get("id")}}})
    row = await db[COLLECTION].find_one({"id": handoff_id, "provider_user_id": user.get("id")}, {"_id": 0})
    if not row:
        raise HTTPException(404, "Handoff not found")
    if result.matched_count != 1 and row.get("status") != STATUS_WITHDRAWN:
        raise HTTPException(409, "This handoff changed. Reload it and try again.")
    return (provider_view(row) if row.get("horse_id") in granted else ended_view(row)), result.matched_count == 1


async def _connected(db, recipient: Dict[str, Any], handoff: Dict[str, Any]) -> bool:
    """The recipient is still someone the provider could hand this horse's
    documents to, in the barn the handoff was made in."""
    uid = recipient.get("id")
    me = await db.users.find_one({"id": uid}, _PRINCIPAL)
    if not principal_is_current(me):
        return False
    horse = await db.horses.find_one({"id": handoff.get("horse_id"), "barn_id": handoff.get("barn_id")},
                                     {"_id": 0, "trainer_id": 1, "barn_id": 1, **FENCE_FIELDS})
    if not horse:
        return False
    if await resolve_minor_recipients(db, barn_id=horse.get("barn_id"), user_ids=[uid]):
        return False
    if is_removed_custodian({"id": uid}, horse):   # FD-27: removed from the horse by its owner
        return False
    if is_owner_of({"id": uid}, horse) or uid == horse.get("trainer_id"):
        return True
    return me.get("barn_id") == horse.get("barn_id") and me.get("role") in pm.RECIPIENT_ROLES


def _sendable(doc: Optional[Dict[str, Any]], handoff: Dict[str, Any]) -> bool:
    """Whether a document row is still one this handoff sends a recipient: the provider's own upload on the handoff's
    horse and barn, uploaded, not archived, not an invoice attachment, with a stored file. The recipient's list and
    download and the provider's count all ask this one question."""
    return bool(doc) and all(doc.get(k) == handoff.get(k) for k in ("horse_id", "barn_id", "provider_user_id")) \
        and doc.get("status") == pdocs.STATUS_UPLOADED and not doc.get("archived_at") \
        and doc.get("kind") not in EXCLUDED_KINDS and _has_stored_file(doc)


async def _documents(db, handoff: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await db[pdocs.COLLECTION].find(
        {"id": {"$in": handoff.get("document_ids") or []}, "horse_id": handoff.get("horse_id"),
         "barn_id": handoff.get("barn_id"), "provider_user_id": handoff.get("provider_user_id"),
         "status": pdocs.STATUS_UPLOADED}, {"_id": 0}).to_list(MAX_DOCUMENTS)
    return [r for r in rows if _sendable(r, handoff)]


def recipient_view(row: Dict[str, Any], documents: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "id": row.get("id"), "horse_id": row.get("horse_id"), "horse_name": row.get("horse_name"),
        "provider_user_id": row.get("provider_user_id"), "provider_name": row.get("provider_name"),
        "purpose": row.get("purpose"), "purpose_note": row.get("purpose_note"), "created_at": row.get("created_at"),
        "documents": [{k: d.get(k) for k in ("id", "kind", "title", "filename", "mime_type", "byte_size",
                                             "uploaded_at")} for d in documents],
    }


async def list_for_recipient(db, user: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = await db[COLLECTION].find({"recipient_user_ids": user.get("id"), "status": STATUS_ACTIVE},
                                     {"_id": 0}).sort("created_at", -1).to_list(200)
    out = []
    for row in rows:
        if await _connected(db, user, row):
            out.append(recipient_view(row, await _documents(db, row)))
    return out


async def recipient_download(db, user: Dict[str, Any], handoff_id: str, document_id: str) -> Dict[str, Any]:
    """The document row this recipient may read through this handoff, or 404. Reads no file: the route sends it."""
    row = await db[COLLECTION].find_one({"id": handoff_id, "recipient_user_ids": user.get("id"),
                                         "status": STATUS_ACTIVE}, {"_id": 0})
    if not row or document_id not in (row.get("document_ids") or []) or not await _connected(db, user, row):
        raise HTTPException(404, "Document not found")
    match = [d for d in await _documents(db, row) if d.get("id") == document_id]
    if not match:
        raise HTTPException(404, "Document not found")
    return match[0]


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index([("recipient_user_ids", 1), ("status", 1), ("created_at", -1)])
    await db[COLLECTION].create_index([("provider_user_id", 1), ("created_at", -1)])
    await db[COLLECTION].create_index("id", unique=True)
