"""routes/recurring_charges.py — Phase 9B: recurring billing.

A *recurring charge* is a per-owner (optionally per-horse) billing template. 9B-1
defines the data contract (create / list / get / update / deactivate). **9B-2**
adds a manual, idempotent materializer (`POST /admin/recurring-charges/run`) that
turns eligible charges into invoices on a monthly cadence using the **9A
line-item structure + server-computed totals**. No scheduler, no payment
processor.

Backend-only. Management is gated to {admin, barn_manager} via the additive
`recurring_charge:manage` capability. All reads/writes are barn-scoped
(stamp_barn / barn_filter) and owner/horse references are validated against the
caller's barn. Emits light, non-sensitive Phase 5 audit events (fail-open).
"""
from __future__ import annotations

from core import invoice_aging, invoice_documents

import asyncio
import calendar
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.finance_editor_commands import stamp_creation, proven_update, assert_source_record
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, FiniteFloat
from pymongo.errors import DuplicateKeyError

from core.tenancy import barn_filter, stamp_barn
from core.permissions import require, require_capability
from core import audit
from core import billing_access
from core import billing_responsibility as br
from core.minor_safety import (
    DECISION_ALLOW,
    MINOR_STATUS_ADULT,
    MINOR_STATUS_MINOR_13_TO_17,
    MINOR_STATUS_UNDER_13,
    MINOR_STATUS_UNKNOWN,
    STUDENT_PROFILE_COLLECTION,
    WORKFLOW_PAYMENT,
    audit_safe_guardian_minor_metadata,
    guardian_minor_public_error_detail,
    guardian_minor_workflow_gate,
    load_guardian_minor_authority_rows,
    load_verified_guardian_linked_students,
    minor_status_for_student,
    normalize_minor_status,
    student_workflow_scope,
)
from routes.billing import LineItem, _normalize_line, compute_money  # reuse 9A line-item shape + math
from core import invoice_service_periods
from routes.billing import next_invoice_number, notify_owner_barn_invoice, resolve_catalog_lines
from routes.billing import CATALOG_COLLECTION, catalog_view, money_text, notify_owner_billing


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


_VALID_CADENCE = {"monthly"}


class RecurringChargeIn(BaseModel):
    payer_assignment_id: Optional[str] = None
    payer_assignment_version: Optional[int] = None
    owner_id: str
    horse_id: Optional[str] = None
    rider_id: Optional[str] = None
    student_profile_id: Optional[str] = None
    billing_agreement_id: Optional[str] = None
    guardian_guard_scope_reference: Optional[str] = None
    guardian_state_token: Optional[str] = None
    billing_policy_version: Optional[str] = None
    description: str
    items: List[LineItem]
    discount: FiniteFloat = 0.0
    tax_rate: FiniteFloat = 0.0
    cadence: str = "monthly"
    day_of_month: int = 1
    start_date: str
    end_date: Optional[str] = None
    due_days: int = 14


class RecurringChargeUpdate(BaseModel):
    description: Optional[str] = None
    items: Optional[List[LineItem]] = None
    discount: Optional[FiniteFloat] = None
    tax_rate: Optional[FiniteFloat] = None
    cadence: Optional[str] = None
    day_of_month: Optional[int] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    due_days: Optional[int] = None
    active: Optional[bool] = None
    rider_id: Optional[str] = None
    student_profile_id: Optional[str] = None
    billing_agreement_id: Optional[str] = None
    guardian_guard_scope_reference: Optional[str] = None
    guardian_state_token: Optional[str] = None
    billing_policy_version: Optional[str] = None


class DeactivateIn(BaseModel):
    reason: Optional[str] = None


class BoardMoveIn(BaseModel):
    """A horse changes board level (stall, pasture, dry lot). Recorded on or
    after the day it happens, within the current month."""
    horse_id: str
    to_catalog_item_id: str
    effective_date: Optional[str] = None  # YYYY-MM-DD; defaults to today


def board_proration(old_cents: int, new_cents: int, effective: date, *, month_invoiced: bool) -> Dict[str, Any]:
    """Prorate the month of a board move once, as one adjustment line.

    The monthly invoice bills a whole month at one level. If this month was
    already invoiced at the old level, the owner owes (or is owed) the
    difference for the days from the move onward, and it rides next month's
    invoice. If this month is not invoiced yet it will be billed at the new
    level, so the difference for the days before the move rides this month's.
    """
    days = calendar.monthrange(effective.year, effective.month)[1]
    before = effective.day - 1
    remaining = days - before
    if month_invoiced:
        cents = int(round((new_cents - old_cents) * remaining / days))
        applies = "next"
    else:
        cents = int(round((old_cents - new_cents) * before / days))
        applies = "this"
    return {"days_in_month": days, "days_before": before, "days_from_move": remaining,
            "proration_cents": cents, "applies_to": applies}


def _next_period(period_key: str) -> str:
    year, month = int(period_key[:4]), int(period_key[5:7])
    return f"{year + (month == 12):04d}-{(month % 12) + 1:02d}"


class BillingSettingsIn(BaseModel):
    auto_generate_monthly: bool


logger = logging.getLogger(__name__)
_ZONE_NOTICE_SECONDS = 30

# Set by build_router so the daily loop in core/lifespan.py can run the same
# code as the button without a second copy of the run.
_AUTOMATION: Dict[str, Any] = {}


async def _tell_managers_no_zone(db, barn: Dict[str, Any]) -> None:
    """A barn on the automatic pass with no time zone hears it once. Its invoices can't show overdue status, even if a
    zone is set later, and this pass has no review step where the screen's warning would be read.

    The ids are stable, so a pass that stopped between the two writes can't tell anyone twice. A private workspace has
    no clock to set, so it isn't told to set one. Off unless ``TRAINING_FEATURES`` names ``zone_notice``: it messages real
    managers, which waits on the founder's OK. Off, nothing is written, so turning it on tells the barns that need it.
    """
    from core import training_features
    if not training_features.enabled(training_features.ZONE_NOTICE):
        return
    barn_id = barn.get("id")
    if (barn.get("billing_settings") or {}).get("zone_notice_at") or str(barn_id).startswith("acct_owner_"):
        return
    if (await invoice_aging.current_basis(db, barn_id)).get("status") != "unavailable":
        return
    from core import barn_members, in_app_notices  # call time: harnesses stub core modules
    from core.barn_scope import BARN_MANAGEMENT_ROLES
    managers = await barn_members.member_ids(db, barn_id, BARN_MANAGEMENT_ROLES)
    at = _iso(_now_utc())
    told = 0
    for user_id in managers:
        notice_id = f"barn-zone-missing-{barn_id}-{user_id}"
        written = await in_app_notices.update_one(db, {"_id": notice_id}, {"$setOnInsert": {
            "id": notice_id, "user_id": user_id, "barn_id": barn_id, "event_id": barn_id,
            "event_type": "barn.zone_missing_for_invoices", "category": "billing",
            "title": "Set your barn's time zone",
            "summary": "This barn has no time zone set, so invoices issued now won't show overdue status, even if one is set later.",
            "link": "/settings", "link_label": "Set the time zone", "task_id": None, "subject_horse_ids": [],
            "occurred_at": at, "read_at": None, "created_at": at}}, upsert=True)
        told += in_app_notices.outcome(written) != in_app_notices.HELD
    if told:  # a barn nobody could be told is tried again on the next pass
        await db.barns.update_one({"id": barn_id}, {"$set": {"billing_settings.zone_notice_at": at}})


