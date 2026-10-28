"""FF-37-R005: trainer coaching time keeps booked lesson minutes, sessions
whose hours cannot be measured, and explicit actual minutes apart; booked
time is never counted as actual, overlaps count once, the substitute who
taught is credited, and missing data reads no_telemetry, never zero.

Real Mongo, behind COMMS_FEATURES=report_metrics.
"""
import asyncio
import uuid
from datetime import datetime, timezone

import pytest

from core import metric_contracts as mc
from core.mongo import mongo_client_kwargs

AS_OF = datetime(2026, 10, 28, 12, tzinfo=timezone.utc)
EMPTY = {"value": None, "missing": "no_telemetry"}


@pytest.fixture
def on_mongo(mongo_url, _require_mongo):
    from motor.motor_asyncio import AsyncIOMotorClient

    def run(scenario):
        async def go():
            client = AsyncIOMotorClient(mongo_url, serverSelectionTimeoutMS=5000, **mongo_client_kwargs(mongo_url))
            db = client["es_coaching_metric_test_" + uuid.uuid4().hex]
            try:
                await scenario(db)
            finally:
                await client.drop_database(db.name)
                client.close()
        asyncio.run(go())
    return run


def lesson(lid, trainer, start, minutes=60, **extra):
    return {"id": lid, "barn_id": "barn", "trainer_id": trainer, "start_time": start, "duration_min": minutes, "completed": True, **extra}


def test_booked_minutes_union_overlaps_and_never_count_as_actual(on_mongo):
    async def scenario(db):
        await db.lessons.insert_many([
            lesson("l1", "t1", "2026-10-27T15:00:00+00:00"),
            lesson("l2", "t1", "2026-10-27T15:30:00+00:00"),          # overlaps l1 by 30 minutes
            lesson("l3", "t1", "2026-10-20T09:00:00+00:00", 45),
            lesson("l4", "t2", "2026-10-26T10:00:00+00:00", substitution_state="substituted", substitute_trainer_id="t3"),
            lesson("l5", "t1", "2026-10-27T18:00:00+00:00", completed=False),   # not completed
            lesson("l6", "t1", "2026-10-27T19:00:00+00:00", cancelled=True),
            lesson("l7", "t1", "2026-09-01T10:00:00+00:00"),         # outside the 30 days
            {**lesson("l8", "t1", "2026-10-27T08:00:00+00:00"), "barn_id": "other"},   # another barn
        ])
        await db.training.insert_many([
            {"id": "s1", "barn_id": "barn", "trainer_id": "t2", "date": "2026-10-25"},
            {"id": "s2", "barn_id": "barn", "trainer_id": "t1", "date": "2026-09-20"},   # outside the window
            {"id": "s3", "barn_id": "other", "trainer_id": "t1", "date": "2026-10-25"},  # another barn
        ])
        r = mc.conform(mc.COACHING_TIME, await mc.trainer_coaching_time(db, "barn", as_of=AS_OF))
        assert r["booked_lesson_minutes"] == {"t1": {"value": 135, "fact_kind": "booked"}, "t2": EMPTY,
                                              "t3": {"value": 60, "fact_kind": "booked"}}
        assert r["sessions_with_unknown_hours"] == {"t1": {"value": 3, "fact_kind": "recorded"},
                                                    "t2": {"value": 1, "fact_kind": "recorded"},
                                                    "t3": {"value": 1, "fact_kind": "recorded"}}
        assert r["explicit_actual_minutes"] == {"t1": EMPTY, "t2": EMPTY, "t3": EMPTY}
        assert r["complete"] is True and r["unattributed_sessions"] == 0
    on_mongo(scenario)


def test_no_coaching_records_is_no_telemetry_not_zero(on_mongo):
    async def scenario(db):
        r = mc.conform(mc.COACHING_TIME, await mc.trainer_coaching_time(db, "barn", as_of=AS_OF))
        assert r["booked_lesson_minutes"] == r["sessions_with_unknown_hours"] == r["explicit_actual_minutes"] == EMPTY
    on_mongo(scenario)


def test_sessions_without_a_trainer_are_counted_as_unattributed(on_mongo):
    async def scenario(db):
        await db.lessons.insert_one(lesson("l1", None, "2026-10-27T15:00:00+00:00"))
        await db.training.insert_one({"id": "s1", "barn_id": "barn", "date": "2026-10-27"})
        r = await mc.trainer_coaching_time(db, "barn", as_of=AS_OF)
        assert r["unattributed_sessions"] == 2 and r["booked_lesson_minutes"] == EMPTY
    on_mongo(scenario)


def test_a_capped_read_says_it_is_incomplete(on_mongo, monkeypatch):
    async def scenario(db):
        monkeypatch.setattr(mc, "COACHING_MAX_ROWS", 1)
        await db.lessons.insert_many([lesson("l1", "t1", "2026-10-27T15:00:00+00:00"),
                                      lesson("l2", "t1", "2026-10-26T15:00:00+00:00")])
        r = await mc.trainer_coaching_time(db, "barn", as_of=AS_OF)
        assert r["complete"] is False
    on_mongo(scenario)


def test_the_union_counts_shared_time_once():
    t = lambda h, m=0: datetime(2026, 10, 27, h, m, tzinfo=timezone.utc)
    assert mc._union_minutes([(t(9), t(10)), (t(9, 30), t(11)), (t(13), t(14))]) == 180
    assert mc._union_minutes([(t(9), t(12)), (t(10), t(11))]) == 180
    assert mc._union_minutes([]) == 0


