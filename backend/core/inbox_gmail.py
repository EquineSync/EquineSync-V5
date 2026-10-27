"""FF-05-R009: optional Gmail inbox import (founder decision 27 Oct 2026, row 8).

Contract: docs/INBOX_GMAIL_IMPORT.md. Read-only Gmail access per person;
search is started by the person; import turns one chosen part into a private
AI source so the existing draft review applies; the recurring check is a
separate opt-in that only lists candidates. Nothing here becomes an official
record. Refresh tokens are sealed with their own keyring; access tokens are
never stored.
"""
from __future__ import annotations

import base64
import hashlib
import json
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
MAX_RESULTS = 25
MAX_SENDERS = 10
MAX_SUBJECT = 100
# Parts a person may import; the AI source rules (type, size) apply again on import.
IMPORTABLE_MIME = {"application/pdf", "image/jpeg", "image/png", "image/webp", "text/plain", "text/csv"}
# Source types an inbox part may become; owning-workspace types are excluded as in the upload route.
EXCLUDED_SOURCE_TYPES = {"billing_context", "care_checklist", "shift_briefing"}
RECHECK_REASONS = ("principal_not_current", "role_not_allowed", "barn_changed", "feature_off",
                   "not_configured", "needs_reconnect", "scope_missing")

_SENDER = re.compile(r"^(?:[A-Za-z0-9._%+\-]+)?@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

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

def config(env: Optional[Mapping[str, str]] = None) -> Optional[Dict[str, Any]]:
    """The OAuth client and token keyring, or None when anything is missing or invalid."""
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
    return {"client_id": client_id, "client_secret": secret, "redirect_uri": redirect,
            "active_key": active, "keys": keys}


def availability(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    if not hlc_features.enabled(FEATURE, env):
        return {"available": False, "reason": "Gmail import is not switched on in this environment."}
    if config(env) is None:
        return {"available": False, "reason": "Gmail import is switched on but not configured here."}
    return {"available": True, "reason": None}


def require_available() -> Dict[str, Any]:
    if not hlc_features.enabled(FEATURE):
        raise HTTPException(404, "Not found")
    cfg = config()
    if cfg is None:
        raise HTTPException(503, {"code": "inbox_not_configured",
                                  "message": "Gmail import is switched on but not configured here."})
    return cfg


# --- token sealing -------------------------------------------------------------

def _aad(conn: Dict[str, Any], key_id: str) -> bytes:
    return _canonical({"purpose": "inbox-gmail-refresh-token", "key_id": key_id, "id": conn["id"],
                       "user_id": conn["user_id"], "account_email": conn["account_email"], "scope": conn["scope"]})


def seal_token(cfg: Dict[str, Any], conn: Dict[str, Any], token: str) -> Dict[str, str]:
    key_id = cfg["active_key"]
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(cfg["keys"][key_id]).encrypt(nonce, token.encode("utf-8"), _aad(conn, key_id))
    return {"key_id": key_id, "nonce": _b64url(nonce), "ciphertext": _b64url(sealed)}


def open_token(cfg: Dict[str, Any], conn: Dict[str, Any]) -> str:
    envelope = conn.get("refresh_token_envelope") or {}
    key = cfg["keys"].get(envelope.get("key_id") or "")
    if key is None:
        raise HTTPException(409, {"code": "inbox_reconnect_required",
                                  "message": "This Gmail connection can't be read here. Connect Gmail again."})
    try:
        plain = AESGCM(key).decrypt(_b64url_decode(envelope["nonce"]), _b64url_decode(envelope["ciphertext"]),
                                    _aad(conn, envelope["key_id"]))
    except (InvalidTag, KeyError, ValueError):
        raise HTTPException(409, {"code": "inbox_reconnect_required",
                                  "message": "This Gmail connection can't be read here. Connect Gmail again."}) from None
    return plain.decode("utf-8")


# --- Google calls --------------------------------------------------------------

class GoogleRefused(Exception):
    def __init__(self, status: int, error: str):
        super().__init__(error)
        self.status, self.error = status, error


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=20.0, transport=_transport)


async def _token_request(data: Dict[str, str]) -> Dict[str, Any]:
    async with _client() as client:
        resp = await client.post(TOKEN_URL, data=data)
    body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    if resp.status_code != 200:
        raise GoogleRefused(resp.status_code, str(body.get("error") or "token_error"))
    return body


async def _gmail(access_token: str, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    async with _client() as client:
        resp = await client.get(GMAIL_URL + path, params=params,
                                headers={"Authorization": "Bearer " + access_token})
    if resp.status_code != 200:
        raise GoogleRefused(resp.status_code, "gmail_error")
    return resp.json()


async def revoke(token: str) -> bool:
    try:
        async with _client() as client:
            resp = await client.post(REVOKE_URL, data={"token": token})
        return resp.status_code == 200
    except httpx.HTTPError:
        return False


async def access_token(db, cfg: Dict[str, Any], conn: Dict[str, Any]) -> str:
    """A fresh access token; a refused refresh marks the connection for reconnect."""
    try:
        body = await _token_request({"grant_type": "refresh_token", "refresh_token": open_token(cfg, conn),
                                     "client_id": cfg["client_id"], "client_secret": cfg["client_secret"]})
    except GoogleRefused as exc:
        if exc.error in {"invalid_grant", "unauthorized_client"}:
            await db[CONNECTIONS].update_one({"id": conn["id"]}, {"$set": {
                "status": "needs_reconnect", "status_reason": exc.error, "updated_at": _iso(_now())}})
            raise HTTPException(409, {"code": "inbox_reconnect_required",
                                      "message": "Google no longer accepts this connection. Connect Gmail again."}) from None
        raise HTTPException(502, {"code": "inbox_provider_unavailable",
                                  "message": "Gmail did not answer. Nothing was changed; try again."}) from None
    granted = set((body.get("scope") or SCOPE).split())
    if SCOPE not in granted:
        await db[CONNECTIONS].update_one({"id": conn["id"]}, {"$set": {
            "status": "needs_reconnect", "status_reason": "scope_missing", "updated_at": _iso(_now())}})
        raise HTTPException(409, {"code": "inbox_reconnect_required",
                                  "message": "Read-only Gmail access is no longer granted. Connect Gmail again."})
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
                           "last_found": rec.get("last_found")}}


