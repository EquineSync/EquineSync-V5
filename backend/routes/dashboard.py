"""routes/dashboard.py — Dashboard summary + deprecated barn-board.

Extracted from server.py (Phase-F). Engine-backed counts derived from
the unified Task Engine, not legacy collections. The /barn-board endpoint
is retained for backward compatibility and emits RFC 8594 deprecation
headers — new callers should use /api/tasks/today directly.
"""
from __future__ import annotations

from datetime import date, datetime, timezone, timedelta
import math
from typing import Optional
from fastapi import APIRouter, Depends, Response

from core import barn_scope, billing_access, invoice_aging
from core.account_route_context import resolve_read_facility_barn_id
from core.billing_projection import MAX_CENTS, enrich_invoices
from core.trainer_billing_authority import program_bound


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _wellness_summary(rows, total_horses):
    """A facility average requires recorded scores across the bounded roster.

    Missing scores are not zero. Count/read disagreement or an over-bound
    roster is held rather than presenting a sample as the facility average.
    The existing score calculation and average rounding are unchanged.
    """
    scores, missing, invalid = [], 0, 0
    for row in rows:
        score = row.get("wellness_score")
        if score is None:
            missing += 1
        elif (isinstance(score, bool) or not isinstance(score, (int, float))
              or not math.isfinite(score) or not 0 <= score <= 100):
            invalid += 1
        else:
            scores.append(score)
    complete = len(rows) == total_horses and total_horses <= 1000
    if not complete or invalid:
        status = "review_required"
    elif not total_horses:
        status = "empty"
    elif not scores:
        status = "not_recorded"
    elif missing:
        status = "partial"
    else:
        status = "ready"
    projection = {"status": status, "total_horses": total_horses,
                  "observed_horses": len(rows), "recorded_scores": len(scores),
                  "unrecorded_scores": missing, "invalid_scores": invalid,
                  "roster_complete": complete}
    return (round(sum(scores) / len(scores)) if status == "ready" else None), projection


def _disputed_in_time(projection):
    """An open dispute raised on or before the invoice's due date (core/billing_projection), counted on its own."""
    return projection.get("in_dispute") is True and projection.get("dispute_before_due") is True


async def _billing_summary(db, barn_id, *, as_of=None, now=None):
    """Project current facility service balances; never infer from issued totals.

    This helper runs only after the existing financial age/role check. The
    same linked-credit/duplicate/journal rules as Billing control the balance.
    A bounded read or unresolved row withholds totals rather than showing an
    incomplete amount as the facility's whole balance.
    """
    rows = await db.invoices.find(
        {"barn_id": barn_id, "status": {"$in": ["open", "overdue"]}}, {"_id": 0},
    ).to_list(1001)
    truncated = len(rows) > 1000
    rows = [row for row in rows[:1000] if not program_bound(row)]
    outstanding, overdue, count, overdue_count, held, aging_unknown = 0, 0, 0, 0, 0, 0
    disputed_in_time, disputed_in_time_count = 0, 0
    projected = await enrich_invoices(db, rows, now=now, report_day=as_of)
    for row in projected:
        projection = row["financial_projection"]
        amount = projection["remaining_service_amount_cents"]
        if (projection["collection_hold"] or projection["currency"] != "USD"
                or isinstance(amount, bool) or not isinstance(amount, int)
                or not 0 <= amount <= MAX_CENTS):
            held += 1
            continue
        if not amount:
            continue
        outstanding += amount
        count += 1
        aging = row["aging_projection"]
        if aging["state"] not in {"current", "due", "past_due"}:
            aging_unknown += 1
        else:
            # FF-34-R005 C2: an open dispute's amount is not overdue; the undisputed rest is (BPF-REQ-053).
            disputed = projection.get("disputed_amount_cents") if type(projection.get("disputed_amount_cents")) is int else 0
            disputed = min(max(0, disputed), amount)
            in_time = _disputed_in_time(projection) and disputed > 0
            if in_time:
                # Founder, 11 Nov: the disputed part of a dispute raised on or before the due date has its own count,
                # never grouped with overdue; only that part, the undisputed rest still ages.
                disputed_in_time += disputed
                disputed_in_time_count += 1
            if aging["state"] == "past_due" and not (in_time and disputed == amount):
                overdue += amount - disputed
                overdue_count += 1
    review = bool(held or truncated or outstanding > MAX_CENTS or overdue > MAX_CENTS)
    return {
        "status": "review_required" if review else "ready", "currency": "USD",
        "as_of_date": as_of.isoformat() if as_of else None, "review_required_count": held,
        "aging_status": "unavailable" if aging_unknown else "ready", "aging_review_count": aging_unknown,
        "aging_bases": invoice_aging.aging_bases(projected),
        "outstanding_cents": None if review else outstanding,
        "outstanding_invoice_count": None if review else count,
        "overdue_cents": None if review or aging_unknown else overdue,
        "overdue_invoice_count": None if review or aging_unknown else overdue_count,
        "disputed_in_time_cents": None if review else disputed_in_time,
        "disputed_in_time_invoice_count": None if review else disputed_in_time_count,
    }


