"""FF-05-R009: optional Gmail inbox import (founder decision 27 Oct 2026, row 8).

Contract: docs/INBOX_GMAIL_IMPORT.md. Read-only Gmail access per person;
search is started by the person; import turns one chosen part into a private
AI source so the existing draft review applies; the recurring check is a
separate opt-in that only lists candidates. Nothing here becomes an official
record. Refresh tokens are sealed with their own keyring; access tokens are
never stored. Secrets never sit in a dict that an error report could
serialize: the configuration hides its contents, network failures are
re-raised without their context, and core/monitoring.py drops frame
variables from this module and the HTTP client.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import urlencode

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from core import hlc_features
from core.account_memberships import principal_is_current
from core.active_barn import apply_active_barn
from core.tenancy import resolve_barn_id

logger = logging.getLogger(__name__)

FEATURE = hlc_features.INBOX_GMAIL
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GMAIL_URL = "https://gmail.googleapis.com/gmail/v1/users/me"

CONNECTIONS = "inbox_connections"
STATES = "inbox_oauth_states"
IMPORTS = "inbox_imports"
CANDIDATES = "inbox_candidates"

STATE_TTL = timedelta(minutes=10)
CANDIDATE_TTL = timedelta(days=30)
IMPORT_STALE = timedelta(minutes=10)
MAX_RESULTS = 25
MAX_SENDERS = 10
MAX_SUBJECT = 100
MAX_PART_BYTES = 20 * 1024 * 1024  # the AI source limit (services.ai_draft_extractor.AI_MAX_BYTES)
# Parts a person may import; the AI source rules (type, size) apply again on import.
IMPORTABLE_MIME = {"application/pdf", "image/jpeg", "image/png", "image/webp", "text/plain", "text/csv"}
# Source types an inbox part may become; owning-workspace types are excluded as in the upload route.
EXCLUDED_SOURCE_TYPES = {"billing_context", "care_checklist", "shift_briefing", "cited_summary", "agreement_explanation", "equipment_comparison", "training_log", "incident_report", "owner_message"}

_SENDER = re.compile(r"^(?:[A-Za-z0-9._%+\-]+)?@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
MESSAGE_ID = re.compile(r"^[A-Za-z0-9]{1,64}$")
PART_ID = re.compile(r"^(?:|[0-9]{1,4}(?:\.[0-9]{1,4}){0,7})$")
_ATTACHMENT_ID = re.compile(r"^[A-Za-z0-9_\-]{1,1024}$")
# Structure and sizes only: message bodies are never fetched for search or the recurring check.
_PART = "partId,mimeType,filename,body/size,body/attachmentId"
_NESTED = _PART
for _ in range(5):  # attachments up to six levels deep (forwarded messages nest)
    _NESTED = _PART + ",parts(" + _NESTED + ")"
_STRUCTURE = "id,threadId,internalDate,payload(headers," + _NESTED + ")"
MAX_CONSECUTIVE_FAILURES = 7

# Tests replace this with an httpx.MockTransport; production uses the default network transport.
_transport: Optional[httpx.AsyncBaseTransport] = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.isoformat()


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _canonical(value: Dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


# --- configuration -----------------------------------------------------------

GOOGLE_CLIENT_SUFFIX = ".apps.googleusercontent.com"
CLIENTS = ("web", "ios")


class InboxConfig:
    """The OAuth clients and token keyring. Its repr never shows a value.

    ``web`` is the confidential web client (with a secret). ``ios`` is the optional
    installed-app client for the iOS app: it has no secret, relies on PKCE, and
    returns through the reversed-client-id URL scheme Google assigns to it.
    """
    __slots__ = ("client_id", "client_secret", "redirect_uri", "active_key", "keys", "ios_client_id")

    def __init__(self, client_id, client_secret, redirect_uri, active_key, keys, ios_client_id=None):
        self.client_id, self.client_secret, self.redirect_uri = client_id, client_secret, redirect_uri
        self.active_key, self.keys = active_key, keys
        self.ios_client_id = ios_client_id

    def __repr__(self) -> str:
        return "<InboxConfig>"


def config(env: Optional[Mapping[str, str]] = None) -> Optional[InboxConfig]:
    """The configuration, or None when anything is missing or invalid."""
    env = env if env is not None else os.environ
    client_id = (env.get("GOOGLE_INBOX_CLIENT_ID") or "").strip()
    secret = (env.get("GOOGLE_INBOX_CLIENT_SECRET") or "").strip()
    redirect = (env.get("GOOGLE_INBOX_REDIRECT_URI") or "").strip()
    active = (env.get("INBOX_TOKEN_ACTIVE_KEY_ID") or "").strip()
    try:
        encoded = json.loads(env.get("INBOX_TOKEN_KEYRING_JSON") or "{}")
        keys = {kid: base64.b64decode(value, validate=True) for kid, value in encoded.items()}
    except (ValueError, TypeError, AttributeError):
        return None
    if not (client_id and secret and redirect.startswith("https://") and active in keys):
        return None
    if any(len(value) != 32 for value in keys.values()):
        return None
    ios = (env.get("GOOGLE_INBOX_IOS_CLIENT_ID") or "").strip()
    return InboxConfig(client_id, secret, redirect, active, keys,
                       ios if ios.endswith(GOOGLE_CLIENT_SUFFIX) and ios != GOOGLE_CLIENT_SUFFIX else None)


def ios_redirect_uri(ios_client_id: str) -> str:
    """Google's redirect for an iOS client: its reversed client id as a URL scheme."""
    return "com.googleusercontent.apps." + ios_client_id[: -len(GOOGLE_CLIENT_SUFFIX)] + ":/oauth2redirect"


