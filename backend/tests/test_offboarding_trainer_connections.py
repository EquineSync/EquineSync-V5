"""FF-22-R008 with C72. Ending a trainer's staff membership here ends what they hold here, on the row, so a re-invite brings
nothing back: the horse grants owners gave them (founder, Facilities session, 4 Nov 2026: "Yes, add it", an exception to
Identity leaving owner horse grants alone), their client links and their community help program. It runs only once the end
has landed. What they gave as an owner stays, and training enrollments are listed for management and never ended (Training,
4 Nov). Separately, someone who isn't a current trainer here has no horses here, however they stopped being one, and an
account closing ends its client links. Real app and MongoDB."""
from __future__ import annotations

import asyncio
import os

import pytest
from training_fixtures import with_request_id

from core.auth import create_token

BARN = "barn_otc"
ROOT = "/api/staff-offboarding"
USERS = {"mgr_m": "barn_manager", "owner_b": "barn_owner", "trainer_t": "trainer", "trainer_u": "trainer", "groom_g": "groom",
         "owner_o": "horse_owner", "owner_q": "horse_owner"}


def h(user):
    return {"Authorization": f"Bearer {create_token(user, USERS[user], BARN)}", "Content-Type": "application/json"}


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def db(isolated_app_database):
    db = isolated_app_database
    db.barns.insert_many([{"id": BARN, "name": "Willow Barn", "status": "active", "owner_user_id": "owner_b", "created_by": "owner_b"},
                          {"id": "barn_else", "name": "Other Barn", "status": "active"}])
    for uid, role in USERS.items():
        db.users.insert_one({"id": uid, "email": f"{uid}@example.test", "full_name": uid.replace("_", " ").title(), "role": role,
                             "barn_id": "barn_else" if uid == "owner_q" else BARN, "email_verified": True,
                             "account_status": "active", "role_status": "active"})
    db.account_memberships.insert_one({"id": "am_q", "user_id": "owner_q", "barn_id": BARN, "account_id": BARN, "role": "horse_owner",
                                       "account_type": "facility", "membership_status": "active", "role_status": "active", "source": "invite"})
    db.horses.insert_many([{"id": "h_ace", "barn_id": BARN, "name": "Ace", "owner_id": "owner_o"},
                           {"id": "h_bo", "barn_id": BARN, "name": "Bo", "owner_id": "owner_q"},
                           {"id": "h_cy", "barn_id": BARN, "name": "Cy", "owner_id": "groom_g"}])
    return db


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("FACILITY_FEATURES", "offboarding,trainer_authority")
    monkeypatch.setenv("IDENTITY_FEATURES", "barn_staff_end")


def grant(db, horse="h_ace", by="owner_o", trainer="trainer_t", kind="care_changes", gid=None):
    db.trainer_horse_grants.insert_one({"id": gid or f"tag_{horse}_{trainer}_{kind}", "barn_id": BARN, "horse_id": horse,
                                        "trainer_user_id": trainer, "trainer_name": trainer.replace("_", " ").title(), "kind": kind,
                                        "active": True, "granted_at": "2026-10-01T00:00:00+00:00", "granted_by_user_id": by,
                                        "revoked_at": None, "revoked_by_user_id": None})


def link(db, lid, client="owner_o", state="active", trainer="trainer_t"):
    db.trainer_client_links.insert_one({"id": lid, "barn_id": BARN, "trainer_user_id": trainer, "trainer_name": "Trainer T",
                                        "client_user_id": client, "client_name": client.replace("_", " ").title(), "state": state,
                                        "live": state in ("invited", "active"), "version": 1, "invited_at": "2026-10-01T00:00:00+00:00",
                                        "answered_at": None, "ended_at": None, "ended_by_user_id": None})


def program(db, trainer="trainer_t", pid="tp_1"):
    db.training_programs.insert_one(with_request_id({"id": pid, "barn_id": BARN, "trainer_user_id": trainer,
                                                     "terms": {"name": "Spring Jumpers"}}))


