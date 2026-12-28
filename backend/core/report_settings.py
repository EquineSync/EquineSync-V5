"""FF-37-R002 report periods, views, columns and named settings (``COMMS_FEATURES=report_settings``, off by default).

What a report family download may be asked for, once the switch is on:

* a **period**: everything (the default), this month, the last 30 days, or two dates of the person's choosing, all in
  the barn's time zone (core/barn_clock). A stored timestamp is turned into the barn's local date before it is
  compared, so a record written at 23:30 in the barn falls on the barn's day, not the next day in UTC. A source with no
  event date (the horse roster, inventory, equipment) is not narrowed by a period, and the file says so;
* a **view**: Detail (the rows, as today) or Summary (each source's records counted by one column; counts only, no
  money totals, because a sum across currencies or partial selections would claim more than it knows);
* **columns** and a **group-by**, each limited to the columns that source may release (the export allowlist for
  health, financial and provider sources; the designed columns otherwise). Anything else is refused, not ignored;
* a **named setting**: the definition of such a download, saved by one person for themselves in one barn. It holds
  the definition only, never rows, so every run is an ordinary download with the reader's access checked again.

Nothing here reads the database; routes/report_exports.py does, and it applies none of this while the switch is off.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from core import comms_features
from core import report_exports as rx
from core import report_pending_attempts as pending_attempts
from core.financial_report_projection import INVOICE_FIELDS, PROJECTION_FIELDS, PROVIDER_FIELDS

PERIOD_KINDS = ("all", "this_month", "last_30_days", "custom")
PERIOD_LABELS = {"all": "All dates", "this_month": "This month", "last_30_days": "Last 30 days",
                 "custom": "Custom dates"}
VIEWS = ("detail", "summary")
DEFAULT_GROUP_BY = "status"
PREVIEW_ROWS = 20
MAX_CUSTOM_DAYS = 3660
NAME_LIMIT = 80
SETTINGS_PER_PERSON = 50
NOT_RECORDED = "(not recorded)"
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")

# The filters a named setting may keep: the ones a report context describes (core/report_selection.VISIBLE_CRITERIA,
# less the provider reports' own dates). Any other key is refused when saving, never dropped, so a saved narrowing is
# never re-run wider.
SETTING_FILTERS = ("status", "category", "type")
# Owner and provider invoices are released through Finance's projection (core/financial_report_projection.py), so
# the columns a person may choose for them are that projection's output, not the source's stored fields.
_PROJECTED_OUT = PROJECTION_FIELDS + ("issued_service_amount_cents", "remaining_service_amount_cents",
                                      "projection_state")
PROJECTED_COLUMNS: Dict[str, Tuple[str, ...]] = {
    "invoices": INVOICE_FIELDS + ("period_key", "service_periods") + _PROJECTED_OUT,
    # The provider's account id never leaves (ruling 4b), and a provider issuer's id is that account.
    "provider_invoices": tuple(f for f in PROVIDER_FIELDS + _PROJECTED_OUT
                               if f not in rx.PROVIDER_ACCOUNT_KEYS and f != "issuer_id"),
}

# The date each source's records belong to, first one present wins. Every name here is a field the report itself
# releases (a fenced source's allowlist, the invoice projection), so a period never selects on a withheld field.
DATE_FIELDS: Dict[str, Tuple[str, ...]] = {
    "invoices": ("issue_date", "created_at"),
    "payments": ("processed_at",),
    "expenses": ("spent_at", "created_at"),
    "provider_invoices": ("created_at",),
    "service_providers": ("created_at",),
    "horse_provider_assignments": ("created_at",),
    "service_requests": ("requested_date", "created_at"),
    "health_reminders": ("due_date",),
    "farrier_history": ("scheduled_at", "date"),
    "medication_administration_logs": ("administered_at",),
    "injury_lameness_cases": ("observed_at", "created_at"),
    "tasks": ("scheduled_at",),
    "staff_shifts": ("shift_start", "shift_date"),
    "health_documents": ("created_at",),
    "document_requests": ("created_at",),
    "digital_forms": ("created_at",),
}


def enabled() -> bool:
    return comms_features.enabled(comms_features.REPORT_SETTINGS)


@dataclass(frozen=True)
class Period:
    kind: str
    start: Optional[date] = None
    end: Optional[date] = None
    timezone: str = "UTC"

    def describe(self) -> Dict[str, Any]:
        return {"kind": self.kind, "label": PERIOD_LABELS[self.kind], "timezone": self.timezone,
                "start_local": self.start.isoformat() if self.start else None,
                "end_local": self.end.isoformat() if self.end else None,
                "rule": ("Every record, whatever its date" if self.kind == "all" else
                         "Barn-local dates, start and end included")}


@dataclass
class Definition:
    view: str = "detail"
    period: Period = field(default_factory=lambda: Period("all"))
    group_by: Optional[str] = None
    columns: Dict[str, Tuple[str, ...]] = field(default_factory=dict)

    def describe(self) -> Dict[str, Any]:
        return {"view": self.view, "group_by": self.group_by,
                "columns": {k: list(v) for k, v in sorted(self.columns.items())}}


def _refuse(message: str) -> HTTPException:
    return HTTPException(422, message)


def _day(value: Any, label: str) -> date:
    if not isinstance(value, str) or not _DAY.match(value):
        raise _refuse(f"{label} must be a date written as YYYY-MM-DD.")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise _refuse(f"{label} is not a real date.") from None


def resolve_period(spec: Any, zone: ZoneInfo, now: datetime) -> Period:
    """``{"kind": ...}`` to the barn-local first and last day it covers, judged at ``now``."""
    spec = spec if spec is not None else {"kind": "all"}
    if not isinstance(spec, dict) or spec.get("kind") not in PERIOD_KINDS:
        raise _refuse("Choose a period: all, this_month, last_30_days or custom.")
    kind, name = spec["kind"], zone.key
    today = now.astimezone(zone).date()
    if kind == "all":
        return Period("all", timezone=name)
    if kind == "this_month":  # the whole calendar month, so what falls due later this month is in it
        first = today.replace(day=1)
        last = (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        return Period(kind, first, last, name)
    if kind == "last_30_days":
        return Period(kind, today - timedelta(days=29), today, name)
    start, end = _day(spec.get("start"), "The start date"), _day(spec.get("end"), "The end date")
    if end < start:
        raise _refuse("The end date is before the start date.")
    if (end - start).days >= MAX_CUSTOM_DAYS:
        raise _refuse("Choose a custom period of ten years or less.")
    return Period(kind, start, end, name)


def local_date(value: Any, zone: ZoneInfo) -> Optional[date]:
    """The barn-local day a stored value falls on. A plain date is that day. A timestamp with an offset is converted
    from it. Text with no offset is barn wall time, as staff type it on the screens (a shift start, a visit time);
    a stored datetime object with no zone is UTC, which is how the database returns them. Anything else has no day."""
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return moment.astimezone(zone).date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if _DAY.match(text):
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return moment.date()  # typed as barn wall time
    return moment.astimezone(zone).date()


def in_period(collection: str, view: Dict[str, Any], period: Period, zone: ZoneInfo) -> bool:
    """Whether a record (its report view) falls in the period. A source with no event date is never narrowed; a
    record of a dated source with no usable date is left out of any bounded period."""
    fields = DATE_FIELDS.get(collection)
    if period.kind == "all" or not fields:
        return True
    for name in fields:  # the first field that holds a readable date decides
        day = local_date(view.get(name), zone) if view.get(name) not in (None, "") else None
        if day is not None:
            return period.start <= day <= period.end
    return False


def date_basis(collection: str, period: Period) -> Dict[str, Any]:
    fields = DATE_FIELDS.get(collection)
    if not fields:
        return {"field": None, "rule": "No event date; not narrowed by a period"}
    rule = (f"Barn-local date ({period.timezone}) of {', else '.join(fields)}; start and end included"
            if period.kind != "all" else "No date range applied")
    return {"field": fields[0], "fields": list(fields), "rule": rule,
            "start_date": period.start.isoformat() if period.start else "",
            "end_date": period.end.isoformat() if period.end else ""}


def permitted_columns(collection: str, preferred: Sequence[str]) -> Tuple[str, ...]:
    """The columns a person may choose or group by for one source: what it may release."""
    allowed = rx.allowed_now(collection) or PROJECTED_COLUMNS.get(collection)
    if collection == "invoices" and pending_attempts.enabled():
        allowed = allowed + pending_attempts.FIELDS   # FF-37-R014 (a): the two columns the export carries while on
    return tuple(allowed) if allowed is not None else tuple(preferred)


def definition(body: Any, sources: Iterable[Dict[str, Any]], zone: ZoneInfo, now: datetime,
               family_sources: Iterable[Dict[str, Any]] = ()) -> Definition:
    """Validate a request's view, period, columns and group-by against the sources this reader may read now (key,
    collection, columns). Refuses what the family cannot do rather than quietly doing less. A choice for one of the
    family's sources the reader cannot read now is dropped, as the download skips that source: a saved setting is
    run under the reader's access of the day."""
    sources = list(sources)
    view = (getattr(body, "view", None) or "detail").strip().lower()
    if view not in VIEWS:
        raise _refuse("Choose a view: detail or summary.")
    period = resolve_period(getattr(body, "period", None), zone, now)
    permitted = {s["key"]: permitted_columns(s["collection"], s["columns"]) for s in sources}
    family = {s["key"]: permitted_columns(s["collection"], s["columns"]) for s in family_sources} or permitted
    columns: Dict[str, Tuple[str, ...]] = {}
    for key, chosen in (getattr(body, "columns", None) or {}).items():
        if key not in family:
            raise _refuse(f"{key} is not a source of this report.")
        if not isinstance(chosen, list) or not chosen or len(chosen) > 60:
            raise _refuse(f"Choose between 1 and 60 columns for {key}.")
        bad = [c for c in chosen if c not in family[key]]
        if bad:
            raise _refuse(f"{bad[0]} is not a column this report can show for {key}.")
        if key in permitted:  # a source the reader cannot read today is skipped, with its choice
            columns[key] = tuple(dict.fromkeys(chosen))
    group_by = getattr(body, "group_by", None)
    # Checked against the whole family, like columns: a setting grouped by a source's column still runs, as one total
    # per source, on a day its reader cannot read that source.
    if group_by is not None and not any(group_by in cols for cols in family.values()):
        raise _refuse(f"{group_by} is not a column this report can group by.")
    if view == "summary" and group_by is None:
        group_by = DEFAULT_GROUP_BY
    return Definition(view=view, period=period, group_by=group_by, columns=columns)


