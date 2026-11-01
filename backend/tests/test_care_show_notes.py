"""Owner transparency T4: the owner side taps "Show notes" (founder, 31 Oct 2026 18:21Z, Q1-Q4).

Text written after CARE_NOTES_RELEASE_FROM is shown as written; older text is under review until the barn releases
it (T5) or 14 days pass, unless it was moved to a staff note. Unset: everything as before. The direct owner keeps what
FD-28 already shows; a rider who only rides keeps the curated view. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core import care_note_release
from test_owner_sees_every_care_item import (LINKED, _ev, _ledger, ledger_client, timeline_client, timeline_db)
from test_owner_sees_everything import OWNER
from test_role_scoping_audit_batch3 import OLIVE, RIDER

BEFORE, AFTER = "2026-10-30T09:00:00+00:00", "2026-11-02T09:00:00+00:00"
RELEASE_FROM = "2026-11-01T00:00:00+00:00"


@pytest.fixture
def released(monkeypatch):
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", RELEASE_FROM)
    monkeypatch.delenv("CARE_NOTES_REVIEW_ENABLED", raising=False)


def _dated(db, at):
    check = db.horse_daily_check_logs.rows[0]
    check.update(created_at=at, checked_at=at)
    alert = db.horse_ledger_alerts.rows[0]
    alert.update(first_seen_at=at, closed_at=at)
    return db


def _read(db, user, path, **params):
    r = ledger_client(db, user).get(f"/api/horse-ledger/h-bella/{path}", params=params)
    assert r.status_code == 200, r.text
    return r.json()["items"][0], r.text


# ---------------- the release rule ----------------

def test_the_rule(monkeypatch):
    monkeypatch.setenv("CARE_NOTES_REVIEW_ENABLED", "1")
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)
    assert not care_note_release.enabled() and not care_note_release.releasable({}, (AFTER,))
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", "not a date")
    assert not care_note_release.enabled()
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", RELEASE_FROM)
    day = lambda d: datetime(2026, 11, d, 12, tzinfo=timezone.utc)
    assert care_note_release.releasable({}, (AFTER,), now=day(2))
    assert not care_note_release.releasable({}, (BEFORE,), now=day(2))  # legacy: under review
    assert not care_note_release.releasable({}, (AFTER, BEFORE), now=day(2))  # the earliest text counts
    assert not care_note_release.releasable({}, (AFTER, None), now=day(2))  # an unknown time is legacy
    assert not care_note_release.releasable({}, (BEFORE,), now=datetime(2026, 11, 14, 23, 59, tzinfo=timezone.utc))
    assert care_note_release.releasable({}, (BEFORE,), now=day(15))  # 14 days after the release instant
    assert care_note_release.releasable({"notes_review": {"state": "released"}}, (BEFORE,), now=day(2))
    assert not care_note_release.releasable({"notes_review": {"state": "moved"}}, (AFTER,), now=day(20))


def test_nothing_legacy_is_released_while_the_review_list_is_off(monkeypatch):
    """Lead, 1 Nov 2026: the 14 days count only once T5's review list is live."""
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", RELEASE_FROM)
    monkeypatch.delenv("CARE_NOTES_REVIEW_ENABLED", raising=False)
    long_after = datetime(2027, 6, 1, tzinfo=timezone.utc)
    assert not care_note_release.releasable({}, (BEFORE,), now=long_after)
    assert not care_note_release.releasable({"notes_review": {"state": "released"}}, (BEFORE,), now=long_after)
    assert care_note_release.releasable({}, (AFTER,), now=long_after)  # current text needs no review


# ---------------- daily checks and alerts ----------------

def test_dormant_show_notes_changes_nothing(monkeypatch):
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)
    db = _dated(_ledger(), AFTER)
    for path in ("daily-checks", "alerts"):
        row, text = _read(db, LINKED, path, notes=1)
        assert "not finishing hay" not in text and "PRIVATE" not in text and "notes_state" not in row, path


def test_without_the_tap_the_owner_side_reads_structured_facts(released):
    db = _dated(_ledger(), AFTER)
    for path in ("daily-checks", "alerts"):
        row, text = _read(db, LINKED, path)
        assert "not finishing hay" not in text and "PRIVATE resolved" not in text and "notes_state" not in row, path


def test_show_notes_reads_text_written_after_the_release_as_written(released):
    db = _dated(_ledger(), AFTER)
    check, text = _read(db, LINKED, "daily-checks", notes=1)
    assert check["notes"] == "not finishing hay" and "notes_state" not in check
    assert "ai_care_review" not in check and "PRIVATE transcript" not in text  # an AI review stays on the AI path
    alert, _ = _read(db, LINKED, "alerts", notes=1)
    assert alert["resolution_note"] == "PRIVATE resolved by the barn" and alert["triggers"] == ["PRIVATE trigger"]