async def run_daily_recurring_automation(db, *, today: Optional[date] = None) -> Dict[str, Any]:
    """Daily pass for barns that turned on automatic monthly invoices
    (FD-2026-10-02-41). Idempotent: the per-period dedupe that guards the
    button guards this too."""
    fn = _AUTOMATION.get("pass")
    if fn is None:
        return {"skipped": "router not built"}
    return await fn(today or _now_utc().date())


class MaterializeIn(BaseModel):
    # Optional explicit billing period; defaults to the current UTC month.
    period: Optional[str] = None  # YYYY-MM


def _parse_iso_date(value, field):
    # Strict YYYY-MM-DD only (date.fromisoformat accepts other ISO forms).
    if not isinstance(value, str) or not _ISO_DATE_RE.match(value):
        raise HTTPException(422, f"{field} must be an ISO date (YYYY-MM-DD)")
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        raise HTTPException(422, f"{field} must be an ISO date (YYYY-MM-DD)")


def _validate_date_window(start_date, end_date):
    """Tighten 9B-1 dates: ISO `YYYY-MM-DD`, and `end_date >= start_date`."""
    sd = _parse_iso_date(start_date, "start_date")
    if end_date is not None:
        ed = _parse_iso_date(end_date, "end_date")
        if ed < sd:
            raise HTTPException(422, "end_date must be on or after start_date")


def _current_period() -> str:
    now = _now_utc()
    return f"{now.year:04d}-{now.month:02d}"


def _parse_period(period_key):
    m = re.fullmatch(r"(\d{4})-(\d{2})", period_key or "")
    if not m:
        raise HTTPException(422, "period must be in YYYY-MM format")
    year, month = int(m.group(1)), int(m.group(2))
    if not (1 <= month <= 12):
        raise HTTPException(422, "period month must be 01-12")
    return year, month


def _safe_iso(value):
    """Strict YYYY-MM-DD parse → date, or None (for defensive materialization skips)."""
    if not isinstance(value, str) or not _ISO_DATE_RE.match(value):
        return None
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def _eligible_for_period(rc, year, month) -> bool:
    """A recurring charge is eligible for `year-month` iff it is active, monthly,
    has valid ISO dates, has started on/before the period, and has not ended
    before it. Anything else is skipped *defensively* (never fails the run)."""
    if not rc.get("active"):
        return False
    if rc.get("cadence") != "monthly":
        return False
    sd = _safe_iso(rc.get("start_date"))
    if sd is None:
        return False  # invalid/legacy start_date — skip defensively
    period_first = date(year, month, 1)
    if date(sd.year, sd.month, 1) > period_first:
        return False  # not yet started
    end_raw = rc.get("end_date")
    if end_raw is not None:
        ed = _safe_iso(end_raw)
        if ed is None:
            return False  # invalid/legacy end_date — skip defensively
        if date(ed.year, ed.month, 1) < period_first:
            return False  # already ended
    return True


def _validate_cadence(cadence):
    if cadence is not None and cadence not in _VALID_CADENCE:
        raise HTTPException(422, f"Unsupported cadence; only {sorted(_VALID_CADENCE)} supported")


def _validate_scalars(discount, tax_rate, day_of_month, due_days):
    if discount is not None and discount < 0:
        raise HTTPException(422, "Discount cannot be negative")
    if tax_rate is not None and tax_rate < 0:
        raise HTTPException(422, "Tax rate cannot be negative")
    if day_of_month is not None and not (1 <= day_of_month <= 28):
        raise HTTPException(422, "day_of_month must be between 1 and 28")
    if due_days is not None and due_days < 0:
        raise HTTPException(422, "due_days cannot be negative")


def _validate_items(items):
    """Normalize + validate template line items (rejects negatives / amount-less lines)."""
    if not items:
        raise HTTPException(422, "A recurring charge needs at least one line item")
    return [_normalize_line(li) for li in items]


def _template_total(items, discount, tax_rate):
    """Charge total after discount/tax using the same shared 9A money math.
    Non-sensitive scalar — safe for audit metadata."""
    _, _, _, _, total = compute_money(items, discount, tax_rate)
    return total


