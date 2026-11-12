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

import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from auth_security import revoke_all_user_refresh_tokens
from core import audit
from core import subscription_payment_ledger as ledger
from core.account_lifecycle import (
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
)
from core.permissions import require
from core.stripe_client import stripe_client, stripe_live_session_enabled, stripe_value
from core.tenancy import resolve_barn_id

logger = logging.getLogger("equinesync.account")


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
                         "Billing, or try again.")
# Only the account holder can cancel their own plan or store subscription; another person is never sent to Billing.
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
# The same two refusals as read on the page before the person has tried anything (money review, 12 Nov 2026).
FACILITY_PLAN_CHECK_MESSAGE = ("You pay for your barn's EquineSync plan, so your account can't be deleted yet. Email "
                               "support@equine-sync.com to move the barn's billing or end its plan, then delete your "
                               "account.")
CANCEL_UNAVAILABLE_CHECK_MESSAGE = ("Your plan can't be cancelled in the app right now, so your account can't be deleted "
                                    "here yet. Email support@equine-sync.com to cancel your plan and delete your account.")
STORE_ACK_MESSAGE = ("Your App Store or Google Play subscription keeps charging until you cancel it there. "
                     "Confirm that you have read this to delete your account.")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def cancel_idempotency_key(user_id: str, stripe_subscription_id: str) -> str:
    return f"account-delete-cancel:{user_id}:{stripe_subscription_id}"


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

    def _stripe_status(client, stripe_subscription_id: str) -> Optional[str]:
        """Stripe's own word on the plan, read back when the cancel call's outcome is unknown."""
        try:
            return stripe_value(client.v1.subscriptions.retrieve(stripe_subscription_id), "status")
        except Exception:
            logger.exception("account deletion: could not read back Stripe subscription %s", stripe_subscription_id)
            return None

    async def _cancel_for_deletion(sub: Dict[str, Any], user: Dict[str, Any], request: Request,
                                   already_cancelled: int = 0) -> None:
        """Cancel one plan at Stripe now (no refund, no proration), then record it. Raises 409 unless Stripe says the
        plan is cancelled."""
        sid = sub["stripe_subscription_id"]
        key = cancel_idempotency_key(user["id"], sid)
        if not stripe_live_session_enabled("portal"):
            await audit.record(
                action="account.deletion_blocked", user=user, request=request, resource_type="user",
                resource_id=user["id"], outcome="denied",
                metadata={"reason_code": REASON_SUBSCRIPTION_CANCEL_UNAVAILABLE, "stripe_subscription_id": sid},
            )
            raise HTTPException(409, {"code": REASON_SUBSCRIPTION_CANCEL_UNAVAILABLE,
                                      "message": CANCEL_UNAVAILABLE_MESSAGE})
        status: Optional[str] = None
        client = None
        try:
            client = stripe_client(os.environ.get("STRIPE_API_KEY"))
            # invoice_now and prorate false: nothing is billed or credited for the time left (founder, 12 Nov 2026).
            # Stripe also stops collecting the plan's open invoices once it is cancelled.
            result = client.v1.subscriptions.cancel(
                sid, params={"invoice_now": False, "prorate": False,
                             "cancellation_details": {"comment": "Account deleted by its owner"}},
                options={"idempotency_key": key})
            status = stripe_value(result, "status")
        except Exception:
            logger.exception("account deletion: Stripe cancel of %s for %s failed or its outcome is unknown",
                             sid, user.get("id"))
            if client is not None:
                status = _stripe_status(client, sid)
        if (status or "").strip().lower() != "canceled":
            await audit.record(
                action="account.deletion_blocked", user=user, request=request, resource_type="user",
                resource_id=user["id"], outcome="denied",
                metadata={"reason_code": REASON_SUBSCRIPTION_CANCEL_FAILED, "stripe_subscription_id": sid,
                          "stripe_status": status},
            )
            message = CANCEL_FAILED_MESSAGE
            if already_cancelled:
                message += (f" {already_cancelled} of your other plans {'was' if already_cancelled == 1 else 'were'} "
                            "already cancelled, with no refund.")
            raise HTTPException(409, {"code": REASON_SUBSCRIPTION_CANCEL_FAILED, "message": message,
                                      "plans_cancelled": already_cancelled})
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
                      "idempotency_key": key},
        )

    @router.get("/account/deletion-check")
    async def deletion_check(user=Depends(get_current_user)):
        """What deleting this account would do, read before the person confirms: whether it may be deleted at all,
        the card plans it would cancel, and the store subscriptions that keep charging."""
        gate = await deletion_gate(db, user)
        billing = await deletion_billing_state(db, user)
        if gate["decision"] == "allow" and billing["facility"]:
            return {"decision": "block", "reason_code": REASON_FACILITY_PLAN_PAYER, "message": FACILITY_PLAN_CHECK_MESSAGE,
                    **billing["summary"]}
        cancel_available = stripe_live_session_enabled("portal")
        if gate["decision"] == "allow" and billing["stripe"] and not cancel_available:
            return {"decision": "block", "reason_code": REASON_SUBSCRIPTION_CANCEL_UNAVAILABLE,
                    "message": CANCEL_UNAVAILABLE_CHECK_MESSAGE, **billing["summary"]}
        return {"decision": gate["decision"], "reason_code": gate["reason_code"], "message": gate["message"],
                **billing["summary"]}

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

        billing = await deletion_billing_state(db, user)
        if billing["facility"]:
            await audit.record(
                action="account.deletion_blocked", user=user, request=request, resource_type="user",
                resource_id=user["id"], outcome="denied", metadata={"reason_code": REASON_FACILITY_PLAN_PAYER},
            )
            raise HTTPException(409, {"code": REASON_FACILITY_PLAN_PAYER, "message": FACILITY_PLAN_MESSAGE})
        if billing["store"] and not body.acknowledge_store_subscription:
            raise HTTPException(409, {"code": REASON_STORE_SUBSCRIPTION_ACK, "message": STORE_ACK_MESSAGE,
                                      "store_subscriptions": billing["summary"]["store_subscriptions"]})
        for done, sub in enumerate(billing["stripe"]):
            await _cancel_for_deletion(sub, user, request, already_cancelled=done)

        result = await anonymize_and_deactivate_user(db, user, performed_by=user, reason=body.reason)
        await revoke_all_user_refresh_tokens(db, user["id"])
        await audit.record(
            action="account.deletion_completed",
            user=user,
            request=request,
            resource_type="user",
            resource_id=user["id"],
            metadata={"initiated_by": "self", "reason": body.reason,
                      "cancelled_stripe_subscriptions": [sub["stripe_subscription_id"] for sub in billing["stripe"]],
                      "store_subscription_acknowledged": bool(billing["store"])},
        )
        return {"ok": True, **result, "plans_cancelled": len(billing["stripe"])}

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

        # Another person never cancels this account's card plan: while it can still charge, the account is not deleted.
        # Nor is it deleted while it pays through a store that keeps renewing: only the holder can cancel there.
        target_billing = await deletion_billing_state(db, target)
        for rows, code, message in ((target_billing["stripe"] + target_billing["facility"], REASON_SUBSCRIPTION_IN_FORCE,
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

        result = await anonymize_and_deactivate_user(db, target, performed_by=user, reason=body.reason)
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
