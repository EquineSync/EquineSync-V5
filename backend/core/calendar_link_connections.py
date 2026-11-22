"""Private calendar credentials. A current supplier acts only in the barn and for the trainer they saved.

Each barn has ten unique Mongo _id slots. Every credential also has a fresh public ID and a revision so
a stale preview cannot act on a replacement or on a new connection that happens to reuse its slot.
"""
from __future__ import annotations

import base64
import calendar
import hashlib
import hmac
import json
import os
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core.barn_members import PERSON_PROJECTION, first_rows, person_is_current, placed_at
from core.barn_scope import BARN_MANAGEMENT_ROLES
from core.calendar_import import IMPORTING_MANAGEMENT
from core.tenancy import resolve_barn_id
from core.training_programs import TRAINER_ROLES

BARN_LIMIT = 10
FETCH_LIMIT = 10
COLLECTION = "calendar_link_connections"
EXPIRY_NOTICES = "calendar_link_expiry_notices"


def _now():
    return datetime.now(timezone.utc)


def _utc(value):
    # Motor's default BSON decoder gives us naive UTC datetimes.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _anniversary(at):
    year = at.year + 1
    return at.replace(year=year, day=min(at.day, calendar.monthrange(year, at.month)[1]))


class ConnectionAccessChanged(HTTPException):
    """Stops the import as a whole. After the schedule transaction aborts, check_revision performs cleanup."""


def _error(status, code, message, kind=HTTPException):
    return kind(status, {"code": "calendar_link_" + code, "message": message})


def _not_found():
    return _error(404, "not_found", "This calendar connection is no longer available.", ConnectionAccessChanged)


def _changed():
    return _error(409, "changed", "This connection changed. Preview the calendar again.", ConnectionAccessChanged)


def _forbidden():
    return _error(403, "forbidden", "You cannot use this calendar connection.", ConnectionAccessChanged)


def _unavailable():
    return _error(503, "unavailable", "Private calendar links are unavailable here. Try again later.")


def _keys():
    active = os.environ.get("CALENDAR_LINK_ACTIVE_KEY_ID", "").strip()
    try:
        encoded = json.loads(os.environ.get("CALENDAR_LINK_KEYRING_JSON", ""))
        if isinstance(encoded, dict) and active and active in encoded:
            keys = {kid: base64.b64decode(key, validate=True) for kid, key in encoded.items()}
            if all(isinstance(kid, str) and kid and len(key) == 32 for kid, key in keys.items()):
                return active, keys
    except (ValueError, TypeError):
        pass
    raise _unavailable()


def receipt_key_bytes():
    """An independent receipt-signing key, derived only from the active calendar key."""
    active, keys = _keys()
    return hmac.digest(keys[active], b"equinesync:calendar-link:receipt:v1\x00" + active.encode(), hashlib.sha256)


def _aad(row, kid):
    return json.dumps(["equinesync:private-calendar-link:v1", kid, row["id"], row["revision"], row["barn_id"],
                       row["supplier_user_id"], row["trainer_user_id"]], separators=(",", ":")).encode()


def _seal(row, url, active, keys):
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(keys[active]).encrypt(nonce, url.encode("utf-8"), _aad(row, active))
    return {"key_id": active, "nonce": nonce, "ciphertext": sealed}


def _open(row, keys):
    try:
        envelope = row["envelope"]
        kid = envelope["key_id"]
        plain = AESGCM(keys[kid]).decrypt(envelope["nonce"], envelope["ciphertext"], _aad(row, kid))
        return plain.decode("utf-8")
    except (InvalidTag, KeyError, ValueError, TypeError):
        pass
    raise _error(409, "unreadable", "This private link cannot be read here. Replace or disconnect it.")


def _validate(url):
    from core.calendar_link_fetch import CalendarFetchError, validate_link
    try:
        validate_link(url)
        return
    except CalendarFetchError:
        pass
    raise _error(422, "invalid", "Enter a valid private HTTPS calendar link.")


@dataclass(frozen=True)
class FetchLease:
    connection_id: str
    revision: str
    barn_id: str
    trainer_user_id: str
    url: str = field(repr=False)


def _slots(barn_id):
    return [f"{barn_id}:{n}" for n in range(BARN_LIMIT)]


def _scope(barn_id):
    return {"barn_id": barn_id, "_id": {"$in": _slots(barn_id)}}


def _version(row):
    return {"_id": row["_id"], "id": row["id"], "revision": row["revision"]}


