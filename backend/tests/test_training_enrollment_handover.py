"""Founder items 11a and 11c, and the lead's ruling of 9 Nov 2026: handing a running enrollment over to another program.

Behind ``TRAINING_FEATURES=enrollment_handover`` (with ``programs``). Two sides must agree: the horse's owner (11c)
and the trainer of the program it moves to. The sender's own side counts as agreed. The new enrollment is a proposal
naming the old one until both have agreed, in either order; then it is accepted and the old one ends the day before,
in one transaction. A decline by either side changes nothing.

Real app and MongoDB. A hand-over never starts before the barn's date (lead, 9 Nov 2026, L3), so hand-over dates sit
in 2099 and stay ahead of the real date; the tests about a passed start move ``tp._today`` or ``tp._utc_now``.
"""
from __future__ import annotations

import pytest

from core import training_programs as tp
from tests.test_training_programs import BARN, ROLES, code, db, decide, h, ok, on, person, program, propose  # noqa: F401

REFUSED = "Only the horse's owner or its current trainer can hand over this training."
MINOR = ("A minor can't hand over this training as an owner. Ask your guardian, or ask the barn to correct the age on "
         "file if it's wrong.")
TRAINER_ONLY = "Only the trainer of the program it moves to accepts or declines this hand-over."
OWNER_ONLY = "Only the horse's owner accepts or declines its training program."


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


# A hand-over never starts in the past (lead, 9 Nov 2026, L3), so its dates are far ahead and stay ahead; the tests
# about a start that has passed move tp._today instead of waiting.
def _hand(client, enr, prog, user, rid="tp-ho-main", effective_from="2099-01-01", **extra):
    return client.post(f"/api/training-enrollments/{enr['id']}/handover", headers=h(user), json={
        "request_id": rid, "version": enr["version"], "program_id": prog["id"], "terms_version": prog["terms_version"],
        "effective_from": effective_from, "reason": "Moving to jumping", **extra})


def _trainer(client, enr, user="trainer_2", decision="accept", rid="tp-hd-main", **extra):
    return client.post(f"/api/training-enrollments/{enr['id']}/handover-decision", headers=h(user), json={
        "request_id": rid, "version": enr["version"], "decision": decision, "terms_version": enr["terms_version"], **extra})


def _row(db, enrollment_id):
    return db.training_enrollments.find_one({"id": enrollment_id}, {"_id": 0})


def _running_untouched(db, old):
    row = _row(db, old["id"])
    return row["state"] == "accepted" and row["version"] == old["version"] and row.get("effective_to") is None


def _finished(db, old, new_id, ends="2098-12-31"):
    row = _row(db, old["id"])
    assert row["state"] == "ended" and row["effective_to"] == ends and row["handed_over_to_enrollment_id"] == new_id
    assert row["end_reason"] == "Moving to jumping" and _row(db, new_id)["state"] == "accepted"


# ---------------------------------------------------------------- the switch

def test_switch_off_hides_the_hand_over(client, db, running, monkeypatch):
    old, target = running
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    assert _hand(client, old, target, "owner_tp").status_code == 404
    assert _running_untouched(db, old)


def test_a_hand_over_sent_while_the_switch_was_on_can_still_finish(client, db, running, monkeypatch):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    ok(_trainer(client, new))
    _finished(db, old, new["id"])


# ---------------------------------------------------------------- both sides agree

def test_the_owners_hand_over_waits_for_the_receiving_trainer(client, db, running):
    old, target = running
    made = ok(_hand(client, old, target, "owner_tp"))
    new = made["to"]
    assert new["state"] == "proposed" and new["owner_accepted_at"] and not new["trainer_accepted_at"]
    assert new["handover_from_enrollment_id"] == old["id"] and new["handover_reason"] == "Moving to jumping"
    assert new["trainer_name"] == "trainer_2" and "trainer_user_id" not in new and new["terms"] == target["terms"]
    assert _running_untouched(db, old) and made["from"]["state"] == "accepted"
    assert ok(_hand(client, old, target, "owner_tp"))["to"]["id"] == new["id"]   # an exact replay
    assert db.training_enrollments.count_documents({}) == 2
    done = ok(_trainer(client, new))
    assert done["state"] == "accepted" and done["trainer_accepted_at"]
    _finished(db, old, new["id"])
    stored = _row(db, new["id"])
    assert stored["owner_accepted_by_user_id"] == "owner_tp" and stored["trainer_accepted_by_user_id"] == "trainer_2"
    assert stored["decided_by_user_id"] == "trainer_2" and _row(db, old["id"])["ended_by_user_id"] == "trainer_2"
    assert ok(_trainer(client, new))["version"] == done["version"]   # an exact replay
    actions = [r["action"] for r in db.audit_log.find({"resource_id": old["id"]})]
    assert "training_enrollment.handover_sent" in actions and actions.count("training_enrollment.handed_over") == 1


