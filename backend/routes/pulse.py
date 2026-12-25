"""Build-Next-15A - Today Pulse read-only data contract.

This route gives role-home pages a stable, privacy-safe set of counts and
visibility flags. It intentionally does not return task rows, care payloads,
alert triggers, audit diffs, Stripe IDs, or staff notes.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core.account_route_context import active_read_account
from core.account_context import (
    is_facility_context,
    is_individual_owner_context,
    resolve_active_context,
)
from core.barn_clock import barn_zone, local_day_bounds
from core import privileged_session
from core.permissions import PLATFORM_ROLES


SCHEMA_VERSION = "bn15a.today_pulse.v1"
VISIBILITY_POLICY_SCHEMA_VERSION = "bn15c_b.barn_visibility_policy.v1"
VISIBILITY_POLICY_COLLECTION = "barn_visibility_policies"
VISIBILITY_POLICY_MODES = {"siloed", "community", "custom"}
DEFAULT_OWNER_SAFE_SUMMARY_COUNTS = {"total_horses": False}
COMPLETED_TASK_STATUSES = {"completed", "skipped", "cancelled"}   # ended: no longer to do
DONE_TASK_STATUSES = {"completed", "skipped"}   # G-090: a cancelled task is no longer to do, and was never done
MANAGER_ROLES = {"admin", "barn_admin", "barn_owner", "barn_manager"}
STAFF_ROLES = {"groom", "working_student", "trainer"}
OWNER_SAFE_ROLES = {"horse_owner", "parent", "rider"}


class BarnVisibilityPolicyIn(BaseModel):
    mode: str = Field(default="siloed")
    owner_safe_summary_counts: Dict[str, bool] = Field(default_factory=dict)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _clean(value: Any) -> str:
    return str(value or "").strip().lower()


async def _count(collection, query: Dict[str, Any]) -> int:
    return int(await collection.count_documents(query))


async def _find_one(collection, query: Dict[str, Any], projection: Optional[Dict[str, Any]] = None):
    if projection is None:
        return await collection.find_one(query)
    return await collection.find_one(query, projection)


def _empty_card(visible: bool = False, tone: str = "neutral") -> Dict[str, Any]:
    return {"visible": visible, "count": 0, "tone": tone}


def _privacy_contract() -> Dict[str, bool]:
    return {
        "counts_only": True,
        "raw_payloads_included": False,
        "staff_notes_included": False,
        "alert_triggers_included": False,
        "source_check_ids_included": False,
        "audit_diffs_included": False,
        "auth_tokens_included": False,
        "passwords_included": False,
        "stripe_ids_included": False,
    }


def _deferred_items() -> list[str]:
    return [
        "cross-role_screenshot_evidence",
        "barn_visibility_policy_cross_role_screenshot_evidence",
        "notification_delivery_changes",
        "billing_enforcement_changes",
    ]


def normalize_barn_visibility_policy(doc: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Return the safe barn visibility policy shape used by Today Pulse.

    Unknown modes fail closed to siloed. Unknown toggle keys are ignored so a
    planted or stale policy cannot expose future counts before code supports
    them deliberately.
    """
    raw_mode = _clean((doc or {}).get("mode"))
    mode = raw_mode if raw_mode in VISIBILITY_POLICY_MODES else "siloed"
    raw_counts = (doc or {}).get("owner_safe_summary_counts") or {}
    counts = {
        key: bool(raw_counts.get(key, default))
        for key, default in DEFAULT_OWNER_SAFE_SUMMARY_COUNTS.items()
    }
    if mode == "siloed":
        counts["total_horses"] = False
    elif mode == "community":
        counts["total_horses"] = True
    return {
        "schema_version": VISIBILITY_POLICY_SCHEMA_VERSION,
        "mode": mode,
        "owner_safe_summary_counts": counts,
    }


async def _barn_visibility_policy(db, barn_id: str) -> Dict[str, Any]:
    doc = await _find_one(
        db[VISIBILITY_POLICY_COLLECTION],
        {"barn_id": barn_id},
        {"_id": 0, "mode": 1, "owner_safe_summary_counts": 1},
    )
    return normalize_barn_visibility_policy(doc)


