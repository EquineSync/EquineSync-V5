"""FF-03-R007: abuse limits that read the same for a known and an unknown address.

"Apply approved rate controls consistently across known/unknown identifiers and show safe retry information. A
rate-limited recovery cannot be bypassed by changing UI surface; sanitize security events."

Behind ``IDENTITY_FEATURES=uniform_auth_limits``. While it is off nothing here changes a response.

- **The same work for an unknown address.** Login makes exactly one bcrypt check whatever is stored: a real hash, or a
  fixed hash of the same cost when there is no account, no password or a value that isn't a bcrypt hash.
- **Recovery limits that can't be dodged by changing screens.** Password reset and verification resend share them:
  - **Per client, visible.** One client's recovery requests, whatever address they name, answer 429 with
    ``Retry-After`` once spent. It never names or depends on the address, so nobody can lock a known address out openly.
  - **Per address, silent.** Past a cap on the mail one address is sent, a request is answered exactly as usual and
    nothing goes out, with one rule above the count: **an address is never left without a valid link.** A request
    always sends when the last mail of that kind to the address is older than half the link's lifetime, so during any
    flood the inbox already holds an unexpired link or the next request sends one. A held request issues nothing, so it
    never ends a link already sent (``auth_tokens.issue_token`` only inserts).
  - An unknown address is limited exactly like a known one.
- **Safe retry information.** A limited request answers 429 with ``Retry-After`` (seconds) and says how long to wait.
- **Sanitised events.** An audit row or a failed-sign-in count for an address with no account never stores what was
  typed: only a short keyed hash of it, enough to group repeated attempts. (The address field may hold a password typed
  in the wrong box.)

The recovery counters live in Mongo (``auth_recovery_limits``), keyed by the keyed hash, one atomic update per
limit, with a TTL index: nothing in process memory, so they hold across restarts and instances. If the store can't be
read or written, the request is allowed and logged: a database blip must not block recovery.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Mapping, NamedTuple, Optional

logger = logging.getLogger(__name__)


FEATURE = "uniform_auth_limits"
ENV_VAR = "IDENTITY_FEATURES"
COLLECTION = "auth_recovery_limits"
# Generous on purpose: a barn office or a carrier NAT is many people on one client, and this throttles all of them. It
# is abuse control only (the address is protected by the silent cap and its link rule) and it replaces the per-IP
# limit on these two routes (5/minute per path in production), keeping roughly its hourly rate but shared by both screens.
DEFAULT_CLIENT_LIMIT = "300/hour"
DEFAULT_CLIENT_BURST = "10/minute"
DEFAULT_ADDRESS_CAP = "20/hour"
# Outside production (development, tests, staging) generous, so local use and the suites aren't throttled.
DEV_CLIENT_LIMIT, DEV_CLIENT_BURST, DEV_ADDRESS_CAP = "1000/hour", "1000/minute", "4000/hour"
# A request past the address cap still sends once the last link of its kind is this far through its life.
SEND_AFTER_FRACTION = 0.5
CLAIMS_KEPT = 50   # the newest sends per kind remembered, enough to give back any that are refused while others go


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_VAR) or ""
    return FEATURE in {part.strip().lower() for part in raw.split(",") if part.strip()}


def _limit_setting(name: str, production: str, development: str, env: Optional[Mapping[str, str]] = None) -> str:
    e = env if env is not None else os.environ
    explicit = (e.get(name) or "").strip()
    if explicit:
        return explicit
    from core.config import public_auth_service
    return production if public_auth_service(e) else development


def _fallback(name: str, production: str, development: str) -> str:
    """What a setting would be if ``name`` weren't set: the default for this environment."""
    return _limit_setting(name, production, development, {k: v for k, v in os.environ.items() if k != name})


def recovery_client_limit(env: Optional[Mapping[str, str]] = None) -> str:
    """Recovery requests from one client, whatever address they name, answered with a visible 429 once spent.
    ``AUTH_RECOVERY_CLIENT_LIMIT`` overrides; production keeps it tight, development generous."""
    return _limit_setting("AUTH_RECOVERY_CLIENT_LIMIT", DEFAULT_CLIENT_LIMIT, DEV_CLIENT_LIMIT, env)


