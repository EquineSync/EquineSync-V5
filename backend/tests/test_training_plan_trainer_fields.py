"""A plan's trainer fields come from a verified trainer, never from what a request types.

The legacy data.trainer_id decides who a plan's trainer is (training_plan_notes, the trainer's own plan list), and
trainer_name is what an owner reads. Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from test_lesson_booking_requests import BARN, ROLES, db, h, ok  # noqa: F401 (shared fixtures)
from test_training_member_checks import end, guest, GUEST, not_current, plan, plans, edit  # noqa: F401 (shared fixtures)


def stored(database, record):
    return database.training_plans.find_one({"id": record["id"]})["data"]


def test_a_cleared_trainer_takes_their_name_with_them_and_a_typed_one_isn_t_kept(client, plans):
    made = ok(plan(client))
    data = ok(edit(client, made, trainer_user_id="", trainer_name="Someone Else"))["data"]
    assert data["trainer_user_id"] == "" and "trainer_name" not in data


def test_a_departed_trainers_name_can_t_be_walked_to_another_horse(client, plans):
    plans.horses.insert_one({"id": "h_other", "barn_id": BARN, "name": "Other Horse", "status": "active"})
    made = ok(plan(client))
    end(plans)
    data = ok(edit(client, made, trainer_user_id="", horse_id="h_other"))["data"]
    assert data["horse_id"] == "h_other" and "trainer_name" not in data


def test_a_plan_that_never_had_an_id_keeps_its_name_and_can_t_be_renamed(client, plans):
    made = ok(plan(client))
    plans.training_plans.update_one({"id": made["id"]}, {"$unset": {"data.trainer_user_id": ""}, "$set": {"data.trainer_name": "Old Name"}})
    assert ok(edit(client, made, goal="Softer", trainer_name="Someone Else"))["data"]["trainer_name"] == "Old Name"


def test_a_plan_with_no_trainer_can_t_be_given_a_typed_name(client, plans):
    made = ok(plan(client))
    plans.training_plans.update_one({"id": made["id"]}, {"$unset": {"data.trainer_user_id": "", "data.trainer_name": ""}})
    assert "trainer_name" not in ok(edit(client, made, trainer_name="Someone Else"))["data"]


def test_naming_a_trainer_still_stamps_their_name_over_a_typed_one(client, plans):
    made = ok(plan(client))
    assert ok(edit(client, made, trainer_user_id="trainer_br", trainer_name="Someone Else"))["data"]["trainer_name"] != "Someone Else"


def test_a_request_can_t_write_the_legacy_trainer_id(client, plans):
    made = client.post("/api/feature-modules/training-plans/records", headers=h("manager_br"),
                       json={"data": {"horse_id": "h_plan", "trainer_user_id": GUEST, "title": "Plan", "goal": "Steady", "trainer_id": "trainer_2"}})
    assert "trainer_id" not in ok(made)["data"]
    assert "trainer_id" not in ok(edit(client, ok(plan(client)), trainer_id="trainer_2"))["data"]


def test_a_plans_legacy_trainer_id_survives_and_can_t_be_changed(client, plans):
    made = ok(plan(client))
    plans.training_plans.update_one({"id": made["id"]}, {"$set": {"data.trainer_id": "trainer_br"}})
    assert ok(edit(client, made, goal="Softer", trainer_id="trainer_2"))["data"]["trainer_id"] == "trainer_br"
    assert stored(plans, made)["trainer_id"] == "trainer_br"


def test_a_trainer_can_t_reach_a_plan_by_writing_their_id_into_it(client, plans):
    made = ok(plan(client))
    listed = lambda: [p["id"] for p in ok(client.get("/api/trainer/operating-center", headers=h("trainer_2")))["active_plans"]]  # noqa: E731
    ok(edit(client, made, trainer_id="trainer_2"))
    assert made["id"] not in listed()
    plans.training_plans.update_one({"id": made["id"]}, {"$set": {"data.trainer_id": "trainer_2"}})
    assert made["id"] in listed()  # the control: a legacy id on the record does reach that trainer


def take(client, record, **data):
    return client.patch(f"/api/feature-modules/training-plans/records/{record['id']}", headers=h("trainer_2"), json={"data": data})


def share(client, record, user, rid, visible=True, expected=False):
    return client.put(f"/api/training-plans/{record['id']}/note-visibility", headers=h(user),
                      json={"request_id": rid, "visible": visible, "expected_visible": expected})


@pytest.mark.parametrize("data", [{"trainer_user_id": "trainer_2"}, {"trainer_user_id": ""}, {"trainer_user_id": None}], ids=["themselves", "empty", "null"])
def test_a_trainer_can_t_take_a_plan_another_trainer_holds(client, plans, data):
    made = ok(plan(client, trainer="trainer_br"))
    before = stored(plans, made)
    refused = take(client, made, **data)
    assert refused.status_code == 403 and "another trainer" in refused.json()["detail"]
    assert stored(plans, made) == before
    refused = share(client, made, "trainer_2", "plan-take-share")
    assert refused.status_code == 403 and "plan's trainer" in refused.json()["detail"]  # may_set's own refusal
    assert plans.training_plans.find_one({"id": made["id"]}).get("notes_owner_visible") is not True


def test_a_trainer_can_t_take_a_plan_whose_trainer_has_left(client, plans):
    made = ok(plan(client))
    end(plans)
    assert take(client, made, trainer_user_id="trainer_2").status_code == 403


def test_the_trainer_holding_a_plan_still_edits_it_and_shares_it(client, plans):
    made = ok(plan(client, trainer="trainer_2"))
    assert ok(take(client, made, goal="Softer", trainer_user_id="trainer_2"))["data"]["goal"] == "Softer"
    ok(share(client, made, "trainer_2", "plan-own-share"))


def test_management_moves_a_plan(client, plans):
    made = ok(plan(client, trainer="trainer_br"))
    assert ok(edit(client, made, trainer_user_id="trainer_2"))["data"]["trainer_user_id"] == "trainer_2"
    ok(share(client, made, "trainer_2", "plan-moved-share"))


def test_a_trainer_stamping_a_legacy_plan_leaves_the_legacy_trainer_in_place(client, plans):
    made = ok(plan(client))
    plans.training_plans.update_one({"id": made["id"]}, {"$unset": {"data.trainer_user_id": ""}, "$set": {"data.trainer_id": "trainer_br"}})
    data = ok(take(client, made, goal="Softer"))["data"]
    assert (data["trainer_user_id"], data["trainer_id"]) == ("trainer_2", "trainer_br")
    assert share(client, made, "trainer_2", "plan-stamp-share").status_code == 403


def test_management_naming_a_trainer_replaces_a_legacy_id_and_the_new_trainer_can_share(client, plans):
    made = ok(plan(client))
    plans.training_plans.update_one({"id": made["id"]}, {"$set": {"data.trainer_id": GUEST}})
    assert "trainer_id" not in ok(edit(client, made, trainer_user_id="trainer_br"))["data"]
    ok(share(client, made, "trainer_br", "plan-replaced-share"))


def test_replacing_a_legacy_id_on_a_shared_plan_returns_it_to_private(client, plans):
    made = ok(plan(client))
    plans.training_plans.update_one({"id": made["id"]}, {"$set": {"data.trainer_id": GUEST, "notes_owner_visible": True}})
    ok(edit(client, made, trainer_user_id="trainer_br"))
    assert plans.training_plans.find_one({"id": made["id"]}).get("notes_owner_visible") is False


def test_clearing_a_trainer_leaves_a_legacy_id_for_management_to_replace(client, plans):
    made = ok(plan(client))
    plans.training_plans.update_one({"id": made["id"]}, {"$set": {"data.trainer_id": "trainer_br"}})
    assert ok(edit(client, made, trainer_user_id=""))["data"]["trainer_id"] == "trainer_br"


DELEGATE = "groom_delegate"


@pytest.fixture
def delegate(plans):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    ROLES[DELEGATE] = "groom"
    plans.users.insert_one({"id": DELEGATE, "email": f"{DELEGATE}@example.test", "full_name": "Delegate", "role": "groom", "barn_id": BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active", "minor_status": "adult"})
    plans.delegations.insert_one({"id": "dl_plan", "barn_id": BARN, "from_user_id": "trainer_2", "to_user_id": DELEGATE, "status": "active", "capabilities": ["training:write"],
                                  "starts_at": (now - timedelta(days=1)).isoformat(), "ends_at": (now + timedelta(days=6)).isoformat(), "reason": "Away at a show"})
    yield plans
    ROLES.pop(DELEGATE, None)


def as_delegate(client, record, **data):
    return client.patch(f"/api/feature-modules/training-plans/records/{record['id']}", headers=h(DELEGATE), json={"data": data})


@pytest.mark.parametrize("data", [{"trainer_user_id": "trainer_2"}, {"trainer_user_id": ""}, {"trainer_user_id": None}], ids=["named", "empty", "null"])
def test_a_delegate_can_t_move_a_plan_for_the_trainer_who_delegated(client, delegate, data):
    made = ok(plan(client, trainer="trainer_br"))
    before = stored(delegate, made)
    refused = as_delegate(client, made, **data)
    assert refused.status_code == 403 and "management" in refused.json()["detail"]
    assert stored(delegate, made) == before
    assert share(client, made, "trainer_2", "plan-delegate-share").status_code == 403


def test_a_delegate_can_t_name_a_trainer_on_a_plan_with_none(client, delegate):
    made = ok(plan(client))
    delegate.training_plans.update_one({"id": made["id"]}, {"$unset": {"data.trainer_user_id": "", "data.trainer_name": ""}})
    assert as_delegate(client, made, trainer_user_id="trainer_2").status_code == 403


def test_a_delegate_s_other_edits_still_work(client, delegate):
    made = ok(plan(client, trainer="trainer_br"))
    assert ok(as_delegate(client, made, goal="Softer"))["data"]["goal"] == "Softer"
    assert ok(as_delegate(client, made, goal="Softer still", trainer_user_id="trainer_br"))["data"]["trainer_user_id"] == "trainer_br"


def test_a_blank_trainer_sent_as_another_blank_isn_t_a_move(client, delegate):
    made = ok(plan(client))
    delegate.training_plans.update_one({"id": made["id"]}, {"$set": {"data.trainer_user_id": ""}, "$unset": {"data.trainer_name": ""}})
    assert ok(as_delegate(client, made, trainer_user_id=None, goal="Softer"))["data"]["goal"] == "Softer"


def test_a_delegate_can_t_replace_a_legacy_id(client, delegate):
    made = ok(plan(client))
    delegate.training_plans.update_one({"id": made["id"]}, {"$unset": {"data.trainer_user_id": ""}, "$set": {"data.trainer_id": "trainer_br"}})
    assert as_delegate(client, made, trainer_user_id="trainer_2").status_code == 403
    assert stored(delegate, made)["trainer_id"] == "trainer_br"


def test_management_clearing_then_naming_replaces_a_legacy_id(client, plans):
    made = ok(plan(client))
    plans.training_plans.update_one({"id": made["id"]}, {"$set": {"data.trainer_id": "trainer_2"}})
    assert ok(edit(client, made, trainer_user_id=""))["data"]["trainer_id"] == "trainer_2"
    assert "trainer_id" not in ok(edit(client, made, trainer_user_id="trainer_br"))["data"]