def _owner_safe_total_horses_enabled(policy: Dict[str, Any]) -> bool:
    counts = policy.get("owner_safe_summary_counts") or {}
    return bool(counts.get("total_horses"))


def owner_safe_horse_count_allowed(role: Any, policy: Dict[str, Any]) -> bool:
    """The one rule for who outside the barn's staff sees its horse count: an owner-safe role, and only while the
    barn's visibility policy shares it. The pulse's cards and /dashboard/summary both read it (the lead's ruling,
    14 Nov 2026)."""
    return _clean(role) in OWNER_SAFE_ROLES and _owner_safe_total_horses_enabled(policy)


async def summary_visibility(db, barn_id: str, role: Any) -> Dict[str, Any]:
    """What a barn-wide summary may show this role (routes/dashboard.py /summary; the lead's ruling, 14 Nov 2026).
    The pulse's manager and staff roles: everything (no policy read). An owner-safe role: the horse count only when the
    barn's policy shares it. Any other role the pulse doesn't name: nothing, as its cards show them nothing."""
    clean = _clean(role)
    if clean in MANAGER_ROLES or clean in STAFF_ROLES:
        return {"scope": "staff"}
    policy = await _barn_visibility_policy(db, barn_id)
    return {"scope": "owner_safe" if clean in OWNER_SAFE_ROLES else "none", "policy": policy["mode"],
            "total_horses": owner_safe_horse_count_allowed(clean, policy)}


def _policy_response(policy: Dict[str, Any], barn_id: str) -> Dict[str, Any]:
    return {
        "barn_id": barn_id,
        "schema_version": policy["schema_version"],
        "mode": policy["mode"],
        "owner_safe_summary_counts": policy["owner_safe_summary_counts"],
        "deferred": [
            "owner_safe_open_alert_count_visibility",
            "owner_safe_urgent_alert_count_visibility",
        ],
    }


def _require_visibility_policy_manager(context: Dict[str, Any]) -> None:
    if _clean(context.get("role")) not in MANAGER_ROLES:
        raise HTTPException(403, "Barn visibility policy requires manager access.")
    if _clean(context.get("membership_status")) != "active":
        raise HTTPException(403, "Barn visibility policy requires active facility membership.")


def _pulse_barn(user: Dict[str, Any], account_id: Optional[str]) -> Optional[str]:
    """The barn both pulse reads serve: the request's active barn, the value core.account_route_context's gate returns
    (lead, 13 Nov 2026). A membership row never supplies it; a person in their private workspace has no facility."""
    from core.barn_joining import in_private_workspace   # call time: barn_joining imports the app's store
    barn_id = active_read_account(user, account_id)
    return None if in_private_workspace(user) else barn_id


async def _left_this_barn(db, user: Dict[str, Any], barn_id: str) -> bool:
    """With no selectable row for the active barn: whether a row for it says the person's place there ended, was
    suspended or was rejected. No row at all (sign-up writes none until the startup backfill) is not that; such a
    person still reads their barn under the request's role. A row can only narrow (CodeRabbit on #1467)."""
    row = await db["account_memberships"].find_one({
        "user_id": user.get("id"), "account_type": "facility",
        "$or": [{"barn_id": barn_id}, {"account_id": barn_id}],
        "$nor": [{"membership_status": {"$in": ["active", "pending_review"]},
                  "role_status": {"$in": [None, "", "active"]}}],
    }, {"_id": 0, "id": 1})
    return bool(row)


async def _resolve_visibility_policy_barn(db, user: Dict[str, Any], account_id: Optional[str] = None) -> str:
    # The request's active barn, under the role core.auth decided (lead, 13 Nov 2026): never another account's, and
    # never a barn a membership row names. A row for this barn, if there is one, can only narrow (its status).
    barn_id = _pulse_barn(user, account_id)
    if not barn_id:
        raise HTTPException(404, "Facility context not found.")
    context = await resolve_active_context(db, user, requested_account_id=barn_id)
    active = context.get("active_context") or {}
    if active and not is_facility_context(active):
        raise HTTPException(404, "Facility context not found.")
    if not active and await _left_this_barn(db, user, barn_id):
        raise HTTPException(403, "Barn visibility policy requires active facility membership.")
    _require_visibility_policy_manager({"role": user.get("role"),
                                        "membership_status": active.get("membership_status") or "active"})
    if await _facility_disabled(db, barn_id):
        raise HTTPException(403, "Facility unavailable.")
    return barn_id


