"""One subscription Checkout in flight for an account, and for a person (lead, 13 Nov 2026).

The fault. ``POST /subscriptions/checkout`` decides the trial from the subscription rows on the account, and a row
appears only when ``checkout.session.completed`` is processed. Between paying and that webhook the account still reads
as never subscribed, and the Billing page (the pay button and the plan grid) still offers Checkout. A second press opened
a second Checkout with a second trial: two subscriptions on one customer, both charging, and the app showing one. An
invited provider, who gets no trial, was charged twice the same day. The gap is seconds when the webhook is prompt and
has no upper bound while delivery fails.

The rule. The last Checkout session is remembered, and a new request is answered from that session's state at Stripe
before anything is created:

    complete, and its subscription has no row yet     409: the checkout is being confirmed; nothing is created
    open, this person's, same account and terms       the same session's URL again; nothing is created
    open, this person's, for anything else            it is expired at Stripe, then a new session is made
    open, another person's, on this account           409 while it is recent (they may be paying on it); expired after
    complete, and its subscription has a row here     the memory is cleared and the request goes on as before
    expired, or unknown to Stripe                     the memory is cleared and a new session is made

Everything remembered is read before anything is answered, and a refusal comes first: a session to hand back on the
account never hides a payment still being confirmed for the person (independent review, 13 Nov 2026).

Remembered twice, for the account and for the person, and a request is answered from either. A barn owner pays in
their private workspace, creates the barn before the webhook lands, and opens Billing as the new barn's manager: that
request resolves the new barn, which remembers nothing, and the person's own memory is what stops a second plan being
sold.

The memory is a collection of its own (``checkout_in_flight``), one document for an account and one for a person, keyed
by who it is for. Not a field on the user or the barn row: user rows are returned to the browser with a list of fields
to leave OUT, so a new field there is shown until someone hides it. And an ``_id`` can only be inserted once, which is
exactly "written only where nothing is remembered".

The terms. A session carries the trial, the price and the tax decided when it was made, and returns the person to
the origin it was opened from. The page says what today's Checkout does, so an old session is handed back only when a
new one would carry the same terms. It is handed back only to the person who opened it: its subscription will name
them as its buyer.

When Stripe cannot be read the request is refused (503): the next step would be a Stripe create anyway, and "nothing is
in flight" is the one guess that can sell a second plan. A session Stripe says does not exist is different: it will
never be readable (another key, another mode, a restored database), so it is forgotten and holds nobody.

A person who has paid and whose webhook has not landed after ``STUCK_AFTER`` is told to contact support, and the admin
alerts list them (``routes/admin_portal/alerts.py``, ``paid_checkout_not_confirmed``).
"""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

logger = logging.getLogger(__name__)

COLLECTION = "checkout_in_flight"
STUCK_AFTER = timedelta(minutes=10)
# How long another person's open session on the same account is left alone. They may be paying on it; after this it is
# taken to be abandoned (Stripe would keep it open for a day) and is expired for the next person who asks.
OTHERS_OPEN_FOR = timedelta(minutes=30)
CONFIRMING = {
    "code": "checkout_being_confirmed",
    "message": "Your checkout is being confirmed. This usually takes a few seconds. Refresh this page in a moment.",
}
NOT_CONFIRMED = {
    "code": "checkout_not_confirmed",
    "message": "Your checkout was completed, but we have not been able to confirm it yet. You do not need to do it "
               "again. Contact support@equine-sync.com and we will put it right.",
}
# The same two refusals for someone who did not open that checkout (another manager of the account): it is not
# "their" checkout, and they have nothing to do again (independent review, 14 Nov 2026). Same codes.
CONFIRMING_FOR_ACCOUNT = {
    "code": "checkout_being_confirmed",
    "message": "A checkout for this account is being confirmed. This usually takes a few seconds. Refresh this page "
               "in a moment.",
}
NOT_CONFIRMED_FOR_ACCOUNT = {
    "code": "checkout_not_confirmed",
    "message": "A checkout for this account was completed, but we have not been able to confirm it yet. Please do "
               "not pay again. Contact support@equine-sync.com and we will put it right.",
}
# A plan was stored for the account while this request was reading Stripe: what the request decided (its trial) was
# decided before that. Said to whoever pressed, payer or not. The words say only what is known: the account's plans
# changed. Usually a plan was just confirmed, but any new row gets this answer (independent review, 15 Nov 2026).
JUST_CONFIRMED = {
    "code": "checkout_plan_just_confirmed",
    "message": "The plans on this account have just changed. Refresh this page to see them.",
}
ANOTHER_OPEN = {
    "code": "checkout_already_open",
    "message": "Another checkout was just opened for this account. Finish that one, or try again in a little while.",
}
UNREADABLE = "We couldn't check your last checkout with our payment processor. Nothing was charged; please try again in a moment."


