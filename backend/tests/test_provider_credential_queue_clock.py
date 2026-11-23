"""A waiting provider credential is overdue after 3 working days (founder, Q24-2, 15 Nov 2026: "Q24-2 3").

core/working_days counts Monday to Friday in the platform's default zone (America/New_York), each working day 24 hours
of wall-clock time; the credential queue gives each waiting claim its age and an overdue flag, oldest first; and
core/provider_credential_queue_notices sends each decider one in-app notice a day while anything waits.

Real application and test DB; the privileged session is stubbed as in test_provider_credentials.py."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

import test_provider_credentials as tpc
from core import provider_credential_queue_notices as qn
from core import working_days as wd

NY = ZoneInfo("America/New_York")


def ny(*args):
    return datetime(*args, tzinfo=NY)


# ---- working days ---------------------------------------------------------------------------------------------------

def test_three_full_working_days_is_the_edge():
    mon = ny(2026, 11, 9, 10, 0)   # a Monday
    assert wd.working_days_between(mon, ny(2026, 11, 12, 10, 0)) == 3
    assert not wd.is_overdue(mon, ny(2026, 11, 12, 10, 0), 3)            # exactly 3: not yet
    assert wd.is_overdue(mon, ny(2026, 11, 12, 10, 1), 3)                # a minute more: overdue


def test_a_weekend_does_not_count():
    fri = ny(2026, 11, 13, 10, 0)
    assert wd.working_days_between(fri, ny(2026, 11, 16, 10, 0)) == 1   # Fri to Mon: one working day
    assert not wd.is_overdue(fri, ny(2026, 11, 18, 10, 0), 3)           # Wed: exactly 3
    assert wd.is_overdue(fri, ny(2026, 11, 18, 10, 1), 3)


def test_days_turn_at_midnight_in_new_york_not_utc():
    # Friday 23:30 to Monday 00:30, New York time: half an hour of Friday and half an hour of Monday.
    seconds = wd.working_seconds_between(ny(2026, 11, 13, 23, 30), ny(2026, 11, 16, 0, 30))
    assert seconds == 60 * 60


def test_a_clock_change_does_not_shorten_a_day():
    """US clocks only change on a Sunday, which never counts, so the rule is shown in a zone whose clocks changed on a
    weekday: Tehran went forward at midnight on Monday 22 Mar 2021 (a 23-hour day). From Sunday noon to Tuesday noon
    is 47 real hours; Sunday doesn't count, Monday counts 24 wall-clock hours and Tuesday morning 12."""
    tehran = ZoneInfo("Asia/Tehran")
    start, end = datetime(2021, 3, 21, 12, 0, tzinfo=tehran), datetime(2021, 3, 23, 12, 0, tzinfo=tehran)
    utc = timezone.utc
    assert (end.astimezone(utc) - start.astimezone(utc)).total_seconds() == 47 * 60 * 60   # an hour short in real time
    assert wd.working_seconds_between(start, end, tz="Asia/Tehran") == 36 * 60 * 60


def test_a_naive_time_is_read_as_utc():
    naive_utc = datetime(2026, 11, 9, 15, 0)   # 10:00 in New York
    assert wd.working_days_between(naive_utc, ny(2026, 11, 12, 10, 0)) == 3


def test_nothing_or_backwards_is_zero():
    assert wd.working_seconds_between(None, ny(2026, 11, 9)) == 0
    assert wd.working_seconds_between(ny(2026, 11, 10), ny(2026, 11, 9)) == 0


# ---- the queue ------------------------------------------------------------------------------------------------------

@pytest.fixture
def step_ups(monkeypatch):
    monkeypatch.setattr(tpc.privileged_session, "enforce", lambda user: {"ok": True})
    monkeypatch.setattr(tpc.privileged_session, "touch_activity", lambda user, db=None: None)
    monkeypatch.setattr(tpc.privileged_session, "enforce_step_up", lambda user, now=None: {"ok": True})


