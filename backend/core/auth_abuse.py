"""FF-03-R007: abuse limits that read the same for a known and an unknown address.

"Apply approved rate controls consistently across known/unknown identifiers and show safe retry information. A
rate-limited recovery cannot be bypassed by changing UI surface; sanitize security events."

Behind ``IDENTITY_FEATURES=uniform_auth_limits``. While it is off nothing here changes a response.

- **The same work for an unknown address.** Login checks a password against a fixed hash of the same cost when the
  address has no account (or no password), so the answer takes as long either way.
- **One recovery limit per address.** Password reset and verification resend share one limit, keyed by a hash of the
  normalised address and never by the screen that sent it, so changing screens doesn't reset it. An unknown address is
  limited exactly like a known one, so the limit itself says nothing about who has an account.
- **Safe retry information.** A limited request answers 429 with ``Retry-After`` (seconds) and says how long to wait.
- **Sanitised events.** An audit row for an address with no account never stores what was typed: only a short keyed
  hash of it, enough to group repeated attempts. (The address field may hold a password typed in the wrong box.)

The limits live in this process's memory, like ``core.rate_limit``: one uvicorn process today.
"""
from __future__ import annotations

import hashlib
import hmac
import math
import os
import time
from functools import lru_cache
from typing import Mapping, Optional

FEATURE = "uniform_auth_limits"
ENV_VAR = "IDENTITY_FEATURES"


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def recovery_limit(env: Optional[Mapping[str, str]] = None) -> str:
    """Recovery mail per address. ``AUTH_RECOVERY_IDENTIFIER_LIMIT`` overrides; production keeps it tight, development
    generous so local use is never throttled."""
    e = env if env is not None else os.environ
    explicit = (e.get("AUTH_RECOVERY_IDENTIFIER_LIMIT") or "").strip()
    if explicit:
        return explicit
    from core.config import is_production
    return "5/hour" if is_production(e) else "1000/hour"


def _key() -> bytes:
    from core.config import JWT_SECRET  # a server secret, so the tag can't be reversed by hashing guesses offline
    return ("auth-abuse:" + str(JWT_SECRET)).encode("utf-8")


def identifier_tag(address: str) -> str:
    """A short keyed hash of a normalised address: groups attempts without keeping what was typed."""
    normal = (address or "").strip().lower()
    return hmac.new(_key(), normal.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    import bcrypt
    return bcrypt.hashpw(os.urandom(16).hex().encode("utf-8"), bcrypt.gensalt()).decode("utf-8")   # the default cost


def spend_a_password_check(password: str) -> None:
    """The cost of checking a password, for an address with no account (or no password) to check it against."""
    from core.auth import verify_pwd
    verify_pwd(password or "", _dummy_hash())


# ---- one recovery limit per address ---------------------------------------------------------------------------------

_limiter = None
_storage = None


def _recovery():
    global _limiter, _storage
    if _limiter is None:
        from limits.storage import storage_from_string
        from limits.strategies import MovingWindowRateLimiter
        _storage = storage_from_string("memory://")
        _limiter = MovingWindowRateLimiter(_storage)
    return _limiter


def reset_for_tests() -> None:
    global _limiter, _storage
    _limiter = _storage = None


def retry_after_seconds(limiter, limit, *keys) -> int:
    """Seconds until the window lets one more through; never less than one."""
    try:
        reset_at = limiter.get_window_stats(limit, *keys).reset_time
    except Exception:  # noqa: BLE001 - a guess is better than no retry information
        return 60
    return max(1, math.ceil(reset_at - time.time()))


def wait_words(seconds: int) -> str:
    minutes = math.ceil(seconds / 60)
    return f"{seconds} second{'s' if seconds != 1 else ''}" if seconds < 60 else f"{minutes} minute{'s' if minutes != 1 else ''}"


def too_many(seconds: int, what: str = "requests"):
    from fastapi import HTTPException
    return HTTPException(429, f"Too many {what}. Try again in {wait_words(seconds)}.",
                         headers={"Retry-After": str(seconds)})


def check_recovery(address: str) -> None:
    """Spend one recovery request for this address, known or not; 429 with Retry-After once it's spent. Off wherever
    ``RATE_LIMIT_ENABLED`` turns the IP limits off."""
    from core.config import rate_limit_enabled
    if not rate_limit_enabled():
        return
    from limits import parse
    limit = parse(recovery_limit())
    limiter = _recovery()
    key = identifier_tag(address)
    if not limiter.hit(limit, "auth-recovery", key):
        raise too_many(retry_after_seconds(limiter, limit, "auth-recovery", key), "recovery requests for this address")
