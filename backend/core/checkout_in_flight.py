"""One subscription Checkout in flight for an account, and for a person (lead, 13 Nov 2026).

The fault. ``POST /subscriptions/checkout`` decides the trial from the subscription rows on the account, and a row
appears only when ``checkout.session.completed`` is processed. Between paying and that webhook the account still reads
as never subscribed, and the Billing page (the pay button and the plan grid) still offers Checkout. A second press opened
a second Checkout with a second trial: two subscriptions on one customer, both charging, and the app showing one. An
invited provider, who gets no trial, was charged twice the same day. The gap is seconds when the webhook is prompt and
has no upper bound while delivery fails.

The rule. The last Checkout session is remembered, and a new request is answered from that session's state at Stripe
before anything is created:

    open, for the same account and the same terms     the same session's URL again; nothing is created
    open, for anything else                           it is expired at Stripe, then a new session is made
    complete, and its subscription has a row here     the memory is cleared and the request goes on as before
    complete, and its subscription has no row yet     409: the payment is being confirmed; nothing is created
    expired                                           the memory is cleared and a new session is made

Remembered twice, on the account row and on the person's row, and a request is answered from either. A barn owner pays
in their private workspace, creates the barn before the webhook lands, and opens Billing as the new barn's manager: that
request resolves the new barn, which remembers nothing, and the person's row is what stops a second plan being sold.

The terms. A session carries the trial, the price and the tax decided when it was made. The page says what today's
Checkout does, so an old session is handed back only when a new one would carry the same terms.

When Stripe cannot be read the request is refused (503): the next step would be a Stripe create anyway, and "nothing is
in flight" is the one guess that can sell a second plan.

A person who has paid and whose webhook has not landed after ``STUCK_AFTER`` is told to contact support, and the admin
alerts list them (``routes/admin_portal/alerts.py``, ``paid_checkout_not_confirmed``).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException

logger = logging.getLogger(__name__)

FIELD = "last_checkout"
STUCK_AFTER = timedelta(minutes=10)
CONFIRMING = {
    "code": "checkout_being_confirmed",
    "message": "Your payment is being confirmed. This usually takes a few seconds. Refresh this page in a moment.",
}
NOT_CONFIRMED = {
    "code": "checkout_not_confirmed",
    "message": "Your payment went through, but we have not been able to confirm it yet. Nothing more needs paying. "
               "Contact support@equine-sync.com and we will put it right.",
}
ANOTHER_OPEN = {
    "code": "checkout_already_open",
    "message": "Another checkout was just opened for this account. Finish that one, or try again in a moment.",
}
UNREADABLE = "We couldn't check your last checkout with our payment processor. Nothing was charged; please try again in a moment."


def terms(*, price_id: str, trial_days: Optional[int], tax_at_checkout: bool) -> Dict[str, Any]:
    """What a session carries that the page makes a promise about. Two sessions with equal terms are the same offer."""
    return {"price_id": price_id, "trial_days": int(trial_days or 0), "tax_at_checkout": bool(tax_at_checkout)}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_dict(obj: Any) -> Dict[str, Any]:
    return obj if isinstance(obj, dict) else obj.to_dict()


def _ref(value: Any) -> Optional[str]:
    return value.get("id") if isinstance(value, dict) else value


async def _memories(db, user: Dict[str, Any], account: Dict[str, Any]) -> List[Dict[str, Any]]:
    """What the account and the person each remember, read fresh, one entry per session."""
    rows = [await db.barns.find_one({"id": account["id"]}, {"_id": 0, FIELD: 1}) or {},
            await db.users.find_one({"id": user["id"]}, {"_id": 0, FIELD: 1}) or {}]
    seen: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        memory = row.get(FIELD)
        if isinstance(memory, dict) and memory.get("session_id"):
            seen.setdefault(memory["session_id"], memory)
    return list(seen.values())


async def forget(db, session_id: Optional[str]) -> None:
    """Clear a session's memory wherever it was written: the account it named and the person who opened it. Called by
    the webhook once the session's subscription is stored, whichever barn that subscription is then filed on."""
    if not session_id:
        return
    await db.barns.update_many({f"{FIELD}.session_id": session_id}, {"$unset": {FIELD: ""}})
    await db.users.update_many({f"{FIELD}.session_id": session_id}, {"$unset": {FIELD: ""}})