def test_the_queue_shows_each_waiting_claims_age_and_puts_the_oldest_first(client, isolated_app_database,
                                                                           monkeypatch, step_ups):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    fresh = tpc.claim(client).json()["id"]
    old = tpc.claim(client, body={**tpc.CLAIM, "license_number": "SYN-0002"}).json()["id"]
    db.provider_credentials.update_one({"id": old}, {"$set": {
        "created_at": (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()}})
    got = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H())
    assert got.status_code == 200, got.text
    body = got.json()
    assert [r["id"] for r in body["items"]] == [old, fresh]
    first, second = body["items"]
    assert first["overdue"] is True and first["working_days_waiting"] >= 9
    assert second["overdue"] is False and second["working_days_waiting"] == 0
    assert first["waiting_since"] and body["overdue_after_working_days"] == 3


def test_the_queue_orders_by_when_each_claim_went_back_to_waiting(client, isolated_app_database, monkeypatch,
                                                                   step_ups):
    """A claim sent long ago that went back to waiting an hour ago (``waiting_since``, set when it is answered, C3)
    waits behind one sent five days ago, and its age counts from the hour ago."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    early = tpc.claim(client).json()["id"]
    later = tpc.claim(client, body={**tpc.CLAIM, "license_number": "SYN-0002"}).json()["id"]
    db.provider_credentials.update_one({"id": early}, {"$set": {"created_at": (now - timedelta(days=10)).isoformat(),
                                                               "waiting_since": (now - timedelta(hours=1)).isoformat()}})
    db.provider_credentials.update_one({"id": later}, {"$set": {"created_at": (now - timedelta(days=5)).isoformat()}})
    items = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    assert [r["id"] for r in items] == [later, early]
    assert items[1]["working_days_waiting"] == 0 and items[1]["overdue"] is False


def test_an_unreadable_waiting_time_never_breaks_the_queue_or_the_notice(client, isolated_app_database, monkeypatch,
                                                                         step_ups):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    good = tpc.claim(client).json()["id"]
    bad = tpc.claim(client, body={**tpc.CLAIM, "license_number": "SYN-0002"}).json()["id"]
    db.provider_credentials.update_one({"id": bad}, {"$set": {"waiting_since": "not a time"}})
    got = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H())
    assert got.status_code == 200, got.text
    items = got.json()["items"]
    assert [r["id"] for r in items] == [good, bad]                     # sorted last
    assert items[1]["working_days_waiting"] is None and items[1]["overdue"] is False
    told = _tick(datetime.now(timezone.utc))                # the notice, with the unreadable time still stored
    assert told["waiting"] == 2 and told["overdue"] == 0    # counted as waiting, never as overdue
    assert told["sent"] >= 1 and _notices(db)              # and the notice was written
    db.provider_credentials.update_one({"id": bad}, {"$set": {"waiting_since": datetime(2026, 11, 2, 9, 0)}})
    assert client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).status_code == 200   # a stored datetime
    assert _tick(datetime.now(timezone.utc) + timedelta(days=1))["waiting"] == 2


def test_a_decided_claim_has_no_age(client, isolated_app_database, monkeypatch, step_ups):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    cid = tpc.claim(client).json()["id"]
    assert tpc.decide(client, cid, "reject", 0, reason="No match").status_code == 200
    [row] = client.get("/api/admin/provider-credentials?status=rejected", headers=tpc.ADMIN_H()).json()["items"]
    assert row["working_days_waiting"] is None and row["overdue"] is False and row["waiting_since"] is None


# ---- the daily notice -----------------------------------------------------------------------------------------------

def _tick(now):
    async def go():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await qn.run_tick(motor[os.environ["DB_NAME"]], now=now)
        finally:
            motor.close()
    return asyncio.run(go())


def _admins(db):
    for uid, role in (("q-super", "super_admin"), ("q-platform", "platform_admin"), ("q-support", "support_admin")):
        db.users.insert_one({"id": uid, "role": "admin", "platform_role": role, "account_status": "active",
                             "email": f"{uid}@example.invalid"})


def _notices(db):
    return sorted(n["user_id"] for n in db.notifications.find({"event_type": qn.EVENT_TYPE}))


def test_nothing_is_sent_while_the_switch_is_off_or_nothing_waits(isolated_app_database, monkeypatch):
    db = isolated_app_database
    _admins(db)
    monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    assert _tick(ny(2026, 11, 16, 9, 0))["skipped"] == "switch_off"
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    assert _tick(ny(2026, 11, 16, 9, 0))["skipped"] == "empty"
    assert _notices(db) == []


class _UntouchableDb:
    """A database stand-in that fails on any use, so a tick that touches the database at all fails the test."""

    def __getattr__(self, name):
        raise AssertionError(f"the tick touched the database ({name}) with the credentials switch off")

    def __getitem__(self, name):
        raise AssertionError(f"the tick touched the database ([{name!r}]) with the credentials switch off")


@pytest.mark.parametrize("features", [None, "", "directory", "visit_requests,directory"])
def test_with_the_switch_off_the_hourly_tick_returns_before_touching_the_database(monkeypatch, features):
    """The hourly loop runs live whenever DISABLE_PROVIDER_CREDENTIAL_QUEUE_NOTICES is unset, credentials switch or not:
    with PROVIDER_FEATURES not naming credentials, run_tick answers before any read or write, through the handle it is
    given or the application's own (core.db.db)."""
    monkeypatch.setattr("core.db.db", _UntouchableDb())
    if features is None:
        monkeypatch.delenv("PROVIDER_FEATURES", raising=False)
    else:
        monkeypatch.setenv("PROVIDER_FEATURES", features)
    outcome = asyncio.run(qn.run_tick(_UntouchableDb(), now=ny(2026, 11, 16, 9, 0)))
    assert outcome == {"skipped": "switch_off", "sent": 0}


