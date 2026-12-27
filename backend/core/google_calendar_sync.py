"""FF-40-R003 staging pilot. One trainer, barn and Google consent per connection generation.

There is no calendar-event writer, token refresh worker or scheduler in this slice. A current
signed-in owner can disconnect after losing the trainer role. Deactivated/deleted accounts cannot
sign in; the separate Gmail deletion hook has no authority over this Calendar grant. Before pilot
activation, staging custody must own provider-side removal for a disabled synthetic account and
verify it before retiring the exact barn/user/generation record. An interrupted exchange whose
worker cannot acknowledge cleanup keeps its generation reserved for that same custody process.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from uuid import uuid4

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from core import training_features
from core.calendar_import_authority import actor_role, current_people
from core.tenancy import read_only_for, resolve_barn_id

COLLECTION = "google_calendar_sync_connections"
STAGING_SERVICE = "srv-dac5ttp5efls73flnsgg"
STAGING_HOST = "equinesync-api-app-development.onrender.com"
STAGING_DATABASE = "equinesync_gate_d_app_development"
CALLBACK = "https://equine-sync-v5-git-main-equine-sync.vercel.app/lessons/calendar-sync/google/callback"
SCOPE = "https://www.googleapis.com/auth/calendar.app.created"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CALENDARS_URL = "https://www.googleapis.com/calendar/v3/calendars"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
_transport = None  # Synthetic provider transport in tests only.


def _now():
    return datetime.now(timezone.utc)


def _staging(db):
    return (os.environ.get("RENDER_SERVICE_ID") == STAGING_SERVICE and
            os.environ.get("RENDER_EXTERNAL_HOSTNAME") == STAGING_HOST and
            os.environ.get("DB_NAME") == STAGING_DATABASE and db.name == STAGING_DATABASE)


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _changed():
    return HTTPException(409, "This Calendar connection has changed. Check it again in Lessons.")


def _provider_error():
    return HTTPException(502, "Calendar setup was not confirmed. Check the connection in Lessons before trying again.")


@dataclass(frozen=True, repr=False)
class Settings:
    client: str
    secret: str = field(repr=False)
    kid: str
    keys: dict = field(repr=False)


def _settings():
    """The Calendar client and key ring are independent of inbox import and private links."""
    try:
        keys = {kid: base64.b64decode(raw, validate=True)
                for kid, raw in json.loads(os.environ["GOOGLE_CALENDAR_SYNC_KEYRING_JSON"]).items()}
        kid = os.environ["GOOGLE_CALENDAR_SYNC_ACTIVE_KEY_ID"]
        client = os.environ["GOOGLE_CALENDAR_SYNC_CLIENT_ID"].strip()
        secret = os.environ["GOOGLE_CALENDAR_SYNC_CLIENT_SECRET"].strip()
        if client and secret and kid in keys and all(k and len(v) == 32 for k, v in keys.items()):
            return Settings(client, secret, kid, keys)
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    return None


def _allowed(barn, uid):
    if not training_features.enabled("google_calendar_sync"):
        return False
    try:
        pairs = json.loads(os.environ.get("GOOGLE_CALENDAR_SYNC_PILOT_JSON", "[]"))
        return isinstance(pairs, list) and {"barn_id": barn, "user_id": uid} in pairs
    except ValueError:
        return False


def _owner_scope(user):
    uid, barn = user.get("id"), resolve_barn_id(user)
    if not uid or not barn:
        raise HTTPException(403, "This connection is available only to its trainer.")
    return {"_id": _digest(json.dumps([barn, uid])), "barn_id": barn, "user_id": uid}


async def _is_trainer(db, user, scope):
    barn, uid = scope["barn_id"], scope["user_id"]
    if user.get("home_barn_id") != barn:
        return False
    people = await current_people(db, barn, [uid])
    # The retained source user still carries its actual home barn, including when current_people
    # projects a guest membership's effective role. Recheck home standing after provider round trips.
    return uid in people and resolve_barn_id(people[uid]) == barn and actor_role(user, people) == "trainer"


async def _scope(db, user):
    scope = _owner_scope(user)
    if not await _is_trainer(db, user, scope):
        raise HTTPException(403, "Starting or completing a connection requires current trainer access.")
    return scope


def _config_for(scope):
    cfg = _settings() if _allowed(scope["barn_id"], scope["user_id"]) else None
    if not cfg:
        raise HTTPException(404, "Google Calendar setup is unavailable.")
    return cfg


def _aad(row, field_name, kid):
    return json.dumps(["google-calendar-sync-v1", kid, row["barn_id"], row["user_id"], row["id"], field_name]).encode()


def _seal(cfg, row, field_name, plain):
    nonce = secrets.token_bytes(12)
    data = AESGCM(cfg.keys[cfg.kid]).encrypt(nonce, plain.encode(), _aad(row, field_name, cfg.kid))
    return {"kid": cfg.kid, "nonce": nonce, "data": data}


def _open(cfg, row, field_name, *, stored_as=None):
    try:
        blob = row[stored_as or field_name]
        return AESGCM(cfg.keys[blob["kid"]]).decrypt(blob["nonce"], blob["data"],
                                                      _aad(row, field_name, blob["kid"])).decode()
    except (AttributeError, InvalidTag, KeyError, ValueError, TypeError):
        raise _changed() from None


def _acknowledgement_id(row):
    # Older, already-settled pilot rows predate the random receipt. Each generation has exactly one
    # creation outcome, so the owner can still acknowledge a retained pre-upgrade result.
    return row.get("acknowledgement_id") or _digest("calendar-creation-result-v1:" + row["id"])


def _view(row):
    if not row or row["status"] == "disconnected":
        return None
    status = row["status"]
    if status == "exchange_claimed":
        status = "pending"  # The owner can still cancel without a Google token request.
    if status in {"exchanging", "creating", "create_sent"}:
        status = "needs_disconnect"
    if status == "needs_disconnect" and row.get("create_in_flight") and row.get("calendar_may_exist"):
        return {"id": row["id"], "status": "awaiting_calendar", "calendar_may_exist": True}
    result = {"id": row["id"], "status": status}
    if status == "revoke_ready":
        result.update(status="disconnecting", can_retry_disconnect=True)
    if row["status"] == "needs_disconnect" and row.get("revocation_confirmed") is True and not row.get("create_in_flight"):
        result["acknowledgement_id"] = _acknowledgement_id(row)
    if row.get("calendar_may_exist"):
        result["calendar_may_exist"] = True
    if (status == "cleanup_unconfirmed" and row.get("retry_allowed")
            and row["retry_after"].replace(tzinfo=timezone.utc) <= _now()):
        result["can_retry_disconnect"] = True
    if status in {"disconnecting", "revoke_claimed"}:
        result["status"] = "disconnecting"
        result["can_retry_disconnect"] = row["retry_after"].replace(tzinfo=timezone.utc) <= _now()
    return result


async def read(db, user, *, read_only_check=True):
    """The connection's view. ``read_only_check=False`` leaves out the read-only check (read_only_for), for a caller
    that asks it after the facility gate has judged the request, so it reuses the gate's answer (free period slice 1b,
    routes/google_calendar_sync)."""
    if not _staging(db):
        return {"available": False, "connection": None}
    scope = _owner_scope(user)
    row = await db[COLLECTION].find_one(scope, {"id": 1, "status": 1, "retry_after": 1, "retry_allowed": 1, "calendar_may_exist": 1, "create_in_flight": 1,
                                                "acknowledgement_id": 1, "revocation_confirmed": 1})
    can_connect = (_allowed(scope["barn_id"], scope["user_id"]) and _settings() is not None
                   and await _is_trainer(db, user, scope) and not (read_only_check and await read_only_for(db, user)))
    return {"available": can_connect, "connection": _view(row)}


async def start(db, user):
    if not _staging(db):
        raise HTTPException(404)
    scope = await _scope(db, user)
    cfg = _config_for(scope)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    row = {**scope, "id": str(uuid4()), "status": "pending", "state_hash": _digest(state),
           "expires": _now() + timedelta(minutes=10)}
    row["verifier"] = _seal(cfg, row, "verifier", verifier)
    # Built-in unique _id serializes both first use and simultaneous starts against an expired attempt.
    try:
        await db[COLLECTION].replace_one({**scope, "$or": [{"status": "disconnected"},
            {"status": "pending", "expires": {"$lte": _now()}}]}, row, upsert=True)
    except DuplicateKeyError:
        raise _changed() from None
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    args = {"client_id": cfg.client, "redirect_uri": CALLBACK, "response_type": "code", "scope": SCOPE,
            "access_type": "offline", "prompt": "consent", "state": state,
            "code_challenge_method": "S256", "code_challenge": challenge}
    return {"authorize_url": "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(args)}


async def _post(url, **kwargs):
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=False, transport=_transport) as client:
        # HTTPX bounds individual reads. Also bound the total provider exchange while this generation is reserved.
        return await asyncio.wait_for(client.post(url, **kwargs), timeout=20)


async def _revoke(token, *, stored_refresh=False):
    if not token:
        return False
    try:
        response = await _post(REVOKE_URL, data={"token": token})
        if response.status_code == 200:
            return True
        if response.status_code == 400 and stored_refresh:
            # Google also returns invalid_token for an expired access token. Only a known
            # refresh token proves the retained refresh authority is already unusable.
            body = response.json()
            return isinstance(body, dict) and body.get("error") == "invalid_token"
    except (httpx.HTTPError, asyncio.TimeoutError, ValueError):
        pass
    return False


_PRIVATE_FIELDS = {field: "" for field in ("grant", "calendar_id", "verifier", "expires", "state_hash")}
_CLEANUP_STATES = ["disconnecting", "cleanup_unconfirmed"]


def _cutoff(awaiting_exchange=False, *, envelope=None, refresh_token=False, status="disconnecting", calendar_may_exist=False):
    fields = {"status": status, "awaiting_exchange": awaiting_exchange, "retry_allowed": False,
              "retry_after": _now() + timedelta(minutes=1)}
    if envelope is not None:
        # Copy ciphertext only. The original grant AAD binds purpose, key, user, barn and generation.
        # Only the revoker opens a revoke_envelope; setup and calendar actions do not read this field.
        fields["revoke_envelope"] = envelope
        fields["revoke_is_refresh"] = refresh_token
    if calendar_may_exist:
        fields["calendar_may_exist"] = True
    return {"$set": fields, "$unset": _PRIVATE_FIELDS}


async def _finish_removal(coll, key, confirmed, *, grant_issued, acknowledge_create=False, retry_available=True, attempt=None):
    # A waiting owner may have recorded an unconfirmed result at the deadline, but the same generation
    # still owns any response. No fresh consent can replace it while either cleanup state remains.
    if grant_issued and not confirmed:
        status = "cleanup_unconfirmed"
    elif acknowledge_create:
        status = "needs_disconnect"
    else:
        status = "disconnected"
    fields = {"status": status, "revocation_confirmed": confirmed}
    if status == "needs_disconnect":
        fields["acknowledgement_id"] = str(uuid4())
    unset = {"awaiting_exchange": "", "revoke_attempt": ""}
    if confirmed or not grant_issued:
        unset.update({"retry_after": "", "retry_allowed": "", "revoke_envelope": "", "revoke_is_refresh": ""})
    else:
        fields.update({"retry_after": _now() + timedelta(minutes=1), "retry_allowed": retry_available})
    observed = {**key, "status": {"$in": _CLEANUP_STATES}}
    if attempt:
        observed["revoke_attempt"] = attempt
        fields["finished_revoke_attempt"] = attempt

    async def write_result():
        if status == "needs_disconnect":
            # If the callback already recorded a definite no-send, there is no creation to acknowledge.
            warning = await coll.update_one({**observed, "calendar_may_exist": {"$ne": False}},
                                            {"$set": fields, "$unset": unset})
            if warning.matched_count:
                return True
            released = {**fields, "status": "disconnected"}
            del released["acknowledgement_id"]
            result = await coll.update_one({**observed, "calendar_may_exist": False},
                                           {"$set": released, "$unset": unset})
        else:
            result = await coll.update_one(observed, {"$set": fields, "$unset": unset})
        return bool(result.matched_count)

    if not attempt:
        await write_result()
        return
    for _ in range(2):
        try:
            if await write_result():
                return
        except PyMongoError:
            pass
        try:
            if await coll.find_one({**key, "finished_revoke_attempt": attempt,
                                    "revocation_confirmed": confirmed}, {"_id": 1}):
                return
        except PyMongoError:
            pass
    # The provider call has finished. An unrecorded outcome leaves the admission reserved;
    # the timeout observer may report uncertainty, but cannot claim this attempt for another revoke.
    raise HTTPException(503, "The Calendar revocation result could not be verified. Contact staging support.")


async def _run_revoke_receipt(coll, key, row):
    # A persisted cutoff is separate from sending revoke. Only the worker that claims this
    # receipt calls Google. An interrupted cutoff leaves it available for same-generation retry.
    observed = {**key, "status": row["status"]}
    if row["status"] == "cleanup_unconfirmed":
        observed.update({"retry_allowed": True, "retry_after": row["retry_after"]})
    if row["status"] == "revoke_claimed":
        observed.update({"revoke_attempt": row["revoke_attempt"], "retry_after": row["retry_after"]})
    attempt = str(uuid4())
    claim = {**key, "status": "revoke_claimed", "revoke_attempt": attempt}
    try:
        claimed = await coll.update_one(observed, {"$set": {
            "status": "revoke_claimed", "revoke_attempt": attempt, "retry_allowed": False,
            "retry_after": _now() + timedelta(minutes=1)}})
        if not claimed.matched_count:
            return None
    except PyMongoError:
        # Only this caller's acknowledgably owned attempt can send. A confirmed untouched ready
        # receipt may still be retried by the owner after the store is available.
        try:
            owned = await coll.find_one(claim, {"_id": 1})
        except PyMongoError:
            owned = None
        if not owned:
            raise HTTPException(503, "Check the connection and retry this disconnect.") from None
    # A claim whose acknowledgment was lost is reclaimable after its deadline. This separate
    # dispatch CAS prevents the old owner from sending after a newer claimant has replaced it.
    try:
        admitted = await coll.update_one(claim, {"$set": {"status": "disconnecting",
                                                         "retry_after": _now() + timedelta(minutes=1)}})
        if not admitted.matched_count:
            return None
    except PyMongoError:
        try:
            # A timeout observer can report uncertainty while this exact caller is still handling its
            # write acknowledgement. That observer cannot take over an admitted provider call.
            sent_by_us = await coll.find_one({**key, "status": {"$in": _CLEANUP_STATES},
                                              "revoke_attempt": attempt}, {"_id": 1})
        except PyMongoError:
            sent_by_us = None
        if not sent_by_us:
            # This worker has not contacted Google. Return only its own unsent admission to the ready
            # queue if storage can acknowledge that decision. A changed/replaced attempt is untouched.
            try:
                await coll.update_one({**key, "status": {"$in": ["revoke_claimed", *_CLEANUP_STATES]},
                                       "revoke_attempt": attempt},
                                      {"$set": {"status": "revoke_ready"}, "$unset": {"revoke_attempt": ""}})
            except PyMongoError:
                pass  # An ambiguous dispatch admission remains reserved for staging custody.
            raise HTTPException(503, "Check the connection and retry this disconnect.") from None
    try:
        token = _open(_settings(), row, "grant", stored_as="revoke_envelope")
    except HTTPException:
        token = None
    confirmed = await _revoke(token, stored_refresh=row.get("revoke_is_refresh") is True)
    await _finish_removal(coll, key, confirmed, grant_issued=True,
                          acknowledge_create=bool(row.get("calendar_may_exist")), attempt=attempt)
    return confirmed


async def _dispose_after_storage_attempt(coll, key, envelope, *, uncertain_create=False):
    # One party takes revocation. Either this callback still owns setup, or the owner removed it
    # while its exchange was running. A remover which already took a stored grant handles revocation itself.
    prior = await coll.find_one_and_update({**key, "$or": [
        {"status": {"$in": ["exchanging", "creating", "create_sent"]}},
        {"status": {"$in": _CLEANUP_STATES}, "awaiting_exchange": True},
    ]}, _cutoff(envelope=envelope, refresh_token=True, status="revoke_ready", calendar_may_exist=uncertain_create),
                                       return_document=ReturnDocument.AFTER)
    if prior:
        return await _run_revoke_receipt(coll, key, prior)
    return None


def _unconfirmed_revoke():
    return HTTPException(502, {"code": "calendar_revocation_unconfirmed",
                               "message": "Calendar access stopped locally. Check your Google Account permissions."})


def _owns_exchange(key):
    return {**key, "$or": [{"status": "exchanging"},
                           {"status": {"$in": _CLEANUP_STATES}, "awaiting_exchange": True}]}


async def _dispose_exchange(coll, key, token, cfg, *, refresh_token):
    # Before storage is attempted, this callback is the ONLY party that can revoke or release its
    # provider exchange. A failed authority read must not make a cleanup write a prerequisite to revoke.
    confirmed = await _revoke(token)
    try:
        envelope = _seal(cfg, key, "grant", token) if token and not confirmed else None
        old = await coll.find_one_and_update(_owns_exchange(key), _cutoff(envelope=envelope, refresh_token=refresh_token))
        if old:
            await _finish_removal(coll, key, confirmed, grant_issued=bool(token) or "grant" in old)
    except PyMongoError:
        pass  # The same generation stays reserved for custody when its receipt cannot be recorded.
    return confirmed


async def _store_exchange(coll, key, envelope):
    writing = {**key, "status": "exchanging"}
    try:
        result = await coll.update_one(writing, {"$set": {"grant": envelope}})
        if not result.matched_count:
            raise _changed()
    except PyMongoError:
        try:
            if await coll.find_one({**writing, "grant": envelope}, {"_id": 1}):
                return
        except PyMongoError:
            pass
        raise HTTPException(503, "Calendar setup could not be saved. Check the connection in Lessons.") from None


async def _unresolved_exchange(coll, key):
    # An uncertain Google exchange can grant access without returning a usable token. Local retries
    # cannot establish revocation, so retain the exact generation for provider-side custody.
    update = {"$set": {"status": "cleanup_unconfirmed", "awaiting_exchange": False},
              "$unset": {**_PRIVATE_FIELDS, "retry_after": ""}}
    try:
        await coll.update_one(_owns_exchange(key), update)
    except PyMongoError:
        pass  # The original exchanging/disconnecting state already prevents a new consent.
    return HTTPException(502, {"code": "calendar_grant_unconfirmed",
                               "message": "Google consent could not be confirmed. Check your Google Account permissions."})


def _cancel_before_exchange():
    return {"$set": {"status": "disconnected", "cancelled_before_exchange": True, "revocation_confirmed": False},
            "$unset": {**_PRIVATE_FIELDS, "exchange_attempt": "", "awaiting_exchange": "", "retry_after": "", "retry_allowed": ""}}


async def _claim_exchange(coll, scope, state):
    attempt = str(uuid4())
    try:
        row = await coll.find_one_and_update({**scope, "state_hash": _digest(state), "status": "pending",
                                              "expires": {"$gt": _now()}},
            {"$set": {"status": "exchange_claimed", "exchange_attempt": attempt},
             "$unset": {"verifier": "", "state_hash": "", "expires": ""}})
    except PyMongoError:
        # No dispatch is possible from this state. Even if this compensation also loses storage,
        # the authenticated owner can cancel this exact unsent generation when the database returns.
        try:
            await coll.update_one({**scope, "status": "exchange_claimed", "exchange_attempt": attempt},
                                  _cancel_before_exchange())
        except PyMongoError:
            pass
        raise HTTPException(503, "Calendar consent was interrupted. Check the connection in Lessons.") from None
    if row:
        row["exchange_attempt"] = attempt
    return row


async def _admit_exchange(coll, key, attempt):
    claimed = {**key, "status": "exchange_claimed", "exchange_attempt": attempt}
    try:
        dispatch = await coll.update_one(claimed, {"$set": {"status": "exchanging"}})
    except PyMongoError:
        # Only this callback knows it has not sent a token request. Clear an acknowledged or
        # unacknowledged admission by its nonce, including an owner already waiting for the exchange.
        try:
            await coll.update_one({**key, "exchange_attempt": attempt, "$or": [
                {"status": {"$in": ["exchange_claimed", "exchanging"]}},
                {"status": {"$in": _CLEANUP_STATES}, "awaiting_exchange": True}]}, _cancel_before_exchange())
        except PyMongoError:
            pass  # An ambiguous dispatch admission remains fenced, like an interrupted provider call.
        raise HTTPException(503, "Calendar consent was interrupted. Check the connection in Lessons.") from None
    if not dispatch.matched_count:
        raise _changed()


async def _record_creation_outcome(coll, key, may_exist, calendar):
    outcome = {"calendar_may_exist": may_exist}
    if isinstance(calendar, str) and calendar.strip():
        outcome["retained_calendar_id"] = calendar
    for _ in range(2):
        try:
            # Only the insert owner can settle this marker. An acknowledged no-match means the
            # dispatch never won admission, was already settled, or its generation has retired.
            await coll.update_one({**key, "create_in_flight": True},
                                  {"$set": outcome, "$unset": {"create_in_flight": ""}})
            break
        except PyMongoError:
            try:
                if await coll.find_one({**key, **outcome, "create_in_flight": {"$ne": True}}, {"_id": 1}):
                    break
            except PyMongoError:
                pass
    else:
        return False
    if not may_exist:
        # If revocation finished first, withdraw only this generation's now-disproved warning.
        await coll.update_one({**key, "status": "needs_disconnect", "revocation_confirmed": True,
                               "calendar_may_exist": False, "create_in_flight": {"$ne": True}},
                              {"$set": {"status": "disconnected"}, "$unset": {"acknowledgement_id": ""}})
    return True


async def complete(db, user, code, state, *, recheck_facility):
    if not _staging(db):
        raise HTTPException(404)
    scope = await _scope(db, user)
    cfg = _config_for(scope)
    coll = db[COLLECTION]
    row = await _claim_exchange(coll, scope, state)
    if not row:
        raise _changed()
    key = {**scope, "id": row["id"]}
    token = None
    is_refresh = False
    storage_attempted = False
    exchange_unresolved = False
    dispatch_attempted = False
    uncertain_create = False
    calendar = None
    try:
        form = {"grant_type": "authorization_code", "code": code, "client_id": cfg.client,
                "client_secret": cfg.secret, "code_verifier": _open(cfg, row, "verifier"), "redirect_uri": CALLBACK}
        await _admit_exchange(coll, key, row["exchange_attempt"])
        exchange_unresolved = True
        response = await _post(TOKEN_URL, data=form)
        body = response.json()
        if response.status_code != 200:
            if (response.status_code in (400, 401) and isinstance(body, dict) and
                    body.get("error") in ("invalid_request", "invalid_client", "invalid_grant", "unauthorized_client",
                                          "unsupported_grant_type", "invalid_scope")):
                exchange_unresolved = False
            raise _provider_error()
        if not isinstance(body, dict):
            raise _provider_error()
        access, refresh = body.get("access_token"), body.get("refresh_token")
        token = access if isinstance(access, str) else None
        if isinstance(refresh, str) and refresh:
            token = refresh
            is_refresh = True
        if token:
            exchange_unresolved = False
        if (not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh or
                body.get("token_type", "").lower() != "bearer" or set((body.get("scope") or "").split()) != {SCOPE}):
            raise _provider_error()
        await _scope(db, user)
        _config_for(scope)
        await recheck_facility()
        envelope = _seal(cfg, row, "grant", refresh)
        # Once Mongo may hold the envelope, only the exact generation's cleanup claimant may revoke.
        # DELETE can already have retired the grant even when this write's acknowledgement was lost.
        storage_attempted = True
        await _store_exchange(coll, key, envelope)
        saved = await coll.update_one({**key, "status": "exchanging"}, {"$set": {"status": "creating"}})
        if not saved.matched_count:
            raise _changed()
        # Dispatch is admitted once in Mongo. A prior withdrawal wins this CAS. Once admitted, Google
        # can finish even if the owner withdraws before the HTTP response. Keep a visible receipt for that possibility.
        await recheck_facility()
        await _scope(db, user)
        _config_for(scope)
        dispatch_attempted = True
        dispatch = await coll.update_one({**key, "status": "creating"},
                                        {"$set": {"status": "create_sent", "create_in_flight": True}})
        if not dispatch.matched_count:
            raise _changed()
        uncertain_create = True
        response = await _post(CALENDARS_URL, headers={"Authorization": "Bearer " + access}, json={"summary": "EquineSync"})
        calendar = response.json().get("id") if response.status_code in (200, 201) else None
        if not isinstance(calendar, str) or not calendar.strip():
            raise _provider_error()
        await _scope(db, user)
        _config_for(scope)
        await recheck_facility()
        try:
            saved = await coll.update_one({**key, "status": "create_sent"},
                                         {"$set": {"status": "connected", "calendar_id": calendar},
                                          "$unset": {"create_in_flight": ""}})
            if not saved.matched_count:
                raise _changed()
        except PyMongoError:
            if not await coll.find_one({**key, "status": "connected", "calendar_id": calendar}, {"_id": 1}):
                raise _changed() from None
        return {"connection": {"id": row["id"], "status": "connected"}}
    except (HTTPException, PyMongoError, httpx.HTTPError, asyncio.TimeoutError, ValueError, TypeError, AttributeError) as err:
        if exchange_unresolved:
            raise await _unresolved_exchange(coll, key) from None
        if storage_attempted:
            try:
                outcome_saved = True
                if dispatch_attempted:
                    # This callback exclusively owns the insert result. A successful revoke can stop local
                    # access immediately, but cannot make a still-running calendar insert disappear.
                    outcome_saved = await _record_creation_outcome(coll, key, uncertain_create, calendar)
                confirmed = await _dispose_after_storage_attempt(coll, key, envelope, uncertain_create=uncertain_create)
                if not outcome_saved:
                    raise HTTPException(503, {"code": "calendar_result_unconfirmed",
                                              "message": "Calendar creation could not be recorded. Staging support must check this connection."})
            except PyMongoError:
                # We cannot establish whether the remover already owns the stored token. Never revoke
                # blindly across a replacement consent. The generation must be checked in staging custody.
                raise HTTPException(503, {"code": "calendar_grant_unconfirmed",
                                          "message": "Google consent could not be confirmed. Check your Google Account permissions."}) from None
        else:
            confirmed = await _dispose_exchange(coll, key, token, cfg, refresh_token=is_refresh)
        if token and confirmed is False:
            raise _unconfirmed_revoke() from None
        if isinstance(err, PyMongoError):
            raise HTTPException(503, "Calendar setup could not be saved. Check the connection in Lessons.") from None
        if isinstance(err, HTTPException):
            raise
        raise _provider_error() from None


async def disconnect(db, user, cid, *, acknowledgement=None):
    if not _staging(db):
        raise HTTPException(404)
    key = {**_owner_scope(user), "id": cid}
    coll = db[COLLECTION]
    # Read for decryption, then atomically remove both the encrypted capability and the usable calendar ID
    # before contacting Google. Matching the observed status makes a simultaneous completion retry the cutoff.
    while True:
        row = await coll.find_one(key)
        if not row:
            raise _changed()
        status = row["status"]
        if acknowledgement is not None:
            if (status not in {"needs_disconnect", "disconnected"} or row.get("create_in_flight") or
                    row.get("revocation_confirmed") is not True or acknowledgement != _acknowledgement_id(row)):
                raise _changed()
        if status == "disconnected":
            receipt = {"disconnected": True, "revocation_confirmed": row.get("revocation_confirmed") is True}
            if row.get("cancelled_before_exchange"):
                receipt["cancelled_before_exchange"] = True
            return receipt
        if status in {"pending", "exchange_claimed"}:
            observed = {**key, "status": status}
            if status == "exchange_claimed":
                observed["exchange_attempt"] = row["exchange_attempt"]
            cancelled = await coll.update_one(observed, _cancel_before_exchange())
            if cancelled.matched_count:
                return {"disconnected": True, "revocation_confirmed": False, "cancelled_before_exchange": True}
            continue
        expired_claim = status == "revoke_claimed" and row["retry_after"].replace(tzinfo=timezone.utc) <= _now()
        retryable_failure = (status == "cleanup_unconfirmed" and row.get("retry_allowed")
                             and row.get("revoke_envelope") and row["retry_after"].replace(tzinfo=timezone.utc) <= _now())
        if status == "revoke_ready" or expired_claim or retryable_failure:
            confirmed = await _run_revoke_receipt(coll, key, row)
            if confirmed is None:
                continue
            return {"disconnected": True, "revocation_confirmed": confirmed}
        if status == "revoke_claimed":
            raise _changed()
        if status == "cleanup_unconfirmed":
            return {"disconnected": True, "revocation_confirmed": False}
        if status == "disconnecting":
            # A timeout is an observation, never evidence that the other worker lost the token. Retain the
            # generation until its actual completion or a separately authorized provider-side reconciliation.
            cutoff = await coll.update_one({**key, "status": status, "retry_after": {"$lte": _now()}},
                                           {"$set": {"status": "cleanup_unconfirmed"}})
            if not cutoff.matched_count:
                raise _changed()
            return {"disconnected": True, "revocation_confirmed": False}
        if status == "needs_disconnect" and "revocation_confirmed" in row:
            if row.get("create_in_flight") or (row["revocation_confirmed"] is True and acknowledgement is None):
                # This could be the original DELETE arriving late. Only the separate user action on
                # the settled receipt can clear its warning and admit a new consent.
                return {"disconnected": True, "revocation_confirmed": row["revocation_confirmed"] is True}
            next_status = "disconnected" if row["revocation_confirmed"] is True else "cleanup_unconfirmed"
            acknowledged = await coll.update_one({**key, "status": status, "create_in_flight": {"$ne": True},
                                                  "acknowledgement_id": row.get("acknowledgement_id")},
                                                 {"$set": {"status": next_status}})
            if acknowledged.matched_count:
                return {"disconnected": True, "revocation_confirmed": row["revocation_confirmed"]}
            continue
        observed = {**key, "status": status}
        awaiting_exchange = status == "exchanging" and "grant" not in row
        if status == "exchanging":
            # Storage adds the envelope without changing status. If it landed since our read, reread
            # and take the durable grant for removal instead of discarding the only copy.
            observed["grant"] = {"$exists": not awaiting_exchange}
        if status == "create_sent":
            # A live admission and a definite no-send can have the same status. A concurrent outcome
            # write invalidates this snapshot, so the owner rereads before committing a cutoff.
            observed["create_in_flight"] = row.get("create_in_flight")
            observed["calendar_may_exist"] = row.get("calendar_may_exist")
        envelope = row.get("grant")
        cutoff = _cutoff(awaiting_exchange=awaiting_exchange, envelope=envelope, refresh_token=True,
                         status="revoke_ready" if envelope else "disconnecting",
                         calendar_may_exist=status == "create_sent" and row.get("calendar_may_exist") is not False)
        try:
            result = await coll.update_one(observed, cutoff)
        except PyMongoError:
            raise HTTPException(503, "Check the connection and retry this disconnect.") from None
        if result.matched_count:
            if envelope:
                continue
            break
    if awaiting_exchange:
        return {"disconnected": True, "revocation_confirmed": False}
    await _finish_removal(coll, key, False, grant_issued=status in {"creating", "create_sent", "connected"},
                          acknowledge_create=status == "create_sent", retry_available=False)
    return {"disconnected": True, "revocation_confirmed": False}