def requested(body: Any) -> bool:
    """Whether a request asked for any setting (so it is refused, not ignored, while the switch is off)."""
    return any(getattr(body, name, None) is not None for name in ("view", "period", "columns", "group_by"))


def shape_rows(records: List[Dict[str, Any]], defn: Definition, source_key: str,
               permitted: Sequence[str]) -> List[Dict[str, Any]]:
    """Detail rows held to the chosen columns and ordered by the group-by (stable, so ties keep newest first)."""
    if defn.group_by and defn.group_by in permitted:  # before the columns are cut, which may leave it out
        records = sorted(records, key=lambda r: _group_order(r.get(defn.group_by)))
    chosen = defn.columns.get(source_key)
    if chosen:
        records = [{c: r.get(c) for c in chosen if c in r} for r in records]
    return records


def _group_value(value: Any) -> str:
    # The same cleaning as a cell (core/report_exports._cell): a nested value loses secrets and provider account ids
    # and is cut to the cell limit, so a label never shows what the row's cell would not.
    return NOT_RECORDED if value in (None, "") else str(rx._cell(value))


def _group_order(value: Any) -> Tuple[int, Decimal, str]:
    """Numbers first, in number order (2 before 10), then every other label in text order. Sorting labels as text alone
    put 10 before 2. A number stored as text ("10") or as a Decimal sorts as a number too, so Summary and Detail agree;
    a yes/no, NaN or infinity is text. Compared exactly, as Decimals: a float key would make 2**53 + 1 equal 2**53."""
    number = _as_number(value)
    if number is not None:
        return (0, number, _group_value(value))
    return (1, Decimal(0), _group_value(value))


