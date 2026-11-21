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
                          for uid, role in (("c81r_admin", "admin"), ("c81r_owner", "horse_owner"), ("c81r_lessee", "rider"), ("c81r_lapsed", "rider"))])
    db.horse_access_grants.insert_many([
        {"id": "g_now", "horse_id": "h_main", "barn_id": BARN, "grant_type": "lessee", "status": "active", "grantee_user_id": "c81r_lessee"},
        {"id": "g_lapsed", "horse_id": "h_main", "barn_id": BARN, "grant_type": "lessee", "status": "active", "grantee_user_id": "c81r_lapsed", "ends_at": "2020-01-01T00:00:00+00:00"}])
    db.horses.insert_many([{"id": "h_main", "barn_id": BARN, "name": "Comet", "status": "active", "owner_id": "c81r_owner", "lessee_user_ids": ["c81r_lessee", "c81r_lapsed"]},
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

    entry = db.horse_merge_move_items.find_one({"collection": "tasks", "changes.before": ["h_dup", "h_main"]})
    assert entry["changes"] == [{"path": "linked_horse_ids", "before": ["h_dup", "h_main"], "after": ["h_main"]}]
    assert db.horse_merge_move_items.count_documents({"state": "moved"}) == 6


def test_the_owner_side_and_a_lessee_are_told(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _finish(client, _merge(client).json()["run"]["id"])
    told = {n["user_id"] for n in db.notifications.find({"event_type": "horse_merge.completed"})}
    assert told == {"c81r_owner", "c81r_lessee"}   # a lease that lapsed is still on the horse's list until a pass clears it; that person isn't told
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
    db.horse_profile_creators.insert_one({"id": "creator", "barn_id": BARN, "horse_id": "h_dup"})   # outside the unit
    _finish(client, _merge(client).json()["run"]["id"])
    assert db.horse_profile_creators.find_one({"id": "creator"})["horse_id"] == "h_main"   # the kept horse had none
    # The kept horse has a head but no plan: the plan comes across, the other head and its change stay, and the arrival
    # is recorded on the kept horse (the lead, 12 Nov 2026, option b; test_merge_care_plan_unit).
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
    assert changes == [{"path": "roster.0.horse_id", "before": "s", "after": "t"}, {"path": "roster.0.spare_id", "before": "s", "after": "t"}]
    odd = {"linked": [["a"], {"b": 1}, "s"]}   # an entry the id can't be hashed from is no reason to stop
    assert run_module.rewrite_row(odd, ("linked",), "s", "t")[0]["after"] == [["a"], {"b": 1}, "t"]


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


# Reference fields only, outside lessons and training (their checks) and tasks and task templates, which 21k compares
# with the kept horse's work (horse_merge_same_work.READS; tests/test_merge_same_work.py keeps their text out of the
# journal, the preview and the logs). A staff note and a roster are never read beyond the reference.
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


# The same exception as above: only tasks and task templates are read past their references (21k).
def test_a_roster_keeps_everything_beside_the_reference_and_its_needs_are_never_read(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    db.care_group_visits.insert_one({"id": "v", "barn_id": BARN, "roster": [{"horse_id": "h_other", "need": "c81-need-other"}, {"horse_id": "h_dup", "need": "c81-need-mine", "order": 2}]})
    seen, real = [], run_module.rewrite_row

    def spy(row, *args):
        seen.append(row)
        return real(row, *args)

    monkeypatch.setattr(run_module, "rewrite_row", spy)
    _finish(client, _merge(client).json()["run"]["id"])
    assert db.care_group_visits.find_one({"id": "v"})["roster"] == [{"horse_id": "h_other", "need": "c81-need-other"}, {"horse_id": "h_main", "need": "c81-need-mine", "order": 2}]
    entry = db.horse_merge_move_items.find_one({"collection": "care_group_visits"})
    assert entry["changes"] == [{"path": "roster.1.horse_id", "before": "h_dup", "after": "h_main"}]   # undo puts back this one place
    assert seen == [{"_id": seen[0]["_id"], "roster": [{"horse_id": "h_other"}, {"horse_id": "h_dup"}]}]


def test_a_list_already_naming_the_kept_horse_stays_for_a_person(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.care_group_visits.insert_one({"id": "v", "barn_id": BARN, "roster": [{"horse_id": "h_main", "need": "a"}, {"horse_id": "h_dup", "need": "b"}]})
    run = _finish(client, _merge(client).json()["run"]["id"])
    assert run["state"] == "completed_with_items_left" and db.care_group_visits.find_one({"id": "v"})["roster"][1]["horse_id"] == "h_dup"
    assert db.horse_merge_move_items.find_one({"state": "left"})["reason"] == "the kept horse is already on it"


def test_a_moved_lesson_takes_the_kept_horses_fence_like_any_booking(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.lessons.insert_one(_lesson("clear", "h_dup"))
    _finish(client, _merge(client).json()["run"]["id"])
    assert db.lesson_subject_fences.find_one({"_id": f"{BARN}:horses:h_main"})["revision"] == 1


def test_a_lesson_never_lands_on_a_horse_under_a_safety_stop(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.safety_stops.insert_one({"id": "s", "barn_id": BARN, "subject_id": "h_main", "status": "active"})
    db.lessons.insert_one(_lesson("clear", "h_dup"))
    run = _finish(client, _merge(client).json()["run"]["id"])
    assert run["left"] == 1 and db.lessons.find_one({"id": "clear"})["horse_id"] == "h_dup"
    assert db.horse_merge_move_items.find_one({"state": "left"})["reason"] == "a safety stop is active on the kept horse"


def test_a_training_sessions_substitute_horse_follows_the_merge_too(client, isolated_app_database):
    # POST /training/{id}/substitute names the horse the session was really on; it follows the kept horse as a lesson's does.
    db = isolated_app_database
    _seed(db)
    db.training.insert_many([
        {"id": "stood_in", "barn_id": BARN, "horse_id": "h_other", "substitute_horse_id": "h_dup", "date": "2030-06-03"},
        {"id": "swapped", "barn_id": BARN, "horse_id": "h_dup", "substitute_horse_id": "h_other", "date": "2030-06-03"},
        {"id": "plain", "barn_id": BARN, "horse_id": "h_other", "date": "2030-06-03"}])
    _finish(client, _merge(client).json()["run"]["id"])
    stood_in, swapped = db.training.find_one({"id": "stood_in"}), db.training.find_one({"id": "swapped"})
    assert (stood_in["horse_id"], stood_in["substitute_horse_id"]) == ("h_other", "h_main")
    assert (swapped["horse_id"], swapped["substitute_horse_id"]) == ("h_main", "h_other")
    assert db.training.find_one({"id": "plain"})["horse_id"] == "h_other"
    paths = {row["row_id"]: [c["path"] for c in row["changes"]]
             for row in db.horse_merge_move_items.find({"collection": "training", "state": "moved"})}
    assert paths == {stood_in["_id"]: ["substitute_horse_id"], swapped["_id"]: ["horse_id"]}


def test_the_clash_is_read_on_the_horse_the_lesson_will_really_use(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.lessons.insert_many([_lesson("kept", "h_main"),
                            _lesson("standing_in", "h_other", rider="rider_b", substitute_horse_id="h_dup"),    # becomes the kept horse: a clash
                            _lesson("busy", "h_other", rider="rider_d"),
                            _lesson("replaced", "h_dup", rider="rider_c", substitute_horse_id="h_other")])      # books nothing on the kept horse: none
    _finish(client, _merge(client).json()["run"]["id"])
    assert db.lessons.find_one({"id": "standing_in"})["substitute_horse_id"] == "h_dup"
    assert db.lessons.find_one({"id": "replaced"})["horse_id"] == "h_main"


def test_a_time_that_cant_be_read_says_so(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.lessons.insert_one(_lesson("odd", "h_dup", start_time="soon"))
    _finish(client, _merge(client).json()["run"]["id"])
    assert db.horse_merge_move_items.find_one({"state": "left"})["reason"] == "couldn't confirm the kept horse is free"


def test_one_bad_row_is_listed_and_the_rest_still_move(client, isolated_app_database, monkeypatch):
    from pymongo.errors import OperationFailure
    db = isolated_app_database
    _seed(db)
    db.lessons.insert_many([_lesson("bad", "h_dup"), _lesson("fine", "h_dup", start_time="2030-06-03T18:00:00Z")])
    real = run_module._booking_clash

    async def refuses_one(db_, run, after, user, session):
        if after["id"] == "bad":
            raise OperationFailure("refused", 121)
        return await real(db_, run, after, user, session)

    monkeypatch.setattr(run_module, "_booking_clash", refuses_one)
    run = _finish(client, _merge(client).json()["run"]["id"])
    assert run["state"] == "completed_with_items_left" and db.lessons.find_one({"id": "fine"})["horse_id"] == "h_main"
    assert db.horse_merge_move_items.find_one({"state": "left"})["reason"] == "the move couldn't be completed on this record"


def test_a_notice_that_failed_is_sent_later_and_only_once(client, isolated_app_database, monkeypatch):
    import asyncio
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import horse_identity_requests as requests
    db = isolated_app_database
    _seed(db)
    real = requests.tell

    async def fails(*args, **kwargs):
        raise RuntimeError("notices are down")

    monkeypatch.setattr(requests, "tell", fails)
    run = _merge(client).json()["run"]
    done = _finish(client, run["id"]) if run["state"] == "running" else run
    assert done["state"] == "completed" and db.horse_merge_runs.find_one({"id": run["id"]})["told_at"] is None
    assert db.horse_lifecycle_events.count_documents({"event_type": "horse.merge_records_moved"}) == 1   # the history doesn't wait for the notice
    monkeypatch.setattr(requests, "tell", real)

    async def sweep_twice():
        motor = AsyncIOMotorClient(db.client.address[0], db.client.address[1], directConnection=True)
        try:
            await run_module.sweep(motor[db.name])
            return await run_module.sweep(motor[db.name])
        finally:
            motor.close()

    assert asyncio.run(sweep_twice()) == {"runs": 0, "failed": 0}
    assert db.horse_merge_runs.find_one({"id": run["id"]})["told_at"]
    assert db.notifications.count_documents({"event_type": "horse_merge.completed"}) == 2


def test_the_finish_and_its_history_commit_together(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horse_lifecycle_events.insert_one({"id": "old", "event_type": "horse.merge_records_moved", "horse_id": "h_main"})
    db.horse_lifecycle_events.create_index([("horse_id", 1), ("event_type", 1)], unique=True, name="c81_once",
                                           partialFilterExpression={"event_type": "horse.merge_records_moved"})
    try:
        run = _merge(client).json()["run"]
        assert db.horse_merge_runs.find_one({"id": run["id"]})["state"] == "running"   # not finished with no history to show for it
    finally:
        db.horse_lifecycle_events.drop_index("c81_once")
    db.horse_lifecycle_events.delete_one({"id": "old"})
    db.horse_merge_runs.update_one({"id": run["id"]}, {"$set": {"claim_until": None}})
    assert _finish(client, run["id"])["state"] == "completed"


def test_a_finish_that_doesnt_commit_leaves_no_history_behind(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    real = run_module._commit

    async def lost(db_, apply):
        async def then_dies(session):
            await apply(session)
            raise RuntimeError("commit lost")
        await real(db_, then_dies)

    monkeypatch.setattr(run_module, "_commit", lost)
    run = _merge(client).json()["run"]
    assert run["state"] == "running"
    assert db.horse_lifecycle_events.count_documents({"event_type": "horse.merge_records_moved"}) == 0


def test_a_list_item_that_shifts_a_position_writes_nothing_in_the_wrong_place(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    roster = ["an old note", {"horse_id": "h_other", "need": "a"}, {"horse_id": "h_dup", "need": "b"}]
    db.care_group_visits.insert_one({"id": "v", "barn_id": BARN, "roster": roster})
    run = _finish(client, _merge(client).json()["run"]["id"])
    assert db.care_group_visits.find_one({"id": "v"})["roster"] == roster and run["left"] == 1
    assert db.horse_merge_move_items.find_one({"state": "left"})["reason"] == "its reference to the horse couldn't be read"


@pytest.mark.parametrize("details", [{"errorLabels": ["TransientTransactionError"]}, {"errorLabels": ["UnknownTransactionCommitResult"]}, None])
def test_a_bad_moment_for_the_database_is_tried_again_not_left_for_a_person(client, isolated_app_database, monkeypatch, details):
    from pymongo.errors import OperationFailure
    db = isolated_app_database
    _seed(db)
    db.medications.insert_one({"id": "m", "barn_id": BARN, "horse_id": "h_dup"})
    real, calls = run_module._commit, []

    async def once(db_, apply):
        calls.append(1)
        if len(calls) == 1:
            raise OperationFailure("timed out", 50 if details is None else 112, details)
        await real(db_, apply)

    monkeypatch.setattr(run_module, "_commit", once)
    run = _merge(client).json()["run"]
    assert run["state"] == "running" and db.horse_merge_move_items.count_documents({}) == 0
    assert _finish(client, run["id"])["state"] == "completed" and db.medications.find_one({"id": "m"})["horse_id"] == "h_main"


def test_the_sweep_reports_a_run_or_a_notice_that_failed(isolated_app_database, monkeypatch):
    import asyncio
    from motor.motor_asyncio import AsyncIOMotorClient
    db = isolated_app_database
    db.horse_merge_runs.insert_many([{"id": "stuck", "state": "running", "claim_until": None}, {"id": "quiet", "state": "completed", "told_at": None, "target_horse_id": "gone", "barn_id": BARN}])

    async def stops(*args):
        raise RuntimeError("worker lost")

    async def untold(db_, run):
        return run

    monkeypatch.setattr(run_module, "advance", stops)
    monkeypatch.setattr(run_module, "_tell_people", untold)

    async def sweep():
        motor = AsyncIOMotorClient(db.client.address[0], db.client.address[1], directConnection=True)
        try:
            return await run_module.sweep(motor[db.name])
        finally:
            motor.close()

    assert asyncio.run(sweep()) == {"runs": 1, "failed": 2}


def _no_owner_on_the_kept_horse(db):
    db.horses.update_one({"id": "h_main"}, {"$unset": {"owner_id": ""}})
    db.horses.update_one({"id": "h_dup"}, {"$set": {"secondary_owner_ids": ["c81r_second"]}})


def test_only_the_duplicate_names_an_owner_so_the_kept_horse_takes_it_in_the_merge(client, isolated_app_database):
    from core import horse_history
    db = isolated_app_database
    _seed(db)
    db.users.insert_one({"id": "c81r_second", "email": "c81r_second@example.test", "full_name": "Second", "role": "horse_owner", "barn_id": BARN, "email_verified": True,
                         "account_status": "active", "role_status": "active", "minor_status": "adult"})
    _no_owner_on_the_kept_horse(db)
    assert client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers()).json()["owner_comes_across"] is True
    run = _merge(client).json()["run"]
    kept = db.horses.find_one({"id": "h_main"})
    assert (kept["owner_id"], kept["secondary_owner_ids"]) == ("c81r_owner", ["c81r_second"])   # already there as the merge returns
    came = {"owner_id": "c81r_owner", "secondary_owner_ids": ["c81r_second"]}
    assert db.horse_merges.find_one({"source_horse_id": "h_dup"})["owner_copied"] == came   # what undo takes back
    event = db.horse_lifecycle_events.find_one({"event_type": "horse.merge_applied"})
    title = horse_history._lifecycle_item(event, "h_main", True, True)["payload_snapshot"]["title"]
    assert title == "A duplicate profile was merged into this horse, and its owner came across"
    _finish(client, run["id"]) if run["state"] == "running" else None
    assert {n["user_id"] for n in db.notifications.find({"event_type": "horse_merge.completed"})} >= {"c81r_owner", "c81r_second"}


def test_the_kept_horses_owner_stands_and_nothing_comes_across_otherwise(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_dup"}, {"$unset": {"owner_id": ""}})
    _merge(client)
    assert db.horses.find_one({"id": "h_main"})["owner_id"] == "c81r_owner"
    assert "owner_copied" not in db.horse_merges.find_one({"source_horse_id": "h_dup"})


def test_a_minor_owner_doesnt_come_across_in_a_merge(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.update_one({"id": "c81r_owner"}, {"$set": {"minor_status": "minor_13_to_17"}})
    db.horses.update_one({"id": "h_main"}, {"$unset": {"owner_id": ""}})
    picture = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers()).json()
    assert [r["code"] for r in picture["refused"]] == ["minor_owner"]
    assert _merge(client, picture["version"]).status_code == 409
    assert db.horses.find_one({"id": "h_dup"}).get("lifecycle_state") != "merged"
    assert "owner_id" not in db.horses.find_one({"id": "h_main"})


def test_the_merge_itself_stops_a_minor_coming_across_as_the_two_stand_then(client, isolated_app_database, monkeypatch):
    from core import horse_merge_preview as preview
    db = isolated_app_database
    _seed(db)
    db.users.update_one({"id": "c81r_owner"}, {"$set": {"minor_status": "minor_13_to_17"}})
    db.horses.update_one({"id": "h_main"}, {"$unset": {"owner_id": ""}})

    async def passes_beforehand(*args, **kwargs):
        return []

    monkeypatch.setattr(preview, "refusals", passes_beforehand)   # as if the kept horse lost its owner just after these checks
    assert _merge(client).status_code == 409
    assert "owner_id" not in db.horses.find_one({"id": "h_main"})
    assert db.horses.find_one({"id": "h_dup"}).get("lifecycle_state") != "merged"


def test_the_same_minor_owner_on_both_profiles_can_be_merged(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.users.update_one({"id": "c81r_owner"}, {"$set": {"minor_status": "minor_13_to_17"}})
    assert _merge(client).status_code == 200   # the guardian's act already put them on the kept horse


def test_the_same_owner_in_another_field_brings_nothing_across(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    db.horses.update_one({"id": "h_main"}, {"$unset": {"owner_id": ""}, "$set": {"primary_owner_id": "c81r_owner"}})
    _merge(client)
    assert "owner_id" not in db.horses.find_one({"id": "h_main"})
    assert "owner_copied" not in db.horse_merges.find_one({"source_horse_id": "h_dup"})


def test_with_the_switch_off_no_owner_comes_across(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _no_owner_on_the_kept_horse(db)
    monkeypatch.delenv(hlc_features.ENV_VAR)
    assert client.post("/api/horses/h_main/merge", headers=_headers(), json={"source_horse_id": "h_dup", "reason": "Entered twice"}).status_code == 200
    assert "owner_id" not in db.horses.find_one({"id": "h_main"})


def test_an_owner_set_since_the_preview_makes_it_stale(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _no_owner_on_the_kept_horse(db)
    version = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers()).json()["version"]
    db.horses.update_one({"id": "h_main"}, {"$set": {"owner_id": "c81r_owner"}})
    assert _merge(client, version).status_code == 409
    assert "secondary_owner_ids" not in db.horses.find_one({"id": "h_main"})


def test_a_pass_that_lost_its_claim_stops_at_the_next_row(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    db.medications.insert_many([{"id": f"m{n}", "barn_id": BARN, "horse_id": "h_dup"} for n in range(3)])
    real = run_module._move_row

    async def taken_over(db_, run, *args):
        outcome = await real(db_, run, *args)
        db.horse_merge_runs.update_one({"id": run["id"]}, {"$set": {"claim_token": "another worker"}})
        return outcome

    monkeypatch.setattr(run_module, "_move_row", taken_over)
    _merge(client)
    assert db.horse_merge_move_items.count_documents({"state": "moved"}) == 1
