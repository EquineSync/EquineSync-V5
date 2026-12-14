"""FU-HLC-01: the shared attachment piece. A record type keeps a stored photo through this module.

A record type describes itself once, as a ``Spec``: its name and slot, its copies (``Rendition``, largest first: the
first is the copy shown, the last the thumbnail), the statement an uploader agrees to, its switch, and its edit rule
as a function (``writer``). Every function here asks the switch, then the rule, before it reads a row or makes a link,
so no caller reaches a photo another way. Slice 1 has one record type, the horse profile photo (core/horse_photo.py).

One upload is one ``media_id`` with a row per copy in ``media_attachments``:

- ``create_intent`` checks the declared files and stores the rows ``upload_pending`` with a signed upload link each
  (the type and the exact length are signed, whatever ``verified_uploads`` says). A newer intent of the same person
  for the same subject and slot withdraws their earlier pending one.
- ``confirm`` checks what the store holds against the intent and reads the bytes themselves: a JPEG that decodes,
  of the declared size, within its long edge, with no EXIF, XMP or IPTC block and nothing after the image. Then, in
  one transaction, the earlier photo is retired, these rows become ``current``, and the record type's
  ``on_current_changed`` runs (the horse clears a typed address there). Only the person who started an upload
  confirms it; confirming twice is one photo.
- ``remove`` archives the current photo, in a transaction with ``on_current_changed``.
- ``links_for`` gives short-lived read links for the current photos of the named subjects; a link lasts
  ``LINK_MINUTES`` and one made earlier is reused while ``LINK_REUSE_MINUTES`` or more remain.
- ``purge_subject`` archives every row of a subject being deleted, whatever the switch says.

Rows leave through core/retention.py: a pending row a week old is swept (object first, then the row), and an archived
row (replaced, removed, withdrawn) is purged 30 days after it was archived. Both passes take only rows whose
``provider`` is the object store, so a row another service holds (a video, later) is left to that service.

Only one photo per subject and slot, and only images, are described here; a spec for anything else is refused until
the slice that builds it.
"""
from __future__ import annotations

import asyncio
import io
import logging
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, FrozenSet, Iterable, List, Optional, Tuple

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import audit

logger = logging.getLogger(__name__)

COLLECTION = "media_attachments"
STATUS_PENDING = "upload_pending"      # core.retention.STATUS_UPLOAD_PENDING: the never-confirmed sweep finds these
STATUS_CURRENT = "current"
STATUS_REPLACED = "replaced"
STATUS_REMOVED = "removed"
STATUS_WITHDRAWN = "withdrawn"
PROVIDER_OBJECT_STORE = "object_store"
UPLOAD_MINUTES = 15
LINK_MINUTES = 15
LINK_REUSE_MINUTES = 10
LINK_CACHE_SIZE = 2000
RETRY_SECONDS = 10                     # a contended save answers "try again" within this

SWITCHED_OFF = "Not Found"             # the switch off: as if the routes were not there
UPLOAD_NOT_FOUND = "This photo upload was not found."
STARTER_ONLY = "Only the person who started this upload can confirm it."
NO_LONGER = "This upload can no longer be confirmed. Choose the photo again."
TOO_LARGE = "This photo's file is too large to save. Choose another photo."
EDGE_TOO_LONG = "This photo is larger than {edge} pixels on its long edge. Choose the photo again."
EMPTY = "This file is empty. Choose the file again."
SAVE_LATER = "The photo could not be saved just now. Try again."
STATEMENT_REQUIRED = "Confirm the statement to save this photo."
NOT_A_PHOTO = {"code": "not_a_photo", "message": "This file is not a JPEG photo this app can show. Choose the photo again."}
# core/upload_verification.py's sentences, for the same checks (here always on).
CHECK_LATER = "The upload could not be checked just now. Try confirming again."
CANNOT_VERIFY = "This storage cannot verify uploads, so the upload cannot be confirmed."
NOT_FINISHED = "The file has not finished uploading."
MISMATCH = "The uploaded file does not match the upload that was started."

