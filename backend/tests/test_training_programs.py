"""FF-13-R001: reusable training programs with versioned terms, and owner-accepted horse enrollment.

Real app and MongoDB.
"""
from __future__ import annotations

import pytest

from core.auth import create_token

BARN = "barn_tp"
OTHER_BARN = "barn_tp_other"
ROLES = {"trainer_tp": "trainer", "trainer_2": "trainer", "manager_tp": "barn_manager", "owner_tp": "horse_owner", "groom_tp": "groom", "groom_2": "groom",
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
    assert code(propose(client, prog, rid="tp-enr-arch", horse="h2")) == "program_not_active"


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



def _delegate(db, frm="trainer_tp", to="groom_tp", capabilities=("training:write",)):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    db.delegations.insert_one({"id": f"dl_{frm}_{to}", "barn_id": BARN, "from_user_id": frm, "to_user_id": to, "status": "active",
                               "capabilities": list(capabilities), "starts_at": (now - timedelta(days=1)).isoformat(),
                               "ends_at": (now + timedelta(days=6)).isoformat(), "reason": "Away at a show"})


def test_founder_row_19_a_delegate_reads_and_drafts_but_never_commits(client, db):
    """Founder, 27 Oct: a delegate views the trainer's programs and enrollments and prepares drafts;
    publishing terms, proposing an enrollment and ending one stay with the trainer."""
    live = ok(program(client))
    theirs = ok(program(client, rid="tp-mgr", user="manager_tp", trainer_user_id="trainer_2"))
    enr = ok(propose(client, live))
    ok(propose(client, theirs, rid="tp-enr-theirs", user="manager_tp"))  # another trainer's program on the same horse
    _delegate(db)
    listed = ok(client.get("/api/training-programs", headers=h("groom_tp")))["items"]
    assert [p["id"] for p in listed] == [live["id"]]  # only the delegating trainer's programs
    assert [e["id"] for e in ok(client.get("/api/horses/h1/training-enrollments", headers=h("groom_tp")))["items"]] == [enr["id"]]
    draft = ok(program(client, rid="tp-draft", user="groom_tp", name="Delegate's draft"))
    assert draft["status"] == "draft" and draft["trainer_user_id"] == "trainer_tp"
    assert code(propose(client, draft, rid="tp-enr-draft", horse="h2")) == "program_not_active"
    pending = ok(client.put(f"/api/training-programs/{live['id']}/terms", headers=h("groom_tp"), json={
        "request_id": "tp-dterms", "version": live["version"], **{**TERMS, "update_cadence": "none"}}))
    assert pending["terms_version"] == 1 and pending["terms"]["update_cadence"] == "weekly"
    assert pending["draft_terms"]["update_cadence"] == "none" and pending["draft_by_user_id"] == "groom_tp"
    refused = [
        client.post(f"/api/training-programs/{draft['id']}/publish", headers=h("groom_tp"), json={"request_id": "tp-pub-g", "version": 1}),
        client.post(f"/api/training-programs/{live['id']}/draft-terms/decision", headers=h("groom_tp"),
                    json={"request_id": "tp-dd-g", "version": pending["version"], "decision": "apply"}),
        propose(client, live, rid="tp-enr-g", user="groom_tp", horse="h2"),
        client.post(f"/api/training-enrollments/{enr['id']}/end", headers=h("groom_tp"),
                    json={"request_id": "tp-end-g", "version": enr["version"], "effective_to": "2026-12-01", "reason": "x"}),
        client.post(f"/api/training-programs/{live['id']}/archive", headers=h("groom_tp"), json={"request_id": "tp-arc-g", "version": pending["version"]}),
        client.put(f"/api/training-programs/{theirs['id']}/terms", headers=h("groom_tp"), json={"request_id": "tp-other-g", "version": 1, **TERMS}),
    ]
    assert [r.status_code for r in refused] == [403, 403, 403, 403, 403, 403]


def test_the_trainer_publishes_a_draft_and_applies_or_discards_draft_terms(client, db):
    live = ok(program(client))
    _delegate(db)
    draft = ok(program(client, rid="tp-draft", user="groom_tp", name="Delegate's draft"))
    published = ok(client.post(f"/api/training-programs/{draft['id']}/publish", headers=h(), json={"request_id": "tp-pub", "version": 1}))
    assert published["status"] == "active"
    pending = ok(client.put(f"/api/training-programs/{live['id']}/terms", headers=h("groom_tp"), json={
        "request_id": "tp-dterms", "version": live["version"], **{**TERMS, "update_cadence": "none"}}))
    applied = ok(client.post(f"/api/training-programs/{live['id']}/draft-terms/decision", headers=h(),
                             json={"request_id": "tp-dd-pad", "version": pending["version"], "decision": "apply"}))
    assert applied["terms_version"] == 2 and applied["terms"]["update_cadence"] == "none" and applied["draft_terms"] is None
    again = ok(client.put(f"/api/training-programs/{live['id']}/terms", headers=h("groom_tp"), json={
        "request_id": "tp-dterms-2", "version": applied["version"], **{**TERMS, "update_cadence": "weekly"}}))
    discarded = ok(client.post(f"/api/training-programs/{live['id']}/draft-terms/decision", headers=h(),
                               json={"request_id": "tp-dd-2", "version": again["version"], "decision": "discard"}))
    assert discarded["draft_terms"] is None and discarded["terms_version"] == 2


def test_a_delegation_from_a_departed_trainer_or_for_another_capability_grants_nothing(client, db):
    ok(program(client))
    _delegate(db, capabilities=("health:write",))
    assert client.get("/api/training-programs", headers=h("groom_tp")).status_code == 403
    db.delegations.delete_many({})
    _delegate(db)
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"account_status": "disabled"}})
    assert client.get("/api/training-programs", headers=h("groom_tp")).status_code == 403