def enrollment(db, eid, state="accepted", trainer="trainer_t", effective_to=None, horse="h_ace", pid="tp_1"):
    db.training_enrollments.insert_one(with_request_id({
        "id": eid, "barn_id": BARN, "program_id": pid, "horse_id": horse, "state": state,
        "effective_from": "2026-01-01", "effective_to": effective_to, **({"trainer_user_id": trainer} if trainer else {})}))


def preview(client, who="trainer_t"):
    return ok(client.post(f"{ROOT}/preview", headers=h("mgr_m"), json={"staff_user_id": who}))


def send(client, version, who="trainer_t", rid="otc-run-1", **extra):
    return client.post(f"{ROOT}/apply", headers=h("mgr_m"), json={"staff_user_id": who, "reason": "Left the barn", "request_id": rid,
                                                                  "preview_version": version, **extra})


def offboard(client, who="trainer_t", rid="otc-run-1"):
    result = ok(send(client, preview(client, who)["preview_version"], who, rid))
    assert result["outcome"] == "ended"
    return result


def run(fn):
    async def go():
        from motor.motor_asyncio import AsyncIOMotorClient
        motor = AsyncIOMotorClient(os.environ["MONGO_URL"])
        try:
            return await fn(motor)
        finally:
            motor.close()
    return asyncio.run(go())


def roster(db, trainer="trainer_t"):
    from core import community_help
    return run(lambda m: community_help.trainer_roster_horse_ids(m[db.name], BARN, trainer))


def is_enrolled(db, trainer="trainer_t", horse="h_ace"):
    from core import trainer_authority
    return run(lambda m: trainer_authority.is_enrolled(m[db.name], BARN, trainer, horse))


def test_the_preview_lists_what_they_hold_and_what_stays_open(client, db, on):
    grant(db)
    link(db, "tcl_1")
    link(db, "tcl_old", client="owner_q", state="ended")
    program(db)
    enrollment(db, "ten_on")
    enrollment(db, "ten_prop", state="proposed", horse="h_bo")
    enrollment(db, "ten_done", state="ended")
    enrollment(db, "ten_past", effective_to="2026-02-01", horse="h_cy")
    body = preview(client)
    held = {(i["kind"], i["id"]): (i["on_suspend"], i["on_account_end"]) for i in body["access"]["received"]}
    assert held == {("trainer_horse_grant", "tag_h_ace_trainer_t_care_changes"): ("unusable", "ends"),
                    ("trainer_client_link", "tcl_1"): ("unusable", "ends")}
    assert [(e["id"], e["state"], e["program_name"], e["horse_name"]) for e in sorted(body["enrollments"], key=lambda e: e["id"])] == [
        ("ten_on", "accepted", "Spring Jumpers", "Ace"), ("ten_prop", "proposed", "Spring Jumpers", "Bo")]
    assert body["counts"]["received"] == 2


def test_an_enrollment_without_its_own_trainer_is_read_from_the_program(client, db, on):
    program(db)
    enrollment(db, "ten_old", trainer=None)
    assert [e["id"] for e in preview(client)["enrollments"]] == ["ten_old"]
    assert preview(client, "trainer_u")["enrollments"] == []


def test_a_new_enrollment_means_the_preview_must_be_read_again(client, db, on):
    program(db)
    version = preview(client)["preview_version"]
    enrollment(db, "ten_new", state="proposed")
    refused = send(client, version)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "preview_changed"


