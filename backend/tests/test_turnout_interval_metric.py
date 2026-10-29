"""FF-37-R007: turnout intervals from Facilities' pasture-block move history.
An actual interval is a recorded move out ("active") paired with the next move
in ("complete"), for horses known at both; still active is ongoing; the same
horse out in two blocks at once is conflicting and never counted as turnout;
anything else (no outbound, a hold in between, horses changed while out,
unknown horses) is unknown. Planned times are never read, and missing data
reads no_telemetry, never zero.

Real Mongo, behind COMMS_FEATURES=report_metrics and FACILITY_FEATURES=turnout_plans.
"""
import asyncio
import uuid
from datetime import datetime, timezone

import pytest

from core import metric_contracts as mc
from core.mongo import mongo_client_kwargs

AS_OF = datetime(2026, 10, 28, 12, tzinfo=timezone.utc)
EMPTY = {"value": None, "missing": "no_telemetry"}
METRIC = "facility.turnout_intervals"


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_turnout_metric_test_" + uuid.uuid4().hex]
            try:
                await scenario(db)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def mv(frm, to, at, ids):
    return {"from": frm, "to": to, "at": at, "by_user_id": "u", "horse_ids": ids}


def blk(bid, moves, status, ids=None, **extra):
    """A pasture block as routes/backlog.py stores it; planned times are set
    far from the moves so a read of them would show."""
    data = {"pasture": "North", "status": status, "start_time": "06:00", "end_time": "06:05"}
    return {"id": bid, "barn_id": "barn", "data": data, "horse_ids": ids, "move_history": moves, **extra}


async def run(db):
    return mc.conform(mc.TURNOUT_INTERVALS, await mc.turnout_intervals(db, "barn", as_of=AS_OF))


def rec(n):
    return {"value": n, "fact_kind": "recorded"}


