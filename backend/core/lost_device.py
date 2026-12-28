"""FF-39-R009: a lost device, and FF-39-R012's sign-out part: ending a device's push.

Reporting a device lost ends every session (as sign out everywhere does: each device is refused on its next
request) and asks that one device to clear what the app keeps on it. The device can only be asked when it next
connects, so the request is a record of its own, apart from the sign-out:

- ``pending`` from the report until the device confirms. Until then a copy may remain on it, and the screen says so.
- ``cleared`` once the device itself confirms. Nothing else marks it cleared, so this is never a remote erase.

The device proves it is the one asked with the refresh token it still holds. That token no longer renews a
session; it is only compared, as a hash, with the token the report named (or one that token was renewed into).
Answers never tell a token that was not asked apart from one that does not exist.

Sign out everywhere and a lost report also stop push to every device of the person (``end_push``); signing out
one device already stops that device's push (``notifications.disable_push_tokens``).
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

from fastapi import HTTPException

from core.privileged_session import STRONG_FACTORS, holds_platform_role
from core.session_epochs import epoch

REQUESTS = "device_clear_requests"
PUSH_TOKENS = "push_device_tokens"   # notifications.PUSH_TOKEN_COLLECTION
HINT_LENGTH = 16
LINEAGE_STEPS = 3   # renewals walked back from the token a device presents
FORWARD_STEPS = 2   # and forward, for a device whose renewal answer was lost
FOLLOW_STEPS = 5    # renewals a report follows from the row the list showed
# A session ended for every device at once (sign out everywhere, a lost report, a password reset or a second factor
# turned off) keeps this reason, so its device can still be reported lost: what it keeps stays on it, locked.
ALL_SESSIONS_ENDED = "all_sessions_ended"
LISTED_REQUESTS = 20
# A report signs out every device and asks one to clear what it keeps, so it needs a sign-in this recent; where the
# account has a second factor, a sign-in that used it (a remembered device skipped it, so it does not count).
RECENT_SIGN_IN = timedelta(minutes=15)
SIGN_IN_AGAIN = "Sign in again to report a device lost."
RECENT_SIGN_IN_REQUIRED = "recent_sign_in_required"

# FF-03-R003 (IDENTITY_FEATURES=session_details): each device also says when it signed in, how, and when it signs out if
# it isn't used. How comes from a closed list of the sign-in's factors (core/privileged_session's ``amr``): the first
# factor, then the second; any other is left out. No address is ever served.
ENV_VAR = "IDENTITY_FEATURES"
DETAILS_FEATURE = "session_details"
FIRST_FACTORS = ("pwd", "google")
SECOND_FACTORS = ("otp", "recovery", "device")


def details_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return DETAILS_FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def _details(row: dict, user: dict) -> dict:
    """When this device signed in (its session's ``auth_time``, kept through renewals; the row's own start when the
    session carries none), with which factors, and, but for a platform role holder, when it ends unless renewed. A
    platform role's privileged session ends sooner, by its own idle and absolute limits, and the admin session bar
    says when, so no date is given that might not hold."""
    claims = row.get("session_claims") if isinstance(row.get("session_claims"), dict) else {}
    began = claims.get("auth_time") if isinstance(claims.get("auth_time"), str) else row.get("created_at")
    amr = claims.get("amr") if isinstance(claims.get("amr"), list) else []
    factors = [f for f in FIRST_FACTORS if f in amr] + [f for f in SECOND_FACTORS if f in amr]
    out = {"signed_in_at": began, "signed_in_with": factors}
    if not holds_platform_role(user):
        out["ends_at"] = row.get("expires_at")
    return out


_SYSTEMS = (
    (re.compile(r"iPhone"), "iPhone"), (re.compile(r"iPad"), "iPad"), (re.compile(r"Android"), "Android"),
    (re.compile(r"CrOS"), "Chromebook"), (re.compile(r"Macintosh|Mac OS X"), "Mac"), (re.compile(r"Windows"), "Windows"),
    (re.compile(r"Linux"), "Linux"),
)
_BROWSERS = (
    (re.compile(r"Edg(e|A|iOS)?/"), "Edge"), (re.compile(r"OPR/"), "Opera"), (re.compile(r"Firefox/|FxiOS/"), "Firefox"),
    (re.compile(r"Chrome/|CriOS/"), "Chrome"), (re.compile(r"Safari/"), "Safari"),
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def device_label(user_agent: Optional[str]) -> str:
    """A name a person can recognise their device by, from the browser's own description of itself."""
    ua = user_agent or ""
    system = next((name for pattern, name in _SYSTEMS if pattern.search(ua)), None)
    if not system:
        return "Unknown device"
    # The phone app's web view names no browser (iOS), or marks itself as one (Android's "; wv").
    if "; wv)" in ua:
        return f"App on {system}"
    browser = next((name for pattern, name in _BROWSERS if pattern.search(ua)), None)
    return f"{browser} on {system}" if browser else f"App on {system}"


def _live(row: dict, now: datetime) -> bool:
    try:
        return datetime.fromisoformat(row["expires_at"]) > now
    except (KeyError, TypeError, ValueError):
        return False