def test_ending_a_trainer_ends_what_they_hold_and_tells_each_owner_once(client, db, on):
    grant(db)
    grant(db, kind="recommend")                                                     # two kinds, one horse: one notice
    grant(db, horse="h_bo", by="owner_q")
    grant(db, trainer="trainer_u", gid="tag_other")                                 # another trainer's: not touched
    link(db, "tcl_active")
    link(db, "tcl_invited", client="owner_q", state="invited")
    db.community_help_settings.insert_one({"id": "chs_1", "barn_id": BARN, "scope": "trainer", "trainer_user_id": "trainer_t",
                                           "enabled": True, "history": []})
    result = offboard(client)
    assert result["trainer_connections_ended"] == {"grants": 3, "links": 2, "programs": 1}
    ended = db.trainer_horse_grants.find_one({"horse_id": "h_ace", "kind": "recommend"})
    assert (ended["active"], ended["lapsed"], ended["revoked_by_user_id"]) == (False, "trainer_left_barn", None) and ended["revoked_at"]
    assert db.trainer_horse_grants.find_one({"id": "tag_other"})["active"] is True
    active = db.trainer_client_links.find_one({"id": "tcl_active"})
    assert (active["state"], active["live"], active["version"], active["ended_by_user_id"], active["ended_reason"]) == (
        "ended", False, 2, "mgr_m", "trainer_left_barn")
    invited = db.trainer_client_links.find_one({"id": "tcl_invited"})
    assert (invited["state"], invited["live"]) == ("withdrawn", False)
    settings = db.community_help_settings.find_one({"id": "chs_1"})
    assert settings["enabled"] is False and settings["history"][-1]["by_user_id"] == "mgr_m"
    told = list(db.notifications.find({"user_id": "owner_o", "event_type": "trainer_grant.ended_trainer_left"}))
    assert len(told) == 1
    assert "Willow Barn" in told[0]["title"] and "Ace" in told[0]["summary"] and "give it again" in told[0]["summary"]
    assert told[0]["barn_id"] == BARN and not told[0].get("link")                   # no screen shows a grant yet
    client_told = db.notifications.find_one({"user_id": "owner_o", "event_type": "trainer_client.ended_trainer_left"})
    assert "connection has ended" in client_told["summary"] and client_told["link"] == "/trainer-connections"
    invited_told = db.notifications.find_one({"user_id": "owner_q", "event_type": "trainer_client.ended_trainer_left"})
    assert "invitation has been withdrawn" in invited_told["summary"]
    assert db.audit_log.count_documents({"action": "staff_offboarding.trainer_connections_ended"}) == 1


def test_a_second_barn_owners_notice_names_the_barn_once(client, db, on):
    grant(db, horse="h_bo", by="owner_q")
    offboard(client)
    told = db.notifications.find_one({"user_id": "owner_q", "event_type": "trainer_grant.ended_trainer_left"})
    assert told["title"].count("Willow Barn") == 1 and told["barn_id"] == BARN


def test_a_re_invited_trainer_gets_nothing_back(client, db, on):
    grant(db)
    link(db, "tcl_1")
    assert roster(db) == {"h_ace"}
    offboard(client)
    db.users.update_one({"id": "trainer_t"}, {"$set": {"barn_id": BARN, "workspace": "barn"}})           # invited back: a trainer here again
    assert roster(db) == set()


def test_what_a_staff_member_gave_as_an_owner_stays(client, db, on):
    grant(db, horse="h_cy", by="groom_g", trainer="trainer_u", gid="tag_given")
    result = offboard(client, "groom_g")
    assert result["trainer_connections_ended"] == {"grants": 0, "links": 0, "programs": 0}
    assert db.trainer_horse_grants.find_one({"id": "tag_given"})["active"] is True
    assert db.notifications.count_documents({"event_type": "trainer_grant.ended_trainer_left"}) == 0


def test_enrollments_are_listed_as_left_and_never_ended(client, db, on):
    program(db)
    enrollment(db, "ten_on")
    result = offboard(client)
    left = [i for i in result["left"] if i["kind"] == "training_enrollment"]
    assert [(i["id"], i["how"]) for i in left] == [("ten_on", "This stays in place. Ending their access doesn't end it.")]
    assert db.training_enrollments.find_one({"id": "ten_on"})["state"] == "accepted"


