"""routes/account.py — self-service data export and account deletion.

Closes the PIA-identified gap logged as FD-OPS-038: before this router,
there was no account deletion, data export, or erasure mechanism anywhere in
the product. See "The EquineSync Privacy Assessment," Sections 7-8.

Two endpoints:

* ``GET  /api/account/export``            — self-service data export.
* ``POST /api/account/delete``             — self-service deletion, subject
  to the minor/guardian/barn-continuity gate in ``core.account_lifecycle``.
* ``POST /api/account/{target_user_id}/delete`` — guardian- or admin-assisted
  deletion, for the two cases self-service can't cover: a guardian
  requesting erasure of their linked minor's login, or a barn admin handling
  a deletion request the account holder can't or didn't self-serve.
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Annotated, Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

from auth_security import revoke_all_user_refresh_tokens
from core import audit
from core import billing_workspace
from core import subscription_payment_ledger as ledger
from core.account_lifecycle import (
    DELETION_HELD_AUDIT_ACTION,
    DELETION_PREVIEW,
    REASON_DELETION_UNAVAILABLE,
    AccountDeletionHeld,
    HoldsUnreadable,
    deletion_holds,
    can_still_charge,
    REASON_FACILITY_PLAN_PAYER,
    REASON_STORE_SUBSCRIPTION_ACK,
    REASON_STORE_SUBSCRIPTION_IN_FORCE,
    REASON_SUBSCRIPTION_CANCEL_FAILED,
    REASON_SUBSCRIPTION_IN_FORCE,
    anonymize_and_deactivate_user,
    deletion_billing_state,
    deletion_gate,
    export_user_data,
    find_linked_minor_profile,
    portal_opens_here,
)
from core.permissions import require
from core.stripe_client import stripe_client, stripe_key_mode, stripe_live_session_enabled, stripe_value
from core.tenancy import resolve_barn_id

logger = logging.getLogger("equinesync.account")


class AccountLookBody(BaseModel):
    # The app's colour choices (founder, 17 Dec 2026), the ids in frontend/src/lib/looks.js.
    look: Literal["blue-grey", "lagoon", "lilac"]


# FF-01-R006 clause 4: the dashboards whose cards a person may put in their own order, and each one's cards: the one
# table the server checks an order against (Q4, 27 Dec 2026). The kinds are frontend/src/lib/cardOrder.js
# ARRANGEABLE_DASHBOARDS and the keys are the cards features/dashboards/PersonalDashboard.jsx draws for each
# (backend/tests/test_dashboard_card_order.py holds the three together). The order is display only. The screen
# rearranges only the cards the person's role already shows (orderCards ignores a key it doesn't render), and nothing
# on the server reads it, so it never decides what anyone may see or do.
DASHBOARD_CARDS = {
    "owner": ("my_horse", "daily_care", "requests", "documents", "messages"),
    "guardian": ("rider_overview", "schedule", "progress_notes", "documents", "requests"),
    "rider": ("schedule", "lessons", "goals", "documents", "messages"),
}
DASHBOARD_ORDER_KINDS = tuple(DASHBOARD_CARDS)
DashboardCardKey = Annotated[str, StringConstraints(strict=True)]


class DashboardOrderBody(BaseModel):
    # An unknown dashboard, a card that isn't that dashboard's or a card named twice is refused with 422, and nothing
    # is stored. Only the order is stored: any other field is ignored, so a later app may add one without old servers
    # refusing it.
    dashboard: Literal["owner", "guardian", "rider"]   # DASHBOARD_CARDS's keys (the tests hold them together)
    order: List[DashboardCardKey] = Field(max_length=max(len(cards) for cards in DASHBOARD_CARDS.values()))

    @field_validator("order")
    @classmethod
    def _each_card_once(cls, value: List[str]) -> List[str]:
        if len(set(value)) != len(value):
            raise ValueError("Name each card once.")
        return value

    @model_validator(mode="after")
    def _only_this_dashboards_cards(self):
        if not set(self.order) <= set(DASHBOARD_CARDS[self.dashboard]):
            raise ValueError("Name only this dashboard's cards.")
        return self


class AccountDeleteBody(BaseModel):
    reason: Optional[str] = None
    confirm: bool = False
    # The person has read that an App Store or Google Play subscription keeps charging until they cancel it there.
    acknowledge_store_subscription: bool = False


# Founder, 12 Nov 2026: "No refund to be issues for early cancelation, but they will not be billed for the next
# subscription cycle." Lead, 12 Nov 2026: an account is never deleted while it can still be charged, so a self-service
# deletion cancels the person's card plan at Stripe first, at once, with no refund and no proration, and deletes nothing
# unless Stripe says the plan is cancelled. Cancelling your own plan is the customer portal's authority, so a live key
# uses the portal's readiness switch (core.stripe_client.stripe_live_session_enabled("portal")).
# The words never claim nothing changed: an earlier plan may already be cancelled, or Stripe may have cancelled one
# whose answer was lost.
CANCEL_FAILED_MESSAGE = ("Your account was not deleted. We could not confirm that your plan was cancelled: check "
                         "My Membership, or try again.")
# Only the account holder can cancel their own plan or store subscription; another person is never sent to My Membership.
IN_FORCE_MESSAGE = ("This account has a plan that can still be charged, so it was not deleted. The account holder must "
                    "cancel it first, or email support@equine-sync.com.")
STORE_IN_FORCE_MESSAGE = ("This account pays through the App Store or Google Play, which only the account holder can "
                          "cancel there, so it was not deleted. They must cancel it first, or email "
                          "support@equine-sync.com.")
# A barn's own plan that this person paid for: deleting them would leave the barn's plan on their card, and cancelling
# it would take the plan from the whole barn (money review, 12 Nov 2026), so support moves or ends it first.
FACILITY_PLAN_MESSAGE = ("You pay for your barn's EquineSync plan, so your account was not deleted. Email "
                         "support@equine-sync.com to move the barn's billing or end its plan, then delete your account.")
# Where a live key's self-service switch is off, nobody can cancel in the app, so the words must not send them to Billing.
CANCEL_UNAVAILABLE_MESSAGE = ("Your plan can't be cancelled in the app right now, so your account was not deleted. Email "
                              "support@equine-sync.com to cancel your plan and delete your account.")
REASON_SUBSCRIPTION_CANCEL_UNAVAILABLE = "subscription_cancel_unavailable"
# The same refusal when there is no plan to cancel but an open checkout or a pending invoice item to close.
STRIPE_CHANGES_UNAVAILABLE_MESSAGE = ("Your account has billing items we can't close in the app right now, so it was not "
                                      "deleted. Email support@equine-sync.com to delete your account.")
# The same two refusals as read on the page before the person has tried anything (money review, 12 Nov 2026).
FACILITY_PLAN_CHECK_MESSAGE = ("You pay for your barn's EquineSync plan, so your account can't be deleted yet. Email "
                               "support@equine-sync.com to move the barn's billing or end its plan, then delete your "
                               "account.")
CANCEL_UNAVAILABLE_CHECK_MESSAGE = ("Your plan can't be cancelled in the app right now, so your account can't be deleted "
                                    "here yet. Email support@equine-sync.com to cancel your plan and delete your account.")
STORE_ACK_MESSAGE = ("Your App Store or Google Play subscription keeps charging until you cancel it there. "
                     "Confirm that you have read this to delete your account.")


REASON_STRIPE_UNREAD = "subscription_state_unconfirmed"
STRIPE_UNREAD_MESSAGE = ("We could not check your plan with our payment provider, so your account was not deleted and "
                         "nothing was changed. Please try again in a few minutes.")
STRIPE_UNREAD_CHECK_MESSAGE = ("We could not check your plan with our payment provider just now, so your account can't be "
                               "deleted yet. Please try again in a few minutes.")
STRIPE_UNREAD_OTHER_MESSAGE = ("We could not check this account's plan with our payment provider, so it was not deleted. "
                               "Please try again in a few minutes.")
STRIPE_UNRESOLVED_OTHER_MESSAGE = ("We could not match this account's plan with our payment provider, so it was not "
                                   "deleted. Email support@equine-sync.com to delete it.")
STRIPE_UNREAD_AFTER_EXPIRY_MESSAGE = ("We could not check your plan with our payment provider, so your account was not "
                                      "deleted. A plan checkout you had open may have been closed: start a new one if "
                                      "you still want a plan. Please try again in a few minutes.")
REASON_DELETION_INCOMPLETE = "account_deletion_incomplete"
# Another person never changes someone's billing (lead, 12 Nov 2026): an open checkout is the holder's to finish or drop.
REASON_CHECKOUT_OPEN = "checkout_in_progress"
CHECKOUT_OPEN_OTHER_MESSAGE = ("This account has a plan checkout in progress, so it was not deleted. The account holder "
                               "must finish or abandon it first, or email support@equine-sync.com.")
DELETION_INCOMPLETE_MESSAGE = ("Your plan was cancelled, with no refund, but your account was not deleted. Try again, or "
                               "email support@equine-sync.com.")
# The same "not finished" refusal when no plan was cancelled first (a pending invoice item Stripe would not delete).
DELETION_NOT_FINISHED_MESSAGE = ("We could not finish deleting your account, so it was not deleted. Try again in a few "
                                 "minutes, or email support@equine-sync.com.")


# 21f (founder, 14 Nov 2026: "21f hold blocks"; lead's words, 15 Nov): an active legal hold covering what the deletion
# would change stops it (core.account_lifecycle.deletion_holds). The same words for a hold on the person or on a barn;
# they never mention a hold. The holds are read before anything else is (Stripe included) and again just before the
# deletion's first write.
HELD_MESSAGE = "Your account can't be deleted right now. Please contact support."
HELD_OTHER_MESSAGE = "This account can't be deleted right now. Please contact support."
# Only when a hold appears between the first read and the deletion's own, after a plan was already cancelled.
HELD_AFTER_CANCEL_MESSAGE = ("Your plan was cancelled, with no refund, but your account can't be deleted right now. "
                             "Please contact support.")
HOLDS_UNREAD_MESSAGE = ("We could not check your account just now, so it was not deleted and nothing was changed. "
                        "Please try again in a few minutes.")
# The deletion's own holds read failed after Stripe was read, and that read closes open checkouts, so "nothing was
# changed" may be untrue there (CodeRabbit on #1492).
HOLDS_UNREAD_AFTER_CHECKOUT_MESSAGE = ("We could not check your account just now, so it was not deleted. A plan checkout "
                                       "you had open may have been closed: start a new one if you still want a plan. "
                                       "Please try again in a few minutes.")
HOLDS_UNREAD_OTHER_MESSAGE = "We could not check this account just now, so it was not deleted. Please try again in a few minutes."
HOLDS_UNREAD_CHECK_MESSAGE = "We could not check your account just now. Please try again in a few minutes."


# #1587 (the lead on #2081, 17 Dec 2026): every Stripe call here runs in a worker thread (_stripe), so a slow one never
# holds the event loop. Reads, and the expiry of an open checkout (which carries its idempotency key), use a client that
# ends a call at the socket after this long (core.stripe_client: no retries with a timeout); a call that times out
# raises and is read as any unreadable Stripe is: StripeReadFailed, the same words.
STRIPE_CALL_TIMEOUT_SECONDS = 10


def _stripe_client_bounded():
    return stripe_client(os.environ.get("STRIPE_API_KEY"), timeout=STRIPE_CALL_TIMEOUT_SECONDS)


def _stripe_client_for_writes():
    """The client the two irreversible writes (a cancel, a pending item's delete) had before: its own wait and retries.
    A reply cut off after Stripe made the change would be read as a failure, and a deleted fee would go unrecorded as
    waived. Off the event loop all the same."""
    return stripe_client(os.environ.get("STRIPE_API_KEY"))


async def _stripe(call, *args, **kwargs):
    """One Stripe call, off the event loop."""
    return await asyncio.to_thread(call, *args, **kwargs)


class StripeReadFailed(Exception):
    """Stripe could not answer now (timeout, rate limit, authentication), so whether a plan can still charge is unknown;
    the person may try again later."""


class StripeUnresolved(Exception):
    """Stripe answered that a subscription does not exist, and the row does not record which mode (live or test) it
    belongs to, so it may be a plan this key cannot see. Not guessed: support resolves it (lead, 12 Nov 2026)."""


REASON_STRIPE_UNRESOLVED = "subscription_state_unresolved"
STRIPE_UNRESOLVED_MESSAGE = ("We could not match your plan with our payment provider, so your account was not deleted. "
                             "Email support@equine-sync.com to delete your account.")
STRIPE_UNRESOLVED_CHECK_MESSAGE = ("We could not match your plan with our payment provider, so your account can't be "
                                   "deleted here. Email support@equine-sync.com to delete your account.")
_LIVE_KEY_MODES = ("restricted_live", "secret_live")
_TEST_KEY_MODES = ("restricted_test", "secret_test")


def _stripe_says_missing(exc: Exception) -> bool:
    """A definite "no such customer/subscription" from Stripe, as opposed to an answer it could not give now."""
    return getattr(exc, "code", None) == "resource_missing" or getattr(exc, "http_status", None) == 404


def _ts_iso(value: Any) -> Optional[str]:
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc).isoformat()
    return str(value)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# The words this deletion's cancel leaves on the plan at Stripe (cancellation_details.comment). A cancel is an HTTP
# DELETE, and Stripe ignores idempotency keys on DELETE (Finance and lead, 12 Nov 2026), so when the reply to our own
# cancel is lost, the read-back recognises the plan as ours by these words.
DELETION_CANCEL_COMMENT = "Account deleted by its owner"


def _cancelled_by_us(obj: Any, comment: str) -> bool:
    details = stripe_value(obj, "cancellation_details") or {}
    return (stripe_value(details, "comment") or "") == comment


def _require_confirm(body: AccountDeleteBody) -> None:
    if not body.confirm:
        raise HTTPException(422, "Set confirm=true to proceed — this permanently deactivates the account.")


async def _is_active_guardian_of(db, guardian_user_id: str, target_user: Dict[str, Any]) -> bool:
    profile = await find_linked_minor_profile(db, target_user)
    if not profile or not profile.get("id"):
        return False
    link = await db.guardian_links.find_one(
        {
            "student_profile_id": profile["id"],
            "guardian_user_id": guardian_user_id,
            "status": "active",
        },
        {"_id": 0, "id": 1},
    )
    return bool(link)


def build_router(*, db, get_current_user) -> APIRouter:
    router = APIRouter(tags=["account"])

    async def _record_held(target_id: str, *, actor: Dict[str, Any], request: Request, hold_ids, **extra) -> None:
        """21f: support is told which holds stopped a deletion. Filed under the platform audit barn with no actor, so it
        is absent from every barn's audit log and exports, and from both people's own data download (export_user_data
        reads only rows the person is the actor of). Who asked is in the metadata, which no export carries."""
        await audit.record(
            action=DELETION_HELD_AUDIT_ACTION, barn_id=audit.PLATFORM_AUDIT_BARN_ID, request=request,
            resource_type="user", resource_id=target_id, outcome="denied",
            metadata={"reason": "legal_hold", "hold_ids": list(hold_ids), "initiated_by": actor.get("id"), **extra},
        )

    async def _refuse_if_held(target: Dict[str, Any], *, actor: Dict[str, Any], request: Request, own: bool) -> None:
        """21f: refuse before anything is read or written when an active legal hold covers what this deletion would
        change. A holds read that fails refuses too (503): nothing is deleted on a guess."""
        try:
            held = await deletion_holds(db, target)
        except HoldsUnreadable:
            raise HTTPException(503, HOLDS_UNREAD_MESSAGE if own else HOLDS_UNREAD_OTHER_MESSAGE) from None
        if held:
            await _record_held(target["id"], actor=actor, request=request,
                               hold_ids=AccountDeletionHeld(held).hold_ids, route="self" if own else "other")
            raise HTTPException(409, {"code": REASON_DELETION_UNAVAILABLE,
                                      "message": HELD_MESSAGE if own else HELD_OTHER_MESSAGE})

    def _judged(obj: Any) -> Dict[str, Any]:
        """A Stripe subscription in the shape can_still_charge reads, from Stripe's own fields. A cancel_at date counts
        as set to end (as the webhook stores it); the period end is on the subscription or, in newer API versions, on
        its first item."""
        if isinstance(obj, dict):
            o = obj
        elif hasattr(obj, "to_dict_recursive"):   # stripe-python objects (core.stripe_client.stripe_value reads the same way)
            o = obj.to_dict_recursive()
        else:
            o = obj.to_dict()
        items = ((o.get("items") or {}).get("data") or [{}])
        period_end = o.get("current_period_end") or (items[0] or {}).get("current_period_end")
        return {"stripe_subscription_id": o.get("id"), "billing_provider": "stripe", "status": o.get("status"),
                "cancel_at_period_end": bool(o.get("cancel_at_period_end")) or bool(o.get("cancel_at")),
                "cancel_at": _ts_iso(o.get("cancel_at")), "current_period_end": _ts_iso(period_end),
                "canceled_at": _ts_iso(o.get("canceled_at")), "ended_at": _ts_iso(o.get("ended_at"))}

    async def _billing_from_stripe(user: Dict[str, Any], checkouts: str = "report") -> Dict[str, Any]:
        """The person's plans as Stripe has them (lead, 12 Nov 2026): a lost or late webhook must never let an account
        be deleted while Stripe can still bill its card. Reads every subscription of the personal workspace's Stripe
        customer and every Stripe subscription the local rows name, and judges each by Stripe's own status and cancel
        fields. Raises StripeReadFailed when Stripe cannot be read; an account with no Stripe customer and no Stripe
        rows makes no call.

        Open Checkout sessions on the personal customer are read first, before any subscription (a session paid after
        the account is gone would start a plan for a deleted owner): with ``checkouts="expire"`` (the person's own
        deletion) each is expired, and one that will not expire raises; otherwise they are only reported in
        ``open_checkouts`` (the page's check, and another person's deletion, which refuses on any)."""
        local = await deletion_billing_state(db, user)
        personal = local["personal_workspace"]
        key_mode = stripe_key_mode(os.environ.get("STRIPE_API_KEY"))
        key_live = key_mode in _LIVE_KEY_MODES
        barn = await db.barns.find_one({"id": personal}, {"_id": 0, "stripe_customer_id": 1}) if personal else None
        if (local["stripe_rows"] or (barn or {}).get("stripe_customer_id")) and \
                key_mode not in _LIVE_KEY_MODES + _TEST_KEY_MODES:
            # Without a live or test secret key the mode rule below cannot be applied: never treat a row as another
            # mode's because the key is missing or unrecognised (money review, 12 Nov 2026). Retrying cannot fix a
            # missing key, so the words send the person to support.
            raise StripeUnresolved(f"no usable Stripe key ({key_mode})")
        # A row recorded in the other mode (provider_livemode, written by the webhook since P01-F) cannot be read with
        # this key. Leaving it out is safe only under a LIVE key: a test plan never charges real money. Under a test
        # key a live row may be a plan that still bills a real card, so it is not guessed (lead, 12 Nov 2026).
        other_mode = [r for r in local["stripe_rows"]
                      if isinstance(r.get("provider_livemode"), bool) and r["provider_livemode"] != key_live]
        if other_mode and not key_live:
            raise StripeUnresolved(other_mode[0]["stripe_subscription_id"])
        rows = {r["stripe_subscription_id"]: r for r in local["stripe_rows"] if r not in other_mode}
        # The person's customers: the personal barn's own, and a personal row's customer that no other barn carries.
        # A row re-pointed to the personal workspace (billing_barn_for) can carry a facility's customer, stamped on
        # that barn; its subscriptions, checkouts and pending items are the barn's, never the person's (lead, 12 Nov
        # 2026). Such a row's own plan is still read below by its subscription id and cancelled as the person's.
        own = (barn or {}).get("stripe_customer_id")
        customers = {own} if own else set()
        for c in {r.get("stripe_customer_id") for r in rows.values() if r.get("barn_id") == personal} - {own, None}:
            if await billing_workspace.customer_on_another_account(db, c, personal):
                logger.info("account deletion: customer %s belongs to another barn; not read as %s's", c, user.get("id"))
                continue
            customers.add(c)
        if not rows and not customers:
            return {**local, "stripe": [], "facility": [], "stripe_read": False, "open_checkouts": [], "customers": [],
                    "key_live": key_live}
        seen: Dict[str, Dict[str, Any]] = {}
        on_personal_customer = set()
        try:
            client = _stripe_client_bounded()
        except Exception as exc:
            logger.exception("account deletion: no Stripe client for %s", user.get("id"))
            raise StripeUnresolved(str(exc)) from exc
        open_checkouts = await _open_checkouts(client, sorted(customers), key_live, user,
                                               expire=checkouts == "expire")
        for customer in sorted(customers):
            after = None
            try:
                for _page in range(20):
                    params = {"customer": customer, "status": "all", "limit": 100,
                              **({"starting_after": after} if after else {})}
                    page = await _stripe(client.v1.subscriptions.list, params=params)
                    data = stripe_value(page, "data", []) or []
                    for obj in data:
                        judged = _judged(obj)
                        seen[judged["stripe_subscription_id"]] = judged
                        on_personal_customer.add(judged["stripe_subscription_id"])
                    if not stripe_value(page, "has_more", False) or not data:
                        break
                    after = _judged(data[-1])["stripe_subscription_id"]
                else:
                    raise StripeReadFailed("too many subscriptions to read")
            except StripeReadFailed:
                raise
            except Exception as exc:
                if _stripe_says_missing(exc) and key_live:
                    # Under a live key, a customer Stripe has no record of holds no plan that can charge real money
                    # (it was deleted, or it is a test customer); its subscriptions named by rows are still read one
                    # by one below. Under a test key a live customer also answers "no such", so that is not guessed.
                    logger.info("account deletion: Stripe has no customer %s for %s", customer, user.get("id"))
                    continue
                if _stripe_says_missing(exc):
                    raise StripeUnresolved(customer) from exc
                logger.exception("account deletion: Stripe could not be read for %s", user.get("id"))
                raise StripeReadFailed(str(exc)) from exc
        for sid in sorted(set(rows) - set(seen)):
            try:
                seen[sid] = _judged(await _stripe(client.v1.subscriptions.retrieve, sid))
            except Exception as exc:
                if not _stripe_says_missing(exc):
                    logger.exception("account deletion: Stripe could not be read for %s", user.get("id"))
                    raise StripeReadFailed(str(exc)) from exc
                if rows[sid].get("provider_livemode") == key_live:
                    continue   # read with a key of the row's own mode: Stripe has no such plan, so nothing can charge
                raise StripeUnresolved(sid) from exc
        personal_rows, facility_rows = [], []
        for sid, judged in sorted(seen.items()):
            if not can_still_charge(judged):
                continue
            row = rows.get(sid) or {}
            plan = {**judged, "barn_id": row.get("barn_id") or personal, "plan_tier_code": row.get("plan_tier_code"),
                    "local_status": row.get("status")}
            if sid in on_personal_customer or row.get("barn_id") == personal:
                personal_rows.append(plan)
            else:
                facility_rows.append(plan)
        summary = {**local["summary"],
                   "plans_to_cancel": [{"plan_tier_code": p["plan_tier_code"], "status": p["status"],
                                        "current_period_end": p["current_period_end"]} for p in personal_rows],
                   "facility_plans": [{"plan_tier_code": p["plan_tier_code"], "status": p["status"],
                                       "portal_opens_here": portal_opens_here(user, p["barn_id"])}
                                      for p in facility_rows]}
        return {**local, "stripe": personal_rows, "facility": facility_rows, "summary": summary, "stripe_read": True,
                "open_checkouts": open_checkouts, "customers": sorted(customers), "key_live": key_live}

    async def _open_checkouts(client, customers, key_live: bool, user: Dict[str, Any], *, expire: bool):
        """The open Checkout sessions of these customers, paged. With ``expire`` each is expired (idempotency key from
        the user and the session) and an expiry Stripe does not confirm raises StripeReadFailed; what remains open is
        returned. A customer Stripe reports missing follows the same mode rule as its subscriptions."""
        still_open = []
        for customer in customers:
            after = None
            try:
                for _page in range(20):
                    params = {"customer": customer, "status": "open", "limit": 100,
                              **({"starting_after": after} if after else {})}
                    page = await _stripe(client.v1.checkout.sessions.list, params=params)
                    data = stripe_value(page, "data", []) or []
                    for session in data:
                        sid = stripe_value(session, "id")
                        if expire:
                            done = await _stripe(
                                client.v1.checkout.sessions.expire,
                                sid, options={"idempotency_key": f"account-delete-expire:{user['id']}:{sid}"})
                            if (stripe_value(done, "status") or "") != "expired":
                                raise StripeReadFailed(f"checkout session {sid} did not expire")
                        else:
                            still_open.append(sid)
                    if not stripe_value(page, "has_more", False) or not data:
                        break
                    # Expired sessions leave the "open" list, so expiry starts again from the top until none is
                    # left open; a report pages on with the cursor.
                    after = None if expire else stripe_value(data[-1], "id")
                else:
                    raise StripeReadFailed("too many checkout sessions to read")
            except StripeReadFailed:
                raise
            except Exception as exc:
                if _stripe_says_missing(exc) and key_live:
                    continue
                if _stripe_says_missing(exc):
                    raise StripeUnresolved(customer) from exc
                logger.exception("account deletion: checkout sessions could not be read for %s", user.get("id"))
                raise StripeReadFailed(str(exc)) from exc
        return still_open

    async def _delete_pending_items(customers, key_live: bool, user: Dict[str, Any], removed: list) -> list:
        """Delete the pending invoice items of these customers (the dunning reinstatement fee is one) and return what
        was removed (id, amount, currency, description), appended to ``removed`` as each is deleted so a later
        failure can still name them. Stripe adds a customer's pending items to the next invoice it
        creates for that customer, so a Checkout paid late, after the deletion, would collect them. Run by the
        person's own deletion after every cancel is confirmed and before the account is deleted, so a refused deletion
        never waives a fee (lead and Finance, 12 Nov 2026). Deleted ones leave the pending list, so it is read again
        from the top until none is left. A delete Stripe does not confirm, or a list it cannot answer, raises
        StripeReadFailed; a customer Stripe reports missing follows the same mode rule as its subscriptions."""
        if not customers:
            return removed
        try:
            client = _stripe_client_bounded()
            writer = _stripe_client_for_writes()
        except Exception as exc:
            raise StripeUnresolved(str(exc)) from exc
        for customer in customers:
            try:
                for _page in range(20):
                    page = await _stripe(client.v1.invoice_items.list,
                                         params={"customer": customer, "pending": True, "limit": 100})
                    data = stripe_value(page, "data", []) or []
                    for item in data:
                        iid = stripe_value(item, "id")
                        try:
                            done = await _stripe(writer.v1.invoice_items.delete, iid)
                        except Exception as exc:
                            if _stripe_says_missing(exc):
                                # Just read as pending, now gone: a delete whose first reply was lost and whose retry
                                # Stripe answered "missing" (the lead on #2086, 17 Dec). The fee is waived all the
                                # same, so it is named, with its amount, as not confirmed by Stripe; once only, however
                                # often it is listed. The list is read again until it is empty.
                                if all(r.get("id") != iid for r in removed):
                                    removed.append({"id": iid, "amount": stripe_value(item, "amount"),
                                                    "currency": stripe_value(item, "currency"),
                                                    "description": stripe_value(item, "description"),
                                                    "stripe_confirmed": False})
                                continue
                            logger.exception("account deletion: pending invoice item %s could not be deleted", iid)
                            raise StripeReadFailed(str(exc)) from exc
                        if not stripe_value(done, "deleted", False):
                            raise StripeReadFailed(f"pending invoice item {iid} was not deleted")
                        removed.append({"id": iid, "amount": stripe_value(item, "amount"),
                                        "currency": stripe_value(item, "currency"),
                                        "description": stripe_value(item, "description")})
                    if not data:
                        break
                else:
                    raise StripeReadFailed("too many pending invoice items to delete")
            except StripeReadFailed:
                raise
            except Exception as exc:
                if _stripe_says_missing(exc) and key_live:
                    continue
                if _stripe_says_missing(exc):
                    raise StripeUnresolved(customer) from exc
                logger.exception("account deletion: pending invoice items could not be removed for %s",
                                 user.get("id"))
                raise StripeReadFailed(str(exc)) from exc
        return removed

    async def _has_pending_items(customers) -> bool:
        """Whether any of these customers has a pending invoice item (read only, one item per customer)."""
        if not customers:
            return False
        try:
            client = _stripe_client_bounded()
        except Exception as exc:
            raise StripeUnresolved(str(exc)) from exc
        for customer in customers:
            try:
                page = await _stripe(client.v1.invoice_items.list,
                                     params={"customer": customer, "pending": True, "limit": 1})
            except Exception as exc:
                if _stripe_says_missing(exc):
                    continue
                raise StripeReadFailed(str(exc)) from exc
            if stripe_value(page, "data", []):
                return True
        return False

    async def _cancel_at_stripe(sub: Dict[str, Any], user: Dict[str, Any], request: Request,
                                already_cancelled: int = 0) -> Dict[str, Any]:
        """Cancel one plan at Stripe now (no refund, no proration). Returns {"ours": True} when this call cancelled it
        (its reply says so, or a read-back after a lost reply finds our own cancellation comment), or {"ours": False,
        "stripe": ...} when Stripe, read back, says someone else cancelled it. Raises 409 unless Stripe says the plan
        is cancelled. Writes nothing locally."""
        sid = sub["stripe_subscription_id"]
        if not stripe_live_session_enabled("portal"):
            await audit.record(
                action="account.deletion_blocked", user=user, request=request, resource_type="user",
                resource_id=user["id"], outcome="denied",
                metadata={"reason_code": REASON_SUBSCRIPTION_CANCEL_UNAVAILABLE, "stripe_subscription_id": sid},
            )
            raise HTTPException(409, {"code": REASON_SUBSCRIPTION_CANCEL_UNAVAILABLE,
                                      "message": CANCEL_UNAVAILABLE_MESSAGE, "plans_cancelled": already_cancelled})
        client = None
        try:
            client = _stripe_client_for_writes()
            # invoice_now and prorate false: nothing is billed or credited for the time left (founder, 12 Nov 2026).
            # Stripe also stops collecting the plan's open invoices once it is cancelled.
            # No idempotency key: a cancel is a DELETE, where Stripe ignores one. A repeat on a cancelled plan errors,
            # and the read-back below decides.
            result = await _stripe(
                client.v1.subscriptions.cancel,
                sid, params={"invoice_now": False, "prorate": False,
                             "cancellation_details": {"comment": DELETION_CANCEL_COMMENT}})
            if (stripe_value(result, "status") or "").strip().lower() == "canceled":
                return {"ours": True, "confirmed_by": "reply"}
            read_back = None
        except Exception:
            logger.exception("account deletion: Stripe cancel of %s for %s failed or its outcome is unknown",
                             sid, user.get("id"))
            read_back = None
            if client is not None:
                try:
                    raw = await _stripe(client.v1.subscriptions.retrieve, sid)
                    read_back = _judged(raw)
                    if (read_back.get("status") or "").strip().lower() == "canceled" and \
                            _cancelled_by_us(raw, DELETION_CANCEL_COMMENT):
                        return {"ours": True, "confirmed_by": "read_back"}   # our cancel, its reply lost
                except Exception:
                    logger.exception("account deletion: could not read back Stripe subscription %s", sid)
            if read_back and (read_back.get("status") or "").strip().lower() == "canceled":
                return {"ours": False, "stripe": read_back}
        await audit.record(
            action="account.deletion_blocked", user=user, request=request, resource_type="user",
            resource_id=user["id"], outcome="denied",
            metadata={"reason_code": REASON_SUBSCRIPTION_CANCEL_FAILED, "stripe_subscription_id": sid,
                      "stripe_status": (read_back or {}).get("status")},
        )
        message = CANCEL_FAILED_MESSAGE
        if already_cancelled:
            message += (f" {already_cancelled} of your other plans {'was' if already_cancelled == 1 else 'were'} "
                        "already cancelled, with no refund.")
        raise HTTPException(409, {"code": REASON_SUBSCRIPTION_CANCEL_FAILED, "message": message,
                                  "plans_cancelled": already_cancelled})

    async def _record_cancel(sub: Dict[str, Any], outcome: Dict[str, Any], user: Dict[str, Any],
                             request: Request) -> None:
        sid = sub["stripe_subscription_id"]
        if not outcome["ours"]:
            # Stripe had already cancelled it, by a call we cannot claim: keep its own dates, and record no deletion
            # reason, ledger fact or audit row of ours (the webhook records the cancellation).
            seen = outcome["stripe"]
            await db.subscriptions.update_one(
                {"stripe_subscription_id": sid},
                {"$set": {"status": "canceled", "canceled_at": seen.get("canceled_at"), "ended_at": seen.get("ended_at"),
                          "cancel_at_period_end": False, "updated_at": _now_iso()}},
            )
            return
        now = _now_iso()
        await db.subscriptions.update_one(
            {"stripe_subscription_id": sid},
            {"$set": {"status": "canceled", "canceled_at": now, "ended_at": now, "cancel_at_period_end": False,
                      "canceled_reason": "account_deleted", "updated_at": now}},
        )
        if sub.get("barn_id"):
            # The same key the customer.subscription.deleted webhook uses, so its arrival records nothing new.
            await ledger.record(db, key=f"stripe:cancel:{sid}:deleted", account_id=sub["barn_id"],
                                source=ledger.SOURCE_STRIPE, kind=ledger.KIND_CANCELED, at=now,
                                refs={"stripe_subscription_id": sid, "terminal": True, "reason": "account_deleted"})
        await audit.record(
            action="account.subscription_cancelled_for_deletion", user=user, request=request,
            resource_type="subscription", resource_id=sid, outcome="success",
            metadata={"stripe_subscription_id": sid, "plan_tier_code": sub.get("plan_tier_code"),
                      "previous_status": sub.get("status"), "refund": False, "prorate": False,
                      "confirmed_by": outcome["confirmed_by"]},
        )

    @router.get("/account/deletion-check")
    async def deletion_check(user=Depends(get_current_user)):
        """What deleting this account would do, read before the person confirms: whether it may be deleted at all,
        the card plans it would cancel, and the store subscriptions that keep charging. ``portal_available``: whether
        the Stripe portal can be opened at all (a live key needs its self-service switch), for #1587's held screen,
        which offers the portal only when it can open."""
        portal = {"portal_available": stripe_live_session_enabled("portal")}
        # 21f: a held account reads as blocked before the person types anything, in the same words as the refusal.
        try:
            held = await deletion_holds(db, user)
        except HoldsUnreadable:
            raise HTTPException(503, HOLDS_UNREAD_CHECK_MESSAGE) from None
        if held:
            # The same keys as every other reply (review of #1492), from the local rows: Stripe is not read for it.
            local = await deletion_billing_state(db, user)
            return {"decision": "block", "reason_code": REASON_DELETION_UNAVAILABLE, "message": HELD_MESSAGE,
                    **local["summary"], **portal}
        gate = await deletion_gate(db, user)
        try:
            billing = await _billing_from_stripe(user)
        except (StripeReadFailed, StripeUnresolved) as exc:
            local = await deletion_billing_state(db, user)
            unresolved = isinstance(exc, StripeUnresolved)
            return {"decision": "block", "reason_code": REASON_STRIPE_UNRESOLVED if unresolved else REASON_STRIPE_UNREAD,
                    "message": STRIPE_UNRESOLVED_CHECK_MESSAGE if unresolved else STRIPE_UNREAD_CHECK_MESSAGE,
                    **local["summary"], **portal}
        if gate["decision"] == "allow" and billing["facility"]:
            return {"decision": "block", "reason_code": REASON_FACILITY_PLAN_PAYER, "message": FACILITY_PLAN_CHECK_MESSAGE,
                    **billing["summary"], **portal}
        if gate["decision"] == "allow" and billing["stripe"] and not portal["portal_available"]:
            return {"decision": "block", "reason_code": REASON_SUBSCRIPTION_CANCEL_UNAVAILABLE,
                    "message": CANCEL_UNAVAILABLE_CHECK_MESSAGE, **billing["summary"], **portal}
        return {"decision": gate["decision"], "reason_code": gate["reason_code"], "message": gate["message"],
                **billing["summary"], **portal}

    @router.get("/account/deletion-preview")
    async def deletion_preview(user=Depends(get_current_user)):
        """What deleting an account removes, ends, keeps and holds (core.account_lifecycle.DELETION_PREVIEW)."""
        return {"sections": DELETION_PREVIEW}

    @router.put("/account/look")
    async def choose_look(body: AccountLookBody, user=Depends(get_current_user)):
        """The person's own colours for the app, on their account so every device they sign in on uses them. /auth/me
        returns the choice as ``app_look``; an account without one shows the app's starting look."""
        await db.users.update_one({"id": user["id"]}, {"$set": {"app_look": body.look}})
        return {"app_look": body.look}

    @router.put("/account/dashboard-order")
    async def arrange_dashboard(body: DashboardOrderBody, user=Depends(get_current_user)):
        """The person's own order for one dashboard's cards (FF-01-R006 clause 4), on their account so every device
        they sign in on uses it. /auth/me returns it as ``dashboard_order``, {dashboard: [card keys]}. An empty order
        puts that dashboard back in its starting order. Display only: it changes no role, capability or gate."""
        field = f"dashboard_order.{body.dashboard}"
        update = {"$set": {field: body.order}} if body.order else {"$unset": {field: ""}}
        await db.users.update_one({"id": user["id"]}, update)
        return {"dashboard": body.dashboard, "order": body.order}

    @router.get("/account/export")
    async def export_my_data(request: Request, user=Depends(get_current_user)):
        data = await export_user_data(db, user)
        await audit.record(
            action="account.export_requested",
            user=user,
            request=request,
            resource_type="user",
            resource_id=user["id"],
        )
        return data

    @router.post("/account/delete")
    async def delete_my_account(
        body: AccountDeleteBody, request: Request, user=Depends(get_current_user)
    ):
        _require_confirm(body)
        # 21f: first, before the gate's other reasons and before Stripe is read or any plan is touched.
        await _refuse_if_held(user, actor=user, request=request, own=True)
        gate = await deletion_gate(db, user)
        if gate["decision"] != "allow":
            await audit.record(
                action="account.deletion_blocked",
                user=user,
                request=request,
                resource_type="user",
                resource_id=user["id"],
                outcome="denied",
                metadata={"reason_code": gate["reason_code"]},
            )
            raise HTTPException(409, {"code": gate["reason_code"], "message": gate["message"]})

        async def read(checkouts: str) -> Dict[str, Any]:
            try:
                return await _billing_from_stripe(user, checkouts=checkouts)
            except (StripeReadFailed, StripeUnresolved) as exc:
                unresolved = isinstance(exc, StripeUnresolved)
                code = REASON_STRIPE_UNRESOLVED if unresolved else REASON_STRIPE_UNREAD
                await audit.record(
                    action="account.deletion_blocked", user=user, request=request, resource_type="user",
                    resource_id=user["id"], outcome="denied", metadata={"reason_code": code},
                )
                message = STRIPE_UNRESOLVED_MESSAGE if unresolved else STRIPE_UNREAD_MESSAGE
                if checkouts == "expire" and not unresolved:
                    message = STRIPE_UNREAD_AFTER_EXPIRY_MESSAGE   # open checkouts may already have been closed
                raise HTTPException(409, {"code": code, "message": message})

        # Refusals that need no change at Stripe come first, from a read that changes nothing; only then are open
        # checkouts expired and the plans read again, so a refused deletion leaves an open checkout alone.
        billing = await read("report")
        if billing["facility"]:
            await audit.record(
                action="account.deletion_blocked", user=user, request=request, resource_type="user",
                resource_id=user["id"], outcome="denied", metadata={"reason_code": REASON_FACILITY_PLAN_PAYER},
            )
            raise HTTPException(409, {"code": REASON_FACILITY_PLAN_PAYER, "message": FACILITY_PLAN_MESSAGE})
        if billing["store"] and not body.acknowledge_store_subscription:
            raise HTTPException(409, {"code": REASON_STORE_SUBSCRIPTION_ACK, "message": STORE_ACK_MESSAGE,
                                      "store_subscriptions": billing["summary"]["store_subscriptions"]})
        # Under a live key the self-service switch is checked once, before the first write at Stripe, whenever there
        # is anything to change there (an open checkout, a plan, a pending item): a refusal then changes nothing
        # (lead, 12 Nov 2026).
        if billing["stripe_read"] and not stripe_live_session_enabled("portal"):
            try:
                anything = bool(billing["open_checkouts"] or billing["stripe"]) or \
                    await _has_pending_items(billing["customers"])
            except (StripeReadFailed, StripeUnresolved):
                anything = True
            if anything:
                await audit.record(
                    action="account.deletion_blocked", user=user, request=request, resource_type="user",
                    resource_id=user["id"], outcome="denied",
                    metadata={"reason_code": REASON_SUBSCRIPTION_CANCEL_UNAVAILABLE, "step": "before_stripe_writes"},
                )
                raise HTTPException(409, {"code": REASON_SUBSCRIPTION_CANCEL_UNAVAILABLE,
                                          "message": CANCEL_UNAVAILABLE_MESSAGE if billing["stripe"]
                                          else STRIPE_CHANGES_UNAVAILABLE_MESSAGE, "plans_cancelled": 0})
        if billing["stripe_read"]:
            billing = await read("expire")
            if billing["facility"]:
                raise HTTPException(409, {"code": REASON_FACILITY_PLAN_PAYER, "message": FACILITY_PLAN_MESSAGE})
        ours, waived, deleted = [], [], False

        def _waived_record():
            # A fee Stripe didn't confirm deleting (it answered "missing") says so; one it confirmed is as before.
            return [{**{k: w[k] for k in ("amount", "currency", "description")},
                     **({"stripe_confirmed": False} if w.get("stripe_confirmed") is False else {})} for w in waived]

        try:
            # Each confirmed cancel is recorded before the next plan is tried, so a later plan's failure (whose 409
            # names the plans already cancelled) never leaves a cancellation of ours unrecorded.
            for sub in billing["stripe"]:
                outcome = await _cancel_at_stripe(sub, user, request, already_cancelled=len(ours))
                if outcome["ours"]:
                    ours.append(sub["stripe_subscription_id"])
                await _record_cancel(sub, outcome, user, request)
            # Then the pending invoice items, so no later invoice on the customer collects them; what is removed is
            # waived, not refunded, and named in the deletion's audit row (lead, 12 Nov 2026).
            if billing["stripe_read"]:
                try:
                    await _delete_pending_items(billing["customers"], billing["key_live"], user, waived)
                except (StripeReadFailed, StripeUnresolved):
                    await audit.record(
                        action="account.deletion_blocked", user=user, request=request, resource_type="user",
                        resource_id=user["id"], outcome="denied",
                        metadata={"reason_code": REASON_DELETION_INCOMPLETE, "step": "pending_invoice_items",
                                  "plans_cancelled": len(ours), "pending_invoice_items_waived": _waived_record()},
                    )
                    raise HTTPException(409, {"code": REASON_DELETION_INCOMPLETE,
                                              "message": DELETION_INCOMPLETE_MESSAGE if ours
                                              else DELETION_NOT_FINISHED_MESSAGE,
                                              "plans_cancelled": len(ours)})
            result = await anonymize_and_deactivate_user(db, user, performed_by=user, reason=body.reason)
            deleted = True
            # From here the account is deleted: a failure must not say otherwise. Its tokens are already refused
            # (get_current_user ends a deleted account's session), so revoking them is best-effort (review, 12 Nov).
            tokens_revoked = True
            try:
                await revoke_all_user_refresh_tokens(db, user["id"])
            except Exception:
                tokens_revoked = False
                logger.exception("account deletion: refresh tokens of deleted account %s not revoked", user.get("id"))
            await audit.record(
                action="account.deletion_completed",
                user=user,
                request=request,
                resource_type="user",
                resource_id=user["id"],
                metadata={"initiated_by": "self", "reason": body.reason, "cancelled_stripe_subscriptions": ours,
                          "store_subscription_acknowledged": bool(billing["store"]),
                          "pending_invoice_items_waived": _waived_record(), "sessions_ended": tokens_revoked},
            )
        except HTTPException:
            raise   # a cancel's own refusal, which already says which plans were cancelled
        except AccountDeletionHeld as held:
            # 21f: a hold placed after the first read, found by the deletion's own read before its first write.
            await _record_held(user["id"], actor=user, request=request, hold_ids=held.hold_ids, route="self",
                               plans_cancelled=len(ours), pending_invoice_items_waived=_waived_record())
            raise HTTPException(409, {"code": REASON_DELETION_UNAVAILABLE,
                                      "message": HELD_AFTER_CANCEL_MESSAGE if ours else HELD_MESSAGE,
                                      "plans_cancelled": len(ours)}) from None
        except Exception as exc:
            if isinstance(exc, HoldsUnreadable) and not ours and not waived:
                raise HTTPException(503, HOLDS_UNREAD_AFTER_CHECKOUT_MESSAGE if billing.get("stripe_read")
                                    else HOLDS_UNREAD_MESSAGE) from None
            if deleted or (not ours and not waived):
                raise   # nothing changed at Stripe, or the account is already deleted (never reported as not deleted)
            # A plan cancelled or a fee waived at Stripe cannot be undone; say so, record what was waived, and let a
            # retry finish (Stripe, read again, no longer lists either).
            logger.exception("account deletion: %s's Stripe changes were made but the deletion did not finish",
                             user.get("id"))
            if waived:
                await audit.record(
                    action="account.deletion_blocked", user=user, request=request, resource_type="user",
                    resource_id=user["id"], outcome="denied",
                    metadata={"reason_code": REASON_DELETION_INCOMPLETE, "step": "account",
                              "plans_cancelled": len(ours), "pending_invoice_items_waived": _waived_record()},
                )
            raise HTTPException(409, {"code": REASON_DELETION_INCOMPLETE,
                                      "message": DELETION_INCOMPLETE_MESSAGE if ours else DELETION_NOT_FINISHED_MESSAGE,
                                      "plans_cancelled": len(ours)})
        return {"ok": True, **result, "plans_cancelled": len(ours)}

    @router.post("/account/{target_user_id}/delete")
    async def delete_other_account(
        target_user_id: str,
        body: AccountDeleteBody,
        request: Request,
        user=Depends(get_current_user),
    ):
        _require_confirm(body)
        target = await db.users.find_one({"id": target_user_id}, {"_id": 0})
        if not target or resolve_barn_id(target) != resolve_barn_id(user):
            raise HTTPException(404, "User not found")

        acting_as_guardian = await _is_active_guardian_of(db, user["id"], target)
        if not acting_as_guardian:
            # Not the minor's own guardian — this must be a barn-admin-assisted
            # deletion instead. `require` raises 403 for anyone without the
            # capability, same gate every other admin-only route in this
            # codebase uses.
            require(user, "barn:manage")

        # 21f: after the caller is known to act for this account (so nobody else learns anything), before Stripe.
        await _refuse_if_held(target, actor=user, request=request, own=False)

        # Another person never cancels this account's card plan: while it can still charge, the account is not deleted.
        # Nor is it deleted while it pays through a store that keeps renewing: only the holder can cancel there.
        # Decided from Stripe, as for the person's own deletion (lead, 12 Nov 2026): a lost webhook must not let anyone
        # delete an account Stripe can still bill.
        try:
            target_billing = await _billing_from_stripe(target)
        except (StripeReadFailed, StripeUnresolved) as exc:
            code = REASON_STRIPE_UNRESOLVED if isinstance(exc, StripeUnresolved) else REASON_STRIPE_UNREAD
            await audit.record(
                action="account.deletion_blocked", user=user, request=request, resource_type="user",
                resource_id=target_user_id, outcome="denied", metadata={"reason_code": code, "initiated_by": user["id"]},
            )
            raise HTTPException(409, {"code": code, "message": STRIPE_UNREAD_OTHER_MESSAGE if code == REASON_STRIPE_UNREAD
                                      else STRIPE_UNRESOLVED_OTHER_MESSAGE})
        for rows, code, message in ((target_billing["open_checkouts"], REASON_CHECKOUT_OPEN, CHECKOUT_OPEN_OTHER_MESSAGE),
                                    (target_billing["stripe"] + target_billing["facility"], REASON_SUBSCRIPTION_IN_FORCE,
                                     IN_FORCE_MESSAGE),
                                    (target_billing["store"], REASON_STORE_SUBSCRIPTION_IN_FORCE, STORE_IN_FORCE_MESSAGE)):
            if rows:
                await audit.record(
                    action="account.deletion_blocked", user=user, request=request, resource_type="user",
                    resource_id=target_user_id, outcome="denied",
                    metadata={"reason_code": code, "initiated_by": user["id"]},
                )
                raise HTTPException(409, {"code": code, "message": message})

        gate = await deletion_gate(db, target)
        # A guardian or admin performing this on the account holder's behalf is
        # exactly what clears the "minor requires guardian action" block — that
        # is the whole point of this endpoint. The sole-guardian and
        # sole-barn-admin continuity protections are NOT overridable here:
        # they protect a *different* account (the other minor, or the rest of
        # the barn), not the one being deleted, and stay hard blocks either way.
        if gate["decision"] != "allow" and gate["reason_code"] != "minor_requires_guardian_action":
            await audit.record(
                action="account.deletion_blocked",
                user=user,
                request=request,
                resource_type="user",
                resource_id=target_user_id,
                outcome="denied",
                metadata={"reason_code": gate["reason_code"], "initiated_by": user["id"]},
            )
            raise HTTPException(409, {"code": gate["reason_code"], "message": gate["message"]})

        try:
            result = await anonymize_and_deactivate_user(db, target, performed_by=user, reason=body.reason)
        except AccountDeletionHeld as held:
            await _record_held(target_user_id, actor=user, request=request, hold_ids=held.hold_ids, route="other")
            raise HTTPException(409, {"code": REASON_DELETION_UNAVAILABLE, "message": HELD_OTHER_MESSAGE}) from None
        except HoldsUnreadable:
            raise HTTPException(503, HOLDS_UNREAD_OTHER_MESSAGE) from None
        await revoke_all_user_refresh_tokens(db, target_user_id)
        await audit.record(
            action="account.deletion_completed",
            user=user,
            request=request,
            resource_type="user",
            resource_id=target_user_id,
            metadata={"initiated_by": user["id"], "reason": body.reason},
        )
        return {"ok": True, **result}

    return router
