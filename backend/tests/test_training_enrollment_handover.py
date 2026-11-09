"""Founder items 11a and 11c: handing a running enrollment over to another program.

Behind ``TRAINING_FEATURES=enrollment_handover`` (with ``programs``). Sent by the horse's owner side, the new
enrollment is accepted at once and the old one ends the day before, in one transaction. Sent by the enrollment's
trainer, the new one is a proposal; the old one runs on until the owner accepts (then it ends the day before, in the
same step) or declines (nothing changes).

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core import training_programs as tp
from tests.test_training_programs import BARN, ROLES, code, db, decide, h, ok, on, person, program, propose  # noqa: F401

REFUSED = "Only the horse's owner or its current trainer can hand over this training."
MINOR = ("A minor can't hand over this training as an owner. Ask your guardian, or ask the barn to correct the age on "
         "file if it's wrong.")


@pytest.fixture
def switch(db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "programs,enrollment_handover")


@pytest.fixture
def running(client, db, switch, person):
    """trainer_tp's program runs on h1 from 2 Nov, accepted by owner_tp; trainer_2 has a published program too."""
    person("barn_owner_tp", "barn_owner")
    person("admin_tp", "admin")
    old = ok(decide(client, ok(propose(client, ok(program(client))))))
    target = ok(program(client, rid="tp-prog-b", user="trainer_2", name="Jumping program"))
    return old, target


def _hand(client, enr, prog, user, rid="tp-ho-main", effective_from="2026-12-01", **extra):
    return client.post(f"/api/training-enrollments/{enr['id']}/handover", headers=h(user), json={
        "request_id": rid, "version": enr["version"], "program_id": prog["id"], "terms_version": prog["terms_version"],
        "effective_from": effective_from, "reason": "Moving to jumping", **extra})


def _row(db, enrollment_id):
    return db.training_enrollments.find_one({"id": enrollment_id}, {"_id": 0})


def test_switch_off_hides_the_hand_over(client, db, running, monkeypatch):
    old, target = running
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    assert _hand(client, old, target, "owner_tp").status_code == 404
    assert _row(db, old["id"])["state"] == "accepted"


def test_the_owner_hands_over_and_it_is_accepted_at_once(client, db, running):
    old, target = running
    made = ok(_hand(client, old, target, "owner_tp"))
    new, ended = made["to"], made["from"]
    assert new["state"] == "accepted" and new["program_id"] == target["id"] and new["effective_from"] == "2026-12-01"
    assert new["handover_from_enrollment_id"] == old["id"] and new["handover_reason"] == "Moving to jumping"
    assert new["trainer_name"] == "trainer_2" and "trainer_user_id" not in new and new["terms"] == target["terms"]
    assert ended["state"] == "ended" and ended["effective_to"] == "2026-11-30" and ended["end_reason"] == "Moving to jumping"
    assert ended["handed_over_to_enrollment_id"] == new["id"]
    stored = _row(db, new["id"])
    assert stored["trainer_user_id"] == "trainer_2" and stored["decided_by_user_id"] == "owner_tp" and stored["decided_at"]
    assert _row(db, old["id"])["ended_by_user_id"] == "owner_tp"
    again = ok(_hand(client, old, target, "owner_tp"))   # an exact replay, after the old one has ended
    assert again == made and db.training_enrollments.count_documents({}) == 2
    actions = {r["action"] for r in db.audit_log.find({"resource_id": old["id"]})}
    assert "training_enrollment.handed_over" in actions


def test_the_trainer_proposes_a_hand_over_and_the_old_training_runs_on_until_the_owner_decides(client, db, running):
    old, target = running
    proposal = ok(_hand(client, old, target, "trainer_tp"))["to"]
    assert proposal["state"] == "proposed" and proposal["handover_from_enrollment_id"] == old["id"]
    assert _row(db, old["id"])["state"] == "accepted" and _row(db, old["id"])["version"] == old["version"]
    accepted = ok(decide(client, proposal, rid="tp-dec-ho"))
    assert accepted["state"] == "accepted"
    ended = _row(db, old["id"])
    assert ended["state"] == "ended" and ended["effective_to"] == "2026-11-30" and ended["handed_over_to_enrollment_id"] == proposal["id"]
    assert ended["end_reason"] == "Moving to jumping" and ended["ended_by_user_id"] == "owner_tp"
    assert ok(decide(client, proposal, rid="tp-dec-ho"))["version"] == accepted["version"]   # an exact replay


