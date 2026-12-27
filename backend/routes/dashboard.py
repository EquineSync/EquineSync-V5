"""routes/dashboard.py — Dashboard summary + deprecated barn-board.

Extracted from server.py (Phase-F). Engine-backed counts derived from
the unified Task Engine, not legacy collections. The /barn-board endpoint
is retained for backward compatibility and emits RFC 8594 deprecation
headers — new callers should use /api/tasks/today directly.
"""
from __future__ import annotations

from datetime import date, datetime, timezone, timedelta
import math
from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, HTTPException, Response

from core import barn_scope, billing_access, invoice_aging
from core.account_route_context import resolve_read_facility_barn_id
from core.barn_clock import barn_zone, local_day_bounds
from core.billing_projection import MAX_CENTS, enrich_invoices
from core.trainer_billing_authority import program_bound
from core.retained_archive import not_archived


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
        elif aging["state"] == "past_due":
            # FF-34-R005 C2: an open dispute's amount is not overdue; the undisputed rest is (BPF-REQ-053).
            disputed = projection.get("disputed_amount_cents") if type(projection.get("disputed_amount_cents")) is int else 0
            overdue += max(0, amount - disputed)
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
    }


_NOT_AUTHORIZED_BILLING = {"status": "not_authorized", "currency": "USD", "outstanding_cents": 0,
                           "outstanding_invoice_count": 0, "overdue_cents": 0, "overdue_invoice_count": 0,
                           "review_required_count": 0}


async def _withheld_summary(db, user, barn_id: str, visibility: Dict[str, Any]) -> Dict[str, Any]:
    """The summary for a role outside the barn's staff: every key kept, every barn-wide figure null except the horse
    count when the policy shares it. Nothing else is read but the barn's zone, named as it is for staff (a zone name
    says nothing about a horse). Billing reads not authorized, as before. FD-27: the shared count leaves out a horse
    whose owner removed the reader."""
    from core.horse_scope import fence_clause
    total = (await db.horses.count_documents({"barn_id": barn_id, **await fence_clause(db, user, "id", barn_id)})
             if visibility.get("total_horses") else None)
    return {
        "total_horses": total, "feed_pending": None, "feed_today_total": None, "meds_due": None, "meds_missed": None,
        "stall_rest": None, "active_injuries": None, "billing_summary": dict(_NOT_AUTHORIZED_BILLING),
        "overdue_invoices": 0, "overdue_amount": 0.0, "pending_service_requests": None, "open_incidents": None,
        "lessons_today": None, "avg_wellness": None, "wellness_summary": None,
        "timezone": str((await barn_zone(db, barn_id)).key), "visibility": visibility, "_source": "engine",
    }