async def _people(db, barn_id, ids, session=None):
    """Same current-account and first active membership rules as barn_members, inside a row's transaction too."""
    people = {}
    guests = {}
    ids = sorted({uid for uid in ids if isinstance(uid, str) and uid})
    rows = await db.users.find({"id": {"$in": ids}}, {**PERSON_PROJECTION, "full_name": 1},
                               session=session).sort("_id", 1).to_list(None)
    seen = set()
    for row in rows:
        uid = row["id"]
        if uid in seen:
            continue
        seen.add(uid)
        if not person_is_current(row):
            continue
        if resolve_barn_id(row) == barn_id:
            people[uid] = row
        else:
            guests[uid] = row
    if guests:
        for uid, membership in (await first_rows(db, barn_id, guests, session=session)).items():
            if membership.get("role"):
                people[uid] = {**guests[uid], "role": membership["role"]}
    return people


def _can_supply(role, supplier, target):
    return role in IMPORTING_MANAGEMENT or (role == "trainer" and supplier == target)


def _valid(row, people):
    supplier, target = row["supplier_user_id"], row["trainer_user_id"]
    return (_can_supply(people.get(supplier, {}).get("role"), supplier, target)
            and people.get(target, {}).get("role") in TRAINER_ROLES)


def _visible(row, actor, people):
    return (actor in (row["supplier_user_id"], row["trainer_user_id"])
            or people.get(actor, {}).get("role") in BARN_MANAGEMENT_ROLES)


def _summary(row, actor, people):
    return {"id": row["id"], "trainer_user_id": row["trainer_user_id"], "supplier_user_id": row["supplier_user_id"],
            "supplier_name": people[row["supplier_user_id"]].get("full_name") or "Barn member", "label": "Private calendar",
            "status": row["status"], "last_fetched_at": row.get("last_fetched_at"),
            "can_use": actor == row["supplier_user_id"], "can_disconnect": True}


async def _current(db, user, cid, *, supplier_only=False, revision=None, session=None):
    if not isinstance(cid, str) or not cid:
        raise _not_found()
    barn = resolve_barn_id(user)
    actor = user.get("id")
    row = await db[COLLECTION].find_one({**_scope(barn), "id": cid}, session=session)
    if not row:
        raise _not_found()
    people = await _people(db, barn, [actor, row["supplier_user_id"], row["trainer_user_id"]], session)
    if not _valid(row, people):
        # A deletion in a refused transaction would roll back; the route checks again after the abort.
        if session is None:
            await db[COLLECTION].delete_one(_version(row))
        raise _not_found()
    now = _now()
    if _utc(row["expires_at"]) <= now:
        if session is None and not await _expire_one(db, row, now):
            # A completed use moved this deadline, or another operation removed the connection.
            return await _current(db, user, cid, supplier_only=supplier_only, revision=revision)
        raise _not_found()
    if not _visible(row, actor, people):
        raise _not_found()
    if supplier_only and row["supplier_user_id"] != actor:
        raise _forbidden()
    if revision is not None and row["revision"] != revision:
        raise _changed()
    return row, people


async def _barn_rows(db, barn_id):
    # Account for every occupied slot when pruning, including connections the caller cannot see.
    return await db[COLLECTION].find(_scope(barn_id), {"envelope": 0, "fetches": 0}).sort("_id", 1).to_list(BARN_LIMIT)


async def list_connections(db, user):
    barn = resolve_barn_id(user)
    actor = user.get("id")
    rows = await _barn_rows(db, barn)
    people = await _people(db, barn, [actor, *(r[k] for r in rows for k in ("supplier_user_id", "trainer_user_id"))])
    visible = []
    for row in rows:
        if not _valid(row, people):
            await db[COLLECTION].delete_one(_version(row))
        elif _utc(row["expires_at"]) <= _now():
            await _expire_one(db, row, _now())
        elif _visible(row, actor, people):
            visible.append(_summary(row, actor, people))
    if people.get(actor, {}).get("role") not in BARN_MANAGEMENT_ROLES | {"trainer"}:
        raise _forbidden()
    return visible


async def create_connection(db, user, trainer_user_id, url):
    barn = resolve_barn_id(user)
    supplier = user.get("id")
    people = await _people(db, barn, [supplier, trainer_user_id])
    role = people.get(supplier, {}).get("role")
    target = supplier if role == "trainer" and trainer_user_id in (None, "") else trainer_user_id
    if not _can_supply(role, supplier, target):
        raise _forbidden()
    if not isinstance(target, str) or people.get(target, {}).get("role") not in TRAINER_ROLES:
        raise _error(422, "invalid_target", "Choose a current trainer in this barn.")
    _validate(url)
    saved = _now()
    row = {"created_at": saved, "expires_at": _anniversary(saved), "id": secrets.token_hex(16), "revision": secrets.token_hex(16), "barn_id": barn, "trainer_user_id": target,
           "supplier_user_id": supplier, "status": "saved", "last_fetched_at": None, "fetches": []}
    row["envelope"] = _seal(row, url, *_keys())
    # A unique _id is the reservation itself. Deleting a credential releases its slot atomically.
    for attempt in range(2):
        for slot in _slots(barn):
            try:
                await db[COLLECTION].insert_one({**row, "_id": slot})
                return _summary(row, supplier, people)
            except DuplicateKeyError:
                continue
        if attempt == 0:
            await list_connections(db, user)  # release slots whose owners are no longer eligible
    raise _error(429, "barn_limit", "This barn has ten calendar connections. Disconnect one and try again later.")