def test_declining_a_trainers_hand_over_changes_nothing(client, db, running):
    old, target = running
    proposal = ok(_hand(client, old, target, "trainer_tp"))["to"]
    assert ok(decide(client, proposal, decision="decline", rid="tp-dec-no"))["state"] == "declined"
    assert _row(db, old["id"]) == {**_row(db, old["id"]), "state": "accepted", "version": old["version"]}


def test_accepting_a_hand_over_sent_while_the_switch_was_on_still_ends_the_old_training(client, db, running, monkeypatch):
    old, target = running
    proposal = ok(_hand(client, old, target, "trainer_tp"))["to"]
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    ok(decide(client, proposal, rid="tp-dec-off"))
    assert _row(db, old["id"])["state"] == "ended" and _row(db, old["id"])["effective_to"] == "2026-11-30"


def test_a_hand_over_whose_training_already_ended_cannot_be_accepted(client, db, running):
    old, target = running
    proposal = ok(_hand(client, old, target, "trainer_tp"))["to"]
    third = ok(program(client, rid="tp-prog-c", user="trainer_2", name="Hacking program"))
    ok(_hand(client, old, third, "owner_tp", rid="tp-ho-owner"))   # the owner hands it elsewhere first
    stale = decide(client, proposal, rid="tp-dec-stale")
    assert stale.status_code == 409 and code(stale) == "handover_source_ended"
    assert _row(db, proposal["id"])["state"] == "proposed"


@pytest.mark.parametrize("user", ["manager_tp", "barn_owner_tp", "admin_tp", "trainer_2", "groom_tp", "owner_other"])
def test_only_the_owner_or_the_current_trainer_hands_it_over(client, db, running, user):
    old, target = running
    refused = _hand(client, old, target, user)
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED
    assert db.training_enrollments.count_documents({}) == 1 and _row(db, old["id"])["state"] == "accepted"


def test_a_suspended_trainer_or_owner_is_refused_and_the_owner_isnt_called_a_minor(client, db, running):
    old, target = running
    db.users.update_many({"id": {"$in": ["trainer_tp", "owner_tp"]}}, {"$set": {"role_status": "suspended"}})
    for user in ("trainer_tp", "owner_tp"):
        refused = _hand(client, old, target, user)
        assert refused.status_code == 403 and refused.json()["detail"] == REFUSED
    assert db.training_enrollments.count_documents({}) == 1


def test_a_minor_owners_guardian_hands_over_at_once_and_the_minor_cannot(client, db, switch, person):
    person("kid_tp", "horse_owner", minor_status="minor_13_to_17")
    person("parent_tp", "parent")
    db.student_profiles.insert_one({"id": "stu_kid", "barn_id": BARN, "full_name": "Kid", "birthdate": "2011-05-01",
                                    "minor_status": "minor_13_17", "user_id": "kid_tp", "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/stu_kid/guardian-links", headers=h("manager_tp"),
                         json={"guardian_user_id": "parent_tp", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text
    db.horses.insert_one({"id": "h4", "barn_id": BARN, "name": "Dapple", "owner_id": "kid_tp"})
    old = ok(propose(client, ok(program(client)), horse="h4"))
    db.training_enrollments.update_one({"id": old["id"]}, {"$set": {"state": "accepted"}})   # as a guardian's acceptance would
    target = ok(program(client, rid="tp-prog-b", user="trainer_2", name="Jumping program"))
    minor = _hand(client, old, target, "kid_tp", rid="tp-ho-kid")
    assert minor.status_code == 403 and minor.json()["detail"] == MINOR
    assert ok(_hand(client, old, target, "parent_tp"))["to"]["state"] == "accepted"


def test_a_trainer_who_owns_the_horse_hands_over_as_its_owner(client, db, running):
    old, target = running
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_tp"]}})
    assert ok(_hand(client, old, target, "trainer_tp"))["to"]["state"] == "accepted"


def test_a_trainer_recorded_as_a_minor_who_co_owns_only_proposes(client, db, running):
    old, target = running
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"minor_status": "minor_13_to_17"}})
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_tp"]}})
    assert ok(_hand(client, old, target, "trainer_tp"))["to"]["state"] == "proposed"