def test_delegated_trainers_need_the_capability_and_a_current_trainer(client, db):
    """Defence in depth behind the session merge: checked directly, since auth already filters both cases."""
    import asyncio
    from motor.motor_asyncio import AsyncIOMotorClient
    from core import training_programs as tp
    import os
    _delegate(db)

    async def run(user):
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await tp._delegated_trainers(motor[db.name], user)
        finally:
            motor.close()
    groom = {"id": "groom_tp", "role": "groom", "barn_id": BARN}
    assert asyncio.run(run({**groom, "delegated_capabilities": ["training:write"]})) == {"trainer_tp"}
    assert asyncio.run(run({**groom, "delegated_capabilities": ["health:write"]})) == set()
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"account_status": "disabled"}})
    assert asyncio.run(run({**groom, "delegated_capabilities": ["training:write"]})) == set()



def _dd(client, prog, rid, decision, user="trainer_tp"):
    return client.post(f"/api/training-programs/{prog['id']}/draft-terms/decision", headers=h(user),
                       json={"request_id": rid, "version": prog["version"], "decision": decision})


def test_a_draft_written_before_the_trainers_own_edit_is_never_applied(client, db):
    live = ok(program(client))
    _delegate(db)
    pending = ok(client.put(f"/api/training-programs/{live['id']}/terms", headers=h("groom_tp"), json={
        "request_id": "tp-dterms-s", "version": live["version"], **{**TERMS, "update_cadence": "none"}}))
    mine = ok(client.put(f"/api/training-programs/{live['id']}/terms", headers=h(), json={
        "request_id": "tp-own-edit", "version": pending["version"], **{**TERMS, "name": "Renamed by the trainer"}}))
    assert code(_dd(client, mine, "tp-dd-stale", "apply")) == "draft_stale"
    assert ok(_dd(client, mine, "tp-dd-disc", "discard", user="groom_tp"))["draft_terms"] is None  # the delegate may drop their own draft


def test_a_delegates_discard_sent_again_answers_as_it_did_the_first_time(client, db):
    """FF-13-R001 C2: the editor's Check Again resends a write whose answer was lost, under the same request id. A
    delegate's discard clears the draft's author, so the replay must answer before the check that reads it."""
    live = ok(program(client))
    _delegate(db)
    pending = ok(client.put(f"/api/training-programs/{live['id']}/terms", headers=h("groom_tp"), json={
        "request_id": "tp-dterms-r", "version": live["version"], **{**TERMS, "update_cadence": "none"}}))
    first = ok(_dd(client, pending, "tp-dd-again", "discard", user="groom_tp"))
    assert first["draft_terms"] is None and first["draft_by_user_id"] is None
    assert ok(_dd(client, pending, "tp-dd-again", "discard", user="groom_tp")) == first
    assert db.training_programs.find_one({"id": live["id"]})["version"] == first["version"]  # applied once
    # A new request to discard is refused: the draft is gone, so there is no draft of theirs left to drop.
    assert _dd(client, pending, "tp-dd-new", "discard", user="groom_tp").status_code == 403


