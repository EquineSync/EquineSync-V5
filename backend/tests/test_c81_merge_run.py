"""C81: a merge moves the duplicate's records. Safe to stop and repeat, recorded row by row, and evidence stays."""
from __future__ import annotations

import pytest

from core import hlc_features, horse_merge_run as run_module
from core.auth import create_token

BARN = "barn_c81r"


def _headers(uid="c81r_admin", role="admin"):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")


def _seed(db):
    db.barns.insert_one({"id": BARN, "name": "C81 Run", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN, "email_verified": True,
                           "account_status": "active", "role_status": "active", "minor_status": "adult"}
                          for uid, role in (("c81r_admin", "admin"), ("c81r_owner", "horse_owner"), ("c81r_lessee", "rider"))])
    db.horses.insert_many([{"id": "h_main", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": "c81r_owner", "lessee_user_ids": ["c81r_lessee"]},
                           {"id": "h_dup", "barn_id": BARN, "name": "comet", "status": "active", "owner_id": "c81r_owner"}])


def _merge(client, version=None):
    if version is None:
        version = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers()).json()["version"]
    return client.post("/api/horses/h_main/merge", json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": version}, headers=_headers())


def _finish(client, run_id):
    for _ in range(20):
        run = client.post(f"/api/horses/h_main/merge-runs/{run_id}/continue", headers=_headers()).json()
        if run["state"] != "running":
            return run
    raise AssertionError("the run never finished")


def test_records_move_evidence_stays_and_each_move_is_journalled(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.medications.insert_one({"id": "m", "barn_id": BARN, "horse_id": "h_dup", "name": "Bute"})
    db.medication_logs.insert_one({"id": "ml", "barn_id": BARN, "horse_id": "h_dup"})
    db.tasks.insert_many([{"id": "open", "barn_id": BARN, "linked_horse_ids": ["h_dup", "h_other"], "status": "pending"},
                          {"id": "both", "barn_id": BARN, "linked_horse_ids": ["h_dup", "h_main"], "status": "pending"},
                          {"id": "done", "barn_id": BARN, "linked_horse_ids": ["h_dup"], "status": "completed"}])
    db.care_group_visits.insert_one({"id": "v", "barn_id": BARN, "roster": [{"horse_id": "h_dup", "checked": True}, {"horse_id": "h_other"}]})
    db.training_plans.insert_one({"id": "p", "barn_id": BARN, "data": {"horse_id": "h_dup", "title": "Plan"}})
    db.vet_records.insert_one({"id": "vr", "barn_id": BARN, "horse_id": "h_other", "horse_ids": ["h_other", "h_dup"]})
    db.invoices.insert_one({"id": "i", "barn_id": BARN, "horse_id": "h_dup"})
    db.recurring_charges.insert_one({"id": "rc", "barn_id": BARN, "horse_id": "h_dup"})
    db.medications.insert_one({"id": "else", "barn_id": "barn_before", "horse_id": "h_dup"})

    response = _merge(client)
    assert response.status_code == 200, response.text
    run = _finish(client, response.json()["run"]["id"])
    assert run["state"] == "completed" and run["moved"] == 6

    assert db.medications.find_one({"id": "m"})["horse_id"] == "h_main"
    assert db.tasks.find_one({"id": "open"})["linked_horse_ids"] == ["h_main", "h_other"]
    assert db.tasks.find_one({"id": "both"})["linked_horse_ids"] == ["h_main"]   # never twice
    assert db.care_group_visits.find_one({"id": "v"})["roster"] == [{"horse_id": "h_main", "checked": True}, {"horse_id": "h_other"}]
    assert db.training_plans.find_one({"id": "p"})["data"] == {"horse_id": "h_main", "title": "Plan"}
    assert db.vet_records.find_one({"id": "vr"})["horse_ids"] == ["h_other", "h_main"]
    # Evidence, money and another barn's rows stay.
    assert db.tasks.find_one({"id": "done"})["linked_horse_ids"] == ["h_dup"]
    assert db.medication_logs.find_one({"id": "ml"})["horse_id"] == "h_dup"
    assert db.invoices.find_one({"id": "i"})["horse_id"] == "h_dup"
    assert db.recurring_charges.find_one({"id": "rc"})["horse_id"] == "h_dup"
    assert db.medications.find_one({"id": "else"})["horse_id"] == "h_dup"

    entry = db.horse_merge_move_items.find_one({"collection": "tasks", "changes.linked_horse_ids.before": ["h_dup", "h_main"]})
    assert entry["changes"]["linked_horse_ids"]["after"] == ["h_main"]
    assert db.horse_merge_move_items.count_documents({"state": "moved"}) == 6


def test_the_owner_side_and_a_lessee_are_told(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _finish(client, _merge(client).json()["run"]["id"])
    told = {n["user_id"] for n in db.notifications.find({"event_type": "horse_merge.completed"})}
    assert told == {"c81r_owner", "c81r_lessee"}
    assert db.horse_lifecycle_events.count_documents({"horse_id": "h_main", "event_type": "horse.merge_records_moved"}) == 1


def test_a_pass_is_bounded_and_a_stopped_run_carries_on(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    db.medications.insert_many([{"id": f"m{n}", "barn_id": BARN, "horse_id": "h_dup"} for n in range(5)])
    monkeypatch.setattr(run_module, "PASS_SIZE", 2)
    first = _merge(client).json()["run"]
    assert first["moved"] == 2 and first["state"] == "running"
    # A worker stops dead mid-claim; nobody else works until its claim runs out.
    db.horse_merge_runs.update_one({"id": first["id"]}, {"$set": {"claim_until": "2999-01-01T00:00:00+00:00"}})
    held = client.post(f"/api/horses/h_main/merge-runs/{first['id']}/continue", headers=_headers()).json()
    assert held["moved"] == 2
    db.horse_merge_runs.update_one({"id": first["id"]}, {"$set": {"claim_until": "2000-01-01T00:00:00+00:00"}})
    done = _finish(client, first["id"])
    assert done["state"] == "completed" and done["moved"] == 5
    assert db.horse_merge_move_items.count_documents({"collection": "medications"}) == 5   # nothing moved twice


def test_a_one_per_horse_record_moves_only_if_the_kept_horse_has_none(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horse_care_profiles.insert_one({"id": "kept", "barn_id": BARN, "horse_id": "h_dup"})
    db.care_instruction_heads.insert_many([{"id": "h1", "barn_id": BARN, "horse_id": "h_dup"}, {"id": "h2", "barn_id": BARN, "horse_id": "h_main"}])
    db.care_instruction_changes.insert_one({"id": "c1", "barn_id": BARN, "horse_id": "h_dup"})
    _finish(client, _merge(client).json()["run"]["id"])
    assert db.horse_care_profiles.find_one({"id": "kept"})["horse_id"] == "h_main"
    assert db.care_instruction_heads.find_one({"id": "h1"})["horse_id"] == "h_dup"
    assert db.care_instruction_changes.find_one({"id": "c1"})["horse_id"] == "h_dup"   # moves whole or not at all


def test_a_row_a_unique_index_refuses_stays_and_the_run_finishes_and_says_so(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horse_equipment.create_index([("horse_id", 1), ("slot", 1)], unique=True, name="c81_clash")
    try:
        db.horse_equipment.insert_many([{"id": "a", "barn_id": BARN, "horse_id": "h_dup", "slot": 1}, {"id": "b", "barn_id": BARN, "horse_id": "h_main", "slot": 1}])
        run = _finish(client, _merge(client).json()["run"]["id"])
        assert run["state"] == "completed_with_items_left" and run["left"] == 1
        assert db.horse_equipment.find_one({"id": "a"})["horse_id"] == "h_dup"
    finally:
        db.horse_equipment.drop_index("c81_clash")


def test_a_stale_preview_is_refused_and_nothing_happens(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    refused = _merge(client, version="old")
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "horse_merge_preview_stale"
    assert db.horses.find_one({"id": "h_dup"}).get("lifecycle_state") != "merged"
    assert db.horse_merge_runs.count_documents({}) == 0


def test_with_the_switch_off_a_merge_moves_nothing(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    db.medications.insert_one({"id": "m", "barn_id": BARN, "horse_id": "h_dup"})
    response = client.post("/api/horses/h_main/merge", json={"source_horse_id": "h_dup", "reason": "Twice"}, headers=_headers())
    assert response.status_code == 200 and "run" not in response.json()
    assert db.medications.find_one({"id": "m"})["horse_id"] == "h_dup" and db.horse_merge_runs.count_documents({}) == 0


def test_a_pass_that_dies_keeps_the_count_and_the_run_still_says_what_was_left(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    db.horse_equipment.create_index([("horse_id", 1), ("slot", 1)], unique=True, name="c81_clash")
    try:
        db.horse_equipment.insert_many([{"id": "a", "barn_id": BARN, "horse_id": "h_dup", "slot": 1}, {"id": "b", "barn_id": BARN, "horse_id": "h_main", "slot": 1}])
        db.medications.insert_one({"id": "m", "barn_id": BARN, "horse_id": "h_dup"})
        real, calls = run_module._move_row, []

        async def dies_after_two(db_, run, collection, row_id, query, fields, user):
            calls.append(collection)
            if len(calls) == 3:
                raise RuntimeError("worker lost")
            return await real(db_, run, collection, row_id, query, fields, user)

        db.medications.insert_one({"id": "m2", "barn_id": BARN, "horse_id": "h_dup"})
        monkeypatch.setattr(run_module, "_move_row", dies_after_two)
        run_id = _merge(client).json()["run"]["id"]
        monkeypatch.setattr(run_module, "_move_row", real)
        stopped = db.horse_merge_runs.find_one({"id": run_id})
        assert stopped["moved"] + stopped["left"] == 2 and stopped["left"] == 1 and stopped["claim_until"] is None
        done = _finish(client, run_id)
        assert done["state"] == "completed_with_items_left" and (done["moved"], done["left"]) == (2, 1)
    finally:
        db.horse_equipment.drop_index("c81_clash")


def test_a_versioned_instruction_moves_whole_across_two_passes(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    db.care_instruction_heads.insert_one({"id": "h1", "barn_id": BARN, "horse_id": "h_dup"})
    db.care_instruction_changes.insert_one({"id": "c1", "barn_id": BARN, "horse_id": "h_dup"})
    db.care_instruction_reviews.insert_one({"id": "r1", "barn_id": BARN, "horse_id": "h_dup"})
    monkeypatch.setattr(run_module, "PASS_SIZE", 1)
    _finish(client, _merge(client).json()["run"]["id"])
    for collection, row in (("care_instruction_heads", "h1"), ("care_instruction_changes", "c1"), ("care_instruction_reviews", "r1")):
        assert db[collection].find_one({"id": row})["horse_id"] == "h_main"


def _lesson(row_id, horse, rider="rider_a", **over):
    return {"id": row_id, "barn_id": BARN, "horse_id": horse, "rider_id": rider, "start_time": "2030-06-03T15:00:00Z", "duration_min": 60, "status": "scheduled", **over}


def test_a_lesson_that_would_double_book_the_kept_horse_stays_and_a_clear_one_moves(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.lessons.insert_many([_lesson("kept", "h_main"), _lesson("clash", "h_dup", rider="rider_b"),
                            _lesson("clear", "h_dup", start_time="2030-06-03T18:00:00Z"), _lesson("done", "h_dup", completed=True)])
    run = _finish(client, _merge(client).json()["run"]["id"])
    assert db.lessons.find_one({"id": "clash"})["horse_id"] == "h_dup"
    assert db.lessons.find_one({"id": "clear"})["horse_id"] == "h_main"
    assert db.lessons.find_one({"id": "done"})["horse_id"] == "h_dup"
    assert run["state"] == "completed_with_items_left" and run["left"] == 1
    assert db.horse_merge_move_items.find_one({"state": "left"})["reason"] == "overlaps a booking on the kept horse"


def test_a_riders_own_clash_is_no_reason_to_leave_the_lesson_behind(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.lessons.insert_many([_lesson("other_horse", "h_other", rider="rider_a"), _lesson("mine", "h_dup", rider="rider_a")])
    run = _finish(client, _merge(client).json()["run"]["id"])
    assert run["state"] == "completed" and db.lessons.find_one({"id": "mine"})["horse_id"] == "h_main"


def test_an_edit_since_the_pass_selected_the_row_survives_and_a_second_worker_finds_nothing(isolated_app_database):
    import asyncio
    from core import horse_merge_preview as preview
    from motor.motor_asyncio import AsyncIOMotorClient
    import os

    sync = isolated_app_database
    sync.tasks.insert_one({"id": "t", "barn_id": BARN, "linked_horse_ids": ["h_dup"], "status": "pending"})
    row_id = sync.tasks.find_one({"id": "t"})["_id"]
    sync.tasks.update_one({"id": "t"}, {"$push": {"linked_horse_ids": "h_new"}})   # after the pass read its ids
    run = {"merge_id": "m", "barn_id": BARN, "source_horse_id": "h_dup", "target_horse_id": "h_main"}
    fields = ("linked_horse_ids",)
    query = {**preview.names_the_horse(fields, "h_dup"), "barn_id": BARN}

    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            db = client[sync.name]
            first = await run_module._move_row(db, run, "tasks", row_id, query, fields, {"id": "u", "barn_id": BARN})
            second = await run_module._move_row(db, run, "tasks", row_id, query, fields, {"id": "u", "barn_id": BARN})
            return first, second
        finally:
            client.close()

    assert asyncio.run(go()) == (True, None)
    assert sync.tasks.find_one({"id": "t"})["linked_horse_ids"] == ["h_main", "h_new"]
    assert sync.horse_merge_move_items.count_documents({"merge_id": "m"}) == 1


def test_rewrite_keeps_every_path_under_one_field():
    row = {"roster": [{"horse_id": "s", "spare_id": "s"}]}
    changes = run_module.rewrite_row(row, ("roster[].horse_id", "roster[].spare_id"), "s", "t")
    assert changes["roster"][1] == [{"horse_id": "t", "spare_id": "t"}] and changes["roster"][0] == row["roster"]


def test_a_stale_preview_through_the_editor_leaves_the_form_free(client, isolated_app_database):
    from core.editor_commands import COLLECTION as COMMAND_RECEIPTS
    from core.recovery_care_editors import SOURCE_VERSION
    db = isolated_app_database
    _seed(db)
    source = client.get("/api/editor-sources/care_editor_reconcile", headers=_headers(), params={"subject_id": "h_main"}).json()
    def body(request_id, version):
        return {"request_id": request_id, "context": {"subject_id": "h_main", "record_id": None, "source_version": SOURCE_VERSION}, "base_version": source["source_version"],
                "data": {"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": version}}
    refused = client.post("/api/editor-commands/care_editor_reconcile/merge", headers=_headers(), json=body("c81-stale", "old"))
    assert refused.status_code == 409 and "Check the preview again" in str(refused.json()["detail"])
    assert db[COMMAND_RECEIPTS].count_documents({}) == 0
    current = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers()).json()["version"]
    done = client.post("/api/editor-commands/care_editor_reconcile/merge", headers=_headers(), json=body("c81-fresh", current))
    assert done.status_code == 200, done.text
    assert db.horse_merge_runs.count_documents({"source_horse_id": "h_dup"}) == 1


def test_a_horse_still_receiving_records_cant_itself_be_merged_away(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horse_merge_runs.insert_one({"id": "earlier", "target_horse_id": "h_dup", "state": "running"})
    refused = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers()).json()["refused"]
    assert [r["code"] for r in refused] == ["records_still_moving"]


def test_the_history_says_how_many_moved_and_what_was_left():
    from core import horse_history
    item = horse_history._lifecycle_item({"id": "e", "event_type": "horse.merge_records_moved", "payload": {"moved": 12, "left": 2}, "created_at": "2026-11-04"}, "h_main", True, True)
    assert item["payload_snapshot"]["title"] == "Records moved from the merged profile: 12, 2 left for someone to sort out"


def test_a_staff_note_moves_by_its_reference_and_its_text_is_never_read(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    db.horse_staff_notes.insert_one({"id": "n", "barn_id": BARN, "horse_id": "h_dup", "body": "c81-private-text", "author_id": "c81r_admin"})
    seen, real = [], run_module.rewrite_row

    def spy(row, *args):
        seen.append(row)
        return real(row, *args)

    monkeypatch.setattr(run_module, "rewrite_row", spy)
    version = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers())
    assert "c81-private-text" not in version.text
    _finish(client, _merge(client).json()["run"]["id"])
    note = db.horse_staff_notes.find_one({"id": "n"})
    assert note["horse_id"] == "h_main" and note["body"] == "c81-private-text"   # the text itself is untouched
    assert seen and all(set(row) == {"_id", "horse_id"} for row in seen)
    assert "c81-private-text" not in str(list(db.horse_merge_move_items.find({})))
