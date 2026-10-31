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
            "services": [], "follow_up": {"due_date": "2026-12-17", "services": []}}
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
        _record(db, follow_up={"due_date": "2027-01-07"})
    assert err.value.status_code == 409 and err.value.detail["code"] == "provider_visit_entry_changed"
    assert db[cpv.COLLECTION].rows[0]["follow_up"]["due_date"] == "2026-12-17"


def test_a_renamed_provider_or_an_empty_follow_up_written_another_way_is_the_same_entry():
    db = _seeded_db()
    _record(db, follow_up=None)
    for same in ({"provider": {"user_id": "farrier-1", "name": "Sam Shoer (renamed)"}}, {"follow_up": {}},
                 {"follow_up": {"due_date": None, "services": []}}, {"services": None}):
        again = _record(db, **{"follow_up": None, **same})
        assert again["replayed"] is True, same
    assert len(db[cpv.COLLECTION].rows) == 1


def test_a_corrected_result_supersedes_and_keeps_the_earlier_facts():
    db = _seeded_db()
    _record(db)
    newer = _record(db, result_version=2, follow_up={"due_date": "2027-01-07"})
    assert newer["superseded"] is True and newer["entry"]["result_version"] == 2
    row = db[cpv.COLLECTION].rows[0]
    assert row["follow_up"]["due_date"] == "2027-01-07"
    assert row["previous_versions"][0]["follow_up"]["due_date"] == "2026-12-17"
    stale = _record(db, result_version=1)  # a late retry of version 1 changes nothing
    assert stale["stale"] is True and stale["entry"]["result_version"] == 2
    assert db[cpv.COLLECTION].rows[0]["follow_up"]["due_date"] == "2027-01-07"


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
    for bad in ({"completed_at": "2026-11-05T15:00:00"}, {"category": ""}, {"category": "Lame left fore, see me"},
                {"services": ["Front shoes reset"]}, {"services": "x"}, {"follow_up": "Back in 6 weeks"},
                {"follow_up": {"due_date": "soon"}}, {"follow_up": {"due_date": "20261217"}},
                {"follow_up": {"due_date": "2026-W51-4"}}, {"follow_up": {"due_date": "1999-12-31"}},
                {"follow_up": {"due_date": "2100-01-01"}}, {"follow_up": {"due_date": 20261217}},
                {"follow_up": {"notes": "x"}}, {"follow_up": {"services": ["owner was late again"]}},
                {"follow_up": {"services": ""}}, {"provider": {"name": "No id"}}, {"completed_at": "1999-12-31T23:00:00+00:00"},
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
        assert len(visits) == 1 and visits[0]["services"] == [] and visits[0]["category"] == "farrier"
        assert visits[0]["follow_up"] == {"due_date": "2026-12-17", "services": []}
        assert "fingerprint" not in visits[0] and "result" not in visits[0]
    other = _user("manager-b2", "barn_manager", barn_id="barn-2")
    assert _client(db, other).get("/api/horse-ledger/horse-2/history").status_code == 404


def test_a_providers_free_text_notes_are_refused():
    db = _seeded_db()
    with pytest.raises(HTTPException) as err:
        _record(db, result="Shod all round; owner was late again")
    assert err.value.status_code == 422 and err.value.detail["code"] == "provider_visit_notes_guarded"
    assert db[cpv.COLLECTION].rows == []
    assert "result" not in _record(db)["entry"]  # result=None is the only accepted value


def test_staff_and_vet_readers_see_no_provider_free_text():
    """Founder, 31 Oct 13:10Z: notes stay guarded. An entry written before the guard, holding free text in
    result and follow_up, shows neither to anyone who reads the ledger."""
    db = _seeded_db()
    _record(db)
    row = db[cpv.COLLECTION].rows[0]
    row["result"] = "PRIVATE-NOTE owner was late again"
    row["follow_up"] = "PRIVATE-FOLLOW owes for the last two visits"
    row["services"] = ["PRIVATE-SERVICE trimmed, horse very sour"]
    row["category"] = "PRIVATE-CATEGORY lame"
    row["previous_versions"] = [{"result_version": 0, "result": "PRIVATE-OLDER", "services": ["PRIVATE-OLDER"],
                                 "follow_up": "PRIVATE-OLDER", "category": "farrier"}]
    readers = [MANAGER, OWNER, _user("groom-1", "groom"), _user("trainer-1", "trainer"), _user("vet-1", "vet"),
               _user("staff-1", "staff"), _user("admin-1", "admin")]
    for who in readers:
        r = _client(db, who).get("/api/horse-ledger/horse-2/history")
        assert r.status_code == 200, (who["id"], r.text)
        assert "PRIVATE" not in r.text, who["id"]
        visit = next(i for i in r.json()["items"] if i["entry_type"] == "provider_visit")
        assert "result" not in visit and visit["follow_up"] is None and visit["services"] == [], who["id"]
        assert visit["category"] == "other", who["id"]  # an unknown category is never shown as text
    # a newer version clears the older text from the entry instead of carrying it forward
    _record(db, result_version=2)
    row = db[cpv.COLLECTION].rows[0]
    assert row.get("result") is None and "PRIVATE" not in str(row)


def test_care_keeps_the_same_visit_categories_as_providers():
    from core import provider_visits
    assert cpv.CATEGORIES == provider_visits.CATEGORIES
