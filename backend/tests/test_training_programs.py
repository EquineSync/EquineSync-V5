"""FF-13-R001: reusable training programs with versioned terms, and owner-accepted horse enrollment.

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_tp"
OTHER_BARN = "barn_tp_other"
ROLES = {"trainer_tp": "trainer", "trainer_2": "trainer", "manager_tp": "barn_manager", "owner_tp": "horse_owner",
         "owner_minor": "horse_owner", "owner_other": "horse_owner", "other_bm": "barn_manager"}
TERMS = {"name": "Five-day flat program", "discipline": "Dressage", "commitment": {"sessions_per_week": 5, "days": ["tue", "mon"]},
         "update_cadence": "weekly", "exception_policy": "A session the trainer cancels is made up within the week."}


def h(user="trainer_tp"):
    barn = OTHER_BARN if user == "other_bm" else BARN
    return {"Authorization": f"Bearer {create_token(user, ROLES[user], barn)}", "Content-Type": "application/json"}


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def code(response):
    return response.json()["detail"]["code"]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "programs")


@pytest.fixture
def db(isolated_app_database, on):
    d = isolated_app_database
    d.barns.insert_many([{"id": BARN, "name": "TP Barn", "status": "active"}, {"id": OTHER_BARN, "name": "Other", "status": "active"}])
    for uid, role in ROLES.items():
        d.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role,
                            "barn_id": OTHER_BARN if uid == "other_bm" else BARN, "email_verified": True,
                            "account_status": "active", "role_status": "active",
                            **({} if uid == "owner_minor" else {"minor_status": "adult"})})
    d.horses.insert_many([{"id": "h1", "barn_id": BARN, "name": "Apple", "owner_id": "owner_tp"},
                          {"id": "h2", "barn_id": BARN, "name": "Berry", "owner_user_ids": ["owner_minor"]}])
    return d


def program(client, rid="tp-prog", user="trainer_tp", **extra):
    return client.post("/api/training-programs", headers=h(user), json={"request_id": rid, **TERMS, **extra})


def propose(client, prog, rid="tp-enr", horse="h1", user="trainer_tp", **extra):
    return client.post("/api/training-enrollments", headers=h(user), json={
        "request_id": rid, "program_id": prog["id"], "horse_id": horse, "terms_version": prog["terms_version"],
        "effective_from": "2026-11-02", **extra})


def decide(client, enr, decision="accept", rid="tp-dec", user="owner_tp", **extra):
    return client.post(f"/api/training-enrollments/{enr['id']}/decision", headers=h(user), json={
        "request_id": rid, "version": enr["version"], "decision": decision, "terms_version": enr["terms_version"], **extra})


def test_a_program_is_written_once_with_versioned_terms(client, db):
    made = ok(program(client))
    assert made["terms_version"] == 1 and made["trainer_user_id"] == "trainer_tp"
    assert made["terms"]["commitment"] == {"sessions_per_week": 5, "days": ["mon", "tue"]}
    assert ok(program(client))["id"] == made["id"]  # exact replay
    assert code(program(client, name="Other")) == "request_id_reused"
    changed = ok(client.put(f"/api/training-programs/{made['id']}/terms", headers=h(), json={
        "request_id": "tp-terms-2", "version": made["version"], **{**TERMS, "update_cadence": "after_each_session"}}))
    assert changed["terms_version"] == 2 and changed["terms"]["update_cadence"] == "after_each_session"
    assert changed["earlier_terms"][0]["terms"]["update_cadence"] == "weekly"
    stale = client.put(f"/api/training-programs/{made['id']}/terms", headers=h(), json={"request_id": "tp-terms-3", "version": made["version"], **TERMS})
    assert stale.status_code == 409


@pytest.mark.parametrize("bad", [{"commitment": {"sessions_per_week": 0}}, {"commitment": {"sessions_per_week": 3, "days": ["mon", "mon"]}},
                                 {"commitment": {"sessions_per_week": 3, "days": ["funday"]}}, {"update_cadence": "hourly"},
                                 {"exception_policy": "  "}, {"name": ""}, {"commitment": {"sessions_per_week": True}}])
def test_program_terms_are_checked(client, db, bad):
    assert program(client, **bad).status_code == 422


def test_who_offers_and_changes_a_program(client, db):
    assert program(client, rid="tp-other-tr", trainer_user_id="trainer_2").status_code == 403
    by_manager = ok(program(client, rid="tp-mgr", user="manager_tp", trainer_user_id="trainer_2"))
    assert by_manager["trainer_user_id"] == "trainer_2"
    assert program(client, rid="tp-mgr-owner", user="manager_tp", trainer_user_id="owner_tp").status_code == 422
    assert client.put(f"/api/training-programs/{by_manager['id']}/terms", headers=h("trainer_tp"),
                      json={"request_id": "tp-not-mine", "version": 1, **{**TERMS, "name": "Mine now"}}).status_code == 403
    assert program(client, rid="tp-owner", user="owner_tp").status_code == 403
    assert client.get("/api/training-programs", headers=h("owner_tp")).status_code == 403


def test_the_owner_accepts_the_exact_frozen_terms(client, db):
    prog = ok(program(client))
    enr = ok(propose(client, prog))
    assert enr["state"] == "proposed" and enr["terms"] == prog["terms"]
    assert decide(client, enr, user="trainer_tp").status_code == 403
    assert decide(client, enr, user="owner_other").status_code == 403
    assert code(decide(client, enr, terms_version=99)) == "terms_changed"
    accepted = ok(decide(client, enr))
    assert accepted["state"] == "accepted" and "decided_by_user_id" not in accepted
    assert ok(decide(client, enr))["state"] == "accepted"  # exact replay
    assert code(decide(client, {**accepted, "id": enr["id"]}, rid="tp-dec-2")) == "not_proposed"


def test_a_non_adult_account_cannot_accept(client, db):
    prog = ok(program(client))
    enr = ok(propose(client, prog, horse="h2"))
    assert decide(client, enr, user="owner_minor").status_code == 403


def test_later_program_changes_never_rewrite_an_accepted_enrollment(client, db):
    prog = ok(program(client))
    enr = ok(propose(client, prog))
    ok(decide(client, enr))
    ok(client.put(f"/api/training-programs/{prog['id']}/terms", headers=h(), json={
        "request_id": "tp-terms-2", "version": prog["version"], **{**TERMS, "commitment": {"sessions_per_week": 2}}}))
    [current] = ok(client.get("/api/horses/h1/training-enrollments", headers=h("owner_tp")))["items"]
    assert current["terms_version"] == 1 and current["terms"]["commitment"]["sessions_per_week"] == 5


def test_a_program_is_chosen_never_duplicated_and_proposals_use_current_terms(client, db):
    prog = ok(program(client))
    ok(propose(client, prog))
    assert code(propose(client, prog, rid="tp-enr-dup")) == "already_enrolled"
    assert ok(propose(client, prog))["state"] == "proposed"  # exact replay
    assert code(propose(client, {**prog, "terms_version": 7}, rid="tp-enr-old")) == "terms_changed"
    ok(client.post(f"/api/training-programs/{prog['id']}/archive", headers=h(), json={"request_id": "tp-arch", "version": 1}))
    assert code(propose(client, prog, rid="tp-enr-arch", horse="h2")) == "program_archived"


def test_ending_keeps_history_and_frees_the_horse_to_enroll_again(client, db):
    prog = ok(program(client))
    enr = ok(propose(client, prog))
    accepted = ok(decide(client, enr))
    end = lambda rid, version, **b: client.post(f"/api/training-enrollments/{enr['id']}/end", headers=h("owner_tp"),
                                                json={"request_id": rid, "version": version, **b})
    assert end("tp-end-0", accepted["version"], effective_to="2026-12-01").status_code == 422  # a reason is required
    assert end("tp-end-1", accepted["version"], effective_to="2026-10-01", reason="Too early").status_code == 422
    ended = ok(end("tp-end-2", accepted["version"], effective_to="2026-12-01", reason="Horse sold"))
    assert ended["state"] == "ended" and ended["end_reason"] == "Horse sold"
    assert code(propose(client, prog, rid="tp-enr-overlap", effective_from="2026-11-20")) == "already_enrolled"
    again = ok(propose(client, prog, rid="tp-enr-2", effective_from="2026-12-02"))
    items = ok(client.get("/api/horses/h1/training-enrollments", headers=h()))["items"]
    assert [i["state"] for i in items] == ["ended", "proposed"] and again["id"] != enr["id"]


def test_enrollment_is_not_ownership(client, db):
    before = db.horses.find_one({"id": "h1"}, {"_id": 0})
    prog = ok(program(client))
    ok(decide(client, ok(propose(client, prog))))
    assert db.horses.find_one({"id": "h1"}, {"_id": 0}) == before
    assert client.get("/api/horses/h1/training-enrollments", headers=h("owner_other")).status_code == 404
    assert client.get("/api/horses/h1/training-enrollments", headers=h("other_bm")).status_code == 404


def test_programs_and_enrollments_are_audited(client, db):
    prog = ok(program(client))
    enr = ok(propose(client, prog))
    ok(decide(client, enr))
    actions = {row["action"] for row in db.audit_log.find({"resource_id": {"$in": [prog["id"], enr["id"]]}})}
    assert {"training_program.created", "training_enrollment.proposed", "training_enrollment.decided"} <= actions


def test_switch_off_hides_programs(client, db, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "events")
    assert program(client).status_code == 404
    assert client.get("/api/horses/h1/training-enrollments", headers=h()).status_code == 404



def test_only_management_or_the_programs_own_trainer_has_program_authority(monkeypatch):
    """A delegate holding training:write (any other role) gets no program authority, never management's."""
    from fastapi import HTTPException
    from core import permissions
    from core import training_programs as tp
    monkeypatch.setattr(permissions, "require_permission", lambda user, perm: None)
    for role in ("groom", "horse_owner", "working_student"):
        with pytest.raises(HTTPException) as refused:
            tp._require_program_actor({"id": "x", "role": role}, {"trainer_user_id": "x"})
        assert refused.value.status_code == 403
    with pytest.raises(HTTPException):
        tp._require_program_actor({"id": "t1", "role": "trainer"}, {"trainer_user_id": "t2"})
    tp._require_program_actor({"id": "t1", "role": "trainer"}, {"trainer_user_id": "t1"})
    tp._require_program_actor({"id": "m", "role": "barn_manager"}, {"trainer_user_id": "t2"})


