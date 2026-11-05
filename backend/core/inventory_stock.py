"""Current stock evidence; an unconfirmed quantity is not a zero balance."""
import math
import re

DECIMAL_QUANTITY = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def confirmed_quantity(value):
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    if isinstance(value, str) and not DECIMAL_QUANTITY.fullmatch(value.strip()):
        return None
    try:
        quantity = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return quantity if math.isfinite(quantity) else None


def stock_is_low(record):
    quantity = confirmed_quantity(record.get("quantity"))
    threshold = confirmed_quantity(record.get("reorder_at"))
    if quantity is None:
        return None
    return threshold is not None and threshold > 0 and quantity <= threshold


def inventory_read_projection(record):
    """JSON-safe view only; persisted legacy evidence is never rewritten here."""
    projected = dict(record)
    for field in ("quantity", "reorder_at", "cost_per_unit"):
        if field in projected and confirmed_quantity(projected[field]) is None:
            projected[field] = None
    projected["low_stock"] = stock_is_low(record)
    return projected


def inventory_view_for(user, record):
    """What this reader sees: staff outside management see stock, not what it costs (lead, FF-24-R003)."""
    from core import barn_scope  # call time: harnesses stub core modules
    view = inventory_read_projection(record)
    if not barn_scope.is_barn_management(user):
        view.pop("cost_per_unit", None)
    return view
