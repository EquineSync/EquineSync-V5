"""PR F: the notice before a free period ends, in app and by email, and what the Billing page says about it.

The days and the words are the lead's, approved on #2136 (comment 7882733336):
- Only the free period's holder, only where the payment gate covers the account (``paywall_gate.workspace_covered``:
  covered by its rules and never paid), and only while the free period is still the workspace's plan (its pointer):
  once a paid plan has been chosen, nothing.
- 14 days and 3 days before the end (``KINDS``). Only the notices still ahead when the end was set are sent: a free
  period given with 10 days left gets the 3-day notice only. When the end was set is read from the billing ledger's
  newest row that set this end (a grant, a set-up, or a move). A moved end sends again for the new end; one ended
  (status no longer active) sends none, nor one whose end has passed.
- Each notice goes out once per free period, end and kind: its claim in ``COLLECTION`` is keyed by the three, written
  before anything is sent, so a repeated or a concurrent pass sends nothing twice. A mail the service did not take is
  tried again on a later pass (``MAX_ATTEMPTS`` in all); the in-app notice is written once.
- The email's words for what happens at the end are the payment gate's own (``read_only_words``), so the two cannot
  drift. Ends are written as the set-up email writes them (``admin_setup.end_words``).
- The pass runs in the subscription email loop (core/lifespan.py), under its switch, and behind
  FINANCE_FEATURES=free_period: off, it reads and sends nothing.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Mapping, Optional

logger = logging.getLogger("equinesync.free_period_notices")

KINDS = (("days_3", 3), ("days_14", 14))        # the most recent first: when two are due, the later one is sent
COLLECTION = "free_period_notices"
MAX_ATTEMPTS = 5
LEASE = timedelta(minutes=30)          # a claim left "sending" this long by a stopped process is taken back
TEMPLATE = "free_period_ending"
EVENT_TYPE = "free_period.ending"
TITLE = "Free Plan Ending"
BUTTON = "Choose a Plan"
BILLING_PATH = "/billing/subscription"
# The ledger actions that set a free period's end (routes/admin_billing_actions.py). A set-up link sent again keeps
# the end, so it is not one of them.
END_SETTERS = ("free_period.grant", "free_period.set_up", "free_period.extend", "free_period.shorten",
               "free_period.reopen")
_DELIVERED = frozenset({"sent", "dev_logged", "sandbox"})   # as services/subscription_email_dispatcher.py counts them


def backoff(attempts: int) -> timedelta:
    """How long after a try that the mail service did not take the next one waits: 15 minutes, then 30, 60 and 120,
    so five tries span about four hours of a mail provider's outage, not one."""
    return timedelta(minutes=15 * 2 ** max(attempts - 1, 0))


def claim_key(row: Mapping[str, Any], kind: str) -> str:
    """A notice's claim key: the free period, its end and the notice. A comped row moved to the barn its holder
    created takes a new id (core/barn_plan.settle) and keeps the old one as ``moved_from_row_id``: the key is made from
    the first, so the move sends nothing again."""
    from core import free_periods
    root = row.get("moved_from_row_id") or row.get("id")
    return f"{root}|{row.get(free_periods.FIELD)}|{kind}"


def read_only_words() -> str:
    """What happens at the end, in the payment gate's own words: its refusal's second sentence, started in lower case
    to follow "After that date" ("this workspace is read-only until you choose a plan.")."""
    from core.paywall_gate import FREE_PERIOD_READ_ONLY_DETAIL
    rest = FREE_PERIOD_READ_ONLY_DETAIL.split(". ", 1)[1]
    return rest[0].lower() + rest[1:]


def in_app_words(plan_name: str, end_text: str) -> str:
    return (f"Your free {plan_name} plan ends on {end_text}. Choose a plan on the Billing page before then to keep "
            "adding and changing things.")


def subject(end_text: str) -> str:
    return f"Your free EquineSync plan ends on {end_text}"


