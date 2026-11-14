"""Reliability R1 (lead, 12-13 Nov 2026): a cap on the mail people send to addresses they type.

Before this, one inviter or one barn could send any number of invitation emails: a new invitation, a resend, a
revoke-then-invite loop, a guardian invitation or an owner-record invitation each mailed again with no count. A card-free
account that creates a barn could do it, so this is unswitched (off only where ``RATE_LIMIT_ENABLED`` turns every
limit off, as in local tests).

Every mail to a typed address counts once, against three budgets over a rolling window (24 hours by default):

* **per barn and address** (3): the invitations, resends and guardian or owner-record invitations one barn sends to one
  address. A provider, who has no barn, is counted per provider and address. Guardian copies sent on file
  (``minor_communication.tell_guardians_of_invite``) ride on these sends, so this count bounds them too.
* **per person** (50; 20 for a service provider): everything one person sends, across all their barns and every route.
* **per barn** (50): everything one barn's people send together.

A barn that has never paid (no plan in force and no money ever collected, ``paywall_gate.workspace_has_paid``) can be
given a lower person and barn number with ``OUTBOUND_INVITE_NEVER_PAID_CAP``. It defaults to the same 50, so the
founder's answer (item 21p) is a setting, not a code change; while the two are equal nothing is looked up.

A refusal is a 429 with ``Retry-After`` in seconds and words that never depend on the address: the same for an
address with an account as for one without, and the server never prints a clock time (the screen formats the wait in
the person's own zone). The counters hold only a keyed hash of the address (``auth_abuse.identifier_tag``), in Mongo
with a TTL, one atomic update per budget, so they hold across restarts and instances. A database failure is logged and
the mail goes, as the recovery limits do: a blip must not stop a barn inviting its people. It is not silent: each time,
``runtime_state.mark_degraded("outbound_invite_limits")`` counts it, and the readiness read (``/api/health/ready``,
``degraded``) shows the count and the last time. A dead store fails the invitation's own write too, so nothing is
mailed then; failing open matters only for a fault on this collection alone.

Known limit (lead, 14 Nov 2026): plus-aliases and other provider-specific forms of one inbox count as separate
addresses. The person and barn budgets still bound them; normalising by provider could merge two real people's
addresses.
"""
from __future__ import annotations

import logging
import math
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Tuple

from fastapi import HTTPException

logger = logging.getLogger(__name__)

COLLECTION = "outbound_invite_limits"
KINDS = frozenset({"invite", "invite_resend", "guardian_invite", "owner_record_invite", "provider_client_request"})
SCOPES = ("address", "person", "barn")   # the order they are spent in; the first refusal is the one reported

# Settings (lead's defaults, founder item 21p open): every one an environment value, read at call time.
DEFAULTS = {
    "OUTBOUND_INVITE_WINDOW_HOURS": 24,
    "OUTBOUND_INVITE_ADDRESS_CAP": 3,
    "OUTBOUND_INVITE_PERSON_CAP": 50,
    "OUTBOUND_INVITE_BARN_CAP": 50,
    "OUTBOUND_INVITE_NEVER_PAID_CAP": 50,
    "OUTBOUND_INVITE_PROVIDER_CAP": 20,
}

WORDS = {
    "address": "This address has already been sent {cap} invitation {emails} in the last {window}.",
    "person": "You've sent {cap} invitation {emails} in the last {window}.",
    "barn": "Your barn has sent {cap} invitation {emails} in the last {window}.",
}
TRY_LATER = " You can send more later."


def _setting(name: str, env: Optional[Mapping[str, str]] = None) -> int:
    """A whole number of at least 1; anything unreadable falls back to the default with a warning (never a 500)."""
    raw = ((env if env is not None else os.environ).get(name) or "").strip()
    if not raw:
        return DEFAULTS[name]
    try:
        value = int(raw)
        if value < 1:
            raise ValueError("a limit must allow at least one mail")
        return value
    except ValueError:
        logger.warning("outbound_invites: unreadable %s=%r, using %s", name, raw, DEFAULTS[name])
        return DEFAULTS[name]


def window_seconds(env: Optional[Mapping[str, str]] = None) -> int:
    return _setting("OUTBOUND_INVITE_WINDOW_HOURS", env) * 3600


def enabled() -> bool:
    from core.config import rate_limit_enabled
    return rate_limit_enabled()


class LimitReached(HTTPException):
    """429 with Retry-After (seconds) and fixed words naming the budget spent, never the address's account."""

    def __init__(self, scope: str, cap: int, wait_seconds: int):
        hours = window_seconds() // 3600
        wait = max(1, int(wait_seconds))
        super().__init__(429, {
            "code": "invitation_mail_limit", "scope": scope, "retry_after_seconds": wait,
            "message": WORDS[scope].format(cap=cap, emails="email" if cap == 1 else "emails",
                                           window="hour" if hours == 1 else f"{hours} hours") + TRY_LATER,
        }, headers={"Retry-After": str(wait)})
        self.scope = scope


