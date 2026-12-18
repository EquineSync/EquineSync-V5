"""FF-31-R002 PR C, B34 controls (#1701 7521004105): a final scan verdict binds to the exact bytes scanned. Dormant.

Part of ``COMMS_FEATURES=attachment_read_recheck``. No scanner is activated here; this is the contract a scanner's
answer must meet.

- **Submission** (``submit``): the API reads the retained object itself (``storage.fetch``), between two reads of its
  identity (``storage.stat``) that must agree, and hashes exactly the bytes it read: lowercase SHA-256. It records an
  immutable submission: the file, the store, the key, the object's identity, the size and the hash. Those are the bytes
  a scanner is given. A store that can't read, or can't name what it holds, makes no submission. Where copies of one
  file sit on different keys (legacy duplicate rows), the caller names the copy (``storage_key``); without it nothing
  is submitted.
- **Identity.** An object is named by its store version (S3 ``VersionId``) where the store keeps versions. The version
  ``"null"`` (an object written while versioning was off or suspended) is no version. Without one it is named by
  ETag, last-modified time and size together. That is no immutable version, and it is weaker than it looks: a
  last-modified time has one-second resolution, so the same bytes uploaded again within the same second (same ETag,
  same size) can't be told apart from the upload that was scanned. A verdict bound that way is never eligible for
  retention as final-byte evidence.
- **Protected recovery files** (``storage_provider == "protected_recovery"``: a file prepared from a private draft,
  such as a participant reply's, with no store key) are submitted from their own retained bytes, read through
  ``recovery_attachments.raw_file``, which decrypts them and checks them against the draft's recorded SHA-256. Their
  identity is ``("recovery", "<private_draft_id>/<private_attachment_id>/<sha256>")``. Those bytes are immutable by
  construction (a manifest and each chunk are written once; another is refused), so a later check doesn't read them
  again: it compares the identity the file row names now, and the bytes are hashed again when they are served. A
  verdict bound to them is eligible for retention. (Review 5 choice, for the lead to confirm.)
- **Verdict** (``bind``, called by ``attachment_scan.record_result``): a clean verdict is final only when it is bound.
  That means it names a submission for this file; any hash the scanner reports for what it scanned equals the
  submission's; and the file's retained object is still the submitted one (same key, and the store names the same
  identity now). Otherwise it is recorded, with its evidence and why it isn't bound, and the file stays not clean:
  - an upload-declared SHA-256 or the store's ETag alone is not a hash of the bytes the API read
    (``declared_hash_only``);
  - no submission at all is ``missing_evidence``;
  - a submission for another file, even one with identical bytes, is ``other_file``;
  - a scanner that saw other bytes is ``hash_mismatch``;
  - an object that changed after it was submitted, identical bytes under another version included, is
    ``object_changed``;
  - a store that can't say what it holds now (an error, no answer, or an object it can't name) is
    ``store_unavailable``: nothing is known to have changed, but nothing is bound either. A read is a 503 then.
  An infected verdict closes the file whatever its evidence says.
- **At a read** (``still_bound``), and at a send (``still_hold``): with the gate and the recheck on, a clean file whose
  retained object is no longer the one its verdict was bound to goes stale. That is judged on the file row's own key:
  a copy whose evidence names another key is stale too. It is pending again, with the old evidence kept, marked
  ``stale`` and no longer eligible for retention, until it is scanned again. Only the verdict that was judged goes
  stale: one that landed meanwhile is left as it is. A list of a message's files reads no store (a stat for each file
  listed would cost too much): it goes on naming a sent file whose object was replaced until a download or a send
  finds the change, which the download refuses; from then on the file is pending and the list leaves it out.
- **Serving** (``pinned``, ``served_bytes_hold``): what is served is the version checked. Where the store names
  versions, a signed link and the API's own read are pinned to the version the verdict was bound to. Where it keeps
  none (a bucket without versioning, or a store with no object versions at all, as Cloudflare R2 is understood to
  be: for the lead to confirm), a signed download link can't be pinned: it reads whatever the key holds when it is
  followed, which may be a later object than the one checked, and nothing here can stop that. Bytes the API serves
  itself are hashed first, and served only when they are the bytes the verdict was bound to; otherwise the file goes
  stale (``bytes_changed``).
"""
from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional, Tuple