def test_with_owner_or_trainer_ending_on_the_owner_is_named_as_who_ends_it(client, db, on, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "programs,enrollment_handover")   # founder item 11a, 8 Nov 2026
    program(db)
    enrollment(db, "ten_on")
    assert preview(client)["enrollments_note"] == ("These stay in place. Ending their access doesn't end them. "
                                                   "Once they've left, only each horse's owner or a minor owner's guardian "
                                                   "may end theirs.")
    left = [i for i in offboard(client)["left"] if i["kind"] == "training_enrollment"]
    assert [(i["id"], i["how"]) for i in left] == [
        ("ten_on", "This stays in place. Ending their access doesn't end it. "
                   "Once they've left, only the horse's owner or a minor owner's guardian may end it.")]
    assert db.training_enrollments.find_one({"id": "ten_on"})["state"] == "accepted"


def test_with_the_switch_off_the_preview_keeps_its_words(client, db, on):
    program(db)
    enrollment(db, "ten_on")
    assert preview(client)["enrollments_note"] == "These stay in place. Ending their access doesn't end them."


def test_if_the_end_fails_every_owners_grant_stands(client, db, on, monkeypatch):
    grant(db)
    link(db, "tcl_1")

    async def refused(*args, **kwargs):
        raise ValueError("Not this time")
    monkeypatch.setattr("core.barn_staff_end.end_barn_staff_membership", refused)
    result = ok(send(client, preview(client)["preview_version"]))
    assert result["outcome"] == "work_moved_not_ended" and result["trainer_connections_ended"] == {}
    assert db.trainer_horse_grants.find_one({"horse_id": "h_ace"})["active"] is True
    assert db.trainer_client_links.find_one({"id": "tcl_1"})["state"] == "active"
    assert db.notifications.count_documents({"event_type": {"$regex": "ended_trainer_left$"}}) == 0


def test_if_ending_connections_keeps_failing_the_outcome_says_so_and_the_same_run_finishes(client, db, on, monkeypatch):
    from core import trainer_authority
    grant(db)
    version = preview(client)["preview_version"]
    real = trainer_authority.end_held_here

    async def stops(*args, **kwargs):
        raise RuntimeError("stopped here")
    monkeypatch.setattr(trainer_authority, "end_held_here", stops)
    stuck = ok(send(client, version))
    assert stuck["outcome"] == "connections_open" and stuck["trainer_connections_ended"] == {}
    assert db.trainer_horse_grants.find_one({"horse_id": "h_ace"})["active"] is True
    assert db.users.find_one({"id": "trainer_t"})["barn_id"] != BARN                # the end landed
    assert db.staff_offboarding_runs.find_one({"staff_user_id": "trainer_t"})["state"] == "running"
    assert ok(send(client, version))["outcome"] == "connections_open"               # still failing: still said
    monkeypatch.setattr(trainer_authority, "end_held_here", real)
    again = ok(send(client, version))
    assert again["outcome"] == "ended_previously" and again["trainer_connections_ended"]["grants"] == 1
    assert db.trainer_horse_grants.find_one({"horse_id": "h_ace"})["active"] is False
    assert db.staff_offboarding_runs.find_one({"staff_user_id": "trainer_t"})["state"] == "completed"
    assert db.notifications.count_documents({"user_id": "owner_o", "event_type": "trainer_grant.ended_trainer_left"}) == 1