def due(end: Optional[datetime], set_at: Optional[datetime], now: datetime) -> Optional[str]:
    """The notice due now for a free period ending at ``end`` whose end was set at ``set_at``, or None. A notice's
    moment is its number of days before the end; it is due from that moment until the end, and only if the moment was
    still ahead when the end was set."""
    if end is None or now >= end:
        return None
    for kind, days in KINDS:
        moment = end - timedelta(days=days)
        if now >= moment and (set_at is None or moment >= set_at):
            return kind
    return None


def _instant(text: Any) -> Optional[datetime]:
    if not isinstance(text, str) or not text:
        return None
    try:
        at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


async def end_set_at(db, row: Mapping[str, Any]) -> Optional[datetime]:
    """When the free period's current end was set: the newest ledger row that set this end, else when it was given."""
    from core import free_periods
    ids = [value for value in (row.get("id"), row.get("moved_from_row_id")) if value]
    rows = await db.billing_actions.find(
        {"subscription_id": {"$in": ids}, "ends_at": row.get(free_periods.FIELD), "action": {"$in": list(END_SETTERS)}},
        {"_id": 0, "created_at": 1}).sort("created_at", -1).limit(1).to_list(1)
    return _instant((rows[0] if rows else {}).get("created_at")) or _instant(row.get("comped_at"))


async def _workspace_plan_is(db, row: Mapping[str, Any]) -> bool:
    """Whether the free period is still the workspace's plan: its pointer names it (a paid plan chosen moves it)."""
    barn = await db.barns.find_one({"id": row.get("barn_id")}, {"_id": 0, "subscription_id": 1})
    return bool(barn) and barn.get("subscription_id") == row.get("id")


async def notice_due(db, row: Optional[Mapping[str, Any]], now: datetime) -> Optional[str]:
    """The notice due now for this subscription row, or None: a free period, active, still the workspace's plan, the
    gate covering its workspace, and a notice due (``due``)."""
    from core import free_periods, paywall_gate
    if not free_periods.is_free_period(row) or (row.get("status") or "active") != "active":
        return None
    end = free_periods.parse_end(row.get(free_periods.FIELD))
    if end is None or now >= end or end - now > timedelta(days=max(days for _, days in KINDS)):
        return None
    if not await _workspace_plan_is(db, row):
        return None
    if not await paywall_gate.workspace_covered(db, row.get("barn_id"), row.get("owner_user_id")):
        return None
    return due(end, await end_set_at(db, row), now)


async def billing_page_notice(db, user: Mapping[str, Any], sub: Optional[Mapping[str, Any]], *,
                              ended: Optional[bool] = None) -> Optional[Dict[str, str]]:
    """What the Billing page says about a free period, or None: ``ended`` with the gate's own words once the gate
    answers that the workspace is read-only because its free period ended; ``ending`` with the in-app words while a
    notice is due for the plan shown. ``ended`` is the gate's answer for a person's own account, read once by the
    caller (``paywall_gate.own_free_period_read_only``); for a barn's management it is asked here. A read that fails
    says nothing, so the Billing page is never refused over it. Behind FINANCE_FEATURES=free_period: off, None, with
    nothing read."""
    from core import finance_features, free_periods, paywall_gate
    if not finance_features.enabled(finance_features.FREE_PERIOD):
        return None
    try:
        if ended if ended is not None else await paywall_gate.free_period_read_only(db, dict(user)):
            return {"state": "ended", "message": paywall_gate.FREE_PERIOD_READ_ONLY_DETAIL}
        if sub and await notice_due(db, sub, free_periods.now()):
            return {"state": "ending", "message": _words_for(sub)[0]}
    except Exception:
        logger.warning("free_period_notices: the Billing page's notice could not be read", exc_info=True)
    return None


def _words_for(row: Mapping[str, Any]):
    from core import admin_setup, free_periods
    from core.entitlements import plan_by_code
    name = (plan_by_code(row.get("plan_tier_code")) or {}).get("name") or "EquineSync"
    end_text = admin_setup.end_words(free_periods.parse_end(row.get(free_periods.FIELD)))
    return in_app_words(name, end_text), name, end_text


