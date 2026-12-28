"""FF-37-R014 (a): the report export names a payment attempt still pending on an owner invoice's row.

The lead's Q1 answer B (#1701, 7903550517) to FF-37-R009 PR 2. The Money Summary (``routes/backlog.py``) reads a held
bill whose hold is a payment attempt not yet received as ``pending``, with what remains after confirmed payments only.
The report export's owner-invoice row (``core/financial_report_projection.py``) leaves its balance column empty while
any hold stands. With ``COMMS_FEATURES=report_pending_attempts`` every owner-invoice row also carries those two
columns, so a download's columns don't depend on its rows; they are filled on those held rows only and empty on every
other. The rule is the Money Summary's own (``_dashboard_hold_row``), called on a copy of each held row, so the summary
and the export can't differ. The balance column keeps its meaning, no other column changes, and the QuickBooks export
doesn't change. With the switch off, the export is byte for byte what it was. Writes nothing.
"""
from typing import Any, Dict, Iterable, List, Mapping, Optional

from core import comms_features

FEATURE = "report_pending_attempts"
# Named as the Money Summary's row names them (FF-37-R009 PR 2).
FIELDS = ("payment_attempt", "confirmed_remaining_service_amount_cents")


def enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    return comms_features.enabled(FEATURE, env)


def with_columns(released: List[Dict[str, Any]], raws: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """``released`` (the projection's rows for one batch of owner invoices) with the two columns on every row: filled
    on each held row whose hold is a payment attempt still pending, read from ``raws`` (that batch's stored bills) by
    the Money Summary's rule, and empty (None) on every other row. The rule: a readable currency the bill's money
    evidence agrees with, exactly one stored bill with that id, an open or overdue bill, a pending settlement or
    confirmation (or a checkout claim still with Stripe), and a known remaining figure. No other column changes."""
    from routes.backlog import _dashboard_hold_row   # call time: the Money Summary's rule, read where it lives
    loaded: Dict[str, List[Dict[str, Any]]] = {}
    for raw in raws:
        if isinstance(raw.get("id"), str):   # an id that isn't text can't be a row's (as the Money Summary keys them)
            loaded.setdefault(raw["id"], []).append(raw)
    out = []
    for row in released:
        attempt, remaining = None, None
        ident = row.get("id")
        if row.get("collection_hold") and isinstance(ident, str):
            probe = dict(row)   # _dashboard_hold_row writes its words onto the row it's given; the export keeps its own
            _dashboard_hold_row(probe, loaded.get(ident, []))
            if probe.get("payment_attempt") == "pending":
                attempt, remaining = "pending", probe["confirmed_remaining_service_amount_cents"]
        out.append({**row, "payment_attempt": attempt, "confirmed_remaining_service_amount_cents": remaining})
    return out