def test_a_trainer_cannot_use_or_archive_another_trainers_program(client, db):
    theirs = ok(program(client, rid="tp-mgr", user="manager_tp", trainer_user_id="trainer_2"))
    assert propose(client, theirs).status_code == 403
    assert client.post(f"/api/training-programs/{theirs['id']}/archive", headers=h(),
                       json={"request_id": "tp-arch-x", "version": 1}).status_code == 403


def test_management_names_only_a_current_trainer_of_this_barn(client, db):
    db.users.insert_one({"id": "trainer_far", "role": "trainer", "barn_id": OTHER_BARN, "account_status": "active", "role_status": "active"})
    assert program(client, rid="tp-far", user="manager_tp", trainer_user_id="trainer_far").status_code == 422
    prog = ok(program(client, rid="tp-mgr", user="manager_tp", trainer_user_id="trainer_2"))
    db.users.update_one({"id": "trainer_2"}, {"$set": {"account_status": "disabled"}})
    assert code(propose(client, prog, user="manager_tp")) == "trainer_not_current"


def test_another_barn_cannot_propose_with_this_barns_program(client, db):
    prog = ok(program(client))
    assert propose(client, prog, user="other_bm").status_code == 404


def test_a_former_owner_cannot_decide_or_end(client, db):
    prog = ok(program(client))
    enr = ok(propose(client, prog))
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "owner_other"}})
    assert decide(client, enr).status_code == 403
    assert client.post(f"/api/training-enrollments/{enr['id']}/end", headers=h("owner_tp"),
                       json={"request_id": "tp-end-x", "version": 1, "effective_to": "2026-12-01", "reason": "x"}).status_code == 403


