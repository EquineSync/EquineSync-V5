"""Comped plans: a platform administrator gives a workspace a paid plan free of charge.

A comp is a subscription row like any other, so every reader that asks "is this
plan active?" honours it: ``status`` is ``active`` (core/entitlements
ENTITLEMENT_ACTIVE_STATUSES; a status of "comped" would read as no plan), the
barn's pointer names it, and the account projection is synced. What makes it a
comp is ``billing_provider: "comped"`` with ``comped_by``, ``amount_cents: 0``
and no Stripe or store ids, so dunning (Stripe ids only), the subscription
mailer (``pending_emails`` empty) and revenue (basis "zero") leave it alone, and
the admin refund, void and credit routes refuse it.

The plan decides the workspace, exactly as a checkout would (#708): a person's
own plans (owner, trainer, provider Premium) go on that person's private
workspace; barn, enterprise and community plans go on the named facility barn.
A comp never replaces a plan someone is paying for (Stripe or a store); end that
first. One comp row per workspace (``comp_<barn id>``): granting again changes
its plan, and ending it releases the barn's pointer only if it still holds it.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import HTTPException

PROVIDER = "comped"
# Every paid plan in the catalog (core/billing_provisioning PLAN_CATALOG); the two
# free plans are not comps.
PERSONAL_TIERS = frozenset({"individual_owner", "private_owner_plus", "service_provider_premium",
                            "trainer_no_lesson", "trainer_lesson_15", "trainer_lesson_50"})
FACILITY_TIERS = frozenset({"starter_barn", "advanced_barn", "elite_barn", "enterprise", "community_program"})
PAID_TIERS = PERSONAL_TIERS | FACILITY_TIERS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def comp_id(barn_id: str) -> str:
    return f"comp_{barn_id}"


def _refuse(status: int, code: str, message: str) -> None:
    raise HTTPException(status, {"code": code, "message": message})


async def _plan_snapshot(db, tier: str) -> Dict[str, Any]:
    from routes.subscriptions_webhook_handlers import _resolve_plan_for_snapshot
    return (await _resolve_plan_for_snapshot(db, tier)).get("feature_limits") or {}


async def workspace_for(db, *, tier: str, user_id: Optional[str], barn_id: Optional[str]) -> Dict[str, Any]:
    """Where the plan belongs, read only: ``barn_id``, the barn row (None for a
    person's private workspace not created yet), ``person`` and ``owner_user_id``.
    A person's plan needs ``user_id``; a facility plan needs an existing ``barn_id``."""
    from core.billing_access import is_minor_account
    if tier not in PAID_TIERS:
        _refuse(422, "comp_plan_not_paid", "Only a paid plan can be comped.")
    if tier in PERSONAL_TIERS:
        if not user_id or barn_id:
            _refuse(422, "comp_target", "A person's plan is comped to a person: give user_id, not barn_id.")
        person = await db.users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0})
        if not person:
            _refuse(404, "comp_target_missing", "User not found.")
        if is_minor_account(person):
            _refuse(422, "comp_target_minor", "A plan is never comped to a minor's account.")
        from routes.subscriptions import _billing_workspace_id
        workspace = _billing_workspace_id(person, tier)  # their private workspace, as checkout bills it
        barn = await db.barns.find_one({"id": workspace}, {"_id": 0})
        return {"barn_id": workspace, "barn": barn, "person": person, "owner_user_id": person["id"]}
    if not barn_id or user_id:
        _refuse(422, "comp_target", "A barn plan is comped to a barn: give barn_id, not user_id.")
    barn = await db.barns.find_one({"id": barn_id}, {"_id": 0})
    if not barn:
        _refuse(404, "comp_target_missing", "Barn not found.")
    return {"barn_id": barn_id, "barn": barn, "person": None,
            "owner_user_id": barn.get("owner_user_id") or barn.get("created_by")}


# A Stripe or store subscription in any other status may still bill (paused, unpaid,
# incomplete) and come back without re-pointing the barn, so it blocks a comp too.
TERMINAL_STATUSES = frozenset({"canceled", "cancelled", "incomplete_expired", "expired", "refunded", "revoked"})


