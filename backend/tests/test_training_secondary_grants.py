"""Training plan PR B (8 Nov 2026) and lead ruling L-B1 (10 Nov 2026): a temporary specialty or clinic trainer on a horse.

Behind ``TRAINING_FEATURES=secondary_trainers`` (with ``programs``). The horse's owner side or its lead trainer (the
trainer of an accepted enrollment covering the barn's today) gives another current trainer here a grant: a kind, a
label and a limit (sessions, a date window, or both). Either side ends it early. It restricts no one: a session its
trainer logs on the horse inside the grant is marked and uses one of its sessions.

Real app and MongoDB. h1 "Apple" (owner_tp) runs in trainer_tp's program from 2 Nov 2026; the barn's date is pinned to
2099-01-10, which that enrollment covers, so nothing here reads the clock.
"""
from __future__ import annotations

import pytest

from core import training_programs as tp
from core import training_secondary_grants as secondary
from tests.test_training_programs import ROLES, db, decide, h, ok, on, person, program, propose  # noqa: F401

TODAY = "2099-01-10"
GRANT_REFUSED = "Only the horse's owner or its current lead trainer can give a trainer this permission."
END_REFUSED = "Only the trainer it was given to, whoever gave it, the horse's owner or its lead trainer can end this."
READ_REFUSED = "Only the horse's owner, its trainers or barn management see these."


def _barn_today(monkeypatch, today):
    async def barn_today(db_, barn_id):
        return today
    monkeypatch.setattr(tp, "_today", barn_today)


@pytest.fixture
def lead(client, db, person, monkeypatch):
    """trainer_tp leads h1 (an accepted enrollment from 2 Nov 2026); trainer_2 and trainer_3 are other trainers here."""
    monkeypatch.setenv("TRAINING_FEATURES", "programs,secondary_trainers")
    person("trainer_3", "trainer")
    _barn_today(monkeypatch, TODAY)
    return ok(decide(client, ok(propose(client, ok(program(client))))))


def _give(client, user="owner_tp", trainer="trainer_2", rid="sg-main", horse="h1", **extra):
    body = {"request_id": rid, "trainer_user_id": trainer, "kind": "specialty", "label": "Driving", "session_limit": 2,
            **extra}
    return client.post(f"/api/horses/{horse}/secondary-trainers", headers=h(user), json={
        k: v for k, v in body.items() if v is not None})


def _list(client, user="owner_tp", horse="h1"):
    return client.get(f"/api/horses/{horse}/secondary-trainers", headers=h(user))


def _end(client, grant_id, user="owner_tp", **extra):
    return client.post(f"/api/secondary-trainers/{grant_id}/end", headers=h(user), json={"reason": "Clinic over", **extra})


def _log(client, user="trainer_2", day=TODAY, horse="h1", **extra):
    return client.post("/api/training", headers=h(user), json={"horse_id": horse, "date": day, "discipline": "Driving",
                                                               **extra})


def _grant(db, grant_id):
    return db.training_secondary_grants.find_one({"id": grant_id}, {"_id": 0})


def _marked(db, session):
    return db.training.find_one({"id": session["id"]}, {"_id": 0}).get("secondary_grant_id")


# ---------------------------------------------------------------- the switch

def test_switch_off_hides_the_routes_and_marks_nothing(client, db, lead, monkeypatch):
    made = ok(_give(client))
    monkeypatch.setenv("TRAINING_FEATURES", "programs")
    assert _list(client).status_code == 404
    assert _give(client, rid="sg-off").status_code == 404
    assert _end(client, made["id"]).status_code == 404
    assert _marked(db, ok(_log(client))) is None and _grant(db, made["id"])["sessions_used"] == 0


def test_programs_off_hides_them_too(client, db, lead, monkeypatch):
    monkeypatch.setenv("TRAINING_FEATURES", "secondary_trainers")
    assert _list(client).status_code == 404


# ---------------------------------------------------------------- who gives