def build_router(db, get_current_user, tenant_id: str) -> APIRouter:
    router = APIRouter(prefix="/dashboard", tags=["dashboard"])

    @router.get("/readiness")
    async def readiness(account_id: Optional[str] = None, user=Depends(get_current_user)):
        """FF-01-R003 (R003-2b): readiness by area, each from its own source, for the barn's setup roles."""
        from core import facility_readiness
        from core.permissions import require_setup_role
        require_setup_role(user)
        barn_id = await resolve_read_facility_barn_id(db, user, account_id=account_id)
        # As the summary: a person whose place in this barn ended, was suspended or was rejected reads nothing of it,
        # whatever role the account still carries (routes/pulse._left_this_barn). No row at all is not that.
        from routes import pulse
        if await pulse._left_this_barn(db, user, barn_id):
            from core.account_context import resolve_active_context
            context = await resolve_active_context(db, user, requested_account_id=barn_id)
            if not context.get("active_context"):
                raise HTTPException(403, "Readiness is not available to you")
        from core.billing_access import is_minor_account
        return await facility_readiness.readiness(db, barn_id, minor=is_minor_account(user))

    @router.get("/summary")
    async def dashboard(account_id: Optional[str] = None, as_of_date: Optional[date] = None, user=Depends(get_current_user)):
        """Engine-derived dashboard counts. Feed/meds/lesson counts come from
        the unified Task Engine (Phase-A migration, Feb 19 2026).
        """
        barn_id = await resolve_read_facility_barn_id(db, user, account_id=account_id)
        # The lead's ruling (14 Nov 2026): the summary follows the barn's visibility policy, decided by the pulse's own
        # rule, by the person's role in this barn. The barn's staff read it as before; an owner-safe role (horse owner,
        # parent, rider) reads the horse count only when the policy shares it, and any other role nothing barn-wide.
        # There is no platform exception (the lead, on #1540): a platform account reads as its role here, and an assist
        # read of a barn has its own route, with a stated reason and an audit entry (core/platform_assist).
        # A withheld figure is null, not a zero; a screen whose role is out of date may still show it as 0.
        from routes import pulse
        # As the pulse (lead's after-78 list on #1540): a person with no current row for this barn whose row says their
        # place there ended, was suspended or was rejected reads nothing barn-wide, whatever role their account still
        # carries. No row at all is not that (sign-up writes none until the backfill), and a current row still counts.
        if await pulse._left_this_barn(db, user, barn_id):
            from core.account_context import resolve_active_context
            context = await resolve_active_context(db, user, requested_account_id=barn_id)
            if not context.get("active_context"):
                return await _withheld_summary(db, user, barn_id, {"scope": "left"})
        visibility = await pulse.summary_visibility(db, barn_id, user.get("role"))
        if visibility["scope"] != "staff":
            return await _withheld_summary(db, user, barn_id, visibility)

        # FD-27 (lead, #1700, 28 Nov 22:37Z): every count below of horse records leaves out a horse whose owner removed
        # the reader, as the barn board's lists do. The fenced ids are read once; for everyone the fence doesn't reach
        # the list is empty and every query is unchanged.
        from core.horse_scope import fenced_horse_ids
        fenced = await fenced_horse_ids(db, user, barn_id)

        def fence(field):   # core.horse_scope.fence_clause's clause, on the ids read above
            return {field: {"$nin": fenced}} if fenced else {}

        total_horses = await db.horses.count_documents({"barn_id": barn_id, **fence("id")})
        stall_rest = await db.horses.count_documents({"barn_id": barn_id, "status": {"$in": ["stall_rest", "rehab"]},
                                                      **fence("id")})
        from core.clinical_corrections import NOT_MARKED   # FF-06-R008-A: an injury marked as never real isn't counted
        active_injuries = await db.injuries.count_documents(not_archived({
            "barn_id": barn_id, "status": {"$in": ["active", "monitoring", "improving"]},
            **NOT_MARKED, **fence("horse_id")}))

        # FF-01-R003 (the lead, 28 Nov 2026): the summary's day is the barn's own day, the day GET /tasks/today serves
        # (core/barn_clock: the barn's zone, or the default zone for a barn with none), not the UTC day. For a barn in
        # US Central the UTC day turned over at 6 pm: that evening's feed dropped out and tomorrow morning's came in.
        zone = await barn_zone(db, barn_id)
        today_start, today_end = local_day_bounds(_now_utc(), zone)
        today_start_iso = today_start.isoformat()
        today_end_iso = today_end.isoformat()

        feed_q = {"tenant_id": tenant_id, "barn_id": barn_id, "category": "feed",
                  "scheduled_at": {"$gte": today_start_iso, "$lt": today_end_iso}, **fence("linked_horse_ids")}
        # G-093: "of N meals today" is the feedings the day lists, and GET /tasks lists no cancelled one.
        feed_today_total = await db.tasks.count_documents({**feed_q, "status": {"$ne": "cancelled"}})
        feed_pending = await db.tasks.count_documents({**feed_q, "status": {"$nin": ["completed", "skipped", "cancelled"]}})

        med_q = {"tenant_id": tenant_id, "barn_id": barn_id, "category": "medication",
                 "scheduled_at": {"$gte": today_start_iso, "$lt": today_end_iso}, **fence("linked_horse_ids")}
        meds_due = await db.tasks.count_documents({**med_q, "status": {"$nin": ["completed", "skipped", "cancelled"]}})
        # Doses refused or not given that were recorded today, whatever day they were scheduled (an evening dose may
        # be recorded after midnight); only medication counts (it counted every category's refusals and skips).
        missed_rows = await db.task_completions.find({
            "tenant_id": tenant_id, "barn_id": barn_id, "voided": {"$ne": True},
            "outcome": {"$in": ["refused", "skipped"]},
            "completed_at": {"$gte": today_start_iso, "$lt": today_end_iso},
        }, {"_id": 0, "task_id": 1}).to_list(5000)
        missed_ids = sorted({r["task_id"] for r in missed_rows if isinstance(r.get("task_id"), str)})
        meds_missed = await db.tasks.count_documents({
            "tenant_id": tenant_id, "barn_id": barn_id, "category": "medication", "id": {"$in": missed_ids},
            **fence("linked_horse_ids"),
        }) if missed_ids else 0

        pending_sr = await db.service_requests.count_documents({"barn_id": barn_id, "status": "pending", **fence("horse_id")})
        open_incidents = await db.incidents.count_documents({"barn_id": barn_id, "status": {"$ne": "closed"},
                                                             **fence("horse_id")})
        # Lessons today, on the barn's own day too (it matched the written date against the UTC date). A lesson's start
        # is stored as it was sent: a UTC instant from the Lessons form, the barn's wall time with or without its
        # offset from elsewhere. So its written date can be a day off the barn's: the read takes a few days either side
        # by the written date and each start's own barn-local day decides, as the staff list of a day's lessons
        # (GET /lessons?day=) does: this barn's, whatever status, leaving out a lesson on a fenced horse in any of its
        # horse fields, with that list's own clause (operations.lesson_horse_fence).
        # One read with that list (#1749): its window and its day check, routes/operations._day_window and
        # _on_local_day, so a start in ISO's basic form or with a space after it is counted here as it is listed
        # there. Every start in the window is read, as a stream and with no row cap: the count stopped at 5,000 rows.
        from routes import operations
        local_day = today_start.astimezone(zone).date()
        lessons_today = 0
        async for row in db.lessons.find({"barn_id": barn_id, **operations._day_window(local_day),
                                          **operations.lesson_horse_fence(fenced)},
                                         {"_id": 0, "start_time": 1}):
            if operations._on_local_day(row.get("start_time"), local_day, zone):
                lessons_today += 1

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

        wellness_list = await db.horses.find({"barn_id": barn_id, **fence("id")}, {"_id": 0, "wellness_score": 1}).to_list(1001)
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
            # FF-01-R006: the zone these figures are counted on, so the overview's badge tells its time on that clock.
            "timezone": str(zone.key),
            "visibility": visibility,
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

        planned = {"status": {"$ne": "cancelled"}}   # G-093, as the summary above
        feed = await db.tasks.find({
            "tenant_id": tenant_id, "barn_id": barn_id, "category": "feed", **planned,
            "scheduled_at": {"$gte": today_start.isoformat(), "$lt": today_end.isoformat()}, **tasks_fence,
        }, {"_id": 0}).sort("scheduled_at", 1).to_list(200)
        meds = await db.tasks.find({
            "tenant_id": tenant_id, "barn_id": barn_id, "category": "medication", **planned,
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