def test_stale_publish_and_apply_after_archive_are_refused(client, db):
    live = ok(program(client))
    _delegate(db)
    draft = ok(program(client, rid="tp-draft-2", user="groom_tp", name="Draft"))
    edited = ok(client.put(f"/api/training-programs/{draft['id']}/terms", headers=h("groom_tp"), json={
        "request_id": "tp-draft-edit", "version": draft["version"], **{**TERMS, "name": "Draft v2"}}))
    assert edited["terms_version"] == 1 and edited["earlier_terms"] == []  # no history for unpublished terms
    stale = client.post(f"/api/training-programs/{draft['id']}/publish", headers=h(), json={"request_id": "tp-pub-stale", "version": 1})
    assert stale.status_code == 409
    pending = ok(client.put(f"/api/training-programs/{live['id']}/terms", headers=h("groom_tp"), json={
        "request_id": "tp-dterms-a", "version": live["version"], **{**TERMS, "update_cadence": "none"}}))
    archived = ok(client.post(f"/api/training-programs/{live['id']}/archive", headers=h(), json={"request_id": "tp-arc-x", "version": pending["version"]}))
    assert archived["draft_terms"] is None
    assert _dd(client, archived, "tp-dd-arc", "apply").status_code == 409


def test_with_two_delegators_the_draft_must_name_one_of_them(client, db):
    _delegate(db)
    _delegate(db, frm="trainer_2")
    assert program(client, rid="tp-draft-none", user="groom_tp").status_code == 422
    assert program(client, rid="tp-draft-mgr", user="groom_tp", trainer_user_id="manager_tp").status_code == 422
    assert ok(program(client, rid="tp-draft-t2", user="groom_tp", trainer_user_id="trainer_2"))["trainer_user_id"] == "trainer_2"


@pytest.mark.parametrize("change", [{"status": "revoked"}, {"ends_at": "2026-01-01T00:00:00+00:00"}, {"starts_at": "2099-01-01T00:00:00+00:00"}])
def test_an_inactive_delegation_grants_nothing(client, db, change):
    ok(program(client))
    _delegate(db)
    db.delegations.update_one({}, {"$set": change})
    assert client.get("/api/training-programs", headers=h("groom_tp")).status_code == 403


def test_an_owner_who_is_also_a_delegate_still_sees_every_enrollment_on_their_horse(client, db):
    live = ok(program(client))
    theirs = ok(program(client, rid="tp-mgr", user="manager_tp", trainer_user_id="trainer_2"))
    ok(propose(client, live))
    ok(propose(client, theirs, rid="tp-enr-theirs", user="manager_tp"))
    _delegate(db, to="owner_tp")
    assert len(ok(client.get("/api/horses/h1/training-enrollments", headers=h("owner_tp")))["items"]) == 2


def test_a_managers_delegate_keeps_reading_enrollments(client, db):
    live = ok(program(client))
    ok(propose(client, live))
    _delegate(db, frm="manager_tp")
    assert len(ok(client.get("/api/horses/h1/training-enrollments", headers=h("groom_tp")))["items"]) == 1


def test_delegates_are_refused_on_program_work(client, db):
    live = ok(program(client))
    enr = ok(propose(client, live))
    ok(decide(client, enr))
    _delegate(db)
    assert client.post(f"/api/training-enrollments/{enr['id']}/work", headers=h("groom_tp"),
                       json={"request_id": "tp-work-g", "date": "2026-11-02"}).status_code == 403
    assert client.get("/api/training-work/queue?date=2026-11-02", headers=h("groom_tp")).status_code == 403



def test_a_delegate_discards_only_their_own_draft_and_an_archived_program_takes_no_decision(client, db):
    live = ok(program(client))
    _delegate(db)
    _delegate(db, to="groom_2")
    pending = ok(client.put(f"/api/training-programs/{live['id']}/terms", headers=h("groom_tp"), json={
        "request_id": "tp-dterms-o", "version": live["version"], **{**TERMS, "update_cadence": "none"}}))
    assert _dd(client, pending, "tp-dd-other", "discard", user="groom_2").status_code == 403
    db.training_programs.update_one({"id": live["id"]}, {"$set": {"status": "archived"}})  # archived with a draft left on it
    assert code(_dd(client, pending, "tp-dd-arch", "apply")) == "program_archived"