def test_after_a_reload_management_can_still_finish_and_nothing_reported_is_lost(client, db, on, monkeypatch):
    from core import trainer_authority
    grant(db)
    program(db)
    enrollment(db, "ten_on")
    version = preview(client)["preview_version"]
    real = trainer_authority.end_held_here

    async def stops(*args, **kwargs):
        raise RuntimeError("stopped here")
    monkeypatch.setattr(trainer_authority, "end_held_here", stops)
    assert ok(send(client, version))["outcome"] == "connections_open"
    assert db.audit_log.find_one({"action": "staff_offboarding.applied", "metadata.outcome": "connections_open"})["outcome"] == "partial"
    page = ok(client.get(f"{ROOT}/people", headers=h("mgr_m")))                     # a reload: no request id in hand
    assert "trainer_t" not in [p["id"] for p in page["people"]]
    assert [(u["id"], u["request_id"]) for u in page["unfinished"]] == [("trainer_t", "otc-run-1")]
    monkeypatch.setattr(trainer_authority, "end_held_here", real)
    done = ok(client.post(f"{ROOT}/finish", headers=h("mgr_m"), json={"request_id": "otc-run-1"}))
    assert done["outcome"] == "ended_previously" and done["trainer_connections_ended"]["grants"] == 1
    assert [i["id"] for i in done["left"]] == ["ten_on"]                            # what the run reported is kept
    assert db.trainer_horse_grants.find_one({"horse_id": "h_ace"})["active"] is False
    assert ok(client.get(f"{ROOT}/people", headers=h("mgr_m")))["unfinished"] == []
    assert db.audit_log.find_one({"action": "staff_offboarding.applied", "metadata.outcome": "ended_previously"})
    assert ok(send(client, version))["replayed"] is True
    assert client.post(f"{ROOT}/finish", headers=h("mgr_m"), json={"request_id": "otc-run-1"}).status_code == 404


def stuck(client, db, monkeypatch):
    """A run left open after the end landed; returns how to let it finish."""
    from core import trainer_authority
    grant(db)
    real = trainer_authority.end_held_here

    async def stops(*args, **kwargs):
        raise RuntimeError("stopped here")
    monkeypatch.setattr(trainer_authority, "end_held_here", stops)
    assert ok(send(client, preview(client)["preview_version"]))["outcome"] == "connections_open"
    monkeypatch.setattr(trainer_authority, "end_held_here", real)


def finish(client, rid="otc-run-1", headers=None):
    return client.post(f"{ROOT}/finish", headers=headers or h("mgr_m"), json={"request_id": rid})


def listed(client):
    return [u["id"] for u in ok(client.get(f"{ROOT}/people", headers=h("mgr_m")))["unfinished"]]


def test_finish_refuses_what_isnt_an_open_run_here(client, db, on, monkeypatch):
    assert finish(client, "no-such-run").status_code == 404
    assert finish(client, {"$ne": None}).status_code == 404
    assert finish(client, headers=h("groom_g")).status_code == 403                  # no staff:read
    stuck(client, db, monkeypatch)
    db.users.insert_one({"id": "mgr_x", "email": "mgr_x@example.test", "full_name": "Mgr X", "role": "barn_manager", "barn_id": "barn_else",
                         "email_verified": True, "account_status": "active", "role_status": "active"})
    other = {"Authorization": f"Bearer {create_token('mgr_x', 'barn_manager', 'barn_else')}", "Content-Type": "application/json"}
    assert finish(client, headers=other).status_code == 404                         # another barn's run
    assert db.trainer_horse_grants.find_one({"horse_id": "h_ace"})["active"] is True
    assert ok(finish(client))["outcome"] == "ended_previously"
    assert finish(client).status_code == 404                                        # done: nothing left to finish


def test_someone_back_on_staff_is_not_finished_off(client, db, on, monkeypatch):
    stuck(client, db, monkeypatch)
    db.users.update_one({"id": "trainer_t"}, {"$set": {"barn_id": BARN, "workspace": "barn"}})
    assert listed(client) == [] and finish(client).status_code == 404
    assert db.trainer_horse_grants.find_one({"horse_id": "h_ace"})["active"] is True