def recovery_client_burst(env: Optional[Mapping[str, str]] = None) -> str:
    """The same client's recovery requests over a short window, so one client can't fire its whole hour at once (the
    per-IP limit this replaces on these routes allowed 5 a minute per path). ``AUTH_RECOVERY_CLIENT_BURST`` overrides."""
    return _limit_setting("AUTH_RECOVERY_CLIENT_BURST", DEFAULT_CLIENT_BURST, DEV_CLIENT_BURST, env)


def recovery_address_cap(env: Optional[Mapping[str, str]] = None) -> str:
    """Recovery mail per address from every client together. Once spent, a request is answered exactly as usual and no
    mail goes out (unless the last link is half-way through its life: ``address_allows``), so the cap tells a caller
    nothing. ``AUTH_RECOVERY_ADDRESS_CAP`` overrides."""
    return _limit_setting("AUTH_RECOVERY_ADDRESS_CAP", DEFAULT_ADDRESS_CAP, DEV_ADDRESS_CAP, env)


def _key() -> bytes:
    from core.config import JWT_SECRET  # a server secret, so the tag can't be reversed by hashing guesses offline
    return ("auth-abuse:" + str(JWT_SECRET)).encode("utf-8")


def identifier_tag(address: str) -> str:
    """A short keyed hash of a normalised address: groups attempts without keeping what was typed."""
    normal = (address or "").strip().lower()
    return hmac.new(_key(), normal.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


_BCRYPT = re.compile(r"\$2[aby]?\$\d{2}\$[./A-Za-z0-9]{53}")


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
    real = isinstance(stored, str) and _BCRYPT.fullmatch(stored) is not None   # a damaged "$2…" would fail fast
    matched = verify_pwd(password or "", stored if real else _dummy_hash())
    return real and matched


def lockout_key(address: str, has_account: bool) -> str:
    """The key failed sign-ins are counted under. A real account keeps its address; an address with no account is
    counted under its keyed tag, so what was typed is never stored."""
    normal = (address or "").strip().lower()
    return normal if has_account else f"unknown:{identifier_tag(normal)}"


# ---- recovery limits -------------------------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp() -> datetime:
    """Now, to the millisecond Mongo keeps, so a claim written can be found again by equality."""
    now = _now()
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


_indexed: set = set()
_index_retry_at: dict = {}
_index_trying: set = set()   # databases whose attempt hasn't returned from the driver yet
INDEX_ATTEMPT_SECONDS = 60   # a request waits this long for an attempt; past it the attempt counts as failed for it
INDEX_RETRY_SECONDS = 300   # after a failed attempt, the next one waits this long: one try per window, not per request


def _seconds() -> float:
    return time.monotonic()


def _attempt_returned(name: str, attempt: "asyncio.Future") -> None:
    """The driver call has really returned (Motor runs it on a thread a timeout can't stop): only now may another
    start. Runs before any waiting request resumes, so the window or the made mark is set before the claim is released
    and no caller ever sees neither. A success after its request stopped waiting still counts as made."""
    try:
        error = None if attempt.cancelled() else attempt.exception()
        if attempt.cancelled() or error is not None:
            _index_retry_at[name] = max(_index_retry_at.get(name, 0.0), _seconds() + INDEX_RETRY_SECONDS)
            if error is not None:
                logger.warning("auth_abuse: recovery-limit TTL index not made; tried again in %ss", INDEX_RETRY_SECONDS,
                               exc_info=error)
        else:
            _indexed.add(name)
            _index_retry_at.pop(name, None)
    finally:   # last, but always: a claim held for good would stop every later attempt in this process
        _index_trying.discard(name)


async def ensure_indexes(db) -> None:
    """Rows expire on their own once nothing in them can matter any more. Made on first use (once per database per
    process) rather than at start-up, so nothing changes while the switch is off. Housekeeping only: every decision
    filters by time, so a failure is logged and the request goes on. Recorded as made only when it was; after a failure
    it is tried again once ``INDEX_RETRY_SECONDS`` have passed since the failure, so a failing store costs one attempt
    per window.

    One attempt at a time, held until the driver call returns (``_attempt_returned``): the client sets no socket
    timeout, and a timeout here stops only the waiting, so releasing earlier could start a second call beside a stalled
    one. A request waits at most ``INDEX_ATTEMPT_SECONDS`` for it; past that the window starts for everyone."""
    name = getattr(db, "name", "")
    if name in _indexed or name in _index_trying or _seconds() < _index_retry_at.get(name, 0.0):
        return
    _index_trying.add(name)
    try:
        attempt = asyncio.ensure_future(db[COLLECTION].create_index([("expires_at", 1)], expireAfterSeconds=0))
    except Exception:  # noqa: BLE001 - the call failed before it started (an executor shut down, say)
        _index_retry_at[name] = max(_index_retry_at.get(name, 0.0), _seconds() + INDEX_RETRY_SECONDS)
        _index_trying.discard(name)
        logger.warning("auth_abuse: recovery-limit TTL index not made; tried again in %ss", INDEX_RETRY_SECONDS,
                       exc_info=True)
        return
    attempt.add_done_callback(lambda done: _attempt_returned(name, done))
    try:
        await asyncio.wait_for(asyncio.shield(attempt), INDEX_ATTEMPT_SECONDS)
    except asyncio.TimeoutError:
        _index_retry_at[name] = max(_index_retry_at.get(name, 0.0), _seconds() + INDEX_RETRY_SECONDS)
        logger.warning("auth_abuse: recovery-limit TTL index not answered in %ss; tried again %ss after it returns",
                       INDEX_ATTEMPT_SECONDS, INDEX_RETRY_SECONDS)
    except Exception:  # noqa: BLE001 - the attempt failed: _attempt_returned has set the window and logged it
        pass


def _parsed(setting: str, default: str):
    """(amount, window seconds). A setting that can't be read, or allows nothing (0/hour), falls back to the default
    with a warning: a limit of nothing would refuse every recovery, and a bad value must never become a 500."""
    from limits import parse
    try:
        item = parse(setting)
        if item.amount < 1:
            raise ValueError("a limit must allow at least one request")
    except Exception:  # noqa: BLE001 - any unreadable value falls back
        logger.warning("auth_abuse: unreadable limit %r, using %s", setting, default)
        item = parse(default)
    return item.amount, item.get_expiry()


def _window(now: datetime, seconds: int) -> dict:
    """The stored hits still inside the window."""
    return {"$filter": {"input": {"$ifNull": ["$hits", []]}, "cond": {"$gt": ["$$this", now - timedelta(seconds=seconds)]}}}


async def _spend_client(db, key: str, amount: int, seconds: int, now: datetime) -> Optional[int]:
    """One atomic update: drop hits older than the window, then add one if fewer than ``amount`` remain.
    None when allowed; otherwise the seconds until one more fits (``_wait_for``)."""
    from pymongo import ReturnDocument
    doc = await db[COLLECTION].find_one_and_update(
        {"_id": key},
        [{"$set": {"hits": _window(now, seconds)}},
         {"$set": {"allowed": {"$lt": [{"$size": "$hits"}, amount]}}},
         {"$set": {"hits": {"$cond": ["$allowed", {"$concatArrays": ["$hits", [now]]}, "$hits"]},
                   "expires_at": now + timedelta(seconds=seconds)}}],
        upsert=True, return_document=ReturnDocument.AFTER)
    if doc.get("allowed"):
        return None
    return _wait_for(sorted(_aware(h) for h in doc["hits"]), amount, seconds, now)


class Allowance(NamedTuple):
    """``send``: mail may go. ``claim``: the time this request recorded against the address, or None when it recorded
    nothing; a mail the provider refuses gives it back (``release``), so a failure never counts as a link sent."""
    send: bool
    claim: Optional[datetime] = None


async def _spend_address(db, key: str, kind: str, cap: int, seconds: int, link_hours: float, now: datetime,
                         mails: bool) -> "Allowance":
    """One atomic update: send if the address is under its cap, or if the last mail of this kind is older than
    ``SEND_AFTER_FRACTION`` of the link's lifetime, whatever the count says. Only a request that will really mail
    (``mails``: an account that needs this link) records a hit and the time; any other request makes the same one
    update and changes nothing but the row's expiry, so asking for an address with no account can't fill its cap or
    hold its first link."""
    from pymongo import ReturnDocument
    last = f"$last_sent.{kind}"
    stale_before = now - timedelta(hours=link_hours * SEND_AFTER_FRACTION)
    doc = await db[COLLECTION].find_one_and_update(
        {"_id": key},
        [{"$set": {"hits": _window(now, seconds)}},
         {"$set": {"send": {"$or": [{"$lt": [{"$size": "$hits"}, cap]},
                                    {"$lte": [{"$ifNull": [last, datetime(1970, 1, 1, tzinfo=timezone.utc)]},
                                              stale_before]}]}}},
         {"$set": {"record": {"$and": ["$send", {"$literal": bool(mails)}]}}},
         {"$set": {"hits": {"$cond": ["$record", {"$slice": [{"$concatArrays": ["$hits", [now]]}, -cap]}, "$hits"]},
                   # Every claimed send of this kind, newest last, so a refused one can be taken out in any order.
                   f"claims.{kind}": {"$cond": ["$record",
                                                {"$slice": [{"$concatArrays": [{"$ifNull": [f"$claims.{kind}", []]}, [now]]},
                                                            -CLAIMS_KEPT]},
                                                f"$claims.{kind}"]},
                   f"last_sent.{kind}": {"$cond": ["$record", now, last]},
                   # Kept while any hit can still count; once the row lapses the address is under its cap again,
                   # so losing last_sent then can only allow a send, never hold one.
                   "expires_at": now + timedelta(seconds=seconds)}}],
        upsert=True, return_document=ReturnDocument.AFTER)
    return Allowance(bool(doc.get("send")), now if doc.get("record") else None)


def _client_key(client: Optional[str]) -> str:
    """An IPv6 client is counted by its /64, which one host commonly holds whole; anything else as given."""
    value = (client or "unknown").strip()
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return f"client:{identifier_tag(value)}"
    if ip.version == 6 and ip.ipv4_mapped:      # a dual-stack socket's view of an IPv4 client: that client
        ip = ip.ipv4_mapped
    value = str(ipaddress.ip_network(f"{ip}/64", strict=False)) if ip.version == 6 else str(ip)
    return f"client:{identifier_tag(value)}"


async def check_client(db, client: Optional[str]) -> None:
    """The visible recovery limit, per client and shared by both recovery screens: 429 with Retry-After once spent.
    Called before the address is read, so the answer can't depend on what was typed. If the store fails while
    deciding, the request is allowed and logged; once a refusal is decided, it stands. Off wherever ``RATE_LIMIT_ENABLED`` turns the IP limits off."""
    from core.config import rate_limit_enabled
    if not rate_limit_enabled():
        return
    await ensure_indexes(db)
    key, now = _client_key(client), _stamp()
    burst = _parsed(recovery_client_burst(), _fallback("AUTH_RECOVERY_CLIENT_BURST", DEFAULT_CLIENT_BURST, DEV_CLIENT_BURST))
    hour = _parsed(recovery_client_limit(), _fallback("AUTH_RECOVERY_CLIENT_LIMIT", DEFAULT_CLIENT_LIMIT, DEV_CLIENT_LIMIT))
    # The minute first: a request it refuses records nothing, so a burst doesn't spend the client's hour. Its answer
    # still names the longer wait if the hour is spent too (read, not written). A store failure while deciding allows
    # the request; once a refusal is decided, a failure in what follows never turns it into an allow.
    try:
        wait = await _spend_client(db, key + ":burst", *burst, now)
    except Exception:  # noqa: BLE001 - a database blip must not block recovery
        logger.warning("auth_abuse: recovery client limit unavailable; allowing the request", exc_info=True)
        return
    if wait is not None:
        try:
            wait = max(wait, await _peek_wait(db, key, *hour, now) or 0)
        except Exception:  # noqa: BLE001 - the minute's own wait still stands
            logger.warning("auth_abuse: the hour's wait could not be read", exc_info=True)
        raise too_many(wait, "recovery requests")
    try:
        wait = await _spend_client(db, key, *hour, now)
    except Exception:  # noqa: BLE001
        logger.warning("auth_abuse: recovery client limit unavailable; allowing the request", exc_info=True)
        return
    if wait is not None:
        try:   # refused by the hour: the minute's hit this request took is given back
            await db[COLLECTION].update_one({"_id": key + ":burst"}, [{"$set": {"hits": _without_one("$hits", now)}}])
        except Exception:  # noqa: BLE001 - the refusal stands either way
            logger.warning("auth_abuse: a refused request's minute hit could not be given back", exc_info=True)
        raise too_many(wait, "recovery requests")


async def _peek_wait(db, key: str, amount: int, seconds: int, now: datetime) -> Optional[int]:
    """The seconds until a client's row would let one more through, read without spending anything."""
    row = await db[COLLECTION].find_one({"_id": key}, {"hits": 1}) or {}
    hits = sorted(_aware(h) for h in row.get("hits") or [] if _aware(h) > now - timedelta(seconds=seconds))
    if len(hits) < amount:
        return None
    return _wait_for(hits, amount, seconds, now)


def _wait_for(hits, amount: int, seconds: int, now: datetime) -> int:
    """Seconds until one more fits: until the hit that must leave the window for the count to drop below ``amount``
    leaves it (the oldest, unless the limit was lowered while more hits were held)."""
    return max(1, math.ceil((hits[len(hits) - amount] + timedelta(seconds=seconds) - now).total_seconds()))


async def address_allows(db, address: str, kind: str, link_hours: float, *, mails: bool) -> Allowance:
    """The silent per-address cap for ``kind`` ("reset" or "verify", whose link lasts ``link_hours``). False: answer as
    usual and send nothing. Past the cap it is still True once the last mail of this kind is older than half the link's
    lifetime, so the address always holds a valid link. ``mails`` says whether this request would mail anyone; only
    those count. If the store fails, True (send) and logged. Off (True) wherever ``RATE_LIMIT_ENABLED`` is off."""
    from core.config import rate_limit_enabled
    if not rate_limit_enabled():
        return Allowance(True)
    await ensure_indexes(db)
    cap, seconds = _parsed(recovery_address_cap(), _fallback("AUTH_RECOVERY_ADDRESS_CAP", DEFAULT_ADDRESS_CAP, DEV_ADDRESS_CAP))
    hours = max(float(link_hours or 0), 1.0)   # a lifetime of 0 or less would make every request "half-way"
    try:
        return await _spend_address(db, f"address:{identifier_tag(address)}", kind, cap, seconds, hours, _stamp(), mails)
    except Exception:  # noqa: BLE001 - send the mail rather than leave the address without a link
        logger.warning("auth_abuse: recovery address cap unavailable; sending", exc_info=True)
        return Allowance(True)


def _without_one(array: str, value: datetime) -> dict:
    """``array`` with one occurrence of ``value`` taken out (two sends can share a millisecond; each gives back its own)."""
    items = {"$ifNull": [array, []]}
    at = {"$indexOfArray": [items, value]}
    before = {"$cond": [{"$gt": [at, 0]}, {"$slice": [items, at]}, []]}
    after = {"$slice": [items, {"$add": [at, 1]}, {"$max": [{"$size": items}, 1]}]}
    return {"$cond": [{"$lt": [at, 0]}, items, {"$concatArrays": [before, after]}]}


async def release(db, address: str, kind: str, claim: Optional[datetime]) -> None:
    """The provider refused the mail this request claimed: take its hit and its claim back, and set the last link to the
    newest claim still standing, so a refused send (an outage, or a burst the provider throttles) never counts as a link
    the address holds, whatever order overlapping sends finish in. A failure here is logged."""
    if claim is None:
        return
    try:
        await db[COLLECTION].update_one(
            {"_id": f"address:{identifier_tag(address)}"},
            [{"$set": {"hits": _without_one("$hits", claim), f"claims.{kind}": _without_one(f"$claims.{kind}", claim)}},
             {"$set": {f"last_sent.{kind}": {"$max": f"$claims.{kind}"}}}])
    except Exception:  # noqa: BLE001
        logger.warning("auth_abuse: a refused recovery mail could not be given back", exc_info=True)


def link_words(hours: int) -> str:
    return "1 hour" if hours == 1 else f"{hours} hours"


def sent_message(kind: str, link_hours: int) -> str:
    """The same words after every recovery request, whether the address has an account, whether mail went out now."""
    if kind == "reset":
        return (f"If an account exists for that email, we have sent a reset link. Use the most recent email from us: "
                f"a reset link lasts {link_words(link_hours)}.")
    return (f"If an account exists and is unverified, we have sent a verification link. Use the most recent email "
            f"from us: a verification link lasts {link_words(link_hours)}.")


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