def test_a_recorded_out_and_in_is_an_actual_interval_and_planned_times_are_ignored(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_many([
            blk("b1", [mv(None, "planned", "2026-10-27T05:00:00+00:00", ["h1", "h2"]),
                       mv("planned", "active", "2026-10-27T08:00:00+00:00", ["h1", "h2"]),
                       mv("active", "complete", "2026-10-27T10:30:00+00:00", ["h1", "h2"]),
                       mv("complete", "active", "2026-10-27T14:00:00+00:00", ["h1"]),      # out again later
                       mv("active", "complete", "2026-10-27T15:00:00+00:00", ["h1"])], "complete", ["h1"]),
            blk("b2", [mv(None, "active", "2026-10-28T09:00:00+00:00", ["h3", "h3"])], "active", ["h3"]),   # named twice
            {**blk("b3", [mv(None, "active", "2026-10-27T08:00:00+00:00", ["h9"]),
                          mv("active", "complete", "2026-10-27T09:00:00+00:00", ["h9"])], "complete", ["h9"]),
             "barn_id": "other"},
        ])
        r = await run(db)
        assert r["turnout_minutes"] == {"h1": rec(210), "h2": rec(150), "h3": EMPTY}
        assert r["ongoing_turnouts"] == {"h1": rec(0), "h2": rec(0), "h3": rec(1)}
        assert r["conflicting_intervals"] == r["unknown_intervals"] == {"h1": rec(0), "h2": rec(0), "h3": rec(0)}
        assert r["complete"] is True and r["unidentified_intervals"] == 0
    on_mongo(scenario)


def test_no_turnout_records_is_no_telemetry_not_zero(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_one(blk("b1", [mv(None, "planned", "2026-10-27T05:00:00+00:00", ["h1"])], "planned", ["h1"]))
        r = await run(db)
        for name in ("turnout_minutes", "ongoing_turnouts", "conflicting_intervals", "unknown_intervals"):
            assert r[name] == EMPTY
    on_mongo(scenario)


def test_unrecorded_ends_holds_and_changed_horses_are_unknown(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_many([
            # brought in with no recorded turnout before it
            blk("b1", [mv(None, "planned", "2026-10-27T05:00:00+00:00", ["h1"]),
                       mv("planned", "complete", "2026-10-27T09:00:00+00:00", ["h1", "h1"])], "complete", ["h1"]),  # named twice: one horse
            # a weather hold in between: whether they came in is not recorded
            blk("b2", [mv(None, "active", "2026-10-26T08:00:00+00:00", ["h2"]),
                       mv("active", "weather_hold", "2026-10-26T09:00:00+00:00", ["h2"]),
                       mv("weather_hold", "active", "2026-10-26T10:00:00+00:00", ["h2"]),
                       mv("active", "complete", "2026-10-26T12:00:00+00:00", ["h2"])], "complete", ["h2"]),
            # h3 stayed out the whole time; h4 left and h5 joined while out
            blk("b3", [mv(None, "active", "2026-10-25T08:00:00+00:00", ["h3", "h4"]),
                       mv("active", "complete", "2026-10-25T09:00:00+00:00", ["h3", "h5"])], "complete", ["h3", "h5"]),
            # still on hold now, and a block ended (archived) while out
            blk("b4", [mv(None, "active", "2026-10-24T08:00:00+00:00", ["h6"]),
                       mv("active", "weather_hold", "2026-10-24T09:00:00+00:00", ["h6"])], "weather_hold", ["h6"]),
            blk("b5", [mv(None, "active", "2026-10-23T08:00:00+00:00", ["h7"])], "active", ["h7"],
                archived_at="2026-10-23T12:00:00+00:00"),
        ])
        r = await run(db)
        assert r["turnout_minutes"] == {"h1": EMPTY, "h2": EMPTY, "h3": rec(60), "h4": EMPTY, "h5": EMPTY,
                                        "h6": EMPTY, "h7": EMPTY}
        assert {h: c["value"] for h, c in r["unknown_intervals"].items()} == {
            "h1": 1, "h2": 1, "h3": 0, "h4": 1, "h5": 1, "h6": 1, "h7": 1}
        assert all(c["value"] == 0 for c in r["ongoing_turnouts"].values())
    on_mongo(scenario)


def test_unknown_horses_are_counted_and_the_result_says_incomplete(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_many([
            blk("b1", [{"from": None, "to": "active", "at": "2026-10-27T08:00:00+00:00"},          # older entry: no ids
                       mv("active", "complete", "2026-10-27T09:00:00+00:00", None)], "complete"),
            blk("b2", [mv(None, "active", "2026-10-27T08:00:00+00:00", None),                      # a name not resolved
                       mv("active", "complete", "2026-10-27T09:00:00+00:00", None)], "complete"),
            blk("b3", [mv(None, "active", "2026-10-27T08:00:00+00:00", ["h1"]),
                       mv("active", "complete", "2026-10-27T09:00:00+00:00", ["h1"])], "complete", ["h1"]),
        ])
        r = await run(db)
        assert r["unidentified_intervals"] == 2 and r["complete"] is False
        assert r["turnout_minutes"] == {"h1": rec(60)}
    on_mongo(scenario)


def test_the_same_horse_out_in_two_blocks_at_once_is_conflicting_never_turnout(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_many([
            blk("b1", [mv(None, "active", "2026-10-27T08:00:00+00:00", ["h1", "h2"]),
                       mv("active", "complete", "2026-10-27T10:00:00+00:00", ["h1", "h2"])], "complete", ["h1", "h2"]),
            blk("b2", [mv(None, "active", "2026-10-27T09:00:00+00:00", ["h1"]),
                       mv("active", "complete", "2026-10-27T11:00:00+00:00", ["h1"])], "complete", ["h1"]),
            blk("b3", [mv(None, "active", "2026-10-27T10:00:00+00:00", ["h2"]),       # starts as b1 ends: no overlap
                       mv("active", "complete", "2026-10-27T11:00:00+00:00", ["h2"])], "complete", ["h2"]),
            blk("b4", [mv(None, "active", "2026-10-28T08:00:00+00:00", ["h3"])], "active", ["h3"]),
            blk("b5", [mv(None, "active", "2026-10-28T09:00:00+00:00", ["h3"])], "active", ["h3"]),   # two ongoing at once
        ])
        r = await run(db)
        assert r["turnout_minutes"] == {"h1": EMPTY, "h2": rec(180), "h3": EMPTY}
        assert r["conflicting_intervals"] == {"h1": rec(2), "h2": rec(0), "h3": rec(2)}
        assert r["ongoing_turnouts"]["h3"] == rec(0)
    on_mongo(scenario)


def test_intervals_are_clipped_to_the_window_and_an_unreadable_time_is_unknown(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_many([
            blk("b1", [mv(None, "active", "2026-09-28T11:00:00+00:00", ["h1"]),            # an hour before the window opens
                       mv("active", "complete", "2026-09-28T13:00:00+00:00", ["h1"])], "complete", ["h1"]),
            blk("b2", [mv(None, "active", "2026-09-01T08:00:00+00:00", ["h2"]),            # wholly before the window
                       mv("active", "complete", "2026-09-01T09:00:00+00:00", ["h2"])], "complete", ["h2"]),
            blk("b3", [mv(None, "active", "2026-10-27Tnot-a-time", ["h3"])], "active", ["h3"]),
            blk("b4", [mv(None, "active", "2026-08-01T08:00:00+00:00", ["h4"])], "active", ["h4"]),   # out since before the window
        ])
        r = await run(db)
        assert r["turnout_minutes"] == {"h1": rec(60), "h3": EMPTY, "h4": EMPTY}
        assert r["ongoing_turnouts"] == {"h1": rec(0), "h3": rec(0), "h4": rec(1)}
        assert r["unknown_intervals"]["h3"] == rec(1)      # out now, since a time that cannot be read
    on_mongo(scenario)


def test_a_trimmed_history_starting_out_is_unknown_not_an_interval(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_many([
            blk("b1", [mv("active", "complete", "2026-10-27T09:00:00+00:00", ["h1"])], "complete", ["h1"]),
            # the oldest kept move leaves "active" for a hold: out since an unknown time, as if the hold were seen
            blk("b2", [mv("active", "weather_hold", "2026-10-26T09:00:00+00:00", ["h2"]),
                       mv("weather_hold", "active", "2026-10-26T10:00:00+00:00", ["h2"]),
                       mv("active", "complete", "2026-10-26T12:00:00+00:00", ["h2"])], "complete", ["h2"]),
            # the oldest kept move leaves a hold: they may have been out before it
            blk("b3", [mv("weather_hold", "active", "2026-10-25T10:00:00+00:00", ["h3"]),
                       mv("active", "complete", "2026-10-25T12:00:00+00:00", ["h3"])], "complete", ["h3"]),
        ])
        r = await run(db)
        assert r["turnout_minutes"] == {"h1": EMPTY, "h2": EMPTY, "h3": EMPTY}
        assert r["unknown_intervals"] == {"h1": rec(1), "h2": rec(1), "h3": rec(1)}
    on_mongo(scenario)


# Review findings (28 Oct): the window governs what counts, held or swapped
# horses are never lost, zero and out-of-order intervals, conflicts in window only.

def test_old_unknown_horses_or_an_old_unreadable_time_do_not_touch_this_window(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_one(blk("b1", [
            {"from": None, "to": "active", "at": "2026-06-01T08:00:00+00:00"},                 # before ids were kept
            {"from": "active", "to": "complete", "at": "2026-06-01T09:00:00+00:00"},
            mv("complete", "active", "not-a-time", ["h1"]),                                     # an old unreadable move
            mv("active", "complete", "2026-06-02T09:00:00+00:00", ["h1"]),
            mv("complete", "active", "2026-10-27T08:00:00+00:00", ["h1"]),
            mv("active", "complete", "2026-10-27T09:00:00+00:00", ["h1"])], "complete", ["h1"]))
        r = await run(db)
        assert r["turnout_minutes"] == {"h1": rec(60)} and r["unknown_intervals"] == {"h1": rec(0)}
        assert r["unidentified_intervals"] == 0 and r["undated_intervals"] == 0 and r["complete"] is True
    on_mongo(scenario)


def test_a_horse_taken_off_a_long_running_block_is_unknown_not_lost(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_one(
            blk("b1", [mv(None, "active", "2026-09-01T08:00:00+00:00", ["hA", "hB"])], "active", ["hA"]))
        r = await run(db)
        assert r["ongoing_turnouts"] == {"hA": rec(1), "hB": rec(0)} and r["unknown_intervals"] == {"hA": rec(0), "hB": rec(1)}
    on_mongo(scenario)


def test_a_block_held_since_long_ago_is_still_read_as_unresolved(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_many([
            blk("b1", [mv(None, "active", "2026-09-10T08:00:00+00:00", ["h1"]),
                       mv("active", "weather_hold", "2026-09-10T09:00:00+00:00", ["h1"])], "weather_hold", ["h1"]),
            blk("b2", [mv(None, "planned", "2026-09-10T08:00:00+00:00", ["h2"])], "planned", ["h2"]),   # never out
        ])
        r = await run(db)
        assert r["unknown_intervals"] == {"h1": rec(1)}
    on_mongo(scenario)


def test_a_horse_added_when_the_block_went_back_out_is_unknown_not_lost(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_many([
            blk("b1", [mv(None, "active", "2026-10-27T08:00:00+00:00", ["hA"]),
                       mv("active", "weather_hold", "2026-10-27T09:00:00+00:00", ["hA"]),
                       mv("weather_hold", "active", "2026-10-27T10:00:00+00:00", ["hA", "hB"]),
                       mv("active", "complete", "2026-10-27T11:00:00+00:00", ["hA"])], "complete", ["hA"]),
            # out again after a hold and still out: both horses out now since the move back out
            blk("b2", [mv(None, "active", "2026-10-26T08:00:00+00:00", ["hC"]),
                       mv("active", "weather_hold", "2026-10-26T09:00:00+00:00", ["hC"]),
                       mv("weather_hold", "active", "2026-10-26T10:00:00+00:00", ["hC", "hD"])], "active", ["hC", "hD"]),
        ])
        r = await run(db)
        assert r["unknown_intervals"] == {"hA": rec(1), "hB": rec(1), "hC": rec(0), "hD": rec(0)}
        assert r["ongoing_turnouts"] == {"hA": rec(0), "hB": rec(0), "hC": rec(1), "hD": rec(1)}
    on_mongo(scenario)


def test_an_interval_ending_as_the_window_opens_or_running_backwards_is_not_zero_turnout(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_many([
            blk("b1", [mv(None, "active", "2026-09-28T10:00:00+00:00", ["h1"]),
                       mv("active", "complete", "2026-09-28T12:00:00+00:00", ["h1"])], "complete", ["h1"]),   # ends at since
            blk("b2", [mv(None, "active", "2026-10-27T10:00:00+00:00", ["h2"]),
                       mv("active", "complete", "2026-10-27T09:00:00+00:00", ["h2"])], "complete", ["h2"]),   # clock skew
        ])
        r = await run(db)
        assert "h1" not in r["turnout_minutes"]
        assert r["turnout_minutes"]["h2"] == EMPTY and r["unknown_intervals"]["h2"] == rec(1)
    on_mongo(scenario)


def test_an_overlap_before_the_window_is_not_a_conflict_inside_it(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_many([
            blk("b1", [mv(None, "active", "2026-09-28T08:00:00+00:00", ["h1"]),
                       mv("active", "complete", "2026-09-28T13:00:00+00:00", ["h1"])], "complete", ["h1"]),
            blk("b2", [mv(None, "active", "2026-09-28T10:00:00+00:00", ["h1"]),
                       mv("active", "complete", "2026-09-28T11:00:00+00:00", ["h1"]),
                       mv("complete", "active", "2026-09-28T12:30:00+00:00", ["h1"]),
                       mv("active", "complete", "2026-09-28T14:00:00+00:00", ["h1"])], "complete", ["h1"]),
        ])
        r = await run(db)
        # Inside the window (from 12:00) b1 runs to 13:00 and b2's second stretch from 12:30: they still overlap.
        assert r["conflicting_intervals"] == {"h1": rec(2)}
        await db.pasture_schedules.update_one({"id": "b2"}, {"$set": {"move_history.2.at": "2026-09-28T13:00:00+00:00"}})
        r = await run(db)
        # b2's first stretch ended before the window and is not read; b1 and b2's second stretch only touch.
        assert r["conflicting_intervals"] == {"h1": rec(0)} and r["turnout_minutes"] == {"h1": rec(120)}
    on_mongo(scenario)


def test_a_stretch_with_no_readable_time_is_undated_and_the_result_incomplete(on_mongo):
    async def scenario(db):
        await db.pasture_schedules.insert_many([
            blk("b1", [mv("active", "complete", "garbled", ["h1"])], "complete", ["h1"]),   # trimmed, unreadable
            blk("b2", [mv(None, "active", "2026-10-27T08:00:00+00:00", ["h2"]),
                       mv("active", "complete", "2026-10-27T09:00:00+00:00", ["h2"])], "complete", ["h2"]),
            # out long ago, back in at a time that cannot be read: it may have ended inside the window
            blk("b3", [mv(None, "active", "2026-09-01T08:00:00+00:00", ["h3"]),
                       mv("active", "complete", "garbled", ["h3"])], "complete", ["h3"]),
        ])
        r = await run(db)
        assert r["undated_intervals"] == 2 and r["complete"] is False and r["turnout_minutes"] == {"h2": rec(60)}
    on_mongo(scenario)


def test_the_metric_needs_both_switches(monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_metrics")
    monkeypatch.delenv("FACILITY_FEATURES", raising=False)
    assert not mc.available(METRIC) and METRIC not in [c.id for c in mc.listed()]
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    assert mc.available(METRIC)
    monkeypatch.delenv("COMMS_FEATURES")
    assert not mc.available(METRIC)
    assert asyncio.run(mc.serve(METRIC, None, {"barn_id": "barn"})) is None


def test_the_contract_declares_recorded_moves_only():
    assert dict(mc.TURNOUT_INTERVALS.series) == {"turnout_minutes": "recorded", "ongoing_turnouts": "recorded",
                                                 "conflicting_intervals": "recorded", "unknown_intervals": "recorded"}
    assert "planned" in mc.TURNOUT_INTERVALS.date_basis and "never read" in mc.TURNOUT_INTERVALS.date_basis


# End to end: the producer's own writes, read through the analytics route.


BARN = "barn_tm"


@pytest.fixture
def app_db(isolated_app_database, monkeypatch):
    monkeypatch.setenv("COMMS_FEATURES", "report_metrics")
    monkeypatch.setenv("FACILITY_FEATURES", "turnout_plans")
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Turnout Metric Barn", "status": "active"})
    for uid, role in (("mgr_tm", "barn_manager"), ("groom_tm", "groom")):
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active"})
    db.horses.insert_one({"id": "h_comet", "barn_id": BARN, "name": "Comet"})
    return db


def test_moves_carried_out_through_the_app_are_read_as_an_interval(client, app_db):
    from core.auth import create_token

    def h(uid, role):
        return {"Authorization": f"Bearer {create_token(uid, role, BARN)}", "Content-Type": "application/json"}
    path = "/api/feature-modules/pasture-schedule/records"
    made = client.post(path, headers=h("mgr_tm", "barn_manager"),
                       json={"data": {"pasture": "North", "horse_names": "Comet", "status": "planned"}}).json()
    for status in ("active", "complete"):
        assert client.patch(f"{path}/{made['id']}", headers=h("groom_tm", "groom"),
                            json={"data": {"pasture": "North", "horse_names": "Comet", "status": status}}).status_code == 200
    row = app_db.pasture_schedules.find_one({"id": made["id"]})
    assert [m["to"] for m in row["move_history"]] == ["planned", "active", "complete"]
    # Place the carried-out moves 90 minutes apart (the app stamps them now).
    now = datetime.now(timezone.utc)
    from datetime import timedelta
    row["move_history"][1]["at"] = (now - timedelta(minutes=100)).isoformat()
    row["move_history"][2]["at"] = (now - timedelta(minutes=10)).isoformat()
    app_db.pasture_schedules.update_one({"id": made["id"]}, {"$set": {"move_history": row["move_history"]}})
    got = client.get(f"/api/analytics/metrics/{METRIC}", headers=h("mgr_tm", "barn_manager"))
    assert got.status_code == 200
    assert got.json()["turnout_minutes"] == {"h_comet": rec(90)}
    assert client.get(f"/api/analytics/metrics/{METRIC}", headers=h("groom_tm", "groom")).status_code == 403
