"""The merge journal's two lookups for Care's hold after a merge (design B, approved by the lead 13 Nov 2026):
``horse_merge_run.moved_from`` (which profiles a row was moved off, oldest run first) and ``moved_out_of`` (which rows
runs moved off a profile), with their indexes.

Real application, test DB, behind HLC_FEATURES=merge_moves_records: two real runs through the preview, merge and
continue routes, S into K and then K into L, so a row moved twice names both profiles in order."""
from __future__ import annotations

import asyncio
import os

import pytest

from core import hlc_features, horse_merge_run as run_module
from core.auth import create_token

BARN = "barn_mjl"


def _headers(uid="mjl_admin", role="admin"):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "Journal Lookups", "status": "active", "timezone": "America/Denver"})
    db.users.insert_one({"id": "mjl_admin", "email": "mjl_admin@example.test", "full_name": "mjl_admin", "role": "admin",
                         "barn_id": BARN, "email_verified": True, "account_status": "active", "role_status": "active",
                         "minor_status": "adult"})
    db.horses.insert_many([{"id": h, "barn_id": BARN, "name": name, "status": "active"}
                           for h, name in (("h_s", "Comet"), ("h_k", "comet"), ("h_l", "COMET"))])
    db.tasks.insert_many([{"id": "t_s", "barn_id": BARN, "linked_horse_ids": ["h_s"], "status": "pending"},
                          {"id": "t_k", "barn_id": BARN, "linked_horse_ids": ["h_k"], "status": "pending"},
                          {"id": "t_l", "barn_id": BARN, "linked_horse_ids": ["h_l"], "status": "pending"}])
    db.medications.insert_one({"id": "m_s", "barn_id": BARN, "horse_id": "h_s", "name": "Bute"})


def _merge(client, target, source):
    version = client.get(f"/api/horses/{target}/merge-preview?source_horse_id={source}", headers=_headers()).json()["version"]
    made = client.post(f"/api/horses/{target}/merge", headers=_headers(),
                       json={"source_horse_id": source, "reason": "Entered twice", "preview_version": version})
    assert made.status_code == 200, made.text
    run = made.json()["run"]
    for _ in range(20):
        if run["state"] != "running":
            break
        run = client.post(f"/api/horses/{target}/merge-runs/{run['id']}/continue", headers=_headers()).json()
    assert run["state"] == "completed", run


async def _with_motor(db_name, call):
    from motor.motor_asyncio import AsyncIOMotorClient
    motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
    try:
        return await call(motor[db_name])
    finally:
        motor.close()


def _ask(db, call):
    return asyncio.run(_with_motor(db.name, call))


def _moved_from(mdb, collection, row_ids, barn_id=BARN):
    return run_module.moved_from(mdb, collection, row_ids, barn_id=barn_id)


def test_a_row_moved_twice_names_both_profiles_oldest_first(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _merge(client, "h_k", "h_s")                                          # S into K
    _merge(client, "h_l", "h_k")                                          # then K into L
    ids = {t["id"]: t["_id"] for t in db.tasks.find({}, {"id": 1})}
    assert db.tasks.find_one({"id": "t_s"})["linked_horse_ids"] == ["h_l"]
    found = _ask(db, lambda mdb: _moved_from(mdb, "tasks", [ids["t_s"], ids["t_k"], ids["t_l"], ids["t_s"]]))
    assert found == {ids["t_s"]: ["h_s", "h_k"], ids["t_k"]: ["h_k"]}    # never moved: left out; asked twice: once
    assert _ask(db, lambda mdb: _moved_from(mdb, "medications", [ids["t_s"]])) == {}   # its collection only
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", [])) == {}


def test_a_row_asked_for_by_its_id_field_is_still_found(client, isolated_app_database):
    """The journal records a row by its _id, but a task names its template by its id field: a row asked for that way,
    or both ways, is answered under each key it was asked by, never read as unmoved."""
    db = isolated_app_database
    _seed(db)
    _merge(client, "h_k", "h_s")
    _merge(client, "h_l", "h_k")
    oid = db.tasks.find_one({"id": "t_s"})["_id"]
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", ["t_s"])) == {"t_s": ["h_s", "h_k"]}
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", ["t_s", oid, "t_l", "nothing"])) == {
        "t_s": ["h_s", "h_k"], oid: ["h_s", "h_k"]}


