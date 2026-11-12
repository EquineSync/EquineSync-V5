"""Build-Next-3A account membership foundation.

This module introduces the future `account_memberships` shape without changing
auth, route guards, invite acceptance, owner projection, or billing behavior.
Current `users.barn_id` / `users.role` remain the launch compatibility mirrors;
the backfill below creates one mirror membership row per user so later phases
can migrate surface-by-surface.
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional

from core.tenancy import PRIMARY_BARN_ID, resolve_barn_id


MEMBERSHIP_COLLECTION = "account_memberships"

ACCOUNT_TYPE_FACILITY = "facility"
ACCOUNT_TYPE_INDIVIDUAL_OWNER = "individual_owner"
ACCOUNT_TYPES = {ACCOUNT_TYPE_FACILITY, ACCOUNT_TYPE_INDIVIDUAL_OWNER}

SOURCE_USERS_MIRROR = "users_mirror"
SOURCE_INVITE = "invite"

MEMBERSHIP_STATUS_ACTIVE = "active"
MEMBERSHIP_STATUS_PENDING_REVIEW = "pending_review"
MEMBERSHIP_STATUS_SUSPENDED = "suspended"
MEMBERSHIP_STATUS_REJECTED = "rejected"
# FF-04-R009: a deleted or disabled account has ended. Its history keeps the
# attribution; the membership no longer implies any current right.
MEMBERSHIP_STATUS_ENDED = "ended"
ENDED_ACCOUNT_STATUSES = frozenset({"deleted", "disabled"})
# Just the user fields principal_is_current reads; no contact details.
PRINCIPAL_STATUS_PROJECTION = {"_id": 0, "id": 1, "account_status": 1, "status": 1, "role_status": 1, "disabled": 1}

RELATIONSHIP_BY_ROLE = {
    "admin": "manager",
    "barn_manager": "manager",
    "barn_owner": "manager",
    "horse_owner": "owner",
    "parent": "parent",
    "rider": "lesson_participant",
    "trainer": "trainer",
    "groom": "staff",
    "working_student": "staff",
    "service_provider": "vendor",
    "veterinarian": "vendor",
    "farrier": "vendor",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def generated_individual_owner_account_id() -> str:
    """Return a generated standalone owner account id.

    Founder decision: individual-owner account ids should not be raw `user_id`
    values. The free one-horse owner account can therefore become billable or
    join facility memberships later without blurring identity and account
    boundaries.
    """
    return f"acct_owner_{uuid.uuid4().hex[:20]}"


def _stable_hash(value: str, *, prefix: str) -> str:
    return f"{prefix}_{hashlib.sha256(value.encode('utf-8')).hexdigest()[:24]}"


def compatibility_key_for_user(user: Dict[str, Any]) -> str:
    user_id = (user or {}).get("id")
    if not user_id:
        raise ValueError("user.id is required for a compatibility membership")
    return f"{SOURCE_USERS_MIRROR}:{user_id}"


def membership_id_for_key(key: str) -> str:
    return _stable_hash(key, prefix="am")


def _clean_role(user: Dict[str, Any]) -> str:
    return ((user or {}).get("role") or "horse_owner").strip().lower()


def relationship_type_for_role(role: str) -> str:
    return RELATIONSHIP_BY_ROLE.get((role or "").strip().lower(), "member")


def _status_text(user: Dict[str, Any], field: str) -> str:
    return str((user or {}).get(field) or "").strip().lower()


def membership_status_for_user(user: Dict[str, Any]) -> str:
    # The same account and legacy `status` values the access recovery
    # modules already refuse (deleted/disabled/suspended).
    statuses = {_status_text(user, "account_status"), _status_text(user, "status")}
    if (user or {}).get("disabled") or statuses & ENDED_ACCOUNT_STATUSES:
        return MEMBERSHIP_STATUS_ENDED
    if "suspended" in statuses:
        return MEMBERSHIP_STATUS_SUSPENDED
    role_status = _status_text(user, "role_status")
    if role_status == "pending_review":
        return MEMBERSHIP_STATUS_PENDING_REVIEW
    if role_status == "rejected":
        return MEMBERSHIP_STATUS_REJECTED
    return MEMBERSHIP_STATUS_ACTIVE


def principal_is_current(user: Optional[Dict[str, Any]]) -> bool:
    """Whether this user row may receive access-dependent effects right now.

    One rule for every consumer: an ended, suspended, pending or rejected
    principal is not current. A missing status is the legacy active default.
    """
    return bool((user or {}).get("id")) and membership_status_for_user(user) == MEMBERSHIP_STATUS_ACTIVE


async def without_terminated_principals(db, user_ids: Iterable[Any]) -> list:
    """The given ids, in order, less any whose user row says not current.

    Only a known terminated, suspended, pending or rejected account is
    dropped. An id with no user row is left to the caller's existing rules.
    """
    wanted = [uid for uid in dict.fromkeys(user_ids or []) if uid]
    if not wanted:
        return []
    rows = await db.users.find({"id": {"$in": wanted}}, PRINCIPAL_STATUS_PROJECTION).to_list(len(wanted))
    terminated = {row.get("id") for row in rows if not principal_is_current(row)}
    return [uid for uid in wanted if uid not in terminated]


def compatibility_membership_from_user(
    user: Dict[str, Any], *, generated_at: Optional[str] = None
) -> Dict[str, Any]:
    """Project the current single-context user mirror into a membership row.

    This is not the final multi-role model. It intentionally reflects today's
    `users.barn_id` / `users.role` pair into one stable row keyed by user id.
    Later phases can add explicit facility/horse/program memberships without
    breaking the launch compatibility fields.
    """
    generated_at = generated_at or now_iso()
    key = compatibility_key_for_user(user)
    role = _clean_role(user)
    barn_id = resolve_barn_id(user)
    role_status = ((user or {}).get("role_status") or "active").strip().lower()
    # FD-2026-10-02-44: a signup that has not created or joined a barn lives in
    # a private workspace. That is a personal account, not a facility, and it
    # has no barn (F-30-4: the mirror used to call every row a facility).
    private = (user or {}).get("workspace") == "private"
    return {
        "id": membership_id_for_key(key),
        "compatibility_key": key,
        "source": SOURCE_USERS_MIRROR,
        "account_id": barn_id,
        "account_type": ACCOUNT_TYPE_INDIVIDUAL_OWNER if private else ACCOUNT_TYPE_FACILITY,
        "barn_id": None if private else barn_id,
        "user_id": user["id"],
        "role": role,
        "role_status": role_status,
        "membership_status": membership_status_for_user(user),
        "relationship_type": relationship_type_for_role(role),
        "is_primary": True,
        "mirror_user_barn_id": barn_id,
        "mirror_user_role": role,
        "updated_at": generated_at,
    }


def invite_membership_from_user(
    user: Dict[str, Any],
    *,
    invite: Dict[str, Any],
    barn_id: str,
    generated_at: Optional[str] = None,
    is_primary: bool = False,
) -> Dict[str, Any]:
    """Project an accepted invite into an explicit facility membership.

    BN4 keeps `users.barn_id` / `users.role` as compatibility mirrors through
    launch. Accepted invites therefore attach an additional membership row
    instead of overwriting an existing user's current role or barn.
    """
    generated_at = generated_at or now_iso()
    role = (invite.get("role") or "horse_owner").strip().lower()
    key = f"{SOURCE_INVITE}:{barn_id}:{user['id']}:{role}"
    return {
        "id": membership_id_for_key(key),
        "compatibility_key": key,
        "source": SOURCE_INVITE,
        "account_id": barn_id,
        "account_type": ACCOUNT_TYPE_FACILITY,
        "barn_id": barn_id,
        "user_id": user["id"],
        "role": role,
        "role_status": "active",
        "membership_status": MEMBERSHIP_STATUS_ACTIVE,
        "relationship_type": relationship_type_for_role(role),
        "is_primary": bool(is_primary),
        "invite_id": invite.get("id"),
        "invited_by_id": invite.get("invited_by_id"),
        "updated_at": generated_at,
    }


async def upsert_invite_membership(
    db,
    user: Dict[str, Any],
    *,
    invite: Dict[str, Any],
    barn_id: str,
    is_primary: bool = False,
    generated_at: Optional[str] = None,
    session=None,
) -> Dict[str, Any]:
    """Create or refresh the accepted-invite membership row idempotently."""
    attempt = _principal_attempt(db, session, memberships=True) if session is not None else None
    coll = _membership_collection(db, attempt)
    if attempt is not None:
        await _witness_principal(attempt, user.get("id"))
    generated_at = generated_at or now_iso()
    doc = invite_membership_from_user(
        user,
        invite=invite,
        barn_id=barn_id,
        generated_at=generated_at,
        is_primary=is_primary,
    )
    # Match on what the row is (this user, this barn, this role, from an
    # invite), not on the derived key: a row whose key still embeds an older
    # account id (F-30-11, the row repaired under F-25-2) must be refreshed,
    # not duplicated beside itself. The row keeps the id it was created with.
    match = {"source": SOURCE_INVITE, "user_id": user["id"], "barn_id": barn_id, "role": doc["role"]}
    write_match = match
    if attempt is not None:
        # Legacy role keys can coexist with repaired compatibility keys. An
        # ambiguous semantic match is not a canonical row in participant mode.
        existing = await db[MEMBERSHIP_COLLECTION].find(
            match, {"_id": 1, "id": 1}, session=session,
        ).limit(2).to_list(length=2)
        _principal_check(attempt)
        if len(existing) > 1 or (existing and existing[0].get("_id") is None):
            raise PrincipalStorageUnavailable("membership_identity_ambiguous")
        if existing:
            write_match = {**match, "_id": existing[0]["_id"]}
    write_result = await coll.update_one(
        write_match,
        {
            "$set": {k: v for k, v in doc.items() if k != "id"},
            "$setOnInsert": {"id": doc["id"], "created_at": generated_at},
            # An invite accepted again reactivates a row that ended (an owner
            # whose last horse left, core.horse_moves; a staff member a barn
            # ended, core.barn_staff_end); the old ending goes.
            "$unset": {"ended_at": "", "ended_reason": "", "ended_by_move_id": "", "ended_by": ""},
        },
        upsert=True,
    )
    if attempt is None:
        return doc  # Preserve legacy response and failure behavior until opt-in.
    if (write_result.matched_count != 1
            and getattr(write_result, "upserted_id", None) is None):
        raise PrincipalStorageUnavailable("membership_write_unconfirmed")
    stored = await coll.find_one(write_match, {"_id": 0, "id": 1})
    if not stored or not isinstance(stored.get("id"), str) or not stored["id"]:
        raise PrincipalStorageUnavailable("membership_identity_unavailable")
    # Migrated/adopted rows retain their real identity, not the newly computed ID.
    return {**doc, "id": stored["id"]}


async def ensure_account_membership_indexes(db) -> None:
    coll = db[MEMBERSHIP_COLLECTION]
    await coll.create_index("id", unique=True, name="am_id_unique")
    await coll.create_index(
        [("user_id", 1), ("membership_status", 1)],
        name="am_user_status",
    )
    await coll.create_index(
        [("account_id", 1), ("membership_status", 1)],
        name="am_account_status",
    )
    await coll.create_index(
        [("barn_id", 1), ("role", 1), ("membership_status", 1)],
        name="am_barn_role_status",
    )
    await coll.create_index(
        "compatibility_key",
        unique=True,
        sparse=True,
        name="am_compatibility_key_unique",
    )


async def backfill_account_memberships_from_users(
    db, *, users: Optional[Iterable[Dict[str, Any]]] = None, generated_at: Optional[str] = None,
    session=None,
) -> Dict[str, int]:
    """Idempotently mirror existing users into `account_memberships`.

    Returns counts for observability. This backfill is additive and does not
    mutate users, barns, auth tokens, invites, billing rows, owner projections,
    or any product document.
    """
    attempt = _principal_attempt(db, session, memberships=True) if session is not None else None
    coll = _membership_collection(db, attempt)
    generated_at = generated_at or now_iso()
    if users is None:
        users = (db.users.find({}, {"_id": 0, "id": 1}, session=session)
                 if attempt is not None else
                 db.users.find({}, {"_id": 0, "password_hash": 0}))

    scanned = 0
    upserted = 0
    adopted = 0
    twins = 0
    modified = 0
    skipped = 0

    async def _aiter(source):
        if hasattr(source, "__aiter__"):
            async for item in source:
                yield item
        else:
            for item in source:
                yield item

    async for user in _aiter(users):
        if not user.get("id"):
            skipped += 1
            continue
        if attempt is not None:
            # Never write a stale caller snapshot into the mirror in participant mode.
            user = await _witness_principal(attempt, user["id"])
        scanned += 1
        doc = compatibility_membership_from_user(user, generated_at=generated_at)
        # F-30-4b: an accepted invite writes its own primary membership for a
        # new account, and the mirror then wrote a second primary row for the
        # same person in the same barn. One primary per person per account:
        # the explicit invite row keeps it, the mirror yields.
        # F-30-10: match the invite row on its barn as well as its account. The
        # one production case (repaired under F-25-2) has `barn_id` corrected
        # and `account_id` still naming the old shared barn, so matching on
        # `account_id` alone missed it and both rows stayed primary.
        if await coll.find_one(
            {"user_id": user["id"], "source": SOURCE_INVITE, "is_primary": True,
             "$or": [{"account_id": doc["account_id"]}, {"barn_id": doc["account_id"]}]},
            {"_id": 0, "id": 1},
        ):
            doc["is_primary"] = False
        created_at = user.get("created_at") or generated_at
        # Keep startup truly idempotent: only write when the projected mirror
        # fields have changed, instead of bumping `updated_at` on every boot.
        change_filter = {
            "compatibility_key": doc["compatibility_key"],
            "$or": [
                {"source": {"$ne": doc["source"]}},
                {"account_id": {"$ne": doc["account_id"]}},
                {"account_type": {"$ne": doc["account_type"]}},
                {"barn_id": {"$ne": doc["barn_id"]}},
                {"user_id": {"$ne": doc["user_id"]}},
                {"role": {"$ne": doc["role"]}},
                {"role_status": {"$ne": doc["role_status"]}},
                {"membership_status": {"$ne": doc["membership_status"]}},
                {"relationship_type": {"$ne": doc["relationship_type"]}},
                {"is_primary": {"$ne": doc["is_primary"]}},
                {"mirror_user_barn_id": {"$ne": doc["mirror_user_barn_id"]}},
                {"mirror_user_role": {"$ne": doc["mirror_user_role"]}},
            ],
        }
        # F-35-5: a seed script used to write this user's mirror row under its
        # own id with no compatibility key (`standalone_owner_membership_from_user`),
        # and the rebuild inserted the keyed row beside it: two primary mirror
        # rows for one account. Adopt the keyless row instead, keeping its id.
        # When both already exist, count the twin and leave it: removing a row
        # is an operator write under SR-05, never a startup side effect.
        twin = await coll.find_one(
            {"source": SOURCE_USERS_MIRROR, "user_id": user["id"], "compatibility_key": {"$exists": False}},
            {"_id": 0, "id": 1},
        )
        if twin:
            keyed = await coll.find_one(
                {"compatibility_key": doc["compatibility_key"]}, {"_id": 0, "id": 1},
            )
            if keyed:
                twins += 1
            else:
                await coll.update_one(
                    {"id": twin["id"]}, {"$set": {k: v for k, v in doc.items() if k != "id"}},
                )
                adopted += 1
                continue

        # A row keeps the id it was created with (as invite rows do, F-30-11):
        # the key is the identity, the id a stable reference.
        res = await coll.update_one(
            change_filter,
            {"$set": {k: v for k, v in doc.items() if k != "id"}},
        )
        if getattr(res, "matched_count", 0):
            modified += getattr(res, "modified_count", 0)
            continue

        res = await coll.update_one(
            {"compatibility_key": doc["compatibility_key"]},
            {"$setOnInsert": {**doc, "created_at": created_at}},
            upsert=True,
        )
        if getattr(res, "upserted_id", None) is not None:
            upserted += 1

    return {
        "scanned": scanned,
        "upserted": upserted,
        "modified": modified,
        "skipped": skipped,
        "adopted": adopted,
        "twins": twins,
    }


# Dormant canonical principal/storage APIs. No startup or request path installs
# the users index or fills this binding. A future reviewed binding must certify
# identity shape/non-reassignment, installed index/collation, driver semantics
# and ALL membership participants; a request boolean is never such evidence.
from copy import deepcopy as _principal_copy
from dataclasses import dataclass as _principal_dataclass
from types import MappingProxyType as _PrincipalMap

PRINCIPAL_STORAGE_VERSION = "principal-storage:dormant-v1"
_PRINCIPAL_GUARD = "_care_authority_guard_rev"
_PRINCIPAL_USER_FIELDS = (
    "role", "barn_id", "disabled", "status", "account_status", "role_status",
    "signup_source", "workspace", "created_at",
)


class PrincipalStorageUnavailable(RuntimeError):
    """Unbound readiness or failed transaction: caller must abort, never allow."""


@_principal_dataclass(frozen=True)
class _PrincipalReadiness:
    database: object
    version: str
    identity_evidence: str
    users_index_evidence: str
    driver_evidence: str
    membership_index_evidence: str = ""
    membership_participants_evidence: str = ""


_PRINCIPAL_BINDINGS = _PrincipalMap({})


@_principal_dataclass(frozen=True)
class _PrincipalAttempt:
    db: object
    client: object
    session: object
    transaction_id: int
    binding: object
    memberships: bool


def principal_identity_index_spec():
    """Declaration only: shape validation and installation are separate gates."""
    return {"key": [("id", 1)], "name": "users_id_unique", "unique": True,
            "sparse": False}


async def ensure_principal_identity_index(db):
    """Explicit operator-only installation entry point; never called on import.

    Call only after separately admitted duplicate/ID/collation readiness checks.
    This function does not certify readiness or change the dormant binding.
    """
    spec = principal_identity_index_spec()
    return await db.users.create_index(spec.pop("key"), **spec)


PRINCIPAL_READINESS_ENV = "IDENTITY_PRINCIPAL_READINESS"


async def bind_principal_readiness(db, *, environ=None):
    """Startup only, behind IDENTITY_PRINCIPAL_READINESS=1. Returns the reason
    readiness stayed unbound, or None once bound.

    Binds users-row principal readiness for this database after verifying the
    installed users.id unique index (it never installs it) and a replica set
    (transactions). Membership participation stays unbound: its writers are
    not all certified, so membership-mode attempts still refuse.
    """
    global _PRINCIPAL_BINDINGS
    import os

    if (os.environ if environ is None else environ).get(PRINCIPAL_READINESS_ENV) != "1":
        return "switch_off"
    spec = principal_identity_index_spec()
    index = (await db.users.index_information()).get(spec["name"])
    if (not index or [tuple(part) for part in index.get("key", [])] != spec["key"]
            or index.get("unique") is not True or index.get("sparse")
            or any(index.get(option) for option in ("partialFilterExpression", "collation"))):
        return "users_id_unique_index_missing"
    hello = await db.command("hello")
    replica_set = hello.get("setName")
    if not isinstance(replica_set, str) or not replica_set:
        return "transactions_unavailable"
    _PRINCIPAL_BINDINGS = _PrincipalMap({PRINCIPAL_STORAGE_VERSION: _PrincipalReadiness(
        db, PRINCIPAL_STORAGE_VERSION,
        identity_evidence="users.id is a stable generated key, never reassigned",
        users_index_evidence=f"{spec['name']} installed: unique, non-sparse, no partial filter or collation",
        driver_evidence=f"replica set {replica_set}: native multi-document transactions",
    )})
    return None


def _principal_transaction(db, session):
    from bson.int64 import Int64

    client = getattr(db, "client", None)
    if (session is None or client is None or getattr(session, "client", None) is not client
            or getattr(session, "in_transaction", None) is not True):
        raise PrincipalStorageUnavailable("principal_session_mismatch")
    native = getattr(session, "delegate", session)
    number = getattr(getattr(native, "_server_session", None), "transaction_id", None)
    if (type(number) is not int and type(number) is not Int64) or number < 0:
        raise PrincipalStorageUnavailable("principal_driver_unbound")
    return int(number)


def _principal_attempt(db, session, *, memberships=False):
    binding = _PRINCIPAL_BINDINGS.get(PRINCIPAL_STORAGE_VERSION)
    if (type(binding) is not _PrincipalReadiness or binding.database is not db
            or binding.version != PRINCIPAL_STORAGE_VERSION
            or not all(isinstance(v, str) and v for v in (
                binding.identity_evidence, binding.users_index_evidence, binding.driver_evidence))
            or (memberships and not all(isinstance(v, str) and v for v in (
                binding.membership_index_evidence, binding.membership_participants_evidence)))):
        raise PrincipalStorageUnavailable("principal_readiness_unbound")
    return _PrincipalAttempt(db, db.client, session, _principal_transaction(db, session),
                             binding, memberships)


def _principal_check(attempt):
    if (attempt.db.client is not attempt.client
            or _PRINCIPAL_BINDINGS.get(PRINCIPAL_STORAGE_VERSION) is not attempt.binding
            or _principal_transaction(attempt.db, attempt.session) != attempt.transaction_id):
        raise PrincipalStorageUnavailable("principal_attempt_changed")


async def _principal_user(attempt, user_id):
    _principal_check(attempt)
    if not isinstance(user_id, str) or not user_id:
        raise PrincipalStorageUnavailable("principal_id_invalid")
    projection = {"_id": 1, "id": 1, _PRINCIPAL_GUARD: 1,
                  **{field: 1 for field in _PRINCIPAL_USER_FIELDS}}
    rows = await attempt.db.users.find({"id": {"$eq": user_id}}, projection,
                                     session=attempt.session).limit(2).to_list(length=2)
    _principal_check(attempt)
    if (len(rows) != 1 or rows[0].get("id") != user_id or rows[0].get("_id") is None):
        raise PrincipalStorageUnavailable("principal_identity_ambiguous")
    return _principal_copy(rows[0])


async def _guard_principal(attempt, row):
    from bson.int64 import Int64

    _principal_check(attempt)
    predicates = [{"_id": {"$eq": row["_id"]}}, {"id": {"$eq": row["id"]}}]
    for field in _PRINCIPAL_USER_FIELDS:
        value = {"$exists": field in row}
        if field in row:
            value["$eq"] = row[field]
        predicates.append({field: value})
    if _PRINCIPAL_GUARD in row:
        revision = row[_PRINCIPAL_GUARD]
        if type(revision) is not Int64 or not 0 <= revision < (1 << 63) - 1:
            raise PrincipalStorageUnavailable("principal_guard_revision_invalid")
        guard = {"$exists": True, "$type": "long", "$eq": revision}
    else:
        guard = {"$exists": False}
    predicates.append({_PRINCIPAL_GUARD: guard})
    result = await attempt.db.users.update_one(
        {"$and": predicates}, {"$inc": {_PRINCIPAL_GUARD: Int64(1)}},
        upsert=False, session=attempt.session,
    )
    _principal_check(attempt)
    if result.matched_count != 1 or result.modified_count != 1:
        raise PrincipalStorageUnavailable("principal_guard_conflict")


async def _witness_principal(attempt, user_id):
    row = await _principal_user(attempt, user_id)
    await _guard_principal(attempt, row)
    return row


async def witness_membership_change(db, *, user_ids, session):
    """Join an admitted membership mutation to its users-row conflict boundary.

    Must be called in the SAME transaction as that mutation, including both old
    and new users for reassignment. This is not permission to change membership.
    Caller owns abort/commit and must not swallow failures. Other revoke/import
    writers remain unbound until they actually participate; no activation here.
    """
    attempt = _principal_attempt(db, session, memberships=True)
    if (not isinstance(user_ids, (list, tuple)) or not user_ids
            or any(not isinstance(v, str) or not v for v in user_ids)):
        raise PrincipalStorageUnavailable("principal_ids_invalid")
    for user_id in sorted(set(user_ids)):
        await _witness_principal(attempt, user_id)


class _MembershipParticipant:
    # Fixed collection wrapper, not a caller-selected authority/collection API.
    def __init__(self, attempt):
        self.attempt = attempt
        self.collection = attempt.db[MEMBERSHIP_COLLECTION]

    async def find_one(self, *args, **kwargs):
        _principal_check(self.attempt)
        result = await self.collection.find_one(*args, **kwargs, session=self.attempt.session)
        _principal_check(self.attempt)
        return result

    async def update_one(self, *args, **kwargs):
        _principal_check(self.attempt)
        result = await self.collection.update_one(*args, **kwargs, session=self.attempt.session)
        _principal_check(self.attempt)
        return result


def _membership_collection(db, attempt):
    return _MembershipParticipant(attempt) if attempt is not None else db[MEMBERSHIP_COLLECTION]
