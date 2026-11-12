"""Founder 19d, Training plan 19d PR 2: a specialty or clinic grant that repeats ("once every three months", "5 times a
year"), and the lead's ruling Q6 (11 Nov 2026): its periods roll from the grant's start, so 5 a year is 5 in each 12
months from the start.

Behind B's ``TRAINING_FEATURES=secondary_trainers`` (with ``programs``). Real app and MongoDB, on B's set-up: the barn's
date is pinned to 2099-01-10 and trainer_tp leads h1; trainer_2 is given the grant.
"""
from __future__ import annotations

import pytest

from core import training_secondary_grants as secondary
from tests.test_training_programs import ROLES, db, decide, h, ok, on, person, program, propose  # noqa: F401
from tests.test_training_secondary_grants import (  # noqa: F401
    TODAY, _cancel, _give, _grant, _list, _log, _marked, _substitute, lead)

MONTHLY = {"sessions": 1, "per": "month"}


def _repeat(client, recurring=None, **extra):
    return _give(client, session_limit=None, recurring=recurring or MONTHLY, **extra)


def _period_used(db, grant_id):
    return _grant(db, grant_id).get("period_used") or {}


# ---------------------------------------------------------------- the periods

@pytest.mark.parametrize("start, per, day, period", [
    ("2099-01-10", "month", "2099-01-10", ("2099-01-10", "2099-02-09")),
    ("2099-01-10", "month", "2099-02-09", ("2099-01-10", "2099-02-09")),
    ("2099-01-10", "month", "2099-02-10", ("2099-02-10", "2099-03-09")),
    ("2099-01-31", "month", "2099-02-27", ("2099-01-31", "2099-02-27")),
    ("2099-01-31", "month", "2099-02-28", ("2099-02-28", "2099-03-30")),
    ("2099-01-31", "month", "2099-03-31", ("2099-03-31", "2099-04-29")),   # back on the 31st: no drift to the 28th
    ("2099-01-10", "quarter", "2099-04-09", ("2099-01-10", "2099-04-09")),
    ("2099-01-10", "quarter", "2099-04-10", ("2099-04-10", "2099-07-09")),
    ("2099-11-15", "quarter", "2100-02-20", ("2100-02-15", "2100-05-14")),
    ("2099-01-10", "year", "2101-06-01", ("2101-01-10", "2102-01-09")),
    ("2096-02-29", "year", "2097-03-01", ("2097-02-28", "2098-02-27")),
], ids=["first-day", "last-day-of-first", "second-month", "31st-first", "31st-into-feb", "31st-back", "quarter-end",
        "next-quarter", "quarter-across-year", "third-year", "leap-day-start"])
def test_periods_roll_from_the_grants_start(start, per, day, period):
    assert secondary.period_of({"date_from": start, "recurring": {"sessions": 1, "per": per}}, day) == period


@pytest.mark.parametrize("row, day", [
    ({"date_from": "2099-01-10", "recurring": MONTHLY}, "2099-01-09"),
    ({"date_from": "2099-01-10", "recurring": None}, "2099-01-10"),
    ({"date_from": "2099-01-10", "recurring": {"sessions": 1, "per": "week"}}, "2099-01-10"),
    ({"date_from": "2099-01-10", "recurring": MONTHLY}, None),
    ({"date_from": "2099-01-10", "recurring": MONTHLY}, "not a date"),
], ids=["before-start", "not-repeating", "unknown-period", "no-day", "bad-day"])
def test_no_period_outside_a_repeating_grant(row, day):
    assert secondary.period_of(row, day) is None


# ---------------------------------------------------------------- giving one

def test_a_repeating_grant_is_given_and_shows_its_current_period(client, db, lead):
    made = ok(_repeat(client, {"sessions": 5, "per": "year"}))
    assert (made["recurring"], made["session_limit"], made["sessions_used"], made["date_to"]) == (
        {"sessions": 5, "per": "year"}, None, 0, None)
    assert made["this_period"] == {"from": TODAY, "to": "2100-01-09", "allowed": 5, "used": 0}
    assert made["in_force"] is True and _grant(db, made["id"])["period_used"] == {}