# Application segments that carry a camera's description of the picture: APP1 holds EXIF (with any location) and
# XMP, APP13 holds IPTC. A photo prepared in the browser has neither.
_REFUSED_SEGMENTS = frozenset({0xE1, 0xED})
_SHOWN_MODES = frozenset({"RGB", "L"})


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Rendition:
    name: str
    mime_types: FrozenSet[str]
    max_bytes: int
    max_edge: int


@dataclass(frozen=True)
class Subject:
    """What the record type's rule answers: the record the photo belongs to, and where it lives."""
    subject_id: str
    barn_id: Optional[str]
    horse_id: Optional[str]


@dataclass(frozen=True)
class Statement:
    """What an uploader agrees to. A new wording takes a new key, so a row keeps which wording was agreed."""
    key: str
    text: str


@dataclass(frozen=True)
class Spec:
    subject_type: str
    slot: str
    kind: str
    storage_kind: str
    single: bool
    renditions: Tuple[Rendition, ...]
    statement: Optional[Statement]
    enabled: Callable[[], bool]
    # writer(db, user, subject_id) -> Subject, or the rule's own refusal (an HTTPException).
    writer: Callable[[Any, Dict[str, Any], str], Awaitable[Subject]]
    audit_action: str
    audit_resource_type: str
    # on_current_changed(db, subject, *, session, media_changed) -> whether a typed address was cleared. Runs in the
    # transaction that changes the current photo, and on every remove.
    on_current_changed: Optional[Callable[..., Awaitable[bool]]] = None

    def __post_init__(self):
        import storage
        if self.kind != "image":
            raise ValueError("Only an image is described here; another kind needs its own slice.")
        if not self.single:
            raise ValueError("Only one photo per subject and slot is described here; many photos need their own slice.")
        names = [r.name for r in self.renditions]
        if not names or len(set(names)) != len(names):
            raise ValueError("A record type names at least one rendition, each once.")
        allowed, cap = storage.ALLOWED_MIME[self.storage_kind], storage.MAX_BYTES[self.storage_kind]
        for rendition in self.renditions:
            if not rendition.mime_types or not set(rendition.mime_types) <= allowed or rendition.max_bytes > cap:
                raise ValueError(f"The {rendition.name} rendition must fit storage's {self.storage_kind} kind.")


# ---- signed read links ----

_LINKS: "OrderedDict[str, Tuple[str, datetime]]" = OrderedDict()


def reset_link_cache() -> None:
    _LINKS.clear()


def read_link(key: str) -> str:
    """A read link for ``key`` that lasts LINK_MINUTES; one made earlier is reused while LINK_REUSE_MINUTES remain."""
    now = now_utc()
    cached = _LINKS.get(key)
    if cached is not None and cached[1] - now >= timedelta(minutes=LINK_REUSE_MINUTES):
        _LINKS.move_to_end(key)
        return cached[0]
    import storage
    url = storage.get_provider().prepare_read(key=key, ttl_minutes=LINK_MINUTES)
    _LINKS[key] = (url, now + timedelta(minutes=LINK_MINUTES))
    _LINKS.move_to_end(key)
    while len(_LINKS) > LINK_CACHE_SIZE:
        _LINKS.popitem(last=False)
    return url


# ---- helpers ----

def _require_on(spec: Spec) -> None:
    if not spec.enabled():
        raise HTTPException(404, SWITCHED_OFF)


def _iso(value: datetime) -> str:
    return value.isoformat()


def _mime(value: Any) -> str:
    return str(value or "").split(";", 1)[0].strip().lower()


def _label(mime_types: Iterable[str]) -> str:
    import storage
    names = [name for mime, name in storage._TYPE_NAMES if mime in mime_types]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


