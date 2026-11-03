"""A temporary care change at its end (FF-11-R004), behind CARE_OWNER_REQUESTS_ENABLED.
Fake DB, no network, no Mongo. Reaching the end date restores nothing and marks nothing done: the request shows
"review required" to the barn and the requester until barn management or the horse's trainer records the review.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core import care_owner_requests as cor

from .test_care_owner_requests import URL, _client, _db, _post
from .test_community_help import GROOM, MANAGER, OWNER, TRAINER, _capture_audit


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv(cor.ENV, "1")
    return _capture_audit(monkeypatch)


def _day(offset):
    return (datetime.now(timezone.utc) + timedelta(days=offset)).date().isoformat()


def _temporary(db, start, end, afterward="return_to_current", rid="req-temp-01", tz="UTC"):
    r = _post(db, OWNER, request_id=rid, category="care_change", details="Half ration while on box rest",
              duration="temporary", temporary={"start_date": start, "end_date": end, "timezone": tz,
                                               "afterward": afterward})
    assert r.status_code == 200, r.text
    return r.json()["request"]


def test_a_temporary_change_reads_upcoming_in_effect_and_ended_by_its_own_dates():
    row = {"duration": "temporary", "status": "submitted",
           "temporary": {"start_date": "2026-11-10", "end_date": "2026-11-12", "timezone": "America/Los_Angeles",
                         "afterward": "review"}}
    at = lambda iso: datetime.fromisoformat(iso)  # noqa: E731
    assert cor.temporary_state(row, at("2026-11-09T12:00:00+00:00"))["phase"] == "upcoming"
    assert cor.temporary_state(row, at("2026-11-12T12:00:00+00:00"))["phase"] == "in_effect"
    # 03:00 UTC on 13 Nov is still 12 Nov in Los Angeles: not ended yet by the barn's own day.
    assert cor.temporary_state(row, at("2026-11-13T03:00:00+00:00"))["phase"] == "in_effect"
    ended = cor.temporary_state(row, at("2026-11-13T12:00:00+00:00"))
    assert ended["phase"] == "ended" and ended["review_required"] is True
    assert "Nothing went back" in ended["note"] and "marked done" in ended["note"]
    assert cor.temporary_state({**row, "duration": "ongoing"}) is None
    assert cor.temporary_state({**row, "status": "cancelled"}, at("2026-11-20T12:00:00+00:00"))["review_required"] is False


def test_at_its_end_a_temporary_change_waits_for_review_and_nothing_else_happens(on):
    db = _db()
    req = _temporary(db, _day(-10), _day(-1))
    written = set(db.written)
    owner_view = _client(db, OWNER).get(URL).json()
    mine = owner_view[0] if isinstance(owner_view, list) else owner_view["items"][0]
    assert mine["temporary_state"]["review_required"] is True and mine["temporary_state"]["afterward"] == "return_to_current"
    assert db.written == written   # reading it wrote nothing: no plan, task or record was touched
    queue = _client(db, MANAGER).get("/api/care-requests/review-required").json()["items"]
    assert [r["id"] for r in queue] == [req["id"]]
    assert _client(db, GROOM).get("/api/care-requests/review-required").json()["items"] == []


def test_the_barn_records_the_review_and_the_requester_is_told(on):
    db = _db()
    req = _temporary(db, _day(-5), _day(-2), afterward="review")
    path = f"{URL}/{req['id']}/end-review"
    body = {"outcome": "care_plan_updated", "note": "Back to full ration from today, set in the care plan."}
    assert _client(db, OWNER).post(path, json=body).status_code == 403   # the requester never reviews
    assert _client(db, GROOM).post(path, json=body).status_code == 404   # not theirs to see: the same 404
    assert _client(db, MANAGER).post(path, json={"outcome": "restore", "note": "x"}).status_code == 422
    assert _client(db, MANAGER).post(path, json={"outcome": "no_change"}).status_code == 422   # a note is needed
    r = _client(db, MANAGER).post(path, json=body)
    assert r.status_code == 200, r.text
    got = r.json()["request"]
    assert got["status"] == "submitted"   # the review changes no status and no care plan
    assert got["temporary_state"]["review_required"] is False
    assert got["temporary_state"]["end_review"]["outcome"] == "care_plan_updated"
    assert got["status_history"][-1]["status"] == "end_reviewed"
    again = _client(db, MANAGER).post(path, json=body)
    assert again.status_code == 200 and again.json()["replayed"] is True
    other = _client(db, MANAGER).post(path, json={"outcome": "no_change", "note": "Changed my mind"})
    assert other.status_code == 409   # one review; a different one is refused
    told = [n for n in db.notifications.rows if n["event_type"] == "care_owner_request.end_reviewed"]
    assert {n["user_id"] for n in told} >= {"owner-1"} and "manager-1" not in {n["user_id"] for n in told}
    owner_notice = next(n for n in told if n["user_id"] == "owner-1")
    assert "the care plan was updated" in owner_notice["summary"]
    assert "Back to full ration" not in owner_notice["summary"]   # the note stays on the request, not the notice
    assert _client(db, MANAGER).get("/api/care-requests/review-required").json()["items"] == []
    assert cor.COLLECTION in db.written and not ({"tasks", "horse_care_profiles", "feed_templates"} & db.written)


def test_nothing_to_review_before_the_end_or_once_closed(on):
    db = _db()
    live = _temporary(db, _day(-1), _day(3), rid="req-live-01")
    r = _client(db, MANAGER).post(f"{URL}/{live['id']}/end-review", json={"outcome": "no_change", "note": "x"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_request_no_review"
    ended = _temporary(db, _day(-6), _day(-3), rid="req-ended-01")
    assert _client(db, OWNER).post(f"{URL}/{ended['id']}/withdraw").status_code == 200
    r = _client(db, MANAGER).post(f"{URL}/{ended['id']}/end-review", json={"outcome": "no_change", "note": "x"})
    assert r.status_code == 409   # withdrawn: closed, nothing to review
    assert _client(db, MANAGER).get("/api/care-requests/review-required").json()["items"] == []


def test_the_horses_trainer_reviews_their_horses_only(on):
    from .test_community_help import TRAINER_2
    db = _db()
    req = _temporary(db, _day(-4), _day(-1), rid="req-trainer-1")
    queue = lambda who: [r["id"] for r in _client(db, who).get("/api/care-requests/review-required").json()["items"]]  # noqa: E731
    assert queue(TRAINER) == []   # Bella has no trainer yet
    next(h for h in db.horses.rows if h["id"] == "horse-2")["trainer_id"] = "trainer-1"
    assert queue(TRAINER) == [req["id"]] and queue(TRAINER_2) == []
    r = _client(db, TRAINER).post(f"{URL}/{req['id']}/end-review", json={"outcome": "no_change", "note": "Fine as is"})
    assert r.status_code == 200, r.text


def test_the_queue_keeps_each_horses_fence_a_removed_custodian_or_an_archived_horse_is_left_out(on):
    db = _db()
    req = _temporary(db, _day(-4), _day(-1), rid="req-fence-01")
    queue = lambda who: [r["id"] for r in _client(db, who).get("/api/care-requests/review-required").json()["items"]]  # noqa: E731
    assert queue(MANAGER) == [req["id"]]
    bella = next(h for h in db.horses.rows if h["id"] == "horse-2")
    bella["removed_custodian_user_ids"] = ["manager-1"]   # the owner removed the manager from Bella (FD-27)
    assert queue(MANAGER) == []
    bella.pop("removed_custodian_user_ids")
    bella["archived_at"] = "2026-11-01T00:00:00+00:00"   # an archived horse's request leaves the queue
    assert queue(MANAGER) == []


def test_a_close_racing_a_review_never_overwrites_it(on, monkeypatch):
    db = _db()
    req = _temporary(db, _day(-4), _day(-1), rid="req-race-01")
    stale = dict(next(r for r in db[cor.COLLECTION].rows if r["id"] == req["id"]))   # what the withdraw read
    reviewed = _client(db, MANAGER).post(f"{URL}/{req['id']}/end-review",
                                         json={"outcome": "no_change", "note": "Nothing to change"})
    assert reviewed.status_code == 200
    real = cor._visible

    async def read_before_the_review(*args, **kwargs):
        _row, horse, lead, mine = await real(*args, **kwargs)
        return stale, horse, lead, mine
    monkeypatch.setattr(cor, "_visible", read_before_the_review)
    r = _client(db, OWNER).post(f"{URL}/{req['id']}/withdraw")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "care_request_changed"   # never written over
    row = next(r for r in db[cor.COLLECTION].rows if r["id"] == req["id"])
    assert row["status"] == "submitted" and row["status_history"][-1]["status"] == "end_reviewed"


def test_an_older_request_without_a_history_keeps_its_submission(on):
    db = _db()
    req = _temporary(db, _day(-4), _day(-1), rid="req-old-01")
    row = next(r for r in db[cor.COLLECTION].rows if r["id"] == req["id"])
    row.pop("status_history")   # written before the history was kept (#796)
    r = _client(db, MANAGER).post(f"{URL}/{req['id']}/end-review", json={"outcome": "no_change", "note": "Fine"})
    assert r.status_code == 200, r.text
    assert [e["status"] for e in r.json()["request"]["status_history"]] == ["submitted", "end_reviewed"]


def test_the_queue_finds_an_end_in_the_furthest_ahead_zone_by_its_own_day(on):
    import asyncio
    db = _db()
    # Kiritimati is UTC+14: at 11:00 UTC on 20 Nov it is already 21 Nov there, so a change ending 20 Nov has ended.
    _temporary(db, "2026-11-10", "2026-11-20", rid="req-kiri-01", tz="Pacific/Kiritimati")
    _temporary(db, "2026-11-10", "2026-11-20", rid="req-lax-001", tz="America/Los_Angeles")   # still 20 Nov there
    at = datetime(2026, 11, 20, 11, 0, tzinfo=timezone.utc)
    rows = asyncio.run(cor.review_required_for(db, user=MANAGER, barn_id="barn-1", now=at))
    assert [r["temporary"]["timezone"] for r in rows] == ["Pacific/Kiritimati"]