def test_who_may_end_and_ending_replays(client, db):
    prog = ok(program(client))
    enr = ok(propose(client, prog))
    body = {"request_id": "tp-end", "version": enr["version"], "effective_to": "2026-12-01", "reason": "Season over"}
    assert client.post(f"/api/training-enrollments/{enr['id']}/end", headers=h("trainer_2"), json=body).status_code == 403
    ended = ok(client.post(f"/api/training-enrollments/{enr['id']}/end", headers=h("manager_tp"), json=body))
    assert ok(client.post(f"/api/training-enrollments/{enr['id']}/end", headers=h("manager_tp"), json=body))["version"] == ended["version"]


def test_a_non_adult_co_owner_cannot_end(client, db):
    prog = ok(program(client))
    enr = ok(propose(client, prog, horse="h2"))
    assert client.post(f"/api/training-enrollments/{enr['id']}/end", headers=h("owner_minor"),
                       json={"request_id": "tp-end-m", "version": 1, "effective_to": "2026-12-01", "reason": "x"}).status_code == 403


def test_declining_frees_the_horse_and_cannot_be_redecided(client, db):
    prog = ok(program(client))
    enr = ok(propose(client, prog))
    declined = ok(decide(client, enr, decision="decline"))
    assert declined["state"] == "declined"
    assert ok(propose(client, prog, rid="tp-enr-after"))["state"] == "proposed"


