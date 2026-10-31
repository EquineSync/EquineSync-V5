"""Completed provider visits in the horse's care ledger (FF-08; Providers FF-46-R008).
Fake DB, no network, no Mongo.
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from core import care_provider_visits as cpv
from routes.horse_ledger import build_router

from .test_community_help import MANAGER, OWNER, _seeded_db, _user

PROVIDER = {"user_id": "farrier-1", "name": "Sam Shoer"}


def run(coro):
    return asyncio.run(coro)


def _record(db, **over):
    args = {"barn_id": "barn-1", "visit_id": "visit-1", "horse_id": "horse-2", "result_version": 1, "provider": PROVIDER,
            "completed_at": "2026-11-05T15:00:00+00:00", "category": "farrier",
            "services": ["Front shoes reset"], "result": "Shod all round", "follow_up": "Back in 6 weeks"}
    args.update(over)
    return run(cpv.record_completed_visit(db, **args))


def test_a_completed_visit_is_recorded_once_with_its_provenance():
    db = _seeded_db()
    first = _record(db)
    assert first["replayed"] is False and first["entry"]["provider_name"] == "Sam Shoer"
    assert first["entry"]["source"] == {"system": "provider_visit", "source_id": "visit-1", "author_user_id": "farrier-1"}
    again = _record(db)
    assert again["replayed"] is True and again["entry"]["id"] == first["entry"]["id"]
    assert len(db[cpv.COLLECTION].rows) == 1
    assert db.written == {cpv.COLLECTION}
    other_horse = _record(db, horse_id="horse-1")
    assert other_horse["replayed"] is False and other_horse["entry"]["id"] != first["entry"]["id"]


def test_the_same_visit_with_different_details_is_refused_not_overwritten():
    db = _seeded_db()
    _record(db)
    with pytest.raises(HTTPException) as err:
        _record(db, result="Lame left fore")
    assert err.value.status_code == 409 and err.value.detail["code"] == "provider_visit_entry_changed"
    assert db[cpv.COLLECTION].rows[0]["result"] == "Shod all round"


def test_a_renamed_provider_or_reordered_services_is_the_same_entry():
    db = _seeded_db()
    _record(db, services=["Trim", "Front shoes reset"])
    again = _record(db, provider={"user_id": "farrier-1", "name": "Sam Shoer (renamed)"},
                    services=["Front shoes reset", "Trim"])
    assert again["replayed"] is True and len(db[cpv.COLLECTION].rows) == 1


def test_a_corrected_result_supersedes_and_keeps_the_earlier_facts():
    db = _seeded_db()
    _record(db)
    newer = _record(db, result_version=2, result="Shod all round; pulled a nail, reset")
    assert newer["superseded"] is True and newer["entry"]["result_version"] == 2
    row = db[cpv.COLLECTION].rows[0]
    assert row["result"].endswith("reset") and row["previous_versions"][0]["result"] == "Shod all round"
    stale = _record(db, result_version=1)  # a late retry of version 1 changes nothing
    assert stale["stale"] is True and stale["entry"]["result_version"] == 2
    assert db[cpv.COLLECTION].rows[0]["result"].endswith("reset")


def test_a_result_no_longer_complete_leaves_the_history():
    db = _seeded_db()
    _record(db)
    assert run(cpv.retract_completed_visit(db, barn_id="barn-1", visit_id="visit-1", horse_id="horse-2",
                                           result_version=2))["retracted"] is True
    r = _client(db, OWNER).get("/api/horse-ledger/horse-2/history")
    assert [i for i in r.json()["items"] if i["entry_type"] == "provider_visit"] == []
    assert _record(db, result_version=2)["stale"] is True  # the retracting version itself, retried
    assert _record(db)["stale"] is True
    # completed again by a later correction: back in the history
    _record(db, result_version=3)
    r = _client(db, OWNER).get("/api/horse-ledger/horse-2/history")
    assert len([i for i in r.json()["items"] if i["entry_type"] == "provider_visit"]) == 1
    # an older retraction arriving late does not hide the newer completion
    assert run(cpv.retract_completed_visit(db, barn_id="barn-1", visit_id="visit-1", horse_id="horse-2",
                                           result_version=2))["retracted"] is False


def test_a_retraction_before_the_completion_keeps_the_late_completion_out():
    db = _seeded_db()
    # version 1 (completed) is still being retried when version 2 (partial) retracts it
    early = run(cpv.retract_completed_visit(db, barn_id="barn-1", visit_id="visit-1", horse_id="horse-2",
                                            result_version=2))
    assert early["retracted"] is True and early["entry"]["result_version"] == 2
    assert _record(db)["stale"] is True
    r = _client(db, OWNER).get("/api/horse-ledger/horse-2/history")
    assert [i for i in r.json()["items"] if i["entry_type"] == "provider_visit"] == []
    # completed again by version 3: the placeholder is superseded and the visit shows
    assert _record(db, result_version=3)["superseded"] is True
    row = db[cpv.COLLECTION].rows[0]
    assert row["provider_user_id"] == "farrier-1" and row["source"]["author_user_id"] == "farrier-1"
    r = _client(db, OWNER).get("/api/horse-ledger/horse-2/history")
    assert len([i for i in r.json()["items"] if i["entry_type"] == "provider_visit"]) == 1


def test_only_owner_visible_facts_are_accepted():
    db = _seeded_db()
    with pytest.raises(TypeError):
        _record(db, internal_notes="Owner is difficult")  # there is no notes field
    for bad in ({"completed_at": "2026-11-05T15:00:00"}, {"category": ""}, {"services": ["x"] * 21},
                {"result": "x" * 1001}, {"provider": {"name": "No id"}}, {"completed_at": "1999-12-31T23:00:00+00:00"},
                {"completed_at": "2100-01-01T00:00:00+00:00"}, {"completed_at": "0001-01-01T00:00:00+14:00"},
                {"horse_id": 7}, {"barn_id": {"$ne": None}}, {"result_version": 0}, {"result_version": True}):
        with pytest.raises(HTTPException) as err:
            _record(db, **bad)
        assert err.value.status_code == 422, bad
    assert db[cpv.COLLECTION].rows == []


def test_a_horse_of_another_barn_is_not_found():
    db = _seeded_db()
    with pytest.raises(HTTPException) as err:
        _record(db, barn_id="barn-2")
    assert err.value.status_code == 404 and db[cpv.COLLECTION].rows == []


def _client(db, user):
    async def current():
        return dict(user)
    app = FastAPI()
    app.include_router(build_router(db=db, get_current_user=current), prefix="/api")
    return TestClient(app)


def test_the_ledger_history_shows_the_visit_to_staff_and_the_owner():
    db = _seeded_db()
    _record(db)
    for who in (MANAGER, OWNER):
        r = _client(db, who).get("/api/horse-ledger/horse-2/history")
        assert r.status_code == 200, (who["id"], r.text)
        visits = [i for i in r.json()["items"] if i["entry_type"] == "provider_visit"]
        assert len(visits) == 1 and visits[0]["services"] == ["Front shoes reset"]
        assert visits[0]["follow_up"] == "Back in 6 weeks" and "fingerprint" not in visits[0]
    other = _user("manager-b2", "barn_manager", barn_id="barn-2")
    assert _client(db, other).get("/api/horse-ledger/horse-2/history").status_code == 404
