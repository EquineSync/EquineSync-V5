"""Who accepts or declines a training enrollment (lead, 9 Nov 2026, with D1): whoever acts as the horse's owner.

With ``TRAINING_FEATURES=enrollment_handover`` on, any proposal is decided by someone current here who acts as the
horse's owner (``training_programs._owner_agrees``): its named owner, a co-owner, a person on its owner record, or a
minor owner's verified guardian. Known minors are refused and told to ask their guardian (founder C26); a lessee never
decides. With it off, the earlier rule stands: a named owner who is a current adult. One test per relationship.

Real app and MongoDB, on the training-programs fixtures (h1 "Apple" is owner_tp's; trainer_tp's program).
"""
from __future__ import annotations

import pytest

from tests.test_training_programs import BARN, ROLES, code, db, decide, h, ok, on, person, program, propose  # noqa: F401

REFUSED = "Only the horse's owner accepts or declines its training program."
MINOR = ("A minor can't accept or decline training as an owner. Ask your guardian, or ask the barn to correct the age "
         "on file if it's wrong.")


@pytest.fixture
def switch(db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "programs,enrollment_handover")


def _proposed(client, horse="h1", rid="tp-enr-d"):
    return ok(propose(client, ok(program(client)), rid=rid, horse=horse))


def test_the_named_owner_accepts(client, db, switch):
    enr = _proposed(client)
    assert ok(decide(client, enr))["state"] == "accepted"


def test_a_co_owner_accepts(client, db, switch):
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["owner_other"]}})
    enr = _proposed(client)
    assert ok(decide(client, enr, user="owner_other"))["state"] == "accepted"


def test_a_person_on_the_horses_owner_record_declines(client, db, switch, person):
    person("record_person", "horse_owner")
    db.owners.insert_one({"id": "own_rec", "barn_id": BARN, "user_id": "record_person"})
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "own_rec"}})
    enr = _proposed(client)
    assert ok(decide(client, enr, decision="decline", user="record_person"))["state"] == "declined"


def _kid_horse(client, db, person):
    person("kid_tp", "horse_owner", minor_status="minor_13_to_17")
    person("parent_tp", "parent")
    db.student_profiles.insert_one({"id": "stu_kid", "barn_id": BARN, "full_name": "Kid", "birthdate": "2011-05-01",
                                    "minor_status": "minor_13_17", "user_id": "kid_tp", "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/stu_kid/guardian-links", headers=h("manager_tp"),
                         json={"guardian_user_id": "parent_tp", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text
    db.horses.insert_one({"id": "h4", "barn_id": BARN, "name": "Dapple", "owner_id": "kid_tp"})
    return _proposed(client, horse="h4", rid="tp-enr-kid")


def test_a_minor_owners_verified_guardian_accepts_and_the_minor_is_told_to_ask_them(client, db, switch, person):
    enr = _kid_horse(client, db, person)
    minor = decide(client, enr, rid="tp-dec-kid", user="kid_tp")
    assert minor.status_code == 403 and minor.json()["detail"] == MINOR
    assert ok(decide(client, enr, rid="tp-dec-parent", user="parent_tp"))["state"] == "accepted"


def test_a_lessee_is_refused(client, db, switch, person):
    person("tenant_tp", "rider")
    db.horse_access_grants.insert_one({"id": "lease_h1", "barn_id": BARN, "horse_id": "h1", "grant_type": "lessee",
                                       "grantee_user_id": "tenant_tp", "status": "active", "scope": ["read", "request"],
                                       "ends_at": "2099-12-31T00:00:00+00:00"})
    db.horses.update_one({"id": "h1"}, {"$set": {"lessee_user_ids": ["tenant_tp"]}})
    enr = _proposed(client)
    refused = decide(client, enr, user="tenant_tp")
    assert (refused.status_code, refused.json()["detail"]) == (403, REFUSED), refused.text   # a lessee never decides
    assert ok(client.get("/api/horses/h1/training-enrollments", headers=h("owner_tp")))["items"][0]["state"] == "proposed"


def test_an_owner_with_no_age_on_file_accepts(client, db, switch):
    db.users.update_one({"id": "owner_tp"}, {"$unset": {"minor_status": ""}})   # signup records no age (founder C26)
    enr = _proposed(client)
    assert ok(decide(client, enr))["state"] == "accepted"


def test_a_suspended_owner_is_refused_and_not_called_a_minor(client, db, switch):
    db.users.update_one({"id": "owner_tp"}, {"$set": {"role_status": "suspended"}})
    enr = _proposed(client)
    refused = decide(client, enr)
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED, refused.text   # not told it's their age


@pytest.mark.parametrize("who", ["co_owner", "guardian"])
def test_with_the_switch_off_the_earlier_rule_stands(client, db, monkeypatch, person, who):
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    if who == "co_owner":   # named on the horse: the earlier rule's owner fields include co-owners
        db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["owner_other"]}})
        assert ok(decide(client, _proposed(client), user="owner_other"))["state"] == "accepted"
    else:                   # a guardian isn't named on the horse, so the earlier rule refuses them
        enr = _kid_horse(client, db, person)
        refused = decide(client, enr, rid="tp-dec-parent", user="parent_tp")
        assert refused.status_code == 403 and refused.json()["detail"] == REFUSED


