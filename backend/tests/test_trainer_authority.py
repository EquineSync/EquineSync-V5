"""C72 slice a (FACILITY_FEATURES=trainer_authority). Founder, 3 Nov 2026: a trainer may change a horse's turnout if
the owner granted the trainer permission (G1), if the horse is actively enrolled in training with them (G3), or if
the trainer owns the horse (G4); after the contract the owner may let the trainer keep recommending. With the switch
on, past lessons, training logs and the plain horse-record assignment grant nothing (G2 and the assignment wait on
the founder). With it off nothing changes. Real app and MongoDB."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

from core.auth import create_token

BARN = "barn_ta"
ROOT = "/api/trainer-authority"
USERS = {"owner_o": "horse_owner", "trainer_t": "trainer", "trainer_u": "trainer", "mgr_m": "barn_manager",
         "groom_g": "groom", "parent_p": "parent", "buyer_b": "horse_owner"}
TRAINER = {"id": "trainer_t", "role": "trainer", "barn_id": BARN}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_one({"id": BARN, "name": "Authority Barn", "status": "active"})
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(),
                             "role": role, "barn_id": BARN, "email_verified": True, "account_status": "active",
                             "role_status": "active"})
    db.horses.insert_one({"id": "h_ace", "barn_id": BARN, "name": "Ace", "owner_id": "owner_o",
                          "trainer_user_id": "trainer_t"})                               # assigned, but no contract
    db.lessons.insert_one({"id": "l_now", "barn_id": BARN, "trainer_id": "trainer_t", "horse_id": "h_ace",
                           "start_time": datetime.now(timezone.utc).strftime("%Y-%m-%dT15:00:00+00:00"),
                           "status": "scheduled"})                                       # a lesson today
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "trainer_authority")


def _run(db, fn):
    async def run():
        from motor.motor_asyncio import AsyncIOMotorClient
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await fn(motor[db.name])
        finally:
            motor.close()
    return asyncio.run(run())


async def _tack_setups(mdb):
    from core import tack_setups
    return await tack_setups.may_manage_horse(mdb, TRAINER, BARN, "h_ace")


async def _turnout(mdb):
    from core import turnout_plans
    return "h_ace" in ((await turnout_plans.authority(mdb, BARN, TRAINER)) or {}).get("horse_ids", set())


async def _tack_recommendations(mdb):
    from core import tack_recommendations
    try:
        await tack_recommendations._advisor(mdb, TRAINER, "h_ace")
        return True
    except HTTPException as exc:
        if exc.status_code == 403:
            return False
        raise


async def _consumable_recommendations(mdb):
    from core import consumable_recommendations
    try:
        await consumable_recommendations._advisor(mdb, TRAINER, "h_ace")
        return True
    except HTTPException as exc:
        if exc.status_code == 403:
            return False
        raise


ADJUST = {"tack_setups": _tack_setups, "turnout_plans": _turnout}
RECOMMEND = {"tack_recommendations": _tack_recommendations, "consumable_recommendations": _consumable_recommendations}


def grant(client, kind="care_changes", user="owner_o", trainer="trainer_t"):
    return client.post(f"{ROOT}/horses/h_ace/grants", headers=h(user), json={"trainer_user_id": trainer, "kind": kind})


def test_with_the_switch_off_nothing_changes(client, db):
    assert client.get(f"{ROOT}/capabilities", headers=h("owner_o")).json()["enabled"] is False
    assert grant(client).status_code == 404
    assert _run(db, _tack_setups) is True        # today's roster: the assignment and lessons still count
    assert _run(db, _turnout) is True


@pytest.mark.parametrize("caller", sorted(ADJUST))
def test_with_the_switch_on_a_lesson_or_assignment_grants_nothing(client, db, on, caller):
    db.training.insert_one({"id": "t_log", "barn_id": BARN, "trainer_id": "trainer_t", "horse_id": "h_ace",
                            "date": datetime.now(timezone.utc).date().isoformat()})
    assert _run(db, ADJUST[caller]) is False


@pytest.mark.parametrize("caller", sorted(ADJUST))
def test_the_owners_grant_gives_authority_until_it_is_revoked(client, db, on, caller):
    made = grant(client).json()
    assert made["active"] is True and made["kind"] == "care_changes" and _run(db, ADJUST[caller]) is True
    out = client.post(f"{ROOT}/grants/{made['id']}/revoke", headers=h("owner_o"))
    assert out.status_code == 200 and out.json()["active"] is False
    assert _run(db, ADJUST[caller]) is False


def test_only_the_owner_side_grants_and_only_to_a_current_trainer(client, db, on):
    for user in ("trainer_t", "mgr_m", "groom_g"):
        assert grant(client, user=user).status_code == 403
    assert grant(client, trainer="groom_g").status_code == 422
    assert grant(client, kind="anything").status_code == 422
    first, again = grant(client).json(), grant(client).json()
    assert again["replayed"] is True and again["id"] == first["id"]
    assert db.trainer_horse_grants.count_documents({"horse_id": "h_ace", "active": True}) == 1
    assert client.post(f"{ROOT}/grants/{first['id']}/revoke", headers=h("trainer_t")).status_code == 403
    assert db.audit_log.count_documents({"action": "trainer_authority.granted"}) == 1


def test_who_sees_a_horses_grants(client, db, on):
    grant(client)
    grant(client, trainer="trainer_u")
    assert len(client.get(f"{ROOT}/horses/h_ace/grants", headers=h("owner_o")).json()["grants"]) == 2
    assert len(client.get(f"{ROOT}/horses/h_ace/grants", headers=h("mgr_m")).json()["grants"]) == 2
    mine = client.get(f"{ROOT}/horses/h_ace/grants", headers=h("trainer_t")).json()["grants"]
    assert [g["trainer_user_id"] for g in mine] == ["trainer_t"]
    assert client.get(f"{ROOT}/horses/h_ace/grants", headers=h("groom_g")).status_code == 403


@pytest.mark.parametrize("caller", sorted(ADJUST))
def test_an_active_enrollment_gives_authority_and_an_ended_one_does_not(client, db, on, caller):
    today = datetime.now(timezone.utc).date()
    db.training_enrollments.insert_one({"id": "e_old", "create_request_id": "req_e_old", "barn_id": BARN, "horse_id": "h_ace", "trainer_user_id": "trainer_t",
                                        "state": "accepted", "effective_from": (today - timedelta(days=60)).isoformat(),
                                        "effective_to": (today - timedelta(days=1)).isoformat()})
    assert _run(db, ADJUST[caller]) is False
    db.training_enrollments.insert_one({"id": "e_now", "create_request_id": "req_e_now", "barn_id": BARN, "horse_id": "h_ace", "trainer_user_id": "trainer_t",
                                        "state": "accepted", "effective_from": (today - timedelta(days=10)).isoformat(),
                                        "effective_to": None})
    assert _run(db, ADJUST[caller]) is True


def test_an_enrollment_ended_early_counts_until_its_end_date(client, db, on):
    today = datetime.now(timezone.utc).date()
    db.training_enrollments.insert_one({"id": "e_ending", "create_request_id": "req_e_ending", "barn_id": BARN,
                                        "horse_id": "h_ace", "trainer_user_id": "trainer_t", "state": "ended",
                                        "ended_from_state": "accepted", "effective_from": (today - timedelta(days=30)).isoformat(),
                                        "effective_to": (today + timedelta(days=3)).isoformat()})
    assert _run(db, _turnout) is True


def test_a_minors_own_account_cannot_grant_and_their_guardian_can(client, db, on, monkeypatch):
    async def resolve(db_, *, barn_id, user_ids):
        return [{"user_id": "owner_o", "guardian_user_ids": ["parent_p"]}] if "owner_o" in list(user_ids) else []
    monkeypatch.setattr("core.minor_communication.resolve_minor_recipients", resolve)
    assert grant(client).status_code == 403                                           # the minor owner
    from core import care_item_instructions as ci
    real = ci.speaks_for_horse

    async def guardian(db_, user, horse, barn_id):                                   # parent_p: a verified guardian
        return user.get("id") == "parent_p" or await real(db_, user, horse, barn_id)
    monkeypatch.setattr(ci, "speaks_for_horse", guardian)
    made = grant(client, user="parent_p")
    assert made.status_code == 200 and _run(db, _turnout) is True
    assert client.post(f"{ROOT}/grants/{made.json()['id']}/revoke", headers=h("owner_o")).status_code == 403


def test_a_grant_lapses_when_its_granter_no_longer_owns_the_horse(client, db, on):
    grant(client)
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "buyer_b"}})          # sold
    assert _run(db, _turnout) is False
    listed = client.get(f"{ROOT}/horses/h_ace/grants", headers=h("buyer_b")).json()["grants"]
    assert [(g["active"], g["in_force"]) for g in listed] == [(True, False)]               # shown as not counting
    made = grant(client, user="buyer_b")                                               # the new owner grants afresh
    assert made.status_code == 200 and made.json()["replayed"] is False and _run(db, _turnout) is True
    assert db.trainer_horse_grants.count_documents({"horse_id": "h_ace", "active": True}) == 1


def test_the_new_owner_revokes_a_former_owners_grant(client, db, on):
    old = grant(client).json()
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "buyer_b"}})
    out = client.post(f"{ROOT}/grants/{old['id']}/revoke", headers=h("buyer_b"))
    assert out.status_code == 200 and out.json()["active"] is False
    assert client.post(f"{ROOT}/grants/{old['id']}/revoke", headers=h("buyer_b")).json()["replayed"] is True


def test_a_grant_is_revocable_after_the_horse_is_archived_or_moved_and_revoking_twice_is_a_replay(client, db, on):
    first = grant(client).json()
    db.horses.update_one({"id": "h_ace"}, {"$set": {"archived_at": "2026-11-03T00:00:00+00:00"}})
    out = client.post(f"{ROOT}/grants/{first['id']}/revoke", headers=h("owner_o"))
    assert out.status_code == 200 and out.json()["active"] is False
    again = client.post(f"{ROOT}/grants/{first['id']}/revoke", headers=h("owner_o")).json()
    assert again["replayed"] is True
    db.horses.update_one({"id": "h_ace"}, {"$unset": {"archived_at": ""}})
    second = grant(client).json()
    db.horses.update_one({"id": "h_ace"}, {"$set": {"barn_id": "barn_elsewhere"}})  # moved away
    assert client.post(f"{ROOT}/grants/{second['id']}/revoke", headers=h("owner_o")).status_code == 200


@pytest.mark.parametrize("caller", sorted(ADJUST))
def test_a_trainer_who_owns_the_horse_needs_no_grant(client, db, on, caller):
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "trainer_t"}})
    assert _run(db, ADJUST[caller]) is True
    assert grant(client, user="trainer_t").json()["detail"] == "A trainer who owns the horse needs no grant."


@pytest.mark.parametrize("caller", sorted(RECOMMEND))
def test_the_recommend_opt_in_counts_for_recommendations_only(client, db, on, caller):
    assert _run(db, RECOMMEND[caller]) is False                              # no ground yet
    assert grant(client, kind="recommend").status_code == 200
    assert _run(db, RECOMMEND[caller]) is True
    assert _run(db, _tack_setups) is False and _run(db, _turnout) is False


# ---- an account that closes ----

def close(db, uid):
    from core import account_lifecycle

    async def go(mdb):
        await account_lifecycle.anonymize_and_deactivate_user(mdb, db.users.find_one({"id": uid}, {"_id": 0}),
                                                              performed_by={"id": "a1"}, reason="test")
    _run(db, go)


def rows(db):
    return list(db.trainer_horse_grants.find({}, {"_id": 0}))


@pytest.mark.parametrize("who", ["owner_o", "trainer_t"], ids=["granter", "trainer"])
def test_closing_either_account_ends_the_grant_for_good(client, db, on, who):
    grant(client)
    assert _run(db, ADJUST["tack_setups"]) is True
    close(db, who)
    assert [(r["active"], r["lapsed"]) for r in rows(db)] == [(False, "account_ended")]
    db.users.update_one({"id": who}, {"$set": {"account_status": "active"}})
    assert _run(db, ADJUST["tack_setups"]) is False                         # reactivating it brings nothing back


def test_an_ended_grant_frees_the_way_for_a_new_one(client, db, on):
    grant(client)
    close(db, "owner_o")
    db.users.update_one({"id": "owner_o"}, {"$set": {"account_status": "active"}})
    assert grant(client).status_code == 200
    assert sorted(r["active"] for r in rows(db)) == [False, True]


def test_the_sweep_finds_an_account_that_closed_before_and_a_dry_run_changes_nothing(client, db, on):
    from core import account_lifecycle
    grant(client)
    db.users.update_one({"id": "owner_o"}, {"$set": {"account_status": "deleted"}})
    assert _run(db, lambda mdb: account_lifecycle.end_trainer_grants_of_ended_accounts(mdb, apply=False)) \
        == {"ended_accounts": 1, "open_grants": 1, "revoked": 0}
    assert rows(db)[0]["active"] is True
    assert _run(db, lambda mdb: account_lifecycle.end_trainer_grants_of_ended_accounts(mdb))["revoked"] == 1
    assert rows(db)[0]["active"] is False


def test_the_operator_script_reports_a_disabled_accounts_grant_and_ends_it(client, db, on):
    from scripts import reconcile_grant_access
    grant(client)
    db.users.update_one({"id": "trainer_t"}, {"$set": {"disabled": True}})
    lines = []
    dry = _run(db, lambda mdb: reconcile_grant_access.run(mdb, apply=False, out=lines.append))
    assert "open trainer grants of ended accounts: 1 (1 ended account(s))" in lines
    assert dry["trainer"]["open_grants"] == 1 and rows(db)[0]["active"] is True
    applied = _run(db, lambda mdb: reconcile_grant_access.run(mdb, apply=True, reason="test", out=lines.append))
    assert applied["revoked"] == 1 and rows(db)[0]["active"] is False


def test_a_suspension_ends_nothing(client, db, on):
    from core import account_lifecycle
    grant(client)
    db.users.update_one({"id": "owner_o"}, {"$set": {"account_status": "suspended"}})
    assert _run(db, lambda mdb: account_lifecycle.end_trainer_grants_of_ended_accounts(mdb))["open_grants"] == 0
    assert rows(db)[0]["active"] is True


@pytest.mark.parametrize("state", [{"disabled": True}, {"account_status": "disabled"}, {"account_status": "deleted"}],
                         ids=["disabled_flag", "disabled_status", "deleted_status"])
def test_an_ended_granter_stops_counting_at_once_and_their_return_brings_nothing_back(client, db, on, state):
    grant(client)
    assert _run(db, _turnout) is True
    db.users.update_one({"id": "owner_o"}, {"$set": state})                 # no close() and no sweep: only the read sees it
    assert _run(db, _turnout) is False
    assert [(r["active"], r["lapsed"]) for r in rows(db)] == [(False, "account_ended")]
    db.users.update_one({"id": "owner_o"}, {"$set": {"disabled": False, "account_status": "active"}})
    assert _run(db, _turnout) is False


def test_a_granter_with_no_account_record_stops_counting(client, db, on):
    grant(client)
    db.users.delete_one({"id": "owner_o"})
    assert _run(db, _turnout) is False
    assert rows(db)[0]["lapsed"] == "account_ended"


def test_a_suspended_granters_grant_keeps_counting(client, db, on):
    grant(client)
    db.users.update_one({"id": "owner_o"}, {"$set": {"account_status": "suspended"}})
    assert _run(db, _turnout) is True
    listed = client.get(f"{ROOT}/horses/h_ace/grants", headers=h("mgr_m")).json()["grants"]
    assert [(g["active"], g["in_force"], g["lapsed"]) for g in listed] == [(True, True, None)]


def test_the_list_shows_an_ended_granters_grant_as_ended(client, db, on):
    grant(client)
    db.users.update_one({"id": "owner_o"}, {"$set": {"disabled": True}})
    listed = client.get(f"{ROOT}/horses/h_ace/grants", headers=h("mgr_m")).json()["grants"]
    assert [(g["active"], g["in_force"], g["lapsed"]) for g in listed] == [(False, False, "account_ended")]


def test_a_co_owner_grants_afresh_after_an_ended_granter(client, db, on):
    grant(client)
    db.users.update_one({"id": "owner_o"}, {"$set": {"disabled": True}})
    db.horses.update_one({"id": "h_ace"}, {"$set": {"secondary_owner_ids": ["buyer_b"]}})
    made = grant(client, user="buyer_b")
    assert made.status_code == 200 and made.json()["replayed"] is False and _run(db, _turnout) is True
    assert db.trainer_horse_grants.count_documents({"horse_id": "h_ace", "active": True}) == 1


# --- C90: the owner's direct path, health_review ------------------------------------------------

def client_of(client, owner="owner_o"):
    made = client.post(f"{ROOT}/clients", headers=h("trainer_t"), json={"client_user_id": owner}).json()
    return client.post(f"{ROOT}/clients/{made['id']}/accept", headers=h(owner), json={"version": made["version"]}).json()


def end_link(client, link, who="owner_o"):
    assert client.post(f"{ROOT}/clients/{link['id']}/end", headers=h(who), json={"version": link["version"]}).status_code == 200


def reviews(db):
    from core import trainer_authority
    horse = db.horses.find_one({"id": "h_ace"}, {"_id": 0})
    return _run(db, lambda mdb: trainer_authority.may_review_directly(mdb, horse, "trainer_t"))


def review(client, user="owner_o"):
    return grant(client, kind="health_review", user=user)


def given(client, db):
    """Review in force, so a test that then stops it proves the stop and not a grant that never landed."""
    link = client_of(client)
    made = review(client)
    assert made.status_code == 200 and reviews(db) is True
    return link, made.json()


def guarded(db, status="minor_13_to_17"):
    """owner_o is a minor of this age, and parent_p holds a real guardian link to them."""
    db.users.update_one({"id": "owner_o"}, {"$set": {"minor_status": status, "student_profile_id": "s_o"}})
    db.student_profiles.insert_one({"id": "s_o", "barn_id": BARN, "minor_status": status, "user_id": "owner_o"})
    db.guardian_links.insert_one({"id": "gl_o", "barn_id": BARN, "guardian_user_id": "parent_p", "student_profile_id": "s_o",
                                  "status": "active", "authority_scopes": ["CARE"]})


def test_only_a_client_gives_the_trainer_review_and_may_review_reads_it(client, db, on):
    from core import care_document_review
    assert review(client).status_code == 422
    assert reviews(db) is False
    client_of(client)
    made = review(client)
    assert made.status_code == 200 and made.json()["kind_label"] == "May review this horse's health documents"
    assert reviews(db) is True
    horse = db.horses.find_one({"id": "h_ace"}, {"_id": 0})
    assert _run(db, lambda mdb: care_document_review.may_review(mdb, TRAINER, horse)) is True


def test_review_needs_no_barn_owner_grant_and_a_second_trainer_gets_nothing(client, db, on):
    from core import trainer_authority
    given(client, db)
    assert db.horse_health_review_grants.count_documents({}) == 0
    horse = db.horses.find_one({"id": "h_ace"}, {"_id": 0})
    assert _run(db, lambda mdb: trainer_authority.may_review_directly(mdb, horse, "trainer_u")) is False


def test_review_gives_no_authority_over_the_horse(client, db, on):
    from core import trainer_authority
    given(client, db)
    for kinds in ((trainer_authority.CARE_CHANGES,), (trainer_authority.CARE_CHANGES, trainer_authority.RECOMMEND)):
        assert _run(db, lambda mdb: trainer_authority._granted(mdb, BARN, "trainer_t", kinds)) == set()


@pytest.mark.parametrize("who", ["owner_o", "trainer_t"], ids=["client", "trainer"])
def test_ending_the_link_ends_review_and_a_new_link_brings_nothing_back(client, db, on, who):
    link, _ = given(client, db)
    end_link(client, link, who)
    assert reviews(db) is False
    assert [(r["active"], r["lapsed"]) for r in rows(db)] == [(False, "review_no_longer_stands")]  # no hold on a merge
    client_of(client)
    assert reviews(db) is False                                             # the same two people, a different link
    listed = client.get(f"{ROOT}/horses/h_ace/grants", headers=h("owner_o")).json()["grants"]
    assert [(g["active"], g["in_force"]) for g in listed] == [(False, False)]


def test_a_link_ended_by_another_writer_retires_review_at_the_next_read(client, db, on):
    link, _ = given(client, db)
    db.trainer_client_links.update_one({"id": link["id"]}, {"$set": {"state": "ended", "live": False}})
    listed = client.get(f"{ROOT}/horses/h_ace/grants", headers=h("mgr_m")).json()["grants"]
    assert [(g["active"], g["in_force"], g["lapsed"]) for g in listed] == [(False, False, "review_no_longer_stands")]
    assert reviews(db) is False


def test_ending_a_link_finishes_even_if_ending_its_review_fails(client, db, on, monkeypatch):
    from core import trainer_authority

    async def fails(db_, link_id):
        raise RuntimeError("primary stepped down")
    link, _ = given(client, db)
    monkeypatch.setattr(trainer_authority, "end_review_for_link", fails)
    end_link(client, link)                                                  # asserts the 200
    assert db.trainer_client_links.find_one({"id": link["id"]})["state"] == "ended"
    assert db.notifications.count_documents({"event_type": "trainer_client.ended", "user_id": "trainer_t"}) == 1
    assert db.audit_log.count_documents({"action": "trainer_client.ended"}) == 1
    assert rows(db)[0]["active"] is True                                    # missed here
    assert reviews(db) is False
    assert (rows(db)[0]["active"], rows(db)[0]["lapsed"]) == (False, "review_no_longer_stands")  # and caught by the read


def test_giving_review_again_under_a_new_link_counts(client, db, on):
    link, first = given(client, db)
    end_link(client, link)
    client_of(client)
    again = review(client)
    assert again.status_code == 200 and again.json()["replayed"] is False and again.json()["id"] != first["id"]
    assert reviews(db) is True
    old = db.trainer_horse_grants.find_one({"id": first["id"]}, {"_id": 0})
    assert (old["active"], old["lapsed"]) == (False, "review_no_longer_stands")


def test_giving_review_again_after_a_move_counts(client, db, on):
    _, first = given(client, db)
    db.horses.update_one({"id": "h_ace"}, {"$set": {"moved_at": datetime.now(timezone.utc).isoformat()}})
    assert reviews(db) is False
    again = review(client)
    assert again.json()["replayed"] is False and again.json()["id"] != first["id"] and reviews(db) is True


def test_giving_review_twice_under_the_same_link_is_a_replay(client, db, on):
    client_of(client)
    first = review(client).json()
    again = review(client)
    assert again.json()["replayed"] is True and again.json()["id"] == first["id"] and reviews(db) is True


def test_a_co_owner_who_is_not_the_client_cannot_give_review(client, db, on):
    client_of(client)
    db.horses.update_one({"id": "h_ace"}, {"$set": {"secondary_owner_ids": ["buyer_b"]}})
    assert review(client, user="buyer_b").status_code == 422


@pytest.mark.parametrize("stamp", ["moved_at", "ownership_transfer_last_at"])
def test_a_move_or_sale_ends_review_even_once_it_is_undone(client, db, on, stamp):
    given(client, db)
    db.horses.update_one({"id": "h_ace"}, {"$set": {stamp: datetime.now(timezone.utc).isoformat()}})  # back: only the stamp remains
    assert reviews(db) is False


@pytest.mark.parametrize("stamp", ["moved_at", "ownership_transfer_last_at"])
def test_a_move_or_sale_before_the_grant_changes_nothing(client, db, on, stamp):
    db.horses.update_one({"id": "h_ace"}, {"$set": {stamp: datetime.now(timezone.utc).isoformat()}})
    given(client, db)


def test_a_suspended_owners_review_keeps_running(client, db, on):
    given(client, db)
    db.users.update_one({"id": "owner_o"}, {"$set": {"account_status": "suspended"}})
    assert reviews(db) is True
    listed = client.get(f"{ROOT}/horses/h_ace/grants", headers=h("mgr_m")).json()["grants"]
    assert [(g["active"], g["in_force"]) for g in listed] == [(True, True)]


def test_an_ended_owners_review_ends_for_good(client, db, on):
    given(client, db)
    db.users.update_one({"id": "owner_o"}, {"$set": {"disabled": True}})
    assert reviews(db) is False
    db.users.update_one({"id": "owner_o"}, {"$set": {"disabled": False}})
    assert reviews(db) is False
    assert rows(db)[0]["lapsed"] == "account_ended"


def test_a_sold_horse_stops_review_with_its_owner(client, db, on):
    given(client, db)
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "buyer_b"}})
    assert reviews(db) is False


def test_review_is_revoked_like_any_grant(client, db, on):
    _, made = given(client, db)
    assert client.post(f"{ROOT}/grants/{made['id']}/revoke", headers=h("owner_o")).status_code == 200
    assert reviews(db) is False


def test_review_counts_for_nothing_with_the_switch_off(client, db, on, monkeypatch):
    given(client, db)
    monkeypatch.delenv("FACILITY_FEATURES")
    assert reviews(db) is False


def test_a_minors_guardian_gives_review_as_the_trainers_client(client, db, on):
    guarded(db)
    client_of(client, owner="parent_p")
    made = review(client, user="parent_p")
    assert made.status_code == 200 and reviews(db) is True
    db.guardian_links.update_one({"id": "gl_o"}, {"$set": {"status": "suspended"}})
    assert reviews(db) is False                                             # their right to give it stopped


def test_a_known_minor_neither_gives_review_nor_keeps_what_they_gave(client, db, on):
    given(client, db)
    guarded(db)
    assert reviews(db) is False
    assert review(client).status_code == 403


def test_only_the_link_review_was_given_under_counts_even_if_a_new_one_stands(client, db, on, monkeypatch):
    from core import trainer_authority

    async def fails(db_, link_id):
        raise RuntimeError("primary stepped down")
    link, _ = given(client, db)
    monkeypatch.setattr(trainer_authority, "end_review_for_link", fails)
    end_link(client, link)
    client_of(client)                                                       # the same two people, before any read
    assert rows(db)[0]["active"] is True
    assert reviews(db) is False
    assert rows(db)[0]["lapsed"] == "review_no_longer_stands"


def test_a_sale_retires_review_so_it_stops_holding_a_merge(client, db, on):
    given(client, db)
    db.horses.update_one({"id": "h_ace"}, {"$set": {"ownership_transfer_last_at": datetime.now(timezone.utc).isoformat()}})
    assert reviews(db) is False
    assert (rows(db)[0]["active"], rows(db)[0]["lapsed"]) == (False, "review_no_longer_stands")


def test_a_real_sale_retires_review_when_the_list_is_read(client, db, on):
    given(client, db)
    db.horses.update_one({"id": "h_ace"}, {"$set": {"owner_id": "buyer_b",
                                                    "ownership_transfer_last_at": datetime.now(timezone.utc).isoformat()}})
    listed = client.get(f"{ROOT}/horses/h_ace/grants", headers=h("mgr_m")).json()["grants"]
    assert [(g["active"], g["in_force"], g["lapsed"]) for g in listed] == [(False, False, "review_no_longer_stands")]


def test_a_care_grant_on_the_list_is_read_as_before(client, db, on):
    grant(client)
    listed = client.get(f"{ROOT}/horses/h_ace/grants", headers=h("mgr_m")).json()["grants"]
    assert [(g["active"], g["in_force"]) for g in listed] == [(True, True)]


def test_a_guardians_review_stays_on_the_row_while_their_link_is_down(client, db, on):
    guarded(db)
    client_of(client, owner="parent_p")
    assert review(client, user="parent_p").status_code == 200 and reviews(db) is True
    db.guardian_links.update_one({"id": "gl_o"}, {"$set": {"status": "suspended"}})
    assert reviews(db) is False
    assert rows(db)[0]["active"] is True
    db.guardian_links.update_one({"id": "gl_o"}, {"$set": {"status": "active"}})
    assert reviews(db) is True


def test_a_trainer_ended_at_the_barn_loses_review_and_a_re_invite_brings_nothing_back(client, db, on):
    from core import trainer_authority, trainer_clients
    link, _ = given(client, db)
    _run(db, lambda mdb: trainer_authority.end_held_here(mdb, BARN, "trainer_t", "Authority Barn", "run_1"))
    _run(db, lambda mdb: trainer_clients.end_for_trainer_here(mdb, BARN, "trainer_t", "mgr_m", "Authority Barn", "run_1"))
    assert reviews(db) is False
    assert rows(db)[0]["lapsed"] == "trainer_left_barn"
    client_of(client)                                                       # back, and a client again
    assert reviews(db) is False


def test_a_groom_never_reviews_whatever_row_exists(client, db, on):
    from core import care_document_review
    link = client_of(client)
    db.trainer_horse_grants.insert_one({"id": "tag_g", "barn_id": BARN, "horse_id": "h_ace", "trainer_user_id": "groom_g",
                                        "kind": "health_review", "active": True, "granted_by_user_id": "owner_o",
                                        "granted_at": datetime.now(timezone.utc).isoformat(), "client_link_id": link["id"]})
    groom = {"id": "groom_g", "role": "groom", "barn_id": BARN}
    horse = db.horses.find_one({"id": "h_ace"}, {"_id": 0})
    assert _run(db, lambda mdb: care_document_review.may_review(mdb, groom, horse)) is False