def test_the_current_period_stops_at_the_grants_end(client, db, lead):
    made = ok(_repeat(client, date_to="2099-01-31"))
    assert made["this_period"] == {"from": TODAY, "to": "2099-01-31", "allowed": 1, "used": 0}


def test_an_ended_or_not_yet_started_grant_shows_no_current_period(client, db, lead):
    later = ok(_repeat(client, date_from="2099-01-12"))
    assert later["this_period"] is None
    ended = ok(client.post(f"/api/secondary-trainers/{later['id']}/end", headers=h("owner_tp"), json={"reason": "Done"}))
    assert ended["state"] == "ended" and ended["this_period"] is None
    now = ok(_repeat(client, rid="sg-now"))
    assert now["this_period"]["from"] == TODAY
    ended = ok(client.post(f"/api/secondary-trainers/{now['id']}/end", headers=h("owner_tp"), json={"reason": "Done"}))
    assert ended["this_period"] is None


def test_a_one_off_grant_shows_no_period(client, db, lead):
    made = ok(_give(client))
    assert (made["recurring"], made["this_period"]) == (None, None)


@pytest.mark.parametrize("change", [
    {"session_limit": 2}, {"recurring": {"sessions": 1, "per": "week"}}, {"recurring": {"sessions": 0, "per": "month"}},
    {"recurring": {"sessions": 201, "per": "month"}}, {"recurring": {"sessions": "1", "per": "month"}},
    {"recurring": {"sessions": True, "per": "month"}}, {"recurring": {"sessions": 1}},
    {"recurring": {"sessions": 1, "per": "month", "extra": 1}}, {"recurring": [1, "month"]}, {"recurring": "monthly"},
    {"recurring": {"sessions": 1, "per": []}}, {"recurring": {"sessions": 1, "per": {"month": 1}}},
], ids=["with-a-count", "week", "zero", "too-many", "text", "bool", "no-per", "extra-key", "list", "text-shape",
        "list-per", "object-per"])
def test_what_a_repeating_grant_holds_is_checked(client, db, lead, change):
    body = {"recurring": MONTHLY, **change}
    assert _give(client, session_limit=change.get("session_limit"), recurring=body["recurring"]).status_code == 422
    assert db.training_secondary_grants.count_documents({}) == 0


def test_neither_a_count_an_allowance_nor_an_end_is_refused(client, db, lead):
    refused = _give(client, session_limit=None)
    assert refused.status_code == 422
    assert refused.json()["detail"] == "Give a number of sessions, a repeating allowance or an end date."


# ---------------------------------------------------------------- counting sessions

def test_each_period_allows_its_own_sessions_and_the_grant_never_runs_out(client, db, lead):
    made = ok(_repeat(client))
    first = ok(_log(client))
    assert _marked(db, first) == made["id"]
    assert db.training.find_one({"id": first["id"]})["secondary_grant_period"] == "p20990110"
    second = ok(_log(client, day="2099-02-09"))   # same period: logged, unmarked (the grant restricts no one, L-B1)
    assert _marked(db, second) is None and "secondary_grant_period" not in db.training.find_one({"id": second["id"]})
    third = ok(_log(client, day="2099-02-10"))   # the next period
    assert _marked(db, third) == made["id"]
    row = _grant(db, made["id"])
    assert (row["state"], row["sessions_used"], row["period_used"]) == ("active", 2, {"p20990110": 1, "p20990210": 1})
    item = ok(_list(client))["items"][0]
    assert (item["in_force"], item["this_period"]["used"], item["can"]) == (True, 1, {"end": True})


def test_a_session_counts_in_the_period_of_its_own_day(client, db, lead):
    made = ok(_repeat(client))
    later = ok(_log(client, day="2099-02-15"))   # logged ahead, in the second period
    now = ok(_log(client))                       # the first period still has its session
    assert _marked(db, later) == made["id"] and _marked(db, now) == made["id"]
    assert _period_used(db, made["id"]) == {"p20990210": 1, "p20990110": 1}


def test_a_period_with_several_sessions_counts_each(client, db, lead):
    made = ok(_repeat(client, {"sessions": 2, "per": "quarter"}))
    marks = [_marked(db, ok(_log(client, day=d))) for d in (TODAY, "2099-03-01", "2099-04-09", "2099-04-10")]
    assert marks == [made["id"], made["id"], None, made["id"]]
    assert _period_used(db, made["id"]) == {"p20990110": 2, "p20990410": 1}