def test_the_metric_is_dormant_until_switched_on(monkeypatch):
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    assert not mc.available("trainer.coaching_time")
    assert "trainer.coaching_time" not in [c.id for c in mc.listed()]
    assert asyncio.run(mc.serve("trainer.coaching_time", None, {"barn_id": "barn"})) is None
    monkeypatch.setenv("COMMS_FEATURES", "report_metrics")
    assert mc.available("trainer.coaching_time") and "trainer.coaching_time" in [c.id for c in mc.listed()]
    assert mc.available("adoption.barn_setup_progress")      # a metric without a switch is unaffected


def test_the_contract_never_mixes_booked_into_actual():
    series = dict(mc.COACHING_TIME.series)
    assert series == {"booked_lesson_minutes": "booked", "sessions_with_unknown_hours": "recorded",
                      "explicit_actual_minutes": "recorded"}
    with pytest.raises(mc.ContractError):
        mc.conform(mc.COACHING_TIME, {"metric": "trainer.coaching_time", "version": 1,
                                      "booked_lesson_minutes": {"t1": {"value": 60, "fact_kind": "recorded"}},
                                      "sessions_with_unknown_hours": EMPTY, "explicit_actual_minutes": EMPTY})


# Review findings (28 Oct): attribution for substituted sessions and
# trainer_user_id rows, unreadable rows counted, the barn's clock, route dormancy.

def test_a_substituted_session_and_a_trainer_user_id_lesson_credit_who_taught(on_mongo):
    async def scenario(db):
        await db.barns.insert_one({"id": "barn", "timezone": "UTC"})
        await db.lessons.insert_one({**lesson("l1", None, "2026-10-27T15:00:00+00:00"), "trainer_user_id": "t9"})
        await db.training.insert_many([
            {"id": "s1", "barn_id": "barn", "trainer_id": "t1", "date": "2026-10-25",
             "substitution_state": "substituted", "substitute_trainer_id": "t3"},
            {"id": "s2", "barn_id": "barn", "trainer_id": "t1", "date": "2026-10-26", "status": "cancelled"}])
        r = mc.conform(mc.COACHING_TIME, await mc.trainer_coaching_time(db, "barn", as_of=AS_OF))
        assert r["booked_lesson_minutes"]["t9"] == {"value": 60, "fact_kind": "booked"}
        assert "t1" not in r["sessions_with_unknown_hours"] and r["sessions_with_unknown_hours"]["t3"]["value"] == 1
        assert r["unattributed_sessions"] == 0
    on_mongo(scenario)


def test_unreadable_records_are_counted_and_the_result_says_incomplete(on_mongo):
    async def scenario(db):
        await db.barns.insert_one({"id": "barn", "timezone": "UTC"})
        await db.lessons.insert_many([
            lesson("l1", "t1", "2026-10-27T15:00:00+00:00"),
            lesson("l2", "t1", "2026-10-27T17:00:00+00:00", minutes=True),      # a boolean is not a length
            lesson("l3", "t1", "2026-10-27Tnot-a-time"),
            lesson("l4", "t1", "2026-09-28T01:00:00+00:00", minutes=0),   # before the window: not judged
        ])
        await db.training.insert_many([{"id": "s1", "barn_id": "barn", "trainer_id": "t1", "date": "2026-10-27 extra"},
                                       {"id": "s2", "barn_id": "barn", "trainer_id": "t1", "date": "2026-1x-05"}])
        r = await mc.trainer_coaching_time(db, "barn", as_of=AS_OF)
        assert r["skipped_records"] == 3 and r["complete"] is False and r["capped"] is False
        assert r["booked_lesson_minutes"]["t1"]["value"] == 60
        assert r["sessions_with_unknown_hours"]["t1"]["value"] == 2   # l1 and the readable session
    on_mongo(scenario)


def test_the_window_runs_on_the_barns_clock(on_mongo):
    async def scenario(db):
        await db.barns.insert_one({"id": "barn", "timezone": "America/Chicago"})
        await db.lessons.insert_many([
            lesson("l1", "t1", "2026-10-28T06:30:00"),          # naive: 06:30 in Chicago, 11:30 UTC, before as_of
            lesson("l2", "t1", "2026-10-28T07:30:00"),          # naive: 12:30 UTC, after as_of
            lesson("l3", "t1", "2026-09-28T12:00:00+00:00"),    # exactly the start of the window: counted
            lesson("l4", "t1", "2026-10-28T12:00:00+00:00"),    # exactly as_of: not counted
        ])
        await db.training.insert_many([
            {"id": "s1", "barn_id": "barn", "trainer_id": "t1", "date": "2026-09-28"},   # the day the window opens: excluded
            {"id": "s2", "barn_id": "barn", "trainer_id": "t1", "date": "2026-09-29"},
            {"id": "s3", "barn_id": "barn", "trainer_id": "t1", "date": "2026-10-28"}])
        r = await mc.trainer_coaching_time(db, "barn", as_of=AS_OF)
        assert r["timezone"] == "America/Chicago"
        assert r["booked_lesson_minutes"]["t1"]["value"] == 120          # l1 and l3
        assert r["sessions_with_unknown_hours"]["t1"]["value"] == 4      # l1, l3, s2, s3
    on_mongo(scenario)


def test_switched_off_the_route_neither_lists_nor_serves_the_metric(monkeypatch):
    from test_metric_contracts import _api
    monkeypatch.delenv("COMMS_FEATURES", raising=False)
    manager, _db = _api({"id": "m", "role": "barn_manager", "barn_id": "barn"})
    assert "trainer.coaching_time" not in [m["id"] for m in manager.get("/api/analytics/metrics").json()["metrics"]]
    assert manager.get("/api/analytics/metrics/trainer.coaching_time").status_code == 404