def client_fields(cfg: InboxConfig, client: str) -> Dict[str, str]:
    """client_id (and the secret, for the web client only) plus the redirect for that client."""
    if client == "ios":
        if not cfg.ios_client_id:
            raise HTTPException(409, {"code": "inbox_ios_not_configured",
                                      "message": "Gmail sign-in from the iOS app is not configured here."})
        return {"client_id": cfg.ios_client_id, "redirect_uri": ios_redirect_uri(cfg.ios_client_id)}
    return {"client_id": cfg.client_id, "client_secret": cfg.client_secret, "redirect_uri": cfg.redirect_uri}


def availability(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    if not hlc_features.enabled(FEATURE, env):
        return {"available": False, "reason": "Gmail import is not switched on in this environment."}
    if config(env) is None:
        return {"available": False, "reason": "Gmail import is switched on but not configured here."}
    return {"available": True, "reason": None}


def require_available() -> InboxConfig:
    if not hlc_features.enabled(FEATURE):
        raise HTTPException(404, "Not found")
    cfg = config()
    if cfg is None:
        raise HTTPException(503, {"code": "inbox_not_configured",
                                  "message": "Gmail import is switched on but not configured here."})
    return cfg


def _reconnect(message: str) -> HTTPException:
    return HTTPException(409, {"code": "inbox_reconnect_required", "message": message})


def _provider_down(message: str) -> HTTPException:
    return HTTPException(502, {"code": "inbox_provider_unavailable", "message": message})


# --- token sealing -------------------------------------------------------------

def _aad(conn: Dict[str, Any], key_id: str) -> bytes:
    return _canonical({"purpose": "inbox-gmail-refresh-token", "key_id": key_id, "id": conn["id"],
                       "user_id": conn["user_id"], "account_email": conn["account_email"], "scope": conn["scope"]})


def seal_token(cfg: InboxConfig, conn: Dict[str, Any], token: str) -> Dict[str, str]:
    key_id = cfg.active_key
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(cfg.keys[key_id]).encrypt(nonce, token.encode("utf-8"), _aad(conn, key_id))
    return {"key_id": key_id, "nonce": _b64url(nonce), "ciphertext": _b64url(sealed)}


def open_token(cfg: InboxConfig, conn: Dict[str, Any]) -> str:
    envelope = conn.get("refresh_token_envelope") or {}
    key = cfg.keys.get(envelope.get("key_id") or "")
    if key is None:
        raise _reconnect("This Gmail connection can't be read here. Connect Gmail again.")
    try:
        plain = AESGCM(key).decrypt(_b64url_decode(envelope["nonce"]), _b64url_decode(envelope["ciphertext"]),
                                    _aad(conn, envelope["key_id"]))
    except (InvalidTag, KeyError, ValueError):
        raise _reconnect("This Gmail connection can't be read here. Connect Gmail again.") from None
    return plain.decode("utf-8")


# --- Google calls --------------------------------------------------------------

class GoogleRefused(Exception):
    """Google answered with an error, or could not be reached (status 0)."""

    def __init__(self, status: int, error: str):
        super().__init__(error)
        self.status, self.error = status, error


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=20.0, transport=_transport)


async def _token_request(form: Dict[str, str]) -> Dict[str, Any]:
    failure = None
    try:
        async with _client() as client:
            resp = await client.post(TOKEN_URL, data=form)
        body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    except (httpx.HTTPError, ValueError):
        failure = GoogleRefused(0, "unreachable")
    if failure is not None:
        raise failure  # raised outside the handler, so the request is not chained to it
    if resp.status_code != 200:
        raise GoogleRefused(resp.status_code, str(body.get("error") or "token_error")[:64])
    return body