@pytest.mark.parametrize("first", ["owner", "trainer"])
def test_the_old_trainers_hand_over_needs_the_owner_and_the_receiving_trainer_in_either_order(client, db, running, first):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    assert new["state"] == "proposed" and not new["owner_accepted_at"] and not new["trainer_accepted_at"]
    owner = lambda enr: decide(client, enr, rid="tp-dec-ho")  # noqa: E731
    halfway = ok(owner(new) if first == "owner" else _trainer(client, new))
    assert halfway["state"] == "proposed" and _running_untouched(db, old)
    done = ok(_trainer(client, halfway) if first == "owner" else owner(halfway))
    assert done["state"] == "accepted" and done["owner_accepted_at"] and done["trainer_accepted_at"]
    _finished(db, old, new["id"])
    actions = [r["action"] for r in db.audit_log.find({"resource_id": old["id"]})]
    assert actions.count("training_enrollment.handed_over") == 1


def test_one_side_cannot_accept_twice(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    halfway = ok(_trainer(client, new))
    assert code(_trainer(client, halfway, rid="tp-hd-again")) == "already_accepted"
    owner_side = ok(_hand(client, old, ok(program(client, rid="tp-prog-c", user="trainer_2", name="Hacking")), "owner_tp",
                          rid="tp-ho-c"))["to"]
    assert code(decide(client, owner_side, rid="tp-dec-again")) == "already_accepted"
    assert _running_untouched(db, old)


def test_the_receiving_trainer_sending_it_counts_as_their_agreement(client, db, running):
    old, _ = running
    mine = ok(program(client, rid="tp-prog-mine", name="Second program"))
    new = ok(_hand(client, old, mine, "trainer_tp"))["to"]
    assert new["state"] == "proposed" and new["trainer_accepted_at"] and not new["owner_accepted_at"]
    assert ok(decide(client, new, rid="tp-dec-mine"))["state"] == "accepted"
    _finished(db, old, new["id"])


def test_a_trainer_who_owns_the_horse_moving_it_to_their_own_program_is_done_at_once(client, db, running):
    old, _ = running
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_tp"]}})
    mine = ok(program(client, rid="tp-prog-mine", name="Second program"))
    made = ok(_hand(client, old, mine, "trainer_tp"))
    assert made["to"]["state"] == "accepted" and made["from"]["state"] == "ended"
    _finished(db, old, made["to"]["id"])
    stored = _row(db, made["to"]["id"])
    assert stored["decided_by_user_id"] == "trainer_tp" and stored["owner_accepted_at"] and stored["trainer_accepted_at"]
    assert ok(_hand(client, old, mine, "trainer_tp")) == made   # an exact replay, after the old one has ended
    actions = [r["action"] for r in db.audit_log.find({"resource_id": old["id"]})]
    assert actions.count("training_enrollment.handed_over") == 1


def test_a_trainer_who_owns_the_horse_sends_it_as_its_owner_and_the_receiving_trainer_must_agree(client, db, running):
    old, target = running
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_tp"]}})
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    assert new["state"] == "proposed" and new["owner_accepted_at"] and not new["trainer_accepted_at"]


def test_a_trainer_recorded_as_a_minor_who_co_owns_sends_it_only_as_its_trainer(client, db, running):
    old, target = running
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"minor_status": "minor_13_to_17"}})
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_tp"]}})
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    assert new["state"] == "proposed" and not new["owner_accepted_at"]


@pytest.mark.parametrize("who", ["owner", "trainer"])
def test_a_decline_by_either_side_changes_nothing(client, db, running, who):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    declined = ok(decide(client, new, decision="decline", rid="tp-dec-no") if who == "owner"
                  else _trainer(client, new, decision="decline"))
    assert declined["state"] == "declined" and _running_untouched(db, old)
    assert _row(db, new["id"])["live_key"] == "closed"


# ---------------------------------------------------------------- who

@pytest.mark.parametrize("user", ["manager_tp", "barn_owner_tp", "admin_tp", "trainer_2", "groom_tp", "owner_other"])
def test_only_the_owner_or_the_current_trainer_hands_it_over(client, db, running, user):
    old, target = running
    refused = _hand(client, old, target, user)
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED
    assert db.training_enrollments.count_documents({}) == 1 and _running_untouched(db, old)


def test_another_barn_and_the_trainers_delegate_cannot_hand_it_over(client, db, running):
    old, target = running
    assert _hand(client, old, target, "other_bm").status_code == 404
    db.delegations.insert_one({"id": "del_ho", "barn_id": BARN, "from_user_id": "trainer_tp", "to_user_id": "groom_tp",
                               "status": "active", "capabilities": ["training:write"],
                               "starts_at": "2026-01-01T00:00:00+00:00", "ends_at": "2099-01-01T00:00:00+00:00"})
    refused = _hand(client, old, target, "groom_tp", rid="tp-ho-del")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED
    assert db.training_enrollments.count_documents({}) == 1


def test_a_suspended_trainer_or_owner_is_refused_and_the_owner_isnt_called_a_minor(client, db, running):
    old, target = running
    db.users.update_many({"id": {"$in": ["trainer_tp", "owner_tp"]}}, {"$set": {"role_status": "suspended"}})
    for user in ("trainer_tp", "owner_tp"):
        refused = _hand(client, old, target, user)
        assert refused.status_code == 403 and refused.json()["detail"] == REFUSED
    assert db.training_enrollments.count_documents({}) == 1


