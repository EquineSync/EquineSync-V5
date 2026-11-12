"""A horse's care plan and its versioned instruction history merge as one unit (the lead, 12 Nov 2026, case C).

Behind HLC_FEATURES=merge_moves_records, like the rest of the moving merge. If the kept horse holds any part of the unit
(a care plan or an instruction head), the whole unit stays on the old profile, with its changes and review needs;
otherwise it all moves. The preview and the run read one decision (horse_merge_preview.kept_horse_holds), and the preview
names the other profile's care plan when it stays.

Real application, test DB. The duplicate's instruction history is made through the care-profile route with reviews on
(CARE_INSTRUCTION_REVIEWS_ENABLED), so a groom with a task on it has a real review need; the merge runs through its
preview, merge and continue routes."""
from __future__ import annotations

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


def test_the_reverse_the_kept_horse_has_a_history_and_no_plan_so_the_other_plan_does_not_move_alone(
        client, isolated_app_database):
    """A head without a plan on the kept horse is what a merge before this change could leave (case C moved the head
    alone), so it is the state this test starts from."""
    db = isolated_app_database
    _seed(db)
    db.care_instruction_heads.insert_one({"id": "head_main", "barn_id": BARN, "horse_id": "h_main", "version": 1})
    preview = _preview(client)
    assert preview["kept_as_they_are"] == ["horse_care_profiles"] and preview["own_care_plan_stays"] is True
    _merge(client, preview["version"])
    assert db.horse_care_profiles.find_one({"id": "hcp_dup"})["horse_id"] == "h_dup"
    assert db.horse_care_profiles.count_documents({"horse_id": "h_main"}) == 0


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
    real = horse_merge_preview.kept_horse_holds

    async def stale(db_, barn_id, target_id, moved=None):            # the check made before that write
        held = await real(db_, barn_id, target_id, moved)
        return held - {"horse_care_profiles", "care_instruction_heads"}
    monkeypatch.setattr(run_module.preview, "kept_horse_holds", stale)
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