# ---------------------------------------------------------------- the list a screen reads (D1)

def _three(can):
    """D1's flags (D2 adds the hand-over ones, tested in test_training_enrollment_handover_screen.py)."""
    return {k: can[k] for k in ("accept", "decline", "end")}


def _listed(client, user, horse="h1"):
    return client.get(f"/api/horses/{horse}/training-enrollments", headers=h(user))


def test_whoever_may_decide_may_see_the_list_and_is_offered_the_decision(client, db, switch, person):
    enr = _kid_horse(client, db, person)
    items = ok(_listed(client, "parent_tp", horse="h4"))["items"]
    assert [i["id"] for i in items] == [enr["id"]] and _three(items[0]["can"]) == {"accept": True, "decline": True, "end": True}
    kid = ok(_listed(client, "kid_tp", horse="h4"))["items"]   # a minor owner reads, and isn't offered what they can't do
    assert _three(kid[0]["can"]) == {"accept": False, "decline": False, "end": False}


def test_the_trainer_is_offered_end_and_not_the_decision(client, db, switch):
    enr = _proposed(client)
    item = ok(_listed(client, "trainer_tp"))["items"][0]
    assert item["id"] == enr["id"] and _three(item["can"]) == {"accept": False, "decline": False, "end": True}
    other = ok(_listed(client, "trainer_2"))["items"][0]   # not this enrollment's trainer
    assert _three(other["can"]) == {"accept": False, "decline": False, "end": False}


def test_a_decided_enrollment_offers_no_decision(client, db, switch):
    enr = ok(decide(client, _proposed(client)))
    item = ok(_listed(client, "owner_tp"))["items"][0]
    assert item["state"] == "accepted" and _three(item["can"]) == {"accept": False, "decline": False, "end": True}
    ok(client.post(f"/api/training-enrollments/{enr['id']}/end", headers=h("owner_tp"), json={
        "request_id": "tp-end-d", "version": enr["version"], "effective_to": "2026-12-31", "reason": "Done"}))
    assert _three(ok(_listed(client, "owner_tp"))["items"][0]["can"]) == {"accept": False, "decline": False, "end": False}


def test_a_lessee_still_cannot_read_the_list(client, db, switch, person):
    person("tenant_tp", "rider")   # an active lease, as the decision test's
    db.horse_access_grants.insert_one({"id": "lease_h1", "barn_id": BARN, "horse_id": "h1", "grant_type": "lessee",
                                       "grantee_user_id": "tenant_tp", "status": "active", "scope": ["read", "request"],
                                       "ends_at": "2099-12-31T00:00:00+00:00"})
    db.horses.update_one({"id": "h1"}, {"$set": {"lessee_user_ids": ["tenant_tp"]}})
    _proposed(client)
    assert _listed(client, "tenant_tp").status_code == 404


def test_an_owner_sent_hand_over_is_offered_to_its_owner_side_to_decline_not_to_accept_again(client, db, switch):
    old = ok(decide(client, _proposed(client)))
    target = ok(program(client, rid="tp-prog-b", user="trainer_2", name="Jumping program"))
    new = ok(client.post(f"/api/training-enrollments/{old['id']}/handover", headers=h("owner_tp"), json={
        "request_id": "tp-ho-d1", "version": old["version"], "program_id": target["id"],
        "terms_version": target["terms_version"], "effective_from": "2099-01-01", "reason": "Moving to jumping"}))["to"]
    item = next(i for i in ok(_listed(client, "owner_tp"))["items"] if i["id"] == new["id"])
    assert _three(item["can"]) == {"accept": False, "decline": True, "end": True}   # the owner side agreed by sending it
    assert code(decide(client, new, rid="tp-dec-again")) == "already_accepted"   # what accepting again would meet