async def _facility_disabled(db, barn_id: str) -> bool:
    barn = await _find_one(db.barns, {"id": barn_id}, {"_id": 0, "status": 1})
    return bool(barn and barn.get("status") == "disabled")


async def _build_platform_cards(db) -> Dict[str, Dict[str, Any]]:
    return {
        "todays_work": _empty_card(False),
        "horse_care": _empty_card(False),
        "owner_requests": _empty_card(False),
        "setup": _empty_card(False),
        "plan_usage": _empty_card(False),
        "platform": {
            "visible": True,
            "users": await _count(db.users, {}),
            "facilities": await _count(db.barns, {}),
            "open_owner_requests": await _count(
                db.service_requests,
                {"source": "owner_care_ledger", "status": {"$in": ["new", "in_progress"]}},
            ),
            "open_alerts": await _count(
                db.horse_ledger_alerts,
                {"status": {"$in": ["open", "acknowledged"]}},
            ),
            "tone": "neutral",
        },
    }


async def _build_facility_cards(
    db,
    *,
    barn_id: str,
    user: Dict[str, Any],
    tenant_id: str,
    effective_role: Optional[str] = None,
) -> Dict[str, Dict[str, Any]]:
    # FF-01-R003 (the lead, #1749, 28 Nov 2026): the work card's day is the barn's own day, the day GET /tasks/today
    # serves (the barn's zone, or the default zone for a barn with none), not the UTC day. For a barn in US Central the
    # UTC day turned over at 6 pm: that evening's work dropped out of the card and tomorrow morning's came in.
    zone = await barn_zone(db, barn_id)
    day_start, day_end = local_day_bounds(_now_utc(), zone)
    today_start, today_end = day_start.isoformat(), day_end.isoformat()
    role = _clean(effective_role or user.get("role"))
    manager_visible = role in MANAGER_ROLES
    staff_visible = manager_visible or role in STAFF_ROLES
    owner_safe_visible = role in OWNER_SAFE_ROLES
    visibility_policy = await _barn_visibility_policy(db, barn_id)
    owner_safe_total_horses = owner_safe_horse_count_allowed(role, visibility_policy)

    # FD-27 (#1772; the lead, #1700, 28 Nov 23:37Z): every count below of horse records leaves out a horse whose owner
    # removed the reader, with the fence /dashboard/summary, GET /tasks/today and the watch glance apply. The fenced ids
    # are read once, as the summary reads them, so every count in one pulse has the same fence; for everyone the fence
    # doesn't reach the list is empty and every query is unchanged.
    from core.horse_scope import fenced_horse_ids
    fenced = await fenced_horse_ids(db, user, barn_id)

    def fence(field):   # core.horse_scope.fence_clause's clause, on the ids read above
        return {field: {"$nin": fenced}} if fenced else {}

    horse_fence, task_fence, record_fence = fence("id"), fence("linked_horse_ids"), fence("horse_id")

    task_base = {
        "tenant_id": tenant_id,
        "barn_id": barn_id,
        "scheduled_at": {"$gte": today_start, "$lt": today_end},
        **task_fence,
    }
    pending_tasks = await _count(db.tasks, {**task_base, "status": {"$nin": list(COMPLETED_TASK_STATUSES)}})
    completed_tasks = await _count(db.tasks, {**task_base, "status": {"$in": sorted(DONE_TASK_STATUSES)}})
    horse_count = await _count(db.horses, {"barn_id": barn_id, **horse_fence})
    open_alerts = await _count(
        db.horse_ledger_alerts,
        {"barn_id": barn_id, "status": {"$in": ["open", "acknowledged"]}, **record_fence},
    )
    urgent_alerts = await _count(
        db.horse_ledger_alerts,
        {"barn_id": barn_id, "status": {"$in": ["open", "acknowledged"]}, "severity": "urgent", **record_fence},
    )
    owner_requests = await _count(
        db.service_requests,
        {"barn_id": barn_id, "source": "owner_care_ledger", "status": {"$in": ["new", "in_progress"]}, **record_fence},
    )
    from core.onboarding_progress import find_progress  # FF-05-R001: this barn's setup, not another's
    progress = await find_progress(db, user.get("id"), barn_id, {"_id": 0, "completed": 1, "steps": 1})
    # Asked at read time: a free period's stored limits lapse with its end (PR C, entitlements.limits_in_force).
    from core.entitlements import limits_in_force
    usage = limits_in_force(await _find_one(db.account_usage_limits, {"account_id": barn_id}, {"_id": 0}))
    horse_limit = None if not usage else usage.get("horse_limit")
    # The plan card is the barn's plan, not a horse record: its limit counts every horse in the barn, a fenced one
    # included, as the summary left billing unfenced (#1762; FD-27: payments made or due are retained).
    plan_horses = await _count(db.horses, {"barn_id": barn_id}) if horse_fence else horse_count
    over_horse_limit = bool(isinstance(horse_limit, int) and plan_horses > horse_limit)

    return {
        "todays_work": {
            "visible": staff_visible,
            "pending": pending_tasks if staff_visible else 0,
            "completed": completed_tasks if staff_visible else 0,
            "count": (pending_tasks + completed_tasks) if staff_visible else 0,
            "tone": "attention" if staff_visible and pending_tasks else "neutral",
        },
        "horse_care": {
            "visible": staff_visible or owner_safe_visible,
            "horses": horse_count if (staff_visible or owner_safe_total_horses) else 0,
            "open_alerts": open_alerts if staff_visible else 0,
            "urgent_alerts": urgent_alerts if staff_visible else 0,
            "visibility_policy": visibility_policy["mode"],
            "tone": "urgent" if staff_visible and urgent_alerts else ("attention" if staff_visible and open_alerts else "neutral"),
        },
        "owner_requests": {
            "visible": manager_visible,
            "pending": owner_requests if manager_visible else 0,
            "count": owner_requests if manager_visible else 0,
            "tone": "attention" if manager_visible and owner_requests else "neutral",
        },
        "setup": {
            "visible": True,
            "completed": bool(progress and progress.get("completed")),
            "completion_percent": _completion_percent(progress),
            "tone": "neutral",
        },
        "plan_usage": {
            "visible": manager_visible,
            "active_horses": plan_horses if manager_visible else 0,
            "horse_limit": horse_limit if manager_visible else None,
            "over_limit": over_horse_limit if manager_visible else False,
            "tone": "attention" if manager_visible and over_horse_limit else "neutral",
        },
        "platform": _empty_card(False),
    }