def test_a_minor_owners_guardian_hands_over_and_the_minor_cannot(client, db, switch, person):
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
    assert ok(_hand(client, old, target, "parent_tp"))["to"]["owner_accepted_at"]


@pytest.mark.parametrize("user", ["trainer_tp", "manager_tp", "owner_tp", "groom_tp", "admin_tp"])
def test_only_the_receiving_trainer_decides_their_side(client, db, running, user):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    refused = _trainer(client, new, user=user)
    assert refused.status_code == 403 and refused.json()["detail"] == TRAINER_ONLY
    assert _row(db, new["id"])["state"] == "proposed" and not _row(db, new["id"]).get("trainer_accepted_at")


def test_the_trainers_decision_is_only_for_hand_overs_and_only_while_they_are_current(client, db, running):
    old, target = running
    plain = ok(propose(client, target, rid="tp-enr-plain", user="trainer_2", horse="h2"))
    refused = _trainer(client, plain, rid="tp-hd-plain")
    assert refused.status_code == 403 and refused.json()["detail"] == TRAINER_ONLY
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    db.users.update_one({"id": "trainer_2"}, {"$set": {"role_status": "suspended"}})
    assert _trainer(client, new).status_code == 403 and _running_untouched(db, old)


def test_a_closed_owner_account_cannot_accept_a_hand_over(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    db.users.update_one({"id": "owner_tp"}, {"$set": {"account_status": "closed"}})
    refused = decide(client, new, rid="tp-dec-closed")
    assert refused.status_code == 403 and refused.json()["detail"] == OWNER_ONLY
    assert not _row(db, new["id"]).get("owner_accepted_at")


def test_an_owner_record_person_or_an_owner_with_no_age_on_file_accepts_a_hand_over(client, db, running, person):
    old, target = running
    person("record_person", "horse_owner")
    db.owners.insert_one({"id": "rec_tp", "barn_id": BARN, "full_name": "Record family", "user_id": "record_person"})
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "rec_tp"}})
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    assert ok(decide(client, new, rid="tp-dec-rec", user="record_person"))["owner_accepted_at"]
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "owner_tp"}})
    db.users.update_one({"id": "owner_tp"}, {"$set": {"minor_status": None}})   # signup records no age (C26)
    third = ok(program(client, rid="tp-prog-c", user="trainer_2", name="Hacking program"))
    other = ok(_hand(client, old, third, "trainer_tp", rid="tp-ho-noage"))["to"]
    assert ok(decide(client, other, rid="tp-dec-noage"))["owner_accepted_at"]


def test_a_minor_owners_guardian_accepts_a_hand_over_the_trainer_sent_and_the_minor_cannot(client, db, switch, person):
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
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    minor = decide(client, new, rid="tp-dec-kid", user="kid_tp")
    assert minor.status_code == 403 and minor.json()["detail"] == tp.DECIDE_MINOR   # told who can act: the guardian
    assert ok(decide(client, new, rid="tp-dec-parent", user="parent_tp"))["owner_accepted_at"]


@pytest.mark.parametrize("change", ["sold", "closed"])
def test_the_owners_agreement_lapses_if_they_no_longer_own_it_when_the_trainer_accepts(client, db, running, change):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    if change == "sold":
        db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "owner_other"}})
    else:
        db.users.update_one({"id": "owner_tp"}, {"$set": {"account_status": "closed"}})
    waiting = ok(_trainer(client, new))
    assert waiting["state"] == "proposed" and waiting["trainer_accepted_at"] and not waiting["owner_accepted_at"]
    assert _running_untouched(db, old) and _row(db, new["id"])["owner_accepted_by_user_id"] is None
    if change == "sold":   # the new owner agrees, and it finishes
        assert ok(decide(client, waiting, rid="tp-dec-new-owner", user="owner_other"))["state"] == "accepted"
        _finished(db, old, new["id"])


@pytest.mark.parametrize("membership", ["active", "suspended"])
def test_an_owner_here_by_membership_must_still_be_a_member_when_the_trainer_accepts(client, db, running, membership):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    # Since agreeing, their home barn is elsewhere and they reach this barn only by a facility membership.
    db.users.update_one({"id": "owner_tp"}, {"$set": {"barn_id": "barn_tp_other"}})
    db.account_memberships.insert_one({"id": "m_ho", "user_id": "owner_tp", "barn_id": BARN, "account_id": BARN,
                                       "account_type": "facility", "membership_status": "active", "source": "invite",
                                       "role": "horse_owner", "role_status": membership})
    done = ok(_trainer(client, new))
    if membership == "active":
        assert done["state"] == "accepted"
        _finished(db, old, new["id"])
    else:
        assert done["state"] == "proposed" and not done["owner_accepted_at"] and _running_untouched(db, old)


