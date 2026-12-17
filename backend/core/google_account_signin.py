"""Google's identity proof for an explicitly linked EquineSync account."""
import asyncio
import hashlib
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from google.auth import exceptions as google_errors
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from auth_security import refresh_behind_barrier
from core import privileged_session
from core.guardian_managed_login import GUARDIAN_MANAGED_MESSAGE, guardian_managed
from core.session_epochs import epoch_query, user_epoch
from core.student_contact_authority import Store

# Only a digest is retained. Neither a user's Google subject nor their Google tokens
# belong in EquineSync's profile, audit records or exports.
SUBJECT = "_google_account_key"
GENERATION = "_google_link_generation"
INVALID = "Could not sign in with Google."
# Public bundle client from the iOS target. The account token still needs the
# separate server audience; a different app in the project is not a presenter.
IOS_CLIENT_ID = '488320470089-v6a14mf2h2gnovra3677e6o305tnbc1b.apps.googleusercontent.com'


def client_id():
    value = (os.environ.get("GOOGLE_SIGN_IN_WEB_CLIENT_ID") or "").strip()
    return value if value != IOS_CLIENT_ID and re.fullmatch(r"[a-zA-Z0-9_-]+\.apps\.googleusercontent\.com", value) else None


def required_audience():
    value = client_id()
    if not value:
        raise HTTPException(503, "Google sign-in is unavailable.")
    return value


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


async def challenge(db, purpose, context=None):
    audience = required_audience()
    nonce = secrets.token_urlsafe(32)
    await db.google_signin_challenges.create_index("expires_at", expireAfterSeconds=0)
    await db.google_signin_challenges.insert_one({
        "_id": _hash(nonce), "purpose": purpose, "audience": audience, **(context or {}),
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
    })
    return {"client_id": audience, "nonce": nonce}


def _verify(credential, nonce, audience):
    # google-auth validates Google's signatures, expiry, issuer and target audience.
    # Only the public verification certificates travel over this transport.
    def certificates(url, **kwargs):
        kwargs["timeout"] = 5
        return GoogleRequest()(url, **kwargs)
    try:
        claims = id_token.verify_oauth2_token(credential, certificates, audience=audience)
    except google_errors.TransportError:
        raise HTTPException(503, "Google sign-in is unavailable.") from None
    except (KeyError, TypeError, ValueError, google_errors.GoogleAuthError):
        raise HTTPException(401, INVALID) from None
    subject = claims.get("sub")
    if (not isinstance(subject, str) or not 0 < len(subject) <= 255
            or claims.get("nonce") != nonce or claims.get("aud") != audience
            or ("azp" in claims and claims["azp"] not in (audience, IOS_CLIENT_ID))):
        raise HTTPException(401, INVALID)
    # Both documented spellings of Google's issuer describe the same namespace.
    return _hash("https://accounts.google.com/" + subject)


async def consume(db, purpose, credential, nonce, context=None):
    audience = required_audience()
    if not (0 < len(credential) <= 16384 and 0 < len(nonce) <= 128):
        raise HTTPException(401, INVALID)
    owned = await db.google_signin_challenges.find_one_and_delete({
        "_id": _hash(nonce), "purpose": purpose, "audience": audience, **(context or {}),
        "expires_at": {"$gt": datetime.now(timezone.utc)},
    })
    if not owned:
        raise HTTPException(401, INVALID)
    return await asyncio.to_thread(_verify, credential, nonce, audience)


def account_snapshot(user):
    # An account/authority change during the provider round-trip or session
    # construction cannot inherit a decision made on an earlier user row.
    fields = ("account_status", "disabled", "deleted_at", "role", "platform_role",
              "mfa_enabled", "mfa_enrolled_at", "email_verified", GENERATION)
    return {"id": user["id"], **epoch_query(user), **{field: user.get(field) for field in fields}}


async def live_refresh(db, user, sid):
    record = await db.refresh_tokens.find_one({
        "session_claims.sid": sid, "user_id": user["id"], "session_version": user_epoch(user),
        "revoked": False, "revoked_at": None,
        "expires_at": {"$gt": datetime.now(timezone.utc).isoformat()},
    }, {"_id": 1, "created_at": 1})
    if not record or refresh_behind_barrier(user, record):
        raise HTTPException(401, "Sign in again.")
    return record


async def change_link(db, user, claims, subject=None):
    # get_current_user projects the active barn role and preserves the stored
    # users.role in home_role. Bind the lookup to the original account row.
    expected = {
        **account_snapshot(user), "role": user["home_role"],
        SUBJECT: user.get(SUBJECT), "session_barrier_at": user.get("session_barrier_at"),
    }
    if subject is not None and user.get(SUBJECT) not in (None, subject):
        raise HTTPException(409, "That Google account cannot be linked.")
    generation = secrets.token_hex(16)
    change = {"$set": {GENERATION: generation}}
    if subject is None:
        change["$unset"] = {SUBJECT: ""}
    else:
        change["$set"][SUBJECT] = subject

    async def apply(session):
        store = Store(db, session)
        current = await store.users.find_one(expected)
        if not current:
            raise HTTPException(409, "Account link changed. Try again.")
        if await guardian_managed(store, current, in_transaction=True):
            raise HTTPException(401, GUARDIAN_MANAGED_MESSAGE)
        refresh = await live_refresh(store, current, claims["sid"])
        # An actual write conflicts with logout or refresh-token rotation on the
        # same row. A retry can follow rotation to the new row for this sid.
        fence = {"$inc": {"google_link_revision": 1}}
        claimed = await store.refresh_tokens.update_one({"_id": refresh["_id"]}, fence)
        if not claimed.matched_count:
            raise HTTPException(401, "Sign in again.")
        if privileged_session.holds_platform_role(current):
            path = "/api/auth/google/" + ("link" if subject is not None else "unlink")
            current[privileged_session.VERDICT_KEY] = await privileged_session.evaluate(
                store, current, claims, path, method="POST")
            privileged_session.enforce_step_up(current)
            privileged = await store[privileged_session.COLLECTION].update_one(
                {"sid": claims["sid"], "user_id": current["id"], "revoked_at": None}, fence)
            if not privileged.matched_count:
                raise HTTPException(401, "Sign in again.")
        updated = await store.users.update_one(expected, change)
        if not updated.matched_count:
            raise HTTPException(409, "Account link changed. Try again.")

    try:
        if subject is not None:
            await db.users.create_index(SUBJECT, unique=True, sparse=True)
        async with await db.client.start_session() as session:
            await session.with_transaction(
                apply, read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"),
                max_commit_time_ms=10000)
    except DuplicateKeyError:
        raise HTTPException(409, "That Google account cannot be linked.") from None
    except (PyMongoError, NotImplementedError):
        # An unsupported topology or unknown commit outcome is never a reason
        # to retry these account and session writes outside the transaction.
        raise HTTPException(503, "Could not confirm the change. Check your Google link status.") from None