def _signed_in(row: dict, user: dict) -> bool:
    if row.get("revoked") or row.get("revoked_at"):
        return False
    try:
        return epoch(row.get("session_version", 0)) == epoch(user.get("session_version", 0))
    except ValueError:
        return False


# A device's current row: not renewed, not expired, and either still signed in or ended with every other session.
_REPORTABLE = {"rotated_to": None, "$or": [{"revoked": False}, {"revoked_reason": ALL_SESSIONS_ENDED}]}


async def live_sessions(db, user: dict) -> list:
    """Each device the person signed in on in the last 30 days: the refresh token it holds now. A renewal replaces
    the row, so ``active_at`` is when the device last signed in or renewed. ``signed_in`` is false once its session
    was ended with every other one: it can still be reported lost. ``hint`` is the start of the token's hash, so a
    device can find its own row."""
    now = datetime.now(timezone.utc)
    rows = await db.refresh_tokens.find(
        {"user_id": user["id"], **_REPORTABLE},
        {"_id": 0, "id": 1, "token_hash": 1, "user_agent": 1, "created_at": 1, "expires_at": 1, "revoked": 1,
         "revoked_at": 1, "session_version": 1, "session_claims": 1},
    ).sort("created_at", -1).to_list(50)
    details = details_enabled()
    return [{"id": row["id"], "label": device_label(row.get("user_agent")), "active_at": row.get("created_at"),
             "signed_in": _signed_in(row, user), "hint": row["token_hash"][:HINT_LENGTH],
             **(_details(row, user) if details else {})}
            for row in rows if row.get("id") and _live(row, now)]


def _view(request: dict) -> dict:
    return {"id": request["id"], "label": request["label"], "state": request["state"],
            "requested_at": request["requested_at"], "cleared_at": request.get("cleared_at")}


# FF-03-R003 (2), with session_details: the devices remembered for two-step sign-in, which skip the code until their
# date (routes/auth._remember_device; core/mfa.TRUSTED_DEVICE_DAYS). Each is named by an id derived from its digest, so
# the list never serves the digest the sign-in compares, nor the address the entry keeps. Signing out everywhere, a
# password reset, turning the second factor off and enrolling again each forget them all.
REMEMBERED_ID_LENGTH = 16


def remembered_id(digest: str) -> str:
    return hashlib.sha256(("remembered-device:" + digest).encode()).hexdigest()[:REMEMBERED_ID_LENGTH]


def remembered_devices(user: Mapping[str, Any], now: Optional[datetime] = None) -> list:
    """The account's remembered devices that haven't expired, newest first: id, label, when and until when."""
    stamp = (now or datetime.now(timezone.utc)).isoformat()
    rows = [d for d in (user.get("mfa_trusted_devices") or [])
            if isinstance(d, dict) and isinstance(d.get("hash"), str) and d["hash"]
            and isinstance(d.get("expires_at"), str) and d["expires_at"] > stamp]
    rows.sort(key=lambda d: d.get("created_at") or "", reverse=True)
    return [{"id": remembered_id(d["hash"]), "label": device_label(d.get("user_agent")),
             "remembered_at": d.get("created_at"), "until": d["expires_at"]} for d in rows]


async def clearing_requests(db, user_id: str) -> list:
    rows = await db[REQUESTS].find({"user_id": user_id}, {"_id": 0}).sort("requested_at", -1).to_list(LISTED_REQUESTS)
    return [_view(row) for row in rows]


async def _current_row(db, user_id: str, session_id: str) -> Optional[dict]:
    """The row the list showed, or the row it was renewed into since: a device renews every few hours."""
    fields = {"_id": 0, "id": 1, "token_hash": 1, "user_agent": 1, "expires_at": 1, "rotated_to": 1, "revoked": 1,
              "revoked_reason": 1}
    row = await db.refresh_tokens.find_one({"id": session_id, "user_id": user_id}, fields)
    for _ in range(FOLLOW_STEPS):
        if not row or not row.get("rotated_to"):
            break
        row = await db.refresh_tokens.find_one({"id": row["rotated_to"], "user_id": user_id}, fields)
    reportable = row and not row.get("rotated_to") and (not row.get("revoked") or row.get("revoked_reason") == ALL_SESSIONS_ENDED)
    return row if reportable and _live(row, datetime.now(timezone.utc)) else None


def require_recent_sign_in(user: Mapping[str, Any], claims: Optional[Mapping[str, Any]],
                           now: Optional[datetime] = None) -> None:
    """Refuse a report unless the token comes from a sign-in in the last ``RECENT_SIGN_IN``. The time and factors are
    the sign-in's own (``auth_time``, ``amr``): a refresh carries them forward unchanged, and a token without a time
    counts as not recent. Checked before the device is looked up, so the refusal says nothing about the list."""
    claims = claims or {}
    try:
        signed_in = datetime.fromisoformat(str(claims.get("auth_time")))
    except ValueError:
        signed_in = None
    if signed_in is not None and signed_in.tzinfo is None:
        signed_in = None
    recent = signed_in is not None and (now or datetime.now(timezone.utc)) - signed_in <= RECENT_SIGN_IN
    factors = {str(a) for a in (claims.get("amr") or [])}
    proven = not user.get("mfa_enabled") or bool(STRONG_FACTORS & factors)
    if not (recent and proven):
        from core.paywall_gate import REFUSAL_CODE_HEADER   # the app's refusal-code header, readable by the browser
        raise HTTPException(403, SIGN_IN_AGAIN, headers={REFUSAL_CODE_HEADER: RECENT_SIGN_IN_REQUIRED})