def test_a_side_that_already_agreed_also_closes_a_hand_over_that_can_no_longer_finish(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]   # the owner side agreed by sending
    db.training_enrollments.update_one({"id": old["id"]}, {"$set": {"state": "ended", "effective_to": "2026-11-20"}})
    stale = decide(client, new, rid="tp-dec-closing")
    assert stale.status_code == 409 and code(stale) == "handover_source_ended"
    assert _row(db, new["id"])["state"] == "ended" and _row(db, new["id"])["live_key"] == "closed"


def test_the_receiving_trainers_side_checks_the_body(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    assert _trainer(client, new, decision="maybe").status_code == 422
    assert code(_trainer(client, new, rid="tp-hd-t", terms_version=new["terms_version"] + 1)) == "terms_changed"
    assert code(_trainer(client, new, rid="tp-hd-v", version=new["version"] + 1)) == "changed"
    ok(client.post(f"/api/training-programs/{target['id']}/archive", headers=h("trainer_2"),
                   json={"request_id": "tp-arch", "version": target["version"]}))
    assert code(_trainer(client, new, rid="tp-hd-arch")) == "program_archived"
    assert _running_untouched(db, old)


# ---------------------------------------------------------------- stale hand-overs

def test_finishing_one_hand_over_closes_the_others_and_frees_their_programs(client, db, running):
    old, target = running
    waiting = ok(_hand(client, old, target, "trainer_tp"))["to"]
    third = ok(program(client, rid="tp-prog-c", user="trainer_2", name="Hacking program"))
    other = ok(_hand(client, old, third, "owner_tp", rid="tp-ho-owner"))["to"]
    ok(_trainer(client, other, rid="tp-hd-other"))
    closed = _row(db, waiting["id"])
    assert closed["state"] == "ended" and closed["live_key"] == "closed" and closed["end_reason"] == tp.HANDOVER_STALE
    assert code(decide(client, waiting, rid="tp-dec-stale")) == "not_proposed"
    assert ok(propose(client, target, rid="tp-enr-again", user="trainer_2", effective_from="2027-02-01"))["state"] == "proposed"


def test_ending_the_old_training_closes_its_waiting_hand_overs(client, db, running):
    old, target = running
    waiting = ok(_hand(client, old, target, "trainer_tp"))["to"]
    ok(client.post(f"/api/training-enrollments/{old['id']}/end", headers=h("owner_tp"), json={
        "request_id": "tp-end-old", "version": old["version"], "effective_to": "2026-11-20", "reason": "Season over"}))
    assert _row(db, waiting["id"])["state"] == "ended" and _row(db, waiting["id"])["live_key"] == "closed"
    assert code(_trainer(client, waiting)) == "not_proposed"


@pytest.mark.parametrize("side", ["owner", "trainer"])
def test_a_hand_over_whose_old_training_already_ended_is_refused_and_closed(client, db, running, side):
    old, target = running
    waiting = ok(_hand(client, old, target, "trainer_tp"))["to"]
    # Ended before this change (or between a send's read and its insert), so nothing closed the hand-over yet.
    db.training_enrollments.update_one({"id": old["id"]}, {"$set": {"state": "ended", "effective_to": "2026-11-20"}})
    stale = decide(client, waiting, rid="tp-dec-half") if side == "owner" else _trainer(client, waiting)
    assert stale.status_code == 409 and code(stale) == "handover_source_ended"
    row = _row(db, waiting["id"])
    assert row["state"] == "ended" and row["live_key"] == "closed" and row["end_reason"] == tp.HANDOVER_STALE
    assert not row.get("owner_accepted_at") and not row.get("trainer_accepted_at")
    assert ok(propose(client, target, rid="tp-enr-freed", user="trainer_2", effective_from="2027-02-01"))["state"] == "proposed"


# ---------------------------------------------------------------- dates, terms and the program

@pytest.mark.parametrize("effective_from, ok_", [("2099-01-01", False), ("2099-01-02", True)])
def test_a_hand_over_starts_at_least_a_day_after_the_old_training_began(client, db, switch, effective_from, ok_):
    old = ok(decide(client, ok(propose(client, ok(program(client)), effective_from="2099-01-01"))))
    target = ok(program(client, rid="tp-prog-b", user="trainer_2", name="Jumping program"))
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_2"]}})   # both sides at once
    made = _hand(client, old, target, "trainer_2", effective_from=effective_from)
    assert made.status_code == (200 if ok_ else 422), made.text
    if ok_:
        assert made.json()["from"]["effective_to"] == "2099-01-01"


@pytest.mark.parametrize("effective_from, ok_", [("2100-01-02", False), ("2100-01-01", True)])
def test_a_hand_over_starts_no_later_than_the_day_after_the_old_training_ends(client, db, switch, effective_from, ok_):
    old = ok(decide(client, ok(propose(client, ok(program(client)), effective_to="2099-12-31"))))
    target = ok(program(client, rid="tp-prog-b", user="trainer_2", name="Jumping program"))
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_2"]}})
    made = _hand(client, old, target, "trainer_2", effective_from=effective_from)
    assert made.status_code == (200 if ok_ else 422), made.text
    if ok_:
        assert made.json()["from"]["effective_to"] == "2099-12-31"


def test_a_hand_over_for_a_period_already_over_is_refused(client, db, switch):
    old = ok(decide(client, ok(propose(client, ok(program(client)), effective_from="2020-01-01"))))
    target = ok(program(client, rid="tp-prog-b", user="trainer_2", name="Jumping program"))
    over = _hand(client, old, target, "owner_tp", effective_from="2020-02-01", effective_to="2020-02-10")
    assert over.status_code == 409 and code(over) == "period_over"
    assert _running_untouched(db, old)


@pytest.mark.parametrize("side", ["owner", "trainer"])
def test_neither_side_accepts_once_the_period_is_over(client, db, switch, side):
    old = ok(decide(client, ok(propose(client, ok(program(client)), effective_from="2020-01-01"))))
    target = ok(program(client, rid="tp-prog-b", user="trainer_2", name="Jumping program"))
    new = ok(_hand(client, old, target, "trainer_tp", effective_to="2099-12-31"))["to"]
    # The clock passing the period's end, without waiting for it: the same row, with an end already behind us.
    db.training_enrollments.update_one({"id": new["id"]}, {"$set": {"effective_to": "2020-03-01"}})
    late = decide(client, new, rid="tp-dec-late") if side == "owner" else _trainer(client, new, rid="tp-hd-late")
    assert late.status_code == 409 and code(late) == "period_over"
    assert _running_untouched(db, old)


# ---------------------------------------------------------------- a start that has passed (lead, 9 Nov 2026, L3)

START_PASSED = {"code": "start_passed", "message": "This hand-over's start date has passed. Send it again with a new date."}
# Lead, 9 Nov 2026: a refusal names someone who can act, and the receiving trainer can't send a hand-over.
START_PASSED_RECEIVING = {"code": "start_passed", "message": "This hand-over's start date has passed. Ask the owner or "
                                                             "current trainer to send it again with a new date."}
READS = {"owner": START_PASSED, "trainer": START_PASSED_RECEIVING}


def _passed(monkeypatch, today="2099-01-02"):
    """The barn's date passing the hand-over's start (1 Jan 2099), without waiting for it."""
    async def barn_today(db_, barn_id):
        return today
    monkeypatch.setattr(tp, "_today", barn_today)


def _closed_as_passed(db, enrollment_id):
    row = _row(db, enrollment_id)
    assert row["state"] == "ended" and row["live_key"] == "closed" and row["end_reason"] == tp.HANDOVER_START_PASSED
    assert row["closed_code"] == "start_passed"
    return row


@pytest.mark.parametrize("last", ["owner", "trainer"])
def test_the_second_acceptance_is_refused_once_the_start_has_passed_and_the_old_end_never_moves_back(
        client, db, running, monkeypatch, last):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    halfway = ok(_trainer(client, new) if last == "owner" else decide(client, new, rid="tp-dec-first"))
    _passed(monkeypatch)
    late = decide(client, halfway, rid="tp-dec-late") if last == "owner" else _trainer(client, halfway, rid="tp-hd-late")
    assert late.status_code == 409 and late.json()["detail"] == READS[last]
    assert not _closed_as_passed(db, new["id"]).get(f"{last}_accepted_at")
    assert _running_untouched(db, old)
    # Sent again with a new date: the closed one no longer holds the horse's place in the program.
    again = ok(_hand(client, old, target, "trainer_tp", rid="tp-ho-again", effective_from="2099-02-01"))["to"]
    assert again["state"] == "proposed"


def test_a_hand_over_starting_today_still_finishes(client, db, running, monkeypatch):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    _passed(monkeypatch, today="2099-01-01")
    ok(_trainer(client, new))
    _finished(db, old, new["id"])


@pytest.mark.parametrize("side", ["owner", "trainer"])
def test_a_first_acceptance_after_the_start_has_passed_closes_it(client, db, running, monkeypatch, side):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]   # neither side has agreed yet
    _passed(monkeypatch)
    late = decide(client, new, rid="tp-dec-late") if side == "owner" else _trainer(client, new, rid="tp-hd-late")
    assert late.status_code == 409 and late.json()["detail"] == READS[side]   # each reader is told who can act
    row = _closed_as_passed(db, new["id"])
    assert not row.get("owner_accepted_at") and not row.get("trainer_accepted_at") and _running_untouched(db, old)
    # A retry (the same request after a lost answer) says so again, in the same words: no one decided it.
    again = decide(client, new, rid="tp-dec-late") if side == "owner" else _trainer(client, new, rid="tp-hd-late")
    assert again.status_code == 409 and again.json()["detail"] == READS[side]