def _completion_percent(progress: Optional[Dict[str, Any]]) -> Optional[int]:
    if not progress:
        return None
    steps = progress.get("steps") or {}
    if not isinstance(steps, dict) or not steps:
        return 100 if progress.get("completed") else 0
    completed = sum(1 for status in steps.values() if status == "complete")
    return round(100 * completed / max(1, len(steps)))


async def _build_individual_owner_cards(db, *, user: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    from core.onboarding_progress import find_progress  # FF-05-R001: this workspace's setup
    progress = await find_progress(db, user.get("id"), user.get("barn_id"), {"_id": 0, "completed": 1, "steps": 1})
    user_id = user.get("id")
    from core.leasee_grants import owner_clause  # every owner field, co-owners included (founder C91)
    horse_q = owner_clause(user_id)
    horse_count = await _count(db.horses, horse_q)

    return {
        "todays_work": _empty_card(False),
        "horse_care": {
            "visible": True,
            "horses": horse_count,
            "open_alerts": 0,
            "urgent_alerts": 0,
            "tone": "neutral",
        },
        "owner_requests": _empty_card(False),
        "setup": {
            "visible": True,
            "completed": bool(progress and progress.get("completed")),
            "completion_percent": _completion_percent(progress),
            "tone": "neutral",
        },
        "plan_usage": _empty_card(False),
        "platform": _empty_card(False),
    }


def _none_cards() -> Dict[str, Dict[str, Any]]:
    return {
        "todays_work": _empty_card(False),
        "horse_care": _empty_card(False),
        "owner_requests": _empty_card(False),
        "setup": _empty_card(False),
        "plan_usage": _empty_card(False),
        "platform": _empty_card(False),
    }


async def build_today_pulse(
    db,
    user: Dict[str, Any],
    *,
    account_id: Optional[str] = None,
    tenant_id: str = "default",
) -> Dict[str, Any]:
    """Build a privacy-safe role-home pulse response.

    This is kept separate from the FastAPI route so focused tests can exercise
    the contract without needing a live server.
    """
    # The request's active barn, under the role core.auth decided (lead, 13 Nov 2026): a named account that is not
    # that barn answers the generic 404. A context row only says whether this is an individual owner's workspace; it
    # never supplies the barn or the role. A person in a barn with no matching row still reads that barn's pulse,
    # unless a row for it says their place there ended, was suspended or was rejected (_left_this_barn).
    barn_id = _pulse_barn(user, account_id)
    context = await resolve_active_context(db, user, requested_account_id=barn_id)
    active = context.get("active_context")
    platform_role = context.get("platform_role")
    role = _clean(user.get("role"))

    scope: Dict[str, Any] = {
        "kind": "none",
        "account_id": None,
        "barn_id": None,
        "role": role or None,
        "platform_role": platform_role,
        "requested_account_id": account_id,
        "requested_context_found": context.get("requested_context_found"),
    }

    if platform_role in PLATFORM_ROLES and privileged_session.ok(user):
        # P01-D (D-03): the platform branch needs a privileged session; otherwise
        # the person is served as the ordinary member they also are.
        scope.update({"kind": "platform"})
        cards = await _build_platform_cards(db)
    elif barn_id and not is_individual_owner_context(active) and (active or not await _left_this_barn(db, user, barn_id)):
        if await _facility_disabled(db, barn_id):
            raise HTTPException(403, "Facility unavailable.")
        effective_role = _clean(user.get("role"))
        scope.update({
            "kind": "facility",
            "account_id": barn_id,
            "barn_id": barn_id,
            "role": effective_role or None,
        })
        cards = await _build_facility_cards(
            db,
            barn_id=barn_id,
            user=user,
            tenant_id=tenant_id,
            effective_role=effective_role,
        )
    elif is_individual_owner_context(active):
        scope.update({
            "kind": "individual_owner",
            "account_id": active.get("account_id"),
            "barn_id": None,
        })
        cards = await _build_individual_owner_cards(db, user=user)
    else:
        cards = _none_cards()

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": _now_utc().isoformat(),
        "scope": scope,
        "cards": cards,
        "privacy": _privacy_contract(),
        "deferred": _deferred_items(),
    }