def test_a_run_that_died_with_nothing_saved_is_still_offered(client, db, on, monkeypatch):
    stuck(client, db, monkeypatch)
    db.staff_offboarding_runs.update_one({"staff_user_id": "trainer_t"}, {"$unset": {"result": 1}})
    assert listed(client) == ["trainer_t"]
    assert ok(finish(client))["trainer_connections_ended"]["grants"] == 1
    assert db.audit_log.find_one({"action": "staff_offboarding.applied", "metadata.outcome": "ended_previously"})


def test_a_failed_finish_is_saved_on_the_run(client, db, on, monkeypatch):
    from core import trainer_authority
    stuck(client, db, monkeypatch)
    db.staff_offboarding_runs.update_one({"staff_user_id": "trainer_t"}, {"$unset": {"result": 1}})

    async def stops(*args, **kwargs):
        raise RuntimeError("stopped here")
    monkeypatch.setattr(trainer_authority, "end_held_here", stops)
    assert ok(finish(client))["outcome"] == "connections_open"
    assert db.staff_offboarding_runs.find_one({"staff_user_id": "trainer_t"})["result"]["outcome"] == "connections_open"


def test_finish_completes_identitys_end_before_it_closes_the_run(client, db, on, monkeypatch):
    from core import barn_staff_end
    grant(db)
    db.barn_privilege_grants.insert_one({"id": "bg1", "barn_id": BARN, "kind": "invoice_draft_preparation", "grantee_user_id": "trainer_t",
                                         "grantor_user_id": "mgr_m", "status": "active"})
    version = preview(client)["preview_version"]
    real = barn_staff_end._finish

    async def stops(*args, **kwargs):
        raise RuntimeError("stopped here")
    monkeypatch.setattr(barn_staff_end, "_finish", stops)
    assert ok(send(client, version))["outcome"] == "work_moved_not_ended"           # the home move landed, the end didn't
    assert db.users.find_one({"id": "trainer_t"})["barn_id"] != BARN
    monkeypatch.setattr(barn_staff_end, "_finish", real)
    assert listed(client) == ["trainer_t"]
    assert ok(finish(client))["outcome"] == "ended"
    assert db.barn_privilege_grants.find_one({"id": "bg1"})["status"] != "active"   # Identity's end finished
    assert db.trainer_horse_grants.find_one({"horse_id": "h_ace"})["active"] is False
    assert db.staff_offboarding_runs.find_one({"staff_user_id": "trainer_t"})["state"] == "completed"


@pytest.mark.parametrize("staff_row", [False, True])
def test_someone_with_no_trainer_connections_left_part_way_is_still_offered(client, db, on, monkeypatch, staff_row):
    from core import barn_staff_end
    db.barn_privilege_grants.insert_one({"id": "bg2", "barn_id": BARN, "kind": "invoice_draft_preparation", "grantee_user_id": "groom_g",
                                         "grantor_user_id": "mgr_m", "status": "active"})
    if staff_row:
        db.account_memberships.insert_one({"id": "am_g", "user_id": "groom_g", "barn_id": BARN, "account_id": BARN, "role": "groom",
                                           "account_type": "facility", "membership_status": "active", "role_status": "active",
                                           "source": "invite"})
    real = barn_staff_end._finish

    async def stops(*args, **kwargs):
        raise RuntimeError("stopped here")
    monkeypatch.setattr(barn_staff_end, "_finish", stops)
    version = preview(client, "groom_g")["preview_version"]
    assert ok(send(client, version, "groom_g"))["outcome"] == "work_moved_not_ended"
    monkeypatch.setattr(barn_staff_end, "_finish", real)
    assert listed(client) == ["groom_g"]
    picker = [p["id"] for p in ok(client.get(f"{ROOT}/people", headers=h("mgr_m")))["people"]]
    assert ("groom_g" in picker) is staff_row                                       # without a row, this list is the only way back
    assert ok(finish(client))["outcome"] == "ended"
    assert db.barn_privilege_grants.find_one({"id": "bg2"})["status"] != "active"
    if staff_row:
        assert db.account_memberships.find_one({"id": "am_g"})["membership_status"] == "ended"
    assert listed(client) == []