def test_the_trainer_may_hand_over_to_another_of_their_own_programs(client, db, running):
    old, _ = running
    mine = ok(program(client, rid="tp-prog-mine", name="Second program"))
    assert ok(_hand(client, old, mine, "trainer_tp"))["to"]["trainer_user_id"] == "trainer_tp"


@pytest.mark.parametrize("effective_from, ok_", [("2026-11-02", False), ("2026-11-03", True)])
def test_a_hand_over_starts_at_least_a_day_after_the_old_training_began(client, db, running, effective_from, ok_):
    old, target = running
    made = _hand(client, old, target, "owner_tp", effective_from=effective_from)
    assert made.status_code == (200 if ok_ else 422), made.text
    if ok_:
        assert made.json()["from"]["effective_to"] == "2026-11-02"


@pytest.mark.parametrize("effective_from, ok_", [("2027-01-02", False), ("2027-01-01", True)])
def test_a_hand_over_starts_no_later_than_the_day_after_the_old_training_ends(client, db, switch, effective_from, ok_):
    old = ok(decide(client, ok(propose(client, ok(program(client)), effective_to="2026-12-31"))))
    target = ok(program(client, rid="tp-prog-b", user="trainer_2", name="Jumping program"))
    made = _hand(client, old, target, "owner_tp", effective_from=effective_from)
    assert made.status_code == (200 if ok_ else 422), made.text
    if ok_:
        assert made.json()["from"]["effective_to"] == "2026-12-31"


def test_only_running_training_is_handed_over(client, db, switch):
    prog = ok(program(client))
    target = ok(program(client, rid="tp-prog-b", user="trainer_2", name="Jumping program"))
    proposed = ok(propose(client, prog))
    assert code(_hand(client, proposed, target, "trainer_tp")) == "not_running"
    ended = ok(client.post(f"/api/training-enrollments/{proposed['id']}/end", headers=h("trainer_tp"), json={
        "request_id": "tp-end-p", "version": proposed["version"], "effective_to": "2026-11-30", "reason": "Withdrawn"}))
    assert code(_hand(client, ended, target, "trainer_tp", rid="tp-ho-2")) == "not_running"


def test_the_target_program_is_another_published_program_with_a_current_trainer(client, db, running):
    old, target = running
    same = ok(client.get("/api/training-programs", headers=h()))["items"][0]
    assert _hand(client, old, same, "owner_tp", rid="tp-ho-same").status_code == 422
    ok(client.post(f"/api/training-programs/{target['id']}/archive", headers=h("trainer_2"),
                   json={"request_id": "tp-arch", "version": target["version"]}))
    assert code(_hand(client, old, target, "owner_tp", rid="tp-ho-arch")) == "program_not_active"
    fresh = ok(program(client, rid="tp-prog-d", user="trainer_2", name="Driving program"))
    db.users.update_one({"id": "trainer_2"}, {"$set": {"role_status": "suspended"}})
    assert code(_hand(client, old, fresh, "owner_tp", rid="tp-ho-gone")) == "trainer_not_current"
    assert db.training_enrollments.count_documents({}) == 1


def test_stale_terms_or_a_stale_version_are_refused(client, db, running):
    old, target = running
    assert code(_hand(client, old, target, "owner_tp", rid="tp-ho-t", terms_version=target["terms_version"] + 1)) == "terms_changed"
    assert code(_hand(client, old, target, "owner_tp", rid="tp-ho-v", version=old["version"] - 1)) == "changed"
    assert db.training_enrollments.count_documents({}) == 1