def build_router(db, get_current_user, tenant_id: str) -> APIRouter:
    router = APIRouter(prefix="/dashboard", tags=["dashboard"])

    @router.get("/summary")
    async def dashboard(account_id: Optional[str] = None, as_of_date: Optional[date] = None, user=Depends(get_current_user)):
        """Engine-derived dashboard counts. Feed/meds/lesson counts come from
        the unified Task Engine (Phase-A migration, Feb 19 2026).
        """
        today_start = _now_utc().replace(hour=0, minute=0, second=0, microsecond=0)
        today_end = today_start + timedelta(days=1)
        today_start_iso = today_start.isoformat()
        today_end_iso = today_end.isoformat()
        barn_id = await resolve_read_facility_barn_id(db, user, account_id=account_id)

        total_horses = await db.horses.count_documents({"barn_id": barn_id})
        from core.horse_scope import fence_clause   # FD-27: a horse whose owner removed the reader is not counted
        stall_rest = await db.horses.count_documents({"barn_id": barn_id, "status": {"$in": ["stall_rest", "rehab"]},
                                                      **await fence_clause(db, user, "id", barn_id)})
        active_injuries = await db.injuries.count_documents({"barn_id": barn_id, "status": {"$in": ["active", "monitoring", "improving"]}})

        feed_q = {"tenant_id": tenant_id, "barn_id": barn_id, "category": "feed",
                  "scheduled_at": {"$gte": today_start_iso, "$lt": today_end_iso}}
        feed_today_total = await db.tasks.count_documents(feed_q)
        feed_pending = await db.tasks.count_documents({**feed_q, "status": {"$nin": ["completed", "skipped", "cancelled"]}})

        med_q = {"tenant_id": tenant_id, "barn_id": barn_id, "category": "medication",
                 "scheduled_at": {"$gte": today_start_iso, "$lt": today_end_iso}}
        meds_due = await db.tasks.count_documents({**med_q, "status": {"$nin": ["completed", "skipped", "cancelled"]}})
        meds_missed = await db.task_completions.count_documents({
            "tenant_id": tenant_id, "barn_id": barn_id, "voided": {"$ne": True},
            "outcome": {"$in": ["refused", "skipped"]},
            "completed_at": {"$gte": today_start_iso, "$lt": today_end_iso},
        })

        pending_sr = await db.service_requests.count_documents({"barn_id": barn_id, "status": "pending"})
        open_incidents = await db.incidents.count_documents({"barn_id": barn_id, "status": {"$ne": "closed"}})
        lessons_today = await db.lessons.count_documents({"barn_id": barn_id, "start_time": {"$regex": f"^{_now_utc().date().isoformat()}"}})

        # FD-2026-10-02-41: billing figures are for the barn's staff. Every other
        # account, a rider's or a minor's included, reads zero here. Resolve the
        # account-holder age boundary before even loading financial records;
        # an operational role never overrides the minor/unknown-age denial.
        billing = {"status": "not_authorized", "currency": "USD", "outstanding_cents": 0,
                   "outstanding_invoice_count": 0, "overdue_cents": 0,
                   "overdue_invoice_count": 0, "review_required_count": 0}
        if not billing_access.is_minor_account(user) and user.get("role") in ("admin", "barn_owner", "barn_manager"):
            billing = await _billing_summary(db, barn_id, as_of=as_of_date, now=_now_utc())
        # Retain the established response keys for existing callers, with
        # their literal overdue meaning. A review hold is not a zero balance.
        overdue_invoices = billing["overdue_invoice_count"]
        overdue_amount = None if billing["overdue_cents"] is None else billing["overdue_cents"] / 100

        wellness_list = await db.horses.find({"barn_id": barn_id}, {"_id": 0, "wellness_score": 1}).to_list(1001)
        avg_wellness, wellness_summary = _wellness_summary(wellness_list, total_horses)

        return {
            "total_horses": total_horses,
            "feed_pending": feed_pending,
            "feed_today_total": feed_today_total,
            "meds_due": meds_due,
            "meds_missed": meds_missed,
            "stall_rest": stall_rest,
            "active_injuries": active_injuries,
            "billing_summary": billing,
            "overdue_invoices": overdue_invoices,
            "overdue_amount": overdue_amount,
            "pending_service_requests": pending_sr,
            "open_incidents": open_incidents,
            "lessons_today": lessons_today,
            "avg_wellness": avg_wellness,
            "wellness_summary": wellness_summary,
            "_source": "engine",
        }

    @router.get("/barn-board")
    async def barn_board(response: Response, account_id: Optional[str] = None, user=Depends(get_current_user)):
        """DEPRECATED (Phase-A): kept for backward compatibility while callers
        migrate to /tasks/today. Backed by the unified Task Engine.
        """
        barn_scope.require_barn_staff(user)  # audit finding 11: lessons, stall rest and incidents for the whole barn
        response.headers["Deprecation"] = "true"
        response.headers["Sunset"] = "Wed, 30 Apr 2026 00:00:00 GMT"
        response.headers["Link"] = '</api/tasks/today>; rel="successor-version"'
        today_start = _now_utc().replace(hour=0, minute=0, second=0, microsecond=0)
        today_end = today_start + timedelta(days=1)
        today_str = _now_utc().date().isoformat()
        barn_id = await resolve_read_facility_barn_id(db, user, account_id=account_id)
        # FD-27: nothing about a horse whose owner removed the reader (still mounted: tests pin this route).
        from core.horse_scope import fence_clause
        tasks_fence = await fence_clause(db, user, "linked_horse_ids", barn_id)
        horse_fence = await fence_clause(db, user, "horse_id", barn_id)

        feed = await db.tasks.find({
            "tenant_id": tenant_id, "barn_id": barn_id, "category": "feed",
            "scheduled_at": {"$gte": today_start.isoformat(), "$lt": today_end.isoformat()}, **tasks_fence,
        }, {"_id": 0}).sort("scheduled_at", 1).to_list(200)
        meds = await db.tasks.find({
            "tenant_id": tenant_id, "barn_id": barn_id, "category": "medication",
            "scheduled_at": {"$gte": today_start.isoformat(), "$lt": today_end.isoformat()}, **tasks_fence,
        }, {"_id": 0}).sort("scheduled_at", 1).to_list(200)
        # A lesson names its horse, a substitute and the horse actually ridden: none may be a fenced horse.
        lesson_q = {"barn_id": barn_id, "start_time": {"$regex": f"^{today_str}"}}
        if horse_fence:
            fenced = horse_fence["horse_id"]["$nin"]
            lesson_q["$and"] = [{f: {"$nin": fenced}} for f in ("horse_id", "substitute_horse_id", "actual_horse_id")]
        lessons = await db.lessons.find(lesson_q, {"_id": 0}).to_list(200)
        stall_rest = await db.horses.find({"barn_id": barn_id, "status": {"$in": ["stall_rest", "rehab"]},
                                           **await fence_clause(db, user, "id", barn_id)},
                                          {"_id": 0, "removed_custodian_user_ids": 0}).to_list(100)
        incidents = await db.incidents.find({"barn_id": barn_id, **horse_fence}, {"_id": 0}).sort("occurred_at", -1).to_list(5)
        return {
            "date": today_str,
            "feed": feed,
            "medications": meds,
            "lessons": lessons,
            "stall_rest": stall_rest,
            "urgent": incidents,
            "_deprecated": "Use /tasks/today; this endpoint will be removed.",
        }

    return router
