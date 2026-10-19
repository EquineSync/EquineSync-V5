"""core/privileged_session.py — the privileged session (P01-D / ADM-003 part 2,
Founder decision D-03 accepted with amendments 15 Oct 2026).

A platform role is not enough to use a privileged endpoint. The request must
arrive on a **privileged session**: a sign-in for which this module holds a
row proving (1) the account is MFA-enrolled, (2) this very session completed
a second factor (an authenticator code or a vault-held recovery code; never a
remembered device), (3) the session is within 30 minutes of its last
privileged activity and within 12 hours of sign-in, and (4) it has not been
revoked. Sensitive and critical actions also need a **step-up**: a second
factor re-verified within the last 10 minutes on this same session for this
same user.

How it fits together

* `routes/auth.py` opens a session row at sign-in (`open_session`) for every
  account that holds a platform role, records which factors were used (`amr`)
  and puts `sid`, `amr` and `auth_time` in the access token. A refresh carries
  those claims forward unchanged: it neither restarts the absolute clock nor
  counts as activity.
* `core/auth.get_current_user` evaluates the token against the row on every
  request by a platform-role holder (`evaluate`) and attaches the verdict as
  ``user["_privileged_session"]``. Ordinary customers never carry one and are
  untouched.
* `core/permissions.require_platform_role` (every privileged route) and the
  few custom platform gates call `enforce`, which refuses unless the verdict
  is present and ok, then `touch_activity`. Product routes with a platform
  branch call `ok`, falling through to their ordinary customer branch.
* Sensitive actions call `enforce_step_up`; `POST /api/auth/mfa/step-up`
  records the re-verification on the row (`record_step_up`).

Absence of a verdict is a refusal: a user dict that did not come through the
authentication layer (or came through one that does not evaluate sessions) is
not a privileged session. Every refusal carries the ``X-Privileged-Session``
header with a stable code so the admin shell can react, and is audited as a
denial by the gate that raised it.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional

from fastapi import HTTPException

from core.permissions import PLATFORM_ROLES, platform_role

logger = logging.getLogger(__name__)

IDLE_MINUTES = 30
ABSOLUTE_HOURS = 12
STEP_UP_MINUTES = 10
COLLECTION = "privileged_sessions"
HEADER = "X-Privileged-Session"
STRONG_FACTORS = frozenset({"otp", "recovery"})
# Background reads the admin shell makes on its own clock; they never count as
# the person doing something.
NON_ACTIVITY_PATHS = frozenset({"/api/admin/portal/health"})

VERDICT_KEY = "_privileged_session"

# Refusal codes → (status, message). 403 on purpose: a 401 would make the
# client's refresh-and-retry run, and a refreshed token carries the same
# session, so the answer would not change.
REFUSALS: Dict[str, tuple] = {
    "no_verdict": (403, "Privileged session required: sign in again"),
    "enrolment_required": (403, "MFA enrolment required for platform access"),
    "no_session": (403, "Privileged session required: sign in again"),
    "revoked": (403, "Privileged session ended: sign in again"),
    "expired_absolute": (403, "Privileged session expired (12 hours): sign in again"),
    "expired_idle": (403, "Privileged session expired (30 minutes idle): sign in again"),
    "mfa_not_proven": (403, "This session did not complete MFA: sign in again"),
    "step_up_required": (403, "Step-up verification required: confirm your authenticator code"),
}
STEP_UP_CAPABILITY = "admin:step_up"
SESSION_CAPABILITY = "admin:privileged_session"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse(value: Any) -> Optional[datetime]:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def holds_platform_role(user: Mapping[str, Any]) -> bool:
    return platform_role(user) in PLATFORM_ROLES


def strong(amr: Iterable[str]) -> bool:
    return bool(STRONG_FACTORS & {str(a) for a in (amr or [])})


def token_claims(session: Mapping[str, Any]) -> Dict[str, Any]:
    """The claims an access token carries for this session."""
    return {"sid": session["sid"], "amr": list(session.get("amr") or []), "auth_time": session["auth_time"]}


async def open_session(db, user: Mapping[str, Any], *, amr: List[str], user_agent: Optional[str] = None,
                       ip: Optional[str] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Start a session at sign-in. Returns the token claims. For a
    platform-role holder a `privileged_sessions` row is written (acknowledged
    insert; a sign-in whose row cannot be written yields no privileged
    session, so the token still works for ordinary access only). A sign-in
    with a strong factor is itself a step-up for the next ten minutes."""
    now = now or _now()
    sid = uuid.uuid4().hex
    claims = {"sid": sid, "amr": list(amr), "auth_time": _iso(now)}
    if not holds_platform_role(user):
        return claims
    proven = strong(amr)
    row = {
        "sid": sid,
        "user_id": user["id"],
        "platform_role": platform_role(user),
        "amr": list(amr),
        "created_at": _iso(now),
        "auth_time": _iso(now),
        "last_activity_at": _iso(now),
        "mfa_proven_at": _iso(now) if proven else None,
        "step_up_at": _iso(now) if proven else None,
        "revoked_at": None,
        "revoked_reason": None,
        "user_agent": (user_agent or "")[:200],
        "ip": ip,
    }
    await db[COLLECTION].insert_one(row)
    return claims


