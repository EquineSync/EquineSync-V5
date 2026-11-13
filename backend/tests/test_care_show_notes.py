"""Owner transparency T4: the owner side taps "Show notes" (founder, 31 Oct 2026 18:21Z, Q1-Q4).

Text written after CARE_NOTES_RELEASE_FROM is shown as written; older text is under review until the barn releases
it (T5) or 14 days pass, unless it was moved to a staff note. Unset: everything as before. The direct owner keeps what
FD-28 already shows; a rider who only rides keeps the curated view. Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

import task_engine
from core import care_note_release
from test_owner_sees_every_care_item import (LINKED, _ev, _ledger, ledger_client, timeline_client, timeline_db)
from test_owner_sees_everything import OWNER
from test_role_scoping_audit_batch3 import OLIVE, RIDER

BEFORE, AFTER = "2026-10-30T09:00:00+00:00", "2026-11-02T09:00:00+00:00"
RELEASE_FROM = "2026-11-01T00:00:00+00:00"
# The 14-day release reads the clock: tests pin it, so they mean the same thing on any day they run.
INSIDE_THE_FOURTEEN_DAYS = datetime(2026, 11, 5, 12, tzinfo=timezone.utc)
AFTER_THE_FOURTEEN_DAYS = datetime(2026, 11, 16, tzinfo=timezone.utc)


def _clock_at(monkeypatch, when):
    monkeypatch.setattr(care_note_release, "datetime", type("PinnedDatetime", (datetime,), {
        "now": staticmethod(lambda tz=None: when)}))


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
    db.horse_daily_check_logs.rows[0].pop("ai_care_review")  # a check staff typed themselves (AI drafts: below)
    check, text = _read(db, LINKED, "daily-checks", notes=1)
    assert check["notes"] == "not finishing hay" and "notes_state" not in check
    assert "ai_care_review" not in check and "PRIVATE transcript" not in text  # an AI review stays on the AI path
    alert, _ = _read(db, LINKED, "alerts", notes=1)
    assert alert["resolution_note"] == "PRIVATE resolved by the barn" and alert["triggers"] == ["PRIVATE trigger"]


def test_older_text_is_under_review_until_released_or_fourteen_days(released, monkeypatch):
    monkeypatch.setenv("CARE_NOTES_REVIEW_ENABLED", "1")
    _clock_at(monkeypatch, INSIDE_THE_FOURTEEN_DAYS)
    db = _dated(_ledger(), BEFORE)
    check, text = _read(db, LINKED, "daily-checks", notes=1)
    assert check["notes_state"] == "under_review" and "not finishing hay" not in text
    alert, text = _read(db, LINKED, "alerts", notes=1)
    assert alert["notes_state"] == "under_review" and "PRIVATE" not in text

    db.horse_daily_check_logs.rows[0]["notes_review"] = {"state": "released"}  # the barn released it (T5)
    assert _read(db, LINKED, "daily-checks", notes=1)[0]["notes"] == "not finishing hay"

    _clock_at(monkeypatch, AFTER_THE_FOURTEEN_DAYS)
    assert _read(db, LINKED, "alerts", notes=1)[0]["resolution_note"] == "PRIVATE resolved by the barn"


@pytest.mark.parametrize("typed_earlier", [{"checked_at": BEFORE}, {"queued_at": BEFORE}])
def test_a_queued_check_typed_before_the_release_is_legacy(released, typed_earlier):
    db = _dated(_ledger(), AFTER)
    db.horse_daily_check_logs.rows[0].pop("ai_care_review")  # only the device time makes it legacy here
    assert _read(db, LINKED, "daily-checks", notes=1)[0]["notes"] == "not finishing hay"
    db.horse_daily_check_logs.rows[0].update(typed_earlier)  # typed offline, received after
    check, text = _read(db, LINKED, "daily-checks", notes=1)
    assert check["notes_state"] == "under_review" and "not finishing hay" not in text


def test_a_check_confirmed_from_an_ai_draft_quotes_older_text_so_it_is_legacy(released):
    db = _dated(_ledger(), AFTER)  # _ledger's check carries an ai_care_review: a quote of a source typed earlier
    check, text = _read(db, LINKED, "daily-checks", notes=1)
    assert check["notes_state"] == "under_review" and "not finishing hay" not in text
    del db.horse_daily_check_logs.rows[0]["ai_care_review"]
    assert _read(db, LINKED, "daily-checks", notes=1)[0]["notes"] == "not finishing hay"


def test_only_rows_with_typed_text_say_under_review(released):
    db = _dated(_ledger(), BEFORE)
    check = db.horse_daily_check_logs.rows[0]
    check.update(notes=None, payload={"feed": {"given": True}})
    check.pop("ai_care_review", None)
    db.horse_ledger_alerts.rows[0]["resolution_note"] = None  # triggers are codes, not notes
    for path in ("daily-checks", "alerts"):
        row, _ = _read(db, LINKED, path, notes=1)
        assert "notes_state" not in row, path
    check["payload"] = {"general": {"observation": "PRIVATE older observation"}}
    row, text = _read(db, LINKED, "daily-checks", notes=1)
    assert row["notes_state"] == "under_review" and "PRIVATE" not in text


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
    assert seen["new"]["payload_snapshot"]["title"] is None  # a title owners never saw stays held: it predates the note
    assert "media_ids" not in seen["new"]["payload_snapshot"]
    assert seen["old"]["notes_state"] == "under_review" and "PRIVATE" not in str(seen["old"])
    assert seen["old"]["payload_snapshot"]["title"] is None  # the category label still stands in


def test_a_released_event_adds_its_note_and_reason_only(monkeypatch, released):
    events = [_ev("custom", "task.reassigned", "custom", AFTER, title="PRIVATE Stall: Jenny (9) left the gate open",
                  payload={"instructions": "PRIVATE staff instruction typed in October"}, reason="Groom off sick",
                  vet_name="PRIVATE Dr Who", cost=120),
              _ev("note", "task.skipped", "stall_clean", AFTER, title="Stall", notes="Shavings delivery late")]
    seen = _timeline(monkeypatch, OLIVE, events, notes=1)
    assert seen["custom"]["payload_snapshot"]["reason"] == "Groom off sick"
    assert seen["note"]["payload_snapshot"]["notes"] == "Shavings delivery late"
    assert "PRIVATE" not in str(seen) and "cost" not in str(seen) and "payload" not in seen["custom"]["payload_snapshot"]


@pytest.mark.parametrize("typed", [{"notes": "PRIVATE typed offline", "completed_at": BEFORE},
                                   {"reason": "PRIVATE reason typed earlier", "reassigned_at": BEFORE},
                                   {"reason": "PRIVATE correction typed earlier", "corrected_at": BEFORE}])
def test_text_typed_before_the_release_is_legacy_whenever_the_server_got_it(monkeypatch, released, typed):
    seen = _timeline(monkeypatch, OLIVE, [_ev("late", "task.skipped", "stall_clean", AFTER, title="Stall", **typed)],
                     notes=1)
    assert seen["late"]["notes_state"] == "under_review" and "PRIVATE" not in str(seen)


def test_an_offline_skip_typed_before_the_release_is_legacy_when_it_syncs_after(monkeypatch, released):
    """Follow-up (a), lead 1 Nov: a skip typed offline before the instant and synced after it stays under review."""
    from task_engine import SkipBody, TaskEngine
    from test_community_help import GROOM, _seeded_db
    monkeypatch.setattr(task_engine, "now_utc", lambda: datetime(2026, 11, 2, 9, tzinfo=timezone.utc))  # it syncs after

    def skipped(ccid, **typed):
        db = _seeded_db()
        asyncio.run(TaskEngine(db).skip_task("task-feed", SkipBody(client_completion_id=ccid, reason="Away at a show",
                                                                   notes="PRIVATE typed in the barn", **typed), GROOM))
        event = next(e for e in db.task_events.rows if e["event_type"] == "task.skipped")
        return task_engine.owner_timeline_view({**event, "category": "stall_clean"}, show_notes=True)

    offline = skipped("skip-offline", completed_at=BEFORE)  # typed before the instant, on the device
    assert offline["payload_snapshot"].get("notes") is None and offline["notes_state"] == "under_review"
    online = skipped("skip-online")  # typed and received after the instant
    assert online["payload_snapshot"]["notes"] == "PRIVATE typed in the barn" and "notes_state" not in online


def test_an_event_without_typed_text_does_not_say_under_review(monkeypatch, released):
    seen = _timeline(monkeypatch, OLIVE, [_ev("plain", "task.skipped", "stall_clean", BEFORE, title="Stall",
                                              payload=None)], notes=1)
    assert "notes_state" not in seen["plain"]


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
    db.task_events.rows.append(_ev("feed", "task.completed", "feed", BEFORE, title="AM feed", notes="Ate it all"))
    r = timeline_client(db, RIDER, monkeypatch).get("/api/horses/h-olive/timeline", params={"notes": 1})
    assert r.status_code == 200 and [e["id"] for e in r.json()["items"]] == ["feed"]  # curated, as before
    assert "notes_available" not in r.json()  # "Show notes" is the owner side's
    assert "notes_state" not in str(r.json())


def test_the_lists_say_whether_notes_can_be_shown(monkeypatch):
    db = _dated(_ledger(), AFTER)
    monkeypatch.delenv("CARE_NOTES_RELEASE_FROM", raising=False)
    for user in (LINKED, OWNER):  # dormant: no control for anyone, the direct owner included
        for path in ("daily-checks", "alerts"):
            body = ledger_client(db, user).get(f"/api/horse-ledger/h-bella/{path}").json()
            assert "notes_available" not in body, (user["id"], path)
    monkeypatch.setenv("CARE_NOTES_RELEASE_FROM", RELEASE_FROM)
    for user in (LINKED, OWNER):
        assert ledger_client(db, user).get("/api/horse-ledger/h-bella/daily-checks").json()["notes_available"] is True