def test_an_old_open_run_with_nothing_left_is_not_offered(client, db, on):
    offboard(client)
    db.staff_offboarding_runs.insert_one({"_id": f"{BARN}:old", "barn_id": BARN, "request_id": "old", "staff_user_id": "trainer_t", "state": "running"})
    assert listed(client) == [] and finish(client, "old").status_code == 404


def test_with_the_end_switched_off_nothing_is_offered_or_finished(client, db, on, monkeypatch):
    stuck(client, db, monkeypatch)
    monkeypatch.setenv("IDENTITY_FEATURES", "")
    assert listed(client) == []
    refused = finish(client)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "identity_switch_off"
    assert db.trainer_horse_grants.find_one({"horse_id": "h_ace"})["active"] is True


def test_counts_hold_across_attempts_when_a_later_step_failed(client, db, on, monkeypatch):
    from core import trainer_clients
    grant(db)
    link(db, "tcl_1")
    version = preview(client)["preview_version"]
    real = trainer_clients.end_for_trainer_here

    async def stops(*args, **kwargs):
        raise RuntimeError("stopped here")
    monkeypatch.setattr(trainer_clients, "end_for_trainer_here", stops)
    assert ok(send(client, version))["outcome"] == "connections_open"
    assert db.trainer_horse_grants.find_one({"horse_id": "h_ace"})["active"] is False
    monkeypatch.setattr(trainer_clients, "end_for_trainer_here", real)
    assert ok(send(client, version))["trainer_connections_ended"] == {"grants": 1, "links": 1, "programs": 0}
    assert db.audit_log.find_one({"action": "staff_offboarding.trainer_connections_ended", "metadata.grants": 1})


def test_one_failure_is_tried_again_at_once(client, db, on, monkeypatch):
    from core import trainer_authority
    grant(db)
    version = preview(client)["preview_version"]
    real, calls = trainer_authority.end_held_here, []

    async def once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("stopped here")
        return await real(*args, **kwargs)
    monkeypatch.setattr(trainer_authority, "end_held_here", once)
    assert ok(send(client, version))["outcome"] == "ended"
    assert db.trainer_horse_grants.find_one({"horse_id": "h_ace"})["active"] is False


def test_clients_are_told_even_if_the_run_stops_before_their_links_close(client, db, on, monkeypatch):
    from core import trainer_clients
    grant(db)
    link(db, "tcl_1")
    version = preview(client)["preview_version"]
    real = trainer_clients._close

    async def stops(*args, **kwargs):
        raise RuntimeError("stopped here")
    monkeypatch.setattr(trainer_clients, "_close", stops)
    assert ok(send(client, version))["outcome"] == "connections_open"
    told = {"event_type": "trainer_client.ended_trainer_left", "user_id": "owner_o"}
    assert db.notifications.count_documents(told) == 1
    monkeypatch.setattr(trainer_clients, "_close", real)
    assert ok(send(client, version))["outcome"] == "ended_previously"
    assert db.trainer_client_links.find_one({"id": "tcl_1"})["state"] == "ended"
    assert db.notifications.count_documents(told) == 1                              # told once, not per try


def test_owners_are_told_even_if_the_run_stops_before_their_grants_close(client, db, on, monkeypatch):
    from core import trainer_authority
    grant(db)
    version = preview(client)["preview_version"]
    real = trainer_authority._ended_fields

    def stops():
        raise RuntimeError("stopped here")
    monkeypatch.setattr(trainer_authority, "_ended_fields", stops)
    assert ok(send(client, version))["outcome"] == "connections_open"
    told = {"user_id": "owner_o", "event_type": "trainer_grant.ended_trainer_left"}
    assert db.notifications.count_documents(told) == 1
    assert db.trainer_horse_grants.find_one({"horse_id": "h_ace"})["active"] is True
    monkeypatch.setattr(trainer_authority, "_ended_fields", real)
    assert ok(send(client, version))["outcome"] == "ended_previously"
    assert db.notifications.count_documents(told) == 1                              # told once, not per try


