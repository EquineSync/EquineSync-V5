"""Export manifest of a horse's original documents (FF-31-R010). Dormant:
the route answers 404 unless ``COMMS_FEATURES`` names ``media_export``.

One rule decides what is in it: the export never widens access. A file is
included exactly when the requester's own download of it would be served
today, through the same horse check and the same status rules as
``GET /horses/{id}/documents/{doc}/download``. Every file on the horse that
is left out is listed with the reason, and file classes this export does
not yet cover are named, so the manifest never reads as complete when it
is not.

Fidelity: each included file names its original bytes (size and checksum,
and where the checksum came from: the uploader's sha256, or the storage
ETag recorded when the stored object was verified) and carries a
short-lived read link or the API path that serves it. The manifest holds no
file bytes; the reader fetches each original and can check it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core import comms_features
from core import horse_documents as hdocs
from storage import get_provider

FEATURE = "media_export"
MANIFEST_VERSION = 1
CLASS_HORSE_DOCUMENT = "horse_document"
RULE = ("Includes every document on this horse that you can download today, as the original file, newest first. "
        "Revoked documents, earlier versions kept privately and your own unfinished uploads are listed with the reason "
        "they are left out. Links expire after %d minutes; export again for fresh ones. A file EquineSync serves itself "
        "(one kept in private recovery, or one whose filename is not shown to you) has a download path instead of a "
        "link: open it while signed in to EquineSync, which checks it as it is served."
        % hdocs.READ_TTL_MINUTES)
# Classes a later release adds; named so the manifest never claims completeness.
NOT_YET_COVERED = [
    {"class": "provider_document",
     "reason": "Documents a service provider shared about this horse are not in this export yet."},
]
# The download route's own rules (routes/horse_documents.download_document and hdocs.read_url).
# FF-31-R006: a version replaced by a correction is served by neither path, so it is left out here too.
SERVED_STATUSES = hdocs.SERVED_STATUSES
RECOVERY_SERVED_STATUSES = hdocs.SERVED_STATUSES
OMIT_REASONS = {
    hdocs.STATUS_REVOKED: "revoked: no longer served",
    hdocs.STATUS_PENDING: "upload not confirmed",
    "upload_abandoned": "upload not confirmed",
    hdocs.STATUS_SUPERSEDED: "earlier version kept privately: not served",
}
MAX_FILES = 1000


def enabled() -> bool:
    return comms_features.enabled(FEATURE)


def _checksum(row: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if row.get("sha256"):
        out["sha256"] = row["sha256"]
        # Private recovery keeps the bytes and computed this itself; a storage
        # upload's sha256 is what the uploader declared.
        out["sha256_source"] = "server" if row.get("storage_provider") == "protected_recovery" else "uploader"
    if row.get("storage_etag"):
        out["storage_etag"] = row["storage_etag"]
        out["storage_verified_at"] = row.get("storage_verified_at")
    return out


async def _recovery_ready(db, row: Dict[str, Any]) -> bool:
    """The checks the recovery download makes before reading bytes: both ids,
    the draft under the current retention policy, and the attachment in state
    ready. (Chunk completeness and the checksum are verified as the file is
    served.)"""
    from core.recovery_attachments import COLLECTION as RECOVERY_ATTACHMENTS
    draft_id, attachment_id = row.get("private_draft_id"), row.get("private_attachment_id")
    if not draft_id or not attachment_id:
        return False
    draft = await db.private_input_recovery.find_one({"draft_id": draft_id}, {"_id": 0, "retention_policy_id": 1})
    if draft is None:
        return False
    from core.recovery_disposition import require_current_policy
    try:
        require_current_policy(draft)  # the download refuses a draft under an older policy
    except Exception:
        return False
    item = await db[RECOVERY_ATTACHMENTS].find_one({"_id": f"{draft_id}:{attachment_id}"}, {"state": 1})
    return bool(item and item.get("state") == "ready")


async def _omission(db, row: Dict[str, Any]) -> Optional[str]:
    """Why the download would refuse this file, or None when it would serve it."""
    recovery = row.get("storage_provider") == "protected_recovery"
    status = row.get("status")
    if status not in (RECOVERY_SERVED_STATUSES if recovery else SERVED_STATUSES):
        return OMIT_REASONS.get(status, "not served (%s)" % status)
    if recovery and not await _recovery_ready(db, row):
        return "retained file unavailable"
    if not recovery and not row.get("storage_key"):
        return "no stored file"
    return None


def _listable_omission(user: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """An omitted file is named only where the documents list already shows it
    to this reader: history (revoked, superseded) and their own pending upload.
    Archived rows and other people's unfinished uploads are not shown today,
    so the export does not name them either."""
    # "upload_abandoned" is a pending upload the retention sweep has claimed for removal (FF-31-R011).
    if row.get("status") in (hdocs.STATUS_PENDING, "upload_abandoned"):
        return row.get("uploaded_by_user_id") == user.get("id")
    return True


def _entry(row: Dict[str, Any], horse_id: str, provider, safe: Dict[str, Any]) -> Dict[str, Any]:
    entry = {"class": CLASS_HORSE_DOCUMENT, "id": row["id"], "filename": safe.get("filename"),
             "title": safe.get("title"), "kind": safe.get("kind"), "kind_label": safe.get("kind_label"),
             "status": row.get("status"), "mime_type": row.get("mime_type"), "byte_size": row.get("byte_size"),
             "uploaded_at": row.get("uploaded_at") or row.get("created_at"),
             # Founder, 7 Nov 2026 (D-V11): who issued it and who filed it are never hidden from the owner.
             "issuer": safe.get("issuer"), "issuer_entry": safe.get("issuer_entry"),
             "uploaded_by_name": safe.get("uploaded_by_name"), "uploaded_by_role": safe.get("uploaded_by_role"),
             "filed_by_previous_owner": safe.get("filed_by_previous_owner"),
             "uploaded_by_barn_name": safe.get("uploaded_by_barn_name"),
             "supersedes_document_id": row.get("supersedes_document_id"),
             "superseded_by_document_id": row.get("superseded_by_document_id"),
             "checksum": _checksum(row)}
    if row.get("storage_provider") == "protected_recovery" or (row.get("filename") and not safe.get("filename")):
        # The API serves these bytes itself: there is no storage link, or (FD11) the link's key would carry a
        # filename this reader is not given.
        entry["download_path"] = f"/horses/{horse_id}/documents/{row['id']}/download"
    else:
        entry["url"] = provider.prepare_read(key=row["storage_key"], ttl_minutes=hdocs.READ_TTL_MINUTES)
        entry["url_ttl_minutes"] = hdocs.READ_TTL_MINUTES
    return entry


async def horse_manifest(db, user: Dict[str, Any], horse_id: str) -> Dict[str, Any]:
    horse, viewer = await hdocs.resolve_horse_for_reader(db, user, horse_id)  # the download's own check
    hdocs.refuse_minor_owner(viewer)
    # Archived rows are never served or shown, so they are not in the export.
    query = {"horse_id": horse["id"], "archived_at": {"$exists": False}}
    total = await db[hdocs.COLLECTION].count_documents(query)
    rows = await db[hdocs.COLLECTION].find(query, {"_id": 0}).sort([("created_at", -1), ("id", 1)]).to_list(MAX_FILES)
    truncated = total > len(rows)
    provider = get_provider()
    included: List[Dict[str, Any]] = []
    omitted: List[Dict[str, Any]] = []
    view_ctx = await hdocs.view_context(db, horse)   # FD11: one owner list and minor cache for the whole manifest
    for row in rows:
        reason = await _omission(db, row)
        if not reason:
            included.append(_entry(row, horse["id"], provider, await hdocs.view(db, horse, row, view_ctx)))
        elif _listable_omission(user, row):
            # FD11: the filename as view gives it, withheld with a previous owner's name.
            shown = await hdocs.view(db, horse, row, view_ctx)
            omitted.append({"class": CLASS_HORSE_DOCUMENT, "id": row["id"], "filename": shown.get("filename"), "reason": reason})
    return {
        "manifest_version": MANIFEST_VERSION,
        "horse": {"id": horse["id"], "name": horse.get("name") or "Horse"},
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "viewer": viewer,
        "rule": RULE,
        "complete": not truncated,
        "barn_id": horse.get("barn_id"),
        # When capped, the newest documents are kept; the older ones are not in this file.
        "truncated_after": rows[-1].get("created_at") if truncated and rows else None,
        "counts": {"included": len(included), "omitted": len(omitted)},
        "included": included,
        "omitted": omitted,
        "not_yet_covered": NOT_YET_COVERED,
    }