def _handed(client, sender, rid="tp-ho-t"):
    old = ok(decide(client, _proposed(client)))
    target = ok(program(client, rid="tp-prog-b", user="trainer_2", name="Jumping program"))
    return ok(client.post(f"/api/training-enrollments/{old['id']}/handover", headers=h(sender), json={
        "request_id": rid, "version": old["version"], "program_id": target["id"],
        "terms_version": target["terms_version"], "effective_from": "2099-01-01", "reason": "Moving to jumping"}))["to"]


def test_a_trainer_sent_hand_over_is_offered_to_the_owner_side_to_accept(client, db, switch):
    new = _handed(client, "trainer_tp")
    item = next(i for i in ok(_listed(client, "owner_tp"))["items"] if i["id"] == new["id"])
    assert _three(item["can"]) == {"accept": True, "decline": True, "end": True}


def test_accept_is_offered_again_once_the_owner_agreement_it_held_has_lapsed(client, db, switch):
    new = _handed(client, "owner_tp")
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["owner_other"]}})   # co-owner who stays
    db.users.update_one({"id": "owner_tp"}, {"$set": {"account_status": "closed"}})     # the one who agreed leaves
    waiting = ok(client.post(f"/api/training-enrollments/{new['id']}/handover-decision", headers=h("trainer_2"), json={
        "request_id": "tp-hd-lapse", "version": new["version"], "decision": "accept",
        "terms_version": new["terms_version"]}))
    assert waiting["state"] == "proposed" and not waiting["owner_accepted_at"]
    item = next(i for i in ok(_listed(client, "owner_other"))["items"] if i["id"] == new["id"])
    assert _three(item["can"]) == {"accept": True, "decline": True, "end": True}


def test_an_owner_side_reader_sees_the_owner_view_never_staff_fields(client, db, switch, person):
    _kid_horse(client, db, person)
    item = ok(_listed(client, "parent_tp", horse="h4"))["items"][0]
    for staff_field in ("trainer_user_id", "proposed_by_user_id", "decided_by_user_id", "ended_by_user_id",
                        "owner_accepted_by_user_id", "trainer_accepted_by_user_id"):
        assert staff_field not in item
    assert item["trainer_name"]


def test_a_guardian_whose_link_was_revoked_neither_reads_nor_decides(client, db, switch, person):
    enr = _kid_horse(client, db, person)
    link = db.guardian_links.find_one({"student_profile_id": "stu_kid", "guardian_user_id": "parent_tp"})
    revoked = client.post(f"/api/student-profiles/stu_kid/guardian-links/{link['id']}/revoke", headers=h("manager_tp"),
                          json={"reason": "Synthetic recorded revoke"})
    assert revoked.status_code == 200, revoked.text
    assert _listed(client, "parent_tp", horse="h4").status_code == 404
    refused = decide(client, enr, rid="tp-dec-revoked", user="parent_tp")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED


def test_a_suspended_guardian_cannot_read_the_list(client, db, switch, person):
    _kid_horse(client, db, person)
    db.users.update_one({"id": "parent_tp"}, {"$set": {"role_status": "suspended"}})
    assert _listed(client, "parent_tp", horse="h4").status_code == 404


@pytest.mark.parametrize("handover_on", [False, True])
def test_end_is_offered_to_management_by_the_rule_the_switch_chooses(client, db, monkeypatch, handover_on):
    # #1249: with the switch off, management may end an enrollment; with it on, only the owner side or its trainer.
    monkeypatch.setenv("TRAINING_FEATURES", "programs,enrollment_handover" if handover_on else "programs")
    _proposed(client)
    item = ok(_listed(client, "manager_tp"))["items"][0]
    assert _three(item["can"]) == {"accept": False, "decline": False, "end": not handover_on}


def test_with_the_switch_off_only_the_named_owner_reads_as_owner(client, db, monkeypatch, person):
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    _kid_horse(client, db, person)
    assert _listed(client, "parent_tp", horse="h4").status_code == 404
    assert _three(ok(_listed(client, "kid_tp", horse="h4"))["items"][0]["can"]) == {"accept": False, "decline": False, "end": False}