@pytest.mark.parametrize("user, granted_as", [("owner_tp", "owner"), ("trainer_tp", "lead_trainer")])
def test_the_owner_side_or_the_lead_trainer_gives_it(client, db, lead, user, granted_as):
    made = ok(_give(client, user))
    assert (made["granted_as"], made["granted_by_user_id"], made["trainer_user_id"]) == (granted_as, user, "trainer_2")
    assert (made["kind"], made["label"], made["session_limit"], made["sessions_used"]) == ("specialty", "Driving", 2, 0)
    assert (made["date_from"], made["date_to"], made["state"], made["in_force"]) == (TODAY, None, "active", True)
    assert made["trainer_name"] == "trainer_2" and made["can"] == {"end": True}


@pytest.mark.parametrize("user", ["trainer_2", "manager_tp", "groom_tp"])
def test_no_one_else_gives_it(client, db, lead, user):
    refused = _give(client, user, trainer="trainer_3")
    assert refused.status_code == 403 and refused.json()["detail"] == GRANT_REFUSED
    assert db.training_secondary_grants.count_documents({}) == 0


def test_a_known_minors_own_account_doesnt_give_it(client, db, lead):
    db.users.update_one({"id": "owner_minor"}, {"$set": {"minor_status": "minor_13_to_17"}})
    refused = _give(client, "owner_minor", horse="h2")
    assert refused.status_code == 403 and refused.json()["detail"] == GRANT_REFUSED


def test_an_owner_whose_age_isnt_recorded_gives_it(client, db, lead):
    # Founder C26: only a known minor is stopped; signup records no age.
    assert ok(_give(client, "owner_minor", horse="h2"))["granted_as"] == "owner"


def test_a_trainer_whose_training_ended_before_today_no_longer_leads(client, db, lead):
    db.training_enrollments.update_one({"id": lead["id"]}, {"$set": {"effective_to": "2099-01-09"}})
    assert _give(client, "trainer_tp").status_code == 403
    db.training_enrollments.update_one({"id": lead["id"]}, {"$set": {"effective_to": TODAY}})   # ends today: still leads
    ok(_give(client, "trainer_tp"))


def test_a_suspended_lead_trainer_no_longer_leads(client, db, lead):
    db.users.update_one({"id": "trainer_tp"}, {"$set": {"role_status": "suspended"}})
    assert _give(client, "trainer_tp").status_code in (401, 403)


# ---------------------------------------------------------------- what it holds

@pytest.mark.parametrize("change", [
    {"kind": "lesson"}, {"label": None}, {"label": "   "}, {"label": "x" * 41}, {"session_limit": None},
    {"session_limit": 0}, {"session_limit": 201}, {"session_limit": "2"}, {"session_limit": True},
    {"date_from": "2099-01-09"}, {"date_from": "2099-01-12", "date_to": "2099-01-11"}, {"date_to": "10 Jan"},
    {"trainer_user_id": "owner_tp"}, {"trainer_user_id": "groom_tp"}, {"trainer_user_id": "nobody"},
    {"trainer_user_id": {"$ne": None}},
], ids=["kind", "no-label", "blank-label", "long-label", "no-limit", "zero", "too-many", "text-count", "bool-count",
        "starts-before-today", "ends-before-start", "bad-date", "not-a-trainer", "groom", "unknown", "operator"])
def test_what_it_holds_is_checked(client, db, lead, change):
    assert _give(client, **change).status_code == 422
    assert db.training_secondary_grants.count_documents({}) == 0


def test_a_date_window_alone_or_with_a_count_is_a_limit(client, db, lead):
    window = ok(_give(client, session_limit=None, date_from="2099-01-11", date_to="2099-01-20"))
    assert (window["session_limit"], window["date_from"], window["date_to"]) == (None, "2099-01-11", "2099-01-20")
    both = ok(_give(client, trainer="trainer_3", rid="sg-both", kind="clinic", label="Clinic", date_to="2099-01-20"))
    assert (both["kind"], both["session_limit"], both["date_to"]) == ("clinic", 2, "2099-01-20")


def test_a_trainer_doesnt_give_it_to_themselves(client, db, lead):
    assert _give(client, "trainer_tp", trainer="trainer_tp").status_code == 422


def test_a_trainer_who_left_isnt_given_one(client, db, lead):
    db.users.update_one({"id": "trainer_2"}, {"$set": {"role_status": "suspended"}})
    assert _give(client).status_code == 422