async def _gmail(access_token: str, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    failure = None
    try:
        async with _client() as client:
            resp = await client.get(GMAIL_URL + path, params=params,
                                    headers={"Authorization": "Bearer " + access_token})
        body = resp.json() if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        failure = GoogleRefused(0, "unreachable")
    if failure is not None:
        raise failure
    if resp.status_code != 200:
        raise GoogleRefused(resp.status_code, "gmail_error")
    return body


async def revoke(token: str) -> bool:
    try:
        async with _client() as client:
            resp = await client.post(REVOKE_URL, data={"token": token})
        return resp.status_code == 200
    except httpx.HTTPError:
        return False


async def revoke_outcome(token: str) -> Optional[bool]:
    """21f: True when Google revoked the token; None when Google answers it is already invalid (400 invalid_token: a
    token that is already dead has nothing left to revoke); False when it could not be done (unreachable, a 5xx, any
    other answer), so the caller tries again. revoke() keeps its own true/false answer for revoke_for_user."""
    try:
        async with _client() as client:
            resp = await client.post(REVOKE_URL, data={"token": token})
    except httpx.HTTPError:
        return False
    if resp.status_code == 200:
        return True
    if resp.status_code == 400:
        try:
            error = (resp.json() or {}).get("error")
        except ValueError:
            error = None
        if error == "invalid_token":
            return None
    return False


async def access_token(db, cfg: InboxConfig, conn: Dict[str, Any]) -> str:
    """A fresh access token; a refused refresh or a missing scope marks the connection for reconnect."""
    try:
        # A refresh token only refreshes through the client that issued it.
        try:
            fields = client_fields(cfg, conn.get("client") or "web")
        except HTTPException:  # that client is no longer configured here
            await db[CONNECTIONS].update_one({"id": conn["id"], "status": "active"}, {"$set": {
                "status": "needs_reconnect", "status_reason": "client_unconfigured", "updated_at": _iso(_now())}})
            raise _reconnect("This connection was made from the iOS app, which can't sign in here now. Connect Gmail again.")
        fields.pop("redirect_uri")
        body = await _token_request({"grant_type": "refresh_token", "refresh_token": open_token(cfg, conn), **fields})
    except GoogleRefused as exc:
        refused = exc.error in {"invalid_grant", "unauthorized_client"}
    else:
        refused = None
    if refused is True:
        await db[CONNECTIONS].update_one({"id": conn["id"], "status": "active"}, {"$set": {
            "status": "needs_reconnect", "status_reason": "token_refused", "updated_at": _iso(_now())}})
        raise _reconnect("Google no longer accepts this connection. Connect Gmail again.")
    if refused is False:
        raise _provider_down("Gmail did not answer. Nothing was changed; try again.")
    if SCOPE not in set((body.get("scope") or "").split()):  # fails closed when Google omits the scope
        await db[CONNECTIONS].update_one({"id": conn["id"], "status": "active"}, {"$set": {
            "status": "needs_reconnect", "status_reason": "scope_missing", "updated_at": _iso(_now())}})
        raise _reconnect("Read-only Gmail access is no longer granted. Connect Gmail again.")
    return body["access_token"]


# --- connection ----------------------------------------------------------------

def connection_view(conn: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not conn:
        return None
    rec = conn.get("recurrence") or {}
    return {"id": conn["id"], "account_email": conn["account_email"], "status": conn["status"],
            "status_reason": conn.get("status_reason"), "scope": conn["scope"],
            "connected_at": conn["connected_at"],
            "recurrence": {"enabled": bool(rec.get("enabled")), "state": rec.get("state") or "off",
                           "paused_reason": rec.get("paused_reason"), "barn_id": rec.get("barn_id"),
                           "filters": rec.get("filters"), "last_run_at": rec.get("last_run_at"),
                           "last_found": rec.get("last_found"), "last_truncated": bool(rec.get("last_truncated"))}}


async def ensure_indexes(db) -> None:
    await db[CONNECTIONS].create_index("user_id", unique=True)
    await db[STATES].create_index("id", unique=True)
    await db[STATES].create_index("expires_at_dt", expireAfterSeconds=0)
    await db[IMPORTS].create_index([("user_id", 1), ("barn_id", 1), ("message_id", 1), ("part_id", 1)], unique=True)
    await db[CANDIDATES].create_index([("connection_id", 1), ("message_id", 1)], unique=True)
    await db[CANDIDATES].create_index("expires_at_dt", expireAfterSeconds=0)


async def start(db, cfg: InboxConfig, user: Dict[str, Any], barn_id: str, client: str = "web") -> Dict[str, Any]:
    if client not in CLIENTS:
        raise HTTPException(422, "Unknown sign-in client")
    fields = client_fields(cfg, client)
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    now = _now()
    await db[STATES].insert_one({"id": _sha(state), "user_id": user["id"], "barn_id": barn_id, "client": client,
                                 "verifier": verifier, "created_at": _iso(now),
                                 "expires_at": _iso(now + STATE_TTL), "expires_at_dt": now + STATE_TTL,
                                 "used": False})
    params = {"client_id": fields["client_id"], "redirect_uri": fields["redirect_uri"], "response_type": "code",
              "scope": SCOPE, "access_type": "offline", "prompt": "consent", "include_granted_scopes": "false",
              "state": state, "code_challenge": _b64url(hashlib.sha256(verifier.encode("ascii")).digest()),
              "code_challenge_method": "S256"}
    return {"authorization_url": AUTH_URL + "?" + urlencode(params),
            "expires_in_seconds": int(STATE_TTL.total_seconds())}


async def complete(db, cfg: InboxConfig, user: Dict[str, Any], code: str, state: str) -> Dict[str, Any]:
    now = _now()
    # Bound to the person in the query, so someone else holding the state cannot use it up.
    row = await db[STATES].find_one_and_update(
        {"id": _sha(state), "user_id": user["id"], "used": False, "expires_at": {"$gt": _iso(now)}},
        {"$set": {"used": True, "used_at": _iso(now)}})
    if not row:
        raise HTTPException(400, {"code": "inbox_state_invalid",
                                  "message": "This Gmail sign-in has expired or belongs to another session. Start again."})
    client = row.get("client") or "web"
    fields = client_fields(cfg, client)  # the client that started this sign-in exchanges its code
    try:
        body = await _token_request({"grant_type": "authorization_code", "code": code, **fields,
                                     "code_verifier": row["verifier"]})
        refused = None
    except GoogleRefused as exc:
        refused = exc.status
    if refused is not None:
        if refused == 0:
            raise _provider_down("Google did not answer. Nothing was connected; try again.")
        raise HTTPException(400, {"code": "inbox_code_refused", "message": "Google did not accept this sign-in. Start again."})
    if SCOPE not in set((body.get("scope") or "").split()) or not body.get("refresh_token"):
        if body.get("refresh_token") or body.get("access_token"):
            await revoke(body.get("refresh_token") or body["access_token"])
        raise HTTPException(400, {"code": "inbox_scope_not_granted",
                                  "message": "Read-only Gmail access was not granted, so nothing was connected."})
    try:
        profile = await _gmail(body["access_token"], "/profile")
    except GoogleRefused:
        profile = None
    if profile is None:
        await revoke(body["refresh_token"])
        raise _provider_down("Gmail did not answer. Nothing was connected; try again.")
    previous = await db[CONNECTIONS].find_one({"user_id": user["id"]}, {"_id": 0})
    conn = {"id": f"inbox_{uuid.uuid4().hex}", "user_id": user["id"], "provider": "gmail",
            "account_email": str(profile.get("emailAddress") or "").lower(), "scope": SCOPE, "client": client,
            "status": "active", "status_reason": None, "connected_at": _iso(now), "updated_at": _iso(now),
            "connected_barn_id": row["barn_id"], "recurrence": {"enabled": False, "state": "off"}}
    conn["refresh_token_envelope"] = seal_token(cfg, conn, body["refresh_token"])
    await db[CONNECTIONS].replace_one({"user_id": user["id"]}, conn, upsert=True)
    if previous:
        await db[CANDIDATES].delete_many({"connection_id": previous["id"]})
        # Revoking a token ends the app's whole grant for that Google account, so the
        # replaced token is revoked only when the person connected a different account.
        if previous.get("account_email") != conn["account_email"]:
            try:
                await revoke(open_token(cfg, previous))
            except HTTPException:
                pass
    return conn


async def current_connection(db, user: Dict[str, Any], *, active: bool = True) -> Dict[str, Any]:
    conn = await db[CONNECTIONS].find_one({"user_id": user["id"]}, {"_id": 0})
    if not conn:
        raise HTTPException(404, {"code": "inbox_not_connected", "message": "Gmail is not connected."})
    if active and conn["status"] != "active":
        raise _reconnect("This Gmail connection needs to be connected again.")
    return conn


async def disconnect(db, cfg: Optional[InboxConfig], user: Dict[str, Any]) -> Dict[str, Any]:
    conn = await db[CONNECTIONS].find_one({"user_id": user["id"]}, {"_id": 0})
    if not conn:
        return {"disconnected": False, "revocation_confirmed": None}
    confirmed = False
    if cfg is not None:
        try:
            confirmed = await revoke(open_token(cfg, conn))
        except HTTPException:
            confirmed = False
    await db[CONNECTIONS].delete_one({"id": conn["id"]})
    await db[CANDIDATES].delete_many({"connection_id": conn["id"]})
    return {"disconnected": True, "revocation_confirmed": confirmed, "connection_id": conn["id"]}


async def revoke_grant_at_google(db, user_id: str) -> Optional[bool]:
    """21f (lead, 15 Nov 2026: a hold preserves records, it never keeps access open): revoke this person's grant at
    Google and write nothing here, for a deleted account a legal hold covers; revoke_for_user tidies the rows after
    the lift. True when Google confirmed; None when there is nothing to revoke (no connection, no token, or a token
    Google already holds invalid); False
    when it could not be done (no Google client configured, the token can't be opened, Google unreachable or
    refusing), so the caller tries again. Never raises for a Google or token failure; database errors propagate."""
    conn = await db[CONNECTIONS].find_one({"user_id": user_id}, {"_id": 0})
    if not conn or not conn.get("refresh_token_envelope"):
        return None
    cfg = config()
    if cfg is None:
        logger.warning("Inbox: no Google client configured; held connection %s not revoked", conn["id"])
        return False
    try:
        return await revoke_outcome(open_token(cfg, conn))
    except Exception as exc:  # no traceback: it could carry the token; an unopenable token lands here (False)
        logger.warning("Inbox: revoking held connection %s failed (%s)", conn["id"], type(exc).__name__)
        return False


async def revoke_for_user(db, user_id: str) -> None:
    """For account deletion (Identity's account_lifecycle): revoke this person's Gmail grant
    and keep no usable token.

    Runs whether or not the feature switch is on: the switch gates new connections and
    imports, not clean-up of a grant someone already gave. Best effort: if Google can't be
    reached or the token can't be opened, that is logged and the connection is still marked
    revoked, its sealed token deleted, its daily check turned off and its pending candidates
    removed. Without a configured Google client and keyring the Google call is skipped
    (revocation_confirmed stays False) but the row is still cleaned up, because a keyring
    restored later would make a kept token readable again. A no-op only when there is no
    connection. Never raises for a Google or token failure; database errors propagate.
    """
    conn = await db[CONNECTIONS].find_one({"user_id": user_id}, {"_id": 0})
    if not conn or (conn.get("status") == "revoked" and not conn.get("refresh_token_envelope")):
        return  # nothing left to revoke; a repeat call keeps the recorded outcome
    cfg = config()
    confirmed = False
    if cfg is not None and conn.get("refresh_token_envelope"):
        try:
            confirmed = await revoke(open_token(cfg, conn))
        except Exception as exc:  # no traceback: it could carry the token
            logger.warning("Inbox: revoking connection %s failed (%s)", conn["id"], type(exc).__name__)
    if not confirmed:
        logger.warning("Inbox: Google did not confirm revoking connection %s", conn["id"])
    await db[CONNECTIONS].update_one({"id": conn["id"]}, {
        "$set": {"status": "revoked", "status_reason": "account_deleted", "revocation_confirmed": confirmed,
                 "recurrence.enabled": False, "recurrence.state": "off", "updated_at": _iso(_now())},
        "$unset": {"refresh_token_envelope": ""}})
    await db[CANDIDATES].delete_many({"connection_id": conn["id"]})


# --- search --------------------------------------------------------------------

def _clean_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, "Dates must be YYYY-MM-DD") from None


def build_query(*, senders: Optional[List[str]] = None, after: Optional[str] = None, before: Optional[str] = None,
                has_attachment: bool = False, subject_contains: Optional[str] = None,
                allow_unfiltered: bool = False) -> str:
    """A Gmail query from structured filters only; free-form Gmail syntax is never accepted."""
    terms: List[str] = []
    senders = [s.strip().lower() for s in (senders or []) if s and s.strip()]
    if len(senders) > MAX_SENDERS:
        raise HTTPException(422, f"At most {MAX_SENDERS} senders")
    for sender in senders:
        if not _SENDER.match(sender):
            raise HTTPException(422, "Senders must be email addresses or @domain names")
    if senders:
        terms.append("from:(" + " OR ".join(senders) + ")")
    start_day, end_day = _clean_date(after), _clean_date(before)
    if start_day and end_day and end_day <= start_day:
        raise HTTPException(422, "The end date must be after the start date")
    if start_day:
        terms.append("after:" + start_day.strftime("%Y/%m/%d"))
    if end_day:
        terms.append("before:" + end_day.strftime("%Y/%m/%d"))
    if has_attachment:
        terms.append("has:attachment")
    words = re.sub(r"[^\w\s.\-]", " ", (subject_contains or ""))[:MAX_SUBJECT].split()
    if words:
        terms.append('subject:("' + " ".join(words) + '")')
    if not terms and (subject_contains or "").strip():
        raise HTTPException(422, "Enter a word to filter by subject")
    if not terms and not allow_unfiltered:
        raise HTTPException(422, "Choose at least one filter")
    return " ".join(terms)


def require_ids(message_id: str, part_id: Optional[str] = None) -> None:
    if not MESSAGE_ID.match(message_id or "") or (part_id is not None and not PART_ID.match(part_id)):
        raise HTTPException(422, "Unknown message or part")


def _header(message: Dict[str, Any], name: str) -> Optional[str]:
    for header in (message.get("payload") or {}).get("headers") or []:
        if str(header.get("name", "")).lower() == name:
            return str(header.get("value") or "")[:300]
    return None


def _sender_address(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    match = re.search(r"<([^>]+)>", value)
    return (match.group(1) if match else value).strip().lower()[:254]


def _walk(part: Dict[str, Any]):
    yield part
    for child in part.get("parts") or []:
        yield from _walk(child)


def parts_of(message: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Importable candidates: named attachments, and the plain-text body."""
    out = []
    for part in _walk(message.get("payload") or {}):
        mime = str(part.get("mimeType") or "").lower()
        body = part.get("body") or {}
        filename = part.get("filename") or ""
        size = int(body.get("size") or 0)
        if filename and body.get("attachmentId"):
            kind = "attachment"
        elif mime == "text/plain" and not filename and size > 0:
            kind = "body"
        else:
            continue
        importable = mime in IMPORTABLE_MIME and size <= MAX_PART_BYTES
        reason = None if importable else ("This file is too large to import." if mime in IMPORTABLE_MIME
                                          else "This file type can't be imported.")
        out.append({"part_id": str(part.get("partId") or ""), "kind": kind, "filename": filename[:200] or None,
                    "mime_type": mime, "size": size, "importable": importable, "reason": reason})
    return out


def message_summary(message: Dict[str, Any]) -> Dict[str, Any]:
    internal = message.get("internalDate")
    return {"message_id": message["id"], "sender": _sender_address(_header(message, "from")),
            "subject": _header(message, "subject"),
            "date": (datetime.fromtimestamp(int(internal) / 1000, timezone.utc).isoformat() if internal else None),
            "parts": parts_of(message)}


async def _structure(token: str, message_id: str) -> Dict[str, Any]:
    require_ids(message_id)
    return await _gmail(token, f"/messages/{message_id}", {"format": "full", "fields": _STRUCTURE})


async def search(db, cfg: InboxConfig, user: Dict[str, Any], barn_id: str, query: str) -> List[Dict[str, Any]]:
    conn = await current_connection(db, user)

    async def check_unfiltered_access():
        if query:
            return
        from core.ai_workflows import current_actor
        actor = await current_actor(db, user)
        current = await current_connection(db, actor)
        if resolve_barn_id(actor) != barn_id or current["id"] != conn["id"] or current.get("scope") != SCOPE:
            raise _reconnect("This search needs your current read-only Gmail connection.")

    await check_unfiltered_access()
    token = await access_token(db, cfg, conn)
    try:
        await check_unfiltered_access()
        params = {"maxResults": MAX_RESULTS}
        if query:
            params["q"] = query
        listing = await _gmail(token, "/messages", params)
        messages = []
        for ref in (listing.get("messages") or [])[:MAX_RESULTS]:
            if MESSAGE_ID.match(str(ref.get("id") or "")):
                await check_unfiltered_access()
                messages.append(await _structure(token, ref["id"]))
    except GoogleRefused:
        raise _provider_down("Gmail did not answer. Try the search again.") from None
    done = {(row["message_id"], row["part_id"]): row.get("source_id") async for row in db[IMPORTS].find(
        {"user_id": user["id"], "barn_id": barn_id, "message_id": {"$in": [m["id"] for m in messages]}}, {"_id": 0})}
    results = []
    for message in messages:
        summary = message_summary(message)
        for part in summary["parts"]:
            part["imported_source_id"] = done.get((summary["message_id"], part["part_id"]))
        results.append(summary)
    await check_unfiltered_access()
    return results


# --- import --------------------------------------------------------------------

async def fetch_part(db, cfg: InboxConfig, conn: Dict[str, Any], message_id: str, part_id: str):
    require_ids(message_id, part_id)
    token = await access_token(db, cfg, conn)
    try:
        structure = await _structure(token, message_id)
        meta = {c["part_id"]: c for c in parts_of(structure)}.get(part_id)
        if meta is None:
            raise HTTPException(404, "That part of the message was not found")
        if not meta["importable"]:
            raise HTTPException(422, meta["reason"] or "This part can't be imported")
        part = next(p for p in _walk(structure.get("payload") or {}) if str(p.get("partId") or "") == part_id)
        if meta["kind"] == "attachment":
            attachment_id = str((part.get("body") or {}).get("attachmentId") or "")
            if not _ATTACHMENT_ID.match(attachment_id):
                raise HTTPException(422, "This part can't be imported")
            payload = await _gmail(token, f"/messages/{message_id}/attachments/{attachment_id}")
            data = _b64url_decode(payload.get("data") or "")
        else:
            full = await _gmail(token, f"/messages/{message_id}", {"format": "full"})
            body_part = next((p for p in _walk(full.get("payload") or {}) if str(p.get("partId") or "") == part_id), {})
            data = _b64url_decode((body_part.get("body") or {}).get("data") or "")
    except GoogleRefused:
        raise _provider_down("Gmail did not answer. Nothing was imported; try again.") from None
    if not data or len(data) > MAX_PART_BYTES:
        raise HTTPException(422, "This part is empty or too large to import")
    return message_summary(structure), meta, data


# --- opening an imported PDF (FF-40-R002) ----------------------------------------

SOURCES = "ai_draft_sources"   # routes.ai_assistant.AI_SOURCE_COLLECTION, where import_part writes the source
ORIGINAL_UNAVAILABLE = {"code": "inbox_gmail_original_unavailable",
                        "message": "This imported file isn't available to you here."}


def _original_unavailable(status: int = 404):
    from core.ai_original_sources import PRIVATE_HEADERS
    raise HTTPException(status, dict(ORIGINAL_UNAVAILABLE), headers=dict(PRIVATE_HEADERS))


def _retained_pdf(source: Optional[Dict[str, Any]]) -> bool:
    """A PDF that came from a Gmail import, whose private copy was stored and is still kept."""
    if not source or source.get("deleted_at") or source.get("discarded_at") or source.get("status") != "uploaded":
        return False
    size, digest, key = source.get("byte_size"), source.get("sha256"), source.get("storage_key")
    return ((source.get("origin") or {}).get("kind") == "gmail" and source.get("mime_type") == "application/pdf"
            and isinstance(key, str) and bool(key) and isinstance(size, int) and 0 < size <= MAX_PART_BYTES
            and isinstance(digest, str) and len(digest) == 64)


async def _stored_copy(storage, source: Dict[str, Any]) -> Optional[bytes]:
    """Return the stored bytes if they have a PDF header and match the import's recorded size and digest."""
    try:
        data = (await asyncio.to_thread(storage.read_bytes, key=source["storage_key"],
                                        mime_type=source["mime_type"], max_bytes=source["byte_size"])).bytes_value
    except Exception:   # an unreachable store, or an object longer than recorded; the error goes no further
        return None
    if (not isinstance(data, bytes) or len(data) != source["byte_size"] or not data.startswith(b"%PDF-")
            or hashlib.sha256(data).hexdigest() != source["sha256"]):
        return None
    return data


async def imported_original(db, storage, actor: Dict[str, Any], source_id: str) -> bytes:
    """FF-40-R002: the exact PDF a Gmail import kept, for the person who imported it, in the barn it was imported
    into, with or without a draft (docs/INBOX_GMAIL_IMPORT.md, "Opening an imported PDF"). A read of the stored
    private copy: it writes nothing and contacts neither Google nor an AI provider.

    Authority is the current one, read fresh as the original-source reader reads it (core.ai_workflows.current_actor):
    account and session, membership and AI-draft role in the active barn, and that barn's facility. The lookup is
    scoped to that person and that barn, so anyone else, and the importer working in another barn, finds nothing.
    The source row and the authority are read again after the fetch: access withdrawn, or the source removed,
    replaced or drafted from, while the file was being fetched releases nothing. As there, the rechecks cannot lock
    every account writer against the HTTP delivery itself. A refusal says nothing about the file.
    """
    from core.ai_workflows import current_actor
    user = await current_actor(db, actor)
    query = {"id": source_id, "barn_id": resolve_barn_id(user), "user_id": user["id"]}
    source = await db[SOURCES].find_one(query, {"_id": 0})
    if not _retained_pdf(source):
        _original_unavailable()
    if not storage.configured():
        _original_unavailable(503)
    data = await _stored_copy(storage, source)
    if data is None:
        _original_unavailable(503)
    if await db[SOURCES].find_one(query, {"_id": 0}) != source:
        _original_unavailable(409)
    await current_actor(db, actor)
    return data


# --- recurrence ----------------------------------------------------------------

def recurrence_filters(senders: List[str], subject_contains: Optional[str], has_attachment: bool) -> Dict[str, Any]:
    if not [s for s in senders or [] if s and s.strip()]:
        raise HTTPException(422, "A recurring check needs at least one sender")
    build_query(senders=senders, subject_contains=subject_contains, has_attachment=has_attachment)  # validates
    return {"senders": sorted({s.strip().lower() for s in senders if s.strip()}),
            "subject_contains": (subject_contains or "").strip()[:MAX_SUBJECT] or None,
            "has_attachment": bool(has_attachment)}


async def _memberships_reachable(db, user_id: str) -> None:
    """Raises when the membership store cannot answer."""
    await db["account_memberships"].find_one({"user_id": user_id}, {"_id": 1})


async def recheck_reason(db, conn: Dict[str, Any], user: Optional[Dict[str, Any]], allowed_roles) -> Optional[str]:
    """Why this connection's recurring run must not proceed, or None. Checked before every run.

    The person is rebuilt in the barn they opted in from, the same way a request
    is (core.active_barn): the home barn as is, another barn through its active
    membership and the role that membership gives them.
    """
    if not principal_is_current(user):
        return "principal_not_current"
    rec = conn.get("recurrence") or {}
    acting = dict(user)
    if resolve_barn_id(user) != rec.get("barn_id"):
        try:
            await apply_active_barn(db, acting, rec.get("barn_id"))
        except HTTPException:
            # apply_active_barn reads an unreachable store as "no memberships"; only a store that
            # answers can end a membership. Otherwise this raises and the run is retried.
            await _memberships_reachable(db, user["id"])
            return "barn_membership_ended"
    if acting.get("role") not in allowed_roles:
        return "role_not_allowed"
    if conn.get("status") != "active":
        return "needs_reconnect"
    return None


async def _pause(db, conn: Dict[str, Any], reason: str) -> None:
    await db[CONNECTIONS].update_one({"id": conn["id"]}, {"$set": {
        "recurrence.state": "paused", "recurrence.paused_reason": reason, "updated_at": _iso(_now())}})


async def _run_connection(db, cfg: InboxConfig, conn: Dict[str, Any], allowed_roles, now: datetime) -> str:
    user = await db.users.find_one({"id": conn["user_id"]}, {"_id": 0})
    reason = await recheck_reason(db, conn, user, allowed_roles)
    if reason:
        await _pause(db, conn, reason)
        return "paused"
    rec = conn["recurrence"]
    last = rec.get("last_run_at")
    since = (datetime.fromisoformat(last) if last else now - timedelta(days=1)) - timedelta(days=1)
    query = build_query(senders=rec["filters"]["senders"], subject_contains=rec["filters"].get("subject_contains"),
                        has_attachment=rec["filters"].get("has_attachment", False), after=since.date().isoformat())
    try:
        token = await access_token(db, cfg, conn)
    except HTTPException as exc:
        if exc.status_code == 409:  # Google refused the token or the scope: the person must reconnect
            await _pause(db, conn, "needs_reconnect")
            return "paused"
        return "retry"  # transient: the next run retries from the same point
    try:
        listing = await _gmail(token, "/messages", {"q": query, "maxResults": MAX_RESULTS})
        found = 0
        for ref in (listing.get("messages") or [])[:MAX_RESULTS]:
            message_id = str(ref.get("id") or "")
            if not MESSAGE_ID.match(message_id) or await db[IMPORTS].find_one(
                    {"user_id": conn["user_id"], "message_id": message_id}, {"_id": 1}):
                continue
            summary = message_summary(await _structure(token, message_id))
            try:
                await db[CANDIDATES].insert_one({
                    "id": f"inbox_cand_{uuid.uuid4().hex}", "connection_id": conn["id"],
                    "user_id": conn["user_id"], "barn_id": rec["barn_id"], **summary, "status": "pending",
                    "found_at": _iso(now), "expires_at": _iso(now + CANDIDATE_TTL),
                    "expires_at_dt": now + CANDIDATE_TTL})
                found += 1
            except DuplicateKeyError:
                continue
    except GoogleRefused:
        return "retry"
    # A disconnect or revocation during this pass removes what the pass just added.
    if not await db[CONNECTIONS].find_one({"id": conn["id"], "status": "active"}, {"_id": 1}):
        await db[CANDIDATES].delete_many({"connection_id": conn["id"]})
        return "gone"
    await db[CONNECTIONS].update_one({"id": conn["id"]}, {"$set": {
        "recurrence.last_run_at": _iso(now), "recurrence.last_found": found, "recurrence.consecutive_failures": 0,
        "recurrence.last_truncated": bool(listing.get("nextPageToken")), "updated_at": _iso(now)}})
    return f"found:{found}"


async def run_recurrence_once(db, allowed_roles, *, now: Optional[datetime] = None) -> Dict[str, int]:
    """One pass over opted-in connections. A no-op while the feature is off or unconfigured:
    nothing is paused or deleted, so switching off and on again changes no one's opt-in."""
    counts = {"checked": 0, "paused": 0, "found": 0, "retry": 0}
    cfg = config()
    if not hlc_features.enabled(FEATURE) or cfg is None:
        return counts
    now = now or _now()
    await db[CANDIDATES].delete_many({"expires_at": {"$lte": _iso(now)}})
    async for conn in db[CONNECTIONS].find({"recurrence.enabled": True, "recurrence.state": "on"}, {"_id": 0}):
        counts["checked"] += 1
        try:
            outcome = await _run_connection(db, cfg, conn, allowed_roles, now)
        except Exception as exc:  # one connection never stops the pass; no traceback (it could carry a token)
            logger.warning("Inbox recurrence: connection %s skipped (%s)", conn.get("id"), type(exc).__name__)
            outcome = "retry"
        if outcome == "retry":
            failures = int((conn.get("recurrence") or {}).get("consecutive_failures") or 0) + 1
            if failures >= MAX_CONSECUTIVE_FAILURES:  # a fault that never clears pauses visibly, not forever silently
                await _pause(db, conn, "repeated_failure")
                outcome = "paused"
            else:
                await db[CONNECTIONS].update_one({"id": conn["id"]},
                                                 {"$set": {"recurrence.consecutive_failures": failures}})
        if outcome == "paused":
            counts["paused"] += 1
        elif outcome == "retry":
            counts["retry"] += 1
        elif outcome.startswith("found:"):
            counts["found"] += int(outcome.split(":", 1)[1])
    return counts
