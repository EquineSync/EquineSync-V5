"""FF-29-R002: each recipient's notification email follows the quiet hours that
apply to them (their own, in their own time zone, or the barn's), with the
deferral recorded, a critical event alone bypassing it, and each email sent
once however the window falls.

Real Mongo, private database, behind COMMS_FEATURES=recipient_quiet_hours
with dispatch_ledger (the ledger keeps each recipient's state).
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import motor.motor_asyncio
import pytest
from fastapi import FastAPI

import notifications as N
from core import recipient_quiet_hours as rqh

NOW = datetime(2026, 10, 27, 23, 30, tzinfo=timezone.utc)
ON = "dispatch_ledger,recipient_quiet_hours"


@pytest.fixture
def clock(monkeypatch):
    state = {"now": NOW}
    monkeypatch.setattr(N, "_now", lambda: state["now"])
    # The barn-wide hold (switch off) reads the barn clock, not N._now: freeze
    # it too, or its window holds only when the run happens to fall inside it.
    from core import barn_clock
    real_state = barn_clock.quiet_hours_state
    monkeypatch.setattr(barn_clock, "quiet_hours_state",
                        lambda settings, now=None: real_state(settings, now or state["now"]))
    return state


def _scenario(callback):
    async def run():
        client = motor.motor_asyncio.AsyncIOMotorClient(os.environ["MONGO_URL"])
        tag = uuid.uuid4().hex[:8]
        db = client[f"{os.environ.get('DB_NAME', 'equinesync_test')}_rqh_{tag}"]
        barn = f"barn_{tag}"
        await db.barns.insert_one({"id": barn, "name": "Cedar", "timezone": "UTC", "quiet_hours_enabled": False})
        for who in ("night", "day"):
            await db.users.insert_one({"id": f"{who}_{tag}", "barn_id": barn, "role": "barn_manager",
                                       "email": f"{who}_{tag}@example.com", "full_name": who.title()})
        sent = []

        async def fake_email(_db, uid, event, _mailer, to_email=None):
            sent.append(uid)
            return "accepted"
        real = N._deliver_email
        N._deliver_email = fake_email
        try:
            await callback(db, tag, sent)
        finally:
            N._deliver_email = real
            await client.drop_database(db.name)
            client.close()
    asyncio.run(run())


def _event(tag, priority=None, **extra):
    snap = {"title": "Evening bute"}
    if priority:
        snap["priority"] = priority
    return {"id": f"ev_{uuid.uuid4().hex[:8]}", "tenant_id": "default", "barn_id": f"barn_{tag}",
            "event_type": "task.skipped", "category": "medication", "occurred_at": NOW.isoformat(), "payload_snapshot": snap, **extra}


async def _own(db, uid, start="22:00", end="06:00", tz="UTC"):
    await db.notification_preferences.update_one({"user_id": uid}, {"$set": {"user_id": uid, "quiet_hours": {
        "source": "own", "enabled": True, "start": start, "end": end, "timezone": tz}}}, upsert=True)


async def _delivery(db, ev, uid):
    return await db[N.DELIVERY_COLLECTION].find_one({"_id": N._delivery_key(ev["id"], uid, "email")}, {"_id": 0})


def test_a_recipient_in_their_own_quiet_hours_waits_while_the_others_are_sent(monkeypatch, clock):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        await _own(db, f"night_{tag}")                     # 22:00 to 06:00 UTC; it is 23:30
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        assert sent == [f"day_{tag}"]
        night = await _delivery(db, ev, f"night_{tag}")
        assert night["state"] == N.EMAIL_DEFERRED and night["reason"] == "quiet_hours" and night["classification"] == "routine"
        assert night["window"] == {"source": "own", "start": "22:00", "end": "06:00", "timezone": "UTC",
                                   "until": "2026-10-28T06:00:00+00:00"}
        row = await db.task_events.find_one({"id": ev["id"]}, {"_id": 0})
        assert "dispatched_at" not in row and row["hold_until"] == "2026-10-28T06:00:00+00:00"
        assert row["channel_outcomes"]["email"] == {N.EMAIL_DEFERRED: 1, N.EMAIL_ACCEPTED: 1}
        # Both inbox rows went at once; quiet hours never hold the inbox.
        assert await db.notifications.count_documents({"event_id": ev["id"]}) == 2

        await N.drain_once(db)                            # still quiet: nothing is due
        assert sent == [f"day_{tag}"]
        clock["now"] = datetime(2026, 10, 28, 6, 1, tzinfo=timezone.utc)
        await N.drain_once(db)
        assert sent == [f"day_{tag}", f"night_{tag}"]     # each once
        night = await _delivery(db, ev, f"night_{tag}")
        assert night["state"] == N.EMAIL_ACCEPTED and night["window"]["until"] == "2026-10-28T06:00:00+00:00"
        row = await db.task_events.find_one({"id": ev["id"]}, {"_id": 0})
        assert row["dispatched_at"] and await db.notifications.count_documents({"event_id": ev["id"]}) == 2
        await N.drain_once(db)
        assert sent == [f"day_{tag}", f"night_{tag}"]
    _scenario(check)


def test_a_recipient_following_the_barn_is_held_by_the_barns_window(monkeypatch, clock):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        await db.barns.update_one({"id": f"barn_{tag}"}, {"$set": {
            "quiet_hours_enabled": True, "quiet_hours_start": "21:00", "quiet_hours_end": "06:30", "timezone": "UTC"}})
        await _own(db, f"day_{tag}", start="01:00", end="02:00")  # their own window is not now
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        assert sent == [f"day_{tag}"]
        night = await _delivery(db, ev, f"night_{tag}")
        assert night["window"]["source"] == "barn" and night["window"]["until"] == "2026-10-28T06:30:00+00:00"
    _scenario(check)


def test_a_critical_event_is_sent_through_quiet_hours_and_says_why(monkeypatch, clock):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        await _own(db, f"night_{tag}")
        ev = _event(tag, priority="critical")
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        assert sorted(sent) == sorted([f"day_{tag}", f"night_{tag}"])
        night = await _delivery(db, ev, f"night_{tag}")
        assert night["state"] == N.EMAIL_ACCEPTED and night["classification"] == "critical"
        assert night["quiet_hours"] == "bypassed_critical"
    _scenario(check)


def test_a_recipient_in_another_time_zone_follows_their_own_clock(monkeypatch, clock):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        # 23:30 UTC is 19:30 in New York: outside a 21:00 to 06:00 New York window.
        await _own(db, f"night_{tag}", start="21:00", end="06:00", tz="America/New_York")
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        assert sorted(sent) == sorted([f"day_{tag}", f"night_{tag}"])
    _scenario(check)


@pytest.mark.parametrize("features", ["dispatch_ledger", "recipient_quiet_hours"])
def test_switched_off_the_barn_wide_hold_is_unchanged(monkeypatch, clock, features):
    monkeypatch.setenv("COMMS_FEATURES", features)

    async def check(db, tag, sent):
        await _own(db, f"night_{tag}")                    # ignored while off
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        assert sorted(sent) == sorted([f"day_{tag}", f"night_{tag}"])
        assert await db[N.DELIVERY_COLLECTION].count_documents({"state": N.EMAIL_DEFERRED}) == 0
        # And the barn's own window still holds every email, as before.
        await db.barns.update_one({"id": f"barn_{tag}"}, {"$set": {
            "quiet_hours_enabled": True, "quiet_hours_start": "21:00", "quiet_hours_end": "06:30"}})
        ev2 = _event(tag)
        await db.task_events.insert_one(dict(ev2))
        await N.drain_once(db)
        row = await db.task_events.find_one({"id": ev2["id"]}, {"_id": 0})
        assert row["held_channels"] == ["email"] and "dispatched_at" not in row
    _scenario(check)


def test_a_deferral_never_replaces_an_email_already_sent(monkeypatch, clock):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        ev = _event(tag)
        uid = f"night_{tag}"
        await db[N.DELIVERY_COLLECTION].insert_one({"_id": N._delivery_key(ev["id"], uid, "email"), "event_id": ev["id"],
                                                    "user_id": uid, "channel": "email", "state": N.EMAIL_ACCEPTED})
        settings = rqh.effective({"quiet_hours": {"source": "own", "enabled": True, "start": "22:00", "end": "06:00",
                                                  "timezone": "UTC"}}, {})
        until = rqh.hold_until(settings, NOW)
        assert await N._defer_email(db, ev, {"user_id": uid}, settings, until) is False
        assert (await _delivery(db, ev, uid))["state"] == N.EMAIL_ACCEPTED
    _scenario(check)


def test_the_preview_shows_the_spring_forward_and_fall_back_rule():
    spring = rqh.preview({"quiet_hours_enabled": True, "quiet_hours_start": "02:30", "quiet_hours_end": "06:00",
                          "timezone": "America/New_York", "source": "own"},
                         now=datetime(2027, 3, 13, 12, 0, tzinfo=timezone.utc), days=3)
    assert spring["rule"] == rqh.DST_RULE and spring["timezone"] == "America/New_York"
    # 13 March's window ended at 06:00 local, before "now", so the first shown is
    # 14 March 2027, when 02:30 does not exist.
    night = spring["windows"][0]
    assert night["starts_at"] == "2027-03-14T07:30:00+00:00" and night["adjusted"] == ["moved_forward_spring"]
    assert spring["windows"][1]["adjusted"] == [] and spring["windows"][1]["starts_at"] == "2027-03-15T06:30:00+00:00"
    assert len(spring["windows"]) == 3
    fall = rqh.preview({"quiet_hours_enabled": True, "quiet_hours_start": "01:30", "quiet_hours_end": "05:00",
                        "timezone": "America/New_York", "source": "own"},
                       now=datetime(2027, 11, 6, 12, 0, tzinfo=timezone.utc), days=2)
    night = fall["windows"][0]                            # 7 November 2027: 01:30 happens twice
    assert night["starts_at"] == "2027-11-07T05:30:00+00:00" and night["adjusted"] == ["first_of_repeated_fall"]
    off = rqh.preview({"quiet_hours_enabled": False, "source": "barn", "timezone": "UTC"})
    assert off["windows"] == [] and off["rule"] == rqh.DST_RULE


def test_a_window_crossing_midnight_ends_the_next_morning():
    settings = {"quiet_hours_enabled": True, "quiet_hours_start": "22:00", "quiet_hours_end": "06:00", "timezone": "UTC"}
    assert rqh.hold_until(settings, NOW) == datetime(2026, 10, 28, 6, 0, tzinfo=timezone.utc)
    assert rqh.hold_until(settings, datetime(2026, 10, 28, 3, 0, tzinfo=timezone.utc)) == datetime(2026, 10, 28, 6, 0, tzinfo=timezone.utc)
    assert rqh.hold_until(settings, datetime(2026, 10, 28, 12, 0, tzinfo=timezone.utc)) is None


@pytest.mark.parametrize("body,status", [
    ({"source": "own", "enabled": True, "start": "22:00", "end": "06:00", "timezone": "Mars/Base"}, 422),
    ({"source": "own", "enabled": True, "start": "22:00", "end": "22:00", "timezone": "UTC"}, 422),
    ({"source": "own", "enabled": True, "start": "25:00", "end": "06:00", "timezone": "UTC"}, 422),
    ({"source": "elsewhere"}, 422),
])
def test_a_bad_choice_is_refused(monkeypatch, body, status):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        api = await _api(db, tag)
        async with api:
            r = await api.put("/api/notifications/quiet-hours", json=body)
            assert r.status_code == status, r.text
        assert await db.notification_preferences.count_documents({"quiet_hours": {"$exists": True}}) == 0
    _scenario(check)


async def _api(db, tag):
    app = FastAPI()
    user = {"id": f"night_{tag}", "barn_id": f"barn_{tag}", "role": "barn_manager"}
    app.include_router(N.build_router(db, lambda: user, include_sms_webhooks=False), prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def test_a_recipient_chooses_their_own_window_and_sees_the_coming_windows(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        async with await _api(db, tag) as api:
            first = await api.get("/api/notifications/quiet-hours")
            assert first.status_code == 200 and first.json()["choice"] == {"source": "barn"}
            assert first.json()["preview"]["source"] == "barn" and first.json()["preview"]["windows"] == []
            r = await api.put("/api/notifications/quiet-hours", json={
                "source": "own", "enabled": True, "start": "21:30", "end": "07:00", "timezone": "Europe/London"})
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["choice"]["source"] == "own" and body["choice"]["timezone"] == "Europe/London"
            assert body["preview"]["source"] == "own" and len(body["preview"]["windows"]) == rqh.PREVIEW_DAYS
            assert body["preview"]["rule"] == rqh.DST_RULE
            # Preferences saved elsewhere keep the choice.
            saved = await api.put("/api/notifications/preferences", json={
                "email_enabled": True, "inbox_rules": {"task.skipped": ["*"]}, "email_rules": {"task.skipped": ["medication"]}})
            assert saved.status_code == 200, saved.text
            again = await api.get("/api/notifications/quiet-hours")
            assert again.json()["choice"]["start"] == "21:30"
            back = await api.put("/api/notifications/quiet-hours", json={"source": "barn"})
            assert back.json()["choice"]["source"] == "barn" and "start" not in back.json()["choice"]
            # A stored "barn" choice follows the barn's window, not an empty one of its own.
            await db.barns.update_one({"id": f"barn_{tag}"}, {"$set": {
                "quiet_hours_enabled": True, "quiet_hours_start": "21:00", "quiet_hours_end": "06:30"}})
            followed = (await api.get("/api/notifications/quiet-hours")).json()["preview"]
            assert followed["source"] == "barn" and followed["enabled"] is True and followed["windows"]
    _scenario(check)


def test_switched_off_the_routes_are_absent(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "dispatch_ledger")

    async def check(db, tag, sent):
        async with await _api(db, tag) as api:
            assert (await api.get("/api/notifications/quiet-hours")).status_code == 404
            assert (await api.put("/api/notifications/quiet-hours", json={"source": "barn"})).status_code == 404
    _scenario(check)


def test_the_event_comes_back_at_the_earliest_deferred_recipients_end(monkeypatch, clock):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        await _own(db, f"night_{tag}", start="22:00", end="06:00")
        await _own(db, f"day_{tag}", start="23:00", end="04:00")
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        assert sent == []
        row = await db.task_events.find_one({"id": ev["id"]}, {"_id": 0})
        assert row["hold_until"] == "2026-10-28T04:00:00+00:00"
        clock["now"] = datetime(2026, 10, 28, 4, 30, tzinfo=timezone.utc)
        await N.drain_once(db)
        assert sent == [f"day_{tag}"]
        assert (await db.task_events.find_one({"id": ev["id"]}, {"_id": 0}))["hold_until"] == "2026-10-28T06:00:00+00:00"
    _scenario(check)


# Review findings (27 Oct): dispatch follows the same DST rule as the preview,
# the attempt cap and dropped recipients close deferrals, and every send
# records its classification and quiet-hours outcome.

NY = lambda start, end: {"quiet_hours_enabled": True, "quiet_hours_start": start, "quiet_hours_end": end,
                         "timezone": "America/New_York", "source": "own"}


@pytest.mark.parametrize("settings,now,expected", [
    # Fall back: 01:45 is the first occurrence (05:45Z); at the second 01:10 the window is over.
    (NY("21:00", "01:45"), datetime(2026, 11, 1, 6, 10, tzinfo=timezone.utc), None),
    (NY("21:00", "01:45"), datetime(2026, 11, 1, 5, 30, tzinfo=timezone.utc), datetime(2026, 11, 1, 5, 45, tzinfo=timezone.utc)),
    # Spring forward: a 02:30 start begins at 03:30 EDT (07:30Z), so 03:10 is not yet quiet.
    (NY("02:30", "05:00"), datetime(2027, 3, 14, 7, 10, tzinfo=timezone.utc), None),
    (NY("02:30", "05:00"), datetime(2027, 3, 14, 7, 40, tzinfo=timezone.utc), datetime(2027, 3, 14, 9, 0, tzinfo=timezone.utc)),
    # Spring forward: a 02:30 end holds until 03:30 EDT.
    (NY("22:00", "02:30"), datetime(2027, 3, 14, 7, 10, tzinfo=timezone.utc), datetime(2027, 3, 14, 7, 30, tzinfo=timezone.utc)),
])
def test_dispatch_holds_exactly_what_the_preview_shows_across_dst(settings, now, expected):
    assert rqh.hold_until(settings, now) == expected
    shown = rqh.preview(settings, now=now, days=2)["windows"]
    inside = [w for w in shown if w["starts_at"] <= now.isoformat() < w["ends_at"]]
    assert (inside[0]["ends_at"] if inside else None) == (expected.isoformat() if expected else None)


def test_the_preview_shows_a_window_already_under_way_and_drops_ended_ones():
    settings = {"quiet_hours_enabled": True, "quiet_hours_start": "22:00", "quiet_hours_end": "06:00", "timezone": "UTC", "source": "own"}
    shown = rqh.preview(settings, now=datetime(2026, 10, 28, 3, 0, tzinfo=timezone.utc), days=2)["windows"]
    assert shown[0]["starts_at"] == "2026-10-27T22:00:00+00:00" and len(shown) == 2
    noon = rqh.preview({**settings, "quiet_hours_start": "12:00", "quiet_hours_end": "13:00"},
                       now=datetime(2026, 10, 28, 14, 0, tzinfo=timezone.utc), days=1)["windows"]
    assert noon[0]["starts_at"] == "2026-10-29T12:00:00+00:00" and len(noon) == 1


def test_a_barn_with_quiet_hours_on_but_no_times_uses_the_clocks_defaults():
    settings = rqh.effective({}, {"quiet_hours_enabled": True, "timezone": "UTC"})
    assert (settings["quiet_hours_start"], settings["quiet_hours_end"]) == ("21:00", "06:30")
    assert rqh.hold_until(settings, NOW) == datetime(2026, 10, 28, 6, 30, tzinfo=timezone.utc)
    assert rqh.preview(settings, now=NOW)["windows"]


def test_an_email_sent_at_once_records_its_classification_and_quiet_hours_outcome(monkeypatch, clock):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        await _own(db, f"night_{tag}")
        ev = _event(tag, priority="critical")
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        day = await _delivery(db, ev, f"day_{tag}")
        assert (day["classification"], day["quiet_hours"]) == ("critical", "outside_window")
        night = await _delivery(db, ev, f"night_{tag}")
        assert (night["classification"], night["quiet_hours"]) == ("critical", "bypassed_critical")
        routine = _event(tag)
        await db.task_events.insert_one(dict(routine))
        await N.drain_once(db)
        day = await _delivery(db, routine, f"day_{tag}")
        assert (day["state"], day["classification"], day["quiet_hours"]) == (N.EMAIL_ACCEPTED, "routine", "outside_window")
    _scenario(check)


def test_a_recipient_who_turns_email_off_while_deferred_is_closed_not_left_waiting(monkeypatch, clock):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        await _own(db, f"night_{tag}")
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        await db.notification_preferences.update_one({"user_id": f"night_{tag}"}, {"$set": {"email_enabled": False}})
        clock["now"] = datetime(2026, 10, 28, 6, 1, tzinfo=timezone.utc)
        await N.drain_once(db)
        assert sent == [f"day_{tag}"]
        night = await _delivery(db, ev, f"night_{tag}")
        assert (night["state"], night["closed_reason"]) == (N.EMAIL_NOT_SENT, "no_longer_a_recipient")
        assert night["window"]["until"] == "2026-10-28T06:00:00+00:00"   # the deferral evidence stays
        assert (await db.task_events.find_one({"id": ev["id"]}, {"_id": 0}))["dispatched_at"]
    _scenario(check)



@pytest.mark.parametrize("lost", [
    pytest.param({"account_status": "suspended"}, id="suspended"),
    pytest.param({"disabled": True}, id="account_ended"),
    pytest.param({"role": "rider"}, id="no_longer_staff"),
    pytest.param({"barn_id": "barn_elsewhere"}, id="left_the_barn"),
])
def test_a_recipient_who_loses_access_while_an_ordinary_task_notice_waits_is_closed_not_sent(monkeypatch, clock, lost):
    # FF-29-R004 C3: an ordinary (routine) task notice held for quiet hours is sent only to those who still have
    # access when the hold ends. The audience is resolved again then; one who lost it is closed, not mailed.
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        await _own(db, f"night_{tag}")
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        night = await _delivery(db, ev, f"night_{tag}")
        assert sent == [f"day_{tag}"] and (night["state"], night["classification"]) == (N.EMAIL_DEFERRED, "routine")
        await db.users.update_one({"id": f"night_{tag}"}, {"$set": lost})
        clock["now"] = datetime(2026, 10, 28, 6, 1, tzinfo=timezone.utc)
        await N.drain_once(db)
        await N.drain_once(db)
        assert sent == [f"day_{tag}"]
        night = await _delivery(db, ev, f"night_{tag}")
        assert (night["state"], night["closed_reason"]) == (N.EMAIL_NOT_SENT, "no_longer_a_recipient")
        assert night["window"]["until"] == "2026-10-28T06:00:00+00:00"   # the deferral evidence stays
        assert (await db.task_events.find_one({"id": ev["id"]}, {"_id": 0}))["dispatched_at"]
    _scenario(check)

def test_errors_before_a_deferral_do_not_count_against_the_passes_after_it(monkeypatch, clock):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        await _own(db, f"night_{tag}")
        ev = _event(tag, dispatch_attempts=N.MAX_DISPATCH_ATTEMPTS - 1)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        assert (await db.task_events.find_one({"id": ev["id"]}, {"_id": 0}))["dispatch_attempts"] == 0
        real = N._dispatch_event

        async def fail_once(db_, event, mailer):
            N._dispatch_event = real
            raise RuntimeError("transient")
        clock["now"] = datetime(2026, 10, 28, 6, 1, tzinfo=timezone.utc)
        N._dispatch_event = fail_once
        try:
            await N.drain_once(db)                      # one error: not the cap any more
        finally:
            N._dispatch_event = real
        await N.drain_once(db)
        assert sent == [f"day_{tag}", f"night_{tag}"]
    _scenario(check)


def test_an_event_that_reaches_the_attempt_cap_closes_its_deferrals(monkeypatch, clock):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        await _own(db, f"night_{tag}")
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        await db.task_events.update_one({"id": ev["id"]}, {"$set": {"dispatch_attempts": N.MAX_DISPATCH_ATTEMPTS - 1}})
        real = N._dispatch_event

        async def fail(db_, event, mailer):
            raise RuntimeError("provider down")
        clock["now"] = datetime(2026, 10, 28, 6, 1, tzinfo=timezone.utc)
        N._dispatch_event = fail
        try:
            await N.drain_once(db)
        finally:
            N._dispatch_event = real
        night = await _delivery(db, ev, f"night_{tag}")
        assert (night["state"], night["closed_reason"]) == (N.EMAIL_NOT_SENT, "dispatch_failed")
        assert (await db.task_events.find_one({"id": ev["id"]}, {"_id": 0}))["dispatched_channels"] == ["error"]
    _scenario(check)


def test_a_spring_forward_skip_that_swallows_a_short_window_leaves_no_window_that_night():
    settings = NY("02:30", "03:15")
    shown = rqh.preview(settings, now=datetime(2027, 3, 13, 12, 0, tzinfo=timezone.utc), days=2)
    assert shown["skipped_nights"] == ["Sun 14 Mar"]
    assert all(w["starts_at"] < w["ends_at"] for w in shown["windows"]) and shown["windows"][0]["starts_at"].startswith("2027-03-15")
    assert rqh.hold_until(settings, datetime(2027, 3, 14, 7, 20, tzinfo=timezone.utc)) is None
    assert "no quiet hours" in rqh.DST_RULE
    after = rqh.preview(settings, now=datetime(2027, 3, 15, 12, 0, tzinfo=timezone.utc), days=2)
    assert after["skipped_nights"] == []                  # a skipped night that has passed is not listed


def test_a_deferred_recipient_held_on_a_later_pass_is_recorded_as_held(monkeypatch, clock):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        from core import minor_communication
        await _own(db, f"night_{tag}")
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        real = minor_communication.resolve_delivery_recipients

        async def now_held(*args, **kwargs):
            out = await real(*args, **kwargs)
            out["deliveries"] = [d for d in out["deliveries"] if d["user_id"] != f"night_{tag}"]
            out["held"] = [*(out.get("held") or []), {"user_id": f"night_{tag}", "reason": "minor_contact_restricted"}]
            return out
        monkeypatch.setattr(minor_communication, "resolve_delivery_recipients", now_held)
        clock["now"] = datetime(2026, 10, 28, 6, 1, tzinfo=timezone.utc)
        await N.drain_once(db)
        night = await _delivery(db, ev, f"night_{tag}")
        assert (night["state"], night["reason"]) == (N.EMAIL_HELD, "minor_contact_restricted")
        assert sent == [f"day_{tag}"]
    _scenario(check)


def test_an_email_that_could_not_be_deferred_says_it_was_inside_the_window(monkeypatch, clock):
    monkeypatch.setenv("COMMS_FEATURES", ON)

    async def check(db, tag, sent):
        await _own(db, f"night_{tag}")

        async def lost_race(*args, **kwargs):
            return False
        monkeypatch.setattr(N, "_defer_email", lost_race)
        ev = _event(tag)
        await db.task_events.insert_one(dict(ev))
        await N.drain_once(db)
        night = await _delivery(db, ev, f"night_{tag}")
        assert night["quiet_hours"] == "inside_window_not_deferred"
    _scenario(check)