async def current_paid_source(db, barn_id: str, barn: Optional[Dict[str, Any]], *, tier: str) -> Optional[Dict[str, Any]]:
    """A plan someone pays for (Stripe or a store) on this workspace that has not
    ended: the one the barn points at, or another row of the workspace's own kind.
    On a facility that is a barn plan; a person's plan left on a facility before #708
    belongs to that person, not to the barn, and does not block the barn's comp."""
    from core.store_subscriptions import MANAGED_PROVIDERS, current_subscription_for_barn, subscription_provider
    pointed = await current_subscription_for_barn(db, barn) if barn else None
    rows = await db.subscriptions.find({"barn_id": barn_id}, {"_id": 0}).to_list(200)
    from core.billing_workspace import _is_personal_row
    # A person's plan always goes on their private workspace (workspace_for); a private
    # workspace made by a store or Stripe webhook may carry no billing_scope, so the
    # shared rule (scope, account type or acct_owner_ id) decides for a named barn.
    personal = tier in PERSONAL_TIERS or barn is None or _is_personal_row({"id": barn_id, **(barn or {})})
    own_kind = [r for r in rows if personal or r.get("plan_tier_code") in FACILITY_TIERS]
    for sub in ([pointed] if pointed else []) + own_kind:
        status = str(sub.get("status") or "").strip().lower()
        if subscription_provider(sub) in MANAGED_PROVIDERS and status not in TERMINAL_STATUSES:
            return sub
    return None


async def held_rows(db, rows):
    """Drop comp rows their workspace no longer points at (a paid plan replaced the
    comp, or it was moved): readers that find plans by ``owner_user_id`` honour a
    comp only while it is the workspace's plan. Other rows pass unchanged."""
    out = []
    for row in rows:
        if row.get("billing_provider") == PROVIDER:
            barn = await db.barns.find_one({"id": row.get("barn_id")}, {"_id": 0, "subscription_id": 1})
            if (barn or {}).get("subscription_id") != row.get("id"):
                continue
        out.append(row)
    return out


def comp_row(*, barn_id: str, owner_user_id: Optional[str], tier: str, snapshot: Dict[str, Any],
             admin: Dict[str, Any], reason: str, now: str) -> Dict[str, Any]:
    return {
        "id": comp_id(barn_id), "barn_id": barn_id, "owner_user_id": owner_user_id,
        "plan_tier_code": tier, "plan_id": tier, "status": "active",
        "billing_provider": PROVIDER, "purchase_platform": "admin",
        "amount_cents": 0, "currency": "usd", "billing_cycle": None,
        "entitlements_snapshot": snapshot,
        "comped_by": admin.get("id"), "comped_by_platform_role": admin.get("platform_role"),
        "comped_at": now, "comp_reason": reason,
        "current_period_start": now, "current_period_end": None, "cancel_at_period_end": False, "trial_end": None,
        # Stripe-only fields stay null (the unique index covers strings only); dunning skips rows without them.
        "stripe_customer_id": None, "stripe_subscription_id": None, "stripe_price_id": None,
        "pending_emails": [], "updated_at": now, "last_event_at": now,
    }