# ---------------------------------------------------------------- founder item 11a: owner or current trainer ends it

REFUSED_11A = "Only the horse's owner or its current trainer can end this training."


@pytest.fixture
def owner_or_trainer(monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "programs,enrollment_handover")


@pytest.fixture
def person(db, monkeypatch):
    def add(uid, role, **extra):
        monkeypatch.setitem(ROLES, uid, role)
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid, "role": role, "barn_id": BARN,
                             "email_verified": True, "account_status": "active", "role_status": "active",
                             "minor_status": "adult", **extra})
    return add


def _end(client, enr, user, rid="tp-end-11a"):
    return client.post(f"/api/training-enrollments/{enr['id']}/end", headers=h(user), json={
        "request_id": rid, "version": enr["version"], "effective_to": "2026-12-01", "reason": "Season over"})


@pytest.fixture
def accepted(client, db, owner_or_trainer, person):
    person("barn_owner_tp", "barn_owner")
    person("admin_tp", "admin")
    return ok(decide(client, ok(propose(client, ok(program(client))))))


@pytest.mark.parametrize("user", ["manager_tp", "barn_owner_tp", "admin_tp", "trainer_2", "groom_tp", "owner_other"])
def test_only_the_owner_or_the_current_trainer_ends_it(client, db, accepted, user):
    refused = _end(client, accepted, user)
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED_11A
    assert db.training_enrollments.find_one({"id": accepted["id"]})["state"] == "accepted"


@pytest.mark.parametrize("user", ["owner_tp", "trainer_tp"])
def test_the_owner_or_the_current_trainer_ends_it(client, db, accepted, user):
    ended = ok(_end(client, accepted, user))
    assert ended["state"] == "ended" and ended["end_reason"] == "Season over"
    assert ok(_end(client, accepted, user))["version"] == ended["version"]   # an exact replay


def test_management_that_owns_the_horse_ends_it_as_its_owner(client, db, accepted):
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "barn_owner_tp"}})
    assert ok(_end(client, accepted, "barn_owner_tp"))["state"] == "ended"


def test_a_trainer_no_longer_current_here_cannot_end_it_and_the_owner_still_can(client, db, accepted):
    # Still signed in, but their trainer role here is suspended: core/barn_members doesn't count them as current.
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"role_status": "suspended"}})
    refused = _end(client, accepted, "trainer_tp")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED_11A
    assert ok(_end(client, accepted, "owner_tp", rid="tp-end-11a-owner"))["state"] == "ended"


def test_an_owner_whose_role_is_suspended_cannot_end_it_and_isnt_called_a_minor(client, db, accepted):
    db.users.update_one({"id": "owner_tp"}, {"$set": {"role_status": "suspended"}})   # still signs in
    refused = _end(client, accepted, "owner_tp")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED_11A
    assert db.training_enrollments.find_one({"id": accepted["id"]})["state"] == "accepted"


def test_a_former_owner_cannot_end_it(client, db, accepted):
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "owner_other"}})
    refused = _end(client, accepted, "owner_tp")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED_11A


def test_an_owner_whose_age_is_not_on_file_ends_it_known_minors_only(client, db, owner_or_trainer):
    enr = ok(propose(client, ok(program(client)), horse="h2"))   # owner_minor: no minor_status on file (founder C26)
    assert ok(_end(client, enr, "owner_minor"))["state"] == "ended"


@pytest.mark.parametrize("role", ["admin", "barn_owner", "barn_manager"])
def test_management_with_no_age_on_file_ends_training_on_a_horse_it_owns(client, db, accepted, person, role):
    # Signup records no age for staff roles (routes/auth.py), and billing's age declaration is for owners and parents.
    person("staff_owner", role, minor_status=None)
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "staff_owner"}})
    assert ok(_end(client, accepted, "staff_owner"))["state"] == "ended"


def test_a_person_on_the_horses_owner_record_ends_it(client, db, owner_or_trainer, person):
    person("record_person", "horse_owner")
    db.owners.insert_one({"id": "rec_tp", "barn_id": BARN, "full_name": "Record family", "user_id": "record_person"})
    db.horses.insert_one({"id": "h3", "barn_id": BARN, "name": "Cobble", "owner_id": "rec_tp"})
    enr = ok(propose(client, ok(program(client)), horse="h3"))
    assert ok(_end(client, enr, "record_person"))["state"] == "ended"


