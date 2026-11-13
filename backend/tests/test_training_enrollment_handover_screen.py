"""D2 (founder 11c, lead 9 Nov 2026): handing a horse's training over from the screen.

The list offers ``handover`` (send one from running training), ``trainer_accept`` and ``trainer_decline`` (the receiving
trainer's answer) by the rules the routes apply; ``handover-options`` lists the programs it could move to; and the
trainer who sent a hand-over may withdraw it while it waits (L4), through End.

Real app and MongoDB, on the hand-over fixtures (h1 "Apple" runs in trainer_tp's program; trainer_2 has "Jumping
program").
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from core import training_programs as tp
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
    for other in ("trainer_tp", "manager_tp"):   # current trainers here, but not of the program it moves to
        assert _flags(client, other, new["id"]) == {"handover": False, "trainer_accept": False, "trainer_decline": False}
        assert _trainer(client, new, user=other, rid=f"tp-hd-{other}").status_code == 403
    ok(_trainer(client, new))   # agreed; it waits for the owner
    assert _flags(client, "trainer_2", new["id"]) == {"handover": False, "trainer_accept": False, "trainer_decline": True}


def test_a_suspended_receiving_trainer_is_offered_nothing_the_route_would_refuse(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    db.users.update_one({"id": "trainer_2"}, {"$set": {"role_status": "suspended"}})
    assert _flags(client, "trainer_2", new["id"]) == {"handover": False, "trainer_accept": False, "trainer_decline": False}
    assert _trainer(client, new).status_code == 403
    assert _trainer(client, new, decision="decline", rid="tp-hd-dec").status_code == 403


def test_a_finished_hand_over_asks_its_trainer_nothing_more(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    ok(_trainer(client, new))   # both sides have agreed: it runs
    assert _row(db, new["id"])["state"] == "accepted"
    assert _flags(client, "trainer_2", new["id"]) == {"handover": True, "trainer_accept": False, "trainer_decline": False}


def test_a_plain_proposal_offers_its_trainer_no_hand_over_answer(client, db, switch):
    enr = ok(propose(client, ok(program(client))))
    assert _flags(client, "trainer_tp", enr["id"]) == {"handover": False, "trainer_accept": False, "trainer_decline": False}


def test_a_suspended_trainer_is_not_offered_a_hand_over_of_their_own_training(client, db, running):
    old, _ = running
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"role_status": "suspended"}})
    assert _flags(client, "trainer_tp", old["id"])["handover"] is False
    assert _options(client, old, "trainer_tp").status_code == 403


def _barn_today(monkeypatch, today):
    async def barn_today(db_, barn_id):
        return today
    monkeypatch.setattr(tp, "_today", barn_today)


@pytest.mark.parametrize("ends, offered", [("2099-01-08", False), ("2099-01-09", True), ("2099-01-10", True)])
def test_training_that_ended_before_yesterday_can_no_longer_be_handed_over(client, db, running, monkeypatch, ends, offered):
    # A hand-over starts today or later and ends the old training the day before, inside its own dates, so one that
    # ended before yesterday has no day left to hand over from; it is still "accepted" until someone ends it.
    old, target = running
    _barn_today(monkeypatch, "2099-01-10")
    db.training_enrollments.update_one({"id": old["id"]}, {"$set": {"effective_to": ends}})
    assert _flags(client, "owner_tp", old["id"])["handover"] is offered
    if offered:
        assert [i["id"] for i in ok(_options(client, old))["items"]] == [target["id"]]
        assert ok(_hand(client, {**old, "version": _row(db, old["id"])["version"]}, target, "owner_tp",
                        effective_from="2099-01-10"))
    else:
        assert code(_options(client, old)) == "period_over"
        assert _hand(client, {**old, "version": _row(db, old["id"])["version"]}, target, "owner_tp",
                     effective_from="2099-01-10").status_code == 422


def test_an_unread_barn_date_offers_no_hand_over_and_keeps_the_list(client, db, running, monkeypatch):
    old, _ = running

    async def unread(db_, barn_id):
        raise HTTPException(503, {"code": "barn_date_unavailable"})
    monkeypatch.setattr(tp, "_today", unread)
    assert _flags(client, "owner_tp", old["id"])["handover"] is False   # sending would be refused the same way
    assert _options(client, old).status_code == 503


def test_a_waiting_hand_over_whose_start_passed_or_that_was_declined_holds_no_place(client, db, running, monkeypatch):
    old, target = running
    hacking = ok(program(client, rid="tp-prog-hack", user="trainer_2", name="Hacking program"))
    riding = ok(program(client, rid="tp-prog-ride", user="trainer_2", name="Riding program"))
    ok(_hand(client, old, hacking, "owner_tp", rid="tp-ho-hack"))                       # its start, 1 Jan 2099, passes
    declined = ok(_hand(client, old, riding, "owner_tp", rid="tp-ho-ride"))["to"]
    ok(_trainer(client, declined, decision="decline", rid="tp-hd-ride"))
    _barn_today(monkeypatch, "2099-01-02")
    assert [i["id"] for i in ok(_options(client, old))["items"]] == [target["id"], hacking["id"], riding["id"]]
    # And sending there succeeds: the send closes the passed one first, as the options assumed.
    current = {**old, "version": _row(db, old["id"])["version"]}
    assert ok(_hand(client, current, hacking, "owner_tp", rid="tp-ho-hack-2", effective_from="2099-01-02"))


def test_another_barns_program_is_never_offered(client, db, running):
    old, target = running
    copy = db.training_programs.find_one({"id": target["id"]}, {"_id": 0})
    db.training_programs.insert_one({**copy, "id": "tp_other_barn", "barn_id": "barn_other"})   # trainer_2 works there too
    assert [i["id"] for i in ok(_options(client, old))["items"]] == [target["id"]]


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


def test_the_old_trainer_cannot_withdraw_a_hand_over_the_owner_sent(client, db, running):
    # L4 gives withdrawal to the trainer who sent it; the owner side's hand-over is the owner side's to withdraw.
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    item = next(i for i in ok(client.get("/api/horses/h1/training-enrollments", headers=h("trainer_tp")))["items"]
                if i["id"] == new["id"])
    assert item["can"]["end"] is False
    assert _end(client, new, "trainer_tp").status_code == 403
    assert _row(db, new["id"])["state"] == "proposed"


def test_the_sender_cannot_end_the_hand_over_once_it_runs(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    fin = ok(_trainer(client, new))
    ok(decide(client, fin))   # the owner agrees too: it runs in trainer_2's program
    assert _row(db, new["id"])["state"] == "accepted"
    assert _end(client, {**new, "version": _row(db, new["id"])["version"]}, "trainer_tp").status_code == 403


def test_a_trainer_who_sent_it_as_the_owner_withdraws_only_while_still_the_owner(client, db, running, person):
    # A trainer who also owns the horse sends as its owner (_handover_sender asks the owner side first). After the
    # horse is sold they are neither its owner nor the trainer it moves from, so L4's sender right isn't theirs.
    old, target = running
    person("coach_owner", "trainer")
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "coach_owner"}})
    new = ok(_hand(client, old, target, "coach_owner"))["to"]
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "owner_tp"}})
    assert _end(client, new, "coach_owner").status_code == 403
    assert _row(db, new["id"])["state"] == "proposed"


@pytest.mark.parametrize("user", ["manager_tp", "trainer_2_outsider"])
def test_no_one_else_withdraws_a_hand_over_as_its_sender(client, db, running, person, user):
    old, target = running
    if user == "trainer_2_outsider":
        person(user, "trainer")
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    refused = _end(client, new, user)
    assert refused.status_code == 403
    assert _row(db, new["id"])["state"] == "proposed"