def test_older_text_is_under_review_until_released_or_fourteen_days(released, monkeypatch):
    monkeypatch.setenv("CARE_NOTES_REVIEW_ENABLED", "1")
    db = _dated(_ledger(), BEFORE)
    check, text = _read(db, LINKED, "daily-checks", notes=1)
    assert check["notes_state"] == "under_review" and "not finishing hay" not in text
    alert, text = _read(db, LINKED, "alerts", notes=1)
    assert alert["notes_state"] == "under_review" and "PRIVATE" not in text

    db.horse_daily_check_logs.rows[0]["notes_review"] = {"state": "released"}  # the barn released it (T5)
    assert _read(db, LINKED, "daily-checks", notes=1)[0]["notes"] == "not finishing hay"

    monkeypatch.setattr(care_note_release, "datetime", type("D", (datetime,), {
        "now": staticmethod(lambda tz=None: datetime(2026, 11, 16, tzinfo=timezone.utc))}))
    assert _read(db, LINKED, "alerts", notes=1)[0]["resolution_note"] == "PRIVATE resolved by the barn"


def test_a_queued_check_typed_before_the_release_is_legacy(released):
    db = _dated(_ledger(), AFTER)
    db.horse_daily_check_logs.rows[0]["checked_at"] = BEFORE  # typed offline, received after
    check, text = _read(db, LINKED, "daily-checks", notes=1)
    assert check["notes_state"] == "under_review" and "not finishing hay" not in text


def test_the_direct_owner_reads_as_before(released):
    db = _dated(_ledger(), BEFORE)
    for params in ({}, {"notes": 1}):
        check, _ = _read(db, OWNER, "daily-checks", **params)
        assert check["notes"] == "not finishing hay" and "notes_state" not in check


# ---------------- the owner timeline ----------------

def _timeline(monkeypatch, user, events, **params):
    db = timeline_db()
    db.task_events.rows += events
    r = timeline_client(db, user, monkeypatch).get("/api/horses/h-olive/timeline", params=params)
    assert r.status_code == 200, r.text
    return {e["id"]: e for e in r.json()["items"]}


TIMELINE = [
    ("new", AFTER, "Turned out with the grey"),
    ("old", BEFORE, "PRIVATE legacy turnout note"),
]


def _events():
    return [_ev(eid, "task.completed", "turnout_out", at, title=f"Out {eid}", notes=note, media_ids=["PRIVATE id"])
            for eid, at, note in TIMELINE]


def test_the_timeline_shows_released_notes_on_the_tap(monkeypatch, released):
    plain = _timeline(monkeypatch, OLIVE, _events())
    assert plain["new"]["payload_snapshot"].get("notes") is None and "notes_state" not in plain["new"]
    seen = _timeline(monkeypatch, OLIVE, _events(), notes=1)
    assert seen["new"]["payload_snapshot"]["notes"] == "Turned out with the grey"
    assert seen["new"]["payload_snapshot"]["title"] == "Out new" and "media_ids" not in seen["new"]["payload_snapshot"]
    assert seen["old"]["notes_state"] == "under_review" and "PRIVATE" not in str(seen["old"])
    assert seen["old"]["payload_snapshot"]["title"] is None  # the category label still stands in


def test_the_timeline_says_whether_notes_can_be_shown(monkeypatch):
    db = timeline_db()
    client = timeline_client(db, OLIVE, monkeypatch)
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)
    assert "notes_available" not in client.get("/api/horses/h-olive/timeline").json()  # dormant: shaped as before
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", RELEASE_FROM)
    assert client.get("/api/horses/h-olive/timeline").json()["notes_available"] is True


def test_dormant_timeline_ignores_the_tap(monkeypatch):
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)
    seen = _timeline(monkeypatch, OLIVE, _events(), notes=1)
    assert "Turned out with the grey" not in str(seen) and "notes_state" not in str(seen)


def test_a_rider_who_only_rides_keeps_the_curated_timeline(monkeypatch, released):
    db = timeline_db()
    db.horses.rows[0]["rider_user_id"] = "rider-acct"
    db.task_events.rows += _events()
    r = timeline_client(db, RIDER, monkeypatch).get("/api/horses/h-olive/timeline", params={"notes": 1})
    assert r.status_code == 200 and r.json()["items"] == []  # turnout is not in the curated categories


def test_the_lists_say_whether_notes_can_be_shown(monkeypatch):
    db = _dated(_ledger(), AFTER)
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)
    for user, offered in ((LINKED, False), (OWNER, True)):
        for path in ("daily-checks", "alerts"):
            body = ledger_client(db, user).get(f"/api/horse-ledger/h-bella/{path}").json()
            assert body.get("notes_available", False) is offered, (user["id"], path)  # said only when true
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", RELEASE_FROM)
    assert ledger_client(db, LINKED).get("/api/horse-ledger/h-bella/daily-checks").json()["notes_available"] is True
