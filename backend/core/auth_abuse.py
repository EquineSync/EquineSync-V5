"""FF-03-R007: abuse limits that read the same for a known and an unknown address.

"Apply approved rate controls consistently across known/unknown identifiers and show safe retry information. A
rate-limited recovery cannot be bypassed by changing UI surface; sanitize security events."

Behind ``IDENTITY_FEATURES=uniform_auth_limits``. While it is off nothing here changes a response.

- **The same work for an unknown address.** Login makes exactly one bcrypt check whatever is stored: a real hash, or a
  fixed hash of the same cost when there is no account, no password or a value that isn't a bcrypt hash.
- **Recovery limits per address.** Password reset and verification resend share them, keyed by a keyed hash of the
  normalised address and never by the screen that sent it, so changing screens doesn't reset them. From one client the
  limit is visible (429); across every client a higher cap is silent (answered as usual, nothing sent), so one caller
  can't learn of or use up another's requests. An unknown address is limited exactly like a known one.
- **Safe retry information.** A limited request answers 429 with ``Retry-After`` (seconds) and says how long to wait.
- **Sanitised events.** An audit row or a failed-sign-in count for an address with no account never stores what was
  typed: only a short keyed hash of it, enough to group repeated attempts. (The address field may hold a password typed
  in the wrong box.)

The recovery limits live in this process's memory, like ``core.rate_limit``, with a bounded number of keys: one uvicorn
process today.
"""
from __future__ import annotations

import hashlib
import hmac
import math
import os
import time
from collections import OrderedDict, deque
from functools import lru_cache
from typing import Mapping, Optional

FEATURE = "uniform_auth_limits"
ENV_VAR = "IDENTITY_FEATURES"


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def _limit_setting(name: str, production: str, development: str, env: Optional[Mapping[str, str]] = None) -> str:
    e = env if env is not None else os.environ
    explicit = (e.get(name) or "").strip()
    if explicit:
        return explicit
    from core.config import is_production
    return production if is_production(e) else development


def recovery_limit(env: Optional[Mapping[str, str]] = None) -> str:
    """Recovery requests per address from one client, answered with a visible 429 once spent.
    ``AUTH_RECOVERY_IDENTIFIER_LIMIT`` overrides; production keeps it tight, development generous."""
    return _limit_setting("AUTH_RECOVERY_IDENTIFIER_LIMIT", "5/hour", "1000/hour", env)


def recovery_address_cap(env: Optional[Mapping[str, str]] = None) -> str:
    """Recovery mail per address from every client together. Once spent, a request is answered exactly as usual and no
    mail goes out, so the cap neither tells a caller anything nor lets one caller lock another out of their own limit.
    ``AUTH_RECOVERY_ADDRESS_CAP`` overrides."""
    return _limit_setting("AUTH_RECOVERY_ADDRESS_CAP", "20/hour", "4000/hour", env)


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


def warm() -> None:
    """Build the fixed hash once at start-up, so the first unknown address doesn't also pay for making it."""
    _dummy_hash()


def password_matches(password: str, stored) -> bool:
    """Exactly one bcrypt check, whatever is stored: a real bcrypt hash is checked; anything else (no account, no
    password, a tombstone, a damaged value) is checked against the fixed hash and never matches."""
    from core.auth import verify_pwd
    real = isinstance(stored, str) and stored.startswith("$2")
    matched = verify_pwd(password or "", stored if real else _dummy_hash())
    return real and matched


def lockout_key(address: str, has_account: bool) -> str:
    """The key failed sign-ins are counted under. A real account keeps its address; an address with no account is
    counted under its keyed tag, so what was typed is never stored."""
    normal = (address or "").strip().lower()
    return normal if has_account else f"unknown:{identifier_tag(normal)}"


# ---- recovery limits -------------------------------------------------------------------------------------------------

class _Window:
    """A moving-window counter with a bounded number of keys. The keys are addresses an attacker chooses, so they can
    never be allowed to grow without limit (the ``limits`` memory store keeps every key it has seen): keys whose hits
    have all left the window are dropped as they come up, and past ``max_keys`` the least recently used key goes."""

    def __init__(self, max_keys: int = 50_000):
        self.max_keys = max_keys
        self._hits: "OrderedDict[str, deque]" = OrderedDict()

    def __len__(self) -> int:
        return len(self._hits)

    def hit(self, key: str, amount: int, seconds: int, now: Optional[float] = None) -> Optional[int]:
        """Spend one hit. None when allowed; otherwise the seconds until the oldest hit leaves the window."""
        now = time.monotonic() if now is None else now
        hits = self._hits.get(key)
        if hits is None:
            hits = self._hits[key] = deque()
        else:
            self._hits.move_to_end(key)
        while hits and hits[0] <= now - seconds:
            hits.popleft()
        self._prune(now, seconds, keep=key)
        if len(hits) >= amount:
            return max(1, math.ceil(hits[0] + seconds - now))
        hits.append(now)
        return None

    def _prune(self, now: float, seconds: int, keep: str) -> None:
        while self._hits:
            oldest_key, oldest = next(iter(self._hits.items()))
            if oldest_key == keep:
                break
            if len(self._hits) > self.max_keys or not oldest or oldest[-1] <= now - seconds:
                self._hits.popitem(last=False)
                continue
            break


_visible: Optional[_Window] = None
_silent: Optional[_Window] = None


def _windows():
    global _visible, _silent
    if _visible is None:
        _visible, _silent = _Window(), _Window()
    return _visible, _silent


def reset_for_tests() -> None:
    global _visible, _silent
    _visible = _silent = None


def _parsed(setting: str, default: str):
    from limits import parse
    try:
        item = parse(setting)
    except ValueError:
        import logging
        logging.getLogger(__name__).warning("auth_abuse: unreadable limit %r, using %s", setting, default)
        item = parse(default)
    return item.amount, item.get_expiry()


def retry_after_seconds(limiter, limit, *keys) -> int:
    """Seconds until the IP limiter's window lets one more through; never less than one."""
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


def check_recovery(address: str, client: Optional[str]) -> bool:
    """Spend one recovery request for this address, known or not, from either screen.

    - From one client the limit is visible: 429 with Retry-After once spent. It counts only that client's own
      requests, so it says nothing about anyone else's and nobody else can spend it.
    - Across every client the address has a higher, silent cap: past it the request is answered as usual and this
      returns False, meaning send nothing.

    Off wherever ``RATE_LIMIT_ENABLED`` turns the IP limits off (returns True)."""
    from core.config import rate_limit_enabled
    if not rate_limit_enabled():
        return True
    visible, silent = _windows()
    tag = identifier_tag(address)
    amount, seconds = _parsed(recovery_limit(), "5/hour")
    wait = visible.hit(f"{tag}|{client or 'unknown'}", amount, seconds)
    if wait is not None:
        raise too_many(wait, "recovery requests for this address")
    cap_amount, cap_seconds = _parsed(recovery_address_cap(), "20/hour")
    return silent.hit(tag, cap_amount, cap_seconds) is None
