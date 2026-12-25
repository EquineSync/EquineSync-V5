"""routes/admin_portal/alerts.py — Phase Admin-7A.2b per-surface
split of the locked Admin-1..6 surface.

Behaviour is byte-identical to the previous in-`portal.py` block —
this file lifts the route handler(s) (and surface-specific helpers /
constants) into a dedicated module that `portal.py::build_router`
calls via `register(router, ctx)`.

Locked behaviour (no role / route / audit / response changes). The
route map preservation invariant from `test_admin_portal_admin7a.py`
guarantees the surface keeps registering under the same paths +
methods.
"""
from __future__ import annotations

import asyncio
import logging
import re as _re_module
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from core import audit
from core.permissions import (
    PLATFORM_ROLES,
    platform_role,
    require_platform_role,
)

from ._helpers import (
    SECTION_CAPABILITIES,
    _sections_for,
    _ACTIVITY_PREFIXES,
    _ACTIVITY_EXCLUDE_PREFIXES,
    _METADATA_SCRUB_KEYS,
    _redact_stripe_in_string,
    _scrub_metadata,
    _scrub_metadata_value,
    _scrub_text,
    _admin_ref,
    _resolve_admin_ref,
    _attach_admin_ref,
    _strip_keys,
)


logger = logging.getLogger(__name__)


# ----------------------------------------------------------------------
# Surface role + constant sets — promoted to module scope in Admin-7A.2b
# round-2 so source-level drift guards can import them directly.
# ----------------------------------------------------------------------
_ALERTS_TAB_ROLES = {
    "super_admin", "platform_admin", "support_admin", "billing_admin",
}
_BILLING_ADMIN_ALERT_KEYS = {
    "billing_webhook_retry", "payment_failure",
    "pending_subscription_email_stale", "deleted_owner_payment",
    "paid_barn_still_restricted", "reinstatement_fee_not_assessed",
    "paid_checkout_not_confirmed",
    # A plan a barn-plan move left on its buyer's own account, one kind for each reason (core/barn_plan.py).
    "barn_plan_left_barn_has_plan", "barn_plan_left_account_holds_another",
    "barn_plan_left_barn_has_store_plan", "barn_plan_left_barn_has_comp",
    # Two Stripe-billed paid plans in force for one account (routes/subscriptions.accounts_with_two_plans_in_force).
    "two_paid_plans_in_force",
    # A barn's plan in force whose buyer's account is deleted (routes/subscriptions.barn_plans_whose_buyer_is_deleted).
    "barn_plan_buyer_deleted",
    # A payee with a failed payout newer than its last paid one (core/payout_failure_notice.py; FF-33-R007 PR 2).
    "provider_payout_failed",
}