def terms(*, price_id: str, trial_days: Optional[int], tax_at_checkout: bool, origin: str) -> Dict[str, Any]:
    """What a session carries that the page makes a promise about, and where it returns the person to. Two sessions
    with equal terms are the same offer."""
    return {"price_id": price_id, "trial_days": int(trial_days or 0), "tax_at_checkout": bool(tax_at_checkout),
            "origin": origin}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_dict(obj: Any) -> Dict[str, Any]:
    return obj if isinstance(obj, dict) else obj.to_dict()


def _ref(value: Any) -> Optional[str]:
    return value.get("id") if isinstance(value, dict) else value


def _older_than(stamp: Any, age: timedelta) -> bool:
    """Whether a stored time is at least ``age`` ago. An unreadable one counts as old."""
    try:
        return _now() - datetime.fromisoformat(str(stamp).replace("Z", "+00:00")) >= age
    except Exception:
        return True


def others_open(memory: Dict[str, Any]) -> Dict[str, Any]:
    """The refusal for another person's open session on this account, while it is recent: it says when a new one
    can be started here, not only that one is open (lead, 14 Nov 2026). It names no one. The time is given as
    minutes from now, which is true in any time zone; the same number of seconds rides in the detail."""
    try:
        opened = datetime.fromisoformat(str(memory.get("created_at")).replace("Z", "+00:00"))
        minutes = max(1, math.ceil((opened + OTHERS_OPEN_FOR - _now()).total_seconds() / 60))
    except Exception:
        minutes = math.ceil(OTHERS_OPEN_FOR.total_seconds() / 60)
    return {"code": ANOTHER_OPEN["code"], "retry_after_seconds": minutes * 60,
            "message": "A checkout is already open for this account. If it is not finished, a new one can be started "
                       f"here in about {minutes} minute{'' if minutes == 1 else 's'}."}


def _key(holder: str, holder_id: str) -> str:
    return f"{holder}:{holder_id}"


