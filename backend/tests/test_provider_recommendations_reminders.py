"""Providers 4d (founder 20c; lead, 9 Nov 2026): a recommendation nobody has decided for seven days gets one reminder
to each side still to decide it. Seven days count from when it was made, or from when that side's deciders changed (a
move for management, an ownership change for the owner side), whichever is later, so a new barn or new owners get their
own reminder. Stable ids and a stamp after sending: never twice. Runs in the daily care-reminders loop.

Real application, normal JWT, test DB; the decisions tests' world."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from motor.motor_asyncio import AsyncIOMotorClient

from core import provider_recommendations as pr
from test_provider_recommendations_decisions import ELSEWHERE, MANAGER, OWNER, STRANGER, VET, _decide, _made, _notices, _world

EVENT = "provider.recommendation.reminder"
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv("PROVIDER_FEATURES", "provider_recommendations")


def _sweep(db, now=NOW):
    async def go():
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await pr.remind_undecided(motor[db.name], now=now)
        finally:
            motor.close()
    return asyncio.run(go())


def _age(db, rid, days):
    db.provider_recommendations.update_one({"id": rid}, {"$set": {"created_at": (NOW - timedelta(days=days)).isoformat()}})


def test_off_reminds_nobody(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "medication")
    _age(db, rid, 10)
    monkeypatch.setenv("PROVIDER_FEATURES", "")
    assert _sweep(db)["reminded"] == 0 and db.notifications.count_documents({"event_type": EVENT}) == 0


def test_after_seven_days_each_side_still_to_decide_is_reminded_once(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    fresh, old = _made(client, "medication"), _made(client, "feed")
    _age(db, fresh, 6)
    _age(db, old, 8)
    assert _sweep(db)["reminded"] == 2   # the old one, both sides
    [owner] = _notices(db, OWNER, EVENT)
    [manager] = _notices(db, MANAGER, EVENT)
    assert owner["link"] == "/owner/horses/pvs-h1" and manager["link"] == "/horses/pvs-h1"
    assert "feed" in owner["title"] and "was still waiting for your decision when this was sent" in owner["summary"]
    assert "12 Nov 2026" in owner["summary"]   # when it was made: true whenever it is read
    assert _notices(db, VET, EVENT) == []
    assert db.provider_recommendations.find_one({"id": old})["reminded"].keys() == {"owner", "management"}
    sent = db.notifications.count_documents({"event_type": EVENT})   # each deciding person (the barn has two in management)
    assert _sweep(db)["reminded"] == 0 and db.notifications.count_documents({"event_type": EVENT}) == sent   # never twice


def test_only_the_side_still_to_decide_is_reminded(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "medication")
    _decide(client, rid, "owner", "accept", OWNER)
    _age(db, rid, 9)
    assert _sweep(db)["reminded"] == 1
    assert _notices(db, OWNER, EVENT) == [] and len(_notices(db, MANAGER, EVENT)) == 1


def test_decided_and_withdrawn_ones_are_never_reminded(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    declined, withdrawn = _made(client, "turnout"), _made(client, "feed")
    _decide(client, declined, "owner", "decline", OWNER)
    client.post(f"/api/service-provider/recommendations/{withdrawn}/withdraw",
                headers=__import__("test_provider_recommendations_decisions").h(VET))
    for rid in (declined, withdrawn):
        _age(db, rid, 30)
    assert _sweep(db)["reminded"] == 0


def test_a_new_barn_gets_its_own_reminder_seven_days_after_the_move(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "medication")
    _decide(client, rid, "owner", "accept", OWNER)
    _age(db, rid, 20)
    assert _sweep(db)["reminded"] == 1 and len(_notices(db, MANAGER, EVENT)) == 1   # barn A, reminded
    moved = NOW - timedelta(days=3)
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"barn_id": "pdr-barn-2", "moved_at": moved.isoformat()}})
    assert _sweep(db)["reminded"] == 0   # barn B has had it three days
    assert _sweep(db, now=moved + timedelta(days=8))["reminded"] == 1
    assert len(_notices(db, ELSEWHERE, EVENT)) == 1 and len(_notices(db, MANAGER, EVENT)) == 1


def test_the_daily_loop_runs_the_sweep_on_its_own():
    source = (Path(__file__).resolve().parents[1] / "core" / "lifespan.py").read_text()
    loop = source[source.index("async def _care_reminders_loop"):source.index("if os.environ.get(\"DISABLE_CARE_REMINDERS\"")]
    assert "await remind_undecided(db)" in loop and loop.count("except Exception:") == 2


def test_new_owners_get_their_own_reminder_seven_days_after_the_sale(client, isolated_app_database):
    db = isolated_app_database
    _world(db)
    rid = _made(client, "exercise")
    _age(db, rid, 20)
    assert _sweep(db)["reminded"] == 1 and len(_notices(db, OWNER, EVENT)) == 1
    sold = NOW - timedelta(days=3)
    db.horses.update_one({"id": "pvs-h1"}, {"$set": {"owner_id": STRANGER, "ownership_transfer_last_at": sold.isoformat()}})
    assert _sweep(db)["reminded"] == 0   # the new owner has had it three days
    assert _sweep(db, now=sold + timedelta(days=8))["reminded"] == 1
    assert len(_notices(db, STRANGER, EVENT)) == 1 and len(_notices(db, OWNER, EVENT)) == 1


def test_the_made_on_day_is_the_barns_day(client, isolated_app_database):
    """Made at 19:00 on 11 Nov in the barn's timezone (America/Chicago) is 01:00 on 12 Nov UTC: the notice says 11 Nov."""
    db = isolated_app_database
    _world(db)
    rid = _made(client, "exercise")
    db.provider_recommendations.update_one({"id": rid}, {"$set": {"created_at": "2026-11-12T01:00:00+00:00"}})
    _sweep(db)
    [told] = _notices(db, OWNER, EVENT)
    assert "made on 11 Nov 2026" in told["summary"]


def test_every_open_one_is_read_and_one_bad_row_never_stops_the_rest(client, isolated_app_database):
    """Recommendations never expire, so the sweep reads every open one, not the oldest few hundred."""
    db = isolated_app_database
    _world(db)
    old = (NOW - timedelta(days=60)).isoformat()
    db.provider_recommendations.insert_many([
        {"id": f"pdr-old-{n}", "horse_id": f"pdr-gone-{n}", "barn_id": "pvs-barn", "provider_user_id": VET, "kind": "feed",
         "status": "open", "open_key": f"{VET}:pdr-gone-{n}:feed", "created_at": old} for n in range(501)])
    db.provider_recommendations.insert_one({"id": "pdr-bad", "horse_id": "pvs-h1", "barn_id": "pvs-barn", "provider_user_id": VET,
                                            "kind": "medication", "status": "open", "open_key": f"{VET}:pvs-h1:bad",
                                            "created_at": old, "owner_decision": "not a decision"})
    rid = _made(client, "exercise")
    _age(db, rid, 8)
    result = _sweep(db)
    assert result["failed"] == 1 and len(_notices(db, OWNER, EVENT)) == 1   # the real one, behind 502 older rows