async def ensure_indexes(db) -> None:
    await db[CONNECTIONS].create_index("user_id", unique=True)
    await db[STATES].create_index("id", unique=True)
    await db[IMPORTS].create_index([("user_id", 1), ("barn_id", 1), ("message_id", 1), ("part_id", 1)], unique=True)
    await db[CANDIDATES].create_index([("connection_id", 1), ("message_id", 1)], unique=True)


async def start(db, cfg: Dict[str, Any], user: Dict[str, Any], barn_id: str) -> Dict[str, Any]:
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    now = _now()
    await db[STATES].insert_one({"id": _sha(state), "user_id": user["id"], "barn_id": barn_id,
                                 "verifier": verifier, "created_at": _iso(now),
                                 "expires_at": _iso(now + STATE_TTL), "used": False})
    params = {"client_id": cfg["client_id"], "redirect_uri": cfg["redirect_uri"], "response_type": "code",
              "scope": SCOPE, "access_type": "offline", "prompt": "consent", "include_granted_scopes": "false",
              "state": state, "code_challenge": _b64url(hashlib.sha256(verifier.encode("ascii")).digest()),
              "code_challenge_method": "S256"}
    return {"authorization_url": AUTH_URL + "?" + urlencode(params),
            "expires_in_seconds": int(STATE_TTL.total_seconds())}


async def complete(db, cfg: Dict[str, Any], user: Dict[str, Any], code: str, state: str) -> Dict[str, Any]:
    now = _now()
    row = await db[STATES].find_one_and_update(
        {"id": _sha(state), "used": False, "expires_at": {"$gt": _iso(now)}},
        {"$set": {"used": True, "used_at": _iso(now)}})
    if not row or row["user_id"] != user["id"]:
        raise HTTPException(400, {"code": "inbox_state_invalid",
                                  "message": "This Gmail sign-in has expired or belongs to another session. Start again."})
    try:
        body = await _token_request({"grant_type": "authorization_code", "code": code,
                                     "client_id": cfg["client_id"], "client_secret": cfg["client_secret"],
                                     "redirect_uri": cfg["redirect_uri"], "code_verifier": row["verifier"]})
    except GoogleRefused:
        raise HTTPException(400, {"code": "inbox_code_refused",
                                  "message": "Google did not accept this sign-in. Start again."}) from None
    refresh = body.get("refresh_token")
    if SCOPE not in set((body.get("scope") or "").split()) or not refresh:
        if refresh or body.get("access_token"):
            await revoke(refresh or body["access_token"])
        raise HTTPException(400, {"code": "inbox_scope_not_granted",
                                  "message": "Read-only Gmail access was not granted, so nothing was connected."})
    try:
        profile = await _gmail(body["access_token"], "/profile")
    except GoogleRefused:
        await revoke(refresh)
        raise HTTPException(502, {"code": "inbox_provider_unavailable",
                                  "message": "Gmail did not answer. Nothing was connected; try again."}) from None
    previous = await db[CONNECTIONS].find_one({"user_id": user["id"]}, {"_id": 0})
    conn = {"id": f"inbox_{uuid.uuid4().hex}", "user_id": user["id"], "provider": "gmail",
            "account_email": str(profile.get("emailAddress") or "").lower(), "scope": SCOPE,
            "status": "active", "status_reason": None, "connected_at": _iso(now), "updated_at": _iso(now),
            "connected_barn_id": row["barn_id"], "recurrence": {"enabled": False, "state": "off"}}
    conn["refresh_token_envelope"] = seal_token(cfg, conn, refresh)
    await db[CONNECTIONS].replace_one({"user_id": user["id"]}, conn, upsert=True)
    if previous:
        # One connection per person: the replaced token is revoked and its candidates go with it.
        try:
            await revoke(open_token(cfg, previous))
        except HTTPException:
            pass
        await db[CANDIDATES].delete_many({"connection_id": previous["id"]})
    return conn