@dataclass
class Claim:
    """What one send recorded: the counter keys and the instant, so a send known not to have happened can give them
    back (see ``release``)."""
    keys: List[str] = field(default_factory=list)
    at: Optional[datetime] = None


# ---- who and where -----------------------------------------------------------------------------------------------

def _is_provider(actor: Mapping[str, Any]) -> bool:
    from core.provider_access import is_provider_user   # call time: harnesses stub core modules
    return bool(is_provider_user(dict(actor)))


async def _caps(db, actor: Mapping[str, Any], barn_id: Optional[str]) -> Dict[str, int]:
    person = _setting("OUTBOUND_INVITE_PROVIDER_CAP") if _is_provider(actor) else _setting("OUTBOUND_INVITE_PERSON_CAP")
    barn = _setting("OUTBOUND_INVITE_BARN_CAP")
    never_paid = _setting("OUTBOUND_INVITE_NEVER_PAID_CAP")
    if barn_id and (never_paid < person or never_paid < barn):
        try:
            from core.paywall_gate import workspace_has_paid
            paid = await workspace_has_paid(db, barn_id)
        except Exception:  # noqa: BLE001 - unknown is treated as paid: a lookup failure must not lower anyone's limit
            logger.warning("outbound_invites: paid status unreadable for %s; using the usual limits", barn_id, exc_info=True)
            paid = True
        if not paid:
            person, barn = min(person, never_paid), min(barn, never_paid)
    return {"address": _setting("OUTBOUND_INVITE_ADDRESS_CAP"), "person": person, "barn": barn}


def _mark_degraded() -> None:
    try:
        from core import runtime_state   # call time; counting must never stop the send
        runtime_state.mark_degraded("outbound_invite_limits")
    except Exception:  # noqa: BLE001
        logger.warning("outbound_invites: could not count a degraded send", exc_info=True)


def _refused(scope: str, cap: int, wait: int, *, actor: Mapping[str, Any], barn_id: Optional[str], kind: str) -> LimitReached:
    """The refusal, with one log line saying who was refused, where and for what: never the address (lead, 13 Nov 2026,
    for the locked-account review). A refusal from ``check`` is logged too, as it is what the person saw."""
    logger.warning("outbound_invites: refused scope=%s cap=%s actor=%s barn=%s kind=%s wait_seconds=%s",
                   scope, cap, actor.get("id"), barn_id, kind, wait)
    return LimitReached(scope, cap, wait)


def _keys(actor: Mapping[str, Any], barn_id: Optional[str], address: str) -> List[Tuple[str, str]]:
    from core.auth_abuse import identifier_tag
    where = f"barn:{barn_id}" if barn_id else f"user:{actor.get('id')}"
    keys = [("address", f"address:{where}:{identifier_tag(address)}"), ("person", f"person:{actor.get('id')}")]
    if barn_id:
        keys.append(("barn", f"barn:{barn_id}"))
    return keys


# ---- the counters ---------------------------------------------------------------------------------------------------