def _as_number(value: Any) -> Optional[Decimal]:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not _NUMBER.match(value):
            return None
    elif type(value).__name__ == "Decimal128":  # bson, without importing it here
        value = value.to_decimal()
    elif not isinstance(value, (int, float, Decimal)):
        return None
    try:
        number = value if isinstance(value, Decimal) else Decimal(value)  # exact for int, float and number text
    except (TypeError, ValueError, ArithmeticError):
        return None
    return number if number.is_finite() else None


def summary_sheet(title: str, records: List[Dict[str, Any]], defn: Definition, permitted: Sequence[str], *,
                  source_key: str, collection: str) -> rx.Sheet:
    """Records counted by the group-by column, or one total when this source cannot be grouped by it."""
    if defn.group_by in permitted:
        counts: Dict[str, int] = {}
        order: Dict[str, Tuple[int, Decimal, str]] = {}
        for r in records:
            value = r.get(defn.group_by)
            g = _group_value(value)
            counts[g] = counts.get(g, 0) + 1
            key = _group_order(value)
            order[g] = min(order.get(g, key), key)
        rows = [[g, counts[g]] for g in sorted(counts, key=lambda g: (order[g], g))]
        columns = [defn.group_by, "records"]
    else:
        rows = [["All records", len(records)]]
        columns = ["group", "records"]
    return rx.Sheet(title=title, columns=columns, rows=rows, source_key=source_key, collection=collection)


def clean_name(value: Any) -> str:
    name = " ".join(str(value or "").split())
    if not name or len(name) > NAME_LIMIT:
        raise _refuse(f"Name the setting in 1 to {NAME_LIMIT} characters.")
    return name


def stored_definition(family: str, body: Any) -> Dict[str, Any]:
    """What a named setting keeps: the request's definition, never a result. A relative period is kept as its kind,
    so "this month" means the month it is run in."""
    period = getattr(body, "period", None) or {"kind": "all"}
    period = {k: period[k] for k in (("kind", "start", "end") if period.get("kind") == "custom" else ("kind",))}
    filters = getattr(body, "filters", None) or {}
    bad = [k for k in filters if k not in SETTING_FILTERS]
    if bad:
        raise _refuse(f"A saved report setting can keep only {', '.join(SETTING_FILTERS)} filters, not {bad[0]}.")
    for key, value in filters.items():  # one short value or up to 20, as a download takes them
        values = value if isinstance(value, list) else [value]
        if (not values or len(values) > 20
                or any(not isinstance(v, (str, int, float, bool)) or len(str(v)) > 120 for v in values)):
            raise _refuse(f"The {key} filter takes one to 20 short values.")
    return {"family": family, "view": (getattr(body, "view", None) or "detail").strip().lower(), "period": period,
            "filters": dict(filters), "columns": {k: list(dict.fromkeys(v)) for k, v in
                                                  (getattr(body, "columns", None) or {}).items()},
            "group_by": getattr(body, "group_by", None)}