async def _claim(db, key: str, row: Mapping[str, Any], kind: str, now: datetime) -> Optional[Dict[str, Any]]:
    """The notice's claim: written once, before anything is sent, or taken again while its mail is still to be tried.
    None when another pass holds it or it is done."""
    from pymongo import ReturnDocument
    from pymongo.errors import DuplicateKeyError
    from core import free_periods
    stamp = now.isoformat()
    doc = {"_id": key, "subscription_id": row.get("id"), "barn_id": row.get("barn_id"),
           "owner_user_id": row.get("owner_user_id"), "kind": kind, "ends_at": row.get(free_periods.FIELD),
           "status": "sending", "attempts": 1, "in_app_at": None, "emailed_to": [], "created_at": stamp,
           "updated_at": stamp}
    try:
        await db[COLLECTION].insert_one(doc)
        return doc
    except DuplicateKeyError:
        pass
    held = await db[COLLECTION].find_one({"_id": key})
    if not held or held.get("attempts", 0) >= MAX_ATTEMPTS:
        return None
    since = _instant(held.get("updated_at"))
    waited = now - since if since else LEASE
    if held.get("status") == "failed" and waited >= backoff(held.get("attempts", 1)):
        pass
    elif held.get("status") == "sending" and waited >= LEASE:
        pass     # a pass stopped while it held the claim; the mail it may have sent is tried again
    else:
        return None
    # Taken back only as it was read: of two passes, one wins.
    return await db[COLLECTION].find_one_and_update(
        {"_id": key, "status": held.get("status"), "attempts": held.get("attempts"), "updated_at": held.get("updated_at")},
        {"$set": {"status": "sending", "updated_at": stamp}, "$inc": {"attempts": 1}},
        return_document=ReturnDocument.AFTER)


async def _send(db, row: Mapping[str, Any], kind: str, now: datetime, stats: Dict[str, int]) -> None:
    key = claim_key(row, kind)
    claim = await _claim(db, key, row, kind, now)
    if claim is None:
        return
    try:
        await _send_claimed(db, key, claim, row, kind, now, stats)
    except Exception:
        logger.warning("free_period_notices: a notice failed after its claim; it is tried again", exc_info=True)
        final = claim.get("attempts", 1) >= MAX_ATTEMPTS
        await db[COLLECTION].update_one({"_id": key, "status": "sending"}, {"$set": {
            "status": "permanent_failure" if final else "failed", "updated_at": now.isoformat()}})
        stats["failed"] += 1