def test_a_side_that_already_agreed_also_closes_it_once_the_start_has_passed(client, db, running, monkeypatch):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]   # the owner side agreed by sending
    _passed(monkeypatch)
    assert decide(client, new, rid="tp-dec-again").json()["detail"] == START_PASSED
    _closed_as_passed(db, new["id"])


def test_a_retry_once_the_old_training_has_ended_says_so_rather_than_send_it_again(client, db, running, monkeypatch):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    _passed(monkeypatch)
    assert code(_trainer(client, new, rid="tp-hd-late")) == "start_passed"   # closed for its start
    ok(client.post(f"/api/training-enrollments/{old['id']}/end", headers=h("owner_tp"), json={
        "request_id": "tp-end-old", "version": old["version"], "effective_to": "2098-12-31", "reason": "Season over"}))
    for retry in (decide(client, new, rid="tp-dec-stale"), _trainer(client, new, rid="tp-hd-late")):
        assert retry.status_code == 409 and code(retry) == "handover_source_ended"


def test_a_failed_lookup_of_who_may_send_it_gives_the_words_that_ask_not_a_500(client, db, running, monkeypatch):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    _passed(monkeypatch)

    async def failing(*args, **kwargs):
        raise RuntimeError("store unavailable")
    monkeypatch.setattr(tp, "_handover_sender", failing)
    late = decide(client, new, rid="tp-dec-late")
    assert late.status_code == 409 and late.json()["detail"] == START_PASSED_RECEIVING