async def replace_connection(db, user, connection_id, url):
    row, people = await _current(db, user, connection_id, supplier_only=True)
    _validate(url)
    update = {"revision": secrets.token_hex(16), "status": "saved", "last_fetched_at": None}
    updated = {**row, **update}
    update["envelope"] = _seal(updated, url, *_keys())
    result = await db[COLLECTION].update_one(_version(row), {"$set": update})
    if not result.matched_count:
        raise _changed()
    return _summary(updated, user["id"], people)


async def disconnect(db, user, connection_id):
    row, _ = await _current(db, user, connection_id)
    # Disconnect the connection even if its supplier replaced the secret during this request.
    await db[COLLECTION].delete_one({"_id": row["_id"], "id": row["id"]})


async def start_fetch(db, user, connection_id, *, expected_revision=None):
    row, _ = await _current(db, user, connection_id, supplier_only=True, revision=expected_revision)
    _, keys = _keys()
    url = _open(row, keys)
    # Use Mongo's clock and the same rolling-window expression in the predicate and update. Competing
    # starts serialize on this document. Each completed, failed or abandoned network attempt consumes a slot.
    recent = {"$filter": {"input": "$fetches", "as": "at",
                          "cond": {"$gt": ["$$at", {"$subtract": ["$$NOW", 3_600_000]}]}}}
    query = {**_version(row), "$expr": {"$lt": [{"$size": recent}, FETCH_LIMIT]}}
    result = await db[COLLECTION].update_one(query, [{"$set": {"fetches": {"$concatArrays": [recent, ["$$NOW"]]}}}])
    if not result.matched_count:
        await check_revision(db, user, connection_id, row["revision"])
        raise _error(429, "fetch_limit", "Ten fetches were started in the past hour. Try again later.")
    return FetchLease(row["id"], row["revision"], row["barn_id"], row["trainer_user_id"], url)


async def finish_fetch(db, user, lease, *, success):
    row, _ = await _current(db, user, lease.connection_id, supplier_only=True, revision=lease.revision)
    update = {"$set": {"status": "ready" if success else "unavailable"}}
    if success:
        update["$currentDate"] = {"last_fetched_at": True}
    result = await db[COLLECTION].update_one(_version(row), update)
    if not result.matched_count:
        raise _changed()


async def check_revision(db, user, connection_id, revision):
    await _current(db, user, connection_id, supplier_only=True, revision=revision)


async def guard_write(db, user, connection_id, revision, *, session):
    """Run within the lesson/training write transaction. A snapshot read alone cannot serialize revocation."""
    if session is None or not session.in_transaction:
        raise RuntimeError("The calendar write guard requires the schedule row transaction.")
    row, people = await _current(db, user, connection_id, supplier_only=True, revision=revision, session=session)
    # Take actual write locks. Role changes/deletions write the same users/membership documents. Mongo
    # retries a caller on conflict, re-reading its current authority before a schedule row can commit.
    # Include inactive facility rows: reactivating an earlier row can change the first effective role.
    touch = {"$set": {"_calendar_link_write_guard": secrets.token_hex(12)}}
    guarded = await db[COLLECTION].update_one(_version(row), touch, session=session)
    if not guarded.matched_count:
        raise _changed()
    ids = sorted({row["supplier_user_id"], row["trainer_user_id"]})
    await _lock_authority(db.users, {"id": {"$in": ids}}, touch, session)
    guests = [uid for uid in ids if resolve_barn_id(people[uid]) != row["barn_id"]]
    if guests:
        await _lock_authority(db.account_memberships, {"user_id": {"$in": guests}, "account_type": "facility",
                                                       **placed_at(row["barn_id"])}, touch, session)


async def _lock_authority(collection, query, touch, session):
    # Mongo holds a write lock through transaction end. Remove the temporary marker in the same transaction
    # so ordinary account and membership records never reveal a calendar import.
    await collection.update_many(query, touch, session=session)
    await collection.update_many({**query, **touch["$set"]}, {"$unset": {"_calendar_link_write_guard": ""}},
                                 session=session)