def build_router(*, db, get_current_user, clean, new_id) -> APIRouter:
    from core import trainer_billing_authority as tba
    async def require_facility_adapter(request: Request):
        if request.method in {'POST', 'PATCH', 'PUT'}:
            try:
                raw = await request.json()
            except ValueError:
                return
            if isinstance(raw, dict):
                tba.hold_program_invoice(raw)
                if str(raw.get('billing_agreement_id') or '').startswith('tba_'):
                    raise HTTPException(409, 'Trainer agreements require a separate recurring and payee adapter')
    router = APIRouter(
        tags=["billing"],
        dependencies=[
            Depends(require_facility_adapter),
            Depends(require_capability("recurring_charge:manage", get_current_user))
        ],
    )

    def _minor_status_from_age(age) -> str:
        try:
            years = int(age)
        except (TypeError, ValueError):
            return MINOR_STATUS_UNKNOWN
        if years < 13:
            return MINOR_STATUS_UNDER_13
        if years < 18:
            return MINOR_STATUS_MINOR_13_TO_17
        return MINOR_STATUS_ADULT

    async def _student_from_profile_id(user, student_profile_id):
        if not student_profile_id:
            return None
        return await db[STUDENT_PROFILE_COLLECTION].find_one(
            barn_filter(user, {"id": student_profile_id}),
            {"_id": 0},
        )

    async def _student_from_rider(user, rider: Optional[Dict[str, Any]]):
        if not rider:
            return None
        if rider.get("student_profile_id"):
            linked = await _student_from_profile_id(user, rider["student_profile_id"])
            if linked:
                return linked
            return {
                "id": rider["student_profile_id"],
                "barn_id": user.get("barn_id") or "primary",
                "minor_status": MINOR_STATUS_UNKNOWN,
            }
        minor_status = normalize_minor_status(rider.get("minor_status") or MINOR_STATUS_UNKNOWN)
        if minor_status == MINOR_STATUS_UNKNOWN and rider.get("age") is not None:
            minor_status = _minor_status_from_age(rider.get("age"))
        student = {
            "id": f"rider:{rider.get('id')}",
            "barn_id": rider.get("barn_id") or user.get("barn_id") or "primary",
            "birthdate": rider.get("birthdate"),
            "minor_status": minor_status,
        }
        student["minor_status"] = minor_status_for_student(student)
        return student

    async def _student_from_horse(user, horse_id):
        if not horse_id:
            return None
        horse = await db.horses.find_one(barn_filter(user, {"id": horse_id}), {"_id": 0})
        if not horse or not horse.get("rider_id"):
            return None
        rider = await db.riders.find_one(barn_filter(user, {"id": horse["rider_id"]}), {"_id": 0})
        return await _student_from_rider(user, rider)

    def _remember_student(students: list[Dict[str, Any]], seen: set[str], student: Optional[Dict[str, Any]]) -> None:
        if not student:
            return
        student_id = str(student.get("id") or "").strip()
        if student_id and student_id not in seen:
            students.append(student)
            seen.add(student_id)

    async def _students_for_payment_subjects(user, doc: dict) -> list[Dict[str, Any]]:
        students: list[Dict[str, Any]] = []
        seen: set[str] = set()
        _remember_student(students, seen, await _student_from_profile_id(user, doc.get("student_profile_id")))
        if doc.get("rider_id"):
            rider = await db.riders.find_one(barn_filter(user, {"id": doc["rider_id"]}), {"_id": 0})
            _remember_student(students, seen, await _student_from_rider(user, rider))
        _remember_student(students, seen, await _student_from_horse(user, doc.get("horse_id")))
        barn_id = user.get("barn_id") or doc.get("barn_id") or "primary"
        owner_id = str(doc.get("owner_id") or "").strip()
        if owner_id:
            owner = await db.users.find_one(barn_filter(user, {"id": owner_id}), {"_id": 0})
            _remember_student(students, seen, await _student_from_rider(user, owner if owner and owner.get("student_profile_id") else None))
            guardian_links = await load_verified_guardian_linked_students(
                db,
                barn_id=barn_id,
                guardian_user_id=owner_id,
            )
            for linked in guardian_links:
                _remember_student(students, seen, linked.get("student"))
        return students

    def _payment_scope_reference(students: list[Dict[str, Any]], doc: dict) -> str:
        explicit = str(doc.get("guardian_guard_scope_reference") or "").strip()
        if explicit:
            return explicit
        agreement = str(doc.get("billing_agreement_id") or "").strip()
        if agreement:
            return f"billing_agreement:{agreement}"
        guarded = [student for student in students if minor_status_for_student(student) != MINOR_STATUS_ADULT]
        if len(guarded) == 1:
            scoped = student_workflow_scope(guarded[0].get("id"), WORKFLOW_PAYMENT)
            if scoped:
                return scoped
        return f"recurring_charge:{doc['id']}"

    async def _payment_gate(*, user, request: Request, doc: dict, action: str, raise_on_block: bool) -> Optional[Dict[str, Any]]:
        students = await _students_for_payment_subjects(user, doc)
        if not students:
            return {"decision": DECISION_ALLOW, "minor_involved": False}
        barn_id = user.get("barn_id") or doc.get("barn_id") or "primary"
        scope_reference = _payment_scope_reference(students, doc)
        if all(minor_status_for_student(student) == MINOR_STATUS_ADULT for student in students):
            links, consents = [], []
        else:
            links, consents = await load_guardian_minor_authority_rows(
                db,
                barn_id=barn_id,
                student_profile_ids=[student.get("id") for student in students],
                workflow=WORKFLOW_PAYMENT,
            )
        gate = guardian_minor_workflow_gate(
            workflow=WORKFLOW_PAYMENT,
            students=students,
            guardian_links=links,
            workflow_consents=consents,
            barn_id=barn_id,
            scope_reference=scope_reference,
            policy_version=doc.get("guardian_guard_policy_version") or "billing-payment-v1",
            expected_state_token=doc.get("guardian_guard_state_token"),
            action=action,
        )
        if gate["decision"] == DECISION_ALLOW:
            doc["guardian_guard_scope_reference"] = scope_reference
            doc["guardian_guard_state_token"] = gate.get("state_token")
            return gate
        await audit.record(
            action="recurring_charge.guardian_minor_payment_blocked",
            user=user,
            request=request,
            resource_type="recurring_charge",
            resource_id=doc.get("id"),
            outcome="denied",
            status_code=403,
            metadata=audit_safe_guardian_minor_metadata(gate),
            _db=db,
        )
        if raise_on_block:
            raise HTTPException(status_code=403, detail=guardian_minor_public_error_detail(gate))
        return None

    async def _validate_refs(user, owner_id, horse_id):
        try:
            owner = await br.require_adult(db, user, owner_id)
        except HTTPException:
            raise HTTPException(404, "Payer not found in this facility") from None
        if owner.get("role") not in billing_access.PAYER_ROLES:
            raise HTTPException(404, "Payer not found in this facility")
        if horse_id:
            # Bind the horse to the selected owner — a same-barn horse owned by a
            # different owner must be rejected (generic 404, no existence leak).
            horse = await db.horses.find_one(
                barn_filter(user, {"id": horse_id, "owner_id": owner_id}), {"_id": 0, "id": 1}
            )
            if not horse:
                raise HTTPException(404, "Horse not found in this barn")

    @router.post("/recurring-charges")
    async def create_recurring_charge(body: RecurringChargeIn, request: Request, user=Depends(get_current_user)):
        require(user, "recurring_charge:manage")
        _validate_cadence(body.cadence)
        _validate_scalars(body.discount, body.tax_rate, body.day_of_month, body.due_days)
        _validate_date_window(body.start_date, body.end_date)
        items = _validate_items(body.items)
        if body.payer_assignment_id:
            br.require_issuer(user)
            await br.resolve_assignment(db, user, body.model_dump(), service_date=body.start_date)
        else:
            if body.payer_assignment_version is not None:
                raise HTTPException(409, "Billing responsibility is incomplete")
            await _validate_refs(user, body.owner_id, body.horse_id)
        rc_id = new_id()
        now = _iso(_now_utc())
        doc = {
            "id": rc_id,
            "owner_id": body.owner_id,
            "payer_assignment_id": body.payer_assignment_id,
            "payer_assignment_version": body.payer_assignment_version,
            "horse_id": body.horse_id,
            "rider_id": body.rider_id,
            "student_profile_id": body.student_profile_id,
            "billing_agreement_id": body.billing_agreement_id,
            "description": body.description,
            "items": items,
            "discount": float(body.discount),
            "tax_rate": float(body.tax_rate),
            "cadence": body.cadence,
            "day_of_month": body.day_of_month,
            "start_date": body.start_date,
            "end_date": body.end_date,
            "due_days": body.due_days,
            "active": True,
            "last_run_period": None,  # set by 9B-2 materializer
            "created_by": user["id"],
            "created_at": now,
            "updated_at": now,
            "guardian_guard_scope_reference": body.guardian_guard_scope_reference,
            "guardian_guard_state_token": body.guardian_state_token,
            "guardian_guard_policy_version": body.billing_policy_version or "billing-payment-v1",
        }
        stamp_barn(user, doc)
        await _payment_gate(user=user, request=request, doc=doc, action="recurring_charge.create", raise_on_block=True)
        board_claim = None
        if body.horse_id:
            board_catalog = await db[CATALOG_COLLECTION].find(barn_filter(user, {"category": "board"}), {"_id": 0, "id": 1}).to_list(length=501)
            if len(board_catalog) > 500: raise HTTPException(409, "Review the board catalogue before creating this charge")
            board_ids = {item['id'] for item in board_catalog}
            if any(item.get('catalog_item_id') in board_ids for item in items):
                board_claim = getattr(request.state, "editor_request_id", None) or rc_id
                horse = await db.horses.find_one(barn_filter(user, {"id": body.horse_id}), {"_id": 0})
                if not horse or horse.get("board_move_command"): raise HTTPException(409, "This horse's board change needs confirmation first")
                changed = await db.horses.update_one(barn_filter(user, {"id": body.horse_id, "board_move_command": horse.get("board_move_command"), "owner_id": horse.get("owner_id")}), {"$set": {"board_move_command": {"id": board_claim, "actor_id": user['id'], "kind": "create_charge", "recurring_charge_id": rc_id}}})
                if changed.matched_count != 1: raise HTTPException(409, "The horse's board details changed")
                others = await db.recurring_charges.find(barn_filter(user, {"horse_id": body.horse_id, "active": True}), {"_id": 0, "items": 1}).to_list(length=201)
                if len(others)>200 or any(item.get('catalog_item_id') in board_ids for existing in others for item in existing.get('items', [])):
                    await db.horses.update_one(barn_filter(user, {"id": body.horse_id, "board_move_command.id": board_claim}), {"$set": {"board_move_command": None}})
                    raise HTTPException(409, "This horse already has a board charge; use Move board level to change it")
        await db.recurring_charges.insert_one(stamp_creation(doc))
        if board_claim:
            await db.horses.update_one(barn_filter(user, {"id": body.horse_id, "board_move_command.id": board_claim}), {"$set": {"board_move_command": None}})
        await audit.record(
            action="recurring_charge.created", user=user, request=request,
            resource_type="recurring_charge", resource_id=doc["id"],
            metadata={"cadence": doc["cadence"], "amount": _template_total(items, body.discount, body.tax_rate)},
        )
        return clean(doc)

    @router.get("/recurring-charges")
    async def list_recurring_charges(
        active: Optional[bool] = None, owner_id: Optional[str] = None, user=Depends(get_current_user)
    ):
        require(user, "recurring_charge:manage")
        extra = {}
        if active is not None:
            extra["active"] = active
        if owner_id:
            extra["owner_id"] = owner_id
        cur = db.recurring_charges.find(barn_filter(user, extra), {"_id": 0}).sort("created_at", 1)
        return [doc async for doc in cur]

    @router.get("/recurring-charges/{rc_id}")
    async def get_recurring_charge(rc_id: str, user=Depends(get_current_user)):
        require(user, "recurring_charge:manage")
        doc = await db.recurring_charges.find_one(barn_filter(user, {"id": rc_id}), {"_id": 0})
        if not doc:
            raise HTTPException(404, "Recurring charge not found")
        return doc

    @router.patch("/recurring-charges/{rc_id}")
    async def update_recurring_charge(
        rc_id: str, body: RecurringChargeUpdate, request: Request, user=Depends(get_current_user)
    ):
        require(user, "recurring_charge:manage")
        scope = barn_filter(user, {"id": rc_id})
        existing = await db.recurring_charges.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Recurring charge not found")

        fields = body.model_dump(exclude_unset=True)
        if not fields:
            raise HTTPException(422, "No fields to update")
        _validate_cadence(fields.get("cadence"))
        _validate_scalars(
            fields.get("discount"), fields.get("tax_rate"),
            fields.get("day_of_month"), fields.get("due_days"),
        )
        if "start_date" in fields or "end_date" in fields:
            eff_start = fields.get("start_date", existing.get("start_date"))
            eff_end = fields.get("end_date", existing.get("end_date"))
            _validate_date_window(eff_start, eff_end)
        updates = dict(fields)
        if "items" in fields:
            updates["items"] = _validate_items(body.items)
        updates["updated_at"] = _iso(_now_utc())
        guarded_doc = {**existing, **updates}
        await br.resolve_assignment(db, user, guarded_doc, service_date=guarded_doc.get("start_date"))
        await _payment_gate(
            user=user,
            request=request,
            doc=guarded_doc,
            action="recurring_charge.update",
            raise_on_block=True,
        )
        for key in ("guardian_guard_scope_reference", "guardian_guard_state_token"):
            if key in guarded_doc:
                updates[key] = guarded_doc[key]
        changed = await db.recurring_charges.update_one({**scope, **{key: existing[key] if key in existing else {"$exists": False} for key in ("items", "active", "updated_at", "pending_adjustments", "last_run_period", "owner_id", "payer_change_revision")}}, {"$set": updates})
        if changed.matched_count != 1: raise HTTPException(409, "This recurring charge changed; review it before editing")
        await audit.record(
            action="recurring_charge.updated", user=user, request=request,
            resource_type="recurring_charge", resource_id=rc_id,
            metadata={"updated_fields": sorted(fields.keys())},  # keys only, no values
        )
        return await db.recurring_charges.find_one(scope, {"_id": 0})

    @router.post("/recurring-charges/{rc_id}/deactivate")
    async def deactivate_recurring_charge(
        rc_id: str, body: DeactivateIn, request: Request, user=Depends(get_current_user)
    ):
        require(user, "recurring_charge:manage")
        scope = barn_filter(user, {"id": rc_id})
        existing = await db.recurring_charges.find_one(scope, {"_id": 0})
        if not existing:
            raise HTTPException(404, "Recurring charge not found")
        from core.finance_editor_commands import assert_source_record
        assert_source_record("recurring_charges", existing)
        changed = await db.recurring_charges.update_one(
            {**scope, **{key: existing[key] if key in existing else {"$exists": False} for key in ("active", "updated_at", "amount", "owner_id", "horse_id")}}, proven_update({"$set": {"active": False, "updated_at": _iso(_now_utc())}})
        )
        if changed.matched_count != 1: raise HTTPException(409, "This recurring charge changed; review it before ending it")
        await audit.record(
            action="recurring_charge.deactivated", user=user, request=request,
            resource_type="recurring_charge", resource_id=rc_id,
            metadata={"reason_provided": bool(body.reason)},  # no free-text reason stored in audit
        )
        return await db.recurring_charges.find_one(scope, {"_id": 0})

    # ---- board level moves (Flight Plan G1, approved 27 Sep 2026) ----
    async def _board_move_plan(user, body: BoardMoveIn) -> Dict[str, Any]:
        require(user, "recurring_charge:manage")
        horse = await db.horses.find_one(barn_filter(user, {"id": body.horse_id}), {"_id": 0})
        if not horse:
            raise HTTPException(404, "Horse not found in this barn")
        owner_id = horse.get("owner_id")
        if not owner_id:
            raise HTTPException(409, "This horse has no owner on file to bill")
        catalog = [catalog_view(r) for r in await db[CATALOG_COLLECTION].find(barn_filter(user, {}), {"_id": 0}).to_list(length=500)]
        board_items = {c["id"]: c for c in catalog if c["category"] == "board"}
        new_item = board_items.get(body.to_catalog_item_id)
        if not new_item or not new_item["active"]:
            raise HTTPException(422, "Choose an active board level from the catalogue")
        today = _now_utc().date()
        effective = _parse_iso_date(body.effective_date, "effective_date") if body.effective_date else today
        if effective > today:
            raise HTTPException(422, "Record the move on or after the day it happens")
        if (effective.year, effective.month) != (today.year, today.month):
            raise HTTPException(422, "A board move is recorded within the month it happens")
        charge = None
        old_item = None
        charges = await db.recurring_charges.find(barn_filter(user, {"horse_id": body.horse_id}), {"_id": 0}).to_list(length=200)
        for rc in charges:
            if not rc.get("active"):
                continue
            line = next((li for li in rc.get("items") or [] if li.get("catalog_item_id") in board_items), None)
            if line:
                charge, old_item = rc, board_items[line["catalog_item_id"]]
                break
        matching = [rc for rc in charges if rc.get("active") and any(li.get("catalog_item_id") in board_items for li in rc.get("items") or [])]
        if len(matching) > 1:
            raise HTTPException(409, "Multiple active board charges need billing responsibility review before this move")
        if charge and charge.get("payer_assignment_id"):
            await br.resolve_assignment(db, user, charge, service_date=effective.isoformat())
            owner_id = charge["owner_id"]
        if old_item and old_item["id"] == new_item["id"]:
            raise HTTPException(409, f"This horse is already on {new_item['description']}")
        period_key = f"{today.year:04d}-{today.month:02d}"
        invoiced = False
        if charge:
            invoiced = bool(await db.invoices.find_one(
                barn_filter(user, {"recurring_charge_id": charge["id"], "period_key": period_key, "source": "recurring"}),
                {"_id": 0, "id": 1}))
        old_cents = int(round(float(old_item["unit_amount"]) * 100)) if old_item else 0
        new_cents = int(round(float(new_item["unit_amount"]) * 100))
        pro = board_proration(old_cents, new_cents, effective, month_invoiced=invoiced)
        for_period = _next_period(period_key) if pro["applies_to"] == "next" else period_key
        cents = pro["proration_cents"]
        from_name = old_item["description"] if old_item else None
        when = effective.strftime("%-d %b")
        change = f"{horse.get('name') or 'Your horse'} moved {'from ' + from_name + ' ' if from_name else ''}to {new_item['description']} from {when}."
        if cents == 0:
            money_line = "No proration is due for this month."
        else:
            kind = "charge" if cents > 0 else "credit"
            money_line = (f"A proration {kind} of {money_text(abs(cents) / 100)} will appear on "
                          f"{'next' if pro['applies_to'] == 'next' else 'this'} month's invoice.")
        return {
            "horse": horse, "owner_id": owner_id, "charge": charge, "old_item": old_item, "new_item": new_item,
            "effective": effective, "period_key": period_key, "for_period": for_period, "month_invoiced": invoiced,
            "proration": pro, "message": f"{change} {money_line}",
        }

    def _board_move_view(plan: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "horse_id": plan["horse"]["id"], "horse_name": plan["horse"].get("name"), "owner_id": plan["owner_id"],
            "from": ({"id": plan["old_item"]["id"], "description": plan["old_item"]["description"],
                      "unit_amount": plan["old_item"]["unit_amount"]} if plan["old_item"] else None),
            "to": {"id": plan["new_item"]["id"], "description": plan["new_item"]["description"],
                   "unit_amount": plan["new_item"]["unit_amount"]},
            "effective_date": plan["effective"].isoformat(), "month_invoiced": plan["month_invoiced"],
            "for_period": plan["for_period"], **plan["proration"], "message": plan["message"],
        }

    @router.post("/billing/board-moves/preview")
    async def preview_board_move(body: BoardMoveIn, user=Depends(get_current_user)):
        """What a move would change and the single proration line it creates;
        writes nothing."""
        return _board_move_view(await _board_move_plan(user, body))

    @router.post("/billing/board-moves")
    async def record_board_move(body: BoardMoveIn, request: Request, user=Depends(get_current_user)):
        """Record the move: the horse's monthly charge now bills the new board
        level, the month is prorated once as one adjustment line, the owner is
        told what changed and from when."""
        plan = await _board_move_plan(user, body)
        from core.finance_editor_commands import assert_source_record
        assert_source_record("horses", plan["horse"])
        if plan["charge"]: assert_source_record("recurring_charges", plan["charge"])
        if plan["horse"].get("board_move_command"):
            raise HTTPException(409, "A previous board move needs confirmation before another move")
        move_id = getattr(request.state, "editor_request_id", None) or new_id()
        horse_source = plan["horse"]
        if not plan["charge"]: await _validate_refs(user, plan["owner_id"], horse_source["id"])
        guarded = dict(plan["charge"] or {"id": move_id, "owner_id": plan["owner_id"], "horse_id": horse_source["id"]})
        await _payment_gate(user=user, request=request, doc=guarded, action="recurring_charge.board_move", raise_on_block=True)
        charge_id = plan["charge"]["id"] if plan["charge"] else "board-" + move_id
        intent = {"id": move_id, "barn_id": user.get("barn_id") or "primary", "horse_id": horse_source["id"], "owner_id": plan["owner_id"], "recurring_charge_id": charge_id,
            "from_item_id": plan["old_item"]["id"] if plan["old_item"] else None, "to_item_id": plan["new_item"]["id"], "effective_date": plan["effective"].isoformat(),
            "proration_cents": plan["proration"]["proration_cents"], "for_period": plan["for_period"], "month_invoiced": plan["month_invoiced"], "recorded_by": user["id"], "recorded_at": _iso(_now_utc())}
        claim_scope = barn_filter(user, {"id": horse_source["id"], **{key: horse_source[key] if key in horse_source else {"$exists": False} for key in ("owner_id", "board_item_id", "board_level", "board_since", "board_move_command")}})
        claimed = await db.horses.update_one(claim_scope, {"$set": {"board_move_command": {"id": move_id, "actor_id": user["id"], "state": "pending", "intent": intent}}})
        if claimed.matched_count != 1: raise HTTPException(409, "The horse's board details changed; review the current record")
        now = _iso(_now_utc())
        new_item, horse, cents = plan["new_item"], plan["horse"], plan["proration"]["proration_cents"]
        new_line = {"description": new_item["description"], "quantity": 1, "unit_amount": float(new_item["unit_amount"]),
                    "amount": float(new_item["unit_amount"]), "catalog_item_id": new_item["id"]}
        adjustment = None
        if cents != 0:
            from_name = plan["old_item"]["description"] if plan["old_item"] else "no board"
            adjustment = {"id": move_id, "amount": round(cents / 100.0, 2), "for_period": plan["for_period"],
                          "description": f"Board change proration: {from_name} to {new_item['description']} from {plan['effective'].strftime('%-d %b')}",
                          "created_at": now}
        charge = plan["charge"]
        if charge:
            board_ids = {plan["old_item"]["id"]}
            items = [new_line if li.get("catalog_item_id") in board_ids else li for li in charge.get("items") or []]
            update = {"items": items, "updated_at": now}
            if adjustment:
                update["pending_adjustments"] = (charge.get("pending_adjustments") or []) + [adjustment]
            charge_scope = barn_filter(user, {"id": charge["id"], **{key: charge[key] if key in charge else {"$exists": False} for key in ("items", "active", "updated_at", "pending_adjustments", "last_run_period", "payer_assignment_id", "payer_assignment_version", "owner_id", "payer_change_revision")}})
            changed = await db.recurring_charges.update_one(charge_scope, {"$set": {**update, "last_board_move_id": move_id}})
            if changed.matched_count != 1:
                await db.horses.update_one(barn_filter(user, {"id": horse["id"], "board_move_command.id": move_id}), {"$set": {"board_move_command": None}})
                raise HTTPException(409, "The recurring charge changed; review it before recording this move")
            charge_id = charge["id"]
        else:
            await _validate_refs(user, plan["owner_id"], horse["id"])
            doc = {
                "id": charge_id, "owner_id": plan["owner_id"], "horse_id": horse["id"], "rider_id": None,
                "student_profile_id": None, "billing_agreement_id": None,
                "description": f"Board, {horse.get('name') or 'horse'}", "items": [new_line],
                "discount": 0.0, "tax_rate": 0.0, "cadence": "monthly", "day_of_month": 1,
                "start_date": plan["effective"].isoformat(), "end_date": None, "due_days": 7, "active": True,
                "last_run_period": None, "created_by": user["id"], "created_at": now, "updated_at": now,
                "pending_adjustments": [adjustment] if adjustment else [], "last_board_move_id": move_id,
                "guardian_guard_scope_reference": None, "guardian_guard_state_token": None,
                "guardian_guard_policy_version": "billing-payment-v1",
            }
            stamp_barn(user, doc)
            await _payment_gate(user=user, request=request, doc=doc, action="recurring_charge.create", raise_on_block=True)
            await db.recurring_charges.insert_one(doc)
        changed_horse = await db.horses.update_one(barn_filter(user, {"id": horse["id"], "board_move_command.id": move_id}), {"$set": {
            "board_item_id": new_item["id"], "board_level": new_item["description"],
            "board_since": plan["effective"].isoformat()}})
        if changed_horse.matched_count != 1: raise HTTPException(409, "The board change needs receipt reconciliation before another move")
        move = {
            "id": move_id, "horse_id": horse["id"], "owner_id": plan["owner_id"], "recurring_charge_id": charge_id,
            "from_item_id": plan["old_item"]["id"] if plan["old_item"] else None, "to_item_id": new_item["id"],
            "effective_date": plan["effective"].isoformat(), "proration_cents": cents,
            "for_period": plan["for_period"] if cents else None, "month_invoiced": plan["month_invoiced"],
            "recorded_by": user["id"], "recorded_at": now,
        }
        stamp_barn(user, move)
        await db.board_moves.insert_one(dict(move))
        delivery = await notify_owner_billing(
            db, owner_id=plan["owner_id"], title=f"Board change for {horse.get('name') or 'your horse'}",
            summary=plan["message"], event_type="barn_board.moved", event_id=move_id, horse_id=horse["id"],
            actor=user, new_id=new_id, source_kind="board_move")
        await audit.record(
            action="horse.board_moved", user=user, request=request, resource_type="horse", resource_id=horse["id"],
            metadata={"from_item_id": move["from_item_id"], "to_item_id": new_item["id"],
                      "effective_date": move["effective_date"], "proration_cents": cents,
                      "for_period": move["for_period"], "recurring_charge_id": charge_id},
        )
        finished = await db.horses.update_one(barn_filter(user, {"id": horse["id"], "board_move_command.id": move_id}), proven_update({"$set": {"board_move_command": None}}))
        if finished.matched_count != 1: raise HTTPException(409, "Check the saved board move before another action")
        return {**_board_move_view(plan), "id": move_id, "recurring_charge_id": charge_id, "delivery": delivery}

    @router.post("/admin/recurring-charges/run")
    async def run_materializer(body: MaterializeIn, request: Request, user=Depends(get_current_user)):
        """Phase 9B-2 — manual, idempotent materializer (no scheduler).

        Scans every recurring charge in the caller's barn and, for the target
        month, generates a 9A-structured invoice for each *eligible* charge that
        does not already have one for that period. Everything else (inactive,
        non-monthly, not-yet-started, ended, invalid legacy dates, or already
        generated) is skipped defensively and counted in `skipped_count` —
        never a run failure.
        """
        require(user, "recurring_charge:manage")
        return await _materialize(user, request, body.period or _current_period())

    async def _materialize(user, request, period_key: str, *, due_by_day: Optional[int] = None):
        """The run itself, shared by the button and the automatic daily pass
        (FD-2026-10-02-41). `due_by_day` limits the pass to charges whose
        bill day has arrived; the button generates the whole month."""
        year, month = _parse_period(period_key)
        # Freeze the configured facility basis for each first issuance. This
        # does not activate a schedule or claim a new human review.
        issuance_basis = await invoice_aging.current_basis(db, user.get("barn_id") or "primary")

        generated = 0
        skipped = 0
        generated_invoice_ids = []
        held = []
        cur = db.recurring_charges.find(barn_filter(user, {}), {"_id": 0})
        async for rc in cur:
            if rc.get("horse_id") and await db.horses.find_one(barn_filter(user, {"id": rc["horse_id"], "board_move_command": {"$ne": None}}), {"_id": 0, "id": 1}):
                held.append({"recurring_charge_id": rc["id"], "reason": "board_move_confirmation_pending"})
                skipped += 1
                continue
            if tba.program_bound(rc) or str(rc.get('billing_agreement_id') or '').startswith('tba_'):
                skipped += 1
                held.append({'recurring_charge_id': rc['id'], 'reason': 'trainer_payee_adapter_required'})
                continue
            if not _eligible_for_period(rc, year, month):
                skipped += 1
                continue
            if due_by_day is not None and int(rc.get("day_of_month") or 1) > due_by_day:
                skipped += 1  # not this charge's bill day yet
                continue
            from core.billing_payer_changes import period_binding, revision_filter
            source_rc = rc
            rc = period_binding(rc, period_key)
            if rc.get("payer_assignment_id"):
                try:
                    issue_day = date(year, month, min(int(rc.get("day_of_month") or 1), calendar.monthrange(year, month)[1])).isoformat()
                    await br.resolve_assignment(db, user, rc, service_date=issue_day)
                except HTTPException:
                    skipped += 1
                    held.append({"recurring_charge_id": rc["id"], "reason": "responsibility_changed"})
                    continue
            else:
                try:
                    await _validate_refs(user, rc.get("owner_id"), rc.get("horse_id"))
                except HTTPException:
                    skipped += 1
                    held.append({"recurring_charge_id": rc["id"], "reason": "payer_or_subject_unavailable"})
                    continue
            gate = await _payment_gate(
                user=user,
                request=request,
                doc=rc,
                action="recurring_charge.materialize",
                raise_on_block=False,
            )
            if not gate:
                skipped += 1
                continue
            # Dedup: one invoice per (barn, recurring_charge, period). Skip — never update.
            existing_inv = await db.invoices.find_one(
                barn_filter(user, {
                    "recurring_charge_id": rc["id"], "period_key": period_key, "source": "recurring",
                }),
                {"_id": 0, "id": 1},
            )
            if existing_inv:
                skipped += 1
                continue

            # Validate legacy dates before catalogue resolution reconstructs
            # LineItem. Hold only this charge; other resolver failures retain
            # their existing behavior and no period has been claimed yet.
            try:
                invoice_service_periods.line_periods({"items": rc.get("items") or []})
            except (ValueError, TypeError, AttributeError):
                skipped += 1
                held.append({"recurring_charge_id": rc["id"], "reason": "service_dates_need_review"})
                continue
            # Barn service catalogue (27 Sep 2026): a line that references a
            # catalogue item is billed at the item's current name and price.
            items = await resolve_catalog_lines(db, user, rc.get("items") or [])
            # Board-move proration (27 Sep 2026): each pending adjustment due by
            # this period rides the invoice as one line, as long as the total
            # stays at or above zero; anything left waits for the next month.
            applied_adjustments = []
            for adj in rc.get("pending_adjustments") or []:
                if (adj.get("for_period") or "") > period_key:
                    continue
                trial = items + [{"description": adj.get("description"), "quantity": 1,
                                  "unit_amount": adj.get("amount"), "amount": adj.get("amount"),
                                  "adjustment_id": adj.get("id")}]
                if compute_money(trial, rc.get("discount"), rc.get("tax_rate"))[4] < 0:
                    continue
                items = trial
                applied_adjustments.append(adj)
            # Check the assembled lines as well; resolution and adjustments
            # must not introduce invalid coverage into a newly issued invoice.
            try:
                invoice_service_periods.line_periods({"items": items})
            except (ValueError, TypeError, AttributeError):
                skipped += 1
                held.append({"recurring_charge_id": rc["id"], "reason": "service_dates_need_review"})
                continue
            subtotal, disc, rate, tax_amount, total = compute_money(
                items, rc.get("discount"), rc.get("tax_rate")
            )
            issue = date(year, month, int(rc.get("day_of_month") or 1))
            due = issue + timedelta(days=int(rc.get("due_days") or 0))
            doc = {
                "id": new_id(),
                "invoice_number": await next_invoice_number(db, user.get("barn_id") or "primary"),
                "issue_date": issue.isoformat(),
                "sent_at": _iso(_now_utc()),
                "viewed_at": None,
                "owner_id": rc["owner_id"],
                "payer_assignment_id": rc.get("payer_assignment_id"),
                "payer_assignment_version": rc.get("payer_assignment_version"),
                "horse_id": rc.get("horse_id"),
                "rider_id": rc.get("rider_id"),
                "student_profile_id": rc.get("student_profile_id"),
                "billing_agreement_id": rc.get("billing_agreement_id"),
                "items": items,
                "subtotal": subtotal,
                "discount": disc,
                "tax_rate": rate,
                "tax_amount": tax_amount,
                "total": total,
                "due_date": due.isoformat(),
                "status": "open",
                "notes": rc.get("description"),
                "recurring_charge_id": rc["id"],
                "period_key": period_key,
                "source": "recurring",
                "aging_basis": invoice_aging.materializer_snapshot(issuance_basis, actor_id=user["id"], now=_now_utc()),
                "created_at": _iso(_now_utc()),
                "guardian_guard_scope_reference": rc.get("guardian_guard_scope_reference") or f"recurring_charge:{rc['id']}",
                "guardian_guard_policy_version": rc.get("guardian_guard_policy_version") or "billing-payment-v1",
                "guardian_guard_state_token": gate.get("state_token"),
            }
            stamp_barn(user, doc)
            try:
                await br.resolve_assignment(db, user, doc, service_date=doc["issue_date"])
            except HTTPException:
                skipped += 1
                held.append({"recurring_charge_id": rc["id"], "reason": "responsibility_changed"})
                continue
            # Claim this exact period before issuance. A payer preview/apply
            # uses the same record and revision fence. Unknown post-claim
            # outcomes remain held for reconciliation, never auto-reissued.
            claim = await db.recurring_charges.update_one(
                barn_filter(user, {"id": rc["id"], **revision_filter(source_rc),
                                   **{key: source_rc[key] if key in source_rc else {"$exists": False} for key in ("items", "active", "updated_at", "pending_adjustments", "last_run_period")},
                                   f"payer_period_locks.{period_key}": {"$exists": False}}),
                {"$set": {f"payer_period_locks.{period_key}": {"invoice_id": doc["id"], "claimed_at": _iso(_now_utc())}}})
            if claim.matched_count != 1:
                skipped += 1
                held.append({"recurring_charge_id": rc["id"], "reason": "period_changed_or_billing_outcome_requires_review"})
                continue
            doc[invoice_documents.REFERENCE] = await invoice_documents.freeze(
                db, doc, actor_id=user["id"], command_id=f"recurring:{rc['id']}:{period_key}")
            from core import financial_evidence as evidence
            from core.billing_projection import cents
            doc['creation_evidence'] = evidence.envelope(doc, action='invoice.recurring_created', operation_id=f"recurring:{rc['id']}:{period_key}", user=user,
                amount_cents=cents(total), effective_at=doc['created_at'], state='completed')
            try:
                await db.invoices.insert_one(doc)
            except DuplicateKeyError:
                # Lost a race against a concurrent run — treat as skipped.
                skipped += 1
                continue
            # Advance last_run_period monotonically — an older backfill run
            # (e.g. "2026-08" after "2026-10") must never regress it. Period keys
            # are zero-padded YYYY-MM, so lexical max == chronological max.
            new_last = max(rc.get("last_run_period") or "", period_key)
            rc_update = {"last_run_period": new_last}
            if applied_adjustments:
                applied_ids = {a.get("id") for a in applied_adjustments}
                rc_update["pending_adjustments"] = [a for a in (rc.get("pending_adjustments") or []) if a.get("id") not in applied_ids]
                rc_update["applied_adjustments"] = (rc.get("applied_adjustments") or []) + [
                    {**a, "invoice_id": doc["id"], "applied_period": period_key} for a in applied_adjustments]
            for key in ("guardian_guard_scope_reference", "guardian_guard_state_token"):
                if rc.get(key):
                    rc_update[key] = rc[key]
            await db.recurring_charges.update_one(
                barn_filter(user, {"id": rc["id"]}),
                {"$set": rc_update},
            )
            generated += 1
            generated_invoice_ids.append(doc["id"])
            # The owner is told, as on a hand-sent invoice (inbox, then email
            # through the minor-safety chokepoint). Mail never fails the run.
            try:
                await notify_owner_barn_invoice(db, doc, actor=user, new_id=new_id)
            except Exception:
                pass

        await audit.record(
            action="recurring_charges.materialized", user=user, request=request,
            resource_type="billing_run", resource_id=period_key,
            metadata={"month": period_key, "generated_count": generated, "skipped_count": skipped},
        )
        return {
            "period": period_key,
            "generated_count": generated,
            "skipped_count": skipped,
            "generated_invoice_ids": generated_invoice_ids,
            "held_count": len(held),
            "held": held,
        }

    # ---- automatic monthly generation, an option the barn turns on (FD-2026-10-02-41) ----
    def _settings_view(barn: Dict[str, Any]) -> Dict[str, Any]:
        settings = (barn or {}).get("billing_settings") or {}
        return {"auto_generate_monthly": bool(settings.get("auto_generate_monthly")),
                "last_auto_run": settings.get("last_auto_run"),
                "updated_at": settings.get("updated_at")}

    async def _zone_missing(user) -> bool:
        """Generated invoices fix their aging basis with no review step, so the screen that runs them says so first."""
        return (await invoice_aging.current_basis(db, user.get("barn_id") or "primary")).get("status") == "unavailable"

    @router.get("/billing/settings")
    async def get_billing_settings(user=Depends(get_current_user)):
        require(user, "recurring_charge:manage")
        barn = await db.barns.find_one({"id": user.get("barn_id") or "primary"}, {"_id": 0, "id": 1, "billing_settings": 1}) or {}
        return {**_settings_view(barn), "zone_missing": await _zone_missing(user)}

    @router.put("/billing/settings")
    async def put_billing_settings(body: BillingSettingsIn, request: Request, user=Depends(get_current_user)):
        """Off by default. When on, each monthly charge's invoice is generated,
        numbered, marked sent and notified on its bill day by the daily pass;
        the button keeps working either way."""
        require(user, "recurring_charge:manage")
        barn_id = user.get("barn_id") or "primary"
        barn = await db.barns.find_one({"id": barn_id}, {"_id": 0, "id": 1, "billing_settings": 1}) or {}
        from core.finance_editor_commands import assert_source_record
        assert_source_record("barns", barn)
        settings = {**(barn.get("billing_settings") or {}),
                    "auto_generate_monthly": bool(body.auto_generate_monthly),
                    "updated_at": _iso(_now_utc()), "updated_by": user.get("id")}
        if not barn:
            raise HTTPException(409, "Facility settings are unavailable; reload this facility before editing.")
        changed = await db.barns.update_one({"id": barn_id, "billing_settings": barn["billing_settings"] if "billing_settings" in barn else {"$exists": False}}, proven_update({"$set": {"billing_settings": settings}}))
        if changed.matched_count != 1:
            raise HTTPException(409, "Billing settings changed; review the current settings.")
        await audit.record(
            action="billing.settings.updated", user=user, request=request,
            resource_type="barn", resource_id=barn_id,
            metadata={"auto_generate_monthly": settings["auto_generate_monthly"]},
        )
        return _settings_view({"billing_settings": settings})

    async def _zone_notice(barn: Dict[str, Any]) -> None:
        """After the barn's invoices, so it can't hold them, and time-limited, so a stuck lookup costs the next barn seconds."""
        try:
            await asyncio.wait_for(_tell_managers_no_zone(db, barn), _ZONE_NOTICE_SECONDS)
        except Exception:
            logger.warning("monthly pass: the no-zone notice for barn %s was not sent", barn.get("id"), exc_info=True)

    async def _automatic_pass(today: date) -> Dict[str, Any]:
        """One pass over the barns that turned the option on. Each barn's run
        is the same code as its button, limited to charges due by today."""
        period_key = f"{today.year:04d}-{today.month:02d}"
        barns = await db.barns.find({"billing_settings.auto_generate_monthly": True}, {"_id": 0}).to_list(length=5000)
        out = {"period": period_key, "barns": 0, "generated": 0, "errors": 0}
        for barn in barns:
            actor = {"id": "system:monthly-invoices", "role": "admin", "barn_id": barn.get("id"),
                     "email": "system@equine-sync.invalid", "full_name": "Automatic monthly invoices"}
            try:
                result = await _materialize(actor, None, period_key, due_by_day=today.day)
            except Exception:
                out["errors"] += 1
                await _zone_notice(barn)
                continue
            settings = {**(barn.get("billing_settings") or {}),
                        "last_auto_run": {"at": _iso(_now_utc()), "period": period_key,
                                          "generated_count": result["generated_count"]}}
            await db.barns.update_one({"id": barn.get("id")}, {"$set": {"billing_settings": settings}})
            out["barns"] += 1
            out["generated"] += result["generated_count"]
            await _zone_notice(barn)
        return out

    _AUTOMATION["pass"] = _automatic_pass

    from core.finance_editor_commands import register as register_finance_editors
    register_finance_editors(router, db, get_current_user, "recurring")

    return router