def _memory(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    return {k: v for k, v in doc.items() if k not in ("_id", "holder")} if doc else None


async def _memories(db, user: Dict[str, Any], account: Dict[str, Any]) -> List[Dict[str, Any]]:
    """What the account and the person each remember, read fresh, one entry per session."""
    docs = [await db[COLLECTION].find_one({"_id": _key("account", account["id"])}),
            await db[COLLECTION].find_one({"_id": _key("person", user["id"])})]
    seen: Dict[str, Dict[str, Any]] = {}
    for doc in docs:
        memory = _memory(doc)
        if memory and memory.get("session_id"):
            seen.setdefault(memory["session_id"], memory)
    return list(seen.values())


async def forget(db, session_id: Optional[str]) -> None:
    """Clear a session's memory wherever it was written: for the account it named and the person who opened it.
    Called by the webhook once the session's subscription is stored, whichever barn that subscription is then filed
    on."""
    if not session_id:
        return
    await db[COLLECTION].delete_many({"session_id": session_id})


async def _write_where_empty(db, memory: Dict[str, Any]) -> Dict[str, bool]:
    """Write a memory for the person and for the account, each only where nothing is remembered. Says which writes
    landed. The document's ``_id`` is who it is for, so an insert that finds one there is refused by MongoDB itself."""
    landed = {}
    for holder, holder_id in (("person", memory["user_id"]), ("account", memory["account_id"])):
        try:
            await db[COLLECTION].insert_one({"_id": _key(holder, holder_id), "holder": holder, **memory})
            landed[holder] = True
        except DuplicateKeyError:
            landed[holder] = False
    return landed


async def _refuse_unconfirmed(db, memory: Dict[str, Any], plan_id: Optional[str], *, mine: bool) -> None:
    """Completed, and its subscription is not stored yet. The first time this is seen is stamped on the memory, with
    the subscription Stripe made for it; from ``STUCK_AFTER`` after that the person is sent to support and the
    admin alert lists them. ``mine``: whether the person asking opened that checkout; the words differ."""
    session_id = memory["session_id"]
    seen = memory.get("complete_seen_at")
    if not seen:
        seen = _now().isoformat()
        await db[COLLECTION].update_many({"session_id": session_id, "complete_seen_at": {"$in": [None]}},
                                         {"$set": {"complete_seen_at": seen, "subscription_id": plan_id}})
    if _older_than(seen, STUCK_AFTER):
        logger.error("checkout: session %s for account %s (user %s) was completed and has had no subscription stored "
                     "for over %d minutes; its webhook has not been processed", session_id, memory.get("account_id"),
                     memory.get("user_id"), STUCK_AFTER.total_seconds() // 60)
        raise HTTPException(409, dict(NOT_CONFIRMED if mine else NOT_CONFIRMED_FOR_ACCOUNT))
    raise HTTPException(409, dict(CONFIRMING if mine else CONFIRMING_FOR_ACCOUNT))


async def _expire(client, session_id: str) -> None:
    try:
        await asyncio.to_thread(client.v1.checkout.sessions.expire, session_id)
    except Exception as error:
        # It may have completed in that instant: then the next press reads it as complete and is told the checkout
        # is being confirmed. Either way two sessions are never left open.
        logger.warning("checkout: open session %s could not be expired (%s); the request is refused", session_id,
                       type(error).__name__)
        raise HTTPException(503, UNREADABLE) from error


async def in_flight(db, client, *, user: Dict[str, Any], account: Dict[str, Any],
                    wanted: Dict[str, Any], replace: bool = True) -> Optional[Dict[str, Any]]:
    """Answer a checkout request from what is already in flight for the account or the person.

    Returns the session to hand back (``{"url", "id"}``), or None when a new one may be made. Raises 409 when a
    checkout is being confirmed or another person's is open on the account, and 503 when Stripe cannot be read or an
    open session cannot be expired.

    ``replace=False`` only looks: no open session is expired. That is for the request that lost the race to remember
    its own session; it must not expire the winner's, which someone may be paying on."""
    opened: List[Dict[str, Any]] = []
    unconfirmed: List[Any] = []
    for memory in await _memories(db, user, account):
        session_id = memory["session_id"]
        try:
            session = _as_dict(await asyncio.to_thread(client.v1.checkout.sessions.retrieve, session_id))
        except Exception as error:
            if getattr(error, "code", None) == "resource_missing":
                # Stripe has no such session and never will: forgotten, or it would refuse this person for good.
                logger.warning("checkout: remembered session %s is unknown to Stripe; it is forgotten", session_id)
                await forget(db, session_id)
                continue
            logger.warning("checkout: session %s could not be read (%s); the request is refused", session_id,
                           type(error).__name__)
            raise HTTPException(503, UNREADABLE) from error
        status = (session.get("status") or "").lower()
        if status == "complete":
            plan_id = _ref(session.get("subscription"))
            if plan_id and await db.subscriptions.find_one({"stripe_subscription_id": plan_id}, {"_id": 1}):
                await forget(db, session_id)      # processed: the webhook's own clear was lost, or is a moment behind
            else:
                unconfirmed.append((memory, plan_id))
        elif status == "open":
            opened.append({"memory": memory, "url": session.get("url")})
        else:
            await forget(db, session_id)          # expired
    # A refusal first: nothing is handed back or expired while a checkout is being confirmed for this account or
    # this person, whichever of them remembers it.
    for memory, plan_id in unconfirmed:
        await _refuse_unconfirmed(db, memory, plan_id, mine=memory.get("user_id") == user["id"])
    held = None
    for found in opened:
        memory, session_id = found["memory"], found["memory"]["session_id"]
        mine = memory.get("user_id") == user["id"]
        if mine and memory.get("account_id") == account["id"] and memory.get("terms") == wanted and found["url"]:
            held = {"url": found["url"], "id": session_id, "memory": memory}
            continue
        if not replace or (not mine and not _older_than(memory.get("created_at"), OTHERS_OPEN_FOR)):
            # Another person's recent session on this account: they may be paying on it, and handing it over would
            # make them the buyer of a plan this person paid for. Or this request may not replace anything.
            raise HTTPException(409, dict(ANOTHER_OPEN) if mine else others_open(memory))
        await _expire(client, session_id)
        await forget(db, session_id)
    if held is None:
        return None
    # A memory written for the person and lost before the account's (a failure between the two writes) is completed
    # here, so the next person to ask about this account sees it too.
    landed = await _write_where_empty(db, held["memory"])
    if not landed["account"]:
        # The account already remembers a session. Usually this one. But if the account's half was the lost one,
        # another manager may have recorded THEIR session there after this request read the empty slot: handing this
        # one back then leaves two payable sessions for one account (CodeRabbit, 15 Nov 2026). This one goes; the
        # account's stands, and this person is told as anyone else asking about it would be.
        standing = _memory(await db[COLLECTION].find_one({"_id": _key("account", account["id"])}))
        if standing and standing["session_id"] != held["id"]:
            await _expire(client, held["id"])
            await forget(db, held["id"])
            raise HTTPException(409, dict(ANOTHER_OPEN) if standing.get("user_id") == user["id"] else others_open(standing))
    return {"url": held["url"], "id": held["id"]}


async def remember(db, *, user: Dict[str, Any], account: Dict[str, Any], session_id: str, plan_tier_code: str,
                   billing_cycle: str, wanted: Dict[str, Any]) -> bool:
    """Record the session just made, for the person and for the account. Each write lands only where nothing is
    remembered, so of two requests that both found nothing in flight one loses, and is told so (False): it must
    expire the session it made and answer from the winner's."""
    memory = {"session_id": session_id, "account_id": account["id"], "user_id": user["id"],
              "plan_tier_code": plan_tier_code, "billing_cycle": billing_cycle, "terms": wanted,
              "created_at": _now().isoformat(), "complete_seen_at": None, "subscription_id": None}
    landed = await _write_where_empty(db, memory)
    if landed["person"] and landed["account"]:
        return True
    # Lost for one of them: what this request wrote for the other is taken back, so nothing half-remembers it.
    await forget(db, session_id)
    return False


async def take_back(db, client, session_id: str) -> None:
    """Expire a session this request made AND remembered, and forget it: a plan came into force for the account while
    the session was being made. If it cannot be expired the request is refused (503) and the memory stays, so the
    session is still accounted for."""
    await _expire(client, session_id)
    await forget(db, session_id)


async def expire_others(db, get_client, *, account_ids, keep: Optional[str],
                        creator_account: Optional[str] = None, creator_tiers=()) -> List[str]:
    """A plan has just been stored for an account: every OTHER session still remembered for it is expired and
    forgotten, so it cannot be paid into a second plan beside the one now in force. The checkout route refuses a new
    session there, but a session opened earlier stays payable at Stripe until it expires by itself: another
    manager's whose account half was lost, or one opened on a barn that a plan bought before the barn existed then
    moved to (the lead's review of #1477, 15 Nov 2026).

    ``creator_account``: the own workspace of the person who created the barn the plan landed on. A session they
    opened there for a BARN plan (``creator_tiers``) before the barn existed is remembered for that workspace, not
    for the barn: paid later, it bills their own workspace for a plan the barn already has. It is expired too. A
    session there for a plan of their own (a trainer's, an owner's) is not a second barn plan and is left alone.

    Best effort, for the webhook that stored the plan: it never raises. A session that cannot be expired keeps its
    memory, so it is still accounted for. If it was paid in that instant, then until its plan is stored the route's
    next read finds it complete and the admin alert for a completed Checkout with no plan lists it; once its plan
    IS stored, the account has two plans in force, which the two-plans alert lists
    (``routes.subscriptions.accounts_with_two_plans_in_force``). Neither plan is cancelled automatically.
    ``get_client`` makes the Stripe client, and is called only when there is a session to expire: an ordinary event
    reads one collection and nothing else. Returns the sessions expired."""
    wanted = sorted({account_id for account_id in account_ids if isinstance(account_id, str) and account_id})
    if not wanted:
        return []
    tiers = sorted({tier for tier in creator_tiers if isinstance(tier, str) and tier})
    expired: List[str] = []
    try:
        # Every one: a session left unread here stays payable (CodeRabbit, 15 Nov 2026).
        docs = await db[COLLECTION].find({"account_id": {"$in": wanted}}).to_list(length=None)
        if isinstance(creator_account, str) and creator_account and creator_account not in wanted and tiers:
            try:
                docs += await db[COLLECTION].find(
                    {"account_id": creator_account, "plan_tier_code": {"$in": tiers}}).to_list(length=None)
            except Exception as error:
                # This read only adds to the barn's own sessions, read above: they are still expired.
                logger.warning("checkout: the sessions of the barn's creator could not be read (%s)", type(error).__name__)
    except Exception:
        logger.exception("checkout: the sessions remembered for %s could not be read; none was expired", wanted)
        return expired
    client = None
    for session_id in sorted({doc.get("session_id") for doc in docs} - {None, "", keep}):
        try:
            client = client or get_client()
            await asyncio.to_thread(client.v1.checkout.sessions.expire, session_id)
            await forget(db, session_id)
            expired.append(session_id)
        except Exception as error:
            logger.warning("checkout: session %s, remembered for an account a plan has just been stored on, could "
                           "not be expired (%s); it stays remembered", session_id, type(error).__name__)
    return expired


async def withdraw(client, session_id: str) -> None:
    """Expire a session this request made and lost the race to remember. If it cannot be expired the request is
    refused, and the session is named as an error: it is open at Stripe and nothing here remembers it."""
    try:
        await asyncio.to_thread(client.v1.checkout.sessions.expire, session_id)
    except Exception as error:
        logger.error("checkout: session %s lost the race to be remembered and could not be expired; it is open at "
                     "Stripe and is NOT remembered", session_id, exc_info=True)
        raise HTTPException(503, UNREADABLE) from error