def build_router(db, get_current_user, tenant_id: str) -> APIRouter:
    router = APIRouter(prefix="/pulse", tags=["pulse"])

    @router.get("/today")
    async def today_pulse(account_id: Optional[str] = None, user=Depends(get_current_user)):
        return await build_today_pulse(db, user, account_id=account_id, tenant_id=tenant_id)

    @router.get("/visibility-policy")
    async def get_visibility_policy(account_id: Optional[str] = None, user=Depends(get_current_user)):
        barn_id = await _resolve_visibility_policy_barn(db, user, account_id=account_id)
        return _policy_response(await _barn_visibility_policy(db, barn_id), barn_id)

    @router.put("/visibility-policy")
    async def put_visibility_policy(
        body: BarnVisibilityPolicyIn,
        account_id: Optional[str] = None,
        user=Depends(get_current_user),
    ):
        barn_id = await _resolve_visibility_policy_barn(db, user, account_id=account_id)
        policy = normalize_barn_visibility_policy(body.model_dump())
        now = _now_utc().isoformat()
        await db[VISIBILITY_POLICY_COLLECTION].update_one(
            {"barn_id": barn_id},
            {
                "$set": {
                    "barn_id": barn_id,
                    "schema_version": VISIBILITY_POLICY_SCHEMA_VERSION,
                    "mode": policy["mode"],
                    "owner_safe_summary_counts": policy["owner_safe_summary_counts"],
                    "updated_at": now,
                    "updated_by": user.get("id"),
                },
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )
        return _policy_response(policy, barn_id)

    return router
