"""D2 (founder 11c, lead 9 Nov 2026): handing a horse's training over from the screen.

The list offers ``handover`` (send one from running training), ``trainer_accept`` and ``trainer_decline`` (the receiving
trainer's answer) by the rules the routes apply; ``handover-options`` lists the programs it could move to; and the
trainer who sent a hand-over may withdraw it while it waits (L4), through End.

Real app and MongoDB, on the hand-over fixtures (h1 "Apple" runs in trainer_tp's program; trainer_2 has "Jumping
program").
"""
from __future__ import annotations

import pytest

from tests.test_training_enrollment_handover import REFUSED, _hand, _row, _trainer, running, switch  # noqa: F401
from tests.test_training_programs import BARN, ROLES, code, db, decide, h, ok, on, person, program, propose  # noqa: F401

HANDOVER_FLAGS = ("handover", "trainer_accept", "trainer_decline")


def _flags(client, user, enrollment_id):
    item = next(i for i in ok(client.get("/api/horses/h1/training-enrollments", headers=h(user)))["items"]
                if i["id"] == enrollment_id)
    return {k: item["can"][k] for k in HANDOVER_FLAGS}


def _options(client, old, user="owner_tp"):
    return client.get(f"/api/training-enrollments/{old['id']}/handover-options", headers=h(user))


# ---------------------------------------------------------------- what may be handed over, and to where

@pytest.mark.parametrize("user, offered", [("owner_tp", True), ("trainer_tp", True), ("trainer_2", False),
                                           ("manager_tp", False)])
def test_running_training_is_offered_for_hand_over_to_the_owner_side_and_its_trainer(client, db, running, user, offered):
    old, _ = running
    assert _flags(client, user, old["id"])["handover"] is offered


def test_nothing_is_offered_for_hand_over_with_the_switch_off(client, db, running, monkeypatch):
    old, _ = running
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    assert _flags(client, "owner_tp", old["id"])["handover"] is False
    assert _options(client, old).status_code == 404


def test_the_options_are_the_programs_it_could_move_to_with_their_terms(client, db, running):
    old, target = running
    archived = ok(program(client, rid="tp-prog-arch", user="trainer_2", name="Archived program"))
    ok(client.post(f"/api/training-programs/{archived['id']}/archive", headers=h("trainer_2"),
                   json={"request_id": "tp-arch-x", "version": archived["version"]}))
    items = ok(_options(client, old))["items"]
    assert [i["id"] for i in items] == [target["id"]]   # not its own, not an archived one
    assert items[0]["terms"]["name"] == "Jumping program" and items[0]["trainer_name"] == "trainer_2"
    assert items[0]["terms_version"] == target["terms_version"] and "trainer_user_id" not in items[0]


def test_a_program_whose_trainer_left_or_that_already_holds_the_horse_isnt_offered(client, db, running):
    old, target = running
    hacking = ok(program(client, rid="tp-prog-hack", user="trainer_2", name="Hacking program"))
    ok(_hand(client, old, hacking, "owner_tp", rid="tp-ho-hack"))   # a hand-over waiting there holds the horse's place
    assert [i["id"] for i in ok(_options(client, old))["items"]] == [target["id"]]
    db.users.update_one({"id": "trainer_2"}, {"$set": {"role_status": "suspended"}})
    assert ok(_options(client, old))["items"] == []


@pytest.mark.parametrize("user", ["trainer_2", "manager_tp"])
def test_only_someone_who_may_send_it_sees_the_options(client, db, running, user):
    old, _ = running
    refused = _options(client, old, user)
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED


def test_training_that_isnt_running_has_no_options(client, db, switch):
    enr = ok(propose(client, ok(program(client))))
    assert code(_options(client, enr)) == "not_running"


# ---------------------------------------------------------------- the receiving trainer's answer

def test_the_receiving_trainer_is_offered_their_answer_until_they_give_it(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    assert _flags(client, "trainer_2", new["id"]) == {"handover": False, "trainer_accept": True, "trainer_decline": True}
    assert _flags(client, "owner_tp", new["id"])["trainer_accept"] is False   # the owner side answers its own way
    ok(_trainer(client, new))   # agreed; it waits for the owner
    assert _flags(client, "trainer_2", new["id"]) == {"handover": False, "trainer_accept": False, "trainer_decline": True}


def test_a_suspended_receiving_trainer_is_offered_nothing(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    db.users.update_one({"id": "trainer_2"}, {"$set": {"role_status": "suspended"}})
    assert ok(client.get("/api/horses/h1/training-enrollments", headers=h("owner_tp")))["items"]   # still listed
    assert _flags(client, "owner_tp", new["id"]) == {"handover": False, "trainer_accept": False, "trainer_decline": False}


# ---------------------------------------------------------------- the sender withdraws (L4)

def _end(client, enr, user, rid="tp-end-w"):
    return client.post(f"/api/training-enrollments/{enr['id']}/end", headers=h(user), json={
        "request_id": rid, "version": enr["version"], "effective_to": enr["effective_from"], "reason": "Not now"})


def test_the_trainer_who_sent_a_hand_over_may_withdraw_it_while_it_waits(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    item = next(i for i in ok(client.get("/api/horses/h1/training-enrollments", headers=h("trainer_tp")))["items"]
                if i["id"] == new["id"])
    assert item["can"]["end"] is True
    ended = ok(_end(client, new, "trainer_tp"))
    assert ended["state"] == "ended" and _row(db, old["id"])["state"] == "accepted"   # the old training runs on
    told = {r["user_id"] for r in db.notifications.find({"event_type": "training_handover.closed"})}
    assert told == {"owner_tp", "trainer_2"}   # withdrawn: the others are told, never the sender


def test_a_sender_who_is_no_longer_a_current_trainer_cannot_withdraw(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"role_status": "suspended"}})
    assert _end(client, new, "trainer_tp").status_code == 403


@pytest.mark.parametrize("user", ["manager_tp", "trainer_2_outsider"])
def test_no_one_else_withdraws_a_hand_over_as_its_sender(client, db, running, person, user):
    old, target = running
    if user == "trainer_2_outsider":
        person(user, "trainer")
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    refused = _end(client, new, user)
    assert refused.status_code == 403
    assert _row(db, new["id"])["state"] == "proposed"