def test_the_body_is_checked(client, db, running):
    old, target = running
    assert _hand(client, old, target, "owner_tp", rid="tp-ho-r", reason="").status_code == 422
    assert _hand(client, old, target, "owner_tp", rid="tp-ho-d", effective_to="2026-11-15").status_code == 422
    assert _hand(client, old, target, "owner_tp", rid="tp-ho-f", effective_from="soon").status_code == 422


def test_the_horse_cannot_join_a_program_it_is_already_in_for_those_dates(client, db, running):
    old, target = running
    # Ran in the target program from 10 Nov and ended 20 Dec: no longer live, but its dates still cover 1 Dec.
    there = ok(decide(client, ok(propose(client, target, rid="tp-enr-b", user="trainer_2", effective_from="2026-11-10")),
                      rid="tp-dec-b"))
    ok(client.post(f"/api/training-enrollments/{there['id']}/end", headers=h("trainer_2"), json={
        "request_id": "tp-end-b", "version": there["version"], "effective_to": "2026-12-20", "reason": "Paused"}))
    assert code(_hand(client, old, target, "owner_tp")) == "already_enrolled"
    assert ok(_hand(client, old, target, "owner_tp", rid="tp-ho-later", effective_from="2026-12-21"))["to"]["state"] == "accepted"


def test_a_request_id_used_for_something_else_is_refused(client, db, running):
    old, target = running
    reused = _hand(client, old, target, "owner_tp", rid="tp-enr")   # the id that proposed the old enrollment
    assert reused.status_code == 409 and code(reused) == "request_id_reused"
    ok(_hand(client, old, target, "trainer_tp", rid="tp-ho-x"))
    changed = _hand(client, old, target, "trainer_tp", rid="tp-ho-x", effective_from="2026-12-02")
    assert code(changed) == "request_id_reused"


def test_the_owners_hand_over_is_one_step(client, db, running, monkeypatch):
    old, target = running

    async def fails(*args, **kwargs):
        raise tp._te()._changed("changed", "The training being handed over changed. Review it again.")
    monkeypatch.setattr(tp, "_end_handed_over", fails)
    assert code(_hand(client, old, target, "owner_tp")) == "changed"
    assert db.training_enrollments.count_documents({}) == 1   # the new enrollment went with it


def test_accepting_a_trainers_hand_over_is_one_step(client, db, running, monkeypatch):
    old, target = running
    proposal = ok(_hand(client, old, target, "trainer_tp"))["to"]

    async def fails(*args, **kwargs):
        raise tp._te()._changed("changed", "The training being handed over changed. Review it again.")
    monkeypatch.setattr(tp, "_end_handed_over", fails)
    assert code(decide(client, proposal, rid="tp-dec-fail")) == "changed"
    assert _row(db, proposal["id"])["state"] == "proposed" and _row(db, proposal["id"])["version"] == proposal["version"]


def test_the_old_training_changing_after_it_was_read_refuses_the_acceptance(client, db, running, monkeypatch):
    old, target = running
    proposal = ok(_hand(client, old, target, "trainer_tp"))["to"]
    real = tp._end_handed_over

    async def raced(db_, source, *args, **kwargs):   # someone else writes the old row between the read and the end
        db.training_enrollments.update_one({"id": source["id"]}, {"$inc": {"version": 1}})
        return await real(db_, source, *args, **kwargs)
    monkeypatch.setattr(tp, "_end_handed_over", raced)
    assert code(decide(client, proposal, rid="tp-dec-race")) == "changed"
    assert _row(db, proposal["id"])["state"] == "proposed" and _row(db, old["id"])["state"] == "accepted"


def test_the_owner_sees_both_sides_of_the_hand_over(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    items = {i["id"]: i for i in ok(client.get("/api/horses/h1/training-enrollments", headers=h("owner_tp")))["items"]}
    assert items[old["id"]]["handed_over_to_enrollment_id"] == new["id"]
    assert items[new["id"]]["handover_from_enrollment_id"] == old["id"]
