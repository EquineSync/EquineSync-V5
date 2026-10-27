"""Trainer-chosen plan-note visibility (founder, 26 Oct 2026). Real app and MongoDB."""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_pn"
ROLES = {"trainer_pn": "trainer", "trainer_2": "trainer", "manager_pn": "barn_manager", "owner_pn": "horse_owner", "other_bm": "barn_manager"}


def h(user):
    barn = "barn_pn_other" if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "PN", "status": "active"}, {"id": "barn_pn_other", "name": "O", "status": "active"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                            "barn_id": "barn_pn_other" if uid == "other_bm" else BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active", "minor_status": "adult"})
    d.horses.insert_one({"id": "h1", "barn_id": BARN, "name": "Apple", "owner_id": "owner_pn"})
    d.training_plans.insert_one({"id": "plan1", "barn_id": BARN, "updated_at": "2026-10-20",
                                 "data": {"horse_id": "h1", "horse_name": "Apple", "trainer_user_id": "trainer_pn",
                                          "goal": "Lengthen stride", "status": "active", "plan_notes": "Flat work, then poles."}})
    return d


def setv(client, user, visible, expected, rid="pn-set-1"):
    return client.put("/api/training-plans/plan1/note-visibility", headers=h(user),
                      json={"request_id": rid, "visible": visible, "expected_visible": expected})


def owner_plans(client):
    return client.get("/api/owner-portal/training-performance", headers=h("owner_pn")).json()["plans"]


def test_notes_are_private_until_the_trainer_shares_them(client, db):
    assert "plan_notes" not in owner_plans(client)[0]
    shared = setv(client, "trainer_pn", True, False)
    assert shared.status_code == 200, shared.text
    assert shared.json()["notes_owner_visible"] is True
    assert owner_plans(client)[0]["plan_notes"] == "Flat work, then poles."
    assert setv(client, "trainer_pn", False, True, rid="pn-set-2").json()["notes_owner_visible"] is False
    assert "plan_notes" not in owner_plans(client)[0]
    history = db.training_plans.find_one({"id": "plan1"})["notes_visibility_history"]
    assert [(x["visible"], x["by_user_id"]) for x in history] == [(True, "trainer_pn"), (False, "trainer_pn")]


def test_only_the_plans_trainer_or_management_choose(client, db):
    assert setv(client, "trainer_2", True, False).status_code == 403
    assert setv(client, "owner_pn", True, False).status_code == 403
    assert setv(client, "other_bm", True, False).status_code == 404
    assert setv(client, "manager_pn", True, False).status_code == 200


def test_a_stale_choice_is_refused_and_a_replay_is_not_reapplied(client, db):
    assert setv(client, "trainer_pn", True, False).status_code == 200
    assert setv(client, "trainer_pn", True, False).status_code == 200  # exact replay
    assert len(db.training_plans.find_one({"id": "plan1"})["notes_visibility_history"]) == 1
    stale = setv(client, "trainer_pn", True, False, rid="pn-set-2")
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "visibility_changed"
    assert setv(client, "trainer_pn", False, False).status_code == 409  # same id, different choice


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_only_booleans_are_accepted(client, db, value):
    assert setv(client, "trainer_pn", value, False).status_code == 422


def test_the_generic_plan_editor_cannot_share_notes(client, db):
    patched = client.patch("/api/feature-modules/training-plans/records/plan1", headers=h("manager_pn"),
                           json={"data": {"notes_owner_visible": True}})
    assert patched.status_code == 200, patched.text
    assert db.training_plans.find_one({"id": "plan1"}).get("notes_owner_visible") is not True
    assert "plan_notes" not in owner_plans(client)[0]


def test_changes_are_audited(client, db):
    setv(client, "trainer_pn", True, False)
    row = db.audit_log.find_one({"action": "training_plan.note_visibility_set", "resource_id": "plan1"})
    assert row and row["metadata"]["notes_owner_visible"] is True


def test_a_trainer_cannot_take_over_a_legacy_plan_and_share_its_notes(client, db):
    db.training_plans.update_one({"id": "plan1"}, {"$unset": {"data.trainer_user_id": ""}, "$set": {"data.trainer_id": "trainer_2"}})
    patched = client.patch("/api/feature-modules/training-plans/records/plan1", headers=h("trainer_pn"), json={"data": {}})
    assert patched.status_code in (200, 403, 409, 422), patched.text
    assert setv(client, "trainer_pn", True, False).status_code == 403
    assert "plan_notes" not in owner_plans(client)[0]


def test_reassigning_a_shared_plan_makes_its_notes_private_again(client, db):
    assert setv(client, "trainer_pn", True, False).status_code == 200
    moved = client.patch("/api/feature-modules/training-plans/records/plan1", headers=h("manager_pn"),
                         json={"data": {"trainer_user_id": "trainer_2"}})
    assert moved.status_code == 200, moved.text
    row = db.training_plans.find_one({"id": "plan1"})
    assert row["notes_owner_visible"] is False and row["notes_visibility_history"][-1]["reason"] == "trainer_changed"
    assert "plan_notes" not in owner_plans(client)[0]


def test_an_unrelated_edit_keeps_the_trainers_choice(client, db):
    assert setv(client, "trainer_pn", True, False).status_code == 200
    assert client.patch("/api/feature-modules/training-plans/records/plan1", headers=h("trainer_pn"),
                        json={"data": {"goal": "Lengthen and collect"}}).status_code == 200
    assert db.training_plans.find_one({"id": "plan1"})["notes_owner_visible"] is True


def test_an_archived_plan_cannot_change(client, db):
    db.training_plans.update_one({"id": "plan1"}, {"$set": {"archived_at": "2026-10-21"}})
    assert setv(client, "trainer_pn", True, False).status_code == 404


def test_another_user_reusing_a_request_id_is_refused(client, db):
    assert setv(client, "trainer_pn", True, False).status_code == 200
    assert setv(client, "manager_pn", True, False).status_code == 409
