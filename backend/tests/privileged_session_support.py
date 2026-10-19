"""Test support for P01-D (D-03): the privileged-session verdict a fabricated
platform user must carry, and a real-database helper that establishes an ok
privileged session for a user that signs in through the real app.

In production `core.auth.get_current_user` evaluates every platform-role
holder's sign-in session and attaches the verdict; a test that fakes that
dependency stands in for the whole authentication layer, so its platform
users carry the verdict the layer would have produced. The gate fails closed
without one.
"""
from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from core import privileged_session as ps  # noqa: E402


class _FreshVerdict(dict):
    """An ok verdict whose timestamps are current at every read. A fabricated
    platform user is a stand-in for the authentication layer, which evaluates
    the session on every request; a dict literal evaluated once at import
    would age past the 10-minute step-up window during a long run and refuse
    every sensitive action for a reason the test never set up. The production
    rules (`step_up_fresh`, the idle and absolute windows) are not touched."""

    _LIVE = ("auth_time", "mfa_proven_at", "step_up_at", "last_activity_at")

    def __init__(self, data: Dict[str, Any], fresh: tuple):
        super().__init__(data)
        self._fresh = fresh

    def _value(self, key: str, fallback):
        if key in self._fresh:
            return datetime.now(timezone.utc).isoformat()
        return fallback

    def __getitem__(self, key):
        return self._value(key, super().__getitem__(key))

    def get(self, key, default=None):
        return self._value(key, super().get(key, default))

    def __deepcopy__(self, memo):
        return _FreshVerdict(dict(super().items()), self._fresh)

    def __copy__(self):
        return _FreshVerdict(dict(super().items()), self._fresh)


def proven_verdict(*, sid: Optional[str] = None, step_up: bool = True, now: Optional[datetime] = None,
                   path: Optional[str] = None) -> Dict[str, Any]:
    """An ok verdict: enrolled, MFA proven on this session, step-up fresh (at
    the time of each read; see _FreshVerdict). ``sid`` None keeps activity
    writes off (no database behind a fake user). ``now`` pins the timestamps
    instead, for a test that reasons about age."""
    pinned = now is not None
    now = now or datetime.now(timezone.utc)
    stamp = now.isoformat()
    data = {"ok": True, "code": None, "sid": sid, "amr": ["pwd", "otp"], "auth_time": stamp,
            "mfa_proven_at": stamp, "step_up_at": stamp if step_up else None, "last_activity_at": stamp,
            "path": path}
    if pinned:
        return data
    fresh = tuple(k for k in _FreshVerdict._LIVE if not (k == "step_up_at" and not step_up))
    return _FreshVerdict(data, fresh)


def refused_verdict(code: str) -> Dict[str, Any]:
    return {"ok": False, "code": code, "sid": None, "amr": ["pwd"], "auth_time": None,
            "mfa_proven_at": None, "step_up_at": None, "last_activity_at": None, "path": None}


def proven(user: Dict[str, Any], **kw) -> Dict[str, Any]:
    out = dict(user)
    out[ps.VERDICT_KEY] = proven_verdict(**kw)
    return out


def establish_privileged_session(db, user_id: str, *, role: str = "horse_owner", barn_id: Optional[str] = None,
                                 amr=("pwd", "otp"), step_up: bool = True, mfa_secret: str = "JBSWY3DPEHPK3PXP",
                                 now: Optional[datetime] = None) -> str:
    """Real database (pymongo, sync): mark the user MFA-enrolled, open an ok
    privileged session row and mint an access token that names it. The token
    verifies against the same JWT secret the app under test uses."""
    from core.auth import create_token
    now = now or datetime.now(timezone.utc)
    stamp = now.isoformat()
    db.users.update_one({"id": user_id}, {"$set": {"mfa_enabled": True, "mfa_secret": mfa_secret,
                                                   "mfa_recovery_hashes": [], "mfa_enrolled_at": stamp}})
    user = db.users.find_one({"id": user_id}) or {}
    sid = uuid.uuid4().hex
    db.privileged_sessions.insert_one({
        "sid": sid, "user_id": user_id, "platform_role": user.get("platform_role"), "amr": list(amr),
        "created_at": stamp, "auth_time": stamp, "last_activity_at": stamp,
        "mfa_proven_at": stamp if ps.strong(amr) else None, "step_up_at": stamp if (step_up and ps.strong(amr)) else None,
        "revoked_at": None, "revoked_reason": None, "user_agent": "tests", "ip": None,
    })
    return create_token(user_id, user.get("role") or role, barn_id or user.get("barn_id"),
                        session_version=int(user.get("session_version") or 0),
                        session_claims={"sid": sid, "amr": list(amr), "auth_time": stamp})


__all__ = ["proven_verdict", "refused_verdict", "proven", "establish_privileged_session", "os", "timedelta"]