def _now() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(microsecond=now.microsecond // 1000 * 1000)   # to the millisecond Mongo keeps, so equality finds it


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _window(now: datetime, seconds: int) -> dict:
    return {"$filter": {"input": {"$ifNull": ["$hits", []]}, "cond": {"$gt": ["$$this", now - timedelta(seconds=seconds)]}}}


def _wait(hits: List[datetime], cap: int, seconds: int, now: datetime) -> int:
    """Seconds until one more fits: until the hit that must leave the window for the count to drop below ``cap``."""
    hits = sorted(_aware(h) for h in hits)
    return max(1, math.ceil((hits[len(hits) - cap] + timedelta(seconds=seconds) - now).total_seconds()))


_indexed: set = set()


async def _ensure_indexes(db) -> None:
    name = getattr(db, "name", "")
    if name in _indexed:
        return
    _indexed.add(name)
    try:
        await db[COLLECTION].create_index([("expires_at", 1)], expireAfterSeconds=0)
    except Exception:  # noqa: BLE001 - housekeeping only: every decision filters by time
        logger.warning("outbound_invites: TTL index not made", exc_info=True)


async def _spend_one(db, key: str, cap: int, seconds: int, now: datetime) -> Optional[int]:
    """One atomic update: drop hits older than the window, then add ``now`` if fewer than ``cap`` remain.
    None when it was recorded; otherwise the seconds until one more fits."""
    from pymongo import ReturnDocument
    doc = await db[COLLECTION].find_one_and_update(
        {"_id": key},
        [{"$set": {"hits": _window(now, seconds)}},
         {"$set": {"allowed": {"$lt": [{"$size": "$hits"}, cap]}}},
         {"$set": {"hits": {"$cond": ["$allowed", {"$concatArrays": ["$hits", [now]]}, "$hits"]},
                   "expires_at": now + timedelta(seconds=seconds)}}],
        upsert=True, return_document=ReturnDocument.AFTER)
    return None if doc.get("allowed") else _wait(doc.get("hits") or [], cap, seconds, now)


def _without_one(value: datetime) -> dict:
    """``hits`` with one occurrence of ``value`` taken out (two sends can share a millisecond; each gives back its own)."""
    items = {"$ifNull": ["$hits", []]}
    at = {"$indexOfArray": [items, value]}
    before = {"$cond": [{"$gt": [at, 0]}, {"$slice": [items, at]}, []]}
    after = {"$slice": [items, {"$add": [at, 1]}, {"$max": [{"$size": items}, 1]}]}
    return {"$cond": [{"$lt": [at, 0]}, items, {"$concatArrays": [before, after]}]}


async def _give_back(db, keys: List[str], at: datetime) -> None:
    for key in keys:
        try:
            await db[COLLECTION].update_one({"_id": key}, [{"$set": {"hits": _without_one(at)}}])
        except Exception:  # noqa: BLE001 - the worst case is a send counted that never went
            logger.warning("outbound_invites: a hit could not be given back", exc_info=True)


# ---- the one call each route makes ----------------------------------------------------------------------------------

async def check(db, *, actor: Mapping[str, Any], barn_id: Optional[str], address: str, kind: str) -> None:
    """Read-only: raise ``LimitReached`` if a send now would be refused, recording nothing. For an editor's preflight,
    so an ordinary refusal comes back before anything is claimed; ``spend`` still decides."""
    assert kind in KINDS, kind
    if not enabled():
        return
    try:
        caps, seconds, now = await _caps(db, actor, barn_id), window_seconds(), _now()
        for scope, key in _keys(actor, barn_id, address):
            row = await db[COLLECTION].find_one({"_id": key}, {"hits": 1}) or {}
            hits = [h for h in row.get("hits") or [] if _aware(h) > now - timedelta(seconds=seconds)]
            if len(hits) >= caps[scope]:
                raise _refused(scope, caps[scope], _wait(hits, caps[scope], seconds, now), actor=actor, barn_id=barn_id, kind=kind)
    except LimitReached:
        raise
    except Exception:  # noqa: BLE001 - spend decides; a read failure here only skips the early answer
        logger.warning("outbound_invites: check unavailable", exc_info=True)
        _mark_degraded()


async def spend(db, *, actor: Mapping[str, Any], barn_id: Optional[str], address: str, kind: str) -> Claim:
    """Record one mail to ``address`` against every budget, or raise ``LimitReached`` having recorded nothing (a budget
    spent before the one that refused is given back). Call it before anything is written for the send."""
    assert kind in KINDS, kind
    if not enabled():
        return Claim()
    taken: List[str] = []
    now = _now()
    try:
        await _ensure_indexes(db)
        caps, seconds = await _caps(db, actor, barn_id), window_seconds()
        for scope, key in _keys(actor, barn_id, address):
            wait = await _spend_one(db, key, caps[scope], seconds, now)
            if wait is not None:
                await _give_back(db, taken, now)
                raise _refused(scope, caps[scope], wait, actor=actor, barn_id=barn_id, kind=kind)
            taken.append(key)
        return Claim(taken, now)
    except LimitReached:
        raise
    except Exception:  # noqa: BLE001 - a database blip must not stop a barn inviting its people
        logger.warning("outbound_invites: limits unavailable; sending", exc_info=True)
        _mark_degraded()
        return Claim(taken, now)   # what was recorded before the failure, so a refused mail still gives it back


async def release(db, claim: Optional[Claim]) -> None:
    """Give back the hits this claim recorded, ONLY when the send is known not to have happened (lead, 14 Nov 2026):
    the provider definitely refused the mail (error, sandbox), or the write before it was refused without writing
    (a compare-and-set's 409, a duplicate key, the reservation's own 409). A write or mail whose outcome is unknown
    stays counted: it may have gone."""
    if claim and claim.at and claim.keys:
        await _give_back(db, claim.keys, claim.at)


async def available_at(db, *, actor: Mapping[str, Any], barn_id: Optional[str], addresses: List[str]) -> Dict[str, Optional[str]]:
    """For a list screen: when each address can next be mailed by this barn (ISO instant), or None if it can be now.
    Only the per-address budget, which the screen's rows show; the person and barn budgets answer when spent."""
    out: Dict[str, Optional[str]] = {a: None for a in addresses}
    if not enabled() or not addresses:
        return out
    try:
        cap, seconds, now = _setting("OUTBOUND_INVITE_ADDRESS_CAP"), window_seconds(), _now()
        by_key = {dict(_keys(actor, barn_id, a))["address"]: a for a in addresses}
        async for row in db[COLLECTION].find({"_id": {"$in": list(by_key)}}, {"hits": 1}):
            hits = [h for h in row.get("hits") or [] if _aware(h) > now - timedelta(seconds=seconds)]
            if len(hits) >= cap:
                out[by_key[row["_id"]]] = (now + timedelta(seconds=_wait(hits, cap, seconds, now))).isoformat()
    except Exception:  # noqa: BLE001 - the screen then simply offers the button; the server still decides
        logger.warning("outbound_invites: availability unreadable", exc_info=True)
    return out
