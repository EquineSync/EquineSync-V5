"""Facility service calendar dates, distinct from issue/due/billing cadence.

Reuse the existing service_from/service_through convention. Unknown historical
coverage stays unknown; explicit issuer dates are not agreement or debt proof.
"""
from datetime import date

FIELDS = ("service_from", "service_through")


def period(row):
    start, end = (row.get(key) for key in FIELDS)
    if start in (None, "") and end in (None, ""):
        return None
    if start in (None, ""):
        raise ValueError("Enter a service start date before its end date")
    end = start if end in (None, "") else end
    for value in (start, end):
        if not isinstance(value, str) or len(value) != 10:
            raise ValueError("Service dates must use YYYY-MM-DD")
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError()
        except (ValueError, TypeError):
            raise ValueError("Enter valid service dates in YYYY-MM-DD format") from None
    if end < start:
        raise ValueError("Service end date must be on or after its start date")
    return {"service_from": start, "service_through": end}


def line_periods(invoice):
    """Only provided dates are projected; never infer them from period_key."""
    default = period(invoice)
    items = invoice.get("items")
    if not isinstance(items, list) or not items:
        return [default]
    return [period(item) or default for item in items]


def authority_dates(invoice, fallback_date=None):
    """Known service endpoints plus the pre-existing fallback for unknown rows.

    This preserves legacy access/issuance behavior without calling the fallback
    actual service evidence. A valid inclusive responsibility interval must
    cover both ends of each explicitly supplied period.
    """
    dates = set()
    for value in line_periods(invoice):
        if value:
            dates.update(value.values())
        elif fallback_date:
            dates.add(fallback_date)
    return sorted(dates)


def public_periods(invoice):
    """Content-minimal report metadata, with malformed legacy values held."""
    try:
        rows = line_periods(invoice)
    except (ValueError, TypeError, AttributeError):
        return {"status": "invalid", "lines": []}
    return {"status": "known" if rows and all(rows) else "partial" if any(rows) else "unknown",
            "lines": [{"index": index, "status": "known" if value else "unknown", **(value or {})}
                      for index, value in enumerate(rows)]}


def canonical_request(body):
    """Adding optional model fields must not alter old omitted-field receipts."""
    result = body.model_dump(mode="json", exclude={"request_id"})
    for key in (*FIELDS, "tax_review_version"):
        if result.get(key) is None:
            result.pop(key, None)
    for item, source in zip(result.get("items", []), body.items):
        for key in FIELDS:
            # LineItem already allowed extras before these fields existed.
            # Keep explicitly supplied nulls and start-only input byte-stable;
            # normalization belongs to saved output, not the request receipt.
            if item.get(key) is None and key not in source.model_fields_set:
                item.pop(key, None)
    return result