def _verdict(code: Optional[str], **extra) -> Dict[str, Any]:
    out = {"ok": code is None, "code": code, "sid": None, "amr": [], "auth_time": None,
           "mfa_proven_at": None, "step_up_at": None, "last_activity_at": None, "path": None}
    out.update(extra)
    return out


async def evaluate(db, user: Mapping[str, Any], payload: Mapping[str, Any], path: Optional[str],
                   now: Optional[datetime] = None) -> Dict[str, Any]:
    """The verdict for one request by a platform-role holder. Checks, in
    order: enrolment; a session row for the token's ``sid``; revocation; the
    12-hour absolute clock from ``auth_time``; the 30-minute idle clock from
    the row's last privileged activity; the factor proof. An expired session
    is marked revoked so every later request answers the same way."""
    now = now or _now()
    base = {"path": path, "sid": payload.get("sid"), "amr": list(payload.get("amr") or []),
            "auth_time": payload.get("auth_time")}
    if not user.get("mfa_enabled"):
        return _verdict("enrolment_required", **base)
    sid = payload.get("sid")
    if not sid:
        return _verdict("no_session", **base)
    row = await db[COLLECTION].find_one({"sid": sid, "user_id": user.get("id")}, {"_id": 0})
    if not row:
        return _verdict("no_session", **base)
    base.update({"mfa_proven_at": row.get("mfa_proven_at"), "step_up_at": row.get("step_up_at"),
                 "last_activity_at": row.get("last_activity_at"), "amr": list(row.get("amr") or base["amr"]),
                 "auth_time": row.get("auth_time") or base["auth_time"]})
    if row.get("revoked_at"):
        return _verdict("revoked", **base)
    started = _parse(row.get("auth_time")) or _parse(payload.get("auth_time"))
    if started is None or started + timedelta(hours=ABSOLUTE_HOURS) <= now:
        await revoke(db, sid, "expired_absolute", now=now)
        return _verdict("expired_absolute", **base)
    last = _parse(row.get("last_activity_at")) or started
    if last + timedelta(minutes=IDLE_MINUTES) <= now:
        await revoke(db, sid, "expired_idle", now=now)
        return _verdict("expired_idle", **base)
    if not (row.get("mfa_proven_at") and strong(row.get("amr") or [])):
        return _verdict("mfa_not_proven", **base)
    return _verdict(None, **base)