@pytest.mark.parametrize("who", ["trainer_moving_it", "receiving_trainer_who_owns_it"])
def test_a_receiving_trainer_who_may_send_it_is_told_to_send_it_again(client, db, running, monkeypatch, who):
    # Words follow who may send it (_handover_sender), not which route they came by: a trainer moving the horse to
    # another of their own programs is its current trainer too, and a receiving trainer may own it.
    old, target = running
    if who == "trainer_moving_it":
        target = ok(program(client, rid="tp-prog-mine", name="Second program"))
        reader = "trainer_tp"
    else:
        db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_2"]}})
        reader = "trainer_2"
    new = ok(_hand(client, old, target, "owner_tp" if who != "trainer_moving_it" else "trainer_tp"))["to"]
    _passed(monkeypatch)
    late = _trainer(client, new, user=reader, rid="tp-hd-late")
    assert late.status_code == 409 and late.json()["detail"] == START_PASSED
    again = _trainer(client, new, user=reader, rid="tp-hd-late")   # and on a retry
    assert again.json()["detail"] == START_PASSED


def test_a_hand_over_cannot_be_sent_to_start_in_the_past(client, db, running, monkeypatch):
    old, target = running
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_2"]}})   # both sides at once
    _passed(monkeypatch)
    late = _hand(client, old, target, "trainer_2")   # from 1 Jan 2099, now yesterday
    assert late.status_code == 422 and late.json()["detail"] == "A hand-over starts today or later, by the barn's date."
    assert _running_untouched(db, old) and db.training_enrollments.count_documents({}) == 1
    today = ok(_hand(client, old, target, "trainer_2", rid="tp-ho-today", effective_from="2099-01-02"))
    assert today["to"]["state"] == "accepted" and today["from"]["effective_to"] == "2099-01-01"


def test_sending_again_closes_the_hand_over_into_that_program_whose_start_has_passed(client, db, running, monkeypatch):
    old, target = running
    waiting = ok(_hand(client, old, target, "owner_tp"))["to"]   # from 1 Jan, never answered
    third = ok(program(client, rid="tp-prog-c", user="trainer_2", name="Hacking program"))
    other_program = ok(_hand(client, old, third, "owner_tp", rid="tp-ho-third"))["to"]   # passed too, another program
    # Another horse's hand-over into the same program, passed too: not the place this one needs.
    db.horses.insert_one({"id": "h3", "barn_id": BARN, "name": "Clover", "owner_id": "owner_tp"})
    other = ok(decide(client, ok(propose(client, ok(client.get("/api/training-programs", headers=h()))["items"][0],
                                         rid="tp-enr-h3", horse="h3")), rid="tp-dec-h3"))
    other_horse = ok(_hand(client, other, target, "owner_tp", rid="tp-ho-h3"))["to"]
    _passed(monkeypatch, today="2099-01-05")
    again = ok(_hand(client, old, target, "owner_tp", rid="tp-ho-again", effective_from="2099-02-01"))["to"]
    _closed_as_passed(db, waiting["id"])
    assert _row(db, other_program["id"])["state"] == "proposed" and _row(db, other_horse["id"])["state"] == "proposed"
    assert _running_untouched(db, old)
    ok(_trainer(client, again, rid="tp-hd-again"))
    _finished(db, old, again["id"], ends="2099-01-31")


@pytest.mark.parametrize("by", ["proposal", "another_training"])
def test_a_hand_over_whose_start_has_passed_holds_no_place_against_anything_else(client, db, running, monkeypatch, by):
    old, target = running
    second = ok(decide(client, ok(propose(client, ok(program(client, rid="tp-prog-2nd", name="Second program")),
                                          rid="tp-enr-2nd")), rid="tp-dec-2nd"))
    waiting = ok(_hand(client, old, target, "owner_tp"))["to"]
    _passed(monkeypatch, today="2099-01-05")
    if by == "proposal":   # the receiving trainer proposes the horse into their program directly
        made = ok(propose(client, target, rid="tp-enr-plain", user="trainer_2", effective_from="2099-02-01"))
    else:                  # the horse's other running training is handed over into the same program
        made = ok(_hand(client, second, target, "owner_tp", rid="tp-ho-2nd", effective_from="2099-02-01"))["to"]
    assert made["state"] == "proposed"
    _closed_as_passed(db, waiting["id"])


