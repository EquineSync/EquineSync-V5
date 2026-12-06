"""Issue #1589. A private feed is fetched on demand and compared to what its supplier previewed."""
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import HTTPException

from core import calendar_import, training_features

# Only fields used by C1/C2 to identify, classify, display or persist an event.
# Provider bookkeeping such as DTSTAMP, SEQUENCE or LAST-MODIFIED is deliberately omitted.
EVENT_FIELDS = {"UID", "DTSTART", "DTEND", "DURATION", "SUMMARY", "DESCRIPTION", "STATUS",
                "RECURRENCE-ID", "RRULE", "EXDATE", "RDATE"}
AUDIENCE = "EquineSync-calendar-link-preview"
RECEIPT_SECONDS = 600


def enabled():
    return (training_features.calendar_link_retention_enabled() and calendar_import.enabled()
            and training_features.enabled(training_features.CALENDAR_PRIVATE_LINKS))


def require_enabled():
    if not enabled():
        raise HTTPException(404, "Not found")


def require_retention():
    if not training_features.calendar_link_retention_enabled():
        raise HTTPException(404, "Not found")


def _incomplete():
    return HTTPException(422, {"code": "calendar_feed_incomplete",
                               "message": "The provider did not return a complete calendar within the import limits."})


def _raw(prop):
    params, value = prop
    return ["unreadable", params.get("TZID"), params.get("VALUE", "").upper(), value]


def _floating(prop):
    params, value = prop
    return not params.get("TZID") and not value.strip().endswith("Z")


def _time(prop, *, keep_zone=False):
    value, problem = calendar_import._when(prop, timezone.utc)
    if problem:
        return _raw(prop)
    if not isinstance(value, datetime):
        return ["date", value.isoformat()]
    wall = value.replace(tzinfo=None).isoformat()
    if _floating(prop):
        return ["floating", wall]  # The barn's zone is deliberately not assumed here.
    if keep_zone:
        # A weekly meeting follows this clock across offset changes. A one-off just uses its instant.
        zone = getattr(value.tzinfo, "key", "UTC")
        if zone in {"Etc/UTC", "GMT", "Etc/GMT"}:
            zone = "UTC"
        return ["wall", zone, wall]
    return ["instant", value.astimezone(timezone.utc).isoformat()]


def _length(props, start):
    end = props.get("DTEND")
    duration = props.get("DURATION")
    if not isinstance(start, datetime):
        return _raw(end or duration) if end or duration else None
    if end and _floating(end) != _floating(props["DTSTART"]):
        # The length of one floating and one anchored value depends on the barn's local zone.
        return ["mixed", _time(props["DTSTART"], keep_zone=True), _time(end, keep_zone=True)]
    minutes, problem = calendar_import._duration_min(props, start, timezone.utc)
    if problem:
        return _raw(end or duration)
    return min(minutes or 60, 480)  # the default and upper bound applied by _rows_for


def _rule(prop, start, start_prop):
    if not isinstance(start, datetime):
        return _raw(prop)
    rule = prop[1].strip()
    # Work in the source clock. C1 applies the same later weekday shift into the barn's zone.
    days, last, problem = calendar_import._weekly(rule, start, start, timezone.utc)
    if problem:
        return _raw(prop)
    parts = dict(part.split("=", 1) for part in rule.upper().split(";") if "=" in part)
    until = parts.get("UNTIL", "")
    if "T" in until and _floating(({}, until)) != _floating(start_prop):
        # Without the barn's zone, retain the mixed cutoff explicitly: an instant can land on another day.
        return [days, "mixed", _time(({}, until))]
    return [days, last.isoformat() if last else None]


def _dates(properties):
    values = {_canonical(_time((params, part.strip()))) for params, value in properties for part in value.split(",")}
    return sorted(values)


def _event_fields(event):
    props = event["props"]
    fields = {"unreadable": event["broken"]}
    for name in ("SUMMARY", "DESCRIPTION"):
        fields[name] = calendar_import._unescape(props.get(name, ({}, ""))[1])[:calendar_import.TEXT_CAP[name.lower()]]
    uid = props.get("UID", ({}, ""))[1].strip()[:500]
    start_prop = props.get("DTSTART")
    # C1 generates a missing UID from the shown summary and the *raw* DTSTART value.
    fields["UID"] = uid or ["derived", start_prop[1] if start_prop else ""]
    fields["STATUS"] = props.get("STATUS", ({}, ""))[1].strip().upper()
    # C1 uses the literal instance value, stripped, in its row key.
    fields["RECURRENCE-ID"] = props.get("RECURRENCE-ID", ({}, ""))[1].strip()
    try:
        rule = props.get("RRULE")
        recurring = bool(rule and rule[1].strip())
        start, _ = calendar_import._when(start_prop, timezone.utc)
        if start_prop:
            fields["DTSTART"] = _time(start_prop, keep_zone=recurring)
        fields["length"] = _length(props, start)
        if recurring:
            fields["RRULE"] = _rule(rule, start, start_prop)
        if "RDATE" in props:
            fields["RDATE"] = _dates([props["RDATE"]])
        if "EXDATE" in props:
            fields["EXDATE"] = _dates(props["EXDATE"])
    except (ValueError, OverflowError):
        # The importer holds out-of-range or unreadable events. Preserve their inputs conservatively.
        fields["out_of_range"] = {key: value for key, value in props.items() if key in EVENT_FIELDS}
    return fields


def feed_digest(text):
    if not isinstance(text, str) or len(text) > calendar_import.MAX_TEXT:
        raise _incomplete()
    envelope = text.strip()
    if not re.match(r"^BEGIN:VCALENDAR[\r\n]", envelope, re.I) or not re.search(r"[\r\n]END:VCALENDAR\Z", envelope, re.I):
        raise _incomplete()
    read = calendar_import.read_events(text)
    if read["problems"] or any(event.get("unfinished") for event in read["events"]):
        raise _incomplete()
    # Sorting complete records accepts a provider's reordered agenda while retaining duplicate events.
    events = sorted(_canonical(_event_fields(event)) for event in read["events"])
    return hashlib.sha256(_canonical(events).encode()).hexdigest()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def preview_required():
    return HTTPException(409, {"code": "calendar_preview_required",
                               "message": "Preview this calendar again before confirming the import."})


def issue_receipt(*, actor, barn, trainer, connection, revision, digest, lifetime=RECEIPT_SECONDS):
    from core.calendar_link_connections import receipt_key_bytes
    return jwt.encode({"aud": AUDIENCE, "exp": datetime.now(timezone.utc) + timedelta(seconds=lifetime),
                       "actor": actor, "barn": barn, "trainer": trainer, "connection": connection,
                       "revision": revision, "digest": digest}, receipt_key_bytes(), algorithm="HS256")


def read_receipt(token, *, actor, barn, connection):
    from core.calendar_link_connections import receipt_key_bytes
    if not isinstance(token, str) or not 0 < len(token) <= 4096:
        raise preview_required()
    try:
        claims = jwt.decode(token, receipt_key_bytes(), algorithms=["HS256"], audience=AUDIENCE,
                            options={"require": ["exp", "aud", "actor", "barn", "trainer", "connection", "revision", "digest"]})
    except jwt.InvalidTokenError:
        raise preview_required() from None
    if (claims["actor"], claims["barn"], claims["connection"]) != (actor, barn, connection):
        raise preview_required()
    return claims


def check_snapshot(claims, *, trainer, revision, digest):
    if (claims["trainer"], claims["revision"], claims["digest"]) != (trainer, revision, digest):
        raise preview_required()