def test_leaving_a_second_time_tells_the_owner_again(client, db, on):
    grant(db)
    offboard(client)
    db.users.update_one({"id": "trainer_t"}, {"$set": {"barn_id": BARN, "workspace": "barn"}})
    grant(db, gid="tag_again")
    offboard(client, rid="otc-run-2")
    assert db.notifications.count_documents({"user_id": "owner_o", "event_type": "trainer_grant.ended_trainer_left"}) == 2


def test_an_invitation_accepted_while_links_close_is_never_left_live(client, db, on):
    from core import trainer_clients
    link(db, "tcl_racing", state="invited")

    class Racing:
        """The real rows; the client's accept lands right after the first pass, as ``_move`` would write it."""
        passes = 0

        async def update_many(self, query, update):
            done = db.trainer_client_links.update_many(query, update)
            Racing.passes += 1
            if Racing.passes == 1:
                db.trainer_client_links.update_one({"id": "tcl_racing", "state": "invited"}, {"$set": {"state": "active"}})
            return done

    asyncio.run(trainer_clients._close({trainer_clients.LINKS: Racing()}, {"barn_id": BARN}, reason="trainer_left_barn", by="mgr_m"))
    assert db.trainer_client_links.find_one({"id": "tcl_racing"})["live"] is False


@pytest.mark.parametrize("change", [{"role": "groom"}, {"account_status": "suspended"}, {"barn_id": "barn_else"}])
def test_someone_who_isnt_a_current_trainer_here_has_no_horses_here(client, db, on, change):
    grant(db)
    program(db)
    enrollment(db, "ten_on", horse="h_bo")
    assert roster(db) == {"h_ace", "h_bo"} and is_enrolled(db, horse="h_bo") is True
    db.users.update_one({"id": "trainer_t"}, {"$set": change})
    assert roster(db) == set() and is_enrolled(db, horse="h_bo") is False


def test_a_barn_manager_running_a_program_keeps_its_horses(client, db, on):
    program(db, trainer="mgr_m", pid="tp_m")
    enrollment(db, "ten_m", trainer="mgr_m", pid="tp_m")
    assert roster(db, "mgr_m") == {"h_ace"} and is_enrolled(db, "mgr_m") is True


def test_a_closing_account_ends_its_links_on_either_side(client, db, on):
    from core import trainer_clients
    link(db, "tcl_trainer")
    link(db, "tcl_client", client="owner_q", trainer="trainer_u")
    link(db, "tcl_invited", client="owner_q", state="invited")
    assert run(lambda m: trainer_clients.end_for_account(m[db.name], "owner_q")) == 2
    assert db.trainer_client_links.find_one({"id": "tcl_trainer"})["state"] == "active"
    done = db.trainer_client_links.find_one({"id": "tcl_client"})
    assert (done["state"], done["live"], done["ended_reason"], done["ended_by_user_id"]) == ("ended", False, "account_ended", None)
    assert db.trainer_client_links.find_one({"id": "tcl_invited"})["state"] == "withdrawn"
    assert run(lambda m: trainer_clients.end_for_account(m[db.name], "owner_q")) == 0  # safe to repeat


def test_deleting_an_account_runs_that_ending_as_its_own_step(client, db, on):
    from core import account_lifecycle
    link(db, "tcl_trainer")
    person = db.users.find_one({"id": "owner_o"}, {"_id": 0})
    run(lambda m: account_lifecycle.anonymize_and_deactivate_user(m[db.name], person, performed_by={"id": "mgr_m", "role": "barn_manager"}))
    assert db.trainer_client_links.find_one({"id": "tcl_trainer"})["state"] == "ended"
    assert "trainer_client_links" not in str(db.users.find_one({"id": "owner_o"}).get("deletion_cleanup_incomplete"))