def register(router, ctx) -> None:
    """Register this surface's routes onto `router` with the
    shared `ctx` (db, get_current_user, plus any cross-surface
    helpers needed by this surface)."""
    db = ctx.db
    get_current_user = ctx.get_current_user
    _facility_label_map = ctx.facility_label_map

    # --- Alerts -------------------------------------------------------
    # Read-only; derived on-read from existing collections. NO alerts
    # collection. NO dismissal endpoint (locked guardrail). Role +
    # billing-scope sets live at MODULE scope above for drift guards.

    def _alert_ref(key: str, source_ids: List[str]) -> str:
        """Deterministic opaque ref for an alert row — derived from the
        alert key + the sorted set of source ids it summarizes."""
        import hashlib
        h = hashlib.sha256(
            (key + "|" + ",".join(sorted(source_ids))).encode("utf-8")
        ).hexdigest()
        return f"av_{h[:24]}"

    @router.get("/admin/portal/alerts")
    async def list_alerts(request: Request,
                          user=Depends(get_current_user)):
        require_platform_role(user)
        role = platform_role(user)
        if role not in _ALERTS_TAB_ROLES:
            raise HTTPException(403, "Your platform role cannot view alerts.")
        scoped = role == "billing_admin"
        now = datetime.now(timezone.utc)
        h24 = (now - timedelta(hours=24)).isoformat()
        h72 = (now - timedelta(hours=72)).isoformat()
        h48 = (now - timedelta(hours=48)).isoformat()
        h1 = (now - timedelta(hours=1)).isoformat()
        alerts: List[Dict[str, Any]] = []

        # 1) billing_webhook_retry
        if (not scoped) or "billing_webhook_retry" in _BILLING_ADMIN_ALERT_KEYS:
            rows = await db.billing_events.find(
                {"processing_status": {"$in": [
                    "retry_502", "metadata_missing_retryable",
                ]}, "event_created_at": {"$gte": h24}},
                {"_id": 1, "barn_id": 1, "event_created_at": 1},
            ).to_list(length=500)
            if rows:
                by_barn: Dict[Optional[str], List[Dict[str, Any]]] = {}
                for r in rows:
                    by_barn.setdefault(r.get("barn_id"), []).append(r)
                for barn_id, group in by_barn.items():
                    src_ids = [str(g["_id"]) for g in group]
                    ts_vals = [g.get("event_created_at") for g in group if g.get("event_created_at")]
                    alerts.append({
                        "alert_ref": _alert_ref("billing_webhook_retry", src_ids),
                        "key": "billing_webhook_retry",
                        "severity": "warning",
                        "facility_id": barn_id, "facility_name": None,
                        "count": len(group),
                        "oldest_at": min(ts_vals) if ts_vals else None,
                        "newest_at": max(ts_vals) if ts_vals else None,
                        "drill_in": None,
                    })

        # 2) pending_subscription_email_stale
        if (not scoped) or "pending_subscription_email_stale" in _BILLING_ADMIN_ALERT_KEYS:
            rows = await db.subscriptions.find(
                {"pending_emails": {"$exists": True, "$ne": []},
                 "updated_at": {"$lt": h72}},
                {"_id": 1, "barn_id": 1, "updated_at": 1, "pending_emails": 1},
            ).to_list(length=500)
            for r in rows:
                alerts.append({
                    "alert_ref": _alert_ref("pending_subscription_email_stale", [str(r["_id"])]),
                    "key": "pending_subscription_email_stale",
                    "severity": "warning",
                    "facility_id": r.get("barn_id"), "facility_name": None,
                    "count": len(r.get("pending_emails") or []),
                    "oldest_at": r.get("updated_at"),
                    "newest_at": r.get("updated_at"),
                    "drill_in": {"kind": "subscription",
                                 "admin_ref": _admin_ref("as", r["_id"])},
                })

        # 3) payment_failure
        if (not scoped) or "payment_failure" in _BILLING_ADMIN_ALERT_KEYS:
            rows = await db.subscription_invoices.find(
                {"payment_failure_count": {"$gt": 0},
                 "status": {"$ne": "paid"}},
                {"_id": 1, "barn_id": 1, "subscription_id": 1,
                 "payment_failure_count": 1, "updated_at": 1},
            ).to_list(length=500)
            for r in rows:
                alerts.append({
                    "alert_ref": _alert_ref("payment_failure", [str(r["_id"])]),
                    "key": "payment_failure",
                    "severity": "warning",
                    "facility_id": r.get("barn_id"), "facility_name": None,
                    "count": r.get("payment_failure_count") or 1,
                    "oldest_at": r.get("updated_at"),
                    "newest_at": r.get("updated_at"),
                    "drill_in": {"kind": "payment",
                                 "admin_ref": _admin_ref("ap", r["_id"])},
                })

        # 4) pending_user_approval_stale (NOT in billing_admin scope)
        if not scoped:
            rows = await db.users.find(
                {"role_status": "pending_review",
                 "created_at": {"$lt": h48}},
                {"_id": 0, "id": 1, "barn_id": 1, "created_at": 1},
            ).to_list(length=500)
            for r in rows:
                alerts.append({
                    "alert_ref": _alert_ref("pending_user_approval_stale", [r["id"]]),
                    "key": "pending_user_approval_stale",
                    "severity": "warning",
                    "facility_id": r.get("barn_id"), "facility_name": None,
                    "count": 1,
                    "oldest_at": r.get("created_at"),
                    "newest_at": r.get("created_at"),
                    "drill_in": {"kind": "user", "admin_ref": r["id"]},
                })

        # 5) denied_admin_access_pattern (NOT in billing_admin scope)
        if not scoped:
            pipeline = [
                {"$match": {"outcome": "denied",
                            "action": {"$regex": "^admin\\.portal\\."},
                            "ts": {"$gte": h1}}},
                {"$group": {"_id": "$actor_email",
                            "count": {"$sum": 1},
                            "oldest": {"$min": "$ts"},
                            "newest": {"$max": "$ts"}}},
                {"$match": {"count": {"$gte": 3}}},
            ]
            agg_rows = await db.audit_log.aggregate(pipeline).to_list(length=200)
            for r in agg_rows:
                actor = r.get("_id") or "unknown"
                alerts.append({
                    "alert_ref": _alert_ref("denied_admin_access_pattern", [actor]),
                    "key": "denied_admin_access_pattern",
                    "severity": "warning",
                    "facility_id": None, "facility_name": None,
                    "actor_email": actor, "count": r.get("count", 0),
                    "oldest_at": r.get("oldest"), "newest_at": r.get("newest"),
                    "drill_in": None,
                })

        # 5b) deleted_owner_payment: a Checkout session paid after its owner's account was deleted (lead, 12 Nov 2026).
        # The plan is cancelled at once by the webhook; the payment taken stays for support (refunding is the founder's
        # call), and the alert is critical while Stripe has not confirmed the cancellation.
        if (not scoped) or "deleted_owner_payment" in _BILLING_ADMIN_ALERT_KEYS:
            rows = await db.subscriptions.find(
                {"$or": [{"owner_deleted_payment_at": {"$exists": True}},
                         {"owner_deleted_cancel_failed_at": {"$exists": True}}]},
                {"_id": 1, "barn_id": 1, "owner_deleted_payment_at": 1, "owner_deleted_cancel_failed_at": 1},
            # Unconfirmed cancels first, so the cap never drops a plan Stripe may still bill (newest first).
            ).sort([("owner_deleted_cancel_failed_at", -1), ("owner_deleted_payment_at", -1)]).to_list(length=500)
            for r in rows:
                alerts.append({
                    "alert_ref": _alert_ref("deleted_owner_payment", [str(r["_id"])]),
                    "key": "deleted_owner_payment",
                    "severity": "critical" if r.get("owner_deleted_cancel_failed_at") else "warning",
                    "facility_id": r.get("barn_id"), "facility_name": None,
                    "count": 1,
                    "oldest_at": r.get("owner_deleted_payment_at") or r.get("owner_deleted_cancel_failed_at"),
                    "newest_at": r.get("owner_deleted_cancel_failed_at") or r.get("owner_deleted_payment_at"),
                    "drill_in": {"kind": "subscription", "admin_ref": _admin_ref("as", r["_id"])},
                })

        # 5c) paid_barn_still_restricted: a debt was settled and the lift of its barn has failed at least twice
        # (core/dunning._lift_owed; #960, lead 13 Nov 2026). The barn has paid and may still be restricted; every tick
        # retries the lift and clears the stamp when it works, so the alert ends by itself or needs a person.
        # The barn named is the one still restricted: the barn the debt holds (core.dunning.held_account). A debt
        # left on a person's own account holds the barn they created, so the account its row is filed on is named
        # beside it (``debt_account_id``), for finding the debt (the group lead's ruling, 18 Nov 2026).
        if (not scoped) or "paid_barn_still_restricted" in _BILLING_ADMIN_ALERT_KEYS:
            from core.dunning import HOLDS_BARN_FIELD, held_account
            rows = await db.subscriptions.find(
                {"dunning_lift_pending": True, "dunning_lift_failed_at": {"$ne": None}},
                {"_id": 1, "barn_id": 1, HOLDS_BARN_FIELD: 1, "dunning_lift_failed_at": 1, "dunning_lift_failures": 1},
            ).sort("dunning_lift_failed_at", 1).to_list(length=500)
            for r in rows:
                held = held_account(r)
                alerts.append({
                    "alert_ref": _alert_ref("paid_barn_still_restricted", [str(r["_id"])]),
                    "key": "paid_barn_still_restricted",
                    "severity": "critical",
                    "facility_id": held, "facility_name": None,
                    "debt_account_id": r.get("barn_id") if held != r.get("barn_id") else None,
                    "count": int(r.get("dunning_lift_failures") or 0),
                    "oldest_at": r.get("dunning_lift_failed_at"), "newest_at": r.get("dunning_lift_failed_at"),
                    "drill_in": {"kind": "subscription", "admin_ref": _admin_ref("as", r["_id"])},
                })

        # 5d) reinstatement_fee_not_assessed: the $50 fee of a debt could not be created in Stripe at least twice
        # (core/dunning._record_reserved_fee; #960, lead 13 Nov 2026). Until it is assessed the debt cannot be settled,
        # so a barn that pays its invoices would stay restricted. Every tick tries again and clears the stamp when
        # it works. The way out when it never can (the customer was deleted in Stripe, say) is to mark the fee paid
        # (``dunning_fee_paid_at``): the settle then goes through, and the row leaves this list at once.
        if (not scoped) or "reinstatement_fee_not_assessed" in _BILLING_ADMIN_ALERT_KEYS:
            rows = await db.subscriptions.find(
                {"dunning_fee_assess_failed_at": {"$ne": None}, "dunning_fee_paid_at": {"$in": [None]},
                 "dunning_fee_cents": {"$in": [None, 0]}, "dunning_stage": {"$nin": [None, "none"]}},
                {"_id": 1, "barn_id": 1, "dunning_fee_assess_failed_at": 1, "dunning_fee_assess_failures": 1},
            ).sort("dunning_fee_assess_failed_at", 1).to_list(length=500)
            for r in rows:
                alerts.append({
                    "alert_ref": _alert_ref("reinstatement_fee_not_assessed", [str(r["_id"])]),
                    "key": "reinstatement_fee_not_assessed",
                    "severity": "critical",
                    "facility_id": r.get("barn_id"), "facility_name": None,
                    "count": int(r.get("dunning_fee_assess_failures") or 0),
                    "oldest_at": r.get("dunning_fee_assess_failed_at"), "newest_at": r.get("dunning_fee_assess_failed_at"),
                    "drill_in": {"kind": "subscription", "admin_ref": _admin_ref("as", r["_id"])},
                })

        # 5e) paid_checkout_not_confirmed: a person completed Checkout and, ten minutes after this app first saw the
        # session complete, no subscription is stored for it: its webhook has not been processed (lead, 13 Nov 2026;
        # core/checkout_in_flight). They have paid, or started their trial, and cannot get in, and the checkout route
        # refuses to sell them a second plan. The webhook clears the memory when it lands, so the alert ends by
        # itself; until then it needs a person (resend the event from Stripe). The session id is in the error the
        # checkout route logs, and is not shown here, as no Stripe id is.
        if (not scoped) or "paid_checkout_not_confirmed" in _BILLING_ADMIN_ALERT_KEYS:
            from core.checkout_in_flight import COLLECTION as _CHECKOUTS, STUCK_AFTER as _STUCK_AFTER
            since = (now - _STUCK_AFTER).isoformat()
            rows = await db[_CHECKOUTS].find(
                {"holder": "person", "complete_seen_at": {"$ne": None, "$lte": since}}, {"_id": 0},
            ).sort("complete_seen_at", 1).to_list(length=500)
            for r in rows:
                plan_id = r.get("subscription_id")
                if plan_id and await db.subscriptions.find_one({"stripe_subscription_id": plan_id}, {"_id": 1}):
                    continue      # its subscription is stored after all: only the clear of the memory was lost
                alerts.append({
                    "alert_ref": _alert_ref("paid_checkout_not_confirmed", [str(r.get("user_id"))]),
                    "key": "paid_checkout_not_confirmed",
                    "severity": "critical",
                    "facility_id": r.get("account_id"), "facility_name": None,
                    "count": 1,
                    "oldest_at": r.get("complete_seen_at"), "newest_at": r.get("complete_seen_at"),
                    "drill_in": {"kind": "user", "admin_ref": r.get("user_id")},
                })

        # 5f) barn_plan_left_*: a barn plan that can still be in force was NOT moved to the barn its buyer created,
        # and stays on the buyer's own account (core/barn_plan.py, ``LEFT_FIELD``; the lead's review of #1466,
        # 15 Nov 2026). The barn does not have the plan, and the buyer may be paying for it beside another. One kind
        # for each reason. The mark goes when the plan moves or ends, so the alert ends by itself or needs a person.
        from core.barn_plan import (LEFT_ALERT_KEYS as _LEFT_KEYS, LEFT_FIELD as _LEFT,
                                    LEFT_NEVER_LISTED as _LEFT_ENDED, left_now as _left_now)
        left_kinds = {reason: key for reason, key in _LEFT_KEYS.items() if (not scoped) or key in _BILLING_ADMIN_ALERT_KEYS}
        if left_kinds:
            cursor = db.subscriptions.find(
                # Rows ended in the usual spellings are left out here, to read fewer. The rest are judged by
                # ``_left_now`` as they are read, oldest first, and the first 500 that pass are listed: capped before
                # judging, 500 stale marks (a plan changed to a tier that is not a barn's, an end spelt another way)
                # hid every live one. The cursor is walked, never loaded whole, and no further than it takes to list
                # 500 (CodeRabbit, 15 Nov 2026). Walked with ``async for``: the stand-in databases other features'
                # tests put behind this route answer that, and not every cursor method.
                {f"{_LEFT}.reason": {"$in": sorted(left_kinds)}, "status": {"$nin": list(_LEFT_ENDED)}},
                {"_id": 1, _LEFT: 1, "status": 1, "plan_tier_code": 1},
            ).sort(f"{_LEFT}.at", 1)
            listed, read = 0, 0
            async for r in cursor:
                read += 1
                # A bound on the walk itself: every plan a move could plausibly have left behind, many times over.
                if listed >= 500 or read > 100_000:
                    break
                # The row as it is now, whatever its mark says: an ended plan, or one changed to a plan that is not a
                # barn's, may still carry a mark nothing came to clear.
                if not _left_now(r):
                    continue
                listed += 1
                left = r[_LEFT]
                alerts.append({
                    "alert_ref": _alert_ref(left_kinds[left["reason"]], [str(r["_id"])]),
                    "key": left_kinds[left["reason"]],
                    "severity": "warning",
                    # The barn the plan was not moved to: where support looks first. Text or nothing: it is used
                    # as a key when the barns are named, and one odd mark must not take every alert away.
                    "facility_id": left.get("barn_id") if isinstance(left.get("barn_id"), str) else None,
                    "facility_name": None,
                    "count": 1,
                    "oldest_at": left.get("at"), "newest_at": left.get("at"),
                    "drill_in": {"kind": "subscription", "admin_ref": _admin_ref("as", r["_id"])},
                })

        # 5g) two_paid_plans_in_force: one account with two or more Stripe-billed paid plans in force. Both bill, and
        # the app shows one. Two Checkout sessions of one account paid within seconds still store two plans (the
        # lead's money review of #1514, 15 Nov 2026). Read from the rows as they are, so it also lists two plans
        # stored in the same instant and plans stored before this alert existed, and it ends by itself when one plan
        # ends. Nothing is cancelled automatically: support decides with the customer (founder's 21g). The read is
        # of the Stripe plans in force only, through an index (TWO_PLANS_QUERY). The drill-in opens the newest plan.
        if (not scoped) or "two_paid_plans_in_force" in _BILLING_ADMIN_ALERT_KEYS:
            from routes.subscriptions import accounts_with_two_plans_in_force
            for found in await accounts_with_two_plans_in_force(db):
                alerts.append({
                    # The plans it covers, as the other alerts name their rows: a third plan, or another pair
                    # later, is a new alert.
                    "alert_ref": _alert_ref("two_paid_plans_in_force", [str(row_id) for row_id in found["row_ids"]]),
                    "key": "two_paid_plans_in_force",
                    "severity": "critical",
                    "facility_id": found["account_id"], "facility_name": None,
                    "count": found["count"],
                    "oldest_at": found["since"], "newest_at": found["latest"],
                    "drill_in": {"kind": "subscription", "admin_ref": _admin_ref("as", found["row_ids"][-1])},
                })

        # 5h) barn_plan_buyer_deleted: a barn's paid plan in force whose recorded buyer's account is deleted. The
        # plan stays with the barn and keeps billing the card that person entered (founder's "21g Keep Barn Plan"
        # and "21g Alert only", 14 Nov 2026): nothing is cancelled automatically. Read from the rows as they are
        # (lead's ruling, 15 Nov 2026), so one plan is one alert whatever events arrived, and it ends when the
        # buyer on the row is a living account or the plan ends. Critical when the barn has no manager left:
        # nobody there can open its billing. deleted_owner_payment above stays for a person's own plan, which is
        # still cancelled.
        if (not scoped) or "barn_plan_buyer_deleted" in _BILLING_ADMIN_ALERT_KEYS:
            from routes.subscriptions import barn_plans_whose_buyer_is_deleted
            for found in await barn_plans_whose_buyer_is_deleted(db):
                alerts.append({
                    "alert_ref": _alert_ref("barn_plan_buyer_deleted", [str(found["row_id"])]),
                    "key": "barn_plan_buyer_deleted",
                    "severity": "warning" if found["has_manager"] else "critical",
                    "facility_id": found["account_id"], "facility_name": None,
                    "count": 1,
                    "oldest_at": found["since"], "newest_at": found["since"],
                    "drill_in": {"kind": "subscription", "admin_ref": _admin_ref("as", found["row_id"])},
                })

        # 5i) provider_payout_failed (FF-33-R007 PR 2, Q13 on #1670; FINANCE_FEATURES=payout_failure_notice): a
        # provider, practice or barn whose payout failed after its last paid one. The payee was told in the app
        # (core/payout_failure_notice.py). Read from the payout rows as they are, so it ends by itself once a later
        # payout is paid. A row per payee account; its payouts name it, so another failure later is a new alert.
        from core import payout_failure_notice as _payouts_failing
        if ((not scoped) or _payouts_failing.ALERT_KEY in _BILLING_ADMIN_ALERT_KEYS) and _payouts_failing.switched_on():
            for found in await _payouts_failing.failing_payees(db):
                alerts.append({
                    "alert_ref": _alert_ref(_payouts_failing.ALERT_KEY, found["payout_ids"]),
                    "key": _payouts_failing.ALERT_KEY,
                    "severity": "warning",
                    "facility_name": None,
                    **_payouts_failing.alert_place(found),
                    "count": found["count"],
                    "oldest_at": found["oldest_at"], "newest_at": found["newest_at"],
                })

        # 6) rider_health_purge_failed (NOT in billing_admin scope): a deleted account whose rider-health readings
        # could not be removed and whose automatic retries stopped (FF-48-R005; consent draft 7.3). The sweep clears
        # the stamp once the rows are gone, so the alert ends when the deletion is finished by hand.
        if not scoped:
            rows = await db.users.find(
                {"account_status": "deleted", "rider_health_purge_failed_at": {"$exists": True}},
                {"_id": 0, "id": 1, "rider_health_purge_failed_at": 1},
            ).to_list(length=500)
            for r in rows:
                alerts.append({
                    "alert_ref": _alert_ref("rider_health_purge_failed", [r["id"]]),
                    "key": "rider_health_purge_failed",
                    "severity": "warning",
                    "facility_id": None, "facility_name": None,
                    "count": 1,
                    "oldest_at": r.get("rider_health_purge_failed_at"),
                    "newest_at": r.get("rider_health_purge_failed_at"),
                    "drill_in": {"kind": "user", "admin_ref": r["id"]},
                })

        # 7) gmail_held_revoke_failed (NOT in billing_admin scope; 21f): a deleted account under a legal hold whose Gmail
        # grant could not be revoked at Google after core.account_lifecycle.GMAIL_HELD_REVOKE_ATTEMPTS tries. The
        # access must be ended by hand (the hold keeps the rows, never the access).
        if not scoped:
            rows = await db.users.find(
                {"account_status": "deleted", "gmail_held_revoke_failed_at": {"$exists": True}},
                {"_id": 0, "id": 1, "gmail_held_revoke_failed_at": 1},
            ).to_list(length=500)
            for r in rows:
                alerts.append({
                    "alert_ref": _alert_ref("gmail_held_revoke_failed", [r["id"]]),
                    "key": "gmail_held_revoke_failed",
                    "severity": "critical",
                    "facility_id": None, "facility_name": None,
                    "count": 1,
                    "oldest_at": r.get("gmail_held_revoke_failed_at"),
                    "newest_at": r.get("gmail_held_revoke_failed_at"),
                    "drill_in": {"kind": "user", "admin_ref": r["id"]},
                })

        # Resolve facility names in batch (no Stripe IDs).
        facility_labels = await _facility_label_map(
            [a.get("facility_id") for a in alerts]
        )
        for a in alerts:
            a["facility_name"] = facility_labels.get(a.get("facility_id"))

        await audit.record(
            action="admin.portal.read.alerts",
            user=user, request=request,
            resource_type="admin_portal", resource_id="alerts",
            outcome="success", status_code=200,
            metadata={"count": len(alerts), "scoped": scoped},
        )
        return {"items": alerts, "total": len(alerts)}