@pytest.mark.parametrize("holder", ["starts_today", "plain_proposal"])
def test_what_can_still_finish_keeps_its_place(client, db, running, monkeypatch, holder):
    old, target = running
    if holder == "starts_today":
        held = ok(_hand(client, old, target, "owner_tp", effective_from="2099-03-01"))["to"]
    else:   # not a hand-over, so this rule leaves it alone whatever its start
        held = ok(propose(client, target, rid="tp-enr-plain", user="trainer_2", effective_from="2099-01-01"))
    _passed(monkeypatch, today="2099-03-01")
    assert code(_hand(client, old, target, "owner_tp", rid="tp-ho-again", effective_from="2099-04-01")) == "already_enrolled"
    assert _row(db, held["id"])["state"] == "proposed"


@pytest.mark.parametrize("zone, ok_", [("America/New_York", True), ("Pacific/Kiritimati", False)])
def test_today_is_the_barns_date(client, db, running, monkeypatch, zone, ok_):
    from datetime import datetime, timezone
    old, target = running
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": zone}})
    # Noon UTC on 1 Jan 2099: 07:00 that day in New York, but 02:00 on 2 Jan at Kiritimati (UTC+14), where 1 Jan has passed.
    monkeypatch.setattr(tp, "_utc_now", lambda: datetime(2099, 1, 1, 12, 0, tzinfo=timezone.utc))
    made = _hand(client, old, target, "owner_tp")   # from 1 Jan 2099
    assert made.status_code == (200 if ok_ else 422), made.text


@pytest.mark.parametrize("zone, finishes", [("America/New_York", True), ("Pacific/Kiritimati", False)])
def test_an_acceptance_goes_by_the_barns_date_too(client, db, running, monkeypatch, zone, finishes):
    from datetime import datetime, timezone
    old, target = running
    monkeypatch.setattr(tp, "_utc_now", lambda: datetime(2098, 12, 31, 12, 0, tzinfo=timezone.utc))
    new = ok(_hand(client, old, target, "owner_tp"))["to"]   # from 1 Jan 2099, sent the day before
    db.barns.update_one({"id": BARN}, {"$set": {"timezone": zone}})
    # Noon UTC on 1 Jan: the start day in New York, already 2 Jan at Kiritimati.
    monkeypatch.setattr(tp, "_utc_now", lambda: datetime(2099, 1, 1, 12, 0, tzinfo=timezone.utc))
    done = _trainer(client, new)
    if finishes:
        ok(done)
        _finished(db, old, new["id"])
    else:
        assert code(done) == "start_passed" and _running_untouched(db, old)


def test_an_unreadable_barn_refuses_rather_than_guess_its_date(client, db, running, monkeypatch):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]

    async def failing(db_, barn_id):   # only the read that decides the barn's date fails
        raise RuntimeError("store unavailable")
    monkeypatch.setattr(tp, "_barn_doc", failing)
    refused = _trainer(client, new)
    assert refused.status_code == 503 and code(refused) == "barn_date_unavailable"
    assert _row(db, new["id"])["state"] == "proposed" and _running_untouched(db, old)


def test_an_end_reason_that_reads_like_the_close_isnt_one(client, db, running):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    ok(client.post(f"/api/training-enrollments/{new['id']}/end", headers=h("owner_tp"), json={
        "request_id": "tp-end-new", "version": new["version"], "effective_to": "2099-01-01",
        "reason": tp.HANDOVER_START_PASSED}))
    assert code(_trainer(client, new, rid="tp-hd-ended")) == "not_proposed"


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
    assert _hand(client, old, target, "owner_tp", rid="tp-ho-d", effective_to="2098-12-15").status_code == 422
    assert _hand(client, old, target, "owner_tp", rid="tp-ho-f", effective_from="soon").status_code == 422


def test_the_horse_cannot_join_a_program_it_is_already_in_for_those_dates(client, db, running):
    old, target = running
    # In the target program from 10 Nov 2098, ended at 20 Feb 2099: no longer live, but its dates still cover 1 Jan 2099.
    there = ok(decide(client, ok(propose(client, target, rid="tp-enr-b", user="trainer_2", effective_from="2098-11-10")),
                      rid="tp-dec-b"))
    ok(client.post(f"/api/training-enrollments/{there['id']}/end", headers=h("trainer_2"), json={
        "request_id": "tp-end-b", "version": there["version"], "effective_to": "2099-02-20", "reason": "Paused"}))
    assert code(_hand(client, old, target, "owner_tp")) == "already_enrolled"
    assert ok(_hand(client, old, target, "owner_tp", rid="tp-ho-later", effective_from="2099-02-21"))["to"]["state"] == "proposed"


# ---------------------------------------------------------------- request ids and races