async def _send_claimed(db, key: str, claim: Mapping[str, Any], row: Mapping[str, Any], kind: str, now: datetime,
                        stats: Dict[str, int]) -> None:
    from core import free_periods, in_app_notices
    from core.minor_communication import notice_addresses, send_notice
    # Read again under the claim: an end moved, a free period ended or a plan chosen while the pass ran is not
    # notified in the words read before it.
    fresh = await db.subscriptions.find_one({"id": row.get("id")}, {"_id": 0})
    if (not fresh or fresh.get(free_periods.FIELD) != row.get(free_periods.FIELD)
            or await notice_due(db, fresh, now) != kind):
        await db[COLLECTION].delete_one({"_id": key, "status": "sending"})
        return
    row = fresh
    words, plan_name, end_text = _words_for(row)
    holder = await db.users.find_one({"id": row.get("owner_user_id")},
                                     {"_id": 0, "id": 1, "email": 1, "full_name": 1})
    stamp = now.isoformat()
    if not claim.get("in_app_at"):
        import uuid
        await in_app_notices.insert_one(db, {
            "id": str(uuid.uuid4()), "user_id": row.get("owner_user_id"), "event_id": key,
            "barn_id": row.get("barn_id"), "event_type": EVENT_TYPE, "category": "billing", "title": TITLE,
            "summary": words, "link": BILLING_PATH, "link_label": BUTTON, "task_id": None, "subject_horse_ids": [],
            "occurred_at": stamp, "read_at": None, "created_at": stamp})
        await db[COLLECTION].update_one({"_id": key}, {"$set": {"in_app_at": stamp}})
    address = (holder or {}).get("email")
    if not address:
        await db[COLLECTION].update_one({"_id": key}, {"$set": {"status": "no_address", "updated_at": stamp}})
        stats["failed"] += 1
        return
    routed = await notice_addresses(db, user_id=row.get("owner_user_id"), address=address,
                                    template="subscription_lifecycle", source={"kind": "free_period_notice", "id": key})
    if not routed["deliveries"]:
        await db[COLLECTION].update_one({"_id": key}, {"$set": {"status": "held", "held": routed["held"],
                                                                "updated_at": stamp}})
        stats["held"] += 1
        return
    import mailer
    from core.config import app_base_url
    variables = {"full_name": _escaped((holder or {}).get("full_name") or "there"), "plan_name": _escaped(plan_name),
                 "end_date": end_text, "read_only_words": read_only_words(),
                 "billing_url": f"{app_base_url()}{BILLING_PATH}"}

    async def to_address(where):
        return await mailer.send(to=where, subject=subject(end_text), template=TEMPLATE, variables=variables,
                                 base="_base_auth")
    try:
        outcome = await send_notice(routed, to_address, already=claim.get("emailed_to") or (),
                                    accepted=lambda r: isinstance(r, dict) and r.get("status") in _DELIVERED)
    except Exception:
        logger.warning("free_period_notices: the mail could not be handed to the mail service", exc_info=True)
        outcome = {"failed": True, "reached": [], "attempted": True}
    if outcome.get("reached"):
        await db[COLLECTION].update_one({"_id": key}, {"$addToSet": {"emailed_to": {"$each": outcome["reached"]}}})
    if not outcome.get("failed"):
        await db[COLLECTION].update_one({"_id": key}, {"$set": {"status": "sent", "sent_at": stamp,
                                                                "updated_at": stamp}})
        stats["sent"] += 1
        return
    final = claim.get("attempts", 1) >= MAX_ATTEMPTS
    await db[COLLECTION].update_one({"_id": key}, {"$set": {"status": "permanent_failure" if final else "failed",
                                                            "updated_at": stamp}})
    stats["failed"] += 1


_indexed: set = set()


async def _ensure_indexes(db) -> None:
    """The indexes the pass's reads use, made once per database and process (never at startup): the free periods
    ending soon, and the ledger rows that set an end. A failure is logged; the pass reads without them."""
    from core import free_periods
    key = (id(getattr(db, "client", None)), getattr(db, "name", None))
    if key in _indexed:
        return
    try:
        await db.subscriptions.create_index([(free_periods.FIELD, 1)], sparse=True)
        await db.billing_actions.create_index([("subscription_id", 1), ("created_at", -1)])
        _indexed.add(key)
    except Exception:
        logger.warning("free_period_notices: the pass's indexes could not be made", exc_info=True)


def _escaped(text: str) -> str:
    import html
    return html.escape(text)


async def run_free_period_notice_pass(db) -> Dict[str, int]:
    """One pass: every active free period ending within 14 days, each due notice sent once. Behind
    FINANCE_FEATURES=free_period: off, nothing is read or sent."""
    from core import finance_features, free_periods
    stats = {"scanned": 0, "sent": 0, "failed": 0, "held": 0}
    if not finance_features.enabled(finance_features.FREE_PERIOD):
        return stats
    await _ensure_indexes(db)
    now = free_periods.now()
    horizon = now + timedelta(days=max(days for _, days in KINDS))
    rows = await db.subscriptions.find(
        {free_periods.FIELD: {"$gt": free_periods.stored(now), "$lte": free_periods.stored(horizon)},
         "status": "active"}, {"_id": 0}).to_list(length=None)
    for row in rows:
        stats["scanned"] += 1
        try:
            kind = await notice_due(db, row, now)
            if kind:
                await _send(db, row, kind, now, stats)
        except Exception:
            logger.exception("free_period_notices: a free period's notice failed; it is tried on the next pass")
    return stats
