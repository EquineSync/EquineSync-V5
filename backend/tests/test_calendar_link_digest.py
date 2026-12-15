"""A private-link preview receipt binds the importer's effective event values and identities."""
import pytest
from fastapi import HTTPException

from core import calendar_import as importer
from core.calendar_private_links import feed_digest


def event(*lines):
    return "\r\n".join(("BEGIN:VEVENT", *lines, "END:VEVENT"))


def calendar(*events):
    return "\r\n".join(("BEGIN:VCALENDAR", *events, "END:VCALENDAR", ""))


def digest(*lines, uid=True):
    return feed_digest(calendar(event(*(["UID:lesson"] if uid else []), *lines)))


START = "DTSTART;TZID=America/New_York:20260105T090000"


@pytest.mark.parametrize("a,b", [
    (("DURATION:PT1H",), ("DURATION:PT60M",)),
    (("DURATION:PT90M",), ("DTEND;TZID=America/New_York:20260105T103000",)),
    ((), ("DURATION:PT60M",)),
    (("RRULE:FREQ=WEEKLY;BYDAY=MO,WE;COUNT=6",), ("RRULE:COUNT=006;BYDAY=WE,MO,MO;INTERVAL=1;FREQ=WEEKLY",)),
    (("RRULE:FREQ=WEEKLY",), ("RRULE:BYDAY=MO;FREQ=WEEKLY;WKST=SU",)),
    (("EXDATE:20260114T140000Z,20260112T140000Z",),
     ("EXDATE;TZID=America/New_York:20260112T090000", "EXDATE:20260114T140000Z")),
])
def test_equivalent_values_keep_the_preview(a, b):
    assert digest(START, *a) == digest(START, *b)


def test_one_off_utc_and_local_times_represent_the_same_instant():
    assert digest(START) == digest("DTSTART:20260105T140000Z")
    assert digest(START) != digest("DTSTART:20260105T090000")
    assert digest("DTSTART:20260105T140000Z") != digest("DTSTART:20260105T140000")


def test_recurring_start_keeps_future_clock_changes_but_accepts_mapped_zone_names():
    weekly = "RRULE:FREQ=WEEKLY"
    assert digest(START, weekly) != digest("DTSTART:20260105T140000Z", weekly)
    assert digest(START, weekly) == digest("DTSTART;TZID=Eastern Standard Time:20260105T090000", weekly)
    assert digest("DTSTART:20260105T140000Z", weekly) == digest("DTSTART;TZID=UTC:20260105T140000", weekly)


def test_repeated_wall_hour_and_effective_duration_are_not_flattened():
    # Existing C1 calculates wall time when both values share the source zone.
    start = "DTSTART;TZID=America/New_York:20261101T003000"
    local = "DTEND;TZID=America/New_York:20261101T023000"
    assert digest(start, local) == digest(start, "DURATION:PT2H")
    assert digest(start, local) != digest("DTSTART:20261101T043000Z", "DTEND:20261101T073000Z")


def test_mixed_floating_and_absolute_end_keeps_the_local_clock():
    assert digest("DTSTART:20260105T090000", "DTEND:20260105T100000Z") != digest(
        "DTSTART:20260105T090000", "DURATION:PT1H")


def test_mixed_floating_recurrence_cutoff_cannot_collapse_into_an_absolute_bound():
    assert digest(START, "RRULE:FREQ=WEEKLY;UNTIL=20260112T140000Z") != digest(
        START, "RRULE:FREQ=WEEKLY;UNTIL=20260112T140000")
    floating = "DTSTART:20260105T090000"
    assert digest(floating, "RRULE:FREQ=WEEKLY;UNTIL=20260112T100000Z") != digest(
        floating, "RRULE:FREQ=WEEKLY;UNTIL=20260112T100000")


