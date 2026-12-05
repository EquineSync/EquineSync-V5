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
from pymongo.errors import DuplicateKeyError

from core.session_epochs import epoch_query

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


async def bind(db, user, key):
    # A single atomic account update fences resets, intervening unlinks and
    # competing subjects. Mongo also enforces one EquineSync user per subject.
    await db.users.create_index(SUBJECT, unique=True, sparse=True)
    try:
        changed = await db.users.update_one({
            **account_snapshot(user),
            # The authenticated request projects the chosen barn's role. Its
            # home_role is the actual users.role observed by apply_active_barn.
            "role": user["home_role"],
            "$or": [{SUBJECT: {"$exists": False}}, {SUBJECT: key}],
        }, {"$set": {SUBJECT: key}})
    except DuplicateKeyError:
        raise HTTPException(409, "That Google account cannot be linked.") from None
    if not changed.matched_count:
        raise HTTPException(409, "That Google account cannot be linked.")