@pytest.mark.parametrize("moment, marked", [("2099-02-10T02:00:00Z", False), ("2099-02-10T12:00:00Z", True)],
                         ids=["evening-before-in-the-barns-zone", "next-period"])
def test_a_sessions_time_counts_in_the_barns_day(client, db, lead, moment, marked):
    # The barn reads America/New_York: 02:00Z on 10 Feb is the evening of 9 Feb, still the first period, already used.
    made = ok(_repeat(client))
    ok(_log(client))
    assert (_marked(db, ok(_log(client, day=moment))) == made["id"]) is marked


def test_the_period_is_read_in_the_barns_own_zone(client, db, lead):
    # A barn in Tokyo: 16:00Z on 9 Feb is already 10 Feb there, the second period (New York, the default, reads 9 Feb).
    db.barns.update_one({"id": "barn_tp"}, {"$set": {"timezone": "Asia/Tokyo"}})
    made = ok(_repeat(client))
    ok(_log(client))
    assert _marked(db, ok(_log(client, day="2099-02-09T16:00:00Z"))) == made["id"]
    assert _period_used(db, made["id"]) == {"p20990110": 1, "p20990210": 1}


def test_a_session_before_its_start_or_after_its_end_is_unmarked(client, db, lead):
    made = ok(_repeat(client, date_from="2099-01-12", date_to="2099-03-01"))
    assert _marked(db, ok(_log(client, day="2099-01-11"))) is None
    assert _marked(db, ok(_log(client, day="2099-03-02"))) is None
    assert _marked(db, ok(_log(client, day="2099-02-20"))) == made["id"]
    assert _period_used(db, made["id"]) == {"p20990212": 1}


def test_a_window_that_passed_ends_a_repeating_grant(client, db, lead, monkeypatch):
    made = ok(_repeat(client, date_to="2099-01-31"))

    async def later(db_, barn_id):
        return "2099-02-01"
    monkeypatch.setattr(secondary._tp(), "_today", later)
    item = ok(_list(client))["items"][0]
    assert (item["state"], item["ended_reason"], item["in_force"]) == ("ended", "window_passed", False)
    assert _grant(db, made["id"])["ended_reason"] == "window_passed"


def test_the_periods_last_session_goes_once_even_when_it_was_read_as_left(client, db, lead, monkeypatch):
    made = ok(_repeat(client))
    db.training_secondary_grants.update_one({"id": made["id"]}, {"$set": {"period_used": {"p20990110": 1}}})

    async def still_left(db_, user, doc):
        return made["id"]
    monkeypatch.setattr(secondary, "session_grant", still_left)
    assert _marked(db, ok(_log(client))) is None and _period_used(db, made["id"]) == {"p20990110": 1}


def test_an_ended_repeating_grant_marks_nothing_even_when_read_before_it_ended(client, db, lead, monkeypatch):
    made = ok(_repeat(client))
    client.post(f"/api/secondary-trainers/{made['id']}/end", headers=h("owner_tp"), json={"reason": "Done"})

    async def read_before_it_ended(db_, user, doc):
        return made["id"]
    monkeypatch.setattr(secondary, "session_grant", read_before_it_ended)
    assert _marked(db, ok(_log(client))) is None and _period_used(db, made["id"]) == {}


def test_a_period_that_cant_be_read_logs_the_session_unmarked(client, db, lead, monkeypatch, caplog):
    made = ok(_repeat(client))

    async def unreadable(db_, barn_id):
        raise RuntimeError("barn store down")
    monkeypatch.setattr(secondary._tp(), "_barn_doc", unreadable)

    async def read_already(db_, user, doc):
        return made["id"]
    monkeypatch.setattr(secondary, "session_grant", read_already)
    assert _marked(db, ok(_log(client))) is None and _period_used(db, made["id"]) == {}
    assert "repeating grant's period couldn't be read" in caplog.text


# ---------------------------------------------------------------- giving a session back