def test_a_request_id_used_for_something_else_is_refused(client, db, running):
    old, target = running
    reused = _hand(client, old, target, "owner_tp", rid="tp-enr")   # the id that proposed the old enrollment
    assert reused.status_code == 409 and code(reused) == "request_id_reused"
    ok(_hand(client, old, target, "trainer_tp", rid="tp-ho-x"))
    assert code(_hand(client, old, target, "trainer_tp", rid="tp-ho-x", effective_from="2099-01-02")) == "request_id_reused"


@pytest.mark.parametrize("same_body", [True, False])
def test_a_concurrent_insert_with_the_same_request_id(client, db, running, monkeypatch, same_body):
    old, target = running
    real = tp._enrollment_indexes
    first = {}

    async def racing(db_):   # another call with this request id lands between the check and the insert
        await real(db_)
        hashed = tp._te()._digest(["handover", old["id"], first["body"]]) if same_body else "other"
        db.training_enrollments.insert_one({"id": "ten_race", "barn_id": BARN, "horse_id": "h1", "program_id": "elsewhere",
                                            "state": "proposed", "live_key": "closed", "version": 1,
                                            "create_request_id": "tp-ho-race", "create_body_hash": hashed})
    monkeypatch.setattr(tp, "_enrollment_indexes", racing)
    first["body"] = {"request_id": "tp-ho-race", "version": old["version"], "program_id": target["id"],
                     "terms_version": target["terms_version"], "effective_from": "2099-01-01", "reason": "Moving to jumping"}
    made = client.post(f"/api/training-enrollments/{old['id']}/handover", headers=h("owner_tp"), json=first["body"])
    if same_body:
        assert ok(made)["to"]["id"] == "ten_race"
    else:
        assert code(made) == "request_id_reused"
    assert db.training_enrollments.count_documents({}) == 2 and _running_untouched(db, old)


def test_a_concurrent_live_enrollment_in_the_target_program_is_refused(client, db, running, monkeypatch):
    old, target = running
    real = tp._enrollment_indexes

    async def racing(db_):
        await real(db_)
        db.training_enrollments.insert_one({"id": "ten_live", "barn_id": BARN, "horse_id": "h1", "program_id": target["id"],
                                            "state": "proposed", "live_key": "live", "version": 1,
                                            "effective_from": "2027-06-01", "create_request_id": "tp-other-live"})
    monkeypatch.setattr(tp, "_enrollment_indexes", racing)
    assert code(_hand(client, old, target, "owner_tp")) == "already_enrolled"


async def _fails(*args, **kwargs):
    raise tp._te()._changed("changed", "The training being handed over changed. Review it again.")


def test_a_hand_over_finished_at_once_is_one_step(client, db, running, monkeypatch):
    old, _ = running
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_tp"]}})
    mine = ok(program(client, rid="tp-prog-mine", name="Second program"))
    monkeypatch.setattr(tp, "_end_handed_over", _fails)
    assert code(_hand(client, old, mine, "trainer_tp")) == "changed"
    assert db.training_enrollments.count_documents({}) == 1   # the new enrollment went with it


@pytest.mark.parametrize("last", ["owner", "trainer"])
def test_the_second_acceptance_is_one_step(client, db, running, monkeypatch, last):
    old, target = running
    new = ok(_hand(client, old, target, "trainer_tp"))["to"]
    halfway = ok(_trainer(client, new) if last == "owner" else decide(client, new, rid="tp-dec-first"))
    monkeypatch.setattr(tp, "_end_handed_over", _fails)
    final = decide(client, halfway, rid="tp-dec-fail") if last == "owner" else _trainer(client, halfway, rid="tp-hd-fail")
    assert code(final) == "changed"
    row = _row(db, new["id"])
    assert row["state"] == "proposed" and row["version"] == halfway["version"] and not row.get(f"{last}_accepted_at")


def test_the_old_training_changing_after_it_was_read_refuses_the_acceptance(client, db, running, monkeypatch):
    old, target = running
    new = ok(_hand(client, old, target, "owner_tp"))["to"]
    real = tp._end_handed_over

    async def raced(db_, source, *args, **kwargs):   # someone else writes the old row between the read and the end
        db.training_enrollments.update_one({"id": source["id"]}, {"$inc": {"version": 1}})
        return await real(db_, source, *args, **kwargs)
    monkeypatch.setattr(tp, "_end_handed_over", raced)
    assert code(_trainer(client, new, rid="tp-hd-race")) == "changed"
    assert _row(db, new["id"])["state"] == "proposed" and _row(db, old["id"])["state"] == "accepted"


def test_the_owner_sees_both_sides_of_the_hand_over(client, db, running):
    old, target = running
    new = ok(_trainer(client, ok(_hand(client, old, target, "owner_tp"))["to"]))
    items = {i["id"]: i for i in ok(client.get("/api/horses/h1/training-enrollments", headers=h("owner_tp")))["items"]}
    assert items[old["id"]]["handed_over_to_enrollment_id"] == new["id"]
    assert items[new["id"]]["handover_from_enrollment_id"] == old["id"]
    assert items[new["id"]]["owner_accepted_at"] and items[new["id"]]["trainer_accepted_at"]
    assert "trainer_accepted_by_user_id" not in items[new["id"]]