SUBMISSIONS = "attachment_scan_submissions"
VERSION = "version"
SURROGATE = "etag_modified_size"
RECOVERY = "recovery"
RECOVERY_PROVIDER = "protected_recovery"
NO_VERSION = "null"   # S3's VersionId for an object written while versioning was off or suspended
_HEX64 = re.compile(r"[0-9a-f]{64}")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hex(value: Any) -> Optional[str]:
    """A claimed SHA-256 as lowercase hex, or None when it isn't one."""
    text = value.strip().lower() if isinstance(value, str) else ""
    return text if _HEX64.fullmatch(text) else None


def rechecking() -> bool:
    """The gate and the recheck both on: the only time a clean verdict is checked against the object retained now."""
    from core import attachment_scan
    return attachment_scan.enabled() and attachment_scan.recheck_enabled()


def identity(stat: Optional[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    """(kind, value) naming the object a store holds now, or None when it holds none or can't say."""
    if not stat or not stat.get("exists"):
        return None
    version = stat.get("version_id")
    if version and str(version) != NO_VERSION:
        return VERSION, str(version)
    if stat.get("etag") and stat.get("last_modified"):
        return SURROGATE, f"{stat['etag']}|{stat['last_modified']}|{stat.get('size')}"
    return None


def _provider(provider):
    if provider is not None:
        return provider
    from storage import get_provider
    return get_provider()


def _evidence_of(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """A file row's own evidence (``scan_result.evidence``), or {} when it has none."""
    result = (row or {}).get("scan_result")
    found = result.get("evidence") if isinstance(result, dict) else None
    return found if isinstance(found, dict) else {}


def _recovery_identity(row: Dict[str, Any], sha256: Optional[str] = None) -> Optional[Tuple[str, str]]:
    """A protected recovery file's identity: its private draft, its private attachment and the SHA-256 of its bytes
    (``sha256``, or else the one its row records). None when the row doesn't name them."""
    draft, item = row.get("private_draft_id"), row.get("private_attachment_id")
    digest = sha256 or _hex(row.get("sha256"))
    if not (isinstance(draft, str) and draft and isinstance(item, str) and item and digest):
        return None
    return RECOVERY, f"{draft}/{item}/{digest}"


def copies(evidence: Dict[str, Any]) -> Dict[str, Any]:
    """A filter on message attachments naming the copies on the object this evidence was submitted from."""
    if evidence.get("identity_kind") == RECOVERY:
        return {"storage_provider": RECOVERY_PROVIDER, "private_draft_id": evidence.get("private_draft_id"),
                "private_attachment_id": evidence.get("private_attachment_id")}
    return {"storage_key": evidence.get("storage_key")}


def _same_copy(row: Dict[str, Any], evidence: Dict[str, Any]) -> bool:
    """Whether this row is a copy on the object the evidence names: judged on the row's own key (or, for a protected
    recovery file, its own private draft and attachment)."""
    if row.get("storage_provider") == RECOVERY_PROVIDER or evidence.get("identity_kind") == RECOVERY:
        return (row.get("storage_provider") == RECOVERY_PROVIDER and evidence.get("identity_kind") == RECOVERY
                and all(isinstance(row.get(k), str) and row.get(k) == evidence.get(k)
                        for k in ("private_draft_id", "private_attachment_id")))
    key = row.get("storage_key")
    return isinstance(key, str) and bool(key) and key == evidence.get("storage_key")


async def _identity_now(row: Dict[str, Any], provider=None) -> Optional[Tuple[str, str]]:
    """What is retained now for this row's own object: None when the store says there is none. Raises where the store
    can't answer, or can't name what it holds. A protected recovery file is immutable by construction, so its identity
    is the one its row names: nothing is read again."""
    if row.get("storage_provider") == RECOVERY_PROVIDER:
        return _recovery_identity(row)
    stat = await _provider(provider).stat(row["storage_key"])
    named = identity(stat) if isinstance(stat, dict) else None
    if named is None and not (isinstance(stat, dict) and stat.get("exists") is False):
        # 4972799261: no answer (a store with no stat, such as the local stub a broken store configuration falls back
        # to), or an object it can't name, says nothing changed: unavailable, never stale. "Not there" is an answer.
        raise LookupError("the store can't name the object it holds")
    return named


async def submit(db, attachment_id: str, *, provider=None, at: Optional[str] = None,
                 storage_key: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Read the file's retained object (a protected recovery file: its own verified bytes), hash exactly its bytes, and
    record the submission. Returns
    ``{"submission_id", "sha256", "data"}`` (``data``: the bytes to hand the scanner), or None when there's no such
    confirmed file, when its copies sit on different keys and ``storage_key`` doesn't name one, or when the store can't
    read it or name it."""
    if not isinstance(attachment_id, str) or not attachment_id:
        return None
    query: Dict[str, Any] = {"id": attachment_id, "status": "uploaded"}
    if storage_key is not None:
        if not isinstance(storage_key, str) or not storage_key:
            return None
        query["storage_key"] = storage_key
    rows = await db.message_attachments.find(query, {"_id": 0}).to_list(None)
    if not rows or any(r.get("storage_key") != rows[0].get("storage_key") for r in rows):
        return None   # no such file, or copies on different keys and the caller didn't say which it means
    row = rows[0]
    if row.get("storage_provider") == RECOVERY_PROVIDER:
        return await _submit_recovery(db, row, at)
    key = row.get("storage_key")
    if not isinstance(key, str) or not key:
        return None
    store = _provider(provider)
    try:
        before = await store.stat(key)
        named = identity(before)
        if named is None:
            return None   # nothing to name
        data = await store.fetch(key)
        after = await store.stat(key)
    except Exception:   # noqa: BLE001 - a store that can't answer now submits nothing
        return None
    size = before.get("size")
    if data is None or identity(after) != named or type(size) is not int or len(data) != size:
        return None   # nothing read, or the object changed while it was read
    sha256 = hashlib.sha256(data).hexdigest()
    doc = {"id": str(uuid.uuid4()), "attachment_id": attachment_id, "storage_provider": row.get("storage_provider"),
           "storage_key": key, "identity_kind": named[0], "storage_version": named[1],
           "storage_etag": before.get("etag"), "byte_size": len(data), "sha256": sha256, "at": at or _now_iso()}
    await db[SUBMISSIONS].insert_one(dict(doc))
    return {"submission_id": doc["id"], "sha256": sha256, "data": data}


async def _submit_recovery(db, row: Dict[str, Any], at: Optional[str]) -> Optional[Dict[str, Any]]:
    """A protected recovery file's submission: exactly the bytes ``raw_file`` returns, which it has checked against
    the draft's recorded SHA-256."""
    from core.recovery_attachments import raw_file
    draft, item = row.get("private_draft_id"), row.get("private_attachment_id")
    if not (isinstance(draft, str) and draft and isinstance(item, str) and item):
        return None
    try:
        metadata, data = await raw_file(db, draft, item)
    except Exception:   # noqa: BLE001 - bytes that can't be read or don't verify submit nothing
        return None
    if not isinstance(data, bytes) or len(data) != metadata.get("size"):
        return None
    sha256 = hashlib.sha256(data).hexdigest()
    named = _recovery_identity(row, sha256)
    doc = {"id": str(uuid.uuid4()), "attachment_id": row["id"], "storage_provider": RECOVERY_PROVIDER,
           "storage_key": None, "private_draft_id": draft, "private_attachment_id": item, "identity_kind": named[0],
           "storage_version": named[1], "storage_etag": None, "byte_size": len(data), "sha256": sha256,
           "at": at or _now_iso()}
    await db[SUBMISSIONS].insert_one(dict(doc))
    return {"submission_id": doc["id"], "sha256": sha256, "data": data}


def _evidence(submission: Optional[Dict[str, Any]], **fields) -> Dict[str, Any]:
    base = {"bound": False, "reason": None, "retention_eligible": False, "submission_id": None, "sha256": None,
            "storage_key": None, "storage_version": None, "identity_kind": None, "storage_etag": None,
            "byte_size": None}
    if submission:
        base.update({"submission_id": submission["id"], **{k: submission.get(k) for k in (
            "sha256", "storage_key", "storage_version", "identity_kind", "storage_etag", "byte_size")}})
        if submission.get("identity_kind") == RECOVERY:
            base.update({k: submission.get(k) for k in ("private_draft_id", "private_attachment_id")})
    return {**base, **fields}


def other_copy() -> Dict[str, Any]:
    """The evidence an answer leaves on a copy of the file that isn't on the object it was submitted from: none of that
    object's evidence, and why (4972799279)."""
    return _evidence(None, reason="other_copy")


async def bind(db, attachment_id: str, *, submission_id: Optional[str], scanned_sha256: Any = None,
               provider=None) -> Dict[str, Any]:
    """The evidence for a verdict on this file: bound, or why not, and whether it may be retained."""
    claimed = _hex(scanned_sha256)
    if not submission_id:
        return _evidence(None, reason="declared_hash_only" if scanned_sha256 is not None else "missing_evidence",
                         claimed_sha256=claimed)
    submission = None
    if isinstance(submission_id, str):
        submission = await db[SUBMISSIONS].find_one({"id": submission_id}, {"_id": 0})
    if not submission or submission.get("attachment_id") != attachment_id:
        return _evidence(None, reason="other_file", claimed_sha256=claimed,
                         submission_id=submission_id if isinstance(submission_id, str) else None)
    if scanned_sha256 is not None and claimed != submission.get("sha256"):
        return _evidence(submission, reason="hash_mismatch", claimed_sha256=claimed)
    held = await db.message_attachments.find_one(
        {"id": attachment_id, "status": "uploaded", **copies(submission)}, {"_id": 0})
    if not held:
        return _evidence(submission, reason="object_changed", claimed_sha256=claimed)
    try:
        now = await _identity_now(held, provider)
    except Exception:   # noqa: BLE001 - a store that can't answer binds nothing, and nothing is known changed
        return _evidence(submission, reason="store_unavailable", claimed_sha256=claimed)
    if now != (submission.get("identity_kind"), submission.get("storage_version")):
        return _evidence(submission, reason="object_changed", claimed_sha256=claimed,
                         current_version=now[1] if now else None)
    return _evidence(submission, bound=True, retention_eligible=submission.get("identity_kind") in (VERSION, RECOVERY),
                     claimed_sha256=claimed)


async def _mark_stale(db, row: Dict[str, Any], ev: Dict[str, Any], reason: str, *,
                      current_version: Optional[str] = None) -> None:
    """The clean verdict this row was judged on no longer holds: pending again, its evidence kept and marked stale.
    Only that verdict: the update names its submission, so a verdict that landed meanwhile is left as it is."""
    from core import attachment_scan
    at = _now_iso()
    fields: Dict[str, Any] = {
        "scan_state": attachment_scan.PENDING, "scan_state_at": at,
        "scan_stale": {"at": at, "reason": reason, "evidence": {**ev, "retention_eligible": False, "stale": True},
                       "current_version": current_version}}
    if ev:   # the file's own evidence stays truthful too
        fields.update({"scan_result.evidence.retention_eligible": False, "scan_result.evidence.stale": True})
    await db.message_attachments.update_many(
        {"id": row.get("id"), "storage_key": row.get("storage_key"), "scan_state": dict(attachment_scan.CLEAN_MATCH),
         "scan_result.evidence.submission_id": ev.get("submission_id")},
        # and no digest is left for the day-90 retention reader to act on (attachment_scan.record_result)
        {"$set": fields, "$unset": {"scan_result.sha256": ""}})


async def still_bound(db, row: Optional[Dict[str, Any]], *, provider=None) -> bool:
    """At a read: whether a clean file's verdict still holds for the object retained now. True for anything that isn't
    a clean file under the gate and the recheck (other rules decide those). A clean file whose object changed, whose
    evidence names another copy's key, or that has no bound evidence, goes stale here: pending again, its old evidence
    kept, marked stale and no longer eligible for retention. A store that can't answer is a 503, and changes nothing."""
    from core import attachment_scan
    if not row or not rechecking():
        return True
    if row.get("scan_state") != attachment_scan.CLEAN:
        return True
    ev = _evidence_of(row)
    reason, now = None, None
    if ev.get("bound") is not True:
        reason = "unbound_clean"
    elif not _same_copy(row, ev):
        reason = "object_changed"
    else:
        try:
            now = await _identity_now(row, provider)
        except Exception:   # noqa: BLE001 - a store that can't answer now opens nothing, and changes nothing
            from fastapi import HTTPException
            raise HTTPException(503, "The file can't be checked just now. Try again.") from None
        if now != (ev.get("identity_kind"), ev.get("storage_version")):
            reason = "object_changed"
    if reason is None:
        return True
    await _mark_stale(db, row, ev, reason, current_version=now[1] if now else None)
    return False


async def still_hold(db, rows: Iterable[Dict[str, Any]], *, provider=None) -> bool:
    """At a send: ``still_bound`` for each file with a bound clean verdict, so an object replaced since its verdict,
    and not yet scanned again, is found (and goes stale) before it reaches anyone. One stat per such file, with both
    switches on; nothing read otherwise. A clean state bound to nothing (recorded under the gate alone) is left as it
    is: the send's own check refuses it as not clean, and demoting it would strand it were the recheck switched off."""
    holds = True
    for row in rows or []:
        if _evidence_of(row).get("bound") is True and not await still_bound(db, row, provider=provider):
            holds = False
    return holds


def pinned(row: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """What a read of this file is pinned to: ``{"version_id": ...}``, the store version its bound clean verdict names,
    with both switches on; {} where there is none to name (a store that keeps no versions, or a file not judged by a
    bound verdict). Pass it to ``storage.fetch`` or ``storage.prepare_read``."""
    from core import attachment_scan
    if not row or not rechecking() or row.get("scan_state") != attachment_scan.CLEAN:
        return {}
    ev = _evidence_of(row)
    version = ev.get("storage_version")
    if (ev.get("bound") is True and ev.get("identity_kind") == VERSION and _same_copy(row, ev)
            and isinstance(version, str) and version):
        return {"version_id": version}
    return {}


async def served_bytes_hold(db, row: Optional[Dict[str, Any]], content: Any) -> bool:
    """Just before the API serves a clean file's bytes itself (with both switches on): whether they are the bytes its
    verdict was bound to, by their SHA-256. Where a read can't be pinned to a version this is what keeps a replacement
    from being served on an old verdict. Bytes that aren't are not served, and the file goes stale (``bytes_changed``).
    True for anything not judged by a clean verdict."""
    from core import attachment_scan
    if not row or not rechecking() or row.get("scan_state") != attachment_scan.CLEAN:
        return True
    ev = _evidence_of(row)
    if ev.get("bound") is not True:
        return False   # never reached past still_bound; refused, and left as it is
    if isinstance(content, (bytes, bytearray)) and hashlib.sha256(content).hexdigest() == ev.get("sha256"):
        return True
    await _mark_stale(db, row, ev, "bytes_changed")
    return False