def test_each_decider_is_told_once_a_day_and_support_admins_are_not(isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = isolated_app_database
    _admins(db)
    monday = ny(2026, 11, 16, 9, 0)
    db.provider_credentials.insert_many([
        {"id": "q-c1", "status": "pending_review", "created_at": ny(2026, 11, 9, 9, 0).isoformat()},   # overdue
        {"id": "q-c2", "status": "pending_review", "created_at": ny(2026, 11, 16, 8, 0).isoformat()},
        {"id": "q-c3", "status": "verified", "created_at": ny(2026, 11, 1, 8, 0).isoformat()}])
    first = _tick(monday)
    assert first["sent"] == 2 and first["waiting"] == 2 and first["overdue"] == 1
    assert _notices(db) == ["q-platform", "q-super"]
    note = db.notifications.find_one({"user_id": "q-super", "event_type": qn.EVENT_TYPE})
    assert note["title"] == "2 provider credentials waiting for review"
    assert note["summary"] == "1 of them is overdue: waiting more than 3 working days."
    assert note["link"] == "/admin/portal/credentials"
    assert _tick(monday + timedelta(hours=5))["sent"] == 0              # later the same day: nothing new
    assert _tick(monday + timedelta(days=1))["sent"] == 2              # the next day: once more each
    assert len(_notices(db)) == 4


def test_a_disabled_decider_is_not_told_and_one_claim_reads_in_the_singular(isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = isolated_app_database
    _admins(db)
    db.users.update_one({"id": "q-super"}, {"$set": {"disabled": True}})
    db.provider_credentials.insert_one({"id": "q-c1", "status": "pending_review",
                                        "created_at": ny(2026, 11, 9, 9, 0).isoformat()})
    assert _tick(ny(2026, 11, 16, 9, 0))["sent"] == 1
    assert _notices(db) == ["q-platform"]
    note = db.notifications.find_one({"user_id": "q-platform", "event_type": qn.EVENT_TYPE})
    assert note["title"] == "1 provider credential waiting for review"
    assert note["summary"] == "It is overdue: waiting more than 3 working days."


def test_a_failed_notice_frees_the_day_so_the_next_tick_tries_again(isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = isolated_app_database
    db.users.insert_one({"id": "q-platform", "role": "admin", "platform_role": "platform_admin",
                         "account_status": "active"})
    db.provider_credentials.insert_one({"id": "q-c1", "status": "pending_review",
                                        "created_at": ny(2026, 11, 16, 8, 0).isoformat()})
    from core import in_app_notices

    async def boom(*a, **k):
        raise RuntimeError("synthetic: notices unreachable")
    monkeypatch.setattr(in_app_notices, "update_one", boom)
    with pytest.raises(RuntimeError):
        _tick(ny(2026, 11, 16, 9, 0))
    assert db[qn.MARKERS].count_documents({}) == 0
    monkeypatch.undo()
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    assert _tick(ny(2026, 11, 16, 10, 0))["sent"] == 1



# ---- CodeRabbit on #1530 ------------------------------------------------------------------------------------------

def test_one_deciders_failed_notice_doesnt_stop_the_others(isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = isolated_app_database
    _admins(db)
    db.provider_credentials.insert_one({"id": "q-c1", "status": "pending_review",
                                        "created_at": ny(2026, 11, 16, 8, 0).isoformat()})
    from core import in_app_notices
    real = in_app_notices.update_one

    async def flaky(dbx, filt, update, **k):
        if update["$setOnInsert"].get("user_id") == "q-platform":   # the first decider the loop reaches (id order)
            raise RuntimeError("synthetic: this one fails")
        return await real(dbx, filt, update, **k)
    monkeypatch.setattr(in_app_notices, "update_one", flaky)
    with pytest.raises(RuntimeError, match="1 provider credential queue notice"):
        _tick(ny(2026, 11, 16, 9, 0))
    assert _notices(db) == ["q-super"]                                  # the decider after it was still told
    assert db[qn.MARKERS].count_documents({"user_id": "q-platform"}) == 0
    monkeypatch.setattr(in_app_notices, "update_one", real)
    assert _tick(ny(2026, 11, 16, 10, 0))["sent"] == 1                  # the next tick tells the one that failed
    assert _notices(db) == ["q-platform", "q-super"]


def test_a_cancelled_tick_frees_the_marker(isolated_app_database, monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = isolated_app_database
    db.users.insert_one({"id": "q-platform", "role": "admin", "platform_role": "platform_admin",
                         "account_status": "active"})
    db.provider_credentials.insert_one({"id": "q-c1", "status": "pending_review",
                                        "created_at": ny(2026, 11, 16, 8, 0).isoformat()})
    from core import in_app_notices

    async def cancelled(*a, **k):
        raise asyncio.CancelledError()
    monkeypatch.setattr(in_app_notices, "update_one", cancelled)
    with pytest.raises(asyncio.CancelledError):
        _tick(ny(2026, 11, 16, 9, 0))
    assert db[qn.MARKERS].count_documents({}) == 0


@pytest.mark.parametrize("earlier", [500, 5000])
def test_the_longest_waiting_claim_shows_even_past_the_first_500_created(client, isolated_app_database,
                                                                          monkeypatch, step_ups, earlier):
    """Many claims sent earlier but back to waiting an hour ago, and one sent later that has waited a week: the week-old
    wait is first, though it is the 501st (or 5001st) by created_at."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    db.provider_credentials.update_one({"id": target}, {"$set": {"created_at": (now - timedelta(days=7)).isoformat()}})
    db.provider_credentials.insert_many([{**base, "id": f"bulk-{n}", "license_key": f"bulk{n}",
                                          "created_at": (now - timedelta(days=30)).isoformat(),
                                          "waiting_since": (now - timedelta(hours=1)).isoformat()} for n in range(earlier)])
    items = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    assert len(items) == 500 and items[0]["id"] == target



@pytest.mark.parametrize("empty", ["", None, 0, False])
def test_an_empty_waiting_since_falls_back_to_created_at_in_the_database_order(client, isolated_app_database,
                                                                                monkeypatch, step_ups, empty):
    """500 newer claims whose waiting_since is empty wait from their own (recent) created_at, as pc.waiting_instant
    reads them, so an older claim that has waited a week still shows first (CodeRabbit on #1530)."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    db.provider_credentials.update_one({"id": target}, {"$set": {"created_at": (now - timedelta(days=7)).isoformat()}})
    db.provider_credentials.insert_many([{**base, "id": f"empty-{n}", "license_key": f"empty{n}",
                                          "created_at": (now - timedelta(hours=1)).isoformat(), "waiting_since": empty}
                                         for n in range(500)])
    items = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    assert len(items) == 500 and items[0]["id"] == target



@pytest.mark.parametrize("unreadable", ["!", "not a time", 12345, "2025-99-99", "2020-01-01xyz", "2020-01-01T10:00:00",
                                        True, ["2020-01-01"], "0000-01-01", "2026-02-30",
                                        "\x002026-01-01T10:00:00+00:00", "2026-01-01T24:00:00+00:00",
                                        "9999-12-31T23:00:00-05:00"])
def test_unreadable_waiting_times_never_push_a_readable_wait_out_of_the_500(client, isolated_app_database,
                                                                            monkeypatch, step_ups, unreadable):
    """500 claims sent a month ago whose waiting time can't be read, and one that has waited a week: the week-old wait
    is first and in the 500. In the database's own order "!", an impossible or malformed date, a naive time (no
    offset) and a number all sort before a readable ISO string; pc.waiting_instant reads each as unreadable and puts it
    last, and so does the database now (CodeRabbit and review on #1530)."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    db.provider_credentials.update_one({"id": target}, {"$set": {"created_at": (now - timedelta(days=7)).isoformat()}})
    db.provider_credentials.insert_many([{**base, "id": f"odd-{n}", "license_key": f"odd{n}",
                                          "created_at": (now - timedelta(days=30)).isoformat(),
                                          "waiting_since": unreadable} for n in range(500)])
    got = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H())
    assert got.status_code == 200, got.text
    items = got.json()["items"]
    assert len(items) == 500 and items[0]["id"] == target


def test_a_stored_date_sorts_by_its_time_not_after_every_string(client, isolated_app_database, monkeypatch, step_ups):
    """A claim whose waiting_since is a stored date a week ago, and 500 that went back to waiting an hour ago: the
    week-old wait is first and in the 500, though the database sorts a date after every string."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    db.provider_credentials.update_one({"id": target}, {"$set": {"waiting_since": now - timedelta(days=7)}})
    db.provider_credentials.insert_many([{**base, "id": f"recent-{n}", "license_key": f"recent{n}",
                                          "created_at": (now - timedelta(days=30)).isoformat(),
                                          "waiting_since": (now - timedelta(hours=1)).isoformat()} for n in range(500)])
    items = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    assert len(items) == 500 and items[0]["id"] == target and items[0]["working_days_waiting"] >= 4


def test_an_offset_time_sorts_by_its_instant_not_its_text(client, isolated_app_database, monkeypatch, step_ups):
    """A claim that went back to waiting two hours ago, written with a +14:00 offset (its text reads 12 hours ahead),
    and 500 that went back an hour ago in UTC: the two-hour wait is first and in the 500. As text it would sort after
    them all."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    ahead = timezone(timedelta(hours=14))
    db.provider_credentials.update_one({"id": target}, {"$set": {
        "waiting_since": (now - timedelta(hours=2)).astimezone(ahead).isoformat()}})
    db.provider_credentials.insert_many([{**base, "id": f"utc-{n}", "license_key": f"utc{n}",
                                          "created_at": (now - timedelta(days=30)).isoformat(),
                                          "waiting_since": (now - timedelta(hours=1)).isoformat()} for n in range(500)])
    items = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    assert len(items) == 500 and items[0]["id"] == target


def test_a_date_alone_waits_from_the_end_of_that_day(client, isolated_app_database, monkeypatch, step_ups):
    """pc.parse_instant reads a date alone as the end of that day, UTC; the database order agrees, so a claim that
    went back to waiting at noon that day comes before it."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    day = datetime.now(timezone.utc).date() - timedelta(days=3)
    noon = datetime(day.year, day.month, day.day, 12, 0, tzinfo=timezone.utc)
    dated = tpc.claim(client).json()["id"]
    timed = tpc.claim(client, body={**tpc.CLAIM, "license_number": "SYN-0002"}).json()["id"]
    db.provider_credentials.update_one({"id": dated}, {"$set": {"waiting_since": day.isoformat()}})
    db.provider_credentials.update_one({"id": timed}, {"$set": {"waiting_since": noon.isoformat()}})
    items = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    assert [r["id"] for r in items] == [timed, dated]


@pytest.mark.parametrize("shape", ["{d} {t}+00:00", "{d}T{t}+0000", " {d}T{t}+00:00 "])
def test_a_time_python_reads_in_another_shape_still_takes_its_place(client, isolated_app_database, monkeypatch,
                                                                     step_ups, shape):
    """A claim that has waited a week, its time stored in a shape pc.parse_instant reads but the database order does
    not (a space for the T, an offset without its colon, padding: each is read by Python alone), and 500 that went
    back to waiting an hour ago: the week-old wait is first and in the 500 (CodeRabbit on #1530)."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    week = now - timedelta(days=7)
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    db.provider_credentials.update_one({"id": target}, {"$set": {
        "waiting_since": shape.format(d=week.strftime("%Y-%m-%d"), t=week.strftime("%H:%M:%S"))}})
    db.provider_credentials.insert_many([{**base, "id": f"iso-{n}", "license_key": f"iso{n}",
                                          "created_at": (now - timedelta(days=30)).isoformat(),
                                          "waiting_since": (now - timedelta(hours=1)).isoformat()} for n in range(500)])
    items = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    assert len(items) == 500 and items[0]["id"] == target and items[0]["working_days_waiting"] >= 4


def test_500_dates_alone_wait_from_the_end_of_their_day_in_the_database_order_too(client, isolated_app_database,
                                                                                  monkeypatch, step_ups):
    """500 claims back to waiting on a date alone (the end of that day, UTC), and one at noon that day: the noon wait
    is first and in the 500, so the database reads a date alone as its end too."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    day = datetime.now(timezone.utc).date() - timedelta(days=3)
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    db.provider_credentials.update_one({"id": target}, {"$set": {
        "waiting_since": datetime(day.year, day.month, day.day, 12, 0, tzinfo=timezone.utc).isoformat()}})
    db.provider_credentials.insert_many([{**base, "id": f"day-{n}", "license_key": f"day{n}",
                                          "waiting_since": day.isoformat()} for n in range(500)])
    items = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    assert len(items) == 500 and items[0]["id"] == target


def test_times_within_one_millisecond_are_ordered_on_the_parsed_instant(client, isolated_app_database, monkeypatch,
                                                                       step_ups):
    """500 claims created earlier, back to waiting on a date alone (23:59:59.999999 that day, UTC), and one created
    later at 23:59:59.999000 that day: the database holds both as the same millisecond, but the later-created claim
    waited first, so it is first and in the 500 (CodeRabbit on #1530)."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    day = now.date() - timedelta(days=3)
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    db.provider_credentials.update_one({"id": target}, {"$set": {
        "created_at": now.isoformat(), "waiting_since": f"{day.isoformat()}T23:59:59.999000+00:00"}})
    db.provider_credentials.insert_many([{**base, "id": f"tie-{n}", "license_key": f"tie{n}",
                                          "created_at": (now - timedelta(days=30)).isoformat(),
                                          "waiting_since": day.isoformat()} for n in range(500)])
    items = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    assert len(items) == 500 and items[0]["id"] == target


def test_claims_the_database_reads_but_python_does_not_take_no_readable_claims_place(client, isolated_app_database,
                                                                                     monkeypatch, step_ups):
    """600 claims whose time the database reads, a month ago, but pc.waiting_instant reads as unreadable (stood in for
    by a patch: no stored value is known to do this), and one that has waited a week: the database's order is taken a
    page at a time until 500 it read as Python does are in hand, so the week-old wait is first, and no claim shows
    twice (independent review on #1530)."""
    from core import provider_credentials as pc
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    db.provider_credentials.update_one({"id": target}, {"$set": {"created_at": (now - timedelta(days=7)).isoformat()}})
    db.provider_credentials.insert_many([{**base, "id": f"misread-{n}", "license_key": f"misread{n}",
                                          "created_at": (now - timedelta(days=30)).isoformat()} for n in range(600)])
    db.provider_credentials.insert_many([{**base, "id": f"later-{n}", "license_key": f"later{n}",
                                          "created_at": (now - timedelta(hours=1)).isoformat()} for n in range(500)])
    real = pc.waiting_instant
    monkeypatch.setattr(pc, "waiting_instant", lambda row: None if str(row.get("id", "")).startswith("misread-")
                        else real(row))
    items = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    ids = [r["id"] for r in items]
    assert len(ids) == 500 and len(set(ids)) == 500 and ids[0] == target
    assert all(i.startswith("later-") for i in ids[1:])


def test_claims_the_database_reads_at_another_time_take_no_readable_claims_place(client, isolated_app_database,
                                                                                 monkeypatch, step_ups):
    """600 claims the database reads as a month ago but pc.waiting_instant reads as an hour ago (stood in for by a
    patch), and one that has waited a week: those 600 don't count as read alike, so the database's order is taken
    further and the week-old wait is first (independent review on #1530)."""
    from core import provider_credentials as pc
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    db.provider_credentials.update_one({"id": target}, {"$set": {"created_at": (now - timedelta(days=7)).isoformat()}})
    db.provider_credentials.insert_many([{**base, "id": f"shifted-{n}", "license_key": f"shifted{n}",
                                          "created_at": (now - timedelta(days=30)).isoformat()} for n in range(600)])
    real = pc.waiting_instant
    monkeypatch.setattr(pc, "waiting_instant", lambda row: now - timedelta(hours=1)
                        if str(row.get("id", "")).startswith("shifted-") else real(row))
    items = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    assert len(items) == 500 and items[0]["id"] == target


def test_two_stored_claims_sharing_an_id_both_show(client, isolated_app_database, monkeypatch, step_ups):
    """The reads are merged on the database's own _id, so two stored claims that share an id (never written by the
    app) both show, as they did before the merge (independent review on #1530)."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    db.provider_credentials.insert_one({**base, "license_key": "twin"})
    items = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H()).json()["items"]
    assert [r["id"] for r in items] == [target, target]


@pytest.mark.parametrize("stored,ms,agrees", [
    ("2026-11-15T20:34:14.123456+00:00", 1794774854123, True),    # microseconds floor to the database's millisecond
    ("2026-11-15T20:34:14.123999+00:00", 1794774854123, True),    # never rounded up
    ("2026-11-15T20:34:14.123456+00:00", 1794774854124, False),
    ("2026-11-15T15:34:14.5-05:00", 1794774854500, True),         # an offset, read as the same instant
    ("2026-11-15", 1794787199999, True),                           # a date alone: 23:59:59.999999 floors to .999
    ("not a time", 1794774854123, False),
    ("2026-11-15T20:34:14+00:00", None, False),
    ("2026-11-15T20:34:14+00:00", True, False),                    # a bool is not a millisecond count
])
def test_agreement_is_the_parsed_instant_floored_to_the_millisecond(stored, ms, agrees):
    from routes import provider_credentials as route
    assert route._agrees({"waiting_since": stored, "_waiting_ms": ms}) is agrees


def test_a_notice_that_landed_but_reported_a_failure_is_not_sent_twice(isolated_app_database, monkeypatch):
    """A write that reaches the database but whose answer is lost frees the day's marker, so the next tick tries again;
    the notice's stable id makes that try find the one already there (CodeRabbit on #1530)."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = isolated_app_database
    db.users.insert_one({"id": "q-platform", "role": "admin", "platform_role": "platform_admin",
                         "account_status": "active"})
    db.provider_credentials.insert_one({"id": "q-c1", "status": "pending_review",
                                        "created_at": ny(2026, 11, 16, 8, 0).isoformat()})
    from core import in_app_notices
    real = in_app_notices.update_one

    async def lands_then_fails(dbx, filt, update, **k):
        await real(dbx, filt, update, **k)
        raise RuntimeError("synthetic: the answer was lost")
    monkeypatch.setattr(in_app_notices, "update_one", lands_then_fails)
    with pytest.raises(RuntimeError):
        _tick(ny(2026, 11, 16, 9, 0))
    assert db[qn.MARKERS].count_documents({}) == 0
    monkeypatch.setattr(in_app_notices, "update_one", real)
    assert _tick(ny(2026, 11, 16, 10, 0))["sent"] == 0      # it found the notice already there
    assert _notices(db) == ["q-platform"]
    assert db.notifications.find_one({"event_type": qn.EVENT_TYPE})["_id"] == f"{qn.EVENT_TYPE}:2026-11-16:q-platform"


def test_every_decider_is_told_however_many_there_are(isolated_app_database, monkeypatch):
    """501 deciders: the tick reads them from the cursor a batch at a time, so the 501st is told too (CodeRabbit)."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = isolated_app_database
    db.users.insert_many([{"id": f"q-many-{n:03d}", "role": "admin", "platform_role": "platform_admin",
                           "account_status": "active"} for n in range(501)])
    db.provider_credentials.insert_one({"id": "q-c1", "status": "pending_review",
                                        "created_at": ny(2026, 11, 16, 8, 0).isoformat()})
    assert _tick(ny(2026, 11, 16, 9, 0))["sent"] == 501
    assert len(_notices(db)) == 501 and "q-many-500" in _notices(db)


# ---- the database does its share: pc.iso shapes are ordered by the database itself, in one page ----------------------

def _spy_queue_reads(monkeypatch):
    """Records each read the queue makes of provider credentials: ("page", rows) for the database-ordered pages,
    ("others", rows) for the claims left to Python, ("ties", rows) for the millisecond tie group."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    real = AsyncIOMotorCollection.aggregate
    reads = []

    def spy(self, pipeline, *a, **k):
        cursor = real(self, pipeline, *a, **k)
        if self.name != "provider_credentials":
            return cursor
        kind = ("page" if any("$skip" in stage for stage in pipeline)
                else "others" if {"$match": {"_waiting_ms": None}} in pipeline else "ties")
        to_list = cursor.to_list

        async def counted(*la, **lk):
            rows = await to_list(*la, **lk)
            reads.append((kind, len(rows)))
            return rows
        cursor.to_list = counted
        return cursor
    monkeypatch.setattr(AsyncIOMotorCollection, "aggregate", spy)
    return reads


def _queue_with(client, db, monkeypatch, rows):
    target = tpc.claim(client).json()["id"]
    base = db.provider_credentials.find_one({"id": target}, {"_id": 0})
    db.provider_credentials.insert_many([{**base, "license_key": f"{r['id']}", **r} for r in rows])
    reads = _spy_queue_reads(monkeypatch)
    got = client.get("/api/admin/provider-credentials", headers=tpc.ADMIN_H())
    assert got.status_code == 200, got.text
    return reads, got.json()["items"]


def test_the_database_orders_dates_alone_itself_in_one_page(client, isolated_app_database, monkeypatch, step_ups):
    """600 claims waiting since a date alone, each a different day: the database reads each as the end of its day, as
    Python does, so they all agree and one page of 500 is enough. Read otherwise, none would agree and the queue would
    page on through every one."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    today = datetime.now(timezone.utc).date()
    reads, items = _queue_with(client, db, monkeypatch, [
        {"id": f"day-{n}", "waiting_since": (today - timedelta(days=n + 1)).isoformat()} for n in range(600)])
    assert [k for k, _ in reads].count("page") == 1
    assert dict((k, n) for k, n in reads if k == "others") == {"others": 0}
    assert len(items) == 500 and items[0]["id"] == "day-599"


def test_the_database_falls_back_to_created_at_itself(client, isolated_app_database, monkeypatch, step_ups):
    """600 claims with an empty, null, zero or false waiting_since and their own created_at: the database falls back to
    created_at as Python does, so it orders them all itself and nothing is left for Python to read."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    now = datetime.now(timezone.utc)
    empties = ["", None, 0, False]
    reads, items = _queue_with(client, db, monkeypatch, [
        {"id": f"empty-{n}", "waiting_since": empties[n % 4],
         "created_at": (now - timedelta(minutes=n + 1)).isoformat()} for n in range(600)])
    assert dict((k, n) for k, n in reads if k == "others") == {"others": 0}
    assert [k for k, _ in reads].count("page") == 1
    assert len(items) == 500 and items[0]["id"] == "empty-599"


def test_year_0_is_left_to_python_and_never_paged_through(client, isolated_app_database, monkeypatch, step_ups):
    """600 claims stored as year 0 (which Python can't read) and one real wait: the database's date pattern leaves year 0
    out, so the real wait is the only claim it orders, one short page, and the 600 go straight to Python, last."""
    monkeypatch.setenv("PROVIDER_FEATURES", "credentials")
    db = tpc.seed(isolated_app_database)
    reads, items = _queue_with(client, db, monkeypatch, [
        {"id": f"zero-{n}", "waiting_since": "0000-01-01"} for n in range(600)])
    assert reads[0] == ("page", 1)
    assert [k for k, _ in reads].count("page") == 1
    assert dict((k, n) for k, n in reads if k == "others") == {"others": 600}
    assert len(items) == 500 and items[0]["id"] not in {f"zero-{n}" for n in range(600)}