async def current_connection(db, user: Dict[str, Any], *, active: bool = True) -> Dict[str, Any]:
    conn = await db[CONNECTIONS].find_one({"user_id": user["id"]}, {"_id": 0})
    if not conn:
        raise HTTPException(404, {"code": "inbox_not_connected", "message": "Gmail is not connected."})
    if active and conn["status"] != "active":
        raise HTTPException(409, {"code": "inbox_reconnect_required",
                                  "message": "This Gmail connection needs to be connected again."})
    return conn


async def disconnect(db, cfg: Optional[Dict[str, Any]], user: Dict[str, Any]) -> Dict[str, Any]:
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


# --- search --------------------------------------------------------------------

def _clean_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise HTTPException(422, "Dates must be YYYY-MM-DD") from None


def build_query(*, senders: Optional[List[str]] = None, after: Optional[str] = None, before: Optional[str] = None,
                has_attachment: bool = False, subject_contains: Optional[str] = None) -> str:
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
    if not terms:
        raise HTTPException(422, "Choose at least one filter")
    return " ".join(terms)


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
        if filename and body.get("attachmentId"):
            kind = "attachment"
        elif mime == "text/plain" and not filename and body.get("data"):
            kind = "body"
        else:
            continue
        importable = mime in IMPORTABLE_MIME
        out.append({"part_id": str(part.get("partId") or ""), "kind": kind, "filename": filename[:200] or None,
                    "mime_type": mime, "size": int(body.get("size") or 0), "importable": importable,
                    "reason": None if importable else "This file type can't be imported."})
    return out


def message_summary(message: Dict[str, Any]) -> Dict[str, Any]:
    internal = message.get("internalDate")
    return {"message_id": message["id"], "thread_id": message.get("threadId"),
            "from": _header(message, "from"), "sender": _sender_address(_header(message, "from")),
            "subject": _header(message, "subject"),
            "date": (datetime.fromtimestamp(int(internal) / 1000, timezone.utc).isoformat() if internal else None),
            "parts": parts_of(message)}


async def search(db, cfg: Dict[str, Any], user: Dict[str, Any], barn_id: str, query: str) -> List[Dict[str, Any]]:
    conn = await current_connection(db, user)
    token = await access_token(db, cfg, conn)
    try:
        listing = await _gmail(token, "/messages", {"q": query, "maxResults": MAX_RESULTS})
        messages = [await _gmail(token, f"/messages/{ref['id']}", {"format": "full"})
                    for ref in (listing.get("messages") or [])[:MAX_RESULTS]]
    except GoogleRefused:
        raise HTTPException(502, {"code": "inbox_provider_unavailable",
                                  "message": "Gmail did not answer. Try the search again."}) from None
    done = {(row["message_id"], row["part_id"]): row.get("source_id") async for row in db[IMPORTS].find(
        {"user_id": user["id"], "barn_id": barn_id, "message_id": {"$in": [m["id"] for m in messages]}}, {"_id": 0})}
    results = []
    for message in messages:
        summary = message_summary(message)
        for part in summary["parts"]:
            part["imported_source_id"] = done.get((summary["message_id"], part["part_id"]))
        results.append(summary)
    return results


# --- import --------------------------------------------------------------------

async def fetch_part(db, cfg: Dict[str, Any], conn: Dict[str, Any], message_id: str, part_id: str):
    token = await access_token(db, cfg, conn)
    try:
        message = await _gmail(token, f"/messages/{message_id}", {"format": "full"})
        part = next((p for p in _walk(message.get("payload") or {}) if str(p.get("partId") or "") == part_id), None)
        if part is None:
            raise HTTPException(404, "That part of the message was not found")
        candidates = {c["part_id"]: c for c in parts_of(message)}
        meta = candidates.get(part_id)
        if meta is None or not meta["importable"]:
            raise HTTPException(422, "This part can't be imported")
        body = part.get("body") or {}
        if meta["kind"] == "attachment":
            attachment = await _gmail(token, f"/messages/{message_id}/attachments/{body['attachmentId']}")
            data = _b64url_decode(attachment.get("data") or "")
        else:
            data = _b64url_decode(body.get("data") or "")
    except GoogleRefused:
        raise HTTPException(502, {"code": "inbox_provider_unavailable",
                                  "message": "Gmail did not answer. Nothing was imported; try again."}) from None
    return message_summary(message), meta, data


