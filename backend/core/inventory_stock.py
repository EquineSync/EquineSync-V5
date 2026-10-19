"""Current stock evidence; an unconfirmed quantity is not a zero balance."""
import math


def confirmed_quantity(value):
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float, str)):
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