def test_missing_uid_tracks_raw_start_used_by_the_existing_row_key():
    tag = "DTSTART:20260105T140000Z"
    assert digest(tag, "SUMMARY:x", uid=False) != digest(tag + " ", "SUMMARY:x", uid=False)
    assert digest(tag) == digest(tag + " ")


def test_recurrence_identity_preserves_the_row_keys_raw_instance_value():
    assert digest(START, "RECURRENCE-ID:20260105T140000Z") != digest(
        START, "RECURRENCE-ID;TZID=America/New_York:20260105T090000")


def test_provider_updates_and_agenda_order_do_not_change_the_receipt_but_multiplicity_does():
    first = event("UID:a", START, "SUMMARY:Lesson", "DTSTAMP:20260101T000000Z", "SEQUENCE:1")
    fresh = first.replace("DTSTAMP:20260101", "DTSTAMP:20260102").replace("SEQUENCE:1", "SEQUENCE:8")
    second = event("UID:b", "DTSTART:20260106T150000Z", "SUMMARY:Training")
    assert feed_digest(calendar(first, second)) == feed_digest(calendar(second, fresh))
    assert feed_digest(calendar(first, second)) != feed_digest(calendar(second, first, first))


@pytest.mark.parametrize("old,new", [
    ("UID:first", "UID:second"), ("SUMMARY:Lesson A", "SUMMARY:Lesson B"),
    ("DESCRIPTION:With trainer A", "DESCRIPTION:With trainer B"), ("STATUS:CONFIRMED", "STATUS:CANCELLED"),
    ("DURATION:PT1H", "DURATION:PT90M"), ("DTEND:20260105T150000Z", "DTEND:20260105T160000Z"),
    ("RRULE:FREQ=WEEKLY;COUNT=2", "RRULE:FREQ=WEEKLY;COUNT=3"),
    ("RRULE:FREQ=WEEKLY;BYDAY=MO", "RRULE:FREQ=WEEKLY;BYDAY=WE"),
    ("EXDATE:20260112T140000Z", "EXDATE:20260119T140000Z"),
    ("RDATE:20260112T140000Z", "RDATE:20260119T140000Z"),
])
def test_meaningful_field_changes_need_a_new_preview(old, new):
    assert digest(START, old, uid=not old.startswith("UID:")) != digest(START, new, uid=not new.startswith("UID:"))


@pytest.mark.parametrize("name", ["DTSTART", "DTEND", "DURATION", "RRULE", "RDATE", "EXDATE"])
def test_unreadable_values_remain_distinct_without_becoming_server_errors(name):
    assert digest(name + ":unreadable-a") != digest(name + ":unreadable-b")


def test_incomplete_feed_is_refused_instead_of_digesting_a_partial_agenda(monkeypatch):
    for doc in ["BEGIN:VCALENDAR\r\n", calendar("BEGIN:VEVENT\r\nUID:unfinished")]:
        with pytest.raises(HTTPException) as caught:
            feed_digest(doc)
        assert caught.value.detail["code"] == "calendar_feed_incomplete"
    monkeypatch.setattr(importer, "MAX_EVENTS", 1)
    with pytest.raises(HTTPException):
        feed_digest(calendar(event("UID:a"), event("UID:b")))



def test_unrepresentable_utc_boundary_keeps_distinct_input_receipts():
    first = "DTSTART;TZID=America/New_York:99991231T235959"
    assert digest(first) != digest(first.replace("235959", "235958"))


def test_default_and_explicit_date_values_agree_but_the_same_midnight_is_timed():
    assert digest("DTSTART:20260105") == digest("DTSTART;VALUE=DATE:20260105")
    assert digest("DTSTART:20260105") != digest("DTSTART:20260105T000000")


def test_different_recurring_exceptions_remain_distinct_after_regrouping():
    assert digest(START, "EXDATE:20260105T140000Z,20260112T140000Z") != digest(
        START, "EXDATE:20260105T140000Z", "EXDATE:20260119T140000Z")
