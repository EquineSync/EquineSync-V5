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
import re
import secrets
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException

REQUESTS = "device_clear_requests"
PUSH_TOKENS = "push_device_tokens"   # notifications.PUSH_TOKEN_COLLECTION
HINT_LENGTH = 16
LINEAGE_STEPS = 3   # renewals walked back from the token a device presents
LISTED_REQUESTS = 20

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


async def live_sessions(db, user_id: str) -> list:
    """Each signed-in device: the refresh token it holds now. A renewal replaces the row, so ``active_at`` is when
    the device last signed in or renewed. ``hint`` is the start of the token's hash, so a device can find its own row."""
    now = datetime.now(timezone.utc)
    rows = await db.refresh_tokens.find(
        {"user_id": user_id, "revoked": False, "rotated_to": None},
        {"_id": 0, "id": 1, "token_hash": 1, "user_agent": 1, "created_at": 1, "expires_at": 1},
    ).sort("created_at", -1).to_list(50)
    return [{"id": row["id"], "label": device_label(row.get("user_agent")), "active_at": row.get("created_at"),
             "hint": row["token_hash"][:HINT_LENGTH]} for row in rows if row.get("id") and _live(row, now)]


def _view(request: dict) -> dict:
    return {"id": request["id"], "label": request["label"], "state": request["state"],
            "requested_at": request["requested_at"], "cleared_at": request.get("cleared_at")}


async def clearing_requests(db, user_id: str) -> list:
    rows = await db[REQUESTS].find({"user_id": user_id}, {"_id": 0}).sort("requested_at", -1).to_list(LISTED_REQUESTS)
    return [_view(row) for row in rows]


async def ask_to_clear(db, user_id: str, session_id: str, current_refresh: Optional[str]) -> dict:
    """Record the request for one of the person's live sessions. Ending the sessions is the caller's next step, so
    the request exists before the device is first refused."""
    row = await db.refresh_tokens.find_one(
        {"id": session_id, "user_id": user_id, "revoked": False, "rotated_to": None},
        {"_id": 0, "token_hash": 1, "user_agent": 1, "expires_at": 1})
    if not row or not _live(row, datetime.now(timezone.utc)):
        raise HTTPException(404, "That device is no longer signed in.")
    if current_refresh and _hash(current_refresh) == row["token_hash"]:
        raise HTTPException(409, "This is the device you are using.")
    request = {"id": secrets.token_urlsafe(12), "user_id": user_id, "token_hash": row["token_hash"],
               "label": device_label(row.get("user_agent")), "state": "pending", "requested_at": _now(),
               "cleared_at": None}
    await db[REQUESTS].insert_one(dict(request))
    return _view(request)


async def _lineage(db, raw: str) -> list:
    """The presented token's hash, and the hashes of the tokens it was renewed from: a device that renewed in the
    moment it was reported holds a successor of the token the report named."""
    hashes = [_hash(raw)]
    row = await db.refresh_tokens.find_one({"token_hash": hashes[0]}, {"_id": 0, "id": 1})
    for _ in range(LINEAGE_STEPS):
        if not row or not row.get("id"):
            break
        row = await db.refresh_tokens.find_one({"rotated_to": row["id"]}, {"_id": 0, "id": 1, "token_hash": 1})
        if row and row.get("token_hash"):
            hashes.append(row["token_hash"])
    return hashes


async def pending_for(db, raw: str) -> Optional[dict]:
    if not raw:
        return None
    return await db[REQUESTS].find_one({"token_hash": {"$in": await _lineage(db, raw)}, "state": "pending"}, {"_id": 0})


async def confirm_cleared(db, raw: str) -> Optional[dict]:
    """The device says it cleared: mark its pending request, once."""
    request = await pending_for(db, raw)
    if not request:
        return None
    done = await db[REQUESTS].update_one({"id": request["id"], "state": "pending"},
                                         {"$set": {"state": "cleared", "cleared_at": _now()}})
    return request if done.modified_count == 1 else None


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