async def ask_to_clear(db, user_id: str, session_id: str, current_refresh: Optional[str]) -> dict:
    """Record the request for one of the person's devices. Ending the sessions is the caller's next step, so the
    request exists before the device is first refused. Reporting a device twice keeps one request."""
    row = await _current_row(db, user_id, session_id)
    if not row:
        raise HTTPException(404, "That device isn't on your list any more.")
    if current_refresh and _hash(current_refresh) == row["token_hash"]:
        raise HTTPException(409, "This is the device you are using.")
    asked = await db[REQUESTS].find_one({"user_id": user_id, "token_hash": row["token_hash"], "state": "pending"}, {"_id": 0})
    if asked:
        return _view(asked)
    request = {"id": secrets.token_urlsafe(12), "user_id": user_id, "token_hash": row["token_hash"],
               "label": device_label(row.get("user_agent")), "state": "pending", "requested_at": _now(),
               "cleared_at": None}
    await db[REQUESTS].insert_one(dict(request))
    return _view(request)


async def _lineage(db, raw: str) -> list:
    """The presented token's hash, the hashes of the tokens it was renewed from (a device that renewed in the moment
    it was reported holds a successor of the token the report named), and of the tokens it was renewed into (a
    device whose renewal answer was lost still holds the one before)."""
    first = await db.refresh_tokens.find_one({"token_hash": _hash(raw)}, {"_id": 0, "id": 1, "rotated_to": 1})
    hashes = [_hash(raw)]
    row = first
    for _ in range(LINEAGE_STEPS):
        if not row or not row.get("id"):
            break
        row = await db.refresh_tokens.find_one({"rotated_to": row["id"]}, {"_id": 0, "id": 1, "token_hash": 1})
        if row and row.get("token_hash"):
            hashes.append(row["token_hash"])
    row = first
    for _ in range(FORWARD_STEPS):
        if not row or not row.get("rotated_to"):
            break
        row = await db.refresh_tokens.find_one({"id": row["rotated_to"]}, {"_id": 0, "id": 1, "token_hash": 1, "rotated_to": 1})
        if row and row.get("token_hash"):
            hashes.append(row["token_hash"])
    return hashes


async def pending_for(db, raw: str) -> Optional[dict]:
    if not raw:
        return None
    return await db[REQUESTS].find_one({"token_hash": {"$in": await _lineage(db, raw)}, "state": "pending"}, {"_id": 0})


async def ask_again(db, raw: str) -> bool:
    """Whether a device that was not asked should keep its question for the next start: its session ended with every
    other one, and the row can still be reported (not renewed, not expired), and it has not cleared already. Such a
    device is signed out and may connect again only before its owner reports it; it keeps the token so that a later
    report still reaches it."""
    if not raw:
        return False
    lineage = await _lineage(db, raw)
    if await db[REQUESTS].find_one({"token_hash": {"$in": lineage}, "state": "cleared"}, {"_id": 1}):
        return False
    rows = await db.refresh_tokens.find(
        {"token_hash": {"$in": lineage}, "rotated_to": None, "revoked_reason": ALL_SESSIONS_ENDED},
        {"_id": 0, "expires_at": 1}).to_list(len(lineage))
    now = datetime.now(timezone.utc)
    return any(_live(row, now) for row in rows)


async def confirm_cleared(db, raw: str) -> Optional[dict]:
    """The device says it cleared: mark its pending requests (one report, or the same device reported twice), once."""
    if not raw:
        return None
    lineage = await _lineage(db, raw)
    request = await db[REQUESTS].find_one({"token_hash": {"$in": lineage}, "state": "pending"}, {"_id": 0})
    if not request:
        return None
    done = await db[REQUESTS].update_many({"user_id": request["user_id"], "token_hash": {"$in": lineage}, "state": "pending"},
                                          {"$set": {"state": "cleared", "cleared_at": _now()}})
    return request if done.modified_count else None


async def end_push(db, user_id: str, reason: str) -> int:
    now = _now()
    result = await db[PUSH_TOKENS].update_many(
        {"user_id": user_id, "enabled": True},
        {"$set": {"enabled": False, "disabled_at": now, "disabled_reason": reason, "updated_at": now}})
    return result.modified_count


async def ensure_lost_device_indexes(db):
    await db[REQUESTS].create_index([("token_hash", 1), ("state", 1)])
    await db[REQUESTS].create_index([("user_id", 1), ("requested_at", -1)])
    await db.refresh_tokens.create_index([("rotated_to", 1)])