async def apply_grant(db, *, target: Dict[str, Any], row: Dict[str, Any]) -> bool:
    """Create a person's private workspace if missing (as checkout does), write the
    comp row, point the barn at it only if its pointer is still the one read
    (compare and set), then sync the account projection. The row comes first so a
    barn never points at a missing row. False when the pointer moved meanwhile (a
    checkout landed): the comp row is put back as it was and the caller answers 409.

    Putting it back undoes what THIS call wrote, and nothing else. A comped barn plan can move to the barn its
    holder creates in the same instant (core/barn_plan.py): the row then has another id and another account.
    - A row this call inserted is removed, by its own ``_id``, whether or not an earlier row had been read (the
      earlier one may have moved before this call wrote, so the write made a new row). Removing by ``id`` also took
      a row another grant made in that instant.
    - A row this call wrote over is replaced whole by what it was, only while it is still that row on that account
      (``_id``, ``id``, ``barn_id``). Replaced by ``_id`` alone, a row that had moved to a barn meanwhile was pulled
      back off the barn, which then pointed at a record that no longer existed (the lead's review of #1466,
      15 Nov 2026).

    KNOWN LIMIT, not closed here: a row this call wrote over that then moved keeps what this call wrote, so a grant
    answered "refused" has changed the comp the barn holds. Putting the content back on the moved row is not enough
    (the move has already copied its tier and limits to the barn and derived the mirrors). And where the earlier
    comp had ENDED, the account's pointer is already empty, the move does not change it, and this call's
    compare-and-set then matches: the grant answers that it worked and points the account at a row that has moved
    away, which "a barn never points at a missing row" above does not hold for. Both need the row write and the
    pointer write in one transaction, so that a move in the same instant conflicts with the grant (independent
    reviews, 15 Nov 2026)."""
    from core.subscription_records import sync_account_subscription_records
    if target["barn"] is None:
        from routes.subscriptions import _resolve_or_create_barn
        target["barn"] = await _resolve_or_create_barn(db, target["person"], tier=row["plan_tier_code"])
    barn = target["barn"]
    created_at = row["comped_at"]
    prior = await db.subscriptions.find_one({"id": row["id"]})
    # A comp written over a free period that ended is open-ended, and a free period has its own end: the field goes
    # unless the row being written carries it (core/free_periods.py).
    from core.free_periods import FIELD as FREE_PERIOD_END
    cleared = {"canceled_at": "", "comp_ended_by": "", "comp_end_reason": ""}
    if FREE_PERIOD_END not in row:
        cleared[FREE_PERIOD_END] = ""
    written = await db.subscriptions.update_one(
        {"id": row["id"]},
        {"$set": {k: v for k, v in row.items() if k != "id"},
         "$setOnInsert": {"created_at": created_at},
         "$unset": cleared},
        upsert=True,
    )
    pointed = await db.barns.update_one(
        {"id": barn["id"], "subscription_id": barn.get("subscription_id")},
        {"$set": {"subscription_id": row["id"], "subscription_tier_code": row["plan_tier_code"],
                  "subscription_entitlements": row["entitlements_snapshot"], "subscription_updated_at": created_at}},
    )
    if not pointed.matched_count:
        if written.upserted_id is not None:
            await db.subscriptions.delete_one({"_id": written.upserted_id, "id": row["id"], "barn_id": row["barn_id"]})
        elif prior:
            await db.subscriptions.replace_one(
                {"_id": prior["_id"], "id": prior["id"], "barn_id": prior.get("barn_id")}, prior)
        return False
    await sync_account_subscription_records(db, row)
    return True


async def apply_end(db, *, row: Dict[str, Any], admin: Dict[str, Any], reason: str, now: str,
                    only_if_unchanged: bool = False) -> Optional[Dict[str, Any]]:
    """Cancel the comp, release the barn's pointer if it still holds it, and sync. With ``only_if_unchanged`` the
    cancel is written only over the plan that was read, still active under its id (the same grant, ``comped_at``, and
    the same end, or none), and None is answered, with nothing else done, when it is not: ended, moved to a new id by
    core/barn_plan.py, or ended and followed by another plan on the same record (its id is the workspace's)."""
    from core.subscription_records import sync_account_subscription_records
    from routes.subscriptions_webhook_handlers import _mirror_inactive_subscription_to_barn
    ended = {"status": "canceled", "canceled_at": now, "comp_ended_by": admin.get("id"),
             "comp_end_reason": reason, "updated_at": now, "last_event_at": now}
    # An ended comp is no longer one a barn-plan move left behind.
    from core.barn_plan import LEFT_FIELD
    which = {"id": row["id"], "billing_provider": PROVIDER}
    if only_if_unchanged:
        from core.free_periods import FIELD as FREE_PERIOD_END
        which.update({"status": "active", "comped_at": row.get("comped_at"),
                      FREE_PERIOD_END: row.get(FREE_PERIOD_END)})
    written = await db.subscriptions.update_one(which, {"$set": ended, "$unset": {LEFT_FIELD: ""}})
    if only_if_unchanged and written.matched_count != 1:
        return None
    barn = await db.barns.find_one({"id": row.get("barn_id")}, {"_id": 0, "subscription_id": 1})
    if (barn or {}).get("subscription_id") == row["id"]:
        # Only a comp that still holds the barn releases it (never another plan's
        # release marker); the mirror resets entitlements and the pointer, compare and set.
        await _mirror_inactive_subscription_to_barn(db, barn_id=row.get("barn_id"), stripe_subscription_id=row["id"])
        await db.barns.update_one({"id": row.get("barn_id"), "subscription_id": None, "last_inactive_subscription_id": row["id"]},
                                  {"$set": {"subscription_tier_code": "free"}})
    final = {**row, **ended}
    await sync_account_subscription_records(db, final)
    return final