# --- recurrence ----------------------------------------------------------------

def recurrence_filters(senders: List[str], subject_contains: Optional[str], has_attachment: bool) -> Dict[str, Any]:
    if not [s for s in senders or [] if s and s.strip()]:
        raise HTTPException(422, "A recurring check needs at least one sender")
    build_query(senders=senders, subject_contains=subject_contains, has_attachment=has_attachment)  # validates
    return {"senders": sorted({s.strip().lower() for s in senders if s.strip()}),
            "subject_contains": (subject_contains or "").strip()[:MAX_SUBJECT] or None,
            "has_attachment": bool(has_attachment)}


def recheck_reason(conn: Dict[str, Any], user: Optional[Dict[str, Any]], allowed_roles,
                   env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Why a recurring run must not proceed, or None. Checked before every run."""
    if not hlc_features.enabled(FEATURE, env):
        return "feature_off"
    if config(env) is None:
        return "not_configured"
    if not principal_is_current(user):
        return "principal_not_current"
    if (user or {}).get("role") not in allowed_roles:
        return "role_not_allowed"
    if (user or {}).get("barn_id") != (conn.get("recurrence") or {}).get("barn_id"):
        return "barn_changed"
    if conn.get("status") != "active":
        return "needs_reconnect"
    return None


async def _pause(db, conn: Dict[str, Any], reason: str) -> None:
    await db[CONNECTIONS].update_one({"id": conn["id"]}, {"$set": {
        "recurrence.state": "paused", "recurrence.paused_reason": reason, "updated_at": _iso(_now())}})


async def run_recurrence_once(db, allowed_roles, *, now: Optional[datetime] = None) -> Dict[str, int]:
    """One pass over opted-in connections: recheck, list new matching messages, keep metadata only."""
    now = now or _now()
    await db[CANDIDATES].delete_many({"expires_at": {"$lte": _iso(now)}})
    counts = {"checked": 0, "paused": 0, "found": 0}
    async for conn in db[CONNECTIONS].find({"recurrence.enabled": True, "recurrence.state": "on"}, {"_id": 0}):
        counts["checked"] += 1
        user = await db.users.find_one({"id": conn["user_id"]}, {"_id": 0})
        reason = recheck_reason(conn, user, allowed_roles)
        if reason:
            await _pause(db, conn, reason)
            counts["paused"] += 1
            continue
        rec = conn["recurrence"]
        last = rec.get("last_run_at")
        since = (datetime.fromisoformat(last) if last else now - timedelta(days=1)) - timedelta(days=1)
        query = build_query(senders=rec["filters"]["senders"], subject_contains=rec["filters"].get("subject_contains"),
                            has_attachment=rec["filters"].get("has_attachment", False),
                            after=since.date().isoformat())
        try:
            token = await access_token(db, config(), conn)
            listing = await _gmail(token, "/messages", {"q": query, "maxResults": MAX_RESULTS})
            found = 0
            for ref in (listing.get("messages") or [])[:MAX_RESULTS]:
                if await db[IMPORTS].find_one({"user_id": conn["user_id"], "message_id": ref["id"]}, {"_id": 1}):
                    continue
                summary = message_summary(await _gmail(token, f"/messages/{ref['id']}", {"format": "full"}))
                try:
                    await db[CANDIDATES].insert_one({
                        "id": f"inbox_cand_{uuid.uuid4().hex}", "connection_id": conn["id"],
                        "user_id": conn["user_id"], "barn_id": rec["barn_id"], **summary,
                        "status": "pending", "found_at": _iso(now), "expires_at": _iso(now + CANDIDATE_TTL)})
                    found += 1
                except DuplicateKeyError:
                    continue
        except HTTPException as exc:
            if exc.status_code == 409:  # Google refused the token or the scope: the person must reconnect
                await _pause(db, conn, "needs_reconnect")
                counts["paused"] += 1
            continue  # otherwise transient: the next run retries from the same point
        except GoogleRefused:
            continue
        await db[CONNECTIONS].update_one({"id": conn["id"]}, {"$set": {
            "recurrence.last_run_at": _iso(now), "recurrence.last_found": found, "updated_at": _iso(now)}})
        counts["found"] += found
    return counts
