"""The one-off repair for riders who came of age before the adulthood
transition corrected rider rows (FF-04-R013 follow-up). Real MongoDB, in
process: inventory by default, --apply corrects through the same code a
completed transition uses."""
from __future__ import annotations

import os
from datetime import date, timedelta

import pytest

from test_care_editor_recovery import run_db
from core import adulthood, audit
from core.rider_access import adult_on_every_record
from scripts import repair_adult_rider_rows as repair


def _born_years_ago(years: int, days: int = 0) -> str:
    today = date.today()
    return (adulthood.adult_on(today, -years) - timedelta(days=days)).isoformat()


async def _seed(db):
    await db.student_profiles.insert_many([
        {"id": "sp-adult", "barn_id": "b1", "birthdate": _born_years_ago(19), "minor_status": "adult"},
        {"id": "sp-minor", "barn_id": "b1", "birthdate": _born_years_ago(15), "minor_status": "minor_13_to_17"},
        {"id": "sp-other-barn", "barn_id": "b2", "birthdate": _born_years_ago(20), "minor_status": "adult"},
    ])
    await db.riders.insert_many([
        {"id": "r-stale", "barn_id": "b1", "student_profile_id": "sp-adult", "age": 16, "minor_status": "adult"},
        {"id": "r-status", "barn_id": "b1", "student_profile_id": "sp-adult", "minor_status": "minor_13_to_17"},
        {"id": "r-own-birthdate", "barn_id": "b1", "student_profile_id": "sp-adult", "birthdate": _born_years_ago(12),
         "minor_status": "under_13"},
        {"id": "r-fine", "barn_id": "b1", "student_profile_id": "sp-adult", "age": 19, "minor_status": "adult"},
        {"id": "r-minor", "barn_id": "b1", "student_profile_id": "sp-minor", "age": 15, "minor_status": "minor_13_to_17"},
        {"id": "r-wrong-barn", "barn_id": "b1", "student_profile_id": "sp-other-barn", "age": 16},
        # sp-other-barn's own rider, flagged in its own barn: correcting it must not touch r-wrong-barn
        {"id": "r-home", "barn_id": "b2", "student_profile_id": "sp-other-barn", "age": 16},
        {"id": "r-blank", "barn_id": "b1", "student_profile_id": "sp-adult"},  # never said minor: not listed, not written
    ])


def _env(db, monkeypatch):
    monkeypatch.setenv("DB_NAME", db.name)


def test_the_inventory_lists_only_adults_whose_row_still_says_minor_and_writes_nothing(monkeypatch):
    async def check(db):
        await _seed(db)
        _env(db, monkeypatch)
        before = await db.riders.find({}, {"_id": 0}).to_list(20)
        report = await repair.run(apply=False)
        listed = {r["rider_id"]: r for r in report["riders_to_correct"]}
        assert set(listed) == {"r-stale", "r-status", "r-own-birthdate", "r-home"}
        assert listed["r-stale"]["typed_age_not_adult"] and listed["r-status"]["minor_status_not_adult"]
        assert listed["r-own-birthdate"]["has_own_birthdate"] is True
        assert all("age" not in r and "birthdate" not in r for r in report["riders_to_correct"]), "no personal facts"
        assert await db.riders.find({}, {"_id": 0}).to_list(20) == before
        assert report["rider_ids_updated"] == []
    run_db(check)


def test_apply_corrects_them_as_a_completed_transition_would(monkeypatch):
    calls = []

    async def capture(**kwargs):
        calls.append(kwargs)
    monkeypatch.setattr(audit, "record", capture)

    async def check(db):
        await _seed(db)
        _env(db, monkeypatch)
        report = await repair.run(apply=True)
        assert sorted(report["rider_ids_updated"]) == ["r-home", "r-stale", "r-status"]
        assert report["rider_ids_birthdate_conflict"] == ["r-own-birthdate"]
        stale = await db.riders.find_one({"id": "r-stale"}, {"_id": 0})
        assert stale["age"] == 19 and stale["minor_status"] == "adult"
        assert await adult_on_every_record(db, stale)
        assert await adult_on_every_record(db, await db.riders.find_one({"id": "r-status"}, {"_id": 0}))
        untouched = {r["id"]: r for r in await db.riders.find({"id": {"$in": ["r-own-birthdate", "r-minor", "r-wrong-barn"]}},
                                                             {"_id": 0}).to_list(5)}
        assert untouched["r-own-birthdate"]["minor_status"] == "under_13"
        assert untouched["r-minor"]["age"] == 15 and untouched["r-wrong-barn"]["age"] == 16, "another barn's row stays"
        assert await db.riders.find_one({"id": "r-blank"}, {"_id": 0}) == {"id": "r-blank", "barn_id": "b1",
                                                                         "student_profile_id": "sp-adult"}
        audited = [c for c in calls if c["action"] == "identity.adulthood.rider_row_updated"]
        assert sorted(c["resource_id"] for c in audited) == ["r-home", "r-stale", "r-status"]
        assert {c["metadata"]["source"] for c in audited} == {"repair_adult_rider_rows"}
        # a second run finds nothing left to correct but the conflict row
        again = await repair.run(apply=False)
        assert [r["rider_id"] for r in again["riders_to_correct"]] == ["r-own-birthdate"]
    run_db(check)