def test_a_minor_owners_guardian_ends_it_and_the_minor_cannot(client, db, owner_or_trainer, person):
    person("kid_tp", "horse_owner", minor_status="minor_13_to_17")
    person("parent_tp", "parent")
    db.student_profiles.insert_one({"id": "stu_kid", "barn_id": BARN, "full_name": "Kid", "birthdate": "2011-05-01",
                                    "minor_status": "minor_13_17", "user_id": "kid_tp", "status": "lesson_ready",
                                    "created_at": "2026-09-01T00:00:00+00:00"})
    linked = client.post("/api/student-profiles/stu_kid/guardian-links", headers=h("manager_tp"),
                         json={"guardian_user_id": "parent_tp", "relationship": "parent", "is_primary": True})
    assert linked.status_code in (200, 201), linked.text
    db.horses.insert_one({"id": "h4", "barn_id": BARN, "name": "Dapple", "owner_id": "kid_tp"})
    enr = ok(propose(client, ok(program(client)), horse="h4"))
    minor = _end(client, enr, "kid_tp", rid="tp-end-kid")
    assert minor.status_code == 403 and minor.json()["detail"] == (
        "A minor can't end this as an owner. Ask your guardian, or ask the barn to correct the age on file if it's wrong.")
    assert ok(_end(client, enr, "parent_tp"))["state"] == "ended"
    db.guardian_links.update_many({"guardian_user_id": "parent_tp"}, {"$set": {"status": "revoked"}})
    again = ok(propose(client, ok(program(client, rid="tp-prog-2")), rid="tp-enr-kid-2", horse="h4", effective_from="2026-12-02"))
    lapsed = _end(client, again, "parent_tp", rid="tp-end-lapsed")
    assert lapsed.status_code == 403 and lapsed.json()["detail"] == REFUSED_11A


def test_a_current_trainer_who_also_co_owns_ends_it_as_its_trainer(client, db, accepted):
    # Recorded as a minor (so as an owner acts_as_owner refuses them); as the current trainer they still end it.
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"minor_status": "minor_13_to_17"}})
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_user_ids": ["trainer_tp"]}})
    assert ok(_end(client, accepted, "trainer_tp"))["state"] == "ended"


def test_a_trainer_who_owns_the_horse_ends_it_in_another_trainers_program(client, db, owner_or_trainer):
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "trainer_tp"}})
    theirs = ok(program(client, rid="tp-mgr", user="manager_tp", trainer_user_id="trainer_2"))
    enr = ok(propose(client, theirs, user="manager_tp"))
    assert ok(_end(client, enr, "trainer_tp"))["state"] == "ended"


def test_a_proposal_is_ended_by_the_same_two(client, db, owner_or_trainer):
    enr = ok(propose(client, ok(program(client))))
    assert _end(client, enr, "manager_tp").status_code == 403
    assert ok(_end(client, enr, "trainer_tp"))["state"] == "ended"


def test_a_manager_who_is_the_programs_trainer_ends_it_and_another_manager_cannot(client, db, owner_or_trainer, person):
    person("manager_2", "barn_manager")
    theirs = ok(program(client, rid="tp-mgr-own", user="manager_tp", trainer_user_id="manager_tp"))
    enr = ok(propose(client, theirs, user="manager_tp"))
    assert _end(client, enr, "manager_2").status_code == 403
    assert ok(_end(client, enr, "manager_tp"))["state"] == "ended"


def test_a_delegate_of_the_trainer_cannot_end_it(client, db, accepted):
    db.users.update_one({"id": "groom_tp"}, {"$set": {"delegated_capabilities": ["training:write"]}})
    db.delegations.insert_one({"id": "dlg_11a", "from_user_id": "trainer_tp", "to_user_id": "groom_tp", "barn_id": BARN,
                               "status": "active", "capabilities": ["training:write"],
                               "starts_at": "2026-01-01T00:00:00+00:00", "ends_at": "2099-01-01T00:00:00+00:00"})
    seen = ok(client.get("/api/training-programs", headers=h("groom_tp")))["items"]
    assert [p["trainer_user_id"] for p in seen] == ["trainer_tp"]          # a delegate: reads the trainer's programs
    refused = _end(client, accepted, "groom_tp")
    assert refused.status_code == 403 and refused.json()["detail"] == REFUSED_11A
