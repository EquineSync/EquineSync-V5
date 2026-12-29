"""One guardian's exact-file consent for one intended practice report.

The report request id is part of the consent before upload. The report's existing
unique (barn, request_id) index makes the private reference single-use, including
concurrent submissions. Bytes stay in this collection, outside public storage.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import logging
import re
import struct
import zlib

from fastapi import HTTPException
from PIL import Image
from pymongo.errors import DuplicateKeyError

from core import barn_members, billing_responsibility, minor_safety as ms
from core import own_lessons, practice_assignments as pa, student_reach, training_events as te, training_features
from core.account_context import fallback_membership_for_user
from core.account_memberships import PRINCIPAL_STATUS_PROJECTION, SOURCE_USERS_MIRROR
from core.active_barn import barns_for
from core.tenancy import resolve_barn_id

COLLECTION = "private_practice_media"
POLICY = "practice-media-v1"
PURPOSE = "private_practice_review"
MIME = "image/png"
MAX_BYTES = 1024 * 1024
logger = logging.getLogger(__name__)


def enabled():
    return training_features.enabled(training_features.PRACTICE) and training_features.enabled(training_features.PRACTICE_MEDIA)


def deny():
    raise HTTPException(404, "Not found", headers={"Cache-Control": "private, no-store"})


def invalid():
    raise HTTPException(422, "A confirmed private practice file is required.")


def _live():
    now = datetime.now(timezone.utc)
    return {"purpose": PURPOSE, "policy_version": POLICY, "mime_type": MIME, "revoked_at": None,
            "effective_at": {"$lte": now}, "expires_at": {"$gt": now}}


def _active_member(person):
    return (barn_members.person_is_current(person) and not person.get("deleted_at")
            and (person.get("account_status") or "active") == "active"
            and (person.get("role_status") or "active") == "active" and person.get("status") != "inactive")


async def _photo_member(db, actor, user_id, roles):
    person = await billing_responsibility.member_in_context(db, actor, user_id)
    if not _active_member(person) or person.get("role") not in roles:
        deny()
    barn = resolve_barn_id(actor)
    # An explicit local facility row owns standing even after withdrawal; a
    # still-active compatibility mirror must not resurrect it. Within the
    # explicit rows use the same oldest-current-role rule as the barn switcher.
    query = {"user_id": user_id, "account_type": "facility", **barn_members.placed_at(barn)}
    fields = {"role": 1, "role_status": 1, "membership_status": 1, "source": 1}
    local = await db.account_memberships.find(query, fields).sort("_id", 1).to_list(None)
    explicit = [row for row in local if row.get("source") != SOURCE_USERS_MIRROR]
    if not explicit:
        if person.get("home_barn_id") != barn:
            deny()
        # member_in_context fills an absent barn with primary. Only the stored
        # workspace can establish a facility home behind a compatibility mirror.
        stored = await db.users.find_one({"id": user_id}, {**PRINCIPAL_STATUS_PROJECTION, "workspace": 1,
                                                          "barn_id": 1, "role": 1, "deleted_at": 1})
        if not stored or not _active_member(stored) or stored.get("role") != person.get("role"):
            deny()
        fallback = fallback_membership_for_user(stored)
        if fallback.get("account_type") != "facility" or fallback.get("barn_id") != barn:
            deny()
        if not local:
            # account_context synthesizes a home membership only for an
            # account with no durable membership rows at all.
            if await db.account_memberships.find_one({"user_id": user_id}, {"_id": 1}):
                deny()
            local = [fallback]
    current = next((row for row in explicit or local if row.get("membership_status") == "active"
                    and str(row.get("role_status") or "active").strip().lower() == "active"), {})
    role = current.get("role")
    if not isinstance(role, str) or role.strip() not in roles:
        deny()
    return person


async def _parties(db, actor, item, guardian_id, *, held=None):
    """Rebuild both current principals in this barn, even on the reviewer's read.

    ``held`` is a consent that a saved report holds (``_held_by``). Its item terms were fixed
    when the family reported, so they are read from the consent: editing, moving, archiving or
    restoring the item afterwards does not close the photo. Every check on the people is still
    made, as for any other read.
    """
    barn = resolve_barn_id(actor)
    terms = held if held is not None else {"version": item["version"], "item_version": item["text_version"]}
    try:
        guardian = await _photo_member(db, actor, guardian_id, own_lessons.ROLES)
        rider = await pa._family_rider(db, guardian, item["rider_id"])
        student_id = rider.get("student_profile_id")
        reviewer = rider.get("trainer_id")
        if (not reviewer or reviewer == guardian_id or item["barn_id"] != barn
                or (held is None and item["status"] != "active")):
            deny()
        trainer = await _photo_member(db, actor, reviewer, {"trainer"})
        # A reviewer the rider's student is withheld from gets no photo of them, and no grant names them.
        if (await student_reach.withheld_from(db, user_id=reviewer, unread=student_reach.RIDER_UNREAD)).holds_rider(rider):
            deny()
        await pa._require_author(db, trainer, rider)
        await pa._guard_minor_contact(db, trainer, rider)
        pairs = await ms.load_verified_guardian_linked_students(db, barn_id=barn, guardian_user_id=guardian_id,
                                                                authority_as_of=datetime.now(timezone.utc))
        for pair in pairs:
            student, link = pair["student"], pair["guardian_link"]
            if (student["id"] == student_id and ms.minor_status_for_student(student) in
                    {ms.MINOR_STATUS_UNDER_13, ms.MINOR_STATUS_MINOR_13_TO_17}
                    and student.get("linked_user_id") not in {guardian_id, reviewer} and link.get("id")
                    and own_lessons._available(student) and link.get("consent_status") == "granted"
                    and not link.get("revoked_at")
                    and ms.guardian_link_stands(link, student=student, required_scope=ms.AUTHORITY_SCOPE_MEDIA_RELEASE)
                    and ms.guardian_link_stands(link, student=student, required_scope=ms.AUTHORITY_SCOPE_LESSON_PARTICIPATION)):
                return ({"barn_id": barn, "rider_id": rider["id"], "student_id": student_id, "item_id": item["id"],
                         "version": terms["version"], "item_version": terms["item_version"], "guardian_id": guardian_id,
                         "guardian_link_id": link["id"], "reviewer_id": reviewer}, trainer.get("full_name"))
    except HTTPException:
        pass
    deny()


async def options(db, user, item_id):
    item = await pa._item(db, user, item_id)
    scope, name = await _parties(db, user, item, user["id"])
    return {"reviewer_id": scope["reviewer_id"], "reviewer_name": name, "purpose": PURPOSE, "policy_version": POLICY}


def _consent_id(terms):
    # MongoDB datetimes round to milliseconds and may be returned as naive UTC.
    # The identity commits to the stored terms, so changing a party or checksum
    # in place cannot turn an existing report reference into a different grant.
    expiry = terms["expires_at"]
    if not isinstance(expiry, datetime):
        deny()
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    fields = ("barn_id", "rider_id", "student_id", "item_id", "version", "item_version",
              "guardian_id", "guardian_link_id", "reviewer_id", "report_request_id", "purpose",
              "policy_version", "mime_type", "size", "sha256")
    identity = {key: terms.get(key) for key in fields}
    identity["expires_at"] = expiry.astimezone(timezone.utc).isoformat(timespec="milliseconds")
    return te._digest(identity)


async def grant(db, user, item_id, body):
    keys = {"reviewer_id", "version", "purpose", "policy_version", "accepted", "report_request_id",
            "sha256", "mime_type", "size", "expires_at"}
    if (set(body) != keys or body["accepted"] is not True or body["purpose"] != PURPOSE
            or body["policy_version"] != POLICY or body["mime_type"] != MIME or type(body["version"]) is not int
            or type(body["size"]) is not int or not 0 < body["size"] <= MAX_BYTES
            or not isinstance(body["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", body["sha256"])):
        invalid()
    request_id = te.request_id_of(body["report_request_id"])
    try:
        expiry = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))
        now = datetime.now(timezone.utc)
        if not now < expiry <= now + timedelta(days=30):
            invalid()
    except (ValueError, TypeError, AttributeError, OverflowError):
        invalid()
    item = await pa._item(db, user, item_id)
    scope, _ = await _parties(db, user, item, user["id"])
    if scope["version"] != body["version"] or scope["reviewer_id"] != body["reviewer_id"]:
        deny()
    # Stable for an exact retry. A revoked record can never be replaced by a retry.
    collection = db[COLLECTION]
    await collection.create_index([("barn_id", 1), ("guardian_id", 1), ("report_request_id", 1)], unique=True)
    await collection.create_index("expires_at", expireAfterSeconds=0)
    terms = {**scope, "report_request_id": request_id,
             "mime_type": MIME, "size": body["size"], "sha256": body["sha256"], "purpose": PURPOSE,
             "expires_at": expiry, "policy_version": POLICY}
    consent = _consent_id(terms)
    terms["_id"] = consent
    try:
        await collection.insert_one({**terms, "effective_at": now, "revoked_at": None})
    except DuplicateKeyError:
        pass
    if not await collection.find_one({**terms, **_live()}, {"_id": 1}):
        deny()
    return {"consent_id": consent}


def _consent_key(consent):
    if not isinstance(consent, str) or not re.fullmatch("[0-9a-f]{64}", consent):
        invalid()
    return consent


# What a saved report is compared with its consent on.
_REPORT_TERMS = {"_id": 0, "barn_id": 1, "private_consent_id": 1, "body_hash": 1, "request_id": 1,
                 "rider_id": 1, "item_id": 1, "item_version": 1, "reported_by_user_id": 1}


def _held_by(row, report):
    """Whether this saved report holds the consent: it names it and agrees with it on the body,
    the request, the reporter, the rider and the item text.

    ``bound_body_hash`` alone does not say so. A report binds its consent before its own insert,
    so a failed insert leaves a bound consent that no report holds.
    """
    return bool(report and row.get("bound_body_hash")
                and report.get("private_consent_id") == row["_id"] and report.get("barn_id") == row["barn_id"]
                and report.get("body_hash") == row["bound_body_hash"]
                and report.get("request_id") == row["report_request_id"]
                and report.get("reported_by_user_id") == row["guardian_id"]
                and all(report.get(key) == row[key] for key in ("rider_id", "item_id", "item_version")))


async def _authorized(db, user, consent, *, reviewer=False, report=None):
    query = {"_id": _consent_key(consent), "barn_id": resolve_barn_id(user), **_live()}
    row = await db[COLLECTION].find_one(query, {"content": 0})
    if not row or (user["id"] != row["guardian_id"] and not (reviewer and user["id"] == row["reviewer_id"])):
        deny()
    item = await pa._item(db, user, row["item_id"])
    scope, _ = await _parties(db, user, item, row["guardian_id"], held=row if _held_by(row, report) else None)
    current = await db[COLLECTION].find_one({"_id": consent, **scope, **_live()}, {"content": 0})
    if not current or _consent_id(current) != consent:
        deny()
    return current


def _validate_png(content):
    # Only image-bearing chunks. Reject embedded metadata, animation and trailing bytes.
    offset = 8
    if not content.startswith(b"\x89PNG\r\n\x1a\n"):
        invalid()
    while offset + 12 <= len(content):
        size, kind = struct.unpack_from(">I4s", content, offset)
        start = offset + 4
        offset += 12 + size
        if offset > len(content) or zlib.crc32(content[start:offset - 4]) != int.from_bytes(content[offset - 4:offset], "big"):
            invalid()
        if kind == b"IEND":
            if size or offset != len(content):
                invalid()
            break
        if kind not in {b"IHDR", b"PLTE", b"IDAT", b"tRNS"}:
            invalid()
    else:
        invalid()
    try:
        with Image.open(BytesIO(content), formats=["PNG"]) as img:
            if img.width * img.height > 4_000_000:
                invalid()
            img.verify()
        with Image.open(BytesIO(content), formats=["PNG"]) as img:
            img.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError, struct.error, zlib.error):
        invalid()


async def upload(db, user, consent, request):
    row = await _authorized(db, user, consent)
    if request.headers.get("content-type") != MIME:
        invalid()
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > min(row["size"], MAX_BYTES):
            invalid()
        data.extend(chunk)
    content = bytes(data)
    if len(content) != row["size"] or sha256(content).hexdigest() != row["sha256"]:
        invalid()
    _validate_png(content)
    # Body transfer can take time. Refresh authority before admitting the bytes.
    await _authorized(db, user, consent)
    result = await db[COLLECTION].update_one({"_id": consent, **_live()}, {"$set": {"content": content, "uploaded": True}})
    if not result.matched_count:
        deny()


async def for_report(db, user, item, evidence, request_id):
    if not enabled():
        raise HTTPException(422, "Photos and files cannot be attached yet; describe the practice in the note.")
    if not isinstance(evidence, dict) or set(evidence) != {"consent_id"}:
        invalid()
    consent = _consent_key(evidence["consent_id"])
    # An exact retry of a report that was saved finds that report here. It holds its consent, so
    # an item changed since then does not refuse the retry. Any other report needs a consent
    # granted on the item's current version.
    saved = await db[pa.REPORTS].find_one(
        {"barn_id": item["barn_id"], "request_id": request_id, "private_consent_id": consent,
         "reported_by_user_id": user["id"]}, _REPORT_TERMS)
    row = await _authorized(db, user, consent, report=saved)
    if (row.get("uploaded") is not True or row["report_request_id"] != request_id or row["item_id"] != item["id"]
            or (row["version"] != item["version"] and not _held_by(row, saved))):
        deny()
    return row["_id"]


async def bind_report(db, user, item, consent, request_id, body_hash):
    # Reserve the exact validated report body before its insert. An interrupted
    # insert can be retried with that same body; withdrawal always wins over a retry.
    await for_report(db, user, item, {"consent_id": consent}, request_id)
    result = await db[COLLECTION].update_one(
        {"_id": consent, **_live(), "uploaded": True, "bound_body_hash": {"$in": [None, body_hash]}},
        {"$set": {"bound_body_hash": body_hash}})
    if not result.matched_count:
        deny()


async def report_consent(db, user, report_id):
    report = await db[pa.REPORTS].find_one({"id": report_id, "barn_id": resolve_barn_id(user)}, _REPORT_TERMS)
    if not report or not report.get("private_consent_id"):
        deny()
    row = await _authorized(db, user, report["private_consent_id"], reviewer=True, report=report)
    if not _held_by(row, report):
        deny()
    return row


async def open_file(db, user, report_id):
    row = await report_consent(db, user, report_id)
    saved = await db[COLLECTION].find_one({"_id": row["_id"], **_live(), "uploaded": True}, {"content": 1})
    if not saved or len(saved["content"]) != row["size"] or sha256(saved["content"]).hexdigest() != row["sha256"]:
        deny()
    return bytes(saved["content"])


def _grantor(user):
    return {"barn_id": resolve_barn_id(user), "guardian_id": user["id"]}


async def _withdrawal_scope(db, user):
    scope = _grantor(user)
    if scope["barn_id"] != user.get("home_barn_id"):
        return scope
    # In the authenticated home context the original grantor can also reach
    # consents whose issuing barn they can no longer select. Other selectable
    # barns are managed in their own context. This scope never serves a file.
    selectable = await barns_for(db, user, strict=True)
    other = [entry["barn_id"] for entry in selectable if not entry["home"]]
    return {**scope, "barn_id": {"$type": "string", "$nin": ["", *other]}}


LABEL_CHARS = 60   # item text, in characters (code points), as the screen counts them
NAME_CHARS = 200


def _shortened(text):
    text = " ".join(text.split())
    if len(text) <= LABEL_CHARS:
        return text
    cut = text[:LABEL_CHARS - 1]
    if " " in cut and len(cut.rsplit(" ", 1)[0]) >= LABEL_CHARS - 20:
        cut = cut.rsplit(" ", 1)[0]   # end at a word unless that drops most of the text
    return cut.rstrip(" ,;:.") + "…"


def _name(value):
    # A label the screen would refuse is not sent: the row then keeps only its date.
    name = " ".join(value.split()) if isinstance(value, str) else ""
    return name if 0 < len(name) <= NAME_CHARS else None


async def _labels(db, user, rows):
    """Labels from what the grantor can already see here, and nothing else.

    A consent made in this barn is labelled from its item only while the family
    practice view would show that item: the practice switch is on, the item is
    active, and its rider is one whose practice list the grantor keeps here. The
    consent's reviewer is named only while still a current trainer in this barn
    (the membership check the photo form applies to its reviewer); the rider's own
    profile names their trainer under the same switch. A former barn's consent,
    or any other, keeps only its date.

    A consent a saved report holds (``_held_by``) is labelled with the words that
    report was made against, not with what the item reads now: its photo stays
    open when the item is reworded or archived, and the family practice view shows
    those words with the report. Its item need not be active; the switch and the
    rider rule above still apply.
    """
    here = resolve_barn_id(user)
    wanted = [row for row in rows if row.get("barn_id") == here]
    if not wanted or not training_features.enabled(training_features.PRACTICE):
        return {}
    try:
        seen = await own_lessons.visible_riders(db, user)
    except HTTPException:
        return {}
    riders = {r["id"]: r for r in seen if isinstance(r.get("id"), str) and not await pa.minor_without_guardian(db, user, r)}
    wanted = [row for row in wanted if isinstance(row.get("item_id"), str) and isinstance(row.get("rider_id"), str)]
    item_ids = sorted({row["item_id"] for row in wanted})
    items = {i["id"]: i async for i in db[pa.ITEMS].find({"barn_id": here, "id": {"$in": item_ids}, "status": "active"},
                                                         {"_id": 0, "id": 1, "rider_id": 1, "text": 1})}
    bound = {row["report_request_id"]: row for row in wanted
             if row.get("bound_body_hash") and isinstance(row.get("report_request_id"), str)}
    held = {}
    if bound:
        # Read by request id as well as by consent: the reports' unique index is on barn and request id.
        async for report in db[pa.REPORTS].find(
                {"barn_id": here, "request_id": {"$in": sorted(bound)},
                 "private_consent_id": {"$in": [row["_id"] for row in bound.values()]}},
                {**_REPORT_TERMS, "item_text_at_report": 1}):
            consent = bound[report["request_id"]]
            if _held_by(consent, report):
                held[consent["_id"]] = report
    reviewers, labels = {}, {}
    for row in wanted:
        rider, report = riders.get(row["rider_id"]), held.get(row["_id"])
        if report is not None:
            text, owner = report.get("item_text_at_report"), report["rider_id"]
        else:
            item = items.get(row["item_id"]) or {}
            text, owner = item.get("text"), item.get("rider_id")
        if not rider or owner != rider["id"] or not isinstance(text, str) or not text.strip():
            continue
        label = {"item_text": _shortened(text)}
        if len(riders) > 1:
            label["rider_name"] = _name(rider.get("full_name")) or "Rider"
        reviewer = row.get("reviewer_id")
        if isinstance(reviewer, str) and reviewer not in reviewers:
            try:
                reviewers[reviewer] = (await _photo_member(db, user, reviewer, {"trainer"})).get("full_name")
            except HTTPException:
                reviewers[reviewer] = None
        name = _name(reviewers.get(reviewer))
        if name:
            label["reviewer_name"] = name
        labels[row["_id"]] = label
    return labels


async def outstanding(db, user):
    # This personal withdrawal surface serves no file details. Its labels come only from
    # what the grantor can already see (_labels), never from a former barn.
    query = {**await _withdrawal_scope(db, user), "revoked_at": None, "expires_at": {"$gt": datetime.now(timezone.utc)}}
    fields = {"effective_at": 1, "barn_id": 1, "item_id": 1, "rider_id": 1, "reviewer_id": 1,
              # what _held_by compares a consent with its saved report on
              "bound_body_hash": 1, "report_request_id": 1, "guardian_id": 1, "item_version": 1}
    rows = await db[COLLECTION].find(query, fields).sort([("effective_at", -1), ("_id", 1)]).to_list(None)
    try:
        labels = await _labels(db, user, rows)
    except Exception:  # the list is the grantor's way to withdraw: a label failure must not hide it
        logger.exception("photo consent labels unavailable; listing dates only")
        labels = {}
    return [{"consent_id": row["_id"], "granted_at": row["effective_at"].replace(tzinfo=timezone.utc),
             **labels.get(row["_id"], {}),
             **({"former_barn": True} if row["barn_id"] != resolve_barn_id(user) else {})}
            for row in rows]


async def _withdraw(db, query):
    return await db[COLLECTION].update_one(
        {**query, "revoked_at": None},
        {"$set": {"revoked_at": datetime.now(timezone.utc)}, "$unset": {"content": "", "uploaded": ""}})


async def release_unbound(db, user, item_id, request_id, evidence):
    # Called only for a refused report: the form then starts a new attempt, so this
    # request's own upload has no further use. Only the caller's consent made for
    # this request and item is released, and only while unbound. A report binds its
    # consent before its insert, so a saved report's file is never erased; binding
    # and this conditional withdrawal compete on one row.
    if not (isinstance(evidence, dict) and set(evidence) == {"consent_id"} and isinstance(item_id, str)):
        return
    consent = evidence["consent_id"]
    if not isinstance(consent, str) or not re.fullmatch("[0-9a-f]{64}", consent):
        return
    try:
        te.request_id_of(request_id)  # ids reach the filter only as checked strings
    except HTTPException:
        return
    await _withdraw(db, {**_grantor(user), "_id": consent, "bound_body_hash": None,
                         "report_request_id": request_id, "item_id": item_id})


async def revoke(db, user, consent, *, personal=False):
    scope = await _withdrawal_scope(db, user) if personal else _grantor(user)
    owned = {"_id": consent, **scope}
    result = await _withdraw(db, owned)
    if not result.matched_count and not await db[COLLECTION].find_one(owned, {"_id": 1}):
        deny()