def test_a_cancelled_session_gives_its_period_its_session_back(client, db, lead):
    made = ok(_repeat(client))
    session = ok(_log(client))
    ok(_cancel(client, session))
    after = db.training.find_one({"id": session["id"]})
    assert "secondary_grant_id" not in after and "secondary_grant_period" not in after
    row = _grant(db, made["id"])
    assert (row["state"], row["sessions_used"], row["period_used"]) == ("active", 0, {"p20990110": 0})
    assert _marked(db, ok(_log(client, day="2099-01-20"))) == made["id"]


def test_a_cancel_gives_back_only_its_own_period(client, db, lead):
    made = ok(_repeat(client))
    ok(_log(client))
    later = ok(_log(client, day="2099-02-15"))
    ok(_cancel(client, later))
    assert _period_used(db, made["id"]) == {"p20990110": 1, "p20990210": 0}


@pytest.mark.parametrize("change", [{"substitute_trainer_id": "trainer_3"}, {"substitute_horse_id": "h2"}],
                         ids=["another-trainer", "another-horse"])
def test_a_session_moved_off_the_grant_gives_its_period_back(client, db, lead, change):
    made = ok(_repeat(client))
    session = ok(_log(client))
    ok(_substitute(client, session, **change))
    assert _marked(db, session) is None and _period_used(db, made["id"]) == {"p20990110": 0}


@pytest.mark.parametrize("period, path", [
    ("p20990110", "period_used.p20990110"), ("state", None), ("p2099011", None), ("p20990110.x", None),
    ("$where", None), (None, None), (7, None), ("p20990110\n", None),
    ("p２０９９０１１０", None)],
    ids=["a-period", "a-field", "short", "dotted", "operator", "none", "number", "trailing-newline", "fullwidth-digits"])
def test_only_a_period_shaped_mark_becomes_a_field_path(period, path):
    # The period comes from the stored session and is used to build a field path: only "p" and 8 digits is used.
    import asyncio
    from types import SimpleNamespace
    sent = []

    class Store:
        async def update_one(self, filt, update, session=None):
            sent.append((filt, update))
            return SimpleNamespace(modified_count=1)

        async def find_one(self, *args, **kwargs):
            return None
    class Db:   # db.training and db[GRANTS], as the store is read
        training = Store()

        def __getitem__(self, name):
            return self.training
    asyncio.run(secondary._release(Db(), "tsg_x", "trn_x", "h1", TODAY, None, period))
    paths = [k for filt, update in sent for k in update.get("$inc", {}) if k.startswith("period_used")]
    assert paths == ([path] if path else [])
    # and only a period with some used gives one back, so a count never goes below nothing
    assert [filt for filt, update in sent if path in update.get("$inc", {})] == (
        [{"id": "tsg_x", path: {"$gt": 0}}] if path else [])
    assert sent[0][1] == {"$unset": {"secondary_grant_id": "", "secondary_grant_period": ""}}


def test_a_period_mark_that_isnt_a_period_leaves_the_grants_periods_alone(client, db, lead):
    made = ok(_repeat(client))
    session = ok(_log(client))
    db.training.update_one({"id": session["id"]}, {"$set": {"secondary_grant_period": "state"}})
    ok(_cancel(client, session))
    row = _grant(db, made["id"])
    assert (row["state"], row["sessions_used"], row["period_used"]) == ("active", 0, {"p20990110": 1})
    assert "state" not in row["period_used"]


def test_a_retried_mark_of_a_repeating_grant_starts_clean():
    import asyncio
    from types import SimpleNamespace

    class NoneLeft:
        async def find_one(self, *args, **kwargs):
            return {"date_from": "2099-01-10", "recurring": MONTHLY}

        async def update_one(self, *args, **kwargs):
            return SimpleNamespace(modified_count=0)

    async def barn(db_, barn_id):
        return {}
    doc = {"id": "trn_x", "barn_id": "barn_x", "date": "2099-01-10", "secondary_grant_id": "tsg_x",
           "secondary_grant_period": "p20990110"}
    real = secondary._tp()._barn_doc
    secondary._tp()._barn_doc = barn
    try:
        asyncio.run(secondary.mark_session({secondary.GRANTS: NoneLeft()}, doc, "tsg_x", None))
    finally:
        secondary._tp()._barn_doc = real
    assert "secondary_grant_id" not in doc and "secondary_grant_period" not in doc
