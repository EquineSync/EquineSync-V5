"""Recurring provider invoices and automatic payment reminders
(FD-2026-09-28-38 item 5).

Three things, on the item 4 pattern:

1. **Invoice created.** Every provider invoice, recurring or typed, tells the
   owner it exists: an inbox row and an email through the minor-safety
   chokepoint, with a link to pay. Not gated; before this nothing told an
   owner a provider had invoiced them.
2. **Recurring templates** (Provider plan, capability ``recurring_invoices``):
   a template per horse with lines, monthly on a day of the month or weekly on
   a weekday, a start and optional end date, and days until due. A daily pass
   creates the invoice on the day, once per period (dedupe on template id and
   period key), exactly as if the provider had typed it. Pause, resume, end.
3. **Payment reminders** (Provider plan): for an unpaid invoice, three days
   before the due date, on the due date, and seven days after, once each,
   under the provider's name; nothing once it is paid or voided. The owner's
   mute for a provider's care reminders covers these too.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

COLLECTION = "provider_recurring_invoices"
CAPABILITY = "recurring_invoices"
CADENCES = ("monthly", "weekly")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
REMINDER_STAGES = (("before", -3), ("due", 0), ("overdue", 7))


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def parse_day(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def period_key(template: Dict[str, Any], day: date) -> str:
    """The period a run on `day` belongs to: the month for monthly, the ISO
    week for weekly. One invoice per template per period."""
    if template.get("cadence") == "weekly":
        y, w, _ = day.isocalendar()
        return f"{y}-W{w:02d}"
    return f"{day.year}-{day.month:02d}"


def runs_on(template: Dict[str, Any], day: date) -> bool:
    if not template.get("active", True):
        return False
    start = parse_day(template.get("start_date"))
    end = parse_day(template.get("end_date"))
    if start and day < start:
        return False
    if end and day > end:
        return False
    if template.get("cadence") == "weekly":
        return WEEKDAYS[day.weekday()] == (template.get("weekday") or "monday")
    return day.day == int(template.get("day_of_month") or 1)


def next_run_after(template: Dict[str, Any], day: date, horizon_days: int = 400) -> Optional[date]:
    for i in range(1, horizon_days + 1):
        candidate = day + timedelta(days=i)
        if runs_on(template, candidate):
            return candidate
    return None


def new_template(*, provider: Dict[str, Any], horse: Dict[str, Any], body: Dict[str, Any], payee: Dict[str, Any],
                 money: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    ts = iso(now)
    return {
        "id": f"prec_{uuid.uuid4().hex[:24]}",
        "provider_user_id": provider.get("id"),
        "provider_name": provider.get("full_name") or provider.get("email"),
        "barn_id": horse.get("barn_id"),
        "horse_id": horse.get("id"),
        "horse_name": horse.get("name"),
        "owner_id": horse.get("owner_id"),
        "description": (body.get("description") or "").strip()[:120] or None,
        "items": body["items"],
        "discount": body.get("discount") or 0,
        "tax_rate": body.get("tax_rate") or 0,
        "total_preview": money["total"],
        "cadence": body.get("cadence") or "monthly",
        "day_of_month": int(body.get("day_of_month") or 1),
        "weekday": body.get("weekday") or "monday",
        "start_date": body.get("start_date"),
        "end_date": body.get("end_date"),
        "due_days": int(body.get("due_days") or 14),
        "notes": body.get("notes"),
        "payee": payee,
        "active": True,
        "last_run_period": None,
        "last_invoice_id": None,
        "created_at": ts,
        "updated_at": ts,
    }


def reminders_due(invoice: Dict[str, Any], today: date) -> List[str]:
    """Which reminder stages fall on or before today for an unpaid invoice
    with a due date, and have not been sent."""
    if invoice.get("status") != "open":
        return []
    due = parse_day(invoice.get("due_date"))
    if due is None:
        return []
    sent = invoice.get("reminders_sent") or {}
    out: List[str] = []
    for stage, offset in REMINDER_STAGES:
        if stage in sent:
            continue
        fire_on = due + timedelta(days=offset)
        if stage == "before":
            if fire_on <= today < due:
                out.append(stage)
        elif stage == "due":
            if due <= today < due + timedelta(days=7):
                out.append(stage)
        else:
            if today >= fire_on:
                out.append(stage)
    # Only one reminder per invoice per day: the latest stage wins.
    return out[-1:] if out else []


def display_name(invoice: Dict[str, Any]) -> str:
    """The branded business name when the invoice carries one (item 6), else
    the provider's account name."""
    return ((invoice.get("branding") or {}).get("business_name")) or invoice.get("provider_name") or "Your provider"


def reminder_text(invoice: Dict[str, Any], stage: str, today: date) -> Dict[str, str]:
    who = display_name(invoice)
    horse = invoice.get("horse_name") or "your horse"
    amount = f"${float(invoice.get('total') or 0):,.2f}"
    due = invoice.get("due_date") or ""
    if stage == "before":
        title = f"{who}'s invoice for {horse} is due {due}"
        summary = f"{who}: your invoice of {amount} for {horse} is due on {due}. Pay it from your portal when convenient."
    elif stage == "due":
        title = f"{who}'s invoice for {horse} is due today"
        summary = f"{who}: your invoice of {amount} for {horse} is due today."
    else:
        title = f"{who}'s invoice for {horse} is overdue"
        summary = f"{who}: your invoice of {amount} for {horse} was due on {due} and is still unpaid."
    return {"title": title, "summary": summary}


def created_text(invoice: Dict[str, Any]) -> Dict[str, str]:
    who = display_name(invoice)
    horse = invoice.get("horse_name") or "your horse"
    amount = f"${float(invoice.get('total') or 0):,.2f}"
    due = invoice.get("due_date")
    return {
        "title": f"New invoice from {who} for {horse}: {amount}",
        "summary": f"{who} sent you an invoice of {amount} for {horse}{f', due {due}' if due else ''}. The price you pay includes the platform service fee; open your portal to pay by card or bank transfer.",
    }