def test_the_rows_moved_off_a_profile_by_collection(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _merge(client, "h_k", "h_s")
    _merge(client, "h_l", "h_k")
    ids = {t["id"]: t["_id"] for t in db.tasks.find({}, {"id": 1})}
    med = db.medications.find_one({"id": "m_s"})["_id"]
    off_s = _ask(db, lambda mdb: run_module.moved_out_of(mdb, "h_s", ["tasks", "medications", "task_templates"]))
    assert off_s == {"tasks": [ids["t_s"]], "medications": [med], "task_templates": []}
    off_k = _ask(db, lambda mdb: run_module.moved_out_of(mdb, "h_k", ["tasks", "medications"]))
    assert sorted(off_k["tasks"]) == sorted([ids["t_s"], ids["t_k"]]) and off_k["medications"] == [med]
    assert _ask(db, lambda mdb: run_module.moved_out_of(mdb, "h_l", ["tasks"])) == {"tasks": []}   # never a source
    assert _ask(db, lambda mdb: run_module.moved_out_of(mdb, "h_s", [])) == {}


def test_an_id_is_looked_up_only_in_the_asking_barn(client, isolated_app_database):
    """Nothing makes a task's id unique across barns: a row in another barn sharing a moved row's id is never answered
    as moved, so no hold lands on it and no horse id from the other barn reaches the caller."""
    db = isolated_app_database
    _seed(db)
    _merge(client, "h_k", "h_s")
    db.tasks.insert_one({"id": "t_s", "barn_id": "barn_other", "linked_horse_ids": ["h_far"], "status": "pending"})
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", ["t_s"], barn_id="barn_other")) == {}
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", ["t_s"])) == {"t_s": ["h_s"]}


def test_a_string_id_from_another_barn_is_never_answered(isolated_app_database):
    """A collection may hold string _ids: barn B asking for "t_x" is not answered with barn A's moved row whose _id
    is "t_x", by either way of asking; barn A asking is."""
    db = isolated_app_database
    db.horse_merge_runs.insert_one({"id": "m_x", "merge_id": "m_x", "source_horse_id": "h_s", "created_at": "2026-11-13T00:00:00+00:00"})
    db.tasks.insert_one({"_id": "t_x", "id": "a_task", "barn_id": BARN})
    db.horse_merge_move_items.insert_one({"merge_id": "m_x", "collection": "tasks", "row_id": "t_x", "id": "i_x", "state": "moved"})
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", ["t_x", "a_task"], barn_id="barn_other")) == {}
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", ["t_x"])) == {"t_x": ["h_s"]}


def test_an_objectid_from_another_barn_is_never_answered(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _merge(client, "h_k", "h_s")
    oid = db.tasks.find_one({"id": "t_s"})["_id"]
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", [oid], barn_id="barn_other")) == {}
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", [oid])) == {oid: ["h_s"]}


def test_a_key_naming_no_row_is_never_answered_through_a_missing_id_field(isolated_app_database):
    """A row with no id field matched by its _id must not answer for None, nor a non-string key for its id field; two
    rows answering one key, moved off one profile, name it once."""
    db = isolated_app_database
    db.horse_merge_runs.insert_one({"id": "m_n", "merge_id": "m_n", "source_horse_id": "h_s", "created_at": "2026-11-13T00:00:00+00:00"})
    db.tasks.insert_many([{"_id": "t_n", "barn_id": BARN}, {"_id": "t_five", "id": 5, "barn_id": BARN},
                          {"_id": "t_other", "id": "t_n", "barn_id": BARN}])
    db.horse_merge_move_items.insert_many([{"merge_id": "m_n", "collection": "tasks", "row_id": r, "id": f"i_{r}", "state": "moved"}
                                           for r in ("t_n", "t_five", "t_other")])
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", [None, "t_n", 5, "t_five"])) == {"t_n": ["h_s"], "t_five": ["h_s"]}


def test_a_profile_named_by_two_rows_keeps_its_oldest_place(isolated_app_database):
    """Two rows answer "x" (one by _id, one by id). The newest run names a profile an older run already named: it is
    listed once, where it first came, so the order stays oldest first."""
    db = isolated_app_database
    db.horse_merge_runs.insert_many([{"id": m, "merge_id": m, "source_horse_id": h, "created_at": at} for m, h, at in (
        ("m_1", "h_s", "2026-11-01T00:00:00+00:00"), ("m_2", "h_k", "2026-11-02T00:00:00+00:00"),
        ("m_3", "h_s", "2026-11-03T00:00:00+00:00"))])
    db.tasks.insert_many([{"_id": "x", "barn_id": BARN}, {"_id": "t_y", "id": "x", "barn_id": BARN}])
    db.horse_merge_move_items.insert_many([{"merge_id": m, "collection": "tasks", "row_id": r, "id": f"i_{m}", "state": "moved"}
                                           for m, r in (("m_1", "x"), ("m_2", "t_y"), ("m_3", "t_y"))])
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", ["x"])) == {"x": ["h_s", "h_k"]}


def test_a_key_that_cannot_be_hashed_names_no_row(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _merge(client, "h_k", "h_s")
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", [["t_s"], {"id": "t_s"}, "t_s"])) == {"t_s": ["h_s"]}
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", [["t_s"]])) == {}


def test_a_moved_row_whose_run_is_missing_is_logged(isolated_app_database, caplog):
    db = isolated_app_database
    db.tasks.insert_one({"_id": "t_y", "id": "t_y", "barn_id": BARN})
    db.horse_merge_move_items.insert_one({"merge_id": "m_gone", "collection": "tasks", "row_id": "t_y", "id": "i_y", "state": "moved"})
    with caplog.at_level("WARNING", logger=run_module.logger.name):
        assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", ["t_y"])) == {}
    assert any("m_gone" in r.getMessage() for r in caplog.records)


def test_a_row_whose_id_is_its_own_id_field_is_answered_once(isolated_app_database):
    """A string _id equal to the row's id field names one row: its sources are listed once, not once per way."""
    db = isolated_app_database
    db.horse_merge_runs.insert_one({"id": "m_x", "merge_id": "m_x", "source_horse_id": "h_s", "created_at": "2026-11-13T00:00:00+00:00"})
    db.tasks.insert_one({"_id": "t_x", "id": "t_x", "barn_id": BARN})
    db.horse_merge_move_items.insert_one({"merge_id": "m_x", "collection": "tasks", "row_id": "t_x", "id": "i_x", "state": "moved"})
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", ["t_x"])) == {"t_x": ["h_s"]}


def test_a_row_left_behind_is_not_moved(client, isolated_app_database):
    """Only rows journalled "moved" count: a row a run journalled "left" stayed on the old profile."""
    db = isolated_app_database
    _seed(db)
    _merge(client, "h_k", "h_s")
    run = db.horse_merge_runs.find_one({"source_horse_id": "h_s"})
    db.tasks.insert_one({"_id": "kept_back", "id": "kept_back", "barn_id": BARN, "linked_horse_ids": ["h_s"]})
    db.horse_merge_move_items.insert_one({"merge_id": run["merge_id"], "barn_id": BARN, "collection": "tasks",
                                          "row_id": "kept_back", "id": "i_left", "state": "left", "changes": []})
    assert _ask(db, lambda mdb: _moved_from(mdb, "tasks", ["kept_back"])) == {}
    assert "kept_back" not in _ask(db, lambda mdb: run_module.moved_out_of(mdb, "h_s", ["tasks"]))["tasks"]


def test_the_lookups_have_their_indexes(isolated_app_database):
    db = isolated_app_database
    _ask(db, run_module.ensure_indexes)
    items = {i["name"]: i for i in db.horse_merge_move_items.list_indexes()}
    runs = {i["name"]: i for i in db.horse_merge_runs.list_indexes()}
    assert list(items["horse_merge_items_moved"]["key"].items()) == [("collection", 1), ("row_id", 1), ("state", 1)]
    assert list(runs["horse_merge_runs_source"]["key"].items()) == [("source_horse_id", 1)]