def test_replays_survive_later_changes(client, db):
    prog = ok(program(client))
    new_terms = {"request_id": "tp-terms-2", "version": prog["version"], **{**TERMS, "update_cadence": "none"}}
    first = ok(client.put(f"/api/training-programs/{prog['id']}/terms", headers=h(), json=new_terms))
    assert ok(client.put(f"/api/training-programs/{prog['id']}/terms", headers=h(), json=new_terms))["terms_version"] == first["terms_version"]
    current = {**prog, "terms_version": first["terms_version"]}
    enr = ok(propose(client, current))
    ok(client.post(f"/api/training-programs/{prog['id']}/archive", headers=h(), json={"request_id": "tp-arch", "version": first["version"]}))
    assert ok(propose(client, current))["id"] == enr["id"]
    assert code(client.put(f"/api/training-programs/{prog['id']}/terms", headers=h(),
                           json={"request_id": "tp-terms-3", "version": first["version"] + 1, **TERMS})) == "program_archived"


def test_no_acceptance_into_an_archived_program_or_a_past_period(client, db):
    prog = ok(program(client))
    enr = ok(propose(client, prog))
    ok(client.post(f"/api/training-programs/{prog['id']}/archive", headers=h(), json={"request_id": "tp-arch", "version": 1}))
    assert code(decide(client, enr)) == "program_archived"
    prog2 = ok(program(client, rid="tp-prog-2", name="Second"))
    past = ok(propose(client, prog2, rid="tp-enr-past", effective_from="2025-01-01", effective_to="2025-02-01"))
    assert code(decide(client, past, rid="tp-dec-past")) == "period_over"


@pytest.mark.parametrize("change", [{"effective_from": "next tuesday"}, {"effective_from": None},
                                    {"effective_to": "2026-10-01"}, {"terms_version": True}])
def test_proposal_dates_and_terms_version_are_checked(client, db, change):
    prog = ok(program(client))
    assert propose(client, prog, **change).status_code == 422


def test_owners_see_the_trainers_name_never_staff_ids(client, db):
    prog = ok(program(client))
    ok(decide(client, ok(propose(client, prog))))
    [item] = ok(client.get("/api/horses/h1/training-enrollments", headers=h("owner_tp")))["items"]
    assert item["trainer_name"] == "trainer_tp" and "trainer_user_id" not in item and "proposed_by_user_id" not in item
    assert "trainer_tp" not in str({k: v for k, v in item.items() if k != "trainer_name"})



def test_a_withdrawn_proposal_blocks_nothing(client, db):
    prog = ok(program(client))
    enr = ok(propose(client, prog))
    ok(client.post(f"/api/training-enrollments/{enr['id']}/end", headers=h(), json={
        "request_id": "tp-withdraw", "version": enr["version"], "effective_to": "2027-06-30", "reason": "Wrong start date"}))
    assert ok(propose(client, prog, rid="tp-enr-fixed", effective_from="2026-11-09"))["state"] == "proposed"


def test_a_trainer_who_owns_the_horse_may_end_its_enrollment_in_another_trainers_program(client, db):
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "trainer_tp"}})
    theirs = ok(program(client, rid="tp-mgr", user="manager_tp", trainer_user_id="trainer_2"))
    enr = ok(propose(client, theirs, user="manager_tp"))
    ended = ok(client.post(f"/api/training-enrollments/{enr['id']}/end", headers=h("trainer_tp"), json={
        "request_id": "tp-end-own", "version": enr["version"], "effective_to": "2026-12-01", "reason": "Moving barns"}))
    assert ended["state"] == "ended"


def test_acceptance_needs_a_current_trainer(client, db):
    prog = ok(program(client))
    enr = ok(propose(client, prog))
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"account_status": "disabled"}})
    assert code(decide(client, enr)) == "trainer_not_current"


def test_a_trainer_lists_only_their_own_programs(client, db):
    ok(program(client))
    ok(program(client, rid="tp-mgr", user="manager_tp", trainer_user_id="trainer_2"))
    assert [p["trainer_user_id"] for p in ok(client.get("/api/training-programs", headers=h()))["items"]] == ["trainer_tp"]
    assert len(ok(client.get("/api/training-programs", headers=h("manager_tp")))["items"]) == 2