def test_a_replay_returns_the_first_and_a_reused_id_is_refused(client, db, lead):
    made = ok(_give(client))
    assert ok(_give(client))["id"] == made["id"]
    reused = _give(client, label="Long-reining")
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "request_id_reused"
    assert db.training_secondary_grants.count_documents({}) == 1


def test_one_grant_in_force_per_trainer_and_horse(client, db, lead):
    ok(_give(client))
    again = _give(client, "trainer_tp", rid="sg-again")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "already_granted"


def test_another_barn_doesnt_reach_the_horse(client, db, lead):
    assert _list(client, "other_bm").status_code == 404
    assert _give(client, "other_bm").status_code == 404


# ---------------------------------------------------------------- who sees them

@pytest.mark.parametrize("user, ids, grants", [
    ("owner_tp", ["two", "three"], True), ("manager_tp", ["two", "three"], False), ("trainer_tp", ["two", "three"], True),
    ("trainer_2", ["two"], False), ("trainer_3", ["three"], False)])
def test_the_owner_side_management_and_the_lead_see_every_grant_and_a_trainer_their_own(client, db, lead, user, ids, grants):
    made = {"two": ok(_give(client))["id"], "three": ok(_give(client, trainer="trainer_3", rid="sg-three"))["id"]}
    seen = ok(_list(client, user))
    assert sorted(i["id"] for i in seen["items"]) == sorted(made[k] for k in ids)
    assert seen["can"] == {"grant": grants} and seen["today"] == TODAY


def test_someone_else_doesnt_see_them(client, db, lead):
    refused = _list(client, "groom_tp")
    assert refused.status_code == 403 and refused.json()["detail"] == READ_REFUSED


# ---------------------------------------------------------------- the sessions it marks

def test_sessions_its_trainer_logs_are_marked_until_the_count_runs_out(client, db, lead):
    made = ok(_give(client))
    first, second = ok(_log(client)), ok(_log(client, day="2099-01-11"))
    assert _marked(db, first) == made["id"] and _marked(db, second) == made["id"]
    third = ok(_log(client, day="2099-01-12"))   # still logged: the grant restricts no one (L-B1)
    assert _marked(db, third) is None
    item = ok(_list(client))["items"][0]
    assert (item["sessions_used"], item["state"], item["ended_reason"], item["in_force"]) == (2, "ended", "sessions_used", False)
    assert item["can"] == {"end": False}


@pytest.mark.parametrize("who, horse, day", [
    ("trainer_3", "h1", TODAY), ("trainer_2", "h2", TODAY), ("trainer_2", "h1", "2099-01-09"),
    ("trainer_2", "h1", "2099-01-16"), ("trainer_2", "h1", "not a date")],
    ids=["another-trainer", "another-horse", "before-it", "after-it", "no-date"])
def test_a_session_outside_the_grant_is_logged_unmarked(client, db, lead, who, horse, day):
    made = ok(_give(client, session_limit=None, date_to="2099-01-15"))
    session = ok(_log(client, who, day=day, horse=horse))
    assert _marked(db, session) is None and _grant(db, made["id"])["sessions_used"] == 0


def test_a_session_management_logs_for_the_trainer_is_unmarked(client, db, lead):
    made = ok(_give(client))
    session = ok(_log(client, "manager_tp", trainer_id="trainer_2"))
    assert db.training.find_one({"id": session["id"]})["trainer_id"] == "trainer_2"
    assert _marked(db, session) is None and _grant(db, made["id"])["sessions_used"] == 0


def test_the_last_session_goes_once_even_when_it_was_read_as_left(client, db, lead, monkeypatch):
    # The count is taken in the session's transaction, not from the read before it.
    made = ok(_give(client, session_limit=1))
    db.training_secondary_grants.update_one({"id": made["id"]}, {"$set": {"sessions_used": 1}})

    async def still_left(db_, user, doc):
        return made["id"]
    monkeypatch.setattr(secondary, "session_grant", still_left)
    session = ok(_log(client))
    assert _marked(db, session) is None and _grant(db, made["id"])["sessions_used"] == 1