async def _refuse_unconfirmed(db, memory: Dict[str, Any]) -> None:
    """Paid, and its subscription is not stored yet. The first time this is seen is stamped on the memory; from
    ``STUCK_AFTER`` after that the person is sent to support and the admin alert lists them."""
    session_id = memory["session_id"]
    seen = memory.get("complete_seen_at")
    if not seen:
        seen = _now().isoformat()
        for collection in (db.barns, db.users):
            await collection.update_many({f"{FIELD}.session_id": session_id, f"{FIELD}.complete_seen_at": {"$in": [None]}},
                                         {"$set": {f"{FIELD}.complete_seen_at": seen}})
    try:
        stuck = _now() - datetime.fromisoformat(str(seen).replace("Z", "+00:00")) >= STUCK_AFTER
    except Exception:
        stuck = True
    if stuck:
        logger.error("checkout: session %s for account %s (user %s) was paid and has had no subscription stored for "
                     "over %d minutes; its webhook has not been processed", session_id, memory.get("account_id"),
                     memory.get("user_id"), STUCK_AFTER.total_seconds() // 60)
        raise HTTPException(409, dict(NOT_CONFIRMED))
    raise HTTPException(409, dict(CONFIRMING))


async def in_flight(db, client, *, user: Dict[str, Any], account: Dict[str, Any],
                    wanted: Dict[str, Any], replace: bool = True) -> Optional[Dict[str, Any]]:
    """Answer a checkout request from the session already in flight, if there is one.

    Returns the session to hand back (``{"url", "id"}``), or None when a new one may be made. Raises 409 when a
    payment is being confirmed, and 503 when Stripe cannot be read or an open session cannot be expired.

    ``replace=False`` only looks: an open session that is not this offer is left as it is. That is for the request
    that lost the race to remember its own session; it must not expire the winner's, which someone is paying on."""
    for memory in await _memories(db, user, account):
        session_id = memory["session_id"]
        try:
            session = _as_dict(await asyncio.to_thread(client.v1.checkout.sessions.retrieve, session_id))
        except Exception as error:
            logger.warning("checkout: session %s could not be read (%s); the request is refused", session_id,
                           type(error).__name__)
            raise HTTPException(503, UNREADABLE) from error
        status = (session.get("status") or "").lower()
        if status == "complete":
            plan_id = _ref(session.get("subscription"))
            if plan_id and await db.subscriptions.find_one({"stripe_subscription_id": plan_id}, {"_id": 1}):
                await forget(db, session_id)      # processed: the webhook's own clear was lost, or is a moment behind
                continue
            await _refuse_unconfirmed(db, memory)
        if status == "open":
            if memory.get("account_id") == account["id"] and memory.get("terms") == wanted and session.get("url"):
                return {"url": session["url"], "id": session_id}
            if not replace:
                raise HTTPException(409, dict(ANOTHER_OPEN))
            try:
                await asyncio.to_thread(client.v1.checkout.sessions.expire, session_id)
            except Exception as error:
                # It may have completed in that instant: then the next press reads it as complete and is told the
                # payment is being confirmed. Either way two sessions are never left open.
                logger.warning("checkout: open session %s could not be expired (%s); the request is refused",
                               session_id, type(error).__name__)
                raise HTTPException(503, UNREADABLE) from error
        await forget(db, session_id)              # expired, or expired just now
    return None


async def remember(db, *, user: Dict[str, Any], account: Dict[str, Any], session_id: str, plan_tier_code: str,
                   billing_cycle: str, wanted: Dict[str, Any]) -> bool:
    """Record the session just made, on the person's row and the account's. Each write requires that nothing is
    remembered there, so of two requests that both found nothing in flight one loses, and is told so (False): it must
    expire the session it made and answer from the winner's."""
    memory = {"session_id": session_id, "account_id": account["id"], "user_id": user["id"],
              "plan_tier_code": plan_tier_code, "billing_cycle": billing_cycle, "terms": wanted,
              "created_at": _now().isoformat(), "complete_seen_at": None}
    nothing = {f"{FIELD}.session_id": {"$in": [None]}}
    mine = await db.users.update_one({"id": user["id"], **nothing}, {"$set": {FIELD: memory}})
    if mine.matched_count != 1 and await db.users.find_one({"id": user["id"]}, {"_id": 1}) is not None:
        return False        # this person has another Checkout in flight: remembered a moment ago by another request
    # (No match and no row at all: a caller with no stored user row. A signed-in person always has one; a few
    # harnesses do not store theirs. The account's memory then stands alone, and nothing is refused for it.)
    theirs = await db.barns.update_one({"id": account["id"], **nothing}, {"$set": {FIELD: memory}})
    if theirs.matched_count != 1:
        await db.users.update_one({"id": user["id"], f"{FIELD}.session_id": session_id}, {"$unset": {FIELD: ""}})
        return False
    return True


async def withdraw(client, session_id: str) -> None:
    """Expire a session this request made and lost the race to remember. If it cannot be expired the request is
    refused, and the session is named as an error: it is open at Stripe and nothing here remembers it."""
    try:
        await asyncio.to_thread(client.v1.checkout.sessions.expire, session_id)
    except Exception as error:
        logger.error("checkout: session %s lost the race to be remembered and could not be expired; it is open at "
                     "Stripe and is NOT remembered", session_id, exc_info=True)
        raise HTTPException(503, UNREADABLE) from error
