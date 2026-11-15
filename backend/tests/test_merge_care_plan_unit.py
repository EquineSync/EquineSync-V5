"""A horse's care plan and its versioned instruction history in a merge (the lead, 12 Nov 2026: case C, then option b).

Behind HLC_FEATURES=merge_moves_records, like the rest of the moving merge. The plan moves when the kept horse has none;
the head, with its changes and review needs, moves only when the kept horse has neither; when the plan comes across
without its head, the arrival is recorded once on the kept horse for its staff to review. The preview and the run read
one decision (horse_merge_preview.care_plan_decision), and the preview says which way it went, from its own fields.

Real application, test DB. Instruction histories are made through the care-profile, care-plan-change and stall-rest
routes with reviews on (CARE_INSTRUCTION_REVIEWS_ENABLED), so a groom with a task has a real review need; the merge runs
through its preview, merge and continue routes."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

from core import care_instruction_reviews as cir
from core import hlc_features, horse_merge_run as run_module
from core.auth import create_token

BARN = "barn_cpu"
USERS = (("cpu_admin", "admin"), ("cpu_mgr", "barn_manager"), ("cpu_groom", "groom"))
PAIR = ("horse_care_profiles", "care_instruction_heads", "care_instruction_changes", "care_instruction_reviews")


def _headers(uid="cpu_admin", role="admin"):
    return {"Authorization": f"Bearer {create_token(uid, role, BARN)}"}


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setenv(hlc_features.ENV_VAR, "merge_moves_records")
    monkeypatch.setenv(cir.ENV, "1")
    monkeypatch.setattr(cir, "_indexed", set())


def _seed(db, *, kept_plan=False, dup_plan=True):
    db.barns.insert_one({"id": BARN, "name": "Care Plan Unit", "status": "active", "timezone": "America/Denver"})
    db.users.insert_many([{"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                           "email_verified": True, "account_status": "active", "role_status": "active",
                           "minor_status": "adult"} for uid, role in USERS])
    db.horses.insert_many([{"id": "h_main", "barn_id": BARN, "name": "Comet", "status": "active"},
                           {"id": "h_dup", "barn_id": BARN, "name": "comet", "status": "active"}])
    if kept_plan:
        db.horse_care_profiles.insert_one({"id": "hcp_main", "horse_id": "h_main", "barn_id": BARN,
                                           "feeding": {"amount": "1 qt"}})
    if dup_plan:
        db.horse_care_profiles.insert_one({"id": "hcp_dup", "horse_id": "h_dup", "barn_id": BARN,
                                           "feeding": {"amount": "2 qt"}})
    due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()   # within the week a review need looks ahead
    db.tasks.insert_one({"id": "t_feed", "tenant_id": "default", "barn_id": BARN, "category": "custom", "title": "Feed",
                         "linked_horse_ids": ["h_dup"], "assignee_user_id": "cpu_groom", "scheduled_at": due,
                         "window_start": due, "window_end": due, "status": "scheduled", "priority": "standard",
                         "created_at": due, "updated_at": due})


def _change(client, horse, amount):
    """A material change through the product route: it makes (or advances) the horse's instruction head, records the
    change, and asks the groom with a task on the horse to review it."""
    r = client.patch(f"/api/horse-ledger/{horse}/care-profile", headers=_headers("cpu_mgr", "barn_manager"),
                     json={"feeding": {"amount": amount}})
    assert r.status_code == 200 and r.json()["instruction_review"]["recorded"] is True, r.text


def _stall_rest(client, horse):
    """A head with no plan, the way it really happens: starting stall rest records a change without writing a plan."""
    r = client.post(f"/api/horses/{horse}/stall-rest", headers=_headers("cpu_mgr", "barn_manager"),
                    json={"reason": "Lame left fore", "turnout": "none"})
    assert r.status_code in (200, 201), r.text


def _preview(client):
    got = client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers())
    assert got.status_code == 200, got.text
    return got.json()


def _merge(client, version):
    made = client.post("/api/horses/h_main/merge", headers=_headers(),
                       json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": version})
    assert made.status_code == 200, made.text
    run = made.json()["run"]
    for _ in range(40):
        if run["state"] != "running":
            return run
        run = client.post(f"/api/horses/h_main/merge-runs/{run['id']}/continue", headers=_headers()).json()
    raise AssertionError("the run never finished")


def _where(db):
    """Which horse each row of the unit is on."""
    return {c: sorted({r["horse_id"] for r in db[c].find({"barn_id": BARN}, {"_id": 0, "horse_id": 1})}) for c in PAIR}


def test_case_c_the_kept_horse_has_a_plan_so_the_other_plan_and_its_history_stay(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, kept_plan=True)
    _change(client, "h_dup", "3 qt")                     # the duplicate: a plan, a head, a change, the groom's need
    assert db.care_instruction_reviews.find_one({"horse_id": "h_dup", "worker_id": "cpu_groom", "status": "open"})
    before = _where(db)
    preview = _preview(client)
    assert preview["kept_as_they_are"] == ["horse_care_profiles", "care_instruction_heads"]
    assert preview["own_care_plan_stays"] is True
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert _where(db) == before                          # nothing of the unit moved: plan, head, change and need stay
    assert db.care_instruction_reviews.count_documents({"horse_id": "h_main"}) == 0   # nobody asked about it here
    assert db.care_instruction_heads.count_documents({"horse_id": "h_main"}) == 0
    assert db.tasks.find_one({"id": "t_feed"})["linked_horse_ids"] == ["h_main"]      # the work still moves
    assert db.horse_care_profiles.find_one({"horse_id": "h_main"})["feeding"]["amount"] == "1 qt"
    old = client.get("/api/horse-ledger/h_dup", headers=_headers())                # the old plan still reads there
    assert old.status_code == 200 and "3 qt" in old.text, old.text[:300]


def test_case_b_both_have_a_plan_and_history_and_nothing_of_either_moves(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, kept_plan=True)
    _change(client, "h_dup", "3 qt")
    _change(client, "h_main", "4 qt")
    before = _where(db)
    preview = _preview(client)
    assert preview["kept_as_they_are"] == ["horse_care_profiles", "care_instruction_heads"]
    assert preview["own_care_plan_stays"] is True
    _merge(client, preview["version"])
    assert _where(db) == before


def test_row_3_this_horse_has_a_history_and_no_plan_so_the_other_plan_comes_across_and_is_recorded(
        client, isolated_app_database):
    """A head without a plan is normal (stall rest and turnout requests record changes without writing a plan). The
    other profile's plan, which has no history of its own here, comes across, and its arrival is recorded on this horse
    for its staff to review."""
    db = isolated_app_database
    _seed(db)
    _stall_rest(client, "h_main")                                        # this horse: a head, no plan
    assert db.care_instruction_heads.count_documents({"horse_id": "h_main"}) == 1
    assert db.horse_care_profiles.count_documents({"horse_id": "h_main"}) == 0
    preview = _preview(client)
    assert preview["kept_as_they_are"] == [] and preview["own_care_plan_stays"] is False
    assert (preview["care_plan_comes_across"], preview["other_history_stays"], preview["staff_asked_to_review"]) == (True, False, True)
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert db.horse_care_profiles.find_one({"id": "hcp_dup"})["horse_id"] == "h_main"
    brought = list(db.care_instruction_changes.find({"horse_id": "h_main", "source": "merge_care_plan"}))
    assert len(brought) == 1 and brought[0]["paths"] == ["feeding.amount"] and brought[0]["urgent"] is False
    assert brought[0]["created_by"] == "cpu_admin" and "brought across" in brought[0]["reason"]
    need = db.care_instruction_reviews.find_one({"horse_id": "h_main", "version": brought[0]["version"]})
    assert need and (need["worker_id"], need["status"]) == ("cpu_groom", "open")   # the groom on the moved task


def test_row_4_this_horse_has_a_history_the_other_a_plan_and_history(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")
    _stall_rest(client, "h_main")
    preview = _preview(client)
    assert preview["kept_as_they_are"] == ["care_instruction_heads"]
    assert (preview["care_plan_comes_across"], preview["other_history_stays"]) == (True, True)
    _merge(client, preview["version"])
    assert db.horse_care_profiles.find_one({"id": "hcp_dup"})["horse_id"] == "h_main"
    assert db.care_instruction_heads.count_documents({"horse_id": "h_dup"}) == 1          # its history stays there
    assert db.care_instruction_changes.count_documents({"horse_id": "h_dup"}) == 1
    assert db.care_instruction_changes.count_documents({"horse_id": "h_main", "source": "merge_care_plan"}) == 1


def test_an_urgent_change_on_the_other_profile_makes_the_brought_across_change_urgent(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")
    r = client.post("/api/horse-ledger/h_dup/care-plan-changes", headers=_headers("cpu_mgr", "barn_manager"),
                    json={"reason": "Colic watch: soak all feed", "sections": {"feeding": {"soaking": True}}, "urgent": True})
    assert r.status_code == 200, r.text
    _stall_rest(client, "h_main")
    _merge(client, _preview(client)["version"])
    brought = db.care_instruction_changes.find_one({"horse_id": "h_main", "source": "merge_care_plan"})
    assert brought["urgent"] is True and "feeding.soaking" in brought["paths"]


def test_with_reviews_off_the_plan_still_comes_across_and_nobody_is_told_they_will_be_asked(
        client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    db.care_instruction_heads.insert_one({"id": "head_main", "barn_id": BARN, "horse_id": "h_main", "version": 1})
    monkeypatch.delenv(cir.ENV, raising=False)
    preview = _preview(client)
    assert (preview["care_plan_comes_across"], preview["staff_asked_to_review"]) == (True, False)
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert db.horse_care_profiles.find_one({"id": "hcp_dup"})["horse_id"] == "h_main"
    assert db.care_instruction_changes.count_documents({}) == 0                           # nothing recorded


def test_a_run_stopped_between_the_move_and_the_record_records_once_when_resumed(client, isolated_app_database,
                                                                                 monkeypatch):
    db = isolated_app_database
    _seed(db)
    _stall_rest(client, "h_main")
    real, calls = run_module._record_care_plan_brought_across, []

    async def dies_once(db_, run):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("worker lost after the move committed")
        return await real(db_, run)
    monkeypatch.setattr(run_module, "_record_care_plan_brought_across", dies_once)
    preview = _preview(client)
    made = client.post("/api/horses/h_main/merge", headers=_headers(),
                       json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": preview["version"]})
    run_id = made.json()["run"]["id"]
    assert db.horse_care_profiles.find_one({"id": "hcp_dup"})["horse_id"] == "h_main"     # the move committed
    assert db.care_instruction_changes.count_documents({"source": "merge_care_plan"}) == 0
    for _ in range(5):
        run = client.post(f"/api/horses/h_main/merge-runs/{run_id}/continue", headers=_headers()).json()
        if run["state"] != "running":
            break
    assert run["state"] == "completed", run
    assert db.care_instruction_changes.count_documents({"source": "merge_care_plan"}) == 1   # once, after the resume
    asyncio.run(_again(db.name, run_id))                                                   # and never twice
    assert db.care_instruction_changes.count_documents({"source": "merge_care_plan"}) == 1


async def _again(db_name, run_id):
    from motor.motor_asyncio import AsyncIOMotorClient
    motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
    try:
        mdb = motor[db_name]
        run = await mdb.horse_merge_runs.find_one({"id": run_id}, {"_id": 0})
        await run_module._record_care_plan_brought_across(mdb, run)
    finally:
        motor.close()


def test_the_database_refuses_a_second_brought_across_change_for_one_merge(client, isolated_app_database):
    from pymongo.errors import DuplicateKeyError
    db = isolated_app_database
    _seed(db)
    _stall_rest(client, "h_main")                                         # makes the indexes
    row = {"horse_id": "h_main", "barn_id": BARN, "source": "merge_care_plan", "source_id": "m1"}
    db.care_instruction_changes.insert_one({**row, "version": 90})
    with pytest.raises(DuplicateKeyError):
        db.care_instruction_changes.insert_one({**row, "version": 91})
    with pytest.raises(DuplicateKeyError):                                # nor in another barn (cic_merge_once_any_barn)
        db.care_instruction_changes.insert_one({**row, "barn_id": "barn_next", "version": 1})
    db.care_instruction_changes.insert_one({**row, "source": "care_plan_change", "version": 92})   # other sources: free
    db.care_instruction_changes.insert_one({**row, "source_id": "m2", "barn_id": "barn_next", "version": 2})   # another merge


@pytest.mark.parametrize("pass_size", [1, 50], ids=["a_row_a_pass", "one_pass"])
def test_when_the_kept_horse_has_neither_the_plan_and_all_its_history_move_together(client, isolated_app_database,
                                                                                   monkeypatch, pass_size):
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")
    monkeypatch.setattr(run_module, "PASS_SIZE", pass_size)   # one row a pass: the plan moving first can't strand the rest
    preview = _preview(client)
    assert preview["kept_as_they_are"] == [] and preview["own_care_plan_stays"] is False
    assert preview["moves"].get("care") == 4                 # the plan, its head, the change and the need move
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert _where(db) == {c: ["h_main"] for c in PAIR}
    need = db.care_instruction_reviews.find_one({"horse_id": "h_main"})
    assert (need["worker_id"], need["status"]) == ("cpu_groom", "open")   # reviewable where the work now is


def _arrived(db, *, days_ago, history_days_ago=None):
    """The kept horse arrived in the barn ``days_ago`` (horse_moves stamps ``moved_at``); the duplicate's history, and the
    review needs it opened, optionally made ``history_days_ago``."""
    at = lambda days: (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    db.horses.update_one({"id": "h_main"}, {"$set": {"moved_at": at(days_ago)}})
    if history_days_ago is not None:
        db.care_instruction_changes.update_many({"horse_id": "h_dup"}, {"$set": {"created_at": at(history_days_ago)}})
        db.care_instruction_reviews.update_many({"horse_id": "h_dup"}, {"$set": {"opened_at": at(history_days_ago)}})


def test_a_history_from_before_the_kept_horse_arrived_comes_across_and_the_plan_is_recorded_for_review(
        client, isolated_app_database):
    """Care counts only changes from a horse's current stay in its barn, so a history older than the kept horse's arrival
    would open no need there and its open needs would close as unassigned. The plan is recorded as well, once, and
    the preview says staff will be asked."""
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")
    db.care_instruction_changes.update_many({"horse_id": "h_dup"}, {"$set": {"urgent": True}})
    _arrived(db, days_ago=1, history_days_ago=3)
    preview = _preview(client)
    assert (preview["care_plan_comes_across"], preview["other_history_stays"], preview["staff_asked_to_review"]) == (True, False, True)
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert _where(db) == {c: ["h_main"] for c in PAIR}           # the history still moves with its head
    brought = list(db.care_instruction_changes.find({"horse_id": "h_main", "source": "merge_care_plan"}))
    assert len(brought) == 1 and brought[0]["urgent"] is True     # urgent as the other profile's current change was
    newest = db.care_instruction_changes.find({"horse_id": "h_main", "barn_id": BARN}).sort("version", -1).limit(1)[0]
    assert newest["id"] == brought[0]["id"]                      # the kept horse's current change, in its current stay
    needs = {n["version"]: (n["worker_id"], n["status"]) for n in db.care_instruction_reviews.find({"horse_id": "h_main"})}
    assert needs[brought[0]["version"]] == ("cpu_groom", "open")   # the groom on the moved task is asked about the plan
    assert [s for v, (_, s) in needs.items() if v != brought[0]["version"]] == ["unassigned"]   # the old stay's need closed


def test_an_edit_on_the_kept_horse_between_passes_does_not_stop_the_old_history_being_recorded(
        client, isolated_app_database, monkeypatch):
    """The run decides from the history it brought across, as the preview did, not from the kept horse's own changes:
    staff editing the kept horse after the move (and before the record step runs) make a change of their own that
    covers only what they changed, so the imported plan is still recorded for review, once, and urgent as the other
    profile's own current change was, whatever the staff edit was."""
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")
    db.care_instruction_changes.update_many({"horse_id": "h_dup"}, {"$set": {"urgent": True}})
    _arrived(db, days_ago=1, history_days_ago=3)
    real, calls = run_module._record_care_plan_brought_across, []

    async def dies_once(db_, run):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("worker lost after the move committed")
        return await real(db_, run)
    monkeypatch.setattr(run_module, "_record_care_plan_brought_across", dies_once)
    preview = _preview(client)
    assert preview["staff_asked_to_review"] is True
    made = client.post("/api/horses/h_main/merge", headers=_headers(),
                       json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": preview["version"]})
    run_id = made.json()["run"]["id"]
    assert _where(db) == {c: ["h_main"] for c in PAIR}                  # the move committed, the record didn't
    _change(client, "h_main", "4 qt")                                   # staff edit the kept horse in between
    for _ in range(5):
        run = client.post(f"/api/horses/h_main/merge-runs/{run_id}/continue", headers=_headers()).json()
        if run["state"] != "running":
            break
    assert run["state"] == "completed", run
    brought = list(db.care_instruction_changes.find({"horse_id": "h_main", "source": "merge_care_plan"}))
    assert len(brought) == 1 and brought[0]["urgent"] is True           # from the imported change, not the routine edit


def test_a_head_with_no_changes_comes_across_and_the_plan_is_recorded_without_an_arrival_time(client, isolated_app_database):
    """A head can exist with no change (a version taken by a writer that failed before recording it). Nothing in an
    empty history asks anyone, arrival time or not, so the plan is recorded for review."""
    db = isolated_app_database
    _seed(db)
    db.care_instruction_heads.insert_one({"horse_id": "h_dup", "barn_id": BARN, "version": 1})
    preview = _preview(client)
    assert (preview["care_plan_comes_across"], preview["other_history_stays"], preview["staff_asked_to_review"]) == (True, False, True)
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert db.care_instruction_heads.find_one({"horse_id": "h_main"})["version"] >= 1   # the head came across
    assert db.care_instruction_changes.count_documents({"horse_id": "h_main", "source": "merge_care_plan"}) == 1


def test_a_kept_horse_that_moves_barns_before_the_record_still_gets_the_plan_recorded(client, isolated_app_database,
                                                                                     monkeypatch):
    """History left in a barn the kept horse has since moved out of is never current for it, so the record step,
    resumed after the move, still records the plan, in the barn the horse is in now, once."""
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")
    real, calls = run_module._record_care_plan_brought_across, []

    async def dies_once(db_, run):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("worker lost after the move committed")
        return await real(db_, run)
    monkeypatch.setattr(run_module, "_record_care_plan_brought_across", dies_once)
    preview = _preview(client)
    made = client.post("/api/horses/h_main/merge", headers=_headers(),
                       json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": preview["version"]})
    run_id = made.json()["run"]["id"]
    assert _where(db) == {c: ["h_main"] for c in PAIR}                  # the unit moved; the record step failed once
    assert db.care_instruction_changes.count_documents({"source": "merge_care_plan"}) == 0
    db.barns.insert_one({"id": "barn_next", "name": "Next Barn", "status": "active", "timezone": "America/Denver"})
    db.horses.update_one({"id": "h_main"}, {"$set": {"barn_id": "barn_next",
                                                     "moved_at": datetime.now(timezone.utc).isoformat()}})
    asyncio.run(_again(db.name, run_id))
    asyncio.run(_again(db.name, run_id))
    brought = list(db.care_instruction_changes.find({"horse_id": "h_main", "source": "merge_care_plan"}))
    assert len(brought) == 1 and brought[0]["barn_id"] == "barn_next"


@pytest.mark.parametrize("details, raises", [
    ({"writeErrors": [{"code": 11000}], "writeConcernErrors": []}, False),
    ({"writeErrors": [], "writeConcernErrors": [{"code": 64, "errmsg": "waiting for replication timed out"}]}, True),
    ({"writeErrors": [{"code": 11000}], "writeConcernErrors": [{"code": 64}]}, True),
    ({"writeErrors": [{"code": 121}], "writeConcernErrors": []}, True),
], ids=["only_duplicates", "write_concern_only", "duplicates_and_write_concern", "another_write_error"])
def test_a_left_journal_write_is_skipped_only_when_another_worker_wrote_it_first(details, raises):
    """A row journalled "left" by another worker first is skipped; a write the database didn't confirm (a
    write-concern error, even with no write error) is never counted as journalled."""
    from pymongo.errors import BulkWriteError

    class Items:
        async def insert_many(self, *args, **kwargs):
            raise BulkWriteError(details)

    class Store:
        def __getitem__(self, _):
            return Items()
    call = run_module._journal_left(Store(), {"merge_id": "m1", "barn_id": BARN}, [("care_instruction_heads", "r1")], "why")
    if raises:
        with pytest.raises(BulkWriteError):
            asyncio.run(call)
    else:
        asyncio.run(call)


def test_the_urgency_comes_from_the_other_profiles_own_current_stay(client, isolated_app_database):
    """An urgent change from before the other profile itself arrived in the barn was not current there, so the plan
    brought across is not urgent either: the same rule as when its history stays behind."""
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")
    db.care_instruction_changes.update_many({"horse_id": "h_dup"}, {"$set": {"urgent": True}})
    _arrived(db, days_ago=1, history_days_ago=3)
    db.horses.update_one({"id": "h_dup"}, {"$set": {"moved_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()}})
    run = _merge(client, _preview(client)["version"])
    assert run["state"] == "completed", run
    brought = list(db.care_instruction_changes.find({"horse_id": "h_main", "source": "merge_care_plan"}))
    assert len(brought) == 1 and brought[0]["urgent"] is False


def test_a_history_from_the_kept_horses_current_stay_comes_across_without_a_second_change(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")
    _arrived(db, days_ago=1)                                     # the history was made after the kept horse arrived
    preview = _preview(client)
    assert preview["care_plan_comes_across"] is False and preview["staff_asked_to_review"] is False
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert _where(db) == {c: ["h_main"] for c in PAIR}
    assert db.care_instruction_changes.count_documents({"source": "merge_care_plan"}) == 0


def test_with_the_switch_off_no_preview_is_offered_and_the_merge_moves_nothing(client, isolated_app_database,
                                                                               monkeypatch):
    db = isolated_app_database
    _seed(db, kept_plan=True)
    _change(client, "h_dup", "3 qt")
    before = _where(db)
    monkeypatch.delenv(hlc_features.ENV_VAR, raising=False)
    assert client.get("/api/horses/h_main/merge-preview?source_horse_id=h_dup", headers=_headers()).status_code == 404
    made = client.post("/api/horses/h_main/merge", headers=_headers(), json={"source_horse_id": "h_dup", "reason": "Twice"})
    assert made.status_code == 200 and "run" not in made.json()
    assert _where(db) == before and db.horse_merge_runs.count_documents({}) == 0
    assert db.tasks.find_one({"id": "t_feed"})["linked_horse_ids"] == ["h_dup"]


def test_a_kept_plan_written_in_another_barn_still_holds_the_unit(client, isolated_app_database):
    """A plan keeps the barn it was last edited in, so a kept horse that moved barns can hold one stamped elsewhere: it
    is still the kept horse's plan (one per horse), and the other plan and its history stay."""
    db = isolated_app_database
    _seed(db)
    db.horse_care_profiles.insert_one({"id": "hcp_main_old", "horse_id": "h_main", "barn_id": "barn_before",
                                       "feeding": {"amount": "1 qt"}})
    _change(client, "h_dup", "3 qt")
    before = _where(db)
    preview = _preview(client)
    assert "horse_care_profiles" in preview["kept_as_they_are"] and preview["own_care_plan_stays"] is True
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert _where(db) == before and db.care_instruction_heads.count_documents({"horse_id": "h_main"}) == 0


def test_a_unit_found_held_while_it_moves_stays_whole_and_says_why(client, isolated_app_database, monkeypatch):
    """If the kept horse gains a plan or a history between the check and the move, the transaction sees it and every row
    of the unit stays, journalled with the reason: never the plan without its head, or the reverse."""
    from core import horse_merge_preview
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")
    preview = _preview(client)
    db.care_instruction_heads.insert_one({"id": "head_main", "barn_id": BARN, "horse_id": "h_main", "version": 1})
    real = horse_merge_preview.care_plan_decision

    async def stale(db_, barn_id, source_id, target_id):               # the check made before that write
        d = await real(db_, barn_id, source_id, target_id)
        d["kept_head"] = False
        d["move_head"] = d["dup_head"] and not d["kept_plan"]
        d["record"] = d["move_plan"] and not d["move_head"]
        return d
    monkeypatch.setattr(run_module.preview, "care_plan_decision", stale)
    run = _merge(client, preview["version"])
    assert run["state"] == "completed_with_items_left", run
    assert db.horse_care_profiles.find_one({"id": "hcp_dup"})["horse_id"] == "h_dup"
    assert db.care_instruction_heads.count_documents({"horse_id": "h_dup"}) == 1
    left = list(db.horse_merge_move_items.find({"state": "left"}, {"_id": 0, "collection": 1, "reason": 1}))
    assert sorted(r["collection"] for r in left) == sorted(PAIR)                  # the head's history stays with it
    assert all("gained its own care plan" in r["reason"] for r in left)


def test_when_only_the_history_stays_the_screen_is_not_told_of_a_plan(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, kept_plan=True, dup_plan=False)
    db.care_instruction_heads.insert_one({"id": "head_dup", "barn_id": BARN, "horse_id": "h_dup", "version": 1})
    preview = _preview(client)
    assert preview["kept_as_they_are"] == ["care_instruction_heads"] and preview["own_care_plan_stays"] is False


def test_the_head_and_its_history_are_never_on_two_horses_between_passes(client, isolated_app_database, monkeypatch):
    """One row a pass: after any pass, the head and every change and need that follows it are on the same horse."""
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")
    monkeypatch.setattr(run_module, "PASS_SIZE", 1)
    preview = _preview(client)
    made = client.post("/api/horses/h_main/merge", headers=_headers(),
                       json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": preview["version"]})
    run = made.json()["run"]
    for _ in range(40):
        where = _where(db)
        head = where["care_instruction_heads"]
        assert where["care_instruction_changes"] == head and where["care_instruction_reviews"] == head, where
        if run["state"] != "running":
            break
        run = client.post(f"/api/horses/h_main/merge-runs/{run['id']}/continue", headers=_headers()).json()
    assert _where(db) == {c: ["h_main"] for c in PAIR}


def test_a_lasting_failure_to_record_is_given_up_as_left_so_the_run_still_ends(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _stall_rest(client, "h_main")

    async def always_fails(db_, run):
        raise RuntimeError("a lasting fault")
    monkeypatch.setattr(run_module, "_record_care_plan_brought_across", always_fails)
    preview = _preview(client)
    made = client.post("/api/horses/h_main/merge", headers=_headers(),
                       json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": preview["version"]})
    run_id = made.json()["run"]["id"]
    for _ in range(run_module.RECORD_TRIES + 2):                     # each failing pass leaves the run running
        if db.horse_merge_runs.find_one({"id": run_id})["state"] != "running":
            break
        try:
            client.post(f"/api/horses/h_main/merge-runs/{run_id}/continue", headers=_headers())
        except RuntimeError:
            pass                                                       # this pass died; the run is tried again
    run = db.horse_merge_runs.find_one({"id": run_id}, {"_id": 0})
    assert run["state"] == "completed_with_items_left", run
    left = db.horse_merge_move_items.find_one({"state": "left", "collection": "care_instruction_changes"})
    assert left and "couldn't be recorded" in left["reason"]
    assert db.horse_care_profiles.find_one({"id": "hcp_dup"})["horse_id"] == "h_main"      # the plan still came across


def test_a_plan_with_only_descriptive_fields_comes_across_and_records_nothing(client, isolated_app_database):
    db = isolated_app_database
    _seed(db, dup_plan=False)
    db.horse_care_profiles.insert_one({"id": "hcp_dup", "horse_id": "h_dup", "barn_id": BARN,
                                       "riding_training": {"goals_short_term": "Hack out"}})
    _stall_rest(client, "h_main")
    preview = _preview(client)
    assert preview["care_plan_comes_across"] is True and preview["staff_asked_to_review"] is False   # nobody to ask
    run = _merge(client, preview["version"])
    assert run["state"] == "completed", run
    assert db.horse_care_profiles.find_one({"id": "hcp_dup"})["horse_id"] == "h_main"
    assert db.care_instruction_changes.count_documents({"source": "merge_care_plan"}) == 0   # nothing anyone carries out


def test_row_nothing_and_plan_the_plan_comes_across_and_starts_this_horses_history(client, isolated_app_database):
    db = isolated_app_database
    _seed(db)                                                            # this horse: nothing; the other: a plan
    preview = _preview(client)
    assert (preview["care_plan_comes_across"], preview["other_history_stays"]) == (True, False)
    _merge(client, preview["version"])
    head = db.care_instruction_heads.find_one({"horse_id": "h_main"})
    assert head and head["version"] == 1                                 # the brought-across change starts it
    assert db.care_instruction_changes.find_one({"horse_id": "h_main"})["source"] == "merge_care_plan"


@pytest.mark.parametrize("groom_read_it", [False, True])
def test_a_superseded_urgent_change_is_urgent_across_only_while_care_still_holds_someone_for_it(client, isolated_app_database, groom_read_it):
    """The lead's ruling (13 Nov): the brought-across change is urgent by the same definition as the tick
    (care_instruction_reviews.urgent_change_held): the other profile's current change is urgent, or a routine one
    superseded an urgent one that a worker there has not read. Once the groom has read it, nobody is held."""
    db = isolated_app_database
    _seed(db)
    r = client.post("/api/horse-ledger/h_dup/care-plan-changes", headers=_headers("cpu_mgr", "barn_manager"),
                    json={"reason": "Colic watch", "sections": {"feeding": {"soaking": True}}, "urgent": True})
    assert r.status_code == 200, r.text
    if groom_read_it:
        version = db.care_instruction_changes.find_one({"horse_id": "h_dup", "urgent": True})["version"]
        async def review():   # Care's own review (its routes are mounted only when reviews are on at boot)
            from motor.motor_asyncio import AsyncIOMotorClient
            motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
            try:
                return await cir.review(motor[db.name], {"id": "cpu_groom", "role": "groom", "barn_id": BARN}, BARN, "h_dup", version)
            finally:
                motor.close()
        assert asyncio.run(review())["review"]["status"] == "reviewed"
    _change(client, "h_dup", "3 qt")                                     # a later, routine change is the current one
    _stall_rest(client, "h_main")
    _merge(client, _preview(client)["version"])
    brought = db.care_instruction_changes.find_one({"horse_id": "h_main", "source": "merge_care_plan"})
    assert brought["urgent"] is (not groom_read_it)


def test_the_brought_across_change_is_urgent_whenever_care_holds_someone_even_with_no_urgent_change_found(client, isolated_app_database):
    """urgent_change_held's fallback (correction A): someone is held but no urgent change is found in the stay, so it
    returns the current, routine change, carried. The brought-across change follows the tick: urgent (independent
    review of 8d507c40)."""
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")                                     # routine only
    current = db.care_instruction_changes.find_one({"horse_id": "h_dup"}, sort=[("version", -1)])
    db.care_instruction_reviews.update_one({"horse_id": "h_dup", "worker_id": "cpu_groom", "version": current["version"]},
                                           {"$set": {"urgent": True}})      # held, with no urgent change to name
    _stall_rest(client, "h_main")
    _merge(client, _preview(client)["version"])
    assert db.care_instruction_changes.find_one({"horse_id": "h_main", "source": "merge_care_plan"})["urgent"] is True


def test_two_workers_recording_at_once_record_one_change(client, isolated_app_database, monkeypatch):
    """Both workers find no change (the second's look is made before the first's insert lands, simulated here by hiding
    it), both insert, and the database refuses the second: one change, two versions taken."""
    from motor.motor_asyncio import AsyncIOMotorCollection
    db = isolated_app_database
    _seed(db)
    _stall_rest(client, "h_main")
    run = _merge(client, _preview(client)["version"])
    db.care_instruction_changes.delete_many({"source": "merge_care_plan"})  # as if neither worker had recorded it yet
    before = db.care_instruction_heads.find_one({"horse_id": "h_main"})["version"]
    real = AsyncIOMotorCollection.find_one

    def blind(self, *args, **kwargs):                                     # each worker's lookup sees nothing
        if self.name == "care_instruction_changes" and (args[0] if args else {}).get("source") == "merge_care_plan":
            async def nothing():
                return None
            return nothing()
        return real(self, *args, **kwargs)
    monkeypatch.setattr(AsyncIOMotorCollection, "find_one", blind)

    async def both(db_name):
        from motor.motor_asyncio import AsyncIOMotorClient
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            mdb = motor[db_name]
            row = await mdb.horse_merge_runs.find_one({"id": run["id"]}, {"_id": 0})
            await run_module._record_care_plan_brought_across(mdb, row)
            await run_module._record_care_plan_brought_across(mdb, row)   # its insert is refused, and caught
        finally:
            motor.close()
    asyncio.run(both(db.name))
    assert db.care_instruction_changes.count_documents({"source": "merge_care_plan"}) == 1   # the index refused one
    assert db.care_instruction_heads.find_one({"horse_id": "h_main"})["version"] == before + 2   # both really inserted


def test_a_history_too_long_for_one_step_is_left_whole_for_a_person(client, isolated_app_database, monkeypatch):
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")
    monkeypatch.setattr(run_module, "UNIT_MAX_ROWS", 2)                  # plan, head, change and need: four rows
    run = _merge(client, _preview(client)["version"])
    assert run["state"] == "completed_with_items_left", run
    assert _where(db) == {c: ["h_dup"] for c in PAIR}
    left = list(db.horse_merge_move_items.find({"state": "left"}, {"_id": 0, "reason": 1}))
    assert len(left) == 4 and all("too long to move in one step" in r["reason"] for r in left)


@pytest.mark.parametrize("blip", ["timeout", "failover"])
def test_a_database_blip_while_recording_does_not_count_towards_giving_up(client, isolated_app_database, monkeypatch, blip):
    from pymongo.errors import AutoReconnect, OperationFailure
    db = isolated_app_database
    _seed(db)
    _stall_rest(client, "h_main")
    real, calls = run_module._record_care_plan_brought_across, []

    async def blips_twice(db_, run):
        calls.append(1)
        if len(calls) <= RECORD_BLIPS:
            raise OperationFailure("a moment's timeout", code=50) if blip == "timeout" else AutoReconnect("a failover")
        return await real(db_, run)
    monkeypatch.setattr(run_module, "_record_care_plan_brought_across", blips_twice)
    preview = _preview(client)
    made = client.post("/api/horses/h_main/merge", headers=_headers(),
                       json={"source_horse_id": "h_dup", "reason": "Entered twice", "preview_version": preview["version"]})
    run_id = made.json()["run"]["id"]
    for _ in range(RECORD_BLIPS + 2):
        if db.horse_merge_runs.find_one({"id": run_id})["state"] != "running":
            break
        try:
            client.post(f"/api/horses/h_main/merge-runs/{run_id}/continue", headers=_headers())
        except (OperationFailure, AutoReconnect):
            pass
    run = db.horse_merge_runs.find_one({"id": run_id}, {"_id": 0})
    assert run["state"] == "completed" and not run.get("record_tries"), run      # blips never counted as failures
    assert db.care_instruction_changes.count_documents({"source": "merge_care_plan"}) == 1


RECORD_BLIPS = run_module.RECORD_TRIES   # as many blips as failures it takes to give up: still recorded


def test_a_store_that_cannot_build_the_cross_barn_backstop_still_takes_care_changes(client, isolated_app_database):
    """cic_merge_once_any_barn is a backstop: where two merge_care_plan changes already share a merge, building it fails,
    and that is logged, never a failed care-instruction write."""
    db = isolated_app_database
    _seed(db)
    db.care_instruction_changes.drop()                                    # as a store made before the index existed
    db.care_instruction_changes.insert_many([{"horse_id": "h_main", "barn_id": BARN, "source": "merge_care_plan",
                                              "source_id": "m_twice", "version": 70},
                                             {"horse_id": "h_main", "barn_id": "barn_before", "source": "merge_care_plan",
                                              "source_id": "m_twice", "version": 1}])
    _change(client, "h_dup", "3 qt")                                     # recorded, with the index build failing
    names = [i["name"] for i in db.care_instruction_changes.list_indexes()]
    assert "cic_merge_once_any_barn" not in names and "cic_merge_once" in names


def _between_the_read_and_the_write(monkeypatch, disturb):
    """Run ``disturb`` once, after the unit's decision and rows are read and before its transaction writes: the run's
    commit for the care unit only (horse_merge_run._move_unit), never another collection's."""
    real = run_module._commit
    done = []

    async def commit(db_, apply):
        if "_move_unit" in getattr(apply, "__qualname__", "") and not done:
            done.append(True)
            await disturb(db_)
        return await real(db_, apply)
    monkeypatch.setattr(run_module, "_commit", commit)
    return done


def test_a_plan_the_kept_horse_gains_while_only_the_plan_moves_keeps_the_unit_whole(client, isolated_app_database, monkeypatch):
    """The transaction's own check (mutant C9, the lead 13 Nov): the kept horse has only a history, so the other plan
    moves alone; a plan written on the kept horse after the read is seen inside the transaction and every row stays,
    for that reason, not the unique index's."""
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")
    _stall_rest(client, "h_main")                                  # a head, no plan: the plan moves without its head
    preview = _preview(client)
    assert preview["care_plan_comes_across"] is True

    async def gain_a_plan(db_):
        await db_.horse_care_profiles.insert_one({"id": "hcp_gained", "horse_id": "h_main", "barn_id": BARN,
                                                  "feeding": {"amount": "5 qt"}})
    done = _between_the_read_and_the_write(monkeypatch, gain_a_plan)
    run = _merge(client, preview["version"])
    assert done and run["state"] == "completed_with_items_left", run
    assert db.horse_care_profiles.find_one({"id": "hcp_dup"})["horse_id"] == "h_dup"
    assert db.horse_care_profiles.find_one({"id": "hcp_gained"})["horse_id"] == "h_main"
    left = list(db.horse_merge_move_items.find({"state": "left", "collection": "horse_care_profiles"}, {"_id": 0, "reason": 1}))
    assert [r["reason"] for r in left] == ["the kept horse gained its own care plan while this one moved"]
    assert db.care_instruction_changes.count_documents({"source": "merge_care_plan"}) == 0


def test_a_row_of_the_unit_changed_while_it_moves_keeps_the_unit_whole(client, isolated_app_database, monkeypatch):
    """The transaction's write count (mutant C10): a change of the history reassigned after the rows were read means
    part of the unit changed, so nothing of it moves and every row is journalled left with why."""
    db = isolated_app_database
    _seed(db)
    _change(client, "h_dup", "3 qt")                               # the kept horse has neither: plan and history move
    preview = _preview(client)
    change = db.care_instruction_changes.find_one({"horse_id": "h_dup"})

    async def reassign(db_):
        await db_.care_instruction_changes.update_one({"_id": change["_id"]}, {"$set": {"horse_id": "h_elsewhere"}})
    done = _between_the_read_and_the_write(monkeypatch, reassign)
    run = _merge(client, preview["version"])
    assert done and run["state"] == "completed_with_items_left", run
    assert db.horse_care_profiles.find_one({"id": "hcp_dup"})["horse_id"] == "h_dup"
    assert db.care_instruction_heads.count_documents({"horse_id": "h_dup"}) == 1
    left = list(db.horse_merge_move_items.find({"state": "left", "collection": {"$in": list(PAIR)}}, {"_id": 0, "reason": 1}))
    assert left and {r["reason"] for r in left} == {"part of it changed while it was moving"}
    assert db.horse_merge_move_items.count_documents({"state": "moved", "collection": {"$in": list(PAIR)}}) == 0