def test_a_window_that_passed_ends_it(client, db, lead, monkeypatch):
    made = ok(_give(client, session_limit=None, date_to="2099-01-12"))
    _barn_today(monkeypatch, "2099-01-13")
    assert _marked(db, ok(_log(client, day="2099-01-12"))) is None
    item = ok(_list(client))["items"][0]
    assert (item["state"], item["ended_reason"], item["in_force"]) == ("ended", "window_passed", False)
    assert _grant(db, made["id"])["state"] == "ended"


def test_a_trainer_who_leaves_stops_counting_and_counts_again_on_return(client, db, lead):
    made = ok(_give(client))
    db.users.update_one({"id": "trainer_2"}, {"$set": {"role_status": "suspended"}})
    assert ok(_list(client))["items"][0]["in_force"] is False
    db.users.update_one({"id": "trainer_2"}, {"$set": {"role_status": "active"}})
    assert _marked(db, ok(_log(client))) == made["id"]


def test_it_stops_counting_when_its_granter_no_longer_speaks_for_the_horse(client, db, lead, person):
    made = ok(_give(client))
    db.horses.update_one({"id": "h1"}, {"$set": {"owner_id": "owner_other"}})   # sold
    assert ok(_list(client, "owner_other"))["items"][0]["in_force"] is False
    assert _marked(db, ok(_log(client))) is None
    fresh = ok(_give(client, "owner_other", rid="sg-new-owner"))   # the new owner gives it afresh
    assert _grant(db, made["id"])["ended_reason"] == "replaced" and fresh["in_force"] is True


def test_a_lead_trainers_grant_stops_counting_when_their_training_ends(client, db, lead):
    made = ok(_give(client, "trainer_tp"))
    db.training_enrollments.update_one({"id": lead["id"]}, {"$set": {"effective_to": "2099-01-09"}})
    assert ok(_list(client))["items"][0]["in_force"] is False
    assert _marked(db, ok(_log(client))) is None and _grant(db, made["id"])["sessions_used"] == 0


# ---------------------------------------------------------------- ending it early

@pytest.mark.parametrize("granter, ender", [
    ("owner_tp", "trainer_2"), ("owner_tp", "owner_tp"), ("owner_tp", "trainer_tp"),
    ("trainer_tp", "trainer_tp"), ("trainer_tp", "owner_tp"), ("trainer_tp", "trainer_2")])
def test_either_side_ends_it_early(client, db, lead, granter, ender):
    made = ok(_give(client, granter))
    ended = ok(_end(client, made["id"], ender))
    assert (ended["state"], ended["ended_reason"], ended["ended_by_user_id"], ended["replayed"]) == (
        "ended", "ended_early", ender, False)
    assert _grant(db, made["id"])["end_note"] == "Clinic over"
    assert ok(_end(client, made["id"], ender))["replayed"] is True
    assert _marked(db, ok(_log(client))) is None


@pytest.mark.parametrize("user", ["trainer_3", "manager_tp", "groom_tp"])
def test_no_one_else_ends_it(client, db, lead, user):
    made = ok(_give(client))
    refused = _end(client, made["id"], user)
    assert refused.status_code == 403 and refused.json()["detail"] == END_REFUSED
    assert _grant(db, made["id"])["state"] == "active"


def test_the_end_flag_follows_the_route(client, db, lead):
    made = ok(_give(client))
    # trainer_3 sees only their own grants, so none here.
    for user, flags in (("owner_tp", [True]), ("trainer_tp", [True]), ("trainer_2", [True]), ("trainer_3", []),
                        ("manager_tp", [False])):
        items = ok(_list(client, user))["items"]
        assert [i["can"]["end"] for i in items if i["id"] == made["id"]] == flags, user


def test_an_unknown_or_other_barns_grant_isnt_found(client, db, lead):
    made = ok(_give(client))
    assert _end(client, "tsg_missing").status_code == 404
    assert _end(client, made["id"], "other_bm").status_code == 404


def test_giving_and_ending_are_audited(client, db, lead):
    made = ok(_give(client))
    ok(_end(client, made["id"]))
    ok(_end(client, made["id"]))   # a replay records nothing more
    actions = [row["action"] for row in db.audit_log.find({"resource_id": made["id"]})]
    assert sorted(actions) == ["training_secondary_grant.ended", "training_secondary_grant.granted"]
