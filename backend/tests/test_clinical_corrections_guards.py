"""FF-06-R008-A: guards the main correction tests reach only through another check first.

The settled-head mutant run at 0782fbc3 (Mac 2, 23 Nov 2026) left three edits alive, because a test reached a
different check before the one each edit removed. These tests reach each guard directly. They live in their own file
so the other mutants' catches carry over: no source file or existing catching test changes with them.
"""
from __future__ import annotations

import asyncio
import os

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from core import clinical_corrections as cc, hlc_features
from test_clinical_corrections import (  # noqa: F401  (switched_on is a fixture)
    BARN, OTHER, _carry, _correct, _mark, _seed, _v, _vet, switched_on,
)


def test_refusal_itself_turns_away_barn_management_at_another_barn(client, isolated_app_database, switched_on):
    """Every route reads a row through the caller's own barn, so it never hands another barn's row to refusal().
    refusal() is the guard for any other caller (with_can_correct, the core functions), so it turns away staff whose
    barn isn't the horse's, even barn management, and a direct correction is refused with it."""
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    row = db.vet_records.find_one({"id": rid}, {"_id": 0})
    horse = db.horses.find_one({"id": "h1"}, {"_id": 0})   # at BARN, where the row was entered
    elsewhere = db.users.find_one({"id": "manager_x"}, {"_id": 0})   # barn management, at OTHER
    assert elsewhere["barn_id"] == OTHER and row["barn_id"] == BARN == horse["barn_id"]
    assert cc.refusal(elsewhere, row, horse) == cc.NOT_YOURS

    async def go():
        mongo = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            await cc.correct(mongo[db.name], elsewhere, "vet_records", row, horse, values={"title": "Lameness re-check"},
                             reason="Typed wrong", evidence_on_file=True, expected_version=0,
                             now="2026-11-23T00:00:00+00:00")
            return 200
        except HTTPException as exc:
            return exc.status_code
        finally:
            mongo.close()
    assert asyncio.run(go()) == 403
    assert db.vet_records.find_one({"id": rid}, {"_id": 0})["title"] == "Lameness exam"


def test_a_change_made_from_a_stale_version_is_told_it_changed_before_anything_else(client, isolated_app_database,
                                                                                    switched_on):
    """A form opened before the entry changed is refused as changed first, so the person reloads, rather than being
    asked to fix a reason they'd have to type again on the new version."""
    db = isolated_app_database
    _seed(db)
    rid = _vet(client)
    assert _correct(client, "manager", "vet-records", rid, changes={"title": "Lameness re-check"}, reason="Wrong page",
                    evidence_on_file=True).status_code == 200
    stale = _correct(client, "groom_g", "vet-records", rid, version=0, changes={"notes": "Right fore"}, reason="",
                     evidence_on_file=True)
    assert stale.status_code == 409 and stale.json()["detail"] == cc.CHANGED, stale.text
    marked = _mark(client, "groom_g", "vet-records", rid, "duplicate", version=0, reason="")
    assert marked.status_code == 409 and marked.json()["detail"] == cc.CHANGED, marked.text
    assert _v(db, rid) == 1


def test_a_move_with_the_switch_off_never_carries_an_entry_marked_on_the_wrong_horse(client, isolated_app_database,
                                                                                    monkeypatch):
    """An entry marked as on the wrong horse while the switch was on stays out of a move made after it's turned off:
    the move's own read leaves it out, as every reader does whatever the switch says. Its other entries still travel."""
    db = isolated_app_database
    _seed(db)
    monkeypatch.setenv(hlc_features.ENV_VAR, "clinical_corrections,historical_attribution")
    wrong, kept = _vet(client), _vet(client, title="Dental float")
    assert _mark(client, "manager", "vet-records", wrong, "wrong_horse", reason="Dasher's float").status_code == 200
    monkeypatch.setenv(hlc_features.ENV_VAR, "historical_attribution")   # the switch turned off again
    assert not cc.enabled()
    _carry(db, OTHER)
    assert db.vet_records.count_documents({"barn_id": OTHER, "carried_origin_id": wrong}) == 0
    assert db.vet_records.count_documents({"barn_id": OTHER, "carried_origin_id": kept}) == 1