def _whole(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _subject_query(spec: Spec, subject_id: str) -> Dict[str, Any]:
    return {"subject_type": spec.subject_type, "subject_id": subject_id, "slot": spec.slot}


def _require_statement(spec: Spec, statement_key: Optional[str]) -> None:
    if spec.statement is not None and statement_key != spec.statement.key:
        raise HTTPException(422, {"code": "statement_required", "message": STATEMENT_REQUIRED,
                                  "statement": {"key": spec.statement.key, "text": spec.statement.text}})


def _declared(spec: Spec, files: Any) -> Dict[str, Dict[str, Any]]:
    """The files the intent names, checked against the record type's copies; or the refusal of the first that fails."""
    import storage
    names = [r.name for r in spec.renditions]
    if not isinstance(files, dict) or set(files) != set(names):
        raise HTTPException(422, f"Send one file for each of: {', '.join(names)}.")
    declared = {}
    for rendition in spec.renditions:
        info = files[rendition.name] if isinstance(files[rendition.name], dict) else {}
        size, width, height = (_whole(info.get(k)) for k in ("byte_size", "width", "height"))
        if size is None or width is None or height is None or width < 1 or height < 1:
            raise HTTPException(422, f"Give the {rendition.name} file's size and pixel width and height as whole numbers.")
        mime = _mime(info.get("mime_type"))
        if mime not in rendition.mime_types:
            raise HTTPException(400, f"This file type is not accepted here. Use a {_label(rendition.mime_types)} file.")
        if size <= 0:
            raise HTTPException(400, EMPTY)
        if size > rendition.max_bytes:
            raise HTTPException(400, TOO_LARGE)
        storage.validate_upload(spec.storage_kind, mime, size)   # storage's own limits stand too
        if max(width, height) > rendition.max_edge:
            raise HTTPException(400, EDGE_TOO_LONG.format(edge=rendition.max_edge))
        declared[rendition.name] = {"mime_type": mime, "byte_size": size, "width": width, "height": height}
    return declared


def _is_clean_jpeg(data: bytes) -> bool:
    """Every segment walked from the start-of-image marker to the first end-of-image marker, which must be the file's
    last two bytes; no EXIF, XMP or IPTC block on the way."""
    n = len(data)
    if data[:3] != b"\xff\xd8\xff":
        return False
    i = 2
    while i < n:
        if data[i] != 0xFF:
            return False
        while i < n and data[i] == 0xFF:          # fill bytes may precede a marker
            i += 1
        if i >= n:
            return False
        marker = data[i]
        i += 1
        if marker == 0xD9:                        # end of image
            return i == n
        if marker == 0xD8 or marker == 0x00:
            return False
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            continue                              # markers without a length
        if i + 2 > n:
            return False
        length = (data[i] << 8) | data[i + 1]
        if length < 2 or i + length > n or marker in _REFUSED_SEGMENTS:
            return False
        i += length
        if marker == 0xDA:                        # start of scan: coded data runs to the next real marker
            while True:
                j = data.find(b"\xff", i)
                if j < 0 or j + 1 >= n:
                    return False
                following = data[j + 1]
                if following == 0x00 or 0xD0 <= following <= 0xD7:
                    i = j + 2                     # a stuffed byte or a restart marker
                    continue
                if following == 0xFF:
                    i = j + 1
                    continue
                i = j
                break
    return False


def _shows(data: bytes, width: int, height: int, max_edge: int) -> bool:
    """A JPEG of exactly the declared size, within the long edge, that decodes whole. The size is read from the
    header before anything is decoded, so the work is bounded by the long edge."""
    if not _is_clean_jpeg(data):
        return False
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
            if image.size != (width, height) or max(image.size) > max_edge or image.mode not in _SHOWN_MODES:
                return False
            image.verify()
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
            image.load()
    except Exception:  # noqa: BLE001 - any failure to read it is the same answer: not a photo this app shows
        return False
    return True


async def _check_stored(provider, row: Dict[str, Any], rendition: Rendition) -> Dict[str, Any]:
    """What the store holds for one copy, checked against its row and its bytes; or why the confirmation cannot
    stand. Returns the store's view as read before the bytes; its ETag is recorded with the row."""
    key = row["storage_key"]
    try:
        stat = await provider.stat(key)
    except Exception:  # noqa: BLE001 - a store error is not a verdict on the file
        raise HTTPException(503, CHECK_LATER) from None
    if stat is None:
        raise HTTPException(409, CANNOT_VERIFY)
    if not stat.get("exists"):
        raise HTTPException(409, NOT_FINISHED)
    try:
        size = int(stat.get("size"))
    except (TypeError, ValueError):
        size = -1
    declared = int(row.get("byte_size") or 0)
    stored_type = _mime(stat.get("content_type"))
    if size != declared or size > rendition.max_bytes or stored_type not in rendition.mime_types \
            or stored_type != _mime(row.get("mime_type")):
        raise HTTPException(409, MISMATCH)
    try:
        data = await provider.fetch(key)
    except Exception:  # noqa: BLE001
        raise HTTPException(503, CHECK_LATER) from None
    if not data:
        raise HTTPException(503, CHECK_LATER)
    if len(data) != declared:
        raise HTTPException(409, MISMATCH)
    if not await asyncio.to_thread(_shows, data, int(row.get("width") or 0), int(row.get("height") or 0),
                                   rendition.max_edge):
        raise HTTPException(409, NOT_A_PHOTO)
    return stat


class _Raced(Exception):
    """Another write changed the rows between this transaction's reads and writes: decide again."""


async def _in_transaction(db, work):
    """``work(session)`` in one snapshot transaction. A transient error, a lost claim or a second current photo
    landing first decides again, for at most RETRY_SECONDS; then, or on any other store error, nothing was changed
    and the answer is 503. Deciding again is safe: ``work`` reads the rows it changes first."""
    deadline = time.monotonic() + RETRY_SECONDS
    attempt = 0
    while True:
        try:
            async with await db.client.start_session() as session:
                async with session.start_transaction(read_concern=ReadConcern("snapshot"),
                                                     write_concern=WriteConcern("majority"), max_commit_time_ms=10000):
                    return await work(session)
        except (_Raced, PyMongoError) as exc:
            again = isinstance(exc, (_Raced, DuplicateKeyError)) or exc.has_error_label("TransientTransactionError") \
                or exc.has_error_label("UnknownTransactionCommitResult")
            if again and time.monotonic() < deadline:
                attempt += 1
                await asyncio.sleep(min(0.02 * attempt, 0.3))
                continue
            logger.warning("media attachment change not saved", exc_info=True)
            raise HTTPException(503, SAVE_LATER) from None


def _view(spec: Spec, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    by_name = {row["rendition"]: row for row in rows}
    shown, small = by_name[spec.renditions[0].name], by_name[spec.renditions[-1].name]
    return {"media_id": shown["media_id"], "kind": shown.get("kind"), "source": "uploaded",
            "url": read_link(shown["storage_key"]), "thumb_url": read_link(small["storage_key"]),
            "width": shown.get("width"), "height": shown.get("height"), "uploaded_at": shown.get("confirmed_at")}


async def _audit(db, spec: Spec, user, subject: Subject, event: str, resource_id: Optional[str],
                 metadata: Dict[str, Any], request=None) -> None:
    await audit.record(action=f"{spec.audit_action}.{event}", user=user, barn_id=subject.barn_id, request=request,
                       resource_type=spec.audit_resource_type, resource_id=resource_id,
                       metadata={"subject_id": subject.subject_id, **metadata}, _db=db)


# ---- the functions a record type's routes call ----

async def create_intent(db, user: Dict[str, Any], spec: Spec, subject_id: str, files: Any, *,
                        statement_key: Optional[str], request=None) -> Dict[str, Any]:
    _require_on(spec)
    subject = await spec.writer(db, user, subject_id)
    _require_statement(spec, statement_key)
    declared = _declared(spec, files)
    import storage
    provider = storage.get_provider()
    media_id = "med_" + uuid.uuid4().hex
    created = _iso(now_utc())
    rows, uploads, sizes = [], {}, {}
    for rendition in spec.renditions:
        info = declared[rendition.name]
        key = storage.build_key("default", spec.storage_kind, None, f"{media_id}-{rendition.name}.jpg",
                                barn_id=subject.barn_id or "primary")
        intent = provider.prepare_upload(key=key, mime=info["mime_type"], byte_size=info["byte_size"],
                                         ttl_minutes=UPLOAD_MINUTES, signed_length=info["byte_size"])
        rows.append({"id": uuid.uuid4().hex, "media_id": media_id, **_subject_query(spec, subject.subject_id),
                     "horse_id": subject.horse_id, "barn_id": subject.barn_id, "kind": spec.kind,
                     "provider": PROVIDER_OBJECT_STORE, "rendition": rendition.name, "storage_key": key,
                     "storage_provider": provider.name(), **info, "single": spec.single, "status": STATUS_PENDING,
                     "statement_key": statement_key if spec.statement is not None else None,
                     "uploaded_by_user_id": user.get("id"), "uploaded_by_role": user.get("role"), "created_at": created})
        uploads[rendition.name] = {"upload_url": intent.upload_url, "upload_method": intent.upload_method,
                                   "mime_type": info["mime_type"], "expires_at": intent.expires_at}
        sizes[rendition.name] = info["byte_size"]
    await db[COLLECTION].insert_many(rows)
    # The person's earlier upload for this subject and slot, never confirmed, is withdrawn: the purge takes it.
    await db[COLLECTION].update_many(
        {**_subject_query(spec, subject.subject_id), "status": STATUS_PENDING, "uploaded_by_user_id": user.get("id"),
         "media_id": {"$ne": media_id}},
        {"$set": {"status": STATUS_WITHDRAWN, "archived_at": created, "archived_by": user.get("id")}})
    await _audit(db, spec, user, subject, "upload_intent", media_id,
                 {"media_ids": [media_id], "sizes": sizes, "uploader_role": user.get("role")}, request)
    return {"media_id": media_id, "expires_at": min(u["expires_at"] for u in uploads.values()), "uploads": uploads}


async def confirm(db, user: Dict[str, Any], spec: Spec, subject_id: str, media_id: str, *,
                  request=None) -> Dict[str, Any]:
    _require_on(spec)
    subject = await spec.writer(db, user, subject_id)
    names = [r.name for r in spec.renditions]
    query = {**_subject_query(spec, subject.subject_id), "media_id": str(media_id), "rendition": {"$in": names}}
    rows = await db[COLLECTION].find(query, {"_id": 0}).to_list(None)
    if not rows:
        raise HTTPException(404, UPLOAD_NOT_FOUND)
    if any(row.get("uploaded_by_user_id") != user.get("id") for row in rows):
        raise HTTPException(403, STARTER_ONLY)
    statuses = {row.get("status") for row in rows}
    if statuses == {STATUS_CURRENT} and len(rows) == len(names):
        return _view(spec, rows)
    if statuses != {STATUS_PENDING} or len(rows) != len(names):
        raise HTTPException(409, NO_LONGER)
    import storage
    provider = storage.get_provider()
    by_name = {row["rendition"]: row for row in rows}
    checked = {r.name: await _check_stored(provider, by_name[r.name], r) for r in spec.renditions}
    confirmed = _iso(now_utc())

    async def work(session):
        found = await db[COLLECTION].find(query, {"_id": 0, "status": 1}, session=session).to_list(None)
        now_statuses = {row.get("status") for row in found}
        if now_statuses == {STATUS_CURRENT}:
            return None                                       # an earlier confirmation of this upload landed
        if now_statuses != {STATUS_PENDING}:
            raise HTTPException(409, NO_LONGER)
        earlier = await db[COLLECTION].find(
            {**_subject_query(spec, subject.subject_id), "status": STATUS_CURRENT, "media_id": {"$ne": media_id}},
            {"_id": 0, "media_id": 1}, session=session).to_list(None)
        replaced = sorted({row["media_id"] for row in earlier})
        if replaced:
            await db[COLLECTION].update_many(
                {**_subject_query(spec, subject.subject_id), "status": STATUS_CURRENT, "media_id": {"$in": replaced}},
                {"$set": {"status": STATUS_REPLACED, "archived_at": confirmed, "archived_by": user.get("id"),
                          "replaced_by_media_id": media_id}}, session=session)
        for name, stat in checked.items():
            claimed = await db[COLLECTION].update_one(
                {**query, "rendition": name, "status": STATUS_PENDING},
                {"$set": {"status": STATUS_CURRENT, "confirmed_at": confirmed, "etag": stat.get("etag")}},
                session=session)
            if claimed.modified_count != 1:
                raise _Raced()
        had_typed = False
        if spec.on_current_changed is not None:
            had_typed = bool(await spec.on_current_changed(db, subject, session=session, media_changed=True))
        return replaced, had_typed

    decided = await _in_transaction(db, work)
    rows = await db[COLLECTION].find(query, {"_id": 0}).to_list(None)
    if decided is not None:
        replaced, had_typed = decided
        await _audit(db, spec, user, subject, "set", media_id,
                     {"media_ids": [media_id], "replaced_media_ids": replaced,
                      "sizes": {name: int(by_name[name].get("byte_size") or 0) for name in names},
                      "uploader_role": user.get("role"), "had_typed_address": had_typed}, request)
        for old in replaced:
            await _audit(db, spec, user, subject, "replaced", old, {"media_ids": [old], "replaced_by_media_id": media_id},
                         request)
    return _view(spec, rows)


async def remove(db, user: Dict[str, Any], spec: Spec, subject_id: str, *, request=None) -> Dict[str, bool]:
    _require_on(spec)
    subject = await spec.writer(db, user, subject_id)
    archived = _iso(now_utc())

    async def work(session):
        current = await db[COLLECTION].find({**_subject_query(spec, subject.subject_id), "status": STATUS_CURRENT},
                                            {"_id": 0, "media_id": 1}, session=session).to_list(None)
        media_ids = sorted({row["media_id"] for row in current})
        if media_ids:
            await db[COLLECTION].update_many(
                {**_subject_query(spec, subject.subject_id), "status": STATUS_CURRENT, "media_id": {"$in": media_ids}},
                {"$set": {"status": STATUS_REMOVED, "archived_at": archived, "archived_by": user.get("id")}},
                session=session)
        had_typed = False
        if spec.on_current_changed is not None:
            had_typed = bool(await spec.on_current_changed(db, subject, session=session, media_changed=bool(media_ids)))
        return media_ids, had_typed

    media_ids, had_typed = await _in_transaction(db, work)
    removed = bool(media_ids) or had_typed
    if removed:
        await _audit(db, spec, user, subject, "removed", media_ids[0] if media_ids else None,
                     {"media_ids": media_ids, "had_typed_address": had_typed}, request)
    return {"removed": removed}


async def links_for(db, spec: Spec, subject_ids: Iterable[Any], rendition: str) -> Dict[str, Dict[str, Any]]:
    """The current photo of each named subject that has one, as a read link; nothing with the switch off. The caller
    has decided the reader may see these subjects."""
    if not spec.enabled():
        return {}
    ids = sorted({str(s) for s in subject_ids if s})
    if not ids:
        return {}
    rows = await db[COLLECTION].find(
        {"subject_type": spec.subject_type, "subject_id": {"$in": ids}, "slot": spec.slot, "rendition": rendition,
         "status": STATUS_CURRENT, "provider": PROVIDER_OBJECT_STORE, "kind": spec.kind},
        {"_id": 0, "subject_id": 1, "media_id": 1, "kind": 1, "storage_key": 1, "width": 1, "height": 1,
         "confirmed_at": 1}).to_list(None)
    return {row["subject_id"]: {"media_id": row["media_id"], "kind": row.get("kind"), "url": read_link(row["storage_key"]),
                                "width": row.get("width"), "height": row.get("height"),
                                "uploaded_at": row.get("confirmed_at")}
            for row in rows if row.get("storage_key")}


async def purge_subject(db, spec: Spec, subject_id: str, *, actor: Dict[str, Any]) -> int:
    """Archive every pending and current row of a subject being deleted, whatever the switch says; the retention
    purge then removes their objects and rows. Returns how many rows were archived."""
    result = await db[COLLECTION].update_many(
        {**_subject_query(spec, str(subject_id)), "status": {"$in": [STATUS_PENDING, STATUS_CURRENT]}},
        {"$set": {"status": STATUS_REMOVED, "archived_at": _iso(now_utc()), "archived_by": (actor or {}).get("id")}})
    return int(result.modified_count)


async def ensure_indexes(db) -> None:
    collection = db[COLLECTION]
    await collection.create_index([("subject_type", 1), ("subject_id", 1), ("slot", 1), ("rendition", 1)],
                                  unique=True, name="one_current_per_subject_slot_rendition",
                                  partialFilterExpression={"status": STATUS_CURRENT, "single": True})
    await collection.create_index([("media_id", 1)])
    await collection.create_index([("status", 1), ("created_at", 1)])
    await collection.create_index([("subject_type", 1), ("subject_id", 1), ("slot", 1), ("status", 1),
                                   ("rendition", 1)])