def verdict_of(user: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    v = (user or {}).get(VERDICT_KEY)
    return v if isinstance(v, dict) else None


def _refuse(code: str, user: Mapping[str, Any], capability: str) -> None:
    status, message = REFUSALS[code]
    try:
        from core.audit import record_denial
        record_denial(dict(user), capability, f"{message} [{code}]")
    except Exception:  # pragma: no cover - the denial row is best effort, the refusal is not
        pass
    raise HTTPException(status_code=status, detail=message, headers={HEADER: code})


def enforce(user: Mapping[str, Any]) -> Dict[str, Any]:
    """Refuse unless the request carries an ok verdict. Returns the verdict."""
    v = verdict_of(user)
    if v is None:
        _refuse("no_verdict", user, SESSION_CAPABILITY)
    if not v.get("ok"):
        _refuse(v.get("code") or "no_session", user, SESSION_CAPABILITY)
    return v


def ok(user: Mapping[str, Any]) -> bool:
    """True when the request is on an ok privileged session (for product
    routes whose platform branch must otherwise fall back to the customer
    branch)."""
    v = verdict_of(user)
    return bool(v and v.get("ok"))


def step_up_fresh(user: Mapping[str, Any], now: Optional[datetime] = None) -> bool:
    v = verdict_of(user)
    if not v or not v.get("ok"):
        return False
    at = _parse(v.get("step_up_at"))
    return at is not None and at + timedelta(minutes=STEP_UP_MINUTES) > (now or _now())


def enforce_step_up(user: Mapping[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """Refuse unless the privileged session is ok and a second factor was
    re-verified within the last ten minutes on this session."""
    v = enforce(user)
    if not step_up_fresh(user, now):
        _refuse("step_up_required", user, STEP_UP_CAPABILITY)
    return v


def touch_activity(user: Mapping[str, Any], db=None) -> None:
    """Record privileged activity on the session row, fire-and-forget (a lost
    write only shortens the idle window). Background polls do not count."""
    v = verdict_of(user)
    if not v or not v.get("ok") or not v.get("sid") or (v.get("path") in NON_ACTIVITY_PATHS):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if db is None:
        from core.db import db as _db
        db = _db
    stamp = _iso(_now())
    v["last_activity_at"] = stamp

    async def _write():
        try:
            await db[COLLECTION].update_one({"sid": v["sid"], "revoked_at": None}, {"$set": {"last_activity_at": stamp}})
        except Exception:  # pragma: no cover
            logger.warning("privileged_session: activity write failed for %s", v["sid"][:8])

    loop.create_task(_write())


async def record_step_up(db, user: Mapping[str, Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    """A second factor was just re-verified for this user on this session."""
    v = enforce(user)
    now = now or _now()
    res = await db[COLLECTION].update_one({"sid": v["sid"], "user_id": user["id"], "revoked_at": None},
                                          {"$set": {"step_up_at": _iso(now)}})
    if not getattr(res, "matched_count", 1):
        _refuse("no_session", user, STEP_UP_CAPABILITY)
    v["step_up_at"] = _iso(now)
    return {"step_up_at": _iso(now), "valid_until": _iso(now + timedelta(minutes=STEP_UP_MINUTES))}


async def mark_mfa_proven(db, user: Mapping[str, Any], factor: str, now: Optional[datetime] = None) -> None:
    """Not used at sign-in (open_session records it); kept for the one case
    where a session legitimately gains proof later: none today. Present so a
    future path cannot invent its own row shape."""
    now = now or _now()
    v = verdict_of(user)
    if not v or not v.get("sid"):
        return
    await db[COLLECTION].update_one({"sid": v["sid"], "user_id": user["id"], "revoked_at": None},
                                    {"$set": {"mfa_proven_at": _iso(now)}, "$addToSet": {"amr": factor}})


async def revoke(db, sid: Optional[str], reason: str, now: Optional[datetime] = None) -> None:
    if not sid:
        return
    await db[COLLECTION].update_one({"sid": sid, "revoked_at": None},
                                    {"$set": {"revoked_at": _iso(now or _now()), "revoked_reason": reason}})


async def revoke_all(db, user_id: str, reason: str, now: Optional[datetime] = None) -> None:
    await db[COLLECTION].update_many({"user_id": user_id, "revoked_at": None},
                                     {"$set": {"revoked_at": _iso(now or _now()), "revoked_reason": reason}})


async def ensure_indexes(db) -> None:
    await db[COLLECTION].create_index([("sid", 1)], unique=True)
    await db[COLLECTION].create_index([("user_id", 1), ("revoked_at", 1)])