async def rotate_envelopes(db):
    """Operator maintenance. Keep old keys until all unreadable/superseded rows and backup recovery are checked."""
    active, keys = _keys()
    counts = {"rotated": 0, "unreadable": 0, "superseded": 0}
    async for row in db[COLLECTION].find({"envelope.key_id": {"$ne": active}}):
        people = await _people(db, row["barn_id"], [row["supplier_user_id"], row["trainer_user_id"]])
        if not _valid(row, people):
            await db[COLLECTION].delete_one(_version(row))
            continue
        try:
            url = _open(row, keys)
        except HTTPException:
            counts["unreadable"] += 1
            continue
        sealed = _seal(row, url, active, keys)
        result = await db[COLLECTION].update_one({**_version(row), "envelope": row["envelope"]},
                                                 {"$set": {"envelope": sealed}})
        counts["rotated" if result.matched_count else "superseded"] += 1
    return counts


async def mark_used(db, user, lease):
    """Only a completed preview or confirmed import extends the twelve-calendar-month deadline."""
    row, _ = await _current(db, user, lease.connection_id, supplier_only=True, revision=lease.revision)
    used = _now()
    updated = await db[COLLECTION].update_one({**_version(row), "expires_at": {"$gt": used}},
                                               {"$max": {"last_used_at": used, "expires_at": _anniversary(used)}})
    if not updated.matched_count:
        await check_revision(db, user, lease.connection_id, lease.revision)
        raise _changed()


async def prepare_expiry(db):
    await db[COLLECTION].create_index("expires_at", name="calendar_links_due")
    await db[EXPIRY_NOTICES].create_index("created_at", name="calendar_link_notices_owed")


async def _expire_one(db, row, now):
    """Make the credential disappear even when the in-app notice writer is unavailable."""
    from pymongo.read_concern import ReadConcern
    from pymongo.write_concern import WriteConcern

    async def expire(session):
        removed = await db[COLLECTION].delete_one({**_version(row), "expires_at": {"$lte": now}}, session=session)
        if not removed.deleted_count:
            return False
        # The public id is never reused. No envelope, feed location, title or event survives in the work item.
        await db[EXPIRY_NOTICES].insert_one({"_id": row["id"], "supplier_user_id": row["supplier_user_id"],
                                            "barn_id": row["barn_id"], "created_at": now}, session=session)
        return True

    async with await db.client.start_session() as session:
        return await session.with_transaction(expire, read_concern=ReadConcern("snapshot"),
                                              write_concern=WriteConcern("majority"), max_commit_time_ms=10000)


async def _deliver_expiry(db, owed):
    from core import in_app_notices
    notice_id = "calendar-link-expired:" + owed["_id"]
    at = _utc(owed["created_at"]).isoformat()
    notice = {"id": notice_id, "user_id": owed["supplier_user_id"], "barn_id": owed["barn_id"],
              "event_id": notice_id, "event_type": "calendar_link.expired", "category": "account",
              "title": "Unused calendar link removed",
              "summary": "Your private calendar link was removed after 12 months without use. You can add it again.",
              "read_at": None, "occurred_at": at, "created_at": at}
    written = await in_app_notices.update_one(db, {"_id": notice_id}, {"$setOnInsert": notice}, upsert=True)
    # A definitive minor-notice policy hold is audited by the shared writer. Do not claim a delivery.
    outcome = "held" if in_app_notices.outcome(written) == in_app_notices.HELD else "notified"
    cleared = await db[EXPIRY_NOTICES].delete_one({"_id": owed["_id"]})
    return outcome if cleared.deleted_count else None


async def sweep_expired(db, *, now=None):
    """One daily pass. A single failed row or unavailable notice leaves work for the next pass."""
    from core import calendar_import, training_features
    counts = {"expired": 0, "notified": 0, "held": 0, "errors": 0}
    if not (calendar_import.enabled() and training_features.enabled(training_features.CALENDAR_PRIVATE_LINKS)):
        return counts
    if now is not None and now.tzinfo is None:
        raise ValueError("Expiry sweep time must include its timezone.")
    now = _utc(now or _now())
    fields = {"id": 1, "revision": 1, "supplier_user_id": 1, "barn_id": 1}
    async for row in db[COLLECTION].find({"expires_at": {"$lte": now}}, fields).sort("expires_at", 1).batch_size(100):
        try:
            if await _expire_one(db, row, now):
                counts["expired"] += 1
        except Exception:
            counts["errors"] += 1
    async for owed in db[EXPIRY_NOTICES].find({}).sort("created_at", 1).batch_size(100):
        try:
            outcome = await _deliver_expiry(db, owed)
            if outcome:
                counts[outcome] += 1
        except Exception:
            counts["errors"] += 1
    return counts
